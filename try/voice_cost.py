"""声纹试验：花多少时间和内存。voice_cost.py 模型目录"""
import glob, os, platform, subprocess, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import psutil
import engine
import sherpa_onnx as so

P = psutil.Process()
mb = lambda: P.memory_info().rss / 1e6
priv = lambda: getattr(P.memory_info(), "private", P.memory_info().rss) / 1e6
SR = 16000


def cpu():
    try:
        if os.name == "nt":
            return subprocess.run(["powershell", "-c", "(Get-CimInstance Win32_Processor | select -First 1).Name"], capture_output=True, text=True).stdout.strip()
        return next(l.split(":")[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name"))
    except Exception as e:
        return repr(e)


def single():
    """单线程纯计算的一把尺子：同样的活在别的机器上跑一遍就能换算"""
    x = np.random.default_rng(0).normal(size=(256, 256)).astype(np.float32)
    t = time.perf_counter()
    s = 0
    for i in range(3_000_000):
        s += i * i % 7
    return time.perf_counter() - t


def q(v):
    v = np.array(v) * 1000
    return f"{np.median(v):.0f}/{np.quantile(v, .95):.0f}"


def emb(ex, x):
    s = ex.create_stream()
    s.accept_waveform(SR, x)
    s.input_finished()
    return ex.compute(s)


print("##", platform.platform(), "|", cpu(), "| logical", psutil.cpu_count(), "| pure-python loop", round(single(), 3), "s")
v = engine.make_tts("matcha-zh-en")
SAY = {1: ["停", "往下", "打开微信", "下一个", "点发送", "往上翻", "关掉它", "暂停一下"], 2: ["把声音调小一点", "现在几点了呀", "打开系统设置", "切到上一个标签页", "搜一下明天天气", "把这个窗口关掉"],
       4: ["把这段话翻译成英文再发给王伟", "帮我在桌面上新建一个文件夹叫合同", "打开浏览器搜一下明天去上海的火车票", "把刚才那张截图发到工作群里面"]}
wav = {}
for k, ss in SAY.items():
    wav[k] = []
    for s in ss:
        a = v.generate(s, sid=0, speed=1.0)
        x = np.asarray(a.samples, np.float32)
        n = int(len(x) * SR / a.sample_rate)
        wav[k].append(np.interp(np.arange(n) * a.sample_rate / SR, np.arange(len(x)), x).astype(np.float32))
del v
fix = {k: np.resize(np.concatenate(w), int(k * SR)) for k, w in wav.items()}
rec = engine.make_asr(2)
print("recognizer", rec.describe())
for w in wav.values():
    rec.transcribe_raw(w[0])
alone = {k: [] for k in wav}
for _ in range(8):
    for k, ws in wav.items():
        for x in ws:
            t = time.perf_counter()
            rec.transcribe_raw(x)
            alone[k].append(time.perf_counter() - t)
print("recognizer alone, ms median/p95:", {k: q(x) for k, x in alone.items()}, "mean clip s", {k: round(np.mean([len(x) for x in ws]) / SR, 2) for k, ws in wav.items()})
for path in sorted(glob.glob(sys.argv[1] + "/*.onnx")):
    nm = os.path.basename(path)
    if "vad" in nm:
        continue
    for th, prov in ((1, engine._cpu()), (2, engine._cpu())):
        m0, p0, t = mb(), priv(), time.perf_counter()
        try:
            ex = so.SpeakerEmbeddingExtractor(so.SpeakerEmbeddingExtractorConfig(model=path, num_threads=th, provider=prov))
        except Exception as e:
            print(nm, "failed", e)
            break
        load = time.perf_counter() - t
        m1 = mb()
        emb(ex, fix[2])
        row, cpu_ms = {}, {}
        for k in (1, 2, 4):
            ts, c0 = [], P.cpu_times()
            for _ in range(60):
                t = time.perf_counter()
                emb(ex, fix[k])
                ts.append(time.perf_counter() - t)
            c1 = P.cpu_times()
            row[k], cpu_ms[k] = q(ts), round((c1.user + c1.system - c0.user - c0.system) / 60 * 1000)
        m2, p2 = mb(), priv()
        # 和识别同时跑：识别慢了多少；断句还要再等 0.18 秒静音，这段时间里做不做得完
        both, done, extra, extra_noearly = {k: [] for k in wav}, {k: [] for k in wav}, [], []
        for _ in range(8):
            for k, ws in wav.items():
                for i, x in enumerate(ws):
                    got = {}
                    t = time.perf_counter()
                    h = threading.Thread(target=lambda: (emb(ex, x), got.update(e=time.perf_counter() - t)))
                    h.start()
                    rec.transcribe_raw(x)
                    a = time.perf_counter() - t
                    h.join()
                    both[k].append(a)
                    done[k].append(got["e"])
                    base = np.median(alone[k][i::len(ws)])
                    extra.append(max(0.18, a, got["e"]) - max(0.18, base))
                    extra_noearly.append(max(a, got["e"]) - base)
        c0, t = P.cpu_times(), time.perf_counter()
        time.sleep(5)
        c1 = P.cpu_times()
        print(f"{nm} threads {th}: file {os.path.getsize(path) / 1e6:.0f} MB load {load * 1000:.0f} ms, memory +{m1 - m0:.0f} MB loaded, +{m2 - m0:.0f} MB after use (private +{p2 - p0:.0f}); "
              f"wall ms median/p95 {row}, cpu ms {cpu_ms}; idle cpu {(c1.user + c1.system - c0.user - c0.system) / 5 * 100:.1f}%\n"
              f"      beside the recognizer: text ms { {k: q(x) for k, x in both.items()} } voice ms { {k: q(x) for k, x in done.items()} }; added wait ms with the early start {q(extra)}, without it {q(extra_noearly)}")
        del ex
