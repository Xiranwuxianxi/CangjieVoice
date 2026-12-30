"""CangjieVoice 零负担定时清理卫士（Housekeeper，100% 标准库，跨 Windows / macOS / Linux）。

确保长期高强度使用不给用户电脑造成任何硬盘或临时文件负担：
1. 清理系统临时目录下异常残留的孤儿截屏临时文件 / 目录（`desktop-cap-*`，默认超过 10 分钟即删）；
   注：Windows 正常截屏全程纯内存不落盘，此项同时为 macOS / Linux 兜底截屏与异常强杀提供保障。
2. 自动限制 `server.log` 大小（默认上限 5 MB，超限轮转覆盖为 `.1` 并清空当前日志，绝不无限膨胀）。
3. 可配置的 `history/` 旧记录自动过期清理（默认保留 30 天，环境变量 `AV_HISTORY_KEEP_DAYS`，设 0 表示永久保留）。
   操作记录 `desktop-日期.jsonl` 只在他自己定过天数时一起清。
4. 后台守护线程：启动即清理一次，之后每 30 分钟（`AV_CLEANUP_INTERVAL`，默认 1800 秒）轻扫一次，失败静默不中断主服务。
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, Optional

DEFAULT_TEMP_TTL_S = 600.0            # 10 分钟前的孤儿截屏临时文件立即删
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_HISTORY_KEEP_DAYS = 30
DEFAULT_INTERVAL_S = 1800.0           # 30 分钟巡扫一次

_TEMP_PREFIXES = ("desktop-cap-", "agentvoice-cap-")
_DAY_FILE_RE = re.compile(r"^(desktop-)?(\d{4}-\d{2}-\d{2})\.(jsonl|md)$")      # 对话记录；desktop- 开头的是每次动手的操作记录


def chosen(days: Optional[int]) -> Optional[int]:
    """存着的天数算不算他自己定的。1.0.1 改别的设置时会把默认的 30 天一起存进去，分不清是谁写的：是 30 就当没定过，操作记录不删。"""
    return None if days == DEFAULT_HISTORY_KEEP_DAYS else days


def env_int(name: str, default: int, lo: int = 0, hi: int = 3650) -> int:
    try:
        v = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return max(lo, min(hi, v))


def cleanup_temp_captures(tmp_dir: Optional[Path] = None, max_age_s: float = DEFAULT_TEMP_TTL_S,
                          now: Optional[float] = None) -> int:
    """清理临时目录中超过 max_age_s 秒的孤儿截屏临时文件 / 目录，返回清理条数。"""
    base = Path(tmp_dir) if tmp_dir is not None else Path(tempfile.gettempdir())
    if not base.is_dir():
        return 0
    ts = time.time() if now is None else float(now)
    removed = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    for p in entries:
        if not any(p.name.startswith(pref) for pref in _TEMP_PREFIXES):
            continue
        try:
            age = ts - p.stat().st_mtime
            if age < max_age_s:
                continue
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def rotate_log(log_path: Optional[Path], max_bytes: int = DEFAULT_LOG_MAX_BYTES) -> bool:
    """日志文件超过 max_bytes 时截断轮转（最多留 1 份 .1 备份），返回是否触发了轮转。"""
    if not log_path:
        return False
    p = Path(log_path)
    try:
        if not p.is_file() or p.stat().st_size <= max_bytes:
            return False
        backup = p.with_name(p.name + ".1")
        # 优先拷贝最后一份再原地截断，兼容 Windows 下已被当前进程打开的句柄
        shutil.copy2(p, backup)
        with open(p, "r+", encoding="utf-8", errors="replace") as f:
            f.truncate(0)
        return True
    except OSError:
        return False


def cleanup_old_history(history_dir: Optional[Path], keep_days: int = DEFAULT_HISTORY_KEEP_DAYS,
                        now: Optional[float] = None, desktop: bool = True) -> int:
    """删除超过 keep_days 天的旧对话记录、操作记录文件（keep_days<=0 表示关闭自动清理），返回删除数。desktop=False：操作记录先不动。"""
    if not history_dir or keep_days <= 0:
        return 0
    base = Path(history_dir)
    if not base.is_dir():
        return 0
    ts = time.time() if now is None else float(now)
    cutoff_day = time.strftime("%Y-%m-%d", time.localtime(ts - keep_days * 86400))
    removed = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    for p in entries:
        if not p.is_file():
            continue
        m = _DAY_FILE_RE.match(p.name)
        if m and m.group(2) < cutoff_day and (desktop or not m.group(1)):
            try:
                p.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


class Housekeeper:
    """后台定时清理卫士：启动清一次，之后按 interval_s 周期运行。"""

    def __init__(self, history_dir: Optional[Path] = None, log_path: Optional[Path] = None,
                 tmp_dir: Optional[Path] = None, temp_ttl_s: float = DEFAULT_TEMP_TTL_S,
                 log_max_bytes: int = DEFAULT_LOG_MAX_BYTES,
                 history_keep_days: Optional[int] = None,
                 interval_s: Optional[float] = None):
        self.history_dir = Path(history_dir) if history_dir else None
        self.log_path = Path(log_path) if log_path else None
        self.tmp_dir = Path(tmp_dir) if tmp_dir else None
        self.temp_ttl_s = float(temp_ttl_s)
        self.log_max_bytes = int(log_max_bytes)
        self.said_so = history_keep_days is not None or bool(os.environ.get("AV_HISTORY_KEEP_DAYS"))      # 留几天是他定的，不是默认的 30：操作记录只在这时跟着清
        self.history_keep_days = (env_int("AV_HISTORY_KEEP_DAYS", DEFAULT_HISTORY_KEEP_DAYS, 0, 3650)
                                  if history_keep_days is None else int(history_keep_days))
        self.interval_s = (float(env_int("AV_CLEANUP_INTERVAL", int(DEFAULT_INTERVAL_S), 60, 86400))
                           if interval_s is None else float(interval_s))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_report: Dict[str, object] = {}

    def keep(self, days: int) -> None:
        """他在设置里定了留几天。"""
        self.history_keep_days, self.said_so = int(days), True

    def run_once(self, now: Optional[float] = None) -> Dict[str, object]:
        t = time.time() if now is None else float(now)
        rep = {
            "ts": round(t, 1),
            "temp_removed": cleanup_temp_captures(self.tmp_dir, self.temp_ttl_s, now=t),
            "log_rotated": rotate_log(self.log_path, self.log_max_bytes),
            "history_removed": cleanup_old_history(self.history_dir, self.history_keep_days, now=t, desktop=self.said_so),
        }
        self.last_report = rep
        return rep

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="housekeeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        try:
            self.run_once()
        except Exception:
            pass
        while not self._stop.wait(self.interval_s):
            try:
                self.run_once()
            except Exception:
                pass
