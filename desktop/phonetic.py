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

from heard import NEAR, SPELL, fold as _fold, same  # noqa: F401 —— 近音怎么算、这个用户的口音，都在那边

_LINE = re.compile(r"^([\u4e00-\u9fff]) ([a-zü]+)[1-5]?$")
_TOKEN = re.compile(r"[\u4e00-\u9fff]|[a-z]+|[0-9]")
_CMD = re.compile(
    r"帮我|帮忙|给我|麻烦|请你?|我想要?|我要|打开|点开|点一下|点个?击?|切换到|切换|切到|切回|换成|换到|回到|找一?下|找到|"
    r"看一下|进入|播放一下|一下|那个|这个|按钮|页面|视频|文件夹|文件|聊天|设置(?=打开)|里面|的|吧|呗|啊|呀|了|把|去")
_PLACE = re.compile(r"[左右上下]边|[左右上下]面|浏览器|标签页?|网页|窗口|屏幕|那一?页|这一?页|里")  # 说位置的词，不是名字
MIN_AVG = 0.85       # 对齐片段的平均得分下限
_table: Optional[Dict[str, str]] = None
_lock = threading.Lock()


def _lexicon_paths() -> List[Path]:
    env = os.environ.get("AV_PINYIN_LEXICON")
    if env is not None:
        return [Path(env)] if env else []
    models = Path(os.environ.get("AV_DATA_DIR") or Path(__file__).resolve().parent.parent) / "models"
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


# ---------------------------------------------------------------- 英文名被听成中文（ja妹奶 = Gemini）
# 中文名和英文名说的是同一个东西：两边都换成英文再比
BRANDS = {
    "谷歌": "google", "油管": "youtube", "哔哩哔哩": "bilibili", "b站": "bilibili", "魔搭": "modelscope", "力扣": "leetcode",
    "推特": "twitter", "脸书": "facebook", "抱脸": "huggingface", "维基百科": "wikipedia", "必应": "bing", "微软": "microsoft",
    "苹果": "apple", "亚马逊": "amazon", "领英": "linkedin", "奈飞": "netflix", "克劳德": "claude", "双子座": "gemini",
}
_BRAND = re.compile("|".join(sorted(BRANDS, key=len, reverse=True)))
_PINYIN_HEAD = (("zh", "J"), ("ch", "J"), ("sh", "S"), ("b", "P"), ("p", "P"), ("m", "M"), ("f", "F"), ("d", "T"), ("t", "T"),
                ("n", "N"), ("l", "L"), ("r", "L"), ("g", "K"), ("k", "K"), ("h", "H"), ("j", "J"), ("q", "J"), ("x", "S"),
                ("z", "S"), ("c", "S"), ("s", "S"), ("w", "W"))


def canon(text: str) -> str:
    """小写，并把“谷歌 / 油管 / B 站”这类中文名换成英文名。"""
    return _BRAND.sub(lambda m: f" {BRANDS[m.group()]} ", str(text or "").lower())


def _word_key(w: str) -> str:
    """英文单词 → 辅音骨架（大致按中文口音能分清的程度归类）：gemini → JMN，google → KKL。"""
    w = re.sub(r"(.)\1", r"\1", w.replace("gg", "k"))
    for pat, rep in ((r"gh(?=t|$)", ""), (r"ph", "F"), (r"tion|sion", "SN"), (r"tch|ch", "J"), (r"dg|g(?=[eiy])|j", "J"),
                     (r"sh|c(?=[eiy])", "S"), (r"ck|qu|[ckqg]", "K"), (r"x", "KS"), (r"[bp]", "P"), (r"[dt]", "T"),
                     (r"[sz]", "S"), (r"[lr]", "L"), (r"m", "M"), (r"n", "N"), (r"f", "F"), (r"[vw]", "W"), (r"h", "H")):
        w = re.sub(pat, rep, w)
    return re.sub(r"[^A-Z]", "", w)


def _han_key(ch: str) -> str:
    """一个汉字 → 声母类 + 前后鼻音：曼 → MN。"""
    py = table().get(ch, "")
    head = next((k for h, k in _PINYIN_HEAD if py.startswith(h)), "")
    return head + ("N" if re.search(r"ng?$", py) else "")


def sound_key(text: str, latin_only: bool = False) -> str:
    out = []
    for t in _TOKEN.findall(canon(text)):
        if "\u4e00" <= t[0] <= "\u9fff":
            if not latin_only:
                out.append(_han_key(t))
        elif t[0].isalpha():
            out.append(_word_key(t))
    return "".join(out)


def cross_score(query: str, name: str) -> float:
    """话里的中文音节听着像不像 name 里的英文名（0..1）：“谷歌ja妹奶” ≈ “Google Gemini”。
    只看 name 的英文部分；至少对上 3 个辅音才算，短的太容易撞车。
    要从某个单词的开头对起：长标题里总能凑出几个辅音（lan-guage modeling 像“谷jam栏”）。"""
    q, words = sound_key(query), [_word_key(t) for t in _TOKEN.findall(canon(name)) if t[0].isascii() and t[0].isalpha()]
    n, starts = "".join(words)[:80], set()
    at = 1
    for w in words:
        starts.add(at)
        at += len(w)
    if not re.search(r"[\u4e00-\u9fff]", canon(query)):
        return 0.0  # 说的本来就是英文名：该按拼写比，只比辅音会让 bilibili “像” library
    if len(q) < 3 or len(n) < 3:
        return 0.0
    prev, best = [0.0] * (len(n) + 1), 0.0
    for a in q:  # 局部对齐：错一个、多一个、少一个各扣一分
        row = [0.0]
        for j, b in enumerate(n, 1):
            hit = 1.0 if a == b else 0.9 if {a, b} == {"N", "L"} else -1.0  # n / l 不分
            diag = prev[j - 1] + hit if prev[j - 1] > 0 or j in starts else 0.0
            row.append(max(0.0, diag, prev[j] - 1.0, row[j - 1] - 1.0))
        best, prev = max(best, max(row)), row
    return best / len(q) if best >= 2.8 else 0.0


def similar(utterance: str, names: Iterable[Tuple[object, str]], limit: int = 3) -> List[Tuple[object, str, float]]:
    """这句话听着像屏幕上的哪几个名字：[(编号, 名字, 得分)]。
    字面已经出现在话里的名字不算（不需要纠错）；得分 = 对上的音节占名字（最多按 6 个音节算）的比例。"""
    if not table():
        return []
    said = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(utterance or "").lower())
    spoken = _CMD.sub(" ", said)
    q = syllables(spoken) if said else []
    if len(q) < 2 or len(q) > 40:
        return []
    names = [(eid, name, re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(name or "").lower())) for eid, name in names]
    exact = {tuple(syllables(c)) for _, _, c in names if len(c) > 1 and c in said}      # “张倩”就写在屏幕上：不说他也许说的是“张谦”
    out, seen = [], set()
    for eid, name, clean in names:
        if clean in said or clean in seen or exact and tuple(syllables(clean)) in exact:
            continue
        seen.add(clean)
        x = 0.0
        if respell(utterance, name) != str(utterance or ""):
            out.append((eid, str(name), 0.95))      # 字母念成了汉字：“爱抚”就是“IF”
            continue
        if re.search(r"[a-z]{3}", clean):
            core = canon(_PLACE.sub(" ", spoken))
            x = cross_score(core, name)
            if x < 0.7 and "google" in core and "google" not in clean:
                x = cross_score(core.replace("google", " "), name)  # “谷歌ja妹奶”：Gemini 的窗口名里没有 Google
        if x >= 0.7:
            out.append((eid, str(name), round(min(0.89, x), 2)))  # 只比了辅音，不能标“几乎完全同音”
            continue
        if not re.search(r"[\u4e00-\u9fff]{2}", clean):
            continue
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
    只在整个名字都对上、并且只有一个名字对得上时才换，否则返回空串（不猜）。那一截本来就原样写着另一个名字的，也不换。"""
    if not table():
        return ""
    text = str(utterance or "")
    toks = [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(text.lower())]
    said = "".join(t for t, _a, _b in toks)
    py = [table().get(t, t) for t, _a, _b in toks]
    found = {}
    names = ["".join(_TOKEN.findall(str(n or "").lower())) for n in names]
    there = [c for c in names if len(c) > 1 and c in said]
    for clean in names:
        if not 2 <= len(clean) <= 12 or not re.fullmatch(r"[\u4e00-\u9fff]+", clean) or clean in said:
            continue
        n = syllables(clean)
        for i in range(len(py) - len(n) + 1):
            if py[i:i + len(n)] == n and not any(c in "".join(t for t, _a, _b in toks[i:i + len(n)]) and c not in clean for c in there):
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
_VERB = re.compile(r"不是|我说的?是|是(?!否)|帮我|帮忙|给我|麻烦|请你?|我想要?|我要|打开|点开|点一下|点个?击?|播放|切换到|切换|切到|切回|换成|换到|回到|找一?下|找到|"
                   r"看一下|进入|一下|那个|这个|里面|的|吧|呗|啊|呀|了|把|去")


# 不算名字的字：“下载这份报告”的“这份”，“导出成 / 导出为”，“自动更新关掉”的“关掉”（按钮上写的是“自动更新开关”）
_LOOSE = re.compile(r"[这那]一?[份篇张本封项款条首部]|(?<=导出|另存|保存|输出|转换)[成为到]|(?<=.{2})关(?:掉|上|了)")


def related(utterance: str, name: str) -> bool:
    """要点的名字跟用户的话有没有关系（字面或读音有一段对得上）。"""
    q, n = syllables(utterance), syllables(name)
    return bool(n) and align(q, n)[0] >= min(2, len(n))


def _latin(t: str) -> bool:
    return t.isascii() and t.isalpha()


def respell(utterance: str, name: str) -> str:
    """名字里有字母缩写、用户的话里对应的是几个读音一样的汉字：换回字母（“青茶山爱抚”对着“青茶山IF” → “青茶山if”）。
    只在缩写前面紧挨着的两个字也对得上时才换，免得把别处的字换掉。"""
    said, t = str(utterance or ""), table()
    for m in re.finditer(r"([\u4e00-\u9fff]{2})\s*([A-Za-z]{2,4})(?![A-Za-z])", str(name or "")):
        sound = " ".join(f"(?:{SPELL[c]})" for c in m[2].lower())
        for at in range(len(said) - 2):
            if all("\u4e00" <= c <= "\u9fff" and same(t.get(c, c), t.get(d, d)) for c, d in zip(said[at:at + 2], m[1])):
                tail = re.match(r"[\u4e00-\u9fff]*", said[at + 2:])[0]
                hit = re.match(sound + r"(?= |$)", " ".join(t.get(c, c) for c in tail))
                if hit:
                    return said[:at + 2] + m[2].lower() + said[at + 2 + len(hit[0].split()):]
    return said


def near_miss(utterance: str, name: str) -> bool:
    """要点的名字跟用户说的是不是“只差一个关键字的另一个东西”（雪季度报表 / 冬季度报表，第2集 / 第3集）。
    同音、近音不算差异（那是听写错字）；一方完整包含另一方也不算（简称、多余的语气词）；完全不沾边返回 False
    （比如为了找目标先点“文件”菜单，或“第一个视频”这种描述性说法）。"""
    def toks(s: str) -> List[str]:
        t = table()
        return [t.get(c, c) for c in raw(s)]

    def raw(s: str) -> List[str]:
        return _TOKEN.findall(_ORDINAL.sub(lambda m: _NUM[m.group()], s))

    utterance = respell(utterance, name)
    same_thing = lambda s: re.sub(r"删(?:掉|了)", "删除", re.sub(r"柱状图|条形图", "柱形图", re.sub(r"圆饼图|扇形图", "饼图", re.sub(r"曲线图", "折线图", str(s or "")))))      # 叫法不同，是一样东西
    utterance, name = same_thing(utterance), same_thing(name)
    utterance, name = _LOOSE.sub("", utterance), _LOOSE.sub("", re.sub(r"(?<=.{2})(?:的?开关|按钮)$", "", name.strip()))
    n, n_raw = toks(str(name or "").lower())[:40], raw(str(name or "").lower())[:40]
    if len(n) < 3:
        return False
    bare = lambda s: re.sub(r"[入到进的了\W_]", "", str(s or "").lower())
    if len(bare(name)) >= 3 and bare(name) in bare(utterance):
        return False      # “加购物车”就是“加入购物车”，“收藏的夹子”就是“收藏夹子”：只差个虚字
    core = bare(re.sub(r"^(?:我|要|想|帮我|给我|就|看看?|看一?下|瞧瞧|进|那个|这个)+(?:讲|教|做|说|关于|叫|有|拍)?|(?:那个|这个|吧|啊|呀)+[。.!！]*$", "", str(utterance or "").strip().lower()))
    if len(core) >= 3 and core in bare(name):
        return False      # “看看洗洁精”说的就是“雕牌超效洗洁精”
    about = re.search(r"(?:讲|教|关于|介绍|说|写着|叫)(.{2,12}?)的?(?:那|这)(?:一)?[个条篇集张份]", str(utterance or "").lower())
    if about and bare(about[1]) and bare(about[1]) in bare(name):
        return False      # “讲装修的那个视频”就是“小户型装修避坑”：他在说内容，不是在念名字
    suspicious = False
    for seg in re.split(r"[\s，,。.！!？?；;：:、“”\"]+", _VERB.sub(" ", str(utterance or "").lower())):
        seg = re.sub(r"(?:弹窗|窗口|按钮|图标|链接|选项)$", "", seg)      # 说的是它是什么样的东西，不是名字
        q, q_raw = toks(seg), raw(seg)
        if len(q) < 3:
            continue
        short = min(len(q), len(n))
        if align(q, n)[0] >= short:
            return False  # 有一段完整对上了
        for off in range(-(len(n) - 3), len(q) - 2):
            at = range(max(0, off), min(len(q), off + len(n)))
            pairs = [(q_raw[i], n_raw[i - off]) for i in at]
            hits = [bool(same(q[i], n[i - off])) for i in at]
            if len(hits) == 3 < len(n) and not (pairs[-1][0].isdigit() and pairs[-1][1].isdigit()) and not hits[-1] and hits[0] and hits[1] and off <= 0:
                continue   # “预定两（点呢）”碰上“预定会议”：只有动词一样，后面说的是时间，不是在叫一个相近的名字
            if all(ok or _latin(a) != _latin(b) for (a, b), ok in zip(pairs, hits)) and hits.count(False) and len(hits) >= 3 and sum(hits) >= 2:
                continue   # 对不上的都是一边英文一边中文：英文名被听成了汉字（“排查拉 doc”＝“排查 Nano Dock”），不是另一个东西
            if len(hits) < 3 or len(hits) < short - 1:
                continue
            if len(hits) >= 6 and hits.count(False) == 1 and not hits[-1] and not q[-1].isdigit() and len(n) + off - len(q) >= 3:
                continue   # 只有最后一个字不同、名字后面还有一长串：“人民大会堂吃饭（的视频）”说的就是“人民大会堂吃一顿多少钱”
            if sum(hits) / len(hits) >= 0.6:
                suspicious = True
    return suspicious
