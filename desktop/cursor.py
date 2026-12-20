"""独立虚拟鼠标光标与点击视觉反馈引擎（100% 原创纯标准库 + NumPy，跨平台安全导入）。

设计目标：
1. 像真实独立虚拟指针一样平滑滑行到目标（二次贝塞尔轻弧 + cubic ease-out，默认 ~110ms，0ms 即瞬移）；
2. 点击 / 双击 / 右键 / 拖拽时绘制柔和涟漪光环（异步动画，绝不阻塞点击执行）；
3. Windows 下通过纯 ctypes 分层透明穿透窗口（WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST |
   WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE + UpdateLayeredWindow）渲染：
   - 永不抢焦点、100% 鼠标穿透、不进任务栏和 Alt+Tab；
   - 开启 WDA_EXCLUDEFROMCAPTURE（0x11），用户肉眼清晰可见，但截屏（BitBlt）给视觉大模型时完全隐身，绝不污染画面；
   - 空闲自动淡出隐藏（默认 2.5s）。
4. macOS / Linux 及离线测试环境自动降级为无头记录器（保留轨迹与事件历史，随时可扩展原生浮层）。
"""
from __future__ import annotations

import ctypes
import math
import os
import queue
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

IS_WINDOWS = sys.platform == "win32"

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
    motion_ms: float = 110.0       # 滑行时长（毫秒），0=瞬移
    ripple_ms: float = 240.0       # 点击涟漪时长（毫秒，异步播放不阻塞点击）
    idle_hide_s: float = 2.5       # 静止多久自动淡出隐藏
    fps: int = 60
    preview_dry_run: bool = False  # dry-run 预览模式下是否也展示虚拟光标

    @classmethod
    def from_env(cls, **overrides) -> "CursorConfig":
        theme = (os.environ.get("AV_VIRTUAL_CURSOR_THEME") or "cyan").strip().lower()
        if theme not in THEMES:
            theme = "cyan"
        cfg = cls(
            enabled=_env_bool("AV_VIRTUAL_CURSOR", True),
            theme=theme,
            motion_ms=_env_float("AV_VIRTUAL_CURSOR_MS", 110.0, 0.0, 1200.0),
            ripple_ms=_env_float("AV_VIRTUAL_CURSOR_RIPPLE_MS", 240.0, 0.0, 1500.0),
            idle_hide_s=_env_float("AV_VIRTUAL_CURSOR_HIDE_S", 2.5, 0.2, 60.0),
        )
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
            "ripple_ms": self.ripple_ms,
            "idle_hide_s": self.idle_hide_s,
            "fps": self.fps,
            "preview_dry_run": self.preview_dry_run,
        }


# ---------------------------------------------------------------- 轨迹与矢量光栅化

def bezier_glide(
    start: Tuple[int, int],
    end: Tuple[int, int],
    duration_ms: float,
    fps: int = 60,
) -> List[Tuple[int, int]]:
    """生成带轻微自然弧线的二次贝塞尔平滑轨迹（cubic ease-out），不含起点、必含终点。"""
    sx, sy = int(start[0]), int(start[1])
    ex, ey = int(end[0]), int(end[1])
    if duration_ms <= 0 or (sx, sy) == (ex, ey):
        return [(ex, ey)]
    dx, dy = ex - sx, ey - sy
    dist = math.hypot(dx, dy)
    steps = max(2, min(48, int(round(duration_ms * max(15, fps) / 1000.0))))
    # 轻微垂直弧偏：让虚拟鼠标看起来像有惯性的独立指针，又绝不绕远路
    bend = min(26.0, dist * 0.075)
    nx, ny = (-dy / dist, dx / dist) if dist > 1e-3 else (0.0, 0.0)
    cx = (sx + ex) * 0.5 + nx * bend
    cy = (sy + ey) * 0.5 + ny * bend
    pts: List[Tuple[int, int]] = []
    for i in range(1, steps + 1):
        u = i / steps
        t = 1.0 - (1.0 - u) ** 3  # cubic ease-out：启动干脆、落点稳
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


_GRID_CACHE: Dict[Tuple[int, int, int, int], Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}


def _base_geometry(w: int = CANVAS_W, h: int = CANVAS_H, hx: int = HOTSPOT_X, hy: int = HOTSPOT_Y):
    key = (w, h, hx, hy)
    hit = _GRID_CACHE.get(key)
    if hit is not None:
        return hit
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # 尖端位于 (hx, hy) 的 AI 虚拟箭头多边形
    poly = [
        (hx, hy),
        (hx, hy + 23.0),
        (hx + 6.0, hy + 18.0),
        (hx + 10.5, hy + 26.5),
        (hx + 14.0, hy + 24.8),
        (hx + 9.6, hy + 16.2),
        (hx + 17.5, hy + 16.0),
    ]
    inside = _point_in_poly_mask(xx, yy, poly)
    edge_d = _dist_to_poly_edges(xx, yy, poly)
    # 带 1.5px 偏移的柔和投影
    sh_poly = [(x + 1.5, y + 2.0) for x, y in poly]
    sh_inside = _point_in_poly_mask(xx, yy, sh_poly)
    sh_d = np.where(sh_inside, 0.0, _dist_to_poly_edges(xx, yy, sh_poly))
    rad = np.hypot(xx - hx, yy - hy)
    val = (inside, edge_d, sh_d, rad, np.hypot(xx - (hx + 22.0), yy - (hy + 22.0)))
    _GRID_CACHE[key] = val
    return val


def render_cursor_bgra(
    theme: str = "cyan",
    ripple_progress: float = 0.0,
    ripple_kind: str = "left",
    alpha: float = 1.0,
    w: int = CANVAS_W,
    h: int = CANVAS_H,
    hx: int = HOTSPOT_X,
    hy: int = HOTSPOT_Y,
) -> np.ndarray:
    """渲染预乘 Alpha 的 32-bit BGRA 光标与点击涟漪画布（供 Win32 UpdateLayeredWindow 直接使用）。"""
    fill_rgb, glow_rgb = THEMES.get(theme, THEMES["cyan"])
    ring_rgb = BUTTON_RING_RGB.get(ripple_kind, glow_rgb)
    inside, edge_d, sh_d, rad, dot_d = _base_geometry(w, h, hx, hy)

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
        r1 = 5.0 + p * 34.0
        ring1 = np.clip(1.0 - np.abs(rad - r1) / 2.4, 0.0, 1.0) * (0.85 * fade)
        blend(ring_rgb, ring1)
        # 中心柔和闪光
        core = np.clip(1.0 - rad / (10.0 + p * 12.0), 0.0, 1.0) * (0.28 * fade)
        blend(ring_rgb, core)
        if ripple_kind == "double" and p > 0.18:
            p2 = (p - 0.18) / 0.82
            fade2 = (1.0 - p2) ** 1.3
            r2 = 4.0 + p2 * 26.0
            ring2 = np.clip(1.0 - np.abs(rad - r2) / 2.0, 0.0, 1.0) * (0.8 * fade2)
            blend(fill_rgb, ring2)

    # 2) 指针周围轻晕 + 阴影
    halo = np.clip(1.0 - rad / 18.0, 0.0, 1.0) * 0.22
    blend(glow_rgb, halo)
    shadow = np.clip(1.0 - sh_d / 3.5, 0.0, 1.0) * 0.35
    blend((10, 14, 22), shadow)

    # 3) 深色外描边 + 主题亮色指针 + 白色高光内芯
    stroke = np.where(inside, 1.0, np.clip(1.9 - edge_d, 0.0, 1.0))
    blend((15, 23, 42), stroke * 0.96)
    fill_mask = np.where(inside, np.clip((edge_d - 0.4) / 1.0, 0.25, 1.0), 0.0)
    blend(fill_rgb, fill_mask)
    inner_hi = np.where(inside & (edge_d > 2.2), 0.35, 0.0)
    blend((255, 255, 255), inner_hi)

    # 4) 右下角极简 AI 脉冲徽章圆点（让用户一眼分清这是 AI 虚拟鼠标）
    badge_ring = np.clip(5.2 - dot_d, 0.0, 1.0) * 0.92
    blend((15, 23, 42), badge_ring)
    badge_core = np.clip(3.6 - dot_d, 0.0, 1.0) * 0.98
    blend(fill_rgb, badge_core)

    # 统一乘以淡入淡出 alpha，并转成 Win32 UpdateLayeredWindow 所需的预乘 BGRA uint8
    total_a = np.clip(out[..., 3] * float(alpha), 0.0, 1.0)
    bgra = np.empty((h, w, 4), dtype=np.uint8)
    bgra[..., 0] = np.clip(out[..., 2] * total_a * 255.0, 0, 255).astype(np.uint8)
    bgra[..., 1] = np.clip(out[..., 1] * total_a * 255.0, 0, 255).astype(np.uint8)
    bgra[..., 2] = np.clip(out[..., 0] * total_a * 255.0, 0, 255).astype(np.uint8)
    bgra[..., 3] = np.clip(total_a * 255.0, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(bgra)


# ---------------------------------------------------------------- Win32 原生透明穿透浮层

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

    def __init__(self, theme: str = "cyan", idle_hide_s: float = 2.5):
        self.theme = theme
        self.idle_hide_s = idle_hide_s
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

    def _run(self) -> None:
        if not IS_WINDOWS:
            self._ready.set()
            return
        try:
            u = ctypes.WinDLL("user32", use_last_error=True)
            g = ctypes.WinDLL("gdi32", use_last_error=True)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            vp = ctypes.c_void_p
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

            hinst = k.GetModuleHandleW(None)
            cls_name = f"AgentVoiceVirtualCursor_{id(self)}"
            wndproc = _WNDPROC(lambda hwnd, msg, wp, lp: u.DefWindowProcW(hwnd, msg, wp, lp))
            wc = _WNDCLASSEXW(
                cbSize=ctypes.sizeof(_WNDCLASSEXW),
                lpfnWndProc=wndproc,
                hInstance=hinst,
                lpszClassName=cls_name,
            )
            u.RegisterClassExW(ctypes.byref(wc))
            ex = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
            hwnd = u.CreateWindowExW(ex, cls_name, "AgentVoiceCursor", _WS_POPUP,
                                     -CANVAS_W, -CANVAS_H, CANVAS_W, CANVAS_H, None, None, hinst, None)
            if not hwnd:
                self._ready.set()
                return
            # 截屏隐身：用户肉眼可见，但 BitBlt 截屏给视觉模型时绝不出现虚拟光标
            u.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)

            hdc_screen = u.GetDC(None)
            hdc_mem = g.CreateCompatibleDC(hdc_screen)
            bi = _BITMAPINFO()
            bi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bi.bmiHeader.biWidth = CANVAS_W
            bi.bmiHeader.biHeight = -CANVAS_H  # 自上而下
            bi.bmiHeader.biPlanes = 1
            bi.bmiHeader.biBitCount = 32
            bits = ctypes.c_void_p()
            hbmp = g.CreateDIBSection(hdc_screen, ctypes.byref(bi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            old_bmp = g.SelectObject(hdc_mem, hbmp)
            u.ReleaseDC(None, hdc_screen)
            buf_view = np.ctypeslib.as_array((ctypes.c_ubyte * (CANVAS_W * CANVAS_H * 4)).from_address(bits.value))
            buf_view = buf_view.reshape(CANVAS_H, CANVAS_W, 4)

            self._ok = True
            self._ready.set()
        except Exception:
            self._ready.set()
            return

        visible = False
        cx, cy = 0, 0
        theme = self.theme
        ripple_start = 0.0
        ripple_dur = 0.0
        ripple_kind = "left"
        last_active = 0.0
        blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
        size = _SIZE(CANVAS_W, CANVAS_H)
        src_pt = _POINT(0, 0)

        def paint(px: int, py: int, r_prog: float = 0.0, alpha: float = 1.0):
            nonlocal visible
            bgra = render_cursor_bgra(theme=theme, ripple_progress=r_prog, ripple_kind=ripple_kind, alpha=alpha)
            buf_view[...] = bgra
            dst = _POINT(int(px - HOTSPOT_X), int(py - HOTSPOT_Y))
            if not visible:
                u.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
                visible = True
            u.UpdateLayeredWindow(hwnd, None, ctypes.byref(dst), ctypes.byref(size), hdc_mem,
                                  ctypes.byref(src_pt), 0, ctypes.byref(blend), _ULW_ALPHA)

        def do_hide():
            nonlocal visible
            if visible:
                u.ShowWindow(hwnd, _SW_HIDE)
                visible = False

        try:
            while True:
                now = time.monotonic()
                animating = (ripple_dur > 0.0 and (now - ripple_start) < ripple_dur)
                fading = (visible and last_active > 0.0 and (now - last_active) >= self.idle_hide_s)
                timeout = 0.016 if (animating or fading) else (0.15 if visible else 0.5)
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
        if overlay is not None:
            self._overlay = overlay
        elif native and IS_WINDOWS and self.config.enabled:
            self._overlay = Win32CursorOverlay(theme=self.config.theme, idle_hide_s=self.config.idle_hide_s)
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
    ) -> dict:
        with self._lock:
            if enabled is not None:
                self.config.enabled = bool(enabled)
                if not self.config.enabled:
                    self._overlay.hide()
                elif not self._overlay.native and IS_WINDOWS and isinstance(self._overlay, _OverlayBase):
                    pass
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

    def move_to(self, x: int, y: int, start: Optional[Tuple[int, int]] = None, duration_ms: Optional[float] = None) -> List[Tuple[int, int]]:
        if not self.config.enabled:
            return []
        target = (int(x), int(y))
        with self._lock:
            origin = start if start is not None else (self.position or target)
            ms = self.config.motion_ms if duration_ms is None else max(0.0, float(duration_ms))
            pts = bezier_glide(origin, target, ms, fps=self.config.fps)
        step_s = (ms / 1000.0 / len(pts)) if (ms > 0 and len(pts) > 1) else 0.0
        for idx, (px, py) in enumerate(pts):
            self._overlay.move(px, py)
            if step_s > 0 and idx < len(pts) - 1:
                self._sleep(step_s)
        with self._lock:
            self.position = target
            self._record("move", x=target[0], y=target[1], steps=len(pts))
        return pts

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
            self._sleep(0.18)
        return {"ok": True, "points": pts, "status": self.status()}

    def hide(self) -> None:
        self._overlay.hide()

    def close(self) -> None:
        self._overlay.close()

    def status(self) -> dict:
        return {
            **self.config.to_dict(),
            "native_overlay": bool(self._overlay.native),
            "position": list(self.position) if self.position else None,
            "events": len(self.events),
        }
