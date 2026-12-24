"""词典：按行业打开的词包、一次加一批自己的词（纯标准库，离线）。

- PACKS：办公、教学、编程……默认都不开。每个词都考过：不加就听错，加了能听对，又不害别的话（scripts/words_eval.py）。
- take：粘贴或选一个文本文件，一行一个词，也可以写“听成的=正确的”。没收的每一行都说得出为什么。

加进来的存在配置的 hotwords 里，和自己学到的是同一份。
"""
from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional, Tuple

import heard

PACKS: Dict[str, Tuple[str, str]] = {}      # 见文件末尾


def words(packs: object) -> Tuple[str, ...]:
    """打开了哪几个词包 → 里面的词。"""
    on = packs if isinstance(packs, (list, tuple)) else ()
    return tuple(dict.fromkeys(w for p in PACKS if p in on for w in PACKS[p][1].split("、")))


_ANY = frozenset(("open", "web-search", "type-text", "replace-text", "press"))      # “打开某某”“输入某某”：后面可以是任何词，不算固定的


def command(text: str) -> bool:
    """整句就是一条固定的口令（“下一页”“换一首”）：听到的就是它，词包不许改。"""
    from desktop import everyday, instant, media
    low = re.sub(r"[\s。.!！?？,，]+$", "", str(text or "")).lower()
    if not low or len(low) > 30:
        return False
    if media.seek_intent(low) is not None or any(m.pattern.fullmatch(low) for m in everyday.MOVES):
        return True
    hits = [instant.InstantRouter().route(low, process_name=p) for p in ("", "chrome.exe", "winword.exe")]
    return any(h is not None and h.label not in _ANY for h in hits)


def listed() -> List[Dict[str, object]]:
    """给设置页看的：有哪几个词包、举几个例子、一共多少词。"""
    return [{"id": k, "name": name, "eg": "、".join(ws.split("、")[:3]), "n": ws.count("、") + 1} for k, (name, ws) in PACKS.items()]


# ================================================================ 一次加一批

_HAN = "\u4e00-\u9fff"
OFTEN = -10.82                 # 词频比这高的（结巴词频 1200 以上）是平常的词，识别器本来就听得准
_JUNK = re.compile(r"^[\s\ufeff]*(?:[-*•·]\s+|\d{1,4}\s*[.、)）]\s*)?")


def take(text: str, book: Optional[Mapping[str, str]] = None, limit: int = heard.MAX_KEEP) -> Dict[str, object]:
    """一行一个词，或“听成的=正确的” → {words: 合好的一份, added: 收了的, skipped: [{line, why}], notes: [{line, why}]}。原来就有的不动。"""
    from memory import SECRET
    out = dict(book or {})
    added: List[str] = []
    skipped: List[Dict[str, str]] = []
    notes: List[Dict[str, str]] = []
    for raw in str(text or "").splitlines():
        line = _JUNK.sub("", raw).strip().strip("「」“”\"',，;；。")
        if not line:
            continue
        no = lambda why: skipped.append({"line": line[:40], "why": why})      # noqa: E731,B023
        cells = [c.strip().strip("「」“”\"") for c in re.split(r"\s*(?:=>|->|→|=|＝|\t)\s*", line)]
        wrong, word = (cells[0], cells[1]) if len(cells) == 2 else ("", cells[0])
        if len(cells) > 2 or not all(cells):
            no("看不懂：一行只写一个词，或者“听成的=正确的”")
        elif SECRET.search(line):
            no("像是密码、证件或号码，不存")
        elif re.search(r"[。！？!?；;，,、]", word + wrong) or len(heard.plain(word)) > heard.MAX_WORD or len(heard.plain(wrong)) > heard.MAX_WORD or len(word) > 60 or len(re.findall(f"[{_HAN}]", word)) > 12:
            no("太长了，像一句话。一行只写一个词")
        elif not re.search(rf"[{_HAN}A-Za-z]", word):
            no("没有汉字也没有字母，帮不上忙")
        elif len(heard.plain(word)) < 2:
            no("只有一个字，太容易把别的话改错")
        elif not wrong and word in out.values():
            no("已经有了")
        elif not wrong and _everyday(word):
            no("平常就会说的词，本来就听得懂，不用加")
        elif word not in out.values() and len(out) >= limit or wrong and wrong not in out and len(out) >= limit:
            no(f"满了，最多记 {limit} 个")
        else:
            keep = bool(wrong) and heard.plain(wrong) != heard.plain(word)
            if keep and (len(heard.plain(wrong)) < 2 or heard.common_word(wrong)):
                keep = False
                notes.append({"line": line[:40], "why": f"「{wrong}」平常也会说，不改写它，只记住了「{word}」"})
                if word in out.values():
                    continue
            elif keep and out.get(wrong) == word:
                no("已经有了")
                continue
            out[wrong if keep else word] = word
            added.append(f"{wrong}={word}" if keep else word)
    return {"words": out, "added": added, "skipped": skipped, "notes": notes}


def _everyday(word: str) -> bool:
    import asr_homophone
    import asr_names
    if word.isascii():
        return " " not in word and word.islower() and len(word) > 2 and bool(asr_names._lexicon()) and asr_names.is_word(word)
    h = asr_homophone.shared()
    return h.load() and bool(h.key(word)) and any(w == word and p > OFTEN for w, p in h._lookup(h.key(word)))


# ================================================================ 词包

PACKS.update({
    "office": ("办公", "幻灯片母版、页眉页脚、个税汇算、调休、泛微、OKR、SUMIF、COUNTIF、SAP、结项"),
    "teaching": ("教学", "人教版、外研版、译林版、北师大版、苏教版、项目式学习、希沃白板、菁优网、雨课堂、新授、PEP、CELTA、worksheet、flashcard、pair work、GMAT"),
    "programming": ("编程", "全栈、负载均衡、线程池、乐观锁、幂等、单调栈、线段树、前缀和、内存泄漏、栈溢出、同步锁、位运算、Spring Boot、MyBatis、Emacs、JSON、GraphQL、Zustand、Helm、MinIO、git pull、Seaborn"),
    "video": ("拍视频、做直播", "关键帧、调色、花字、投流、收音麦、码率、帧率、原声、B-roll"),
    "medical": ("看病吃药", "氯雷他定、蒙脱石散、奥司他韦、头孢克肟、左氧氟沙星、二甲双胍、阿托伐他汀、雷贝拉唑、司美格鲁肽、替尔泊肽、孟鲁司特钠、西替利嗪、氨溴索、胃镜、肠镜、甲功五项、心肌酶、半月板、荨麻疹、合胞病毒、子宫肌瘤、磨玻璃结节、飞蚊症"),
    "money": ("理财炒股", "沪深三百、除权除息、量比、复利、中芯国际"),
})
