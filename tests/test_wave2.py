"""Wave 2 离线测试：英文/auto ASR 滤网与纠偏、可插拔 ASR（含 http_asr）、单字秒断与打断归属不丢句、
O(1) 环形缓冲与 ASR 工作线程、有界 SSE、滑动上下文上限、L1 无图 UIA 通道、通用模型接入（5 种线协议 +
custom_http 自定义结构模型 + 3 种动作协议 + 5 种坐标系）、快慢双模型路由、三端契约。

不碰真实鼠标键盘、不联网（HTTP 都打到 127.0.0.1 的临时服务或注入的假响应）、不需要任何 API Key。

  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
import argparse
import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import server  # noqa: E402  只导入，不加载模型
from desktop import cli  # noqa: E402
from desktop import providers as P  # noqa: E402
from desktop.backends import base as bbase  # noqa: E402
from desktop.backends import linux as blinux  # noqa: E402
from desktop.backends import macos as bmac  # noqa: E402
from desktop.backends import uia as buia  # noqa: E402
from desktop.backends import windows as bwin  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner, PlannerError, PlanRequest, PlanStream, PlanTiming, build_messages  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import (COMMON_ROLES, COORD_SPACES, CoordMapper, ElementTable, UIElement,  # noqa: E402
                              image_dims, parse_coord_space)
from desktop.runner import DesktopRunner, uia_match  # noqa: E402

FAKE_KEY = "sk-wave2-0123456789abcdef"
PY = sys.executable


# ======================================================================== 工具

def make_service(directory, out="test.wav", barge_in=False):
    a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=barge_in, no_aec=True,
                           out=out, wav="", speed=1.0, threads=1, tts="auto")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    svc.rec = None
    return svc


class FakeVoice:
    sr = 16000

    def say(self, text, speed):
        return np.zeros(1600, np.float32)


class BusyPlayer:
    """push 后一直“在播”，直到 stop()。"""

    def __init__(self, playing=False):
        self.playing = playing
        self.stopped = 0

    def push(self, x):
        self.playing = True

    def busy(self, tail=0.3):
        return self.playing

    def stop(self):
        self.playing = False
        self.stopped += 1


class FakeVad:
    def __init__(self):
        self.fed = 0
        self.speech = False
        self.segments = []

    def accept_waveform(self, x):
        self.fed += len(x)

    def is_speech_detected(self):
        return self.speech

    def empty(self):
        return not self.segments

    @property
    def front(self):
        start, x = self.segments[0]
        return types.SimpleNamespace(start=start, samples=x)

    def pop(self):
        self.segments.pop(0)


def wait_for(cond, timeout=5.0):
    t = time.time() + timeout
    while time.time() < t:
        if cond():
            return True
        time.sleep(0.01)
    return False


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class FakeResp:
    def __init__(self, lines=None, body=None):
        self.lines = [ln if isinstance(ln, bytes) else ln.encode("utf-8") for ln in (lines or [])]
        self.body = body
        self.closed = False

    def __iter__(self):
        return iter(self.lines)

    def read(self, *a):
        if self.body is not None:
            return self.body if isinstance(self.body, bytes) else self.body.encode("utf-8")
        return b"".join(self.lines)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def sse(*events, done=True):
    out = []
    for ev in events:
        out += ["data: " + (ev if isinstance(ev, str) else json.dumps(ev, ensure_ascii=False)) + "\n", "\n"]
    if done:
        out += ["data: [DONE]\n", "\n"]
    return out


class Capture:
    """注入给 ProviderPlanner 的 urlopen：记录请求并返回预设响应。"""

    def __init__(self, resp):
        self.resp = resp
        self.reqs = []

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp

    @property
    def body(self):
        return json.loads(self.reqs[-1].data.decode("utf-8"))

    def header(self, name):
        for k, v in self.reqs[-1].header_items():
            if k.lower() == name.lower():
                return v
        return None


def spec(base, **kw):
    d = {"extends": base, "name": "t-" + base, "api_key": FAKE_KEY, "base_url": "http://127.0.0.1:9/v1"}
    d.update(kw)
    return P.CustomModelSpec.from_dict(d, P.ProviderRegistry())


def make_req(task="点击确定", vision=None, backend=None):
    b = backend or FakeBackend(platform="windows")
    f = b.capture()
    return PlanRequest(task=task, frame=f, elements=b.elements(f), vision=vision)


def drain(st):
    return "".join(c for _, c in st)


# ======================================================================== 1. ASR
class TestAsrPostprocess(unittest.TestCase):
    def test_default_lang_is_auto(self):
        self.assertEqual(engine.asr_lang({}), "auto")
        self.assertEqual(engine.asr_lang({"AV_ASR_LANG": "zh"}), "zh")
        self.assertEqual(engine.asr_lang({"AV_ASR_LANG": "klingon"}), "auto")
        self.assertNotIn('"AV_ASR_LANG", "zh"', (ROOT / "engine.py").read_text(encoding="utf-8"))

    def test_noise_filter_drops_short_or_quiet_kana_hangul(self):
        short = np.full(8000, 0.2, np.float32)            # 0.5 秒
        quiet = np.full(48000, 0.001, np.float32)          # 3 秒但几乎无声
        loud = (np.sin(np.arange(48000) / 5) * 0.3).astype(np.float32)
        self.assertEqual(engine.noise_filter("はい", short), "")
        self.assertEqual(engine.noise_filter("네", quiet), "")
        self.assertEqual(engine.noise_filter("あの", None), "")
        self.assertEqual(engine.noise_filter("今日はいい天気ですね", loud), "今日はいい天気ですね")  # 有汉字：主体保留
        self.assertEqual(engine.noise_filter("おはようございます", loud), "おはようございます")  # 长且响：可能真在说

    def test_noise_filter_keeps_english_and_mixed(self):
        for t in ("Please open the Python file.", "帮我 run 一下 tests，然后 commit。", "OK", "3 7 5"):
            self.assertEqual(engine.noise_filter(t, np.zeros(1000, np.float32)), t)
        self.assertEqual(engine.noise_filter("好的ね", None), "好的")
        self.assertEqual(engine.noise_filter("open the file 네", None), "open the file")

    def test_default_fixes(self):
        c = engine.compile_fixes(engine.DEFAULT_FIXES)
        f = lambda s: engine.apply_fixes(s, c)  # noqa: E731
        self.assertEqual(f("打开 pyython 和 open ai"), "打开 Python 和 OpenAI")
        self.assertEqual(f("用 deep seek 还是 claude"), "用 DeepSeek 还是 Claude")
        self.assertEqual(f("run it with cloud code and codex"), "run it with Claude Code and Codex")
        self.assertEqual(f("mcp 接到 agent voice"), "MCP 接到 CangjieVoice")
        self.assertEqual(f("go sky dive"), "go skydive")
        self.assertEqual(f("pythonic style"), "pythonic style")  # 整词匹配，不误伤
        self.assertEqual(f("ChatGPT"), "ChatGPT")

    def test_fixes_extend_from_env_json_and_file(self):
        fx = engine.load_fixes({"AV_ASR_FIXES": '{"jason": "JSON", "伯克": "Berk"}'})
        self.assertEqual(fx["jason"], "JSON")
        self.assertEqual(engine.apply_fixes("jason 和 伯克", engine.compile_fixes(fx)), "JSON 和 Berk")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "fix.json"
            p.write_text('{"agent v": "AgentV"}', encoding="utf-8")
            self.assertEqual(engine.load_fixes({"AV_ASR_FIXES": str(p)})["agent v"], "AgentV")
        with mock.patch("builtins.print"):
            self.assertEqual(engine.load_fixes({"AV_ASR_FIXES": "[1,2]"}), engine.DEFAULT_FIXES)

    def test_transcribe_uses_backend_and_cleans(self):
        class Stub(engine.AsrBackend):
            def transcribe_raw(self, samples, sr=16000):
                return "use pyython please ね"
        x = np.zeros(16000, np.float32)
        self.assertEqual(engine.transcribe(Stub(), x), "use Python please")
        self.assertEqual(engine.transcribe(Stub(), x, clean=False), "use pyython please ね")


class TestAsrBackends(unittest.TestCase):
    def test_make_asr_dispatch(self):
        h = engine.make_asr(engine="http_asr", env={"AV_ASR_URL": "http://127.0.0.1:1/v1", "AV_ASR_MODEL": "m"})
        self.assertIsInstance(h, engine.HttpAsr)
        self.assertEqual(h.url, "http://127.0.0.1:1/v1/audio/transcriptions")
        self.assertEqual(h.lang, "auto")
        self.assertEqual(engine.HttpAsr("http://x/audio/transcriptions").url, "http://x/audio/transcriptions")
        with self.assertRaises(ValueError):
            engine.HttpAsr("")

        class Sense(engine.AsrBackend):
            name = "local_sensevoice"

            def __init__(self, threads=2, lang="auto"):
                self.threads, self.lang = threads, lang
        with mock.patch.object(engine.XAsr, "available", staticmethod(lambda: False)), mock.patch.object(engine, "SenseVoiceAsr", Sense), \
                mock.patch.object(engine, "find_whisper_dir", return_value=None), \
                mock.patch("builtins.print"):
            r = engine.make_asr(3, env={"AV_ASR_ENGINE": "local_whisper", "AV_ASR_LANG": "en"})
            self.assertIsInstance(r, Sense)  # 没有 whisper 模型：无缝回退
            self.assertEqual((r.threads, r.lang), (3, "en"))
            self.assertIsInstance(engine.make_asr(env={}), Sense)

    def test_find_whisper_dir_prefers_int8(self):
        with tempfile.TemporaryDirectory() as d:
            m = Path(d)
            (m / "sherpa-onnx-other").mkdir()
            w = m / "sherpa-onnx-whisper-small"
            w.mkdir()
            self.assertIsNone(engine.find_whisper_dir(m, env={}))
            for n in ("small-encoder.onnx", "small-encoder.int8.onnx", "small-decoder.int8.onnx", "small-tokens.txt"):
                (w / n).write_bytes(b"x")
            self.assertEqual(engine.find_whisper_dir(m, env={}), w)
            enc, dec, tok = engine.whisper_files(w)
            self.assertTrue(enc.endswith("small-encoder.int8.onnx"))
            self.assertTrue(dec.endswith("small-decoder.int8.onnx"))
            self.assertEqual(engine.find_whisper_dir(Path(d) / "none", env={"AV_WHISPER_DIR": str(w)}), w)

    def test_wav_bytes_round_trip(self):
        x = (np.sin(np.arange(1600) / 3) * 0.5).astype(np.float32)
        with wave.open(io.BytesIO(engine.wav_bytes(x)), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (1, 2, 16000, 1600))

    def test_http_asr_real_multipart_round_trip(self):
        seen = {}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return None

            def do_POST(self):
                seen["path"] = self.path
                seen["auth"] = self.headers.get("Authorization")
                seen["ctype"] = self.headers.get("Content-Type")
                seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
                if seen["auth"] != "Bearer " + FAKE_KEY:
                    self.send_response(401)
                    body = json.dumps({"error": "bad key " + str(seen["auth"])}).encode()
                else:
                    self.send_response(200)
                    body = json.dumps({"text": "open the pyython file"}).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
            asr = engine.HttpAsr(url, FAKE_KEY, "whisper-large", lang="en", timeout=10)
            text = engine.transcribe(asr, np.zeros(8000, np.float32))
            self.assertEqual(text, "open the Python file")
            self.assertEqual(seen["path"], "/v1/audio/transcriptions")
            self.assertTrue(seen["ctype"].startswith("multipart/form-data; boundary="))
            body = seen["body"]
            self.assertIn(b'name="model"\r\n\r\nwhisper-large', body)
            self.assertIn(b'name="language"\r\n\r\nen', body)
            self.assertIn(b'filename="speech.wav"', body)
            wav_start = body.index(b"RIFF")
            with wave.open(io.BytesIO(body[wav_start:wav_start + 44 + 16000]), "rb") as w:
                self.assertEqual(w.getnframes(), 8000)
            bad = engine.HttpAsr(url, "sk-wrongkey-987654321", timeout=10)
            with self.assertRaises(RuntimeError) as cm:
                bad.transcribe_raw(np.zeros(800, np.float32))
            self.assertIn("401", str(cm.exception))
            self.assertNotIn("sk-wrongkey-987654321", str(cm.exception))
        finally:
            srv.shutdown()
            srv.server_close()


# ======================================================================== 2. 插话 / 打断 / 环形缓冲 / SSE
class TestQuickStop(unittest.TestCase):
    def test_quick_words(self):
        for t in ("停", "停！", "等等", "等一下。", "停停停", "不对", "取消", "住手", "Stop!", "stop stop", "Wait.",
                  "no", "Cancel", "hold on", "pause", "别", "换"):
            self.assertTrue(server.is_quick_stop(t), t)
        for t in ("停车场在哪", "stop the music", "no problem", "等我一下下再说吧", "", "好的", "停 the"):
            self.assertFalse(server.is_quick_stop(t), t)

    def test_barge_defaults(self):
        self.assertEqual(server.BARGE_DELAY, 0.25)
        self.assertEqual(server.BARGE_WINDOW, 0.22)
        self.assertEqual(server.BARGE_POLL, 0.15)
        self.assertEqual(server.INTERRUPT_GRACE, 4.0)
        with mock.patch.dict(os.environ, {"AV_BARGE_DELAY": "0.6"}):
            self.assertEqual(server.env_float("AV_BARGE_DELAY", 0.25, 0, 5), 0.6)
        with mock.patch.dict(os.environ, {"AV_BARGE_DELAY": "abc"}):
            self.assertEqual(server.env_float("AV_BARGE_DELAY", 0.25, 0, 5), 0.25)
        src = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("np.roll(", src)
        self.assertNotIn("else 2.0", src)

    def test_noise_rules_keep_single_english_words(self):
        self.assertTrue(server.VoiceService.looks_like_noise("The."))
        self.assertTrue(server.VoiceService.looks_like_noise("、"))
        for t in ("Yes.", "Python", "open the file", "3 7 5", "好"):
            self.assertFalse(server.VoiceService.looks_like_noise(t), t)


class TestInterrupt(TempDirCase):
    def test_trigger_interrupt_clears_async_say_queue(self):
        svc = self._svc()
        for text in ("one", "two", "three"):
            svc.say_queue.put(("agent", text))
        svc.async_pending = 3
        svc.trigger_interrupt("vad")
        self.assertTrue(svc.say_queue.empty())
        self.assertEqual(svc.async_pending, 0)

    def _say_in_thread(self, svc, text="这是一段很长的回答，我们慢慢说。"):
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", svc.say("claude", text)), daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: svc.speaking_agent == "claude" and svc.player.playing))
        return t, out

    def _svc(self):
        svc = make_service(self.dir, out="")
        svc.voice, svc.player = FakeVoice(), BusyPlayer()
        return svc

    def test_late_sentence_after_say_finally_is_not_lost(self):
        """旧 bug：say() 的 finally 先清空 speaking_agent，随后才识别完的插话整句被丢弃 / 错投。"""
        svc = self._svc()
        t, out = self._say_in_thread(svc)
        svc.trigger_interrupt("停")
        self.assertEqual(svc.player.stopped, 1)
        self.assertTrue(wait_for(lambda: svc.speaking_agent == ""))  # finally 已跑完
        seg = np.zeros(16000, np.float32)
        with mock.patch.object(server.engine, "transcribe", return_value="帮我换成英文版本"):
            svc.got_speech(seg, 0.3)
        t.join(5)
        self.assertEqual(out["r"], {"interrupted": True, "heard": "帮我换成英文版本"})
        it = svc.history.query()[-1]
        self.assertEqual((it["role"], it["agent"], it["interrupted"]), ("user", "claude", True))
        # say 已经返回、仍在 4 秒窗口内：进待听队列，下一次 listen 拿得到
        with mock.patch.object(server.engine, "transcribe", return_value="还有一件事情要说"):
            svc.got_speech(seg, 0.3)
        self.assertEqual(svc.listen("claude", 1), "还有一件事情要说")
        self.assertTrue(svc.history.query()[-1]["interrupted"])
        # 窗口过期后恢复普通路径
        svc.interrupt_deadline = time.time() - 1
        self.assertEqual(svc.interrupt_owner(), "")

    def test_single_char_stop_interrupts_immediately(self):
        svc = self._svc()
        t, out = self._say_in_thread(svc)
        with mock.patch.object(server.engine, "transcribe", return_value="停"):
            svc.got_speech(np.zeros(4000, np.float32), 0.3)
        t.join(5)
        self.assertGreaterEqual(svc.player.stopped, 1)
        self.assertEqual(out["r"], {"interrupted": True, "heard": "停"})
        self.assertEqual(svc.interrupt_epoch, 1)

    def test_quick_word_that_agent_is_saying_is_treated_as_echo(self):
        svc = self._svc()
        t, out = self._say_in_thread(svc, "等一下，我先查查资料。")
        with mock.patch.object(server.engine, "transcribe", return_value="等"):
            svc.got_speech(np.zeros(4000, np.float32), 0.3)
        self.assertFalse(svc.interrupt.is_set())
        self.assertEqual(svc.utter.qsize(), 0)
        svc.player.stop()
        t.join(5)
        self.assertFalse(out["r"]["interrupted"])

    def test_probe_quick_and_meaningful(self):
        svc = self._svc()
        t, out = self._say_in_thread(svc)
        with mock.patch.object(server.engine, "transcribe", return_value="嗯"):
            svc.handle_probe(np.zeros(3600, np.float32), svc.say_start)
        self.assertFalse(svc.interrupt.is_set())
        with mock.patch.object(server.engine, "transcribe", return_value="Stop"):
            svc.handle_probe(np.zeros(3600, np.float32), svc.say_start + 1)  # 已换了一句：作废
        self.assertFalse(svc.interrupt.is_set())
        with mock.patch.object(server.engine, "transcribe", return_value="Stop"):
            svc.handle_probe(np.zeros(3600, np.float32), svc.say_start)
        self.assertTrue(svc.interrupt.is_set())
        t.join(6)
        self.assertTrue(out["r"]["interrupted"])

    def test_button_stop_has_no_grace_window(self):
        svc = self._svc()
        t, out = self._say_in_thread(svc)
        svc.control("stop")
        t.join(5)
        self.assertTrue(out["r"]["interrupted"])
        self.assertIsNone(out["r"]["heard"])
        self.assertEqual(svc.interrupt_owner(), "")


class TestRingBuffer(unittest.TestCase):
    def test_matches_naive_buffer(self):
        rng = np.random.default_rng(1)
        rb = server.RingBuffer(1000)
        ref = np.zeros(0, np.float32)
        for _ in range(300):
            n = int(rng.integers(1, 700))
            x = rng.standard_normal(n).astype(np.float32)
            rb.write(x)
            ref = np.concatenate([ref, x])[-5000:]
            total = rb.total
            self.assertTrue(np.array_equal(rb.last(1000), ref[-1000:]))
            a0 = total - int(rng.integers(1, 1000))
            self.assertTrue(np.array_equal(rb.read(a0, total), ref[max(0, len(ref) - (total - a0)):]))
        self.assertEqual(len(rb.read(rb.total - 5000, rb.total)), 1000)  # 早于缓冲的部分被裁掉
        self.assertEqual(len(rb.read(rb.total, rb.total + 10)), 0)
        rb.write(np.arange(2500, dtype=np.float32))  # 比容量还长
        self.assertTrue(np.array_equal(rb.last(1000), np.arange(1500, 2500, dtype=np.float32)))

    def test_write_cost_independent_of_capacity(self):
        chunk = np.ones(512, np.float32)

        def cost(cap):
            rb = server.RingBuffer(cap)
            t = time.perf_counter()
            for _ in range(3000):
                rb.write(chunk)
            return time.perf_counter() - t
        small, big = min(cost(16000) for _ in range(3)), min(cost(16000 * 300) for _ in range(3))
        self.assertLess(big, small * 4 + 0.02)
        ring = np.zeros(16000 * 30, np.float32)
        t = time.perf_counter()
        for _ in range(300):
            ring = np.roll(ring, -512)
            ring[-512:] = chunk
        roll_per = (time.perf_counter() - t) / 300
        self.assertLess(min(cost(16000 * 30) for _ in range(3)) / 3000, roll_per / 5)


class TestMicPipeline(TempDirCase):
    def _svc(self):
        svc = make_service(self.dir, out="", barge_in=True)
        svc.vad, svc.player = FakeVad(), BusyPlayer(playing=True)
        svc.speaking_agent, svc.say_text = "claude", "今天天气不错"
        svc.say_start = time.time() - 1
        svc.start_asr_worker = lambda: None  # 只看投递，不起线程
        return svc

    def test_aec_quiet_speech_interrupts_without_probe(self):
        svc = self._svc()
        svc.vad.speech = True
        svc.aec = mock.Mock()
        svc.aec.near.side_effect = lambda x: x
        with mock.patch.object(svc, "trigger_interrupt") as interrupt, mock.patch.object(svc, "submit_probe") as probe:
            for i in range(6):
                svc.process_chunk(np.full(512, 0.008, np.float32), now=1 + i * 0.032)
            interrupt.assert_not_called()
            svc.process_chunk(np.full(512, 0.008, np.float32), now=2)
            interrupt.assert_called_once_with("vad")
            probe.assert_not_called()

    def test_user_speech_cancels_ack_and_stops_backchannel_and_aec_barge_in(self):
        svc = self._svc()
        svc.vad.speech = True
        svc.speaking_agent = ""
        pending = threading.Event()
        svc._ack_cancel = pending
        svc.process_chunk(np.full(512, 0.03, np.float32), now=1)
        self.assertTrue(pending.is_set())
        self.assertEqual(svc.player.stopped, 1)
        self.assertTrue(svc.user_speaking)
        svc.speaking_agent = "agent"
        svc.player.playing = True
        svc.aec = mock.Mock()
        svc.aec.near.side_effect = lambda x: x
        with mock.patch.object(svc, "submit_probe") as probe:
            svc.process_chunk(np.full(4096, 0.03, np.float32), now=2)
        self.assertTrue(svc.interrupt.is_set())
        self.assertFalse(svc.player.playing)
        probe.assert_not_called()

    def test_mic_thread_never_decodes_and_probes_once(self):
        svc = self._svc()
        svc.vad.speech = True
        with mock.patch.object(server.engine, "transcribe", side_effect=AssertionError("mic 线程里不能解码")):
            now = 100.0
            for i in range(20):
                svc.process_chunk(np.full(512, i, np.float32), now=now)
                now += 0.2
        jobs = []
        while not svc.asr_q.empty():
            jobs.append(svc.asr_q.get_nowait()[2])
        self.assertEqual([j[0] for j in jobs], ["probe"])  # 探测只排一个（probe_pending）
        self.assertEqual(len(jobs[0][1]), 7 * 512)  # 第 7 块时人声累计 0.224 秒 > 0.22 秒窗口
        self.assertEqual(svc.ring.total, 20 * 512)

    def test_probe_waits_barge_delay_and_window(self):
        svc = self._svc()
        svc.vad.speech = True
        svc.say_start = time.time()  # 刚开口：BARGE_DELAY 之内不判
        svc.process_chunk(np.zeros(4096, np.float32), now=1.0)
        self.assertTrue(svc.asr_q.empty())
        svc.say_start = time.time() - 1
        svc.speech_run = 0
        svc.process_chunk(np.zeros(2048, np.float32), now=2.0)  # 0.128 秒 < 0.22 秒窗口
        self.assertTrue(svc.asr_q.empty())
        svc.process_chunk(np.zeros(2048, np.float32), now=3.0)  # 累计 0.256 秒
        self.assertEqual(svc.asr_q.get_nowait()[2][0], "probe")

    def test_segment_gets_pre_roll_from_ring(self):
        svc = self._svc()
        svc.player.playing = False
        ramp = np.arange(16000, dtype=np.float32)
        for i in range(0, 16000, 500):
            svc.process_chunk(ramp[i:i + 500], now=float(i))
        svc.vad.segments = [(9000, np.full(1000, -1, np.float32))]
        svc.process_chunk(np.zeros(10, np.float32), now=99.0)
        prio, _, job = svc.asr_q.get_nowait()
        self.assertEqual((prio, job[0]), (1, "seg"))
        seg = job[1]
        pre = int(16000 * server.PRE_ROLL_S)
        self.assertEqual(len(seg), pre + 1000)
        self.assertTrue(np.array_equal(seg[:pre], ramp[9000 - pre:9000]))

    def test_probe_has_priority_and_worker_delivers(self):
        svc = make_service(self.dir)
        svc.start_asr_worker = lambda: None
        svc.submit_segment(np.zeros(100, np.float32), 0.3)
        svc.speaking_agent = "x"
        svc.submit_probe(np.zeros(100, np.float32))
        self.assertEqual(svc.asr_q.get_nowait()[2][0], "probe")
        self.assertEqual(svc.asr_q.get_nowait()[2][0], "seg")
        svc2 = make_service(self.dir)
        svc2.listeners["opencode"] = 1
        with mock.patch.object(server.engine, "transcribe", return_value="帮我看看明天的天气"):
            svc2.submit_segment(np.zeros(16000, np.float32), 0.3)
            svc2.asr_q.join()
        self.assertEqual(svc2.utter.get_nowait()[1], "帮我看看明天的天气")
        self.assertGreater(svc2.last_user_end, 0)


class TestBoundedSSE(TempDirCase):
    def test_emit_drops_oldest(self):
        svc = make_service(self.dir)
        q = svc.subscribe()
        self.assertEqual(q.maxsize, server.SSE_MAX)
        for i in range(1000):
            svc.emit("level", i=i)
        self.assertEqual(q.qsize(), server.SSE_MAX)
        self.assertEqual(q.get_nowait()["i"], 1000 - server.SSE_MAX)
        svc.unsubscribe(q)
        self.assertEqual(svc.subs, [])

    def test_http_events_uses_bounded_queue(self):
        svc = make_service(self.dir)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            import urllib.request
            r = urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/events", timeout=5)
            first = r.readline().decode("utf-8")
            self.assertTrue(first.startswith("data: "))
            self.assertEqual(len(svc.subs), 1)
            self.assertEqual(svc.subs[0].maxsize, server.SSE_MAX)
            r.close()
        finally:
            srv.shutdown()
            srv.server_close()


# ======================================================================== 3. runner：滑动窗口 + L1 无图通道
class TestRunnerWindowAndTextFirst(unittest.TestCase):
    def test_history_capped_at_six_forever(self):
        planner = FakePlanner(responses=lambda req: "scroll down 1\n")
        r = DesktopRunner(FakeBackend(), planner, mode="drive", instant=False, max_rounds=40)
        rep = r.run("把页面往下翻到底")
        self.assertEqual(rep.rounds, 40)
        lens = [len(q.history) for q in planner.requests]
        self.assertLessEqual(max(lens), 6)
        self.assertEqual(lens[-1], 6)
        sizes = [len(build_messages(q, nonce="n")[1]["content"][0]["text"]) for q in planner.requests[5:]]
        self.assertLess(max(sizes) - min(sizes), 40)  # 第 40 轮与第 6 轮提示词一样长

    def test_remember_truncates(self):
        r = DesktopRunner(FakeBackend(), FakePlanner(), max_history=3)
        h = []
        for i in range(10):
            r.remember(h, f"第{i}条 " + "x" * 500)
        self.assertEqual(len(h), 3)
        self.assertTrue(h[0].startswith("第7条"))
        self.assertTrue(all(len(x) <= 160 for x in h))

    def test_uia_match(self):
        els = FakeBackend().elements()
        self.assertEqual(uia_match("点击确定", els)[1].id, 2)
        self.assertEqual(uia_match("点击确定", els)[0], 1.0)
        self.assertLess(uia_match("打开右上角的蓝色图标", els)[0], 0.75)
        en = ElementTable([UIElement(1, "button", "Save As", (0, 0, 10, 10)), UIElement(2, "button", "X", (0, 0, 5, 5))])
        self.assertEqual(uia_match("please click save as now", en)[1].id, 1)
        self.assertEqual(uia_match("x", en)[0], 0.0)  # 单字符控件名不参与

    def test_text_first_round_has_no_image(self):
        planner = FakePlanner(responses=["click #2\n"])
        rep = DesktopRunner(FakeBackend(), planner, instant=False).run("点击确定")
        self.assertIs(planner.requests[0].vision, False)
        self.assertEqual(rep.timing["vision"], [False])
        self.assertTrue(rep.timing["text_first"].startswith("uia#2"))
        self.assertEqual(rep.results[0].status, "dry-run")
        msgs = build_messages(planner.requests[0], vision=True, image_format="png")
        self.assertIsInstance(msgs[1]["content"], str)  # DeepSeek 规划器同样不带截图

    def test_low_match_uses_vision(self):
        planner = FakePlanner(responses=['done "看到了"\n'])
        rep = DesktopRunner(FakeBackend(), planner, instant=False).run("打开右上角那个蓝色的图标")
        self.assertIsNone(planner.requests[0].vision)
        self.assertEqual(rep.timing["vision"], [True])
        self.assertTrue(rep.timing["text_first"].startswith("low-match"))

    def test_no_hit_upgrades_to_vision_even_in_dry_run(self):
        planner = FakePlanner(responses=['say "元素表里看不出来"\n', "click 500 300\n"])
        rep = DesktopRunner(FakeBackend(), planner, instant=False).run("点击确定")
        self.assertEqual([q.vision for q in planner.requests], [False, None])
        self.assertEqual(rep.timing["vision_upgrade"], "no-hit")
        self.assertEqual(rep.rounds, 2)
        self.assertEqual(rep.results[-1].command.to_dsl(), "click 640 240")

    def test_static_screen_upgrades_next_round(self):
        planner = FakePlanner(responses=["click #2\n", 'done "好了"\n'])
        rep = DesktopRunner(FakeBackend(), planner, mode="drive", instant=False).run("点击确定")
        self.assertEqual([q.vision for q in planner.requests], [False, None])
        self.assertEqual(rep.timing["vision_upgrade"], "static")
        self.assertEqual(rep.done, "好了")

    def test_text_first_off_and_vision_false_planner(self):
        planner = FakePlanner(responses=["click #2\n"])
        DesktopRunner(FakeBackend(), planner, instant=False, text_first="off").run("点击确定")
        self.assertIsNone(planner.requests[0].vision)
        p = P.ProviderPlanner(spec("openai-chat", vision=False))
        r = DesktopRunner(FakeBackend(elements=[]), p, instant=False)
        self.assertEqual(r.text_first_decision(ElementTable(), "随便"), (True, "vision=False"))
        with self.assertRaises(ValueError):
            DesktopRunner(FakeBackend(), planner, text_first="sometimes")


# ======================================================================== 4. 坐标系
class TestCoordSpaces(unittest.TestCase):
    W, H = 1920, 1080

    def test_all_five_spaces(self):
        W, H = self.W, self.H
        self.assertEqual(set(COORD_SPACES), {"norm1000", "norm1", "pixel", "image_pixel", "box_yx"})
        self.assertEqual(CoordMapper("norm1000", W, H).to_px(500, 500), (960, 540))
        self.assertEqual(CoordMapper("norm1", W, H).to_px(0.5, 0.5), (960, 540))
        self.assertEqual(CoordMapper("norm1", W, H).to_px(1.0, 1.0), (W - 1, H - 1))
        self.assertEqual(CoordMapper("pixel", W, H).to_px(5000, -3), (W - 1, 0))
        img = image_dims(W, H, 1024)
        self.assertEqual(img, (1024, 576))
        m = CoordMapper("image_pixel", W, H, img)
        self.assertEqual(m.to_px(0, 0), (0, 0))
        self.assertEqual(m.to_px(1023, 575), (W - 1, H - 1))
        self.assertEqual(m.to_px(512, 288), (960, 540))
        same = CoordMapper("image_pixel", W, H, (W, H))
        for x, y in ((0, 0), (17, 33), (W - 1, H - 1)):
            self.assertEqual(same.to_px(x, y), (x, y))  # 同尺寸无损恒等
        yx = CoordMapper("box_yx", W, H)
        self.assertEqual(yx.to_px(250, 500), CoordMapper("norm1000", W, H).to_px(500, 250))
        self.assertEqual(yx.box_to_px(100, 200, 300, 400), CoordMapper("norm1000", W, H).to_px(300, 200))
        self.assertEqual(CoordMapper("norm1000", W, H).box_to_px(100, 200, 300, 400), (384, 324))

    def test_round_trip_from_px(self):
        for sp in COORD_SPACES:
            m = CoordMapper(sp, self.W, self.H, image_dims(self.W, self.H, 1280))
            for x, y in ((0, 0), (960, 540), (1919, 1079), (333, 777)):
                a, b = m.from_px(x, y)
                bx, by = m.to_px(a, b)
                tol = 1 if sp in ("pixel", "norm1") else 2
                self.assertLessEqual(abs(bx - x), tol, (sp, x, y))
                self.assertLessEqual(abs(by - y), tol, (sp, x, y))

    def test_parse_and_aliases(self):
        self.assertEqual(parse_coord_space("px"), "pixel")
        self.assertEqual(parse_coord_space("box-2d"), "box_yx")
        with self.assertRaises(ValueError):
            parse_coord_space("polar")

    def test_line_parser_every_space(self):
        W, H = self.W, self.H
        self.assertEqual(LineParser(W, H, "norm1").parse_line("click 0.5 0.5").x, 960)
        self.assertEqual(LineParser(W, H, "px").space, "px")
        c = LineParser(W, H, "box_yx").parse_line("click 250 500")
        self.assertEqual((c.x, c.y), CoordMapper("norm1000", W, H).to_px(500, 250))
        c = LineParser(W, H, "box_yx").parse_line("click 100 200 300 400 right")
        self.assertEqual((c.x, c.y, c.button), (*CoordMapper("norm1000", W, H).to_px(300, 200), "right"))
        c = LineParser(W, H, "image_pixel", image_size=(1024, 576)).parse_line("drag 0 0 1023 575")
        self.assertEqual((c.x, c.y, c.x2, c.y2), (0, 0, W - 1, H - 1))
        c = LineParser(W, H, "pixel").parse_line("scroll 10 20 down 2")
        self.assertEqual((c.x, c.y, c.amount), (10, 20, 2))
        with self.assertRaises(ValueError):
            LineParser(W, H, "weird")

    def test_element_prompt_uses_model_space(self):
        t = ElementTable([UIElement(1, "button", "确定", (950, 530, 20, 20))])
        self.assertIn("@ 500,500", t.to_prompt(self.W, self.H))
        self.assertIn("@ 0.5", t.to_prompt(self.W, self.H, CoordMapper("norm1", self.W, self.H)))
        self.assertIn("@ 960,540", t.to_prompt(self.W, self.H, CoordMapper("pixel", self.W, self.H)))


# ======================================================================== 5. 模型规格 / 注册表
class TestSpecsAndRegistry(unittest.TestCase):
    def test_presets_cover_all_wire_formats(self):
        reg = P.ProviderRegistry()
        for need in ("deepseek-v4.1-flash-1214", "openai-chat", "openai-responses", "anthropic", "gemini",
                     "qwen-vl", "openrouter", "vllm", "ollama", "lmstudio", "anthropic-computer-use"):
            self.assertIn(need, reg.names())
        self.assertEqual({reg.get(n).wire_format for n in reg.names()},
                         {"openai_chat", "openai_responses", "anthropic", "gemini"})
        ds = reg.get("deepseek")
        self.assertEqual((ds.thinking, ds.coord_space), ("disabled", "norm1000"))
        self.assertEqual(reg.get("claude").name, "anthropic")
        with self.assertRaises(KeyError):
            reg.get("nope")

    def test_validation(self):
        with self.assertRaises(ValueError):
            P.CustomModelSpec.from_dict({"name": "a", "wire_fromat": "openai_chat"})  # 拼错键名
        with self.assertRaises(ValueError):
            P.CustomModelSpec.from_dict({"name": "a", "wire_format": "soap"})
        with self.assertRaises(ValueError):
            P.CustomModelSpec.from_dict({"name": "a", "auth": "magic"})
        with self.assertRaises(ValueError):
            P.CustomModelSpec.from_dict({"name": "a", "coord_space": "polar"})
        with self.assertRaises(ValueError):
            P.CustomModelSpec.from_dict({"name": "a", "action_protocol": "telepathy"})
        with self.assertRaises(ValueError):
            P.CustomModelSpec.from_dict({"name": "a", "wire_format": "custom_http", "endpoint": "http://x"})
        s = P.CustomModelSpec.from_dict({"name": "a", "auth": "header:X-Token", "image_format": "jpg"})
        self.assertEqual((s.auth, s.image_format), ("header:X-Token", "jpeg"))

    def test_extends_merges_and_never_overwrites_preset(self):
        reg = P.ProviderRegistry()
        s = P.CustomModelSpec.from_dict({"extends": "anthropic", "extra_headers": {"x-extra": "1"}, "model": "m2"}, reg)
        self.assertEqual(s.name, "custom:anthropic")
        self.assertEqual(s.extra_headers, {"anthropic-version": "2023-06-01", "x-extra": "1"})
        reg.register(s)
        self.assertEqual(reg.get("anthropic").model, P.PRESETS["anthropic"]["model"])

    def test_key_from_env_and_public_hides_key(self):
        s = P.CustomModelSpec.from_dict({"name": "g", "api_key_env": "A_KEY, B_KEY", "model": "m", "model_env": "M_ENV"})
        env = {"B_KEY": FAKE_KEY, "M_ENV": "override"}
        self.assertEqual(s.resolve_key(env), FAKE_KEY)
        self.assertEqual(s.resolve_model(env), "override")
        pub = json.dumps(s.public(env))
        self.assertNotIn(FAKE_KEY, pub)
        self.assertIn('"api_key_set": true', pub)
        self.assertEqual(P.CustomModelSpec.from_dict({"name": "k", "api_key": FAKE_KEY}).to_dict()["api_key"], "***")

    def test_load_model_config_forms(self):
        reg = P.ProviderRegistry()
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "models.json"
            f.write_text(json.dumps({
                "providers": {"my-fast": {"extends": "ollama", "model": "tiny"},
                              "my-http": {"wire_format": "custom_http", "endpoint": "http://127.0.0.1:1/gen",
                                          "request_template": {"q": "{{prompt}}"}, "stream": False,
                                          "response_text_path": "out", "auth": "none"}},
                "fast": "my-fast", "strong": {"extends": "anthropic", "name": "my-strong"}}), encoding="utf-8")
            cfg = P.load_model_config(str(f), reg)
        self.assertEqual(cfg["fast"].model, "tiny")
        self.assertEqual(cfg["strong"].name, "my-strong")
        self.assertEqual(cfg["default"].name, "my-fast")
        self.assertEqual(set(cfg["registered"]), {"my-fast", "my-http", "my-strong"})
        self.assertIn("my-http", reg)
        one = P.load_model_config({"name": "solo", "extends": "gemini"}, reg)
        self.assertEqual(one["default"].wire_format, "gemini")
        lst = P.load_model_config([{"name": "l1", "extends": "vllm"}, {"name": "l2", "extends": "lmstudio"}], reg)
        self.assertEqual(lst["default"].name, "l1")
        self.assertEqual(P.resolve_spec('{"name": "inline", "extends": "openai-chat"}', reg).name, "inline")

    def test_path_and_template_helpers(self):
        obj = {"a": {"b": [{"c": "x"}, {"c": "y"}]}, "candidates": [{"content": {"parts": [{"text": "t"}]}}]}
        self.assertEqual(P.get_path(obj, "a.b.1.c"), "y")
        self.assertEqual(P.get_path(obj, "candidates[0].content.parts[0].text"), "t")
        self.assertIsNone(P.get_path(obj, "a.b.9.c"))
        out = P.fill_template({"m": "{{model}}", "n": "{{max_tokens}}", "s": "sys={{system}}", "keep": "{{unknown}}",
                               "msgs": "{{messages}}"},
                              {"model": "x", "max_tokens": 9, "system": "S", "messages": [{"role": "user"}]})
        self.assertEqual(out, {"m": "x", "n": 9, "s": "sys=S", "keep": "{{unknown}}", "msgs": [{"role": "user"}]})

    def test_apply_auth_modes(self):
        def run(auth, **kw):
            s = P.CustomModelSpec.from_dict({"name": "a", "auth": auth, **kw})
            h = {}
            url = P.apply_auth(s, "http://h/p?x=1", h, FAKE_KEY)
            return url, h
        self.assertEqual(run("bearer")[1], {"Authorization": "Bearer " + FAKE_KEY})
        self.assertEqual(run("x-api-key")[1], {"x-api-key": FAKE_KEY})
        self.assertEqual(run("header:X-Goog-Api-Key")[1], {"X-Goog-Api-Key": FAKE_KEY})
        self.assertEqual(run("query", query_param="k")[0], f"http://h/p?x=1&k={FAKE_KEY}")
        self.assertEqual(run("none"), ("http://h/p?x=1", {}))


# ======================================================================== 6. 动作协议
class TestActionProtocols(unittest.TestCase):
    def test_action_to_dsl_aliases(self):
        f = P.action_to_dsl
        self.assertEqual(f({"action": "click", "element": 3}), ["click #3"])
        self.assertEqual(f({"action": "left_click", "coordinate": [10, 20]}), ["click 10 20"])
        self.assertEqual(f({"action": "right_click", "x": 1, "y": 2}), ["click 1 2 right"])
        self.assertEqual(f({"action": "click", "x": 100, "y": 900}, "box_yx"), ["click 900 100"])
        self.assertEqual(f({"action": "click", "box_2d": [1, 2, 3, 4]}), ["click 1 2 3 4"])
        self.assertEqual(f({"action": "double_click", "x": 1.5, "y": 2}), ["double 1.5 2"])
        self.assertEqual(f({"action": "left_click_drag", "start_coordinate": [1, 2], "coordinate": [3, 4]}), ["drag 1 2 3 4"])
        self.assertEqual(f({"action": "scroll", "scroll_direction": "up", "scroll_amount": 3, "coordinate": [5, 6]}),
                         ["scroll 5 6 up 3"])
        self.assertEqual(f({"action": "type", "text": '你"好'}), ['type "你\\"好"'])
        self.assertEqual(f({"action": "type", "element": 1, "text": "x"}), ['type #1 "x"'])
        self.assertEqual(f({"action": "key", "text": "ctrl + shift + t"}), ["press ctrl+shift+t"])
        self.assertEqual(f({"action": "hotkey", "keys": ["cmd", "c"]}), ["press cmd+c"])
        self.assertEqual(f({"action": "wait", "duration": 2}), ["wait 2"])
        self.assertEqual(f({"action": "open_url", "url": "https://x.cn"}), ['open "https://x.cn"'])
        self.assertEqual(f({"action": "finish", "summary": "好"}), ['done "好"'])
        self.assertEqual(f({"action": "screenshot"}), [])
        self.assertEqual(f({"actions": [{"action": "click", "element": 1}, {"action": "done"}]}), ["click #1", "done"])
        self.assertEqual(f({"action": "teleport"}), [])

    def test_emitter_json_lines_streaming_and_truncation(self):
        e = P.DslEmitter("json_actions", "norm1000")
        self.assertEqual(e.text('{"action":"click","ele'), "")
        self.assertEqual(e.text('ment":2}\n{"action":"type","text":"hi"}\n'), 'click #2\ntype "hi"\n')
        self.assertEqual(e.text("press enter\n"), "press enter\n")  # 非 JSON 行按 DSL 透传
        self.assertEqual(e.text('{"action":"click","x":5'), "")
        self.assertEqual(e.finish(truncated=True), "")  # 截断的半行 JSON 丢弃
        self.assertEqual(e.bad, 1)
        e2 = P.DslEmitter("json_actions", "norm1000")
        self.assertEqual(e2.text('[{"action":"done","text":"ok"}]'), "")
        self.assertEqual(e2.finish(False), 'done "ok"\n')

    def test_emitter_tool_call_and_text_fallback(self):
        e = P.DslEmitter("tool_call", "pixel")
        self.assertEqual(e.text("我来点一下"), "")
        self.assertEqual(e.tool(P.TOOL_NAME, '{"action":"left_click","coordinate":[7,8]}'), "click 7 8\n")
        self.assertEqual(e.tool("type", {"text": "x"}), 'type "x"\n')  # 工具名即动作名
        self.assertEqual(e.finish(False), "")
        e2 = P.DslEmitter("tool_call", "pixel")
        e2.text('{"action":"done","text":"没工具"}\n')
        self.assertEqual(e2.finish(False), 'done "没工具"\n')


# ======================================================================== 7. 五种线协议 + custom_http
class TestWireFormats(unittest.TestCase):
    def test_openai_chat_deepseek_preset_streaming_dsl(self):
        cap = Capture(FakeResp(sse({"choices": [{"delta": {"content": "click #2\nty"}}]},
                                   {"choices": [{"delta": {"content": 'pe "hi"\n'}, "finish_reason": "stop"}]},
                                   {"choices": [], "usage": {"total_tokens": 9}})))
        p = P.ProviderPlanner(spec("deepseek-v4.1-flash-1214"), urlopen=cap)
        st = p.stream(make_req())
        self.assertEqual(drain(st), 'click #2\ntype "hi"\n')
        self.assertEqual(cap.reqs[0].full_url, "http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(cap.header("Authorization"), "Bearer " + FAKE_KEY)
        b = cap.body
        self.assertEqual(b["thinking"], {"type": "disabled"})
        self.assertEqual(b["stream_options"], {"include_usage": True})
        self.assertTrue(b["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/"))
        self.assertIn("norm1000", b["messages"][0]["content"])
        self.assertEqual((st.timing.finish_reason, st.timing.usage), ("stop", {"total_tokens": 9}))
        self.assertEqual(st.coordinate_space, "norm1000")

    def test_openai_chat_truncation_and_text_only(self):
        cap = Capture(FakeResp(sse({"choices": [{"delta": {"content": "click #2\nclick 64"}, "finish_reason": "length"}]})))
        p = P.ProviderPlanner(spec("openai-chat"), urlopen=cap)
        st = p.stream(make_req(vision=False))
        drain(st)
        self.assertTrue(st.timing.truncated)
        self.assertIsInstance(cap.body["messages"][1]["content"], str)  # 无图通道：不上传截图
        self.assertIn("max_completion_tokens", cap.body)
        rep = DesktopRunner(FakeBackend(), P.ProviderPlanner(spec("openai-chat"), urlopen=Capture(FakeResp(
            sse({"choices": [{"delta": {"content": "click #2\nclick 64"}, "finish_reason": "length"}]})))),
            instant=False).run("点击确定")
        self.assertEqual([r.command.element_id for r in rep.results], [2])
        self.assertTrue(rep.truncated)

    def test_openai_chat_tool_call_streaming(self):
        evs = sse({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": P.TOOL_NAME, "arguments": '{"act'}}]}}]},
                  {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'ion":"click","element":2}'}}]}}]},
                  {"choices": [{"delta": {"tool_calls": [{"index": 1, "function": {"name": P.TOOL_NAME, "arguments": '{"action":"done"}'}}]},
                                "finish_reason": "tool_calls"}]})
        cap = Capture(FakeResp(evs))
        p = P.ProviderPlanner(spec("openai-chat", action_protocol="tool_call"), urlopen=cap)
        self.assertEqual(drain(p.stream(make_req())), "click #2\ndone\n")
        self.assertEqual(cap.body["tools"][0]["function"]["name"], P.TOOL_NAME)

    def test_openai_chat_json_actions(self):
        cap = Capture(FakeResp(sse({"choices": [{"delta": {"content": '{"action":"click","x":500,"y":500}\n{"act'}}]},
                                   {"choices": [{"delta": {"content": 'ion":"done","text":"好"}'}, "finish_reason": "stop"}]})))
        p = P.ProviderPlanner(spec("vllm", action_protocol="json_actions"), urlopen=cap)
        self.assertEqual(drain(p.stream(make_req())), 'click 500 500\ndone "好"\n')
        self.assertIn("JSON Lines", cap.body["messages"][0]["content"])
        self.assertIsNone(cap.header("Authorization"))  # 本机网关 auth=none
        self.assertNotIn("stream_options", cap.body)

    def test_openai_responses_text_and_function_call(self):
        cap = Capture(FakeResp(sse({"type": "response.output_text.delta", "delta": "scroll down 2\n"},
                                   {"type": "response.completed", "response": {"usage": {"total_tokens": 3}}}, done=False)))
        p = P.ProviderPlanner(spec("openai-responses"), urlopen=cap)
        st = p.stream(make_req())
        self.assertEqual(drain(st), "scroll down 2\n")
        self.assertEqual(st.timing.finish_reason, "stop")
        self.assertFalse(st.timing.incomplete)
        b = cap.body
        self.assertEqual(cap.reqs[0].full_url, "http://127.0.0.1:9/v1/responses")
        self.assertEqual(b["input"][0]["content"][1]["type"], "input_image")
        self.assertNotIn("temperature", b)
        self.assertIn("instructions", b)
        evs = sse({"type": "response.output_item.added", "output_index": 0, "item": {"type": "function_call", "name": P.TOOL_NAME}},
                  {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '{"action":"type",'},
                  {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '"text":"天气"}'},
                  {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}},
                  done=False)
        p2 = P.ProviderPlanner(spec("openai-responses", action_protocol="tool_call"), urlopen=Capture(FakeResp(evs)))
        st2 = p2.stream(make_req())
        self.assertEqual(drain(st2), "")  # 截断时不完整/未确认的工具调用不执行
        self.assertTrue(st2.timing.truncated)
        evs_ok = sse({"type": "response.output_item.added", "output_index": 0, "item": {"type": "function_call", "name": P.TOOL_NAME}},
                     {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '{"action":"type",'},
                     {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '"text":"天气"}'},
                     {"type": "response.completed", "response": {}},
                     done=False)
        p3 = P.ProviderPlanner(spec("openai-responses", action_protocol="tool_call"), urlopen=Capture(FakeResp(evs_ok)))
        self.assertEqual(drain(p3.stream(make_req())), 'type "天气"\n')

    def test_anthropic_streaming_dsl_headers(self):
        evs = sse({"type": "message_start", "message": {}},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "click #2\n"}},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}},
                  {"type": "message_stop"}, done=False)
        cap = Capture(FakeResp(evs))
        p = P.ProviderPlanner(spec("anthropic"), urlopen=cap)
        st = p.stream(make_req())
        self.assertEqual(drain(st), "click #2\n")
        self.assertEqual(cap.header("x-api-key"), FAKE_KEY)
        self.assertEqual(cap.header("anthropic-version"), "2023-06-01")
        self.assertIsNone(cap.header("Authorization"))
        b = cap.body
        self.assertEqual(b["messages"][0]["content"][0]["type"], "image")
        self.assertEqual(b["messages"][0]["content"][0]["source"]["media_type"], "image/jpeg")
        self.assertIn("system", b)
        self.assertEqual(st.timing.finish_reason, "end_turn")

    def test_anthropic_computer_use_tool_in_image_pixels(self):
        evs = sse({"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "name": P.TOOL_NAME, "input": {}}},
                  {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"action": "left_click", '}},
                  {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"coordinate": [640, 360]}'}},
                  {"type": "content_block_stop", "index": 1},
                  {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"}, done=False)
        b = FakeBackend(width=2560, height=1440)
        p = P.ProviderPlanner(spec("anthropic-computer-use"), urlopen=Capture(FakeResp(evs)))
        rep = DesktopRunner(b, p, instant=False, text_first="off").run("点一下屏幕正中间")
        self.assertEqual(rep.timing["planners"], ["t-anthropic-computer-use"])
        c = rep.results[0].command
        # 截图缩到 1280x720，(640,360) 是截图像素 → 屏幕物理像素约 (1280,720)
        self.assertEqual((c.x, c.y), (1280, 720))

    def test_gemini_box_yx_text_and_function_call(self):
        evs = sse({"candidates": [{"content": {"parts": [{"text": "click 250 750\n"}]}}]},
                  {"candidates": [{"content": {"parts": [{"functionCall": {"name": P.TOOL_NAME,
                                                                         "args": {"action": "click", "box_2d": [0, 0, 1000, 1000]}}}]},
                                   "finishReason": "STOP"}], "usageMetadata": {"totalTokenCount": 5}}, done=False)
        cap = Capture(FakeResp(evs))
        p = P.ProviderPlanner(spec("gemini", base_url="http://127.0.0.1:9/v1beta"), urlopen=cap)
        rep = DesktopRunner(FakeBackend(), p, instant=False, text_first="off").run("点右下")
        self.assertEqual(cap.reqs[0].full_url,
                         "http://127.0.0.1:9/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse")
        self.assertEqual(cap.header("x-goog-api-key"), FAKE_KEY)
        b = cap.body
        self.assertEqual(b["contents"][0]["parts"][1]["inline_data"]["mime_type"], "image/jpeg")
        self.assertEqual(b["generationConfig"]["maxOutputTokens"], 512)
        self.assertIn("box_yx", b["systemInstruction"]["parts"][0]["text"])
        xs = [(r.command.x, r.command.y) for r in rep.results]
        self.assertEqual(xs[0], CoordMapper("norm1000", 1280, 800).to_px(750, 250))  # y=250 x=750
        self.assertEqual(xs[1], (640, 400))  # 框中心

    def test_gemini_query_auth_is_redacted_in_errors(self):
        err = urllib.error.HTTPError("http://x?key=" + FAKE_KEY, 403, "Forbidden", {},
                                     io.BytesIO(("bad key " + FAKE_KEY).encode()))
        p = P.ProviderPlanner(spec("gemini", auth="query"), urlopen=Capture(err))
        with self.assertRaises(PlannerError) as cm:
            drain(p.stream(make_req()))
        self.assertIn("403", str(cm.exception))
        self.assertNotIn(FAKE_KEY, str(cm.exception))
        self.assertNotIn(FAKE_KEY, p.last_url)
        self.assertIn("key=", p.last_url)

    def test_custom_http_non_stream_template(self):
        s = P.CustomModelSpec.from_dict({
            "name": "my-vlm", "wire_format": "custom_http", "endpoint": "http://127.0.0.1:9/infer/{model}",
            "model": "v1", "auth": "header:X-Token", "api_key": FAKE_KEY, "stream": False,
            "coord_space": "norm1", "action_protocol": "json_actions",
            "request_template": {"model": "{{model}}", "input": {"sys": "{{system}}", "text": "{{prompt}}",
                                                                  "image": "{{image_data_url}}"},
                                 "params": {"max_new_tokens": "{{max_tokens}}"}},
            "response_text_path": "data.result[0].text", "extra_headers": {"X-Trace": "1"},
            "extra_body": {"params": {"top_p": 0.9}}})
        body = json.dumps({"data": {"result": [{"text": '{"action":"click","x":0.5,"y":0.25}\n{"action":"done"}'}]}})
        cap = Capture(FakeResp(body=body))
        rep = DesktopRunner(FakeBackend(), P.ProviderPlanner(s, urlopen=cap), instant=False, text_first="off").run("点上面")
        self.assertEqual(cap.reqs[0].full_url, "http://127.0.0.1:9/infer/v1")
        self.assertEqual(cap.header("X-Token"), FAKE_KEY)
        self.assertEqual(cap.header("X-Trace"), "1")
        b = cap.body
        self.assertEqual(b["params"], {"max_new_tokens": 512, "top_p": 0.9})
        self.assertTrue(b["input"]["image"].startswith("data:image/"))
        self.assertIn("norm1", b["input"]["sys"])
        c = rep.results[0].command
        self.assertEqual((c.x, c.y), (640, 200))
        self.assertEqual(rep.results[1].status, "done")

    def test_custom_http_streaming_ndjson_and_sse(self):
        s = P.CustomModelSpec.from_dict({
            "name": "nd", "wire_format": "custom_http", "endpoint": "http://127.0.0.1:9/gen", "auth": "query",
            "query_param": "token", "api_key": FAKE_KEY, "stream_format": "ndjson", "coord_space": "pixel",
            "request_template": {"prompt": "{{prompt}}", "stream": "{{stream}}"},
            "stream_delta_path": "delta.text", "finish_reason_path": "stop_reason"})
        lines = [json.dumps({"delta": {"text": "click 10 "}}) + "\n", json.dumps({"delta": {"text": "20\n"}}) + "\n",
                 json.dumps({"delta": {"text": ""}, "stop_reason": "length"}) + "\n"]
        cap = Capture(FakeResp(lines))
        st = P.ProviderPlanner(s, urlopen=cap).stream(make_req())
        self.assertEqual(drain(st), "click 10 20\n")
        self.assertTrue(st.timing.truncated)
        self.assertEqual(cap.reqs[0].full_url, f"http://127.0.0.1:9/gen?token={FAKE_KEY}")
        self.assertIs(cap.body["stream"], True)
        s2 = P.CustomModelSpec.from_dict(dict(s.to_dict(include_key=True), name="sse", stream_format="sse"))
        cap2 = Capture(FakeResp(sse({"delta": {"text": "done\n"}})))
        self.assertEqual(drain(P.ProviderPlanner(s2, urlopen=cap2).stream(make_req())), "done\n")

    def test_missing_key_and_stream_error(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            p = P.ProviderPlanner(P.ProviderRegistry().get("anthropic"))
            self.assertFalse(p.available())
            with self.assertRaises(PlannerError):
                p.stream(make_req())
        cap = Capture(FakeResp(sse({"type": "error", "error": {"message": "overloaded " + FAKE_KEY}}, done=False)))
        p = P.ProviderPlanner(spec("anthropic"), urlopen=cap)
        with self.assertRaises(PlannerError) as cm:
            drain(p.stream(make_req()))
        self.assertNotIn(FAKE_KEY, str(cm.exception))

    def test_real_http_keep_alive_round_trip(self):
        seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return None

            def do_POST(self):
                seen.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for line in sse({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "scroll down 3\n"}},
                                {"type": "message_stop"}, done=False):
                    self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        # 本机若设了 ANTHROPIC_BASE_URL（Claude Code / cc-switch 常见），它优先于 base_url，会把请求打到真实 API
        env = mock.patch.dict(os.environ, {"ANTHROPIC_BASE_URL": ""})
        env.start()
        self.addCleanup(env.stop)
        try:
            s = spec("anthropic", base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1", timeout=10)
            st = P.ProviderPlanner(s).stream(make_req(vision=False))
            self.assertEqual(drain(st), "scroll down 3\n")
        finally:
            srv.shutdown()
            srv.server_close()
        path, headers, body = seen[0]
        self.assertEqual(path, "/v1/messages")
        self.assertEqual({k.lower(): v for k, v in headers.items()}["x-api-key"], FAKE_KEY)
        self.assertEqual([c["type"] for c in body["messages"][0]["content"]], ["text"])


# ======================================================================== 8. 快慢双模型
class TestDualModel(unittest.TestCase):
    def test_routing_rules(self):
        fast, strong = FakePlanner(responses=lambda r: "done\n"), FakePlanner(responses=lambda r: "done\n")
        d = P.DualModelPlanner(fast, strong)
        drain(d.stream(make_req("点击确定")))
        drain(d.stream(make_req("打开浏览器然后搜索天气，再把结果截图发给我")))
        drain(d.stream(make_req("点击确定", vision=False)))
        self.assertEqual([x[1:] for x in d.decisions], [("fast", "simple"), ("strong", "complex"), ("fast", "uia")])
        self.assertTrue(d.supports_text_only)
        self.assertIn("fake-planner", d.model)

    def test_escalates_after_two_rounds_without_progress(self):
        fast = FakePlanner(responses=lambda r: "click #2\n")
        strong = FakePlanner(responses=lambda r: 'done "强模型接手"\n')
        d = P.DualModelPlanner(fast, strong)
        rep = DesktopRunner(FakeBackend(), d, mode="drive", instant=False, max_rounds=5).run("点击确定")
        self.assertEqual([x[1] for x in d.decisions], ["fast", "fast", "strong"])
        self.assertEqual(d.decisions[-1][2], "no-progress")
        self.assertEqual(rep.done, "强模型接手")
        self.assertEqual(rep.timing["planners"][-1].split(":")[0], "strong")
        drain(d.stream(make_req("点击确定")))  # 新任务第 1 轮复位
        self.assertEqual(d.decisions[-1][1], "fast")

    def test_fast_error_falls_back_to_strong(self):
        class Broken:
            coordinate_space = "norm1000"
            model = "broken"

            def stream(self, req):
                raise PlannerError("快模型挂了")
        strong = FakePlanner(responses=lambda r: "done\n")
        logs = []
        d = P.DualModelPlanner(Broken(), strong, log=logs.append)
        st = d.stream(make_req("点击确定"))
        self.assertEqual(drain(st), "done\n")
        self.assertEqual(d.decisions[-1][1:], ("strong", "fast-error"))
        self.assertTrue(logs)

    def test_mixed_coordinate_spaces_follow_stream(self):
        fast = P.ProviderPlanner(spec("openai-chat"), urlopen=Capture(FakeResp(sse(
            {"choices": [{"delta": {"content": "click 500 500\n"}, "finish_reason": "stop"}]}))))
        strong = P.ProviderPlanner(spec("gemini"), urlopen=Capture(FakeResp(sse(
            {"candidates": [{"content": {"parts": [{"text": "click 250 750\n"}]}, "finishReason": "STOP"}]}))))
        d = P.DualModelPlanner(fast, strong)
        rep = DesktopRunner(FakeBackend(), d, instant=False, text_first="off").run("先打开设置然后把亮度调到最大")
        self.assertEqual(d.decisions[0][1], "strong")
        c = rep.results[0].command
        self.assertEqual((c.x, c.y), CoordMapper("norm1000", 1280, 800).to_px(750, 250))


# ======================================================================== 9. CLI
class TestCliProviders(unittest.TestCase):
    def ns(self, **kw):
        base = dict(fake=False, provider=None, model_config=None, fast_model=None, strong_model=None, text_first="auto")
        base.update(kw)
        return argparse.Namespace(**base)

    def test_make_planner_variants(self):
        self.assertIsInstance(cli.make_planner(True), FakePlanner)
        self.assertIsInstance(cli.make_planner(self.ns(fake=True, provider="gemini")), FakePlanner)
        p = cli.make_planner(self.ns(provider="ollama"))
        self.assertIsInstance(p, P.ProviderPlanner)
        self.assertEqual(p.spec.name, "ollama")
        d = cli.make_planner(self.ns(fast_model="ollama", strong_model="anthropic"))
        self.assertIsInstance(d, P.DualModelPlanner)
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "m.json"
            f.write_text(json.dumps({"providers": {"cli-fast": {"extends": "lmstudio"}}, "fast": "cli-fast",
                                     "strong": "openai-responses"}), encoding="utf-8")
            d2 = cli.make_planner(self.ns(model_config=str(f)))
        self.assertIsInstance(d2, P.DualModelPlanner)
        self.assertEqual(d2.fast.spec.name, "cli-fast")
        self.assertEqual(d2.strong.spec.wire_format, "openai_responses")

    def test_list_providers_cli(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", OPENAI_API_KEY=FAKE_KEY)
        r = subprocess.run([PY, "-m", "desktop", "--list-providers"], cwd=ROOT, capture_output=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        out = r.stdout.decode("utf-8")
        self.assertNotIn(FAKE_KEY, out)
        data = json.loads(out)
        names = {x["name"] for x in data["providers"]}
        self.assertIn("deepseek-v4.1-flash-1214", names)
        self.assertEqual(set(data["coord_spaces"]), set(COORD_SPACES))
        self.assertEqual(next(x for x in data["providers"] if x["name"] == "openai-chat")["api_key_set"], True)
        r2 = subprocess.run([PY, "-m", "desktop", "run", "--fake", "--provider", "gemini", "--text-first", "off",
                             "-t", "点击确定", "--json"], cwd=ROOT, capture_output=True, timeout=60, env=env)
        self.assertEqual(r2.returncode, 0, r2.stderr.decode("utf-8", "replace"))
        self.assertEqual(json.loads(r2.stdout.decode("utf-8"))["timing"]["text_first"], "off")


# ======================================================================== 10. 三端契约
class TestThreePlatformContract(unittest.TestCase):
    def test_accessibility_and_coordinate_contract(self):
        expect = {bwin.WindowsBackend: "uia", bmac.MacOSBackend: "ax", blinux.LinuxBackend: "atspi", FakeBackend: "fake"}
        for cls, acc in expect.items():
            self.assertEqual(cls.accessibility, acc)
            self.assertEqual(cls.coordinate_contract, "physical-px")
            for name in ("screen_size", "foreground_info"):
                import inspect
                self.assertEqual(list(inspect.signature(getattr(cls, name)).parameters),
                                 list(inspect.signature(getattr(bbase.DesktopBackend, name)).parameters), (cls, name))
        d = FakeBackend().doctor()
        self.assertEqual((d["accessibility"], d["coordinates"]), ("fake", "physical-px"))
        d = blinux.LinuxBackend(session="none").doctor()
        self.assertEqual(d["accessibility"], "atspi")
        self.assertTrue(d["elements"].startswith("无"))

    def test_role_vocabulary_is_shared(self):
        roles = set(buia.CONTROL_ROLES.values()) | {r for r, _, _ in bmac.AX_ROLES.values()} | \
            {r for r, _, _ in blinux.ATSPI_ROLES.values()} | {e.role for e in FakeBackend()._elements}
        self.assertLessEqual(roles, set(COMMON_ROLES))

    def test_parse_atspi_lines(self):
        out = ("APP\tgedit\nWIN\t保存文件\tdialog\n"
               "EL\tpush button\t保存\t100\t200\t80\t30\ttrue\tfalse\n"
               "EL\tpush button\t保存\t100\t200\t80\t30\ttrue\tfalse\n"      # 重复
               "EL\tentry\t文件名\t10\t20\t300\t30\ttrue\tfalse\n"
               "EL\tpassword text\t\t10\t60\t300\t30\ttrue\tfalse\n"
               "EL\ttext\t验证码\t10\t100\t100\t30\ttrue\tfalse\n"
               "EL\ttext\t正文\t0\t140\t500\t300\ttrue\ttrue\n"
               "EL\tcheck box\t记住我\t0\t500\t20\t20\tfalse\tfalse\n"
               "EL\tpanel\t容器\t0\t0\t9\t9\ttrue\tfalse\n"
               "EL\tpush button\t零\t0\t0\t0\t10\ttrue\tfalse\n"
               "EL\tlink\tbad\tx\t0\t1\t1\n")
        app, title, els = blinux.parse_atspi_lines(out)
        self.assertEqual((app, title), ("gedit", "保存文件"))
        self.assertEqual([e.role for e in els], ["button", "edit", "edit", "checkbox", "edit", "edit"])
        self.assertTrue(all(e.popup for e in els))
        self.assertTrue(els[2].multiline)
        self.assertFalse(els[3].enabled)
        self.assertEqual([e.sensitive for e in els], [False, False, False, False, True, True])
        t = ElementTable(els)
        self.assertEqual(len(t), 4)
        self.assertTrue(t.hit_sensitive(15, 70))
        _, _, scaled = blinux.parse_atspi_lines(out, scale=2.0)
        self.assertEqual(scaled[0].bounds, (200, 400, 160, 60))
        _, _, few = blinux.parse_atspi_lines(out, limit=1)
        self.assertEqual(len([e for e in few if not e.sensitive]), 1)

    def test_atspi_script_compiles_and_elements_flow(self):
        compile(blinux.ATSPI_SCRIPT, "<atspi>", "exec")
        b = blinux.LinuxBackend(session="x11")
        canned = "APP\tfirefox\nWIN\t主页\tframe\nEL\tpush button\t搜索\t5\t5\t50\t20\ttrue\tfalse\n" \
                 "EL\tpassword text\t密码\t5\t40\t50\t20\ttrue\tfalse\n"
        done = types.SimpleNamespace(stdout=canned.encode("utf-8"), returncode=0)
        with mock.patch.object(blinux, "IS_LINUX", True), mock.patch.object(blinux, "which", return_value="/usr/bin/python3"), \
                mock.patch.object(blinux.subprocess, "run", return_value=done) as run:
            t = b.elements()
            self.assertEqual([e.name for e in t], ["搜索"])
            self.assertEqual(len(t.masked), 1)
            self.assertEqual(run.call_args[0][0][:2], ["/usr/bin/python3", "-c"])
        err = types.SimpleNamespace(stdout=b"ERR\tModuleNotFoundError\n", returncode=0)
        with mock.patch.object(blinux, "IS_LINUX", True), mock.patch.object(blinux.subprocess, "run", return_value=err):
            self.assertEqual(len(b.elements()), 0)
            self.assertFalse(b.atspi_enabled())
            self.assertIn("gi.repository.Atspi", b.doctor()["elements"])
        w = blinux.LinuxBackend(session="wayland")
        with mock.patch.object(blinux, "IS_LINUX", True):
            self.assertFalse(w.atspi_enabled({}))
            self.assertTrue(w.atspi_enabled({"AV_ATSPI_WAYLAND": "1"}))
        self.assertFalse(blinux.LinuxBackend(session="none").atspi_enabled({}))

    def test_macos_helpers_and_foreground_info(self):
        self.assertEqual(bmac.parse_fg_line("Safari\t首页 - 百度\n"), ("首页 - 百度", "Safari"))
        self.assertEqual(bmac.parse_fg_line(""), ("", ""))
        self.assertEqual(bmac.physical_size(1440, 900, 2.0), (2880, 1800))
        self.assertEqual(bmac.physical_size(1440, 900, 0), (1440, 900))
        _, _, els = bmac.parse_ax_lines("APP\tX\nWIN\tY\t\nEL\tAXTextField\t短信验证码\t0\t0\t10\t10\ttrue\n")
        self.assertTrue(els[0].sensitive)
        b = bmac.MacOSBackend()
        done = types.SimpleNamespace(stdout="Finder\t文稿\n".encode("utf-8"), returncode=0)
        with mock.patch.object(bmac, "IS_MACOS", True), mock.patch.object(bmac, "native", return_value=None), \
                mock.patch.object(bmac.subprocess, "run", return_value=done) as run:
            self.assertEqual(b.foreground_info(), ("文稿", "Finder"))
            self.assertEqual(b.foreground_info(), ("文稿", "Finder"))
            self.assertEqual(run.call_count, 1)  # 0.3 秒内复用
        b._pixel_size = (2880, 1800)
        self.assertEqual(b.screen_size(), (2880, 1800))
        if sys.platform != "darwin":
            self.assertIsNone(bmac.MacOSBackend().screen_size())

    def test_linux_screen_size_contract(self):
        b = blinux.LinuxBackend(session="wayland")
        self.assertIsNone(b.screen_size())
        b._size = (1920, 1080)
        self.assertEqual(b.screen_size(), (1920, 1080))

    def test_providers_import_under_every_platform(self):
        code = ("import sys, subprocess, urllib.request, ctypes.util, tempfile, threading, json, numpy\n"
                "sys.platform = %r\n"
                "import desktop, desktop.providers as P, desktop.backends as b\n"
                "x = b.create_backend()\n"
                "p = P.ProviderPlanner('gemini')\n"
                "print(type(x).__name__, x.accessibility, p.coordinate_space)\n")
        for plat, cls, acc in (("win32", "WindowsBackend", "uia"), ("darwin", "MacOSBackend", "ax"),
                               ("linux", "LinuxBackend", "atspi")):
            if plat == "win32" and sys.platform != "win32":
                continue
            r = subprocess.run([PY, "-c", code % plat], cwd=ROOT, capture_output=True, timeout=60,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8", DISPLAY="", WAYLAND_DISPLAY="",
                                        XDG_SESSION_TYPE=""))
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
            self.assertEqual(r.stdout.decode().split(), [cls, acc, "box_yx"])


class TestHygieneWave2(unittest.TestCase):
    def test_server_still_decoupled_and_port(self):
        src = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("desktop", src)
        self.assertIn('ap.add_argument("--port", type=int, default=8765)', src)

    def test_safety_default_dry_run(self):
        r = DesktopRunner(FakeBackend(), FakePlanner())
        self.assertEqual(r.mode.value, "dry-run")
        b = FakeBackend()
        rep = DesktopRunner(b, P.ProviderPlanner(spec("openai-chat"), urlopen=Capture(FakeResp(sse(
            {"choices": [{"delta": {"content": "click #3\ntype \"rm -rf /\"\n"}, "finish_reason": "stop"}]})))),
            instant=False).run("点击删除")
        self.assertEqual(b.log, [])  # dry-run 不碰后端
        self.assertTrue(all(r.status in ("dry-run", "denied") for r in rep.results))


if __name__ == "__main__":
    unittest.main()
