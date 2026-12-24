# -*- coding: utf-8 -*-
"""看 words_eval.py hear 的成绩，决定收哪些词。

    python scripts/words_pick.py 不加.jsonl[,…] 加了.jsonl[,…]      # 逐词列出：不加几条对、加了几条对、收不收

收的条件：不加时至多一半听对；加了以后至少多对三分之一、而且至少一半听对。
"""
import collections
import glob
import json
import sys


def read(spec):
    out = {}
    for pat in spec.split(","):
        for p in glob.glob(pat):
            for ln in open(p, encoding="utf-8"):
                r = json.loads(ln)
                out[r["wav"]] = r
    return out


def pick(before, after):
    by = collections.defaultdict(list)
    for k, a in after.items():
        if a.get("word") and k in before:
            by[a["pack"], a["word"]].append((before[k], a))
    rows = []
    for (pack, w), xs in by.items():
        n, b, c = len(xs), sum(x["ok"] for x, _ in xs), sum(y["ok"] for _, y in xs)
        rows.append((pack, w, n, b, c, b * 2 <= n and (c - b) * 3 >= n and c * 2 >= n))
    return rows


if __name__ == "__main__":
    rows = pick(read(sys.argv[1]), read(sys.argv[2]))
    for pack in dict.fromkeys(r[0] for r in rows):
        rs = [r for r in rows if r[0] == pack]
        yes = [r for r in rs if r[5]]
        print(f"== {pack}：候选 {len(rs)}，原来就听得对 {sum(r[3] * 2 > r[2] for r in rs)}，加了也没用 {sum(r[3] * 2 <= r[2] and not r[5] for r in rs)}，收 {len(yes)}")
        print("  收：" + "、".join(f"{w}({b}→{c}/{n})" for _, w, n, b, c, _ in yes))
        print("  加了也没用：" + "、".join(f"{w}({b}→{c}/{n})" for _, w, n, b, c, ok in rs if not ok and b * 2 <= n))
