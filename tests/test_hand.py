"""手眼（desktop/hand.py）：模型想的工夫、手在路上的工夫画面变了，本机自己认回来；认不准就不动手。全在假屏幕上。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import hand_world as hw  # noqa: E402
from desktop import hand  # noqa: E402
from desktop.cursor import CursorConfig, VirtualCursor, _OverlayBase  # noqa: E402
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

    def test_follows_it_while_the_cursor_is_on_its_way(self):
        """说出来的时候还没动，光标滑过去的路上才挪：改道跟过去，不停在半路点空处。"""
        for kind, hit in (("滚动", True), ("横幅", True), ("弹窗", False), ("换了页", False)):
            w, goal, change = hw.scene(4, kind)
            asked = []

            def answer(req):
                asked.append(1)
                at = w.middle(goal)
                if w.log or at is None or w.under(*at) is not goal:
                    return 'done "好了。"\n'
                w.later(0.15 + 0.06, change)
                return f"click {hw.norm(at)}\n"
            r = runner(w, answer)
            r.cursor = VirtualCursor(CursorConfig(), overlay=_OverlayBase())
            r.run("点一下那个按钮")
            with self.subTest(kind=kind):
                self.assertEqual([x.hit for x in w.log], [goal.name] if hit else [])


class DragTests(unittest.TestCase):
    def drag(self, seed, kind, after=0.18):
        w, f, home, change = hw.drag_scene(seed, kind)
        press, at = w._press, w.middle(home)

        def grabbed(x, y):
            w.later(after, change)
            return press(x, y)
        w._press = grabbed
        r = runner(w, lambda req: 'done "放好了。"\n' if w.log else f"drag {hw.norm(w.middle(f))} {hw.norm(at)}\n")
        return w, f, home, at, r.run("把这个文件放进那个文件夹")

    def test_changes_course_when_the_folder_moves(self):
        for kind in ("半路滚动", "半路横幅", "半路连着滚"):
            for seed in (1, 2):
                w, f, home, _, _ = self.drag(seed, kind)
                with self.subTest(kind=kind, seed=seed):
                    self.assertEqual([(d.hit, d.onto) for d in w.log], [(f.name, home.name)])

    def test_puts_it_back_when_a_window_pops_up(self):
        for after in (0.1, 0.3):
            w, f, _, _, rep = self.drag(2, "半路弹窗", after)
            with self.subTest(after=after):
                self.assertEqual(w.log[0].onto, "")
                self.assertLess(max(abs(f.x - 360), abs(f.y - 600)), 12)
                self.assertIn("半路上要放的地方没了，退回原处松手", [x.detail for x in rep.results])

    def test_puts_it_back_when_he_says_stop(self):
        w, f, home, change = hw.drag_scene(2, "没变")
        press = w._press

        def grabbed(x, y):
            threading.Timer(0.2, lambda: setattr(w, "stop", True)).start()
            return press(x, y)
        w._press = grabbed
        rep = runner(w, lambda req: f"drag {hw.norm(w.middle(f))} {hw.norm(w.middle(home))}\n").run("把这个文件放进那个文件夹")
        self.assertEqual([d.onto for d in w.log], [""])
        self.assertLess(max(abs(f.x - 360), abs(f.y - 600)), 12)
        self.assertTrue(rep.stopped)

    def test_a_row_making_room_is_not_chased(self):
        w, _, _, at, _ = self.drag(2, "自己让开")
        self.assertLess(max(abs(w.log[0].x - at[0]), abs(w.log[0].y - at[1])), 4)


class StaleTests(unittest.TestCase):
    """一轮里写了好几条，都是照模型看的那张画面写的：前一条做完画面变了，后面的对得上才做。"""

    def two(self, after_first, seed=4):
        w = hw.World(seed)
        btn = hw.listing(w)
        drive, asked = w._drive, []

        def driven(cmd):
            out = drive(cmd)
            if len(w.log) == 1:
                after_first(w)
            return out
        w._drive = driven

        def answer(req):
            asked.append(1)
            return f"click {hw.norm(w.middle(btn[2]))}\nclick {hw.norm(w.middle(btn[6]))}\n" if len(asked) == 1 else 'done "好了。"\n'
        return w, runner(w, answer).run("把这两行都勾上")

    def test_the_next_one_moved_because_of_the_first(self):
        def unfold(w):      # 点开第三行，下面的全被挤下去
            for s in w.items:
                if s.pane == "page" and s.y > 140 + 3 * 64 - 10:
                    s.y += 90
        self.assertEqual([x.hit for x in self.two(unfold)[0].log], ["按钮2", "按钮6"])

    def test_the_next_one_is_dropped_on_a_new_page(self):
        def page(w):
            w.items.clear()
            hw.listing(w)
            for s in w.items:
                s.name = "新" + s.name
        w, rep = self.two(page)
        self.assertEqual([x.hit for x in w.log], ["按钮2"])
        self.assertIn("画面变了，重新看一眼再点", [x.detail for x in rep.results])

    def test_a_row_lit_up_by_choosing_it_is_still_that_row(self):
        w = hw.World(4)
        btn = hw.listing(w)
        old, (x, y) = w.paint(0), map(round, w.middle(btn[3]))
        at = btn[3].y
        w.items.insert(0, hw.Sprite("选中", hw.box(1280, 60, (190, 215, 250)), 320, at - 14))
        for s in w.items[1:]:      # 字印在蓝底上
            if s.name in ("行3", "日期3"):
                s.pic = np.where(s.pic > 200, np.uint8((190, 215, 250)), s.pic)
        self.assertEqual(hand.Mark(old, x, y).look(w.paint(0)).how, "same")

    def test_does_not_type_into_whatever_jumped_in_front(self):
        w = hw.World(4)
        hw.listing(w)
        asked, typed, drive = [], [], w._drive
        w._drive = lambda cmd: typed.append(cmd.text) if cmd.verb == "type" else drive(cmd)

        def answer(req):
            asked.append(1)
            if len(asked) == 1:
                since = w.now() + 0.02
                w.foreground_info = lambda: ("来电话了", "chat.exe") if w.now() > since else ("列表 - 浏览器", "edge.exe")
            return 'type "今天开会"\n' if len(asked) == 1 else 'done "好了。"\n'
        r = runner(w, answer)
        r.run("在这儿写上今天开会")
        self.assertEqual(typed, [])


if __name__ == "__main__":
    unittest.main()
