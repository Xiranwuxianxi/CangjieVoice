"""后台免打扰助理架构测试（键鼠独立 + UIA Pattern 后台直调 + 独立后台 CDP 浏览器，全离线）。

覆盖：
1. desktop/web_bg.py：RFC 6455 客户端掩码帧构造、站点别名解析、跨平台浏览器发现、DOM 语义匹配、
   多 <input type=file> 按 accept 匹配、高危网页点击拦截（发布/支付/删除）；
2. desktop/cli.py：MCP desktop_web 全动作分发（open/state/click/type/upload/scroll/status/close）与免打扰指令；
3. desktop/backends/windows.py + uia.py：background 模式优先尝试 UIA Pattern（Invoke/SetValue）实现零键鼠后台控制；
4. desktop/runner.py：用户键鼠活跃保护（input_guard_ms）在用户正在动鼠标/打字时自动拦下 drive 抢占，
   但不影响 background / dry-run 与用户空闲时的操作。
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop import cli, web_bg  # noqa: E402
from desktop.backends import uia, windows as win_backend  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.protocol import ActionCommand, ExecutionMode  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


class _BusyUserBackend(FakeBackend):
    def __init__(self, idle_ms: int):
        super().__init__()
        self._idle_ms = idle_ms
        self.calls = []

    def user_idle_ms(self):
        return self._idle_ms

    def execute(self, cmd, mode):
        self.calls.append((cmd.verb, mode))
        return super().execute(cmd, mode)


class _FakeBG:
    def __init__(self):
        self.calls = []

    def status(self):
        return {"running": True, "headless": True, "port": 9222, "profile": "/tmp/p", "browser_bin": "chrome"}

    def open(self, url, visible=None):
        self.calls.append(("open", url, visible))
        return {"ok": True, "url": web_bg.resolve_web_url(url), "headless": not bool(visible)}

    def state(self, limit=40):
        self.calls.append(("state", limit))
        return {"ok": True, "url": "https://creator.xiaohongshu.com/publish/publish", "elements": []}

    def click(self, query, allow_sensitive=False):
        self.calls.append(("click", query, allow_sensitive))
        if not allow_sensitive and web_bg.is_sensitive_web_action(query):
            return {"ok": False, "blocked": True, "error": "安全闸门拦截"}
        return {"ok": True, "matched": {"name": query}, "non_intrusive": True}

    def type_text(self, query, text, replace=True, enter=False):
        self.calls.append(("type", query, text, replace, enter))
        return {"ok": True, "chars": len(text), "non_intrusive": True}

    def upload(self, paths=None, folder=None, kind="media", limit=9, selector=None):
        self.calls.append(("upload", paths, folder, kind, limit, selector))
        return {"ok": True, "count": 2, "non_intrusive": True}

    def scroll(self, direction="down", amount=500):
        self.calls.append(("scroll", direction, amount))
        return {"ok": True, "direction": direction, "amount": amount}

    def close(self):
        self.calls.append(("close",))
        return {"ok": True, "closed": True}


class TestWebBackgroundEngine(unittest.TestCase):
    def test_ws_frame_masking_and_url_resolution(self):
        payload = b'{"id":1,"method":"Page.enable"}'
        frame = web_bg.build_ws_frame(payload, opcode=0x1, mask_key=b"\x01\x02\x03\x04")
        self.assertEqual(frame[0], 0x81)
        self.assertEqual(frame[1], 0x80 | len(payload))
        unmasked = bytes(b ^ frame[2 + (i & 3)] for i, b in enumerate(frame[6:]))
        self.assertEqual(unmasked, payload)

        self.assertEqual(web_bg.resolve_web_url("小红书发布页"), "https://creator.xiaohongshu.com/publish/publish")
        self.assertEqual(web_bg.resolve_web_url("example.com"), "https://example.com")
        self.assertEqual(web_bg.resolve_web_url("https://a.test/x"), "https://a.test/x")
        with self.assertRaises(web_bg.WebBGError):
            web_bg.resolve_web_url("")

    def test_dom_matching_file_input_choice_and_sensitive_guard(self):
        els = [
            {"idx": 1, "role": "button", "name": "上传图文", "placeholder": "", "selector": "#tab-img", "editable": False},
            {"idx": 2, "role": "textbox", "name": "", "placeholder": "填写标题会有更多赞哦", "selector": "input.title", "editable": True},
            {"idx": 3, "role": "button", "name": "发布笔记", "placeholder": "", "selector": "button.pub", "editable": False},
        ]
        self.assertEqual(web_bg._match_dom_element("#2", els)["selector"], "input.title")
        self.assertEqual(web_bg._match_dom_element("填写标题", els, prefer_editable=True)["idx"], 2)
        self.assertEqual(web_bg._match_dom_element("上传图文", els)["idx"], 1)

        file_inputs = [
            {"selector": "#vid", "accept": "video/mp4,.mov", "multiple": False},
            {"selector": "#img", "accept": "image/png,image/jpeg,.webp", "multiple": True},
        ]
        self.assertEqual(web_bg.choose_file_input_index(file_inputs, [Path("a.jpg"), Path("b.png")]), 1)
        self.assertEqual(web_bg.choose_file_input_index(file_inputs, [Path("clip.mp4")]), 0)

        self.assertTrue(web_bg.is_sensitive_web_action("发布笔记"))
        self.assertTrue(web_bg.is_sensitive_web_action("立即支付"))
        self.assertFalse(web_bg.is_sensitive_web_action("上传图文"))

    def test_find_browser_cross_platform(self):
        hit = web_bg.find_browser(
            platform_name="win32",
            env={"AV_BROWSER_BIN": r"C:\Custom\chrome.exe"},
            exists=lambda p: p == r"C:\Custom\chrome.exe",
        )
        self.assertEqual(hit, r"C:\Custom\chrome.exe")

        mac = web_bg.find_browser(
            platform_name="darwin",
            env={},
            exists=lambda p: "Google Chrome" in p,
            which=lambda _: None,
        )
        self.assertIn("Google Chrome", mac)

        lin = web_bg.find_browser(
            platform_name="linux",
            env={},
            exists=lambda _: False,
            which=lambda n: "/usr/bin/chromium" if n == "chromium" else None,
        )
        self.assertEqual(lin, "/usr/bin/chromium")

    def test_mcp_desktop_web_tool_dispatch(self):
        runner = DesktopRunner(FakeBackend(), planner=None, mode=ExecutionMode.DRY_RUN)
        fake_bg = _FakeBG()
        runner._bg_browser = fake_bg
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "desktop_web", "arguments": {"action": "open", "url": "小红书发布页"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "desktop_web", "arguments": {"action": "upload", "folder": "open", "kind": "images"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "desktop_web", "arguments": {"action": "type", "query": "标题", "text": "云端奶油烘焙屋"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "desktop_web", "arguments": {"action": "click", "query": "发布笔记"}}},
        ]
        stdin = io.BytesIO(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"))
        stdout = io.BytesIO()
        cli.mcp_serve(runner, stdin=stdin, stdout=stdout)
        resps = {m["id"]: m["result"] for m in (json.loads(l) for l in stdout.getvalue().decode("utf-8").splitlines() if l.strip())}
        self.assertFalse(resps[1]["isError"])
        self.assertEqual(json.loads(resps[1]["content"][0]["text"])["url"], "https://creator.xiaohongshu.com/publish/publish")
        self.assertTrue(json.loads(resps[2]["content"][0]["text"])["non_intrusive"])
        self.assertEqual(json.loads(resps[3]["content"][0]["text"])["chars"], 7)
        # 高危发布按钮默认拦截且不报工具崩错
        self.assertFalse(resps[4]["isError"])
        self.assertTrue(json.loads(resps[4]["content"][0]["text"])["blocked"])


class TestNonIntrusiveDesktopAndUIAPatterns(unittest.TestCase):
    def test_input_guard_blocks_drive_while_user_active_but_allows_background_and_idle(self):
        # 用户 200ms 前刚动过鼠标：drive 写操作被拦截，绝不抢鼠
        busy = _BusyUserBackend(idle_ms=200)
        runner = DesktopRunner(busy, planner=None, mode=ExecutionMode.DRIVE, confirm=lambda *_: True, input_guard_ms=1500)
        rep = runner.act("click 500 500", mode=ExecutionMode.DRIVE)
        self.assertEqual(rep.results[0].status, "blocked")
        self.assertIn("用户正在使用键鼠", rep.results[0].detail)
        self.assertEqual(rep.extra["user_active"]["idle_ms"], 200)
        self.assertEqual(busy.calls, [])

        # 同样的活跃状态，background 模式绝不被拦
        rep_bg = runner.act("click 500 500", mode=ExecutionMode.BACKGROUND)
        self.assertTrue(rep_bg.ok)
        self.assertEqual(len(busy.calls), 1)

        # 用户已空闲 3000ms：drive 允许执行
        idle = _BusyUserBackend(idle_ms=3000)
        runner_idle = DesktopRunner(idle, planner=None, mode=ExecutionMode.DRIVE, confirm=lambda *_: True, input_guard_ms=1500)
        rep_idle = runner_idle.act("click 500 500", mode=ExecutionMode.DRIVE)
        self.assertTrue(rep_idle.ok)
        self.assertEqual(len(idle.calls), 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows 后端")
    def test_windows_background_prefers_uia_patterns_before_postmessage(self):
        wb = win_backend.WindowsBackend(uia=False)
        fake_uia = mock.Mock()
        fake_uia.invoke_at.return_value = "UIA.Invoke"
        fake_uia.set_value_at.return_value = "UIA.SetValue"
        wb._uia = fake_uia
        with mock.patch.object(wb, "_ensure_watch"), \
             mock.patch.object(wb, "_precise_point", side_effect=lambda c: (c.x, c.y)), \
             mock.patch.object(wb, "_hwnd_at", side_effect=AssertionError("不应回退到 PostMessage")):
            d1 = wb._background(ActionCommand("click", x=300, y=400, button="left"))
            d2 = wb._background(ActionCommand("type", x=300, y=450, text="你好后台"))
        self.assertIn("UIA.Invoke", d1)
        self.assertIn("UIA.SetValue", d2)
        fake_uia.invoke_at.assert_called_once_with(300, 400)
        fake_uia.set_value_at.assert_called_once_with(300, 450, "你好后台")

    def test_uia_pattern_constants_and_non_intrusive_docs(self):
        self.assertEqual(uia.UIA_InvokePatternId, 10000)
        self.assertEqual(uia.UIA_ValuePatternId, 10002)
        self.assertEqual(uia.UIA_SelectionItemPatternId, 10010)
        self.assertEqual(uia.UIA_TogglePatternId, 10015)
        self.assertIn("desktop_web", cli.MCP_INSTRUCTIONS)
        self.assertIn("键鼠独立", cli.MCP_INSTRUCTIONS)
        skill = (ROOT / "skill" / "agent-voice" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("desktop_web", skill)
        self.assertIn("键鼠独立", skill)


if __name__ == "__main__":
    unittest.main()
