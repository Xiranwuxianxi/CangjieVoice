"""说一遍就教会一个词、问清楚、忘掉。纯离线，不用识别模型。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import asr_homophone  # noqa: E402
import attention  # noqa: E402
import fast_chat  # noqa: E402
import heard  # noqa: E402
import memory  # noqa: E402
import reminders  # noqa: E402
import server  # noqa: E402
import spell_word  # noqa: E402
from settings_store import SettingsStore  # noqa: E402

BOOK = len(heard.pinyin()) > 1000 and asr_homophone.shared().load()
need_book = unittest.skipUnless(BOOK, "没下载读音词典")


def taught(s, typed=False):
    got = spell_word.teach(s, heard.pinyin(), typed)
    return got and (got.word or got.ask)


@need_book
class TeachTests(unittest.TestCase):
    def test_ways_people_describe_characters(self):
        for said, want in (
                ("记住，图鸭是图画的图、鸭子的鸭", "图鸭"), ("记住土鸭是图画的图鸭子的鸭。", "图鸭"), ("请记住这个词，土鸭，图画的图，鸭子的鸭", "图鸭"),
                ("记一下，图鸭是涂画的图鸭子的鸭", "图鸭"),                      # 连说明都听错了一个字
                ("记住徐凌是双人旁的徐，冰凌的凌", "徐凌"), ("记住，陈江是耳东陈，三点水的江", "陈江"), ("记住，林晓是双木林，春晓的晓", "林晓"),
                ("记住图鸭的图是图画的图", "图鸭"),                            # 只说清一个字，别的照听到的
                ("记住，李实事是木子李，实事的实，事情的事", "李实事"),
                ("记住，Tabbit 是 T A B B I T", "Tabbit"), ("记住，塔比特是 T A 两个 B I T", "Tabbit"), ("记住 GPT 是 G P T", "GPT"),
                ("记住这个词，清茶山 IF，青色的青，喝茶的茶，大山的山，字母 I F", "青茶山IF")):
            self.assertEqual(taught(said), want, said)

    def test_stored_at_once_only_with_solid_evidence(self):
        """原话没听歪、说明是真词、跟名字对得上，才直接记；差一点都先放进框里请他看。"""
        T = heard.pinyin()
        for s in ("记住，图鸭是图画的图、鸭子的鸭", "记住，蓝芽是蓝色的蓝，发芽的芽", "记住 GPT 是 G P T"):
            got = spell_word.teach(s, T)
            self.assertTrue(got.word and got.sure, s)
        self.assertEqual(spell_word.teach("记住，图鸭是图画的图、鸭子的鸭", T).how, "图画的图、鸭子的鸭")
        for s, draft in (("记住，韩家宁是韩国的韩，家人的家，宁静的宁", "韩家宁"), ("记住，涂鸦是图画的图，压制的压", "图压"),
                         ("记住，罗星河是罗列的罗，星空的星，河流的河", "罗星河"),      # 河流、合流一个音：写对了也先请他看一眼
                         ("记住，苏彦州是苏州的苏，海晏河清的燕，新州的州", "苏晏州"), ("记住，图鸭的图是图画的图", "图鸭"),
                         ("第一种，图鸭是图画的图，鸭子的鸭", "图鸭"), ("记住，塔比特是 T A 两个 B I T", "Tabbit"), ("记住，李沐是木子里，沐浴的沐", "李沐")):
            got = spell_word.teach(s, T)
            self.assertEqual((got.draft, got.sure), (draft, False), s)
            self.assertIn("框里", got.ask)

    def test_unclear_character_is_asked_not_guessed(self):
        got = spell_word.teach("记住，王伟是三横王，单人旁的伟", heard.pinyin())
        self.assertEqual((got.word, set(got.options)), ("", {"伟", "伪"}))
        self.assertRegex(got.ask, "框里.*的伟")
        T = heard.pinyin()
        for a in ("伟大的伟", f"第{'一二'[got.options.index('伟')]}个"):
            now = spell_word.answer(got, a, T)
            self.assertEqual((now.word, now.sure), ("王伟", True), a)
        self.assertIsNone(spell_word.answer(got, "打开微信", T))
        self.assertIn("还是", taught("记住，张一是弓长张，意义的意"))             # 两个字一个音，光听分不出
        self.assertEqual(taught("记住，张意是弓长张，意义的意", typed=True), "张意")      # 打字写的，字就是准的
        half = spell_word.teach("记住，图鸭是图画的图", T)
        self.assertEqual(half.draft, "图鸭")
        self.assertEqual(spell_word.answer(half, "鸭子的鸭。", T).word, "图鸭")

    def test_misheard_description_is_asked_not_guessed(self):
        """识别器真的听成过的样子（合成的声音）：说明自己也错了，宁可问，不照着错的记。"""
        T = heard.pinyin()
        for said, left in (("记住，涂鸦是图画的土，鸭子的鸭", "图土"), ("记住，右键是右子的右，看见的见", "游幼柚右"), ("记住涂鸦的图是图画的图", ""),
                           ("记一下，云溪阁是云朵的云，西西的西，得的得", "")):
            got = spell_word.teach(said, T)
            self.assertEqual((got.word, set(got.options), got.sure), ("", set(left), False), said)
            self.assertIn("框里", got.ask)

    def test_go_straight_to_the_box(self):
        T = heard.pinyin()
        for s, draft in (("教你一个词", ""), ("叫你一个词。", ""), ("我教你个新词。", ""), ("教你一个词，蓝芽", "蓝芽"), ("来，教你一个名字", ""), ("记一个新词", "")):
            got = spell_word.teach(s, T)
            self.assertEqual((got.word, got.draft, got.sure), ("", draft, False), s)
            self.assertTrue(spell_word.about_words(s, {}), s)
        for s in ("叫你一声", "他叫你一个人去", "教你一个办法", "我教你做个词典", "教你一个词是什么意思", "学个词怎么这么难"):
            self.assertIsNone(spell_word.teach(s, T), s)

    def test_a_misheard_opening_needs_a_spelling_after_it(self):
        T = heard.pinyin()
        for s in ("第一种，墨鱼印是墨水的墨，鲸鱼的鱼，印章的印", "地主，江淮是三点水的江，淮河的淮"):
            self.assertIsNotNone(spell_word.teach(s, T), s)
        for s in ("第一种是我的，第二种是你的", "地主是旧社会的说法", "我叫陈江，耳东陈，长江的江", "第一种是红色的红，第二种是蓝色的", "他是我朋友的朋友，她是我妈妈的妈妈", "第一种是木头的，第二种是铁的", "记住，苏州是江苏的城市"):
            self.assertIsNone(spell_word.teach(s, T), s)

    def test_other_remember_sentences_are_left_alone(self):
        """“记住……”早就有别的意思：记一件事、记脾气、定提醒。"""
        for s in ("记住我每周三不排课", "记住我喜欢你说短一点", "记住小王的生日是五月五号", "记住，项目的负责人是小李", "记住我老婆的名字是李沐晴", "记住，今天的课是数学的课",
                  "记住我是小明的爸", "记住我的导师姓周", "记得提醒我交报告", "记住别忘了带伞", "记一下明天下午三点开会", "学一下这个", "记住，图鸭", "记住，这个是我的家", "记住，他是我大学的同学"):
            self.assertIsNone(taught(s), s)
            self.assertFalse(spell_word.half(s), s)
        self.assertEqual(memory.wants_keep("记住我每周三不排课"), "我每周三不排课")
        self.assertIsNotNone(reminders.parse("明天下午三点提醒我开会", time.time()))

    def test_forget_only_a_known_word(self):
        T, book = heard.pinyin(), {"土鸭": "图鸭", "Tabbit": "Tabbit"}
        for s in ("忘掉图鸭", "忘掉土鸭。", "把图鸭忘掉", "删掉图鸭这个词", "忘掉刚才那个词", "忘掉刚才教你的词", "别记图鸭了"):
            self.assertEqual(spell_word.forgets(s, book, T, "图鸭"), "图鸭", s)
        self.assertEqual(spell_word.forgets("忘掉 tabbit", book, T), "Tabbit")
        for s in ("删掉图鸭", "忘掉我说的那个网站的事", "我忘了图鸭", "忘了密码", "打开图鸭"):      # “删掉图鸭”可能是删文件
            self.assertEqual(spell_word.forgets(s, book, T, "图鸭"), "", s)

    def test_no_false_alarm_on_everyday_talk(self):
        rows = [ln.split("|", 1)[-1] for n in ("chatter", "commands", "exam_chatter", "exam_commands")
                for ln in (ROOT / "attention_data" / f"{n}.txt").read_text("utf-8").splitlines()]
        self.assertGreater(len(rows), 2000)
        self.assertEqual([s for s in rows if spell_word.about_words(s, {"土鸭": "图鸭"}) or spell_word.half(s)], [])


@need_book
class BrainTests(unittest.TestCase):
    """从大脑那头走一遍：教、问、答、忘掉。"""

    def setUp(self):
        self.now, self.words, self.said, self.box = [100.0], {}, [], []

        def control(action, value):
            if action == "ask_name":
                self.box.append(value)
            if action != "learn":
                return {}
            old = dict(self.words)
            if value.get("forget"):
                self.words = {k: v for k, v in old.items() if value["forget"] not in (k, v)}
            elif value.get("word"):
                self.words = heard.merge(old, value["heard"], value["word"], heard.common_word)
            return {"ok": True, "words": self.words, "changed": self.words != old}
        self.runner = mock.Mock()
        self.brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m"), desktop_runner=self.runner,
                                              control_fn=control, clock=lambda: self.now[0])
        self.brain.memory = mock.Mock()

    def turn(self, text, typed=False):
        self.now[0] += 5
        self.said.clear()
        self.brain.typed = typed
        self.brain.handle_turn(text, lambda t, *_: self.said.append(t) or {})
        return " ".join(self.said)

    def test_teach_confirm_and_undo(self):
        self.assertEqual(self.turn("记住，土鸭是图画的图、鸭子的鸭"), "图鸭，图画的图、鸭子的鸭，记住了。说错了就讲“忘掉刚才那个词”。")
        self.assertEqual(self.words, {"土鸭": "图鸭"})
        self.assertEqual(self.turn("忘掉刚才那个词"), "「图鸭」我忘掉了。")
        self.assertEqual(self.box, [])
        self.assertEqual(self.words, {})
        self.runner.run.assert_not_called()
        self.brain.memory.add.assert_not_called()

    def test_ask_then_answer_or_drop(self):
        self.assertIn("还是", self.turn("记住，王伟是三横王，单人旁的伟"))
        self.assertTrue(self.turn("伟大的伟").startswith("「王伟」记住了。"))
        self.assertIn("还是", self.turn("记住，张一是弓长张，意义的意"))
        self.assertEqual(self.turn("算了"), "好，不记了。")
        self.assertNotIn("张意", self.words.values())

    def test_not_certain_ends_at_the_box(self):
        """没听准：一个字都不存，最像的写法放进打字框；改一个字按回车，或者说一声“对”。"""
        self.assertIn("框里", self.turn("记住，涂鸦是图画的图，压制的压"))
        self.assertEqual((self.box, self.words), ([{"heard": "涂鸦", "draft": "图压"}], {}))
        self.assertTrue(self.turn("图鸭", typed=True).startswith("「图鸭」记住了。"))
        self.assertIn("图鸭", self.words.values())
        self.assertIn("框里", self.turn("第一种，蓝芽是蓝色的蓝，发芽的芽"))
        self.assertTrue(self.turn("对").startswith("蓝芽，蓝色的蓝、发芽的芽，记住了。"))
        self.assertIn("框里", self.turn("教你一个词"))
        self.assertTrue(self.turn("Tabbit", typed=True).startswith("「Tabbit」记住了。"))
        box, filled = spell_word.Lesson("", ask="。"), spell_word.Lesson("涂鸦", draft="图压")      # 没理那个框，打的是别的事
        self.assertEqual([spell_word.fits(box, t) for t in ("下一页", "打开微信", "帮我查一下天气", "换一首", "图鸭")], [False] * 4 + [True])
        self.assertEqual([spell_word.fits(filled, t) for t in ("明天开会", "图鸭", "Tuya")], [False, True, True])
        self.assertEqual(set(self.words.values()), {"图鸭", "蓝芽", "Tabbit"})

    def test_a_spoken_yes_reaches_it(self):
        """问句说完，那声“对”要放得进来，不能当成旁边的闲话。"""
        for s in ("第一种，蓝芽是蓝色的蓝，发芽的芽", "记住，王伟是三横王，单人旁的伟", "记住，图鸭是图画的图"):
            self.assertRegex(spell_word.teach(s, heard.pinyin()).ask, "？$", s)

    def test_secrets_are_not_kept(self):
        self.assertIn("不存", self.turn("记住，密码是秘密的密，号码的码"))
        self.assertEqual(self.words, {})


class WindowTests(unittest.TestCase):
    def test_what_was_heard_is_filled_in(self):
        """打字框先填好听到的；他正打着字不动，旁边的闲话不清掉。"""
        page = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        self.assertIn('if (e.queued && drafted && $("txt").value === drafted)', page)
        self.assertIn('if (e.draft !== undefined && (!$("txt").value.trim() || $("txt").value === drafted)) $("txt").value = drafted = e.draft;', page)
        self.assertIn("忘掉图鸭", (ROOT / "app" / "ui" / "settings.html").read_text("utf-8"))


@need_book
class HearingTests(unittest.TestCase):
    def service(self, words):
        s = server.VoiceService.__new__(server.VoiceService)
        s.settings = SettingsStore(None, persist=False)
        s.settings.update({"hotwords": words})
        s.gate, s.emitted = attention.Gate(clock=lambda: 1000.0), []
        s.writing, s.listeners, s.speaking_agent, s.say_waiting, s.last_listen = ("", 0.0), {}, "", False, 0.0
        s.emit = lambda *a, **k: s.emitted.append(a[0])
        s._direct_routing_active = lambda: True
        return s

    def test_teaching_is_never_taken_for_chatter(self):
        s = self.service({"土鸭": "图鸭"})
        for t in ("记住，图鸭是图画的图、鸭子的鸭", "忘掉图鸭", "记住，Tabbit 是 T A B B I T", "教你一个词", "第一种，图鸭是图画的图，鸭子的鸭"):
            self.assertEqual(s.for_me(t), t)
        self.assertEqual(self.service({}).for_me("忘掉图鸭"), "")            # 没教过，就还是旁边的闲话

    def test_enrolling_a_voice_is_not_teaching(self):
        """“记住我的声音，我是谁”是登记声音，开头一样，也不能抢过来。"""
        T = heard.pinyin()
        for t in ("记住我的声音，我是小王", "记住我的声音，我叫图鸭", "记一下我的声音", "记住我的嗓音，我是立早章", "记住我的声音我是弓长张的张伟"):
            self.assertIsNone(spell_word.teach(t, T), t)

    def test_answers_to_its_question_get_through(self):
        """它问了是哪个字，答的那句要放得进来。"""
        for said, answers in (("第一种，蓝芽是蓝色的蓝，发芽的芽", ("对", "是的", "不用了")), ("记住，王伟是三横王，单人旁的伟", ("伟大的伟", "第一个", "算了")),
                              ("记住，图鸭是图画的图", ("鸭子的鸭",))):
            for a in answers:
                s = self.service({})
                self.assertTrue(s.for_me(said), said)
                s.gate.replied(spell_word.teach(said, heard.pinyin()).ask)
                self.assertTrue(s.for_me(a), (said, a))

    def test_a_pause_in_the_middle_does_not_cut_it(self):
        self.assertTrue(spell_word.half("记住，图鸭是图画的图"))
        self.assertFalse(spell_word.half("记住，图鸭是图画的图 鸭子的鸭"))
        s = self.service({})
        self.assertEqual(s.for_me("记住，图鸭是图画的图"), "记住，图鸭是图画的图")
        self.assertEqual(s.for_me("鸭子的鸭"), "鸭子的鸭")


if __name__ == "__main__":
    unittest.main()
