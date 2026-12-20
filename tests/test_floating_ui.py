"""悬浮窗 index.html 打字开关 / DOM 钩子 / 模式名 / JS 语法 离线测试。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "app" / "ui" / "index.html"
TAURI_CONF = ROOT / "app" / "src-tauri" / "tauri.conf.json"


def read_index() -> str:
    return INDEX.read_text(encoding="utf-8")


def extract_script(html: str) -> str:
    m = re.search(r"<script>(.*?)</script>", html, re.S)
    if not m:
        raise AssertionError("index.html 中找不到 <script>")
    return m.group(1)


class FloatingUiHooksTest(unittest.TestCase):
    def setUp(self):
        self.html = read_index()

    def test_required_ids_preserved(self):
        ids = [
            "setbtn", "mini", "chatbtn", "hist", "vol", "card", "orb", "who", "status", "badge",
            "cap", "volmute", "volico", "volpct", "modecap", "modeDirect", "modeExternal",
            "mute", "stop", "close", "drawer", "sid", "copy", "newsess", "log", "composer",
            "txt", "send", "chatclose",
        ]
        for element_id in ids:
            with self.subTest(id=element_id):
                self.assertIn(f'id="{element_id}"', self.html)

    def test_required_hooks_preserved(self):
        for needle in (
            'data-dir="SouthEast"', "startResizeDragging", "open_settings",
            'post("brain_mode"', "st.brain_mode", 'data-tauri-drag-region',
        ):
            with self.subTest(hook=needle):
                self.assertIn(needle, self.html)
        for direction in ("North", "South", "East", "West", "NorthWest", "NorthEast", "SouthWest", "SouthEast"):
            self.assertIn(f'data-dir="{direction}"', self.html)
        for cls in ("rz rz-n", "rz rz-s", "rz rz-e", "rz rz-w", "rz rz-nw", "rz rz-ne", "rz rz-sw", "rz rz-se"):
            self.assertIn(cls, self.html)

    def test_mode_names_without_parenthetical_annotation(self):
        self.assertIn("极速直连模式", self.html)
        self.assertIn("外部 Agent 模式", self.html)
        self.assertNotIn("外部 Agent 模式（", self.html)
        self.assertNotIn("外部 Agent 模式(", self.html)

    def test_offline_single_file_no_external_assets(self):
        self.assertNotIn("<link", self.html.lower())
        self.assertNotRegex(self.html, r"<script[^>]+src=")
        self.assertNotIn("https://", self.html)
        self.assertNotRegex(self.html, r"url\(\s*['\"]?https?://")

    def test_dimension_constants(self):
        for fragment in (
            "const DEFAULT_W = 392", "H_SMALL = 124", "H_CHAT = 180", "H_BIG = 432",
            "MINI_W = 240", "MINI_H = 74",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, self.html)


class TypingToggleTest(unittest.TestCase):
    def setUp(self):
        self.html = read_index()
        self.script = extract_script(self.html)

    def test_independent_state_and_toggle_functions(self):
        self.assertIn("let typingOpen = false, histOpen = false", self.script)
        self.assertIn("function setTyping(open", self.script)
        self.assertIn("function toggleTyping()", self.script)
        self.assertIn("setTyping(!typingOpen, true)", self.script)
        self.assertIn('$("chatbtn").onclick = toggleTyping', self.script)
        self.assertIn('$("hist").onclick = toggleHist', self.script)

    def test_card_classes_and_aria_pressed(self):
        self.assertIn('card.classList.toggle("typing-open", typingOpen)', self.script)
        self.assertIn('card.classList.toggle("hist-open", histOpen)', self.script)
        self.assertIn('card.classList.toggle("open", typingOpen || histOpen)', self.script)
        self.assertIn('cb.setAttribute("aria-pressed", typingOpen ? "true" : "false")', self.script)
        self.assertIn('aria-pressed="false"', self.html)

    def test_drawer_parts_show_independently(self):
        self.assertIn(".card:not(.hist-open) .dhead, .card:not(.hist-open) .log { display: none; }", self.html)
        self.assertIn(".card:not(.typing-open) .composer { display: none; }", self.html)
        self.assertIn(".card:not(.open) .drawer { display: none; }", self.html)

    def test_composer_close_button_and_escape(self):
        composer = re.search(r'<form class="composer" id="composer">(.*?)</form>', self.html, re.S)
        self.assertIsNotNone(composer)
        body = composer.group(1)
        self.assertIn('id="chatclose"', body)
        self.assertIn('type="button"', body)
        self.assertIn('$("chatclose").onclick = () => setTyping(false)', self.script)
        self.assertIn('if (e.key === "Escape")', self.script)
        self.assertIn("setTyping(false)", self.script)

    def test_mini_and_resize_linkage(self):
        self.assertIn("typingOpen = false;", self.script)
        self.assertIn("histOpen = false;", self.script)
        self.assertIn("if (h > 230 && !histOpen)", self.script)
        self.assertIn("h <= 145 && (histOpen || typingOpen)", self.script)
        self.assertIn("typingOpen ? H_CHAT", self.script)

    def test_browser_preview_toggles_classes_without_tauri(self):
        self.assertIn("if (!window.__TAURI__) {", self.script)
        self.assertIn("applyOpenClasses();", self.script)

    def test_js_syntax_with_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("未安装 node，跳过 JS 语法检查")
        with tempfile.TemporaryDirectory() as td:
            js = Path(td) / "floating.js"
            js.write_text(self.script, encoding="utf-8")
            r = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)


class TauriConfTest(unittest.TestCase):
    def setUp(self):
        self.conf = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
        self.win = self.conf["app"]["windows"][0]

    def test_window_flags(self):
        self.assertLessEqual(self.win["minWidth"], 240)
        self.assertLessEqual(self.win["minHeight"], 80)
        self.assertTrue(self.win["resizable"])
        self.assertTrue(self.win["transparent"])
        self.assertFalse(self.win["decorations"])
        self.assertTrue(self.win["alwaysOnTop"])
        self.assertEqual((self.win["width"], self.win["height"]), (392, 124))


if __name__ == "__main__":
    unittest.main()