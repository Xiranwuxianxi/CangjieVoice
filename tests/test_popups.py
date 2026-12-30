"""盯着弹窗：教过的那种在本机认、当场点；要看内容的、长得像意思相反的、字没认清的，都不在本机点。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from desktop import longjob, popups  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.ocr import Line  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

SAY = "帮我盯着这个会议，有人申请加入就点允许，一直到名单锁定为止"
W, H, C = 1440, 900, 18      # 一个字 18 见方


class World:
    """画得出、也认得出字的假屏幕：每个字是一小块花纹，认字照着记下的位置念。"""

    def __init__(self):
        self.pops, self.bare, self.status, self.garble = [], np.full((H, W, 3), 238, np.uint8), "等待成员申请加入", ""
        self.disabled, self.clicks, self.reads, self.ever = False, [], 0, []
        self.bare[70:640, 270:1170] = 255

    def add(self, who, what="申请加入会议", buttons=("允许", "拒绝"), at=(1000, 60)):
        p = NS(words=who + what, buttons=buttons, at=at)
        self.ever.append(p)
        self.pops.append(p)
        return p

    @staticmethod
    def buttons(p):
        x, y = p.at[0] + 16, p.at[1] + 56
        for b in p.buttons:
            yield b, (x, y, x + 52 + C * len(b), y + 40)
            x += 60 + C * len(b)

    def _items(self, pops):
        yield self.status, (306, 180), (255, 255, 255), None
        for p in pops:
            x, y = p.at
            yield None, (x, y, x + 400, y + 112), (255, 247, 214), p
            yield p.words, (x + 16, y + 16), (255, 247, 214), p
            for i, (b, box) in enumerate(self.buttons(p)):
                yield None, box, (37, 99, 235) if i == 0 else (255, 255, 254), p
                yield b, (box[0] + 26, box[1] + 11), None, p

    def pixels(self):
        px = self.bare.copy()
        for text, at, ground, _ in self._items(self.pops):
            if text is None:
                l, t, r, b = at
                px[t:b, l:r], px[t + 1:b - 1, l + 1:r - 1] = 150, ground
                continue
            for i, c in enumerate(text):
                x, y = at[0] + i * C, at[1]
                dark = np.random.RandomState(ord(c)).rand(6, 5).repeat(3, 0).repeat(3, 1) > 0.5
                px[y:y + 18, x:x + 15][dark] = 20
        return px

    def read(self, pixels, box=None, scale=1):
        """只认得出画面上还画着的。"""
        self.reads += 1
        box, out, had = box or (0, 0, W, H), [], set()
        for text, at, _, _ in self._items(self.ever) if pixels.shape == (H, W, 3) else ():
            if text is None:
                continue
            words = []
            for i, c in enumerate(text):
                x, y = at[0] + i * C, at[1]
                dark = np.random.RandomState(ord(c)).rand(6, 5).repeat(3, 0).repeat(3, 1) > 0.5
                if box[0] <= x and x + 15 <= box[2] and box[1] <= y and y + 18 <= box[3] and (pixels[y:y + 18, x:x + 15][dark] == 20).all() and c not in self.garble and (x, y) not in had:
                    had.add((x, y))
                    words.append((c, (x, y, x + 15, y + 18)))
            if words:
                out.append(Line(tuple(words)))
        return out

    def press(self, x, y):
        for p in reversed(self.pops):
            if p.at[0] <= x < p.at[0] + 400 and p.at[1] <= y < p.at[1] + 112:
                for b, (l, t, r, d) in self.buttons(p):
                    if l <= x < r and t <= y < d:
                        self.clicks.append((p.words, b))
                        self.pops.remove(p)
                return


def sentry(world, say=SAY):
    s = popups.Sentry(world, say)
    s.rest(world.pixels())
    return s


class Which(unittest.TestCase):
    def test_what_he_said_is_the_rule(self):
        for s, want in ((SAY, ("允许", "申请加入")), ("看到有人申请入会就点“准入”，盯着", ("准入", "申请入会")), ("有广告弹出来就点关闭", None), ("盯着会议，有人要退出就点拒绝", None), ("盯着弹窗，来一个点一个，直到没有", None)):
            got = popups.spoken(s)
            self.assertEqual(got and (got.button, got.cue), want, s)

    def test_anything_that_needs_judging_goes_to_the_model(self):
        self.assertTrue(popups.steady(SAY))
        for s in ("盯着会议，有人申请就点允许，但是只放王芳和陈晨", "有人申请加入就点允许，名单里的才放", "有人申请就点允许，不认识的别放", "有人申请就点允许，其他的点拒绝", "如果是我们班的，申请了就点允许"):
            self.assertFalse(popups.steady(s), s)
            self.assertTrue(popups.Sentry(World(), s).off, s)
        self.assertFalse(popups.steady(SAY, ("后面的只放王芳",)))

    def test_buttons_that_cannot_be_taken_back_are_never_pressed_here(self):
        for b in ("允许", "准入", "同意", "确定", "知道了", "OK"):
            self.assertTrue(popups.plain(b), b)
        for b in ("不允许", "拒绝", "删除", "付款", "发送", "提交", "关闭", "退出", "转账", "发布", "Delete", "Decline"):
            self.assertFalse(popups.plain(b), b)

    def test_a_button_about_something_else_is_not_pressed_unless_he_named_it(self):
        """“允许远程控制”不是“允许”那一类：他没提过，就算模型点过一次，也不在本机照着点。"""
        card = popups.Card("允许远程控制", (0, 0), "王芳请求协助", ("拒绝",), (0, 0), (0, 0, 9, 9))
        rule = popups.Rule("允许远程控制", like=card)
        self.assertFalse(popups.fits(rule, card, SAY))
        self.assertTrue(popups.fits(rule, card, "盯着，有人要远程控制就点允许远程控制"))


class Looking(unittest.TestCase):
    def hit(self, world, say=SAY, s=None):
        got = (s or sentry(World(), say)).look(world.pixels())
        return (got.words, got.button) if isinstance(got, popups.Card) else got

    def shown(self, *a, say=SAY, garble="", **k):
        w = World()
        s = sentry(w, say)
        w.garble = garble
        w.add(*a, **k)
        return self.hit(w, s=s)

    def test_it_knows_the_one_he_described(self):
        self.assertEqual(self.shown("王芳"), ("王芳申请加入会议", "允许"))
        self.assertEqual(self.shown("欧阳小明", at=(60, 700)), ("欧阳小明申请加入会议", "允许"))

    def test_look_alikes_are_left_alone(self):
        for what, buttons in (("申请离开会议", ("允许", "拒绝")), ("申请录制会议", ("允许", "拒绝")), ("申请加入会议并共享屏幕", ("允许", "拒绝")), ("申请加入会议是否拒绝", ("允许", "取消")),
                              ("取消申请加入会议", ("允许", "拒绝")), ("申请加入会议", ("不允许", "再看看")), ("申请加入会议", ("确定", "取消"))):
            self.assertIn(self.shown("王芳", what, buttons), ("", "new"), what)

    def test_the_button_is_found_by_its_words_not_its_place(self):
        w = World()
        s = sentry(w)
        p = w.add("王芳", buttons=("不允许", "允许"))
        got = s.look(w.pixels())
        box = dict(w.buttons(p))["允许"]
        self.assertTrue(box[0] < got.at[0] < box[2] and box[1] < got.at[1] < box[3])

    def test_words_it_could_not_read_are_not_guessed(self):
        self.assertIn(self.shown("王芳", garble="请"), ("", "new"))
        self.assertIn(self.shown("王芳", buttons=("不允许", "再看看"), garble="不"), ("", "new"))      # “不”没认出来，剩下“允许”：旁边有字，不点

    def test_words_on_the_page_do_not_count_as_the_popup(self):
        """页面上本来就写着“等待成员申请加入”，旁边弹出来的是另一件事。"""
        self.assertIn(self.shown("", "李雷想录音", at=(300, 200)), ("", "new"))

    def test_two_at_once_and_one_half_hidden(self):
        w = World()
        s = sentry(w)
        a, b = w.add("王芳", at=(100, 300)), w.add("陈晨", at=(900, 500))
        for _ in range(2):
            got = s.look(w.pixels())
            w.press(*got.at)
            s.pressed(got)
        self.assertEqual({x for x, _ in w.clicks}, {a.words, b.words})
        w.add("赵一", at=(400, 300))
        w.add("孙悦", at=(420, 340))      # 盖住了赵一的按钮：先点上面这个，露出来再点下面那个
        got = s.look(w.pixels())
        self.assertEqual(got.words, "孙悦申请加入会议")
        w.press(*got.at)
        s.pressed(got)
        self.assertEqual(s.look(w.pixels()).words, "赵一申请加入会议")

    def test_a_button_that_does_nothing_goes_back_to_the_model(self):
        now, w = [0.0], World()
        s = popups.Sentry(w, SAY, clock=lambda: now[0])
        s.rest(w.pixels())
        w.add("王芳")
        for _ in range(popups.TRIES):
            got = s.look(w.pixels())
            self.assertIsInstance(got, popups.Card)
            s.pressed(got)
            self.assertEqual(s.look(w.pixels()), "")      # 刚点完，等它一下
            now[0] += popups.AGAIN_S
        self.assertEqual([s.look(w.pixels()) for _ in range(2)][-1], "new")

    def test_learnt_from_one_click_of_the_model(self):
        say = "帮我盯着这个会议，有新的入会请求就放进来，一直到名单锁定为止"
        w = World()
        s = sentry(w, say)
        self.assertFalse(s.ready)
        p = w.add("王芳", "想进入房间", ("准入", "忽略"))
        before, box = w.pixels(), dict(w.buttons(p))["准入"]
        at = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
        self.assertFalse(s.learn(before, *at, before))      # 点了还在：不算点对
        w.press(*at)
        self.assertTrue(s.learn(before, *at, w.pixels()))
        w.add("欧阳小明", "想进入房间", ("准入", "忽略"), at=(80, 640))
        self.assertEqual(self.hit(w, s=s), ("欧阳小明想进入房间", "准入"))
        for what, buttons in (("想离开房间", ("准入", "忽略")), ("想进入房间", ("准入", "拉黑"))):      # 有一点别的不一样，就不是同一种
            w.pops.clear()
            w.add("李雷", what, buttons, at=(80, 640))
            self.assertIn(self.hit(w, s=s), ("", "new"), what)
        s.told("后面的只放王芳")
        self.assertFalse(s.ready or s.learn(before, *at, w.pixels()))

    def test_letting_one_person_in_does_not_let_everyone_in(self):
        w = World()
        s = sentry(w, "盯着会议，王芳来了就放进来，直到名单锁定")
        p = w.add("王芳", "想进入房间", ("准入", "忽略"))
        before, box = w.pixels(), dict(w.buttons(p))["准入"]
        w.pops.clear()
        self.assertFalse(s.learn(before, (box[0] + box[2]) // 2, (box[1] + box[3]) // 2, w.pixels()))

    def test_a_clock_costs_almost_nothing(self):
        w = World()
        w.status = "会议已进行1秒"
        s = sentry(w)
        self.assertEqual([s.look(w.pixels()) for _ in range(20)], [""] * 20)
        self.assertEqual(w.reads, 0)
        for n in range(2, 9):
            w.status = f"会议已进行{n}秒"
            self.assertEqual(s.look(w.pixels()), "")
        self.assertLessEqual(w.reads, 2)
        w.status = "会议名单已经锁定"
        self.assertEqual([s.look(w.pixels()) for _ in range(3)][-1], "new")


class Job(unittest.TestCase):
    """整条路：模型慢，弹窗快。"""

    def play(self, *answers, say=SAY, think=0.4, script=lambda me: None):
        w = World()
        screen = FakeBackend(W, H, elements=[])
        screen._pixels, real = w.pixels(), screen.execute
        screen.grab = w.pixels
        cap = screen.capture

        def capture():
            screen._pixels = w.pixels()
            return cap()

        def execute(cmd, mode):
            if cmd.verb == "click":
                w.press(cmd.x, cmd.y)
            return real(cmd, mode)
        screen.capture, screen.execute = capture, execute
        plan = FakePlanner(list(answers))
        ask = plan.stream

        def stream(req):
            got = ask(req)

            def slow():
                time.sleep(think)
                yield from got
            return mock.MagicMock(__iter__=lambda _: slow(), timing=got.timing, coordinate_space="norm1000", image_size=None, planner_name="")
        plan.stream = stream
        run = DesktopRunner(screen, planner=plan, mode="drive", input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda *_: True)
        run.aimer.reader, run.keeps_watching, run.hang_up, run.asides = w, True, lambda: None, []
        self.w, self.run_, self.plan = w, run, plan
        t = threading.Thread(target=script, args=(self,), daemon=True)
        t.start()
        with mock.patch.object(longjob, "WATCH_MOST_S", 1.5), mock.patch.object(longjob, "WATCH_S", 0.4):
            rep = run.run(say)
        t.join(5)
        return rep

    def wait(self, ok, most=3.0):
        end = time.time() + most
        while time.time() < end and not ok():
            time.sleep(0.02)
        return ok()

    def test_pressed_while_the_model_is_still_thinking(self):
        """真实出过的错：弹窗只停四秒，模型还在答上一问，等它看到新的已经没了。"""
        gone = []

        def script(me):
            time.sleep(0.4)
            for who in ("王芳", "陈晨", "赵一"):
                me.w.add(who)
                gone.append(me.wait(lambda: not me.w.pops, 2.5))
            me.w.status = "会议名单已经锁定"
        rep = self.play(*["wait 1\n"] * 2, *['done "名单锁定了。"\n'] * 6, think=2.0, script=script)
        self.assertEqual((gone, rep.done), ([True] * 3, "名单锁定了。"))
        self.assertEqual([b for _, b in self.w.clicks], ["允许"] * 3)
        self.assertEqual(sum(r.command.source == "rule" and r.status == "executed" for r in rep.results), 3)

    def test_the_model_is_told_what_was_done_and_not_asked_each_time(self):
        def script(me):
            me.wait(lambda: len(me.plan.requests) >= 1)
            time.sleep(0.6)
            for who in ("王芳", "陈晨", "赵一", "孙悦"):
                me.w.add(who)
                me.wait(lambda: not me.w.pops)
            me.w.status = "会议名单已经锁定"
        rep = self.play("wait 1\n", *['done "名单锁定了。"\n'] * 6, think=0.1, script=script)
        self.assertEqual(rep.done, "名单锁定了。")
        self.assertLessEqual(len(self.plan.requests), 5)
        self.assertTrue(any("已经点了 4 个" in h for h in self.plan.requests[-1].history))

    def test_a_change_of_mind_stops_it_at_once(self):
        def script(me):
            time.sleep(0.5)
            me.w.add("王芳")
            me.wait(lambda: not me.w.pops)
            me.run_.asides.append(NS(text="后面的只放陈晨", kind="", done=False))
            me.w.add("李雷")
            time.sleep(1.5)
            me.left = len(me.w.pops)
            me.w.pops.clear()
            me.w.status = "会议名单已经锁定"
        self.play(*["wait 1\n"] * 3, *['done "名单锁定了。"\n'] * 8, think=0.2, script=script)
        self.assertEqual((self.left, self.w.clicks), (1, [("王芳申请加入会议", "允许")]))

    def test_a_long_meeting_is_guarded_to_the_end(self):
        """能在本机认的守到散会；每个都得问模型的，还是老时限。"""
        from types import SimpleNamespace as NS
        from desktop.runner import _Ctx
        most = lambda **k: _Ctx.most_s.fget(NS(sentry=NS(**k) if k else None))      # noqa: E731
        self.assertEqual(longjob.GUARD_S, most(waits=True, ready=True))
        self.assertEqual([longjob.MOST_S] * 3, [most(waits=True, ready=False), most(waits=False, ready=True), most()])

    def test_minutes_without_a_popup_do_not_end_it(self):
        def script(me):
            time.sleep(2.5)
            me.w.add("王芳")
            me.wait(lambda: not me.w.pops)
            me.w.status = "会议名单已经锁定"
        with mock.patch.object(longjob, "IDLE_S", 0.3):
            rep = self.play(*["wait 1\n"] * 4, *['done "名单锁定了。"\n'] * 6, think=0.1, script=script)
        self.assertEqual((rep.done, len(self.w.clicks)), ("名单锁定了。", 1))

    def test_stop_means_stop(self):
        def script(me):
            time.sleep(0.5)
            me.w.add("王芳")
            me.wait(lambda: not me.w.pops)
            me.run_.cancel.set()
            me.w.add("李雷")
        rep = self.play(*["wait 1\n"] * 9, think=0.2, script=script)
        time.sleep(0.4)
        self.assertTrue(rep.stopped)
        self.assertEqual(self.w.clicks, [("王芳申请加入会议", "允许")])


if __name__ == "__main__":
    unittest.main()
