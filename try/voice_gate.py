"""只看字的那道门放过了多少旁人的话，按话有多长分开数（一秒约 5 个字）：声纹能帮上的就是这些。voice_gate.py [3D目录]"""
import collections, os, sys
from pathlib import Path
R = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(R))
import attention


def cold():
    g = attention.Gate(clock=lambda: T[0])
    return g


def after(said, reply, chat):
    def f():
        g = attention.Gate(clock=lambda: T[0])
        v = g.judge(said)
        g.took(v.text, v.sure)
        T[0] += 1.5
        g.replied(reply, chat=chat)
        T[0] += 2
        return g
    return f


T = [1000.0]
STATES = {"nothing going on": cold, "a job just done": after("打开微信", "打开了。", False), "after its chat question": after("仓颉，晚上吃什么好", "你平时爱吃什么？", True), "after its task question": after("把文件发给他", "要发给谁？", False)}
bin_of = lambda s: next((b for b, m in (("<0.45", 0.45), ("0.5", 0.6), ("0.8", 1.0), ("1.5", 2.0)) if len("".join(c for c in s if c.isalnum())) / 5 < m), "3")      # noqa: E731
rows = [x.rstrip("\n").split("|") for x in (R / "tests/door_phrases.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#"]
SETS = {"video and bystander lines (tests/door_phrases.txt)": [a[1] for a in rows if a[0] == "bg"]}
if len(sys.argv) > 1:
    SETS["3D-Speaker free talk"] = ["".join(l.split()[1:]) for l in open(sys.argv[1] + "/transcription/test_transcription", encoding="utf-8")]
if (R / "tests/daily_phrases.txt").exists():
    SETS["real orders (door_phrases say)"] = [a[1] for a in rows if a[0] == "say"]
for name, lines in SETS.items():
    lines = [s for s in lines if s]
    print(f"== {name}: {len(lines)} lines, lengths {dict(sorted(collections.Counter(map(bin_of, lines)).items()))}")
    for st, make in STATES.items():
        ok = [s for s in lines if make().judge(s).ok]
        n = collections.Counter(map(bin_of, ok))
        print(f"  {st}: let through {len(ok)} ({100 * len(ok) / len(lines):.1f}%), by length {dict(sorted(n.items()))}   {' / '.join(ok[:8])}")
for s in ("切换到性能模式帧率直接拉满", "转身", "关闭了三家门店", "快跑别回头", "红烧肉", "下午三点", "老地方"):
    print(" ", s, bin_of(s), {k: make().judge(s).ok for k, make in STATES.items()})
