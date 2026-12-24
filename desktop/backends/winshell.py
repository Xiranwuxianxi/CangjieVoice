"""Windows 文件夹窗口：在哪、选中了什么（ctypes 直接问资源管理器，几毫秒；原来开一个 PowerShell 要一秒多）。

Windows 11 的一个窗口里能有好几个标签，每个标签都报同一个窗口：只认眼前那一个，别拿后面标签里选中的去删。
任何系统上都能导入；不在 Windows 上、问不出来都返回 None。
"""
from __future__ import annotations

import ctypes
import os
import threading
from typing import List, Optional, Tuple

from .wincom import GUID, HRESULT_T, IS_WINDOWS, VARIANT, VP, check, failed, release, variant_i4, vcall

CLSID_ShellWindows = "9BA05972-F6A8-11CF-A442-00A0C90A8F39"
IID_IShellWindows = "85CB6900-4D95-11CF-960C-0080C7F4EE85"
IID_IServiceProvider = "6D5140C1-7436-11CE-8034-00AA006009FA"
SID_STopLevelBrowser = "4C96BE40-915C-11CF-99D3-00AA004AE837"
IID_IShellBrowser = "000214E2-0000-0000-C000-000000000046"
IID_IFolderView = "CDE725B0-CCC9-4519-917E-325D72FAB4CE"
IID_IPersistFolder2 = "1AC3D9F0-175C-11D1-95BE-00609797EA4F"
IID_IShellItemArray = "B63EA76D-1F85-456F-A19C-48159EFA858B"
SIGDN_FILESYSPATH = 0x80058000
DESKTOP_CLASSES = ("Progman", "WorkerW")


def active_tab(tabs: List[Tuple[int, dict]], top: int, shown: int) -> Optional[dict]:
    """同一个窗口的几个标签里，眼前的是哪个。tabs = [(标签自己的窗口, 内容)]；shown = 最上面那个标签的窗口，没有标签的旧系统是 0。
    分不清就是 None：宁可说不知道，也不动别的标签里的东西。"""
    hit = [d for h, d in tabs if h == shown] if shown else [d for _, d in tabs]
    return dict(hit[0], hwnd=top) if len(hit) == 1 else None


class _Shell:
    """一次询问；要在同一个线程里从头用到尾。"""

    def __init__(self):
        self.ole, self.sh, self.u = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32"), ctypes.WinDLL("user32")
        self.ole.CoInitializeEx.argtypes, self.ole.CoInitializeEx.restype = [VP, ctypes.c_ulong], HRESULT_T
        self.ole.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), VP, ctypes.c_ulong, ctypes.POINTER(GUID), ctypes.POINTER(VP)]
        self.ole.CoCreateInstance.restype = HRESULT_T
        self.ole.CoTaskMemFree.argtypes, self.ole.CoTaskMemFree.restype = [VP], None
        self.sh.SHGetNameFromIDList.argtypes, self.sh.SHGetNameFromIDList.restype = [VP, ctypes.c_uint, ctypes.POINTER(VP)], HRESULT_T
        self.u.GetAncestor.argtypes, self.u.GetAncestor.restype = [VP, ctypes.c_uint], VP
        self.u.FindWindowExW.argtypes, self.u.FindWindowExW.restype = [VP, VP, ctypes.c_wchar_p, ctypes.c_wchar_p], VP
        self.keep: List[VP] = []
        self.ole.CoInitializeEx(None, 2)
        self.wins = VP()
        check(self.ole.CoCreateInstance(ctypes.byref(GUID.parse(CLSID_ShellWindows)), None, 0x17,
                                        ctypes.byref(GUID.parse(IID_IShellWindows)), ctypes.byref(self.wins)), "ShellWindows")
        self.keep.append(self.wins)

    def close(self) -> None:
        for p in reversed(self.keep):
            release(p)
        self.keep = []
        self.ole.CoUninitialize()

    def _out(self, ptr, index: int, types=(), *args) -> VP:
        """调一个“最后一个参数是返回的接口”的方法；没给就是空指针。"""
        out = VP()
        if failed(vcall(ptr, index, HRESULT_T, [*types, ctypes.POINTER(VP)], *args, ctypes.byref(out))):
            return VP()
        if out.value:
            self.keep.append(out)
        return out

    def _ask(self, ptr, iid: str) -> VP:
        return self._out(ptr, 0, [ctypes.POINTER(GUID)], ctypes.byref(GUID.parse(iid)))

    def _text(self, out: VP) -> str:
        try:
            return ctypes.wstring_at(out.value) if out.value else ""
        finally:
            self.ole.CoTaskMemFree(out)

    def _path(self, item) -> str:
        out = VP()
        return "" if failed(vcall(item, 5, HRESULT_T, [ctypes.c_uint, ctypes.POINTER(VP)], SIGDN_FILESYSPATH, ctypes.byref(out))) else self._text(out)

    def look(self, disp) -> Optional[Tuple[int, dict]]:
        """一个标签（或桌面）→ (它自己的窗口, {title, path, selected})；不是磁盘上的文件夹返回 None。"""
        sp = self._ask(disp, IID_IServiceProvider)
        browser = self._out(sp, 3, [ctypes.POINTER(GUID)] * 2, ctypes.byref(GUID.parse(SID_STopLevelBrowser)),
                            ctypes.byref(GUID.parse(IID_IShellBrowser))) if sp.value else VP()
        view = self._out(browser, 15) if browser.value else VP()
        folder = self._ask(view, IID_IFolderView) if view.value else VP()
        where = self._out(folder, 5, [ctypes.POINTER(GUID)], ctypes.byref(GUID.parse(IID_IPersistFolder2))) if folder.value else VP()
        if not where.value:
            return None
        pidl, name = VP(), VP()
        if failed(vcall(where, 5, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(pidl))) or not pidl.value:
            return None
        try:
            path = "" if failed(self.sh.SHGetNameFromIDList(pidl, SIGDN_FILESYSPATH, ctypes.byref(name))) else self._text(name)
        finally:
            self.ole.CoTaskMemFree(pidl)
        if not path:
            return None
        hwnd, n, picked = VP(), ctypes.c_ulong(), []
        vcall(browser, 3, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(hwnd))
        items = self._out(folder, 8, [ctypes.c_uint, ctypes.POINTER(GUID)], 0x80000001, ctypes.byref(GUID.parse(IID_IShellItemArray)))     # 选中的，按显示的次序
        if items.value and not failed(vcall(items, 7, HRESULT_T, [ctypes.POINTER(ctypes.c_ulong)], ctypes.byref(n))):
            for i in range(min(n.value, 2000)):
                item = self._out(items, 8, [ctypes.c_ulong], i)
                picked.append(self._path(item) if item.value else "")
        return int(hwnd.value or 0), {"title": os.path.basename(path.rstrip("\\/")) or path, "path": path, "selected": [p for p in picked if p]}

    def folders(self) -> List[dict]:
        n, by_top = ctypes.c_long(), {}
        check(vcall(self.wins, 7, HRESULT_T, [ctypes.POINTER(ctypes.c_long)], ctypes.byref(n)), "数窗口")
        for i in range(n.value):
            disp = self._out(self.wins, 8, [VARIANT], variant_i4(i))
            got = self.look(disp) if disp.value else None
            if got and got[0]:
                by_top.setdefault(int(self.u.GetAncestor(got[0], 2) or got[0]), []).append(got)
        rows = [active_tab(tabs, top, int(self.u.FindWindowExW(top, None, "ShellTabWindowClass", None) or 0)) for top, tabs in by_top.items()]
        return [r for r in rows if r]

    def desktop(self) -> Optional[dict]:
        where, root, hwnd, disp = variant_i4(0), VARIANT(), ctypes.c_long(), VP()
        hr = vcall(self.wins, 15, HRESULT_T, [ctypes.POINTER(VARIANT), ctypes.POINTER(VARIANT), ctypes.c_int, ctypes.POINTER(ctypes.c_long), ctypes.c_int, ctypes.POINTER(VP)],
                   ctypes.byref(where), ctypes.byref(root), 8, ctypes.byref(hwnd), 1, ctypes.byref(disp))      # 8 = 桌面，1 = 要能问话的对象
        if failed(hr) or not disp.value:
            return None
        self.keep.append(disp)
        got = self.look(disp)
        return got[1] if got else None


def _within(fn, wait: float):
    """放到单独的线程里问：资源管理器卡住时，最多等这么久。"""
    box: dict = {}

    def work():
        try:
            sh = _Shell()
            try:
                box["got"] = fn(sh)
            finally:
                sh.close()
        except Exception as e:  # noqa: BLE001 问不出来就是不知道
            box["error"] = e
    t = threading.Thread(target=work, daemon=True, name="winshell")
    t.start()
    t.join(wait)
    if "error" in box:
        print(f"看文件夹窗口失败：{type(box['error']).__name__}: {box['error']}", flush=True)
    return box.get("got")


def folders(wait: float = 2.0) -> Optional[List[dict]]:
    """开着的文件夹窗口 [{title, path, selected, hwnd}]，有标签的只给眼前那个标签；问不出来返回 None。"""
    return _within(lambda sh: sh.folders(), wait) if IS_WINDOWS else None


def front(wait: float = 2.0) -> Optional[dict]:
    """最前面的文件夹窗口（或者桌面）；最前面不是它们、问不出来都返回 None。"""
    if not IS_WINDOWS:
        return None
    u, name = ctypes.WinDLL("user32"), ctypes.create_unicode_buffer(64)
    u.GetForegroundWindow.restype = VP
    top = u.GetForegroundWindow() or 0
    u.GetClassNameW(VP(top), name, 64)
    if name.value in DESKTOP_CLASSES:
        return _within(lambda sh: sh.desktop(), wait)
    if name.value not in ("CabinetWClass", "ExploreWClass"):
        return None
    return next((d for d in folders(wait) or [] if d["hwnd"] == top), None)
