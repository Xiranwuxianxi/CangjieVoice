"""宿主 Agent 免 Key 驱动：desktop_status 不再误导要求 DEEPSEEK_API_KEY；desktop_run 未命中快通道时结构化交接；
文档 / SKILL.md / MCP_INSTRUCTIONS / 配置页写明免 Key。全部离线，不碰真实鼠标键盘、不联网。"""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop import cli  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import UIElement  # noqa: E402
from desktop.runner import HANDOFF_NEXT, DesktopRunner  # noqa: E402

NO_KEY_ENV = {k: v for k, v in os.environ.items() if k not in ("DEEPSEEK_API_KEY", "AV_PROVIDER")}


def _notepad_backend(elements=None):
    # 记事本前台：“刷新”等浏览器口令不会命中快通道
    return FakeBackend(platform="windows", process_name="notepad.exe", window_title="无标题 - 记事本",
                       elements=elements)


class TestStatusAgentNative(unittest.TestCase):
    def status(self, planner):
        r = DesktopRunner(FakeBackend(platform="windows"), planner, mode="dry-run")
        with mock.patch.object(cli.CangjieVoiceBridge, "alive", return_value=False), \
                mock.patch.dict(os.environ, NO_KEY_ENV, clear=True):
            return cli.status_payload(r)

    def test_no_planner_declares_agent_native_without_key(self):
        st = self.status(None)
        p = st["planner"]
        self.assertEqual(p["mode"], "agent_native")
        self.assertIs(p["key_required"], False)
        self.assertIs(p["configured"], False)
        self.assertIn("免配 API Key", p["note"])
        self.assertIn("desktop_click_element", p["recommended_tools"])
        blob = json.dumps(st, ensure_ascii=False)
        self.assertNotIn("DEEPSEEK_API_KEY", blob)
        self.assertNotIn("只有快通道可用", blob)
        self.assertNotIn("api_key", p)
        # 兼容字段仍在
        for k in ("version", "mode_default", "modes", "backend", "voice_bus", "virtual_cursor"):
            self.assertIn(k, st)

    def test_configured_planner_unchanged(self):
        p = self.status(FakePlanner())["planner"]
        self.assertNotEqual(p.get("mode"), "agent_native")


class TestRunHandoff(unittest.TestCase):
    def test_no_planner_no_instant_returns_structured_handoff(self):
        b = _notepad_backend()
        rep = DesktopRunner(b, None, mode="drive").run("帮我在搜索里查一下明天天气")
        self.assertEqual(rep.route, "none")
        self.assertEqual(b.log, [])                    # 没有执行任何动作
        self.assertFalse(rep.ok)                       # 安全语义：不让调用方误以为已完成
        self.assertTrue(rep.errors)
        self.assertNotIn("DEEPSEEK_API_KEY", " ".join(rep.errors))
        h = rep.extra["handoff"]
        self.assertIs(h["key_required"], False)
        self.assertEqual(h["foreground"], {"title": "无标题 - 记事本", "process": "notepad.exe"})
        self.assertEqual(h["next"], HANDOFF_NEXT)
        self.assertIn("无需配置额外 API Key", h["next"])
        ids = [c["id"] for c in h["candidates"]]
        self.assertTrue(ids)
        self.assertEqual(ids[0], 1)                    # “搜索”最相关，排第一
        self.assertNotIn(4, ids)                       # 敏感控件（密码）绝不交出
        self.assertLessEqual(len(ids), 5)
        self.assertEqual(len(ids), len(set(ids)))
        for c in h["candidates"]:
            self.assertEqual(set(("id", "ref", "role", "name")) - set(c), set())
        d = rep.to_dict()
        self.assertIn("handoff", d)
        json.dumps(d, ensure_ascii=False)

    def test_handoff_falls_back_to_visible_candidates(self):
        els = [UIElement(i, "button", f"按钮{i}", (10 * i, 10, 8, 8)) for i in range(1, 9)]
        rep = DesktopRunner(_notepad_backend(els), None).run("zzqq")
        cands = rep.extra["handoff"]["candidates"]
        self.assertEqual([c["id"] for c in cands], [1, 2, 3, 4, 5])

    def test_planner_still_used_when_configured(self):
        rep = DesktopRunner(FakeBackend(platform="windows"), FakePlanner()).run("search 天气")
        self.assertEqual(rep.route, "planner")
        self.assertNotIn("handoff", rep.extra)

    def test_mcp_desktop_run_handoff_not_error(self):
        r = DesktopRunner(_notepad_backend(), None, mode="dry-run")
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "desktop_run", "arguments": {"text": "把第三封邮件标为已读"}}}]
        out = io.BytesIO()
        cli.mcp_serve(r, stdin=io.BytesIO((json.dumps(reqs[0], ensure_ascii=False) + "\n").encode("utf-8")),
                      stdout=out)
        msg = json.loads(out.getvalue().decode("utf-8").splitlines()[0])
        self.assertFalse(msg["result"]["isError"])
        body = json.loads(msg["result"]["content"][0]["text"])
        self.assertEqual(body["route"], "none")
        self.assertIn("candidates", body["handoff"])
        self.assertIs(body["handoff"]["key_required"], False)

    def test_cli_print_report_shows_handoff(self):
        rep = DesktopRunner(_notepad_backend(), None).run("把第三封邮件标为已读")
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            cli._print_report(rep, as_json=False)
        txt = buf.getvalue()
        self.assertIn("交接：", txt)
        self.assertIn("候选控件：", txt)
        self.assertNotIn("错误：", txt)


class TestDocsDeclareNoKey(unittest.TestCase):
    def test_mcp_instructions_and_tool_descriptions(self):
        ins = cli.MCP_INSTRUCTIONS
        self.assertIn("免配任何 API Key", ins)
        self.assertIn("agent_native", ins)
        self.assertIn("handoff", ins)
        self.assertNotIn("desktop_run 需要配置内置模型", ins)
        tools = {t["name"]: t for t in cli.MCP_TOOLS}
        run_desc = tools["desktop_run"]["description"]
        self.assertIn("免配 API Key", run_desc)
        self.assertIn("handoff", run_desc)
        self.assertNotIn("DeepSeek", run_desc)
        self.assertIn("agent_native", tools["desktop_status"]["description"])

    def test_skill_md(self):
        s = (ROOT / "skill" / "agent-voice" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("免配任何 API Key", s)
        self.assertIn("agent_native", s)
        self.assertIn("handoff", s)
        self.assertNotIn("`desktop_run` 需要内置模型", s)

    def test_readme(self):
        s = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertIn("免配任何 Key", s)
        self.assertIn("http://127.0.0.1:8765/settings", s)
        self.assertIn("smart_ack", s)
        self.assertNotIn("`DEEPSEEK_API_KEY`（必需）", s)
        self.assertNotIn("没有 Key 时只有快通道可用", s)

    def test_settings_page_says_optional(self):
        html = (ROOT / "app" / "ui" / "settings.html").read_text(encoding="utf-8")
        self.assertIn('id="noKeyNote"', html)
        self.assertIn("无需在此配置任何 Key", html)
        self.assertIn("可选增强", html)

    def test_no_misleading_key_hint_in_code(self):
        for rel in ("desktop/cli.py", "desktop/runner.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("只有快通道可用", src, rel)
            self.assertNotIn("设置 DEEPSEEK_API_KEY 或使用 --fake", src, rel)



class TestOneStepStart(unittest.TestCase):
    """“启动 CangjieVoice”一步到位：直接 voice_reply 拉起服务并进入语音循环，不再只 voice_say 后文字反问。"""

    def test_av_mcp_instructions(self):
        import av
        ins = av.MCP_INSTRUCTIONS
        self.assertIn("一步到位启动", ins)
        for word in ("启动 CangjieVoice", "打开 CangjieVoice", "开语音", "开始语音", "语音模式"):
            self.assertIn(word, ins)
        self.assertIn("禁止只调 voice_say 或 voice_status", ins)
        self.assertIn('voice_reply(text="CangjieVoice 已启动，直接说就行。")', ins)
        self.assertIn("持续语音对话循环", ins)

    def test_av_tool_descriptions(self):
        import av
        tools = {t["name"]: t for t in av.MCP_TOOLS}
        reply = tools["voice_reply"]["description"]
        self.assertIn("自动拉起悬浮窗和语音服务", reply)
        self.assertIn("一步到位启动", reply)
        say = tools["voice_say"]["description"]
        self.assertIn("启动请直接用 voice_reply", say)

    def test_skill_md_one_step(self):
        s = (ROOT / "skill" / "agent-voice" / "SKILL.md").read_text(encoding="utf-8")
        front = s.split("---", 2)[1]
        for word in ("启动 CangjieVoice", "打开 CangjieVoice", "开启语音", "开语音", "打开语音"):
            self.assertIn(word, front)
        self.assertIn("一步到位启动", s)
        self.assertIn('voice_reply("CangjieVoice 已启动，你说吧。")', s)
        self.assertIn("禁止只启动服务然后文字反问用户", s)

    def test_readme_one_step(self):
        s = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertIn("启动 CangjieVoice", s)
        self.assertIn("不需要先启动再另说“开始语音”", s)


if __name__ == "__main__":
    unittest.main()
