"""是谁在说话：没人登记时什么都不变；登记过以后，拿不准就照旧，只拦明明白白不该听的。"""
import json
import os
import stat
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import attention
import server
import voices

ROOT = Path(__file__).resolve().parent.parent
SR = voices.SR


def said(who: int, seconds: float = 1.5, close: float = 1.0) -> np.ndarray:
    """假的声音：第一个样点记着是谁、有多像，后面是能听见的声音。"""
    x = np.full(int(seconds * SR), 0.1, np.float32)
    x[::2] *= -1
    x[:160] = 0.1 + who * 0.01      # 前 10 毫秒是平的，高低就是“谁”
    x[160:320] = 0.1 * close
    return x


def run(x: np.ndarray) -> np.ndarray:
    who, close = int(round((float(x[0]) - 0.1) * 100)), float(x[160]) * 10
    v = np.zeros(40, np.float32)
    v[who], v[30] = close, np.sqrt(max(0.0, 1 - close ** 2))
    return v


def model(ready=True):
    return types.SimpleNamespace(ready=lambda: ready, start=lambda: None, folder=Path("."), status=lambda: {"ready": ready, "busy": False, "got": 0, "total": 0, "name": "", "error": ""})


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.now = Path(d.name) / "voices", 1000.0
        self.v = self.make()

    def make(self, **k):
        return voices.Voices(self.dir, run=k.pop("run", run), model=k.pop("model", model()), clock=lambda: self.now, **k)

    def enrol(self, name, who, v=None, pid=""):
        v = v or self.v
        self.assertTrue(v.act({"action": "enrol", "agree": True, "name": name, "id": pid})["ok"])
        for s in voices.SAY:
            self.assertTrue(v.taking(said(who), s))
        self.assertIsNone(v.asking)
        return next(p["id"] for p in v.people if p["name"] == name)

    def ok(self, seg, text, v=None, gate=None, ready=None):
        return (v or self.v).allows(seg, text, gate or attention.Gate(), ready)


class Off(Base):
    def test_nobody_enrolled_changes_nothing(self):
        heard = []
        v = self.make(run=lambda x: heard.append(1) or run(x))
        self.assertFalse(v.on)
        for t in ("打开微信", "今天天气不错", "停"):
            self.assertTrue(self.ok(said(3), t, v))
        v.ahead(said(3), "打开微信", True, attention.Gate())
        self.assertFalse(v.taking(said(3), "打开微信"))
        self.assertEqual(heard, [])                    # 一次都没算
        self.assertFalse(self.dir.exists())            # 什么都没存

    def test_no_model_or_a_broken_one_is_the_same_as_today(self):
        self.enrol("妈妈", 1)
        v = self.make(run=None, model=model(False))
        self.assertEqual(len(v.people), 1)
        self.assertTrue(self.ok(said(5), "打开微信", v))
        def bad(x):
            raise RuntimeError("坏了")
        self.assertTrue(self.ok(said(5), "打开微信", self.make(run=bad)))
        self.assertTrue(self.ok(said(5), "打开微信", self.make(run=lambda x: np.full(40, np.nan, np.float32))))

    def test_enrolling_needs_consent(self):
        self.assertFalse(self.v.act({"action": "enrol", "name": "妈妈"})["ok"])
        self.assertEqual(self.v.status()["model"]["size"], voices.MODEL[3])

    def test_the_model_is_fetched_only_when_somebody_enrols(self):
        got, m = [], model(False)
        m.start = lambda: got.append(1)
        v = self.make(run=None, model=m)
        v.status(); self.ok(said(1), "打开微信", v); v.hello(said(1), "打开微信")
        time.sleep(0.05)
        self.assertEqual(got, [])
        told = []
        v.tell = told.append
        with mock.patch.object(voices, "_open", return_value=run):
            self.assertIn("28 MB", v.hello(said(1), "记住我的声音，我是小王"))
            self.assertFalse(v.taking(said(1), "打开微信"))      # 下载的时候照常听他的
            self.assertTrue(self.ok(said(5), "打开微信", v))
            m.ready = lambda: True
            for _ in range(100):
                if told:
                    break
                time.sleep(0.05)
        self.assertEqual((got, [p["name"] for p in v.people]), ([1], ["小王"]))      # 自己下好、自己记住，不用再说一遍
        self.assertIn("记住小王的声音了", told[0])

    def test_deleting_everyone_stops_waiting_for_the_model(self):
        v = self.make(run=None, model=model(False))
        v.hello(said(1), "记住我的声音，我是小王")
        v.act({"action": "wipe"})
        for _ in range(60):
            if not v._loading:
                break
            time.sleep(0.05)
        self.assertEqual((v._loading, v.people, v.on), (False, [], False))


class Who(Base):
    def setUp(self):
        super().setUp()
        self.mum, self.dad = self.enrol("妈妈", 1), self.enrol("爸爸", 2)

    def test_everyone_enrolled_is_heard_and_named(self):
        for who, name in ((1, "妈妈"), (2, "爸爸")):
            self.assertTrue(self.ok(said(who), "打开微信"))
            self.assertEqual(self.v.status()["last"], {"kind": "known", "name": name})

    def test_each_person_can_be_ignored(self):
        self.v.act({"action": "obey", "id": self.dad, "value": False})
        self.assertFalse(self.ok(said(2), "打开微信"))
        self.assertTrue(self.ok(said(1), "打开微信"))

    def test_a_stranger_has_to_call_its_name(self):
        self.assertFalse(self.ok(said(5), "打开微信"))
        self.assertTrue(self.ok(said(5), "仓颉，打开微信"))

    def test_nobody_is_ever_locked_out(self):
        for p in (self.mum, self.dad):
            self.v.act({"action": "obey", "id": p, "value": False})
        for who in (1, 2, 5):      # 谁叫它名字、谁说停，都理；哪怕把自己设成了不算数
            self.assertFalse(self.ok(said(who), "打开微信"))
            self.assertTrue(self.ok(said(who), "电脑，打开微信"))
            self.assertTrue(self.ok(said(who), "停"))
            self.now += 60

    def test_a_strangers_answer_counts_after_it_was_called(self):
        g = attention.Gate(clock=lambda: self.now)
        self.assertTrue(self.ok(said(5), "仓颉，提醒我开会", gate=g))
        g.took("提醒我开会"); g.replied("几点提醒你？")
        self.now += 3
        self.assertTrue(self.ok(said(5), "下午三点", gate=g))
        self.now += voices.GUEST_S + 1
        self.assertFalse(self.ok(said(5), "打开微信", gate=g))

    def test_unsure_is_the_same_as_today(self):
        for s in (0.5, 1.0, 2.0, 3.0):
            low, high, _ = voices.limits(s)
            self.assertTrue(self.ok(said(1, s, (low + high) / 2), "打开微信"), s)
            self.assertEqual(self.v.last["kind"], "unsure")
        self.assertTrue(self.ok(said(5, 0.3), "打开微信"))      # 太短，不认

    def test_too_alike_to_tell_is_unsure_not_wrong(self):
        self.v.people[1]["mean"] = self.v.people[0]["mean"].copy()
        self.v.people[1]["obey"] = False
        self.assertTrue(self.ok(said(1), "打开微信"))
        self.assertEqual(self.v.last["kind"], "unsure")

    def test_said_again_is_let_through(self):
        self.assertFalse(self.ok(said(5), "打开微信"))
        self.now += 5
        self.assertTrue(self.ok(said(5), "打开微信。"))
        self.assertFalse(self.ok(said(5), "打开浏览器"))
        self.now += voices.AGAIN_S + 1
        self.assertFalse(self.ok(said(5), "打开浏览器"))

    def test_stop_is_obeyed_from_anyone(self):
        for t in ("停", "停！", "停下", "停一下", "暂停", "取消", "stop"):
            self.assertTrue(self.ok(said(5), t), t)

    def test_dictation_takes_down_only_the_right_people(self):
        t = "今天天气真不错我觉得"
        self.assertTrue(self.ok(said(5), t))                    # 平时：文字那道门自己会挡
        self.assertFalse(self.v.allows(said(5), t, attention.Gate(), None, True))
        self.assertTrue(self.v.allows(said(1), t, attention.Gate(), None, True))

    def asked(self, q="要发给谁？"):
        g = attention.Gate(clock=lambda: self.now)
        v = g.judge("打开微信"); g.took(v.text, v.sure)
        g.replied(q); self.now += 2
        return g

    def test_known_voice_may_answer_anything(self):
        odd = "楼下那家店的老板"
        for who, want in ((1, True), (7, False)):      # 登记过的人答得再怪也收；别人的声音，字对不上就不收
            g = self.asked()
            self.assertFalse(g.judge(odd, peek=True).ok)
            ok = self.v.allows(said(who), odd, g)
            self.assertEqual(want, ok and g.judge(odd).ok, who)
            self.assertFalse(g.vouched)      # 只管这一句

    def test_heard_once_and_only_when_it_is_an_order(self):
        n = []
        self.v._run = lambda x: n.append(1) or run(x)
        self.ok(said(5), "今天天气真不错我觉得")
        self.assertEqual(len(n), 0)                    # 本来就不理的，不费这个劲
        self.v.ahead(said(1), "打开微信", True, attention.Gate())
        self.assertTrue(self.ok(said(1), "打开微信", ready="打开微信"))
        self.assertEqual(len(n), 1)                    # 停顿时听过了，不再听第二遍
        self.ok(said(1), "打开微信", ready="打开微信")
        self.assertEqual(len(n), 2)                    # 上一句的结果不留给下一句


class Keeping(Base):
    def test_removing_one_leaves_the_others(self):
        a, b = self.enrol("妈妈", 1), self.enrol("爸爸", 2)
        self.v.act({"action": "remove", "id": a})
        self.assertEqual([p.stem for p in self.dir.glob("*.json")], [b])
        self.assertEqual([p["name"] for p in self.make().people], ["爸爸"])

    def test_wipe_leaves_nothing(self):
        self.enrol("妈妈", 1)
        self.v.act({"action": "wipe"})
        self.assertEqual(list(self.dir.iterdir()), [])
        self.assertFalse(self.v.on)

    def test_rename_and_choices_survive_a_restart(self):
        a = self.enrol("妈妈", 1)
        self.enrol("爸爸", 2)
        self.assertFalse(self.v.act({"action": "rename", "id": a, "name": "爸爸"})["ok"])
        self.v.act({"action": "rename", "id": a, "name": "老妈"})
        self.v.act({"action": "obey", "id": a, "value": False})
        v = self.make()
        self.assertEqual([(p["name"], p["obey"]) for p in v.people], [("老妈", False), ("爸爸", True)])

    def test_redo_replaces_only_that_voice(self):
        a, b = self.enrol("妈妈", 1), self.enrol("爸爸", 2)
        self.v.act({"action": "obey", "id": a, "value": False})
        self.enrol("妈妈", 7, pid=a)
        self.assertEqual([p["id"] for p in self.v.people], [a, b])
        self.assertFalse(self.ok(said(7), "打开微信"))      # 听不听的选择没变
        self.assertTrue(self.ok(said(2), "打开微信"))

    def test_the_file_is_private_and_a_bad_one_is_skipped(self):
        a = self.enrol("妈妈", 1)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.dir / f"{a}.json").stat().st_mode), 0o600)
        (self.dir / "zz.json").write_text("{坏的", "utf-8")
        self.assertEqual(len(self.make().people), 1)

    def test_voiceprints_never_leave(self):
        with mock.patch("builtins.print") as p:
            a = self.enrol("妈妈", 1)
            self.ok(said(1), "打开微信")
            self.ok(said(5), "打开微信")
        self.assertFalse(p.called)
        self.assertNotIn("voice", json.dumps(self.v.status()))
        self.assertEqual(set(json.loads((self.dir / f"{a}.json").read_text("utf-8"))), {"name", "obey", "at", "model", "voice", "more"})

    def test_not_kept_when_running_offline(self):
        v = self.make(persist=False)
        self.enrol("妈妈", 1, v)
        self.assertFalse(self.dir.exists())


class Enrolling(Base):
    def test_other_talk_is_not_taken_in(self):
        self.v.act({"action": "enrol", "agree": True, "name": "妈妈"})
        self.assertTrue(self.v.taking(said(5), "欢迎来到今天的节目"))
        self.assertEqual(self.v.status()["asking"]["n"], 0)
        self.assertTrue(self.v.taking(said(1), voices.SAY[0] + "。"))
        self.assertEqual(self.v.status()["asking"]["n"], 1)

    def test_another_voice_in_the_middle_is_asked_again(self):
        self.v.act({"action": "enrol", "agree": True, "name": "妈妈"})
        for s in voices.SAY[:2]:
            self.v.taking(said(1), s)
        self.v.taking(said(5), voices.SAY[2])
        self.assertEqual(self.v.status()["asking"]["n"], 2)
        self.assertIn("另一个人", self.v.status()["asking"]["note"])
        for s in voices.SAY[2:]:
            self.v.taking(said(1), s)
        self.assertEqual(len(self.v.people), 1)

    def test_it_gives_up_when_left_alone(self):
        self.v.act({"action": "enrol", "agree": True, "name": "妈妈"})
        self.now += voices.ENROL_S + 1
        self.assertFalse(self.v.taking(said(1), "打开微信"))
        self.assertEqual(self.v.people, [])

    def test_stop_still_stops_while_enrolling(self):
        self.v.act({"action": "enrol", "agree": True, "name": "妈妈"})
        self.assertFalse(self.v.taking(said(1), "停"))


class ByMouth(Base):
    """开口说一句就登记好；以后边用边学，外人混不进来。"""

    def test_one_sentence_is_enough_for_several_people(self):
        for who, t in ((1, "记住我的声音，我是小王。"), (2, "帮我记住我的声音，我叫 Amy"), (3, "登记我的声音我的名字是李明")):
            self.assertIn("记住", self.v.hello(said(who, 2.5), t))
        self.assertEqual([p["name"] for p in self.v.people], ["小王", "Amy", "李明"])
        self.assertFalse(self.ok(said(5), "打开微信"))
        self.assertTrue(self.ok(said(2), "打开微信"))

    def test_other_things_to_remember_are_not_this(self):
        for t in ("记住我的声音很难听", "记住我是小王", "记住我的生日是五月三号", "把我的声音调大", "打开微信"):
            self.assertEqual(self.v.hello(said(1, 2.5), t), "", t)
        self.assertIn("名字", self.v.hello(said(1, 2.5), "记住我的声音"))
        self.assertEqual(self.v.people, [])

    def test_saying_a_name_does_not_replace_that_person(self):
        self.v.hello(said(1, 2.5), "记住我的声音，我是小王")
        self.assertIn("已经有一个小王", self.v.hello(said(5, 2.5), "记住我的声音，我是小王"))
        self.assertIn("我记得你", self.v.hello(said(1, 2.5), "记住我的声音，我是小王"))
        self.assertIn("听着是小王", self.v.hello(said(1, 2.5), "记住我的声音，我是小李"))
        self.assertEqual(len(self.v.people), 1)
        self.assertFalse(self.ok(said(5), "打开微信"))

    def test_only_a_very_close_voice_is_learned(self):
        self.v.hello(said(1, 2.5), "记住我的声音，我是小王")
        p = self.v.people[0]
        high = voices.limits(1.5)[1]
        for close, n in ((high + 0.02, 0), (high + voices.LEARN + 0.02, 1), (0.99, 2)):
            self.assertTrue(self.ok(said(1, 1.5, close), "打开微信"))
            self.assertEqual(len(p["more"]), n, close)
        self.ok(said(1, 0.7), "打开微信")
        self.ok(said(5), "打开浏览器")
        self.assertEqual(len(p["more"]), 2)
        for _ in range(voices.MORE + 5):
            self.ok(said(1), "打开微信")
        self.assertEqual(len(p["more"]), voices.MORE)
        self.assertEqual(len(self.make().people[0]["more"]), voices.MORE)

    def test_a_voice_cannot_drift_towards_someone_else(self):
        """每次只歪一点点，也走不远：学不学只看登记时的那几句。"""
        turn = lambda x: np.r_[np.cos(x[160]), np.sin(x[160]), np.zeros(38)].astype(np.float32)      # noqa: E731
        def at(a):
            x = said(1, 1.5); x[160] = a
            return x
        v = self.make(run=turn)
        v.hello(at(0.0), "记住我的声音，我是小王")
        for a in np.linspace(0, 1.5, 200):
            self.ok(at(a), "打开微信", v)
        far = min(float(e @ v.people[0]["base"]) for e in v.people[0]["more"])
        self.assertGreaterEqual(far, voices.limits(1.5)[1] + voices.LEARN - 1e-4)

    def test_a_deleted_person_does_not_come_back(self):
        self.v.hello(said(1, 2.5), "记住我的声音，我是小王")
        p = self.v.people[0]
        self.v.act({"action": "remove", "id": p["id"]})
        self.v._learn(p, run(said(1)))
        self.assertEqual(list(self.dir.glob("*")), [])

    def test_the_address_follows_the_same_setting(self):
        m = model(); m.route = types.SimpleNamespace(pick=None)
        self.make(model=m, pick=lambda: "mirror1")
        self.assertEqual(m.route.pick(), "mirror1")


class InTheServer(unittest.TestCase):
    """真的从 got_speech 走一遍。"""
    def setUp(self):
        a = types.SimpleNamespace(out="x.wav", port=0, no_history=True, history_dir="", config="", threads=1, barge_in=False, no_mic=True)
        self.s = server.VoiceService.__new__(server.VoiceService)
        self.s.init_state(a)
        self.events = []
        self.s.emit = lambda t, **k: self.events.append((t, k))
        self.s.recognize = lambda seg: self.text
        self.s.listeners = {"agent": 1}

    def hear(self, who, text):
        self.text, self.events[:] = text, []
        self.s.got_speech(said(who), 0.3)
        return [k.get("why") or t for t, k in self.events if t in ("user", "ignored")]

    def test_only_strangers_are_turned_away(self):
        self.assertEqual(self.hear(5, "打开微信"), ["user"])      # 没人登记
        v = self.s.voices = voices.Voices(persist=False, run=run, model=model())
        v.act({"action": "enrol", "agree": True, "name": "妈妈"})
        for t in voices.SAY:
            self.assertEqual(self.hear(1, t), [])                 # 念的不是吩咐
        self.assertEqual(self.hear(1, "打开微信"), ["user"])
        self.assertEqual(self.hear(5, "打开浏览器"), ["voice"])
        self.assertEqual(self.hear(5, "仓颉，打开浏览器"), ["user"])

    def test_enrolled_by_saying_so(self):
        self.s.voices = voices.Voices(persist=False, run=run, model=model())
        with mock.patch.object(self.s, "say_async") as say:
            self.assertEqual(self.hear(1, "记住我的声音，我是小王"), ["user"])
            self.assertIn("记住小王的声音了", say.call_args[0][1])
            self.assertEqual(self.hear(5, "记住我的声音，我是小李"), ["voice"])      # 已经有人了，外人要先叫它一声
            self.assertEqual(self.hear(5, "电脑，记住我的声音，我是小李"), ["user"])
        self.assertEqual([p["name"] for p in self.s.voices.people], ["小王", "小李"])

    def test_typing_is_never_checked(self):
        self.s.voices = voices.Voices(persist=False, run=run, model=model())
        self.s.voices.hello(said(1, 2.5), "记住我的声音，我是小王")
        with mock.patch.object(self.s.voices, "allows") as asked:
            self.assertTrue(self.s.submit_text("打开微信")["ok"])
        self.assertFalse(asked.called)


class Page(unittest.TestCase):
    def test_the_settings_page_says_what_it_is(self):
        html = (ROOT / "app/ui/settings.html").read_text("utf-8")
        for t in ("听谁的", "不是锁", "只在这台电脑里", "本人同意", "全部删掉", "记住我的声音", "叫一声“电脑”", "/api/voices"):
            self.assertIn(t, html)


class Asked(unittest.TestCase):
    """它办事时问了一句：真回答要收，旁边视频里随便一句不能当成回答。"""

    def rate(self, q, lines):
        n = 0
        for t in lines:
            g = attention.Gate(clock=lambda: 1000.0)
            v = g.judge("打开微信"); g.took(v.text, v.sure); g.replied(q)
            n += g.judge(t).ok
        return n / len(lines)

    def test_answers_and_bystanders(self):
        rows = [x.split("|") for x in (ROOT / "tests/answer_phrases.txt").read_text("utf-8").splitlines() if x]
        bg = [r[1] for r in rows if r[0] == "bg"]
        real = [r for r in rows if r[0] == "ans"]
        kept = sum(self.rate(q, [a]) for _, q, a in real) / len(real)
        self.assertGreater(kept, 0.93)
        for q in ("要发给谁？", "要哪个？", "什么时候提醒你？", "要打开看看吗？", "用哪个浏览器打开？", "文件要保存到哪里？"):
            self.assertLess(self.rate(q, bg), 0.3, q)

    def test_saying_it_again_counts(self):
        g = attention.Gate(clock=lambda: 1000.0)
        v = g.judge("打开微信"); g.took(v.text, v.sure); g.replied("要发给谁？")
        odd = "楼下那家店的老板"
        self.assertEqual([False, True], [g.judge(odd).ok, g.judge(odd).ok])


if __name__ == "__main__":
    unittest.main()
