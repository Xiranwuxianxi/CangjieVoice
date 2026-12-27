"""Linux 后端：X11 / Wayland 自动检测，外部命令封装 + libX11（ctypes）。

会话类型：XDG_SESSION_TYPE → WAYLAND_DISPLAY → DISPLAY 依次判断。
- X11：截屏优先 libX11 XGetImage（ctypes，免外部工具），退回 `import -window root ppm:-`（ImageMagick）、`scrot`；
       输入用 xdotool（mousemove / click / key / type）；前台窗口 `xdotool getactivewindow`；
       急停用 XQueryKeymap 轮询 Esc（0.6 秒内连按两次）。
       background 模式：xdotool `--window` 经 XSendEvent 投递 type / 无修饰键的 press（部分应用会忽略合成事件）。
       自己的鼠标（_ghost / hold，见 OwnMouse）：浏览器、Electron、Qt 直接把事件寄给那个窗口，盖住了也行；
       别的软件用第二套鼠标键盘（XInput2 多指针），要看得见才点得到。做不到的才借用户那一个鼠标。
- Wayland：截屏 `grim -t ppm -`，退回 `gnome-screenshot -f`；输入用 ydotool（需要 ydotoold 守护进程与 uinput 权限）；
           前台窗口尝试 `hyprctl activewindow -j` / `swaymsg -t get_tree`；没有通用急停与后台投递接口，也没有自己的鼠标。
- 元素表：AT-SPI。本包不引入第三方依赖：用系统自带的 python3 + PyGObject（gi.repository.Atspi，
           多数桌面发行版默认安装）跑一段只读遍历脚本，输出与 macOS 相同的 APP/WIN/EL 制表符行，parse_atspi_lines 解析；
           没有 gi 或 Atspi 时返回空表，退化为纯视觉。Wayland 下 AT-SPI 的屏幕坐标不可靠，默认不用
           （AV_ATSPI_WAYLAND=1 强制启用）。

模块在任何系统上都能安全导入：libX11 只在首次使用时加载。
"""
from __future__ import annotations

import atexit
import contextlib
import ctypes
import ctypes.util
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Dict, List, Mapping, Optional, Tuple

import numpy as np

from .. import apps, labels, sites, window_words
from ..cursor import out_of_shot
from ..protocol import ActionCommand, ElementTable, Platform, ScreenFrame, UIElement
from ..scene import MAX_WINDOWS, Scene, WindowInfo
from .base import (stroke, thin, way as steered, BackendUnavailable, DesktopBackend, DoubleTapDetector, EscWatch, decode_image, encode_png_rgb,  # noqa: F401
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

# 页面上的字；有名字的一圈（“性别”那几个圆圈的外框）
ATSPI_TEXT_ROLES = frozenset({"static", "label", "caption", "text leaf"})
ATSPI_FRAME_ROLES = frozenset({"grouping", "panel", "radio group", "form section"})
# 能填、能勾的，按它们自己的叫法
ATSPI_FIELDS = "|".join(k for k, (role, _, _) in ATSPI_ROLES.items() if role in labels.FIELDS)

# 在系统 python3 里运行（只读）：找到 ACTIVE 状态的顶层窗口
_ATSPI_FIND = r'''
import importlib, sys
try:
    gi = importlib.import_module("gi")  # 系统 python3 的 PyGObject；本包自身不导入任何第三方模块
    gi.require_version("Atspi", "2.0")
    Atspi = importlib.import_module("gi.repository.Atspi")
except Exception as e:
    print("ERR\t" + type(e).__name__)
    sys.exit(0)
S = Atspi.StateType
def find(PID, TITLE, FRONT=False):
    desk = Atspi.get_desktop(0)
    app = win = None
    best = 0
    for i in range(desk.get_child_count()):
        a = desk.get_child_at_index(i)
        if a is None:
            continue
        for j in range(a.get_child_count()):
            w = a.get_child_at_index(j)
            if PID or TITLE:  # 点名要这一个：进程、标题都对得上的最好，只对上一样的也行
                fit = 0 if w is None else 2 * bool(TITLE and w.get_name() == TITLE) + (a.get_process_id() == PID)
                if FRONT and w is not None:  # 只是说最前面大概是它：一样像的挑自称在最前面的，都对不上就还照自称的
                    fit = 2 * fit + w.get_state_set().contains(S.ACTIVE)
                if fit > best:
                    app, win, best = a, w, fit
                if FRONT and best == 7:
                    return app, win
                continue
            if w is not None and w.get_state_set().contains(S.ACTIVE):
                app, win = a, w
                break
        if win is not None and not best:
            break
    return app, win
def picked(node):  # 下拉框里选着的那一项
    try:
        one = Atspi.Selection.get_selected_child(node, 0)
        if one is not None and one.get_name():
            return one.get_name()
    except Exception:
        pass
    try:  # 谷歌浏览器收起来的下拉不说选了哪项，只在下拉框自己身上写着“第几个、共几个”
        at = node.get_attributes() or {}
        nth, all_ = (int(at["posinset"]), int(at["setsize"])) if at.get("tag") == "select" else (0, 0)
    except Exception:
        nth = all_ = 0
    stack, seen, items = [node], 0, []
    while stack and seen < 400:
        n = stack.pop()
        seen += 1
        if n is not node and n.get_state_set().contains(S.SELECTED) and n.get_name():
            return n.get_name()
        if n.get_role_name() in ("menu item", "list item"):
            items.append(n)
            continue
        stack.extend(c for c in (n.get_child_at_index(k) for k in range(min(n.get_child_count(), 300) - 1, -1, -1)) if c is not None)
    return items[nth - 1].get_name() if 0 < nth <= len(items) == all_ else ""
'''

# 遍历可见控件
ATSPI_SCRIPT = _ATSPI_FIND + r'''
FIELDS = set("''' + ATSPI_FIELDS + r'''".split("|"))
TYPED = FIELDS - {"check box", "radio button"}
def label(node):  # 没名字的才问：软件自己连好的标题，再是框里的灰字、说明。浏览器早把这些算进名字里了，不白问
    if WEB:
        return ""
    try:
        for r in node.get_relation_set() or []:
            if r.get_relation_type() == Atspi.RelationType.LABELLED_BY:
                got = " ".join(filter(None, (r.get_target(i).get_name() for i in range(r.get_n_targets()))))
                if got:
                    return got
        return hint(node) or node.get_description() or ""
    except Exception:
        return ""
def hint(node):  # 框里的灰字
    try:
        at = node.get_attributes() or {}
        return at.get("placeholder-text") or at.get("placeholder") or (node.get_name() if at.get("name-from") == "placeholder" else "")  # 谷歌浏览器拿灰字当了名字，就只说名字是哪来的
    except Exception:
        return ""
LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 800
app, win = find(*((int(sys.argv[2]), sys.argv[3], len(sys.argv) > 4) if len(sys.argv) > 3 else (0, "")))
if win is None:
    sys.exit(0)
try:
    WEB = app.get_toolkit_name() in ("Chromium", "Gecko")
except Exception:
    WEB = False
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
        role, name = clean(node.get_role_name()), clean(node.get_name())
        print("EL\t%s\t%s\t%d\t%d\t%d\t%d\t%s\t%s\t%s\t%s\t%s" % (role, name,
              e.x, e.y, e.width, e.height, "true" if en else "false", "true" if ml else "false",
              clean(label(node)) if role in FIELDS and not name.strip() else "",
              clean(picked(node)) if role == "combo box" and name.strip() and not WEB else "",
              clean(hint(node)) if role in TYPED else ""))
    except Exception:
        continue
'''

# 一直开着等人问“这个位置的框里是什么”：现起一个 python 要一两百毫秒，写完一格核对一格等不起。没人问就自己退出
ATSPI_READER = _ATSPI_FIND + r'''
import json, select
FIELDS = set("''' + ATSPI_FIELDS + r'''".split("|"))
def fits(node, box, slack=2):
    e = node.get_extents(Atspi.CoordType.SCREEN)
    return max(abs(a - b) for a, b in zip((e.x, e.y, e.width, e.height), box)) <= slack
def holds(node, x, y):
    e = node.get_extents(Atspi.CoordType.SCREEN)
    return e.width <= 0 or e.height <= 0 or e.x <= x < e.x + e.width and e.y <= y < e.y + e.height
def at(win, box):
    x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
    node = win
    for _ in range(40):  # 先直接问这个点上是谁
        try:
            node = Atspi.Component.get_accessible_at_point(node, x, y, Atspi.CoordType.SCREEN)
        except Exception:
            node = None
        up = node
        for _ in range(4):
            if up is None:
                break
            if up.get_role_name() in FIELDS and fits(up, box):
                return up
            up = up.get_parent()
        if node is None or node.get_child_count() == 0:
            break
    stack, seen = [win], 0
    while stack and seen < 800:  # 问不出来的，只往罩着这个点的那几层里找
        node = stack.pop()
        seen += 1
        try:
            if node is not win and not holds(node, x, y):
                continue
            if node.get_role_name() in FIELDS and fits(node, box):
                return node
            stack.extend(c for c in (node.get_child_at_index(k) for k in range(min(node.get_child_count(), 300))) if c is not None)
        except Exception:
            continue
def text(node):
    return Atspi.Text.get_text(node, 0, Atspi.Text.get_character_count(node)).replace(chr(0xFFFC), "")
def value(node):
    role, st = node.get_role_name(), node.get_state_set()
    if role == "password text":
        return None
    if role in ("check box", "radio button"):
        return None if st.contains(S.INDETERMINATE) else "1" if st.contains(S.CHECKED) else "0"
    if role == "combo box":
        for get in (lambda: picked(node), lambda: text(node), node.get_name):
            try:
                got = get()
            except Exception:
                continue
            if got:
                return got
        return None
    return text(node)
while select.select([sys.stdin], [], [], 180)[0]:
    line = sys.stdin.readline()
    if not line:
        break
    try:
        pid, title, box, front = json.loads(line)
        win = find(pid, title, front)[1]
        node = win and at(win, box)
        got = value(node) if node else None
    except Exception:
        got = None
    print(json.dumps(got), flush=True)
'''


def parse_atspi_lines(text: str, scale: float = 1.0, limit: int = ATSPI_MAX_ELEMENTS) -> Tuple[str, str, List[UIElement]]:
    """解析 ATSPI_SCRIPT 输出 → (应用名, 窗口标题, 元素列表)。与 macOS parse_ax_lines 同格式、同契约：
    角色统一到 COMMON_ROLES，密码框 / 验证码框标 sensitive，零尺寸与未知角色丢弃，弹窗内元素标 popup。纯函数。"""
    app, title, popup, normal, secret, texts, frames = "", "", False, [], [], [], []
    seen, chosen = set(), set()
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if parts[0] == "APP" and len(parts) >= 2:
            app = parts[1].strip()
        elif parts[0] == "WIN" and len(parts) >= 2:
            title = parts[1].strip()
            popup = (parts[2].strip().lower() if len(parts) > 2 else "") in POPUP_ROLES
        elif parts[0] == "EL" and len(parts) >= 7:
            native = parts[1].strip().lower()
            info = ATSPI_ROLES.get(native)
            aside = texts if native in ATSPI_TEXT_ROLES else frames if native in ATSPI_FRAME_ROLES else None
            if info is None and (aside is None or not parts[2].strip()):
                continue
            try:
                x, y, w, h = (float(v) for v in parts[3:7])
            except ValueError:
                continue
            if w <= 0 or h <= 0 or x < -10000 or y < -10000:
                continue
            name = parts[2].strip()
            bounds = (int(round(x * scale)), int(round(y * scale)), int(round(w * scale)), int(round(h * scale)))
            if info is None:
                aside.append((name, bounds))
                continue
            role, sensitive, multiline = info
            name = name or labels.clean(parts[9] if len(parts) > 9 else "")
            if (role, bounds) in seen:
                continue
            seen.add((role, bounds))
            enabled = parts[7].strip().lower() != "false" if len(parts) > 7 else True
            multiline = multiline or (len(parts) > 8 and parts[8].strip().lower() == "true")
            if role == "combobox" and name and len(parts) > 10 and parts[10].strip() == name:
                chosen.add(bounds)      # 名字就是现在选着的那一项（GTK 这样报）：等于没名字
            item = (role, name, bounds, enabled, multiline, parts[11].strip() if len(parts) > 11 else "")
            (secret if sensitive or is_sensitive_field(role, name) else normal).append(item)
    out: List[UIElement] = []
    for role, name, bounds, enabled, ml, hint in normal[:limit]:
        out.append(UIElement(len(out) + 1, role, name, bounds, popup=popup, enabled=enabled, multiline=ml, value=name if bounds in chosen else "", hint=hint))
    for role, name, bounds, enabled, ml, hint in secret:
        out.append(UIElement(len(out) + 1, role, name, bounds, sensitive=True, popup=popup, enabled=enabled, multiline=ml, hint=hint))
    labels.named(out, texts, frames)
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


def _pixels(im: XImage) -> np.ndarray:
    """XImage 的像素，不另抄一份（能就地改）：XDestroyImage 之前要用完。"""
    buf = (ctypes.c_ubyte * (im.bytes_per_line * im.height)).from_address(im.data)
    return np.frombuffer(buf, dtype=np.uint8).reshape(im.height, im.bytes_per_line)[:, :im.width * 4].reshape(im.height, im.width, 4)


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
            ("XInitThreads", c_int, []), ("XOpenDisplay", vp, [ctypes.c_char_p]), ("XCloseDisplay", c_int, [vp]),
            ("XDefaultScreen", c_int, [vp]), ("XRootWindow", c_ulong, [vp, c_int]),
            ("XDisplayWidth", c_int, [vp, c_int]), ("XDisplayHeight", c_int, [vp, c_int]),
            ("XGetImage", ctypes.POINTER(XImage), [vp, c_ulong, c_int, c_int, ctypes.c_uint, ctypes.c_uint, c_ulong, c_int]),
            ("XDestroyImage", c_int, [ctypes.POINTER(XImage)]),
            ("XQueryKeymap", c_int, [vp, ctypes.c_char * 32]), ("XKeysymToKeycode", ctypes.c_ubyte, [vp, c_ulong]),
        ]:
            f = getattr(x, name)
            f.restype, f.argtypes = res, args
        x.XInitThreads()      # 截画面、看急停键在不同线程里。Ubuntu 22.04 的 libX11 不先说一声，撞上了整个程序就没了
        self.display = x.XOpenDisplay(None)
        if not self.display:
            raise BackendUnavailable("无法连接 X 服务器（DISPLAY 未设置或无权限）")
        self.screen = x.XDefaultScreen(self.display)

    def size(self) -> Tuple[int, int]:
        return self.x.XDisplayWidth(self.display, self.screen), self.x.XDisplayHeight(self.display, self.screen)

    def grab(self, take=None, paste=None) -> np.ndarray:
        """paste(整屏的 BGRX) 在取走之前就地改几块：认准的窗口被盖住时，把它自己的画面贴回原处。"""
        w, h = self.size()
        root = self.x.XRootWindow(self.display, self.screen)
        img = self.x.XGetImage(self.display, root, 0, 0, w, h, 0xFFFFFFFF, ZPIXMAP)
        if not img:
            raise OSError("XGetImage 失败")
        try:
            im = img.contents
            if im.bits_per_pixel != 32:
                raise OSError(f"不支持的像素格式：{im.bits_per_pixel} bit")
            bgrx = _pixels(im)
            if paste is not None:
                paste(bgrx)
            return np.ascontiguousarray(bgrx[..., 2::-1]) if take is None else take(bgrx)
        finally:
            self.x.XDestroyImage(img)

    def key_down(self, keysym: int) -> bool:
        code = self.x.XKeysymToKeycode(self.display, keysym)
        keys = (ctypes.c_char * 32)()
        self.x.XQueryKeymap(self.display, keys)
        return bool(keys.raw[code // 8] >> (code % 8) & 1) if code else False


# ---------------------------------------------------------------- 自己的鼠标（仅 X11）
_P, _I, _N, _L = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong
KEY_DOWN, KEY_UP, PRESS, RELEASE, MOVE, FOCUS_IN, FOCUS_OUT = 2, 3, 4, 5, 6, 9, 10
MOD_BITS = {"shift": 1, "ctrl": 4, "cmd": 4, "alt": 8, "win": 64}
MOD_SYMS = {"ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "super": "Super_L"}
CAPTION, EDGE = 48, 6      # 自己画标题栏的窗口：顶上这一条、四边这几个像素，拖它是挪窗口、改大小


class _XEvent(ctypes.Structure):      # 键盘、按钮、移动三种事件前面都一样
    _fields_ = [("type", _I), ("serial", _L), ("sent", _I), ("display", _P), ("window", _L), ("root", _L), ("sub", _L), ("time", _L),
                ("x", _I), ("y", _I), ("x_root", _I), ("y_root", _I), ("state", _N), ("detail", _N), ("same", _I), ("pad", ctypes.c_long * 24)]


class _XFocus(ctypes.Structure):
    _fields_ = [("type", _I), ("serial", _L), ("sent", _I), ("display", _P), ("window", _L), ("mode", _I), ("detail", _I), ("pad", ctypes.c_long * 24)]


class _XClient(ctypes.Structure):
    _fields_ = [("type", _I), ("serial", _L), ("sent", _I), ("display", _P), ("window", _L), ("kind", _L), ("format", _I), ("data", ctypes.c_long * 5), ("pad", ctypes.c_long * 24)]


class _XkbKey(ctypes.Structure):
    _fields_ = [("kinds", ctypes.c_ubyte * 4), ("groups", ctypes.c_ubyte), ("width", ctypes.c_ubyte), ("offset", ctypes.c_ushort)]


class _XkbMap(ctypes.Structure):
    _fields_ = [("size_types", ctypes.c_ubyte), ("n_types", ctypes.c_ubyte), ("types", _P), ("size_syms", ctypes.c_ushort), ("n_syms", ctypes.c_ushort),
                ("syms", ctypes.POINTER(_L)), ("keys", ctypes.POINTER(_XkbKey)), ("mods", _P)]


class _XkbDesc(ctypes.Structure):      # 只写到用得着的那一格
    _fields_ = [("display", _P), ("flags", ctypes.c_ushort), ("device", ctypes.c_ushort), ("low", ctypes.c_ubyte), ("high", ctypes.c_ubyte), ("controls", _P), ("server", _P),
                ("map", ctypes.POINTER(_XkbMap))]


class _XkbChanges(ctypes.Structure):
    _fields_ = [("changed", ctypes.c_ushort), ("aside", ctypes.c_ubyte * 4), ("first", ctypes.c_ubyte), ("n", ctypes.c_ubyte), ("rest", ctypes.c_ubyte * 11), ("mods", ctypes.c_ushort), ("pad", _L * 4)]


class _XError(ctypes.Structure):
    _fields_ = [("type", _I), ("display", _P), ("id", _L), ("serial", _L), ("code", ctypes.c_ubyte), ("request", ctypes.c_ubyte), ("minor", ctypes.c_ubyte)]


class _XAttrs(ctypes.Structure):
    _fields_ = [(n, _I) for n in ("x", "y", "width", "height", "border", "depth")] + [("visual", _P), ("root", _L)] + [
        (n, _I) for n in ("cls", "bit_gravity", "win_gravity", "backing")] + [("planes", _L), ("pixel", _L), ("save_under", _I), ("colormap", _L),
        ("installed", _I), ("map_state", _I), ("all_events", _L), ("your_events", _L), ("no_propagate", _L), ("loose", _I), ("screen", _P)]


class _XIDevice(ctypes.Structure):
    _fields_ = [("id", _I), ("name", ctypes.c_char_p), ("use", _I), ("attached", _I), ("enabled", _I), ("n", _I), ("classes", _P)]


class _XIAdd(ctypes.Structure):
    _fields_ = [("type", _I), ("name", ctypes.c_char_p), ("core", _I), ("enable", _I), ("pad", ctypes.c_long * 4)]


class _XIRemove(ctypes.Structure):
    _fields_ = [("type", _I), ("id", _I), ("mode", _I), ("pointer", _I), ("keyboard", _I), ("pad", ctypes.c_long * 4)]


class _XIMask(ctypes.Structure):
    _fields_ = [("id", _I), ("len", _I), ("mask", ctypes.c_char_p)]


class _XIMods(ctypes.Structure):
    _fields_ = [("mods", _I), ("status", _I)]


def toolkit(maps: str) -> str:
    """看这个进程装着什么库，定怎么把鼠标键盘交给它：
    "web"（Chromium、Electron）、"qt" 认寄来的事件；"no" 没把握（Java、Wine 自己去问鼠标在哪，问到的是用户那一个）；
    别的都是 ""，用第二套鼠标键盘（GTK、Firefox、xterm 不认寄来的）。"""
    if re.search(r"/(?:chrome_100_percent|resources)\.pak$", maps, re.M):
        return "web"
    if re.search(r"/libQt\dXcbQpa", maps):
        return "qt"
    return "no" if re.search(r"/(?:libjvm\.so|wine)", maps) else ""


class OwnMouse:
    """X11 上自己的一套鼠标键盘。单开一条连接，跟截屏、看 Esc 的那条不混。

    寄事件（send / focus）：XSendEvent 直接给那个窗口，不经过鼠标，盖住了也收得到。先寄一个“你有焦点了”，不然 Chromium、Qt
    一被点就会自己跳到最前面、把用户的焦点抢走。
    第二套鼠标键盘（push / press / lift / tap）：XInput2 加一对主设备，用到才加，名字带进程号；关掉、退出时拿走，
    上次没来得及拿走的（进程已经不在了）下次加之前先清掉。窗口管理器给每个窗口都挂着“一点就激活、提到最前”，
    所以按下之前在这一路窗口上先挂上自己的，收到了再原样放行（XIReplayDevice），轮不到它们。"""

    NAME = "CangjieVoice"
    LEARN_S, LEARN_AGAIN_S, DONE_S, PACE = 0.35, 0.12, 0.2, 0.001      # 改了键位表，等软件重新读一遍，读完之前打的汉字会丢，头一回最慢；改别的字之前等它认完。会答话的不用干等
    ASK_S, AFTER_S = 1.5, 0.0      # 答话最多等多久；答了以后再等多久

    def __init__(self):
        if not IS_LINUX:
            raise BackendUnavailable("X11 只在 Linux 上可用")
        x = self.x = ctypes.CDLL("libX11.so.6")
        self.xi, self.xt, self.xc = (self._lib(n) for n in ("libXi.so.6", "libXtst.so.6", "libXcomposite.so.1"))
        ref, ints = ctypes.POINTER, [_P, _L, _I, _I]
        self._sign(x, [
            ("XInitThreads", _I, []), ("XOpenDisplay", _P, [ctypes.c_char_p]), ("XCloseDisplay", _I, [_P]), ("XDefaultRootWindow", _L, [_P]),
            ("XSync", _I, [_P, _I]), ("XFlush", _I, [_P]), ("XFree", _I, [_P]), ("XSetErrorHandler", _P, [_P]), ("XInternAtom", _L, [_P, ctypes.c_char_p, _I]),
            ("XSendEvent", _I, [_P, _L, _I, ctypes.c_long, _P]), ("XQueryTree", _I, [_P, _L, ref(_L), ref(_L), ref(ref(_L)), ref(_N)]),
            ("XTranslateCoordinates", _I, [_P, _L, _L, _I, _I, ref(_I), ref(_I), ref(_L)]),
            ("XGetGeometry", _I, [_P, _L, ref(_L), ref(_I), ref(_I), ref(_N), ref(_N), ref(_N), ref(_N)]),
            ("XGetWindowAttributes", _I, [_P, _L, ref(_XAttrs)]), ("XGetSelectionOwner", _L, [_P, _L]), ("XFreePixmap", _I, [_P, _L]),
            ("XGetWindowProperty", _I, [_P, _L, _L, ctypes.c_long, ctypes.c_long, _I, _L, ref(_L), ref(_I), ref(_L), ref(_L), ref(_P)]),
            ("XGetImage", ref(XImage), ints + [_N, _N, _L, _I]), ("XDestroyImage", _I, [ref(XImage)]),
            ("XStringToKeysym", _L, [ctypes.c_char_p]), ("XKeysymToKeycode", ctypes.c_ubyte, [_P, _L]), ("XkbKeycodeToKeysym", _L, [_P, ctypes.c_ubyte, _I, _I]),
            ("XChangeKeyboardMapping", _I, [_P, _I, _I, ref(_L), _I]), ("XSelectInput", _I, [_P, _L, ctypes.c_long]), ("XCheckTypedEvent", _I, [_P, _I, _P]),
            ("XkbGetMap", _P, [_P, _N, _N]), ("XkbChangeTypesOfKey", _I, [_P, _I, _I, _N, ref(_I), _P]), ("XkbChangeMap", _I, [_P, _P, _P]), ("XkbFreeKeyboard", None, [_P, _N, _I]),
            ("XkbGetState", _I, [_P, _N, _P]), ("XkbLockGroup", _I, [_P, _N, _N])])
        if self.xi:
            self._sign(self.xi, [
                ("XIQueryVersion", _I, [_P, ref(_I), ref(_I)]), ("XIQueryDevice", ref(_XIDevice), [_P, _I, ref(_I)]), ("XIFreeDeviceInfo", None, [_P]),
                ("XIChangeHierarchy", _I, [_P, _P, _I]), ("XISetFocus", _I, [_P, _I, _L, _L]), ("XISetClientPointer", _I, [_P, _L, _I]), ("XIGetClientPointer", _I, [_P, _L, ref(_I)]),
                ("XIGrabButton", _I, [_P, _I, _I, _L, _L, _I, _I, _I, ref(_XIMask), _I, ref(_XIMods)]),
                ("XIUngrabButton", _I, [_P, _I, _I, _L, _I, ref(_XIMods)]), ("XIAllowEvents", _I, [_P, _I, _I, _L])])
        if self.xt:
            self._sign(self.xt, [("XTestFakeMotionEvent", _I, [_P, _I, _I, _I, _L]), ("XTestFakeButtonEvent", _I, [_P, _N, _I, _L]),
                                 ("XTestFakeKeyEvent", _I, [_P, _N, _I, _L])])
        if self.xc:
            self._sign(self.xc, [("XCompositeQueryExtension", _I, [_P, ref(_I), ref(_I)]), ("XCompositeNameWindowPixmap", _L, [_P, _L]),
                                 ("XCompositeRedirectWindow", _I, [_P, _L, _I]), ("XCompositeUnredirectWindow", _I, [_P, _L, _I])])
        x.XInitThreads()      # 截画面和点鼠标可能在两个线程里
        self.d = x.XOpenDisplay(None)
        if not self.d:
            raise BackendUnavailable("无法连接 X 服务器")
        self.k = None      # 看键位用的那条连接
        self.root = x.XDefaultRootWindow(self.d)
        self._hush()
        if self.xc and not self.xc.XCompositeQueryExtension(self.d, _I(), _I()):
            self.xc = None
        self.master, self.board = 0, 0      # 自己那个指针、那把键盘的编号；还没加是 0，加不了是 -1
        self._atoms: Dict[str, int] = {}
        self._kinds: Dict[int, Tuple[int, str]] = {}
        self._learnt: set = set()     # 打过汉字的窗口
        self._lent: Dict[int, int] = {}      # 借来写着字的键：键码 → 字，最久没用的在前
        self._mine: Dict[int, int] = {}      # 自己那把键盘上写着的
        self._last = 0
        self._mute: set = set()
        self._apart: set = set()      # 已经请服务器单独存一份画面的窗口
        self._bye = self.close
        atexit.register(self._bye)

    @staticmethod
    def _lib(name: str):
        try:
            return ctypes.CDLL(name)
        except OSError:
            return None

    @staticmethod
    def _sign(lib, table) -> None:
        for name, res, args in table:
            f = getattr(lib, name)
            f.restype, f.argtypes = res, args

    def _hush(self) -> None:
        """窗口随时会没了，而 Xlib 碰到一点错就让整个程序退出：自己这条连接上的错都不算事，别人的照旧交给原来那位。"""
        kind = ctypes.CFUNCTYPE(_I, _P, ctypes.POINTER(_XError))
        old: list = []

        def on(d, e):
            return old[0](d, e) if d not in (self.d, self.k) and old and old[0] else 0
        self._on_error = kind(on)
        was = self.x.XSetErrorHandler(ctypes.cast(self._on_error, _P))
        old.append(kind(was) if was else None)
        _KEEP.append(self._on_error)      # 换下来之前都要留着

    # -- 窗口
    def tree(self, w: int) -> Tuple[int, List[int]]:
        """(上一层窗口, 里面的窗口，从下往上)。"""
        root, up, kids, n = _L(), _L(), ctypes.POINTER(_L)(), _N()
        if not self.x.XQueryTree(self.d, w, root, up, kids, n):
            return 0, []
        out = [int(kids[i]) for i in range(n.value)]
        if n.value:
            self.x.XFree(kids)
        return int(up.value or 0), out

    def _child(self, w: int, x: int, y: int) -> Tuple[int, int, int]:
        """屏幕上这一点：在 w 里面的坐标，和正好在它底下的那个小窗口。"""
        a, b, c = _I(), _I(), _L()
        self.x.XTranslateCoordinates(self.d, self.root, w, int(x), int(y), a, b, c)
        return a.value, b.value, int(c.value or 0)

    def path(self, x: int, y: int) -> List[int]:
        """这一点从最外面那层往里的一串窗口（不算桌面底）。"""
        out, w = [], self._child(self.root, x, y)[2]
        while w and len(out) < 32:
            out.append(w)
            w = self._child(w, x, y)[2]
        return out

    def inner(self, w: int, x: int, y: int) -> int:
        """w 里面、同一个软件的、最里层的那个窗口：别的进程塞在里面画画用的不算。"""
        for _ in range(32):
            c = self._child(w, x, y)[2]
            if not c or not self.same(c, w):
                break
            w = c
        return w

    @staticmethod
    def same(a: int, b: int) -> bool:
        """是不是同一个软件（同一条连接）开的窗口。"""
        return a >> 21 == b >> 21

    def attrs(self, w: int) -> Optional[_XAttrs]:
        a = _XAttrs()
        return a if self.x.XGetWindowAttributes(self.d, w, a) else None

    def shown(self, w: int) -> bool:
        a = self.attrs(w)
        return a is not None and a.map_state == 2

    def loose(self, w: int) -> bool:
        """菜单、下拉这类不归窗口管理器管的小窗口。窗口管理器给软件套的外框也这么标，里面装着软件窗口的不算；它自己的菜单也不算。"""
        a = self.attrs(w)
        wm = (self.prop(self.root, "_NET_SUPPORTING_WM_CHECK") or [0])[0]
        return bool(a and a.loose and not self.client(w) and not (wm and self.same(w, wm)))

    def client(self, top: int) -> int:
        """外框里装着的那个软件窗口；没套外框的就是它自己；不是软件窗口是 0。"""
        look = [top]
        for _ in range(3):
            for w in look:
                if self.prop(w, "WM_STATE"):
                    return w
            look = [k for w in look for k in self.tree(w)[1]][:80]
        return 0

    def top(self, w: int) -> int:
        """它最外面的那一层（窗口管理器套的框）。"""
        for _ in range(16):
            up = self.tree(w)[0]
            if up in (0, self.root):
                return w if up else 0
            w = up
        return 0

    def box(self, w: int) -> Optional[Tuple[int, int, int, int]]:
        a = self.attrs(w)
        if a is None:
            return None
        x, y, _ = self._child(w, 0, 0)
        return -x, -y, a.width - x, a.height - y

    def atom(self, name: str) -> int:
        if name not in self._atoms:
            self._atoms[name] = self.x.XInternAtom(self.d, name.encode(), 0)
        return self._atoms[name]

    def prop(self, w: int, name: str) -> List[int]:
        """窗口上记着的一串数；没有就是空的。"""
        kind, size, n, left, data = _L(), _I(), _L(), _L(), _P()
        if self.x.XGetWindowProperty(self.d, w, self.atom(name), 0, 16, 0, 0, kind, size, n, left, data) or not data.value:
            return []
        try:
            return list((_L * n.value).from_address(data.value)) if size.value == 32 else []
        finally:
            self.x.XFree(data)

    def active(self) -> int:
        """用户真正在用的那个窗口。"""
        return (self.prop(self.root, "_NET_ACTIVE_WINDOW") or [0])[0]

    def kind(self, w: int) -> str:
        """见 toolkit()；一个软件只查一次。菜单、下拉上没写进程号，跟开它的那个窗口算一家。"""
        pid, was = (self.prop(w, "_NET_WM_PID") or [0])[0], self._kinds.get(w >> 21)
        if was and (pid == was[0] or not pid and not self.prop(w, "WM_STATE")):
            return was[1]
        try:
            with open(f"/proc/{pid}/maps", encoding="utf-8", errors="replace") as f:
                kind = toolkit(f.read())
        except OSError:      # 装在沙箱里的看不到：按通用的办法来
            return ""
        self._kinds[w >> 21] = pid, kind      # 软件关了，号会发给下一个：进程号变了就重查
        return kind

    # -- 寄事件
    def send(self, w: int, kind: int, x: int, y: int, detail: int = 0, state: int = 0) -> None:
        a, b, _ = self._child(w, x, y)
        e = _XEvent(type=kind, sent=1, display=self.d, window=w, root=self.root, time=int(time.monotonic() * 1000) & 0xFFFFFFFF,
                    x=a, y=b, x_root=int(x), y_root=int(y), state=state, detail=detail, same=1)
        self.x.XSendEvent(self.d, w, 0, 0, ctypes.byref(e))
        self.x.XFlush(self.d)

    def focus(self, w: int, on: bool) -> None:
        e = _XFocus(type=FOCUS_IN if on else FOCUS_OUT, sent=1, display=self.d, window=w, mode=0, detail=3)
        self.x.XSendEvent(self.d, w, 0, 0, ctypes.byref(e))
        self.x.XFlush(self.d)

    def dragging(self) -> int:
        """正拿着东西跨窗口拖的是谁（网页里能拖的图、文件）；没有是 0。"""
        return int(self.x.XGetSelectionOwner(self.d, self.atom("XdndSelection")) or 0)

    # -- 第二套鼠标键盘
    def _masters(self) -> List[Tuple[int, str, int]]:
        """主指针：(编号, 名字, 配着的那把键盘)。"""
        n = _I()
        got = self.xi.XIQueryDevice(self.d, 1, n)
        if not got:
            return []
        out = [(got[i].id, (got[i].name or b"").decode("utf-8", "replace"), got[i].attached) for i in range(n.value) if got[i].use == 1]
        self.xi.XIFreeDeviceInfo(got)
        return out

    def _remove(self, device: int) -> None:
        self.xi.XIChangeHierarchy(self.d, ctypes.byref(_XIRemove(2, device, 2, 0, 0)), 1)

    def ready(self) -> bool:
        """有没有自己的指针（没有就加一个），而且这条连接管的确实是它：不确定就不能动，动了就是用户那一个。"""
        if not (self.xi and self.xt) or self.master < 0:
            return False
        if not self.master:
            if self.xi.XIQueryVersion(self.d, _I(2), _I(2)):
                self.master = -1
                return False
            for i, name, _ in self._masters():
                m = re.match(rf"{self.NAME}-(\d+) pointer$", name)
                if m and not os.path.exists(f"/proc/{m[1]}"):
                    self._remove(i)
            name = f"{self.NAME}-{os.getpid()}"
            self.xi.XIChangeHierarchy(self.d, ctypes.byref(_XIAdd(1, name.encode(), 1, 1)), 1)
            self.x.XSync(self.d, 0)
            self.master, self.board = next(((i, k) for i, n, k in self._masters() if n == name + " pointer"), (-1, 0))
            if self.master < 0:
                return False
            self.listen(False)
            self.xi.XISetClientPointer(self.d, 0, self.master)
            self.x.XSync(self.d, 0)
            time.sleep(0.05)      # 各软件知道多了一个鼠标
        now = _I()
        return bool(self.xi.XIGetClientPointer(self.d, 0, now)) and now.value == self.master

    def listen(self, on: bool) -> None:
        """第二把键盘平时没有焦点，打字时才跟着它的鼠标走：一直跟着的话，Tk 在鼠标离开时会把用户的焦点也弄丢。"""
        self.xi.XISetFocus(self.d, self.board, int(on), 0)
        self.x.XSync(self.d, 1)

    def push(self, x: int, y: int) -> None:
        self.xt.XTestFakeMotionEvent(self.d, -1, int(x), int(y), 0)
        self.x.XSync(self.d, 1)

    def press(self, x: int, y: int, button: int) -> None:
        ways = [self.root] + self.path(x, y)
        mask, any_ = _XIMask(self.master, 1, b"\x10"), -2 ** 31      # 只要“按下”；修饰键不管按没按
        for w in ways:
            self.xi.XIGrabButton(self.d, self.master, button, w, 0, 0, 1, 0, mask, 1, _XIMods(any_, 0))
        self.xt.XTestFakeButtonEvent(self.d, button, 1, 0)
        self.x.XSync(self.d, 0)
        for _ in ways:
            self.xi.XIAllowEvents(self.d, self.master, 2, 0)      # 原样放行，往里再走一层
            self.x.XSync(self.d, 0)
        for w in ways:
            self.xi.XIUngrabButton(self.d, self.master, button, w, 1, _XIMods(any_, 0))
        self.x.XSync(self.d, 1)

    def lift(self, button: int) -> None:
        self.xt.XTestFakeButtonEvent(self.d, button, 0, 0)
        self.x.XSync(self.d, 1)

    # -- 键盘：给了 to 就寄给那个窗口，没给就用第二把键盘
    def layout(self) -> None:
        """重新读一遍用户那把键盘的键位（他随时会换）：软件不管字从哪来，都按那一份认。所以单开一条没换过指针的连接。"""
        if self.k:
            self.x.XCloseDisplay(self.k)
        self.k = self.x.XOpenDisplay(None)
        if not self.k:
            raise BackendUnavailable("无法连接 X 服务器")

    def code(self, name: str) -> int:
        """按键名（xdotool 的叫法）→ 键码；键盘上没有是 0。"""
        return self.x.XKeysymToKeycode(self.k, self.x.XStringToKeysym(MOD_SYMS.get(name, name).encode()))

    def key(self, code: int, down: bool, to: int = 0, state: int = 0, d=None) -> None:
        if to:
            return self.send(to, KEY_DOWN if down else KEY_UP, 0, 0, code, state)
        self.xt.XTestFakeKeyEvent(d or self.d, code, int(down), 0)
        self.x.XSync(d or self.d, 1)

    def tap(self, codes: List[int], to: int = 0, d=None) -> None:
        """依次按下，再倒着抬起。"""
        bits = {self.code(n): MOD_BITS[m] for n, m in (("shift", "shift"), ("ctrl", "ctrl"), ("alt", "alt"), ("super", "win"))}
        state = 0
        for c in codes:
            self.key(c, True, to, state, d)
            state |= bits.get(c, 0)
        for c in reversed(codes):
            self.key(c, False, to, state, d)
            state &= ~bits.get(c, 0)

    def write(self, text: str, to: int = 0, win: int = 0, real: bool = False) -> None:
        """打字。键盘上没有的字（汉字）借空着的键：键位表上先写好，再按。
        软件收到一下按键，是拿它当时看到的键位表去认的，忙起来会晚一截：字还没认完就把那个键改成别的字，“小明”就成了“小小”。
        所以借来的键不急着还，同一个字下回接着用；不够了要改给别的字，先问过它前面的都认完没有（heard）。
        win：字打给谁，问话用；real：用用户那把键盘（字进他眼前的窗口）。"""
        self.layout()
        win, out = to or win, self.k if real else self.d
        shift, at = self.code("shift"), lambda c, up: self.x.XkbKeycodeToKeysym(self.k, c, 0, up)      # noqa: E731
        left = {c: at(c, 0) for c in range(9, 255) if at(c, 0) == at(c, 1) and 0x1002E80 <= at(c, 0) <= 0x100FFFF and c not in self._lent}      # 上次没来得及还的（程序被强行关掉）：两层都是同一个汉字。再往上是音量、“新标签页”那些键，不能动
        self._lent = {**left, **{c: s for c, s in self._lent.items() if at(c, 0) == s}}      # 他换过键盘布局，借的就都没了
        spare = [c for c in range(9, 255) if not at(c, 0) and not at(c, 1)] + list(self._lent)      # 空着的先用，再是最久没用过的
        have = {s: c for c, s in self._lent.items()}

        def find(ch):
            sym = {"\n": 0xFF0D, "\t": 0xFF09}.get(ch) or (ord(ch) if ord(ch) < 256 else 0x1000000 | ord(ch))
            c = 0 if sym in have else self.x.XKeysymToKeycode(self.k, sym)
            return (sym, c, 0) if c and at(c, 0) == sym else (sym, c, 1) if c and at(c, 1) == sym else (sym, 0, 0)
        keys = [find(ch) for ch in text if ch >= " " or ch in "\n\t"]
        was = self._group(0) if real else 0
        try:
            while keys:
                need, n = {}, 0
                while n < len(keys):      # 一次能借几个就先打到哪
                    sym, c, _ = keys[n]
                    if not c and sym not in need:
                        if len(need) >= len(spare):
                            break
                        need[sym] = have.get(sym, 0)
                    n += 1
                if not n:
                    raise BackendUnavailable("键盘上没有空着的键，这些字打不出来")
                free = [c for c in spare if c not in need.values()]
                lend = {free.pop(0): sym for sym, c in need.items() if not c}
                if any(c in self._lent for c in lend):
                    self.heard(win, self.DONE_S)
                need.update((s, c) for c, s in lend.items())
                self._lend(lend, win)
                for c in need.values():      # 用过的挪到最后：下回最后才轮到改它
                    self._lent[c] = self._lent.pop(c)
                    spare.remove(c)
                    spare.append(c)
                have = {s: c for c, s in self._lent.items()}
                for sym, c, up in keys[:n]:
                    self.tap(([shift] if up else []) + [c or need[sym]], to, out)
                    time.sleep(self.PACE)
                keys = keys[n:]
            if not to and not real:
                self.heard(win, 0.15)      # 第二把键盘马上就不跟着它了：先让它收完
        finally:
            if was:
                self._group(was)

    def _lend(self, table: Dict[int, int], win: int = 0) -> None:
        """改键位表：用户那把和自己那把都改，软件两边都可能去看。"""
        self._lent.update(table)
        first = win not in self._learnt
        self._learnt.add(win)
        self._last = win
        mine = {c: s for c, s in self._lent.items() if self._mine.get(c) != s} if self.master > 0 else {}      # 第二把键盘是后来才加的：前面借的它还不知道
        self._mine.update(mine)
        if table or mine:
            self._map(self.k, table)
            self._map(self.d, mine)
            self.heard(win, self.LEARN_S if first else self.LEARN_AGAIN_S)

    def _map(self, d, table: Dict[int, int]) -> None:
        """改几个键，只惊动别人一次。一个一个改，每改一下窗口管理器就把快捷键全部重装一遍，连着打几句它要卡上几十秒（openbox、metacity 都是）。"""
        if not table:
            return
        full = self.x.XkbGetMap(d, 3, 0x100)      # 键的种类、键上的字；用户眼前那把
        if full:
            changes, two = _XkbChanges(changed=2, first=min(table), n=max(table) - min(table) + 1), (_I * 4)(1, 1, 1, 1)      # 2：只改键上的字，这一段里别的键照原样；1：普通的两层键
            for c, sym in table.items():
                if self.x.XkbChangeTypesOfKey(full, c, 1, 1, two, None) == 0:
                    m = ctypes.cast(full, ctypes.POINTER(_XkbDesc)).contents.map.contents      # 换过地方，每次重新找
                    at = m.keys[c].offset
                    m.syms[at] = m.syms[at + 1] = sym
            done = self.x.XkbChangeMap(d, full, ctypes.byref(changes))
            self.x.XkbFreeKeyboard(full, 0, 1)
            self.x.XSync(d, 0)
            if done:
                return
        for c, sym in table.items():
            self.x.XChangeKeyboardMapping(d, c, 2, (_L * 2)(sym, sym), 1)
        self.x.XSync(d, 0)

    def heard(self, win: int, most: float) -> bool:
        """等那个窗口把前面寄给它的都收完：照窗口管理器查它死没死的办法问一声，它是排着队答的。不会答的就等够 most 秒。"""
        ping, wm, end, no = self.atom("_NET_WM_PING"), self.atom("WM_PROTOCOLS"), time.monotonic() + most, int(time.monotonic() * 1000) & 0x7FFFFFFF
        if win and self.k and win not in self._mute and ping in self.prop(win, "WM_PROTOCOLS"):
            self.x.XSelectInput(self.k, self.root, 1 << 19)      # 它把话回到桌面底下
            self.x.XSync(self.k, 1)
            self.x.XSendEvent(self.k, win, 0, 0, ctypes.byref(_XClient(type=33, sent=1, display=self.k, window=win, kind=wm, format=32, data=(ctypes.c_long * 5)(ping, no, win))))
            self.x.XFlush(self.k)
            got, end = _XClient(), time.monotonic() + self.ASK_S
            try:
                while time.monotonic() < end:
                    if self.x.XCheckTypedEvent(self.k, 33, ctypes.byref(got)):
                        if got.data[0] == ping and got.data[1] == no:
                            time.sleep(self.AFTER_S)
                            return True
                        continue
                    time.sleep(0.002)
            finally:
                self.x.XSelectInput(self.k, self.root, 0)
                self.x.XSync(self.k, 1)
            self._mute.add(win)      # 说会答又不答的：下回不等它
            return False
        time.sleep(max(0.0, end - time.monotonic()))
        return False

    def _group(self, to: int) -> int:
        """他开着几种键盘布局、眼下不在第一种上：打字这一会儿换到第一种（键码是照它查的）。返回原来是第几种。"""
        state = (ctypes.c_ubyte * 32)()
        self.x.XkbGetState(self.k, 0x100, state)
        if state[0] != to:
            self.x.XkbLockGroup(self.k, 0x100, to)
            self.x.XSync(self.k, 0)
        return state[0]

    # -- 被盖住的窗口自己的画面
    def apart(self, top: int) -> bool:
        """请服务器给它单独存一份画面。"""
        if self.xc is None or not top:
            return False
        if top not in self._apart:
            self.xc.XCompositeRedirectWindow(self.d, top, 0)
            self.x.XSync(self.d, 0)
            self._apart.add(top)
        return True

    def together(self) -> None:
        for w in self._apart:
            self.xc.XCompositeUnredirectWindow(self.d, w, 0)
        self._apart.clear()
        self.x.XSync(self.d, 0)

    def paste(self, onto: Optional[np.ndarray], top: int, trim=()) -> bool:
        """把它现在的画面贴到整屏图上它该在的地方；onto 是 None 就只看拿不拿得到。trim：四周的影子（左右上下）。"""
        if not self.apart(top):
            return False
        a, pix = self.attrs(top), 0
        if a is None or a.map_state != 2 or not (pix := self.xc.XCompositeNameWindowPixmap(self.d, top)):
            return False
        try:
            root, x, y, w, h, edge, depth = _L(), _I(), _I(), _N(), _N(), _N(), _N()
            if not self.x.XGetGeometry(self.d, pix, root, x, y, w, h, edge, depth):
                return False
            if onto is None:
                return True
            left, right, up, down = (list(trim) + [0] * 4)[:4]
            x0, y0 = max(0, a.x + left), max(0, a.y + up)
            x1, y1 = min(onto.shape[1], a.x + w.value - right), min(onto.shape[0], a.y + h.value - down)
            if x1 <= x0 or y1 <= y0:
                return False
            img = self.x.XGetImage(self.d, pix, x0 - a.x, y0 - a.y, x1 - x0, y1 - y0, 0xFFFFFFFF, ZPIXMAP)
            if not img:
                return False
            try:
                if img.contents.bits_per_pixel != 32:
                    return False
                onto[y0:y1, x0:x1] = _pixels(img.contents)
            finally:
                self.x.XDestroyImage(img)
            return True
        finally:
            self.x.XFreePixmap(self.d, pix)

    def close(self) -> None:
        if not self.d:
            return
        atexit.unregister(self._bye)
        if self._lent and self.k:      # 借的键还回去：等最后打的那几个字认完
            self.heard(self._last, self.DONE_S)
            self._map(self.k, dict.fromkeys(self._lent, 0))
            self._lent = {}
        if self.master > 0:
            self._remove(self.master)
        self.x.XSync(self.d, 0)
        for d in (self.k, self.d):
            if d:
                self.x.XCloseDisplay(d)
        self.d, self.k, self.master = None, None, -1


_KEEP: list = []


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
    _hand: Optional[OwnMouse] = None
    _hand_error = ""
    _held = 0                      # 认准的窗口
    _lit, _lit_at = 0, 0.0         # 给哪个窗口寄过“你有焦点了”
    _spot: Optional[Tuple[int, int, int, int]] = None      # 自己的鼠标上次在哪：窗口、x、y、当时用户在用的窗口
    _line: Optional[tuple] = None      # 上一次寄出去的拖动：窗口、起点、终点、什么时候
    _aim = 0                       # 刚点过的窗口，键盘这一下得改用真的按：先让它到最前面
    _ours: Dict[int, bool] = {}      # 别的最外层窗口：是不是认准的那个弹出来的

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
        return super().glimpse(wide) if xl is None else xl.grab(lambda bgrx: thin(bgrx[..., 1], wide), self._paste if self._held else None)

    def peek(self) -> np.ndarray:
        """盯着看用的：一秒好多张，我们画的光标照样截进去。每张都先让它藏起来，它就一闪一闪的，还每张多等一会儿。"""
        return self.grab(aside=False)

    def grab(self, aside: bool = True) -> np.ndarray:
        if not IS_LINUX:
            raise BackendUnavailable("Linux 后端只能在 Linux 上运行")
        errors = []
        if self.session == "x11":
            xl = self.xlib()
            if aside:
                out_of_shot()
            if xl is not None:
                try:
                    return xl.grab(paste=self._paste) if self._held else xl.grab()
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
        which_one, self._front = [], ("", 0)
        if self._held or self._lit:      # 寄过焦点的窗口也说自己在最前面，得点名
            title, pid = self._title_pid()
            which_one = [str(pid), title]
        elif self.session == "x11":      # Xfce 的窗口管理器自己有个藏在屏幕外的小窗口，一直说自己在最前面，还排头一个：得告诉它最前面的是谁
            title, pid = self._front = self._front_now()
            which_one = [str(pid), title, "front"]
        try:
            r = subprocess.run([py, "-c", ATSPI_SCRIPT, str(ATSPI_MAX_SCAN), *which_one], capture_output=True,
                               timeout=min(self.tool_timeout, 3.0))
            out = r.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired) as e:
            self._atspi_error = f"{type(e).__name__}: {e}"
            return ElementTable()
        if out.startswith("ERR\t"):
            self._atspi_error = "系统 python3 没有 gi.repository.Atspi（" + out[4:].strip() + "）"
            return ElementTable()
        table = ElementTable(parse_atspi_lines(out)[2])
        if any(e.role in labels.FIELDS for e in table):
            with contextlib.suppress(OSError):      # 有框就多半要写、要核对：先把问话的那个开着
                self._reader()
        return table

    _front: Tuple[str, int] = ("", 0)      # 上回看控件时最前面的窗口：核对框里的字还找它

    @staticmethod
    def _front_now() -> Tuple[str, int]:
        """最前面那个窗口的标题、进程号，只起一个 xdotool 问完（每看一眼控件都要问）。"""
        if which("xdotool") is None:
            return "", 0
        try:      # 有的窗口不写进程号，后一问会报错：标题照样能用
            out = subprocess.run(["xdotool", "getactivewindow", "getwindowname", "getwindowpid"], capture_output=True, timeout=1.0).stdout.decode("utf-8", "replace").strip()
        except (OSError, subprocess.TimeoutExpired):
            return "", 0
        title, _, pid = out.rpartition("\n")
        return (title.strip(), int(pid)) if title and pid.isascii() and pid.isdigit() else (out, 0)

    _ask: Optional[subprocess.Popen] = None
    _ask_lock = threading.Lock()

    def _reader(self) -> Optional[subprocess.Popen]:
        if not sys.platform.startswith("linux"):
            return None
        if self._ask is None or self._ask.poll() is not None:
            self._ask = subprocess.Popen([which("python3") or "/usr/bin/python3", "-c", ATSPI_READER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return self._ask

    def box_text(self, el: UIElement) -> Optional[str]:
        if el.sensitive or not self.atspi_enabled():
            return None
        named = bool(self._held or self._lit)
        title, pid = self._title_pid() if named else self._front
        with self._ask_lock:
            try:
                p = self._reader()
                if p is None:
                    return None
                p.stdin.write((json.dumps([pid, title, list(el.bounds), not named]) + "\n").encode())
                p.stdin.flush()
                if select.select([p.stdout], [], [], 1.5)[0]:
                    return json.loads(p.stdout.readline())
            except (OSError, ValueError):
                pass
            self._hush_reader()      # 卡住了、断了：下回换个新的，免得答非所问
        return None

    def _hush_reader(self) -> None:
        p, self._ask = self._ask, None
        if p is not None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                p.kill()
                p.communicate(timeout=1)

    # -- 前台窗口
    @staticmethod
    def _proc_name(pid: int) -> str:
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                return f.read().strip()
        except (OSError, ValueError):
            return ""

    def _title_pid(self) -> Tuple[str, int]:
        """认准的那个窗口（没认准就是最前面的）：标题、进程号。"""
        try:
            wid = str(self._held) if self._held else self._run(["xdotool", "getactivewindow"]).decode().strip()
            title = self._run(["xdotool", "getwindowname", wid]).decode("utf-8", "replace").strip()
        except (OSError, BackendUnavailable, subprocess.TimeoutExpired):
            return "", 0
        try:
            return title, int(self._run(["xdotool", "getwindowpid", wid]).decode().strip())
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return title, 0

    def foreground(self) -> Tuple[str, str]:
        try:
            if self.session == "x11":
                title, pid = self._title_pid()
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
                return int(self._run(["xdotool", "getwindowpid", str(self._held)] if self._held else ["xdotool", "getactivewindow", "getwindowpid"]).decode().strip())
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
        self._hush_reader()
        if self._hand is not None:
            self.hold(0)
            self._dim(self._hand)
            self._hand.close()
            self._hand = None

    # -- 自己的鼠标、认准一个窗口（仅 X11）
    def _own(self) -> Optional[OwnMouse]:
        if self._hand is None and not self._hand_error and self.session == "x11" and IS_LINUX:
            try:
                self._hand = OwnMouse()
            except (OSError, AttributeError, BackendUnavailable) as e:
                self._hand_error = f"{type(e).__name__}: {e}"
        return self._hand

    def hold(self, hwnd: int) -> bool:
        own = self._own() if hwnd else self._hand
        if own is None:
            return False
        if self._held and self._held != hwnd:
            self._held = 0
            self._dim(own)
            own.together()
        if not hwnd or not own.shown(hwnd) or not own.paste(None, own.top(hwnd)):      # 收起来的、在别的桌面上的没有画面
            return False
        self._held, self._ours = hwnd, {}
        return True

    def busy_here(self) -> bool:
        return not self._held or self._hand is None or self._hand.active() == self._held

    def front_box(self) -> Optional[Tuple[int, int, int, int]]:
        return self._hand.box(self._held) if self._held and self._hand is not None else super().front_box()

    def _belongs(self, own: OwnMouse, top: int) -> bool:
        """认准的窗口弹出来的：它的菜单、下拉，和替它开的对话框。"""
        if own.same(top, self._held):
            if own.loose(top):
                return True
        w = own.client(top)
        return bool(w and w != self._held and own.prop(w, "WM_TRANSIENT_FOR")[:1] == [self._held])

    def _paste(self, screen: np.ndarray) -> None:
        """整屏图上贴好认准的窗口自己的画面，再贴上它弹出来的那些。一秒三十来次：窗口是不是它弹的只查一次。"""
        own, held = self._hand, self._held
        if own is None or not held or not own.paste(screen, top := own.top(held), own.prop(held, "_GTK_FRAME_EXTENTS")):
            return
        order = own.tree(own.root)[1]
        for w in order[order.index(top) + 1:] if top in order else ():
            if w not in self._ours:
                if not own.shown(w):
                    continue
                self._ours[w] = self._belongs(own, w)
            if self._ours[w]:
                own.paste(screen, w, own.prop(own.client(w) or w, "_GTK_FRAME_EXTENTS"))

    def _light(self, own: OwnMouse, win: int) -> None:
        """寄“你有焦点了”：它就不会一被点就跳到最前面。真的在用的那个不用寄。"""
        if own.active() == win:
            self._lit = 0 if self._lit == win else self._lit
            return
        if self._lit != win:
            self._dim(own)
        own.focus(win, True)
        now = time.monotonic()
        if self._lit != win or now - self._lit_at > 1.0:      # 隔久了用户可能去过又走了
            time.sleep(0.03)
        self._lit, self._lit_at = win, now

    def _dim(self, own: OwnMouse) -> None:
        if self._lit and own.active() != self._lit:
            own.focus(self._lit, False)
        self._lit = 0

    def _under(self, own: OwnMouse, x: int, y: int) -> Tuple[int, str]:
        """这一点该交给谁、怎么交："web" / "qt" 寄给它；"" 用第二套鼠标；"no" 做不到。"""
        way = own.path(x, y)
        win = next((w for w in way if own.prop(w, "WM_STATE")), 0) or (way[0] if way and own.loose(way[0]) else 0)
        if self._held and win != self._held and not (way and self._belongs(own, way[0])):      # 它在这儿被别的盖住了
            box, kind = own.box(self._held), own.kind(self._held)
            inside = box and own.shown(self._held) and box[0] <= x < box[2] and box[1] <= y < box[3]
            return self._held, kind if inside and kind in ("web", "qt") else "no"
        if not win:      # 标题栏、桌面、窗口管理器自己的菜单
            return 0, "no"
        kind, now = own.kind(win), own.active()
        if kind != "web" and now and now != win and own.same(win, now) and not own.loose(win):      # 用户正用着同一个软件的另一个窗口：它的键盘会跟着跑
            return win, "no"
        return win, kind

    @staticmethod
    def _moves_window(own: OwnMouse, win: int, x: int, y: int) -> bool:
        """自己画标题栏的窗口，从顶上、边上拖起是挪窗口：窗口管理器接手以后认的是用户那个鼠标。"""
        if any(own.prop(win, "_NET_FRAME_EXTENTS")) or not (box := own.box(win)):
            return False
        left, right, up, down = (own.prop(win, "_GTK_FRAME_EXTENTS") + [0] * 4)[:4]
        return y < box[1] + up + CAPTION or y >= box[3] - down - EDGE or x < box[0] + left + EDGE or x >= box[2] - right - EDGE

    def _ghost(self, cmd: ActionCommand) -> Optional[str]:
        own = self._own() if cmd.verb != "open" else None
        got = None
        if own is not None:
            self._ensure_watch()
            got = self._ghost_keys(own, cmd) if cmd.verb == "press" or cmd.verb == "type" and not cmd.has_point else self._ghost_mouse(own, cmd)
        if got is None:
            by_key = cmd.verb == "press" or cmd.verb == "type" and not cmd.has_point
            self._aim = self._spot[0] if own is not None and by_key and self._spot and self._spot[3] == own.active() else 0
            self._spot = None
        return got

    def _ghost_mouse(self, own: OwnMouse, cmd: ActionCommand) -> Optional[str]:
        v = cmd.verb
        if cmd.has_point:
            x, y = int(cmd.x), int(cmd.y)
        elif self._held:      # 没说在哪：自己的鼠标上次在哪就在哪，还没动过就是正中间
            box = own.box(self._held)
            if self._spot and self._spot[0] == self._held:
                x, y = self._spot[1:3]
            elif v == "scroll" and box:
                x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
            else:
                return None
        else:
            at = self.cursor_position()
            if at is None:
                return None
            x, y = at
        win, how = self._under(own, x, y)
        if v == "scroll" and how == "qt":      # Qt 不认寄来的滚轮
            how = "" if win in own.path(x, y) else "no"
        if how == "no" or v == "drag" and not own.loose(win) and self._moves_window(own, win, x, y) or not how and not own.ready():
            return None
        hold = [k for k in cmd.keys if k in MOD_BITS] if v in ("click", "double") else []
        button, times = int(XDO_BUTTON.get(cmd.button, "1")), 2 if v == "double" else 1
        if v == "scroll":
            wheel, times = scroll_plan(cmd.direction, cmd.amount)
            button = int(wheel)
        if v == "drag":
            button, times = 1, 1
        way = [(int(px), int(py)) for px, py in stroke(cmd, 24.0, 120)] if v == "drag" else []
        if how and way:      # 能拖的东西偶尔认不出来，寄了也没拖动：同样的一下又来一遍，就用真鼠标
            line = (win, x, y, *way[-1], time.monotonic())
            was, self._line = self._line, line
            if was and was[0] == win and line[5] - was[5] < 60 and all(abs(a - b) <= 12 for a, b in zip(line[1:5], was[1:5])):
                self._line = None
                return None
        ok = (self._sent if how else self._pushed)(own, win, x, y, v, button, times, hold, way, cmd)
        if not ok:
            return None
        self._spot = (win if not own.loose(win) else self._held or (self._spot or (0,))[0], *((cmd.x2, cmd.y2) if way else (x, y)), own.active())
        name = "寄给窗口" if how else "第二个鼠标"
        if v == "type":
            time.sleep(0.05)
            return self._write(own, win, how, cmd.text or "")
        if v == "drag":
            return f"{name} drag {x},{y} → {cmd.x2},{cmd.y2}"
        return f"{name} {v}" + (f" {cmd.direction} {cmd.amount}" if v == "scroll" else "") + f" @ {x},{y}"

    def _sent(self, own: OwnMouse, win: int, x: int, y: int, v: str, button: int, times: int, hold: List[str], way, cmd=None) -> bool:
        if not own.loose(win):
            self._light(own, win)
        w, state = own.inner(win, x, y), 0
        for k in hold:
            state |= MOD_BITS[k]
        own.send(w, MOVE, x, y, 0, state)
        if v == "move":
            return True
        down = state | (256 << button - 1 if button <= 5 else 0)
        if way:
            before = own.dragging()
            own.send(w, PRESS, x, y, 1, state)
            at = (x, y)
            try:
                for i, at in enumerate(steered(cmd, way) if cmd is not None else way):
                    own.send(w, MOVE, *at, 0, down)
                    time.sleep(0.008)
                    look = 25 if i == min(2, len(way) - 1) else 1      # 网页要过一会儿才说得出这东西能不能拖：头几步走完等它一下，不能没等到就松手
                    if any(own.dragging() not in (0, before) or look > 1 and time.sleep(0.01) for _ in range(look)):      # 拖的是能放到别的窗口去的东西：从这儿起它只认用户那个鼠标，趁还没放下赶紧退掉
                        own.layout()
                        own.tap([own.code("Escape")], win)
                        time.sleep(0.1)
                        own.send(w, RELEASE, x, y, 1, down)
                        time.sleep(0.5)      # 接着用真鼠标拖：挨得太近会算成双击，拖不起来
                        return False
            except BaseException:      # 半路出了什么错都要松手
                own.send(w, RELEASE, *at, 1, down)
                raise
            own.send(w, RELEASE, *at, 1, down)
            return True
        for i in range(times):
            if i and v == "double":
                time.sleep(0.03)
            own.send(w, PRESS, x, y, button, state)
            if v != "scroll":
                time.sleep(0.012)      # 按下、抬起时间一样的，双击认不出来
            own.send(w, RELEASE, x, y, button, down)
        return True

    @staticmethod
    def _pushed(own: OwnMouse, win: int, x: int, y: int, v: str, button: int, times: int, hold: List[str], way, cmd=None) -> bool:
        own.push(x, y)
        if v == "move":
            return True
        if hold:
            own.layout()
        codes = [own.code(XDO_KEYS[k]) for k in hold]
        for c in codes:
            own.key(c, True)
        try:
            for i in range(times):
                if i and v == "double":
                    time.sleep(0.03)
                own.press(x, y, button)
                try:
                    for p in steered(cmd, way) if cmd is not None else way:
                        own.push(*p)
                        time.sleep(0.008)
                finally:
                    own.lift(button)
        finally:
            for c in reversed(codes):
                own.key(c, False)
        return True

    def _ghost_keys(self, own: OwnMouse, cmd: ActionCommand) -> Optional[str]:
        """键盘：认准的窗口；没认准就是自己的鼠标刚点过的那个（用户这中间换了窗口就不算了）。就在用户眼前用着的窗口不用绕，照常按键。"""
        now, spot = own.active(), self._spot
        win = self._held or (spot[0] if spot and spot[3] == now else 0)
        if not win or win == now or cmd.verb == "press" and self._for_system(cmd.keys):
            return None
        how = own.kind(win)
        if how == "no" or not own.shown(win):
            return None
        if not how:      # 第二把键盘的字进它那个鼠标底下的窗口：得先待在里面
            box = own.box(win)
            x, y = spot[1:3] if spot and spot[0] == win else ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
            if win not in own.path(x, y) or not own.ready():
                return None
            own.push(x, y)
        if cmd.verb == "type":
            return self._write(own, win, how, cmd.text or "")
        name = xdo_key(cmd.keys)
        own.layout()
        codes = [own.code(k) for k in name.split("+")]
        if not all(codes):
            return None
        if how:
            self._light(own, win)
        if how:
            own.tap(codes, win)
        else:
            self._listening(own, win, lambda: own.tap(codes))
        return ("寄给窗口" if how else "第二把键盘") + f" key {name}"

    @staticmethod
    def _listening(own: OwnMouse, win: int, act) -> None:
        """用第二把键盘打字这一会儿：让它跟着自己的鼠标，也告诉窗口它有焦点了（Tk 不信就把字扔掉）。"""
        own.focus(win, True)
        own.listen(True)
        time.sleep(0.01)
        try:
            act()
        finally:
            own.listen(False)
            own.focus(win, False)

    @staticmethod
    def _for_system(keys) -> bool:
        """归桌面、窗口管理器管的键：寄给软件没用，得真的按。"""
        ks = {k.lower() for k in keys}
        return bool("win" in ks or "printscreen" in ks or {"ctrl", "alt"} <= ks
                    or "alt" in ks and any(k in ("tab", "esc", "space") or re.match(r"f\d", k) for k in ks))

    def _write(self, own: OwnMouse, win: int, how: str, text: str) -> str:
        text = text.replace("\r\n", "\n")
        if not text:
            return "没有要打的字"
        if own.active() == win:      # 用户眼前这个：真键盘最稳，不动鼠标
            return self._type(text)
        if how and not own.loose(win):
            self._light(own, win)
        if how:
            own.write(text, win)
        else:
            self._listening(own, win, lambda: own.write(text, 0, win))
        return ("寄给窗口" if how else "第二把键盘") + f" type {len(text)} 字"

    def _type(self, text: str) -> str:
        """字打给用户眼前的窗口。xdotool 打汉字是一个键来回改着用，软件慢一步就认错（“小明”成了“小小”）：自己打，它留着垫底。"""
        own = self._own()
        if own is not None and own.xt:
            try:
                own.write(text, 0, own.active(), True)
                return f"XTest type {len(text)} 字"
            except BackendUnavailable:
                pass
        self._run(["xdotool", "type", "--delay", "8", "--", text])
        return f"xdotool type {len(text)} 字"

    def _bring(self, cmd: ActionCommand) -> int:
        """要借用户的鼠标键盘了：认准的、刚点过的窗口得先到最前面，不然点的、打的、关掉的都是他正在用的那个窗口。
        返回做完要还给他的窗口；0 是不用还。"""
        win, self._aim = self._held or self._aim, 0
        ks = {k.lower() for k in cmd.keys} if cmd.verb == "press" else set()
        if not win or self._hand is None or self._hand.active() == win or ks & {"win", "printscreen"} or {"alt", "tab"} <= ks or {"ctrl", "alt"} <= ks:      # 后面这些是按给桌面的，跟哪个窗口在前面不相干
            return 0
        was = self._hand.active() if self._held == win else 0
        if was:
            self.his_hands_off()
        self._dim(self._hand)
        self._run(xdotool_activate_args(str(win)))
        return was

    # -- drive
    def _drive(self, cmd: ActionCommand) -> str:
        if not IS_LINUX:
            raise BackendUnavailable("Linux 后端只能在 Linux 上运行")
        self._ensure_watch()
        if self.session == "wayland":
            return self._drive_ydotool(cmd)
        if self.session == "x11":
            his = self._bring(cmd) if cmd.verb != "open" else 0
            try:
                return self._drive_xdotool(cmd)
            finally:
                if his:
                    self._run(xdotool_activate_args(str(his)))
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
            try:
                for px, py in steered(cmd, stroke(cmd, 24.0, 120) if cmd.path else [(cmd.x + (cmd.x2 - cmd.x) * t, cmd.y + (cmd.y2 - cmd.y) * t) for t in (0.25, 0.5, 0.75, 1.0)]):
                    x("mousemove", int(px), int(py))
                    time.sleep(0.008 if cmd.path else 0.02)
            finally:      # 半路出了什么错都要松手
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
            return self._type(text) if text else "没有要打的字"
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
            try:
                for px, py in steered(cmd, stroke(cmd, 24.0, 120)):
                    y("mousemove", "--absolute", "-x", int(px), "-y", int(py))
            finally:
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
            text, own = (cmd.text or "").replace("\r\n", "\n"), self._own()
            if own is not None:
                own.write(text, int(wid))
                return f"XSendEvent type {len(text)} 字 window={wid}"
            self._run(["xdotool", "type", "--window", wid, "--delay", "8", "--", text])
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
        own = self._own() if self.own_mouse else None
        d["own_mouse"] = ("不支持：Wayland 不让一个软件去点别的软件，用的还是系统那一个鼠标" if self.session == "wayland" else "关着" if not self.own_mouse
                          else "没有：" + (self._hand_error or "没有图形会话") if own is None
                          else "有：浏览器、Electron、Qt 盖住也能点；别的软件看得见才行" + ("" if own.xi and own.xt else "，但缺 libXi / libXtst，点不了")
                          + ("" if own.xc else "；缺 libXcomposite，认不准窗口"))
        d["auto_front"] = self.auto_front
        d["emergency_stop"] = "0.6 秒内双击 Esc" if self.session == "x11" else "Wayland 下不可用"
        if self.atspi_enabled():
            d["elements"] = "AT-SPI（系统 python3 + gi.repository.Atspi）"
        else:
            d["elements"] = "无：" + (self._atspi_error or ("Wayland 下默认不用 AT-SPI 坐标" if self.session == "wayland"
                                                            else "当前会话不可用"))
        return d
