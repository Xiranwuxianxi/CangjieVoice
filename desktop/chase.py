"""会动的目标：模型只说“追哪个、怎么做”，手在本机照着画面一直跟。

问一次模型最快也要零点八秒到一秒，跟着动只能靠本机：一秒看三四十眼，每一眼只在它附近那一小片里找，几毫秒；
从看到到手真的落下去还要几十毫秒，所以往前多估一点点，手落在它将到的地方。
  追着点（strike）    认得准、估得准了才点，只点一下；估不准就不点
  罩住（shade）       光标一直压在它上面
  躲开（dodge）       离它和跟它一样的那些远一点
  对齐（Align）       按住一个，跟着另一个走，到时候松手
每样都有时限；看丢了、他喊停、他自己动鼠标、来了新指令，马上停。没在跟的时候一点工夫都不花。"""
from __future__ import annotations

import threading
import time
from collections import deque
from math import hypot
from typing import Callable, Iterator, List, Optional, Tuple

import numpy as np

from .backends.base import thin
from .follow import _Crowd, nearest
from .hand import places

WIDE, FINE = 480, 960    # 看的时候缩到多宽；缩完它剩不到 BIG 个点的（小图标）才用大一点的那张
BIG = 22
SAME_S = 0.08            # 正动着的，这么久以内一点没挪：多半是画面还没刷新，不算又看见一回
EVERY_S = 0.022          # 多久看一眼
SHARE = 0.28             # 最多占一个核的这么多：截图慢、电脑慢的自己少看几眼
LEAD_S = 0.035           # 从看到到手落下去，除了截图和找它的工夫，还要这么久
LIKE = 0.62              # 像到这个程度才算还是它
REEL_S, KEEP_S = 0.035, 4.0      # 碰上几个一样的：多久留一张，留多久
LOST_S = 1.2             # 这么久找不着就是没了
USUAL_S, MOST_S = 4.0, 20.0      # 没说多久就跟这么久；最多多久
CHECK_S = 4.0            # 跟着的时候，隔这么久让模型看一眼对不对
TWIN = 0.8               # 像到这个程度就算“有几个一样的”
CLEAR = 120              # 躲的时候离它的边至少这么远


class Twins(Exception):
    """有几个一模一样的，又没有从模型看的那一刻起一直盯着：分不出是哪个。wide：要盯的话缩到多宽。"""

    def __init__(self, wide: int = FINE):
        super().__init__(wide)
        self.wide = wide


class Reel:
    """一直截着，留最近几秒：有几个一样的混在一起跑，得从模型看的那一刻起一帧一帧跟过来才分得清。只在碰上这种时候才开。"""

    def __init__(self, glimpse: Callable, wide: int = FINE, clock: Callable[[], float] = time.monotonic):
        self.glimpse, self.wide, self.clock = glimpse, wide, clock
        self.frames: "deque[Tuple[float, np.ndarray, int]]" = deque()
        self.lock, self.off, self.cpu = threading.Lock(), threading.Event(), 0.0
        threading.Thread(target=self._loop, name="hand-reel", daemon=True).start()

    def _loop(self) -> None:
        bad = 0
        while not self.off.is_set() and bad < 5:
            at, used = self.clock(), time.thread_time()
            try:
                gray, k = self.glimpse(self.wide)
                bad = 0
            except Exception:  # noqa: BLE001 —— 一张没截到再截，老截不到就算了
                bad += 1
                continue
            finally:
                self.off.wait(max(0.002, REEL_S - (self.clock() - at)))
            if self.frames and np.array_equal(gray, self.frames[-1][1]):      # 画面还没刷新
                continue
            with self.lock:
                self.frames.append((at, gray, k))
                while at - self.frames[0][0] > KEEP_S:
                    self.frames.popleft()
            self.cpu += time.thread_time() - used
        self.off.set()
        self.frames.clear()

    def covers(self, at: float) -> bool:
        with self.lock:
            return not self.off.is_set() and bool(self.frames) and self.frames[0][0] <= at

    def after(self, at: float) -> List[Tuple[float, np.ndarray, int]]:
        with self.lock:
            return [f for f in self.frames if f[0] > at]

    def stop(self) -> None:
        self.off.set()


class Quarry:
    """要跟的那个东西。see() 看一眼，predict() 说它到那一刻会在哪；坐标都是屏幕像素。"""

    def __init__(self, glimpse: Callable, seen: np.ndarray, x: int, y: int, clock: Callable[[], float] = time.monotonic,
                 crowd: bool = False, reel: Optional[Reel] = None, at: float = 0.0):
        self.glimpse, self.clock, self.reel = glimpse, clock, None
        self.track: "deque[Tuple[float, float, float]]" = deque(maxlen=7)      # (什么时候, 中心 x, 中心 y)
        self.miss: "deque[float]" = deque(maxlen=4)      # 最近几回估的差多少
        self.turns: "deque[float]" = deque(maxlen=2)      # 最近两回忽然拐弯、忽然跳走是什么时候
        self.met = float("inf")      # 头一回看见它
        self.others: List[Tuple[float, float]] = []      # 跟它长得一样的（躲开时用）
        self.crowd, self.looks, self.cpu, self.found_at = crowd, 0, 0.0, clock()
        green = seen[..., 1]
        rough, r = thin(green, 480)
        _, _, (l, t, R, b) = nearest(rough, min(max(int(x) // r, 0), rough.shape[1] - 1), min(max(int(y) // r, 0), rough.shape[0] - 1))
        self.wide = WIDE if crowd or min(R - l, b - t) >= BIG else FINE      # 躲的时候每一眼都得满屏找
        fine, self.k = thin(green, self.wide)
        k = r / self.k
        l, t, R, b = (max(0, round(v * k)) for v in (l, t, R, b))
        self.patch = fine[t:b, l:R].astype(np.float32)
        self.h, self.w = self.patch.shape
        self.size = float(max(self.w, self.h) * self.k)
        self.box = (self.w * self.k, self.h * self.k)
        if min(self.patch.shape) < 4 or float(self.patch.std()) < 2.5:
            raise ValueError("那儿是空的")
        same = [] if crowd else places(fine.astype(np.float32), [(self.patch, TWIN, 14)])[0]
        if len(same) > 1:      # 有一样的：得从模型看的那一刻起一帧一帧跟过来
            near = sum(hypot(x - l, y - t) < max(self.w, self.h) for x, y, _ in same)      # 那一刻正好两个挨着、叠着：指的是哪个本来就说不清
            if reel is None or reel.wide != self.wide or not reel.covers(at) or near > 1:
                raise Twins(self.wide)
            self.reel, self.done = reel, at
            self.flock = _Crowd([(x + self.w / 2, y + self.h / 2, 1.0) for x, y, _ in same], ((l + R) / 2, (t + b) / 2), (self.w, self.h), at)

    # -- 看一眼
    def see(self) -> bool:
        """看一眼它在哪。返回这一眼看见了没有。"""
        self.looks += 1
        if self.reel is not None:
            return self._catch_up()
        at, cpu = self.clock(), time.thread_time()
        gray, k = self.glimpse(self.wide)
        if k != self.k:
            raise ValueError("屏幕大小变了")
        hit = self._near(gray, at) if self.track else None
        if hit is None and (not self.track or at - self.track[-1][0] > 0.1):      # 附近没有：满屏找一遍
            got = self._everywhere(gray)
            self.others = [self._mid(*g[:2]) for g in got]
            if got and (self.crowd or len(got) == 1 or got[0][2] > got[1][2] + 0.08):
                hit = got[0][:2]
                if self.track:      # 跳到远处去了
                    self.turns.append(at)
                self.track.clear()
        elif self.crowd:
            self.others = [self._mid(*g[:2]) for g in places(gray.astype(np.float32), [(self.patch, 0.75, 14)])[0]]
        self.cpu += time.thread_time() - cpu
        if hit is None:
            return False
        self._note(at, *self._mid(*hit))
        return True

    def _everywhere(self, gray: np.ndarray) -> List[Tuple[float, float, float]]:
        """满屏找。够大的先缩一半粗找，再到那几处对准：省一大半工夫，慢的电脑上也跟得回来；粗找没找着（字太细，缩完糊了）再细找。"""
        if not self.crowd and min(self.h, self.w) >= BIG:
            half = lambda a: a[:a.shape[0] // 2 * 2, :a.shape[1] // 2 * 2].reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).mean(axis=(1, 3), dtype=np.float32)      # noqa: E731
            out: List[Tuple[float, float, float]] = []
            for x, y, _ in places(half(gray), [(half(self.patch), 0.6, 6)])[0]:
                l, t = max(0, 2 * x - 3), max(0, 2 * y - 3)
                part = gray[t:t + self.h + 7, l:l + self.w + 7].astype(np.float32)
                out += [(a + l, b + t, v) for a, b, v in places(part, [(self.patch, 0.75, 1)])[0]]
            out.sort(key=lambda p: -p[2])
            if out and out[0][2] > 0.85:
                return out
        return places(gray.astype(np.float32), [(self.patch, 0.75, 14 if self.crowd else 3)])[0]

    def _mid(self, x: float, y: float) -> Tuple[float, float]:
        return (x + self.w / 2) * self.k, (y + self.h / 2) * self.k

    def _near(self, gray: np.ndarray, at: float) -> Optional[Tuple[float, float]]:
        px, py = self.predict(at)
        gone = hypot(px - self.track[-1][1], py - self.track[-1][2])
        reach = (0.9 * self.size + 0.8 * gone) / self.k + 6
        cx, cy = px / self.k - self.w / 2, py / self.k - self.h / 2
        l, t = int(max(0, cx - reach)), int(max(0, cy - reach))
        part = gray[t:int(max(0, cy + reach)) + self.h + 1, l:int(max(0, cx + reach)) + self.w + 1].astype(np.float32)
        best = None
        for x, y, v in places(part, [(self.patch, LIKE, 3)])[0] if min(part.shape) > 0 else []:
            far = hypot(x + l - cx, y + t - cy) / max(1.0, reach)
            if best is None or v - 0.25 * far > best[0]:
                best = (v - 0.25 * far, x, y, v)
        if best is None:
            return None
        _, x, y, v = best
        ex, ey = self._peak(part, x, y)
        if v < 0.88 and self.steady:      # 样子慢慢变了（转身、变大）：换成现在的样子接着跟
            now = part[y:y + self.h, x:x + self.w]
            if float(now.std()) > 2.5:
                self.patch = 0.5 * self.patch + 0.5 * now
        return x + l + ex, y + t + ey

    def _peak(self, part: np.ndarray, x: int, y: int) -> Tuple[float, float]:
        """一格是好几个屏幕像素：左右上下各错一格比一比，算出零头。"""
        def off(dx: int, dy: int) -> float:
            t, l = y + dy, x + dx
            if t < 0 or l < 0 or t + self.h > part.shape[0] or l + self.w > part.shape[1]:
                return float("inf")
            return float(np.abs(part[t:t + self.h, l:l + self.w] - self.patch).mean())
        here, out = off(0, 0), []
        for a, b in ((off(-1, 0), off(1, 0)), (off(0, -1), off(0, 1))):
            low = min(a, b)      # 差的绝对值在两边是直着涨上去的，按两条直线的交点算
            out.append(0.0 if low == float("inf") or max(a, b) - here < 1e-3 or max(a, b) == float("inf") else 0.5 * (a - b) / (max(a, b) - min(here, low)))
        return min(0.5, max(-0.5, out[0])), min(0.5, max(-0.5, out[1]))

    def _catch_up(self) -> bool:
        """把留着的画面一张张补看完，几个一样的一起算：谁走到哪儿都说得通才算数（follow._Crowd）。"""
        cpu = time.thread_time()
        for at, gray, _ in self.reel.after(self.done):
            found = self._each(gray, at)
            self.flock.step(found, at)
            self.done = at
            x, y, *_, miss, _, _ = self.flock.home
            if miss == 0 and self._sure():
                self._note(at, x * self.k, y * self.k)
        self.cpu += time.thread_time() - cpu
        return bool(self.track) and self.clock() - self.track[-1][0] < 0.09

    def _each(self, gray: np.ndarray, at: float) -> List[Tuple[float, float, float]]:
        """每一个都只在它该在的附近找；有一个没找着，才满屏找一遍。"""
        out: List[Tuple[float, float, float]] = []
        for x, y, vx, vy, t, *_ in self.flock.ways[0][1]:
            d = min(at - t, 0.3)
            reach = 0.9 * self.w + 0.6 * hypot(vx * d, vy * d) + 3
            cx, cy = x + vx * d - self.w / 2, y + vy * d - self.h / 2
            l, u = int(max(0, cx - reach)), int(max(0, cy - reach))
            part = gray[u:int(max(0, cy + reach)) + self.h + 1, l:int(max(0, cx + reach)) + self.w + 1].astype(np.float32)
            got = places(part, [(self.patch, LIKE, 3)])[0] if min(part.shape) > 0 else []
            if not got:
                out = [(a, b, 1.0) for a, b, _ in places(gray.astype(np.float32), [(self.patch, LIKE, 14)])[0]]
                return [(a + self.w / 2, b + self.h / 2, v) for a, b, v in out]
            for a, b, v in got:
                a, b = a + l + self.w / 2, b + u + self.h / 2
                if all(hypot(a - p[0], b - p[1]) > 0.3 * self.w for p in out):
                    out.append((a, b, min(1.0, v + 0.1)))
        return out

    def _sure(self) -> bool:
        """“它其实是旁边那个”说得通不：也说得通，或者这会儿正有一个挨着它，就先不动手。"""
        x, y = self.flock.home[:2]
        if any(hypot(o[0] - x, o[1] - y) < 1.1 * max(self.w, self.h) for o in self.flock.ways[0][1][1:]):
            return False
        other = [c for c, things in self.flock.ways if hypot(things[0][0] - x, things[0][1] - y) > 0.5 * self.w]
        return not other or min(other) > 2.5

    def _note(self, at: float, x: float, y: float) -> None:
        if len(self.track) >= 2:
            (was, lx, ly), (vx, vy) = self.track[-1], self.pace
            if at - was < SAME_S and hypot(x - lx, y - ly) < 0.3 * self.k and hypot(vx, vy) * (at - was) > 1.5 * self.k:
                self.found_at = at
                return
            px, py = self.predict(at)
            off = hypot(px - x, py - y)
            self.miss.append(off)
            if off > max(6.0, 0.3 * self.size, 0.05 * hypot(*self.pace)):      # 忽然拐弯、忽然停住：以前的走法不算数了
                last = self.track[-1]
                self.turns.append(at)
                self.track.clear()
                self.track.append(last)
        self.track.append((at, x, y))
        self.met, self.found_at = min(self.met, at), at

    @property
    def pace(self) -> Tuple[float, float]:
        """一秒走多远：拿最近几眼连成的线算。"""
        if len(self.track) < 2 or self.track[-1][0] - self.track[0][0] < 1e-3:
            return 0.0, 0.0
        a = np.array(self.track)
        t = a[:, 0] - a[:, 0].mean()
        return tuple(float(v) for v in (t @ (a[:, 1:] - a[:, 1:].mean(axis=0))) / max(1e-9, float(t @ t)))

    def predict(self, at: float) -> Tuple[float, float]:
        t, x, y = self.track[-1]
        vx, vy = self.pace
        if len(self.track) >= 4:      # 截图有早有晚，最后一眼单看不准：跟前几眼连成的线对半
            n = len(self.track)
            back = sum(p[0] for p in self.track) / n - t
            x = 0.5 * x + 0.5 * (sum(p[1] for p in self.track) / n - vx * back)
            y = 0.5 * y + 0.5 * (sum(p[2] for p in self.track) / n - vy * back)
        d = min(max(0.0, at - t), 0.3)
        return x + vx * d, y + vy * d

    def short(self, at: float) -> Tuple[float, float]:
        """点的时候少估一点点：它正好在这一下碰边、掉头，也还压得着。"""
        (_, x, y), (px, py) = self.track[-1], self.predict(at)
        far = hypot(px - x, py - y)
        k = max(0.0, 1 - 0.2 * self.size / far) if far > 1 else 0.0
        return x + (px - x) * k, y + (py - y) * k

    @property
    def steady(self) -> bool:
        """估得准不准：最近几眼都落在估的地方附近；老是忽然跳走的，两跳之间站得再稳也不算。"""
        if self.track and (self.track[-1][0] - (self.turns or [self.met])[-1] < 0.1 or len(self.turns) == 2 and self.track[-1][0] - self.turns[0] < 0.4):
            return False
        return len(self.track) >= 4 and len(self.miss) >= 3 and max(list(self.miss)[-3:]) <= max(4.0, 0.2 * self.size, min(0.3 * self.size, 0.045 * hypot(*self.pace)))

    @property
    def lost(self) -> bool:
        return self.clock() - self.found_at > LOST_S

    def rest(self, since: float, used: float) -> None:
        """歇到下一眼。"""
        took = self.clock() - since
        time.sleep(max(0.002, EVERY_S - took, used / SHARE - took))


class Shoo:
    """该不该马上停：他喊停、连按两下 Esc、来了新指令、他自己动了这个窗口上的鼠标。返回为什么，不用停是空的。"""

    def __init__(self, backend, cancelled: Callable[[], bool]):
        self.backend, self.cancelled, self.said = backend, cancelled, ""
        self.home = backend.cursor_position()
        self.sent: "deque[Tuple[float, float]]" = deque(maxlen=3)      # 最近几下把鼠标挪到了哪
        self.ours, self.odd = False, 0      # 动的是真鼠标，不是自己的那个

    def __call__(self) -> str:
        if self.said:
            return self.said
        if self.cancelled() or self.backend.emergency_stop():
            self.said = "他喊停了"
        elif self._grabbed():
            self.said = "他自己动了鼠标"
        return self.said

    def _grabbed(self) -> bool:
        at = self.backend.cursor_position()
        if at is None or self.home is None:
            return False
        near = lambda p, r: hypot(at[0] - p[0], at[1] - p[1]) <= r      # noqa: E731
        mine = any(near(p, 6) for p in self.sent)
        if not self.ours:
            if near(self.home, 14):      # 他的鼠标没动过
                return False
            self.ours = mine
            return not mine and self.backend.busy_here()
        self.odd = max(0, self.odd - 1) if mine else self.odd + 1      # 真鼠标在自己手里：老是不在放的地方，就是他在抢
        return self.odd >= 2


def strike(q: Quarry, press: Callable[[float, float], object], stop: Callable[[], str], secs: float, lead: float = LEAD_S, again: Optional[Callable[[], Optional[Quarry]]] = None) -> str:
    """追着点一下。返回 ""（点了）/ lost（没了）/ late（到时间了还估不准，没点）/ 为什么停。"""
    until = q.clock() + secs
    while True:
        if why := stop():
            return why
        t, used = q.clock(), q.cpu
        if t > until:
            return "late"
        seen = q.see()
        if seen and q.steady and q.clock() - q.track[-1][0] < 0.12:      # 电脑卡了一下、看完已经过了好一会儿的，不照旧的估
            press(*q.short(q.clock() + lead))
            return ""
        if q.lost:
            new = again() if again is not None else None
            if new is None:
                return "lost"
            q, again, until = new, None, max(until, q.clock() + 1.5)
            continue
        q.rest(t, q.cpu - used)


def shade(q: Quarry, go: Callable[[float, float], object], stop: Callable[[], str], secs: float, lead: float = LEAD_S, again: Optional[Callable[[], Optional[Quarry]]] = None) -> str:
    """罩着不放。"""
    until, at = q.clock() + secs, None
    while True:
        if why := stop():
            return why
        t, used = q.clock(), q.cpu
        if t > until:
            return ""
        if q.see():
            x, y = q.predict(q.clock() + lead)
            if at is None or hypot(x - at[0], y - at[1]) > 1.5:
                go(x, y)
                at = (x, y)
        elif q.lost:
            new = again() if again is not None else None
            if new is None:
                return "lost"
            q, again = new, None
        q.rest(t, q.cpu - used)


def dodge(q: Quarry, start: Tuple[float, float], bounds: Tuple[int, int, int, int], go: Callable[[float, float], object], stop: Callable[[], str], secs: float) -> str:
    """离它和跟它一样的那些都远一点。它们没看见的时候原地不动。"""
    until, here, was = q.clock() + secs, start, []
    l, t0, r, b = bounds
    keep = CLEAR + q.size / 2
    ring = [(cos, sin) for cos, sin in ((np.cos(a), np.sin(a)) for a in np.linspace(0, 2 * np.pi, 16, endpoint=False))]
    while True:
        if why := stop():
            return why
        t, used = q.clock(), q.cpu
        if t > until:
            return ""
        q.see()
        flying = []
        for x, y in q.others:      # 每个往哪飞：跟上一眼离得最近的那个比
            old = min(((ox, oy, ot) for ox, oy, ot in was), key=lambda p: hypot(p[0] - x, p[1] - y), default=None)
            d = t - old[2] if old is not None else 0.0
            v = ((x - old[0]) / d, (y - old[1]) / d) if old is not None and d > 1e-3 and hypot(old[0] - x, old[1] - y) < 2 * q.size else (0.0, 0.0)
            flying.append((x, y, *v))
        was = [(x, y, t) for x, y in q.others]

        def room(px: float, py: float) -> float:
            """这儿在接下来半秒里，离最近的那个有多远。"""
            return min((hypot(x + vx * s - px, y + vy * s - py) for x, y, vx, vy in flying for s in (0.05, 0.2, 0.35, 0.5)), default=1e9)
        if flying and room(*here) < keep:
            spots = [(min(max(here[0] + c * d, l), r), min(max(here[1] + s * d, t0), b)) for c, s in ring for d in (60, 140, 260)]
            here = max(spots, key=lambda p: min(room(*p), 1.6 * keep) - 0.15 * hypot(p[0] - here[0], p[1] - here[1]))
            go(*here)
        q.rest(t, q.cpu - used)


class Align:
    """按住一个，让它一直对着另一个会动的，到时候松手（cmd.steer 的一种，见 backends.base.way）。
    按住的那个也看得见时，拿它真正到了哪来改：有的只能横着走，有的走得比手慢。"""

    def __init__(self, goal: Quarry, start: Tuple[int, int], stop: Callable[[], str], secs: float, lead: float = LEAD_S, own: Optional[Quarry] = None, moved: Callable[[float, float], object] = lambda x, y: None,
                 keep: Callable[[float, float], Tuple[float, float]] = lambda x, y: (x, y)):
        self.goal, self.own, self.start, self.stop, self.secs, self.lead, self.moved, self.keep = goal, own, start, stop, secs, lead, moved, keep
        self.stopped, self.rested = "", 0.0
        self.fix, self.rate = [0.0, 0.0], [0.0, 0.0]      # 还差多少；手走一点它走多少（0：这个方向上它不动，或者还没看出来）
        self.base: Optional[Tuple[float, float]] = None
        self.trail: "deque[Tuple[float, float, float]]" = deque(maxlen=12)      # 手什么时候在哪
        self.sums = np.zeros((2, 2))      # 每个方向上攒下来的 手×它、手×手

    def _learn(self, want: Tuple[float, float]) -> None:
        """看手里那个真到了哪：走得比手慢、只能横着走的，照它的脾气改。"""
        if self.own is None or not self.own.see():
            return
        t, *at = self.own.track[-1]
        self.base = self.base or tuple(at)
        hand = next((p[1:] for p in reversed(self.trail) if p[0] <= t - 0.02), None)
        if hand is None:
            return
        for i in (0, 1):
            went = hand[i] - self.start[i]
            self.sums[i] = 0.95 * self.sums[i] + (went * (at[i] - self.base[i]), went * went)
            if self.sums[i][1] > 4000:
                r = self.sums[i][0] / self.sums[i][1]
                self.rate[i] = float(r) if r > 0.2 else 0.0
            if self.rate[i]:
                self.fix[i] = min(40.0, max(-40.0, self.fix[i] + 0.05 * (want[i] - at[i])))

    def _hand(self, want: Tuple[float, float]) -> Tuple[float, float]:
        """它要到 want，手该放在哪。"""
        return tuple(want[i] + self.fix[i] if not self.rate[i] or self.base is None else self.start[i] + (want[i] + self.fix[i] - self.base[i]) / min(5.0, self.rate[i]) for i in (0, 1))

    def along(self, cmd, pts) -> Iterator[Tuple[int, int]]:
        x, y = self.start
        until = self.goal.clock() + self.secs
        while self.goal.clock() < until:
            if why := self.stop():
                self.stopped = why
                break
            t, used = self.goal.clock(), self.goal.cpu + (self.own.cpu if self.own else 0.0)
            if self.goal.see():
                want = self.goal.predict(self.goal.clock() + self.lead)
                self._learn(want)
                to = self.keep(*self._hand(want))
                dx, dy = to[0] - x, to[1] - y
                far = hypot(dx, dy)
                k = min(1.0, max(140.0, 0.5 * far) / far) if far > 140 else 1.0      # 离得远就分几步走过去，不一下子跳到
                x, y = x + dx * k, y + dy * k
            elif self.goal.lost:
                self.stopped = "lost"
                break
            self.moved(x, y)
            self.trail.append((self.goal.clock(), x, y))
            yield round(x), round(y)
            self.goal.rest(t, self.goal.cpu + (self.own.cpu if self.own else 0.0) - used)
        if self.stopped:      # 半路停的：退回原处再松手，不落在别的东西上
            sx, sy = self.start
            for i in range(1, 6):
                yield round(x + (sx - x) * i / 5), round(y + (sy - y) * i / 5)
            x, y = self.start
        cmd.x2, cmd.y2 = round(x), round(y)


class Errand:
    """正在做的一件跟着动的事：在后台做，这边接着问模型对不对。"""

    def __init__(self, name: str, work: Callable[[], str]):
        self.name, self.why, self.began = name, "", time.monotonic()
        self.over = threading.Event()
        self.called_off = False

        def run():
            try:
                self.why = work()
            except Exception as e:  # noqa: BLE001 —— 做不下去就停，照实说
                self.why = f"{type(e).__name__}: {e}"
            self.over.set()
        self._thread = threading.Thread(target=run, name="hand", daemon=True)
        self._thread.start()

    def halt(self, most_s: float = 1.0) -> None:
        self.called_off = True
        self.over.wait(most_s)


__all__ = ["Align", "Errand", "Quarry", "Reel", "Shoo", "Twins", "dodge", "shade", "strike"]
