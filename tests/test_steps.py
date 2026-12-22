"""悬浮窗上“做到哪了”那几行：每一步怎么说、怎么报。"""
from __future__ import annotations

import time
import types
import unittest

from desktop import chat, steps
from desktop.protocol import ActionCommand


class WordsTest(unittest.TestCase):
    def test_plain_words(self):
        for cmd, want in (
            (ActionCommand(verb="click", x=1, y=2, label="关闭弹幕"), "点「关闭弹幕」"),
            (ActionCommand(verb="click", x=1, y=2), "点一下"),
            (ActionCommand(verb="press", keys=("ctrl", "s")), "按 ctrl+s"),
            (ActionCommand(verb="scroll", direction="down", amount=3), "往下翻"),
            (ActionCommand(verb="open", text="微信"), "打开微信"),
            (ActionCommand(verb="open", text="https://example.com/a?b=c"), "打开网页"),
            (ActionCommand(verb="close", text="T5", label="哔哩哔哩"), "关掉哔哩哔哩"),
            (ActionCommand(verb="wait", seconds=1), ""),
        ):
            self.assertEqual(steps.words(cmd), want)

    def test_never_shows_what_is_typed(self):
        self.assertEqual(steps.words(ActionCommand(verb="type", text="我的密码是一二三")), "打字")

    def test_long_names_are_cut(self):
        self.assertLessEqual(len(steps.words(ActionCommand(verb="click", x=1, y=1, label="很" * 40))), 13)


class ReportTest(unittest.TestCase):
    def test_broken_window_never_stops_the_work(self):
        from desktop.runner import DesktopRunner
        r = types.SimpleNamespace(on_step=lambda text, live: 1 / 0)
        DesktopRunner.step(r, "打字")
        got = []
        r.on_step = lambda text, live: got.append((text, live))
        DesktopRunner.step(r, "", True)
        DesktopRunner.step(r, steps.LOOK, True)
        self.assertEqual(got, [("看屏幕", True)])

    def test_runner_reports_each_step(self):
        from desktop.backends.fake import FakeBackend
        from desktop.runner import DesktopRunner
        r = DesktopRunner(FakeBackend(), mode="drive", input_guard_ms=0)
        got = []
        r.on_step = lambda text, live: got.append(text)
        r.run("往下滚")
        self.assertEqual(got, ["往下翻"])

    def test_chat_has_a_silent_default(self):
        chat.Chat((0, 0, 10, 10), lambda b, k: [], lambda *a: True).note("打字")

    def test_server_passes_it_on(self):
        import server
        out = []
        s = types.SimpleNamespace(turn_at=time.perf_counter() - 2.0, emit=lambda kind, **kw: out.append((kind, kw)))
        server.VoiceService.control(s, "step", {"text": "找到小雨"})
        server.VoiceService.control(s, "step", {"text": "  "})
        server.VoiceService.control(s, "step", "乱传的")
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0][0], out[0][1]["text"], out[0][1]["live"]), ("step", "找到小雨", False))
        self.assertAlmostEqual(out[0][1]["s"], 2.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()
