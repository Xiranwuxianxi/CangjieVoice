"""手眼（desktop/hand.py）：模型想的工夫、手在路上的工夫画面变了，本机自己认回来；认不准就不动手。全在假屏幕上。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import hand_world as hw  # noqa: E402
from desktop import hand  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

STAY, FIND, LEAVE = ("没变",), ("滚动", "滚整行", "横幅", "窗口挪了", "换了次序"), ("删了这行", "弹窗", "变暗弹窗", "换了页", "分不清")


def runner(world, answer, think=0.15, **kw):
    p = FakePlanner(answer)
    old = p.stream

    def stream(req):
        got = old(req)
        time.sleep(think)
        return got
    p.stream = stream
    r = DesktopRunner(world, planner=p, mode="drive", instant=False, input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda *_: True, cursor=False, **kw)
    r.keeps_watching = True
    return r


class MarkTests(unittest.TestCase):
    def where(self, seed, kind):
        w, goal, change = hw.scene(seed, kind)
        old, (x, y) = w.paint(0), map(round, w.middle(goal))
        change()
        later = w.now() + 9
        return hand.Mark(old, x, y).look(w.paint(later)), w.middle(goal, later)

    def test_finds_the_same_thing_where_it_went(self):
        for kind in STAY + FIND:
            for seed in range(8):
                got, at = self.where(seed, kind)
                with self.subTest(kind=kind, seed=seed):
                    self.assertEqual(got.how, "same" if kind in STAY else "moved")
                    self.assertLessEqual(max(abs(got.x - at[0]), abs(got.y - at[1])), 2)

    def test_does_not_guess(self):
        for kind in LEAVE:
            for seed in range(8):
                with self.subTest(kind=kind, seed=seed):
                    self.assertFalse(self.where(seed, kind)[0].ok)

    def test_a_playing_video_beside_it_is_not_a_new_page(self):
        w = hw.World(3)
        film = lambda n: w.rng.integers(0, 255, (18, 48, 3), np.uint8).repeat(20, 0).repeat(20, 1)      # noqa: E731
        video = w.add("视频", film(0), 300, 200)
        like = w.add("点赞", hw.box(84, 34, (50, 110, 220), hw.words(w.rng, 2)), 700, 580)
        old, (x, y) = w.paint(0), map(round, w.middle(like))
        video.pic = film(1)
        one = w.paint(0)
        video.pic = film(2)
        self.assertEqual(hand.Mark(old, x, y).look(w.paint(0), before=one).how, "same")

    def test_next_button_on_the_next_page_is_not_pressed_again(self):
        w = hw.World(5)
        text = [w.add(f"字{i}", hw.words(w.rng, 20), 300, 400 + i * 40) for i in range(8)]
        go = w.add("下一步", hw.box(120, 40, (50, 110, 220), hw.words(w.rng, 3)), 900, 760)
        old, (x, y) = w.paint(0), map(round, w.middle(go))
        for s in text:
            s.pic = hw.words(w.rng, 20)
        self.assertEqual(hand.Mark(old, x, y).look(w.paint(0), turns=True).how, "page")


class ClickTests(unittest.TestCase):
    def click(self, seed, kind):
        w, goal, change = hw.scene(seed, kind)
        asked = []

        def answer(req):
            asked.append(1)
            at = w.middle(goal)
            if w.log or at is None or w.under(*at) is not goal:
                return 'done "好了。"\n'
            if len(asked) == 1:
                w.later(0.08, change)
            return f"click {hw.norm(at)}\n"
        rep = runner(w, answer).run("点一下那个按钮")
        return w, goal, len(asked), rep

    def test_clicks_where_it_went_without_asking_again(self):
        for kind in FIND:
            w, goal, asked, rep = self.click(4, kind)
            with self.subTest(kind=kind):
                self.assertEqual([x.hit for x in w.log], [goal.name])
                self.assertEqual(asked, 2)      # 点一次、收工一次
                self.assertTrue(rep.extra.get("chased"))

    def test_never_clicks_the_wrong_one(self):
        for kind in LEAVE[:-1]:
            w, _, _, rep = self.click(6, kind)
            with self.subTest(kind=kind):
                self.assertEqual(w.log, [])
                self.assertIn("画面变了，重新看一眼再点", [x.detail for x in rep.results])

    def test_the_judge_still_sees_what_the_model_saw(self):
        """挪了位置再点，付款、发送那几道核对照样先过。"""
        w, goal, change = hw.scene(4, "滚动")
        r = runner(w, lambda req: f'click {hw.norm(w.middle(goal))} "确认付款"\n' if not w.later(0.05, change) else "")
        r.hold_s = 0.2
        r.planner.ask = lambda *a, **k: "不行：他没说要付款"
        rep = r.run("看看这个列表")
        self.assertEqual(w.log, [])
        self.assertTrue(rep.extra.get("held"))


if __name__ == "__main__":
    unittest.main()
