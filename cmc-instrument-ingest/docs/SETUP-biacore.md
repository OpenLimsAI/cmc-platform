# Biacore（两台）Stage 1 部署与切换说明

数据源实测事实见 [`source-survey-biacore.md`](./source-survey-biacore.md)（2026-12-21 实测）。
本文说明如何在 Linux（`172.19.0.105`）上部署两台 Biacore 的统一归档，并安全停用两台 Win7 上的老计划任务。

| 项 | 第一台 | 第二台 |
|---|---|---|
| 机器名（NAS 目录名） | `CZC1079M4B_Biacore` | `SA18215201_Biacore` |
| 工作站 IP / 主机名 | `10.0.13.24` / `CZC1079M4B` | `10.0.13.47` / `SA18215201` |
| 源共享（Win7，**SMB 2.1**） | `BIAUsers$`、`Biacoreresults$` | `BIAUsers$`、`Biacoreresults$` |
| Linux 只读挂载点 | `/mnt/biacore-czc/biausers`、`/mnt/biacore-czc/results` | `/mnt/biacore-sa18/biausers`、`/mnt/biacore-sa18/results` |
| 归档目标 | `/mnt/ttlab-backups/Daily/CZC1079M4B_Biacore/{BIA Users,Biacore results}` | `/mnt/ttlab-backups/Daily/SA18215201_Biacore/{BIA Users,Biacore results}` |
| 运行用户 | `flex2ingest`（与 FLEX2 / Vi-CELL 一致） | `flex2ingest` |
| 运行班次 | 每日 `02:00` 夜班（`instrument-ingest-night`） | 每日 `02:00` 夜班（`instrument-ingest-night`） |

---

## 1. 凭据文件（2026-12-21 已创建）

已使用 `read -s` 安全写入 `/etc/instrument-ingest/biacore.cred`（`chmod 600`、`chown root:root`），账户为两台 Win7 的本机只读账号 `instrument_reader`（独立强密码，不与历史外泄密码混用）。

> ⚠️ 如需轮换密码，直接在 Linux 用 `read -s` 重写该文件并同步更新两台 Win7 密码；绝不将密码写入命令行历史或提交到仓库。

---

## 2. 挂载（4 个只读 CIFS 挂载点）

创建挂载目录与本地状态目录：

```bash
sudo mkdir -p \
  /mnt/biacore-czc/biausers /mnt/biacore-czc/results \
  /mnt/biacore-sa18/biausers /mnt/biacore-sa18/results \
  /var/lib/biacore-ingest/alerts
sudo chown -R flex2ingest:flex2ingest /var/lib/biacore-ingest
```

`/etc/fstab` 追加以下四行（⚠️ **`ro`、`vers=2.1`、`domain=<本机名>` 三项均不可省略**；缺少 `domain=CZC1079M4B` 会触发认证超时）：

```
# Biacore 第一台（CZC1079M4B / 10.0.13.24）—— ro 不可省，vers=2.1，domain 必须为本机名
//10.0.13.24/BIAUsers$       /mnt/biacore-czc/biausers  cifs  ro,credentials=/etc/instrument-ingest/biacore.cred,domain=CZC1079M4B,vers=2.1,uid=flex2ingest,gid=flex2ingest,file_mode=0440,dir_mode=0550,iocharset=utf8,nofail,_netdev,soft,noserverino  0  0
//10.0.13.24/Biacoreresults$ /mnt/biacore-czc/results   cifs  ro,credentials=/etc/instrument-ingest/biacore.cred,domain=CZC1079M4B,vers=2.1,uid=flex2ingest,gid=flex2ingest,file_mode=0440,dir_mode=0550,iocharset=utf8,nofail,_netdev,soft,noserverino  0  0

# Biacore 第二台（SA18215201 / 10.0.13.47）—— ro 不可省，vers=2.1，domain 必须为本机名
//10.0.13.47/BIAUsers$       /mnt/biacore-sa18/biausers cifs  ro,credentials=/etc/instrument-ingest/biacore.cred,domain=SA18215201,vers=2.1,uid=flex2ingest,gid=flex2ingest,file_mode=0440,dir_mode=0550,iocharset=utf8,nofail,_netdev,soft,noserverino  0  0
//10.0.13.47/Biacoreresults$ /mnt/biacore-sa18/results  cifs  ro,credentials=/etc/instrument-ingest/biacore.cred,domain=SA18215201,vers=2.1,uid=flex2ingest,gid=flex2ingest,file_mode=0440,dir_mode=0550,iocharset=utf8,nofail,_netdev,soft,noserverino  0  0
```

挂载并验证只读锁（4 个点全部必须报 `Read-only file system`）：

```bash
sudo mount -a
for d in /mnt/biacore-czc/biausers /mnt/biacore-czc/results /mnt/biacore-sa18/biausers /mnt/biacore-sa18/results; do
  mountpoint "$d" && sudo -u flex2ingest touch "$d/.probe" 2>&1
done
```

---

## 3. 拉取代码与配置两台 `.env`

```bash
cd /opt/cmc-instrument-ingest && sudo -u prometheus git pull --ff-only
```

为两台机器各生成一份配置（`root:flex2ingest 640`，让 `run-ingest.sh` 以 `flex2ingest` 运行时可读）：

```bash
sudo cp /opt/cmc-instrument-ingest/biacore/biacore-ingest.env.example \
        /etc/instrument-ingest/biacore-CZC1079M4B_Biacore.env
sudo cp /opt/cmc-instrument-ingest/biacore/biacore-ingest.env.example \
        /etc/instrument-ingest/biacore-SA18215201_Biacore.env
sudo chown root:flex2ingest /etc/instrument-ingest/biacore-*.env
sudo chmod 640 /etc/instrument-ingest/biacore-*.env
```

编辑两份文件中的核心差异项：

- **`/etc/instrument-ingest/biacore-CZC1079M4B_Biacore.env`**：
  ```
  BIACORE_MACHINE_NAME=CZC1079M4B_Biacore
  BIACORE_SOURCES=BIA Users=/mnt/biacore-czc/biausers;Biacore results=/mnt/biacore-czc/results
  ```
- **`/etc/instrument-ingest/biacore-SA18215201_Biacore.env`**：
  ```
  BIACORE_MACHINE_NAME=SA18215201_Biacore
  BIACORE_SOURCES=BIA Users=/mnt/biacore-sa18/biausers;Biacore results=/mnt/biacore-sa18/results
  ```

> 后续如需为某台增加新目录：在 Win7 建新只读共享 → `/etc/fstab` 加一行挂载 → 在对应 `.env` 的 `BIACORE_SOURCES` 末尾追加 `;<目标子目录名>=<挂载点>` 即可，无需改代码。

---

## 4. 首跑与安全切换顺序（⚠️ 切勿跳步，避免老脚本撞坏状态文件）

> **为什么 `CZC1079M4B` 必须在首次真跑前先暂停 Win7 老计划任务？**
> 虽然新归档写到 `Daily/CZC1079M4B_Biacore/{BIA Users,Biacore results}` 不会和老目录撞车，但**老脚本每天 `04:46` 仍会覆写同一个 `State/CZC1079M4B_Biacore_backup_state.json`**。按下面顺序切换，可做到零撞车、零断档、随时可回退。

### 步骤 A：两台先跑 `--dry-run`（此时老任务不动，零写入）

```bash
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/biacore/biacore_ingest.py \
  --env-file /etc/instrument-ingest/biacore-CZC1079M4B_Biacore.env --dry-run

sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/biacore/biacore_ingest.py \
  --env-file /etc/instrument-ingest/biacore-SA18215201_Biacore.env --dry-run
```

核对：两台均退出码 0，文件总数与勘察值一致（CZC：807 + 1688；SA18：246 + 724），无预检错误。

### 步骤 B：先完成 `SA18215201_Biacore` 首次全量归档（其 NAS 原为空，无冲突）

```bash
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/biacore/biacore_ingest.py \
  --env-file /etc/instrument-ingest/biacore-SA18215201_Biacore.env
echo "退出码: $?"
```

### 步骤 C：切换 `CZC1079M4B_Biacore`（先暂停 Win7 老任务 + 备份老 state → 立刻首跑）

1. 在 `10.0.13.24`（`CZC1079M4B`）的 Task Scheduler 中，选中 `Daily_Backup` → 点 **Disable（禁用）**（⚠️ **只禁用计划任务，绝不动 `TTLAB\backupuser` 域账号**）。
2. 在 Linux 上备份 NAS 既有老状态文件（留存追溯）：
   ```bash
   sudo -u flex2ingest cp -p \
     /mnt/ttlab-backups/State/CZC1079M4B_Biacore_backup_state.json \
     /mnt/ttlab-backups/State/CZC1079M4B_Biacore_backup_state.json.bak-legacy-20261221
   ```
3. 立刻执行 `CZC1079M4B_Biacore` 首次全量归档（约 4.0 GB，数分钟完成）：
   ```bash
   sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/biacore/biacore_ingest.py \
     --env-file /etc/instrument-ingest/biacore-CZC1079M4B_Biacore.env
   echo "退出码: $?"
   ```

### 步骤 D：首跑核验（全部必须通过）

```bash
# 1. SHA-256 比对表不能有任何非 MATCH 行
for m in CZC1079M4B_Biacore SA18215201_Biacore; do
  echo "=== $m ==="
  F=$(ls -t /mnt/ttlab-backups/Checksums/$m/*_SHA256_Compare_v1_0_0_*.csv | head -1)
  echo "Compare CSV: $F (数据行: $(($(wc -l < "$F") - 1)))"
  tail -n +2 "$F" | tr -d '\r' | awk -F, '$NF != "MATCH"' | wc -l
  echo "Metadata CSV: $(ls -t /mnt/ttlab-backups/Metadata/$m/*_SMB_Metadata.csv | head -1)"
  cat /mnt/ttlab-backups/State/${m}_heartbeat.json
done
```

再跑一遍两台增量，确认**幂等（新增 0、跳过等于总文件数）**，并抽查若干 NAS 文件的修改时间是否为源端原始修改时间（不是归档当天）。

---

## 5. 更新并启用统一 systemd 单元

两台首跑核验通过后，更新夜班采集单元与心跳巡检单元（`day` 单元不变，Biacore 仅在 `02:00` 夜班执行）：

```bash
sudo cp /opt/cmc-instrument-ingest/tools/deploy/instrument-ingest-night.service \
        /opt/cmc-instrument-ingest/tools/deploy/heartbeat-check.service \
        /etc/systemd/system/
sudo systemctl daemon-reload
```

手工跑一次巡检确认 4 台仪器全部绿灯：

```bash
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/tools/heartbeat_check.py \
  --expect C4V61257XH_ViCell \
  --expect T281240040C_Nova \
  --expect CZC1079M4B_Biacore \
  --expect SA18215201_Biacore
echo "退出码: $?"   # 应为 0
```

---

## 6. 观察与老任务收尾

1. 连续观察 1–2 个凌晨 `02:00` 的 `instrument-ingest-night.service` 与 `09:00` 的 `heartbeat-check.service` 日志，确认全部绿灯。
2. 在第二台 `10.0.13.47`（`SA18215201`）的 Task Scheduler 中同样将旧 `Daily_Backup` 点 **Disable**。
3. 确认彻底不再回退后，可在两台 Win7 上对旧 `Daily_Backup` 先点 `Export...` 归档 XML，再视需要删除该旧计划任务（以移除任务中缓存的 `TTLAB\backupuser` 密码），**再次确认绝不修改或停用 `TTLAB\backupuser` 域账号本身**。
4. 后续在 `cmc-platform-monitor` 侧同步收编两台 Biacore 的展示卡片（见该仓库 D14 决策）。
