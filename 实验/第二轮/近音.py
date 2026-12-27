"""两个名字听着有多像。出题、数屏幕上的近音名字都用这一个定义。只要一份 lexicon.txt（matcha-icefall-zh-en 自带，汉字 → 带声调拼音）。"""
import re


def load(path):
    one, word = {}, {}
    for ln in open(path, encoding="utf-8"):
        w, *p = ln.split() or [""]
        if p and len(p) == len(w) and re.fullmatch(r"[\u4e00-\u9fff]+", w):
            (one if len(w) == 1 else word).setdefault(w, tuple(p))
    return one, word


def read(name, one, word=None):
    """名字 → 每个字的音；word 给了就先按最长的词断开（管多音字）。有字查不到时返回 None。"""
    out, i = [], 0
    while i < len(name):
        n = next((n for n in range(len(name) - i, 1, -1) if name[i:i + n] in word), 1) if word else 1
        p = word[name[i:i + n]] if n > 1 else one.get(name[i])
        if not p:
            return None
        out += p; i += n
    return tuple(out)


bare = lambda p: re.sub(r"\d", "", p)
def fold(s):
    s = re.sub(r"^n", "l", re.sub(r"^([zcs])h", r"\1", s))
    return re.sub(r"([aei])ng$", r"\1n", s)
def halves(p):
    return re.match(r"(zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw]?)(.*)", p).groups()


def level(x, y):
    """x、y 是 read() 的结果。0 同音；1 只差声调；2 口音易混（平翘舌、前后鼻音、n/l）；3 只有一个字的声母或韵母不同；None 不像。"""
    if not x or not y or len(x) != len(y):
        return None
    if x == y:
        return 0
    a, b = [bare(p) for p in x], [bare(p) for p in y]
    if a == b:
        return 1
    if all(fold(p) == fold(q) for p, q in zip(a, b)):
        return 2
    d = [(p, q) for p, q in zip(a, b) if p != q]
    if len(d) == 1:
        (i, j), (k, l) = halves(d[0][0]), halves(d[0][1])
        if i == k or j == l:
            return 3
    return None
