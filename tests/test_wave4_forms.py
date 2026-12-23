"""Wave 4 离线测试：极速语音打字 + 跨平台零大模型智能填表 + CLI / MCP 工具 + 安全护航。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop import cli, forms  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.instant import InstantRouter  # noqa: E402
from desktop.protocol import ElementTable, ExecutionMode, Platform, ScreenFrame, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


def _make_form_backend():
    """带完整注册表单（姓名、邮箱、电话、密码敏感框、提交按钮）的离线假后端。"""
    els = [
        UIElement(1, "edit", "Full Name", (100, 100, 300, 32)),
        UIElement(2, "edit", "Email Address", (100, 150, 300, 32)),
        UIElement(3, "edit", "Phone Number", (100, 200, 300, 32)),
        UIElement(4, "edit", "Password", (100, 250, 300, 32), sensitive=True),
        UIElement(5, "button", "Submit", (100, 310, 120, 36)),
    ]
    return FakeBackend(window_title="注册表单 - Chrome", process_name="chrome.exe", elements=els)


class TestInstantTypingAndNav(unittest.TestCase):
    def test_voice_typing_replace_and_nav_shortcuts(self):
        r = InstantRouter()
        m1 = r.route("输入 你好世界，这是一条测试消息！", Platform.WINDOWS)
        self.assertIsNotNone(m1)
        self.assertEqual(m1.dsl, ['type "你好世界，这是一条测试消息！"'])

        m2 = r.route("帮我输入 zhangsan@example.com", Platform.MACOS)
        self.assertEqual(m2.dsl, ['type "zhangsan@example.com"'])

        m3 = r.route("替换成 新的内容", Platform.WINDOWS)
        self.assertEqual(m3.dsl, ["press ctrl+a", "press backspace", 'type "新的内容"'])

        m4 = r.route("replace with hello", Platform.MACOS)
        self.assertEqual(m4.dsl, ["press cmd+a", "press backspace", 'type "hello"'])

        self.assertEqual(r.route("清空输入框", Platform.WINDOWS).dsl, ["press ctrl+a", "press backspace"])
        self.assertEqual(r.route("清空输入框", Platform.MACOS).dsl, ["press cmd+a", "press backspace"])
        self.assertEqual(r.route("下一项", Platform.WINDOWS).dsl, ["press tab"])
        self.assertEqual(r.route("上一项", Platform.WINDOWS).dsl, ["press shift+tab"])
        self.assertEqual(r.route("全选", Platform.MACOS).dsl, ["press cmd+a"])
        self.assertEqual(r.route("粘贴", Platform.WINDOWS).dsl, ["press ctrl+v"])
        self.assertEqual(r.route("换行", Platform.WINDOWS).dsl, ["press shift+enter"])


class TestFormParserAndPlanner(unittest.TestCase):
    def test_parse_form_utterance_variants(self):
        f1 = forms.parse_form_utterance("帮我填表：姓名张三，邮箱 zhangsan@example.com，电话 13800138000")
        self.assertEqual(f1, {"姓名": "张三", "邮箱": "zhangsan@example.com", "电话": "13800138000"})

        f2 = forms.parse_form_utterance("填表 姓名=李四 公司=白泽科技")
        self.assertEqual(f2, {"姓名": "李四", "公司": "白泽科技"})

        f3 = forms.parse_form_utterance("fill form name=Alice, email=alice@example.com")
        self.assertEqual(f3, {"name": "Alice", "email": "alice@example.com"})

        self.assertTrue(forms.wants_profile_fill("帮我用我的资料填表"))
        self.assertIsNone(forms.parse_form_utterance("打开浏览器"))

    def test_plan_form_fill_bilingual_and_skips_sensitive(self):
        els = _make_form_backend().elements()
        plan = forms.plan_form_fill(
            els,
            {"姓名": "张三", "邮箱": "zs@example.com", "手机": "13800138000", "密码": "secret123", "地址": "北京"},
            platform=Platform.WINDOWS,
            clear_first=True,
            submit=True,
        )
        self.assertEqual([m.element_id for m in plan.matched], [1, 2, 3])
        self.assertEqual(plan.skipped_sensitive, ["密码"])
        self.assertEqual(plan.unmatched, ["地址"])
        self.assertEqual(plan.submit_element_id, 5)
        self.assertIn('type "张三"', plan.dsl)
        self.assertIn('type "zs@example.com"', plan.dsl)
        self.assertNotIn('type "secret123"', plan.dsl)
        self.assertEqual(plan.dsl[-1], "click #5")

    def test_profile_loader_strips_sensitive_keys(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "profile.json"
            p.write_text(json.dumps({"姓名": "王五", "邮箱": "w@example.com", "password": "no", "验证码": "1234"}), encoding="utf-8")
            loaded = forms.load_profile(p)
            self.assertEqual(loaded, {"姓名": "王五", "邮箱": "w@example.com"})


class TestRunnerCliAndMcpForms(unittest.TestCase):
    def test_runner_type_text_and_safety_gate(self):
        b = FakeBackend()
        runner = DesktopRunner(b, planner=None, mode=ExecutionMode.DRIVE)
        rep = runner.type_text("hello world", replace=True, enter=True)
        self.assertTrue(rep.ok)
        self.assertTrue(rep.timing["zero_capture"])
        self.assertEqual([r.command.to_dsl() for r in rep.results], [f"press {'cmd' if sys.platform == 'darwin' else 'ctrl'}+a", "press backspace", 'type "hello world"', "press enter"])
        self.assertEqual(b.typed, ["hello world"])

        # L1 硬拒绝仍然拦截危险命令
        rep_bad = runner.type_text("sudo rm -rf /")
        self.assertTrue(any(r.status == "denied" for r in rep_bad.results))

    def test_runner_fill_form_zero_llm_and_submit_requires_confirm(self):
        b = _make_form_backend()
        runner = DesktopRunner(b, planner=None, mode=ExecutionMode.DRIVE, confirm=None)
        rep = runner.run("帮我填表：姓名张三，邮箱 a@b.com，电话 13800138000，密码 abc123 并提交")
        self.assertEqual(rep.route, "form")
        # 3 个普通字段执行成功（点击+全选+退格+打字），密码跳过，提交按钮因无确认回调被 L4 拦截
        self.assertEqual(b.typed, ["张三", "a@b.com", "13800138000"])
        self.assertTrue(any(r.status == "blocked" and r.command.verb == "click" for r in rep.results))
        self.assertEqual(rep.timing["form"]["skipped_sensitive"], ["密码"])

    def test_mcp_desktop_type_and_fill_form(self):
        b = _make_form_backend()
        runner = DesktopRunner(b, planner=None, mode=ExecutionMode.DRY_RUN)
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "desktop_type", "arguments": {"text": "测试打字", "replace": True, "mode": "dry-run"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "desktop_fill_form",
                        "arguments": {"fields": {"姓名": "张三", "邮箱": "a@b.com"}, "mode": "dry-run"}}},
        ]
        stdin = io.BytesIO(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"))
        stdout = io.BytesIO()
        cli.mcp_serve(runner, stdin=stdin, stdout=stdout)
        resps = {r["id"]: r["result"] for r in (json.loads(line) for line in stdout.getvalue().decode("utf-8").splitlines() if line.strip())}
        tool_names = [t["name"] for t in resps[1]["tools"]]
        self.assertIn("desktop_type", tool_names)
        self.assertIn("desktop_fill_form", tool_names)
        self.assertFalse(resps[2]["isError"])
        self.assertFalse(resps[3]["isError"])
        form_rep = json.loads(resps[3]["content"][0]["text"])
        self.assertEqual(form_rep["route"], "form")
        self.assertEqual(len(form_rep["timing"]["form"]["matched"]), 2)


if __name__ == "__main__":
    unittest.main()
