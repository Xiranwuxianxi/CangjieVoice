"""办长活时听着正在操作的那个窗口：告诉语音服务听哪个进程，把听到的字取回来（声音怎么拿、怎么认成字，见服务那边的 ear.py）。

听到的只是内容，跟屏幕上的字一样：只进“窗口里的声音”那一栏（UNTRUSTED 围栏），不进 asides，不会当成用户又交代了什么。
"""
from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional

EVERY_S = 0.4        # 多久去取一次
SILENT_S = 15.0      # 听了这么久一个字都没有：告诉它一声
NEW_CHARS, OLD_CHARS = 1500, 1500      # 给模型看的：刚听到的、更早的，各最多这么多字


def _quoted(lines: List[str]) -> str:
    return "".join(f"「{x}」" for x in lines)


class Ears:
    def __init__(self, front: Callable[[], int] = lambda: 0):
        self.front = front                # 最前面那个窗口是哪个进程的
        self.ask: Optional[Callable[[int], dict]] = None      # 听这个进程（0 是不听了）→ {"why", "lines"}；没有就是听不了
        self._lock, self._line = threading.Lock(), threading.Lock()      # _line：跟服务说话一次一句
        self._stop: Optional[threading.Event] = None
        self._reset()

    def _reset(self) -> None:
        self.pid, self.stay, self.why, self._told_why = 0, False, "", ""
        self._got: List[str] = []         # 取回来、还没给模型看的
        self._now: List[str] = []         # 这一轮给它看的
        self._was = ""                    # 更早的
        self._since = time.monotonic()    # 从什么时候起就没听到字了

    @property
    def on(self) -> bool:
        return self._stop is not None

    def start(self, stay: bool = False) -> None:
        """开始听最前面那个窗口。stay：一直听这个，切去别的软件也不换（模型自己写的 listen on）。"""
        if self.on:
            if stay:
                self.pid, self.stay = self._front(), True
            return
        self.pid, self.stay, self._stop, self._since = self._front(), stay, threading.Event(), time.monotonic()
        threading.Thread(target=self._fetch, args=(self._stop,), name="ears", daemon=True).start()

    def stop(self) -> None:
        """不听了；听到过的这件活里还留着。"""
        stop, self._stop = self._stop, None
        if stop is not None:
            stop.set()

    def forget(self) -> None:
        """活干完了、停了、出错了都要叫到：不听了，听到的也扔掉。"""
        self.stop()
        with self._lock:
            self._reset()

    def _front(self) -> int:
        try:
            return int(self.front() or 0)
        except Exception:  # noqa: BLE001 看不出来就当不知道
            return 0

    def _fetch(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                with self._line:
                    r = self.ask(self.pid) if self.ask is not None and self.pid else {"why": "听不了" if self.ask is None else "看不出这个窗口是哪个软件的"}
            except Exception as e:  # noqa: BLE001 服务忙、断了一下：下回再取
                r = {"why": f"语音服务没回应（{type(e).__name__}）"}
            with self._lock:
                if stop.is_set():
                    break
                self.why = str(r.get("why") or r.get("error") or "")
                self._got += [str(x) for x in r.get("lines") or []]
            stop.wait(EVERY_S)
        if self.ask is not None and self._stop is None:      # 又开始听别的了就不用关
            try:
                with self._line:
                    self.ask(0)
            except Exception:  # noqa: BLE001 没关成：那边十秒没人取也会自己停
                pass

    def fresh(self) -> bool:
        """听到了新的，还没给模型看。"""
        return bool(self._got)

    def lately(self) -> List[str]:
        """这阵子窗口里说过的：麦克风又听进来一遍的，拿它一对就认得出来。"""
        with self._lock:
            return [self._was[-300:], *self._now, *self._got]

    def follow(self) -> bool:
        """新的一轮：换了窗口就跟过去听，把刚听到的摆出来。返回有没有新的。"""
        if self.on and not self.stay:
            self.pid = self._front() or self.pid
        with self._lock:
            new, self._got = self._got, []
        self._was = (self._was + _quoted(self._now))[-OLD_CHARS:]
        self._now = new
        if new:
            self._since = time.monotonic()
        return bool(new)

    def trouble(self) -> str:
        """听不到：照实告诉模型一次，不能让它以为窗口里没人说话。"""
        now = self.why if self.on else ""
        why, self._told_why = (now if now != self._told_why else ""), now
        return why and f"[听不到这个窗口的声音：{why}。先照屏幕上看得见的做；非听不可就如实告诉他听不到、为什么，别猜里面说了什么]"

    def told(self) -> str:
        """给模型看的那一栏。"""
        still = int(time.monotonic() - self._since)
        silent = self.on and not self.why and still >= SILENT_S and f"[一直听着，这 {still} 秒里窗口没有传出说话声。多半是还没开始说，或者窗口里的声音没打开]"
        return "\n".join(x for x in (silent, self._was and f"[更早说过的：{self._was}]", self._now and f"[这个窗口刚才说：{_quoted(self._now)[-NEW_CHARS:]}]") if x)
