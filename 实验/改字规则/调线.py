"""在调规则的那一半说话人上试几种线：声调不同的字要多没把握才换（T）、口音近的字（N）、变调（连着两个三声，前一个念成二声）算不算同调。"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
from 看换字 import *
import asr_homophone, asr_names, asr_sound, re
homo = asr_homophone.shared(); homo.load(); strip = lambda s: re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)
def chain(t, words):
    homo.set_names(asr_names.COMMON_ZH, keep=words)
    return strip(asr_names.digits(homo.fix(asr_sound.fix(asr_names.fix_names(asr_names.fix_commands(t)), asr_names.COMMON_NAMES, leave=words))))
def allow(d, w, T, N, sandhi, how):
    """d：听到的 [(字, 把握)]，w：要换成的词。"""
    for i, ((c, p), x) in enumerate(zip(d, w)):
        if c == x: continue
        if PY.get(c) != PY.get(x):
            if p > -N: return False
        a, b = TONE.get(c), TONE.get(x)
        if a == b or "5" in (a, b) or sandhi and a == "2" and b == "3" and i + 1 < len(w) and TONE.get(w[i + 1]) == "3": continue
        if (p if how == "字" else min(q for (k, q), y in zip(d, w) if k != y)) > -T: return False
    return True
def events(R, Q, who):
    out = []; base = {"误导": 0, "帮忙": 0}; n = 0
    for o in R:
        q = Q[o["item"]]
        if o["who"] not in who or q["level"][0] == "0": continue
        n += 1
        for c in base:
            raw, tk, p = o["r"][c][:3]; words = tuple(q["ctx"][c]); d = A.doubts(tk, p); new = A.settle(raw, d, words, PY); want = q["decoy"] if c == "误导" else q["target"]
            def hit(t): t = chain(t, words); return want in t and (c == "帮忙" or q["target"] not in t)
            if new == raw: base[c] += hit(raw); continue
            a, b = [x for x in raw if A._HAN.match(x)], "".join(x for x in new if A._HAN.match(x)); w = next((w for w in words if w in b and w not in "".join(a)), None)
            k = b.index(w) if w else 0; out.append((c, d[k:k + len(w)] if w else [], w, hit(new), hit(raw)))
    return n, base, out
if __name__ == "__main__":
    for tag, R, Q in (("真人", real, RQ), ("合成", syn, SQ)):
        n, base, ev = events(R, Q, half({o["who"] for o in R})); print(tag, n, base, len(ev))
        now = {c: base[c] + sum(h for k, _, _, h, _ in ev if k == c) for c in base}; print("  现在：带错 %.2f%% 帮对 %.2f%%；完全不换：带错 %.2f%% 帮对 %.2f%%" % (*(100 * now[c] / n for c in base), *(100 * (base[c] + sum(r for k, *_, r in ev if k == c)) / n for c in base)))
        for how in ("字", "最低"):
            for sandhi in (0, 1):
                for T in (0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 99):
                    for N in (0.5, 1.0, 1.5, 99):
                        g = {c: base[c] + sum((h if w is None or allow(d, w, T, N, sandhi, how) else r) for k, d, w, h, r in ev if k == c) for c in base}
                        print("  %s 变调%d T%.2f N%.1f 带错 %.2f 帮对少 %.2f" % (how, sandhi, T, N, 100 * g["误导"] / n, 100 * (now["帮忙"] - g["帮忙"]) / n))
