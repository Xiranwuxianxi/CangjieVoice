"""在本机盯住一个会动的东西：模型指一下是哪个，之后它去哪儿由这里一帧一帧跟，不问模型。

模型看一眼要一秒多，几个长得一样的东西零点几秒就换了位置，看几张截图是跟不住的。做法：
  - 指的那一处剪下来当样子，每一帧找出所有跟它长得一样的地方（归一化相关，FFT 算）
  - 长得一样的一起跟；擦肩而过、叠在一起时不当场拍板，几种可能都留着，分开以后哪种走得顺就是哪种
  - 不动了、被别的东西盖住了，就改跟盖住它的那个（球被扣进杯子里）
只用一张缩小的灰度图，跟一帧几毫秒。"""
from __future__ import annotations

import threading
import time
from collections import deque
from math import exp, hypot
from typing import Callable, List, Optional, Tuple

import numpy as np

SAME = 0.70          # 像到这个程度才算同一种东西
ALIKE = 0.82         # 一开始停着的时候，像到这个程度的都算一伙
HALF = 0.93          # 只对上半边的，分打个折
MOST = 14            # 最多一起跟几个长得一样的
STILL_S = 0.55       # 这么久没挪窝算停住了
WAYS = 40            # 同时留几种分法
GAP = 15             # 连着这么多帧看不见：跟丢了
BEND = 0.4           # 一帧里拐多大的弯算平常（跟它自己多大比）
REACH, GROW = 1.6, 0.3       # 一帧最远找到哪儿；没看见的每多一帧放宽多少
SWIFT = 0.6          # 正跑着的，这一帧跑出去多远，就再放宽它的几成
HID, BARE = 1.2, 3.0      # 一帧没看见扣多少：被一样的挡着 / 那儿空着
EVERY_S = 0.028      # 多久看一眼
KEEP_S = 7.0         # 留最近几秒：模型要想一两秒，服务慢的时候三四秒


def _size(n: int) -> int:
    """FFT 算得快的长度：只含 2、3、5。"""
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1


def _spread(seen: np.ndarray, where: np.ndarray) -> np.ndarray:
    """从 seen 起，在 where 里上下左右连着的都算上。"""
    while True:
        grown = seen.copy()
        grown[1:] |= seen[:-1]
        grown[:-1] |= seen[1:]
        grown[:, 1:] |= seen[:, :-1]
        grown[:, :-1] |= seen[:, 1:]
        grown &= where
        if (grown == seen).all():
            return seen
        seen = grown


def soft(gray: np.ndarray) -> np.ndarray:
    """轻轻抹匀一下：细条纹挪了半格，不该就不像了。"""
    g = gray.astype(np.float32)
    g[1:-1] = (g[:-2] + 2 * g[1:-1] + g[2:]) / 4
    g[:, 1:-1] = (g[:, :-2] + 2 * g[:, 1:-1] + g[:, 2:]) / 4
    return g


def _backdrop(part: np.ndarray) -> np.ndarray:
    """底色中间亮四角暗、深一块浅一块的：配一张平滑的曲面当底色，离得远的（东西本身）不算，反复几回。"""
    h, w = part.shape
    v, u = np.mgrid[-1:1:h * 1j, -1:1:w * 1j]
    terms = np.stack([np.ones_like(u), u, v, u * u, u * v, v * v], axis=-1).reshape(-1, 6)
    flat = part.reshape(-1).astype(np.float64)
    some = np.arange(0, flat.size, 5)
    keep = np.ones(some.size, bool)
    for _ in range(5):
        fit = np.linalg.lstsq(terms[some][keep], flat[some][keep], rcond=None)[0]
        off = np.abs(terms[some] @ fit - flat[some])
        keep = off <= max(4.0, 1.5 * float(np.median(off)))
    return (terms @ fit).reshape(h, w)


def outline(gray: np.ndarray, x: int, y: int, sure: bool = False) -> Optional[Tuple[int, int, int, int]]:
    """指的那一处的东西有多大：从那一点往外，把跟四周底色不一样、又连在一起的圈起来。圈不出来就取一小方块（sure：圈不出来就是 None，那儿没东西）。"""
    h, w = gray.shape
    r = max(24, w // 8)
    l, t, R, b = max(0, x - r), max(0, y - r), min(w, x + r + 1), min(h, y + r + 1)
    part, cy, cx = gray[t:b, l:R].astype(np.int16), y - t, x - l
    edge = max(2, r // 12)
    rows = np.median(part, axis=1, keepdims=True)                             # 底色常是上下渐变的，一行一行地比
    k = np.linspace(0, 1, part.shape[0])[:, None]
    top, foot = np.median(part[:edge]), np.median(part[-edge:])
    ends = top * (1 - k) + foot * k     # 一排东西挨得很紧，一行里大半都不是底色：拿上下两头当底色；有一头被别的窗口挡着就只信另一头
    least = max(6, w // 90)
    even = soft(part)
    steep = np.zeros(part.shape, np.float32)
    steep[1:-1, 1:-1] = np.maximum(np.abs(even[2:, 1:-1] - even[:-2, 1:-1]), np.abs(even[1:-1, 2:] - even[1:-1, :-2]))
    for base in (_backdrop(part), ends, foot, top, rows):
        for level in (18, 10, 32):
            blank = np.abs(part - base) <= level
            rim = np.zeros_like(blank)
            rim[[0, -1]] = rim[:, [0, -1]] = True
            inside = ~_spread(rim & blank, blank)      # 从四周的底色往里淹，淹不到的就是东西：里头有花纹、颜色跟底色一样也不怕
            seed = np.zeros_like(blank)
            seed[max(0, cy - 2):cy + 3, max(0, cx - 2):cx + 3] = True
            if (inside & seed).sum() < 0.5 * seed.sum():
                continue
            seen = _spread(seed & inside, inside)
            body = np.zeros_like(seen)
            body[1:-1, 1:-1] = seen[2:, 1:-1] & seen[:-2, 1:-1] & seen[1:-1, 2:] & seen[1:-1, :-2]
            if float(np.median(steep[seen & ~body])) < 5:      # 真东西的边是突变的；慢慢变亮变暗的是背景
                continue
            tall, wide = seen.sum(axis=1), seen.sum(axis=0)
            ys, xs = np.flatnonzero(tall > 1), np.flatnonzero(wide > 1)
            if len(ys) and len(xs):
                box = (l + int(xs[0]), t + int(ys[0]), l + int(xs[-1]) + 1, t + int(ys[-1]) + 1)
                if least <= box[2] - box[0] < 1.7 * r and least <= box[3] - box[1] < 1.7 * r:
                    return box
    if sure:
        return None
    s = max(8, w // 40)
    return max(0, x - s), max(0, y - s), min(w, x + s), min(h, y + s)


def nearest(gray: np.ndarray, x: int, y: int) -> Tuple[int, int, Tuple[int, int, int, int]]:
    """模型看小图指位置，常偏出去一点，落在空地上、两样东西的缝里：换成离得最近的那个东西。(落在哪, 它多大)"""
    box = outline(gray, x, y, sure=True)
    if box is not None:
        return x, y, box
    h, w = gray.shape
    r = w // 8
    l, t = max(0, x - r), max(0, y - r)
    g = soft(gray)[t:y + r + 1, l:x + r + 1]
    edge = np.zeros(g.shape, bool)
    edge[1:-1, 1:-1] = np.maximum(np.abs(g[2:, 1:-1] - g[:-2, 1:-1]), np.abs(g[1:-1, 2:] - g[1:-1, :-2])) > 14
    ys, xs = np.nonzero(edge)
    dy, dx = ys + t - y, xs + l - x
    far = np.hypot(dx, dy)
    tried, best = set(), None
    for i in np.argsort(far):
        d = float(far[i])
        if d > r or len(tried) >= 14 or best is not None and d > best[0] + 6:
            break
        if (cell := (int(xs[i]) // 8, int(ys[i]) // 8)) in tried:
            continue
        tried.add(cell)
        k = (d + 5) / max(d, 1.0)      # 边再往里一点，才在它身上
        px, py = min(max(round(x + dx[i] * k), 0), w - 1), min(max(round(y + dy[i] * k), 0), h - 1)
        box = outline(gray, px, py, sure=True)
        if box is None:
            continue
        gap = hypot(max(box[0] - x, 0, x - box[2]), max(box[1] - y, 0, y - box[3]))
        if best is None or gap < best[0]:
            best = (gap, (box[0] + box[2]) // 2, (box[1] + box[3]) // 2, box)
    return (x, y, outline(gray, x, y)) if best is None else best[1:]


def alike(found: list) -> list:
    """停着的时候哪些算一伙：从最像的往下数，忽然差出一截的地方断开。"""
    vs = [v for _, _, v in found if v >= SAME]
    cut = max(range(1, len(vs)), key=lambda i: vs[i - 1] - vs[i], default=0)
    if cut and vs[cut - 1] - vs[cut] > 0.06 and vs[cut] < 0.87:      # 光线暗一点的那个也是一伙的
        return found[:cut]
    return [f for f in found if f[2] >= ALIKE]


class _Look:
    """一种样子，和它在一整张图里跟每个地方有多像。被挡住一半也要认得出，所以左右、上下半边也各比一次。"""

    def __init__(self, gray: np.ndarray, box: Tuple[int, int, int, int]):
        l, t, r, b = box
        self.patch, self.shape = soft(gray)[t:b, l:r], gray.shape      # 先抹匀再剪：边上那一圈才跟整张图里的一样
        shape = gray.shape
        self.h, self.w = h, w = self.patch.shape
        self.full = (_size(shape[0] + h), _size(shape[1] + w))
        self.parts, self.floor = [], SAME
        for y0, x0, y1, x1 in ((0, 0, h, w), (0, 0, h, w // 2), (0, w - w // 2, h, w), (0, 0, h // 2, w), (h - h // 2, 0, h, w)):
            z = self.patch[y0:y1, x0:x1]
            z = z - z.mean()
            hole = np.zeros((h, w), np.float32)
            hole[y0:y1, x0:x1] = z
            self.parts.append((y0, x0, y1, x1, float(np.sqrt((z * z).sum())) or 1.0, np.conj(np.fft.rfft2(hole, self.full))))

    def settle(self, gray: np.ndarray) -> None:
        """哪半边单看会认错地方（杯子的上半截跟中间一截差不多），那半边就不用。"""
        whole, every = self.parts[:1], self.parts
        self.parts = whole
        seen = self.places(gray, 0.5)
        real = alike(seen)
        rest = [f[2] for f in seen if f not in real]
        if real and rest:      # 真的和最像的假的，中间划一道：别处的边角、按钮就不会混进来
            self.floor = min(max(SAME, (min(f[2] for f in real) + max(rest)) / 2), 0.8)
        good = []
        for p in every[1:]:
            self.parts = [p]
            if all(any(abs(x - a) < 0.15 * self.w + 1 and abs(y - b) < 0.15 * self.h + 1 for a, b, _ in real) for x, y, _ in self.places(gray, SAME + 0.02)):
                good.append(p)
        self.parts = whole + good

    def score(self, gray: np.ndarray) -> np.ndarray:
        """每个地方有多像：整个比的分，和半边比的分（打个折）里高的那个。"""
        g = soft(gray)
        H, W = self.shape[0] - self.h + 1, self.shape[1] - self.w + 1
        f = np.fft.rfft2(g, self.full)
        one, two = (np.zeros((g.shape[0] + 1, g.shape[1] + 1)) for _ in range(2))
        np.cumsum(np.cumsum(g, axis=0, dtype=np.float64), axis=1, out=one[1:, 1:])
        np.cumsum(np.cumsum(g * g, axis=0, dtype=np.float64), axis=1, out=two[1:, 1:])
        best = None
        for y0, x0, y1, x1, norm, k in self.parts:
            top = np.fft.irfft2(f * k, self.full)[:H, :W]
            s, q = (c[y1:y1 + H, x1:x1 + W] - c[y0:y0 + H, x1:x1 + W] - c[y1:y1 + H, x0:x0 + W] + c[y0:y0 + H, x0:x0 + W] for c in (one, two))
            v = top / (np.sqrt(np.maximum(q - s * s / ((y1 - y0) * (x1 - x0)), 1.0)) * norm)
            # 花纹对得上还不够，明暗也要差不多：纯色的一块除出来的分是虚的
            v *= np.clip(np.sqrt(np.maximum(q - s * s / ((y1 - y0) * (x1 - x0)), 0.0)) / norm, 0, 1) ** 0.5
            v = v if (y0, x0, y1, x1) == (0, 0, self.h, self.w) else HALF * v
            best = v if best is None else np.maximum(best, v)
        return best

    def places(self, gray: np.ndarray, floor: float = 0.0) -> List[Tuple[float, float, float]]:
        """[(中心 x, 中心 y, 有多像)]，从最像的开始；靠得太近的只留一个。"""
        m = self.score(gray)
        out: List[Tuple[float, float, float]] = []
        gy, gx = max(2, int(self.h * 0.3)), max(2, int(self.w * 0.3))
        while len(out) < MOST:
            i = int(m.argmax())
            y, x = divmod(i, m.shape[1])
            v = float(m[y, x])
            if v < (floor or self.floor):
                break
            out.append((x + self.w / 2, y + self.h / 2, v))
            m[max(0, y - gy):y + gy + 1, max(0, x - gx):x + gx + 1] = -1.0
        return out


class _Crowd:
    """长得一样的一群一起算：每种可能都是“谁在哪、多快”，每一帧把看到的分给它们。

    只算自己那一个容易跟错：旁边停着的也长这样。一起分就不会，它走到这儿，别的就只能在那儿。
    叠在一起分不清的时候几种分法都留着，分开以后哪种走得顺（不忽然拐弯、不忽然停住）就是哪种。"""

    def __init__(self, found, home: Tuple[float, float], size: Tuple[int, int], at: float):
        self.w, self.h = size
        self.size, self.at = float(max(size)), at
        # 每一个：x, y, 速度 x, 速度 y, 什么时候看准的, 连着几帧没看见, 加速度 x, 加速度 y。第一个是要跟的
        one = [(*home, 0.0, 0.0, at, 0, 0.0, 0.0)]
        one += [(x, y, 0.0, 0.0, at, 0, 0.0, 0.0) for x, y, v in alike(found) if hypot(x - home[0], y - home[1]) > 0.4 * min(size)]
        self.ways: List[Tuple[float, list]] = [(0.0, one[:MOST])]      # [(扣了多少分, 每一个)]，最顺的在前

    def step(self, found, at: float) -> None:
        self.at, out = at, []
        for cost, things in self.ways:
            ahead = []
            for x, y, vx, vy, t, _, ax, ay in things:
                d = min(at - t, 0.4)
                k = 0.5 * min(d, 0.045) ** 2      # 隔得久了就别再按刚才的加速往前推：它多半已经慢下来了
                ahead.append((x + vx * d + ax * k, y + vy * d + ay * k))
            choices = [self._choices(i, ahead, things[i][5], found, SWIFT * hypot(ahead[i][0] - things[i][0], ahead[i][1] - things[i][1])) for i in range(len(things))]
            for c, pick in self._share(choices):
                out.append((cost + c, [self._moved(t, found[j] if j >= 0 else None, at) for t, j in zip(things, pick)]))
        out.sort(key=lambda z: z[0])
        seen, keep = set(), []
        for c, things in out:
            key = tuple((round(t[0] / 4), round(t[1] / 4), t[5] > 0) for t in things)
            if key not in seen:
                seen.add(key)
                keep.append((c - out[0][0], things))
            if len(keep) >= WAYS or c - out[0][0] > 25:
                break
        self.ways = keep

    def rest(self, at: float) -> None:
        """整张画面都没动：看得见的都停着，没看见的还是没看见。"""
        self.at = at
        self.ways = [(c, [(t[0], t[1], 0.0, 0.0, at, 0, 0.0, 0.0) if t[5] == 0 else (*t[:5], t[5] + 1, *t[6:]) for t in things]) for c, things in self.ways]

    def regroup(self, there: list) -> None:
        """都停着的时候每一个都看得清清楚楚：剩下要记的只有“要跟的是哪一处”，别的照眼前的重新点一遍数。"""
        ways = {}
        for cost, things in self.ways:
            x, y, *_ = things[0]
            i = min(range(len(there)), key=lambda j: hypot(there[j][0] - x, there[j][1] - y))
            if hypot(there[i][0] - x, there[i][1] - y) < 0.3 * self.size:
                ways[i] = min(cost, ways.get(i, 1e9))
        if ways:
            least = min(ways.values())
            still = [(x, y, 0.0, 0.0, self.at, 0, 0.0, 0.0) for x, y, _ in there]
            self.ways = sorted(((c - least, [still[i], *still[:i], *still[i + 1:]]) for i, c in ways.items()), key=lambda z: z[0])

    def _choices(self, i: int, ahead, missed: int, found, gone: float = 0.0) -> List[Tuple[float, int]]:
        """第 i 个可能是看到的哪一个，各扣多少分；-1 是这一帧没看见它。"""
        px, py = ahead[i]
        loose, out = (BEND * self.size + gone) * (1 + GROW * min(missed, 8)), []      # 跑得越快，一帧里差得越远
        for j, (x, y, v) in enumerate(found):
            e = hypot(x - px, y - py)
            if e < (REACH * self.size + gone) * (1 + 0.15 * min(missed, 8)):
                out.append(((e / loose) ** 2 + 1.5 * (1 - v), j))
        hid = any(k != i and abs(q[0] - px) < 0.9 * self.w and abs(q[1] - py) < 0.9 * self.h for k, q in enumerate(ahead))
        out.append((HID if hid else BARE, -1))      # 旁边有个一样的挡着，看不见才说得过去
        return sorted(out)[:4]

    @staticmethod
    def _share(choices) -> List[Tuple[float, List[int]]]:
        """最顺的几种分法，一处只能分给一个。先分没得挑的，剩下几个真挨着的才有得试，所以很快。"""
        order = sorted(range(len(choices)), key=lambda i: choices[i][0][0] - (choices[i][1][0] if len(choices[i]) > 1 else 99))
        rest = [0.0] * (len(order) + 1)
        for k in range(len(order) - 1, -1, -1):
            rest[k] = rest[k + 1] + choices[order[k]][0][0]
        best, done, pick, tries = [1e9], [], [-1] * len(order), [0]

        def go(k: int, cost: float, used: frozenset) -> None:
            tries[0] += 1
            if cost + rest[k] > best[0] + 6 or tries[0] > 1500:
                return
            if k == len(order):
                best[0] = min(best[0], cost)
                done.append((cost, list(pick)))
                return
            for c, j in choices[order[k]]:
                if j < 0 or j not in used:
                    pick[order[k]] = j
                    go(k + 1, cost + c, used | {j} if j >= 0 else used)
        go(0, 0.0, frozenset())
        return sorted(done)[:5]

    @staticmethod
    def _moved(t, hit, at: float):
        if hit is None:
            return (*t[:5], t[5] + 1, *t[6:])
        d = at - t[4]
        vx, vy = (hit[0] - t[0]) / d, (hit[1] - t[1]) / d
        ax, ay = ((vx - t[2]) / d, (vy - t[3]) / d) if t[5] == 0 and d < 0.12 else (0.0, 0.0)
        return hit[0], hit[1], vx, vy, at, 0, ax, ay

    @property
    def home(self):
        return self.ways[0][1][0]


class Follower:
    """feed() 一帧一帧地喂；spot 是它现在在哪，moving 是还在不在动，lost 是跟丢了没有，sure 是有多大把握（0 到 1）。"""

    def __init__(self, gray: np.ndarray, x: int, y: int, at: float):
        self.at = self.moved_at = at
        x, y, box = nearest(gray, x, y)
        self.point, self.travelled, self.left_at = (x, y), False, 0.0
        self._take(gray, at, box)

    def _take(self, gray: np.ndarray, at: float, box: Tuple[int, int, int, int]) -> None:
        l, t, r, b = self.box = box
        self.look = _Look(gray, box)
        self.look.settle(gray)
        self.home = ((l + r) / 2, (t + b) / 2)
        self.crowd = _Crowd(self.look.places(gray), self.home, (self.look.w, self.look.h), at)
        self._last, self._was = gray, gray[t:b, l:r].astype(np.int16)
        self._first, self._calm = self._was, 0
        self._found, self._same = [], 0

    @property
    def spot(self) -> Tuple[int, int]:
        x, y, vx, vy, t = self.crowd.home[:5]
        d = min(self.at - t, 0.25)
        return round(x + vx * d), round(y + vy * d)

    @property
    def moving(self) -> bool:
        return self.at - self.moved_at < STILL_S

    @property
    def lost(self) -> bool:
        return self.crowd.home[5] > GAP

    @property
    def sure(self) -> float:
        """最顺的那种，跟“它其实在别处”的分法里最顺的一种差多少。"""
        (_, best), x, y = self.crowd.ways[0], *self.crowd.home[:2]
        other = [c for c, things in self.crowd.ways if hypot(things[0][0] - x, things[0][1] - y) > 0.5 * self.look.w]
        return 1.0 if not other else 1.0 - 0.5 * exp(-min(other))

    def feed(self, gray: np.ndarray, at: float) -> None:
        if gray.shape != self.look.shape or at <= self.at:
            return
        before, self.at = self.spot, at
        if float((np.abs(gray[::2, ::2].astype(np.int16) - self._last[::2, ::2]) > 10).mean()) < 2e-4:
            self.crowd.rest(at)      # 画面没动，省着点
            self._settled(self._found)
            if not self.travelled:
                self._covered(gray, at)
            return
        self._last = gray
        found = self.look.places(gray)
        self.crowd.step(found, at)
        self._settled(found)
        x, y = self.spot
        if hypot(x - before[0], y - before[1]) > max(1.0, 0.03 * self.crowd.size):
            self.moved_at = at
        if not self.travelled and self._covered(gray, at):
            return
        if not self.travelled and hypot(x - self.home[0], y - self.home[1]) > 0.8 * self.look.w:
            self.left_at = at
        self.travelled = self.travelled or hypot(x - self.home[0], y - self.home[1]) > 0.8 * self.look.w
        if self.travelled and len(self.crowd.ways[0][1]) == 1 and self.crowd.home[5] == 0 and found and found[0][2] < 0.88:
            self._refresh(gray)

    def _settled(self, found: list) -> None:
        there, was = alike(found), alike(self._found)
        old, self._found = self._found, found
        still = len(old) == len(found) and all(any(abs(a[0] - b[0]) < 1.5 and abs(a[1] - b[1]) < 1.5 for b in old) for a in found)      # 有一个还在动就不算：大小变了、不太像了的也是它们一伙的
        same = still and len(there) == len(was) > 0 and all(any(abs(a[0] - b[0]) < 1.5 and abs(a[1] - b[1]) < 1.5 for b in was) for a in there)
        self._same = self._same + 1 if same else 0
        if self._same == (2 if len(there) >= len(self.crowd.ways[0][1]) else 9):      # 少了几个：可能正叠在一起，多等等
            self.crowd.regroup(there)

    def _refresh(self, gray: np.ndarray) -> None:
        """就它一个、没有长得一样的：样子慢慢变了（转身、变大）就换成现在的样子接着跟。"""
        l, t = round(self.crowd.home[0] - self.look.w / 2), round(self.crowd.home[1] - self.look.h / 2)
        if l >= 0 and t >= 0 and l + self.look.w <= gray.shape[1] and t + self.look.h <= gray.shape[0]:
            self.look = _Look(gray, (l, t, l + self.look.w, t + self.look.h))

    def _covered(self, gray: np.ndarray, at: float) -> bool:
        """还没挪过窝就看不见它了，那一处停着个别的东西（球被扣进杯子里、牌翻过去了）：改跟那个。

        那儿空了不算：是它自己走了，接着找它。"""
        l, t, r, b = self.box
        now = gray[t:b, l:r].astype(np.int16)
        self._calm = self._calm + 1 if float((np.abs(now - self._was) > 14).mean()) < 0.03 else 0
        self._was = now
        if self._calm < 2 or self.crowd.home[5] < 2 or float((np.abs(now - self._first) > 25).mean()) < 0.06:
            return False
        box = outline(gray, *self.point, sure=True)
        if box is None:
            return False
        self._take(gray, at, box)
        self.moved_at = at
        return True


class Gaze:
    """盯着看的时候一直开着：一秒看三十来次，留最近几秒。模型指的是它看到的那张画面里的东西，
    等它说出来已经过了一两秒，所以从那一刻起把留着的画面补看一遍，再接着跟。"""

    def __init__(self, glimpse: Callable[[], Tuple[np.ndarray, int]], clock: Callable[[], float] = time.monotonic):
        self._glimpse, self.clock = glimpse, clock
        self._frames: "deque[Tuple[float, np.ndarray]]" = deque()
        self._new, self._stop = threading.Condition(), threading.Event()
        self._who: Optional[Follower] = None
        self._ask: Optional[Tuple[int, int, float]] = None
        self.name, self.scale, self.seen = "", 1, 0
        self.missed = False      # 指的那儿是空的
        self.told: Optional[Tuple[int, int]] = None      # 刚告诉模型它在哪
        self.busy_s, self.dead = 0.0, False

    def start(self) -> "Gaze":
        for f in (self._look, self._chase):
            threading.Thread(target=f, name="gaze", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._new:
            self._frames.clear()
            self._new.notify_all()

    def _look(self) -> None:
        bad, last = 0, None
        while not self._stop.is_set() and bad < 5:
            t0, cpu = time.perf_counter(), time.thread_time()
            try:
                at = self.clock()
                gray, self.scale = self._glimpse()
                bad = 0
            except Exception:  # noqa: BLE001 截不到就歇一下，几回都不行就算了
                bad += 1
                time.sleep(0.1)
                continue
            with self._new:
                if last is None or gray.shape != last.shape or (gray != last).any() or self._who is not None or self._ask is not None:
                    self._frames.append((at, gray))
                    self._new.notify_all()
                while self._frames and at - self._frames[0][0] > KEEP_S and len(self._frames) > 1:
                    self._frames.popleft()
            last, self.seen = gray, self.seen + 1
            self.busy_s += time.thread_time() - cpu
            self._stop.wait(max(0.002, EVERY_S - (time.perf_counter() - t0)))
        self.dead = True      # 看不了屏幕：不能让人干等着
        self.drop()

    def point(self, x: int, y: int, at: float, name: str = "") -> bool:
        """跟住 at 那一刻在 (x, y)（屏幕像素）的东西。正跟着、它已经走开了，就不换，免得中途指错；指的是它走开以前的样子才换（刚才看走眼了，改过来）。"""
        who = self._who
        if self.dead or who is not None and who.travelled and not who.lost and at >= who.left_at - 0.3 and (who.moving or self._same(x, y)):
            return False
        with self._new:
            self._ask, self._who, self.name, self.missed = (x, y, at), None, name, False
            self._new.notify_all()
        return True

    def _same(self, x: int, y: int) -> bool:
        """指的就是正跟着的那个（它现在的位置，或者刚告诉模型的位置）：不用从头再认一遍。"""
        w, h = self.size()
        now = self.where()
        return any(p is not None and abs(p[0] - x) < 0.8 * w and abs(p[1] - y) < 0.8 * h for p in (now, self.told))

    def drop(self) -> None:
        self.told = None
        with self._new:
            self._ask = self._who = None

    def _chase(self) -> None:
        who: Optional[Follower] = None
        done = 0.0
        while not self._stop.is_set():
            with self._new:
                if self._ask is not None:
                    x, y, at = self._ask
                    old = [f for f in self._frames if f[0] <= at] or list(self._frames)[:1]
                    if old:
                        self._ask, done = None, old[-1][0]
                        frame, who = old[-1], None
                    else:
                        self._new.wait(0.1)
                        continue
                elif self._who is None:
                    who = None
                    self._new.wait(0.1)
                    continue
                else:
                    todo = next((f for f in self._frames if f[0] > done), None)
                    if todo is None:
                        self._new.wait(0.1)
                        continue
                    frame, done = todo, todo[0]
            cpu = time.thread_time()
            if who is None:
                k = self.scale
                who = Follower(frame[1], min(max(x // k, 0), frame[1].shape[1] - 1), min(max(y // k, 0), frame[1].shape[0] - 1), frame[0])
                nothing = float(who.look.patch.std()) < 2.5      # 方圆左近什么都没有：盯着一片空白没用，让它重新指
                with self._new:
                    if self._ask is None:
                        self._who, self.missed = None if nothing else who, nothing
            else:
                who.feed(frame[1], frame[0])
            self.behind = self.clock() - done
            self.busy_s += time.thread_time() - cpu

    behind = 0.0

    @property
    def on(self) -> bool:
        """正跟着一个，或者刚指了还没看到。"""
        return self._ask is not None or self._who is not None

    @property
    def busy(self) -> bool:
        """还在动，或者还没补看完：这时候问模型也是白问。"""
        who = self._who
        return self._ask is not None or who is not None and not who.lost and (who.moving or self.behind > 0.4)

    @property
    def started(self) -> bool:
        who = self._who
        return who is not None and who.travelled

    def size(self) -> Tuple[int, int]:
        """它多大，屏幕像素。"""
        who = self._who
        return (0, 0) if who is None else (who.look.w * self.scale, who.look.h * self.scale)

    def where(self) -> Optional[Tuple[int, int, float, bool]]:
        """(x, y, 把握, 跟丢了没有)，屏幕像素。"""
        who = self._who
        if who is None:
            return None
        (x, y), k = who.spot, self.scale
        return x * k + k // 2, y * k + k // 2, who.sure, who.lost


__all__ = ["Follower", "Gaze", "nearest", "outline"]
