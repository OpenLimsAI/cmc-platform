# 变更记录

## 2026-12-22 · 持续迭代底座独立复核全面加固（日志脱敏、跨月基准、历史结存与超期明细守恒）

- **隐私与权限加固**：`telemetry.py` 与 `weekly_diagnostic.py` 自动收紧日志与周报文件权限为 `0750/0640`；Linux 服务停用 Uvicorn 原生带参访问日志（`--no-access-log`）并为 Nginx `/lims/` 单独配置去查询串日志格式；清理文档中的真实账号/姓名样例；对齐 `auth.py` 角色注释（确认分析员可导出页面明细 CSV）。
- **周度诊断口径与工程纠偏**（`scripts/weekly_diagnostic.py`）：
  - 跨月滚动 30 天窗口改为按每条检项各自的检毕月选 6M/12M 历史基准，杜绝跨月自泄露；
  - 历史结存查询统一按截止日次日零点判定（补齐截止日后才检毕/分配的记录），并强制校验三类之和等于在手总数；
  - 默认截止日改为上一完整自然周周日，定时任务调整至周一 08:30（08:00 首次 ETL 后）；遥测按北京时间 `ts` 跨相邻 UTC 文件精确过滤；查询前后核对 ETL 批次号防跨批次快照；
  - 对账健康改为三分法（`healthy / unknown / unhealthy`），并单列审计视图本周新增与方法 90 天缺工时/缺时限；历史基线严格按同组、同版本、非试运行、完整周隔离，改为临时目录校验后原子写入，并在 Markdown 呈现「本周 vs 上周 vs 8 周中位数」对比表及 `<5` 人全报告脱敏。
- **超期明细与管理页细节**：`get_overdue_detail` 不再因缺 `assigned_dt` 漏掉检毕待授权项（与卡片 100% 守恒）；Admin 方法发现页切换组/天数立即清空勾选并禁用提交、强校验正整数时限、标示曾软删除方法并收紧含当日 90 天窗口；前端工作台埋点细分为有限枚举并在 `try/catch` 后记录真实导出结果。

## 2026-12-22 · Admin 后台新增「发现 LIMS 未入库方法」按需挑选一键加入

- **后端**（`admin/methods.py`）：新增只读发现接口 `GET /api/v1/admin/methods/discover`（按检验组与回溯天数查询 LIMS 已使用但未入 `dim.method_master` 的方法，按使用次数降序返回）与 `POST /api/v1/admin/methods/batch-import`（只增不删，已存在活跃方法自动跳过不覆盖）。
- **前端**（`admin/page.tsx`）：检验方法页新增「发现 LIMS 未入库方法」折叠提示面板（默认 `TT7` + 近 90 天，支持切组与切 1 年 / 2025 至今），支持多选复选框「一键加入所选」或单条「填入新增」顺手填工时保存。

## 2026-12-22 · 持续迭代基础设施、隐私脱敏遥测与慢件漏计修复

- **缺陷修复**：
  - 修复 `tester_service.py` 慢件数 `slow_test_n` 在计算前跳过缺工时方法导致漏计的问题（缺工时方法仍不参与工时加权速度，但超过同方法历史 P90 时正常计入慢件）。
  - 修复 `main.py` 访问日志记录原始 `request.url.path` 导致管理员接口路径中工号泄露的风险，统一改为记录 FastAPI 路由模板（如 `/api/v1/admin/employees/{employee_id}`）及白名单分桶参数。
- **匿名遥测与透明告知**：
  - 新增 `backend/app/core/telemetry.py` 与 `POST /api/v1/lims/telemetry/event`，按日轮转写入 `logs/telemetry_YYYYMMDD.jsonl` 并自动清理超 30 天明细（零 PII、不改业务表）；前端仅采集精简匿名事件并在看板底栏公开透明告知说明。
- **只读周度诊断与迭代治理**：
  - 新增 `scripts/weekly_diagnostic.py`，只读输出不可变周报归档 `reports/YYYY-Www/`（含 `manifest.json`、`method_snapshot.json`、`diagnostic.json`、`diagnostic.md`），覆盖方法字典漂移、历史修订量、样本代表性（<5 人隐藏）、任务流转、ETL 对账独立健康度、双口径「集中检毕簇」观察项及接口 P50/P95（`n<100` 标仅供观察）。
  - 新增 [iteration_governance.md](iteration_governance.md)（含生产源库批量线索只读摸底结论与防过度迭代红线）及 [change_impact_log.md](change_impact_log.md) 改动效果台账。

## 2026-12-22 · 三项跨页口径一致性对齐（检验周期 / 超期未检 / 员工工时）

- **检验周期明细表**（`cycle-time/page.tsx`）：改用各方法独立的 `dim_method.target_days` 判达标并新增「目标时限」列（无时限带 `*` 回落默认 14 天）；`methodTargetsQuery` 缓存由 `Infinity` 改为 5 分钟。
- **超期未检**（`stats_service.py` / `overdue/page.tsx`）：顶部 4 张卡片与下方饼图、明细表统一按所选截止日 `as_of` 历史回溯（保证三类已收样未授权之和等于未完成饼图合计）；明细表「分配至今」由自然日改按**工作日**计算，与检验时限同口径，并补齐明细 CSV 导出。
- **员工工时**（`stats_service.py`）：`get_workload_by_method` 保留未分配检项并消除重复 JOIN，与顶部总工时 KPI 合计严格对齐（按人排名仍排除未分配）。

## 2026-12-22 · 看板 P0 缺陷集中修复、观测日志与门户会话同步

- **问题修复（对应全面体检报告第一阶段 P0）**
  - 样本总览（`get_sample_list` / `samples/page.tsx`）：「未送样」改按请验日期 `request_dt` 筛选，「已完结」排除取消状态 `X`，新增批号 `batch_number` 模糊搜索，检测员列关联 `dim_employee` 展示姓名。
  - 员工工时（`get_workload_kpi`）：缺失工时检测改查 `m.std_minutes IS NULL` 并排除 `X/U`，消除字典留空漏报与取消项误报。
  - 图表防残影与导出：`monthly`、`cycle-time`、`tester` 页 `<ReactECharts>` 统一加 `notMerge={true}`；月度报表透视表新增 CSV 导出；导航栏新增「门户」返回入口。
  - Admin 后台（`employees.py` / `methods.py` / `admin/page.tsx`）：补齐员工姓名必填与非负工时/正整数时限校验，支持显式清空工时/时限为 `NULL`；方法 Excel 导入新增 `target_days` 列支持，拦截非 `.xlsx` 文件并透传真实报错；方法表与员工表新增实时搜索框。
  - 会话与错误提示：同步 `cmab-hub` 最新 `cmabSession.ts`（含 `password_change_reason`）；登录页拦截 `must_change_password` 并提示前往 `/mdm/` 改密码；新增 `formatApiError` 区分 `403` 权限提示，不再误报后端未启动。
- **观测日志与健壮性**
  - `main.py` 新增轻量请求与慢查询结构化日志中间件（`api_access`，记路径/参数键/耗时/状态码与 `>=500ms` 慢接口标记，无 PII、不落库）。
  - `get_data_freshness` 增 `raw_db` 异常降级；`/api/v1/health` 异常返回 `503` 且隐藏底层异常堆栈；`get_method_monthly` 改范围连接消除 `TO_CHAR` 索引失效；修正 `backend/Dockerfile` 默认端口为 `8030` 并清理前端 3 条 ESLint 警告。
- **同步起草数据治理方案**：针对 97 条 Oracle `Test Editing` 物理删项幽灵检项，产出 `cmc-schema-migrations` + `rd-lims-etl` 源端对账与软隔离方案待审批。

## 2026-12-22 · 检验员工作台 V1 评价体系上线实现

- **依据与范围**　严格按 Antigravity 与 GPT 基于 Linux 生产快照（`run_id = 1815`、`as_of = 2026-12-22`）交叉验证后的最终收敛决议（见[统一规范](tester_evaluation_spec.md) §8）改造 `/dashboard/tester`。
- **变更**
  - 后端（`tester_service.py` / `schemas/lims/tester.py` / `api/v1/lims/tester.py`）：产出正式改按 `test_completed_dt`（检毕日）归属；个人在手拆分「本人已分配待检毕（要求 `assigned_dt` 非空且早于截止点）」与「检毕待授权（复核环节）」并附标准工时；新增日均标准工时、方案 B 个人检验速度分位（6M 主窗 + `<10` 回退 12M，严排当月，下界阶梯加权中位数，小样本标灰不告警）、分配→检毕实际周期 P90 及慢件数、严格守恒任务消化率（附末 3 工作日集中派单提示）。
  - 前端（`frontend/app/dashboard/tester/page.tsx` / `frontend/lib/api.ts`）：重构为 4 张主卡片 + 2 项辅助指标条，新增统计期选择器（支持回看近 6 个完整月）、缺失工时方法单列提示与「本人待检」筛选。
  - 文档与测试：同步更新[统一规范](tester_evaluation_spec.md) §8、[工作台口径](tester_workbench.md)、[项目说明](README.md)与 `tests/test_tester_service.py`（34 项测试全部通过）。
- **验证**　本地 `pytest`（34/34）、真实 `asyncpg` 联调、`tsc --noEmit`、`eslint`、`next build` 全部通过；Linux `run_id = 1815` 2026-09 至 2026-12 重算结果与交叉验证基线一致（历史月末全组待检 `320 / 362 / 340` 零误差对齐）。

## 2026-12-22 · 检验员评价统一规范首次生产核验

- **依据与范围**　按[统一规范](tester_evaluation_spec.md)核验 V01–V10、EXP-1–4。生产同步批次 1815，主范围 TT7 的 2026 年 9–11 月，12 月至今单列。
- **发现**　需分清分配操作人与接单人，按源端对账结果隔离未匹配项，区分已分配待检与待授权。生产工作日函数不计起日、计止日。建议按检毕日看产出，同方法历史百分位先作个人趋势，暂缓个人按期率和超额按期率。
- **验证与交付**　核对生产结构、原始与分析层检项、源端编号、月度任务平衡及两种算法的分位值。报告和 T1–T5 仅在本机 `output/lims-evaluation-20261222-run1815/`，含人员信息的文件不随文档分发。
- **状态**　已更新文档入口，未改统一规范。尚待第二方独立对照和业务抽查。未修改或测试业务代码，未写入生产库、迁移、部署、提交或推送。

## 2026-12-22 · 检验员工作量与交付效率设计 V0.1

- **需求与原因**　负责人希望在现有 LIMS 看板上区分检验员产出、检验阶段周转和实验室交付，减少跨月授权、方法结构和未结任务对个人比较的影响。工作质量评价不纳入 LIMS。
- **变更**　新增[设计评审稿](tester_evaluation_design.md)及同版 PDF 阅读副本。在[项目说明](README.md)和[现行工作台口径](tester_workbench.md)中补充入口，注明历史时限覆盖数的日期及开检人为空的解释限制。
- **验证**　核对本地看板、上游字段映射和统计定义。独立复算七条模拟检项的到期日、跨月归属、标准工时、周期分位数、按期率和周期指数，核对方法构成示例。PDF 共 12 页，已逐页检查版面并核对各节正文和表格。
- **状态**　仅文档。评审细则、参数和数据覆盖待 Linux 只读核验。未修改或测试业务程序，未连接数据库，未执行迁移或部署，未提交或推送。
