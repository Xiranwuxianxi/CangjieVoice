"""悬浮窗 index.html 打字开关 / DOM 钩子 / 模式名 / JS 语法 离线测试。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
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
            "setbtn", "chatbtn", "hist", "vol", "card", "orb", "who", "status", "badge",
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

    @unittest.skipUnless(shutil.which("node"), "没有 node")
    def test_words_hold_still_while_it_works(self):
        """一秒做好几步的时候，大字至少停一会儿才换，中间的跳过；做完那句话马上出来。"""
        js = extract_script(self.html)
        part = js[js.index("const CALM"):js.index("function caption(")]
        code = """let now = 0, jobs = [], shown = []; const performance = { now: () => now }, setTimeout = (f, ms) => jobs.push([now + ms, f]);
const el = { dataset: { kind: "wait" }, textContent: "正在做…" }, $ = () => el;
function caption(kind, text) { capNext = null; capAt = now; el.dataset.kind = kind; if (el.textContent !== text) shown.push(text); el.textContent = text; }
""" + part + """
for (let i = 0; i < 60; i++) { now = i * 100; jobs = jobs.filter(([t, f]) => t > now || (f(), false)); if (i % 3 === 0) calmly("plan", "第" + i); }
const busy = shown.length; calmly("plan", "还没换上的"); caption("agent", "做好了"); now += 5000; jobs.forEach(([, f]) => f());
console.log(JSON.stringify([busy, el.textContent]));"""
        out = subprocess.run(["node", "-"], input=code, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        busy, last = json.loads(out.stdout)
        self.assertLessEqual(busy, 4)      # 六秒里报了二十步
        self.assertGreaterEqual(busy, 3)
        self.assertEqual(last, "做好了")
        self.assertIn('case "plan": calmly(', js)

    def test_rests_as_a_bare_orb(self):
        self.assertIn('<div class="card rest" id="card"', self.html)      # 一打开就只有光球
        rule = re.search(r"\.card\.rest \.mid,[^{]*\{ display: none; \}", self.html)
        self.assertIsNotNone(rule)
        for part in (".mid", ".btns", ".ctrlbar", ".drawer", ".rz"):
            self.assertIn(part, rule.group(0))
        self.assertIn(".card.rest { width: 64px; height: 64px; background: none;", self.html)
        self.assertIn("inTurn(async () => { await place(false); await glass(false); })", self.html)

    def test_opens_on_hover_and_closes_after_leaving(self):
        script = extract_script(self.html)
        self.assertIn('document.addEventListener("pointermove"', script)
        self.assertIn("if (!expanded) return hovering();", script)
        self.assertIn('tw.call("pointer_inside")', script)
        self.assertIn("|| writing()", script)                              # 正在打字不收
        src = (ROOT / "app" / "src-tauri" / "src" / "main.rs").read_text("utf-8")
        self.assertRegex(src, r"generate_handler!\[\s*place,\s*pointer_inside\b")

    def test_windows_has_what_the_mac_has(self):
        """Windows 也有图标、快捷键；设置和更新是自己的窗口；× 只是收起来。两个系统用同一份 shell.rs。"""
        script, src = extract_script(self.html), ROOT / "app" / "src-tauri" / "src"
        self.assertIn("const TRAY = /Mac|Win/.test(navigator.platform)", script)
        for s in ('if (TRAY) shell("tray_state"', 'if (window.__TAURI__) window.__TAURI__.event.listen("tray"', 'case "update": if (TRAY)', 'if (TRAY) shell("open_page", { name: "settings" })',
                  "return TRAY ? collapse() : quit();", "收起（退出在任务栏右下角的图标里）"):
            self.assertIn(s, script)
        main, shell = (src / "main.rs").read_text("utf-8"), (src / "shell.rs").read_text("utf-8")
        for f in ("tray_state", "open_page", "close_page"):
            self.assertRegex(main, rf'#\[cfg\(any\(windows, target_os = "macos"\)\)\]\s*shell::{f}\b')
        for s in ("Ctrl+Alt+空格", "⌃⌥空格", "Modifiers::CONTROL | Modifiers::ALT", '"接模型…"', "被别的软件占着"):
            self.assertIn(s, shell)
        self.assertIn("同时按 Ctrl、Alt 和空格", (ROOT / "app/ui/welcome.html").read_text("utf-8"))

    def test_ring_is_whole_after_the_display_scale_changes(self):
        self.assertRegex(self.html, r"if \(TRAY && !MAC\) tauriWin\(\)\.win\.onScaleChanged\(.*place\(expanded\)")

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
        for fragment in ("BALL = 64", "DEFAULT_W = 400", "agentvoice.winSize.v3"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, self.html)


class TypingToggleTest(unittest.TestCase):
    def setUp(self):
        self.html = read_index()
        self.script = extract_script(self.html)

    def test_independent_state_and_toggle_functions(self):
        self.assertIn("let typingOpen = false, histOpen = ", self.script)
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

    def test_browser_preview_works_without_tauri(self):
        self.assertIn("if (!tw) {", self.script)
        self.assertIn("applyOpenClasses();", self.script)

    def test_js_syntax_with_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("未安装 node，跳过 JS 语法检查")
        r = subprocess.run(
            [node, "--check", "-"], input=self.script, encoding="utf-8", capture_output=True, timeout=30,
        )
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
        self.assertEqual((self.win["width"], self.win["height"]), (64, 64))


if __name__ == "__main__":
    unittest.main()
