"""Win32 COM 小工具 + GDI+ JPEG 编码（只用 ctypes 与系统自带 DLL，不引入第三方依赖）。

- GUID / VARIANT 结构、按 vtable 下标调用 COM 方法的 vcall()、release()
- GdiPlus.encode_jpeg(rgb, quality)：GdipCreateBitmapFromScan0 → GdipSaveImageToStream（内存 IStream）→ bytes

模块在任何系统上都能安全导入；DLL 只在 Windows 上、首次使用时加载。
"""
from __future__ import annotations

import ctypes
import sys
import threading
import uuid
from typing import Optional

import numpy as np

IS_WINDOWS = sys.platform == "win32"
VP = ctypes.c_void_p
HRESULT_T = ctypes.c_long  # 手动检查返回值，避免依赖仅 Windows 才有的 ctypes.HRESULT


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s: str) -> "GUID":
        return cls.from_buffer_copy(uuid.UUID(s).bytes_le)


class _VARIANT_U(ctypes.Union):
    _fields_ = [("lVal", ctypes.c_long), ("boolVal", ctypes.c_short), ("ptr", ctypes.c_void_p),
                ("_pad", ctypes.c_ubyte * (2 * ctypes.sizeof(ctypes.c_void_p)))]


class VARIANT(ctypes.Structure):
    """x64 上 24 字节、x86 上 16 字节，与 oaidl.h 一致。"""
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("u", _VARIANT_U)]


VT_I4, VT_BOOL = 3, 11


def variant_i4(v: int) -> VARIANT:
    var = VARIANT()
    var.vt = VT_I4
    var.u.lVal = int(v)
    return var


def variant_bool(v: bool) -> VARIANT:
    var = VARIANT()
    var.vt = VT_BOOL
    var.u.boolVal = -1 if v else 0
    return var


def failed(hr: int) -> bool:
    return (hr & 0xFFFFFFFF) >= 0x80000000


_PROTOS: dict = {}
_FUNCS: dict = {}
_PPVP = ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))


def _proto(restype, argtypes):
    key = (restype, tuple(argtypes))
    p = _PROTOS.get(key)
    if p is None:
        p = _PROTOS[key] = ctypes.WINFUNCTYPE(restype, VP, *argtypes)
    return p


def vcall(ptr, index: int, restype, argtypes, *args):
    """按 vtable 下标调用 COM 方法：ptr 是接口指针（int 或 c_void_p）。函数原型与函数对象都缓存，
    UIA 一次要读几百个属性，省掉每次新建 WINFUNCTYPE 的 Python 开销。"""
    p = ptr.value if isinstance(ptr, ctypes.c_void_p) else ptr
    if not p:
        raise OSError("空 COM 指针")
    addr = ctypes.cast(ctypes.c_void_p(p), _PPVP)[0][index]
    key = (addr, restype, tuple(argtypes))
    fn = _FUNCS.get(key)
    if fn is None:
        if len(_FUNCS) > 512:
            _FUNCS.clear()
        fn = _FUNCS[key] = _proto(restype, argtypes)(addr)
    return fn(p, *args)


def check(hr: int, what: str) -> None:
    if failed(hr):
        raise OSError(f"{what} 失败（HRESULT 0x{hr & 0xFFFFFFFF:08X}）")


def release(ptr) -> None:
    p = ptr.value if isinstance(ptr, ctypes.c_void_p) else ptr
    if p:
        try:
            vcall(p, 2, ctypes.c_ulong, [])
        except OSError:
            pass


# ---------------------------------------------------------------- GDI+ JPEG

CLSID_JPEG = "557CF401-1A04-11D3-9A73-0000F81EF32E"
ENCODER_QUALITY = "1D5BE4B5-FA4A-452D-9CDD-5DB35105E7EB"
PIXEL_FORMAT_24BPP_RGB = 0x00021808  # 内存布局 BGR，行跨度需 4 字节对齐
ENCODER_PARAM_TYPE_LONG = 4
STREAM_SEEK_END = 2


class _StartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", ctypes.c_int), ("SuppressExternalCodecs", ctypes.c_int)]


class _EncoderParameter(ctypes.Structure):
    _fields_ = [("Guid", GUID), ("NumberOfValues", ctypes.c_ulong), ("Type", ctypes.c_ulong), ("Value", ctypes.c_void_p)]


class _EncoderParameters(ctypes.Structure):
    _fields_ = [("Count", ctypes.c_uint), ("Parameter", _EncoderParameter * 1)]


class GdiPlus:
    def __init__(self):
        if not IS_WINDOWS:
            raise OSError("GDI+ 只在 Windows 上可用")
        self.gp = ctypes.WinDLL("gdiplus")
        self.ole = ctypes.WinDLL("ole32")
        self.k = ctypes.WinDLL("kernel32")
        gp, ole, k = self.gp, self.ole, self.k
        gp.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(_StartupInput), VP]
        gp.GdiplusStartup.restype = ctypes.c_int
        gp.GdipCreateBitmapFromScan0.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, VP,
                                                 ctypes.POINTER(VP)]
        gp.GdipCreateBitmapFromScan0.restype = ctypes.c_int
        gp.GdipSaveImageToStream.argtypes = [VP, VP, ctypes.POINTER(GUID), ctypes.POINTER(_EncoderParameters)]
        gp.GdipSaveImageToStream.restype = ctypes.c_int
        gp.GdipDisposeImage.argtypes = [VP]
        gp.GdipDisposeImage.restype = ctypes.c_int
        ole.CreateStreamOnHGlobal.argtypes = [VP, ctypes.c_int, ctypes.POINTER(VP)]
        ole.CreateStreamOnHGlobal.restype = HRESULT_T
        ole.GetHGlobalFromStream.argtypes = [VP, ctypes.POINTER(VP)]
        ole.GetHGlobalFromStream.restype = HRESULT_T
        k.GlobalLock.argtypes, k.GlobalLock.restype = [VP], VP
        k.GlobalUnlock.argtypes, k.GlobalUnlock.restype = [VP], ctypes.c_int
        self._token = ctypes.c_size_t(0)
        st = gp.GdiplusStartup(ctypes.byref(self._token), ctypes.byref(_StartupInput(1, None, 0, 0)), None)
        if st != 0:
            raise OSError(f"GdiplusStartup 失败（状态 {st}）")
        self._clsid = GUID.parse(CLSID_JPEG)
        self._quality_guid = GUID.parse(ENCODER_QUALITY)
        self._lock = threading.Lock()

    def encode_jpeg(self, rgb: np.ndarray, quality: int = 80) -> bytes:
        arr = np.asarray(rgb, dtype=np.uint8)
        if arr.ndim != 3 or arr.shape[2] < 3:
            raise ValueError("需要 H×W×3 的 RGB 数组")
        h, w = arr.shape[:2]
        stride = (w * 3 + 3) & ~3
        buf = np.zeros((h, stride), dtype=np.uint8)
        buf[:, :w * 3] = arr[..., 2::-1].reshape(h, w * 3)  # RGB → BGR
        q = ctypes.c_ulong(int(quality))
        params = _EncoderParameters(1)
        params.Parameter[0] = _EncoderParameter(self._quality_guid, 1, ENCODER_PARAM_TYPE_LONG,
                                                ctypes.cast(ctypes.byref(q), ctypes.c_void_p))
        with self._lock:
            bmp, stream = VP(), VP()
            st = self.gp.GdipCreateBitmapFromScan0(w, h, stride, PIXEL_FORMAT_24BPP_RGB,
                                                   buf.ctypes.data_as(VP), ctypes.byref(bmp))
            if st != 0:
                raise OSError(f"GdipCreateBitmapFromScan0 失败（状态 {st}）")
            try:
                check(self.ole.CreateStreamOnHGlobal(None, 1, ctypes.byref(stream)), "CreateStreamOnHGlobal")
                st = self.gp.GdipSaveImageToStream(bmp, stream, ctypes.byref(self._clsid), ctypes.byref(params))
                if st != 0:
                    raise OSError(f"GdipSaveImageToStream 失败（状态 {st}）")
                size = ctypes.c_ulonglong(0)
                check(vcall(stream, 5, HRESULT_T, [ctypes.c_longlong, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulonglong)],
                            0, STREAM_SEEK_END, ctypes.byref(size)), "IStream::Seek")
                hglobal = VP()
                check(self.ole.GetHGlobalFromStream(stream, ctypes.byref(hglobal)), "GetHGlobalFromStream")
                ptr = self.k.GlobalLock(hglobal)
                if not ptr:
                    raise OSError("GlobalLock 失败")
                try:
                    data = ctypes.string_at(ptr, size.value)
                finally:
                    self.k.GlobalUnlock(hglobal)
            finally:
                release(stream)
                self.gp.GdipDisposeImage(bmp)
        if not data.startswith(b"\xff\xd8"):
            raise OSError("GDI+ 输出不是 JPEG")
        return data


_GDIPLUS: Optional[GdiPlus] = None
_GDIPLUS_LOCK = threading.Lock()


def gdiplus() -> GdiPlus:
    global _GDIPLUS
    with _GDIPLUS_LOCK:
        if _GDIPLUS is None:
            _GDIPLUS = GdiPlus()
        return _GDIPLUS
