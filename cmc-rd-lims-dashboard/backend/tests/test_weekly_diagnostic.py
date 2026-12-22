# 周度只读诊断脚本核心纯函数单测（方法对比、对账解析、双口径集中检毕簇、匿名遥测聚合、小群体隐私）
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


def test_parse_etl_reconcile_runs_detects_aborted_even_when_etl_success():
    """GPT 复核风险 #3：主流程 SUCCESS 不代表对账成功，必须独立识别 ABORTED / ERROR。"""
    runs = [
        {"run_id": 1820, "status": "SUCCESS", "message": "ok; reconcile[applied]: deleted=2, resurrected=1"},
        {"run_id": 1819, "status": "SUCCESS", "message": "ok; reconcile=ABORTED(over limit)"},
        {"run_id": 1818, "status": "SUCCESS", "message": "ok; reconcile[dry_run]: deleted=0, resurrected=0"},
    ]
    res = wd.parse_etl_reconcile_runs(runs)
    assert res["reconcile_outcomes"]["applied"] == 1
    assert res["reconcile_outcomes"]["aborted"] == 1
    assert res["reconcile_outcomes"]["dry_run"] == 1
    assert res["newly_marked_deleted_7d"] == 2
    assert res["resurrected_7d"] == 1
    assert res["reconcile_healthy"] is False


def test_concentrated_clusters_distinguishes_consecutive_vs_fixed_window():
    # 00:00, 00:08, 00:16：连续间隔均为 8min（<=10min）应合为 1 簇 3 项；
    # 固定窗口首条起算 10min：00:00+00:08 为 1 簇 2 项，00:16 落单不构成簇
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


def test_telemetry_aggregation_marks_p95_observation_when_below_100(tmp_path: Path):
    f = tmp_path / "telemetry_20261222.jsonl"
    lines = [
        json.dumps({"kind": "api_access", "route": "/api/v1/lims/tester/summary", "status_code": 200, "duration_ms": 80.0, "slow": False}),
        json.dumps({"kind": "api_access", "route": "/api/v1/lims/tester/summary", "status_code": 500, "error_class": "server_error", "duration_ms": 620.0, "slow": True}),
        json.dumps({"kind": "ui_event", "page": "tester", "action": "page_view", "outcome": "ok", "load_ms": 150.0}),
    ]
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    agg = wd.aggregate_telemetry_logs(tmp_path, as_of=date(2026, 12, 22), lookback_days=7)
    assert agg["api_total_requests"] == 2
    assert agg["api_routes"][0]["p95_note"] == "仅供观察 (n<100)"
    assert agg["api_routes"][0]["error_rate_pct"] == 50.0
    assert agg["ui_load_p50_ms_by_page"]["tester"] == 150.0


def test_small_group_privacy_suppresses_below_five():
    suppressed = wd.apply_small_group_privacy(4, {"total_completed_tests": 100})
    assert suppressed["small_group_suppressed"] is True
    assert "total_completed_tests" not in suppressed

    visible = wd.apply_small_group_privacy(5, {"total_completed_tests": 100})
    assert visible["small_group_suppressed"] is False
    assert visible["total_completed_tests"] == 100


def test_weekly_diagnostic_uses_real_mart_view_and_read_only_session():
    src = _SCRIPT_PATH.read_text(encoding="utf-8")
    assert "mart.v_test_task_monitor" in src
    assert "mart.v_test_detail" not in src
    assert "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY" in src
    assert 'sp["speed_fallback_12m_n"]' in src
    assert 'sp["actual_cycle_median_days"]' in src
