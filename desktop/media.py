"""系统媒体会话（Windows SMTC）：读真实播放状态，让“播放 / 继续播放 / 暂停”变成幂等操作。

为什么需要：网页播放器的播放键、空格键都是“切换”。视频已经在播时模型再点一次（或快通道再按一次空格），
就变成了暂停——实测“点开视频后又点一下把它停了”。这里不猜，直接问系统：
- 已经在播还说“播放 / 继续播放” → 什么都不做；
- 点开视频后 → 轮询到 Playing 就立刻完成，不再进入下一轮看图（省一整轮模型调用，也杜绝第二下点击）；
- 暂停 / 继续优先用 SMTC 的 TryPause / TryPlay（后台、不抢键鼠、不是切换）。

实现：常驻一个隐藏的 PowerShell 子进程跑一个读写循环（冷启动约 0.5s，之后每次查询几毫秒），
行协议：status / play [应用] / pause [应用] → 一行 JSON。非 Windows 或任何失败都返回 None（= 未知，调用方按原逻辑走）。
"""
from __future__ import annotations

import json
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import List, Optional

IS_WINDOWS = sys.platform == "win32"
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_LOOP = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$MT = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$PT = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1' } | Select-Object -First 1
function W($op, $t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); if (!$task.Wait(1500)) { throw 'timeout' }; return $task.Result }
$mgr = W ($MT::RequestAsync()) $MT
function Info($s) {
    $title = ''
    try { $p = W ($s.TryGetMediaPropertiesAsync()) $PT; if ($p) { $title = [string]$p.Title } } catch {}
    return @{ app = [string]$s.SourceAppUserModelId; status = [string]$s.GetPlaybackInfo().PlaybackStatus; title = $title }
}
function Pick($hint, $want) {
    $all = @($mgr.GetSessions())
    if ($hint) { $m = @($all | Where-Object { $_.SourceAppUserModelId -like ('*' + $hint + '*') }); if ($m.Count -gt 0) { $all = $m } }
    $hit = @($all | Where-Object { [string]$_.GetPlaybackInfo().PlaybackStatus -eq $want })
    if ($hit.Count -gt 0) { return $hit[0] }
    $cur = $mgr.GetCurrentSession(); if ($cur) { return $cur }
    if ($all.Count -gt 0) { return $all[0] }
    return $null
}
[Console]::WriteLine('{"ready":true}')
while ($true) {
    $line = [Console]::ReadLine()
    if ($line -eq $null -or $line -eq 'quit') { break }
    try {
        $parts = $line.Split(' ', 2); $cmd = $parts[0]; $hint = $(if ($parts.Count -gt 1) { $parts[1] } else { '' })
        if ($cmd -eq 'status') {
            $out = @(); foreach ($s in $mgr.GetSessions()) { $out += ,(Info $s) }
            [Console]::WriteLine((ConvertTo-Json -Compress -Depth 3 -InputObject @{ ok = $true; sessions = $out }))
        } elseif ($cmd -eq 'play' -or $cmd -eq 'pause') {
            $s = Pick $hint $(if ($cmd -eq 'play') { 'Paused' } else { 'Playing' })
            if ($s -eq $null) { [Console]::WriteLine('{"ok":false,"reason":"no-session"}'); continue }
            $r = $(if ($cmd -eq 'play') { W ($s.TryPlayAsync()) ([bool]) } else { W ($s.TryPauseAsync()) ([bool]) })
            [Console]::WriteLine((ConvertTo-Json -Compress -InputObject @{ ok = [bool]$r; app = [string]$s.SourceAppUserModelId }))
        } else { [Console]::WriteLine('{"ok":false,"reason":"bad-command"}') }
    } catch { [Console]::WriteLine((ConvertTo-Json -Compress -InputObject @{ ok = $false; reason = [string]$_ })) }
}
"""


@dataclass(frozen=True)
class MediaSession:
    app: str
    status: str   # Playing / Paused / Stopped / Changing / Closed / Opened
    title: str = ""

    @property
    def playing(self) -> bool:
        return self.status == "Playing"


class MediaControl:
    """常驻 SMTC 查询器。线程安全；任何异常 / 超时都返回 None 并在下次调用时重启子进程（连续失败 3 次后停用）。"""

    def __init__(self, timeout: float = 1.2, start_timeout: float = 4.0, spawn=None):
        self.timeout = timeout
        self.start_timeout = start_timeout
        self._spawn = spawn or self._default_spawn
        self._proc = None
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._fails = 0
        self.disabled = not IS_WINDOWS and spawn is None

    @staticmethod
    def _default_spawn():
        return subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _LOOP],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_HIDDEN)

    def warm(self) -> None:
        """后台预热（不阻塞）：第一次真正查询时就不用等 PowerShell 冷启动。"""
        if not self.disabled:
            threading.Thread(target=self.sessions, name="media-warm", daemon=True).start()

    def _reader(self, proc) -> None:
        for raw in iter(proc.stdout.readline, b""):
            self._lines.put(raw.decode("utf-8", "replace").strip())
        self._lines.put(None)

    def _ensure(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._lines = queue.Queue()
        self._proc = self._spawn()
        threading.Thread(target=self._reader, args=(self._proc,), name="media-smtc", daemon=True).start()
        first = self._read(self.start_timeout)
        return bool(first and first.get("ready"))

    def _read(self, timeout: float) -> Optional[dict]:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                line = self._lines.get(timeout=left)
            except queue.Empty:
                return None
            if line is None:
                return None
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except ValueError:
                    continue

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def _ask(self, line: str) -> Optional[dict]:
        if self.disabled:
            return None
        with self._lock:
            try:
                if not self._ensure():
                    raise RuntimeError("SMTC 助手启动失败")
                self._proc.stdin.write((line + "\n").encode("utf-8"))
                self._proc.stdin.flush()
                out = self._read(self.timeout)
                if out is None:
                    raise RuntimeError("SMTC 查询超时")
                self._fails = 0
                return out
            except Exception:
                self._kill()
                self._fails += 1
                if self._fails >= 3:
                    self.disabled = True
                return None

    def sessions(self) -> Optional[List[MediaSession]]:
        out = self._ask("status")
        if not out or not out.get("ok"):
            return None
        raw = out.get("sessions") or []
        if isinstance(raw, dict):  # PowerShell 单元素数组可能被压成对象
            raw = [raw]
        return [MediaSession(str(s.get("app", "")), str(s.get("status", "")), str(s.get("title", "") or ""))
                for s in raw if isinstance(s, dict)]

    def play(self, app_hint: str = "") -> Optional[bool]:
        out = self._ask(("play " + _hint(app_hint)).strip())
        return None if out is None else bool(out.get("ok"))

    def pause(self, app_hint: str = "") -> Optional[bool]:
        out = self._ask(("pause " + _hint(app_hint)).strip())
        return None if out is None else bool(out.get("ok"))

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.stdin.write(b"quit\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=1)
                except Exception:
                    pass
            self._kill()


def _proc_name(pid: int) -> str:
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = wintypes.DWORD(520)
        if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return ""
        return buf.value.rsplit("\\", 1)[-1]
    finally:
        k.CloseHandle(h)


_CLSID_ENUM = "bcde0395-e52f-467c-8e3d-c4579291692e"     # MMDeviceEnumerator
_IID_ENUM = "a95664d2-9614-4f35-a746-de8db63617e6"       # IMMDeviceEnumerator
_IID_MGR2 = "77aa99a0-1bd6-484f-8bc7-2c654c9a9b6f"       # IAudioSessionManager2
_IID_CTL2 = "bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"       # IAudioSessionControl2
_IID_METER = "c02216f6-8c67-4b5b-9d00-d008e73e0064"      # IAudioMeterInformation


def _wasapi_levels() -> dict:
    """WASAPI 会话枚举（纯 ctypes，独立于仓库根目录的 media_duck）：{pid: (是否活动, 峰值)}。"""
    import ctypes as ct
    import uuid

    P, I, U, F = ct.c_void_p, ct.c_int32, ct.c_uint32, ct.c_float

    def guid(v):
        return (ct.c_ubyte * 16).from_buffer_copy(uuid.UUID(v).bytes_le)

    def call(ptr, slot, *args):
        table = ct.cast(ptr, ct.POINTER(ct.POINTER(P))).contents
        hr = ct.WINFUNCTYPE(I, P, *(type(x) for x in args))(table[slot])(ptr, *args)
        if hr < 0:
            raise OSError(hr)

    def get(ptr, slot, kind):
        v = kind()
        call(ptr, slot, ct.pointer(v))
        return v.value

    held = []

    def iface(ptr, slot, *args):
        out = P()
        call(ptr, slot, *args, ct.pointer(out))
        held.append(out)
        return out

    ole = ct.WinDLL("ole32")
    inited = ole.CoInitializeEx(None, 0) >= 0
    levels: dict = {}
    try:
        dev = P()
        if ole.CoCreateInstance(ct.byref(guid(_CLSID_ENUM)), None, 23, ct.byref(guid(_IID_ENUM)), ct.byref(dev)) < 0:
            return levels
        held.append(dev)
        endpoint = iface(dev, 4, I(0), I(0))                       # 默认播放设备
        mgr = iface(endpoint, 3, ct.pointer(guid(_IID_MGR2)), U(23), P())
        sessions = iface(mgr, 5)                                   # GetSessionEnumerator
        for i in range(get(sessions, 3, I)):
            try:
                base = iface(sessions, 4, I(i))
                ctl = iface(base, 0, ct.pointer(guid(_IID_CTL2)))
                pid = get(ctl, 14, U)
                active = get(ctl, 3, I) == 1
                meter = iface(base, 0, ct.pointer(guid(_IID_METER)))
                peak = float(get(meter, 3, F))
            except OSError:
                continue
            a, pk = levels.get(pid, (False, 0.0))
            levels[pid] = (a or active, max(pk, peak))
        return levels
    finally:
        for ptr in reversed(held):
            try:
                call(ptr, 2)  # Release
            except Exception:
                pass
        if inited:
            ole.CoUninitialize()


def audio_levels() -> Optional[dict]:
    """各进程音频会话 → {进程名小写: (是否活动, 峰值)}。读的是真实声音输出（WASAPI 峰值表），不依赖网页是否上报 SMTC。
    不可用时返回 None。"""
    if not IS_WINDOWS:
        return None
    try:
        raw = _wasapi_levels()
    except Exception:
        return None
    out: dict = {}
    for pid, (active, peak) in raw.items():
        name = _proc_name(pid).lower()
        if name:
            a, pk = out.get(name, (False, 0.0))
            out[name] = (a or active, max(pk, peak))
    return out


AUDIBLE_PEAK = 0.002


def audible(proc: str, samples: int = 3, gap: float = 0.08, levels=audio_levels) -> Optional[bool]:
    """前台应用此刻是否真的在出声（取几次峰值，避开语句间的静音）。拿不到数据返回 None。"""
    name = str(proc or "").lower()
    if not name:
        return None
    seen = False
    for k in range(max(1, samples)):
        lv = levels()
        if lv is None:
            return None
        a, pk = lv.get(name, (False, 0.0))
        seen = seen or name in lv
        if a and pk >= AUDIBLE_PEAK:
            return True
        if k + 1 < samples:
            time.sleep(gap)
    return False if seen else None


def _hint(app: str) -> str:
    """进程名 → SMTC AppUserModelId 里能匹配上的片段（“Tabbit Browser.exe” → “Tabbit”）。"""
    base = re.sub(r"\.exe$", "", str(app or ""), flags=re.I).strip()
    return re.split(r"[\s._-]+", base)[0] if base else ""


def playing_session(sessions: Optional[List[MediaSession]], app_hint: str = "") -> Optional[MediaSession]:
    if not sessions:
        return None
    hint = _hint(app_hint).lower()
    mine = [s for s in sessions if hint and hint in s.app.lower()] or sessions
    return next((s for s in mine if s.playing), None)


# ---------------------------------------------------------------- 口令意图（纯函数，可离线测试）

_PUNCT = re.compile(r"[\s，,。.！!？?、；;：:“”\"'‘’（）()]+")
_PAUSE = re.compile(r"暂停|停一下|停下(?:来)?|先停|别(?:播|放)了|停止播放|不要(?:播|放)了")
# 纯“播放 / 继续”类口令：没有说具体要播什么（ASR 同音错字如“继谢播放”也算）
_PURE_PLAY = re.compile(r"^(?:请|帮我|给我)?(?:继.|接着|恢复|开始|重新)?(?:播放|播|放)(?:一下|吧|啊|呀|视频|音频|音乐|歌)?(?:吧)?$")
# 带目标的播放：点开 / 打开 / 播放 某个视频、第 N 个……（需要先操作，再用播放状态确认完成）
_TARGET_PLAY = re.compile(r"(?:播放|播一下|放一下|点开|打开|看一?下?|看看).{0,24}(?:视频|音频|歌|音乐|电影|节目|第.{1,3}[个条集期])|"
                          r"(?:播放|播)(?:第.{1,3}[个条集期]|这个|那个)")


def _core(text: str) -> str:
    t = str(text or "")
    if "当前用户要求：" in t:  # fast_chat 的追问包装：只看用户这一句
        t = t.rsplit("当前用户要求：", 1)[1]
    return _PUNCT.sub("", t)


def media_intent(text: str) -> Optional[str]:
    """“pause” / “resume”（纯播放、继续）/ “play”（带目标的播放）/ None。"""
    s = _core(text)
    if not s or len(s) > 40:
        return None
    if _PAUSE.search(s) and not re.search(r"继续|接着|恢复", s):
        return "pause"
    if _PURE_PLAY.match(s):
        return "resume"
    if _TARGET_PLAY.search(s):
        return "play"
    return None
