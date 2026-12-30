"""识别准确率相关的离线测试：热词、名字纠正、数字、同音字、屏幕上的名字、提前识别。不需要模型文件和麦克风。"""
import argparse
import math
import os
import re
import struct
import sys
import tempfile
import time
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asr_homophone  # noqa: E402
import asr_names  # noqa: E402
import asr_sound  # noqa: E402
import engine  # noqa: E402
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
import server  # noqa: E402
import talk  # noqa: E402

LEXICON = """
打 da3
开 kai1
吃 chi1
妹 mei4
王 wang2
两 liang3
魑 chi1
魅 mei4
魍 wang3
魉 liang3
质 zhi4
朴 pu3
轻 qing1
言 yan2
智 zhi4
谱 pu3
清 qing1
夏 xia4
冬 dong1
季 ji4
报 bao4
表 biao3
赤 chi4
知 zhi1
资 zi1
乎 hu1
户 hu4
热 re4
榜 bang3
"""
WORDS = "打开 9000 v\n魑魅魍魉 11 i\n质朴 300 a\n报表 800 n\n夏季 900 t\n冬季 900 t\n开 5000 v\n打 5000 v\n"


def tiny_models(d: str) -> Path:
    m = Path(d)
    (m / "a" / "dict").mkdir(parents=True)
    (m / "a" / "lexicon.txt").write_text(LEXICON.strip() + "\n", encoding="utf-8")
    (m / "a" / "dict" / "jieba.dict.utf8").write_text(WORDS, encoding="utf-8")
    return m


class NameTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(asr_names, "_words", b"\nopen\ncode\nreview\ncloud\nlibrary\nthe\nword\nchat\n")
        p.start()
        self.addCleanup(p.stop)

    def test_a_name_on_screen_is_itself(self):
        """屏幕上就有 Codexa：不改成名单里的 Codex。没在屏幕上的照旧改。"""
        with mock.patch.object(asr_names, "_words", b"\nopen\n"):
            self.assertEqual(asr_names.fix_names("打开 Codexa", leave=["Codexa"]), "打开 Codexa")
            self.assertEqual(asr_names.fix_names("打开 Codexa", leave=["别的"]), "打开 Codex")

    def test_misheard_names_are_restored(self):
        for said, want in (("打开 Litcode", "打开 LeetCode"), ("打开 gitub", "打开 GitHub"), ("切到 workbody", "切到 WorkBuddy"),
                           ("打开 Chat GP", "打开 ChatGPT"), ("youtub 视频", "YouTube 视频"),
                           ("打开 cloud。", "打开 Claude。"), ("打开 whatsapp", "打开 WhatsApp")):
            self.assertEqual(asr_names.fix_names(said), want)

    def test_real_words_and_unrelated_words_are_untouched(self):
        for t in ("open code review", "打开 cloud library", "the cloud", "打开 the cloud library", "khazix 仓库", "把它关掉", "打开 GitHub 看看", ""):
            self.assertEqual(asr_names.fix_names(t), t)

    def test_without_lexicon_single_words_are_never_guessed(self):
        with mock.patch.object(asr_names, "_words", b""):
            self.assertEqual(asr_names.fix_names("打开 gitub"), "打开 gitub")

    def test_hotword_spelling_for_the_model(self):
        vocab = {"\u2581" + c for c in "魔搭社区"}
        self.assertEqual(asr_names.hotword("魔搭社区", vocab), "魔 搭 社 区")
        self.assertEqual(asr_names.hotword("龘搭", vocab), "")  # 一个字不认识就整个不要，否则整串热词都会失效
        self.assertEqual(asr_names.hotword("Claude Code"), "claude code")
        hot = asr_names.hotwords(["廖云/药灵", "C3-PO", "", "😀"]).split("/")
        self.assertEqual(hot[0], "廖 云 药 灵")
        self.assertTrue(all(h and not re.search(r"[0-9:#@]", h) for h in hot))
        self.assertEqual(len(hot), len(set(hot)))

    def test_screen_words(self):
        got = asr_names.screen_words(["稚晖君的个人空间 - 哔哩哔哩", "The Library", "khazix/repo", "我想让它帮我把这个很长很长的一整句话都念出来听听看好不好", None])
        self.assertEqual(got, ["稚晖君", "个人空间", "哔哩哔哩", "khazix", "repo"])
        self.assertEqual(len(asr_names.screen_words([f"名字{chr(0x4e00 + i)}" for i in range(500)], limit=20)), 20)

    def test_bpe_model_reader(self):
        def piece(text, score):
            t = text.encode()
            body = b"\x0a" + bytes([len(t)]) + t + b"\x15" + struct.pack("<f", score) + b"\x18\x02"
            return b"\x0a" + bytes([len(body)]) + body
        model = piece("<blk>", 0.0) + piece("\u2581git", -1.5) + b"\x12\x02\x08\x01"
        self.assertEqual(asr_names.read_pieces(model), [("<blk>", 0.0), ("\u2581git", -1.5)])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "bpe.model").write_bytes(model)
            v = asr_names.ensure_vocab(Path(d))
            self.assertEqual(v.read_text(encoding="utf-8"), "<blk>\t0.0\n\u2581git\t-1.5\n")


class DigitTests(unittest.TestCase):
    def test_numbers(self):
        for said, want in (("音量调到百分之五十", "音量调到50%"), ("百分之三点五", "3.5%"), ("百分之百", "100%"), ("百分之十", "10%"),
                           ("声音调到三十", "声音调到30"), ("热题一百", "热题100"), ("二零二六年", "2026年"), ("一千零二十四", "1024"),
                           ("一百五", "150"), ("两百零三", "203"), ("幺零零八六", "10086"), ("十五分钟", "15分钟"), ("考了五百八十六分", "考了586分"),
                           ("三百分之一", "三百分之一")):
            self.assertEqual(asr_names.digits(said), want)

    def test_words_that_only_look_like_numbers(self):
        for t in ("万一", "一个", "第三集", "第二十章", "千万别", "十分好", "三五十", "七八百块", "十几个", "二十几", "乱七八糟", "百度一下",
                  "三心二意", "一百万", "十全十美", "下午三点半"):
            self.assertEqual(asr_names.digits(t), t)

    def test_volume_command_still_understood(self):
        self.assertEqual(server.parse_voice_volume_cmd(asr_names.digits("音量调到百分之五十")), ("set", 0.5))


class HomophoneTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.h = asr_homophone.Homophones(tiny_models(self.dir.name))

    def test_same_sound_becomes_the_real_word(self):
        self.assertEqual(self.h.fix("打开吃妹王两。"), "打开魑魅魍魉。")

    def test_names_win_over_ordinary_words(self):
        self.assertEqual(self.h.fix("打开质朴轻言"), "打开质朴轻言")
        self.h.set_names(["智谱清言"])
        self.assertEqual(self.h.fix("打开质朴轻言"), "打开智谱清言")

    def test_names_on_screen_are_kept_but_never_swapped_in(self):
        """屏幕上的名字：听成了它就别动，但不拿它去换听成别的的。这一步不知道哪个字没听准。"""
        self.h.set_names([], keep=["智谱清言", "吃妹王两"])
        self.assertEqual(self.h.fix("打开质朴轻言"), "打开质朴轻言")
        self.assertEqual(self.h.fix("打开吃妹王两"), "打开吃妹王两")      # 真有人叫这个，不换成词典里的“魑魅魍魉”
        self.h.set_names(["智谱清言"], keep=["智谱清言"])                  # 他自己登记过的，照旧
        self.assertEqual(self.h.fix("打开质朴轻言"), "打开智谱清言")

    def test_heard_clearly_stays_through_the_whole_chain(self):
        """屏幕上有“王清言”：听清楚的“王轻言”是另一个人；没听准的才换；他登记过的照旧换。"""
        x = engine.XAsr.__new__(engine.XAsr)
        x._words, x._own, x._vocab, x._homo = (), (), (), self.h
        table = {"王": "wang", "清": "qing", "轻": "qing", "言": "yan", "给": "gei", "打": "da", "字": "zi"}

        def hear(sure, **own):
            t = "给王轻言打字"
            res = mock.Mock(text=t, tokens=list(t) if sure is not None else [], ys_log_probs=[sure if c == "轻" else -0.05 for c in t] if sure is not None else [])
            x.rec = mock.Mock(create_stream=lambda hotwords: mock.Mock(result=res))
            x.set_words(["王清言"], **own)
            with mock.patch.object(engine.heard, "pinyin", lambda: table):
                return x.transcribe_raw(np.zeros(16000, np.float32))
        self.assertEqual(hear(-0.05), "给王轻言打字")
        self.assertEqual(hear(None), "给王轻言打字")                       # 没给把握：不猜
        self.assertEqual(hear(-2.0), "给王清言打字")
        self.assertEqual(hear(-0.05, own=["王清言"]), "给王清言打字")
        self.assertEqual(hear(-0.05), "给王轻言打字")                      # 忘掉以后，不再换

    def test_accent_only_for_longer_listed_names(self):
        self.h.set_names(["知乎", "知乎热榜"])
        self.assertEqual(self.h.fix("打开资户热榜"), "打开知乎热榜")
        self.assertEqual(self.h.fix("打开资户"), "打开资户")

    def test_different_sound_is_never_changed(self):
        self.h.set_names(["冬季报表"])
        self.assertEqual(self.h.fix("打开夏季报表"), "打开夏季报表")

    def test_other_characters_pass_through(self):
        for t in ("", "open GitHub", "3.5%", "GitHub 打开", "龘龘龘"):
            self.assertEqual(self.h.fix(t), t)

    def test_cache_is_reused_and_missing_dictionary_is_harmless(self):
        self.assertTrue(self.h.load())
        cache = Path(self.dir.name) / asr_homophone.CACHE
        self.assertTrue(cache.is_file())
        with mock.patch.object(asr_homophone.Homophones, "key", side_effect=AssertionError("有缓存就不该重新整理")):
            self.assertTrue(asr_homophone.Homophones(Path(self.dir.name)).load())
        with tempfile.TemporaryDirectory() as empty:
            h = asr_homophone.Homophones(Path(empty))
            h.set_names(["智谱清言"])
            self.assertEqual(h.fix("打开质朴轻言"), "打开质朴轻言")

    def test_lookup_finds_every_key(self):
        self.h.load()
        keys = {ln.split(b"\t")[0].decode() for ln in self.h._blob.split(b"\n") if ln.count(b"\t") == 2}
        self.assertTrue(keys)
        for k in keys:
            self.assertTrue(self.h._lookup(k), k)
        for k in ("", "a", "zzz", "da kai le"):
            self.assertEqual(self.h._lookup(k), [])
        self.assertTrue(all(math.isfinite(p) for k in keys for _, p in self.h._lookup(k)))


class SpeechOutputTests(unittest.TestCase):
    def test_faster_without_changing_pitch(self):
        sr = 16000
        x = (0.3 * np.sin(2 * np.pi * 220 * np.arange(2 * sr) / sr)).astype(np.float32)
        for speed in (0.8, 1.15, 1.5):
            y = talk.stretch(x, sr, speed)
            self.assertAlmostEqual(len(y) / len(x), 1 / speed, delta=0.03)
            self.assertAlmostEqual(np.argmax(np.abs(np.fft.rfft(y))) * sr / len(y), 220, delta=3)
            self.assertLess(float(np.abs(y).max()), 0.32)
        self.assertIs(talk.stretch(x, sr, 1.0), x)
        self.assertEqual(len(talk.stretch(np.zeros(0, np.float32), sr, 1.2)), 0)
        self.assertTrue(np.isfinite(talk.stretch(np.zeros(sr, np.float32), sr, 1.3)).all())

    def test_bilingual_voice_is_synthesized_at_native_speed_with_full_stop(self):
        v = talk.Voice.__new__(talk.Voice)
        tts = mock.Mock()
        tts.generate.return_value = argparse.Namespace(samples=np.ones(16000, np.float32) * 0.1, sample_rate=16000)
        v.tts, v.sid, v.sr, v.auto = {"matcha-zh-en": tts}, {"matcha-zh-en": 0}, 16000, False
        with mock.patch.object(talk.Voice, "_en", {"open"}):
            out = v.say("打开了", 1.25)
            tts.generate.assert_called_once_with("打开了。", sid=0, speed=1.0)
            self.assertLess(len(out), 14000)
            v.say("打开了，", 1.0)
            self.assertEqual(tts.generate.call_args[0][0], "打开了，")
        v.tts, v.sid = {"kokoro": tts}, {"kokoro": 50}
        with mock.patch.object(talk.Voice, "_en", {"open"}):
            v.say("好。", 1.25)
        self.assertEqual(tts.generate.call_args[1]["speed"], 1.25)

    def test_unknown_english_words_are_never_silent(self):
        words = {"web", "hook", "box", "drop"}
        self.assertEqual(talk.Voice.pronounceable("webhook", words), "web hook")
        self.assertEqual(talk.Voice.pronounceable("Khazix", words), "K H A Z I X")

    def test_name_pronunciations_are_well_formed(self):
        seen = set()
        for ln in engine.NAMES_LEXICON.read_text(encoding="utf-8").splitlines():
            w, *ph = ln.split(" ")
            self.assertRegex(w, r"^[a-z]+$")
            self.assertTrue(ph and all(ph) and "ˈ" in ph, ln)
            self.assertNotIn(w, seen)
            seen.add(w)


class EngineChoiceTests(unittest.TestCase):
    def test_xasr_is_default_only_when_installed(self):
        class X:
            made = None
            available = staticmethod(lambda: True)

            def __init__(self, threads, lang):
                X.made = (threads, lang)

        class Sense(engine.AsrBackend):
            def __init__(self, threads=2, lang="auto"):
                self.lang = lang
        with mock.patch.object(engine, "XAsr", X), mock.patch.object(engine, "SenseVoiceAsr", Sense), mock.patch("builtins.print"):
            self.assertIsInstance(engine.make_asr(3, env={}), X)
            self.assertEqual(X.made, (3, "auto"))
            self.assertIsInstance(engine.make_asr(env={"AV_ASR_LANG": "ja"}), Sense)  # 只会中英：别的语种换回原来的
            self.assertIsInstance(engine.make_asr(env={"AV_ASR_ENGINE": "local_sensevoice"}), Sense)
            X.available = staticmethod(lambda: False)
            self.assertIsInstance(engine.make_asr(env={}), Sense)
            self.assertIsInstance(engine.make_asr(env={"AV_ASR_ENGINE": "local_xasr"}), Sense)
            X.available = staticmethod(lambda: True)
            with mock.patch.object(X, "__init__", side_effect=RuntimeError("坏文件")):
                self.assertIsInstance(engine.make_asr(env={}), Sense)

    def test_too_short_audio_never_reaches_the_model(self):
        x = engine.XAsr.__new__(engine.XAsr)
        x.rec = None
        self.assertEqual(x.transcribe_raw(np.zeros(100, np.float32)), "")


class Seg:
    def __init__(self, start, n):
        self.start, self.samples = start, np.zeros(n, np.float32)


class Vad:
    """每次 accept 一块；到了预定的块数就给出一段。"""

    def __init__(self, plan):
        self.plan, self.i, self.q = plan, 0, []

    def accept_waveform(self, _):
        self.i += 1
        self.q += [Seg(*s) for s in self.plan.get(self.i, [])]

    def is_speech_detected(self):      # 跟真的一样：从开口到给出这一段，都算正在说
        return any(start < self.i * 1600 and self.i < at for at, segs in self.plan.items() for start, _ in segs)

    def empty(self):
        return not self.q

    @property
    def front(self):
        return self.q[0]

    def pop(self):
        self.q.pop(0)


class CommandWordTests(unittest.TestCase):
    def test_opening_words(self):
        for heard, want in (("大开微信", "打开微信"), ("帮我大开 cloud。", "帮我打开 cloud。"), ("窃到语雀那一页", "切到语雀那一页"), ("店一下保存", "点一下保存"),
                            ("扳回上一页", "返回上一页"), ("搜一下 deep sea 哪个好", "搜一下 DeepSeek 哪个好")):
            self.assertEqual(asr_names.fix_commands(heard), want)

    def test_real_words_stay(self):
        for s in ("大开眼界", "脑洞大开", "大门大开着", "便利店一下就关门了", "大开大合", "The deep sea is dark", "停电一下午", "他把门大开"):
            self.assertEqual(asr_names.fix_commands(s), s)


@unittest.skipUnless(asr_sound._lexicon().count(b"\n") > 10000, "需要 models/ 里的英文发音词典")
class SoundAlikeTests(unittest.TestCase):
    """拼写差得远、读起来差不多的英文名字。"""

    def fix(self, s, **kw):
        return asr_sound.fix(s, asr_names.COMMON_NAMES, **kw)

    def test_names_come_back(self):
        for heard, want in (("启动 clock code。", "启动 Claude Code。"), ("切到 lift code 那一页", "切到 LeetCode 那一页"),
                            ("打开 word body", "打开 WorkBuddy"), ("启动 Jupiter。", "启动 Jupyter。"), ("看 sorry 的视频", "看 Sora 的视频"),
                            ("试试 quinn。", "试试 Qwen。"), ("打开 Sano 写歌", "打开 Suno 写歌")):
            self.assertEqual(self.fix(heard), want)

    def test_ordinary_words_stay(self):
        for s in ("打开 settings", "打开 links", "打开 camera", "用 low code 平台", "打开 table 那一页", "看 panda 的视频", "打开 ocean",
                  "打开 light 模式", "我说了 sorry", "Jupiter 是木星", "sorry, I am late", "打开 source code", "打开 Medium", "点 A 选项",
                  "用 hash table 做", "用 unit test 跑", "看 live code", "打开 new code", "打开 cloud folder", "用 big data 做", "看 power tool"):
            self.assertEqual(self.fix(s), s)

    def test_words_on_screen_win(self):
        self.assertEqual(self.fix("打开 Jupiter", leave=("Jupiter Notes",)), "打开 Jupiter")

    def test_fast_enough(self):
        self.fix("打开 cloth coat")
        t = time.perf_counter()
        for w in ("cloth pole", "word bunny", "light coat", "deep sleep", "hugging bear"):
            self.fix("打开 " + w)
        self.assertLess((time.perf_counter() - t) / 5, 0.1)


class EarlyRecognitionTests(unittest.TestCase):
    def make(self, main, early):
        a = argparse.Namespace(history_dir="", no_history=True, barge_in=True, no_aec=True, out="", wav="", speed=1, threads=1, tts="x")
        s = server.VoiceService.__new__(server.VoiceService)
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"AV_CONFIG_DIR": d}):
            s.init_state(a)
        s.vad, s.early_vad = Vad(main), Vad(early)
        s.player = mock.Mock()
        s.player.busy.return_value = False
        s.start_asr_worker = lambda: None
        s.rec = object()
        return s

    def run_all(self, s, chunks, drain_each=True):
        heard, calls = [], []

        def fake(_rec, x):
            calls.append(len(x))
            return f"第{len(calls)}次"
        s.got_speech = lambda seg, waited, ended_at=None, ready=None, sure=False: heard.append(ready)
        with mock.patch.object(engine, "transcribe", fake):
            for i in range(chunks):
                s.process_chunk(np.zeros(1600, np.float32), now=float(i))
                while drain_each and not s.asr_q.empty():
                    s.run_asr_job(s.asr_q.get()[2])
            while not s.asr_q.empty():
                s.run_asr_job(s.asr_q.get()[2])
        return heard, calls

    def test_result_is_ready_when_the_sentence_ends(self):
        heard, calls = self.run_all(self.make({8: [(1600, 8000)]}, {6: [(1600, 8000)]}), 9)
        self.assertEqual((heard, len(calls)), (["第1次"], 1))

    def test_pause_in_the_middle_uses_the_longer_version(self):
        # 说一半停了一下（第 4 块提前识别了前半句），接着说完：用第二次（整句）的结果
        heard, calls = self.run_all(self.make({12: [(1600, 14400)]}, {4: [(1600, 3200)], 10: [(8000, 8000)]}), 13)
        self.assertEqual(heard, ["第2次"])
        self.assertGreater(calls[1], calls[0])

    def test_mismatch_falls_back_to_the_full_segment(self):
        heard, _ = self.run_all(self.make({12: [(1600, 14400)]}, {4: [(1600, 3200)]}), 13)
        self.assertEqual(heard, [None])

    def test_not_started_yet_is_dropped_instead_of_waited_for(self):
        s = self.make({8: [(1600, 8000)]}, {6: [(1600, 8000)]})
        heard, calls = self.run_all(s, 9, drain_each=False)
        self.assertEqual((heard, calls), ([None], []))  # 正式识别优先；提前识别那份已经作废，不再白算

    def test_tells_the_brain_when_speech_starts_and_pauses(self):
        s = self.make({8: [(1600, 8000)]}, {6: [(1600, 8000)]})
        s.vad.is_speech_detected = lambda: 2 <= s.vad.i < 8
        s.settings.update({"attention": "everything"})
        q = s.subscribe()
        self.run_all(s, 9)
        got = [e["stage"] for e in list(q.queue) if e["type"] == "hear"]
        self.assertEqual(got, ["speech", "pause"])

    def test_not_used_while_speaking(self):
        s = self.make({}, {2: [(0, 1600)]})
        s.player.busy.return_value = True
        s.speaking_agent = "a"
        for i in range(4):
            s.process_chunk(np.zeros(1600, np.float32), now=float(i))
        self.assertNotIn("early", [j[2][0] for j in list(s.asr_q.queue)])


class ScreenWordTests(unittest.TestCase):
    def test_control_accepts_only_short_strings(self):
        s = EarlyRecognitionTests().make({}, {})
        r = s.control("words", ["稚晖君", "x", 3, "长" * 50, " khazix "] + ["词语"] * 300)
        self.assertEqual(s.screen_words[:2], ("稚晖君", "khazix"))
        self.assertTrue(r["ok"] and r["words"] <= 200)
        s.control("words", None)
        self.assertEqual(s.screen_words, ())

    def test_words_reach_the_recognizer_with_user_hotwords_first(self):
        s = EarlyRecognitionTests().make({}, {})
        s.rec = mock.Mock()
        s.screen_words = ("稚晖君",)
        s.settings = mock.Mock()
        s.settings.get.return_value = {"廖云": "药灵"}
        with mock.patch.object(engine, "transcribe", return_value="好"):
            s.recognize(np.zeros(10, np.float32))
        s.rec.set_words.assert_called_once_with(("药灵", "稚晖君"), own=("药灵",))

    def reporter(self):
        from desktop.protocol import UIElement
        now, sent = [0.0], []
        b = mock.Mock()
        b.foreground_info.return_value = ("魔搭社区", "tab.exe")
        b.scene.return_value.names.return_value = [("T1", "魔搭社区")]
        b.elements.return_value = [UIElement(1, "button", "倍速", (0, 0, 9, 9)), UIElement(2, "edit", "密码内容", (0, 0, 9, 9), sensitive=True)]
        brain = argparse.Namespace(busy=False)
        return fast_chat.ScreenWords(brain, sent.append, b, lambda: now[0]), b, brain, now, sent

    def test_reads_only_when_something_changed(self):
        w, b, brain, now, sent = self.reporter()
        self.assertTrue(w.step())
        self.assertEqual(sent, [["魔搭社区", "倍速"]])  # 密码框不上报
        now[0] = 30.0
        self.assertFalse(w.step())
        self.assertEqual(b.scene.call_count, 1)
        b.foreground_info.return_value = ("(1) 魔搭社区", "tab.exe")  # 只是标题在变：放慢
        now[0] = 3.0
        self.assertFalse(w.step())
        self.assertEqual(b.scene.call_count, 1)
        b.foreground_info.return_value = ("记事本", "notepad.exe")
        b.scene.return_value.names.return_value = [("W1", "记事本")]
        self.assertTrue(w.step())
        brain.busy = True
        now[0] = 500.0
        self.assertFalse(w.step())

    def test_failures_do_not_stop_the_thread(self):
        w, b, _brain, _now, sent = self.reporter()
        b.foreground_info.side_effect = [OSError("x"), ("魔搭社区", "tab.exe")]
        w.POLL = 0.01
        done = threading.Event()
        w.send = lambda x: (sent.append(x), done.set())
        with mock.patch("builtins.print"):
            w.start()
            self.assertTrue(done.wait(3))
        w.stop()


if __name__ == "__main__":
    unittest.main()
