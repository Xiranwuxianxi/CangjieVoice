"""Windows 自动化对象（IDispatch）的最小客户端，只用 ctypes。

给 desktop.office 用：Word / Excel / PPT 把“当前这个窗口”的对象交出来，就能直接下“第二段用小四”这样的指令，
做完还能读回来核对，不用在密密麻麻的功能区里找小按钮。按窗口句柄取对象，所以同时开着几个 Word 进程也不会改错文档。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Callable, List, Optional

VT_EMPTY, VT_NULL, VT_I2, VT_I4, VT_R4, VT_R8, VT_CY, VT_DATE, VT_BSTR, VT_DISPATCH, VT_ERROR, VT_BOOL = range(12)
_GET, _PUT = 3, 4                       # 取属性和调方法一起给，和 VB 一样
_MISSING = 0x80020004 - (1 << 32)
_REJECTED = {0x80010001, 0x8001010A, 0x800AC472}   # 正弹着窗口 / 正在编辑单元格：过一会儿再试
OBJID_NATIVEOM = 0xFFFFFFF0
MISSING = object()


class ComError(OSError):
    def __init__(self, code: int, what: str):
        super().__init__(f"{what}（0x{code & 0xFFFFFFFF:08X}）")
        self.code = code & 0xFFFFFFFF


class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


IID_IDispatch = GUID(0x00020400, 0, 0, (ctypes.c_ubyte * 8)(0xC0, 0, 0, 0, 0, 0, 0, 0x46))
IID_NULL = GUID()


class _Val(ctypes.Union):
    _fields_ = [("i2", ctypes.c_int16), ("i4", ctypes.c_int32), ("r4", ctypes.c_float), ("r8", ctypes.c_double), ("cy", ctypes.c_int64),
                ("ptr", ctypes.c_void_p), ("i8", ctypes.c_int64), ("pad", ctypes.c_ubyte * 16)]


class VARIANT(ctypes.Structure):
    _anonymous_ = ("v",)
    _fields_ = [("vt", ctypes.c_uint16), ("r1", ctypes.c_uint16), ("r2", ctypes.c_uint16), ("r3", ctypes.c_uint16), ("v", _Val)]


class DISPPARAMS(ctypes.Structure):
    _fields_ = [("rgvarg", ctypes.POINTER(VARIANT)), ("named", ctypes.POINTER(ctypes.c_int32)),
                ("cArgs", ctypes.c_uint), ("cNamed", ctypes.c_uint)]


class EXCEPINFO(ctypes.Structure):
    _fields_ = [("wCode", ctypes.c_uint16), ("wReserved", ctypes.c_uint16), ("source", ctypes.c_void_p), ("desc", ctypes.c_void_p),
                ("help", ctypes.c_void_p), ("helpctx", ctypes.c_uint32), ("pv", ctypes.c_void_p), ("fn", ctypes.c_void_p), ("scode", ctypes.c_int32)]


_lib = None


def _dlls():
    global _lib
    if _lib is None:
        if sys.platform != "win32":
            raise OSError("只有 Windows 有")
        ole, oleaut, acc, user = (ctypes.WinDLL(n) for n in ("ole32", "oleaut32", "oleacc", "user32"))
        oleaut.SysAllocStringLen.restype = ctypes.c_void_p
        oleaut.SysAllocStringLen.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
        oleaut.SysFreeString.argtypes = [ctypes.c_void_p]
        oleaut.SysStringLen.argtypes = [ctypes.c_void_p]
        oleaut.VariantClear.argtypes = [ctypes.POINTER(VARIANT)]
        ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ole.CoInitializeEx.restype = ctypes.c_long
        acc.AccessibleObjectFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        acc.AccessibleObjectFromWindow.restype = ctypes.c_long
        user.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
        user.FindWindowExW.restype = ctypes.c_void_p
        _lib = ole, oleaut, acc, user
    return _lib


def _method(ptr: int, index: int, *types):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])


def _bstr(s: str) -> int:
    raw = s.encode("utf-16-le")
    return _dlls()[1].SysAllocStringLen(ctypes.cast(ctypes.create_string_buffer(raw + b"\0\0"), ctypes.c_wchar_p), len(raw) // 2)


def _text(ptr) -> str:
    return ctypes.wstring_at(ptr, _dlls()[1].SysStringLen(ptr)) if ptr else ""


def _pack(value, v: VARIANT) -> None:
    if value is MISSING:
        v.vt, v.i4 = VT_ERROR, _MISSING
    elif value is None:
        v.vt = VT_EMPTY
    elif isinstance(value, bool):
        v.vt, v.i2 = VT_BOOL, -1 if value else 0
    elif isinstance(value, int):
        v.vt, v.i4 = VT_I4, value
    elif isinstance(value, float):
        v.vt, v.r8 = VT_R8, value
    elif isinstance(value, str):
        v.vt, v.ptr = VT_BSTR, _bstr(value)
    elif isinstance(value, Obj):
        _method(value._p, 1)(value._p)       # AddRef：VariantClear 会还回去
        v.vt, v.ptr = VT_DISPATCH, value._p
    else:
        raise TypeError(type(value))


def _unpack(v: VARIANT):
    if v.vt == VT_DISPATCH:
        return Obj(v.ptr) if v.ptr else None  # 引用归 Obj 管，不 VariantClear
    try:
        if v.vt == VT_BSTR:
            return _text(v.ptr)
        return {VT_I2: v.i2, VT_I4: v.i4, VT_R4: v.r4, VT_R8: v.r8, VT_DATE: v.r8, VT_CY: v.cy / 10000,
                VT_BOOL: bool(v.i2), 16: v.i4, 17: v.i4 & 0xFF, 18: v.i4 & 0xFFFF, 19: v.i4 & 0xFFFFFFFF, 20: v.i8, 22: v.i4}.get(v.vt)
    finally:
        _dlls()[1].VariantClear(ctypes.byref(v))


class Obj:
    """o.Name 取属性；o("Name", 参数…) 调方法或带参数的属性；o.put("Name", 值)。"""
    __slots__ = ("_p", "__weakref__")

    def __init__(self, ptr: int):
        object.__setattr__(self, "_p", ptr)

    def __del__(self):
        p = self._p
        if p:
            object.__setattr__(self, "_p", 0)
            _method(p, 2)(p)

    def _invoke(self, name: str, args, flags: int):
        ids, names = ctypes.c_int32(), (ctypes.c_wchar_p * 1)(name)
        hr = _method(self._p, 5, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_uint, ctypes.c_uint32, ctypes.POINTER(ctypes.c_int32))(
            self._p, ctypes.byref(IID_NULL), names, 1, 0x0804, ctypes.byref(ids))
        if hr < 0:
            raise ComError(hr, f"没有 {name}")
        argv = (VARIANT * max(1, len(args)))()
        for i, a in enumerate(reversed(args)):
            _pack(a, argv[i])
        dp = DISPPARAMS(argv, None, len(args), 0)
        if flags == _PUT:
            put = ctypes.c_int32(-3)
            dp.named, dp.cNamed = ctypes.pointer(put), 1
        res, exc = VARIANT(), EXCEPINFO()
        call = _method(self._p, 6, ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint16, ctypes.POINTER(DISPPARAMS),
                       ctypes.POINTER(VARIANT), ctypes.POINTER(EXCEPINFO), ctypes.c_void_p)
        try:
            hr = call(self._p, ids.value, ctypes.byref(IID_NULL), 0x0804, flags, ctypes.byref(dp),
                      None if flags == _PUT else ctypes.byref(res), ctypes.byref(exc), None)
        finally:
            for i in range(len(args)):
                _dlls()[1].VariantClear(ctypes.byref(argv[i]))
        if hr < 0:
            desc = _text(exc.desc)
            for p in (exc.source, exc.desc, exc.help):
                p and _dlls()[1].SysFreeString(p)
            raise ComError(exc.scode or hr, f"{name}：{desc.strip()[:80]}")
        return _unpack(res)

    def _retry(self, *a):
        end = time.monotonic() + 0.8
        while True:
            try:
                return self._invoke(*a)
            except ComError as e:
                if e.code not in _REJECTED or time.monotonic() > end:
                    raise
                time.sleep(0.06)

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._retry(name, (), _GET)

    def __call__(self, name: str, *args):
        return self._retry(name, args, _GET)

    def put(self, name: str, *args) -> None:
        self._retry(name, args, _PUT)


def _child(root: int, cls: str, depth: int = 0) -> Optional[int]:
    user = _dlls()[3]
    h = user.FindWindowExW(root, None, cls, None)
    if h or depth > 6:
        return h
    k = user.FindWindowExW(root, None, None, None)
    while k:
        h = _child(k, cls, depth + 1)
        if h:
            return h
        k = user.FindWindowExW(root, k, None, None)
    return None


def window_object(hwnd: int, cls: str) -> Optional[Obj]:
    """这个顶层窗口里、类名为 cls 的那块文档区交出来的对象（Word / Excel / PPT 的 Window）。"""
    child = _child(hwnd, cls)
    if not child:
        return None
    out = ctypes.c_void_p()
    if _dlls()[2].AccessibleObjectFromWindow(child, OBJID_NATIVEOM, ctypes.byref(IID_IDispatch), ctypes.byref(out)) < 0 or not out.value:
        return None
    return Obj(out.value)


def in_thread(job: Callable[[], object], timeout: float):
    """对象只能在取它的那个线程里用；对方卡住时不陪它等，超时抛 TimeoutError。"""
    box: List = []

    def run():
        ole = _dlls()[0]
        started = ole.CoInitializeEx(None, 2) >= 0
        try:
            box.append((True, job()))
        except BaseException as e:      # noqa: BLE001  带回调用方线程再抛
            box.append((False, e.with_traceback(None)))
        finally:
            if started:
                ole.CoUninitialize()

    t = threading.Thread(target=run, name="desktop-office", daemon=True)
    t.start()
    t.join(timeout)
    if not box:
        raise TimeoutError("软件没有回应")
    ok, value = box[0]
    if not ok:
        raise value
    return value


def front_window() -> int:
    user = _dlls()[3]
    user.GetForegroundWindow.restype = ctypes.c_void_p
    return user.GetForegroundWindow() or 0
