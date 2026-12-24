"""一次测量：用假声卡把整个语音服务照平常的样子跑起来，量完把数字写成 JSON。用法（在那一版的文件夹里）：card.py 录音.npz 结果.json
只碰外面看得见的东西（本机网址、声卡），新旧两版都能量。
量的是：打开到能听、没人说话时的 CPU 和内存、说完到出字、交来一句话到出第一声。"""
import json
import os
import runpy
import sys
import tempfile
import threading
import time
import urllib.request

import numpy as np
import psutil
import sounddevice as sd

BORN = psutil.Process().create_time()
PORT, SR = 18799, 16000
SAY = ["好的，我已经记下来了，稍后会通知你。", "没找到叫这个名字的文件，要不要换个位置找？", "明天多云，记得带件外套。", "会议改到下午三点了，地点还是在三楼会议室。", "打开了。"]


class Card:
    """麦克风里平时是很轻的底噪，play() 放一段录音；喇叭只看有没有声音出来。都按真实快慢走。"""
    lock, wave, at, done, loud = threading.Lock(), None, 0, 0.0, threading.Event()
    noise = np.random.default_rng(3)

    def __init__(self, samplerate, blocksize=0, callback=None, **_):
        self.sr, self.n, self.cb, self.on = int(samplerate), blocksize or 512, callback, False

    def start(self):
        self.on = True
        threading.Thread(target=self.run, daemon=True).start()

    def stop(self, *_a, **_k):
        self.on = False

    close = abort = stop

    def run(self):
        at = time.perf_counter()
        while self.on:
            at += self.n / self.sr
            wait = at - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
            elif wait < -1:
                at = time.perf_counter()
            self.block()


class Mic(Card):
    @classmethod
    def play(cls, x):
        with cls.lock:
            Card.wave, Card.at, Card.done = x, 0, 0.0

    def block(self):
        out = self.noise.normal(0, 0.0004, self.n).astype(np.float32)
        with self.lock:
            if Card.wave is not None:
                part = Card.wave[Card.at:Card.at + self.n]
                out[:len(part)] += part
                Card.at += self.n
                if Card.at >= len(Card.wave):
                    Card.wave, Card.done = None, time.perf_counter() - (self.n - len(part)) / self.sr
        self.cb(out[:, None], self.n, None, None)


class Speaker(Card):
    def block(self):
        out = np.zeros((self.n, 1), np.float32)
        self.cb(out, self.n, None, None)
        if np.abs(out).max() > 0.004:
            Card.loud.set()


def ask(path, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data, {"Content-Type": "application/json"}), timeout=timeout) as r:
        return json.load(r)


def until(ok, seconds, step=0.02):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        try:
            if ok():
                return True
        except (OSError, ValueError):
            pass
        time.sleep(step)
    return False


def family():
    me = psutil.Process()
    return [me, *me.children(recursive=True)]


class Cpu:
    """这一家子用了多少 CPU 秒。Windows 自带的账 15.6 毫秒才记一笔，一小阵一小阵的活会记错好几倍：数时钟周期。"""
    hz = 0.0

    @classmethod
    def of(cls, pid):
        if os.name != "nt":
            t = psutil.Process(pid).cpu_times()
            return t.user + t.system
        import ctypes
        k, n = ctypes.WinDLL("kernel32"), ctypes.c_ulonglong()
        k.OpenProcess.restype = k.GetCurrentThread.restype = ctypes.c_void_p
        if not cls.hz:
            me = ctypes.c_void_p(k.GetCurrentThread())
            k.QueryThreadCycleTime(me, ctypes.byref(n))
            a, t = n.value, time.perf_counter()
            while time.perf_counter() - t < 0.3:
                pass
            k.QueryThreadCycleTime(me, ctypes.byref(n))
            cls.hz = (n.value - a) / (time.perf_counter() - t)
        h = k.OpenProcess(0x1000, 0, pid)
        if not h:
            return 0.0
        try:
            return n.value / cls.hz if k.QueryProcessCycleTime(ctypes.c_void_p(h), ctypes.byref(n)) else 0.0
        finally:
            k.CloseHandle(ctypes.c_void_p(h))

    @classmethod
    def busy(cls, seconds):
        """这几秒里，占一个核的百分之几。中途才来的、已经走了的不算。"""
        t, a = time.perf_counter(), {p.pid: cls.look(p.pid) for p in family()}
        time.sleep(seconds)
        b = {pid: cls.look(pid) for pid in a}
        return sum(b[pid] - a[pid] for pid in a if a[pid] and b[pid]) / (time.perf_counter() - t) * 100

    @classmethod
    def look(cls, pid):
        try:
            return cls.of(pid)
        except psutil.Error:
            return 0.0


def memory():
    total = 0
    for p in family():
        try:
            m = p.memory_full_info()
            total += getattr(m, "private", 0) or m.uss
        except psutil.Error:
            pass
    return total / 2 ** 20


def measure(waves):
    r = {}
    if not until(lambda: ask("/state").get("listening"), 90):      # 大脑也来接活了，才算能听
        raise RuntimeError("九十秒了还没准备好")
    r["start"] = time.time() - BORN
    Cpu.of(os.getpid())
    end = time.time() + 20
    while Cpu.busy(1.0) > 25 and time.time() < end:      # 刚打开时还在后台准备：等它忙完
        pass
    r["idle"], r["memory"] = Cpu.busy(12), memory()
    ask("/control", {"action": "brain_mode", "value": "external"})      # 下面只量听和说：大脑别真去打开程序
    text, sound = [], []
    r["heard"] = []
    for x in waves:
        got = {}

        def listen():
            try:
                got["text"] = ask("/listen", {"agent": "speed", "timeout": 12}).get("text") or ""
            except OSError:
                got["text"] = ""
            got["at"] = time.perf_counter()
        t = threading.Thread(target=listen, daemon=True)
        t.start()
        time.sleep(0.3)
        Mic.play(x)
        t.join(16)
        r["heard"].append(got.get("text") or "")
        if got.get("text") and Card.done:
            text.append((got["at"] - Card.done) * 1000)
        time.sleep(0.5)
    for i, s in enumerate(SAY):
        time.sleep(0.4)
        Card.loud.clear()
        t0 = time.perf_counter()
        ask("/say", {"agent": "speed", "text": s, "wait": False, "record": False})
        if Card.loud.wait(10):
            sound.append((time.perf_counter() - t0) * 1000)
        ask("/control", {"action": "stop"})
        until(lambda: not ask("/state").get("speaking"), 8)
    r["text"], r["sound"] = [float(np.median(v)) if len(v) * 2 > n else None for v, n in ((text, len(waves)), (sound, len(SAY)))]
    return r


def drive(waves, out):
    try:
        r = measure(waves)
    except Exception as e:  # noqa: BLE001 —— 没跑起来也是结果
        r = {"error": f"{type(e).__name__}: {e}"}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False)
    for p in family()[:0:-1]:
        try:
            p.kill()
        except psutil.Error:
            pass
    os._exit(0)


if __name__ == "__main__":
    with np.load(sys.argv[1]) as z:
        waves = [z[k] for k in sorted(z.files)]
    out, home = sys.argv[2], tempfile.mkdtemp()
    os.environ.update(AV_CONFIG_PATH=os.path.join(home, "c.json"), AV_PREFS_PATH=os.path.join(home, "p.json"), AV_HISTORY_DIR=home, AV_MEMORY_PATH=os.path.join(home, "m.json"))
    sd.InputStream, sd.OutputStream = Mic, Speaker
    threading.Thread(target=drive, args=(waves, out), daemon=True).start()
    sys.path.insert(0, os.getcwd())
    sys.argv = ["server.py", "--port", str(PORT), "--history-dir", home]
    runpy.run_path("server.py", run_name="__main__")
