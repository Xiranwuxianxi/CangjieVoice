"""引导页 welcome.html：脚本没写错、几个阶段都在；让人念的每一句真的由本机接住；没成的、旁边视频里的话不打勾。纯离线。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import attention  # noqa: E402
import pc  # noqa: E402
from desktop import apps, spot  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from tests.test_short import Base, Page, page_runner  # noqa: E402

HTML = (ROOT / "app" / "ui" / "welcome.html").read_text("utf-8")
SCRIPT = re.search(r"<script>(.*?)</script>", HTML, re.S).group(1)
NAMES = re.search(r'const NAME = WIN \? "([^"]+)" : "([^"]+)"', SCRIPT).groups()      # 念名字那一步：Windows 上念哪个，别的系统念哪个
SAYS = re.findall(r'\{ say: (?:"([^"]+)"|NAME), .*?\bor: "([^"]+)"', SCRIPT)          # [(念什么，念名字那步是空的), 没理他时换成怎么说]


def node(code: str):
    return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20, check=True).stdout)


class PageTests(unittest.TestCase):
    def test_every_id_the_script_uses_is_there(self):
        ids = re.findall(r'\bid="([^"]+)"', HTML)
        self.assertEqual(len(ids), len(set(ids)))
        used = set(re.findall(r'(?:\$|put)\("([^"]+)"', SCRIPT))
        self.assertLessEqual(used, set(ids))

    def test_one_file_that_people_can_use_without_a_mouse(self):
        self.assertNotRegex(HTML, r'(?:src|href)="|@import|url\(')      # 不从别处拿东西
        self.assertIn("prefers-reduced-motion", HTML)
        self.assertIn(":focus-visible", HTML)
        for i in ("lead", "permMsg", "keyMsg", "modelMsg", "endMsg"):
            self.assertRegex(HTML, rf'id="{i}"[^>]*role="status"')
        self.assertRegex(HTML, r'class="live" role="status"')

    def test_the_run_the_way_out_and_the_restart(self):
        for s in ('action: "flow" }', 'action: "flow", on: false', "开关开着也没反应？点这里重来一次", 'f.step === "restart"', "const SLOW = 25;"):
            self.assertIn(s, SCRIPT)

    def test_no_key_has_a_way_on(self):
        self.assertRegex(HTML, r'<button id="laterGo">先不接')
        self.assertIn('call({ action: "later" })', SCRIPT)
        self.assertIn("!r.key.ok && !skip", SCRIPT)
        for how in ("权限和模型", "接模型", "点齿轮"):      # 三个系统各说各的：以后去哪接
            self.assertIn(how, SCRIPT.split('$("whereKey").textContent')[1].split("\n")[0])

    @unittest.skipUnless(shutil.which("node"), "没有 node")
    def test_the_line_on_the_ring_agrees_with_the_reason(self):
        """真实看到的：麦克风没声音，上面一行却写着“听得到，还不能动手”。"""
        ring = (ROOT / "app/ui/index.html").read_text("utf-8")
        line = next(x for x in ring.splitlines() if 's === "listening" && st.limit) t =' in x)
        for limit, says in (("麦克风一点声音都没有。", "听不见"), ("听得到，还没接模型：只会做简单的事", "在听，还没接模型"), ("听得到，还看不见屏幕：差“屏幕录制”", "听得到，还不能动手")):
            self.assertEqual(says, node(f'let t = "在听"; const s = "listening", st = {{ limit: {json.dumps(limit)} }}; {line} console.log(JSON.stringify(t))'))

    @unittest.skipUnless(shutil.which("node"), "没有 node")
    def test_script_has_no_syntax_error(self):
        r = subprocess.run(["node", "--check", "-"], input=SCRIPT, capture_output=True, text=True, timeout=20)
        self.assertEqual(0, r.returncode, r.stderr)


@unittest.skipUnless(shutil.which("node"), "没有 node")
class RingTests(unittest.TestCase):
    """最后一页：圆环在哪、要不要藏，拨了就存；没存上就拨回去。"""

    def flip(self, on: bool, ok: bool, where: str = "WIN"):
        cut = lambda a, b: SCRIPT[SCRIPT.index(a):SCRIPT.index(b, SCRIPT.index(a))]
        js = """const MAC = false, WIN = IS_WIN, el = {}, sent = []; const $ = (id) => el[id] ||= { checked: false }; const put = (id, t) => { $(id).textContent = t; };
globalThis.fetch = async (url, o) => { sent.push([url, o.method, JSON.parse(o.body)]); return { ok: IS_OK, json: async () => ({ ok: IS_OK }) }; };
""" + cut("let ringSet", "async function tick()") + cut("const BACK", '$("begin").onclick') + '$("hideRing").checked = IS_ON; $("hideRing").onchange().then(() => console.log(JSON.stringify([sent, $("hideRing").checked, $("endMsg").textContent])));'
        return node(js.replace("IS_WIN", json.dumps(where == "WIN")).replace("IS_OK", json.dumps(ok)).replace("IS_ON", json.dumps(on)))

    def test_the_switch_saves_at_once(self):
        self.assertIn("小圆环在屏幕左上角", HTML)
        sent, on, says = self.flip(True, True)
        self.assertEqual(sent, [["/api/settings", "PATCH", {"preferences": {"hide_ring": True}}]])
        self.assertTrue(on)
        self.assertIn("Ctrl、Alt 和空格", says)
        self.assertIn("再打开一次", self.flip(True, True, "Linux")[2])
        self.assertEqual(self.flip(False, True)[1:], [False, "好，它一直在桌面上。"])
        self.assertEqual(self.flip(True, False)[1:], [False, "没存上，等几秒再点一次。"])


@unittest.skipUnless(shutil.which("node"), "没有 node")
class TickTests(unittest.TestCase):
    """勾只给念对了、又真办成了的。"""

    @classmethod
    def setUpClass(cls):
        cls.js = 'const WIN = false;\n' + SCRIPT[SCRIPT.index("const NAME = "):SCRIPT.index("const marks = ")]

    def passed(self, at, heard, reply="", kind="", mixed=False):
        u = json.dumps({"heard": heard, "reply": reply, "kind": kind, "mixed": mixed})
        return node(f"{self.js}\nconsole.log(JSON.stringify(passed(TRIES[{at}], {u})))")

    def test_what_earns_a_tick(self):
        for at, heard, reply, kind in ((0, "你好。", attention.hello_reply("你好"), ""), (1, "现在几点了？", pc.run(pc.parse("现在几点了")), ""), (1, "仓颉，现在几点了", "下午 3 点整。", ""),
                                       (2, "打开系统设置。", "系统设置打开了。", "done"), (3, "外观。", "打开了。", "done"), (3, "点击外观", "点了「外观」。", "done")):
            with self.subTest(heard=heard):
                self.assertTrue(self.passed(at, heard, reply, kind))

    def test_what_does_not(self):
        for at, heard, reply, kind, mixed in (
                (0, "你好", "", "", False), (0, "大家好欢迎收看", "我在，你说。", "", False),
                (1, "现在几点了", "这个没弄成。", "failed", False), (1, "他们几点了还不来", "下午 3 点整。", "", False),
                (2, "打开系统设置", "这个没弄成。", "failed", False), (2, "打开系统设置", "", "", False), (2, "接下来打开系统设置给大家看", "系统设置打开了。", "done", False),
                (2, "打开系统设置", "微信打开了。", "done", True),      # 视频里那句还没办完，办成的是那一件
                (3, "外观", "点了，画面没变化。", "part", False), (3, "看一下外观设计", "打开了。", "done", False), (3, "外观", "打开了。", "done", True)):
            with self.subTest(heard=heard, reply=reply):
                self.assertFalse(self.passed(at, heard, reply, kind, mixed))


class PhraseTests(Base):
    """让第一次用的人念的话，一句都不能落空：先过“是不是对它说的”那一关，再由本机办，不问模型。"""

    def test_the_door_lets_every_line_in(self):
        self.assertEqual(4, len(SAYS))
        for name in NAMES:
            now = [1000.0]
            gate = attention.Gate(clock=lambda: now[0], seen=lambda: [name])
            gate.opened()
            for say, _or in SAYS:      # 照着顺序念，每句之间隔十几秒
                now[0] += 15
                v = gate.judge((say or name) + "。")
                self.assertTrue(v.ok, (say or name, v.why))
                gate.took(v.text, v.sure)
                now[0] += 2
                gate.replied("好了。")

    def test_the_other_wording_works_even_much_later(self):
        for i, (_say, other) in enumerate(SAYS):
            for name in NAMES:
                now = [1000.0]
                gate = attention.Gate(clock=lambda: now[0])
                gate.opened()
                now[0] += 30 if i == 0 else 600      # “你好”只在刚打开收音时应：引导页到 55 秒会重新开一次
                line = other + (name if other == "点击" else "")
                self.assertTrue(gate.judge(line).ok, line)

    def test_each_is_done_here(self):
        hello, clock, opens, name = (s for s, _ in SAYS)
        self.assertRegex(hello, attention._HELLO)
        self.assertEqual("time", pc.parse(clock).name)
        self.assertEqual("", name)
        for plat, sys_name in ((Platform.MACOS, "darwin"), (Platform.WINDOWS, "win32"), (Platform.LINUX, "linux")):
            self.assertTrue(apps.APP_ALIAS_TABLE[apps.norm_key(opens[2:])].get(sys_name), sys_name)
        for word in NAMES:
            self.assertEqual(word, spot.bare_label(word))
            for said in (word, "点击" + word):
                screen = Page("通用", word, "声音")
                runner, model = page_runner(screen)
                runner.run(said)
                self.assertEqual((["click"], []), ([x.split()[0] for x in screen.log], model.requests), said)

    def test_the_manual_lists_them_too(self):
        doc = (ROOT / "docs" / "EVERYDAY.zh-CN.md").read_text("utf-8")
        for s in (SAYS[1][0], "打开微信", "只念名字"):
            self.assertIn(s, doc)


if __name__ == "__main__":
    unittest.main()
