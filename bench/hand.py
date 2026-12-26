"""手跟不跟得上画面：东西挪了、被盖了、自己在走，点中多少、点错多少、从画面变到手到位多久、占多少 CPU。

    python bench/hand.py [click|late|drag|chase|cover|align|avoid|daily|track] [--n 40] [--out 结果.json]

全在假屏幕上（tests/hand_world.py），不碰真鼠标、不联网、不问模型：“模型”是照它看到的那张画面写一行命令的替身，想多久是给定的。
要跟改之前比，把 bench/hand.py、tests/hand_world.py 放进旧代码里照样跑。"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import numpy as np  # noqa: E402
import hand_world as hw  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

THINK_S = 0.35      # 替身想多久；报总时间时照真的 1.8 秒算
REAL_S = 1.8


def runner(world, answer, think=THINK_S, rounds=5, cursor=True):
    from desktop.cursor import CursorConfig, VirtualCursor, _OverlayBase
    p = FakePlanner(answer)
    old = p.stream

    def stream(req):
        got = old(req)      # 照这一刻看到的画面答，想完才说出来
        time.sleep(think)
        return got
    p.stream = stream
    r = DesktopRunner(world, planner=p, mode="drive", instant=False, input_guard_ms=0, max_rounds=rounds, text_first="off", confirm=lambda *_: True,
                      cursor=VirtualCursor(CursorConfig(), overlay=_OverlayBase()) if cursor else False)
    r.keeps_watching = True
    return r, p


def one_click(seed, kind, late=False):
    """他要点某一行的按钮；模型想着的时候（late：手已经在路上了）画面变了。"""
    w, goal, change = hw.scene(seed, kind)
    asked, changed = [], []

    def turn():
        changed.append(w.now())
        change()

    def answer(req):
        asked.append(w.now())
        if w.log:
            return 'done "点了。"\n'
        at = w.middle(goal)
        if at is None or w.under(*at) is not goal:
            return 'done "看不到它了。"\n'
        if len(asked) == 1 and kind != "没变":
            w.later(THINK_S + 0.05 + 0.05 * float(w.rng.random()) if late else THINK_S * 0.6, turn)
        return f"click {hw.norm(at)}\n"
    r, _ = runner(w, answer)
    r.run("点一下那个按钮")
    first = w.log[0] if w.log else None
    hit = first is not None and first.hit == goal.name
    return {"hit": hit, "wrong": first is not None and not hit, "none": first is None, "asks": len(asked),
            "one": hit and first.t < (asked[1] if len(asked) > 1 else 1e9),
            "ms": (first.t - changed[0]) * 1000 if hit and changed and first.t > changed[0] else None,
            "click_ms": (first.t - asked[0] - THINK_S) * 1000 if first is not None else None}


def summary(rows):
    n = len(rows)
    ms = [r["ms"] for r in rows if r["ms"] is not None and r["hit"]]
    return {"次数": n, "点中": sum(r["hit"] for r in rows) / n, "点错": sum(r["wrong"] for r in rows) / n, "没点": sum(r["none"] for r in rows) / n,
            "不用再问就点中": sum(r["one"] for r in rows) / n, "问了几次": st.mean(r["asks"] for r in rows), "变了到点下去毫秒": round(st.median(ms)) if ms else None,
            "说完到点下去毫秒": round(st.median(r["click_ms"] for r in rows if r["click_ms"] is not None)) if any(r["click_ms"] is not None for r in rows) else None}


def clicks(n, late=False):
    out = {}
    for k in hw.KINDS[1 if late else 0:]:
        out[k] = summary([one_click(s, k, late) for s in range(n)])
        print(("路上 " if late else "想着 ") + k, json.dumps(out[k], ensure_ascii=False), flush=True)
    return out


PARTS = {"click": lambda n: clicks(n), "late": lambda n: clicks(n, True)}

if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("parts", nargs="*", default=list(PARTS))
    a.add_argument("--n", type=int, default=12)
    a.add_argument("--out")
    a = a.parse_args()
    got = {p: PARTS[p](a.n) for p in a.parts or PARTS}
    if a.out:
        Path(a.out).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
