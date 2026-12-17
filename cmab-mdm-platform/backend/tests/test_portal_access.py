"""Portal-administered MDM access: signature, actor authorization, grant / change / revoke, safety guards."""
import os
import uuid

import pytest
from app.core.config import settings
from app.core.exceptions import (
    OperationNotAllowedError,
    PermissionDeniedError,
    TokenInvalidError,
)
from app.domains.audit.models import AuditLog
from app.domains.auth import portal_access
from app.domains.auth.models import Role, User, UserRole
from app.domains.auth.oidc.models import OIDCIdentity
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SECRET = "test-portal-access-secret-0123456789abcdef"
ISSUER = "https://iam.portal-access.test"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    assert os.environ.get("TEST_DB") == "cmab_test"
    assert settings.DATABASE_URL_SYNC.endswith("/cmab_test")
    monkeypatch.setattr(settings, "MDM_PM_SYNC_SECRET", SecretStr(SECRET))
    monkeypatch.setattr(settings, "MDM_OIDC_ISSUER_URL", ISSUER)


@pytest.fixture
async def session_factory():
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with async_sessionmaker(engine)() as db:
        ids = (await db.execute(select(OIDCIdentity.user_id).where(OIDCIdentity.issuer == ISSUER))).scalars().all()
        await db.execute(delete(OIDCIdentity).where(OIDCIdentity.issuer == ISSUER))
        if ids:
            await db.execute(delete(AuditLog).where(AuditLog.entity_table == "user", AuditLog.entity_id.in_(ids)))
            await db.execute(delete(UserRole).where(UserRole.user_id.in_(ids)))
            await db.execute(delete(User).where(User.user_id.in_(ids), User.username.like("pa-%")))
        await db.commit()
    await engine.dispose()


async def _linked_admin(factory, suffix: str) -> str:
    """An existing MDM SYS_ADMIN linked to a unified identity; returns its subject."""
    subject = f"admin-sub-{suffix}"
    async with factory() as db:
        admin_role = (await db.execute(select(Role).where(Role.role_code == "SYS_ADMIN", Role.deleted_at.is_(None)))).scalar_one()
        user = User(username=f"pa-admin-{suffix}", email=f"pa-admin-{suffix}@example.test", full_name="门户管理员",
                    password_hash="x", status="active")
        db.add(user)
        await db.flush()
        db.add(UserRole(user_id=user.user_id, role_id=admin_role.role_id))
        db.add(OIDCIdentity(issuer=ISSUER, subject=subject, user_id=user.user_id, active=True,
                            created_by=user.user_id, change_reason="测试管理员"))
        await db.commit()
    return subject


def test_signature_is_bound_to_path_body_and_prefix():
    path, body = "/api/v1/integration/portal/mdm-access/apply", '{"a":1}'
    token = portal_access.sign_portal_token(SECRET, path, body)
    portal_access.verify_portal_token(f"Bearer {token}", path, body)
    for bad_path, bad_body in ((path + "x", body), (path, '{"a":2}')):
        with pytest.raises(TokenInvalidError):
            portal_access.verify_portal_token(f"Bearer {token}", bad_path, bad_body)
    with pytest.raises(TokenInvalidError):
        portal_access.verify_portal_token("Bearer " + token.replace("pm-admin", "mdm-sync", 1), path, body)
    old = portal_access.sign_portal_token(SECRET, path, body, now=1_000)
    with pytest.raises(TokenInvalidError):
        portal_access.verify_portal_token(f"Bearer {old}", path, body)


async def test_grant_change_role_and_revoke_with_audit(session_factory):
    suffix = uuid.uuid4().hex[:8]
    actor = await _linked_admin(session_factory, suffix)
    target = f"user-sub-{suffix}"
    common = {"actor_subject": actor, "subject": target, "username": f"pa-u-{suffix}",
              "email": f"pa-u-{suffix}@example.test", "full_name": "新成员", "reason": "门户账号管理开通测试"}
    async with session_factory() as db:
        granted = await portal_access.apply(db, role_code="READ_ONLY_USER", **common)
    assert granted["enabled"] and granted["role_codes"] == ["READ_ONLY_USER"]

    async with session_factory() as db:
        changed = await portal_access.apply(db, role_code="PROJECT_MANAGER", **common)
    assert changed["role_codes"] == ["PROJECT_MANAGER"]

    async with session_factory() as db:
        revoked = await portal_access.apply(db, role_code=None, **common)
    assert revoked["enabled"] is False and revoked["status"] == "disabled"

    async with session_factory() as db:
        state = await portal_access.describe(db, actor, [target, "unknown-sub"])
        assert state["accounts"][target]["linked"] and not state["accounts"][target]["enabled"]
        assert state["accounts"]["unknown-sub"]["linked"] is False
        assert any(r["code"] == "SYS_ADMIN" for r in state["roles"])
        user = (await db.execute(select(User).where(User.username == f"pa-u-{suffix}"))).scalar_one()
        audits = (await db.execute(select(AuditLog).where(AuditLog.entity_table == "user", AuditLog.entity_id == user.user_id))).scalars().all()
        assert {a.action for a in audits} == {"CREATE", "PERMISSION_CHANGE"}
        assert len(audits) == 3
        assert all(a.username == f"pa-admin-{suffix}" and a.extra["via"] == "portal_accounts" for a in audits)

    async with session_factory() as db:
        regranted = await portal_access.apply(db, role_code="READ_ONLY_USER", **common)
    assert regranted["enabled"] and regranted["status"] == "active"


async def test_non_admin_actor_and_self_change_are_rejected(session_factory):
    suffix = uuid.uuid4().hex[:8]
    actor = await _linked_admin(session_factory, suffix)
    async with session_factory() as db:
        with pytest.raises(PermissionDeniedError):
            await portal_access.describe(db, "not-an-mdm-admin", [])
    async with session_factory() as db:
        with pytest.raises(OperationNotAllowedError):
            await portal_access.apply(db, actor_subject=actor, subject=actor, username=f"pa-admin-{suffix}",
                                      email="", full_name="", role_code=None, reason="自己停用自己")


async def test_last_active_admin_cannot_be_revoked(session_factory):
    suffix = uuid.uuid4().hex[:8]
    first = await _linked_admin(session_factory, suffix)
    second = await _linked_admin(session_factory, suffix + "b")
    async with session_factory() as db:
        await portal_access.apply(db, actor_subject=first, subject=second, username=f"pa-admin-{suffix}b",
                                  email="", full_name="", role_code=None, reason="停用第二位管理员")
    # Only the first issuer-linked admin remains active; the second (now disabled) cannot act or remove it.
    async with session_factory() as db:
        with pytest.raises(PermissionDeniedError):
            await portal_access.apply(db, actor_subject=second, subject=first, username=f"pa-admin-{suffix}",
                                      email="", full_name="", role_code=None, reason="越权停用")
