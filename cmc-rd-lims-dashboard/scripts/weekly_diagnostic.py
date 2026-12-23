#!/usr/bin/env python3
"""
CMC R&D LIMS 看板 · 只读周度诊断与历史快照引擎 (V1.1)
=========================================================
设计依据：docs/iteration_governance.md 与独立复核纠偏清单（2026-12-22）。
定位与红线：
  - 严格只读（连接强制 SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY），不写任何业务库表；
  - 默认统计上一个已完结的完整自然周（北京时间周一 00:00 至下周一 00:00，即截止上周日）；
  - 跨月滚动窗口严格按每条检项各自的检毕月选 6M/12M 历史基准（杜绝自泄露）；
  - 历史结存按截止日次日零点判定，并强制校验三类之和 == 在手总数；
  - 遥测读取扫描前后相邻 UTC 日文件并按北京时间 ts 精确过滤，不因时区跨日丢数据；
  - 查询前后校验最新 ETL run_id，跨批次同步时拒绝生成正式快照；
  - 四份归档先写入临时目录并校验，原子切换至 reports/<YYYY-Www>/，权限收紧为 0750/0640；
  - 默认拒绝覆盖已有归档（仅 --force 显式覆盖），历史基线严格隔离同组、同指标版本、非试运行、已完成周。

用法：
  backend/.venv/bin/python scripts/weekly_diagnostic.py
  backend/.venv/bin/python scripts/weekly_diagnostic.py --group TT7 --as-of 2026-12-20
"""
from __future__ import annotations

import argparse
import asyncio
import calendar
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.telemetry import METRIC_VERSION, TELEMETRY_DIR  # noqa: E402
from app.services.lims.tester_service import (  # noqa: E402
    SMALL_SAMPLE_MIN_HOURS,
    SMALL_SAMPLE_MIN_N,
    hist_lower_quantile,
    hist_midrank_percentile,
    select_method_history,
    weighted_lower_quantile,
)

REPORTS_ROOT = PROJECT_ROOT / "reports"
MIN_GROUP_PRIVACY_N = 5
MIN_ROUTE_P95_N = 100
TZ_CN = ZoneInfo("Asia/Shanghai")


def _month_bounds(month_first: date) -> tuple[date, date]:
    last_day = calendar.monthrange(month_first.year, month_first.month)[1]
    return month_first, date(month_first.year, month_first.month, last_day)


def _prev_month_start(d: date) -> date:
    if d.month == 1:
        return date(d.year - 1, 12, 1)
    return date(d.year, d.month - 1, 1)


def default_last_completed_sunday(today: date | None = None) -> date:
    """返回最近一个已完结自然周的周日（例如周一跑则返回昨天周日）。"""
    ref = today or datetime.now(TZ_CN).date()
    return ref - timedelta(days=ref.weekday() + 1)


# ---------- 纯函数：跨月速度复算、方法字典对比、对账三分法、集中检毕簇、遥测时区聚合 ----------


def compute_cross_month_speed_and_cycle(
    rows: list[dict[str, Any]],
    hist_by_key_ym: dict[tuple[str, str], dict[str, dict[int, int]]],
) -> dict[str, Any]:
    """
    跨月窗口（如近 30 天滚动）速度、慢件与低可信历史占比计算：
    - 严格按每条检项自身的检毕月（eval_month）选择 6M 主窗 / 12M 回退历史，严禁跨月共用单一基准月；
    - 慢件统计包含缺标准工时的方法（只要 bd_ac 有效且存在同方法历史 P90）；
    - 速度分位与实际周期中位/P90 在合并有效检项后按 std_minutes 一次性加权计算，绝不平均月分位。
    """
    p_items: list[tuple[float, float, str]] = []
    actual_items: list[tuple[float, float, str]] = []
    valid_hours = 0.0
    low_hist_hours = 0.0
    fallback_12m_n = 0
    low_hist_n = 0
    slow_test_n = 0
    slow_evaluable_n = 0

    for row in rows:
        bd = row.get("bd_ac")
        if bd is None or bd < 0:
            continue
        eval_m = row["eval_month"]
        key = (row.get("group_id") or "", row.get("method_code") or "")
        hist, mode = select_method_history(hist_by_key_ym, key, eval_m)
        if mode == "none" or not hist:
            continue

        slow_evaluable_n += 1
        hist_p90 = hist_lower_quantile(hist, 0.9)
        if hist_p90 is not None and bd > hist_p90:
            slow_test_n += 1

        sm = row.get("std_minutes")
        if sm is None or sm <= 0:
            continue

        tid = str(row["test_id"])
        actual_items.append((float(bd), float(sm), tid))
        p_i = hist_midrank_percentile(hist, int(bd))
        if p_i is None:
            continue
        p_items.append((p_i, float(sm), tid))
        hrs = float(sm) / 60.0
        valid_hours += hrs
        if mode == "12m":
            fallback_12m_n += 1
        elif mode == "low_hist":
            low_hist_n += 1
            low_hist_hours += hrs

    valid_n = len(p_items)
    is_small = valid_n < SMALL_SAMPLE_MIN_N or valid_hours < SMALL_SAMPLE_MIN_HOURS
    speed_med = weighted_lower_quantile(p_items, 0.5)
    actual_med = weighted_lower_quantile(actual_items, 0.5)
    cycle_p90 = (
        weighted_lower_quantile(actual_items, 0.9)
        if len(actual_items) >= SMALL_SAMPLE_MIN_N
        else None
    )
    low_hist_hours_pct = round(low_hist_hours * 100.0 / valid_hours, 1) if valid_hours > 0 else 0.0

    return {
        "speed_percentile_median": round(speed_med, 2) if speed_med is not None else None,
        "speed_valid_n": valid_n,
        "speed_valid_hours": round(valid_hours, 1),
        "speed_is_small_sample": is_small,
        "speed_low_hist_n": low_hist_n,
        "speed_fallback_12m_n": fallback_12m_n,
        "low_hist_hours_pct": low_hist_hours_pct,
        "actual_cycle_median_days": round(actual_med, 1) if actual_med is not None else None,
        "cycle_p90_days": round(cycle_p90, 1) if cycle_p90 is not None else None,
        "slow_test_n": slow_test_n,
        "slow_evaluable_n": slow_evaluable_n,
    }


def compute_method_dict_hash(methods: list[dict[str, Any]]) -> str:
    canonical = sorted(
        [
            {
                "method_code": m["method_code"],
                "method_name": m.get("method_name"),
                "std_minutes": m.get("std_minutes"),
                "target_days": m.get("target_days"),
            }
            for m in methods
        ],
        key=lambda x: x["method_code"],
    )
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def diff_method_snapshots(
    prev_methods: list[dict[str, Any]] | None,
    curr_methods: list[dict[str, Any]],
) -> dict[str, Any]:
    if prev_methods is None:
        return {
            "baseline_missing": True,
            "added": [],
            "removed": [],
            "changed": [],
            "total_methods": len(curr_methods),
        }
    prev_map = {m["method_code"]: m for m in prev_methods}
    curr_map = {m["method_code"]: m for m in curr_methods}
    added = sorted(set(curr_map) - set(prev_map))
    removed = sorted(set(prev_map) - set(curr_map))
    changed = []
    for code in sorted(set(prev_map) & set(curr_map)):
        p, c = prev_map[code], curr_map[code]
        if p.get("std_minutes") != c.get("std_minutes") or p.get("target_days") != c.get("target_days"):
            changed.append(
                {
                    "method_code": code,
                    "method_name": c.get("method_name"),
                    "std_minutes_before": p.get("std_minutes"),
                    "std_minutes_after": c.get("std_minutes"),
                    "target_days_before": p.get("target_days"),
                    "target_days_after": c.get("target_days"),
                }
            )
    return {
        "baseline_missing": False,
        "added": added,
        "removed": removed,
        "changed": changed,
        "total_methods": len(curr_methods),
    }


def parse_etl_reconcile_runs(
    runs: list[dict[str, Any]],
    etl_fresh_24h: bool | None = None,
) -> dict[str, Any]:
    """
    独立解析近 7 天每次 ETL 运行的对账状态（三分法：healthy / unknown / unhealthy）：
      - unhealthy: 存在 FAILED、reconcile=ABORTED 或 reconcile=ERROR，或主流程超 24h 未成功；
      - healthy: 无异常且至少有 1 次 reconcile[applied] 实际执行记录且最近同步在 24h 内；
      - unknown: 缺乏有效对账证据（如空记录、全 skipped、全 dry_run、仅有 RUNNING）。
    """
    status_counts = Counter()
    reconcile_counts = Counter()
    newly_deleted_sum = 0
    resurrected_sum = 0
    abnormal_runs: list[dict[str, Any]] = []
    latest_applied_run_id: int | None = None

    for r in runs:
        st = str(r.get("status") or "UNKNOWN").upper()
        status_counts[st] += 1
        msg = str(r.get("message") or "")

        if "reconcile=ABORTED" in msg:
            reconcile_counts["aborted"] += 1
            abnormal_runs.append({"run_id": r["run_id"], "kind": "reconcile_aborted", "status": st})
        elif "reconcile=ERROR" in msg:
            reconcile_counts["error"] += 1
            abnormal_runs.append({"run_id": r["run_id"], "kind": "reconcile_error", "status": st})
        elif "reconcile[dry_run]" in msg or "reconcile=dry_run" in msg:
            reconcile_counts["dry_run"] += 1
        elif "reconcile[applied]" in msg or "reconcile=applied" in msg:
            reconcile_counts["applied"] += 1
            if latest_applied_run_id is None:
                latest_applied_run_id = int(r["run_id"])
            m_del = re.search(r"deleted=(\d+),\s*resurrected=(\d+)", msg) or re.search(
                r"reconcile=applied\(del=(\d+),res=(\d+)\)", msg
            )
            if m_del:
                newly_deleted_sum += int(m_del.group(1))
                resurrected_sum += int(m_del.group(2))
        else:
            reconcile_counts["skipped_or_unrecorded"] += 1

        if st == "FAILED":
            abnormal_runs.append({"run_id": r["run_id"], "kind": "etl_failed", "status": st})

    has_failure = (
        reconcile_counts["aborted"] > 0
        or reconcile_counts["error"] > 0
        or status_counts.get("FAILED", 0) > 0
        or etl_fresh_24h is False
    )
    if has_failure:
        reconcile_status = "unhealthy"
    elif reconcile_counts["applied"] >= 1 and (etl_fresh_24h is True or etl_fresh_24h is None):
        reconcile_status = "healthy"
    else:
        reconcile_status = "unknown"

    return {
        "runs_total_7d": len(runs),
        "etl_status_counts": dict(status_counts),
        "reconcile_outcomes": {
            "applied": reconcile_counts["applied"],
            "dry_run": reconcile_counts["dry_run"],
            "aborted": reconcile_counts["aborted"],
            "error": reconcile_counts["error"],
            "skipped_or_unrecorded": reconcile_counts["skipped_or_unrecorded"],
        },
        "latest_applied_reconcile_run_id": latest_applied_run_id,
        "newly_marked_deleted_in_etl_msg_7d": newly_deleted_sum,
        "resurrected_in_etl_msg_7d": resurrected_sum,
        "abnormal_runs": abnormal_runs[:10],
        "reconcile_status": reconcile_status,
        "reconcile_healthy": reconcile_status == "healthy",
    }


def compute_concentrated_clusters(
    records: list[tuple[str, str, datetime]],
    window_minutes: int = 10,
) -> dict[str, Any]:
    """
    观察项「集中检毕簇」（严禁用于个人工时/速度评分）：
    同时按两种口径计算（同检验员 + 同方法 + 10分钟）：
      - consecutive_10m: 相邻两条检毕时间差 <= 10 分钟归为同一簇
      - fixed_window_10m: 距离簇首条检毕时间 <= 10 分钟归为同一簇
    """
    total = len(records)
    if total == 0:
        empty = {
            "cluster_count": 0,
            "clustered_tests_n": 0,
            "clustered_pct": 0.0,
            "median_cluster_size": 0.0,
            "p90_cluster_size": 0.0,
        }
        return {
            "label": "集中检毕簇（纯观察，不计入工时与速度评价）",
            "observation_only": True,
            "used_in_scoring": False,
            "total_completed_tests": 0,
            "consecutive_10m": empty,
            "fixed_window_10m": empty,
        }

    grouped: dict[tuple[str, str], list[datetime]] = defaultdict(list)
    for tester, method_code, dt in records:
        grouped[(tester, method_code)].append(dt)

    win = timedelta(minutes=window_minutes)
    consec_sizes: list[int] = []
    fixed_sizes: list[int] = []

    for times in grouped.values():
        times.sort()
        cur_sz = 1
        for i in range(1, len(times)):
            if times[i] - times[i - 1] <= win:
                cur_sz += 1
            else:
                if cur_sz >= 2:
                    consec_sizes.append(cur_sz)
                cur_sz = 1
        if cur_sz >= 2:
            consec_sizes.append(cur_sz)

        anchor = times[0]
        cur_sz = 1
        for i in range(1, len(times)):
            if times[i] - anchor <= win:
                cur_sz += 1
            else:
                if cur_sz >= 2:
                    fixed_sizes.append(cur_sz)
                anchor = times[i]
                cur_sz = 1
        if cur_sz >= 2:
            fixed_sizes.append(cur_sz)

    def _summarize(sizes: list[int]) -> dict[str, Any]:
        if not sizes:
            return {
                "cluster_count": 0,
                "clustered_tests_n": 0,
                "clustered_pct": 0.0,
                "median_cluster_size": 0.0,
                "p90_cluster_size": 0.0,
            }
        sizes_sorted = sorted(sizes)
        n = len(sizes_sorted)
        p90_idx = max(0, min(n - 1, int(0.9 * n + 0.999999) - 1))
        clustered_n = sum(sizes_sorted)
        return {
            "cluster_count": n,
            "clustered_tests_n": clustered_n,
            "clustered_pct": round(clustered_n * 100.0 / total, 1),
            "median_cluster_size": round(float(statistics.median(sizes_sorted)), 1),
            "p90_cluster_size": float(sizes_sorted[p90_idx]),
        }

    return {
        "label": "集中检毕簇（纯观察，不计入工时与速度评价）",
        "observation_only": True,
        "used_in_scoring": False,
        "total_completed_tests": total,
        "consecutive_10m": _summarize(consec_sizes),
        "fixed_window_10m": _summarize(fixed_sizes),
    }


def _quantile_lower(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    n = len(sorted_vals)
    idx = max(0, min(n - 1, int(q * n + 0.999999) - 1))
    return round(float(sorted_vals[idx]), 1)


def aggregate_telemetry_logs(
    telemetry_dir: Path,
    week_start: date,
    week_end: date,
) -> dict[str, Any]:
    """
    汇总统计周（北京时间 [week_start 00:00, week_end+1d 00:00)）匿名 JSONL 遥测：
    - 扫描前后相邻 ±1 天 UTC 文件名，彻底解决 UTC 落盘与北京时间统计跨日漏读问题；
    - 逐条解析事件 ts 转为 Asia/Shanghai 精确过滤。
    """
    start_dt = datetime(week_start.year, week_start.month, week_start.day, 0, 0, 0, tzinfo=TZ_CN)
    end_excl_dt = datetime(week_end.year, week_end.month, week_end.day, 0, 0, 0, tzinfo=TZ_CN) + timedelta(days=1)
    file_lo = week_start - timedelta(days=1)
    file_hi = week_end + timedelta(days=1)

    api_by_route: dict[str, list[float]] = defaultdict(list)
    api_slow: Counter[str] = Counter()
    api_err: Counter[str] = Counter()
    api_err_cls: Counter[str] = Counter()
    ui_actions: Counter[tuple[str, str, str]] = Counter()
    ui_load_ms: dict[str, list[float]] = defaultdict(list)
    files_read = 0
    records_read = 0

    if telemetry_dir.exists():
        for p in sorted(telemetry_dir.glob("telemetry_*.jsonl")):
            m = re.match(r"telemetry_(\d{8})\.jsonl$", p.name)
            if m:
                try:
                    fd = datetime.strptime(m.group(1), "%Y%m%d").date()
                    if fd < file_lo or fd > file_hi:
                        continue
                except ValueError:
                    pass
            files_read += 1
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts_raw = rec.get("ts")
                if ts_raw:
                    try:
                        ev_dt = datetime.fromisoformat(str(ts_raw))
                        if ev_dt.tzinfo is None:
                            ev_dt = ev_dt.replace(tzinfo=timezone.utc)
                        ev_cn = ev_dt.astimezone(TZ_CN)
                        if not (start_dt <= ev_cn < end_excl_dt):
                            continue
                    except ValueError:
                        continue
                records_read += 1
                kind = rec.get("kind")
                if kind == "api_access":
                    route = str(rec.get("route") or "/api/v1/unmatched")
                    dur = float(rec.get("duration_ms") or 0.0)
                    api_by_route[route].append(dur)
                    if rec.get("slow"):
                        api_slow[route] += 1
                    st = int(rec.get("status_code") or 200)
                    if st >= 400:
                        api_err[route] += 1
                        api_err_cls[str(rec.get("error_class") or "other")] += 1
                elif kind == "ui_event":
                    page = str(rec.get("page") or "unknown")
                    action = str(rec.get("action") or "unknown")
                    outcome = str(rec.get("outcome") or "ok")
                    ui_actions[(page, action, outcome)] += 1
                    if rec.get("load_ms") is not None:
                        ui_load_ms[page].append(float(rec["load_ms"]))

    routes_summary = []
    for route, durs in sorted(api_by_route.items(), key=lambda kv: -len(kv[1])):
        durs_sorted = sorted(durs)
        cnt = len(durs_sorted)
        routes_summary.append(
            {
                "route": route,
                "count": cnt,
                "p50_ms": _quantile_lower(durs_sorted, 0.50),
                "p95_ms": _quantile_lower(durs_sorted, 0.95),
                "p95_note": "有效" if cnt >= MIN_ROUTE_P95_N else f"仅供观察 (n<{MIN_ROUTE_P95_N})",
                "slow_rate_pct": round(api_slow[route] * 100.0 / cnt, 1),
                "error_rate_pct": round(api_err[route] * 100.0 / cnt, 1),
            }
        )

    ui_summary = [
        {"page": pg, "action": act, "outcome": out, "count": cnt}
        for (pg, act, out), cnt in sorted(ui_actions.items(), key=lambda kv: -kv[1])
    ]
    ui_load_p50 = {
        pg: _quantile_lower(sorted(vals), 0.50)
        for pg, vals in sorted(ui_load_ms.items())
    }

    return {
        "window_beijing": f"{week_start.isoformat()} 00:00 ~ {(week_end + timedelta(days=1)).isoformat()} 00:00",
        "files_read": files_read,
        "records_read": records_read,
        "api_total_requests": sum(len(v) for v in api_by_route.values()),
        "api_error_classes": dict(api_err_cls),
        "api_routes": routes_summary,
        "ui_events": ui_summary,
        "ui_load_p50_ms_by_page": ui_load_p50,
    }


def apply_small_group_privacy(
    active_testers_n: int,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """隐私边界：活跃人数 < 5 时隐藏涉及人员的细分统计，防止交叉反推个人。"""
    if active_testers_n < MIN_GROUP_PRIVACY_N:
        return {
            "active_testers_n": active_testers_n,
            "small_group_suppressed": True,
            "reason": f"活跃人数 ({active_testers_n}) < {MIN_GROUP_PRIVACY_N}，按隐私规范隐藏人员相关明细与分布",
        }
    return {
        "active_testers_n": active_testers_n,
        "small_group_suppressed": False,
        **payload,
    }


def load_past_archives(
    reports_root: Path,
    current_week_id: str,
    group_id: str,
    metric_version: str = METRIC_VERSION,
    limit: int = 8,
) -> list[tuple[str, dict[str, Any]]]:
    """
    严格隔离历史基线归档：
    - 仅加载 week_id < current_week_id（排除当前周与未来周）；
    - 仅加载同 group_id、同 metric_version；
    - 排除 trial=True（试运行）与未完结周归档。
    """
    if not reports_root.exists():
        return []
    found: list[tuple[str, dict[str, Any]]] = []
    for d in sorted(reports_root.iterdir(), reverse=True):
        if not d.is_dir() or d.name.startswith(".") or d.name >= current_week_id:
            continue
        diag_path = d / "diagnostic.json"
        if not diag_path.exists():
            continue
        try:
            data = json.loads(diag_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        mf = data.get("manifest") or {}
        if mf.get("group_id") != group_id:
            continue
        if mf.get("metric_version") != metric_version:
            continue
        if mf.get("trial") is True:
            continue
        if mf.get("is_complete_week") is False:
            continue
        found.append((d.name, data))
        if len(found) >= limit:
            break
    return found


def enforce_full_report_privacy(diagnostic: dict[str, Any], active_testers_n: int) -> dict[str, Any]:
    """当组级活跃人数 < 5 时，对整份发给大模型的诊断 JSON 统一脱敏，防止通过流转/集中簇/历史产出反推个人。"""
    if active_testers_n >= MIN_GROUP_PRIVACY_N:
        diagnostic["manifest"]["small_group_suppressed"] = False
        return diagnostic

    suppressed_msg = f"活跃人数 ({active_testers_n}) < {MIN_GROUP_PRIVACY_N}，整份报告已隐藏人员相关统计"
    diagnostic["manifest"]["small_group_suppressed"] = True
    diagnostic["historical_revision_drift"] = {"small_group_suppressed": True, "reason": suppressed_msg}
    diagnostic["concentrated_completion_clusters_30d"] = {"small_group_suppressed": True, "reason": suppressed_msg}
    if isinstance(diagnostic.get("task_flow_health"), dict):
        diagnostic["task_flow_health"]["starter_vs_u_person_by"] = {
            "available": False,
            "small_group_suppressed": True,
            "note": suppressed_msg,
        }
    return diagnostic


# ---------- 数据库只读查询与原子归档 ----------


def _normalize_dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://").replace("postgresql+psycopg2://", "postgresql://")


def _get_git_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(PROJECT_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


async def _connect_readonly(dsn: str) -> asyncpg.Connection:
    conn = await asyncpg.connect(_normalize_dsn(dsn))
    await conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY;")
    return conn


async def _fetch_latest_etl_run_id(rconn: asyncpg.Connection) -> int | None:
    val = await rconn.fetchval("""
        SELECT run_id FROM meta.etl_run
        WHERE job_name = 'rd_lims_etl_samplemanager' AND status = 'SUCCESS'
        ORDER BY run_id DESC LIMIT 1;
    """)
    return int(val) if val is not None else None


async def run_diagnostic(
    group_id: str,
    as_of: date,
    reports_root: Path,
    telemetry_dir: Path,
    force: bool,
    trial: bool = False,
) -> Path:
    load_dotenv(BACKEND_DIR / ".env", override=False)
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    analytics_url = os.environ.get("ANALYTICS_DATABASE_URL", "")
    raw_url = os.environ.get("RAW_DATABASE_URL", "")
    if not analytics_url:
        raise RuntimeError("未配置 ANALYTICS_DATABASE_URL（请检查 .env / backend/.env 或环境变量）")

    iso_year, iso_week, iso_dow = as_of.isocalendar()
    week_id = f"{iso_year}-W{iso_week:02d}"
    week_start = as_of - timedelta(days=6)
    is_complete_week = (iso_dow == 7)  # 周日截止即对应完整周一至周日自然周

    out_dir = reports_root / week_id
    if out_dir.exists() and not force:
        raise FileExistsError(
            f"周报目录已存在且默认不可覆盖：{out_dir}（如需重跑请显式传入 --force）"
        )

    past_archives = load_past_archives(reports_root, week_id, group_id=group_id, metric_version=METRIC_VERSION, limit=8)
    prev_week_id = past_archives[0][0] if past_archives else None
    prev_diag = past_archives[0][1] if past_archives else None
    prev_methods = None
    if prev_week_id:
        p_ms = reports_root / prev_week_id / "method_snapshot.json"
        if p_ms.exists():
            prev_methods = json.loads(p_ms.read_text(encoding="utf-8"))

    # 查询前锁定最新 ETL 批次号，防止查询过程中 ETL 切换批次造成表间不一致
    etl_run_before: int | None = None
    if raw_url:
        r_pre = await _connect_readonly(raw_url)
        try:
            etl_run_before = await _fetch_latest_etl_run_id(r_pre)
        finally:
            await r_pre.close()

    aconn = await _connect_readonly(analytics_url)
    try:
        # 1. 方法字典全量快照
        method_rows = await aconn.fetch("""
            SELECT method_code, method_name,
                   CASE WHEN std_minutes IS NOT NULL THEN std_minutes::float8 ELSE NULL END AS std_minutes,
                   target_days
            FROM mart.dim_method
            ORDER BY method_code;
        """)
        method_snapshot = [dict(r) for r in method_rows]
        method_dict_hash = compute_method_dict_hash(method_snapshot)
        method_diff = diff_method_snapshots(prev_methods, method_snapshot)

        # 精确含当日的 90 天窗口（[as_of - 89d, as_of]）：分别统计缺标准工时与缺目标时限，并区分未建档 vs 已建档未定标
        win90_start = as_of - timedelta(days=89)
        missing_hours_rows = await aconn.fetch("""
            SELECT v.method_code,
                   COALESCE(m.method_name, v.method_name, v.method_code) AS method_name,
                   (m.method_code IS NOT NULL) AS in_method_dict,
                   COUNT(*)::int AS completed_tests_90d
            FROM mart.v_test_task_monitor v
            LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
            WHERE v.group_id = $1
              AND v.test_completed_dt >= $2::date
              AND v.test_completed_dt <  ($3::date + INTERVAL '1 day')
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
              AND (m.std_minutes IS NULL OR m.std_minutes <= 0)
            GROUP BY v.method_code, COALESCE(m.method_name, v.method_name, v.method_code), (m.method_code IS NOT NULL)
            ORDER BY completed_tests_90d DESC
            LIMIT 10;
        """, group_id, win90_start, as_of)
        top_missing_hours_methods = [dict(r) for r in missing_hours_rows]

        missing_target_summary = await aconn.fetchrow("""
            SELECT
                COUNT(*)::int AS total_completed_90d,
                COUNT(*) FILTER (WHERE m.std_minutes IS NULL OR m.std_minutes <= 0)::int AS missing_hours_tests_90d,
                COUNT(*) FILTER (WHERE m.method_code IS NULL)::int AS uncatalogued_tests_90d,
                COUNT(*) FILTER (WHERE m.target_days IS NULL OR m.target_days <= 0)::int AS missing_target_tests_90d,
                COUNT(DISTINCT v.method_code) FILTER (WHERE m.target_days IS NULL OR m.target_days <= 0)::int AS missing_target_methods_90d
            FROM mart.v_test_task_monitor v
            LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
            WHERE v.group_id = $1
              AND v.test_completed_dt >= $2::date
              AND v.test_completed_dt <  ($3::date + INTERVAL '1 day')
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U');
        """, group_id, win90_start, as_of)
        dict_gap_90d = {
            "window_completed_90d": f"{win90_start.isoformat()}..{as_of.isoformat()}",
            **dict(missing_target_summary),
        }

        # 2. 历史数据修订监测：重算「上一完整自然月」及「上周窗口 + 上周归档原窗口」
        cur_m_start = date(as_of.year, as_of.month, 1)
        prev_m_start = _prev_month_start(cur_m_start)
        prev_m_s, prev_m_e = _month_bounds(prev_m_start)
        prev_m_label = prev_m_start.strftime("%Y-%m")

        async def _period_totals(start_d: date, end_incl: date) -> dict[str, Any]:
            row = await aconn.fetchrow("""
                SELECT
                    COUNT(*)::int AS completed_tests,
                    ROUND(COALESCE(SUM(CASE WHEN m.std_minutes > 0 THEN m.std_minutes ELSE 0 END), 0)::numeric / 60.0, 2)::float8 AS std_hours,
                    COUNT(*) FILTER (WHERE m.std_minutes IS NULL OR m.std_minutes <= 0)::int AS missing_hours_tests
                FROM mart.v_test_task_monitor v
                LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
                WHERE v.group_id = $1
                  AND v.test_completed_dt >= $2::date
                  AND v.test_completed_dt <  ($3::date + INTERVAL '1 day')
                  AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
                  AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U');
            """, group_id, start_d, end_incl)
            return dict(row)

        prev_month_recalc = await _period_totals(prev_m_s, prev_m_e)
        last7_recalc = await _period_totals(week_start, as_of)
        prev7_start = week_start - timedelta(days=7)
        prev7_end = week_start - timedelta(days=1)
        prev7_recalc = await _period_totals(prev7_start, prev7_end)

        revision_drift: dict[str, Any] = {
            "prev_full_month": prev_m_label,
            "current_recalc": prev_month_recalc,
            "this_week_window": f"{week_start.isoformat()}..{as_of.isoformat()}",
            "this_week_recalc": last7_recalc,
            "prev_week_window": f"{prev7_start.isoformat()}..{prev7_end.isoformat()}",
            "prev_week_recalc": prev7_recalc,
            "delta_vs_prev_week_archive_month": None,
            "delta_vs_prev_week_archive_week": None,
        }
        if prev_diag and not (prev_diag.get("historical_revision_drift") or {}).get("small_group_suppressed"):
            prev_rd = prev_diag.get("historical_revision_drift") or {}
            if prev_rd.get("prev_full_month") == prev_m_label and prev_rd.get("current_recalc"):
                old = prev_rd["current_recalc"]
                revision_drift["delta_vs_prev_week_archive_month"] = {
                    "compared_period": prev_m_label,
                    "completed_tests_delta": prev_month_recalc["completed_tests"] - old.get("completed_tests", 0),
                    "std_hours_delta": round(prev_month_recalc["std_hours"] - old.get("std_hours", 0.0), 2),
                    "missing_hours_tests_delta": (
                        prev_month_recalc["missing_hours_tests"] - old.get("missing_hours_tests", 0)
                    ),
                }
            # 对比上周归档的当周窗口（即本周的 prev_week_window）
            old_w_win = prev_rd.get("this_week_window") or prev_rd.get("last7_window")
            old_w_val = prev_rd.get("this_week_recalc") or prev_rd.get("last7_recalc")
            if old_w_win == f"{prev7_start.isoformat()}..{prev7_end.isoformat()}" and old_w_val:
                revision_drift["delta_vs_prev_week_archive_week"] = {
                    "compared_window": old_w_win,
                    "completed_tests_delta": prev7_recalc["completed_tests"] - old_w_val.get("completed_tests", 0),
                    "std_hours_delta": round(prev7_recalc["std_hours"] - old_w_val.get("std_hours", 0.0), 2),
                }

        # 3. 评价样本代表性（近 30 天滚动严格按每条检项各自检毕月选历史 + 上一完整自然月）
        hist_start = date(prev_m_start.year - 1, prev_m_start.month, 1)
        hist_rows = await aconn.fetch("""
            SELECT v.group_id, v.method_code,
                   TO_CHAR(v.test_completed_dt, 'YYYY-MM') AS ym,
                   GREATEST(0, mart.fn_biz_days(v.assigned_dt::date, v.test_completed_dt::date))::int AS bd_ac,
                   COUNT(*)::int AS cnt
            FROM mart.v_test_task_monitor v
            WHERE v.group_id = $1
              AND v.assigned_dt IS NOT NULL
              AND v.test_completed_dt IS NOT NULL
              AND v.test_completed_dt::date >= v.assigned_dt::date
              AND v.test_completed_dt >= $2::date
              AND v.test_completed_dt <  ($3::date + INTERVAL '1 day')
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
            GROUP BY 1, 2, 3, 4;
        """, group_id, hist_start, as_of)
        hist_by_key_ym: dict[tuple[str, str], dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
        for r in hist_rows:
            hist_by_key_ym[(r["group_id"], r["method_code"])][r["ym"]][int(r["bd_ac"])] = int(r["cnt"])

        async def _eval_window_representativeness(start_d: date, end_incl: date) -> tuple[int, dict[str, Any]]:
            rows = await aconn.fetch("""
                SELECT v.test_id::text AS test_id,
                       v.group_id,
                       v.method_code,
                       TRIM(COALESCE(v.tester, '')) AS tester,
                       v.test_completed_dt::date AS completed_date,
                       CASE WHEN m.std_minutes IS NOT NULL THEN m.std_minutes::float8 ELSE NULL END AS std_minutes,
                       CASE WHEN v.assigned_dt IS NOT NULL AND v.test_completed_dt::date >= v.assigned_dt::date
                            THEN GREATEST(0, mart.fn_biz_days(v.assigned_dt::date, v.test_completed_dt::date))::int
                            ELSE NULL END AS bd_ac
                FROM mart.v_test_task_monitor v
                LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
                WHERE v.group_id = $1
                  AND v.test_completed_dt >= $2::date
                  AND v.test_completed_dt <  ($3::date + INTERVAL '1 day')
                  AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
                  AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U');
            """, group_id, start_d, end_incl)
            row_dicts = []
            for r in rows:
                d = dict(r)
                cd: date = d["completed_date"]
                d["eval_month"] = date(cd.year, cd.month, 1)
                row_dicts.append(d)

            active_testers = {r["tester"] for r in row_dicts if r["tester"]}
            total_n = len(row_dicts)
            total_hrs = round(sum((r["std_minutes"] or 0.0) for r in row_dicts if (r["std_minutes"] or 0) > 0) / 60.0, 2)
            with_hrs_n = sum(1 for r in row_dicts if r["std_minutes"] is not None and r["std_minutes"] > 0)
            hrs_cov_pct = round(with_hrs_n * 100.0 / total_n, 1) if total_n else 0.0

            sp = compute_cross_month_speed_and_cycle(row_dicts, hist_by_key_ym)
            speed_valid_n = sp["speed_valid_n"]
            speed_valid_cov_pct = round(speed_valid_n * 100.0 / total_n, 1) if total_n else 0.0
            fb_12m_pct = round(sp["speed_fallback_12m_n"] * 100.0 / speed_valid_n, 1) if speed_valid_n else 0.0

            method_hrs: Counter[str] = Counter()
            for r in row_dicts:
                if r["std_minutes"] and r["std_minutes"] > 0:
                    method_hrs[r["method_code"]] += r["std_minutes"] / 60.0
            max_method_pct = round(max(method_hrs.values()) * 100.0 / total_hrs, 1) if (method_hrs and total_hrs > 0) else 0.0

            return len(active_testers), apply_small_group_privacy(
                len(active_testers),
                {
                    "window": f"{start_d.isoformat()}..{end_incl.isoformat()}",
                    "total_completed_tests": total_n,
                    "total_std_hours": total_hrs,
                    "hours_coverage_pct": hrs_cov_pct,
                    "speed_valid_n": speed_valid_n,
                    "speed_valid_coverage_pct": speed_valid_cov_pct,
                    "fallback_12m_pct": fb_12m_pct,
                    "low_hist_hours_pct": sp["low_hist_hours_pct"],
                    "max_single_method_hours_pct": max_method_pct,
                    "slow_evaluable_n": sp["slow_evaluable_n"],
                    "slow_test_n": sp["slow_test_n"],
                    "speed_percentile_median": sp["speed_percentile_median"],
                    "cycle_median_days": sp["actual_cycle_median_days"],
                    "cycle_p90_days": sp["cycle_p90_days"],
                },
            )

        _, rep_prev_month = await _eval_window_representativeness(prev_m_s, prev_m_e)
        rolling_active_n, rep_rolling_30d = await _eval_window_representativeness(
            as_of - timedelta(days=29), as_of
        )

        # 4. 任务流转健康度（严格按截止日次日零点还原历史结存，并强校验三项之和 == 在手总数）
        flow_row = await aconn.fetchrow("""
            WITH open_tests AS (
                SELECT v.test_id, v.assigned_dt, v.test_completed_dt, v.sample_received_dt,
                       COALESCE(m.target_days, 14) AS target_days
                FROM mart.v_test_task_monitor v
                LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
                WHERE v.group_id = $1
                  AND v.sample_received_dt IS NOT NULL
                  AND v.sample_received_dt < ($2::date + INTERVAL '1 day')
                  AND (v.test_authorised_dt IS NULL OR v.test_authorised_dt >= ($2::date + INTERVAL '1 day'))
                  AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
                  AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
            )
            SELECT
                COUNT(*)::int AS total_open_n,
                COUNT(*) FILTER (
                    WHERE (test_completed_dt IS NULL OR test_completed_dt >= ($2::date + INTERVAL '1 day'))
                      AND (assigned_dt IS NULL OR assigned_dt >= ($2::date + INTERVAL '1 day'))
                )::int AS unassigned_backlog_n,
                COUNT(*) FILTER (
                    WHERE (test_completed_dt IS NULL OR test_completed_dt >= ($2::date + INTERVAL '1 day'))
                      AND assigned_dt IS NOT NULL
                      AND assigned_dt < ($2::date + INTERVAL '1 day')
                )::int AS assigned_inprogress_n,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL
                      AND test_completed_dt < ($2::date + INTERVAL '1 day')
                )::int AS pending_auth_n,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) <= 3
                )::int AS pending_auth_0_3d,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) BETWEEN 4 AND 7
                )::int AS pending_auth_4_7d,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) BETWEEN 8 AND 14
                )::int AS pending_auth_8_14d,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) > 14
                )::int AS pending_auth_gt_14d
            FROM open_tests;
        """, group_id, as_of)

        total_open_n = int(flow_row["total_open_n"] or 0)
        unassigned_n = int(flow_row["unassigned_backlog_n"] or 0)
        inprogress_n = int(flow_row["assigned_inprogress_n"] or 0)
        pending_auth_n = int(flow_row["pending_auth_n"] or 0)
        task_conservation_ok = (unassigned_n + inprogress_n + pending_auth_n == total_open_n)
        if not task_conservation_ok:
            raise AssertionError(
                f"历史结存三项不守恒：{unassigned_n} + {inprogress_n} + {pending_auth_n} != {total_open_n}"
            )

        overdue_at_assign_row = await aconn.fetchrow("""
            SELECT
                COUNT(*)::int AS assigned_30d_n,
                COUNT(*) FILTER (
                    WHERE mart.fn_biz_days(v.sample_received_dt::date, v.assigned_dt::date) > COALESCE(m.target_days, 14)
                )::int AS already_overdue_at_assign_n
            FROM mart.v_test_task_monitor v
            LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
            WHERE v.group_id = $1
              AND v.assigned_dt >= ($2::date - INTERVAL '29 days')
              AND v.assigned_dt <  ($2::date + INTERVAL '1 day')
              AND v.sample_received_dt IS NOT NULL
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U');
        """, group_id, as_of)
        a30 = int(overdue_at_assign_row["assigned_30d_n"] or 0)
        ao30 = int(overdue_at_assign_row["already_overdue_at_assign_n"] or 0)

        sd_row = await aconn.fetchrow("""
            SELECT
                COUNT(*)::int AS total_all,
                COUNT(*) FILTER (WHERE group_id = $1)::int AS total_group,
                COUNT(*) FILTER (
                    WHERE source_deleted_at >= $2::date AND source_deleted_at < ($3::date + INTERVAL '1 day')
                )::int AS newly_marked_7d_all,
                COUNT(*) FILTER (
                    WHERE group_id = $1 AND source_deleted_at >= $2::date AND source_deleted_at < ($3::date + INTERVAL '1 day')
                )::int AS newly_marked_7d_group
            FROM mart.v_test_source_deleted;
        """, group_id, week_start, as_of)
        source_deleted_total = int(sd_row["total_all"] or 0)
        source_deleted_group = int(sd_row["total_group"] or 0)
        source_deleted_7d_all = int(sd_row["newly_marked_7d_all"] or 0)
        source_deleted_7d_group = int(sd_row["newly_marked_7d_group"] or 0)

        # 5. 观察项「集中检毕簇」（近 30 天 TT7 检毕样本，双口径并列）
        cluster_rows = await aconn.fetch("""
            SELECT TRIM(COALESCE(v.tester, '')) AS tester,
                   v.method_code,
                   v.test_completed_dt
            FROM mart.v_test_task_monitor v
            WHERE v.group_id = $1
              AND v.test_completed_dt >= ($2::date - INTERVAL '29 days')
              AND v.test_completed_dt <  ($2::date + INTERVAL '1 day')
              AND v.tester IS NOT NULL AND TRIM(v.tester) <> ''
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U');
        """, group_id, as_of)
        clusters = compute_concentrated_clusters(
            [(r["tester"], r["method_code"], r["test_completed_dt"]) for r in cluster_rows],
            window_minutes=10,
        )
    finally:
        await aconn.close()

    # 6. 读取 cmc_rd 只读元数据（ETL 对账独立健康度 + 查询前后批次一致性 + starter vs u_person_by）
    etl_health: dict[str, Any] = {"available": False, "note": "RAW_DATABASE_URL 未配置"}
    starter_mismatch: dict[str, Any] = {"available": False, "note": "需要 cmc_rd.raw_rd_lims_samplemanager.test 只读权限"}
    latest_run_id = None
    latest_run_finished_at = None
    latest_run_status = None
    etl_fresh_24h = None
    etl_run_consistent = True

    if raw_url:
        rconn = await _connect_readonly(raw_url)
        try:
            etl_run_after = await _fetch_latest_etl_run_id(rconn)
            if etl_run_before is not None and etl_run_after is not None and etl_run_before != etl_run_after:
                etl_run_consistent = False
                if not trial:
                    raise RuntimeError(
                        f"查询期间检测到 ETL 批次切换（{etl_run_before} → {etl_run_after}），拒绝生成跨批次正式快照，请稍后重试"
                    )

            run_rows = await rconn.fetch("""
                SELECT run_id, status, run_started_at, run_finished_at, rows_read, rows_written, message
                FROM meta.etl_run
                WHERE job_name = 'rd_lims_etl_samplemanager'
                  AND run_started_at >= (NOW() - INTERVAL '7 days')
                ORDER BY run_id DESC;
            """)
            runs = [dict(r) for r in run_rows]
            latest = await rconn.fetchrow("""
                SELECT run_id, status, run_finished_at
                FROM meta.etl_run
                WHERE job_name = 'rd_lims_etl_samplemanager' AND status = 'SUCCESS'
                ORDER BY run_id DESC
                LIMIT 1;
            """)
            hours_since = None
            if latest:
                latest_run_id = int(latest["run_id"])
                latest_run_status = str(latest["status"])
                if latest["run_finished_at"]:
                    latest_run_finished_at = latest["run_finished_at"].isoformat()
                    delta_h = (datetime.now(timezone.utc) - latest["run_finished_at"].astimezone(timezone.utc)).total_seconds() / 3600.0
                    hours_since = round(delta_h, 2)
                    etl_fresh_24h = delta_h <= 24.0

            parsed = parse_etl_reconcile_runs(runs, etl_fresh_24h=etl_fresh_24h)
            etl_health = {
                "available": True,
                "latest_run_id": latest_run_id,
                "latest_run_status": latest_run_status,
                "latest_run_finished_at": latest_run_finished_at,
                "hours_since_last_run": hours_since,
                "source_deleted_total": source_deleted_total,
                "source_deleted_in_group": source_deleted_group,
                "source_deleted_marked_in_week_all": source_deleted_7d_all,
                "source_deleted_marked_in_week_group": source_deleted_7d_group,
                **parsed,
            }
            try:
                mm = await rconn.fetchrow("""
                    SELECT
                        COUNT(*)::int AS total_30d,
                        COUNT(*) FILTER (
                            WHERE NULLIF(TRIM(COALESCE(starter, '')), '') IS NOT NULL
                              AND NULLIF(TRIM(COALESCE(u_person_by, '')), '') IS NOT NULL
                        )::int AS comparable_30d,
                        COUNT(*) FILTER (
                            WHERE NULLIF(TRIM(COALESCE(starter, '')), '') IS NOT NULL
                              AND NULLIF(TRIM(COALESCE(u_person_by, '')), '') IS NOT NULL
                              AND TRIM(starter) <> TRIM(u_person_by)
                        )::int AS mismatch_n
                    FROM raw_rd_lims_samplemanager.test
                    WHERE group_id = $1
                      AND date_completed >= ($2::date - INTERVAL '29 days')
                      AND date_completed <  ($2::date + INTERVAL '1 day')
                      AND UPPER(COALESCE(status, '')) NOT IN ('X', 'U');
                """, group_id, as_of)
                tot = int(mm["total_30d"] or 0)
                comp = int(mm["comparable_30d"] or 0)
                mis = int(mm["mismatch_n"] or 0)
                starter_mismatch = {
                    "available": True,
                    "total_30d": tot,
                    "comparable_30d": comp,
                    "missing_field_30d": tot - comp,
                    "mismatch_n": mis,
                    "mismatch_pct_comparable": round(mis * 100.0 / comp, 2) if comp else 0.0,
                    "mismatch_pct_total": round(mis * 100.0 / tot, 2) if tot else 0.0,
                }
            except Exception as e:
                starter_mismatch = {"available": False, "note": f"跳过 raw.test 核对（{type(e).__name__}）"}
        finally:
            await rconn.close()

    task_flow_health = {
        "as_of": as_of.isoformat(),
        "total_open_n": total_open_n,
        "unassigned_backlog_n": unassigned_n,
        "assigned_inprogress_n": inprogress_n,
        "pending_auth_n": pending_auth_n,
        "conservation_ok": task_conservation_ok,
        "pending_auth_age_workdays": {
            "0_3d": int(flow_row["pending_auth_0_3d"] or 0),
            "4_7d": int(flow_row["pending_auth_4_7d"] or 0),
            "8_14d": int(flow_row["pending_auth_8_14d"] or 0),
            "gt_14d": int(flow_row["pending_auth_gt_14d"] or 0),
        },
        "assigned_30d_n": a30,
        "assigned_already_overdue_n": ao30,
        "assigned_already_overdue_pct": round(ao30 * 100.0 / a30, 1) if a30 else 0.0,
        "starter_vs_u_person_by": starter_mismatch,
    }

    # 7. 匿名产品遥测汇总（严格按统计周北京时间过滤）
    telemetry_summary = aggregate_telemetry_logs(telemetry_dir, week_start=week_start, week_end=as_of)

    # 8. 8 周比较基线（同组、同版本、仅正式完整周）
    baseline_weeks_n = len(past_archives)
    baseline_note = (
        f"已满 8 周正式基线 ({baseline_weeks_n}/8)"
        if baseline_weeks_n >= 8
        else f"基线积累中 ({baseline_weeks_n}/8 周，已排除试运行归档)"
    )

    def _baseline_median(path_fn) -> float | None:
        vals = []
        for _, d in past_archives:
            v = path_fn(d)
            if isinstance(v, (int, float)):
                vals.append(float(v))
        return round(float(statistics.median(vals)), 2) if vals else None

    comparison_baseline = {
        "prev_week_id": prev_week_id,
        "baseline_weeks_available": baseline_weeks_n,
        "baseline_status": baseline_note,
        "metrics": {
            "rolling30d_hours_coverage_pct": {
                "label": "近30天工时覆盖率(%)",
                "current": rep_rolling_30d.get("hours_coverage_pct"),
                "prev_week": (prev_diag or {}).get("representativeness_rolling_30d", {}).get("hours_coverage_pct"),
                "median_8w": _baseline_median(lambda d: d.get("representativeness_rolling_30d", {}).get("hours_coverage_pct")),
            },
            "unassigned_backlog_n": {
                "label": "未分配积压(项)",
                "current": unassigned_n,
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("unassigned_backlog_n"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("unassigned_backlog_n")),
            },
            "assigned_inprogress_n": {
                "label": "已分配待检(项)",
                "current": inprogress_n,
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("assigned_inprogress_n"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("assigned_inprogress_n")),
            },
            "pending_auth_n": {
                "label": "检毕待授权(项)",
                "current": pending_auth_n,
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("pending_auth_n"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("pending_auth_n")),
            },
            "assigned_already_overdue_pct": {
                "label": "分配时已超时限(%)",
                "current": task_flow_health["assigned_already_overdue_pct"],
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("assigned_already_overdue_pct"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("assigned_already_overdue_pct")),
            },
            "source_deleted_total": {
                "label": "源端删项软隔离存量(项)",
                "current": source_deleted_total,
                "prev_week": (prev_diag or {}).get("etl_reconcile_health", {}).get("source_deleted_total"),
                "median_8w": _baseline_median(lambda d: d.get("etl_reconcile_health", {}).get("source_deleted_total")),
            },
        },
    }

    manifest = {
        "week_id": week_id,
        "week_start": week_start.isoformat(),
        "as_of": as_of.isoformat(),
        "is_complete_week": is_complete_week,
        "trial": bool(trial or not is_complete_week),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "group_id": group_id,
        "etl_run_id": latest_run_id,
        "etl_finished_at": latest_run_finished_at,
        "etl_status": latest_run_status,
        "git_sha": _get_git_sha(),
        "metric_version": METRIC_VERSION,
        "method_dict_hash": method_dict_hash,
        "integrity_checks": {
            "etl_fresh_24h": etl_fresh_24h,
            "etl_run_consistent": etl_run_consistent,
            "reconcile_status": etl_health.get("reconcile_status", "unknown"),
            "reconcile_healthy": etl_health.get("reconcile_healthy"),
            "task_conservation_ok": task_conservation_ok,
            "method_dict_changed": bool(method_diff["added"] or method_diff["removed"] or method_diff["changed"]),
            "prev_week_archive_found": prev_week_id is not None,
        },
    }

    diagnostic = {
        "manifest": manifest,
        "method_dict_diff": method_diff,
        "dict_gap_90d": dict_gap_90d,
        "top_missing_std_minutes_methods_90d": top_missing_hours_methods,
        "historical_revision_drift": revision_drift,
        "representativeness_prev_full_month": rep_prev_month,
        "representativeness_rolling_30d": rep_rolling_30d,
        "task_flow_health": task_flow_health,
        "etl_reconcile_health": etl_health,
        "concentrated_completion_clusters_30d": clusters,
        "anonymous_telemetry_7d": telemetry_summary,
        "comparison_baseline": comparison_baseline,
    }
    diagnostic = enforce_full_report_privacy(diagnostic, rolling_active_n)

    # 原子落盘：先写临时目录并校验 JSON 可读，设 0750/0640 权限，再一次性切换至正式目录
    reports_root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(reports_root, 0o750)
    except OSError:
        pass
    tmp_dir = reports_root / f".tmp_{week_id}_{os.getpid()}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        files_to_write = {
            "manifest.json": json.dumps(diagnostic["manifest"], ensure_ascii=False, indent=2) + "\n",
            "method_snapshot.json": json.dumps(method_snapshot, ensure_ascii=False, indent=2) + "\n",
            "diagnostic.json": json.dumps(diagnostic, ensure_ascii=False, indent=2) + "\n",
            "diagnostic.md": render_markdown(diagnostic),
        }
        for fname, content in files_to_write.items():
            fp = tmp_dir / fname
            fp.write_text(content, encoding="utf-8")
            if fname.endswith(".json"):
                json.loads(fp.read_text(encoding="utf-8"))
            try:
                os.chmod(fp, 0o640)
            except OSError:
                pass
        try:
            os.chmod(tmp_dir, 0o750)
        except OSError:
            pass
        if out_dir.exists() and force:
            shutil.rmtree(out_dir)
        os.replace(tmp_dir, out_dir)
    except Exception:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return out_dir


def render_markdown(diag: dict[str, Any]) -> str:
    """严格从同一份 diagnostic.json 生成人类与大模型共读的中文周报。"""
    m = diag["manifest"]
    md_diff = diag["method_dict_diff"]
    gap = diag.get("dict_gap_90d") or {}
    rev = diag["historical_revision_drift"]
    rep_m = diag["representativeness_prev_full_month"]
    rep_30 = diag["representativeness_rolling_30d"]
    flow = diag["task_flow_health"]
    etl = diag["etl_reconcile_health"]
    cl = diag["concentrated_completion_clusters_30d"]
    tel = diag["anonymous_telemetry_7d"]
    base = diag["comparison_baseline"]

    trial_tag = " [试运行/非完整周]" if m.get("trial") else ""
    lines = [
        f"# CMC R&D LIMS 看板周度诊断报告 · {m['week_id']}{trial_tag}",
        "",
        f"> 统计周：`{m['week_start']} ~ {m['as_of']}`（{'完整自然周' if m.get('is_complete_week') else '非完整周'}）｜ 检验组：`{m['group_id']}` ｜ ETL 批次：`{m['etl_run_id']}` ｜ 代码版本：`{m['git_sha']}` ｜ 指标版本：`{m['metric_version']}` ｜ 方法字典哈希：`{m['method_dict_hash']}`",
        f"> 基线状态：{base['baseline_status']}（上周正式归档：`{base['prev_week_id'] or '无'}`）",
        "",
        "## 0. 核心指标周度对比（本周 vs 上周 vs 8 周中位数）",
        "",
        "| 指标 | 本周 | 上周正式值 | 8 周中位数 |",
        "|---|---:|---:|---:|",
    ]
    for item in (base.get("metrics") or {}).values():
        cur_v = "—" if item.get("current") is None else item["current"]
        prev_v = "—" if item.get("prev_week") is None else item["prev_week"]
        med_v = "—" if item.get("median_8w") is None else item["median_8w"]
        lines.append(f"| {item['label']} | {cur_v} | {prev_v} | {med_v} |")

    lines.extend([
        "",
        "## 1. 数据快照、方法字典变更与 90 天缺口",
        f"- 当前方法字典总数：**{md_diff['total_methods']}** 项",
    ])
    if md_diff["baseline_missing"]:
        lines.append("- 上周正式方法快照不存在，本周作为初始基准归档。")
    else:
        lines.append(
            f"- 较上周变更：新增 {len(md_diff['added'])} 项，移除 {len(md_diff['removed'])} 项，修改工时/时限 {len(md_diff['changed'])} 项。"
        )
        for ch in md_diff["changed"]:
            lines.append(
                f"  - `{ch['method_code']}`: `std_minutes` {ch['std_minutes_before']} → {ch['std_minutes_after']}，`target_days` {ch['target_days_before']} → {ch['target_days_after']}"
            )
    if gap:
        lines.append(
            f"- 近 90 天检毕缺口（`{gap.get('window_completed_90d')}`，共 {gap.get('total_completed_90d')} 项）："
            f"缺标准工时 **{gap.get('missing_hours_tests_90d')}** 项（其中未建档 {gap.get('uncatalogued_tests_90d')} 项），"
            f"缺全流程目标时限 **{gap.get('missing_target_tests_90d')}** 项（涉及 {gap.get('missing_target_methods_90d')} 个方法）。"
        )
    if diag["top_missing_std_minutes_methods_90d"]:
        lines.append("- 近 90 天缺失标准工时 TOP 方法：")
        for item in diag["top_missing_std_minutes_methods_90d"][:5]:
            tag = "已建档未定标" if item.get("in_method_dict") else "未建档"
            lines.append(f"  - `{item['method_code']}`（{tag}）: {item['completed_tests_90d']} 项")

    lines.extend(["", "## 2. 历史数据修订监测"])
    if rev.get("small_group_suppressed"):
        lines.append(f"- {rev['reason']}")
    else:
        lines.extend([
            f"- 上一完整自然月（`{rev['prev_full_month']}`）当前重算：检毕 **{rev['current_recalc']['completed_tests']}** 项，标准工时 **{rev['current_recalc']['std_hours']} h**，缺工时 **{rev['current_recalc']['missing_hours_tests']}** 项。",
            f"- 本统计周（`{rev['this_week_window']}`）：检毕 **{rev['this_week_recalc']['completed_tests']}** 项 / **{rev['this_week_recalc']['std_hours']} h**；上一周（`{rev['prev_week_window']}`）：检毕 **{rev['prev_week_recalc']['completed_tests']}** 项 / **{rev['prev_week_recalc']['std_hours']} h**。",
        ])
        dm = rev.get("delta_vs_prev_week_archive_month")
        dw = rev.get("delta_vs_prev_week_archive_week")
        if dm:
            lines.append(
                f"- 较上周正式归档的上月漂移（`{dm['compared_period']}`）：检项差 `{dm['completed_tests_delta']:+d}`，工时差 `{dm['std_hours_delta']:+.2f} h`，缺工时差 `{dm['missing_hours_tests_delta']:+d}`。"
            )
        if dw:
            lines.append(
                f"- 较上周正式归档的同周漂移（`{dw['compared_window']}`）：检项差 `{dw['completed_tests_delta']:+d}`，工时差 `{dw['std_hours_delta']:+.2f} h`。"
            )
        if not dm and not dw:
            lines.append("- 暂无可对比的上周正式归档，首个完整周归档后自动输出历史漂移差值。")

    lines.extend(["", "## 3. 评价样本代表性（组级汇总，跨月窗口按各检项检毕月选历史）"])
    for title, rep in [("上一完整自然月", rep_m), ("近 30 天滚动", rep_30)]:
        if rep.get("small_group_suppressed"):
            lines.append(f"- **{title}**：{rep['reason']}")
        else:
            lines.append(
                f"- **{title}**（`{rep['window']}`，活跃 {rep['active_testers_n']} 人）："
                f"检毕 **{rep['total_completed_tests']}** 项 / **{rep['total_std_hours']} h**，"
                f"工时覆盖 **{rep['hours_coverage_pct']}%**，速度有效覆盖 **{rep['speed_valid_coverage_pct']}%**，"
                f"12M 回退率 **{rep['fallback_12m_pct']}%**，低可信历史工时占比 **{rep['low_hist_hours_pct']}%**，"
                f"最大单方法权重 **{rep['max_single_method_hours_pct']}%**，慢件 **{rep['slow_test_n']}/{rep.get('slow_evaluable_n', '—')}** 项（已含缺工时慢件），组级速度中位 **{int(round(rep['speed_percentile_median']*100)) if rep.get('speed_percentile_median') is not None else '—'}%**。"
            )

    age = flow["pending_auth_age_workdays"]
    mm = flow["starter_vs_u_person_by"]
    if mm.get("available"):
        mm_txt = (
            f"双字段齐全分母 {mm['mismatch_n']}/{mm['comparable_30d']}（**{mm['mismatch_pct_comparable']}%**），"
            f"全量分母 {mm['mismatch_pct_total']}%，另缺字段 {mm['missing_field_30d']} 项"
        )
    else:
        mm_txt = mm.get("note", "未采集")
    lines.extend([
        "",
        "## 4. 任务流转健康度（截至统计期末，严格守恒）",
        f"- 在手总计：**{flow['total_open_n']}** 项（守恒校验：`{'通过' if flow.get('conservation_ok') else '异常'}`）",
        f"  - 未分配积压（团队管理）：**{flow['unassigned_backlog_n']}** 项",
        f"  - 已分配待检（个人待办）：**{flow['assigned_inprogress_n']}** 项",
        f"  - 检毕待授权（复核环节）：**{flow['pending_auth_n']}** 项（龄期工作日：0–3d={age['0_3d']}，4–7d={age['4_7d']}，8–14d={age['8_14d']}，>14d={age['gt_14d']}）",
        f"- 近 30 天分配时已超全流程时限：{flow['assigned_already_overdue_n']}/{flow['assigned_30d_n']}（**{flow['assigned_already_overdue_pct']}%**）",
        f"- 近 30 天接单人 vs 开检人不一致率（`starter != u_person_by`）：{mm_txt}",
        "",
        "## 5. ETL 与源端删项对账独立健康度（近 7 天）",
    ])
    if etl.get("available"):
        ro = etl["reconcile_outcomes"]
        lines.extend([
            f"- 最新成功批次：`run_id={etl['latest_run_id']}`，距今 `{etl['hours_since_last_run']} h`，对账状态：`{etl['reconcile_status']}`",
            f"- 近 7 天 ETL 运行 {etl['runs_total_7d']} 次（状态分布：`{etl['etl_status_counts']}`）",
            f"- 对账独立结果：applied={ro['applied']}，dry_run={ro['dry_run']}，aborted={ro['aborted']}，error={ro['error']}，skipped/无记录={ro['skipped_or_unrecorded']}；主任务消息记录新增={etl['newly_marked_deleted_in_etl_msg_7d']}、恢复={etl['resurrected_in_etl_msg_7d']}",
            f"- 审计视图 `mart.v_test_source_deleted`：当前总存量全库 **{etl['source_deleted_total']}** 项（本组 **{etl['source_deleted_in_group']}** 项）；本统计周内标记全库 **{etl['source_deleted_marked_in_week_all']}** 项（本组 **{etl['source_deleted_marked_in_week_group']}** 项）",
        ])
    else:
        lines.append(f"- {etl.get('note', '不可用')}")

    lines.extend(["", "## 6. 观察项：集中检毕簇（近 30 天，不进入工时与速度评价）"])
    if cl.get("small_group_suppressed"):
        lines.append(f"- {cl['reason']}")
    else:
        c1, c2 = cl["consecutive_10m"], cl["fixed_window_10m"]
        lines.extend([
            f"- 样本总量：{cl['total_completed_tests']} 项检毕记录（仅作现象观察，需业务抽检验证是否同批上机）",
            f"- 连续 10 分钟间隔口径：{c1['cluster_count']} 簇，覆盖 {c1['clustered_tests_n']} 项（**{c1['clustered_pct']}%**），簇规模中位 {c1['median_cluster_size']} / P90 {c1['p90_cluster_size']}",
            f"- 簇首条 10 分钟固定窗口口径：{c2['cluster_count']} 簇，覆盖 {c2['clustered_tests_n']} 项（**{c2['clustered_pct']}%**），簇规模中位 {c2['median_cluster_size']} / P90 {c2['p90_cluster_size']}",
        ])

    lines.extend([
        "",
        "## 7. 匿名产品遥测与接口性能（按统计周北京时间过滤）",
        f"- 统计窗：`{tel['window_beijing']}`；扫描文件 {tel['files_read']} 个，命中 {tel['records_read']} 条记录（全站 API 请求 {tel['api_total_requests']} 次，错误分布：`{tel['api_error_classes']}`）。",
    ])
    if tel["api_routes"]:
        lines.append("")
        lines.append("| 路由模板 | 请求数 | P50 (ms) | P95 (ms) | P95 可信度 | 慢请求率 | 错误率 |")
        lines.append("|---|---:|---:|---:|---|---:|---:|")
        for r in tel["api_routes"][:12]:
            lines.append(
                f"| `{r['route']}` | {r['count']} | {r['p50_ms']} | {r['p95_ms']} | {r['p95_note']} | {r['slow_rate_pct']}% | {r['error_rate_pct']}% |"
            )
    if tel["ui_events"]:
        lines.append("")
        lines.append("- 前端页面匿名交互汇总（与全站 API 分开统计，Top 10）：")
        for ev in tel["ui_events"][:10]:
            lines.append(f"  - `{ev['page']}` · `{ev['action']}` ({ev['outcome']}): {ev['count']} 次")

    lines.extend([
        "",
        "---",
        "*评审提醒：根据 `docs/iteration_governance.md`，普通指标须连续 2 周同方向偏离且达业务影响门槛才进入改进清单；证据不足时请明确输出「继续观察」，禁止为了交付报告制造改进需求。*",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="CMC R&D LIMS 看板只读周度诊断与历史快照生成器")
    parser.add_argument("--group", default="TT7", help="目标检验组（默认 TT7）")
    parser.add_argument(
        "--as-of",
        default=None,
        help="统计周截止日 YYYY-MM-DD（默认最近一个已完结周日，即完整周一至周日自然周）",
    )
    parser.add_argument("--reports-dir", default=str(REPORTS_ROOT), help="周报归档根目录（默认 reports/）")
    parser.add_argument("--telemetry-dir", default=str(TELEMETRY_DIR), help="匿名遥测 JSONL 目录（默认 logs/）")
    parser.add_argument("--trial", action="store_true", help="标记为试运行归档（不纳入正式 8 周基线）")
    parser.add_argument("--force", action="store_true", help="显式允许覆盖已存在的同周周报")
    args = parser.parse_args()

    as_of = date.fromisoformat(args.as_of) if args.as_of else default_last_completed_sunday()
    out_dir = asyncio.run(
        run_diagnostic(
            group_id=args.group,
            as_of=as_of,
            reports_root=Path(args.reports_dir),
            telemetry_dir=Path(args.telemetry_dir),
            force=args.force,
            trial=args.trial,
        )
    )
    print(f"周度诊断归档已生成：{out_dir}")


if __name__ == "__main__":
    main()
