"""Windows：借剪贴板用一下，用完把他原来复制的（字、图片、文件、带格式的）原样放回去。只用系统自带的接口。"""
from __future__ import annotations

import ctypes
import time
from typing import List, Optional, Tuple

VP, UINT = ctypes.c_void_p, ctypes.c_uint
CF_UNICODETEXT = 13
_HANDLES = frozenset({2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E})      # 位图、图元文件这几种给的不是一块内存，搬不了；图片系统会另给一份能搬的（8 号）
_PRIVATE = ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")      # 告诉 Win+V：这份别记、别上传


def _dlls():
    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    for f, res, args in (
            (u.OpenClipboard, ctypes.c_int, [VP]), (u.CloseClipboard, ctypes.c_int, []), (u.EmptyClipboard, ctypes.c_int, []),
            (u.EnumClipboardFormats, UINT, [UINT]), (u.GetClipboardData, VP, [UINT]), (u.SetClipboardData, VP, [UINT, VP]),
            (u.GetClipboardSequenceNumber, UINT, []), (u.RegisterClipboardFormatW, UINT, [ctypes.c_wchar_p]), (u.DestroyWindow, ctypes.c_int, [VP]),
            (u.CreateWindowExW, VP, [UINT, ctypes.c_wchar_p, ctypes.c_wchar_p, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, VP, VP, VP, VP]),
            (k.GlobalAlloc, VP, [UINT, ctypes.c_size_t]), (k.GlobalLock, VP, [VP]), (k.GlobalUnlock, ctypes.c_int, [VP]),
            (k.GlobalSize, ctypes.c_size_t, [VP]), (k.GlobalFree, VP, [VP])):
        f.restype, f.argtypes = res, args
    return u, k


class WinClipboard:
    def __init__(self, dlls=None):
        self.u, self.k = dlls or _dlls()

    def _open(self, hwnd=None) -> None:
        for _ in range(40):      # 别的软件正开着它：等一下
            if self.u.OpenClipboard(hwnd):
                return
            time.sleep(0.02)
        raise OSError("剪贴板正被别的软件占着")

    def _bytes(self, kind: int) -> Optional[bytes]:
        h = self.u.GetClipboardData(kind)
        p = self.k.GlobalLock(h) if h else None
        if not p:
            return None
        try:
            return ctypes.string_at(p, self.k.GlobalSize(h))
        finally:
            self.k.GlobalUnlock(h)

    def _fill(self, items: List[Tuple[int, bytes]]) -> None:
        hwnd = self.u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)      # 清空以后要有个主人，不然放不上去
        try:
            self._open(hwnd)
            try:
                self.u.EmptyClipboard()
                for kind, data in items:
                    h = self.k.GlobalAlloc(0x0002, max(1, len(data)))      # 0x0002 = 剪贴板要的那种内存
                    p = self.k.GlobalLock(h) if h else None
                    if not p:
                        raise OSError("内存不够")
                    ctypes.memmove(p, data, len(data))
                    self.k.GlobalUnlock(h)
                    if not self.u.SetClipboardData(kind, h):
                        self.k.GlobalFree(h)
            finally:
                self.u.CloseClipboard()
        finally:
            self.u.DestroyWindow(hwnd)
        self.mine = self.u.GetClipboardSequenceNumber()

    def __enter__(self) -> "WinClipboard":
        self.kept: List[Tuple[int, bytes]] = []
        self.mine = None      # 还没动过它
        self._open()
        try:
            kind = self.u.EnumClipboardFormats(0)
            while kind:
                data = self._bytes(kind) if kind not in _HANDLES and not 0x200 <= kind < 0x400 else None
                if data is not None:
                    self.kept.append((kind, data))
                kind = self.u.EnumClipboardFormats(kind)
        finally:
            self.u.CloseClipboard()
        return self

    def __exit__(self, *_exc) -> None:
        if self.mine is not None and self.u.GetClipboardSequenceNumber() == self.mine:      # 中途他自己又复制了别的就不动
            self._fill(self.kept)

    def put(self, text: str) -> bool:
        data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\0\0"
        self._fill([(CF_UNICODETEXT, data)] + [(self.u.RegisterClipboardFormatW(n), b"\0\0\0\0") for n in _PRIVATE])
        return True

    def mark(self) -> None:
        self.was = self.u.GetClipboardSequenceNumber()

    def got(self, most_s: float) -> Optional[str]:
        end = time.monotonic() + most_s
        while self.u.GetClipboardSequenceNumber() == self.was:
            if time.monotonic() >= end:
                return None
            time.sleep(0.02)
        time.sleep(0.03)      # 先清空、再放上来，中间差一小会儿
        self._open()
        try:
            data = self._bytes(CF_UNICODETEXT)
            self.mine = self.u.GetClipboardSequenceNumber()
        finally:
            self.u.CloseClipboard()
        return (data or b"").decode("utf-16-le", "replace").split("\0")[0]
