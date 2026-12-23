# 回归护栏：2026-08 体检修过的坑，用测试钉住不许再犯
import inspect
from decimal import Decimal

from app.schemas.lims.stats import WorkloadItem
from app.services.lims import stats_service


def test_workload_minutes_accepts_decimal_fraction():
    """std_minutes 是 Numeric(6,2)，SUM 出带小数的 Decimal；int 字段曾让工时接口整个 500。"""
    item = WorkloadItem(tester="t", test_n=1, total_minutes=Decimal("37.50"), total_hours=0.6)
    assert item.total_minutes == 37.5


def test_pending_scope_is_as_of_end_date():
    """"未完成"必须是"截至所选日期未完成"：漏掉 OR test_authorised_dt >= end+1day
    会把之后完成的检项从历史结存里错误扣掉（KPI 与月度趋势对不上）。"""
    where = stats_service._workload_where("pending", "TRUE")
    assert "test_authorised_dt IS NULL" in where
    assert "test_authorised_dt >= (CAST(:end_date AS date) + INTERVAL '1 day')" in where

    kpi_src = inspect.getsource(stats_service.get_kpi)
    assert "OR test_authorised_dt >= (CAST(:end_date AS date) + INTERVAL '1 day')" in kpi_src


def test_date_windows_are_half_open():
    """日期窗口统一左闭右开 [start, end+1day)，不许出现 BETWEEN/<= 混用。"""
    assert ">= CAST(:start AS date)" in stats_service._DATE_WINDOW_RECEIVED
    assert "< (CAST(:end_date AS date) + INTERVAL '1 day')" in stats_service._DATE_WINDOW_RECEIVED
    assert "< (CAST(:end_date AS date) + INTERVAL '1 day')" in stats_service._DATE_WINDOW_AUTHORISED


def test_freshness_scoped_to_lims_job():
    """"ETL 更新"必须限定本管道 job_name：meta.etl_run 是多 ETL 共用台账，
    不过滤会被 lucullus 的成功"代刷"，LIMS 断流被掩盖（2026-07 事故根因之一）。"""
    src = inspect.getsource(stats_service.get_data_freshness)
    assert "job_name = 'rd_lims_etl_samplemanager'" in src
    # timestamptz 再套 AT TIME ZONE 'UTC' 会剥时区显示慢 8 小时——SQL 里不许出现
    # （注释里解释性提及不算，所以只检查 SQL 字符串行）
    sql_lines = [l for l in src.splitlines() if l.strip().startswith('"')]
    assert not any("AT TIME ZONE" in l for l in sql_lines)


def test_inprogress_filter_keeps_null_status():
    """样品"检验中"筛选必须 COALESCE 保留状态为空的行，与"全部"分支口径一致。"""
    src = inspect.getsource(stats_service.get_sample_list)
    assert "UPPER(COALESCE(s.status,'')) NOT IN ('X','U')" in src
    # 未送样按请验时间筛选、已完结排除 X、支持批号搜索并显示检验员姓名
    assert 's.request_dt' in src
    assert "UPPER(COALESCE(s.status,'')) <> 'X'" in src
    assert "s.batch_number ILIKE :project_search" in src
    assert "COALESCE(e.employee_name, s.tester) AS tester" in src


def test_workload_missing_methods_checks_null_std_minutes():
    """员工工时缺失提示必须检查 m.std_minutes IS NULL 并排除取消/未到样，不能只查 m.method_code IS NULL。"""
    src = inspect.getsource(stats_service.get_workload_kpi)
    assert "WHERE m.std_minutes IS NULL" in src
    assert "UPPER(COALESCE(v.sample_status,'')) NOT IN ('X','U')" in src
    assert "UPPER(COALESCE(v.test_status,  '')) NOT IN ('X','U')" in src


def test_method_monthly_uses_range_join_not_to_char():
    """方法月报禁止对 test_authorised_dt 套 TO_CHAR 导致索引失效，须使用半开区间范围连接。"""
    src = inspect.getsource(stats_service.get_method_monthly)
    assert "v.test_authorised_dt >= mr.m_start" in src
    assert "v.test_authorised_dt <  mr.m_end" in src
    assert "TO_CHAR(v.test_authorised_dt" not in src


def test_admin_pydantic_validation_and_nullable_clear():
    """Admin 接口校验：员工姓名必填、工时不可为负、时限>=1、支持显式清空数值字段。"""
    import pytest
    from pydantic import ValidationError
    from app.api.v1.admin.employees import EmployeeCreate
    from app.api.v1.admin.methods import MethodCreate, MethodUpdate

    with pytest.raises(ValidationError):
        EmployeeCreate(employee_id="1001", employee_name="")
    with pytest.raises(ValidationError):
        MethodCreate(method_code="M1", std_minutes=-5)
    with pytest.raises(ValidationError):
        MethodCreate(method_code="M1", target_days=0)
    # 显式传 None 时 model_fields_set 包含该字段，后端可真正清空为 NULL
    upd = MethodUpdate(std_minutes=None, target_days=None)
    assert "std_minutes" in upd.model_fields_set
    assert "target_days" in upd.model_fields_set
    assert upd.std_minutes is None and upd.target_days is None


def test_overdue_historical_backtracking_and_workday_units():
    """超期未检顶部 4 卡须按 as_of 回溯快照，保留 status='U'（源库 U 态也有登录收样时间），且明细表统一用工作日。"""
    src_ov = inspect.getsource(stats_service.get_overdue)
    assert "test_authorised_dt IS NULL OR test_authorised_dt >=" in src_ov
    assert "UPPER(COALESCE(test_status, '')) = 'U'" in src_ov
    assert "sample_received_dt IS NULL" in src_ov
    assert "sample_received_dt >=" in src_ov

    src_list = inspect.getsource(stats_service.get_overdue_list)
    assert '_biz_days_between("v.assigned_dt", "CAST(:end_date AS date)")' in src_list


def test_workload_by_method_includes_unassigned_matching_kpi():
    """员工工时按方法占比保留未分配检项，与顶部总工时 KPI 合计一致。"""
    src = inspect.getsource(stats_service.get_workload_by_method)
    assert "require_tester=False" in src
    where_no_tester = stats_service._workload_where("pending", "TRUE", require_tester=False)
    assert "v.tester IS NOT NULL" not in where_no_tester


def test_admin_method_discover_and_batch_import_guards():
    """
    Admin 未入库方法按需发现与勾选批量导入回归护栏：
    - /discover 仅只读查 mart.v_test_task_monitor 中未在 mart.dim_method 存在的方法；
    - /batch-import 只增不删，绝不覆盖已有活跃方法。
    """
    import pytest
    from pydantic import ValidationError

    from app.api.v1.admin import methods as admin_methods

    src_discover = inspect.getsource(admin_methods.discover_uncatalogued_methods)
    assert "mart.v_test_task_monitor" in src_discover
    assert "NOT EXISTS" in src_discover
    assert "mart.dim_method" in src_discover
    assert "_group_clause" in src_discover

    src_batch = inspect.getsource(admin_methods.batch_import_methods)
    assert "deleted_at is None" in src_batch
    assert "skipped += 1" in src_batch
    assert "db.delete" not in src_batch.lower()
    assert "delete from" not in src_batch.lower()

    with pytest.raises(ValidationError):
        admin_methods.BatchImportRequest(items=[])
    with pytest.raises(ValidationError):
        admin_methods.BatchImportMethodItem(method_code="PA820011", std_minutes=-5)


def test_overdue_detail_retains_pending_auth_without_assigned_dt():
    """复核纠偏：超期明细表中的检毕待授权项不得因 assigned_dt 为空被过滤（保证与顶部卡片 605==605 守恒）。"""
    src = inspect.getsource(stats_service.get_overdue_list)
    assert "v.test_completed_dt IS NOT NULL" in src
    assert "OR (v.assigned_dt IS NOT NULL" in src
    assert "COALESCE(({bd_expr})::int, 0)" in src
