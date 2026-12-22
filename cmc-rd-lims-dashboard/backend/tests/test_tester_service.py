# 检验员工作台 V1 评价体系口径护栏与算法单测（docs/tester_evaluation_spec.md §8）
import inspect
from datetime import date

import pytest

from app.services.lims import tester_service


# ---------- 1. SQL 口径护栏 ----------


def test_pending_filter_enforces_assigned_dt_and_historical_as_of():
    """
    GPT 交叉验证纠偏项 1：
    个人期末待检必须同时满足收样早于截止点、assigned_dt 非空且早于截止点、
    截至 as_of 尚未授权，严禁把月末尚未分配、次月才分配的任务提前计入个人历史在手。
    """
    f = tester_service._PENDING_FILTER
    assert "v.tester = :tester" in f
    assert "v.sample_received_dt < (CAST(:as_of AS date) + INTERVAL '1 day')" in f
    assert "v.test_authorised_dt IS NULL OR v.test_authorised_dt >= (CAST(:as_of AS date) + INTERVAL '1 day')" in f
    assert "v.assigned_dt IS NOT NULL" in f
    assert "v.assigned_dt < (CAST(:as_of AS date) + INTERVAL '1 day')" in f
    assert "UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')" in f
    assert "UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')" in f


def test_over_target_uses_biz_days_from_received():
    """在手超时限 = 收样起算的工作日 > COALESCE(target_days, 默认)，与检验周期页一致。"""
    cte = tester_service._PENDING_CTE
    assert "COALESCE(m.target_days, :deft)" in cte
    assert "EXTRACT(DOW FROM v.sample_received_dt::date)" in cte
    assert "assigned_dt::date" not in cte.split("elapsed_biz_days")[0]


def test_output_attribution_uses_test_completed_dt_half_open():
    """V1 产出归属正式改按 test_completed_dt（检毕日），左闭右开不重叠。"""
    src_summary = inspect.getsource(tester_service.get_tester_summary)
    assert "v.test_completed_dt >= CAST(:prev_start AS date)" in src_summary
    assert "v.test_completed_dt <  (CAST(:as_of AS date) + INTERVAL '1 day')" in src_summary
    assert "v.test_authorised_dt >=" not in src_summary

    src_monthly = inspect.getsource(tester_service.get_tester_monthly)
    assert "v.test_completed_dt >= CAST(:first_start AS date)" in src_monthly
    assert "v.test_completed_dt <  CAST(:end_excl    AS date)" in src_monthly


def test_tester_list_excludes_blank_tester():
    src = inspect.getsource(tester_service.list_testers)
    assert "v.tester IS NOT NULL AND TRIM(v.tester) <> ''" in src


# ---------- 2. 工作日与日期窗口单测 ----------


def test_count_workdays_inclusive():
    # 2026-09 (22), 2026-10 (22), 2026-11 (21), 2026-12-01..22 (16)
    assert tester_service.count_workdays_inclusive(date(2026, 9, 1), date(2026, 9, 30)) == 22
    assert tester_service.count_workdays_inclusive(date(2026, 10, 1), date(2026, 10, 31)) == 22
    assert tester_service.count_workdays_inclusive(date(2026, 11, 1), date(2026, 11, 30)) == 21
    assert tester_service.count_workdays_inclusive(date(2026, 12, 1), date(2026, 12, 22)) == 16
    # 纯周末区间返回 0（零分母安全）
    assert tester_service.count_workdays_inclusive(date(2026, 11, 1), date(2026, 11, 1)) == 0  # 周日


def test_last_n_workdays_start():
    # 2026-11-30 为周一，最后 3 个工作日应为 11-26(周四)、11-27(周五)、11-30(周一)
    assert tester_service.last_n_workdays_start(date(2026, 11, 1), date(2026, 11, 30), n=3) == date(2026, 11, 26)


# ---------- 3. 方案 B（历史中位秩百分位）与下界阶梯加权分位数单测 ----------


def test_weighted_lower_quantile_deterministic():
    items = [(0.2, 10.0, "t1"), (0.5, 30.0, "t2"), (0.8, 60.0, "t3")]
    # 总权 100；0.5 -> thresh=50 -> t1(10)+t2(30)=40 < 50, +t3(60)=100 >= 50 -> 0.8
    assert tester_service.weighted_lower_quantile(items, 0.5) == 0.8
    # 恰好落在边界：thresh=40 -> t2 累计正好 40 -> 下界阶梯取 0.5
    assert tester_service.weighted_lower_quantile(items, 0.4) == 0.5
    assert tester_service.weighted_lower_quantile([], 0.5) is None


def test_hist_midrank_percentile_handles_zero_and_ties():
    # 模拟高频快检（大量 0 天完成）：0 天 60 条，1 天 30 条，2 天 10 条
    hist = {0: 60, 1: 30, 2: 10}
    assert tester_service.hist_midrank_percentile(hist, 0) == pytest.approx(0.30)
    assert tester_service.hist_midrank_percentile(hist, 1) == pytest.approx(0.75)
    assert tester_service.hist_midrank_percentile(hist, 5) == pytest.approx(1.00)
    assert tester_service.hist_lower_quantile(hist, 0.9) == 1  # 60+30=90 >= 90


def test_select_method_history_6m_primary_12m_fallback_excludes_eval_month():
    hist_by_key_ym = {
        ("TT7", "M_6M"): {
            "2026-09": {1: 12},
            "2026-11": {99: 50},  # 评价当月，必须严格排除！
        },
        ("TT7", "M_12M"): {
            "2026-09": {1: 4},    # 6M 仅 4 条 (<10)，触发回退 12M
            "2026-01": {2: 8},    # 12M 合计 12 条 (>=10)
        },
        ("TT7", "M_LOW"): {
            "2026-02": {3: 5},    # 回退 12M 仍 < 10 -> low_hist
        },
    }
    eval_m = date(2026, 11, 1)

    h6, mode6 = tester_service.select_method_history(hist_by_key_ym, ("TT7", "M_6M"), eval_m)
    assert mode6 == "6m"
    assert h6 == {1: 12}  # 2026-11 被排除

    h12, mode12 = tester_service.select_method_history(hist_by_key_ym, ("TT7", "M_12M"), eval_m)
    assert mode12 == "12m"
    assert h12 == {1: 4, 2: 8}

    hlow, modelow = tester_service.select_method_history(hist_by_key_ym, ("TT7", "M_LOW"), eval_m)
    assert modelow == "low_hist"
    assert hlow == {3: 5}

    hnone, modenone = tester_service.select_method_history(hist_by_key_ym, ("TT7", "M_NONE"), eval_m)
    assert modenone == "none"
    assert hnone == {}


def test_compute_period_speed_small_sample_and_p90_gating():
    hist = {("TT7", "M1"): {"2026-10": {1: 8, 2: 1, 3: 1}}}  # hist P90 = 2
    # 仅 5 条样本（< 10）：标记小样本，且不展示 P90（cycle_p90_days = None）
    small_rows = [
        {"test_id": f"t{i}", "group_id": "TT7", "method_code": "M1", "std_minutes": 60.0, "bd_ac": 1}
        for i in range(5)
    ]
    res_small = tester_service.compute_period_speed_and_cycle(small_rows, hist, date(2026, 11, 1))
    assert res_small["speed_valid_n"] == 5
    assert res_small["speed_is_small_sample"] is True
    assert res_small["cycle_p90_days"] is None
    assert res_small["speed_percentile_median"] == pytest.approx(0.4)

    # 10 条样本且工时 >= 5h（每条 30 分钟 -> 5.0h），其中 2 条 bd_ac=4 > hist_p90(2) -> slow_test_n=2
    full_rows = [
        {"test_id": f"t{i}", "group_id": "TT7", "method_code": "M1", "std_minutes": 30.0, "bd_ac": 1 if i < 8 else 4}
        for i in range(10)
    ]
    res_full = tester_service.compute_period_speed_and_cycle(full_rows, hist, date(2026, 11, 1))
    assert res_full["speed_valid_n"] == 10
    assert res_full["speed_valid_hours"] == 5.0
    assert res_full["speed_is_small_sample"] is False
    assert res_full["cycle_p90_days"] == 4.0
    assert res_full["slow_test_n"] == 2


def test_slow_test_n_counts_missing_std_minutes():
    """
    GPT 复核缺陷修复验证：
    缺失 std_minutes 的方法（如 PA820011）不参与工时加权速度分位，
    但只要有同方法历史 P90 且耗时严格大于历史 P90，仍必须计入 slow_test_n（防止漏计慢件）。
    """
    hist = {("TT7", "PA820011"): {"2026-10": {1: 8, 2: 2}}}  # hist P90 = 2
    rows = [
        {"test_id": "m1", "group_id": "TT7", "method_code": "PA820011", "std_minutes": None, "bd_ac": 5},
        {"test_id": "m2", "group_id": "TT7", "method_code": "PA820011", "std_minutes": 0.0, "bd_ac": 3},
        {"test_id": "m3", "group_id": "TT7", "method_code": "PA820011", "std_minutes": None, "bd_ac": 2},
    ]
    res = tester_service.compute_period_speed_and_cycle(rows, hist, date(2026, 11, 1))
    assert res["speed_valid_n"] == 0  # 缺工时不参与工时加权速度
    assert res["slow_test_n"] == 2  # bd_ac=5 和 bd_ac=3 严格 > hist_p90(2)，bd_ac=2 不计入


# ---------- 4. 任务消化率守恒单测 ----------


def test_digestion_conservation_zero_denom_and_spike_alert():
    # 零分母返回 None
    z = tester_service.compute_digestion_metrics(0.0, 0.0, 0.0, 2.5, 0.0)
    assert z["digestion_rate"] is None
    assert z["digestion_outside_hours"] == 2.5

    # 正常守恒且月末 3 日占比 > 30% 触发提示
    ok = tester_service.compute_digestion_metrics(
        open_hours=20.0, new_hours=80.0, done_in_pool_hours=85.0, done_outside_hours=0.0, last3_new_hours=30.0
    )
    assert ok["digestion_rate"] == 85.0
    assert ok["last3_assigned_pct"] == 37.5
    assert ok["last3_spike_alert"] is True
