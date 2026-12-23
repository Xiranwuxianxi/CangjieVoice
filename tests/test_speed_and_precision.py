import time
import unittest
from unittest.mock import patch, Mock
import ctypes
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from desktop.backends.base import downscale_rgb, annotate_som
from desktop.frame_cache import FrameCache
from desktop.instant import InstantRouter
from desktop.protocol import ElementTable, UIElement, Platform
from desktop.cli import _ack_async, MCP_TOOLS


class SpeedAndPrecisionTests(unittest.TestCase):
    def test_cache_hit_and_invalidate(self):
        calls = []
        cache = FrameCache(lambda: (calls.append(1) or object(), []))
        first = cache.get()[0]
        start = time.perf_counter()
        self.assertIs(first, cache.get()[0])
        self.assertLess(time.perf_counter() - start, .005)
        cache.invalidate()
        self.assertIsNot(first, cache.get()[0])
        self.assertEqual(len(calls), 2)

    def test_scaled_copy_and_marks(self):
        original = np.zeros((1440, 2560, 3), dtype=np.uint8)
        image, scale = downscale_rgb(original)
        self.assertLessEqual(max(image.shape[:2]), 1280)
        elements = ElementTable([UIElement(id=1, role="button", name="test", bounds=(50, 50, 200, 100))])
        self.assertEqual(annotate_som(image, elements, scale)[0]["id"], 1)
        self.assertFalse(original.any())
        self.assertTrue(image.any())

    def test_video_guard_and_multistep(self):
        router = InstantRouter()
        self.assertEqual(router.route("帮我把这个视频全屏", Platform.WINDOWS, "chrome").dsl, ["press f"])
        self.assertIsNone(router.route("视频全屏", Platform.WINDOWS, "notepad"))
        self.assertIsNone(router.route("暂停然后静音", Platform.WINDOWS, "chrome"))

    def test_ack_schema_and_nonblocking(self):
        self.assertIn("ack", next(t for t in MCP_TOOLS if t["name"] == "desktop_run")["inputSchema"]["properties"])
        with patch("urllib.request.urlopen", side_effect=lambda *a, **kw: time.sleep(.3)):
            start = time.perf_counter()
            _ack_async("你好")
            self.assertLess(time.perf_counter() - start, .1)

    def test_document_quick_reference_is_near_front(self):
        readme = (Path(__file__).resolve().parents[1] / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertLess(readme.index("常用口令速查"), 1000)

    def test_media_and_window_phrases(self):
        router = InstantRouter()
        phrases = {"把视频放大": "press f", "退出全屏": "press esc", "暂停视频": "press space",
                   "继续播放": "press space", "静音": "press m", "取消静音": "press m",
                   "快进": "press right", "快退": "press left", "下一个视频": "press shift+n",
                   "最大化窗口": "press win+up", "最小化窗口": "press win+down", "关闭标签页": "press ctrl+w"}
        for phrase, command in phrases.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(router.route(phrase, Platform.WINDOWS, "chrome").dsl, [command])

    def test_reflex_falls_back_when_disabled_or_unsafe(self):
        from desktop.reflex import try_reflex
        service = SimpleNamespace(settings=SimpleNamespace(get=lambda name: {"enabled": False}))
        with patch.dict("os.environ", {"AV_INSTANT_REFLEX": "0"}):
            self.assertEqual(try_reflex("关闭标签页", settings=service.settings), "关闭标签页")

    def reflex_service(self, idle=2000):
        from desktop.runner import DesktopRunner
        backend = SimpleNamespace(platform=Platform.WINDOWS, user_idle_ms=Mock(return_value=idle),
                                  _focus_running_window=Mock(return_value="FocusWindow YouTube"))
        runner = SimpleNamespace(backend=backend, router=InstantRouter(),
                                 _foreground_fast=lambda: ("YouTube", "chrome"),
                                 zero_capture_commands=DesktopRunner.zero_capture_commands,
                                 run=Mock(return_value=SimpleNamespace(route="instant", ok=True,
                                     results=[SimpleNamespace(status="executed")])))
        return SimpleNamespace(settings=SimpleNamespace(get=lambda name: {"enabled": True}),
                               _reflex_runner=runner)

    def test_reflex_executes_safe_commands(self):
        from desktop.reflex import try_reflex
        service = self.reflex_service()
        with patch.dict("os.environ", {"AV_INSTANT_REFLEX": "1"}):
            for phrase in ("把这个视频全屏", "向下滚动", "最大化窗口", "回到 youtube", "把我打开的那个 youtube 切出来"):
                with self.subTest(phrase=phrase):
                    self.assertTrue(try_reflex(phrase, settings=service.settings, runner=service._reflex_runner).startswith("[已本地秒执行 "))
        self.assertEqual(service._reflex_runner.run.call_count, 3)
        self.assertEqual(service._reflex_runner.backend._focus_running_window.call_count, 2)

    def test_reflex_rejects_dangerous_commands(self):
        from desktop.reflex import try_reflex
        service = self.reflex_service()
        with patch.dict("os.environ", {"AV_INSTANT_REFLEX": "1"}):
            for phrase in ("关闭标签页", "删除所有文件", "打开删除文件"):
                self.assertEqual(try_reflex(phrase, settings=service.settings, runner=service._reflex_runner), phrase)
        service._reflex_runner.run.assert_not_called()
        service._reflex_runner.backend._focus_running_window.assert_not_called()

    def test_reflex_respects_active_user(self):
        from desktop.reflex import try_reflex
        service = self.reflex_service(idle=1499)
        with patch.dict("os.environ", {"AV_INSTANT_REFLEX": "1"}):
            self.assertEqual(try_reflex("视频全屏", settings=service.settings, runner=service._reflex_runner), "视频全屏")
        service._reflex_runner.run.assert_not_called()

    def test_voice_listen_calls_reflex_and_falls_back(self):
        import av
        with patch.object(av, "call", return_value={"text": "视频全屏"}), \
             patch("desktop.reflex.try_reflex", return_value="已执行"):
            self.assertEqual(av.do_listen("test", 1), "用户说：已执行")
        with patch.object(av, "call", return_value={"text": "视频全屏"}), \
             patch("desktop.reflex.try_reflex", side_effect=RuntimeError):
            self.assertEqual(av.do_listen("test", 1), "用户说：视频全屏")

    def test_vscode_does_not_match_opencode(self):
        from desktop.backends import windows
        backend = windows.WindowsBackend(uia=False, auto_front=True)
        win = Mock()
        win.EnumProc.side_effect = lambda callback: callback
        win.user32.IsWindowVisible.return_value = True
        win.user32.EnumWindows.side_effect = lambda cb, lp: cb(123, lp)
        with patch.object(windows, "_WIN", win), patch.object(backend, "_window_text", return_value="OpenCode"), \
             patch.object(backend, "_is_work_window", return_value=True), \
             patch.object(backend, "_process_name", return_value="opencode.exe"), \
             patch.object(backend, "_bring_to_front") as front:
            self.assertIsNone(backend._focus_running_window("VS Code"))
            front.assert_not_called()

    def test_youtube_window_reused_and_url_skips_enumeration(self):
        from desktop.backends import windows
        from desktop import apps
        backend = windows.WindowsBackend(uia=False, auto_front=True)
        win = Mock()
        win.EnumProc.side_effect = lambda callback: callback
        win.user32.IsWindowVisible.return_value = True
        win.user32.EnumWindows.side_effect = lambda cb, lp: cb(123, lp)
        def pid(hwnd, pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulong)).contents.value = 9
        win.user32.GetWindowThreadProcessId.side_effect = pid
        match = InstantRouter().route("打开窗口那个 youtube", Platform.WINDOWS, "chrome")
        command = __import__("desktop.runner", fromlist=["DesktopRunner"]).DesktopRunner.zero_capture_commands(match.dsl)[0]
        with patch.object(windows, "_WIN", win), patch.object(backend, "_window_text", return_value="YouTube - Chrome"), \
             patch.object(backend, "_is_work_window", return_value=True), patch.object(backend, "_process_name", return_value="chrome.exe"), \
             patch.object(backend, "_bring_to_front", return_value=True) as front, \
             patch.object(windows.os, "startfile", create=True) as launch, patch.object(apps, "default_index") as index:
            self.assertTrue(backend._open(command.text).startswith("FocusWindow"))
            front.assert_called_once_with(123)
            launch.assert_not_called()
            win.user32.EnumWindows.reset_mock()
            index.return_value.resolve.return_value = apps.ResolvedApp("url", "https://example.com")
            backend._open("https://example.com")
            win.user32.EnumWindows.assert_not_called()


if __name__ == "__main__":
    unittest.main()
