"""声纹试验，第一步（只在云端跑）：从公开语料里剪出像口令一样长短的真人声，配上几种真实场面。
真录的：说话人、远近（3D-Speaker 0.1–4 米、HI-MIA 1/3/5 米）、不同的麦克风。模拟的：喇叭放出来 + 房间回声、两个声音叠在一起、叠音乐。
用法：voice_prep.py get-aishell|get-himia|get-music DIR   /   voice_prep.py clips DATA OUT
"""
import collections, json, os, re, subprocess, sys, tarfile
import numpy as np

SR = 16000
BINS = {"0.5": (0.35, 0.6), "0.8": (0.6, 1.0), "1.5": (1.0, 2.0), "3": (2.0, 4.0)}
WORDS = ["停", "往下", "往上", "微信", "打开", "关闭", "暂停", "停止", "下一个", "取消", "继续", "返回"]
SLR = "https://openslr.trmal.net/resources"


def stream(url):
    p = subprocess.Popen(["curl", "-sSf", "--retry", "3", url], stdout=subprocess.PIPE)
    return p, tarfile.open(fileobj=p.stdout, mode="r|gz")


def get_aishell(out, speakers=80, each=90):
    os.makedirs(out, exist_ok=True)
    subprocess.run(f"curl -sSf {SLR}/33/resource_aishell.tgz | tar xz -C {out}", shell=True, check=True)
    p, t = stream(f"{SLR}/33/data_aishell.tgz")
    n = 0
    for m in t:
        if m.name.endswith(".txt"):
            open(f"{out}/transcript.txt", "wb").write(t.extractfile(m).read())
        if not m.name.endswith(".tar.gz"):
            continue
        with tarfile.open(fileobj=t.extractfile(m), mode="r|gz") as s:
            k = 0
            for w in s:
                if w.name.endswith(".wav") and k < each:
                    k += 1
                    spk = w.name.split("/")[-2]
                    os.makedirs(f"{out}/{spk}", exist_ok=True)
                    open(f"{out}/{spk}/{os.path.basename(w.name)}", "wb").write(s.extractfile(w).read())
        n += 1
        if n >= speakers:
            break
    p.kill()
    print("aishell", n, "transcript", os.path.exists(f"{out}/transcript.txt"))


def get_music(out, want=60):
    os.makedirs(out, exist_ok=True)
    p, t = stream(f"{SLR}/17/musan.tar.gz")
    n, seen, lic = 0, 0, ""
    for m in t:
        seen += m.size
        if "/music/" in m.name and m.name.endswith(".wav"):
            open(f"{out}/{os.path.basename(m.name)}", "wb").write(t.extractfile(m).read(SR * 2 * 40))
            n += 1
        if n >= want or seen > 11e9:
            break
    p.kill()
    print("music", n, "read MB", seen // 10 ** 6)


def load(path):
    import soundfile as sf
    x, sr = sf.read(path, dtype="float32", always_2d=True)
    assert sr == SR, (path, sr)
    return x[:, 0]


class Speech:
    def __init__(self, model):
        import sherpa_onnx as so
        c = so.VadModelConfig()
        c.silero_vad.model = model
        c.silero_vad.min_silence_duration = 0.3
        c.silero_vad.min_speech_duration = 0.25
        c.sample_rate = SR
        self.v = so.VoiceActivityDetector(c, buffer_size_in_seconds=60)

    def __call__(self, x):
        self.v.reset()
        for i in range(0, len(x), 512):
            self.v.accept_waveform(x[i:i + 512])
        self.v.flush()
        out = []
        while not self.v.empty():
            s, n = self.v.front.start, len(self.v.front.samples)
            out.append((s, min(s + n, len(x))))
            self.v.pop()
        return out


def crop_at(regs, n, rng):
    ok = [(a, b) for a, b in regs if b - a >= n]
    if not ok:
        return None
    a, b = ok[rng.integers(len(ok))]
    s = a + (rng.integers(b - a - n + 1) if b - a > n else 0)
    return s, s + n


rms = lambda x: float(np.sqrt(np.mean(np.square(x))) + 1e-9)


def rooms(rng, n=40):
    import pyroomacoustics as pra
    out = []
    for _ in range(n):
        dim = [rng.uniform(3, 6), rng.uniform(3, 5), rng.uniform(2.5, 3)]
        t60 = rng.uniform(0.25, 0.6)
        a, order = pra.inverse_sabine(t60, dim)
        room = pra.ShoeBox(dim, fs=SR, materials=pra.Material(a), max_order=min(order, 40))
        mic = np.array([rng.uniform(1, dim[0] - 1), rng.uniform(1, dim[1] - 1), 0.8])
        for _ in range(100):
            ang, d = rng.uniform(0, 2 * np.pi), rng.uniform(0.8, 3)
            src = mic + [d * np.cos(ang), d * np.sin(ang), rng.uniform(-0.1, 0.5)]
            if 0.2 < src[0] < dim[0] - 0.2 and 0.2 < src[1] < dim[1] - 0.2:
                break
        room.add_source(src)
        room.add_microphone(mic)
        room.compute_rir()
        h = room.rir[0][0].astype(np.float32)
        out.append(h[max(0, int(np.argmax(np.abs(h))) - 40):])
    return out


def speaker_out(x, h, rng):
    """小喇叭：低音高音放不出来、不平、略失真，再经过房间。"""
    from scipy import signal
    lo, hi = rng.uniform(150, 350), rng.uniform(5500, 7600)
    y = signal.sosfilt(signal.butter(2, [lo, hi], "bandpass", fs=SR, output="sos"), x)
    f = np.linspace(0, 1, 9)
    y = signal.fftconvolve(y, signal.firwin2(65, f, 10 ** (rng.uniform(-5, 5, 9) / 20)), "same")
    y = np.tanh(y / (rms(y) * 6)) * rms(y) * 6
    return signal.fftconvolve(y, h)[:len(x)].astype(np.float32)


class Out:
    def __init__(self):
        self.w, self.meta = [], []

    def add(self, x, **m):
        self.w.append(np.clip(x * 32767, -32767, 32767).astype(np.int16))
        self.meta.append(m)

    def save(self, path):
        off = np.cumsum([0] + [len(w) for w in self.w])
        np.savez(path + ".npz", w=np.concatenate(self.w), off=off)
        json.dump(self.meta, open(path + ".json", "w"), ensure_ascii=False)
        c = collections.Counter((m["set"], m["half"], m["cond"], m["bin"]) for m in self.meta)
        for k, v in sorted(c.items()):
            print(*k, v)


def one_set(out, name, people, half, vad, music, seed):
    """people: spk → {utt: {"main": 路径, "other": 路径或 None, "far": 路径或 None}}（按话排好）"""
    rng = np.random.default_rng(seed)
    hall = rooms(rng)
    spks = sorted(people)
    cache = {}

    def get(path):
        if path not in cache:
            x = load(path)
            cache[path] = (x * (0.05 / rms(x)), vad(x))
        return cache[path]

    talk = {}     # 每人几句经喇叭放出来的
    for s in spks:
        us = list(people[s])
        enrol, test = us[:len(us) // 2], us[len(us) // 2:]
        base = dict(set=name, half=half, spk=s)
        # 登记用的：四小段（像引导里的四句）、八段 1.5 秒、整句
        for tag, n, L in (("e09", 8, (0.6, 1.1)), ("e15", 8, (1.3, 1.7))):
            for i in range(n):
                x, r = get(people[s][enrol[i % len(enrol)]]["main"])
                c = crop_at(r, int(rng.uniform(*L) * SR), rng)
                if c:
                    out.add(x[c[0]:c[1]], cond=tag, bin="e", utt=enrol[i % len(enrol)], **base)
        for u in enrol[:8]:
            x, r = get(people[s][u]["main"])
            if r:
                a, b = max(r, key=lambda q: q[1] - q[0])
                out.add(x[a:min(b, a + 6 * SR)], cond="efull", bin="e", utt=u, **base)
        for i in range(8):      # 换个麦克风再登记
            p = people[s][enrol[i % len(enrol)]]["other"]
            if p:
                x, r = get(p)
                c = crop_at(r, int(rng.uniform(0.6, 1.1) * SR), rng)
                if c:
                    out.add(x[c[0]:c[1]], cond="e09other", bin="e", utt=enrol[i % len(enrol)], **base)
        played = {}
        for u in test:
            x, r = get(people[s][u]["main"])
            played[u] = (speaker_out(x, hall[rng.integers(len(hall))], rng), r)
        talk[s] = played
    for s in spks:
        us = list(people[s])
        test = us[len(us) // 2:]
        base = dict(set=name, half=half, spk=s)
        others = [o for o in spks if o != s]
        for b, L in BINS.items():
            got = 0
            for k in range(16):
                if got >= 4:
                    break
                u = test[(k + int(rng.integers(len(test)))) % len(test)]
                x, r = get(people[s][u]["main"])
                n = int(rng.uniform(*L) * SR)
                c = crop_at(r, n, rng)
                if c is None:
                    continue
                got += 1
                near = x[c[0]:c[1]]
                out.add(near, cond="near", bin=b, utt=u, **base)
                y = talk[s][u][0][c[0]:c[1]]
                out.add(y * 10 ** (-rng.uniform(3, 15) / 20) + rng.normal(0, 5e-4, len(y)), cond="tv", bin=b, utt=u, **base)
                for key in ("other", "far"):
                    p = people[s][u][key]
                    if p:
                        z, rz = get(p)
                        q = crop_at(rz, n, rng)
                        if q:
                            out.add(z[q[0]:q[1]], cond=key, bin=b, utt=u, **base)
                for _ in range(10):
                    o = others[rng.integers(len(others))]
                    v = list(talk[o])[rng.integers(len(talk[o]))]
                    q = crop_at(talk[o][v][1], n, rng)
                    if q:
                        z = talk[o][v][0][q[0]:q[1]]
                        for snr in (10, 3):
                            out.add(near + z * rms(near) / rms(z) * 10 ** (-snr / 20), cond=f"talk{snr}", bin=b, utt=u, other=o, **base)
                        break
                if music:
                    z = music[rng.integers(len(music))]
                    i = rng.integers(len(z) - n)
                    z = speaker_out(z[i:i + n], hall[rng.integers(len(hall))], rng)
                    for snr in (10, 3):
                        out.add(near + z * rms(near) / rms(z) * 10 ** (-snr / 20), cond=f"music{snr}", bin=b, utt=u, **base)
        # 前后脚说话：别人（真人 / 视频）说完 0.2 秒内他就开口，断句断不开
        for k in range(4):
            u, o = test[rng.integers(len(test))], others[rng.integers(len(others))]
            v = list(talk[o])[rng.integers(len(talk[o]))]
            x, r = get(people[s][u]["main"])
            z, rz = get(people[o][v]["main"])
            a, c = crop_at(r, int(1.5 * SR), rng), crop_at(rz, int(1.5 * SR), rng)
            if not a or not c:
                continue
            gap = rng.normal(0, 5e-4, int(0.2 * SR))
            for tag, first in (("turn", z), ("video", talk[o][v][0] * 0.4)):
                w = np.concatenate([first[c[0]:c[1]], gap, x[a[0]:a[1]]])
                out.add(w, cond=tag + "-whole", bin="t", utt=u, other=o, **base)
                out.add(w[-int(1.5 * SR):], cond=tag + "-last", bin="t", utt=u, other=o, **base)
                out.add(w[:int(1.5 * SR)], cond=tag + "-first", bin="t", utt=u, other=o, **base)


def words(out, root, people, halves, asr_dir):
    """从句子里把“停”“往下”“微信”这样的词剪下来（真人说的，但是是句子里的，不是单独说的）。"""
    import sherpa_onnx as so
    text = {}
    if os.path.exists(f"{root}/transcript.txt"):
        for line in open(f"{root}/transcript.txt", encoding="utf-8"):
            k, _, v = line.strip().partition(" ")
            text[k] = v.replace(" ", "")
    rec = so.OfflineRecognizer.from_sense_voice(model=f"{asr_dir}/model.int8.onnx", tokens=f"{asr_dir}/tokens.txt", num_threads=4, language="zh")
    n = collections.Counter()
    for s, us in people.items():
        test = list(us)[len(us) // 2:]
        for u in test:
            if text and not any(w in text.get(u, "") for w in WORDS):
                continue
            x = load(us[u]["main"])
            st = rec.create_stream()
            st.accept_waveform(SR, x)
            rec.decode_stream(st)
            toks, ts = list(st.result.tokens), list(st.result.timestamps)
            joined = "".join(t if len(t) == 1 else "#" for t in toks)
            for w in WORDS:
                i = joined.find(w)
                if i < 0 or n[s, w] >= 3 or w == "停" and joined[i:i + 2] in ("停止",) or i + len(w) >= len(ts):
                    continue
                a, b = max(0, ts[i] - 0.06), min(ts[i + len(w)] - 0.02, ts[i + len(w) - 1] + 0.32)
                if b - a < 0.12:
                    continue
                n[s, w] += 1
                y = x[int(a * SR):int(b * SR)]
                out.add(y * 0.05 / rms(y), set="aishell", half=halves[s], spk=s, cond="word", bin=w, utt=u)
    print("words", collections.Counter(w for (_, w), c in n.items() for _ in range(c)))


def split(spks, seed=7):
    spks = sorted(spks)
    np.random.default_rng(seed).shuffle(spks)
    return {s: ("tune" if i % 2 else "test") for i, s in enumerate(spks)}


def three_d(root):
    dist = {}
    for line in open(f"{root}/files/distance_file"):
        a = line.split()
        if len(a) == 2:
            dist[a[1]] = float(a[0])
    ppl = collections.defaultdict(lambda: collections.defaultdict(dict))
    for d, _, fs in os.walk(f"{root}/test"):
        for f in fs:
            m = re.match(r"(3D_SPK_\d+)_(\d+)_(Device\d+)_(Distance\d+)_(Dialect\d+)\.wav", f)
            if m:
                ppl[m[1]][m[2]][m[3], m[4], m[5]] = os.path.join(d, f)
    out, kinds = {}, collections.Counter()
    for s, us in sorted(ppl.items()):
        mics = collections.Counter(k[:2] for u in us.values() for k in u)
        known = sorted((m for m in mics if m[1] in dist), key=lambda m: dist[m[1]])
        if known:
            near = [m for m in known if dist[m[1]] <= 0.35] or known[:1]
            main = near[0]
            other = next((m for m in known if m != main and dist[m[1]] <= 1.0 and m[0] != main[0]), None)
            far = known[-1] if dist[known[-1][1]] >= 1.5 else None
            kinds["known, main at %.1f m" % dist[main[1]], "other" if other else "-", "far %.1f" % dist[far[1]] if far else "-"] += 1
        else:
            order = [m for d in ("Device06", "Device07", "Device08", "Device03", "Device01") for m in mics if m[0] == d] or list(mics)
            main, far = order[0], None
            other = order[1] if len(order) > 1 else None
            kinds["unknown distance", main[0], other[0] if other else "-"] += 1
        got = {}
        for u, files in sorted(us.items()):
            pick = lambda m: next((p for k, p in files.items() if m and k[:2] == m), None)
            if pick(main):
                got[u] = {"main": pick(main), "other": pick(other), "far": pick(far)}
        if len(got) >= 6:
            out[s] = got
    print("3D-Speaker", len(out), *sorted(kinds.items(), key=lambda q: -q[1])[:25], sep="\n  ")
    return out


def get_himia(out):
    """只留近处那支麦克风，和 1 / 3 / 5 米各一路（一共 16 路，用不着）"""


def himia(out, root):
    if not os.path.isdir(root):
        return print("no HI-MIA yet")


def pitch(x):
    """这个人声音高低（赫兹，中位数）：没有性别标注时用来凑“声音差不多”的一家人"""
    out = []
    for i in range(0, len(x) - 1024, 800):
        w = x[i:i + 1024] * np.hanning(1024)
        if rms(w) < 0.4 * rms(x):
            continue
        r = np.fft.irfft(np.abs(np.fft.rfft(w, 2048)) ** 2)[:400]
        k = 40 + int(np.argmax(r[40:267]))
        if r[k] > 0.45 * r[0]:
            out.append(SR / k)
    return float(np.median(out)) if out else 0.0


def voices(outp, ppl, ai, root):
    near = {s: "high" if pitch(np.concatenate([load(u["main"]) for u in list(us.values())[:5]])) > 165 else "low" for s, us in ppl.items()}
    sex = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            if f == "speaker.info":
                for line in open(os.path.join(d, f)):
                    a = line.split()
                    if len(a) == 2:
                        sex["S" + a[0].lstrip("S").zfill(4)] = a[1]
    for s, us in ai.items():
        near[s] = sex.get(s) or ("high" if pitch(np.concatenate([load(u["main"]) for u in list(us.values())[:5]])) > 165 else "low")
    print("voices", collections.Counter(near.values()))
    json.dump(near, open(outp + ".f0.json", "w"))


def main_clips(data, outp):
    import glob
    vad = Speech(f"{data}/models/silero_vad.onnx")
    music = []
    for f in sorted(glob.glob(f"{data}/music/*.wav")):
        x = load(f)
        if len(x) > 10 * SR and rms(x) > 1e-3:
            music.append(x)
    print("music files", len(music))
    out = Out()
    ppl = three_d(f"{data}/3d")
    h = split(ppl)
    for k, part in enumerate(("tune", "test")):
        one_set(out, "3d", {s: v for s, v in ppl.items() if h[s] == part}, part, vad, music[k::2], 100 + k)
    root = f"{data}/aishell"
    ai = {}
    for d in sorted(glob.glob(f"{root}/S*")):
        fs = sorted(glob.glob(d + "/*.wav"))
        if len(fs) >= 30:
            ai[os.path.basename(d)] = {os.path.basename(f)[:-4]: {"main": f, "other": None, "far": None} for f in fs}
    print("AISHELL", len(ai))
    h = split(ai)
    for k, part in enumerate(("tune", "test")):
        one_set(out, "aishell", {s: dict(list(v.items())[::4]) for s, v in ai.items() if h[s] == part}, part, vad, music[k::2], 200 + k)
    words(out, root, ai, h, f"{data}/models/sense")
    himia(out, f"{data}/himia")
    voices(outp, ppl, ai, root)
    out.save(outp)


if __name__ == "__main__":
    a = sys.argv[1]
    if a == "get-aishell":
        get_aishell(sys.argv[2])
    elif a == "get-music":
        get_music(sys.argv[2])
    elif a == "get-himia":
        get_himia(sys.argv[2])
    else:
        main_clips(sys.argv[2], sys.argv[3])
