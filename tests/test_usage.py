"""花了多少 token：数对不对、两个进程一起写丢不丢、估的混不混进准数里、有没有把话或密钥写进去。全程离线，不碰用户的文件。"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import attention  # noqa: E402
import fast_chat  # noqa: E402
import pc  # noqa: E402
import settings_store  # noqa: E402
import usage  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, KeepAliveTransport, PlannerError  # noqa: E402

KEY = "sk-secret-123456"
SAID = "把那份合同发给老王"


def at(day, hour=12):
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00").timestamp()


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.now = at("2026-12-24")
        self.m = usage.Meter(self.dir / "tokens.json", clock=lambda: self.now, flush_s=60)
        self.addCleanup(setattr, usage, "_METER", None)
        self.addCleanup(setattr, settings_store, "METER", None)

    def on(self):
        usage._METER, settings_store.METER = self.m, usage.watch
        return self.m

    def put(self, kind="chat", inp=100, out=10, hit=0, model="m1", day=None, **k):
        if day:
            self.now = at(day)
        self.m.add(kind, {"model": model}, {"prompt_tokens": inp, "completion_tokens": out, "prompt_tokens_details": {"cached_tokens": hit}}, **k)

    def today(self, **k):
        return usage.period(self.m.days(), "today", today=date(2026, 12, 24), **k)


class Counting(Case):
    def test_every_provider_shape(self):
        for told, want in (
            ({"prompt_tokens": 100, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 60}}, (100, 7, 60)),
            ({"prompt_tokens": 100, "completion_tokens": 7, "prompt_cache_hit_tokens": 40}, (100, 7, 40)),
            ({"input_tokens": 100, "output_tokens": 7, "input_tokens_details": {"cached_tokens": 30}}, (100, 7, 30)),
            ({"input_tokens": 100, "output_tokens": 7, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50}, (1050, 7, 900)),
            ({"promptTokenCount": 100, "candidatesTokenCount": 7, "thoughtsTokenCount": 3, "cachedContentTokenCount": 20}, (100, 10, 20)),
            ({"prompt_tokens": None, "completion_tokens": "x"}, None), ({}, None), (None, None), ("12", None),
        ):
            self.assertEqual(usage.counts(told), want, told)

    def test_an_estimate_is_never_mixed_into_the_real_numbers(self):
        self.put(inp=1000, out=20)
        self.m.add("chat", {"model": "m1", "messages": [{"content": SAID}]}, None, got_chars=50)
        p = self.today()
        self.assertEqual((p["in"], p["out"], p["total"], p["guess"], p["blank"]), (1000, 20, 1020, 1030, 0))      # 平时发 1000，照它估
        self.assertIn("大约", usage.say("today", meter=self.m))

    def test_a_picture_nobody_counted_is_unknown_not_guessed(self):
        pic = {"model": "m2", "messages": [{"content": [{"type": "text", "text": SAID}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}
        self.m.add("screen", pic, None)
        p = self.today()
        self.assertEqual((p["total"], p["guess"], p["blank"]), (0, 0, 1))
        self.assertIn("不知道", usage.say("today", meter=self.m))
        self.assertEqual(usage.rough(pic)[1], True)
        self.assertLess(usage.rough(pic)[0], 30)      # 图的那一长串不当成字数

    def test_refused_calls_cost_nothing_but_are_counted(self):
        self.on()
        usage.watch("screen", {"model": "m1", "messages": [{"content": SAID}]}, error=urllib.error.HTTPError("u", 429, "x", {}, None))
        usage.watch("screen", {"model": "m1", "messages": [{"content": SAID}]}, error=ConnectionRefusedError())
        p = self.today()
        self.assertEqual((p["calls"], p["failed"], p["total"], p["guess"], p["blank"]), (2, 2, 0, 0, 0))
        usage.watch("chat", {"model": "m1", "messages": [{"content": SAID}]}, error=TimeoutError())      # 发出去了，等不到回话：不能当没花
        self.assertGreater(self.today()["guess"], 0)

    def test_asked_again_while_waiting_is_counted_too(self):
        self.put(inp=500, out=5, again=["m1", "spare"])
        p = self.today()
        self.assertEqual((p["calls"], p["total"], p["guess"]), (1, 505, 1000))
        self.assertEqual({m["name"]: m["guess"] for m in p["models"]}, {"m1": 500, "spare": 500})

    def test_periods(self):
        for day in ("2026-11-30", "2026-12-01", "2026-12-17", "2026-12-18", "2026-12-23", "2026-12-24"):
            self.put(inp=100, out=0, day=day)
        days = self.m.days()
        got = {w: usage.period(days, w, today=date(2026, 12, 24))["in"] for w in ("today", "yesterday", "week", "month", "last-month")}
        self.assertEqual(got, {"today": 100, "yesterday": 100, "week": 300, "month": 500, "last-month": 100})
        v = usage.view(self.m)
        self.assertEqual((len(v["days"]), v["days"][-1], v["since"]), (14, {"day": "2026-12-24", "total": 100, "guess": 0}, "2026-11-30"))

    def test_money_only_with_his_own_price(self):
        self.put(inp=1_000_000, out=100_000, hit=400_000)
        self.put(inp=50, out=5, model="m2")
        self.assertIsNone(self.today()["cost"])
        self.assertIn("没填单价", usage.say("today", True, self.m))
        got = self.today(prices={"m1": [2.0, 10.0, 0.5]})["cost"]
        self.assertEqual(got, {"money": 2.4, "missing": ["m2"]})      # 60 万 × 2 + 40 万 × 0.5 + 10 万 × 10
        self.assertIn("2.40 块", usage.say("today", True, self.m, {"m1": [2.0, 10.0, 0.5]}))


class Keeping(Case):
    def test_no_words_and_no_key_on_disk(self):
        self.on()
        payload = {"model": "m1", "messages": [{"role": "user", "content": SAID}]}
        usage.record("chat", payload, {"prompt_tokens": 10, "completion_tokens": 2})
        usage.record("chat", payload, None, 40)
        self.m.flush()
        text = "".join(p.read_text("utf-8") for p in self.dir.iterdir())
        self.assertNotIn(SAID[:3], text)
        self.assertNotIn(KEY, text)
        self.assertEqual(set(json.loads((self.dir / "tokens.json").read_text("utf-8"))), {"version", "cleared", "days"})
        self.assertRegex(json.dumps(json.loads((self.dir / "tokens.json").read_text("utf-8"))["days"]), r'^\{"2026-12-24": \{"chat\|m1": \[[\d, ]+\]\}\}$')

    def test_two_processes_lose_nothing(self):
        code = ("import sys,usage\nm=usage.Meter(sys.argv[1],flush_s=0.001)\n"
                "for i in range(60):\n m.add('chat',{'model':'m1'},{'prompt_tokens':3,'completion_tokens':1})\n i%3 or m.flush()\n"
                "while not m.flush(): pass\n")
        ps = [subprocess.Popen([sys.executable, "-c", code, str(self.dir / "tokens.json")], cwd=ROOT) for _ in range(3)]
        self.assertEqual([p.wait(60) for p in ps], [0, 0, 0])
        rows = [r for d in usage.Meter(self.dir / "tokens.json").days().values() for r in d.values()]
        self.assertEqual((sum(r[usage.CALLS] for r in rows), sum(r[usage.INP] for r in rows)), (180, 540))

    def test_survives_a_restart_and_a_damaged_file(self):
        self.put()
        self.m.flush()
        again = usage.Meter(self.dir / "tokens.json", clock=lambda: self.now)
        self.assertEqual(usage.period(again.days(), "today", today=date(2026, 12, 24))["total"], 110)
        (self.dir / "tokens.json").write_text("{坏了", "utf-8")
        self.put()
        self.assertEqual(self.today()["total"], 110)
        self.assertTrue((self.dir / "tokens.json.bad").exists())

    def test_clearing_is_final(self):
        other = usage.Meter(self.dir / "tokens.json", clock=lambda: self.now, flush_s=60)      # 另一个进程手上还有没写的
        other.add("chat", {"model": "m1"}, {"prompt_tokens": 9, "completion_tokens": 1})
        self.put()
        self.m.flush()
        self.now += 1
        self.m.clear()
        self.assertEqual((other.days(), self.m.days()), ({}, {}))
        self.put()
        self.assertEqual(self.today()["total"], 110)

    def test_old_days_are_dropped(self):
        self.put(day="2026-01-01")
        self.m.flush()
        self.put(day="2026-12-24")
        self.assertEqual(list(self.m.days()), ["2026-12-24"])

    def test_cannot_write_is_not_lost_and_not_loud(self):
        with mock.patch.object(usage.Meter, "_write", side_effect=OSError("满了")):
            self.put()
            self.assertFalse(self.m.flush())
        self.put()
        self.assertEqual(self.today()["calls"], 2)

    def test_adding_takes_no_time(self):
        big = {"model": "m1", "messages": [{"content": "很长的一段话" * 2000}]}
        t = time.perf_counter()
        for _ in range(200):
            self.m.add("chat", big, {"prompt_tokens": 1, "completion_tokens": 1})
        self.assertLess((time.perf_counter() - t) / 200, 0.002)

    def test_nothing_is_written_unless_started(self):
        with mock.patch.object(usage, "Meter", side_effect=AssertionError):
            usage.record("chat", {"model": "m"}, {"prompt_tokens": 1})


class Provider(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    tells, status, seen, slow = True, 200, [], 0.0

    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(body)
        if type(self).status != 200:
            self.send_response(type(self).status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            return self.wfile.write(b"no")
        told = {"prompt_tokens": 321, "completion_tokens": 12, "prompt_tokens_details": {"cached_tokens": 100}}
        if not body.get("stream"):
            raw = json.dumps({"choices": [{"message": {"content": "ok"}}], "usage": told}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            return self.wfile.write(raw)
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        evs = [{"choices": [{"delta": {"content": x}}]} for x in ("放", "行", "。", "好")] + [{"choices": [], "usage": told}] * type(self).tells
        try:
            for ev in [*(json.dumps(e) for e in evs), "[DONE]"]:
                raw = f"data: {ev}\n\n".encode()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(raw), raw))
                self.wfile.flush()
                time.sleep(type(self).slow)
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True


class Calls(Case):
    """真的走一遍网络（本机假服务商）：每一种问法都记得上，记对地方。"""

    def setUp(self):
        super().setUp()
        self.on()
        Provider.tells, Provider.status, Provider.seen, Provider.slow = True, 200, [], 0.0
        self.web = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.web.daemon_threads = True
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        self.base = f"http://127.0.0.1:{self.web.server_port}/v1"
        self.brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url=self.base, api_key=KEY, model="m1"), transport=KeepAliveTransport())
        self.addCleanup(self.brain.close)

    def kinds(self):
        return {k["id"]: (k["calls"], k["in"], k["out"], k["cached"], k["guess"]) for k in self.today()["kinds"]}

    def test_each_kind_lands_in_its_place(self):
        p = self.brain._build_desktop_planner()
        p.ask("放不放行？")
        import numpy as np
        p.point(np.zeros((40, 40, 3), np.uint8), "齿轮")
        "".join(self.brain._model({"model": "m1", "stream": True, "messages": [], "max_tokens": 500}))
        "".join(self.brain._model({"model": "m1", "stream": True, "messages": [], "max_tokens": 48}, None, "reword"))
        self.brain.consider("分一下")
        "".join(self.brain.stream_deltas("你好"))
        cfg = {"base_url": self.base, "api_key": KEY, "model": "m1", "wire_format": "openai_chat"}
        self.assertTrue(settings_store.test_connection(cfg)["ok"])
        settings_store.chat_once(cfg, "", "在", kind="ack")
        one = (1, 321, 12, 100, 0)
        self.assertEqual(self.kinds(), {"guard": one, "aim": one, "chat": (2, 642, 24, 200, 0), "reword": one, "split": one, "test": one, "ack": one})
        self.assertTrue(all(b.get("stream_options") == {"include_usage": True} for b in Provider.seen if b.get("stream")))

    def test_cut_short_by_stop_is_an_estimate(self):
        Provider.slow, stop = 0.05, threading.Event()
        for _ in self.brain._model({"model": "m1", "stream": True, "messages": [{"role": "user", "content": SAID}], "max_tokens": 500}, stop):
            stop.set()
        calls, inp, out, _, guess = self.kinds()["chat"]
        self.assertEqual((calls, inp, out), (1, 0, 0))
        self.assertGreater(guess, 0)

    def test_a_short_answer_half_heard_is_still_counted_exactly(self):
        Provider.slow = 0.02
        next(gen := self.brain._model({"model": "m1", "stream": True, "messages": [], "max_tokens": 48}, None, "reword"))
        gen.close()
        for _ in range(100):
            if self.kinds():
                break
            time.sleep(0.02)
        self.assertEqual(self.kinds(), {"reword": (1, 321, 12, 100, 0)})

    def test_a_provider_that_tells_nothing(self):
        Provider.tells = False
        "".join(self.brain._model({"model": "m1", "stream": True, "messages": [{"role": "user", "content": SAID}], "max_tokens": 500}))
        self.assertEqual(self.kinds()["chat"][1:4], (0, 0, 0))
        self.assertGreater(self.kinds()["chat"][4], 0)

    def test_refused(self):
        Provider.status = 429
        p = DeepSeekFlashPlanner(DeepSeekConfig(api_key=KEY, base_url=self.base, model="m1"))
        p.meter = usage.watch
        with self.assertRaises(PlannerError):
            p.ask("放不放行？")
        with self.assertRaises(urllib.error.HTTPError):
            "".join(self.brain._model({"model": "m1", "stream": True, "messages": []}))
        self.assertEqual((self.today()["failed"], self.today()["total"], self.today()["guess"]), (2, 0, 0))


class Asking(Case):
    def test_the_ways_he_asks(self):
        for said, want in (("今天花了多少 token", ("today", False)), ("这个月用了多少token？", ("month", False)), ("token今天用了多少", ("today", False)),
                           ("你今天一共用了多少个token了", ("today", False)), ("最近七天花了多少 token 啊", ("week", False)), ("昨天用了多少托肯", ("yesterday", False)),
                           ("今天的token用量", ("today", False)), ("token花了多少钱", ("today", True)), ("帮我查一下上个月用了多少token", ("last-month", False))):
            self.assertEqual(usage.parse(said), want, said)
            self.assertEqual(pc.parse(said), pc.Do("tokens", want), said)

    def test_ordinary_questions_are_left_alone(self):
        for said in ("token是什么", "一个token多少钱", "GPT一个月要多少token", "怎么省token", "Claude今天用了多少token", "今天花了多少钱", "这个月用了多少电", "这个月用了多少",
                     "写这篇文章用了多少token", "这个接口的token过期了", "一百万token多少钱", "今天花了多少时间", "token用完了怎么办"):
            self.assertIsNone(usage.parse(said), said)

    def test_going_on_only_right_after(self):
        self.assertEqual((usage.parse("这个月呢", True), usage.parse("这个月用了多少", True)), (("month", False), ("month", False)))
        self.assertIsNone(usage.parse("今天天气怎么样", True))

    def test_he_is_let_in_at_the_door(self):
        self.assertTrue(attention.Gate().plain("今天花了多少 token").ok)

    def test_the_answer_is_one_short_sentence_from_this_computer(self):
        self.assertEqual(usage.say("today", meter=self.m), "今天还没花 token。")
        self.put("screen", inp=120_000, out=3_000)
        self.put("chat", inp=900, out=100)
        self.assertEqual(usage.say("today", meter=self.m), "今天用了 12.4 万 token，大多花在看屏幕办事上。")
        self.assertEqual(usage.say("month", meter=self.m), "这个月用了 12.4 万 token，大多花在看屏幕办事上。")
        self.assertEqual([usage.short(n) for n in (0, 87, 1234, 9999, 12345, 99_970_000)], ["0", "87", "1200", "1 万", "1.2 万", "1 亿"])


class Page(Case):
    def test_prices_are_checked_and_kept(self):
        st = settings_store.SettingsStore(self.dir / "config.json")
        st.update({"preferences": {"token_prices": {"m1": [1, 4, None], "m2": [None, None, None]}}})
        self.assertEqual(settings_store.SettingsStore(self.dir / "config.json").get("preferences")["token_prices"], {"m1": [1.0, 4.0, None]})
        for bad in ({"m1": [1]}, {"m1": [1, None]}, {"m1": ["x", 2]}, [1, 2]):
            with self.assertRaises(settings_store.SettingsError):
                st.update({"preferences": {"token_prices": bad}})

    def test_every_kind_has_a_plain_name(self):
        src = "".join((ROOT / p).read_text("utf-8") for p in ("fast_chat.py", "smart_ack.py", "settings_store.py", "desktop/deepseek.py", "desktop/providers.py"))
        used = set(re.findall(r'kind(?:: str)?\s*=\s*"([a-z]+)"', src)) | {"screen", "words", "reword"}
        self.assertLessEqual(used, set(usage.KINDS))

    def test_the_page_says_what_is_not_included(self):
        page = (ROOT / "app" / "ui" / "settings.html").read_text("utf-8")
        self.assertRegex(page, r"派给 Claude Code、Codex 这些 agent 的活不算在里面")
        self.assertIn('id="tWipe"', page)


class SlowModel(unittest.TestCase):
    """型号又大又慢就在设置页提一句，不替他换。"""

    def test_only_names_that_are_plainly_big(self):
        page = (ROOT / "app" / "ui" / "settings.html").read_text("utf-8")
        rule = re.search(r"const slowModel = .*", page)[0]
        big = ["qwen3.8-max", "qwen4-max", "deepseek-v4-pro-0813", "claude-opus-5", "gemini-2.5-pro", "openai/o3", "deepseek-r1", "deepseek-reasoner"]
        rest = ["qwen3.8-flash", "deepseek-v4.1-flash-1214", "o3-mini", "claude-haiku-5-5", "gpt-4.1-mini", "MiniMax-M3", "qwen3.7-plus", "glm-5.3", "my-provider-model", "claude-sonnet-5", ""]
        node = shutil.which("node")
        if not node:
            self.skipTest("没装 node")
        got = json.loads(subprocess.run([node, "-e", rule + f"console.log(JSON.stringify({json.dumps(big + rest)}.map(slowModel)))"], capture_output=True, text=True, encoding="utf-8", timeout=20, check=True).stdout)
        self.assertEqual(got, [True] * len(big) + [False] * len(rest))
        self.assertIn("不换也照样能用", page)


if __name__ == "__main__":
    unittest.main()
