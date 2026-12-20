"""统一协议：平台/模式枚举、屏幕帧、无障碍元素表、动作命令与结果、norm1000 坐标映射、变化门控。

只依赖标准库和 numpy。所有坐标在本模块之外一律是“屏幕物理像素”；
模型侧使用 0–1000 的归一化坐标（norm1000），由 norm1000_to_px / px_to_norm1000 双向转换。
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, Iterator, List, Optional, Sequence, Tuple

import numpy as np

NORM = 1000


class Platform(str, Enum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"

    @classmethod
    def current(cls, sys_platform: Optional[str] = None) -> "Platform":
        p = sys_platform or sys.platform
        if p.startswith("win"):
            return cls.WINDOWS
        if p == "darwin":
            return cls.MACOS
        return cls.LINUX

    @classmethod
    def parse(cls, value) -> "Platform":
        if isinstance(value, Platform):
            return value
        v = str(value or "").strip().lower()
        aliases = {"win": "windows", "win32": "windows", "darwin": "macos", "mac": "macos", "osx": "macos"}
        return cls(aliases.get(v, v))

    @property
    def primary_modifier(self) -> str:
        """复制/粘贴/关闭等快捷键的主修饰键：macOS 是 cmd，其余是 ctrl。"""
        return "cmd" if self is Platform.MACOS else "ctrl"


class ExecutionMode(str, Enum):
    DRY_RUN = "dry-run"      # 只解析、过安全闸门、报告“将会做什么”，不碰鼠标键盘
    BACKGROUND = "background"  # 尽量不抢焦点：向目标窗口投递消息（不支持带修饰键的组合键）
    DRIVE = "drive"          # 真实注入鼠标键盘
    GUIDE = "guide"          # 只指导：拒绝一切写操作，只允许 say / wait / done

    @classmethod
    def parse(cls, value) -> "ExecutionMode":
        if isinstance(value, ExecutionMode):
            return value
        if value is None or str(value).strip() == "":
            return cls.DRY_RUN
        v = str(value).strip().lower().replace("_", "-")
        if v == "dryrun":
            v = "dry-run"
        return cls(v)

    @property
    def executes(self) -> bool:
        return self in (ExecutionMode.BACKGROUND, ExecutionMode.DRIVE)


# ---------------------------------------------------------------- 坐标映射

def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def norm1000_to_px(nx: float, ny: float, width: int, height: int) -> Tuple[int, int]:
    """0–1000 归一化坐标 → 屏幕像素。输入先钳到 [0,1000]，输出严格落在 [0,w-1]×[0,h-1]。"""
    if width <= 0 or height <= 0:
        raise ValueError("屏幕尺寸必须为正")
    nx = _clamp(float(nx), 0.0, NORM)
    ny = _clamp(float(ny), 0.0, NORM)
    x = int(round(nx * (width - 1) / NORM))
    y = int(round(ny * (height - 1) / NORM))
    return int(_clamp(x, 0, width - 1)), int(_clamp(y, 0, height - 1))


def px_to_norm1000(x: float, y: float, width: int, height: int) -> Tuple[int, int]:
    """屏幕像素 → 0–1000 归一化坐标（越界先钳到屏幕内）。"""
    if width <= 0 or height <= 0:
        raise ValueError("屏幕尺寸必须为正")
    x = _clamp(float(x), 0.0, width - 1)
    y = _clamp(float(y), 0.0, height - 1)
    nx = 0 if width == 1 else int(round(x * NORM / (width - 1)))
    ny = 0 if height == 1 else int(round(y * NORM / (height - 1)))
    return int(_clamp(nx, 0, NORM)), int(_clamp(ny, 0, NORM))


# ---------------------------------------------------------------- 按键

MODIFIERS = ("ctrl", "shift", "alt", "cmd", "win")
_KEY_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "command": "cmd", "⌘": "cmd", "meta": "cmd",
    "option": "alt", "opt": "alt", "⌥": "alt", "super": "win", "windows": "win",
    "return": "enter", "回车": "enter", "换行": "enter", "escape": "esc", "退出键": "esc",
    "del": "delete", "删除键": "delete", "bksp": "backspace", "退格": "backspace",
    "pgdn": "pagedown", "pgdown": "pagedown", "page_down": "pagedown", "pgup": "pageup", "page_up": "pageup",
    "空格": "space", "spacebar": "space", "制表": "tab", "plus": "=", "equal": "=", "minus": "-",
    "上": "up", "下": "down", "左": "left", "右": "right", "arrowup": "up", "arrowdown": "down",
    "arrowleft": "left", "arrowright": "right",
}


def normalize_keys(spec: str) -> Tuple[str, ...]:
    """'Ctrl+Shift+T' → ('ctrl','shift','t')；'cmd++' → ('cmd','+')；修饰键排在前面且去重。"""
    s = str(spec).strip().lower().replace(" ", "")
    if not s:
        raise ValueError("空按键")
    tail = None
    if s.endswith("++"):
        s, tail = s[:-2], "+"
    elif s == "+":
        return ("+",)
    parts = [p for p in s.split("+") if p]
    if tail:
        parts.append(tail)
    keys = [_KEY_ALIASES.get(p, p) for p in parts]
    mods = [k for k in MODIFIERS if k in keys]
    rest = [k for k in keys if k not in MODIFIERS]
    if len(rest) > 1:
        raise ValueError(f"一次只能按一个非修饰键：{spec}")
    return tuple(mods + rest)


# ---------------------------------------------------------------- 帧与元素

@dataclass
class ScreenFrame:
    width: int
    height: int
    pixels: Optional[np.ndarray] = None  # H×W×3 uint8 RGB
    png: Optional[bytes] = None
    platform: Platform = field(default_factory=Platform.current)
    window_title: str = ""
    process_name: str = ""
    timestamp: float = field(default_factory=time.time)

    def ensure_png(self, level: int = 1) -> Optional[bytes]:
        """延迟编码：后端截屏时不再预先编 PNG（全分辨率编码要上百毫秒），真正需要时才编并缓存。"""
        if self.png or self.pixels is None:
            return self.png
        from .backends.base import encode_png_rgb
        self.png = encode_png_rgb(self.pixels, level=level)
        return self.png

    def to_norm(self, x: float, y: float) -> Tuple[int, int]:
        return px_to_norm1000(x, y, self.width, self.height)

    def to_px(self, nx: float, ny: float) -> Tuple[int, int]:
        return norm1000_to_px(nx, ny, self.width, self.height)


INPUT_ROLES = frozenset({"edit", "textbox", "text", "searchbox", "search", "combobox", "textfield", "input"})


@dataclass
class UIElement:
    id: int
    role: str
    name: str
    bounds: Tuple[int, int, int, int]  # x, y, w, h（像素）
    sensitive: bool = False   # 密码框等：不进元素表、不交给模型
    popup: bool = False       # 位于弹窗/对话框内
    enabled: bool = True
    multiline: bool = False
    value: str = ""

    @property
    def center(self) -> Tuple[int, int]:
        x, y, w, h = self.bounds
        return x + w // 2, y + h // 2

    def contains(self, x: float, y: float) -> bool:
        bx, by, bw, bh = self.bounds
        return bx <= x < bx + bw and by <= y < by + bh

    @property
    def is_input(self) -> bool:
        return self.role.lower() in INPUT_ROLES


class ElementTable:
    """模型可见的元素表。sensitive=True 的元素（密码框）被过滤掉，只保留其区域用于安全判定。"""

    def __init__(self, elements: Iterable[UIElement] = ()):
        self._items: List[UIElement] = []
        self.masked: List[UIElement] = []
        for e in elements:
            (self.masked if e.sensitive else self._items).append(e)

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[UIElement]:
        return iter(self._items)

    def get(self, element_id: int) -> Optional[UIElement]:
        for e in self._items:
            if e.id == element_id:
                return e
        return None

    def hit(self, x: float, y: float) -> Optional[UIElement]:
        """命中检测：返回包含该点的面积最小的可见元素。"""
        best = None
        for e in self._items:
            if e.contains(x, y) and (best is None or e.bounds[2] * e.bounds[3] < best.bounds[2] * best.bounds[3]):
                best = e
        return best

    def hit_sensitive(self, x: float, y: float) -> bool:
        return any(e.contains(x, y) for e in self.masked)

    def to_prompt(self, width: int, height: int) -> str:
        """给模型看的元素表：#id 角色 "名称" @ norm1000 中心点（及弹窗/多行标记）。"""
        lines = []
        for e in self._items:
            cx, cy = e.center
            nx, ny = px_to_norm1000(cx, cy, width, height)
            flags = [f for f, on in (("popup", e.popup), ("multiline", e.multiline), ("disabled", not e.enabled)) if on]
            name = e.name.replace("\n", " ").replace('"', "'")[:60]
            lines.append(f'#{e.id} {e.role} "{name}" @ {nx},{ny}' + (f" [{','.join(flags)}]" if flags else ""))
        return "\n".join(lines)


# ---------------------------------------------------------------- 动作

WRITE_VERBS = frozenset({"click", "double", "move", "drag", "scroll", "type", "press", "open", "focus"})
ALL_VERBS = WRITE_VERBS | {"wait", "say", "done"}


@dataclass
class ActionCommand:
    verb: str
    x: Optional[int] = None
    y: Optional[int] = None
    x2: Optional[int] = None
    y2: Optional[int] = None
    text: Optional[str] = None
    keys: Tuple[str, ...] = ()
    direction: Optional[str] = None  # scroll: up/down/left/right
    amount: int = 0                   # scroll 格数
    button: str = "left"
    element_id: Optional[int] = None
    seconds: float = 0.0
    raw: str = ""
    source: str = "model"             # model / instant / mcp

    @property
    def is_write(self) -> bool:
        return self.verb in WRITE_VERBS

    @property
    def has_point(self) -> bool:
        return self.x is not None and self.y is not None

    def to_dsl(self) -> str:
        def q(s):
            import json
            return json.dumps(s or "", ensure_ascii=False)
        v = self.verb
        if v in ("click", "double", "move", "focus"):
            if v == "focus" or (self.element_id is not None and not self.has_point):
                return f"{v} #{self.element_id}"
            if not self.has_point:
                return v
            suffix = f" {self.button}" if v == "click" and self.button != "left" else ""
            return f"{v} {self.x} {self.y}{suffix}"
        if v == "drag":
            return f"drag {self.x} {self.y} {self.x2} {self.y2}"
        if v == "scroll":
            at = f"{self.x} {self.y} " if self.has_point else ""
            return f"scroll {at}{self.direction} {self.amount}"
        if v == "type":
            target = f"#{self.element_id} " if self.element_id is not None else ""
            return f"type {target}{q(self.text)}"
        if v == "press":
            return "press " + "+".join(self.keys)
        if v == "wait":
            return f"wait {self.seconds:g}"
        if v == "open":
            return f"open {q(self.text)}"
        if v == "say":
            return f"say {q(self.text)}"
        if v == "done":
            return f"done {q(self.text)}" if self.text else "done"
        return self.raw or v


@dataclass
class ActionResult:
    command: ActionCommand
    status: str           # executed / dry-run / blocked / denied / error / skipped / spoken / done
    detail: str = ""
    level: str = ""       # 安全层级 L0–L4
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status in ("executed", "dry-run", "spoken", "done", "skipped")

    def to_dict(self) -> dict:
        return {"dsl": self.command.to_dsl(), "status": self.status, "detail": self.detail,
                "level": self.level, "source": self.command.source, "elapsed_ms": round(self.elapsed_ms, 3)}


# ---------------------------------------------------------------- 变化门控

THUMB_W, THUMB_H = 96, 60


def thumbnail_gray(pixels: np.ndarray, w: int = THUMB_W, h: int = THUMB_H) -> np.ndarray:
    """纯 numpy：RGB/灰度图 → w×h 灰度缩略图（float32，0–255）。大图用块均值，小图用最近邻。"""
    a = np.asarray(pixels)
    if a.ndim == 3:
        a = a[..., :3].astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    else:
        a = a.astype(np.float32)
    H, W = a.shape
    if H >= h and W >= w:
        rows = np.linspace(0, H, h + 1).astype(int)
        cols = np.linspace(0, W, w + 1).astype(int)
        sums = np.add.reduceat(np.add.reduceat(a, rows[:-1], axis=0), cols[:-1], axis=1)
        counts = np.outer(np.diff(rows), np.diff(cols)).astype(np.float32)
        return sums / counts
    ri = np.minimum((np.arange(h) * H / h).astype(int), H - 1)
    ci = np.minimum((np.arange(w) * W / w).astype(int), W - 1)
    return a[np.ix_(ri, ci)]


@dataclass
class GateDecision:
    changed: bool
    reason: str   # first / changed / heartbeat / static
    mad: float


class ChangeGate:
    """屏幕变化门控：96×60 灰度缩略图的平均绝对差（MAD）超过阈值才算变化；
    长时间无变化时每 heartbeat_s 秒放行一次心跳，避免永久卡住。"""

    def __init__(self, threshold: float = 2.0, heartbeat_s: float = 5.0,
                 clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.clock = clock
        self._base: Optional[np.ndarray] = None
        self._last_pass = 0.0

    def reset(self) -> None:
        self._base = None

    def check(self, pixels, now: Optional[float] = None) -> GateDecision:
        if isinstance(pixels, ScreenFrame):
            pixels = pixels.pixels
        now = self.clock() if now is None else now
        thumb = thumbnail_gray(pixels)
        if self._base is None:
            self._base, self._last_pass = thumb, now
            return GateDecision(True, "first", 0.0)
        mad = float(np.mean(np.abs(thumb - self._base)))
        if mad >= self.threshold:
            self._base, self._last_pass = thumb, now
            return GateDecision(True, "changed", mad)
        if now - self._last_pass >= self.heartbeat_s:
            self._last_pass = now
            return GateDecision(True, "heartbeat", mad)
        return GateDecision(False, "static", mad)


def frame_from_sequence(values: Sequence[Sequence[int]]) -> np.ndarray:
    """测试/假后端辅助：把二维灰度列表转成 RGB 数组。"""
    g = np.asarray(values, dtype=np.uint8)
    return np.repeat(g[..., None], 3, axis=2)
