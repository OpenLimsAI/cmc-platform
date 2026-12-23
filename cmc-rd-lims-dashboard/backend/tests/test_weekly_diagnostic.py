# 周度只读诊断脚本核心算法、跨月基准、时区过滤、对账三分法与归档隔离单测
import importlib.util
import json
from datetime import date, datetime
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "weekly_diagnostic.py"
_SPEC = importlib.util.spec_from_file_location("weekly_diagnostic", _SCRIPT_PATH)
assert _SPEC and _SPEC.loader
wd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wd)


def test_method_snapshot_hash_and_diff():
    prev = [
        {"method_code": "M1", "method_name": "蛋白含量", "std_minutes": 10.0, "target_days": 2},
        {"method_code": "PA820011", "method_name": "方法X", "std_minutes": None, "target_days": 5},
    ]
    curr = [
        {"method_code": "M1", "method_name": "蛋白含量", "std_minutes": 10.0, "target_days": 2},
        {"method_code": "PA820011", "method_name": "方法X", "std_minutes": 30.0, "target_days": 5},
        {"method_code": "M_NEW", "method_name": "新方法", "std_minutes": 15.0, "target_days": 3},
    ]
    assert wd.compute_method_dict_hash(prev) != wd.compute_method_dict_hash(curr)
    diff = wd.diff_method_snapshots(prev, curr)
    assert diff["added"] == ["M_NEW"]
    assert diff["removed"] == []
    assert len(diff["changed"]) == 1
    assert diff["changed"][0]["method_code"] == "PA820011"
    assert diff["changed"][0]["std_minutes_before"] is None
    assert diff["changed"][0]["std_minutes_after"] == 30.0


def test_parse_etl_reconcile_runs_three_state_health():
    """复核纠偏：空记录、全 skipped、全 dry_run、仅有 RUNNING 均不得判为 healthy，必须报 unknown。"""
    assert wd.parse_etl_reconcile_runs([], etl_fresh_24h=True)["reconcile_status"] == "unknown"
    assert wd.parse_etl_reconcile_runs(
        [{"run_id": 1, "status": "SUCCESS", "message": "ok"}], etl_fresh_24h=True
    )["reconcile_status"] == "unknown"
    assert wd.parse_etl_reconcile_runs(
        [{"run_id": 2, "status": "SUCCESS", "message": "ok; reconcile[dry_run]: deleted=0, resurrected=0"}],
        etl_fresh_24h=True,
    )["reconcile_status"] == "unknown"
    assert wd.parse_etl_reconcile_runs(
        [{"run_id": 3, "status": "RUNNING", "message": ""}], etl_fresh_24h=True
    )["reconcile_status"] == "unknown"

    # 存在至少 1 次 applied 且 24h 新鲜且无失败 -> healthy
    ok = wd.parse_etl_reconcile_runs(
        [{"run_id": 4, "status": "SUCCESS", "message": "ok; reconcile[applied]: deleted=2, resurrected=1"}],
        etl_fresh_24h=True,
    )
    assert ok["reconcile_status"] == "healthy"
    assert ok["reconcile_healthy"] is True
    assert ok["newly_marked_deleted_in_etl_msg_7d"] == 2
    assert ok["resurrected_in_etl_msg_7d"] == 1

    # 存在 ABORTED / ERROR / FAILED / 断流 -> unhealthy
    bad = wd.parse_etl_reconcile_runs(
        [
            {"run_id": 5, "status": "SUCCESS", "message": "ok; reconcile[applied]: deleted=0, resurrected=0"},
            {"run_id": 4, "status": "SUCCESS", "message": "ok; reconcile=ABORTED(over limit)"},
        ],
        etl_fresh_24h=True,
    )
    assert bad["reconcile_status"] == "unhealthy"
    assert bad["reconcile_healthy"] is False

    stale = wd.parse_etl_reconcile_runs(
        [{"run_id": 5, "status": "SUCCESS", "message": "ok; reconcile[applied]: deleted=0, resurrected=0"}],
        etl_fresh_24h=False,
    )
    assert stale["reconcile_status"] == "unhealthy"


def test_cross_month_speed_uses_each_items_own_completion_month():
    """
    复核纠偏：跨月滚动窗口必须按每条检项自身的检毕月选历史基准，严禁把 11 月记录放进 11 月自身历史。
    本例 10 月历史全为 1 天（P90=1），11 月历史全为 10 天（P90=10）：
      - 11 月检毕且 bd_ac=5 的记录查 10 月历史 -> 严格 > 1 -> 计为慢件；
      - 12 月检毕且 bd_ac=5 的记录查 10+11 月历史（P90=10）-> 不计慢件。
    """
    hist = {
        ("TT7", "M1"): {
            "2026-10": {1: 10},
            "2026-11": {10: 10},
        }
    }
    rows = [
        {"test_id": "nov1", "group_id": "TT7", "method_code": "M1", "std_minutes": 60.0, "bd_ac": 5, "eval_month": date(2026, 11, 1)},
        {"test_id": "dec1", "group_id": "TT7", "method_code": "M1", "std_minutes": 60.0, "bd_ac": 5, "eval_month": date(2026, 12, 1)},
    ]
    res = wd.compute_cross_month_speed_and_cycle(rows, hist)
    assert res["slow_evaluable_n"] == 2
    assert res["slow_test_n"] == 1  # 仅 nov1 为慢件；dec1 在含 11 月历史下不慢


def test_concentrated_clusters_distinguishes_consecutive_vs_fixed_window():
    recs = [
        ("T1", "M1", datetime(2026, 12, 1, 10, 0, 0)),
        ("T1", "M1", datetime(2026, 12, 1, 10, 8, 0)),
        ("T1", "M1", datetime(2026, 12, 1, 10, 16, 0)),
    ]
    cl = wd.compute_concentrated_clusters(recs, window_minutes=10)
    assert cl["observation_only"] is True
    assert cl["used_in_scoring"] is False
    assert cl["consecutive_10m"]["cluster_count"] == 1
    assert cl["consecutive_10m"]["clustered_tests_n"] == 3
    assert cl["fixed_window_10m"]["cluster_count"] == 1
    assert cl["fixed_window_10m"]["clustered_tests_n"] == 2


def test_telemetry_aggregation_handles_utc_vs_beijing_boundary(tmp_path: Path):
    """
    复核纠偏：北京时间周一 02:00 对应的 UTC 时间是周日 18:00，落在前一天 UTC 文件里。
    统计窗为周一 12-21 ~ 周日 12-27（北京时间）时，必须扫相邻文件并按北京时间 ts 精确命中，
    同时排除落在周日 12-20 23:30（北京时间）的上一周事件。
    """
    # 12-20 UTC 文件里有一条北京时间 12-21 02:00（UTC 12-20 18:00）的周一事件 + 一条 12-20 23:30（UTC 12-20 15:30）的旧周事件
    (tmp_path / "telemetry_20261220.jsonl").write_text(
        "\n".join([
            json.dumps({"ts": "2026-12-20T15:30:00+00:00", "kind": "api_access", "route": "/api/v1/old", "status_code": 200, "duration_ms": 10.0, "slow": False}),
            json.dumps({"ts": "2026-12-20T18:00:00+00:00", "kind": "api_access", "route": "/api/v1/lims/tester/summary", "status_code": 200, "duration_ms": 80.0, "slow": False}),
        ]) + "\n",
        encoding="utf-8",
    )
    # 12-21 UTC 文件里有一条北京时间 12-21 11:00（UTC 12-21 03:00）的 UI 事件
    (tmp_path / "telemetry_20261221.jsonl").write_text(
        json.dumps({"ts": "2026-12-21T03:00:00+00:00", "kind": "ui_event", "page": "tester", "action": "page_view", "outcome": "ok", "load_ms": 150.0}) + "\n",
        encoding="utf-8",
    )

    agg = wd.aggregate_telemetry_logs(tmp_path, week_start=date(2026, 12, 21), week_end=date(2026, 12, 27))
    assert agg["api_total_requests"] == 1
    assert agg["api_routes"][0]["route"] == "/api/v1/lims/tester/summary"
    assert agg["api_routes"][0]["p95_note"] == "仅供观察 (n<100)"
    assert agg["ui_load_p50_ms_by_page"]["tester"] == 150.0


def test_load_past_archives_isolates_group_version_trial_and_future_weeks(tmp_path: Path):
    """复核纠偏：回算 W52 时绝不能选入未来周 W53、其他检验组、试运行归档或非完整周。"""
    cases = [
        ("2026-W53", {"group_id": "TT7", "metric_version": "v1.0", "trial": False, "is_complete_week": True}),  # 未来周 -> 排除
        ("2026-W51", {"group_id": "QD",  "metric_version": "v1.0", "trial": False, "is_complete_week": True}),  # 他组 -> 排除
        ("2026-W50", {"group_id": "TT7", "metric_version": "v1.0", "trial": True,  "is_complete_week": True}),  # 试运行 -> 排除
        ("2026-W49", {"group_id": "TT7", "metric_version": "v1.0", "trial": False, "is_complete_week": True}),  # 唯一有效
    ]
    for w, mf in cases:
        d = tmp_path / w
        d.mkdir()
        (d / "diagnostic.json").write_text(json.dumps({"manifest": mf}), encoding="utf-8")

    found = wd.load_past_archives(tmp_path, current_week_id="2026-W52", group_id="TT7", metric_version="v1.0")
    assert [w for w, _ in found] == ["2026-W49"]


def test_full_report_privacy_suppresses_below_five():
    diag = {
        "manifest": {},
        "historical_revision_drift": {"prev_full_month": "2026-11"},
        "concentrated_completion_clusters_30d": {"total_completed_tests": 50},
        "task_flow_health": {"starter_vs_u_person_by": {"available": True, "mismatch_n": 2}},
    }
    sup = wd.enforce_full_report_privacy(diag, active_testers_n=4)
    assert sup["manifest"]["small_group_suppressed"] is True
    assert sup["historical_revision_drift"]["small_group_suppressed"] is True
    assert sup["concentrated_completion_clusters_30d"]["small_group_suppressed"] is True
    assert sup["task_flow_health"]["starter_vs_u_person_by"]["available"] is False


def test_default_last_completed_sunday_and_sql_guards():
    # 2026-12-28 是周一 -> 返回昨天周日 2026-12-27
    assert wd.default_last_completed_sunday(date(2026, 12, 28)) == date(2026, 12, 27)
    # 2026-12-22 是周二 -> 返回上周日 2026-12-20
    assert wd.default_last_completed_sunday(date(2026, 12, 22)) == date(2026, 12, 20)

    src = _SCRIPT_PATH.read_text(encoding="utf-8")
    assert "mart.v_test_task_monitor" in src
    assert "mart.v_test_detail" not in src
    assert "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY" in src
    # 历史结存必须处理截止日之后才检毕、才分配的记录，并做守恒断言
    assert "test_completed_dt IS NULL OR test_completed_dt >= ($2::date + INTERVAL '1 day')" in src
    assert "assigned_dt IS NULL OR assigned_dt >= ($2::date + INTERVAL '1 day')" in src
    assert "unassigned_n + inprogress_n + pending_auth_n == total_open_n" in src
