"""重新训练“是不是对电脑说的”那个小分类器：python attention_data/train.py

commands.txt / chatter.txt 是训练用的句子（类别|句子），都是编的，没有真人对话。exam_*.txt 是考卷，训练时不看，只在最后报分。
video.txt 是视频、直播、电视剧里会冒出来的话（也是编的），beside.txt 是跟它们用词像、但真是口令的：只拿来训练第二个小模型 video.json，专挑出“在讲故事”的。
想让它更懂你：把它听漏的、听错的句子加进前两个文件，再跑一遍。只用 numpy，十几秒。
"""
import collections
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import attention  # noqa: E402


def load(name):
    return [x.strip().split("|", 1)[1] for x in open(HERE / name, encoding="utf-8") if "|" in x]


def everyday():
    """项目自带的日常口令。"""
    out = []
    for r in open(HERE.parent / "tests" / "daily_phrases.txt", encoding="utf-8"):
        p = r.rstrip("\n").split("|")
        if r[0] != "#" and len(p) >= 3 and not any(x.startswith(("talk", "vol", "ask")) for x in p[2:]):
            out.append(p[1])
    return out


def fit(yes, no, l2=1e-3, steps=300, least=3):
    X = [attention.features(s) for s in yes + no]
    y = np.r_[np.ones(len(yes)), np.zeros(len(no))]
    w = np.r_[np.full(len(yes), len(no) / len(yes)), np.ones(len(no))]
    idx = {k: i for i, k in enumerate(k for k, c in collections.Counter(k for f in X for k in f).items() if c >= least)}
    M = np.zeros((len(X), len(idx) + 1), np.float32)
    M[:, -1] = 1
    for i, f in enumerate(X):
        M[i, [idx[k] for k in f if k in idx]] = 1
    b, m, v = (np.zeros(M.shape[1], np.float32) for _ in range(3))
    for t in range(1, steps + 1):
        p = 1 / (1 + np.exp(-M @ b))
        g = M.T @ ((p - y) * w) / w.sum() + l2 * np.r_[b[:-1], 0]
        m, v = .9 * m + .1 * g, .999 * v + .001 * g * g
        b -= .04 * (m / (1 - .9 ** t)) / (np.sqrt(v / (1 - .999 ** t)) + 1e-8)
    return {k: round(float(b[i]), 3) for k, i in idx.items() if abs(b[i]) >= 0.02} | {"": round(float(b[-1]), 3)}


def report(title, model, yes, no):
    a, b = (np.array([attention.score(s, model) for s in x]) for x in (yes, no))
    print(title, "  ".join(f"[{t:+.1f}] 漏 {(a < t).mean():.1%} 误 {(b >= t).mean():.1%}" for t in (0, .5, attention.PASS, 1.5)))


if __name__ == "__main__":
    yes, no = load("commands.txt") + everyday(), load("chatter.txt")
    rng = np.random.default_rng(0)
    fy, fn = rng.integers(0, 4, len(yes)), rng.integers(0, 4, len(no))
    a, b = np.zeros(len(yes)), np.zeros(len(no))
    for k in range(4):
        part = fit([s for s, f in zip(yes, fy) if f != k], [s for s, f in zip(no, fn) if f != k])
        a[fy == k] = [attention.score(s, part) for s, f in zip(yes, fy) if f == k]
        b[fn == k] = [attention.score(s, part) for s, f in zip(no, fn) if f == k]
    print("交叉验证", "  ".join(f"[{t:+.1f}] 漏 {(a < t).mean():.1%} 误 {(b >= t).mean():.1%}" for t in (0, .5, attention.PASS, 1.5)))
    model = fit(yes, no)
    (HERE / "model.json").write_text(json.dumps(model, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print("词条", len(model))
    video = fit(yes + load("beside.txt"), no + load("video.txt"))
    (HERE / "video.json").write_text(json.dumps(video, ensure_ascii=False, separators=(",", ":")), "utf-8")
    if "--exam" in sys.argv:
        report("考卷", model, load("exam_commands.txt"), load("exam_chatter.txt"))
