"""Linux 后端：X11 / Wayland 自动检测，外部命令封装 + libX11（ctypes）。

会话类型：XDG_SESSION_TYPE → WAYLAND_DISPLAY → DISPLAY 依次判断。
- X11：截屏优先 libX11 XGetImage（ctypes，免外部工具），退回 `import -window root ppm:-`（ImageMagick）、`scrot`；
       输入用 xdotool（mousemove / click / key / type）；前台窗口 `xdotool getactivewindow`；
       急停用 XQueryKeymap 轮询 Esc（0.6 秒内连按两次）。
       background 模式：xdotool `--window` 经 XSendEvent 投递 type / 无修饰键的 press（部分应用会忽略合成事件）。
- Wayland：截屏 `grim -t ppm -`，退回 `gnome-screenshot -f`；输入用 ydotool（需要 ydotoold 守护进程与 uinput 权限）；
           前台窗口尝试 `hyprctl activewindow -j` / `swaymsg -t get_tree`；没有通用急停与后台投递接口。
- 元素表：AT-SPI。本包不引入第三方依赖：用系统自带的 python3 + PyGObject（gi.repository.Atspi，
           多数桌面发行版默认安装）跑一段只读遍历脚本，输出与 macOS 相同的 APP/WIN/EL 制表符行，parse_atspi_lines 解析；
           没有 gi 或 Atspi 时返回空表，退化为纯视觉。Wayland 下 AT-SPI 的屏幕坐标不可靠，默认不用
           （AV_ATSPI_WAYLAND=1 强制启用）。

模块在任何系统上都能安全导入：libX11 只在首次使用时加载。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Dict, List, Mapping, Optional, Tuple

import numpy as np

from .. import apps, sites, window_words
from ..protocol import ActionCommand, ElementTable, Platform, ScreenFrame, UIElement
from ..scene import MAX_WINDOWS, Scene, WindowInfo
from .base import (stroke, thin, BackendUnavailable, DesktopBackend, DoubleTapDetector, EscWatch, decode_image, encode_png_rgb,  # noqa: F401
                   has_modifier, is_sensitive_field, which)  # noqa: F401  PNG 改为按需编码（ScreenFrame.ensure_png）

IS_LINUX = sys.platform.startswith("linux")

# xdotool 用 X keysym 名
XDO_KEYS: Dict[str, str] = {
    "ctrl": "ctrl", "cmd": "ctrl", "shift": "shift", "alt": "alt", "win": "super",
    "enter": "Return", "esc": "Escape", "tab": "Tab", "space": "space", "backspace": "BackSpace",
    "delete": "Delete", "insert": "Insert", "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "capslock": "Caps_Lock", "printscreen": "Print",
    "=": "equal", "+": "equal", "-": "minus", ",": "comma", ".": "period", "/": "slash", ";": "semicolon",
    "`": "grave", "[": "bracketleft", "]": "bracketright", "\\": "backslash", "'": "apostrophe",
}

# ydotool 用 Linux input-event-codes
EVDEV: Dict[str, int] = {
    "esc": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11, "-": 12,
    "=": 13, "+": 13, "backspace": 14, "tab": 15, "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21,
    "u": 22, "i": 23, "o": 24, "p": 25, "[": 26, "]": 27, "enter": 28, "ctrl": 29, "cmd": 29, "a": 30,
    "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38, ";": 39, "'": 40, "`": 41,
    "shift": 42, "\\": 43, "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50, ",": 51, ".": 52,
    "/": 53, "alt": 56, "space": 57, "capslock": 58, "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63,
    "f6": 64, "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88, "home": 102, "up": 103,
    "pageup": 104, "left": 105, "right": 106, "end": 107, "down": 108, "pagedown": 109, "insert": 110,
    "delete": 111, "win": 125,
}
YDO_BUTTON = {"left": 0x00, "right": 0x01, "middle": 0x02}
XDO_BUTTON = {"left": "1", "right": "3", "middle": "2"}
XK_ESCAPE = 0xFF1B
ZPIXMAP = 2

# AT-SPI 角色名 → (统一角色, 敏感, 多行)
ATSPI_ROLES: Dict[str, Tuple[str, bool, bool]] = {
    "push button": ("button", False, False), "button": ("button", False, False),
    "toggle button": ("button", False, False), "check box": ("checkbox", False, False),
    "radio button": ("radio", False, False), "text": ("edit", False, False), "entry": ("edit", False, False),
    "spin button": ("edit", False, False), "password text": ("edit", True, False),
    "document text": ("edit", False, True), "editbar": ("edit", False, False),
    "combo box": ("combobox", False, False), "link": ("link", False, False),
    "menu item": ("menuitem", False, False), "check menu item": ("menuitem", False, False),
    "radio menu item": ("menuitem", False, False), "page tab": ("tab", False, False),
    "list item": ("listitem", False, False), "search box": ("searchbox", False, False),
}
POPUP_ROLES = frozenset({"dialog", "alert", "file chooser", "color chooser", "font chooser"})
ATSPI_MAX_SCAN = 800
ATSPI_MAX_ELEMENTS = 60

# 在系统 python3 里运行（只读）：找到 ACTIVE 状态的顶层窗口，遍历可见控件
ATSPI_SCRIPT = r'''
import importlib, sys
try:
    gi = importlib.import_module("gi")  # 系统 python3 的 PyGObject；本包自身不导入任何第三方模块
    gi.require_version("Atspi", "2.0")
    Atspi = importlib.import_module("gi.repository.Atspi")
except Exception as e:
    print("ERR\t" + type(e).__name__)
    sys.exit(0)
LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 800
S = Atspi.StateType
desk = Atspi.get_desktop(0)
app = win = None
for i in range(desk.get_child_count()):
    a = desk.get_child_at_index(i)
    if a is None:
        continue
    for j in range(a.get_child_count()):
        w = a.get_child_at_index(j)
        if w is not None and w.get_state_set().contains(S.ACTIVE):
            app, win = a, w
            break
    if win is not None:
        break
if win is None:
    sys.exit(0)
clean = lambda s: (s or "").replace("\t", " ").replace("\n", " ")
print("APP\t" + clean(app.get_name()))
print("WIN\t" + clean(win.get_name()) + "\t" + clean(win.get_role_name()))
stack, seen = [win], 0
while stack and seen < LIMIT:
    node = stack.pop()
    seen += 1
    try:
        n = min(node.get_child_count(), 300)
    except Exception:
        n = 0
    for k in range(n - 1, -1, -1):
        c = node.get_child_at_index(k)
        if c is not None:
            stack.append(c)
    if node is win:
        continue
    try:
        st = node.get_state_set()
        if not (st.contains(S.SHOWING) and st.contains(S.VISIBLE)):
            continue
        e = node.get_extents(Atspi.CoordType.SCREEN)
        en = st.contains(S.ENABLED) or st.contains(S.SENSITIVE)
        ml = st.contains(S.MULTI_LINE)
        print("EL\t%s\t%s\t%d\t%d\t%d\t%d\t%s\t%s" % (clean(node.get_role_name()), clean(node.get_name()),
              e.x, e.y, e.width, e.height, "true" if en else "false", "true" if ml else "false"))
    except Exception:
        continue
'''


def parse_atspi_lines(text: str, scale: float = 1.0, limit: int = ATSPI_MAX_ELEMENTS) -> Tuple[str, str, List[UIElement]]:
    """解析 ATSPI_SCRIPT 输出 → (应用名, 窗口标题, 元素列表)。与 macOS parse_ax_lines 同格式、同契约：
    角色统一到 COMMON_ROLES，密码框 / 验证码框标 sensitive，零尺寸与未知角色丢弃，弹窗内元素标 popup。纯函数。"""
    app, title, popup, normal, secret = "", "", False, [], []
    seen = set()
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if parts[0] == "APP" and len(parts) >= 2:
            app = parts[1].strip()
        elif parts[0] == "WIN" and len(parts) >= 2:
            title = parts[1].strip()
            popup = (parts[2].strip().lower() if len(parts) > 2 else "") in POPUP_ROLES
        elif parts[0] == "EL" and len(parts) >= 7:
            info = ATSPI_ROLES.get(parts[1].strip().lower())
            if info is None:
                continue
            role, sensitive, multiline = info
            try:
                x, y, w, h = (float(v) for v in parts[3:7])
            except ValueError:
                continue
            if w <= 0 or h <= 0 or x < -10000 or y < -10000:
                continue
            name = parts[2].strip()
            bounds = (int(round(x * scale)), int(round(y * scale)), int(round(w * scale)), int(round(h * scale)))
            if (role, bounds) in seen:
                continue
            seen.add((role, bounds))
            enabled = parts[7].strip().lower() != "false" if len(parts) > 7 else True
            multiline = multiline or (len(parts) > 8 and parts[8].strip().lower() == "true")
            item = (role, name, bounds, enabled, multiline)
            (secret if sensitive or is_sensitive_field(role, name) else normal).append(item)
    out: List[UIElement] = []
    for role, name, bounds, enabled, ml in normal[:limit]:
        out.append(UIElement(len(out) + 1, role, name, bounds, popup=popup, enabled=enabled, multiline=ml))
    for role, name, bounds, enabled, ml in secret:
        out.append(UIElement(len(out) + 1, role, name, bounds, sensitive=True, popup=popup, enabled=enabled, multiline=ml))
    return app, title, out


def detect_session(env: Optional[Mapping[str, str]] = None) -> str:
    """返回 'wayland' / 'x11' / 'none'。"""
    env = os.environ if env is None else env
    t = (env.get("XDG_SESSION_TYPE") or "").strip().lower()
    if t in ("wayland", "x11"):
        return t
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return "none"


def xdo_key(keys) -> str:
    out = []
    for k in keys:
        k = k.lower()
        if k in XDO_KEYS:
            out.append(XDO_KEYS[k])
        elif len(k) == 1 and k.isascii() and k.isalnum():
            out.append(k)
        elif k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 24:
            out.append(k.upper())
        else:
            raise ValueError(f"xdotool 不认识的按键：{k}")
    return "+".join(out)


def xdotool_activate_args(wid: str) -> List[str]:
    return ["xdotool", "windowactivate", "--sync", wid, "windowraise", wid]


def ydo_key_args(keys) -> List[str]:
    """组合键 → ydotool key 参数：依次按下（code:1），再逆序抬起（code:0）。"""
    codes = []
    for k in keys:
        k = k.lower()
        if k not in EVDEV:
            raise ValueError(f"ydotool 不认识的按键：{k}")
        codes.append(EVDEV[k])
    return [f"{c}:1" for c in codes] + [f"{c}:0" for c in reversed(codes)]


def scroll_plan(direction: str, amount: int) -> Tuple[str, int]:
    """xdotool 滚轮按钮：上 4 下 5 左 6 右 7。"""
    return {"up": "4", "down": "5", "left": "6", "right": "7"}[direction], amount


def parse_mouse_shell(text: str) -> Optional[Tuple[int, int]]:
    vals = dict(line.split("=", 1) for line in (text or "").splitlines() if "=" in line)
    try:
        return int(vals["X"]), int(vals["Y"])
    except (KeyError, ValueError):
        return None


def find_focused(node) -> Optional[dict]:
    """在 swaymsg -t get_tree 的 JSON 里找 focused=true 的窗口。"""
    if isinstance(node, dict):
        if node.get("focused") and node.get("type") in ("con", "floating_con"):
            return node
        for key in ("nodes", "floating_nodes"):
            for child in node.get(key) or ():
                hit = find_focused(child)
                if hit:
                    return hit
    return None


# ---------------------------------------------------------------- libX11（ctypes）
def parse_wmctrl(raw: str) -> List[Tuple[int, str, str]]:
    """`wmctrl -lx` → [(窗口号, 软件名, 标题)]；桌面、面板这类粘在每个工作区上的不算。"""
    out = []
    for ln in raw.splitlines():
        m = re.match(r"(0x[0-9a-f]+)\s+(-?\d+)\s+(\S+)\s+\S+\s*(.*)$", ln)
        if m and int(m[2]) >= 0:
            out.append((int(m[1], 16), m[3].split(".")[-1], m[4].strip() or m[3].split(".")[0]))
    return out


class XImage(ctypes.Structure):
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
                ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int), ("bitmap_pad", ctypes.c_int),
                ("depth", ctypes.c_int), ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int),
                ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong)]


class _Xlib:
    def __init__(self):
        if not IS_LINUX:
            raise BackendUnavailable("X11 只在 Linux 上可用")
        path = ctypes.util.find_library("X11")
        if not path:
            raise BackendUnavailable("找不到 libX11")
        x = self.x = ctypes.cdll.LoadLibrary(path)
        vp, c_int, c_ulong = ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong
        for name, res, args in [
            ("XOpenDisplay", vp, [ctypes.c_char_p]), ("XCloseDisplay", c_int, [vp]),
            ("XDefaultScreen", c_int, [vp]), ("XRootWindow", c_ulong, [vp, c_int]),
            ("XDisplayWidth", c_int, [vp, c_int]), ("XDisplayHeight", c_int, [vp, c_int]),
            ("XGetImage", ctypes.POINTER(XImage), [vp, c_ulong, c_int, c_int, ctypes.c_uint, ctypes.c_uint, c_ulong, c_int]),
            ("XDestroyImage", c_int, [ctypes.POINTER(XImage)]),
            ("XQueryKeymap", c_int, [vp, ctypes.c_char * 32]), ("XKeysymToKeycode", ctypes.c_ubyte, [vp, c_ulong]),
        ]:
            f = getattr(x, name)
            f.restype, f.argtypes = res, args
        self.display = x.XOpenDisplay(None)
        if not self.display:
            raise BackendUnavailable("无法连接 X 服务器（DISPLAY 未设置或无权限）")
        self.screen = x.XDefaultScreen(self.display)

    def size(self) -> Tuple[int, int]:
        return self.x.XDisplayWidth(self.display, self.screen), self.x.XDisplayHeight(self.display, self.screen)

    def grab(self, take=None) -> np.ndarray:
        w, h = self.size()
        root = self.x.XRootWindow(self.display, self.screen)
        img = self.x.XGetImage(self.display, root, 0, 0, w, h, 0xFFFFFFFF, ZPIXMAP)
        if not img:
            raise OSError("XGetImage 失败")
        try:
            im = img.contents
            if im.bits_per_pixel != 32:
                raise OSError(f"不支持的像素格式：{im.bits_per_pixel} bit")
            buf = ctypes.string_at(im.data, im.bytes_per_line * im.height)
            rows = np.frombuffer(buf, dtype=np.uint8).reshape(im.height, im.bytes_per_line)
            bgrx = rows[:, :im.width * 4].reshape(im.height, im.width, 4)
            return np.ascontiguousarray(bgrx[..., 2::-1]) if take is None else take(bgrx)
        finally:
            self.x.XDestroyImage(img)

    def key_down(self, keysym: int) -> bool:
        code = self.x.XKeysymToKeycode(self.display, keysym)
        keys = (ctypes.c_char * 32)()
        self.x.XQueryKeymap(self.display, keys)
        return bool(keys.raw[code // 8] >> (code % 8) & 1) if code else False


# ---------------------------------------------------------------- 后端
class LinuxClipboard:
    """借剪贴板用一下（xclip / wl-clipboard），用完放回去。这边问不到“剪贴板换过没有”，复制之前先放个记号，记号没了就是复制到了。"""

    def __init__(self, wayland: bool, run=subprocess.run):
        self.wayland, self.run = wayland, run

    def _read(self, kind: str = "") -> Optional[bytes]:
        args = ["wl-paste", "-n"] + (["-t", kind] if kind else []) if self.wayland else ["xclip", "-o", "-selection", "clipboard"] + (["-t", kind] if kind else [])
        try:
            r = self.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None

    def _write(self, data: bytes, kind: str = "") -> None:
        args = ["wl-copy"] + (["-t", kind] if kind else []) if self.wayland else ["xclip", "-i", "-selection", "clipboard"] + (["-t", kind] if kind else [])
        self.run(args, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=True)      # 它会留在后台守着剪贴板：输出不能接管道，接了就一直等不到头

    def __enter__(self) -> "LinuxClipboard":
        kinds = ((self.run(["wl-paste", "-l"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3).stdout if self.wayland else self._read("TARGETS")) or b"").decode("utf-8", "replace").split()
        kind = next((k for k in ("image/png", "text/uri-list") if k in kinds), "")      # 复制的是图片、文件：照原来的种类放回去
        self.kept, self.touched, self.last = (kind, self._read(kind)), False, b""
        return self

    def __exit__(self, *_exc) -> None:
        kind, data = self.kept
        if self.touched and self._read() in (self.last, None):      # 中途他自己又复制了别的就不动
            self._write(data or b"", kind if data else "")

    def put(self, text: str) -> bool:
        self.touched, self.last = True, text.encode("utf-8")
        self._write(self.last)
        return True

    def mark(self) -> None:
        self.put(f"cangjievoice-{time.monotonic_ns()}")

    def got(self, most_s: float) -> Optional[str]:
        end = time.monotonic() + most_s
        while time.monotonic() < end:
            time.sleep(0.04)
            now = self._read()
            if now is not None and now != self.last:
                self.last = now
                return now.decode("utf-8", "replace")
        return None


class LinuxBackend(DesktopBackend):
    name = "linux"
    platform = Platform.LINUX
    accessibility = "atspi"

    def __init__(self, session: Optional[str] = None, esc_window: float = 0.6, tool_timeout: float = 10.0,
                 restore_cursor: Optional[bool] = None, auto_front: Optional[bool] = None):
        self.session = session or detect_session()
        self.tool_timeout = tool_timeout
        self.restore_cursor = (os.environ.get("AV_RESTORE_CURSOR", "1").strip().lower() not in ("0", "false", "no", "off")
                               if restore_cursor is None else bool(restore_cursor))
        self.auto_front = os.environ.get("AV_AUTO_FRONT", "1") != "0" if auto_front is None else bool(auto_front)
        self._esc = DoubleTapDetector(esc_window)
        self._watch = EscWatch(self._esc)
        self._xlib: Optional[_Xlib] = None
        self._xlib_error: Optional[str] = None
        self._size: Optional[Tuple[int, int]] = None
        self._atspi_error: Optional[str] = None

    # -- 工具
    def _run(self, args: List[str], input_bytes: Optional[bytes] = None) -> bytes:
        if which(args[0]) is None:
            raise BackendUnavailable(f"找不到命令 {args[0]}")
        r = subprocess.run(args, input=input_bytes, capture_output=True, timeout=self.tool_timeout)
        if r.returncode != 0:
            raise OSError(f"{args[0]} 退出码 {r.returncode}：" + r.stderr.decode("utf-8", "replace").strip()[:300])
        return r.stdout

    def xlib(self) -> Optional[_Xlib]:
        if self._xlib is None and self._xlib_error is None and self.session == "x11":
            try:
                self._xlib = _Xlib()
            except (OSError, AttributeError, BackendUnavailable) as e:
                self._xlib_error = str(e)
        return self._xlib

    @property
    def input_tool(self) -> str:
        return "ydotool" if self.session == "wayland" else "xdotool"

    def available(self) -> bool:
        if not IS_LINUX or self.session == "none":
            return False
        return which(self.input_tool) is not None

    # -- 截屏
    def glimpse(self, wide: int = 480):
        xl = self.xlib() if IS_LINUX and self.session == "x11" else None
        return super().glimpse(wide) if xl is None else xl.grab(lambda bgrx: thin(bgrx[..., 1], wide))

    def grab(self) -> np.ndarray:
        if not IS_LINUX:
            raise BackendUnavailable("Linux 后端只能在 Linux 上运行")
        errors = []
        if self.session == "x11":
            xl = self.xlib()
            if xl is not None:
                try:
                    return xl.grab()
                except OSError as e:
                    errors.append(f"XGetImage: {e}")
            elif self._xlib_error:
                errors.append(self._xlib_error)
            for args in (["import", "-silent", "-window", "root", "ppm:-"],):
                try:
                    return decode_image(self._run(args))
                except (OSError, ValueError, BackendUnavailable, subprocess.TimeoutExpired) as e:
                    errors.append(f"{args[0]}: {e}")
            try:
                return self._grab_file(["scrot", "-z", "-o"], ".ppm")
            except (OSError, ValueError, BackendUnavailable, subprocess.TimeoutExpired) as e:
                errors.append(f"scrot: {e}")
        elif self.session == "wayland":
            try:
                return decode_image(self._run(["grim", "-t", "ppm", "-"]))
            except (OSError, ValueError, BackendUnavailable, subprocess.TimeoutExpired) as e:
                errors.append(f"grim: {e}")
            try:
                return self._grab_file(["gnome-screenshot", "-f"], ".png")
            except (OSError, ValueError, BackendUnavailable, subprocess.TimeoutExpired) as e:
                errors.append(f"gnome-screenshot: {e}")
        else:
            errors.append("没有图形会话（DISPLAY / WAYLAND_DISPLAY 都未设置）")
        raise BackendUnavailable("截屏失败：" + "；".join(errors))

    def _grab_file(self, args: List[str], suffix: str) -> np.ndarray:
        d = tempfile.mkdtemp(prefix="desktop-cap-")
        path = os.path.join(d, "shot" + suffix)
        try:
            self._run(args + [path])
            with open(path, "rb") as f:
                return decode_image(f.read())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def capture(self) -> ScreenFrame:
        px = self.grab()
        title, proc = self.foreground()
        h, w = px.shape[:2]
        self._size = (w, h)
        return ScreenFrame(w, h, pixels=px, png=None, platform=Platform.LINUX,
                           window_title=title, process_name=proc)

    def screen_size(self) -> Optional[Tuple[int, int]]:
        if self.session == "x11":
            xl = self.xlib()
            if xl is not None:
                try:
                    return xl.size()
                except OSError:
                    pass
        return self._size

    # -- 元素表（AT-SPI）
    def atspi_enabled(self, env: Optional[Mapping[str, str]] = None) -> bool:
        env = os.environ if env is None else env
        if not IS_LINUX or self.session == "none" or self._atspi_error:
            return False
        return self.session == "x11" or (env.get("AV_ATSPI_WAYLAND") or "") == "1"

    def elements(self, frame: Optional[ScreenFrame] = None) -> ElementTable:
        if not self.atspi_enabled():
            return ElementTable()
        py = which("python3") or "/usr/bin/python3"
        try:
            r = subprocess.run([py, "-c", ATSPI_SCRIPT, str(ATSPI_MAX_SCAN)], capture_output=True,
                               timeout=min(self.tool_timeout, 3.0))
            out = r.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired) as e:
            self._atspi_error = f"{type(e).__name__}: {e}"
            return ElementTable()
        if out.startswith("ERR\t"):
            self._atspi_error = "系统 python3 没有 gi.repository.Atspi（" + out[4:].strip() + "）"
            return ElementTable()
        return ElementTable(parse_atspi_lines(out)[2])

    # -- 前台窗口
    @staticmethod
    def _proc_name(pid: int) -> str:
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                return f.read().strip()
        except (OSError, ValueError):
            return ""

    def foreground(self) -> Tuple[str, str]:
        try:
            if self.session == "x11":
                wid = self._run(["xdotool", "getactivewindow"]).decode().strip()
                title = self._run(["xdotool", "getwindowname", wid]).decode("utf-8", "replace").strip()
                try:
                    pid = int(self._run(["xdotool", "getwindowpid", wid]).decode().strip())
                except (OSError, ValueError):
                    pid = 0
                return title, self._proc_name(pid) if pid else ""
            if self.session == "wayland":
                if which("hyprctl"):
                    info = json.loads(self._run(["hyprctl", "activewindow", "-j"]).decode("utf-8", "replace") or "{}")
                    return str(info.get("title", "")), str(info.get("class", ""))
                if which("swaymsg"):
                    node = find_focused(json.loads(self._run(["swaymsg", "-t", "get_tree"]).decode("utf-8", "replace")))
                    if node:
                        return str(node.get("name") or ""), str(node.get("app_id") or "")
        except (OSError, ValueError, BackendUnavailable, subprocess.TimeoutExpired):
            return "", ""
        return "", ""

    def front_pid(self) -> int:
        try:
            if self.session == "x11":
                return int(self._run(["xdotool", "getactivewindow", "getwindowpid"]).decode().strip())
            if which("hyprctl"):
                return int(json.loads(self._run(["hyprctl", "activewindow", "-j"]).decode("utf-8", "replace") or "{}").get("pid") or 0)
            if which("swaymsg"):
                return int((find_focused(json.loads(self._run(["swaymsg", "-t", "get_tree"]).decode("utf-8", "replace"))) or {}).get("pid") or 0)
        except (OSError, ValueError, BackendUnavailable, subprocess.TimeoutExpired):
            pass
        return 0

    # -- 全部窗口（X11，靠 wmctrl；没装就返回 None，交给看屏幕的那一路）
    def _wm(self, *args: str) -> str:
        return self._run(["wmctrl", *args]).decode("utf-8", "replace")

    def _xprop(self, wid, name: str) -> str:
        try:
            return self._run(["xprop", "-id", str(wid), name]).decode("utf-8", "replace")
        except (OSError, BackendUnavailable, subprocess.SubprocessError):
            return ""

    def desks(self):
        if self.session != "x11" or not which("wmctrl"):
            return None
        try:
            rows = [r.split() for r in self._wm("-d").splitlines() if r.strip()]
        except (OSError, BackendUnavailable, subprocess.SubprocessError):
            return None
        now = [i for i, r in enumerate(rows) if len(r) > 1 and r[1] == "*"]
        return (now[0], [True] * len(rows)) if now else None

    def desk_to(self, index: int) -> bool:
        """各家桌面切换的快捷键都不一样（有的干脆没设），wmctrl 直接点名去哪个。"""
        there = self.desks()
        if there is None or not 0 <= index < len(there[1]):
            return False
        try:
            self._wm("-s", str(index))
        except (OSError, BackendUnavailable, subprocess.SubprocessError):
            return False
        return any((self.desks() or (-1,))[0] == index or time.sleep(0.05) for _ in range(20))

    def can_overview(self) -> bool:
        return False      # win+tab 在 GNOME、Cinnamon 上是换软件，没有一个各家都认的键

    def scene(self) -> Optional[Scene]:
        if self.session != "x11" or not which("wmctrl"):
            return None
        try:
            rows = parse_wmctrl(self._wm("-l", "-x"))
            front = int(self._run(["xdotool", "getactivewindow"]).decode().strip() or 0)
        except (OSError, ValueError, BackendUnavailable, subprocess.SubprocessError):
            return None
        sc = Scene()
        for wid, app, title in sorted(rows, key=lambda r: r[0] != front):
            if len(sc.windows) < MAX_WINDOWS and not re.search("cangjievoice", f"{app} {title}", re.I):
                sc.windows.append(WindowInfo(len(sc.windows) + 1, wid, title, app, "_NET_WM_STATE_HIDDEN" in self._xprop(wid, "_NET_WM_STATE"), wid == front))
        return sc

    def _geometry(self, wid: int) -> Optional[Tuple[int, int, int, int]]:
        got = dict(re.findall(r"^(X|Y|WIDTH|HEIGHT)=(-?\d+)$", self._run(["xdotool", "getwindowgeometry", "--shell", str(wid)]).decode(), re.M))
        return tuple(int(got[k]) for k in ("X", "Y", "WIDTH", "HEIGHT")) if len(got) == 4 else None

    def _work_area(self) -> Tuple[int, int, int, int]:
        """去掉面板、任务栏后的范围。"""
        nums = [int(x) for x in re.findall(r"\d+", (self._run(["xprop", "-root", "_NET_WORKAREA"]).decode("utf-8", "replace").partition("=")[2]))]
        w, h = self.screen_size() or (1280, 800)
        return tuple(nums[:4]) if len(nums) >= 4 and nums[2] and nums[3] else (0, 0, w, h)

    def window_op(self, win, op: str) -> bool:
        wid, at = win.hwnd, hex(win.hwnd)
        until = lambda ok: any(ok() or time.sleep(0.08) for _ in range(20))
        state = lambda: self._xprop(wid, "_NET_WM_STATE")
        there = lambda: any(r[0] == wid for r in parse_wmctrl(self._wm("-l", "-x")))
        front = lambda: self._run(["xdotool", "getactivewindow"]).decode().strip() == str(wid)
        if op == "go":
            self._wm("-i", "-a", at)
            return until(front)
        if op == "minimize":
            self._run(["xdotool", "windowminimize", str(wid)])
            return until(lambda: "_NET_WM_STATE_HIDDEN" in state())
        if op in ("close", "quit"):      # 等同于点叉：没保存的它自己会问
            for w in [wid] if op == "close" else [r[0] for r in parse_wmctrl(self._wm("-l", "-x")) if r[1] == win.process]:
                self._wm("-i", "-c", hex(w))
            return until(lambda: not there())
        if op in ("maximize", "restore", "fullscreen", "unfull"):
            full = op in ("fullscreen", "unfull")
            on = op in ("maximize", "fullscreen")
            if op == "restore":
                self._wm("-i", "-a", at)
            self._wm("-i", "-r", at, "-b", f"{'add' if on else 'remove'},{'fullscreen' if full else 'maximized_vert,maximized_horz'}")
            mark = "_FULLSCREEN" if full else "_MAXIMIZED_VERT"
            return until(lambda: (mark in state()) is on)
        now = self._geometry(wid)
        want = window_words.box(op, self._work_area(), now) if now and op != "screen" else None
        if want is None:
            return False
        self._wm("-i", "-r", at, "-b", "remove,maximized_vert,maximized_horz")
        self._wm("-i", "-a", at)
        x, y, w, h = (round(v) for v in want)
        edge = [int(v) for v in re.findall(r"\d+", self._xprop(wid, "_NET_FRAME_EXTENTS").partition("=")[2])] or [0, 0, 0, 0]      # 窗口边框：左右上下
        self._wm("-i", "-r", at, "-e", f"0,{x},{y},{max(200, w - edge[0] - edge[1])},{max(150, h - edge[2] - edge[3])}")
        return until(lambda: window_words.landed(op, (x, y, w - edge[0] - edge[1], h - edge[2] - edge[3]), now, self._geometry(wid), 12 + edge[0], 12 + edge[2]))

    def cursor_position(self) -> Optional[Tuple[int, int]]:
        if self.session != "x11":
            return None
        try:
            return parse_mouse_shell(self._run(["xdotool", "getmouselocation", "--shell"]).decode())
        except (OSError, BackendUnavailable, subprocess.TimeoutExpired):
            return None

    def clipboard(self):
        tools = ("wl-copy", "wl-paste") if self.session == "wayland" else ("xclip",)
        return LinuxClipboard(self.session == "wayland") if all(which(t) for t in tools) else None

    # -- 急停（仅 X11）
    def _ensure_watch(self):
        xl = self.xlib()
        if xl is not None:
            self._watch.on(lambda: xl.key_down(XK_ESCAPE))

    def emergency_stop(self) -> bool:
        self._watch.asked()
        return self._esc.triggered

    def close(self):
        self._watch.off()

    # -- drive
    def _drive(self, cmd: ActionCommand) -> str:
        if not IS_LINUX:
            raise BackendUnavailable("Linux 后端只能在 Linux 上运行")
        self._ensure_watch()
        if self.session == "wayland":
            return self._drive_ydotool(cmd)
        if self.session == "x11":
            return self._drive_xdotool(cmd)
        raise BackendUnavailable("没有图形会话")

    @staticmethod
    def xdotool_click_args(cmd: ActionCommand, restore_cursor: bool = True) -> List[str]:
        """构造单次原子 xdotool 点击参数；开启 restore_cursor 时在同一进程内 mousemove restore 归位用户指针。"""
        args: List[str] = ["mousemove", str(cmd.x), str(cmd.y)] if cmd.has_point else []
        args += ["click", "--repeat", str(2 if cmd.verb == "double" else 1), XDO_BUTTON[cmd.button]]
        if cmd.has_point and restore_cursor:
            args += ["mousemove", "restore"]
        return args

    def _drive_xdotool(self, cmd: ActionCommand) -> str:
        v = cmd.verb
        x = lambda *a: self._run(["xdotool", *[str(s) for s in a]])  # noqa: E731
        if v in ("click", "double", "focus"):
            x(*self.xdotool_click_args(cmd, restore_cursor=self.restore_cursor))
            return f"xdotool {v}" + (f" @ {cmd.x},{cmd.y}" if cmd.has_point else "（原地）")
        if v == "move":
            x("mousemove", cmd.x, cmd.y)
            return f"xdotool move {cmd.x},{cmd.y}"
        if v == "drag":
            x("mousemove", cmd.x, cmd.y, "mousedown", "1")
            for px, py in stroke(cmd, 24.0, 120) if cmd.path else [(cmd.x + (cmd.x2 - cmd.x) * t, cmd.y + (cmd.y2 - cmd.y) * t) for t in (0.25, 0.5, 0.75, 1.0)]:
                x("mousemove", int(px), int(py))
                time.sleep(0.008 if cmd.path else 0.02)
            x("mouseup", "1")
            return f"xdotool drag {cmd.x},{cmd.y} → {cmd.x2},{cmd.y2}"
        if v == "scroll":
            button, n = scroll_plan(cmd.direction, cmd.amount)
            args = ["mousemove", cmd.x, cmd.y] if cmd.has_point else []
            args += ["click", "--repeat", n, button]
            if cmd.has_point and self.restore_cursor:
                args += ["mousemove", "restore"]
            x(*args)
            return f"xdotool scroll {cmd.direction} {cmd.amount}"
        if v == "type":
            if cmd.has_point:
                args = ["mousemove", cmd.x, cmd.y, "click", "1"]
                if self.restore_cursor:
                    args += ["mousemove", "restore"]
                x(*args)
                time.sleep(0.05)
            text = (cmd.text or "").replace("\r\n", "\n")
            if text:
                x("type", "--delay", "8", "--", text)
            return f"xdotool type {len(cmd.text or '')} 字"
        if v == "press":
            x("key", "--clearmodifiers", xdo_key(cmd.keys))
            return "xdotool key " + xdo_key(cmd.keys)
        if v == "open":
            return self._open(cmd.text or "")
        raise BackendUnavailable(f"未知动作 {v}")

    def _drive_ydotool(self, cmd: ActionCommand) -> str:
        v = cmd.verb
        y = lambda *a: self._run(["ydotool", *[str(s) for s in a]])  # noqa: E731
        if v in ("click", "double", "focus", "move", "scroll", "type") and cmd.has_point:
            y("mousemove", "--absolute", "-x", cmd.x, "-y", cmd.y)
        if v in ("click", "double", "focus"):
            code = 0xC0 | YDO_BUTTON[cmd.button]  # 0x40 按下 + 0x80 抬起
            y("click", "--repeat", 2 if v == "double" else 1, hex(code))
            return f"ydotool {v}" + (f" @ {cmd.x},{cmd.y}" if cmd.has_point else "（原地）")
        if v == "move":
            return f"ydotool move {cmd.x},{cmd.y}"
        if v == "drag":
            y("mousemove", "--absolute", "-x", cmd.x, "-y", cmd.y)
            y("click", hex(0x40))
            for px, py in stroke(cmd, 24.0, 120):
                y("mousemove", "--absolute", "-x", int(px), "-y", int(py))
            y("click", hex(0x80))
            return f"ydotool drag {cmd.x},{cmd.y} → {cmd.x2},{cmd.y2}"
        if v == "scroll":
            step = cmd.amount if cmd.direction in ("down", "right") else -cmd.amount
            axis = ["-x", 0, "-y", step] if cmd.direction in ("up", "down") else ["-x", step, "-y", 0]
            y("mousemove", "--wheel", *axis)
            return f"ydotool scroll {cmd.direction} {cmd.amount}"
        if v == "type":
            if cmd.has_point:
                y("click", hex(0xC0))
                time.sleep(0.05)
            text = (cmd.text or "").replace("\r\n", "\n")
            if text:
                y("type", "--", text)
            return f"ydotool type {len(cmd.text or '')} 字"
        if v == "press":
            y("key", *ydo_key_args(cmd.keys))
            return "ydotool key " + "+".join(cmd.keys)
        if v == "open":
            return self._open(cmd.text or "")
        raise BackendUnavailable(f"未知动作 {v}")

    # -- background（仅 X11：XSendEvent 投递到活动窗口，不移动光标）
    def _background(self, cmd: ActionCommand) -> str:
        if self.session != "x11":
            raise BackendUnavailable("Wayland 下没有后台输入投递接口，请改用 drive 模式")
        v = cmd.verb
        if v == "press" and has_modifier(cmd):
            raise BackendUnavailable("background 模式不支持带修饰键的组合键（" + "+".join(cmd.keys) + "），请改用 drive 模式")
        if v not in ("type", "press", "open"):
            raise BackendUnavailable(f"Linux background 模式只支持 type / press / open，不支持 {v}")
        if v == "type" and cmd.has_point:
            raise BackendUnavailable("background 模式不能先点击定位，请去掉坐标/元素或改用 drive 模式")
        if v == "open":
            return self._open(cmd.text or "")
        wid = self._run(["xdotool", "getactivewindow"]).decode().strip()
        if v == "type":
            self._run(["xdotool", "type", "--window", wid, "--delay", "8", "--", (cmd.text or "").replace("\r\n", "\n")])
            return f"xdotool(XSendEvent) type {len(cmd.text or '')} 字 window={wid}"
        self._run(["xdotool", "key", "--window", wid, xdo_key(cmd.keys)])
        return f"xdotool(XSendEvent) key {xdo_key(cmd.keys)} window={wid}"

    def _focus_running_window(self, target: str) -> Optional[str]:
        target = target.strip()
        if self.session != "x11" or not target or os.path.exists(target):
            return None
        if apps._URL_RE.match(target) or apps._DOMAIN_RE.match(target) or apps.norm_key(target) in apps.SITE_ALIASES or sites.split(target)[1] == "web":
            return None
        names = apps.candidate_names(target, "linux")
        if not names:
            return None
        pattern = "|".join(re.escape(name) for name in names)
        for field in ("--name", "--class"):
            try:
                output = self._run(["xdotool", "search", "--onlyvisible", field, pattern])
            except BackendUnavailable:
                return None
            except (OSError, subprocess.TimeoutExpired):
                continue
            for wid in output.split():
                if not wid.isdigit():
                    continue
                try:
                    self._run(xdotool_activate_args(wid.decode("ascii")))
                except (OSError, BackendUnavailable, subprocess.TimeoutExpired) as exc:
                    return f"已找到窗口 {target}，置前失败：{exc}"
                return f"FocusWindow {target}"
        return None

    def _open(self, target: str) -> str:
        if self.auto_front:
            focused = self._focus_running_window(target)
            if focused:
                return focused
        resolved = apps.default_index().resolve(target)
        t = (resolved.target or target).strip()
        if resolved.kind == "raw" and not which(t) and not re.match(r"[a-z][a-z0-9+.-]+:|[/~.]|\S+\.[a-z]{2,}(?:/|$)", t, re.I):
            raise OSError(f"没装{target.strip()[:20]}")      # xdg-open 在后台自己失败，这边看不见：不拦就成了“打开了”
        if resolved.kind == "desktop_id" and which("gtk-launch"):
            args = ["gtk-launch", t]
        elif resolved.kind == "command" or (not (":" in t or t.startswith(("/", "~", "."))) and which(t)):
            args = [t]
        else:
            opener = "xdg-open" if which("xdg-open") else "gio" if which("gio") else None
            if opener is None:
                raise BackendUnavailable("找不到 xdg-open / gio")
            args = [opener, t] if opener == "xdg-open" else ["gio", "open", t]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return " ".join(args)

    def doctor(self):
        d = super().doctor()
        d["session"] = self.session
        tools = ("xdotool", "import", "scrot") if self.session == "x11" else ("ydotool", "grim", "gnome-screenshot")
        d["tools"] = {t: bool(which(t)) for t in tools + ("xdg-open",)}
        if self.session == "x11":
            xl = self.xlib()
            d["libX11"] = "ok" if xl else (self._xlib_error or "未加载")
            if xl:
                d["screen"] = "%dx%d" % xl.size()
        d["modes"] = (["dry-run", "background(xdotool --window)", "drive(xdotool)", "guide"] if self.session == "x11"
                      else ["dry-run", "drive(ydotool)", "guide"])
        d["restore_cursor"] = self.restore_cursor if self.session == "x11" else False
        d["auto_front"] = self.auto_front
        d["emergency_stop"] = "0.6 秒内双击 Esc" if self.session == "x11" else "Wayland 下不可用"
        if self.atspi_enabled():
            d["elements"] = "AT-SPI（系统 python3 + gi.repository.Atspi）"
        else:
            d["elements"] = "无：" + (self._atspi_error or ("Wayland 下默认不用 AT-SPI 坐标" if self.session == "wayland"
                                                            else "当前会话不可用"))
        return d
