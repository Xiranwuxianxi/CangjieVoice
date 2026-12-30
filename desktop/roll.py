"""滚动：听懂往哪边、滚多少、滚哪一块；再从屏幕上的字里找到那一块在哪。

滚轮滚的是鼠标底下那一块：右边的播放列表、下面的评论各滚各的。原来只认“往下滚”，说了“把那个系列往下拉一下”就得交给大模型，
它一轮轮看着图滚，滚了五次、二十几秒。整句只说了滚动才算；“下拉框”“拉黑”“把窗口往右拉”“往上翻译”都不是。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .gist import Words, clauses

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


# ---- 平常怎么说：语序随便、带口头禅、说半句、改口、一句里两块
_SAID = Words({
    "fill": "嗯 呃 额 唔 哦 噢 喔 哎 哎呀 诶 欸 哈 啊 呀 呢 吧 呗 嘛 啦 喽 咯 哟 了 的 地 得 那 那就 就 你 您 给 给我 帮我 帮忙 替我 请 麻烦 麻烦你 我 咱 咱们 我们 要 我要 想 我想 先 直接 都 全 全都 也 它 去 来 过去 过来 快速 慢点 慢慢 慢一点 是 是要 是说 我是说 我说的是 "
            "行 行了 好 好了 好的 可以 可以了 对 对了 这个 那个 这 然后 再给我 能不能 能 快 快点 赶紧 赶快 一口气 顺便 只 光 单 单单 单独 只要 现在 刚才 刚刚 刚 这边 那边 这儿 那儿 这里 那里 里 里头 里面 之后 完了 看完了 这页 这一页 位置 地方 部分 我自己 自己 慢一点 轻轻 给咱",
    "ba": "把 将 让",
    "over": "翻过了 滚过了 滑过了 拉过了 划过了 刷过了 翻过头了 滚过头了 滑过头了 拉过头了 划过头了 刷过头了 过头了 过了头 翻多了 滚多了 滑多了 拉多了 划多了 翻太多了 滚太多了 滑太多了 拉太多了 翻太过了 跑过了 跑过头了 太多了 多了 多了多了",
    "more": "再 继续 接着 还 还要 还得 还想 还是 接着再 再来 不够 还不够 没到 还没到 没到底 还没完 多 继续再 又",
    "verb": "滚 滑 翻 拉 划 刷 滚动 滑动 翻动 拉动 划动 滚滚 滑滑 翻翻 拉拉 划划 刷刷 滚一滚 滑一滑 翻一翻 拉一拉 划一划 滚一滚 扒拉 扒拉扒拉 划拉 划拉划拉 翻过去 翻过来 滑过去 划过去 拉过去 滚过去 翻看 滚屏",
    "drag": "挪 移 拖 拽 走 推 带 蹭 降 挪挪 移移 拖拖 走走 挪一挪 走一走 挪动 移动 拖动 放 弄 调 整 调调 拽拽 回 倒 退",
    "down": "往下 向下 朝下 往下面 往下边 往下头 往底下 向下面 往下来 往下去 下滑 下拉 下翻 下滚 下划 滚下去 拉下去 翻下去 滑下去 划下去 刷下去",
    "up": "往上 向上 朝上 往上面 往上边 往上头 向上面 往上来 往上去 上滑 上翻 上滚 上划 往上回 往上倒 滚上去 拉上去 翻上去 滑上去 划上去 回上去",
    "later": "往后 往后面 向后 往后头 后面 后头 后边 下面 下边 底下 下头 后面的 下面的 接下来 下文",
    "sooner": "往前 往前面 向前 往前头 前面 前头 前边 上面 上边 上头 前面的 上面的 往回 上文",
    "lone_down": "下 下去", "lone_up": "上 上去",
    "top": "最上面 最上边 最上头 最上方 最上 最顶上 最顶 最顶端 最顶部 最前面 最前头 最前边 最前 最开头 最开始 最初 顶部 顶端 顶上 开头 开头处 一开头 开头那儿 开始的地方 到顶 到头上 回顶",
    "bottom": "最下面 最下边 最下头 最下方 最下 最底下 最底 最底端 最底部 最后面 最后头 最后边 最末尾 最末 最尾 最后 底部 底端 末尾 结尾 结尾处 尾部 尾巴 末端 到底 到头 到底儿 到底部 到最后 最结尾",
    "first": "第一条 第一段 第一行 第一章 第一节 第一项 第一个 第一集 第一句 头一条 头一章 头一个 头一段 头一集",
    "last": "最后一条 最后一段 最后一行 最后一章 最后一节 最后一项 最后一个 最后一集 最后一句 最末一条 最末一章",
    "go": "回 回到 回来 倒回来 退回去 退回来 翻回来 回去 到 去 去到 跳到 跳回 跳回到 翻到 滚到 滑到 拉到 划到 刷到 拖到 退回 退回到 返回到 返回 倒回 倒回到 翻回 翻回到 滚回 滚回到 拉回 拉回到 滑回 滑回到 划回 划回到 直达 直接到 跑到 回一下 一拉到 一翻到",
    "small": "点 点儿 一点 一点儿 一点点 一丢丢 一些 些 一小段 一小截 稍微 稍稍 小半页 半页 半屏 一下 下儿 一下下 两下 几下 三下 多一点 多点 来点 来点儿 来一点",
    "on": "一直",
    "large": "好多 很多 多多 一大段 一大截 一大块 大段 一截 一段 几屏 几页 两页 三页 两屏 三屏 狠狠 使劲 猛",
    "left": "左边 左侧 左面 左手边 左栏 左边栏 左半边 靠左 左边那 左边的 左侧的", "right": "右边 右侧 右面 右手边 右栏 右边栏 右半边 靠右 右边的 右侧的", "mid": "中间 中间的 当中",
    "other": "另一边 另外一边 那一边 对面 另一侧 另一栏 另外一栏 另一块 旁边那 旁边 旁边的", "both": "两边 两侧 左右 左右两边 两栏 两块 两个",
    "page": "页面 网页 文章 正文 内容 文档 全文 整页 屏幕 这篇 这篇文章 帖子 原文 界面 画面 网站",
    "part": "菜单 菜单栏 侧边栏 导航 导航栏 目录 列表 清单 评论 评论区 评论列表 留言 留言区 回复 弹幕 弹幕列表 简介 播放列表 播放单 选集 合集 剧集 系列 章节 章节列表 章节目录 大纲 推荐 推荐视频 相关推荐 推荐列表 聊天记录 歌单 侧边栏 侧栏 导航 导航栏 菜单栏 搜索结果 结果 历史记录 记录 联系人 通讯录 消息列表 会话列表 文件列表 商品列表 视频列表 歌词 动态 会话",
    "unit": "那栏 这栏 那一栏 这一栏 那块 这块 那一块 这一块 那排 那一排 这一排 那列 那一列 这一列 那条 那段 这段 那一段 那片 那一片 那一溜 那一串 那一堆 那一侧 那部分 那半边 一栏 一排 一列 这些 那些 视频 章 节 集 段 条 行 一块 小节 章节那 几条 几章 几集 几段 剩下的 其余的 其他的 新的 旧的 更多 更多的",
    "see": "看 看看 看一下 看一看 看下 瞧瞧 瞅瞅 瞅一眼 看一眼 瞧 瞅 找 找找 读 读一下 我看看 我看 我瞅瞅 我瞧瞧 我瞅瞅看 看到 看见 看清 看清楚 想看 我想看 要看 数数 数一数 看完 没看完 还没看完 没看清 没看清楚 没看见 没看到 没读完 还没看 没看 没看够 看不见 看不到 看不全 看漏 看过 看漏了",
    "ask": "啥 什么 是啥 是什么 有啥 有什么 有哪些 还有哪些 还有啥 还有什么 还有 写啥 写了啥 写的啥 写的什么 写了什么 说啥 说的啥 说的什么 说了啥 说了什么 讲啥 讲的啥 讲的什么 讲了什么 讲了啥 是谁 哪些 多少 一共 总共 有多少 还有多少 有多长 多长 几 有几 怎么写的 咋写的 怎么说的 咋说的 是不是",
    "no": "别 别动 不动 不用动 不用 不要 不要动 甭 甭动 先别动 不用管 别管 不管 别碰 停 没",
    "fix": "不是 不对 错了 说错了 哦不 哦不对 不不 不不不 不不是 反了 搞反了 说反了 方向反了 弄反了",
})
_WHY = re.compile(r"(?:我|让我|刚才|刚刚|上面|下面|前面|后面|还没|没)(?!们).{0,12}[看瞧瞅读找](?:.{0,10})")      # “我想看价格”：说的是为什么要滚
_WHY_NOT = re.compile(r"[你他她]|打开|点(?!儿)|关|删|搜|发|播|停|输|填|写给|告诉|念|讲给|总结|翻译|截图|复制|有没有|找到|找一|帮|为止|直到|再说|吗$|什么时候|怎么")
_EDGES = {"top": "up", "first": "up", "bottom": "down", "last": "down"}


def loose(text: str, fresh: bool = False) -> List[Roll]:
    """平常话里的滚动 → 一块一块要滚的；有一个字说的是别的事就返回空。fresh：刚滚过，“再上一点”“再来点”才有着落（direction 空着的就是照刚才那样）。
    side 是“另”的，说的是刚滚的那一边的对面。"""
    parts = clauses(text)
    if not parts or len(parts) > 6 or sum(map(len, parts)) > 40:
        return []
    got, why = [], 0
    for c in parts:
        one = _SAID.cover(c)
        if one is None:
            if not _WHY.fullmatch(c) or _WHY_NOT.search(c):
                return []
            why += 1
        got.append(one)
    if re.search("一直", text) and not any(t in _EDGES for one in got for t, _ in one or ()):
        return []      # “一直往下滚”：要滚到他喊停，不是滚一下
    if why > 1 or why == len(parts) or re.search(r"(?:^|[\s，,])我(?!想|要|看|瞅|瞧|还).{0,6}了$", text.rstrip("。.!！ ")):      # “我往下翻了”：在说，不是在吩咐
        return []
    acts, now, hint, begged, asked, seen = [], {}, "", False, False, False

    def shut() -> None:
        nonlocal now
        if now:
            acts.append(now)
        now = {}
    for one in got:
        shut()
        if one is None:
            continue
        see = strong = False
        tags = [t for t, _ in one]
        if "no" in tags:      # “左边别动”：说了哪一块不动才算，光说“别滚了”不归这儿
            if not {"left", "right", "mid", "other", "part", "page"} & set(tags) or {"verb", "down", "up"} & set(tags):
                return []
            continue
        for i, (t, w) in enumerate(one):
            if t == "fix":
                acts, now, strong = [], {}, False
                if re.search("反", w):
                    now["flip"] = True
                continue
            if t in ("see", "ask"):
                see, asked, seen = True, asked or t == "ask", seen or t == "see"
                continue
            if t in ("left", "right", "mid", "other", "both", "part", "page"):
                if t == "part" and i and one[i - 1][0] == "see" and "way" in now and "edge" not in now:
                    return []      # “往下看看评论”：要翻到有评论的地方，得边滚边找
                if see and strong or see and t in ("part", "page") and "way" in now:
                    continue      # “往下翻，我找后面的章节”：后头说的是要看什么
                if ("way" in now or "edge" in now) and ("side" in now or "part" in now):
                    shut()
                if now.get("go") and "edge" not in now and "way" in now:
                    return []      # “往下滑到评论”：得看着找
                now["part" if t in ("part", "page") else "side"] = PAGE if t == "page" else w if t == "part" else {"left": "左", "right": "右", "mid": "中", "other": "另", "both": "两"}[t]
            elif t in ("down", "up"):
                now["way"], strong = t, True
            elif t in ("later", "sooner"):
                weak = "down" if t == "later" else "up"
                if w[0] in "往向" and "way" not in now:
                    now["weak"] = weak
                elif not see:
                    hint = hint or weak
            elif t in ("lone_down", "lone_up"):
                now["lone"] = "down" if t == "lone_down" else "up"
            elif t in _EDGES:
                now["edge"] = t
                strong = strong or "go" in now or "verb" in now
            elif t in ("verb", "drag", "go", "small", "large", "more", "ba"):
                now[t] = now.get(t, "") + w
                strong = strong or t == "verb"
        begged = begged or see
    shut()
    out: List[Roll] = []
    side = where = ""
    for a in acts:
        verb, go, edge = a.get("verb", ""), a.get("go", ""), a.get("edge", "")
        way = a.get("way", "")
        if not way and a.get("weak") and (verb or re.search("[挪移拖]", a.get("drag", ""))):
            way = a["weak"]
        if edge:
            if edge in ("first", "last") and not (a.get("part") or a.get("side") or verb):
                return []      # “回到第一章”：多半是要点它
            if not (verb or way or go or re.search("[拖拽挪移]", a.get("drag", ""))) and not (seen and not asked and edge in ("top", "bottom")):
                side, where = a.get("side", side), a.get("part", where)      # “看看列表里最后一个是啥，拉到头”
                continue
            way = _EDGES[edge]
        elif not way:
            if re.search("回去|翻回|滚回|滑回|拉回|划回|倒回", go) and hint == "up" or fresh and a.get("small") and re.search("回", go):
                way = "up"      # “上面那段还没看完，回去点”
            elif verb and hint:
                way = hint
            elif fresh and a.get("lone") and (a.get("small") or a.get("more") or verb):
                way = a["lone"]
            elif re.fullmatch(r"(?:翻|刷|划|滑|扒拉|划拉|一)+", verb) and len(verb) >= 2 and not go:
                way = "down"      # “翻翻翻”
            elif a.get("side") or a.get("part"):
                side, where = a.get("side", side), a.get("part", where)      # “列表，往下划”：先说哪一块
                continue
            elif set(a) <= {"small", "large", "more"}:
                if fresh and a.get("more") and (len(a) > 1 or re.search("不够|没到|没完|再来", a["more"])):
                    out.append(Roll("", 5))      # “不够，再多来点”：照刚才那样再来一次
                continue
            else:
                return []
        here = bool(a.get("part") or a.get("side") or where or side)
        if a.get("ba") and not here or not edge and re.search("返回|退回|跳", go):
            return []      # “把这行往下拉”“上滑返回”
        if not verb and not edge and len(a.get("drag", "")) == 1 and not (here or a.get("small") or a.get("large") or a.get("more")):
            return []      # “往下拖”“往下走”：光这么说，多半是拖东西、走路
        if "菜单" in (a.get("part") or "") and not edge and not a.get("side"):
            return []      # “把菜单往下拉”：是要拉开它
        if re.search("下拉", text) and not re.search("往下拉", text) and (a.get("part") or where):
            return []      # “下拉列表”是个控件
        big = 50 if edge else 15 if a.get("large") or "多" in a.get("more", "") else 3 if re.search("点|些|稍|丢|小", a.get("small", "")) else 5
        roll_ = Roll(way, big, a.get("part", where), a.get("side", side))
        side = where = ""
        out += [Roll(way, big, "", x) for x in "左右"] if roll_.side == "两" else [roll_]
    if len(out) > 1 and not all(r.direction for r in out):
        out = [r for r in out if r.direction]
    if len(out) > 1 and len({(r.side, r.where) for r in out}) < len(out):      # 同一块说了两遍：“往下滚，再往下点”
        if len({r.direction for r in out}) > 1:
            return []
        out = out[-1:] if out[-1].amount == 50 else out[:1]
    return out[:3]


# ---- 那一块在哪
_KIN = (      # 说法 → 那一块上面多半写着什么
    (re.compile(r"系列|合集|选集|剧集|播放列表|播放单|歌单|^(?:视频)?列表$"), re.compile(r"系列|合集|选集|剧集|播放列表|播放单|歌单|自动连播|自动播放|playlist|(?<!\d)\d{1,4}\s*/\s*\d{1,4}(?!\d)", re.I)),
    (re.compile(r"评论|留言|回复"), re.compile(r"^(?:全部|热门|最新|精选)?(?:评论|留言)(?:区)?|^[\d,.万+\s]+条?评论|comments", re.I)),
    (re.compile(r"目录|大纲|章节"), re.compile(r"目录|大纲|章节|contents|outline", re.I)),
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
