# SpectraMax 190 Stage 1 部署说明

数据源实测事实见 [`source-survey-spectramax.md`](./source-survey-spectramax.md)（2026-12-21 实测）。

| 项 | 值 |
|---|---|
| 机器名（NAS 目录名） | `WIN-PT98HKGBH9T_SpectraMax190` |
| 工作站 IP / 主机名 | `10.0.13.26` / `WIN-PT98HKGBH9T` |
| 源共享（Win7，**SMB 2.1**） | `//10.0.13.26/TT$`（对应 `E:\TT`） |
| Linux 只读挂载点 | `/mnt/spectramax/tt` |
| 归档目标 | `/mnt/ttlab-backups/Daily/WIN-PT98HKGBH9T_SpectraMax190/TT/` |
| 运行用户 | `flex2ingest`（与 FLEX2 / Vi-CELL / Biacore 一致） |
| 运行班次 | 每日 `02:00` 夜班（`instrument-ingest-night`） |

---

## 1. 凭据文件

该工作站 `instrument_reader` 使用与两台 Biacore 相同的新强密码，可在 Linux 上直接按规范单独复制一份并锁死 600 权限（方便今后独立轮换）：

```bash
sudo cp -p /etc/instrument-ingest/biacore.cred /etc/instrument-ingest/spectramax.cred
sudo chmod 600 /etc/instrument-ingest/spectramax.cred
sudo chown root:root /etc/instrument-ingest/spectramax.cred
```

---

## 2. 挂载

创建挂载点与本地状态目录：

```bash
sudo mkdir -p /mnt/spectramax/tt /var/lib/spectramax-ingest/alerts
sudo chown -R flex2ingest:flex2ingest /var/lib/spectramax-ingest
```

`/etc/fstab` 追加（⚠️ **`ro`、`vers=2.1`、`domain=WIN-PT98HKGBH9T` 均不可省略**）：

```
# SpectraMax 190（WIN-PT98HKGBH9T / 10.0.13.26）—— ro 不可省，vers=2.1，domain 必须为本机名
//10.0.13.26/TT$  /mnt/spectramax/tt  cifs  ro,credentials=/etc/instrument-ingest/spectramax.cred,domain=WIN-PT98HKGBH9T,vers=2.1,uid=flex2ingest,gid=flex2ingest,file_mode=0440,dir_mode=0550,iocharset=utf8,nofail,_netdev,soft,noserverino  0  0
```

挂载并验证只读锁（必须报 `Read-only file system`）：

```bash
sudo mount -a
mountpoint /mnt/spectramax/tt && sudo -u flex2ingest touch /mnt/spectramax/tt/.probe 2>&1
```

---

## 3. 配置 `.env`

```bash
sudo cp /opt/cmc-instrument-ingest/spectramax/spectramax-ingest.env.example \
        /etc/instrument-ingest/spectramax-WIN-PT98HKGBH9T_SpectraMax190.env
sudo chown root:flex2ingest /etc/instrument-ingest/spectramax-WIN-PT98HKGBH9T_SpectraMax190.env
sudo chmod 640 /etc/instrument-ingest/spectramax-WIN-PT98HKGBH9T_SpectraMax190.env
```

样例中的默认值已对齐现网（`WIN-PT98HKGBH9T_SpectraMax190`、`TT=/mnt/spectramax/tt`）。后续如需增加新目录，只需在 Win7 开只读共享、挂入 `/etc/fstab` 并在 `SPECTRAMAX_SOURCES` 末尾追加 `;<子目录名>=<挂载点>`。

---

## 4. 首跑三步（按顺序，别跳步）

```bash
ENVF=/etc/instrument-ingest/spectramax-WIN-PT98HKGBH9T_SpectraMax190.env

# ① 空跑：确认发现 661 个文件、零写入
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/spectramax/spectramax_ingest.py --env-file "$ENVF" --dry-run

# ② 首次全量归档（约 425 MB，数十秒完成）
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/spectramax/spectramax_ingest.py --env-file "$ENVF"
echo "退出码: $?"

# ③ 二次增量：确认幂等（新增 0、跳过 661）
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/spectramax/spectramax_ingest.py --env-file "$ENVF"
```

核验：
- `Checksums/WIN-PT98HKGBH9T_SpectraMax190/*_SHA256_Compare_v1_0_0_*.csv` 共 661 行且全部 `MATCH`；
- `Metadata/WIN-PT98HKGBH9T_SpectraMax190/*_SMB_Metadata.csv` 661 行且含 `xattr:user.cifs.creationtime`；
- 抽查 NAS 文件的 `mtime` 为源端原始修改时间；
- `State/WIN-PT98HKGBH9T_SpectraMax190_heartbeat.json` 为 `SUCCESS`。

---

## 5. 启用统一夜班与心跳巡检

随 Biacore 一起更新两个 systemd 单元即可（`day` 单元不动）：

```bash
sudo cp /opt/cmc-instrument-ingest/tools/deploy/instrument-ingest-night.service \
        /opt/cmc-instrument-ingest/tools/deploy/heartbeat-check.service \
        /etc/systemd/system/
sudo systemctl daemon-reload
```

手工跑一次心跳巡检确认全部 5 台仪器（FLEX2 + Vi-CELL + 2 台 Biacore + SpectraMax 190）均绿灯：

```bash
sudo -u flex2ingest python3 /opt/cmc-instrument-ingest/tools/heartbeat_check.py \
  --expect C4V61257XH_ViCell \
  --expect T281240040C_Nova \
  --expect CZC1079M4B_Biacore \
  --expect SA18215201_Biacore \
  --expect WIN-PT98HKGBH9T_SpectraMax190
```
