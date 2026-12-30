"""搜东西的平常话：上网搜，还是在眼前这个网站里搜；搜的到底是哪几个字；刚搜完改一个词、换一样接着搜。

上网搜最后还是走 everyday.web_search，这里只把话理干净：“高铁能带猫吗，帮我查查”“查一下那个叫什么，二十四节气”。
站内搜要真有一个搜索框，找框、打字、按搜索在 runner 里。拿不准搜什么就回 None，绝不拿半句话去搜。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from . import gist
from .everyday import LOOK_UP, SEARCH

_ASK = r"(?:嗯|呃|那个?|你|请|麻烦|帮我|帮忙|给我|替我|我想|我要|想|要|能不能|可以|再|就|先|去|来|直接|快|[，,\s])*"
_VERB = rf"(?:{SEARCH.replace('|搜索|搜)', ')')}|搜索(?!框|栏|条|引擎|结果)|搜(?!索|狐|身|救|集|刮|罗|查令|到|出|过|的|了)|查一?查|{LOOK_UP}|查(?!找|理|出|过|的|了|收|封|无|看)|找一?找|找一?下|找找|百度一下|百度)"
_END = r"(?:一下|吧|呗|啊|呀|嘛|哈|去|来|看|好吗|行吗|谢谢|[，,\s])*"
_NOTE_PRE = re.compile(r"^(?:查|搜|找|问)(?:一?个|点|件|一下)(?:东西|事儿?|问题)[，,\s]*(?=.{2})")      # “查个东西，蜂蜜能放多久”
_WISH = re.compile(r"^我?(?:现在)?(?:想要?|要|打算|准备)?(?:买|找|看|知道|了解|查|问)(?:个|一个|一下|点|些)?(?=.{2})")
_NET = r"(?:上网|去网上|在网上|网上|到网上|用?百度(?:上)?|在?浏览器(?:里|上)?)"
_FIRST = re.compile(rf"{_ASK}(?:{_NET}{_ASK})?(?P<v>{_VERB})(?:一下(?!子))?(?:关于|有关)?[，,\s:：]*(?P<q>.{{1,40}}?){_END}")
_LATER = re.compile(rf"(?:我想知道|我想问问?|想知道|我想了解一?下?|问一?下)?[，,\s]*(?P<q>.{{2,36}}?)[，,\s]*(?:(?:你|麻烦)*(?:帮我|给我|替我|帮忙|给)(?:{_NET})?|{_NET}){_ASK}{_VERB}{_END}")
_EMPTY = re.compile(r"(?:点|些)?(?:什么|啥)(?:好|呢|呀|啊|才好|东西)*|(?:东西|这个|那个|它|他|她|资料|网页?|这|那|看|一?[下搜查遍次回])+")
_NOT_Q = re.compile(r"^(?:[到过了着得的]|不到|没)|没有$")
_GRUMBLE = re.compile(r"^东西|^错|(?:好|真|太|很|挺|有点|不)(?:慢|快|卡|难|烂|差|准|方便|好用|麻烦)$")      # “这个网站搜东西好慢”
_HERE = r"(?:这里面?|这儿|这上面?)(?=.?.?[搜查找])|(?:在|就在|到|去|用|搁)?(?:这个?|本|咱这|咱们这)?(?:网站|站点|站|网店|店铺?|商店|商城|网页|页面|平台)(?:里面?|里头|内|上面?|中)?|(?:在|就在)(?:这里面?|这儿|这上面?|它这儿?)"
_BOX = r"(?:在|往|到|就在|把|给)?(?:这|那|上面|顶上|最上面|上头|页面|网页|网站|店里|的|一?个)*(?:(?:搜索|搜|查找|查询|检索)(?:的)?(?:框|栏|条|那一?栏|那儿|那里)|(?:输入)?框)(?:框)?(?:里面?|里头|中|内|上|那儿|那里)*"
_PUT = r"(?:输入|写上?|打上?|填上?|敲|录入|键入|输|放|改成|换成)(?:一下|一?个|上|进去)?"
_GO = r"(?:(?:[，,\s]|然后|再|接着|并且?|之后|完了|就|直接|帮我|给我)*(?:(?:点|按|敲|打|戳)(?:一下|一?个)?)?(?:搜索|搜|回车|查找|确定|查询)(?:按钮|键|那个)?(?:一下|一搜|吧|啊|呗|就行|出来)*)"
_IN_BOX = re.compile(rf"{_ASK}{_BOX}{_ASK}(?P<v>{_PUT}|{_VERB})?[，,\s:：]*(?P<q>.{{1,30}}?)(?P<go>{_GO})?{_END}")
_INTO_BOX = re.compile(rf"{_ASK}(?:把|将)?(?P<q>.{{1,30}}?)(?:输入|写|打|填|输|放)(?:到|进|在)(?:去)?{_BOX}(?P<go>{_GO})?{_END}")
_ON_PAGE = re.compile(rf"{_ASK}(?:在|到|就在)?(?:这个?|本|这一)?(?:网页|页面?)(?:里面?|里头|内|上面?|中)?{_ASK}(?:找|查找)")      # “页面里找一下退货政策”：眼前这一页里找，不是叫网站去搜
_ON_SITE = re.compile(rf"{_ASK}(?P<at>{_HERE}){_ASK}{_VERB}(?:一下)?[，,\s:：]*(?P<q>.{{1,30}}?){_END}")
_SITE_LAST = re.compile(rf"{_ASK}(?P<q>.{{1,30}}?)[，,\s]*(?P<at>{_HERE}){_ASK}{_VERB}{_END}")
_GO_ONLY = re.compile(rf"(?:好了?|行了?|嗯|对|可以了?|没错|就这个|就它|那就?|[，,\s])*{_GO}{_END}")
_SWAP = re.compile(r"(?:嗯|哎呀?|诶|呃|哦|刚才?|那个|这个|上一个|搜|写|打|说|的|[，,\s])*(?:不对|不是(?:这个|那个)?|错了|搜错了|写错了|打错了|说错了|搞错了|换成|改成|改搜|换个词|重新搜|再搜(?:一?下|一?个)?|换)(?:了|啊|呀|[，,\s])*(?:我(?:说|要)的是|应该是|是|搜|叫|成)?(?P<q>.{1,16}?)(?:[，,\s]*(?:重新|再|再给我|帮我)*(?:搜|查)(?:一?遍|一?下|一?次|搜)?)?" + _END)
_NOT_THIS = re.compile(r"(?:是)?(?P<b>.{1,12}?)[，,\s]*不是(?P<a>.{1,12})|不是(?P<a2>.{1,12}?)[，,\s]*是(?P<b2>.{1,12})")
_MORE = re.compile(r"(?:嗯|再|在|那|给我|帮我|[，,\s])*(?P<at>前头|前面|前边|开头|后头|后面|后边|末尾|最后)(?:再|给我|帮我)*(?:加上?|添上?|补上?|带上?)(?:个|一个|[，,\s])*(?P<q>.{1,14}?)(?:[一二两俩三四五六]个?字)?(?:[，,\s]*(?:然后|再|重新)*(?:搜|查)(?:一?遍|一?下|一?次|搜)?)?" + _END)
_NEXT = re.compile(r"(?:嗯|哦|那|那么|还有|再看看|再看|[，,\s])*(?P<q>[^，,\s]{2,10}?)(?:的)?呢")
_NOT_NEXT = re.compile(r"[你我他她它咱谁]|人$|结果|然后|后来|后面|价格|多少|什么|怎么|哪|别的|其他|东西|图片|声音|才|还没|怎|今天|明天|昨天|现在|刚才|这|那|了$|在$")
_WHO = re.compile(r"[我你他她]|咱|(?:爸爸?|妈妈?|爷爷?|奶奶?|外公|外婆|姥姥|姥爷|叔叔?|阿姨|舅舅?|哥哥?|姐姐?|弟弟?|妹妹?|老公|老婆|老师|经理|同事|同学)$|^(?:小|老|阿)[\u4e00-\u9fff]$")
_MIXED = re.compile(r"[\u4e00-\u9fff]{0,2}[红橙黄绿青蓝紫黑白灰粉棕褐金银米杏驼其彩纯]色的?")      # 真是一种颜色；“换个颜色”没说哪种，不算
_CHAT = re.compile(r"[你他她]|咱|吗$|呢$|了没|意思|听我|说完|了$")
CITIES = "北京 上海 广州 深圳 成都 重庆 杭州 武汉 西安 南京 天津 苏州 长沙 郑州 青岛 大连 厦门 昆明 沈阳 合肥 福州 济南 哈尔滨 长春 石家庄 太原 南昌 南宁 贵阳 兰州 海口 三亚 银川 西宁 乌鲁木齐 拉萨 呼和浩特 宁波 无锡 温州 佛山 东莞 珠海 香港 澳门 台北 桂林 丽江 大理 洛阳 扬州 东京 大阪 首尔 曼谷 新加坡 伦敦 巴黎 纽约 悉尼".split()


@dataclass
class Want:
    q: str
    go: bool = True      # 打完要不要按搜索


def _clean(q: str) -> str:
    q = re.sub(r"^(?:那个|那什么)(?=怎么|为什么|什么|如何|哪|多少)", "", gist.spoken(q))      # “那个网站的介绍”说的是哪个网站，不能去掉
    q = re.sub(r"^个(?![人体性税股头子案例展位])(?=.)", "", q)      # “再搜个雨衣”
    if re.search(r"[A-Za-z]{2}", q):
        q = re.sub(r"^(?:一?个)?(?:英文|英语|外文)(?:的|，|,|\s)*", "", q)
    if m := re.fullmatch(r"(?P<a>[^\s，,]{1,10})[，,\s]*(?P<b>[^\s，,]{2,10}?的)(?:那种|那个|那款|那一种|款)?", q):      # “水杯，带吸管的那种”
        if re.search(r"那种|那个|那款|[，,\s]", q[m.start("b") - 1:m.start("b") + 1] + q[m.end("b"):]) and not re.search(r"[是有会]", m["a"]) and not re.search(r"[我你他她]|就是|这么|那么", m["b"]):
            q = m["b"] + m["a"]
    q = re.sub(r"^看(?:看)?(?=有没有|有啥|有什么|哪|谁|怎么|什么)", "", q).strip(" ，,。")
    if re.match(r"你就|我上次|就能", q) or re.fullmatch(r".{0,3}(?:刚才|刚刚|上次|前面).{0,3}(?:那个|这个|那条|说的|的)", q):
        return ""
    if re.search(r"[，,；;。]|然后|接着|并且|顺便", q):
        return ""      # 后面还有别的事，不能当成要搜的字
    return "" if not q or _EMPTY.fullmatch(q) or _NOT_Q.search(q) else q


def web(text: str) -> Optional[str]:
    """要上网搜 → 理干净的那几个字；"" 是说了“搜”却不是在叫我搜（“搜点什么好呢”）；None 是跟搜没关系。"""
    s = re.sub(r"[。.!！?？~～\s]+$", "", str(text or "").strip())
    if gist.points(s):
        return "" if re.search("搜|查", s) else None
    s = gist.mend(s, "搜索") if s[:1] == "搜" else s
    s = _NOTE_PRE.sub("搜一下", re.sub(rf"^{_ASK}(?=[查搜找问](?:一?个|点|件|一下)(?:东西|事|问题))", "", s))
    if m := re.fullmatch(r"([^，,]{2,24})[，,\s]+(?:你|帮我|给我)*(?:网上)?(?:搜|查|百度)(?:一?下|一搜|一查|搜|查)?", s):      # “保温杯，搜一下”
        s = f"{_WISH.sub('', m[1])}，帮我搜一下"
    if len(s) > 60:
        return None
    if re.match(r"搜(?:狐|身|救|集|刮|罗|到|出|过|的|了|点(?:什么|啥))", s):
        return ""
    m = _FIRST.fullmatch(s)
    if m and not re.match("找", m["v"]):
        return _clean(m["q"]) or (None if _EMPTY.fullmatch(m["q"]) is None else "")
    m = _LATER.fullmatch(s)
    if m and not re.search("找", s[m.end("q"):]) and not re.search(r"[他她]|^你|别|^(?:我|咱)(?!想)|^(?:打开|去|进|到|点|用|在|把|给|关|切|回|先)|这个|那个|它|刚才", m["q"]) and not re.search(rf"(?:{_BOX}|{_HERE})$", m["q"]) and (q := _clean(m["q"])):
        return q
    return None


def box(text: str, title: str = "") -> Optional[Want]:
    """在眼前这个网站的搜索框里搜 → 搜什么、按不按搜索；不是返回 None。title：最前面那个窗口的标题，“在青禾商店里搜”说的就是它。"""
    got = _box(text, title)
    return None if got is not None and _GRUMBLE.search(got.q) else got


def _box(text: str, title: str) -> Optional[Want]:
    s = re.sub(r"[。.!！?？~～\s]+$", "", str(text or "").strip())
    if (m := re.fullmatch(r"(.+?)[，,\s]*(?:但是?|不过)?(?:先|你)*(?:别|不要|不用|不)(?:急着)?(?:点|按|去)?(?:搜索|搜|回车)(?:啊|哦|呢|先)*", s)) and (put := box(m[1], title)):      # “打上就行，先别搜”
        return Want(put.q, False)
    if not 3 <= len(s) <= 50 or gist.points(s) or _ON_PAGE.match(s) or re.search(r"浏览器|电脑|文件|微信|通讯录|聊天|(?:^|[，,])(?:别|不要|先别)", s):
        return None
    m = _ON_SITE.fullmatch(s) or _SITE_LAST.fullmatch(s)
    if m and (q := _clean(m["q"])):
        return Want(q)
    if m := _INTO_BOX.fullmatch(s):
        return Want(q, bool(m["go"])) if (q := _clean(m["q"])) else None
    if (m := _IN_BOX.fullmatch(s)) and (m["v"] or m["go"]):
        # “框里写个拖鞋”只是写上；“上面那个框里搜雨伞”就是要搜
        search = bool(m["go"]) or re.match(r"搜|查|找|百度", m["v"] or "") is not None
        if not search and not re.search("搜|查", s) and not re.match(rf"{_ASK}(?:在|往)?(?:这个?|那个?|上面|顶上|的)*(?:输入)?框", s):
            return None
        return Want(q, search) if (q := _clean(re.sub(r"^(?:一?个|上)(?=.)", "", m["q"]))) else None
    if (m := re.fullmatch(rf"{_ASK}(?:在|就在|到|去)(?P<at>[^，,\s]{{2,10}}?)(?:里面?|里头|上面?|中){_ASK}{_VERB}(?:一下)?[，,\s]*(?P<q>.{{1,30}}?){_END}", s)) and m["at"] in (title or "") and (q := _clean(m["q"])):
        return Want(q)
    return None


def asks(text: str) -> bool:
    """明说了去网上搜、在框里搜：话里带着问号也是叫我动手，不是要我回答。"""
    s = str(text or "").strip()
    return re.search(r"上网|网上|百度|搜", s) is not None and (box(s) is not None or bool(web(s)))


def just_go(text: str) -> bool:
    """“行，搜吧”“点搜索”：刚把字打进框里，叫我按下去。光说“确定”，说的是眼前那个确定按钮，不归这里。"""
    return "确定" not in text and _GO_ONLY.fullmatch(re.sub(r"[。.!！\s]+$", "", text.strip())) is not None


def again(text: str, last: str) -> Optional[str]:
    """刚搜过 last，这句是换一样接着搜 → 新的那几个字：“那重庆呢”“换成雨衣”“前面加上不锈钢”。"""
    s = re.sub(r"[。.!！?？~～\s]+$", "", str(text or "").strip())
    if not last or not 2 <= len(s) <= 36:
        return None
    if (m := _MORE.fullmatch(s)) and (q := _clean(m["q"])) and not _WHO.search(q):
        return q + last if m["at"][0] in "前开" else last + ("" if re.search("[A-Za-z]$", last) is None else " ") + q
    if re.fullmatch(r"(?:再|重新)(?:搜|查)一?[遍次下回]", s):
        return None      # “再搜一遍”：搜的还是刚才那个
    if (m := re.fullmatch(r"(?:把|将)?(?P<a>.{1,8}?)(?:换成|改成|换为|改为)(?P<b>.{1,10}?)(?:再?搜(?:一?[下遍次])?)?", s)) and m["a"] in last:      # “把保温换成焖烧”
        return last.replace(m["a"], _clean(m["b"]) or m["a"], 1)
    if (m := re.fullmatch(r"(?:再|还|也|给我|帮我)*(?:加上?|添上?|补上?)(?:个|一个)?(?P<q>.{1,10}?)(?:[一二两俩三四五六]个字)(?:再?搜(?:一?[下遍次])?)?", s)) and (q := _clean(m["q"])):
        return last + q
    s = re.sub(rf"^{re.escape(last)}(?=不对|错了|不是|[，,\s])[，,\s]*", "", s) or s      # “保温杯不对，是焖烧杯”
    s = re.sub(r"^(?:不要|不是|不搜|别搜)(?:这个|那个|它)?了?[，,\s]*(?:改?搜|改成|换成|查)", "换成", s)
    s = re.sub(r"^(?:改一?下|换一?下|改改)[，,\s]+(?:搜)?", "换成", s)
    if m := _NOT_THIS.fullmatch(re.sub(r"^(?:(?:不对|错了|搜错了|写错了|说错了|打错了|哎呀?)[，,\s]*)+", "", s)):      # “错了，是雨靴不是雨鞋”：只认“是”的那个
        a, q = (m["a"] or m["a2"]).strip(" ，,"), _clean(m["b"] or m["b2"])
        return last.replace(a, q, 1) if q and a in last else q if q and _akin(q, last) else None
    if (m := _SWAP.fullmatch(s)) and (q := _clean(re.sub(r"^一?个(?=.{2})", "", m["q"]))) and not _CHAT.search(q) and not re.search(r"^一|吧|\s(?=[\u4e00-\u9fff])", q):
        if _MIXED.fullmatch(q):      # “换成蓝色的”：还是雨伞，要蓝色的
            return q.rstrip("的") + "的" + last if len(last) <= 6 else None
        return _put(q, last) if not q.endswith("的") and (_akin(q, last) or re.search("搜|查", s)) else None
    if (m := _NEXT.fullmatch(s)) and not _NOT_NEXT.search(m["q"]) and not _WHO.search(m["q"]):
        if s.endswith("的呢"):      # “黑色的呢”
            return m["q"] + "的" + last if len(last) <= 6 else None
        return _put(m["q"], last) if _akin(m["q"], last) or re.match(r"(?:嗯|哦|[，,\s])*那", s) else None
    return None


def _akin(q: str, last: str) -> bool:
    """像是跟刚才搜的一类：有一样的字（雨伞、雨衣），或者都带地名。“换成静音模式”“改成下午三点”跟雨伞不沾边，说的多半是别的事，交给看屏幕的。"""
    words = lambda v: set(re.findall(r"[a-z]+|\d+|[\u4e00-\u9fff]", v.lower())) - set("的了是一不在个")      # noqa: E731
    return bool(words(q) & words(last)) or q in CITIES and any(c in last for c in CITIES)


def said_in(url: str, text: str) -> str:
    """这个搜索网址搜的是哪几个字。"""
    from urllib.parse import parse_qsl, unquote, urlsplit
    at = urlsplit(url)
    some = [v.strip() for _, v in parse_qsl(at.query)] + [unquote(at.path.rstrip("/").rsplit("/", 1)[-1]).strip()]
    flat = lambda v: re.sub(r"[\s，,]+", "", v)      # noqa: E731
    return max((v for v in some if v and (flat(v) in flat(text) or re.search(r"[\u4e00-\u9fff]", v))), key=len, default="")


def _put(q: str, last: str) -> str:
    """“成都天气”里换成“重庆”→ 重庆天气；不是换地名就整个换掉。"""
    was = next((c for c in CITIES if c in last), "")
    if was and q in CITIES and last != was:
        return last.replace(was, q, 1)
    return q
