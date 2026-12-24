"""电脑上的 agent：找得到、管得住、听得懂。用它们各自格式的输出，不真的启动。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import agents  # noqa: E402


def job(folder="/work"):
    return SimpleNamespace(folder=Path(folder), session="", doing="", files=[], said="", error="", hint="")


def feed(read, *lines, folder="/work"):
    t = job(folder)
    broke = [read(t, x if isinstance(x, str) else json.dumps(x)) for x in lines]
    return t, any(broke)


class Held(unittest.TestCase):
    """每一家开起来的参数：不能运行命令、出不了文件夹、不带插件。"""

    def args(self, kind, **kw):
        with mock.patch.object(agents, "_policy", lambda n: "rules.toml"):
            return agents.BY_ID[kind].call(["x"], agents.Need("/work", "规矩", **kw)).args

    def test_no_commands_no_plugins(self):
        a = self.args("claude")
        self.assertIn("--restricted", a)
        self.assertIn("--strict-mcp-config", a)
        self.assertNotIn("Bash", " ".join(a))
        a = self.args("codex")
        self.assertIn("features.shell_tool=false", a)
        self.assertIn("--ignore-user-config", a)
        self.assertEqual(a[a.index("--sandbox") + 1], "workspace-write")
        a = self.args("qwen")
        self.assertIn("--safe-mode", a)
        self.assertIn("run_shell_command", a[a.index("--exclude-tools") + 1].split(","))
        self.assertNotIn("run_shell_command", a[a.index("--core-tools") + 1])

    def test_web_only_when_told(self):
        self.assertIn("WebSearch", " ".join(self.args("claude")))
        self.assertNotIn("Web", " ".join(self.args("claude", web=False)))
        self.assertIn('web_search="disabled"', self.args("codex", web=False))
        self.assertNotIn("web_fetch", " ".join(self.args("qwen", web=False)))

    def test_looking_cannot_write(self):
        self.assertNotIn("Write", " ".join(self.args("claude", look=True)))
        a = self.args("codex", look=True)
        self.assertEqual(a[a.index("--sandbox") + 1], "read-only")
        self.assertNotIn("write_file", " ".join(self.args("qwen", look=True)))

    def test_gemini_rules_deny_first(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"AV_CONFIG_PATH": os.path.join(d, "config.json")}):
            rules = Path(agents._policy(agents.Need("/work", "", web=False, look=True))).read_text("utf-8")
        self.assertIn('toolName = "*"\ndecision = "deny"\npriority = 1', rules)
        for name in ("run_shell_command", "write_file", "web_fetch"):
            self.assertNotIn(name, rules)

    def test_resume(self):
        for kind in agents.BY_ID:
            self.assertIn("s-9", self.args(kind, session="s-9"))
            self.assertNotIn("s-9", self.args(kind))


class Hear(unittest.TestCase):
    def test_claude(self):
        t, broke = feed(agents.read_claude, {"type": "system", "session_id": "s-1"},
                        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "显卡"}}]}})
        self.assertEqual((t.session, t.doing, broke), ("s-1", "在查“显卡”", False))
        t, _ = feed(agents.read_claude, {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": os.path.realpath("/work/对比.md")}}]}},
                    {"type": "result", "subtype": "success", "result": "写好了"}, folder=os.path.realpath("/work"))
        self.assertEqual((t.files, t.said, t.doing), (["对比.md"], "写好了", "在写 对比.md"))
        t, _ = feed(agents.read_claude, {"type": "result", "subtype": "success", "is_error": True, "result": "Please run /login"})
        self.assertEqual((t.said, t.error), ("", "Please run /login"))

    def test_codex(self):
        t, broke = feed(agents.read_codex, {"type": "thread.started", "thread_id": "th-1"},
                        {"type": "item.completed", "item": {"type": "agent_message", "text": "我先查一下"}},
                        {"type": "item.completed", "item": {"type": "file_change", "status": "completed", "changes": [{"path": "a.md", "kind": "add"}, {"path": "b.md", "kind": "delete"}]}},
                        {"type": "item.completed", "item": {"type": "agent_message", "text": "好了"}})
        self.assertEqual((t.session, t.files, t.said, broke), ("th-1", ["a.md"], "好了", False))
        t, _ = feed(agents.read_codex, {"type": "turn.failed", "error": {"message": "usage limit"}})
        self.assertEqual(t.error, "usage limit")

    def test_gemini(self):
        t, _ = feed(agents.read_gemini, {"type": "init", "session_id": "g-1"}, {"type": "message", "role": "assistant", "content": "我来查", "delta": True},
                    {"type": "tool_use", "tool_name": "google_web_search", "parameters": {"query": "天气"}},
                    {"type": "message", "role": "assistant", "content": "明天", "delta": True}, {"type": "message", "role": "assistant", "content": "下雨", "delta": True},
                    {"type": "result", "status": "success"})
        self.assertEqual((t.session, t.said, t.doing), ("g-1", "明天下雨", "在查“天气”"))

    def test_running_a_command_is_caught(self):
        self.assertTrue(feed(agents.read_claude, {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}})[1])
        self.assertTrue(feed(agents.read_codex, {"type": "item.started", "item": {"type": "command_execution", "command": "ls"}})[1])
        self.assertTrue(feed(agents.read_gemini, {"type": "tool_use", "tool_name": "run_shell_command", "parameters": {}})[1])

    def test_files_outside_do_not_count(self):
        t, _ = feed(agents.read_codex, {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "/etc/hosts", "kind": "update"}, {"path": "../x.md", "kind": "add"}]}})
        self.assertEqual(t.files, [])

    def test_broken_lines(self):
        for kind in agents.KINDS:
            t, broke = feed(kind.read, "", "not json", "[1]", "null", "{}", "Error: not logged in")
            self.assertFalse(broke)
            self.assertEqual((t.said, t.hint), ("", "Error: not logged in"))


class Find(unittest.TestCase):
    def test_found_outside_the_path(self):
        """从桌面图标启动时 PATH 里没有它，也找得到。"""
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / ("codex.exe" if os.name == "nt" else "codex")
            exe.write_text("x", "utf-8")
            exe.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": ""}), mock.patch.object(agents, "places", lambda: [d]):
                self.assertEqual([os.path.normcase(p) for p in agents.locate(agents.BY_ID["codex"])], [os.path.normcase(str(exe))])
                self.assertEqual(agents.locate(agents.BY_ID["qwen"]), [])

    def test_names_as_heard(self):
        import re
        for said, who in (("claude code", "claude"), ("Cloud Code", "claude"), ("Codex", "codex"), ("codx", "codex"), ("千问", "qwen"), ("Gemini", "gemini")):
            self.assertEqual([k.id for k in agents.KINDS if re.fullmatch(k.heard, said, re.I)], [who])


if __name__ == "__main__":
    unittest.main()
