"""细一点的线，仍只看调规则那一半。X：声调不同；N：口音近；E：连声调都一样的字要多没把握才换（现在 0.5）。选法先定死：两批声音帮对都最多少 0.35，里头带错降得最多的。"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
from 调线 import *
A.UNSURE = -0.3
_c = {}; _f = heard.common_word; heard.common_word = lambda w: _c[w] if w in _c else _c.setdefault(w, _f(w))
def rule(d, w, X, N, E):
    low = min(p for (c, p), x in zip(d, w) if c != x); tone = any(c != x and TONE.get(c) != TONE.get(x) for (c, _), x in zip(d, w)); near = any(PY.get(c) != PY.get(x) for (c, _), x in zip(d, w))
    return low <= -max(E, X if tone else 0, N if near else 0)
Z = {t: events(R, Q, half({o["who"] for o in R})) for t, R, Q in (("真人", real, RQ), ("合成", syn, SQ))}
def score(f):
    r = []
    for t, (n, base, ev) in Z.items():
        g = {c: base[c] + sum((h if w is None or f(d, w) else r0) for k, d, w, h, r0 in ev if k == c) for c in base}; r += [100 * g["误导"] / n, 100 * g["帮忙"] / n]
    return r
now = score(lambda d, w: rule(d, w, .5, .5, .5)); print("现在的线（真人带错、帮对，合成带错、帮对）", [round(x, 2) for x in now])
for E_ in (0.5, 0.4, 0.3):
    for X in (.5, .7, .75, .8, .85, .9, .95, 1.0, 1.1, 1.25, 1.5, 2.0, 99):
        for N in (.5, .75, 1.0, 1.25, 99):
            a = score(lambda d, w: rule(d, w, X, N, E_)); los = (now[1] - a[1], now[3] - a[3])
            if max(los) <= 0.5: print(f"E{E_} X{X} N{N} 带错 {a[0]:.2f} {a[2]:.2f} 帮对少 {los[0]:.2f} {los[1]:.2f}", "" if max(los) > .35 else "可选")
