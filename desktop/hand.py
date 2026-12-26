"""手眼：动手前、动手时，在本机把模型指的那个东西重新认一遍。

模型看一眼要一两秒，它指的是那一刻画面里的位置。等它说出来，页面滚了一截、冒出一条横幅把东西挤下去、窗口挪了，
东西就不在那儿了。回去再问又是一两秒，而东西长什么样、旁边写着什么，手上那张画面里都有，本机几十毫秒就找得到。

绝不点错比快重要：光长得一样不算，它旁边的字也得跟着挪到同样的地方；有两处都说得通、旁边的字没了、整页换了，都不猜，交回去重新看。"""
from __future__ import annotations

from typing import List, NamedTuple, Optional, Sequence, Tuple

import numpy as np

from .follow import _size
from .watch import same_place

TW, TH = 40, 20          # 比画面时一格多大
COLS, ROWS = 24, 20      # 看它周围多大一片：左右各 12 格，上下各 10 格
SIZES = ((24, 14), (46, 24), (80, 40), (140, 60), (220, 90))      # 认它用多大一块：从小到大，有得认就不再放大
SAME = 28                # 差这么多才算这个点变了
PEAKS = 28               # 最多核对几处长得像的
NEAR = 150.0             # 同一排的字，离它这么远分量减一半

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
        flat = np.median(self.pic.reshape(rows, TH, cols, TW), axis=(1, 3)).repeat(TH, 0).repeat(TW, 1)
        self.ink = np.maximum(_tiles(np.abs(self.pic - flat) > SAME), 1)
        self.weight = np.broadcast_to(1 / (1 + np.abs(x + TW / 2 - mid) / NEAR), (rows, cols))

    def fits(self, green: np.ndarray, dx: int, dy: int, skip: Sequence[Box] = ()) -> Tuple[np.ndarray, np.ndarray]:
        """(挪了 (dx, dy) 以后还是原样的格, 看得清却不一样的格)。skip：现在被自己手上的东西挡着的地方，不算数。"""
        l, t = self.l + dx, self.t + dy
        b, real = _cut(green, l, t, self.cols * TW, self.rows * TH)
        clear = self.tells & _real(real, self.rows, self.cols)
        x, y = np.arange(self.cols) * TW + l, np.arange(self.rows) * TH + t
        for s in skip:
            clear &= ~(((y + TH > s[1]) & (y < s[3]))[:, None] & ((x + TW > s[0]) & (x < s[2]))[None])
        fit = _tiles(np.abs(self.pic - b) > SAME) <= 0.3 * self.ink + 2
        return fit & clear, clear & ~fit


class Mark:
    """记住要动的那个东西：它自己的样子、它周围有什么。之后给一张新画面，说它现在在哪。"""

    def __init__(self, seen: np.ndarray, x: int, y: int):
        self.seen, self.green, self.x, self.y = seen, seen[..., 1], int(x), int(y)
        self.dx = self.dy = 0      # 上次看它挪了多少
        H, W = self.green.shape
        self._near: Optional[_Area] = None
        self._far: Optional[_Area] = None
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
        if now.shape[:2] != self.seen.shape[:2]:
            return Seen(self.x, self.y, "page")
        green = now[..., 1]
        l, t, r, b = self.core
        if any(l + self.dx < s[2] and r + self.dx > s[0] and t + self.dy < s[3] and b + self.dy > s[1] for s in skip):
            return Seen(self.x + self.dx, self.y + self.dy, "busy")
        for dx, dy in dict.fromkeys(((self.dx, self.dy), (0, 0))):      # 多半还在上次看见的地方
            if same_place(self.seen, now, self.x, self.y) if (dx, dy) == (0, 0) else self._own(green, dx, dy):
                fit, off = self.near.fits(green, dx, dy, skip)
                w = self.near.weight
                if off.sum() < 2 or w[off].sum() < 0.35 * (w[off].sum() + w[fit].sum()):
                    if (dx, dy) == (0, 0) and self._new_page(green, before, skip, 0.5 if turns else 0.75):
                        return Seen(self.x, self.y, "page")
                    return self._at(dx, dy)
        got = self._search(now, skip)
        return Seen(self.x, self.y, got) if isinstance(got, str) else self._at(*got)

    def _at(self, dx: int, dy: int) -> Seen:
        self.dx, self.dy = dx, dy
        return Seen(self.x + dx, self.y + dy, "moved" if dx or dy else "same")

    def _new_page(self, green, before, skip, most: float) -> bool:
        """东西还在老地方，可周围大半都换了。"""
        fit, off = self.far.fits(green, 0, 0, skip)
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
        spots = {(0, 0)} if same_place(self.seen, now, self.x, self.y) else set()
        for ((x0, y0, *_), *_), found in zip(boxes, got):
            for x, y, _ in found:
                d = self._fine(green, (x - x0 // k) * k, (y - y0 // k) * k, k)
                if abs(d[0]) + abs(d[1]) >= 2 and self._own(green, *d):
                    spots.add(d)
        if not spots:
            return "gone"
        spots = sorted(spots)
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
        if len(spots) > 1 or len(places(was, [(was[t // k:b // k, l // k:r // k], 0.8, 2)])[0]) > 1:
            return "twins"
        return spots[0]


__all__ = ["Mark", "Seen", "places", "small"]
