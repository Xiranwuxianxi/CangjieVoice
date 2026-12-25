"""Windows 后端：只用 ctypes 调 Win32 API。

- 前台窗口：GetForegroundWindow / GetWindowTextW / 进程名（psutil，缺失时 QueryFullProcessImageNameW）
- 截屏：GDI BitBlt 直接写进复用的 32 bit DIB Section（同尺寸不再每次 Create/Delete）→ RGB；
  不再预先编码全分辨率 PNG（ScreenFrame.png 为空，需要时 ensure_png() 或由规划器对缩小图编码）。
  进程开启 Per-Monitor DPI 感知，坐标为物理像素
- drive 模式：SendInput（鼠标绝对坐标、虚拟键、KEYEVENTF_UNICODE 输入任意文字）；
  click/double/focus 把“移动 + 按下/抬起”合成一次原子 SendInput；cursor_glide_ms>0 时先平滑微步滑动
- background 模式：PostMessageW 投递到坐标下的窗口 / 前台窗口的焦点控件，不抢焦点；显式拒绝带修饰键的组合键
  （PostMessage 无法可靠模拟修饰键状态），也不支持 move/drag
- 急停：后台线程轮询 GetAsyncKeyState(VK_ESCAPE)，0.6 秒内连按两次 Esc 即急停
- 元素表：枚举前台窗口的 Win32 子控件（Edit/Button/ComboBox…），ES_PASSWORD 标为敏感；
  Chromium/Electron/UWP 等自绘界面没有子控件句柄时，改用 UI Automation（uia.py，后台线程限时 350ms，
  截屏开始时就预取，与 BitBlt 并行）补齐；UIA 不可用或超时则静默回退空表

模块在任何系统上都能安全导入：Win32 句柄只在 Windows 上、首次使用时加载。
"""
from __future__ import annotations

import contextlib
import ctypes
import ntpath
import os
import re
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

from .. import apps, codebox, sites, window_words
from ..scene import MAX_TABS, MAX_WINDOWS, Scene, TabInfo, WindowInfo
from ..protocol import ActionCommand, ElementTable, Platform, ScreenFrame, UIElement
from . import winapps
from .winclip import WinClipboard
from .base import BackendUnavailable, DesktopBackend, DoubleTapDetector, EscWatch, encode_png_rgb, has_modifier, stroke, thin  # noqa: F401
from .uia import DEFAULT_TIMEOUT as UIA_TIMEOUT, MAX_ELEMENTS as UIA_MAX_ELEMENTS, UIAFinder, records_to_elements
from .uia import drop_occluded, occlusion_suspects, visible_point  # noqa: F401

IS_WINDOWS = sys.platform == "win32"

# ---------------------------------------------------------------- 常量
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSEEVENTF_MOVE, MOUSEEVENTF_ABSOLUTE = 0x1, 0x8000
MOUSE_BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x800, 0x1000
WHEEL_DELTA = 120
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x100, 0x101, 0x102
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x20A, 0x20E
WM_BUTTONS = {"left": (0x201, 0x202, 0x203, 0x1), "right": (0x204, 0x205, 0x206, 0x2), "middle": (0x207, 0x208, 0x209, 0x10)}
VK_ESCAPE = 0x1B
SRCCOPY, CAPTUREBLT, DIB_RGB_COLORS = 0x00CC0020, 0x40000000, 0
GWL_STYLE = -16
WS_CAPTION = 0x00C00000
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
WM_CLOSE = 0x0010
SW_MINIMIZE, SW_MAXIMIZE = 6, 3
AROUND_BUDGET = 0.35   # 读任务栏和旁边窗口最多花多久（秒）
AROUND_MAX = 40        # 每个窗口最多收多少个控件
ES_MULTILINE, ES_PASSWORD = 0x4, 0x20
GA_ROOT, SW_RESTORE, ASFW_ANY = 2, 9, 0xFFFFFFFF
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0001, 0x0002, 0x0010, 0x0040
OCCLUSION_TIMEOUT = 0.2  # 元素表遮挡过滤（最多 24 个可疑元素）的总上限
HIT_TEST_TIMEOUT = 0.25  # 点 #N 前的 UIA 命中测试单次上限；超时按原点点击，不拖慢操作
CLICK_EDGE_INSET = 2   # 点控件时离边框至少这么多物理像素，避免点在 1px 描边/相邻控件上
SHELL_CLASSES = {"progman", "workerw", "shell_traywnd", "shell_secondarytraywnd"}
SELF_TITLES = {"cangjievoice", "agentvoice"}  # 自己的悬浮窗（含改名前编译的旧版），绝不当成操作目标


def _is_self_title(title: str) -> bool:
    return (title or "").strip().casefold() in SELF_TITLES
APP_TARGET_EXTENSIONS = {".exe", ".lnk", ".cmd", ".bat"}
ORB_MARGIN = 48        # 系统留的黑块比悬浮球大一圈（实测每边 40）
OPEN_FOCUS_TIMEOUT, OPEN_FOCUS_INTERVAL = 1.2, 0.08

VK: Dict[str, int] = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "cmd": 0x11,
    "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "=": 0xBB, "+": 0xBB, "-": 0xBD, ",": 0xBC, ".": 0xBE, "/": 0xBF, ";": 0xBA, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE, "capslock": 0x14, "printscreen": 0x2C,
    "menu": 0x5D, "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF, "medianext": 0xB0, "mediaprev": 0xB1, "playpause": 0xB3,
}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3}
TYPE_FOCUS_DELAY = 0.065  # 点输入框后等焦点落稳再打字（现代浏览器 / Electron 输入框 15ms 来不及，会丢首字）
APP_ALIASES = {"记事本": "notepad", "计算器": "calc", "画图": "mspaint", "资源管理器": "explorer",
               "文件管理器": "explorer", "任务管理器": "taskmgr", "命令提示符": "cmd", "设置": "ms-settings:"}


def vk_for(key: str) -> int:
    k = key.lower()
    if k in VK:
        return VK[k]
    if len(k) == 1 and (k.isascii() and k.isalnum()):
        return ord(k.upper())
    if k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 24:
        return 0x70 + int(k[1:]) - 1
    raise ValueError(f"Windows 不认识的按键：{key}")


def key_sequence(keys) -> List[Tuple[int, int]]:
    """组合键 → [(vk, flags)]：依次按下，再逆序抬起。"""
    vks = [vk_for(k) for k in keys]
    down = [(v, KEYEVENTF_EXTENDEDKEY if v in EXTENDED else 0) for v in vks]
    up = [(v, f | KEYEVENTF_KEYUP) for v, f in reversed(down)]
    return down + up


def utf16_units(text: str) -> List[int]:
    data = text.encode("utf-16-le")
    return [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]


def make_lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def wheel_wparam(notches: int) -> int:
    return ((notches * WHEEL_DELTA) & 0xFFFF) << 16


def absolute_coords(x: int, y: int, width: int, height: int) -> Tuple[int, int]:
    return (int(round(x * 65535 / max(1, width - 1))), int(round(y * 65535 / max(1, height - 1))))


GLIDE_STEP_MS = 4.0


def glide_points(start: Tuple[int, int], end: Tuple[int, int], glide_ms: float,
                 step_ms: float = GLIDE_STEP_MS) -> List[Tuple[int, int]]:
    """平滑滑动的中间点（不含起点、含终点），ease-in-out；glide_ms<=0 或起终点相同时只返回终点。"""
    if glide_ms <= 0 or tuple(start) == tuple(end):
        return [tuple(end)]
    n = max(1, int(round(glide_ms / max(step_ms, 1.0))))
    pts = []
    for i in range(1, n + 1):
        t = i / n
        e = t * t * (3 - 2 * t)
        pts.append((int(round(start[0] + (end[0] - start[0]) * e)), int(round(start[1] + (end[1] - start[1]) * e))))
    pts[-1] = tuple(end)
    return pts


def clamp_point(x: int, y: int, bounds: Optional[Tuple[int, int, int, int]] = None,
                screen: Optional[Tuple[int, int]] = None, inset: int = CLICK_EDGE_INSET) -> Tuple[int, int]:
    """把点击坐标钳到目标控件可见区域内（离边框 inset 像素，控件太小就取中心），再钳到物理屏幕 [0, w-1]×[0, h-1]。"""
    x, y = int(round(x)), int(round(y))
    if bounds is not None:
        bx, by, bw, bh = (int(v) for v in bounds)
        if bw > 0 and bh > 0:
            if screen is not None:  # 先求控件与屏幕的可见交集
                sw, sh = screen
                x0, y0, x1, y1 = max(bx, 0), max(by, 0), min(bx + bw, sw), min(by + bh, sh)
                if x1 > x0 and y1 > y0:
                    bx, by, bw, bh = x0, y0, x1 - x0, y1 - y0
            ix = min(inset, max(0, (bw - 1) // 2))
            iy = min(inset, max(0, (bh - 1) // 2))
            x = min(max(x, bx + ix), bx + bw - 1 - ix)
            y = min(max(y, by + iy), by + bh - 1 - iy)
    if screen is not None:
        sw, sh = screen
        x = min(max(x, 0), max(0, sw - 1))
        y = min(max(y, 0), max(0, sh - 1))
    return x, y


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


# ---------------------------------------------------------------- ctypes 结构
ULONG_PTR = ctypes.c_size_t


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_ulong), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", ctypes.c_ushort), ("biBitCount", ctypes.c_ushort), ("biCompression", ctypes.c_ulong),
                ("biSizeImage", ctypes.c_ulong), ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", ctypes.c_ulong), ("biClrImportant", ctypes.c_ulong)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_ulong * 3)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("flags", ctypes.c_ulong), ("hwndActive", ctypes.c_void_p),
                ("hwndFocus", ctypes.c_void_p), ("hwndCapture", ctypes.c_void_p), ("hwndMenuOwner", ctypes.c_void_p),
                ("hwndMoveSize", ctypes.c_void_p), ("hwndCaret", ctypes.c_void_p), ("rcCaret", RECT)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_ulong)]


class _Win32:
    """延迟加载的 Win32 DLL 句柄与函数签名。"""

    def __init__(self):
        if not IS_WINDOWS:
            raise BackendUnavailable("Windows 后端只能在 Windows 上运行")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u, g, k = self.user32, self.gdi32, self.kernel32
        vp = ctypes.c_void_p
        self.EnumProc = ctypes.WINFUNCTYPE(ctypes.c_int, vp, ctypes.c_ssize_t)
        for name, res, args in [
            ("GetForegroundWindow", vp, []), ("GetWindowTextLengthW", ctypes.c_int, [vp]),
            ("GetWindowTextW", ctypes.c_int, [vp, ctypes.c_wchar_p, ctypes.c_int]),
            ("GetClassNameW", ctypes.c_int, [vp, ctypes.c_wchar_p, ctypes.c_int]),
            ("GetWindowThreadProcessId", ctypes.c_ulong, [vp, ctypes.POINTER(ctypes.c_ulong)]),
            ("GetSystemMetrics", ctypes.c_int, [ctypes.c_int]), ("GetDC", vp, [vp]),
            ("ReleaseDC", ctypes.c_int, [vp, vp]), ("GetCursorPos", ctypes.c_int, [ctypes.POINTER(POINT)]),
            ("GetLastInputInfo", ctypes.c_int, [ctypes.POINTER(LASTINPUTINFO)]),
            ("SendInput", ctypes.c_uint, [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]),
            ("PostMessageW", ctypes.c_int, [vp, ctypes.c_uint, ULONG_PTR, ctypes.c_ssize_t]),
            ("WindowFromPoint", vp, [POINT]), ("ScreenToClient", ctypes.c_int, [vp, ctypes.POINTER(POINT)]),
            ("GetAsyncKeyState", ctypes.c_short, [ctypes.c_int]),
            ("GetGUIThreadInfo", ctypes.c_int, [ctypes.c_ulong, ctypes.POINTER(GUITHREADINFO)]),
            ("GetWindowRect", ctypes.c_int, [vp, ctypes.POINTER(RECT)]), ("IsWindowVisible", ctypes.c_int, [vp]),
            ("IsWindowEnabled", ctypes.c_int, [vp]), ("GetWindowLongW", ctypes.c_long, [vp, ctypes.c_int]),
            ("MapVirtualKeyW", ctypes.c_uint, [ctypes.c_uint, ctypes.c_uint]),
            ("EnumWindows", ctypes.c_int, [self.EnumProc, ctypes.c_ssize_t]),
            ("EnumChildWindows", ctypes.c_int, [vp, self.EnumProc, ctypes.c_ssize_t]),
            ("FindWindowW", vp, [ctypes.c_wchar_p, ctypes.c_wchar_p]), ("IsWindow", ctypes.c_int, [vp]),
            ("FindWindowExW", vp, [vp, vp, ctypes.c_wchar_p, ctypes.c_wchar_p]),
            ("IsZoomed", ctypes.c_int, [vp]),
            ("IsIconic", ctypes.c_int, [vp]), ("ShowWindow", ctypes.c_int, [vp, ctypes.c_int]),
            ("SetForegroundWindow", ctypes.c_int, [vp]), ("BringWindowToTop", ctypes.c_int, [vp]),
            ("SetActiveWindow", vp, [vp]), ("GetAncestor", vp, [vp, ctypes.c_uint]),
            ("AttachThreadInput", ctypes.c_int, [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int]),
            ("AllowSetForegroundWindow", ctypes.c_int, [ctypes.c_ulong]),
            ("SetWindowPos", ctypes.c_int, [vp, ctypes.c_ssize_t, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_uint]),
        ]:
            f = getattr(u, name)
            f.restype, f.argtypes = res, args
        switch = getattr(u, "SwitchToThisWindow", None)
        if switch is not None:
            switch.restype, switch.argtypes = None, [vp, ctypes.c_int]
        k.GetCurrentThreadId.restype, k.GetCurrentThreadId.argtypes = ctypes.c_ulong, []
        for name, res, args in [
            ("CreateCompatibleDC", vp, [vp]), ("CreateCompatibleBitmap", vp, [vp, ctypes.c_int, ctypes.c_int]),
            ("SelectObject", vp, [vp, vp]), ("DeleteObject", ctypes.c_int, [vp]), ("DeleteDC", ctypes.c_int, [vp]),
            ("BitBlt", ctypes.c_int, [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_ulong]),
            ("GetDIBits", ctypes.c_int, [vp, vp, ctypes.c_uint, ctypes.c_uint, vp, ctypes.POINTER(BITMAPINFO), ctypes.c_uint]),
            ("CreateDIBSection", vp, [vp, ctypes.POINTER(BITMAPINFO), ctypes.c_uint, ctypes.POINTER(vp), vp, ctypes.c_ulong]),
            ("GdiFlush", ctypes.c_int, []),
        ]:
            f = getattr(g, name)
            f.restype, f.argtypes = res, args
        k.OpenProcess.restype, k.OpenProcess.argtypes = vp, [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k.CloseHandle.argtypes = [vp]
        k.QueryFullProcessImageNameW.argtypes = [vp, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
        self._dpi_aware()

    def _dpi_aware(self):
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # Per-Monitor
        except (OSError, AttributeError):
            try:
                self.user32.SetProcessDPIAware()
            except (OSError, AttributeError):
                return


_WIN: Optional[_Win32] = None


def win32() -> _Win32:
    global _WIN
    if _WIN is None:
        _WIN = _Win32()
    return _WIN


# ---------------------------------------------------------------- 后端
class WindowsBackend(DesktopBackend):
    accessibility = "uia"
    name = "windows"
    platform = Platform.WINDOWS

    def __init__(self, esc_window: float = 0.6, cursor_glide_ms: Optional[float] = None, uia: Optional[bool] = None,
                 uia_timeout: Optional[float] = None, restore_cursor: Optional[bool] = None,
                 auto_front: Optional[bool] = None, click_settle_ms: Optional[float] = None):
        self._esc = DoubleTapDetector(esc_window)
        self._watch = EscWatch(self._esc)
        # 0 = 极速直达（默认）；>0 = 先按这么多毫秒平滑微步滑过去再点（演示/录屏更自然）
        self.cursor_glide_ms = max(0.0, _env_float("AV_CURSOR_GLIDE_MS", 0.0) if cursor_glide_ms is None
                                   else float(cursor_glide_ms))
        # 虚拟点击还原：原子 SendInput 点完瞬间把物理鼠标归位，不抢用户真实指针（AV_RESTORE_CURSOR=0 可关）
        self.restore_cursor = (os.environ.get("AV_RESTORE_CURSOR", "1").strip().lower() not in ("0", "false", "no", "off")
                               if restore_cursor is None else bool(restore_cursor))
        self.auto_front = os.environ.get("AV_AUTO_FRONT", "1") != "0" if auto_front is None else bool(auto_front)
        self.click_settle_ms = max(0.0, _env_float("AV_CLICK_SETTLE_MS", 18.0) if click_settle_ms is None else float(click_settle_ms))
        use_uia = os.environ.get("AV_UIA", "1") != "0" if uia is None else bool(uia)
        timeout = _env_float("AV_UIA_TIMEOUT_MS", UIA_TIMEOUT * 1000) / 1000 if uia_timeout is None else uia_timeout
        self._uia: Optional[UIAFinder] = UIAFinder(timeout=min(max(timeout, 0.0), 0.5)) if use_uia else None
        self._uia_pending: Optional[dict] = None
        self._gdi: Optional[dict] = None
        self._gdi_lock = threading.Lock()
        self._orb: Optional[int] = None      # 自己的悬浮球
        self._orb_at = 0.0
        self._patch: Optional[tuple] = None  # (位置和窗口, 什么时候, 底下的画面)
        self._proc_cache: Dict[int, Tuple[float, str]] = {}
        self.last_elements_source = ""
        self._last_bounds: Dict[int, Tuple[int, int, int, int]] = {}
        self.last_hit_test: Optional[str] = None
        self.last_front_raised = False

    def available(self) -> bool:
        if not IS_WINDOWS:
            return False
        try:
            win32()
            return True
        except (OSError, BackendUnavailable):
            return False

    # -- 基础信息
    @property
    def w(self) -> _Win32:
        return win32()

    def screen_size(self) -> Tuple[int, int]:
        return self.w.user32.GetSystemMetrics(0), self.w.user32.GetSystemMetrics(1)

    def _window_text(self, hwnd) -> str:
        n = self.w.user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        self.w.user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def _class_name(self, hwnd) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self.w.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _process_name(self, pid: int) -> str:
        """进程名带 10 秒缓存：instant 零截屏路由每次都要问前台进程，psutil 每次要 1ms 左右。"""
        now = time.monotonic()
        hit = self._proc_cache.get(pid)
        if hit and now - hit[0] < 10.0:
            return hit[1]
        name = self._process_name_uncached(pid)
        if len(self._proc_cache) > 64:
            self._proc_cache.clear()
        self._proc_cache[pid] = (now, name)
        return name

    def _process_name_uncached(self, pid: int) -> str:
        try:
            import psutil
            return psutil.Process(pid).name()
        except Exception:
            h = self.w.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ""
            try:
                size = ctypes.c_ulong(1024)
                buf = ctypes.create_unicode_buffer(1024)
                if self.w.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    return os.path.basename(buf.value)
                return ""
            finally:
                self.w.kernel32.CloseHandle(h)

    def _target_foreground_hwnd(self):
        u = self.w.user32
        fg = u.GetForegroundWindow()
        if not fg or not _is_self_title(self._window_text(fg)):
            return fg
        found = []
        def visit(hwnd, _):
            if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
                return 1
            if _is_self_title(self._window_text(hwnd)) or self._class_name(hwnd).casefold() in SHELL_CLASSES:
                return 1
            rect = RECT()
            if not u.GetWindowRect(hwnd, ctypes.byref(rect)) or rect.right <= rect.left or rect.bottom <= rect.top:
                return 1
            found.append(hwnd)
            return 0
        u.EnumWindows(self.w.EnumProc(visit), 0)
        return found[0] if found else fg

    def foreground(self) -> Tuple[str, str]:
        hwnd = self._target_foreground_hwnd()
        if not hwnd:
            return "", ""
        pid = ctypes.c_ulong(0)
        self.w.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return self._window_text(hwnd), self._process_name(pid.value)

    def front_pid(self) -> int:
        u, hwnd = self.w.user32, self._target_foreground_hwnd()
        if not hwnd:
            return 0
        pid, inner = ctypes.c_ulong(0), ctypes.c_ulong(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

        def visit(child, _):      # 应用商店装的软件，外面那层框是系统的，里面那块才是它自己
            if self._class_name(child) != "Windows.UI.Core.CoreWindow":
                return 1
            u.GetWindowThreadProcessId(child, ctypes.byref(inner))
            return 0
        if self._class_name(hwnd) == "ApplicationFrameWindow":
            u.EnumChildWindows(hwnd, self.w.EnumProc(visit), 0)
        return inner.value or pid.value

    def foreground_info(self) -> Tuple[str, str]:
        """零截屏快通道用：GetForegroundWindow + 标题 + 缓存的进程名，通常 < 0.2ms。"""
        return self.foreground()

    def cursor_position(self) -> Optional[Tuple[int, int]]:
        p = POINT()
        return (p.x, p.y) if self.w.user32.GetCursorPos(ctypes.byref(p)) else None

    _posted_at = 0.0      # 自己最近一次发键鼠事件的时刻

    def user_idle_ms(self) -> Optional[int]:
        """通过 Win32 GetLastInputInfo 检测用户最近一次真实鼠标/键盘输入距今毫秒数，用于免打扰防抢键鼠保护。"""
        try:
            lii = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
            if not self.w.user32.GetLastInputInfo(ctypes.byref(lii)):
                return None
            get_tick = getattr(self.w.kernel32, "GetTickCount", None)
            if get_tick is None:
                return None
            get_tick.restype = ctypes.c_ulong
            now_tick = int(get_tick()) & 0xFFFFFFFF
            idle = (now_tick - (int(lii.dwTime) & 0xFFFFFFFF)) & 0xFFFFFFFF
            if self._posted_at and (time.monotonic() - self._posted_at) * 1000 <= idle + 50:
                return 60_000        # 最后一下是自己发的（系统把它也算进去），说不准，当没人在用
            return idle
        except Exception:
            return None

    # -- 截屏
    def _ensure_gdi(self, width: int, height: int) -> dict:
        """复用 compatible DC + 32 bit 自上而下的 DIB Section；只有屏幕尺寸变化时才重建。"""
        g = self._gdi
        if g is not None and g["size"] == (width, height):
            return g
        self._free_gdi()
        u, gd = self.w.user32, self.w.gdi32
        hdc = u.GetDC(None)
        try:
            mem = gd.CreateCompatibleDC(hdc)
            bi = BITMAPINFO()
            bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bi.bmiHeader.biWidth, bi.bmiHeader.biHeight = width, -height  # 负高度 = 自上而下
            bi.bmiHeader.biPlanes, bi.bmiHeader.biBitCount = 1, 32
            bits = ctypes.c_void_p()
            bmp = gd.CreateDIBSection(hdc, ctypes.byref(bi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            if not bmp or not bits.value:
                gd.DeleteDC(mem)
                raise OSError("CreateDIBSection 失败（错误码 %d）" % ctypes.get_last_error())
            old = gd.SelectObject(mem, bmp)
        finally:
            u.ReleaseDC(None, hdc)
        view = np.ctypeslib.as_array((ctypes.c_ubyte * (width * height * 4)).from_address(bits.value))
        self._gdi = {"size": (width, height), "mem": mem, "bmp": bmp, "old": old,
                     "bgra": view.reshape(height, width, 4)}
        return self._gdi

    def _free_gdi(self) -> None:
        g, self._gdi = self._gdi, None
        if g is None or not IS_WINDOWS:
            return
        gd = self.w.gdi32
        gd.SelectObject(g["mem"], g["old"])
        gd.DeleteObject(g["bmp"])
        gd.DeleteDC(g["mem"])

    # 悬浮球不进截图，但系统在它的位置留一块黑（比它自己还大一圈），正好盖住“文件”这类左上角的按钮。
    # 把底下那个窗口单独画一份，剪这一小块补回来。整窗画一次约 50 毫秒，和截屏同时做，0.7 秒内重复用
    def _orb_rect(self) -> Optional[Tuple[int, int, int, int]]:
        u = self._place
        now = time.monotonic()
        if self._orb is None or now - self._orb_at > 5 and not (self._orb and u.IsWindow(ctypes.c_void_p(self._orb))):
            found = []

            def visit(hwnd, _):
                if u.IsWindowVisible(ctypes.c_void_p(hwnd)) and _is_self_title(self._window_text(hwnd)):
                    found.append(hwnd)
                    return 0
                return 1
            self.w.user32.EnumWindows(self.w.EnumProc(visit), 0)
            self._orb, self._orb_at = (found[0] if found else 0), now
        r = RECT()
        if not self._orb or not u.IsWindowVisible(ctypes.c_void_p(self._orb)) or not u.GetWindowRect(ctypes.c_void_p(self._orb), ctypes.byref(r)):
            return None
        return r.left, r.top, r.right, r.bottom

    def _window_under(self, box: Tuple[int, int, int, int], r) -> int:
        """悬浮球正下方是哪个窗口（不一定是最前面那个：前台可能是旁边的小窗）。r 里填好它的位置；没有一整个盖住这块的返回 0。"""
        u, dwm = self._place, ctypes.WinDLL("dwmapi")
        x0, y0, x1, y1 = box
        hwnd = u.GetForegroundWindow()
        for _ in range(60):
            if not hwnd:
                return 0
            p = ctypes.c_void_p(hwnd)
            hidden = ctypes.c_int(0)
            if hwnd != self._orb and u.IsWindowVisible(p) and not u.IsIconic(p) and u.GetWindowRect(p, ctypes.byref(r)) \
                    and r.left < x1 and r.right > x0 and r.top < y1 and r.bottom > y0:
                dwm.DwmGetWindowAttribute(p, 14, ctypes.byref(hidden), 4)      # 别的桌面上的、挂起的应用：看不见但自称可见
                if not hidden.value and not u.GetWindowLongW(p, -20) & 0x20:   # 鼠标能穿过去的透明罩子不算
                    return hwnd if r.left <= x0 and r.top <= y0 and r.right >= x1 and r.bottom >= y1 else 0
            hwnd = u.GetWindow(p, 2)
        return 0

    def _paint_under(self, box: Tuple[int, int, int, int]) -> Optional[np.ndarray]:
        """悬浮球底下那个窗口在 box 这块屏幕上的样子（自己画的，不经过屏幕）。"""
        u, g = self._place, ctypes.WinDLL("gdi32")
        for f in (u.GetForegroundWindow, u.GetWindow, u.GetDC, g.CreateCompatibleDC, g.CreateDIBSection, g.SelectObject):
            f.restype = ctypes.c_void_p
        x0, y0, x1, y1 = box
        r = RECT()
        hwnd = self._window_under(box, r)
        if not hwnd:
            return None
        w, h = r.right - r.left, r.bottom - r.top
        screen = u.GetDC(None)
        mem = g.CreateCompatibleDC(ctypes.c_void_p(screen))
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth, bi.bmiHeader.biHeight = w, -h
        bi.bmiHeader.biPlanes, bi.bmiHeader.biBitCount = 1, 32
        bits = ctypes.c_void_p()
        bmp = g.CreateDIBSection(ctypes.c_void_p(screen), ctypes.byref(bi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        old = g.SelectObject(ctypes.c_void_p(mem), ctypes.c_void_p(bmp))
        try:
            if not bits.value or not u.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(mem), 2):
                return None
            g.GdiFlush()
            view = np.ctypeslib.as_array((ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)).reshape(h, w, 4)
            return view[y0 - r.top:y1 - r.top, x0 - r.left:x1 - r.left, 2::-1].copy()
        finally:
            g.SelectObject(ctypes.c_void_p(mem), ctypes.c_void_p(old))
            g.DeleteObject(ctypes.c_void_p(bmp))
            g.DeleteDC(ctypes.c_void_p(mem))
            u.ReleaseDC(None, ctypes.c_void_p(screen))

    def _start_patch(self, width: int, height: int):
        """→ 收工函数 fix(图)；没有悬浮球、底下不是一整个窗口时什么都不做。"""
        try:
            r = self._orb_rect()
            if r is None:
                return lambda out: None
            box = max(0, r[0] - ORB_MARGIN), max(0, r[1] - ORB_MARGIN), min(width, r[2] + ORB_MARGIN), min(height, r[3] + ORB_MARGIN)
            if box[2] <= box[0] or box[3] <= box[1]:
                return lambda out: None
            key, now = (box, self.w.user32.GetForegroundWindow()), time.monotonic()
            if self._patch is not None and self._patch[0] == key and now - self._patch[1] < 0.7:
                job, got = None, [self._patch[2]]
            else:
                got: list = []

                def paint():
                    try:
                        got.append(self._paint_under(box))
                    except Exception:
                        got.append(None)
                job = threading.Thread(target=paint, name="desktop-orb-patch", daemon=True)
                job.start()
        except Exception:
            return lambda out: None

        def fix(out: np.ndarray) -> None:
            if job is not None:
                job.join(0.15)               # 底下那个窗口卡住了就不等，黑着也比停着强
            if not got or got[0] is None:
                return
            self._patch = (key, now, got[0])
            hole = out[box[1]:box[3], box[0]:box[2]]
            black = ~hole.any(axis=2)
            hole[black] = got[0][black]
        return fix

    def grab(self) -> np.ndarray:
        width, height = self.screen_size()
        fix = self._start_patch(width, height)
        out = self._grab_screen(width, height)
        fix(out)
        return out

    def glimpse(self, wide: int = 480):
        width, height = self.screen_size()
        return self._grab_screen(width, height, lambda bgra: thin(bgra[..., 1], wide))

    def _grab_screen(self, width: int, height: int, take=None):
        u, g = self.w.user32, self.w.gdi32
        with self._gdi_lock:
            st = self._ensure_gdi(width, height)
            hdc = u.GetDC(None)
            try:
                if not g.BitBlt(st["mem"], 0, 0, width, height, hdc, 0, 0, SRCCOPY | CAPTUREBLT):
                    raise OSError("BitBlt 失败（错误码 %d）" % ctypes.get_last_error())
            finally:
                u.ReleaseDC(None, hdc)
            g.GdiFlush()
            bgra = st["bgra"]
            if take is not None:
                return take(bgra)
            out = np.empty((height, width, 3), dtype=np.uint8)  # 必须拷出：DIB 下一次截屏会被覆盖
            out[..., 0] = bgra[..., 2]
            out[..., 1] = bgra[..., 1]
            out[..., 2] = bgra[..., 0]
            return out

    def capture(self) -> ScreenFrame:
        self._prefetch_elements()  # UIA 查询与 BitBlt 并行
        px = self.grab()
        title, proc = self.foreground()
        h, w = px.shape[:2]
        return ScreenFrame(w, h, pixels=px, png=None, platform=Platform.WINDOWS,
                           window_title=title, process_name=proc)

    # -- 元素表
    def elements(self, frame: Optional[ScreenFrame] = None) -> ElementTable:
        u = self.w.user32
        root = self._target_foreground_hwnd()
        if not root:
            return ElementTable()
        popup = self._class_name(root) == "#32770"
        found: List[UIElement] = []
        state = {"label": ""}

        def visit(hwnd, _lparam):
            if not u.IsWindowVisible(hwnd):
                return 1
            cls = self._class_name(hwnd).lower()
            r = RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            bounds = (r.left, r.top, max(0, r.right - r.left), max(0, r.bottom - r.top))
            if bounds[2] == 0 or bounds[3] == 0:
                return 1
            if cls == "static":
                state["label"] = self._window_text(hwnd).strip().rstrip(":：")
                return 1
            style = u.GetWindowLongW(hwnd, GWL_STYLE)
            if cls == "edit" or cls.startswith("richedit"):
                found.append(UIElement(len(found) + 1, "edit", state["label"], bounds,
                                       sensitive=bool(style & ES_PASSWORD), popup=popup,
                                       enabled=bool(u.IsWindowEnabled(hwnd)), multiline=bool(style & ES_MULTILINE)))
                state["label"] = ""
            elif cls in ("button", "combobox", "syslistview32", "systreeview32", "systabcontrol32"):
                role = {"button": "button", "combobox": "combobox"}.get(cls, "list")
                found.append(UIElement(len(found) + 1, role, self._window_text(hwnd), bounds, popup=popup,
                                       enabled=bool(u.IsWindowEnabled(hwnd))))
            return 1

        u.EnumChildWindows(root, self.w.EnumProc(visit), 0)
        if found:
            self.last_elements_source = "win32"
            self._uia_pending = None
        else:
            self.last_elements_source = "none"
            found = self._uia_elements(root, popup)
        try:
            found += self._around_elements(root, len(found))
        except Exception:
            pass  # 任务栏 / 旁边窗口的控件只是补充
        self._last_bounds = {e.id: tuple(e.bounds) for e in found}
        return ElementTable(found)

    def _top_windows(self) -> List[int]:
        out: List[int] = []

        def cb(hwnd, _lp):
            out.append(int(hwnd))
            return True

        self.w.user32.EnumWindows(self.w.EnumProc(cb), 0)
        return out

    def _root_at(self, x: int, y: int) -> int:
        u = self.w.user32
        h = u.WindowFromPoint(POINT(int(x), int(y)))
        return int(u.GetAncestor(h, GA_ROOT) or 0) if h else 0

    def _around_elements(self, root, start: int) -> List[UIElement]:
        """最前面的窗口之外、眼睛看得见的部分：任务栏、并排的窗口、弹出菜单、桌面图标。
        只收“点下去真的落在那个窗口上”的控件，被挡住的不收。"""
        finder = self._uia
        if finder is None or finder.disabled or not hasattr(finder, "fetch_of"):
            return []
        u, (sw, sh) = self.w.user32, self.screen_size()
        seen: Dict[int, int] = {}
        for gy in range(6):  # 6×8 个采样点看屏幕上都露出了哪些窗口
            for gx in range(8):
                h = self._root_at(int(sw * (gx + 0.5) / 8), int(sh * (gy + 0.5) / 6))
                if h:
                    seen[h] = seen.get(h, 0) + 1
        tray = u.FindWindowW("Shell_TrayWnd", None)
        roots = sorted((h for h in seen if h != int(root)), key=lambda h: -seen[h])[:3]
        if tray and int(tray) not in roots and u.IsWindowVisible(tray):
            roots.append(int(tray))
        out: List[UIElement] = []
        deadline = time.perf_counter() + AROUND_BUDGET
        for h in roots:
            title, cls = self._window_text(h).strip(), self._class_name(h).casefold()
            left = deadline - time.perf_counter()
            if _is_self_title(title) or left <= 0.02:
                continue
            records = finder.fetch_of(h, timeout=left)
            if not records and "traywnd" in cls:  # Windows 11 的任务栏按钮挂在里面的 XAML 子窗口上
                child = u.FindWindowExW(h, None, "Windows.UI.Composition.DesktopWindowContentBridge", None)
                left = deadline - time.perf_counter()
                records = finder.fetch_of(int(child), timeout=left) if child and left > 0.02 else None
            if not records:
                continue
            where = "任务栏" if "traywnd" in cls else "桌面" if cls in ("progman", "workerw") else (title or "弹出层")
            picked = 0
            for e in records_to_elements(records, AROUND_MAX * 2, screen=(sw, sh)):
                if picked >= AROUND_MAX or not (e.name.strip() or e.is_input) or self._root_at(*e.center) != h:
                    continue
                e.id, e.where = start + len(out) + 1, where
                out.append(e)
                picked += 1
        return out

    # -- 全部窗口 / 标签页
    def _cloaked(self, hwnd) -> bool:
        """后台 UWP、其他虚拟桌面的窗口“可见”但其实没显示。"""
        try:
            v = ctypes.c_int(0)
            ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(int(hwnd)), 14, ctypes.byref(v), 4)
            return bool(v.value)
        except Exception:
            return False

    def desks(self):
        """系统把有哪些虚拟桌面、现在在哪个记在注册表里，一个 16 字节。从没开过第二个时有这一项、里面没有名单，就是只有一个。
        现在在哪个：Windows 11 跟名单记在一起，Windows 10 按登录会话另记一处。"""
        import winreg
        top = r"Software\Microsoft\Windows\CurrentVersion\Explorer"

        def read(where: str, name: str) -> Optional[bytes]:
            """没有这一项是 None，有这一项、没有这个值是空的。"""
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, top + where + r"\VirtualDesktops") as k:
                    try:
                        return bytes(winreg.QueryValueEx(k, name)[0] or b"")
                    except (OSError, TypeError, ValueError):
                        return b""
            except OSError:
                return None

        all_ = read("", "VirtualDesktopIDs")
        if all_ is None:
            return None
        ids = [all_[i:i + 16] for i in range(0, len(all_) - 15, 16)]
        if len(ids) < 2:
            return 0, [True]
        now = read("", "CurrentVirtualDesktop")
        if not now:
            session = ctypes.c_ulong()
            if self.w.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
                now = read(rf"\SessionInfo\{session.value}", "CurrentVirtualDesktop")
        return (ids.index(now), [True] * len(ids)) if now in ids else None

    def scene(self) -> Optional[Scene]:
        u = self.w.user32
        fg = int(self._target_foreground_hwnd() or 0)
        sc = Scene()
        browsers = []
        for hwnd in self._top_windows():
            if len(sc.windows) >= MAX_WINDOWS:
                break
            if not u.IsWindowVisible(hwnd):
                continue
            title = self._window_text(hwnd).strip()
            if not title or not self._is_work_window(hwnd, title) or u.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW \
                    or self._cloaked(hwnd):
                continue
            pid = ctypes.c_ulong(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc = self._process_name(pid.value)
            w = WindowInfo(len(sc.windows) + 1, hwnd, title, proc, bool(u.IsIconic(hwnd)), hwnd == fg)
            sc.windows.append(w)
            if any(b in proc.lower().replace(" ", "") for b in self.BROWSER_PROCS):
                browsers.append(w)
        finder = self._uia
        if finder is not None and not finder.disabled and hasattr(finder, "tabs"):
            for w in browsers[:4]:
                for index, raw, selected in finder.tabs(w.hwnd) or []:
                    if len(sc.tabs) < MAX_TABS:
                        sc.tabs.append(TabInfo(len(sc.tabs) + 1, w.hwnd, raw, index, selected, w.ref))
        return sc

    def switch_tab(self, tab) -> Optional[bool]:
        finder = self._uia
        if finder is None or finder.disabled or not hasattr(finder, "select_tab"):
            return None
        ok = finder.select_tab(tab.hwnd, tab.name, tab.index)
        if ok and not self.bring_to_front(tab.hwnd):
            return False
        return ok

    def select_tab(self, tab) -> Optional[bool]:
        """只在浏览器里选中那一页，不把浏览器调到最前面。"""
        finder = self._uia
        return None if finder is None or finder.disabled else finder.select_tab(tab.hwnd, tab.name, tab.index)

    def close_tab(self, tab) -> Optional[bool]:
        finder = self._uia
        return None if finder is None or finder.disabled else finder.close_tab(tab.hwnd, tab.name, tab.index)

    def page_url(self, hwnd: int) -> str:
        finder = self._uia
        return "" if finder is None or finder.disabled else finder.page_url(hwnd)

    def window_op(self, win, op: str) -> bool:
        u, hwnd = self.w.user32, win.hwnd
        if op == "go":
            return self.bring_to_front(hwnd)
        if op in ("left", "right"):
            return self._place_half(hwnd, op)
        if op in ("fullscreen", "unfull"):      # Windows 没有统一的全屏：多数软件认 F11，不认的就铺满
            u.ShowWindow(hwnd, SW_MAXIMIZE if op == "fullscreen" else SW_RESTORE)
            return bool(u.IsZoomed(hwnd)) is (op == "fullscreen")
        if op not in ("maximize",) and window_words.box(op, (0, 0, 1, 1), (0, 0, 1, 1)) is not None:
            return self._place_box(hwnd, op)
        if op == "quit":      # 这个程序的每个窗口都点一下叉
            pid = ctypes.c_ulong(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            shared = self._process_name(pid.value).lower() == "applicationframehost.exe"      # 计算器、设置这些的窗口都归它管：只关说的这个
            for h in [] if shared else self._top_windows():
                p = ctypes.c_ulong(0)
                u.GetWindowThreadProcessId(h, ctypes.byref(p))
                if h != hwnd and p.value == pid.value and u.IsWindowVisible(h) and self._window_text(h):
                    u.PostMessageW(h, WM_CLOSE, 0, 0)
            return self._gone_after(hwnd, pid.value)
        if op == "close":  # 等同于点右上角的叉：有没保存的内容时程序自己会问
            if not u.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                return False
            check = lambda: not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd)  # noqa: E731
        else:
            u.ShowWindow(hwnd, {"minimize": SW_MINIMIZE, "restore": SW_RESTORE}.get(op, SW_MAXIMIZE))
            check = {"minimize": lambda: bool(u.IsIconic(hwnd)),
                     "restore": lambda: not u.IsIconic(hwnd) and not u.IsZoomed(hwnd)}.get(op, lambda: bool(u.IsZoomed(hwnd)))
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.05)
        return False

    def _gone_after(self, hwnd: int, pid: int) -> bool:
        """点了叉以后等它真退出。微信、QQ 这类点叉只是藏到右下角：窗口没了、程序还在，就再请它退一次。"""
        u = self.w.user32
        if not u.PostMessageW(hwnd, WM_CLOSE, 0, 0):
            return False
        shut = lambda: not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd)      # noqa: E731
        if not self._until(shut, 1.5):
            return False
        if self._process_name(pid).lower() in winapps.NEVER:
            return True
        import psutil
        if self._until(lambda: not psutil.pid_exists(pid), 0.8):
            return True
        return winapps.ask_out([pid])

    @staticmethod
    def _until(ok, wait: float) -> bool:
        end = time.monotonic() + wait
        while not ok():
            if time.monotonic() > end:
                return False
            time.sleep(0.05)
        return True

    def quit_app(self, names) -> str:
        try:
            pids = winapps.pick(winapps.running(), names, winapps.described, os.environ.get("SystemRoot", ""), os.getpid())
        except Exception as e:  # noqa: BLE001 看不到就当没这个本事，交给后面的办法
            print(f"看开着的软件失败：{type(e).__name__}: {e}", flush=True)
            return ""
        if not pids:
            return "" if pids is None else "off"
        return "done" if winapps.ask_out(pids) else "still"

    def shut_out(self) -> str:
        try:
            pid = ctypes.c_ulong(0)
            self.w.user32.GetWindowThreadProcessId(self.w.user32.GetForegroundWindow(), ctypes.byref(pid))
            above = winapps.above_me(pid.value)
        except Exception:  # noqa: BLE001 说不准就照常按
            return ""
        return "眼前这个窗口是用管理员身份开的，系统不许别的软件替你按。你自己点一下，或者切到别的窗口再说。" if above else ""

    def at_desktop(self) -> bool:
        """桌面是不是已经露出来了：屏幕上挑九个地方看，底下都是桌面。win+d 按第二次会把窗口又翻回来。"""
        try:
            w, h = self.screen_size()
            roots = [self._root_at(w * i // 4, h * j // 4) for i in (1, 2, 3) for j in (1, 2, 3)]
            return sum(self._class_name(r).casefold() in SHELL_CLASSES for r in roots) >= 8      # 自己的悬浮球可能正好压着一处
        except Exception:  # noqa: BLE001
            return False

    def _place_box(self, hwnd: int, op: str) -> bool:
        """居中、四个角、上下半边、大一点小一点、换个屏幕。"""
        self.w.user32.ShowWindow(hwnd, SW_RESTORE)
        self.bring_to_front(hwnd)
        a, r = self._work_area(hwnd), self._seen_rect(hwnd)
        if a is None:
            return False
        area = (a.left, a.top, a.right - a.left, a.bottom - a.top)
        if op == "screen":
            other = [x for x in self._areas() if x != area]
            if not other:
                return False
            area = other[0]
        old = (r.left, r.top, r.right - r.left, r.bottom - r.top)
        x, y, w, h = (round(v) for v in window_words.box(op, area, old))
        for _ in range(2):
            self._put_window(hwnd, x, y, w, h)
            time.sleep(0.15)
            r = self._seen_rect(hwnd)
            if window_words.landed(op, (x, y, w, h), old, (r.left, r.top, r.right - r.left, r.bottom - r.top)):
                return True
        return False

    def _areas(self) -> List[Tuple[int, int, int, int]]:
        """每块屏幕去掉任务栏后的范围。"""
        got: List[int] = []
        cb = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(lambda m, _d, _r, _p: (got.append(m), 1)[1])
        self._place.EnumDisplayMonitors(None, None, cb, None)
        out = []
        for m in got:
            info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
            if self._place.GetMonitorInfoW(ctypes.c_void_p(m), ctypes.byref(info)):
                w = info.rcWork
                out.append((w.left, w.top, w.right - w.left, w.bottom - w.top))
        return out

    def _place_half(self, hwnd: int, side: str) -> bool:
        """把窗口摆到所在屏幕的左半 / 右半边并核对。不按 win+方向键：它会弹出贴靠助手抢焦点，下一步就摆错窗口。"""
        self.w.user32.ShowWindow(hwnd, SW_RESTORE)
        self.bring_to_front(hwnd)
        area = self._work_area(hwnd)
        if area is None:
            return False
        half = (area.right - area.left) // 2
        width = half
        for _ in range(3):       # 有的窗口有最小宽度、有的恢复大小有动画：量一下再摆准
            left = area.left if side == "left" else area.right - width
            self._put_window(hwnd, left, area.top, width, area.bottom - area.top)
            time.sleep(0.15)
            r = self._seen_rect(hwnd)
            off = r.left - area.left if side == "left" else r.right - area.right
            if abs(off) <= 12 and r.right - r.left < 1.7 * half:
                return True
            width = max(half, r.right - r.left)
        return False

    @property
    def _place(self):
        """单独一份 user32，不影响别处声明的参数类型。"""
        if getattr(self, "_place_dll", None) is None:
            self._place_dll = ctypes.WinDLL("user32")
            self._place_dll.MonitorFromWindow.restype = ctypes.c_void_p
        return self._place_dll

    def _work_area(self, hwnd: int) -> Optional[RECT]:
        """窗口所在屏幕去掉任务栏后的范围。"""
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        mon = self._place.MonitorFromWindow(ctypes.c_void_p(int(hwnd)), 2)
        return info.rcWork if self._place.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(info)) else None

    def _seen_rect(self, hwnd: int) -> RECT:
        """看得见的边框；窗口自己报的矩形外面还有一圈透明的。"""
        r, h = RECT(), ctypes.c_void_p(int(hwnd))
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            self._place.GetWindowRect(h, ctypes.byref(r))
        return r

    def _put_window(self, hwnd: int, x: int, y: int, width: int, height: int) -> None:
        """让看得见的边框正好落在 (x, y, width, height)；不改前后次序、不抢焦点。"""
        outer, r = RECT(), self._seen_rect(hwnd)
        self._place.GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(outer))
        self._place.SetWindowPos(ctypes.c_void_p(int(hwnd)), None, x - (r.left - outer.left), y - (r.top - outer.top),
                                 width + (r.left - outer.left) + (outer.right - r.right),
                                 height + (r.top - outer.top) + (outer.bottom - r.bottom), 0x0014)

    def pull_into_view(self) -> bool:
        u = self.w.user32
        hwnd = u.GetForegroundWindow()
        title = self._window_text(hwnd) if hwnd else ""
        if not title or u.IsIconic(hwnd) or u.IsZoomed(hwnd) or not self._is_work_window(hwnd, title) \
                or self._place.GetSystemMetrics(80) > 1:      # 接了多块屏幕时，跨在两块之间是正常的
            return False
        area, r = self._work_area(hwnd), self._seen_rect(hwnd)
        w, h = r.right - r.left, r.bottom - r.top
        if area is None or w < 200 or h < 150:
            return False
        inside = max(0, min(r.right, area.right) - max(r.left, area.left)) * max(0, min(r.bottom, area.bottom) - max(r.top, area.top))
        if inside >= 0.88 * w * h:
            return False
        w, h = min(w, area.right - area.left), min(h, area.bottom - area.top)
        self._put_window(hwnd, min(max(r.left, area.left), area.right - w), min(max(r.top, area.top), area.bottom - h), w, h)
        time.sleep(0.2)
        return True

    def _precise_point(self, cmd: ActionCommand) -> Tuple[int, int]:
        """点击前把坐标钳到目标控件（#N）可见区域内，并校验物理像素屏幕边界。"""
        bounds = self._last_bounds.get(cmd.element_id) if getattr(cmd, "element_id", None) else None
        try:
            sw, sh = self.screen_size()
            screen = (int(sw), int(sh)) if isinstance(sw, int) and isinstance(sh, int) and sw > 0 and sh > 0 else None
        except Exception:
            screen = None
        x, y = clamp_point(cmd.x, cmd.y, bounds, screen)
        finder = self._uia
        if bounds is None or finder is None or finder.disabled or not hasattr(finder, "rect_at"):
            return x, y
        x2, y2, status = visible_point(x, y, bounds, lambda px, py: finder.rect_at(px, py, timeout=HIT_TEST_TIMEOUT))
        self.last_hit_test = status
        if status == "occluded":
            raise BackendUnavailable(f"目标 #{cmd.element_id} 被其他控件遮挡或已滚出可视区域，未点击；"
                                     "请先滚动让它完整露出，或改用搜索/快捷键找到它")
        return x2, y2

    def _prefetch_elements(self) -> None:
        if self._uia is None or self._uia.disabled:
            return
        try:
            hwnd = self._target_foreground_hwnd()
            if hwnd:
                box = self._uia.submit(hwnd)
                if box is not None:
                    self._uia_pending = box
        except Exception:
            self._uia_pending = None

    def _uia_elements(self, root, popup: bool) -> List[UIElement]:
        """Win32 子控件为空时用 UIA 补齐：优先用截屏时预取的结果，调用方最多再等 uia.timeout。任何失败返回 []。"""
        finder = self._uia
        if finder is None or finder.disabled:
            return []
        try:
            box, self._uia_pending = self._uia_pending, None
            if box is None or box.get("hwnd") != root:
                box = finder.submit(root)
            # 超时：后台查询继续跑完，结果丢弃（避免用过期界面）
            records = finder.wait(box, finder.timeout) if box is not None else None
            if not records:
                return []
            els = records_to_elements(records, UIA_MAX_ELEMENTS, popup=popup, screen=self.screen_size())
            suspects = occlusion_suspects(els)
            if suspects and hasattr(finder, "occluded_ids"):
                # 滚出可视区 / 藏在工具栏后面的元素（实测：竖排标签栏里滚上去的标签页坐标压在工具栏上）
                # 命中测试一次 3–5ms，只测可疑的这几个；超时就保持原表
                occ = finder.occluded_ids([(e.id, e.bounds) for e in suspects], timeout=OCCLUSION_TIMEOUT)
                if occ:
                    els = drop_occluded(els, occ)
            if els:
                self.last_elements_source = "uia"
            return els
        except Exception:
            return []

    # -- 急停
    def _ensure_watch(self):
        ks = self.w.user32.GetAsyncKeyState
        self._watch.on(lambda: bool(ks(VK_ESCAPE) & 0x8000))

    def emergency_stop(self) -> bool:
        self._watch.asked()
        return self._esc.triggered

    def close(self):
        self._watch.off()
        if self._uia is not None:
            self._uia.close()
        with self._gdi_lock:
            try:
                self._free_gdi()
            except Exception:
                pass

    def __del__(self):
        try:
            self._free_gdi()
        except Exception:
            pass

    def front_box(self) -> Optional[Tuple[int, int, int, int]]:
        hwnd, r = self.front_hwnd(), RECT()
        if not hwnd or not self._place.GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(r)):
            return None
        w, h = self.screen_size()
        return max(0, r.left), max(0, r.top), min(w, r.right), min(h, r.bottom)

    def front_hwnd(self) -> int:
        return self.w.user32.GetForegroundWindow() or 0

    # -- drive：SendInput
    def _send(self, inputs: List[INPUT]):
        if any(i.type == INPUT_KEYBOARD and i.u.ki.wVk == VK_ESCAPE for i in inputs):
            self._esc.ours(time.monotonic())
        arr = (INPUT * len(inputs))(*inputs)
        sent = self.w.user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
        self._posted_at = time.monotonic()
        if sent != len(inputs):
            raise OSError(f"SendInput 只发出 {sent}/{len(inputs)} 个事件（可能被 UIPI 拦截，目标窗口权限更高）")

    @staticmethod
    def _mouse(flags, dx=0, dy=0, data=0) -> INPUT:
        i = INPUT(type=INPUT_MOUSE)
        i.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
        return i

    @staticmethod
    def _key(vk=0, scan=0, flags=0) -> INPUT:
        i = INPUT(type=INPUT_KEYBOARD)
        i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
        return i

    def _move_input(self, x, y, size=None) -> INPUT:
        w, h = size or self.screen_size()
        ax, ay = absolute_coords(x, y, w, h)
        return self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay)

    def _glide(self, x, y, size) -> None:
        """cursor_glide_ms>0：从当前光标位置按 ease-in-out 微步滑到 (x,y) 的前一步，终点由原子点击那次 SendInput 落下。"""
        start = self.cursor_position()
        if not start:
            return
        pts = glide_points(start, (x, y), self.cursor_glide_ms)
        step = self.cursor_glide_ms / 1000.0 / max(1, len(pts))
        for px, py in pts[:-1]:
            self._send([self._move_input(px, py, size)])
            time.sleep(step)

    def _move_to(self, x, y):
        size = self.screen_size()
        if self.cursor_glide_ms > 0:
            self._glide(x, y, size)
        self._send([self._move_input(x, y, size)])

    def _click_inputs(self, button="left", count=1) -> List[INPUT]:
        down, up = MOUSE_BUTTONS[button]
        return [self._mouse(f) for _ in range(count) for f in (down, up)]

    def _click(self, button="left", count=1):
        self._send(self._click_inputs(button, count))

    def _click_at(self, x, y, button="left", count=1):
        """分阶段移动、点击和归位，留出界面处理指针事件的时间。"""
        size = self.screen_size()
        orig = self.cursor_position() if self.restore_cursor else None
        if self.cursor_glide_ms > 0:
            self._glide(x, y, size)
        settle = self.click_settle_ms / 1000.0
        self._send([self._move_input(x, y, size)])
        if settle:
            time.sleep(settle)
        down, up = MOUSE_BUTTONS[button]
        for i in range(count):
            self._send([self._mouse(down)])
            if settle:
                time.sleep(max(0.018, settle))
            self._send([self._mouse(up)])
            if i + 1 < count and settle:
                time.sleep(0.035)
        if orig is not None and orig != (int(x), int(y)):
            if settle:
                time.sleep(max(0.020, settle))
            self._send([self._move_input(orig[0], orig[1], size)])

    # 新版记事本每收到一次按键才处理队列里的一个字：成串打进去的字会积在那里，看着像丢了字，再按键时又漏进别的地方
    # （实测 40 多个字当场只进去 1 个）。所以打完要读回来核对，没到齐就用没有任何作用的键把积压推完。
    _VK_NOTHING = 0xE8

    def _text_box(self) -> Optional[int]:
        """光标所在的系统标准输入框（记事本正文、保存窗口的文件名），能读回内容；别的软件返回 None。"""
        try:
            u = self._place
            gui = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
            tid = u.GetWindowThreadProcessId(ctypes.c_void_p(self.w.user32.GetForegroundWindow()), None)
            if not u.GetGUIThreadInfo(tid, ctypes.byref(gui)) or not gui.hwndFocus:
                return None
            box, name = ctypes.c_void_p(gui.hwndFocus), ctypes.create_unicode_buffer(64)
            u.GetClassNameW(box, name, 64)
            secret = name.value == "Edit" and u.GetWindowLongW(box, -16) & 0x0020     # 密码框不读
            return gui.hwndFocus if name.value in ("Edit", "RichEditD2DPT") and not secret else None
        except Exception:
            return None

    def _raw_box(self, box: int) -> Optional[str]:
        """输入框里的字，原样；对方卡住时最多等 0.5 秒。"""
        u, out, h = self._place, ctypes.c_size_t(), ctypes.c_void_p(box)
        if not u.SendMessageTimeoutW(h, 0x000E, ctypes.c_size_t(0), None, 2, 500, ctypes.byref(out)) or out.value > 200_000:
            return None
        buf = ctypes.create_unicode_buffer(out.value + 2)
        if not u.SendMessageTimeoutW(h, 0x000D, ctypes.c_size_t(out.value + 1), buf, 2, 500, ctypes.byref(out)):
            return None
        return buf.value

    def _read_box(self, box: int) -> Optional[str]:
        """读输入框里的字（去掉换行）。"""
        raw = self._raw_box(box)
        return None if raw is None else raw.replace("\r", "").replace("\n", "")

    def typed_text(self) -> Optional[str]:
        box = self._text_box()
        raw = self._raw_box(box) if box else None
        return None if raw is None else raw.replace("\r\n", "\n").replace("\r", "\n")

    def new_page_keys(self) -> Tuple[str, ...]:
        box = self._text_box()
        return ("ctrl", "shift", "n") if box and self._class_name(box) == "Edit" and self.foreground_info()[1].lower() == "notepad.exe" else ()

    def in_a_box(self) -> bool:
        return bool(self._text_box()) or self._uia is not None and bool(self._uia.in_a_box())

    def focus_kind(self) -> str:
        box = self._text_box()
        if box:
            return "field" if self._class_name(box) == "Edit" and not self._place.GetWindowLongW(ctypes.c_void_p(box), -16) & 0x0004 else "text"      # 0x0004 = 能写多行
        got = self._uia.focus_marks() if self._uia is not None else None
        if not got:
            return ""
        kind, secret, marks = got
        if secret or kind == 50003 or codebox.TERMINAL.search(marks) or re.search(r"omnibox|地址(?:和搜索)?栏|address and search", marks, re.I):      # 50003 = 下拉框
            return "field"
        if codebox.EDITOR.search(marks) or codebox.NAMED.search(marks):
            return "code"
        return "page" if kind == 50030 else ""      # 50030 = 整个网页

    def clipboard(self):
        return WinClipboard()

    def drop_last(self, text: str) -> Optional[bool]:
        """收回刚写在最后的那句：一次选中、删掉，再读回来核对。中间有换行的交给退格一个个删。"""
        box = self._text_box()
        raw = self._raw_box(box) if box and text and not re.search(r"[\r\n]", text) else None
        if raw is None or not raw.endswith(text):
            return None
        size = lambda s: len(s.encode("utf-16-le")) // 2      # noqa: E731
        end = size(raw) - (0 if self._class_name(box) == "Edit" else raw.count("\r\n"))      # 新版记事本把换行算一个字，老的算两个
        u, out, h = self._place, ctypes.c_size_t(), ctypes.c_void_p(box)
        if not u.SendMessageTimeoutW(h, 0x00B1, ctypes.c_size_t(end - size(text)), ctypes.c_ssize_t(end), 2, 500, ctypes.byref(out)):
            return None
        u.SendMessageTimeoutW(h, 0x00C2, ctypes.c_size_t(1), ctypes.create_unicode_buffer(""), 2, 500, ctypes.byref(out))      # 1 = 能撤销
        if self._raw_box(box) == raw[:-len(text)]:
            return True
        u.SendMessageTimeoutW(h, 0x00B1, ctypes.c_size_t(end), ctypes.c_ssize_t(end), 2, 500, ctypes.byref(out))      # 没删成：别留着一段选中的，下一个键会把它盖掉
        return False

    def _push_keys(self, count: int) -> None:
        self._send([self._key(self._VK_NOTHING), self._key(self._VK_NOTHING, 0, KEYEVENTF_KEYUP)] * count)

    def _type_text(self, text: str):
        box = self._text_box() if text else None
        want = re.sub(r"[\r\n]", "", text)
        before = self._read_box(box) if box and want else None
        self._send_text(text)
        if before is None:
            return
        had, last, end = before.count(want), before, time.monotonic() + 1.5
        while time.monotonic() < end:
            time.sleep(0.008)
            cur = self._text_box()
            if cur and cur != box:        # 前面的 ctrl+n 这才生效：字进的是新开的那一页
                box, had, before = cur, 0, ""
            now = self._read_box(box)
            if now is None or now.count(want) > had or (now == want and now != before):
                return
            if now != last:
                last, end = now, time.monotonic() + 1.5      # 还在往里进，就接着推
            self._push_keys(2)      # 推多了反而让后面的按键排队
        if last != before or not had:      # 选中同样的字再打一遍，内容本来就不变
            raise OSError("字没有全部打进去，看截图核对，缺的补上")

    def _send_text(self, text: str):
        events = []
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                events += [self._key(VK["enter"]), self._key(VK["enter"], 0, KEYEVENTF_KEYUP)]
                continue
            for unit in utf16_units(ch):
                events += [self._key(0, unit, KEYEVENTF_UNICODE), self._key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        if events:
            self._send(events)

    @contextlib.contextmanager
    def _self_window_aside(self, cmd: ActionCommand):
        """目标点正好压在自己的悬浮窗下面：先把悬浮窗藏起来，操作完再放回（不抢焦点）。
        悬浮窗不出现在截图里（contentProtected），所以模型会正常点它下面的东西，这里保证点击真的落到下面。"""
        root = None
        if cmd.has_point and cmd.verb in ("click", "double", "focus", "type", "scroll", "drag"):
            u = self.w.user32
            try:
                hwnd = u.WindowFromPoint(POINT(int(cmd.x), int(cmd.y)))
                top = u.GetAncestor(hwnd, GA_ROOT) if hwnd else None
                if top and _is_self_title(self._window_text(top)):
                    root = top
            except Exception:
                root = None
        if root is None:
            yield
            return
        u.ShowWindow(root, SW_HIDE)
        time.sleep(0.03)
        try:
            yield
        finally:
            time.sleep(0.03)
            u.ShowWindow(root, SW_SHOWNOACTIVATE)

    def _drive(self, cmd: ActionCommand) -> str:
        with self._self_window_aside(cmd):
            return self._drive_now(cmd)

    def _drive_now(self, cmd: ActionCommand) -> str:
        self._ensure_watch()
        v = cmd.verb
        px, py = self._precise_point(cmd) if (cmd.has_point and v in ("click", "double", "focus", "type")) \
            else (cmd.x, cmd.y)
        if self.auto_front and cmd.has_point and v in ("click", "double", "focus", "type", "scroll", "drag"):
            hwnd = self.w.user32.WindowFromPoint(POINT(px, py))
            if hwnd:
                self._bring_to_front(hwnd)
                if self.last_front_raised and self.click_settle_ms > 0:
                    time.sleep(0.035)
        if v in ("click", "double", "focus"):
            count = 2 if v == "double" else 1
            held = [vk_for(k) for k in cmd.keys] if v == "click" else []   # 按住 ctrl / shift 再点：多选
            if held:
                self._send([self._key(vk, 0, 0) for vk in held])
            try:
                if cmd.has_point:
                    self._click_at(px, py, cmd.button, count)
                    return f"SendInput {v} @ {px},{py}" + "".join(f" +{k}" for k in cmd.keys if held)
            finally:
                if held:
                    self._send([self._key(vk, 0, KEYEVENTF_KEYUP) for vk in reversed(held)])
            self._click(cmd.button, count)
            return f"SendInput {v}（原地）"
        if v == "move":
            self._move_to(cmd.x, cmd.y)
            return f"SendInput move {cmd.x},{cmd.y}"
        if v == "drag":
            down, up = MOUSE_BUTTONS["left"]
            self._move_to(cmd.x, cmd.y)
            self._send([self._mouse(down)])
            time.sleep(0.08)      # 太快的拖动，文件管理器和网页都不认：按住一下、慢慢走、到了停一下再松
            w, h = self.screen_size()
            for px, py in stroke(cmd) if cmd.path else [(cmd.x + (cmd.x2 - cmd.x) * t, cmd.y + (cmd.y2 - cmd.y) * t) for t in (0.03, 0.08, 0.2, 0.35, 0.5, 0.65, 0.8, 0.92, 1.0)]:
                ax, ay = absolute_coords(px, py, w, h)
                self._send([self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay)])
                time.sleep(0.008 if cmd.path else 0.03)
            time.sleep(0.12)
            self._send([self._mouse(up)])
            return f"SendInput drag {cmd.x},{cmd.y} → {cmd.x2},{cmd.y2}"
        if v == "scroll":
            if cmd.has_point:
                self._move_to(cmd.x, cmd.y)
            vertical = cmd.direction in ("up", "down")
            sign = 1 if cmd.direction in ("up", "right") else -1
            self._send([self._mouse(MOUSEEVENTF_WHEEL if vertical else MOUSEEVENTF_HWHEEL, 0, 0, sign * WHEEL_DELTA)
                        for _ in range(cmd.amount)])
            return f"SendInput scroll {cmd.direction} {cmd.amount}"
        if v == "type":
            if cmd.has_point:
                self._click_at(px, py)
                time.sleep(TYPE_FOCUS_DELAY)
            self._type_text(cmd.text or "")
            return f"SendInput type {len(cmd.text or '')} 字"
        if v == "press":
            stuck = self._text_box()
            # 带上按键的位置码：不少网页播放器认的是它（event.code），不带的话按空格、方向键它都没反应
            seq = [self._key(vk, self.w.user32.MapVirtualKeyW(vk, 0), fl) for vk, fl in key_sequence(cmd.keys)]
            was = self.front_hwnd() if tuple(cmd.keys) == ("alt", "tab") else 0
            self._send(seq)
            if was and not self._until(lambda: self.front_hwnd() not in (0, was), 0.5):      # 按了没换成（云端真机上常这样）：自己把后面那个拿上来
                behind = next((w for w in getattr(self.scene(), "windows", []) if not w.minimized and w.hwnd != was), None)
                if behind is None or not self.bring_to_front(behind.hwnd):
                    raise OSError("没有别的窗口可以换")
            if stuck and "win" not in cmd.keys and "alt" not in cmd.keys:
                self._push_keys(3)
            return "SendInput press " + "+".join(cmd.keys)
        if v == "open":
            return self._open(cmd.text or "")
        raise BackendUnavailable(f"未知动作 {v}")

    def _is_work_window(self, hwnd, title: str) -> bool:
        return not _is_self_title(title) and self._class_name(hwnd).casefold() not in SHELL_CLASSES

    def _is_popup_of(self, root, foreground) -> bool:
        """前台软件自己弹出来的下拉列表、菜单：没有标题栏的小窗口。它已经在最上面，去“拉到前台”反而会把它关掉。"""
        u = self.w.user32
        try:
            if not foreground or int(u.GetWindowLongW(root, GWL_STYLE)) & WS_CAPTION == WS_CAPTION:
                return False
            a, b = ctypes.c_ulong(0), ctypes.c_ulong(0)
            u.GetWindowThreadProcessId(root, ctypes.byref(a))
            u.GetWindowThreadProcessId(foreground, ctypes.byref(b))
            if not a.value or a.value != b.value:
                return False
            r, f = RECT(), RECT()
            u.GetWindowRect(root, ctypes.byref(r))
            u.GetWindowRect(foreground, ctypes.byref(f))
            return (r.right - r.left) * (r.bottom - r.top) < (f.right - f.left) * (f.bottom - f.top)
        except (TypeError, ValueError, AttributeError, OSError):
            return False

    def _bring_to_front(self, hwnd) -> bool:
        u = self.w.user32
        root = u.GetAncestor(hwnd, GA_ROOT) if hwnd else None
        if not root or not self._is_work_window(root, self._window_text(root).strip()):
            return False
        if u.IsIconic(root):
            u.ShowWindow(root, SW_RESTORE)
        foreground = u.GetForegroundWindow()
        if foreground == root or self._is_popup_of(root, foreground):
            return True

        u.AllowSetForegroundWindow(ASFW_ANY)
        current_tid = self.w.kernel32.GetCurrentThreadId()
        foreground_tid = u.GetWindowThreadProcessId(foreground, None) if foreground else 0
        target_tid = u.GetWindowThreadProcessId(root, None)
        attached = []
        try:
            for tid in (foreground_tid, target_tid):
                if tid and tid != current_tid and tid not in attached and u.AttachThreadInput(current_tid, tid, True):
                    attached.append(tid)
            u.BringWindowToTop(root)
            u.SetForegroundWindow(root)
            u.SetActiveWindow(root)
        finally:
            for tid in reversed(attached):
                u.AttachThreadInput(current_tid, tid, False)

        if u.GetForegroundWindow() == root:
            return True
        # Windows 11 前台锁（后台 MCP 进程常见）：SetForegroundWindow 只闪任务栏。
        # 脉冲置顶 TOPMOST → NOTOPMOST 不需要前台权限就能把窗口实打实抬到 Z 序最顶层，且不会锁死 TopMost
        self.last_front_raised = self._pulse_topmost(root) or self.last_front_raised
        if u.GetForegroundWindow() == root:
            return True
        switch = getattr(u, "SwitchToThisWindow", None)
        if switch is not None:
            switch(root, True)
        return u.GetForegroundWindow() == root

    def _pulse_topmost(self, root) -> bool:
        u = self.w.user32
        set_pos = getattr(u, "SetWindowPos", None)
        if set_pos is None:
            return False
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
        try:
            up = set_pos(root, HWND_TOPMOST, 0, 0, 0, 0, flags)
            down = set_pos(root, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        except (OSError, ctypes.ArgumentError):
            return False
        return bool(up) and bool(down)

    def bring_to_front(self, hwnd) -> bool:
        """对外的强置前：前台切换成功，或至少已被脉冲置顶抬到 Z 序最顶层（肉眼可见）都算成功。"""
        self.last_front_raised = False
        ok = self._bring_to_front(hwnd)
        return bool(ok or self.last_front_raised)

    BROWSER_PROCS = ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium",
                     "360se", "qqbrowser", "sogouexplorer", "tabbit")

    def browser_windows(self) -> List[Tuple[int, str, str]]:
        """按 Z 序（最上面的在前）列出可见的浏览器顶层窗口 → [(hwnd, 标题, 进程名)]。"""
        u = self.w.user32
        out: List[Tuple[int, str, str]] = []

        def _cb(hwnd, _lp):
            if not u.IsWindowVisible(hwnd) or u.GetAncestor(hwnd, GA_ROOT) != hwnd:
                return True
            title = self._window_text(hwnd).strip()
            if not title or not self._is_work_window(hwnd, title):
                return True
            pid = ctypes.c_ulong()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc = self._process_name(pid.value)
            if any(b in proc.lower().replace(" ", "") for b in self.BROWSER_PROCS):
                out.append((int(hwnd), title, proc))
            return True

        u.EnumWindows(self.w.EnumProc(_cb), 0)
        return out

    def window_elements(self, hwnd: int, timeout: float = 1.0) -> ElementTable:
        """不切前台，直接读指定窗口的 UIA 元素表（如浏览器的竖排标签栏）。读不到返回空表。"""
        finder = self._uia
        if finder is None or finder.disabled or not hwnd:
            return ElementTable()
        try:
            records = finder.find(int(hwnd), timeout=timeout)
            if not records:
                return ElementTable()
            return ElementTable(records_to_elements(records, UIA_MAX_ELEMENTS, screen=self.screen_size()))
        except Exception:
            return ElementTable()

    def force_quit(self, hwnd: int) -> bool:
        """强制结束这个窗口的程序，并确认它真没了。桌面外壳和自己不碰。"""
        import psutil
        pid = ctypes.c_ulong()
        self.w.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = self._process_name(pid.value).lower()
        if not pid.value or pid.value == os.getpid() or proc in ("", "explorer.exe", "cangjievoice.exe", "dwm.exe", "applicationframehost.exe"):
            return False
        p = psutil.Process(pid.value)
        p.kill()
        psutil.wait_procs([p], timeout=3)
        return not self.w.user32.IsWindow(hwnd) or not p.is_running()

    def activate_window(self, hwnd: int) -> bool:
        return bool(self._bring_to_front(hwnd))

    def title_of(self, hwnd: int) -> str:
        return self._window_text(hwnd).strip()

    def _focus_running_window(self, target: str) -> Optional[str]:
        """找到目标应用已有的可见顶层窗口。"""
        target = target.strip()
        if apps._URL_RE.match(target) or apps._DOMAIN_RE.match(target):
            return None
        if ntpath.basename(target) != target or os.path.exists(target):
            return None
        stem, ext = ntpath.splitext(target)
        if ext.lower() in APP_TARGET_EXTENSIONS:
            target = stem
        name, kind = sites.split(target)
        site = sites.find(name)
        if kind == "web":
            return None                   # 点名要网页，就别切到软件
        if kind == "app":
            target = name
        cands = {apps.norm_key(c) for n in ((target,) if site is None else (target, *site.names)) for c in apps.candidate_names(n, "win32")}
        # 多词应用别名中的通用短词只允许精确匹配进程名，避免 code 命中 OpenCode。
        ambiguous = {"code"} if apps.norm_key(target) in {"vscode", "visualstudiocode"} else set()
        cands.discard("")
        if not cands:
            return None
        u = self.w.user32
        found = None

        def _cb(hwnd, _lp):
            nonlocal found
            if not u.IsWindowVisible(hwnd):
                return True
            title = self._window_text(hwnd).strip()
            if not title or not self._is_work_window(hwnd, title):
                return True
            t_norm = apps.norm_key(title)
            pid = ctypes.c_ulong()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc = self._process_name(pid.value)
            p_norm = apps.norm_key(ntpath.splitext(proc)[0])
            if p_norm in cands:
                found = hwnd, title
                return False
            if site is not None:
                # 又是软件又是网站的：只认它自己的软件窗口。浏览器标题里带“bilibili”的可能是某个视频，切过去等于没打开
                page = apps.norm_key(re.split(r"\s[-–—|]\s", title)[0])   # “YouTube - Chrome”：正停在它的首页，切过去就行
                if not found and (page if any(b in p_norm for b in self.BROWSER_PROCS) else t_norm) in cands:
                    found = hwnd, title
                return True
            if not found and (t_norm in cands or any(len(ck) >= 3 and ck not in ambiguous and (ck in t_norm or ck in p_norm) for ck in cands)):
                found = hwnd, title
            return True

        u.EnumWindows(self.w.EnumProc(_cb), 0)
        if not found:
            return None
        hwnd, title = found
        if self._bring_to_front(hwnd):
            return f"FocusWindow {title}"
        return f"已找到窗口 {title}，Windows 未切换前台"

    def _open(self, target: str) -> str:
        raw = target.strip()
        if not raw:
            raise OSError("open 目标不能为空")
        if self.auto_front:
            focused = self._focus_running_window(raw)
            if focused:
                if not focused.startswith("FocusWindow") and not self.last_front_raised:
                    raise OSError(focused)  # 没切到前台就是没打开，不能算成功
                return focused
        resolved = apps.default_index().resolve(raw)
        t = resolved.target or APP_ALIASES.get(raw, raw)
        if resolved.kind == "command" and t.lower().endswith((".cmd", ".bat")):
            import subprocess
            subprocess.Popen(
                ["cmd", "/c", t],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            )
            detail = f"Launch {t}"
        elif resolved.kind == "path" and os.path.isdir(t):
            from ..explorer import open_folder   # 已经开着就把那个窗口拿到最前面，不再多开一个
            r = open_folder(t)
            if not r.get("ok"):
                raise OSError(str(r.get("error") or "文件夹打不开"))
            return f"OpenFolder {t}" + ("" if r.get("brought_to_front", True) else "（打开了，但没能放到最前面）")
        else:
            os.startfile(t)  # noqa: S606  目标已经过 SafetyGate
            detail = f"ShellExecute {t}"

        app_path = resolved.kind == "path" and ntpath.splitext(t)[1].lower() in APP_TARGET_EXTENSIONS
        if self.auto_front and resolved.kind != "url" and (resolved.kind != "path" or app_path):
            stem, ext = ntpath.splitext(ntpath.basename(raw))
            focus_target = stem if ext.lower() in APP_TARGET_EXTENSIONS else raw
            deadline = time.monotonic() + OPEN_FOCUS_TIMEOUT
            while time.monotonic() < deadline:
                focused = self._focus_running_window(focus_target)
                if focused:
                    return f"{detail} → {focused}"
                time.sleep(min(OPEN_FOCUS_INTERVAL, max(0.0, deadline - time.monotonic())))
        return detail

    # -- background：PostMessageW
    def _post(self, hwnd, msg, wparam, lparam):
        if not self.w.user32.PostMessageW(hwnd, msg, wparam, lparam):
            raise OSError("PostMessageW 失败（错误码 %d）" % ctypes.get_last_error())

    def _hwnd_at(self, x, y):
        hwnd = self.w.user32.WindowFromPoint(POINT(x, y))
        if not hwnd:
            raise OSError(f"坐标 {x},{y} 下没有窗口")
        p = POINT(x, y)
        self.w.user32.ScreenToClient(hwnd, ctypes.byref(p))
        return hwnd, make_lparam(p.x, p.y)

    def _focus_hwnd(self):
        u = self.w.user32
        fg = u.GetForegroundWindow()
        tid = u.GetWindowThreadProcessId(fg, None)
        info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if u.GetGUIThreadInfo(tid, ctypes.byref(info)) and info.hwndFocus:
            return info.hwndFocus
        if not fg:
            raise OSError("没有前台窗口")
        return fg

    def _background(self, cmd: ActionCommand) -> str:
        with self._self_window_aside(cmd):
            return self._background_now(cmd)

    def _background_now(self, cmd: ActionCommand) -> str:
        v = cmd.verb
        if v == "press" and has_modifier(cmd):
            raise BackendUnavailable("background 模式不支持带修饰键的组合键（" + "+".join(cmd.keys)
                                     + "），PostMessage 无法可靠模拟修饰键，请改用 drive 模式")
        if v in ("move", "drag"):
            raise BackendUnavailable(f"background 模式不支持 {v}（需要真实光标）")
        self._ensure_watch()
        if v in ("click", "double", "focus"):
            if not cmd.has_point:
                raise BackendUnavailable("background 模式不支持原地点击，需要坐标或元素")
            px, py = self._precise_point(cmd)
            if v in ("click", "focus") and cmd.button == "left" and self._uia is not None:
                via = self._uia.invoke_at(px, py)
                if via:
                    return f"{via} {v} @ {px},{py}（纯后台零键鼠）"
            hwnd, lp = self._hwnd_at(px, py)
            down, up, dbl, mk = WM_BUTTONS[cmd.button]
            self._post(hwnd, down, mk, lp)
            self._post(hwnd, up, 0, lp)
            if v == "double":
                self._post(hwnd, dbl, mk, lp)
                self._post(hwnd, up, 0, lp)
            return f"PostMessage {v} hwnd={hwnd:#x}"
        if v == "scroll":
            x, y = (cmd.x, cmd.y) if cmd.has_point else (self.cursor_position() or (0, 0))
            hwnd = self.w.user32.WindowFromPoint(POINT(x, y))
            sign = 1 if cmd.direction in ("up", "right") else -1
            msg = WM_MOUSEWHEEL if cmd.direction in ("up", "down") else WM_MOUSEHWHEEL
            for _ in range(cmd.amount):
                self._post(hwnd, msg, wheel_wparam(sign), make_lparam(x, y))
            return f"PostMessage scroll {cmd.direction} {cmd.amount}"
        if v == "type":
            if cmd.has_point:
                px, py = self._precise_point(cmd)
                if self._uia is not None:
                    via = self._uia.set_value_at(px, py, cmd.text or "")
                    if via:
                        return f"{via} {len(cmd.text or '')} 字 @ {px},{py}（纯后台零键鼠）"
                hwnd, lp = self._hwnd_at(px, py)
                down, up, _, mk = WM_BUTTONS["left"]
                self._post(hwnd, down, mk, lp)
                self._post(hwnd, up, 0, lp)
            else:
                hwnd = self._focus_hwnd()
            for unit in utf16_units((cmd.text or "").replace("\r\n", "\n").replace("\n", "\r")):
                self._post(hwnd, WM_CHAR, unit, 1)
            return f"PostMessage type {len(cmd.text or '')} 字 hwnd={hwnd:#x}"
        if v == "press":
            hwnd = self._focus_hwnd()
            vk = vk_for(cmd.keys[-1])
            scan = self.w.user32.MapVirtualKeyW(vk, 0)
            ext = (1 << 24) if vk in EXTENDED else 0
            self._post(hwnd, WM_KEYDOWN, vk, 1 | (scan << 16) | ext)
            self._post(hwnd, WM_KEYUP, vk, 1 | (scan << 16) | ext | (1 << 30) | (1 << 31))
            return f"PostMessage press {cmd.keys[-1]} hwnd={hwnd:#x}"
        if v == "open":
            return self._open(cmd.text or "")
        raise BackendUnavailable(f"未知动作 {v}")

    def doctor(self):
        d = super().doctor()
        if self.available():
            d["screen"] = "%dx%d" % self.screen_size()
            title, proc = self.foreground()
            d["foreground_process"] = proc
        d["modes"] = ["dry-run", "background(PostMessageW)", "drive(SendInput)", "guide"]
        d["cursor_glide_ms"] = self.cursor_glide_ms
        d["restore_cursor"] = self.restore_cursor
        d["auto_front"] = self.auto_front
        d["uia"] = ("disabled" if self._uia is None else
                    {"timeout_ms": round(self._uia.timeout * 1000), "disabled": self._uia.disabled,
                     "last_error": self._uia.last_error, "stats": dict(self._uia.stats)})
        d["emergency_stop"] = "0.6 秒内双击 Esc"
        return d


_FRONT_BACKEND: Optional[WindowsBackend] = None


def bring_hwnd_to_front(hwnd) -> bool:
    """可复用的窗口强置前（供 explorer.open_folder 等调用）：SW_RESTORE + AttachThreadInput + BringWindowToTop +
    SetForegroundWindow，被前台锁拦住时再脉冲置顶（HWND_TOPMOST → HWND_NOTOPMOST）+ SwitchToThisWindow 兜底。
    非 Windows 或任何异常返回 False。"""
    global _FRONT_BACKEND
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        if _FRONT_BACKEND is None:
            _FRONT_BACKEND = WindowsBackend(uia=False, auto_front=True)
        return _FRONT_BACKEND.bring_to_front(hwnd)
    except Exception:
        return False
