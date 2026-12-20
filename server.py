"""AgentVoice 语音服务：常驻后台，管麦克风和扬声器，任何 agent 通过本机 HTTP（或 av 命令）来“听”和“说”。

  .venv/Scripts/python.exe server.py [--port 8765] [--mic N] [--barge-in]
测试：--wav 录音.wav 代替麦克风，--out 回复.wav 代替扬声器。

接口（只监听 127.0.0.1）：
  GET  /health                        → {"ok":true}
  GET  /state                         → 当前状态
  GET  /events                        → SSE 事件流（悬浮窗用）
  POST /say     {"text","agent"}      → 说完才返回 {"interrupted":bool,"heard":str|null}
  POST /say     {"text","agent","wait":false}
                                      → 校验后入后台播报队列立即返回 {"queued":true,"speaking":true,...}，
                                        让 agent 边说“好的马上点”边开始干活；按入队顺序播报，
                                        之后的同步 /say、/reply 会先等队列播完；播报被打断时插话转入待听队列
  POST /listen  {"agent","timeout"}   → 听到一句才返回 {"text":str|null}
  POST /reply   {"text","agent","timeout"} = say + listen
  POST /control {"action": mute|unmute|stop|ptt_down|ptt_up|mode|new_session|clear_history, "value":...}
  GET  /history?limit=&agent=&session=&format=json|md
                                      → 对话记录（session=current 表示当前会话）

对话记录：真正进入对话的用户发言和 agent 回复写到 history/YYYY-MM-DD.jsonl 与 .md
（--history-dir 换目录，--no-history 只留在内存不落盘）。
"""
from __future__ import annotations

import argparse
import json
import queue
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import numpy as np
import sounddevice as sd

import engine
from history import HistoryStore
from talk import Player, Voice, wav_source

MAX_PENDING = 5  # 最多缓存几句话
ACTIVE_WINDOW = 60  # agent 最近一次来听之后多少秒内，算“对话进行中”，用户的话才排队
MAX_AGE = 30  # 排队超过多少秒的话直接丢弃
MAX_ASYNC_SAY = 20  # wait=false 的后台播报最多排多少句
ASYNC_DRAIN_TIMEOUT = 600  # 同步 say/reply 最多等后台播报队列多少秒


def flag(value, default: bool = True) -> bool:
    """宽松解析 JSON 里的布尔开关：false/0/"false"/"no"/"off" 为假，缺省取 default。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    v = str(value).strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    return default


class VoiceService:
    def __init__(self, a):
        self.init_state(a)
        t = time.perf_counter()
        self.vad, self.rec = engine.make_vad(), engine.make_asr(a.threads)
        self.voice = Voice(a.tts, a.threads, None)
        self.load_s = time.perf_counter() - t
        if not a.no_aec and not a.out:
            from aec import EchoCanceller
            self.aec = EchoCanceller()
        self.player = Player(self.voice.sr, a.out, on_played=self._played if self.aec else None)

    def init_state(self, a):
        """不涉及模型和音频设备的状态（测试可以只调用这一步）。"""
        self.a = a
        self.load_s = 0.0
        self.aec = None
        self.history = HistoryStore(getattr(a, "history_dir", "") or None, persist=not getattr(a, "no_history", False),
                                    on_change=self._history_changed)
        self.last_agent = ""  # 最近一个来听的 agent：排队的话记在它名下
        self.utter: queue.Queue = queue.Queue()
        self.subs: list[queue.Queue] = []
        self.lock = threading.Lock()
        self.say_lock = threading.Lock()  # 同一时间只有一个 agent 在说
        self.listeners: dict[str, int] = {}  # agent → 正在等待的 listen 数
        self.speaking_agent = ""
        self.muted = False
        self.mode = "vad"  # vad=自动断句；ptt=按住说话
        self.ptt_buf: list[np.ndarray] | None = None
        self.interrupt = threading.Event()
        self.heard_during_say: str | None = None
        self.last_user_end = 0.0
        self.last_listen = 0.0
        self.say_text, self.say_end, self.say_start = "", 0.0, 0.0
        self.played_s = 0.0  # 累计播放秒数（回声消除收敛前放宽打断判定）
        self.say_queue: queue.Queue = queue.Queue()  # wait=false 的后台播报（按入队顺序）
        self.say_worker: threading.Thread | None = None
        self.async_pending = 0
        self.async_cv = threading.Condition()

    def _played(self, x: np.ndarray):
        """扬声器回调：把实际播出的声音降到 16k 交给回声消除。"""
        n = int(len(x) * engine.SR / self.voice.sr)
        self.aec.far(np.interp(np.arange(n) * self.voice.sr / engine.SR, np.arange(len(x)), x).astype(np.float32))

    @property
    def full_duplex(self) -> bool:
        return bool(self.aec) or self.a.barge_in

    # ---------- 对话记录 ----------
    def _history_changed(self, kind: str, item):
        if kind == "add":
            self.emit("history_item", item=item)
        else:  # 新会话 / 清空：让悬浮窗整体刷新
            self.emit("history", **self.history_event_body())

    def history_event_body(self) -> dict:
        snap = self.history.snapshot(limit=200, session="current")
        return {"session_id": snap["session_id"], "file_md": snap["file_md"], "items": snap["items"]}

    # ---------- 事件 ----------
    def emit(self, type_: str, **kw):
        ev = {"type": type_, "t": time.time(), **kw}
        for q in list(self.subs):
            q.put(ev)

    def state(self) -> dict:
        if self.muted:
            s = "muted"
        elif self.speaking_agent:
            s = "speaking"
        elif self.listeners:
            s = "listening"
        else:
            s = "idle"
        return {"state": s, "mode": self.mode, "muted": self.muted, "speaking": self.speaking_agent,
                "listening": sorted(self.listeners), "pending": self.utter.qsize(), "full_duplex": self.full_duplex,
                "aec": bool(self.aec), "session_id": self.history.session_id}

    def emit_state(self):
        self.emit("state", **self.state())

    # ---------- 麦克风 ----------
    def mic_loop(self):
        q: queue.Queue = queue.Queue()
        done = threading.Event()
        if self.a.wav:
            threading.Thread(target=wav_source, args=(self.a.wav, q, done), daemon=True).start()
        else:
            # 必须保留引用，否则流对象被回收后麦克风会静默停止
            self.mic_stream = sd.InputStream(samplerate=engine.SR, channels=1, dtype="float32", blocksize=512,
                                             device=self.a.mic, callback=lambda d, *_: q.put(d[:, 0].copy()))
            self.mic_stream.start()
        ring = np.zeros(engine.SR * 30, np.float32)
        fed, PRE = 0, int(engine.SR * 0.3)
        level_t = 0.0
        speech_run = 0  # agent 说话时，连续检测到人声的样本数
        last_check = 0.0
        while True:
            chunk = q.get()
            if self.aec:
                self.aec.far_cap(engine.SR // 2)
                chunk = self.aec.near(chunk)
                if not len(chunk):
                    continue
            if self.muted:
                continue
            now = time.perf_counter()
            if now - level_t > 0.1:  # 音量给悬浮窗做动画
                level_t = now
                self.emit("level", rms=round(float(np.sqrt(np.mean(chunk ** 2))), 4))
            if self.ptt_buf is not None:  # 按住说话中：只录音，松开后整段识别
                self.ptt_buf.append(chunk)
                continue
            if self.mode == "ptt":
                continue
            speaking = self.player.busy() and not self.a.out
            if speaking and not self.full_duplex:
                continue  # 半双工（关了回声消除时）：agent 说话时不听，避免把它自己的声音当输入
            ring = np.roll(ring, -len(chunk))
            ring[-len(chunk):] = chunk
            fed += len(chunk)
            self.vad.accept_waveform(chunk)
            speech_run = speech_run + len(chunk) if (speaking and self.vad.is_speech_detected()) else 0
            if (self.full_duplex and speaking and not self.interrupt.is_set() and speech_run > engine.SR * 0.4
                    and time.time() - self.say_start > (0.8 if self.played_s > 5 else 2.0) and now - last_check > 0.3):
                # 开口 0.8 秒内不判（留给回声消除收敛）；之后先识别这段声音，确认是“人说的新内容”才打断
                last_check = now
                probe = engine.transcribe(self.rec, ring[-min(speech_run, len(ring)):])
                if self.meaningful(probe) and not self.is_echo(probe):
                    self.interrupt.set()
                    self.player.stop()
                    self.emit("interrupted", agent=self.speaking_agent, probe=probe)
            while not self.vad.empty():
                seg = np.asarray(self.vad.front.samples, np.float32)
                start = self.vad.front.start
                self.vad.pop()
                pre_from = max(start - PRE, fed - len(ring))
                if pre_from < start:
                    i0 = len(ring) - (fed - pre_from)
                    seg = np.concatenate([ring[i0:i0 + (start - pre_from)], seg])
                self.got_speech(seg, engine.MIN_SILENCE)

    def got_speech(self, seg: np.ndarray, waited: float):
        t0 = time.perf_counter()
        text = engine.transcribe(self.rec, seg)
        if not text or re.fullmatch(r"[\W_]*", text):
            return
        if not re.search(r"[\u4e00-\u9fff]", text) and len(re.findall(r"[A-Za-z]{2,}", text)) < 2:
            return  # 没有汉字、不足两个英文单词（如“The.”）：多半是杂音
        asr_ms = round((time.perf_counter() - t0) * 1000)
        rms = round(float(np.sqrt(np.mean(seg ** 2))), 4)
        near_say = self.speaking_agent or time.time() - self.say_end < 1.5
        if near_say and not self.interrupt.is_set() and not self.meaningful(text):
            return  # agent 说话时冒出的单字/单词，多半是残留回声或杂音
        if near_say and self.is_echo(text):
            self.emit("echo", text=text)  # 识别结果几乎都是 agent 自己刚说的话：残留回声，丢弃
            return
        speaker = self.speaking_agent
        if self.interrupt.is_set() and speaker:
            self.heard_during_say = text  # 打断时说的话交给正在说话的 agent
            self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True)
            self.history.add("user", text, agent=speaker, interrupted=True, asr_ms=asr_ms)
            return
        active = bool(self.listeners) or time.time() - self.last_listen < ACTIVE_WINDOW
        self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=active)
        if active:
            self.last_user_end = t0 - waited  # 只对真正交给 agent 的话计算“说完→开口”
        if not active:
            return  # 没有 agent 在对话：不排队，免得把环境里的说话声交给下一个 agent
        listeners = sorted(self.listeners)
        self.history.add("user", text, agent=listeners[0] if len(listeners) == 1 else (self.last_agent or "agent"),
                         asr_ms=asr_ms)
        while self.utter.qsize() >= MAX_PENDING:
            self.utter.get_nowait()
        self.utter.put((time.time(), text))
        self.emit_state()

    @staticmethod
    def meaningful(text: str) -> bool:
        """至少 2 个汉字或 2 个英文单词才算“有人在说话”。"""
        return len(re.findall(r"[\u4e00-\u9fff]", text)) >= 2 or len(re.findall(r"[A-Za-z]{2,}", text)) >= 2

    def is_echo(self, text: str) -> bool:
        said = re.sub(r"\W", "", self.say_text)
        t = re.sub(r"\W", "", text)
        if not t or not said:
            return False
        grams = {said[i:i + 2] for i in range(len(said) - 1)}
        hits = sum(t[i:i + 2] in grams for i in range(len(t) - 1))
        return len(t) < 2 or hits / max(len(t) - 1, 1) >= 0.6

    # ---------- 对 agent 的接口 ----------
    def listen(self, agent: str, timeout: float) -> str | None:
        with self.lock:
            self.listeners[agent] = self.listeners.get(agent, 0) + 1
            self.last_agent = agent
        self.emit_state()
        try:
            deadline = time.time() + timeout
            while True:
                ts, text = self.utter.get(timeout=max(0.01, deadline - time.time()))
                if time.time() - ts <= MAX_AGE:
                    break
            self.emit("delivered", agent=agent, text=text)
            return text
        except queue.Empty:
            return None
        finally:
            self.last_listen = time.time()
            with self.lock:
                self.listeners[agent] -= 1
                if self.listeners[agent] <= 0:
                    del self.listeners[agent]
            self.emit_state()

    @staticmethod
    def speakable(text: str) -> str:
        text = re.sub(r"```.*?```", "（代码略）", text, flags=re.S)
        text = re.sub(r"`([^`]*)`", r"\1", text)
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # 链接只念文字
        text = re.sub(r"https?://\S+", "（链接）", text)
        text = re.sub(r"^\s*([-*+]|\d+\.)\s+", "", text, flags=re.M)
        return text.strip()

    def say(self, agent: str, text: str) -> dict:
        raw = text
        text = self.speakable(text)
        pieces = [p.strip() for p in re.split(r"(?<=[。！？!?；;\n，,、：:])", text) if p.strip()]
        with self.say_lock:
            self.interrupt.clear()
            self.heard_during_say = None
            self.speaking_agent = agent
            self.say_text = text
            self.say_start = time.time()
            self.last_listen = time.time()
            self.emit_state()
            self.emit("agent", agent=agent, text=text)
            self.last_agent = agent
            self.history.add("agent", raw, agent=agent)  # 记原文（念出来的是去掉 Markdown 的版本）
            first = True
            try:
                for p in pieces:
                    if self.interrupt.is_set():
                        break
                    x = self.voice.say(p, self.a.speed)
                    if self.interrupt.is_set():
                        break
                    if first and self.last_user_end and time.perf_counter() - self.last_user_end < 120:
                        self.emit("latency", agent=agent, s=round(time.perf_counter() - self.last_user_end, 2))
                        self.last_user_end = 0.0
                    first = False
                    self.player.push(x)
                    self.played_s += len(x) / self.voice.sr
                while self.player.busy(0) and not self.interrupt.is_set() and not self.a.out:
                    time.sleep(0.03)
            finally:
                self.speaking_agent = ""
                self.say_end = time.time()
                self.emit_state()
            if self.interrupt.is_set():  # 等打断的那句话识别完
                for _ in range(100):
                    if self.heard_during_say:
                        break
                    time.sleep(0.05)
            return {"interrupted": self.interrupt.is_set(), "heard": self.heard_during_say}

    # ---------- 非阻塞播报 ----------
    def say_async(self, agent: str, text: str) -> dict:
        """入后台队列立即返回；调用方已校验过文本非空。"""
        with self.async_cv:
            if self.async_pending >= MAX_ASYNC_SAY:
                return {"error": f"后台播报队列已满（{MAX_ASYNC_SAY} 句）", "queued": False}
            self.async_pending += 1
            pending = self.async_pending
        self.say_queue.put((agent, text))
        with self.lock:
            if self.say_worker is None or not self.say_worker.is_alive():
                self.say_worker = threading.Thread(target=self._say_worker_loop, name="say-async", daemon=True)
                self.say_worker.start()
        return {"queued": True, "speaking": True, "interrupted": False, "heard": None, "pending": pending}

    def _say_worker_loop(self):
        while True:
            agent, text = self.say_queue.get()
            try:
                r = self.say(agent, text)
                if r.get("heard"):  # 没人在等这次播报的结果：用户插的话交给下一次 listen
                    self.queue_utterance(r["heard"])
            except Exception as e:  # 播报失败不能让后台线程退出
                print(f"后台播报出错：{e!r}", flush=True)
            finally:
                with self.async_cv:
                    self.async_pending -= 1
                    self.async_cv.notify_all()

    def wait_async_idle(self, timeout: float | None = ASYNC_DRAIN_TIMEOUT) -> bool:
        """等后台播报队列说完（同步 say/reply 前调用，保证先说的先念）。"""
        with self.async_cv:
            return self.async_cv.wait_for(lambda: self.async_pending == 0, timeout)

    def queue_utterance(self, text: str):
        while self.utter.qsize() >= MAX_PENDING:
            self.utter.get_nowait()
        self.utter.put((time.time(), text))
        self.emit_state()

    def control(self, action: str, value=None) -> dict:
        if action == "mute":
            self.muted = True
        elif action == "unmute":
            self.muted = False
        elif action == "stop":
            self.interrupt.set()
            self.player.stop()
        elif action == "mode":
            self.mode = "ptt" if value == "ptt" else "vad"
        elif action == "ptt_down":
            if self.ptt_buf is not None:  # 键盘自动重复，忽略
                return self.state()
            if self.speaking_agent:  # 按下说话即打断
                self.interrupt.set()
                self.player.stop()
            self.ptt_buf = []
            self.emit("ptt", down=True)
        elif action == "ptt_up":
            buf, self.ptt_buf = self.ptt_buf, None
            self.emit("ptt", down=False)
            if buf:
                seg = np.concatenate(buf)
                if len(seg) > engine.SR * 0.3:
                    threading.Thread(target=self.got_speech, args=(seg, 0.0), daemon=True).start()
        elif action == "save":  # 测试用：把 --out 录到的回复写盘
            self.player.save()
        elif action == "clear":
            while not self.utter.empty():
                self.utter.get_nowait()
        elif action == "new_session":
            sid = self.history.new_session()
            return {**self.state(), "ok": True, "session_id": sid}
        elif action == "clear_history":
            n = self.history.clear_memory()
            return {**self.state(), "ok": True, "cleared": n}
        else:
            return {"error": f"unknown action {action}"}
        self.emit_state()
        return self.state()


def make_handler(svc: VoiceService):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

        def _send(self, b: bytes, ctype: str, code=200):
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _json(self, obj, code=200):
            self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", code)

        def _history(self, query: str):
            qs = {k: v[-1] for k, v in parse_qs(query).items()}
            limit = None
            if qs.get("limit"):
                try:
                    limit = int(qs["limit"])
                except ValueError:
                    return self._json({"error": "limit 必须是整数"}, 400)
                if limit < 0:
                    return self._json({"error": "limit 不能为负"}, 400)
            fmt = qs.get("format", "json")
            if fmt not in ("json", "md"):
                return self._json({"error": "format 只能是 json 或 md"}, 400)
            agent, session = qs.get("agent") or None, qs.get("session") or None
            if fmt == "md":
                return self._send(svc.history.markdown(limit, agent, session).encode("utf-8"),
                                  "text/markdown; charset=utf-8")
            snap = svc.history.snapshot(limit, agent, session)
            snap["count"] = len(snap["items"])
            return self._json(snap)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path == "/health":
                return self._json({"ok": True, "load_s": round(svc.load_s, 1)})
            if path == "/state":
                return self._json(svc.state())
            if path == "/history":
                return self._history(url.query)
            if path == "/events":
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q: queue.Queue = queue.Queue()
                svc.subs.append(q)
                q.put({"type": "state", **svc.state()})
                q.put({"type": "history", "t": time.time(), **svc.history_event_body()})
                try:
                    while True:
                        try:
                            ev = q.get(timeout=15)
                            self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    if q in svc.subs:
                        svc.subs.remove(q)
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:  # 含 JSON 语法错误和非 UTF-8 编码
                return self._json({"error": "bad json"}, 400)
            if not isinstance(body, dict):
                return self._json({"error": "body 必须是 JSON 对象"}, 400)
            path = urlsplit(self.path).path
            agent = str(body.get("agent") or "agent")[:40]
            timeout = float(body.get("timeout") or 100)
            if path == "/say":
                text = str(body.get("text", ""))
                if not flag(body.get("wait"), True):
                    if not svc.speakable(text):
                        return self._json({"error": "text 不能为空"}, 400)
                    r = svc.say_async(agent, text)
                    return self._json(r, 200 if r.get("queued") else 429)
                svc.wait_async_idle()
                return self._json(svc.say(agent, text))
            if path == "/listen":
                return self._json({"text": svc.listen(agent, timeout)})
            if path == "/reply":
                svc.wait_async_idle()
                r = svc.say(agent, str(body.get("text", "")))
                if r["heard"]:
                    return self._json({"text": r["heard"], "interrupted": True})
                return self._json({"text": svc.listen(agent, timeout), "interrupted": r["interrupted"]})
            if path == "/control":
                return self._json(svc.control(str(body.get("action")), body.get("value")))
            self._json({"error": "not found"}, 404)

    return H


def utf8_stdio():
    """Windows 下输出被重定向到文件时默认用系统代码页（GBK），server.log 里的中文会乱码：统一改成 UTF-8。"""
    for s in (sys.stdout, sys.stderr):
        if s is not None and hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--tts", default="auto", choices=["auto"] + engine.TTS_NAMES)
    ap.add_argument("--speed", type=float, default=1.1)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--mic", type=int, default=None)
    ap.add_argument("--barge-in", action="store_true", help="关闭回声消除时仍允许打断（戴耳机时用）")
    ap.add_argument("--log", default="", help="把输出写到文件（无控制台启动时用）")
    ap.add_argument("--no-aec", action="store_true", help="关闭回声消除，退回半双工")
    ap.add_argument("--wav", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--history-dir", default="", help="对话记录目录（默认环境变量 AV_HISTORY_DIR 或项目下 history/）")
    ap.add_argument("--no-history", action="store_true", help="对话记录不落盘，只在本次运行的内存里保留")
    a = ap.parse_args()
    utf8_stdio()
    if a.log:
        import faulthandler
        f = open(a.log, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stderr = f
        faulthandler.enable(f)
    svc = VoiceService(a)
    threading.Thread(target=svc.mic_loop, daemon=True).start()
    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            if isinstance(sys.exc_info()[1], ConnectionError):
                return  # 客户端断开（悬浮窗重连、agent 被中断）属正常，不刷日志
            super().handle_error(request, client_address)

    srv = Server(("127.0.0.1", a.port), make_handler(svc))
    srv.daemon_threads = True
    print(f"AgentVoice 就绪 http://127.0.0.1:{a.port}（模型加载 {svc.load_s:.1f}s）", flush=True)
    print(f"对话记录：{svc.history.file_path('md') or '只留在内存（--no-history）'}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        svc.player.save()


if __name__ == "__main__":
    main()
