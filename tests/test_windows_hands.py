"""Windows 上动手的几处跟 Mac 对齐：退出软件、记事本里写字收回、标签页、静音视频、回桌面。全用假的窗口和系统，哪个系统上都能跑。"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import filejobs  # noqa: E402
import numpy as np  # noqa: E402
from desktop import explorer  # noqa: E402
from desktop.backends import winapps, winshell  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.backends.windows import WindowsBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.media import MediaSession  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

CAT, SEA = "猫咪日常_哔哩哔哩_bilibili - Microsoft Edge", "海边风景_哔哩哔哩_bilibili - Microsoft Edge"


class Page(FakeBackend):
    """Edge 里一页视频：空格切换，在放画面才动。"""

    def __init__(self, playing, title=SEA, box=False):
        super().__init__(300, 200, window_title=title, process_name="msedge.exe")
        self.platform, self.playing, self.box, self.presses, self.n = Platform.WINDOWS, playing, box, 0, 0

    def in_a_box(self):
        return self.box

    def grab(self):
        self.n += 1
        return np.full((200, 300, 3), 40 + self.n * 37 % 180 if self.playing else 40, np.uint8)

    def _apply(self, cmd, mode):
        if cmd.verb == "press" and tuple(cmd.keys) == ("space",):
            self.presses += 1
            self.playing = not self.playing
        return "ok"


def tell(page, *said, sessions=()):
    p = FakePlanner(['done "好了。"\n'] * 9)
    r = DesktopRunner(page, planner=p, mode="drive", input_guard_ms=0, max_rounds=3, text_first="off")
    r.media = types.SimpleNamespace(disabled=False, sessions=lambda: list(sessions), play=lambda *_: False, pause=lambda *_: False)
    r.audible = lambda _proc: None
    return [r.run(s).done for s in said], len(p.requests)


class QuietVideo(unittest.TestCase):
    """静着音的网页视频，系统的媒体清单里没有它。"""

    def test_saying_it_twice_does_not_undo_it(self):
        page = Page(True)
        self.assertEqual(tell(page, "暂停", "暂停", "播放", "播放"), (["暂停了。", "已经停了。", "继续播了。", "在播了。"], 0))
        self.assertEqual((page.presses, page.playing), (2, True))

    def test_the_page_in_front_not_the_paused_one_behind(self):
        page = Page(True)
        done, _ = tell(page, "暂停", sessions=[MediaSession("MSEdge", "Paused", "猫咪日常")])
        self.assertEqual((done, page.presses), (["暂停了。"], 1))

    def test_a_song_playing_elsewhere_is_what_he_means(self):
        page = Page(False)
        tell(page, "暂停", sessions=[MediaSession("Spotify", "Playing", "歌")])
        self.assertEqual(page.presses, 0)

    def test_the_system_list_is_trusted_for_this_page(self):
        page = Page(False, CAT)
        self.assertEqual((tell(page, "播放", sessions=[MediaSession("MSEdge", "Playing", "猫咪日常")])[0], page.presses), (["在播了。"], 0))

    def test_said_again_while_it_plays_is_answered_not_retried(self):
        for status, said, done in (("Playing", "播放", "在播了。"), ("Paused", "暂停", "已经停了。")):
            page, p = Page(status == "Playing", CAT), FakePlanner(['done "MODEL"\n'])
            r = DesktopRunner(page, planner=p, mode="drive", input_guard_ms=0)
            r.media, r.audible = types.SimpleNamespace(disabled=False, sessions=lambda s=status: [MediaSession("MSEdge", s, "猫咪日常")]), lambda _proc: None
            r.retry = "[他又说了一遍]"
            self.assertEqual((r.run(said).done, page.presses, p.requests), (done, 0, []))

    def test_a_player_that_does_not_give_its_name(self):
        page, p = Page(True, CAT), FakePlanner([])
        r = DesktopRunner(page, planner=p, mode="drive", input_guard_ms=0)
        st = [MediaSession("", "Playing", "猫咪日常_哔哩哔哩_bilibili")]
        r.media = types.SimpleNamespace(disabled=False, sessions=lambda: list(st), play=lambda *_: False, pause=lambda *_: st.__setitem__(0, MediaSession("", "Paused", st[0].title)) or True)
        r.audible = lambda _proc: None
        self.assertEqual((r.run("暂停").done, page.presses, p.requests), ("暂停了。", 0, []))

    def test_space_is_not_typed_into_a_box(self):
        page = Page(True, box=True)
        tell(page, "暂停")
        self.assertEqual(page.presses, 0)


class ShowDesktop(unittest.TestCase):
    def test_the_second_time_does_not_bring_windows_back(self):
        for at, presses in ((False, 1), (True, 0)):
            b = FakeBackend(300, 200, window_title="记事本", process_name="notepad.exe")
            b.platform, b.at_desktop, keys = Platform.WINDOWS, lambda at=at: at, []
            b._apply = lambda cmd, mode, keys=keys: keys.append(cmd.keys) or "ok"
            tell(b, "回到桌面")
            self.assertEqual(len(keys), presses)


    def test_said_again_is_not_a_failure_to_fix(self):
        b = FakeBackend(300, 200, window_title="", process_name="explorer.exe")
        b.platform, b.at_desktop, keys = Platform.WINDOWS, lambda: True, []
        b._apply = lambda cmd, mode: keys.append(cmd.keys) or "ok"
        p = FakePlanner(['done "MODEL"\n'] * 3)
        r = DesktopRunner(b, planner=p, mode="drive", input_guard_ms=0)
        r.retry = "[他又说了一遍]"
        self.assertEqual((r.run("回到桌面").done, keys, p.requests), ("已经在桌面了。", [], []))


class Keys(unittest.TestCase):
    def test_pages_can_tell_which_key_it_is(self):
        from desktop.protocol import ActionCommand
        b, sent = WindowsBackend.__new__(WindowsBackend), []
        b.auto_front = False
        b._ensure_watch, b._text_box, b._send = lambda: None, lambda: None, lambda seq: sent.append([(i.u.ki.wVk, i.u.ki.wScan, i.u.ki.dwFlags & 2) for i in seq])
        u = types.SimpleNamespace(MapVirtualKeyW=lambda vk, _how: {0x20: 57, 0x12: 56, 0x09: 15}[vk])
        with mock.patch.object(WindowsBackend, "w", types.SimpleNamespace(user32=u)):
            b._drive_now(ActionCommand(verb="press", keys=("space",)))
            self.assertEqual(sent, [[(0x20, 57, 0), (0x20, 57, 2)]])
            sent.clear()
            # 按了没换成：自己把后面那个窗口拿上来；没有别的窗口就不说换过去了
            windows, raised = [types.SimpleNamespace(hwnd=h, minimized=m) for h, m in ((1, False), (2, True), (3, False))], []
            b.front_hwnd, b._until = lambda: raised[-1] if raised else 1, lambda ok, _wait: ok()
            b.scene, b.bring_to_front = lambda: types.SimpleNamespace(windows=windows), lambda h: raised.append(h) or True
            b._drive_now(ActionCommand(verb="press", keys=("alt", "tab")))
            self.assertEqual((len(sent), raised), (1, [3]))
            del windows[1:], raised[:]
            with self.assertRaises(OSError):
                b._drive_now(ActionCommand(verb="press", keys=("alt", "tab")))


class Quit(unittest.TestCase):
    ROWS = [(3, r"C:\Apps\ccs\cc-switch.exe"), (4, r"C:\Apps\ccs\cc-switch.exe"), (5, r"C:\Windows\System32\ccswitch.exe"), (6, r"C:\Windows\explorer.exe"), (7, r"D:\微信\Weixin.exe")]
    TOLD = {r"D:\微信\Weixin.exe": "微信"}

    def pick(self, *names, rows=None, me=0):
        return winapps.pick(rows or self.ROWS, names, lambda p: self.TOLD.get(p, ""), r"C:\Windows", me)

    def test_found_by_file_name_or_the_name_inside(self):
        self.assertEqual((self.pick("ccswitch"), self.pick("微信"), self.pick("剪映")), ([3, 4], [7], []))

    def test_never_the_shell_nor_myself_nor_a_guess(self):
        self.assertEqual((self.pick("explorer"), self.pick("微信", me=7)), ([], []))
        self.assertIsNone(self.pick("a", rows=[(1, r"C:\x\a.exe"), (2, r"C:\y\a.exe")]))

    def test_what_is_said_matches_what_happened(self):
        b = WindowsBackend.__new__(WindowsBackend)
        with mock.patch.dict(os.environ, SystemRoot=r"C:\Windows"), mock.patch.object(winapps, "running", return_value=self.ROWS), mock.patch.object(winapps, "described", return_value=""), \
                mock.patch.object(winapps, "ask_out", side_effect=[True, False]) as ask:
            self.assertEqual([b.quit_app({"ccswitch"}), b.quit_app({"ccswitch"}), b.quit_app({"qq"})], ["done", "still", "off"])
        self.assertEqual(ask.call_args_list, [mock.call([3, 4])] * 2)

    def close(self, proc, windows, gone):
        """→ (给哪些窗口点了叉, 有没有再请它退, 结果)"""
        b, sent = WindowsBackend.__new__(WindowsBackend), []

        def pid_of(h, p):
            p._obj.value = windows[h]
        u = types.SimpleNamespace(GetWindowThreadProcessId=pid_of, IsWindowVisible=lambda h: h not in sent, IsWindow=lambda h: h not in sent,
                                  PostMessageW=lambda h, *_: sent.append(h) or 1)
        b._top_windows, b._window_text, b._process_name = lambda: list(windows), lambda h: "窗口", lambda p: proc
        with mock.patch.object(WindowsBackend, "w", types.SimpleNamespace(user32=u)), mock.patch("psutil.pid_exists", return_value=not gone), \
                mock.patch.object(winapps, "ask_out", return_value=True) as ask, mock.patch.object(WindowsBackend, "_until", staticmethod(lambda ok, wait: ok())):
            return sorted(sent) if not b.window_op(types.SimpleNamespace(hwnd=1), "quit") else sorted(sent), ask.called

    def test_calculator_does_not_take_settings_with_it(self):
        self.assertEqual(self.close("ApplicationFrameHost.exe", {1: 9, 2: 9}, False), ([1], False))

    def test_hidden_in_the_tray_is_not_quit_yet(self):
        self.assertEqual(self.close("Weixin.exe", {1: 9, 2: 9, 3: 8}, False), ([1, 2], True))
        self.assertEqual(self.close("notepad.exe", {1: 9}, True), ([1], False))


class FolderTabs(unittest.TestCase):
    """Windows 11 的文件夹窗口：几个标签报的是同一个窗口。"""
    TABS = [(11, {"path": r"D:\课件", "selected": [r"D:\课件\四上.txt"]}), (12, {"path": r"D:\周报", "selected": []})]

    def test_only_the_tab_he_sees(self):
        self.assertEqual(winshell.active_tab(self.TABS, 1, 12), {"path": r"D:\周报", "selected": [], "hwnd": 1})
        self.assertIsNone(winshell.active_tab(self.TABS, 1, 0))      # 分不清就不动
        self.assertEqual(winshell.active_tab(self.TABS[:1], 1, 0)["path"], r"D:\课件")

    def test_this_file_comes_from_there(self):
        with mock.patch.object(filejobs, "MAC", False), mock.patch.object(filejobs, "WIN", True), mock.patch.object(filejobs.os.path, "isabs", return_value=True), \
                mock.patch.object(winshell, "front", return_value={"path": "/周报", "selected": ["/周报/本周.txt"]}) as f:
            self.assertEqual(filejobs.front(), (Path("/周报"), [Path("/周报/本周.txt")]))
            f.return_value = None
            self.assertEqual(filejobs.front(), (None, []))

    def test_open_folders_ask_directly(self):
        w = [{"hwnd": 1, "title": "周报", "class": "CabinetWClass", "process": "explorer.exe", "z": 0}]
        with mock.patch.object(winshell, "folders", return_value=[{"title": "周报", "path": r"D:\周报", "selected": [], "hwnd": 1}]), \
                mock.patch.object(explorer.subprocess, "run", side_effect=AssertionError("开了 PowerShell")):
            self.assertEqual([d["path"] for d in explorer.list_open_folders("win32", window_lister=lambda: w)], [r"D:\周报"])


class Notepad(unittest.TestCase):
    def box(self, text, kind, works=True):
        """假输入框：RichEditD2DPT 把换行算一个字，Edit 算两个。"""
        st = types.SimpleNamespace(text=text, sel=(0, 0))
        b = WindowsBackend.__new__(WindowsBackend)
        b._text_box, b._raw_box, b._class_name = lambda: 5, lambda _b: st.text, lambda _h: kind

        def send(_h, msg, a, c, *_):
            if msg == 0xB1:
                st.sel = (a.value, c.value)
            elif works:
                units = (st.text if kind == "Edit" else st.text.replace("\r\n", "\r")).encode("utf-16-le")
                got = (units[:st.sel[0] * 2] + units[st.sel[1] * 2:]).decode("utf-16-le")
                st.text = got if kind == "Edit" else got.replace("\r", "\r\n")
            return 1
        b._place_dll = types.SimpleNamespace(SendMessageTimeoutW=send)
        return b, st

    def test_the_last_sentence_is_taken_back(self):
        for kind in ("Edit", "RichEditD2DPT"):
            b, st = self.box("第一行\r\n笑脸😀好\r\n买苹果", kind)
            self.assertEqual(b.typed_text(), "第一行\n笑脸😀好\n买苹果")
            self.assertTrue(b.drop_last("买苹果"))
            self.assertEqual(st.text, "第一行\r\n笑脸😀好\r\n")

    def test_not_at_the_end_or_not_deleted(self):
        b, _ = self.box("买苹果，再买梨", "Edit")
        self.assertIsNone(b.drop_last("买苹果"))
        b, st = self.box("买苹果", "Edit", works=False)
        self.assertFalse(b.drop_last("买苹果"))
        self.assertEqual(st.sel, (3, 3))      # 不留着一段选中的


    def test_old_notepad_opens_another_window_instead_of_the_save_question(self):
        b, _ = self.box("旧的", "Edit")
        with mock.patch.object(WindowsBackend, "foreground_info", return_value=("无标题 - 记事本", "Notepad.exe")):
            self.assertEqual(b.new_page_keys(), ("ctrl", "shift", "n"))
            b._class_name = lambda _h: "RichEditD2DPT"
            self.assertEqual(b.new_page_keys(), ())

    def test_new_page_is_claimed_only_when_it_is_there(self):
        for comes, want in ((True, True), (False, False)):
            b = FakeBackend(300, 200, window_title="旧的 - 记事本", process_name="notepad.exe")
            st = types.SimpleNamespace(hwnd=1, text="旧的")
            b.platform, b.new_page_keys, b.typed_text, b.front_hwnd = Platform.WINDOWS, lambda: ("ctrl", "shift", "n"), lambda st=st: st.text, lambda st=st: st.hwnd

            def press(cmd, mode, st=st, comes=comes):
                self.assertEqual(tuple(cmd.keys), ("ctrl", "shift", "n"))
                if comes:
                    st.hwnd, st.text = 2, ""
                return "ok"
            b._apply = press
            r = DesktopRunner(b, planner=FakePlanner([]), mode="drive", input_guard_ms=0)
            r._until = lambda ok, wait: ok()
            self.assertEqual(r._new_note(), want)


class NamedInFront(unittest.TestCase):
    def test_a_file_in_the_folder_he_sees_opens_directly(self):
        import fast_chat
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "四上.txt").write_text("x")
            brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="http://127.0.0.1:9/v1", api_key="k", model="m"))
            opened = []
            brain.finder = mock.Mock(side_effect=AssertionError("去翻硬盘了"))
            brain.opener, brain._front_folder = lambda hit: opened.append(hit.path) or True, lambda: d
            brain._known_app = brain._on_screen = lambda _n: False
            res = brain._files("打开四上", lambda *_: {}, None, 0.0)
            self.assertEqual([os.path.basename(p) for p in opened], ["四上.txt"], res)


class Administrator(unittest.TestCase):
    def test_only_a_stronger_window_shuts_me_out(self):
        for me, it, want in ((0x2000, 0x3000, True), (0x2000, 0x2000, False), (0x2000, 0x1000, False), (0x3000, 0x10000, False), (0x2000, None, False), (None, 0x3000, False)):
            with mock.patch.dict(winapps._mine, {"me": me}, clear=True):
                self.assertEqual(winapps.above_me(987654, lambda _p: it), want, (me, it))

    def test_he_is_told_instead_of_a_false_done(self):
        b = FakeBackend(300, 200, window_title="任务管理器", process_name="Taskmgr.exe")
        b.platform, b.shut_out, keys = Platform.WINDOWS, lambda: "眼前这个窗口是用管理员身份开的。", []
        b._apply = lambda cmd, mode: keys.append(cmd) or "ok"
        done, asked = tell(b, "按一下回车")
        self.assertEqual((done, keys, asked), (["眼前这个窗口是用管理员身份开的。"], [], 0))


if __name__ == "__main__":
    unittest.main()
