"""把 预先写定.md 里的判定线套到 05 算出来的数上，逐条写出成立还是不成立。不算新的统计量。"""
import csv
from pathlib import Path
HERE = Path(__file__).resolve().parent; T = list(csv.DictReader(open(HERE / "结果/汇总表.csv", encoding="utf-8-sig"))); L = []
def out(s): print(s); L.append(s)
f = lambda r, k: float(r[k]); SYS = ["热词1", "热词2", "热词3", "热词4", "紧", "松"]
get = lambda **k: [r for r in T if all(r.get(a) == b for a, b in k.items())]
def holm(rows):
    o, run = {}, 0
    for i, r in enumerate(sorted(rows, key=lambda r: f(r, "p"))): run = max(run, min(1, f(r, "p") * (len(rows) - i))); o[r["系统"]] = run
    return o
out("== 按计划判定（线都是识别之前写定的）")
R = get(项目="2 认错增加", 读音="读音不同"); h = holm(R)
for r in R: out(f"1甲 {r['系统']}：{r['无关']}% → {r['误导']}%，差 {r['差']} [{r['下']}, {r['上']}]，Holm p={h[r['系统']]:.4f} → {'成立' if f(r, '下') > 0 and f(r, '差') >= 2 and h[r['系统']] < .05 else '不成立'}")
for s in SYS:
    r = get(项目="3 有把握地认错", 把握="识别器自己报的把握", 系统=s)[0]; ok = f(r, "下") > 0 and f(r, "差") >= 1
    m = [x for x in get(项目="3 同一段声音把握的变化", 系统=s, 哪些="被带错的", 把握="自报把握（最低的字）")]
    d = "条数不够" if not m else f"{m[0]['条数']} 条自己跟自己比 {m[0]['变化']} [{m[0]['下']}, {m[0]['上']}]：" + ("没有更有把握，是下降" if f(m[0], "上") < 0 else "上升" if f(m[0], "下") > 0 else "看不出方向")
    out(f"1乙 {s}（自报把握）：有把握地认错 {r['无关']}% → {r['误导']}%，差 {r['差']} [{r['下']}, {r['上']}] → {'次数这一条成立' if ok else '次数这一条不成立'}；{d}")
for s in SYS:
    r = get(项目="3 有把握地认错", 把握="合在一起的底气", 系统=s)[0]; out(f"1乙 {s}（合在一起的底气，按算法必然偏高，只说明设计的后果）：差 {r['差']} [{r['下']}, {r['上']}]")
r = get(项目="4 两种做法之差", 主要="是")[0]; a, b = (get(项目="4 做还是问", 研究="主要", 目标问="0.2", 做法=n)[0] for n in ("分开（学出来）", "合并（学出来）"))
out(f"假设二（主要比较，系统紧，目标问 20%）：分开 错 {a['错事']}%（实际问 {a['实际问']}%），合并 错 {b['错事']}%（实际问 {b['实际问']}%），差 {r['差']} [{r['下']}, {r['上']}] → {'成立' if f(r, '上') < 0 else '不成立'}")
for r in get(项目="5 对一律先问"):
    if r["研究"] in ("主要", "次要：误导很少见"): out(f"对“撤不回的一律先问”（{r['研究']}）{r['做法']}：要问 {r['要问']}%，错 {r['错事']}%，区间上限 {r['错事上限']}% → {'胜过' if r['胜过'] == '是' else '没有胜过'}")
(HERE / "结果/按计划判定.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
