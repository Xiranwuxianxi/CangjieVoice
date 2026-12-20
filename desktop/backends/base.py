"""后端抽象 DesktopBackend + 纯标准库/numpy 的图像编解码（不依赖 Pillow）。"""
from __future__ import annotations

import abc
import re
import importlib
import io
import shutil
import struct
import time
import zlib
from typing import Dict, Optional, Tuple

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
    """当前可用的 JPEG 编码器："pillow" / "gdiplus" / None（只能用 PNG）。不引入新依赖：Pillow 有就用，
    Windows 上用系统自带的 GDI+（ctypes），都没有时返回 None，调用方回退 PNG。"""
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
        _JPEG_ENCODER = name
    return _JPEG_ENCODER or None


_JPEG_ENCODER: Optional[str] = None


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


class DoubleTapDetector:
    """双击检测：两次按下边沿间隔 ≤ window 秒即触发。纯逻辑，可离线测试。"""

    def __init__(self, window: float = 0.6):
        self.window = window
        self._down = False
        self._last_press = -1e9
        self.triggered = False

    def feed(self, pressed: bool, now: float) -> bool:
        if pressed and not self._down:
            if now - self._last_press <= self.window:
                self.triggered = True
            self._last_press = now
        self._down = pressed
        return self.triggered


# ---------------------------------------------------------------- 后端抽象

class BackendUnavailable(RuntimeError):
    """当前系统/会话缺少该后端需要的接口或命令。"""


SENSITIVE_NAME = re.compile(r"密码|口令|支付密码|验证码|password|passcode|passwd|\bpin\b|cvv|cvc|security code", re.I)


def is_sensitive_field(role: str, name: str) -> bool:
    """输入类控件且名字像密码 / 验证码：三端统一按敏感控件处理（不进元素表）。"""
    return role in ("edit", "combobox", "searchbox") and bool(SENSITIVE_NAME.search(name or ""))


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

    def elements(self, frame: Optional[ScreenFrame] = None) -> ElementTable:
        return ElementTable()

    def foreground(self) -> Tuple[str, str]:
        """(窗口标题, 进程名)。"""
        return "", ""

    def foreground_info(self) -> Tuple[str, str]:
        """极轻量的前台窗口信息 (标题, 进程名)：不截屏、不编码，供 instant 快通道零截屏路由。
        默认回退到 foreground()；子类可以覆盖成更快的实现（如带进程名缓存）。"""
        return self.foreground()

    def screen_size(self) -> Optional[Tuple[int, int]]:
        """屏幕像素尺寸；未知时返回 None（零截屏路径只执行不含坐标的命令，尺寸只是占位）。"""
        return None

    def cursor_position(self) -> Optional[Tuple[int, int]]:
        return None

    def user_idle_ms(self) -> Optional[int]:
        """距离用户最近一次真实键鼠操作的毫秒数；不支持或离线假后端返回 None。"""
        return None

    def emergency_stop(self) -> bool:
        """用户触发了急停（如双击 Esc）时返回 True。"""
        return False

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
            detail = self._background(cmd) if mode is ExecutionMode.BACKGROUND else self._drive(cmd)
            status = "executed"
        except BackendUnavailable as e:
            detail, status = str(e), "error"
        except Exception as e:  # 平台调用失败不能让整个 runner 崩掉
            detail, status = f"{type(e).__name__}: {e}", "error"
        return ActionResult(cmd, status, detail, elapsed_ms=(time.perf_counter() - t0) * 1000)


def has_modifier(cmd: ActionCommand) -> bool:
    return any(k in ("ctrl", "alt", "cmd", "win", "shift") for k in cmd.keys[:-1])
