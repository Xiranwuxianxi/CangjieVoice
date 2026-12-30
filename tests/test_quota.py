"""模型的额度用光了：马上用大白话说是额度没了，本机能办的照办，别的地方别再白问，恢复了自己接上。
模型服务是本机起的假的，照各家文档上的报错原样回；不联网，不花额度。"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import attention  # noqa: E402
import coder  # noqa: E402
import fast_chat  # noqa: E402
import first_run  # noqa: E402
import pc  # noqa: E402
import quota  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402
import usage  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import KeepAliveTransport  # noqa: E402
from desktop.longjob import RESUMED  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

NOW = dt.datetime(2026, 12, 30, 15, 0, tzinfo=quota.CHINA).timestamp()      # 星期三下午三点（北京时间）


def err(code, message, name="", **more):
    return code, {"error": {"message": message, "code": name, "type": name}, **more}


def words(*parts, then=None):
    return 200, [{"choices": [{"delta": {"content": p}}]} for p in parts] + ([then[1]] if then else ["[DONE]"])


FIVE = err(429, "hour allocated quota exceeded", "throttling")
WEEK = err(429, "week allocated quota exceeded", "throttling")
PLAN = err(429, "Your token-plan quota has been exhausted.", "insufficient_quota")
OWED = err(403, "Access denied, please make sure your account is in good standing.", "Arrearage")
FREE = err(403, "The free tier of the model has been exhausted. If you wish to continue access the model on a paid basis, please disable the \"use free tier only\" mode.", "AllocationQuota.FreeTierOnly")
MINUTE = err(429, "Allocated quota exceeded, please increase your quota limit.", "insufficient_quota")      # 跟套餐用完同一个码，其实只是这一分钟太多
RATE = err(429, "Requests rate limit exceeded, please try again later.", "limit_requests")


class Cloud:
    """本机上的假模型服务：第几次问就照第几个回，最后一个一直用；给函数就看问的是什么。"""

    def __init__(self, *acts):
        me = self
        self.acts, self.asked = list(acts), []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.reply(200, {"data": [{"id": f"some-vl-{i}"} for i in range(4)]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.asked.append(body)
                act = me.acts[min(len(me.asked), len(me.acts)) - 1]
                code, said = act(body) if callable(act) else act
                if code != 200 or not isinstance(said, list):
                    return self.reply(code, said)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for ev in said:
                    self.wfile.write(b"data: " + (ev if isinstance(ev, str) else json.dumps(ev, ensure_ascii=False)).encode("utf-8") + b"\n\n")
                self.close_connection = True

            def reply(self, code, said):
                raw = json.dumps(said, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/v1"

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class Case(unittest.TestCase):
    def setUp(self):
        quota.clear()
        self.addCleanup(quota.clear)

    def cloud(self, *acts):
        c = Cloud(*acts)
        self.addCleanup(c.close)
        return c

    def brain(self, cloud, key="k-test"):
        cfg = fast_chat.FastChatConfig(base_url=cloud.url, api_key=key, model="m", desktop_enabled=True, desktop_always=True, desktop_mode="drive")
        b = fast_chat.FastVoiceBrain(cfg)
        b.screen = FakeBackend(elements=[])
        b._desktop_runner = DesktopRunner(b.screen, planner=b._build_desktop_planner(), mode="drive", input_guard_ms=0, max_rounds=8, text_first="off", confirm=lambda *_: True)
        b.finder = lambda *a, **k: []
        b._front_window = lambda: {}
        b._reword = lambda *_: None
        b.pc = mock.Mock(parse=pc.parse, run=mock.Mock(return_value="调好了。"))
        b.said = []
        self.addCleanup(b.close)
        return b

    def hear(self, b, text):
        b.said = []
        b.handle_turn(text, say_fn=lambda t, *_: b.said.append(t) or {})
        return "".join(b.said)


TALK, DO = "给我讲讲太阳为什么发光", "把右边那个蓝色的方块点一下"


class Reading(unittest.TestCase):
    def kind(self, act, **k):
        x = quota.read(f"HTTP {act[0]} Too Many Requests: {json.dumps(act[1], ensure_ascii=False)}", **k)
        return x.kind if x else ""

    def test_tells_used_up_from_too_fast(self):
        for act, want in (
                (FIVE, quota.HOUR), (WEEK, quota.WEEK), (err(429, "month allocated quota exceeded"), quota.MONTH), (PLAN, quota.PLAN), (OWED, quota.OWED), (FREE, quota.FREE),
                (err(429, "Free allocated quota exceeded.", "insufficient_quota"), quota.FREE), (err(429, "The budget configured in Budget Management has been exhausted.", "BudgetLimitExceeded"), quota.CAP),
                (err(429, "The postpaid bill is overdue.", "PostpaidBillOverdue"), quota.OWED), (err(429, "usage allocated quota exceeded. please try again later."), quota.SOON),
                (err(402, "Insufficient Balance", "invalid_request_error"), quota.OWED),                                                               # DeepSeek
                (err(429, "You exceeded your current quota, please check your plan and billing details.", "insufficient_quota"), quota.PLAN),          # OpenAI、百炼
                (err(429, "Your credit balance is exhausted.", "credit_balance_exhausted"), quota.OWED), (err(429, "limit", "project_spend_limit_exceeded"), quota.CAP),
                (err(429, "您的账户已欠费，请充值后重试", "1113"), quota.OWED), (err(429, "您的 GLM Coding Plan 套餐已到期，暂无法使用", "1309"), quota.OVER),      # 智谱
                (err(403, "Budget limit exceeded (weekly limit).", ""), quota.CAP), (err(402, "Insufficient credits", ""), quota.OWED),                 # OpenRouter
                # 下面这些不是额度没了
                (MINUTE, ""), (RATE, ""), (err(429, "concurrency allocated quota exceeded"), ""), (err(429, "Request rate increased too quickly.", "limit_burst_rate"), ""),
                (err(429, "Too many requests. Batch requests are being throttled due to system capacity limits.", "insufficient_quota"), ""),
                (err(429, "您的账户已达到速率限制，请您控制请求频率", "1302"), ""), (err(401, "Incorrect API key provided.", "invalid_api_key"), ""),
                (err(503, "The server is overloaded", "server_is_overloaded"), ""), (err(404, "Model not exist.", "model_not_found"), "")):
            self.assertEqual(self.kind(act), want, act)

    def test_when_it_comes_back(self):
        at = lambda act, **k: quota.read(json.dumps(act[1], ensure_ascii=False), now=NOW, **k).until      # noqa: E731
        self.assertEqual(at(FIVE), NOW + 5 * 3600)
        monday = dt.datetime(2027, 1, 4, tzinfo=quota.CHINA).timestamp()
        self.assertEqual(at(WEEK, host="coding.dashscope.aliyuncs.com"), monday)      # 百炼写明了每周一零点
        self.assertEqual(at(WEEK, host="other.example"), 0)                           # 别家没说，不乱说
        self.assertEqual(at(err(429, "已达到 5 小时的使用上限。您的限额将在 2026-12-30 18:20:00 重置", "1308")), NOW + 12000)
        self.assertEqual(at(PLAN, headers={"Retry-After": "7200"}), NOW + 7200)
        self.assertEqual(at(OWED, headers={"Retry-After": "7200"}), 0)                # 欠费等是等不来的

    def test_says_the_time_like_a_person(self):
        noon = dt.datetime(2026, 12, 30, 12, 0).timestamp()
        for hours, zh, en in ((8.27, "今天晚上 8 点 20 分", "8:20 pm"), (12, "明天零点", "tomorrow 12 am"), (4 * 24 + 12, "周一零点", "Monday 12 am"), (20 * 24, "1 月 19 号中午 12 点", "January 19 12 pm")):
            self.assertEqual((quota.when(noon + hours * 3600, noon), quota.when(noon + hours * 3600, noon, True)), (zh, en))

    def test_both_languages_say_what_when_and_where(self):
        x = quota.Lack(quota.WEEK, NOW + 5 * 86400)
        zh, en = (quota.full(x, "coding.dashscope.aliyuncs.com", e, NOW) for e in (False, True))
        for said, parts in ((zh, ("这周的额度用完了", "恢复", "百炼后台", "照样办")), (en, ("weekly quota is used up", "back ", "Bailian console", "still work"))):
            for p in parts:
                self.assertIn(p, said)
        self.assertLess(len(zh), 50)
        self.assertNotRegex(en, "[\u4e00-\u9fff]")


class Saying(Case):
    def test_each_trouble_keeps_its_own_words(self):
        for act, want in ((FIVE, "额度用完了"), (PLAN, "额度用完了"), (OWED, "充值"), (MINUTE, "太忙"), (RATE, "太忙"), (err(401, "Incorrect API key provided."), "密钥"), (err(503, "overloaded"), "故障")):
            quota.clear()
            c = self.cloud(act)
            b = self.brain(c)
            try:
                said = self.hear(b, TALK)
            except Exception as e:  # noqa: BLE001
                said = fast_chat._friendly_error(e)
            self.assertIn(want, said, act)
            quota.clear()
            self.assertIn(want, self.hear(b, DO), act)

    def test_answers_in_english_when_he_speaks_english(self):
        b = self.brain(self.cloud(PLAN))
        said = self.hear(b, "Why does the sun shine so brightly?")
        self.assertIn("quota is used up", said)
        self.assertIn("still used up", self.hear(b, "Why is the sky blue today?"))
        self.assertIn("too busy", fast_chat._friendly_error(RuntimeError("HTTP 429 limit_requests"), True))
        self.assertIn("key is wrong", fast_chat._trouble("HTTP 401 Unauthorized", True))


class Once(Case):
    def test_says_it_whole_once_then_short_and_does_not_ask_again(self):
        c = self.cloud(WEEK)
        b = self.brain(c)
        self.assertIn("简单的事我照样办", self.hear(b, TALK))
        self.assertEqual(len(c.asked), 1)
        second, third = self.hear(b, DO), self.hear(b, DO)
        self.assertIn("还没恢复", second)
        self.assertIn("再试试", second)
        self.assertIn("还没恢复", third)
        self.assertNotIn("再试试", third)      # 教一次就够
        self.assertNotIn("哪儿不对", third)     # 没额度不是做错了，不用“我看看哪儿不对”
        self.hear(b, TALK)
        self.assertEqual(len(c.asked), 1)      # 后面三句一次都没去问

    def test_one_sentence_asks_at_most_twice(self):
        """听岔了请它理顺、看着屏幕办，是同时问出去的；除了这两份，不许再多。"""
        c = self.cloud(PLAN)
        b = self.brain(c)
        del b._reword
        self.hear(b, DO)
        self.assertLessEqual(len(c.asked), 2)
        n = len(c.asked)
        self.assertFalse(b.foresee("把左边那个绿色的圆点一下"))      # 没额度就不抢先问
        self.hear(b, "把左边那个绿色的圆点一下")
        self.assertEqual(len(c.asked), n)

    def test_simple_things_still_work_at_once_and_quietly(self):
        c = self.cloud(PLAN)
        b = self.brain(c)
        b.control_fn = lambda action, value=None: {"volume_pct": 60}
        self.hear(b, TALK)
        for said in ("声音大一点", "电脑音量调到三十", "今天星期几", "十二乘以十二等于多少", "谢谢"):
            t = time.monotonic()
            reply = self.hear(b, said)
            self.assertTrue(reply, said)
            self.assertNotIn("额度", reply, said)
            self.assertLess(time.monotonic() - t, 2.0, said)
        self.assertEqual(len(c.asked), 1)

    def test_not_counted_as_asking_the_model(self):
        c = self.cloud(PLAN)
        b, seen = self.brain(c), []
        with mock.patch.object(usage, "record", side_effect=lambda *a: seen.append(a)):
            self.hear(b, TALK)
            self.hear(b, TALK)
            self.hear(b, DO)
        self.assertEqual(len(seen), 1)

    def test_what_he_told_it_is_kept_for_later(self):
        b = self.brain(self.cloud(PLAN))
        self.hear(b, TALK)
        b.memory, b._to_learn = mock.Mock(), [("我每周三不上班", "记着了", False)]
        b.memory.sync.return_value = SimpleNamespace(wiped=None, facts=[], unread=False)
        b.learn_when_idle(0.0)
        self.assertEqual(len(b._to_learn), 1)

    def test_the_reason_never_gets_into_the_chat(self):
        """不然额度回来了，它看着聊天记录还当自己没额度。"""
        b = self.brain(self.cloud(PLAN))
        self.hear(b, TALK)
        self.hear(b, DO)
        self.assertNotIn("额度", json.dumps([b.history, b._recent_dialogue()], ensure_ascii=False))

    def test_through_a_proxy_too(self):
        c = self.cloud(PLAN)
        with mock.patch.object(KeepAliveTransport, "proxied", staticmethod(lambda url: True)), mock.patch.object(fast_chat.urllib.request, "getproxies", lambda: {}):
            b = self.brain(c)
            self.assertIn("额度用完了", self.hear(b, TALK))
            self.assertIn("还没恢复", self.hear(b, DO))
        self.assertEqual(len(c.asked), 1)


class Midway(Case):
    def test_breaks_off_while_talking(self):
        b = self.brain(self.cloud(words("太阳发光是因为", "里面在聚变，", then=WEEK)))
        said = self.hear(b, TALK)
        self.assertIn("聚变", said)
        self.assertIn("额度用完了", said)

    def test_plain_text_mode_is_not_silent(self):
        b = self.brain(self.cloud(words(then=WEEK)))
        with self.assertRaises(Exception) as got:
            list(b.stream_deltas("你好"))
        self.assertIn("额度", fast_chat._friendly_error(got.exception))

    def test_says_how_far_it_got(self):
        c = self.cloud(words("press a\n"), words("press b\n"), WEEK)
        b = self.brain(c)
        said = self.hear(b, "连着按几个键试试看")
        self.assertIn("按了a、按了b", said)
        self.assertIn("后面的没做", said)
        self.assertIn("额度用完了", said)

    def test_is_not_silent_after_saying_something(self):
        c = self.cloud(words('say "我先按一下。"\npress a\n'), WEEK)
        self.assertIn("额度用完了", self.hear(self.brain(c), "连着按几个键试试看"))

    def test_a_long_job_stops_right_away(self):
        """以前当成网闪断：隔几秒再问，连问五次，十来秒后才说“太忙了”。"""
        c = self.cloud(lambda body: told.append(body) or FIVE if b.screen.log else words("press a\n"))      # 头几问是在排步骤，按下去一次以后才没额度
        b, t, told = self.brain(c), time.monotonic(), []
        said = self.hear(b, "一直帮我按键，直到出现完成为止")
        self.assertIn("后面的没做", said)
        self.assertIn("额度用完了", said)
        self.assertEqual(len(told), 1)
        self.assertLess(time.monotonic() - t, 6.0)

    def test_the_card_shows_part_done_and_offers_to_try_again(self):
        b, got = self.brain(self.cloud(words("press a\n"), WEEK)), []
        b.on_outcome = lambda kind, note="", choices=(): got.append((kind, [c["say"] for c in choices]))
        self.hear(b, "连着按几个键试试看")
        self.hear(b, TALK)
        self.assertEqual(got, [("part", ["再试试"]), ("failed", ["再试试"])])


class ComingBack(Case):
    def test_after_a_while_it_tries_once_and_carries_on(self):
        c = self.cloud(PLAN, PLAN, words("因为里面在聚变。"))
        b = self.brain(c)
        self.hear(b, TALK)
        clock = time.time
        for minutes, asked, want in ((5, 1, "还没恢复"), (11, 2, "还没恢复"), (20, 2, "还没恢复"), (40, 3, "聚变")):      # 越试不通隔得越久
            with mock.patch.object(quota.time, "time", lambda m=minutes: clock() + m * 60):
                self.assertIn(want, self.hear(b, TALK), minutes)
            self.assertEqual(len(c.asked), asked, minutes)
        self.assertEqual(quota.status(), "")

    def test_never_waits_past_the_time_it_comes_back(self):
        c = self.cloud((429, {"error": {"message": f"您的限额将在 {dt.datetime.fromtimestamp(time.time() + 120, quota.CHINA):%Y-%m-%d %H:%M:%S} 重置，每周使用上限"}}), words("因为里面在聚变。"))
        b, clock = self.brain(c), time.time
        self.hear(b, TALK)
        with mock.patch.object(quota.time, "time", lambda: clock() + 130):
            self.assertIn("聚变", self.hear(b, TALK))

    def test_try_again_does_the_thing_that_was_left(self):
        c = self.cloud(PLAN, words('press a\ndone "按好了。"\n'))
        b = self.brain(c)
        self.hear(b, "连着按几个键试试看")
        self.assertIn("按好了", self.hear(b, "再试试"))
        self.assertEqual(len(b.screen.log), 1)
        self.assertIsNone(b._starved)

    def test_try_again_picks_up_where_it_stopped(self):
        """已经做过的那几步不能从头再来一遍。"""
        c = self.cloud(words("press a\n"), PLAN, words('press b\ndone "按好了。"\n'))
        b = self.brain(c)
        self.hear(b, "连着按几个键试试看")
        self.assertIn("按好了", self.hear(b, "充好了，再试试"))
        self.assertIn(RESUMED[:12], json.dumps(c.asked[-1], ensure_ascii=False))

    def test_try_again_after_the_test_button_too(self):
        """他在设置页上点了测试、通了，回来说“再试试”：撂下的那件照样接着办。说起别的以后就不算了。"""
        c = self.cloud(PLAN, words("因为里面在聚变。"))
        b = self.brain(c)
        self.hear(b, TALK)
        quota.clear()
        self.assertIn("聚变", self.hear(b, "再试试"))
        self.assertIsNone(b._starved)

    def test_try_again_still_nothing_says_why(self):
        c = self.cloud(PLAN)
        b = self.brain(c)
        self.hear(b, TALK)
        self.hear(b, TALK)
        self.assertIn("额度用完了", self.hear(b, "再试试"))
        self.assertEqual(len(c.asked), 2)

    def test_words_that_mean_try_again(self):
        for s in ("再试试", "再试一次吧。", "那你再试试看", "充好了", "我充值了", "续费了，再试一下", "额度恢复了", "try again", "Try again now."):
            self.assertTrue(quota.AGAIN.fullmatch(s), s)
        for s in ("再来一次", "再试试那个按钮", "充电了", "试试", "恢复一下窗口", "手机充好了吗"):
            self.assertFalse(quota.AGAIN.fullmatch(s), s)

    def test_another_key_is_not_held_back(self):
        c = self.cloud(PLAN, words("因为里面在聚变。"))
        self.hear(self.brain(c), TALK)
        self.assertIn("聚变", self.hear(self.brain(c, key="k-other"), TALK))


class Spare(Case):
    def test_same_account_is_not_tried_in_vain(self):
        c = self.cloud(PLAN)
        b = self.brain(c)
        b.transport.spare["m"] = "m2"
        self.hear(b, TALK)
        self.hear(b, DO)
        self.assertEqual([x["model"] for x in c.asked], ["m"])

    def test_only_this_models_free_quota_is_gone_so_the_spare_answers(self):
        c = self.cloud(lambda body: FREE if body["model"] == "m" else words("因为里面在聚变。"))
        b = self.brain(c)
        b.transport.spare["m"] = "m2"
        self.assertIn("聚变", self.hear(b, TALK))
        self.assertIn("聚变", self.hear(b, TALK))
        self.assertEqual([x["model"] for x in c.asked], ["m", "m2", "m2"])

    def test_no_quota_is_not_remembered_as_no_spare(self):
        """以前：没额度的时候启动，找备用的型号全失败，记成“这家没有备用的”，一个星期不再找。"""
        c = self.cloud(PLAN)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(first_run.where, "DATA", Path(d)):
            self.assertEqual(first_run.spare_for({"base_url": c.url, "api_key": "k", "model": "m", "auth": "bearer", "wire_format": "openai_chat"}), "")
            self.assertFalse((Path(d) / "spare-model.json").exists())
        self.assertEqual(len(c.asked), 1)

    def test_a_video_is_not_dropped_because_of_quota(self):
        b = self.brain(self.cloud(PLAN))
        p = b._desktop_runner.planner
        p.clips = True
        with mock.patch("desktop.deepseek._drop_clip", return_value=True) as drop:      # 以前当成“这个型号不收视频”，以后都不给它看了
            self.hear(b, DO)
        self.assertFalse(drop.called)
        self.assertTrue(p.clips)


class Settings(Case):
    def service(self, url, key="k"):
        s = server.VoiceService.__new__(server.VoiceService)
        ep = {"base_url": url, "api_key": key, "model": "m", "auth": "bearer", "wire_format": "openai_chat"}
        s.settings = SimpleNamespace(persist=False, load_error="", endpoint_for=lambda _: ep, get=lambda k: "direct" if k == "brain_mode" else {})
        s.settings_transport, s.a, s.listeners = None, SimpleNamespace(no_mic=True), {}
        s._is_direct_mode = s._direct_brain_alive = lambda: True
        s.muted, s.events = False, []
        s.emit_state = mock.Mock()
        s.emit = lambda t, **k: s.events.append(t)
        return s

    def test_the_test_button_says_quota_and_asks_once(self):
        c = self.cloud(PLAN)
        r = self.service(c.url).test_settings_connection({"look": True})
        self.assertFalse(r["ok"])
        self.assertFalse(r.get("unfit"))
        self.assertTrue(r["error"].startswith("模型的额度用完了"), r["error"])
        self.assertEqual(len(c.asked), 1)

    def test_trying_out_another_key_does_not_change_the_ring(self):
        """没存的那把没额度，不等于平时用的那把没额度。"""
        s = self.service(self.cloud(PLAN).url)
        r = s.test_settings_connection({"api_key": "k-other"})
        self.assertIn("额度", r["error"])
        self.assertEqual(quota.status(), "")

    def test_owing_money_is_not_blamed_on_the_model(self):
        """以前：回 400 又说欠费的，会说成“此模型不可用，请更换多模态模型”，还不让存。"""
        c = self.cloud((400, OWED[1]))
        e = first_run.exam({"base_url": c.url, "api_key": "k", "model": "m", "auth": "bearer", "wire_format": "openai_chat"})
        self.assertFalse(e["unfit"], e)
        self.assertIn("额度", e["error"])

    def test_connecting_does_not_try_every_model(self):
        c = self.cloud(PLAN)
        r = first_run.act(settings_store.SettingsStore.memory(), {"action": "connect", "preset": "custom", "api_key": "k", "base_url": c.url})
        self.assertFalse(r["ok"])
        self.assertIn("额度用完了", r["error"])
        self.assertEqual(len(c.asked), 1)

    def test_the_ring_shows_it_until_it_is_back(self):
        s = self.service("http://127.0.0.1:9/v1")
        with mock.patch.object(server.first_run, "permissions", lambda: {}):
            self.assertEqual(s.limit(), "")
            s.control_state = s.state = lambda: {}
            s.control("cloud", {"why": "听得到，模型这周的额度用完了（周一零点恢复）：只会做简单的事", "until": time.time() + 60})
            self.assertIn("额度用完了", s.limit())
            s._cloud = (s._cloud[0], time.time() - 1)      # 到点了
            self.assertEqual(s.limit(), "")
            s.control("cloud", {"why": "听得到，模型的额度用完了：只会做简单的事", "until": 0})
            self.assertIn("额度", s.limit())
            s.control("cloud", {"why": "", "until": 0})
            self.assertEqual(s.limit(), "")

    def test_a_good_test_brings_everything_back(self):
        c = self.cloud((200, {"choices": [{"message": {"content": "ok"}}]}))
        s = self.service(c.url)
        s._cloud = ("听得到，模型的额度用完了：只会做简单的事", 0.0)
        with mock.patch.object(server.first_run, "permissions", lambda: {}):
            self.assertTrue(s.test_settings_connection({})["ok"])
            self.assertEqual(s.limit(), "")
        self.assertIn("cloud_ok", s.events)      # 大脑听到就不再等

    def test_saying_try_again_is_heard(self):
        s = self.service("http://127.0.0.1:9/v1")
        s.gate, s.selective, s.taking_notes = attention.Gate(), lambda: True, lambda: False
        with mock.patch.object(server.first_run, "permissions", lambda: {}):
            self.assertEqual(s.for_me("充好了"), "")
            s._cloud = ("听得到，模型的额度用完了：只会做简单的事", 0.0)
            self.assertEqual(s.for_me("充好了"), "充好了")

    def test_the_brain_tells_the_ring(self):
        told = []
        quota.listeners.append(lambda: told.append(quota.status()))
        self.addCleanup(quota.listeners.pop)
        c = self.cloud(FIVE, words("因为里面在聚变。"))
        b = self.brain(c)
        self.hear(b, TALK)
        self.assertRegex(told[-1], "五小时的额度用完了（最晚.+恢复）")
        self.assertIn("聚变", self.hear(b, "再试试"))
        self.assertEqual(told[-1], "")

    def test_the_pages_know_what_to_show(self):
        ring, page = ((ROOT / "app" / "ui" / n).read_text("utf-8") for n in ("index.html", "settings.html"))
        self.assertIn('/额度/.test(say) ? [{ label: "再试试"', ring)
        self.assertIn('"没额度了，简单的事照办"', ring)      # 不能还写“还不能动手”
        self.assertIn("模型：没额度了", page)
        for kind in (quota.HOUR, quota.WEEK, quota.MONTH, quota.PLAN, quota.FREE, quota.CAP, quota.OWED, quota.OVER, quota.SOON):
            self.assertIn("额度", quota._NO[kind][0])      # 两个页面都靠这两个字认


class Agents(unittest.TestCase):
    def test_too_fast_is_not_used_up(self):
        self.assertIn("额度用完了", coder.Coder._why("Claude usage limit reached"))
        self.assertIn("太忙", coder.Coder._why("API Error: 429 rate_limit_error"))


if __name__ == "__main__":
    unittest.main()
