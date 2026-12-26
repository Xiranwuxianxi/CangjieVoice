"""macOS 的系统动作：音量、亮度、深色模式、WiFi、蓝牙、废纸篓、锁屏睡眠关机、谁在出声。pc.py / power.py / desktop/media.py 在 Mac 上用它。

能用系统自带命令的就用命令；亮度和蓝牙没有公开的命令，用系统设置自己也在用的框架，框架不在就抛 OSError，由上层照实说没弄成。
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple


def sh(*args: str, timeout: float = 8.0) -> str:
    p = subprocess.run(list(args), capture_output=True, timeout=timeout)
    if p.returncode:
        raise OSError(p.stderr.decode("utf-8", "replace").strip()[:200] or f"{args[0]} 失败")
    return p.stdout.decode("utf-8", "replace").strip()


def script(text: str, timeout: float = 8.0) -> str:
    return sh("/usr/bin/osascript", "-e", text, timeout=timeout)


# ---------------------------------------------------------------- 音量、亮度、外观

def master_volume(pct: Optional[int] = None) -> int:
    """读 / 设整台电脑的音量（0–100）；设的时候顺便取消静音。"""
    if pct is not None:
        script(f"set volume output volume {max(0, min(100, int(pct)))}" + (" without output muted" if pct > 0 else ""))
    got = script("output volume of (get volume settings)")
    if not got.isdigit():      # HDMI、部分外接声卡：音量由显示器自己管
        raise OSError("这个声音设备不让电脑调音量")
    return int(got)


def brightness(pct: Optional[int] = None, by: Optional[int] = None) -> int:
    lib = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    lib.DisplayServicesGetBrightness.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)]
    lib.DisplayServicesSetBrightness.argtypes = [ctypes.c_uint32, ctypes.c_float]
    screen = cg.CGMainDisplayID()

    def read() -> int:
        v = ctypes.c_float(-1)
        if lib.DisplayServicesGetBrightness(screen, ctypes.byref(v)) != 0 or v.value < 0:
            raise OSError("这块屏幕不让电脑调亮度")
        return round(v.value * 100)

    now = read()
    if pct is None and by is None:
        return now
    want = int(pct) if pct is not None else max(5, min(100, now + int(by or 0)))
    if lib.DisplayServicesSetBrightness(screen, max(0, min(100, want)) / 100.0) != 0:
        raise OSError("亮度没变")
    time.sleep(0.1)
    return read()


def dark_mode(on: bool) -> bool:
    got = script(f'tell application "System Events" to tell appearance preferences\nset dark mode to {"true" if on else "false"}\nreturn dark mode\nend tell')
    return (got == "true") is bool(on)


# ---------------------------------------------------------------- 网络、蓝牙

_BLUETOOTH = r"""
import ctypes, sys, time
b = ctypes.CDLL("/System/Library/Frameworks/IOBluetooth.framework/IOBluetooth")
want = sys.argv[1]
if not b.IOBluetoothPreferencesAvailable():
    print("none"); raise SystemExit
if want:
    b.IOBluetoothPreferenceSetControllerPowerState(int(want))
    end = time.monotonic() + 3
    while time.monotonic() < end and bool(b.IOBluetoothPreferenceGetControllerPowerState()) is not (want == "1"):
        time.sleep(0.1)
print("On" if b.IOBluetoothPreferenceGetControllerPowerState() else "Off")
"""


def wifi_device() -> str:
    m = re.search(r"Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (\S+)", sh("/usr/sbin/networksetup", "-listallhardwareports"))
    return m.group(1) if m else ""


def radio(kind: str, on: Optional[bool] = None) -> str:
    """kind：Bluetooth / WiFi。返回 On / Off / none（没有这个硬件）。on=None 只读。"""
    if kind == "WiFi":
        dev = wifi_device()
        if not dev:
            return "none"
        if on is not None:
            sh("/usr/sbin/networksetup", "-setairportpower", dev, "on" if on else "off")
            time.sleep(0.3)
        return "On" if sh("/usr/sbin/networksetup", "-getairportpower", dev).lower().endswith("on") else "Off"
    # 没有蓝牙权限时系统会直接杀掉来问的进程，所以放到单独的进程里问，杀也只杀它
    p = subprocess.run([sys.executable, "-I", "-c", _BLUETOOTH, "" if on is None else "1" if on else "0"], capture_output=True, timeout=12)
    got = p.stdout.decode("ascii", "replace").strip()
    if p.returncode or got not in ("On", "Off", "none"):
        raise OSError("没有蓝牙权限：系统设置 › 隐私与安全性 › 蓝牙 里打开 CangjieVoice")
    return got


# ---------------------------------------------------------------- 废纸篓、内存

def bin_count() -> int:
    return int(script('tell application "Finder" to return count of items of trash'))


def empty_bin() -> bool:
    script('tell application "Finder" to empty trash', timeout=60)
    return bin_count() == 0


def memory_by_app() -> Dict[str, int]:
    """每个软件一共占多少内存（把它的辅助进程算在一起）。"""
    by: Dict[str, int] = {}
    for line in sh("/bin/ps", "-axo", "rss=,comm=").splitlines():
        kb, _, path = line.strip().partition(" ")
        m = re.search(r"/([^/]+)\.app/", path)
        if m and kb.isdigit() and not path.startswith("/System/Library/"):
            by[m.group(1)] = by.get(m.group(1), 0) + int(kb) * 1024
    return by


# ---------------------------------------------------------------- 锁屏、睡眠、关机

_PENDING: List[threading.Timer] = []


def lock() -> None:
    """Control+Command+Q，系统自带的锁屏快捷键。"""
    from desktop.backends.macos import FLAG_MASK, KEYCODES, MacOSBackend
    b = MacOSBackend()
    for down in (True, False):
        b._key(KEYCODES["q"], down, FLAG_MASK["ctrl"] | FLAG_MASK["cmd"])


def sleep() -> None:
    sh("/usr/bin/pmset", "sleepnow")


def leave(what: str, delay: float, do=None) -> None:
    """delay 秒后关机 / 重启 / 注销；这期间 cancel() 可以反悔。软件有没保存的内容时会自己弹窗拦住。"""
    cancel()
    verb = {"off": "shut down", "restart": "restart", "logout": "log out"}[what]
    t = threading.Timer(delay, do or (lambda: script(f'tell application "System Events" to {verb}')))
    t.daemon = True
    _PENDING.append(t)
    t.start()


def cancel() -> bool:
    """取消还没到点的关机。返回刚才是不是真有一个在等。"""
    had = any(t.is_alive() for t in _PENDING)
    while _PENDING:
        _PENDING.pop().cancel()
    return had


# ---------------------------------------------------------------- 谁在出声

def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


class _Addr(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def audio_processes(playing: bool = False) -> List[Tuple[int, bool]]:
    """[(进程号, 是不是正在往扬声器送声音)]。要 macOS 14.2 以上。playing：只要正在送的（少问系统一半的话）。"""
    ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    glob = _fourcc("glob")

    def read(obj: int, sel: str, size: int) -> bytes:
        a, n, buf = _Addr(_fourcc(sel), glob, 0), ctypes.c_uint32(size), ctypes.create_string_buffer(size)
        if ca.AudioObjectGetPropertyData(ctypes.c_uint32(obj), ctypes.byref(a), 0, None, ctypes.byref(n), buf) != 0:
            raise OSError(f"CoreAudio {sel}")
        return buf.raw[:n.value]

    a, n = _Addr(_fourcc("prs#"), glob, 0), ctypes.c_uint32(0)
    if ca.AudioObjectGetPropertyDataSize(ctypes.c_uint32(1), ctypes.byref(a), 0, None, ctypes.byref(n)) != 0:
        raise OSError("这个系统版本读不到谁在出声")
    raw = read(1, "prs#", n.value) if n.value else b""
    out = []
    for i in range(0, len(raw), 4):
        obj = int.from_bytes(raw[i:i + 4], "little")
        try:
            on = read(obj, "piro", 4) != b"\0\0\0\0"
            if on or not playing:
                out.append((int.from_bytes(read(obj, "ppid", 4), "little"), on))
        except OSError:
            continue
    return out


def works_for(pid: int) -> int:
    """这个辅助进程是替哪个进程干活的；没有就是它自己。"""
    ask = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
    ask.argtypes, ask.restype = [ctypes.c_int], ctypes.c_int
    return max(0, ask(pid)) or pid


def _owner(pid: int) -> str:
    """这个辅助进程是替哪个软件干活的 → 那个软件的程序文件；没有就是空的。"""
    import psutil
    try:
        own = works_for(pid)
        return psutil.Process(own).exe() if own != pid else ""
    except (AttributeError, psutil.Error, OSError):
        return ""


_PLAYS = re.compile(r"HTMLMediaElement playback|Playing (?:audio|video)|Video Wake Lock", re.I)


def videos() -> set:
    """正在放视频的软件（名字小写）。放视频时浏览器会请系统别让屏幕睡，一停就撤回：比听声音、看画面都准，不到 1 毫秒。
    只能证明“在放”；不在里面不等于没放（静音的、藏在后面的标签页可能不请）。"""
    import objc
    import psutil
    io, ref = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit"), ctypes.c_void_p()
    io.IOPMCopyAssertionsByProcess.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    if io.IOPMCopyAssertionsByProcess(ctypes.byref(ref)) or not ref.value:
        return set()
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    try:
        pids = [int(p) for p, held in objc.objc_object(c_void_p=ref.value).items() if any(_PLAYS.search(str(h.get("AssertName") or "")) for h in held)]
    finally:
        cf.CFRelease(ref)
    out = set()
    for pid in pids:
        try:
            m = re.match(r".*?/([^/]+)\.app/", psutil.Process(pid).exe())
        except (psutil.Error, OSError):
            continue
        out |= {m[1].lower()} if m else set()
    return out


def play_key() -> None:
    """按一下键盘上的 播放/暂停 键：系统交给最近在放的那个软件，不用把它切到前面。"""
    import Quartz
    from AppKit import NSEvent
    for state in (0xA, 0xB):
        e = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(14, (0, 0), state << 8, 0, 0, None, 8, 16 << 16 | state << 8, -1)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, e.CGEvent())


def audio_levels() -> Dict[str, Tuple[bool, float]]:
    """{软件名小写: (是否在出声, 1.0 / 0.0)}。浏览器的声音出自辅助进程，算到浏览器头上。"""
    import psutil
    from desktop.backends.macnative import running_apps
    names = {str(r.bundleURL().path()): str(r.localizedName() or "") for r in running_apps() if r.bundleURL()}
    out: Dict[str, Tuple[bool, float]] = {}
    for pid, on in audio_processes():
        if pid == os.getpid():
            continue
        try:
            exe = psutil.Process(pid).exe()
        except (psutil.Error, OSError):
            continue
        m = re.match(r"(.*?/([^/]+)\.app)/", exe)
        if m is None and (exe := _owner(pid)):      # Safari 的声音是 com.apple.WebKit.GPU 放的，那个文件不在 Safari 里
            m = re.match(r"(.*?/([^/]+)\.app)/", exe)
        for name in {names.get(m.group(1), ""), m.group(2)} if m else {os.path.basename(exe)}:
            if name:
                was = out.get(name.lower(), (False, 0.0))
                out[name.lower()] = (was[0] or on, 1.0 if was[0] or on else 0.0)
    return out


# ---------------------------------------------------------------- 音乐软件（“音乐”和 Spotify 给了公开接口；网页视频没有，走按键或看屏幕）

PLAYERS = ("Music", "Spotify")


def players() -> List[dict]:
    from AppKit import NSRunningApplication
    ids = {"com.apple.Music": "Music", "com.spotify.client": "Spotify"}
    out = []
    for bid, app in ids.items():
        if not NSRunningApplication.runningApplicationsWithBundleIdentifier_(bid):
            continue
        got = script(f'tell application "{app}"\nset s to player state as text\nif s is "stopped" then return s\n'
                     'return s & tab & (name of current track) & tab & (player position as text) & tab & (duration of current track as text)\nend tell').split("\t")
        num = lambda i: float(got[i].replace(",", ".")) if len(got) > i and re.fullmatch(r"[\d.,]+", got[i]) else -1.0  # noqa: E731
        length = num(3)
        out.append({"app": app, "status": {"playing": "Playing", "paused": "Paused"}.get(got[0], "Stopped"),
                    "title": got[1] if len(got) > 1 else "", "pos": num(2), "len": length / 1000 if app == "Spotify" and length > 0 else length})
    return out


def player_do(line: str) -> bool:
    """media.py 的命令行：play / pause / next / prev [软件]、seek 秒 [软件]。"""
    parts = line.split(" ")
    cmd, at = parts[0], 0.0
    rest = parts[1:]
    if cmd == "seek":
        at, rest = float(rest[0]), rest[1:]
    hint = " ".join(rest).lower()
    now = players()
    want = [p for p in now if hint and (hint in p["app"].lower() or p["app"] == "Music" and hint == "音乐")]
    if hint and not want:      # 说的是眼前那个网页或别的软件，不去动音乐
        return False
    pick = next((p for p in want or now if p["status"] == ("Paused" if cmd == "play" else "Playing")), (want or now or [None])[0])
    if pick is None:
        return False
    verb = {"play": "play", "pause": "pause", "next": "next track", "prev": "previous track", "seek": f"set player position to {at}"}[cmd]
    script(f'tell application "{pick["app"]}" to {verb}')
    return True
