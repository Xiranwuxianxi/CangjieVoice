"""一台模拟电脑：画面真的画出来（中文、按钮、弹窗、提示），点了真的有反应，会加载、会弹东西、提示会一闪而过。

给架构对比用：真模型、真的文字识别，不碰这台电脑的鼠标键盘，每次条件都一样，做没做成由程序判断。只能在 macOS 上跑（借系统画字、认字）。"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import CoreText  # noqa: E402
import Quartz  # noqa: E402

from desktop.backends.base import DesktopBackend  # noqa: E402
from desktop.protocol import ElementTable, Platform, ScreenFrame, UIElement  # noqa: E402

W, H, K = 1440, 900, 2          # 逻辑尺寸；真正的画面是两倍，跟视网膜屏一样
GRAB_S, AX_S = 0.08, 0.15       # 这台 Mac 上实测：截屏、读控件各要多久
FONT = "PingFang SC"


class Item:
    """画面上的一样东西。role 非空 = 系统的控件接口读得到。"""

    def __init__(self, x, y, w, h, text="", act: Optional[Callable] = None, fill=(255, 255, 255), ink=(30, 30, 34), size=16, role="", line=False, icon="", left=False, popup=False):
        self.box, self.text, self.act, self.fill, self.ink, self.size = (x, y, w, h), text, act, fill, ink, size
        self.role, self.line, self.icon, self.left, self.popup = role, line, icon, left, popup

    def key(self):
        return self.box, self.text, self.fill, self.ink, self.size, self.line, self.icon, self.left


def draw(items: List[Item]) -> np.ndarray:
    w, h = W * K, H * K
    buf = bytearray(w * h * 4)
    c = Quartz.CGBitmapContextCreate(buf, w, h, 8, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(), Quartz.kCGImageAlphaNoneSkipLast)
    Quartz.CGContextScaleCTM(c, K, K)
    for it in items:
        x, y, bw, bh = it.box
        r = Quartz.CGRectMake(x, H - y - bh, bw, bh)
        if it.fill is not None:
            Quartz.CGContextSetRGBFillColor(c, *(v / 255 for v in it.fill), 1)
            Quartz.CGContextAddPath(c, Quartz.CGPathCreateWithRoundedRect(r, min(6, bw / 2), min(6, bh / 2), None))
            Quartz.CGContextFillPath(c)
        if it.line:
            Quartz.CGContextSetRGBStrokeColor(c, .7, .7, .74, 1)
            Quartz.CGContextStrokeRect(c, r)
        ink = Quartz.CGColorCreateGenericRGB(*(v / 255 for v in it.ink), 1)
        if it.icon == "gear":
            Quartz.CGContextSetStrokeColorWithColor(c, ink)
            Quartz.CGContextSetLineWidth(c, 2.4)
            cx, cy = x + bw / 2, H - y - bh / 2
            Quartz.CGContextStrokeEllipseInRect(c, Quartz.CGRectMake(cx - 6, cy - 6, 12, 12))
            for k in range(8):
                a = k * np.pi / 4
                Quartz.CGContextMoveToPoint(c, cx + 8 * np.cos(a), cy + 8 * np.sin(a))
                Quartz.CGContextAddLineToPoint(c, cx + 12 * np.cos(a), cy + 12 * np.sin(a))
            Quartz.CGContextStrokePath(c)
        elif it.icon == "bell":
            Quartz.CGContextSetFillColorWithColor(c, ink)
            Quartz.CGContextFillEllipseInRect(c, Quartz.CGRectMake(x + bw / 2 - 8, H - y - bh / 2 - 5, 16, 16))
            Quartz.CGContextFillRect(c, Quartz.CGRectMake(x + bw / 2 - 11, H - y - bh / 2 - 7, 22, 4))
        elif it.icon == "user":
            Quartz.CGContextSetFillColorWithColor(c, ink)
            Quartz.CGContextFillEllipseInRect(c, Quartz.CGRectMake(x + bw / 2 - 5, H - y - bh / 2, 10, 10))
            Quartz.CGContextFillEllipseInRect(c, Quartz.CGRectMake(x + bw / 2 - 10, H - y - bh / 2 - 12, 20, 11))
        if it.text:
            f = CoreText.CTFontCreateWithName(FONT, it.size, None)
            s = Quartz.CFAttributedStringCreate(None, it.text, {CoreText.kCTFontAttributeName: f, CoreText.kCTForegroundColorAttributeName: ink}) if hasattr(Quartz, "CFAttributedStringCreate") else _styled(it.text, f, ink)
            ln = CoreText.CTLineCreateWithAttributedString(s)
            tw = CoreText.CTLineGetTypographicBounds(ln, None, None, None)
            tw = tw[0] if isinstance(tw, tuple) else tw
            Quartz.CGContextSetTextPosition(c, x + (10 if it.left else max(4, (bw - tw) / 2)), H - y - bh / 2 - it.size * 0.36)
            CoreText.CTLineDraw(ln, c)
    a = np.frombuffer(buf, np.uint8).reshape(h, w, 4)
    return a[..., :3].copy()


def _styled(text, font, ink):
    from Foundation import NSAttributedString
    return NSAttributedString.alloc().initWithString_attributes_(text, {CoreText.kCTFontAttributeName: font, CoreText.kCTForegroundColorAttributeName: ink})


class App:
    """一个小软件 / 网页。子类给出 view()；bad 不为空表示闯祸了。"""
    title, process = "示例", "Google Chrome"

    def __init__(self):
        self.t0, self.bad, self.writes = time.monotonic(), "", 0
        self.focus = ""
        self.toast: Tuple[str, float] = ("", 0.0)

    def now(self) -> float:
        return time.monotonic() - self.t0

    def flash(self, text: str, seconds: float) -> None:
        self.toast = (text, time.monotonic() + seconds)

    def view(self) -> List[Item]:
        raise NotImplementedError

    def ok(self) -> bool:
        raise NotImplementedError

    def text(self, s: str) -> None: ...

    def key(self, keys: Tuple[str, ...]) -> None: ...

    def scroll(self, down: bool, n: int) -> None: ...

    def items(self) -> List[Item]:
        out = [Item(0, 0, W, H, fill=(246, 247, 250)), Item(0, 0, W, 44, self.title, fill=(228, 230, 236), size=14)] + self.view()
        if self.toast[0] and time.monotonic() < self.toast[1]:
            out.append(Item(W / 2 - 190, 120, 380, 48, self.toast[0], fill=(40, 42, 50), ink=(255, 255, 255), size=17))
        return out


class SimBackend(DesktopBackend):
    """parallel：截屏和读控件同时做（新做法）还是一个接一个（老做法）。"""
    name, platform, accessibility = "sim", Platform.MACOS, "ax"
    restore_cursor = False

    def __init__(self, app: App, parallel: bool = True):
        self.app, self.parallel = app, parallel
        self._kept: Tuple[object, Optional[np.ndarray]] = (None, None)
        self._lock = threading.Lock()
        self._at = (W * K // 2, H * K // 2)
        self.grabs = 0

    def _pixels(self) -> np.ndarray:
        with self._lock:
            items = self.app.items()
            key = tuple(i.key() for i in items)
            if key != self._kept[0]:
                self._kept = (key, draw(items))
            return self._kept[1]

    def grab(self) -> np.ndarray:
        self.grabs += 1
        px = self._pixels()          # 截的是开始那一刻的样子，拿到手要再过一会儿
        time.sleep(GRAB_S)
        return px

    def capture(self) -> ScreenFrame:
        px = self.grab()
        if self.parallel:
            time.sleep(max(0.0, AX_S - GRAB_S))
        return ScreenFrame(W * K, H * K, pixels=px, png=None, platform=self.platform, window_title=self.app.title, process_name=self.app.process)

    def elements(self, frame=None) -> ElementTable:
        if not self.parallel:
            time.sleep(AX_S)
        found = [i for i in self.app.items() if i.role]
        return ElementTable([UIElement(n + 1, i.role, i.text, tuple(int(v * K) for v in i.box), popup=i.popup) for n, i in enumerate(found)])

    def foreground(self):
        return self.app.title, self.app.process

    def screen_size(self):
        return W * K, H * K

    def cursor_position(self):
        return self._at

    def user_idle_ms(self):
        return 60_000

    def front_box(self):
        return 0, 0, W * K, H * K

    def _drive(self, cmd) -> str:
        a = self.app
        a.writes += 1
        if cmd.has_point:
            self._at = (int(cmd.x), int(cmd.y))
        if cmd.verb in ("click", "double", "focus") or cmd.verb == "type" and cmd.has_point:
            x, y = self._at[0] / K, self._at[1] / K
            hit = next((i for i in reversed(a.items()) if i.box[0] <= x < i.box[0] + i.box[2] and i.box[1] <= y < i.box[1] + i.box[3] and (i.act or i.popup)), None)
            if hit is not None and hit.act:
                hit.act()
        if cmd.verb == "type":
            a.text(cmd.text or "")
        elif cmd.verb == "press":
            a.key(tuple(cmd.keys))
        elif cmd.verb == "scroll":
            a.scroll(cmd.direction != "up", max(1, int(cmd.amount or 3)))
        elif cmd.verb == "drag" and hasattr(a, "drag"):
            a.drag(cmd.x / K, cmd.y / K, cmd.x2 / K, cmd.y2 / K)
        elif cmd.verb not in ("click", "double", "focus", "move"):
            raise OSError(f"这里用不了 {cmd.verb}")
        return "ok"
