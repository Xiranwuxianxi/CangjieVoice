"""填的型号得真能看图：语音的、只会文字的当场说不可用；密钥不对、网不通的照实说，不冤枉它。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import first_run  # noqa: E402
import server  # noqa: E402
from test_mac_and_attention import FakeProvider, Reply  # noqa: E402

CFG = {"base_url": "https://x.test/v1", "api_key": "k-secret", "model": "good-vl-flash", "auth": "bearer", "wire_format": "openai_chat"}


def says(text="", code=0, detail=""):
    """不管问什么都这么回的一家。"""
    def post(url, raw, headers, timeout):
        if code:
            raise urllib.error.HTTPError(url, code, "Bad", None, io.BytesIO(detail.encode()))
        return Reply({"choices": [{"message": {"content": text}}]})
    return SimpleNamespace(post=mock.Mock(side_effect=post))


class Eyes(FakeProvider):
    """能看图的那一家：光打个招呼也会回。"""

    def post(self, url, raw, headers, timeout):
        if isinstance(json.loads(raw)["messages"][-1]["content"], str):
            return Reply({"choices": [{"message": {"content": "ok"}}]})
        return super().post(url, raw, headers, timeout)


class Exam(unittest.TestCase):
    def test_one_that_sees_passes(self):
        e = first_run.exam(CFG, FakeProvider())
        self.assertEqual((e["ok"], e["unfit"], e["error"]), (True, False, ""))

    def test_voice_and_text_models_are_turned_down(self):
        """语音模型收到图常常回一句空的，“连通”测不出来；只会文字的会瞎猜，或者直接报不收图片。"""
        for net in (says(""), says("ok"), says("红蓝"), says("我看不到图片"), says(code=400, detail="does not support image input")):
            e = first_run.exam(CFG, net)
            self.assertTrue(e["unfit"], net)
            self.assertIn("此模型不可用，请更换多模态模型", e["error"])

    def test_other_trouble_is_not_blamed_on_the_model(self):
        for net, word in ((says(code=401, detail="bad key"), "401"), (says(code=404, detail="Model not exist."), "404"), (says(code=429), "429"), (says(code=503), "503"),
                          (says(code=400, detail="API key not valid"), "400"), (says(code=400, detail="enable_thinking is restricted to True"), "400")):
            e = first_run.exam(CFG, net)
            self.assertEqual((e["ok"], e["unfit"]), (False, False), word)
            self.assertIn(word, e["error"])
        net = SimpleNamespace(post=mock.Mock(side_effect=OSError("断了")))
        self.assertFalse(first_run.exam(CFG, net)["unfit"])

    def test_a_slip_gets_a_second_chance(self):
        with mock.patch.object(first_run, "sees", side_effect=[(False, 0, first_run.BLIND), (True, 800, "")]):
            self.assertTrue(first_run.exam(CFG)["ok"])


class Service(unittest.TestCase):
    def service(self, net, **cfg):
        s = server.VoiceService.__new__(server.VoiceService)
        ep = {**CFG, **cfg}
        s.settings = SimpleNamespace(persist=True, endpoint_for=lambda _: ep, get=lambda k: "direct")
        s.settings_transport, s.a, s.listeners = net, SimpleNamespace(no_mic=True), {}
        s._is_direct_mode = s._direct_brain_alive = lambda: True
        s.emit_state = mock.Mock()
        return s

    def test_the_test_button_asks_about_a_picture(self):
        r = self.service(says("")).test_settings_connection({"look": True})
        self.assertEqual((r["ok"], r["unfit"]), (False, True))
        self.assertIn("请更换多模态模型", r["error"])
        r = self.service(Eyes()).test_settings_connection({"look": True})
        self.assertEqual((r["ok"], r["unfit"]), (True, False))
        self.assertTrue(self.service(says("ok")).test_settings_connection({})["ok"])      # 只接给外部 Agent 的，不用看图
        r = self.service(says(code=401, detail="k-secret")).test_settings_connection({"look": True})
        self.assertFalse(r["unfit"])
        self.assertNotIn("k-secret", json.dumps(r))

    def test_the_one_in_use_is_checked_once(self):
        """配置文件里直接改的、换方案换来的，也要看得出来；考过的不再重考，换了好的马上不说了。"""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(server.where, "DATA", Path(d)):
            s = self.service(says(""))
            for asked in (2, 2):
                s.exam_model()
                end = time.time() + 5
                while not s.emit_state.called and time.time() < end:
                    time.sleep(0.01)
                s._limit = (-1e9, "")
                self.assertEqual(s.limit(), "此模型不可用，请更换多模态模型")
                self.assertEqual(s.settings_transport.post.call_count, asked)
                s.emit_state.reset_mock()
            self.assertNotIn("k-secret", (Path(d) / "model-exam.json").read_text("utf-8"))
            ok = {**CFG, "model": "other-vl"}
            s.settings.endpoint_for = lambda _: ok
            s._limit = (-1e9, "")
            with mock.patch.object(server.sys, "platform", "linux"):
                self.assertEqual(s.limit(), "")


if __name__ == "__main__":
    unittest.main()
