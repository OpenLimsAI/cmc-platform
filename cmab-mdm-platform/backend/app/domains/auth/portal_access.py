"""Portal-administered MDM access for unified-identity (SSO-only) users.

The workbench portal (mb-pm) calls these private endpoints server-to-server, signed with the shared
MDM_PM_SYNC_SECRET using a dedicated ``pm-admin`` token prefix (never interchangeable with the
``mdm-sync`` tokens MDM sends to PM). The portal names the acting administrator by their IAM subject;
MDM independently requires that subject to be linked to an active MDM SYS_ADMIN, who is recorded as
the actor in the audit log. No local password is ever issued or accepted for these accounts.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import string
import time
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    InvalidValueError,
    OperationNotAllowedError,
    PermissionDeniedError,
    TokenInvalidError,
)
from app.core.security import hash_password
from app.domains.audit.models import AuditLog
from app.domains.auth.models import Role, User, UserRole
from app.domains.auth.oidc.models import OIDCIdentity
from app.shared.audit_context import audit_request_id

TOKEN_PREFIX = "pm-admin"
MAX_SKEW_SECONDS = 300
ADMIN_ROLE = "SYS_ADMIN"


class PortalAccessUnavailableError(AppError):
    code = 50313
    http_status = 503
    error_type = "portal_access_unavailable"
    default_message = "主数据开通服务尚未配置"


def _secret() -> str:
    value = settings.MDM_PM_SYNC_SECRET.get_secret_value() if settings.MDM_PM_SYNC_SECRET else ""
    if len(value) < 32:
        raise PortalAccessUnavailableError()
    return value


def _issuer() -> str:
    issuer = (settings.MDM_OIDC_ISSUER_URL or "").rstrip("/")
    if not issuer:
        raise PortalAccessUnavailableError("统一身份未启用，无法从门户开通主数据")
    return issuer


def sign_portal_token(secret: str, path: str, body: str, *, now: int | None = None) -> str:
    ts = int(time.time()) if now is None else int(now)
    sig = hmac.new(secret.encode(), f"{TOKEN_PREFIX}\n{ts}\n{path}\n{body}".encode(), hashlib.sha256).hexdigest()
    return f"{TOKEN_PREFIX}.{ts}.{sig}"


def verify_portal_token(authorization: str, path: str, body: str, *, now: int | None = None) -> None:
    secret = _secret()
    token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise TokenInvalidError("无效的门户开通签名")
    try:
        ts = int(parts[1])
    except ValueError:
        raise TokenInvalidError("无效的门户开通签名") from None
    current = int(time.time()) if now is None else int(now)
    if abs(current - ts) > MAX_SKEW_SECONDS:
        raise TokenInvalidError("门户开通签名已过期")
    expected = sign_portal_token(secret, path, body, now=ts).split(".")[2]
    if not hmac.compare_digest(parts[2], expected):
        raise TokenInvalidError("门户开通签名校验失败")


async def _user_by_subject(db: AsyncSession, issuer: str, subject: str) -> tuple[User | None, OIDCIdentity | None]:
    identity = (await db.execute(select(OIDCIdentity).where(
        OIDCIdentity.issuer == issuer, OIDCIdentity.subject == subject))).scalar_one_or_none()
    if identity is None:
        return None, None
    user = (await db.execute(select(User).options(selectinload(User.roles)).where(
        User.user_id == identity.user_id, User.deleted_at.is_(None))
        .execution_options(populate_existing=True))).scalar_one_or_none()
    return user, identity


async def require_actor(db: AsyncSession, actor_subject: str) -> User:
    user, identity = await _user_by_subject(db, _issuer(), actor_subject)
    if (user is None or identity is None or not identity.active or user.status != "active"
            or not any(r.role_code == ADMIN_ROLE for r in user.roles)):
        raise PermissionDeniedError("你在主数据管理中不是系统管理员，不能开通主数据权限")
    return user


def _state(user: User | None, identity: OIDCIdentity | None) -> dict[str, Any]:
    if user is None or identity is None:
        return {"enabled": False, "linked": False, "status": None, "role_codes": [], "mdm_username": None}
    enabled = identity.active and user.status == "active"
    return {"enabled": enabled, "linked": True, "status": user.status,
            "role_codes": sorted(r.role_code for r in user.roles), "mdm_username": user.username}


async def available_roles(db: AsyncSession) -> list[dict[str, str]]:
    rows = (await db.execute(select(Role).where(Role.deleted_at.is_(None)).order_by(Role.role_id))).scalars().all()
    return [{"code": r.role_code, "name": r.role_name} for r in rows]


async def describe(db: AsyncSession, actor_subject: str, subjects: list[str]) -> dict[str, Any]:
    actor = await require_actor(db, actor_subject)
    issuer = _issuer()
    states = {}
    for subject in subjects:
        user, identity = await _user_by_subject(db, issuer, subject)
        states[subject] = _state(user, identity)
    return {"actor": actor.username, "roles": await available_roles(db), "accounts": states}


async def _other_active_admins(db: AsyncSession, issuer: str, exclude_user_id: int) -> int:
    count = await db.scalar(
        select(func.count(func.distinct(User.user_id)))
        .join(UserRole, UserRole.user_id == User.user_id)
        .join(Role, Role.role_id == UserRole.role_id)
        .join(OIDCIdentity, OIDCIdentity.user_id == User.user_id)
        .where(Role.role_code == ADMIN_ROLE, Role.deleted_at.is_(None), User.deleted_at.is_(None),
               User.status == "active", OIDCIdentity.issuer == issuer, OIDCIdentity.active.is_(True),
               User.user_id != exclude_user_id))
    return int(count or 0)


async def apply(db: AsyncSession, *, actor_subject: str, subject: str, username: str, email: str,
                full_name: str, role_code: str | None, reason: str) -> dict[str, Any]:
    """Grant (role_code) or revoke (None) MDM access for one unified-identity account."""
    issuer = _issuer()
    key = int.from_bytes(hashlib.sha256(f"portal-access:{issuer}:{subject}".encode()).digest()[:8], signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    actor = await require_actor(db, actor_subject)
    user, identity = await _user_by_subject(db, issuer, subject)
    role: Role | None = None
    if role_code is not None:
        role = (await db.execute(select(Role).where(Role.role_code == role_code, Role.deleted_at.is_(None)))).scalar_one_or_none()
        if role is None:
            raise InvalidValueError(f"主数据角色 {role_code} 不存在")
    if user is not None and user.user_id == actor.user_id:
        raise OperationNotAllowedError("不能修改自己的主数据权限，请由另一位主数据系统管理员操作")
    before = _state(user, identity)
    extra = {"via": "portal_accounts", "subject": subject, "actor_subject": actor_subject}

    if role_code is None:
        if user is None or identity is None:
            return {"changed": False, **before}
        if ADMIN_ROLE in before["role_codes"] and await _other_active_admins(db, issuer, user.user_id) == 0:
            raise OperationNotAllowedError("不能停用最后一位主数据系统管理员")
        user.status = "disabled"
        user.updated_by = actor.user_id
        identity.active = False
        summary = f"门户账号管理停用主数据访问 {user.username}"
        action = "PERMISSION_CHANGE"
    else:
        assert role is not None
        if user is None:
            same_name = (await db.execute(select(User).options(selectinload(User.roles)).where(
                User.username == username, User.deleted_at.is_(None)))).scalar_one_or_none()
            if same_name is not None:
                linked = await db.scalar(select(OIDCIdentity.identity_id).where(
                    OIDCIdentity.issuer == issuer, OIDCIdentity.user_id == same_name.user_id))
                if linked is not None:
                    raise ConflictError(f"主数据用户 {username} 已关联其他统一身份，请联系技术支持核对")
                user = same_name
            else:
                if email:
                    taken = await db.scalar(select(User.user_id).where(User.email == email, User.deleted_at.is_(None)))
                    if taken is not None:
                        email = ""
                disposable = "Aa1!" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
                user = User(username=username, email=email or f"{username}@sso.invalid", full_name=full_name or username,
                            password_hash=hash_password(disposable), status="active", force_password_change=False,
                            created_by=actor.user_id, updated_by=actor.user_id)
                db.add(user)
                await db.flush()
        if identity is None:
            identity = OIDCIdentity(issuer=issuer, subject=subject, user_id=user.user_id, active=True,
                                    created_by=actor.user_id, change_reason=reason)
            db.add(identity)
        if ADMIN_ROLE in before["role_codes"] and role_code != ADMIN_ROLE \
                and await _other_active_admins(db, issuer, user.user_id) == 0:
            raise OperationNotAllowedError("不能撤销最后一位主数据系统管理员")
        identity.active = True
        user.status = "active"
        user.updated_by = actor.user_id
        await db.execute(delete(UserRole).where(UserRole.user_id == user.user_id))
        db.add(UserRole(user_id=user.user_id, role_id=role.role_id, granted_by=actor.user_id))
        summary = f"门户账号管理开通主数据访问 {user.username}（{role_code}）"
        action = "PERMISSION_CHANGE" if before["linked"] else "CREATE"
        extra["granted_role"] = role_code

    await db.flush()
    db.add(AuditLog(user_id=actor.user_id, username=actor.username, action=action, entity_schema="auth",
                    entity_table="user", entity_id=user.user_id, reason=reason, request_id=audit_request_id.get(),
                    change_summary=summary, extra={**extra, "before": before}))
    await db.commit()
    refreshed, ident = await _user_by_subject(db, issuer, subject)
    return {"changed": True, **_state(refreshed, ident)}
