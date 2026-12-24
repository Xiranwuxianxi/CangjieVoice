"""拿真的 voices.Voices 走一遍（登记、认人、放不放行），声纹用存好的：只考没参与定门槛的那半人。voice_check.py vec.npz"""
import collections, json, sys
from pathlib import Path
import numpy as np
R = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(R))
import attention, voices

V, M = np.load(sys.argv[1]), json.load(open(sys.argv[1].replace(".npz", ".json")))
u = voices._unit
E, SEC = u(u(V["a"].astype(np.float32)) - voices.MEAN), V["sec"]
voices.speech = lambda x: (x, float(SEC[int(x[0])]))      # 声音不在这儿：第一个数是第几段
seg = lambda i: np.array([i], np.float32)      # noqa: E731
run = lambda x: E[int(x[0])]      # noqa: E731


class Here(voices._Model):
    def ready(self): return True


OF = {"near": "same mic", "other": "other mic", "talk10": "light noise", "music10": "light noise", "talk3": "loud background", "music3": "loud background", "quiet": "quiet voice", "far": "far away"}
by = collections.defaultdict(list)
for i, m in enumerate(M):
    if m["half"] == "test":
        by[m["set"], m["spk"], m["cond"]].append(i)
res, notfinished, homes, r = collections.defaultdict(collections.Counter), 0, 0, np.random.default_rng(3)
for size in (1, 3):
    for st in ("3d", "aishell"):
        who = sorted({k[1] for k in list(by) if k[0] == st and len(by[st, k[1], "e15"]) >= 6})
        for a in who:
            mem = [a] + [str(x) for x in r.choice([x for x in who if x != a], size - 1, replace=False)]
            v = voices.Voices(persist=False, run=run, model=Here(Path(".")))
            homes += 1
            for s in mem:
                v.act({"action": "enrol", "agree": True, "name": s})
                for i in (by[st, s, "e15"] * 3)[:16]:
                    if v.asking:
                        v.taking(seg(i), voices.SAY[len(v.asking["got"])])
            if {p["name"] for p in v.people} != set(mem):
                notfinished += 1
                continue
            for s in [a] + [str(x) for x in r.choice([x for x in who if x not in mem], 2, replace=False)]:
                for c in (OF if s == a else ["tv"]):
                    for i in by[st, s, c]:
                        v._refused = (-1e9, "")
                        ok = v.allows(seg(i), "打开微信", attention.Gate())
                        k = (size, OF.get(c, "video"), M[i]["bin"])
                        res[k]["n"] += 1; res[k]["let"] += ok; res[k][v.last["kind"] if v.last["kind"] != "known" or v.last["name"] == s else "wrong"] += 1
print("homes", homes, "enrolment did not finish in", notfinished)
for (size, c, b), x in sorted(res.items()):
    n = x["n"]
    print(f"{size} enrolled, {c}, {b}s: obeyed {x['let']}/{n} {100 * x['let'] / n:.1f}%  known {100 * x['known'] / n:.1f}% wrong {100 * x['wrong'] / n:.1f}% unsure {100 * x['unsure'] / n:.1f}% stranger {100 * x['stranger'] / n:.1f}%")
