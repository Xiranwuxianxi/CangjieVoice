"""越用越懂他：听错的名字按读音对上，改对一次就记住（纯标准库，离线，不到一毫秒）。

字会写错，读音不会差太远。这里管四件事：
- pair：他说的那几个字，对着屏幕上的哪一段（“青茶山爱抚”对着“青茶山IF 视频专辑” → “青茶山IF”）；
- align：他说了一遍、又打字写了一遍，哪几个字是听错的；
- apply：记住的名字，下次听成别的同音字也能换回来；
- learn_accent：从改过的词里看出他的口音（总把 h 说成 f），以后这两个音当成近音，不要求谁有播音腔。

记住的名字存在配置文件的 hotwords 里（错词 → 正词），设置页看得到、改得了、删得掉，只在本机。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

NEAR = 0.8                 # 近音音节的得分（完全同音为 1）
MAX_WORD, MAX_KEEP = 24, 500      # 再多，正常话被改错的就明显多了（4.7 万句里 500 个词改错 14 句，1000 个改错 34 句）
TOKEN = re.compile(r"[\u4e00-\u9fff]|[a-z]+|[0-9]", re.I)
_HAN = re.compile(r"[\u4e00-\u9fff]")

# 字母念出来是什么音：“IF”会被听成“爱抚”，“AI”会被听成“诶爱”
SPELL = {"a": "ei|ai|a", "b": "bi", "c": "xi|sei", "d": "di", "e": "yi", "f": "(?:ai |e )?fu", "g": "ji", "h": "(?:ai|ei) ?(?:chi|qi|qu)", "i": "ai",
         "j": "zhei|jie|zhai", "k": "kei|kai", "l": "(?:ai|e) ?(?:lu|ou|er)", "m": "(?:ai|e) ?mu", "n": "en|an", "o": "ou", "p": "pi", "q": "kou|qiu",
         "r": "a|er", "s": "(?:ai|e) ?si", "t": "ti", "u": "you", "v": "wei", "w": "da bu liu", "x": "(?:ai|e) ?(?:ke )?si", "y": "wai", "z": "zei|zi"}

ACCENT: Set[FrozenSet[str]] = set()      # 这个用户分不开的声母 / 韵母，如 {f, h}


@lru_cache(maxsize=4096)
def fold(s: str) -> str:
    """折叠常见混淆：平翘舌 zh/z ch/c sh/s，n/l 声母，前后鼻音。"""
    s = re.sub(r"^([zcs])h", r"\1", s)
    s = re.sub(r"^n", "l", s)
    return re.sub(r"([aei])ng$", r"\1n", s)


def _halves(p: str) -> Tuple[str, str]:
    m = re.match(r"(zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw]?)(.*)", p)
    return m[1], m[2]


def _differ(x: str, y: str) -> List[FrozenSet[str]]:
    """两个（折叠过的）音节差在哪：声母、韵母。福 / 胡、飞 / 灰、发 / 花只算声母不同：h 后面天生带个 u。"""
    (h1, t1), (h2, t2) = _halves(x), _halves(y)
    if {h1, h2} == {"f", "h"}:
        t1, t2 = (_AFTER_HU.get(t, t) if h == "h" else t for h, t in ((h1, t1), (h2, t2)))
    return [frozenset(p) for p in ((h1, h2), (t1, t2)) if p[0] != p[1]]


_AFTER_HU = {"ua": "a", "uan": "an", "uang": "ang", "ui": "ei", "un": "en", "uo": "o"}


def same(a: str, b: str) -> float:
    """两个音节有多像：1 一样，NEAR 口音上容易混，0 不是一个音。"""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    x, y = fold(a), fold(b)
    if x == y:
        return NEAR
    if ACCENT:
        if all(d in ACCENT for d in _differ(x, y)):
            return NEAR
    return 0.0


def learn_accent(words: Mapping[str, str], table: Mapping[str, str]) -> Set[FrozenSet[str]]:
    """两个以上不同的词里都把同一对音弄混了，才算口音；只有一次可能是碰巧。"""
    seen: Dict[FrozenSet[str], Set[str]] = {}
    for wrong, right in words.items():
        a, b = (_HAN.findall(s) for s in (wrong, right))
        if len(a) != len(b) or len(a) < 2:
            continue
        pairs = [(fold(table.get(x, "")), fold(table.get(y, ""))) for x, y in zip(a, b)]
        if sum(x == y for x, y in pairs) * 2 < len(pairs):
            continue      # 大半都对不上：换了个说法，不是口音
        for x, y in pairs:
            if x == y or not x or not y:
                continue
            diff = _differ(x, y)
            if len(diff) == 1:
                seen.setdefault(diff[0], set()).add(right)
    ACCENT.clear()
    ACCENT.update(k for k, v in seen.items() if len(v) >= 2)
    return set(ACCENT)


def tokens(text: str, table: Mapping[str, str]) -> List[Tuple[str, int, int]]:
    """[(音节 / 英文词 / 数字, 起, 止)]"""
    return [(table.get(m.group(), m.group().lower()), m.start(), m.end()) for m in TOKEN.finditer(str(text or ""))]


_SYLLABLES: Dict[int, FrozenSet[str]] = {}


def spelt(word: str, table: Mapping[str, str]) -> List[str]:
    """用拼音写的名字念出来是哪几个音：xiranya → xi ran ya。不是拼音（claude、python）返回空的。"""
    w = str(word or "").lower()
    if not 4 <= len(w) <= 24 or not w.isascii() or not w.isalpha():
        return []
    if len(table) not in _SYLLABLES:
        _SYLLABLES.clear()
        _SYLLABLES[len(table)] = frozenset(x for x in table.values() if x.isascii() and x.isalpha())
    ok = _SYLLABLES[len(table)]
    best: Dict[int, List[str]] = {0: []}
    for i in range(1, len(w) + 1):
        ways = [[*best[j], w[j:i]] for j in range(max(0, i - 6), i) if j in best and w[j:i] in ok]
        if ways:
            best[i] = min(ways, key=len)
    got = best.get(len(w), [])
    return got if len(got) >= 2 else []


_DOT = re.compile(r"(?:\.(?:com|cn|org|net|io|ai|dev|app|edu|gov|co|me|tv|cc|gg|xyz|top))+$", re.I)


def sounded(name: str, table: Mapping[str, str]) -> List[str]:
    """这个名字念出来的一串音，拼音写的也算；后面的 .cn、.com 他多半不念。不是拼音写的返回空的。"""
    return spelt(re.sub(r"^www\.", "", _DOT.sub("", str(name or "").strip()), flags=re.I), table)


_PARTICLE = "呀啊吧呢啦哦嘛了哇哈"


def loose(wrong: str, common: Callable[[str], bool]) -> bool:
    """“西洋呀”：一个普通词带个语气词，平常说话也会这么说。只有整个就是要搜、要打开的那个东西时才换。"""
    return len(wrong) >= 3 and wrong[-1] in _PARTICLE and common(wrong[:-1])


def swap_object(text: str, words: Mapping[str, str], common: Callable[[str], bool]) -> str:
    """“搜索一下西洋呀” → “搜索一下xiranya.cn”；“西洋呀，真好看”不动。"""
    for wrong, right in words.items():
        if wrong in text and loose(wrong, common):
            text = re.sub(rf"((?:{_DO}|搜|查一?下|查|上|去)(?:一下)?\s*){re.escape(wrong)}(?=[\s。.!！~]*$)", lambda m: m[1] + right, text)
    return text


def _latin(t: str, raw: str) -> bool:
    return raw.isascii() and raw.isalpha()


def _reads_as(word: str, sounds: Sequence[str]) -> int:
    """字母缩写 word 念出来，占了 sounds 开头的几个音节；对不上返回 0。"""
    if not 2 <= len(word) <= 4:
        return 0
    m = re.match(" ".join(f"(?:{SPELL[c]})" for c in word) + r"(?= |$)", " ".join(sounds))
    return len(m[0].split()) if m else 0


def pair(said: str, target: str, table: Mapping[str, str]) -> str:
    """said 整个听着就是 target 里的哪一段：返回那一段原文；对不上、或者字本来就一样，返回空串。"""
    q, n = tokens(said, table), tokens(target, table)
    if len(q) < 2 or not table:
        return ""
    for i in range(len(n)):
        at, j, score = 0, i, 0.0
        while at < len(q) and j < len(n):
            a, b = q[at][0], n[j][0]
            ra, rb = said[q[at][1]:q[at][2]], target[n[j][1]:n[j][2]]
            s, step = same(a, b) if not ra.isdigit() and not rb.isdigit() else float(a == b), 1
            if s == 0 and _latin(b, rb):
                if _latin(a, ra):      # “F”和“IF”：只听到半个
                    s = 0.9 if len(b) <= 4 and (b.endswith(a) or b.startswith(a)) else 0.0
                else:
                    step = _reads_as(b, [x[0] for x in q[at:]])
                    s = float(step)
            if s == 0:
                break
            score, at, j = score + s, at + step, j + 1
        if at == len(q) and j - i >= 2 and score / len(q) >= 0.85:
            seg = target[n[i][1]:n[j - 1][2]]
            return "" if plain(seg) == plain(said) else seg
    return ""


def plain(s: str) -> str:
    return "".join(TOKEN.findall(str(s or ""))).lower()


# ---------------------------------------------------------------- 从一句话里挑出那个名字

_LEAD = re.compile(r"^(?:[\s，,。]|电脑|帮忙|帮我|给我|麻烦你?|请你?|你|我是说|我说的?是|我就?想要?|我就?要|我就|我|就|把|那就|那|然后|再|先|现在|直接|去|来)+")
_DO = (r"打开|点开|点一下|点击|看一下|看看|听一下|听听|找一下|找到|找找|搜索一下|搜索|搜一下|切换到|切到|切回|进入|播放一下|播放|启动|关掉|关闭|联系|运行|回到")
_ONE = r"看|听|找|搜|点|开|放|进|切|去"
_WHERE = re.compile(r"^(?:[\s，,]|一下|个(?!人)|这一?个|那一?个|那边|这边|正在|在|(?:我的)?(?:标签页?|浏览器|网页|屏幕|窗口|桌面|电脑|列表|文件夹|[Bb]\s*站|哔哩哔哩|抖音|小红书|微信|淘宝|京东|百度|谷歌)"
                    r"(?:里面?|上面?|中|那里)?的|(?:里面?|上面?)的?|名字?叫做?|叫做?|关于|的)+")
_TAIL = re.compile(r"(?:的?(?:那个|这个)?(?:视频专辑|视频|专辑|合集|歌曲|歌|音乐|文件夹|文件|文档|表格|图片|照片|网站|网页|页面|窗口|标签页?|软件|应用|程序|聊天|频道|主页|直播|打开|关掉|一下|出来)|"
                   r"的|吧|呗|啊|呀|呢|了|哦|啦|[\s。.!！~～,，])+$")
_NOT_NAME = re.compile(r"什么|哪|谁|怎么|多少|几个|几点|为啥|[吗么？?]|第.{1,3}[个条集页]|^(?:视频|音乐|文件夹?|浏览器|网页|窗口|标签页?|桌面|声音|音量|下载|设置|上面|下面|左边|右边|东西|它|他|她|这里|那里)$")


def name_in(text: str) -> str:
    """“我要看这个在标签页的青茶山 F 的视频专辑” → “青茶山 F”。没有像名字的部分返回空串。"""
    whole = re.sub(r"[\s。.!！~～]+$", "", str(text or "").strip())
    if not whole or len(whole) > 60:
        return ""
    return next((x for x in map(_name_in, re.split(r"[，,；;]|然后|并且|再(?=[点播打放看])", whole)) if x), "")


def _name_in(s: str) -> str:
    s = s.strip()
    body = _LEAD.sub("", s)
    tries = [body[m.end():] for m in reversed(list(re.finditer(_DO, body)))]
    one = re.match(_ONE, body)
    if one:
        tries.append(body[one.end():])
    m = re.search(r"把(.{2,20}?)(?:给我)?(?:打开|关掉|点开|找出来|切出来)", s)
    if m:
        tries.insert(0, m[1])
    for t in tries:
        t = _TAIL.sub("", _WHERE.sub("", t.strip())).strip(" ，,「」“”\"")
        if 2 <= len(plain(t)) <= 16 and not _NOT_NAME.search(t) and not re.search(r"[，,；;]|然后|并且", t):
            return t
    return ""


def is_name(text: str) -> bool:
    """他打的这几个字是不是一个名字（而不是另一件要办的事）。"""
    s = str(text or "").strip().strip("「」“”\"。.")
    return 1 < len(plain(s)) <= MAX_WORD and "\n" not in s and "=" not in s and not re.search(r"[？?！!；;]|https?:", s) \
        and not re.match(r"(?:不用|不要|算了|取消|没事|别|好的?$|对$|是的?$|嗯|行$|停)", s) and not re.match(_DO + r"|(?:帮|给|请|我要|我想)", s) \
        and not re.search(r"^把.+(?:打开|关掉|点开|出来|一下)$", s)


def alike(a: str, b: str, table: Mapping[str, str]) -> float:
    x, y = (sounded(s, table) or [t[0] for t in tokens(s, table)] for s in (a, b))
    if not x or not y:
        return 0.0
    return 1.0 if pair(a, b, table) or pair(b, a, table) else SequenceMatcher(None, [fold(t) for t in x], [fold(t) for t in y], autojunk=False).ratio()


def align(spoken: str, typed: str, table: Mapping[str, str]) -> Tuple[str, str]:
    """先说了一遍、又打字写了一遍 → (听成的, 正确的)；说的不是一回事、或者没听错，返回空的。"""
    a, b = name_in(spoken), name_in(typed) or (typed.strip() if is_name(typed) else "")
    if a and sounded(b, table) and (m := re.search(re.escape(a) + f"[{_PARTICLE}]", spoken)) and alike(m[0], b, table) > alike(a, b, table):
        a = m[0]      # “搜索一下西洋呀”，他写的是 xiranya：那个“呀”不是语气词，是名字里的
    if not a or not b or plain(a) == plain(b) or alike(a, b, table) < 0.6:
        return "", ""
    da, db = (re.findall(r"\d+|第.", x) for x in (a, b))
    return ("", "") if da != db else (a, b)      # 第2集、第3集：是另一个，不是听错


# 网址是念出来的：“点 C N”“点 com”。别的结尾（点 ai、点 me）平常说话也会撞上，只在名字认得时才算
_SAID_DOT = re.compile(rf"(?:(?:{_DO}|搜|查一?下|查|上|去|访问|进)(?:一下)?\s*|^(?!.*(?:{_DO}|搜|查|访问)))(?P<host>[A-Za-z0-9-]+(?:\s+[A-Za-z0-9-]+)*?|[\u4e00-\u9fff]{{2,8}}?)\s*(?:点|\bdot\b|\.)\s*"
                       r"(?P<end>c\W?\s*o\W?\s*m(?:\s*点\s*c\W?\s*n)?|c\W?\s*n|n\W?\s*e\W?\s*t|o\W?\s*r\W?\s*g|(?:i\W?\s*o|a\W?\s*i|dev|app|top|xyz|me|tv|cc))(?=[\s。.!！~]*$)", re.I)


def said_address(text: str, words: Mapping[str, str], table: Mapping[str, str]) -> str:
    """“搜索西雅亚点 C N” → “搜索xiranya.cn”：记着的网址里有一个结尾一样、念着也像的，就是它。
    “打开 github 点 com”这样名字本来就是字母的，拼起来就行。认不准的一个字不动，让模型看着办。"""
    m = _SAID_DOT.search(text) if len(text) <= 60 and re.search(r"[点.]|dot", text) and not re.search(r"艾特|@|邮箱", text) else None
    if m is None:
        return text
    end = "." + re.sub(r"[\s.]+", "", m["end"].lower().replace("点", "|")).replace("|", ".")
    host = m["host"].strip()
    known = {v.lower(): v for v in words.values() if v.lower().endswith(end) and "." not in v[:-len(end)]}
    if host.isascii():
        flat = re.sub(r"\s+", "", host).lower()
        sure = end in (".com", ".cn", ".net", ".org", ".com.cn") and (" " not in host or all(len(x) == 1 for x in host.split()))
        right = known.get(flat + end) or (flat + end if sure and len(flat) > 1 else "")
    else:
        near = sorted(((alike(host, v[:-len(end)], table), v) for v in known.values() if len(sounded(v, table) or tokens(v[:-len(end)], table)) == len(host)), reverse=True)
        right = near[0][1] if near and near[0][0] >= 0.6 and (len(near) == 1 or near[0][0] > near[1][0]) else ""
    return text[:m.start("host")] + right + text[m.end("end"):] if right else text


# ---------------------------------------------------------------- 记住和用上

def merge(words: Mapping[str, str], wrong: str, right: str, common: Callable[[str], bool]) -> Dict[str, str]:
    """把一条新学的并进去。听成的是个普通词（“质朴”）时只记住名字，不去改那个词，免得以后正常说话也被改。"""
    wrong, right = re.sub(r"\s+", " ", wrong.strip()), re.sub(r"\s+", " ", right.strip())
    out = {k: v for k, v in words.items() if plain(k) not in (plain(wrong), plain(right))}
    han = len(_HAN.findall(wrong))
    if wrong and plain(wrong) != plain(right) and len(plain(wrong)) >= 2 and not (common(wrong) or han == len(plain(wrong)) and han < 2):
        out[wrong] = right
    if right not in out.values():
        out[right] = right
    while len(out) > MAX_KEEP:
        out.pop(next(iter(out)))
    return out


_SMALL = frozenset("的了是在有我你他她它就都也很不没把被和跟对给上下要会能去来个这那说到从一让向还又再用")


def _ordinary(text: str, a: int, b: int, common: Callable[[str], bool]) -> bool:
    """这一段本来就是通顺的话，只是碰巧跟名字同音：“吸引｜了公众｜的注意”（乐宫钟）、“澳大｜利亚是｜大洋洲”（利亚斯）。登记的名字越多越容易碰上。"""
    if not all("\u4e00" <= c <= "\u9fff" for c in text[a:b]):
        return False
    for i in range(max(0, a - 3), b):      # 把一个三四个字的词切开了
        for size in (3, 4):
            w = text[i:i + size]
            if (i < a < i + size or i < b < i + size) and len(w) == size and _HAN.match(w) and common(w):
                return True
    fits = {0: (False, False)}      # 读到第几个字，都是普通词和虚字：(有没有普通词, 有没有虚字)。只有词没有虚字的不算：“质朴｜轻言”
    for j in range(1, b - a + 1):
        ok = [(fits[j - 1][0], True)] if j - 1 in fits and text[a + j - 1] in _SMALL else []
        ok += [(True, fits[j - n][1]) for n in (2, 3, 4) if j - n in fits and common(text[a + j - n:a + j])]
        if ok:
            fits[j] = max(ok, key=sum)
    return all(fits.get(b - a, (False,)))


def apply(text: str, words: Mapping[str, str], table: Mapping[str, str], common: Callable[[str], bool] = lambda w: False, least: float = 0.9, leave: Iterable[str] = ()) -> str:
    """记住的名字又被听成了别的同音字：换回来。至少三个音节、每个音都对得上才换，本来就是个普通词的不换。leave：屏幕上就写着的另一个名字，也不换。"""
    if not words or not text or not table:
        return text
    low, toks = text.lower(), tokens(text, table)
    begins: Dict[str, bool] = {}      # 这个音在这句里有没有：登记了上千个词时，先靠它筛掉绝大多数
    for right, shapes in _shapes(words, table):
        if not any(begins[x] if x in begins else begins.setdefault(x, any(same(t[0], x) for t in toks)) for x in (s[0][0] for s in shapes)) or right.lower() in low:
            continue
        hit = None
        for shape in shapes:
            n = len(shape)
            if n < 3 or hit:
                continue
            for i in range(len(toks) - n + 1):
                if not same(toks[i][0], shape[0][0]):
                    continue
                got = [same(a[0], b[0]) if not (a[0].isdigit() or b[0].isdigit()) else float(a[0] == b[0]) for a, b in zip(toks[i:i + n], shape)]
                span = text[toks[i][1]:toks[i + n - 1][2]]
                if all(got) and sum(got) / n >= least and span not in leave and not re.search(r"[，,。；;！？!?]", span) and not common(span) and not _ordinary(text, toks[i][1], toks[i + n - 1][2], common):
                    hit = (toks[i][1], toks[i + n - 1][2])
                    break
        if hit:
            text = text[:hit[0]] + right + text[hit[1]:]
            low, toks = text.lower(), tokens(text, table)
            begins.clear()
    return text


_kept: Dict[tuple, list] = {}


def _shapes(words: Mapping[str, str], table: Mapping[str, str]) -> list:
    """每个名字和它被听成过的写法各是哪些音；名单没变就不重算（每句话都要用）。"""
    key = (tuple(words.items()), len(table))
    if key in _kept:
        return _kept[key]
    out: Dict[str, List[list]] = {}
    for k, v in words.items():
        for w in dict.fromkeys((v, k)):
            if w != v and loose(w, common_word):
                continue      # 平常也会这么说的，见 swap_object
            t = [(x, 0, 0) for x in sounded(w, table)] or tokens(w, table)
            if len(t) >= 3 and t not in out.setdefault(v, []):
                out[v].append(t)
    while len(_kept) >= 4:      # 学到的一份、屏幕上的一份，屏幕会换
        _kept.pop(next(iter(_kept)))
    _kept[key] = list(out.items())
    return _kept[key]


def note(words: Mapping[str, str], limit: int = 40) -> str:
    """写给模型看的：他常说的名字。"""
    names: Dict[str, List[str]] = {}
    for k, v in words.items():
        names.setdefault(v, [])
        if k != v:
            names[v].append(k)
    rows = list(names.items())[-limit:]
    return "- 他常说的名字（听写可能写成同音的别的字）：" + "、".join(v + (f"（听成过 {'/'.join(ks[:3])}）" if ks else "") for v, ks in rows) if rows else ""


_book: Optional[Tuple[Dict[str, str], Set[str]]] = None
TONE: Dict[str, str] = {}      # 单字 → 第几声，跟拼音一起读进来


def _lexicon() -> Tuple[Dict[str, str], Set[str]]:
    """语音合成模型自带的 lexicon.txt：(单字 → 拼音, 词典里的词)。只在第一次用时读，约 0.1 秒。"""
    global _book
    if _book is None:
        import asr_homophone
        import where
        whole = not asr_homophone.shared().load()      # 有同音字词典时，“是不是普通词”查它就行，不用再存一份词表
        py: Dict[str, str] = {}
        words: Set[str] = set()
        for p in sorted(where.MODELS.glob("*/lexicon.txt")) if where.MODELS.is_dir() else []:
            try:
                with open(p, encoding="utf-8") as f:
                    for ln in f:
                        if not whole and ln[1:2] != " ":
                            continue
                        w, *rest = ln.split() or [""]
                        if len(w) == 1 and len(rest) == 1 and _HAN.match(w):
                            py.setdefault(w, rest[0].rstrip("12345"))
                            TONE.setdefault(w, rest[0][-1])
                        elif len(w) > 1 and _HAN.match(w):
                            words.add(w)
            except (OSError, ValueError):
                continue
            if len(py) > 1000:
                break
        _book = (py, words) if len(py) > 1000 else ({}, set())
    return _book


def pinyin() -> Mapping[str, str]:
    return _lexicon()[0]


def common_word(w: str) -> bool:
    """词典里本来就有的普通词。两个字的，手上没有完整词典时一律当普通词：宁可不改，也不改坏正常说的话。"""
    import asr_homophone
    h, s = asr_homophone.shared(), plain(w)
    if h.load():
        return bool(h.key(s) and any(x == s for x, _ in h._lookup(h.key(s))))
    return len(s) <= 2 or s in _lexicon()[1]
