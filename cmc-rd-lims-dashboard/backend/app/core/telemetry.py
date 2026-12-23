# 轻量匿名遥测落盘模块（严守隐私与留存边界，不改业务数据库表）
# 允许记录：路由模板、状态码、处理耗时、白名单枚举参数与分桶、页面/动作枚举、加载结果分类、版本
# 严禁记录：工号、姓名、工号哈希、IP、设备指纹、会话标识、样品号、批号、搜索文本、完整 URL、原始堆栈
from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# 默认写到项目根目录 logs/telemetry_YYYYMM.jsonl，可通过 LIMS_TELEMETRY_DIR 覆盖
_DEFAULT_DIR = Path(__file__).resolve().parents[3] / "logs"
TELEMETRY_DIR = Path(os.environ.get("LIMS_TELEMETRY_DIR", str(_DEFAULT_DIR)))
RETENTION_DAYS = 30
METRIC_VERSION = "v1.0"

_lock = threading.Lock()
_last_prune_date: date | None = None

# 仅允许白名单查询参数（绝对不采集 tester / groups / project_search / sample_id 等）
_WHITELIST_ENUM_PARAMS = {
    "scope": {"submitted", "completed", "pending"},
    "status_filter": {"completed", "inprogress", "unsubmitted", ""},
}


def _bucket_months(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        m = int(raw)
    except ValueError:
        return "other"
    if m <= 3:
        return "1-3m"
    if m <= 6:
        return "4-6m"
    if m <= 12:
        return "7-12m"
    return ">12m"


def _bucket_date_span(start_str: str | None, end_str: str | None) -> str | None:
    if not start_str or not end_str:
        return None
    try:
        d1 = date.fromisoformat(start_str[:10])
        d2 = date.fromisoformat(end_str[:10])
    except ValueError:
        return None
    days = (d2 - d1).days + 1
    if days <= 7:
        return "<=7d"
    if days <= 35:
        return "8-35d"
    if days <= 95:
        return "36-95d"
    if days <= 190:
        return "96-190d"
    return ">190d"


def sanitize_query_meta(query_params: Any) -> dict[str, Any]:
    """只提取白名单枚举和范围分桶，不记录任何个人/样品/搜索/检验组明细值。"""
    meta: dict[str, Any] = {}
    for k, allowed in _WHITELIST_ENUM_PARAMS.items():
        val = query_params.get(k)
        if val is not None and val in allowed:
            meta[k] = val
    m_bucket = _bucket_months(query_params.get("months"))
    if m_bucket:
        meta["months_bucket"] = m_bucket
    span_bucket = _bucket_date_span(query_params.get("start_date"), query_params.get("end_date"))
    if span_bucket:
        meta["span_bucket"] = span_bucket
    if "as_of" in query_params:
        try:
            as_of_d = date.fromisoformat(str(query_params.get("as_of"))[:10])
            meta["as_of_kind"] = "today" if as_of_d == date.today() else "historical"
        except ValueError:
            meta["as_of_kind"] = "invalid"
    if "groups" in query_params:
        meta["has_group_filter"] = True
    return meta


def classify_error(status_code: int) -> str | None:
    if status_code < 400:
        return None
    if status_code == 401:
        return "auth_expired"
    if status_code == 403:
        return "forbidden"
    if status_code == 404:
        return "not_found"
    if status_code == 422:
        return "validation"
    if 400 <= status_code < 500:
        return "client_error"
    return "server_error"


def prune_old_telemetry_files(base_dir: Path | None = None, retention_days: int = RETENTION_DAYS) -> int:
    """自动清理超过 retention_days（默认 30 天）的按月/按日 JSONL 明细文件。"""
    target = base_dir or TELEMETRY_DIR
    if not target.exists():
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    removed = 0
    for p in target.glob("telemetry_*.jsonl"):
        try:
            mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff:
                p.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def write_telemetry_record(record: dict[str, Any], base_dir: Path | None = None) -> None:
    """追加一条脱敏 JSONL 记录，绝不抛异常影响主请求。"""
    global _last_prune_date
    try:
        target = base_dir or TELEMETRY_DIR
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target, 0o750)
        except OSError:
            pass
        now = datetime.now(timezone.utc)
        today = now.date()
        payload = {
            "ts": now.isoformat(),
            "metric_version": METRIC_VERSION,
            **record,
        }
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        file_path = target / f"telemetry_{today.strftime('%Y%m%d')}.jsonl"
        with _lock:
            is_new = not file_path.exists()
            with file_path.open("a", encoding="utf-8") as f:
                f.write(line)
            if is_new:
                try:
                    os.chmod(file_path, 0o640)
                except OSError:
                    pass
            if _last_prune_date != today:
                _last_prune_date = today
                prune_old_telemetry_files(target)
    except Exception:
        # 遥测落盘异常一律静默吞掉，绝不阻塞业务接口
        pass
