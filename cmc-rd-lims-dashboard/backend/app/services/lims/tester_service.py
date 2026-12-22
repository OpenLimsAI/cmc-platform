# 检验员工作台服务层（V1 评价体系）
# 严格遵循 docs/tester_evaluation_spec.md §8 双模型交叉验证收敛口径：
# - 产出归属按 test_completed_dt（检毕日），个人周期按 assigned_dt -> test_completed_dt
# - 个人在手任务（inprogress）必须满足 assigned_dt IS NOT NULL AND assigned_dt < as_of+1d，
#   严禁把月末尚未分配、次月才分配的任务提前计入个人历史在手
# - 速度指标采用方案 B（同方法历史耗时中位秩百分位，6M 主窗 + N<10 回退 12M，严排当月，
#   std_minutes 加权下界阶梯中位数），定位为个人历史纵向趋势，不作跨岗位排名
from collections import Counter, defaultdict
from datetime import date, timedelta

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.lims.stats_service import (
    _biz_days_between,
    _group_clause,
)

# 统一门槛常量（见 docs/tester_evaluation_spec.md 附表）
HIST_PRIMARY_MONTHS = 6
HIST_FALLBACK_MONTHS = 12
HIST_MIN_SAMPLES = 10
SMALL_SAMPLE_MIN_N = 10
SMALL_SAMPLE_MIN_HOURS = 5.0
MISSING_STD_ALERT_PCT = 5.0
LAST3_SPIKE_ALERT_PCT = 30.0

# 在手（结存）口径：本人、截至 as_of 已收样未授权、排除 X/U，
# 且严格区分「检毕待授权（C）」与「本人已分配未检毕（V，要求 assigned_dt 非空且早于截止点）」
_PENDING_FILTER = """
    v.tester = :tester
    AND v.sample_received_dt IS NOT NULL
    AND v.sample_received_dt < (CAST(:as_of AS date) + INTERVAL '1 day')
    AND (v.test_authorised_dt IS NULL OR v.test_authorised_dt >= (CAST(:as_of AS date) + INTERVAL '1 day'))
    AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
    AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
    AND (
        (v.test_completed_dt IS NOT NULL AND v.test_completed_dt < (CAST(:as_of AS date) + INTERVAL '1 day'))
        OR (
            (v.test_completed_dt IS NULL OR v.test_completed_dt >= (CAST(:as_of AS date) + INTERVAL '1 day'))
            AND v.assigned_dt IS NOT NULL
            AND v.assigned_dt < (CAST(:as_of AS date) + INTERVAL '1 day')
        )
    )
"""

# 在手检项逐条派生列：已耗时（收样→as_of 工作日）、分配至今工作日、时限、标准分钟
_PENDING_CTE = f"""
    SELECT
        v.test_id, v.sample_id, v.project_id, v.sample_name, v.batch_number, v.group_id,
        v.method_code,
        COALESCE(m.method_name, v.method_name, v.method_code, '（未知）') AS method_name,
        m.std_minutes::float AS std_minutes,
        v.sample_received_dt, v.assigned_dt, v.test_completed_dt, v.test_status,
        CASE
            WHEN v.test_completed_dt IS NOT NULL
             AND v.test_completed_dt < (CAST(:as_of AS date) + INTERVAL '1 day')
            THEN 'unauthorized'
            ELSE 'inprogress'
        END AS bucket,
        {_biz_days_between("v.sample_received_dt", "CAST(:as_of AS date)")}::int AS elapsed_biz_days,
        CASE
            WHEN v.assigned_dt IS NOT NULL AND CAST(:as_of AS date) >= v.assigned_dt::date
            THEN {_biz_days_between("v.assigned_dt", "CAST(:as_of AS date)")}::int
        END AS assigned_biz_days,
        COALESCE(m.target_days, :deft)::int AS target_days,
        (m.target_days IS NULL) AS target_is_default
    FROM mart.v_test_task_monitor v
    LEFT JOIN mart.dim_method m ON v.method_code = m.method_code
    WHERE {_PENDING_FILTER}
"""


# ---------- 纯 Python 确定性日期与统计函数（100% 可单测）----------


def shift_month_start(d: date, delta_months: int) -> date:
    """将日期所在月月初平移 delta_months 个月。"""
    total = d.year * 12 + (d.month - 1) + delta_months
    y, m0 = divmod(total, 12)
    return date(y, m0 + 1, 1)


def month_ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def count_workdays_inclusive(d1: date, d2: date) -> int:
    """统计 [d1, d2] 含起止的周一至周五理论工作日数（与 mart.fn_biz_days 一致，不扣法定节假日）。"""
    if d2 < d1:
        return 0
    total_days = (d2 - d1).days + 1
    full_weeks, rem = divmod(total_days, 7)
    workdays = full_weeks * 5
    start_wd = d1.weekday()
    for i in range(rem):
        if (start_wd + i) % 7 < 5:
            workdays += 1
    return workdays


def last_n_workdays_start(d1: date, d2: date, n: int = 3) -> date:
    """返回 [d1, d2] 内最后 n 个工作日的起始日期（用于月末集中派单判定）。"""
    found: list[date] = []
    cur = d2
    while cur >= d1 and len(found) < n:
        if cur.weekday() < 5:
            found.append(cur)
        cur -= timedelta(days=1)
    return found[-1] if found else d1


def weighted_lower_quantile(items: list[tuple[float, float, str]], q: float) -> float | None:
    """
    Spec §2.4 确定性下界阶梯加权分位数：
    items = [(value, weight, test_id), ...]，按 (value ASC, test_id ASC) 排序，
    返回满足累计权重 C_k >= q * W_tot 的最小序号 k 对应的值。
    """
    valid = [(v, w, tid) for (v, w, tid) in items if v is not None and w is not None and w > 0]
    if not valid:
        return None
    valid.sort(key=lambda x: (x[0], x[2]))
    total_w = sum(w for _, w, _ in valid)
    thresh = q * total_w
    cum = 0.0
    for v, w, _ in valid:
        cum += w
        if cum >= thresh - 1e-12:
            return v
    return valid[-1][0]


def hist_lower_quantile(hist: dict[int, int], q: float) -> int | None:
    """基于直方图 {bd_ac: count} 的确定性下界阶梯分位数。"""
    total = sum(hist.values())
    if total <= 0:
        return None
    thresh = q * total
    cum = 0
    for val in sorted(hist):
        cum += hist[val]
        if cum >= thresh - 1e-12:
            return val
    return max(hist)


def hist_midrank_percentile(hist: dict[int, int], d_i: int) -> float | None:
    """方案 B 中位秩百分位：P_i = [N(d < d_i) + 0.5 * N(d = d_i)] / N。"""
    total = sum(hist.values())
    if total <= 0:
        return None
    lt = sum(cnt for val, cnt in hist.items() if val < d_i)
    eq = hist.get(d_i, 0)
    return (lt + 0.5 * eq) / total


def select_method_history(
    hist_by_key_ym: dict[tuple[str, str], dict[str, dict[int, int]]],
    key: tuple[str, str],
    eval_month_start: date,
) -> tuple[dict[int, int], str]:
    """
    为评价月 eval_month_start 选取同方法历史耗时直方图（严排评价当月）：
    - 主窗口：前 6 个完整自然月
    - 若主窗口样本数 < 10，自动回退至前 12 个完整自然月
    返回 (直方图 {bd_ac: cnt}, 模式 '6m' | '12m' | 'low_hist' | 'none')。
    """
    ym_map = hist_by_key_ym.get(key)
    if not ym_map:
        return {}, "none"

    yms_6m = {month_ym(shift_month_start(eval_month_start, -k)) for k in range(1, HIST_PRIMARY_MONTHS + 1)}
    h6: dict[int, int] = defaultdict(int)
    n6 = 0
    for ym in yms_6m:
        for d_val, cnt in ym_map.get(ym, {}).items():
            h6[d_val] += cnt
            n6 += cnt
    if n6 >= HIST_MIN_SAMPLES:
        return dict(h6), "6m"

    yms_12m = {month_ym(shift_month_start(eval_month_start, -k)) for k in range(1, HIST_FALLBACK_MONTHS + 1)}
    h12: dict[int, int] = defaultdict(int)
    n12 = 0
    for ym in yms_12m:
        for d_val, cnt in ym_map.get(ym, {}).items():
            h12[d_val] += cnt
            n12 += cnt
    if n12 == 0:
        return {}, "none"
    if n12 >= HIST_MIN_SAMPLES:
        return dict(h12), "12m"
    return dict(h12), "low_hist"


def compute_period_speed_and_cycle(
    done_rows: list[dict],
    hist_by_key_ym: dict[tuple[str, str], dict[str, dict[int, int]]],
    eval_month_start: date,
) -> dict:
    """
    计算单期（单月或月中至今）的速度分位（方案 B）、实际周期中位数/P90 及慢件数。
    done_rows 每行需包含：test_id, group_id, method_code, std_minutes, bd_ac。
    """
    p_items: list[tuple[float, float, str]] = []
    actual_items: list[tuple[float, float, str]] = []
    valid_hours = 0.0
    low_hist_n = 0
    fallback_12m_n = 0
    slow_test_n = 0

    # 缓存本期内每个 (group_id, method_code) 的选定历史直方图与历史 P90
    selected_cache: dict[tuple[str, str], tuple[dict[int, int], str, int | None]] = {}

    for r in done_rows:
        bd_ac = r["bd_ac"]
        if bd_ac is None or bd_ac < 0:
            continue
        tid = str(r["test_id"])
        actual_items.append((float(bd_ac), 1.0, tid))

        mc = r["method_code"]
        sm = r["std_minutes"]
        if not mc:
            continue

        key = (r["group_id"] or "", mc)
        if key not in selected_cache:
            hist, mode = select_method_history(hist_by_key_ym, key, eval_month_start)
            hp90 = hist_lower_quantile(hist, 0.9) if hist else None
            selected_cache[key] = (hist, mode, hp90)
        hist, mode, hp90 = selected_cache[key]

        if not hist:
            continue
        # 慢件判定只比较实际耗时 bd_ac 与同方法历史 P90，不依赖 std_minutes，
        # 必须在过滤缺失工时之前统计，避免 PA820011 等缺工时方法的慢件被漏计。
        if hp90 is not None and int(bd_ac) > hp90:
            slow_test_n += 1

        if sm is None or sm <= 0:
            continue
        p_i = hist_midrank_percentile(hist, int(bd_ac))
        if p_i is None:
            continue
        p_items.append((p_i, float(sm), tid))
        valid_hours += float(sm) / 60.0
        if mode == "12m":
            fallback_12m_n += 1
        elif mode == "low_hist":
            low_hist_n += 1

    valid_n = len(p_items)
    is_small = valid_n < SMALL_SAMPLE_MIN_N or valid_hours < SMALL_SAMPLE_MIN_HOURS
    speed_med = weighted_lower_quantile(p_items, 0.5)
    actual_med = weighted_lower_quantile(actual_items, 0.5)
    # 有效样本不足 10 项不展示 P90（GPT 收敛规则 §2.5）
    cycle_p90 = (
        weighted_lower_quantile(actual_items, 0.9)
        if len(actual_items) >= SMALL_SAMPLE_MIN_N
        else None
    )

    return {
        "speed_percentile_median": round(speed_med, 2) if speed_med is not None else None,
        "speed_valid_n": valid_n,
        "speed_valid_hours": round(valid_hours, 1),
        "speed_is_small_sample": is_small,
        "speed_low_hist_n": low_hist_n,
        "speed_fallback_12m_n": fallback_12m_n,
        "actual_cycle_median_days": round(actual_med, 1) if actual_med is not None else None,
        "cycle_p90_days": round(cycle_p90, 1) if cycle_p90 is not None else None,
        "slow_test_n": slow_test_n,
    }


def compute_digestion_metrics(
    open_hours: float,
    new_hours: float,
    done_in_pool_hours: float,
    done_outside_hours: float,
    last3_new_hours: float,
) -> dict:
    """
    严格守恒任务消化率：
      D_k = 池内检毕工时 / (期初已分配未检毕工时 + 本期新增分配工时) * 100%
    零分母返回 None，绝不强行封顶 100%。
    """
    denom = open_hours + new_hours
    rate = round(100.0 * done_in_pool_hours / denom, 1) if denom > 0 else None
    last3_pct = round(100.0 * last3_new_hours / new_hours, 1) if new_hours > 0 else 0.0
    return {
        "digestion_rate": rate,
        "digestion_open_hours": round(open_hours, 1),
        "digestion_new_hours": round(new_hours, 1),
        "digestion_done_hours": round(done_in_pool_hours, 1),
        "digestion_outside_hours": round(done_outside_hours, 1),
        "last3_assigned_pct": last3_pct,
        "last3_spike_alert": last3_pct > LAST3_SPIKE_ALERT_PCT,
    }


# ---------- 数据库查询函数 ----------


async def _fetch_method_histograms(
    db: AsyncSession,
    method_codes: list[str],
    hist_start: date,
    hist_end: date,
) -> dict[tuple[str, str], dict[str, dict[int, int]]]:
    """
    按 (group_id, method_code) 与月份 ym 拉取历史 assign->comp 工作日直方图。
    只查目标方法列表，单次聚合查询通常 < 200 行。
    """
    if not method_codes:
        return {}
    bd_expr = _biz_days_between("v.assigned_dt", "v.test_completed_dt")
    sql = f"""
        SELECT
            COALESCE(v.group_id, '') AS group_id,
            v.method_code,
            to_char(v.test_completed_dt, 'YYYY-MM') AS ym,
            ({bd_expr})::int AS bd_ac,
            COUNT(*)::int AS cnt
        FROM mart.v_test_task_monitor v
        WHERE v.method_code IN :method_codes
          AND v.test_completed_dt >= CAST(:hist_start AS date)
          AND v.test_completed_dt <  CAST(:hist_end   AS date)
          AND v.assigned_dt IS NOT NULL
          AND v.test_completed_dt::date >= v.assigned_dt::date
          AND v.sample_received_dt IS NOT NULL
          AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
          AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
        GROUP BY 1, 2, 3, 4
    """
    stmt = text(sql).bindparams(bindparam("method_codes", expanding=True))
    rows = (
        await db.execute(
            stmt,
            {"method_codes": method_codes, "hist_start": hist_start, "hist_end": hist_end},
        )
    ).mappings().all()

    hist: dict[tuple[str, str], dict[str, dict[int, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    for r in rows:
        hist[(r["group_id"], r["method_code"])][r["ym"]][int(r["bd_ac"])] += int(r["cnt"])
    return hist


async def list_testers(db: AsyncSession, groups: list[str] | None = None) -> list[dict]:
    """
    下拉框名单：有个人在手检项（已分配未检毕或待授权）、或近 12 个月有检毕记录的 tester。
    groups 过滤按检项自身的 group_id（dim_employee.group_id 基本为空，不可用）。
    """
    group_sql, _ = _group_clause(groups)
    sql = f"""
        WITH act AS (
            SELECT v.tester, v.group_id,
                   (
                       v.test_authorised_dt IS NULL
                       AND (v.test_completed_dt IS NOT NULL OR v.assigned_dt IS NOT NULL)
                   )::int AS is_pending
            FROM mart.v_test_task_monitor v
            WHERE v.tester IS NOT NULL AND TRIM(v.tester) <> ''
              AND v.sample_received_dt IS NOT NULL
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
              AND (
                  (v.test_authorised_dt IS NULL AND (v.test_completed_dt IS NOT NULL OR v.assigned_dt IS NOT NULL))
                  OR v.test_completed_dt >= date_trunc('month', CURRENT_DATE) - INTERVAL '12 months'
              )
              AND {group_sql}
        )
        SELECT a.tester AS employee_id,
               e.employee_name,
               ARRAY_REMOVE(ARRAY_AGG(DISTINCT a.group_id), NULL) AS group_ids,
               SUM(a.is_pending)::int AS pending_n
        FROM act a
        LEFT JOIN (SELECT employee_id, employee_name FROM mart.dim_employee) e
               ON e.employee_id = a.tester
        GROUP BY a.tester, e.employee_name
        ORDER BY pending_n DESC, e.employee_name NULLS LAST, a.tester
    """
    rows = (await db.execute(text(sql))).mappings().all()
    return [dict(r) for r in rows]


async def get_tester_tasks(
    db: AsyncSession,
    tester: str,
    as_of: date,
    default_target: int = 14,
    soon_days: int = 2,
) -> list[dict]:
    """在手检项明细，最老收样的在前。"""
    sql = f"""
        WITH p AS ({_PENDING_CTE})
        SELECT p.*,
               (p.target_days - p.elapsed_biz_days) AS remaining_biz_days,
               (p.elapsed_biz_days > p.target_days) AS is_over_target,
               (p.elapsed_biz_days <= p.target_days
                AND p.target_days - p.elapsed_biz_days <= :soon) AS is_due_soon
        FROM p
        ORDER BY p.sample_received_dt, p.sample_id, p.method_code
    """
    params = {"tester": tester, "as_of": as_of, "deft": default_target, "soon": soon_days}
    rows = (await db.execute(text(sql), params)).mappings().all()
    return [dict(r) for r in rows]


async def get_tester_summary(
    db: AsyncSession,
    tester: str,
    as_of: date,
    default_target: int = 14,
    soon_days: int = 2,
) -> dict:
    """V1 检验员工作台汇总：4 张主卡片 + 2 项辅助指标。"""
    cur_start = date(as_of.year, as_of.month, 1)
    cur_end = as_of + timedelta(days=1)
    prev_start = shift_month_start(cur_start, -1)
    prev_end_date = cur_start - timedelta(days=1)
    last3_start = last_n_workdays_start(cur_start, as_of, n=3)

    params_pending = {"tester": tester, "as_of": as_of, "deft": default_target, "soon": soon_days}

    # 1. 在手汇总（严格拆分本人待检毕 vs 复核待授权 + 标准工时 + 超期预警）
    sql_pending = f"""
        WITH p AS ({_PENDING_CTE})
        SELECT
            COUNT(*)::int AS pending_n,
            ROUND(COALESCE(SUM(std_minutes), 0)::numeric / 60.0, 1)::float AS pending_std_hours,
            COUNT(*) FILTER (WHERE bucket = 'inprogress')::int AS inprogress_n,
            ROUND(COALESCE(SUM(std_minutes) FILTER (WHERE bucket = 'inprogress'), 0)::numeric / 60.0, 1)::float
                AS inprogress_std_hours,
            COUNT(*) FILTER (WHERE bucket = 'inprogress' AND elapsed_biz_days > target_days)::int
                AS inprogress_over_target_n,
            COUNT(*) FILTER (WHERE bucket = 'inprogress' AND elapsed_biz_days <= target_days
                               AND target_days - elapsed_biz_days <= :soon)::int
                AS inprogress_due_soon_n,
            COUNT(*) FILTER (WHERE bucket = 'unauthorized')::int AS unauthorized_n,
            ROUND(COALESCE(SUM(std_minutes) FILTER (WHERE bucket = 'unauthorized'), 0)::numeric / 60.0, 1)::float
                AS unauthorized_std_hours,
            COUNT(*) FILTER (WHERE bucket = 'unauthorized' AND elapsed_biz_days > target_days)::int
                AS unauthorized_over_target_n,
            COUNT(*) FILTER (WHERE elapsed_biz_days > target_days)::int AS over_target_n,
            COUNT(*) FILTER (WHERE elapsed_biz_days <= target_days
                               AND target_days - elapsed_biz_days <= :soon)::int AS due_soon_n,
            MIN(sample_received_dt)::date AS oldest_received_dt
        FROM p
    """
    pend = (await db.execute(text(sql_pending), params_pending)).mappings().one()

    # 2. 本月（1日~as_of）与上月整月的检毕记录（按 test_completed_dt 归属，左闭右开）
    bd_ac_expr = _biz_days_between("v.assigned_dt", "v.test_completed_dt")
    sql_done = f"""
        SELECT
            v.test_id,
            COALESCE(v.group_id, '') AS group_id,
            v.method_code,
            COALESCE(m.method_name, v.method_name, v.method_code, '（未知）') AS method_name,
            m.std_minutes::float AS std_minutes,
            v.test_completed_dt,
            CASE
                WHEN v.assigned_dt IS NOT NULL AND v.test_completed_dt::date >= v.assigned_dt::date
                THEN ({bd_ac_expr})::int
            END AS bd_ac
        FROM mart.v_test_task_monitor v
        LEFT JOIN mart.dim_method m ON v.method_code = m.method_code
        WHERE v.tester = :tester
          AND v.test_completed_dt >= CAST(:prev_start AS date)
          AND v.test_completed_dt <  (CAST(:as_of AS date) + INTERVAL '1 day')
          AND v.sample_received_dt IS NOT NULL
          AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
          AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
    """
    done_all = [
        dict(r)
        for r in (
            await db.execute(text(sql_done), {"tester": tester, "prev_start": prev_start, "as_of": as_of})
        ).mappings().all()
    ]
    cur_done = [r for r in done_all if r["test_completed_dt"].date() >= cur_start]
    prev_done = [r for r in done_all if r["test_completed_dt"].date() < cur_start]

    month_completed_n = len(cur_done)
    month_std_hours = round(sum((r["std_minutes"] or 0.0) for r in cur_done) / 60.0, 1)
    prev_month_completed_n = len(prev_done)
    prev_month_std_hours = round(sum((r["std_minutes"] or 0.0) for r in prev_done) / 60.0, 1)

    # 缺失标准工时明细
    miss_counter: Counter[tuple[str, str]] = Counter()
    for r in cur_done:
        if r["std_minutes"] is None:
            miss_counter[(r["method_code"] or "（空）", r["method_name"] or r["method_code"] or "（未知）")] += 1
    missing_std_n = sum(miss_counter.values())
    missing_std_pct = round(100.0 * missing_std_n / month_completed_n, 1) if month_completed_n > 0 else 0.0
    missing_std_methods = [
        {"method_code": mc, "method_name": mn, "count": cnt}
        for (mc, mn), cnt in miss_counter.most_common(10)
    ]

    # 日均标准工时
    elapsed_workdays = count_workdays_inclusive(cur_start, as_of)
    prev_month_workdays = count_workdays_inclusive(prev_start, prev_end_date)
    month_daily_std_hours = (
        round(month_std_hours / elapsed_workdays, 2) if elapsed_workdays > 0 else None
    )
    prev_month_daily_std_hours = (
        round(prev_month_std_hours / prev_month_workdays, 2) if prev_month_workdays > 0 else None
    )

    # 3. 历史方法耗时直方图（覆盖上月前 12 个月至本月初，严排评价当月）
    method_codes = sorted({r["method_code"] for r in done_all if r["method_code"]})
    hist_start = shift_month_start(prev_start, -HIST_FALLBACK_MONTHS)
    hist_map = await _fetch_method_histograms(db, method_codes, hist_start=hist_start, hist_end=cur_start)

    cur_speed = compute_period_speed_and_cycle(cur_done, hist_map, cur_start)
    prev_speed = compute_period_speed_and_cycle(prev_done, hist_map, prev_start)

    # 4. 任务消化率（严格守恒口径：分子严格属于 期初已分配未检毕 ∪ 本期新增分配 池）
    sql_digestion = """
        WITH pool AS (
            SELECT
                v.test_id,
                COALESCE(m.std_minutes, 0)::numeric AS std_minutes,
                (
                    v.assigned_dt IS NOT NULL
                    AND v.assigned_dt < CAST(:cur_start AS date)
                    AND v.sample_received_dt < CAST(:cur_start AS date)
                    AND (v.test_completed_dt IS NULL OR v.test_completed_dt >= CAST(:cur_start AS date))
                ) AS is_open_start,
                (
                    v.assigned_dt IS NOT NULL
                    AND v.assigned_dt >= CAST(:cur_start AS date)
                    AND v.assigned_dt <  CAST(:cur_end   AS date)
                ) AS is_assigned_in,
                (
                    v.assigned_dt IS NOT NULL
                    AND v.assigned_dt >= CAST(:last3_start AS date)
                    AND v.assigned_dt <  CAST(:cur_end     AS date)
                ) AS is_assigned_last3,
                (
                    v.test_completed_dt IS NOT NULL
                    AND v.test_completed_dt >= CAST(:cur_start AS date)
                    AND v.test_completed_dt <  CAST(:cur_end   AS date)
                ) AS is_done_in
            FROM mart.v_test_task_monitor v
            LEFT JOIN mart.dim_method m ON v.method_code = m.method_code
            WHERE v.tester = :tester
              AND v.sample_received_dt IS NOT NULL
              AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
              AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
              AND (
                  (v.assigned_dt IS NOT NULL AND v.assigned_dt < CAST(:cur_end AS date)
                   AND (v.test_completed_dt IS NULL OR v.test_completed_dt >= CAST(:cur_start AS date)))
                  OR (v.test_completed_dt >= CAST(:cur_start AS date)
                      AND v.test_completed_dt < CAST(:cur_end AS date))
              )
        )
        SELECT
            COALESCE(SUM(std_minutes) FILTER (WHERE is_open_start), 0)::float / 60.0 AS open_h,
            COALESCE(SUM(std_minutes) FILTER (WHERE is_assigned_in), 0)::float / 60.0 AS new_h,
            COALESCE(SUM(std_minutes) FILTER (WHERE is_done_in AND (is_open_start OR is_assigned_in)), 0)::float / 60.0
                AS done_in_pool_h,
            COALESCE(SUM(std_minutes) FILTER (WHERE is_done_in AND NOT (is_open_start OR is_assigned_in)), 0)::float / 60.0
                AS done_outside_h,
            COALESCE(SUM(std_minutes) FILTER (WHERE is_assigned_last3), 0)::float / 60.0 AS last3_new_h
        FROM pool
    """
    dig_row = (
        await db.execute(
            text(sql_digestion),
            {
                "tester": tester,
                "cur_start": cur_start,
                "cur_end": cur_end,
                "last3_start": last3_start,
            },
        )
    ).mappings().one()
    digestion = compute_digestion_metrics(
        open_hours=float(dig_row["open_h"] or 0.0),
        new_hours=float(dig_row["new_h"] or 0.0),
        done_in_pool_hours=float(dig_row["done_in_pool_h"] or 0.0),
        done_outside_hours=float(dig_row["done_outside_h"] or 0.0),
        last3_new_hours=float(dig_row["last3_new_h"] or 0.0),
    )

    name_row = (
        await db.execute(
            text("SELECT employee_name FROM mart.dim_employee WHERE employee_id = :tester"),
            {"tester": tester},
        )
    ).first()

    return {
        "tester": tester,
        "employee_name": name_row[0] if name_row else None,
        "as_of": as_of,
        "default_target": default_target,
        "soon_days": soon_days,
        **dict(pend),
        "month_completed_n": month_completed_n,
        "month_std_hours": month_std_hours,
        "prev_month_completed_n": prev_month_completed_n,
        "prev_month_std_hours": prev_month_std_hours,
        "missing_std_n": missing_std_n,
        "missing_std_pct": missing_std_pct,
        "missing_std_alert": missing_std_pct > MISSING_STD_ALERT_PCT,
        "missing_std_methods": missing_std_methods,
        "elapsed_workdays": elapsed_workdays,
        "month_daily_std_hours": month_daily_std_hours,
        "prev_month_workdays": prev_month_workdays,
        "prev_month_daily_std_hours": prev_month_daily_std_hours,
        **cur_speed,
        "prev_speed_percentile_median": prev_speed["speed_percentile_median"],
        **digestion,
        "month_avg_cycle_days": cur_speed["actual_cycle_median_days"],
        "prev_month_avg_cycle_days": prev_speed["actual_cycle_median_days"],
    }


async def get_tester_monthly(
    db: AsyncSession,
    tester: str,
    months: int = 6,
    as_of: date | None = None,
) -> list[dict]:
    """
    近 N 个月完成趋势（按检毕月 test_completed_dt 归属）：
    每月完成检项数、标准工时、日均标准工时、方案 B 速度分位、个人分配→检毕 P90 与中位工作日。
    """
    ref = as_of or date.today()
    cur_month_start = date(ref.year, ref.month, 1)
    first_month_start = shift_month_start(cur_month_start, -(months - 1))
    end_excl = ref + timedelta(days=1)

    bd_ac_expr = _biz_days_between("v.assigned_dt", "v.test_completed_dt")
    sql = f"""
        SELECT
            v.test_id,
            COALESCE(v.group_id, '') AS group_id,
            v.method_code,
            m.std_minutes::float AS std_minutes,
            to_char(v.test_completed_dt, 'YYYY-MM') AS ym,
            CASE
                WHEN v.assigned_dt IS NOT NULL AND v.test_completed_dt::date >= v.assigned_dt::date
                THEN ({bd_ac_expr})::int
            END AS bd_ac
        FROM mart.v_test_task_monitor v
        LEFT JOIN mart.dim_method m ON v.method_code = m.method_code
        WHERE v.tester = :tester
          AND v.test_completed_dt >= CAST(:first_start AS date)
          AND v.test_completed_dt <  CAST(:end_excl    AS date)
          AND v.sample_received_dt IS NOT NULL
          AND UPPER(COALESCE(v.sample_status, '')) NOT IN ('X','U')
          AND UPPER(COALESCE(v.test_status,   '')) NOT IN ('X','U')
    """
    rows = [
        dict(r)
        for r in (
            await db.execute(
                text(sql),
                {"tester": tester, "first_start": first_month_start, "end_excl": end_excl},
            )
        ).mappings().all()
    ]

    by_ym: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_ym[r["ym"]].append(r)

    method_codes = sorted({r["method_code"] for r in rows if r["method_code"]})
    hist_start = shift_month_start(first_month_start, -HIST_FALLBACK_MONTHS)
    hist_map = await _fetch_method_histograms(db, method_codes, hist_start=hist_start, hist_end=cur_month_start)

    result: list[dict] = []
    for i in range(months):
        m_start = shift_month_start(first_month_start, i)
        next_start = shift_month_start(m_start, 1)
        m_end_date = min(next_start - timedelta(days=1), ref)
        ym = month_ym(m_start)
        m_rows = by_ym.get(ym, [])

        comp_n = len(m_rows)
        std_h = round(sum((r["std_minutes"] or 0.0) for r in m_rows) / 60.0, 1)
        wd = count_workdays_inclusive(m_start, m_end_date)
        daily_h = round(std_h / wd, 2) if wd > 0 else None
        sp = compute_period_speed_and_cycle(m_rows, hist_map, m_start)

        result.append(
            {
                "ym": ym,
                "completed_n": comp_n,
                "std_hours": std_h,
                "workdays": wd,
                "daily_std_hours": daily_h,
                "speed_percentile_median": sp["speed_percentile_median"],
                "speed_is_small_sample": sp["speed_is_small_sample"],
                "cycle_p90_days": sp["cycle_p90_days"],
                "avg_cycle_days": sp["actual_cycle_median_days"],
            }
        )
    return result
