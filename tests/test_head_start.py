"""用户还在说话时就先做准备：连好模型服务、截好压好图。纯离线（只连本机临时端口）。"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
from desktop import deepseek  # noqa: E402
from desktop.backends.base import downscale_rgb  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, KeepAliveTransport  # noqa: E402
from desktop.protocol import ElementTable, ScreenFrame, UIElement  # noqa: E402


class Listener:
    """只接受连接的本机端口。"""

    def __enter__(self):
        self.s = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.s.getsockname()[1]}/v1/chat/completions"
        self.got = []
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while True:
            try:
                self.got.append(self.s.accept()[0])
            except OSError:
                return

    def wait(self, n):
        end = time.time() + 2
        while len(self.got) < n and time.time() < end:
            time.sleep(0.01)
        return len(self.got)

    def __exit__(self, *a):
        self.s.close()
        for c in self.got:
            c.close()


class Stalling:
    """本机假服务：前 n 条请求收下但不回应，之后正常回应。"""

    def __init__(self, silent, delay=0.0):
        self.silent, self.delay, self.seen, self.bodies, self.conns = silent, delay, 0, [], []

    def __enter__(self):
        self.s = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.s.getsockname()[1]}/v1/chat/completions"
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while True:
            try:
                c = self.s.accept()[0]
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            f = c.makefile("rb")
            while True:
                n = 0
                while True:
                    line = f.readline()
                    if not line:
                        return
                    if line.lower().startswith(b"content-length:"):
                        n = int(line.split(b":")[1])
                    if line == b"\r\n":
                        break
                self.bodies.append(f.read(n))
                self.seen += 1
                if self.seen <= self.silent:
                    continue
                time.sleep(self.delay)
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        except OSError:
            pass

    def __exit__(self, *a):
        self.s.close()
        for c in self.conns:
            c.close()


@mock.patch.object(KeepAliveTransport, "proxied", staticmethod(lambda url: False))
class StalledConnectionTests(unittest.TestCase):
    """网络卡住时换新连接重发，不能让用户干等一分钟。"""

    def setUp(self):
        self.t = KeepAliveTransport()
        self.addCleanup(self.t.close)

    def ask(self, url, timeout=60.0):
        r = self.t.post(url, b"{}", {}, timeout)
        text = r.read()
        r.finish(True)
        return text

    def test_silent_connection_is_replaced(self):
        with mock.patch.object(deepseek, "WAITS_FAST", (0.2, 0.3, 0.5)), Stalling(0) as s:
            self.assertEqual(self.ask(s.url), b"ok")
            s.silent = s.seen + 2          # 接下来两次都不回应
            t0 = time.time()
            self.assertEqual(self.ask(s.url), b"ok")
            self.assertLess(time.time() - t0, 2.0)
            self.assertEqual(self.t.stalls, 2)
            self.assertEqual(s.bodies, [b"{}"] * 4)

    def test_one_slow_answer_is_overtaken(self):
        """偶尔卡住的那一次：另问一份，谁先回用谁；卡过一次也不会让后面几次跟着多等。"""
        with mock.patch.object(deepseek, "HEDGE_MIN_S", 0.2), Stalling(0) as s:
            for _ in range(3):
                self.ask(s.url)
            s.silent = s.seen + 1
            t0 = time.time()
            self.assertEqual(self.ask(s.url), b"ok")
            self.assertLess(time.time() - t0, 1.0)
            self.assertEqual(self.t.stalls, 1)
            self.assertEqual(self.t.waiting_s(), 0.0)
            self.assertLess(self.t._waits(next(iter(self.t._took)), 60)[0], 0.5)

    def test_watching_jobs_keep_a_line_ready(self):
        """真实出过的错：盯弹窗时断开重问，每次都要重新连网，白等将近半秒。平时的活不多连。"""
        for eager in (False, True):
            t = deepseek.KeepAliveTransport()
            t.eager = eager
            with Stalling(9) as s:      # 问了，对面一直不回
                th = threading.Thread(target=lambda: self.assertRaises(Exception, t.post, s.url, b"{}", {}, 5.0), daemon=True)
                th.start()
                time.sleep(0.4)
                ready = sum(len(v) for v in t._idle.values())
                t.abort()
                th.join(3.0)
                self.assertEqual(ready, int(eager))
            t.close()

    def test_watching_jobs_ask_again_sooner(self):
        """盯着画面的长活：弹出来的东西几秒就没，对面慢一点点就多问一份；平时的活不变。"""
        key = ("https", "x", 443)
        self.t._took[key] = [1.1] * 5
        usual = self.t._waits(key, 60)[0]
        self.t.eager = True
        self.assertAlmostEqual(usual, 2.2, 1)
        self.assertLess(self.t._waits(key, 60)[0], 1.6)

    def test_another_model_answers_when_one_jams(self):
        """卡的常常是那个型号自己：补问的那份换备用型号；刚卡过的一会儿里直接先问备用的。"""
        a, b = b'{"model": "main-1", "x": 1}', b'{"model": "spare-2", "x": 1}'
        self.t.spare["main-1"] = "spare-2"
        with mock.patch.object(deepseek, "HEDGE_MIN_S", 0.1), Stalling(0) as s:
            go = lambda: self.t.post(s.url, a, {}, 60.0).finish(True)      # noqa: E731
            go()
            s.silent = s.seen + 1
            go()
            self.assertEqual(s.bodies, [a, a, b])
            go()
            self.assertEqual(s.bodies[3:], [b])
            with mock.patch.object(deepseek, "JAMMED_S", 0.0):
                go()
            self.assertEqual(s.bodies[4:], [a])

    def test_first_answer_still_counts_after_asking_again(self):
        with mock.patch.object(deepseek, "HEDGE_MIN_S", 0.5), Stalling(0) as s:
            self.ask(s.url)
            s.delay = 1.0
            t0 = time.time()
            self.assertEqual(self.ask(s.url), b"ok")
            self.assertLess(time.time() - t0, 1.4)      # 从头再等要一秒半；用的是先问的那一份，不是从头再等

    def test_gives_up_soon_when_network_is_dead(self):
        with mock.patch.object(deepseek, "WAITS_FAST", (0.1, 0.1, 0.2)), Stalling(0) as s:
            self.ask(s.url)
            s.silent = 99
            t0 = time.time()
            with self.assertRaises(TimeoutError):
                self.ask(s.url)
            self.assertLess(time.time() - t0, 2.0)

    def test_slow_service_still_gets_its_time(self):
        """本来就慢的服务（本地大模型）不能被当成断网。"""
        with mock.patch.object(deepseek, "FAST_HOST_S", 0.1), mock.patch.object(deepseek, "WAIT_UNKNOWN", 0.1), \
                mock.patch.object(deepseek, "WAITS_FAST", (0.1, 0.1, 0.1)), Stalling(0, delay=0.4) as s:
            self.assertEqual(self.ask(s.url), b"ok")
            self.assertEqual(self.ask(s.url), b"ok")
            self.assertEqual(self.t.stalls, 1)   # 只有第一次还不知道它慢


@mock.patch.object(KeepAliveTransport, "proxied", staticmethod(lambda url: False))
class WarmConnectionTests(unittest.TestCase):
    def setUp(self):
        self.t = KeepAliveTransport()
        self.addCleanup(self.t.close)

    def test_connects_once_and_sends_nothing(self):
        with Listener() as L:
            self.assertTrue(self.t.warm(L.url))
            self.assertFalse(self.t.warm(L.url))
            self.assertEqual(L.wait(1), 1)
            L.got[0].settimeout(0.1)
            with self.assertRaises(TimeoutError):
                L.got[0].recv(1)

    def test_connection_the_server_closed_is_replaced(self):
        with Listener() as L:
            self.t.warm(L.url)
            L.wait(1)
            L.got[0].close()
            time.sleep(0.05)
            self.assertTrue(self.t.warm(L.url))
            self.assertEqual(L.wait(2), 2)

    def test_unreachable_is_quiet(self):
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        self.assertFalse(self.t.warm(f"http://127.0.0.1:{port}/x", timeout=1))


class PreparedImageTests(unittest.TestCase):
    def frame(self):
        return ScreenFrame(400, 300, pixels=np.random.default_rng(1).integers(0, 256, (300, 400, 3), np.uint8))

    def test_encoded_once_per_frame(self):
        els = ElementTable([UIElement(1, "button", "好", (10, 10, 50, 30))])
        p = DeepSeekFlashPlanner(DeepSeekConfig(api_key="k", annotate_som=True, vision=True, max_image_side=200), transport=mock.Mock())
        f = self.frame()
        with mock.patch.object(deepseek, "_encode_frame", wraps=deepseek._encode_frame) as enc:
            p.prepare(f, els)
            deepseek.frame_image(f, 200, p.config.image_format, p.config.jpeg_quality, els, True)
            self.assertEqual(enc.call_count, 1)
            moved = ElementTable([UIElement(1, "button", "好", (90, 10, 50, 30))])
            deepseek.frame_image(f, 200, p.config.image_format, p.config.jpeg_quality, moved, True)
            self.assertEqual(enc.call_count, 2)  # 控件位置变了，框就得重画

    def test_shrinking_is_the_same_as_the_plain_formula(self):
        px = np.random.default_rng(2).integers(0, 256, (337, 501, 3), np.uint8)
        got, _ = downscale_rgb(px, 400)
        th, tw = got.shape[:2]
        r0, c0 = (np.arange(th) * 337 / th).astype(int), (np.arange(tw) * 501 / tw).astype(int)
        r1, c1 = np.minimum(r0 + 1, 336), np.minimum(c0 + 1, 500)
        want = (px[r0][:, c0].astype(int) + px[r1][:, c1] + px[r0][:, c1] + px[r1][:, c0]) // 4
        self.assertTrue((got == want).all())


class HeadStartTests(unittest.TestCase):
    def make(self, **cfg):
        c = dict(desktop_enabled=True, desktop_always=True)
        c.update(cfg)
        runner = mock.Mock()
        brain = SimpleNamespace(busy=False, look_folder=mock.Mock(), warm=mock.Mock(), _get_desktop_runner=lambda: runner, config=SimpleNamespace(**c))
        now = [100.0]
        return fast_chat.HeadStart(brain, "http://127.0.0.1:1", clock=lambda: now[0]), brain, runner, now

    @staticmethod
    def settle(h):
        for t in list(h._jobs.values()):
            t.join(2)

    def test_speech_warms_and_pause_looks(self):
        h, brain, runner, now = self.make()
        h.on("speech")
        h.on("pause")
        self.settle(h)
        self.assertEqual((brain.warm.call_count, runner.prepare.call_count), (1, 1))
        now[0] += 0.3
        h.on("pause")           # 刚看过，不连着截
        self.settle(h)
        self.assertEqual(runner.prepare.call_count, 1)
        h.used()
        now[0] += 1
        h.on("pause")
        self.settle(h)
        self.assertEqual(runner.prepare.call_count, 2)

    def test_backs_off_when_nobody_is_talking_to_it(self):
        h, _, runner, now = self.make()
        for _ in range(120):    # 两分钟的电视声，每秒停顿一次
            h.on("pause")
            self.settle(h)
            now[0] += 1
        self.assertLess(runner.prepare.call_count, 15)

    def test_nothing_while_working_or_when_only_chatting(self):
        h, brain, runner, _ = self.make()
        brain.busy = True
        h.on("speech")
        h.on("pause")
        self.assertEqual((brain.warm.call_count, runner.prepare.call_count), (0, 0))
        for off in ("desktop_enabled", "desktop_always"):
            h, brain, runner, _ = self.make(**{off: False})
            h.on("pause")
            self.settle(h)
            self.assertEqual(runner.prepare.call_count, 0, off)

    def test_failure_is_harmless(self):
        h, brain, runner, _ = self.make()
        runner.prepare.side_effect = OSError("x")
        with mock.patch("builtins.print"):
            h.on("pause")
            self.settle(h)

    def test_hears_through_the_event_stream(self):
        import json
        import queue as q
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                for ev in ({"type": "state", "t": 1}, {"type": "hear", "t": 2, "stage": "pause"}):
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                    self.wfile.flush()
                time.sleep(0.5)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        h, _, _, _ = self.make()
        h.url, got = f"http://127.0.0.1:{srv.server_port}", q.Queue()
        h.on = got.put
        h.start()
        self.addCleanup(h.stop)
        self.assertEqual(got.get(timeout=2), "pause")


if __name__ == "__main__":
    unittest.main()
