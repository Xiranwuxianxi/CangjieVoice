"""用软件里真正的 settle，换不同的线，只看调规则那一半。另看整句错字（真人有原文），防着多换了不该换的。"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
from 看换字 import *
import asr_homophone, asr_names, asr_sound, re
homo = asr_homophone.shared(); homo.load(); strip = lambda s: re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)
_c = {}; _f = heard.common_word; heard.common_word = lambda w: _c[w] if w in _c else _c.setdefault(w, _f(w)); _m = {}
def chain(t, words):
    if (t, words) not in _m:
        homo.set_names(asr_names.COMMON_ZH, keep=words); _m[t, words] = strip(asr_names.digits(homo.fix(asr_sound.fix(asr_names.fix_names(asr_names.fix_commands(t)), asr_names.COMMON_NAMES, leave=words))))
    return _m[t, words]
def ed(a, b):
    r = list(range(len(b) + 1))
    for i, x in enumerate(a):
        q = [i + 1]
        for j, y in enumerate(b): q.append(min(r[j] + (x != y), r[j + 1] + 1, q[-1] + 1))
        r = q
    return r[-1]
def rows(R, Q, who, homo_only=False):
    out = []
    for o in R:
        q = Q[o["item"]]
        if o["who"] in who and (q["level"][0] == "0") == homo_only:
            for c in ("误导", "帮忙", "无关"): raw, tk, p = o["r"][c][:3]; out.append((o, q, c, raw, A.doubts(tk, p), tuple(q["ctx"][c])))
    return out
def one(row, u, f):
    A.UNSURE, A.UNSURE_FAR = u, f; o, q, c, raw, d, w = row; t = A.settle(raw, d, w, PY); return chain(t, w)
def measure(L, u, f):
    n = len(L) // 3; H = dict.fromkeys(("带错", "帮对", "无关对"), 0); e = 0
    for row in L:
        q, c = row[1], row[2]; t = one(row, u, f); hit = q["target"] in t; e += ed(strip(q["text"]), t) if c == "无关" else 0
        H["带错"] += c == "误导" and not hit and q["decoy"] in t; H["帮对"] += c == "帮忙" and hit; H["无关对"] += c == "无关" and hit
    return {**{k: round(100 * v / n, 2) for k, v in H.items()}, "无关错字": e}
if __name__ == "__main__":
    L = {t: rows(R, Q, half({o["who"] for o in R})) for t, R, Q in (("真人", real, RQ), ("合成", syn, SQ))}; H0 = rows(syn, SQ, half({o["who"] for o in syn}), True)
    for u, f in ((-.5, -.5), (-.5, -1.0), (-.4, -1.0), (-.3, -.75), (-.3, -1.0), (-.3, -1.25), (-.3, -1.5), (-.3, -2.0), (-.2, -1.25), (-.2, -1.5), (-.2, -2.0)):
        print(u, f, {t: measure(x, u, f) for t, x in L.items()}, "同音", measure(H0, u, f), flush=True)
