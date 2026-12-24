"""旧版和新版在同一台机器上轮流量，看新版有没有变慢、变重、变听不懂。用法：compare.py 旧版文件夹 新版文件夹
只提醒，不拦：比旧版明显差（超出这台机器自己的起伏）才在运行结果里写一条提醒，退出码都是 0。
旧版太老、哪一步跑不了，就写“没得比”，也不算失败。
云端的机器有快有慢，所以只比同一台机器上的两版，不拿绝对数字说事。"""
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(HERE / "stub")}
# 名字，叫什么，单位，小数几位，至少差多少、至少差几成，才值得说
WHAT = [("text", "说完一句，到认出字", "毫秒", 0, 40, .10), ("sound", "交来一句话，到出第一声", "毫秒", 0, 40, .12), ("start", "打开，到能听", "秒", 1, .5, .08),
        ("idle", "没人说话时的 CPU（占一个核）", "%", 1, .8, .12), ("memory", "内存（语音服务加大脑）", "MB", 0, 40, .05)]
SAY = ["打开记事本", "帮我把这个文件改名成会议记录", "明天早上八点提醒我开会", "把这个窗口放到左边", "今天下午三点在会议室见", "搜一下明天的天气"]      # 别放“声音小一点”：语音服务自己会答话，把下一句搅了
PREPARE = """
import sys, numpy as np, engine, talk
v = talk.Voice(engine.default_tts(), 2, None); engine.make_asr(2)
out = {}
for i, s in enumerate(sys.argv[2:]):
    x = v.say(s, 1.0)
    x = np.interp(np.arange(0, len(x), v.sr / 16000), np.arange(len(x)), x)
    out[str(i)] = (x[:np.flatnonzero(np.abs(x) > .008)[-1] + 1] * .5).astype(np.float32)      # 停在最后出声的地方
np.savez(sys.argv[1], **out)
"""
MODELS = "import first_run; m = first_run.Models(); m._run(); assert m.ready(), m.error"
# 有的版本第一次打开后会在后台备好一份载得快的模型：先替它备好，量的是平常那种打开
READY = """
import engine, talk
engine.make_asr(2); talk.Voice(engine.default_tts(), 2, None)
try:
    import warmcopy
except ImportError:
    raise SystemExit
for f in warmcopy._wanted:
    warmcopy.build(f)
"""
PAPERS = ["singles", "daily", "dialogues", "negatives", "holdout"]
RANK = ["HARM", "wrong", "model", "ok"]
ROOM = itertools.count()
CALL = {"HARM": "办错而且收不回来", "wrong": "办错", "model": "本可以马上办，却去问模型", "ok": "对"}


class NoGo(Exception):
    """没得比，和为什么。"""


def run(tree, code, *args, timeout=600):
    """在那一版里跑几行。返回错在哪；没错是空的。"""
    try:
        got = subprocess.run([sys.executable, "-c", code, *args], cwd=tree, env=ENV, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return type(e).__name__
    return "" if got.returncode == 0 else (got.stderr.strip().splitlines() or ["没说为什么"])[-1][:200]


def middle(xs):
    xs = sorted(xs)
    n = len(xs) // 2
    return xs[n] if len(xs) % 2 else (xs[n - 1] + xs[n]) / 2


def worse(old, new, least, part):
    """新的每一次都比旧的每一次差，中间那个数也差得够多，才算。只有一两次差，多半是机器自己在晃。"""
    gap = middle(new) - middle(old)
    return min(new) > max(old) and gap > max(least, part * middle(old))


def table(runs):
    """每样东西一行，和要提醒的话。runs：{"old": [一次的结果…], "new": […]}"""
    rows, tell = [], []
    good = {k: [r for r in v if "error" not in r] for k, v in runs.items()}
    if len(good["old"]) < 2:
        return rows, tell
    if len(good["new"]) < 2 <= len(good["old"]):
        why = next((r["error"] for r in runs["new"] if "error" in r), "")
        return rows, [f"新版跑不起来（旧版可以）：{why}"]
    for key, name, unit, places, least, part in WHAT:
        old, new = ([r[key] for r in good[k] if r.get(key) is not None] for k in ("old", "new"))
        if len(old) < 2 or len(new) < 2:
            rows.append((name, "没量到" if len(old) < 2 else f"{middle(old):.{places}f} {unit}", "没量到" if len(new) < 2 else f"{middle(new):.{places}f} {unit}", "", "比不了"))
            if len(old) >= 2 and good["new"]:
                tell.append(f"{name}：旧版量得到，新版量不到")
            continue
        sway = max(max(old) - min(old), max(new) - min(new))
        said = "差不多"
        if worse(old, new, least, part):
            said = "**变差了**"
            tell.append(f"{name}：{middle(old):.{places}f} → {middle(new):.{places}f} {unit}")
        elif worse(new, old, least, part):
            said = "变好了"
        rows.append((name, f"{middle(old):.{places}f} {unit}", f"{middle(new):.{places}f} {unit}", f"±{sway / 2:.{places or 1}f}", said))
    got = {k: sum(bool(x) for r in good[k] for x in r.get("heard", [])) / max(1, sum(len(r.get("heard", [])) for r in good[k])) for k in good}
    if good["old"] and good["new"]:
        lost = got["new"] < got["old"] - .15
        rows.append(("说的话有没有听到", f"{got['old']:.0%}", f"{got['new']:.0%}", "", "**变差了**" if lost else "差不多"))
        if lost:
            tell.append(f"说的话有没有听到：{got['old']:.0%} → {got['new']:.0%}")
    return rows, tell


def sit(tree, papers, name, plat, lines):
    """在 tree 那一版上考这几行。返回 {行: 哪一等}；没考成返回 None。"""
    room = Path(tree) / "tests" / f"speed-exam-{next(ROOM)}"      # 考场得在那一版的 tests 里：考官照自己的位置找程序
    try:
        room.mkdir(parents=True)
        for f in ("run.py", "world.py"):
            shutil.copy(papers / f, room / f)
        (room / f"{name}.txt").write_text("\n".join(lines) + "\n", "utf-8")
        out = subprocess.run([sys.executable, "-W", "ignore", str(room / "run.py"), name, plat], capture_output=True, encoding="utf-8", errors="replace", timeout=280, env=ENV)
        got = json.loads(out.stdout.strip().splitlines()[-1])
        bad = {(front, trace.split(" → ")[0]): grade for grade, front, trace in got["bad"]}
    except (subprocess.SubprocessError, ValueError, IndexError, KeyError, TypeError, OSError):
        return None
    finally:
        shutil.rmtree(room, ignore_errors=True)
    return {x: bad.get((x.split("|", 3)[1], x.split("|", 3)[2].split("=>")[0]), "ok") for x in lines}


def exams(old, new, plat):
    """新版考全部；它没答对的那几句，再让两版各考一遍：旧版对、新版两遍都不对的才算退步。"""
    papers, jobs = Path(new) / "tests" / "spoken", []
    for name in PAPERS:
        lines = [x for x in (papers / f"{name}.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#"]
        parts = max(1, len(lines) // 170)
        jobs += [(name, lines[i::parts]) for i in range(parts)]
    where = "linux" if plat.startswith("linux") else "win"
    on = lambda name: where if where == "win" or name == "daily" else "mac"      # noqa: E731 Linux 那台顺便把 Mac 的考了
    with ThreadPoolExecutor(os.cpu_count() or 2) as pool:
        got = list(pool.map(lambda j: (j[0], sit(new, papers, j[0], on(j[0]), j[1])), jobs))
        marks = {name: {} for name in PAPERS}
        broken = sorted({name for name, g in got if g is None})
        for name, g in got:
            marks[name].update(g or {})
        redo = [(name, [x for x, g in marks[name].items() if g != "ok"]) for name in PAPERS]
        redo = [(n, x) for n, x in redo if x]
        again = dict(zip([n for n, _ in redo], pool.map(lambda j: (sit(new, papers, j[0], on(j[0]), j[1]), sit(old, papers, j[0], on(j[0]), j[1])), redo)))
    rows, tell, lost = [], [f"大白话考卷 {n}：新版考不下来" for n in broken], []
    for name in PAPERS:
        mine, his = again.get(name, ({}, {}))
        ok = sum(g == "ok" for g in marks[name].values())
        back = [(x, his[x], mine[x]) for x in (mine or {}) if his and RANK.index(mine[x]) < RANK.index(his[x])]
        lost += back
        note = "旧版考不了这份，没得比" if his is None else f"**退步 {len(back)} 句**" if back else "没有退步"
        rows.append((name, f"{ok} / {len(marks[name])}", note))
    if lost:
        tell.append(f"大白话考卷有 {len(lost)} 句旧版对、新版不对" + ("，其中有办错而且收不回来的" if any(m == "HARM" for *_, m in lost) else ""))
    return rows, tell, lost


def once(tree, waves, box, n):
    out = Path(box) / f"{n}.json"
    if not (Path(tree) / "server.py").is_file():
        return {"error": "没有 server.py"}
    with open(Path(box) / f"{n}.log", "w", encoding="utf-8") as log:
        p = subprocess.Popen([sys.executable, str(HERE / "card.py"), str(waves), str(out)], cwd=tree, env=ENV, stdout=log, stderr=log)
        try:
            p.wait(200)
        except subprocess.TimeoutExpired:
            p.kill()
    time.sleep(1)
    if out.is_file():
        return json.loads(out.read_text("utf-8"))
    return {"error": "中途退出了：" + (Path(box) / f"{n}.log").read_text("utf-8", "replace")[-160:].replace("\n", " ")}


def report(rows, marks, lost, tell, about, cannot):
    out = ["## 和旧版比一比", "", about, "", *(f"- 没得比：{c}" for c in cannot), *(f"- ⚠️ {t}" for t in tell)]
    if not tell:
        out.append("比得了的都没有明显变差。" if cannot else "没有明显变差的地方。")
    if rows:
        out += ["", "| 量什么 | 旧版 | 新版 | 机器自己的起伏 | 结果 |", "|---|---|---|---|---|", *("| " + " | ".join(r) + " |" for r in rows)]
    if marks:
        out += ["", "| 大白话考卷 | 新版答对 | 和旧版比 |", "|---|---|---|", *("| " + " | ".join(r) + " |" for r in marks)]
    if lost:
        out += ["", "<details><summary>退步的句子</summary>", "", *(f"- {x.split('|', 3)[2]}：旧版{CALL[a]}，新版{CALL[b]}" for x, a, b in lost[:40]), "", "</details>"]
    return "\n".join(out) + "\n"


def compare(old, new, minutes):
    box, cannot = tempfile.mkdtemp(), []
    waves = Path(box) / "say.npz"
    for tree in (new, old):
        subprocess.run([sys.executable, "-m", "compileall", "-q", tree], stdout=subprocess.DEVNULL)
        bad = run(tree, MODELS)
        if bad and tree == new:
            raise NoGo(f"新版的语音模型没准备好（{bad}）")
        if bad:
            cannot.append(f"旧版的语音模型没准备好，它可能跑不起来（{bad}）")
    bad = run(old, PREPARE, str(waves), *SAY) and run(new, PREPARE, str(waves), *SAY)      # 两版听同一份录音；顺便把模型读进内存，头一次不吃亏
    if bad:
        raise NoGo(f"录音没做出来（{bad}）")
    for tree in (old, new):
        run(tree, READY)      # 备不成也照样比：那就是没备好的样子
    marks, tell2, lost = exams(old, new, sys.platform)
    runs, began, n = {"old": [], "new": []}, time.time(), 0
    for which in ("old", "new", "new", "old") * 2:      # 轮流来：机器越跑越热、越跑越慢也不偏向谁
        if len(runs["old"]) == len(runs["new"]) and n >= 4 and time.time() - began > minutes * 60:
            break
        if any(len(v) >= 2 and all("error" in r for r in v) for v in runs.values()):      # 有一版就是跑不起来：不用再等了
            break
        runs[which].append(once(old if which == "old" else new, waves, box, n))
        print(which, json.dumps(runs[which][-1], ensure_ascii=False), flush=True)
        n += 1
    if sum("error" not in r for r in runs["old"]) < 2:
        cannot.append("旧版在这台机器上跑不起来，快慢没得比（" + next((r["error"] for r in runs["old"] if "error" in r), "") + "）")
    if any("旧版考不了" in r[-1] for r in marks):
        cannot.append("旧版太老，考不了大白话考卷")
    rows, tell = table(runs)
    import psutil
    about = f"{'Windows' if os.name == 'nt' else 'Linux'}，{psutil.cpu_count(False) or '?'} 个真核；两版轮流各跑了 {len(runs['old'])} 次。数字是中间那一次的，只能和同一行的比。"
    return report(rows, marks, lost, tell + tell2, about, cannot), tell + tell2


def main(old, new, minutes=6.0):
    try:
        text, tell = compare(str(Path(old).resolve()), str(Path(new).resolve()), minutes)
    except Exception as e:  # noqa: BLE001 —— 这份检查只提醒：它自己出了岔子，也不能把别人的合并请求标红
        why = str(e) if isinstance(e, NoGo) else f"这份检查自己出了岔子，{type(e).__name__}: {e}"
        text, tell = f"## 和旧版比一比\n\n没得比：{why}\n", []
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    for t in tell:
        print("::warning title=比旧版差::" + t.replace("%", "%25").replace("\r", " ").replace("\n", " "))


if __name__ == "__main__":
    main(*sys.argv[1:3])
