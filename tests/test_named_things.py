"""点名要办的事：退出、打开、弹出、点击某个软件。都是真机上让它给 CC Switch 换新版时真出过的错。
软件表、磁盘、进程全是假的，不碰真电脑。"""
from __future__ import annotations

import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import finder  # noqa: E402
import osjobs  # noqa: E402
import pc  # noqa: E402
import reword  # noqa: E402
from desktop import apps, explorer, spot, window_words  # noqa: E402
from desktop.backends import macos  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.scene import Scene, WindowInfo  # noqa: E402
from tests.test_short import Base, Brain, Page, Row, desk_runner, page_runner  # noqa: E402

NEW, OLD = "/Applications/CC Switch.app", "/Volumes/CC Switch/CC Switch.app"


class Index(apps.AppIndex):
    def refresh(self):
        self._entries = [(apps.norm_key(k), apps.ResolvedApp("app_name", n, k, True, f"/Applications/{n}.app"))
                         for k, n in (("CC Switch", "CC Switch"), ("微信", "WeChat"), ("WeChat", "WeChat"), ("Claude", "Claude"), ("Finder", "Finder"))]
        self._built_at = time.monotonic()


class Mac(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(apps, "_DEFAULT_INDEX", Index("darwin", ttl=1e9, which_fn=lambda c: None))
        p.start()
        self.addCleanup(p.stop)


class Desk(Row):
    """眼前是 Claude 的窗口；CC Switch 开着，但没有窗口，只在菜单栏里。"""

    def __init__(self, state="done", windows=("Claude",)):
        super().__init__()
        self.state, self.windows, self.asked, self.did = state, windows, [], []

    def scene(self):
        return Scene([WindowInfo(i + 1, 50 + i, n, n, foreground=i == 0) for i, n in enumerate(self.windows)])

    def foreground_info(self):
        return self.windows[0], self.windows[0]

    def window_op(self, win, op):
        self.did.append((op, win.title))
        return True

    def quit_app(self, names):
        self.asked.append(set(names))
        return self.state if "ccswitch" in names else "off"


class Quit(Mac):
    def run_it(self, said, desk, *script):
        r, p = desk_runner(desk, *script)
        return r.run(said), p

    def test_an_app_without_a_window_is_quit_by_name(self):
        for said in ("退出 CC Switch", "把 CC Switch 彻底退出", "彻底退出CC Switch"):
            for state, say in (("done", "CC Switch退出了。"), ("still", "CC Switch还没退，看看它是不是在问保存。"), ("off", "CC Switch没开着。")):
                with self.subTest(said=said, state=state):
                    b = Desk(state)
                    rep, p = self.run_it(said, b)
                    self.assertEqual((rep.done, len(b.asked), b.did, p.requests), (say, 1, [], []))

    def test_with_a_window_only_that_one_is_touched(self):
        b = Desk(windows=("Claude", "CC Switch"))
        self.run_it("把 CC Switch 彻底退出", b)
        self.assertEqual(b.did, [("quit", "CC Switch")])

    def test_what_is_not_an_app_goes_on(self):
        b = Desk()
        rep, p = self.run_it("退出登录", b)
        self.assertEqual((len(p.requests), b.did), (1, []))

    def test_leaving_a_mode_is_not_quitting_an_app(self):
        """在 Word 里说“退出预览”：装着的“预览”没开也不归它管，更不能把它退了。"""
        apps.default_index().refresh()
        apps.default_index()._entries += [(apps.norm_key(k), apps.ResolvedApp("app_name", n, k, True)) for k, n in (("预览", "Preview"), ("文本编辑", "TextEdit"), ("腾讯会议", "TencentMeeting"))]
        for said in ("退出预览", "退出编辑", "退出会议"):
            with self.subTest(said=said):
                b = Desk(windows=("报告 - Word",))
                rep, p = self.run_it(said, b, 'done "没看到。"\n')
                self.assertEqual((len(p.requests), b.asked, b.did), (1, [], []))
        b = Desk()
        self.assertEqual(self.run_it("退出腾讯会议", b)[0].done, "腾讯会议没开着。")

    def test_saying_it_is_quitting_is_not_quitting(self):
        for said, claim in (("退出 CC Switch", "好的，正在退出 CC Switch。"), ("把那个切换工具退了", "这就退出它。"), ("把 CC Switch 关掉", "关掉了。")):
            with self.subTest(claim=claim):
                b = Desk("", windows=("CC Switch",))      # 它就在眼前，正说明没退
                b.scene = lambda: None      # 读不到窗口清单，只能看着屏幕办
                r, p = desk_runner(b, f'done "{claim}"\n', f'done "{claim}"\n')
                r.max_rounds = 2
                rep = r.run(said)
                self.assertEqual(len(p.requests), 2)
                self.assertIn("没弄成", rep.done)

    def test_mac_quits_politely_and_by_the_right_name(self):
        def app(pid, name, policy=0, bid="x"):
            return SimpleNamespace(processIdentifier=lambda: pid, localizedName=lambda: name, activationPolicy=lambda: policy, bundleIdentifier=lambda: bid)
        n = SimpleNamespace(running_apps=lambda: [app(1, "访达", bid="com.apple.finder"), app(2, "CC Switch", 1, "cc"), app(3, "CC Switch Helper", 2, "h"), app(4, "Claude", bid="cl")],
                            is_self=lambda s, p: False, app_name=lambda pid, shown: shown, quit_app=mock.Mock(return_value=True))
        b = macos.MacOSBackend.__new__(macos.MacOSBackend)
        with mock.patch.object(macos, "native", return_value=n):
            self.assertEqual(b.quit_app({"ccswitch"}), "done")
            self.assertEqual(n.quit_app.call_args_list, [mock.call(2)])
            self.assertEqual((b.quit_app({"finder", "访达"}), b.quit_app({"微信"})), ("off", "off"))
            n.quit_app.return_value = False
            self.assertEqual(b.quit_app({"ccswitch"}), "still")

    @unittest.skipUnless(sys.platform == "darwin", "只在 macOS 上有")
    def test_never_forced(self):
        from desktop.backends import macnative
        app = mock.Mock()
        app.terminate.return_value = True
        with mock.patch.object(macnative, "NSRunningApplication") as R, mock.patch.object(macnative, "gone", return_value=False):
            R.runningApplicationWithProcessIdentifier_.return_value = app
            self.assertFalse(macnative.quit_app(5, 0.05))
        app.terminate.assert_called_once()
        app.forceTerminate.assert_not_called()


class Rewording(Mac):
    def test_the_verb_and_the_name_stay(self):
        for said, made in (("把 CC Switch 彻底退出", "关闭当前窗口"), ("弹出 CC Switch", "切到CC Switch"), ("双击 CC Switch", "切到CC Switch窗口"), ("点击 CC Switch", "切到CC Switch窗口"),
                           ("把微信关了", "关闭当前窗口"), ("把这个标签页关了", "关闭当前窗口"), ("打开 Claude", "打开CC Switch"), ("打开访达", "打开微信"), ("点击 CC Switch", "打开CC Switch"),
                           ("打开 CC Switch", "关闭当前窗口"), ("切到微信", "切到Claude"), ("CC Switch 不要了", "关闭当前窗口"), ("把微信弄掉", "关闭当前窗口"), ("删除作业本", "点击作业本"), ("退出 CC Switch", "返回")):
            with self.subTest(said=said, made=made):
                self.assertIsNone(reword.read("做：" + made, said))

    def test_the_same_thing_in_clear_words_is_fine(self):
        for said, made in (("打开访达", "打开Finder"), ("打开 WeChat", "打开微信"), ("点一下讨论", "点击Discuss"), ("打开普若不伦斯", "点击Problems"), ("刷题那个页面打开", "打开LeetCode"), ("关掉啊", "关闭当前窗口"), ("这个不要了", "关闭当前窗口"),
                           ("把这个标签页关了吧", "关闭当前标签页"), ("再翻一点", "往下翻"), ("改特哈布", "点击GitHub"), ("切到旁边桌面", "切到右边的桌面"), ("点那个删除", "点击删除"), ("打开一个新的页面", "新建标签页")):
            with self.subTest(said=said, made=made):
                self.assertEqual(reword.read("做：" + made, said), ("do", made))

    def test_no_waiting_for_what_it_cannot_say(self):
        for said in ("把 CC Switch 彻底退出", "弹出 CC Switch", "双击 CC Switch", "把那个切换工具关掉"):
            self.assertFalse(reword.worth(said), said)
        for said in ("打开访达", "关掉啊", "声音有点吵", "再翻一点"):
            self.assertTrue(reword.worth(said), said)

    def test_his_own_window_stays_open(self):
        """真实出过的错：说的是退出 CC Switch，关掉的是眼前的 Claude。"""
        b = Desk("")
        r, _ = desk_runner(b, 'done "没看到。"\n')
        Brain(r, "做：关闭当前窗口\n").turn("把那个 CC Switch 软件退掉")
        self.assertEqual((b.did, b.log), ([], []))


class Open(Mac):
    def opened(self, copies, said="CC Switch"):
        b = macos.MacOSBackend.__new__(macos.MacOSBackend)
        b.auto_front = False
        n = SimpleNamespace(trusted=lambda: True, copies=lambda p: copies)
        with mock.patch.object(macos, "native", return_value=n), mock.patch.object(macos.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            b._open(said)
        return run.call_args[0][0]

    def test_the_installed_copy_by_its_path(self):
        self.assertEqual(self.opened([]), ["open", NEW])
        self.assertEqual(self.opened([(7, NEW)]), ["open", NEW])
        self.assertEqual(self.opened([(7, OLD)]), ["open", OLD])      # 开着的是另一份：切到它，不再开出第二个
        self.assertEqual(self.opened([], "没装这个"), ["open", "-a", "没装这个"])

    def test_where_installed_apps_are_looked_for(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "Finder.app"
            (app / "Contents" / "Resources").mkdir(parents=True)
            (app / "Contents" / "Resources" / "InfoPlist.loctable").write_bytes(plistlib.dumps({"en": {"CFBundleName": "Finder"}, "zh_CN": {"CFBundleName": "访达"}}))
            old = Path(td) / "Notes.app" / "Contents" / "Resources" / "zh-Hans.lproj"
            old.mkdir(parents=True)
            (old / "InfoPlist.strings").write_bytes('"CFBundleDisplayName" = "备忘录";\n'.encode("utf-16"))
            ix = apps.AppIndex("darwin", roots=[Path(td)], which_fn=lambda c: None)
            self.assertEqual((ix.resolve("Finder").path, ix.resolve("备忘录").path), (str(app), str(Path(td) / "Notes.app")))
            self.assertIn(("访达", str(app)), [(k, a.path) for k, a in ix._entries])      # 不靠系统说中文名：装好的仓颉里问到的是英文
            self.assertEqual(ix.resolve("备忘录").label, "备忘录")
        self.assertFalse([r for r in apps.AppIndex("darwin")._mac_roots() if str(r).startswith("/Volumes")])

    def test_finder_by_its_chinese_name(self):
        for plat, want in (("darwin", "Finder"), ("win32", "explorer"), ("linux", "nautilus")):
            self.assertEqual(apps.candidate_names("访达", plat)[0], want)

    def offer(self, copies, said="打开 CC Switch"):
        n = SimpleNamespace(trusted=lambda: True, copies=lambda p: copies)
        with mock.patch.object(macos, "native", return_value=n), mock.patch.object(osjobs, "MAC", True), mock.patch.object(osjobs, "disks", return_value=[]):
            return pc.parse(said)

    def test_a_copy_from_the_installer_disk_is_said_and_offered(self):
        do = self.offer([(7, OLD)])
        self.assertEqual((do.name, do.value[:3], do.risky), ("swap-copy", ("CC Switch", OLD, NEW), True))
        self.assertRegex(pc.question(do), "安装盘.*换成装好的吗？")
        for copies in ([], [(7, NEW)], [(7, OLD), (8, NEW)]):
            self.assertIsNone(self.offer(copies), copies)
        self.assertIsNone(self.offer([(7, OLD)], "打开CC Switch文件夹"))

    def swap(self, quits=True, starts=True):
        now, log = [(7, OLD)], []

        def quit_app(pid, wait):
            log.append(("quit", pid))
            if quits:
                now.clear()
            return quits

        def sh(*args, **k):
            log.append(args)
            if starts:
                now.append((9, NEW))
        n = SimpleNamespace(copies=lambda p: list(now), quit_app=quit_app, bring_app=lambda *a: True)
        with mock.patch.object(macos, "native", return_value=n), mock.patch.object(osjobs, "_sh", sh):
            return osjobs.run("swap-copy", ("CC Switch", OLD, NEW, "4.0.61")), log

    def test_swapping_quits_first_and_tells_the_truth(self):
        say, log = self.swap()
        self.assertEqual((log, say), ([("quit", 7), ("/usr/bin/open", NEW)], "换好了，现在开着的是装好的CC Switch。"))
        say, log = self.swap(quits=False)      # 它在问保存：不硬来，也不另开一份
        self.assertEqual(log, [("quit", 7)])
        self.assertIn("还没退", say)
        self.assertIn("还没开起来", self.swap(starts=False)[0])

    def test_a_plain_yes_does_it(self):
        for said, swaps in (("好", 1), ("换吧", 1), ("换成装好的", 1), ("不用", 0), ("换一首歌", 0)):
            with self.subTest(said=said), mock.patch.object(osjobs, "from_installer", return_value=("CC Switch", OLD, NEW, "")), mock.patch.object(osjobs, "MAC", True):
                me = Brain(desk_runner(Desk())[0])
                me.pc = mock.Mock(parse=pc.parse, question=pc.question, run=mock.Mock(return_value="换好了。"))
                self.assertIn("换成装好的吗", me.turn("打开 CC Switch")["reply"])
                me.pc.run.assert_not_called()
                me.turn(said)
                self.assertEqual(me.pc.run.call_count, swaps)


class Folders(Mac):
    def test_known_places_have_known_addresses(self):
        for plat, at, trash in (("darwin", "/Applications", ".Trash"), ("win32", "shell:AppsFolder", "shell:RecycleBinFolder"), ("linux", "/usr/share/applications", "trash:///")):
            ix = apps.AppIndex(plat, roots=[], which_fn=lambda c: None, reg_reader=lambda: [], uwp_reader=lambda: [])
            for said in ("应用程序", "应用程序文件夹"):
                self.assertEqual((ix.resolve(said).target, ix.resolve(said).known), (at, True), (plat, said))
            for said in ("废纸篓", "回收站"):
                self.assertTrue(ix.resolve(said).target.endswith(trash) and ix.resolve(said).known, (plat, said))
        with tempfile.TemporaryDirectory() as td:
            for said, name in (("文稿", "Documents"), ("下载", "Downloads"), ("桌面", "Desktop"), ("图片", "Pictures"), ("音乐", "Music"), ("影片文件夹", "Videos"), ("个人文件夹", "")):
                self.assertEqual(explorer.resolve_folder_path(said, home=Path(td)), Path(td) / name, said)

    def test_linux_in_chinese_has_its_own_names(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "下载").mkdir()
            conf = Path(td) / "user-dirs.dirs"
            conf.write_text(f'XDG_DESKTOP_DIR="{td}/没有"\nXDG_DOWNLOAD_DIR="{td}/下载"\n', "utf-8")
            self.assertEqual(explorer._xdg_folder("Downloads", conf), Path(td) / "下载")
            self.assertIsNone(explorer._xdg_folder("Desktop", conf))

    def test_never_searches_the_disk_for_them(self):
        for said in ("打开应用程序文件夹", "打开下载", "打开桌面文件夹", "打开文稿", "打开图片文件夹", "打开影片", "打开音乐文件夹", "打开废纸篓", "打开回收站", "打开个人文件夹"):
            with self.subTest(said=said):
                b = Desk()
                r, p = desk_runner(b)
                me = Brain(r)
                me.finder = mock.Mock(side_effect=AssertionError("去翻硬盘了"))
                me._front_folder = mock.Mock(side_effect=AssertionError("去看文件夹窗口了"))
                me.turn(said)
                self.assertEqual((len(b.log), me.sent, p.requests), (1, [], []))
                self.assertIn(f'open "{said[2:]}"', b.log[0])
        self.assertFalse(explorer.opens_place("打开考研资料"))
        self.assertIsNotNone(finder.parse("打开考研资料文件夹"))


class Eject(Mac):
    TWO = ["CC Switch", "CC Switch 1", "照片备份"]

    def setUp(self):
        super().setUp()
        self.have, self.using, self.ran = list(self.TWO), {}, []

        def sh(*args, **k):
            self.ran.append(args)
            if args[0].endswith("diskutil"):
                self.have.remove(args[2].rsplit("/", 1)[1])
            return ""
        for p in (mock.patch.object(osjobs, "MAC", True), mock.patch.object(osjobs, "disks", lambda: list(self.have)), mock.patch.object(osjobs, "_sh", sh),
                  mock.patch.object(osjobs, "on_disk", lambda d: self.using.get(d, []))):
            p.start()
            self.addCleanup(p.stop)

    def test_by_name(self):
        for said, want in (("弹出照片备份", ("eject", ("照片备份",))), ("把照片备份弹出来", ("eject", ("照片备份",))), ("弹出 CC Switch 1", ("eject", ("CC Switch 1",))),
                           ("弹出 CC Switch", ("eject-which", ("CC Switch", "CC Switch 1"))), ("弹出U盘", ("eject", None)), ("弹出菜单", None)):
            self.assertEqual(osjobs.parse(said), want, said)
        self.assertEqual(osjobs.run("eject", ("照片备份",)), "照片备份弹出来了。")
        self.assertEqual(self.ran, [("/usr/sbin/diskutil", "eject", "/Volumes/照片备份")])

    def test_two_alike_are_asked_about(self):
        for answer, want in (("第二张", ("CC Switch 1",)), ("CC Switch 1", ("CC Switch 1",)), ("都弹出来", ("CC Switch", "CC Switch 1")), ("算了", None)):
            with self.subTest(answer=answer):
                me = Brain(desk_runner(Desk())[0])
                me.pc = mock.Mock(parse=pc.parse, question=pc.question, run=mock.Mock(return_value="弹出来了。"))
                self.assertIn("弹哪张", me.turn("弹出 CC Switch")["reply"])
                me.pc.run.assert_not_called()
                me.turn(answer)
                self.assertEqual([c[0][0].value for c in me.pc.run.call_args_list], [want] if want else [])

    def test_yes_is_not_which_one(self):
        """问弹哪张，他只答“好”：再问一遍，接着答的第几张还算数。"""
        me = Brain(desk_runner(Desk())[0])
        me.pc = mock.Mock(parse=pc.parse, question=pc.question, run=mock.Mock(return_value="弹出来了。"))
        me.turn("弹出 CC Switch")
        self.assertIn("弹哪张", me.turn("好")["reply"])
        me.turn("第二张")
        self.assertEqual([(c[0][0].name, c[0][0].value) for c in me.pc.run.call_args_list], [("eject", ("CC Switch 1",))])

    def test_a_disk_in_use_says_by_what(self):
        self.using = {"CC Switch": ["CC Switch"]}
        say = osjobs.run("eject", ("CC Switch",))
        self.assertIn("CC Switch正从这张盘上开着，先退出它", say)
        self.assertEqual(self.ran, [])
        say = osjobs.run("eject", ("CC Switch", "CC Switch 1"))
        self.assertTrue(say.startswith("CC Switch 1弹出来了") and "先退出它" in say, say)

    def test_which_apps_run_from_it(self):
        out = "/Volumes/CC Switch/CC Switch.app/Contents/MacOS/cc-switch\n/Volumes/CC Switch 1/别的.app/Contents/MacOS/x\n/sbin/launchd\n"
        with mock.patch.object(osjobs, "_sh", return_value=out):
            self.assertEqual(ON_DISK("CC Switch"), ["CC Switch"])
            self.assertEqual(ON_DISK("照片备份"), [])


ON_DISK = getattr(osjobs, "on_disk", None)      # Eject 里换成了假的，这里留着真的


class Click(Mac):
    def go(self, said, *words, script=()):
        s = Page(*words)
        s.process_name, s.window_title = "Finder", "应用程序"
        r, p = page_runner(s, *script)
        return r.run(said), s, p

    def test_a_latin_name_with_a_space_is_clicked(self):
        for said, verb in (("点击 CC Switch", "click"), ("点一下 CC Switch", "click"), ("双击 CC Switch", "double"), ("双击CC Switch", "double")):
            with self.subTest(said=said):
                _, s, p = self.go(said, "计算器", "CC Switch", "日历")
                self.assertEqual(([x.split()[0] for x in s.log], p.requests), ([verb], []))
                self.assertRegex(s.log[0], r"^\w+ \d+ (?:19|20)\d\b")
        self.assertEqual(spot.named_button("点击微信"), "微信")

    def test_opening_is_not_clicking(self):
        """写着两处，交给看图的：它拿“打开”顶替点击，不许。"""
        r, s, p = self.go("点击 CC Switch", "CC Switch", "日历", "CC Switch", script=('open "CC Switch"\n',))
        self.assertEqual(s.log, [])
        self.assertIn("2 处", str(p.requests[0].history))


class Words(unittest.TestCase):
    def test_how_firmly_is_not_part_of_the_name(self):
        for said in ("把 CC Switch 彻底退出", "彻底退出 CC Switch", "马上退出CC Switch"):
            self.assertEqual(window_words.parse(said), ("quit", "CC Switch"), said)


if __name__ == "__main__":
    unittest.main()
