# Biacore（两台）数据源实测记录

> **全部结论为 2026-12-21 实机验证，非推测。** 与 `source-survey-flex2.md` / `-vicell.md` 同体例。
> 通用规范见 [`INGEST-STANDARD.md`](./INGEST-STANDARD.md)。

---

## 1. 两台设备概况与网络连通性（2026-12-21 实测）

| 项 | 第一台 | 第二台 |
|---|---|---|
| IP 地址 | `10.0.13.24` | `10.0.13.47` |
| NetBIOS 主机名（`nmblookup -A`） | **`CZC1079M4B`** | **`SA18215201`** |
| MAC 地址 | `00-23-24-28-45-E2` | `6C-0B-84-3F-1C-57` |
| 域 / 工作组 | `TTLAB`（已加域） | `TTLAB`（已加域） |
| 机器名（沿用 NAS 既有目录） | **`CZC1079M4B_Biacore`** | **`SA18215201_Biacore`** |
| 操作系统 | **Windows 7**（已过微软支持期 → 报 IT 登记） | **Windows 7**（已过微软支持期 → 报 IT 登记） |
| 网络延迟 / 445 端口 | ~0.3 ms / 开放 | ~0.4 ms / 开放 |
| 支持的 SMB 方言（`nmap smb-protocols`） | SMBv1 / 2.0.2 / **2.1.0**（最高 **2.1**） | SMBv1 / 2.0.2 / **2.1.0**（最高 **2.1**） |
| 安全观察 | ⚠️ **SMBv1 仍启用**（报 IT 安全登记） | ⚠️ **SMBv1 仍启用**（报 IT 安全登记） |

### 账号与权限边界（已实测验收合格 ✅）

- 两台工作站均新建**本机普通账号** `instrument_reader`（非管理员，密码永不过期）。
- 凭据独立存放于 Linux `/etc/instrument-ingest/biacore.cred`（`chmod 600 root:root`，不使用 2026-08-03 曾外泄的旧 Vi-CELL 密码）。
- 共享权限均已移除 `Everyone`，仅授权本机 `instrument_reader` **Read**（只读）；NTFS Security 保留原继承权限，不影响仪器软件与本机操作员写入。

**权限边界实测结果（2026-12-21）：**

| 目标 | `CZC1079M4B` (`10.0.13.24`) | `SA18215201` (`10.0.13.47`) | 判定 |
|---|---|---|---|
| `C$` | `NT_STATUS_ACCESS_DENIED` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `D$` | `NT_STATUS_ACCESS_DENIED` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `ADMIN$` | `NT_STATUS_ACCESS_DENIED` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `BIAUsers$` (`D:\BIA Users`) | 可读，写测试报 `Read-only file system` | 可读，写测试报 `Read-only file system` | ✅ 合格 |
| `Biacoreresults$` (`D:\Biacore results`) | 可读，写测试报 `Read-only file system` | 可读，写测试报 `Read-only file system` | ✅ 合格 |

### ⚠️ 域机挂载关键实测坑：`domain=<主机名>` 不可省

两台工作站均加入了 `TTLAB` 域，而 `instrument_reader` 是本机账号：
- `smbclient //10.0.13.24/BIAUsers$ -A /etc/instrument-ingest/biacore.cred -m SMB2`（不传 `-W`）实测返回 **`NT_STATUS_IO_TIMEOUT`**；
- 显式传入 `-W CZC1079M4B`（挂载参数写 **`domain=CZC1079M4B`**）瞬间秒通。
- `SA18215201` 不传也能通，但两台挂载均统一显式指定 `domain=<本机主机名>`，彻底消除对域控认证的依赖。

---

## 2. 四个共享内容盘点（2026-12-21 临时 `ro` 挂载全量实测）

| 机器名 | 共享名（本地目录） | 子目录数 | 文件数 | 总大小 | mtime 时间跨度 | 主要文件类型 | 最大单文件 |
|---|---|---:|---:|---:|---|---|---:|
| `CZC1079M4B_Biacore` | `BIAUsers$`（`D:\BIA Users`） | 149 | 807 | 1.54 GB | 2019-02-23 → 2026-11-19 | `.blr`(653), `.method`(105), `.bwimmob`(30), `.png`(8), `.bme`(4), `.pdf`(4), `.txt`(2), `.docx`(1) | 31.84 MB |
| `CZC1079M4B_Biacore` | `Biacoreresults$`（`D:\Biacore results`） | 186 | 1,688 | 2.46 GB | 2018-08-30 → 2026-11-27 | `.pdf`(1112), `.bme`(442), `.blr`(131), `.docx`(3) | 33.41 MB |
| `SA18215201_Biacore` | `BIAUsers$`（`D:\BIA Users`） | 15 | 246 | 0.14 GB | 2019-04-05 → 2026-12-21 | `.method`(132), `.blr`(69), `.bwimmob`(45) | 26.41 MB |
| `SA18215201_Biacore` | `Biacoreresults$`（`D:\Biacore results`） | 61 | 724 | 1.42 GB | 2024-11-13 → 2026-12-21 | `.pdf`(444), `.blr`(157), `.bme`(123) | 35.12 MB |
| **合计** | 4 个共享 | **411** | **3,465** | **5.56 GB** | 2018-08 → 2026-12 | — | 35.12 MB |

### 实测特征与工程含义

1. **两个目录高度互补（必须都抓）**：
   - `BIA Users` 主要是仪器原始运行结果（`.blr`）与方法/偶联模板（`.method` / `.bwimmob`）；
   - `Biacore results` 主要是评估结果（`.bme`）、导出报告（`.pdf`）及部分 `.blr`，总计 2,412 个文件（3.88 GB）此前从未被老脚本备份过。
2. **Windows 原始创建时间（CIFS xattr）全部可读**：
   - 四个共享抽样读取 `user.cifs.creationtime` 全部成功，且原始创建时间与修改时间确实不同（如 `.blr` 下午创建、次日早晨写完；`.bme` 评估文件几天后修订）。采集脚本直接复用 `vicell/smb_metadata.py` 留存完整原始元数据。
3. **超长文件名 + 中文/特殊字符**：
   - 实测单文件名最长已达 **213 字节**（逼近 Linux/CIFS 的 255 字节上限），且包含中文目录（如 `偶联`）、括号、逗号、空格与希腊字母（如 `TNF-α`）。
   - **要求**：原子写入临时文件必须使用**固定短名**（如 `.__biacore.<pid>.<seq>.tmp`），绝不能用 `<原文件名>.part...`；`.rev` 版本快照名拼接后若超过 250 字节须安全截断并附短哈希，避免 `ENAMETOOLONG`。
4. **单文件体积与嵌套目录树**：
   - 最大单文件 35.12 MB，目录任意多层嵌套（按项目/靶点/实验类型分目录）。采用流式分块读写（1 MB chunk）与递归扫描（逐条容错）。
5. **无明显垃圾文件**：四个共享均未发现 `Thumbs.db` / `desktop.ini` / `~$*` 等杂物；脚本仍按常规排除 `$RECYCLE.BIN`、`System Volume Information`、`Thumbs.db`、`desktop.ini`、`.DS_Store`。

---

## 3. 旧计划任务与 NAS 现状（2026-12-21 核查）

| 项 | `CZC1079M4B_Biacore` | `SA18215201_Biacore` |
|---|---|---|
| 旧任务入口 | Windows Task Scheduler `Daily_Backup`，每日 `04:46`，运行账号 **`TTLAB\backupuser`**（域账号，⚠️ **绝不可停用/删除，Linux NAS 挂载共用此账号**） | 同类 `C:\Scripts\Daily_backup.bat`，旧版 `Check_Today_Backup_md5.py`（MD5，无 state JSON） |
| 旧脚本源目录 | `D:\BIA Users`（`robocopy /E` 推至 `Daily/CZC1079M4B_Biacore/` 根下） | `D:\BIA Users` |
| NAS 现状 | 仍在运行（2026-12-21 `04:46` 成功，807 文件 / 1.54 GB）；日志显示 NAS 侧有 **3 个 `*EXTRA File`**（源端已删，靠 `/E` 保留） | **`Daily/`、`Logs/`、`Checksums/` 均为空（0 文件）**，自 2026-03-16 创建以来从未成功写入 |
| 状态文件冲突点 | `State/CZC1079M4B_Biacore_backup_state.json` 仍由旧脚本每日覆写 | 无旧 state 文件 |

---

## 4. 归档策略与负责人确认决策（2026-12-21 确认）

1. **数据源分类（对齐 `INGEST-STANDARD.md` §5）**：
   - 两个目录均属 **A 类（单文件为主，偶有评估文件 `.bme` 或方法 `.method` 修改）**。
   - 按 `相对路径 + size + mtime` 快速跳过未变文件；新增文件流式读写 + 双向 SHA-256 校验；内容变化严格遵守 **append-only**，保留原件不覆盖，另存 `.rev<RUN_TAG>` 版本快照并记录 WARNING；源端删除只告警不删归档。
2. **NAS 目录布局（方案 A，已确认）**：
   - 两台结构 100% 统一，按源文件夹原名在机器目录下建独立子目录：
     - `Daily/<机器名>/BIA Users/...`
     - `Daily/<机器名>/Biacore results/...`
   - `CZC1079M4B_Biacore` 根目录中原先由老脚本留下的 5 个历史文件夹（`008/`、`009/`、`C/`、`Immobilization/`、`Methods And Templates/`，含 3 个源端已删文件）**原样保留不动**，不删除、不迁移。
   - 后续若需增加第 3/4 个目录，只需在 Win7 开只读共享、Linux 挂载并在 `.env` 的 `BIACORE_SOURCES` 追加一项即可，零代码改动。
3. **采集班次（仅夜班 `02:00`，已确认）**：
   - 两台均为 Win7 + SMB 2.1，且无下游实时 ETL，仅纳入 `instrument-ingest-night.timer`（每日 `02:00`），避开白天做样占用和 SMB2 信用耗尽风险。
   - 心跳间隔 `24h`，最大静默阈值 `72h`；两台均加入 `heartbeat-check.service` 的 `--expect`。
4. **多台架构**：
   - 一个 `biacore/` 目录 + 一份脚本 `biacore/biacore_ingest.py`（仅 Python 标准库）；
   - 每台独立配置文件 `/etc/instrument-ingest/biacore-<机器名>.env`，由 `tools/run-ingest.sh night` 遍历执行，前一台失败不拖垮后一台。

---

## 5. 待办（与代码无关或后续阶段）

- [ ] 报 IT 安全登记：两台工作站均为 Windows 7 且启用了 SMBv1
- [ ] 完成 Linux 首次全量归档并观察 1–2 个凌晨自动运行与心跳全绿后，确认旧计划任务已永久停用（并清理两台 Win7 中无需保留的旧脚本/计划任务，不动 `TTLAB\backupuser` 域账号）
- [ ] 在 `cmc_analytics.dim.equipment_master` 补充两台 Biacore 设备条目（关联 `cmab_mdm.eqp.equipment`）
- [ ] 切换完成后，同步更新 `cmc-platform-monitor`（D14），将两台 Biacore 从“外部未接入”收编到统一归档视图，避免重复计数
