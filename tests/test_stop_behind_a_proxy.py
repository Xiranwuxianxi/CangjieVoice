"""开着系统代理时喊停：聊天、看屏幕、云端识别都马上断开，算他喊停，不当成网断了去重试。代理和服务都是本机起的假的，不联网。"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import engine  # noqa: E402
import fast_chat  # noqa: E402
import quota  # noqa: E402
import test_popups as pop  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, KeepAliveTransport, PlannerError, PlanTiming  # noqa: E402

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
chunk = lambda b: b"%x\r\n%s\r\n" % (len(b), b)      # noqa: E731
say = lambda **d: b"data: " + json.dumps({"choices": [{"delta": d}]}, ensure_ascii=False).encode() + b"\n\n"      # noqa: E731


class Proxy:
    """假代理，后面连着一个迟迟不回的假服务。how：mute 收下不吭声；queue 回了头一直排队；think 一直在想；talk 正常回话；
    shake 代理说接通了，握手没人理（节点死了就是这样）。"""

    def __init__(self, how):
        self.how, self.asked, self.gone, self.held = how, [], threading.Event(), []
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.srv.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.held.append(c)
            threading.Thread(target=self.one, args=(c,), daemon=True).start()

    def one(self, c):
        try:
            got = b""
            while b"\r\n\r\n" not in got:
                more = c.recv(65536)
                if not more:
                    return
                got += more
            self.asked.append(got.split(b"\r\n")[0].decode())
            if self.how == "shake":
                c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            elif self.how != "mute":
                c.sendall(HEAD)
                for _ in range(100 if self.how != "talk" else 2):
                    c.sendall(chunk({"queue": b": keep-alive\n\n", "think": say(reasoning_content="嗯", content="")}.get(self.how, say(content="好"))))
                    time.sleep(0.05)
                c.sendall(chunk(say(content="。") + b"data: [DONE]\n\n") + b"0\r\n\r\n")
                c.close()
                return
            c.settimeout(10)
            while c.recv(65536):
                pass
            self.gone.set()
        except OSError:
            self.gone.set()

    def close(self):
        for c in (self.srv, *self.held):
            c.close()


class Stop(unittest.TestCase):
    def setUp(self):
        quota.clear()
        self.addCleanup(quota.clear)

    def proxy(self, how):
        p = Proxy(how)
        self.addCleanup(p.close)
        clean = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env = mock.patch.dict(os.environ, {**clean, "http_proxy": p.url, "https_proxy": p.url}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        return p

    def soon(self, do, after=0.5):
        at = []
        t = threading.Timer(after, lambda: (at.append(time.monotonic()), do()))
        t.daemon = True
        t.start()
        return at

    def test_looking_at_the_screen(self):
        for how, scheme in (("mute", "http"), ("queue", "http"), ("think", "http"), ("mute", "https"), ("shake", "https")):
            p = self.proxy(how)
            plan = DeepSeekFlashPlanner(DeepSeekConfig(api_key="test-only", base_url=f"{scheme}://model.test/v1"))
            at = self.soon(plan.transport.abort)
            with self.assertRaises(PlannerError, msg=how):
                list(plan._run({"model": "m", "stream": True, "messages": []}, PlanTiming(model="m", kind="screen")))
            self.assertLess(time.monotonic() - at[0], 0.4, (how, scheme))
            self.assertEqual(len(p.asked), 1, "又问了一遍")
            if how == "mute":
                self.assertTrue(p.gone.wait(2), "这边不等了，那边还连着")
            self.assertEqual((plan.transport.waiting_s(), len(plan.transport._open)), (0.0, 0))

    def test_a_job_counts_as_stopped_not_as_a_broken_network(self):
        p = self.proxy("queue")
        w = pop.World()
        screen = pop.FakeBackend(pop.W, pop.H, elements=[])
        screen._pixels = w.pixels()
        plan = DeepSeekFlashPlanner(DeepSeekConfig(api_key="test-only", base_url="http://model.test/v1", vision=False))
        run = pop.DesktopRunner(screen, planner=plan, mode="drive", input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda *_: True)
        at = self.soon(lambda: (run.cancel.set(), plan.transport.abort()))
        rep = run.run("把右边那个蓝色的方块点一下")
        self.assertLess(time.monotonic() - at[0], 0.6)
        self.assertEqual((rep.stopped, rep.errors, len(p.asked)), (True, [], 1))

    def chat(self, how, stop):
        p = self.proxy(how)
        b = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="http://model.test/v1", api_key="test-only", model="m"))
        self.addCleanup(b.close)
        said = []
        b._stop_talk.clear()
        at = self.soon(lambda: stop(b))
        with mock.patch.object(b, "_chatting"), mock.patch("builtins.print"):
            got = b._talk("给我讲讲太阳为什么发光", lambda t, *_: said.append(t) or {}, None, time.monotonic())
        return p, got, said, time.monotonic() - at[0] if at else None

    def test_chatting(self):
        for how in ("mute", "queue", "think"):
            for stop in (lambda b: b.halt(), lambda b: b.interrupted()):
                p, got, said, took = self.chat(how, stop)
                self.assertLess(took, 0.4, how)
                self.assertEqual((got["reply"], said, len(p.asked)), ("", [], 1), how)

    def test_only_his_answer_is_cut_not_what_runs_behind_it(self):
        self.proxy("mute")
        t, mine, other, out = KeepAliveTransport(), object(), object(), {}

        def go(name, stop):
            import urllib.request
            try:
                t.ask(fast_chat.open_url, urllib.request.Request("http://model.test/x", data=b"{}"), 20, stop)
            except ConnectionAbortedError:
                out[name] = True

        ts = [threading.Thread(target=go, args=a, daemon=True) for a in (("mine", mine), ("other", other))]
        [x.start() for x in ts]
        time.sleep(0.4)
        self.assertGreater(t.waiting_s(), 0.2)      # 卡了多久也看得见了
        t.abort(mine)
        ts[0].join(1)
        self.assertEqual(out, {"mine": True})
        t.abort()
        ts[1].join(1)
        self.assertEqual(out, {"mine": True, "other": True})

    def test_hearing_in_the_cloud(self):
        for how in ("mute", "queue"):
            p = self.proxy(how)
            asr = engine.HttpAsr("http://hear.test/v1", "test-only")
            at = self.soon(asr.halt)
            self.assertEqual(asr.transcribe_raw(np.zeros(1600, np.float32)), "")      # 当没听见，不报错
            self.assertLess(time.monotonic() - at[0], 0.4, how)
            self.assertEqual(len(p.asked), 1)

    def test_a_broken_network_is_still_an_error(self):
        p = self.proxy("mute")
        p.close()
        with self.assertRaises(PlannerError):
            list(DeepSeekFlashPlanner(DeepSeekConfig(api_key="test-only", base_url="http://model.test/v1"))._run({"model": "m", "messages": []}, PlanTiming(model="m", kind="screen")))
        with self.assertRaises(RuntimeError):
            engine.HttpAsr("http://hear.test/v1", "test-only").transcribe_raw(np.zeros(1600, np.float32))

    def test_answers_still_come_through(self):
        _, got, said, _ = self.chat("talk", lambda b: None)
        self.assertEqual(got["reply"], "好好。")


class ButtonStop(unittest.TestCase):
    def test_the_button_reaches_the_recognizer(self):
        import server
        rec = mock.Mock()
        svc = mock.MagicMock(rec=rec, speaking_agent="", listeners={})
        svc.state.return_value = {}
        server.VoiceService.control(svc, "stop")
        rec.halt.assert_called_once()


class GeminiDaily(unittest.TestCase):
    def body(self, *ids):
        return "HTTP 429: " + json.dumps({"error": {"message": "You exceeded your current quota, please check your plan. Please retry in 34s.", "details": [{"violations": [{"quotaId": i} for i in ids]}]}})

    def test_used_up_for_the_day(self):
        day, minute = "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
        for ids in ((day,), (day, minute), ("GenerateContentInputTokensPerModelPerDay-FreeTier",)):
            x = quota.read(self.body(*ids))
            self.assertEqual((x.kind, x.one_model), (quota.DAY, True), ids)
            self.assertIn("今天的次数用完了，明天再来，或者换一个", quota.full(x))
        self.assertIsNone(quota.read(self.body(minute)))


if __name__ == "__main__":
    unittest.main()
