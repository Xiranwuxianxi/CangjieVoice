"""看上下文猜字：刚聊过的词听得准，别的话不乱改。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import asr_context as ctx  # noqa: E402
import asr_homophone  # noqa: E402
import engine  # noqa: E402
import heard  # noqa: E402
import server  # noqa: E402

PY = {**{c: "jing" for c in "静景经"}, **{c: "dian" for c in "电店"}, **{c: "rong" for c in "容蓉"}, "柚": "you", "见": "jian", "右": "you", "键": "jian",
      "阆": "lang", "郎": "lang", "中": "zhong", "沈": "shen", "砚": "yan", "清": "qing", "燕": "yan", "青": "qing", "深": "shen", "点": "dian", "谁": "shui"}


def sure(text, low=""):
    return [(c, -2.0 if c in low else 0.0) for c in text if "\u4e00" <= c <= "\u9fff"]


class Settle(unittest.TestCase):
    def test_unsure_and_same_sound(self):
        for heard, low, words, want in (("郎中有什么好吃的", "郎", ["阆中"], "阆中有什么好吃的"), ("右键更新了什么？", "键", ["柚见"], "柚见更新了什么？"),
                                        ("沈燕青的合同", "燕", ["沈砚清"], "沈砚清的合同")):
            self.assertEqual(ctx.settle(heard, sure(heard, low), words, PY), want)

    def test_heard_clearly_stays(self):
        """就算同音，听得准就是在说另一个词。"""
        self.assertEqual(ctx.settle("点一下右键", sure("点一下右键"), ["柚见"], PY), "点一下右键")

    def test_another_tone_is_another_name(self):
        """屏幕上有“张谦”，你说的是“张倩”，听得有点含糊：不换。含糊得多，才信屏幕上的。同音又同调的，稍微含糊就换。"""
        py = {"张": "zhang", "倩": "qian", "谦": "qian", "茜": "qian", "山": "shan", "三": "san", "小": "xiao"}
        with mock.patch.object(heard, "TONE", {"张": "1", "倩": "4", "谦": "1", "茜": "4", "山": "1", "三": "1", "小": "3"}):
            for p, said, word, want in ((-0.6, "张倩", "张谦", "张倩"), (-2.0, "张倩", "张谦", "张谦"), (-0.4, "张倩", "张茜", "张茜"), (-0.1, "张倩", "张茜", "张倩"),
                                        (-0.6, "张小三", "张小山", "张小三"), (-2.0, "张小三", "张小山", "张小山")):
                self.assertEqual(ctx.settle(said, [(c, 0.0 if c == "张" else p) for c in said], [word], py), want, (p, said, word))

    def test_a_name_written_out_is_never_swapped_for_another(self):
        """“张倩”“张谦”都在屏幕上：热词把两个的把握都拉低了，写出来是哪个就是哪个。以前十句认对的有四句被换成另一个。"""
        py = {"张": "zhang", "倩": "qian", "谦": "qian", "茜": "qian", "李": "li", "黎": "li", "雅": "ya", "静": "jing", "的": "de", "德": "de", "千": "qian"}
        with mock.patch.object(heard, "TONE", {"倩": "4", "谦": "1", "茜": "4", "千": "1", "李": "3", "黎": "2", "德": "2", "的": "5"}):
            for said, words, want in (("给张倩发消息", ["张谦", "张倩"], "给张倩发消息"), ("给张倩发消息", ["张倩", "张茜"], "给张倩发消息"),
                                      ("李雅静的合同", ["李雅", "黎雅静"], "黎雅静的合同"),      # 短名碰巧套在里面：长的那个才是他说的
                                      ("张倩的合同", ["张倩", "张谦德"], "张倩的合同"),          # “的”不是名字里的字
                                      ("张千的合同", ["张倩", "张谦"], "张谦的合同"), ("张千的合同", ["张谦", "张倩"], "张谦的合同")):      # 两个都不是：声调也对的那个，不看谁先谁后
                self.assertEqual(ctx.settle(said, [(c, -4.0) for c in said], words, py), want, (said, words))

    def test_different_sound_stays(self):
        self.assertEqual(ctx.settle("点一下右键", sure("点一下右键", "点右键"), ["阆中", "静电容"], PY), "点一下右键")

    def test_when_it_does_not_line_up_nothing_moves(self):
        self.assertEqual(ctx.settle("郎中", sure("郎", "郎"), ["阆中"], PY), "郎中")
        self.assertEqual(ctx.settle("郎中", [], ["阆中"], PY), "郎中")
        self.assertEqual(ctx.settle("郎中", sure("郎中", "郎"), ["阆中"], {}), "郎中")
        self.assertEqual(ctx.settle("郎，中", sure("郎中", "郎"), ["阆中"], PY), "郎，中")

    def test_already_there(self):
        self.assertEqual(ctx.settle("阆中的郎中", sure("阆中的郎中", "郎"), ["阆中"], PY), "阆中的郎中")

    def test_tokens_to_characters(self):
        self.assertEqual(ctx.doubts(["▁右", "键", "，", "▁ok"], [-1.0, -0.2, -3.0, -0.1]), [("右", -1.0), ("键", -0.2)])


@unittest.skipUnless(asr_homophone.shared().load(), "没有词典")
@unittest.skipUnless(asr_homophone.shared().load(), "没有词典")
class LeaveOthersAlone(unittest.TestCase):
    def fix(self, text, low, word):
        return ctx.settle(text, sure(text, low), [word], ctx_pinyin())

    def test_never_cuts_a_word_in_half(self):
        for text, low, word in (("加大龙虾的份量", "加龙", "佳达隆"), ("北野市场在哪", "北野", "贝叶斯"), ("要零钱还是整钱", "要零", "药灵")):
            self.assertEqual(self.fix(text, low, word), text)

    def test_the_shared_character_does_not_count(self):
        """热词会把一样的那个字的把握拉低：“期终”在场时，“期中”的“期”看着没听准，其实听准了。"""
        self.assertEqual(self.fix("期中考试什么时候", "期", "期终"), "期中考试什么时候")

    def test_still_works(self):
        self.assertEqual(self.fix("竞电融贵不贵", "竞融", "静电容"), "静电容贵不贵")


def ctx_pinyin():
    import heard
    return heard.pinyin()


class Terms(unittest.TestCase):
    def test_picks_what_is_rare(self):
        for said, want in (("静电容键盘手感更软", "静电容"), ("你可以去法喜寺，人少很多", "法喜寺"), ("给苏晏舟的邮件已经归档", "苏晏舟"), ("布洛芬不要空腹吃", "布洛芬")):
            self.assertIn(want, ctx.terms(said))
        self.assertEqual(ctx.terms("好的，已经打开了。"), [])


class Remember(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(ctx, "terms", lambda t: t.split())
        p.start()
        self.addCleanup(p.stop)

    def test_nearest_first_and_forgotten_later(self):
        t = ctx.Talk()
        t.note("旧词", 0.0)
        t.note("新词 旧词", 400.0)
        self.assertEqual(t.words(401.0), ["新词", "旧词"])
        self.assertEqual(t.words(401.0 + ctx.KEEP_S), [])
        t.clear()
        self.assertEqual(t.words(401.0), [])

    def test_reading_while_another_thread_writes(self):
        t = ctx.Talk()
        t.note("甲", 1.0)
        real = t._said

        class Busy:
            def __iter__(self):
                got = list(real)
                real.append((1.0, ["乙"]))
                return iter(got)
        t._said = Busy()
        self.assertEqual(t.words(1.0), ["甲"])

    def test_not_too_many(self):
        t = ctx.Talk()
        for i in range(50):
            t.note(f"词{i} 名{i} 字{i} 句{i} 话{i} 言{i}", 1.0)
        self.assertEqual(len(t.words(2.0)), ctx.MOST)

    def test_only_what_it_said_or_you_typed(self):
        """嘴里说的可能本来就听错了，不拿来当准。"""
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.talk, svc.subs, svc.turn_at, svc.used_at = ctx.Talk(), [], 0.0, 0.0
        svc.emit("user", text="竞电融")
        svc.emit("agent", text="静电容")
        self.assertEqual(svc.talk.words(server.time.monotonic()), ["静电容"])


@unittest.skipUnless(asr_homophone.shared().load(), "没有词典")
class Swapped(unittest.TestCase):
    """最后的字跟识别器原样写的对一遍：哪些名字是改出来的。"""

    def test_which_names_were_changed(self):
        py, near = ctx_pinyin(), ("张谦", "张倩", "青茶山")
        for raw, now, want in (("给张千发消息", "给张谦发消息。", [("张千", "张谦", ["张倩"])]), ("给张倩发消息", "给张倩发消息", []), ("打开 github", "打开GitHub", []),
                               ("看清差山的视频", "看青茶山的视频", [("清差山", "青茶山", [])]), ("", "给张谦发消息", [])):
            self.assertEqual(ctx.swapped(raw, now, near, py), want, raw)

    def test_a_name_that_is_on_no_list(self):
        """“李婧”被同音字那一步改成了更常见的“李静”：原来写的那个也是候选。平常词改了字不算名字。"""
        self.assertEqual(ctx.swapped("给李婧发消息", "给李静发消息", (), ctx_pinyin()), [("李婧", "李静", ["李婧"])])
        self.assertEqual([x[2] for x in ctx.swapped("删除这个文价", "删除这个文件", (), ctx_pinyin())], [None])


class Wired(unittest.TestCase):
    def test_the_recogniser_gets_them(self):
        x = engine.XAsr.__new__(engine.XAsr)
        x._words, x._hot, x._homo = ("阆中",), "", mock.Mock(fix=lambda t: t)
        res = mock.Mock(text="郎中好玩吗", tokens=["▁郎", "▁中", "▁好", "▁玩", "▁吗"], ys_log_probs=[-2.0, 0, 0, 0, 0])
        x.rec = mock.Mock(create_stream=lambda hotwords: mock.Mock(result=res))
        with mock.patch.object(engine.heard, "pinyin", lambda: PY):
            self.assertEqual(x.transcribe_raw(engine.np.zeros(16000, engine.np.float32)), "阆中好玩吗")
        self.assertEqual(x.raw, "郎中好玩吗")      # 原来写的是什么也留着


if __name__ == "__main__":
    unittest.main()
