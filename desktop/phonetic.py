"""按读音匹配：把语音识别听错的同音 / 近音字对上屏幕上真实存在的名字（纯标准库，离线，毫秒级）。

识别结果 “点一下贝苏” 字面上和按钮 “倍速” 毫无关系，读音却完全一样。这里用 TTS 模型自带的 lexicon.txt
（“倍 bei4” 这种单字读音行）做音节比较，前后鼻音、平翘舌、n/l 混淆算近音。找不到词典时所有函数安静地返回空，
不影响其他流程。词典位置：AV_PINYIN_LEXICON，或项目 models/ 下第一个含单字拼音的 lexicon。
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

_LINE = re.compile(r"^([\u4e00-\u9fff]) ([a-zü]+)[1-5]?$")
_TOKEN = re.compile(r"[\u4e00-\u9fff]|[a-z]+|[0-9]")
_CMD = re.compile(
    r"帮我|帮忙|给我|麻烦|请你?|我想要?|我要|打开|点开|点一下|点个?击?|切换到|切换|切到|切回|换成|换到|回到|找一?下|找到|"
    r"看一下|进入|播放一下|一下|那个|这个|按钮|页面|视频|文件夹|文件|聊天|设置(?=打开)|里面|的|吧|呗|啊|呀|了|把|去")
NEAR = 0.8           # 近音音节的得分（完全同音为 1）
MIN_AVG = 0.85       # 对齐片段的平均得分下限
_table: Optional[Dict[str, str]] = None
_lock = threading.Lock()


def _lexicon_paths() -> List[Path]:
    env = os.environ.get("AV_PINYIN_LEXICON")
    if env is not None:
        return [Path(env)] if env else []
    models = Path(__file__).resolve().parent.parent / "models"
    try:
        return sorted(models.glob("*/lexicon.txt"))
    except OSError:
        return []


def table() -> Dict[str, str]:
    """单字 → 无声调拼音（首次使用时加载一次，约几十毫秒）。"""
    global _table
    if _table is None:
        with _lock:
            if _table is None:
                found: Dict[str, str] = {}
                for p in _lexicon_paths():
                    try:
                        with open(p, encoding="utf-8") as f:
                            for line in f:
                                m = _LINE.match(line.rstrip())
                                if m:
                                    found.setdefault(m.group(1), m.group(2))
                    except (OSError, UnicodeDecodeError):
                        continue
                    if len(found) > 1000:
                        break
                _table = found
    return _table


def syllables(text: str) -> List[str]:
    """汉字 → 拼音音节，英文单词 / 数字原样保留（小写），标点忽略。"""
    t = table()
    return [t.get(c, c) for c in _TOKEN.findall(str(text or "").lower())]


def _fold(s: str) -> str:
    """折叠常见混淆：平翘舌 zh/z ch/c sh/s，n/l 声母，前后鼻音。"""
    s = re.sub(r"^([zcs])h", r"\1", s)
    s = re.sub(r"^n", "l", s)
    return re.sub(r"([aei])ng$", r"\1n", s)


def same(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if a and b and _fold(a) == _fold(b):
        return NEAR
    return 0.0


def align(q: Sequence[str], n: Sequence[str]) -> Tuple[int, float]:
    """最长的连续近音片段 → (长度, 总分)。"""
    best = (0, 0.0)
    for i in range(len(q)):
        for j in range(len(n)):
            k, total = 0, 0.0
            while i + k < len(q) and j + k < len(n):
                s = same(q[i + k], n[j + k])
                if not s:
                    break
                total += s
                k += 1
            if k > best[0] or (k == best[0] and total > best[1]):
                best = (k, total)
    return best


def score(query: str, name: str) -> float:
    """query 的音节有多大比例能在 name 里连续对上（0..1）。片段短于 2 个音节或平均音近度不够时为 0。"""
    q, n = syllables(query), syllables(name)
    if len(q) < 2 or len(n) < 2 or not table():
        return 0.0
    k, total = align(q, n[:40])
    return total / len(q) if k >= 2 and total / k >= MIN_AVG else 0.0


def similar(utterance: str, names: Iterable[Tuple[int, str]], limit: int = 3) -> List[Tuple[int, str, float]]:
    """这句话听着像屏幕上的哪几个名字：[(编号, 名字, 得分)]。
    字面已经出现在话里的名字不算（不需要纠错）；得分 = 对上的音节占名字（最多按 6 个音节算）的比例。"""
    if not table():
        return []
    said = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(utterance or "").lower())
    q = syllables(_CMD.sub(" ", said)) if said else []
    if len(q) < 2 or len(q) > 40:
        return []
    out, seen = [], set()
    for eid, name in names:
        clean = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(name or "").lower())
        if not re.search(r"[\u4e00-\u9fff]{2}", clean) or clean in said or clean in seen:
            continue
        seen.add(clean)
        n = syllables(name)[:24]
        k, total = align(q, n)
        if k < 2 or total / k < MIN_AVG:
            continue
        cover = total / min(6, len(n))
        if cover >= 0.5 or k >= 4:
            out.append((eid, str(name), round(min(1.0, cover), 2)))
    out.sort(key=lambda x: -x[2])
    return out[:limit]


def restore(utterance: str, names: Iterable[str]) -> str:
    """把话里和某个名字逐字同音的片段换成那个名字：“点下在” + “下载” → “点下载”。
    只在整个名字都对上、并且只有一个名字对得上时才换，否则返回空串（不猜）。"""
    if not table():
        return ""
    text = str(utterance or "")
    toks = [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(text.lower())]
    said = "".join(t for t, _a, _b in toks)
    py = [table().get(t, t) for t, _a, _b in toks]
    found = {}
    for name in names:
        clean = "".join(_TOKEN.findall(str(name or "").lower()))
        if not 2 <= len(clean) <= 12 or not re.fullmatch(r"[\u4e00-\u9fff]+", clean) or clean in said:
            continue
        n = syllables(clean)
        for i in range(len(py) - len(n) + 1):
            if py[i:i + len(n)] == n:
                found[clean] = (toks[i][1], toks[i + len(n) - 1][2])
                break
    # 长名字包含短名字（“弹幕设置” ⊃ “弹幕”）时只看最长的
    best = [c for c in found if not any(c != o and c in o for o in found)]
    if len(best) != 1:
        return ""
    a, b = found[best[0]]
    return text[:a] + best[0] + text[b:]


_NUM = {"一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
_ORDINAL = re.compile(r"(?<=第)[一二两三四五六七八九]|[一二两三四五六七八九](?=[集章页部季期课节号])")  # 名字里的“九”（洛九川）不是编号
_VERB = re.compile(r"帮我|帮忙|给我|麻烦|请你?|我想要?|我要|打开|点开|点一下|点个?击?|播放|切换到|切换|切到|切回|换成|换到|回到|找一?下|找到|"
                   r"看一下|进入|一下|那个|这个|里面|的|吧|呗|啊|呀|了|把|去")


def related(utterance: str, name: str) -> bool:
    """要点的名字跟用户的话有没有关系（字面或读音有一段对得上）。"""
    q, n = syllables(utterance), syllables(name)
    return bool(n) and align(q, n)[0] >= min(2, len(n))


def near_miss(utterance: str, name: str) -> bool:
    """要点的名字跟用户说的是不是“只差一个关键字的另一个东西”（雪季度报表 / 冬季度报表，第2集 / 第3集）。
    同音、近音不算差异（那是听写错字）；一方完整包含另一方也不算（简称、多余的语气词）；完全不沾边返回 False
    （比如为了找目标先点“文件”菜单，或“第一个视频”这种描述性说法）。"""
    def toks(s: str) -> List[str]:
        t = table()
        return [t.get(c, c) for c in _TOKEN.findall(_ORDINAL.sub(lambda m: _NUM[m.group()], s))]

    n = toks(str(name or "").lower())[:40]
    if len(n) < 3:
        return False
    suspicious = False
    for seg in re.split(r"[\s，,。.！!？?；;：:、“”\"]+", _VERB.sub(" ", str(utterance or "").lower())):
        q = toks(seg)
        if len(q) < 3:
            continue
        short = min(len(q), len(n))
        if align(q, n)[0] >= short:
            return False  # 有一段完整对上了
        for off in range(-(len(n) - 3), len(q) - 2):
            hits = [bool(same(q[i], n[i - off])) for i in range(max(0, off), min(len(q), off + len(n)))]
            if len(hits) < 3 or len(hits) < short - 1:
                continue
            if sum(hits) / len(hits) >= 0.6:
                suspicious = True
    return suspicious
