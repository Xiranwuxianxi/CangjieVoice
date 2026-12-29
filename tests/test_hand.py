"""手眼（desktop/hand.py）：模型想的工夫、手在路上的工夫画面变了，本机自己认回来；认不准就不动手。全在假屏幕上。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import hand_world as hw  # noqa: E402
from desktop import hand  # noqa: E402
from desktop.cursor import CursorConfig, VirtualCursor, _OverlayBase  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.runner import DesktopRunner, _Ctx  # noqa: E402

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

    def test_something_still_beside_it_does_not_hide_that_the_rows_moved(self):
        """真出过的错：一个小窗压在名字和按钮中间，页面滚了差不多一行，每行的按钮都一样，只看近处就点到了隔壁那一行。"""
        for seed in range(6):
            for step in (-69, -64, -59, 59, 64, 69, 131):
                w = hw.World(seed)
                goal = hw.listing(w)[5]
                hw.popup(w, 1160, 260, 260, 420)
                old, (x, y) = w.paint(0), map(round, w.middle(goal))
                w.slide("page", 0, step)
                later = w.now() + 9
                at, m = w.middle(goal, later), hand.Mark(old, x, y)
                with self.subTest(seed=seed, step=step):
                    got = m.look(w.paint(later))
                    self.assertEqual("moved", got.how)
                    self.assertLessEqual(max(abs(got.x - at[0]), abs(got.y - at[1])), 2)

    def test_a_window_right_beside_the_button_never_outvotes_the_names(self):
        """云端 Mac 上真出过的错：名字在老远、小窗紧挨着按钮，按远近算分听了小窗的。滚多远都不许点到别行，滚出屏幕也一样。"""
        for seed in range(3):
            for step in (-520, -460, -395, -330, -262, -133, -70, -66, -61, 61, 66, 70, 133):
                w = hw.World(seed)
                goal = hw.listing(w)[5]
                hw.popup(w, 1160, 260, 260, 620)
                for i in range(20):
                    w.add(f"小窗字{i}", hw.words(w.rng, 10, paper=252), 1180, 330 + i * 24, "top", solid=False)
                old, (x, y) = w.paint(0), map(round, w.middle(goal))
                w.slide("page", 0, step)
                later = w.now() + 9
                at, got = w.middle(goal, later), hand.Mark(old, x, y).look(w.paint(later))
                with self.subTest(seed=seed, step=step):
                    self.assertTrue(not got.ok or max(abs(got.x - at[0]), abs(got.y - at[1])) <= 2, got)

    def test_a_clock_ticking_on_every_row_is_not_a_scroll(self):
        """每一行都有个一直在跳的倒计时：名字没动，就还是那一行。"""
        w = hw.World(3)
        goal = hw.listing(w)[5]
        clocks = [w.add(f"倒计时{i}", hw.words(w.rng, 3), 900, 150 + i * 64, solid=False) for i in range(13)]
        old, (x, y) = w.paint(0), map(round, w.middle(goal))
        for c in clocks:
            c.pic = hw.words(w.rng, 3)
        self.assertEqual("same", hand.Mark(old, x, y).look(w.paint(1)).how)

    def test_its_row_is_gone_but_another_button_is_right_there(self):
        """名字那几个字挪走了，跟它一排的按钮却看不见了（被小窗盖住）：这儿剩下的是别行的，不点。"""
        w = hw.World(2)
        goal = hw.listing(w)[5]
        old, (x, y) = w.paint(0), map(round, w.middle(goal))
        w.slide("page", 0, 128)
        w.add("小窗", hw.box(260, 90, (252, 252, 252), edge=(120, 120, 120)), 1380, y + 90, "top")
        self.assertFalse(hand.Mark(old, x, y).look(w.paint(w.now() + 9)).ok)

    def test_comments_rolling_beside_an_only_button_do_not_matter(self):
        w = hw.World(4)
        said = [w.add(f"评论{i}", hw.words(w.rng, 9), 300, 200 + i * 44) for i in range(14)]
        like = w.add("点赞", hw.box(84, 34, (50, 110, 220), hw.words(w.rng, 2)), 1300, 460)
        old, (x, y) = w.paint(0), map(round, w.middle(like))
        for t in said:
            t.y -= 88
        self.assertEqual("same", hand.Mark(old, x, y).look(w.paint(0)).how)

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


class ArriveTests(unittest.TestCase):
    """边看边走：手到的时候也看完了，不用站在那儿再等一眼；核对一样不少。"""

    def click(self, seed, kind, after=0.05, strip=0.05, full=0.075, held=0.0):
        if kind == "没变":
            w, change = hw.World(seed), None
            goal = hw.listing(w)[4 + seed % 3]
        else:
            w, goal, change = hw.scene(seed, kind)
        w.grab_s = full

        def cut(top, bottom):      # 截一条也要等的电脑
            end = time.perf_counter() + strip
            with w.lock:
                w._due(w.now())
                px = w.paint(w.now())[top:bottom]
            time.sleep(max(0.0, end - time.perf_counter()))
            return px
        w.strip = cut
        asked, came, hit = [], [], []

        def answer(req):
            asked.append(1)
            at = w.middle(goal)
            if w.log or at is None or w.under(*at) is not goal:
                return 'done "好了。"\n'
            if change:
                w.later(after, lambda: (setattr(self, "changed", time.monotonic()), change()))
            return f"click {hw.norm(at)}\n"
        self.changed = self.looked = float("inf")
        settle = hand.Lookout.settle

        def seen(out, *a):
            got, self.looked = settle(out, *a), out.at
            return got
        r = runner(w, answer)
        r.cursor = VirtualCursor(CursorConfig(), overlay=_OverlayBase())
        w.pointer = (300, 900)
        move, press, target = r.cursor.move_to, w._press, _Ctx._target
        r.cursor.move_to = lambda *a, **k: (move(*a, **k), came.append(time.perf_counter()))[0]
        w._press = lambda *a, **k: (hit.append(time.perf_counter()), press(*a, **k))[1]
        with mock.patch.object(_Ctx, "_target", lambda ctx, cmd: (time.sleep(held), target(ctx, cmd))[1]), mock.patch.object(hand.Lookout, "settle", seen):
            r.run("点一下那个按钮")
        return w, goal, hit[0] - came[0] if hit else None

    def test_already_looked_when_the_hand_gets_there(self):
        waits = sorted(self.click(s, "没变")[2] for s in range(7))
        self.assertLess(waits[2], 0.03)      # 截一条要 50 毫秒：到了才去截的话少不了这么久

    def test_the_watching_starts_before_the_cursor_ever_moved(self):
        """手还一步没动就开始看了：问画出来的光标在哪，不能出错。"""
        self.assertEqual((), VirtualCursor(CursorConfig(), overlay=_OverlayBase()).in_the_way())

    def test_changes_at_any_moment_are_still_noticed(self):
        for kind, hit in [(k, True) for k in ("滚动", "横幅")] + [(k, False) for k in LEAVE[:-1]]:
            for after in (0.05, 0.17, 0.22):
                w, goal, _ = self.click(4, kind, after)
                with self.subTest(kind=kind, after=after):
                    if self.looked >= self.changed or not w.log:      # 最后一眼截下来以后才变的，谁也看不见：不算
                        self.assertEqual([x.hit for x in w.log], [goal.name] if hit else [])

    def test_looks_again_after_a_long_check(self):
        """中间核对别的花了好一会儿：之前看的不算数。"""
        for kind, hit in (("滚动", True), ("弹窗", False)):
            w, goal, _ = self.click(4, kind, 0.4, held=0.6)
            with self.subTest(kind=kind):
                self.assertEqual([x.hit for x in w.log], [goal.name] if hit else [])

    def test_last_look_said_gone_and_the_next_is_slow(self):
        """最后一眼说它没了，下一眼要看好久：等它看完，绝不照之前认准的位置点下去。"""
        w = hw.World(3)
        x, y = (int(v) for v in w.middle(hw.listing(w)[5]))
        mark, seen = hand.Mark(w.paint(0), x, y), []

        def look(px, *a, **k):
            seen.append(1)
            if len(seen) > 2:
                time.sleep(1.3)
            return hand.Seen(x, y, "same" if len(seen) == 1 else "gone")
        mark.look = look

        class Eye:
            clock = staticmethod(time.monotonic)

            def raw(self, rows=None):
                return time.monotonic(), np.full((hw.H, hw.W, 3), len(seen), np.uint8), False
        with hand.Lookout(Eye(), mark) as out:
            while len(seen) < 3:
                time.sleep(0.005)
            self.assertIsNone(out.settle())

    def test_the_same_picture_is_not_recognised_twice(self):
        w = hw.World(3)
        goal = hw.listing(w)[5]
        x, y = (int(v) for v in w.middle(goal))
        mark, seen = hand.Mark(w.paint(0), x, y), []
        look = mark.look
        mark.look = lambda *a, **k: (seen.append(1), look(*a, **k))[1]
        px = [w.paint(0)]

        class Eye:
            clock = staticmethod(time.monotonic)

            def raw(self, rows=None):
                return time.monotonic(), px[0].copy(), False
        with hand.Lookout(Eye(), mark) as out:
            self.assertTrue(out.after(time.monotonic()))
            self.assertTrue(out.after(time.monotonic()))
            n = len(seen)
            self.assertTrue(out.after(time.monotonic()))
            self.assertEqual((n, len(seen)), (1, 1))
            px[0] = np.full_like(px[0], 128)      # 整屏变了：马上认
            self.assertTrue(out.after(time.monotonic()))
            self.assertTrue(out.after(time.monotonic()))
            self.assertGreater(len(seen), 1)
            self.assertTrue(out.missing)


class DragTests(unittest.TestCase):
    def drag(self, seed, kind, after=0.18, slow=0.0):
        """slow：截一次图、认一次各多花这么久。"""
        w, f, home, change = hw.drag_scene(seed, kind)
        press, at, look = w._press, w.middle(home), hand.Mark.look
        w.grab_s += slow

        def grabbed(x, y):
            w.later(after, change)
            return press(x, y)
        w._press = grabbed
        if slow:
            crawl = mock.patch.object(hand.Mark, "look", lambda *a, **k: (look(*a, **k), time.sleep(slow))[0])
            crawl.start()
            self.addCleanup(crawl.stop)
        r = runner(w, lambda req: 'done "放好了。"\n' if w.log else f"drag {hw.norm(w.middle(f))} {hw.norm(at)}\n")
        return w, f, home, at, r.run("把这个文件放进那个文件夹")

    def test_changes_course_when_the_folder_moves(self):
        for kind in ("半路滚动", "半路横幅", "半路连着滚"):
            for seed in (1, 2):
                w, f, home, _, rep = self.drag(seed, kind)
                with self.subTest(kind=kind, seed=seed, took=[r.detail for r in rep.results]):
                    self.assertEqual([(d.hit, d.onto) for d in w.log], [(f.name, home.name)])

    def test_a_slow_computer_still_puts_it_in_the_right_place(self):
        """看一眼要零点几秒的电脑：等它看完再松手，不当成没动、松在挪走以前的地方。"""
        for slow in (0.1, 0.2):
            for kind, home_too in (("半路滚动", True), ("半路横幅", True), ("半路弹窗", False)):
                w, f, home, _, rep = self.drag(2, kind, slow=slow)
                with self.subTest(slow=slow, kind=kind):
                    self.assertEqual([d.onto for d in w.log], [home.name if home_too else ""])
                    if not home_too:
                        self.assertLess(max(abs(f.x - 360), abs(f.y - 600)), 12)

    def test_blind_on_arrival_goes_back(self):
        """到了以后一眼也看不成（截图坏了、卡死了）：退回去，不凭印象松手。"""
        w, f, home, _ = hw.drag_scene(2, "没变")
        mark, steer = hand.Mark(w.paint(0), *(int(v) for v in w.middle(home))), None
        shots = []

        class Eye:
            took, clock = 0.02, staticmethod(time.monotonic)

            def raw(self, rows=None):
                shots.append(1)
                if steer.hand == (900, 500):      # 到了以后就截不下来了
                    raise OSError("截不到")
                return time.monotonic(), w.paint(0), False
        steer, cmd = hand.Steer(Eye(), mark, (300, 500)), mock.Mock()
        gone = []
        for p in steer.along(cmd, [(500, 500), (900, 500)]):
            gone.append(p)
            time.sleep(0.05)
        self.assertEqual((steer.stopped, gone[-1], (cmd.x2, cmd.y2)), ("blind", (300, 500), (300, 500)))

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


class NarrowTests(unittest.TestCase):
    """只截它那一条（Mac 上快一半）：看着没动才算数，不对劲就整屏再看。"""

    def go(self, move, strip=True):
        w = hw.World(1)
        goal = hw.listing(w)[4]
        cuts = []
        if strip:
            w.strip = lambda a, b: cuts.append((a, b)) or w.grab()[a:b]
        x, y = w.middle(goal)

        def answer(req):
            if move:
                w.later(0.05, lambda: w.slide("page", 0, move))
            return f"click {hw.norm((x, y))}\n" if len(asked) == 0 and not asked.append(1) else 'done "好了。"\n'
        asked = []
        runner(w, answer).run("点一下那一行的处理")
        return w, goal, cuts

    def test_still_there(self):
        w, goal, cuts = self.go(0)
        self.assertEqual([goal.name], [e.hit for e in w.log])
        self.assertTrue(cuts)
        self.assertTrue(all(0 <= a < b and b - a < 0.6 * hw.H for a, b in cuts))

    def test_moved_far_out_of_it(self):
        for move in (59, -128, 320):
            w, goal, cuts = self.go(move)
            self.assertEqual([goal.name], [e.hit for e in w.log], move)
            self.assertTrue(cuts)

    def test_a_slow_screenshot_is_still_a_look(self):
        from desktop.watch import ScreenWatch
        t = [0.0]

        def slow():
            t[0] += 1.5
            return np.zeros((90, 160, 3), np.uint8)
        self.assertIsNotNone(ScreenWatch(slow, clock=lambda: t[0]).now())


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
