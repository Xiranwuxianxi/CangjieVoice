"""忙的时候他又说了一句：喊停、说错了的马上停；补一句的并进去；另外一件事先应一声、排着，手上的不停。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fast_chat  # noqa: E402
import interject  # noqa: E402
import pc  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


class Brain(fast_chat.FastVoiceBrain):
    """认插话的模型回什么是写好的；规划器每做一步之前，先执行 during。"""

    def __init__(self, answer, *rounds, during=lambda me, n: None):
        cfg = fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m", desktop_enabled=True, desktop_always=True, desktop_mode="drive")
        self.screen = FakeBackend(elements=[])
        self.planner = FakePlanner(list(rounds))
        runner = DesktopRunner(self.screen, planner=self.planner, mode="drive", input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda *_: True)
        super().__init__(cfg, desktop_runner=runner)
        self.answer, self.asked, self.said, self.finder = answer, [], [], lambda *a, **k: []
        self._front_window = lambda: {}
        self._reword = lambda *_: None
        self.pc = mock.Mock(parse=pc.parse, run=mock.Mock(side_effect=AssertionError("不该动真电脑")))
        real, n = self.screen.execute, [0]

        def execute(cmd, mode):
            n[0] += 1
            res = real(cmd, mode)
            during(self, n[0])
            for t in threading.enumerate():
                if t.name == "aside":
                    t.join(3)
            return res
        self.screen.execute = execute

    def _model(self, payload, stop=None, kind=""):
        self.asked.append((kind, payload["messages"][-1]["content"]))
        if isinstance(self.answer, Exception):
            raise self.answer
        yield self.answer

    def hear(self, text):
        """跟 run_loop 一样：服务交过来一句（可能是几句合的），拆开一件件办。"""
        out = []
        for one, self._took in self.asides.apart(text):
            out.append((one, self.handle_turn(one, say_fn=lambda t, *_: self.said.append(t) or {})["reply"]))
        return out


def once(text, at=1):
    return lambda me, n: n == at and me.interrupted(text)


class Midway(unittest.TestCase):
    TWO = ("press a\n", "press b\n", 'done "按好了。"\n')

    def brain(self, *a, **k):
        b = Brain(*a, **k)
        self.addCleanup(b.close)
        return b

    def test_another_job_waits_its_turn_and_is_acknowledged(self):
        b = self.brain("新", *self.TWO, 'press c\ndone "也好了。"\n', during=once("把那个小窗摆到旁边去吧"))
        b.hear("连着按几个键试试看")
        self.assertEqual(len(b.screen.log), 2)              # 手上的照样做完
        self.assertIn(b.said[0], fast_chat.NOTED)           # 当时就应了一声
        b.hear("把那个小窗摆到旁边去吧")
        self.assertEqual(len(b.screen.log), 3)

    def test_a_detail_goes_into_the_job_in_hand(self):
        b = self.brain("补", *self.TWO, during=once("要按得慢一点"))
        b.hear("连着按几个键试试看")
        self.assertIn("要按得慢一点", "".join(b.planner.requests[1].history))
        self.assertIn("要按得慢一点", b.planner.requests[1].task)
        self.assertEqual(b.hear("要按得慢一点"), [])          # 已经并进去了，不再当成一件新事办一遍
        self.assertEqual(len(b.screen.log), 2)

    def test_a_detail_that_came_too_late_is_not_lost(self):
        b = self.brain("补", 'press a\ndone "按好了。"\n', 'press b\ndone "补上了。"\n', during=once("要按得慢一点"))
        b.hear("连着按几个键试试看")
        self.assertEqual([x for x, _ in b.hear("要按得慢一点")], ["要按得慢一点"])
        self.assertEqual(len(b.screen.log), 2)

    def test_a_correction_stops_it_and_it_looks_for_the_mistake(self):
        b = self.brain("错", *self.TWO, during=once("代码写到里面去"))
        b.hear("连着按几个键试试看")
        self.assertEqual(len(b.screen.log), 1)
        b.said.clear()
        b.hear("代码写到里面去")
        self.assertIn(b.said[0], fast_chat.LOOKING)         # 先应一声
        self.assertIn("在说上次没做对", b.planner.requests[-1].retry)

    def test_a_stray_no_does_not_stop_it(self):
        """真出过：“点第一个”正要点，杂音听成一声“No.”，被模型认成喊停，没点成。"""
        for crumb in ("No.", "Oh,"):
            b = self.brain("停", *self.TWO, during=once(crumb))
            self.assertEqual(b.hear("帮我按两个键")[0][1], "按好了。", crumb)
            self.assertEqual([k for k, _ in b.asked if k == "aside"], [])
            self.assertEqual(b.hear(crumb), [], crumb)      # 也不当成下一件事
        for real in ("no no no", "不对", "停"):      # 真急了、真喊停：照停
            b = self.brain("停", *self.TWO, during=once(real))
            b.hear("帮我按两个键")
            self.assertEqual(len([x for x in b.screen.log if ":press" in x]), 1, (real, b.screen.log))

    def test_plain_stop_words_need_no_model(self):
        for said in ("停", "不对", "点错了"):
            b = self.brain("新", *self.TWO, during=once(said))
            b.hear("连着按几个键试试看")
            self.assertEqual((len(b.screen.log), b.asked), (1, []), said)

    def test_model_says_stop(self):
        b = self.brain("停", *self.TWO, during=once("行了就这样吧"))
        b.hear("连着按几个键试试看")
        self.assertEqual(len(b.screen.log), 1)
        self.assertTrue(b.hear("行了就这样吧")[0][1].startswith("停了"))

    def test_no_answer_means_wait_never_stop_never_lose(self):
        b = self.brain(OSError("断网"), *self.TWO, during=once("把那个小窗摆到旁边去吧"))
        b.hear("连着按几个键试试看")
        self.assertEqual(len(b.screen.log), 2)
        self.assertEqual(b.asides.apart("把那个小窗摆到旁边去吧")[0][0], "把那个小窗摆到旁边去吧")

    def test_once_more_needs_no_model(self):
        b = self.brain("错", *self.TWO, during=once("再关一个。"))
        b.hear("连着按几个键试试看")
        self.assertEqual((len(b.screen.log), b.asked, b.asides.said[0].kind), (2, [], interject.NEW))

    def test_what_the_service_already_did_is_not_weighed(self):
        b = self.brain("错", *self.TWO, during=lambda me, n: n == 1 and me.interrupted("声音大一点", True))
        b.hear("连着按几个键试试看")
        self.assertEqual((len(b.screen.log), b.asked), (2, []))


class HardJobs(unittest.TestCase):
    """真实反馈：“本体这个脑子太笨了，真的要做一些真东西，还是要模型来。”"""

    def test_what_takes_thinking_goes_to_the_model_with_the_picture(self):
        r = DesktopRunner(FakeBackend(elements=[]), planner=FakePlanner([]), mode="drive", text_first="page")
        page = mock.Mock(segs=[1, 2, 3, 4])
        for said in ("写完他。", "代码写到里面去", "把这个函数补全", "帮我改好这个报错", "写一封请假邮件", "这段话帮我润色一下", "解一下这道题"):
            self.assertEqual(r.text_first_decision([], said, page), (False, "hard"), said)
        for said in ("打开第三个标签页", "点进去", "点一下报告", "打开代码仓库那个文件夹"[:6]):
            self.assertEqual(r.text_first_decision([], said, page), (True, "page"), said)
        self.assertEqual(r.text_first_decision([], "往下滑", page), (False, "roll"))      # 滚哪一块，光看字看不出来

    def test_what_counts_as_writing_code(self):
        from desktop import page
        for said in ("写完他。", "代码写到里面去", "把这个函数补全", "解一下这道题", "这个报错帮我改好"):
            self.assertTrue(page.code(said), said)
        for said in ("写一封请假邮件", "打开代码仓库", "往下滑", "这段话润色一下"):
            self.assertFalse(page.code(said), said)

    def test_wrong_after_writing_code_is_still_about_code(self):
        for first, want in (("写完他。", True), ("打开第三个标签页", False)):
            b = Brain("", "press a\n", 'press b\ndone "改了。"\n')
            self.addCleanup(b.close)
            b._attempts = [{"at": b.clock() - 5, "user": first, "reply": "写好了。", "steps": "打了一段字", "retry": False}]
            b.hear("不对")
            self.assertEqual((b.planner.requests[0].coding, b.planner.requests[0].hard), (want, True), first)

    def test_a_whole_program_fits_in_one_answer(self):
        from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, PlanRequest
        import numpy as np
        from desktop.protocol import ScreenFrame
        p = DeepSeekFlashPlanner(DeepSeekConfig(api_key="k", hard_extra={"enable_thinking": True}))
        frame = ScreenFrame(4, 4, pixels=np.zeros((4, 4, 3), np.uint8))
        easy, hard = (p.build_payload(PlanRequest(task="x", frame=frame, hard=h)) for h in (False, True))
        self.assertEqual((easy["max_tokens"], hard["max_tokens"]), (512, 2400))
        self.assertNotIn("enable_thinking", easy)
        self.assertTrue(hard["enable_thinking"])
        self.assertNotIn("enable_thinking", p.build_payload(PlanRequest(task="x", frame=frame, hard=True, round=2)))      # 只有第一轮先想，不然步步都慢
        p.config.code_extra = {"thinking_budget": 4000}
        for rnd in (1, 2, 5):      # “写代码嘛，追求什么速度呀？追求准确率”：每一轮都想够
            code = p.build_payload(PlanRequest(task="x", frame=frame, hard=True, coding=True, round=rnd))
            self.assertEqual((code["max_tokens"], code["thinking_budget"]), (6000, 4000))
        for url, thinks in (("https://dashscope.aliyuncs.com/v1", True), ("https://api.deepseek.com/v1", False)):
            b = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url=url, api_key="k", model="m"))
            self.addCleanup(b.close)
            self.assertEqual(bool(b._build_desktop_planner().config.hard_extra), thinks)


class Apart(unittest.TestCase):
    def test_several_things_said_in_a_row_are_done_one_by_one(self):
        """真实出过的错：忙着的时候连说几句“再关”“回去”，交过来成了一整句“在关 在关 回去”，谁也看不懂。"""
        a = interject.Asides()
        for text, kind in (("再关", interject.NEW), ("要快一点", interject.ADD), ("再关", interject.NEW), ("回去", interject.NEW)):
            a.add(text).kind = kind
        a.said[1].done = True
        self.assertEqual(a.apart("再关 要快一点 再关 回去"), [("再关", "新"), ("再关", "新"), ("回去", "新")])
        self.assertEqual(a.said, [])
        self.assertEqual(a.apart("打开微信"), [("打开微信", "")])

    def test_two_halves_stay_together(self):
        a = interject.Asides()
        a.add("帮我把那个")
        a.add("文件打开")
        self.assertEqual(a.apart("帮我把那个 文件打开"), [("帮我把那个 文件打开", "")])

    def test_only_a_clear_answer_counts(self):
        self.assertEqual([interject.read(x) for x in ("新", " 错。", "“补”", "停", "新的一件事", "我觉得是新", "")], ["新", "错", "补", "停", None, None, None])


if __name__ == "__main__":
    unittest.main()
