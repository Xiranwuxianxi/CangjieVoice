"""这一版新加的：判断是不是对电脑说的、第一次使用的引导、本机接口只给自己人用、“……一点”不再白等。"""
import base64
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import attention  # noqa: E402
import first_run  # noqa: E402
import pc  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class AttentionTests(unittest.TestCase):
    def test_requests_pass_and_talk_does_not(self):
        g = attention.Gate()
        for t in ("打开微信", "把当前窗口最小化", "帮我把这段话翻译成英文", "电脑音量调小一点", "往下翻一页"):
            self.assertTrue(g.judge(t).ok, t)
        for t in ("昨天那个文件你打开看了没有", "大家可以看到这里弹出了一个窗口", "我觉得这个颜色还挺好看的", "他昨天在微信上给我发了一个链接",
                  "妈，我马上就到家了", "接下来我们点一下右上角的设置按钮"):
            self.assertFalse(g.judge(t).ok, t)

    def test_calling_it_always_works(self):
        for t in ("电脑，现在几点", "仓颉，明天天气怎么样"):
            self.assertTrue(attention.Gate().judge(t).ok, t)

    def test_hello_counts_only_just_after_listening_starts(self):
        """刚打开收音，多半会先试一句；平时这么说，是在跟别人打招呼。"""
        for t in ("你好", "喂", "喂，听得到吗？", "你能听到我说话吗", "在吗", "为什么没反应", "Hello, can you hear me?"):
            clock = Clock()
            g = attention.Gate(clock)
            if t != "Hello, can you hear me?":
                self.assertFalse(g.judge(t).ok, t)
            g.opened()
            self.assertEqual(g.judge(t).why, "hello", t)
            clock.t += attention.HELLO_S + 1
            self.assertNotEqual(g.judge(t).why, "hello", t)
        self.assertIn("听得到", attention.hello_reply("你能听到我说话吗"))

    def test_first_minute_still_ignores_talk_with_people(self):
        for t in ("你好，我是王老师", "喂，妈", "喂，你到了吗", "你在哪", "你听到那个消息了吗", "你在干嘛", "你好漂亮", "我觉得这个颜色还挺好看的"):
            g = attention.Gate(Clock())
            g.opened()
            self.assertFalse(g.judge(t).ok, t)
        here = Path(attention.__file__).parent / "attention_data"
        chat = [x.strip().split("|", 1)[-1] for x in (here / "exam_chatter.txt").read_text("utf-8").splitlines() if x.strip() and not x.startswith("#")]
        hits = 0
        for t in chat:
            g = attention.Gate(Clock())
            g.opened()
            hits += g.judge(t).ok
        self.assertLessEqual(hits / len(chat), 0.025)

    def test_pieces_of_talk_are_not_requests(self):
        """第一次真人用时误接的几句：半句话里一个动作都没有。"""
        for t in ("会议室当中。", "一些听觉的特质", "三到八嗯。", "应该从没。", "John.", "Oh, broke", "Ooh,", "He's running and we had a cabbage how to remit"):
            self.assertFalse(attention.Gate(Clock()).judge(t).ok, t)
        for t in ("帮我把桌面整理一下", "第二个标签页关掉", "行距调成1.5倍", "访问一下GitHub", "open WeChat", "Turn the volume down.", "play some music", "scroll down"):
            self.assertTrue(attention.Gate(Clock()).judge(t).ok, t)

    def test_a_doubtful_turn_does_not_open_a_conversation(self):
        """没把握的一句引出反问以后，旁边随便一句话不能当成回答；有把握的照旧。"""
        for sure in (True, False):
            g = attention.Gate(Clock())
            g.took("会议室当中", sure)
            g.replied("你是要打开哪个应用？")
            self.assertEqual(g.judge("应该从没").ok, sure)
        self.assertTrue(attention.only_confused("没听清，你是要找哪个应用？"))
        self.assertTrue(attention.only_confused("你是说这个界面里哪些地方有视觉提示吗？"))
        self.assertFalse(attention.only_confused("微信打开了。"))

    def test_exam_set_stays_good(self):
        """没拿来训练的一套题：漏听和乱应都不能变差。"""
        here = Path(attention.__file__).parent / "attention_data"
        read = lambda n: [x.strip().split("|", 1)[-1] for x in (here / n).read_text("utf-8").splitlines() if x.strip() and not x.startswith("#")]
        cmds, chat = read("exam_commands.txt"), read("exam_chatter.txt")
        missed = sum(not attention.Gate().judge(t).ok for t in cmds) / len(cmds)
        false = sum(attention.Gate().judge(t).ok for t in chat) / len(chat)
        self.assertLessEqual(missed, 0.08)
        self.assertLessEqual(false, 0.025)


class FinishedSentenceTests(unittest.TestCase):
    def test_a_bit_more_is_a_whole_sentence(self):
        for t in ("声音小一点", "屏幕亮一点", "快点", "明天早上八点", "大声一点。"):
            self.assertFalse(server.looks_unfinished(t), t)
        for t in ("帮我点", "点一下那个", "然后", "帮我把这个"):
            self.assertTrue(server.looks_unfinished(t), t)


class ComputerVolumeTests(unittest.TestCase):
    def test_relative_volume(self):
        for t in ("电脑音量调小一点", "电脑声音小一点", "把电脑声音调低一些", "电脑声音太大了", "电脑音量小点儿"):
            self.assertEqual(pc.parse(t), pc.Do("volume-by", -12), t)
        self.assertEqual(pc.parse("电脑音量大一点"), pc.Do("volume-by", 12))
        self.assertIsNone(pc.parse("声音小一点"))        # 没说“电脑”：调的是助手自己的声音

    @unittest.skipUnless(pc.WIN or pc.MAC, "只有 Windows 和 macOS 能调")
    def test_steps_and_stops_at_the_ends(self):
        now, old = [50], pc.master_volume
        pc.master_volume = lambda v=None: now.__setitem__(0, v) or v if v is not None else now[0]
        try:
            self.assertIn("38", pc.run(pc.Do("volume-by", -12)))
            now[0] = 100
            self.assertEqual(pc.run(pc.Do("volume-by", 12)), "已经最大了。")
        finally:
            pc.master_volume = old


class Reply:
    status, headers = 200, {}

    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def read(self, *_):
        return self.body

    def close(self):
        pass


class FakeProvider:
    """只有 good-vl 看得见图。"""

    def __init__(self):
        self.asked = []

    def get(self, url, headers, timeout):
        return Reply({"data": [{"id": m} for m in ("embed-1", "plain-max", "good-vl-flash")]})

    def post(self, url, raw, headers, timeout):
        body = json.loads(raw)
        self.asked.append(body["model"])
        if "vl" not in body["model"]:
            return Reply({"choices": [{"message": {"content": "看不了图"}}]})
        import zlib
        part = next(p for p in body["messages"][-1]["content"] if p.get("type") == "image_url")
        png = base64.b64decode(part["image_url"]["url"].split(",")[1])
        i = png.index(b"IDAT")
        row = zlib.decompress(png[i + 4:i + 4 + int.from_bytes(png[i - 4:i], "big")])
        names = {(220, 30, 30): "红", (30, 160, 60): "绿", (30, 80, 220): "蓝", (245, 210, 30): "黄", (140, 50, 180): "紫", (20, 20, 20): "黑"}
        ask = next(p["text"] for p in body["messages"][-1]["content"] if p.get("type") == "text")
        if "中心在哪" in ask:
            w, h = (int.from_bytes(png[k:k + 4], "big") for k in (16, 20))
            want = bytes(next(c for c, n in names.items() if n == ask[2])) * 30
            rows = zlib.decompress(png[i + 4:i + 4 + int.from_bytes(png[i - 4:i], "big")])
            y = next(r for r in range(h) if want in rows[r * (w * 3 + 1):(r + 1) * (w * 3 + 1)])
            x = (rows[y * (w * 3 + 1) + 1:(y + 1) * (w * 3 + 1)].index(want)) // 3
            off = 200 if "blur" in body["model"] else 0
            return Reply({"choices": [{"message": {"content": f"{(x + 15) * 1000 // w + off} {(y + 15) * 1000 // h}"}}]})
        return Reply({"choices": [{"message": {"content": "".join(names[tuple(row[1 + 3 * x:4 + 3 * x])] for x in (0, 64, 128, 192))}}]})


class ConnectTests(unittest.TestCase):
    def test_picks_the_model_that_really_sees(self):
        st, net = settings_store.SettingsStore.memory(), FakeProvider()
        r = first_run.connect(st, "custom", " k-1\n", "http://127.0.0.1:9/v1", transport=net)
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["model"], st.get("chat")["model"], st.get("chat")["api_key"]), ("good-vl-flash", "good-vl-flash", "k-1"))
        self.assertNotIn("embed-1", net.asked)

    def test_spare_must_see_and_point(self):
        net = FakeProvider()
        net.get = lambda *a: Reply({"data": [{"id": m} for m in ("main-vl-flash", "main-vl-flash-0813", "blur-vl-flash", "plain-max", "good-vl-flash")]})
        cfg = {"base_url": "http://127.0.0.1:9/v1", "api_key": "k", "model": "main-vl-flash", "auth": "bearer"}
        self.assertEqual(first_run.find_spare(cfg, net), "good-vl-flash")
        self.assertNotIn("main-vl-flash-0813", net.asked)       # 同一个型号的旧快照不算备用
        cfg["model"] = "good-vl-flash"
        net.get = lambda *a: Reply({"data": [{"id": "good-vl-flash"}, {"id": "blur-vl-flash"}]})
        self.assertEqual(first_run.find_spare(cfg, net), "")

    def test_nothing_saved_when_it_does_not_work(self):
        st = settings_store.SettingsStore.memory()
        before = st.get("chat")
        self.assertFalse(first_run.connect(st, "openai", "")["ok"])
        self.assertEqual(st.get("chat"), before)


class ModelDownloadTests(unittest.TestCase):
    def test_resumes_checks_and_refuses_bad_content(self):
        import hashlib
        good = os.urandom(300_000)
        ranges = []

        class H(server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                r = self.headers.get("Range")
                ranges.append(r)
                start = int(r[6:-1]) if r else 0
                self.send_response(206 if r else 200)
                self.send_header("Content-Length", str(len(good) - start))
                self.end_headers()
                self.wfile.write(good[start:])

        web = server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        old = first_run.BASE, first_run.NEEDED
        first_run.BASE = f"http://127.0.0.1:{web.server_port}"
        first_run.NEEDED = (("x/one.onnx", "one.onnx", "one.onnx", len(good), hashlib.sha256(good).hexdigest()),)
        try:
            with tempfile.TemporaryDirectory() as d:
                m = first_run.Models(Path(d))
                (Path(d) / "one.onnx.part").write_bytes(good[:100_000])
                m._run()
                self.assertEqual((m.error, ranges, (Path(d) / "one.onnx").read_bytes() == good), ("", ["bytes=100000-"], True))
        finally:
            first_run.BASE, first_run.NEEDED = old
            web.shutdown()
            web.server_close()


class LocalOnlyTests(unittest.TestCase):
    """别的网页不能指挥它、也不能偷看状态。"""

    @classmethod
    def setUpClass(cls):
        svc = server.Starting(0, settings_store.SettingsStore.memory(), SimpleNamespace(status=lambda: {"ready": False}))
        cls.web = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        svc.port = cls.port = cls.web.server_port
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown()
        cls.web.server_close()

    def ask(self, path, body=None, **headers):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", json.dumps(body).encode() if body is not None else None, headers)
        try:
            with urllib.request.urlopen(r, timeout=5) as got:
                return got.status, dict(got.headers)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, dict(e.headers)

    def test_other_sites_are_refused(self):
        for path, body in (("/state", None), ("/control", {"action": "mute"}), ("/api/setup", {"action": "download"}), ("/input", {"text": "x"})):
            code, headers = self.ask(path, body, Origin="https://evil.example")
            self.assertEqual(code, 403, path)
            self.assertNotEqual(headers.get("Access-Control-Allow-Origin"), "https://evil.example")
        self.assertEqual(self.ask("/state", Host="evil.example")[0], 403)

    def test_own_window_and_local_tools_work(self):
        self.assertEqual(self.ask("/state")[0], 200)
        code, headers = self.ask("/state", Origin="tauri://localhost")
        self.assertEqual((code, headers.get("Access-Control-Allow-Origin")), (200, "tauri://localhost"))
        self.assertEqual(self.ask("/control", {"action": "mute"})[0], 503)       # 模型还没下好：听懂了，只是还不能用


class RestartBrainTests(unittest.TestCase):
    def test_new_key_takes_effect_and_no_sentence_is_swallowed(self):
        svc = server.VoiceService.__new__(server.VoiceService)
        events, started = [], []
        svc.settings = settings_store.SettingsStore.memory()
        svc.settings.update({"brain_mode": "direct"})
        svc.lock, svc.listeners, svc._direct_utter = threading.Lock(), {server.DIRECT_AGENT: 1}, queue.Queue()
        proc = SimpleNamespace(poll=lambda: None, terminate=lambda: events.append("stop"), wait=lambda timeout=None: 0)
        svc._brain_process = proc
        svc.set_brain_mode = started.append
        svc.restart_brain()
        self.assertEqual((events, started, svc._brain_process), (["stop"], ["direct"], None))
        self.assertIsNone(svc._direct_utter.get_nowait()[1])


class BrainStaysWithItsServerTests(unittest.TestCase):
    def test_brain_is_told_which_server_and_never_opens_another(self):
        from unittest import mock

        import fast_chat
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.a, svc._brain_process = SimpleNamespace(port=8799), None
        svc.settings, svc._direct_utter = settings_store.SettingsStore.memory(), queue.Queue()
        svc.emit_state = lambda: None
        with mock.patch.object(server.subprocess, "Popen") as popen:
            svc.set_brain_mode("direct")
        cmd, env = popen.call_args.args[0], popen.call_args.kwargs["env"]
        self.assertEqual((cmd[cmd.index("--url") + 1], env["AV_CHILD"]), ("http://127.0.0.1:8799", "1"))
        with mock.patch.dict(os.environ, {"AV_CHILD": "1"}), mock.patch.object(fast_chat.time, "sleep"), mock.patch.object(fast_chat, "DOOR_S", 1.0), mock.patch("av.ensure_server") as another:
            with self.assertRaises(OSError):
                fast_chat.run_loop(fast_chat.FastChatConfig(), av_url="http://127.0.0.1:9")
        another.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin", "只在 macOS 上有")
class MacNativeTests(unittest.TestCase):
    def test_pointer_overlay_survives_drawing(self):
        """一画就崩过（方法名多了个冒号），也显示不出来过（被设成了不许有窗口）。没有登录桌面的机器上起不来，跳过。"""
        import subprocess
        import time

        import Quartz
        root = Path(server.__file__).resolve().parent
        p = subprocess.Popen([sys.executable, "-m", "desktop.cursor", "--macos-overlay", "--idle-hide", "5"], cwd=root, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            if p.stdout.readline().strip() != "READY":
                self.skipTest("没有桌面")
            p.stdin.write('{"cmd": "move", "x": 300, "y": 300}\n')
            p.stdin.flush()
            shown, end = False, time.time() + 5
            while not shown and p.poll() is None and time.time() < end:
                time.sleep(0.05)
                shown = any(w["kCGWindowOwnerPID"] == p.pid for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0) or [])
            self.assertIsNone(p.poll())
            self.assertTrue(shown)
        finally:
            p.kill()
            p.wait(5)
            p.stdin.close()
            p.stdout.close()

    def test_reads_never_ask_for_permission(self):
        """查权限不能弹窗，只有用户点了“去允许”才弹。"""
        from unittest import mock

        from desktop.backends import macnative
        with mock.patch.object(macnative, "trusted", return_value=False) as ax, mock.patch.object(macnative, "screen_allowed", return_value=False) as screen, \
                mock.patch.object(first_run, "_mic", return_value=False) as mic:
            first_run.permissions()
        self.assertEqual([m.call_args.args for m in (ax, screen, mic)], [(False,)] * 3)


    def test_screen_recording_is_asked_from_a_new_process_every_time(self):
        """真出过：清掉旧开关后，同一个进程再要，系统不理，列表里没有这个软件。"""
        from unittest import mock

        from desktop.backends import macnative
        with mock.patch.object(macnative, "trusted", return_value=False), mock.patch.object(macnative, "screen_allowed", return_value=False) as here, \
                mock.patch.object(first_run, "_mic", return_value=False), mock.patch.object(first_run.subprocess, "run") as run:
            first_run.permissions("screen")
            first_run.permissions("screen")
            first_run.permissions("ax")
        self.assertEqual([c.args for c in here.call_args_list], [(False,)] * 3)
        self.assertEqual(sum("CGRequestScreenCaptureAccess" in c.args[0][-1] for c in run.call_args_list), 2)

    def test_guide_never_says_it_flips_the_switch(self):
        """开关只能他自己拨：不说“替你打开”；列表里没有它，也要说怎么加。"""
        page = (Path(first_run.__file__).parent / "app/ui/welcome.html").read_text("utf-8")
        self.assertNotRegex(page, "正在替你|帮我打开|替你打开")
        self.assertIn("从“应用程序”里选 CangjieVoice", page)

    def test_switch_turned_on_after_launch_is_noticed(self):
        """跑着的进程只记得刚打开时的答案：另问一次系统，开了就请用户重开，不说“没开”。"""
        from unittest import mock
        perm = {"ax": False, "screen": True, "mic": True}
        store = settings_store.SettingsStore.memory()
        with mock.patch.object(first_run, "permissions", return_value=perm), mock.patch.object(first_run, "app_path", return_value=Path("/x.app")), \
                mock.patch.object(first_run, "fresh", return_value={"ax": True, "screen": True}):
            r = first_run.status(store)
        self.assertEqual(r["restart"], ["ax"])
        self.assertFalse(r["done"])

    def test_old_switch_is_cleared_only_when_it_does_not_count(self):
        from unittest import mock
        store = settings_store.SettingsStore.memory()
        for now, cleared in ((False, 1), (True, 0), (None, 0)):      # 不算数才清；真开着、问不出来都不动
            with mock.patch.object(first_run, "permissions", return_value={"ax": False}), mock.patch.object(first_run, "open_pane"), \
                    mock.patch.object(first_run, "fresh", return_value={} if now is None else {"ax": now}), mock.patch.object(first_run, "forget_old") as f:
                first_run.act(store, {"action": "permission", "which": "ax"})
            self.assertEqual(f.call_count, cleared, now)

    def test_from_source_nothing_is_reset_or_restarted(self):
        from unittest import mock
        with mock.patch.object(first_run.subprocess, "run") as run, mock.patch.object(first_run.subprocess, "Popen") as popen:
            first_run.forget_old("ax")
            self.assertFalse(first_run.restart())
        run.assert_not_called()
        popen.assert_not_called()

    def test_fresh_answer_can_be_read(self):
        self.assertEqual(set(first_run.fresh()), {"ax", "screen", "mic"})


class AimingTests(unittest.TestCase):
    """点得准：擦着边的往里挪，图标点正中，坐标整个飘了就按名字在整屏上找。"""

    def setUp(self):
        import numpy as np
        from desktop.aim import Aimer
        from desktop.ocr import Line
        self.np, self.a = np, Aimer()
        self.px = np.full((900, 1440, 3), 255, np.uint8)
        self.words = [Line((("小户型装修避坑", (1000, 700, 1200, 724)),))]

        class Reader:
            def read(_, px, box=None, scale=1):
                hit = lambda b: box is None or b[0] >= box[0] and b[1] >= box[1] and b[2] <= box[2] and b[3] <= box[3]      # noqa: E731
                return [w for w in self.words if hit(w.box)]
        self.a.reader = Reader()

    def aim(self, x, y, label="", elements=()):
        from desktop.protocol import ElementTable, ScreenFrame, UIElement
        els = ElementTable([UIElement(id=i + 1, role="button", name=n, bounds=b) for i, (n, b) in enumerate(elements)])
        return self.a.aim(ScreenFrame(width=1440, height=900, pixels=self.px), els, x, y, label)

    def test_grazing_an_icon_moves_to_its_middle(self):
        self.px[300:332, 400:432] = 40
        self.assertEqual(self.aim(401, 301), (415, 315))
        self.assertEqual(self.aim(396, 316), (415, 315))

    def test_long_text_and_big_pictures_stay(self):
        self.px[300:320, 400:560] = 40          # 一行字那么长
        self.assertEqual(self.aim(405, 305), (405, 305))
        self.px[500:800, 100:500] = 40          # 一张图
        self.assertEqual(self.aim(105, 505), (105, 505))

    def test_edge_of_a_button_moves_inward(self):
        self.assertEqual(self.aim(102, 201, "保存", [("保存", (100, 200, 80, 30))]), (140, 215))
        self.assertEqual(self.aim(130, 214, "保存", [("保存", (100, 200, 80, 30))]), (130, 214))

    def test_lost_point_is_found_by_name(self):
        self.assertEqual(self.aim(200, 200, "小户型装修避坑"), (1100, 712))
        self.words = self.words * 1 + [type(self.words[0])((("小户型装修避坑", (300, 700, 500, 724)),))]
        self.assertEqual(self.aim(200, 200, "小户型装修避坑"), (200, 200))      # 有两处：不猜


class GuideComesBackTests(unittest.TestCase):
    """真实出过的错：密钥接上了，重开后引导页还摆着空输入框，用户以为没存住，又贴了一遍。"""

    def test_guide_is_shown_again_until_it_was_seen_finished(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(first_run.where, "DATA", Path(d)), \
                mock.patch.object(first_run, "app_path", lambda: Path("/Applications/X.app")), \
                mock.patch.object(first_run, "restart", lambda: True), mock.patch.object(first_run, "permissions", lambda *_: {}):
            store = settings_store.SettingsStore(Path(d) / "config.json")
            self.assertFalse(first_run.status(store)["again"])
            first_run.act(store, {"action": "restart"})
            self.assertTrue(first_run.status(store)["again"])
            first_run.act(store, {"action": "seen"})
            self.assertFalse(first_run.status(store)["again"])

    def test_begin_opens_listening_and_hands_over_to_the_ring(self):
        events, did = [], []
        svc = SimpleNamespace(muted=True, control=did.append, emit=lambda k, **_: events.append(k), voice=1, player=1,
                              say_async=lambda _a, t: did.append(t), settings=None)
        web = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        req = urllib.request.Request(f"http://127.0.0.1:{web.server_port}/api/setup", b'{"action":"finish"}', {"Content-Type": "application/json"})
        self.assertTrue(json.load(urllib.request.urlopen(req, timeout=5))["ok"])
        self.assertEqual((["guide_done"], ["unmute", "我在呢，你说。"]), (events, did))

    def test_empty_key_box_is_hidden_once_connected(self):
        page = (Path(__file__).resolve().parents[1] / "app/ui/welcome.html").read_text("utf-8")
        self.assertIn('<div id="form" hidden>', page)
        self.assertIn('$("form").hidden = (r.key.ok || skip) && !changing', page)


class GuideCostTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "只在 macOS 上有")
    def test_asking_about_the_microphone_is_cheap(self):
        """引导开着时一秒要查好几回：系统的那个库只载入一次，不然每回占 50 毫秒，收音跟着卡。"""
        import objc
        first_run._capture.cache_clear()
        with mock.patch.object(objc, "loadBundle", side_effect=objc.loadBundle) as load:
            for _ in range(3):
                self.assertIn(first_run._mic_state(), (0, 1, 2, 3))
        self.assertEqual(load.call_count, 1)

    def test_no_microphone_is_said_out_loud(self):
        """没接麦克风时系统不会弹窗：引导直说没接，不叫人干等着点“允许”；接上了就照常。"""
        store = settings_store.SettingsStore.memory()
        for state, device, says in ((0, None, True), (0, object(), False), (2, None, False)):
            lib = mock.Mock(authorizationStatusForMediaType_=lambda _, s=state: s, defaultDeviceWithMediaType_=lambda _, d=device: d)
            with self.subTest(state=state, says=says), mock.patch.object(first_run, "_capture", return_value=lib), mock.patch.object(first_run, "fresh", return_value={}), \
                    mock.patch.object(first_run, "permissions", return_value={"mic": False, "ax": True, "screen": True}):
                self.assertIs(first_run.status(store)["no_mic"], says)
        self.assertIn("没接麦克风", (Path(__file__).resolve().parents[1] / "app/ui/welcome.html").read_text("utf-8"))

    def test_microphone_plugged_in_later_is_asked_for(self):
        """开着以后才插的麦克风，这个进程看不见：另起一个小进程去开，系统才会弹窗。"""
        with mock.patch.object(first_run, "_mic_state", return_value=0), mock.patch.dict(sys.modules, {"sounddevice": mock.Mock(InputStream=mock.Mock(side_effect=RuntimeError("no device")))}), \
                mock.patch.object(first_run.subprocess, "run") as run:
            self.assertFalse(first_run._mic(True))
            self.assertFalse(first_run._mic(False))
        run.assert_called_once()

    def test_outside_brain_needs_no_key(self):
        """选了用外面的大脑：不用贴密钥也算弄好了，不会每次都把引导翻出来。"""
        store = settings_store.SettingsStore.memory()
        with mock.patch.object(first_run, "permissions", return_value={"mic": True}):
            self.assertFalse(first_run.status(store)["done"])
            store.update({"brain_mode": "external"})
            self.assertTrue(first_run.status(store)["done"])

    def test_models_wait_for_the_key_being_connected(self):
        """语音模型下好时他正在接模型：等接完再重来，刚贴的密钥不能白贴。"""
        me, ended = object(), []
        models = mock.Mock(busy=False, ready=mock.Mock(side_effect=[False] + [True] * 99))
        server = mock.Mock()
        first_run._linking.add(me)
        self.addCleanup(first_run._linking.discard, me)
        with mock.patch.object(first_run, "Models", return_value=models), mock.patch.object(first_run, "greet"), mock.patch.object(first_run.FLOW, "resume"), \
                mock.patch.object(first_run.time, "sleep", lambda s: ended.append(server.shutdown.called) or len(ended) > 2 and first_run._linking.discard(me)):
            self.assertTrue(first_run.wait_for_models(1, None, mock.Mock(), mock.Mock(return_value=server)))
        self.assertEqual(ended[:4], [False] * 3 + [True])
        server.shutdown.assert_called_once()

    def test_pages_move_over_to_the_real_service(self):
        """真实走到的（Windows）：语音模型下好以后，引导页和小圆环还连着顶班的那个：页面写着“已接上”，真正干活的不知道有密钥，“开始用”也没反应。"""
        import http.client
        models = mock.Mock(busy=False, ready=mock.Mock(side_effect=lambda: ready.is_set()))
        ready, store, port = threading.Event(), settings_store.SettingsStore.memory(), []

        class Srv(server.LocalServer):
            def __init__(self, at, handler):
                super().__init__(("127.0.0.1", 0), handler)
                port.append(self.server_address[1])
        with mock.patch.object(first_run, "Models", return_value=models), mock.patch.object(first_run, "greet"), mock.patch.object(first_run.FLOW, "resume"):
            t = threading.Thread(target=first_run.wait_for_models, args=(0, store, lambda s, m: server.make_handler(server.Starting(0, s, m)), Srv), daemon=True)
            t.start()
            for _ in range(100):
                if port:
                    break
                time.sleep(0.05)
            page, ring = (http.client.HTTPConnection("127.0.0.1", port[0], timeout=5) for _ in range(2))
            self.addCleanup(page.close), self.addCleanup(ring.close)
            page.request("GET", "/state")
            self.assertEqual("setup", json.loads(page.getresponse().read())["state"])
            ring.request("GET", "/events")
            events = ring.getresponse()
            events.readline()
            ready.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        with self.assertRaises((OSError, http.client.HTTPException)):      # 同一条线：旧的不再应声
            page.auto_open = 0
            page.request("GET", "/state")
            page.getresponse()
        try:      # 到头了，不会一直挂着（挂着是 TimeoutError）
            events.read()
        except ConnectionError:
            pass


class OneGoTests(unittest.TestCase):
    """真实出过的错：在系统设置里开了开关，引导没再出来，人找不到它。现在由服务盯着，一口气带到底。"""

    def setUp(self):
        self.perm = {"mic": False, "ax": False, "screen": False}      # 这个进程自己看到的
        self.real = dict(self.perm)                                   # 系统里实际的
        self.asked, self.cleared, self.restarts, self.app = [], [], [], Path("/Applications/X.app")
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.clock = Clock()
        self.flow = first_run.Flow(self.clock, watch=False)

        def permissions(ask=""):
            if ask:
                self.asked.append(ask)
            return dict(self.perm)
        for name, new in (("permissions", permissions), ("fresh", lambda: dict(self.real)), ("app_path", lambda: self.app), ("open_pane", lambda _w: None),
                          ("forget_old", self.cleared.append), ("restart", lambda: self.restarts.append(self.clock.t) or True), ("FLOW", self.flow)):
            p = mock.patch.object(first_run, name, new)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(first_run.where, "DATA", self.dir)
        p.start()
        self.addCleanup(p.stop)
        self.store = settings_store.SettingsStore.memory()

    def act(self, **body):
        return first_run.act(self.store, body)

    def turn_on(self, which, live=True):
        self.real[which] = True
        self.perm[which] = live

    def wait(self, seconds):
        self.clock.t += seconds
        self.flow.tick()

    def test_guide_stays_on_top_while_he_tries(self):
        top = lambda: self.flow.window(self.store)["top"]      # noqa: E731
        self.act(action="trying", on=True)
        self.assertTrue(top())
        self.act(action="trying", on=False)
        self.assertFalse(top())
        self.act(action="trying", on=True)
        self.flow.finish()
        self.assertFalse(top())

    def test_guide_stays_on_top_on_windows_too(self):
        self.app = None
        for system, top in (("win32", True), ("linux", False)):
            with self.subTest(system=system), mock.patch.object(first_run.sys, "platform", system):
                self.act(action="trying", on=True)
                self.assertEqual(top, self.flow.trying)

    def test_first_time_the_microphone_only_pops_up(self):
        """第一次要麦克风，系统自己弹窗：不再打开系统设置去挡着。不允许过，才带他去系统设置里开。"""
        for state, opened in ((0, []), (2, ["mic"])):
            seen = []
            with mock.patch.object(first_run, "_mic_state", return_value=state), mock.patch.object(first_run, "open_pane", seen.append):
                first_run.ask_for("mic")
            self.assertEqual(seen, opened)

    def test_goes_through_all_three_then_restarts_by_itself(self):
        self.assertTrue(self.act(action="flow")["ok"])
        self.wait(5)
        self.assertEqual((["mic"], {"on": True, "step": "mic", "since": 5.0}), (self.asked, first_run.status(self.store)["flow"]))
        for n, (now, then) in enumerate((("mic", "ax"), ("ax", "screen")), 1):
            self.turn_on(now)
            self.wait(1)
            self.assertEqual((n, now), (self.flow.front, self.flow.step))      # 叫到前面，勾先给人看一眼
            self.wait(1)
            self.assertEqual(now, self.flow.step)
            self.wait(0.3)
            self.assertEqual((then, then), (self.flow.step, self.asked[-1]))
        self.turn_on("screen", live=False)      # 屏幕录制：开了，这个进程还用不上
        self.wait(1)
        self.wait(1.3)
        self.assertEqual("restart", self.flow.step)
        self.assertEqual([], self.restarts)
        self.wait(2.1)
        self.assertEqual(1, len(self.restarts))
        self.wait(60)
        self.act(action="flow")      # 正在退出：再点也只重开一次
        self.assertEqual(1, len(self.restarts))
        self.assertEqual(["mic", "ax", "screen"], self.asked)
        self.assertEqual(["ax", "screen"], self.cleared)      # 只清读出来确实没开的，刚开好的不动
        self.assertTrue(first_run.status(self.store)["again"])      # 重开回来还有记号，引导自己会出来
        again = first_run.Flow(self.clock, watch=False)
        again.resume()
        self.assertFalse(again.on)      # 不会又重开一次

    def test_already_open_ones_are_skipped_and_nothing_to_restart_for(self):
        self.turn_on("mic"), self.turn_on("screen")
        self.act(action="flow")
        self.assertEqual("ax", self.flow.step)
        self.turn_on("ax")
        self.wait(1)
        self.wait(1.3)
        self.assertEqual((False, [], ["ax"]), (self.flow.on, self.restarts, self.asked))
        self.assertFalse(self.flow.window(self.store)["top"])

    def test_later_means_later(self):
        self.act(action="flow")
        self.assertTrue(self.flow.window(self.store)["top"])
        self.act(action="flow", on=False)
        self.turn_on("mic")
        self.wait(9)
        self.assertEqual({"on": False, "step": "", "since": 0}, self.flow.view())
        self.assertEqual((["mic"], 0, False), (self.asked, self.flow.front, self.flow.window(self.store)["top"]))

    def test_never_restarts_while_a_model_is_being_connected(self):
        for k in self.perm:
            self.turn_on(k, live=False)
        self.act(action="flow")
        self.assertEqual("restart", self.flow.step)

        def connect(*_a):
            self.wait(30)
            self.assertFalse(self.act(action="restart")["ok"])
            self.assertEqual([], self.restarts)
            return {"ok": True}
        with mock.patch.object(first_run, "connect", connect):
            self.act(action="connect")
        self.wait(1)
        self.assertEqual(1, len(self.restarts))

    def test_system_quits_and_reopens_the_app_halfway(self):
        self.turn_on("mic")
        self.act(action="flow")
        for done, step in ((False, "ax"), (True, "screen")):      # 没开完：接着等，不重复弹；开完了：接着要下一个
            self.asked.clear()
            if done:
                self.turn_on("ax")
            again = first_run.Flow(self.clock, watch=False)
            again.resume()
            self.assertEqual((True, step, ["screen"] if done else []), (again.on, again.step, self.asked))
        self.turn_on("screen")
        again = first_run.Flow(self.clock, watch=False)
        again.resume()
        self.assertFalse(again.on)
        self.assertTrue(first_run.status(self.store)["again"])

    def test_old_mark_does_not_pop_up_questions(self):
        (self.dir / "setup-going").write_text("ax", "utf-8")
        os.utime(self.dir / "setup-going", (1, 1))
        self.flow.resume()
        self.assertEqual((False, []), (self.flow.on, self.asked))

    def test_failed_restart_gives_the_button_back(self):
        self.turn_on("mic"), self.turn_on("ax"), self.turn_on("screen", live=False)
        with mock.patch.object(first_run, "restart", lambda: False):
            self.act(action="flow")
            self.wait(2.1)
        self.assertFalse(self.flow.on)
        self.assertEqual(["screen"], first_run.status(self.store)["restart"])

    def test_nothing_runs_without_an_app(self):
        self.app = None
        self.assertFalse(self.act(action="flow")["ok"])
        self.act(action="permission", which="ax")
        self.assertEqual({"on": False, "step": "", "since": 0}, first_run.status(self.store)["flow"])
        self.assertFalse(self.flow.window(self.store)["top"])
        self.assertFalse((self.dir / "setup-going").exists())

    def test_single_switch_brings_the_guide_back_too(self):
        self.act(action="permission", which="ax")
        self.assertEqual((True, 0), tuple(self.flow.window(self.store)[k] for k in ("top", "front")))
        self.turn_on("ax", live=False)
        self.assertEqual((False, 1), tuple(self.flow.window(self.store)[k] for k in ("top", "front")))
        self.assertEqual(["ax"], self.asked)

    def test_small_window_waits_until_everything_is_there(self):
        self.assertTrue(self.flow.window(self.store)["left"])
        for k in self.perm:
            self.turn_on(k)
        self.assertTrue(self.flow.window(self.store)["left"])      # 还没接模型
        self.store.update({"chat": {"base_url": "http://127.0.0.1:9/v1", "model": "m", "api_key": "k"}})
        self.assertFalse(self.flow.window(self.store)["left"])
        self.assertTrue(self.flow.window(self.store, SimpleNamespace(ready=lambda: False))["left"])
        self.flow.finish()
        self.assertEqual(1, self.flow.window(self.store)["over"])

    def test_the_small_window_stays_folded_while_the_guide_is_open(self):
        """真实看到的（Linux）：还没点“开始试”，小窗就为麦克风的事展开了，把引导的标题和按钮盖住。"""
        said = []
        svc = SimpleNamespace(mic_problem="", emit=lambda kind, **k: said.append(k["guide"]), emit_state=lambda: None)
        srv = server.LocalServer(("127.0.0.1", 0), server.make_handler(server.Starting(0, self.store, SimpleNamespace(ready=lambda: True, status=lambda: {"ready": True}))))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close), self.addCleanup(srv.shutdown)
        server.VoiceService._mic_trouble(svc, "没有声音")
        urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/setup", timeout=5).read()      # 引导页来问进度
        server.VoiceService._mic_trouble(svc, "")
        self.clock.t += 6      # 引导页关了
        server.VoiceService._mic_trouble(svc, "没有声音")
        self.assertEqual([False, True, False], said)

    def test_shell_can_ask_even_before_the_voice_models_are_there(self):
        svc = server.Starting(0, self.store, SimpleNamespace(ready=lambda: False))
        web = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        r = json.load(urllib.request.urlopen(f"http://127.0.0.1:{web.server_port}/api/setup/window", timeout=5))
        self.assertEqual({"on": False, "front": 0, "over": 0, "top": False, "left": True}, r)


class SpeaksEnglishTests(unittest.TestCase):
    """只装默认的嗓音时没有英文读音表，每个英文词都被跳过：“用的是 DeepSeek v4.1 flash”念成“用的是……四点一”。"""

    def test_word_list_is_always_there(self):
        import where
        with tempfile.TemporaryDirectory() as d, mock.patch.object(where, "MODELS", Path(d)):
            f = where.en_lexicon()
            self.assertTrue(f.is_file())
            words = {ln.split(" ", 1)[0] for ln in f.read_text("utf-8").splitlines()}
        self.assertLessEqual({"ok", "deep", "seek", "flash", "hello", "opus", "chrome", "word", "v"}, words)

    def test_nothing_is_left_that_would_be_skipped(self):
        import talk
        said = talk.Voice.clean("我现在用的是 deepseek-v4.1-flash，WiFi 连上了，foo_bar 也好了。")
        self.assertNotRegex(said, r"[A-Za-z0-9][-_][A-Za-z0-9]")
        self.assertIn("wifi", said)
        for w in re.findall(r"[A-Za-z]+", said):
            self.assertIn(w.lower(), talk.Voice.en_words(), said)

    def test_which_model_is_answered_from_its_own_settings(self):
        """真实出过的错：它照着屏幕上别的程序的字，说自己是别家的型号，还等了七秒。"""
        import fast_chat
        me = SimpleNamespace(config=SimpleNamespace(model="some-model-2"))
        for t in ("用的啥模型", "你是什么模型？", "你现在用的是什么大模型呀", "What model are you using?"):
            self.assertIn("some-model-2", fast_chat.FastVoiceBrain._about_me(me, t), t)
        for t in ("这个视频用的是什么模型", "帮我看看它用的啥模型", "用什么模型写代码好"):
            self.assertEqual("", fast_chat.FastVoiceBrain._about_me(me, t), t)

    def test_a_lone_wei_heard_as_wait_is_a_greeting(self):
        clock = Clock()
        g = attention.Gate(clock)
        g.opened()
        self.assertEqual("hello", g.judge("Wait,").why)
        g.took("打开微信", True)      # 正在做事：Wait 就是叫停
        self.assertEqual("stop", g.judge("Wait,").why)

    def test_stray_english_is_not_an_answer(self):
        g = attention.Gate(Clock())
        g.took("开个棒", True)
        g.replied("没太听明白，是想开哪个软件？")
        self.assertFalse(g.judge("of the garden, my glasses the lamp, the garden.").ok)
        self.assertTrue(g.judge("微信").ok)


class OneClickTests(unittest.TestCase):
    def test_only_a_plain_click_on_what_was_named(self):
        from desktop.protocol import ActionCommand
        from desktop.runner import DesktopRunner
        done = lambda said, label, big=True, proc="App": DesktopRunner._one_click_done(said, ActionCommand(verb="click", x=1, y=1, raw="", label=label), big, proc, "")      # noqa: E731
        self.assertTrue(done("点一下刷新", "刷新", big=False))
        self.assertTrue(done("点开讲装修的那个视频", "小户型装修避坑"))
        self.assertFalse(done("点开讲装修的那个视频", "小户型装修避坑", big=False))      # 只变了个选中的颜色
        self.assertFalse(done("点一下设置然后关掉声音", "设置"))
        self.assertTrue(done("点一下图标那一行的第二个，方块", "方块", big=False))
        self.assertFalse(done("点一下设置，把声音关了", "设置"))
        self.assertFalse(done("点一下设置，打开蓝牙", "设置"))
        self.assertFalse(done("点一下保存", "取消"))
        self.assertFalse(done("点两下刷新", "刷新"))

    def test_named_button_is_not_pressed_twice(self):
        """“点一下提交”，点在了系统认得的提交按钮上，画面没动静：说清楚就停，不再点第二次。"""
        from desktop.backends.fake import FakeBackend
        from desktop.deepseek import FakePlanner
        from desktop.protocol import UIElement
        from desktop.runner import DesktopRunner
        els = [UIElement(id=1, role="button", name="重新计算", bounds=(300, 300, 80, 30))]
        for said, times in (("点一下重新计算", 1), ("点一下重新计算吧", 1)):
            b = FakeBackend(1280, 800, platform="macos", process_name="App", window_title="表单", elements=els)
            r = DesktopRunner(b, FakePlanner(['click 266 394 "重新计算"\n'] * 4), mode="drive")
            rep = r.run(said)
            self.assertEqual(len([x for x in b.log if "click" in x]), times, b.log)
            self.assertIn("没什么变化", rep.done)

    def test_description_is_not_a_wrong_name(self):
        from desktop import phonetic
        self.assertFalse(phonetic.near_miss("点开讲装修的那个视频", "小户型装修避坑"))
        self.assertTrue(phonetic.near_miss("打开冬季度报表", "雪季度报表"))


class InstalledGuideTests(unittest.TestCase):
    """Windows、Linux 的安装包：第一次打开时用浏览器打开引导页。"""

    def greet(self, platform, done, installed=True, env=None):
        with mock.patch.object(first_run.sys, "platform", platform), mock.patch.object(first_run, "installed", return_value=installed), \
                mock.patch.object(first_run, "status", return_value={"done": done}), mock.patch.dict(first_run.os.environ, env or {}), \
                mock.patch.object(first_run.webbrowser, "open") as opened, mock.patch.object(first_run.threading, "Thread") as thread:
            if not env:
                first_run.os.environ.pop("AV_GREETED", None)
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            got = first_run.greet(8765, None)
            self.assertEqual(got, opened.called)
            return [c.args[0] for c in opened.call_args_list]

    def test_opens_once_until_set_up(self):
        for platform in ("win32", "linux"):
            self.assertEqual(self.greet(platform, False), ["http://127.0.0.1:8765/welcome"])
            self.assertEqual(self.greet(platform, True), [])
            self.assertEqual(self.greet(platform, False, env={"AV_GREETED": "1"}), [])

    def test_stays_quiet_on_mac_and_from_source(self):
        self.assertEqual(self.greet("darwin", False), [])
        self.assertEqual(self.greet("win32", False, installed=False), [])

    def test_source_checkout_is_not_installed(self):
        self.assertFalse(first_run.installed())

    def test_every_package_is_built_tried_and_published(self):
        root = Path(first_run.__file__).resolve().parent
        flow = (root / ".github" / "workflows" / "release.yml").read_text("utf-8")
        import updates
        for system in ("macos", "windows", "linux"):
            text = (root / "packaging" / system / "build.sh").read_text("utf-8")
            name = next(f for f in updates.ASSETS.values() if system in f.lower())      # 名字对不上，自动更新就找不到新版本
            self.assertIn(name, text)
            self.assertIn(name, flow)
        self.assertNotIn("push:", flow)      # 提交代码不打包，只认正式发布

if __name__ == "__main__":
    unittest.main()
