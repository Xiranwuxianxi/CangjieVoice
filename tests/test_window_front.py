"""Cross-platform window activation tests with mocked desktop APIs."""
from __future__ import annotations

import ctypes
import subprocess
import unittest
from unittest import mock

from desktop import apps
from desktop.backends import linux, macos, windows
from desktop.instant import InstantRouter
from desktop.protocol import ActionCommand


class TestWindowsFront(unittest.TestCase):
    def setUp(self):
        self.backend = windows.WindowsBackend(uia=False, auto_front=True)
        self.win = mock.Mock()
        self.u = self.win.user32
        self.win.EnumProc.side_effect = lambda callback: callback
        self.win.kernel32.GetCurrentThreadId.return_value = 10
        self.u.GetAncestor.return_value = 200
        self.u.GetForegroundWindow.return_value = 100
        self.u.GetWindowThreadProcessId.side_effect = lambda hwnd, pid: {100: 20, 200: 30}[hwnd]
        self.u.AttachThreadInput.return_value = True
        self.u.IsIconic.return_value = False
        self.u.SetForegroundWindow.side_effect = self._set_foreground
        self.u.SwitchToThisWindow.side_effect = lambda hwnd, _: self._set_foreground(hwnd)
        self._patch(windows, "_WIN", self.win)
        self.popup = self._patch(self.backend, "_is_popup_of", return_value=False)
        self._patch(self.backend, "_window_text", return_value="Editor")
        self._patch(self.backend, "_class_name", return_value="EditorClass")

    def _patch(self, obj, name, *args, **kwargs):
        patcher = mock.patch.object(obj, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _set_foreground(self, hwnd):
        self.u.GetForegroundWindow.return_value = hwnd
        return True

    def test_restores_child_root_and_detaches_after_activation(self):
        self.u.IsIconic.return_value = True
        self.assertTrue(self.backend._bring_to_front(201))
        self.assertEqual(self.u.mock_calls, [
            mock.call.GetAncestor(201, 2), mock.call.IsIconic(200), mock.call.ShowWindow(200, 9),
            mock.call.GetForegroundWindow(), mock.call.AllowSetForegroundWindow(0xFFFFFFFF),
            mock.call.GetWindowThreadProcessId(100, None), mock.call.GetWindowThreadProcessId(200, None),
            mock.call.AttachThreadInput(10, 20, True), mock.call.AttachThreadInput(10, 30, True),
            mock.call.BringWindowToTop(200), mock.call.SetForegroundWindow(200), mock.call.SetActiveWindow(200),
            mock.call.AttachThreadInput(10, 30, False), mock.call.AttachThreadInput(10, 20, False),
            mock.call.GetForegroundWindow(),
        ])

    def test_popup_list_of_the_front_app_is_not_raised(self):
        """下拉列表是单独的小窗口：去把它拉到前台，它就关了。"""
        self.popup.return_value = True
        self.assertTrue(self.backend._bring_to_front(201))
        self.u.SetForegroundWindow.assert_not_called()
        self.u.BringWindowToTop.assert_not_called()

    def test_what_counts_as_a_popup(self):
        size = {100: (1200, 900), 200: (200, 300)}
        style, owner = {200: 0x80000000}, {100: 7, 200: 7}
        self.u.GetWindowLongW.side_effect = lambda h, _: style[h]
        def pid(h, p):
            p._obj.value = owner[h]
        def rect(h, p):
            p._obj.right, p._obj.bottom = size[h]
        self.u.GetWindowThreadProcessId.side_effect, self.u.GetWindowRect.side_effect = pid, rect
        real = lambda: windows.WindowsBackend._is_popup_of(self.backend, 200, 100)
        self.assertTrue(real())
        owner[200] = 8                       # 别的软件的窗口：照样要拉到前台
        self.assertFalse(real())
        owner[200], style[200] = 7, 0x00C00000      # 有标题栏：是正经窗口
        self.assertFalse(real())

    def test_detaches_if_foreground_call_raises(self):
        self.u.SetForegroundWindow.side_effect = OSError("target closed")
        with self.assertRaises(OSError):
            self.backend._bring_to_front(200)
        self.assertEqual(self.u.AttachThreadInput.call_args_list, [
            mock.call(10, 20, True), mock.call(10, 30, True), mock.call(10, 30, False), mock.call(10, 20, False),
        ])

    def test_detaches_first_thread_if_second_attachment_raises(self):
        self.u.AttachThreadInput.side_effect = [True, OSError("target closed"), True]
        with self.assertRaises(OSError):
            self.backend._bring_to_front(200)
        self.assertEqual(self.u.AttachThreadInput.call_args_list[-1], mock.call(10, 20, False))

    def test_switch_fallback_when_foreground_does_not_change(self):
        self.u.SetForegroundWindow.side_effect = None
        self.u.SetForegroundWindow.return_value = False
        self.assertTrue(self.backend._bring_to_front(200))
        self.u.SwitchToThisWindow.assert_called_once_with(200, True)
        calls = self.u.mock_calls
        self.assertLess(calls.index(mock.call.AttachThreadInput(10, 20, False)),
                        calls.index(mock.call.SwitchToThisWindow(200, True)))

    def test_fallback_can_be_missing(self):
        self.u.SetForegroundWindow.side_effect = None
        del self.u.SwitchToThisWindow
        self.assertFalse(self.backend._bring_to_front(200))

    def test_skips_shell_and_overlay_without_restoring_them(self):
        for title, cls in (("CangjieVoice", "EditorClass"), ("AgentVoice", "EditorClass"), ("Desktop", "Progman"),
                           ("Desktop", "WorkerW"), ("Taskbar", "Shell_TrayWnd")):
            with self.subTest(title=title, cls=cls):
                self.backend._window_text.return_value = title
                self.backend._class_name.return_value = cls
                self.assertFalse(self.backend._bring_to_front(200))
        self.u.IsIconic.assert_not_called()
        self.u.SetForegroundWindow.assert_not_called()

    def test_running_window_uses_process_id_and_ignores_other_windows(self):
        def enumerate_windows(callback, lparam):
            for hwnd in (1, 2, 3, 4, 5, 200, 300):
                if not callback(hwnd, lparam):
                    break

        def window_thread(hwnd, pid):
            ctypes.cast(pid, ctypes.POINTER(ctypes.c_ulong)).contents.value = {5: 41, 200: 42}[hwnd]
            return 30

        self.u.EnumWindows.side_effect = enumerate_windows
        self.u.IsWindowVisible.side_effect = lambda hwnd: hwnd != 1
        titles = {2: "  ", 3: "CangjieVoice", 4: "Desktop", 5: "notepad help", 200: "Untitled"}
        self.backend._window_text.side_effect = titles.__getitem__
        self.backend._class_name.side_effect = lambda hwnd: "WorkerW" if hwnd == 4 else "EditorClass"
        self.u.GetWindowThreadProcessId.side_effect = window_thread
        processes = {41: "chrome.exe", 42: "notepad.exe"}
        with mock.patch.object(self.backend, "_process_name", side_effect=processes.__getitem__) as name, \
                mock.patch.object(self.backend, "_bring_to_front", return_value=True) as front:
            self.assertEqual(self.backend._focus_running_window("记事本"), "FocusWindow Untitled")
            self.assertEqual(name.call_args_list, [mock.call(41), mock.call(42)])
            front.assert_called_once_with(200)

    def test_drive_brings_target_forward_before_click(self):
        cmd = ActionCommand("click", x=12, y=23)
        self.u.WindowFromPoint.return_value = 201
        calls = mock.Mock()
        with mock.patch.object(self.backend, "_ensure_watch"), \
                mock.patch.object(self.backend, "_bring_to_front", calls.front), \
                mock.patch.object(self.backend, "_click_at", calls.click):
            self.backend._drive(cmd)
            self.assertEqual(calls.mock_calls, [mock.call.front(201), mock.call.click(12, 23, "left", 1)])
            point = self.u.WindowFromPoint.call_args.args[0]
            self.assertEqual((point.x, point.y), (12, 23))

            calls.reset_mock()
            self.u.WindowFromPoint.reset_mock()
            self.backend.auto_front = False
            self.backend._drive(cmd)
            self.assertEqual(calls.mock_calls, [mock.call.click(12, 23, "left", 1)])  # 不抢前台
            self.u.ShowWindow.assert_not_called()  # 目标不在自己的悬浮窗下面：不动任何窗口

    def test_background_click_does_not_activate(self):
        with mock.patch.object(self.backend, "_ensure_watch"), \
                mock.patch.object(self.backend, "_hwnd_at", return_value=(201, 123)), \
                mock.patch.object(self.backend, "_post") as post, \
                mock.patch.object(self.backend, "_bring_to_front") as front:
            self.backend._background(ActionCommand("click", x=12, y=23))
            front.assert_not_called()
            self.assertEqual(post.call_count, 2)

    def test_open_reuses_existing_window(self):
        with mock.patch.object(self.backend, "_focus_running_window", return_value="FocusWindow Chrome"), \
                mock.patch.object(windows.os, "startfile", create=True) as launch:
            self.assertEqual(self.backend._open("Chrome"), "FocusWindow Chrome")
            launch.assert_not_called()

    def test_open_polls_for_new_window(self):
        responses = [None, None, "FocusWindow Chrome"]
        with mock.patch.object(windows.os, "startfile", create=True) as launch, \
                mock.patch.object(self.backend, "_focus_running_window", side_effect=responses) as focus, \
                mock.patch.object(windows.time, "monotonic", side_effect=[0.0, 0.0, 0.0, 0.08]), \
                mock.patch.object(windows.time, "sleep") as sleep, \
                mock.patch.object(apps, "default_index") as index:
            index.return_value.resolve.return_value = apps.ResolvedApp("command", "chrome.exe")
            self.assertEqual(self.backend._open("Chrome"), "ShellExecute chrome.exe → FocusWindow Chrome")
            launch.assert_called_once_with("chrome.exe")
            self.assertEqual(focus.call_args_list, [mock.call("Chrome")] * 3)
            sleep.assert_called_once_with(0.08)

    def test_open_url_does_not_poll_or_enumerate_windows(self):
        url = "https://example.com"
        with mock.patch.object(windows.os, "startfile", create=True) as launch, \
                mock.patch.object(apps, "default_index") as index, \
                mock.patch.object(windows.time, "sleep") as sleep:
            index.return_value.resolve.return_value = apps.ResolvedApp("url", url)
            self.assertEqual(self.backend._open(url), f"ShellExecute {url}")
            launch.assert_called_once_with(url)
            self.u.EnumWindows.assert_not_called()
            sleep.assert_not_called()

    def test_open_skips_window_search_when_disabled(self):
        self.backend.auto_front = False
        with mock.patch.object(windows.os, "startfile", create=True) as launch, \
                mock.patch.object(self.backend, "_focus_running_window") as focus, \
                mock.patch.object(apps, "default_index") as index:
            index.return_value.resolve.return_value = apps.ResolvedApp("command", "chrome.exe")
            self.assertEqual(self.backend._open("Chrome"), "ShellExecute chrome.exe")
            launch.assert_called_once_with("chrome.exe")
            focus.assert_not_called()


class TestMacOSFront(unittest.TestCase):
    def test_activate_script_quotes_target(self):
        self.assertEqual(macos.activate_script('App "Name"\\One\nTwo'),
                         r'tell application "App \"Name\"\\One\nTwo" to activate')

    def test_open_activates_resolved_app_and_bundle_path(self):
        backend = macos.MacOSBackend(auto_front=True)
        for kind, target, command in (("app_name", "Visual Studio Code", ["open", "-a", "Visual Studio Code"]),
                                      ("path", "/Applications/Code.app", ["open", "/Applications/Code.app"])):
            with self.subTest(kind=kind), mock.patch.object(apps, "default_index") as index, \
                    mock.patch.object(macos, "native", return_value=None), \
                    mock.patch.object(macos.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:      # 没给辅助功能权限：只能请系统脚本切过去
                index.return_value.resolve.return_value = apps.ResolvedApp(kind, target)
                self.assertEqual(backend._open("VS Code"), " ".join(command))
                self.assertEqual(run.call_args_list, [
                    mock.call(command, capture_output=True, timeout=15),
                    mock.call(["osascript", "-e", macos.activate_script(target)], capture_output=True,
                              timeout=backend.osascript_timeout, check=True),
                ])

    def test_open_skips_activation_for_url_document_and_opt_out(self):
        for enabled, kind, target in ((True, "url", "https://example.com"), (True, "path", "/tmp/file.txt"),
                                       (False, "app_name", "Safari")):
            with self.subTest(target=target), mock.patch.object(apps, "default_index") as index, \
                    mock.patch.object(macos.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
                index.return_value.resolve.return_value = apps.ResolvedApp(kind, target)
                macos.MacOSBackend(auto_front=enabled)._open(target)
                run.assert_called_once_with(macos.MacOSBackend.open_args(target), capture_output=True, timeout=15)


class TestLinuxFront(unittest.TestCase):
    def test_xdotool_activate_args(self):
        self.assertEqual(linux.xdotool_activate_args("42"),
                         ["xdotool", "windowactivate", "--sync", "42", "windowraise", "42"])

    def test_searches_visible_windows_and_activates_without_launch(self):
        backend = linux.LinuxBackend(session="x11", auto_front=True)
        with mock.patch.object(backend, "_run", side_effect=[b"42\n99\n", b""]) as run, \
                mock.patch.object(linux.subprocess, "Popen") as launch:
            self.assertEqual(backend._open("Editor"), "FocusWindow Editor")
            self.assertEqual(run.call_args_list, [
                mock.call(["xdotool", "search", "--onlyvisible", "--name", "Editor"]),
                mock.call(linux.xdotool_activate_args("42")),
            ])
            launch.assert_not_called()

    def test_window_class_fallback_uses_app_aliases(self):
        backend = linux.LinuxBackend(session="x11", auto_front=True)
        with mock.patch.object(backend, "_run", side_effect=[OSError("no title matches"), b"42\n", b""]) as run:
            self.assertEqual(backend._focus_running_window("VS Code"), "FocusWindow VS Code")
            self.assertEqual(run.call_args_list[1].args[0][1:4], ["search", "--onlyvisible", "--class"])
            self.assertIn("code", run.call_args_list[1].args[0][-1].split("|"))

    def test_open_launches_when_no_window_matches_or_activation_is_disabled(self):
        for session, enabled, searches in (("x11", True, 2), ("x11", False, 0), ("wayland", True, 0)):
            backend = linux.LinuxBackend(session=session, auto_front=enabled)
            with self.subTest(session=session, enabled=enabled), \
                    mock.patch.object(backend, "_run", side_effect=OSError("no matches")) as run, \
                    mock.patch.object(linux.subprocess, "Popen") as launch, \
                    mock.patch.object(apps, "default_index") as index:
                index.return_value.resolve.return_value = apps.ResolvedApp("command", "/usr/bin/editor")
                self.assertEqual(backend._open("Editor"), "/usr/bin/editor")
                self.assertEqual(run.call_count, searches)
                self.assertEqual(launch.call_args.args[0], ["/usr/bin/editor"])


class TestAutoFrontSettings(unittest.TestCase):
    def test_env_default_opt_out_and_explicit_override(self):
        for create in (lambda **kw: windows.WindowsBackend(uia=False, **kw), macos.MacOSBackend,
                       lambda **kw: linux.LinuxBackend(session="none", **kw)):
            with self.subTest(backend=create), mock.patch.dict("os.environ", {"AV_AUTO_FRONT": "1"}):
                self.assertTrue(create().auto_front)
                self.assertFalse(create(auto_front=False).auto_front)
            with self.subTest(backend=create), mock.patch.dict("os.environ", {"AV_AUTO_FRONT": "0"}):
                backend = create()
                with mock.patch.object(backend, "available", return_value=False):
                    self.assertFalse(backend.doctor()["auto_front"])
                self.assertTrue(create(auto_front=True).auto_front)


class TestFrontRouting(unittest.TestCase):
    def test_spoken_window_activation_uses_open(self):
        cases = {
            "把 Chrome 放到最前面": "Chrome",
            "把记事本提到最前面": "记事本",
            "把 VS Code 置前": "VS Code",
            "把微信调到前面": "微信",
            "显示浏览器窗口": "浏览器",
            "bring Chrome to front": "Chrome",
            "please bring Chrome to the front": "Chrome",
            "focus VS Code": "VS Code",
        }
        router = InstantRouter()
        for phrase, target in cases.items():
            with self.subTest(phrase=phrase):
                match = router.route(phrase)
                self.assertEqual(match.dsl, [f'open "{target}"'])
        self.assertIsNone(router.route("把 Chrome 放到最前面然后刷新"))


if __name__ == "__main__":
    unittest.main()
