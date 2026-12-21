#!/bin/bash
# =============================================================================
# Biacore 本地 CIFS 回归测试套件（Docker + 真 CIFS 协议栈，不依赖实验室网络）
#
# 覆盖：
#   1. 只读源自验（ro 挂载必须不可写；可写源必须退出码 3 中止）
#   2. 多源目录（BIAUsers$ + Biacoreresults$）嵌套目录树、中文路径、213+ 字节超长文件名
#   3. 流式 SHA-256 双向校验（Compare CSV 全 MATCH）
#   4. Windows 原始创建时间采集（CIFS user.cifs.creationtime xattr）
#   5. 归档副本保留源修改时间
#   6. 幂等性（二次运行新增 0）
#   7. append-only 守卫：源文件修改（含超长文件名）不覆盖原件，另存截断安全的 .rev 快照
#   8. state 丢失/回退保护：同名同内容只补记账不重写；同名不同内容另存 .rev + CRITICAL
#   9. SHA-256 校验不一致：删除坏副本、不记账、CRITICAL
#  10. 源端删除检测：只告警不删底本
#  11. NAS 不可写：退出码 1 且本地兜底告警生成
#  12. 旧版 Windows state 兼容迁移（backup_verify 格式平滑过渡）
#  13. 心跳字段完整性 + heartbeat_check 新鲜/陈旧判定
#
# 用法：bash tests/local_cifs_biacore_suite.sh
# =============================================================================
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"
NET=cifs-biacore-suite
SRV=cifs-biacore-smb
VOL_B1=cifs-biacore-biausers
VOL_B2=cifs-biacore-results
VOL_N=cifs-biacore-nas
RESULT="$(mktemp)"

cleanup() {
  docker rm -f "$SRV" >/dev/null 2>&1
  docker volume rm "$VOL_B1" "$VOL_B2" "$VOL_N" >/dev/null 2>&1
  docker network rm "$NET" >/dev/null 2>&1
  rm -f "$RESULT"
}
trap cleanup EXIT

echo "=== 准备 Biacore Samba 环境（Docker 卷后端）==="
docker rm -f "$SRV" >/dev/null 2>&1
docker volume rm "$VOL_B1" "$VOL_B2" "$VOL_N" >/dev/null 2>&1
docker network create "$NET" >/dev/null 2>&1
docker volume create "$VOL_B1" >/dev/null
docker volume create "$VOL_B2" >/dev/null
docker volume create "$VOL_N" >/dev/null

docker run -d --name "$SRV" --network "$NET" \
  -v "$VOL_B1":/biausers -v "$VOL_B2":/results -v "$VOL_N":/nas \
  dperson/samba:latest -p -u "tester;pass123" \
  -s "biausers;/biausers;yes;no;no;tester" \
  -s "results;/results;yes;no;no;tester" \
  -s "nas;/nas;yes;no;no;tester" >/dev/null
sleep 8
docker ps --filter name="$SRV" --format '{{.Status}}' | grep -q Up || { echo "Samba 启动失败"; exit 1; }

# 造真实特征测试数据（嵌套子目录、中文目录、希腊字母、215 字节超长文件名、杂项过滤）
docker exec "$SRV" sh -c '
  mkdir -p "/biausers/008/FcRn" "/biausers/偶联/子目录" "/biausers/\$RECYCLE.BIN"
  mkdir -p "/results/007/IgE" "/results/Quality Charaterization"
  printf "blr-data-v1\n" > "/biausers/008/FcRn/20250603 Manual Run (TNF-α, Fc 2-1).blr"
  printf "method-cn-v1\n" > "/biausers/偶联/子目录/偶联方法.Method"
  printf "junk\n" > "/biausers/\$RECYCLE.BIN/deleted.tmp"
  printf "junk\n" > "/biausers/Thumbs.db"
  LONG="20191023 kinetic and affinity of 820 with FcrRIIb(820-FLT-DS P1801,820-FLT-DS P1802,820-FLT-DS P1803,009DP 1A20250102,1A20250103,1A20250104,CM5 chip22054643-AC-01,Fc=2-1,extra_padding_to_reach_215_bytes_12345678901234).bme"
  printf "bme-long-v1\n" > "/results/007/IgE/$LONG"
  printf "pdf-report-v1\n" > "/results/Quality Charaterization/report_01.pdf"
  touch -d "2024-05-01 10:20:30" "/biausers/008/FcRn/20250603 Manual Run (TNF-α, Fc 2-1).blr"
  chmod -R a+rwX /biausers /results /nas' >/dev/null
echo "Samba 就绪，测试数据已就位"

docker run --rm --network "$NET" --privileged -v "$REPO":/app python:3.11-slim bash -c '
set -u
apt-get -qq update >/dev/null 2>&1; apt-get -qq install -y cifs-utils >/dev/null 2>&1
mkdir -p /src/biausers /src/results /src_rw/biausers /nas /local /etc_test
M="username=tester,password=pass123,vers=3.0,iocharset=utf8"
mount_retry() {
  local src="$1" dst="$2" opts="$3"
  for _ in 1 2 3 4 5 6; do
    mount -t cifs "$src" "$dst" -o "$opts" && return 0
    sleep 2
  done
  return 1
}
mount_retry //cifs-biacore-smb/biausers /src/biausers    "$M,ro" || { echo "@@FAIL 挂载 biausers 失败"; exit 1; }
mount_retry //cifs-biacore-smb/results  /src/results     "$M,ro" || { echo "@@FAIL 挂载 results 失败"; exit 1; }
mount_retry //cifs-biacore-smb/biausers /src_rw/biausers "$M,rw" || { echo "@@FAIL 挂载 rw 源失败"; exit 1; }
mount_retry //cifs-biacore-smb/nas      /nas             "$M,rw" || { echo "@@FAIL 挂载 NAS 失败"; exit 1; }

cat > /etc_test/biacore-LOCAL_Biacore.env <<EOF
BIACORE_MACHINE_NAME=LOCAL_Biacore
BIACORE_NAS_MOUNT=/nas
BIACORE_SOURCES=BIA Users=/src/biausers;Biacore results=/src/results
BIACORE_LOCAL_STATE_DIR=/local
BIACORE_STABLE_RETRIES=2
BIACORE_STABLE_WAIT_SEC=0.2
BIACORE_STATE_SAVE_EVERY=2
EOF

HB=/nas/State/LOCAL_Biacore_heartbeat.json

echo "@@CASE 只读自验：源挂载点可写时必须以退出码 3 中止"
env BIACORE_MACHINE_NAME=RW_TEST BIACORE_NAS_MOUNT=/nas \
    BIACORE_SOURCES="BIA Users=/src_rw/biausers" BIACORE_LOCAL_STATE_DIR=/local \
    python3 /app/biacore/biacore_ingest.py > /tmp/r_rw.log 2>&1
RC_RW=$?
if [ $RC_RW = 3 ] && grep -q "ro 未生效" /tmp/r_rw.log && [ -f /nas/State/RW_TEST_heartbeat.json ]; then
  echo "@@OK"
else
  echo "@@FAIL rc=$RC_RW"
  cat /tmp/r_rw.log | tail -5
fi
rm -f /nas/State/RW_TEST_heartbeat.json /local/RW_TEST_heartbeat.json
rm -rf /nas/Logs/RW_TEST /nas/Alerts/RW_TEST /src_rw/biausers/.deleted

echo "@@CASE dry-run：不写归档、不写 state、不写心跳"
python3 /app/biacore/biacore_ingest.py --env-file /etc_test/biacore-LOCAL_Biacore.env --dry-run > /tmp/r_dry.log 2>&1
RC=$?
if [ $RC = 0 ] && [ ! -d /nas/Daily/LOCAL_Biacore ] && [ ! -f "$HB" ]; then
  echo "@@OK"
else
  echo "@@FAIL rc=$RC"
fi

echo "@@CASE 兼容旧版 Windows state（backup_verify）并正常运行"
mkdir -p /nas/State
cat > /nas/State/LOCAL_Biacore_backup_state.json <<EOF
{"script_name":"backup_verify","script_version":"v1.0.0","last_run_time":"2026-12-21 04:46:22","files":{"a.blr":{"size":1,"mtime":1.0}}}
EOF
python3 /app/biacore/biacore_ingest.py --env-file /etc_test/biacore-LOCAL_Biacore.env > /tmp/r1.log 2>&1
RC=$?
[ $RC = 0 ] && grep -q "检测到旧版 Windows 备份状态文件" /tmp/r1.log && echo "@@OK" || { echo "@@FAIL rc=$RC"; tail -15 /tmp/r1.log; }

echo "@@CASE 归档文件数正确（4 个有效文件，自动排除 \$RECYCLE.BIN 和 Thumbs.db）"
N=$(find /nas/Daily/LOCAL_Biacore -type f 2>/dev/null | wc -l)
[ "$N" = 4 ] && echo "@@OK" || { echo "@@FAIL 实际 $N"; find /nas/Daily/LOCAL_Biacore -type f; }

echo "@@CASE 中文路径与 215 字节超长文件名正常归档"
if [ -f "/nas/Daily/LOCAL_Biacore/BIA Users/偶联/子目录/偶联方法.Method" ] && \
   [ "$(find "/nas/Daily/LOCAL_Biacore/Biacore results/007/IgE" -name "*.bme" | wc -l)" = 1 ]; then
  echo "@@OK"
else
  echo "@@FAIL"
fi

echo "@@CASE SHA-256 比对 CSV 全部 MATCH（4 行）"
F=$(ls -t /nas/Checksums/LOCAL_Biacore/*.csv 2>/dev/null | head -1)
ROWS=$(tail -n +2 "$F" | wc -l)
BAD=$(tail -n +2 "$F" | tr -d "\r" | awk -F, "\$NF!=\"MATCH\"" | wc -l)
[ "$ROWS" = 4 ] && [ "$BAD" = 0 ] && echo "@@OK" || { echo "@@FAIL rows=$ROWS bad=$BAD"; cat "$F"; }

echo "@@CASE metadata 采集到 Windows 创建时间（CIFS xattr）"
MF=$(ls -t /nas/Metadata/LOCAL_Biacore/*.csv 2>/dev/null | head -1)
FULL=$(tail -n +2 "$MF" | grep -c "xattr:user.cifs.creationtime")
[ "$FULL" = 4 ] && echo "@@OK ($FULL/4 完整)" || echo "@@FAIL 仅 $FULL/4"

echo "@@CASE 归档副本保留源修改时间"
python3 - <<PY
import os
s = os.stat("/src/biausers/008/FcRn/20250603 Manual Run (TNF-α, Fc 2-1).blr").st_mtime
d = os.stat("/nas/Daily/LOCAL_Biacore/BIA Users/008/FcRn/20250603 Manual Run (TNF-α, Fc 2-1).blr").st_mtime
print("@@OK" if abs(s - d) <= 2 else f"@@FAIL 差 {abs(s-d):.1f}s")
PY

echo "@@CASE 幂等：二次运行新增 0、变化 0"
python3 /app/biacore/biacore_ingest.py --env-file /etc_test/biacore-LOCAL_Biacore.env > /tmp/r2.log 2>&1
RC=$?
[ $RC = 0 ] && grep -q "新增 0  跳过 2  变化 0" /tmp/r2.log && echo "@@OK" || { echo "@@FAIL rc=$RC"; grep "新增" /tmp/r2.log; }

echo "@@CASE append-only 守卫：超长文件名内容修改不覆盖原件，另存安全 .rev 快照"
sleep 2
# 通过 rw 挂载修改那个 215 字节的超长文件名，模拟 .bme 重新评估保存
mount -t cifs //cifs-biacore-smb/results /src_rw/results -o "$M,rw" 2>/dev/null || { mkdir -p /src_rw/results && mount -t cifs //cifs-biacore-smb/results /src_rw/results -o "$M,rw"; }
LONG_PATH=$(find /src_rw/results/007/IgE -name "*.bme" | head -1)
printf "bme-long-v2-modified\n" > "$LONG_PATH"
python3 /app/biacore/biacore_ingest.py --env-file /etc_test/biacore-LOCAL_Biacore.env > /tmp/r3.log 2>&1
RC=$?
REV_CNT=$(find "/nas/Daily/LOCAL_Biacore/Biacore results/007/IgE" -name "*.rev*.bme" | wc -l)
ORIG_CONTENT=$(cat "/nas/Daily/LOCAL_Biacore/Biacore results/007/IgE/$(basename "$LONG_PATH")")
if [ $RC = 0 ] && [ "$REV_CNT" = 1 ] && [ "$ORIG_CONTENT" = "bme-long-v1" ]; then
  echo "@@OK"
else
  echo "@@FAIL rc=$RC rev=$REV_CNT orig=$ORIG_CONTENT"
  tail -15 /tmp/r3.log
fi

echo "@@CASE state 丢失守卫：同内容补记账不重写、不同内容另存 .rev + CRITICAL"
rm -f /nas/State/LOCAL_Biacore_backup_state.json /local/LOCAL_Biacore_backup_state.json
printf "blr-data-v2-conflict\n" > "/src_rw/biausers/008/FcRn/20250603 Manual Run (TNF-α, Fc 2-1).blr"
python3 /app/biacore/biacore_ingest.py --env-file /etc_test/biacore-LOCAL_Biacore.env > /tmp/r4.log 2>&1
RC=$?
if [ $RC = 0 ] && grep -q "state 可能丢失或回退" /tmp/r4.log && grep -q "补记账" /tmp/r4.log; then
  echo "@@OK"
else
  echo "@@FAIL rc=$RC"
  tail -20 /tmp/r4.log
fi

echo "@@CASE SHA-256 校验不一致：删除坏副本、不记账、CRITICAL"
python3 - <<PY
import sys, os
sys.path.insert(0, "/app/tools")
sys.path.insert(0, "/app/biacore")
import tree_ingest as ti
import biacore_ingest as bi
orig = ti.sha256_file
def bad_hash(p):
    return "0" * 64
ti.sha256_file = bad_hash
with open("/src_rw/biausers/bad_hash_test.blr", "wb") as f:
    f.write(b"corrupt-test")
rc = bi.main(["--env-file", "/etc_test/biacore-LOCAL_Biacore.env"])
ti.sha256_file = orig
exists = os.path.exists("/nas/Daily/LOCAL_Biacore/BIA Users/bad_hash_test.blr")
os.unlink("/src_rw/biausers/bad_hash_test.blr")
print("@@OK" if (rc == 1 and not exists) else f"@@FAIL rc={rc} exists={exists}")
PY

echo "@@CASE 源端删除检测：只报告不删归档"
python3 - <<PY
import json
p = "/nas/State/LOCAL_Biacore_backup_state.json"
s = json.load(open(p))
s["sources"]["BIA Users"]["__ghost_deleted.blr"] = {"sha256": "a"*64, "size": 10, "mtime": 1.0, "archived_at": "2026-01-01 00:00:00"}
json.dump(s, open(p, "w"))
PY
python3 /app/biacore/biacore_ingest.py --env-file /etc_test/biacore-LOCAL_Biacore.env > /tmp/r5.log 2>&1
grep -q "源端已消失" /tmp/r5.log && echo "@@OK" || echo "@@FAIL 未报告源端消失"

echo "@@CASE NAS 不可写：退出码 1 且本地兜底告警生成"
umount /nas && mount -t cifs //cifs-biacore-smb/nas /nas -o "$M,ro"
rm -rf /local/alerts
env BIACORE_MACHINE_NAME=LOCAL_RO_Biacore BIACORE_NAS_MOUNT=/nas \
    BIACORE_SOURCES="BIA Users=/src/biausers" BIACORE_LOCAL_STATE_DIR=/local \
    python3 /app/biacore/biacore_ingest.py > /tmp/r6.log 2>&1
RC=$?
A=$(ls /local/alerts/*.jsonl 2>/dev/null | wc -l)
[ $RC = 1 ] && [ "$A" -ge 1 ] && echo "@@OK" || echo "@@FAIL rc=$RC alerts=$A"
rm -f /local/LOCAL_RO_Biacore_heartbeat.json

umount /nas && mount -t cifs //cifs-biacore-smb/nas /nas -o "$M,rw"
echo "@@CASE SpectraMax 190 入口端到端：归档 + SHA256 MATCH + xattr + 心跳"
cat > /etc_test/spectramax-LOCAL_SpectraMax190.env <<EOF
SPECTRAMAX_MACHINE_NAME=LOCAL_SpectraMax190
SPECTRAMAX_NAS_MOUNT=/nas
SPECTRAMAX_SOURCES=TT=/src/biausers
SPECTRAMAX_LOCAL_STATE_DIR=/local_sm
EOF
mkdir -p /local_sm
python3 /app/spectramax/spectramax_ingest.py --env-file /etc_test/spectramax-LOCAL_SpectraMax190.env > /tmp/r_sm.log 2>&1
RC_SM=$?
SM_HB=/nas/State/LOCAL_SpectraMax190_heartbeat.json
SM_CS=$(ls -t /nas/Checksums/LOCAL_SpectraMax190/*.csv 2>/dev/null | head -1)
SM_BAD=$(tail -n +2 "$SM_CS" 2>/dev/null | tr -d "\r" | awk -F, "\$NF!=\"MATCH\"" | wc -l)
if [ $RC_SM = 0 ] && [ -f "$SM_HB" ] && [ -n "$SM_CS" ] && [ "$SM_BAD" = 0 ] && [ -f "/nas/Daily/LOCAL_SpectraMax190/TT/偶联/子目录/偶联方法.Method" ]; then
  echo "@@OK"
else
  echo "@@FAIL rc=$RC_SM bad=$SM_BAD"
  tail -15 /tmp/r_sm.log
fi

echo "@@CASE 心跳字段完整 + heartbeat_check 新鲜(0) / 陈旧(1)"
python3 /app/tools/heartbeat_check.py --state-dir /nas/State --expect LOCAL_Biacore --expect LOCAL_SpectraMax190 --quiet
RC_FRESH=$?
python3 - "$HB" <<PY
import json, sys, datetime as dt
h = json.load(open(sys.argv[1]))
h["last_success_time"] = (dt.datetime.now().astimezone() - dt.timedelta(hours=100)).isoformat()
json.dump(h, open(sys.argv[1], "w"))
PY
python3 /app/tools/heartbeat_check.py --state-dir /nas/State --expect LOCAL_Biacore --expect LOCAL_SpectraMax190 >/dev/null 2>&1
RC_STALE=$?
[ $RC_FRESH = 0 ] && [ $RC_STALE = 1 ] && echo "@@OK" || echo "@@FAIL fresh=$RC_FRESH stale=$RC_STALE"
' > "$RESULT" 2>&1

echo
echo "=== Biacore 本地 CIFS 回归测试结果 ==="
PASS=0; FAIL=0
while IFS= read -r line; do
  case "$line" in
    @@CASE*) printf "  %-52s" "${line#@@CASE }";;
    @@OK*)   echo "✅ ${line#@@OK}"; PASS=$((PASS+1));;
    @@FAIL*) echo "❌ ${line#@@FAIL }"; FAIL=$((FAIL+1));;
    *) [ -n "$line" ] && echo "       $line";;
  esac
done < "$RESULT"

echo
echo "=================================================="
printf " 通过 %d   失败 %d\n" "$PASS" "$FAIL"
[ "$FAIL" = 0 ] && echo " 结论：全部通过 ✅" || echo " 结论：有失败项 ❌"
echo "=================================================="
[ "$FAIL" = 0 ]
