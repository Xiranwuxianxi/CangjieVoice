"""他给它起的名字：“以后你就叫小鱼”。改名、按读音认出是在叫它、起得不合适当场说明白，都在本机，不问模型。

- 存在配置的 preferences.own_name 里，没有就是没改过：这里的函数全都直接返回，跟没有这个文件一样。
- 名字常被听成同音的别的字（小雨、晓宇），所以按读音认；只认句首、像在叫人的那一声，句中的字一个也不改。
- “仓颉”“电脑”一直照样能用。
- 语音服务和大脑是两个进程：服务改完存盘，大脑每听一句先看一眼文件变没变（sync），不用重启。
"""
from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import List, Mapping, NamedTuple, Optional, Tuple

import heard

MOST_HAN, MOST_LATIN = 6, 16
# 挑不挑得，看两样：
# 一是平常话里有几句会被当成在叫它。仓库里编的闲话一共两千来句，常见的好名字一句都碰不上；碰上两句就是千分之一：旁边有人说话、放着视频，一天听个两三千句，就要误应两三次。
# 二是这个词平常用得多不多（词频表里六千万词出现两千次以上，如“小心”“大哥”“朋友”）：两千句闲话太少，照不全。
OPENERS, COMMON = 2, 2000
ASK = "换个名字，叫什么好？"
DEFAULT = "仓颉"

_PUNCT = r"[\s，,。.！!？?；;:：~～…“”\"'‘’（）()]"      # 没有顿号：“小鱼、小虾都行”是在数东西
_HEY = re.compile(rf"^(?:嘿|嗨|喂|hey|hi|你好|哎|诶)?{_PUNCT}*", re.I)
_AFTER = re.compile(r"(?:助手|语音|同学)?")
_SEP = re.compile(rf"{_PUNCT}+")


class _Called(NamedTuple):
    name: str
    sounds: Tuple[str, ...]      # 一个字一个音；英文名整个算一个
    rare: bool                   # 词典里没有的（旺财、小七）：字都对上了，多半就是在叫它；“小鱼”“可乐”平常也会说到，要更像在叫人才算


_now: Optional[_Called] = None
named_at = -1e9                  # 什么时候改的：刚改完说“是钓鱼的鱼”，是在说名字怎么写
_stamp: Optional[tuple] = None


def table() -> Mapping[str, str]:
    """单字 → 拼音。语音模型还没下好时是空的：那就只认字。"""
    got = heard.pinyin()
    if not got:
        from desktop import phonetic
        got = phonetic.table()
    return got


def current() -> str:
    return _now.name if _now else ""


def use(name: object) -> None:
    """现在叫什么；空的就是没改过。"""
    global _now
    name = tidy(name)
    if name == current():
        return
    _now = _Called(name, tuple(t for t, _, _ in heard.tokens(name, table())), _count(name) == 0) if name else None


def named() -> None:
    """刚改了名字。"""
    global named_at
    named_at = time.monotonic()


def sync() -> None:
    """大脑那边用：配置文件变了才重新读，没变只看一眼时间。"""
    global _stamp
    import settings_store
    try:
        path = settings_store.default_config_path()
        st = path.stat()
        now = (str(path), st.st_mtime_ns, st.st_size, st.st_ino)
        if now != _stamp:
            use(settings_store.SettingsStore(path, persist=False).get("preferences").get("own_name"))
            _stamp = now
    except (OSError, ValueError, TypeError):
        return


def tidy(name: object) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip(" ，,。.！!？?“”\"'「」")


def shaped(name: str) -> bool:
    """能不能当名字存：两到六个汉字，或者一个英文名。好不好用另看 trouble()。"""
    s = tidy(name)
    return bool(re.fullmatch(rf"[\u4e00-\u9fff]{{2,{MOST_HAN}}}|[A-Za-z][A-Za-z ]{{1,{MOST_LATIN - 1}}}", s) or len(s) <= MOST_HAN and re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{2,}", s))


# ---------------------------------------------------------------- 是不是在叫它

# 名字后面紧跟着这些，中间没停顿，也像在叫它
_TO_IT = re.compile(
    r"(?:你(?![们家妈爸])|您|帮|给我|替我|请|麻烦|能不能|可不可以|可以帮|在(?:吗|么|不在)|讲[个讲一]|说(?:个|一[下说]|说)|唱|念|陪我|别|不用了|停(?!了)|安静|闭嘴|休息|歇|退下|睡觉|待命|静音|谢谢|辛苦|早上好|晚上好|晚安|再见|拜拜|现在几点|几点|今天几[号月])")
_TO_IT_SURE = re.compile(r"(?:我(?![们家妈爸])|听|看|聊|会不会|有没有|知道|什么|怎么|为什么|几|多少|谁|哪|今天|明天|昨天|现在|刚才|这|那)")      # 字也对上了才算：“小雨怎么还不停”不是在叫它
_ABOUT_IT = re.compile(r"(?:的|得|地|了|着|过(?!来)|们|儿|是|和|跟|与|也|都|就|很|真|太|又|还|被|有(?!没有)|没|来了|去|在(?!吗|么|不在)|说(?:他|她|我|你|要|不|过|了))")


def _meant(rest: str, sure: bool) -> bool:
    """名字和后面的话连着说的：这是在叫它，还是在说一个同名的东西。"""
    import attention
    rest = re.sub(rf"{_PUNCT}+$", "", rest)
    if _TO_IT.match(rest):
        return True
    if sure and _TO_IT_SURE.match(rest) and (rest[0] in "我听看聊" or attention._ASKING.search(rest)):
        return True
    v = attention.Gate().judge(rest)      # 后半句单独说也像在吩咐
    return v.ok and (sure or v.sure)


def _find(text: str, at: int, me: _Called) -> Tuple[int, int, bool]:
    """从 at 往后，最先出现的那个名字：(起, 止, 字是不是也对)；没有返回 (-1, -1, False)。"""
    toks, n = heard.tokens(text[at:], table()), len(me.sounds)
    for i in range(len(toks) - n + 1):
        if all(heard.same(t[0], s) for t, s in zip(toks[i:i + n], me.sounds)):
            a, b = at + toks[i][1], at + toks[i + n - 1][2]
            if n == 1 or not re.search(r"[^\w\s]", text[a:b]):
                return a, b, text[a:b].lower() == me.name.lower()
    return -1, -1, False


def starts(text: str, whole: bool = False) -> int:
    """句首是在叫它的话，叫到第几个字为止（连同后面的逗号）；不是就是 0。whole：后面那半句外面会整句核对，这里只管名字对不对。"""
    me = _now
    if me is None or not text:
        return 0
    for at in dict.fromkeys((_HEY.match(text).end(), 0)):      # 名字本身就以“嗨”“你好”开头的，从头再对一次
        head = text[at:at + len(me.name) * 2 + 2]
        a, b, sure = _find(head, 0, me)
        if a != 0:
            continue
        end = _AFTER.match(text, at + b).end()
        sep = _SEP.match(text, end)
        if sep or end == len(text):
            return sep.end() if sep else end
        rest = text[end:]
        if whole or (len(me.sounds) > 2 or sure and me.rare) and not _ABOUT_IT.match(rest) or _meant(rest, sure):
            return end
    return 0


def drop(text: str) -> str:
    """去掉开头叫它的那一声；光叫了一声就是“在吗”。"""
    n = starts(text)
    return (text[n:].strip() or "在吗") if n else text


def plain(text: str) -> str:
    """把话里的名字换回“仓颉”，只拿去跟整句的口令核对（“关掉小鱼”“小鱼今天花了多少 token”），绝不拿去办事、显示、记录。"""
    me = _now
    if me is None or not text:
        return text
    a, b, _ = _find(text, 0, me)
    return text if a < 0 else text[:a] + DEFAULT + text[b:]


# ---------------------------------------------------------------- 改名

_SOON = r"(?:那?(?:从)?(?:以后|今后|往后|(?:今天|现在|今儿)(?:开始|起)?)[，, ]*)"
_X = r"[，, :：]*[「“\"]?(?P<x>[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z ]{0,17}?)[」”\"]?"
_SPELT = r"(?:[，, ]*(?P<how>(?:是?[\u4e00-\u9fff]{1,4}的[\u4e00-\u9fff][，,、 ]*)+))?"
_END = rf"(?:吧|了|啦|哦|喔|啊|呀|哈|{_PUNCT}|好了|好不好|好吗|怎么样|行不行|行吗|可以吗)*"
_GIVE = r"(?:(?:我|那|就|来|想|要|再|重新)*(?:给|帮)你(?:自己)?(?:重新|再)?(?:改|换|起|取|想)(?:了)?(?:一?个)?(?:新的?)?(?:名字?|名儿))"
_CALL = r"(?:叫做?|叫作|改叫|改名叫?做?|改名(?:成|为)|名字(?:就|改)?叫做?)"
_SETS = tuple(re.compile(rf"{p}{_X}{_SPELT}{_END}", re.I) for p in (
    rf"{_SOON}?{_GIVE}[，, 吧]*(?:{_SOON}?(?:你|就)*(?:叫做?|叫作|是|为|成))",                        # 给你改个名字叫小鱼
    rf"{_SOON}(?:那|就|我|把)*你(?:以后|今后)?(?:就|的名字)*{_CALL}",                                          # 以后你就叫小鱼
    rf"(?:那|就)*你(?:以后|今后|从今天起|从现在起)(?:就|的名字)*{_CALL}",                                # 你以后叫小鱼
    r"(?:那|就)*你(?:就)?(?:改叫|改名(?:叫做?|成|为)?)",                                                # 你改名叫小鱼
    rf"(?:那|就|{_SOON})*你的(?:新)?名字(?:以后|今后)?(?:就)?(?:是|叫做?|改(?:成|为|叫)|换成)",            # 你的名字是小鱼
    r"(?:那|就)*把你的?(?:名字)?(?:改名|改|换|叫)(?:成|为|叫做?|做)",                                     # 把你的名字改成小鱼
    rf"{_SOON}(?:那|就|我|我就)*(?:叫你|管你叫|喊你)",                                                  # 以后我叫你小鱼
))
_MAYBE = re.compile(rf"(?:那|我)*(?:你(?:就)?叫做?|(?:就)?(?:叫你|管你叫|喊你)){_X}{_SPELT}{_END}", re.I)      # “你叫小鱼”“叫你小鱼吧”：正跟它说着话才算
_ANSWER = re.compile(rf"(?:那|就|要不|还是|嗯|行|好|，|,|\s)*(?P<said>叫做?|改成|换成|用)?(?:你)?{_X}{_SPELT}{_END}", re.I)
_WANTS = re.compile(rf"{_GIVE}{_END}")                                                                          # “给你起个名字吧”，还没说叫什么
# 不是名字：“以后你就叫我小鱼”是他自己的称呼，“你就叫外卖吧”“以后你叫他一声”是在使唤人
_NOT_X = re.compile(r"^[我你您他她它咱]|^(?:什么|啥|谁|哪|这|那|一[声下个]|外卖|快递|车|人|醒|救护|出租|服务员|[别不去做干停打先再没想等觉把给帮请]|关(?!关)|开(?![开心]))|[吗么的]|.[来去帮给]|什么|怎么|过来|出来|起来|起床|一声|一下")
_BACK_NAME = r"(?:原来|以前|之前|本来|默认|最早|一开始)的?(?:那个)?(?:名字?|叫法)?"
_BACK = re.compile(rf"(?:(?:那|还是|就|把|给我|帮我|你|你的|名字|叫|{_SOON})*(?:改|换|变|恢复)(?:回)?(?:去|来|成|到)?(?:叫)?(?:你?{_BACK_NAME}|仓颉)|(?:还是|就|把|你的?)*名字(?:给我)?(?:改|换|变)回[去来]|"
                   rf"(?:那|{_SOON})*你?(?:以后|今后)?(?:还是|就|还)*叫(?:回)?(?:你?(?:原来|以前|之前|本来|默认)的(?:那个)?(?:名字?)?|仓颉)|{_SOON}?(?:别|不要|不用|不)(?:再)?叫(?:你)?仓颉了|把你的名字(?:删|去|清)(?:掉|了|空))(?:吧|了|啦|啊|呀|{_PUNCT})*")
_WHO = re.compile(r"(?:那|哎|诶|请问|现在)*[你您](?:现在|到底|是)?(?:叫(?:什么|啥|个?什么名儿?)(?:名字?|名儿)?|的?名字(?:是|叫)(?:什么|啥)|怎么称呼)(?:来着|呀|啊|呢|了)*")


def _spell(name: str, how: str) -> str:
    """“叫小雨，钓鱼的鱼”：听写分不出是哪个字，他说了就照他说的写。"""
    t, out = table(), list(name)
    for said, c in re.findall(r"([\u4e00-\u9fff]{1,4})的([\u4e00-\u9fff])", how or ""):
        i = next((i for i, x in enumerate(out) if t.get(x) and heard.same(t[x], t.get(c, ""))), -1)
        if c in said and i >= 0:
            out[i] = c
    return "".join(out)


def parse(text: str, talking: bool = False, asked: bool = False) -> Optional[Tuple[str, str]]:
    """这句是不是在说它的名字 → ("set", 新名字) / ("back", "") 改回去 / ("wants", "") 要起名还没说叫什么 / ("who", "") 问它叫什么（没在跟它说话时，多半是问旁边的人）；不是返回 None。
    talking：正跟它说着话；asked：它刚问了叫什么好。"""
    s = str(text or "").strip()
    if not s or len(s) > 40 or not (asked or re.search(r"你|您|名|叫|回|的", s)):
        return None
    ask = re.search(r"(?:吗|么)?[？?]+$", s) is not None and not re.search(r"(?:怎么样|行不行|好不好|行吗|好吗|可以吗)[？?]+$", s)
    me = current()
    if me:
        if talking and _WHO.fullmatch(re.sub(rf"{_PUNCT}+$", "", s)):
            return "who", ""
        if _BACK.fullmatch(plain(s) if re.search(r"别|不要|不用|不再|不叫", s) else s):
            return "back", ""
        if time.monotonic() - named_at < 60 and (m := re.fullmatch(rf"(?:不对|不是|错了|，|,|\s)*{_SPELT}{_END}", s)) and m["how"]:
            new = _spell(me, m["how"])
            return ("set", new) if new != me else None
    if ask:
        return None
    for pat in (*_SETS, *((_MAYBE,) if talking or asked else ()), *((_ANSWER,) if asked else ())):
        m = pat.fullmatch(s)
        if not m:
            continue
        x = tidy(m["x"])
        if _NOT_X.search(x):
            continue
        if pat is _ANSWER and not m["said"]:      # 光一个词，也可能是“算了”“打开微信”
            import attention
            if not shaped(x) or len(x) > (3 if "怎么样" in s else 4) and "\u4e00" <= x[0] or attention._SHRUG.match(x) or attention._NOD.match(x) or attention._STOP.match(x) or attention.Gate().plain(x).ok:
                continue
        x = _spell(x, m["how"])
        return ("back", "") if x == DEFAULT else ("set", x)
    return ("wants", "") if talking and _WANTS.fullmatch(s) else None


# ---------------------------------------------------------------- 这个名字行不行

@lru_cache(maxsize=1)
def _openers() -> dict:
    """这几个音当了名字，会被多少句闲话误叫：两到四个音 → 句数。attention_data/openers.py 数出来的，只留两句以上的。"""
    try:
        return json.loads((Path(__file__).resolve().parent / "attention_data" / "openers.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _count(word: str) -> int:
    """词频表里出现过多少次；没有这个词是 0。"""
    import where
    try:
        blob = where.zh_words().read_bytes()
    except OSError:
        return 0
    at = blob.find(b"\n" + word.encode() + b" ")
    return int(blob[at + 1:blob.index(b"\n", at + 1)].split()[1]) if at >= 0 else 0


def sound_key(word: str) -> str:
    return " ".join(heard.fold(t) for t, _, _ in heard.tokens(word, table()))


def misfires(name: str) -> int:
    """两千来句闲话里，有几句会被当成在叫它。"""
    return int(_openers().get(sound_key(name), 0))


def _a_software(name: str) -> bool:
    from desktop import apps, sites
    return apps.norm_key(name) in apps.APP_ALIAS_TABLE or sites.find(name) is not None or apps.default_index().resolve(name, wait=False).known


def reserved(name: str) -> bool:
    return tidy(name) in ("电脑", DEFAULT)


def trouble(name: str) -> str:
    """这个名字哪儿不合适，一句话；没毛病返回空串。"""
    import attention
    s = tidy(name)
    if len(s) < 2:
        return "一个字太短，老会听岔。"
    if reserved(s):
        return f"叫“{s}”我本来就答应，不用改。"
    if not shaped(s):
        return "名字太长了，两三个字最好。" if re.fullmatch(r"[\u4e00-\u9fffA-Za-z ]+", s) else "名字里只能有汉字和字母。"
    if attention._HELLO.match(s) or attention._STOP.match(s) or attention._NOD.match(s) or attention._SHRUG.match(s) or attention.Gate().plain(s).ok or re.fullmatch(r"谢谢你?|拜拜|再见|晚安|hello|hey|okay|yes", s, re.I):
        return f"“{s}”本来就是一句话，分不清你是在叫我还是在说它。"
    if misfires(s) >= OPENERS or _count(s) >= COMMON:
        return f"“{s}”平常说话老会说到，一说我就以为在叫我。"
    if _a_software(s):
        return f"“{s}”是个软件的名字，会跟打开它弄混。"
    return ""


def note() -> str:
    """写给模型看的：它现在叫什么。没改过名就是空的。"""
    me = current()
    return f"用户给你起了名字，你现在叫「{me}」（原名仓颉）。他说「{me}」、或听写成同音的别的字，多半是在叫你；问你叫什么，就说叫{me}。" if me else ""
