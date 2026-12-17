"""Private server-to-server endpoints: the workbench portal administers MDM access (signed, not browser-facing)."""
import json
from typing import TypeVar

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import InvalidValueError
from app.core.responses import success
from app.domains.auth import portal_access

router = APIRouter(prefix="/integration/portal/mdm-access")

Subject = Field(min_length=1, max_length=255)
BodyT = TypeVar("BodyT", bound=BaseModel)


class DescribeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor_subject: str = Subject
    subjects: list[str] = Field(default_factory=list, max_length=500)


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    actor_subject: str = Subject
    subject: str = Subject
    username: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.@-]*$")
    email: str = Field(default="", max_length=255)
    full_name: str = Field(default="", max_length=128)
    role_code: str | None = Field(default=None, max_length=32)
    reason: str = Field(min_length=5, max_length=1000)


async def _signed_body(request: Request, model: type[BodyT]) -> BodyT:
    raw = (await request.body()).decode("utf-8", errors="replace")
    portal_access.verify_portal_token(request.headers.get("authorization", ""), request.url.path, raw)
    try:
        return model.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        raise InvalidValueError("门户开通请求格式无效") from None


@router.post("/describe")
async def describe(request: Request, db: AsyncSession = Depends(get_db)):
    body = await _signed_body(request, DescribeRequest)
    return success(data=await portal_access.describe(db, body.actor_subject, body.subjects))


@router.post("/apply")
async def apply(request: Request, db: AsyncSession = Depends(get_db)):
    body = await _signed_body(request, ApplyRequest)
    return success(data=await portal_access.apply(
        db, actor_subject=body.actor_subject, subject=body.subject, username=body.username,
        email=body.email, full_name=body.full_name, role_code=body.role_code, reason=body.reason))
