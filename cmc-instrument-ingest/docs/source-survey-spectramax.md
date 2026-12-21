# SpectraMax 190 酶标仪数据源实测记录

> **全部结论为 2026-12-21 实机验证，非推测。** 与 `source-survey-biacore.md` 同体例。
> 通用规范见 [`INGEST-STANDARD.md`](./INGEST-STANDARD.md)。

---

## 1. 工作站与网络连通性（2026-12-21 实测）

| 项 | 值 |
|---|---|
| 仪器型号 | Molecular Devices **SpectraMax 190**（酶标仪，SoftMax Pro） |
| IP 地址 | `10.0.13.26` |
| NetBIOS 主机名（`nmblookup -A`） | **`WIN-PT98HKGBH9T`** |
| MAC 地址 | `6C-0B-84-69-8A-BB` |
| 域 / 工作组 | `TTLAB`（已加域） |
| 机器名（2026-12-21 确认） | **`WIN-PT98HKGBH9T_SpectraMax190`**（一旦确立不再改名） |
| 操作系统 | **Windows 7**（已过微软支持期 → 报 IT 登记） |
| 网络延迟 / 445 端口 | ~0.8 ms / 开放 |
| 支持的 SMB 方言（`nmap smb-protocols`） | SMBv1 / 2.0.2 / **2.1.0**（最高 **2.1**） |
| 安全观察 | ⚠️ **SMBv1 仍启用**（报 IT 安全登记） |

### 账号与权限边界（已实测验收合格 ✅）

- 工作站已新建本机普通账号 `instrument_reader`（非管理员，密码永不过期），使用与两台 Biacore 相同的新强密码。
- 共享权限已移除 `Everyone`，仅授权本机 `WIN-PT98HKGBH9T\instrument_reader` **只读（Read）**。
- 实测边界：

| 目标 | 结果 | 判定 |
|---|---|---|
| `C$` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `D$` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `E$` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `ADMIN$` | `NT_STATUS_ACCESS_DENIED` | ✅ 合格 |
| `TT$` (`E:\TT`) | 可读，写测试报 `Read-only file system` | ✅ 合格 |

挂载参数显式指定 `domain=WIN-PT98HKGBH9T` 与 `vers=2.1`，彻底避免域机认证歧义。

---

## 2. 共享内容盘点（2026-12-21 临时 `ro` 挂载全量实测）

| 共享（本地路径） | 子目录数 | 文件数 | 总大小 | mtime 时间跨度 | 文件类型分布 | 最大单文件 |
|---|---:|---:|---:|---|---|---:|
| `TT$`（`E:\TT`） | 31 | 661 | 425.38 MB（0.42 GB） | 2024-06-13 → 2026-12-18 | `.sdax`(553)、`.pdf`(108) | 1.59 MB |

顶层业务子目录（全部含中文，UTF-8 读取正常）：
`C1q`、`CDC`、`HCP`、`游离巯基测定`、`生物学活性`、`结合活性`、`葡萄糖含量测定`。

### 实测特征

1. **体量轻、结构纯净**：共 661 个文件、仅 `.sdax`（SoftMax Pro 原始结果与模板）和 `.pdf` 报告，未发现垃圾或临时锁文件；最长文件名 79 字节、最长相对路径 103 字节。
2. **Windows 原始创建时间可读**：实测 `user.cifs.creationtime` 可读且与修改时间区分明确（如 `C1q/007Y/007Y C1q亲和力检测模板.sdax` 创建 `2026-12-04T15:42:38+08:00`、修改 `2026-12-05T16:01:12+08:00`）。
3. **NAS 现状**：NAS `Daily/` 下无既有目录，全新接入、零冲突。

---

## 3. 归档策略（2026-12-21 已确认）

1. **类型分类**：**A 类**（单文件结果为主，模板 `.sdax` 偶有更新 → append-only 保留原件并另存 `.rev<RUN_TAG>` 快照）。
2. **NAS 目录布局**：`Daily/WIN-PT98HKGBH9T_SpectraMax190/TT/...`（按源目录名落盘，后续增加新目录只需追加 `SPECTRAMAX_SOURCES` 配置，零代码改动）。
3. **脚本复用**：与 `biacore/` 共用 `tools/tree_ingest.py` 通用目录树引擎，独立入口 `spectramax/spectramax_ingest.py`（`v1.0.0`）与独立配置文件 `/etc/instrument-ingest/spectramax-WIN-PT98HKGBH9T_SpectraMax190.env`。
4. **运行班次**：仅纳入 **`02:00` 夜班**（Win7 SMB 2.1，避开白天实验；无下游实时 ETL），心跳间隔 `24h` / 静默阈值 `72h`，加入 `heartbeat-check.service` 的 `--expect`。

---

## 4. 待办

- [ ] 报 IT 安全登记：该工作站为 Windows 7 且启用了 SMBv1
- [ ] 在 `cmc_analytics.dim.equipment_master` 补充该酶标仪条目（关联 `cmab_mdm.eqp.equipment`）
- [ ] 上线跑稳后在 `cmc-platform-monitor` 同步纳入展示
