"""填表时的平常话：改刚填的（“最后一位是7，不是1”“下划线换成点”“是程小满，工程的程”），和绕着弯说的内容（“成都，城市那个”“我是男的，三十四了”）。

改：对着框里现在那几个字改。他说“不是1”，末尾就得真是1；要去掉的字，框里就得真有。对得上才动手，对不上问一句，不瞎改。
说改的是哪一栏就是哪一栏；没说，先看刚填的那栏对不对得上，再看别的栏里是不是只有一栏对得上。
填：把绕着弯的话理成“哪一栏填什么”，还交给 formtalk 去认、去写。每个字都要有着落，剩下没着落的就不算。
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import formtalk as ft
from . import gist
from .seek import CITIES

_H = r"\u4e00-\u9fff"
_D = rf"[\d{ft._DH}]"
_END = r"(?=$|[，,。；;！!\s]|不是|而不是|不对|就行|就好|吧|啊|呀)"
_SKIP = re.compile(r"(?:(?:上|下|左|右)(?:头|面|边)?(?:没有?|不带|带|有)[草雨木水日火土金竹心口女王石山](?:字头|字旁|字底)?|[，,。；;！!、\s]|哎呀|哎|诶|欸|呃|嗯|哦|噢|啊|呀|哈|啦|了|喽|吧|呢|嘛|都不对|不对|不是(?=[，,\s])|(?:删[了掉]?|清[了掉空]?|去掉|擦掉|不要了?)(?=[，,\s]*(?:重新|重写|重填|重输|改成|换成|写成))|重写|重填|重输|[换改]一?个(?=[，,\s])|写错了?|打错了?|填错了?|点错了?|选错了?|听错了?|搞错了?|弄错了?|说错了?|输错了?|记错了?|错了|有错|有误|写倒了?|"
                   r"我说的是|应该|就是|就行|就好|就可以|你|给我|帮我|给|麻烦|请|把|将|那个|这个|里头|里面|里边|上头|的|再改(?:一下|改)?|改一?下|改改|重新(?:写|填|输|来)?(?:一?下|一遍)?|再|又|还|也|是|我|才|刚才|刚刚|刚|刚填|填的|写的|那一?栏|这一?栏|那儿|那里|这里|里|地方|最开始|一开始|最前面(?=那)|之前|前面(?=那个)|"
                   r"年份|月份|日期|日子|日号|楼层|门牌号?|楼号|中间(?:那|的)?个?|上一个|前一个|多(?:打|写|填|输)?了一位|换过来|改过来|别的(?:都)?(?:不动|没错|不变|对的?)|其他(?:的)?(?:都)?(?:不动|没错|不变|对的?)|少了?[一两]?[位个](?:数字?)?(?=[，,\s])|号码|第.{1,2}[位个](?:数字?|字)?(?:没错|是对的|没问题|对的)|看一?下|行不行|好不好|谢谢)")
_WRONG = re.compile(r"才对|错|不对|不是|反了|倒了|漏|少|多|应该|重|改")
_COUNT = {"一": 1, "两": 2, "俩": 2, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_UNIT = r"(?:位数字?|位数|位|个数字?|个数|数|个字母|个字|字母|数字?|个)"
_IS = r"(?:[，,\s]*(?:反了|错了|不对|弄反了|写反了|倒了|说反了))?[，,\s]*(?:应该|要|才|得|就)*(?:是|为|改成|换成|改为|改|填|写成?)?[，,\s]*"
_ONE = rf"(?:{_D}{{1,6}}|[A-Za-z]{{1,3}}|(?![谁啥什哪吗呢])[{_H}])"
_NOT_X = rf"(?:[，,\s]*(?:而)?不是(?P<x>{_D}{{1,6}}|[A-Za-z]{{1,3}}|[{_H}])(?={_END[3:-1]}))?"
Op = Tuple[re.Pattern, Callable]


# ---------------------------------------------------------------- 一处一处怎么改：给出现在的字，回改好的；对不上回 None

def _nums(s: str) -> str:
    """话里的数字写成阿拉伯数字：“二十六号”→ 26号，“四四”→ 44。"""
    return re.sub(rf"[{ft._DH}十百千万\d]+", lambda m: str(ft.number(m[0])) if re.search("[十百千万]", m[0]) and ft.number(m[0]) is not None else ft._digits(m[0]), s)


_NAMED_SIGN = re.compile(r"[点杠]|下划线|下滑线|横线|横杠|斜杠|空格|艾特|逗号|句号|井号")


def _as(x: str, old: str) -> Optional[Callable[[str], str]]:
    """他嘴上说的 x，在框里是怎么写的 → 换写法的函数；框里没有回 None。"""
    x = _bare(x)
    ways = [lambda v: v, _nums, lambda v: ft._digits(v), lambda v: _sign(v), lambda v: v.lower(), lambda v: v.upper()]
    return next((w for w in ways if w(x) and w(x) in old), None)


def _sign(v: str) -> str:
    return {"逗号": "，", "句号": "。"}.get(v) or (ft._symbols(v) if _NAMED_SIGN.search(v) else v)


def _bare(x: str) -> str:
    return re.sub(rf"^(?:里面?|里头|中间|后面|前面|那个|这个|一?个|字母|数字|的)+(?=.)|(?<=.)(?:这个字|那个字|[一两二三]个字|几个字|那?个?字母|这几个字|字|的|给我|那里)$", "", x.strip(" ，,“”\"'「」"))


def _put(y: str, old: str) -> str:
    """要写进去的那几个字：框里是号码、字母的，念出来的数字、符号换成字符。"""
    y = _bare(y)
    if re.fullmatch(rf"{_D}+|[{ft._DH}十百]+", y) and re.search(r"\d", old):
        return _nums(y)
    return _sign(y) if _NAMED_SIGN.fullmatch(y) else _nums(y) if re.search(r"\d", old) and re.search(rf"[{ft._DH}十]", y) else y


_LAST_ONE = re.compile(rf"{_UNIT}|尾号|尾数|是|为|改|换|填|写|应该|要")


def _tail(m, old: str) -> Optional[str]:
    y = gist.char_of(m["note"]) if m["note"] else _put(m["y"], old) if m["y"] else ""
    if m["note"] and not y or y and not _LAST_ONE.search(m[0][:m.start("note" if m["note"] else "y") - m.start()]):
        return None      # “后退”“后天”“后面”：没说几位，也没说是、改成
    n = _COUNT.get(m["n"] or "", 1)
    if y and re.fullmatch(r"\d+", y):
        if m["n"] and len(y) != n:
            return None
        n = len(y)
    elif y:
        n = len(y)
    if not old or len(old) <= n and n > 1:
        return None
    if re.search("位|数", m[0]) and not re.fullmatch(r"[\dA-Za-z]+", old[-n:]) or re.fullmatch(r"\d+", y) and not re.search(r"[\dA-Za-z]$", old):
        return None      # “最后一位是7”说的是号码，不是备注里最后那个字
    if not y:
        return old[:-n] + old[-n:][::-1] if re.search("反|倒", m[0]) and n == 2 else None
    if re.search(r"\d$", old) != None and not re.search(r"[\dA-Za-zXx]$", y):      # noqa: E711
        return None
    if m["x"] and not old.endswith(_put(m["x"], old)):
        raise Mismatch(old[:-n] + y)
    return old[:-n] + y


class Mismatch(Exception):
    """他说“不是1”，可末尾现在不是1：不能直接改，问一句。"""


def _nth(m, old: str) -> Optional[str]:
    if m["k"]:
        k = ft.number(m["k"].replace("两", "二"))
        k = len(old) - k if m["from"] else (k or 0) - 1
    else:
        k = len(old) // 2 if len(old) % 2 else -1
    y = gist.char_of(m["note"]) if m["note"] else _put(m["y"], old)
    if k is None or not 0 <= k < len(old) or len(y) != 1:
        return None
    if re.match(r"\d", old[k]) and not re.match(r"[\dXx]", y):
        return None
    if m["x"] and old[k] != _put(m["x"], old):
        raise Mismatch(old[:k] + y + old[k + 1:])
    return old[:k] + y + old[k + 1:]


def _which(m, old: str) -> Optional[str]:
    """“敏字错了，是明天的明”：点了名是哪个字。"""
    c = gist.char_of(m["note"])
    return old.replace(m["x"], c, 1) if c and old.count(m["x"]) == 1 and len(old) <= 12 else None


def _surname(m, old: str) -> Optional[str]:
    c = gist.char_of(m["note"]) if m["note"] else m["y"]
    return c + old[1:] if c and c in ft._ONE_SURNAME and re.fullmatch(rf"[{_H}]{{2,4}}", old) and old[0] in ft._ONE_SURNAME and (not m["x"] or m["x"] == old[0]) else None


def _unit(m, old: str) -> Optional[str]:
    """“是三楼”“五十二号，不是五十号”：地址里就那么一个几楼、几号。"""
    has = list(re.finditer(rf"([{ft._DH}十百\d]+)({m['u']})", old))
    if len(has) != 1:
        return None
    y = _nums(m["y"]) if has[0][1].isdigit() else m["y"]
    return old[:has[0].start(1)] + y + old[has[0].end(1):]


def _case(m, old: str) -> Optional[str]:
    big, part = "大" in m["c"], m["p"] or ""
    turn = str.upper if big else str.lower
    at = re.search(r"[A-Za-z]", old)
    if at is None:
        return None
    if re.search("首|第一|开头|前面", part):
        new = old[:at.start()] + turn(at[0]) + old[at.end():]
    elif "最后" in part:
        i = max(i for i, c in enumerate(old) if c.isalpha() and c.isascii())
        new = old[:i] + turn(old[i]) + old[i + 1:]
    else:
        new = turn(old)
    return new if new != old else None


def _lack(m, old: str) -> Optional[str]:
    y = _put(m["y"], old)
    if m["a"]:
        way = _as(m["a"], old)
        if way is None or old.count(way(_bare(m["a"]))) != 1:
            return None
        a = way(_bare(m["a"]))
        return old.replace(a, a + y if re.match("后", m["side"]) else y + a, 1)
    if m["side"]:
        return old + y if re.match("后|末|最后", m["side"]) else y + old
    if re.fullmatch(r"\d+", old) and re.fullmatch(r"\d", y):      # “少了个零”：1500 → 15000
        spots = {old[:i] + y + old[i:] for i in range(len(old) + 1)}
        return old + y if old.endswith(y) or len(spots) == 1 else None
    return None


def _extra(m, old: str) -> Optional[str]:
    way = _as(m["y"], old)
    if way is None:
        return None
    y = way(_bare(m["y"]))
    runs = [r for r in re.finditer(rf"(?:{re.escape(y)})+", old)]
    twice = [r for r in runs if len(r[0]) > len(y)]
    at = twice[0] if len(twice) == 1 else runs[0] if len(runs) == 1 else None
    return old[:at.start()] + old[at.start() + len(y):] if at is not None else None


def _join(m, old: str) -> Optional[str]:
    y = _put(m["y"], old)
    y = re.sub(r"[一两二三四五六]个字$", "", y) or y
    if not y or old.endswith(y) and re.match("后|末|最后", m["side"]) or gist_question(y) or re.search(r"搜|查一|打开|发给|删|滚|播放|重新", y):
        return None
    return old + y if re.match("后|末|最后", m["side"]) else y + old


def gist_question(s: str) -> bool:
    return ft._QUESTION.search(s) is not None


def _cut(m, old: str) -> Optional[str]:
    x = _bare(m["x"])
    if k := re.fullmatch(r"(?P<q>.{2,10}?)(?:的)?[那这]一?句(?:话)?", re.sub(r"^(?:里面?|里头|的)", "", m["x"].strip(" ，,"))):      # “先打电话那句不要了”
        bits = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", old)
        bits = bits if len(bits) > 1 else re.findall(r"[^，,]+[，,]?", old)
        has = [b for b in bits if k["q"] in b]
        if len(has) == 1 and len(bits) > 1:
            return "".join(b for b in bits if b is not has[0]).rstrip("，,；;")
    if k := re.fullmatch(rf"(?P<at>最后|末尾|后面|第一|开头|前面)(?:那|这|的)?(?P<n>[一两二三四])?(?P<u>句话?|个字母?|位|个数字?|个)(?:话)?", m["x"].strip(" ，,")):
        back = k["at"][0] in "最末后"
        if k["u"][0] == "句":
            bits = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", old)
            bits = bits if len(bits) > 1 else re.findall(r"[^，,]+[，,]?", old)
            if len(bits) < 2:
                return None
            return "".join(bits[:-1]).rstrip("，,；;") if back else "".join(bits[1:])
        n = _COUNT.get(k["n"] or "一", 1)
        return (old[:-n] if back else old[n:]) if len(old) > n else None
    way = _as(x, old)
    if way is None or len(x) == 1 and (x in "先别都也" or _SKIP.fullmatch(x)) and "字" not in m["x"]:      # “先不要”不是要去掉“先”字
        return None
    x = way(x)
    if x == old or old.count(x) != 1 and not re.search("后面|最后", m["x"]):
        return None
    i = old.rfind(x)
    return old[:i] + old[i + len(x):]


def _swap(m, old: str) -> Optional[str]:
    x, y = m["x"], m["y"]
    if (said := gist.notes(y)) and len(said) == 1:      # “张改成立早章”
        y = said[0]
    way = _as(x, old)
    if way is None or gist_question(y) or old.count(way(_bare(x))) != 1:
        return None
    new = _bare(y) if way(_bare(x)) == _bare(x) and not re.search(r"\d", _bare(x)) and not _NAMED_SIGN.fullmatch(_bare(y)) else _put(y, old)
    return old.replace(way(_bare(x)), new, 1)


def _not(m, old: str) -> Optional[str]:
    x, y = (m["x"], m["y"]) if m["y"] else (m["x2"], m["y2"])
    y = re.sub(r"^(?:应该|要)?(?:是|叫)", "", y)
    if not y or "是" in y or len(y) > len(x) + 6:
        return None
    if re.fullmatch(rf"[{ft._DH}十百千万\d]+", x) and not re.fullmatch(rf"[{ft._DH}十百千万\dA-Za-z]+", y):      # “写得乱七八糟，不是二百六十六”
        return None
    if _put(y, old) in old and _as(x, old) is None:
        return old      # 改好了又解释一遍：“二十六号，不是二百六十六”
    return _swap({"x": x, "y": y}, old)


_DATE = re.compile(r"(\d{4})([-/.年])(\d{1,2})([-/.月])(\d{1,2})(日?)")


def _day(m, old: str) -> Optional[str]:
    """只说了年、月、日里的一样。"""
    d = _DATE.search(old)
    if d is None:
        return None
    two = lambda n: f"{n:02d}" if len(d[3]) == 2 and len(d[5]) == 2 else str(n)      # noqa: E731
    u, y = m["u"], ft.number(m["y"])
    was = {"年": d[1], "月": d[3], "日": d[5], "号": d[5]}[u]
    if y == int(was):
        return old
    if m["x"] and ft.number(m["x"]) != int(was) and not (u == "年" and int(was) % 100 == ft.number(m["x"])):
        return None
    if y is None or u == "月" and not 1 <= y <= 12 or u in "日号" and not 1 <= y <= 31:
        return None
    if u == "年":
        y = y if y > 1000 else 1900 + y if y > 30 else 2000 + y
        return old[:d.start(1)] + str(y) + old[d.end(1):]
    i = 3 if u == "月" else 5
    return old[:d.start(i)] + two(y) + old[d.end(i):]


def _char(m, old: str) -> Optional[str]:
    said = gist.notes(m["note"])
    new = gist.respell(old, said) if said and 2 <= len(old) <= 12 else None
    return new


_SIDE = r"(?:前面|前边|前头|最前面|开头|后面|后边|后头|末尾|最后面?|结尾)"
_OPS: Tuple[Op, ...] = tuple((re.compile(p), f) for p, f in (
    (rf"(?:最后面?|末尾|尾号|尾数|尾巴|最末尾?|末|后面?|结尾)(?:上|里)?(?:的|那|这)?(?:(?P<n>[一两俩二三四1-4])?{_UNIT})?(?:{_IS})(?:(?P<note>[{_H}]{{1,5}}的[{_H}])|(?P<y>{_ONE}))(?=[，,。\s]|$|不是|而不是|吧|啊|呀|才对){_NOT_X}", _tail),
    (rf"(?:最后|末尾|后)(?P<n>[两二俩2])(?:{_UNIT})?(?:写|弄|说|打|搞)?(?:反|颠倒|倒)了(?P<y>(?!))?(?P<x>(?!))?(?P<note>(?!))?", _tail),
    (rf"(?:(?P<from>倒数)?第(?P<k>[{ft._DH}十\d]{{1,2}})(?:{_UNIT})|中间(?:的|那个|那)?(?:{_UNIT}))(?:{_IS})(?:(?P<note>[{_H}]{{1,5}}的[{_H}])|(?P<y>{_ONE}))(?=[，,。\s]|$|不是|而不是|吧|啊|呀|才对){_NOT_X}", _nth),
    (r"(?P<p>(?:第一|前面那|开头那|最前面那)个(?:字母)?|首字母|开头(?:那个|的)?(?:字母)?|最后一个(?:字母)?|全部?|都|字母)?(?:都|要|得|该|是|改成|换成|用|应该)*(?P<c>大写|小写)(?:的|字母)?", _case),
    (rf"(?:(?P<a>[^，,。\s]{{1,12}}?)(?:的)?)?(?P<side>{_SIDE})?(?:还|又|给我)*(?:少|漏|缺|落|掉|丢)(?:打|写|填|输|掉)?(?:了)?(?:一?个|[两俩])?(?:字母|数字|字)?(?P<y>{_ONE}|点|下划线|横杠){_END}", _lack),
    (rf"(?P<a>[^，,。\s]{{1,12}}?)(?:的)?(?P<side>{_SIDE})(?:再|还|给我|要|得)*(?:加上?|添上?|补上?|加个|插)(?:一?个)?(?:字母|数字|字)?(?P<y>{_ONE}|点|下划线|横杠){_END}", _lack),
    (rf"多(?:打|写|填|输|加)?(?:了)?(?:一?个|[两俩])?(?:字母|数字|字)?(?P<y>{_ONE}|点|下划线|横杠){_END}", _extra),
    (rf"(?P<side>最后|后面|末尾)(?:还)?(?:少|漏)了?一?[位个](?:数字?)?[，,\s]*(?:应该)?(?:是|有个?)(?P<y>{_ONE}){_END}", _join),
    (rf"(?P<x>(?!是|叫)[{_H}])(?:那个|这个)?字?(?:错了|不对|写错了)?[，,\s]*(?:应该)?(?:是|用|写成?|改成)(?P<note>[{_H}]{{1,5}}的[{_H}]|[{_H}]{{2,3}}[{_H}])字?{_END}", _which),
    (rf"姓(?:错了|不对|写错了)?[，,\s]*(?:应该)?(?:是|改成|姓)?(?:(?P<note>[{_H}]{{1,5}}的[{_H}])|(?P<y>[{_H}]))(?:[，,\s]*不(?:是|姓)姓?(?P<x>[{_H}]))?{_END}", _surname),
    (rf"(?:是)?(?P<y>[{ft._DH}十百\d]{{1,5}})(?P<u>楼|层|号楼|号|室|栋|幢|单元|弄|岁)(?:[，,\s]*(?:而)?不是(?P<x>[{ft._DH}十百\d]{{1,5}})(?P=u)?)?{_END}", _unit),
    (rf"(?P<side>最后|后面|末尾)(?:还|再)(?:有|得有|差)一?个?(?P<y>{_ONE}){_END}", _join),
    (rf"(?P<side>{_SIDE})(?:再|还|也|给我|帮我|要|得)*(?:加上?|添上?|补上?|接上?|加个|写上)(?:一?[个句])?[，,\s]*(?P<y>[^，,。；;]{{1,30}}?)(?:[一两二三四五六]个字)?{_END}", _join),
    (rf"(?:是|改成)?(?P<y>[{ft._DH}十\d]{{1,4}})(?P<u>[年月日号])(?:份|的|生的?|出生的?)*(?:[，,\s]*(?:而)?不是(?P<x>[{ft._DH}十\d]{{1,4}})[年月日号](?:份|的)?)?{_END}", _day),
    (rf"不是(?P<x>[{ft._DH}十\d]{{1,4}})[年月日号](?:份|的)?[，,\s]*(?:而)?是(?P<y>[{ft._DH}十\d]{{1,4}})(?P<u>[年月日号])(?:份|的|生的?|出生的?)*{_END}", _day),
    (rf"(?P<x>[^，,。]{{1,14}}?)(?:都|全)?(?:改成?|换成?|改为|换为|写成)(?P<y>[^，,。；;]{{1,20}}?){_END}", _swap),
    (rf"(?P<x>[^，,。]{{1,12}}?)(?:都|给我|给|帮我)?(?:去掉|去了|删掉|删了|删除|不要了|不要|去除|拿掉|抹掉){_END}", _cut),
    (rf"(?:去掉|删掉|删了|去了)(?P<x>[^，,。]{{1,12}}?){_END}", _cut),
    (rf"(?P<y>[^，,。]{{1,16}}?)[，,\s]*(?:而)?不是(?P<x>[^，,。]{{1,16}}?){_END}(?P<x2>(?!))?(?P<y2>(?!))?|不是(?P<x2_>[^，,。]{{1,16}}?)[，,\s]*(?:而)?是(?P<y2_>[^，,。]{{1,16}}?){_END}", lambda m, old: _not({"x": m["x"], "y": m["y"], "x2": m["x2_"], "y2": m["y2_"]}, old)),
    (rf"(?:(?:那个|这个)?[{_H}]?(?:字)?(?:应该)?(?:是|用|写成?|读)?)?(?P<note>(?:[{_H}]{{1,5}}的[{_H}](?:字)?[，,\s]*)+|[{_H}]{{2,3}}[{_H}])(?:[，,\s]*不是(?:[{_H}]{{1,5}}的)?[{_H}])?{_END}", _char),
))
_SWAP_BOXES = re.compile(r"(?:[，,\s]|跟|和|与|还有|两个|两栏|这|那|填|写|弄|搞|放|位置|都|了|呃|嗯|哎呀?|你|给|我|帮|把|将|的|里|内容|一下|吧|过来|对调|调换|互换|换|调|反|颠倒|串|倒|个儿?)*")
_REDO = re.compile(r"重新|重写|重填|重输|换一个|换个|改一个")
_HOST = re.compile(r"(?:错了|不对|[，,\s])*(?:的?(?:后缀|后面|后半截|艾特后面|@后面))?(?:错了|不对|[，,\s])*(?:应该)?(?:是|改成|换成|用)(?P<h>[A-Za-z0-9一二三六]{2,12}(?:\s*(?:点|\.)\s*[A-Za-z]{2,4})?)(?:的|邮箱)*(?:[，,\s]*不是.{2,8})?")
_FINE = re.compile(r"(?:[，,\s]|那一?栏|这一?栏|是|都|就)*(?:对的?|没错|没问题|不用[改动]|不[改动]|别[改动])(?:了|的|啊|[，,\s])*")
_FLIP = re.compile(rf"不是(?P<x>[^，,。\s是]{{1,6}}?)[，,\s]*(?:而)?是(?P<y>[^，,。\s是]{{1,6}})(?=$|[，,。\s])")
_CLEARS = re.compile(r"(?:[，,\s]|那一?栏|这一?栏|那个|里面?|的|先|都|全|给我|帮我|你|就|也)*(?:(?:删掉|删了|清空|清掉|清了|清除|不要了|不填了|不写了|去掉|擦掉|留空|空着)(?:吧|了|啊|先|就行|就好|就|给我|帮我|[，,\s])*)+")
_SEX = re.compile(r"(?:我)?(?:是)?(?:个)?(?P<o>[男女])(?:的|生|士|孩|性)?" + _END)
_CODES = frozenset({"email", "phone", "zip", "qq", "idno", "website", "wechat", "age", "salary"})
_ADDS = re.compile(rf"{_SIDE}(?:再|还|也|给我|帮我|要|得)*(?:加|添|补|接|写)")
_NAMES = ("name", "to", "urgent", "surname", "given", "user", "sender")


def _one(text: str, old: str, box: ft.Box) -> Optional[str]:
    """这半句里说的改动，一处处改完；有一个字没着落，回 None。"""
    now, did = old, 0
    s = text
    while s:
        if did and (m := re.match(r"(?:哦|啊|呃|[，,\s])*(?:不对(?!的)|不是(?=[，,\s])|说错了|错了)", s)):      # “第三位是一，哦不对……第四位才是一”
            now, did, s = old, 0, s[m.end():]
            continue
        hit = None
        for pat, how in _OPS:
            if (m := pat.match(s)) and m.end():
                try:
                    new = how(m, now)
                except Mismatch as e:
                    if s[m.end():].strip(" ，,。吧啊呀"):
                        continue
                    raise e
                if new is not None and (new or how is _cut):
                    hit = (new, m.end())
                    break
        if hit is not None:
            now, s, did = hit[0], s[hit[1]:], did + 1
            continue
        m = _SKIP.match(s)
        if m is None or not m.end():
            return None
        s = s[m.end():]
    return now if did else None


def _like(a: str, b: str) -> bool:
    """两个名字像不像同一个：一样长，至少一个字一样或者读音一样。"""
    from .phonetic import table
    t = table()
    same = sum(x == y or gist._near(t.get(x), t.get(y)) for x, y in zip(a, b))
    return a != b and len(a) == len(b) and same * 2 >= len(a) and same >= 1


_CHANGED = re.compile(r"不对|不是|不叫|错|应该|改|换|重新|重写|我说的|才对")


def _whole(text: str, old: str, lead: str = "") -> Optional[str]:
    """整个重说一遍：“是程小满，工程的程”“再改一下，王可，可以的可”。"""
    s = text.strip(" ，,。")
    while (m := _SKIP.match(s)) and m.end() and len(s) > m.end():
        s = s[m.end():]
    s = re.sub(r"^(?:叫|写成?|填|改成|换成)+|(?:吧|啊|呀|才对|就行|就好)+$", "", s).strip(" ，,")
    if (m := re.match(rf"(?:不是|不叫)(?P<x>[{_H}]{{2,4}}?)[，,\s]*(?:而)?(?:是|叫)", s)) and (m["x"] == old or _like(m["x"], old)):
        s = s[m.end():]
    value, said = gist.split_note(s)
    if said and (new := gist.respell(value, said)) and _like(new, old):
        return new
    # “我是老师”“我叫你呢”跟名字像也不算：得说了错了、应该是，才是在改
    return value if value == s and _CHANGED.search(lead + text) and _like(value, old) and re.fullmatch(rf"[{_H}]{{2,4}}", value) and re.search(r"^(?:[，,\s]|上一个|前一个|填|写|不对|不是|错了|哎呀?|呃|嗯)*(?:应该|我(?:说的)?|名字)?(?:是|叫)", text) else None


def _segments(s: str, boxes: Sequence[ft.Box], memo: ft.Memo) -> List[Tuple[List[ft.Box], str]]:
    """按他提到的栏名切开 →[(说的可能是哪几栏, 那半句)]；没提栏名的，栏是空的。"""
    has = [b for b in boxes if b.key in memo.filled]
    marks = []
    for h in ft._names(s, boxes):
        if h.kind in _NAMES and h.box is None:      # “名字”也可能写在“收件人”那一栏
            some = [b for k in _NAMES for b in has if b.kind == k and (k != "user" or h.kind == "user")] or [b for b in has if b.kind == "user"]
        else:
            b, more = ft._match(h, boxes, (), memo)
            some = [x for x in ([b] if b is not None else more) if x.key in memo.filled]
        if marks and marks[-1][2][0].kind in ft._PROSE and not re.search(r"[，,。\s]$", s[:h.start]):
            continue      # “备注里先打电话那句不要了”：电话是内容
        if some:
            marks.append((h.start, h.end, some))
    out, at = [], 0
    now: List[ft.Box] = []
    for a, b, some in marks:
        if s[at:a].strip(" ，,。") or now:
            out.append((now, s[at:a]))
        now, at = some, b
    out.append((now, s[at:]))
    return out


def fix(s: str, boxes: Sequence[ft.Box], memo: Optional[ft.Memo]) -> Optional[ft.Talk]:
    """改刚填的；说了是哪一栏的，页面上本来就填着的也改。认不全、对不上的回 None。"""
    memo = memo or ft.Memo(where="", at=0.0)
    last = ft.find_again(memo.last, boxes)
    has = [b for b in boxes if b.key in memo.filled]
    memo = replace(memo, filled={**{b.key: b.el.value for b in boxes if b.type == "text" and not ft.is_empty(b, b.el.value)}, **memo.filled})
    if not memo.filled or len(s) > 60 or re.search(r"[他她它咱]|谁|为什么|怎么|是不是|[吗?？]$", s):
        return None
    got = _fix(s, boxes, memo, last, has)
    if got is None and (t := gist.mend(s, "删掉 清空 去掉 最后一位 尾号 末尾 换成 改成 大写 小写 下划线 后面 前面")) != s:
        got = _fix(t, boxes, memo, last, has)
    return got


def _fix(s: str, boxes, memo, last, has) -> Optional[ft.Talk]:
    parts = _segments(s, boxes, memo)
    named = [p for p in parts if p[0]]
    if len(named) == 2 and re.search(r"反了|颠倒|串了|倒了|对调|调换|互换|换过来", s) and all(_SWAP_BOXES.fullmatch(t) for _, t in parts):
        a, b = named[0][0][0], named[1][0][0]
        if a is not b and a.type == b.type == "text" and all(ft._fits(x, memo.filled[y.key]) or x.kind not in _CODES for x, y in ((a, b), (b, a))):
            return ft.Talk([ft.Step(a, "write", memo.filled[b.key], memo.say(a)), ft.Step(b, "write", memo.filled[a.key], memo.say(b))], sure=True)
    steps: List[ft.Step] = []
    lead = ""
    for i, (some, text) in enumerate(parts):
        if not some:
            if len(parts) > 1:      # 栏名前面那几个字：“哎呀都不对”“把”
                lead, rest = text, text
                while (m := _SKIP.match(rest)) and m.end():
                    rest = rest[m.end():]
                if rest:
                    return None
                continue
            some = ([last] if last is not None and last.key in memo.filled else []) + [b for b in has if b is not last]
        elif _FINE.fullmatch(text):
            continue
        elif some[0].type == "text" and _CLEARS.fullmatch(text):
            steps.append(ft.Step(some[0], "clear", word=memo.say(some[0])))
            continue
        step = _pick(text, some, memo, last, bool(parts[i][0]), lead)
        if step is None:
            return None
        if isinstance(step, ft.Talk):
            return step if len(parts) == 1 or len(named) == 1 else None
        steps.append(step)
    return ft.Talk(steps, sure=True) if steps else None


def _pick(text: str, some: Sequence[ft.Box], memo: ft.Memo, last: Optional[ft.Box], named: bool, lead: str):
    """这半句改的是候选里的哪一栏 → 一步；末尾对不上的回一句问话。"""
    hits, asks = [], []
    wrong = _WRONG.search(lead + text) is not None
    text = re.sub(r"(重新(?:写|填|改|输入?)|重写|重填)[成为](?=.{2})", r"\1，", text)      # “清掉重新写成季度总结”
    text = re.sub(r"(?<=[位个字])" + _FLIP.pattern, r"是\g<y>不是\g<x>", text)      # “第三位不是八是九”
    same = None
    text = re.sub(rf"(月份|日子|日期|年份)((?:错了|不对)?[，,\s]*(?:应该)?(?:是|改成?))([{ft._DH}十\d]{{1,4}})(?=$|[，,。\s])", lambda m: m[2] + m[3] + {"月": "月", "年": "年"}.get(m[1][0], "号"), text)
    text = re.sub(rf"^([{ft._DH}十\d]{{1,4}})([年月日号])改成?([{ft._DH}十\d]{{1,4}})\2$", r"不是\1\2是\3\2", text)
    for b in some:
        old = memo.filled[b.key]
        if b.type == "radio":
            if wrong and (m := re.search(r"[男女]", text)) and _SEX.fullmatch(_trim(text)) and (o := ft.option(b.options, m[0])) is not None and o.name.strip() != old:
                hits.append(ft.Step(b, "tick", o.name.strip(), memo.say(b), o))
            continue
        if b.type not in ("text", "pick"):
            continue
        try:
            new = _one(text, old, b) if b.type == "text" else None
        except Mismatch as e:
            asks.append((b, str(e)))
            continue
        if new is None and b.type == "text" and b.kind in _NAMES:
            new = _whole(text, old, lead)
        if new is None and b.kind == "email" and "@" in old and (named or b is last) and (m := _HOST.fullmatch(text)):
            host = ft._symbols(m["h"]).replace(" ", "").lower()
            host = ft._MAILS.get(ft._digits(host), host)
            new = old.partition("@")[0] + "@" + host if "." in host else None
        if new is None and b.type == "text" and named and _REDO.search(lead + text) and (v := re.sub(r"^(?:叫|填|写)(?=.{2})", "", _trim(text))) and (b.kind in ft._PROSE or ft._fits(b, v) == 2):      # “名字删掉重写，沈一诺”
            new = getattr(ft._write(b, v, bare=True)[0], "value", None)
        if new is None and b.type == "text" and wrong and (named or b.kind in ("phone", "email", "idno")) and b.kind not in ft._PROSE:      # “电话错了，应该是……”：整个重说
            v = _trim(text)
            step = ft._write(b, v, bare=True)[0] if v and ft._fits(b, v) == 2 and b.kind in ft._STRICT else None
            new = step.value if step is not None else None
        if new and (b.kind in _CODES and re.search(rf"[{_H}]", new) and not re.search(rf"[{_H}]", old) or not named and b is not last and _ADDS.search(text)):
            new = None      # 邮箱、电话里加不进汉字；没说哪一栏的“后面加上……”只接着刚填的那栏
        if new == old:      # 本来就是他说的那样：照样写一遍、念给他听
            same = same or (ft.Step(b, "write", old, memo.say(b)) if named or b is last else None)
            continue
        if new:
            hits.append(ft.Step(b, "write", new, memo.say(b)))
            if b is last or named:
                break
    if hits and (hits[0].box is last or len(hits) == 1):
        return hits[0]
    if not hits and same is not None and not asks:
        return same
    if not hits and asks:
        b, new = next((a for a in asks if a[0] is last), asks[0])
        return ft.Talk(ask=f"{memo.say(b)}现在是{memo.filled[b.key]}，改成{new}吗？", asked=b, choose=([b], new), sure=True)
    return None


def _trim(s: str) -> str:
    while (m := _SKIP.match(s)) and m.end() and len(s) > m.end():
        s = s[m.end():]
    return s.strip(" ，,。吧啊呀啦")


# ---------------------------------------------------------------- 绕着弯说的内容 → “哪一栏填什么”

NOT_NOW = re.compile(r"介绍一下(?:你|我|他|自己|咱)|^我(?:已经|刚|都)*叫了|(?:等会儿?|一会儿?|待会儿?|回头|以后|晚点|过会儿?|明天)(?:我)?(?:再|才)?(?:想|写|填|说|弄|补|看)|(?:先|暂时)(?:别|不)(?:填|写|改)(?:了|啊|吧|它|[，,\s])*$|不是(?:这个|那个)意思|听我说|(?:备注|留言)一下(?:就行|就好|吧|啊)*$|我(?:再)?想想")
_WHOSE = re.compile(r"(?:填|写|就写|就填|是|用)?(?:我|咱|俺)?(?:爸爸?|妈妈?|老公|老婆|父亲|母亲|爷爷|奶奶|姥姥|姥爷|外公|外婆|哥哥?|姐姐?|弟弟?|妹妹?|朋友|同事|孩子|儿子|女儿)的(?:名字|姓名|电话|手机号?|号码|地址|邮箱)[，,\s]*(?:叫|是|写|填)?[，,\s]*(?=.{2})")
_LOOSE_NAMES = ((r"岁数|年纪", "年龄"), (r"人名", "姓名"), (r"收件的人|收货的人|收东西的人", "收件人"), (r"寄件的人", "寄件人"), (r"收获地址", "收货地址"), (r"工资|薪水|月薪", "期望薪资"), (r"手机号吗", "手机号码"))
_LINK = re.compile(r"(?:[，,\s]|那一?[栏个格]|这一?[栏个格]|的话|里头|里面|里|那儿|那里|上面?(?=[填写])|嗯|呃|那个|就|你|给我|帮我|麻烦|直接|也|都|呢|啊|嘛|(?:填|写)(?:谁|什么|啥|哪个)(?:呢|来着|好呢?|啊)?)*"
                   r"(?P<v>(?:填写|填|写|输入|叫做?|是(?!不是)|选|改成|用|记)(?:一下|上|个|一个|成|的是)*)?(?:[，,\s]|嗯|呃|那个|就)*")
_NONE = re.compile(r"(?:[，,\s]|那一?栏|先|就|都|的|我|暂时)*(?:空着|不用(?:写|填|管)?|不(?:写|填)了?|跳过|别(?:写|填)|不管)(?:不用(?:写|填|管)|不(?:写|填)|就行|吧|了|啊|先|它|[，,\s])*")
_BOTH = re.compile(rf"(?:[，,\s]|把|将|都|也|给我|帮我|分别|一起|一块儿?)*(?:(?:填|写|弄|登记)(?:一下|上|了|好|进去)*)?[，,\s:：]*")
_HEAD = re.compile(r"^(?:嗯|呃|哎|那个|那|然后|还有|再|就|对了|好|[，,\s])+(?=.)")
_FACTS = (
    ("phone", re.compile(rf"(?:我的?)?(?:手机|电话|号码)?(?:是)?(?P<v>(?:1|幺|一){_D}{{10}})(?=[，,。\s]|$)")),
    ("name", re.compile(rf"(?:你好)?(?:我)?(?:姓[{_H}][，,\s]*)?(?:我)?(?:的?名字)?(?:叫|是)(?P<v>[{_H}]{{2,3}})(?=[，,。\s]|$)")),
    ("to", re.compile(rf"(?:寄|送|发|交)给(?P<v>[{_H}]{{2,3}})(?=[，,。\s]|$)")),
    ("address", re.compile(rf"(?:麻烦|请)?(?:寄|送|发)(?:到|去|往)(?P<v>[^，,。]{{4,30}}?[省市区县镇村路街道巷弄号楼栋座室层院园\d])(?:吧|就行)?(?=[，,。\s]|$)")),
    ("birthday", re.compile(rf"(?:我)?(?:是)?(?P<v>[{ft._DH}\d]{{2,4}}年[{ft._DH}十\d]{{1,3}}月[{ft._DH}十\d]{{1,3}}[号日]?)(?:出生|生)的?(?=[，,。\s]|$)")),
    ("job", re.compile(rf"(?:我)?(?:现在)?(?:是(?:做|个|一个|一名)?|做)(?P<v>[{_H}A-Za-z]{{1,8}}?(?:师|员|经理|主管|总监|助理|专员|顾问|编辑|记者|老师|医生|护士|司机|会计|翻译|律师|策划|运营))的?(?=[，,。\s]|$)")),
    ("gender", re.compile(r"(?:我)?(?:是)?(?:个)?(?P<v>[男女])(?:的|生|士|孩|性)?(?=[，,\s]|$|[今刚都岁\d" + ft._DH + "十])")),
    ("age", re.compile(rf"(?:我|今年|刚好?|满|都|已经|岁数|年龄|年纪|有|快|正好|虚岁|周岁|啊|[，,\s])*(?P<v>[{ft._DH}十\d]{{1,4}})(?:周?岁|了|喽|啦|咯|整|半)*(?=[，,。\s]|$)")),
    ("city", re.compile(rf"(?:我|人|现在|目前|家|就|是|来自|[，,\s])*(?:在|住在?|住)?(?P<v>{'|'.join(CITIES)})(?:市)?(?:的|人|这边|了|呢|住|这儿)*(?=[，,。\s]|$)")),
    ("salary", re.compile(rf"(?:我|想要?|希望|期望|要|能|最好|大概|差不多|薪资|工资|每个?月|一个?月|月薪|给|拿|到|有|[，,\s])*(?P<v>[{ft._DH}十百千万\d]{{2,8}})(?:块钱?|元)?(?:左右|上下)?(?:一个?月|每个?月|月薪|的工资|的薪资)(?:就行|吧|左右|上下)*(?=[，,。\s]|$)")),
    ("salary", re.compile(rf"(?:我)?(?:的)?(?:期望|希望|想要?)(?:是|拿|大概|差不多|要|在)*(?P<v>[{ft._DH}十百\d]{{1,4}}[万千][{ft._DH}\d]?)(?:左右|上下|块钱?|吧|就行)*(?=[，,。\s]|$)")),
    ("years", re.compile(rf"(?:有)?(?P<v>[{ft._DH}十\d]{{1,3}})年(?:的)?(?:工作)?经验(?=[，,。\s]|$)")),
    ("years", re.compile(rf"(?:我|已经|都|一共|总共|[，,\s])*(?:干|做|工作|从业|上班)(?:这行|这个|剪辑|设计)?(?:了)?(?:有|快)?(?P<v>[{ft._DH}十\d]{{1,3}})年(?:多|了|整)*(?=[，,。\s]|$)")),
)
_TICKS = re.compile(r"(?P<a>[^。；;]{0,60}?)(?P<x>须知|协议|条款|声明|隐私|规则|说明|默认地址|默认|承诺书?|告知书?)(?P<b>[^。；;]{0,60}?)(?:打(?:个|上)?[勾钩]|勾(?:上|选|一下|了|住)?|选上|点上|打上)(?:了|吧|啊|上|一下|呀)*")

_TICK_WORD = re.compile(r"[，,\s]|那个|这个|那份|下面|的|我|都|已经|也|把|给|它|帮|你|就|前面|那儿|上面|了|吧|啊|过|看完|读完|看|读|阅读|同意|知道|没问题|框|一下|个|上")


def _ticks(s: str) -> Optional[re.Match]:
    """“下面那个协议我看过了，帮我勾上”：叫勾哪一样。前后的话一个词一个词地认（见 gist.only）。"""
    m = _TICKS.fullmatch(s)
    return m if m and gist.only(_TICK_WORD, m["a"]) and gist.only(_TICK_WORD, m["b"]) else None


_FLUFF = re.compile(r"[，,\s]*(?:(?:嘛|呢|哦|啊|呀|啦)[，,\s]*(?:你)?(?:就|那就|帮我|给我)*(?:填写?|写|选|是|叫)?(?:个|上)?(?=[^，,\s吗?？])|(?:那儿|那里|这儿|那一?栏)(?:给我|帮我|就)*(?:点|选|勾)(?:一?个|上)?|(?:你|就|随便|帮我|给我|替我|再)*(?:填|写|加|来|就)(?:上)?(?:一?句|一条|一?个)(?:话)?[，,\s]*)")


_TICK_FIRST = re.compile(r"(?:把|将|给我|帮我|麻烦|请|这个|那个|就|我|都|给它|[，,\s])*(?:同意|接受|设(?:成|为|置为|置成)|勾(?:上|选|一下)|选上)(?:一下|这个|那个|那份|了|[，,\s])*(?P<x>须知|协议|条款|声明|隐私|规则|默认地址|默认|承诺书?|告知书?)(?:地址|吧|啊|了|一下|的)*")


_ASKS = re.compile(r"(?P<a>[^，,。]{0,14}?)(?:是不是|(?<!不)对不对|有没有|要不要|用不用)")
_BLANK = re.compile(r"(?:先|就|都|暂时)*(?:留空|空着|留白|不填|不写|不用[填写])(?:着|吧|了|就行|就好|就可以|先|它)*")


def asking(s: str) -> bool:
    """“姓名是不是写错了”：是在问，不是叫我写“不是写错了”。“备注写是不是能晚点送”是叫我写的。"""
    m = _ASKS.match(s)
    return m is not None and not re.search(r"写|填|输入|说|加|改成|换成", m["a"])


def unblank(talk: Optional[ft.Talk], memo: Optional[ft.Memo]) -> Optional[ft.Talk]:
    """“备注留空”：空着，不是写上“留空”两个字。"""
    if talk is None or not any(st.how == "write" and _BLANK.fullmatch(st.value) for st in talk.steps):
        return talk
    blank = [st for st in talk.steps if st.how == "write" and _BLANK.fullmatch(st.value)]
    steps = [ft.Step(st.box, "clear", word=st.word) if any(st is x for x in blank) else st for st in talk.steps
             if not any(st is x for x in blank) or not ft.is_empty(st.box, st.box.el.value) or memo is not None and st.box.key in memo.filled]
    return replace(talk, steps=steps, skip=talk.skip if steps else blank[-1].box, sure=True)


def denied(talk: Optional[ft.Talk], s: str) -> bool:
    """要写的正是他说“不是”的那个：“二十六号，不是二百六十六”，绝不能写成二百六十六。"""
    at = [(st.value, t) for st in (talk.steps if talk else ()) if st.how in ("write", "add") and st.value for t in (s, _nums(s))]
    return any(v in t and v not in re.sub(rf"不(?:是|叫|姓){re.escape(v)}", "", t) for v, t in at)


def tidy_up(s: str) -> str:
    """说的是谁的名字、栏名换了个叫法：先理成平常的样子。"""
    for pat, to in _LOOSE_NAMES:
        s = re.sub(pat, to, s)
    s = re.sub(r"((?:备注|留言|自我介绍|简介|说明)(?:那?里面?|里头)?)(?:就)?说(?=.{2})", r"\1写", s)
    s = re.sub(r"^我?在((?!家|这|那)[^，,。\s]{3,14}?)(?:上班|工作|任职|做事)(?=$|[，,\s])", r"公司是\1", s)
    s = re.sub(r"(公司|单位)(?:是|就)?在(?=.{2})", r"\1是", s)
    s = re.sub(r"(?:薪资|工资|月薪)(?:方面)?(?:期望|希望|想要?|大概|要)+(?:是|在)?(?=.)", r"期望薪资填", s)
    terms = list(ft._TERM.finditer(s))
    for m in reversed(terms):
        if (f := _FLUFF.match(s, m.end())) and f.end() < len(s) and ft._TERM.match(s, f.end()) is None:      # “岁数啊，岁数六十七”：念了一遍栏名
            s = s[:m.end()] + ("加上" if "加" in f[0] else "选" if re.search(r"点|选|勾", f[0]) else "填") + s[f.end():]
    if terms:
        s = re.sub(rf"(?<=[是叫填写])[，,\s]*(?:那个|那什么|嗯|呃|额)+[，,\s]*(?=[{_H}]{{2}})", "", s)
    s = re.sub(r"(?:[，,\s]|嗯|呃)*(?:填|写|叫)(?:谁|什么|啥|哪个)(?:呢|来着|好呢?|啊)[，,\s]*(?=(?:填|写|叫|就|嗯|呃).)", "", s)      # 自己问自己：“填谁呢，填韩松吧”
    return _WHOSE.sub("填", s)


def loosen(s: str, boxes: Sequence[ft.Box], memo: Optional[ft.Memo], fresh: bool) -> str:
    """绕着弯说的 → “年龄填34，性别填男”；理不出来、有字没着落，回空串。"""
    if len(s) <= 80 and (tick := _ticks(s) or _TICK_FIRST.fullmatch(s)) and (len(got := [b for b in boxes if b.type == "check" and tick["x"][:2] in b.name]) == 1):
        return f"勾上{got[0].name}"
    if len(s) > 80 or re.search(r"[他她它]|你(?:的|家|们|别)|[吗?？]$|(?:是|叫)(?:谁|什么|啥|哪)", s) or re.search(r"打开|关掉|文件夹|网页", s):
        return ""
    if m := re.fullmatch(rf"(?:你好[，,\s]*)?(?:我叫|我的名字是|我名字叫)(?P<v>(?![你他她它谁别什做车外了着过个一这那不没在上下去来到把被给让])[{_H}]{{2,4}}(?:[，,\s].+|(?<=.{{2}})[{_H}]{{1,5}}的[{_H}])?)", s):
        value = gist.spoken(m["v"])
        box = next((b for k in ("name", "to", "user") for b in boxes if k == b.kind and b.type == "text"), None)
        if box is not None and re.fullmatch(rf"[{_H}]{{2,4}}", value) and not re.search(r"[不没了吗呢啊的]", value) and ft._fits(box, value) == 2 and (ft.is_empty(box, box.el.value) or memo is not None and box.key in memo.filled):
            return f"{box.name}填{value}"
        return ""
    words = " ".join({w for b in boxes for k in b.kinds for w in ft.KINDS.get(k, ("", "", ""))[1].split() if len(w) >= 3} | {b.name for b in boxes if 3 <= len(b.name) <= 6})
    s = gist.mend(s, words)
    names = ft._names(s, boxes)
    if names and _TAIL.fullmatch(s[names[-1].end:]) and s[:names[-1].start].strip(" ，,。") and (first := _value_first(s, names[-1], boxes, memo)):
        return first
    marks = []
    for h in names:
        b, some = ft._match(h, boxes, [m[2] for m in marks], memo)
        if b is None and h.kind in _NAMES:
            b = next((x for k in _NAMES for x in boxes if x.kind == k), None)
        if b is None and not some:
            return ""      # 说了这页没有的栏：让原来那条路去往下翻
        if b is None or b.type in ("check", "secret"):
            return ""
        marks.append((h.start, h.end, b, h.word))
    if not marks:
        return _facts(s, boxes, memo) if memo is not None and fresh else ""
    head = s[:marks[0][0]].strip(" ，,。")
    tails = [s[m[1]:marks[i + 1][0] if i + 1 < len(marks) else len(s)] for i, m in enumerate(marks)]
    # “把名字跟电话填了，沈一诺，13800000058”
    if len(marks) > 1 and all(re.fullmatch(r"[，,\s]*(?:跟|和|还有|、|以及|与)[，,\s]*", t) for t in tails[:-1]) and (m := _BOTH.match(tails[-1])):
        values = gist.clauses(tails[-1][m.end():])
        return "，".join(f"{k[3]}填{v}" for k, v in zip(marks, values)) if len(values) == len(marks) and not _trim_head(head) and all(ft._fits(k[2], v) == 2 for k, v in zip(marks, values)) else ""
    out = []
    if _trim_head(head):
        return ""
    for (a, e, b, word), t in zip(marks, tails):
        if _NONE.fullmatch(t):
            continue
        if not t.strip(" ，,啊呀嗯呢") and len(marks) > 1:
            continue      # “岁数啊，岁数六十七”：念了一遍栏名
        v, told = t, False
        while (m := _LINK.match(v)) and m.end():
            told, v = told or bool(m["v"]), v[m.end():]
        v = re.sub(r"(?:就行了?|就好了?|就可以了?|吧|呗|喽|咯|啦)+[。，,\s]*$", "", v.strip(" ，,。"))
        v = v if b.kind in ft._PROSE else gist.spoken(re.split(r"[，,](?=知道的)", v)[0] + ("，" + m[1] if (m := re.search(r"[，,](知道的知.*)$", v)) else ""))
        if not v or NOT_NOW.search(v) or re.search(r"你|怎么|什么|为什么|呢$|吗$", v) and b.kind not in ft._PROSE or not told and not ft._shaped(b.kind, v):
            return ""
        out.append(f"{word}填{v}")
    return "，".join(out)


_TAIL = re.compile(r"(?:[，,\s]|那一?[个栏格]|这一?[个栏格]|里面?|里头|的|填|写|吧|啊|呀|哈|上|去)*")


def _value_first(s: str, h, boxes: Sequence[ft.Box], memo: Optional[ft.Memo]) -> str:
    """值说在前头：“成都，城市那个”“13800000046，这个是手机号”。"""
    b = ft._match(h, boxes, (), memo)[0]
    if b is None or b.type in ("check", "secret"):
        return ""
    v = re.sub(r"[，,\s]*(?:这个?|那个?|就)*(?:是|填|写|填在|写在|填到|写到|放)?(?:我的?)?$", "", s[:h.start].strip(" ，,。")).strip(" ，,")
    v = gist.spoken(re.sub(r"^(?:把|将|填|写|嗯|呃)+", "", v))
    if b.kind not in ft._SHAPED and b.type != "pick" and not re.search(r"那|这|填|写", s[max(0, h.start - 3):]):
        return ""      # “底下的人都没意见”
    step = ft._write(b, v, bare=True)[0] if v else None
    fits = len(v) <= 6 if b.type == "pick" else ft._fits(b, v) == 2
    return f"{h.word}填{v}" if step is not None and fits and not ft.elsewhere(v) else ""


def _trim_head(head: str) -> str:
    return re.sub(r"(?:[，,\s]|嗯|呃|那个|这个|就是|把|将|帮我|给我|麻烦|你|请|来|先|再|然后|还有|我的|的|在|往|给|哎呀?|那|对了|好)+", "", head)


def _facts(s: str, boxes: Sequence[ft.Box], memo: ft.Memo) -> str:
    """没说栏名，可说的就是那一栏的事：“我是男的，三十四了”“人在杭州”。整句都有着落、那一栏还空着才算。"""
    got = _fact_run(s, boxes, set(memo.filled))
    return "，".join(f"{b.name}填{v}" for b, v in got) if got else ""


def _fact_run(s: str, boxes: Sequence[ft.Box], taken: set) -> Optional[List[Tuple[ft.Box, str]]]:
    out: List[Tuple[ft.Box, str]] = []
    while s := re.sub(r"^(?:[，,。\s]|嗯|呃|哦|那个|就|啊|吧|对|好)+", "", s):
        for kind, pat in _FACTS:
            m = pat.match(s)
            box = next((b for k in (_NAMES[:3] + ("user",) if kind == "name" else (kind,)) for b in boxes if b.kind == k and b.key not in taken), None) if m else None
            if box is None:
                continue
            if kind == "age" and not 5 <= (ft.number(m["v"]) or 0) <= 110 or kind == "name" and (m["v"][0] not in ft._ONE_SURNAME or ft._JOBS.search(m["v"]) or ft._fits(box, m["v"]) != 2):
                continue
            out.append((box, m["v"]))
            taken = taken | {box.key}
            s = s[m.end():]
            break
        else:
            return None
    return out


_SKIPPED = re.compile(r"(?:就|先|都|我)*(?:跳过|空着|不用(?:填|写|管)|不(?:填|写)|没有)(?:吧|了|就行|它|先)*")


def gather(s: str, boxes: Sequence[ft.Box], memo: Optional[ft.Memo], fresh: bool) -> str:
    """一小句一小句地收：“叫林一帆，女的，二十六，深圳人”“电话先不填，名字写林一帆”。有一小句没着落就都不算。"""
    parts = [c for c in re.split(r"[，,。；;！!]+\s*", s) if c.strip()]
    if len(s) > 100 or re.search(r"[他她它]|你(?!好|就|给|帮)|[吗?？]$|(?:是|叫)(?:谁|什么|啥|哪)", s) or ft.elsewhere(s) or NOT_NOW.search(s):
        return ""
    out: List[list] = []
    wait, passed, labelled, taken = None, False, False, set(memo.filled) if memo is not None else set()
    for c in parts:
        c = _HEAD.sub("", c).strip()
        if not c:
            continue
        hits = ft._names(c, boxes)
        h = hits[0] if hits and not _trim_head(c[:hits[0].start]) else None
        if h is not None:
            b = ft._match(h, boxes, [o[0] for o in out], memo)[0]
            if b is None and h.kind in _NAMES:
                b = next((x for k in _NAMES for x in boxes if x.kind == k), None)
            if b is None or b.type in ("check", "secret"):
                return ""
            labelled, passed, v = True, False, c[h.end:]
            if _NONE.fullmatch(v) or _SKIPPED.fullmatch(v):
                wait, passed = None, True
                continue
            told = False
            while (m := _LINK.match(v)) and m.end():
                told, v = told or bool(m["v"]), v[m.end():]
            if v and not told and not (ft._shaped(b.kind, v) or b.kind == "city" and v in CITIES or b.kind in _NAMES and 2 <= len(v) <= 3 and v[0] in ft._ONE_SURNAME or b.kind == "address" and ft._ADDRESSY.search(v)) \
                    and not re.fullmatch(r"我(?:报|说|念)一?下(?:吧|啊|呀)*", v):
                return ""      # “城市里人真多”“理由很充分”：没说填，也不像是这一栏的
            v = re.sub(r"(?:我(?:报|说|念)一?下|吧|啊|呀|就行|就好)+$", "", v)
            if v:
                out.append([b, h.word, v])
                wait = None
            else:
                wait = (b, h.word)
        elif wait is not None:
            out.append([*wait, re.sub(r"^(?:就|那就)?(?:填|写|是|叫)?(?=.{2})", "", c)])
            wait = None
        elif _SKIPPED.fullmatch(c) and passed:
            continue
        elif out and out[-1][0].kind in _NAMES and (said := gist.notes(c)) and (v := gist.respell(out[-1][2], said)):
            out[-1][2] = v
        elif (got := _fact_run(c, boxes, taken | {o[0].key for o in out})):
            out += [[b, b.name, v] for b, v in got]
        elif out and (out[-1][0].kind in ft._PROSE or out[-1][0].kind == "address" and ft._ADDRESSY.search(c)):
            out[-1][2] += "，" + c
        else:
            return ""
    if wait is not None or not out or not labelled and not fresh:
        return ""
    for b, _, v in out:
        if b.type == "text" and b.kind not in ft._PROSE and ft._fits(b, v) != 2 or len({id(o[0]) for o in out}) != len(out):
            return ""
    return "，".join(f"{w}填{v}" for _, w, v in out)


_SMELL = re.compile(r"[，,\s]*(?:那一?[栏个]|这一?[栏个]|里头|里面?|的话|上面?|嗯|呃|就|你|给我|帮我|呢|啊|跟.{2,4}|和.{2,4}|[，,\s])*(?:填|写|叫|是|选|:|：|\+?\d{6}).")
_MENDS = re.compile(rf"(?:那一?[栏个]|这一?[栏个]|里面?|里头|的|都|也|给我|先|[，,\s])*(?:删|清空|清掉|不要了?[，,\s]*(?:清|删|重)|擦掉|重新|换成|{_SIDE}(?:再|还|也|给我|要|得)*(?:加|添|补|是|改)|最后[一两三四]?[位个]|尾号)|(?:里面?|里头|的|上)[^，,。]{{1,8}}(?:改成|换成)")
_POINTS = re.compile(r".[，,\s]*(?:(?:这个?|那个?)(?:是|就是)?(?:我的?)?|填到?|写到?|填在|写在)$")


def smells(s: str) -> bool:
    """没填过的表，光听这句像不像在填：说了栏名，又说了填、写、叫。像才去看屏幕。"""
    if len(s) > 80:
        return False
    if _ticks(s) or _TICK_FIRST.fullmatch(s):
        return True
    if re.search(r"[他她它]|你(?:的|家|们)|[吗?？]$", s) or NOT_NOW.search(s):
        return False
    s = tidy_up(s)
    if re.match(rf"(?:你好[，,\s]*)?我叫(?![你他她它谁别什做车外了着过个一这那不没在上下去来到把被给让])[{_H}]{{2,4}}(?=$|[，,\s])", s):
        return True
    if re.search(r"怎么|什么|多少|哪|是不是|密码|文件|打开|新建|^不是|^你让|对的", s) or ft._ORDER.search(s):
        return False
    if any(_MENDS.match(s, m.end()) for m in ft._TERM.finditer(s)):
        return True
    return any(_SMELL.match(s, m.end()) or re.fullmatch(r"(?:那|这)一?[个栏]|[，,\s]*", s[m.end():]) and (_POINTS.search(s[:m.start()]) or s[m.end():].strip(" ，,") and len(s[:m.start()]) > 2) for m in ft._TERM.finditer(s))
