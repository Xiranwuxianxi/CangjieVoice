"""手跟不跟得上画面：东西挪了、被盖了、自己在走，点中多少、点错多少、从画面变到手到位多久、占多少 CPU。

    python bench/hand.py [click|late|drag|chase|cover] [--n 40] [--out 结果.json]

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

try:
    import desktop.chase  # noqa: F401
    CHASE = True
except ImportError:
    CHASE = False
THINK_S = 0.35      # 替身想多久；报总时间时照真的 1.8 秒算
REAL_S = 1.8


def runner(world, answer, think=None, rounds=5, cursor=True):
    from desktop.cursor import CursorConfig, VirtualCursor, _OverlayBase
    p = FakePlanner(answer)
    old = p.stream

    def stream(req):
        got = old(req)      # 照这一刻看到的画面答，想完才说出来
        time.sleep(THINK_S if think is None else think)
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


def one_drag(seed, kind):
    """把左边的文件拖进右边的文件夹；想着的时候、拖到半路画面变了。"""
    w, f, home, change = hw.drag_scene(seed, kind)
    rng = np.random.default_rng(seed + 9)
    asked, changed, spot = [], [], []

    def turn():
        changed.append(w.now())
        change()
    press = w._press

    def grabbed(x, y):
        if kind.startswith(("半路", "自己")):
            w.later(0.1 + 0.15 * float(rng.random()), turn)
        return press(x, y)
    w._press = grabbed

    def answer(req):
        asked.append(w.now())
        if w.log:
            return 'done "放好了。"\n'
        if kind == "想着就挪了" and len(asked) == 1:
            w.later(THINK_S * 0.5, turn)
        spot[:] = [w.middle(home)]
        return f"drag {hw.norm(w.middle(f))} {hw.norm(spot[0])}\n"
    was = (f.x, f.y)
    r, _ = runner(w, answer)
    t0 = time.perf_counter()
    r.run("把这个文件放进那个文件夹")
    d = w.log[0] if w.log else None
    back = d is not None and max(abs(f.x - was[0]), abs(f.y - was[1])) < 12
    want = home.name if kind != "自己让开" else None
    good = d is not None and d.hit == f.name and (d.onto == want if want else max(abs(d.x - spot[0][0]), abs(d.y - spot[0][1])) < 6)
    return {"hit": good and kind != "半路弹窗", "wrong": d is not None and not good and not back, "none": back or d is None, "asks": len(asked), "one": good and len(asked) <= 2,
            "ms": (d.t - changed[0]) * 1000 if good and changed else None, "click_ms": (d.t - asked[0] - THINK_S) * 1000 if d is not None else None}


def drags(n):
    out = {}
    for k in hw.DRAGS:
        out[k] = summary([one_drag(s, k) for s in range(n)])
        print("拖动 " + k, json.dumps(out[k], ensure_ascii=False), flush=True)
    return out


def one_chase(seed, kind, speed):
    """点一下正在走的那个。模型照它看到的那一刻指位置，想完了东西已经走开。没有 chase 的旧代码就照位置点。"""
    w, goal = hw.moving_scene(seed, kind, speed)
    asked = []

    def answer(req):
        asked.append(w.now())
        if w.log or len(asked) > 5:
            return 'done "点了。"\n'
        return f'{"chase" if CHASE else "click"} {hw.norm(w.middle(goal, w.seen_at))} "球"\n'
    r, _ = runner(w, answer)
    cpu = time.process_time()
    rep = r.run("点一下那个会动的球")
    cpu = time.process_time() - cpu
    first = w.log[0] if w.log else None
    hit = first is not None and first.hit == goal.name
    return {"hit": hit, "wrong": first is not None and not hit, "none": first is None, "asks": len(asked), "one": hit and len(asked) <= 2, "ms": None,
            "click_ms": (first.t - asked[0] - THINK_S) * 1000 if first is not None else None, "why": [x.detail for x in rep.results], "cpu": cpu}


def chases(n):
    out = {}
    for k in hw.MOVES:
        for speed in (120, 300, 600):
            rows = [one_chase(s, k, speed) for s in range(n)]
            out[f"{k} {speed}"] = summary(rows)
            print(f"追着点 {k} 一秒{speed}点", json.dumps(out[f"{k} {speed}"], ensure_ascii=False), flush=True)
    return out


def one_shade(seed, kind, speed, secs=4):
    """罩住：光标离它中心多远、有多少时间压在它身上。"""
    w, goal = hw.moving_scene(seed, kind, speed)
    asked, cpu = [], []

    def answer(req):
        asked.append(1)
        if len(asked) > 1:
            return "wait 1\n" if len(asked) < 4 else 'done "好了。"\n'
        return f'cover {hw.norm(w.middle(goal, w.seen_at))} "球" {secs}\n'
    r, _ = runner(w, answer)
    rep = r.run("把鼠标罩在那个会动的球上")
    e = (rep.extra.get("errands") or [{}])[0]
    off, on = [], 0
    start = next((t for t, *_ in w.paths), None)
    if start is None:
        return None
    i = 0
    for t in np.arange(start + 0.3, start + secs - 0.3, 0.005):      # 每 5 毫秒对一次：那一刻光标在哪、它在哪
        while i + 1 < len(w.paths) and w.paths[i + 1][0] <= t:
            i += 1
        gx, gy = w.middle(goal, t)
        off.append(max(abs(gx - w.paths[i][1]), abs(gy - w.paths[i][2])))
        on += off[-1] <= goal.size[0] / 2
    return {"离中心": st.median(off), "压着": on / len(off), "looks": e.get("looks", 0) / max(0.1, e.get("s", 1)), "cpu": e.get("cpu_ms", 0) / 10 / max(0.1, e.get("s", 1))}


def shades(n):
    out = {}
    for k in hw.MOVES[:-1]:
        for speed in (120, 300, 600):
            rows = [x for x in (one_shade(s, k, speed) for s in range(n)) if x]
            out[f"{k} {speed}"] = {a: round(st.mean(x[a] for x in rows), 3) for a in rows[0]} if rows else None
            print(f"罩住 {k} 一秒{speed}点", json.dumps(out[f"{k} {speed}"], ensure_ascii=False), flush=True)
    return out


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


PARTS = {"click": lambda n: clicks(n), "late": lambda n: clicks(n, True), "drag": drags, "chase": chases, "cover": shades}

if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("parts", nargs="*", default=list(PARTS))
    a.add_argument("--n", type=int, default=12)
    a.add_argument("--out")
    a = a.parse_args()
    got = {p: PARTS[p](a.n) for p in a.parts or PARTS}
    if a.out:
        Path(a.out).write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
