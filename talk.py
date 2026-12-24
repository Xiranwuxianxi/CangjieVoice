"""实时语音对话原型：麦克风 → VAD → 识别 → agent → 合成 → 扬声器。

用法：
  .venv/Scripts/python.exe talk.py --agent echo            # 复读，测试链路
  .venv/Scripts/python.exe talk.py --agent openai          # OpenAI 兼容接口，流式回复、边出字边发声
       需要环境变量 OPENAI_API_KEY；可选 OPENAI_BASE_URL、AV_MODEL
  .venv/Scripts/python.exe talk.py --agent cmd --cmd "codex exec -"   # 任意命令行 agent：文本走 stdin，回复读 stdout
  加 --barge-in 允许说话打断 agent（建议戴耳机，否则扬声器声音会被麦克风当成你在说话）
Ctrl+C 退出。
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import wait

import numpy as np
import sounddevice as sd

import engine
import where

SENT_END = re.compile(r"([。！？!?；;\n]|[，,](?=.{12,}))")  # 句末切分；长句在逗号处也切


# ---------------- agent 后端 ----------------
def agent_echo(text: str, history: list):
    yield f"你刚才说的是：{text}"


def agent_cmd(cmd: str):
    def run(text: str, history: list):
        out = subprocess.run(cmd, input=text, capture_output=True, text=True, encoding="utf-8", shell=True, timeout=600)
        yield out.stdout.strip() or out.stderr.strip() or "命令没有输出。"
    return run


def _openai_payload(model: str, msgs: list, thinking: str = "off", max_tokens: int = 180) -> dict:
    payload: dict = {"model": model, "messages": msgs, "stream": True, "max_tokens": max_tokens}
    if str(thinking).lower() in ("off", "false", "0", "disabled", "none"):
        payload["enable_thinking"] = False
        payload["thinking"] = {"type": "disabled"}
    return payload


def agent_openai(text: str, history: list):
    import http.client, ssl, urllib.parse
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("AV_MODEL", "gpt-4o-mini")
    thinking = os.environ.get("AV_THINKING", "off")
    history.append({"role": "user", "content": text})
    msgs = [{"role": "system", "content": "你在进行实时语音对话。像真人通电话一样用1到2句简短口语直接先给结论，不用 Markdown、列表或代码块。"}] + history[-16:]
    body = json.dumps(_openai_payload(model, msgs, thinking=thinking), ensure_ascii=False).encode("utf-8")
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    u = urllib.parse.urlsplit(url)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
        "Connection": "keep-alive",
    }
    full = []
    conn = getattr(agent_openai, "_conn", None)
    key = (u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80))
    if conn is None or getattr(agent_openai, "_key", None) != key or conn.sock is None:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        conn = (http.client.HTTPSConnection(key[1], key[2], timeout=60, context=ssl.create_default_context())
                if key[0] == "https" else http.client.HTTPConnection(key[1], key[2], timeout=60))
        agent_openai._conn, agent_openai._key = conn, key
    for attempt in range(2):
        try:
            conn.request("POST", u.path + (f"?{u.query}" if u.query else ""), body=body, headers=headers)
            r = conn.getresponse()
            break
        except (http.client.HTTPException, OSError):
            conn.close()
            if attempt == 1:
                raise
            conn = (http.client.HTTPSConnection(key[1], key[2], timeout=60, context=ssl.create_default_context())
                    if key[0] == "https" else http.client.HTTPConnection(key[1], key[2], timeout=60))
            agent_openai._conn = conn
    for line in r:
        line = line.decode("utf-8", "ignore").strip()
        if not line.startswith("data:") or line.endswith("[DONE]"):
            continue
        delta = (json.loads(line[5:]).get("choices") or [{}])[0].get("delta", {}).get("content") or ""
        if delta:
            full.append(delta)
            yield delta
    history.append({"role": "assistant", "content": "".join(full)})


# ---------------- 播放器 ----------------
OUT_BLOCK, OUT_LATENCY = 512, 0.12      # 每次交给声卡多少、声卡里最多压多少秒：压得越多，叫停之后越要拖着说完


class Player:
    """往扬声器推音频；out_path 不为空时改为写文件（无声测试用）。

    pause()/resume()：先别出声，但没说完的留着；接着说时倒回一点点；倒多了，听着像在重复。"""

    REWIND, PAUSE_MAX = 0.06, 6.0      # 接着说时倒回多少秒；最多停多久（麦克风那边出了岔子也不会一直哑着）
    paused, paused_n = False, 0
    past = np.zeros(0, np.float32)     # 刚放过的一小段
    mute_only = False                  # 没有能出声的设备

    def __init__(self, sr: int, out_path: str = "", on_played=None, volume: float = 1.0):
        self.sr, self.buf, self.lock = sr, np.zeros(0, np.float32), threading.Lock()
        self.on_played = on_played  # 回调：实际送到扬声器的每一块音频（给回声消除做参考）
        self.volume = self._clamp_volume(volume)
        self.last_audio = 0.0
        self.out_path, self.rec = out_path, []
        if not out_path:
            self.reopen()

    def reopen(self) -> None:
        self.stream, self.mute_only, self.beat = None, False, time.perf_counter()
        try:
            self.stream = sd.OutputStream(samplerate=self.sr, channels=1, dtype="float32", callback=self._cb,
                                          blocksize=OUT_BLOCK, latency=OUT_LATENCY)
            self.stream.start()
        except sd.PortAudioError as e:      # 没接音箱、耳机：照样能用，回话只显示字
            self.mute_only = True
            self.stop()
            print(f"没找到能出声的设备，回话只显示字；接上音箱或耳机后重开我就有声音了：{e}", flush=True)

    def stuck(self) -> bool:
        """有话要放，声卡却两秒没来取：设备被拔了。"""
        return len(self.buf) > 0 and time.perf_counter() - self.beat > 2.0

    @staticmethod
    def _clamp_volume(v: float) -> float:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return 1.0
        return round(min(1.5, max(0.0, x)), 3)

    def set_volume(self, v: float) -> float:
        vol = self._clamp_volume(v)
        with self.lock:
            self.volume = vol
        return vol

    def _cb(self, out, frames, *_):
        self.beat = time.perf_counter()
        with self.lock:
            if self.paused:
                self.paused_n += frames
                if self.paused_n > self.PAUSE_MAX * self.sr:
                    self._go_on()
            n = 0 if self.paused else min(frames, len(self.buf))
            vol = self.volume
            if n:
                chunk = self.buf[:n]
                if vol != 1.0:
                    chunk = np.clip(chunk * vol, -1.0, 1.0)
                out[:n, 0] = chunk
            out[n:, 0] = 0
            if n:
                self.past = np.concatenate([self.past, self.buf[:n]])[-int(self.REWIND * self.sr):]
            self.buf = self.buf[n:]
            if n:
                self.last_audio = time.perf_counter()
        if self.on_played:
            self.on_played(out[:, 0].copy())

    def push(self, a):
        if self.out_path:
            vol = self.volume
            self.rec.append(np.clip(a * vol, -1.0, 1.0) if vol != 1.0 else a)
            self.last_audio = time.perf_counter() + len(a) / self.sr  # 假装播放完的时间
            return
        if self.mute_only:      # 没人来取，攒着就会一直以为“还在说”
            return
        with self.lock:
            self.buf = np.concatenate([self.buf, a])

    def stop(self):
        with self.lock:
            self.buf, self.past, self.paused = np.zeros(0, np.float32), np.zeros(0, np.float32), False

    def pause(self):
        with self.lock:
            self.paused, self.paused_n = True, 0

    def _go_on(self):
        if len(self.buf):
            self.buf = np.concatenate([self.past, self.buf])
        self.past, self.paused = np.zeros(0, np.float32), False

    def resume(self):
        with self.lock:
            if self.paused:
                self._go_on()

    def busy(self, tail: float = 0.3) -> bool:
        """正在播放，或刚播完 tail 秒内（扬声器余音还可能被麦克风收进来）。"""
        return len(self.buf) > 0 or time.perf_counter() - self.last_audio < tail

    def save(self):
        if self.out_path and self.rec:
            import soundfile as sf
            sf.write(self.out_path, np.concatenate(self.rec), self.sr)


def stretch(x: np.ndarray, sr: int, speed: float) -> np.ndarray:
    """变速不变调（WSOLA）：每次取一小段，在附近找和上一段接得最顺的位置再叠上去。2 秒的句子约 5 毫秒。"""
    win, hop, seek = int(sr * 0.032) // 2 * 2, int(sr * 0.016), int(sr * 0.008)
    if abs(speed - 1.0) < 0.02 or len(x) < 3 * win:
        return x
    w = np.hanning(win + 1)[:win].astype(np.float32)
    n = int((len(x) - win - 2 * seek) / speed) // hop
    pad = np.concatenate([x, np.zeros(win + 2 * seek, np.float32)])
    out, norm = np.zeros(n * hop + win, np.float32), np.zeros(n * hop + win, np.float32)
    at = 0
    for k in range(n):
        if k:
            want = pad[at + hop:at + hop + win]  # 原声里紧接着上一段的样子
            lo = max(0, int(k * hop * speed) - seek)
            area = pad[lo:lo + win + 2 * seek]
            corr = np.correlate(area, want, "valid")
            power = np.cumsum(np.concatenate([[0.0], area.astype(np.float64) ** 2]))
            at = lo + int(np.argmax(corr / np.sqrt(power[win:] - power[:-win] + 1e-6)[:len(corr)]))
        out[k * hop:k * hop + win] += w * pad[at:at + win]
        norm[k * hop:k * hop + win] += w
    return out / np.maximum(norm, 1e-3)


def even_pauses(x: np.ndarray, sr: int, keep_ms: float = 140.0) -> np.ndarray:
    """句子中间（逗号）的停顿收到差不多 0.14 秒。合成出来常有 0.2–0.3 秒，比句号还长，听着一顿一顿的。"""
    f = max(1, int(sr * 0.01))
    n = len(x) // f
    if n < 30:
        return x
    quiet = np.sqrt(np.mean(x[:n * f].reshape(n, f) ** 2, axis=1)) < 0.006
    edges = np.flatnonzero(np.diff(np.concatenate([[0], quiet.astype(np.int8), [0]])))
    keep, out, at = int(keep_ms / 10), [], 0
    for a, b in zip(edges[::2], edges[1::2]):
        if a == 0 or b == n or b - a <= keep + 2:
            continue
        out.append(x[at:(a + keep // 2) * f])
        at = (b - (keep - keep // 2)) * f
    out.append(x[at:])
    return np.concatenate(out)


class Voice:
    """语音合成封装：默认使用单一固定中英音色（如 kokoro），音色恒定不精分；
    仅在显式指定 name="auto" 时才按句是否含英文字母在 matcha / kokoro 之间切换。"""

    def __init__(self, name: str, threads: int, sid):
        self.engine_name = name
        names = ["matcha", "kokoro"] if name == "auto" else [name]
        self.tts = {n: engine.make_tts(n, threads) for n in names}
        self.sid = {n: engine.DEFAULT_SID[n] if sid is None else sid for n in names}
        self.sr = max(t.sample_rate for t in self.tts.values())
        self.auto = name == "auto"
        for n, t in self.tts.items():  # 预热，避免第一句特别慢
            t.generate("你好。" if n == "matcha" else "OK，你好。", sid=self.sid[n])

    def pick(self, s: str) -> str:
        if self.auto:
            return "kokoro" if re.search(r"[A-Za-z]", s) else "matcha"
        return next(iter(self.tts))

    _en = None

    @classmethod
    def en_words(cls) -> set:
        if cls._en is None:
            cls._en = set()
            f = where.en_lexicon()
            if f.is_file():
                cls._en = {l.split(" ", 1)[0].lower() for l in f.read_text("utf-8").splitlines() if l.strip()}
                if engine.NAMES_LEXICON.is_file():
                    cls._en |= {l.split(" ", 1)[0] for l in engine.NAMES_LEXICON.read_text("utf-8").splitlines() if l.strip()}
        return cls._en

    @staticmethod
    def trim_edge_silence(x: np.ndarray, sr: int, lead_ms: float = 25.0, trail_ms: float = 85.0,
                          thresh: float = 0.008) -> np.ndarray:
        """裁掉合成音频首尾过长的死静音并做 4ms 淡入淡出，让连续多句衔接如真人般流畅无生硬停顿。"""
        if len(x) == 0:
            return x
        idx = np.flatnonzero(np.abs(x) > thresh)
        if len(idx) == 0:
            return x[: min(len(x), int(sr * 0.05))]
        lead = int(sr * lead_ms / 1000.0)
        trail = int(sr * trail_ms / 1000.0)
        a = max(0, int(idx[0]) - lead)
        b = min(len(x), int(idx[-1]) + 1 + trail)
        y = x[a:b].copy()
        fade = min(int(sr * 0.004), len(y) // 4)
        if fade > 1:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            y[:fade] *= ramp
            y[-fade:] *= ramp[::-1]
        return y

    @classmethod
    def clean(cls, s: str) -> str:
        s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"百分之\1", s)
        s = re.sub(r"[*#`>_~|“”‘’「」『』《》【】\"]+", "", s)  # Markdown 符号、引号不念
        s = re.sub(r"\s*(?:—+|–|…+|\.{3,})\s*(?=[\w])", "，", s)     # 破折号、省略号当逗号停一下
        s = re.sub(r"[—–]+\s*$", "。", s)
        s = re.sub(r"(?<=[A-Za-z0-9])\.(?=[A-Za-z])", " dot ", s)  # notes.txt → notes dot txt
        s = re.sub(r"(?<=[A-Za-z])[-_](?=[A-Za-z0-9])|(?<=[0-9])[-_](?=[A-Za-z])", " ", s)  # Seek-v4.1-flash：连着写会被当成一个不认识的词跳过
        for k, v in {
            "todo": "to do", "Wi-Fi": "wifi", "WiFi": "wifi", "json": "jason", "github": "git hub", "README": "read me", "npm": "N P M",
            "CangjieVoice": "仓颉 Voice", "OpenCode": "Open Code", "DeepSeek": "Deep Seek",
            "OpenAI": "Open A I", "ChatGPT": "Chat G P T", "VS Code": "V S Code", "VSCode": "V S Code",
            "TypeScript": "Type Script", "JavaScript": "Java Script", "NumPy": "Num Pie",
            "PyTorch": "Pie Torch", "LeetCode": "Leet Code", "SGLang": "S G Lang",
            "API": "A P I", "MCP": "M C P", "LLM": "L L M", "UIA": "U I A", "URL": "U R L",
            "CLI": "C L I", "GUI": "G U I", "TTS": "T T S", "ASR": "A S R", "CPU": "C P U", "GPU": "G P U",
        }.items():
            s = re.sub(rf"\b{re.escape(k)}\b", v, s, flags=re.I)
        # 拆开不在词典里的驼峰复合英文词（如 FooBar → Foo Bar），杜绝 OOV 跳词
        words = cls.en_words()
        if words:
            def _fix_word(m):
                w = m[0]
                if w.lower() in words:
                    return w
                split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", w)
                if split != w:
                    return " ".join(p if p.lower() in words else cls.pronounceable(p, words) for p in split.split())
                return cls.pronounceable(w, words)
            s = re.sub(r"[A-Za-z]+", _fix_word, s)
        return s.strip()

    @staticmethod
    def pronounceable(w: str, words: set) -> str:
        """词典里没有的英文词会被合成器直接跳过。拆成几个认识的词来念（webhook → web hook），拆不开就逐个字母念。"""
        low, n = w.lower(), len(w)
        if n > 5:
            best = [(0, [])] + [None] * n  # 段数最少的拆法；每段至少 3 个字母
            for i in range(n):
                if best[i] is None:
                    continue
                for j in range(i + 3, n + 1):
                    if low[i:j] in words and (best[j] is None or best[i][0] + 1 < best[j][0]):
                        best[j] = (best[i][0] + 1, best[i][1] + [low[i:j]])
            if best[n] is not None and best[n][0] <= 3:
                return " ".join(best[n][1])
        return " ".join(w.upper())

    def say(self, s: str, speed: float) -> np.ndarray:
        s = self.clean(s)
        if s and not re.search(r"[，,。.！!？?；;：:、…]$", s):
            s += "。"  # 句尾没有标点时，最后几个字会念糊
        n = self.pick(s)
        # matcha 中英嗓音只有按原速合成才清楚（实测 1.15 倍速听错 14%，原速 4%）：原速合成，再变速不变调
        native = n == "matcha-zh-en"
        au = self.tts[n].generate(s, sid=self.sid[n], speed=1.0 if native else speed)
        x = np.asarray(au.samples, np.float32)
        if au.sample_rate != self.sr:  # 统一采样率，线性插值足够用于语音
            t = np.arange(int(len(x) * self.sr / au.sample_rate)) * au.sample_rate / self.sr
            x = np.interp(t, np.arange(len(x)), x).astype(np.float32)
        x = self.trim_edge_silence(x, self.sr)
        return even_pauses(stretch(x, self.sr, speed) if native else x, self.sr)



class LateVoice:
    """嗓子后到：识别的模型先载好就先听着，合成的在后台接着载。要出声时它还没好，就等它一下。"""
    RATE = {"matcha-zh-en": 16000}      # 不用载入就知道采样率的才能这么办（喇叭得先开）

    def __init__(self, name: str, threads: int, sid, after=None, lost=lambda e: os._exit(1)):
        self.engine_name, self.sr, self._got, self._lost = name, self.RATE[name], None, lost
        self._there, self._after = threading.Event(), after
        threading.Thread(target=self._load, args=(name, threads, sid), name="voice-load", daemon=True).start()

    def _load(self, *how) -> None:
        if self._after is not None and engine.one_by_one():      # 两个模型只能挨着载：让听的先来，不然一开门就得等嗓子
            wait([self._after])
        try:
            got = Voice(*how)
            if got.sr != self.sr:
                raise RuntimeError(f"嗓子的采样率变了：{got.sr}")
            self._got = got
        except Exception as e:  # noqa: BLE001 —— 没有嗓子就和以前一样：整个退出，由悬浮窗再开
            print(f"合成的模型载不进来：{e!r}", flush=True)
            self._lost(e)
        finally:
            self._there.set()

    def ready(self) -> "Voice":
        self._there.wait()
        if self._got is None:
            raise RuntimeError("合成的模型没载进来")
        return self._got

    def say(self, s: str, speed: float) -> np.ndarray:
        return self.ready().say(s, speed)


def open_voice(name: str, threads: int, sid, after=None):
    """after：识别的模型正在载入的那个 Future。"""
    return LateVoice(name, threads, sid, after) if name in LateVoice.RATE else Voice(name, threads, sid)


def wav_source(path: str, q: queue.Queue, done: threading.Event):
    """把录音文件按实时速度喂进来，模拟麦克风。"""
    import soundfile as sf
    a, sr = sf.read(path, dtype="float32", always_2d=True)
    a = a.mean(axis=1)
    if sr != engine.SR:
        t = np.arange(int(len(a) * engine.SR / sr)) * sr / engine.SR
        a = np.interp(t, np.arange(len(a)), a).astype(np.float32)
    a = np.concatenate([np.zeros(engine.SR // 2, np.float32), a, np.zeros(engine.SR * 2, np.float32)])
    for i in range(0, len(a), 512):
        q.put(a[i:i + 512])
        time.sleep(512 / engine.SR)
    done.set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="echo", choices=["echo", "openai", "cmd"])
    ap.add_argument("--cmd", default="")
    ap.add_argument("--tts", default=engine.default_tts(), choices=["auto"] + engine.TTS_NAMES)
    ap.add_argument("--sid", type=int, default=None)
    ap.add_argument("--speed", type=float, default=1.1)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--mic", type=int, default=None, help="麦克风设备号（python -m sounddevice 查看）")
    ap.add_argument("--barge-in", action="store_true")
    ap.add_argument("--wav", default="", help="用录音文件代替麦克风（测试用）")
    ap.add_argument("--out", default="", help="把 agent 的声音写到文件而不是播放（测试用）")
    a = ap.parse_args()

    agent = {"echo": agent_echo, "openai": agent_openai, "cmd": agent_cmd(a.cmd)}[a.agent]
    print("加载模型…", flush=True)
    t = time.perf_counter()
    vad, rec = engine.make_vad(), engine.make_asr(a.threads)
    voice = Voice(a.tts, a.threads, a.sid)
    print(f"加载完成 {time.perf_counter() - t:.1f}s", flush=True)
    player = Player(voice.sr, a.out)
    say_q: queue.Queue = queue.Queue()
    gen = {"id": 0}  # 每轮新输入 / 打断时 +1，丢弃旧回复
    t_user_end = {"t": 0.0}
    pending = {"n": 0}

    def tts_worker():
        while True:
            gid, s = say_q.get()
            try:
                if gid != gen["id"] or not s.strip():
                    continue
                pieces = [s]
                if True:  # 按逗号/冒号切小段：先合成先播，首段越短开口越快
                    pieces = [p for p in re.split(r"(?<=[，,、：:])", s) if p.strip()]
                for piece in pieces:
                    if gid != gen["id"]:
                        break
                    x = voice.say(piece, a.speed)
                    if gid == gen["id"]:
                        if t_user_end["t"]:
                            print(f"   ⏱ 说完→开口 {time.perf_counter() - t_user_end['t']:.2f}s（含 agent 思考）", flush=True)
                            t_user_end["t"] = 0.0
                        player.push(x)
            finally:
                pending["n"] -= 1

    threading.Thread(target=tts_worker, daemon=True).start()
    history: list = []

    def speak(gid, say):
        print(f"🤖 {say}", flush=True)
        pending["n"] += 1
        say_q.put((gid, say))

    def handle(text: str, gid: int):
        buf = ""
        try:
            for piece in agent(text, history):
                if gid != gen["id"]:
                    return
                buf += piece
                parts = SENT_END.split(buf)
                # parts = [句, 分隔符, 句, 分隔符, ..., 残余]
                for i in range(0, len(parts) - 1, 2):
                    say = (parts[i] + parts[i + 1]).strip()
                    if say:
                        speak(gid, say)
                buf = parts[-1]
            if buf.strip():
                speak(gid, buf.strip())
        except Exception as e:
            print(f"agent 出错：{e!r}", flush=True)
            speak(gid, "抱歉，agent 出错了。")
        finally:
            pending["n"] -= 1

    q: queue.Queue = queue.Queue()
    done = threading.Event()
    if a.wav:
        threading.Thread(target=wav_source, args=(a.wav, q, done), daemon=True).start()
        mic = None
    else:
        mic = sd.InputStream(samplerate=engine.SR, channels=1, dtype="float32", blocksize=512, device=a.mic,
                             callback=lambda d, *_: q.put(d[:, 0].copy()))
        mic.start()
    print("开始说话吧（Ctrl+C 退出）", flush=True)
    ring = np.zeros(engine.SR * 30, np.float32)  # 最近 30 秒原始音频，用来补回 VAD 判定前被截掉的句首
    fed = 0  # 已送进 VAD 的样本总数
    PRE = int(engine.SR * 0.3)
    try:
        while True:
            try:
                chunk = q.get(timeout=0.1)
            except queue.Empty:
                if done.is_set() and pending["n"] <= 0:
                    break
                continue
            if not a.barge_in and player.busy() and not a.out:
                continue  # 半双工：agent 说话时不听，避免把自己的声音当输入
            ring = np.roll(ring, -len(chunk))
            ring[-len(chunk):] = chunk
            fed += len(chunk)
            vad.accept_waveform(chunk)
            if a.barge_in and player.busy(0) and vad.is_speech_detected():
                gen["id"] += 1
                player.stop()
                print("   ✋ 被打断", flush=True)
            while not vad.empty():
                seg = np.asarray(vad.front.samples, np.float32)
                start = vad.front.start
                vad.pop()
                pre_from = max(start - PRE, fed - len(ring))
                if pre_from < start:  # 句首前补 0.3 秒
                    i0 = len(ring) - (fed - pre_from)
                    seg = np.concatenate([ring[i0:i0 + (start - pre_from)], seg])
                t0 = time.perf_counter()
                text = engine.transcribe(rec, seg)
                if not text:
                    continue
                print(f"🧑 {text}   （识别 {(time.perf_counter() - t0) * 1000:.0f}ms）", flush=True)
                gen["id"] += 1
                t_user_end["t"] = t0 - engine.MIN_SILENCE  # 加回 VAD 等待静音判定的时间
                pending["n"] += 1
                threading.Thread(target=handle, args=(text, gen["id"]), daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        if mic:
            mic.stop()
        player.save()


if __name__ == "__main__":
    main()
