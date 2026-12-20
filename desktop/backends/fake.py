"""跨平台离线 FakeBackend：一张合成“窗口”截图 + 固定元素表，执行时只记录动作、改动像素。

元素：#1 搜索框（普通输入框）、#2 “确定”按钮、#3 弹窗里的“删除”按钮、#4 密码框（sensitive，会被元素表过滤）。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from ..protocol import ActionCommand, ElementTable, Platform, ScreenFrame, UIElement
from .base import BackendUnavailable, DesktopBackend, encode_png_rgb, has_modifier


def default_elements() -> List[UIElement]:
    return [
        UIElement(1, "edit", "搜索", (100, 80, 600, 40)),
        UIElement(2, "button", "确定", (720, 80, 120, 40)),
        UIElement(3, "button", "删除", (560, 420, 160, 48), popup=True),
        UIElement(4, "edit", "密码", (100, 200, 400, 40), sensitive=True),
    ]


class FakeBackend(DesktopBackend):
    name = "fake"
    accessibility = "fake"

    def __init__(self, width: int = 1280, height: int = 800, platform=None,
                 process_name: str = "chrome.exe", window_title: str = "示例页面 - Google Chrome",
                 elements: Optional[List[UIElement]] = None):
        self.width, self.height = width, height
        self.platform = Platform.parse(platform) if platform else Platform.current()
        self.process_name, self.window_title = process_name, window_title
        self._elements = list(default_elements() if elements is None else elements)
        self.log: List[str] = []
        self.typed: List[str] = []
        self.cursor: Tuple[int, int] = (width // 2, height // 2)
        self.stop_requested = False
        self.captures = 0
        self._pixels = self._render()

    def _render(self) -> np.ndarray:
        img = np.full((self.height, self.width, 3), 240, dtype=np.uint8)
        for e in self._elements:
            x, y, w, h = e.bounds
            color = (200, 60, 60) if e.popup else (255, 255, 255) if e.role == "edit" else (60, 120, 220)
            img[y:y + h, x:x + w] = color
        return img

    def capture(self) -> ScreenFrame:
        self.captures += 1
        return ScreenFrame(self.width, self.height, pixels=self._pixels.copy(), png=encode_png_rgb(self._pixels, level=1),
                           platform=self.platform, window_title=self.window_title, process_name=self.process_name)

    def elements(self, frame=None) -> ElementTable:
        return ElementTable(self._elements)

    def foreground(self):
        return self.window_title, self.process_name

    def screen_size(self):
        return self.width, self.height

    def cursor_position(self):
        return self.cursor

    def emergency_stop(self) -> bool:
        return self.stop_requested

    def _apply(self, cmd: ActionCommand, mode: str) -> str:
        if cmd.has_point:
            self.cursor = (cmd.x, cmd.y)
        if cmd.verb == "type":
            self.typed.append(cmd.text or "")
        if cmd.verb == "scroll":  # 让变化门控能看到画面变化
            shift = 40 if cmd.direction in ("down", "right") else -40
            self._pixels = np.roll(self._pixels, shift, axis=0 if cmd.direction in ("up", "down") else 1)
        entry = f"{mode}:{cmd.to_dsl()}"
        self.log.append(entry)
        return "fake " + entry

    def _drive(self, cmd: ActionCommand) -> str:
        return self._apply(cmd, "drive")

    def _background(self, cmd: ActionCommand) -> str:
        if cmd.verb == "press" and has_modifier(cmd):
            raise BackendUnavailable("background 模式不支持带修饰键的组合键（" + "+".join(cmd.keys) + "）")
        if cmd.verb in ("drag", "move"):
            raise BackendUnavailable(f"background 模式不支持 {cmd.verb}")
        return self._apply(cmd, "background")

    def doctor(self):
        d = super().doctor()
        d.update({"size": f"{self.width}x{self.height}", "note": "离线假后端，不碰真实鼠标键盘"})
        return d
