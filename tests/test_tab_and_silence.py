"""按名字切浏览器标签页（零模型）+ 噪音静默 + 执行轨迹。纯离线。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import ElementTable, UIElement  # noqa: E402
from desktop.runner import DesktopRunner, best_tab, tab_query, tab_title  # noqa: E402

TABS = ["有道翻译_文本、文档、网页、在线即时翻译 - 属于“雅思备考”群组",
        "我的队伍/成绩 - ModelScope - 属于“SGLang课程资料”群组 - 内存用量 - 80 MB",
        "「Build on SGLang」黑客松 · 完整赛事规则",
        "(1) YouTube - 内存用量 - 364 MB",
        "(5) Getting to know Temporal - YouTube"]


def tab_table():
    return ElementTable([UIElement(i + 1, "tab", n, (12, 100 + i * 54, 345, 48)) for i, n in enumerate(TABS)])


class TabParseTests(unittest.TestCase):
    def test_queries_from_real_utterances(self):
        self.assertEqual(tab_query("帮我打开浏览器的sgaline我的队伍成绩这个页面。"), "sgaline我队伍成绩")
        self.assertEqual(tab_query("在浏览器，我的队伍成绩这一面。"), "我队伍成绩")
        self.assertIsNone(tab_query("就在最后一页。"))
        self.assertIsNone(tab_query("帮我打开浏览器"))
        self.assertIsNone(tab_query("播放"))
        self.assertIsNone(tab_query("关闭这个标签页"))

    def test_match_tolerates_asr_errors_and_rejects_ambiguity(self):
        e, top, second = best_tab("sgaline我队伍成绩", tab_table())
        self.assertTrue(e.name.startswith("我的队伍/成绩"))
        self.assertGreater(top - second, 0.12)
        e2, top2, _ = best_tab("我队伍成绩modelgo", tab_table())
        self.assertTrue(e2.name.startswith("我的队伍/成绩"))
        self.assertEqual(tab_title(TABS[1]), "我的队伍/成绩 - ModelScope")


class BrowserFake(FakeBackend):
    def __init__(self, visible=True):
        super().__init__(process_name="claude.exe", window_title="Claude")
        self.visible = visible
        self.btitle = "chapter 3名词 - Tabbit"
        self.activated = False
        self.clicked = []

    def browser_windows(self):
        return [(42, self.btitle, "Tabbit Browser.exe")]

    def window_elements(self, hwnd, timeout=1.0):
        return tab_table()

    def activate_window(self, hwnd):
        self.activated = True
        self.process_name, self.window_title = "Tabbit Browser.exe", self.btitle
        return True

    def title_of(self, hwnd):
        return self.btitle

    def elements(self, frame=None):
        return tab_table() if self.visible else ElementTable()

    def execute(self, cmd, *a, **kw):
        if cmd.verb == "click":
            self.clicked.append((cmd.x, cmd.y))
            for e in tab_table():
                x, y, w, h = e.bounds
                if x <= cmd.x < x + w and y <= cmd.y < y + h:
                    self.btitle = tab_title(e.name) + " - Tabbit"
        return super().execute(cmd, *a, **kw)


class TabRunTests(unittest.TestCase):
    def runner(self, backend, planner=None):
        r = DesktopRunner(backend=backend, planner=planner or FakePlanner(['done "?"\n']), mode="drive",
                          input_guard_ms=0)
        return r

    def test_switches_tab_from_other_foreground_window_without_model(self):
        b = BrowserFake()
        planner = FakePlanner(['done "请问网址是什么？"\n'])
        rep = self.runner(b, planner).run("帮我打开浏览器的sgaline我的队伍成绩这个页面。")
        self.assertTrue(b.activated)
        self.assertEqual(len(b.clicked), 1)
        self.assertEqual(rep.done, "打开了。")
        self.assertEqual(planner.requests, [])
        self.assertTrue(b.btitle.startswith("我的队伍/成绩"))

    def test_hidden_tab_hands_to_planner_with_hint(self):
        b = BrowserFake(visible=False)
        planner = FakePlanner(['done "好了。"\n'])
        self.runner(b, planner).run("切到我的队伍成绩那个标签页")
        self.assertEqual(len(planner.requests), 1)
        self.assertTrue(any("当前不可见" in h for h in planner.requests[0].history))

    def test_already_on_tab(self):
        b = BrowserFake()
        b.btitle = "我的队伍/成绩 - ModelScope - Tabbit"
        rep = self.runner(b).run("切到我的队伍成绩那个标签页")
        self.assertEqual(rep.done, "已经在这页了。")
        self.assertEqual(b.clicked, [])


class SilenceTests(unittest.TestCase):
    def test_silent_report(self):
        self.assertTrue(fast_chat._silent_report(SimpleNamespace(done="", errors=[], stopped=False, results=[])))
        self.assertFalse(fast_chat._silent_report(SimpleNamespace(done="好了。", errors=[], stopped=False, results=[])))
        self.assertFalse(fast_chat._silent_report(None))

    def test_noise_turn_speaks_nothing_and_writes_trace(self):
        cfg = fast_chat.FastChatConfig(base_url="https://example.test/v1", api_key="k", model="m")
        runner = mock.Mock()
        runner.run.return_value = SimpleNamespace(ok=True, results=[], done="", errors=[], stopped=False,
                                                  route="planner", rounds=1, extra={}, timing={})
        brain = fast_chat.FastVoiceBrain(cfg, desktop_runner=runner)
        brain.trace = True
        spoken = []
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"AV_HISTORY_DIR": d}):
            res = brain.handle_turn("也也也绍些楚", lambda t, w, r: spoken.append(t))
            traces = list(Path(d).glob("desktop-*.jsonl"))
            self.assertEqual(len(traces), 1)
            self.assertIn("也也也绍些楚", traces[0].read_text(encoding="utf-8"))
        self.assertEqual(spoken, [])
        self.assertTrue(res["silent"])


if __name__ == "__main__":
    unittest.main()
