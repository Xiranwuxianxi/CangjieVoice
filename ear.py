"""办长活时听一个窗口在说什么：会议、听力题、页面上的旁白。

声音直接从那个软件里拿（loopback.app_source），不走麦克风：别的软件、电脑旁边放着的视频，一点都进不来。
在本机断句、识别成一行行字，等大脑来取。这些字只是窗口里的内容，不走用户说话的那条路，永远不会被当成他的口令。

只在大脑说要听的时候听；大脑隔一会儿就来取一次，十秒没来（活干完了、大脑没了）就自己停。声音用过就扔，不写文件、不进日志。
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Callable

import numpy as np

SR = 16000
LEASE_S = 10.0       # 这么久没人来取：不听了
KEEP = 60            # 没取走的最多留这么多句
PAUSE_S = 0.4        # 那边这么久没给声音：补上安静，好让说到一半的那句收尾


def _source(pid: int):
    from loopback import app_source      # 真要听了才载入
    return app_source(pid)


class Ear:
    def __init__(self, hear: Callable[[np.ndarray], str], vad: Callable[[], object],
                 changed: Callable[[], None] = lambda: None, source=None):
        """hear(一句的声音) → 字。vad()：新开一个断句的。changed()：开始听、不听了，各叫一声。source(进程号)：从哪儿拿声音。"""
        self.hear, self.vad, self.changed, self.source = hear, vad, changed, source
        self.lock = threading.Lock()
        self.pid, self.stop, self.until = 0, None, 0.0
        self.why, self.lines = "", []

    @property
    def on(self) -> bool:
        return self.stop is not None

    def aim(self, pid: int) -> dict:
        """听这个软件（0 是不听了），顺便取走刚听到的。同一个就接着听。返回 {"on", "why" 听不到的原因, "lines"}。"""
        with self.lock:
            was, self.until = self.on, time.monotonic() + LEASE_S
            if pid != self.pid:
                if self.stop is not None:
                    self.stop.set()
                self.pid, self.stop, self.why = pid, None, ""
                if pid > 0:
                    self.stop = threading.Event()
                    q: queue.Queue = queue.Queue()
                    threading.Thread(target=self._capture, args=(pid, q, self.stop), name="ear", daemon=True).start()
                    threading.Thread(target=self._cut, args=(q, self.stop), name="ear-cut", daemon=True).start()
            if not pid:
                self.lines = []
            lines, self.lines = self.lines, []
            r = {"on": self.on, "why": self.why, "lines": lines}
        if r["on"] != was:
            self.changed()
        return r

    def _capture(self, pid: int, q: queue.Queue, stop: threading.Event) -> None:
        wait = 1.0
        while not stop.is_set():
            why = "那边不出声了"

            def ready():
                if not stop.is_set():
                    self.why = ""
            try:
                (self.source or _source)(pid).run(lambda x, rate, at: q.put((x, rate)), stop, ready)
            except Exception as e:  # noqa: BLE001 听不到就照实说，不能影响别的
                why = str(e) or type(e).__name__
            if stop.is_set():
                return
            self.why = why
            wait = min(30.0, wait * 2)      # 可能是刚换了声卡：过一会儿再试，越试越慢
            stop.wait(wait)

    def _cut(self, q: queue.Queue, stop: threading.Event) -> None:
        """断成一句一句，交去识别。"""
        from aec import Resampler
        vad, to16k, rate, rest = self.vad(), None, 0, np.zeros(0, np.float32)

        def send():
            while not vad.empty():
                x = np.asarray(vad.front.samples, np.float32).copy()
                vad.pop()
                self._heard(self.hear(x))
        while not stop.is_set():
            if time.monotonic() > self.until:
                self._expire(stop)
                break
            try:
                x, r = q.get(timeout=PAUSE_S)
            except queue.Empty:
                x, r = np.zeros(int(SR * PAUSE_S), np.float32), SR
                if to16k is None or not vad.is_speech_detected():
                    continue
            else:
                if r != rate:
                    to16k, rate = Resampler(r, SR), r
                x = to16k(x)
            rest = np.concatenate([rest, x])
            n = len(rest) // 512 * 512
            for i in range(0, n, 512):
                vad.accept_waveform(rest[i:i + 512])
            rest = rest[n:]
            send()
        vad.flush()      # 换了个窗口听：说到一半的那句也别丢
        send()

    def _heard(self, text: str) -> None:
        text = (text or "").strip()
        with self.lock:
            if text and self.pid:      # 已经不听了才认出来的：不要了
                self.lines = [*self.lines, text][-KEEP:]

    def _expire(self, stop: threading.Event) -> None:
        with self.lock:
            if self.stop is not stop:
                return
            stop.set()
            self.pid, self.stop, self.lines = 0, None, []
        self.changed()
