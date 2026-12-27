"""会动的目标（desktop/chase.py）：模型只说追哪个、怎么做，手在本机跟着画面走。全在假屏幕上，按真的钟跑。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import hand_world as hw  # noqa: E402
from desktop import chase, longjob  # noqa: E402
from desktop.deepseek import SYSTEM_PROMPT, DeepSeekConfig, DeepSeekFlashPlanner, PlanRequest, build_messages  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ScreenFrame  # noqa: E402
from test_hand import runner  # noqa: E402


def one(line):
    p = LineParser(hw.W, hw.H, "norm1000")
    got = p.feed(line + "\n")
    return (list(got) or [None])[0], p.errors


class WordsTests(unittest.TestCase):
    def test_reads_the_short_commands(self):
        for line, moving, verb, secs in (('chase 500 500 "气球"', "chase", "click", 4), ('cover 500 500 "气球" 6', "cover", "move", 6), ('avoid 500 500 "刺" 90', "avoid", "move", 20),
                                         ("align 100 200 300 400 5", "align", "drag", 5), ('align 100 200 300 400 "滑块" "小球" 5秒', "align", "drag", 5)):
            c, errors = one(line)
            with self.subTest(line=line):
                self.assertEqual((c.moving, c.verb, c.seconds, errors), (moving, verb, secs, []))
                self.assertTrue(c.is_write)      # 核对、让路、喊停，跟平常的点和拖一样都要过
        self.assertEqual(one("click 500 500")[0].moving, "")
        self.assertIsNone(one("chase 500")[0])

    def test_only_told_when_he_talks_about_something_moving(self):
        f = ScreenFrame(1000, 600, pixels=np.zeros((60, 100, 3), np.uint8))
        text = lambda task: build_messages(PlanRequest(task, f))[1]["content"][0]["text"]      # noqa: E731
        self.assertNotIn("chase", SYSTEM_PROMPT)      # 平常的话一个字都不多
        for said in ("打开第三个视频", "把标题左对齐", "追剧用哪个软件", "打开飞书"):
            self.assertNotIn(longjob.MOVING, text(said))
        for said in ("点一下那个会动的气球", "把鼠标一直罩在小球上", "躲开那些刺", "接住掉下来的苹果"):
            self.assertIn(longjob.MOVING, text(said))


class ChaseTests(unittest.TestCase):
    def click(self, seed, kind, speed=300, **kw):
        w, goal = hw.moving_scene(seed, kind, speed)
        asked = []

        def answer(req):
            asked.append(1)
            return 'done "点了。"\n' if w.log or len(asked) > 4 else f'chase {hw.norm(w.middle(goal, w.seen_at))} "球" 3\n'
        r = runner(w, answer, think=0.3, **kw)
        return w, goal, r, asked

    def test_clicks_it_while_it_runs(self):
        for kind in ("直着走", "绕圈", "忽快忽慢", "忽然掉头"):
            w, goal, r, asked = self.click(3, kind)
            r.run("点一下那个会动的球")
            with self.subTest(kind=kind):
                self.assertEqual([x.hit for x in w.log], [goal.name])
                self.assertLessEqual(len(asked), 3)      # 机器忙得估不准时，不点、多看一眼再来，是对的

    def test_still_hits_when_the_screen_refreshes_slowly(self):
        for seed, speed in ((1, 250), (2, 400), (3, 400)):
            w, goal = hw.moving_scene(seed, "碰边弹回", speed)
            w.refresh_s, w.grab_s = 0.04, 0.016      # 一秒只刷新二十五次：好几眼看到的是同一张
            r = runner(w, lambda req: 'done "点了。"\n' if w.log else f'chase {hw.norm(w.middle(goal, w.seen_at))} "球" 3\n', think=0.3)
            r.run("点一下那个会动的球")
            with self.subTest(seed=seed):
                self.assertEqual([x.hit for x in w.log], [goal.name])

    def test_tells_the_same_looking_ones_apart(self):
        for seed in (1, 4):
            w, goal, r, asked = self.click(seed, "一样的几个交错")
            r.run("点一下那个会动的球")
            with self.subTest(seed=seed):
                self.assertEqual([x.hit for x in w.log], [goal.name])
        self.assertIsNone(r.reel)      # 做完就不再留画面

    def test_asks_once_where_it_went(self):
        w, goal = hw.moving_scene(3, "直着走", 200)
        away = goal.move
        goal.move = lambda t: None if t < 1.9 else away(t)
        seen = w.paint(0)
        x, y = away(0)
        goal.move, hid = away, goal.move
        seen = w.paint(0)
        goal.move = hid
        q, asked, hits = chase.Quarry(w.glimpse, seen, int(x) + 28, int(y) + 28), [], []

        def again():
            asked.append(1)
            while w.now() < 2.0:
                time.sleep(0.01)
            px, at = w.grab(), w.now()
            return chase.Quarry(w.glimpse, px, *map(int, w.middle(goal, at)))
        self.assertEqual(chase.strike(q, lambda a, b: hits.append((a, b, w.now())), lambda: "", 3.0, again=again), "")
        self.assertEqual(len(asked), 1)
        self.assertLess(max(abs(hits[0][i] - w.middle(goal, hits[0][2] + chase.LEAD_S)[i]) for i in (0, 1)), 20)

    def test_does_not_click_what_it_cannot_predict(self):
        w, goal, r, _ = self.click(2, "直着走")
        rng = np.random.default_rng(0)
        spots = rng.uniform((200, 150), (1600, 900), (400, 2))
        goal.move = lambda t: tuple(spots[int(t / 0.09) % 400])      # 一秒跳十来回，跳到哪没个准
        rep = r.run("点一下那个会动的球")
        self.assertEqual(w.log, [])
        self.assertTrue(any("没有点" in x.detail or "没了" in x.detail for x in rep.results))

    def test_the_judge_is_not_skipped(self):
        w, goal, r, _ = self.click(3, "直着走")
        r.planner.responses = lambda req: f'chase {hw.norm(w.middle(goal, w.seen_at))} "确认付款"\n'
        r.hold_s = 0.1
        r.planner.ask = lambda *a, **k: "不行：他没说要付款"
        rep = r.run("看看这个")
        self.assertEqual(w.log, [])
        self.assertTrue(rep.extra.get("held"))


class BesideTests(unittest.TestCase):
    """在后台跟着的：罩住、躲开、对齐。"""

    def cover(self, meanwhile=None, secs=2, then='done "好了。"\n', speed=300):
        w, goal = hw.moving_scene(5, "碰边弹回", speed)
        asked = []

        def answer(req):
            asked.append(w.now())
            return f'cover {hw.norm(w.middle(goal, w.seen_at))} "球" {secs}\n' if len(asked) == 1 else then
        r = runner(w, answer, think=0.2)
        if meanwhile:
            meanwhile(w, r)
        t = time.monotonic()
        rep = r.run("把鼠标罩在那个会动的球上")
        return w, goal, rep, time.monotonic() - t, asked

    def test_says_so_when_its_own_mouse_cannot_hover(self):
        """Mac 上自己的鼠标只移动不按，网页收不到：老实说做不了，不能闷着跟四秒再说好了。"""
        def apart(w, r):
            w.own_hover, w.covered = False, lambda x, y: False
            r.apart = True
        w, goal, rep, took, _ = self.cover(meanwhile=apart, secs=3)
        self.assertFalse(rep.extra.get("errands"))
        self.assertIn("只能点和拖", "".join(x.detail for x in rep.results))

    def test_stays_on_top_of_it(self):
        w, goal, rep, _, _ = self.cover()
        off = [max(abs(x - w.middle(goal, t)[0]), abs(y - w.middle(goal, t)[1])) for t, x, y in w.paths[8:]]
        self.assertGreater(len(off), 30)
        self.assertLess(np.median(off), 14)      # 它自己 56 点大，半边是 28
        self.assertEqual(rep.extra["errands"][0]["why"], "")

    def test_a_new_order_stops_the_old_one_at_once(self):
        with unittest.mock.patch.object(chase, "CHECK_S", 0.5):
            w, _, rep, took, asked = self.cover(secs=15, then='click 100 100 "别处"\ndone "好了。"\n')
        self.assertLess(took, 6)
        self.assertLess(max(t for t, *_ in w.paths), w.log[0].t)      # 点下去以后手再没被拽回去过

    def test_stops_when_he_says_so_or_takes_the_mouse(self):
        def shout(w, r):
            threading.Timer(1.2, r.cancel.set).start()

        def esc(w, r):
            threading.Timer(1.2, lambda: setattr(w, "stop", True)).start()

        def grab(w, r):
            threading.Timer(1.2, lambda: setattr(w, "his", (60, 60))).start()
        for how in (shout, esc, grab):
            w, _, rep, took, _ = self.cover(how, secs=10)
            with self.subTest(how=how.__name__):
                self.assertLess(took, 3.0)
                self.assertLess(w.paths[-1][0], 1.7)

    def test_keeps_away_from_all_of_them(self):
        w, goal = hw.moving_scene(7, "一样的几个交错", 260)
        w.pointer = (960, 540)
        seen = w.paint(0)
        q = chase.Quarry(w.glimpse, seen, *map(int, w.middle(goal, 0)), crowd=True)
        balls, near, stop = [s for s in w.items if s.name.startswith("球")], [], threading.Event()

        def referee():
            while not stop.is_set():
                t = w.now()
                near.append(min(max(abs(w.middle(b, t)[0] - w.pointer[0]), abs(w.middle(b, t)[1] - w.pointer[1])) for b in balls))
                time.sleep(0.01)
        threading.Thread(target=referee, daemon=True).start()
        chase.dodge(q, w.pointer, (40, 40, hw.W - 40, hw.H - 40), w._to, lambda: "", 3.0)
        stop.set()
        self.assertGreater(min(near[20:]), 28)      # 一次都没被碰着

    def align(self, slow=1.0, gone=False):
        """下面的接盘只能横着走，上面一个东西来回晃。"""
        w = hw.World(11)
        goal = w.add("果子", hw.box(60, 60, (200, 60, 60), hw.words(w.rng, 2)), 0, 0, at=lambda t: None if gone and t > 1.6 else (900 + 420 * np.sin(1.1 * t), 300))
        tray = w.add("接盘", hw.box(160, 50, (60, 90, 200), hw.words(w.rng, 4)), 880, 860)
        place = w.place

        def rail(s, t):      # 按住以后跟着手走，但只能横着，还可能走得比手慢
            if s is tray and w.held and w.held[0] is tray:
                return tray.x + slow * (w.pointer[0] - w.grip), tray.y
            return place(s, t)
        w.place = rail
        press, lift, w.miss = w._press, w._lift, []

        def pressed(x, y):
            w.grip = x
            return press(x, y)

        def lifted():
            w.miss.append(abs(w.middle(tray)[0] - w.middle(goal)[0]) if w.middle(goal) else None)
            w.end = w.pointer
            return lift()
        w._press, w._lift = pressed, lifted
        asked = []

        def answer(req):
            asked.append(1)
            return f'align {hw.norm(w.middle(tray))} {hw.norm(w.middle(goal, w.seen_at))} 3\n' if len(asked) == 1 else 'done "好了。"\n'
        rep = runner(w, answer, think=0.2).run("拖着接盘去接住那个会动的果子")
        return w, tray, rep

    def test_holds_one_thing_under_another(self):
        for slow in (1.0, 0.6):
            w, _, rep = self.align(slow)
            with self.subTest(slow=slow):
                self.assertEqual(rep.extra["errands"][0]["why"], "")
                self.assertLess(w.miss[0], 60)

    def test_the_hand_never_leaves_the_screen(self):
        w, _, rep = self.align(0.4)      # 走得比手慢一半多：照比例算，手得伸到屏幕外面去
        self.assertEqual(rep.extra["errands"][0]["why"], "")
        self.assertTrue(all(0 < x < hw.W - 1 and 0 < y < hw.H - 1 for _, x, y in w.paths))

    def test_lets_go_where_it_was_when_the_other_one_is_gone(self):
        w, tray, rep = self.align(gone=True)
        self.assertEqual(rep.extra["errands"][0]["why"], "lost")
        self.assertLess(abs(w.end[0] - 960), 6)


class WhereTests(unittest.TestCase):
    def test_asks_shortly_with_the_whole_screen_and_two_numbers(self):
        for said, want in (("512 730", (0.512, 0.73)), ("无", None), ("大概在右下角那个位置", None)):
            p = DeepSeekFlashPlanner(DeepSeekConfig(api_key="test", vision=True))
            sent = []
            p._run = lambda payload, timing: sent.append(payload) or iter([(0, said)])
            self.assertEqual(p.where(np.zeros((1080, 1920, 3), np.uint8), "播放键"), want)
            self.assertLess(len(sent[0]["messages"][0]["content"][1]["text"]), 80)
            self.assertEqual(len(sent[0]["messages"]), 1)


if __name__ == "__main__":
    unittest.main()
