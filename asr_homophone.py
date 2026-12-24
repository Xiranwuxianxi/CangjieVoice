"""同音字纠正（纯标准库，离线，约 1 毫秒一句）：读音对、字选错的词改回来，如“吃妹王两”→“魑魅魍魉”、“质朴轻言”→“智谱清言”。

做法：把识别结果当成一串拼音重新断句。每一段既可以保留原字，也可以换成词典里读音完全相同的词；换字要付“代价”，
只有换完后整句明显更通顺（词频得分高出代价）才换。读音不同的字绝不会动，所以不会把“夏季”改成“冬季”。

词典来自语音合成模型自带的文件：dict/jieba.dict.utf8（词频）和 lexicon.txt（拼音）。首次使用时整理成一个有序文件
models/homophone.tsv（约 9 MB），之后直接读。没有词典时所有函数原样返回。
"""
from __future__ import annotations

import math
import re
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import where

MODELS = where.MODELS
CACHE = "homophone.tsv"
VERSION = b"#1\n"
MAX_LEN = 8
_HAN = re.compile(r"[\u4e00-\u9fff]+")
_TOTAL = 6.0e7                         # jieba 词频总和
COST = {2: 13.0, 3: 10.0}              # 换一个词的代价；字数越少同音词越多，要求越严（5500 句正常中文里误伤 2 句）
COST_LONG = 8.0
NAME_BONUS = 4.0                       # 换成名单里的名字，代价可以低一些
NAME_LOGP = math.log(3000 / _TOTAL)    # 名单 / 屏幕上的名字当作常用词看待
NEAR_COST = 2.0                         # 不是完全同音、只是口音上容易混（平翘舌、前后鼻音、n/l）：代价再高一些，只对名单里三个字以上的名字开放
UNKNOWN = math.log(0.3 / _TOTAL)


def fold(key: str) -> str:
    """折叠口音里常见的混淆：zh/z ch/c sh/s，n/l 声母，前后鼻音。"""
    return " ".join(re.sub(r"([aei])ng$", r"\1n", re.sub(r"^n", "l", re.sub(r"^([zcs])h", r"\1", p))) for p in key.split(" "))


class Homophones:
    def __init__(self, models: Path = MODELS):
        self.models = Path(models)
        self._blob: Optional[bytes] = None
        self._py: Dict[str, str] = {}
        self._lock = threading.Lock()
        self._names: Dict[str, List[str]] = {}
        self._keep: frozenset = frozenset()
        self._raw: tuple = ()

    # ------------------------------------------------ 词典
    def _sources(self) -> Tuple[Optional[Path], Optional[Path]]:
        words = next(iter(sorted(self.models.glob("*/dict/jieba.dict.utf8"))), None)
        if words is None and self.models == Path(MODELS) and where.zh_words().is_file():
            words = where.zh_words()      # 默认的语音合成模型包里没有词频表：用程序自带的
        lex = [p for p in sorted(self.models.glob("*/lexicon.txt"))]
        return words, (lex[0] if lex else None)

    @staticmethod
    def _read_lexicon(path: Path, single: bool = False) -> Dict[str, str]:
        """single：只要单字的读音。整本读进来再丢掉，会白占二十兆。"""
        out: Dict[str, str] = {}
        with open(path, encoding="utf-8") as f:
            for ln in f:
                if single and ln[1:2] != " ":
                    continue
                w, *py = ln.split() or [""]
                if py and _HAN.fullmatch(w) and len(py) == len(w):
                    out.setdefault(w, " ".join(re.sub(r"\d", "", p) for p in py))
        return out

    def load(self) -> bool:
        if self._blob is not None:
            return bool(self._blob)
        with self._lock:
            if self._blob is not None:
                return bool(self._blob)
            try:
                blob = self._load()
            except (OSError, ValueError, UnicodeDecodeError) as e:
                print(f"同音纠正不可用：{e}", flush=True)
                blob = b""
            self._blob = blob
        return bool(blob)

    def _load(self) -> bytes:
        words, lex = self._sources()
        if not words or not lex:
            return b""
        cache = self.models / CACHE
        if cache.is_file() and cache.stat().st_mtime >= max(words.stat().st_mtime, lex.stat().st_mtime):
            blob = cache.read_bytes()
            if blob.startswith(VERSION):
                self._py = self._read_lexicon(lex, single=True)
                return blob[len(VERSION) - 1:]
        pron = self._read_lexicon(lex)
        self._py = {w: p for w, p in pron.items() if len(w) == 1}
        rows = set()
        with open(words, encoding="utf-8") as f:
            for ln in f:
                w, n, *_ = ln.split(" ")
                if len(w) > MAX_LEN or not _HAN.fullmatch(w):
                    continue
                plain = self.key(w)
                if plain:
                    rows.add((plain, w, int(n)))
                if w in pron and pron[w] != plain:  # 多音字：两种读法都登记
                    rows.add((pron[w], w, int(n)))
        body = b"\n".join(sorted(f"{k}\t{w}\t{n}".encode() for k, w, n in rows))
        blob = VERSION + body + b"\n"
        tmp = cache.with_suffix(".tmp")
        try:
            tmp.write_bytes(blob)
            tmp.replace(cache)
        except OSError:  # 模型目录只读也能用，只是每次启动都要重新整理
            pass
        return blob[len(VERSION) - 1:]

    def key(self, s: str) -> str:
        py = [self._py.get(c, "") for c in s]
        return " ".join(py) if all(py) else ""

    def _lookup(self, key: str) -> List[Tuple[str, float]]:
        """有序文件里二分查找这个读音的全部词。"""
        blob, want = self._blob, key.encode() + b"\t"
        lo, hi = 0, len(blob) - 1  # blob 以换行开头：每行形如 \nkey\tword\tn
        while lo < hi:
            mid = (lo + hi) // 2
            start = blob.rfind(b"\n", 0, mid + 1)
            end = blob.find(b"\n", start + 1)
            if end < 0:
                hi = start
                continue
            if blob[start + 1:end] < want:
                lo = end
            else:
                hi = start
        out, at = [], lo
        while True:
            end = blob.find(b"\n", at + 1)
            line = blob[at + 1:end]
            if end < 0 or not line.startswith(want):
                break
            _, w, n = line.decode().split("\t")
            out.append((w, math.log(max(1, int(n)) / _TOTAL)))
            at = end
        return out

    # ------------------------------------------------ 名字
    def twin(self) -> "Homophones":
        """同一本词典、另一份名单。"""
        other = Homophones(self.models)
        if self.load():
            other._blob, other._py = self._blob, self._py
        return other

    def set_names(self, names: Iterable[str], keep: Iterable[str] = ()) -> None:
        """names：常用名单、用户登记的词，和它们同音的片段优先改成它们。
        keep：屏幕上的、刚聊过的。听成了它就别动，但不拿它去换别的字：这一步不知道听得准不准，也分不出声调，
        屏幕上有“张谦”，听清楚的“张倩”就会被改掉。没听准的，asr_context.settle 看着把握已经换过了。"""
        raw = (tuple(names), tuple(keep))
        if raw == self._raw or not self.load():
            return
        names, keep = raw
        table: Dict[str, List[str]] = {}
        for n in names:
            for part in _HAN.findall(str(n)):
                if 2 <= len(part) <= MAX_LEN:
                    k = self.key(part)
                    for kk in {k, "~" + fold(k)} if k and len(part) > 2 else {k} if k else ():
                        if part not in table.setdefault(kk, []):
                            table[kk].append(part)
        self._keep = frozenset(part for n in keep for part in _HAN.findall(str(n)) if 2 <= len(part) <= MAX_LEN)
        self._raw, self._names = raw, table

    # ------------------------------------------------ 纠正
    def fix(self, text: str) -> str:
        if not text or not _HAN.search(text) or not self.load():
            return text
        return _HAN.sub(lambda m: self._fix_run(m.group()) if 2 <= len(m.group()) <= 60 else m.group(), text)

    def _fix_run(self, s: str) -> str:
        n = len(s)
        best: List[Tuple[float, str]] = [(0.0, "")] + [(-1e9, "")] * n
        for i in range(n):
            base, done = best[i]
            c = s[i]
            single = next((p for w, p in self._lookup(self.key(c)) if w == c), UNKNOWN) if self.key(c) else UNKNOWN
            if base + single > best[i + 1][0]:
                best[i + 1] = (base + single, done + c)
            for size in range(2, min(MAX_LEN, n - i) + 1):
                span = s[i:i + size]
                k = self.key(span)
                if not k:
                    break
                known = self._lookup(k)
                names = self._names.get(k, ())
                near = [x for x in self._names.get("~" + fold(k), ()) if x not in names] if size > 2 and self._names else ()
                cost = COST.get(size, COST_LONG)
                bonus = NAME_BONUS if size > 2 or all(w != span for w, _ in known) else 0.0  # 两个字的真词（元神）不轻易换成名字（原神）
                for w, p, c in [*((w, p, cost) for w, p in known), *((x, NAME_LOGP, cost - bonus) for x in names),
                                *((x, NAME_LOGP, cost - bonus + NEAR_COST) for x in near),
                                *(((span, NAME_LOGP, 0.0),) if span in self._keep else ())]:
                    v = base + p - (0.0 if w == span else c)
                    if v > best[i + size][0]:
                        best[i + size] = (v, done + w)
        return best[n][1]


_shared: Optional[Homophones] = None


def shared() -> Homophones:
    global _shared
    if _shared is None:
        _shared = Homophones()
    return _shared
