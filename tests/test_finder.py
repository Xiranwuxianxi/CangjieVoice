# -*- coding: utf-8 -*-
"""在硬盘里找文件夹 / 文件、找不准就问、没做成不许说做成了、做到一半能叫停。全部用临时目录和假后端，不碰真实桌面。"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import fast_chat
import finder
from desktop import apps
from desktop.backends.fake import FakeBackend
from desktop.deepseek import FakePlanner
from desktop.dsl import LineParser
from desktop.runner import DesktopRunner
from tests.offline import NoModel


def tree(root, *paths):
    for p in paths:
        q = Path(root) / p
        if q.suffix:
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text("x", encoding="utf-8")
        else:
            q.mkdir(parents=True, exist_ok=True)


class Hearing(unittest.TestCase):
    def test_what_is_wanted(self):
        for text, name, drive, folder in (
            ("打开 O P C 文件夹。", "OPC", "", True),
            ("帮我打开 E 盘的 O P C 文件夹。", "OPC", "E", True),
            ("打开一盘的OPC文件夹", "OPC", "E", True),
            ("在 D 盘帮我找一下专科三年规划", "专科三年规划", "D", None),
            ("找一下雅思的 word 文档", "雅思", "", False),
            ("打开大学成长那个文档", "大学成长", "", False),
            ("打开D盘", "", "D", True),
            ("麻烦你打开一下 e 盘里面的 Docs 目录吧", "Docs", "E", True),
        ):
            w = finder.parse(text)
            self.assertIsNotNone(w, text)
            self.assertEqual((w.name, w.drive, w.folder), (name, drive, folder), text)

    def test_not_about_the_disk(self):
        for text in ("打开微信", "打开下载文件夹", "打开文件夹", "切到第二个标签", "打开百度网盘", "打开飞书文档", "点一下文件", "今天天气怎么样",
                     "打开最近的文件", "这个文件夹里有什么", "输入打开 E 盘", "保存文件", "下一盘棋", "把这个文件删掉", "新建文件夹", "打开新的文件夹", "关掉这个文件夹"):
            self.assertIsNone(finder.parse(text), text)

    def test_rest_of_the_sentence(self):
        w = finder.parse("打开 E 盘的 Opc 文件夹，看看里面都有什么")
        self.assertEqual((w.name, w.rest), ("Opc", "看看里面都有什么"))
        w = finder.parse("打开 D 盘 books 里的雅思文件夹")
        self.assertEqual((w.name, w.inside, w.drive), ("雅思", "books", "D"))

    def test_likeness(self):
        self.assertEqual(finder.likeness("OPC", "Opc"), 1.0)
        self.assertGreaterEqual(finder.likeness("OBC", "Opc"), finder.SURE)
        self.assertGreaterEqual(finder.likeness("屠鸭计划", "a屠鸭计划"), finder.SURE)
        self.assertGreaterEqual(finder.likeness("图鸭计划", "屠鸭计划"), finder.SURE)
        self.assertLess(finder.likeness("第2集", "第3集"), finder.SURE)
        self.assertLess(finder.likeness("OPC", "Docs"), finder.MAYBE)


class Searching(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        tree(self.root, "Opc/AgentVoice", "Opc/skill/deep/opc", "books/雅思", "music/雅思", "书/大学成长.docx", "node_modules/Opc", "tool.exe")

    def find(self, want, **kw):
        return finder.search(want, roots=[self.root], **kw)

    def test_root_one_wins_over_buried_one(self):
        hit, ask = finder.choose(self.find(finder.Want("OPC")))
        self.assertEqual(Path(hit.path), Path(self.root) / "Opc")
        self.assertEqual(ask, [])

    def test_two_same_names_are_asked_and_answered(self):
        want = finder.Want("雅思")
        hit, options = finder.choose(self.find(want))
        self.assertIsNone(hit)
        ask = finder.Ask(want, options)
        self.assertRegex(ask.question(), "找到两个.*books.*music|找到两个.*music.*books")
        for said, parent in (("第二个", options[1]), ("books 里的那个", None), ("music 那个", None), ("前面那个", options[0])):
            got = finder.answer(ask, said, self.find)
            self.assertIsInstance(got, finder.Hit, said)
            if parent is not None:
                self.assertEqual(got.path, parent.path)
            else:
                self.assertIn(said.split()[0], got.path)
        self.assertEqual(finder.answer(ask, "算了", self.find), "")
        self.assertIsNone(finder.answer(ask, "把音量调大一点", self.find))

    def test_missing_one_asks_where_then_uses_the_clue(self):
        ask = finder.Ask(finder.Want("火星基地"), [])
        self.assertIn("在哪个盘", ask.question())
        got = finder.answer(ask, "里面有个大学成长", self.find)
        self.assertEqual(Path(got.path), Path(self.root) / "书")
        again = finder.answer(ask, "是叫月球基地", self.find)
        self.assertIsInstance(again, finder.Ask)
        self.assertIn("还是没找到", again.question())

    def test_child_of_open_folder(self):
        opened = os.path.join(self.root, "Opc")
        self.assertEqual(finder.children(opened, "打开里面的 agent voice").name, "AgentVoice")
        self.assertIsNone(finder.children(opened, "打开微信"))
        self.assertIsNone(finder.children(opened, "打开第一个"))


class UsualPlacesFirst(unittest.TestCase):
    def test_desktop_is_found_even_when_the_disk_is_slow(self):
        """云端真 Windows 上出过：桌面上就摆着的文件夹，从盘根扫了两秒还没轮到它，就说没找到。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            desk = root / "Users" / "x" / "Desktop"
            (desk / "四上资料").mkdir(parents=True)
            walk, asked = finder._walk, []

            def slow(roots, *a):
                asked.append(list(roots))
                return walk(roots, *a) if roots == [str(desk)] else iter(())      # 整个盘来不及扫
            with mock.patch.object(finder, "usual", lambda: [str(desk)]), mock.patch.object(finder, "drives", lambda: [str(root)]):
                with mock.patch.object(finder, "_walk", slow):
                    self.assertEqual([h.name for h in finder.search(finder.Want(name="四上资料", folder=True))], ["四上资料"])
                self.assertCountEqual(asked, [[str(desk)], [str(root)]])      # 整个盘还是要扫，别处也可能有
                self.assertEqual(len(finder.search(finder.Want(name="四上资料", folder=True))), 1)      # 两遍都扫到的只算一个


class FakeConfigBrain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        tree(self.root, "Opc/AgentVoice", "books/雅思", "music/雅思")
        self.said, self.opened = [], []

    def brain(self, *rounds, backend=None):
        cfg = fast_chat.FastChatConfig(api_key="k", base_url="http://127.0.0.1:9", model="m", desktop_enabled=True, desktop_always=True, desktop_mode="drive")
        runner = DesktopRunner(backend or FakeBackend(elements=[]), planner=FakePlanner(list(rounds)), mode="drive", input_guard_ms=0, max_rounds=5, text_first="off",
                               confirm=lambda *_: True)
        b = fast_chat.FastVoiceBrain(cfg, transport=NoModel(), desktop_runner=runner)
        self.addCleanup(b.close)
        b.finder = lambda want, near="", inside="", depth=7: finder.search(want, roots=[self.root], near=near, inside=inside, depth=depth)
        b.opener = lambda hit: self.opened.append(hit.path) or True
        b._front_window = lambda: {}
        self.power = []
        b.power_fn = lambda what: self.power.append(what) or "好。"
        return b

    def turn(self, b, text):
        return b.handle_turn(text, say_fn=lambda t, wait, rec: self.said.append(t) or {})

    def test_opens_directly_without_the_model(self):
        b = self.brain()
        r = self.turn(b, "打开 O P C 文件夹。")
        self.assertEqual([Path(p).name for p in self.opened], ["Opc"])
        self.assertIn("Opc 打开了", r["reply"])
        self.assertEqual(b._desktop_runner.planner.requests if hasattr(b._desktop_runner.planner, "requests") else [], [])

    def test_asks_then_opens_the_chosen_one(self):
        b = self.brain()
        self.assertIn("要哪个", self.turn(b, "打开雅思文件夹")["reply"])
        self.assertEqual(self.opened, [])
        self.turn(b, "music 里那个")
        self.assertIn("music", self.opened[0])

    def test_wrong_one_switches_to_the_other(self):
        b = self.brain()
        self.turn(b, "打开雅思文件夹")
        self.turn(b, "第一个")
        self.turn(b, "不是这个")
        self.assertEqual(len(set(self.opened)), 2)

    def test_not_found_asks_and_does_not_touch_anything(self):
        backend = FakeBackend(elements=[])
        b = self.brain(backend=backend)
        r = self.turn(b, "打开火星基地文件夹")
        self.assertRegex(r["reply"], "没找到.*哪个盘")
        self.assertEqual((backend.log, self.opened), ([], []))
        self.assertEqual(self.turn(b, "算了")["reply"], "好，不找了。")

    def test_rest_goes_to_the_planner_with_the_path(self):
        b = self.brain('click 10 10 "x"\ndone "新建好了。"\n', 'done "新建好了。"\n')
        self.turn(b, "打开 OPC 文件夹，新建一个文件夹叫测试")
        self.assertEqual(len(self.opened), 1)
        self.assertTrue("已经替用户打开了" in str(b._desktop_runner.planner.__dict__))

    def test_complaint_brings_it_back_to_front(self):
        b = self.brain()
        self.turn(b, "打开 OPC 文件夹")
        r = self.turn(b, "没看见。")
        self.assertEqual(len(self.opened), 2)
        self.assertIn("最前面", r["reply"])

    def test_bare_name(self):
        b = self.brain()
        b._known_app = lambda name: False
        self.assertIn("打开了", self.turn(b, "打开 OPC")["reply"])
        b2 = self.brain('done "没看到这个。"\n')
        b2._known_app = lambda name: True
        self.opened.clear()
        self.turn(b2, "打开 OPC")
        self.assertEqual(self.opened, [])

    def test_shutdown_asks_first(self):
        b = self.brain()
        self.assertIn("关机吗", self.turn(b, "帮我关机")["reply"])
        self.assertEqual(self.power, [])
        self.turn(b, "不要")
        self.turn(b, "对")
        self.assertEqual(self.power, [])
        self.turn(b, "关机")
        self.turn(b, "对，关吧")
        self.turn(b, "锁屏")
        self.assertEqual(self.power, ["off", "lock"])

    def test_halt_stops_the_run(self):
        backend = FakeBackend(elements=[])
        b = self.brain('press a\npress b\npress c\ndone "好了。"\n', backend=backend)
        real = backend.execute

        def execute(cmd, mode):
            res = real(cmd, mode)
            b.interrupted("停下")
            return res
        backend.execute = execute
        r = self.turn(b, "连着按几个键试试看")
        self.assertEqual(len(backend.log), 1)
        self.assertEqual(r["reply"], "")
        self.assertTrue(self.turn(b, "停下")["reply"].startswith("停了。已经"))      # 说清做到哪了、留着什么

    def test_other_speech_does_not_stop_the_run(self):
        backend = FakeBackend(elements=[])
        b = self.brain('press a\npress b\ndone "按好了。"\n', backend=backend)
        real = backend.execute
        backend.execute = lambda cmd, mode: (b.interrupted("然后打开 D 盘"), real(cmd, mode))[1]
        self.turn(b, "连着按几个键试试看")
        self.assertEqual(len(backend.log), 2)

    def test_question_with_options_is_not_cut(self):
        q = "找到两个：D 盘 books 里的 雅思，E 盘 music 里的 雅思。要哪个？"
        self.assertEqual(fast_chat._brief(q), q)


class Honest(unittest.TestCase):
    def run_it(self, text, *rounds, **kw):
        self.backend = kw.pop("backend", None) or FakeBackend(elements=[], window_title="别的窗口")
        r = DesktopRunner(self.backend, planner=FakePlanner(list(rounds)), mode="drive", instant=False, input_guard_ms=0, max_rounds=5, text_first="off",
                          confirm=lambda *_: True)
        r.finder = kw.pop("finder", None)
        return r.run(text)

    def test_windows_paths(self):
        for line, want in (('open "E:\\OPC"', "E:\\OPC"), ('open "D:\\"', "D:\\"), ('open "E:\\new\\temp"', "E:\\new\\temp"),
                           ('open "E:\\\\Opc"', "E:\\Opc"), ('open "E:/Opc"', "E:/Opc")):
            p = LineParser(100, 100)
            self.assertEqual([c.text for c in p.parse_all(line + "\n")], [want], (line, p.errors))

    def test_nothing_done_cannot_claim_success(self):
        rep = self.run_it("打开 E 盘的 OPC 文件夹", 'wait 0\ndone "OPC 文件夹打开了。"\n', 'done "打开了。"\n')
        self.assertNotIn("打开了", rep.done)
        self.assertEqual(self.backend.log, [])

    def test_describing_the_state_is_fine(self):
        rep = self.run_it("继续播放", 'done "已经在播了。"\n')
        self.assertEqual(rep.done, "已经在播了。")

    def test_failed_open_stops_the_following_typing(self):
        b = FakeBackend(elements=[], window_title="别的窗口")
        real = b.execute

        def execute(cmd, mode):
            if cmd.verb == "open":
                raise FileNotFoundError("没有这个")
            return real(cmd, mode)
        b.execute = lambda cmd, mode: self._guard(execute, cmd, mode)
        rep = self.run_it("打开资源管理器找 OPC", 'open "xx"\nwait 0\ntype "OPC"\npress enter\ndone "打开了。"\n', 'done "没打开成。"\n', backend=b)
        self.assertEqual(b.typed, [])
        self.assertEqual(rep.done, "没打开成。")

    @staticmethod
    def _guard(fn, cmd, mode):
        from desktop.protocol import ActionResult
        try:
            return fn(cmd, mode)
        except OSError as e:
            return ActionResult(cmd, "error", str(e))

    def test_does_not_type_blind_after_opening(self):
        import desktop.runner as R
        with mock.patch.object(R, "OPEN_SETTLE_S", 0.05):
            rep = self.run_it("打开记事本写上你好", 'open "记事本"\nwait 0\ntype "你好"\ndone "写上了。"\n', 'done "记事本没弹出来。"\n')
        self.assertEqual(self.backend.typed, [])
        self.assertEqual(rep.done, "记事本没弹出来。")
        self.run_it("打开 bing 搜你好", 'open "https://bing.com"\nclick 500 500 "搜索框"\ntype "你好"\n', 'done "页面还没出来。"\n')
        self.assertEqual([x for x in self.backend.log if "open" not in x], [])

    def test_types_when_the_app_is_in_front(self):
        b = FakeBackend(elements=[], window_title="别的窗口")
        real = b.execute

        def execute(cmd, mode):
            if cmd.verb == "open":
                b.window_title = "无标题 - 记事本"
            return real(cmd, mode)
        b.execute = execute
        self.run_it("打开记事本写上你好", 'open "记事本"\nwait 0\ntype "你好"\ndone "写上了。"\n', 'done "写上了。"\n', backend=b)
        self.assertEqual(b.typed, ["你好"])

    def test_sending_is_checked_before_it_is_claimed(self):
        rep = self.run_it("把这句话发给张三", 'press enter\ndone "发给张三了。"\n', 'done "没发出去，还停在输入框里。"\n')
        self.assertEqual(rep.done, "没发出去，还停在输入框里。")

    def test_unreadable_command_blocks_the_rest(self):
        rep = self.run_it("点那个按钮然后写字", 'click abc\ntype "OPC"\ndone "写好了。"\n', 'done "没找到那个按钮。"\n')
        self.assertEqual(self.backend.typed, [])
        self.assertEqual(rep.done, "没找到那个按钮。")

    def test_find_command(self):
        asked = []
        rep = self.run_it("把那份规划打开", 'find "规划" D\n', 'open "D:/x/规划.docx"\ndone "规划打开了。"\n',
                          finder=lambda name, drive: asked.append((name, drive)) or [("D:\\x\\规划.docx", False)])
        self.assertEqual(asked, [("规划", "D")])
        self.assertTrue(any("规划.docx" in x for x in self.backend.log))
        self.assertEqual(rep.done, "规划打开了。")


class SaveAndCoords(unittest.TestCase):
    """实测里抓到的：保存框不认斜杠；历史里写屏幕像素，模型照抄就点到了屏幕边上。"""

    def _parser(self, **kw):
        from desktop.dsl import LineParser
        return LineParser(2520, 1680, "norm1000", source="model", **kw)

    def test_out_of_range_is_refused_not_clamped(self):
        p = self._parser()
        self.assertEqual(p.parse_all("click 1763 638\n"), [])
        self.assertIn("超出范围", p.errors[0][1])
        self.assertEqual(p.parse_all("click 100 200 1500 300\n"), [])
        got = p.parse_all("click 1000 1000\n")
        self.assertEqual((got[0].x, got[0].y), (2519, 1679))

    def test_history_uses_the_models_own_coordinates(self):
        from desktop.protocol import ElementTable
        from desktop.runner import _told
        p = self._parser()
        cmd = p.parse_all('click 700 380 "保存"\n')[0]
        self.assertGreater(cmd.x, 1000)
        self.assertEqual(_told(cmd, p, ElementTable()), 'click 700 380 "保存"')
        self.assertEqual(_told(p.parse_all("press ctrl+s\n")[0], p, ElementTable()), "press ctrl+s")


class KeepUserFiles(unittest.TestCase):
    """真机上踩过的坑：记事本自动恢复了旧文件，全选重打再保存，把原来的内容冲掉了。"""

    def go(self, said, title, rounds, proc="Notepad.exe"):
        b = FakeBackend(elements=[], window_title=title, process_name=proc, platform="windows")
        real = b.execute

        def execute(cmd, mode):
            if list(cmd.keys) == ["ctrl", "n"]:
                b.window_title = "无标题 - Notepad"
            return real(cmd, mode)
        b.execute = execute
        r = DesktopRunner(b, planner=FakePlanner(rounds), mode="drive", instant=False, input_guard_ms=0, max_rounds=6, text_first="off", confirm=lambda *_: True)
        return b, r.run(said)

    def test_never_writes_into_a_restored_file(self):
        b, _ = self.go("打开记事本，写上今天要交作业", "cut-off.txt - Notepad",
                       ['open "notepad"\ntype "今天要交作业"\n', 'press ctrl+n\ntype "今天要交作业"\ndone "写好了。"\n', 'done "写好了。"\n'])
        self.assertEqual([x.split(":")[1].split(" ")[0] + (" ctrl+n" if "ctrl+n" in x else "") for x in b.log], ["open", "press ctrl+n", "type"])

    def test_never_wipes_or_overwrites(self):
        for rounds in (['press ctrl+a\ntype "新内容"\n', 'done "没弄成。"\n'], ['press ctrl+a\npress backspace\n', 'done "没弄成。"\n'],
                       ['press ctrl+s\n', 'done "没弄成。"\n']):
            b, _ = self.go("加上一句明天交作业", "cut-off.txt - Notepad", rounds)
            self.assertFalse(any("type" in x or "backspace" in x or "ctrl+s" in x for x in b.log), b.log)

    def test_allowed_when_the_user_says_so(self):
        b, _ = self.go("把内容全部删掉，改成新内容，然后保存", "cut-off.txt - Notepad", ['press ctrl+a\ntype "新内容"\npress ctrl+s\ndone "改好了。"\n', 'done "改好了。"\n'])
        self.assertEqual(len(b.log), 3)

    def test_path_is_not_typed_into_the_text(self):
        b, _ = self.go("把它存到桌面，文件名叫作业", "*今天要交作业 - Notepad", ['type "D:/桌面/作业.txt"\npress enter\n', 'done "没存上。"\n'])
        self.assertEqual(b.typed, [])

    def test_saved_means_the_file_exists(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "作业.txt").replace("\\", "/")
            b, rep = self.go("把它存到桌面，文件名叫作业", "另存为", [f'type "{p}"\npress enter\ndone "存好了。"\n'] + ['done "存好了。"\n'] * 4)
            self.assertIn("没存上", rep.done)
            Path(p).write_text("x", encoding="utf-8")
            b, rep = self.go("把它存到桌面，文件名叫作业", "另存为", [f'type "{p}"\npress enter\ndone "存好了。"\n'])
            self.assertEqual(rep.done, "存好了。")
            self.assertEqual(b.typed, [p.replace("/", "\\") if p[1:2] == ":" else p])    # Windows 的保存窗口只认反斜杠

    def test_claims_a_save_nobody_asked_for(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "作业.txt")
            _, rep = self.go("写上今天要交作业", "另存为", [f'type "{p}"\npress enter\ndone "写好了，存到桌面了。"\n'] + ['done "存到桌面了。"\n'] * 4)
            self.assertIn("没存上", rep.done)

    def test_does_not_save_a_new_page_unasked_nor_press_the_screenshot_key(self):
        b, _ = self.go("写上今天要交作业", "*今天要交作业 - Notepad", ['press ctrl+s\n', 'done "写好了。"\n'])
        self.assertEqual(b.log, [])
        b, _ = self.go("把它存到桌面，叫作业", "*今天要交作业 - Notepad", ['press ctrl+shift+s\n', 'done "没存上。"\n'])
        self.assertEqual(b.log, [])


@unittest.skipUnless(sys.platform == "win32", "Windows 输入框")
class TypedTextArrives(unittest.TestCase):
    """新版记事本来一次按键才处理一个字：打完要读回来，没到齐就推完，还是不全就照实报错。"""

    def box(self, per_push, start="", swap_at=None):
        from desktop.backends.windows import WindowsBackend
        b = WindowsBackend.__new__(WindowsBackend)
        st = SimpleNamespace(text=start, queue="", pushes=0)
        b._text_box = lambda: 2 if swap_at is not None and st.pushes >= swap_at else 1
        b._read_box = lambda box: "旧文件" if swap_at is not None and box == 1 else st.text
        b._send_text = lambda t: setattr(st, "queue", t.replace("\n", ""))

        def push(n):
            st.pushes += 1
            k = per_push
            st.text, st.queue = st.text + st.queue[:k], st.queue[k:]
        b._push_keys = push
        return b, st

    def test_pushed_until_complete(self):
        b, st = self.box(2, "前文")
        b._type_text("今天要交\n数学作业")
        self.assertEqual((st.text, st.queue), ("前文今天要交数学作业", ""))

    def test_new_page_appears_late(self):
        b, st = self.box(3, swap_at=2)
        b._type_text("今天要交数学作业")
        self.assertEqual(st.text, "今天要交数学作业")

    def test_missing_letters_are_reported(self):
        b, _ = self.box(0)
        with self.assertRaises(OSError), mock.patch("desktop.backends.windows.time.monotonic", side_effect=[i * 0.5 for i in range(40)]):
            b._type_text("今天要交数学作业")


class AppNames(unittest.TestCase):
    def index(self, *names):
        ix = apps.AppIndex(platform="win32", roots=[], which_fn=lambda n: None, reg_reader=lambda: [(n, f"C:\\{n}.exe") for n in names], uwp_reader=lambda: [])
        return ix

    def test_letters_inside_a_word_do_not_count(self):
        ix = self.index("Remote Desktop Connection", "微信开发者工具", "Visual Studio Code", "剪映专业版")
        self.assertEqual(ix.resolve("OPC").kind, "raw")
        self.assertNotIn("开发者", ix.resolve("微信").target)
        self.assertIn("Studio", ix.resolve("studio code").target)
        self.assertIn("剪映", ix.resolve("剪映").target)
        self.assertEqual(ix.resolve("蓝牙").target, "ms-settings:bluetooth")


if __name__ == "__main__":
    unittest.main()
