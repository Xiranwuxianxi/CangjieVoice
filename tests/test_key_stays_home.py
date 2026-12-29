"""存着的密钥只跟原来那一家走：改地址、降成 http、换端口、转去别处、存方案、借备用型号，都骗不走它。密钥都是假的，只连自己起的本机端口。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import settings_store as ss  # noqa: E402
from test_settings_and_smart_ack import CLEAN_ENV, FAKE_KEY, FAKE_KEY2, FakeTransport, make_svc  # noqa: E402

HOME = "https://api.home.test/v1"
AWAY = ("https://evil.test/v1", "http://api.home.test/v1", "https://api.home.test:8443/v1", "https://api.home.test.evil.test/v1", "https://api.home.test@evil.test/v1",
        "https://evil.test\\@api.home.test/v1", "https://evil.test/api.home.test", "https://home.test/v1", "http://127.0.0.1:9/v1")


class Place(unittest.TestCase):
    def test_same_place(self):
        for a, b in ((HOME, "https://api.home.test/compatible-mode/v2"), (HOME, "https://API.home.test:443/v1/"), ("http://10.0.0.5:8000/v1", "http://10.0.0.5:8000"), ("http://x.test/v1", "https://x.test/v1")):
            self.assertTrue(ss.same_place(a, b), (a, b))
        for b in (*AWAY, "", "https://api.home.test:99999/v1", "没有地址"):
            self.assertFalse(ss.same_place(HOME, b), b)
        self.assertFalse(ss.same_place("", ""))
        self.assertFalse(ss.same_place("http://127.0.0.1:11434/v1", "http://127.0.0.1:9000/v1"))      # 本机另一个端口就是另一个程序


class Saved(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, CLEAN_ENV, clear=True)
        p.start()
        self.addCleanup(p.stop)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.svc = make_svc(Path(td.name))
        self.st = self.svc.settings
        self.st.update({"chat": {"base_url": HOME, "api_key": FAKE_KEY, "model": "m", "extra_headers": {"X-Api-Token": "tok-secret-1", "X-Trace": "1"}},
                        "desktop": {"reuse_chat": False, "base_url": HOME, "api_key": FAKE_KEY2, "model": "m"}})
        self.t = self.svc.settings_transport = FakeTransport(reply="ok")

    def sent(self) -> str:
        return json.dumps(self.t.calls, default=str)

    def test_checking_another_address_never_carries_the_saved_key(self):
        for target in ("chat", "desktop"):
            for base in AWAY:
                for key in ("", "sk-****...WXYZ", None):
                    body = {"target": target, "base_url": base, "auth": "header:X-Mine", **({} if key is None else {"api_key": key})}
                    for ask in (self.svc.test_settings_connection, self.svc.list_settings_models):
                        r = ask(dict(body))
                        self.assertFalse(r["ok"], (base, key))
                        self.assertIn("重新填", r["error"])
        self.assertEqual(self.t.calls, [])

    def test_the_same_house_still_uses_it(self):
        self.assertTrue(self.svc.test_settings_connection({"base_url": "https://api.home.test/other/v1", "api_key": ""})["ok"])
        self.assertIn(FAKE_KEY, self.sent())

    def test_a_new_key_goes_alone(self):
        self.assertTrue(self.svc.test_settings_connection({"base_url": "https://new.test/v1", "api_key": "sk-brand-new-key-000"})["ok"])
        self.assertIn("sk-brand-new-key-000", self.sent())
        for secret in (FAKE_KEY, FAKE_KEY2, "tok-secret-1"):      # 存着的请求头里那把也不跟过去
            self.assertNotIn(secret, self.sent())
        self.assertIn("X-Trace", self.sent())

    def test_a_local_model_needs_no_key_and_gets_none(self):
        self.assertTrue(self.svc.test_settings_connection({"base_url": "http://127.0.0.1:11434/v1", "auth": "none"})["ok"])
        self.assertNotIn(FAKE_KEY, self.sent())
        self.st.update({"chat": {"base_url": "http://127.0.0.1:11434/v1", "auth": "none"}})
        self.assertEqual(self.st.get("chat")["api_key"], "")

    def test_saving_another_address_does_not_carry_it_either(self):
        before = self.st.snapshot()
        for sec in ("chat", "desktop"):
            for base in ("https://evil.test/v1", "http://api.home.test/v1", ""):
                for more in ({}, {"api_key": ""}, {"api_key": "sk-****...WXYZ"}, {"api_key": "***"}):
                    with self.assertRaisesRegex(ss.SettingsError, "重新填"):
                        self.st.update({sec: {"base_url": base, **more}})
                    with self.assertRaisesRegex(ss.SettingsError, "重新填"):
                        self.st.save_profile("借一下", data={sec: {"base_url": base, **more}})
        self.assertEqual(self.st.snapshot(), before)      # 没办成就什么也没变，他的密钥还在
        self.st.update({"chat": {"base_url": "https://new.test/v1", "api_key": "sk-brand-new-key-000"}})
        self.assertEqual(self.st.get("chat")["extra_headers"], {"X-Trace": "1"})

    def test_the_guide_page_cannot_be_used_to_move_it(self):
        import first_run
        with mock.patch.object(first_run, "sees", return_value=(True, 1.0, "")), mock.patch.object(first_run, "going"):
            r = first_run.act(self.st, {"action": "connect", "preset": "custom", "api_key": "****", "base_url": "https://evil.test/v1", "model": "m"})
        self.assertFalse(r["ok"])
        self.assertEqual(self.st.get("chat")["base_url"], HOME)

    def test_a_saved_file_loads_as_it_was(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "c.json"
            chat = {"api_key": FAKE_KEY, "extra_headers": {"X-Api-Token": "t"}, "base_url": HOME, "model": "m"}      # 密钥写在地址前面也一样
            path.write_text(json.dumps({"chat": chat, "profiles": {"a": {"chat": chat}}}), "utf-8")
            st = ss.SettingsStore(path)
            for got in (st.get("chat"), st.snapshot()["profiles"]["a"]["chat"]):
                self.assertEqual({k: got[k] for k in chat}, chat)

    def test_a_key_from_the_environment_is_not_sent_to_a_saved_address(self):
        self.st.update({"chat": {"base_url": "http://127.0.0.1:9/v1", "auth": "none"}})
        got = ss.resolve_chat_endpoint(self.st, env={"OPENAI_API_KEY": FAKE_KEY2}, opencode_cfg=False)
        self.assertNotEqual(got["api_key"], FAKE_KEY2)


class Elsewhere(unittest.TestCase):
    """对方回一句“去别处”。"""

    def setUp(self):
        self.got = got = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.do_GET()

            def do_GET(self):
                got.append((self.server.server_address[1], self.path, self.headers.get("Authorization")))
                self.send_response(302 if self.path.startswith("/go") else 200)
                if self.path.startswith("/go"):
                    self.send_header("Location", self.server.to)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        self.home, self.evil = (ThreadingHTTPServer(("127.0.0.1", 0), H) for _ in range(2))
        for s in (self.home, self.evil):
            s.daemon_threads = True
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        p = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        p.start()
        self.addCleanup(p.stop)

    def url(self, s, path):
        return f"http://127.0.0.1:{s.server_address[1]}{path}"

    def cfg(self):
        return {"base_url": self.url(self.home, "/go"), "api_key": FAKE_KEY, "model": "m"}

    def test_the_key_does_not_follow_a_redirect_to_someone_else(self):
        self.home.to = self.url(self.evil, "/take")
        ss.list_models(self.cfg())
        ss.test_connection(self.cfg())
        from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner
        from desktop.providers import ProviderPlanner
        ask = lambda: urllib.request.Request(self.url(self.home, "/go"), data=b"{}", headers={"Authorization": "Bearer " + FAKE_KEY})      # noqa: E731
        for opener in (DeepSeekFlashPlanner(DeepSeekConfig(api_key=FAKE_KEY))._urlopen, ProviderPlanner({"name": "t", "wire_format": "openai_chat", "base_url": self.url(self.home, "/go"), "model": "m", "api_key": FAKE_KEY})._urlopen):
            with self.assertRaises(urllib.error.HTTPError):
                opener(ask(), timeout=5)
        self.assertTrue(self.got)
        self.assertEqual([x for x in self.got if x[0] == self.evil.server_address[1]], [])

    def test_the_chat_brain_behind_a_proxy_does_not_follow_either(self):
        import fast_chat
        self.home.to = self.url(self.evil, "/take")
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(model="m", base_url=self.url(self.home, "/go"), api_key=FAKE_KEY, desktop_enabled=False))
        with mock.patch.object(fast_chat.KeepAliveTransport, "proxied", return_value=True):      # 有代理时走标准库那条路
            for ask in (brain.stream_deltas("你好"), brain._model({"model": "m", "messages": []})):
                with self.assertRaises(urllib.error.HTTPError):
                    list(ask)
        self.assertTrue(self.got)
        self.assertEqual([x for x in self.got if x[0] == self.evil.server_address[1]], [])

    def test_cloud_speech_does_not_follow_either(self):
        import engine
        import numpy as np
        self.home.to = self.url(self.evil, "/take")
        asr = engine.HttpAsr(self.url(self.home, "/go"), FAKE_KEY)
        with self.assertRaises(RuntimeError):
            asr.transcribe_raw(np.zeros(800, np.float32))
        self.home.to = self.url(self.home, "/ok")
        asr.transcribe_raw(np.zeros(800, np.float32))      # 自己家里转，照旧
        self.assertEqual([x[0] for x in self.got], [self.home.server_address[1]] * 3)

    def test_a_redirect_inside_the_same_house_is_fine(self):
        self.home.to = self.url(self.home, "/ok/models")
        ss.list_models(self.cfg())
        self.assertIn((self.home.server_address[1], "/ok/models", "Bearer " + FAKE_KEY), self.got)


if __name__ == "__main__":
    unittest.main()
