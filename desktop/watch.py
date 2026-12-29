"""动手的时候一直看着屏幕：后台隔一会儿截一张，只留变了的。

只在办事那几秒开，办完就停；画面没变只比一张小图，什么都不留。用处：
  - fresh()    最近那张画面：点之前核对“模型看到的那个地方现在还是不是那样”，不用专门再截一次
  - clip()     上次看过之后画面怎么变的（几张小图）：闪了一下就没了的提示、进度，只看前后两张截图是看不到的
  - flashed()  闪过就没了的那一块原图：在本机认字，把提示写给模型"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import numpy as np

EVERY_S = 0.22              # 隔多久看一眼；一张要花得久，就按花的时间拉长，最多占一个核的五分之一
KEEP = 8                    # 最多留几张变化
SMALL_W, SMALL_H = 120, 75  # 比较用的小图
SHARE = 0.2


@dataclass
class Shot:
    at: float
    small: np.ndarray            # 灰度小图，比较用
    view: np.ndarray             # 给模型看的缩小图
    box: Tuple[int, int, int, int]        # 跟上一张比，变了的那一块（原图像素）
    piece: Optional[np.ndarray]  # 那一块的原图；太大（整页都换了）就不留


def glance(px: np.ndarray) -> np.ndarray:
    """抽点的灰度小图，不到 1 毫秒。每格取 4×4 个点的平均，小字变了也看得出来。"""
    h, w = px.shape[:2]
    r = np.minimum((np.arange(SMALL_H * 4) + 0.5) * h / (SMALL_H * 4), h - 1).astype(np.intp)
    c = np.minimum((np.arange(SMALL_W * 4) + 0.5) * w / (SMALL_W * 4), w - 1).astype(np.intp)
    return px[r[:, None], c, 1].reshape(SMALL_H, 4, SMALL_W, 4).mean(axis=(1, 3), dtype=np.float32)


def differs(a: np.ndarray, b: np.ndarray, level: float = 6.0) -> np.ndarray:
    return np.abs(a - b) > level


def popped(old: np.ndarray, new: np.ndarray, cmd) -> bool:
    """点的那一处之外冒出来好几行东西：白底上弹个白菜单，整张图平均下来几乎没变，要这样看。按钮自己变个色、光标闪、时钟走字不算。"""
    h, w = new.shape[:2]
    d = differs(glance(old), glance(new))
    if getattr(cmd, "has_point", False):
        x, y = int(cmd.x * SMALL_W / w), int(cmd.y * SMALL_H / h)
        d[max(0, y - 2):y + 3, max(0, x - 9):x + 10] = False
    return int(d.sum()) >= 12 and int(d.any(axis=1).sum()) >= 4


def shrink(px: np.ndarray, side: int) -> np.ndarray:
    """按整数倍抽点缩小：给模型看个大概，不求字清楚。"""
    k = max(1, int(np.ceil(max(px.shape[:2]) / side)))
    return np.ascontiguousarray(px[k // 2::k, k // 2::k, :3])


class ScreenWatch:
    def __init__(self, grab: Callable[[], np.ndarray], every_s: float = EVERY_S, side: int = 720,
                 clock: Callable[[], float] = time.monotonic, peek: Optional[Callable[[], np.ndarray]] = None,
                 strip: Optional[Callable[[int, int], Optional[np.ndarray]]] = None):
        """peek：盯着看时用的截法，我们画的光标会一起截进去（Linux）；grab 是干净的，核对时才用。没有 peek 就是两样一样。
        strip(上, 下)：只截这几行，比截整屏快一半多（Mac）；这会儿截不了回 None。"""
        self._strip = strip
        self.took = 0.03      # 上次只截一条花了多久
        self._peek, self._clean = peek or grab, peek is None
        self._grab, self.every_s, self.side, self.clock = grab, every_s, side, clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._shots: "deque[Shot]" = deque(maxlen=KEEP)
        self._last: Optional[Tuple[float, np.ndarray]] = None       # (什么时候截的, 原图)
        self._small: Optional[np.ndarray] = None
        self.looks = self.changes = 0
        self.busy_s = 0.0
        self.calm: Callable[[], bool] = lambda: False      # 有东西正盯着（follow.Gaze）：两边抢着截屏会互相拖慢，这边看慢一半

    def start(self) -> "ScreenWatch":
        self._thread = threading.Thread(target=self._loop, name="screen-watch", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            self._shots.clear()
            self._last = None

    def _loop(self) -> None:
        bad = 0
        while not self._stop.is_set():
            t0, cpu = time.perf_counter(), time.thread_time()
            try:
                self.look(self._peek(), self.clock())
                bad = 0
            except Exception:  # noqa: BLE001 —— 截不到就算了：正式那张截图照常截，不能因为它耽误办事
                bad += 1
                if bad >= 3:
                    return
            took, used = time.perf_counter() - t0, time.thread_time() - cpu
            self.busy_s += used
            self._stop.wait(max(0.03, self.every_s * (2 if self.calm() else 1) - took, used / SHARE - took))

    def look(self, px: np.ndarray, at: float) -> bool:
        """记一张；返回画面变了没有。"""
        small = glance(px)
        with self._lock:
            if self._stop.is_set():
                return False
            self.looks += 1
            before, self._small, self._last = self._small, small, (at, px)
            moved = differs(small, before) if before is not None else None
        if moved is not None and not moved.any():
            return False
        h, w = px.shape[:2]
        if moved is None:
            box, piece = (0, 0, w, h), None
        else:
            rows, cols = np.flatnonzero(moved.any(axis=1)), np.flatnonzero(moved.any(axis=0))
            box = (max(0, int((cols[0] - 1) * w / SMALL_W)), max(0, int((rows[0] - 1) * h / SMALL_H)),
                   min(w, int((cols[-1] + 2) * w / SMALL_W)), min(h, int((rows[-1] + 2) * h / SMALL_H)))
            big = (box[2] - box[0]) * (box[3] - box[1]) > 0.25 * w * h
            piece = None if big else px[box[1]:box[3], box[0]:box[2], :3].copy()
        shot = Shot(at, small, shrink(px, self.side), box, piece)
        with self._lock:
            if not self._stop.is_set():
                self._shots.append(shot)
                self.changes += moved is not None
        return True

    def fresh(self, max_age_s: float = 0.6) -> Optional[Tuple[float, np.ndarray]]:
        """(什么时候截的, 画面)；太旧就没有。"""
        with self._lock:
            last = self._last
        return last if last is not None and self.clock() - last[0] <= max_age_s else None

    def now(self, max_age_s: float = 0.03, since: float = float("-inf")) -> Optional[Tuple[float, np.ndarray]]:
        """这一刻的画面：刚看过就用那张，不然当场再截一张。since：得是这以后截的（自己刚点过一下，之前的不算）。"""
        got = self.fresh(max_age_s) if self._clean else None
        if got is not None and got[0] < since:
            got = None
        if got is None:
            try:
                at, px = self.clock(), self._grab()
                self.look(px, at)
            except Exception:  # noqa: BLE001
                return self.fresh()
            got = None if self._stop.is_set() else (at, px)      # 电脑忙，截一张花了好久也是刚截的，不能当成没有
        return got

    def near(self, rows: Tuple[int, int], since: float = float("-inf")) -> Optional[Tuple[float, np.ndarray, bool]]:
        """这一刻的画面，只要 rows 这几行是新的：(什么时候, 画面, 是不是只有这几行新)。"""
        got = self.fresh(0.03) if self._clean else None
        if got is not None and got[0] < since:
            got = None
        if got is None and (part := self._part(rows)) is not None:
            return part
        got = got or self.now(since=since)
        return None if got is None else (*got, False)

    def _part(self, rows: Tuple[int, int]) -> Optional[Tuple[float, np.ndarray, bool]]:
        with self._lock:
            last = self._last
        if self._strip is None or last is None or rows[1] - rows[0] > 0.6 * last[1].shape[0]:
            return None
        at, got = self.clock(), self._strip(*rows)
        self.took = self.clock() - at
        if got is None or got.shape != (rows[1] - rows[0], *last[1].shape[1:]):
            return None
        px = last[1].copy()
        px[rows[0]:rows[1]] = got
        return at, px, True

    def raw(self, rows: Optional[Tuple[int, int]] = None) -> Tuple[float, np.ndarray, bool]:
        """只截一张，不记账：手在路上时一秒要看很多张。(什么时候, 画面, 是不是只有 rows 这几行新)"""
        if rows is not None and (part := self._part(rows)) is not None:
            return part
        at = self.clock()
        return at, self._peek(), False

    def since(self, at: float) -> List[Shot]:
        with self._lock:
            return [s for s in self._shots if s.at > at]

    def _gone(self, at: float) -> List[Shot]:
        """在 at 之后出现过、现在又不在了的画面：跟开头不一样，跟最后也不一样。"""
        with self._lock:
            shots, now = list(self._shots), self._small
        old = [s for s in shots if s.at <= at]
        if now is None or not old:
            return []
        start, out = old[-1].small, []
        for s in shots:
            if s.at > at and int((differs(s.small, start, 10) & differs(s.small, now, 10)).sum()) >= 6:
                out.append(s)
        return out

    def clip(self, at: float, most: int = 4) -> List[np.ndarray]:
        """at 之后闪过又没了的样子，加上前后各一张，按时间排好；没有这种画面就是空的（前后两张截图已经说明白了）。"""
        gone = self._gone(at)
        if not gone:
            return []
        step = max(1, int(np.ceil(len(gone) / max(1, most - 2))))
        with self._lock:
            old = [s for s in self._shots if s.at <= at]
            last = self._last
        views = [s.view for s in old[-1:]] + [s.view for s in gone[::step]]
        return views + ([shrink(last[1], self.side)] if last is not None else [])

    def pace(self, every_s: float, n: int, side: int) -> None:
        """长活里看多勤、留几张、小图多大：要把上次看完以后发生的事连着给模型看。"""
        with self._lock:
            self.every_s, self.side = every_s, side
            if n > (self._shots.maxlen or 0):
                self._shots = deque(self._shots, maxlen=n)

    film_at: List[float] = []

    def film(self, at: float, most: int = 6, until: float = float("inf")) -> List[np.ndarray]:
        """at 之后（到 until 为止）画面一路怎么变的，挑几张，按时间排好；没变过就是空的。"""
        with self._lock:
            old, new = [s for s in self._shots if s.at <= at][-1:], [s for s in self._shots if at < s.at <= until]
        if not new:
            return []
        shots = old + new
        pick = sorted({round(i * (len(shots) - 1) / max(1, most - 1)) for i in range(most)}) if len(shots) > most else range(len(shots))
        self.film_at = [shots[i].at for i in pick]      # 每一张是什么时候的：要盯的东西可能只在其中一张里看得见
        return [shots[i].view for i in pick]

    def flashed(self, at: float, most: int = 2) -> List[np.ndarray]:
        """闪过又没了的那一块原图（一条提示、一个小气泡），从新到旧。"""
        return [s.piece for s in reversed(self._gone(at)) if s.piece is not None and min(s.piece.shape[:2]) >= 12][:most]


def same_place(seen: np.ndarray, now: np.ndarray, x: int, y: int, half: Tuple[int, int] = (70, 34), wide: bool = True) -> bool:
    """要点的那一小块，跟模型看到的那张比，还是不是原来的样子。鼠标移上去变个底色不算变。"""
    if seen.shape[:2] != now.shape[:2]:
        return True
    part = np.s_[max(0, y - half[1]):y + half[1], max(0, x - half[0]):x + half[0], :3]
    a, b = seen[part].astype(np.int16), now[part].astype(np.int16)
    if not a.size:
        return True
    if wide and a.reshape(-1, a.shape[2]).std(axis=0).max() < 4:      # 点的是一行中间的空白：看不出这一行换没换，往两边多看些
        return same_place(seen, now, x, y, (seen.shape[1] // 4, half[1] // 2), wide=False)
    ma, mb = np.median(a, axis=(0, 1)), np.median(b, axis=(0, 1))
    if np.abs(ma - mb).max() > 90:
        return False                 # 蓝按钮变成了红按钮
    # 各自减掉自己的底色再比：整块变亮变暗不算，字和图换了才算。跟字迹本身比，不跟整块面积比：字只占一小点地方
    a, b = a - ma, b - mb
    ink = (np.abs(a).max(axis=2) > 40) | (np.abs(b).max(axis=2) > 40)
    other = np.abs(a - b).max(axis=2) > 40
    return bool(other.mean() < 0.02 or other.sum() < 0.35 * ink.sum())


def same_picture(a: np.ndarray, b: np.ndarray) -> bool:
    """两张隔点抽的灰度图是不是一模一样：数字从 1 变成 2 就算变了，所以几乎一个点都不许差。"""
    return a.shape == b.shape and int((np.abs(a.astype(np.int16) - b) > 24).sum()) <= 3


__all__ = ["ScreenWatch", "Shot", "glance", "same_picture", "same_place", "shrink"]
