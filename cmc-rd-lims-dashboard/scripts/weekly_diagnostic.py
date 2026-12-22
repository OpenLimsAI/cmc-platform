#!/usr/bin/env python3
"""
CMC R&D LIMS 看板 · 只读周度诊断与历史快照引擎 (V1.0)
=========================================================
设计依据：与 GPT 交叉验证收敛的迭代治理规范（见 docs/iteration_governance.md）。
定位：
  - 严格只读（连接强制 SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY），不写任何业务库表；
  - 每次运行在 reports/<YYYY-Www>/ 下生成 4 个不可变归档文件：
      1. manifest.json        — 数据快照身份、ETL 批次、代码版本、字典哈希、完整性校验
      2. method_snapshot.json — 当前 mart.dim_method 方法字典全量快照（防补录导致历史工时静默漂移）
      3. diagnostic.json      — 六模块全量结构化诊断结果（大模型与人工评审的唯一计算依据）
      4. diagnostic.md        — 严格由同一份 diagnostic.json 渲染的中文周报
  - 默认拒绝覆盖已有周报（防止篡改历史归档），仅在显式传 --force 时覆盖。

用法：
  backend/.venv/bin/python scripts/weekly_diagnostic.py
  backend/.venv/bin/python scripts/weekly_diagnostic.py --group TT7 --as-of 2026-12-22
"""
from __future__ import annotations

import argparse
import asyncio
import calendar
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.telemetry import METRIC_VERSION, TELEMETRY_DIR  # noqa: E402
from app.services.lims.tester_service import (  # noqa: E402
    compute_period_speed_and_cycle,
    select_method_history,
)

REPORTS_ROOT = PROJECT_ROOT / "reports"
MIN_GROUP_PRIVACY_N = 5
MIN_ROUTE_P95_N = 100


def _month_bounds(month_first: date) -> tuple[date, date]:
    last_day = calendar.monthrange(month_first.year, month_first.month)[1]
    return month_first, date(month_first.year, month_first.month, last_day)


def _prev_month_start(d: date) -> date:
    if d.month == 1:
        return date(d.year - 1, 12, 1)
    return date(d.year, d.month - 1, 1)


# ---------- 纯函数：方法字典对比、对账解析、集中检毕簇、遥测聚合 ----------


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


def parse_etl_reconcile_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """独立解析近 7 天每次 ETL 运行的 source-delete 对账状态（不以主流程 SUCCESS 替代）。"""
    status_counts = Counter()
    reconcile_counts = Counter()
    newly_deleted_sum = 0
    resurrected_sum = 0
    abnormal_runs: list[dict[str, Any]] = []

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
            m_del = re.search(r"deleted=(\d+),\s*resurrected=(\d+)", msg) or re.search(
                r"reconcile=applied\(del=(\d+),res=(\d+)\)", msg
            )
            if m_del:
                newly_deleted_sum += int(m_del.group(1))
                resurrected_sum += int(m_del.group(2))
        else:
            reconcile_counts["skipped_or_unrecorded"] += 1

        if st != "SUCCESS":
            abnormal_runs.append({"run_id": r["run_id"], "kind": f"etl_{st.lower()}", "status": st})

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
        "newly_marked_deleted_7d": newly_deleted_sum,
        "resurrected_7d": resurrected_sum,
        "abnormal_runs": abnormal_runs[:10],
        "reconcile_healthy": (
            reconcile_counts["aborted"] == 0
            and reconcile_counts["error"] == 0
            and status_counts.get("FAILED", 0) == 0
        ),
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
        # 口径 1：连续间隔 <= 10 分钟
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

        # 口径 2：簇首条起算固定 10 分钟窗口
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
    as_of: date,
    lookback_days: int = 7,
) -> dict[str, Any]:
    """汇总近 7 天匿名 JSONL 遥测（仅 P50/P95/慢请求率/错误率及 UI 动作结果，绝无个人明细）。"""
    start_d = as_of - timedelta(days=lookback_days - 1)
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
                    if fd < start_d or fd > as_of:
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
        "window_days": lookback_days,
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
    representativeness: dict[str, Any],
) -> dict[str, Any]:
    """隐私边界：涉及人员的业务汇总若活跃人数 < 5，隐藏细分分布防止交叉反推个人。"""
    if active_testers_n < MIN_GROUP_PRIVACY_N:
        return {
            "active_testers_n": active_testers_n,
            "small_group_suppressed": True,
            "reason": f"活跃人数 ({active_testers_n}) < {MIN_GROUP_PRIVACY_N}，按隐私规范隐藏细分评价统计",
        }
    return {
        "active_testers_n": active_testers_n,
        "small_group_suppressed": False,
        **representativeness,
    }


# ---------- 数据库只读查询与归档读写 ----------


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


def _load_past_archives(reports_root: Path, current_week_id: str, limit: int = 8) -> list[tuple[str, dict[str, Any]]]:
    if not reports_root.exists():
        return []
    found: list[tuple[str, dict[str, Any]]] = []
    for d in sorted(reports_root.iterdir(), reverse=True):
        if not d.is_dir() or d.name == current_week_id:
            continue
        diag_path = d / "diagnostic.json"
        if diag_path.exists():
            try:
                found.append((d.name, json.loads(diag_path.read_text(encoding="utf-8"))))
            except Exception:
                continue
        if len(found) >= limit:
            break
    return found


async def _connect_readonly(dsn: str) -> asyncpg.Connection:
    conn = await asyncpg.connect(_normalize_dsn(dsn))
    await conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY;")
    return conn


async def run_diagnostic(group_id: str, as_of: date, reports_root: Path, telemetry_dir: Path, force: bool) -> Path:
    # 与 backend/app/core/config.py 一致：优先读 backend/.env，再兜底项目根目录 .env
    load_dotenv(BACKEND_DIR / ".env", override=False)
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    analytics_url = os.environ.get("ANALYTICS_DATABASE_URL", "")
    raw_url = os.environ.get("RAW_DATABASE_URL", "")
    if not analytics_url:
        raise RuntimeError("未配置 ANALYTICS_DATABASE_URL（请检查 .env / backend/.env 或环境变量）")

    iso_year, iso_week, _ = as_of.isocalendar()
    week_id = f"{iso_year}-W{iso_week:02d}"
    out_dir = reports_root / week_id
    if out_dir.exists() and not force:
        raise FileExistsError(
            f"周报目录已存在且默认不可覆盖：{out_dir}（如需重跑请显式传入 --force）"
        )

    past_archives = _load_past_archives(reports_root, week_id, limit=8)
    prev_week_id = past_archives[0][0] if past_archives else None
    prev_diag = past_archives[0][1] if past_archives else None
    prev_methods = None
    if prev_week_id:
        p_ms = reports_root / prev_week_id / "method_snapshot.json"
        if p_ms.exists():
            prev_methods = json.loads(p_ms.read_text(encoding="utf-8"))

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

        # 近 90 天工时缺失方法 TOP 10
        missing_rows = await aconn.fetch("""
            SELECT v.method_code,
                   COALESCE(m.method_name, v.method_name, v.method_code) AS method_name,
                   COUNT(*) AS completed_tests_90d
            FROM mart.v_test_task_monitor v
            LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
            WHERE v.group_id = $1
              AND v.test_completed_dt >= ($2::date - INTERVAL '90 days')
              AND v.test_completed_dt <  ($2::date + INTERVAL '1 day')
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
              AND (m.std_minutes IS NULL OR m.std_minutes <= 0)
            GROUP BY v.method_code, COALESCE(m.method_name, v.method_name, v.method_code)
            ORDER BY completed_tests_90d DESC
            LIMIT 10;
        """, group_id, as_of)
        top_missing_methods = [dict(r) for r in missing_rows]

        # 2. 历史数据修订监测：重算「上一个完整自然月」及「上一自然周 [as_of-13d, as_of-6d)」
        cur_m_start = date(as_of.year, as_of.month, 1)
        prev_m_start = _prev_month_start(cur_m_start)
        prev_m_s, prev_m_e = _month_bounds(prev_m_start)
        prev_m_label = prev_m_start.strftime("%Y-%m")

        async def _period_totals(start_d: date, end_incl: date) -> dict[str, Any]:
            row = await aconn.fetchrow("""
                SELECT
                    COUNT(*) AS completed_tests,
                    ROUND(COALESCE(SUM(CASE WHEN m.std_minutes > 0 THEN m.std_minutes ELSE 0 END), 0)::numeric / 60.0, 2)::float8 AS std_hours,
                    COUNT(*) FILTER (WHERE m.std_minutes IS NULL OR m.std_minutes <= 0) AS missing_hours_tests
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
        last7_start = as_of - timedelta(days=6)
        prev7_start = as_of - timedelta(days=13)
        prev7_end = as_of - timedelta(days=7)
        last7_recalc = await _period_totals(last7_start, as_of)
        prev7_recalc = await _period_totals(prev7_start, prev7_end)

        revision_drift: dict[str, Any] = {
            "prev_full_month": prev_m_label,
            "current_recalc": prev_month_recalc,
            "last7_window": f"{last7_start.isoformat()}..{as_of.isoformat()}",
            "last7_recalc": last7_recalc,
            "prev7_window": f"{prev7_start.isoformat()}..{prev7_end.isoformat()}",
            "prev7_recalc": prev7_recalc,
            "delta_vs_prev_week_archive": None,
        }
        if prev_diag:
            prev_rd = prev_diag.get("historical_revision_drift") or {}
            if prev_rd.get("prev_full_month") == prev_m_label and prev_rd.get("current_recalc"):
                old = prev_rd["current_recalc"]
                revision_drift["delta_vs_prev_week_archive"] = {
                    "compared_period": prev_m_label,
                    "completed_tests_delta": prev_month_recalc["completed_tests"] - old.get("completed_tests", 0),
                    "std_hours_delta": round(prev_month_recalc["std_hours"] - old.get("std_hours", 0.0), 2),
                    "missing_hours_tests_delta": (
                        prev_month_recalc["missing_hours_tests"] - old.get("missing_hours_tests", 0)
                    ),
                }

        # 3. 评价样本代表性（近 30 天滚动 + 上一完整自然月，与工作台 V1 口径完全一致）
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

        async def _eval_window_representativeness(start_d: date, end_incl: date, eval_month: date) -> dict[str, Any]:
            rows = await aconn.fetch("""
                SELECT v.test_id::text AS test_id,
                       v.group_id,
                       v.method_code,
                       TRIM(COALESCE(v.tester, '')) AS tester,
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
            row_dicts = [dict(r) for r in rows]
            active_testers = {r["tester"] for r in row_dicts if r["tester"]}
            total_n = len(row_dicts)
            total_hrs = round(sum((r["std_minutes"] or 0.0) for r in row_dicts if (r["std_minutes"] or 0) > 0) / 60.0, 2)
            with_hrs_n = sum(1 for r in row_dicts if r["std_minutes"] is not None and r["std_minutes"] > 0)
            hrs_cov_pct = round(with_hrs_n * 100.0 / total_n, 1) if total_n else 0.0

            sp = compute_period_speed_and_cycle(row_dicts, hist_by_key_ym, eval_month)
            speed_valid_n = sp["speed_valid_n"]
            speed_valid_cov_pct = round(speed_valid_n * 100.0 / total_n, 1) if total_n else 0.0
            fb_12m_pct = round(sp["speed_fallback_12m_n"] * 100.0 / speed_valid_n, 1) if speed_valid_n else 0.0

            # 计算低可信历史工时占比与最大单方法工时权重
            method_hrs: Counter[str] = Counter()
            for r in row_dicts:
                if r["std_minutes"] and r["std_minutes"] > 0:
                    method_hrs[r["method_code"]] += r["std_minutes"] / 60.0
            max_method_pct = round(max(method_hrs.values()) * 100.0 / total_hrs, 1) if (method_hrs and total_hrs > 0) else 0.0

            # 低可信历史 (<10条) 覆盖工时占比
            low_hist_hrs = 0.0
            valid_hrs = 0.0
            for r in row_dicts:
                if r["bd_ac"] is None or r["std_minutes"] is None or r["std_minutes"] <= 0:
                    continue
                _, mode = select_method_history(hist_by_key_ym, (r["group_id"], r["method_code"]), eval_month)
                if mode == "none":
                    continue
                valid_hrs += r["std_minutes"] / 60.0
                if mode == "low_hist":
                    low_hist_hrs += r["std_minutes"] / 60.0
            low_hist_hrs_pct = round(low_hist_hrs * 100.0 / valid_hrs, 1) if valid_hrs > 0 else 0.0

            return apply_small_group_privacy(
                len(active_testers),
                {
                    "window": f"{start_d.isoformat()}..{end_incl.isoformat()}",
                    "total_completed_tests": total_n,
                    "total_std_hours": total_hrs,
                    "hours_coverage_pct": hrs_cov_pct,
                    "speed_valid_n": speed_valid_n,
                    "speed_valid_coverage_pct": speed_valid_cov_pct,
                    "fallback_12m_pct": fb_12m_pct,
                    "low_hist_hours_pct": low_hist_hrs_pct,
                    "max_single_method_hours_pct": max_method_pct,
                    "slow_test_n": sp["slow_test_n"],
                    "speed_percentile_median": sp["speed_percentile_median"],
                    "cycle_median_days": sp["actual_cycle_median_days"],
                    "cycle_p90_days": sp["cycle_p90_days"],
                },
            )

        rep_prev_month = await _eval_window_representativeness(prev_m_s, prev_m_e, prev_m_start)
        rep_rolling_30d = await _eval_window_representativeness(
            as_of - timedelta(days=29), as_of, cur_m_start
        )

        # 4. 任务流转健康度（截至 as_of）
        flow_row = await aconn.fetchrow("""
            WITH open_tests AS (
                SELECT v.test_id, v.assigned_dt, v.test_completed_dt, v.sample_received_dt,
                       COALESCE(m.target_days, 14) AS target_days
                FROM mart.v_test_task_monitor v
                LEFT JOIN mart.dim_method m ON m.method_code = v.method_code
                WHERE v.group_id = $1
                  AND v.sample_received_dt < ($2::date + INTERVAL '1 day')
                  AND (v.test_authorised_dt IS NULL OR v.test_authorised_dt >= ($2::date + INTERVAL '1 day'))
                  AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
                  AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
            )
            SELECT
                COUNT(*) FILTER (WHERE test_completed_dt IS NULL AND assigned_dt IS NULL) AS unassigned_backlog_n,
                COUNT(*) FILTER (WHERE test_completed_dt IS NULL AND assigned_dt IS NOT NULL AND assigned_dt < ($2::date + INTERVAL '1 day')) AS assigned_inprogress_n,
                COUNT(*) FILTER (WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')) AS pending_auth_n,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) <= 3
                ) AS pending_auth_0_3d,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) BETWEEN 4 AND 7
                ) AS pending_auth_4_7d,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) BETWEEN 8 AND 14
                ) AS pending_auth_8_14d,
                COUNT(*) FILTER (
                    WHERE test_completed_dt IS NOT NULL AND test_completed_dt < ($2::date + INTERVAL '1 day')
                      AND mart.fn_biz_days(test_completed_dt::date, $2::date) > 14
                ) AS pending_auth_gt_14d
            FROM open_tests;
        """, group_id, as_of)

        overdue_at_assign_row = await aconn.fetchrow("""
            SELECT
                COUNT(*) AS assigned_30d_n,
                COUNT(*) FILTER (
                    WHERE mart.fn_biz_days(v.sample_received_dt::date, v.assigned_dt::date) > COALESCE(m.target_days, 14)
                ) AS already_overdue_at_assign_n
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

        source_deleted_total = int(
            await aconn.fetchval("SELECT COUNT(*) FROM mart.v_test_source_deleted;") or 0
        )
        source_deleted_group = int(
            await aconn.fetchval(
                "SELECT COUNT(*) FROM mart.v_test_source_deleted WHERE group_id = $1;",
                group_id,
            )
            or 0
        )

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

    # 6. 读取 cmc_rd 只读元数据（ETL 对账健康度 + 可选的 starter vs u_person_by 一致率）
    etl_health: dict[str, Any] = {"available": False, "note": "RAW_DATABASE_URL 未配置"}
    starter_mismatch: dict[str, Any] = {"available": False, "note": "需要 cmc_rd.raw_rd_lims_samplemanager.test 只读权限"}
    latest_run_id = None
    latest_run_finished_at = None
    latest_run_status = None
    etl_fresh_24h = None

    if raw_url:
        rconn = await _connect_readonly(raw_url)
        try:
            run_rows = await rconn.fetch("""
                SELECT run_id, status, run_started_at, run_finished_at, rows_read, rows_written, message
                FROM meta.etl_run
                WHERE job_name = 'rd_lims_etl_samplemanager'
                  AND run_started_at >= (NOW() - INTERVAL '7 days')
                ORDER BY run_id DESC;
            """)
            runs = [dict(r) for r in run_rows]
            parsed = parse_etl_reconcile_runs(runs)
            latest = await rconn.fetchrow("""
                SELECT run_id, status, run_finished_at
                FROM meta.etl_run
                WHERE job_name = 'rd_lims_etl_samplemanager'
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
            etl_health = {
                "available": True,
                "latest_run_id": latest_run_id,
                "latest_run_status": latest_run_status,
                "latest_run_finished_at": latest_run_finished_at,
                "hours_since_last_run": hours_since,
                "source_deleted_total": source_deleted_total,
                "source_deleted_in_group": source_deleted_group,
                **parsed,
            }
            # 尝试读取 raw.test 核对 starter vs u_person_by（若 lims_reader 无该表权限则静默降级）
            try:
                mm = await rconn.fetchrow("""
                    SELECT
                        COUNT(*) AS total_30d,
                        COUNT(*) FILTER (
                            WHERE NULLIF(TRIM(COALESCE(starter, '')), '') IS NOT NULL
                              AND NULLIF(TRIM(COALESCE(u_person_by, '')), '') IS NOT NULL
                              AND TRIM(starter) <> TRIM(u_person_by)
                        ) AS mismatch_n
                    FROM raw_rd_lims_samplemanager.test
                    WHERE group_id = $1
                      AND date_completed >= ($2::date - INTERVAL '29 days')
                      AND date_completed <  ($2::date + INTERVAL '1 day')
                      AND UPPER(COALESCE(status, '')) NOT IN ('X', 'U');
                """, group_id, as_of)
                tot = int(mm["total_30d"] or 0)
                mis = int(mm["mismatch_n"] or 0)
                starter_mismatch = {
                    "available": True,
                    "total_30d": tot,
                    "mismatch_n": mis,
                    "mismatch_pct": round(mis * 100.0 / tot, 2) if tot else 0.0,
                }
            except Exception as e:
                starter_mismatch = {"available": False, "note": f"跳过 raw.test 核对（只读权限受限或表不可用: {type(e).__name__}）"}
        finally:
            await rconn.close()

    task_flow_health = {
        "as_of": as_of.isoformat(),
        "unassigned_backlog_n": int(flow_row["unassigned_backlog_n"] or 0),
        "assigned_inprogress_n": int(flow_row["assigned_inprogress_n"] or 0),
        "pending_auth_n": int(flow_row["pending_auth_n"] or 0),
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

    # 7. 匿名产品遥测汇总
    telemetry_summary = aggregate_telemetry_logs(telemetry_dir, as_of, lookback_days=7)

    # 8. 8 周比较基线（不足 8 周明确标注“基线积累中”）
    baseline_weeks_n = len(past_archives)
    baseline_note = (
        f"已满 8 周基线 ({baseline_weeks_n}/8)"
        if baseline_weeks_n >= 8
        else f"基线积累中 ({baseline_weeks_n}/8 周)"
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
                "current": rep_rolling_30d.get("hours_coverage_pct"),
                "prev_week": (prev_diag or {}).get("representativeness_rolling_30d", {}).get("hours_coverage_pct"),
                "median_8w": _baseline_median(lambda d: d.get("representativeness_rolling_30d", {}).get("hours_coverage_pct")),
            },
            "unassigned_backlog_n": {
                "current": task_flow_health["unassigned_backlog_n"],
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("unassigned_backlog_n"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("unassigned_backlog_n")),
            },
            "assigned_inprogress_n": {
                "current": task_flow_health["assigned_inprogress_n"],
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("assigned_inprogress_n"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("assigned_inprogress_n")),
            },
            "pending_auth_n": {
                "current": task_flow_health["pending_auth_n"],
                "prev_week": (prev_diag or {}).get("task_flow_health", {}).get("pending_auth_n"),
                "median_8w": _baseline_median(lambda d: d.get("task_flow_health", {}).get("pending_auth_n")),
            },
        },
    }

    manifest = {
        "week_id": week_id,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "as_of": as_of.isoformat(),
        "group_id": group_id,
        "etl_run_id": latest_run_id,
        "etl_finished_at": latest_run_finished_at,
        "etl_status": latest_run_status,
        "git_sha": _get_git_sha(),
        "metric_version": METRIC_VERSION,
        "method_dict_hash": method_dict_hash,
        "integrity_checks": {
            "etl_fresh_24h": etl_fresh_24h,
            "reconcile_healthy": etl_health.get("reconcile_healthy"),
            "method_dict_changed": bool(method_diff["added"] or method_diff["removed"] or method_diff["changed"]),
            "prev_week_archive_found": prev_week_id is not None,
        },
    }

    diagnostic = {
        "manifest": manifest,
        "method_dict_diff": method_diff,
        "top_missing_std_minutes_methods_90d": top_missing_methods,
        "historical_revision_drift": revision_drift,
        "representativeness_prev_full_month": rep_prev_month,
        "representativeness_rolling_30d": rep_rolling_30d,
        "task_flow_health": task_flow_health,
        "etl_reconcile_health": etl_health,
        "concentrated_completion_clusters_30d": clusters,
        "anonymous_telemetry_7d": telemetry_summary,
        "comparison_baseline": comparison_baseline,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "method_snapshot.json").write_text(
        json.dumps(method_snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "diagnostic.json").write_text(
        json.dumps(diagnostic, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "diagnostic.md").write_text(render_markdown(diagnostic), encoding="utf-8")
    return out_dir


def render_markdown(diag: dict[str, Any]) -> str:
    """严格从同一份 diagnostic.json 生成人类与大模型共读的中文周报。"""
    m = diag["manifest"]
    md_diff = diag["method_dict_diff"]
    rev = diag["historical_revision_drift"]
    rep_m = diag["representativeness_prev_full_month"]
    rep_30 = diag["representativeness_rolling_30d"]
    flow = diag["task_flow_health"]
    etl = diag["etl_reconcile_health"]
    cl = diag["concentrated_completion_clusters_30d"]
    tel = diag["anonymous_telemetry_7d"]
    base = diag["comparison_baseline"]

    lines = [
        f"# CMC R&D LIMS 看板周度诊断报告 · {m['week_id']}",
        "",
        f"> 业务截止日：`{m['as_of']}` ｜ 检验组：`{m['group_id']}` ｜ ETL 批次：`{m['etl_run_id']}` ｜ 代码版本：`{m['git_sha']}` ｜ 指标版本：`{m['metric_version']}` ｜ 方法字典哈希：`{m['method_dict_hash']}`",
        f"> 基线状态：{base['baseline_status']}（上周归档：`{base['prev_week_id'] or '无'}`）",
        "",
        "## 1. 数据快照与方法字典变更",
        f"- 当前方法字典总数：**{md_diff['total_methods']}** 项",
    ]
    if md_diff["baseline_missing"]:
        lines.append("- 上周方法快照不存在，本周作为初始基准归档。")
    else:
        lines.append(
            f"- 较上周变更：新增 {len(md_diff['added'])} 项，移除 {len(md_diff['removed'])} 项，修改工时/时限 {len(md_diff['changed'])} 项。"
        )
        for ch in md_diff["changed"]:
            lines.append(
                f"  - `{ch['method_code']}` ({ch['method_name']}): `std_minutes` {ch['std_minutes_before']} → {ch['std_minutes_after']}，`target_days` {ch['target_days_before']} → {ch['target_days_after']}"
            )
    if diag["top_missing_std_minutes_methods_90d"]:
        lines.append("- 近 90 天缺失标准工时 TOP 方法：")
        for item in diag["top_missing_std_minutes_methods_90d"][:5]:
            lines.append(f"  - `{item['method_code']}` ({item['method_name']}): {item['completed_tests_90d']} 项")

    lines.extend([
        "",
        "## 2. 历史数据修订监测",
        f"- 上一完整自然月（`{rev['prev_full_month']}`）当前重算：检毕 **{rev['current_recalc']['completed_tests']}** 项，标准工时 **{rev['current_recalc']['std_hours']} h**，缺工时 **{rev['current_recalc']['missing_hours_tests']}** 项。",
        f"- 近 7 天（`{rev['last7_window']}`）：检毕 **{rev['last7_recalc']['completed_tests']}** 项 / **{rev['last7_recalc']['std_hours']} h**；前 7 天（`{rev['prev7_window']}`）：检毕 **{rev['prev7_recalc']['completed_tests']}** 项 / **{rev['prev7_recalc']['std_hours']} h**。",
    ])
    delta = rev.get("delta_vs_prev_week_archive")
    if delta:
        lines.append(
            f"- 较上周归档的历史漂移（`{delta['compared_period']}`）：检项差 `{delta['completed_tests_delta']:+d}`，工时差 `{delta['std_hours_delta']:+.2f} h`，缺工时差 `{delta['missing_hours_tests_delta']:+d}`。"
        )
    else:
        lines.append("- 暂无同月份上周归档对照，下周起自动输出历史漂移差值。")

    lines.extend([
        "",
        "## 3. 评价样本代表性（组级汇总，不含个人明细）",
    ])
    for title, rep in [("上一完整自然月", rep_m), ("近 30 天滚动", rep_30)]:
        if rep.get("small_group_suppressed"):
            lines.append(f"- **{title}**：{rep['reason']}")
        else:
            lines.append(
                f"- **{title}**（`{rep['window']}`，活跃 {rep['active_testers_n']} 人）："
                f"检毕 **{rep['total_completed_tests']}** 项 / **{rep['total_std_hours']} h**，"
                f"工时覆盖 **{rep['hours_coverage_pct']}%**，速度有效覆盖 **{rep['speed_valid_coverage_pct']}%**，"
                f"12M 回退率 **{rep['fallback_12m_pct']}%**，低可信历史工时占比 **{rep['low_hist_hours_pct']}%**，"
                f"最大单方法权重 **{rep['max_single_method_hours_pct']}%**，慢件 **{rep['slow_test_n']}** 项（已含缺工时慢件）。"
            )

    age = flow["pending_auth_age_workdays"]
    mm = flow["starter_vs_u_person_by"]
    mm_txt = (
        f"{mm['mismatch_n']}/{mm['total_30d']} ({mm['mismatch_pct']}%)"
        if mm.get("available")
        else mm.get("note", "未采集")
    )
    lines.extend([
        "",
        "## 4. 任务流转健康度（责任边界拆分）",
        f"- 未分配积压（团队管理）：**{flow['unassigned_backlog_n']}** 项",
        f"- 已分配待检（个人待办）：**{flow['assigned_inprogress_n']}** 项",
        f"- 检毕待授权（复核环节）：**{flow['pending_auth_n']}** 项（龄期工作日：0–3d={age['0_3d']}，4–7d={age['4_7d']}，8–14d={age['8_14d']}，>14d={age['gt_14d']}）",
        f"- 近 30 天分配时已超全流程时限：{flow['assigned_already_overdue_n']}/{flow['assigned_30d_n']}（**{flow['assigned_already_overdue_pct']}%**）",
        f"- 近 30 天接单人 vs 开检人不一致率（`starter != u_person_by`）：{mm_txt}",
        "",
        "## 5. ETL 与源端删项对账独立健康度（近 7 天）",
    ])
    if etl.get("available"):
        ro = etl["reconcile_outcomes"]
        lines.extend([
            f"- 最新批次：`run_id={etl['latest_run_id']}`，状态 `{etl['latest_run_status']}`，距今 `{etl['hours_since_last_run']} h`",
            f"- 近 7 天 ETL 运行 {etl['runs_total_7d']} 次（状态分布：`{etl['etl_status_counts']}`）",
            f"- 对账独立结果：applied={ro['applied']}，dry_run={ro['dry_run']}，aborted={ro['aborted']}，error={ro['error']}，skipped={ro['skipped_or_unrecorded']}；近 7 天新增隔离={etl['newly_marked_deleted_7d']}，恢复={etl['resurrected_7d']}",
            f"- 当前软隔离总存量：`mart.v_test_source_deleted` 全库 **{etl['source_deleted_total']}** 项（本组 **{etl['source_deleted_in_group']}** 项）",
        ])
    else:
        lines.append(f"- {etl.get('note', '不可用')}")

    c1, c2 = cl["consecutive_10m"], cl["fixed_window_10m"]
    lines.extend([
        "",
        "## 6. 观察项：集中检毕簇（近 30 天，不进入工时与速度评价）",
        f"- 样本总量：{cl['total_completed_tests']} 项检毕记录（仅作现象观察，需业务抽检验证是否同批上机）",
        f"- 连续 10 分钟间隔口径：{c1['cluster_count']} 簇，覆盖 {c1['clustered_tests_n']} 项（**{c1['clustered_pct']}%**），簇规模中位 {c1['median_cluster_size']} / P90 {c1['p90_cluster_size']}",
        f"- 簇首条 10 分钟固定窗口口径：{c2['cluster_count']} 簇，覆盖 {c2['clustered_tests_n']} 项（**{c2['clustered_pct']}%**），簇规模中位 {c2['median_cluster_size']} / P90 {c2['p90_cluster_size']}",
        "",
        "## 7. 匿名产品遥测与接口性能（近 7 天）",
        f"- 读取遥测文件 {tel['files_read']} 个，共 {tel['records_read']} 条记录（API 请求 {tel['api_total_requests']} 次，错误分布：`{tel['api_error_classes']}`）。",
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
        lines.append("- 前端匿名交互汇总（Top 10）：")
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
    parser.add_argument("--as-of", default=None, help="业务截止日 YYYY-MM-DD（默认今日）")
    parser.add_argument("--reports-dir", default=str(REPORTS_ROOT), help="周报归档根目录（默认 reports/）")
    parser.add_argument("--telemetry-dir", default=str(TELEMETRY_DIR), help="匿名遥测 JSONL 目录（默认 logs/）")
    parser.add_argument("--force", action="store_true", help="显式允许覆盖已存在的同周周报")
    args = parser.parse_args()

    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    out_dir = asyncio.run(
        run_diagnostic(
            group_id=args.group,
            as_of=as_of,
            reports_root=Path(args.reports_dir),
            telemetry_dir=Path(args.telemetry_dir),
            force=args.force,
        )
    )
    print(f"周度诊断归档已生成：{out_dir}")


if __name__ == "__main__":
    main()
