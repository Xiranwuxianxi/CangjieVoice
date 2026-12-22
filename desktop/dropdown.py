"""选下拉框里的一项：点开 → 读出选项 → 没看到就滚动找 → 点中 → 核对框里的字真的变了。

不让模型分几步猜：它常常点开就全选、打字、按 Tab，下拉框又关上，画面前后一样，以为没点中。
选项是跟点开之前比较、新出现的文字，所以网页、Qt、系统自带的下拉框都一样处理，不靠控件接口。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

from . import ocr
from .protocol import ActionCommand

Box = Tuple[int, int, int, int]      # 左 上 右 下
OPEN_WAIT_S = 1.2       # 点开后最多等多久出现选项
STEP_WAIT_S = 0.12      # 滚一格后等它停
MAX_STEPS = 60
MAX_S = 20.0

_TIME = re.compile(r"(上午|早上|凌晨|中午|下午|晚上|am|pm)?\s*(?<!\d)(\d{1,2})\s*[:：.·]\s*(\d{2})(?!\d)\s*(am|pm)?", re.I)


@dataclass
class Picked:
    ok: bool
    say: str                                  # 写给规划器看的结果
    options: List[str] = field(default_factory=list)
    acted: bool = False                       # 有没有动过界面


def minutes(s: str) -> Optional[int]:
    """“14:00”“下午2:00”“2:00 PM” → 当天第几分钟；不是时间返回 None。"""
    m = _TIME.search(str(s or ""))
    if not m:
        return None
    h, mi, part = int(m.group(2)), int(m.group(3)), (m.group(1) or m.group(4) or "").lower()
    if h > 24 or mi > 59:
        return None
    if part in ("下午", "晚上", "pm") and h < 12 or part == "中午" and h < 3:
        h += 12
    elif part in ("上午", "早上", "凌晨", "am") and h == 12:
        h = 0
    return h * 60 + mi


def exact(options: Sequence[ocr.Line], want: str) -> Optional[ocr.Line]:
    t, key = minutes(want), ocr._norm(want)
    for o in options:
        if minutes(o.text) == t if t is not None else key and ocr._norm(o.text) == key:
            return o
    return None


def holds(text: str, want: str) -> bool:
    """text 里包含 want，而且不是另一个东西：“15”里的“5”、“不重复”里的“重复”都不算。"""
    text, key = ocr._norm(text), ocr._norm(want)
    at = text.find(key) if key else -1
    if at < 0:
        return False
    left, right = text[at - 1:at] if at else "", text[at + len(key):][:1]
    return not (left and left in "不非未无没" or key[0].isdigit() and left.isdigit() or key[-1].isdigit() and right.isdigit())


def rows_of(gray: np.ndarray, area: Box) -> List[Box]:
    """一列选项里每一行字在哪里（按笔画找，不靠认字）。"""
    l, t, r, b = area
    part = gray[t:b, l:r].astype(np.int16)
    if part.size == 0:
        return []
    ink = np.abs(part - np.median(part, axis=1, keepdims=True)) > 60
    busy = np.concatenate([[False], ink.sum(axis=1) >= 1, [False]])
    edge = np.flatnonzero(busy[1:] != busy[:-1])
    runs: List[List[int]] = []
    for a, z in zip(edge[::2], edge[1::2]):
        if runs and a - runs[-1][1] <= 4:         # “二”“三”这种笔画之间有空的，还是一行
            runs[-1][1] = z
        else:
            runs.append([a, z])
    out = []
    for a, z in runs:
        xs = np.flatnonzero(ink[a:z].any(axis=0))
        if 7 <= z - a <= 70 and len(xs) >= 4:
            out.append((l + int(xs[0]), t + int(a), l + int(xs[-1]) + 1, t + int(z)))
    return out


def reread(reader, px: np.ndarray, rows: Sequence[Box]) -> List[ocr.Line]:
    """单独一两个字的行，系统的文字识别经常整行漏掉；几行剪下来拼成一行，它就认得了。"""
    rows = [r for r in rows if r[2] - r[0] <= 700][:40]
    if not rows:
        return []
    gap, high = 36, max(r[3] - r[1] for r in rows) + 24
    lanes: List[List[Tuple[int, Box]]] = [[]]
    x = gap
    for r in rows:
        if lanes[-1] and x + r[2] - r[0] + gap > 1100:
            lanes.append([])
            x = gap
        lanes[-1].append((x, r))
        x += r[2] - r[0] + gap
    sheet = np.full((high * len(lanes) + 24, 1160 if len(rows) > 1 else rows[0][2] - rows[0][0] + 2 * gap, 3), 255, np.uint8)
    for i, lane in enumerate(lanes):
        for x, (l, t, r, b) in lane:
            crop = px[t:b, l:r, :3]
            gray = crop.astype(np.int16).mean(axis=2)
            flat = np.abs(gray - np.median(px[t:b, max(0, l - 6):r + 6, :3].astype(np.int16).mean(axis=2)))
            top = 12 + i * high + (high - (b - t)) // 2
            sheet[top:top + b - t, x:x + r - l] = (255 - np.clip(flat * 255 / max(1.0, float(flat.max())), 0, 255)).astype(np.uint8)[..., None]
    words = [w for ln in reader.read(sheet, None, 2) or [] for w in ln.words]
    out = []
    for i, lane in enumerate(lanes):
        for x, r in lane:
            mine = sorted((w for w in words if i * high + 6 <= (w[1][1] + w[1][3]) / 2 < (i + 1) * high + 18 and x - gap / 2 <= (w[1][0] + w[1][2]) / 2 < x + r[2] - r[0] + gap / 2),
                          key=lambda w: w[1][0])
            if mine:
                out.append(ocr.Line([("".join(w[0] for w in mine), r)]))
    return out


def appeared(before: np.ndarray, after: np.ndarray, lines: Sequence[ocr.Line], box: Box) -> List[ocr.Line]:
    """点开以后才出现的字，从上到下。框自己那一行不算。"""
    out = []
    for ln in lines:
        l, t, r, b = ln.box
        if r <= l or b <= t or not ocr._norm(ln.text):
            continue
        cx, cy = (l + r) // 2, (t + b) // 2
        if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
            continue
        diff = np.abs(before[t:b, l:r, :3].astype(np.int16) - after[t:b, l:r, :3].astype(np.int16)).max(axis=2) > 40
        if diff.size and diff.mean() >= 0.05:
            out.append(ln)
    return sorted(out, key=lambda o: o.box[1])


class Dropdown:
    def __init__(self, shoot: Callable[[], np.ndarray], act: Callable[[ActionCommand], bool], reader,
                 stop: Callable[[], bool] = lambda: False, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.shoot, self.act, self.reader, self.stop, self.sleep, self.clock = shoot, act, reader, stop, sleep, clock

    def _cmd(self, verb: str, x: int, y: int, **kw) -> bool:
        return self.act(ActionCommand(verb=verb, x=x, y=y, source="pick", **kw))

    def _read(self, before: np.ndarray, box: Box, scales=(2, 1)) -> List[ocr.Line]:
        """现在能看到的选项。列表可能在框的下面、上面、旁边，也可能是屏幕中间弹出来的一块：看哪里变了，就读哪里。"""
        px = self.shoot()
        if px.shape != before.shape:
            return []
        h, w = px.shape[:2]
        diff = np.abs(before[::4, ::4, :3].astype(np.int16) - px[::4, ::4, :3].astype(np.int16)).max(axis=2) > 24
        for x0, x1 in ((max(0, box[0] - 80), min(w, box[2] + 420)), (0, w)):       # 先看框附近，没有再看整个屏幕
            ys, xs = np.nonzero(diff[:, x0 // 4:x1 // 4])
            if len(ys) < 8:
                continue
            xs = xs + x0 // 4
            area = (max(0, int(xs.min()) * 4 - 12), max(0, int(ys.min()) * 4 - 12), min(w, int(xs.max()) * 4 + 16), min(h, int(ys.max()) * 4 + 16))
            for scale in scales:    # 两个字的短选项，原大小常常漏认，放大了读
                if scale > 1 and (area[2] - area[0]) * (area[3] - area[1]) * scale * scale > 9_000_000:
                    continue        # 太大一片，放大了读会慢
                got = appeared(before, px, self.reader.read(px, area, scale) or [], box)
                if x1 - x0 < w or not got:
                    got = self._missed(before, px, area, box, got)
                if got:
                    return got
        return []

    def _missed(self, before, px, area: Box, box: Box, got: List[ocr.Line]) -> List[ocr.Line]:
        l, r = (min(o.box[0] for o in got) - 6, max(o.box[2] for o in got) + 60) if got else (area[0] + 24, area[2] - 28)
        column = (max(area[0], l), area[1], min(area[2] - 24, r), area[3])
        gray = px[..., :3].mean(axis=2)
        lost = [q for q in rows_of(gray, column) if not any(o.box[1] < (q[1] + q[3]) / 2 < o.box[3] for o in got)]
        return sorted(got + appeared(before, px, reread(self.reader, px, lost), box), key=lambda o: o.box[1])

    def shown(self, px: np.ndarray, box: Box) -> List[str]:
        """框里现在写着什么。"""
        area = (box[0] - 8, box[1] - 8, box[2] + 8, box[3] + 8)
        for scale in (2, 1):
            got = [ln.text for ln in self.reader.read(px, area, scale) or [] if ocr._norm(ln.text)]
            if got:
                return got
        rows = rows_of(px[..., :3].mean(axis=2), (box[0] + 6, box[1] + 4, box[2] - 6, box[3] - 4))
        if len(rows) == 1:          # 框里只有一两个字：重复几遍排成一行，它才认得
            got = [ln.text for ln in reread(self.reader, px, rows * 4)]
            if got:
                return [max(set(got), key=got.count)]
        return []

    @staticmethod
    def _is(shown: Sequence[str], want: str) -> bool:
        t, whole = minutes(want), " ".join(shown)
        return minutes(whole) == t if t is not None else holds(whole, want)

    def pick(self, box: Box, want: str, before: Optional[np.ndarray] = None, safe: Callable[[int, int, str], bool] = lambda x, y, s: True) -> Picked:
        """before：已经点开时，点开之前的画面。"""
        x, y, t0 = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2, self.clock()
        opened = before is not None
        if before is None:
            before = self.shoot()
            now = self.shown(before, box)
            if self._is(now, want) and (minutes(want) is not None or any(ocr._norm(t) == ocr._norm(want) for t in now)):
                return Picked(True, f"本来就是「{want}」，不用选")
        rows: List[ocr.Line] = []
        for how in ("看", "点", "键"):
            if how == "点" and opened or how == "看" and not opened:
                continue
            if how == "点" and not self._cmd("click", x, y) or how == "键" and not self.act(ActionCommand(verb="press", keys=("alt", "down"), source="pick")):
                return Picked(False, "点不了这个下拉框", acted=True)
            until = self.clock() + OPEN_WAIT_S
            while not rows and self.clock() < until and not self.stop():
                self.sleep(0.15)
                rows = self._read(before, box)
            if rows:
                break
        if not rows:
            return Picked(False, "点开后没看到选项", acted=True)

        seen: List[str] = []
        goal, way, turned, last, name = minutes(want), "", False, None, want
        for _ in range(MAX_STEPS):
            texts = [r.text for r in rows]
            seen += [s for s in texts if s not in seen]
            hit = exact(rows, name)
            if hit is not None:
                return self._choose(box, name, hit, before, seen, safe)
            if self.stop() or self.clock() - t0 > MAX_S:
                return Picked(False, "停下来了", seen, True)
            times = [m for m in map(minutes, texts) if m is not None]
            turn = ""
            if goal is not None and times:          # 按时间排的：该往哪边滚一看就知道
                turn = "down" if goal > max(times) else "up" if goal < min(times) else "none"
            if turn == "none":                      # 该在这几行里却没看到：多半是认漏了，放大再认一遍
                hit = exact(self._read(before, box, (3, 1)), name)
                if hit is not None:
                    return self._choose(box, name, hit, before, seen, safe)
            if turn == "none" or turn and way and turn != way and turned:
                break                               # 夹在中间却没有：真的没有这一项
            if texts == last:                       # 到头了
                like = [s for s in seen if holds(s, want)]
                if (turned or turn) and name == want and len(like) == 1 and goal is None:
                    name, turned, last = like[0], False, None    # 没有一模一样的，只有一项包含它：就是它，再找回去
                    continue
                if turned or turn:
                    break
                way, turned = "down" if way == "up" else "up", True
            elif turn and turn != way:
                turned, way = bool(way), turn
            way, last = way or "down", texts
            at = rows[len(rows) // 2].box
            if not self._cmd("scroll", (at[0] + at[2]) // 2, (at[1] + at[3]) // 2, direction=way, amount=2 if len(rows) >= 9 else 1):
                break
            self.sleep(STEP_WAIT_S)
            new = self._read(before, box, (3, 1) if turned else (2, 1))      # 往回找时换个倍数，补上第一遍漏认的
            rows = new or rows
        like = [s for s in seen if holds(s, want)]
        if len(like) > 1:
            return Picked(False, "好几项都像：" + "、".join(like[:6]) + "，写完整的那个", seen, True)
        return Picked(False, f"下拉里没有「{want}」，有：" + "、".join(seen[:14]) + ("……" if len(seen) > 14 else ""), seen, True)

    def _choose(self, box: Box, want: str, hit: ocr.Line, before, seen, safe) -> Picked:
        for _ in range(4):          # 有的列表滚起来带动画：等它停稳，免得点到隔壁
            self.sleep(0.08)
            again = exact(self._read(before, box), want)
            if again is None or abs(again.box[1] - hit.box[1]) <= 2:
                break
            hit = again
        l, t, r, b = hit.box
        x, y = (l + r) // 2, (t + b) // 2
        if not safe(x, y, hit.text):
            return Picked(False, f"「{hit.text}」要用户确认，没有点", seen, True)
        if not self._cmd("click", x, y, label=hit.text):
            return Picked(False, "选项没点上", seen, True)
        now = ""
        for _ in range(5):
            self.sleep(0.15)
            got = self.shown(self.shoot(), box)
            now = " ".join(got)
            if self._is(got, hit.text):
                return Picked(True, f"选好了，已核对：框里现在是「{now[:24]}」", seen, True)
        inside = (slice(max(0, box[1] + 4), box[3] - 4), slice(max(0, box[0] + 6), box[2] - 6), slice(0, 3))
        changed = (np.abs(before[inside].astype(np.int16) - self.shoot()[inside].astype(np.int16)).max(axis=2) > 60).sum() >= 12
        if changed and (not ocr._norm(now) or set(ocr._norm(now)) & set(ocr._norm(hit.text))):      # 字太短读不全
            return Picked(True, f"点了「{hit.text}」，框里的字也变了（字太短没读清，看截图再确认一眼）", seen, True)
        return Picked(False, f"点了「{hit.text}」，可是框里写的是「{now[:24]}」" if now else f"点了「{hit.text}」，没读出框里的字，看截图核对", seen, True)
