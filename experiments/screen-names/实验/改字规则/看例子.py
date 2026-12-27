import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
from 看换字 import *
from collections import Counter
for tag, R, Q in (("真人", real, RQ), ("合成", syn, SQ)):
    tune = half({o["who"] for o in R}); T = Counter()
    for c in ("帮忙", "误导"):
        n = 0
        for o in R:
            q = Q[o["item"]]
            if o["who"] not in tune or q["level"][0] == "0": continue
            raw, tk, p = o["r"][c][:3]; d = A.doubts(tk, p); out = A.settle(raw, d, tuple(q["ctx"][c]), PY)
            if out == raw: continue
            a, b = [x for x in raw if A._HAN.match(x)], [x for x in out if A._HAN.match(x)]
            diff = [(x + str(TONE.get(x)), y + str(TONE.get(y)), round(z, 2)) for x, y, (_, z) in zip(a, b, d) if x != y]
            bad = [(x[-1], y[-1]) for x, y, _ in diff if x[-1] != y[-1]]
            for t in bad: T[c, "".join(t)] += 1
            if bad and c == "帮忙" and n < 45: n += 1; print(tag, c, q["target"], diff, [(x, round(z, 1)) for (x, z), y in zip(d, b) if x == y and x in q["target"]], raw[:24])
    for c in ("帮忙", "误导"): print(tag, c, "声调 听成→换成", {k[1]: v for k, v in sorted(T.items()) if k[0] == c})
