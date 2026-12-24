"""像个伙伴：说“跟你没关系，你别吵”，它马上住嘴、回一句暖的、然后真的安静；电视里说的不算。纯离线，模型都是假的。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import attention  # noqa: E402
import converse  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402
import smart_ack  # noqa: E402
import usage  # noqa: E402

KEY = "sk-fake"
AWAY = ("跟你没关系", "你别吵", "别吵了", "没跟你说话", "不是跟你说的", "你安静一会儿", "没你的事", "跟你没关系，你别吵。", "哎呀，没跟你说话，别吵了", "这事跟你没关系",
        "不关你的事", "你先别说话", "别插嘴", "我没跟你说话", "没叫你", "你安静点行不行", "跟你没关系啊你别吵了")
OTHER = ("停", "闭嘴", "安静", "别说了", "别听了", "打开微信", "你们别吵了", "他说跟你没关系", "跟他没关系", "别吵醒孩子", "这两件事没关系", "你别吵着弟弟写作业", "把声音关了",
         "没你的事我就先走了", "安静模式", "安静一点的", "电脑别出声了", "我们别吵了好好说", "不是这个", "跟你没关系的人你别管")


class Fake:
    """假模型：记下问了什么，回给定的话。"""
    def __init__(self, reply="好，你忙你的，我歇会儿", delay=0.0, exc=None):
        self.reply, self.delay, self.exc, self.asked = reply, delay, exc, []

    def post(self, url, body, headers, timeout):
        import json
        self.asked.append(json.loads(body.decode("utf-8")))
        time.sleep(self.delay)
        if self.exc:
            raise self.exc
        data = json.dumps({"choices": [{"message": {"content": self.reply}}], "usage": {"prompt_tokens": 200, "completion_tokens": 9}}).encode("utf-8")
        return SimpleNamespace(read=lambda *a: data, finish=lambda drain=True: None)


def engine(reply=None, style="", **k):
    st = settings_store.SettingsStore.memory()
    st.update({"smart_ack": {"style_hint": style}, **({"chat": {"base_url": "https://x.test/v1", "api_key": KEY, "model": "flash"}} if reply is not None else {})})
    return smart_ack.SmartAckEngine(st, resolver=lambda: settings_store.resolve_chat_endpoint(st, env={}, opencode_cfg=False), transport=Fake(reply or "", **k))


class Words(unittest.TestCase):
    """哪些话算让它别吵，什么时候算冲着它说的。"""
    def gate(self, **k):
        self.now = 1000.0
        return attention.Gate(clock=lambda: self.now, **k)

    def test_ways_to_send_it_away(self):
        for s in AWAY:
            self.assertTrue(attention.sent_away(s), s)
        for s in OTHER:
            self.assertFalse(attention.sent_away(s), s)

    def test_a_tv_line_is_left_alone(self):
        for s in AWAY:
            self.assertFalse(self.gate().judge(s).ok, s)                 # 没跟它打交道
            g = self.gate()
            g.took("打开微信")
            g.replied("打开了。")
            self.now += 40
            self.assertFalse(g.judge(s).ok, s)                           # 隔久了
            g = self.gate()
            g.took("视频里漏进来的一句", sure=False)                      # 没把握收下的一句，它也没出声
            self.assertFalse(g.judge(s).ok, s)

    def test_meant_for_it(self):
        for s in AWAY:
            g = self.gate()
            g.took("打开微信")
            g.replied("打开了。")
            self.now += 10
            self.assertEqual(g.judge(s).why, "away", s)
            self.assertEqual(self.gate(talking=lambda: True).judge(s).why, "away", s)
            v = self.gate().judge("仓颉，" + s)
            self.assertTrue(v.ok and attention.sent_away(v.text), s)

    def test_words_to_write_down_are_not_about_it(self):
        g = self.gate()
        g.took("给王伟发消息")
        g.replied("要跟他说什么？")
        self.now += 3
        self.assertEqual(g.judge("你别吵").why, "answer")
        g = self.gate()
        g.took("周末去哪玩好")
        g.replied("看你喜欢热闹还是安静？", chat=True)
        self.now += 3
        self.assertEqual(g.judge("安静一点").why, "answer")
        g = self.gate()
        g.took("给王伟发消息告诉")
        self.now += 2
        self.assertEqual(g.judge("别吵了").why, "rest")


class Line(unittest.TestCase):
    """回的那一句。"""
    def test_every_ready_line_is_fit_to_say(self):
        for s in smart_ack.AWAY_LINES + smart_ack.AWAY_NOT_ME + smart_ack.AWAY_NIGHT:
            self.assertEqual(smart_ack.away_line(s), s)

    def test_unfit_answers_are_replaced(self):
        for bad in ("你怎么了？", "需要我做什么吗", "那你早点休息", "记得喝水哦", "好吧，人家好委屈", "对不起，我错了", "我已经把声音关了", "好的😊", "好。那我先不说话。你忙。",
                    "嗯嗯，我知道了，你先忙，我就在旁边安安静静地等你忙完", "", "OK, I'll be quiet"):
            e = engine(bad)
            line, source = e.away("你别吵", hour=15)
            self.assertEqual(source, "fallback", bad)
            self.assertIn(line, smart_ack.AWAY_LINES)

    def test_the_model_finds_the_words(self):
        e = engine("好，你们聊，我歇会儿～", style="沉稳一点")
        self.assertEqual(e.away("跟你没关系", known=lambda: "用户性子急", hour=23), ("好，你们聊，我歇会儿。", "ai"))
        q = e.transport.asked[0]
        self.assertLessEqual(q["max_tokens"], 24)
        self.assertNotEqual((q.get("thinking") or {}).get("type"), "enabled")
        said = q["messages"][-1]["content"]
        for part in ("跟你没关系", "23点", "沉稳一点", "用户性子急"):
            self.assertIn(part, said)

    def test_slow_or_broken_model_never_holds_it_up(self):
        for e in (engine("好，你忙", delay=4.0), engine("好，你忙", exc=OSError("断网"))):
            t0 = time.monotonic()
            self.assertEqual(e.away("你别吵")[1], "fallback")
            self.assertLess(time.monotonic() - t0, 2.2)

    def test_never_the_same_twice_in_a_row(self):
        for e in (engine(), engine("好，我歇会儿")):
            got = [e.away("你别吵")[0] for _ in range(30)]
            self.assertTrue(all(a != b for a, b in zip(got, got[1:])))

    def test_told_what_it_said_lately(self):
        """真试过：不告诉它，十二句里六句都是“我安静待着”。"""
        e = engine("好，你忙")
        first = e.away("你别吵", hour=15)[0]
        self.assertIn(first.rstrip("。"), e.away_prompt("别吵了", 15))
        self.assertNotIn("最近回过", engine("好，你忙").away_prompt("别吵了", 15))

    def test_counted_like_every_other_call(self):
        with mock.patch.object(settings_store, "METER") as meter:
            engine("好，你忙").away("你别吵")
        self.assertEqual([c[0][0] for c in meter.call_args_list], ["ack"])
        self.assertIn("ack", usage.KINDS)


class Service(unittest.TestCase):
    """真的从 got_speech 走一遍：住嘴、回一句、安静。"""
    def setUp(self):
        self.s = s = object.__new__(server.VoiceService)
        s.init_state(SimpleNamespace(out="x.wav", speed=1.15, barge_in=False, port=8765, no_history=True), realtime=False)
        s.voice = SimpleNamespace(sr=16000, say=lambda t, speed: np.zeros(1600, np.float32))
        self.left = 0
        s.player = SimpleNamespace(push=lambda x: None, stop=self.stop, busy=lambda tail=0.3: self.left > 0, paused=False)
        s.ducker = mock.MagicMock()
        s.listeners = {server.DIRECT_AGENT: 1}
        s._is_direct_mode = lambda: True
        self.events = []
        s.emit = lambda kind, **k: self.events.append((kind, k))
        self.seg = np.full(16000, 0.05, np.float32)

    def stop(self):
        self.left = 0

    def hear(self, text, **k):
        self.events[:] = []
        self.s.got_speech(self.seg, 0.3, ready=text, **k)

    def lines(self, wait=1.0):
        end = time.monotonic() + wait
        while time.monotonic() < end and not [1 for t, _ in self.events if t == "agent"]:
            time.sleep(0.01)
        self.s.wait_async_idle(3)
        return [k["text"] for t, k in self.events if t == "agent"]

    def worked(self):
        self.s.gate.took("打开微信")
        self.s.gate.replied("打开了。")

    def test_one_warm_line_then_really_quiet(self):
        self.worked()
        self.hear("跟你没关系，你别吵")
        self.assertEqual(len(self.lines()), 1)
        self.assertFalse(self.s.muted)                               # 收音还开着
        self.assertTrue(self.s.utter.empty() and self.s._direct_utter.empty())      # 没惊动大脑
        self.assertFalse(self.s.gate.engaged())
        self.hear("不是这个")                                        # 不留接话的口子
        self.assertIn("ignored", [t for t, _ in self.events])
        self.hear("打开微信")                                        # 口令照样马上办
        self.assertTrue([1 for t, k in self.events if t == "user" and k["queued"]])

    def test_said_again_gets_no_words(self):
        self.worked()
        self.hear("你别吵")
        self.assertEqual(len(self.lines()), 1)
        self.hear("仓颉，别吵了")
        self.assertEqual(self.lines(0.3), [])

    def test_a_tv_line_makes_no_sound(self):
        for text in AWAY:
            self.hear(text)
            self.assertEqual([t for t, _ in self.events if t in ("user", "agent", "interrupted")], [], text)

    def test_speaking_stops_at_once(self):
        import threading
        self.left = 1
        t = threading.Thread(target=self.s.say, args=(server.DIRECT_AGENT, "今天的天气不错适合出门走走"))
        t.start()
        end = time.monotonic() + 2
        while not self.s.speaking_agent and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.05)
        self.hear("你别吵")
        self.assertEqual(self.left, 0)
        t.join(1.0)
        self.assertFalse(t.is_alive())                               # 不再干等他接着说
        self.assertEqual(len(self.lines()), 1)
        self.assertFalse(self.s.gate.engaged())

    def test_typed_works_too(self):
        self.assertFalse(self.s.submit_text("没跟你说话")["queued"])
        self.assertEqual(len(self.lines()), 1)

    def test_a_stranger_is_still_turned_away(self):
        self.worked()
        with mock.patch.object(self.s.voices, "allows", return_value=False):
            self.hear("你别吵")
        self.assertEqual(self.lines(0.2), [])


class Tone(unittest.TestCase):
    """平时聊天也是伙伴的口气；他自己设的语气说了算。"""
    def test_his_own_style_reaches_the_chat(self):
        brain = SimpleNamespace(config=SimpleNamespace(desktop_enabled=False), style=lambda: "活泼一点")
        self.assertIn("活泼一点", converse.materials("你好", brain)[0])
        brain.style = lambda: ""
        self.assertNotIn("想要的语气", converse.materials("你好", brain)[0])
        self.assertIn("他想要的语气", converse.SYSTEM)

    def test_a_sigh_is_never_met_with_silence(self):
        for s in ("论文又被退回来了，好烦", "今天真的好累啊", "我睡不着"):
            self.assertTrue(converse.sigh(s), s)
        for s in ("把好烦这首歌放一下", "他说好累然后就走了", "困难的那道题", "打开微信"):
            self.assertEqual(converse.sigh(s), "", s)

    def test_heart_to_heart_goes_straight_to_chat(self):
        for s in ("我好累", "今天好累啊", "好烦", "你真棒", "晚安", "我去睡了", "干得漂亮"):
            self.assertEqual(converse.route(s), "talk", s)
        for s in ("打开微信", "关机", "好", "快", "不好"):
            self.assertNotEqual(converse.route(s), "talk", s)


if __name__ == "__main__":
    unittest.main()
