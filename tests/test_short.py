"""说得很短也要听懂：切桌面、光念一个名字、本机听不懂时请模型翻成一句明白话。假屏幕、假按键，不联网。"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import attention  # noqa: E402
import fast_chat  # noqa: E402
import pc  # noqa: E402
import reword  # noqa: E402
import server  # noqa: E402
from desktop import apps, desks, ocr, phonetic, spot  # noqa: E402
from desktop.backends import linux, windows  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop import runner as runner_mod  # noqa: E402
from desktop.deepseek import FakePlanner, PlannerError  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ElementTable, Platform, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop.scene import Scene, TabInfo, WindowInfo  # noqa: E402
from tests.test_page import Screen  # noqa: E402

KEYS = {Platform.MACOS: "ctrl+", Platform.WINDOWS: "win+ctrl+", Platform.LINUX: "ctrl+alt+"}
FULL = [True, False, True, True]      # 第二格是全屏软件自己占的，不算“第几个桌面”


class Index(apps.AppIndex):
    """假装只装了这两个软件：真电脑上装了什么都不影响考试。"""

    def refresh(self):
        self._entries = [(apps.norm_key(k), apps.ResolvedApp("app_name", n, n, True)) for k, n in (("微信", "微信"), ("wechat", "微信"), ("印象笔记", "印象笔记"))]
        self._built_at = time.monotonic()

    def _load_windows_uwp(self):
        self._uwp_loaded = True


def quick(ok, timeout):
    """按完马上就看：假电脑不用等动画。"""
    return bool(ok())


class Base(unittest.TestCase):
    def setUp(self):
        index = Index("darwin", ttl=1e9, which_fn=lambda c: None)
        for p in (mock.patch.object(apps, "_DEFAULT_INDEX", index), mock.patch.object(DesktopRunner, "_until", staticmethod(quick))):
            p.start()
            self.addCleanup(p.stop)


class Row(FakeBackend):
    """一排桌面。moves：系统还肯理几次快捷键；shut：权限没开时要说的话。"""

    def __init__(self, plat=Platform.MACOS, at=0, row=FULL, moves=99, shut="", counts=True):
        self.at, self.row, self.moves, self.shut, self.counts = at, list(row), moves, shut, counts
        super().__init__(platform=plat, elements=[])

    def desks(self):
        return (self.at, list(self.row)) if self.counts else None

    def shut_out(self):
        return self.shut

    @property
    def keys(self):
        return [x.split("press ", 1)[1] for x in self.log if "press " in x]

    def _apply(self, cmd, mode):
        way = cmd.keys[-1] if cmd.verb == "press" else ""
        if way in ("left", "right") and self.moves > 0:
            self.moves -= 1
            self.at = min(max(self.at + (1 if way == "right" else -1), 0), len(self.row) - 1)
        return super()._apply(cmd, mode)


def desk_runner(b, *script):
    p = FakePlanner(list(script) or ['done "MODEL"\n'])
    return DesktopRunner(b, planner=p, mode="drive", input_guard_ms=0, max_rounds=1, text_first="off", cursor=False, confirm=lambda *_: True), p


class Desks(Base):
    def test_counts_and_checks(self):
        for plat, head in KEYS.items():
            for said, at, want, end in (("滑到左边的桌面", 3, ["left"], 2), ("切到右边那个桌面", 2, ["right"], 3), ("第二个桌面", 0, ["right"] * 2, 2),
                                        ("第一个桌面", 3, ["left"] * 3, 0), ("最后一个桌面", 0, ["right"] * 3, 3), ("往右两个桌面", 0, ["right"] * 2, 2)):
                with self.subTest(plat=plat.value, said=said):
                    b = Row(plat, at)
                    r, p = desk_runner(b)
                    rep = r.run(said)
                    self.assertEqual((b.keys, b.at, p.requests, rep.errors), ([head + k for k in want], end, [], []))
                    self.assertRegex(rep.done, "^到")

    def test_goes_on_and_comes_back(self):
        for plat, head in KEYS.items():
            with self.subTest(plat=plat.value):
                b = Row(plat, 3, [True] * 4)
                r, p = desk_runner(b)
                for said, at in (("滑到左边的桌面", 2), ("再往左", 1), ("切回来", 2)):
                    self.assertRegex(r.run(said).done, "^到", said)
                    self.assertEqual(b.at, at, said)
                self.assertEqual((b.keys, p.requests), ([head + "left", head + "left", head + "right"], []))

    def test_back_is_where_he_was(self):
        """一下跨了三个，“切回来”说的是刚才那个，不是隔壁那个。"""
        b = Row(at=0, row=[True] * 4)
        r, _ = desk_runner(b)
        r.run("第四个桌面")
        r.run("切回来")
        self.assertEqual(b.at, 0)

    def test_nothing_to_go_back_to(self):
        """真实出过的错：左边没有桌面了，什么都没动；接着说“切回来”，被模型翻成切到右边，跑到别处去了。"""
        for plat in KEYS:
            for tried in ((), ("滑到左边的桌面",), ("第一个桌面",)):
                for said in ("切回来", "切回去", "回到刚才那个桌面"):
                    with self.subTest(plat=plat.value, tried=tried, said=said):
                        b = Row(plat, 0)
                        r, p = desk_runner(b)
                        me = Brain(r, "做：切到右边的桌面\n")
                        for x in tried:
                            me.turn(x)
                        self.assertIn("没换过桌面", me.turn(said)["reply"])
                        self.assertEqual((b.keys, b.at, p.requests), ([], 0, []))

    def test_going_back_survives_what_comes_between(self):
        """真切过就回得去：中间碰了一次头、说了句别的，都还记得从哪来。"""
        for between, back in ((("再往左",), "切回来"), (("往下翻",), "回到刚才那个桌面"), (("往下翻",), "切回去")):
            with self.subTest(between=between, back=back):
                b = Row(at=2, row=[True] * 3)
                me = Brain(desk_runner(b)[0], "做：切到右边的桌面\n")
                for said in ("第一个桌面", *between, back):
                    me.turn(said)
                self.assertEqual(b.at, 2)
        for said in ("退回去", "换回来", "回去"):      # 说的是网页、是改字，不抢
            self.assertFalse(desks.goes_back(said), said)

    def test_at_the_edge_it_says_so(self):
        for plat in KEYS:
            for said, at in (("滑到左边的桌面", 0), ("滑到右边的桌面", 3)):
                with self.subTest(plat=plat.value, said=said):
                    b = Row(plat, at)
                    rep = desk_runner(b)[0].run(said)
                    self.assertEqual((b.keys, b.at), ([], at))
                    self.assertIn("没有桌面了", rep.done)
            with self.subTest(plat=plat.value, said="系统不理"):
                b = Row(plat, 2, moves=0)
                rep = desk_runner(b)[0].run("滑到左边的桌面")
                self.assertEqual(len(b.keys), 1)      # 不理就停，不一遍遍按
                self.assertNotRegex(rep.done, "^到")
                self.assertIn("没", rep.done)

    def test_too_few_and_already_there(self):
        for said, at, row, has in (("第五个桌面", 0, FULL, "3 个桌面"), ("第二个桌面", 2, FULL, "已经在"), ("换个桌面", 0, [True], "只有一个")):
            b = Row(at=at, row=row)
            rep = desk_runner(b)[0].run(said)
            self.assertEqual(b.keys, [], said)
            self.assertIn(has, rep.done, said)

    def test_half_way_is_not_there(self):
        """要去第三个，只挪动了一格：不能说到了。"""
        b = Row(at=0, row=[True] * 3, moves=1)
        rep = desk_runner(b)[0].run("第三个桌面")
        self.assertEqual(b.at, 1)
        self.assertNotRegex(rep.done, "^到")

    def test_shortcut_turned_off_is_explained(self):
        b = Row(at=2, moves=0)
        b.desks_off = lambda: "切换桌面的快捷键关着。"
        self.assertEqual(desk_runner(b)[0].run("滑到左边的桌面").done, "切换桌面的快捷键关着。")

    def test_when_it_cannot_count_it_presses_once(self):
        for plat, head in KEYS.items():
            b = Row(plat, 2, counts=False)
            desk_runner(b)[0].run("滑到左边的桌面")
            self.assertEqual(b.keys, [head + "left"])

    def test_straight_there_when_it_can(self):
        """能点名去就不一个个按；说去了其实没去，照旧按键，到了才说到。"""
        for honest in (True, False):
            with self.subTest(honest=honest):
                b = Row(Platform.LINUX, 0, [True] * 4)

                def jump(i):
                    b.at = i if honest else b.at
                    return True
                b.desk_to = jump
                rep = desk_runner(b)[0].run("第三个桌面")
                self.assertEqual((b.at, b.keys), (2, [] if honest else ["ctrl+alt+right"] * 2))
                self.assertRegex(rep.done, "^到")

    def test_no_key_for_seeing_everything(self):
        """Linux 上那个键是换软件：不按，直说。"""
        b = Row(Platform.LINUX, 1)
        b.can_overview = lambda: False
        r, p = desk_runner(b)
        rep = r.run("三指往上滑")
        self.assertEqual((b.log, p.requests), ([], []))
        self.assertIn("没有", rep.done)

    def test_fingers_push_the_picture(self):
        """手指往左划，来的是右边那个。"""
        for said, want in (("三指左滑", ("right", 1)), ("四指往右滑", ("left", 1)), ("三个手指往上滑", ("overview", 0))):
            self.assertEqual(desks.parse(said), want, said)

    def test_a_tablecloth_is_not_a_desktop(self):
        for said in ("换张桌布", "换个桌布", "换个空间", "切到桌面"):
            for lately in (False, True):
                self.assertIsNone(desks.parse(said, lately), (said, lately))

    def test_to_the_desktop_means_show_it(self):
        for plat in KEYS:
            pressed = []
            for said in ("显示桌面", "切到桌面"):
                b = Row(plat, 1)
                r, p = desk_runner(b)
                r.run(said)
                pressed.append((b.log, b.at, len(p.requests)))
            self.assertEqual(pressed[1], pressed[0], plat.value)
            self.assertEqual(pressed[0][1:], (1, 0), plat.value)

    def test_not_about_switching(self):
        for said in ("桌面上的文件", "回到桌面", "显示桌面", "桌面壁纸怎么换", "打开桌面上的简历", "别切桌面", "新建一个桌面", "把桌面上的图标排整齐", "往左一点", "第二个视频"):
            for lately in (False, True):
                self.assertIsNone(desks.parse(said, lately), (said, lately))
        for said in ("再往左", "切回来", "再来一个"):      # 没切过桌面时，说的不是桌面
            self.assertIsNone(desks.parse(said), said)


def written(text, x, y, h=20):
    """屏幕上的一行字：汉字方方的，字母窄一半，空格更窄。"""
    out = []
    for c in text:
        w = h if ord(c) > 255 else h // 4 if c == " " else h // 2
        out.append((c, (x, y, x + w - 1, y + h)))
        x += w
    return ocr.Line(out)


class Counting(unittest.TestCase):
    """Windows 从注册表数桌面，Linux 听 wmctrl 说：假注册表、假输出，哪台电脑上都能考。"""
    HOME = r"software\microsoft\windows\currentversion\explorer"
    A, B, C = (bytes([n]) * 16 for n in (1, 2, 3))

    def registry(self, ids=None, now=None, session=None, there=True):
        """there：注册表里有没有这一项。now 是 Windows 11 记的地方，session 是 Windows 10 记的地方（每次登录各记各的）。"""
        keys = {self.HOME + r"\virtualdesktops": {"virtualdesktopids": ids, "currentvirtualdesktop": now}} if there else {}
        if session is not None:
            keys.update({self.HOME + r"\sessioninfo": {}, self.HOME + r"\sessioninfo\1": {}, self.HOME + r"\sessioninfo\1\virtualdesktops": {"currentvirtualdesktop": session}})

        class Key(str):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            Close = lambda self: None      # noqa: E731

        def open_key(root, path="", *a, **k):
            full = "\\".join(x for x in (root if isinstance(root, Key) else "", str(path).lower().strip("\\")) if x)
            if full not in keys:
                raise FileNotFoundError(full)
            return Key(full)

        def value(key, name):
            got = keys[key].get(name.lower())
            if got is None:
                raise FileNotFoundError(name)
            return got, 3

        def child(key, i):
            subs = sorted({k[len(key) + 1:].split("\\")[0] for k in keys if k.startswith(key + "\\")})
            if i >= len(subs):
                raise OSError("没有了")
            return subs[i]
        reg = SimpleNamespace(HKEY_CURRENT_USER=1, KEY_READ=1, REG_BINARY=3, OpenKey=open_key, OpenKeyEx=open_key, QueryValueEx=value, EnumKey=child, CloseKey=lambda k: None,
                              QueryInfoKey=lambda k: (len({x[len(k) + 1:].split("\\")[0] for x in keys if x.startswith(k + "\\")}), len(keys[k]), 0))
        b = windows.WindowsBackend.__new__(windows.WindowsBackend)

        def session_of(pid, out):
            getattr(out, "_obj", out).value = 1
            return 1
        kernel = SimpleNamespace(ProcessIdToSessionId=session_of, GetCurrentProcessId=lambda: 7, WTSGetActiveConsoleSessionId=lambda: 1)
        with mock.patch.dict(sys.modules, winreg=reg), mock.patch.object(windows.WindowsBackend, "w", SimpleNamespace(kernel32=kernel, user32=mock.Mock())):
            return b.desks()

    def test_windows(self):
        A, B, C = self.A, self.B, self.C
        self.assertEqual(self.registry(A + B + C, B), (1, [True] * 3))
        self.assertEqual(self.registry(A, A), (0, [True]))
        self.assertEqual(self.registry(A + B + C, None, session=C), (2, [True] * 3))      # Windows 10

    def test_windows_with_something_missing(self):
        A, B, C = self.A, self.B, self.C
        for ids, now in ((A + B, None), (A + B, C), (A + B, b"")):      # 不知道在哪个：别瞎猜
            self.assertIsNone(self.registry(ids, now), (ids, now))
        for ids, now in ((None, None), (b"", b""), (A, None)):      # 从没开过第二个：有这一项，里面没有名单
            self.assertEqual(self.registry(ids, now), (0, [True]), (ids, now))
        self.assertIsNone(self.registry(there=False))      # 连这一项都没有：数不出来

    def wmctrl(self, out, session="x11"):
        b = linux.LinuxBackend(session=session)
        run = mock.Mock(side_effect=out) if isinstance(out, Exception) else mock.Mock(return_value=out)
        with mock.patch.object(linux, "which", lambda c: "/usr/bin/" + c), mock.patch.object(b, "_wm", run):
            return b.desks()

    def test_linux(self):
        row = "{}  {} DG: 1920x1080  VP: 0,0  WA: 0,27 1920x1053  工作区 {}\n".format
        self.assertEqual(self.wmctrl(row(0, "-", 1) + row(1, "-", 2) + row(2, "*", 3)), (2, [True] * 3))
        self.assertEqual(self.wmctrl(row(0, "*", 1)), (0, [True]))
        for bad in ("", "\n", row(0, "-", 1) + row(1, "-", 2), "Cannot get number of desktops properties.\n", OSError("退出码 1")):
            self.assertIsNone(self.wmctrl(bad), bad)
        self.assertIsNone(self.wmctrl(row(0, "*", 1), session="wayland"))

    def test_linux_goes_straight_there(self):
        """wmctrl 点名去第几个：真到了才算到。"""
        for works, to, want in ((True, 2, True), (False, 2, False), (OSError("退出码 1"), 2, False), (True, 3, False), (True, -1, False)):
            with self.subTest(works=works, to=to):
                b, at, asked = linux.LinuxBackend(session="x11"), [0], []

                def wm(*args):
                    if args[0] == "-s":
                        asked.append(args[1])
                        if isinstance(works, Exception):
                            raise works
                        at[0] = int(args[1]) if works else at[0]
                        return ""
                    return "".join(f"{i}  {'*' if i == at[0] else '-'} DG: 1920x1080\n" for i in range(3))
                with mock.patch.object(linux, "which", lambda c: "/usr/bin/" + c), mock.patch.object(b, "_wm", wm), mock.patch.object(linux.time, "sleep", lambda s: None):
                    self.assertIs(b.desk_to(to), want)
                self.assertEqual(asked, ["2"] if to == 2 else [])      # 没有的那个，问都不用问
        self.assertFalse(linux.LinuxBackend(session="x11").can_overview())


TITLES = ["线性代数讲义 - 力扣", "周周练 - 语雀", "雅思作文 - 语雀"]


class Page(Screen):
    """眼前是网页，后面还开着别的窗口和标签页。words：屏幕上写着的字，同一个可以写好几处。"""

    def __init__(self, *words, windows=("季度预算.xlsx - Excel",), tabs=TITLES, shut=""):
        super().__init__([written(w, 60, 100 + 90 * i) for i, w in enumerate(words)], opens=False)
        self.others, self.names, self.shut, self.went = windows, tabs, shut, []

    def scene(self):
        return Scene([WindowInfo(1, 11, self.window_title, self.process_name, foreground=True)] + [WindowInfo(i + 2, 20 + i, w, "x.exe") for i, w in enumerate(self.others)],
                     [TabInfo(i + 1, 11, n, i, i == 0, "W1") for i, n in enumerate(self.names)])

    def switch_tab(self, tab):
        self.went.append(tab.name)
        return True

    def window_op(self, win, op):
        self.went.append(f"{op} {win.title}")
        return True

    def _apply(self, cmd, mode):
        if cmd.verb in ("click", "double"):
            self._pixels = 255 - self._pixels      # 点了就换一页
        return super()._apply(cmd, mode)

    def shut_out(self):
        return self.shut


def page_runner(s, *script):
    r, p = desk_runner(s, *script)
    r.aimer.reader = s
    r.page_wait_s = r.look_wait_s = 0.05
    return r, p


HEAVY = ("删除", "发送", "确认", "退出登录", "立即购买", "注销账号", "提交", "付款", "Delete", "Sign out")


class Names(Base):
    def test_just_the_name_is_enough(self):
        for said, words, logged, went in (("观看历史", ("首页", "观看历史", "稍后再看"), "click", []), ("稍后再看那个", ("首页", "观看历史", "稍后再看"), "click", []),
                                          ("周周练", ("首页",), "", ["周周练 - 语雀"]), ("季度预算", ("首页",), "", ["go 季度预算.xlsx - Excel"]), ("微信", ("首页",), "open", [])):
            with self.subTest(said=said):
                s = Page(*words)
                r, p = page_runner(s)
                r.run(said)
                self.assertEqual(([x.split()[0] for x in s.log], s.went, p.requests), ([logged] if logged else [], went, []))
        s = Page("首页", "观看历史", "稍后再看")
        page_runner(s)[0].run("观看历史")
        self.assertRegex(s.log[0], r"^click \d+ (?:19|20)\d\b")      # 点的是写着那几个字的一行，不是上面下面那行

        for said, page in (("观看历史", Page("观看历史", "首页", "观看历史")), ("作业本", Page("首页", tabs=["作业本 - 第一课", "作业本 - 第二课"])), ("季度预算", Page("首页", windows=("季度预算一 - Excel", "季度预算二 - Excel")))):
            with self.subTest(two=said):
                r, p = page_runner(page)
                r.run(said)
                self.assertEqual((page.log, page.went, len(p.requests)), ([], [], 1))      # 分不出是哪个：不瞎点，交给看着屏幕的

    LONG = ("GitHub - Xiranwuxianxi/CangjieVoice: A zero-wake-word, local-first desktop voice assistant (like Jarvis). Runs STT/TTS on CPU without a GPU, "
            "filters chatter in 1-2ms, and controls your PC by seeing the screen and acting while thinking. · GitHub")
    SOUNDS = dict(zip("访达备忘录飞格玛印象", "fang da bei wang lu fei ge ma yin xiang".split()))

    def test_an_app_beats_a_title_that_happens_to_sound_alike(self):
        """真实出过的错：说“访达”，切到了浏览器里一个标题很长的网页（里面有个 filters），还说“到了”。"""
        shown = apps.default_index()      # 系统里显示的中文名，跟程序本来的名字不一样
        shown.refresh()
        shown._entries += [(k, apps.ResolvedApp("app_name", n, n, True)) for k, n in (("访达", "Finder"), ("finder", "Finder"), ("备忘录", "Notes"))]
        with mock.patch.object(phonetic, "_table", self.SOUNDS):
            self.assertGreaterEqual(phonetic.cross_score("访达", self.LONG), 0.9)      # 光比辅音，它真的很像
            for said in ("访达", "备忘录"):
                for tabs, windows in (([self.LONG], ()), ([], (self.LONG,)), ([f"{said} - 百科"], ())):
                    with self.subTest(said=said, tabs=len(tabs)):
                        s = Page("首页", tabs=tabs, windows=windows)
                        s.window_title, s.process_name = "蓝牙", "System Settings"
                        r, p = page_runner(s)
                        rep = r.run(said)
                        self.assertEqual((s.log, s.went, p.requests), ([f'open "{said}"'], [], []))
                        self.assertNotIn("GitHub", rep.done or "")

    def test_a_loose_sound_is_not_the_name(self):
        """不是软件的名字，也不能拿一长串标题里碰巧的几个音当它；整段就是那个名字的照样认。"""
        from desktop.runner import _names_it
        with mock.patch.object(phonetic, "_table", self.SOUNDS):
            self.assertFalse(_names_it("访达", self.LONG))
            for said, title in (("飞格玛", "首页改版 – Figma"), ("飞格玛", "Figma: 设计工具"), ("印象", "印象笔记")):
                self.assertTrue(_names_it(said, title), said)

    def test_two_of_the_same_are_told_to_the_model(self):
        r, p = page_runner(Page("观看历史", "首页", "观看历史"))
        r.run("观看历史")
        self.assertIn("2 处", str(p.requests[0].history))

    def test_heavy_buttons_need_a_verb(self):
        for word in HEAVY:
            with self.subTest(word=word):
                s = Page("首页", word)
                page_runner(s)[0].run(word)
                self.assertEqual(s.log, [])
        for word in ("好的", "谢谢", "是的", "没事", "不用了", "知道了", "ok", "thank you"):
            with self.subTest(chat=word):
                self.assertIsNone(spot.bare_label(word))
                s = Page("首页", word)
                page_runner(s)[0].run(word)
                self.assertEqual(s.log, [])

    def test_the_same_buttons_in_other_words(self):
        """跟上面一样收不回来，只是换了个写法。"""
        for word in ("移除", "解绑", "取消订单", "Confirm", "Buy Now", "Pay Now", "Place Order", "Pay", "Purchase"):
            with self.subTest(word=word):
                s = Page("首页", word)
                page_runner(s)[0].run(word)
                self.assertEqual(s.log, [])

    def clicks(self, said, *words, files=False):
        s = Page(*words)
        if files:
            s.process_name, s.window_title = "explorer.exe", "下载 - 文件资源管理器"
        r, _ = page_runner(s)
        rep = r.run(said)
        return [x for x in s.log if x.split()[0] in ("click", "double")], rep, s

    def test_what_is_written_there_counts_too(self):
        """他说的名字没事，要点下去的那几个字有事：不点。"""
        for name, there in (("作业本", "删除作业本"), ("张老师", "发送给张老师"), ("Account", "Delete Account"), ("GitHub", "Sign out of GitHub"), ("去消订单", "取消订单")):
            for said in (name, "点" + name, "点击" + name):
                with self.subTest(said=said, there=there):
                    self.assertEqual(self.clicks(said, "首页", there)[0], [])

    def test_a_longer_title_is_still_it(self):
        for said in ("五年级上册", "点击五年级上册"):
            with self.subTest(said=said):
                got, rep, _ = self.clicks(said, "首页", "五年级上册数学 第三单元")
                self.assertEqual(len(got), 1)
                self.assertIn("五年级上册数学", rep.done or "")      # 点了什么就说什么

    def test_part_of_a_file_name_does_not_run_it(self):
        for said, there in (("微信安装包", "微信安装包.exe"), ("安装包", "微信安装包.exe"), ("清理脚本", "清理脚本.bat")):
            with self.subTest(said=said):
                got, _, s = self.clicks(said, "名称", there, files=True)
                self.assertEqual((got, s.log), ([], []))
        got = self.clicks("考研资料", "名称", "考研资料", "旅行照片", files=True)[0]
        self.assertEqual([x.split()[0] for x in got], ["double"])

    def test_which_words_are_heavy(self):
        for word in ("关闭", "移到废纸篓", "投币", "Close", "Merge pull request", "Log-out"):
            with self.subTest(no=word):
                self.assertEqual(self.clicks(word, "首页", word)[0], [])
        for word in ("点赞", "关注", "收藏"):
            with self.subTest(yes=word):
                self.assertEqual(len(self.clicks(word, "首页", word)[0]), 1)

    def test_a_sentence_is_not_a_name(self):
        for said in ("把这段话改一下", "帮我看看这个", "明天要不要带伞", "这是什么", "我觉得还行，你说呢", "第二个", "12345"):
            self.assertIsNone(spot.bare_label(said), said)
        for said, name in (("观看历史。", "观看历史"), ("Problems", "Problems"), ("五年级上册那个", "五年级上册"), ("那个作业本", "作业本")):
            self.assertEqual(spot.bare_label(said), name, said)


class Brain(fast_chat.FastVoiceBrain):
    """小模型的回答是写好的；记下问了几次。"""

    def __init__(self, runner, *answers):
        cfg = fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m")
        cfg.desktop_mode = "drive"
        super().__init__(cfg, desktop_runner=runner)
        self.answers, self.sent, self.said = list(answers), [], []
        self._front_window = lambda: {}
        self.pc = mock.Mock(parse=pc.parse, run=mock.Mock(side_effect=AssertionError("不该动真电脑")))

    def _model(self, payload, stop=None, kind=""):
        self.sent.append(payload)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if callable(a):
            a = a()
        yield a

    def turn(self, text):
        return self.handle_turn(text, lambda s, *a: self.said.append(s) or {})


SAID = "给我整到最开头那一块儿"      # 没有哪条本机规则认得


def brain(*answers, script=('done "看着屏幕办的。"\n',)):
    b = Row(Platform.MACOS)
    r, p = desk_runner(b, *script)
    return Brain(r, *answers), b, p


class Meaning(Base):
    def test_model_first_then_local(self):
        me, b, p = brain("做：回到顶部\n")
        me.turn(SAID)
        self.assertEqual((len(me.sent), b.keys, p.requests), (1, ["cmd+up"], []))
        self.assertIn(SAID, me.sent[0]["messages"][-1]["content"])
        self.assertEqual([u for _, u, _ in me._dialogue], [SAID])      # 记的是他的原话
        self.assertEqual([a["user"] for a in me._attempts], [SAID])

        me, b, p = brain("做：把那一块儿弄到最开头去\n", "做：回到顶部\n")      # 翻出来的本机还是不懂：看着屏幕办，不再问一遍
        me.turn(SAID)
        self.assertEqual((len(me.sent), b.keys, len(p.requests)), (1, [], 1))
        self.assertEqual([u for _, u, _ in me._dialogue], [SAID])

        late = threading.Event()
        self.addCleanup(late.set)
        real = reword.start
        for name, answer in (("迟到", lambda: late.wait(5) and "做：回到顶部\n"), ("断网", OSError("断网")), ("乱答", "我不知道\n"), ("看", "看\n")):
            with self.subTest(name), mock.patch.object(reword, "start", lambda ask, msgs, said, *a, **k: real(ask, msgs, said, 0.1, **k)):
                me, b, p = brain(answer)
                res = me.turn(SAID)
                self.assertEqual((len(me.sent), len(p.requests), res["reply"]), (1, 1, "看着屏幕办的。"))
                self.assertIn(SAID, p.requests[0].task)
                late.set()
                time.sleep(0.05)
                self.assertEqual(b.keys, [])      # 迟到的答案来了也不再动手

    def test_known_words_never_wait_for_the_model(self):
        for said in ("回到顶部", "滑到右边的桌面"):
            me, b, p = brain("做：刷新\n")
            me.turn(said)
            self.assertEqual((me.sent, p.requests, len(b.keys)), ([], [], 1), said)

    def test_a_question_goes_to_him(self):
        me, b, p = brain("问：是要回到页面开头吗\n")
        self.assertEqual(me.turn(SAID)["reply"], "是要回到页面开头吗？")
        self.assertEqual((b.keys, p.requests, me._dialogue[-1][1]), ([], [], SAID))

    def test_never_puts_a_risky_word_in_his_mouth(self):
        for made, vague, plain in (("关闭当前窗口", "这个窗口好烦", "把这个窗口关了"), ("关闭当前标签页", "这一页看完了", "这一页不要了"), ("退出全屏", "画面太大了", "退出全屏模式"),
                                   ("点击删除", "这个文件没用", "点那个删除"), ("点击发送", "这句写好了", "点一下发送呀"), ("点击付款", "就要这个", "点那个付款"),
                                   ("点击立即购买", "这个不错", "点那个立即购买"), ("点击提交", "写完了", "点那个提交"),
                                   ("点击清空", "太多了", "点那个清空")):
            with self.subTest(made=made):
                self.assertIsNone(reword.read("做：" + made, vague))
                self.assertEqual(reword.read("做：" + made, plain), ("do", made))

    def test_risky_words_in_other_clothes(self):
        """同样收不回来，换了个说法；或者他话里碰巧有个“收”“关”字，说的不是关掉。"""
        for made, said in (("点击结算", "就要这个"), ("点击买单", "就要这个"), ("点击付费", "就要这个"), ("点击转账", "就这样吧"), ("点击Delete", "这个文件没用"), ("点击移除", "这个文件没用"),
                           ("点击Send", "这句写好了"), ("把电脑关了", "今天就到这"), ("关闭当前窗口", "看看我的收藏夹"), ("关闭当前窗口", "看看关于那一页")):
            with self.subTest(made=made, said=said):
                self.assertIsNone(reword.read("做：" + made, said))

    def test_only_the_commands_it_was_given(self):
        for made, said in (("给张三发消息说好的", "跟张三说一声好的"), ("给张三发消息说好的", "给张三发个消息说好的呀"), ("睡眠", "今天就到这"), ("睡眠", "让它睡眠吧"), ("电脑休眠", "让电脑休眠一会儿"),
                           ("关机", "今天就到这"), ("关机", "电脑关机吧"), ("关闭当前窗口", "交叉验证那个")):
            with self.subTest(made=made, said=said):
                self.assertIsNone(reword.read("做：" + made, said))
        for made, said in (("切到右边的桌面", "滑到旁边那个桌子上"), ("回到顶部", SAID), ("打开计算器", "我想用一下计算器"), ("点击观看历史", "看看我以前看过的那些"), ("锁屏", "我走开一会儿"),
                           ("切到第2个桌面", "去二号桌子"), ("电脑声音小一点", "声音有点吵"), ("搜索猫咪", "想看点猫咪")):
            with self.subTest(made=made):
                self.assertEqual(reword.read("做：" + made, said), ("do", made))

    def test_changing_his_mind_while_it_waits(self):
        """正等模型翻，他说停了、改口了，或者连按两下 Esc：翻好了也不动手。"""
        for how in ("停", "算了打开浏览器", "Esc"):
            with self.subTest(how):
                def answer():
                    if how == "Esc":
                        b.stop_requested = True
                    else:
                        me.interrupted(how)
                    return "做：回到顶部\n"
                me, b, p = brain(answer)
                me.turn(SAID)
                self.assertEqual((len(me.sent), b.log, p.requests), (1, [], []))

    def test_nothing_is_left_for_the_next_turn(self):
        """上一句问过模型怎么翻，下一句本机自己走的路上不能再去问。"""
        def second(*before):
            s = Page("首页")
            r, p = page_runner(s, *['done "看着屏幕办的。"\n'] * 4)
            me, late = Brain(r, *["看\n"] * 4), [0.0]
            me.clock = lambda: time.monotonic() + late[0]
            for x in before:
                me.turn(x)
            late[0] += 3600      # 隔久了，不算接着上一句说
            sent, asked, log = len(me.sent), len(p.requests), len(s.log)
            res = me.turn("切到作业那一页")
            return len(me.sent) - sent, len(p.requests) - asked, s.log[log:], s.went, res["reply"]
        self.assertEqual(second(SAID), second())

    def test_one_turn_is_one_turn(self):
        for answer, script in (("做：回到顶部\n", ()), ("做：把那一块儿弄到最开头去\n", ('scroll up 9\ndone "翻上去了。"\n',)), ("问：是要回到页面开头吗\n", ())):
            with self.subTest(answer):
                me, b, p = brain(answer, script=script)
                ends = []
                me.on_outcome = lambda *a, **k: ends.append(a)
                me.turn(SAID)
                self.assertEqual([x["content"] for x in me.history if x["role"] == "user"], [SAID])
                self.assertEqual(len(ends), 1)

    # 等多久
    def test_look_ends_the_wait_at_once(self):
        def ask(msgs, stop):
            yield "看"
            stop.wait(30)
        t = time.monotonic()
        self.assertIsNone(reword.start(ask, [], SAID, 8)())
        self.assertLess(time.monotonic() - t, 5)

    def test_it_never_waits_long(self):
        self.assertLessEqual(reword.WAIT_S, 1.7)
        t = time.monotonic()
        self.assertIsNone(reword.start(lambda msgs, stop: iter(lambda: stop.wait(30) and None, None), [], SAID)())
        self.assertLess(time.monotonic() - t, reword.WAIT_S + 4)

    def test_no_answer_twice_and_it_stops_asking_for_a_while(self):
        """断网、模型慢：不能句句白等。歇一会儿再试；中间答上来一次就重新数。"""
        me, late = brain()[0], [100.0]
        me.clock = lambda: late[0]
        asked = lambda: me._reword(SAID)      # noqa: E731
        with mock.patch.object(reword, "start", lambda ask, msgs, said, tell: tell):
            asked()(False)
            asked()(True)
            asked()(False)
            self.assertIsNotNone(asked())
            asked()(False)
            self.assertIsNone(asked())
            late[0] += reword.REST_S + 1
            self.assertIsNotNone(asked())
        told = []
        reword.start(lambda m, s: iter(["做：回到顶部\n"]), [], SAID, tell=told.append)()
        reword.start(lambda m, s: iter(()), [], SAID, tell=told.append)()
        self.assertEqual(told, [True, False])

    def test_done_here_so_the_model_is_let_go(self):
        s, stops, up = Page("首页", "观看历史"), [], threading.Event()

        def ask(msgs, stop):
            stops.append(stop)
            up.set()
            stop.wait(10)
            yield "看\n"
        r, p = page_runner(s)
        r.reword = lambda said: reword.start(ask, [], said, 20)
        r.run("观看历史")
        self.assertEqual((len(s.log), p.requests), (1, []))
        if up.wait(1):      # 没问出去更好；问出去了就得断开
            self.assertTrue(stops[0].wait(3))

    def test_only_a_clean_line_counts(self):
        for bad in ("", "\n", "好的，我来帮你", "做：", "做", "做：点击X", "做：切到第N个桌面", "做：暂停 / 继续播放", "做：" + "长" * 60, "问：", "看", "聊", None):
            self.assertIsNone(reword.read(bad, SAID), bad)
        self.assertIsNone(reword.read("做：往下翻。", "往下翻"))      # 跟原话一样，等于没翻
        self.assertEqual(reword.read("问：你要开哪个文件？", SAID), ("ask", "你要开哪个文件？"))
        self.assertEqual(reword.read(" 做: 「往下翻」。\n解释一大堆", SAID), ("do", "往下翻"))
        self.assertEqual(reword.read("回到顶部", SAID), ("do", "回到顶部"))      # 漏写了“做：”

    def test_long_jobs_are_not_worth_asking(self):
        self.assertTrue(reword.worth(SAID))
        for said in ("嗯", "打开微信然后发给小王", "把这段总结一下", "第二条视频", "一" * 40):
            self.assertFalse(reword.worth(said), said)


class NotGettingAnywhere(Base):
    """听不明白、又一步都没做成：早点问他，别闷着耗半分钟再说一句“没弄成”。"""
    ASK = "“这一块儿”指哪一块？是左边某个会话，还是右边某个任务？"

    def go(self, *script, text_first="off", rounds=20, **kw):
        s = Page("首页", "电脑专家")
        r, p = page_runner(s, *script)
        r.max_rounds, r.text_first = rounds, text_first
        for k, v in kw.items():
            setattr(r, k, v)
        return s, r, p

    def test_a_bare_question_reaches_him(self):
        """真实出过的错：模型写了这句，忘了写 done，被当成看不懂的命令扔了，又白试了三轮。"""
        for written in (self.ASK, self.ASK + "\n", f'"{self.ASK}"\n', "我没看出来。\n" + self.ASK):
            for text_first in ("off", "page"):
                with self.subTest(written=written, text_first=text_first):
                    s, r, p = self.go(written, 'done "不该再问一轮"\n', text_first=text_first)
                    me = Brain(r, "看\n")
                    self.assertEqual(me.turn("把这一块儿弄到最开头去")["reply"], self.ASK)
                    self.assertEqual((len(p.requests), s.log), (1, []))

    def test_thinking_aloud_is_not_a_question_for_him(self):
        for written in ("用户想要哪一个？\n", "要点哪个元素？\n", self.ASK + "\n" + 'click 9999 1 "电脑专家"\n', "click 9999 1\n" + self.ASK + "\n"):
            with self.subTest(written=written):
                s, r, p = self.go(written, 'done "没看到。"\n')
                self.assertEqual((r.run(SAID).done, len(p.requests)), ("没看到。", 2))
        s, r, p = self.go("scroll down 3\n还要往下吗？\n", 'done "翻下去了。"\n')      # 动了手，后面跟着自言自语
        self.assertEqual((r.run(SAID).done, len(s.log)), ("翻下去了。", 1))

    def test_a_number_without_the_hash(self):
        """click 13 "电脑专家"：13 号上写的就是电脑专家，照着点；对不上就不点。"""
        el = lambda: ElementTable([UIElement(13, "button", "电脑专家", (100, 100, 40, 20))])      # noqa: E731
        got = LineParser(800, 600, elements=el()).parse_all('click 13 "电脑专家"\ndouble 13 "电脑专家"\n')
        self.assertEqual([(c.verb, c.element_id, c.x, c.y) for c in got], [("click", 13, 120, 110), ("double", 13, 120, 110)])
        self.assertEqual(LineParser(800, 600, elements=el()).parse_all('click 13 "别的"\nclick 14 "电脑专家"\nclick 13\n'), [])

    def test_he_is_using_the_mouse_and_nothing_is_done_yet(self):
        s, r, p = self.go('wait 0.4\nscroll down 3\n')
        r.gives_way, s.user_idle_ms = True, lambda: 50      # 手一直没停
        with mock.patch.object(runner_mod, "YIELD_FIRST_S", 0.2):
            t = time.monotonic()
            rep = r.run(SAID)
        self.assertLess(time.monotonic() - t, 5)      # 原来要干等 30 秒
        self.assertIn("你先用", rep.done)
        self.assertEqual(s.log, [])

    def test_stops_and_asks_when_nothing_works(self):
        """试了又试一步都没做成：到时候就停，问一句他好接的。"""
        def slow(req):
            time.sleep(0.05)
            return f'click 9999 1 "第{len(p.requests)}个"\n' if len(p.requests) % 2 else 'wait 0\n'
        s, r, p = self.go(nothing_s=0.12)
        p.responses = slow
        rep = r.run(SAID)
        self.assertLess(len(p.requests), 6)
        self.assertRegex(rep.done, "没弄成.*？$")
        s, r, p = self.go()
        p.responses = lambda req: 'click 9999 1 "甲"\n'
        self.assertRegex(Brain(r, "看\n").turn(SAID)["reply"], "没弄成.*？$")      # 没到时候、自己先没招了，也是问他，不是一句干巴巴的没弄成

    def test_hangs_up_when_the_model_does_not_answer(self):
        gone = threading.Event()

        def stuck(req):
            if len(p.requests) < 3:
                return "click 9999 1\n"
            gone.wait(10)
            raise PlannerError("断开了")
        s, r, p = self.go(nothing_s=0.4, hang_up=gone.set)
        p.responses = stuck
        t = time.monotonic()
        rep = r.run(SAID)
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual((rep.errors, len(p.requests)), ([], 3))
        self.assertRegex(rep.done, "没弄成.*？$")

    def test_a_late_answer_that_works_is_carried_through(self):
        """挂断的时候它刚好开口、还真做成了一步：接着做完，别撂在一半。"""
        def slow(req):
            if len(p.requests) == 3:
                time.sleep(0.6)
            return ["click 9999 1\n", "click 9999 1\n", "scroll down 3\n", 'done "到底了。"\n'][len(p.requests) - 1]
        s, r, p = self.go(nothing_s=0.4, hang_up=lambda: None)
        p.responses = slow
        self.assertEqual((r.run(SAID).done, len(s.log)), ("到底了。", 1))

    def test_a_long_job_that_moves_on_is_not_cut(self):
        def step(req):
            time.sleep(0.03)
            s._pixels = 255 - s._pixels      # 每一步画面都在变
            return 'done "都弄完了。"\n' if len(p.requests) > 8 else f"scroll down {len(p.requests)}\n"
        s, r, p = self.go(nothing_s=0.01)
        p.responses = step
        self.assertEqual((r.run(SAID).done, len(s.log)), ("都弄完了。", 8))

    def test_says_something_well_before_ten_seconds(self):
        self.assertLessEqual(fast_chat.STILL_AT_IT_S, 7)


class Access(Base):
    WHY = "还没有权限，在系统设置里打开就行。"

    def test_says_permission_is_missing(self):
        self.blocked("滑到左边的桌面", "第二个桌面", "三指上滑", SAID, "观看历史")

    def test_quick_keys_say_so_too(self):
        """本机秒办的那些也是按键：按不出去还说办好了，就是骗他。"""
        self.blocked("回到顶部", "复制", "往下翻")

    def test_what_needs_no_keys_still_works(self):
        s = Page("首页", "观看历史", shut=self.WHY)
        r, p = page_runner(s, 'done "第二个最便宜。"\n')
        self.assertEqual((r.run("这三个里面哪个最便宜？").done, len(p.requests), s.log), ("第二个最便宜。", 1, []))
        for said in ("打开微信", "微信"):
            with self.subTest(said=said):
                s = Page("首页", shut=self.WHY)
                r, p = page_runner(s)
                rep = r.run(said)
                self.assertEqual(([x.split()[0] for x in s.log], p.requests), (["open"], []))
                self.assertNotEqual(rep.done, self.WHY)

    def blocked(self, *phrases):
        for said in phrases:
            with self.subTest(said=said):
                asked = []
                s = Page("首页", "观看历史", shut=self.WHY)
                r, p = page_runner(s)
                r.reword = lambda t: asked.append(t)
                rep = r.run(said)
                self.assertEqual((rep.done, s.log, p.requests, asked), (self.WHY, [], [], []))


class Door(unittest.TestCase):
    """门口：刚用过它，光念眼前的名字、接着说往哪边都放行；隔久了、旁边人聊天不放行。"""
    SEEN = ("观看历史", "周周练 - 语雀", "五年级上册", "雅思作文")

    def gate(self, ago, before="切到左边的桌面"):
        now = [1000.0]
        g = attention.Gate(clock=lambda: now[0], own=server.parse_voice_volume_cmd, seen=lambda: self.SEEN)
        g.took(before)
        g.replied("到左边的桌面了。" if "桌面" in before else "打开了。")
        now[0] += ago
        return g

    def test_right_after_use(self):
        for said in ("再往左", "切回来", "再往右一个"):
            self.assertTrue(self.gate(5).judge(said).ok, said)
        for said in ("观看历史", "周周练", "五年级上册", "雅思作文", "微信"):
            for ago in (5, attention.NAME_S - 5):
                self.assertTrue(self.gate(ago, "打开微信").judge(said).ok, (said, ago))

    def test_long_after_use(self):
        for said in ("周周练", "五年级上册", "雅思作文"):
            for ago in (attention.NAME_S + 10, 3600):
                self.assertFalse(self.gate(ago, "打开微信").judge(said).ok, (said, ago))

    def test_unsure_words_do_not_keep_the_door_open(self):
        """没把握的一句放进来了，不能靠它把九十秒一直往后拖。"""
        now = [1000.0]
        g = attention.Gate(clock=lambda: now[0], seen=lambda: self.SEEN)
        g.took("打开微信")
        g.replied("打开了。")
        for _ in range(3):
            now[0] += attention.NAME_S * 0.45
            v = g.judge("周周练")
            if v.ok:
                self.assertFalse(v.sure)
                g.took(v.text, v.sure)
        self.assertFalse(v.ok)

    def test_that_one_on_the_left(self):
        for said in ("左边那个", "右边那个"):
            for ago in (2, 17):
                self.assertTrue(self.gate(ago).judge(said).ok, (said, ago))
            self.assertFalse(self.gate(60).judge(said).ok, said)
            self.assertFalse(self.gate(17, "打开微信").judge(said).ok, said)      # 刚办完别的事，十五秒内的短接话本来就放行，这里看的是那之后

    def test_a_subtitle_is_not_a_name(self):
        """从大脑报眼前的字，到门口放不放行，整条走一遍。"""
        tab, here, other = ("小龙虾的一百种做法 - 哔哩哔哩",), "纸巾_淘宝搜索", "草稿.txt - 记事本"
        for tabs, page, front, ok in ((tab, "首页", here, True), ((), "小龙虾", here, True), ((), "今天我们来吃小龙虾好不好呀", here, False),
                                      ((), "小龙虾", other, False), (tab, "首页", other, True)):      # 换了窗口：刚才那页上的字不算了，标签页还开着，照样算
            with self.subTest(tabs=tabs, page=page, front=front), mock.patch.object(attention, "front_title", lambda: front):      # 不看真屏幕
                svc = server.VoiceService.__new__(server.VoiceService)
                svc.init_state(argparse.Namespace(history_dir=tempfile.mkdtemp(), no_history=True, barge_in=True, no_aec=True, out="", wav="", speed=1, threads=1, tts="matcha-zh-en"))
                r, _ = page_runner(Page(page))
                r.look_ahead()
                me = Brain(r)
                me.on_screen, me.control_fn = tabs, svc.control
                me.show_names()
                svc.gate.took("打开微信")
                svc.gate.replied("打开了。")
                self.assertEqual(svc.gate.judge("小龙虾").ok, ok)

    def test_not_on_screen(self):
        for said in ("采购计划表", "隔壁班名单", "语文作业"):
            self.assertFalse(self.gate(20, "打开微信").judge(said).ok, said)

    def test_people_nearby(self):
        for said in ("他昨天跟我说的", "明天要不要带伞", "我把周周练写完了", "雅思作文他还没给我", "你看见我的杯子了吗", "桌面上放着一杯水", "好的谢谢"):
            self.assertFalse(self.gate(20, "打开微信").judge(said).ok, said)


if __name__ == "__main__":
    unittest.main()
