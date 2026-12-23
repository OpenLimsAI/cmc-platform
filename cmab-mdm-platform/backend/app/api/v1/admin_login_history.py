"""/api/v1/login-history 路由（仅 SYS_ADMIN 可见的全员登录记录）"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.responses import Pagination, success
from app.domains.auth.models import LoginHistory, User
from app.shared.permissions import require_sys_admin
from app.shared.user_agent import parse_browser, parse_os

router = APIRouter()
SHANGHAI = ZoneInfo("Asia/Shanghai")


@router.get("", summary="全员登录记录（仅 SYS_ADMIN）")
async def list_login_history(
    request: Request,
    q: str | None = Query(None, max_length=120, description="工号 / 姓名 / IP"),
    success_flag: bool | None = Query(None, alias="success"),
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    _admin: User = Depends(require_sys_admin()),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(LoginHistory, User.full_name, User.department)
        .outerjoin(User, User.user_id == LoginHistory.user_id)
    )
    filters = []
    if q and q.strip():
        like = f"%{q.strip()}%"
        filters.append(
            or_(
                LoginHistory.username_input.ilike(like),
                User.full_name.ilike(like),
                LoginHistory.ip_address.ilike(like),
            )
        )
    if success_flag is not None:
        filters.append(LoginHistory.success.is_(success_flag))
    if date_from:
        filters.append(
            LoginHistory.login_at >= datetime.combine(date_from, datetime.min.time(), SHANGHAI)
        )
    if date_to:
        filters.append(
            LoginHistory.login_at
            < datetime.combine(date_to + timedelta(days=1), datetime.min.time(), SHANGHAI)
        )

    count_stmt = (
        select(func.count())
        .select_from(LoginHistory)
        .outerjoin(User, User.user_id == LoginHistory.user_id)
        .where(*filters)
    )
    total = (await db.execute(count_stmt)).scalar() or 0

    rows = (
        await db.execute(
            stmt.where(*filters)
            .order_by(LoginHistory.login_at.desc(), LoginHistory.login_id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    data = [
        {
            "login_id": h.login_id,
            "user_id": h.user_id,
            "username_input": h.username_input,
            "full_name": full_name,
            "department": department,
            "success": h.success,
            "failure_reason": h.failure_reason,
            "ip_address": h.ip_address,
            "os": parse_os(h.user_agent),
            "browser": parse_browser(h.user_agent),
            "user_agent": h.user_agent,
            "login_at": h.login_at.isoformat(),
        }
        for h, full_name, department in rows
    ]

    return success(
        data=data,
        request_id=getattr(request.state, "request_id", None),
        pagination=Pagination.make(page, page_size, total),
    )
