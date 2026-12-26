"""滚动：听懂往哪边、滚多少、滚哪一块；再从屏幕上的字里找到那一块在哪。

滚轮滚的是鼠标底下那一块：右边的播放列表、下面的评论各滚各的。原来只认“往下滚”，说了“把那个系列往下拉一下”就得交给大模型，
它一轮轮看着图滚，滚了五次、二十几秒。整句只说了滚动才算；“下拉框”“拉黑”“把窗口往右拉”“往上翻译”都不是。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

Box = Tuple[int, int, int, int]
PAGE, HERE = "页面", "这里"

_LEAD = r"(?:(?:请|麻烦|帮我|帮忙|给我|替我|你|我想|我要|能不能|可以|那就|就|那(?![个块边一栏条些])|嗯|呃|哎|好|直接)[，,\s]*)*"
_TAIL = r"(?:给我)?(?:(?:看看|看一?[看下眼]|瞧瞧)?(?:吧|呗|啊|呀|嘛|谢谢|好吗|好不好|行吗)*)"
_ROLLS = r"(?:滚动?|滑动?|翻动?|拉动?|划动?|刷)"
_DRAGS = r"(?:拖动?|拽|移动?|挪动?)"      # 说了是列表、页面才算滚动：光说“往下拖”多半是拖东西
_BIT = (r"(?P<n>一[滚滑翻拉划刷]|一?(?:点点|丢丢)儿?|一?[点些]儿?|一?下下?|几下|多一?[点些]儿?|(?:很|好)?多|一?大[段截片]|[两二三四五六七八九十\d]{1,2}[下格]|(?:小)?半[屏页]|(?:一|[两二三四五\d])?整?[屏页])?")
_WAY = (rf"(?:(?:往|向|朝)(?P<d1>[下上左右])(?:面|边|头)?(?:再|继续|接着)?(?:(?P<v1>{_ROLLS}|{_DRAGS})(?:[滚滑翻拉划])?(?:去|过去|过来)?|(?P<v5>[来去看])?)"
        rf"|(?P<d2>[下上左右])(?:面|边)?(?P<v2>{_ROLLS})|(?P<v3>{_ROLLS})(?P<d3>[下上])(?:去|来)|(?P<v4>滚动|滑动))")
_ROLL = re.compile(rf"{_LEAD}(?P<ba>[把将让]|在)?(?P<w>.{{1,18}}?)??(?:再|继续|接着|还要?|稍微|稍稍|多)*{_WAY}(?:给我)?{_BIT}(?:的?(?P<w2>(?!看|瞧).{{2,14}}?))?{_TAIL}")
_ROLL_END = re.compile(rf"{_LEAD}(?P<ba>[把将让])?(?P<w>.{{2,18}}?)(?:直接|一直)?(?:往[下上])?(?P<v>{_ROLLS}|{_DRAGS})到(?:最|了)?(?:(?P<down>底部?|头|下面|底下|后面?|末尾|尾部?)|(?P<up>顶部?|上面|开头|前面))(?:去)?{_TAIL}")
_SIDE = re.compile(r"(?:最|靠)?([左右上下中])(?:手)?(?:边|面|侧|间|(?=[栏列]))(?:儿)?")
_THAT = re.compile(r"(?:这|那)(?:一)?(?:[个块栏列片条]|部分|边|里|儿)?(?:地方|区域)?|它")
_PAGE = re.compile(r"(?:整个|当前|主)?(?:页面?|网页|网站|屏幕|界面|画面|正文|文章|文档|内容|整页)")
_PARTS = re.compile(r"(?:[\u4e00-\u9fffA-Za-z0-9]{0,8}?)(?:列表|清单|系列|合集|选集|剧集|歌单|目录|大纲|侧边?栏|导航栏?|边栏|面板|评论区?|弹幕|留言区?|回复区?|结果|记录|历史|代码区?|终端|日志|聊天|对话|消息|会话|联系人|通讯录|收件箱|邮件|动态|推荐|信息流|帖子|新闻|题目|题干|描述|说明|详情|简介|商品|区域?|部分|板块|版块|栏目?|菜单|表格|窗口|框|东西|文件树)")
_WHOLE = re.compile(r"(?:搜索|播放|视频|聊天|历史|观看|消息|联系人|评论|回复|弹幕|好友|推荐|商品|文件|题目)?(?:列表|记录|历史|评论区?|弹幕|留言|消息|目录|结果|合集|选集|系列|歌单|推荐|动态|题目|代码|侧边栏)")
_LOOSE = re.compile(r"菜单|表格|窗口|框|代码")      # 往下“拉”它们是打开、是改大小；滚、滑、翻才是滚动
_NOT_PART = re.compile(r"下拉|音量|声音|亮度|进度|滑[块杆条]|滚动条|开关|光标|鼠标|字|图标?$|图片|照片|[行层价图]$|(?<!系)列$|温度|按钮|视频$|标签|桌面|文件夹?$|牌|页码|线$|[我你他她谁咱]|打开|点[击开一]|关|删|搜(?!索)|找|切|选中|复制|[不别没]|吗|什么|怎么|哪|翻译|译|黑|第|，|,|。|、|然后")


@dataclass
class Roll:
    """要滚动：direction 往哪边，amount 几格，where 滚哪一块（空串是没说；PAGE 整页，HERE 他刚动过的那一块；别的是那一块的名字），side 在哪一侧。"""
    direction: str
    amount: int = 5
    where: str = ""
    side: str = ""
    pages: int = 0


def _part(said: str, verb: str, ba: bool, after: bool, flat: bool) -> Optional[tuple]:
    """说的是哪一块 → (名字, 在哪一侧)；不是能滚动的东西返回 None。"""
    t = re.sub(r"(?:里面?|里头|那里|那儿|那边|这边|这里|上)?的?$", "", said.strip()) or said.strip()
    if _NOT_PART.search(t) or re.match(r"[着了过]", t):
        return None
    if after and not (_SIDE.match(t) or _THAT.match(t) or _WHOLE.fullmatch(t) or _PAGE.fullmatch(t)):
        return None      # “左滑返回页面”“下滑解锁”：后面跟的是另一件事
    drags, pulls = re.match(_DRAGS, verb) is not None, verb[:1] in "拉拖拽移挪"
    m, side = _SIDE.match(t), ""
    if m:
        side, t = m[1], t[m.end():].lstrip("的")
    that = _THAT.match(t)
    if that:
        t = t[that.end():].lstrip("的")
    if not t:
        return None if drags or side and pulls and flat else ("" if side else HERE, side)
    if _PAGE.fullmatch(t):
        return None if pulls and flat else ("" if side else PAGE, side)
    if _PARTS.fullmatch(t):
        return None if pulls and (_LOOSE.search(t) or flat) else (t, side)
    # 随便一个名字：说了“把……往下翻”，滚不滚看屏幕上有没有这一块
    return (t, side) if ba and not pulls and not flat and 2 <= len(t) <= 10 else None


def roll(text: str) -> Optional[Roll]:
    """整句就是要滚动 → Roll；别的返回 None。"""
    s = re.sub(r"[\s。.!！?？~～]+$", "", (text or "").strip()).replace(" ", "")
    if not 2 <= len(s) <= 32 or re.search(r"[；;。\n]|然后|下拉(?:框|菜单|列表|选项|条)", s):
        return None
    m = _ROLL_END.fullmatch(s)
    if m and (at := _part(m["w"], m["v"], bool(m["ba"]), False, False)) is not None and at[0] != PAGE:
        return Roll("down" if m["down"] else "up", 50, *at)
    m = _ROLL.fullmatch(s)
    if m is None or m["w"] and m["w2"]:
        return None
    way = m["d1"] or m["d2"] or m["d3"] or "下"
    verb, n = m["v1"] or m["v2"] or m["v3"] or m["v4"] or "", m["n"] or ""
    if m["v5"] in ("来", "去") and not n or n[-1:] in "页屏" and n and not verb:
        return None
    if m["d2"] and m["v2"] == "刷" or verb == "刷" and way in "左右":
        return None
    where, side = "", ""
    if m["w"] or m["w2"]:
        at = _part(m["w"] or m["w2"], verb, m["ba"] in ("把", "将", "让"), bool(m["w2"]), way in "左右")
        if at is None:
            return None
        where, side = at
    elif re.match(_DRAGS, verb) or m["ba"]:
        return None
    count = re.match(r"\d+|[两二三四五六七八九十]", n)
    k = min(9, int(count[0]) if count[0].isdigit() else 2 if count[0] == "两" else "零一二三四五六七八九十".index(count[0])) if count else 1
    amount, pages = 5, 0
    if n[-1:] in ("页", "屏"):
        amount, pages = (5, 0) if "半" in n else (10 * k, k if way in "上下" else 0)
    elif n.endswith("下") and count or n.endswith("格"):
        amount = max(1, min(30, k * (5 if n.endswith("下") else 1)))
    elif re.search(r"多|大", n) or re.search(r"多(?:往|向|朝)", s):
        amount = 15
    elif re.search(r"点点|丢丢", n) or re.search(r"稍", s):
        amount = 3
    return Roll({"下": "down", "上": "up", "左": "left", "右": "right"}[way], amount, where, side, pages)


# ---- 那一块在哪
_KIN = (      # 说法 → 那一块上面多半写着什么
    (re.compile(r"系列|合集|选集|剧集|播放列表|播放单|歌单|^(?:视频)?列表$"), re.compile(r"系列|合集|选集|剧集|播放列表|播放单|歌单|自动连播|自动播放|playlist|(?<!\d)\d{1,4}\s*/\s*\d{1,4}(?!\d)", re.I)),
    (re.compile(r"评论|留言|回复"), re.compile(r"^(?:全部|热门|最新|精选)?(?:评论|留言)(?:区)?|^[\d,.万+\s]+条?评论|comments", re.I)),
    (re.compile(r"目录|大纲"), re.compile(r"目录|大纲|contents|outline", re.I)),
    (re.compile(r"推荐"), re.compile(r"推荐|接下来播放|相关视频|猜你喜欢|up next", re.I)),
)
_TALLY = re.compile(r"评论|留言|回复")
_TALKED = re.compile(r"(?:聊天|消息|对话)(?:记录|历史|内容)")
_BARE = re.compile(r"(?:列表|清单|区域?|侧?边?栏目?|面板|部分|板块|版块|记录|历史|窗口|框|菜单|表格|东西|内容)$")      # 光说“列表”“那一栏”，没说是哪个
_ZONES = {"左": (0.0, 0.0, 0.38, 1.0), "右": (0.62, 0.0, 1.0, 1.0), "中": (0.25, 0.0, 0.75, 1.0), "上": (0.0, 0.0, 1.0, 0.5), "下": (0.0, 0.5, 1.0, 1.0)}
_SPOTS = {"左": (0.1, 0.55), "右": (0.86, 0.55), "中": (0.5, 0.55), "上": (0.5, 0.3), "下": (0.5, 0.78)}


def vague(where: str) -> bool:
    """只说了“那个列表”，光凭名字认不出是哪一块。"""
    return not _BARE.sub("", where)


def _says(where: str, text: str) -> bool:
    t = re.sub(r"\s+", "", text)
    if len(t) > 26:
        return False
    if any(w.search(where) and on.search(t) for w, on in _KIN):
        return True
    key = _BARE.sub("", where)
    return len(key) >= 2 and key.lower() in t.lower()


def find(texts: Sequence[Tuple[str, Box]], box: Box, where: str, side: str) -> Optional[Tuple[int, int, bool]]:
    """那一块正中间该滚的点 → (x, y, 是不是认着名字找到的)；拿不准返回 None。texts 是屏幕上的字和位置，box 是最前面那个窗口。"""
    l, t, r, b = box
    w, h = max(1, r - l), max(1, b - t)
    a, c, d, e = _ZONES.get(side, (0.0, 0.0, 1.0, 1.0))
    mid = lambda q: ((q[0] + q[2]) / 2, (q[1] + q[3]) / 2)      # noqa: E731
    seen = [(s, q) for s, q in texts if s.strip() and l <= mid(q)[0] < r and t <= mid(q)[1] < b]
    near = [(s, q) for s, q in seen if l + a * w <= mid(q)[0] <= l + d * w and t + c * h <= mid(q)[1] <= t + e * h]
    keep = lambda x, y: (int(min(max(x, l + 0.03 * w), r - 0.03 * w)), int(min(max(y, t + 0.12 * h), b - 0.06 * h)))      # noqa: E731
    if _TALKED.search(where) and not side:      # 聊天软件都一样：左边一列人，右边一大块是说过的话
        return (*keep(l + 0.65 * w, t + 0.42 * h), False)
    found: List[Tuple[int, Box, List[Box]]] = []
    for s, q in near if where else ():
        if not _says(where, s):
            continue
        # 名字底下一行行排着东西的才是那一块；视频标题里也写着“系列”，底下是视频
        under = [p for _, p in seen if q[3] - 4 < mid(p)[1] <= q[3] + 0.5 * h and q[0] - 0.05 * w <= p[0] <= q[0] + 0.24 * w]
        rows: List[float] = []
        for y in sorted(mid(p)[1] for p in under):
            if not rows or y - rows[-1] > 0.6 * (q[3] - q[1]):
                rows.append(y)
        if len(rows) >= 3:
            found.append((len(rows), q, under))
    if found:
        best = max(found, key=lambda f: (f[0], -f[1][1]))
        if any(abs(f[1][0] - best[1][0]) > 0.15 * w and f[0] >= 0.67 * best[0] for f in found):
            return None      # 两处都像：别替他挑
        near_top = sorted(best[2], key=lambda p: mid(p)[1])[:9]
        return (*keep(statistics.median(mid(p)[0] for p in near_top), statistics.median(mid(p)[1] for p in near_top)), True)
    if side:
        fx, fy = _SPOTS[side]
        column = [mid(q)[0] for _, q in near] if side in "左右" else []
        return (*keep(statistics.median(column) if len(column) >= 3 else l + fx * w, t + fy * h), False)
    if _TALLY.search(where):      # 评论的标题滚出去了：评论就是页面正文
        return (*keep(l + 0.4 * w, t + 0.6 * h), False)
    return None
