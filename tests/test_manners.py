"""跟人一起干活的分寸：改一个词只改那个词、拿不准摆候选、反复不成就停手、收尾分得清、按钮和打字失败不闷着。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fast_chat  # noqa: E402
import manners  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402
from desktop import phonetic, steps  # noqa: E402
from desktop.protocol import ActionCommand  # noqa: E402

SOUND = dict(zip("王威伟为李琳林四斯灵青茶山艾爱府抚", "wang wei wei wei li lin lin si si ling qing cha shan ai ai fu fu".split()))


def done(verb="click", **kw):
    return SimpleNamespace(status="executed", detail="", command=ActionCommand(verb=verb, **kw))


def report(*results, say="好了。", ok=True, stopped=False, **extra):
    return SimpleNamespace(ok=ok, results=list(results), executed=len(results), done=say, errors=[], stopped=stopped, route="planner", rounds=1, extra=extra, timing={})


class Brain(unittest.TestCase):
    """真的大脑，只把“动手的那只手”换成假的。"""

    def setUp(self):
        p = mock.patch.object(phonetic, "table", return_value=SOUND)
        p.start()
        self.addCleanup(p.stop)
        self.now, self.ran, self.said, self.ends, self.plans, self.asked = [100.0], [], [], [], [], []
        self.runner = mock.Mock(spec=["run", "dialogue", "cancel", "backend", "awaiting", "_msg_last", "_msg_ask", "router"])
        self.runner.awaiting.return_value, self.runner._msg_last, self.runner._msg_ask = False, None, None
        self.next = [report(done(x=1, y=1, label="按钮"))]
        self.runner.run.side_effect = lambda t, **k: (self.ran.append(t.rsplit("当前用户要求：", 1)[-1]), self.next.pop(0) if len(self.next) > 1 else self.next[0])[1]
        cfg = fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m")
        self.b = fast_chat.FastVoiceBrain(cfg, desktop_runner=self.runner, clock=lambda: self.now[0], control_fn=lambda a, v: (self.asked.append((a, v)), {})[1])
        self.b.on_outcome = lambda kind, note="", choices=(): self.ends.append((kind, note, [c["label"] for c in choices]))
        self.b.on_plan = lambda text, effect="": self.plans.append(text)
        self.b._known_app = lambda name: False
        mock.patch.object(fast_chat.converse, "route", side_effect=lambda t, *a, **k: "act").start()
        self.addCleanup(mock.patch.stopall)

    def say(self, text, typed=False):
        self.now[0] += 3
        self.b.typed = typed
        return self.b.handle_turn(text, lambda t, *a: self.said.append(t) or {})


class Fixing(Brain):
    def test_only_the_wrong_part_changes(self):
        for task, said, want in (("给王伟发消息说我八点到", "不是王伟，是王威", "给王威发消息说我八点到"),
                                 ("给王伟发消息说我八点到", "不对，是九点", "给王伟发消息说我九点到"),
                                 ("打开第三个标签页", "我说的是第四个", "打开第四个标签页"),
                                 ("打开青茶山爱抚的主页", "我说的是灵茶山艾府", "打开灵茶山艾府的主页"),
                                 ("打开微信", "不对，是计算器", "打开计算器")):
            self.assertEqual(manners.fix(task, said, SOUND).task, want, said)

    def test_other_talk_is_not_a_correction(self):
        for said in ("不是", "这是不是真的", "我说的是这个", "不是让你打开它，是让你关掉它", "不是很好", "打开第四个"):
            self.assertIsNone(manners.fix("打开第三个标签页", said, SOUND), said)

    def test_the_rest_of_the_message_is_kept(self):
        self.say("给王伟发消息说我到楼下了")
        self.say("不是王伟是王威")
        self.assertEqual(self.ran, ["给王伟发消息说我到楼下了", "给王威发消息说我到楼下了"])
        self.assertIn("只改这一处：王威", self.plans)

    def test_already_sent_is_said_and_asked(self):
        self.next = [report(done(verb="press", keys=("enter",)), say="发给王伟了。", message={"ok": True, "app": "qq"})]
        self.say("给王伟发消息说我到了")
        self.say("不是王伟是王威")
        self.assertEqual(len(self.ran), 1)
        self.assertRegex(self.said[-1], r"已经发给王伟了.*再发给王威吗")
        self.say("是的")
        self.assertEqual(self.ran[-1], "给王威发消息说我到了")

    def test_same_sound_asks_him_to_write_it(self):
        self.say("给王威发消息说我到了")
        self.say("不是王伟是王威")
        self.assertEqual(len(self.ran), 1)
        self.assertIn(("ask_name", "王威"), self.asked)

    def test_a_changed_time_replaces_the_reminder(self):
        import tempfile

        import reminders
        with tempfile.TemporaryDirectory() as d:
            r = reminders.Reminders(Path(d) / "r.json")
            r.handle("明天早上八点提醒我开会")
            self.assertTrue(r.take_back())
            r.handle("明天早上九点提醒我开会")
            self.assertEqual(len(r.items), 1)
            self.assertFalse(reminders.Reminders(Path(d) / "none.json").take_back())


class Choosing(Brain):
    def test_not_found_offers_what_is_near(self):
        self.b.on_screen = ("灵茶山艾府视频专辑 - 哔哩哔哩", "设置", "关闭")
        self.next = [report(say="没找到青茶山爱府。")]
        with mock.patch.object(self.b, "_sounds_like", side_effect=lambda t: (t, "", "")):
            self.say("看看青茶山爱府")
        self.assertEqual(self.said[-1], "没看到「青茶山爱府」。是「灵茶山艾府视频专辑」吗？")
        self.assertEqual(self.ends[-1], ("ask", "", ["是", "不是"]))
        self.say("是的")
        self.assertEqual(self.ran[-1], "看看灵茶山艾府视频专辑")
        self.assertEqual(manners.near("李琳", ["李林", "设置", "王林"], SOUND), ["李林"])
        self.assertEqual(manners.near("微博", ["关闭", "计算器"], SOUND), [])

    def test_answer_goes_back_into_the_whole_sentence(self):
        for answer, want in (("第二个", "看一下李林林的主页"), ("李林", "看一下李林的主页"), ("后面那个", "看一下李林林的主页")):
            self.b._pick = (self.now[0], "看一下李琳的主页", "李琳", ["李林", "李林林"])
            if answer == "李林":
                self.b._pick = (self.now[0], "看一下李琳的主页", "李琳", ["李林", "王林林"])
            self.say(answer)
            self.assertEqual(self.ran[-1], want)

    def test_none_of_them_keeps_the_task(self):
        self.b._pick = (self.now[0], "看一下李琳的主页", "李琳", ["李林", "王林"])
        self.say("都不是")
        self.assertEqual(self.ran, [])
        self.assertIn("叫什么", self.said[-1])
        self.say("赵灵")
        self.assertEqual(self.ran, ["看一下赵灵的主页"])

    def test_buttons_match_the_question(self):
        self.next = [report(say="是要打开「微信」还是「QQ」？")]
        self.say("把那个聊天的打开")
        self.assertEqual(self.ends[-1], ("ask", "", ["微信", "QQ"]))
        self.next = [report(say="要我点「发布」吗？")]
        self.say("把这篇弄好放上去")
        self.assertEqual(self.ends[-1], ("ask", "", ["是", "不是"]))

    def test_something_else_is_not_an_answer(self):
        self.b._pick = (self.now[0], "看一下李琳的主页", "李琳", ["李林", "王林"])
        self.say("把窗口往左边挪一挪")
        self.assertEqual(self.ran, ["把窗口往左边挪一挪"])


class GivingUp(Brain):
    def test_stops_after_three_and_says_where(self):
        self.next = [report(say="点了没反应，没点开。")]
        for _ in range(3):
            self.say("点一下右上角的蓝色按钮")
        self.assertEqual(len(self.ran), 3)
        self.say("点一下右上角的蓝色按钮")
        self.assertEqual(len(self.ran), 3)      # 第四次不再折腾
        self.assertRegex(self.said[-1], "三次都没成.*先停手.*卡在.*没")
        self.assertEqual((self.ends[-1][0], self.ends[-1][2]), ("yours", ["我来点", "打字写", "再试一次"]))
        self.say("再试一次")
        self.assertEqual(self.ran[-1], "点一下右上角的蓝色按钮")


class Endings(Brain):
    def test_each_ending_has_its_own_name(self):
        for reply, acted, want in (("微信打开了。", True, "done"), ("没找到这个人。", False, "failed"), ("打开了，没找到这个人。", True, "part"),
                                   ("要先登录才行，你登一下。", True, "yours"), ("要哪一个？", False, "ask"), ("今天挺冷的。", False, "")):
            self.assertEqual(manners.judge(reply, acted), want, reply)
        self.assertEqual(manners.judge("", True, stopped=True), "stopped")

    def test_stopping_says_what_is_kept(self):
        self.next = [report(done(verb="open", text="微信"), done(verb="type", text="你好"), stopped=True)]
        self.say("给王伟写一句你好")
        kind, note, _ = self.ends[-1]
        self.assertEqual(kind, "stopped")
        self.assertRegex(note, "打开了「微信」.*留着没动")
        self.b._halted = self.now[0] + 2
        self.say("停")
        self.assertRegex(self.said[-1], "^停了。已经打开了「微信」.*撤销")

    def test_nothing_done_yet_is_said_so(self):
        self.next = [report(stopped=True)]
        self.say("把这篇文章翻译一下贴到旁边")
        self.assertEqual(self.ends[-1][:2], ("stopped", "还没动手"))


class Before(unittest.TestCase):
    def test_says_when_it_touches_what_he_is_doing(self):
        for cmd, want in ((ActionCommand(verb="open", text="微信"), "会切换窗口"), (ActionCommand(verb="type", text="你好"), "会改动眼前的内容"),
                          (ActionCommand(verb="press", keys=("cmd", "v")), "会改动眼前的内容"), (ActionCommand(verb="close", text="w1"), "会关掉它"),
                          (ActionCommand(verb="scroll", direction="down"), ""), (ActionCommand(verb="click", x=1, y=1), "")):
            self.assertEqual(steps.effect(cmd), want, cmd.to_dsl())

    def test_announced_before_it_happens(self):
        from desktop.backends.fake import FakeBackend
        from desktop.deepseek import FakePlanner
        from desktop.protocol import Platform
        from desktop.runner import DesktopRunner
        order, screen = [], FakeBackend(1400, 900, platform=Platform.MACOS, process_name="Safari", window_title="x", elements=[])
        screen._apply = lambda cmd, mode: (order.append("做"), "ok")[1]
        r = DesktopRunner(screen, planner=FakePlanner(['open "微信"\n', 'done "好了"\n']), mode="drive", input_guard_ms=0, max_rounds=2, confirm=lambda *_: True)
        r.on_plan = lambda text, effect: order.append((text, effect))
        r.run("帮我把那个聊天软件弄出来")
        self.assertEqual(order[:2], [("打开微信", "会切换窗口"), "做"])


class Hearing(unittest.TestCase):
    """“在听”和“会动手”是两回事。"""

    def service(self, mode="direct", alive=True, listeners=None, ep=None):
        s = server.VoiceService.__new__(server.VoiceService)
        s.listeners, s.a = listeners or {}, SimpleNamespace(no_mic=False)
        s.settings = SimpleNamespace(get=lambda _: {}, endpoint_for=lambda _: ep if ep is not None else {"base_url": "x", "model": "m", "api_key": "k"})
        s._is_direct_mode, s._direct_brain_alive = lambda: mode == "direct", lambda: alive
        return s

    def test_says_when_it_hears_but_cannot_act(self):
        ok = {"mic": True, "ax": True, "screen": True}
        with mock.patch.object(server.first_run, "permissions", return_value=ok), mock.patch.object(server.sys, "platform", "darwin"):
            self.assertEqual(self.service().limit(), "")
            self.assertIn("没有程序", self.service("external").limit())
            self.assertEqual(self.service("external", listeners={"codex": 1}).limit(), "")
            self.assertIn("没在运行", self.service(alive=False).limit())
            self.assertIn("没接模型", self.service(ep={}).limit())
            chose = self.service(ep={})
            with mock.patch.object(server.first_run, "later", return_value=True):
                self.assertEqual(chose.limit(), "")      # 他自己选了先不接：不天天念叨
        with mock.patch.object(server.first_run, "permissions", return_value={**ok, "ax": False}), mock.patch.object(server.sys, "platform", "darwin"):
            self.assertIn("辅助功能", self.service().limit())


@unittest.skipUnless(shutil.which("node"), "没有 node")
class Window(unittest.TestCase):
    """悬浮窗里的按钮和打字：服务点头了才算，失败了字还在、说得出原因。"""

    def run_js(self, reply: str, job: str) -> dict:
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        cut = lambda a, b: html[html.index(a):html.index(b, html.index(a))]
        code = """
const el = {}, $ = (id) => el[id] ||= { value: "", textContent: "", placeholder: "", focus() {}, classList: { add() {}, remove() {}, toggle() {} } };
const API = "", MAC = false, LINGER = 1, log = []; let st = { muted: false, brain_mode: "direct" }, holdAt = 0, coach = 0, dragged = false, openBy = "hover";
const caption = (k, t) => log.push([k, t]), peek = () => {}, expand = () => {}, render = () => {}, orb = {};
globalThis.fetch = async () => { REPLY };
""".replace("REPLY", reply) + cut("async function ask(", "function connect() {") + cut("async function toggleMute()", "orb.onclick") + cut("const TYPE_HINT", "// 问你的时候") + cut('$("stop").onclick', '$("volmute")') \
            + "(async () => { " + job + ' })().then((x) => console.log(JSON.stringify({ log, st, text: $("txt").value, x: x ?? null })));'
        out = subprocess.run(["node", "-"], input=code, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    OK = 'return { ok: true, status: 200, json: async () => ({ ok: true, muted: true, stopped: { talking: true } }) }'
    BAD = 'return { ok: false, status: 503, json: async () => ({ error: "语音模型还没下好" }) }'
    DEAD = 'throw new TypeError("fetch failed")'
    TYPE = '$("txt").value = "晚点到"; await sendText();'

    def test_typed_words_survive_a_failure(self):
        r = self.run_js(self.BAD, self.TYPE)
        self.assertEqual(r["text"], "晚点到")
        self.assertIn("语音模型还没下好", r["log"][-1][1])
        r = self.run_js(self.DEAD, self.TYPE)
        self.assertEqual(r["text"], "晚点到")
        self.assertIn("没连上", r["log"][-1][1])
        self.assertEqual(self.run_js(self.OK, self.TYPE)["text"], "")      # 服务接住了才清空

    def test_a_button_that_failed_says_so(self):
        r = self.run_js(self.DEAD, "await toggleMute();")
        self.assertFalse(r["st"]["muted"])
        self.assertEqual(r["log"][-1][0], "err")
        self.assertTrue(self.run_js(self.OK, "await toggleMute();")["st"]["muted"])
        self.assertRegex(self.run_js('return { ok: true, status: 200, json: async () => ({ error: "无效" }) }', 'await post("volume", 9);')["log"][-1][1], "没生效.*无效")

    def test_stop_says_what_it_stopped(self):
        self.assertIn("不念了", self.run_js(self.OK, 'await $("stop").onclick();')["log"][-1][1])

    def test_mode_changes_only_when_the_service_says_so(self):
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        body = html[html.index('const v = b.dataset.v;\n    if (st.brain_mode === v) return;'):]
        body = body[:body.index("\n  };\n});")]
        self.assertLess(body.index('post("brain_mode", v).then'), body.index("st = { ...st"))
        self.assertIn("if (!r) return;", body)

    def hover(self, steps: list) -> list:
        """steps：[(多少毫秒, 鼠标在不在, 这时候发生的事)]，网页一次鼠标移动的消息都没收到。返回每次展开的时刻。"""
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        cut = lambda a, b: html[html.index(a):html.index(b, html.index(a))]
        code = """
let clock = 1, at = false, expanded = false, grab = null; const opened = [], document = { hidden: false }, performance = { now: () => clock };
const inside = async () => at, expand = () => { expanded = true; opened.push(clock); }, close = () => { away = false; onSince = 0; expanded = false; };
""" + cut("const DWELL", "\n") + "\n" + cut("let busy", "\n") + "\n" + cut("async function hovering()", "setInterval(") + """
(async () => { for (const [ms, on, job] of STEPS) { at = on; eval(job); for (const end = clock + ms; clock < end; clock += 150) if (!expanded) await hovering(); }
  console.log(JSON.stringify(opened)); })();""".replace("STEPS", json.dumps(steps))
        out = subprocess.run(["node", "-"], input=code, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_opens_after_a_second_on_it_whatever_else_goes_on(self):
        """真实反馈：要停稳了、等它忙完再放上去才展开，很难受。鼠标在上面满 1 秒就展开，不用点。"""
        (when,) = self.hover([[600, False, ""], [3000, True, ""]])
        self.assertTrue(1000 <= when - 600 <= 1500, when)
        self.assertEqual(self.hover([[700, True, ""], [600, False, ""], [700, True, ""]]), [])      # 只是路过
        self.assertEqual(self.hover([[3000, True, "grab = [1, 1]"]]), [])
        self.assertEqual(self.hover([[3000, True, "dragging = true"]]), [])
        self.assertEqual(len(self.hover([[1800, True, ""], [3000, True, "close()"]])), 1)      # 刚按 × 收起来，鼠标没挪开：不又弹开
        self.assertEqual(len(self.hover([[1800, True, ""], [900, True, "close()"], [600, False, ""], [1800, True, ""]])), 2)
        self.assertEqual(self.hover([[3000, True, "document.hidden = true"]]), [])

    def test_the_folded_ring_never_stays_stretched(self):
        """真实反馈：圆环下面多出一个白圆，鼠标移到两个中间也展开。收着的窗口被拉大了，旁边一大块看不见的地方也算在圆环上。"""
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        part = html[html.index("let saveTimer = 0;"):html.index("applyOpenClasses();\n$(\"composer\")")]
        code = """
let on, moving = false, expanded = false, innerWidth = 64, innerHeight = 64, histOpen = false; const did = [], BALL = 64, MIN_W = 390, H_SMALL = 220, H_HIST = 360;
const window = { addEventListener: (_, f) => { on = f; } }, tauriWin = () => ({}), inTurn = (f) => f(), place = (open) => { did.push(open); innerWidth = 64; }, resize = () => did.push("resize"), saveSizes = () => did.push("save");
""" + part + """
const wait = (ms) => new Promise((r) => setTimeout(r, ms)), size = async (w, h, ms = 260) => { innerWidth = w; innerHeight = h; on(); await wait(ms); };
(async () => { const out = []; const take = () => out.push(did.splice(0));
  await size(200, 200, 50); await size(354, 374); take();          // 收着被拉大：停手后缩回去一次
  await size(64, 64); take();                                       // 本来就这么大：不动
  moving = true; await size(400, 220); take(); moving = false;       // 自己正在改大小：不管
  innerWidth = 354; on(); expanded = true; await wait(260); take();  // 正要缩，他点开了：不缩
  await size(500, 220, 300); take();                                // 展开着拉大小：照旧记住
  console.log(JSON.stringify(out)); })();"""
        out = subprocess.run(["node", "-"], input=code, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [[False], [], [], [], ["save", "resize"]])
        mac = (ROOT / "app" / "src-tauri" / "src" / "mac.rs").read_text("utf-8")
        for s in ("setContentMinSize", "setContentMaxSize", "inLiveResize"):      # Mac 上收着时根本拉不动；正拉着边时不收
            self.assertIn(s, mac)

    def test_no_way_to_turn_hovering_off_by_accident(self):
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        ways = html[html.index("const OPEN_BY"):html.index("let openBy")]
        self.assertNotIn("click:", ways)      # 以前点两下图钉就变成“只有右键才展开”
        self.assertIn('if (!OPEN_BY[openBy]) openBy = "hover";', html)      # 以前选过那个的，也回到停上去就展开


class Ring(unittest.TestCase):
    """圆环默认一直露着，收音关了也在；他选了藏起来才藏，三个系统一样。"""

    @unittest.skipUnless(shutil.which("node"), "没有 node")
    def ring(self, steps: list, mac: bool = False) -> list:
        """steps：[(多少毫秒, 这时候发生的事)]。返回每一步过完，圆环露没露着。"""
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        cut = lambda a, b: html[html.index(a):html.index(b, html.index(a))]
        code = """
let clock = 1, over = false, expanded = false, working = false, st = { muted: false }, there = true;
const MAC = IS_MAC, TRAY = true, performance = { now: () => clock }, out = [], window = { __TAURI__: { core: { invoke: async (cmd) => { if (cmd === "appear") there = true; if (cmd === "vanish") there = false; return over; } } } };
const tauriWin = () => ({ call: window.__TAURI__.core.invoke });
""" + cut("const LINGER", "// 还有没弄好的") + cut("const hides", "if (window.__TAURI__) setInterval") + cut("async function inside()", "let holdAt") + """
(async () => { sync("listening"); for (const [ms, job] of STEPS) { eval(job); sync(st.muted ? "muted" : "listening"); for (const end = clock + ms; clock < end; clock += 200) await tuck(); out.push(there); }
  console.log(JSON.stringify(out)); })();"""
        code = code.replace("IS_MAC", json.dumps(mac)).replace("STEPS", json.dumps(steps))
        out = subprocess.run(["node", "-"], input=code, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_stays_unless_he_chose_to_hide_it(self):
        for mac in (False, True):
            self.assertEqual(self.ring([[9000, ""], [60000, "st.muted = true"]], mac), [True, True])
            self.assertEqual(self.ring([[9000, "st.hide_ring = true"], [1000, "st.muted = true"], [9000, ""], [400, "st.muted = false"]], mac), [True, True, False, True])

    def test_the_choice_works_at_once_both_ways(self):
        for mac in (False, True):
            self.assertEqual(self.ring([[9000, "st.muted = true"], [400, "st.hide_ring = true"], [400, "st.hide_ring = false"]], mac), [True, False, True])

    def test_not_while_in_use(self):
        off = "st.muted = st.hide_ring = true;"
        for busy in ("over = true", "working = true", "expanded = true"):
            self.assertEqual(self.ring([[9000, off + busy], [9000, busy.replace("true", "false")]]), [True, False], busy)
        self.assertEqual(self.ring([[9000, off], [1000, "peek(LINGER)"], [9000, ""]]), [False, True, False])      # 来了活、点了图标：出来，过一会儿再藏
        self.assertEqual(self.ring([[9000, off], [9000, "over = true"]]), [False, False])      # 藏着时鼠标路过那块地方，不算叫它

    def test_kept_like_other_preferences(self):
        store = settings_store.SettingsStore.memory()
        self.assertIsNone(store.get("preferences")["hide_ring"])      # 旧版升上来的，没设过
        old = settings_store._normalize({"preferences": {"rest_min": 10}})["preferences"]
        self.assertEqual((old["rest_min"], old["hide_ring"]), (10, None))
        for bad in ("yes", 1, []):
            with self.assertRaises(settings_store.SettingsError):
                store.update({"preferences": {"hide_ring": bad}})
        store.update({"preferences": {"hide_ring": True}})
        self.assertIs(store.public_dict()["preferences"]["hide_ring"], True)

    def test_says_how_to_call_it_back(self):
        page = (ROOT / "app" / "ui" / "settings.html").read_text("utf-8")
        row = page[page.index('id="pHideRow"'):].split('<span class="lbl">')[0]
        self.assertIn("关掉收音时把圆环藏起来", row)
        self.assertIn("Ctrl+Alt+空格，或者点任务栏右下角的图标", row)
        for s in ("⌃⌥空格，或者点菜单栏的话筒", "再打开一次 CangjieVoice", 'p.hide_ring === true', '["pHide", "hide_ring"]'):
            self.assertIn(s, page)
        main = (ROOT / "app" / "src-tauri" / "src" / "main.rs").read_text("utf-8")
        for m in ("mac", "glass_win", "glass_linux"):      # 三个系统都会藏、会露
            self.assertIn(f"{m}::appear", main)
            self.assertIn(f"{m}::vanish", main)


class FirstUse(unittest.TestCase):
    def test_the_guide_already_had_him_try(self):
        """带着试一遍是引导页的事（见 test_guide_page）：走完回到小窗，不再从头教一次。"""
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        done = html[html.index('case "guide_done"'):].split("break;")[0]
        self.assertIn("直接说话就行", done)
        self.assertNotIn("coach", html)


if __name__ == "__main__":
    unittest.main()
