"""电脑正在放什么声音：拿来跟麦克风对照。放视频时，视频里的人说话不算数；人盖着视频说话，照样听得清。

两件事：
1. 把电脑放出来的声音交给回声消除（aec.py），从麦克风里减掉。原来只减助手自己的声音。
2. 减完还剩下的，每句再比一次：跟电脑放的对得上、又没有多出别的声音，就是漏进来的视频声，丢掉。

怎么拿到电脑放的声音：
- Windows：WASAPI 回录默认播放设备。走系统自带的接口，不用装别的。
- Linux：默认播放设备的 monitor，用系统里的 parec（PulseAudio / PipeWire 都行）或 pw-record。
- macOS：CoreAudio 的 process tap（macloop.py，14.2 以上），设置里打开才用。
拿不到（没有设备、没有命令、系统不给）就跟没有这个文件一样，只减助手自己的声音。

隐私：只在收音开着时拿；声音本身最多留 2 秒，用过就扔；留得久一点的只有“每个频段多响”（24 秒），还原不成声音。
不写文件、不进日志、不发出去。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

import numpy as np

from aec import SR, EchoCanceller, F, Resampler

# ---------------------------------------------------------------- 拿声音


class Source:
    """一路“电脑正在放的声音”。give(单声道 float32, 采样率, 第一个点是什么时刻放的，0 是不知道)。拿不到就抛 OSError。"""

    blind = (0.0, 0.0)      # (别的软件从什么时候起在出声, 什么时候才真录到)：Mac 上别人出声了才开始录，中间这一小段没东西可对照

    def run(self, give: Callable[[np.ndarray, int, float], None], stop: threading.Event, ready: Callable[[], None]) -> None:
        raise OSError("这个系统上拿不到电脑放的声音")


class WindowsSource(Source):
    POLL, LOOK = 0.01, 2.0      # 多久取一次；多久看一眼默认设备换了没有（插上耳机）

    def run(self, give, stop, ready):
        from media_duck import _com
        with _com() as ole:
            while not stop.is_set():
                self._one_device(ole, give, stop, ready)

    def _one_device(self, ole, give, stop, ready):
        import ctypes as ct
        from contextlib import ExitStack

        from media_duck import _I, _P, _U, _call, _check, _get, _guid, _interface, _wstr
        q = ct.c_int64
        with ExitStack() as stack:
            devices = _P()
            _check(ole.CoCreateInstance(ct.byref(_guid("bcde0395-e52f-467c-8e3d-c4579291692e")), None, 23,
                                        ct.byref(_guid("a95664d2-9614-4f35-a746-de8db63617e6")), ct.byref(devices)))
            stack.callback(_call, devices, 2)
            speaker = _interface(stack, devices, 4, _I(0), _I(0))      # 默认播放设备
            name = _wstr(ole, speaker, 5)
            client = _interface(stack, speaker, 3, ct.pointer(_guid("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")), _U(23), _P())
            fmt = _get(client, 8, _P)
            stack.callback(ole.CoTaskMemFree, _P(fmt))
            head = ct.string_at(fmt, 18)
            tag, ch, rate, bits = (int.from_bytes(head[a:b], "little") for a, b in ((0, 2), (2, 4), (4, 8), (14, 16)))
            if tag == 0xFFFE:
                tag = int.from_bytes(ct.string_at(fmt + 24, 2), "little")
            kind = {(3, 32): np.float32, (1, 16): np.int16, (1, 32): np.int32}.get((tag, bits))
            if kind is None:
                raise OSError(f"声卡的格式没见过：{tag}/{bits}")
            _call(client, 3, _I(0), _U(0x00020000), q(2_000_000), q(0), _P(fmt), _P())      # 共享、回录、留 0.2 秒
            cap = _interface(stack, client, 14, ct.pointer(_guid("c8adbd64-e71e-48a0-a4de-185c395cd317")))
            _call(client, 10)
            stack.callback(_call, client, 11)
            ready()
            look = time.monotonic() + self.LOOK
            while not stop.wait(self.POLL):
                self._drain(cap, give, kind, ch, rate)
                if time.monotonic() > look:
                    look = time.monotonic() + self.LOOK
                    with ExitStack() as now:
                        if _wstr(ole, _interface(now, devices, 4, _I(0), _I(0)), 5) != name:
                            return      # 换设备了：重新接

    @staticmethod
    def _drain(cap, give, kind, ch: int, rate: int) -> None:
        """把攒着的都取走。"""
        import ctypes as ct

        from media_duck import _P, _U, _call, _get
        while _get(cap, 5, _U):
            data, n, flags, at = _P(), _U(), _U(), ct.c_uint64()
            _call(cap, 3, ct.pointer(data), ct.pointer(n), ct.pointer(flags), _P(), ct.pointer(at))
            try:
                if flags.value & 2 or not n.value:      # 静音包：里面的内容不作数
                    x = np.zeros(n.value, np.float32)
                else:
                    raw = np.frombuffer(ct.string_at(data, n.value * ch * np.dtype(kind).itemsize), kind).reshape(-1, ch)
                    x = raw.mean(axis=1, dtype=np.float32) / (1.0 if kind is np.float32 else float(np.iinfo(kind).max))
            finally:
                _call(cap, 4, n)
            if len(x):
                give(x, rate, at.value / 1e7)      # 跟 time.perf_counter 是同一个钟


class WindowsAppSource(WindowsSource):
    """只录一个软件和它开的进程（Windows 10 2004 以上的“按进程回录”）。照微软的 ApplicationLoopback 例子来。"""
    BUILD, RATE, CH = 19041, 44100, 2

    def __init__(self, pid: int):
        self.pid = pid

    def run(self, give, stop, ready):
        import ctypes as ct
        from contextlib import ExitStack

        from media_duck import _I, _P, _U, _call, _com, _guid, _interface
        if sys.getwindowsversion().build < self.BUILD:
            raise OSError("系统太旧，要 Windows 10 2004 以上")
        q, k32 = ct.c_int64, ct.WinDLL("kernel32")
        k32.CreateEventW.restype = _P
        with _com(), ExitStack() as stack:
            client = self._client(stack, k32)
            fmt = ct.create_string_buffer(b"".join(v.to_bytes(n, "little") for v, n in (
                (1, 2), (self.CH, 2), (self.RATE, 4), (self.RATE * self.CH * 2, 4), (self.CH * 2, 2), (16, 2), (0, 2))))
            _call(client, 3, _I(0), _U(0x80060000), q(0), q(0), ct.cast(fmt, _P), _P())      # 共享；回录、有声音就叫一声、格式让系统转
            cap = _interface(stack, client, 14, ct.pointer(_guid("c8adbd64-e71e-48a0-a4de-185c395cd317")))
            rang = _P(k32.CreateEventW(None, False, False, None))
            stack.callback(k32.CloseHandle, rang)
            _call(client, 13, rang)
            _call(client, 10)
            stack.callback(_call, client, 11)
            ready()
            while not stop.is_set():
                k32.WaitForSingleObject(rang, 100)
                self._drain(cap, give, np.int16, self.CH, self.RATE)

    def _client(self, stack, k32):
        """请系统开一路只有这个进程树的回录，等它开好。开好了是系统来叫我们，所以要给它一个会接电话的 COM 对象。"""
        import ctypes as ct

        from media_duck import _I, _P, _U, _call, _check, _guid
        done, W = threading.Event(), ct.WINFUNCTYPE
        ours = {bytes(_guid(g)) for g in ("00000000-0000-0000-c000-000000000046", "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90",      # IUnknown、IAgileObject、开好了叫谁
                                          "41d949ab-9862-444a-80f6-c261334da5eb")}

        def query(me, iid, out):
            ok = ct.string_at(iid, 16) in ours
            ct.cast(out, ct.POINTER(_P))[0] = me if ok else None
            return 0 if ok else -2147467262      # E_NOINTERFACE
        slots = (W(_I, _P, _P, _P)(query), W(_U, _P)(lambda me: 2), W(_U, _P)(lambda me: 1), W(_I, _P, _P)(lambda me, op: done.set() or 0))
        table = (_P * 4)(*(ct.cast(f, _P) for f in slots))
        me = (_P * 1)(ct.addressof(table))
        what = (_U * 3)(1, self.pid, 0)      # 按进程回录；哪个进程；连它开的一起
        box = (ct.c_uint64 * 3)(65, ct.sizeof(what), ct.addressof(what))      # PROPVARIANT，装的是一块数据
        op = _P()
        start = ct.WinDLL("Mmdevapi").ActivateAudioInterfaceAsync
        start.argtypes, start.restype = [ct.c_wchar_p, _P, _P, _P, _P], _I
        _check(start("VAD\\Process_Loopback", ct.byref(_guid("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")), ct.byref(box), ct.byref(me), ct.byref(op)))
        self._kept = slots, table, me, what, box      # 系统随时可能还拿着，录完之前不能被回收
        stack.callback(_call, op, 2)
        if not done.wait(5):
            _LATE.append(self._kept)      # 没等到，它以后还可能来叫：一直留着，不能让它叫到一块空地上
            raise OSError("系统没把这个软件的声音接过来")
        hr, client = _I(), _P()
        _call(op, 3, ct.pointer(hr), ct.pointer(client))
        _check(hr.value)
        stack.callback(_call, client, 2)
        return client


_LATE: list = []


class LinuxSource(Source):
    LOOK = 5.0

    @staticmethod
    def command() -> Optional[list]:
        if shutil.which("parec"):
            return ["parec", "--device=@DEFAULT_MONITOR@", "--format=float32le", f"--rate={SR}", "--channels=1", "--latency-msec=20", "--raw"]
        if shutil.which("pw-record"):
            return ["pw-record", "-P", "{ stream.capture.sink=true }", f"--rate={SR}", "--channels=1", "--format=f32", "--latency=20ms", "-"]
        return None

    @staticmethod
    def _speaker() -> str:
        try:
            return subprocess.run(["pactl", "get-default-sink"], capture_output=True, timeout=3).stdout.decode("utf-8", "replace").strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    def run(self, give, stop, ready):
        cmd = self.command()
        if not cmd:
            raise OSError("没有 parec 也没有 pw-record")
        while not stop.is_set():
            name, t0 = self._speaker(), time.monotonic()
            got = self._listen(cmd, give, stop, ready, lambda: self._speaker() == name)
            if not stop.is_set() and (not got or time.monotonic() - t0 < 1.0):
                raise OSError("接不上播放设备的 monitor")

    def _listen(self, cmd, give, stop, ready, same) -> bool:
        """开一次录音命令，录到叫停、命令自己停了、或者 same() 说要录的换了。返回有没有录到过。"""
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        over = threading.Event()

        def watch():
            look = time.monotonic() + self.LOOK
            while not over.wait(0.1):
                if not stop.is_set() and time.monotonic() > look:
                    look = time.monotonic() + self.LOOK
                    if same():
                        continue
                elif not stop.is_set():
                    continue
                break
            p.kill()
        threading.Thread(target=watch, name="loopback-watch", daemon=True).start()
        got, rest = False, b""
        try:
            while raw := p.stdout.read1(8192):
                raw = rest + raw
                cut = len(raw) // 4 * 4
                raw, rest = raw[:cut], raw[cut:]
                if not got:
                    got = True
                    ready()
                if raw:
                    give(np.frombuffer(raw, "<f4"), SR, 0.0)      # monitor 不停地给，没有空档
        finally:
            over.set()
            p.kill()
            p.wait()
            p.stdout.close()
        return got


class LinuxAppSource(LinuxSource):
    """只录一个软件：它自己、它开的进程正在放的那一路。同时放着好几路时录最新开的那路。"""
    LOOK = 0.5

    def __init__(self, pid: int):
        self.pid = pid

    def _stream(self) -> int:
        """它正在放的那一路的编号；没在放就是 -1。"""
        import psutil

        from media_duck import _run, parse_pactl_sink_inputs
        def ours(p):
            try:
                return p == self.pid or any(x.pid == self.pid for x in psutil.Process(p).parents())
            except psutil.Error:
                return False
        try:
            rows = parse_pactl_sink_inputs(_run("pactl", "list", "sink-inputs"))
        except (OSError, subprocess.SubprocessError):
            return -1
        return max((r["index"] for r in rows if r["pid"] and r["corked"] is not True and ours(r["pid"])), default=-1)

    def run(self, give, stop, ready):
        if not (shutil.which("parec") and shutil.which("pactl")):
            raise OSError("没有 parec 和 pactl（装 pulseaudio-utils 就有）")
        ready()
        while not stop.wait(0.2):
            n = self._stream()
            if n >= 0 and not self._listen(["parec", f"--monitor-stream={n}", "--format=float32le", f"--rate={SR}", "--channels=1", "--latency-msec=20", "--raw"],
                                           give, stop, lambda: None, lambda: self._stream() == n):
                stop.wait(2)      # 接不上：别一秒试五回


def source() -> Optional[Source]:
    """这台电脑上能用的那一种；没有就是 None。"""
    if sys.platform == "win32":
        return WindowsSource()
    if sys.platform.startswith("linux") and LinuxSource.command():
        return LinuxSource()
    if sys.platform == "darwin":
        from macloop import MacSource
        return MacSource()
    return None


def app_source(pid: int) -> Source:
    """只拿一个软件（连它开的进程）放的声音，别的软件的一点都不进来。拿不到时 run 会照实说为什么。"""
    if sys.platform == "win32":
        return WindowsAppSource(pid)
    if sys.platform == "darwin":
        from macloop import MacAppSource
        return MacAppSource(pid)
    return LinuxAppSource(pid) if sys.platform.startswith("linux") else Source()


# ---------------------------------------------------------------- 从麦克风里减掉

B, N = 256, 512                     # 16 毫秒一块
PARTS = 20                          # 回声最长算 0.32 秒
BACK = 48                           # 麦克风最多比参考晚 0.75 秒（蓝牙音箱）
AHEAD = 4                           # 也可能反过来，参考比麦克风还晚一点：最多让麦克风等 0.06 秒
BANDS = 20                          # 200–7000 赫兹分 20 段
KEEP = int(24 * SR / B)             # 每段多响，最多留 24 秒（一句话最长 20 秒）
QUIET = 1e-4                        # 参考声小于这个就算没在放
_EDGE = np.searchsorted(np.fft.rfftfreq(N, 1 / SR), np.geomspace(200, 7000, BANDS + 1))


def _bands(p: np.ndarray) -> np.ndarray:
    c = np.concatenate([[0.0], np.cumsum(p)])
    return c[_EDGE[1:]] - c[_EDGE[:-1]]


def alike(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a - a.mean(0), b - b.mean(0)
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-9))


class Cleaner:
    """分块频域卡尔曼滤波（Enzner、Vary 2006）：学出“电脑放的声音走到麦克风变成什么样”，减掉。

    WebRTC 那一套减完还会把剩下的压下去，人盖着视频说话时，人声也一起被压坏；这里只减不压，人声留得住。
    减不干净的那点残余，由 only_playback 按句挡掉。"""

    LEAK = 10      # 半秒看一次，连着 5 秒没有证据，就当麦克风听不到了（换成耳机了）

    KEEPS = 0.998  # 越小越跟得上变化，越大减得越干净

    def __init__(self):
        self.X = np.zeros((PARTS, B + 1), np.complex64)
        self.W = np.zeros((PARTS, B + 1), np.complex64)
        self.V = np.full((PARTS, B + 1), 0.1, np.float32)       # 对学到的有多没把握
        self.S = np.full(B + 1, 1e-3, np.float32)
        self.refs = np.zeros((BACK + 1, B), np.float32)         # 最近的参考声，等麦克风赶上来
        self.late = 0                                           # 参考先往后挪几块再比
        self.wait = 0                                           # 想让麦克风等几块
        self.leak, self.proof = 0, [0, 0, 0]                     # leak 大于 0：麦克风确实听得到电脑放的声音（不是戴着耳机）
        self.near = self.left = 0.0
        self.log = np.zeros((KEEP, 3, BANDS), np.float32)       # 麦克风、减完的、参考，各频段多响
        self.n = 0
        self.seen, self.since = (0, 0), 0                        # since：上次挪位置是什么时候，之前的对不上了
        self.old, self.old_n, self.slow = None, 0, 0.0           # 几秒前学到的样子；slow：参考比麦克风走得快多少（比例）
        self.prev = np.zeros((3, B), np.float32)

    def __call__(self, mic: np.ndarray, ref: np.ndarray) -> np.ndarray:
        self.refs = np.roll(self.refs, 1, axis=0)
        self.refs[0] = ref
        self.X = np.roll(self.X, 1, axis=0)
        self.X[0] = np.fft.rfft(np.concatenate([self.refs[self.late + 1] if self.late < BACK else np.zeros(B, np.float32), self.refs[self.late]]))
        out = (mic - np.fft.irfft((self.W * self.X).sum(0), N)[B:]).astype(np.float32)
        E = np.fft.rfft(np.concatenate([np.zeros(B, np.float32), out]))
        p = np.abs(self.X) ** 2
        self.S = 0.8 * self.S + 0.2 * np.abs(E) ** 2
        g = self.V / ((self.V * p).sum(0) * 0.5 + self.S + 1e-6)
        w = np.fft.irfft(g * np.conj(self.X) * E, N, axis=1)
        w[:, B:] = 0
        a = self.KEEPS
        self.W = (a * (self.W + np.fft.rfft(w, axis=1))).astype(np.complex64)
        self.V = (a * a * np.maximum(1 - 0.5 * g * p, 0) * self.V + (1 - a * a) * np.abs(self.W) ** 2 + 1e-9).astype(np.float32)
        self.near = 0.9 * self.near + float(mic @ mic)
        self.left = 0.9 * self.left + float(out @ out)
        if self.left > 1.5 * self.near + 1e-6:      # 越减越响：学歪了，重新学，这一块原样放过
            self.W[:], self.V[:] = 0, 0.1
            self.left, out = self.near, mic
        now = np.stack([mic, out, ref])
        f = np.abs(np.fft.rfft(np.concatenate([self.prev, now], axis=1) * _HANN, axis=1)) ** 2
        self.prev = now
        self.log[self.n % KEEP] = [_bands(x) for x in f]
        self.n += 1
        if self.n % 32 == 0:
            self._line_up()
        if self.n % 125 == 0:
            self._pace()
        return out

    def skip(self, mic: np.ndarray) -> np.ndarray:
        """电脑没在放声音：原样放过。"""
        if self.X.any():
            self.X[:], self.refs[:], self.prev[:] = 0, 0, 0
        self.log[self.n % KEEP] = 0
        self.n += 1
        return mic

    def forget(self) -> None:
        """收音关了：留着的都清掉（学到的回声样子还留着，下次打开接着用）。"""
        self.X[:], self.refs[:], self.prev[:], self.log[:], self.old = 0, 0, 0, 0, None

    def _rows(self, a: int, b: int) -> np.ndarray:
        return self.log[np.arange(max(a, self.n - KEEP, 0), b) % KEEP]

    def _line_up(self) -> None:
        """半秒看一次：麦克风比参考晚多少。差得多了，把参考挪过去。"""
        lag, sure = self.lag(max(self.n - 250, self.since), self.n)
        past = self._rows(self.n - 250, self.n)
        near, left = past[:, 0].sum(), past[:, 1].sum()
        self._heard_it(past[-32:].sum(2))
        if sure < 0.5:
            self.seen = (0, 0)
            return
        same = abs(lag - self.seen[0]) <= 2
        self.seen = (lag, self.seen[1] + 1 if same else 1)
        w = np.fft.irfft(self.W[:2], N, axis=1)[:, :B].ravel()
        if lag <= 2 and self.late == 0:
            early = max(0, 1 - lag) or int(np.abs(w).argmax() < 48)      # 回声贴着开头，前面的已经漏掉了
            if early and self.seen[1] >= 2 and self.wait < AHEAD:
                self.wait = min(AHEAD, self.wait + early)
                self.seen = (0, 0)
                return
        poor = left > 0.3 * near      # 已经减得挺好就别动
        if self.seen[1] >= 2 and poor and not self.late + 1 <= lag <= self.late + 8:
            to = int(np.clip(lag - 3, 0, BACK))
            self.shift(self.late - to)
            self.late = to

    def _heard_it(self, p: np.ndarray) -> None:
        """麦克风到底听不听得到电脑放的声音。起伏像不像会碰巧，减不减得掉不会：对不上的声音，怎么学也减不下去。

        八分之一秒一格，电脑在放、又减掉六成以上，算一次证据；一秒半里有两次才信。"""
        p = p[:len(p) // 8 * 8].reshape(-1, 8, 3).sum(1)
        on = p[:, 2] > 1e-3
        self.proof = [*self.proof[1:], int((on & (p[:, 1] < 0.4 * p[:, 0])).sum())]
        if sum(self.proof) >= 2:
            self.leak = self.LEAK
        elif on.any():
            self.leak = max(0, self.leak - 1)

    def shift(self, d: int) -> None:
        """回声在滤波器里的位置挪了 d 块：已经学到的跟着挪，不用重学。"""
        if d:
            self.old, self.since = None, self.n
            for z, fill in ((self.W, 0), (self.V, 0.1), (self.X, 0)):
                z[:] = np.roll(z, d, axis=0)
                z[(slice(0, d) if d > 0 else slice(d, None)) if abs(d) < PARTS else slice(None)] = fill

    def _pace(self) -> None:
        """两边的钟走得不一样快时，学到的样子会一直往一个方向漂。两秒看一次漂了多少，告诉外面把参考的快慢调过来。"""
        rows = self._rows(self.n - 125, self.n)
        good = rows[:, 1].sum() < 0.4 * rows[:, 0].sum() and (rows[:, 2].sum(1) > 1e-2).mean() > 0.4      # 正在放、也减得动
        if good and self.old is not None and self.n - self.old_n == 125:
            p = np.abs(self.W) ** 2
            c = (np.conj(self.old) * self.W).sum(0)
            if np.abs(c).sum() > 0.5 * np.sqrt((np.abs(self.old) ** 2).sum(0) * p.sum(0)).sum():
                c[:4] = 0
                x = np.fft.irfft(c, 8 * N)
                k = int(np.argmax(x[np.r_[0:65, -64:0]]))
                self.slow = (k if k < 65 else k - 129) / 8 / (125 * B)
        self.old, self.old_n = (self.W.copy(), self.n) if good else (None, 0)

    def lag(self, a: int, b: int) -> tuple:
        """这一段里麦克风比参考晚几块（负的是早几块）、有多像。"""
        a = max(a, self.n - KEEP + BACK, BACK)
        if b - a < 30:
            return 0, 0.0
        z = np.log10(self._rows(a - BACK, b) + 1e-6)
        m, r = z[BACK:-AHEAD, 0], z[:, 2]
        if (r > -3).mean() < 0.05:
            return 0, 0.0
        got = [alike(m, r[BACK - k:BACK - k + len(m)]) for k in range(-AHEAD, BACK)]
        k = int(np.argmax(np.array(got) > max(got) - 0.04))      # 有节拍的音乐隔一拍又像一次：要最早的那个
        return k - AHEAD, got[k]

    def compare(self, a: int, b: int) -> Optional[tuple]:
        """第 a 到 b 块这一段，跟电脑放的有多像：(麦克风里的, 减完剩下的)。电脑没在放、太短，就是 None。"""
        a, b = max(a, self.n - KEEP + BACK, BACK), min(b, self.n)
        if b - a < 6:
            return None
        rows = self._rows(a, b)
        if not rows[:, 2].any() or not rows[:, 0].any():
            return None
        lag, whole = self.lag(a, b)
        near, sure = self.lag(max(b - 250, min(self.since, b - 60)), b)      # 看得长一点，位置更准
        if sure > 0.5:
            lag = near
        r = self._rows(a - max(0, lag), b - max(0, lag))[:, 2]
        return whole, alike(np.log10(rows[:, 1] + 1e-6), np.log10(r + 1e-6))


_HANN = np.hanning(N).astype(np.float32)


# ---------------------------------------------------------------- 合起来

class Listener(EchoCanceller):
    """用法和 EchoCanceller 一样，多两样：listen(开/关) 开始、停止对照电脑放的声音；only_playback 说这一段是不是只有电脑放的声音。

    拿不到电脑放的声音时，near() 出来的跟 EchoCanceller 一个点都不差。"""

    MAX = SR // 2                   # 电脑放的声音本身最多留半秒
    IDLE = BACK + PARTS + 2         # 电脑安静了这么多块，就什么都不用减了
    MINE = 45                       # 助手自己的声音，交给声卡以后最多这么多块（0.7 秒）还在放
    OTHERS = 10 * SR // B           # 听到过别的声音，10 秒里都当它还在放

    def __init__(self, *a, source: Callable[[], Optional[Source]] = source, **k):
        super().__init__(*a, **k)
        self.lock = threading.RLock()
        self.source, self.stop, self.error = source, None, ""
        self.src: Optional[Source] = None
        self.live = False
        self.pace = 0.0                 # 两边的钟差多少：量出来就一直记着
        self.cleaner = Cleaner()
        self._drop()

    def _drop(self) -> None:
        self.play, self.rest = np.zeros(0, np.float32), np.zeros(0, np.float32)
        self.to16k, self.rate, self.end, self.gap = None, 0, None, 0
        self.quiet, self.low, self.count = self.IDLE, self.MAX, 0
        self.mine = self.others = 0
        self.pair: Optional[np.ndarray] = None      # 跟减完的麦克风一一对应的参考声
        self.moved = self.hold = self.pass_by = 0

    # -- 开关。跟着收音走：收音关了就不拿
    def listen(self, on: bool) -> None:
        if on == (self.stop is not None):
            return
        if not on:
            self.stop.set()
            self.stop = self.src = None
            self.live = False
            with self.lock:
                self._drop()
                self.cleaner.forget()
            return
        src = self.source()
        if src is None:
            return
        self.stop, self.src = threading.Event(), src
        threading.Thread(target=self._capture, args=(src, self.stop), name="loopback", daemon=True).start()

    def _capture(self, src: Source, stop: threading.Event) -> None:
        wait = 2.0
        while not stop.is_set():
            t0 = time.monotonic()

            def ready():
                if not stop.is_set():
                    self.live, self.error = True, ""
            try:
                src.run(lambda x, rate, at: None if stop.is_set() else self.heard(x, rate, at), stop, ready)
            except Exception as e:  # noqa: BLE001 拿不到就当没有，不能影响听和说
                self.error = repr(e)
            if stop.is_set():
                return
            self.live = False      # 没有播放设备、设备被拔了：过一会儿再试，越试越慢
            wait = 2.0 if time.monotonic() - t0 > 60 else min(60.0, wait * 2)
            stop.wait(wait)

    def heard(self, x: np.ndarray, rate: int, at: float) -> None:
        """电脑刚放了这一小段。"""
        with self.lock:
            if self.to16k is None or rate != self.rate:
                self.to16k, self.rate, self.end = Resampler(rate, SR), rate, None
                self.to16k.step = rate / SR * (1 - self.pace)
            y = self.to16k(x)
            if self.gap:      # 中间没放声音，系统就不给：空出来的时间补上，免得一停一放就对不齐
                hole = at - self.end if at and self.end else 0.0
                miss = (int(hole * SR) if hole > 0.03 else 0) - self.gap      # 时刻本身有几毫秒的抖动，太短的不算空档
                if abs(miss) < SR // 10:
                    pad = miss if miss > 0 else miss % B
                    y = np.concatenate([np.zeros(pad, np.float32), y])
                    self.moved += (miss - pad) // B      # 补不回去的：整块整块地晚了，学到的样子跟着挪
            self.gap, self.end = 0, at + len(x) / rate if at else 0.0
            self.play = np.concatenate([self.play, y])[-self.MAX:]

    def _next(self) -> np.ndarray:
        with self.lock:
            while self.pass_by and len(self.play) >= 2 * B:      # 麦克风在等，参考先往前走
                self.play = self.play[B:]
                self.pass_by -= 1
                self.cleaner.shift(1)
            if len(self.play) < B:
                self.gap += B
                return np.zeros(B, np.float32)
            r, self.play = self.play[:B], self.play[B:]
            return r

    def far(self, x: np.ndarray) -> None:
        """助手自己放出来的。"""
        if len(x) and np.abs(x).max() > QUIET:
            self.mine = self.MINE
        super().far(x)

    def _busy(self) -> bool:
        """电脑正在放别的声音。只有助手自己在说话不算：那一路原来就管得好好的，一点都不动。"""
        return self.quiet < self.IDLE and self.others > 0

    def _take(self) -> np.ndarray:
        own = super()._take()      # 助手自己的声音照样往前走；电脑放的声音里已经有它了
        if self.pair is None or len(self.pair) < F:
            self.pair = None
            return own
        f, self.pair = self.pair[:F], self.pair[F:]
        return f

    def _keep_up(self) -> None:
        """两边的钟走得不一样快：照滤波器看到的漂移，把参考转快或转慢一点点。电脑卡过一下、攒下一堆旧的，就整块扔掉。"""
        if self.cleaner.slow and self.to16k is not None:
            self.pace = float(np.clip(self.pace + 0.7 * self.cleaner.slow, -5e-4, 5e-4))
            self.to16k.step = self.rate / SR * (1 - self.pace)
        self.cleaner.slow = 0.0
        self.low, self.count = min(self.low, len(self.play)), self.count + 1
        if self.count < 60:
            return
        k = self.low // B - 1
        if k > 1:
            with self.lock:
                self.play = self.play[k * B:]
            self.cleaner.shift(k)
        self.low, self.count = self.MAX, 0

    def near(self, x: np.ndarray) -> np.ndarray:
        if not self.live and not len(self.rest):
            return super().near(x)
        x = np.concatenate([self.rest, x.astype(np.float32)])
        if self.live:
            want = self.cleaner.wait if self._busy() else 0      # 电脑没在放就一点都不等
            self.pass_by = max(0, self.pass_by + want - self.hold) if want > self.hold else 0 if want < self.hold else self.pass_by
            self.hold = want
        n = max(0, len(x) // B - self.hold) * B if self.live else len(x)
        self.rest = x[n:]
        if not self.live:
            return super().near(x)
        out = []
        self._keep_up()
        if self.moved:
            self.cleaner.shift(self.moved)
            self.moved = 0
        for i in range(0, n, B):
            r = self._next()
            loud = np.abs(r).max() > QUIET
            self.quiet = 0 if loud else self.quiet + 1
            self.mine = max(0, self.mine - 1)
            self.others = self.OTHERS if loud and not self.mine else max(0, self.others - 1)
            busy = self._busy()
            y = self.cleaner(x[i:i + B], r) if busy else self.cleaner.skip(x[i:i + B])
            busy = busy and self.cleaner.leak > 0      # 戴着耳机：麦克风里没有，一点都不动，免得白白压坏人声
            out.append(y if busy else x[i:i + B])
            if busy and self.pair is None:
                self.pair = np.zeros(sum(map(len, out)) - B + len(self.near_rest), np.float32)
            if busy:      # 剩下的、不成比例的那些交给 WebRTC 压下去，参考跟麦克风已经对齐了
                self.pair = np.concatenate([self.pair, self.cleaner.refs[self.cleaner.late]])
        return super().near(np.concatenate(out) if out else x[:0])

    def only_playback(self, begin: int, end: int) -> bool:
        """begin、end：离现在多少个采样点（16k）。这一段里只有电脑放的声音、没有人在说话，才是 True；拿不准就是 False。"""
        if not self.live:
            return False
        since, got = getattr(self.src, "blind", (0.0, 0.0))
        now = time.monotonic()
        if since and since <= now - begin / SR < (got or now) + 0.1:      # 别的软件刚出声、还没录到的那一小会儿开的口：多半就是它
            begin = int((now - got - 0.1) * SR) if got else end
            if begin - end < 0.7 * SR:      # 剩下的太短，对照不出来
                return True
        c = self.cleaner
        f = c.compare(c.n - -(-begin // B), c.n - end // B)
        return f is not None and only_playback(*f)


def only_playback(whole: float, rest: float) -> bool:
    """整段的起伏跟电脑放的几乎一样，减完剩下的也还像它：没有别人在说。门槛在一组说话人上挑、在另一组上验的（见 docs/ARCHITECTURE 第 5 节）。"""
    return whole > 0.78 and rest > 0.5
