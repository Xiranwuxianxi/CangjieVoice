"""模型整理好的样子存一份在自己电脑上，以后打开直接载入，识别的模型快一倍多。
载入模型时，大半工夫花在“整理”上：把零碎的步骤合并成这台电脑跑得最快的样子，每次打开都重来一遍，结果都一样。
第一次用的时候照旧；等没人用了，在后台整理好存下来。算出来的东西和原来分毫不差。
存的这份只要有一点不对（换了模型、升级了识别库、换了 CPU、文件坏了），就扔掉，用原来的，过后再存一份。
上次载它载到一半程序没了（多半是刚打开就退出，也可能真是它害的）：这次先用原来的；接连四回都这样就不再用它。用户什么都看不到。"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Callable, List

import where

FOLDER = where.MODELS / "prepared"
FORMAT = 1            # 存法变了就加一，旧的自动作废
EXTENDED = 2          # 只存到“哪种 CPU 都能用”这一级；跟具体 CPU 有关的最后一步留到载入时做，很快
ROOM = 1.5e9          # 硬盘剩得比这少就不存
QUIET_S = 60.0        # 打开后、没人用满这么久才动手
STRIKES = 4           # 载它时程序没了，接连这么多回就扔掉、不再存。刚打开就退出也会记上，所以不能太少；载成一回就清零

_wanted: List[str] = []      # 这次用的是原来的，值得存一份
_seen: List[str] = []        # 这次载过的


def _cpu() -> str:
    if os.name == "nt":
        return f"{os.environ.get('PROCESSOR_IDENTIFIER', '')} {platform.machine()}"
    try:
        if sys.platform == "darwin":
            return subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=5).stdout.strip()
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            lines = [ln.split(":", 1)[-1].strip() for ln in f if ln.startswith(("model name", "flags", "Features", "CPU part"))]
        return f"{lines[0]} {zlib.crc32(' '.join(sorted(set(lines))).encode()):08x}" if lines else platform.machine()
    except (OSError, subprocess.SubprocessError):
        return platform.machine()


def _library() -> Path:
    import sherpa_onnx
    names = ("onnxruntime.dll", "libonnxruntime.dylib", "libonnxruntime.so")
    return next(p for p in sorted((Path(sherpa_onnx.__file__).parent / "lib").iterdir()) if p.name.startswith(names))


def sign(src: str) -> dict:
    """这份是照什么存的。有一样变了就不能再用。"""
    s, lib = os.stat(src), _library()
    return {"format": FORMAT, "from": [Path(src).name, s.st_size, s.st_mtime_ns], "library": [lib.name, lib.stat().st_size, lib.stat().st_mtime_ns], "cpu": _cpu()}


def _place(src: str) -> Path:
    return FOLDER / f"{Path(src).parent.name}~{Path(src).name}"


def _side(copy: Path, kind: str) -> Path:
    return copy.with_name(f"{copy.name}.{kind}")


def _crc(path: Path) -> int:
    n = 0
    with open(path, "rb") as f:
        while part := f.read(1 << 22):
            n = zlib.crc32(part, n)
    return n


def _read(path: Path) -> dict:
    try:
        got = json.loads(path.read_text("utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def drop(src: str) -> None:
    copy = _place(src)
    for p in (_side(copy, "json"), _side(copy, "part"), copy):
        with contextlib.suppress(OSError):
            p.unlink()


def _strike(src: str) -> None:
    """载它的时候程序没了：记一笔，满了就扔掉。"""
    note = _side(_place(src), "strikes")
    old, now = _read(note), sign(src)
    n = (old.get("n", 0) if old.get("sign") == now else 0) + 1
    with contextlib.suppress(OSError):
        note.write_text(json.dumps({"sign": now, "n": n}), "utf-8")
    if n >= STRIKES:
        drop(src)


def _given_up(src: str) -> bool:
    got = _read(_side(_place(src), "strikes"))
    return got.get("n", 0) >= STRIKES and got.get("sign") == sign(src)


def pick(src: str) -> str:
    """有好的那份就用它，没有就还是原来的。"""
    copy = _place(src)
    try:
        if _side(copy, "trying").exists():
            _side(copy, "trying").unlink()
            _strike(src)
            return src
        note = _read(_side(copy, "json"))
        if not note and not copy.exists():
            return src
        if note.get("sign") == sign(src) and note.get("size") == copy.stat().st_size and note.get("crc") == _crc(copy):
            return str(copy)
        drop(src)
    except Exception:  # noqa: BLE001 —— 有一点拿不准就用原来的
        pass
    return src


def load(make: Callable, src: str):
    """make(模型文件) 载入。存的那份载不进来就当没有过，换原来的。"""
    if os.environ.get("AV_WARMCOPY") == "0":
        return make(src)
    _seen.append(src)
    path = pick(src)
    if path != src:
        trying = _side(Path(path), "trying")
        try:
            trying.touch()      # 识别库碰到坏文件会让整个程序直接退出：下次看到这个就知道是它害的
            got = make(path)
            with contextlib.suppress(OSError):
                _side(Path(path), "strikes").unlink()      # 载成了：以前记的不算
            return got
        except Exception:  # noqa: BLE001
            drop(src)
        finally:
            with contextlib.suppress(OSError):
                trying.unlink()
    if src not in _wanted and not _side(_place(src), "json").exists():
        _wanted.append(src)
    return make(src)


# ---------- 存一份（单独一个进程，低优先级：再怎么出错也碰不到正在用的） ----------

class _Runtime:
    """识别库自带的 ONNX Runtime，只用到五六个函数。编号是它 C 接口里的位置，只增不改。"""

    def __init__(self):
        lib = ctypes.CDLL(str(_library()))
        lib.OrtGetApiBase.restype = ctypes.POINTER(ctypes.c_void_p)
        api = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_uint32)(lib.OrtGetApiBase()[0])(17)
        if not api:
            raise RuntimeError("识别库的版本对不上")
        self.api, self.env = ctypes.cast(api, ctypes.POINTER(ctypes.c_void_p)), ctypes.c_void_p()
        self.call(3, 3, b"warmcopy", ctypes.byref(self.env))      # CreateEnv

    def call(self, i: int, *args) -> None:
        kinds = [ctypes.c_int if isinstance(a, int) else ctypes.c_wchar_p if isinstance(a, str) else ctypes.c_char_p if isinstance(a, bytes) else ctypes.c_void_p for a in args]
        bad = ctypes.CFUNCTYPE(ctypes.c_void_p, *kinds)(self.api[i])(*args)
        if bad:
            raise RuntimeError(ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p)(self.api[2])(bad).decode("utf-8", "replace"))

    def open(self, src: Path, save: "Path | None" = None) -> None:
        def name(p):
            return str(p) if os.name == "nt" else os.fsencode(p)
        opt, ses = ctypes.c_void_p(), ctypes.c_void_p()
        self.call(10, ctypes.byref(opt))      # CreateSessionOptions
        self.call(23, opt, EXTENDED if save else 99)      # SetSessionGraphOptimizationLevel
        self.call(24, opt, 1)      # SetIntraOpNumThreads
        self.call(19, opt)      # DisableCpuMemArena
        if save:
            self.call(11, opt, name(save))      # SetOptimizedModelFilePath
        self.call(7, self.env, name(src), opt, ctypes.byref(ses))      # CreateSession
        ctypes.CFUNCTYPE(None, ctypes.c_void_p)(self.api[95])(ses)      # ReleaseSession


def build(src: str) -> bool:
    copy = _place(src)
    if _given_up(src) or shutil.disk_usage(where.MODELS).free < ROOM + os.path.getsize(src):
        return False
    FOLDER.mkdir(parents=True, exist_ok=True)
    drop(src)
    part, now, run = _side(copy, "part"), sign(src), _Runtime()
    try:
        run.open(Path(src), part)
        run.open(part)      # 自己先载一遍，载得进来才算数
        note = {"sign": now, "size": part.stat().st_size, "crc": _crc(part)}
        part.replace(copy)
        tmp = _side(copy, "tmp")
        tmp.write_text(json.dumps(note), "utf-8")
        tmp.replace(_side(copy, "json"))      # 说明最后才放：半路断了等于没存
        return True
    except BaseException:
        drop(src)
        raise


def tidy(keep: List[str]) -> None:
    """换了模型以后，旧模型的那份不留着占地方。"""
    if not keep:
        return
    names = tuple(_place(s).name for s in keep)
    with contextlib.suppress(OSError):
        for p in FOLDER.iterdir():
            if not p.name.startswith(names):
                p.unlink()


def later(quiet_for: Callable[[], float], wait=time.sleep) -> bool:
    """等没人用了，把这次没用上的存好，下次打开就快。"""
    wait(QUIET_S)      # 先等再看：刚打开时嗓子还在载，早了就漏掉它、还会把它那份当成没人要的清掉
    tidy(_seen)
    todo = [s for s in _wanted if not _given_up(s)]
    if not todo:
        return False
    while quiet_for() < QUIET_S:
        wait(10.0)
    how = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)} if os.name == "nt" else {}
    try:
        return subprocess.run([sys.executable, str(Path(__file__).resolve()), *todo], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=300, **how).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start(quiet_for: Callable[[], float]) -> None:
    threading.Thread(target=later, args=(quiet_for,), name="warmcopy", daemon=True).start()


if __name__ == "__main__":
    if os.name == "posix":
        try:
            os.nice(15)
        except OSError:      # 已经是最低的了
            pass
    for one in sys.argv[1:]:
        build(one)
