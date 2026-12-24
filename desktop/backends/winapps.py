"""Windows 上开着的软件：叫什么名字、怎么客气地请它退出、是不是用管理员身份开的。任何系统上都能导入，只在 Windows 上调用。"""
from __future__ import annotations

import ctypes
import ntpath
import os
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .. import apps

VP = ctypes.c_void_p
NEVER = {"", "explorer.exe", "cangjievoice.exe", "dwm.exe", "applicationframehost.exe", "csrss.exe", "winlogon.exe", "sihost.exe", "ctfmon.exe"}


def described(path: str) -> str:
    """程序文件里写着的名字（“微信”“CC Switch”），文件名常常不是人叫的那个。"""
    v = ctypes.WinDLL("version")
    n = v.GetFileVersionInfoSizeW(path, None)
    buf, at, size = ctypes.create_string_buffer(max(1, n)), VP(), ctypes.c_uint()
    if not n or not v.GetFileVersionInfoW(path, 0, n, buf) or not v.VerQueryValueW(buf, r"\VarFileInfo\Translation", ctypes.byref(at), ctypes.byref(size)) or size.value < 4:
        return ""
    lang, page = (ctypes.c_ushort * 2).from_address(at.value)
    ok = v.VerQueryValueW(buf, rf"\StringFileInfo\{lang:04x}{page:04x}\FileDescription", ctypes.byref(at), ctypes.byref(size))
    return ctypes.wstring_at(at.value) if ok and at.value else ""


def running() -> List[Tuple[int, str]]:
    """我自己这次登录里开着的程序 [(pid, 文件路径)]；看不到路径的（系统的、别人的）不算。"""
    import psutil
    k, mine, sess = ctypes.WinDLL("kernel32"), ctypes.c_ulong(), ctypes.c_ulong()
    k.ProcessIdToSessionId(os.getpid(), ctypes.byref(mine))
    out = []
    for p in psutil.process_iter(["exe"]):
        if p.info["exe"] and k.ProcessIdToSessionId(p.pid, ctypes.byref(sess)) and sess.value == mine.value:
            out.append((p.pid, p.info["exe"]))
    return out


def pick(rows: Iterable[Tuple[int, str]], names: Iterable[str], tell: Callable[[str], str], system: str = "", me: int = 0) -> Optional[List[int]]:
    """叫这个名字的程序的全部进程；没有是 []，好几个不同的程序都叫这个是 None（分不清就不动）。"""
    want, hits, told = set(names), {}, {}
    for pid, path in rows:
        low = path.lower()
        if pid == me or ntpath.basename(low) in NEVER or system and low.startswith(system.lower().rstrip("\\") + "\\"):
            continue
        if low not in told:
            told[low] = {apps.norm_key(ntpath.splitext(ntpath.basename(path))[0])}
            if not told[low] & want:
                try:
                    told[low].add(apps.norm_key(tell(path)))
                except Exception:  # noqa: BLE001 读不出就只认文件名
                    pass
        if told[low] & want:
            hits.setdefault(low, []).append(pid)
    return None if len(hits) > 1 else next(iter(hits.values()), [])


def with_windows(pids: Set[int]) -> List[int]:
    """这些进程里，手上有窗口的（藏着的也算）：只有它们听得懂“请退出”。"""
    u, got = ctypes.WinDLL("user32"), set()

    def see(hwnd, _):
        p = ctypes.c_ulong()
        u.GetWindowThreadProcessId(VP(hwnd), ctypes.byref(p))
        if p.value in pids:
            got.add(p.value)
        return True
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, VP, ctypes.c_ssize_t)(see)
    u.EnumWindows(proc, ctypes.c_ssize_t(0))
    return sorted(got)


class _Unique(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_ulong), ("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]


def _ask(pids: List[int]) -> None:
    """用系统自带的“重启管理器”请它们退出，跟装更新时请软件关掉是同一个办法：没存的它自己会拦着，绝不硬关。"""
    rm, k = ctypes.WinDLL("rstrtmgr"), ctypes.WinDLL("kernel32")
    k.OpenProcess.restype, k.OpenProcess.argtypes, k.CloseHandle.argtypes = VP, [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong], [VP]
    k.GetProcessTimes.argtypes = [VP, VP, VP, VP, VP]
    apps_, times = [], (ctypes.c_ulonglong * 4)()
    for pid in pids:
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        try:
            if k.GetProcessTimes(h, *(ctypes.byref(times, 8 * i) for i in range(4))):
                apps_.append(_Unique(pid, times[0] & 0xFFFFFFFF, times[0] >> 32))
        finally:
            k.CloseHandle(h)
    handle, key = ctypes.c_ulong(), ctypes.create_unicode_buffer(33)
    if not apps_ or rm.RmStartSession(ctypes.byref(handle), 0, key):
        return
    try:
        if not rm.RmRegisterResources(handle, 0, None, len(apps_), (_Unique * len(apps_))(*apps_), 0, None):
            rm.RmShutdown(handle, 0, None)
    finally:
        rm.RmEndSession(handle)


def ask_out(pids: Iterable[int], wait: float = 4.0) -> bool:
    """请这些进程退出，等到真没了才算；它不肯、或者卡住了就是 False。"""
    import psutil
    left = [psutil.Process(p) for p in set(pids) if psutil.pid_exists(p)]
    polite = with_windows({p.pid for p in left})
    if left and not polite:
        return False
    end = time.monotonic() + wait
    if left:
        threading.Thread(target=_ask, args=(polite,), daemon=True, name="ask-out").start()
    while time.monotonic() < end:
        if not any(p.is_running() for p in left):
            return True
        time.sleep(0.05)
    return not any(p.is_running() for p in left)


# ---------------------------------------------------------------- 管理员身份的窗口：系统不许普通程序替它按键

def _level(pid: int) -> Optional[int]:
    """这个进程的权限高低（普通 0x2000，管理员 0x3000）；0x10000 = 系统连看都不让看；None = 说不准。"""
    k, a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes, k.CloseHandle.argtypes = VP, [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong], [VP]
    a.OpenProcessToken.argtypes, a.GetTokenInformation.argtypes = [VP, ctypes.c_ulong, VP], [VP, ctypes.c_int, VP, ctypes.c_ulong, VP]
    a.GetSidSubAuthorityCount.restype, a.GetSidSubAuthorityCount.argtypes = ctypes.POINTER(ctypes.c_ubyte), [VP]
    a.GetSidSubAuthority.restype, a.GetSidSubAuthority.argtypes = ctypes.POINTER(ctypes.c_ulong), [VP, ctypes.c_ulong]
    h, token, n = k.OpenProcess(0x1000, False, pid), VP(), ctypes.c_ulong()
    if not h:
        return None
    try:
        if not a.OpenProcessToken(h, 0x0008, ctypes.byref(token)):
            return 0x10000 if ctypes.get_last_error() == 5 else None
        buf = ctypes.create_string_buffer(256)
        if not a.GetTokenInformation(token, 25, buf, 256, ctypes.byref(n)):
            return None
        sid = VP.from_buffer(buf).value
        return int(a.GetSidSubAuthority(sid, a.GetSidSubAuthorityCount(sid)[0] - 1)[0])
    finally:
        k.CloseHandle(token)
        k.CloseHandle(h)


_mine: Dict[str, Optional[int]] = {}


def above_me(pid: int, level: Callable[[int], Optional[int]] = _level) -> bool:
    """那个进程权限比我高：我发的按键、点击会被系统悄悄扔掉。说不准就当没有。"""
    if not pid or pid == os.getpid():
        return False
    if "me" not in _mine:
        _mine["me"] = level(os.getpid())
    me, it = _mine["me"], level(pid)
    return me is not None and it is not None and me < 0x3000 and it > max(me, 0x2000)
