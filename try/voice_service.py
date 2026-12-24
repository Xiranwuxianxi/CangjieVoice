"""真的语音服务（server.VoiceService）里，说完一句到吩咐交出去要多久：不认声音 / CAM++ / ERes2Net，空闲和 CPU 占满，2 核和 4 核。
声音按真实速度一块块送进去。同时看识别出来的字变没变。voice_service.py 目录（campplus.onnx、eres2net.onnx）"""
import argparse, collections, multiprocessing as mp, os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np

SR = 16000
ORDERS = ["打开微信", "下一个", "往下翻", "关掉这个窗口", "暂停一下", "打开系统设置", "切到上一个标签页", "搜一下明天的天气", "回到桌面", "打开浏览器", "把这个窗口最大化", "点一下发送",
          "帮我在桌面上新建一个文件夹叫合同", "把这段话翻译成英文再发给王伟", "打开浏览器搜一下明天去上海的火车票", "把刚才那张截图发到工作群里面", "新建一个文档", "全屏播放", "刷新一下这个页面", "把亮度调高一点"]


ROUNDS = int(os.environ.get("ROUNDS", 3))
ORDERS = ORDERS[:int(os.environ.get("ORDERS", 99))]


def burn():
    while True:
        sum(i * i for i in range(10000))


def main():
    import psutil
    import attention, server, voices
    P = psutil.Process()
    td = tempfile.mkdtemp()
    a = argparse.Namespace(history_dir=td, no_history=True, barge_in=False, no_aec=True, out=os.path.join(td, "o.wav"), wav="", speed=1.15, threads=4, tts="auto", port=8911, config="", mic=None, brain=False)
    a.tts = server.engine.default_tts()
    svc = server.VoiceService(a)
    print("service up", round(svc.load_s, 1), "s, listens selectively:", svc.selective(), "early:", svc.early_vad is not None)

    def say(t):
        k, tts = next(iter(svc.voice.tts.items()))
        z = tts.generate(t, sid=svc.voice.sid[k], speed=1.0)
        x = np.asarray(z.samples, np.float32)
        n = int(len(x) * SR / z.sample_rate)
        x = np.interp(np.arange(n) * z.sample_rate / SR, np.arange(len(x)), x)
        on = np.flatnonzero(abs(x) > 0.02 * abs(x).max())
        return (x[on[0]:on[-1] + 1] * 0.3 / abs(x).max()).astype(np.float32)
    wav = {t: say(t) for t in ORDERS}
    took = collections.defaultdict(list)

    class Here(voices._Model):
        def ready(self): return True
    ready = {"none": voices.Voices(persist=False, model=Here(Path(td)))}
    for nm in ("campplus", "eres2net"):
        m0, t = P.memory_info().rss, time.perf_counter()
        f = (lambda x: np.ones(8, np.float32) / 8 ** .5) if sys.argv[1] == "toy" else voices._open(Path(sys.argv[1]) / f"{nm}.onnx", 0)
        f(np.zeros(SR, np.float32))
        print(nm, "load ms", round(1000 * (time.perf_counter() - t)), "memory +MB", round((P.memory_info().rss - m0) / 1e6))

        def timed(x, f=f, nm=nm):
            t = time.perf_counter(); e = f(x); took[nm].append(time.perf_counter() - t); return e
        v = voices.Voices(persist=False, model=Here(Path(td)), run=timed)
        v.act({"action": "enrol", "agree": True, "name": "试"})
        for s in voices.SAY:
            v.taking(say(s), s)
        assert v.on, v.asking
        ready[nm] = v
    ev, asr = [], []
    old_emit, old_rec = svc.emit, svc.recognize

    def emit(kind, **kw):
        if kind in ("user", "ignored", "echo"):
            ev.append((time.perf_counter(), kind, kw.get("text") or kw.get("why")))
        return old_emit(kind, **kw)

    def rec(x):
        t = time.perf_counter(); r = old_rec(x); asr.append(time.perf_counter() - t); return r
    svc.emit, svc.recognize = emit, rec
    r = np.random.default_rng(0)
    noise = lambda s: r.normal(0, 3e-4, int(s * SR)).astype(np.float32)      # noqa: E731

    def one(t):
        svc.gate = attention.Gate(); svc.interrupt.clear(); ev.clear()
        x = np.concatenate([noise(0.5), wav[t], noise(1.6)])
        end, t0, hit = int(0.5 * SR) + len(wav[t]), time.perf_counter(), None
        for k in range(0, len(x) - 512, 512):
            due = t0 + (k + 512) / SR
            time.sleep(max(0, due - time.perf_counter()))
            svc.process_chunk(x[k:k + 512])
        stop = time.perf_counter() + 6
        while not any(e[1] in ("user", "ignored") for e in ev) and time.perf_counter() < stop:
            time.sleep(0.01)
        for e in ev:
            if e[1] in ("user", "ignored"):
                return (e[0] - t0 - end / SR) * 1000, e[1], e[2]
        return None, "nothing", ""
    one(ORDERS[0]); one(ORDERS[1])
    cell, texts, cpu = collections.defaultdict(list), collections.defaultdict(collections.Counter), collections.defaultdict(list)
    cores = list(range(psutil.cpu_count()))
    pin = lambda p, use: p.cpu_affinity(use) if hasattr(p, "cpu_affinity") else None      # noqa: E731
    for rnd in range(ROUNDS):
        for n in (4, 2):
            use = cores[:n]
            pin(P, use)
            for busy in (False, True):
                ps = [mp.Process(target=burn, daemon=True) for _ in range(n if busy else 0)]
                for q in ps:
                    q.start(); pin(psutil.Process(q.pid), use)
                time.sleep(2 if busy else 0.3)
                names = list(ready); names = names[rnd:] + names[:rnd]
                for nm in names:
                    svc.voices = ready[nm]
                    c0, w0 = sum(P.cpu_times()[:2]), time.perf_counter()
                    asr.clear()
                    for t in ORDERS:
                        ms, kind, got = one(t)
                        cell[n, busy, nm].append(ms if ms is not None else np.nan)
                        texts[t][nm, kind, got] += 1
                    cpu[n, busy, nm].append((sum(P.cpu_times()[:2]) - c0) / len(ORDERS))
                    cell[n, busy, nm, "asr"] += [1000 * v for v in asr]
                for q in ps:
                    q.terminate()
                print("round", rnd, n, "cores", "busy" if busy else "idle", "done", flush=True)
    print("\nend of speech -> order handed over, ms (0.3 s of it is the pause that ends a sentence)")
    for n in (4, 2):
        for busy in (False, True):
            for nm in ready:
                v, s = np.array(cell[n, busy, nm]), np.array(cell[n, busy, nm, "asr"])
                d = np.nanmedian(v - np.array(cell[n, busy, "none"]))
                print(f"  {n} cores {'busy' if busy else 'idle'} {nm:9}: p50 {np.nanmedian(v):.0f} p95 {np.nanquantile(v, .95):.0f} n {len(v)} missing {int(np.isnan(v).sum())}; same order vs none {d:+.0f}; recognizer p50 {np.median(s):.0f} p95 {np.quantile(s, .95):.0f}; process CPU per order {1000 * np.mean(cpu[n, busy, nm]):.0f} ms")
    for nm, v in took.items():
        print("one voice check", nm, f"p50 {1000 * np.median(v):.0f} p95 {1000 * np.quantile(v, .95):.0f} ms, n {len(v)}")
    diff = 0
    for t, c in texts.items():
        by = collections.defaultdict(set)
        for (nm, kind, got), k in c.items():
            by[nm].add((kind, got))
        same = by["none"] == by["campplus"] == by["eres2net"]
        diff += not same
        print(" ", "same" if same else "DIFFERENT", t, dict(c) if not same else sorted(by["none"]))
    print("orders whose recognized text or outcome differs with a voice check:", diff, "of", len(texts))


if __name__ == "__main__":
    main()
