"""电脑的日常活：静音、别睡、定时关机、算数、文件、摆窗口、逐字编辑。听懂的那一半逐句核对；动手的那一半在临时文件夹和假窗口上真做一遍。"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import random
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calc  # noqa: E402
import fast_chat  # noqa: E402
import filejobs  # noqa: E402
import osjobs  # noqa: E402
import pc  # noqa: E402
from desktop import editing, window_words  # noqa: E402
from desktop.backends import linux  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop.scene import Scene, WindowInfo  # noqa: E402


class SystemWords(unittest.TestCase):
    def test_understood(self):
        for said, want in (("静音", ("mute", True)), ("取消静音", ("mute", False)), ("别让电脑睡觉", ("awake", 0.0)), ("十分钟内别锁屏", ("awake", 600.0)), ("恢复自动睡眠", ("awake-off", None)),
                           ("关掉显示器", ("screen-off", None)), ("打开勿扰模式", ("dnd", True)), ("关掉夜览", ("night", False)), ("隐藏桌面图标", ("icons", False)), ("声音切到音箱", ("output", "音箱")),
                           ("连接我的耳机", ("link", ("耳机", True))), ("弹出U盘", ("eject", None)), ("我的IP地址是多少", ("ip", None)), ("浏览器占多少内存", ("memory-of", "浏览器")),
                           ("打开隐私设置", ("page", "隐私")), ("取消定时关机", ("later-off", None)), ("把鼠标调快一点", ("mouse-speed", 1))):
            got = pc.parse(said)
            self.assertEqual((got.name, got.value) if got else None, want, said)

    def test_clipboard(self):
        box = [""]
        with mock.patch.object(filejobs, "_clip", lambda t: box.__setitem__(0, t)), mock.patch.object(osjobs, "_clip_text", lambda: box[0]):
            said = pc.run(pc.parse("生成一个密码"))
            self.assertEqual(len(box[0]), 16)
            self.assertNotIn(box[0], said)      # 不念出来
            box[0] = "明天\n三点开会"
            self.assertEqual(pc.run(pc.parse("念一下剪贴板")), "明天 三点开会")
            pc.run(pc.parse("把剪贴板清空"))
            self.assertEqual(box[0], "")
        for said in ("复制", "我复制的是什么意思", "密码是多少", "把密码复制一下", "打开剪贴板"):
            self.assertIsNone(pc.parse(said), said)

    def test_not_ours(self):
        for said in ("怎么静音", "不要静音", "把这个视频静音", "打开设置", "打开微信", "打开键盘", "帮我写个关于睡眠的文章", "蓝牙耳机哪个好", "声音切大一点", "他说要关机", "睡眠质量怎么提高"):
            got = pc.parse(said)
            self.assertTrue(got is None or got.name in ("volume-by",), (said, got))

    def test_shutdown_later(self):
        now = time.mktime((2026, 12, 24, 22, 0, 0, 0, 0, -1))
        for said, what, sec in (("半小时后关机", "off", 1800), ("定时关机晚上十一点", "off", 3600), ("晚上十一点半关机", "off", 5400), ("一个半小时之后关机", "off", 5400), ("十分钟后锁屏", "lock", 600),
                                ("明天关机", None, 0), ("七点关机", "off", 9 * 3600)):
            self.assertEqual(osjobs._later(said, now), (what, float(sec)) if what else None, said)
        self.assertTrue(pc.parse("半小时后关机").risky)
        self.assertIn("要定吗", pc.question(pc.parse("半小时后关机")))
        fired = []
        osjobs.set_later("off", 0.02, lambda: fired.append(1))
        self.assertTrue(osjobs.drop_later())
        time.sleep(0.06)
        self.assertEqual(fired, [])      # 反悔了就真的不关

    def test_says_so_when_the_system_forbids_it(self):
        with mock.patch.object(osjobs, "open_page", return_value=True):
            self.assertRegex(osjobs._or_page(None, "勿扰", True, "勿扰"), "不让我直接开.*点一下")
        with mock.patch.object(osjobs, "open_page", return_value=False), self.assertRaises(OSError):
            osjobs._or_page(None, "勿扰", True, "勿扰")

    def test_which_speaker(self):
        names = ["MacBook Pro扬声器", "小明的AirPods Pro", "DELL U2720Q"]
        for said, i in (("耳机", 1), ("音箱", 0), ("电脑", 0), ("dell", 2), ("电视", None)):
            self.assertEqual(osjobs.pick(said, names), i, said)

    def test_every_settings_page_exists_on_all_three(self):
        for name, at in osjobs.PAGES.items():
            self.assertTrue(all(at), name)

    def test_mute_in_a_meeting_means_the_meeting(self):
        b = mock.Mock(spec=fast_chat.FastVoiceBrain)
        for front, want in ((("腾讯会议", "wemeetapp.exe"), True), (("某视频_哔哩哔哩", "chrome.exe"), True), (("草稿.txt", "notepad.exe"), False)):
            b._get_desktop_runner.return_value.backend.foreground_info.return_value = front
            self.assertIs(fast_chat.FastVoiceBrain._front_mutes(b), want, front)


class Sums(unittest.TestCase):
    NOW = time.mktime((2026, 12, 24, 10, 0, 0, 0, 0, -1))

    def test_answers(self):
        for said, want in (("三百二十五乘以十八是多少", "5850。"), ("一百的百分之十五是多少", "15。"), ("十除以三等于几", "大约 3.3333。"), ("五除以零是多少", "零不能当除数。"), ("二加三乘以四等于多少", "14。"),
                           ("五公斤是多少斤", "10 斤。"), ("三英尺是多少厘米", "91.44 厘米。"), ("二十五摄氏度是多少华氏度", "77 华氏度。"), ("三百块打八折是多少", "240。"), ("一万两千加三万五是多少", "47000。"),
                           ("离春节还有几天", "还有 44 天，2027 年 2 月 6 号，星期六。"), ("今天农历几号", "农历冬月十六。"), ("三天后是星期几", "12 月 27 号，星期日。"), ("今年还剩多少天", "今年还剩 7 天。")):
            self.assertEqual(calc.answer(said, self.NOW), want, said)

    def test_leaves_the_rest_alone(self):
        for said in ("10-3", "11/12", "这个多少钱", "一百美元是多少人民币", "三个苹果", "打开第三个", "今天天气怎么样", "明天下雨吗", "帮我算一下这个月的账"):
            self.assertIsNone(calc.answer(said, self.NOW), said)

    def test_chance_and_stopwatch(self):
        self.assertIn(calc.answer("抛个硬币", self.NOW, random.Random(1)), ("正面。", "反面。"))
        self.assertTrue(1 <= int(calc.answer("随便给我一个一到十的数", self.NOW, random.Random(1))[:-1]) <= 10)
        t = [0.0]
        w = calc.Stopwatch(lambda: t[0])
        w.handle("开始秒表")
        t[0] = 65
        self.assertEqual(w.handle("停止秒表").strip(), "1 分 5.0 秒。")


class Files(unittest.TestCase):
    """在临时的“家”里真的建、移、删、撤。"""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.at = {k: self.home / k for k in ("桌面", "下载", "文档", "图片", "视频", "音乐")}
        for p in (*self.at.values(), self.home / "bin"):
            p.mkdir()
        self.chosen: list = []
        self.opened: list = []

        def trash(ps):
            out = []
            for p in ps:
                to = filejobs.free_name(self.home / "bin" / p.name)
                p.rename(to)
                out.append((p, to))
            return out
        for name, fake in (("place", lambda n: self.at[n]), ("front", lambda: (self.at["下载"] if self.chosen else None, self.chosen)), ("show", lambda p, reveal=False: self.opened.append((p.name, reveal))), ("trash", trash)):
            p = mock.patch.object(filejobs, name, fake)
            p.start()
            self.addCleanup(p.stop)
        filejobs._undo.clear()
        for p in (mock.patch.object(filejobs, "WIN", False),):
            p.start()
            self.addCleanup(p.stop)

    def put(self, where, name, text="x", age=0):
        p = self.at[where] / name
        p.write_text(text, encoding="utf-8")
        if age:
            import os
            os.utime(p, (time.time() - age,) * 2)
        return p

    def do(self, said):
        do = pc.parse(said)
        self.assertIsNotNone(do, said)
        asked = pc.question(do) if do.risky else ""
        return asked, pc.run(do)

    def test_what_is_in_this_folder(self):
        self.chosen = [self.put("下载", "a.txt"), self.put("下载", "b.png")]
        self.assertIn("有 2 样", self.do("看看这个文件夹里有几个文件")[1])
        self.chosen = []
        with self.assertRaises(filejobs.NotMine):      # 最前面不是文件夹：交给看屏幕的
            filejobs.run("list", ("",))
        for said in ("下载几个文件", "下载有什么好处", "这个文件夹里有什么好玩的"):
            self.assertIsNone(filejobs.parse(said), said)

    def test_make_and_never_overwrite(self):
        self.assertIn("「考研资料」", self.do("在桌面建个文件夹叫考研资料")[1])
        self.assertIn("「考研资料 2」", self.do("在桌面建个文件夹叫考研资料")[1])
        self.put("下载", "a.txt", "new")
        self.put("桌面", "a.txt", "old")
        self.chosen = [self.at["下载"] / "a.txt"]
        self.do("把这个文件移到桌面")
        self.assertEqual((self.at["桌面"] / "a.txt").read_text(), "old")
        self.assertEqual((self.at["桌面"] / "a 2.txt").read_text(), "new")
        self.assertIn("放回原来", self.do("撤销移动")[1])
        self.assertTrue((self.at["下载"] / "a.txt").exists())

    def test_delete_goes_to_the_bin_and_comes_back(self):
        self.chosen = [self.put("下载", "合同.docx", "重要")]
        asked, said = self.do("删除这个文件")
        self.assertEqual(asked, "")
        self.assertIn("撤销删除", said)
        self.assertFalse(self.chosen[0].exists())
        self.assertIn("找回来", self.do("撤销删除")[1])
        self.assertEqual((self.at["下载"] / "合同.docx").read_text("utf-8"), "重要")

    def test_many_at_once_asks_first(self):
        for i in range(4):
            self.put("桌面", f"截屏 {i}.png")
        self.put("桌面", "作业.docx")
        asked, said = self.do("把桌面上的截图都删掉")
        self.assertRegex(asked, "4 个截图.*吗")
        self.assertEqual([p.name for p in self.at["桌面"].iterdir()], ["作业.docx"])
        self.do("撤销删除")
        self.assertEqual(len(list(self.at["桌面"].iterdir())), 5)

    def test_tidy_can_be_undone(self):
        for n in ("a.png", "b.jpg", "论文.docx", "课件.pptx", "x.zip", "怪.xyz"):
            self.put("桌面", n)
        (self.at["桌面"] / "工作").mkdir()
        before = sorted(p.name for p in self.at["桌面"].iterdir())
        asked, said = self.do("把桌面整理一下")
        self.assertRegex(asked, "6 个文件.*要整理吗")
        self.assertTrue((self.at["桌面"] / "图片" / "a.png").exists())
        self.assertTrue((self.at["桌面"] / "工作").is_dir())
        self.do("撤销整理")
        self.assertEqual(sorted(p.name for p in self.at["桌面"].iterdir()), before)

    def test_newest_download_and_screenshot(self):
        self.put("下载", "旧.pdf", age=9999)
        with mock.patch.object(filejobs, "_when", lambda p: p.stat().st_mtime), mock.patch.object(filejobs, "shots_folders", lambda: [self.at["桌面"]]):
            self.put("下载", "新.pdf")
            self.put("桌面", "截屏2026-12-24.png")
            self.assertIn("「新.pdf」", self.do("打开刚下载的那个")[1])
            self.assertIn("「截屏2026-12-24.png」", self.do("打开刚才的截图")[1])
            self.do("把刚下载的文件移到桌面")
        self.assertTrue((self.at["桌面"] / "新.pdf").exists())

    def test_an_installer_is_shown_not_run(self):
        self.put("下载", "setup.exe")
        self.assertIn("安装程序", self.do("打开最近下载的文件")[1])
        self.assertEqual(self.opened, [("setup.exe", True)])

    def test_rename_keeps_the_extension(self):
        self.chosen = [self.put("下载", "1.docx")]
        self.assertIn("「总结.docx」", self.do("把这个文件改名叫总结")[1])
        self.put("下载", "2.docx")
        self.chosen = [self.at["下载"] / "2.docx"]
        self.assertIn("已经有", self.do("把这个文件改名叫总结")[1])

    def test_zip_there_and_back(self):
        self.chosen = [self.put("下载", "报告.txt", "内容")]
        self.do("压缩这个文件")
        z = self.at["下载"] / "报告.zip"
        self.assertTrue(z.exists())
        self.chosen = [z]
        self.do("解压这个文件")
        self.assertEqual((self.at["下载"] / "报告" / "报告.txt").read_text("utf-8"), "内容")

    def test_a_bad_zip_stays_inside(self):
        z = self.at["下载"] / "坏.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("../../跑出去.txt", "x")
        self.chosen = [z]
        self.do("解压这个文件")
        self.assertFalse((self.home.parent / "跑出去.txt").exists() or (self.home / "跑出去.txt").exists())

    def test_nothing_selected_is_left_to_the_eyes(self):
        for said in ("删除这个文件", "这个文件多大", "把这个文件移到桌面"):
            with self.assertRaises(filejobs.NotMine):
                self.do(said)
        with self.assertRaises(filejobs.NotMine):
            self.do("撤销删除")

    def test_looks(self):
        self.put("下载", "a.pdf", "same")
        self.put("下载", "b.pdf", "same")
        self.put("下载", "c.png", "other")
        self.assertRegex(self.do("看看下载里都有什么")[1], "3 样：文档 2 个，图片 1 个")
        self.assertRegex(self.do("有没有重复的文件")[1], "1 组.*多出来 1 个")

    def test_talk_is_not_a_job(self):
        for said in ("别删这个文件", "怎么新建文件夹", "把这个删掉那个留下", "删除这一行", "把桌面上那个红色的图标点开", "这个文件是谁发的", "整理一下思路", "打开下载", "这几个人多大"):
            self.assertIsNone(filejobs.parse(said), said)


class Guide(unittest.TestCase):
    def test_every_new_example_in_the_guide_is_understood(self):
        s = (Path(__file__).resolve().parents[1] / "docs" / "EVERYDAY.zh-CN.md").read_text("utf-8")
        parts = [s[s.index("## 算数、换算"):s.index("## 提醒和闹钟")], *(ln for ln in s.splitlines() if ln.startswith("| ") and any(w in ln for w in ("半小时后关机", "取消静音", "别让电脑睡觉", "关掉显示器", "打开勿扰", "声音切到音箱", "打开声音设置"))),
                 *(ln for ln in s.splitlines() if ln.startswith("| ") and "把窗口居中" in ln or "左右分屏”“" in ln or "退出微信”" in ln and ln[0] == "|")]
        import re
        said = [q for p in parts for q in re.findall("“([^”]+)”", p)]
        self.assertGreater(len(said), 60)
        for q in said:
            self.assertTrue(pc.parse(q) or calc.answer(q) or calc.Stopwatch().handle(q) or editing.match(q, True) or window_words.parse(q) or window_words.pair(q) or window_words.only_here(q) or window_words.back_again(q), q)


class Editing(unittest.TestCase):
    def test_keys(self):
        for said, mac, want in (("删三个字", True, ["press backspace"] * 3), ("删除这一行", False, ["press end", "press shift+home", "press backspace"]), ("光标往左移两个字", True, ["press left"] * 2),
                                ("加个逗号", True, ['type "，"']), ("加个书名号", True, ['type "《》"', "press left"]), ("按两下退格", True, ["press backspace"] * 2), ("撤销两次", False, ["press ctrl+z"] * 2),
                                ("按Command加C", True, ["press cmd+c"]), ("右键", True, ["click right"]), ("往下滚三下", True, ["scroll down 15"]), ("全部选中然后复制", False, ["press ctrl+a", "press ctrl+c"])):
            got = editing.match(said, mac)
            self.assertEqual(got and got[1], want, said)
        now = time.mktime((2026, 12, 24, 9, 5, 0, 0, 0, -1))
        self.assertEqual(editing.match("插入今天的日期", True, now)[1], ['type "2026年12月24日"'])
        self.assertEqual(editing.match("输入现在的时间", True, now)[1], ['type "09:05"'])

    def test_every_line_is_a_real_command(self):
        for said in ("右键", "删两个字", "加个引号", "往下滚两屏", "光标移到最后", "空两行", "连点三下"):
            for line in editing.match(said, True)[1]:
                self.assertEqual(LineParser(1000, 1000).parse_line(line).verb, line.split()[0])

    def test_never_in_a_spreadsheet_or_a_folder(self):
        for said in ("删除这一行", "删三个字", "退格", "选中这一行", "空两行"):
            self.assertIsNone(editing.match(said, True, text_here=False), said)

    def test_not_these(self):
        for said in ("删掉这个文件", "删掉那三个字以外的", "右键菜单里点删除", "按住不放", "点第三个", "往下看", "三个字", "加个好友", "空调", "删掉上一句", "撤销", "按我说的做", "点一下那里"):
            self.assertIsNone(editing.match(said, True), said)


class Screen(FakeBackend):
    def __init__(self, *wins, **kw):
        super().__init__(1400, 900, platform=Platform.MACOS, process_name="Safari", window_title="x", elements=[], **kw)
        self.wins, self.ops = wins, []

    def scene(self):
        return Scene([WindowInfo(i + 1, 100 + i, t, p, False, i == 0) for i, (t, p) in enumerate(self.wins)])

    def window_op(self, win, op):
        self.ops.append((op, win.process))
        return True


class Windows(unittest.TestCase):
    def run_it(self, said, *wins):
        s = Screen(*wins)
        r = DesktopRunner(s, planner=FakePlanner(['done "MODEL"\n']), mode="drive", input_guard_ms=0, max_rounds=1, confirm=lambda *_: True)
        with contextlib.redirect_stdout(io.StringIO()):
            rep = r.run(said)
        return s.ops, rep.done

    def test_moves(self):
        two = (("草稿", "TextEdit"), ("微信", "WeChat"))
        for said, want in (("把窗口居中", [("center", "TextEdit")]), ("窗口挪到左上角", [("topleft", "TextEdit")]), ("窗口调大一点", [("bigger", "TextEdit")]), ("退出微信", [("quit", "WeChat")]),
                           ("把微信放到右边", [("right", "WeChat")]), ("把其他窗口都收起来", [("minimize", "WeChat")]), ("左右分屏", [("right", "WeChat"), ("left", "TextEdit")]),
                           ("把微信放左边文本编辑放右边", [("right", "TextEdit"), ("left", "WeChat")]), ("窗口全屏", [("fullscreen", "TextEdit")])):
            self.assertEqual(self.run_it(said, *two)[0], want, said)

    def test_a_name_in_another_language(self):
        self.assertEqual(self.run_it("把计算器关掉", ("Calculator", "win32calc.exe"))[0], [("close", "win32calc.exe")])

    def test_mac_never_trusts_the_stale_table(self):
        """NSWorkspace 的软件表和最前面的软件，在没有事件循环的进程里不会更新：真机上切到访达说“压缩这个文件”它没认出来。"""
        root = Path(__file__).resolve().parent.parent
        for p in [*root.glob("*.py"), *(root / "desktop").rglob("*.py")]:
            code = p.read_text(encoding="utf-8")
            for word in ("frontmostApplication()", ".runningApplications()"):
                self.assertNotIn(word, code, p.name)

    def test_put_them_all_back(self):
        s = Screen(("记事本", "TextEdit"), ("微信", "WeChat"), ("访达", "Finder"))
        r = DesktopRunner(s, planner=FakePlanner(['done "MODEL"\n'] * 3), mode="drive", input_guard_ms=0, max_rounds=1, confirm=lambda *_: True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("都放回来", r.run("把其他窗口都收起来").done)
            hid = [w for op, w in s.ops if op == "minimize"]
            was = s.scene
            s.scene = lambda: Scene([WindowInfo(w.id, w.hwnd, w.title, w.process, w.process in hid, w.foreground) for w in was().windows])
            s.ops.clear()
            self.assertEqual(r.run("都放回来").done, "2 个窗口都放回来了。")
        self.assertEqual(s.ops, [("go", "Finder"), ("go", "WeChat"), ("go", "TextEdit")])      # 眼前这个还在最前面
        for said in ("放回来", "把文件放回来", "窗口"):
            self.assertFalse(window_words.back_again(said), said)

    def test_a_window_that_cannot_change_size(self):
        with mock.patch.object(Screen, "window_op", lambda s, w, op: False):
            self.assertIn("大小是定死的", self.run_it("窗口调大一点", ("计算器", "Calculator"))[1])

    def test_not_a_window(self):
        for said in ("退出登录", "把图片居中", "字调大一点", "全屏", "居中", "退出", "把这两个文件并排"):
            self.assertEqual(self.run_it(said, ("草稿", "TextEdit"))[0], [], said)

    def test_where_it_goes(self):
        area, now = (0, 25, 1400, 875), (100, 100, 800, 600)
        self.assertEqual(window_words.box("topright", area, now), (700, 25, 700, 437.5))
        self.assertEqual(window_words.box("center", area, now), (300, 162.5, 800, 600))
        for op in ("bigger", "smaller", "screen"):
            x, y, w, h = window_words.box(op, area, now)
            self.assertTrue(x >= 0 and y >= 25 and x + w <= 1400 and y + h <= 900, op)
        self.assertIsNone(window_words.box("go", area, now))

    def test_says_done_only_when_it_really_is(self):
        """真机出过的错：窗口挪了，大小一点没变，却说大了一点。"""
        old, want = (100, 100, 600, 400), (40, 60, 720, 480)
        self.assertFalse(window_words.landed("bigger", want, old, (40, 60, 600, 400)))
        self.assertTrue(window_words.landed("bigger", want, old, (40, 60, 720, 480)))
        self.assertTrue(window_words.landed("bigger", want, old, (40, 60, 660, 480)))      # 到它的上限了
        self.assertTrue(window_words.landed("right", (700, 25, 700, 875), old, (700, 25, 230, 400)))      # 计算器这种大小定死的
        self.assertFalse(window_words.landed("right", (700, 25, 700, 875), old, old))
        self.assertFalse(window_words.landed("center", want, old, None))

    def test_linux_list(self):
        raw = ("0x01e00003 -1 desktop.Desktop        box Desktop\n0x02600007  0 gedit.Gedit           box 草稿.txt - gedit\n0x03000002  1 gnome-calculator.Gnome-calculator  box Calculator\n")
        self.assertEqual(linux.parse_wmctrl(raw), [(0x2600007, "Gedit", "草稿.txt - gedit"), (0x3000002, "Gnome-calculator", "Calculator")])


if __name__ == "__main__":
    unittest.main()
