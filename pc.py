"""电脑本身的事：音量、亮度、深色模式、蓝牙、WiFi、清空回收站、强制结束程序，还有时间、电量、硬盘这些一问就答的。更多的在 osjobs.py。

人要点好几层设置才能办的，这里直接调系统接口，做完再读一遍核对，读不到就照实说没弄成。
清空回收站、断网、强制结束这三样收不回来或会丢东西：先问一句，答应了才做（`Do.ask`）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Optional

import macsys
import settings_store
import usage
import filejobs
import osjobs
from desktop import spoken

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
SYS = macsys if MAC else None      # 不是 Windows 的，具体的系统动作在哪个文件里
if not (WIN or MAC):
    import linuxsys as SYS  # noqa: N812
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class Do:
    name: str
    value: object = None

    @property
    def risky(self) -> bool:
        return self.name in ("empty-bin", "kill", *osjobs.RISKY, *filejobs.RISKY) or (self.name == "wifi" and self.value is False)


_LEAD = r"(?:(?:那|好|嗯|行|你|请|麻烦|给我|帮我|帮忙|现在|直接|就|再|先|能不能|可以|，|,|\s)*(?:把|将)?)"
_TAIL = r"(?:一下|吧|啊|呀|呗|了|吗|么|呢|\s)*"
_ON, _OFF = r"(?:打开一?下?|开启|启用|开一?下|开|连上|连接)", r"(?:关闭|关掉|关了|关上|停用|禁用|断开|关一?下|关)"
_PC = r"(?:这台|我的?)?(?:电脑|系统|windows|笔记本|本子)(?:上|里)?(?:的)?"
_PCT = r"(?:百分之?)?\s*(?P<n>\d{1,3}|[零一二两三四五六七八九十百]+|一半)\s*(?:%|％|个?百分点)?"


def _pct(raw: str) -> Optional[int]:
    n = 50.0 if raw == "一半" else spoken.number(raw)
    return None if n is None or n > 100 else int(n)


def _toggle(s: str, what: str) -> Optional[bool]:
    if re.fullmatch(rf"{_LEAD}(?:{_ON}(?:{_PC})?(?:{what})|(?:{_PC})?(?:{what})(?:给我)?{_ON}){_TAIL}", s, re.I):
        return True
    if re.fullmatch(rf"{_LEAD}(?:{_OFF}(?:{_PC})?(?:{what})|(?:{_PC})?(?:{what})(?:给我)?{_OFF}){_TAIL}", s, re.I):
        return False
    return None


def parse(text: str) -> Optional[Do]:
    """整句就是这类事才认；“怎么开蓝牙”“亮度是什么意思”这类不算。"""
    raw = str(text or "").strip()
    text = re.sub(r"(?<=[\u4e00-\u9fff]) +| +(?=[\u4e00-\u9fff])", "", raw)      # “关闭 WiFi”
    s = re.sub(r"[\s。.!！?？~～]+$", "", text).lower()
    if not s or len(s) > 30:
        return None
    if (asked := usage.parse(s)) is not None:      # “今天花了多少 token”
        return Do("tokens", asked)
    full = lambda pat: re.fullmatch(_LEAD + rf"(?:{pat})" + _TAIL, s, re.I)
    # 电脑音量（不说“电脑”的是调助手自己的声音，不归这里）
    m = full(rf"{_PC}(?:声音|音量)(?:给我)?(?:调整?|开|设置?|弄|放|变)?(?:到|成|为|至)?\s*{_PCT}")
    if m and (v := _pct(m.group("n"))) is not None:
        return Do("volume", v)
    if full(rf"{_PC}(?:声音|音量)(?:给我)?(?:调|开|弄|放|拉)?(?:到)?(?:最(?:大|高|响)(?:声)?|满)"):
        return Do("volume", 100)
    if full(rf"{_PC}(?:声音|音量)(?:给我)?(?:调|开|弄|放)?(?:到)?最(?:小|低|轻)(?:声)?"):
        return Do("volume", 5)
    v = rf"{_PC}(?:声音|音量)(?:给我)?(?:再)?(?:往[上下])?(?:调|开|弄|放|变|加|减|降|升|提)?(?:得)?"
    more = r"(?:一?点儿?|一?些)"
    if full(rf"{v}(?:大|高|响|升){more}?") or full(rf"{_PC}(?:声音|音量)(?:有一?点儿?|太)(?:小|低|轻)(?:听不[见清到])?|{_PC}(?:声音|音量)不够(?:大|响)"):
        return Do("volume-by", 12)
    if full(rf"{v}(?:小|低|轻|降){more}?") or full(rf"{_PC}(?:声音|音量)(?:有一?点儿?|太)(?:大|高|响|吵)"):
        return Do("volume-by", -12)
    # 亮度
    m = full(rf"(?:{_PC}|屏幕的?|显示器的?)?亮度(?:给我)?(?:调整?|开|设置?|弄|变)?(?:到|成|为|至)?\s*{_PCT}")
    if m and (v := _pct(m.group("n"))) is not None:
        return Do("brightness", v)
    b = r"(?:(?:电脑|显示器)?屏幕(?:的)?(?:亮度)?|亮度)(?:给我)?"
    if full(rf"{b}(?:调|开|弄|变|拉)?(?:到)?最(?:亮|高|大)"):
        return Do("brightness", 100)
    if full(rf"{b}(?:调|开|弄|变)?(?:到)?最(?:暗|低|小)"):
        return Do("brightness", 10)
    if full(rf"{b}(?:再)?(?:调|开|弄|变|提|加|升)?(?:得)?(?:亮|高|大|加|升)(?:一?点儿?|一?些)?|(?:调|弄)(?:亮|高)(?:一?点儿?|一?些)?(?:屏幕|亮度)|屏幕(?:太|有一?点儿?)暗|太暗了?看不清"):
        return Do("brightness-by", 20)
    if full(rf"{b}(?:再)?(?:调|开|弄|变|降|减)?(?:得)?(?:暗|低|小|降|减)(?:一?点儿?|一?些)?|(?:调|弄)(?:暗|低)(?:一?点儿?|一?些)?(?:屏幕|亮度)|屏幕(?:太|有一?点儿?)(?:亮|刺眼|晃眼)|屏幕(?:有点)?刺眼"):
        return Do("brightness-by", -20)
    # 深色 / 浅色
    if full(rf"(?:{_ON}|切换?(?:到|成|为)?|换(?:到|成)?|改成|变成|调成|用)(?:{_PC})?(?:深色|暗色|黑暗|夜间|黑色)(?:模式|主题)|(?:{_PC})?(?:深色|暗色|黑暗|夜间)模式{_ON}|{_OFF}(?:{_PC})?(?:浅色|亮色|白天)(?:模式|主题)"):
        return Do("dark", True)
    if full(rf"(?:{_ON}|切换?(?:到|成|为)?|换(?:到|成)?|改成|变成|调成|用|恢复)(?:{_PC})?(?:浅色|亮色|明亮|白天|日间|白色)(?:模式|主题)|{_OFF}(?:{_PC})?(?:深色|暗色|黑暗|夜间)(?:模式|主题)|(?:{_PC})?(?:深色|暗色|黑暗|夜间)模式(?:给我)?{_OFF}"):
        return Do("dark", False)
    for name, what in (("bluetooth", r"蓝牙"), ("wifi", r"wi-?\s?fi|无线网络?|歪fai")):
        on = _toggle(s, what)
        if on is not None:
            return Do(name, on)
    if full(r"(?:清空|清理|清掉|倒掉|清一下)(?:一下)?(?:电脑|桌面)?(?:的)?(?:回收站|废纸篓|垃圾桶|垃圾箱)|(?:电脑|桌面)?(?:的)?(?:回收站|废纸篓|垃圾桶|垃圾箱)(?:给我)?(?:清空|清理|清掉|倒掉|清了?)(?:一下)?"):
        return Do("empty-bin")
    m = re.fullmatch(_LEAD + r"(?:强制|强行)(?:关闭|关掉|结束|退出|关)\s*(?P<a>[^，,。]{1,16}?)" + _TAIL, s) \
        or re.fullmatch(_LEAD + r"(?P<a>[^，,。]{1,16}?)(?:给我)?(?:强制|强行)(?:关闭|关掉|结束|退出|关)" + _TAIL, s) \
        or re.fullmatch(_LEAD + r"(?:强制|强行)把(?P<a>[^，,。]{1,16}?)(?:关闭|关掉|结束|退出|关)" + _TAIL, s) \
        or re.fullmatch(_LEAD + r"(?P<a>[^，,。]{2,16}?)(?:又|好像|已经|彻底)?(?:卡死|卡住|死机|没反应|未响应|动不了)(?:了|啦)*[，,\s]*(?:帮我|给我|把它)*(?:强制|强行)(?:关闭|关掉|结束|退出|关)(?:它|掉)?" + _TAIL, s) \
        or re.fullmatch(_LEAD + r"(?:结束|杀掉|杀死)\s*(?P<a>[^，,。]{1,16}?)(?:的)?(?:进程|任务)" + _TAIL, s)
    if m:
        return Do("kill", re.sub(r"^(?:这个|当前)?(?:窗口|软件|程序|应用)$", "", m.group("a").strip()))
    # 一问就答
    ask = r"(?:现在|今天|此刻|当前|你看看?|看看?|看一?下|告诉我|帮我看看?|我想知道|请问|查一?下|\s)*"
    q = lambda pat: re.fullmatch(ask + rf"(?:{pat})" + r"(?:了|啊|呀|呢|吗|来着|\s)*", s, re.I)
    if q(r"(?:是)?几点(?:钟)?(?:了|啦)?(?:现在)?|(?:是)?什么时间|(?:的)?时间(?:是多少|是几点)?|几点几分"):
        return Do("time")
    if q(r"(?:是)?(?:几月)?几[号日](?:，|,|和|跟|\s)*(?:是)?(?:星期|礼拜|周)几|(?:是)?(?:星期|礼拜|周)几(?:，|,|和|跟|\s)*(?:是)?(?:几月)?几[号日]|(?:是)?(?:几月)?几[号日]|(?:是)?(?:星期|礼拜|周)几|(?:的)?日期(?:是多少)?|(?:是)?什么日子"):
        return Do("date")
    if q(rf"(?:{_PC})?(?:还有|还剩|剩|有)?(?:多少|几格)?(?:电量?|电池)(?:还有|还剩|剩|是)?(?:多少|几格|够不够|够吗)?(?:电)?|(?:{_PC})?(?:在|有没有在|有没有)?充(?:着|上)?电(?:没有|没)?") and re.search(r"电量|电池|多少电|还.*电|充", s):
        return Do("battery")
    m = q(rf"(?:{_PC})?(?:(?P<d>[a-z])\s*盘|硬盘|磁盘|存储)?(?:的)?(?:空间)?(?:还有|还剩|剩|剩余|有)(?:下)?(?:多少|多大)(?:的)?(?:空间|容量|地方)?|(?:{_PC})?(?:(?P<e>[a-z])\s*盘|硬盘|磁盘)(?:的)?(?:空间|容量|剩余空间)?(?:够不够|够吗|满了吗?|满没满|快满了吗?)")
    if m and re.search(r"盘|空间|容量|存储", s):
        return Do("disk", (m.group("d") or m.group("e") or "").upper())
    if q(rf"(?:{_PC})?(?:的)?(?:内存|cpu|处理器|运行内存)(?:占用|占了|占|使用率?|用了|还剩|还有)*(?:多少|高不高|怎么样|情况|率)?|(?:{_PC})?(?:为什么|怎么)?(?:这么|有点|好|很)?(?:卡|慢)(?:不卡)?|什么(?:软件|程序|东西)?(?:最)?(?:占|吃)(?:用)?(?:内存|cpu)(?:最多)?") \
            and re.search(r"内存|cpu|处理器|电脑.*(?:卡|慢)", s):
        return Do("load")
    if q(rf"(?:{_PC})?(?:连(?:的|着)?|用的?)(?:是)?(?:哪个|什么)(?:wi-?\s?fi|网络?|无线网?)|(?:{_PC})?(?:有没有)?(?:联网|上网|网络)(?:了?没有?|正常|好着|通不通|怎么样|连上)?"):
        return Do("net")
    if q(rf"(?:{_PC})?(?:开机|开着|开了)(?:有)?(?:多久|多长时间|几个小时)"):
        return Do("uptime")
    m = q(rf"{_PC}(?:声音|音量)(?:现在)?(?:是|有|开到)?(?:多少|多大)|(?:{_PC}|屏幕)(?:的)?亮度(?:是)?(?:多少|多高)")
    if m:
        return Do("volume?" if re.search("声音|音量", s) else "brightness?")
    more = osjobs.parse(text) or filejobs.parse(text)      # 静音、别睡、换音箱、定时关机、设置页；建文件夹、移动、整理、压缩
    if more is not None and more[0] in ("mkdir", "newfile") and raw != text and (named := filejobs.parse(raw)) is not None and named[0] == more[0]:
        more = named      # “叫 2026 春节”：名字里的空格是他要的
    return Do(*more) if more is not None else None


# ---------------------------------------------------------------- 系统接口

def _ps(script: str, timeout: float = 8.0) -> str:
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ErrorActionPreference='Stop';" + script],
                       capture_output=True, timeout=timeout, creationflags=_HIDDEN)
    if p.returncode:
        raise OSError(p.stderr.decode("utf-8", "replace").strip()[:200] or "powershell 失败")
    return p.stdout.decode("utf-8", "replace").strip()


def master_volume(pct: Optional[int] = None) -> int:
    """读 / 设整台电脑的音量（0–100）；设的时候顺便取消静音。"""
    return _win_volume(pct) if WIN else SYS.master_volume(pct)


def win_mute(on: bool) -> bool:
    """Windows：整台电脑静音 / 取消，返回现在是不是静音。"""
    return bool(_win_volume(None, on))


def _win_volume(pct: Optional[int], mute: Optional[bool] = None) -> int:
    import ctypes as ct
    import uuid
    P, U, F = ct.c_void_p, ct.c_uint32, ct.c_float
    guid = lambda v: (ct.c_ubyte * 16).from_buffer_copy(uuid.UUID(v).bytes_le)

    def call(ptr, slot, *args):
        hr = ct.WINFUNCTYPE(ct.c_int32, P, *(type(x) for x in args))(ct.cast(ptr, ct.POINTER(ct.POINTER(P))).contents[slot])(ptr, *args)
        if hr < 0:
            raise OSError(hr)

    ole, held = ct.WinDLL("ole32"), []
    inited = ole.CoInitializeEx(None, 0) >= 0
    try:
        dev, end, vol = P(), P(), P()
        if ole.CoCreateInstance(ct.byref(guid("bcde0395-e52f-467c-8e3d-c4579291692e")), None, 23,
                                ct.byref(guid("a95664d2-9614-4f35-a746-de8db63617e6")), ct.byref(dev)) < 0:
            raise OSError("没有声音设备")
        held.append(dev)
        call(dev, 4, U(0), U(0), ct.pointer(end))
        held.append(end)
        call(end, 3, ct.pointer(guid("5cdf2c82-841e-4546-9722-0cf74078229a")), U(23), P(), ct.pointer(vol))
        held.append(vol)
        if pct is not None:
            call(vol, 7, F(max(0, min(100, pct)) / 100.0), P())
            if pct > 0:
                call(vol, 14, ct.c_int32(0), P())
        if mute is not None:
            call(vol, 14, ct.c_int32(int(mute)), P())
            quiet = ct.c_int32()
            call(vol, 15, ct.pointer(quiet))
            return int(quiet.value != 0)
        now = F()
        call(vol, 9, ct.pointer(now))
        return round(now.value * 100)
    finally:
        for p in reversed(held):
            ct.WINFUNCTYPE(U, P)(ct.cast(p, ct.POINTER(ct.POINTER(P))).contents[2])(p)
        if inited:
            ole.CoUninitialize()


def brightness(pct: Optional[int] = None, by: Optional[int] = None) -> int:
    if not WIN:
        return SYS.brightness(pct, by)
    get = "(Get-CimInstance -Namespace root/wmi WmiMonitorBrightness|select -First 1).CurrentBrightness"
    if pct is None and by is None:
        return int(_ps(get))
    want = str(int(pct)) if pct is not None else f"[Math]::Max(5,[Math]::Min(100,[int]({get})+({int(by)})))"
    return int(_ps(f"$v={want};$m=Get-CimInstance -Namespace root/wmi WmiMonitorBrightnessMethods|select -First 1;"
                   f"$null=Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=[uint32]0;Brightness=[byte]$v}};"
                   f"Start-Sleep -Milliseconds 250;{get}"))


def dark_mode(on: bool) -> bool:
    if not WIN:
        return SYS.dark_mode(on)
    import ctypes
    import winreg
    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE | winreg.KEY_READ) as k:
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 0 if on else 1)
        now = winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, ctypes.c_wchar_p("ImmersiveColorSet"), 2, 500, None)
    return now is bool(on)


def radio(kind: str, on: Optional[bool] = None) -> str:
    """kind：Bluetooth / WiFi。返回 On / Off / none（没有这个硬件）。on=None 只读。"""
    if not WIN:
        return SYS.radio(kind, on)
    script = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$at=([System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function W($o,$t){$k=$at.MakeGenericMethod($t).Invoke($null,@($o));$null=$k.Wait(5000);$k.Result}
$null=[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime]
$null=[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime]
$null=W ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$r=(W ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]))|?{[string]$_.Kind -eq 'KIND'}|select -First 1
if(!$r){'none';exit}
SET
[string]$r.State"""
    setter = "" if on is None else f"$null=W ($r.SetStateAsync('{'On' if on else 'Off'}')) ([Windows.Devices.Radios.RadioAccessStatus]);Start-Sleep -Milliseconds 300"
    return _ps(script.replace("KIND", kind).replace("SET", setter), 14.0)


def bin_count() -> int:
    if not WIN:
        return SYS.bin_count()
    import ctypes

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]
    i = Info()
    i.cbSize = ctypes.sizeof(Info)
    if ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(i)) != 0:
        raise OSError("读不到回收站")
    return int(i.i64NumItems)


def empty_bin() -> bool:
    if not WIN:
        return SYS.empty_bin()
    import ctypes
    ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 1 | 2 | 4)
    return bin_count() == 0


def disks() -> list:
    if not WIN:      # 不分盘符，就一块
        return [("", *shutil.disk_usage(os.path.expanduser("~")))]
    return [(c, *shutil.disk_usage(f"{c}:\\")) for c in "CDEFGHIJ" if os.path.exists(f"{c}:\\")]


def _gb(n: float) -> str:
    return f"{n / 1024 ** 4:.1f} T" if n >= 1024 ** 4 else f"{round(n / 1024 ** 3)} G"


def memory_by_app() -> dict:
    """{程序名: 占了多少字节}"""
    by: dict = {}
    if MAC:
        by = macsys.memory_by_app()
    if WIN:      # 逐个进程问要 4 秒，tasklist 一次给全
        import csv
        raw = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, timeout=8, creationflags=_HIDDEN).stdout.decode("mbcs", "replace")
        for row in csv.reader(raw.splitlines()):
            if len(row) >= 5:
                name = re.sub(r"\.exe$", "", row[0], flags=re.I)
                by[name] = by.get(name, 0) + int(re.sub(r"\D", "", row[4]) or 0) * 1024
    if not (WIN or MAC):
        import psutil
        for p in psutil.process_iter(["name", "memory_info"]):
            if p.info["memory_info"]:
                by[p.info["name"] or ""] = by.get(p.info["name"] or "", 0) + p.info["memory_info"].rss
    return by


def load() -> str:
    import psutil
    cpu, mem, by = psutil.cpu_percent(0.4), psutil.virtual_memory(), memory_by_app()
    by = {k: v for k, v in by.items() if k and k.lower() not in ("memcompression", "memory compression", "system", "registry", "svchost", "explorer")}
    top = sorted(by.items(), key=lambda kv: -kv[1])[:2]
    return (f"处理器用了百分之 {round(cpu)}，内存用了百分之 {round(mem.percent)}。"
            + ("最占内存的是" + "，其次是".join(f" {k}，{v / 1024 ** 3:.1f} G" for k, v in top) + "。" if top else ""))


def net() -> str:
    raw = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, timeout=5, creationflags=_HIDDEN).stdout if WIN else b""      # macOS 要定位权限才给 WiFi 名字，不为这个去要
    for enc in ("utf-8", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            text = ""
    m = re.search(r"^\s*SSID\s*:\s*(.+?)\s*$", text, re.M)
    at = m.group(1) if m else SYS.wifi_name() if not (WIN or MAC) else ""
    import socket
    try:
        socket.create_connection(("www.baidu.com", 443), 3).close()
        ok = True
    except OSError:
        ok = False
    wifi = f"连着 WiFi {at}，" if at else ""
    return wifi + ("网是通的。" if ok else "但是上不了网。" if wifi else "没连上网。")


_WEEK = "一二三四五六日"


def question(do: Do) -> str:
    """收不回来的事先问什么。返回空串表示不用问、直接照 run 的结果说。"""
    if do.name in osjobs.RISKY:
        return osjobs.question(do.name, do.value)
    if do.name in filejobs.RISKY:
        return filejobs.question(do.name, do.value)
    if do.name == "empty-bin":
        n = bin_count()
        return f"回收站里有 {n} 样东西，清空就找不回来了，要清吗？" if n else ""
    if do.name == "wifi":
        return "关了 WiFi 我也断网，就帮不上忙了，要关吗？"
    return f"强制结束{do.value or '这个程序'}，没保存的会丢，要结束吗？"


def run(do: Do, kill: Optional[Callable[[str], str]] = None) -> str:
    """办事，返回要说的话。办不成抛异常。"""
    v, name = do.value, do.name
    if name == "time":
        t = time.localtime()
        half = "凌晨" if t.tm_hour < 6 else "上午" if t.tm_hour < 12 else "中午" if t.tm_hour < 13 else "下午" if t.tm_hour < 18 else "晚上"
        return f"{half} {t.tm_hour if t.tm_hour <= 12 else t.tm_hour - 12} 点" + (f" {t.tm_min} 分。" if t.tm_min else "整。")
    if name == "tokens":
        return usage.say(*v, prices=settings_store.SettingsStore(settings_store.default_config_path(), persist=False).get("preferences").get("token_prices"))
    if name == "date":
        t = time.localtime()
        return f"今天 {t.tm_mon} 月 {t.tm_mday} 号，星期{_WEEK[t.tm_wday]}。"
    if name == "disk":
        if not WIN:
            _, total, _used, free = disks()[0]
            return f"{'这台电脑不分盘，' if v else ''}硬盘还剩 {_gb(free)}{'，快满了' if free < total * 0.08 else ''}。"
        got = [(c, total, free) for c, total, _used, free in disks() if not v or c == v]
        return "，".join(f"{c} 盘还剩 {_gb(free)}{'，快满了' if free < total * 0.08 else ''}" for c, total, free in got) + "。" if got else f"没有 {v} 盘。"
    if name == "load":
        return load()
    if name == "uptime":
        import psutil
        h = (time.time() - psutil.boot_time()) / 3600
        return f"开了 {h / 24:.1f} 天了。" if h >= 48 else f"开了 {round(h)} 个小时了。" if h >= 1.5 else f"开了 {round(h * 60)} 分钟。"
    if name == "battery":
        import psutil
        b = psutil.sensors_battery()
        if b is None:
            return "这台电脑没有电池。"
        left = f"，还能用 {b.secsleft / 3600:.1f} 个小时" if not b.power_plugged and 0 < b.secsleft < 86400 else ""
        return f"还有百分之 {round(b.percent)} 的电{'，正插着电源' if b.power_plugged else left}。"
    if name == "net":
        return net()
    if name == "volume":
        got = master_volume(v)
        if abs(got - v) > 2:
            raise OSError("音量没变")
        return f"电脑音量到百分之 {got} 了。"
    if name == "volume-by":
        was = master_volume()
        want = min(100, max(0, was + v))
        got = master_volume(want) if want != was else was
        if abs(got - want) > 2:
            raise OSError("音量没变")
        return f"电脑音量到百分之 {got} 了。" if want != was else "已经最大了。" if v > 0 else "已经没声了。"
    if name == "volume?":
        return f"电脑音量是百分之 {master_volume()}。"
    if name in ("brightness", "brightness-by", "brightness?"):
        got = brightness(v if name == "brightness" else None, v if name == "brightness-by" else None)
        return f"亮度是百分之 {got}。" if name.endswith("?") else f"亮度到百分之 {got} 了。"
    if name == "dark":
        if not dark_mode(v):
            raise OSError("没改成")
        return "换成深色了。" if v else "换成浅色了。"
    if name in ("bluetooth", "wifi"):
        cn = "蓝牙" if name == "bluetooth" else "WiFi"
        got = radio("Bluetooth" if name == "bluetooth" else "WiFi", bool(v))
        if got == "none":
            return f"没找到{cn}，这台电脑可能没有。"
        if (got == "On") is not bool(v):
            raise OSError(f"{cn} 还是 {got}")
        return f"{cn}{'开了' if v else '关了'}。"
    if name == "empty-bin":
        if bin_count() == 0:
            return "回收站本来就是空的。"
        if not empty_bin():
            raise OSError("没清空")
        return "回收站清空了。"
    if name == "kill":
        if kill is None:
            raise OSError("不知道结束哪个")
        return kill(str(v or ""))
    return filejobs.run(name, v) if isinstance(v, tuple) and name in filejobs.JOBS else osjobs.run(name, v)
