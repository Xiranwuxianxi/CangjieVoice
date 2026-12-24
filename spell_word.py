"""说一遍就教会它一个词（纯标准库，离线）：“记住，图鸭是图画的图、鸭子的鸭” → 图鸭；“忘掉图鸭”“忘掉刚才那个词”。

每个字都有真凭实据（说明是个真词、字就在里面、跟听到的名字也对得上）才直接记，记了照原话念一遍；
差一点都不记：把最像的写法放进悬浮窗的打字框，他改一个字、按回车就行，说“对”也行。
教会的存在配置的 hotwords 里，和自己学到的是同一份。偏旁表 assets/radicals.txt 取自 Unihan（Unicode 许可证）。
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import heard
import where

_HAN = "\u4e00-\u9fff"
_LEAD = re.compile(r"^[\s，,。]*(?:请|你|帮我|给我|麻烦|再)*(?:记住|记一下|记下来?|记个|记一个|学一下|学个|学一个|教你一?个?|认识一下)(?:了|一下|啊|哦)?"
                   r"(?:(?:这|那|一)?个?(?:新?词|名字|人名|字))?(?:叫做?)?[\s，,：:。]*(?P<rest>.+?)[\s。.!！~～]*$")
_IS = r"(?:是|就是|写作|写成|写做|怎么写|的写法是|应该是|分别是|，|,|：|:|\s)"
_SEP = re.compile(r"(?:[\s，,、。；;：:]|然后是?|接着是?|后面是?|前面是?|还有|再加上?|加上|(?:第[一二三四五六]个(?:字)?|最后一?个?(?:字)?|前一个(?:字)?|后一个(?:字)?)是?|就是|是|和|跟)*")
_LETTERS = re.compile(r"(?:(?:英文|英语|拼写|字母|拼作|拼成|拼起来|大写|小写|全部大写)(?:字母)?(?:的|是|是个)?[\s，,：:]*)*((?:(?:两个|双|2\s*个)?\s*[A-Za-z](?![a-z])[\s，,、.]*)+)(?:(?:这)?[一两二三四五六七八九十几]?个?(?:英文)?字母)?")
_SPLIT = {"弓长张": "张", "立早章": "章", "木子李": "李", "耳东陈": "陈", "口天吴": "吴", "古月胡": "胡", "言午许": "许", "双木林": "林", "双口吕": "吕", "草头黄": "黄",
          "走肖赵": "赵", "人可何": "何", "干勾于": "于", "禾呈程": "程", "文刀刘": "刘", "关耳郑": "郑", "水工江": "江", "木土杜": "杜", "十八子李": "李", "木易杨": "杨",
          "三横王": "王", "三横一竖王": "王", "一横王": "王", "口十叶": "叶", "十口叶": "叶", "山今岑": "岑", "日月明": "明", "西早覃": "覃", "竹付符": "符", "草办苏": "苏",
          "美女姜": "姜", "羊女姜": "姜", "米田番": "番", "女子好": "好", "人韦伟": "伟", "单人韦": "伟", "文武斌": "斌", "双土圭": "圭", "三石磊": "磊", "三金鑫": "鑫",
          "三水淼": "淼", "三火焱": "焱", "三木森": "森", "三口品": "品", "三日晶": "晶", "三土垚": "垚", "言射谢": "谢", "言身寸谢": "谢", "言身寸": "谢", "立人何": "何"}


@dataclass
class Lesson:
    """教到一半，或教完了。word 齐了才有；ask 是要问他的那句。"""
    heard: str                                  # 听成的
    parts: List[str] = field(default_factory=list)      # 每个字定下来是什么，没定的是空串
    word: str = ""
    ask: str = ""
    at: int = -1                                # 在问第几个
    options: List[str] = field(default_factory=list)    # 摆出来让他挑的字
    draft: str = ""                             # 放进打字框里的，最像的那个
    how: str = ""                               # 他是怎么说的：“图画的图、鸭子的鸭”
    sure: bool = False                          # 每个字都有凭据，可以直接记
    whole: bool = False                         # 两个字以上，个个都说了
    rest: bool = False                          # 除了正在问的那个，别的都有凭据


@lru_cache(maxsize=1)
def _radicals() -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for ln in (where.ROOT / "assets" / "radicals.txt").read_text(encoding="utf-8").splitlines():
            names, _, chars = ln.partition("\t")
            for n in names.split():
                out[n] = out.get(n, "") + chars
    except OSError:
        pass
    return out


@lru_cache(maxsize=1)
def _side() -> "re.Pattern[str]":
    names = "|".join(sorted(map(re.escape, _radicals()), key=len, reverse=True)) or "$^"
    return re.compile(rf"(?:带|有)?(?:一个|个)?({names})(?:旁|头|底|框|边)?(?:儿)?(?:的(?:那个)?|那个|加上?一?个?)?([{_HAN}])(?:字(?![{_HAN}]的))?")


@lru_cache(maxsize=1)
def _tones() -> Dict[str, str]:
    """单字 → 带声调的拼音。只在两个字读音一样、要靠声调分的时候才读。"""
    out: Dict[str, str] = {}
    for p in sorted(where.MODELS.glob("*/lexicon.txt")) if where.MODELS.is_dir() else []:
        with open(p, encoding="utf-8") as f:
            for ln in f:
                if ln[1:2] == " " and len(ln.split()) == 2:
                    out.setdefault(ln[0], ln.split()[1])
    return out


@lru_cache(maxsize=256)
def _in_a_word(c: str) -> str:
    """问“是哪个”时拿来举例的词：带这个字的、最常见的两个字的词。"""
    import asr_homophone
    h = asr_homophone.shared()
    if not h.load():
        return ""
    best = max(((int(n), w.decode()) for w, n in _pair_pattern(c).findall(h._blob)), default=(0, ""))
    return best[1] if best[0] > 100 else ""


def _pair_pattern(c: str) -> "re.Pattern[bytes]":
    b, any_han = re.escape(c.encode()), rb"[\xe4-\xe9][\x80-\xbf]{2}"
    return re.compile(rb"\t(" + b + any_han + rb"|" + any_han + b + rb")\t(\d+)")


Slot = Tuple[str, str, str, str]


def _sounds(a: str, b: str) -> bool:
    t = heard.pinyin()
    return len(a) == len(b) and all(_like(x, y, t) for x, y in zip(a, b))


def _in(about: str, x: str) -> bool:
    """x 是不是 about 里哪个字的音。"""
    return any(_like(c, x, heard.pinyin()) for c in about)


def _slots(s: str, most: int) -> Iterable[List[Slot]]:
    """把“图画的图、鸭子的鸭”切成一段一段：[(哪一类, 说明, 那个字, 原话；听歪了才对上的，原话是空的)]。切法不止一种时挨个给。"""
    s = s[_SEP.match(s).end():]
    if not s:
        yield []
        return
    if most <= 0:
        return
    for name, c in _SPLIT.items():
        if s.startswith(name) or _sounds(s[:len(name)], name):      # “木子里”“尔东城”：听成了同音的
            rest = re.sub(rf"^的{c}", "", s[len(name):])
            for tail in _slots(rest, most - 1):
                yield [("sure", name, c, name if s.startswith(name) else ""), *tail]
    m = _side().match(s)
    if m:
        for tail in _slots(s[m.end():], most - 1):
            yield [("side", m[1], m[2], m[0]), *tail]
    m = _LETTERS.match(s)
    if m and m[1].strip():
        got = re.sub(r"(?:两个|双|2\s*个)\s*([A-Za-z])", r"\1\1", m[1])
        for tail in _slots(s[m.end():], most - 1):
            yield [("letters", "", "".join(re.findall("[A-Za-z]", got)), m[1].strip()), *tail]
    for size in range(1, 8):      # “图画的图”；说明里自己带“的”的，往后多找几个
        m = re.match(rf"([{_HAN}]{{{size}}})([的则在再怎之])(?:那个)?([{_HAN}])(?:字(?![{_HAN}]的))?", s)
        if m and (m[2] == "的" or size > 1 and _in(m[1], m[3])):      # “清楚则轻”：“的”也会听错，那就得读音对得上才算
            for tail in _slots(s[m.end():], most - 1):
                yield [("of", m[1], m[3], f"{m[1]}的{m[3]}" if m[2] == "的" else ""), *tail]


def _like(c: str, x: str, table: Mapping[str, str]) -> float:
    return heard.same(table.get(c, ""), table.get(x, "")) if c != x else 1.0


def _same_tone(cands: Sequence[str], x: str) -> List[str]:
    t = _tones()
    return [c for c in cands if t.get(c) == t.get(x)] or list(cands)


def _pick(slot: Slot, said: str, table: Mapping[str, str], typed: bool) -> Tuple[str, List[str]]:
    """一段说明 → (定下来的字, 候选)。都没有就是对不上。said：这个位置上听到的那个字。"""
    kind, about, x, _ = slot
    if kind in ("sure", "letters"):
        return x, []
    if kind == "of":
        if x in about and typed:
            return x, []
        if not typed and len(set(about)) < 2:      # “得的得”“西西的西”：等于没说
            return "", []
        if not typed and (x not in about or not heard.common_word(about)):      # “涂画的图”：说明自己也听错了，换成读音一样的真词
            top, alt = _real(about), _real(about, x)
            if top and alt and top != alt and x not in top and _freq(top) - _freq(alt) < 4:      # “图画的土”：图画的图，还是土话的土
                return "", list(dict.fromkeys([*(c for c in top if _like(c, x, table) >= 1.0), x]))
            if x in about and not alt and top:      # “右子的右”：没有“右子”这个词，是柚子、幼子、游子，听不出来
                import asr_homophone
                h = asr_homophone.shared()
                words_ = sorted(h._lookup(h.key(about)), key=lambda w: -w[1])
                some = list(dict.fromkeys(c for w, p in words_ if p > -14.5 for c in w if _like(c, x, table) >= 1.0))[:3]
                if some:
                    return "", [*some, x]
            about = (alt if x in about else top) or about
        near = list(dict.fromkeys(c for c in about if _like(c, x, table) >= 1.0)) or list(dict.fromkeys(c for c in about if _like(c, x, table)))
        if not near and said:
            near = list(dict.fromkeys(c for c in about if _like(c, said, table)))
        if len(near) > 1:                 # “意义的意”：两个字一个音。声调也一样才问
            near = _same_tone(near, x)
        return (near[0], []) if len(near) == 1 else ("", near)
    pool = _radicals().get(about, "")
    if x in pool and typed:
        return x, []
    want = x if any(_like(c, x, table) >= 1.0 for c in pool) else said
    near = [c for c in dict.fromkeys(pool) if want and _like(c, want, table) >= 1.0]
    near = _same_tone(near, want) if len(near) > 1 else near
    if len(near) > 1:
        near.sort(key=lambda c: -_often(c))
        if near[0] == want and _often(near[0]) - _often(near[1]) > 1.0:      # “三点水的江”：听到的就是它，别的（浆）少见得多
            return near[0], []
        near = [c for c in near if _often(c) > _often(near[0]) - 5][:3]      # 生僻得多的不拿来问
    return (near[0], []) if len(near) == 1 else ("", near)


_MIX = (("z", "zh"), ("c", "ch"), ("s", "sh"), ("n", "l"), ("in", "ing"), ("en", "eng"), ("an", "ang"))


def _rival(about: str, x: str, same: bool) -> bool:
    """有没有另一个一样常见、听着一样的词，里面不是这个字：“压制的压”多半是鸭子的鸭。same：名字里听到的正好也是这个字，那只差声调、平翘舌的就不算了。"""
    import asr_homophone
    h = asr_homophone.shared()
    ways = []
    for p in h.key(about).split():
        some = {p}
        for a, b in _MIX[:4]:
            some |= {re.sub(rf"^{u}(?=[aeiouv])", v, q) for q in some for u, v in ((a, b), (b, a))}
        for a, b in _MIX[4:]:
            some |= {re.sub(rf"(?<=[a-z]){u}$", v, q) for q in some for u, v in ((a, b), (b, a))}
        ways.append(sorted(some))
    if not ways or len(ways) > 4:
        return False
    t, p = _tones(), _freq(about)
    if any(q > p - 4 and x not in w and len(w) == len(about) and all(t.get(a) == t.get(b) for a, b in zip(w, about)) for w, q in h._lookup(h.key(about))):
        return True      # 声调都一样（佳人、家人）：念一百遍也分不出
    if same:
        return False
    least = p - 2.5
    return any(q > least and x not in w for k in itertools.product(*ways) for w, q in h._lookup(" ".join(k)))


def _solid(slot: Slot, c: str, said: str, table: Mapping[str, str]) -> bool:
    """这个字有没有真凭实据：原话没听歪，说明是个真词、字就在里面，跟听到的名字同音；另有常见的同音词时，名字里听到的也得正好是它。"""
    kind, about, x, raw = slot
    if not raw or c != x or not said or not _like(said, x, table):
        return False
    if kind == "of":
        return x in about and len(set(about)) > 1 and heard.common_word(about) and sum(_like(o, x, table) >= 1.0 for o in set(about)) == 1 and not _rival(about, x, said == x)
    return kind == "sure" or kind == "side" and said == x


def _often(c: str) -> float:
    import asr_homophone
    h = asr_homophone.shared()
    return next((p for w, p in h._lookup(h.key(c)) if w == c), -99.0) if h.load() and h.key(c) else -99.0


def _real(about: str, has: str = "") -> str:
    """跟它读音一样、最常见的真词（里面要有 has 这个字）。"""
    import asr_homophone
    h = asr_homophone.shared()
    return max((x for x in h._lookup(h.key(about)) if has in x[0]), key=lambda x: x[1], default=("", 0))[0] if h.load() and h.key(about) else ""


def _freq(w: str) -> float:
    import asr_homophone
    h = asr_homophone.shared()
    return next((p for x, p in h._lookup(h.key(w)) if x == w), -99.0) if h.load() and h.key(w) else -99.0


def _spelling(name: str, letters: str) -> str:
    """字母拼好了，大小写怎么写：听到的就是这几个字母，照听到的；三个字母以内多半是缩写。"""
    m = re.search(re.escape(letters), re.sub(r"[^A-Za-z]", "", name), re.I)
    if m and not m[0].islower():
        return m[0]
    return letters.upper() if len(letters) <= 3 else letters[0].upper() + letters[1:].lower()


_BOX = re.compile(r"^[\s，,。]*(?:(?:那|来|我|再|让我|我来|我想|我要)[\s，,]*)*(?:[教叫]你(?=一?个?(?:新|生)?(?:词|名字|人名))|教给你|(?:记|学)(?=一?个新词|一?个词))(?:一|几)?个?(?:新|生)?(?:词语?|名字|人名)(?:吧|啊|呀)?(?:[\s，,：:。]*(?:是|叫)?[\s，,：:]*(?P<w>(?!什么|怎么|啥)[^，,。；;的是]{2,12}))?[\s。.!！~～]*$")
_LIKE_LEAD = re.compile(r"(?:ji|di|li|yi|qi|ti|zhi|bi|ni|jie|ye)(?: yi| qi)? (?:zhu|zhong|zu|chu|zhou|shu|zi|ru|jiu|xia|jia|xie)(?: (?:ge|zhe ge|yi xia))?")
OPEN_BOX = "好，写在框里，按回车我就记住。"


def _rest(s: str) -> Tuple[str, bool]:
    """去掉开头的“记住” → (剩下的, 是不是听得清清楚楚)。听成了“第一种”“地主”的，后面真是在说字才算（teach 里再看）。"""
    m = _LEAD.match(s)
    if m:
        return m["rest"], True
    t = heard.pinyin()
    for n in (3, 2):
        if re.match(rf"[{_HAN}]{{{n}}}", s) and _LIKE_LEAD.fullmatch(" ".join(t.get(c, "") for c in s[:n])):
            return s[n:].lstrip(" ，,：:。").rstrip(" 。.!！~～"), False
    return "", False


def teach(text: str, table: Mapping[str, str], typed: bool = False) -> Optional[Lesson]:
    """这句话是不是在教一个词的写法。不是返回 None（“记住我每周三不排课”“记住明天交报告”都不是）。"""
    s = str(text or "").strip()
    if not table or len(s) > 90:
        return None
    box = _BOX.match(s)
    if box:
        name = (box["w"] or "").strip()
        return Lesson(name, [name], name, how="", sure=True) if typed and name else Lesson(name, ask=OPEN_BOX, draft=name)
    rest, clear = _rest(s)
    rest = rest.strip(" 「」“”\"")
    if not rest:
        return None
    got = _taught(rest, table, typed, clear)
    if got and not clear:
        got = got if got.whole else _unclear(rest)
        if not got or not got.whole:
            return None
        got.sure, got.ask = False, got.ask or _check(got.word)
    return got


def _taught(rest: str, table: Mapping[str, str], typed: bool, clear: bool = True) -> Optional[Lesson]:
    one = re.fullmatch(rf"(.{{1,12}}?)(?:的|，|,|里的|里面的|中的)(?:那个)?([{_HAN}])(?:字)?(?:是|，|,)(.+)", rest)      # “图鸭的图是图画的图”：只说清一个字
    if one:
        got = _one_char(one[1], one[2], one[3], table, typed)
        if got:
            return got
    best = None
    for size in range(1, min(len(rest), 16)):
        name, tail = rest[:size].strip(" ，,「」“”\""), rest[size:]
        cut = re.match(_IS + r"+", tail)
        if not name or not heard.plain(name) or re.search(r"[，,。；;：:]", name) or name[-1] in "是的" and not cut:
            continue
        toks = re.findall(rf"[{_HAN}]|[A-Za-z]+|[0-9]", name)
        if len(toks) < 2 and not toks[0].isascii():      # 一个字不算词，记了会把别的话改错
            continue
        for slots in _slots(tail, len(toks) + 1):
            got = _fit(name, toks, slots, table, typed) if slots else None
            if got and (best is None or _rank(got, bool(cut)) > best[0]):
                best = (_rank(got, bool(cut)), got)
    return best[1] if best else _unclear(rest, clear)


def _unclear(rest: str, clear: bool = False) -> Optional[Lesson]:
    """看得出是在教一个词，可字没听准，对不上：打开框请他写，不当成别的事去记。"""
    ask = "这个词没听准。在框里改好，按回车。"
    m = re.match(rf"(.{{1,12}}?){_IS}(.+)", rest)
    said = re.findall(rf"([{_HAN}]{{2,4}})[的则在再怎之]([{_HAN}])(?![{_HAN}]{{4}})", m[2]) if m else []
    if sum(_in(a, x) for a, x in said) >= 2:
        chars = [x for _, x in said]
        return Lesson(m[1], draft="".join(chars) if len(chars) <= 4 else m[1], ask=ask, whole=True)
    for name, tail in re.findall(rf"^[\s，,]*([{_HAN}]{{2,4}}?)(?:[是事叫]|[，,\s]+)[\s，,]*(.+)$", rest):      # 后半截全听乱了，可第一段说的正是名字的第一个字
        first = re.match(rf"([{_HAN}]{{2,3}})[的则在再怎之]?([{_HAN}])?(?![{_HAN}]{{3}})", tail)
        split = next((c for k, c in _SPLIT.items() if len(tail) >= len(k) > 2 and _in(k[-1], tail[len(k) - 1]) and sum(_in(a, b) for a, b in zip(k, tail)) >= len(k) - 1), "")      # 三个字错一个还认
        if split:
            return Lesson(name, draft=split + name[1:], ask=ask, whole=True)
        if first and first[2] and _in(name[0], first[2]) and _in(first[1], first[2]) and re.search(r"[，,\s、]", tail):
            return Lesson(name, draft=first[2] + name[1:], ask=ask)
    one = re.search(rf"(?:^|[是，,\s])([{_HAN}]{{2}})[的地得则在再怎之自着子]([{_HAN}])(?=[，,\s]|$)", rest) if clear else None      # “……，平安自安”：有一段还听得出是在说字
    if one and any(_like(c, one[2], heard.pinyin()) >= 1.0 for c in one[1]):
        name = re.match(rf"[{_HAN}]{{2,4}}?(?=[是事市，,\s])|[{_HAN}]{{2,3}}", rest)
        return Lesson(name[0], draft=name[0], ask=ask) if name else None
    return None


def _rank(got: Lesson, cut: bool) -> tuple:
    return bool(got.word), -sum(not p for p in got.parts) + bool(got.options), cut, len(got.parts)


def _one_char(name: str, which: str, desc: str, table: Mapping[str, str], typed: bool) -> Optional[Lesson]:
    toks = re.findall(rf"[{_HAN}]|[A-Za-z]+|[0-9]", name)
    at = [i for i, t in enumerate(toks) if t == which] or [i for i, t in enumerate(toks) if _like(t, which, table)]
    slots = next((x for x in _slots(desc, 1) if len(x) == 1), None)
    if len(at) != 1 or not slots or len(toks) < 2:
        return None
    c, some = _pick(slots[0], toks[at[0]], table, typed)
    if not (c or some) or not any(_like(x, toks[at[0]], table) for x in ([c] if c else some)):
        return None
    snapped = c != toks[at[0]] and heard.common_word("".join(toks))      # 听成了“涂鸦”这样的现成词：别的字也不能照听到的记
    toks[at[0]] = c
    if snapped and not some:
        parts = [c if i == at[0] else "" for i in range(len(toks))]
        return _finish(Lesson(name, parts, at=parts.index("")), toks)
    return _finish(Lesson(name, toks, at=at[0] if some else -1, options=some, sure=typed), toks)


def _fit(name: str, toks: List[str], slots: List[Tuple[str, str, str]], table: Mapping[str, str], typed: bool) -> Optional[Lesson]:
    """说明和听到的名字对得上才算：字数一样、多半的音一样。全是字母的，名字听成什么样都行。"""
    if all(k == "letters" for k, *_ in slots):
        letters = "".join(x for _, _, x, _ in slots)
        word = _spelling(name, letters)
        sure = typed or heard.plain(name) == letters.lower()
        return Lesson(name, [letters], word, "" if sure else _check(word), draft=word, how=" ".join(letters.upper()), sure=sure, whole=True) if len(letters) > 1 else None
    if len(slots) > len(toks) or len(toks) > len(slots) and len(slots) == 1 and slots[0][0] == "of" and len(toks) > 4:
        return None
    parts, open_at, some, hits, checked, solid = [], -1, [], 0, 0, []
    for i, slot in enumerate(slots):
        said = toks[i] if re.match(f"[{_HAN}]", toks[i]) else ""
        c, options = _pick(slot, said, table, typed)
        if not c and not options and open_at < 0:
            open_at = i
        elif options and open_at < 0:
            open_at, some = i, options
        parts.append(_spelling(name, c) if slot[0] == "letters" else c)
        solid.append(typed or (heard.plain(toks[i]) == c.lower() if slot[0] == "letters" else _solid(slot, c, said, table)))
        if said and slot[0] != "letters":
            checked += 1
            hits += any(_like(x, said, table) for x in ([c] if c else options or [slot[2]]))
    if checked and hits * 2 < checked or len(slots) < len(toks) and hits < len(slots) or not checked and len(slots) < 2:
        return None
    if len(slots) < len(toks) and open_at < 0:      # 话没说完，或者漏了一个：问那个
        open_at = len(slots)
    return _finish(Lesson(name, parts + [""] * (len(toks) - len(parts)), at=open_at, options=some, how="、".join(x[3] for x in slots) if all(x[3] for x in slots) else "",
                          sure=all(solid) and len(slots) == len(toks), whole=len(slots) == len(toks) > 1,
                          rest=all(x for k, x in enumerate(solid) if k != open_at)), toks)


def _check(word: str) -> str:
    return f"不对就在框里改，按回车。「{word}」，写得对吗？"      # 问句放最后：接着说的“对”才算在答它


def _finish(got: Lesson, toks: Sequence[str] = ()) -> Lesson:
    said = toks[got.at] if 0 <= got.at < len(toks) else ""
    got.draft = "".join(p or (got.options[0] if i == got.at and got.options else toks[i] if i < len(toks) else "") for i, p in enumerate(got.parts))
    if got.at < 0:
        got.word = "".join(got.parts)
        got.ask = "" if got.sure else _check(got.word)
        return got
    if got.options:
        shown = [f"{_in_a_word(c)}的{c}" if _in_a_word(c) else c for c in got.options[:3]]
        got.ask = "说一声，或者在框里改，按回车。是" + "，还是".join(shown) + "？"
    else:
        got.ask = "在框里改好，按回车。" + (f"「{said}」是哪个字？" if said else "还有一个字是哪个？")
    return got


def answer(got: Lesson, text: str, table: Mapping[str, str], typed: bool = False) -> Optional[Lesson]:
    """问了“是哪个字”，他答的这句。答的不是这个返回 None。"""
    if not got.parts:      # 整个没听清：等他重说一遍，或者直接打字
        whole = str(text or "").strip()
        return teach(whole, table, typed) or teach("记住，" + whole, table, typed)
    s = re.sub(r"^(?:是|就是|嗯|对)+[，,\s]*|[\s。.!！~～]+$|(?:吧|啊|呀)$", "", str(text or "").strip())
    if got.at < 0:      # 问的是“写得对吗”
        return None
    got = Lesson(got.heard, list(got.parts), at=got.at, options=list(got.options), how="", rest=got.rest, sure=got.rest)
    toks = re.findall(rf"[{_HAN}]|[A-Za-z]+|[0-9]", got.heard)
    said = toks[got.at] if got.at < len(toks) and re.match(f"[{_HAN}]", toks[got.at]) else ""
    n = re.fullmatch(r"第?([一二两三123])个?(?:字)?|(前|后)面?(?:那|一)?个?", s)
    if n and got.options:
        i = {"前": 0, "后": len(got.options) - 1}[n[2]] if n[2] else "一二三".find(n[1].replace("两", "二")) if n[1] in "一二两三" else int(n[1]) - 1
        c = got.options[i] if 0 <= i < len(got.options) else ""
    else:
        slots = next((x for x in _slots(s, len(toks)) if x), None)
        if slots is None:
            if len(s) > 4 or not got.options:
                return None
            c = next((o for o in got.options if o in s), "")
        elif len(slots) > 1:                      # 干脆从头说了一遍
            return _fit(got.heard, toks, slots, table, typed)
        else:
            c, some = _pick(slots[0], said, table, typed)
            got.sure = got.rest and (typed or _solid(slots[0], c, slots[0][2], table))
            if some and not c:
                got.options = some
                return _finish(got, toks)
    if not c:
        return None
    got.parts[got.at], got.options = c, []
    got.at = next((i for i, p in enumerate(got.parts) if not p), -1)
    return _finish(got, toks)


_FORGET = re.compile(r"^(?:请|你|帮我|给我)*(?:把)?(?:(?P<a>忘掉|忘了|忘记|别记|不要记|不用记)(?:了)?|(?P<b>删掉|去掉|删除))[「“\s]*(?P<w>.{1,24}?)[」”\s]*(?P<t>(?:这|那)个(?:名字|词|叫法|写法|字))?(?:了|吧)?[。.!！\s]*$")
_FORGET_BA = re.compile(r"^(?:请|你|帮我|给我)*把[「“]?(?P<w>.{1,24}?)[」”]?(?P<t>(?:这|那)个(?:名字|词|叫法|写法|字))?(?P<a>忘掉|忘了|忘记)(?:吧)?[。.!！\s]*$")
_LAST = re.compile(r"(?:刚刚?才?|上一?个|刚刚?教你?的?|刚才教你?的?|刚才记的?|刚记的?)+(?:教你?的?|记的?|说的?)*(?:那个|这个)?(?:新?词|名字|字)?")


def forgets(text: str, book: Mapping[str, str], table: Mapping[str, str], last: str = "") -> str:
    """“忘掉图鸭”“忘掉刚才那个词” → 要忘的那个词；说的不是记着的词返回空串。“删掉图鸭”可能是删文件，要说“这个词”才算。"""
    s = str(text or "").strip()
    m = _FORGET.match(s) or _FORGET_BA.match(s)
    if not m or not book or m.groupdict().get("b") and not m["t"]:
        return ""
    w = m["w"]
    if last and last in book.values() and _LAST.fullmatch(w):
        return last
    p, right = heard.plain(w), list(dict.fromkeys(book.values()))
    if not p:
        return ""
    for k, v in book.items():
        if p in (heard.plain(k), heard.plain(v)):
            return v
    q = [t[0] for t in heard.tokens(w, table)]      # 两个字的词常被听成同音的别的字
    same = [v for v in right if [t[0] for t in heard.tokens(v, table)] == q]
    return same[0] if len(same) == 1 and len(q) > 1 else ""


def about_words(text: str, book: Mapping[str, str]) -> bool:
    """这句是在教一个词、或者让它忘掉一个记着的词：一定是对电脑说的。先看有没有那几个字，平常的话不花时间。"""
    s = str(text or "")
    if not re.search(r"记|学|教|叫你|认识一下|忘|这个词|那个词|这个名字|那个名字", s[:12] + s[-6:]) and ("是" not in s[:16] or not _rest(s)[0]):
        return False
    table = heard.pinyin()
    return teach(s, table) is not None or bool(forgets(s, book, table)) or bool(re.fullmatch(r"忘掉" + _LAST.pattern + r"[。.!！\s]*", s.strip()))


def half(text: str) -> bool:
    """“记住，图鸭是图画的图”：还差一个字没说，多等一会儿。"""
    s = str(text or "")
    if "记" not in s[:8]:
        return False
    got = teach(s, heard.pinyin())
    return got is not None and got.at > 0 and not got.options and all(got.parts[:got.at]) and not any(got.parts[got.at:])


def fits(got: Lesson, typed: str) -> bool:
    """打在框里的是不是那个词：他也可能不理这个框，打了一句别的事。"""
    import wordbook
    s, old = heard.plain(typed), heard.plain(got.draft or got.heard)
    if not heard.is_name(typed) or len(s) < 2 or wordbook.command(typed) or re.match(r"(?:打开|关掉|关闭|搜|查|帮我|给我|播放|放|切|去|回)", typed):
        return False
    return not old or bool(set(s) & set(old)) or any(_in(old, c) for c in s) or s.isascii() != old.isascii()
