"""macOS 后端：Quartz（CoreGraphics，经 ctypes）注入鼠标键盘 + screencapture / osascript。

- 截屏：优先 CGDisplayCreateImage（ctypes 直接读 BGRA 像素），失败时退回 `screencapture -x -m -t bmp`
  （再不行用 png）。Retina 屏截图是物理像素，Quartz 事件坐标是“点”，两者比例 scale 自动换算。
- 前台窗口 / 元素表 / 窗口和标签页清单：装了 pyobjc 时直接问系统（macnative.py，几毫秒到几十毫秒）；
  没装时退回 osascript 调 System Events（慢，只看得到第一层）。都需要“辅助功能”权限；AXSecureTextField 标为敏感。
- drive 模式：CGEventCreateMouseEvent / CGEventCreateKeyboardEvent / CGEventKeyboardSetUnicodeString /
  CGEventCreateScrollWheelEvent2（非可变参数版本，ctypes 在 arm64 上调用可变参数函数不可靠）。
- 自己的鼠标（_ghost / hold）：事件用 CGEventPostToPid 直接交给目标窗口，他的光标不动、最前面的窗口不换，被盖住也行；
  网页里要看“鼠标键是不是真按着”的拖动寄过去不认，同样的一拖再来一遍才借真鼠标。
- background 模式：macOS 没有不抢焦点、可靠投递输入到后台窗口的公开接口，显式报不支持（由基类给出说明）。
- 急停：后台线程轮询 CGEventSourceKeyState(kVK_Escape)，0.6 秒内连按两次 Esc 即急停。

模块在任何系统上都能安全导入：框架只在 macOS 上、首次使用时加载。
"""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

from .. import apps, labels, window_words
from ..protocol import ActionCommand, ElementTable, Platform, ScreenFrame, UIElement
from ..scene import MAX_TABS, MAX_WINDOWS, Scene, TabInfo, WindowInfo, tab_title
from .base import BackendUnavailable, DesktopBackend, DoubleTapDetector, EscWatch, decode_image, encode_png_rgb, is_sensitive_field, which, stroke, thin, way, rest  # noqa: F401  PNG 改为按需编码（ScreenFrame.ensure_png）

IS_MACOS = sys.platform == "darwin"
EVENT_MARK = 0x43414E47      # 自己发的键鼠事件都盖这个戳
_NATIVE = None


def native():
    """macnative 模块；没装 pyobjc 或 AV_MAC_NATIVE=0 时返回 None，走 osascript 老路。"""
    global _NATIVE
    if _NATIVE is None:
        _NATIVE = False
        if IS_MACOS and os.environ.get("AV_MAC_NATIVE", "1") != "0":
            try:
                from . import macnative
                _NATIVE = macnative
            except ImportError:
                pass
    return _NATIVE or None

# ---------------------------------------------------------------- 常量
# CGEventType
EV_LEFT_DOWN, EV_LEFT_UP, EV_RIGHT_DOWN, EV_RIGHT_UP, EV_MOVED, EV_LEFT_DRAGGED = 1, 2, 3, 4, 5, 6
EV_OTHER_DOWN, EV_OTHER_UP = 25, 26
MOUSE_EVENTS = {"left": (EV_LEFT_DOWN, EV_LEFT_UP, 0), "right": (EV_RIGHT_DOWN, EV_RIGHT_UP, 1),
                "middle": (EV_OTHER_DOWN, EV_OTHER_UP, 2)}
K_CG_HID_EVENT_TAP = 0
K_CG_MOUSE_EVENT_CLICK_STATE = 1
K_CG_SCROLL_UNIT_LINE = 1
K_CG_EVENT_SOURCE_COMBINED = 0
FLAG_MASK = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000, "win": 0x100000}
MAX_UNICODE_PER_EVENT = 20

# kVK_* 虚拟键码（与键盘布局无关的物理键位，按 ANSI 布局）
KEYCODES: Dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "+": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
    "i": 34, "p": 35, "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
    "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "backspace": 51, "esc": 53,
    "cmd": 55, "win": 55, "shift": 56, "capslock": 57, "alt": 58, "ctrl": 59,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101,
    "f10": 109, "f11": 103, "f12": 111, "home": 115, "pageup": 116, "delete": 117, "end": 119,
    "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
}
KVK_ESCAPE = 53


def keycode_for(key: str) -> int:
    k = key.lower()
    if k not in KEYCODES:
        raise ValueError(f"macOS 不认识的按键：{key}")
    return KEYCODES[k]


def key_plan(keys) -> Tuple[int, int]:
    """组合键 → (主键 keycode, 修饰键 flags)。只有修饰键时主键就是最后一个修饰键本身。"""
    keys = [k.lower() for k in keys]
    flags = 0
    for k in keys[:-1]:
        if k not in FLAG_MASK:
            raise ValueError(f"不是修饰键：{k}")
        flags |= FLAG_MASK[k]
    return keycode_for(keys[-1]), flags


def utf16_chunks(text: str, size: int = MAX_UNICODE_PER_EVENT) -> List[List[int]]:
    data = text.encode("utf-16-le")
    units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
    out, i = [], 0
    while i < len(units):
        j = min(len(units), i + size)
        if 0xD800 <= units[j - 1] <= 0xDBFF and j < len(units):  # 不把代理对拆到两个事件里
            j -= 1
        out.append(units[i:j])
        i = j
    return out


def bgra_to_rgb(buf: bytes, width: int, height: int, bytes_per_row: int) -> np.ndarray:
    rows = np.frombuffer(buf, dtype=np.uint8, count=bytes_per_row * height).reshape(height, bytes_per_row)
    return np.ascontiguousarray(rows[:, :width * 4].reshape(height, width, 4)[..., 2::-1])


# ---------------------------------------------------------------- 元素表（osascript）
AX_SCRIPT = r'''
set out to ""
tell application "System Events"
  set p to first application process whose frontmost is true
  set out to "APP" & tab & (name of p) & linefeed
  try
    set w to front window of p
    set wn to ""
    try
      set wn to (name of w) as text
    end try
    set sr to ""
    try
      set sr to (subrole of w) as text
    end try
    set out to out & "WIN" & tab & wn & tab & sr & linefeed
    repeat with e in (UI elements of w)
      try
        set r to (role of e) as text
        set n to ""
        try
          set n to (name of e) as text
        end try
        if n is "missing value" or n is "" then
          try
            set n to (description of e) as text
          end try
        end if
        set en to true
        try
          set en to enabled of e
        end try
        set {x, y} to position of e
        set {ww, hh} to size of e
        set out to out & "EL" & tab & r & tab & n & tab & x & tab & y & tab & ww & tab & hh & tab & en & linefeed
      end try
    end repeat
  end try
end tell
return out
'''

AX_ROLES = {"axtextfield": ("edit", False, False), "axsecuretextfield": ("edit", True, False),
            "axtextarea": ("edit", False, True), "axsearchfield": ("searchbox", False, False),
            "axcombobox": ("combobox", False, False), "axbutton": ("button", False, False),
            "axcheckbox": ("checkbox", False, False), "axradiobutton": ("radio", False, False),
            "axpopupbutton": ("button", False, False), "axmenubutton": ("button", False, False),
            "axlink": ("link", False, False), "axtabgroup": ("list", False, False)}


FG_SCRIPT = r'''
tell application "System Events"
  set p to first application process whose frontmost is true
  set t to ""
  try
    set t to (name of front window of p) as text
  end try
  return (name of p) & tab & t
end tell
'''


def parse_fg_line(text: str) -> Tuple[str, str]:
    """FG_SCRIPT 输出 "应用\t窗口标题" → (标题, 应用)。"""
    app, _, title = (text or "").strip("\r\n").partition("\t")
    return title.strip(), app.strip()


NOT_IN_FRONT = "（打开了，但没能放到最前面）"


def activate_script(target: str) -> str:
    """将应用名或 .app 路径作为 AppleScript 字符串传给 activate。"""
    name = target.replace("\\", "\\\\").replace('"', r'\"').replace("\r", r"\r").replace("\n", r"\n")
    return f'tell application "{name}" to activate'


def physical_size(logical_w: float, logical_h: float, scale: float) -> Tuple[int, int]:
    """“点”尺寸 × Retina 比例 → 物理像素尺寸。"""
    s = scale if scale and scale > 0 else 1.0
    return int(round(logical_w * s)), int(round(logical_h * s))


def parse_ax_lines(text: str, scale: float = 1.0) -> Tuple[str, str, List[UIElement]]:
    """解析 AX_SCRIPT 输出 → (应用名, 窗口标题, 元素列表)。坐标从“点”换算成像素。纯函数，可离线测试。"""
    app, title, popup, found = "", "", False, []
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if parts[0] == "APP" and len(parts) >= 2:
            app = parts[1].strip()
        elif parts[0] == "WIN" and len(parts) >= 2:
            title = parts[1].strip()
            sub = parts[2].strip().lower() if len(parts) > 2 else ""
            popup = sub in ("axdialog", "axsystemdialog", "axfloatingwindow", "axsheet")
        elif parts[0] == "EL" and len(parts) >= 7:
            role_info = AX_ROLES.get(parts[1].strip().lower())
            if role_info is None:
                continue
            role, sensitive, multiline = role_info
            try:
                x, y, w, h = (float(v) for v in parts[3:7])
            except ValueError:
                continue
            if w <= 0 or h <= 0:
                continue
            name = parts[2].strip()
            if name == "missing value":
                name = ""
            sensitive = sensitive or is_sensitive_field(role, name)
            enabled = parts[7].strip().lower() != "false" if len(parts) > 7 else True
            bounds = (int(round(x * scale)), int(round(y * scale)), int(round(w * scale)), int(round(h * scale)))
            found.append(UIElement(len(found) + 1, role, name, bounds, sensitive=sensitive, popup=popup,
                                   enabled=enabled, multiline=multiline))
    return app, title, found


# ---------------------------------------------------------------- Quartz（ctypes）
class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


class _Quartz:
    posted_at = 0.0      # 自己最近一次发键鼠事件的时刻

    def __init__(self):
        if not IS_MACOS:
            raise BackendUnavailable("macOS 后端只能在 macOS 上运行")
        cg_path = ctypes.util.find_library("CoreGraphics") or \
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        cf_path = ctypes.util.find_library("CoreFoundation") or \
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        self.cg = ctypes.cdll.LoadLibrary(cg_path)
        self.cf = ctypes.cdll.LoadLibrary(cf_path)
        vp, u32, i32, u16, u64 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint16, ctypes.c_uint64
        sigs = [
            ("CGMainDisplayID", u32, []), ("CGDisplayBounds", CGRect, [u32]),
            ("CGDisplayPixelsWide", ctypes.c_size_t, [u32]), ("CGDisplayPixelsHigh", ctypes.c_size_t, [u32]),
            ("CGEventCreateMouseEvent", vp, [vp, u32, CGPoint, u32]),
            ("CGEventCreateKeyboardEvent", vp, [vp, u16, ctypes.c_bool]),
            ("CGEventKeyboardSetUnicodeString", None, [vp, ctypes.c_ulong, ctypes.POINTER(u16)]),
            ("CGEventSetFlags", None, [vp, u64]), ("CGEventPost", None, [u32, vp]),
            ("CGEventSetIntegerValueField", None, [vp, u32, ctypes.c_int64]),
            ("CGEventCreateScrollWheelEvent2", vp, [vp, u32, u32, i32, i32, i32]),
            ("CGEventCreate", vp, [vp]), ("CGEventGetLocation", CGPoint, [vp]),
            ("CGWarpMouseCursorPosition", i32, [CGPoint]), ("CGEventPostToPid", None, [i32, vp]), ("CGEventSetLocation", None, [vp, CGPoint]),
            ("CGAssociateMouseAndMouseCursorPosition", i32, [ctypes.c_bool]),
            ("CGEventSourceKeyState", ctypes.c_bool, [u32, u16]),
            ("CGEventSourceSecondsSinceLastEventType", ctypes.c_double, [i32, u32]),
            ("CGDisplayCreateImage", vp, [u32]), ("CGDisplayCreateImageForRect", vp, [u32, CGRect]), ("CGWindowListCreateImage", vp, [CGRect, u32, u32, u32]), ("CGImageGetWidth", ctypes.c_size_t, [vp]),
            ("CGImageGetHeight", ctypes.c_size_t, [vp]), ("CGImageGetBytesPerRow", ctypes.c_size_t, [vp]),
            ("CGImageGetBitsPerPixel", ctypes.c_size_t, [vp]), ("CGImageGetDataProvider", vp, [vp]),
            ("CGDataProviderCopyData", vp, [vp]), ("CGImageRelease", None, [vp]),
        ]
        for name, res, args in sigs:
            f = getattr(self.cg, name)
            f.restype, f.argtypes = res, args
        for name, res, args in [("CFRelease", None, [vp]), ("CFDataGetBytePtr", ctypes.POINTER(ctypes.c_ubyte), [vp]),
                                ("CFDataGetLength", ctypes.c_long, [vp])]:
            f = getattr(self.cf, name)
            f.restype, f.argtypes = res, args

        self.can_give = hasattr(self.cg, "CGEventSetWindowLocation")      # 系统没写进文档的一个：哪天没了，就退回用真鼠标
        if self.can_give:
            self.cg.CGEventSetWindowLocation.restype, self.cg.CGEventSetWindowLocation.argtypes = None, [vp, CGPoint]

    def wake(self, pid: int, num: int, on: bool) -> bool:
        """跟这个软件说“你正在用” / “不用了”。只是跟它说，最前面是谁、键盘归谁都不变。"""
        if self._sky is None:
            try:
                sky, app = ctypes.CDLL("/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight"), ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
                self._sky = sky.SLPSPostEventRecordTo, app.GetProcessForPID
            except (OSError, AttributeError):
                self._sky = ()
        if not self._sky:
            return False
        who, note = (ctypes.c_uint32 * 2)(), (ctypes.c_uint8 * 0xF8)()
        if self._sky[1](ctypes.c_int32(pid), who) != 0:
            return False
        note[4], note[8], note[0x8A] = 0xF8, 0x0D, 1 if on else 2
        note[0x3C:0x40] = list(int(num).to_bytes(4, "little"))
        return self._sky[0](who, note) == 0

    _sky = None

    def give(self, event, to: dict, at: Optional[CGPoint]) -> None:
        """把一个事件直接交给某个软件的某个窗口，不经过系统的鼠标键盘。"""
        if not event:
            raise OSError("CGEvent 创建失败（检查“辅助功能”权限）")
        try:
            f = self.cg.CGEventSetIntegerValueField
            f(event, 42, EVENT_MARK)
            if at is not None:
                for k in (51, 91, 92):      # 事件是给哪个窗口的、指针底下是哪个窗口、哪个窗口来接：少一个，网页就收不到
                    f(event, k, to["num"])
                self.cg.CGEventSetWindowLocation(event, CGPoint(at.x - to["box"][0], at.y - to["box"][1]))
            self.cg.CGEventPostToPid(to["pid"], event)
        finally:
            self.cf.CFRelease(event)

    def post(self, event):
        if not event:
            raise OSError("CGEvent 创建失败（检查“辅助功能”权限）")
        try:
            self.cg.CGEventSetIntegerValueField(event, 42, EVENT_MARK)      # 42 = kCGEventSourceUserData
            self.cg.CGEventPost(K_CG_HID_EVENT_TAP, event)
            self.posted_at = time.monotonic()
        finally:
            self.cf.CFRelease(event)


# 方向键、翻页键、F 键在真键盘上本来就带着的标记（fn、小键盘）
_NATURAL = {**{k: 0xA00000 for k in (123, 124, 125, 126)}, **{k: 0x800000 for k in (114, 115, 116, 117, 119, 121, 122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111)}}
_QZ: Optional[_Quartz] = None


def quartz() -> _Quartz:
    global _QZ
    if _QZ is None:
        _QZ = _Quartz()
    return _QZ


# ---------------------------------------------------------------- 后端
class MacOSBackend(DesktopBackend):
    name = "macos"
    platform = Platform.MACOS
    accessibility = "ax"

    def __init__(self, esc_window: float = 0.6, osascript_timeout: float = 4.0, restore_cursor: Optional[bool] = None,
                 auto_front: Optional[bool] = None):
        self._esc = DoubleTapDetector(esc_window)
        self._watch = EscWatch(self._esc)
        self.osascript_timeout = osascript_timeout
        self.restore_cursor = (os.environ.get("AV_RESTORE_CURSOR", "1").strip().lower() not in ("0", "false", "no", "off")
                               if restore_cursor is None else bool(restore_cursor))
        self.auto_front = os.environ.get("AV_AUTO_FRONT", "1") != "0" if auto_front is None else bool(auto_front)
        self._scale = 1.0
        self._last_ax: Optional[Tuple[float, Tuple[str, str, List[UIElement]]]] = None
        self._last_fg: Optional[Tuple[float, Tuple[str, str]]] = None
        self._pixel_size: Optional[Tuple[int, int]] = None
        self._old_box: Dict[int, Tuple[float, float, float, float]] = {}      # 放大、摆到半边之前的位置，“恢复”时用

    def available(self) -> bool:
        if not IS_MACOS:
            return False
        try:
            quartz()
            return True
        except (OSError, AttributeError, BackendUnavailable):
            return which("screencapture") is not None and which("osascript") is not None

    @property
    def q(self) -> _Quartz:
        return quartz()

    def _require(self):
        if not IS_MACOS:
            raise BackendUnavailable("macOS 后端只能在 macOS 上运行")

    # -- 尺寸与坐标
    def logical_size(self) -> Tuple[float, float]:
        r = self.q.cg.CGDisplayBounds(self.q.cg.CGMainDisplayID())
        return r.size.width, r.size.height

    def _to_points(self, x: float, y: float) -> CGPoint:
        s = self._scale or 1.0
        return CGPoint(x / s, y / s)

    # -- 截屏
    def _grab_quartz(self) -> np.ndarray:
        q = self.q
        img = q.cg.CGDisplayCreateImage(q.cg.CGMainDisplayID())
        if not img:
            raise OSError("CGDisplayCreateImage 失败（检查“屏幕录制”权限）")
        try:
            w, h = q.cg.CGImageGetWidth(img), q.cg.CGImageGetHeight(img)
            bpr, bpp = q.cg.CGImageGetBytesPerRow(img), q.cg.CGImageGetBitsPerPixel(img)
            if bpp != 32:
                raise OSError(f"不支持的像素格式：{bpp} bit")
            data = q.cg.CGDataProviderCopyData(q.cg.CGImageGetDataProvider(img))
            if not data:
                raise OSError("CGDataProviderCopyData 失败")
            try:
                n = q.cf.CFDataGetLength(data)
                buf = ctypes.string_at(q.cf.CFDataGetBytePtr(data), n)
            finally:
                q.cf.CFRelease(data)
            return bgra_to_rgb(buf, w, h, bpr)
        finally:
            q.cg.CGImageRelease(img)

    def glimpse(self, wide: int = 480):
        q, k = self.q, 1.0
        if self._kept is not None and self._scale and self._above()[1]:      # 盖住了：外面那圈一秒换一次，平时只截它自己
            if self._behind is None or time.monotonic() - self._behind[0] > 1.0:
                self._behind = (time.monotonic(), np.zeros((1, 1), np.uint8), 1)
                kept, self._kept = self._kept, None
                try:
                    self._behind = (time.monotonic(), *self.glimpse(wide))
                finally:
                    self._kept = kept
            _, gray, step = self._behind
            return self._own_view(gray.copy(), self._scale / step), step
        img = None
        if self._scale and self._scale >= 2:      # 高分屏：直接要一半大的，截一次从四十几毫秒降到二十几
            img = q.cg.CGWindowListCreateImage(q.cg.CGDisplayBounds(q.cg.CGMainDisplayID()), 1, 0, 1 << 4)
            k = self._scale
        if not img:
            img, k = q.cg.CGDisplayCreateImage(q.cg.CGMainDisplayID()), 1.0
        if not img:
            raise OSError("CGDisplayCreateImage 失败（检查“屏幕录制”权限）")
        data = None
        try:
            w, h, row = q.cg.CGImageGetWidth(img), q.cg.CGImageGetHeight(img), q.cg.CGImageGetBytesPerRow(img)
            data = q.cg.CGDataProviderCopyData(q.cg.CGImageGetDataProvider(img))
            if not data or q.cg.CGImageGetBitsPerPixel(img) != 32:
                return super().glimpse(wide)
            n = q.cf.CFDataGetLength(data)
            raw = np.ctypeslib.as_array(ctypes.cast(q.cf.CFDataGetBytePtr(data), ctypes.POINTER(ctypes.c_uint8)), (n,))
            green = raw[:row * h].reshape(h, row)[:, 1:w * 4:4]      # 直接看原始画面，不抄出来
            gray, step = thin(green, wide)
            return gray, round(step * k)
        finally:
            if data:
                q.cf.CFRelease(data)
            q.cg.CGImageRelease(img)

    def _grab_screencapture(self) -> np.ndarray:
        if which("screencapture") is None:
            raise BackendUnavailable("找不到 screencapture")
        fd, path = tempfile.mkstemp(prefix="desktop-cap-", suffix=".img")
        os.close(fd)
        try:
            last = None
            for fmt in ("bmp", "png"):
                r = subprocess.run(["screencapture", "-x", "-m", "-t", fmt, path], capture_output=True, timeout=10)
                if r.returncode != 0:
                    last = OSError("screencapture 失败：" + r.stderr.decode("utf-8", "replace").strip())
                    continue
                with open(path, "rb") as f:
                    data = f.read()
                try:
                    return decode_image(data)
                except ValueError as e:
                    last = e
            raise OSError(f"截图解码失败：{last}")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(path)

    def grab(self) -> np.ndarray:
        self._require()
        try:
            px = self._grab_quartz()
        except (OSError, AttributeError, BackendUnavailable):
            px = self._grab_screencapture()
        try:
            lw, _ = self.logical_size()
            self._scale = px.shape[1] / lw if lw else 1.0
        except (OSError, AttributeError, BackendUnavailable):
            self._scale = 1.0
        return self._own_view(px, self._scale)

    def strip(self, top: int, bottom: int) -> Optional[np.ndarray]:
        """只截从第 top 行到第 bottom 行这一条（整屏宽）：手在路上时一直盯着看，截整屏要六七十毫秒，这样二三十。截不了、它被别的窗口挡着就返回 None。"""
        q, k = self.q, self._scale or 1.0
        if self._kept is not None and self._above()[1]:
            return None
        lw, lh = self.logical_size()
        y0, y1 = int(top // k), min(int(lh), int(-(-bottom // k)))
        img = q.cg.CGDisplayCreateImageForRect(q.cg.CGMainDisplayID(), CGRect(CGPoint(0, y0), CGSize(lw, y1 - y0)))
        if not img:
            return None
        try:
            w, h, row = q.cg.CGImageGetWidth(img), q.cg.CGImageGetHeight(img), q.cg.CGImageGetBytesPerRow(img)
            if q.cg.CGImageGetBitsPerPixel(img) != 32 or h != round((y1 - y0) * k):
                return None
            data = q.cg.CGDataProviderCopyData(q.cg.CGImageGetDataProvider(img))
            if not data:
                return None
            try:
                px = bgra_to_rgb(ctypes.string_at(q.cf.CFDataGetBytePtr(data), q.cf.CFDataGetLength(data)), w, h, row)
            finally:
                q.cf.CFRelease(data)
        finally:
            q.cg.CGImageRelease(img)
        a = top - round(y0 * k)
        return px[a:a + bottom - top]

    # -- 认准一个窗口：他把别的窗口盖上来，这边照样看得见它、点得着它
    _kept: Optional[tuple] = None      # (进程, 软件名, 窗口, 窗口编号)
    _awake = False                     # 跟它说过“你正在用”了
    _behind = None                     # 盯着看时，它外面那一圈的旧画面：(什么时候, 灰度, 隔几点取, 比例)
    _hidden = (0.0, None)              # 上次看它被挡着没有：(什么时候, 它的位置和压在它上面的那些)

    def hold(self, hwnd: int) -> bool:
        n, was = native(), self._kept
        if was is not None and n is not None and n.front_app()[0] != was[0]:
            self.q.wake(was[0], was[3], False)
        self._kept, self._hidden, self._behind, self._last_fg, self._last_ax = None, (0.0, None), None, None, None
        if n is None:
            return False
        n.HELD = 0
        item = n.HANDLES.get(hwnd) if hwnd else None
        if item is None or not getattr(self.q, "can_give", False):      # 送不进去就别认准：不然点的是他正在用的窗口
            return False
        pid, el = item
        num, box = n.window_number(el), n.box_of(el)
        if not num and box:
            num = next((w["num"] for w in n.onscreen_windows() if w["pid"] == pid and all(abs(a - b) <= 3 for a, b in zip(w["box"], box))), 0)
        if not num:
            return False
        self._kept, n.HELD = (pid, n.app_name(pid), el, num), pid
        self._awake = n.front_app()[0] == pid
        return True

    def _rouse(self, box: Tuple[float, ...]) -> None:
        """没在最前面的软件，键按得进去，字却写不进框里：先告诉它“你正在用”。只跟它一个说，他那边照样在他手里。
        刚说完的第一下点击会被它吃掉，所以先往窗口外面空点一下。"""
        pid, _, _, num = self._kept
        if native().front_app()[0] == pid:
            self._awake = True
        elif not self._awake:
            self._awake = self.q.wake(pid, num, True)
            time.sleep(0.1)
            to = {"pid": pid, "num": num, "box": (0.0, 0.0, 0.0, 0.0)}
            for kind in (EV_LEFT_DOWN, EV_LEFT_UP):
                self.q.give(self.q.cg.CGEventCreateMouseEvent(None, kind, CGPoint(-1, -1), 0), to, CGPoint(-1, -1))
            time.sleep(0.05)

    def _above(self) -> Tuple[Optional[tuple], list]:
        """(它的位置, 压在它上面的那些窗口的位置)，单位是点。0.2 秒内不重问：盯着看的时候一秒要用三十次。"""
        at, got = self._hidden
        if got is not None and time.monotonic() - at < 0.2:
            return got
        ws = native().onscreen_windows()
        i = next((i for i, w in enumerate(ws) if w["num"] == self._kept[3]), None)
        if i is None:
            got = (None, [])
        else:
            x, y, w, h = ws[i]["box"]
            got = (x, y, w, h), [o["box"] for o in ws[:i] if min(x + w, o["box"][0] + o["box"][2]) - max(x, o["box"][0]) > 2 and min(y + h, o["box"][1] + o["box"][3]) - max(y, o["box"][1]) > 2]
        self._hidden = (time.monotonic(), got)
        return got

    def covered(self, x: int, y: int) -> bool:
        if self._kept is None:
            return False
        p = self._to_points(x, y)
        return any(b[0] <= p.x < b[0] + b[2] and b[1] <= p.y < b[1] + b[3] for b in self._above()[1])

    def busy_here(self) -> bool:
        n = native()
        if self._kept is None or n is None:
            return True
        pid = n.front_app()[0]
        return pid == self._kept[0] and n.front_window(pid) == self._kept[2]

    def _own_view(self, px: np.ndarray, k: float) -> np.ndarray:
        """整屏的图里，它被挡住的话换成它自己的画面，位置不变。k 是一个点有几个像素。没被挡着就原样返回。"""
        if self._kept is None:
            return px
        box, above = self._above()
        if box is None or not above:
            return px
        q = self.q
        img = q.cg.CGWindowListCreateImage(CGRect(CGPoint(float("inf"), float("inf")), CGSize(0, 0)), 8, self._kept[3], 1 | (1 << 4 if k <= 1 else 1 << 3))      # 只要这一个窗口，不带影子
        if not img:
            return px
        data = None
        try:
            w, h, row = q.cg.CGImageGetWidth(img), q.cg.CGImageGetHeight(img), q.cg.CGImageGetBytesPerRow(img)
            data = q.cg.CGDataProviderCopyData(q.cg.CGImageGetDataProvider(img))
            if not data or q.cg.CGImageGetBitsPerPixel(img) != 32 or w < 2 or h < 2:
                return px
            raw = np.ctypeslib.as_array(ctypes.cast(q.cf.CFDataGetBytePtr(data), ctypes.POINTER(ctypes.c_uint8)), (q.cf.CFDataGetLength(data),))[:row * h].reshape(h, row)[:, :w * 4].reshape(h, w, 4)
            x0, y0, x1, y1 = [int(round(v * k)) for v in (box[0], box[1], box[0] + box[2], box[1] + box[3])]
            l, t, r, b = max(0, x0), max(0, y0), min(px.shape[1], x1), min(px.shape[0], y1)
            if r <= l or b <= t:
                return px
            xs, ys = (np.arange(l, r) - x0) * w // max(1, x1 - x0), (np.arange(t, b) - y0) * h // max(1, y1 - y0)
            part = raw[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1] if w == x1 - x0 and h == y1 - y0 else raw[ys][:, xs]
            px = px if px.flags.writeable else px.copy()
            px[t:b, l:r] = part[..., 2::-1] if px.ndim == 3 else part[..., 1]
            return px
        finally:
            if data:
                q.cf.CFRelease(data)
            q.cg.CGImageRelease(img)

    def capture(self) -> ScreenFrame:
        # 截屏（约 80 毫秒）和读控件（约 150 毫秒）同时做；读好的控件留着，紧接着的 elements() 直接用
        ax = threading.Thread(target=self._ax_ahead, name="ax-ahead", daemon=True)
        ax.start()
        px = self.grab()
        ax.join(2.0)
        title, proc = self.foreground()
        h, w = px.shape[:2]
        self._pixel_size = (w, h)
        return ScreenFrame(w, h, pixels=px, png=None, platform=Platform.MACOS,
                           window_title=title, process_name=proc)

    def _ax_ahead(self) -> None:
        with contextlib.suppress(Exception):
            self._ax(0.0)

    # -- 前台窗口与元素
    def _ax(self, max_age: float = 0.3) -> Tuple[str, str, List[UIElement]]:
        now = time.monotonic()
        if self._last_ax and now - self._last_ax[0] <= max_age:
            return self._last_ax[1]
        self._require()
        parsed = self._ax_native()
        if parsed is not None:
            self._last_ax = (now, parsed)
            return parsed
        try:
            r = subprocess.run(["osascript", "-e", AX_SCRIPT], capture_output=True, timeout=self.osascript_timeout)
            out = r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        parsed = parse_ax_lines(out, self._scale)
        self._last_ax = (now, parsed)
        return parsed

    def _ax_native(self) -> Optional[Tuple[str, str, List[UIElement]]]:
        """最前面窗口的控件（整棵树）。没装 pyobjc 返回 None；没给权限时只有软件名。"""
        n = native()
        if n is None:
            return None
        pid, app, win = self._front(n)
        if not pid:
            return "", "", []
        n.wake_web(pid, app)
        if win is None:
            return app, "", []
        w, h = self.logical_size()
        s, out, texts, frames, boxes = self._scale or 1.0, [], [], [], {}
        px = lambda b: tuple(round(v * s) for v in b)      # noqa: E731
        for k in n.walk(win, (w, h), texts=texts, frames=frames):
            out.append(UIElement(len(out) + 1, k.role, k.name, px(k.box),
                                 sensitive=k.secure or is_sensitive_field(k.role, k.name), popup=k.popup, enabled=k.enabled,
                                 multiline=k.multiline, value=k.value, hint=k.hint))
            if k.el is not None:
                boxes[k.role, out[-1].bounds] = k.el
        self._boxes = boxes
        labels.named(out, [(t, px(b)) for t, b in texts], [(t, px(b)) for t, b in frames])
        return app, n.window_title(win), out

    _boxes: Dict[tuple, object] = {}      # 上一张元素表里能填能勾的：(角色, 位置) → 它本身

    def box_text(self, el: UIElement) -> Optional[str]:
        n = native()
        if n is None or el.sensitive or not n.trusted():
            return None
        for again in (False, True):      # 网页重画过，原来那个就不在了：重看一遍，位置一样的才算
            if again:
                self._ax(0.0)
            it = self._boxes.get((el.role, tuple(el.bounds)))
            here, text = n.box_text(it, el.role) if it is not None else (False, None)
            if here:
                return text
        return None

    def foreground(self) -> Tuple[str, str]:
        if native() is not None:
            return self.foreground_info()
        app, title, _ = self._ax()
        return title, app

    def front_pid(self) -> int:
        n = native()
        return self._front(n, False)[0] if n is not None else 0

    def _front(self, n, window: bool = True) -> Tuple[int, str, object]:
        """(进程, 软件名, 窗口)：认准了就是那个窗口，没认准就是最前面的。"""
        if self._kept is not None:
            return self._kept[:3]
        pid, app = n.front_app()
        return pid, app, n.front_window(pid) if pid and window else None

    def foreground_info(self) -> Tuple[str, str]:
        """只问前台应用名和窗口标题（不遍历元素、不截屏），0.3 秒内复用。"""
        now = time.monotonic()
        n = native()
        if self._last_fg and now - self._last_fg[0] <= (0.05 if n is not None else 0.3):
            return self._last_fg[1]
        self._require()
        if n is not None:
            pid, app, win = self._front(n)
            info = (n.window_title(win) if pid else "", app)
            self._last_fg = (now, info)
            return info
        try:
            r = subprocess.run(["osascript", "-e", FG_SCRIPT], capture_output=True, timeout=self.osascript_timeout)
            info = parse_fg_line(r.stdout.decode("utf-8", "replace")) if r.returncode == 0 else ("", "")
        except (OSError, subprocess.TimeoutExpired):
            info = ("", "")
        self._last_fg = (now, info)
        return info

    def screen_size(self) -> Optional[Tuple[int, int]]:
        """主屏物理像素尺寸：截过图就用截图尺寸，否则用 CGDisplayMode 的像素宽高，再退回 点×比例。"""
        if self._pixel_size:
            return self._pixel_size
        if not IS_MACOS:
            return None
        try:
            cg = self.q.cg
            for name, res, args in (("CGDisplayCopyDisplayMode", ctypes.c_void_p, [ctypes.c_uint32]),
                                    ("CGDisplayModeGetPixelWidth", ctypes.c_size_t, [ctypes.c_void_p]),
                                    ("CGDisplayModeGetPixelHeight", ctypes.c_size_t, [ctypes.c_void_p]),
                                    ("CGDisplayModeRelease", None, [ctypes.c_void_p])):
                f = getattr(cg, name)
                f.restype, f.argtypes = res, args
            mode = cg.CGDisplayCopyDisplayMode(cg.CGMainDisplayID())
            if mode:
                try:
                    w, h = int(cg.CGDisplayModeGetPixelWidth(mode)), int(cg.CGDisplayModeGetPixelHeight(mode))
                finally:
                    cg.CGDisplayModeRelease(mode)
                if w > 0 and h > 0:
                    lw, _ = self.logical_size()
                    self._scale = w / lw if lw else self._scale
                    self._pixel_size = (w, h)
                    return self._pixel_size
            lw, lh = self.logical_size()
            return physical_size(lw, lh, self._scale)
        except (OSError, AttributeError, BackendUnavailable):
            return None

    def elements(self, frame: Optional[ScreenFrame] = None) -> ElementTable:
        if frame is not None and frame.width:
            with contextlib.suppress(OSError, AttributeError, BackendUnavailable):
                lw, _ = self.logical_size()
                self._scale = frame.width / lw if lw else self._scale
        return ElementTable(self._ax(max_age=0.0)[2])

    def cursor_position(self) -> Optional[Tuple[int, int]]:
        ev = self.q.cg.CGEventCreate(None)
        if not ev:
            return None
        try:
            p = self.q.cg.CGEventGetLocation(ev)
        finally:
            self.q.cf.CFRelease(ev)
        return int(round(p.x * self._scale)), int(round(p.y * self._scale))

    # -- 窗口和标签页（要 pyobjc；没有时返回 None / False，其余流程不变）
    def typed_text(self) -> Optional[str]:
        n = native()
        return n.focused_value() if n is not None and n.trusted() else None

    def videos(self) -> set:
        """正在放视频的软件，名字小写（macsys.videos）。问不到就当没有。"""
        try:
            import macsys
            return macsys.videos()
        except Exception:  # noqa: BLE001
            return set()

    def play_key(self) -> None:
        import macsys
        macsys.play_key()

    def focus_kind(self) -> str:
        n = native()
        return n.focus_kind() if n is not None and n.trusted() else ""

    def clipboard(self):
        n = native()
        return n.Clipboard() if n is not None else None

    def in_a_box(self) -> bool:
        n = native()
        return n is not None and n.trusted() and n.in_a_box()

    def drop_last(self, text: str) -> Optional[bool]:
        """收回光标前面刚写的那几个字；这里不能直接改的返回 None（上层一个个退格）。"""
        n = native()
        return n.drop_last(text) if n is not None and n.trusted() else None

    def scene(self) -> Optional[Scene]:
        n = native()
        if n is None or not n.trusted():
            return None
        sc, front = Scene(), self.front_hwnd()
        for w in n.windows(MAX_WINDOWS):
            info = WindowInfo(len(sc.windows) + 1, w.handle, w.title, w.app, w.minimized, w.handle == front)
            sc.windows.append(info)
            if any(b in w.app.lower() for b in n.BROWSERS) and not w.minimized:
                for i, (_, name, on) in enumerate(n.tab_strip(w.el)):
                    if name and len(sc.tabs) < MAX_TABS:
                        sc.tabs.append(TabInfo(len(sc.tabs) + 1, w.handle, name, i, on, info.ref))
        return sc

    def _tab(self, tab):
        """按清单找回那一页的控件：先看原来的位置，名字对不上再按名字找，仍不唯一就不动。"""
        n, item = native(), native() and native().HANDLES.get(tab.hwnd)
        if item is None:
            return None
        now = n.tab_strip(item[1])
        if 0 <= tab.index < len(now) and tab_title(now[tab.index][1]) == tab.name:
            return now[tab.index]
        same = [t for t in now if tab_title(t[1]) == tab.name]
        return same[0] if len(same) == 1 else None

    def select_tab(self, tab) -> Optional[bool]:
        n, hit = native(), self._tab(tab)
        if n is None or hit is None:
            return None
        if hit[2]:
            return True
        n.press(hit[0])
        return self._until(lambda: (self._tab(tab) or (0, 0, False))[2], 1.0)

    def switch_tab(self, tab) -> Optional[bool]:
        ok = self.select_tab(tab)
        if not ok:
            return ok
        pid, el = native().HANDLES.get(tab.hwnd)
        self._last_fg = self._last_ax = None
        return native().raise_window(pid, el)

    def close_tab(self, tab) -> Optional[bool]:
        n, hit = native(), self._tab(tab)
        if n is None or hit is None:
            return None
        el = n.HANDLES.get(tab.hwnd)[1]
        before = len(n.tab_strip(el))
        if not n.close_tab(hit[0]):
            return None
        return True if self._until(lambda: len(n.tab_strip(el)) == before - 1, 1.5) else None

    def page_url(self, hwnd: int) -> str:
        n = native()
        item = n.HANDLES.get(hwnd) if n is not None else None
        return n.web_url(item[1]) if item else ""

    def window_op(self, win, op: str) -> bool:
        n = native()
        item = n.HANDLES.get(win.hwnd) if n is not None else None
        if item is None:
            return False
        pid, el = item
        self._last_fg = self._last_ax = None
        if op == "go":
            return n.raise_window(pid, el)
        if op == "minimize":
            n.set_attr(el, "AXMinimized", True)
            return self._until(lambda: bool(n.attr(el, "AXMinimized")), 1.5)
        if op == "close":      # 等同于点左上角的红点：有没保存的内容时程序自己会问
            button = n.attr(el, "AXCloseButton")
            return button is not None and n.press(button) and self._until(lambda: n.box_of(el) is None, 1.5)
        if op == "quit":      # 跟点菜单里的“退出”一样：没保存的它自己会问
            return n.quit_app(pid)
        if op in ("fullscreen", "unfull"):
            n.set_attr(el, "AXFullScreen", op == "fullscreen")
            return self._until(lambda: bool(n.attr(el, "AXFullScreen")) is (op == "fullscreen"), 2.5)
        if op not in ("maximize", "restore") and window_words.box(op, (0, 0, 1, 1), (0, 0, 1, 1)) is None:
            return False
        if n.attr(el, "AXMinimized"):
            n.set_attr(el, "AXMinimized", False)
        old = n.box_of(el)
        if old is None:
            return False
        x, y, w, h = n.work_area(old)
        if op == "restore":
            want = self._old_box.pop(win.hwnd, None)
            if want is None:
                return not n.attr(el, "AXMinimized")
        else:
            self._old_box.setdefault(win.hwnd, old)
            if op == "screen":
                other = [a for a in n.areas() if a != (x, y, w, h)]
                if not other:
                    return False
                x, y, w, h = other[0]
            want = window_words.box(op, (x, y, w, h), old)
        n.put_window(el, *want)
        n.raise_window(pid, el, 0.3)

        return self._until(lambda: window_words.landed(op, want, old, n.box_of(el)), 1.0)

    def desks(self):
        n = native()
        try:
            return n.spaces() if n is not None else None
        except Exception:      # 没有公开的接口，哪天系统改了就当数不出来
            return None

    def shut_out(self) -> str:
        n = native()
        return "" if n is None or n.trusted() else "还没有“辅助功能”权限，按键和点击都被系统拦着。在系统设置、隐私与安全性、辅助功能里，把 CangjieVoice 打开就行。"

    def desks_off(self) -> str:
        n = native()
        return "" if n is None or n.desk_keys_on() else "系统里切换桌面的快捷键关着。在系统设置、键盘、键盘快捷键、调度中心里打开，我就能切了。"

    def pull_into_view(self) -> bool:
        n = native()
        if n is None:
            return False
        from AppKit import NSScreen
        pid = n.front_app()[0]
        el = n.front_window(pid) if pid and len(NSScreen.screens()) == 1 else None
        b = n.box_of(el) if el is not None else None
        if b is None or b[2] < 100 or b[3] < 75 or n.attr(el, "AXFullScreen"):
            return False
        x, y, w, h = n.work_area(b)
        inside = max(0, min(b[0] + b[2], x + w) - max(b[0], x)) * max(0, min(b[1] + b[3], y + h) - max(b[1], y))
        if inside >= 0.88 * b[2] * b[3]:
            return False
        nw, nh = min(b[2], w), min(b[3], h)
        n.put_window(el, min(max(b[0], x), x + w - nw), min(max(b[1], y), y + h - nh), nw, nh)
        time.sleep(0.15)
        return True

    def front_hwnd(self) -> int:
        n = native()
        pid = n.front_app()[0] if n is not None else 0
        el = n.front_window(pid) if pid else None
        return n.HANDLES.of(pid, el) if el is not None else 0

    def front_box(self) -> Optional[Tuple[int, int, int, int]]:
        n = native()
        el = self._front(n)[2] if n is not None else None
        b = n.box_of(el) if el is not None else None
        size = self.screen_size() if b else None
        if b is None or size is None:
            return None
        s = self._scale or 1.0
        return max(0, round(b[0] * s)), max(0, round(b[1] * s)), min(size[0], round((b[0] + b[2]) * s)), min(size[1], round((b[1] + b[3]) * s))

    def force_quit(self, hwnd: int) -> bool:
        """强制结束这个窗口的程序，并确认它真没了。访达和自己不碰。"""
        n = native()
        item = n.HANDLES.get(hwnd) if n is not None else None
        app = n.NSRunningApplication.runningApplicationWithProcessIdentifier_(item[0]) if item else None
        if app is None or str(app.bundleIdentifier() or "").startswith(("com.apple.finder", "com.apple.dock", "com.apple.loginwindow")) \
                or n.is_self(str(app.localizedName() or ""), item[0]):
            return False
        app.forceTerminate()
        return self._until(lambda: n.gone(item[0]), 3.0)

    def quit_app(self, names) -> str:
        n = native()
        if n is None:
            return ""
        hits = {}
        for r in n.running_apps():
            pid, shown = int(r.processIdentifier()), str(r.localizedName() or "")
            if r.activationPolicy() == 2 or n.is_self(shown, pid) or str(r.bundleIdentifier() or "") == "com.apple.finder":      # 2 = 后台小程序，不是人开的
                continue
            if {apps.norm_key(shown), apps.norm_key(n.app_name(pid, shown))} & set(names):
                hits.setdefault(str(r.bundleIdentifier() or pid), []).append(pid)
        if len(hits) != 1:
            return "" if hits else "off"
        self._last_fg = self._last_ax = None
        return "done" if all([n.quit_app(p) for p in next(iter(hits.values()))]) else "still"

    def user_idle_ms(self) -> Optional[int]:
        """用户多久没动真实键鼠。刚才最后一下是自己发的，就说不准，当没人在用。"""
        try:
            q = self.q
            idle = q.cg.CGEventSourceSecondsSinceLastEventType(1, 0xFFFFFFFF)      # 1 = 硬件事件，0xFFFFFFFF = 任何输入
        except (OSError, AttributeError, BackendUnavailable):
            return None
        if q.posted_at and time.monotonic() - q.posted_at <= idle + 0.05:
            return 60_000
        return int(idle * 1000)

    @staticmethod
    def _until(ok, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not ok():
            if time.monotonic() >= end:
                return False
            time.sleep(0.03)
        return True

    # -- 急停
    def _ensure_watch(self):
        state = self.q.cg.CGEventSourceKeyState
        self._watch.on(lambda: bool(state(K_CG_EVENT_SOURCE_COMBINED, KVK_ESCAPE)))

    def emergency_stop(self) -> bool:
        self._watch.asked()
        return self._esc.triggered

    def close(self):
        self._watch.off()

    # -- drive：Quartz 事件
    _held = 0      # 点的时候按住的修饰键

    def _mouse_event(self, etype: int, x: float, y: float, button: int = 0, clicks: int = 1):
        ev = self.q.cg.CGEventCreateMouseEvent(None, etype, self._to_points(x, y), button)
        if ev:       # 没按着就写明没按着：不然刚用过 cmd 快捷键，接着的一下点击会变成 cmd+点击
            self.q.cg.CGEventSetFlags(ev, self._held)
        if ev and (clicks > 1 or self._to is not None and etype != EV_MOVED):
            self.q.cg.CGEventSetIntegerValueField(ev, K_CG_MOUSE_EVENT_CLICK_STATE, clicks)
        self._post(ev, self._to_points(x, y))
        if self._to is not None:
            self._spot = (x, y)

    def _post(self, ev, at: Optional[CGPoint] = None) -> None:
        if self._to is None:
            self.q.post(ev)
        else:
            self.q.give(ev, self._to, at)

    # -- 自己的鼠标：事件直接交给目标窗口，不进系统的鼠标队列，所以他的光标不动、最前面的窗口也不换
    _to: Optional[dict] = None      # 正往哪个窗口里送（macnative.under 给的）；None 是走真鼠标
    _spot: Optional[Tuple[float, float]] = None      # 自己的鼠标现在停在哪
    own_hover = False      # 只移动不按的，寄过去浏览器不理（云端真机上试过，一下都没收到）；点和拖收得到

    def _ghost(self, cmd: ActionCommand) -> Optional[str]:
        n, v = native(), cmd.verb
        if n is None or v == "open" or not n.trusted() or not getattr(self.q, "can_give", False):
            return None
        held = self._kept
        if held is not None and v == "drag" and self._same_drag(cmd):
            return self._borrow(cmd)
        x, y = (cmd.x, cmd.y) if cmd.has_point else self._spot or (None, None)
        if v in ("press", "type") and not cmd.has_point:
            if held is None:
                return None      # 按键本来就只进最前面的窗口，用不着鼠标
            to = {"pid": held[0], "num": held[3], "layer": 0, "box": self._above()[0] or (0.0, 0.0, 0.0, 0.0)}
        else:
            if x is None:
                return None
            p = self._to_points(x, y)
            to = n.under(p.x, p.y, held[0] if held else 0)
            if held is None:      # 菜单、程序坞、菜单栏归系统管；不在最前面的窗口，真点一下才会到前面来
                front = n.front_app()[0]
                if to is None or to["layer"] != 0 or to["pid"] != front or to["num"] != n.window_number(n.front_window(front)) or v == "drag" and self._same_drag(cmd):
                    return None
            elif to is None:
                raise OSError("那个位置不在这个窗口里")
            if cmd.has_point:
                self._spot = (x, y)
        if held is not None:
            self._rouse(to["box"])
        self._to = to
        try:
            return self._drive(cmd).replace("Quartz", "自己的鼠标", 1)
        finally:
            self._to = None

    _dragged = (-1e9, ())

    def _same_drag(self, cmd: ActionCommand) -> bool:
        """一分钟里同样的一拖又来一遍：多半是那一页要看“鼠标键是不是真按着”，寄过去的它不认，只能借真鼠标。"""
        at, was = self._dragged
        ends = (cmd.x, cmd.y, cmd.x2, cmd.y2)
        self._dragged = (time.monotonic(), ends)
        return len(was) == 4 and time.monotonic() - at < 60 and all(abs(a - b) <= 8 for a, b in zip(was, ends))

    def _borrow(self, cmd: ActionCommand) -> str:
        """非得用真鼠标：等他手停下来，把窗口拿到前面做这一下，再把他原来的窗口放回去。他一直在用就不做，照实说。"""
        n = native()
        self.his_hands_off()
        was = n.front_app()[0]
        theirs = n.front_window(was) if was else None
        n.raise_window(self._kept[0], self._kept[2])
        try:
            return self._drive(cmd)
        finally:
            self._hidden = (0.0, None)
            if was and theirs is not None and theirs != self._kept[2]:
                n.raise_window(was, theirs)

    def _here(self) -> Tuple[int, int]:
        if self._to is not None and self._spot is not None:
            return int(self._spot[0]), int(self._spot[1])
        return self.cursor_position() or (0, 0)

    def _warp_to(self, x: float, y: float) -> None:
        """点完后立刻把物理鼠标归位到原位置（避免触发 macOS 250ms 鼠标抑制暂停）。"""
        pt = self._to_points(x, y)
        try:
            self.q.cg.CGWarpMouseCursorPosition(pt)
            self.q.cg.CGAssociateMouseAndMouseCursorPosition(True)
        except Exception:
            self._mouse_event(EV_MOVED, x, y)

    def _click(self, x, y, button="left", count=1, restore: Optional[bool] = None):
        down, up, btn = MOUSE_EVENTS[button]
        use_restore = self._to is None and (self.restore_cursor if restore is None else bool(restore))
        orig = self.cursor_position() if use_restore else None
        self._mouse_event(EV_MOVED, x, y)
        for i in range(1, count + 1):
            self._mouse_event(down, x, y, btn, i)
            self._mouse_event(up, x, y, btn, i)
        if orig is not None and orig != (int(round(x)), int(round(y))):
            self._warp_to(orig[0], orig[1])

    def _key(self, keycode: int, down: bool, flags: int = 0):
        ev = self.q.cg.CGEventCreateKeyboardEvent(None, keycode, down)
        if ev:      # 每次都写明带哪些修饰键：系统会把上一个键的 cmd、方向键的 fn 带进下一个键，
            # 不写明的话，按过“到底部”再复制、粘贴、新建全都失灵，按完 cmd+n 再退格就把整行删了
            self.q.cg.CGEventSetFlags(ev, flags | _NATURAL.get(keycode, 0))
        self._post(ev)

    def _put_text(self, line: str) -> bool:
        """不经过输入法把字写进去：先直接放到光标处，不行就粘贴。密码框照旧一个个按。"""
        n = native()
        if n is None or not n.trusted() or n.secure_focus():
            return False
        if n.insert_text(line):
            return True

        def paste():
            code, flags = key_plan(("cmd", "v"))
            self._key(code, True, flags)
            self._key(code, False, flags)
        return n.with_clipboard(line, paste)

    @staticmethod
    def _put_kept(line: str) -> bool:
        """往认准的窗口里写：直接放得进去就放；放不进去的（网页里的框）一个个寄过去，不借剪贴板，他正在复制粘贴也不碍事。"""
        n = native()
        return n is not None and not n.secure_focus() and n.insert_text(line)

    def _type_text(self, text: str):
        for line_no, line in enumerate(text.replace("\r\n", "\n").split("\n")):
            if line_no:
                self._key(KEYCODES["enter"], True)
                self._key(KEYCODES["enter"], False)
            if line and (self._put_kept(line) if self._to is not None and self._kept is not None else self._put_text(line)):
                continue
            for chunk in utf16_chunks(line):
                arr = (ctypes.c_uint16 * len(chunk))(*chunk)
                for down in (True, False):
                    ev = self.q.cg.CGEventCreateKeyboardEvent(None, 0, down)
                    if ev:
                        self.q.cg.CGEventSetFlags(ev, 0)
                        self.q.cg.CGEventKeyboardSetUnicodeString(ev, len(chunk), arr)
                    self._post(ev)

    def _drive(self, cmd: ActionCommand) -> str:
        self._require()
        self._ensure_watch()
        v = cmd.verb
        if v in ("click", "double", "focus"):
            x, y = (cmd.x, cmd.y) if cmd.has_point else self._here()
            self._held = 0
            for k in cmd.keys or ():
                self._held |= FLAG_MASK.get(k.lower(), 0)
            try:
                self._click(x, y, cmd.button, 2 if v == "double" else 1)
            finally:
                self._held = 0
            return f"Quartz {v} @ {x},{y}"
        if v == "move":
            self._mouse_event(EV_MOVED, cmd.x, cmd.y)
            return f"Quartz move {cmd.x},{cmd.y}"
        if v == "drag":
            self._mouse_event(EV_MOVED, cmd.x, cmd.y)
            self._mouse_event(EV_LEFT_DOWN, cmd.x, cmd.y)
            time.sleep(0.12)      # 访达等软件要按住一小会儿才认成拖动
            try:
                for x, y in way(cmd, stroke(cmd) if cmd.path else [(cmd.x + (cmd.x2 - cmd.x) * i / 12, cmd.y + (cmd.y2 - cmd.y) * i / 12) for i in range(1, 13)]):
                    self._mouse_event(EV_LEFT_DRAGGED, x, y)
                    time.sleep(0.008 if cmd.path else 0.012)
                rest(cmd, 0.1)
            finally:      # 半路出了什么错都要松手
                self._mouse_event(EV_LEFT_UP, cmd.x2, cmd.y2)
            return f"Quartz drag {cmd.x},{cmd.y} → {cmd.x2},{cmd.y2}"
        if v == "scroll":
            if cmd.has_point:
                self._mouse_event(EV_MOVED, cmd.x, cmd.y)
            dy = cmd.amount if cmd.direction == "up" else -cmd.amount if cmd.direction == "down" else 0
            dx = cmd.amount if cmd.direction == "left" else -cmd.amount if cmd.direction == "right" else 0
            ev = self.q.cg.CGEventCreateScrollWheelEvent2(None, K_CG_SCROLL_UNIT_LINE, 2, dy, dx, 0)
            at = self._to_points(*self._here()) if self._to is not None else None
            if ev:
                self.q.cg.CGEventSetFlags(ev, 0)
                if at is not None:
                    self.q.cg.CGEventSetLocation(ev, at)
            self._post(ev, at)
            return f"Quartz scroll {cmd.direction} {cmd.amount}"
        if v == "type":
            if cmd.has_point:
                self._click(cmd.x, cmd.y)
                time.sleep(0.05)
            self._type_text(cmd.text or "")
            return f"Quartz type {len(cmd.text or '')} 字"
        if v == "press":
            code, flags = key_plan(cmd.keys)
            self._key(code, True, flags)
            self._key(code, False, flags)
            return "Quartz press " + "+".join(cmd.keys)
        if v == "open":
            return self._open(cmd.text or "")
        raise BackendUnavailable(f"未知动作 {v}")

    @staticmethod
    def open_args(target: str) -> List[str]:
        """URL / 路径用 `open 目标`，其他按应用名 `open -a 应用`。参数列表形式，不经过 shell。"""
        t = target.strip()
        if re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I) or t.startswith(("/", "~", ".")):
            return ["open", os.path.expanduser(t)]
        return ["open", "-a", t]

    def _open(self, target: str) -> str:
        resolved = apps.default_index().resolve(target)
        path, n = getattr(resolved, "path", ""), native()
        if path and n is not None:      # 已经开着的是另一份（多半是从安装盘里开的）：切到它，不再开出第二个来
            there = [at for _, at in n.copies(path)]
            if there and os.path.realpath(path) not in map(os.path.realpath, there):
                path = there[0]
        args = self.open_args(path or resolved.target or target)
        r = subprocess.run(args, capture_output=True, timeout=15)
        if r.returncode != 0:
            raise OSError("open 失败：" + r.stderr.decode("utf-8", "replace").strip())
        self._last_fg = self._last_ax = None
        detail = " ".join(args)
        app = args[-1]
        if self.auto_front and (args[1] == "-a" or (app.startswith(("/", ".")) and app.lower().endswith(".app"))):
            if n is not None and n.trusted():
                ok = n.bring_app(app, 6.0, self.emergency_stop)
                self._last_fg = self._last_ax = None
                return detail if ok else f"{detail}{NOT_IN_FRONT}"
            try:
                subprocess.run(["osascript", "-e", activate_script(app)], capture_output=True,
                               timeout=self.osascript_timeout, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                return f"{detail}{NOT_IN_FRONT[:-1]}：{exc}）"
        return detail

    def doctor(self):
        d = super().doctor()
        d["tools"] = {t: bool(which(t)) for t in ("screencapture", "osascript", "open")}
        if self.available():
            try:
                lw, lh = self.logical_size()
                d["screen_points"] = f"{int(lw)}x{int(lh)}"
            except (OSError, AttributeError, BackendUnavailable) as e:
                d["screen_points"] = f"未知（{type(e).__name__}）"
        d["modes"] = ["dry-run", "drive(Quartz CGEvent)", "guide"]
        d["restore_cursor"] = self.restore_cursor
        d["auto_front"] = self.auto_front
        d["background"] = "不支持：macOS 没有可靠的后台输入投递接口"
        d["own_mouse"] = bool(self.own_mouse and self.available() and getattr(self.q, "can_give", False))
        d["permissions"] = "需要在“系统设置 › 隐私与安全性”授予终端/Python“屏幕录制”和“辅助功能”权限"
        d["emergency_stop"] = "0.6 秒内双击 Esc"
        return d
