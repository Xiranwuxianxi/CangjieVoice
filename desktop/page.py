"""把屏幕先看明白：哪些字、在哪、有没有一格一格排着的条目、第几个是什么。

全在本机算（文字识别约 0.2–0.45 秒），用户一开口就开始，等他说完已经好了。用处有两个：
  - “我要看第四个”直接点，不用问模型；
  - 文字够用的话只把这份整理发给模型，不发截图：开口从约 2 秒降到约 0.6 秒。不够用它会说 look，再给截图。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

from . import ocr
from .protocol import thumbnail_gray

Box = Tuple[int, int, int, int]
MAX_LINES = 140       # 整页文字最多发这么多段
_NUM = {c: i for i, c in enumerate("零一二三四五六七八九十")}
_NUM["两"] = 2
_NTH = re.compile(r"(?:帮我|给我|请|你|我要|我想|就|那|呃|嗯|，|,|\s)*(?:看看?|打开|点开|点击?|播放|放|选|要)*(?:一下)?第([一二三四五六七八九十两]|\d{1,2})[个条款项张](?:视频|商品|文章|链接|结果)?([\u4e00-\u9fffA-Za-z0-9]{2,12}?)?(?:那个|吧|啊|呀|呢|。|\.|！|!|\s)*")
_THAT = re.compile(r"(?:帮我|给我|请|你|我要|我想|就|呃|嗯|，|,|\s)*(?:看看?|打开|点开|点进|点击?|进|播放|选)(?:一下)?(那个|这个)?([\u4e00-\u9fffA-Za-z0-9]{2,14}?)(那个|这个|的)?(?:吧|啊|呀|。|\.|！|!|\s)*")
_EXTREME = re.compile(r"(?:帮我|给我|请|你|我要|我想|就|那|呃|嗯|，|,|\s)*(?:看看?|打开|点开|点进|点击?|进|选)(?:一下)?(?:这里面?|里面|这一?页)?(最便宜|价格最低|最低价|价钱最低|最贵|价格最高|价钱最高)的?(?:那个|那一?[款件]|商品)?(?:吧|啊|呀|。|\.|！|!|\s)*")
# 点进某一条就算办完：打开了新的一页就不用再看一轮
OPENS_ITEM = re.compile(r"(?:帮我|给我|请|你|我要|我想|就|呃|嗯|，|,|\s)*(?:看看?|打开|点开|点进|点击?|进|播放)(?!.*(?:然后|再|，|,|加|买|搜|输入|写|发|关|多少|什么|怎么))[^？?]{2,20}")
# 光有字判断不了的
VISUAL = re.compile(r"[没未]读|图片|照片|图标|头像|颜色|[红蓝绿黄黑白橙紫粉灰]色?的|封面|画面|表情|长什么样|好看|勾上|勾选|开关|标志|logo|截图|播放键|进度条|箭头|叉|弹窗|红包|"
                    # 填表要点中框、拨开关要点中那个小滑块：光看字只会点到左边的名字上，白点一下
                    r"填[写好表上]|填一?下|报名|登记|(?:打开|开启|关掉|关上|关闭|关了).{0,8}(?:模式|提示音|通知|提醒|自动)|(?:模式|提示音|通知|提醒|自动[\u4e00-\u9fff]{1,6}?)(?:给我)?(?:打开|开启|关掉|关上|关闭|关了)", re.I)


# 要动脑子的活：写代码、改错、写文章、照着什么填。第一眼就把截图也给模型，也让它一次写得完，不先拿本机认出来的字凑合
_HARD = re.compile(r"代码|函数|算法|程序|报错|编译|(?<![a-z])bug(?![a-z])|写[完好全]|补全|补完|续写|改写|重写|改对|改好|修好|修复|润色|总结|归纳|对比|核对|"
                  r"(?:写|改|回|编|拟)(?:一下|一?[篇封段个首份])?[^，。,]{0,8}(?:作文|文章|邮件|文案|简历|方案|报告|周报|日报|总结|通知|脚本|题)|(?:做|解|答)(?:一下|完|出)?(?:这|那|本|第).{0,3}题|根据|按照", re.I)



_CODE = re.compile(r"代码|函数|算法|程序|报错|编译|(?<![a-z])bug(?![a-z])|(?:做|解|答|写)[^，。,]{0,4}题|写[完好全]它?他?[。.!！\s]*$|补全", re.I)


def code(said: str) -> bool:
    """这句是不是要写代码、改代码。"""
    return hard(said) and bool(_CODE.search(str(said or "").rsplit("当前用户要求：", 1)[-1]))


def about_code(text: str, retry: str = "") -> bool:
    """这次是不是在写代码；只说了句“不对”的，看他说的是不是刚才写的那份（retry 是程序写的，里面有他前几句原话）。"""
    return code(text) or any(code(x) for x in re.findall(r"用户说「(.*?)」", retry or ""))


def hard(said: str) -> bool:
    """这句是不是要动脑子的活。只是打开、点一下、切过去的，名字里带着“代码”“报告”也不算。"""
    s = str(said or "").rsplit("当前用户要求：", 1)[-1].strip()
    return bool(_HARD.search(s)) and not re.match(r"(?:请|帮我|给我)*(?:打开|点|切|关|搜|找|往|滚|翻)(?!.*(?:，|,|然后|再))", s)


@dataclass
class Seg:
    text: str
    box: Box

    @property
    def center(self) -> Tuple[int, int]:
        l, t, r, b = self.box
        return (l + r) // 2, (t + b) // 2


@dataclass
class Item:
    title: str
    more: str
    at: Tuple[int, int]        # 点哪里


def price(item: Item) -> Optional[float]:
    """这一格的价钱。小数点常被认成“·”“，”；1,299 这种是千分位。"""
    m = re.search(r"[¥￥]\s*(\d{1,3}(?:[,，]\d{3})+|\d{1,6})(?:[.·．,，](\d{1,2}))?(?![\d,，.·．万])", item.more)
    return float(f"{re.sub(r'[^0-9]', '', m.group(1))}.{m.group(2) or 0}") if m else None


@dataclass
class Page:
    title: str
    size: Tuple[int, int]
    segs: List[Seg]
    items: List[Item] = field(default_factory=list)
    thumb: Optional[np.ndarray] = None
    ms: float = 0.0

    def same(self, frame) -> bool:
        """说的还是不是眼前这一屏：标题一样，画面最多变了一小块（视频在动、轮播图在换）。"""
        if frame.pixels is None or self.thumb is None or (frame.width, frame.height) != self.size or (frame.window_title or "") != self.title:
            return False
        return float(np.mean(np.abs(thumbnail_gray(frame.pixels) - self.thumb) > 8)) < 0.04

    def nth(self, text: str) -> Optional[Tuple[int, Item]]:
        """“我要看第四个”“第二个纸巾” → 那一项；数不出来、说的对不上时返回 None。"""
        m = _NTH.fullmatch(str(text or "").strip())
        if m is None:
            return None
        n = _NUM.get(m.group(1)) or int(m.group(1)) if not m.group(1).isdigit() else int(m.group(1))
        kind = ocr._norm(m.group(2) or "")
        among = [i for i in self.items if kind in ocr._norm(i.title)] if kind else self.items
        return (n, among[n - 1]) if 0 < n <= len(among) else None

    def named(self, text: str) -> Optional[Item]:
        """“打开那个手帕纸”“看看那个洗洁精” → 标题里唯一写着这几个字的那一格；没说“那个”的可能是软件名，不猜。"""
        m = _THAT.fullmatch(str(text or "").strip())
        if m is None or not (m.group(1) or m.group(3)):
            return None
        key = ocr._norm(m.group(2))
        hits = [i for i in self.items if key in ocr._norm(i.title)] if len(key) >= 2 else []
        return hits[0] if len(hits) == 1 else None

    def extreme(self, text: str) -> Optional[Tuple[Item, float, str]]:
        """“打开最便宜的那个” → (那一格, 价钱, 最便宜 / 最贵)；有一格的价钱没认出来、或者并列，就不猜。"""
        m = _EXTREME.fullmatch(str(text or "").strip())
        costs = [price(i) for i in self.items]
        if m is None or len(costs) < 2 or None in costs:
            return None
        low = m.group(1) in ("最便宜", "价格最低", "最低价", "价钱最低")
        best = (min if low else max)(costs)
        return (self.items[costs.index(best)], best, "最便宜" if low else "最贵") if costs.count(best) == 1 else None

    def order(self) -> str:
        """这一屏的价钱是怎么排的："up" 从低到高 / "down" 从高到低 / "" 看不出来（夹着广告、认错一两个不要紧）。"""
        costs = [c for c in map(price, self.items) if c is not None]
        pairs = [(a, b) for i, a in enumerate(costs) for b in costs[i + 1:] if a != b]
        if len(costs) < 4 or len(pairs) < 4:
            return ""
        up = sum(a < b for a, b in pairs) / len(pairs)
        return "up" if up >= 0.8 else "down" if up <= 0.2 else ""

    def near(self, label: str, x: int, y: int, reach: int = 130) -> bool:
        """这个位置附近真的写着 label。"""
        key = ocr._norm(label)
        if len(key) < 1:
            return False
        for s in self.segs:
            n = ocr._norm(s.text)
            if (key[:8] in n or len(n) >= 2 and n in key) and sum(ocr._gap((x, y), s.box)) <= reach:
                return True
        return False

    def lines(self) -> List[Tuple[str, str]]:
        """屏幕上每一段字和它的位置（norm1000）：按读音找名字用。"""
        w, h = self.size
        return [(f"@ {s.center[0] * 1000 // w} {s.center[1] * 1000 // h}", s.text) for s in self.segs if len(s.text) >= 2]

    def prompt(self, full: bool = True) -> str:
        """写给模型看的。full=False 只写数好的条目（有截图时用，免得它数错）。"""
        w, h = self.size
        at = lambda p: f"{p[0] * 1000 // w} {p[1] * 1000 // h}"
        out = []
        if self.items:
            out.append("一格一格排着的条目（从左到右、从上到下数，用户说第几个就按这个数）：")
            out += [f"第{i}个 {it.title[:34]}{('｜' + it.more[:30]) if it.more else ''} @ {at(it.at)}" for i, it in enumerate(self.items[:30], 1)]
            if full:
                out.append("其他文字：")
        if not full:
            return "\n".join(out)
        inside = {id(s) for it in self.items[:30] for s in getattr(it, "_segs", ())}
        rest = [s for s in self.segs if id(s) not in inside][:MAX_LINES]
        return "\n".join(out + [f"{s.text[:60]} @ {at(s.center)}" for s in rest])


def split(lines: Sequence[ocr.Line]) -> List[Seg]:
    """一行里隔得开的拆成几段；从上到下、从左到右排好。"""
    out: List[Seg] = []
    for ln in lines:
        run: List[Tuple[str, Box]] = []
        for w in list(ln.words) + [None]:
            if w is None or run and w[1][0] - run[-1][1][2] > 1.1 * max(12, ln.box[3] - ln.box[1]):
                text = ""
                for i, (t, b) in enumerate(run):
                    words = text and text[-1].isascii() and text[-1].isalpha() and t[:1].isascii() and t[:1].isalpha()
                    # “¥9.9 300+人付款”挨得近，粘在一起会读成 9.9300
                    apart = i and text[-1].isdigit() and t[:1].isdigit() and b[0] - run[i - 1][1][2] > 0.6 * max(12, ln.box[3] - ln.box[1])
                    text += (" " if words or apart else "") + t
                if ocr._norm(text):
                    out.append(Seg(text, ocr.union([b for _, b in run])))
                run = []
            if w is not None:
                run.append(w)
    out.sort(key=lambda s: (s.box[1], s.box[0]))
    rows: List[List[Seg]] = []
    for s in out:
        if rows and s.center[1] - rows[-1][0].center[1] <= 0.6 * (rows[-1][0].box[3] - rows[-1][0].box[1]):
            rows[-1].append(s)
        else:
            rows.append([s])
    return [s for r in rows for s in sorted(r, key=lambda s: s.box[0])]


def _rows(segs: Sequence[Seg]) -> List[List[Seg]]:
    """同一高度、左边等距排开的几段（一排卡片的标题 / 价格 / 店名）。"""
    rows: List[List[Seg]] = []
    for s in segs:
        h = s.box[3] - s.box[1]
        for r in rows:
            k = r[0].box[3] - r[0].box[1]
            if abs(r[0].center[1] - s.center[1]) <= 0.5 * k and 0.65 <= h / max(1, k) <= 1.55:
                r.append(s)
                break
        else:
            rows.append([s])
    return [sorted(r, key=lambda s: s.box[0]) for r in rows if len(r) >= 3]


def _step(row: Sequence[Seg]) -> Optional[Tuple[int, float]]:
    """(第一格的左边, 一格多宽)：允许中间漏认一两格；不等距返回 None。"""
    xs = [s.box[0] for s in row]
    gaps = [b - a for a, b in zip(xs, xs[1:])]
    unit = min(gaps, default=0)
    h = statistics.median(s.box[3] - s.box[1] for s in row)
    if unit < 5 * h:
        return None
    if any(abs(g - round(g / unit) * unit) > max(0.9 * h, 0.06 * g) for g in gaps):
        return None
    return xs[0], (xs[-1] - xs[0]) / max(1, round((xs[-1] - xs[0]) / unit))


def grid(segs: Sequence[Seg]) -> List[Item]:
    """一格一格排着的卡片（商品、视频、文章），按人数数的顺序；没有或拿不准返回 []。"""
    found = []
    for row in _rows([s for s in segs if len(ocr._norm(s.text)) >= 2]):
        st = _step(row)
        if st is not None:
            found.append((row, st))
    groups: List[dict] = []
    for row, (x0, unit) in found:
        for g in groups:
            if abs(unit - g["unit"]) <= 0.05 * g["unit"]:       # 格子一样宽就是同一片：标题靠左、店名靠右也算一格里的
                g["rows"].append(row)
                g["x0"] = min(g["x0"], x0)
                break
        else:
            groups.append({"x0": x0, "unit": unit, "rows": [row]})
    best = []
    for g in groups:
        x0, unit = g["x0"], g["unit"]
        bands: List[List[List[Seg]]] = []       # 一排卡片 = 挨得近的几行字；隔着图片的是下一排
        for row in sorted(g["rows"], key=lambda r: r[0].box[1]):
            h = row[0].box[3] - row[0].box[1]
            if bands and row[0].box[1] - bands[-1][-1][0].box[3] <= 2.6 * h:
                bands[-1].append(row)
            else:
                bands.append([row])
        cards: List[Item] = []
        right = max(s.box[0] for row in g["rows"] for s in row) + unit
        for k, band in enumerate(bands):
            cells: dict = {}
            top, bottom = band[0][0].box[1] - 6, max(s.box[3] for s in band[-1]) + 6
            floor = bands[k + 1][0][0].box[1] - 6 if k + 1 < len(bands) else 1 << 30
            for s in sorted(segs, key=lambda s: s.box[1]):      # 紧挨着往下的几行（价格、店名左右各一个，不等距）也是这格里的
                if x0 - 8 <= s.box[0] < right and bottom < s.center[1] < floor and s.box[1] - bottom <= 1.4 * (s.box[3] - s.box[1]) and s.box[3] - top < 12 * (s.box[3] - s.box[1]):
                    bottom = s.box[3] + 6
            for s in segs:
                if top <= s.center[1] <= bottom:
                    n = (s.box[0] - x0 + 0.06 * unit) // unit
                    if n >= 0:
                        cells.setdefault(int(n), []).append(s)
            got = []
            for n in sorted(cells):
                cell = cells[n]
                head = next((s for s in cell if len(ocr._norm(s.text)) >= 4 and not re.match(r"[¥￥\d.]+", s.text)), None)
                if head is None:
                    continue
                it = Item(head.text, " ".join(s.text for s in cell if s is not head)[:60], head.center)
                it._segs = cell
                got.append(it)
            if len(got) >= 3:
                cards += got
        rich = sum(1 for c in cards if c.more or len(ocr._norm(c.title)) >= 8)
        if len(cards) >= 3 and rich >= 0.6 * len(cards):       # 只有短短一行的是导航栏，不是条目
            best.append((len(cards) * unit, cards))
    best.sort(key=lambda b: -b[0])
    if not best or len(best) > 1 and best[1][0] > 0.5 * best[0][0]:
        return []
    return best[0][1]


def analyze(frame, lines: Sequence[ocr.Line], ms: float = 0.0) -> Page:
    segs = split(lines)
    return Page(frame.window_title or "", (frame.width, frame.height), segs, grid(segs), thumbnail_gray(frame.pixels), ms)
