"""Automatic server-to-server synchronization from MDM projects to PM."""
import asyncio
import json
import logging
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, StrictBool, ValidationError, model_validator
from sqlalchemy import select, text

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.exceptions import AppError, NotFoundError
from app.domains.audit.models import AuditLog
from app.domains.auth.models import User
from app.domains.auth.oidc.models import OIDCIdentity
from app.domains.prs.models import Project, ProjectPMLink
from app.domains.prs.pm_links import ProjectPMLinkService
from app.domains.prs.pm_reference import PMReference, safe_base_url, sign_pm_sync_token
from app.shared.audit_context import audit_request_id

logger = logging.getLogger(__name__)


class PMSyncError(AppError):
    code = 50372
    http_status = 503
    error_type = "pm_sync_unavailable"
    default_message = "PM 项目自动同步暂时不可用，请稍后点击「立即同步至 PM」重试"


class PMSyncReceipt(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    source_id: str = Field(min_length=1, max_length=64)
    source_project_id: str = Field(min_length=1, max_length=32, pattern=r"^[0-9]+$")
    project_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=255)
    status: str = Field(min_length=1, max_length=20)
    bindable: StrictBool
    project: PMReference

    @model_validator(mode="after")
    def matching_reference(self):
        if (self.project.id, self.project.code, self.project.name, self.project.status, self.project.bindable) != (
            self.project_id,
            self.code,
            self.name,
            self.status,
            self.bindable,
        ):
            raise ValueError("Inconsistent PM sync receipt")
        return self


def pm_sync_configured() -> bool:
    secret = settings.MDM_PM_SYNC_SECRET.get_secret_value() if settings.MDM_PM_SYNC_SECRET else ""
    base = settings.MDM_PM_API_URL or settings.PM_REFERENCE_API_URL
    return bool(base and len(secret) >= 32)


class PMSyncClient:
    deadline_seconds = 8

    def __init__(self, base: str, secret: str, *, transport=None):
        self.base = base
        self.secret = secret
        self.transport = transport

    async def sync(self, payload: dict) -> PMSyncReceipt:
        if not self.base or len(self.secret) < 32:
            raise PMSyncError("尚未配置 PM 自动同步服务地址与密钥")
        try:
            base = safe_base_url(self.base)
            raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            token = sign_pm_sync_token(self.secret, raw_body)
            async with (
                asyncio.timeout(self.deadline_seconds),
                httpx.AsyncClient(
                    timeout=6, trust_env=False, follow_redirects=False, transport=self.transport
                ) as client,
                client.stream(
                    "POST",
                    base + "/api/v1/integration/mdm/projects",
                    content=raw_body.encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + token,
                    },
                ) as response,
            ):
                if response.status_code not in {200, 201}:
                    raise PMSyncError()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 65536:
                        raise PMSyncError()
            return PMSyncReceipt.model_validate_json(data)
        except (TimeoutError, ValueError, ValidationError, httpx.HTTPError) as exc:
            raise PMSyncError() from exc


def _build_sync_payload(
    proj: Project,
    *,
    source_id: str,
    existing_pm_id: str | None,
    actor_username: str,
    actor_issuer: str | None,
    actor_subject: str | None,
) -> dict:
    return {
        "mode": "sync",
        "request_id": str(uuid4()),
        "source_id": source_id,
        "source_project_id": str(proj.project_id),
        "existing_pm_project_id": existing_pm_id,
        "deleted": proj.deleted_at is not None,
        "actor": {
            "username": actor_username,
            "issuer": actor_issuer,
            "subject": actor_subject,
        },
        "mdm": {
            "project_code": proj.project_code,
            "project_name": proj.project_name[:200],
            "project_name_en": proj.project_name_en,
            "project_type": proj.project_type,
            "project_phase": proj.project_phase,
            "project_category": proj.project_category,
            "project_nature": proj.project_nature,
            "owning_function": proj.owning_function,
            "department": proj.department,
            "program_name": proj.program_name,
            "objective": proj.objective,
            "planned_start_date": proj.planned_start_date.isoformat()
            if proj.planned_start_date
            else None,
            "planned_end_date": proj.planned_end_date.isoformat()
            if proj.planned_end_date
            else None,
            "description": proj.description,
            "notes": proj.notes,
            "status": proj.status,
            "version": proj.version,
        },
    }


class ProjectPMSyncService:
    def __init__(self, *, client: PMSyncClient | None = None, session_factory=AsyncSessionLocal):
        secret = (
            settings.MDM_PM_SYNC_SECRET.get_secret_value() if settings.MDM_PM_SYNC_SECRET else ""
        )
        base = settings.MDM_PM_API_URL or settings.PM_REFERENCE_API_URL
        self.client = client or PMSyncClient(base, secret)
        self.source_id = settings.MDM_PM_SOURCE_ID
        self.session_factory = session_factory

    async def sync(self, code: str, actor: User, *, include_deleted: bool = False) -> dict:
        async with self.session_factory() as db:
            stmt = select(Project).where(Project.project_code == code)
            if not include_deleted:
                stmt = stmt.where(Project.deleted_at.is_(None))
            proj = (await db.execute(stmt)).scalar_one_or_none()
            if proj is None:
                raise NotFoundError(f"未找到 project: {code}")
            link = (
                await db.execute(
                    select(ProjectPMLink).where(ProjectPMLink.project_id == proj.project_id)
                )
            ).scalar_one_or_none()
            owner_uid = proj.created_by or actor.user_id
            owner_user = (
                await db.execute(select(User).where(User.user_id == owner_uid))
            ).scalar_one_or_none() or actor
            identity = (
                await db.execute(
                    select(OIDCIdentity).where(
                        OIDCIdentity.user_id == owner_user.user_id,
                        OIDCIdentity.active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            payload = _build_sync_payload(
                proj,
                source_id=self.source_id,
                existing_pm_id=link.pm_project_id if link else None,
                actor_username=owner_user.username,
                actor_issuer=identity.issuer if identity else None,
                actor_subject=identity.subject if identity else None,
            )

        receipt = await self.client.sync(payload)

        async with self.session_factory() as db:
            key = int.from_bytes(
                sha256(("mdm-pm:" + receipt.project_id).encode()).digest()[:8], signed=True
            )
            await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
            proj = (
                await db.execute(
                    select(Project)
                    .where(Project.project_code == code)
                    .with_for_update(of=Project)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            link = (
                await db.execute(
                    select(ProjectPMLink)
                    .where(ProjectPMLink.project_id == proj.project_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            now = datetime.now(UTC)
            if link is None and proj.deleted_at is None:
                link = ProjectPMLink(
                    project_id=proj.project_id,
                    pm_project_id=receipt.project_id,
                    pm_project_code=receipt.code,
                    pm_project_name=receipt.name,
                    verified_at=now,
                    created_by=actor.user_id,
                    change_reason="MDM 项目创建或更新后自动同步至 PM",
                )
                db.add(link)
                await db.flush()
                db.add(
                    AuditLog(
                        user_id=actor.user_id,
                        username=actor.username,
                        action="CREATE",
                        entity_schema="prs",
                        entity_table="project_pm_link",
                        entity_id=link.link_id,
                        entity_code=code,
                        reason="MDM 项目自动同步建立一对一 PM 执行关联",
                        request_id=audit_request_id.get(),
                        change_summary="自动同步建立一对一 PM 执行项目关联",
                        extra={"project_id": proj.project_id, "pm_project_id": receipt.project_id},
                    )
                )
            elif link is not None and link.pm_project_id == receipt.project_id:
                link.pm_project_code = receipt.code
                link.pm_project_name = receipt.name
                link.verified_at = now
            await db.commit()
            if proj.deleted_at is not None:
                return {"synced": True, "deleted": True, "pm_project_id": receipt.project_id}
            described: dict = await ProjectPMLinkService(db).describe(link, verified=receipt.project)
            return described


async def sync_project_safely(code: str, actor: User, *, include_deleted: bool = False) -> None:
    if not pm_sync_configured():
        return
    try:
        await ProjectPMSyncService().sync(code, actor, include_deleted=include_deleted)
    except Exception:
        logger.warning("Failed to auto-sync MDM project %s to PM", code, exc_info=True)
