"""执行准确度与响应速度回归测试：
1. desktop/explorer.py：三端已打开文件夹解析、目录素材盘点（图/视频/文案预览）、中文别名与子目录打开
2. desktop/apps.py & desktop/instant.py：口语客套前缀剥离（“帮我在浏览器打开小红书”）、小红书创作发布页直达、文件夹秒开
3. desktop/cli.py：MCP desktop_explorer 工具（list_open / inspect / open）
4. server.py：排队多段碎句自动合并、90s 保留期、低音量孤立英文漏音过滤（不影响大声真实发言）
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from desktop import apps, cli, explorer  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.instant import InstantRouter  # noqa: E402
from desktop.protocol import ExecutionMode, Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


class TestExplorerAndInstantAccuracy(unittest.TestCase):
    def test_explorer_parse_inspect_and_resolve_aliases(self):
        # 1) Windows Shell.Application JSON 解析（单对象与数组均支持）
        win_one = explorer.parse_windows_explorer_json(
            '{"title":"发布包","path":"E:\\\\Opc\\\\Pack","selected":["E:\\\\Opc\\\\Pack\\\\cover.png"],"hwnd":123}'
        )
        self.assertEqual(len(win_one), 1)
        self.assertEqual(win_one[0]["path"], r"E:\Opc\Pack")
        self.assertEqual(win_one[0]["selected"], [r"E:\Opc\Pack\cover.png"])

        # 2) macOS Finder 解析
        mac_wins = explorer.parse_macos_finder_lines("Downloads\t/Users/demo/Downloads\n")
        self.assertEqual(mac_wins[0]["path"], "/Users/demo/Downloads")

        # 3) 盘点目录素材 + 中文别名解析 + 打开
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            dl = home / "Downloads"
            dl.mkdir()
            pack = dl / "小红书发布包"
            pack.mkdir()
            (pack / "01_cover.png").write_bytes(b"png")
            (pack / "02_slide.jpg").write_bytes(b"jpg")
            (pack / "copy.md").write_text("# 标题\n这是一条小红书正文预览。", encoding="utf-8")

            self.assertEqual(explorer.resolve_folder_path("下载文件夹", home=home), dl)
            self.assertEqual(explorer.resolve_folder_path("小红书发布包文件夹", home=home), pack)

            info = explorer.inspect_folder(pack)
            self.assertTrue(info["ok"])
            self.assertEqual(info["counts"]["images"], 2)
            self.assertEqual(info["counts"]["texts"], 1)
            self.assertIn("这是一条小红书正文预览", info["texts"][0]["preview"])

            opened: list[str] = []
            res = explorer.open_folder("下载文件夹", home=home, opener=opened.append)
            self.assertTrue(res["ok"])
            self.assertEqual(opened, [str(dl)])

    def test_polite_prefix_and_xhs_publish_routing(self):
        router = InstantRouter()
        m1 = router.route("帮我在浏览器打开小红书", Platform.WINDOWS)
        self.assertIsNotNone(m1)
        self.assertEqual(m1.dsl, ['open "小红书网页版"'])   # 点名要在浏览器里开：别去开软件

        m2 = router.route("请帮我打开小红书发布页", Platform.WINDOWS)
        self.assertIsNotNone(m2)
        self.assertEqual(m2.dsl, ['open "小红书发布页"'])

        m3 = router.route("帮我打开下载文件夹", Platform.WINDOWS)
        self.assertIsNotNone(m3)
        self.assertEqual(m3.dsl, ['open "下载文件夹"'])

        idx = apps.AppIndex(platform="win32", roots=[], which_fn=lambda _: None, reg_reader=lambda: [], uwp_reader=lambda: [])
        self.assertEqual(idx.resolve("小红书发布页").target, "https://creator.xiaohongshu.com/publish/publish")
        self.assertEqual(idx.resolve("发小红书").target, "https://creator.xiaohongshu.com/publish/publish")
        self.assertEqual(idx.resolve("小红书").target, "https://www.xiaohongshu.com")

    def test_mcp_desktop_explorer_inspect_and_open(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "pic.png").write_bytes(b"x")
            (p / "note.txt").write_text("hello xhs", encoding="utf-8")
            runner = DesktopRunner(FakeBackend(), planner=None, mode=ExecutionMode.DRY_RUN)
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "desktop_explorer", "arguments": {"action": "inspect", "path": str(p)}}},
            ]
            stdin = io.BytesIO((json.dumps(reqs[0]) + "\n").encode("utf-8"))
            stdout = io.BytesIO()
            cli.mcp_serve(runner, stdin=stdin, stdout=stdout)
            resp = json.loads(stdout.getvalue().decode("utf-8").splitlines()[0])
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["counts"]["images"], 1)
            self.assertEqual(payload["texts"][0]["preview"], "hello xhs")


class TestServerCoalescingAndLowRmsBleed(unittest.TestCase):
    def _make_svc(self, directory: Path):
        a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=True, no_aec=True,
                               out="test.wav", wav="", speed=1.15, threads=1, tts="matcha-zh-en")
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.init_state(a)
        svc.rec = None
        return svc

    def test_listen_coalesces_consecutive_fragments(self):
        with tempfile.TemporaryDirectory() as td:
            svc = self._make_svc(Path(td))
            now = time.time()
            svc.utter.put((now - 2.0, "帮我将我现在文件夹。"))
            svc.utter.put((now - 0.5, "把里面的发布包发到小红书。"))
            heard = svc.listen("opencode", timeout=1.0)
            self.assertEqual(heard, "帮我将我现在文件夹。 把里面的发布包发到小红书。")
            self.assertTrue(svc.utter.empty())

    def test_low_rms_english_bleed_filtered_but_normal_speech_kept(self):
        with tempfile.TemporaryDirectory() as td:
            svc = self._make_svc(Path(td))
            svc.listeners["opencode"] = 1
            # 极低音量（rms=0.005）视频漏音 "Yeah." 被过滤
            quiet_seg = np.full(1600, 0.005, np.float32)
            with mock.patch.object(server.engine, "transcribe", return_value="Yeah."):
                svc.got_speech(quiet_seg, 0.2)
            self.assertTrue(svc.utter.empty())
            # 正常音量（rms=0.05）说 "Okay." 正常保留
            loud_seg = np.full(1600, 0.05, np.float32)
            with mock.patch.object(server.engine, "transcribe", return_value="Okay."):
                svc.got_speech(loud_seg, 0.2)
            self.assertEqual(svc.utter.qsize(), 1)


if __name__ == "__main__":
    unittest.main()
