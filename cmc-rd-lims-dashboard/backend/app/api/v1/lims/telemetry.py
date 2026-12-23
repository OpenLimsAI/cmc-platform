# 匿名前端交互与加载结果遥测接口（严格白名单枚举，不采集任何个人/样品/文本信息）
from typing import Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.core.telemetry import write_telemetry_record

router = APIRouter()

AllowedPage = Literal[
    "overview",
    "tester",
    "cycle_time",
    "overdue",
    "workload",
    "samples",
    "monthly",
    "admin",
]
AllowedAction = Literal[
    "page_view",
    "switch_period",
    "filter_click",
    "filter_all",
    "filter_inprogress",
    "filter_over",
    "filter_soon",
    "filter_unauthorized",
    "view_mode_toggle",
    "view_test",
    "view_sample",
    "export_csv",
    "load_error",
]
AllowedOutcome = Literal["ok", "empty", "error"]


class UiTelemetryEvent(BaseModel):
    # extra="forbid" 防止未来误传任意自由字段（如工号、搜索词、样品号）
    model_config = ConfigDict(extra="forbid")

    page: AllowedPage
    action: AllowedAction
    outcome: AllowedOutcome = "ok"
    load_ms: Optional[float] = Field(default=None, ge=0, le=300000)


@router.post("/lims/telemetry/event")
async def record_ui_event(event: UiTelemetryEvent):
    """记录精简匿名产品使用事件，落盘到 logs/telemetry_YYYYMMDD.jsonl，不落业务库。"""
    record: dict[str, object] = {
        "kind": "ui_event",
        "page": event.page,
        "action": event.action,
        "outcome": event.outcome,
    }
    if event.load_ms is not None:
        record["load_ms"] = round(float(event.load_ms), 1)
    write_telemetry_record(record)
    return {"ok": True}
