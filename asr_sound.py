"""英文名字按发音纠正（纯标准库）：“启动 clock code”→ Claude Code，“打开 Jupiter”→ Jupyter。

拼写差得远、读起来却差不多的，靠字母比对（asr_names.fix_names）找不回来。这里把听到的词和名单里的名字都变成音标再比。
听到的往往是真单词，所以改得很保守：只在“打开 / 用 / 切到 …”后面、发音几乎一样、而且明显最像某一个名字时才改；
屏幕上真有这个词、或者是“low code”这类常见说法，一律不动。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
SAME, RARE, PAIR = 0.90, 0.80, 0.80   # 至少多像：听到的是真单词 / 不是单词 / 两三个词连起来
MARGIN = 0.07                          # 比第二像的名字至少多这么多
# 词典里没有的名字，用读音相同的普通单词拼出来
_SPELT = {k.strip(): v.strip().split() for k, v in (x.split("=") for x in """
gmail=gee mail; figma=fig ma; onedrive=one drive; mysql=my sequel; iphone=eye phone; ipad=eye pad; macbook=mac book; linkedin=linked in;
jira=jeer ah; canva=can va; autocad=auto cad; solidworks=solid works; suno=sue no; wordpress=word press; paypal=pay pal;
powershell=power shell; tensorflow=tensor flow; kafka=calf ka; redis=red iss; quora=core a; deepl=deep ell; dify=diff eye
""".replace("\n", " ").split(";"))}
_LEAVE = {"low code", "no code", "source code", "light code", "red hat", "open source", "text box", "drop box", "play list", "web page",
          "open data", "open mode", "class code", "cloud file", "cloud files", "cloud folder", "cloud mode", "print list", "data line", "word count"}
_WORDS = re.compile(r"[A-Za-z]+(?:[ -][A-Za-z]+)*")
_SLOT = re.compile(r"(?:打开|启动|开启|切到|切换到|切回|回到|试试|试一下|用|使用|看|看看|去|登录|登陆|下载|安装|卸载|关掉|关闭|发布到|部署到|上传到|问|问问|问一下|在|搜一下|搜索)\s*$")
_AFTER = re.compile(r"\s*(?:$|[。，,.!！?？]|的|里|上|写|做|跑|画|生成|搜|查|看|那|这|吧|和|教程|文档|网页|网站|窗口|页面)")
_PHONE = {"A": "ei", "I": "ai", "O": "ou", "W": "au", "Y": "oi", "ɾ": "t", "T": "t", "ᵊ": "ə", "ɚ": "əɹ", "ɜ": "ə", "ɐ": "ə", "ʌ": "ə", "ᵻ": "ɪ"}
_VOWEL = frozenset("aeiouɑɔɛɪʊəæ") | {"ei", "ai", "ou", "au", "oi"}
_NEAR = [frozenset(p) for p in ("pb", "td", "kɡ", "fv", "sz", "sʃ", "zʒ", "ʃʒ", "ʧʤ", "ʧʃ", "ʤʒ", "θs", "θf", "θt", "ðd", "ðz", "mn", "nŋ", "lɹ", "wv", "ln")]
_LIGHT = frozenset("əhɹtd")   # 容易被吞掉的音，多一个少一个扣得少
_LETTERS = [(a, b.split()) for a, b in (x.split(":") for x in (
    "tion:ʃ ə n|igh:ai|sch:s k|ch:ʧ|sh:ʃ|th:θ|ph:f|ck:k|qu:k w|ng:ŋ|ee:i|ea:i|oo:u|ou:au|ow:ou|ai:ei|ay:ei|oa:ou|er:ə ɹ|"
    "a:æ|b:b|c:k|d:d|e:ɛ|f:f|g:ɡ|h:h|i:ɪ|j:ʤ|k:k|l:l|m:m|n:n|o:ou|p:p|q:k|r:ɹ|s:s|t:t|u:u|v:v|w:w|x:k s|y:i|z:z").split("|"))]


@lru_cache(maxsize=1)
def _lexicon() -> bytes:
    data = b""
    for p in [*sorted((ROOT / "models").glob("*/lexicon-us-en.txt"))[:1], ROOT / "assets" / "lexicon-names.txt"]:
        try:
            data += b"\n" + p.read_bytes().replace(b"\r", b"")
        except OSError:
            continue
    return data


_seen: Dict[str, bytes] = {}   # 查过的词 → 音标原文（空 = 词典里没有）


def _look_up(words: Iterable[str]) -> None:
    """一次扫完词典把要用的词都找出来：几百个词逐个找要一秒多，一起找不到 0.1 秒。"""
    want = {w.lower().encode() for w in words} - {w.encode() for w in _seen}
    _seen.update((w.decode(), b"") for w in want)
    for line in _lexicon().split(b"\n"):
        w, _, p = line.partition(b" ")
        if w in want and p:
            _seen[w.decode()] = p


@lru_cache(maxsize=512)
def sounds(word: str) -> Tuple[Tuple[str, ...], bool]:
    """→ (音标, 是不是词典里的词)。词典里没有时按拼写规则粗略地读。"""
    w = word.lower()
    if w not in _seen:
        lex = _lexicon()
        i = lex.find(b"\n" + w.encode() + b" ")
        _seen[w] = lex[i + len(w) + 2:lex.find(b"\n", i + 1)] if i >= 0 else b""
    if _seen[w]:
        return tuple(_PHONE.get(c, c) for c in _seen[w].decode("utf-8", "ignore").split() if c not in "ˈˌː"), True
    out: List[str] = []
    while w:
        a, b = next(((a, b) for a, b in _LETTERS if w.startswith(a)), (w[0], []))
        out += [x for x in b if not out or x != out[-1]]
        w = w[len(a):]
    return tuple(out), False


def _phrase(words: Iterable[str]) -> Tuple[str, ...]:
    return tuple(x for w in words for part in _SPELT.get(w.lower(), [w]) for x in sounds(part)[0])


def _swap(a: str, b: str) -> float:
    if a == b:
        return 0.0
    if a in _VOWEL and b in _VOWEL:
        return 0.25 if "ə" in (a, b) else 0.35
    if (a in _VOWEL) != (b in _VOWEL):
        return 1.2
    return 0.4 if frozenset((a, b)) in _NEAR else 1.0


def alike(x: Tuple[str, ...], y: Tuple[str, ...]) -> float:
    """两串音标有多像（1 = 一样）。"""
    if not x or not y:
        return 0.0
    gap = [0.5 if b in _LIGHT else 0.8 for b in y]
    row = [0.0]
    for g in gap:
        row.append(row[-1] + g)
    for a in x:
        ga = 0.5 if a in _LIGHT else 0.8
        new = [row[0] + ga]
        for j, b in enumerate(y):
            new.append(min(row[j] + _swap(a, b), row[j + 1] + ga, new[j] + gap[j]))
        row = new
    return 1 - row[-1] / max(len(x), len(y))


_table: Dict[Tuple[str, ...], Dict[str, Tuple[str, ...]]] = {}


def _names(names: Tuple[str, ...]) -> Dict[str, Tuple[str, ...]]:
    if names not in _table:
        _table.clear()
        got = {}
        _look_up(p for n in names if n.isascii() for w in re.findall(r"[A-Za-z]+", n) for p in _SPELT.get(w.lower(), [w]))
        for n in names:
            words = re.findall(r"[A-Za-z]+", n)
            if n.isascii() and all(len(w) > 2 or len(words) > 1 for w in words) and not n.isupper():
                p = _phrase(words)
                if len(p) >= 4:
                    got[n] = p
        _table[names] = got
    return _table[names]


def _best(words: List[str], names: Dict[str, Tuple[str, ...]], need: float, long: int) -> Optional[str]:
    p = _phrase(words)
    # 首尾的音也得对得上：“hash table”不是 Airtable，“unit test”不是 Unity
    scored = sorted(((alike(p, q), n) for n, q in names.items() if len(q) >= long and abs(len(p) - len(q)) <= 3
                     and _swap(p[0], q[0]) <= 0.4 and _swap(p[-1], q[-1]) <= 0.4), reverse=True) if p else []
    if not scored or scored[0][0] < need or (len(scored) > 1 and scored[0][0] - scored[1][0] < MARGIN):
        return None
    name = scored[0][1]
    parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)
    if len(words) > 1 and len(parts) == len(words) and any(alike(_phrase([a]), _phrase([b])) < 0.6 for a, b in zip(words, parts)):
        return None     # “new code”跟 LeetCode 只有后一半像
    return name


def fix(text: str, names: Iterable[str], leave: Iterable[str] = ()) -> str:
    """把发音几乎一样的词改成名单里的名字。leave：屏幕上确实有的、用户登记过的词，不动。"""
    if not text or not re.search(r"[\u4e00-\u9fff]", text) or not _lexicon():
        return text
    names = tuple(names)
    known = {n.lower() for n in names} | {w.lower() for n in leave for w in re.findall(r"[A-Za-z]+", str(n))}
    out, pos = [], 0
    for m in _WORDS.finditer(text):
        if not _SLOT.search(text[:m.start()]):
            continue
        words = re.split(r"[ -]", m.group())
        if m.group().lower() in known | _LEAVE or any(len(w) < 2 for w in words) or len(words) > 3:
            continue
        table = _names(names)
        if len(words) > 1:
            if all(w.lower() in known for w in words):
                continue
            hit = _best(words, table, PAIR, 6)
        elif words[0].lower() in known or len(words[0]) < 4 or not _AFTER.match(text[m.end():]):
            continue
        else:
            hit = _best(words, table, SAME if sounds(words[0])[1] else RARE, 4)
        if hit:
            out += [text[pos:m.start()], hit]
            pos = m.end()
    return "".join(out) + text[pos:]
