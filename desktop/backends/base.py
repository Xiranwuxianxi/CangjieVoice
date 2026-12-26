"""后端抽象 DesktopBackend + 纯标准库/numpy 的图像编解码（不依赖 Pillow）。"""
from __future__ import annotations

import abc
import importlib
import io
import os
import re
import shutil
import struct
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import numpy as np

from ..protocol import ActionCommand, ActionResult, ElementTable, ExecutionMode, Platform, ScreenFrame

PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- 图像编解码

def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png_rgb(pixels, width: Optional[int] = None, height: Optional[int] = None, level: int = 3) -> bytes:
    """RGB 像素 → PNG（8 bit truecolor，每行 filter 0）。pixels 可以是 H×W×3 数组或按行排列的 RGB 字节。"""
    if isinstance(pixels, (bytes, bytearray, memoryview)):
        if width is None or height is None:
            raise ValueError("字节输入需要给出 width/height")
        arr = np.frombuffer(bytes(pixels), dtype=np.uint8)
        if arr.size != width * height * 3:
            raise ValueError("像素字节数与尺寸不符")
        arr = arr.reshape(height, width, 3)
    else:
        arr = np.ascontiguousarray(np.asarray(pixels, dtype=np.uint8)[..., :3])
        if arr.ndim != 3 or arr.shape[2] != 3:
            raise ValueError("需要 H×W×3 的 RGB 数组")
        height, width = arr.shape[:2]
    rows = np.concatenate([np.zeros((height, 1), dtype=np.uint8), arr.reshape(height, width * 3)], axis=1)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(rows.tobytes(), level)) + _chunk(b"IEND", b"")


def jpeg_encoder_name() -> Optional[str]:
    """当前可用的 JPEG 编码器："pillow" / "gdiplus" / "imageio" / None（只能用 PNG）。不引入新依赖：Pillow 有就用，
    Windows 上用系统自带的 GDI+（ctypes），macOS 上用系统自带的 ImageIO，都没有时返回 None，调用方回退 PNG。"""
    global _JPEG_ENCODER
    if _JPEG_ENCODER is None:
        name = ""
        try:
            importlib.import_module("PIL.Image")  # 可选：装了 Pillow 才用，不是依赖
            name = "pillow"
        except Exception:
            import sys
            if sys.platform == "win32":
                try:
                    from .wincom import gdiplus
                    gdiplus()
                    name = "gdiplus"
                except Exception:
                    name = ""
            elif sys.platform == "darwin":
                try:
                    from . import macnative  # noqa: F401
                    name = "imageio"
                except Exception:
                    name = ""
        _JPEG_ENCODER = name
    return _JPEG_ENCODER or None


_JPEG_ENCODER: Optional[str] = None


def rounded(pts, each: int = 12) -> List[Tuple[float, float]]:
    """过这几个点的圆滑弯线（向心 Catmull-Rom：每个点都经过，不打圈、不冲过头）。"""
    p = [np.asarray(q, float) for i, q in enumerate(pts) if i == 0 or tuple(q) != tuple(pts[i - 1])]
    if len(p) < 3:
        return [tuple(q) for q in p]
    p = [2 * p[0] - p[1], *p, 2 * p[-1] - p[-2]]
    out: List[Tuple[float, float]] = [tuple(p[1])]
    for a, b, c, d in zip(p, p[1:], p[2:], p[3:]):
        t1 = float(np.hypot(*(b - a))) ** 0.5
        t2 = t1 + float(np.hypot(*(c - b))) ** 0.5
        t3 = t2 + float(np.hypot(*(d - c))) ** 0.5
        for i in range(1, each + 1):
            t = t1 + (t2 - t1) * i / each
            u, v, w = a + (b - a) * t / t1, b + (c - b) * (t - t1) / (t2 - t1), c + (d - c) * (t - t2) / (t3 - t2)
            m, n = u + (v - u) * t / t2, v + (w - v) * (t - t1) / (t3 - t1)
            out.append(tuple(m + (n - m) * (t - t1) / (t2 - t1)))
    return out


def stroke(cmd, gap: float = 16.0, most: int = 260) -> List[Tuple[float, float]]:
    """一笔画过去要经过的点（不含起点）：每段按长短匀开，拐点一个不漏。"""
    pts = list(cmd.path) or [(cmd.x, cmd.y), (cmd.x2, cmd.y2)]
    if cmd.direction == "curve" and len(pts) > 2:
        pts = rounded(pts)
    legs = [(a, b, float(np.hypot(b[0] - a[0], b[1] - a[1]))) for a, b in zip(pts, pts[1:])]
    gap = max(gap, sum(d for *_, d in legs) / most)
    out: List[Tuple[float, float]] = []
    for a, b, d in legs:
        n = max(3, int(np.ceil(d / gap)))
        out += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(1, n + 1)]
    return out


def way(cmd, pts) -> Iterator[Tuple[float, float]]:
    """按着往前走：照 pts 走，路上看着要放的地方，它挪了就跟着改（cmd.steer）。走完以后 cmd.x2、y2 是真正松手的地方。"""
    return iter(pts) if cmd.steer is None else cmd.steer.along(cmd, pts)


def rest(cmd, s: float) -> None:
    """到了停一下再松手；路上看着的，到了以后看的那一眼也算在里头。"""
    time.sleep(s if cmd.steer is None else max(0.0, s - cmd.steer.rested))


def encode_jpeg_rgb(pixels, quality: int = 80) -> Optional[bytes]:
    """H×W×3 RGB → JPEG；没有可用编码器或编码失败时返回 None（调用方回退 PNG），绝不抛错。"""
    enc = jpeg_encoder_name()
    if not enc:
        return None
    arr = np.ascontiguousarray(np.asarray(pixels, dtype=np.uint8)[..., :3])
    quality = int(min(100, max(1, quality)))
    try:
        if enc == "pillow":
            image = importlib.import_module("PIL.Image")
            buf = io.BytesIO()
            image.fromarray(arr, "RGB").save(buf, "JPEG", quality=quality)
            return buf.getvalue()
        if enc == "imageio":
            from . import macnative
            return macnative.encode_jpeg(arr, quality)
        from .wincom import gdiplus
        return gdiplus().encode_jpeg(arr, quality)
    except Exception:
        return None


def _paeth_row(raw: np.ndarray, prev: np.ndarray, bpp: int) -> np.ndarray:
    out = np.empty_like(raw)
    r, p = raw.tolist(), prev.tolist()
    o = [0] * len(r)
    for i in range(len(r)):
        a = o[i - bpp] if i >= bpp else 0
        b = p[i]
        c = p[i - bpp] if i >= bpp else 0
        pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
        pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
        o[i] = (r[i] + pred) & 0xFF
    out[:] = o
    return out


def decode_png_rgb(data: bytes) -> np.ndarray:
    """PNG → H×W×3 RGB（支持 8 bit 灰度/RGB/RGBA/灰度+alpha、五种行滤波，不支持隔行扫描与调色板）。"""
    if not data.startswith(PNG_SIG):
        raise ValueError("不是 PNG")
    pos, idat, hdr = 8, [], None
    while pos < len(data):
        n, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if tag == b"IHDR":
            hdr = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
        pos += 12 + n
    if hdr is None:
        raise ValueError("缺少 IHDR")
    w, h, depth, ctype, _, _, interlace = hdr
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or channels is None or interlace:
        raise ValueError("仅支持 8 bit 非隔行、非调色板 PNG")
    raw = zlib.decompress(b"".join(idat))
    stride = w * channels
    buf = np.frombuffer(raw, dtype=np.uint8).reshape(h, stride + 1)
    img = np.zeros((h, stride), dtype=np.uint8)
    prev = np.zeros(stride, dtype=np.uint8)
    for y in range(h):
        f, line = buf[y, 0], buf[y, 1:]
        if f == 0:
            cur = line.copy()
        elif f == 2:
            cur = ((line.astype(np.uint16) + prev) & 0xFF).astype(np.uint8)
        elif f in (1, 3):
            cur = np.empty(stride, dtype=np.uint8)
            lst, pv = line.tolist(), prev.tolist()
            o = [0] * stride
            for i in range(stride):
                a = o[i - channels] if i >= channels else 0
                o[i] = (lst[i] + (a if f == 1 else (a + pv[i]) // 2)) & 0xFF
            cur[:] = o
        elif f == 4:
            cur = _paeth_row(line, prev, channels)
        else:
            raise ValueError(f"未知 PNG 行滤波 {f}")
        img[y] = cur
        prev = cur
    img = img.reshape(h, w, channels)
    if channels in (1, 2):
        return np.repeat(img[..., :1], 3, axis=2)
    return img[..., :3].copy()


def decode_bmp_rgb(data: bytes) -> np.ndarray:
    """未压缩 24/32 bit BMP → RGB（macOS screencapture -t bmp）。"""
    if data[:2] != b"BM":
        raise ValueError("不是 BMP")
    off = struct.unpack("<I", data[10:14])[0]
    w, h = struct.unpack("<ii", data[18:26])
    bpp, comp = struct.unpack("<HI", data[28:34])
    if bpp not in (24, 32) or comp not in (0, 3):
        raise ValueError("仅支持未压缩 24/32 bit BMP")
    bypp = bpp // 8
    stride = (w * bypp + 3) & ~3
    rows = np.frombuffer(data, dtype=np.uint8, count=stride * abs(h), offset=off).reshape(abs(h), stride)
    img = rows[:, :w * bypp].reshape(abs(h), w, bypp)[..., 2::-1]  # BGR(A) → RGB
    return np.ascontiguousarray(img[::-1] if h > 0 else img)


def decode_ppm_rgb(data: bytes) -> np.ndarray:
    """二进制 PPM（P6, maxval 255）→ RGB（grim -t ppm / ImageMagick ppm:-）。"""
    fields, pos = [], 0
    while len(fields) < 4:
        while data[pos:pos + 1].isspace():
            pos += 1
        if data[pos:pos + 1] == b"#":
            pos = data.index(b"\n", pos) + 1
            continue
        end = pos
        while not data[end:end + 1].isspace():
            end += 1
        fields.append(data[pos:end])
        pos = end
    if fields[0] != b"P6" or int(fields[3]) != 255:
        raise ValueError("仅支持 P6/255 PPM")
    w, h = int(fields[1]), int(fields[2])
    pos += 1
    return np.frombuffer(data, dtype=np.uint8, count=w * h * 3, offset=pos).reshape(h, w, 3).copy()


def decode_image(data: bytes) -> np.ndarray:
    if data.startswith(PNG_SIG):
        return decode_png_rgb(data)
    if data[:2] == b"BM":
        return decode_bmp_rgb(data)
    if data[:2] == b"P6":
        return decode_ppm_rgb(data)
    raise ValueError("无法识别的截图格式")


def which(name: str) -> Optional[str]:
    return shutil.which(name)


# ---------------------------------------------------------------- 给视觉模型的截图：降采样 + Set-of-Mark 编号标注

OBSERVE_MAX_SIDE = 1280   # desktop_observe(image=true) 默认长边上限：2560 宽屏像素量缩到 1/4，编码与视觉模型首字都更快


def _block_mean(px: np.ndarray, f: int) -> np.ndarray:
    """每 f×f 个点取平均。横着分几条同时算，每条里先竖着加再横着加，中间结果留在 CPU 缓存里。"""
    th, tw = px.shape[0] // f, px.shape[1] // f
    out = np.empty((th, tw, 3), np.uint8)
    kind = np.uint16 if f <= 16 else np.uint32

    def part(lo: int, hi: int) -> None:
        for i in range(lo, hi, 16):
            j = min(i + 16, hi)
            rows = px[i * f:j * f:f].astype(kind)
            for k in range(1, f):
                rows += px[i * f + k:j * f:f]
            acc = rows[:, ::f].copy()
            for k in range(1, f):
                acc += rows[:, k::f]
            acc //= f * f
            out[i:j] = acc

    if th < 200:
        part(0, th)
    else:
        cut = [th * k // 3 for k in range(4)]
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(part, cut[:-1], cut[1:]))
    return out


def downscale_rgb(pixels, max_side: int = OBSERVE_MAX_SIDE) -> Tuple[np.ndarray, float]:
    """长边等比缩到 ≤ max_side → (新数组, 缩放比例)。永远返回独立副本，调用方可放心在上面画标注（原帧不受污染）。

    整数倍（≥2）先做块均值抗锯齿；剩余非整数倍用 2×2 邻域均值采样（比纯最近邻少锯齿，小字更清楚）。纯 numpy。"""
    px = np.asarray(pixels, dtype=np.uint8)[..., :3]
    h, w = px.shape[:2]
    max_side = max(16, int(max_side))
    if max(h, w) <= max_side:
        return np.array(px, dtype=np.uint8, copy=True), 1.0
    scale = max_side / float(max(h, w))
    th, tw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
    f = int(max(h, w) // max_side)
    src = px
    if f >= 2:
        hh, ww = (h // f) * f, (w // f) * f
        src = _block_mean(px[:hh, :ww], f)
    sh, sw = src.shape[:2]
    if (sh, sw) == (th, tw):
        return np.ascontiguousarray(src), tw / float(w)
    r0 = np.minimum((np.arange(th) * sh / th).astype(np.intp), sh - 1)
    c0 = np.minimum((np.arange(tw) * sw / tw).astype(np.intp), sw - 1)
    r1, c1 = np.minimum(r0 + 1, sh - 1), np.minimum(c0 + 1, sw - 1)
    out = np.empty((th, tw, 3), np.uint8)

    def part(lo: int, hi: int) -> None:
        for i in range(lo, hi, 16):  # 先加上下两行、再加左右两列，一次 16 行（留在 CPU 缓存里）：结果逐像素相同，约快 3 倍
            j = min(i + 16, hi)
            rows = src[r0[i:j]].astype(np.uint16)
            rows += src[r1[i:j]]
            acc = np.take(rows, c0, axis=1)
            acc += np.take(rows, c1, axis=1)
            acc >>= 2
            out[i:j] = acc

    if th < 400:
        part(0, th)
    else:
        cut = [th * k // 3 for k in range(4)]
        with ThreadPoolExecutor(3) as pool:  # 大图分三条同时缩，再快约一倍
            list(pool.map(part, cut[:-1], cut[1:]))
    return out, tw / float(w)


# 5×7 点阵：# 与 0–9（SoM 角标只需要这 11 个字符）
_GLYPHS = {
    "#": ("01010", "11111", "01010", "01010", "11111", "01010", "00000"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
}
_GLYPH_MASKS = {ch: np.array([[c == "1" for c in row] for row in rows], dtype=bool) for ch, rows in _GLYPHS.items()}
# 高对比度标注色（在浅色 / 深色界面上都醒目），按元素编号轮换
SOM_COLORS = ((255, 0, 128), (0, 160, 255), (255, 140, 0), (0, 190, 90), (150, 70, 255), (230, 30, 30))
SOM_MAX_MARKS = 160  # ≥ 元素表上限（UIA 120 + 敏感控件），保证表里的每个 #N 在截图上都有框


def _text_mask(text: str, scale: int) -> np.ndarray:
    masks = [_GLYPH_MASKS[ch] for ch in text if ch in _GLYPH_MASKS]
    if not masks:
        return np.zeros((7 * scale, 1), dtype=bool)
    gap = np.zeros((7, 1), dtype=bool)
    parts = []
    for i, m in enumerate(masks):
        if i:
            parts.append(gap)
        parts.append(m)
    row = np.concatenate(parts, axis=1)
    return row.repeat(scale, axis=0).repeat(scale, axis=1)


def _overlaps(box, boxes: np.ndarray) -> np.ndarray:
    """一个框和许多框（N×4）各自重叠多少面积。一次算完，比逐个比快一个数量级。"""
    ix = np.minimum(box[2], boxes[:, 2]) - np.maximum(box[0], boxes[:, 0])
    iy = np.minimum(box[3], boxes[:, 3]) - np.maximum(box[1], boxes[:, 1])
    return np.where((ix > 0) & (iy > 0), ix * iy, 0)


SOM_DEDUP_IOU = 0.85


def annotate_som(img: np.ndarray, elements, scale: float = 1.0, max_marks: int = SOM_MAX_MARKS,
                 border: int = 2) -> list:
    """在（已降采样的）RGB 副本上就地画 Set-of-Mark：每个元素一个高对比度边框 + 编号角标（只画数字，对应 #N）。

    elements 是 ElementTable（bounds 为原始屏幕像素），scale 是屏幕像素→图像像素的比例。返回实际标注的
    [{"id", "box": [x, y, w, h]（图上像素）}]。纯 numpy，绝不修改传入的原始截图帧。

    为了让模型看清、点准（实测侧栏/列表/竖排标签页里编号互相压住、盖住文字）：
    - 几乎同一块区域的元素只标一个（IoU ≥ 0.85，先出现的优先）；
    - 已经把 ≥2 个其他标注框整个包住的容器不标（点它等于点空白，里面的子控件各自有编号）；
    - 角标在“框外左上 / 框内左上 / 框外左侧 / 框外右上 / 框外下方 / 框内右上”里挑：绝不压住别的角标，
      尽量不盖住其他控件（父容器除外）；先画全部边框再画角标，角标永远完整可读。"""
    if img is None or img.ndim != 3:
        return []
    H, W = img.shape[:2]
    glyph_scale = 2 if max(H, W) >= 900 else 1
    cap = max(0, int(max_marks))
    cand = []
    kept = np.zeros((cap, 4), np.int64)
    for e in elements:
        if len(cand) >= cap:
            break
        if not getattr(e, "enabled", True):
            continue
        x, y, w, h = e.bounds
        x0 = max(0, min(W - 1, int(round(x * scale))))
        y0 = max(0, min(H - 1, int(round(y * scale))))
        x1 = max(0, min(W - 1, int(round((x + w) * scale)) - 1))
        y1 = max(0, min(H - 1, int(round((y + h) * scale)) - 1))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        box = (x0, y0, x1 + 1, y1 + 1)
        area = (box[2] - box[0]) * (box[3] - box[1])
        others = kept[:len(cand)]
        inter = _overlaps(box, others)
        union = area + (others[:, 2] - others[:, 0]) * (others[:, 3] - others[:, 1]) - inter
        if not (inter >= SOM_DEDUP_IOU * union).any():
            kept[len(cand)] = box
            cand.append((e, box))
    boxes = kept[:len(cand)]
    chosen = []
    for i, (e, box) in enumerate(cand):
        if getattr(e, "role", "") not in ("edit", "combobox"):
            inside = int(((boxes[:, 0] >= box[0] - 2) & (boxes[:, 1] >= box[1] - 2)
                          & (boxes[:, 2] <= box[2] + 2) & (boxes[:, 3] <= box[3] + 2)).sum()) - 1  # 减去它自己
            if inside >= 2:
                continue
        chosen.append((e, box))
    sel_boxes = np.array([b for _e, b in chosen], np.int64).reshape(-1, 4)
    # 1) 边框
    for e, (x0, y0, x2, y2) in chosen:
        color = np.array(SOM_COLORS[e.id % len(SOM_COLORS)], dtype=np.uint8)
        x1, y1 = x2 - 1, y2 - 1
        b = max(1, min(int(border) if glyph_scale > 1 else 1, (x1 - x0) // 2, (y1 - y0) // 2))
        img[y0:y0 + b, x0:x1 + 1] = color
        img[y1 - b + 1:y1 + 1, x0:x1 + 1] = color
        img[y0:y1 + 1, x0:x0 + b] = color
        img[y0:y1 + 1, x1 - b + 1:x1 + 1] = color
    # 2) 角标
    placed = []
    marks = []
    pad = glyph_scale
    for e, box in chosen:
        x0, y0, x2, y2 = box
        mask = _text_mask(str(e.id), glyph_scale)
        mh, mw = mask.shape
        lw, lh = mw + 2 * pad, mh + 2 * pad
        if lw > W or lh > H:
            continue
        own_area = lw * lh
        options = (
            (x0, y0 - lh, 0), (x0, y0, own_area // 3), (x0 - lw, y0, 0),
            (x2 - lw, y0 - lh, 0), (x0, y2, 0), (x2 - lw, y0, own_area // 3),
        )
        # 自己和父容器不算遮挡
        others = sel_boxes[~((box[0] >= sel_boxes[:, 0] - 2) & (box[1] >= sel_boxes[:, 1] - 2)
                             & (box[2] <= sel_boxes[:, 2] + 2) & (box[3] <= sel_boxes[:, 3] + 2))]
        taken = np.array(placed, np.int64).reshape(-1, 4)
        best = None
        for lx, ly, base_pen in options:
            lx, ly = max(0, min(W - lw, lx)), max(0, min(H - lh, ly))
            lab = (lx, ly, lx + lw, ly + lh)
            clash = int(_overlaps(lab, taken).sum())
            pen = base_pen + int(_overlaps(lab, others).sum())
            key = (clash, pen)
            if best is None or key < best[0]:
                best = (key, lx, ly)
            if clash == 0 and pen == 0:
                break
        _key, lx, ly = best
        placed.append((lx, ly, lx + lw, ly + lh))
        color = np.array(SOM_COLORS[e.id % len(SOM_COLORS)], dtype=np.uint8)
        img[ly:ly + lh, lx:lx + lw] = color
        lum = 0.299 * int(color[0]) + 0.587 * int(color[1]) + 0.114 * int(color[2])
        ink = np.array((0, 0, 0) if lum > 150 else (255, 255, 255), dtype=np.uint8)
        region = img[ly + pad:ly + pad + mh, lx + pad:lx + pad + mw]
        region[mask] = ink
        marks.append({"id": e.id, "box": [x0, y0, x2 - x0, y2 - y0], "label": [lx, ly, lw, lh]})
    return marks


class DoubleTapDetector:
    """双击检测：两次按下边沿间隔 ≤ window 秒即触发。纯逻辑，可离线测试。"""

    def __init__(self, window: float = 0.6):
        self.window = window
        self._down = False
        self._last_press = -1e9
        self._ours_until = -1e9
        self.at = -1e9
        self.triggered = False

    def ours(self, now: float, hold: float = 0.2) -> None:
        """这一下是助手自己按的（关菜单、关弹窗），不算用户喊停。"""
        self._ours_until = now + hold

    def clear(self, now: float, older_than: float = 0.0) -> None:
        """急停只停当时那件事。平时关弹窗也常连按两下 Esc，一直记着的话，之后每句话都会被拦下。"""
        if self.triggered and now - self.at >= older_than:
            self.triggered = False
            self._last_press = -1e9

    def feed(self, pressed: bool, now: float) -> bool:
        if now < self._ours_until:
            self._down = pressed
            return self.triggered
        if pressed and not self._down:
            if now - self._last_press <= self.window:
                self.triggered, self.at = True, now
            self._last_press = now
        self._down = pressed
        return self.triggered


class EscWatch:
    """动手时盯着 Esc 键。闲下来 IDLE 秒就歇着，不然动过一次手，往后一整天都在每秒看六十几次。
    下次动手、或者有哪一步来问“喊停了没有”，就接着盯。"""

    POLL, IDLE = 0.015, 120.0

    def __init__(self, esc: DoubleTapDetector, clock: Callable[[], float] = time.monotonic):
        self.esc, self.clock = esc, clock
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._down: Optional[Callable[[], bool]] = None      # 看一眼 Esc 按着没有
        self._used, self._closed = 0.0, False

    def on(self, down: Callable[[], bool]) -> None:
        """要动手了：开始盯，或者接着盯。"""
        self._down, self._closed = down, False
        self.asked()

    def asked(self) -> None:
        """有人来问喊停了没有。还没动过手的，用不着盯。"""
        if self._down is None or self._closed:
            return
        with self._lock:
            self._used = self.clock()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="desktop-esc-watch", daemon=True)
                self._thread.start()

    def off(self) -> None:
        self._closed = True

    def watching(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while True:
            with self._lock:
                if self._closed or self.clock() - self._used > self.IDLE:
                    self._thread = None
                    return
            try:
                self.esc.feed(self._down(), time.monotonic())
            except OSError:
                self._down = None      # 看不了：等下次动手再试
                return
            time.sleep(self.POLL)


# ---------------------------------------------------------------- 后端抽象

class BackendUnavailable(RuntimeError):
    """当前系统/会话缺少该后端需要的接口或命令。"""


SENSITIVE_NAME = re.compile(r"密码|口令|支付密码|验证码|password|passcode|passwd|\bpin\b|cvv|cvc|security code", re.I)


def is_sensitive_field(role: str, name: str) -> bool:
    """输入类控件且名字像密码 / 验证码：三端统一按敏感控件处理（不进元素表）。"""
    return role in ("edit", "combobox", "searchbox") and bool(SENSITIVE_NAME.search(name or ""))


def thin(green: np.ndarray, wide: int) -> Tuple[np.ndarray, int]:
    """隔点取，每格平均四到九个点：一两毫秒，细条纹也不会花。"""
    k = max(1, round(green.shape[1] / wide))
    h, w = green.shape[0] // k, green.shape[1] // k
    if k < 3:
        return np.ascontiguousarray(green[:h * k:k, :w * k:k]), k
    at = (k // 4, k - 1 - k // 4) if k < 5 else (k // 6, k // 2, k - 1 - k // 6)
    sum_ = np.zeros((h, w), np.uint16)
    for i in at:
        for j in at:
            sum_ += green[i:h * k:k, j:w * k:k]
    return (sum_ // len(at) ** 2).astype(np.uint8), k


class DesktopBackend(abc.ABC):
    """所有平台后端的统一接口。execute() 负责按模式分派，子类实现 _drive / _background。

    三端契约（Windows / macOS / Linux 一致）：
      - 所有坐标（截图、元素 bounds、命令 x/y、cursor_position、screen_size）都是屏幕物理像素；
        macOS Retina 的“点”在后端内部换算，模型侧坐标系由 protocol.CoordMapper 统一换算到这里
      - elements() 的角色属于 protocol.COMMON_ROLES；密码 / 验证码类控件标 sensitive，不交给模型
      - accessibility 标明元素表来源：uia / ax / atspi（fake 为离线假数据）；没有可用接口时返回空表，退化为纯视觉
      - foreground_info() 不截屏、不编码；screen_size() 不截屏（未知时 None）"""

    name = "base"
    platform: Platform = Platform.current()
    accessibility = "none"
    coordinate_contract = "physical-px"

    @abc.abstractmethod
    def capture(self) -> ScreenFrame:
        """截全屏，返回带 RGB 像素与 PNG 的帧。"""

    @abc.abstractmethod
    def _drive(self, cmd: ActionCommand) -> str:
        """真实注入鼠标键盘；返回执行说明。失败抛异常。"""

    def _background(self, cmd: ActionCommand) -> str:
        raise BackendUnavailable(f"{self.name} 后端不支持 background 模式")

    # -- 自己的鼠标：他用他的，这边用这边的，两边不混在一起
    own_mouse = os.environ.get("AV_OWN_MOUSE", "1") != "0"

    def _ghost(self, cmd: ActionCommand) -> Optional[str]:
        """不动他的鼠标、不抢他正在用的窗口，直接把这一下交给目标窗口；返回执行说明。
        这一下做不到（系统不支持、那个位置没有窗口）就返回 None，而且什么都不能已经发出去：接着会走 _drive。"""
        return None

    def hold(self, hwnd: int) -> bool:
        """认准一个窗口（scene() 里的 hwnd，0 是不认了）。认准以后，就算它被别的窗口盖住、不在最前面：
        capture() / glimpse() 里它那一块是它自己的画面（照样贴在屏幕上原来的位置，坐标不变），
        elements() / foreground_info() / front_box() 说的是它，_ghost() 的鼠标键盘也都交给它。返回认不认得准；不支持是 False。"""
        return False

    def busy_here(self) -> bool:
        """他自己正在用的，是不是就是认准的那个窗口。不是的话两边各干各的，不用让。每做一步都要问，得快。"""
        return True

    def covered(self, x: int, y: int) -> bool:
        """认准的窗口在这个位置上被别的窗口挡着：画出来的光标就不要露在他正看的东西上面。"""
        return False

    def elements(self, frame: Optional[ScreenFrame] = None) -> ElementTable:
        return ElementTable()

    def foreground(self) -> Tuple[str, str]:
        """(窗口标题, 进程名)。"""
        return "", ""

    def foreground_info(self) -> Tuple[str, str]:
        """极轻量的前台窗口信息 (标题, 进程名)：不截屏、不编码，供 instant 快通道零截屏路由。
        默认回退到 foreground()；子类可以覆盖成更快的实现（如带进程名缓存）。"""
        return self.foreground()

    def glimpse(self, wide: int = 480) -> Tuple[np.ndarray, int]:
        """扫一眼屏幕：(缩小的灰度图, 缩了几倍)。一秒要看三十来次，所以各系统直接从原始画面上隔点取，不做整张转换。"""
        px = self.grab()
        return thin(px[..., 1], wide)

    def front_pid(self) -> int:
        """最前面那个窗口是哪个进程的（助手自己的不算）；看不出来是 0。"""
        return 0

    def typed_text(self) -> Optional[str]:
        """光标所在的地方现在写着什么；读不了返回 None。"""
        return None

    def box_text(self, el: "UIElement") -> Optional[str]:
        """这个输入框（下拉、勾选也行）里现在是什么：写完读回来核对用，要快。勾着的回 "1"，没勾的回 "0"；问不出来、是密码框回 None。
        el 要是最近一次 elements() 里的：框按它的位置找，页面滚过、挪过就得重新要一张表。"""
        return None

    def focus_kind(self) -> str:
        """光标在什么里面："code" 写代码的框 / "text" 能整个读回来的多行文字框 / "field" 单行框、密码框、终端 / "page" 网页本身，没在哪个框里 / "" 看不出来。"""
        return ""

    def clipboard(self):
        """借剪贴板用：with 进去先记下他原来复制的，出来原样放回。put(字) 放上去；mark() 之后按复制，got(最多等几秒) 拿到复制出来的字，没复制到是 None。
        这个系统上借不了就返回 None。"""
        return None

    def new_page_keys(self) -> Tuple[str, ...]:
        """眼前这个写字的软件，新建一份不能按平常的 ctrl+n 时该按什么；平常的就是空的。"""
        return ()

    def drop_last(self, text: str) -> Optional[bool]:
        return None

    def scene(self):
        """全部窗口和浏览器标签页的清单（desktop.scene.Scene）；不支持时返回 None。"""
        return None

    def switch_tab(self, tab) -> Optional[bool]:
        """切到标签页并核对：True 切过去了 / False 没切过去 / None 不支持。"""
        return None

    def select_tab(self, tab) -> Optional[bool]:
        """只选中那一页，不动窗口的前后次序。"""
        return None

    def close_tab(self, tab) -> Optional[bool]:
        """关掉一页并核对：True 关掉了 / False 按了没关掉 / None 找不到或不支持。"""
        return None

    def page_url(self, hwnd: int) -> str:
        """浏览器当前那一页的网址；读不到返回空串。"""
        return ""

    def window_op(self, win, op: str) -> bool:
        """op = go / minimize / maximize / restore / left / right / close，和 window_words 里摆窗口的那些；返回是否真的生效。"""
        raise BackendUnavailable(f"{self.name} 后端不支持窗口切换")

    def quit_app(self, names) -> str:
        """没有窗口、只在菜单栏里待着的软件：按名字（规范化过的一组）正常退出，没保存的它自己会问。
        "done" 退了 / "still" 说了还没退 / "off" 没开着 / "" 不支持或分不清是哪个。"""
        return ""

    def shut_out(self) -> str:
        """系统还不让按键、点鼠标时（权限没开），这里返回该跟用户说的一句话；能用就是空串。"""
        return ""

    def at_desktop(self) -> bool:
        """桌面已经露在外面、没有窗口挡着；说不准就是 False。“显示桌面”的快捷键按第二次会翻回来的系统才用得着。"""
        return False

    def desks(self) -> Optional[Tuple[int, List[bool]]]:
        """虚拟桌面：(现在是第几个，从 0 数；从左到右每一个是不是普通桌面，全屏软件自己占的那种是 False)。数不出来返回 None。"""
        return None

    def desk_to(self, index: int) -> bool:
        """不靠快捷键，直接去第 index 个虚拟桌面（跟 desks() 一样从 0 数），核对过真到了才返回 True。做不到返回 False，换按键去切。"""
        return False

    def can_overview(self) -> bool:
        """有没有一个快捷键能把开着的窗口全摊开来看（调度中心、任务视图）。没有就别按：按了会切到别的软件去。"""
        return True

    def pull_into_view(self) -> bool:
        """最前面的窗口有一大截在屏幕外时把它挪进来；挪了返回 True。"""
        return False

    def screen_size(self) -> Optional[Tuple[int, int]]:
        """屏幕像素尺寸；未知时返回 None（零截屏路径只执行不含坐标的命令，尺寸只是占位）。"""
        return None

    def cursor_position(self) -> Optional[Tuple[int, int]]:
        return None

    def front_box(self) -> Optional[Tuple[int, int, int, int]]:
        """最前面那个窗口在屏幕上的位置（左, 上, 右, 下）；不知道就 None。"""
        return None

    def front_hwnd(self) -> int:
        """最前面那个窗口的句柄；没有这回事的平台返回 0。"""
        return 0

    def user_idle_ms(self) -> Optional[int]:
        """距离用户最近一次真实键鼠操作的毫秒数；不支持或离线假后端返回 None。"""
        return None

    def his_hands_off(self, most: float = 15.0) -> None:
        """这一下只有真鼠标真键盘才做得了，而他正在别的窗口里忙：等他手停下来再借。一直不停就不做，照实说。"""
        end, spot, still = time.monotonic() + most, None, time.monotonic()
        while True:
            idle, now = self.user_idle_ms(), time.monotonic()
            if idle is None:      # 这个系统问不出他多久没动：看光标，停住一会儿才算
                at = self.cursor_position()
                if at is None:
                    return
                if at != spot:
                    spot, still = at, now
                idle = (now - still) * 1000
                if idle >= 800:
                    return
            elif idle >= 1500:
                return
            if now > end or self.emergency_stop():
                raise OSError("这一下要借他的鼠标才做得了，他正在用，没做")
            time.sleep(0.1)

    def emergency_stop(self) -> bool:
        """用户触发了急停（如双击 Esc）时返回 True。"""
        return False

    def clear_stop(self, older_than: float = 0.0) -> None:
        """用户又交代了新的事：之前那次急停（至少过了 older_than 秒的）不再算数。"""
        esc = getattr(self, "_esc", None)
        if esc is not None:
            esc.clear(time.monotonic(), older_than)

    def available(self) -> bool:
        return True

    def doctor(self) -> Dict[str, object]:
        return {"backend": self.name, "platform": self.platform.value, "available": self.available(),
                "accessibility": self.accessibility, "coordinates": self.coordinate_contract}

    def execute(self, cmd: ActionCommand, mode: ExecutionMode) -> ActionResult:
        mode = ExecutionMode.parse(mode)
        t0 = time.perf_counter()
        if not cmd.is_write:
            if cmd.verb == "wait":
                time.sleep(cmd.seconds if mode.executes else 0)
                return ActionResult(cmd, "executed" if mode.executes else "dry-run", f"wait {cmd.seconds:g}s",
                                    elapsed_ms=(time.perf_counter() - t0) * 1000)
            return ActionResult(cmd, "skipped", "非界面动作由 runner 处理")
        if mode is ExecutionMode.DRY_RUN:
            return ActionResult(cmd, "dry-run", "dry-run：未执行 " + cmd.to_dsl())
        if mode is ExecutionMode.GUIDE:
            return ActionResult(cmd, "denied", "guide 模式不执行写操作")
        try:
            if mode is ExecutionMode.BACKGROUND:
                detail = self._background(cmd)
            else:
                detail = self._ghost(cmd) if self.own_mouse else None
                if detail is None:
                    detail = self._drive(cmd)
            status = "executed"
        except BackendUnavailable as e:
            detail, status = str(e), "error"
        except Exception as e:  # 平台调用失败不能让整个 runner 崩掉
            detail, status = f"{type(e).__name__}: {e}", "error"
        return ActionResult(cmd, status, detail, elapsed_ms=(time.perf_counter() - t0) * 1000)


def has_modifier(cmd: ActionCommand) -> bool:
    return any(k in ("ctrl", "alt", "cmd", "win", "shift") for k in cmd.keys[:-1])
