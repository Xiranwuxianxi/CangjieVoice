"""看上下文猜字：刚聊过的词，接下来多半还会说到（纯标准库，离线）。

它刚说过“静电容键盘更安静”，你接着问“静电容贵不贵”，这三个字就不该听成别的。
从它最近说的几句、你打字写的几句里，挑出不常见的词，交给识别模型当热词，也交给同音字纠正当名单。
你嘴里说的不算：听错的词要是也记进来，只会越听越错。只留在内存里，聊过几句就忘。
"""
from __future__ import annotations

import math
import re
from collections import deque
from difflib import SequenceMatcher
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import asr_homophone
import asr_names

TURNS = 8                       # 记最近几句（回答是一小句一小句念的）
MOST = 40                       # 最多几个词：热词太多会互相抢
KEEP_S = 600.0                  # 过了这么久，多半换话题了
RARE = math.log(1200 / 6.0e7)   # 比这更常见的词，识别器本来就听得准，放进来只会添乱
_HAN = re.compile(r"[\u4e00-\u9fff]+")
_LINK = set("的了是在有和与或就都也很还要会能可不没被把给让对从到为以及吗呢吧啊呀哦嗯这那哪个些我你他她它们您一二三四五六七八九十两几多少个只条次种下上里外中后前更最太再又才刚去来说看想用做打开叫比常起成最贵")


def cut(s: str, h: asr_homophone.Homophones) -> List[Tuple[str, float]]:
    """按词频断开一串汉字：[(词, 词频得分)]。"""
    best: List[Tuple[float, tuple]] = [(0.0, ())] + [(-1e9, ())] * len(s)
    for i in range(len(s)):
        for size in range(1, min(6, len(s) - i) + 1):
            w = s[i:i + size]
            k = h.key(w)
            p = next((x for y, x in h._lookup(k) if y == w), None) if k else None
            if p is None:
                if size > 1:
                    continue
                p = asr_homophone.UNKNOWN
            if best[i][0] + p > best[i + size][0]:
                best[i + size] = (best[i][0] + p, best[i][1] + ((w, p),))
    return list(best[-1][1])


def terms(text: str) -> List[str]:
    """一句话里值得记的词：不常见的词，连着后面那个单字也记一份（“静电”＋“容”）；不是普通单词的英文名。"""
    h, out = asr_homophone.shared(), {}
    if h.load():
        for run in _HAN.findall(text[:400]):
            ws = cut(run[:80], h)
            i = 0
            while i < len(ws):
                w, p = ws[i]
                i += 1
                if len(w) == 1 and w not in _LINK:          # 一串散字：词典里没有的名字，如“苏晏舟”“法喜寺”
                    while i < len(ws) and len(ws[i][0]) == 1 and ws[i][0] not in _LINK and len(w) < 4:
                        w, i = w + ws[i][0], i + 1
                    if len(w) > 1:
                        out.setdefault(w)
                    elif i < len(ws) and 2 <= len(ws[i][0]) <= 3 and ws[i][1] < RARE:      # “鹤”＋“见川”
                        out.setdefault(w + ws[i][0])
                elif len(w) > 1 and p < RARE:
                    out.setdefault(w)
                    if i < len(ws) and len(w) < 6 and ws[i][0] not in _LINK and (len(ws[i][0]) == 1 or len(w + ws[i][0]) <= 4 and ws[i][1] < RARE):
                        out.setdefault(w + ws[i][0])
    for w in asr_names.screen_words([text[:120]]):
        if w.isascii():
            out.setdefault(w)
    return list(out)


class Talk:
    def __init__(self) -> None:
        self._said: "deque[Tuple[float, List[str]]]" = deque(maxlen=TURNS)

    def note(self, text: str, now: float) -> None:
        """它说了一句，或者你打字写了一句。"""
        got = terms(text) if text else []
        if got:
            self._said.append((now, got))

    def words(self, now: float) -> List[str]:
        """越近的排越前。"""
        out: Dict[str, None] = {}
        for at, ws in reversed(tuple(self._said)):      # 另一条线程可能正在往里记
            if now - at <= KEEP_S:
                for w in ws:
                    out.setdefault(w)
        return list(out)[:MOST]

    def clear(self) -> None:
        self._said.clear()


UNSURE = -0.3                   # 一个字的把握低于这个（对数概率），才算没听准
UNSURE_FAR = -0.75              # 声调不一样、只是口音近的：多半是另一个名字（“张倩”和“张谦”），要没把握得多才换


def doubts(tokens, probs) -> List[Tuple[str, float]]:
    """识别器吐出来的每个汉字和它的把握，按先后。"""
    return [(c, p) for t, p in zip(tokens, probs) for c in t if _HAN.match(c)]


def _splits(text: str, a: int, b: int, common) -> bool:
    """换掉这一截，会不会把旁边一个好好的词从中间切开：“加大龙虾”里换“加大龙”，“龙虾”就坏了。"""
    return any(0 < e < len(text) and _HAN.fullmatch(text[e - 1:e + 1]) and common(text[e - 1:e + 1]) for e in (a, b))


def _written(text: str, at: List[int], w: str, there: List[Tuple[int, int]]) -> bool:
    """换成 w 会不会改掉原样写着的另一个名字。屏幕上“张倩”“张谦”都有时，热词把两个的把握都拉低了，看把握分不出来：写出来是哪个就是哪个。
    只有更长的名字把它整个盖住才许改（“黎雅静”听成“李雅静”，碰巧还有个“李雅”），多出来的全是“的、和、在”这类字的不算。"""
    for a, b in there:
        if any(a <= i < b and text[i] != c for i, c in zip(at, w)):
            more = text[at[0]:max(a, at[0])] + text[min(b, at[-1] + 1):at[-1] + 1]
            if not (at[0] <= a and b <= at[-1] + 1) or all(c in _LINK for c in more):
                return True
    return False


def settle(text: str, sure: List[Tuple[str, float]], words, table) -> str:
    """没听准的那几个字，读音和刚聊过、屏幕上写着的词对得上，就是它。两个字的要音完全一样，三个字以上允许口音上的混淆。
    听得准的不动，哪怕同音：你就是在说另一个词。已经原样写着名单里另一个名字的，也不动。"""
    import heard
    han = [i for i, c in enumerate(text) if _HAN.match(c)]
    if not table or len(han) != len(sure) or any(text[i] != c for i, (c, _) in zip(han, sure)):
        return text              # 对不上号就别猜
    weak = [k for k, (_, p) in enumerate(sure) if p <= UNSURE]
    if not weak:
        return text              # 每个字都听准了：登记了上千个词也不用挨个看
    names = sorted(dict.fromkeys(w for w in words if 2 <= len(w) <= 8 and _HAN.fullmatch(w)), key=len, reverse=True)
    there = [m.span() for v in names if v in text for m in re.finditer(v, text)]      # 原样写着名单里的名字的那几截
    hits = []
    for w in names:
        if w in text:
            continue
        for k in range(max(0, weak[0] - len(w) + 1), min(len(han) - len(w), weak[-1]) + 1):
            if not any(k <= x < k + len(w) for x in weak):
                continue
            at = han[k:k + len(w)]
            if at[-1] - at[0] != len(w) - 1 or _written(text, at, w, there):
                continue
            # 和热词一样的那个字，把握是被热词自己拉低的，不算；听成的本来就是个词，要更没把握才换
            low = min((p for (c, p), x in zip(sure[k:k + len(w)], w) if c != x), default=0.0)
            if low > UNSURE:         # 先看不花时间的，查词典放最后：屏幕上一两百个名字，每个都查要几十毫秒
                continue
            like = [heard.same(table.get(text[i], ""), table.get(c, "")) for i, c in zip(at, w)]
            if not all(like) or (sum(like) / len(w) < 0.85 if len(w) > 2 else min(like) < 1.0):
                continue
            tone = [heard.TONE.get(text[i]) == heard.TONE.get(c) for i, c in zip(at, w)]
            if low > UNSURE_FAR and (min(like) < 1.0 or not all(tone)):
                continue
            if low > -1.0 and heard.common_word(text[at[0]:at[-1] + 1]) or _splits(text, at[0], at[-1] + 1, heard.common_word):
                continue
            hits.append((-len(w), -sum(like) / len(w), -sum(tone) / len(w), at, w))
            break
    out, taken = list(text), set()
    for *_, at, w in sorted(hits, key=lambda h: h[:3]):      # 对得上的不止一个：先长的，再音更近的，再声调也对的；还分不出，先教过的、刚聊过的
        if not taken & set(at):
            for i, c in zip(at, w):
                out[i] = c
            taken |= set(at)
    return "".join(out)


def swapped(raw: str, now: str, words: Sequence[str], table: Mapping[str, str]) -> List[Tuple[str, str, Optional[List[str]]]]:
    """识别器原样写的 raw，最后成了 now：里头哪几个名字是改出来的 → [(原来写的, 改成的, 还可能是哪几个)]。标点、大小写、数字写法不算。
    名单里的名字：“还可能是”就是名单里另外几个听着像的。名单里没有、也不是常见词的（“李婧”改成“李静”）：是原来写的那个。
    剩下改了字的平常词：那一格是 None，只有它正好在收信人的名字里才要紧。"""
    import heard
    a, b = ("".join(re.findall(r"\w", s.lower())) for s in (raw, now))
    if not raw or a == b:
        return []
    at, moved = [0] * len(b) + [len(a)], set()
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        for j in range(j1, j2):
            at[j] = min(i2, i1 + j - j1)
        if tag != "equal":
            moved |= set(range(j1, j2))
    out: List[Tuple[str, str, Optional[List[str]]]] = []

    def take(i: int, j: int, name: str, others) -> None:
        was = a[at[i]:at[j]]
        if was != b[i:j] and all(name != n for _, n, _ in out):
            out.append((was, name, others(was)))

    for w in sorted(dict.fromkeys(words), key=len, reverse=True):
        key = "".join(re.findall(r"\w", w.lower()))
        for m in re.finditer(re.escape(key), b) if len(key) > 1 and key in b else ():
            if moved & set(range(*m.span())):
                take(*m.span(), w, lambda _: [v for v in dict.fromkeys(words) if v != w and len(v) == len(w) and _HAN.fullmatch(v)
                                              and all(heard.same(table.get(x, x), table.get(y, y)) for x, y in zip(v, w))])
                moved -= set(range(*m.span()))
    h = asr_homophone.shared()
    for run in _HAN.finditer(b) if moved and h.load() else ():
        i, parts = run.start(), []
        for w, p in cut(run[0], h):      # 人名多半断成一个个单字：挨着的单字（“的、给”这类不算）合成一截
            lone = len(w) == 1 and w not in _LINK
            if lone and parts and parts[-1][1]:
                parts[-1] = (parts[-1][0] + w, True, True)
            else:
                parts.append((w, lone, len(w) > 1 and p < RARE))
        for w, _, rare in parts:
            i, j = i + len(w), i
            if moved & set(range(j, i)):
                take(j, i, w, lambda was: [was] if rare and len(was) == len(w) else [] if rare else None)
    return out
