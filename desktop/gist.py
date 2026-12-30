"""听平常话的意思：一句话拆成一件事里会用到的词，每个字都有着落才算听懂，剩一个字没着落都不算。

一句句写死的规矩，换个语序、多个口头禅就不认；放宽了又会把闲聊当吩咐。这里只管词：哪个词是什么意思由用它的人给，
顺序随便，口头禅跳过，识别器写错的同音字（两个字以上的词）按读音认。“正文开头写得不错”里“写得不错”没有着落，就不是在滚动。
"""
from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional, Tuple

CLAUSE = re.compile(r"[\s，,。；;、！!？?…~～]+")
Token = Tuple[str, str]      # (是什么, 词表里的那个词)
_POINTS = re.compile(r"(?:帮我|给我|麻烦|请|你|那就|就|直接|再|把|将|[，,\s])*(?:(?:鼠标|光标)(?:移动?|放|挪动?|停|悬停)?(?:到|在)|悬停|右键|右击|双击|(?:点|按)(?!错)(?:一?下|击|开)?(?:那个|这个)?(?:最)?[左右上下](?:边|面|角|[上下]角))[^，,。；;怎]{1,14}|[^，,。；;]{1,14}(?:点|按)(?:一下|下)(?:吧|啊|呀|呗)*")


def points(text: str) -> bool:
    """叫我去点、去指眼前的一样东西：“搜索按钮点一下”“鼠标放到桌面上”“点左边那个备注”。不是要搜、要填、要搬文件。"""
    return _POINTS.fullmatch(re.sub(r"[。.!！~～\s]+$", "", str(text or "").strip())) is not None


class Words:
    """一件事的词表：{是什么: "词 词 词"}。"""

    def __init__(self, tags: Mapping[str, str]):
        self.tag: Dict[str, str] = {w: t for t, ws in tags.items() for w in ws.split()}
        self.most = max(map(len, self.tag))
        self._heard: Optional[Dict[Tuple[str, ...], Token]] = None

    def _by_sound(self) -> Tuple[Dict[Tuple[str, ...], Token], Mapping[str, str]]:
        from .phonetic import table
        t = table()
        if self._heard is None or not self._heard and t:
            self._heard = {tuple(t[c] for c in w): (tag, w) for w, tag in self.tag.items() if len(w) >= 2 and all(c in t for c in w)} if t else {}
        return self._heard, t

    def cover(self, s: str, heard: bool = True) -> Optional[List[Token]]:
        """整句拆成词；有字没着落返回 None。字面认不全的，再许两处同音字。"""
        got = self._cover(s, {}, {}, 0)
        if got is None and heard and 2 <= len(s) <= 40:
            by, t = self._by_sound()
            got = self._cover(s, by, t, 2) if by else None
        return got

    def _cover(self, s: str, by: Mapping, t: Mapping, wrong: int) -> Optional[List[Token]]:
        n = len(s)
        best: List[Optional[Tuple[int, int, int, str, str]]] = [None] * n + [(0, 0, n, "", "")]      # (错了几处, 几个词, 到哪儿, 是什么, 哪个词)
        for i in range(n - 1, -1, -1):
            for j in range(i + 1, min(n, i + self.most) + 1):
                if best[j] is None:
                    continue
                w, miss = s[i:j], 0
                tag = self.tag.get(w)
                if tag is None and by and j - i >= 2:
                    (tag, w), miss = by.get(tuple(t.get(c, c) for c in w)) or (None, w), 1
                if tag is None:
                    continue
                new = (best[j][0] + miss, best[j][1] + 1, j, tag, w)
                if new[0] <= wrong and (best[i] is None or new[:2] < best[i][:2]):
                    best[i] = new
        if best[0] is None:
            return None
        out, i = [], 0
        while i < n:
            _, _, i, tag, w = best[i]
            out.append((tag, w))
        return out


def only(word: re.Pattern, s: str, most: int = 10) -> bool:
    """整段全是这些词接起来的。一个字一个字往后推，不回头换着拆：同一个词连着说几十遍也不会越来越慢。"""
    ok = {0}
    for i in range(len(s)):
        if i in ok:
            ok.update(j for j in range(i + 1, min(len(s), i + most) + 1) if word.fullmatch(s, i, j))
    return len(s) in ok


def clauses(text: str) -> List[str]:
    return [c for c in CLAUSE.split(str(text or "")) if c]


# ---------------------------------------------------------------- 听错的同音字、说是哪个字

def mend(text: str, words: str) -> str:
    """把听成同音字的那几个词改回来：“文件加”→“文件夹”。words 是这件事里才会用到的词，空格隔开；本来就写对了的不动。"""
    from .phonetic import table
    t = table()
    if not t:
        return text
    said = [t.get(c, c) for c in text]
    for w in sorted(words.split(), key=len, reverse=True):
        want, n, i = [t.get(c, c) for c in w], len(w), 0
        while i + n <= len(text):
            if said[i:i + n] == want and text[i:i + n] != w:
                text = text[:i] + w + text[i + n:]
                i += n
            else:
                i += 1
    return text


# 拆开说一个字：“立早章”“弓长张”
PIECES = {"立早": "章", "弓长": "张", "木子": "李", "耳东": "陈", "双木": "林", "口天": "吴", "古月": "胡", "言午": "许", "双口": "吕", "走肖": "赵", "文刀": "刘", "卯金刀": "刘", "人可": "何", "单人": "何", "木易": "杨", "草头": "黄", "十八子": "李",
          "双人": "徐", "女子": "好", "日月": "明", "禾火": "秋", "米田共": "粪", "三横一竖": "王", "三横": "王", "早耳": "郭", "余邑": "徐", "千里草": "董", "君羊": "群", "水寿": "涛", "三石": "磊", "三水": "淼", "三金": "鑫", "日成": "晟", "文武": "斌", "山今": "岑", "田力": "男", "竹付": "符", "大可": "奇", "西早": "覃"}
_HAN = r"\u4e00-\u9fff"
_WHICH = re.compile(rf"(?:就?是|那个|用|写|读|念|第.个字是|[{_HAN}]?(?:就)?是)?(?P<w>[{_HAN}]{{1,5}}?)(?:里面?|里头)?的(?:那个)?(?P<c>[{_HAN}])(?:字|啊|呀|哦|嘛|吧)*")
_SHAPE = re.compile(rf"(?:上面|上头|下面|下头|左边|右边|旁边|外面|里面|头上|中间)?(?:没有?|不带|不是|带|有|是|加)(?:个|那个|一个)?(?:[{_HAN}]{{1,3}}(?:头|旁|底|边|框|水|点|字)|[草雨竹宝山日月木水火土金王女口心石田])(?:的)?(?:那个)?(?:[{_HAN}])?")


def char_of(note: str) -> str:
    """“工程的程”“是安宁的宁”“立早章”→ 说的那个字；不是在说哪个字返回空串。"""
    s = note.strip()
    m = _WHICH.fullmatch(s)
    if m and m["c"] in m["w"]:
        return m["c"]
    s = re.sub(r"^(?:就?是|那个|姓)+|(?:那个字|那个|的|字|啊|呀|吧)+$", "", s)
    return s[-1] if len(s) >= 3 and PIECES.get(s[:-1]) == s[-1] else ""


def notes(text: str) -> Optional[List[str]]:
    """整段都在说是哪几个字 → 那几个字：“江河的江月亮的月梅花的梅”→ 江月梅。“上头没有雨”这种说样子的跳过。"""
    out: List[str] = []
    for c in clauses(text):
        if (one := char_of(c)):
            out.append(one)
            continue
        if _SHAPE.fullmatch(c):
            continue
        run, at = [], 0
        for m in re.finditer(rf"[{_HAN}]{{1,4}}?的([{_HAN}])", c):
            if m.start() != at or m[1] not in m[0][:-2]:
                return None
            run.append(m[1])
            at = m.end()
        if not run or c[at:] not in ("", "字", "啊", "呀"):
            return None
        out += run
    return out


def respell(value: str, chars: List[str]) -> Optional[str]:
    """把 value 里读音一样的那个字换成他说的这个；有一个对不上、或者对得上不止一处，返回 None。"""
    from .phonetic import table
    t = table()
    for c in chars:
        if c in value:
            continue
        at = [i for i, x in enumerate(value) if t.get(x) and t.get(x) == t.get(c)] or [i for i, x in enumerate(value) if _near(t.get(x), t.get(c))]
        if len(at) != 1:
            return None
        value = value[:at[0]] + c + value[at[0] + 1:]
    return value


def _near(a: Optional[str], b: Optional[str]) -> bool:
    import heard
    return bool(a and b) and heard.fold(a) == heard.fold(b)


def split_note(text: str) -> Tuple[str, List[str]]:
    """“程小满，工程的程”→ ("程小满", ["程"])；后面说的不是哪个字，原样还回来。"""
    parts = clauses(text)
    for i in range(1, len(parts)):
        said = notes(" ".join(parts[i:]))
        if said:
            return "，".join(parts[:i]), said
    for i in range(1, len(text) - 3):      # 识别器没给停顿：“电饭包煲汤的煲”
        if text[-1:] in text[i:-1] and (said := notes(text[i:])) and respell(text[:i].rstrip("，, "), said) is not None:
            return text[:i].rstrip("，, "), said
    return text, []


def spoken(text: str) -> str:
    """说出来的一个名字、一个词：去掉想词的那几下、改口留后一个、按他说的字改。“毛毯，不对，毛巾”→ 毛巾。"""
    s = text.strip(" ，,。、“”\"'「」")
    s = re.sub(r"^(?:(?:嗯|呃|额|哦|那个|那什么|就是|就)(?=[\s，,那嗯呃就叫])[\s，,]*)+|(?:那个)?(?:叫什么(?:来着)?|怎么说来着|是什么来着|叫啥来着)[\s，,]*(?=.)", "", s)
    s = re.sub(r"^(?:嗯|呃|那个那个|那个(?=叫))+", "", s).strip(" ，,")
    if m := re.fullmatch(r"(?P<a>.{2,16}?)[\s，,]*(?:对|就是|嗯)[\s，,]*(?P=a)", s):      # “二十四节气，对，二十四节气”
        s = m["a"]
    if m := re.fullmatch(r"(?P<a>.{1,20}?)(?:[\s，,]*(?:不对|哦不对?|不不+|错了|说错了|啊不是)[\s，,]*(?:应该)?(?:是|叫)?|[\s，,]*不是[\s，,]*(?:应该)?(?:是|叫)|[\s，,]+不是?[\s，,]+)(?P<b>[^，,吗呢？?]{1,20})", s):
        s = m["b"]
    value, said = split_note(s)
    return (respell(value, said) or value) if said else s
