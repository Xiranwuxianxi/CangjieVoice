"""输入框旁边写着的字，就是它的名字。

很多网页（力扣注册页就是）没把“用户名”三个字跟输入框连起来，系统交上来的框没有名字，“用户名填小明”就对不上，只好截图问模型，一等好几秒。
眼睛看得出来，是因为字就在框的左边、上面、里面；这里照着位置把字认给框，三个系统共用。只算位置，不碰系统，不认字。

    named(控件, 文字, 圈起来的一块)      文字、块都是 (字, (左, 上, 宽, 高))，跟控件用同一种坐标

原来就有像样名字的一个字都不改。系统交不出文字的，拿认字的结果来也行：named([*表, *表.masked], from_segs(page.segs))，再重新装成 ElementTable。
"""
from __future__ import annotations

import re
import statistics
from bisect import bisect_left, bisect_right
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .protocol import INPUT_ROLES, UIElement

Box = Tuple[int, int, int, int]      # 左 上 宽 高
Text = Tuple[str, Box]
TICKS = frozenset({"radio", "checkbox"})
FIELDS = INPUT_ROLES | TICKS
_SOLID = frozenset({"button", "link", "tab", "menuitem"})      # 这些里面的字是它们自己的，不是旁边框的名字
NAME_MAX = 80

# 这些不算名字：等于没说，或者是程序自己编的号、举的例子
_PLAIN = re.compile(
    r"(?:请|点击)?(?:输入|填写|选择|录入)(?:内容|文字|文本)?|(?:单行|多行|文本|文字|输入|编辑|下拉|选择|复选|单选|列表|组合|勾选|日期)+(?:输入|选择|列表)?(?:框|按钮|区域|域|区)|"
    r"(?:单行|多行)?文本|必填项?|选填|可选|无|(?:please )?(?:enter|type|select|choose|input)(?: (?:here|text|one|an option|a value|option|value|something))?|"
    r"(?:text|edit|input|search|combo|list|check|radio|select|drop ?down)[ -]?(?:box|field|area|input|button)?|field|option|on|off|true|false|required|optional|"
    r"none|null|undefined|untitled|unnamed|value|placeholder|your answer|您的回答|你的回答", re.I)
_CODE_ID = re.compile(
    r"(?:input|text|txt|field|edit|ctl|control|el|id|mui|react|rc|form|textbox|textfield|ember|radix|headlessui|select|checkbox|radio|box|combobox|widget|comp|component)"
    r"(?:[-_:.$][\w\-:.$]*|\d[\w\-:.$]*)|:\w+:|\{?[0-9a-f]{8}-[0-9a-f-]{13,}\}?", re.I)
_SAMPLE = re.compile(
    r"[^\s@]+@[^\s@]+\.\w+|https?(?::.*)?|[\dx*\-\s()+/.:,#$¥￥%]+|(?:y{2,4}|年)[-/. 年]*(?:m{1,2}|月)[-/. 月]*(?:d{1,2}|日)[日 ]*(?:h.*)?|(?:m{1,2}|d{1,2})[-/. ]*(?:m{1,2}|d{1,2})[-/. ]*y{2,4}|"
    r"(?:例如?|比如|示例|如|e\.?g\.?|for example|ex)\s*[.:：,，].*", re.I)
_ADDED = r"(?:必填|选填|可选|必选|非必填|可多选|多选|单选|required|optional)项?"
_TAIL = re.compile(rf"\s*[（(\[【]\s*{_ADDED}\s*[)）\]】]\s*$|(?<=[\u4e00-\u9fff])\s*(?:必填|选填)$|\s+(?:required|optional)$", re.I)
_HEAD = re.compile(rf"^\s*[（(\[【]\s*{_ADDED}\s*[)）\]】]\s*", re.I)
# 出错、要求、字数这些提醒，不是名字
_NOTE = re.compile(
    r"不能为空|不可为空|不得|格式(?:不|有|错)|(?:错误|有误)[!！。]?$|不正确|不一致|不匹配|已被|已存在|已注册|未通过|至少|最多|不少于|不超过|个?字符|位以[上内]|仅支持|仅限|支持.{0,8}格式|^(?:提示|注意?|说明|温馨提示)[:：]|"
    r"\binvalid\b|\bincorrect\b|\bmust\b|\bis required|can(?:'|’|no)t be|\bat (?:least|most)\b|\bcharacters?\b|already (?:taken|in use|exists|registered)|n(?:o|')t match|\bplease (?:enter|provide|fill) (?:a )?valid|we(?:'|’)ll never|^\d+\s*/\s*\d+$", re.I)
# 框里的灰字：叫人怎么填的、举例子的。旁边清清楚楚写着名字，就不用它
_HOW = re.compile(r"^(?:请|输入|填写|填入|选择|点击|例如?[:：，,\s]|比如|示例|如[:：])|^(?:please|enter|type|select|choose|pick|input|fill|provide|e\.?g\.?|for example)\b|\d+\s*[-~～至到]\s*\d+\s*(?:位|个?字|characters?)|^(?:不超过|限)?\s*\d+\s*(?:位|个?字)", re.I)
_TALK = re.compile(r"消息|评论|弹幕|说点|说说|想说|问点|有问题|提问|回复|搜|查找|search|find\b|message|comment|repl(?:y|ies)|\bask\b", re.I)      # 聊天、搜索：旁边的字不是名字
# 灰字自己就像个名字（“手机号”“Full name”）
_NOUN = re.compile(r"(?:名|名字|名称|姓名|账[号户]|帐[号户]|手机号?码?|电话|号码?|邮箱|邮件|密码|口令|验证码|地址|公司|单位|学校|专业|职位|日期|生日|年龄|性别|城市|省份?|国家|备注|标题|主题|内容|编号|证件|身份证|邮编|网址|微信|qq|金额|数量|价格)$|"
                   r"\b(?:name|e-?mail(?: address)?|phone(?: number)?|mobile|password|user ?name|address|city|country|state|company|school|title|subject|zip(?: code)?|code|date|account|amount|notes?)$", re.I)
_TITLE = re.compile(r"(?:登[录陆]|注册|找回|重置)$|^欢迎|\b(?:sign|log) ?(?:in|up)\b|^(?:register|welcome|create)", re.I)      # 写在第一个框上面的：这张表是干什么的
_ASK = re.compile(r"请|please |enter |select |choose |type ", re.I)
_JOIN = frozenset({"或", "或者", "or", "和", "与", "and", "第", "共"})
_TO = frozenset({"至", "到", "to"})      # “从 [ ] 到 [ ]”里是名字，“时间 [ ] 到 [ ]”里不是
_UNIT = re.compile(r"[年月日号时分秒点周岁元角万个件人天次斤克米]|小时|分钟|公斤|千克|厘米|平方米|万元|kg|cm|mm|km|usd|rmb|cny|years?|months?|days?|hours?|min(?:ute)?s?", re.I)
_FIND = re.compile(r"搜索|搜一?下?|搜|search|百度一下", re.I)
_LETTER = re.compile(r"[^\W\d_]")


def clean(text: str) -> str:
    """“* 姓名（必填）：” → “姓名”。"""
    s, was = re.sub(r"\s+", " ", str(text or "")).strip(), None
    while s != was:
        was, s = s, _HEAD.sub("", _TAIL.sub("", s.strip(" *＊•·✱:："))).strip()
    return "" if re.fullmatch(_ADDED, s, re.I) else s[:NAME_MAX]


def useless(name: str) -> bool:
    """这个名字等于没有：空的、“输入框”“text”、程序编的号、“138xxxx”这样的例子。"""
    s = str(name or "").strip(" *＊:：.。…-—_|/\\<>()（）[]【】\"'")
    return not s or not _LETTER.search(s) or bool(_PLAIN.fullmatch(s) or _CODE_ID.fullmatch(str(name).strip()) or _SAMPLE.fullmatch(s))


def _stand_in(e: UIElement) -> float:
    """现在的名字其实是框里的灰字：旁边的字要多像（_costs 的分）才换掉它。0 是不换：它本来就是名字。"""
    s = clean(e.name)
    if _TALK.search(s) or e.multiline and e.bounds[3] > 200:
        return 0
    if _HOW.search(s) or _NOTE.search(s):
        return 1.3
    return 0 if not e.hint or s != clean(e.hint) else 0.45 if _NOUN.search(s) else 1.1


def from_segs(segs) -> List[Text]:
    """认字认出来的那些行（page.Seg，左上右下）→ named() 要的样子。"""
    return [(s.text, (s.box[0], s.box[1], s.box[2] - s.box[0], s.box[3] - s.box[1])) for s in segs]


def _width(s: str) -> int:
    return sum(2 if ord(c) > 0x2E7F else 1 for c in s)


def _mid(b: Box) -> Tuple[float, float]:
    return b[0] + b[2] / 2, b[1] + b[3] / 2


def _inside(p: Tuple[float, float], b: Box) -> bool:
    return b[0] <= p[0] <= b[0] + b[2] and b[1] <= p[1] <= b[1] + b[3]


class _T:
    """一小段字。"""
    __slots__ = ("raw", "text", "box", "taken", "note", "label", "colon", "wide", "right", "low", "cx", "cy")

    def __init__(self, raw: str, box: Box):
        self.raw, self.box, self.taken = raw, box, False
        self.text = clean(raw)
        self.colon = raw.rstrip(" *＊").endswith((":", "："))
        self.wide = _width(self.text)
        self.note = bool(_NOTE.search(self.text)) or self.wide > 90 or self.wide > 24 and self.text.endswith(("。", ".", "！", "!"))
        self.right, self.low = box[0] + box[2], box[1] + box[3]
        self.cx, self.cy = _mid(box)
        # 能当输入框的名字：不是符号、“+86”、“至”这种夹在中间的
        self.label = bool(self.text) and not useless(self.text) and not _UNIT.fullmatch(self.text) and self.text.lower() not in _JOIN


def _pieces(texts: Iterable[Text], u: float) -> List[_T]:
    """同一行挨着的几小段接成一段（“用户名”“*”，“姓名”“/”“昵称”）；同一处报了两遍的留一份。"""
    out: List[_T] = []
    rows: List[List[Text]] = []
    for t in sorted(texts, key=lambda t: t[1][1] + t[1][3] / 2):
        if rows and abs(_mid(t[1])[1] - _mid(rows[-1][0][1])[1]) <= 0.35 * min(t[1][3], rows[-1][0][1][3]):
            rows[-1].append(t)
        else:
            rows.append([t])
    for row in rows:
        now: Optional[Text] = None
        for raw, b in sorted(row, key=lambda t: (t[1][0], -t[1][2])):
            if now is None:
                now = (raw, b)
                continue
            old, a = now
            gap = b[0] - (a[0] + a[2])
            if gap < -0.5 * min(a[2], b[2]) and (raw.strip() in old or old.strip() in raw):      # 外面一层、里面一层说的是同一句
                now = (old, a) if len(old) >= len(raw) else (raw, b)
            elif -0.3 * u <= gap <= 0.4 * u and 0.6 <= a[3] / max(1, b[3]) <= 1.7 and not old.rstrip().endswith((":", "：")):
                x, y = a[0], min(a[1], b[1])
                now = (old + (" " if gap > 0.15 * u and _LETTER.search(raw) else "") + raw, (x, y, max(a[0] + a[2], b[0] + b[2]) - x, max(a[1] + a[3], b[1] + b[3]) - y))
            else:
                out.append(_T(*now))
                now = (raw, b)
        if now is not None:
            out.append(_T(*now))
    return out


class _Page:
    """要找名字的框附近那一片：字、框，和它们谁挡着谁。"""

    def __init__(self, els: Sequence[UIElement], texts: Sequence[Text], need: Sequence[UIElement]):
        hs = [t[1][3] for t in texts if t[1][3] > 0] or [e.bounds[3] for e in need]
        self.u = u = min(max(8.0, statistics.median(hs)), 1.3 * min(max(8, e.bounds[3]) for e in need) if any(e.role in INPUT_ROLES for e in need) else 60.0)
        near = [(e.bounds[0] - 60 * u, e.bounds[1] - 6 * u, e.bounds[0] + e.bounds[2] + 60 * u, e.bounds[1] + e.bounds[3] + 6 * u) for e in need]
        top, low = min(n[1] for n in near), max(n[3] for n in near)
        some = [t for t in texts if t[1][2] > 0 and t[1][3] > 0 and top <= t[1][1] + t[1][3] and t[1][1] <= low and str(t[0]).strip()]
        if len(some) > 60:      # 字多的页面，离得远的先不看
            ys = sorted((n[1], n[3]) for n in near)
            keep, spans = [], []
            for a, b in ys:
                if spans and a <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], b)
                else:
                    spans.append([a, b])
            starts = [s[0] for s in spans]
            for t in some:
                i = bisect_right(starts, t[1][1] + t[1][3]) - 1
                if i >= 0 and t[1][1] <= spans[i][1]:
                    keep.append(t)
            some = keep
        self.solid = [e for e in els if e.role in FIELDS or e.role in _SOLID]      # 当中隔着它们，就不是一家的
        shut = sorted((e.bounds for e in els if e.role in _SOLID and top <= e.bounds[1] + e.bounds[3] and e.bounds[1] <= low), key=lambda b: b[1])
        tall, starts = max((b[3] for b in shut), default=0), [b[1] for b in shut]
        free = []
        for t in some:
            m = _mid(t[1])
            if not any(_inside(m, b) and b[3] < 6 * u for b in shut[bisect_left(starts, m[1] - tall):bisect_right(starts, m[1])]):
                free.append(t)
        self.texts = sorted(_pieces(free, u), key=lambda t: t.cy)
        self.cys = [t.cy for t in self.texts]
        if not any(t.text.lower() in ("从", "自", "from") for t in self.texts):
            for t in self.texts:
                t.label = t.label and t.text.lower() not in _TO
        self.gray: Dict[int, float] = {}      # 名字是灰字的框 → 旁边的字要多像
        self.solid.sort(key=lambda e: e.bounds[1])
        self.tops, self.tallest = [e.bounds[1] for e in self.solid], max((e.bounds[3] for e in self.solid), default=0)

    def band(self, lo: float, hi: float) -> List[_T]:
        return self.texts[bisect_left(self.cys, lo):bisect_right(self.cys, hi)]

    def things(self, lo: float, hi: float) -> List[UIElement]:
        """上下落在这一段里的控件。"""
        return [e for e in self.solid[bisect_left(self.tops, lo - self.tallest):bisect_right(self.tops, hi)] if e.bounds[1] + e.bounds[3] > lo]

    def between(self, x0: float, x1: float, y: float, skip=(), ticks: bool = True) -> bool:
        """这一行上，x0 到 x1 当中有没有别的控件。"""
        return any(e not in skip and x0 < e.bounds[0] + e.bounds[2] / 2 < x1 and (ticks or e.role not in TICKS) for e in self.things(y, y + 1))


def _rows(items: Sequence[UIElement], slack: float) -> List[List[UIElement]]:
    rows: List[List[UIElement]] = []
    for e in sorted(items, key=lambda e: _mid(e.bounds)[1]):
        if rows and abs(_mid(e.bounds)[1] - _mid(rows[-1][0].bounds)[1]) <= slack:
            rows[-1].append(e)
        else:
            rows.append([e])
    return [sorted(r, key=lambda e: e.bounds[0]) for r in rows]


# ---------------------------------------------------------------- 单选、勾选

def _tick_names(p: _Page, ticks: List[UIElement], need: set) -> None:
    """圆圈、方块的字多半在右边；整行都写在左边的（“男○ 女○”）也认，右边一溜开关的认同一行最左边的字。"""
    u, prev = p.u, []
    for row in _rows(ticks, 0.6 * u):
        right: Dict[int, _T] = {}
        left: Dict[int, _T] = {}
        for i, e in enumerate(row):
            x, y, w, h = e.bounds
            cy = y + h / 2
            for t in p.band(cy - 3 * u, cy + 3 * u):
                if t.taken or not t.text or not (abs(t.cy - cy) <= 0.6 * max(u, h) or t.box[3] > 1.6 * u and t.box[1] - 0.4 * u <= cy <= t.low):
                    continue
                if -0.3 * u <= t.box[0] - (x + w) <= 2.2 * u and not p.between(x + w, t.box[0], cy, (e,)) and (i not in right or t.box[0] < right[i].box[0]):
                    right[i] = t
                if -0.3 * u <= x - t.right <= 2.2 * u and not p.between(t.right, x, cy, (e,)) and (i not in left or t.right > left[i].right):
                    left[i] = t
        want = [i for i, e in enumerate(row) if id(e) in need]
        side = left if sum(i in left for i in want) > sum(i in right for i in want) else right
        for i in want:
            e, t = row[i], side.get(i)
            x, y, w, h = e.bounds
            cx, cy = x + w / 2, y + h / 2
            if t is None and side is left:
                t = right.get(i)
            if t is None and e.role == "checkbox" and not any(o is not e for o in row):      # 设置页：字在最左边，开关在最右边
                t = max((t for t in p.band(cy - 1.2 * u, cy + 1.2 * u) if not t.taken and not t.note and t.label and 0 <= x - t.right <= 60 * u and not p.between(t.right, x, cy, (e,))),
                        key=lambda t: (t.right > x - 60 * u, -t.box[0], -t.cy), default=None)
            if t is None:      # 打分的一排：字在圆圈的正上方、正下方
                t = min((t for t in p.band(y - 2.2 * u, y + h + 2.2 * u) if not t.taken and t.text and abs(t.cx - cx) <= 0.8 * u and t.box[2] <= 8 * u and (t.low <= y + 0.3 * u or t.box[1] >= y + h - 0.3 * u)),
                        key=lambda t: abs(t.cy - cy), default=None)
            if t is not None and not t.taken:
                e.name, t.taken = t.text, True
                need.discard(id(e))
            elif len(row) > 1:      # 表格式的一排排：字只写在最上面那一排
                same = next((o for o in prev if abs(_mid(o.bounds)[0] - cx) <= 0.5 * u and o.name), None)
                if same is not None:
                    e.name = same.name
                    need.discard(id(e))
        prev = row


def _groups(p: _Page, ticks: List[UIElement], frames: Sequence[Text], fields: List[UIElement]) -> None:
    u, runs = p.u, []
    boxes = [f.bounds for f in fields]
    framed = [(f[1][2] * f[1][3], clean(f[0]), f[1]) for f in frames if not useless(clean(f[0])) and not any(_inside(_mid(b), f[1]) for b in boxes)]
    # 表格的一格也会报上来，名字是把里面的字连起来（“男 女”），那不是问题
    framed = [f for f in framed if not all(clean(e.name) in f[1] for e in ticks if _inside(_mid(e.bounds), f[2]))]
    for e in ticks:      # 网页自己圈好的（fieldset、radiogroup）最准；圈里还有输入框的是整张表，不是这一问
        hit = min((f for f in framed if _inside(_mid(e.bounds), f[2]) and f[1] != clean(e.name)), default=None, key=lambda f: f[0])
        if hit is not None and not e.group:
            e.group = hit[1]
    free = lambda t: not t.taken and not t.note and t.label      # noqa: E731
    for row in _rows(ticks, 0.6 * u):
        run: List[UIElement] = []
        for e in row:
            if run:
                a, cy = run[-1].bounds, _mid(e.bounds)[1]
                if run[-1].role != e.role or p.between(a[0] + a[2], e.bounds[0], cy, (e, run[-1])) or \
                        any(free(t) and a[0] + a[2] <= t.cx <= e.bounds[0] for t in p.band(cy - 0.7 * u, cy + 0.7 * u)):
                    runs.append(run)
                    run = []
            run.append(e)
        runs.append(run)
    asked: Dict[int, str] = {}
    lows = [max(e.bounds[1] + e.bounds[3] for e in r) for r in runs]
    follows = lambda i, j: runs[i][0].role == runs[j][0].role and abs(runs[i][0].bounds[0] - runs[j][0].bounds[0]) <= 1.5 * u and -0.5 * u <= runs[j][0].bounds[1] - lows[i] <= 2.4 * u      # noqa: E731
    for j, run in enumerate(runs):
        x, y, _, h = run[0].bounds
        cy, end = y + h / 2, max(e.bounds[0] + e.bounds[2] for e in run)
        side = [t for t in p.band(cy - 0.9 * u, cy + 0.9 * u) if free(t) and -0.3 * u <= x - t.right <= 18 * u and not p.between(t.right, x, cy, run)]
        got = max(side, key=lambda t: t.right, default=None)
        above = next((i for i in range(j - 1, -1, -1) if follows(i, j)), None)
        alone = len(run) == 1 and run[0].role == "checkbox" and above is None and not any(follows(j, k) for k in range(j + 1, min(len(runs), j + 6)))
        if got is None and not alone:      # 单独一个“记住我”不属于哪一问，别去上面找
            for t in sorted(p.band(y - 3 * u, y), key=lambda t: -t.low):
                if free(t) and -0.4 * u <= y - t.low <= 2.2 * u and x - 2.5 * u <= t.box[0] <= end:
                    hides = [e for e in p.things(t.low, y) if e not in run and e.bounds[0] < max(t.right, end) and e.bounds[0] + e.bounds[2] > min(x, t.box[0]) and e.bounds[1] >= t.cy]
                    owner = [e for e in p.things(t.cy, t.cy + 1) if e.role in INPUT_ROLES and 0 <= e.bounds[0] - t.right <= 18 * u]
                    if not hides and not owner:
                        got = t
                        break
        name = got.text if got is not None else asked.get(above, "") if above is not None else ""
        if got is not None:
            got.taken = True
        asked[j] = name or next((e.group for e in run if e.group), "")
        for e in run:
            e.group = e.group or name


# ---------------------------------------------------------------- 输入框

def _costs(p: _Page, e: UIElement) -> List[Tuple[float, str, _T]]:
    """这个框的名字可能是哪几段字：(多不像, 在哪边, 字)。以一行字的高度为尺子，放大缩小都一样算。"""
    u, (x, y, w, h) = p.u, e.bounds
    cy, low = y + h / 2, y + h
    tall = h > 2.8 * u
    out, over = [], []
    for t in p.band(y - 4 * u, low + 0.3 * u):
        if t.taken or t.note or not t.label or t.box[3] > 3.4 * u or e.hint and t.text == clean(e.hint):
            continue
        if id(e) in p.gray and (t.wide > 24 or t.text.endswith(("。", "！", "!", ".", "？", "?")) or _inside((t.cx, t.cy), e.bounds) or re.search(r"\+\d", t.raw)):
            continue
        soft = 0.7 if _ASK.match(t.text) else -0.15 if t.colon else 0.0
        gap = x - t.right
        if -0.4 * u <= gap <= 18 * u and (y - 0.3 * u <= t.cy <= low if tall else abs(t.cy - cy) <= max(0.7 * u, 0.55 * h)):
            if not p.between(t.right, x, t.cy, (e,)):
                before = [o for o in p.things(t.cy, t.cy + 1) if o is not e and o.bounds[0] + o.bounds[2] <= t.box[0] + 0.3 * u]
                close = min((t.box[0] - (o.bounds[0] + o.bounds[2]) for o in before), default=1e9)
                out.append((0.2 + 0.12 * max(0, gap) / u + 0.1 * abs(t.cy - cy) / u * (not tall) + (0.3 if close < 0.6 * gap else 0) + soft, "left", t))
            continue
        gap = y - t.low
        if -0.9 * u <= gap <= 2.6 * u and t.cy < y + 0.3 * u:
            if x - 2.6 * u <= t.box[0] <= x + max(0.5 * w, 2 * u) or abs(t.cx - (x + w / 2)) <= u:
                mine = [o for o in p.things(t.low, y - 1) if o is not e and o.bounds[1] >= t.cy and o.bounds[0] < t.right and o.bounds[0] + o.bounds[2] > t.box[0]] if gap > 1 else []
                if not mine:
                    up = [t.box[1] - (o.bounds[1] + o.bounds[3]) for o in p.things(t.box[1] - 2.5 * u, t.box[1]) if o is not e and o.role in INPUT_ROLES and o.bounds[1] + o.bounds[3] <= t.cy
                          and o.bounds[0] < t.right and o.bounds[0] + o.bounds[2] > t.box[0]]      # 离上面那个框更近的，是上面那个框的提醒
                    big = 1.2 if t.box[3] >= 1.45 * u and t.box[2] >= 0.3 * t.wide * t.box[3] else 0      # 只有一行却高出一截的是大标题
                    row = any(o is not e and o.role in INPUT_ROLES and -0.4 * u <= o.bounds[0] - t.right <= 1.2 * u for o in p.things(t.cy, t.cy + 1))      # 紧挨着右边就有个框：是那个框的
                    over.append((0.8 * row + 0.5 + 0.35 * max(0.0, gap) / u + 0.15 * min(6.0, abs(t.box[0] - x) / u) + (1.5 if up and min(up) < 0.8 * gap else 0) + big + soft, "above", t))
            continue
        if x - 0.4 * u <= t.box[0] and t.right <= x + w + 0.4 * u and y <= t.cy <= low and t.box[0] <= x + max(0.3 * w, 2 * u) and t.text != clean(e.value)[:NAME_MAX]:
            if e.role != "combobox" and (not tall or t.cy - y < 1.6 * u or abs(t.cy - cy) <= 0.5 * u):      # 贴着上边写的，多半是已经打进去的内容
                out.append(((0.6 if abs(t.cy - cy) <= 0.5 * u else 2.3 if tall else 0.8) + soft, "inside", t))
            elif e.role == "combobox":
                out.append((2.5 + soft, "inside", t))      # 下拉里面的字多半是现在选着的
    if h > 4 * u and all(y - c[2].low > 1.1 * u for c in over):      # 聊天的大输入框，上面隔一截的是别人说的话
        over = []
    if len(over) > 1:      # 名字、说明、框，从上往下：说明长、名字短
        over.sort(key=lambda c: -c[2].low)
        a, b = over[0][2], over[1][2]
        if a.wide > 16 and a.wide > 2 * b.wide and b.box[3] <= 1.25 * a.box[3] and a.box[1] - b.low <= 0.8 * u:
            over[0] = (over[0][0] + 1.0, *over[0][1:])
    return out + over


def _field_names(p: _Page, need: List[UIElement], most: Dict[int, float]) -> set:
    """一段字只给一个框，最像的先挑；整页多数是左边写字还是上面写字，拿不准的跟着多数。返回认上了的。"""
    cand = [(c, side, t, e) for e in need for c, side, t in _costs(p, e)]
    votes = Counter(side for side, _ in {(side, id(e)) for c, side, _, e in cand if c <= 1.9})
    lead = votes.most_common(2)
    if p.gray:      # 几个框里只有它上面有字：那是这张表的标题
        up = {id(e) for c, side, _, e in cand if side == "above" and c <= 1.9}
        cand = [c for c in cand if not (id(c[3]) in p.gray and c[1] == "above" and (_TITLE.search(c[2].text) and not _NOUN.search(c[2].text) or len(need) > 1 and up == {id(c[3])}))]
    best = lead[0][0] if lead and lead[0][1] >= 2 and (len(lead) == 1 or lead[0][1] > lead[1][1]) else ""
    done = set()
    find = {}
    for e in need:      # 紧挨着“搜索”按钮的
        x, y, w, h = e.bounds
        if e.role in ("searchbox", "search") or any(o.role == "button" and -0.5 * h <= o.bounds[0] - (x + w) <= 1.2 * p.u and _FIND.fullmatch(clean(o.name)) for o in p.things(y + h / 2, y + h / 2 + 1)):
            find[id(e)] = True
    for c, side, t, e in sorted(cand, key=lambda c: c[0] - 0.4 * (c[1] == best)):
        if id(e) in done or t.taken or c - 0.4 * (side == best and id(e) not in p.gray) > most[id(e)] or id(e) in find and c > (0.35 if side == "left" else 0.75):
            continue
        e.name, t.taken = t.text, True
        done.add(id(e))
    for e in need:
        if id(e) in find and id(e) not in done and id(e) not in p.gray:
            e.name = "搜索"
            done.add(id(e))
    return done


def _wrapped(p: _Page, need: List[UIElement], done: set) -> None:
    """一行接一行排下去的（“第6项 [ ] 第7项 [ ]”），排不下就折行：名字留在上一行末尾，框到了下一行开头。"""
    u = p.u
    for e in need:
        x, y, w, h = e.bounds
        cy = y + h / 2
        if id(e) in done or e.role not in INPUT_ROLES or p.between(-1e9, x, cy, (e,)) or any(t.right <= x + 0.3 * u for t in p.band(cy - 0.7 * u, cy + 0.7 * u)):
            continue
        last = max((t for t in p.band(y - 1.8 * u, y + 0.2 * u) if t.box[0] > x + w), key=lambda t: t.right, default=None)
        if last is None or last.taken or last.note or not last.label or p.between(last.right, 1e9, last.cy):
            continue
        line = [o for o in p.things(last.cy, last.cy + 1) if o.role in INPUT_ROLES and o.bounds[0] + o.bounds[2] <= last.box[0] + 0.3 * u]
        if len(line) < 2:      # 一行才一个框的，后面跟着的字多半是说明
            continue
        before = max(line, key=lambda o: o.bounds[0])
        mate = max((t for t in p.band(last.cy - 0.5 * u, last.cy + 0.5 * u) if t.right <= before.bounds[0] + 0.3 * u), key=lambda t: t.right, default=None)
        if mate is not None and mate.text == before.name and before.bounds[0] - mate.right <= u:      # 前一个框就是这么跟着它的名字的
            e.name, last.taken = last.text, True
            done.add(id(e))


def _share(p: _Page, fields: List[UIElement], need: List[UIElement], done: set) -> None:
    """一个名字管好几个框：“出生日期 [ ]年[ ]月[ ]日”“电话 [区号]-[号码]”。外面一层、里面一层的，两层同名。"""
    u, blank = p.u, {id(e) for e in need} - done
    for e in need:
        x, y, w, h = e.bounds
        for o in fields:
            if o is not e and _inside(_mid(o.bounds), e.bounds) and o.bounds[2] <= w + 4 and o.bounds[3] <= h + 4 or o is not e and _inside(_mid(e.bounds), o.bounds) and o.bounds[3] <= 4 * u:
                if id(e) in blank and id(o) not in blank and o.role in INPUT_ROLES:
                    e.name = o.name
                    blank.discard(id(e))
                    break
    if not blank:
        return

    def unit(e: UIElement) -> str:
        x, y, w, h = e.bounds
        cy = y + h / 2
        return next((t.text for t in p.band(cy - 0.7 * u, cy + 0.7 * u) if -0.2 * u <= t.box[0] - (x + w) <= 0.8 * u and _UNIT.fullmatch(t.text)), "")

    for row in _rows(fields, 0.5 * u):
        i = 0
        while i < len(row):
            j = i + 1
            while j < len(row) and id(row[j]) in blank and row[j].bounds[0] - (row[j - 1].bounds[0] + row[j - 1].bounds[2]) <= 3 * u:
                j += 1
            run = row[i:j]
            if len(run) > 1 or id(run[0]) in blank:
                head, units = "" if id(run[0]) in blank else run[0].name, [unit(e) for e in run]
                for n, (e, k) in enumerate(zip(run, units)):
                    if (id(e) in blank or id(e) in done and len(run) > 1 and all(units)) and (head or k):
                        e.name = " ".join(filter(None, (head, k if all(units) or not head else str(n + 1) if n else "")))
                        blank.discard(id(e))
            i = j


def named(els: Sequence[UIElement], texts: Sequence[Text], frames: Sequence[Text] = ()) -> Sequence[UIElement]:
    """就地补上名字和 group，返回原来那一串。认出来是“密码”“验证码”的，照三个系统的老规矩标成敏感。"""
    fields = [e for e in els if e.role in INPUT_ROLES]
    ticks = [e for e in els if e.role in TICKS]
    if not fields and not ticks or not texts and not frames:
        return els
    many = Counter(clean(e.name) for e in fields)
    weak, most, gray = [], {}, {}
    for e in fields:
        poor = useless(e.name) or e.role == "combobox" and e.value and e.name.strip()[:60] == e.value.strip()[:60]
        if poor or many[clean(e.name)] > 1:      # 好几个框叫一样的：旁边的字要很像才换
            weak.append(e)
            most[id(e)] = 2.7 if poor else 1.3
        elif (sure := _stand_in(e)):
            weak.append(e)
            most[id(e)] = gray[id(e)] = sure
    bare = {id(e) for e in ticks if useless(e.name) and not re.search(r"\d", e.name) or _CODE_ID.fullmatch(e.name.strip())}
    if not weak and not ticks:
        return els
    need = weak + ticks
    p = _Page(els, texts, need)
    old = {id(e): e.name for e in need}
    for e in [e for e in weak if id(e) in gray]:      # 框外面就写着一样的字：那是它的名字，不是灰字
        same = next((t for t in p.texts if t.text == clean(e.name) and not _inside((t.cx, t.cy), e.bounds)), None)
        if same is not None:
            same.taken = True
            weak.remove(e)
            del gray[id(e)], most[id(e)]
    p.gray = gray
    # 有名字的框，它旁边那段字已经是它的了，别让隔壁拿走
    own = {clean(e.name) for e in els if e.role in FIELDS and e.name and id(e) not in most and id(e) not in bare}
    for t in p.texts:
        if t.text in own:
            t.taken = True
    _tick_names(p, ticks, bare)
    if ticks:
        _groups(p, ticks, frames, fields)
    if weak:
        done = _field_names(p, weak, most)
        _wrapped(p, [e for e in weak if most[id(e)] > 2], done)
        _share(p, fields, [e for e in weak if most[id(e)] > 2], done)
        from .backends.base import is_sensitive_field
        for e in weak:
            # 密码框只有一行，名字也短：聊天框上面那句“wifi 密码是……”不算
            if e.name != old[id(e)] and is_sensitive_field(e.role, e.name) and not e.multiline and e.bounds[3] <= 4 * p.u and _width(e.name) <= 30:
                e.sensitive = True
    return els
