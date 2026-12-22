# 检验员工作台响应模型（V1 评价体系，口径见 docs/tester_evaluation_spec.md 与 docs/tester_workbench.md）
from datetime import date, datetime

from pydantic import BaseModel


class TesterOption(BaseModel):
    """下拉框一项：有在手检项或近 12 个月有检毕记录的检验员"""
    employee_id: str
    employee_name: str | None = None   # dim_employee 无记录时为 None，前端回落工号
    group_ids: list[str] = []          # 该员工检项涉及的检验组（来自检项 group_id，非 dim_employee）
    pending_n: int = 0                 # 当前个人在手检项数（已分配未检毕 V + 检毕待授权 C）


class MissingStdMethodItem(BaseModel):
    """本月完成但缺失标准工时的方法明细（单列提示，不参与工时加权速度计算）"""
    method_code: str
    method_name: str
    count: int


class TesterSummaryResponse(BaseModel):
    tester: str
    employee_name: str | None = None
    as_of: date
    default_target: int
    soon_days: int

    # 主卡片 1：在手任务（明确拆分本人待检毕 vs 复核待授权，排除未分配任务）
    pending_n: int                           # 在手总检项数（inprogress_n + unauthorized_n）
    pending_std_hours: float = 0.0           # 在手总标准工时（小时）
    inprogress_n: int = 0                    # 本人待检毕（已分配且截至 as_of 未检毕）
    inprogress_std_hours: float = 0.0        # 本人待检毕标准工时
    inprogress_over_target_n: int = 0        # 本人待检中已超时限
    inprogress_due_soon_n: int = 0           # 本人待检中即将超时限
    unauthorized_n: int                      # 检毕待授权（复核环节）
    unauthorized_std_hours: float = 0.0      # 检毕待授权标准工时
    unauthorized_over_target_n: int = 0      # 待授权中已超时限
    over_target_n: int                       # 全部在手已超时限（收样至今工作日 > 检验时限）
    due_soon_n: int                          # 全部在手即将超时限（未超且剩余工作日 ≤ soon_days）
    oldest_received_dt: date | None = None   # 在手里最老一条的收样日

    # 主卡片 2：本月完成标准工时（按检毕日 test_completed_dt 归属）
    month_completed_n: int
    month_std_hours: float
    prev_month_completed_n: int
    prev_month_std_hours: float = 0.0
    missing_std_n: int = 0                   # 本月缺失标准工时的检项条数
    missing_std_pct: float = 0.0             # 缺失占比（%）
    missing_std_alert: bool = False          # > 5% 触发提示
    missing_std_methods: list[MissingStdMethodItem] = []

    # 主卡片 3：日均标准工时
    elapsed_workdays: int = 0                # 本期已过理论工作日数（周一至周五，含起止）
    month_daily_std_hours: float | None = None
    prev_month_workdays: int = 0
    prev_month_daily_std_hours: float | None = None

    # 主卡片 4：个人检验速度分位（方案 B：同方法历史耗时中位秩百分位，按标准工时加权下界阶梯中位数）
    speed_percentile_median: float | None = None        # [0, 1]，越低越快，<0.5 快于历史中位
    prev_speed_percentile_median: float | None = None   # 上月整月速度分位中位数
    speed_valid_n: int = 0                              # 参与速度计算的有效检项数
    speed_valid_hours: float = 0.0                      # 参与速度计算的有效标准工时（小时）
    speed_is_small_sample: bool = False                 # valid_n < 10 或 valid_hours < 5.0
    speed_low_hist_n: int = 0                           # 回退 12M 后历史仍 < 10 条的低可信检项数
    speed_fallback_12m_n: int = 0                       # 触发 12M 回退的检项数
    actual_cycle_median_days: float | None = None       # 分配→检毕实际中位工作日

    # 辅助指标 1：检验周期 P90 及慢件数
    cycle_p90_days: float | None = None                 # 分配→检毕实际工作日 P90（有效样本 < 10 不展示）
    slow_test_n: int = 0                                # 耗时严格高于同方法历史 P90 的检项数

    # 辅助指标 2：任务消化率（严格守恒口径）
    digestion_rate: float | None = None                 # %，零分母返回 None，不强行封顶 100%
    digestion_open_hours: float = 0.0                   # 期初已分配未检毕工时
    digestion_new_hours: float = 0.0                    # 本期新增分配工时
    digestion_done_hours: float = 0.0                   # 本人任务池内由本人检毕工时
    digestion_outside_hours: float = 0.0                # 池外检毕工时（如缺失分配时间）
    last3_assigned_pct: float = 0.0                     # 最后 3 工作日新增分配工时占比（%）
    last3_spike_alert: bool = False                     # > 30% 提示月末集中派单

    # 向后兼容字段（指向个人分配→检毕中位工作日）
    month_avg_cycle_days: float | None = None
    prev_month_avg_cycle_days: float | None = None


class TesterTaskItem(BaseModel):
    test_id: str
    sample_id: str | None = None
    project_id: str | None = None
    sample_name: str | None = None
    batch_number: str | None = None
    group_id: str | None = None
    method_code: str | None = None
    method_name: str | None = None
    std_minutes: float | None = None
    sample_received_dt: datetime | None = None
    assigned_dt: datetime | None = None
    test_completed_dt: datetime | None = None
    test_status: str | None = None
    bucket: str                        # inprogress（本人待检毕）/ unauthorized（检毕待授权）
    elapsed_biz_days: int              # 收样日 → as_of 工作日
    assigned_biz_days: int | None = None  # 分配日 → as_of 工作日（个人可控耗时）
    target_days: int                   # 该方法全流程检验时限（无则 default_target）
    target_is_default: bool            # True = 方法没填时限，用的兜底值
    remaining_biz_days: int            # target - elapsed，负数即已超
    is_over_target: bool
    is_due_soon: bool


class TesterTasksResponse(BaseModel):
    tester: str
    as_of: date
    items: list[TesterTaskItem]


class TesterMonthlyItem(BaseModel):
    ym: str
    completed_n: int
    std_hours: float
    workdays: int = 0
    daily_std_hours: float | None = None
    speed_percentile_median: float | None = None
    speed_is_small_sample: bool = False
    cycle_p90_days: float | None = None
    avg_cycle_days: float | None = None


class TesterMonthlyResponse(BaseModel):
    tester: str
    months: int
    items: list[TesterMonthlyItem]
