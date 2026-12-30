"""Windows 的回收站：先问系统“删了还在不在”，再删；会永久没掉的，没他点头一律拦下。

老办法（SHFileOperation）在 U 盘、网络盘、设成“直接删除”的盘上，还有比回收站上限更大的文件，都是不吭声直接删没。
这里用 IFileOperation：动每一个之前系统会来说一声它进不进回收站，不进的当场叫停。只有“单个文件太大”它不说，自己比上限。
任何系统上都能导入，只在 Windows 上能用。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import threading
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from .wincom import GUID, HRESULT_T, VP, check, failed, release, vcall

CLSID_FileOperation = "3AD05575-8857-4850-9277-11B85BDB8E09"
IID_IFileOperation = "947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8"
IID_ISink = "04B0F1A7-9490-44BC-96E1-4296A31252E2"
IID_IUnknown = "00000000-0000-0000-C000-000000000046"
IID_IShellItem = "43826D1E-E718-42EE-BC55-A1E261C37BFE"
FLAGS = 0x0040 | 0x0010 | 0x0004 | 0x0400 | 0x00080000      # 可以撤销、不弹窗、进回收站
TO_BIN = 0x80                                               # 系统说：这个进得了回收站
E_ABORT, E_NOINTERFACE = -2147467260, -2147467262
U = ctypes.c_ulong
VOLUMES = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
BIN, GONE, KEPT, LEFT = "进了回收站", "直接没了", "进不了回收站，没删", "没删成"


class _Sink:
    """一个文件一个：删它之前、之后系统会来说一声。allow(进得了回收站) 返回 False 就叫停。"""
    _table = None      # 函数表大家共用；是谁，看 this

    def __init__(self, allow: Callable[[bool], bool]):
        self.allow, self.stopped, self.new, self.hr = allow, False, None, None
        self.obj = (VP * 1)(ctypes.addressof(self.table()))
        self.me = ctypes.addressof(self.obj)
        _LIVE[self.me] = self

    @classmethod
    def table(cls):
        if cls._table is None:
            F = lambda *a: ctypes.WINFUNCTYPE(HRESULT_T, VP, *a)      # noqa: E731
            quiet = lambda *a: F(*a)(lambda *_: 0)      # noqa: E731
            ours = {bytes(GUID.parse(x)) for x in (IID_IUnknown, IID_ISink)}

            def query(this, iid, out):
                if ctypes.string_at(iid, 16) not in ours:
                    out[0] = None
                    return E_NOINTERFACE
                out[0] = this
                return 0

            def before(this, flags, _item):
                s = _LIVE.get(this)
                if s is not None and s.allow(bool(flags & TO_BIN)):
                    return 0
                if s is not None:
                    s.stopped = True
                return E_ABORT

            def after(this, _flags, _item, hr, new):
                s = _LIVE.get(this)
                if s is not None and s.new is None:      # 文件夹里面的也会来说，只要头一个：它自己
                    s.new, s.hr = bool(new), hr
                return 0
            count = ctypes.WINFUNCTYPE(U, VP)(lambda _: 1)
            cls._calls = [F(VP, ctypes.POINTER(VP))(query), count, count, quiet(), quiet(HRESULT_T), quiet(U, VP, VP), quiet(U, VP, VP, HRESULT_T, VP),
                          quiet(U, VP, VP, VP), quiet(U, VP, VP, VP, HRESULT_T, VP), quiet(U, VP, VP, VP), quiet(U, VP, VP, VP, HRESULT_T, VP),
                          F(U, VP)(before), F(U, VP, HRESULT_T, VP)(after), quiet(U, VP, VP), quiet(U, VP, VP, VP, U, HRESULT_T, VP), quiet(ctypes.c_uint, ctypes.c_uint), quiet(), quiet(), quiet()]
            cls._table = (VP * len(cls._calls))(*[ctypes.cast(f, VP).value for f in cls._calls])
        return cls._table


_LIVE: dict = {}


def _in_thread(job: Callable[[], list]) -> list:
    """放在自己的线程里做：调用的线程多半已经按别的方式用着 COM。"""
    box: dict = {}

    def work():
        ole = ctypes.WinDLL("ole32")
        ole.CoInitializeEx.argtypes, ole.CoInitializeEx.restype = [VP, U], HRESULT_T
        ole.CoInitializeEx(None, 2)
        try:
            box["got"] = job()
        except Exception as e:  # noqa: BLE001 带回去再抛
            box["error"] = e
        finally:
            ole.CoUninitialize()
    t = threading.Thread(target=work, name="winbin", daemon=True)
    t.start()
    t.join()
    if "error" in box:
        e = box["error"]
        raise e if isinstance(e, OSError) else OSError(f"没删掉：{type(e).__name__}")
    return box["got"]


def _delete(paths: Sequence[Path], allow: Callable[[bool], bool]) -> List[_Sink]:
    ole, sh = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
    ole.CoCreateInstance.argtypes, ole.CoCreateInstance.restype = [ctypes.POINTER(GUID), VP, U, ctypes.POINTER(GUID), ctypes.POINTER(VP)], HRESULT_T
    sh.SHCreateItemFromParsingName.argtypes, sh.SHCreateItemFromParsingName.restype = [ctypes.c_wchar_p, VP, ctypes.POINTER(GUID), ctypes.POINTER(VP)], HRESULT_T
    op, items, sinks = VP(), [], [_Sink(allow) for _ in paths]
    try:
        check(ole.CoCreateInstance(ctypes.byref(GUID.parse(CLSID_FileOperation)), None, 0x17, ctypes.byref(GUID.parse(IID_IFileOperation)), ctypes.byref(op)), "FileOperation")
        check(vcall(op, 5, HRESULT_T, [U], FLAGS), "SetOperationFlags")
        for p, s in zip(paths, sinks):
            item = VP()
            if failed(sh.SHCreateItemFromParsingName(str(p), None, ctypes.byref(GUID.parse(IID_IShellItem)), ctypes.byref(item))):
                continue      # 已经不在了，或者看不到：当没删成
            items.append(item)
            check(vcall(op, 18, HRESULT_T, [VP, VP], item, VP(s.me)), "DeleteItem")
        if items:
            vcall(op, 21, HRESULT_T, [])      # 有一个没成也返回失败：成没成看各自的
        return sinks
    finally:
        for x in (*items, op):
            release(x)
        for s in sinks:
            _LIVE.pop(s.me, None)


def takes(p: Path) -> bool:
    """这个删了进不进回收站（只问，不删）。单个文件太大的看不出来，另比 room。"""
    seen: List[bool] = []

    def ask(to_bin: bool) -> bool:
        seen.append(to_bin)
        return False
    _in_thread(lambda: _delete([p], ask))
    if not seen:
        raise OSError("系统没说删了进不进回收站")
    return seen[0]


def remove(paths: Sequence[Path], sure: bool = False) -> List[str]:
    """删 → 每个的下落：BIN / GONE / KEPT / LEFT。sure：他知道找不回来、点过头了；没点头的，进不了回收站就不删。"""
    out = []
    for p, s in zip(paths, _in_thread(lambda: _delete(paths, lambda to_bin: sure or to_bin))):
        out.append((KEPT if s.stopped else LEFT) if os.path.lexists(p) else BIN if s.new else GONE)
    return out


def room(p: Path) -> Optional[int]:
    """这个盘的回收站最多放多大（字节）；比它大的文件一删就没。问不出来返回 None。"""
    import winreg
    k = ctypes.WinDLL("kernel32")
    root, name = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(60)
    if not k.GetVolumePathNameW(str(p), root, 300) or not k.GetVolumeNameForVolumeMountPointW(root, name, 60):
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, VOLUMES + "\\" + name.value[10:-1]) as h:
            return int(winreg.QueryValueEx(h, "MaxCapacity")[0]) << 20
    except OSError:      # 这个盘上还没删过东西：系统头一回用时按这个数定（头 40 G 的一成，往后的半成）
        total = shutil.disk_usage(root.value).total
        return int(min(total, 40 << 30) * 0.1 + max(0, total - (40 << 30)) * 0.05)
