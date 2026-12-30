"""Wikidata 一直限速，改用中文维基百科的分类（CC BY-SA）：同一所学校的校友、同一支球队的球员。算法跟 r2_常见吗.py 的 groups 一样。只输出比例，不存名字。
用法：r2_常见吗_百科.py lexicon.txt 输出.json"""
import json, random, re, sys, time, urllib.parse, urllib.request
from collections import defaultdict
import 近音
one, _ = 近音.load(sys.argv[1]); rnd = random.Random(20261228); OUT = {}
SUR = set(re.search(r'^SUR = "(.+)"', open("r2_出题.py", encoding="utf-8").read(), re.M)[1]) | set("任华单曾吉盖于程曹翁舒")
def api(**k):
    time.sleep(8); u = "https://zh.wikipedia.org/w/api.php?" + urllib.parse.urlencode(dict(k, action="query", format="json", maxlag=5))
    for i in range(4):
        try: return json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "name-list-study/0.1"}), timeout=60).read())
        except Exception as e: print("重试", e, flush=True); time.sleep(max(60 * (i + 1), int(getattr(e, "headers", None) and e.headers.get("Retry-After") or 0)))
    return {}
def tally(draws):
    c = defaultdict(int)
    for t, L in draws:
        l = [近音.level(P[t], P[o]) for o in L if o != t and len(o) == len(t)]; l = [x for x in l if x is not None]; c["共"] += 1; c["没有像的" if not l else str(min(l))] += 1
    return dict(c)
P = {}
for label, q in (("校友", "intitle:校友"), ("球员", "intitle:俱乐部球员")):
    cats = []
    for off in (0,): cats += [r["title"] for r in api(list="search", srsearch=q, srnamespace=14, srlimit=500, sroffset=off).get("query", {}).get("search", [])]
    G = []; rnd.shuffle(cats)
    for c in cats[:100]:
        g = set()
        for m in api(list="categorymembers", cmtitle=c, cmlimit=500, cmnamespace=0).get("query", {}).get("categorymembers", []):
            n = re.sub(r" ?\(.+\)$| ?（.+）$", "", m["title"])
            if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", n) and n[0] in SUR and 近音.read(n, one): g.add(n); P[n] = 近音.read(n, one)
        if len(g) >= 21: G.append(sorted(g))
    print(label, "分类", len(cats), "够 21 人的", len(G), "人名", sum(map(len, G)), flush=True)
    for n in (20, 50):
        on, off, k = [], [], 0
        for g in G:
            if len(g) < n + 1: continue
            k += 1
            for _ in range(20): s = rnd.sample(g, n + 1); on.append((s[0], s[:n])); off.append((s[n], s[:n]))
        OUT[f"{label}|{n}个|说的在屏幕上"] = {**tally(on), "组": k}; OUT[f"{label}|{n}个|说的不在屏幕上"] = {**tally(off), "组": k}
json.dump(OUT, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for k, v in OUT.items(): print(k, v, "像的（1–3）%.2f%%，同音 %.2f%%" % (100 * sum(v.get(x, 0) for x in "123") / max(1, v.get("共", 1)), 100 * v.get("0", 0) / max(1, v.get("共", 1))))
