"""旁边飘来的话不能弄坏正在办的事，也不能关掉他的窗口；开着的不再点关，没办完不收工。都是真考试里出过的错。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import interject  # noqa: E402
from desktop import longjob  # noqa: E402
from test_longjob import NEXT, Moving  # noqa: E402

JOB = "玩这个小游戏：点击“开始”一次，打开声音听里面的人说话，每关自动开始，看到结算画面就停下"
END = 'done "全部五关都过了，结算出来了。"\n'


class StrayWords(unittest.TestCase):
    def play(self, *rounds, said="", window=(), answer="停", text=JOB):
        def during(me, n):
            if n == 1 and said:
                ears = me._desktop_runner.ears
                if window:
                    ears.ask = lambda pid: {}
                    ears._stop, ears._now = SimpleNamespace(is_set=lambda: False, set=lambda: None), list(window)
                me.interrupted(said)
        me = Moving(*rounds, answer=answer, during=during)
        self.addCleanup(me.stop)
        me.reply = me.handle_turn(text, say_fn=lambda t, *_: me.said.append(t) or {})["reply"]
        return me

    def test_words_drifting_by_do_not_end_a_long_job(self):
        """真实出过的错：“睡觉吧”“老说老师说”被模型认成喊停，后面几关全没做。"""
        for said in ("睡觉吧", "老说老师说。"):
            me = self.play('click 100 200 "开始"\n', 'click 300 300 "第一题"\n', 'click 500 300 "第二题"\n', *[END] * 3, said=said)
            self.assertEqual([x for _, x in me.did()], ["开始", "第一题", "第二题"], said)
        me = self.play('click 100 200 "开始"\n', *[NEXT] * 6, said="行了，不用弄了")      # 他真喊停：照停
        self.assertLess(len(me.did()), 4)

    def test_what_the_window_says_is_not_his_order(self):
        """正听着的窗口里放出一句“小诺先停一下”，麦克风又听进来一遍：不停手，也不当成他补的话。"""
        me = self.play('click 100 200 "开始"\n', 'click 300 300 "第一题"\n', *[END] * 3, said="小诺先停一下。", window=["小林，别停，接着看。小诺，先停一下。"])
        self.assertIn("第一题", [x for _, x in me.did()])
        self.assertFalse([a for a in me._desktop_runner.asides if "小诺" in a.text])
        self.assertTrue(interject.echoed("小林别停接着看", ["小林，别停，接着看。"]))
        self.assertFalse(interject.echoed("把字调大一点", ["小林，别停，接着看。"]))

    def test_a_guess_never_closes_his_window(self):
        """真实出过的错：“关元林”被猜成“关闭当前窗口”，他开着的窗口没了。"""
        def meant(said, line):
            me = Moving()
            self.addCleanup(me.stop)
            asked, me._answered = [], lambda s, q, *_: asked.append(q) or {"reply": q}
            me.handle_turn = lambda line, *_: asked.append("做") or {"reply": "", "total_ms": 0}
            me._full = said
            me._as_meant(said, ("do", line), None, None, None, None, 0.0)
            return asked[0]
        self.assertIn("是要「关闭当前窗口」吗", meant("关元林", "关闭当前窗口"))
        self.assertIn("吗？", meant("他说那个推出", "退出微信"))
        self.assertEqual([meant("把这个窗口关掉", "关闭当前窗口"), meant("打开那个微心", "打开微信")], ["做", "做"])

    def test_what_is_on_is_not_clicked_off(self):
        """真实出过的错：要它开声音，按钮写着“声音 开”，它又点了一下，声音关了，整题作废。"""
        me = self.play('click 100 200 "开始"\n', 'click 900 50 "声音 开"\n', 'click 300 300 "第一题"\n', *[END] * 3)
        self.assertEqual([x for _, x in me.did()], ["开始", "第一题"])
        self.assertIn("已经开着", "\n".join("\n".join(r.history) for r in me.planner.requests))
        self.assertEqual(longjob.already_on("把声音关掉", "声音 开"), "")
        for name in ("打开", "展开", "公开", "声音 关", "开始 ▸"):
            self.assertEqual(longjob.already_on(JOB, name), "", name)

    def test_does_not_end_the_whole_thing_early(self):
        """真实出过的错：才过一关就点了“结束并结算”。"""
        me = self.play('click 100 200 "开始"\n', 'click 700 600 "结束并结算"\n', 'click 300 300 "第一题"\n', *[END] * 3)
        self.assertEqual([x for _, x in me.did()], ["开始", "第一题"])
        self.assertFalse(longjob.ends_it("记好以后结束会议", "结束会议"))
        self.assertFalse(longjob.ends_it("一直等到装完", "完成"))

    def test_waiting_for_the_next_one_is_not_done(self):
        for said in ("L1 失败了，等 4 秒自动进 L2。", "这页好了，自动跳到下一页"):
            self.assertTrue(longjob.halfway(said), said)
        for said in ("全部完成，5 秒后自动关闭", "会议结束了，五条都记好了", "表填好了"):
            self.assertFalse(longjob.halfway(said), said)


if __name__ == "__main__":
    unittest.main()
