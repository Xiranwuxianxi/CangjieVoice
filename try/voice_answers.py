"""它办事时问了一句以后：真回答留下多少，旁人的话放进来多少。tests/answer_phrases.txt 是没看过规则的人写的；问题一半用来调，一半用来考。"""
import collections, sys, zlib
from pathlib import Path
R = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(R))
import attention

T = [1000.0]
rows = [x.rstrip("\n").split("|") for x in (R / "tests/answer_phrases.txt").read_text("utf-8").splitlines() if x.strip()]
ans, new = [(r[1], r[2]) for r in rows if r[0] == "ans"], [r[1] for r in rows if r[0] == "bg"]
old = [a[1] for a in (x.rstrip("\n").split("|") for x in (R / "tests/door_phrases.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#") if a[0] == "bg"]
half = lambda q: "tune" if zlib.crc32(q.encode()) % 2 else "test"      # noqa: E731
QS = list(dict.fromkeys(q for q, _ in ans))


def after(q, wait):
    g = attention.Gate(clock=lambda: T[0])
    v = g.judge("打开微信"); g.took(v.text, v.sure)
    T[0] += 1.5; g.replied(q, chat=False); T[0] += wait
    return g


if __name__ == "__main__":
    show = "-v" in sys.argv
    for h, bg in (("tune", old), ("test", new)):
        for wait in (2, 8, 15):
            mine = [(q, a) for q, a in ans if half(q) == h]
            lost = [(q, a) for q, a in mine if not after(q, wait).judge(a).ok]
            qs = [q for q in QS if half(q) == h]
            opened, n, by = collections.Counter(), 0, collections.Counter()
            for q in qs:
                for b in bg:
                    v = after(q, wait).judge(b); n += 1
                    opened[q] += v.ok; by[v.why if v.ok else "-"] += 1
            free = [q for q in qs if opened[q] > 0.6 * len(bg)]      # “要写什么”这种，答什么都行，字上分不出来
            rest = sum(opened[q] for q in qs if q not in free)
            print(f"   {len(free)} questions take anything; for the other {len(qs) - len(free)}: {rest}/{len(bg) * (len(qs) - len(free))} {100 * rest / max(1, len(bg) * (len(qs) - len(free))):.1f}%")
            print(f"{h} {wait}s after the question: real answers lost {len(lost)}/{len(mine)} {100 * len(lost) / len(mine):.1f}%; other people's lines let through {sum(opened.values())}/{n} {100 * sum(opened.values()) / n:.1f}%  {dict(by.most_common(6))}")
            if show and h == "tune" and wait == 2:
                print("   lost:", " | ".join(f"{q}→{a}" for q, a in lost)); print("   open questions:", opened.most_common(40))
