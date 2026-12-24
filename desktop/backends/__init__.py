"""桌面后端：统一接口 DesktopBackend + 三端实现 + 离线 FakeBackend。

所有子模块在任何操作系统上都能安全导入（平台 API 首次使用时才加载）。
create_backend(platform=None, fake=False) 按平台返回后端实例；fake=True 返回离线假后端。
"""
from __future__ import annotations

import contextlib
import sys
from typing import Optional

from ..protocol import Platform
from .base import BackendUnavailable, DesktopBackend, DoubleTapDetector, decode_image, encode_png_rgb
from .fake import FakeBackend
from .linux import LinuxBackend
from .macos import MacOSBackend
from .windows import WindowsBackend


def tidy():
    """with tidy(): …… 这一段里系统接口留下的临时对象，出来就还掉。macOS 上长驻线程不这样做会一直涨（读一次窗口约 0.6 MB）；别的系统什么都不做。"""
    if sys.platform != "darwin":
        return contextlib.nullcontext()
    try:
        import objc
        return objc.autorelease_pool()
    except ImportError:
        return contextlib.nullcontext()


BACKENDS = {Platform.WINDOWS: WindowsBackend, Platform.MACOS: MacOSBackend, Platform.LINUX: LinuxBackend}


def create_backend(platform=None, fake: bool = False, **kwargs) -> DesktopBackend:
    """platform 为 None 时取当前系统；fake=True 时 kwargs 传给 FakeBackend（width/height/elements…）。"""
    plat: Optional[Platform] = Platform.parse(platform) if platform else None
    if fake:
        return FakeBackend(platform=plat, **kwargs)
    return BACKENDS[plat or Platform.current()](**kwargs)


__all__ = ["BACKENDS", "BackendUnavailable", "DesktopBackend", "DoubleTapDetector", "FakeBackend", "LinuxBackend",
           "MacOSBackend", "WindowsBackend", "create_backend", "decode_image", "encode_png_rgb", "tidy"]
