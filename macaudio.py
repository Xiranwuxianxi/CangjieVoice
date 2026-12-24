"""Mac 上声音从哪儿出来：列出耳机、音箱，换过去。走 CoreAudio 的公开接口。"""
from __future__ import annotations

import ctypes as ct
from typing import List, Tuple

_SYSTEM = 1


class _Addr(ct.Structure):
    _fields_ = [("sel", ct.c_uint32), ("scope", ct.c_uint32), ("element", ct.c_uint32)]


def _cc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


_libs: dict = {}


def _ca():
    if not _libs:
        _libs["ca"] = ct.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        cf = _libs["cf"] = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringGetCString.argtypes = [ct.c_void_p, ct.c_char_p, ct.c_long, ct.c_uint32]
        cf.CFRelease.argtypes = [ct.c_void_p]
    return _libs["ca"], _libs["cf"]


def _read(obj: int, sel: str, scope: str = "glob") -> bytes:
    ca, _ = _ca()
    a, n = _Addr(_cc(sel), _cc(scope), 0), ct.c_uint32(0)
    if ca.AudioObjectGetPropertyDataSize(ct.c_uint32(obj), ct.byref(a), 0, None, ct.byref(n)) or not n.value:
        return b""
    buf = ct.create_string_buffer(n.value)
    if ca.AudioObjectGetPropertyData(ct.c_uint32(obj), ct.byref(a), 0, None, ct.byref(n), buf):
        return b""
    return buf.raw[:n.value]


def _name(obj: int, sel: str = "lnam") -> str:
    raw = _read(obj, sel)
    if len(raw) != 8:
        return ""
    _, cf = _ca()
    ref, buf = int.from_bytes(raw, "little"), ct.create_string_buffer(512)
    try:
        return buf.value.decode("utf-8", "replace") if cf.CFStringGetCString(ref, buf, 512, 0x08000100) else ""
    finally:
        cf.CFRelease(ref)


def _now() -> int:
    raw = _read(_SYSTEM, "dOut")
    return int.from_bytes(raw, "little") if raw else 0


def outputs() -> List[Tuple[int, str, bool]]:
    """[(编号, 名字, 是不是正在用)]，只要能出声的。"""
    raw, now = _read(_SYSTEM, "dev#"), _now()
    out = []
    for i in range(0, len(raw), 4):
        dev = int.from_bytes(raw[i:i + 4], "little")
        if _read(dev, "stm#", "outp") and (name := _name(dev)):
            out.append((dev, name, dev == now))
    return out


def use(dev: int) -> bool:
    ca, _ = _ca()
    a, v = _Addr(_cc("dOut"), _cc("glob"), 0), ct.c_uint32(dev)
    ca.AudioObjectSetPropertyData(ct.c_uint32(_SYSTEM), ct.byref(a), 0, None, 4, ct.byref(v))
    return _now() == dev
