"""重新训练“是不是对电脑说的”那个小分类器：python attention_data/train.py（加 --exam 顺便报自测和考卷的分）

训练用的句子全是编的，没有真人对话：
- said.txt      一句一句写的（do/no|会不会丢东西|种类|句子），最管用，算得最重；
- corpus.py     按“动作 × 东西 × 说法”搭的，补常见说法的各种搭配；
- commands.txt / beside.txt / chatter.txt / video.txt（类别|句子）和 tests/daily_phrases.txt：老的那几份，也是一句一句写的，一样重。
训练时一句都不看的：selftest.txt（整类留着，门槛按它选）、corpus.SELF_TEST 那几类、exam_*.txt。

想让它更懂你：把它听漏的、听错的句子按格式加进 said.txt，再跑一遍。只用 numpy，一分钟。
"""
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import attention  # noqa: E402
import corpus  # noqa: E402

SIZE = 1 << attention.BITS
SEEDS = 4          # 打乱次序各练一遍，取平均


def load(name):
    return [x.strip().split("|", 1)[1] for x in open(HERE / name, encoding="utf-8") if "|" in x]


def said(name):
    """[(该不该理, 会不会丢东西, 种类, 句子)]"""
    rows = (x.rstrip("\n").split("|", 3) for x in open(HERE / name, encoding="utf-8") if x.count("|") >= 3)
    return [(r[0] == "do", r[1] == "gone", r[2], r[3]) for r in rows]


def everyday():
    """项目自带的日常口令。"""
    out = []
    for r in open(HERE.parent / "tests" / "daily_phrases.txt", encoding="utf-8"):
        p = r.rstrip("\n").split("|")
        if r[0] != "#" and len(p) >= 3 and not any(x.startswith(("talk", "vol", "ask")) for x in p[2:]):
            out.append(p[1])
    return out


def material():
    """[(句子, 该不该理, 算多重)]"""
    yes, no = corpus.build()
    out = [(s, True, 1) for k, s in yes if k not in corpus.SELF_TEST] + [(s, False, 1) for k, s in no if k.removeprefix("wrap-") not in corpus.SELF_TEST]
    out += [(s, do, 8) for do, _, _, s in said("said.txt")]
    return out + [(s, True, 8) for s in load("commands.txt") + everyday() + load("beside.txt")] + [(s, False, 8) for s in load("chatter.txt") + load("video.txt")]


def fit(cells, starts, y, w, epochs=15, l2=1e-6, drop=.15, rate=.01, batch=128, seed=0):
    """一层的逻辑回归：每句的分 = 底分 + 碰上的格子加起来 / 根号下格子数。"""
    rng, n = np.random.default_rng(seed), len(y)
    b, m, v = (np.zeros(SIZE + 1, np.float32) for _ in range(3))
    for t in range(1, epochs * (n // batch) + 1):
        if (t - 1) % (n // batch) == 0:
            order = rng.permutation(n)
        k = (t - 1) % (n // batch) * batch
        pick = order[k:k + batch]
        size = starts[pick + 1] - starts[pick]
        at = np.r_[0, np.cumsum(size)]
        i = cells[np.repeat(starts[pick] - at[:-1], size) + np.arange(at[-1])]
        keep = (rng.random(len(i)) > drop) / (1 - drop)      # 每次随机蒙住几个特征，免得只认死几个词
        z = np.add.reduceat(b[i] * keep, at[:-1]) / np.sqrt(size) + b[-1]
        d = (1 / (1 + np.exp(-z)) - (y[pick] * .96 + .02)) * w[pick]
        d /= w[pick].sum()
        g = np.r_[np.bincount(i, np.repeat(d / np.sqrt(size), size) * keep, SIZE), d.sum()] + l2 * b
        m, v = .9 * m + .1 * g, .99 * v + .01 * g * g
        b -= rate * (1 - .95 * t / (epochs * (n // batch))) * (m / (1 - .9 ** t)) / (np.sqrt(v / (1 - .99 ** t)) + 1e-8)
    return b


def save(b):
    scale = float(np.abs(b[:-1]).max()) / 127
    head = json.dumps({"bits": attention.BITS, "scale": round(scale, 6), "base": round(float(b[-1]), 4)}).encode()
    (HERE / "gate.bin").write_bytes(head + b"\n" + np.round(b[:-1] / scale).astype(np.int8).tobytes())
    attention._model = None


def report():
    kept = said("selftest.txt")
    yes, no = corpus.build()
    for title, a, b in (("整类没见过的", [r[3] for r in kept if r[0]], [r[3] for r in kept if not r[0]]),
                        ("搭的里没见过的", [s for k, s in yes if k in corpus.SELF_TEST], [s for k, s in no if k.removeprefix("wrap-") in corpus.SELF_TEST]),
                        ("考卷", load("exam_commands.txt"), load("exam_chatter.txt"))):
        a, b = (np.array([attention.score(s) for s in x]) for x in (a, b))
        print(title, "  ".join(f"[{t:+.1f}] 漏 {(a < t).mean():.1%} 误 {(b >= t).mean():.1%}" for t in (0, .5, 1, 1.5, 2)))


if __name__ == "__main__":
    rows = material()
    print(sum(r[1] for r in rows), "句口令，", sum(not r[1] for r in rows), "句不是")
    f = [np.array(attention.features(s)) for s, _, _ in rows]
    starts = np.r_[0, np.cumsum([len(x) for x in f])]
    y, w = np.array([r[1] for r in rows], np.float32), np.array([r[2] for r in rows], np.float32)
    save(np.mean([fit(np.concatenate(f), starts, y, w, seed=k) for k in range(SEEDS)], axis=0))
    if "--exam" in sys.argv:
        report()
