"""给它起名字：怎么改、怎么认、哪些名字不合适；没改过名时跟原来一字不差。纯离线，读音表是现编的一小份。"""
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
import callname  # noqa: E402
import converse  # noqa: E402
import dictation  # noqa: E402
import fast_chat  # noqa: E402
import server  # noqa: E402
import usage  # noqa: E402
from desktop import window_words  # noqa: E402
from settings_store import SettingsError, SettingsStore  # noqa: E402

PINYIN = {c: p for p, cs in {
    "xiao": "小晓", "yu": "鱼雨宇", "wang": "旺王", "cai": "财才", "jia": "贾加家", "wei": "维微", "si": "斯思", "qi": "七期", "tuan": "团", "zi": "子", "nian": "年", "gao": "糕",
    "a": "阿", "fu": "福", "bu": "布不", "ding": "丁", "tang": "糖", "bai": "白", "ke": "可", "le": "乐了", "jin": "今", "tian": "天", "xin": "心", "ran": "然", "hou": "后",
    "na": "那", "ge": "个", "bao": "宝豆", "bei": "贝", "da": "打大", "kai": "开", "diao": "钓", "zhuan": "转", "zhong": "中", "you": "有", "de": "的", "lao": "老", "shi": "师",
    "xing": "星", "tu": "土", "guan": "关"}.items() for c in cs}
GOOD = ("小鱼", "旺财", "小白", "贾维斯", "小七", "团子", "年糕", "阿福", "布丁", "糖糖")
BAD = ("鱼", "然后", "那个", "你好", "小心", "今天", "老师", "打开", "微信", "豆包")
RENAME = ("以后你就叫小鱼", "给你改个名字叫小鱼", "你的名字是小鱼", "我给你起个新名字，叫小鱼。", "从今天开始你就叫小鱼吧", "把你的名字改成小鱼", "以后我就叫你小鱼了", "以后你就叫“小鱼”，好不好？",
          "以后你就叫小雨，钓鱼的鱼")
NOT_IT = ("以后叫我小鱼", "你以后叫我小鱼", "以后你就叫我小鱼", "新建文件夹叫小鱼", "把这个改名叫小鱼", "给这个文件改个名字叫小鱼", "他叫小鱼", "这只猫叫小鱼", "记住我的声音，我叫小鱼",
          "你的名字是小鱼吗？", "你就叫外卖吧", "以后你叫他一声", "以后你叫醒我", "叫小鱼过来吃饭")


class Base(unittest.TestCase):
    def setUp(self):
        callname.use("")
        p = mock.patch.object(callname, "table", lambda: PINYIN)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(callname.use, "")
        self.addCleanup(setattr, callname, "named_at", -1e9)

    def cold(self, s):
        return attention.Gate(clock=lambda: 1000.0).judge(s)


class Saying(Base):
    def test_ways_to_rename_it(self):
        for s in RENAME:
            self.assertEqual(callname.parse(s), ("set", "小鱼"), s)
            v = self.cold(s)
            self.assertEqual((v.ok, v.why), (True, "name-me"), s)
        self.assertIsNone(callname.parse("你叫小鱼"))                      # 没在跟它说话：多半是说别人
        self.assertEqual(callname.parse("你叫小鱼吧", True), ("set", "小鱼"))

    def test_other_things_called_that_are_left_alone(self):
        for name in ("", "旺财"):
            callname.use(name)
            for s in NOT_IT:
                self.assertIsNone(callname.parse(s, True), s)
        for s in ("改回原来的颜色", "把文件名改回原来的名字", "别叫他小鱼", "你叫什么人来"):
            self.assertIsNone(callname.parse(s, True), s)

    def test_back_to_the_old_name(self):
        callname.use("小鱼")
        for s in ("改回原来的名字", "你还是叫仓颉吧", "把名字改回去", "恢复原来的名字", "别叫小鱼了", "以后你就叫仓颉"):
            self.assertEqual(callname.parse(s), ("back", ""), s)
        callname.use("")
        self.assertIsNone(callname.parse("改回原来的名字", True))             # 没改过名：说的是别的

    def test_asking_its_name(self):
        callname.use("小鱼")
        for s in ("你叫什么", "你叫什么名字？", "你的名字是什么", "那你现在叫啥"):
            self.assertEqual(callname.parse(s, True), ("who", ""), s)
        self.assertFalse(self.cold("你叫什么名字").ok)                     # 平白一句，多半是问旁边的人

    def test_answers_after_it_asked(self):
        for s, want in (("小鱼", "小鱼"), ("那就叫小鱼吧", "小鱼"), ("要不旺财", "旺财")):
            self.assertEqual(callname.parse(s, True, True), ("set", want), s)
        for s in ("算了", "不用了", "再说吧", "没想好", "打开微信", "今天天气怎么样"):
            self.assertIsNone(callname.parse(s, True, True), s)


class Calling(Base):
    def test_same_as_the_first_name(self):
        said = ("打开微信", "今天天气怎么样", "我有点累", "休息吧", "你叫什么", "你别吵", "声音小一点", "讲个笑话", "")
        callname.use("小鱼")
        for lead in ("小鱼", "晓宇", "小雨", "嘿，小鱼"):
            for s in said:
                a, b = self.cold("仓颉，" + s), self.cold(lead + "，" + s)
                self.assertEqual((a.ok, a.why, a.text), (b.ok, b.why, b.text), (lead, s))
        for s in ("打开微信", "你觉得哪个好", "帮我搜一下天气", "现在几点了", "讲个笑话"):      # 中间没停顿
            self.assertEqual(self.cold("小鱼" + s).text, s)
        self.assertEqual(self.cold("仓颉，打开微信").why, "called")
        self.assertEqual(self.cold("电脑，打开微信").why, "called")

    def test_everywhere_the_name_counts(self):
        callname.use("小鱼")
        self.assertTrue(attention.wants_quiet("小鱼，休息吧") and attention.wants_quiet("小雨休息吧"))
        self.assertTrue(attention.sent_away("小鱼，别吵了"))
        self.assertTrue(dictation.order("小鱼，今天天气怎么样"))
        self.assertTrue(fast_chat.QUIT_RE.match(callname.plain("退出小鱼")))
        self.assertEqual(usage.parse("小鱼今天花了多少token"), ("today", False))
        self.assertIsNone(window_words.parse("把小鱼关掉"))
        n = dictation.Notes(SimpleNamespace(clock=lambda: 1.0, control_fn=None, _get_desktop_runner=lambda: SimpleNamespace(_foreground_fast=lambda: ("", "备忘录"))))
        n.proc, n.at = "备忘录", 1.0
        self.assertEqual(n.turn("小鱼，把这段翻译成英文"), ("next", "把这段翻译成英文"))

    def test_only_at_the_start_and_only_when_calling(self):
        callname.use("小鱼")
        for s in ("今天有小雨", "小雨转中雨", "小雨怎么还不停", "小雨停了吗", "小鱼的缸该换水了", "小鱼和小虾都要洗", "小鱼、小虾都行", "小鱼真可爱", "帮我搜小鱼", "打开小鱼文件夹"):
            self.assertEqual(callname.starts(s), 0, s)
            self.assertEqual(callname.drop(s), s)
        self.assertEqual(self.cold("帮我搜一下小雨").text, "帮我搜一下小雨")      # 句中的字一个不改

    def test_it_costs_next_to_nothing(self):
        callname.use("小鱼")
        lines = ["今天下午开会的材料你准备好了没有", "小雨转中雨，气温十度", "往下滚一点"] * 300
        t = time.perf_counter()
        for s in lines:
            callname.parse(s, True)
        self.assertLess((time.perf_counter() - t) / len(lines), 0.001)
        t = time.perf_counter()
        for s in lines[::3]:
            callname.starts(s)
        self.assertLess((time.perf_counter() - t) / 300, 0.001)


class Unnamed(Base):
    def test_nothing_changes_until_he_renames_it(self):
        """没改过名：人设一个字不多，小鱼就是小鱼。"""
        self.assertEqual(converse.system(), converse.SYSTEM)
        self.assertEqual(callname.note(), "")
        for s in ("小鱼，打开微信", "退出小鱼", "小鱼休息吧", "仓颉，打开微信", ""):
            self.assertEqual((callname.starts(s), callname.plain(s), callname.drop(s)), (0, s, s))
        self.assertFalse(self.cold("小鱼，你觉得呢").ok or attention.wants_quiet("小鱼，休息吧") or attention.sent_away("小鱼，别吵了"))
        for f in ("chatter", "exam_chatter", "video"):
            for ln in (ROOT / "attention_data" / f"{f}.txt").read_text("utf-8").splitlines():
                if "|" in ln and ln[0] != "#":
                    self.assertIsNone(callname.parse(ln.split("|", 1)[1]), ln)
        self.assertIsNone(SettingsStore.memory().get("preferences")["own_name"])
        self.assertIsNone(SettingsStore.memory({"preferences": {"own_name": "鱼"}}).get("preferences")["own_name"])      # 手改坏了，当没改过


class Fitting(Base):
    def test_good_names_pass_and_bad_ones_say_why(self):
        for n in GOOD:
            self.assertEqual(callname.trouble(n), "", n)
        for n in BAD:
            self.assertTrue(callname.trouble(n), n)
        self.assertIn("一个字", callname.trouble("鱼"))
        self.assertIn("软件", callname.trouble("豆包"))

    def test_the_line_comes_from_counting(self):
        self.assertGreaterEqual(callname.misfires("宝贝"), callname.OPENERS)      # 词不算常用，可闲话里老有人这么叫
        self.assertLess(callname._count("宝贝"), callname.COMMON)
        self.assertEqual([callname.misfires(n) for n in GOOD], [0] * len(GOOD))
        for script in ("packaging/stage.sh", "packaging/macos/build.sh"):
            self.assertIn("attention_data/openers.json", (ROOT / script).read_text("utf-8"), script)


class Service(Base):
    """真的从 got_speech、submit_text 走一遍。"""
    def setUp(self):
        super().setUp()
        self.s = s = object.__new__(server.VoiceService)
        s.init_state(SimpleNamespace(out="x.wav", speed=1.15, barge_in=False, port=8765, no_history=True), realtime=False)
        s.voice, s.player = object(), object()
        s.listeners, self.direct = {server.DIRECT_AGENT: 1}, True
        s._direct_routing_active = lambda: self.direct
        self.said, self.events = [], []
        s.say_async = lambda agent, text, **k: (self.said.append(text), s.gate.replied(text))
        s.emit = lambda kind, **k: self.events.append(kind)
        s.interrupt_owner = lambda: ""

    def hear(self, text):
        self.said.clear()
        self.s.got_speech(np.full(16000, 0.05, np.float32), 0.3, ready=text)
        return self.said[-1] if self.said else ""

    def handed(self):
        q = self.s._direct_utter
        return q.get_nowait()[1] if q.qsize() else None

    def test_named_on_the_spot(self):
        self.assertIn("小鱼", self.hear("以后你就叫小鱼"))
        self.assertEqual(self.s.settings.get("preferences")["own_name"], "小鱼")
        self.assertEqual(self.hear("你叫什么"), "我叫小鱼。")
        self.assertIsNone(self.handed())                       # 都在本机办了，没惊动大脑
        self.hear("小雨，打开微信")
        self.assertEqual(self.handed(), "打开微信")
        self.assertIn("仓颉", self.hear("改回原来的名字"))
        self.assertIsNone(self.s.settings.get("preferences")["own_name"])
        self.assertEqual(callname.current(), "")

    def test_a_bad_name_is_turned_down_and_asked_again(self):
        line = self.hear("以后你就叫今天")
        self.assertIn("今天", line)
        self.assertTrue(line.endswith("？"))
        self.assertEqual(callname.current(), "")
        self.assertIn("小鱼", self.hear("那就叫小鱼吧"))
        self.assertEqual(callname.current(), "小鱼")

    def test_which_character(self):
        self.hear("以后你就叫小雨")
        self.assertIn("小鱼", self.hear("是钓鱼的鱼"))
        self.assertEqual(callname.current(), "小鱼")

    def test_a_file_just_renamed_is_what_goes_back(self):
        self.hear("以后你就叫小鱼")
        self.hear("把这个文件重命名成报告")
        self.assertEqual(self.handed(), "把这个文件重命名成报告")
        self.assertEqual(self.hear("改回原来的名字"), "")
        self.assertEqual(callname.current(), "小鱼")
        self.assertIn("仓颉", self.hear("你还是叫仓颉吧"))

    def test_typing_and_the_settings_page(self):
        self.assertIn("小鱼", self.s.submit_text("以后你就叫小鱼")["reply"])
        self.s.apply_settings({"preferences": {"own_name": "旺财"}})
        self.assertEqual(callname.current(), "旺财")
        with self.assertRaises(SettingsError) as e:
            self.s.apply_settings({"preferences": {"own_name": "今天"}})
        self.assertIn("今天", str(e.exception))
        self.assertEqual(callname.current(), "旺财")
        self.s.apply_settings({"preferences": {"own_name": ""}})
        self.assertEqual(callname.current(), "")
        page = (ROOT / "app" / "ui" / "settings.html").read_text("utf-8")
        self.assertIn("preferences: { own_name: v }", page)

    def test_words_for_another_agent_are_not_ours(self):
        self.direct, self.s.listeners = False, {"claude": 1}
        self.assertEqual(self.hear("你的名字是小鱼"), "")
        self.assertEqual(callname.current(), "")
        self.assertIn("小鱼", self.hear("仓颉，你的名字是小鱼"))

    def test_the_recognizer_is_told(self):
        got = []
        self.s.rec = SimpleNamespace(set_name=got.append)
        self.hear("以后你就叫小鱼")
        with mock.patch.object(server.engine, "transcribe", return_value=""):
            self.s.recognize(np.zeros(1600, np.float32))
        self.assertEqual(got, ["小鱼"])

    def test_the_hint_only_fits_a_call(self):
        """帮识别器的那一把，要名字后面有停顿才算；没改过名，热词一字不差。"""
        x = server.engine.XAsr.__new__(server.engine.XAsr)
        x._vocab = {"\u2581小", "\u2581鱼", "\u2581，"}
        x.set_name("小鱼")
        self.assertEqual(x._call, "/小 鱼 ，")
        x.set_name("龘鱼")      # 有个字识别器不认识：整串热词都会失效，宁可不加
        self.assertEqual(x._call, "")
        x.set_name("")
        self.assertEqual(x._call, "")


class Brain(Base):
    def test_the_other_process_follows_at_once(self):
        """服务存了盘，大脑下一句就用新名字；重新打开也还在。"""
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"AV_CONFIG_PATH": str(Path(d) / "config.json")}):
            store = SettingsStore(Path(d) / "config.json")
            brain = SimpleNamespace(notes=SimpleNamespace(on=False))
            hears = lambda s: fast_chat.FastVoiceBrain.answers_to(brain, s)      # noqa: E731
            self.assertEqual(hears("小鱼，打开微信"), "小鱼，打开微信")
            store.update({"preferences": {"own_name": "小鱼"}})
            self.assertEqual(hears("小鱼，打开微信"), "打开微信")
            self.assertIn("小鱼", converse.system())
            self.assertTrue(converse.system().startswith(converse.SYSTEM))
            brain.notes.on = True
            self.assertEqual(hears("小鱼，打开微信"), "小鱼，打开微信")
            self.assertEqual(SettingsStore(Path(d) / "config.json").get("preferences")["own_name"], "小鱼")
            store.update({"preferences": {"own_name": None}})
            hears("在吗")
            self.assertEqual(callname.current(), "")
            callname._stamp = None

    def test_the_planner_is_told_too(self):
        brain = SimpleNamespace(memory=None, words={}, _counts=lambda: False)
        self.assertEqual(fast_chat.FastVoiceBrain._known(brain), "")
        callname.use("小鱼")
        self.assertIn("你现在叫「小鱼」", fast_chat.FastVoiceBrain._known(brain))


if __name__ == "__main__":
    unittest.main()
