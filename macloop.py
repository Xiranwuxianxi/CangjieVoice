"""Mac 上拿电脑正在放的声音（CoreAudio 的 process tap，macOS 14.2 以上）。给 loopback.py 用。

不用 ScreenCaptureKit：它一开，系统就当你在共享屏幕，别的软件的通知可能全都不弹。
只在别的软件真的在出声时才录，停了一会儿就收；录的时候菜单栏有个紫点。只是抄一份，放出来的声音一点不变。

权限（录屏与系统录音）只在用户自己打开设置里那个开关时问一次，见 ask()。别的时候没有权限就当没有这个功能，绝不弹窗。
没给权限时系统不报错，只给一片安静，所以给没给要直接问系统，不能靠听。

也能只录一个软件（--hear 后面带它的进程号）：长活里要听它操作的那个窗口时用，见 ear.py。别的软件的声音一点都不进来。

录音放在一个单独的小进程里（python macloop.py --hear），跟 Linux 上用 parec 一样：服务崩了它自己就收；
临时设备只有它看得见，不会混进语音服务自己的设备列表。
"""
from __future__ import annotations

import ctypes as ct
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from contextlib import ExitStack

from macaudio import _SYSTEM, _ca, _name, _now, _read

HEAD = struct.Struct("<ddI")      # 每一小段前面：什么时刻放的、采样率、多少字节
OURS = "CangjieVoice-hearing-"    # 临时设备的编号，后面是进程号

# ---------------------------------------------------------------- 小进程：真正录的地方


class _Format(ct.Structure):
    _fields_ = [("rate", ct.c_double)] + [(k, ct.c_uint32) for k in ("kind", "flags", "packet", "frames", "frame", "channels", "bits", "_")]


class _Buffer(ct.Structure):
    _fields_ = [("channels", ct.c_uint32), ("size", ct.c_uint32), ("data", ct.c_void_p)]


class _Buffers(ct.Structure):
    _fields_ = [("n", ct.c_uint32), ("first", _Buffer)]


class _Stamp(ct.Structure):
    _fields_ = [("sample", ct.c_double), ("host", ct.c_uint64), ("scalar", ct.c_double), ("word", ct.c_uint64), ("smpte", ct.c_byte * 24),
                ("flags", ct.c_uint32), ("_", ct.c_uint32)]


_PROC = ct.CFUNCTYPE(ct.c_int32, ct.c_uint32, ct.c_void_p, ct.POINTER(_Buffers), ct.POINTER(_Stamp), ct.c_void_p, ct.c_void_p, ct.c_void_p)


def _ok(err: int, what: str) -> None:
    if err:
        raise OSError(f"{what}：{err}")


def _dictionary(stack: ExitStack, d: dict) -> ct.c_void_p:
    import plistlib
    cf, raw = _ca()[1], plistlib.dumps(d)
    cf.CFDataCreate.restype = cf.CFPropertyListCreateWithData.restype = ct.c_void_p
    data = ct.c_void_p(cf.CFDataCreate(None, raw, ct.c_long(len(raw))))
    stack.callback(cf.CFRelease, data)
    out = ct.c_void_p(cf.CFPropertyListCreateWithData(None, data, ct.c_ulong(0), None, None))
    stack.callback(cf.CFRelease, out)
    return out


def _description(only=()):
    """录哪些：所有软件，或者只要 only 这几个（CoreAudio 里的编号），混成一路。不静音（放出来的照旧），只有自己看得见。"""
    import objc
    d = objc.lookUpClass("CATapDescription").alloc()
    d = d.initMonoMixdownOfProcesses_(list(only)) if only else d.initMonoGlobalTapButExcludeProcesses_([])
    d.setPrivate_(True)
    d.setMuteBehavior_(0)      # CATapUnmuted
    d.setName_("CangjieVoice")
    return d


def _belongs(p: int, pid: int) -> bool:
    """p 是不是这个软件的：它自己、它开的、替它干活的（浏览器的声音是辅助进程放的）。助手自己永远不算。"""
    import psutil

    import macsys
    if p in (os.getpid(), os.getppid()):
        return False
    if p == pid:
        return True
    try:
        return macsys.works_for(p) == pid or any(x.pid == pid for x in psutil.Process(p).parents())
    except (AttributeError, psutil.Error, OSError):
        return False


def _family(pid: int, known: dict) -> list:
    """这个软件能出声的那几个进程，在 CoreAudio 里的编号。known 记着问过的，不用每次都查一遍家谱。"""
    raw, now = _read(_SYSTEM, "prs#"), {}
    for i in range(0, len(raw), 4):
        obj = int.from_bytes(raw[i:i + 4], "little")
        now[obj] = known[obj] if obj in known else _belongs(int.from_bytes(_read(obj, "ppid"), "little"), pid)
    known.clear()
    known.update(now)
    return sorted(obj for obj, ours in now.items() if ours)


def _sweep() -> None:
    """上次没收干净的临时设备。照说只有建它的进程看得见，进程没了就没了；万一还在，收掉。"""
    raw = _read(_SYSTEM, "dev#")
    for i in range(0, len(raw), 4):
        dev = int.from_bytes(raw[i:i + 4], "little")
        uid = _name(dev, "uid ")
        if uid.startswith(OURS) and not _alive(uid[len(OURS):]):
            _ca()[0].AudioHardwareDestroyAggregateDevice(ct.c_uint32(dev))


def _alive(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    return True


def _format(tap: int) -> _Format:
    raw = _read(tap, "tfmt")
    if len(raw) != ct.sizeof(_Format):
        raise OSError("读不到 tap 的格式")
    f = _Format.from_buffer_copy(raw)
    if f.kind != 0x6C70636D or not f.flags & 1 or (f.bits, f.channels) != (32, 1):      # 'lpcm'，32 位浮点，单声道
        raise OSError(f"tap 的格式没见过：{f.kind:#x} {f.flags} {f.bits} {f.channels}")
    return f


def _start(stack: ExitStack, put, only=()) -> int:
    """建好、开始录。put(时刻的计数, 一段声音)。返回 tap 的编号。收的顺序和建的反过来，建到一半出错也收得干净。"""
    import objc
    ca = _ca()[0]
    desc, tap = _description(only), ct.c_uint32(0)
    _ok(ca.AudioHardwareCreateProcessTap(ct.c_void_p(objc.pyobjc_id(desc)), ct.byref(tap)), "建 tap")
    stack.callback(ca.AudioHardwareDestroyProcessTap, tap)
    _format(tap.value)

    def proc(_dev, _now_, data, when, *_):
        b = data.contents
        if b.n and b.first.data:
            put((when.contents.host if when.contents.flags & 2 else 0, ct.string_at(b.first.data, b.first.size)))
        return 0
    call = _PROC(proc)
    stack.callback(lambda: call)      # 录完之前不能被回收
    parts = {"name": "CangjieVoice", "uid": f"{OURS}{os.getpid()}", "private": 1, "stacked": 0,
             "taps": [{"uid": str(desc.UUID().UUIDString()), "drift": 1}]}
    speaker = _now()
    uid = _name(speaker, "uid ") if speaker and not _read(speaker, "stm#", "inpt") else ""      # 带话筒的耳机不能放进来：会把话筒也打开
    tries = [parts] + ([{**parts, "master": uid, "subdevices": [{"uid": uid}]}] if uid else [])
    for i, p in enumerate(tries):      # 有的电脑上只放 tap 开不起来，要带上播放设备
        one, dev, io = ExitStack(), ct.c_uint32(0), ct.c_void_p()
        try:
            _ok(ca.AudioHardwareCreateAggregateDevice(_dictionary(one, p), ct.byref(dev)), "建临时设备")
            one.callback(ca.AudioHardwareDestroyAggregateDevice, dev)
            _ok(ca.AudioDeviceCreateIOProcID(dev, call, None, ct.byref(io)), "接上临时设备")
            one.callback(ca.AudioDeviceDestroyIOProcID, dev, io)
            _ok(ca.AudioDeviceStart(dev, io), "开始录")
            one.callback(ca.AudioDeviceStop, dev, io)
        except OSError:
            one.close()
            if i + 1 == len(tries):
                raise
            continue
        stack.push(one)
        break
    return tap.value


def _hear(out, inp, pid: int = 0) -> None:
    """一直录到 inp 关上（服务关了它，或者服务没了）。换了播放设备就先结束，外面会再开。
    pid：只录这个软件。它还没出过声就先等着；多了、少了一个出声的进程，马上照新的重接，不用外面再开一个，免得漏掉开头几个字。"""
    base = (ct.c_uint32 * 2)()
    ct.CDLL(None).mach_timebase_info(base)
    q: queue.SimpleQueue = queue.SimpleQueue()
    threading.Thread(target=lambda: (os.read(inp.fileno(), 1), q.put(None)), daemon=True).start()
    _sweep()
    known: dict = {}
    while True:
        only = _family(pid, known) if pid else []
        if pid and not only:
            try:
                if q.get(timeout=0.2) is None:
                    return
            except queue.Empty:
                pass
        elif _record(out, q, base, only, lambda: not pid or _family(pid, known) == only) or not pid:
            return


def _record(out, q, base, only, same) -> bool:
    """录到叫停（True），或者播放设备、要录的进程变了（False）。"""
    with ExitStack() as stack:
        tap = _start(stack, q.put, only)
        first = _now(), _format(tap).rate
        look = time.monotonic() + 1
        while True:
            try:
                got = q.get(timeout=1)
            except queue.Empty:
                got = ()
            if got is None:
                return True
            if got:
                out.write(HEAD.pack(got[0] * base[0] / base[1] / 1e9, first[1], len(got[1])) + got[1])
                out.flush()
            if time.monotonic() > look:
                look = time.monotonic() + 1
                if (_now(), _format(tap).rate) != first or not same():
                    return False


# ---------------------------------------------------------------- 给没给权限

# 另起一个小进程问：已经在跑的进程会一直记着旧答案。TCCAccessPreflight 只看不弹窗：0 给了，1 不给，2 还没问过。
_STATUS = """import ctypes as c
v, F = c.c_void_p, '/System/Library/Frameworks/%s.framework/%s'
s = c.CDLL(F % ('CoreFoundation', 'CoreFoundation')).CFStringCreateWithCString
s.restype, s.argtypes = v, [v, c.c_char_p, c.c_uint32]
f = c.CDLL('/System/Library/PrivateFrameworks/TCC.framework/TCC').TCCAccessPreflight
f.restype, f.argtypes = c.c_int, [v, v]
g = c.CDLL(F % ('CoreGraphics', 'CoreGraphics')).CGPreflightScreenCaptureAccess
g.restype = c.c_bool
print(f(s(None, b'kTCCServiceAudioCapture', 0x08000100), None), int(g()))"""


def _mark():
    import where
    return where.DATA / "mac-hears"


def _status() -> tuple:
    """(系统录音：0 给了、1 不给、2 没问过、-1 问不到；录屏给了没有)"""
    try:
        a, s = subprocess.run([sys.executable, "-S", "-c", _STATUS], capture_output=True, text=True, timeout=5).stdout.split()
        return int(a), s == "1"
    except (OSError, ValueError, subprocess.SubprocessError):
        return -1, False


def state() -> str:
    """old 系统太旧；yes 能录；no 用户没允许；ask 还没问，或者问了没回答。"""
    try:
        others_playing()
    except OSError:
        return "old"
    audio, screen = _status()
    # 新系统上给过录屏就能录，可是“系统录音”那一栏还写着没问过：试的时候真的听到过声音才算
    return {0: "yes", 1: "no"}.get(audio) or ("yes" if audio == 2 and screen and _mark().exists() else "ask")


def ask(secs: float = 120.0) -> str:
    """用户刚打开开关：开始录一下，系统就会问他。等他回答，或者真的听到了声音。只有这里会让系统弹窗。"""
    now = state()
    if now != "ask":
        return now
    p, heard = _child(), threading.Event()

    def listen():
        for _, _, raw in _packets(p.stdout):
            if any(raw):
                heard.set()
    threading.Thread(target=listen, name="mac-ask", daemon=True).start()
    try:
        end = time.monotonic() + secs
        while time.monotonic() < end and p.poll() is None:
            if heard.wait(1.0):
                _mark().touch()
            if (now := state()) != "ask" or heard.is_set():
                break
    finally:
        _finish(p)
    return now


# ---------------------------------------------------------------- 语音服务这边


def others_playing() -> bool:
    """别的软件在不在出声。助手自己的播放一直开着，不能算；读不到就抛 OSError（系统太旧）。"""
    import macsys
    me = os.getpid()
    return any(pid != me for pid, _ in macsys.audio_processes(playing=True))


def _child(pid: int = 0) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-B", "-u", os.path.abspath(__file__), "--hear", *([str(pid)] if pid else [])],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def _packets(f):
    while len(head := f.read(HEAD.size)) == HEAD.size:
        at, rate, n = HEAD.unpack(head)
        raw = f.read(n)
        if len(raw) < n:
            return
        yield at, rate, raw


def _finish(p: subprocess.Popen) -> None:
    """让它自己收拾好再走；不肯走才硬关（那样系统也会把它的临时设备收掉）。"""
    try:
        p.stdin.close()
    except OSError:
        pass
    try:
        p.wait(2)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


class MacSource:
    blind = (0.0, 0.0)          # 见 loopback.Source
    LOOK, REST = 0.5, 10.0      # 多久看一眼有没有别的软件在出声；都不响了，再等多久就收

    def run(self, give, stop: threading.Event, ready) -> None:
        if (now := state()) != "yes":
            raise OSError(f"录不了系统声音：{now}")
        self.blind = (0.0, 0.0)
        ready()
        wait = 0.0      # 收音刚打开，马上看一眼：可能早就在放了
        while not stop.wait(wait):
            wait = self.LOOK
            if others_playing():
                self.blind = (time.monotonic() - self.LOOK - 0.2, 0.0)
                self._while_playing(give, stop)

    def _while_playing(self, give, stop: threading.Event) -> None:
        import numpy as np
        if state() != "yes":      # 中间被用户关掉了
            raise OSError("录系统声音的权限没了")
        p, over, asked = _child(), threading.Event(), threading.Event()

        def watch():
            last = look = time.monotonic()
            try:
                while not over.wait(0.1):
                    now = time.monotonic()
                    if now - look >= self.LOOK:
                        look, last = now, now if others_playing() else last
                    if stop.is_set() or now - last > self.REST:
                        asked.set()
                        break
            finally:
                _finish(p)
        t = threading.Thread(target=watch, name="mac-loopback-watch", daemon=True)
        t.start()
        try:
            for at, rate, raw in _packets(p.stdout):
                if not self.blind[1]:
                    self.blind = (self.blind[0], time.monotonic())
                give(np.frombuffer(raw, "<f4"), int(rate), at)
        finally:
            over.set()
            t.join(5)
            p.stdout.close()
        if p.returncode and not asked.is_set():
            raise OSError("录系统声音的小进程没开起来")


class MacAppSource:
    """只录一个软件。没给过权限就直说没有，绝不去问。"""

    def __init__(self, pid: int):
        self.pid = pid

    def run(self, give, stop: threading.Event, ready) -> None:
        import numpy as np
        if (now := state()) != "yes":
            raise OSError("系统太旧，要 macOS 14.2 以上" if now == "old" else "系统还没允许录电脑的声音，要他自己在设置里打开「电脑放的声音，不当成有人说话」")
        p, over = _child(self.pid), threading.Event()

        def watch():
            while not over.is_set() and not stop.wait(0.1):
                pass
            _finish(p)
        t = threading.Thread(target=watch, name="mac-ear-watch", daemon=True)
        t.start()
        ready()
        try:
            for at, rate, raw in _packets(p.stdout):
                give(np.frombuffer(raw, "<f4"), int(rate), at)
        finally:
            over.set()
            t.join(5)
            p.stdout.close()
        if not stop.is_set():
            raise OSError("录声音的小进程停了")


if __name__ == "__main__" and sys.argv[1:2] == ["--hear"]:
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _hear(sys.stdout.buffer, sys.stdin.buffer, int(sys.argv[2]) if len(sys.argv) > 2 else 0)
