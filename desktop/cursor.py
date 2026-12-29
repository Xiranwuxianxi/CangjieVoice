"""独立虚拟鼠标光标与点击视觉反馈引擎（100% 原创纯标准库 + NumPy，跨平台安全导入）。

设计目标：
1. 像真实独立虚拟指针一样平滑滑行到目标（二次贝塞尔轻弧 + cubic ease-out，默认 ~110ms，0ms 即瞬移）；
2. 点击 / 双击 / 右键 / 拖拽时绘制柔和涟漪光环（异步动画，绝不阻塞点击执行）；
3. Windows 下通过纯 ctypes 分层透明穿透窗口（WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST |
   WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE + UpdateLayeredWindow）渲染：
   - 永不抢焦点、100% 鼠标穿透、不进任务栏和 Alt+Tab；
   - 开启 WDA_EXCLUDEFROMCAPTURE（0x11），用户肉眼清晰可见，但截屏（BitBlt）给视觉大模型时完全隐身，绝不污染画面；
   - 空闲自动淡出隐藏（默认 2.5s）。
4. macOS 下通过独立子进程主线程运行纯 ctypes AppKit/CoreGraphics 透明穿透 NSWindow（setIgnoresMouseEvents:YES +
   NSWindowSharingNone 截屏隐身）；Linux X11 下通过纯 ctypes libX11 + libXext XShape 实现 32-bit ARGB 鼠标穿透浮层；
   Wayland 及无图形会话自动优雅降级为无头记录器。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

THEMES: Dict[str, Tuple[Tuple[int, int, int], Tuple[int, int, int]]] = {
    # 名称 -> (主填充 RGB, 外光环 RGB)
    "cyan": ((56, 189, 248), (14, 165, 233)),
    "emerald": ((52, 211, 153), (16, 185, 129)),
    "amber": ((251, 191, 36), (245, 158, 11)),
    "violet": ((167, 139, 250), (139, 92, 246)),
}
BUTTON_RING_RGB: Dict[str, Tuple[int, int, int]] = {
    "left": (56, 189, 248),
    "right": (251, 191, 36),
    "middle": (167, 139, 250),
    "double": (52, 211, 153),
}

CANVAS_W = 120
CANVAS_H = 120
HOTSPOT_X = 48
HOTSPOT_Y = 48


def _env_bool(name: str, default: bool) -> bool:
    v = (os.environ.get(name) or "").strip().lower()
    if not v:
        return default
    return v not in ("0", "false", "no", "off")


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        x = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return min(hi, max(lo, x))


@dataclass
class CursorConfig:
    enabled: bool = True
    theme: str = "cyan"
    motion_ms: float = 90.0       # 基准滑行时长（毫秒）；0=瞬移
    adaptive_speed: bool = True    # 费茨定律距离自适应：近距离轻快、跨屏从容，如真人自然移动
    ripple_ms: float = 260.0       # 点击涟漪时长（毫秒，异步播放不阻塞点击）
    idle_hide_s: float = 2.8       # 静止多久自动淡出隐藏
    fps: int = 60
    preview_dry_run: bool = False  # dry-run 预览模式下是否也展示虚拟光标
    preset: str = ""               # 配置后台节奏预设 natural / gentle / fast / off（空 = 未设置，用默认 220ms）

    @classmethod
    def from_env(cls, _store=None, **overrides) -> "CursorConfig":
        """环境变量 > 配置后台（settings_store 软导入，见 desktop.prefs）> 内置默认；overrides 最后覆盖。"""
        theme = (os.environ.get("AV_VIRTUAL_CURSOR_THEME") or "cyan").strip().lower()
        if theme not in THEMES:
            theme = "cyan"
        cfg = cls(
            enabled=_env_bool("AV_VIRTUAL_CURSOR", True),
            theme=theme,
            motion_ms=_env_float("AV_VIRTUAL_CURSOR_MS", 90.0, 0.0, 1200.0),
            adaptive_speed=_env_bool("AV_VIRTUAL_CURSOR_ADAPTIVE", True),
            ripple_ms=_env_float("AV_VIRTUAL_CURSOR_RIPPLE_MS", 260.0, 0.0, 1500.0),
            idle_hide_s=_env_float("AV_VIRTUAL_CURSOR_HIDE_S", 2.8, 0.2, 60.0),
        )
        for k, v in settings_cursor_overrides(_store).items():  # 只含未被环境变量覆盖的项
            setattr(cfg, k, v)
        for k, v in overrides.items():
            if v is not None and hasattr(cfg, k):
                setattr(cfg, k, v)
        if cfg.theme not in THEMES:
            cfg.theme = "cyan"
        return cfg

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "theme": self.theme,
            "motion_ms": self.motion_ms,
            "adaptive_speed": self.adaptive_speed,
            "ripple_ms": self.ripple_ms,
            "idle_hide_s": self.idle_hide_s,
            "fps": self.fps,
            "preview_dry_run": self.preview_dry_run,
            "preset": self.preset,
        }


def settings_cursor_overrides(store=None) -> dict:
    """配置后台里的光标节奏预设 / 主题（desktop.prefs 内部用 importlib 软导入 settings_store）；任何失败返回 {}。"""
    try:
        from . import prefs as _prefs
    except ImportError:  # 以脚本方式单独运行本文件（macOS 浮层子进程）时没有包上下文
        return {}
    try:
        return _prefs.cursor_overrides(store=store)
    except Exception:
        return {}


# ---------------------------------------------------------------- 轨迹与矢量光栅化

def adaptive_motion_ms(start: Tuple[int, int], end: Tuple[int, int], base_ms: float = 220.0) -> float:
    """按移动距离做人手费茨定律自适应：短移轻快 (~145ms)，长跨屏从容平滑 (~340ms)，绝不瞬移也不拖沓。"""
    if base_ms <= 0:
        return 0.0
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    if dist < 2.0:
        return 0.0
    scale = 0.65 + 0.55 * min(1.6, math.log1p(dist / 90.0) / math.log1p(6.0))
    return round(min(380.0, max(130.0 if base_ms >= 200 else (65.0 if base_ms <= 140 else 120.0), base_ms * scale)), 1)


def bezier_glide(
    start: Tuple[int, int],
    end: Tuple[int, int],
    duration_ms: float,
    fps: int = 60,
) -> List[Tuple[int, int]]:
    """生成带轻微自然弧线的二次贝塞尔平滑轨迹（自然人手 S-curve 加减速），不含起点、必含终点。"""
    sx, sy = int(start[0]), int(start[1])
    ex, ey = int(end[0]), int(end[1])
    if duration_ms <= 0 or (sx, sy) == (ex, ey):
        return [(ex, ey)]
    dx, dy = ex - sx, ey - sy
    dist = math.hypot(dx, dy)
    steps = max(2, min(54, int(round(duration_ms * max(15, fps) / 1000.0))))
    # 轻微垂直弧偏：像真人手腕微弧移动，自然无感、绝不绕远
    bend = min(22.0, dist * 0.06)
    nx, ny = (-dy / dist, dx / dist) if dist > 1e-3 else (0.0, 0.0)
    cx = (sx + ex) * 0.5 + nx * bend
    cy = (sy + ey) * 0.5 + ny * bend
    pts: List[Tuple[int, int]] = []
    for i in range(1, steps + 1):
        u = i / steps
        # 平滑 S 曲线（ease-in-out + 轻缓落点）：起步顺滑、落点精准不生硬
        t = u * u * u * (u * (u * 6.0 - 15.0) + 10.0)
        omt = 1.0 - t
        px = omt * omt * sx + 2.0 * omt * t * cx + t * t * ex
        py = omt * omt * sy + 2.0 * omt * t * cy + t * t * ey
        pts.append((int(round(px)), int(round(py))))
    pts[-1] = (ex, ey)
    return pts


def _point_in_poly_mask(xs: np.ndarray, ys: np.ndarray, poly: List[Tuple[float, float]]) -> np.ndarray:
    """矢量射线法判断网格点是否落入多边形内部（纯 NumPy，<0.1ms）。"""
    inside = np.zeros(xs.shape, dtype=bool)
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        cond = (y1 > ys) != (y2 > ys)
        denom = (y2 - y1) if abs(y2 - y1) > 1e-9 else 1e-9
        x_int = x1 + (ys - y1) * (x2 - x1) / denom
        inside ^= cond & (xs < x_int)
    return inside


def _dist_to_poly_edges(xs: np.ndarray, ys: np.ndarray, poly: List[Tuple[float, float]]) -> np.ndarray:
    """网格点到多边形边界的最短欧氏距离（用于抗锯齿描边与阴影）。"""
    best = np.full(xs.shape, 1e6, dtype=np.float32)
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        vx, vy = x2 - x1, y2 - y1
        seg2 = vx * vx + vy * vy
        if seg2 < 1e-9:
            d = np.hypot(xs - x1, ys - y1)
        else:
            t = np.clip(((xs - x1) * vx + (ys - y1) * vy) / seg2, 0.0, 1.0)
            px = x1 + t * vx
            py = y1 + t * vy
            d = np.hypot(xs - px, ys - py)
        best = np.minimum(best, d)
    return best


_GRID_CACHE: Dict[tuple, Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
_STATIC_CACHE: Dict[tuple, np.ndarray] = {}
_STATIC_CACHE_MAX = 32

MIN_SCALE, MAX_SCALE = 1.0, 2.2


def clamp_scale(scale) -> float:
    """视觉缩放比例钳到 [1.0, 2.2]（再大会挡住太多界面），非法值退回 1.0。"""
    try:
        v = float(scale)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(v):
        return 1.0
    return round(min(MAX_SCALE, max(MIN_SCALE, v)), 3)


def dpi_to_scale(dpi) -> float:
    """系统 DPI（96 = 100%）→ 光标视觉缩放比例，钳在 1.0..2.2。"""
    try:
        d = float(dpi)
    except (TypeError, ValueError):
        return 1.0
    return clamp_scale(d / 96.0) if d > 0 else 1.0


def scaled_canvas(scale: float = 1.0) -> Tuple[int, int, int, int]:
    """按缩放比例返回 (画布宽, 画布高, 热点 x, 热点 y)；scale=1.0 时与 CANVAS_W/H、HOTSPOT_X/Y 完全一致。"""
    s = clamp_scale(scale)
    if s == 1.0:
        return CANVAS_W, CANVAS_H, HOTSPOT_X, HOTSPOT_Y
    return (int(round(CANVAS_W * s)), int(round(CANVAS_H * s)),
            int(round(HOTSPOT_X * s)), int(round(HOTSPOT_Y * s)))


def _base_geometry(w: int = CANVAS_W, h: int = CANVAS_H, hx: int = HOTSPOT_X, hy: int = HOTSPOT_Y,
                   scale: float = 1.0):
    key = (w, h, hx, hy, round(float(scale), 3))
    hit = _GRID_CACHE.get(key)
    if hit is not None:
        return hit
    k = float(scale)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # 尖端位于 (hx, hy) 的 AI 虚拟箭头多边形（按 scale 等比放大）
    shape = [(0.0, 0.0), (0.0, 23.0), (6.0, 18.0), (10.5, 26.5), (14.0, 24.8), (9.6, 16.2), (17.5, 16.0)]
    poly = [(hx + dx * k, hy + dy * k) for dx, dy in shape]
    inside = _point_in_poly_mask(xx, yy, poly)
    edge_d = _dist_to_poly_edges(xx, yy, poly)
    # 带偏移的柔和投影
    sh_poly = [(x + 1.5 * k, y + 2.0 * k) for x, y in poly]
    sh_inside = _point_in_poly_mask(xx, yy, sh_poly)
    sh_d = np.where(sh_inside, 0.0, _dist_to_poly_edges(xx, yy, sh_poly))
    rad = np.hypot(xx - hx, yy - hy)
    val = (inside, edge_d, sh_d, rad, np.hypot(xx - (hx + 22.0 * k), yy - (hy + 22.0 * k)))
    _GRID_CACHE[key] = val
    return val


def render_cursor_bgra(
    theme: str = "cyan",
    ripple_progress: float = 0.0,
    ripple_kind: str = "left",
    alpha: float = 1.0,
    w: Optional[int] = None,
    h: Optional[int] = None,
    hx: Optional[int] = None,
    hy: Optional[int] = None,
    scale: float = 1.0,
) -> np.ndarray:
    """渲染预乘 Alpha 的 32-bit BGRA 光标与点击涟漪画布（供 Win32 UpdateLayeredWindow 直接使用）。

    scale：高分屏视觉放大倍数（钳在 1.0..2.2）。画布、箭头、黑白双描边、外光环、涟漪全部等比放大；
    scale=1.0 时画布仍是 CANVAS_W × CANVAS_H。静止帧（无涟漪、alpha=1）按 (theme, scale, 画布) 缓存复用，
    返回只读数组。"""
    k = clamp_scale(scale)
    dw, dh, dhx, dhy = scaled_canvas(k)
    w = dw if w is None else int(w)
    h = dh if h is None else int(h)
    hx = dhx if hx is None else int(hx)
    hy = dhy if hy is None else int(hy)
    static = not (0.0 < float(ripple_progress) < 1.0) and float(alpha) >= 1.0
    cache_key = (theme, k, w, h, hx, hy)
    if static:
        hit = _STATIC_CACHE.get(cache_key)
        if hit is not None:
            return hit
    fill_rgb, glow_rgb = THEMES.get(theme, THEMES["cyan"])
    ring_rgb = BUTTON_RING_RGB.get(ripple_kind, glow_rgb)
    inside, edge_d, sh_d, rad, dot_d = _base_geometry(w, h, hx, hy, k)

    out = np.zeros((h, w, 4), dtype=np.float32)  # RGBA [0..1] 非预乘，最后统一预乘转 BGRA

    def blend(rgb: Tuple[int, int, int], a: np.ndarray):
        a = np.clip(a, 0.0, 1.0)
        inv = 1.0 - a
        out[..., 0] = out[..., 0] * inv + (rgb[0] / 255.0) * a
        out[..., 1] = out[..., 1] * inv + (rgb[1] / 255.0) * a
        out[..., 2] = out[..., 2] * inv + (rgb[2] / 255.0) * a
        out[..., 3] = a + out[..., 3] * inv

    # 1) 点击涟漪光环（ripple_progress in (0, 1)）
    if 0.0 < ripple_progress < 1.0:
        p = float(ripple_progress)
        fade = (1.0 - p) ** 1.4
        r1 = (5.0 + p * 34.0) * k
        ring1 = np.clip(1.0 - np.abs(rad - r1) / (2.4 * k), 0.0, 1.0) * (0.85 * fade)
        blend(ring_rgb, ring1)
        # 中心柔和闪光
        core = np.clip(1.0 - rad / ((10.0 + p * 12.0) * k), 0.0, 1.0) * (0.28 * fade)
        blend(ring_rgb, core)
        if ripple_kind == "double" and p > 0.18:
            p2 = (p - 0.18) / 0.82
            fade2 = (1.0 - p2) ** 1.3
            r2 = (4.0 + p2 * 26.0) * k
            ring2 = np.clip(1.0 - np.abs(rad - r2) / (2.0 * k), 0.0, 1.0) * (0.8 * fade2)
            blend(fill_rgb, ring2)

    # 2) 指针周围高对比外光环 + 阴影
    halo = np.clip(1.0 - rad / (18.0 * k), 0.0, 1.0) * 0.26
    blend(glow_rgb, halo)
    shadow = np.clip(1.0 - sh_d / (3.5 * k), 0.0, 1.0) * 0.35
    blend((10, 14, 22), shadow)

    # 3) 白色外描边（深色背景上也醒目）+ 深色内描边 + 主题亮色指针 + 白色高光内芯
    white_rim = np.where(inside, 0.0, np.clip(3.1 * k - edge_d, 0.0, 1.0))
    blend((255, 255, 255), white_rim * 0.92)
    stroke = np.where(inside, 1.0, np.clip(1.9 * k - edge_d, 0.0, 1.0))
    blend((15, 23, 42), stroke * 0.96)
    fill_mask = np.where(inside, np.clip((edge_d - 0.4 * k) / (1.0 * k), 0.25, 1.0), 0.0)
    blend(fill_rgb, fill_mask)
    inner_hi = np.where(inside & (edge_d > 2.2 * k), 0.35, 0.0)
    blend((255, 255, 255), inner_hi)

    # 4) 右下角极简 AI 脉冲徽章圆点（让用户一眼分清这是 AI 虚拟鼠标）
    badge_ring = np.clip(5.2 * k - dot_d, 0.0, 1.0) * 0.92
    blend((15, 23, 42), badge_ring)
    badge_core = np.clip(3.6 * k - dot_d, 0.0, 1.0) * 0.98
    blend(fill_rgb, badge_core)

    # 统一乘以淡入淡出 alpha，并转成 Win32 UpdateLayeredWindow 所需的预乘 BGRA uint8
    total_a = np.clip(out[..., 3] * float(alpha), 0.0, 1.0)
    bgra = np.empty((h, w, 4), dtype=np.uint8)
    bgra[..., 0] = np.clip(out[..., 2] * total_a * 255.0, 0, 255).astype(np.uint8)
    bgra[..., 1] = np.clip(out[..., 1] * total_a * 255.0, 0, 255).astype(np.uint8)
    bgra[..., 2] = np.clip(out[..., 0] * total_a * 255.0, 0, 255).astype(np.uint8)
    bgra[..., 3] = np.clip(total_a * 255.0, 0, 255).astype(np.uint8)
    bgra = np.ascontiguousarray(bgra)
    if static:
        if len(_STATIC_CACHE) >= _STATIC_CACHE_MAX:
            _STATIC_CACHE.clear()
        bgra.setflags(write=False)
        _STATIC_CACHE[cache_key] = bgra
    return bgra


# ---------------------------------------------------------------- Win32 原生透明穿透浮层

WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
HTTRANSPARENT = -1
MA_NOACTIVATE = 3
PM_REMOVE = 0x0001
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
LOGPIXELSX = 88


def cursor_wndproc_override(msg: int) -> Optional[int]:
    """浮层窗口过程的特判：命中测试一律穿透（HTTRANSPARENT），鼠标激活一律不激活（MA_NOACTIVATE）；其余交给 DefWindowProc。"""
    if msg == WM_NCHITTEST:
        return HTTRANSPARENT
    if msg == WM_MOUSEACTIVATE:
        return MA_NOACTIVATE
    return None


def overlay_scale_from_env(default: Optional[float] = None) -> Optional[float]:
    """AV_CURSOR_SCALE 手动覆盖光标视觉缩放（1.0..2.2）；未设置返回 default。"""
    raw = os.environ.get("AV_CURSOR_SCALE", "").strip()
    if not raw:
        return default
    return clamp_scale(raw)


class _OverlayBase:
    native = False

    def move(self, x: int, y: int) -> None:
        pass

    def pulse(self, x: int, y: int, kind: str = "left", ripple_ms: float = 240.0) -> None:
        pass

    def set_theme(self, theme: str) -> None:
        pass

    def hide(self) -> None:
        pass

    def close(self) -> None:
        pass


if IS_WINDOWS:
    _WS_POPUP = 0x80000000
    _WS_EX_TOPMOST = 0x00000008
    _WS_EX_TRANSPARENT = 0x00000020
    _WS_EX_TOOLWINDOW = 0x00000080
    _WS_EX_LAYERED = 0x00080000
    _WS_EX_NOACTIVATE = 0x08000000
    _SW_SHOWNOACTIVATE = 4
    _SW_HIDE = 0
    _ULW_ALPHA = 0x00000002
    _AC_SRC_OVER = 0x00
    _AC_SRC_ALPHA = 0x01
    _WDA_EXCLUDEFROMCAPTURE = 0x00000011
    _DIB_RGB_COLORS = 0

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.c_ulong), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
            ("biPlanes", ctypes.c_ushort), ("biBitCount", ctypes.c_ushort), ("biCompression", ctypes.c_ulong),
            ("biSizeImage", ctypes.c_ulong), ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", ctypes.c_ulong), ("biClrImportant", ctypes.c_ulong),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", ctypes.c_ulong * 3)]

    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint), ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t), ("time", ctypes.c_ulong), ("pt", _POINT), ("lPrivate", ctypes.c_ulong),
        ]

    _HWND_TOPMOST = -1
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint), ("style", ctypes.c_uint), ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p),
            ("hIcon", ctypes.c_void_p), ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", ctypes.c_wchar_p), ("lpszClassName", ctypes.c_wchar_p), ("hIconSm", ctypes.c_void_p),
        ]


class Win32CursorOverlay(_OverlayBase):
    """独立后台线程托管的 Win32 分层穿透浮层：0 焦点抢占、截屏隐身、异步 60fps 涟漪与自动淡出。"""

    native = True

    def __init__(self, theme: str = "cyan", idle_hide_s: float = 2.5, scale: Optional[float] = None):
        self.theme = theme
        self.idle_hide_s = idle_hide_s
        # None = 按系统 DPI 自动（2520×1680 @150–200% 时箭头约放大 1.5–2 倍）；AV_CURSOR_SCALE 可手动覆盖
        self._scale_override = clamp_scale(scale) if scale is not None else overlay_scale_from_env(None)
        self.dpi_scale = 1.0
        self.messages_pumped = 0
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._ready = threading.Event()
        self._closed = False
        self._ok = False
        self._thread = threading.Thread(target=self._run, name="av-virtual-cursor", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)

    def move(self, x: int, y: int) -> None:
        if not self._closed and self._ok:
            self._q.put(("move", int(x), int(y)))

    def pulse(self, x: int, y: int, kind: str = "left", ripple_ms: float = 240.0) -> None:
        if not self._closed and self._ok:
            self._q.put(("pulse", int(x), int(y), str(kind), float(ripple_ms)))

    def set_theme(self, theme: str) -> None:
        self.theme = theme
        if not self._closed and self._ok:
            self._q.put(("theme", str(theme)))

    def hide(self) -> None:
        if not self._closed and self._ok:
            self._q.put(("hide",))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._q.put(("quit",))
        self._thread.join(timeout=1.0)

    def _enable_dpi_awareness(self, u) -> None:
        """进程 / 线程级 Per-Monitor V2 DPI 感知：坐标与 SendInput、截屏同为物理像素，画布不被系统二次拉伸模糊。"""
        for fname in ("SetProcessDpiAwarenessContext", "SetThreadDpiAwarenessContext"):
            fn = getattr(u, fname, None)
            if fn is None:
                continue
            try:
                fn.argtypes, fn.restype = [ctypes.c_ssize_t], ctypes.c_void_p
                fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            except Exception:
                pass

    def _system_dpi(self, u, g) -> float:
        fn = getattr(u, "GetDpiForSystem", None)
        if fn is not None:
            try:
                fn.argtypes, fn.restype = [], ctypes.c_uint
                dpi = int(fn())
                if dpi > 0:
                    return float(dpi)
            except Exception:
                pass
        try:
            hdc = u.GetDC(None)
            try:
                g.GetDeviceCaps.argtypes, g.GetDeviceCaps.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_int
                return float(g.GetDeviceCaps(hdc, LOGPIXELSX) or 96)
            finally:
                u.ReleaseDC(None, hdc)
        except Exception:
            return 96.0

    def _run(self) -> None:
        if not IS_WINDOWS:
            self._ready.set()
            return
        try:
            u = ctypes.WinDLL("user32", use_last_error=True)
            g = ctypes.WinDLL("gdi32", use_last_error=True)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            vp = ctypes.c_void_p
            self._enable_dpi_awareness(u)
            k.GetModuleHandleW.argtypes, k.GetModuleHandleW.restype = [ctypes.c_wchar_p], vp
            u.DefWindowProcW.argtypes = [vp, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
            u.DefWindowProcW.restype = ctypes.c_ssize_t
            u.RegisterClassExW.argtypes, u.RegisterClassExW.restype = [ctypes.POINTER(_WNDCLASSEXW)], ctypes.c_ushort
            u.CreateWindowExW.argtypes = [
                ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp, vp, vp, vp,
            ]
            u.CreateWindowExW.restype = vp
            u.ShowWindow.argtypes, u.ShowWindow.restype = [vp, ctypes.c_int], ctypes.c_int
            u.DestroyWindow.argtypes, u.DestroyWindow.restype = [vp], ctypes.c_int
            u.UpdateLayeredWindow.argtypes = [
                vp, vp, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE), vp, ctypes.POINTER(_POINT),
                ctypes.c_ulong, ctypes.POINTER(_BLENDFUNCTION), ctypes.c_ulong,
            ]
            u.UpdateLayeredWindow.restype = ctypes.c_int
            u.SetWindowPos.argtypes = [vp, ctypes.c_ssize_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_uint]
            u.SetWindowPos.restype = ctypes.c_int
            u.PeekMessageW.argtypes = [ctypes.POINTER(_MSG), vp, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
            u.PeekMessageW.restype = ctypes.c_int
            u.TranslateMessage.argtypes, u.TranslateMessage.restype = [ctypes.POINTER(_MSG)], ctypes.c_int
            u.DispatchMessageW.argtypes, u.DispatchMessageW.restype = [ctypes.POINTER(_MSG)], ctypes.c_ssize_t
            u.SetWindowDisplayAffinity.argtypes, u.SetWindowDisplayAffinity.restype = [vp, ctypes.c_ulong], ctypes.c_int
            u.GetDC.argtypes, u.GetDC.restype = [vp], vp
            u.ReleaseDC.argtypes, u.ReleaseDC.restype = [vp, vp], ctypes.c_int
            g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [vp], vp
            g.DeleteDC.argtypes, g.DeleteDC.restype = [vp], ctypes.c_int
            g.SelectObject.argtypes, g.SelectObject.restype = [vp, vp], vp
            g.DeleteObject.argtypes, g.DeleteObject.restype = [vp], ctypes.c_int
            g.CreateDIBSection.argtypes = [
                vp, ctypes.POINTER(_BITMAPINFO), ctypes.c_uint, ctypes.POINTER(vp), vp, ctypes.c_ulong,
            ]
            g.CreateDIBSection.restype = vp

            # 高分屏视觉比例：按系统 DPI 放大画布 / 箭头 / 描边 / 光环 / 涟漪（钳在 1.0..2.2）
            scale = self._scale_override if self._scale_override is not None else dpi_to_scale(self._system_dpi(u, g))
            self.dpi_scale = scale
            cw, ch, hot_x, hot_y = scaled_canvas(scale)

            hinst = k.GetModuleHandleW(None)
            cls_name = f"CangjieVoiceVirtualCursor_{id(self)}"

            def _wndproc(hwnd_, msg, wp, lp):
                override = cursor_wndproc_override(msg)
                if override is not None:
                    return override
                return u.DefWindowProcW(hwnd_, msg, wp, lp)

            wndproc = _WNDPROC(_wndproc)
            self._wndproc_ref = wndproc  # 防止回调被 GC
            wc = _WNDCLASSEXW(
                cbSize=ctypes.sizeof(_WNDCLASSEXW),
                lpfnWndProc=wndproc,
                hInstance=hinst,
                lpszClassName=cls_name,
            )
            u.RegisterClassExW(ctypes.byref(wc))
            ex = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
            hwnd = u.CreateWindowExW(ex, cls_name, "CangjieVoiceCursor", _WS_POPUP,
                                     -cw, -ch, cw, ch, None, None, hinst, None)
            if not hwnd:
                self._ready.set()
                return
            # 截屏隐身：用户肉眼可见，但 BitBlt 截屏给视觉模型时绝不出现虚拟光标
            u.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)

            hdc_screen = u.GetDC(None)
            hdc_mem = g.CreateCompatibleDC(hdc_screen)
            bi = _BITMAPINFO()
            bi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bi.bmiHeader.biWidth = cw
            bi.bmiHeader.biHeight = -ch  # 自上而下
            bi.bmiHeader.biPlanes = 1
            bi.bmiHeader.biBitCount = 32
            bits = ctypes.c_void_p()
            hbmp = g.CreateDIBSection(hdc_screen, ctypes.byref(bi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            old_bmp = g.SelectObject(hdc_mem, hbmp)
            u.ReleaseDC(None, hdc_screen)
            buf_view = np.ctypeslib.as_array((ctypes.c_ubyte * (cw * ch * 4)).from_address(bits.value))
            buf_view = buf_view.reshape(ch, cw, 4)

            self._ok = True
            self._ready.set()
        except Exception:
            self._ready.set()
            return

        msg_buf = _MSG()

        def pump() -> None:
            """泵空本线程的 Win32 消息队列：长驻 MCP 进程里不泵消息，约 5 秒后 DWM 判定窗口假死并停止合成。"""
            n = 0
            while n < 64 and u.PeekMessageW(ctypes.byref(msg_buf), None, 0, 0, PM_REMOVE):
                u.TranslateMessage(ctypes.byref(msg_buf))
                u.DispatchMessageW(ctypes.byref(msg_buf))
                n += 1
            if n:
                self.messages_pumped += n

        visible = False
        cx, cy = 0, 0
        theme = self.theme
        ripple_start = 0.0
        ripple_dur = 0.0
        ripple_kind = "left"
        last_active = 0.0
        blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
        size = _SIZE(cw, ch)
        src_pt = _POINT(0, 0)
        pos_flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW

        def paint(px: int, py: int, r_prog: float = 0.0, alpha: float = 1.0):
            nonlocal visible
            bgra = render_cursor_bgra(theme=theme, ripple_progress=r_prog, ripple_kind=ripple_kind, alpha=alpha,
                                      scale=scale)
            buf_view[...] = bgra
            left, top = int(px - hot_x), int(py - hot_y)
            dst = _POINT(left, top)
            if not visible:
                u.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
                visible = True
            # 每次显示 / 移动 / 点击都重新断言真置顶：浏览器、Electron、Arke 抬到前台时会把浮层压下去
            u.SetWindowPos(hwnd, _HWND_TOPMOST, left, top, cw, ch, pos_flags)
            u.UpdateLayeredWindow(hwnd, None, ctypes.byref(dst), ctypes.byref(size), hdc_mem,
                                  ctypes.byref(src_pt), 0, ctypes.byref(blend), _ULW_ALPHA)

        def do_hide():
            nonlocal visible
            if visible:
                u.ShowWindow(hwnd, _SW_HIDE)
                visible = False

        try:
            while True:
                pump()
                now = time.monotonic()
                animating = (ripple_dur > 0.0 and (now - ripple_start) < ripple_dur)
                fading = (visible and last_active > 0.0 and (now - last_active) >= self.idle_hide_s)
                timeout = 0.016 if (animating or fading) else (0.1 if visible else 0.25)
                ev = None
                try:
                    ev = self._q.get(timeout=timeout)
                    # 合并连续积压的 move，避免滑行卡顿
                    while ev and ev[0] == "move":
                        try:
                            nxt = self._q.get_nowait()
                            if nxt[0] == "move":
                                ev = nxt
                            else:
                                self._q.put(nxt)
                                break
                        except queue.Empty:
                            break
                except queue.Empty:
                    pass

                if ev is not None:
                    pump()
                    kind = ev[0]
                    if kind == "quit":
                        break
                    if kind == "move":
                        cx, cy = ev[1], ev[2]
                        last_active = time.monotonic()
                        prog = ((last_active - ripple_start) / ripple_dur) if (ripple_dur > 0 and last_active - ripple_start < ripple_dur) else 0.0
                        paint(cx, cy, r_prog=prog, alpha=1.0)
                    elif kind == "pulse":
                        cx, cy, ripple_kind, ripple_dur = ev[1], ev[2], ev[3], max(0.0, ev[4] / 1000.0)
                        ripple_start = time.monotonic()
                        last_active = ripple_start
                        paint(cx, cy, r_prog=0.05 if ripple_dur > 0 else 0.0, alpha=1.0)
                    elif kind == "theme":
                        theme = ev[1]
                        if visible:
                            paint(cx, cy, r_prog=0.0, alpha=1.0)
                    elif kind == "hide":
                        ripple_dur = 0.0
                        do_hide()
                    pump()
                    continue

                now = time.monotonic()
                if ripple_dur > 0.0:
                    prog = (now - ripple_start) / ripple_dur
                    if prog < 1.0:
                        paint(cx, cy, r_prog=prog, alpha=1.0)
                    else:
                        ripple_dur = 0.0
                        paint(cx, cy, r_prog=0.0, alpha=1.0)
                elif visible and last_active > 0.0:
                    idle = now - last_active
                    if idle >= self.idle_hide_s + 0.25:
                        do_hide()
                    elif idle >= self.idle_hide_s:
                        fade_a = max(0.0, 1.0 - (idle - self.idle_hide_s) / 0.25)
                        paint(cx, cy, r_prog=0.0, alpha=fade_a)
        finally:
            do_hide()
            g.SelectObject(hdc_mem, old_bmp)
            g.DeleteObject(hbmp)
            g.DeleteDC(hdc_mem)
            u.DestroyWindow(hwnd)


# ---------------------------------------------------------------- macOS 原生 AppKit 穿透浮层

def macos_window_origin(px: float, py: float, screen_h_pt: float, scale: float = 1.0,
                        canvas_h: int = CANVAS_H, hx: int = HOTSPOT_X, hy: int = HOTSPOT_Y) -> Tuple[float, float]:
    """屏幕物理像素 (左上为原点) → macOS NSWindow 原点 (左下为原点、逻辑点坐标)。纯函数，可离线单测。"""
    s = scale if scale and scale > 0 else 1.0
    lx = float(px) / s
    ly_top = float(py) / s
    origin_x = lx - hx
    origin_y = float(screen_h_pt) - ly_top - (canvas_h - hy)
    return round(origin_x, 2), round(origin_y, 2)


class MacOSCursorOverlay(_OverlayBase):
    """macOS AppKit 透明穿透浮层（经独立子进程主线程托管 NSWindow，满足 AppKit 主线程要求）：
    - NSWindowStyleMaskBorderless + setOpaque:NO + setIgnoresMouseEvents:YES（100% 穿透不抢焦点）
    - setSharingType:0（NSWindowSharingNone：用户可见、截屏隐身）
    - 任何初始化失败（如无 WindowServer 的 SSH 环境）自动静默降级，绝不抛错。"""

    native = True

    def __init__(self, theme: str = "cyan", idle_hide_s: float = 2.5,
                 spawn: Optional[Callable] = None):
        self.theme = theme
        self.idle_hide_s = idle_hide_s
        self._closed = False
        self._ok = False
        self._proc = None
        self._lock = threading.Lock()
        if not IS_MACOS and spawn is None:
            return
        cmd = [sys.executable, "-m", "desktop.cursor", "--macos-overlay",
               "--theme", str(theme), "--idle-hide", str(idle_hide_s)]
        try:
            launcher = spawn or (lambda c: subprocess.Popen(
                c, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, bufsize=1,
            ))
            self._proc = launcher(cmd)
            ready = self._proc.stdout.readline().strip() if self._proc and self._proc.stdout else ""
            self._ok = (ready == "READY")
            if not self._ok:
                self.close()
        except Exception:
            self._ok = False
            self.close()

    def _send(self, obj: dict) -> None:
        if self._closed or not self._ok or self._proc is None or self._proc.stdin is None:
            return
        with self._lock:
            try:
                self._proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
            except OSError:
                self._ok = False

    def move(self, x: int, y: int) -> None:
        self._send({"cmd": "move", "x": int(x), "y": int(y)})

    def pulse(self, x: int, y: int, kind: str = "left", ripple_ms: float = 240.0) -> None:
        self._send({"cmd": "pulse", "x": int(x), "y": int(y), "kind": str(kind), "ripple_ms": float(ripple_ms)})

    def set_theme(self, theme: str) -> None:
        self.theme = theme
        self._send({"cmd": "theme", "theme": str(theme)})

    def hide(self) -> None:
        self._send({"cmd": "hide"})

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        p, self._proc = self._proc, None
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.write('{"cmd":"quit"}\n')
                    p.stdin.flush()
                    p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=0.8)
            except Exception:
                try:
                    p.terminate()
                except OSError:
                    pass


def _run_macos_overlay_main(theme: str = "cyan", idle_hide_s: float = 2.5) -> int:
    """macOS 独立子进程入口：在主线程运行 AppKit NSWindow 透明穿透虚拟光标（纯 ctypes + ObjC Runtime）。"""
    if not IS_MACOS:
        return 1
    try:
        objc_lib = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc") or "/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    except OSError:
        return 1

    vp = ctypes.c_void_p

    class _NSPoint(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    class _NSSize(ctypes.Structure):
        _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]

    class _NSRect(ctypes.Structure):
        _fields_ = [("origin", _NSPoint), ("size", _NSSize)]

    objc_lib.objc_getClass.argtypes, objc_lib.objc_getClass.restype = [ctypes.c_char_p], vp
    objc_lib.sel_registerName.argtypes, objc_lib.sel_registerName.restype = [ctypes.c_char_p], vp
    msg_raw = objc_lib.objc_msgSend

    def sel(name: bytes):
        return objc_lib.sel_registerName(name)

    def cls(name: bytes):
        return objc_lib.objc_getClass(name)

    def call(restype, argtypes, obj, sname: bytes, *args):
        fn = ctypes.CFUNCTYPE(restype, vp, vp, *argtypes)(ctypes.cast(msg_raw, vp).value)
        return fn(obj, sel(sname), *args)

    # CoreGraphics / CoreFoundation 签名：BGRA 预乘数组 -> CGImage
    cg.CGColorSpaceCreateDeviceRGB.restype = vp
    cg.CGColorSpaceRelease.argtypes = [vp]
    cg.CGDataProviderCreateWithData.argtypes = [vp, vp, ctypes.c_size_t, vp]
    cg.CGDataProviderCreateWithData.restype = vp
    cg.CGDataProviderRelease.argtypes = [vp]
    cg.CGImageCreate.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        vp, ctypes.c_uint32, vp, vp, ctypes.c_bool, ctypes.c_int,
    ]
    cg.CGImageCreate.restype = vp
    cg.CGImageRelease.argtypes = [vp]
    cf.CFRelease.argtypes = [vp]

    try:
        pool = call(vp, [], call(vp, [], cls(b"NSAutoreleasePool"), b"alloc"), b"init")
        app = call(vp, [], cls(b"NSApplication"), b"sharedApplication")
        call(ctypes.c_bool, [ctypes.c_long], app, b"setActivationPolicy:", 1)  # Accessory: 无 Dock 图标（2 是不许有窗口，什么都显示不出来）

        screen = call(vp, [], cls(b"NSScreen"), b"mainScreen")
        if not screen:
            return 1
        # 主屏逻辑尺寸与 Retina 比例
        frame_fn = ctypes.CFUNCTYPE(_NSRect, vp, vp)(ctypes.cast(msg_raw, vp).value)
        scr_rect = frame_fn(screen, sel(b"frame"))
        screen_h_pt = float(scr_rect.size.height) or 900.0
        scale = float(call(ctypes.c_double, [], screen, b"backingScaleFactor")) or 1.0

        rect = _NSRect(_NSPoint(-CANVAS_W * 2.0, -CANVAS_H * 2.0), _NSSize(float(CANVAS_W), float(CANVAS_H)))
        win = call(vp, [], cls(b"NSWindow"), b"alloc")
        win = call(vp, [_NSRect, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool],
                   win, b"initWithContentRect:styleMask:backing:defer:", rect, 0, 2, False)
        if not win:
            return 1
        clear = call(vp, [], cls(b"NSColor"), b"clearColor")
        call(None, [ctypes.c_bool], win, b"setOpaque:", False)
        call(None, [vp], win, b"setBackgroundColor:", clear)
        call(None, [ctypes.c_bool], win, b"setHasShadow:", False)
        call(None, [ctypes.c_bool], win, b"setIgnoresMouseEvents:", True)   # 100% 鼠标穿透
        call(None, [ctypes.c_long], win, b"setLevel:", 1000)                # 置于所有窗口之上
        call(None, [ctypes.c_ulong], win, b"setSharingType:", 0)            # NSWindowSharingNone：截屏隐身
        call(None, [ctypes.c_ulong], win, b"setCollectionBehavior:", (1 << 0) | (1 << 8))

        view = call(vp, [], cls(b"NSImageView"), b"alloc")
        view = call(vp, [_NSRect], view, b"initWithFrame:", _NSRect(_NSPoint(0.0, 0.0), _NSSize(float(CANVAS_W), float(CANVAS_H))))
        call(None, [vp], win, b"setContentView:", view)

        cs = cg.CGColorSpaceCreateDeviceRGB()
        # kCGBitmapByteOrder32Little (2<<12) | kCGImageAlphaPremultipliedFirst (2) == 预乘 BGRA
        bitmap_info = (2 << 12) | 2
        ev_q: "queue.Queue[dict]" = queue.Queue()

        def reader():
            for line in sys.stdin:
                s = line.strip()
                if not s:
                    continue
                try:
                    ev_q.put(json.loads(s))
                except ValueError:
                    continue
            ev_q.put({"cmd": "quit"})

        threading.Thread(target=reader, daemon=True).start()
        sys.stdout.write("READY\n")
        sys.stdout.flush()

        visible = False
        cx, cy = 0, 0
        cur_theme = theme
        ripple_start = 0.0
        ripple_dur = 0.0
        ripple_kind = "left"
        last_active = 0.0
        # 持有当前渲染缓冲引用防止 CGDataProvider 悬空
        live_buf = [None]

        def paint(px: int, py: int, r_prog: float = 0.0, alpha: float = 1.0):
            nonlocal visible
            bgra = render_cursor_bgra(theme=cur_theme, ripple_progress=r_prog, ripple_kind=ripple_kind, alpha=alpha)
            live_buf[0] = bgra
            prov = cg.CGDataProviderCreateWithData(None, bgra.ctypes.data, bgra.nbytes, None)
            cgimg = cg.CGImageCreate(CANVAS_W, CANVAS_H, 8, 32, CANVAS_W * 4, cs, bitmap_info, prov, None, True, 0)
            cg.CGDataProviderRelease(prov)
            if cgimg:
                nsimg = call(vp, [], cls(b"NSImage"), b"alloc")
                nsimg = call(vp, [vp, _NSSize], nsimg, b"initWithCGImage:size:", cgimg, _NSSize(float(CANVAS_W), float(CANVAS_H)))
                call(None, [vp], view, b"setImage:", nsimg)
                call(None, [], nsimg, b"release")
                cg.CGImageRelease(cgimg)
            ox, oy = macos_window_origin(px, py, screen_h_pt, scale)
            call(None, [_NSPoint], win, b"setFrameOrigin:", _NSPoint(ox, oy))
            if not visible:
                call(None, [], win, b"orderFrontRegardless")      # 没有参数，名字后面不能带冒号：带了一画就崩
                visible = True

        def do_hide():
            nonlocal visible
            if visible:
                call(None, [vp], win, b"orderOut:", None)
                visible = False

        date_cls = cls(b"NSDate")
        mode_str = call(vp, [ctypes.c_char_p], cls(b"NSString"), b"stringWithUTF8String:", b"kCFRunLoopDefaultMode")
        while True:
            turn = call(vp, [], call(vp, [], cls(b"NSAutoreleasePool"), b"alloc"), b"init")      # 每圈清一次临时对象，不然一直涨内存
            ev = None
            try:
                ev = ev_q.get(timeout=0.016 if visible or ripple_dur > 0.0 else 0.25)      # 藏着的时候不用一秒醒六十次；来了命令会立刻醒
                while ev and ev.get("cmd") == "move":
                    try:
                        nxt = ev_q.get_nowait()
                        if nxt.get("cmd") == "move":
                            ev = nxt
                        else:
                            ev_q.put(nxt)
                            break
                    except queue.Empty:
                        break
            except queue.Empty:
                pass
            if ev is not None:
                c = ev.get("cmd")
                if c == "quit":
                    break
                if c == "move":
                    cx, cy = int(ev["x"]), int(ev["y"])
                    last_active = time.monotonic()
                    prog = ((last_active - ripple_start) / ripple_dur) if (ripple_dur > 0 and last_active - ripple_start < ripple_dur) else 0.0
                    paint(cx, cy, r_prog=prog, alpha=1.0)
                elif c == "pulse":
                    cx, cy = int(ev["x"]), int(ev["y"])
                    ripple_kind = str(ev.get("kind") or "left")
                    ripple_dur = max(0.0, float(ev.get("ripple_ms") or 0.0) / 1000.0)
                    ripple_start = time.monotonic()
                    last_active = ripple_start
                    paint(cx, cy, r_prog=0.05 if ripple_dur > 0 else 0.0, alpha=1.0)
                elif c == "theme":
                    cur_theme = str(ev.get("theme") or cur_theme)
                    if visible:
                        paint(cx, cy, r_prog=0.0, alpha=1.0)
                elif c == "hide":
                    ripple_dur = 0.0
                    do_hide()
            else:
                now = time.monotonic()
                if ripple_dur > 0.0:
                    prog = (now - ripple_start) / ripple_dur
                    if prog < 1.0:
                        paint(cx, cy, r_prog=prog, alpha=1.0)
                    else:
                        ripple_dur = 0.0
                        paint(cx, cy, r_prog=0.0, alpha=1.0)
                elif visible and last_active > 0.0:
                    idle = now - last_active
                    if idle >= idle_hide_s + 0.25:
                        do_hide()
                    elif idle >= idle_hide_s:
                        paint(cx, cy, r_prog=0.0, alpha=max(0.0, 1.0 - (idle - idle_hide_s) / 0.25))
            # 轻量泵一次 AppKit 事件循环保证重绘立即送屏
            until = call(vp, [ctypes.c_double], date_cls, b"dateWithTimeIntervalSinceNow:", 0.001)
            nse = call(vp, [ctypes.c_ulonglong, vp, vp, ctypes.c_bool],
                       app, b"nextEventMatchingMask:untilDate:inMode:dequeue:", 0xFFFFFFFFFFFFFFFF, until, mode_str, True)
            if nse:
                call(None, [vp], app, b"sendEvent:", nse)
            call(None, [], turn, b"drain")
        do_hide()
        cg.CGColorSpaceRelease(cs)
        call(None, [], pool, b"drain")
        return 0
    except Exception:
        return 1


# ---------------------------------------------------------------- Linux X11 原生透明穿透浮层

class _XVisualInfo(ctypes.Structure):
    _fields_ = [
        ("visual", ctypes.c_void_p), ("visualid", ctypes.c_ulong), ("screen", ctypes.c_int),
        ("depth", ctypes.c_int), ("c_class", ctypes.c_int),
        ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong),
        ("colormap_size", ctypes.c_int), ("bits_per_rgb", ctypes.c_int),
    ]


class _XSetWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("background_pixmap", ctypes.c_ulong), ("background_pixel", ctypes.c_ulong),
        ("border_pixmap", ctypes.c_ulong), ("border_pixel", ctypes.c_ulong),
        ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int),
        ("event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("colormap", ctypes.c_ulong), ("cursor", ctypes.c_ulong),
    ]


_IN_SHOT: "weakref.WeakSet" = weakref.WeakSet()      # 会被截进画面里的光标：Windows、Mac 能让系统别截它，X11 不能


def out_of_shot(wait: float = 0.03) -> None:
    """截屏之前叫一声：光标正好盖着刚点的那几个字，先让开，等底下的窗口露出来。"""
    if any([o.aside() for o in list(_IN_SHOT)]):
        time.sleep(wait)


class LinuxX11CursorOverlay(_OverlayBase):
    """Linux X11 原生透明穿透浮层（纯 ctypes libX11 + libXext XShape）：
    - override_redirect=True + 32-bit ARGB TrueColor 视觉（平滑抗锯齿透明叠加）
    - XShapeCombineRectangles(ShapeInput, 空矩形) 实现 100% 鼠标穿透、永不抢焦点
    - Wayland 或无 $DISPLAY 环境自动静默降级为无浮层，绝不抛错。"""

    native = True

    def __init__(self, theme: str = "cyan", idle_hide_s: float = 2.5):
        self.theme = theme
        self.idle_hide_s = idle_hide_s
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._ready = threading.Event()
        self._closed = False
        self._ok = False
        self._shown, self._gone = False, threading.Event()
        if not (IS_LINUX and os.environ.get("DISPLAY")):
            self._ready.set()
            return
        _IN_SHOT.add(self)
        self._thread = threading.Thread(target=self._run, name="av-virtual-cursor-x11", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)

    def move(self, x: int, y: int) -> None:
        if not self._closed and self._ok:
            self._q.put(("move", int(x), int(y)))

    def pulse(self, x: int, y: int, kind: str = "left", ripple_ms: float = 240.0) -> None:
        if not self._closed and self._ok:
            self._q.put(("pulse", int(x), int(y), str(kind), float(ripple_ms)))

    def set_theme(self, theme: str) -> None:
        self.theme = theme
        if not self._closed and self._ok:
            self._q.put(("theme", str(theme)))

    def hide(self) -> None:
        if not self._closed and self._ok:
            self._q.put(("hide",))

    def aside(self) -> bool:
        """马上藏起来，真的不在屏幕上了才返回；本来就没显示返回 False。"""
        if self._closed or not self._ok or not self._shown and self._q.empty():
            return False
        self._gone.clear()
        self._q.put(("aside",))
        return self._gone.wait(0.3)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._q.put(("quit",))
        if hasattr(self, "_thread") and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        try:
            x11_path = ctypes.util.find_library("X11") or "libX11.so.6"
            xext_path = ctypes.util.find_library("Xext") or "libXext.so.6"
            x11 = ctypes.cdll.LoadLibrary(x11_path)
            try:
                xext = ctypes.cdll.LoadLibrary(xext_path)
            except OSError:
                xext = None
        except OSError:
            self._ready.set()
            return

        vp, ul = ctypes.c_void_p, ctypes.c_ulong
        x11.XOpenDisplay.argtypes, x11.XOpenDisplay.restype = [ctypes.c_char_p], vp
        x11.XCloseDisplay.argtypes = [vp]
        x11.XDefaultScreen.argtypes, x11.XDefaultScreen.restype = [vp], ctypes.c_int
        x11.XRootWindow.argtypes, x11.XRootWindow.restype = [vp, ctypes.c_int], ul
        x11.XMatchVisualInfo.argtypes = [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.POINTER(_XVisualInfo)]
        x11.XMatchVisualInfo.restype = ctypes.c_int
        x11.XCreateColormap.argtypes, x11.XCreateColormap.restype = [vp, ul, vp, ctypes.c_int], ul
        x11.XCreateWindow.argtypes = [
            vp, ul, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
            ctypes.c_int, ctypes.c_uint, vp, ul, ctypes.POINTER(_XSetWindowAttributes),
        ]
        x11.XCreateWindow.restype = ul
        x11.XCreateGC.argtypes, x11.XCreateGC.restype = [vp, ul, ul, vp], vp
        x11.XFreeGC.argtypes = [vp, vp]
        x11.XCreateImage.argtypes = [
            vp, vp, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_char_p,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
        ]
        x11.XCreateImage.restype = vp
        x11.XPutImage.argtypes = [vp, ul, vp, vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        x11.XMoveWindow.argtypes = [vp, ul, ctypes.c_int, ctypes.c_int]
        x11.XMapRaised.argtypes = [vp, ul]
        x11.XUnmapWindow.argtypes = [vp, ul]
        x11.XDestroyWindow.argtypes = [vp, ul]
        x11.XFreeColormap.argtypes = [vp, ul]
        x11.XFree.argtypes = [vp]
        x11.XFlush.argtypes = [vp]
        x11.XSync.argtypes = [vp, ctypes.c_int]

        dpy = x11.XOpenDisplay(None)
        if not dpy:
            self._ready.set()
            return
        scr = x11.XDefaultScreen(dpy)
        root = x11.XRootWindow(dpy, scr)
        vinfo = _XVisualInfo()
        # 优先 32-bit ARGB TrueColor（合成器下完全平滑透明）；退回 24-bit TrueColor
        has_argb = bool(x11.XMatchVisualInfo(dpy, scr, 32, 4, ctypes.byref(vinfo)))
        if not has_argb and not x11.XMatchVisualInfo(dpy, scr, 24, 4, ctypes.byref(vinfo)):
            x11.XCloseDisplay(dpy)
            self._ready.set()
            return
        cmap = x11.XCreateColormap(dpy, root, vinfo.visual, 0)
        attrs = _XSetWindowAttributes()
        attrs.colormap = cmap
        attrs.background_pixel = 0
        attrs.border_pixel = 0
        attrs.override_redirect = 1
        # CWBackPixel (1<<1) | CWBorderPixel (1<<3) | CWOverrideRedirect (1<<9) | CWColormap (1<<13)
        mask = (1 << 1) | (1 << 3) | (1 << 9) | (1 << 13)
        win = x11.XCreateWindow(dpy, root, -CANVAS_W, -CANVAS_H, CANVAS_W, CANVAS_H, 0,
                                vinfo.depth, 1, vinfo.visual, mask, ctypes.byref(attrs))
        if not win:
            x11.XFreeColormap(dpy, cmap)
            x11.XCloseDisplay(dpy)
            self._ready.set()
            return
        # ShapeInput(2) 设为空区域 → 100% 鼠标事件穿透到下层窗口
        if xext is not None:
            try:
                xext.XShapeCombineRectangles.argtypes = [
                    vp, ul, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ]
                xext.XShapeCombineRectangles(dpy, win, 2, 0, 0, None, 0, 0, 0)
            except AttributeError:
                pass
        gc = x11.XCreateGC(dpy, win, 0, None)
        self._ok = True
        self._ready.set()

        visible = False
        cx, cy = 0, 0
        theme = self.theme
        ripple_start = 0.0
        ripple_dur = 0.0
        ripple_kind = "left"
        last_active = 0.0

        def paint(px: int, py: int, r_prog: float = 0.0, alpha: float = 1.0):
            nonlocal visible
            bgra = render_cursor_bgra(theme=theme, ripple_progress=r_prog, ripple_kind=ripple_kind, alpha=alpha)
            raw = bgra.tobytes()
            x11.XMoveWindow(dpy, win, int(px - HOTSPOT_X), int(py - HOTSPOT_Y))
            if not visible:
                x11.XMapRaised(dpy, win)
                visible = self._shown = True
            ximg = x11.XCreateImage(dpy, vinfo.visual, vinfo.depth, 2, 0, raw, CANVAS_W, CANVAS_H, 32, 0)
            if ximg:
                x11.XPutImage(dpy, win, gc, ximg, 0, 0, 0, 0, CANVAS_W, CANVAS_H)
                x11.XFree(ximg)  # 只释放 XImage 结构体本身，不 double-free Python bytes 内存
            x11.XFlush(dpy)

        def do_hide():
            nonlocal visible
            if visible:
                x11.XUnmapWindow(dpy, win)
                x11.XSync(dpy, 0)
                visible = self._shown = False

        try:
            while True:
                now = time.monotonic()
                animating = (ripple_dur > 0.0 and (now - ripple_start) < ripple_dur)
                fading = (visible and last_active > 0.0 and (now - last_active) >= self.idle_hide_s)
                timeout = 0.016 if (animating or fading) else (0.15 if visible else 0.5)
                ev = None
                try:
                    ev = self._q.get(timeout=timeout)
                    while ev and ev[0] == "move":
                        try:
                            nxt = self._q.get_nowait()
                            if nxt[0] == "move":
                                ev = nxt
                            else:
                                self._q.put(nxt)
                                break
                        except queue.Empty:
                            break
                except queue.Empty:
                    pass
                if ev is not None:
                    kind = ev[0]
                    if kind == "quit":
                        break
                    if kind == "move":
                        cx, cy = ev[1], ev[2]
                        last_active = time.monotonic()
                        prog = ((last_active - ripple_start) / ripple_dur) if (ripple_dur > 0 and last_active - ripple_start < ripple_dur) else 0.0
                        paint(cx, cy, r_prog=prog, alpha=1.0)
                    elif kind == "pulse":
                        cx, cy, ripple_kind, ripple_dur = ev[1], ev[2], ev[3], max(0.0, ev[4] / 1000.0)
                        ripple_start = time.monotonic()
                        last_active = ripple_start
                        paint(cx, cy, r_prog=0.05 if ripple_dur > 0 else 0.0, alpha=1.0)
                    elif kind == "theme":
                        theme = ev[1]
                        if visible:
                            paint(cx, cy, r_prog=0.0, alpha=1.0)
                    elif kind in ("hide", "aside"):
                        ripple_dur = 0.0
                        do_hide()
                        if kind == "aside":
                            self._gone.set()
                    continue
                now = time.monotonic()
                if ripple_dur > 0.0:
                    prog = (now - ripple_start) / ripple_dur
                    if prog < 1.0:
                        paint(cx, cy, r_prog=prog, alpha=1.0)
                    else:
                        ripple_dur = 0.0
                        paint(cx, cy, r_prog=0.0, alpha=1.0)
                elif visible and last_active > 0.0:
                    idle = now - last_active
                    if idle >= self.idle_hide_s + 0.25:
                        do_hide()
                    elif idle >= self.idle_hide_s:
                        paint(cx, cy, r_prog=0.0, alpha=max(0.0, 1.0 - (idle - self.idle_hide_s) / 0.25))
        finally:
            do_hide()
            x11.XFreeGC(dpy, gc)
            x11.XDestroyWindow(dpy, win)
            x11.XFreeColormap(dpy, cmap)
            x11.XCloseDisplay(dpy)


def create_native_overlay(config: CursorConfig, platform_name: Optional[str] = None,
                          env: Optional[Dict[str, str]] = None) -> _OverlayBase:
    """按平台选择对应的原生虚拟光标浮层（Windows Win32 / macOS AppKit / Linux X11）。"""
    if not config.enabled:
        return _OverlayBase()
    plat = (platform_name or sys.platform).lower()
    if plat.startswith("win"):
        return Win32CursorOverlay(theme=config.theme, idle_hide_s=config.idle_hide_s)
    if plat == "darwin":
        ov = MacOSCursorOverlay(theme=config.theme, idle_hide_s=config.idle_hide_s)
        return ov if ov._ok else _OverlayBase()
    if plat.startswith("linux"):
        e = os.environ if env is None else env
        if e.get("DISPLAY"):
            ov = LinuxX11CursorOverlay(theme=config.theme, idle_hide_s=config.idle_hide_s)
            return ov if ov._ok else _OverlayBase()
    return _OverlayBase()


class VirtualCursor:
    """跨平台虚拟光标控制器：负责平滑轨迹、点击涟漪、状态查询与原生浮层生命周期。"""

    def __init__(
        self,
        config: Optional[CursorConfig] = None,
        overlay: Optional[_OverlayBase] = None,
        sleep: Callable[[float], None] = time.sleep,
        native: bool = True,
    ):
        self.config = config or CursorConfig.from_env()
        self._sleep = sleep
        self._lock = threading.Lock()
        self.position: Optional[Tuple[int, int]] = None
        self.events: List[dict] = []
        self._native = bool(native and overlay is None)  # 构造时关闭、之后热开启时按需懒创建原生浮层
        if overlay is not None:
            self._overlay = overlay
        elif native and self.config.enabled:
            self._overlay = create_native_overlay(self.config)
        else:
            self._overlay = _OverlayBase()

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def configure(
        self,
        enabled: Optional[bool] = None,
        theme: Optional[str] = None,
        motion_ms: Optional[float] = None,
        ripple_ms: Optional[float] = None,
        preview_dry_run: Optional[bool] = None,
        preset: Optional[str] = None,
    ) -> dict:
        with self._lock:
            if enabled is not None:
                self.config.enabled = bool(enabled)
                if not self.config.enabled:
                    self._overlay.hide()
                elif self._native and not self._overlay.native and type(self._overlay) is _OverlayBase:
                    self._overlay = create_native_overlay(self.config)
            if preset is not None:
                self.config.preset = str(preset)
            if theme is not None and str(theme).lower() in THEMES:
                self.config.theme = str(theme).lower()
                self._overlay.set_theme(self.config.theme)
            if motion_ms is not None:
                self.config.motion_ms = max(0.0, min(1200.0, float(motion_ms)))
            if ripple_ms is not None:
                self.config.ripple_ms = max(0.0, min(1500.0, float(ripple_ms)))
            if preview_dry_run is not None:
                self.config.preview_dry_run = bool(preview_dry_run)
        return self.status()

    def _record(self, kind: str, **kw) -> None:
        self.events.append({"kind": kind, **kw})
        if len(self.events) > 200:
            self.events = self.events[-100:]

    def takes(self, x: int, y: int, start: Optional[Tuple[int, int]] = None) -> float:
        """滑到 (x, y) 要多少毫秒。"""
        if self.config.motion_ms <= 0:
            return 0.0
        return adaptive_motion_ms(start or self.position or (x, y), (x, y), self.config.motion_ms) if self.config.adaptive_speed else self.config.motion_ms

    def move_to(self, x: int, y: int, start: Optional[Tuple[int, int]] = None, duration_ms: Optional[float] = None,
                aim: Optional[Callable[[], Optional[Tuple[int, int]]]] = None) -> List[Tuple[int, int]]:
        """aim：路上问一声要去的地方现在在哪，挪了就边走边改过去；None 是没了，停在半路。"""
        if not self.config.enabled:
            return []
        target = (int(x), int(y))
        with self._lock:
            origin = start if start is not None else (self.position or target)
            if duration_ms is not None:
                ms = max(0.0, float(duration_ms))
            else:
                ms = self.takes(*target, start=origin)
            pts = bezier_glide(origin, target, ms, fps=self.config.fps)
        step_s = (ms / 1000.0 / len(pts)) if (ms > 0 and len(pts) > 1) else 0.0
        if self._sleep is time.sleep and step_s > 0:
            t0 = time.perf_counter()
            duration = ms / 1000.0
            while True:
                elapsed = time.perf_counter() - t0
                if elapsed >= duration:
                    break
                idx = min(len(pts) - 1, int(elapsed / duration * (len(pts) - 1)))
                if aim is not None:
                    to = aim()
                    if to is None:
                        with self._lock:
                            self.position = pts[idx]
                        return pts[:idx + 1]
                    if to != target:
                        k = idx / (len(pts) - 1)      # 剩下的路匀着弯过去，不在半空里跳一下
                        dx, dy = to[0] - target[0], to[1] - target[1]
                        pts = pts[:idx + 1] + [(round(px + dx * (i / (len(pts) - 1) - k) / max(1e-6, 1 - k)), round(py + dy * (i / (len(pts) - 1) - k) / max(1e-6, 1 - k)))
                                               for i, (px, py) in enumerate(pts) if i > idx]
                        target = to
                self._at = pts[idx]
                self._overlay.move(*pts[idx])
                next_t = min(t0 + duration, t0 + (idx + 1) * duration / (len(pts) - 1))
                time.sleep(min(0.012, max(0.001, next_t - time.perf_counter())))
            self._overlay.move(*pts[-1])
        else:
            for idx, (px, py) in enumerate(pts):
                self._overlay.move(px, py)
                if step_s > 0 and idx < len(pts) - 1:
                    self._sleep(step_s)
        with self._lock:
            self.position = self._at = target
            self._record("move", x=target[0], y=target[1], steps=len(pts))
        return pts

    _at: Optional[Tuple[int, int]] = None      # 画出来的光标这会儿在哪；还没动过是 None

    def in_the_way(self) -> Tuple[Tuple[int, int, int, int], ...]:
        """画出来的光标在截图里挡着哪一块。Windows、Mac 上它截不进去，挡不着；Linux 上截得到。"""
        at = self._at
        return ((at[0] - 24, at[1] - 24, at[0] + 40, at[1] + 40),) if at is not None and isinstance(self._overlay, LinuxX11CursorOverlay) else ()

    def pulse(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        if not self.config.enabled:
            return
        ring = "double" if count >= 2 else (button if button in BUTTON_RING_RGB else "left")
        with self._lock:
            self.position = (int(x), int(y))
            self._record("click", x=int(x), y=int(y), ring=ring)
        self._overlay.pulse(int(x), int(y), kind=ring, ripple_ms=self.config.ripple_ms)

    def click_at(self, x: int, y: int, button: str = "left", count: int = 1,
                 start: Optional[Tuple[int, int]] = None) -> None:
        if not self.config.enabled:
            return
        self.move_to(x, y, start=start)
        self.pulse(x, y, button=button, count=count)

    def drag_to(self, x1: int, y1: int, x2: int, y2: int, start: Optional[Tuple[int, int]] = None) -> None:
        if not self.config.enabled:
            return
        self.move_to(x1, y1, start=start)
        self.pulse(x1, y1, button="left", count=1)
        self.move_to(x2, y2, start=(x1, y1))

    def demo(self, cx: int = 640, cy: int = 420) -> dict:
        """纯视觉演示虚拟鼠标平滑滑行与点击光环（绝不注入真实点击）。"""
        pts = [(cx - 140, cy - 60), (cx + 120, cy - 40), (cx, cy + 70)]
        for idx, (px, py) in enumerate(pts):
            self.move_to(px, py, duration_ms=max(120.0, self.config.motion_ms))
            self.pulse(px, py, button="double" if idx == 2 else "left", count=2 if idx == 2 else 1)
            self._sleep(0.04)
        return {"ok": True, "points": pts, "status": self.status()}

    def hide(self) -> None:
        self._overlay.hide()

    def close(self) -> None:
        self._overlay.close()

    def status(self) -> dict:
        return {
            **self.config.to_dict(),
            "native_overlay": bool(self._overlay.native),
            "overlay_backend": type(self._overlay).__name__,
            "position": list(self.position) if self.position else None,
            "events": len(self.events),
            "dpi_scale": float(getattr(self._overlay, "dpi_scale", 1.0) or 1.0),
        }


if __name__ == "__main__":
    import argparse as _ap
    _p = _ap.ArgumentParser()
    _p.add_argument("--macos-overlay", action="store_true")
    _p.add_argument("--theme", default="cyan")
    _p.add_argument("--idle-hide", type=float, default=2.5)
    _a = _p.parse_args()
    if _a.macos_overlay:
        sys.exit(_run_macos_overlay_main(theme=_a.theme, idle_hide_s=_a.idle_hide))
