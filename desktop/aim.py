"""点得准，点不动就换办法。

点之前：看图模型给的坐标常偏几个到几十个像素，用目标上的字（控件清单 → 文字识别 → 旁边最近的图标）找准真正的位置。
点之后：比较点的那一块变没变、字变没变。没反应的位置记下来，这次和下一句话都不会再点它，并告诉规划器还有哪些办法、同样的字别处还有没有。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

from . import ocr

SAME_PX = 14          # 离得这么近算同一个地方
DEAD_TTL_S = 180.0
WAYS = (
    "鼠标 move 到它上面停一下，看有没有弹出面板；或者先 scroll 让它到屏幕中间再点；上面有东西挡着就先关掉",
    "换个入口：右键菜单、顶上的菜单栏、快捷键、点进详情页或主页里同名的按钮、直接 open 对应的网址",
    "看截图找原因：是不是要先登录、先选中东西、先勾选同意、它是灰的不能点。缺什么先补上；要用户自己来的就直说缺什么",
)


@dataclass
class _Dead:
    x: int
    y: int
    title: str
    patch: np.ndarray
    at: float
    label: str


def _patch(px: np.ndarray, x: int, y: int, r: int = 24) -> np.ndarray:
    return px[max(0, y - r):y + r, max(0, x - r):x + r, :3].astype(np.int16)


def _inward(box, x: int, y: int) -> Tuple[int, int]:
    """离边太近（不到四分之一）的那个方向挪到正中：边上常有一圈点不动的空隙，长条的东西不横着乱跑。"""
    l, t, w, h = box
    nx = x if l + w / 4 <= x <= l + w * 3 / 4 else l + w // 2 if w <= 400 else x
    ny = y if t + h / 4 <= y <= t + h * 3 / 4 else t + h // 2
    return nx, ny


class Aimer:
    def __init__(self, clock=time.monotonic):
        self.reader: Optional[ocr.ScreenReader] = None     # 没接上时只用控件清单和图标
        self.clock = clock
        self.dead: List[_Dead] = []
        self._shot: Optional[tuple] = None
        self.on_it = False        # 上一次 aim 的点本来就落在一个单独的图标上
        self.sure = True          # 上一次 aim 有没有凭据（控件名、屏幕上的字）；没有就是全凭模型看图

    @staticmethod
    def _pixels(frame) -> Optional[np.ndarray]:
        px = getattr(frame, "pixels", None)
        return px if px is not None and px.ndim == 3 and px.shape[:2] == (frame.height, frame.width) else None

    def is_dead(self, frame, x: int, y: int) -> Optional[_Dead]:
        """这里点过、没反应，而且样子没变。"""
        px, now = self._pixels(frame), self.clock()
        self.dead = [d for d in self.dead if now - d.at < DEAD_TTL_S]
        for d in self.dead:
            if abs(d.x - x) <= SAME_PX and abs(d.y - y) <= SAME_PX and d.title == (frame.window_title or ""):
                p = None if px is None else _patch(px, d.x, d.y)
                if p is None or p.shape != d.patch.shape or float(np.mean(np.abs(p - d.patch))) < 6:
                    return d
        return None

    def aim(self, frame, elements, x: int, y: int, label: str) -> Tuple[int, int]:
        """真正该点的位置；不用挪就原样返回。"""
        self.sure, self.on_it = True, False
        px, name = self._pixels(frame), ocr._norm(ocr._KIND.sub("", (label or "").strip()))
        hit = elements.hit(x, y)
        if px is None or (hit is not None and hit.is_input) or (label or "").rstrip().endswith("框"):
            return x, y
        if hit is not None and len(name) >= 2 and name in ocr._norm(hit.name) and hit.bounds[3] <= 120:
            return _inward(hit.bounds, x, y)           # 已经点在它身上；擦着边的往里挪
        near = []
        for e in elements:
            n = ocr._norm(e.name)
            if len(name) >= 2 and name in n and len(n) <= len(name) + 8 and not e.where:
                l, t, w, h = e.bounds
                dx, dy = ocr._gap((x, y), (l, t, l + w, t + h))
                if dx <= 80 and dy <= 60:
                    near.append((dx + dy, e.center))
        if near:
            return min(near)[1]
        if self.reader is not None and len(name) >= 2:
            box = (x - 300, y - 150, x + 300, y + 150)
            for scale in (1, 2):
                lines = self.reader.read(px, box, scale)
                if lines and ocr.matches(lines, label):
                    return ocr.locate(px, lines, label, x, y) or (x, y)
        self.sure = False
        if hit is not None and max(hit.bounds[2:]) <= 120:      # 没写字的小按钮，系统知道它的准确位置
            return hit.center
        near = ocr.on_icon(px, x, y)
        self.on_it = near is not None
        near = near or ocr.off_target(px, x, y)
        if near is None and hit is None and self.reader is not None and len(name) >= 4 and not name.isascii() and ocr._blank(px, x, y):
            # 点在一片空白上，附近也没有这几个字：坐标整个飘了。整屏只有一处写着它，就是那儿
            at = {b for b, _ in ocr.matches(self.reader.read(px) or [], label) if b[3] - b[1] >= 12}
            if any(t - 24 <= y <= b + 24 for _, t, _, b in at):
                return x, y          # 跟那几个字在同一行：左边是名字、右边是开关或输入框，点的就是那个开关，别拽回字上去
            if len(at) == 1:
                l, t, r, b = at.pop()
                self.sure = True
                return (l + r) // 2, (t + b) // 2
        return near or (x, y)

    def named(self, frame, x: int, y: int, label: str, drop: bool = False) -> Tuple[int, int]:
        """拖东西的起点、终点。按着的地方写着别的名字，而整屏只有一处正好写着它要的：挪过去。滑块、窗口边这类没字的不动。"""
        label = re.sub(r"^[^\w]+|\s*[（(]\s*\d*\s*[)）]?\s*$", "", (label or "").strip())      # “📁 1月（2）”：图标和里面有几个，不是名字
        px, name = self._pixels(frame), ocr._norm(label)
        if px is None or self.reader is None or len(name) < 2 or re.search(r"滑块|滑杆|进度|音量|亮度|边框|[条边角]$", label):
            return x, y
        lines = self.reader.read(px) or []
        inside = lambda b: max(ocr._gap((x, y), b)) <= 1.5 * (b[3] - b[1])      # noqa: E731 文件夹名字前面的小图标也算
        bare = re.sub(r"\s*(?:[（(]\s*\d*\s*[)）])?\s*(?:这个|那个)?(?:文件夹|目录|图标|分组|一栏|那栏)(?:里面?|上面?|中)?$", "", label)
        got = {tuple(b): extra for b, extra in ocr.matches(lines, label) or (len(ocr._norm(bare)) >= 2 and ocr.matches(lines, bare)) or []}      # 它说“1月文件夹”，屏幕上只写着“1月”
        if not got or any(inside(b) for b in got):
            return x, y
        from .page import split
        hits = [b for b, extra in got.items() if extra == min(got.values())]      # “2月”这个文件夹，不是“滑雪 2月.jpg”
        if len(hits) != 1:
            return x, y
        l, t, r, b = hits[0]
        dx, dy = ocr._gap((x, y), hits[0])
        near = drop and (dx <= 0.2 * px.shape[1] and dy <= 0.1 * px.shape[0] or dy <= b - t)      # 松手的地方是空的，它要的就在旁边，或者就在这一排上
        if not near and not any(inside(s.box) for s in split(lines)):
            return x, y
        return (l + r) // 2, (t + b) // 2

    def belongs(self, frame, what: str, where: str) -> str:
        """要放的东西名字里正好写着屏幕上另一个地方的名字，却没写它要放的那个：返回那个地方的名字。"""
        px = self._pixels(frame)
        bare = lambda s: ocr._norm(re.sub(r"\s*[（(]\s*\d*\s*[)）]?|文件夹|目录|^[^\w]+", "", s or ""))      # noqa: E731
        it, to = bare(what), bare(where)
        if px is None or self.reader is None or len(to) < 2 or to in it:
            return ""
        from .page import split
        words = {bare(s.text): s.text for s in split(self.reader.read(px) or [])}
        other = [w for w in words if len(w) >= 2 and w in it and len(w) < len(it) and w not in to]
        same_kind = [w for w in other if re.sub(r"\d+|[一二三四五六七八九十]+", "#", w) == re.sub(r"\d+|[一二三四五六七八九十]+", "#", to) or len(w) == len(to)]      # 跟它要放的是一类东西：都是几月、都是几班
        return same_kind[0] if len(same_kind) == 1 else ""

    turned: Optional[tuple] = None      # 上一下点完，手底下的字从什么变成了什么：(x, y, 原来, 现在)

    def clicked(self, frame, x: int, y: int, label: str) -> None:
        self._shot = (frame, x, y, label or "")

    def forget(self) -> None:
        """点完接着又打字、按键了：前后画面一样说明不了那一下点没点中。"""
        self._shot = None

    def outcome(self, frame) -> Tuple[str, str]:
        """上一下点击怎么样了：("dead" / "changed" / "", 要告诉规划器的话)。"""
        shot, self._shot, self.turned = self._shot, None, None
        if shot is None:
            return "", ""
        old, x, y, label = shot
        a, b = self._pixels(old), self._pixels(frame)
        if a is None or b is None or a.shape != b.shape or (old.window_title or "") != (frame.window_title or ""):
            return "", ""
        box = (max(0, x - 260), max(0, y - 120), x + 260, y + 120)
        cut = lambda p: p[box[1]:box[3], box[0]:box[2], :3].astype(np.int16)
        diff = np.abs(cut(a) - cut(b)).max(axis=2) > 24
        whole = np.abs(a[::8, ::8, :3].astype(np.int16) - b[::8, ::8, :3].astype(np.int16)).max(axis=2) > 24
        if diff.sum() < 60 and whole.mean() < 0.002:
            self.dead = self.dead[-11:] + [_Dead(x, y, frame.window_title or "", _patch(b, x, y), self.clock(), label)]
            return "dead", self.advice(frame, x, y, label)
        if self.reader is not None and diff.sum() >= 60:
            was, now = self.reader.read(a, box), self.reader.read(b, box)
            gone, came = ocr.said_change(was, now)
            if not label:      # 它没写点的是什么：就看手底下那几个字
                here = lambda ls: [l.text for l in ls or [] if l.box[0] - 12 <= x <= l.box[2] + 12 and l.box[1] - 12 <= y <= l.box[3] + 12]      # noqa: E731
                gone, came = [g for g in gone if g in here(was)], [c for c in came if c in here(now)]
            gone = [g for g in gone if not label or any(ocr._norm(p) and ocr._norm(p) in ocr._norm(g) for p in (label, label[:2]))]
            if gone and came:
                self.turned = (x, y, gone[0], came[0])
                return "changed", f"[点完这里的字变了：原来是「{gone[0][:20]}」，现在有「{'」「'.join(c[:16] for c in came[:2])}」。成了就 done，再点一次可能就取消了]"
        return "changed", ""

    def advice(self, frame, x: int, y: int, label: str) -> str:
        """同一个地方别再撞：给下一种办法，外加同样的字在别处的位置。"""
        n = sum(1 for d in self.dead if d.title == (frame.window_title or "")) - 1
        spots = []
        px = self._pixels(frame)
        if self.reader is not None and px is not None and label:
            for box, _ in ocr.matches(self.reader.read(px) or [], label):
                cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
                if self.is_dead(frame, cx, cy) is None:
                    spots.append(f"{cx * 1000 // frame.width} {cy * 1000 // frame.height}")
        name = f"「{label[:16]}」" if label else "那里"
        return (f"[点了{name}没有任何反应，这个位置别再点了。先想为什么没反应，再换一种办法：{WAYS[min(max(n, 0), len(WAYS) - 1)]}"
                + (f"。屏幕上别的地方也有这几个字，坐标：{'；'.join(spots[:4])}" if spots else "") + "]")

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
