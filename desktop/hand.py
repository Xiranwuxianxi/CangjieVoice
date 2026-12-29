"""手眼：动手前、动手时，在本机把模型指的那个东西重新认一遍。

模型看一眼要一两秒，它指的是那一刻画面里的位置。等它说出来，页面滚了一截、冒出一条横幅把东西挤下去、窗口挪了，
东西就不在那儿了。回去再问又是一两秒，而东西长什么样、旁边写着什么，手上那张画面里都有，本机几十毫秒就找得到。

绝不点错比快重要：光长得一样不算，它旁边的字也得跟着挪到同样的地方；有两处都说得通、旁边的字没了、整页换了，都不猜，交回去重新看。"""
from __future__ import annotations

import threading
import time
from typing import Callable, Iterator, List, NamedTuple, Optional, Sequence, Tuple

import numpy as np

from .follow import _size
from .watch import same_place

TW, TH = 40, 20          # 比画面时一格多大
COLS, ROWS = 24, 20      # 看它周围多大一片：左右各 12 格，上下各 10 格
SIZES = ((24, 14), (46, 24), (80, 40), (140, 60), (220, 90))      # 认它用多大一块：从小到大，有得认就不再放大
SAME = 28                # 差这么多才算这个点变了
PEAKS = 28               # 最多核对几处长得像的
NEAR = 150.0             # 同一排的字，离它这么远分量减一半
FRESH_S = 0.06           # 点下去之前，最后看的那一眼不能比这更旧
SETTLE_S = 0.6           # 到了还在挪，最多等它停这么久；电脑慢的，按看一眼实际要多久放宽
MOST_WAIT_S = 6.0        # 再慢也不等更久：截图卡死了

Box = Tuple[int, int, int, int]


class Seen(NamedTuple):
    """现在该点哪儿。how：same 没动 / moved 挪到了新地方 / gone 没了或被挡住 / twins 有两处一样 / page 换了页 / busy 正被自己手上的东西挡着，看不清"""
    x: int
    y: int
    how: str

    @property
    def ok(self) -> bool:
        return self.how in ("same", "moved")


def _cut(img: np.ndarray, l: int, t: int, w: int, h: int) -> Tuple[np.ndarray, Box]:
    """从 (l, t) 剪 w×h；伸到外面的补 0，另外说明哪一段是真的。"""
    H, W = img.shape[:2]
    a, b, c, d = max(0, l), max(0, t), min(W, l + w), min(H, t + h)
    out = np.zeros((h, w), np.int16)
    if c > a and d > b:
        out[b - t:d - t, a - l:c - l] = img[b:d, a:c]
    return out, (a - l, b - t, c - l, d - t)


def _tiles(m: np.ndarray) -> np.ndarray:
    h, w = m.shape
    return m.reshape(h // TH, TH, w // TW, TW).sum(axis=(1, 3), dtype=np.int32)


def _real(box: Box, rows: int, cols: int) -> np.ndarray:
    """哪些格整个在屏幕里。"""
    x, y = np.arange(cols) * TW, np.arange(rows) * TH
    return ((y >= box[1]) & (y + TH <= box[3]))[:, None] & ((x >= box[0]) & (x + TW <= box[2]))[None]


def _flat(a: np.ndarray) -> np.ndarray:
    """每格的底色（隔点取，快）。"""
    h, w = a.shape
    some = a[2::4, 2::5].reshape(h // TH, TH // 4, w // TW, TW // 5)
    return np.median(some.transpose(0, 2, 1, 3).reshape(h // TH, w // TW, -1), axis=2).astype(np.int16)


def _telling(a: np.ndarray) -> np.ndarray:
    """哪些格里有认得出来的东西（字、图标）。一条横线、一道边框到处都一样，不算。"""
    side = np.zeros(a.shape, bool)
    side[:, 1:] = np.abs(a[:, 1:] - a[:, :-1]) > SAME
    down = np.zeros(a.shape, bool)
    down[1:] = np.abs(a[1:] - a[:-1]) > SAME
    return (_tiles(side) >= 8) & (_tiles(down) >= 8)


def small(green: np.ndarray) -> Tuple[np.ndarray, int]:
    """缩到宽九百来个点（至少缩一半），一格一格地平均：找的时候先粗看一遍。(缩小的图, 缩了几倍)"""
    k = max(2, round(green.shape[1] / 960))
    h, w = green.shape[0] // k, green.shape[1] // k
    s = np.zeros((h, w), np.uint32 if k > 16 else np.uint16)
    for i in range(k):
        for j in range(k):
            s += green[i:h * k:k, j:w * k:k]
    return s.astype(np.float32) / (k * k), k


def places(img: np.ndarray, patches: Sequence[Tuple[np.ndarray, float, int]]) -> List[List[Tuple[int, int, float]]]:
    """每块 (样子, 至少多像, 最多几处) 在 img 里跟哪些地方像：[(左, 上, 多像)]，最像的在前。一整屏（缩一半以后）十几毫秒。"""
    full = tuple(_size(img.shape[k] + max(p.shape[k] for p, *_ in patches)) for k in (0, 1))
    spectrum, sums, got = np.fft.rfft2(img, full), [], []
    for a in (img, img * img):
        c = np.zeros((img.shape[0] + 1, img.shape[1] + 1))
        np.cumsum(np.cumsum(a, axis=0, dtype=np.float64), axis=1, out=c[1:, 1:])
        sums.append(c)
    for patch, floor, most in patches:
        out: List[Tuple[int, int, float]] = []
        got.append(out)
        h, w = patch.shape
        H, W = img.shape[0] - h + 1, img.shape[1] - w + 1
        z = patch - patch.mean()
        norm = float(np.sqrt((z * z).sum()))
        if H < 1 or W < 1 or norm < 1:
            continue
        top = np.fft.irfft2(spectrum * np.conj(np.fft.rfft2(z.astype(np.float32), full)), full)[:H, :W]
        one, two = (c[h:, w:] - c[:-h, w:] - c[h:, :-w] + c[:-h, :-w] for c in sums)
        var = np.maximum(two - one * one / (h * w), 1.0)
        m = top / (np.sqrt(var) * norm)
        m[var < 0.25 * norm * norm] = -1      # 一片空白除出来的分是虚的
        gy, gx = max(2, h // 3), max(2, w // 3)
        while len(out) < most:
            y, x = divmod(int(m.argmax()), W)
            if m[y, x] < floor:
                break
            out.append((x, y, float(m[y, x])))
            m[max(0, y - gy):y + gy + 1, max(0, x - gx):x + gx + 1] = -1
    return got


class _Area:
    """它周围的一片，切成一格一格：哪些格认得出来、离它多远。"""

    def __init__(self, green: np.ndarray, core: Box, l: int, t: int, cols: int, rows: int, mid: int):
        self.l, self.t, self.cols, self.rows = l, t, cols, rows
        self.pic, real = _cut(green, l, t, cols * TW, rows * TH)
        x, y = np.arange(cols) * TW + l, np.arange(rows) * TH + t
        own = ((y + TH > core[1]) & (y < core[3]))[:, None] & ((x + TW > core[0]) & (x < core[2]))[None]
        self.tells = _telling(self.pic) & _real(real, rows, cols) & ~own
        self.flat = _flat(self.pic)
        self.text = self.pic - self.flat.repeat(TH, 0).repeat(TW, 1)
        self.ink = np.maximum(_tiles(np.abs(self.text) > SAME), 1)
        self.give = np.maximum(SAME, np.abs(self.text) * 3 // 8)      # 底色深了，字和底的反差会小一点
        self.weight = np.broadcast_to(1 / (1 + np.abs(x + TW / 2 - mid) / NEAR), (rows, cols))

    def fits(self, green: np.ndarray, dx: int, dy: int, skip: Sequence[Box] = ()) -> Tuple[np.ndarray, np.ndarray]:
        """(挪了 (dx, dy) 以后还是原样的格, 看得清却不一样的格)。skip：现在被自己手上的东西挡着的地方，不算数。"""
        l, t = self.l + dx, self.t + dy
        b, real = _cut(green, l, t, self.cols * TW, self.rows * TH)
        clear = self.tells & _real(real, self.rows, self.cols)
        x, y = np.arange(self.cols) * TW + l, np.arange(self.rows) * TH + t
        for s in skip:
            clear &= ~(((y + TH > s[1]) & (y < s[3]))[:, None] & ((x + TW > s[0]) & (x < s[2]))[None])
        flat = _flat(b)
        fit = _tiles(np.abs(self.text - (b - flat.repeat(TH, 0).repeat(TW, 1))) > self.give) <= 0.3 * self.ink + 2      # 各自减掉底色：选中了一行、底色变蓝，字没变就还是那一行
        return fit & clear, clear & ~fit

    def dimmed(self, green: np.ndarray) -> bool:
        """一大片一起暗了下去：弹窗把后面的整页压住了，看得见也点不到。"""
        now = _flat(_cut(green, self.l, self.t, self.cols * TW, self.rows * TH)[0])
        return float(np.mean(self.flat - now > 18)) > 0.7


class Mark:
    """记住要动的那个东西：它自己的样子、它周围有什么。之后给一张新画面，说它现在在哪。"""

    def __init__(self, seen: np.ndarray, x: int, y: int):
        self.seen, self.green, self.x, self.y = seen, seen[..., 1], int(x), int(y)
        self.dx = self.dy = 0      # 上次看它挪了多少
        self.whole = True      # 是一整片都挪了，还是就它自己挪了窝
        H, W = self.green.shape
        self._near: Optional[_Area] = None
        self._far: Optional[_Area] = None
        self._alone: Optional[bool] = None
        self.unsure = False      # 它还在，可同一排别处的字变了
        for hw, hh in SIZES:      # 认它自己用的那一块：里头要有横的也有竖的边，不然顺着一条线挪了也看不出来
            l, t, r, b = max(0, self.x - hw), max(0, self.y - hh), min(W, self.x + hw), min(H, self.y + hh)
            a = self.green[t:b, l:r].astype(np.int16)
            self.core = (l, t, r, b)
            if a.size and (np.abs(a[:, 1:] - a[:, :-1]) > SAME).sum() >= 24 and (np.abs(a[1:] - a[:-1]) > SAME).sum() >= 24:
                break

    @property
    def near(self) -> _Area:
        """跟它同一排的，整屏宽：列表里认是哪一行，全靠这个。"""
        if self._near is None:
            H, W = self.green.shape
            up = min(ROWS // 2, (self.y - self.core[1] + 6 + TH - 1) // TH)
            left = -(-self.x // TW)
            self._near = _Area(self.green, self.core, self.x - left * TW, self.y - up * TH, left - (self.x - W) // TW, 2 * up, self.x)
        return self._near

    @property
    def far(self) -> _Area:
        if self._far is None:
            self._far = _Area(self.green, self.core, self.x - COLS // 2 * TW, self.y - ROWS // 2 * TH, COLS, ROWS, self.x)
        return self._far

    def _own(self, green: np.ndarray, dx: int, dy: int) -> bool:
        """它自己是不是原样待在挪了 (dx, dy) 的地方。底色也要一样：弹窗把整页压暗了的不算。"""
        l, t, r, b = self.core
        H, W = green.shape
        if l + dx < 0 or t + dy < 0 or r + dx > W or b + dy > H:
            return False
        a, c = self.green[t:b, l:r].astype(np.int16), green[t + dy:b + dy, l + dx:r + dx].astype(np.int16)
        ma, mc = np.median(a), np.median(c)
        ink = (np.abs(a - ma) > 40) | (np.abs(c - mc) > 40)
        return abs(ma - mc) <= 14 and int((np.abs(a - c) > 40).sum()) <= 0.3 * max(1, int(ink.sum()))

    def _fine(self, green: np.ndarray, dx: int, dy: int, k: int = 2) -> Tuple[int, int]:
        """粗看差一两个点，对准。"""
        l, t, r, b = self.core
        s = max(1, int(np.ceil(((r - l) * (b - t) / 5000) ** 0.5)))
        a, best = self.green[t:b:s, l:r:s].astype(np.int16), None
        H, W = green.shape
        for ey in range(-k, k + 1):
            for ex in range(-k, k + 1):
                y, x = t + dy + ey, l + dx + ex
                if y < 0 or x < 0 or y + b - t > H or x + r - l > W:
                    continue
                v = int(np.abs(a - green[y:y + b - t:s, x:x + r - l:s]).sum())
                if best is None or v < best[0]:
                    best = v, dx + ex, dy + ey
        return (dx, dy) if best is None else best[1:]

    # -- 现在在哪
    def look(self, now: np.ndarray, skip: Sequence[Box] = (), before: Optional[np.ndarray] = None, turns: bool = False) -> Seen:
        """now：现在的画面。before：再早一点点的一张，一直在动的地方（放着的视频）靠它剔出去。
        turns：这是“下一步”那种每一页都有的按钮，页面换过了就不能再按。"""
        self.unsure = False
        if now.shape[:2] != self.seen.shape[:2]:
            return Seen(self.x, self.y, "page")
        green = now[..., 1]
        l, t, r, b = self.core
        hid = any(l + self.dx < s[2] and r + self.dx > s[0] and t + self.dy < s[3] and b + self.dy > s[1] for s in skip)
        if hid and not self.blown(green, skip):
            return Seen(self.x + self.dx, self.y + self.dy, "busy")
        for dx, dy in dict.fromkeys(((self.dx, self.dy), (0, 0))) if not hid else ():      # 多半还在上次看见的地方
            if (dx, dy) == (0, 0) and same_place(self.seen, now, self.x, self.y) or self._own(green, dx, dy):
                fit, off = self.near.fits(green, dx, dy, skip)
                w = self.near.weight
                near = off.sum() < 2 or w[off].sum() < 0.35 * (w[off].sum() + w[fit].sum())
                if near and self.far.dimmed(green):
                    return Seen(self.x, self.y, "gone")
                if near and (dx, dy) == (0, 0) and self._new_page(green, before, skip, 0.5 if turns else 0.75):
                    return Seen(self.x, self.y, "page")
                if off.sum() >= 2 and not self.alone:      # 每一行都有的按钮，同一排的字又变了：说不定这儿已经是另一行。先认行，再按远近算分：小窗挨着按钮、名字在老远，光算分会听小窗的
                    self.unsure = True
                    went = self._row_went(green, off, dx, dy, skip)
                    if went is not None:
                        self.whole = True
                        return self._at(*went) if self._own(green, *went) else Seen(self.x, self.y, "gone")
                    if off.sum() >= 4 and off.sum() > 0.7 * fit.sum() and self._rolled(green, off, skip):
                        return Seen(self.x, self.y, "gone")
                if near:
                    return self._at(dx, dy)
        got = "gone" if not hid and self.far.dimmed(green) else self._search(now, skip)
        if isinstance(got, str):
            return Seen(self.x, self.y, got)
        came, stayed = self.far.fits(green, *got, skip)[0], self.far.fits(green, 0, 0, skip)[0]
        self.whole = int((came & ~stayed).sum()) >= int((stayed & ~came).sum())
        return self._at(*got)

    def _row_went(self, green: np.ndarray, off: np.ndarray, dx: int, dy: int, skip: Sequence[Box] = ()) -> Optional[Tuple[int, int]]:
        """同一排那几个变了的字，是不是整个上下挪到别处去了：旁边压着不动的东西（小窗、固定的侧栏）时，光看近处会以为没动。没找着返回 None。"""
        n, heights = self.near, {}
        off = off & ~n.fits(green, 0, 0, skip)[0]      # 一直没动过的（固定的侧栏）说明不了这一行去了哪
        if off.sum() < 2:
            return None
        cells = sorted(zip(*np.nonzero(off)), key=lambda c: -int(n.ink[c]))[:4]
        for i, j in cells:
            x, was = n.l + j * TW + dx, n.pic[i * TH:(i + 1) * TH, j * TW:(j + 1) * TW:2]
            if x < 0 or x + TW > green.shape[1]:
                continue
            col = np.lib.stride_tricks.sliding_window_view(green[:, x:x + TW:2], TH, axis=0).astype(np.int16)      # (从哪一行起, 横, 竖)
            bad = (np.abs(col - was.T[None]) > 40).sum(axis=(1, 2))
            for y in np.flatnonzero(bad <= max(2, 0.15 * int(n.ink[i, j]))):
                d = int(y) - (n.t + i * TH)
                heights[d] = heights.get(d, 0) + 1
        best = None
        for d in sorted(heights, key=lambda d: (-heights[d], abs(d)))[:24]:
            if d and abs(d - dy) >= 2:
                came = int((n.fits(green, dx, d, skip)[0] & off).sum())
                if came >= max(2, 0.7 * int(off.sum())) and (best is None or came > best[0]):
                    best = came, d
        return None if best is None else (dx, best[1])

    def _rolled(self, green: np.ndarray, off: np.ndarray, skip: Sequence[Box] = ()) -> bool:
        """它那一排的字换了，上下别的行同一栏的字也大半换了：整张单子滚走了，它那一行已经不在屏幕上。只有它这一行变（状态、倒计时）不算。"""
        n, H = self.near, self.green.shape[0]
        cols = np.flatnonzero(off.any(axis=0))
        l, up = n.l + int(cols[0]) * TW, -(-n.t // TH)
        tall = _Area(self.green, self.core, l, n.t - up * TH, int(cols[-1] - cols[0]) + 1, up + -(-(H - n.t) // TH), self.x)
        fit, bad = tall.fits(green, 0, 0, skip)
        mine = slice(up, up + n.rows)
        fit[mine], bad[mine] = False, False
        return bool(bad.sum() >= 4 and bad.sum() > 2 * fit.sum())

    @property
    def rows(self) -> Tuple[int, int]:
        """认它要看到的那一条：从哪一行到哪一行。"""
        a, b, H = self.near, self.far, self.green.shape[0]
        return max(0, min(a.t, b.t) + self.dy), min(H, max(a.t + a.rows * TH, b.t + b.rows * TH) + self.dy)

    def blown(self, green: np.ndarray, skip: Sequence[Box] = ()) -> bool:
        """它没了，周围也大半不是原来的样子：弹窗盖住了、换了页。只是它自己变了样（亮起来等着接）不算。"""
        fit, off = self.far.fits(green, self.dx, self.dy, skip)
        return off.sum() >= 3 and off.sum() >= 0.6 * (off.sum() + fit.sum())

    def _at(self, dx: int, dy: int) -> Seen:
        self.dx, self.dy = dx, dy
        return Seen(self.x + dx, self.y + dy, "moved" if dx or dy else "same")

    def _new_page(self, green, before, skip, most: float, dx: int = 0, dy: int = 0) -> bool:
        """东西还在老地方，可周围大半都换了。"""
        fit, off = self.far.fits(green, dx, dy, skip)
        if off.sum() >= 6 and before is not None and before.shape[:2] == green.shape:
            f = self.far
            a, b = (_cut(g, f.l, f.t, COLS * TW, ROWS * TH)[0] for g in (before[..., 1], green))
            off = off & (_tiles(np.abs(a - b) > SAME) < 4)
        return off.sum() >= 6 and off.sum() > most * (off.sum() + fit.sum())

    def _search(self, now: np.ndarray, skip=()):
        """满屏找：(dx, dy)；"twins" 有两处都说得通；"gone" 没有。"""
        green, H, W = now[..., 1], *self.green.shape
        (tiny, k), (was, _) = small(green), small(self.green)
        l, t, r, b = self.core
        n = self.near
        wide = (max(0, self.x - 480), max(0, n.t), min(W, self.x + 480), min(H, n.t + n.rows * TH))
        boxes = [(self.core, 0.6, PEAKS), (wide, 0.6, 4)]      # 满屏都是一样的小图标，光靠它自己排不上号：连同一排的字一起再找一遍
        got = places(tiny, [(was[y0 // k:y1 // k, x0 // k:x1 // k], floor, most) for (x0, y0, x1, y1), floor, most in boxes])
        spots = {(0, 0)} if same_place(self.seen, now, self.x, self.y) or self._own(green, 0, 0) else set()
        for ((x0, y0, *_), *_), found in zip(boxes, got):
            for x, y, _ in found:
                d = self._fine(green, (x - x0 // k) * k, (y - y0 // k) * k, k)
                if abs(d[0]) + abs(d[1]) >= 2 and self._own(green, *d):
                    spots.add(d)
        if not spots:
            return "gone"
        spots = sorted(spots)
        if len(spots) == 1 and self.alone and not self._new_page(green, None, skip, 0.6, *spots[0]):      # 满屏就它一个长这样（名字、独一份的图标）：光凭它自己就认得准，隔壁那一栏变没变不相干
            return spots[0]
        for area, need in ((self.near, 2), (self.far, 3)):      # 先看同一排的，再看四周
            fits = [area.fits(green, *d, skip) for d in spots]
            tells = np.ones(area.tells.shape, bool)
            if len(spots) > 2:      # 每一处都有的（按钮自己的边角、一样的图标）说明不了什么
                tells = np.sum([f for f, _ in fits], axis=0) <= 0.6 * len(spots)
            tells &= area.tells
            if tells.sum() < need:
                continue
            w = area.weight * tells
            score = [(float(w[f].sum()), int(tells[f].sum()), float(w[o].sum())) for f, o in fits]
            best = max(range(len(spots)), key=lambda i: score[i])
            s, count, off = score[best]
            if count < need or off > s:      # 旁边的字一个都没跟来：换了页，或者它那一行没了
                return "gone"
            for i in range(len(spots)):
                if i != best:
                    mine, his = fits[best][0] & tells & ~fits[i][0], fits[i][0] & tells & ~fits[best][0]
                    if mine.sum() < need or w[mine].sum() < 2 * w[his].sum():
                        break      # 这一片分不出高下，看大一点
            else:
                return spots[best]
            if area is self.far:
                return "twins"
        # 周围没有认得出来的东西：满屏只有这一个才算
        return spots[0] if len(spots) == 1 and self.alone else "twins"

    @property
    def alone(self) -> bool:
        """模型看的那张画面里，长这样的只有它一个。"""
        if self._alone is None:
            (was, k), (l, t, r, b) = small(self.green), self.core
            like = places(was, [(was[t // k:b // k, l // k:r // k], 0.8, 4)])[0]
            self._alone = sum(self._own(self.green, *self._fine(self.green, x * k - l // k * k, y * k - t // k * k, k)) for x, y, _ in like) <= 1
        return self._alone


class Lookout:
    """手在路上时一直看着要去的那个地方。只在动的那一小会儿看，动完就停；看得久了自己放慢，不超过一个核的三成。"""

    due: Optional[float] = None      # 手什么时候到（eye 的钟）：最后一眼掐着这时候看完，到了不用再等

    def __init__(self, eye, mark: Mark, skip: Callable[[], Sequence[Box]] = tuple, turns: bool = False):
        self.eye, self.mark, self.skip, self.turns = eye, mark, skip, turns
        self.began, self.took = eye.clock(), getattr(eye, "took", 0.03)      # 看一眼要多久
        self.sure = 0      # 真认准了几眼
        self.at, self.frame = float("-inf"), None      # 看完的最近一张是什么时候截的
        self.spot = Seen(mark.x + mark.dx, mark.y + mark.dy, "moved" if mark.dx or mark.dy else "same")      # 最近一次认准的
        self.moved_at = float("-inf")      # 上次挪窝是哪一眼
        self.missing = 0      # 连着几眼没认出来
        self.blown = False      # 不光它没了，周围也全换了样
        self.why = ""
        self.dead = False      # 截不到屏幕了
        self.looks, self.cpu = 0, 0.0
        self._off, self._new = threading.Event(), threading.Condition()

    def __enter__(self) -> "Lookout":
        threading.Thread(target=self._loop, name="hand-look", daemon=True).start()
        return self

    def __exit__(self, *_) -> None:
        self._off.set()

    def _loop(self) -> None:
        began, bad = time.perf_counter(), 0
        while not self._off.is_set():
            if (idle := self._spare()) > 0:
                self._off.wait(idle)
                continue
            used, t0 = time.thread_time(), self.eye.clock()
            self.since = t0
            try:
                last, rows = (self.mark.dx, self.mark.dy), self.mark.rows
                at, px, part = self.eye.raw(rows)
                skip = self.skip()      # 截完才问：手还在动，截之前问的，画出来的光标已经不在那儿了
                still = self._calm == (rows, skip) and np.array_equal(px[rows[0]:rows[1]], self.frame[rows[0]:rows[1]])      # 跟刚认准的那张一个点都不差：不用再认一遍
                got = self.spot if still else self.mark.look(px, skip, turns=self.turns)
                if part and not still and got.how != "busy" and (not got.ok or self.mark.unsure or (self.mark.dx, self.mark.dy) != last):      # 只截了它那一条，看着不对劲：整屏再看
                    at, px, _ = self.eye.raw()
                    got = self.mark.look(px, self.skip(), turns=self.turns)
                blown = not got.ok and got.how != "busy" and self.mark.blown(px[..., 1], self.skip())
            except Exception:  # noqa: BLE001 —— 一张没截到再截；老截不到就算了，照原来的路走
                bad += 1
                if bad >= 3:
                    with self._new:
                        self.dead = True
                        self._new.notify_all()
                    return
                continue
            bad = 0
            used, self.took = time.thread_time() - used, self.eye.clock() - t0
            self.cpu += used
            with self._new:
                self.at, self.frame, self.looks, self.since, self.still = at, px, self.looks + 1, None, still
                self._calm = (self.mark.rows, skip) if got.ok and not self.mark.unsure and self.mark.rows == rows else None
                if got.ok:
                    self.sure += 1
                    if got[:2] != self.spot[:2]:
                        self.moved_at = at
                    self.spot, self.missing, self.blown = got, 0, False
                elif got.how != "busy":
                    self.missing, self.blown, self.why = self.missing + 1, blown, got.how
                self._new.notify_all()
            self._off.wait(0.003 if time.perf_counter() - began < 0.4 else max(0.003, used * 2.4))

    still = False      # 最近这一眼跟上一眼一个点都不差
    since: Optional[float] = None      # 正看着的这一眼是什么时候开始的；歇着是 None
    _calm = None      # 上一眼认准了、没有一点拿不准：(看的是哪几行, 被自己挡着哪儿)

    def _spare(self) -> float:
        """手还在路上，这会儿看早了：看完手还没到，到了又嫌旧，得再等一眼。返回先歇多久。"""
        if self.due is None:
            return 0.0
        now, last = self.eye.clock(), self.due - min(self.took, FRESH_S - 0.01)
        return last - now if now < last < now + self.took else 0.0

    @property
    def pace(self) -> float:
        """看一眼要多久；正看着的这一眼已经更久了，就按这一眼算。"""
        return max(self.took, self.eye.clock() - self.since if self.since is not None else 0.0)

    def after(self, at: float, most_s: float = 1.0) -> bool:
        """等到看完一张 at 以后截的。"""
        with self._new:
            return self._new.wait_for(lambda: self.at >= at or self.dead, most_s) and not self.dead

    def target(self) -> Optional[Tuple[int, int]]:
        """给光标问路用：现在往哪走；没了是 None。"""
        return None if self.missing >= 2 else self.spot[:2]

    def settle(self, most_s: float = SETTLE_S) -> Optional[Seen]:
        """手到了，要点了：得是刚看过的、站住了的（又看了一眼还在那儿）。没了、一直停不下来、慢得看不完是 None。"""
        old = FRESH_S if self.due is None else min(FRESH_S, self.took + 0.015)      # 掐着到的时候看的：截得快就要更新的一眼，几乎不多等
        began, more = self.eye.clock(), 0
        need = began - old
        while True:
            seen = self.after(need, 0.1)
            if self.dead:      # 截不到了：照最后认准的位置；最后一眼说它没了的，不点
                return None if self.missing else self.spot
            if self.missing >= 2:
                return None
            if seen and not self.missing and self.at > self.moved_at:
                if self.eye.clock() - self.at < FRESH_S + 0.03 or self.still or more >= 3:
                    return self.spot
                more += 1      # 认得太慢，认完这张已经旧了：再截一张，一个点没变就算数，不用再认
            if self.eye.clock() - began > min(MOST_WAIT_S, max(most_s, 12 * self.pace)):
                self.why = self.why if self.missing else "moving" if seen else "slow"
                return None
            if seen:
                need = self.at + 1e-6


class Steer:
    """拖着东西往那边走，路上一直看着要放的那个地方：它跟着整页挪了就改道；被弹窗盖住、换了页就退回起点放下，不松在别的东西上。"""

    def __init__(self, eye, mark: Mark, start: Tuple[int, int], shout: Callable[[], bool] = lambda: False):
        self.eye, self.mark, self.start, self.shout = eye, mark, start, shout      # shout：他是不是喊停了
        self.hand = start
        self.stopped = ""      # 为什么停手
        self.rested = 0.0      # 到了以后已经停了多久
        self.shift = (mark.dx, mark.dy)      # 走之前已经挪过的

    def _mine(self) -> List[Box]:
        """自己手上拖着的东西挡着的那一小片。"""
        x, y = self.hand
        return [(int(x) - 70, int(y) - 50, int(x) + 70, int(y) + 50)]

    def _off(self, out: Lookout) -> Tuple[int, int]:
        """要放的地方又挪了多少。只它自己让开了（排序的列表给手上这个腾位置）不追，整片都挪了才算。"""
        x, y, how = out.spot
        dx, dy = x - self.mark.x - self.shift[0], y - self.mark.y - self.shift[1]
        return (dx, dy) if (dx or dy) and self.mark.whole else (0, 0)

    def along(self, cmd, pts) -> Iterator[Tuple[int, int]]:
        pts, last = list(pts), (0, 0)
        with Lookout(self.eye, self.mark, self._mine) as out:
            for i, (x, y) in enumerate(pts, 1):
                if out.missing >= 2 and out.blown:
                    break
                if self.shout():
                    self.stopped = "stop"
                    break
                last = self._off(out)
                self.hand = (round(x + last[0] * i / len(pts)), round(y + last[1] * i / len(pts)))
                yield self.hand
            began = need = self.eye.clock()
            sure = bool(self.stopped)
            while not sure and not (out.missing >= 2 and out.blown):      # 到了：到了以后真看清一眼、站住了才松手，还在挪就跟着
                if self.eye.clock() - began > min(MOST_WAIT_S, max(2 * SETTLE_S, 12 * out.pace)):
                    self.stopped = "moving" if out.at > began else "blind"
                    break
                if self.shout():
                    self.stopped = "stop"
                    break
                if not out.after(need, 0.1):      # 这一眼还没看完：接着等，不当成没动
                    if out.dead:
                        self.stopped = "blind"
                        break
                    continue
                need = out.at + 1e-6
                if out.missing and out.blown:
                    continue
                if (went := self._off(out)) == last:
                    sure = out.at > out.moved_at
                    continue
                last, x, y = went, *pts[-1]
                self.hand = (round(x + went[0]), round(y + went[1]))
                yield self.hand
                need = self.eye.clock()
            if not self.stopped and out.missing >= 2 and out.blown:
                self.stopped = out.why or "gone"
            self.rested = self.eye.clock() - began
        if self.stopped:
            (x, y), (sx, sy) = self.hand, self.start
            self.rested = 0.0
            for k in range(1, 7):
                self.hand = (round(x + (sx - x) * k / 6), round(y + (sy - y) * k / 6))
                yield self.hand
        cmd.x2, cmd.y2 = self.hand


__all__ = ["Lookout", "Mark", "Seen", "Steer", "places", "small"]
