"""Linux 后端：X11 / Wayland 自动检测，外部命令封装 + libX11（ctypes）。

会话类型：XDG_SESSION_TYPE → WAYLAND_DISPLAY → DISPLAY 依次判断。
- X11：截屏优先 libX11 XGetImage（ctypes，免外部工具），退回 `import -window root ppm:-`（ImageMagick）、`scrot`；
       输入用 xdotool（mousemove / click / key / type）；前台窗口 `xdotool getactivewindow`；
       急停用 XQueryKeymap 轮询 Esc（0.6 秒内连按两次）。
       background 模式：xdotool `--window` 经 XSendEvent 投递 type / 无修饰键的 press（部分应用会忽略合成事件）。
- Wayland：截屏 `grim -t ppm -`，退回 `gnome-screenshot -f`；输入用 ydotool（需要 ydotoold 守护进程与 uinput 权限）；
           前台窗口尝试 `hyprctl activewindow -j` / `swaymsg -t get_tree`；没有通用急停与后台投递接口。
- 元素表：AT-SPI 需要 pyatspi（非标准库），这里返回空表，由视觉模型按坐标操作。

模块在任何系统上都能安全导入：libX11 只在首次使用时加载。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Dict, List, Mapping, Optional, Tuple

import numpy as np

from ..protocol import ActionCommand, Platform, ScreenFrame
from .base import BackendUnavailable, DesktopBackend, DoubleTapDetector, decode_image, encode_png_rgb, has_modifier, which  # noqa: F401  PNG 改为按需编码（ScreenFrame.ensure_png）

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

    def grab(self) -> np.ndarray:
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
            return np.ascontiguousarray(bgrx[..., 2::-1])
        finally:
            self.x.XDestroyImage(img)

    def key_down(self, keysym: int) -> bool:
        code = self.x.XKeysymToKeycode(self.display, keysym)
        keys = (ctypes.c_char * 32)()
        self.x.XQueryKeymap(self.display, keys)
        return bool(keys.raw[code // 8] >> (code % 8) & 1) if code else False


# ---------------------------------------------------------------- 后端
class LinuxBackend(DesktopBackend):
    name = "linux"
    platform = Platform.LINUX

    def __init__(self, session: Optional[str] = None, esc_window: float = 0.6, tool_timeout: float = 10.0):
        self.session = session or detect_session()
        self.tool_timeout = tool_timeout
        self._esc = DoubleTapDetector(esc_window)
        self._watch: Optional[threading.Thread] = None
        self._watch_stop = threading.Event()
        self._xlib: Optional[_Xlib] = None
        self._xlib_error: Optional[str] = None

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
        return ScreenFrame(w, h, pixels=px, png=None, platform=Platform.LINUX,
                           window_title=title, process_name=proc)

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

    def cursor_position(self) -> Optional[Tuple[int, int]]:
        if self.session != "x11":
            return None
        try:
            return parse_mouse_shell(self._run(["xdotool", "getmouselocation", "--shell"]).decode())
        except (OSError, BackendUnavailable, subprocess.TimeoutExpired):
            return None

    # -- 急停（仅 X11）
    def _ensure_watch(self):
        xl = self.xlib()
        if xl is None or (self._watch is not None and self._watch.is_alive()):
            return
        self._watch_stop.clear()

        def loop():
            while not self._watch_stop.is_set():
                try:
                    self._esc.feed(xl.key_down(XK_ESCAPE), time.monotonic())
                except OSError:
                    return
                time.sleep(0.015)

        self._watch = threading.Thread(target=loop, name="desktop-esc-watch", daemon=True)
        self._watch.start()

    def emergency_stop(self) -> bool:
        return self._esc.triggered

    def close(self):
        self._watch_stop.set()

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

    def _drive_xdotool(self, cmd: ActionCommand) -> str:
        v = cmd.verb
        x = lambda *a: self._run(["xdotool", *[str(s) for s in a]])  # noqa: E731
        if v in ("click", "double", "focus"):
            args = ["mousemove", cmd.x, cmd.y] if cmd.has_point else []
            args += ["click", "--repeat", 2 if v == "double" else 1, XDO_BUTTON[cmd.button]]
            x(*args)
            return f"xdotool {v}" + (f" @ {cmd.x},{cmd.y}" if cmd.has_point else "（原地）")
        if v == "move":
            x("mousemove", cmd.x, cmd.y)
            return f"xdotool move {cmd.x},{cmd.y}"
        if v == "drag":
            x("mousemove", cmd.x, cmd.y, "mousedown", "1")
            for t in (0.25, 0.5, 0.75, 1.0):
                x("mousemove", int(cmd.x + (cmd.x2 - cmd.x) * t), int(cmd.y + (cmd.y2 - cmd.y) * t))
                time.sleep(0.02)
            x("mouseup", "1")
            return f"xdotool drag {cmd.x},{cmd.y} → {cmd.x2},{cmd.y2}"
        if v == "scroll":
            button, n = scroll_plan(cmd.direction, cmd.amount)
            args = ["mousemove", cmd.x, cmd.y] if cmd.has_point else []
            x(*args, "click", "--repeat", n, button)
            return f"xdotool scroll {cmd.direction} {cmd.amount}"
        if v == "type":
            if cmd.has_point:
                x("mousemove", cmd.x, cmd.y, "click", "1")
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
            y("mousemove", "--absolute", "-x", cmd.x2, "-y", cmd.y2)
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

    def _open(self, target: str) -> str:
        t = target.strip()
        opener = "xdg-open" if which("xdg-open") else "gio" if which("gio") else None
        if opener is None:
            raise BackendUnavailable("找不到 xdg-open / gio")
        args = [opener, t] if opener == "xdg-open" else ["gio", "open", t]
        if not (":" in t or t.startswith(("/", "~", "."))) and which(t):
            args = [t]  # 应用名：直接启动可执行文件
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
        d["emergency_stop"] = "0.6 秒内双击 Esc" if self.session == "x11" else "Wayland 下不可用"
        d["elements"] = "无（AT-SPI 需要 pyatspi，未内置）"
        return d
