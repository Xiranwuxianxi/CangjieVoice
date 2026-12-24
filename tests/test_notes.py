"""开了记事本接着说就写进去；第几个标签页；叫停只管上一件事。"""
import threading
import types
import unittest
from unittest import mock

import dictation
import fast_chat
from desktop import tab_words
from desktop.apps import ResolvedApp
from desktop.dsl import DSLError, LineParser
from desktop.runner import DesktopRunner
from desktop.scene import Scene, TabInfo, WindowInfo


class Words(unittest.TestCase):
    def test_nth(self):
        for said, want in {"呃， 我要看第四个标签页。": (4, False), "第二个标签页": (2, False), "切到最后一个标签页": (-1, False), "关掉倒数第二个标签页": (-2, True),
                           "把第三个标签页关掉": (3, True), "打开第5个标签": (5, False), "三个标签页": None, "第二个视频": None, "右边第一个标签页": None}.items():
            self.assertEqual(tab_words.nth(said), want, said)

    def test_starts(self):
        for said, want in {"打开记事本。": ("记事本", False), "我打开新建记事本": ("记事本", True), "新建记事本": ("记事本", True), "新建一个。": ("", True), "新建文档": ("", True),
                           "开个新的记事本": ("记事本", True), "打开word": None, "新建标签页": None, "新建文件夹": None, "打开文件": None, "把记事本关掉": None}.items():
            self.assertEqual(dictation.starts(said), want, said)

    def test_write_or_do(self):
        for s in ("今天天气很好，我们去公园玩。", "打开窗户就能看到大海，心情特别好", "他说把门关上", "提醒他带伞", "我把作业写完了", "搜索功能还没做完", "几点了", "保存环境从我做起", "明天下午三点开会"):
            self.assertEqual(dictation.read(s), ("type", s), s)
        for s in ("保存", "换行", "关掉", "打开浏览器", "明天早上八点提醒我开会", "把标题改成红色", "帮我写一段春天的作文", "声音小一点", "第二个标签页", "截图", "撤销"):
            self.assertEqual(dictation.read(s)[0], "do", s)
        for s in ("写完了", "别记了", "好了，不写了"):
            self.assertEqual(dictation.read(s)[0], "end", s)
        for s in ("刚才那句不要", "删掉刚才那句话", "把上一句删掉"):
            self.assertEqual(dictation.read(s)[0], "undo", s)
        self.assertEqual(dictation.read("输入你好"), ("type", "你好"))
        self.assertEqual(dictation.split("今天天气很好。保存。"), ("今天天气很好。", "保存。"))
        self.assertEqual(dictation.split("今天天气很好。 明天也好。")[1], "")


class FakeRunner:
    def __init__(self):
        self.front, self.wrote, self.opened, self.cancel = ("x", "Safari"), [], [], threading.Event()

    def _foreground_fast(self):
        return self.front

    def open_note(self, what, new):
        self.opened.append((what, new))
        self.front = ("未命名", "TextEdit")
        return True, "TextEdit", new, ""

    def write_note(self, text, fresh):
        self.wrote.append((text, fresh))
        return True, ""

    def take_back(self, text):
        return True


class Turns(unittest.TestCase):
    def setUp(self):
        self.r, self.sent = FakeRunner(), []
        brain = types.SimpleNamespace(clock=lambda: 100.0, control_fn=lambda a, v: self.sent.append((a, v)), _get_desktop_runner=lambda: self.r)
        self.n = dictation.Notes(brain)

    def test_open_then_talk(self):
        self.assertIsNone(self.n.turn("今天天气很好。"))
        self.assertEqual(self.n.turn("打开记事本。")[0], "said")
        self.assertEqual(self.n.turn("今天天气很好。"), ("said", ""))
        self.assertEqual(self.n.turn("明天也好。"), ("said", ""))
        self.assertEqual(self.r.wrote, [("今天天气很好。", False), ("明天也好。", True)])      # 头一句先看是不是空白，后面接着写
        self.assertIsNone(self.n.turn("打开浏览器"))
        self.r.front = ("网页", "Safari")
        self.assertIsNone(self.n.turn("这句不是要记的"))      # 切走了就不往里写
        self.r.front = ("未命名", "TextEdit")
        self.assertEqual(self.n.turn("切回来接着记。"), ("said", ""))
        self.assertEqual(self.n.turn("写完了")[0], "said")
        self.assertIsNone(self.n.turn("这句也不记"))
        self.assertEqual(self.sent[-1], ("writing", ""))

    def test_new_one_needs_a_place_to_write(self):
        self.assertIsNone(self.n.turn("新建一个"))      # 前面是浏览器：不知道要新建什么
        self.r.front = ("a.txt", "notepad.exe")
        self.assertEqual(self.n.turn("新建一个"), ("said", "新建好了，你说我记。"))
        self.assertEqual(self.r.opened, [("", True)])

    def test_called_by_name_is_an_order(self):
        self.n.turn("新建记事本")
        self.assertEqual(self.n.turn("仓颉，把这段翻译成英文"), ("next", "把这段翻译成英文"))
        self.assertEqual(self.n.turn("今天很好。保存。"), ("next", "保存。"))
        self.assertEqual(self.r.wrote[-1][0], "今天很好。")


class StopFlag(unittest.TestCase):
    def test_a_stop_is_for_the_last_job_only(self):
        """真实出过的错：说新的一句会叫停上一件，牌子没摘，新的这句也被叫停，绕去问模型花了六秒。"""
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="", api_key="", model="m"))
        seen = []
        brain._runner = types.SimpleNamespace(cancel=threading.Event(), backend=None)
        brain._runner.cancel.set()
        brain.try_instant = lambda *a, **k: seen.append(brain._runner.cancel.is_set()) or "好。"
        brain.handle_turn("打开记事本。", lambda *a: {})
        self.assertEqual(seen, [False])


class Tabs(unittest.TestCase):
    def setUp(self):
        from desktop.protocol import ExecutionMode
        self.b = mock.MagicMock()
        self.b.platform = "macos"
        self.b.emergency_stop.return_value = False
        sc = Scene([WindowInfo(1, 11, "网页", "Safari", False, True)], [TabInfo(i + 1, 11, n, i, i == 0, "W1") for i, n in enumerate(("GitHub - x", "梦开始的地方", "LeetCode", "灵茶山艾府视频专辑-合集"))])
        self.r = DesktopRunner(self.b, mode=ExecutionMode.DRIVE)
        self.r._scene = lambda: sc

    def test_counts_along_the_tab_bar(self):
        self.b.switch_tab.return_value = True
        rep = self.r.run("我要看第四个标签页。")
        self.assertEqual((rep.done, self.b.switch_tab.call_args[0][0].index), ("到了，灵茶山艾府视频专辑。", 3))
        self.assertEqual(self.r.run("第七个标签页").done, "一共只有 4 个标签页。")
        self.assertIn("已经在这页", self.r.run("看第一个标签页").done)
        self.b.capture.assert_not_called()

    def test_bad_reference_says_what_is_there(self):
        with self.assertRaisesRegex(DSLError, "只有 T1 到 T4"):
            p = LineParser(100, 100, "norm1000", scene=self.r._scene())
            p.parse_line("go T9")
        cmd = LineParser(1000, 1000, "norm1000").parse_line('click 382,109 "梦开始的地方"')
        self.assertEqual((cmd.verb, cmd.label), ("click", "梦开始的地方"))


class Gate(unittest.TestCase):
    def test_everything_said_counts_while_the_note_is_in_front(self):
        import attention
        import server
        c = types.SimpleNamespace(writing=("TextEdit", 0.0), gate=attention.Gate(), settings={}, quiet_turn=True, said_hello=False, selective=lambda: True, emit=lambda *a, **k: None)
        c.taking_notes = lambda: server.VoiceService.taking_notes(c)
        said = "昨天我跟他说这个事情其实挺难的"
        with mock.patch.object(server.time, "monotonic", return_value=10.0), mock.patch.object(attention, "front_process", return_value="TextEdit"):
            self.assertEqual(server.VoiceService.for_me(c, said), said)
        c.writing = ("TextEdit", server.time.monotonic())
        with mock.patch.object(attention, "front_process", return_value="Safari"):
            self.assertEqual(server.VoiceService.for_me(c, said), "")      # 切走了：照旧挑着听


class Keys(unittest.TestCase):
    def test_every_event_says_which_modifiers_are_held(self):
        """真实出过的错：按过方向键后系统把 fn 带进后面的快捷键，复制粘贴全失灵；cmd 带进下一次点击。"""
        from desktop.backends import macos
        class B(macos.MacOSBackend):
            q, _held, _to_points = mock.MagicMock(), 0, staticmethod(lambda x, y: (x, y))
        b = B.__new__(B)
        flags = b.q.cg.CGEventSetFlags
        b._key(macos.KEYCODES["down"], True, 0x100000)
        self.assertEqual(flags.call_args[0][1], 0x100000 | 0xA00000)
        b._key(macos.KEYCODES["backspace"], True)
        self.assertEqual(flags.call_args[0][1], 0)
        flags.reset_mock()
        b._mouse_event(1, 5, 5)
        self.assertEqual(flags.call_args[0][1], 0)


class Apps(unittest.TestCase):
    def test_found_apps_are_known(self):
        self.assertTrue(ResolvedApp("app_name", "TextEdit", "TextEdit", True).known)
        self.assertFalse(ResolvedApp("app_name", "李老师", "李老师").known)


if __name__ == "__main__":
    unittest.main()
