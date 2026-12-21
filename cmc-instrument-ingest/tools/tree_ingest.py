#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tree_ingest.py — Stage 1 通用目录树型仪器采集引擎（Biacore / SpectraMax 等共用）

职责（只做这三件事，不做 ETL）：
  1. 从仪器工作站的只读挂载点（支持多个配置化共享目录）递归发现新增/变化的文件
  2. 流式复制到 NAS 原始归档区（按源目录名分入 Daily/<机器名>/<源目录名>/）
  3. SHA-256 双向校验（读取边算 h1，回读 NAS 归档重算 h2，比对一致才记账）

设计原则（对齐 docs/INGEST-STANDARD.md）：
  - 只读源：启动预检对每个源挂载点执行可写探测，可写即中止（铁律 1）
  - 幂等：按 相对路径 + size + mtime(1s 容差) 跳过未变文件，重跑无副作用
  - append-only：归档区绝不覆盖底本；内容变化或 state 丢失冲突，
    原件保留并另存 .rev<RUN_TAG> 版本快照 + 告警
  - 超长文件名安全：固定短临时名（.__<tag>.<pid>.<seq>.tmp），
    .rev 快照名超 250 字节自动安全截断并附 8 位短哈希
  - 流式分块读写：仅 ~1 MB 内存峰值，适配大体积仪器原始文件
  - 时间戳：rename 之后再设 os.utime 并回读确认（避开生产 NAS rename 重置 mtime 的坑）
  - 元数据：复用 smb_metadata.py 采集 Windows 原始创建时间（user.cifs.creationtime）
  - 容错与监控：逐条 stat 容错、分段存盘、坏文件连续阈值跳过、SIGTERM 心跳、结构化告警

依赖：Python 3.8+，仅标准库
"""

import os
import re
import sys
import csv
import json
import time
import signal
import hashlib
import logging
import argparse
import subprocess
import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Set

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "vicell"))
sys.path.insert(0, str(_REPO_ROOT / "tools"))
from smb_metadata import MetadataCollector  # noqa: E402
from alerting import AlertSink  # noqa: E402
from heartbeat import write_heartbeat  # noqa: E402

ENGINE_VERSION = "tree_ingest v1.0.0"

CHUNK = 1024 * 1024
MTIME_TOLERANCE_SEC = 1.0
MAX_FILENAME_BYTES = 250

COMPARE_HEADER = [
    "Relative_Path", "Local_Path", "NAS_Path", "Change_Type",
    "Local_Size", "Local_MTime", "Local_SHA256", "NAS_SHA256", "match_status",
]


@dataclass(frozen=True)
class InstrumentSpec:
    script_name: str
    script_version: str
    script_release_date: str
    script_owner: str
    env_prefix: str
    default_local_state_dir: str
    tmp_tag: str
    description: str


@dataclass
class Config:
    spec: InstrumentSpec
    machine_name: str
    nas_mount: Path
    sources: List[Tuple[str, Path]]
    exclude_dirs: Set[str]
    exclude_files: Set[str]
    local_state_dir: Path
    stable_retries: int
    stable_wait_sec: float
    state_save_every: int
    bad_file_threshold: int
    collect_metadata: bool
    alert_cmd: str
    alerts_enabled: bool
    heartbeat_enabled: bool
    expected_interval_hours: float
    max_silence_hours: float
    alert_max_external: int

    @property
    def archive_root(self) -> Path:
        return self.nas_mount / "Daily" / self.machine_name

    @property
    def state_dir(self) -> Path:
        return self.nas_mount / "State"

    @property
    def checksum_dir(self) -> Path:
        return self.nas_mount / "Checksums" / self.machine_name

    @property
    def log_dir(self) -> Path:
        return self.nas_mount / "Logs" / self.machine_name

    @property
    def metadata_dir(self) -> Path:
        return self.nas_mount / "Metadata" / self.machine_name

    @property
    def alerts_dir(self) -> Path:
        return self.nas_mount / "Alerts" / self.machine_name

    @property
    def state_file(self) -> Path:
        return self.state_dir / f"{self.machine_name}_backup_state.json"

    @property
    def local_state_file(self) -> Path:
        return self.local_state_dir / f"{self.machine_name}_backup_state.json"


# 运行时上下文（单进程串行执行，每次 run() 重新初始化）
_LOGGER: logging.Logger = logging.getLogger("tree_ingest")
_SINK: Optional[AlertSink] = None
_DRY_RUN = False
_ALERT_CMD = ""
_MACHINE_NAME = ""
_TMP_TAG = "ingest"
_TMP_SEQ = 0


# =========================================================
# 配置加载
# =========================================================
def _env_bool(key: str, default: str = "1") -> bool:
    return os.environ.get(key, default).strip() not in ("0", "false", "False", "")


def load_env_file(path: Path) -> None:
    """
    读取简单的 KEY=VALUE 配置文件。
    用 setdefault 写入 os.environ：命令行显式传入的环境变量优先于文件，便于排障覆盖。
    """
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if k:
                os.environ.setdefault(k, v)


def parse_sources(spec_text: str, env_key: str) -> List[Tuple[str, Path]]:
    """
    解析 <PREFIX>_SOURCES：分号分隔的 "<NAS子目录名>=<Linux挂载点>"。
    例：BIA Users=/mnt/biacore-czc/biausers;Biacore results=/mnt/biacore-czc/results
    """
    out: List[Tuple[str, Path]] = []
    seen: Set[str] = set()
    for part in (spec_text or "").split(";"):
        item = part.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"{env_key} 项格式错误（应为 子目录名=挂载路径）: {item!r}")
        label, mnt = item.split("=", 1)
        label = label.strip()
        mnt = mnt.strip()
        if not label or not mnt:
            raise ValueError(f"{env_key} 项存在空值: {item!r}")
        if "/" in label or "\\" in label or label in (".", ".."):
            raise ValueError(f"{env_key} 目标子目录名不合法（禁止路径分隔符或 ..）: {label!r}")
        if label in seen:
            raise ValueError(f"{env_key} 目标子目录名重复: {label!r}")
        seen.add(label)
        out.append((label, Path(mnt)))
    return out


def build_config(spec: InstrumentSpec) -> Config:
    p = spec.env_prefix
    machine_name = os.environ.get(f"{p}_MACHINE_NAME", "").strip()
    if not machine_name:
        raise ValueError(f"缺少 {p}_MACHINE_NAME（请通过环境变量或 --env-file 指定机器名）")

    sources_key = f"{p}_SOURCES"
    sources = parse_sources(os.environ.get(sources_key, "").strip(), sources_key)

    ex_dirs = {
        x.strip().lower()
        for x in os.environ.get(f"{p}_EXCLUDE_DIRS", "$RECYCLE.BIN,System Volume Information").split(",")
        if x.strip()
    }
    ex_files = {
        x.strip().lower()
        for x in os.environ.get(f"{p}_EXCLUDE_FILES", "Thumbs.db,desktop.ini,.DS_Store").split(",")
        if x.strip()
    }

    expected_h = float(os.environ.get(f"{p}_EXPECTED_INTERVAL_HOURS", "24"))
    max_silence_h = float(os.environ.get(f"{p}_MAX_SILENCE_HOURS", str(expected_h * 3)))

    return Config(
        spec=spec,
        machine_name=machine_name,
        nas_mount=Path(os.environ.get(f"{p}_NAS_MOUNT", "/mnt/ttlab-backups")),
        sources=sources,
        exclude_dirs=ex_dirs,
        exclude_files=ex_files,
        local_state_dir=Path(os.environ.get(f"{p}_LOCAL_STATE_DIR", spec.default_local_state_dir)),
        stable_retries=max(1, int(os.environ.get(f"{p}_STABLE_RETRIES", "4"))),
        stable_wait_sec=float(os.environ.get(f"{p}_STABLE_WAIT_SEC", "3")),
        state_save_every=max(0, int(os.environ.get(f"{p}_STATE_SAVE_EVERY", "100"))),
        bad_file_threshold=max(1, int(os.environ.get(f"{p}_BAD_FILE_THRESHOLD", "3"))),
        collect_metadata=_env_bool(f"{p}_COLLECT_METADATA", "1"),
        alert_cmd=os.environ.get(f"{p}_ALERT_CMD", "").strip(),
        alerts_enabled=_env_bool(f"{p}_ALERTS_ENABLED", "1"),
        heartbeat_enabled=_env_bool(f"{p}_HEARTBEAT_ENABLED", "1"),
        expected_interval_hours=expected_h,
        max_silence_hours=max_silence_h,
        alert_max_external=int(os.environ.get(f"{p}_ALERT_MAX_EXTERNAL", "20")),
    )


# =========================================================
# 日志与告警
# =========================================================
def setup_logger(name: str, log_file: Optional[Path]) -> logging.Logger:
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    lg.propagate = False
    for h in lg.handlers[:]:
        lg.removeHandler(h)
        h.close()

    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S")

    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    lg.addHandler(ch)

    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            lg.addHandler(fh)
        except Exception as e:
            lg.warning(f"日志文件不可写（继续，仅控制台输出）: {e}")
    return lg


def alert(level: str, message: str) -> None:
    """统一告警入口。任何情况下绝不抛异常影响备份流程。"""
    _LOGGER.error(f"ALERT[{level}] {message}")
    if _SINK is not None and _SINK.enabled:
        _SINK.emit(level, message)
        return
    if _DRY_RUN or not _ALERT_CMD:
        return
    try:
        subprocess.run([_ALERT_CMD, level, f"[{_MACHINE_NAME}] {message}"], timeout=10, check=False)
    except Exception as e:
        _LOGGER.warning(f"告警命令执行失败: {e}")


# =========================================================
# 基础文件与校验工具
# =========================================================
def is_mounted(path: Path) -> bool:
    try:
        return os.path.ismount(str(path))
    except Exception:
        return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def fmt_mtime_ts(ts: float) -> str:
    try:
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def next_tmp_path(parent: Path) -> Path:
    """生成固定短临时名，防止超长文件名（如 Biacore 213+ 字节）触发 ENAMETOOLONG。"""
    global _TMP_SEQ
    _TMP_SEQ += 1
    return parent / f".__{_TMP_TAG}.{os.getpid()}.{_TMP_SEQ}.tmp"


def make_rev_path(dest: Path, run_tag: str, unique_key: str) -> Path:
    """
    构造 append-only 版本快照路径：<stem>.rev<run_tag><suffix>。
    若 UTF-8 字节长度超过 MAX_FILENAME_BYTES（250），自动截断主名并附加 8 位短哈希，
    保证在 Linux/CIFS 255 字节上限内唯一且不触发 ENAMETOOLONG；
    若同秒内已存在同名快照，追加序号后缀确保永不覆盖。
    """
    suffix = dest.suffix
    stem = dest.stem
    short_hash = hashlib.sha256(unique_key.encode("utf-8")).hexdigest()[:8]

    for seq in range(0, 100):
        seq_part = f"_{seq}" if seq > 0 else ""
        tag = f".rev{run_tag}{seq_part}"
        candidate_name = f"{stem}{tag}{suffix}"
        if len(candidate_name.encode("utf-8")) > MAX_FILENAME_BYTES:
            tail = f"__{short_hash}{tag}{suffix}"
            budget = MAX_FILENAME_BYTES - len(tail.encode("utf-8"))
            if budget < 8:
                candidate_name = f"rev_{short_hash}{tag}{suffix}"
            else:
                raw = stem.encode("utf-8")[:budget]
                trimmed = raw.decode("utf-8", errors="ignore").rstrip(" .")
                candidate_name = f"{trimmed}{tail}"
        candidate = dest.with_name(candidate_name)
        if not candidate.exists():
            return candidate
    return dest.with_name(f"rev_{short_hash}.rev{run_tag}_{os.getpid()}{suffix}")


def write_bytes_atomic(dest: Path, data: bytes) -> None:
    """原子写入小文件（state JSON 等）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = next_tmp_path(dest.parent)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(dest))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def hash_source_stable(src: Path, retries: int, wait_sec: float) -> Tuple[str, os.stat_result]:
    """流式稳定读取源文件并计算 SHA-256（不写 NAS；用于 NAS 已有同名文件时的先比对再决策）。"""
    last_err: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            st1 = src.stat()
            h = hashlib.sha256()
            total = 0
            with open(src, "rb") as f:
                for chunk in iter(lambda: f.read(CHUNK), b""):
                    h.update(chunk)
                    total += len(chunk)
            st2 = src.stat()
            if (st1.st_size, st1.st_mtime_ns) == (st2.st_size, st2.st_mtime_ns) and total == st2.st_size:
                return h.hexdigest(), st2
            _LOGGER.info(f"读取期间文件发生变化，重试 {attempt}/{retries}: {src.name}")
        except Exception as e:
            last_err = e
            _LOGGER.info(f"读取失败，重试 {attempt}/{retries}: {src.name} ({e})")
        if attempt < retries:
            time.sleep(wait_sec)
    raise IOError(f"源文件读取不稳定，放弃: {src} ({last_err})")


def copy_stream_atomic(
    src: Path,
    dest: Path,
    retries: int,
    wait_sec: float,
) -> Tuple[str, os.stat_result]:
    """
    流式稳定读取源文件并原子写入 dest，同时返回源侧 (h1, stat)。
    - 读源与写 NAS 临时文件单遍流式完成（仅 ~1 MB 内存峰值）
    - 读取前后双 stat 确保未读到仪器正在写的半截文件
    - flush + fsync + os.replace 保证原子性
    - ⚠️ os.utime 必须在 rename 之后执行（生产 NAS CIFS 的 rename 会重置 mtime）并回读确认
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None

    for attempt in range(1, retries + 1):
        tmp = next_tmp_path(dest.parent)
        try:
            st1 = src.stat()
            h = hashlib.sha256()
            total = 0
            with open(src, "rb") as fin, open(tmp, "wb") as fout:
                for chunk in iter(lambda: fin.read(CHUNK), b""):
                    h.update(chunk)
                    fout.write(chunk)
                    total += len(chunk)
                fout.flush()
                os.fsync(fout.fileno())

            st2 = src.stat()
            if (st1.st_size, st1.st_mtime_ns) != (st2.st_size, st2.st_mtime_ns) or total != st2.st_size:
                _LOGGER.info(f"复制期间源文件发生变化，重试 {attempt}/{retries}: {src.name}")
                try:
                    tmp.unlink()
                except Exception:
                    pass
                if attempt < retries:
                    time.sleep(wait_sec)
                continue

            os.replace(str(tmp), str(dest))

            # rename 之后再还原修改时间并回读确认（INGEST-STANDARD §7）
            try:
                os.utime(dest, (st2.st_mtime, st2.st_mtime))
                if abs(os.stat(dest).st_mtime - st2.st_mtime) > 2:
                    _LOGGER.warning(f"修改时间未生效（继续归档，需事后复核）: {dest.name}")
            except Exception as e:
                _LOGGER.warning(f"设置修改时间失败（继续归档）: {dest.name} ({e})")

            return h.hexdigest(), st2

        except OSError as e:
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
            if e.filename and str(e.filename).startswith(str(dest.parent)):
                raise
            last_err = e
            _LOGGER.info(f"复制读取失败，重试 {attempt}/{retries}: {src.name} ({e})")
            if attempt < retries:
                time.sleep(wait_sec)
        except Exception as e:
            if tmp.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass
            last_err = e
            _LOGGER.info(f"复制失败，重试 {attempt}/{retries}: {src.name} ({e})")
            if attempt < retries:
                time.sleep(wait_sec)

    raise IOError(f"源文件读取不稳定，放弃: {src} ({last_err})")


def sweep_stale_tmp(root: Path, tmp_tag: str, max_age_sec: float = 86400.0) -> int:
    """清扫归档树内上次被 SIGKILL 残留超过 1 天的本脚本临时文件。"""
    pat = re.compile(rf"^\.__{re.escape(tmp_tag)}\.\d+\.\d+\.tmp$")
    n = 0
    try:
        if not root.is_dir():
            return 0
        now = time.time()
        for dirpath, _dirnames, filenames in os.walk(root):
            for fname in filenames:
                if not pat.match(fname):
                    continue
                p = Path(dirpath) / fname
                try:
                    if now - p.stat().st_mtime < max_age_sec:
                        continue
                    p.unlink()
                    n += 1
                    _LOGGER.info(f"已清理残留临时文件（上次强杀遗留）: {p}")
                except Exception as e:
                    _LOGGER.warning(f"残留临时文件清理失败（跳过）: {p} ({e})")
    except Exception as e:
        _LOGGER.warning(f"临时文件清扫异常（已忽略，不影响备份）: {e}")
    return n


# =========================================================
# 预检（挂载检查 + 铁律 1 只读自验）
# =========================================================
def preflight(cfg: Config) -> None:
    problems: List[str] = []

    if not cfg.sources:
        problems.append(f"未配置任何源目录（{cfg.spec.env_prefix}_SOURCES 为空）")

    if not is_mounted(cfg.nas_mount):
        problems.append(f"NAS 未挂载: {cfg.nas_mount}")

    for label, src_root in cfg.sources:
        if not is_mounted(src_root):
            problems.append(f"源未挂载 [{label}]: {src_root}")
        elif not src_root.is_dir():
            problems.append(f"源挂载但结构异常，找不到 [{label}]: {src_root}")

    if problems:
        alert("CRITICAL", "预检失败 -> " + "; ".join(problems))
        raise SystemExit(2)

    # 铁律 1：每个源挂载点都必须只读，能写即中止（保护仪器数据的第一道锁）
    checked_roots: Set[Path] = set()
    for label, src_root in cfg.sources:
        if src_root in checked_roots:
            continue
        checked_roots.add(src_root)
        probe = src_root / f".__ro_probe_{os.getpid()}"
        try:
            probe.touch()
        except OSError:
            _LOGGER.info(f"只读校验通过 [{label}]: {src_root} 不可写")
        except Exception as e:
            _LOGGER.warning(f"只读校验异常 [{label}]（继续）: {e}")
        else:
            try:
                probe.unlink()
            except Exception:
                pass
            alert("CRITICAL", f"源挂载点 {src_root} 可写！ro 未生效，已中止以保护仪器数据")
            raise SystemExit(3)


# =========================================================
# 状态文件 + SIGTERM 收尾 + 坏文件记账
# =========================================================
class Terminated(Exception):
    """收到 SIGTERM，交由顶层写 FAILED 心跳后以 143 退出。"""


def default_state(cfg: Config) -> Dict[str, Any]:
    return {
        "machine_name": cfg.machine_name,
        "script_name": cfg.spec.script_name,
        "script_version": cfg.spec.script_version,
        "last_run": "",
        "sources": {},
        "unreadable_files": {},
    }


def load_state(cfg: Config) -> Dict[str, Any]:
    for f in (cfg.state_file, cfg.local_state_file):
        try:
            if f.is_file():
                with open(f, "r", encoding="utf-8") as fh:
                    st = json.load(fh)
                if not isinstance(st, dict):
                    _LOGGER.warning(f"状态文件格式异常（非对象），按首次运行处理: {f}")
                    continue
                _LOGGER.info(f"读取状态文件: {f}")
                # 兼容老 Windows 脚本（Check_Today_Backup_SHA256.py）的状态文件
                if "sources" not in st and st.get("script_name") == "backup_verify":
                    _LOGGER.info("检测到旧版 Windows 备份状态文件，将初始化新版 sources 结构（不修改历史目录）")
                    fresh = default_state(cfg)
                    fresh["legacy_migrated_from"] = {
                        "script_name": st.get("script_name"),
                        "script_version": st.get("script_version"),
                        "last_run_time": st.get("last_run_time"),
                        "legacy_file_count": len(st.get("files") or {}),
                    }
                    return fresh
                return st
        except Exception as e:
            _LOGGER.warning(f"状态文件读取失败 {f}: {e}")
    _LOGGER.info("未找到状态文件，按首次运行处理")
    return default_state(cfg)


def save_state(cfg: Config, state: Dict[str, Any], now_str: str, dry_run: bool) -> None:
    state["machine_name"] = cfg.machine_name
    state["script_name"] = cfg.spec.script_name
    state["script_version"] = cfg.spec.script_version
    state["last_run"] = now_str
    if dry_run:
        _LOGGER.info("[dry-run] 跳过状态文件写入")
        return
    payload = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    for f in (cfg.state_file, cfg.local_state_file):
        try:
            write_bytes_atomic(f, payload)
        except Exception as e:
            _LOGGER.warning(f"状态文件写入失败 {f}: {e}")


def checkpoint_state(cfg: Config, state: Dict[str, Any], now_str: str, dry_run: bool, why: str) -> None:
    if dry_run:
        return
    try:
        save_state(cfg, state, now_str, dry_run)
        _LOGGER.info(f"记账已存盘（{why}）")
    except Exception as e:
        _LOGGER.warning(f"中途存盘失败（继续归档，不影响本次结果）: {e}")


def install_sigterm_handler(cfg: Config, state_ref: Dict[str, Any], now_str: str, dry_run: bool) -> None:
    def _handler(signum, frame):
        _LOGGER.warning(f"收到信号 {signum}（多半是 systemd 超时），开始收尾…")
        try:
            checkpoint_state(cfg, state_ref, now_str, dry_run, "收到 SIGTERM")
        except Exception:
            pass
        raise Terminated(f"被信号 {signum} 中止")

    try:
        signal.signal(signal.SIGTERM, _handler)
    except Exception as e:
        _LOGGER.warning(f"SIGTERM 处理器安装失败（继续运行）: {e}")


def is_known_unreadable(state: Dict[str, Any], key: str) -> bool:
    rec = (state.get("unreadable_files") or {}).get(key)
    return bool(rec and rec.get("confirmed"))


def note_read_failure(state: Dict[str, Any], key: str, err: str, now_str: str, threshold: int) -> bool:
    reg = state.setdefault("unreadable_files", {})
    rec = reg.setdefault(key, {"fail_count": 0, "first_failed_at": now_str, "confirmed": False})
    rec["fail_count"] = int(rec.get("fail_count", 0)) + 1
    rec["last_failed_at"] = now_str
    rec["last_error"] = err[:300]
    if not rec.get("confirmed") and rec["fail_count"] >= threshold:
        rec["confirmed"] = True
        rec["confirmed_at"] = now_str
        return True
    return False


def clear_read_failure(state: Dict[str, Any], key: str) -> None:
    reg = state.get("unreadable_files") or {}
    if key in reg:
        reg.pop(key, None)
        _LOGGER.info(f"此前读不出的文件本次已读成功，坏文件记录已清除: {key}")


# =========================================================
# 递归扫描（逐条容错）
# =========================================================
def walk_source_tree(
    src_root: Path,
    label: str,
    exclude_dirs: Set[str],
    exclude_files: Set[str],
) -> Tuple[List[Tuple[str, Path, os.stat_result]], bool, int]:
    found: List[Tuple[str, Path, os.stat_result]] = []
    walk_ok = True
    scan_errors = 0
    skipped_samples: List[str] = []

    stack: List[Path] = [src_root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError as e:
            walk_ok = False
            scan_errors += 1
            alert("ERROR", f"[{label}] 无法列出目录 {cur}: {e}")
            continue

        entries.sort(key=lambda e: e.name)
        subdirs: List[Path] = []
        for entry in entries:
            name = entry.name
            low = name.lower()
            try:
                if entry.is_dir(follow_symlinks=False):
                    if low in exclude_dirs:
                        continue
                    subdirs.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    if low in exclude_files:
                        continue
                    st = entry.stat(follow_symlinks=False)
                    rel_posix = Path(entry.path).relative_to(src_root).as_posix()
                    found.append((rel_posix, Path(entry.path), st))
            except OSError as e:
                walk_ok = False
                scan_errors += 1
                if len(skipped_samples) < 5:
                    skipped_samples.append(f"{name}({e.errno})")

        for sd in reversed(subdirs):
            stack.append(sd)

    if skipped_samples:
        alert(
            "WARN",
            f"[{label}] {scan_errors} 个条目本次无法读取属性、已跳过（多为仪器正在写入）: "
            + ", ".join(skipped_samples),
        )

    return found, walk_ok, scan_errors


# =========================================================
# 核心归档逻辑
# =========================================================
def archive_source(
    cfg: Config,
    label: str,
    src_root: Path,
    state: Dict[str, Any],
    run_tag: str,
    now_str: str,
    dry_run: bool,
    compare_rows: List[List[str]],
    mc: Optional[MetadataCollector],
) -> Tuple[Dict[str, int], Set[str], bool]:
    stats = {"new": 0, "skip": 0, "changed": 0, "backfill": 0, "bad_skip": 0, "error": 0}
    dest_root = cfg.archive_root / label
    sources_state: Dict[str, Dict[str, Any]] = state.setdefault("sources", {})
    known: Dict[str, Any] = sources_state.setdefault(label, {})

    files, walk_ok, scan_errors = walk_source_tree(
        src_root, label, cfg.exclude_dirs, cfg.exclude_files
    )
    stats["error"] += scan_errors
    seen: Set[str] = {rel for rel, _, _ in files}

    _LOGGER.info(f"[{label}] 源端 {len(files)} 个文件，已归档 {len(known)} 个（{src_root} -> {dest_root}）")

    since_save = 0

    for rel_posix, src, st in files:
        full_rel = f"{label}/{rel_posix}"
        dest = dest_root / Path(*rel_posix.split("/"))
        rec = known.get(rel_posix)

        if rec is not None:
            same_size = int(rec.get("size", -1)) == int(st.st_size)
            old_mtime = rec.get("mtime")
            same_mtime = (
                old_mtime is not None
                and abs(float(st.st_mtime) - float(old_mtime)) <= MTIME_TOLERANCE_SEC
            )
            if same_size and same_mtime:
                stats["skip"] += 1
                continue

        if is_known_unreadable(state, full_rel):
            stats["bad_skip"] += 1
            continue

        if dry_run:
            change_type = "NEW" if rec is None else "MODIFIED"
            _LOGGER.info(f"[dry-run] {change_type}: {full_rel} ({st.st_size} B)")
            compare_rows.append([
                full_rel, str(src), str(dest), change_type,
                str(st.st_size), fmt_mtime_ts(st.st_mtime), "", "", "DRY_RUN",
            ])
            if rec is None:
                stats["new"] += 1
            else:
                stats["changed"] += 1
            continue

        try:
            if not dest.exists():
                h1, st_final = copy_stream_atomic(src, dest, cfg.stable_retries, cfg.stable_wait_sec)
                clear_read_failure(state, full_rel)
                h2 = sha256_file(dest)
                if h1 != h2:
                    try:
                        dest.unlink()
                    except Exception:
                        pass
                    alert("CRITICAL", f"SHA256 校验不一致，已删除坏副本: {dest}")
                    compare_rows.append([
                        full_rel, str(src), str(dest), "NEW",
                        str(st_final.st_size), fmt_mtime_ts(st_final.st_mtime), h1, h2, "MISMATCH",
                    ])
                    stats["error"] += 1
                    continue

                known[rel_posix] = {
                    "sha256": h1,
                    "size": int(st_final.st_size),
                    "mtime": float(st_final.st_mtime),
                    "archived_at": now_str,
                }
                compare_rows.append([
                    full_rel, str(src), str(dest), "NEW",
                    str(st_final.st_size), fmt_mtime_ts(st_final.st_mtime), h1, h2, "MATCH",
                ])
                if mc is not None:
                    mc.collect(src, relative_path=full_rel)
                stats["new"] += 1
                since_save += 1

            else:
                h1, st_final = hash_source_stable(src, cfg.stable_retries, cfg.stable_wait_sec)
                clear_read_failure(state, full_rel)
                existing_h = sha256_file(dest)

                if existing_h == h1:
                    change_type = "BACKFILL" if rec is None else "MTIME_ONLY"
                    known[rel_posix] = {
                        "sha256": h1,
                        "size": int(st_final.st_size),
                        "mtime": float(st_final.st_mtime),
                        "archived_at": (rec or {}).get("archived_at") or now_str,
                    }
                    compare_rows.append([
                        full_rel, str(src), str(dest), change_type,
                        str(st_final.st_size), fmt_mtime_ts(st_final.st_mtime), h1, existing_h, "MATCH",
                    ])
                    if mc is not None and rec is None:
                        mc.collect(src, relative_path=full_rel)
                    if rec is None:
                        stats["backfill"] += 1
                    else:
                        stats["skip"] += 1
                    since_save += 1
                else:
                    rev_dest = make_rev_path(dest, run_tag, full_rel)
                    h1_rev, st_rev = copy_stream_atomic(src, rev_dest, cfg.stable_retries, cfg.stable_wait_sec)
                    h2_rev = sha256_file(rev_dest)
                    if h1_rev != h2_rev:
                        try:
                            rev_dest.unlink()
                        except Exception:
                            pass
                        alert("CRITICAL", f"SHA256 校验不一致，已删除坏副本: {rev_dest}")
                        compare_rows.append([
                            full_rel, str(src), str(rev_dest), "CHANGED",
                            str(st_rev.st_size), fmt_mtime_ts(st_rev.st_mtime), h1_rev, h2_rev, "MISMATCH",
                        ])
                        stats["error"] += 1
                        continue

                    if rec is None:
                        alert(
                            "CRITICAL",
                            f"内容发生变化（state 可能丢失或回退，NAS 已有同名不同内容文件，"
                            f"原件保留，已另存版本快照）: {full_rel} -> {rev_dest.name}",
                        )
                        change_type = "CONFLICT_REV"
                    else:
                        alert(
                            "WARNING",
                            f"已归档文件内容发生变化，原件保留，已另存版本快照: {full_rel} -> {rev_dest.name}",
                        )
                        change_type = "CHANGED"

                    known[rel_posix] = {
                        "sha256": h1_rev,
                        "size": int(st_rev.st_size),
                        "mtime": float(st_rev.st_mtime),
                        "archived_at": (rec or {}).get("archived_at") or now_str,
                        "latest_rev": rev_dest.name,
                        "last_changed_at": now_str,
                    }
                    compare_rows.append([
                        full_rel, str(src), str(rev_dest), change_type,
                        str(st_rev.st_size), fmt_mtime_ts(st_rev.st_mtime), h1_rev, h2_rev, "MATCH",
                    ])
                    if mc is not None:
                        mc.collect(src, relative_path=full_rel)
                    stats["changed"] += 1
                    since_save += 1

        except PermissionError as e:
            alert("CRITICAL", f"归档写入失败: {full_rel} ({e})")
            stats["error"] += 1
        except OSError as e:
            msg = str(e)
            if e.errno in (13, 28, 30) or (e.filename and str(e.filename).startswith(str(cfg.nas_mount))):
                alert("CRITICAL", f"归档写入失败: {full_rel} ({e})")
            else:
                reached = note_read_failure(state, full_rel, msg, now_str, cfg.bad_file_threshold)
                if reached:
                    alert(
                        "CRITICAL",
                        f"源文件连续 {cfg.bad_file_threshold} 趟读取失败，判定源端损坏，此后跳过不再重试: "
                        f"{full_rel} ({e})",
                    )
                else:
                    alert("ERROR", f"归档失败（读取异常，下次重试）: {full_rel} ({e})")
            stats["error"] += 1
        except Exception as e:
            alert("ERROR", f"归档失败: {full_rel} ({e})")
            stats["error"] += 1

        if cfg.state_save_every > 0 and since_save >= cfg.state_save_every:
            checkpoint_state(cfg, state, now_str, dry_run, f"已归档 {since_save} 个文件")
            since_save = 0

    return stats, seen, walk_ok


def detect_deleted(
    state: Dict[str, Any],
    seen_by_source: Dict[str, Tuple[Set[str], bool]],
) -> int:
    total_missing = 0
    sources_state = state.get("sources") or {}
    for label, (seen, walk_ok) in seen_by_source.items():
        if not walk_ok:
            continue
        known = sources_state.get(label) or {}
        missing = sorted(k for k in known.keys() if k not in seen)
        if missing:
            total_missing += len(missing)
            sample = ", ".join(missing[:5])
            more = f" 等共 {len(missing)} 项" if len(missing) > 5 else ""
            alert("WARNING", f"[{label}] 源端已消失 {len(missing)} 项，归档区保留不动: {sample}{more}")
    return total_missing


def run_metadata_backfill(cfg: Config, state: Dict[str, Any], mc: MetadataCollector) -> None:
    src_map = dict(cfg.sources)
    sources_state = state.get("sources") or {}
    for label, known in sources_state.items():
        src_root = src_map.get(label)
        if src_root is None or not src_root.is_dir():
            _LOGGER.warning(f"[metadata-backfill] 源未配置或不可用，跳过: {label}")
            continue
        _LOGGER.info(f"[metadata-backfill] 采集 [{label}]（已归档 {len(known)} 个文件）")
        for rel_posix in sorted(known.keys()):
            src = src_root / Path(*rel_posix.split("/"))
            if src.is_file():
                mc.collect(src, relative_path=f"{label}/{rel_posix}")


def write_compare_csv(cfg: Config, rows: List[List[str]], run_tag: str, dry_run: bool) -> None:
    version_tag = cfg.spec.script_version.replace(".", "_")
    out = cfg.checksum_dir / f"{cfg.machine_name}_SHA256_Compare_{version_tag}_{run_tag}.csv"
    if dry_run:
        _LOGGER.info(f"[dry-run] 跳过比对 CSV 写入（本次将有 {len(rows)} 行）")
        return
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(COMPARE_HEADER)
            w.writerows(rows)
        _LOGGER.info(f"SHA256 比对表已写出（{len(rows)} 行）: {out}")
    except Exception as e:
        _LOGGER.warning(f"比对文件写入失败: {e}")


def emit_heartbeat(
    cfg: Config,
    run_tag: str,
    started_at: float,
    status: str,
    processed: int,
    failed: int,
    alerts: Dict[str, int],
) -> None:
    if not cfg.heartbeat_enabled or _DRY_RUN:
        return
    write_heartbeat(
        machine_name=cfg.machine_name,
        script_name=cfg.spec.script_name,
        software_version=cfg.spec.script_version,
        run_tag=run_tag,
        started_at=started_at,
        backup_status=status,
        files_processed=processed,
        files_failed=failed,
        alerts=alerts,
        expected_interval_hours=cfg.expected_interval_hours,
        max_silence_hours=cfg.max_silence_hours,
        nas_state_dir=cfg.state_dir,
        local_state_dir=cfg.local_state_dir,
        log=_LOGGER,
    )


# =========================================================
# 统一运行入口
# =========================================================
def run(spec: InstrumentSpec, argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=spec.description)
    ap.add_argument("--env-file", default="", help="可选：加载指定的 .env 配置文件")
    ap.add_argument("--dry-run", action="store_true", help="空跑：只探测与清点，不写 NAS/state/心跳")
    ap.add_argument("--no-metadata", action="store_true", help="本次跳过原始 metadata 采集")
    ap.add_argument("--metadata-backfill", action="store_true", help="仅为已归档文件补采原始 metadata，不复制")
    ap.add_argument("--version", action="store_true", help="显示版本后退出")
    args = ap.parse_args(argv)

    if args.version:
        print(f"{spec.script_name} {spec.script_version} ({spec.script_release_date}) — {spec.script_owner}")
        return 0

    if args.env_file:
        load_env_file(Path(args.env_file))

    cfg = build_config(spec)

    run_dt = dt.datetime.now()
    run_tag = run_dt.strftime("%Y%m%d_%H%M%S")
    now_str = run_dt.strftime("%Y-%m-%d %H:%M:%S")

    global _LOGGER, _DRY_RUN, _ALERT_CMD, _MACHINE_NAME, _TMP_TAG, _SINK
    _DRY_RUN = args.dry_run
    _ALERT_CMD = cfg.alert_cmd
    _MACHINE_NAME = cfg.machine_name
    _TMP_TAG = spec.tmp_tag

    log_file = None if args.dry_run else cfg.log_dir / f"{cfg.machine_name}_{run_tag}.log"
    _LOGGER = setup_logger(spec.script_name, log_file)

    _LOGGER.info("=" * 70)
    _LOGGER.info(f"{spec.script_name} {spec.script_version} 启动 | 机器 {cfg.machine_name} | {now_str}")
    _LOGGER.info(
        f"源 {len(cfg.sources)} 个 -> 归档 {cfg.archive_root}"
        + ("  [DRY-RUN]" if args.dry_run else "")
    )
    for lbl, p in cfg.sources:
        _LOGGER.info(f"  源 [{lbl}] = {p}")
    _LOGGER.info("=" * 70)

    _SINK = AlertSink(
        machine_name=cfg.machine_name,
        run_tag=run_tag,
        script_version=f"{spec.script_name} {spec.script_version}",
        nas_dir=cfg.alerts_dir,
        local_dir=cfg.local_state_dir / "alerts",
        alert_cmd=cfg.alert_cmd,
        enabled=cfg.alerts_enabled and not args.dry_run,
        max_external=cfg.alert_max_external,
        log=_LOGGER,
    )

    try:
        try:
            preflight(cfg)
        except SystemExit:
            if _SINK is not None:
                _SINK.close()
            emit_heartbeat(
                cfg, run_tag, run_dt.timestamp(), "FAILED", 0, 1,
                _SINK.counts if _SINK is not None else {},
            )
            raise

        if not args.dry_run:
            sweep_stale_tmp(cfg.archive_root, spec.tmp_tag)

        state = load_state(cfg)
        for k, v in default_state(cfg).items():
            state.setdefault(k, v)

        install_sigterm_handler(cfg, state, now_str, args.dry_run)

        bad = state.get("unreadable_files") or {}
        confirmed_bad = [k for k, v in bad.items() if v.get("confirmed")]
        if confirmed_bad:
            _LOGGER.warning(
                f"源端已确认损坏、本次直接跳过的文件 {len(confirmed_bad)} 个"
                f"（详见 state 的 unreadable_files）: {', '.join(confirmed_bad[:5])}"
            )

        first_src = cfg.sources[0][1] if cfg.sources else cfg.nas_mount
        mc = MetadataCollector(
            machine_name=cfg.machine_name,
            out_dir=cfg.metadata_dir,
            src_root=first_src,
            enabled=cfg.collect_metadata and not args.no_metadata,
            log=_LOGGER,
        )

        if args.metadata_backfill:
            _LOGGER.info("模式: metadata 补采（不复制任何文件，不写心跳）")
            run_metadata_backfill(cfg, state, mc)
            mc.log_summary()
            mc.flush(args.dry_run, run_tag)
            _LOGGER.info("-" * 70)
            _LOGGER.info(mc.summary_line())
            _LOGGER.info("-" * 70)
            _LOGGER.info("完成")
            return 0

        compare_rows: List[List[str]] = []
        per_source_stats: List[Tuple[str, Dict[str, int]]] = []
        seen_by_source: Dict[str, Tuple[Set[str], bool]] = {}

        for label, src_root in cfg.sources:
            st_map, seen, walk_ok = archive_source(
                cfg, label, src_root, state, run_tag, now_str, args.dry_run, compare_rows, mc
            )
            per_source_stats.append((label, st_map))
            seen_by_source[label] = (seen, walk_ok)

        deleted = detect_deleted(state, seen_by_source)

        write_compare_csv(cfg, compare_rows, run_tag, args.dry_run)
        mc.log_summary()
        mc.flush(args.dry_run, run_tag)
        save_state(cfg, state, now_str, args.dry_run)

        _LOGGER.info("-" * 70)
        for label, s in per_source_stats:
            extra = f"  补记账 {s['backfill']}" if s["backfill"] else ""
            bad_s = f"  已知坏跳过 {s['bad_skip']}" if s["bad_skip"] else ""
            _LOGGER.info(
                f"[{label}] 新增 {s['new']}  跳过 {s['skip']}  变化 {s['changed']}"
                f"{extra}{bad_s}  失败 {s['error']}"
            )
        if mc.enabled:
            _LOGGER.info(mc.summary_line())
        if deleted:
            _LOGGER.info(f"源端已消失（归档保留）: {deleted} 项")
        _LOGGER.info("-" * 70)

        errors = sum(s["error"] for _, s in per_source_stats)
        processed = sum(s["new"] + s["changed"] for _, s in per_source_stats)

        if errors:
            alert("WARN", f"本次运行有 {errors} 个失败项，详见日志")

        alert_counts = _SINK.close() if _SINK is not None else {}
        if _SINK is not None and _SINK.enabled:
            _LOGGER.info(_SINK.summary_line())

        emit_heartbeat(
            cfg, run_tag, run_dt.timestamp(),
            "FAILED" if errors else "SUCCESS",
            processed, errors, alert_counts,
        )

        if errors:
            return 1
        _LOGGER.info("完成")
        return 0

    except SystemExit:
        raise
    except KeyboardInterrupt:
        _LOGGER.warning("用户中断")
        return 130
    except Terminated as e:
        _LOGGER.warning(f"被中止: {e}")
        alert("ERROR", f"备份被 systemd 中止（多半是超时）: {e}。已存盘的进度不会丢失")
        if _SINK is not None:
            _SINK.close()
        emit_heartbeat(
            cfg, run_tag, run_dt.timestamp(), "FAILED", 0, 1,
            _SINK.counts if _SINK is not None else {},
        )
        return 143
    except Exception as e:
        _LOGGER.exception(f"未捕获异常: {e}")
        alert("CRITICAL", f"脚本异常退出: {e}")
        if _SINK is not None:
            _SINK.close()
        emit_heartbeat(
            cfg, run_tag, run_dt.timestamp(), "FAILED", 0, 1,
            _SINK.counts if _SINK is not None else {},
        )
        return 1
