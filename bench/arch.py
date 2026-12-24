"""几种架构做同一批事，比谁又快又准：

    python bench/arch.py --archs old,new,shots,video --repeat 2 [--only 填表提交] [--jobs 3] [--out 结果.jsonl]

  old    以前的做法：先在本机办，不够再看图；截一张、做一轮
  new    现在的做法：old + 干活时一直看着屏幕、点之前核对位置没变
  shots  纯看图循环：每轮都截图问模型，不走本机捷径（多数开源替代品的做法）
  video  全程看视频：每轮都把这段时间的画面当视频一起发，不走本机捷径（往 Skydive 靠）
  new-watch   从 new 里拿掉“一直看着屏幕”，看它到底有没有用

用设置里填的对话模型，会花模型的钱（一件事大约 1–6 次请求）。"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import again  # noqa: E402
import hard  # noqa: E402
import sim  # noqa: E402
import tasks  # noqa: E402
from desktop import watch  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner  # noqa: E402
from desktop.ocr import ScreenReader  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
import settings_store  # noqa: E402

LIMIT_S = 45.0


class AllVideo(watch.ScreenWatch):
    """每轮都带上这段时间的画面，不管有没有一闪而过的东西。"""

    def clip(self, at, most=6):
        shots = self.since(at)
        step = max(1, -(-len(shots) // most))
        return [s.view for s in shots[::step]]


def planner(chat: dict) -> DeepSeekFlashPlanner:
    return DeepSeekFlashPlanner(DeepSeekConfig(api_key=chat["api_key"], base_url=chat["base_url"].rstrip("/"), model=chat["model"], thinking="disabled", vision=True,
                                               annotate_som=True, image_format="auto", max_image_side=1800, jpeg_quality=60))


def runner(arch: str, app, chat: dict, reader) -> DesktopRunner:
    base = arch.split("-")[0]
    local = base in ("old", "new")
    r = DesktopRunner(sim.SimBackend(app, parallel=base != "old"), planner(chat), mode="drive", instant=local, max_rounds=20, max_history=24, input_guard_ms=0,
                      text_first="page" if local else "off", cursor=False, prefetch=local, frame_cache_ms=1200)
    r.aimer.reader = reader
    r.can_talk = True
    r.keeps_watching = base in ("new", "video") and "-watch" not in arch
    if base in ("new", "video"):
        r.hold_s = 0.0
    r.planner.warm()
    return r


def one(arch: str, name: str, make, said: str, chat: dict, reader) -> dict:
    app = make()
    r = runner(arch, app, chat, reader)
    if arch.startswith(("old", "new")):      # 真用的时候，他一开口就在认这一屏了
        r.look_ahead()
        app.t0 = time.monotonic()
        r.invalidate_frame()
    stop = threading.Timer(LIMIT_S, r.cancel.set)
    stop.daemon = True
    stop.start()
    t = time.perf_counter()
    try:
        rep = r.run(said)
        if rep.route == "instant" and any(x.status == "error" for x in rep.results):      # 真用时也是这样：本机捷径没成，告诉模型哪里没成，让它看着屏幕办
            why = next(x.detail for x in rep.results if x.status == "error")
            rep = r.run(said, use_instant=False, initial_history=[f"本地快通道尝试「{said}」失败：{why[:55]}。请反思目标是网站、文件还是其他任务，切勿重复失败命令。"])
        err = "；".join(rep.errors)[:160]
    except Exception as e:  # noqa: BLE001
        rep, err = None, f"{type(e).__name__}: {e}"[:160]
    took = time.perf_counter() - t
    stop.cancel()
    time.sleep(0.05)
    timing = rep.timing if rep else {}
    acts = [x for x in (rep.results if rep else []) if x.command.is_write and x.status == "executed"]
    out = {"arch": arch, "task": name, "ok": bool(app.ok()) and not app.bad, "bad": app.bad, "s": round(took, 2), "first_s": None if not acts else round(timing.get("first_action_ms", 0) / 1000, 2),
           "rounds": rep.rounds if rep else 0, "acts": len(acts), "tokens": sum(int((x.get("usage") or {}).get("total_tokens") or 0) for x in timing.get("rounds", [])),
           "route": rep.route if rep else "", "done": ((rep.done if rep else "") or "")[:60], "err": err, "watched": timing.get("watched"),
           "steps": [f"{x.command.to_dsl()[:50]} → {x.status} {x.detail[:40]}" for x in (rep.results if rep else [])][:30]}
    r.close()
    r.planner.close()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archs", default="old,new")
    ap.add_argument("--only", default="")
    ap.add_argument("--set", default="tasks", choices=("tasks", "hard", "again"), help="hard：八件要动脑子的；again：来回点和要点很多下的")
    ap.add_argument("--model", default="", help="临时换个型号比一比，不改设置")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    chat = settings_store.SettingsStore(settings_store.default_config_path()).get("chat")
    if not chat.get("api_key"):
        sys.exit("设置里还没填对话模型的 API Key")
    chat = {**chat, "model": a.model or chat["model"]}
    todo = {"hard": hard, "again": again}.get(a.set, tasks).TASKS
    reader = ScreenReader()
    reader.warm()
    jobs = [(arch, n, mk, said) for _ in range(a.repeat) for n, mk, said in todo if not a.only or n in a.only.split(",") for arch in a.archs.split(",")]
    for _, mk, _said in todo:      # 画图库第一次取名字不能好几个线程一起来：先挨个画一遍
        sim.draw(mk().items())
    lock, rows = threading.Lock(), []

    def go(j):
        d = one(*j, chat, reader)
        with lock:
            rows.append(d)
            print(("✓" if d["ok"] else "✗"), d["arch"].ljust(10), d["task"], f"{d['s']}s 第一下 {d['first_s']}s {d['rounds']} 轮 {d['tokens']} tok", d["bad"], d["err"], "｜", d["done"], flush=True)
            if a.out:
                with open(a.out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(d, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(go, jobs))
    summary(rows)


def summary(rows) -> None:
    print("\n架构        做成      闯祸  用时中位  第一下中位  轮数  tokens/件")
    for arch in dict.fromkeys(r["arch"] for r in rows):
        g = [r for r in rows if r["arch"] == arch]
        first = [r["first_s"] for r in g if r["first_s"] is not None]
        print(f"{arch:<10} {sum(r['ok'] for r in g):>3}/{len(g):<4} {sum(bool(r['bad']) for r in g):>3}  {st.median(r['s'] for r in g):>7.2f}s {st.median(first) if first else 0:>8.2f}s "
              f"{st.mean(r['rounds'] for r in g):>6.1f} {st.mean(r['tokens'] for r in g):>9.0f}")


if __name__ == "__main__":
    main()
