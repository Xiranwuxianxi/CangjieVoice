"""Linux 的系统动作：音量、亮度、深色模式、WiFi、蓝牙、回收站、锁屏睡眠关机、耳机音箱。pc.py / power.py / osjobs.py 在 Linux 上用它。

各家桌面不一样：同一件事按常见的几种命令挨个试，哪个装了用哪个；一个都没有就抛 OSError，由上层照实说没弄成。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


def sh(*args: str, timeout: float = 8.0) -> str:
    p = subprocess.run(list(args), capture_output=True, timeout=timeout)
    if p.returncode:
        raise OSError(p.stderr.decode("utf-8", "replace").strip()[:200] or f"{args[0]} 失败")
    return p.stdout.decode("utf-8", "replace").strip()


def has(name: str) -> bool:
    return shutil.which(name) is not None


def first(*tries: Sequence[str], timeout: float = 8.0) -> str:
    """按顺序试，第一个成功的算数。"""
    why = "这个桌面没有能用的命令"
    for args in tries:
        if not has(args[0]):
            continue
        try:
            return sh(*args, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as e:
            why = str(e)
    raise OSError(why)


def gnome(schema: str, key: str, value: Optional[str] = None) -> str:
    """读 / 写 GNOME 一类桌面的设置；没有这一项就抛 OSError。"""
    if value is not None:
        sh("gsettings", "set", schema, key, value)
    return sh("gsettings", "get", schema, key).strip("'")


# ---------------------------------------------------------------- 音量

def master_volume(pct: Optional[int] = None) -> int:
    if pct is not None:
        pct = max(0, min(100, int(pct)))
        first(("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct / 100:.2f}"), ("pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"),
              ("amixer", "-q", "sset", "Master", f"{pct}%"))
        if pct:
            mute(False)
    if has("wpctl"):
        m = re.search(r"Volume:\s*([\d.]+)", sh("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"))
        if m:
            return round(float(m[1]) * 100)
    m = re.search(r"(\d+)%", first(("pactl", "get-sink-volume", "@DEFAULT_SINK@"), ("amixer", "sget", "Master")))
    if not m:
        raise OSError("读不到音量")
    return int(m[1])


def mute(on: bool, mic: bool = False) -> bool:
    v = "1" if on else "0"
    wp, pa, al = ("@DEFAULT_AUDIO_SOURCE@", "source", "Capture") if mic else ("@DEFAULT_AUDIO_SINK@", "sink", "Master")
    first(("wpctl", "set-mute", wp, v), ("pactl", f"set-{pa}-mute", f"@DEFAULT_{pa.upper()}@", v),
          ("amixer", "-q", "sset", al, ("nocap" if on else "cap") if mic else ("mute" if on else "unmute")))
    return True


def outputs() -> List[Tuple[str, str, bool]]:
    """[(编号, 名字, 是不是正在用)]"""
    now = sh("pactl", "get-default-sink")
    out, cur = [], ""
    for ln in sh("pactl", "list", "sinks").splitlines():
        ln = ln.strip()
        if ln.startswith("Name:"):
            cur = ln.split(":", 1)[1].strip()
        elif ln.startswith("Description:") and cur:
            out.append((cur, ln.split(":", 1)[1].strip(), cur == now))
    return out


def use_output(key: str) -> bool:
    sh("pactl", "set-default-sink", key)
    return sh("pactl", "get-default-sink") == key


# ---------------------------------------------------------------- 屏幕

def _backlight() -> Tuple[Path, int, int]:
    for d in sorted(Path("/sys/class/backlight").glob("*")):
        try:
            return d, int((d / "brightness").read_text()), int((d / "max_brightness").read_text())
        except (OSError, ValueError):
            continue
    raise OSError("这块屏幕不让电脑调亮度")


def brightness(pct: Optional[int] = None, by: Optional[int] = None) -> int:
    d, now, top = _backlight()
    cur = round(now * 100 / top)
    if pct is None and by is None:
        return cur
    want = max(1, int(pct)) if pct is not None else max(5, min(100, cur + int(by or 0)))
    raw = str(max(1, round(top * want / 100)))
    first(("brightnessctl", "-q", "set", f"{want}%"), ("light", "-S", str(want)),
          ("busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1/session/auto", "org.freedesktop.login1.Session", "SetBrightness", "ssu", "backlight", d.name, raw))
    time.sleep(0.1)
    _, now, top = _backlight()
    return round(now * 100 / top)


def dark_mode(on: bool) -> bool:
    if "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "") and has("plasma-apply-colorscheme"):
        sh("plasma-apply-colorscheme", "BreezeDark" if on else "BreezeLight")
        return True
    return ("dark" in gnome("org.gnome.desktop.interface", "color-scheme", "prefer-dark" if on else "default")) is bool(on)


def screen_off() -> None:
    first(("xset", "dpms", "force", "off"),
          ("busctl", "--user", "call", "org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "SetActive", "b", "true"))


# ---------------------------------------------------------------- 网络、蓝牙

def radio(kind: str, on: Optional[bool] = None) -> str:
    if kind == "WiFi":
        if has("nmcli"):
            if not re.search(r"^wifi$", sh("nmcli", "-t", "-f", "TYPE", "device"), re.M):
                return "none"
            if on is not None:
                sh("nmcli", "radio", "wifi", "on" if on else "off")
                time.sleep(0.3)
            return "On" if sh("nmcli", "radio", "wifi").startswith("enabled") else "Off"
        return _rfkill("wlan", on)
    if has("bluetoothctl"):
        if on is not None:
            if on and has("rfkill"):
                try:
                    sh("rfkill", "unblock", "bluetooth")
                except OSError:
                    pass
            sh("bluetoothctl", "power", "on" if on else "off")
            time.sleep(0.3)
        got = sh("bluetoothctl", "show")
        return "none" if "No default controller" in got or not got else "On" if re.search(r"Powered:\s*yes", got) else "Off"
    return _rfkill("bluetooth", on)


def _rfkill(kind: str, on: Optional[bool]) -> str:
    if on is not None:
        sh("rfkill", "unblock" if on else "block", kind)
    got = sh("rfkill", "list", kind)
    return "none" if not got else "Off" if re.search(r"Soft blocked:\s*yes", got) else "On"


def wifi_name() -> str:
    try:
        return next((ln.split(":", 1)[1] for ln in sh("nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi").splitlines() if ln.startswith("yes:")), "")
    except (OSError, subprocess.SubprocessError):
        return ""


def paired() -> Dict[str, str]:
    """{名字: 地址}：配对过的蓝牙设备。"""
    try:
        got = sh("bluetoothctl", "devices", "Paired")
    except OSError:
        got = sh("bluetoothctl", "paired-devices")
    return {m[2].strip(): m[1] for m in re.finditer(r"^Device (\S+) (.+)$", got, re.M)}


def link(address: str, on: bool) -> bool:
    try:
        sh("bluetoothctl", "connect" if on else "disconnect", address, timeout=15)
    except OSError:
        return False
    return (re.search(r"Connected:\s*yes", sh("bluetoothctl", "info", address)) is not None) is on


# ---------------------------------------------------------------- 回收站

def trash_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "Trash"


def bin_count() -> int:
    d = trash_dir() / "files"
    return len(list(d.iterdir())) if d.is_dir() else 0


def empty_bin() -> bool:
    first(("gio", "trash", "--empty"), ("trash-empty", "-f"), timeout=60)
    return bin_count() == 0


# ---------------------------------------------------------------- 锁屏、睡眠、关机、别睡

def lock() -> None:
    first(("loginctl", "lock-session"), ("xdg-screensaver", "lock"), ("gnome-screensaver-command", "-l"))


def leave(what: str) -> None:
    """sleep / off / restart / logout。"""
    if what == "logout":
        user = os.environ.get("XDG_SESSION_ID", "")
        first(("gnome-session-quit", "--logout", "--no-prompt"), *((("loginctl", "terminate-session", user),) if user else ()))
        return
    sh("systemctl", {"sleep": "suspend", "off": "poweroff", "restart": "reboot"}[what])


def awake(seconds: int) -> subprocess.Popen:
    """这个小进程活着，电脑就不睡。"""
    if not has("systemd-inhibit"):
        raise OSError("没有 systemd-inhibit")
    return subprocess.Popen(["systemd-inhibit", "--what=idle:sleep", "--who=CangjieVoice", "--why=用户让它别睡", "sleep", str(int(seconds) or 10 ** 8)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def battery_health() -> Tuple[Optional[int], Optional[int]]:
    """(还剩百分之几的容量, 充了多少次)"""
    for d in sorted(Path("/sys/class/power_supply").glob("BAT*")):
        def num(name: str) -> Optional[int]:
            try:
                return int((d / name).read_text())
            except (OSError, ValueError):
                return None
        full, new = num("energy_full") or num("charge_full"), num("energy_full_design") or num("charge_full_design")
        return (round(full * 100 / new) if full and new else None), num("cycle_count") or None
    return None, None


def eject_all() -> List[str]:
    """把插着的 U 盘、移动硬盘都弹出来 → 弹出了哪些。"""
    import json
    got = json.loads(sh("lsblk", "-J", "-o", "NAME,LABEL,MOUNTPOINT,RM,HOTPLUG,PATH"))
    out = []
    for disk in got.get("blockdevices", []):
        if not (disk.get("rm") or disk.get("hotplug")):
            continue
        for part in disk.get("children") or [disk]:
            if part.get("mountpoint"):
                sh("udisksctl", "unmount", "-b", part["path"], timeout=30)
                out.append(str(part.get("label") or part["name"]))
    return out
