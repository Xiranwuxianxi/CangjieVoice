"""听着像的名字，平时有多容易一起出现在屏幕上。只用公开名单，绝不看任何人的屏幕、文件、通讯录。只输出比例，不输出名字。
用法：r2_常见吗.py lexicon.txt 输出.json   来源：ChineseNames 字频（Bao 2023，GPL-3 / CC BY-NC-SA，只在这里算，不转发）；Wikidata（CC0）；GitHub 上开放许可仓库的文件夹。"""
import csv, io, json, os, random, re, sys, time, urllib.parse, urllib.request
from collections import defaultdict
import 近音
one, word = 近音.load(sys.argv[1]); rnd = random.Random(20261227); OUT = {}; HAN = re.compile(r"[\u4e00-\u9fff]+")
UA = {"User-Agent": "name-list-study/0.1"}
def get(url, tries=4, **h):
    for i in range(tries):
        try: return urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **h}), timeout=120).read().decode("utf-8", "replace")
        except Exception as e: print("重试", url[:90], e, flush=True); time.sleep(5 * (i + 1))
    return ""
MEMO = {}
def snd(n, person):
    if (n, person) not in MEMO: MEMO[n, person] = 近音.read(n, one, None if person else word)
    return MEMO[n, person]
def near(t, others, person):
    """最像的那一个有多像：{0 同音, 1, 2, 3}；没有像的 → None。一字不差的不算。"""
    x = snd(t, person); L = [近音.level(x, snd(o, person)) for o in others if o != t and len(o) == len(t)]; L = [l for l in L if l is not None]
    return min(L) if L else None
def tally(draws, person):
    """draws：[(说的名字, 屏幕上的名单)]。屏幕上有没有它自己，分开记。"""
    c = defaultdict(int)
    for t, L in draws: l = near(t, L, person); c["共"] += 1; c["在屏幕上" if t in L else "不在屏幕上"] += 1; c[("在" if t in L else "不在") + ("-没有像的" if l is None else f"-{l}")] += 1
    return dict(c)


C = "https://raw.githubusercontent.com/psychbruce/ChineseNames/main/data-csv/"
fam = [(r["surname"], float(r["n.1930_2008"] or 0)) for r in csv.DictReader(io.StringIO(get(C + "familyname.csv").lstrip("\ufeff")))]
giv = [(r["character"], float(r["n.1970_1979"] or 0) + float(r["n.1980_1989"] or 0) + float(r["n.1990_1999"] or 0)) for r in csv.DictReader(io.StringIO(get(C + "givenname.csv").lstrip("\ufeff")))]
fam = [x for x in fam if all(c in one for c in x[0]) and x[1] > 0]; giv = [x for x in giv if x[0] in one and x[1] > 0]
for single in (0.1, 0.2, 0.4):                        # 单字名占多少没有给，取 20%，另报 10% 和 40%
    def names(k):
        F = rnd.choices([x for x, _ in fam], [w for _, w in fam], k=k); G = rnd.choices([x for x, _ in giv], [w for _, w in giv], k=2 * k)
        return [f + G[2 * i] + ("" if rnd.random() < single else G[2 * i + 1]) for i, f in enumerate(F)]
    for n in (10, 20, 50, 150):
        N = 20000 if n < 150 else 6000
        A = names(N * n); B = names(N); lists = [A[i * n:(i + 1) * n] for i in range(N)]
        OUT[f"人名字频抽样|单字名{single}|{n}个|说的在屏幕上"] = tally([(L[0], L) for L in lists], True)
        OUT[f"人名字频抽样|单字名{single}|{n}个|说的不在屏幕上"] = tally([(t, L) for t, L in zip(B, lists)], True)
    print("字频", single, flush=True)


def groups(name, G, person, sizes=(20, 50)):
    """真实名单：每组随机取 n 个当屏幕，说的是其中一个；或者说的是同组没露面的一个。每组至多抽 20 次，每组总权重一样。"""
    for n in sizes:
        on, off = [], []
        for g in G:
            g = sorted(set(g))
            if len(g) < n + 1: continue
            for _ in range(20): s = rnd.sample(g, n + 1); on.append((s[0], s[:n])); off.append((s[n], s[:n]))
        OUT[f"{name}|{n}个|说的在屏幕上"] = {**tally(on, person), "组": len(on) // 20}; OUT[f"{name}|{n}个|说的不在屏幕上"] = {**tally(off, person), "组": len(off) // 20}
    print(name, len(G), flush=True)
def wd(q):
    t = get("https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"query": q}), Accept="text/csv")
    try: return list(csv.DictReader(io.StringIO(t)))
    except csv.Error: return []
for label, prop in (("Wikidata 运动队", "P54"), ("Wikidata 学校", "P69")):
    ids = [r["g"].rsplit("/", 1)[1] for r in wd(f'SELECT ?g (COUNT(DISTINCT ?p) AS ?n) WHERE {{ ?p wdt:P27 wd:Q148; wdt:{prop} ?g . }} GROUP BY ?g HAVING(COUNT(DISTINCT ?p)>=21) ORDER BY DESC(?n) LIMIT 300')]
    G = []
    for i in range(0, len(ids), 10):
        by = defaultdict(set)
        for r in wd(f'SELECT ?g ?l WHERE {{ VALUES ?g {{ {" ".join("wd:" + x for x in ids[i:i + 10])} }} ?p wdt:P27 wd:Q148; wdt:{prop} ?g; rdfs:label ?l . FILTER(LANG(?l)="zh-cn" || LANG(?l)="zh-hans" || LANG(?l)="zh") }}'):
            l = r["l"].strip()
            if HAN.fullmatch(l) and 2 <= len(l) <= 4 and all(c in one for c in l): by[r["g"]].add(l)
        G += by.values(); time.sleep(1)
    groups(label, G, True)


H = {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json"} if os.environ.get("GITHUB_TOKEN") else {}
repos, OPEN = {}, {"mit", "apache-2.0", "cc-by-4.0", "cc-by-sa-4.0", "cc0-1.0", "gpl-3.0", "bsd-3-clause", "agpl-3.0", "unlicense"}
for q in ("教程 in:name,description stars:>100", "资料 in:name,description stars:>50", "笔记 in:name,description stars:>50", "中文 in:name,description stars:>300"):
    for page in (1, 2, 3):
        for r in json.loads(get("https://api.github.com/search/repositories?" + urllib.parse.urlencode({"q": q, "sort": "stars", "per_page": 100, "page": page}), **H) or "{}").get("items", []):
            if ((r.get("license") or {}).get("key") or "") in OPEN: repos[r["full_name"]] = r["default_branch"]
        time.sleep(3)
G = []; used = 0
for full, br in sorted(repos.items()):
    d = defaultdict(set)
    for x in json.loads(get(f"https://api.github.com/repos/{full}/git/trees/{urllib.parse.quote(br, safe='')}?recursive=1", tries=2, **H) or "{}").get("tree", []):
        p, _, b = x["path"].rpartition("/"); b = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", b); b = re.sub(r"^[\d\s._\-、（）()第章节]+", "", b)
        if HAN.fullmatch(b) and 2 <= len(b) <= 10 and snd(b, False): d[p].add(b)
    g = sorted((v for v in d.values() if len(v) >= 11), key=lambda v: (-len(v), sorted(v)))[:5]       # 一个仓库至多 5 个文件夹，免得大仓库说了算
    used += bool(g); G += g
OUT["仓库数"] = dict(找到=len(repos), 有合用文件夹的=used, 文件夹=len(G)); groups("公开仓库的文件夹", G, False, (10, 20, 50))
json.dump(OUT, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1); print(json.dumps(OUT, ensure_ascii=False))
