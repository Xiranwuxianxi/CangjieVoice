"""docs/BEHAVIOR.zh-CN.md 里的每条规矩都得有测试守着；这里还放着真机上真实出过的错，一条都不许再犯。"""
from __future__ import annotations

import ast
import re
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fast_chat  # noqa: E402
import server  # noqa: E402
from desktop import window_words  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ActionCommand, ActionResult, ElementTable, Platform  # noqa: E402
from desktop.runner import DesktopRunner, _not_asked_to_type  # noqa: E402


class _Planner(FakePlanner):
    supports_text_only = False


def acted(said: str, answer: str, title: str = "豆包", proc: str = "豆包"):
    """模型这样答的时候，真正按下去、打出去的是什么。"""
    log, screen = [], FakeBackend(1400, 900, platform=Platform.MACOS, process_name=proc, window_title=title, elements=[])
    screen.foreground_info = lambda: (title, proc)
    screen._apply = lambda cmd, mode: (log.append(cmd.to_dsl()), "ok")[1]
    r = DesktopRunner(screen, planner=_Planner([answer, 'done "好了"\n', 'done "好了"\n']), mode="drive", input_guard_ms=0, max_rounds=2, confirm=lambda *_: True)
    try:
        rep = r.run(said)
    finally:
        r.close() if hasattr(r, "close") else None
    return log, rep


class RuleBook(unittest.TestCase):
    def test_every_rule_is_guarded(self):
        have = set()
        for f in (ROOT / "tests").glob("test_*.py"):
            for c in ast.parse(f.read_text("utf-8")).body:
                if isinstance(c, ast.ClassDef):
                    have |= {f"{f.stem}.{c.name}.{m.name}" for m in c.body if isinstance(m, ast.FunctionDef)}
        counts = []
        for name in ("BEHAVIOR.zh-CN.md", "BEHAVIOR.md"):
            rules = re.split(r"^### ", (ROOT / "docs" / name).read_text("utf-8"), flags=re.M)[1:]
            counts.append([re.findall(r"`(test_[\w.]+)`", x) for x in rules])
            for x, tests in zip(rules, counts[-1]):
                self.assertTrue(tests, f"{name} 这条没有测试守着：{x.splitlines()[0]}")
                self.assertEqual([t for t in tests if t not in have], [], f"{name} 写的测试不存在")
        self.assertEqual(counts[0], counts[1], "中英文两份规矩对不上")
        self.assertGreaterEqual(len(counts[0]), 18)


class OnlyLook(unittest.TestCase):
    """真实出过的错：说“我想看第四个问题”，它点开之后又打了一句乱的，还发给了豆包。"""
    BAD = 'click 700 500 "第四个问题"\ntype "18" "第四个问题是什么？"\npress enter\n'

    def test_looking_never_types_or_sends(self):
        for said in ("我想看第四个问题。", "打开第二个", "点开最后一条", "看第三个视频"):
            log, _ = acted(said, self.BAD)
            self.assertFalse([x for x in log if x.startswith(("type", "press enter"))], (said, log))

    def test_searching_for_what_he_named_is_fine(self):
        self.assertFalse(_not_asked_to_type("打开考研群", "考研群"))
        for said in ("搜一下第四个问题", "给第一个人发你好", "在第二个框输入张三", "问它第四个问题是什么", "把第三个改成李四"):
            self.assertFalse(_not_asked_to_type(said, "随便什么"), said)

    def test_a_quoted_number_is_a_place_not_text(self):
        t = ElementTable()
        t.center = lambda i: (30, 40)
        try:
            cmd = LineParser(1400, 900, "pixel", t).parse_all('type "18" "你好"\n')[0]
            self.assertEqual(cmd.text, "你好")
        except Exception as e:  # noqa: BLE001 表里没有 18 号：报错可以，绝不能把 18 打进去
            self.assertNotIn("你好\"", getattr(e, "text", ""))
        self.assertEqual(LineParser(1400, 900, "pixel", ElementTable()).parse_all('type "他说"好"了"\n')[0].text, '他说"好"了')


class InFront(unittest.TestCase):
    """真实出过的错：打开豆包，窗口没到前面，它却说“豆包打开了”。"""

    def report(self, detail):
        cmd = ActionCommand(verb="open", text="豆包", raw='open "豆包"')
        return types.SimpleNamespace(timing={}, results=[ActionResult(cmd, "executed", detail, "L0")])

    def test_open_means_he_can_see_it(self):
        self.assertEqual(fast_chat._did(self.report("open -a Doubao")), "豆包打开了。")
        said = fast_chat._did(self.report("open -a Doubao（打开了，但没能放到最前面）"))
        self.assertIn("没切到最前面", said)
        self.assertNotIn("打开了。", said)

    def test_mac_raises_the_window_itself(self):
        from desktop.backends import macos
        b = macos.MacOSBackend.__new__(macos.MacOSBackend)
        b.auto_front, b._esc, b.osascript_timeout = True, types.SimpleNamespace(triggered=False), 4.0
        for front, want in ((True, ""), (False, macos.NOT_IN_FRONT)):
            n = types.SimpleNamespace(trusted=lambda: True, bring_app=mock.Mock(return_value=front))
            ran = mock.Mock(return_value=types.SimpleNamespace(returncode=0, stderr=b""))
            with mock.patch.object(macos, "native", return_value=n), mock.patch.object(macos.subprocess, "run", ran), \
                    mock.patch.object(macos.apps, "default_index", return_value=types.SimpleNamespace(resolve=lambda t: types.SimpleNamespace(target="Doubao"))):
                self.assertTrue(b._open("豆包").endswith("Doubao" + want))
            self.assertEqual([c[0][0][0] for c in ran.call_args_list], ["open"])      # 不用 AppleScript：第一次会弹窗问，没人点就卡住

    def test_bring_it_forward_means_what_was_just_opened(self):
        for said in ("放到前面来。", "放到最前面", "把它放到前面来", "置顶"):
            self.assertEqual(window_words.parse(said), ("go", ""), said)
        for said in ("把豆包放到前面来", "豆包放前面"):
            self.assertEqual(window_words.parse(said), ("go", "豆包"), said)
        for said in ("别放到前面", "把这行放到最前面吗", "把标题放在图片前面"):
            self.assertNotEqual((window_words.parse(said) or ("",))[0], "go", said)

    def test_same_open_again_is_done_again_not_pondered(self):
        b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
        b._attempts = [{"at": 100.0, "user": "打开豆包", "reply": "豆包打开了。", "steps": "open 豆包", "typed": False}]
        b.config = types.SimpleNamespace(desktop_enabled=True)
        b._known_app = lambda name: name == "豆包"
        self.assertEqual(b._retry_note("打开豆包", 110.0), "")

    def test_closing_page_after_page(self):
        """真实出过的错：关了一页又说一遍“关掉当前标签页”，它当成上次没关成，想了 28 秒，后面的“再关”也堵住了。"""
        b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
        b.config, b.clock, b._fixing = types.SimpleNamespace(desktop_enabled=True), lambda: 110.0, False
        for said in ("关掉当前标签页", "把这个页面关掉。", "关闭这个标签页吧"):
            b._attempts = [{"at": 100.0, "user": said, "reply": "这页关掉了。", "steps": "press cmd+w", "typed": False}]
            self.assertEqual(b._retry_note(said, 110.0), "", said)
            self.assertTrue(b._retry_note("没关掉", 110.0))      # 说没成的还是要想想
        b._dial, b._ask, b._paused, b._sure, b._sure_pc = ("", 0.0), None, -1e9, None, None
        for said in ("再关", "在关", "再关一个", "接着关"):
            b._attempts, b._repeat = [], ("关掉当前标签页", 105.0)
            self.assertEqual(b._dialed(said), "关掉当前标签页", said)
            b._repeat = ("下一首", 105.0)
            self.assertEqual(b._dialed(said), said)
        b._repeat = ("关掉当前标签页", 105.0)
        self.assertEqual(b._dialed("再关掉微信"), "再关掉微信")


class OwnVoice(unittest.TestCase):
    """真实出过的错：它自己说的“有什么需要帮忙的吗？”，被记成了用户说的。"""

    def heard(self, said, text, ago=5.0):
        s = server.VoiceService.__new__(server.VoiceService)
        s.say_text, s.say_end, s.speaking_agent = said, time.time() - ago, None
        return s.without_echo(text)

    def test_its_own_words_are_cut_off(self):
        mine = "我在听，有什么需要帮忙的吗？"
        self.assertEqual(self.heard(mine, "有什么需要帮忙的吗？ 你为什么要输入两次？"), "你为什么要输入两次？")
        self.assertEqual(self.heard(mine, "有什么需要帮忙的吗？"), "")

    def test_his_words_stay(self):
        self.assertEqual(self.heard("豆包打开了。", "打开豆包"), "打开豆包")
        self.assertEqual(self.heard("要打开哪个？", "打开第一个，然后往下翻"), "打开第一个，然后往下翻")
        self.assertEqual(self.heard("有什么需要帮忙的吗？", "有什么需要帮忙的吗？ 好", ago=60), "有什么需要帮忙的吗？ 好")


class Honest(unittest.TestCase):
    """真实出过的错：问“在干什么”，它答“我在听”；问“为什么输入两次”，它一声不吭。"""

    def brain(self, acts, ago=10.0):
        b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
        b.clock = lambda: 100.0
        b._attempts = [{"at": 100.0 - ago, "user": "我想看第四个问题。", "reply": "", "steps": "", "acts": acts}]
        return b

    def test_says_what_it_really_did(self):
        b = self.brain([("click", "GPT 一个月费用"), ("type", "第四个问题"), ("press", "enter")])
        self.assertEqual(b._what_i_did("在干什么？"), "刚才你说「我想看第四个问题」，我点了「GPT 一个月费用」、打了「第四个问题」、按了回车。")
        self.assertIn("我弄错了", b._what_i_did("你为什么要输入两次？"))
        self.assertIn("什么都没动", self.brain([])._what_i_did("你刚才在干嘛"))

    def test_other_questions_are_not_about_it(self):
        b = self.brain([("click", "x")])
        for said in ("他在干什么", "为什么天是蓝的", "怎么输入公式才对", "打开豆包"):
            self.assertEqual(b._what_i_did(said), "", said)
        self.assertEqual(self.brain([("click", "x")], ago=999)._what_i_did("在干什么"), "")


if __name__ == "__main__":
    unittest.main()
