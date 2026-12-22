# 检验员工作台（/dashboard/tester）需求与口径（V1 评价体系）

> 2026-12-22 升级至 V1 评价体系（双模型交叉验证收敛定稿，详见 [tester_evaluation_spec.md](tester_evaluation_spec.md) §8）。
> 数据只读 `cmc_analytics.mart.v_test_task_monitor` + `mart.dim_employee` + `mart.dim_method`，不新增任何表/视图，不跨库直连 `cmc_rd`。

## 1. 入口、选人与统计期

- 顶部导航栏「检验员」标签，URL 支持 `?tester=<工号>` 直达某人。
- 默认选中登录人自己（`username = dim_employee.employee_id`）；不在名单时选首位。
- 左侧边栏「检验组」仅过滤检验员下拉名单；页面顶部自带「统计期」选择器（默认「本月至今」，支持回看近 6 个完整自然月，传月末日期作为 `as_of`）。
- 检验员名单 = 有个人在手检项（已分配未检毕或检毕待授权）或近 12 个月有检毕记录的非空 `tester`。

## 2. 顶部 4 张主卡片 + 2 项辅助指标

| 区域 | 指标 | 正式口径 |
|---|---|---|
| **主卡片 1** | **在手任务** | 拆分 **本人已分配待检毕（`V`）** 与 **检毕待授权（`C`，复核环节）**，附各自标准工时与超期预警。`V` 态严格要求 `assigned_dt IS NOT NULL AND assigned_dt < as_of+1d`，不把未分配或次月才分配的任务计入个人在手 |
| **主卡片 2** | **完成标准工时** | 改按 **`test_completed_dt`（检毕日）** 归属，区间 `[月初, as_of+1d)`，排除样品/检项 `X/U`；附检毕检项数、上月整月对照及缺失工时占比 `> 5%` 提醒（缺失方法单列，不参与工时加权速度计算） |
| **主卡片 3** | **日均标准工时** | `完成标准工时 ÷ 当期已过理论工作日`（周一至周五含起止，零分母返回 `null`），附“上月整月日均”对照，解决月中与整月不可比 |
| **主卡片 4** | **个人检验速度分位** | **方案 B（中位秩百分位）**：每条有效检项计算 `assigned_dt → test_completed_dt` 工作日在同方法历史分布（前 6 完整月，样本 `< 10` 回退前 12 完整月，严排评价当月）中的百分位 $P_i \in [0, 1]$，按 `std_minutes` 加权取下界阶梯中位数。**越低越快，<50% 快于历史中位，仅作个人历史纵向趋势，不作跨岗位排名**；有效样本 `< 10` 或有效工时 `< 5h` 时标灰不告警；百分位 100% 时配合实际中位天数展示 |
| **辅助 1** | **检验周期 P90 及慢件数** | 当期 `assigned_dt → test_completed_dt` 实际工作日 P90（有效样本 `< 10` 不展示）+ 耗时严格高于同方法历史 P90 的慢件数量 |
| **辅助 2** | **任务消化率** | 严格守恒口径：`本人任务池内由本人检毕工时 / (期初已分配未检毕工时 + 本期新增分配工时) × 100%`，零分母返回 `null`，不强制封顶 100%；附池内明细与最后 3 工作日新分工时占比 `> 30%` 提示 |

## 3. 在手任务清单与辅助图表

- 范围同「在手任务」卡；默认按 `sample_received_dt` 升序；同时展示 `分配至今(工作日)`（个人可控耗时）与 `收样至今(工作日)`（全流程耗时）。
- 快捷筛选：全部 / 本人待检 / 已超时限 / 即将超时限 / 检毕待授权；支持「按检项 / 按样品」切换与 CSV 导出。
- 辅助图表：「在手检项按方法汇总」+「近 6 个月检毕趋势」（按检毕月归属，tooltip 展示日均工时、速度分位与 P90）。

## 4. 后端接口（均挂 `require_view`）

| 接口 | 参数 | 说明 |
|---|---|---|
| `GET /api/v1/lims/tester/list` | `groups[]` | 检验员名单及当前个人在手数 |
| `GET /api/v1/lims/tester/summary` | `tester`、`as_of`(默认今天)、`default_target`(14)、`soon_days`(2) | 4 张主卡片 + 2 项辅助指标完整数据 |
| `GET /api/v1/lims/tester/tasks` | 同上 | 截至 `as_of` 的个人在手检项明细 |
| `GET /api/v1/lims/tester/monthly` | `tester`、`months`(6)、`as_of`(默认今天) | 近 N 月检毕趋势（含日均工时、速度分位、P90） |

代码位置：`backend/app/api/v1/lims/tester.py`、`backend/app/services/lims/tester_service.py`、`backend/app/schemas/lims/tester.py`、`backend/tests/test_tester_service.py`、`frontend/app/dashboard/tester/page.tsx`、`frontend/lib/api.ts`。

## 5. 已知边界与待办数据治理

- **PA820011 标准工时补录**：由业务负责人确认标准分钟后在 Admin 页面维护，禁止程序自行推算。
- **源库物理删除未匹配检项**：Oracle `Test Editing` 删项造成的幽灵检项需在 `rd-lims-etl` 侧建立源端对账与异常隔离机制（保留追溯，不物理删历史）。
- **个人到期按期率**：暂缓至 V2，待业务在 `dim_method` 补录个人阶段目标时限 `testing_target_days` 后再启用；O−E 超额按期率已淘汰。
- **历史转单与节假日**：当前快照视图无法完全还原历史转单；工作日计算与 `mart.fn_biz_days` 一致（不计起日、计止日、排周末，暂不引入额外节假日历）。
