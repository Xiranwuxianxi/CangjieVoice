"""事后探索（写定规则之后才加的）：热词的加分有没有漏进识别器自报的把握里？直接看原始识别结果，不经过纠字和判卷。"""
import json, re, warnings; warnings.simplefilter("ignore")
from pathlib import Path
import numpy as np
HERE = Path(__file__).resolve().parent; Q = {q["item"]: q for q in json.load(open(HERE / "考题/考题.json", encoding="utf-8"))["items"]}
strip = lambda s: re.sub(r"[^\u4e00-\u9fff]", "", s)
def chars(t, tk, p): return [(c, x) for a, x in zip(tk, p) for c in a if "\u4e00" <= c <= "\u9fff"]
top, same, moved, hit, rise = -99.0, 0, 0, {}, {}
for f in sorted((HERE / "结果/原始").glob("识别_*.jsonl")):
    for l in open(f, encoding="utf-8"):
        o = json.loads(l); q = Q[o["item"]]; b = chars(*o["r"]["没有"]); bt = "".join(c for c, _ in b)
        for key, v in o["r"].items():
            top = max([top, *v[2]])
            if "@" not in key: continue
            c, s = key.split("@"); a = chars(*v); t = "".join(x for x, _ in a)
            if t != bt or not t: continue
            words = [w for w in q["ctx"][c] if w in t]; d = np.array([x - y for (_, x), (_, y) in zip(a, b)])
            if not words:
                ok = np.abs(d).max() < 0.02; same += ok; moved += not ok
            else:
                at = t.find(words[0]); n = len(words[0]); hit.setdefault(s, []).append((d[at], d[at + 1:at + n].mean(), min(x for _, x in a[at:at + n]) - min(x for _, x in b[at:at + n]), np.delete(d, range(at, at + n)).mean()))
L = ["事后探索（写定规则之后才加的）", f"所有自报把握里最大的一个：{top:.4f}（对数概率不可能大于 0；加分要是漏进来，就会有大于 0 的）",
     f"文字没变、热词也没命中：{same + moved} 次，其中每个字的把握完全没变的 {same} 次（{100 * same / (same + moved):.1f}%）",
     "文字没变、但热词正好命中（听到的本来就是这个名字，热词只是加了把劲）："]
for s in sorted(hit):
    h = np.array(hit[s]); L.append(f"  力度 {s}：{len(h)} 次；名字头一个字的把握平均变化 {h[:, 0].mean():+.2f}（中位 {np.median(h[:, 0]):+.2f}），后面的字 {h[:, 1].mean():+.2f}，名字里最低的字 {h[:, 2].mean():+.2f}，名字以外的字 {np.nanmean(h[:, 3]):+.2f}；头一个字变高的占 {100 * (h[:, 0] > 0.02).mean():.1f}%，变低的占 {100 * (h[:, 0] < -0.02).mean():.1f}%")
print("\n".join(L)); (HERE / "结果/把握漏不漏.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
