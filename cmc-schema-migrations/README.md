# cmc-schema-migrations

CMC 数据平台**多个共享数据库结构的单一真理来源**，用多环境 Alembic 管理。

本项目集中维护以下数据库的结构迁移；应用可有自身 ORM，集中迁移不依赖某个应用的 ORM 自动生成。实际入口以 dbmig 和 Alembic 环境配置为准：

| 库 | 实例（端口）| 主要使用方 |
|---|---|---|
| `cmc_rd` | rd_pg : 5432 | rd-lims-etl（raw + meta）|
| `cmc_analytics` | rd_pg : 5432 | dashboard / quality-analytics / 各 ETL（dim/staging/mart…）|
| `cmc_data_platform` | rd_pg : 5432 | cmc-inventory / cmc-cost-modeler（material_mgmt / cost_accounting / equipment_mgmt）|
| `cmc_gmp` | gmp_pg : 5434 | qc-lims-etl（GMP LabVantage raw + meta）|
| `cmab_qv` | gmp_pg : 5434 | qv-validation-platform 验证部平台（validation / mapping / audit / meta，白皮书 D8）|
| `mabtech_hr` | mdm_pg：Mac 15432 / Linux 5433（执行前核对） | cmab-hr-platform；迁移代码已验证，既有实例中新库未创建 |

> `cmab_mdm`（MDM Portal）**不在此**——它是单一 app 独占库，由 `cmab-mdm-platform` 自带 alembic（autogenerate）管理。
> 但通过 `dbmig` 可用同一套命令访问它（见下）。架构定义见 `CMAB-DA-WP-001` 白皮书。

---

## mabtech_hr 独立链（2026-12-02）

负责人确认复用 mdm_pg、新建独立 mabtech_hr/hr；首批入口、环境段、独立版本目录及 `hr_0001_personnel` 已实现，7 张人员/审计表通过临时 PostgreSQL 迁移与业务测试。**既有 mdm_pg 下 HR 库尚未创建，未部署或导入真实资料**。详细归属见[白皮书 D15](../../CMAB_Data_Architecture_Whitepaper_V0_4.md)和[HR 架构第 13 节](../../cmab-hr-platform/docs/ARCHITECTURE.md)。

连接必须显式设置 `HR_PG_HOST`、`HR_PG_PORT`、`HR_PG_USER`、`HR_PG_PASSWORD`，禁止使用 RD 默认或 MDM 运行凭据；Mac 15432、Linux 登记 5433，执行前复核实际目标。新库与专用角色须另按授权准备，迁移要求预建 `mabtech_hr_app` 非所有者运行角色，不创建密码。数据库创建和业务导入不由 Alembic 代办。目标明确后通过 `./dbmig mabtech_hr upgrade hr_0001_personnel` 执行，并检查 `current`。初始迁移禁止自动降级删除历史，回退须制定独立恢复方案。

`dbmig` 默认使用本项目 `.venv/bin/alembic`；隔离测试可通过 `DBMIG_ALEMBIC` 显式指定解释器配套的 Alembic。HR 的配置路径与当前目录无关，其他数据库的既有连接逻辑保留。HR 测试入口在人事项目 `scripts/test_isolated.py`，只连接本次创建的临时 55435 集群；未改 MDM 自带迁移或其数据库。

## 统一入口：`dbmig`

无论改哪个库，命令都一样：

```bash
./dbmig list                          # 看所有库的当前版本
./dbmig <库> revision -m "改了啥"      # 写迁移
./dbmig <库> upgrade head             # 落地
./dbmig <库> history                  # 历史
./dbmig <库> current                  # 当前版本
```

`<库>` ∈ `cmc_rd` / `cmc_analytics` / `cmc_analytics_training` / `cmc_data_platform` / `cmc_gmp` / `cmab_qv` / `mabtech_hr` / `cmab_mdm`。
（`cmab_mdm` 会自动转发到 `cmab-mdm-platform/backend` 的 alembic。）

底层其实是 `alembic -n <库> ...`（一个 `alembic/env.py` 按 `-n` 选库），`dbmig` 只是薄封装。

---

## 日常工作流（任何库、任何实例，完全一致）

```
Mac 开发：
  1. 改 schema（写迁移）
     ./dbmig <库> revision -m "add foo column"
  2. 编辑生成的迁移 .py（写 upgrade/downgrade）
  3. ./dbmig <库> upgrade head          ← 落到 Mac 测试
  4. 跑应用验证
  5. git commit + git push

Linux 部署：
  6. ssh -p 13568 prometheus@172.19.0.105
  7. cd /opt/cmc-schema-migrations && git pull
  8. ./dbmig <库> upgrade head
  9. ./dbmig <库> current 验证
```

**铁律**：所有结构变更（schema/表/列/索引/约束/视图/函数）必须经 Alembic。
**永远不要**手动 `psql -c "ALTER TABLE..."` 改库。详见 [`SOP.md`](./SOP.md)。

---

## 首次在一台新机器上用（bootstrap）

```bash
git clone git@github.com:qingcheng81/cmc-schema-migrations.git
cd cmc-schema-migrations

# 1) 建 venv（用 uv）
uv venv .venv
uv pip install -r requirements.txt --python .venv/bin/python

# 2) 配 .env（含 DB 密码，不入库）
cp .env.example .env
#   填 PG_USER / PG_PASSWORD / 端口
chmod 600 .env                 # 含库密码，收紧为仅本人可读写

# 3) 看状态
./dbmig list
```

`.env` 用**共享凭据**（一套 `PG_USER`/`PG_PASSWORD` + 端口按库），且 **Mac(docker) 与 Linux(原生) 端口相同**，所以同一份 `.env` 两端通用。

> ⚠️ `.env` 是明文数据库密码，务必 `chmod 600`（仅本人可读写），别留成全用户可读的 `644`。Mac、Linux 两端都要。

> **从空库重建**：每个库都有一个能从空库一把建出全部结构的 baseline。
> 新库：`createdb <库>` 后 `./dbmig <库> upgrade head` 即可。

---

## 连接模型（`.env`）

```bash
PG_HOST=127.0.0.1
PG_USER=postgres
PG_PASSWORD=...          # Mac docker 与 Linux 原生 已统一为同一值
PG_PORT_RD=5432          # cmc_rd / cmc_analytics / cmc_data_platform
PG_PORT_GMP=5434         # cmc_gmp / cmab_qv
```

`alembic/env.py` 据 `-n <库名>` 自动拼连接串：`cmc_gmp` / `cmab_qv` 走 `PG_PORT_GMP`，其余走 `PG_PORT_RD`。

---

## 仓库结构

```
cmc-schema-migrations/
├─ dbmig                          # ★ 统一入口脚本
├─ alembic.ini                    # 多 section（每库一段）
├─ alembic/
│  ├─ env.py                      # 共享：按 -n <库> 拼连接
│  ├─ script.py.mako
│  ├─ baselines/                  # 各库全量结构快照（baseline 迁移引用）
│  │  ├─ cmc_rd.sql / cmc_analytics.sql / cmc_data_platform.sql / cmc_gmp.sql
│  └─ versions/
│     ├─ cmc_rd/                  # 每库独立 versions 目录与版本表
│     ├─ cmc_analytics/
│     ├─ cmc_data_platform/
│     ├─ cmc_gmp/
│     └─ _legacy/                 # 旧 001-004（已归档，不再使用）
├─ assets/                        # 历史 DDL 片段（_legacy 迁移引用）
├─ deploy/linux-native/           # ★ Linux 三实例部署 runbook + 纪要 + schema 快照
├─ tools/                         # 盘点/对比脚本（半年体检用）
├─ .env.example  .gitignore  requirements.txt
└─ README.md  SOP.md
```

---

## 部署与架构

- **Linux 三原生 PG 实例**（rd_pg:5432 / mdm_pg:5433 / gmp_pg:5434）的完整部署见
  [`deploy/linux-native/README.md`](./deploy/linux-native/README.md)，过程纪要见同目录
  `部署纪要_2026-06-03.md`。
- Mac 用 Docker（rd_pg / gmp_pg / cmab-mdm-postgres），Linux 用原生集群，端口对齐。

---

## 漂移体检（兜底）

万一有人绕过 Alembic 直接改库，靠 `tools/` 下的盘点+对比脚本发现。建议每月一次。
正常情况下，`git pull` + `./dbmig <库> upgrade head` 就能保证两端一致。

快速列级对比（任一库）：导出两端 `information_schema.columns` 指纹并 diff。

---

## 历史背景（简记）

- **2026-05-13**：`cmc_data_platform` 曾双环境漂移 116 处，手动对齐后记录在旧 `003`。
- **2026-06-03**：Mac 大重构——`postgres16` 容器删除、库迁入 `rd_pg`、单库拆为多库
  （cmc_rd / cmc_analytics / cmc_gmp / cmab_mdm），`meta`/`raw_qc_lims` 等拆走。
- **2026-06-04**：Linux 重建为三原生实例并与 Mac 对齐；本仓库改为**多环境 alembic** 管 4 库，
  每库重做干净 baseline（旧 001-004 归档 `_legacy`），加 `dbmig` 统一入口，git 化接通两端。

完整经过见 `deploy/linux-native/部署纪要_2026-06-03.md`。

### HR 排班增量版本（2026-12-02）

hr_0002_schedule 衔接 hr_0001_personnel，新增 schedule_week、schedule_revision、table_preference 三表，保留既有七表内容及权限；修订只追加，不自动降级删除。应用及迁移在合成隔离库通过 85 项后端/数据库与 10 项浏览器验证，另校验从 0001 升级时旧表内容不变。2026-12-02 获用户明确授权后，本机独立持续试用库已完成备份、无网络临时库完整恢复及增量验证，再通过 `./dbmig mabtech_hr upgrade hr_0002_schedule` 升级；354 名员工、七张旧表全部内容及序列保持。新三表初始为空，修订保护及运行角色授权已核对。HR 前后端已启用新版，备份和报告在 HR 项目 `.local/backups/schedule-20261202-194512/`。既有 mdm_pg 下正式 HR 库仍未创建，Linux 未发布。
