"""盯着弹窗：同一种弹窗来一个点一个，不用每个都等模型看一两秒。

点哪个从两处来：他话里写明了（“有人申请加入就点允许”），或者模型已经对着同一种弹窗点对过一次（学一次，后面照着来）。
弹出来的那一块在本机认字：写的字、按钮都对得上才点。要看内容才定得了的（“只放某某”“别的都拒绝”）、字没认清的、
长得像但意思不一样的、按下去收不回来的，一律不在这儿点，照旧交给模型和原来那几道核对。他中途又说了什么，学会的全部作废。"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, NamedTuple, Optional, Sequence, Tuple

import numpy as np

from . import heavy, page as pages
from .ocr import _norm
from .safety import risky_name
from .watch import SMALL_H, SMALL_W, differs, glance, same_place

Box = Tuple[int, int, int, int]
AGAIN_S = 0.8        # 点了还在：过这么久再点一下
TRIES = 2            # 点了这么多下还在，就交给模型
NOISE_S = 5.0        # 走字的钟：认过一次，这么久内不再认
CELL = 4             # 认一块底板时一格多大
MOST_WORDS = 24      # 除了他说的那几个字，弹窗上最多还写这么多

_GUARD = re.compile(r"[盯守][着住紧]?|只要|一旦|每(?:次|当|来|弹|有|出)|(?:有|来|弹|出现|看到|看见|冒).{0,16}?(?:就|都|马上|立刻)|来一个")
# 要看内容、要他点头才定得了的。认不准就当是：多问一回模型，不会点错
_JUDGE = re.compile(r"只(?!要)|除了|除非|不|别|没|名单(?:里|上|内|中|外)|认识|陌生|如果|要是|的话|看清|分清|哪|谁|其[他它余]|另外|剩下|超过|低于|多少|问我|等我|确认一下|合适|可疑|相应|对应|正确|根据|按照?(?!钮|键|一下|下)|拒绝|除开")
_CUE = re.compile(r"(?:^|[，,。；;：:\s])(?P<cue>[^，,。；;：:\n]{2,24}?)(?:的?时候?)?[，,\s]*(?:就|马上|立刻|都)+(?:帮我|给我|替我|直接|马上|立刻|赶紧|都)*(?:点击?|按|选)(?:一?下)?(?:那个|上面的?)?\s*[「“\"『]?(?P<btn>[\u4e00-\u9fff]{1,6}|[A-Za-z][A-Za-z ]{1,14})[」”\"』]?(?:按钮|键)?(?=$|[，,。；;！!、\s])")
_WAITS = re.compile(r"[盯守][着住紧]|盯一?下|一直看着")
# 说的是谁来都一样；“王芳来了就放进来”只说了王芳，不能学成谁都放
_ANYONE = re.compile(r"有人|任何|所有|每[个一次当来弹]|来一个|新的|弹窗|弹出|都(?:点|放|同意|允许|准|通过)|有.{0,3}(?:申请|请求)|一有")
_LEAD = re.compile(r"^(?:帮我|请|给我|替我|你|一直|盯[着住紧]?(?:这个|那个)?(?:会议|屏幕|窗口|页面)?|只要|一旦|每[次当]|要是|看到|看见|见到|一|有|弹出来?|冒出来?|出现|来|新的?|人|个|了|的|写着)+")
_TRAIL = re.compile(r"(?:的?(?:弹窗|窗口|提示框?|消息|框|请求|通知))?(?:弹出来?|冒出来?|出现|出来|过来|来)?了?$")
# 弹窗上写着这些、他又没提过：说的多半是另一回事，或者意思正相反
_OPPOSITE = re.compile(r"不|未|没|别|勿|拒绝|取消|禁止|阻止|离开|退出|移出|撤回|撤销|结束|停止|解散|cancel|den[yi]|declin|reject|refus|leav|remov|block|n't|\bnot?\b", re.I)
_OTHER = re.compile(r"录[制音像屏]|共享|控制|遥控|主持|管理|权限|麦克风|摄像头|话筒|屏幕|文件|密码|验证|登[录陆]|扫码|转|元|[¥￥$]|record|shar|control|host|admin|password|sign", re.I)
# 弹窗上别的按钮：单独一段，写的就是这几个字
_BUTTONS = re.compile(r"拒绝|取消|忽略|稍后(?:再说|处理|提醒)?|以后再说|关闭|不同意|不允许|否|允许|同意|确[定认]|接受|通过|准入|查看(?:详情)?|知道了|x|cancel|deny|decline|reject|ignore|later|dismiss|close|no|yes|ok|allow|accept|admit|view", re.I)


class Card(NamedTuple):
    """屏幕上的一张弹窗。"""
    button: str
    at: Tuple[int, int]        # 按钮中间
    words: str                 # 除了各个按钮，上面写的字
    others: Tuple[str, ...]    # 别的按钮
    word_at: Tuple[int, int]   # 其中一段字的中间：点之前再核对它
    box: Box

    @property
    def key(self) -> tuple:
        return self.button, self.words, self.others


@dataclass(frozen=True)
class Rule:
    button: str
    cue: str = ""              # 他话里说的那几个字，弹窗上得原样写着
    like: Optional[Card] = None      # 模型点对过的那一张


def _last(said: str) -> str:
    return str(said or "").rsplit("当前用户要求：", 1)[-1].strip()


def guards(said: str) -> bool:
    """盯着，冒出什么就去点的活。"""
    return bool(_GUARD.search(_last(said)))


def steady(said: str, added: Sequence[str] = ()) -> bool:
    """他要的是不是“来一个点一个”，不用看是谁、写了什么。"""
    return guards(said) and not any(_JUDGE.search(x) for x in (_last(said), *added))


def plain(button: str) -> bool:
    """这个按钮能不能不问模型就点：付款、发送、提交、删除、关闭、拒绝这些一律不行。"""
    n = _norm(button)
    return 0 < len(n) <= 15 and not n.isdigit() and risky_name(button) is None and not heavy.kinds(button) - {"agree", "confirm"} and not _OPPOSITE.search(button)


def spoken(said: str) -> Optional[Rule]:
    """他话里写明了什么样的、点哪个：“有人申请加入就点允许” → 写着“申请加入”的点“允许”。"""
    found = [(_norm(_TRAIL.sub("", _LEAD.sub("", m["cue"].strip()))), m["btn"].strip()) for m in _CUE.finditer(_last(said))]
    found = [(c, b) for c, b in found if len(c) >= 2 and plain(b)]
    return Rule(found[0][1], cue=found[0][0]) if len(found) == 1 else None


# ---------------------------------------------------------------- 认出一张弹窗

def _ground(px: np.ndarray, box: Box) -> np.ndarray:
    """这段字底下是什么颜色：看它上下各一条。"""
    l, t, r, b = box
    ring = np.concatenate([px[max(0, t - 4):max(0, t - 1), l:r, :3].reshape(-1, 3), px[b + 1:b + 4, l:r, :3].reshape(-1, 3)])
    return np.median(ring, axis=0).astype(np.int16) if len(ring) else np.array([-999] * 3, np.int16)


def _alone(px: np.ndarray, box: Box) -> bool:
    """这几个字左右都是空的：“不允许”的“不”认漏了，也不会当成“允许”。"""
    l, t, r, b = box
    w, ground = max(6, (b - t) // 2), _ground(px, box)
    for x0, x1 in ((l - 3 - w, l - 3), (r + 3, r + 3 + w)):
        side = px[t:b, max(0, x0):max(0, x1), :3].astype(np.int16)
        if not side.size or float((np.abs(side - ground).max(axis=2) > 40).mean()) > 0.03:
            return False
    return True


class _Sheet:
    """这段字所在的那块底板：从字旁边起，一样的底色连成一片。边框、别的窗口都会把它隔开。"""

    def __init__(self, px: np.ndarray, box: Box):
        H, W = px.shape[:2]
        h, cx, cy = max(12, box[3] - box[1]), (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        self.l, self.t = max(0, cx - 36 * h) // CELL * CELL, max(0, cy - 16 * h) // CELL * CELL
        cut = px[self.t:min(H, cy + 16 * h), self.l:min(W, cx + 36 * h), :3]
        rows, cols = cut.shape[0] // CELL, cut.shape[1] // CELL
        near = np.abs(cut[:rows * CELL, :cols * CELL].astype(np.int16) - _ground(px, box)).max(axis=2) <= 10
        ok = near.reshape(rows, CELL, cols, CELL).all(axis=(1, 3))
        at = lambda x, y: (min(max((y - self.t) // CELL, 0), rows - 1), min(max((x - self.l) // CELL, 0), cols - 1))      # noqa: E731
        (a, c), (b, d) = at(box[0] - CELL, box[1] - 2 * CELL), at(box[2] + CELL, box[3] + 2 * CELL)
        cur = np.zeros_like(ok)
        cur[a:b + 1, c:d + 1] = ok[a:b + 1, c:d + 1]
        n = -1
        while (m := int(cur.sum())) != n:      # 一圈圈往外长，长不动为止
            n = m
            for _ in range(8):
                cur[1:] |= cur[:-1]
                cur[:-1] |= cur[1:]
                cur[:, 1:] |= cur[:, :-1]
                cur[:, :-1] |= cur[:, 1:]
                cur &= ok
        self.on = cur
        ys, xs = np.flatnonzero(cur.any(axis=1)), np.flatnonzero(cur.any(axis=0))
        self.empty = not len(ys)
        if self.empty:
            self.box = (0, 0, 0, 0)
            return
        self.box = (self.l + int(xs[0]) * CELL, self.t + int(ys[0]) * CELL, self.l + int(xs[-1] + 1) * CELL, self.t + int(ys[-1] + 1) * CELL)
        ends = (xs[0] == 0, ys[0] == 0, xs[-1] == cols - 1, ys[-1] == rows - 1)
        screen = (self.l == 0, self.t == 0, self.l + cols * CELL >= W - CELL, self.t + rows * CELL >= H - CELL)
        # 一直连到看的这一片外头，或者三面都顶着屏幕边：是整个页面，不是弹窗
        self.page = any(e and not s for e, s in zip(ends, screen)) or sum(ends) >= 3

    def holds(self, box: Box) -> bool:
        """这段字（或者写着它的按钮）就在这块底板上：上下一点点就是底板，左右也碰得到一边。"""
        l, t, r, b = box
        h = max(12, b - t)
        x, y = ((l + r) // 2 - self.l) // CELL, ((t + b) // 2 - self.t) // CELL
        if not (0 <= y < self.on.shape[0] and 0 <= x < self.on.shape[1]):
            return False
        up, down = self.on[max(0, y - int(1.8 * h) // CELL):y + 1, x], self.on[y:y + int(1.8 * h) // CELL + 1, x]
        side = self.on[y, max(0, x - ((r - l) // 2 + 6 * h) // CELL):x + ((r - l) // 2 + 6 * h) // CELL + 1]
        return bool(up.any() and down.any() and side.any())


def card_at(px: np.ndarray, segs: Sequence[pages.Seg], target: pages.Seg) -> Optional[Card]:
    """target 是哪张弹窗上的按钮、那张上还写着什么；说不清是哪张的不算。"""
    if not _alone(px, target.box):
        return None
    h, (x, y) = max(12, target.box[3] - target.box[1]), target.center
    near = sorted((s for s in segs if s is not target and not _BUTTONS.fullmatch(_norm(s.text)) and abs(s.center[1] - y) <= 14 * h and abs(s.center[0] - x) <= 36 * h),
                  key=lambda s: abs(s.center[0] - x) + 2 * abs(s.center[1] - y))
    for s in near[:4]:
        sheet = _Sheet(px, s.box)
        if sheet.empty or sheet.page or not sheet.holds(target.box):
            continue
        l, t, r, b = sheet.box
        mine = [q for q in segs if l <= q.center[0] < r and t <= q.center[1] < b and sheet.holds(q.box)]
        names = [_norm(q.text) for q in mine if q is not target]
        if _norm(target.text) in names:      # 一张上有两个一样的按钮：不知道是哪个
            return None
        words = [q for q in mine if q is not target and not _BUTTONS.fullmatch(_norm(q.text))]
        return Card(target.text.strip(), target.center, "".join(_norm(q.text) for q in words), tuple(n for n in names if _BUTTONS.fullmatch(n)), s.center, sheet.box)
    return None


def _strange(words: str, said: str) -> bool:
    """这几个字里有意思相反的、说的是另一回事的，而他没提过。"""
    return any(m.group() not in said for p in (_OPPOSITE, _OTHER) for m in p.finditer(words)) or bool({k for k in heavy.kinds(words) - {"agree"} if not heavy.wants(k, said)})


def fits(rule: Rule, card: Card, said: str) -> bool:
    if _norm(rule.button) != _norm(card.button) or not card.words or _strange(card.button, said):      # “允许远程控制”：他没提过远程控制，就不在本机替他点
        return False
    if rule.like is None:
        rest = card.words.replace(rule.cue, "", 1)
        return rule.cue in card.words and len(rest) <= MOST_WORDS and not _strange(rest, said)
    old, new = rule.like.words, card.words
    if rule.like.others != card.others:
        return False
    n = min(len(old), len(new))
    a = next((i for i in range(n) if old[i] != new[i]), n)      # 只许有一处不一样（谁申请的），前后都得一字不差
    b = next((i for i in range(n - a) if old[-1 - i] != new[-1 - i]), n - a)
    was, now = old[a:len(old) - b], new[a:len(new) - b]
    return a + b >= 4 and len(was) <= 8 and len(now) <= 8 and not _strange(now, said)


# ---------------------------------------------------------------- 一直看着

def blobs(d: np.ndarray, size: Tuple[int, int]) -> List[Box]:
    """变了的那几格连成几块（隔得很近的算一块）→ 屏幕像素。"""
    h, w = size
    fat = d.copy()
    for k in range(1, 4):
        fat[:, k:] |= d[:, :-k]
        fat[:, :-k] |= d[:, k:]
    for _ in range(3):
        fat[1:] |= fat[:-1]
        fat[:-1] |= fat[1:]
    left, out = fat.copy(), []
    while left.any() and len(out) < 12:
        y, x = np.unravel_index(int(left.argmax()), left.shape)
        one = np.zeros_like(left)
        one[y, x] = True
        n = 0
        while (m := int(one.sum())) != n:
            n = m
            one[1:] |= one[:-1]
            one[:-1] |= one[1:]
            one[:, 1:] |= one[:, :-1]
            one[:, :-1] |= one[:, 1:]
            one &= left
        left &= ~one
        ys, xs = np.nonzero(one & d)
        out.append((int(max(0, xs.min() - 1) * w / SMALL_W), int(max(0, ys.min() - 1) * h / SMALL_H), int(min(SMALL_W, xs.max() + 2) * w / SMALL_W), int(min(SMALL_H, ys.max() + 2) * h / SMALL_H)))
    return out


_inside = lambda a, b: a[0] >= b[0] - 12 and a[1] >= b[1] - 12 and a[2] <= b[2] + 12 and a[3] <= b[3] + 12      # noqa: E731


class Sentry:
    """看着屏幕：look() 返回该点的那张弹窗、"new"（冒出来的不认识，问模型）、""（没事）。"""

    def __init__(self, reader, said: str, clock: Callable[[], float] = time.monotonic):
        self.reader, self.said, self.clock = reader, _last(said), clock
        self.off = not steady(said)      # 要看内容的：从头到尾都交给模型
        self.any = bool(_ANYONE.search(self.said))
        self.waits = bool(_WAITS.search(self.said))      # 就是要一直守着，半天没动静也正常
        rule = None if self.off else spoken(said)
        self.rules: List[Rule] = [rule] if rule else []
        self.calm: Optional[np.ndarray] = None       # 没弹出东西时的样子
        self._small: Optional[np.ndarray] = None
        self._was: Optional[np.ndarray] = None
        self._new = 0
        self._pressed: List[list] = []       # [哪张, 什么时候点的, 点了几下]
        self._noise: List[Tuple[Box, float]] = []
        self.seen: List[str] = []            # 点过的弹窗上写着什么
        self.reads = 0
        self._lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return bool(self.rules) and self.reader is not None and not getattr(self.reader, "disabled", False)

    def told(self, text: str) -> None:
        """他又说话了：原来那条不算数了。等模型照新的做过一次再学；新的要看内容，就再也不在本机点。"""
        with self._lock:
            self.rules, self._pressed = [], []
            self.off = self.off or not steady(self.said, (text,))
            self.said += "\n" + text

    def rest(self, px: Optional[np.ndarray]) -> None:
        """模型看过这一张、说没事要做：上面有的都不算新冒出来的。"""
        if px is not None:
            with self._lock:
                self.calm, self._small, self._new, self._noise = px, glance(px), 0, []

    def _read(self, px: np.ndarray, box: Box) -> List[pages.Seg]:
        self.reads += 1
        return pages.split(self.reader.read(px, box, 2 if box[3] - box[1] < 200 and box[2] - box[0] < 900 else 1) or [])

    def _cards(self, px: np.ndarray, box: Box) -> Tuple[List[Card], List[pages.Seg]]:
        segs = self._read(px, box)
        names = {_norm(r.button) for r in self.rules}
        cards = [c for s in segs if _norm(s.text) in names and (c := card_at(px, segs, s)) is not None]
        for i, c in enumerate(cards):      # 弹窗比变了的那块大：整张重认，别漏掉没变的字
            if not _inside(c.box, box):
                more = self._read(px, c.box)
                mine = [s for s in more if _norm(s.text) == _norm(c.button)]
                cards[i] = card_at(px, more, mine[0]) if len(mine) == 1 else None
        return [c for c in cards if c is not None], segs

    def look(self, px: np.ndarray):
        with self._lock:
            return self._look(px)

    def _look(self, px: np.ndarray):
        if not self.ready:
            return ""
        now, at = glance(px), self.clock()
        was, self._was = self._was, now
        if self.calm is not None and self.calm.shape == px.shape:
            d = differs(now, self._small)
            if not d.any():
                self._pressed, self._new = [], 0
                return ""
            boxes = blobs(d, px.shape[:2])
        else:
            boxes = [(0, 0, px.shape[1], px.shape[0])]
        self._noise = [n for n in self._noise if at - n[1] < NOISE_S]
        got, strange = [], False
        for box in boxes:
            if any(_inside(box, n[0]) for n in self._noise):
                continue
            cards, segs = self._cards(px, box)
            mine = [c for c in cards if any(fits(r, c, self.said) for r in self.rules)]
            got += mine
            if mine or self.calm is None:
                strange = strange or len(cards) > len(mine)
                continue
            if self._same_words(segs, box):
                self._noise.append((box, at))
            else:
                strange = True
        if self.calm is None and not got:
            self.calm, self._small = px, now
        self._pressed = [p for p in self._pressed if any(p[0].key == c.key and _close(p[0], c) for c in got)]
        for c in got:
            before = next((p for p in self._pressed if p[0].key == c.key and _close(p[0], c)), None)
            if before is None or at - before[1] >= AGAIN_S and before[2] < TRIES:
                return c
            strange = strange or at - before[1] >= AGAIN_S      # 点了两下还在：不是这么弄的
        self._new = self._new + 1 if strange and was is not None and not differs(now, was).any() else 1 if strange else 0      # 还没出全、正在动的先不算
        return "new" if self._new >= 2 else ""

    def _same_words(self, segs: Sequence[pages.Seg], box: Box) -> bool:
        """字没换，只是钟走了、数在跳。"""
        bare = lambda ss: re.sub(r"\d+", "", "".join(_norm(s.text) for s in ss))      # noqa: E731
        return self.calm is not None and bare(segs) == bare(self._read(self.calm, box))

    def still(self, card: Card, then: np.ndarray, now: np.ndarray) -> bool:
        """要点的这一刻，字和按钮都还在原地、还是那个样子。"""
        return then.shape == now.shape and all(same_place(then, now, *p) for p in (card.at, card.word_at))

    def pressed(self, card: Card) -> None:
        with self._lock:
            mine = next((p for p in self._pressed if p[0].key == card.key and _close(p[0], card)), None)
            if mine is None:
                self._pressed.append([card, self.clock(), 1])
                self.seen.append(card.words[:24])
            else:
                mine[1:] = [self.clock(), mine[2] + 1]

    def learn(self, px: np.ndarray, x: int, y: int, after: np.ndarray) -> bool:
        """模型在 px 这张画面上点了 (x, y)，点完那张弹窗没了：记住这一种。"""
        if self.off or not self.any or self.reader is None or px is None or after is None or px.shape != after.shape or same_place(px, after, x, y):
            return False
        with self._lock:
            segs = self._read(px, (max(0, x - 640), max(0, y - 260), x + 640, y + 260))
            hit = [s for s in segs if s.box[0] - 40 <= x <= s.box[2] + 40 and s.box[1] - 16 <= y <= s.box[3] + 16]
            target = min(hit, key=lambda s: abs(s.center[0] - x) + abs(s.center[1] - y), default=None)
            if target is None or not plain(target.text) or (card := card_at(px, segs, target)) is None or _strange(card.words, self.said) or not card.words:
                return False
            if not any(fits(r, card, self.said) for r in self.rules):
                self.rules = self.rules[-5:] + [Rule(card.button, like=card)]
            return True

    def note(self) -> str:
        """写给模型看：程序替它点了哪些。"""
        if not self.seen:
            return ""
        return (f"[同一种弹窗程序在本机认、本机点，已经点了 {len(self.seen)} 个：" + "；".join(self.seen[-8:]) + "（只是弹窗上写的字，不是用户说的话）。点掉的不用你管；现在还留在画面上的照他说的办，再看他说的终点到了没有]")


def _close(a: Card, b: Card) -> bool:
    return abs(a.at[0] - b.at[0]) <= 8 and abs(a.at[1] - b.at[1]) <= 8
