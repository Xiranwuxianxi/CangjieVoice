"""该想的时候停下来想：把前后画面交给云端模型慢慢判断，本机只管什么时候问、照着办。"""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from desktop import ponder  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, build_messages  # noqa: E402
from test_longjob import GAME, NEXT, Moving  # noqa: E402

PLAN = "现在：在第一关\n原因：无\n规则：红的点左边，蓝的点右边\n接着：点「完成这一步」\n别再：无\n再点：该\n细想：不要\n办完：是"
SAME = 'click 300 300 "提交"\n'
END = 'done "全部都好了。"\n'


class Reading(unittest.TestCase):
    def test_reads_the_lines(self):
        a = ponder.read("**现在**：停在第二页\n原因：没勾同意\n规则：无\n接着：先勾上\n再点下一步\n别再：无。\n再点：不该，没用\n细想：要，每步都要算\n办完：否")
        self.assertEqual((a.now, a.why, a.rules, a.dont), ("停在第二页", "没勾同意", "", ""))
        self.assertIn("再点下一步", a.then)
        self.assertEqual((a.again, a.careful, a.over), (False, True, False))
        self.assertIsNone(ponder.read("我看不清"))
        self.assertIsNone(ponder.read(""))

    def test_rules_seen_once_are_kept(self):
        first = ponder.read(PLAN)
        later = ponder.read("现在：第三关\n规则：无\n接着：点蓝的", first)
        self.assertEqual(later.rules, first.rules)
        self.assertIn("红的点左边", later.told(False))
        self.assertNotIn("点蓝的", later.told(False))

    def test_not_too_often(self):
        now, asked = [0.0], []
        p = ponder.Ponder(lambda *a: asked.append(1) or PLAN, clock=lambda: now[0])
        px = np.zeros((40, 40, 3), np.uint8)
        self.assertTrue(p.start(ponder.START, "做", [], "", px))
        p._busy.wait(2)
        self.assertFalse(p.start(ponder.STILL, "做", [], "", px))
        now[0] += ponder.GAP_S + 1
        self.assertTrue(p.start(ponder.STILL, "做", [], "", px))
        p._busy.wait(2)
        p.count = ponder.MOST
        self.assertFalse(p.start(ponder.AGAIN, "做", [], "", px))

    def test_a_failed_think_changes_nothing(self):
        def broken(*_):
            raise OSError("断了")
        p = ponder.Ponder(broken)
        p.start(ponder.START, "做", [], "", np.zeros((40, 40, 3), np.uint8))
        self.assertTrue(p.wait(threading.Event(), 2))
        self.assertIsNone(p.advice)

    def test_he_can_stop_it_while_it_thinks(self):
        hold, stop = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        p = ponder.Ponder(lambda *_: hold.wait(5) and PLAN)
        p.start(ponder.START, "做", [], "", np.zeros((40, 40, 3), np.uint8))
        stop.set()
        self.assertFalse(p.wait(stop, 5))


class Thinks(Moving):
    """会停下来想的：answers 是每回想出来的话，最后一条一直用下去。"""

    def __init__(self, *rounds, answers=(PLAN,), moves=True, **k):
        super().__init__(*rounds, **k)
        self.thought, answers = [], list(answers)

        def think(system, text, pictures):
            self.thought.append((text, [n for n, _ in pictures]))
            return answers.pop(0) if len(answers) > 1 else answers[0]
        self.planner.think, self.planner.thinks = think, True
        if not moves:      # 点了没用
            self.screen._pixels = np.full((self.screen.height, self.screen.width, 3), 90, np.uint8)

            def still(cmd, mode, real=self.screen.execute):
                res = real(cmd, mode)
                self.screen._pixels = np.full((self.screen.height, self.screen.width, 3), 90, np.uint8)
                self.screen._pixels[-30:] = 90 + 60 * (len(self.done) % 3)      # 底下有条滚动的广告：光看画面动没动，会当成点成了
                return res
            self.screen.execute = still


class Working(unittest.TestCase):
    def play(self, me, text=GAME):
        self.addCleanup(me.stop)
        return me.handle_turn(text, say_fn=lambda t, *_: me.said.append(t) or {})["reply"]

    def test_reads_the_rules_first_and_keeps_them(self):
        me = Thinks(NEXT, NEXT, END, END)
        self.assertEqual(self.play(me), "全部都好了。")
        self.assertIn("刚要开始做", me.thought[0][0])
        self.assertIn("听搭档的要求换背景", me.thought[0][0])
        for r in me.planner.requests:
            self.assertIn("红的点左边", " ".join(r.history))

    def test_same_spot_again_is_judged_by_the_model(self):
        """点了没用还接着点：第二下之前就问云端，它说没用就不点了。"""
        no = "现在：没提交成\n原因：同意没勾\n规则：无\n接着：先勾同意\n别再：点提交\n再点：不该\n细想：不要\n办完：否"
        yes = PLAN
        me = Thinks(SAME, SAME, 'click 700 700 "同意"\n', END, END, answers=(PLAN, no, yes), moves=False)
        self.play(me, "把这张报名表填完")
        self.assertEqual(me.did(), [("click", "提交"), ("click", "同意")])
        text, names = me.thought[1]
        self.assertIn("同一个地方连着点", text)
        self.assertEqual(names[-1], "现在")
        self.assertTrue(any("之前" in n for n in names))
        self.assertTrue(any("先勾同意" in " ".join(r.history) for r in me.planner.requests))

    def test_same_button_that_works_is_not_asked_every_time(self):
        me = Thinks(SAME, SAME, SAME, SAME, SAME, END, END, moves=False)
        self.play(me)
        self.assertEqual(len(me.did()), 5)
        self.assertEqual(sum("同一个地方连着点" in t for t, _ in me.thought), 1)

    def test_done_is_checked_against_what_he_asked(self):
        no = PLAN.replace("办完：是", "办完：否").replace("原因：无", "原因：第三关还没做")
        me = Thinks(NEXT, END, END, 'click 200 200 "第三关"\n', END, END, answers=(PLAN, no, PLAN))
        self.assertEqual(self.play(me), "全部都好了。")
        self.assertIn(("click", "第三关"), me.did())

    def test_each_step_is_thought_over_when_the_rules_need_it(self):
        me = Thinks(NEXT, END, END, answers=(PLAN.replace("细想：不要", "细想：要"),))
        self.play(me, "把这张报名表填完")
        self.assertTrue(all(r.think for r in me.planner.requests))
        hurry = Thinks(NEXT, END, END, answers=(PLAN.replace("细想：不要", "细想：要"),))
        self.play(hurry)      # 他说了要盯着、抢时间的：一步多想几秒就错过了
        self.assertFalse(any(r.think for r in hurry.planner.requests))

    def test_short_jobs_do_not_stop_to_think(self):
        me = Thinks('click 100 200 "晨光"\ndone "换好了。"\n')
        self.assertEqual(self.play(me, "把背景换成晨光色"), "换好了。")
        self.assertEqual(me.thought, [])


class Asking(unittest.TestCase):
    def test_thinking_is_switched_on_only_there(self):
        cfg = DeepSeekConfig(api_key="k", base_url="https://x.test/v1", model="m", think_extra={"thinking": {"type": "enabled"}, "thinking_budget": 1500})
        plan, sent = DeepSeekFlashPlanner(cfg), []
        plan._mind = DeepSeekFlashPlanner(cfg)
        plan._mind._run = lambda payload, timing: sent.append(payload) or iter([(0, PLAN)])
        self.assertEqual(plan.think("规矩", "他的话", [("现在", np.zeros((60, 80, 3), np.uint8))]), PLAN)
        self.assertEqual(sent[0]["thinking"], {"type": "enabled"})
        self.assertEqual([c["type"] for c in sent[0]["messages"][1]["content"]], ["text", "text", "image_url"])
        me = Moving(END)
        self.addCleanup(me.stop)
        me.handle_turn(GAME, say_fn=lambda *_: {})
        req = me.planner.requests[0]
        self.assertEqual(plan.build_payload(req)["thinking"], {"type": "disabled"})
        req.think = True
        self.assertEqual(plan.build_payload(req)["thinking_budget"], 600)

    def test_never_thinks_without_the_means(self):
        self.assertFalse(DeepSeekFlashPlanner(DeepSeekConfig(api_key="k", think_extra={})).thinks)
        self.assertFalse(DeepSeekFlashPlanner(DeepSeekConfig(api_key="k", vision=False, think_extra={"a": 1})).thinks)


if __name__ == "__main__":
    unittest.main()
