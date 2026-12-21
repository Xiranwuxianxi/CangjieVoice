"""按对话活动临时避让外部媒体。仅依赖标准库，不设置系统主音量。"""
from __future__ import annotations

import atexit
import ctypes as ct
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace

_MODES = ("duck", "mute", "pause")


def _flag(value):
    if str(value).lower() in ("1", "true", "on", "yes"):
        return True
    if str(value).lower() in ("0", "false", "off", "no"):
        return False
    raise ValueError("invalid enabled")


def _number(value, maximum):
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("expected finite number")
    return min(maximum, max(0.0, n))


@dataclass(frozen=True)
class MediaDuckConfig:
    enabled: bool = True
    mode: str = "duck"
    level: float = 0.12
    hold_s: float = 1.2
    idle: bool = False

    def __post_init__(self):
        if self.mode not in _MODES:
            raise ValueError("mode must be duck, mute or pause")
        object.__setattr__(self, "level", _number(self.level, 0.8))
        object.__setattr__(self, "hold_s", _number(self.hold_s, threading.TIMEOUT_MAX / 2))

    @classmethod
    def from_env(cls):
        cfg = cls()
        for key, suffix in (("enabled", ""), ("mode", "_MODE"), ("level", "_LEVEL"),
                            ("hold_s", "_HOLD_S"), ("idle", "_IDLE")):
            value = os.getenv("AV_MEDIA_DUCK" + suffix)
            if value is not None:
                try:
                    value = value.strip().lower()
                    cfg = replace(cfg, **{key: _flag(value) if key in ("enabled", "idle") else value})
                except ValueError:
                    pass
        return cfg


class NoopAudioDucker:
    def apply(self, mode, level):
        pass

    def restore(self):
        pass


class MediaDucker:
    """引用计数与 VAD 到期时间独立。锁内只做内存操作，永不持锁等待后端。"""

    def __init__(self, config=None, backend=None):
        self.config = config or MediaDuckConfig.from_env()
        self._backend = _Guard() if backend is None else backend
        self._cv = threading.Condition()
        self._counts = Counter()
        self._until = {}
        self._hold_until = 0.0
        self._active = self._closed = False
        self._error = ""
        self._thread = None
        if not isinstance(self._backend, NoopAudioDucker):
            self._thread = threading.Thread(target=self._work, name="media-duck", daemon=True)
            self._thread.start()
            atexit.register(self.close)

    def acquire(self, reason):
        with self._cv:
            if not self._closed:
                self._counts[reason] += 1
                self._cv.notify()

    def release(self, reason):
        with self._cv:
            if self._counts[reason]:
                self._counts[reason] -= 1
                if not self._counts[reason]:
                    del self._counts[reason]
            elif reason in self._until:
                del self._until[reason]
            else:
                return
            if not self._counts and self.config.enabled:
                self._hold_until = time.monotonic() + self.config.hold_s
            self._cv.notify()

    def touch(self, reason, ttl_s=0.2):
        with self._cv:
            if self.config.enabled and not self._closed:
                now = time.monotonic()
                previous = self._until.get(reason, 0)
                self._until[reason] = max(previous, now + ttl_s)
                if previous <= now:
                    self._cv.notify()

    def configure(self, value):
        if value in _MODES:
            value = {"enabled": True, "mode": value}
        elif value in ("on", "off"):
            value = {"enabled": value == "on"}
        if not isinstance(value, dict) or not value or value.keys() - {"enabled", "mode", "level"}:
            raise ValueError("invalid media_duck settings")
        changes = dict(value)
        if "enabled" in changes:
            changes["enabled"] = _flag(changes["enabled"])
        with self._cv:
            self.config = replace(self.config, **changes)
            if not self.config.enabled:
                self._until.clear()
                self._hold_until = 0
            self._cv.notify()

    def _reasons(self, now):
        return set(self._counts).union(k for k, end in self._until.items() if end > now)

    def status(self):
        with self._cv:
            return {**asdict(self.config), "active": self._active,
                    "reasons": sorted(self._reasons(time.monotonic())), "error": self._error}

    def close(self):
        with self._cv:
            self._closed = True
            self._counts.clear()
            self._until.clear()
            self._cv.notify()
        if self._thread:
            self._thread.join()
            atexit.unregister(self.close)

    def _work(self):
        recover = getattr(self._backend, "recover", None)
        if recover:
            try:
                n = recover()
                if n:
                    print(f"media_duck：恢复了上次没来得及还原的 {n} 个媒体会话", flush=True)
            except Exception:
                pass  # 补救失败不影响本次避让
        current = None
        retry = 0
        refresh = 0.0
        while True:
            with self._cv:
                cfg = self.config
                now = time.monotonic()
                closing = self._closed
                for reason, end in list(self._until.items()):
                    if end <= now:
                        self._hold_until = max(self._hold_until, end + cfg.hold_s)
                        del self._until[reason]
                deadline = max(self._hold_until, max(self._until.values(), default=0))
                wanted = cfg.enabled and not closing and (self._counts or deadline > now)
                target = (cfg.mode, cfg.level) if wanted else None
                if target == current and not closing and (not current or now < refresh):
                    timeout = None
                    if current:
                        wake = refresh if self._counts else min(refresh, deadline)
                        timeout = max(0, wake - now)
                    self._cv.wait(timeout)
                    continue
            try:
                if current and current != target:
                    self._backend.restore()
                    current = None
                if target:
                    current = target  # 即使部分应用失败也要尝试恢复
                    self._backend.apply(*target)
                error = ""
                retry = 0
            except Exception as exc:
                error = str(exc)
                retry += 1
            with self._cv:
                self._active = bool(current) and (self._active or not error)
                self._error = error
                # Rescan for streams that started mid-conversation.
                refresh = time.monotonic() + 1.0
                if closing and (not current or retry >= 3):
                    break
                if error and current != target and closing == self._closed:
                    self._cv.wait(0.2 if retry < 3 else 2.0)
        if isinstance(self._backend, _Guard):
            self._backend.close()


def _external(pid, owner):
    return bool(pid and pid > 0 and pid not in (os.getpid(), owner))


def _run(*args):
    return subprocess.run(args, capture_output=True, check=True, timeout=4,
                          encoding="utf-8", errors="replace", env={**os.environ, "LC_ALL": "C"}).stdout.strip()


def _restore_saved(saved, restore):
    """Keep only failed entries for retry. One stale session must not block the rest."""
    failure = None
    for key, original in list(saved.items()):
        try:
            restore(key, original)
            del saved[key]
        except (OSError, subprocess.SubprocessError) as exc:
            failure = exc
    if failure:
        raise failure


def parse_pactl_sink_inputs(text):
    """LC_ALL=C。保留逐声道原始整数，避免百分比取整导致恢复时左右声道失衡。"""
    rows = []
    for block in re.split(r"(?m)^\s*Sink Input #", text)[1:]:
        index = re.match(r"(\d+)", block)
        if not index:
            continue
        row = dict(index=int(index[1]), pid=None, corked=None, muted=None, volume=None, channels=[])
        for line in block.splitlines():
            line = line.strip()
            pid = re.match(r'application\.process\.id\s*=\s*"?(\d+)"?$', line)
            if pid:
                row["pid"] = int(pid[1])
            elif line in ("Corked: yes", "Corked: no"):
                row["corked"] = line.endswith("yes")
            elif line in ("Mute: yes", "Mute: no"):
                row["muted"] = line.endswith("yes")
            elif line.startswith("Volume:"):
                pct = re.search(r"(\d+)%", line)
                if pct:
                    row["volume"] = int(pct[1])
                row["channels"] = [int(n) for n in re.findall(r"(\d+)\s*/\s*\d+%", line)]
        rows.append(row)
    return rows


class LinuxAudioDucker:
    def __init__(self, owner=None):
        self.owner = owner
        self.saved = {}

    def _streams(self):
        for row in parse_pactl_sink_inputs(_run("pactl", "list", "sink-inputs")):
            if _external(row["pid"], self.owner):
                yield (row["index"], row["pid"]), row

    def apply(self, mode, level):
        for key, row in self._streams():
            if key in self.saved or row["corked"] is not False or row["muted"] is True:
                continue
            if mode == "duck":
                original = row["channels"]
                if not original or max(original) <= round(level * 65536):
                    continue
                scale = round(level * 65536) / max(original)
                target = [str(round(v * scale)) for v in original]
                cmd = ("pactl", "set-sink-input-volume", str(key[0]))
            else:  # pactl 不提供单流暂停，pause 退回静音
                if row["muted"] is not False:
                    continue
                cmd = ("pactl", "set-sink-input-mute", str(key[0]))
                target, original = ["1"], ["0"]
            _run(*cmd, *target)
            self.saved[key] = (*cmd, *map(str, original))

    def restore(self):
        if not self.saved:
            return
        live = dict(self._streams())

        def restore_stream(key, cmd):
            if key in live:  # 即使此时已 cork，也还原同一条流
                _run(*cmd)

        _restore_saved(self.saved, restore_stream)


class MacOSAudioDucker:
    def __init__(self):
        self.saved = {}

    @staticmethod
    def _tell(app, command):
        return _run("osascript", "-e", f'if application "{app}" is running then\n'
                    f'tell application "{app}"\n{command}\nend tell\nend if')

    def apply(self, mode, level):
        target = 0 if mode == "mute" else round(level * 100)
        change = ('pause\nreturn "paused"' if mode == "pause" else
                  f"set originalVolume to sound volume\nif originalVolume > {target} then\n"
                  f"set sound volume to {target}\nreturn originalVolume\nend if")
        for app in ("Music", "Spotify"):
            if app in self.saved:
                continue
            try:
                result = self._tell(app, f"if player state is playing then\n{change}\nend if")
                if result == "paused":
                    self.saved[app] = "if player state is paused then play"
                elif result.isdigit():
                    self.saved[app] = f"set sound volume to {int(result)}"
            except subprocess.CalledProcessError:
                continue  # 可能未安装其中一个播放器

    def restore(self):
        _restore_saved(self.saved, self._tell)


# WASAPI COM。接口指针的生存期由 ExitStack 管理，音量接口另持有到恢复结束。
_P = ct.c_void_p
_U = ct.c_uint32
_I = ct.c_int32
_F = ct.c_float


def _guid(value):
    return (ct.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)


def _check(hr):
    if hr < 0:
        raise OSError(f"WASAPI HRESULT 0x{hr & 0xffffffff:08x}")
    return hr


def _call(ptr, slot, *args):
    table = ct.cast(ptr, ct.POINTER(ct.POINTER(_P))).contents
    signature = ct.WINFUNCTYPE(_I, _P, *(type(a) for a in args))
    return _check(signature(table[slot])(ptr, *args))


def _get(ptr, slot, kind):
    value = kind()
    _call(ptr, slot, ct.pointer(value))
    return value.value


def _interface(stack, ptr, slot, *args):
    result = _P()
    _call(ptr, slot, *args, ct.pointer(result))
    stack.callback(_call, result, 2)
    return result


@contextmanager
def _com():
    ole = ct.WinDLL("ole32")
    hr = ole.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    _check(hr)
    try:
        yield ole
    finally:
        ole.CoUninitialize()


def _session_controls(ole, stack):
    devices = _P()
    _check(ole.CoCreateInstance(ct.byref(_guid("bcde0395-e52f-467c-8e3d-c4579291692e")),
                                None, 23, ct.byref(_guid("a95664d2-9614-4f35-a746-de8db63617e6")),
                                ct.byref(devices)))
    stack.callback(_call, devices, 2)
    endpoint = _interface(stack, devices, 4, _I(0), _I(0))  # eRender, eConsole
    manager = _interface(stack, endpoint, 3, ct.pointer(_guid("77aa99a0-1bd6-484f-8bc7-2c654c9a9b6f")),
                         _U(23), _P())
    return _interface(stack, manager, 5)  # IAudioSessionManager2.GetSessionEnumerator


def _eligible(pid, state, system, owner=None):
    return state == 1 and not system and _external(pid, owner)


def _wstr(ole, ptr, slot):
    raw = _get(ptr, slot, _P)
    try:
        return ct.wstring_at(raw)
    finally:
        ole.CoTaskMemFree(_P(raw))


def _all_sessions(ole):
    """默认播放设备上的全部会话（含不活动的）：(实例 ID, ISimpleAudioVolume, 信息)。"""
    with ExitStack() as stack:
        sessions = _session_controls(ole, stack)
        for i in range(_get(sessions, 3, _I)):
            with ExitStack() as item:
                try:
                    base = _interface(item, sessions, 4, _I(i))
                    ctl = _interface(item, base, 0, ct.pointer(_guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")))
                    pid = _get(ctl, 14, _U)
                    key = _wstr(ole, ctl, 13)
                    vol = _interface(item, base, 0, ct.pointer(_guid("87ce5498-68d6-44e5-9215-6da47ef883d8")))
                    info = dict(pid=pid, state=_get(ctl, 3, _I), system=_call(ctl, 15) == 0, sid=_wstr(ole, ctl, 12),
                                volume=_get(vol, 4, _F), muted=bool(_get(vol, 6, _I)))
                except OSError:
                    continue  # 枚举过程中会话可能已经退出
                yield key, vol, info


def _sessions(ole, owner):
    for key, vol, info in _all_sessions(ole):
        if _eligible(info["pid"], info["state"], info["system"], owner):
            yield key, vol, info


# 改过的会话记到这个文件里。服务连同守护进程被强杀（关悬浮窗会 taskkill /T）时
# 守护进程来不及恢复，下次启动按记录把仍停在我们设的值的会话改回去。
def state_path():
    p = os.environ.get("AV_MEDIA_DUCK_STATE")
    if p is not None:
        return p or None  # 设成空串 = 不记录
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".media-duck.json")


def _alive(pid):
    if not pid or sys.platform != "win32":
        return False
    k32 = ct.WinDLL("kernel32")
    k32.OpenProcess.restype = _P
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ct.c_ulong()
        return bool(k32.GetExitCodeProcess(_P(h), ct.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(_P(h))


def _write_state(path, sessions):
    if not path:
        return
    try:
        if not sessions:
            if os.path.exists(path):
                os.remove(path)
            return
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "sessions": sessions}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass  # 记录失败只影响强杀后的补救，不影响正常避让


def recover_stale(path=None):
    """按上次留下的记录恢复会话，返回恢复了几个。记录的守护进程还活着就不动它。"""
    path = state_path() if path is None else path
    if not path or not os.path.exists(path) or sys.platform != "win32":
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        sessions = data.get("sessions") or {}
        owner = data.get("pid")
    except (OSError, ValueError, AttributeError):
        sessions, owner = {}, None
    if owner and owner != os.getpid() and _alive(owner):
        return 0
    restored = 0
    if isinstance(sessions, dict) and sessions:
        by_sid = {r.get("sid"): r for r in sessions.values() if isinstance(r, dict) and r.get("sid")}
        with _com() as ole:
            for key, vol, info in _all_sessions(ole):
                rec = sessions.get(key) or by_sid.get(info["sid"])
                if not isinstance(rec, dict):
                    continue
                try:
                    if rec.get("slot") == 5 and info["muted"]:
                        _call(vol, 5, _I(0), _P())
                    elif rec.get("slot") == 3 and abs(info["volume"] - float(rec.get("target", -1))) < 0.01:
                        _call(vol, 3, _F(float(rec["original"])), _P())
                    else:
                        continue  # 用户已经自己改过，不覆盖
                    restored += 1
                except (OSError, ValueError, KeyError):
                    continue
    try:
        os.remove(path)
    except OSError:
        pass
    return restored


# 保留成功暂停的 WinRT 对象本身，同一浏览器的多个标签页可能共享 AppUserModelId。
_SMTC = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$type = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1
function Wait-MediaOperation($operation, $resultType) {
    $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
    if (!$task.Wait(3000)) { throw 'SMTC timeout' }
    return $task.Result
}
$manager = Wait-MediaOperation ($type::RequestAsync()) $type
$paused = @()
try {
    foreach ($s in $manager.GetSessions()) {
        try {
            if ($s.GetPlaybackInfo().PlaybackStatus.ToString() -eq 'Playing') {
                if (Wait-MediaOperation ($s.TryPauseAsync()) ([bool])) { $paused += $s }
            }
        } catch { continue }
    }
    if ($paused.Count -gt 0) {
        [Console]::WriteLine('paused')
        $null = [Console]::ReadLine()
    }
} finally {
    foreach ($s in $paused) {
        try {
            if ($s.GetPlaybackInfo().PlaybackStatus.ToString() -eq 'Paused') {
                $null = Wait-MediaOperation ($s.TryPlayAsync()) ([bool])
            }
        } catch {}
    }
}
"""
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Win32AudioDucker:
    def __init__(self, owner=None, state=None):
        self.owner = owner
        self.state = state  # 记录文件路径；None = 不记录（测试默认）
        self.saved = {}
        self._journal = {}
        self._stack = ExitStack()
        self._ole = None
        self._smtc = None

    def list_active_sessions(self):
        if sys.platform != "win32":
            return []
        with _com() as ole:
            return [info for _, _, info in _sessions(ole, self.owner)]

    def _pause(self):
        if self._smtc is None:
            try:
                self._smtc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                     "-Command", _SMTC], creationflags=_HIDDEN, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                return self._smtc.stdout.readline().strip() == b"paused"
            except OSError:
                return False
        return self._smtc.poll() is None

    def apply(self, mode, level):
        if mode == "pause" and self._pause():
            return
        if self._ole is None:
            self._ole = self._stack.enter_context(_com())
        for key, vol, row in _sessions(self._ole, self.owner):
            if key in self.saved or row["muted"]:
                continue
            if mode == "duck":
                if row["volume"] <= level:
                    continue
                slot, target, original = 3, _F(level), _F(row["volume"])
            else:
                slot, target, original = 5, _I(1), _I(0)
            # 先落盘再改：改完立刻被强杀也有记录可恢复
            self._journal[key] = dict(sid=row.get("sid"), slot=slot, original=original.value, target=target.value)
            _write_state(self.state, self._journal)
            _call(vol, slot, target, _P())
            _call(vol, 1)  # AddRef，切换默认设备后也能恢复原会话
            self._stack.callback(_call, vol, 2)
            self.saved[key] = (vol, slot, original, _P())

    def restore(self):
        if self._smtc is not None:
            with self._smtc as proc:
                proc.stdin.close()  # EOF → PowerShell finally
            self._smtc = None
        try:
            _restore_saved(self.saved, lambda key, args: _call(*args))
        finally:
            self._journal = {k: v for k, v in self._journal.items() if k in self.saved}
            _write_state(self.state, self._journal)
        self._stack.close()
        self._ole = None



class _Guard:
    """真实后端独立持有原值。服务异常退出时，管道 EOF 仍能触发恢复。"""

    def __init__(self):
        self.proc = None

    def _request(self, args):
        p = self.proc
        p.stdin.write(json.dumps(args).encode() + b"\n")
        p.stdin.flush()
        response = p.stdout.readline()
        if not response:
            raise OSError("media_duck helper exited")
        error = json.loads(response)
        if error:
            raise OSError(error)

    def apply(self, mode, level):
        if self.proc is None or self.proc.poll() is not None:
            self.close()
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-B", "-u", os.path.abspath(__file__), "--guard", str(os.getpid())],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=_HIDDEN,
                start_new_session=os.name != "nt")
        self._request([mode, level])

    def restore(self):
        if self.proc is not None and self.proc.poll() is None:
            self._request(None)

    def recover(self):
        return recover_stale() if sys.platform == "win32" else 0

    def close(self):
        if self.proc is not None:
            with self.proc as p:
                p.stdin.close()
            self.proc = None


def _serve(backend, reader, writer):
    try:
        for line in reader:
            try:
                args = json.loads(line)
                if args is None:
                    backend.restore()
                else:
                    backend.apply(*args)
                error = ""
            except Exception as exc:
                error = str(exc)
            writer.write(json.dumps(error).encode() + b"\n")
            writer.flush()
    finally:
        for _ in range(3):
            try:
                backend.restore()
                break
            except Exception:
                time.sleep(0.2)


if __name__ == "__main__" and sys.argv[1:2] == ["--guard"]:
    owner_pid = int(sys.argv[2])
    if sys.platform == "win32":
        native = Win32AudioDucker(owner_pid, state_path())
    elif sys.platform == "darwin":
        native = MacOSAudioDucker()
    elif sys.platform.startswith("linux"):
        native = LinuxAudioDucker(owner_pid)
    else:
        native = NoopAudioDucker()
    worker = threading.Thread(target=_serve, args=(native, sys.stdin.buffer, sys.stdout.buffer), daemon=True)
    worker.start()
    worker.join()
