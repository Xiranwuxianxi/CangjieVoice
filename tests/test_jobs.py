"""电脑的日常活：静音、别睡、定时关机、算数、文件、摆窗口、逐字编辑。听懂的那一半逐句核对；动手的那一半在临时文件夹和假窗口上真做一遍。"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import os
import random
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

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

    def test_only_the_case_changes(self):
        """分大小写的盘上，a.txt 和 A.txt 是两个文件：不许盖。不分的，改得过去，也撤得回来、不多个 2。"""
        self.chosen = [self.put("下载", "ab.txt", "小写的")]
        (self.at["下载"] / "AB.txt").write_text("大写的", "utf-8")
        apart = len(list(self.at["下载"].iterdir())) == 2
        said = self.do("把这个文件改名叫AB")[1]
        if apart:
            self.assertIn("已经有", said)
            self.assertEqual({p.name: p.read_text("utf-8") for p in self.at["下载"].iterdir()}, {"ab.txt": "小写的", "AB.txt": "大写的"})
            (self.at["下载"] / "AB.txt").unlink()
            self.do("把这个文件改名叫AB")
        self.assertEqual([p.name for p in self.at["下载"].iterdir()], ["AB.txt"])
        self.do("撤销改名")
        self.assertEqual([p.name for p in self.at["下载"].iterdir()], ["ab.txt"])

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


class HalfWay(unittest.TestCase):
    """一批文件弄到一半，有一个动不了：动过的都撤得回来，撤的是这一次，不是更早那次；哪个没动、为什么，说得清。"""

    def setUp(self):
        self.real_trash = filejobs.trash
        Files.setUp(self)
        self.busy = set()      # 正被别的软件开着的
        for mod, name in ((filejobs.os, "rename"), (filejobs.shutil, "move")):
            def fake(a, b, *rest, real=getattr(mod, name), **kw):
                if Path(a).name in self.busy:
                    raise PermissionError(13, "另一个程序正在使用此文件，进程无法访问")
                return real(a, b, *rest, **kw)
            p = mock.patch.object(mod, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.chosen = [self.put("桌面", "合同.pdf", "早先的事")]      # 几分钟前：他让把合同移到文档
        self.do("把这个文件移到文档")

    put, do = Files.put, Files.do

    def tree(self, where):
        return sorted(p.relative_to(self.at[where]).as_posix() for p in self.at[where].rglob("*"))

    def test_tidy(self):
        for n in ("a.png", "b.jpg", "报表.xlsx", "说明.docx"):
            self.put("桌面", n)
        before, self.busy = self.tree("桌面"), {"报表.xlsx"}
        said = self.do("把桌面整理一下")[1]
        for words in ("挪了 3 个", "「报表.xlsx」没动", "正被别的软件用着"):
            self.assertIn(words, said)
        self.assertEqual(self.tree("桌面"), ["图片", "图片/a.png", "图片/b.jpg", "报表.xlsx", "文档", "文档/说明.docx"])
        self.assertIn("3 个都放回", self.do("撤销整理")[1])
        self.assertEqual((self.tree("桌面"), self.tree("文档")), (before, ["合同.pdf"]))

    def test_move(self):
        self.chosen = [self.put("下载", n) for n in ("甲.txt", "乙.txt", "丙.txt")]
        self.busy = {"乙.txt"}
        said = self.do("把这几个文件移到桌面")[1]
        self.assertIn("2 个移到桌面了；「乙.txt」没动，正被别的软件用着", said)
        self.do("撤销移动")
        self.assertEqual((self.tree("下载"), self.tree("桌面"), self.tree("文档")), (["丙.txt", "乙.txt", "甲.txt"], [], ["合同.pdf"]))

    def test_trash(self):
        real = filejobs.trash

        def trash(ps):
            if any(p.name in self.busy for p in ps):
                raise OSError("没删掉，可能正被别的软件用着")
            return real(ps)
        for said in ("删除这几个文件", "把下载里的图片都删掉"):
            self.chosen = [self.put("下载", n) for n in ("1.png", "2.png", "3.png")]
            self.busy = {"2.png"}
            with mock.patch.object(filejobs, "trash", trash):
                answer = self.do(said)[1]
            with self.subTest(said=said):
                self.assertIn("「2.png」没动，正被别的软件用着", answer)
                self.assertEqual(self.tree("下载"), ["2.png"])
                self.assertIn("2 个都放回", self.do("撤销删除")[1])
                self.assertEqual((self.tree("下载"), self.tree("文档")), (["1.png", "2.png", "3.png"], ["合同.pdf"]))

    def test_nothing_moved_leaves_nothing_behind(self):
        self.chosen = [self.put("下载", "报表.xlsx")]
        self.busy = {"报表.xlsx"}
        self.assertEqual(self.do("把这个文件移到桌面")[1], "「报表.xlsx」没动，正被别的软件用着。")
        self.assertIn("没动", self.do("把这个文件改名叫总结")[1])
        self.put("桌面", "报表.xlsx")
        self.do("把桌面整理一下")
        self.assertEqual(self.tree("桌面"), ["报表.xlsx"])      # 不留一个空的“表格”

    def test_undo_that_gets_stuck_can_be_said_again(self):
        self.chosen = [self.put("下载", n) for n in ("甲.txt", "乙.txt")]
        self.do("把这几个文件移到桌面")
        self.busy = {"甲.txt"}
        self.assertRegex(self.do("撤销移动")[1], "1 个放回.*「甲.txt」没动")
        self.busy = set()
        self.do("撤销移动")
        self.assertEqual((self.tree("下载"), self.tree("桌面"), self.tree("文档")), (["乙.txt", "甲.txt"], [], ["合同.pdf"]))

    def test_other_disk_never_two_copies_never_none(self):
        """挪到别的盘是先抄再删：删不掉原来的，就把抄的那份清掉；原来的已经删了一些，抄全的那份留着。"""
        away = OSError(filejobs.errno.EXDEV, "Cross-device link")
        a, to = self.put("下载", "a.txt", "内容"), self.at["桌面"]

        def half(src, dst):
            filejobs.shutil.copy2(src, dst)
            raise PermissionError(13, "in use")
        with mock.patch.object(filejobs.os, "rename", side_effect=away), mock.patch.object(filejobs.shutil, "move", half):
            with self.assertRaises(OSError):
                filejobs._shift(a, to / "a.txt")
        self.assertEqual((a.read_text("utf-8"), self.tree("桌面")), ("内容", []))
        d = self.at["下载"] / "夹"
        d.mkdir()
        for n in "12":
            (d / n).write_text(n)

        def most(src, dst):
            filejobs.shutil.copytree(src, dst)
            (Path(src) / "1").unlink()
            raise PermissionError(13, "in use")
        with mock.patch.object(filejobs.os, "rename", side_effect=away), mock.patch.object(filejobs.shutil, "move", most):
            filejobs._shift(d, to / "夹")
        self.assertEqual(self.tree("桌面"), ["夹", "夹/1", "夹/2"])

    def test_the_real_bin_of_linux(self):
        import linuxsys
        real = self.real_trash
        ps = [self.put("下载", n) for n in ("1.txt", "2.txt", "3.txt")]
        self.busy, done, stuck = {"2.txt"}, [], []
        with mock.patch.object(linuxsys, "trash_dir", lambda: self.home / "Trash"), mock.patch.object(filejobs, "MAC", False), mock.patch.object(filejobs, "trash", real):
            filejobs._bin(ps, done, stuck)
        self.assertEqual(([a.name for a, _ in done], [p.name for p, _ in stuck], self.tree("下载")), (["1.txt", "3.txt"], ["2.txt"], ["2.txt"]))
        self.assertEqual(sorted(p.name for p in (self.home / "Trash" / "info").iterdir()), ["1.txt.trashinfo", "3.txt.trashinfo"])

    def test_the_bin_of_mac(self):
        import types
        said = []

        class Manager:
            @staticmethod
            def defaultManager():
                return Manager()

            def trashItemAtURL_resultingItemURL_error_(self, url, _, __):
                said.append(Path(url).name)
                if "2" in Path(url).name:
                    return False, None, types.SimpleNamespace(localizedDescription=lambda: "未能完成操作，因为文件正在使用")
                return True, types.SimpleNamespace(path=lambda: str(self_home / Path(url).name)), None
        self_home, done, stuck = self.home, [], []
        kit = types.ModuleType("Foundation")
        kit.NSURL, kit.NSFileManager = types.SimpleNamespace(fileURLWithPath_=lambda p: p), Manager
        with mock.patch.dict(sys.modules, {"Foundation": kit}), mock.patch.object(filejobs, "MAC", True), mock.patch.object(filejobs, "trash", self.real_trash):
            filejobs._bin([self.put("下载", n) for n in ("1.txt", "2.txt", "3.txt")], done, stuck)
        self.assertEqual((said, [a.name for a, _ in done]), (["1.txt", "2.txt", "3.txt"], ["1.txt", "3.txt"]))
        self.assertIn("「2.txt」没动，正被别的软件用着", filejobs._left(stuck))


class NoBin(unittest.TestCase):
    """U 盘、网络盘没有回收站，太大的放不进：先说清找不回来，答应了才删；不吭声、换了一个、直接叫它删，都不删。"""

    def setUp(self):
        Files.setUp(self)
        from desktop.backends import winbin
        self.no_bin, self.limit, self.calls = {"U盘"}, 10 ** 9, []
        (self.home / "U盘").mkdir()
        self.at["U盘"] = self.home / "U盘"

        def remove(ps, sure=False):
            out = []
            for p in ps:
                self.calls.append((p.name, sure))
                if p.parent.name in self.no_bin and not sure:
                    out.append(winbin.KEPT)
                elif p.parent.name in self.no_bin or p.stat().st_size > self.limit:
                    p.unlink()
                    out.append(winbin.GONE)
                else:
                    p.rename(self.home / "bin" / p.name)
                    out.append(winbin.BIN)
            return out
        for mod, name, fake in ((filejobs, "WIN", True), (winbin, "takes", lambda p: p.parent.name not in self.no_bin), (winbin, "room", lambda p: self.limit), (winbin, "remove", remove)):
            p = mock.patch.object(mod, name, fake)
            p.start()
            self.addCleanup(p.stop)

    put, do = Files.put, Files.do

    def ask(self, said):
        return pc.question(pc.parse(said))

    def names(self, where="U盘"):
        return sorted(p.name for p in self.at[where].iterdir())

    def test_a_failed_undo_can_be_tried_again(self):
        """撤销时系统没回话：东西还在回收站里，别把“删过什么”忘了，再说一次还能撤。"""
        a = self.put("桌面", "合同.txt")
        self.chosen = [a]
        self.do("删除这个文件")
        import subprocess
        for e in (OSError("命令太长"), subprocess.TimeoutExpired("powershell", 20)):
            with mock.patch.object(filejobs, "_win_back", side_effect=e), self.assertRaises((OSError, subprocess.SubprocessError)):
                filejobs.undo("删除")
        with mock.patch.object(filejobs, "_win_back", side_effect=lambda ps: len(ps)) as back:
            self.assertIn("找回来了", filejobs.undo("删除"))
        self.assertEqual([[a]], [c.args[0] for c in back.call_args_list])

    def test_asks_first_and_says_it_is_for_good(self):
        a = self.put("U盘", "合同.txt")
        self.chosen = [a]
        q, said = self.do("删除这个文件")
        for words in ("没有回收站", "找不回来", "合同.txt"):
            self.assertIn(words, q)
        self.assertEqual((a.exists(), "找不回来" in said, "撤销删除" in said), (False, True, False))
        self.chosen = [self.put("U盘", f"{i}.txt") for i in range(4)]
        self.assertIn("这 4 个", self.ask("删除这几个文件"))

    def test_nothing_goes_without_a_yes(self):
        a, b = self.put("U盘", "合同.txt"), self.put("U盘", "账本.txt")
        self.chosen = [a]
        said = pc.run(pc.parse("删除这个文件"))      # 没问过
        self.assertIn("「合同.txt」没动，这里没有回收站，删了找不回来", said)
        self.assertTrue(self.ask("删除这个文件"))
        self.chosen = [b]      # 问的是合同，答应的时候选中的已经是账本
        pc.run(pc.parse("删除这个文件"))
        self.assertEqual(self.names(), ["合同.txt", "账本.txt"])
        self.chosen = [a]
        with mock.patch.object(filejobs.time, "monotonic", lambda t=time.monotonic(): t):
            self.ask("删除这个文件")
        with mock.patch.object(filejobs.time, "monotonic", lambda t=time.monotonic() + 90: t):      # 问过太久了
            pc.run(pc.parse("删除这个文件"))
        self.assertEqual(self.names(), ["合同.txt", "账本.txt"])

    def test_through_the_brain(self):
        import test_everyday
        t = test_everyday.BrainTests()
        a = self.put("U盘", "合同.txt")
        self.chosen = [a]
        b = t.brain(mock.Mock())
        b.pc = pc
        self.assertIn("找不回来", t.turn(b, "删除这个文件")["reply"])
        self.assertTrue(a.exists())
        self.assertEqual(t.turn(b, "算了")["reply"], "好，不动它。")
        self.assertTrue(a.exists())
        t.turn(b, "删除这个文件")
        self.assertIn("找不回来了", t.turn(b, "删吧")["reply"])
        self.assertFalse(a.exists())

    def test_too_big_for_the_bin(self):
        self.limit = 5
        self.chosen = [self.put("下载", "大片.mkv", "x" * 9)]
        self.assertRegex(self.ask("删除这个文件"), "太大，放不进回收站，删了找不回来")
        self.chosen = [*self.chosen, self.put("下载", "a.txt")]
        q, said = self.do("删除这几个文件")
        self.assertIn("1 个放不进回收站", q)
        self.assertEqual(said, f"1 个放进{filejobs.BIN}了，要找回来就说撤销删除；另外 1 个没进{filejobs.BIN}，找不回来了。")
        self.chosen = []
        self.put("下载", "a.png", "x" * 9)
        self.assertIn("找不回来", self.ask("把下载里的图片都删掉"))

    def test_each_fits_but_not_all_together(self):
        self.limit = 5
        self.chosen = [self.put("下载", f"{i}.txt", "x" * 3) for i in range(2)]
        self.assertEqual(self.ask("删除这几个文件"), "这 2 个加起来太大，放不进回收站，删了找不回来，要删吗？")
        filejobs._agreed = (-1e9, {})
        self.assertIn("没动，加起来太大", pc.run(pc.parse("删除这几个文件")))
        self.assertEqual((self.names("下载"), self.calls), (["0.txt", "1.txt"], []))

    def test_a_folder_too_full_to_count_is_asked_about(self):
        d = self.at["下载"] / "资料"
        d.mkdir()
        (d / "a.txt").write_text("x")
        self.chosen = [d]
        with mock.patch.object(filejobs, "_tree_size", lambda p, end: time.sleep(max(0, end - time.monotonic()) + 0.01) or 1):
            self.assertIn("可能放不进回收站，删了找不回来，要删吗", self.ask("删除这个文件"))

    def test_with_a_bin_nothing_changes(self):
        self.chosen = [self.put("下载", "a.txt")]
        self.assertEqual(self.do("删除这个文件"), ("", f"「a.txt」放进{filejobs.BIN}了，要找回来就说撤销删除。"))
        self.assertEqual(self.calls, [("a.txt", False)])


class WhichUndo(unittest.TestCase):
    """说了撤哪一种，就撤那一种最近的一次。"""
    setUp, put, do = Files.setUp, Files.put, Files.do

    def where(self, name):
        return [k for k, d in self.at.items() if (d / name).exists()]

    def both(self):
        """先移走甲，再删了乙，又改了丙的名。"""
        for name, said in (("甲.txt", "把这个文件移到桌面"), ("乙.txt", "删除这个文件"), ("丙.txt", "把这个文件改名叫丁")):
            self.chosen = [self.put("下载", name)]
            self.do(said)

    def test_the_kind_he_named(self):
        self.both()
        said = self.do("撤销移动")[1]
        self.assertEqual((self.where("甲.txt"), self.where("乙.txt"), self.where("丁.txt")), (["下载"], [], ["下载"]))
        for words in ("前面那次移动", "甲.txt", "后来的删除、改名没动"):
            self.assertIn(words, said)
        self.assertRegex(self.do("把刚才删的文件找回来")[1], "前面那次删除.*乙.txt.*后来的改名没动")
        self.assertEqual(self.where("乙.txt"), ["下载"])
        self.assertEqual(self.do("撤销改名")[1], "还原了，「丙.txt」放回原来的地方了。")      # 就是最近一件：照旧说

    def test_without_a_kind_it_is_the_last_one(self):
        self.both()
        self.do("放回去")
        self.assertEqual((self.where("丙.txt"), self.where("甲.txt"), self.where("乙.txt")), (["下载"], ["桌面"], []))

    def test_none_of_that_kind(self):
        self.chosen = [self.put("下载", "甲.txt")]
        self.do("把这个文件移到桌面")
        with self.assertRaises(filejobs.NotMine):
            self.do("撤销删除")
        self.assertEqual(self.where("甲.txt"), ["桌面"])
        self.put("桌面", "乙.png")
        filejobs._undo.clear()
        self.do("把桌面整理一下")
        self.assertNotIn("前面那次", self.do("撤销移动")[1])      # 没移动过，刚整理过：说的就是整理

    def test_gone_for_good_is_said_and_nothing_else_comes_back(self):
        self.chosen = [self.put("下载", "甲.txt")]
        self.do("删除这个文件")
        filejobs._went(filejobs.LOST, [(self.at["下载"] / "乙.txt", filejobs.GONE)])
        self.assertIn("「乙.txt」没进", self.do("撤销删除")[1])
        self.assertEqual(self.where("甲.txt"), [])
        self.do("撤销删除")
        self.assertEqual(self.where("甲.txt"), ["下载"])

    def test_stuck_keeps_its_place(self):
        self.both()
        real = filejobs._shift
        with mock.patch.object(filejobs, "_shift", side_effect=PermissionError(13, "正在使用")):
            self.assertIn("没放回去", self.do("撤销移动")[1])
        self.assertIs(filejobs._shift, real)
        self.do("撤销移动")
        self.assertEqual((self.where("甲.txt"), self.where("乙.txt")), (["下载"], []))


@unittest.skipUnless(sys.platform.startswith("win"), "真的 Windows")
class WindowsNoBin(unittest.TestCase):
    """真的没有回收站的盘（subst 出来的，跟 U 盘、网络盘一样一删就没）。"""

    def setUp(self):
        import subprocess
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        letter = next(c for c in "QRSTUVWXY" if not Path(f"{c}:/").exists())
        subprocess.run(["subst", f"{letter}:", d.name], check=True)
        self.addCleanup(subprocess.run, ["subst", f"{letter}:", "/d"])
        self.at, self.here = Path(f"{letter}:/"), Path(d.name).resolve()
        filejobs._undo.clear()

    def test_real(self):
        from desktop.backends import winbin
        a, d = self.at / "合同.txt", self.at / "夹"
        a.write_text("x")
        d.mkdir()
        (d / "里面.txt").write_text("x")
        self.assertEqual((winbin.takes(a), winbin.takes(self.here / a.name)), (False, True))
        self.assertGreater(winbin.room(self.here / a.name), 1 << 20)
        with mock.patch.object(filejobs, "front", lambda: (self.at, [a, d])):
            self.assertIn("没动，这里没有回收站", pc.run(pc.parse("删除这几个文件")))
            self.assertTrue(a.exists() and (d / "里面.txt").exists())
            self.assertIn("找不回来", pc.question(pc.parse("删除这几个文件")))
            self.assertIn("找不回来了", pc.run(pc.parse("删除这几个文件")))
        self.assertEqual(list(self.at.iterdir()), [])


@unittest.skipUnless(sys.platform.startswith("win"), "真的 Windows")
class WindowsHalfWay(unittest.TestCase):
    """真的开着一个文件、真的回收站。"""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name).resolve()
        (self.home / "去处").mkdir()
        self.ps = [self.home / f"仓颉试 {i}.txt" for i in range(4)]
        for p in self.ps:
            p.write_text(p.name, encoding="utf-8")
        filejobs._undo.clear()

    def names(self, at=None):
        return sorted(p.name for p in (at or self.home).iterdir() if p.is_file())

    def test_move(self):
        with open(self.ps[1], encoding="utf-8"), filejobs._noting("移动") as done:
            stuck = []
            filejobs._send(self.ps, self.home / "去处", False, done, stuck)
        self.assertEqual((self.names(), len(done), filejobs._left(stuck)), ([self.ps[1].name], 3, f"「{self.ps[1].name}」没动，正被别的软件用着"))
        self.assertEqual(len(self.names(self.home / "去处")), 3)      # 开着的那个没有多抄出一份
        self.assertIn("3 个都放回", filejobs.undo())
        self.assertEqual(self.names(), [p.name for p in self.ps])

    def test_trash(self):
        with open(self.ps[1], encoding="utf-8"), filejobs._noting("删除") as done:
            stuck = []
            filejobs._bin(self.ps, done, stuck)
        self.assertEqual((self.names(), len(done)), ([self.ps[1].name], 3))
        self.assertIn("正被别的软件用着", filejobs._left(stuck))
        self.assertIn("3 个", filejobs.undo())
        self.assertEqual(self.names(), [p.name for p in self.ps])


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


@unittest.skipUnless(sys.platform == "win32", "只在真的 Windows 上试")
class RealBinTests(unittest.TestCase):
    def test_hundreds_come_back(self):
        """一次删几百个再撤销：名字又长又带中文，加起来比一条命令能写的长得多。同名不同后缀的，各回各的。"""
        import tempfile
        with tempfile.TemporaryDirectory(prefix="cangjie-bin-") as d:
            ps = [Path(d).resolve() / f"季度汇总表 it's [{i}] 终稿终稿终稿终稿终稿终稿.{x}" for i in range(200) for x in ("txt", "md")]
            for p in ps:
                p.write_text(p.name, encoding="utf-8")
            done, stuck = [], []
            filejobs._bin(ps, done, stuck)
            self.assertEqual(([], 400), (stuck, len(done)))
            self.assertEqual([], os.listdir(d))
            self.assertEqual(400, filejobs._win_back(ps))
            self.assertEqual([], [p.name for p in ps if not p.exists() or p.read_text(encoding="utf-8") != p.name])

    def test_by_name_goes_to_the_real_bin_and_comes_back(self):
        """“把桌面上的会议纪要删掉”曾挪进 用户文件夹\\.local\\share\\Trash，还说进了回收站：回收站里要真有，说撤销要真回来。"""
        import tempfile
        inside = lambda at: int(pc._ps("@((New-Object -ComObject Shell.Application).Namespace(10).Items()|?{$_.ExtendedProperty('System.Recycle.DeletedFrom') -eq '" + str(at) + "'}).Count", 60.0) or 0)      # noqa: E731
        with tempfile.TemporaryDirectory(prefix="cangjie-bin-") as d, mock.patch.object(filejobs, "front", lambda: (None, [])):
            desk = Path(d).resolve()
            with mock.patch.object(filejobs, "place", lambda n: desk):
                for said, names in (("把桌面上的会议纪要删掉", ["会议纪要.docx"]), ("把桌面上的旧合同和旧发票都删掉", ["旧合同.txt", "旧发票.txt"])):
                    filejobs._undo.clear()
                    for n in names:
                        (desk / n).write_text(n, encoding="utf-8")
                    do = pc.parse(said)
                    self.assertEqual("files", do.name)
                    self.assertEqual("", pc.question(do))
                    self.assertIn("放进回收站了", pc.run(do))
                    self.assertEqual([], os.listdir(desk))
                    self.assertEqual(len(names), inside(desk))
                    self.assertIn("找回来了", pc.run(pc.parse("撤销删除")))
                    self.assertEqual(sorted(names), sorted(os.listdir(desk)))
                    self.assertEqual(names, [(desk / n).read_text(encoding="utf-8") for n in names])
                    self.assertEqual(0, inside(desk))
                    for n in names:
                        (desk / n).unlink()
        with self.assertRaises(OSError):
            filejobs.trash([])


if __name__ == "__main__":
    unittest.main()
