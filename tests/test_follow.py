"""盯住一个会动的东西（desktop/follow.py）：混在一堆一样的里换来换去也认得是哪个，停住了才点；报进度不算做完。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from desktop import longjob, runner  # noqa: E402
from desktop.backends.base import thin  # noqa: E402
from desktop.deepseek import _with_pictures  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.follow import Follower, Gaze, outline  # noqa: E402
from desktop.protocol import ElementTable  # noqa: E402
from test_longjob import Moving  # noqa: E402

W, H, CW, CH = 480, 300, 36, 50
YY, XX = np.mgrid[0:CH, 0:CW]
BACK = (90 + 70 * ((XX + YY) // 6 % 2)).astype(np.uint8)      # 牌背：斜条纹
BACK[:2] = BACK[-2:] = BACK[:, :2] = BACK[:, -2:] = 245
FACE = np.full((CH, CW), 235, np.uint8)
FACE[18:32, 11:25] = 60


class Table:
    """几张一样的牌：先翻开一张给人看，扣上，再两张两张地换位置。"""

    def __init__(self, n=4, swaps=((0, 1), (1, 3), (0, 2), (2, 1), (3, 0)), home=1, each=0.45, lift=0.6):
        self.slots = [(W * (0.1 + 0.8 * (i + 0.5) / n), H * 0.5) for i in range(n)]
        self.swaps, self.home, self.each, self.lift = swaps, home, each, lift
        self.begin, self.end = 1.4, 1.4 + len(swaps) * (each + 0.05)

    def at(self, t):
        here = list(range(len(self.slots)))      # 这个位置上是哪张牌
        moving = {}
        for i, (a, b) in enumerate(self.swaps):
            t0 = self.begin + i * (self.each + 0.05)
            if t >= t0 + self.each:
                here[a], here[b] = here[b], here[a]
            elif t >= t0:
                k = (t - t0) / self.each
                e = k * k * (3 - 2 * k)
                (ax, y), (bx, _) = self.slots[a], self.slots[b]
                up = np.sin(np.pi * e) * CH * self.lift
                moving = {here[a]: (ax + (bx - ax) * e, y - up), here[b]: (bx + (ax - bx) * e, y + up)}
        return {c: moving.get(c, self.slots[s]) for s, c in enumerate(here)}

    def frame(self, t):
        im = np.repeat(np.linspace(40, 60, H).astype(np.uint8)[:, None], W, axis=1)
        for c, (x, y) in self.at(t).items():
            left, top = round(x - CW / 2), round(y - CH / 2)
            im[top:top + CH, left:left + CW] = FACE if c == self.home and t < 0.6 else BACK
        return im

    def follow(self, start=0.0, fps=30):
        x, y = self.at(start)[self.home]
        f, t = Follower(self.frame(start), round(x), round(y), start), start
        while t < self.end + 0.8:
            t += 1 / fps
            f.feed(self.frame(t), t)
        return f


class Following(unittest.TestCase):
    def right(self, table, f):
        x, y = table.at(99)[table.home]
        self.assertFalse(f.lost)
        self.assertLess(abs(f.spot[0] - x) + abs(f.spot[1] - y), 8, f"跟到了 {f.spot}，应该在 {x, y}")

    def test_among_look_alikes(self):
        for table in (Table(), Table(3, ((0, 1), (1, 2), (0, 1), (0, 2)), 0), Table(5, ((4, 0), (1, 3), (2, 4), (0, 1), (3, 2)), 2, 0.4)):
            f = table.follow()      # 从翻开的那一刻起跟：牌扣上了，改跟扣上的这张
            self.right(table, f)
            self.assertFalse(f.moving)
            self.assertGreater(f.sure, 0.5)

    def test_already_face_down(self):
        table = Table(home=2)
        self.right(table, table.follow(start=0.8))

    def test_says_it_is_moving(self):
        table, t = Table(swaps=((1, 3),) * 3), 0.8
        x, y = table.at(t)[1]
        f, seen = Follower(table.frame(t), round(x), round(y), t), []
        while t < table.end - 0.1:
            t += 1 / 30
            f.feed(table.frame(t), t)
            seen.append((t, f.moving, f.travelled))
        self.assertTrue(all(m for t, m, _ in seen if t > table.begin + 0.2))
        self.assertTrue(seen[-1][2])
        self.assertFalse(any(go for t, _, go in seen if t < table.begin))

    def test_gone_is_lost(self):
        table = Table(1, (), 0)
        f = Follower(table.frame(1.0), W // 2, H // 2, 1.0)
        empty = np.full((H, W), 50, np.uint8)
        for i in range(25):
            f.feed(empty + np.uint8(i % 2) * 14, 1.1 + i / 30)
        self.assertTrue(f.lost)

    def test_the_whole_thing_not_a_piece(self):
        l, t, r, b = outline(Table().frame(1.0), *map(round, Table().slots[2]))
        self.assertLess(abs((r - l) - CW) + abs((b - t) - CH), 6)

    def test_small_picture(self):
        """一秒看三十来次：缩小要快，细条纹也不能花。"""
        big = np.zeros((900, 1440), np.uint8)
        big[300:600, 480:960] = 200
        small, k = thin(big, 480)
        self.assertEqual((k, small.shape, small[150, 240], small[10, 10]), (3, (300, 480), 200, 0))
        self.assertEqual(thin(big[:, :500], 480)[1], 1)

    def test_starts_from_what_the_model_saw(self):
        """模型想了一秒多才说是哪个，那时候早换过位置了：从它看到的那张起补着跟。"""
        table, t0 = Table(each=0.9), time.monotonic()      # 换得慢一点：一堆测试挤着跑时一秒看不了几张
        gaze = Gaze(lambda: (table.frame(time.monotonic() - t0 + 0.7), 3)).start()
        self.addCleanup(gaze.stop)
        time.sleep(1.5)
        x, y = table.at(0.8)[table.home]
        self.assertTrue(gaze.point(round(x) * 3, round(y) * 3, t0 + 0.1, "牌"))
        self.assertTrue(gaze.busy)
        end = time.monotonic() + 15
        while time.monotonic() < end and (time.monotonic() - t0 + 0.7 < table.end + 0.3 or gaze.busy):
            time.sleep(0.05)
        x, y = table.at(99)[table.home]
        gx, gy, sure, lost = gaze.where()
        self.assertFalse(lost)
        self.assertLess(abs(gx - x * 3) + abs(gy - y * 3), 30)
        self.assertFalse(gaze.point(gx + 12, gy, time.monotonic(), "牌"))      # 又指了一遍同一个：接着跟，不从头认
        self.assertTrue(gaze.started)

    def test_pointing_a_little_off(self):
        """真实出过的错：模型看小图指偏了，落在两张牌中间的空地上，程序就老老实实盯着空地。"""
        table = Table()
        first, (x, y) = table.frame(0.0), table.at(0.0)[table.home]
        for dx, dy in ((0, -40), (0, 42), (26, 38)):
            who = Follower(first, round(x + dx), round(y + dy), 0.0)
            self.assertLess(abs(who.home[0] - x) + abs(who.home[1] - y), 6, (dx, dy))
        flat = Gaze(lambda: (np.full((300, 480), 200, np.uint8), 2)).start()
        self.addCleanup(flat.stop)
        time.sleep(0.3)
        flat.point(300, 300, time.monotonic(), "牌")
        end = time.monotonic() + 3
        while time.monotonic() < end and not flat.missed:
            time.sleep(0.02)
        self.assertTrue(flat.missed)
        self.assertFalse(flat.on)

    @staticmethod
    def dim(cups, gem=None, mid=80, drop=70, cy=0.0):
        """深色台面：中间亮、四角暗；几只深色罐子有两道亮边。cups 是每只的中心，gem 是露在外面的亮珠子。"""
        v, u = np.mgrid[-1:1:H * 1j, -1:1:W * 1j]
        im = mid - drop * (u * u * 0.8 + (v - cy) ** 2)
        for x, y in cups:
            im[y - 17:y + 17, x - 14:x + 14] = mid * 0.45 + 18 * np.sin(np.linspace(0, np.pi, 28))
            im[y - 17:y - 14, x - 6:x + 6] = im[y + 9:y + 13, x - 14:x + 14] = 170
        if gem:
            yy, xx = np.mgrid[0:H, 0:W]
            im[(xx - gem[0]) ** 2 + (yy - gem[1]) ** 2 <= 49] = 235
        return np.clip(im, 0, 255).astype(np.uint8)

    def test_uneven_light_is_not_the_thing(self):
        """真实出过的错：台面中间亮四角暗，亮的那片也被圈了进去，框偏到两只中间，点了三回都点在空处。"""
        row = [(70, 170), (156, 170), (242, 170), (328, 170)]
        for light in ((60, 50, 0.0), (80, 70, 0.0), (100, 70, 0.4)):
            for x in (156, 328):
                l, t, r, b = outline(self.dim(row, None, *light), x, 170)
                self.assertLess(abs((l + r) / 2 - x) + abs((t + b) / 2 - 170), 8, (light, x, (l, t, r, b)))
                self.assertLess(r - l, 45)
            l, t, r, b = outline(self.dim([(70, 170), (285, 130)], (285, 179), *light), 285, 179)
            self.assertLess(abs((l + r) / 2 - 285) + abs((t + b) / 2 - 179), 8, (light, (l, t, r, b)))

    def test_one_still_moving_is_not_settled(self):
        """有一只还在走、只是变小了不太像，就别当成都停稳了重新点数。"""
        f = Follower(self.dim([(90, 170), (240, 170)]), 90, 170, 0.0)
        f._found, f._same = [(90, 170, 1.0), (240, 170, 0.95), (300, 160, 0.8)], 0
        for k in range(1, 6):
            f._settled([(90, 170, 1.0), (240, 170, 0.95), (300 + 9 * k, 160, 0.8)])
        self.assertEqual(f._same, 0)
        for _ in range(3):
            f._settled([(90, 170, 1.0), (240, 170, 0.95), (345, 160, 0.8)])
        self.assertGreaterEqual(f._same, 2)

    def test_no_screen_no_waiting(self):
        gaze = Gaze(mock.Mock(side_effect=OSError)).start()
        self.addCleanup(gaze.stop)
        end = time.monotonic() + 8
        while time.monotonic() < end and not gaze.dead:
            time.sleep(0.05)
        self.assertFalse(gaze.point(1, 1, 0.0))
        self.assertFalse(gaze.on)


class InTheJob(unittest.TestCase):
    def play(self, me, text):
        self.addCleanup(me.stop)
        return me.handle_turn(text, say_fn=lambda t, *_: me.said.append(t) or {})["reply"]

    def test_the_command(self):
        cmds = LineParser(1000, 800, "norm1000", ElementTable()).feed('follow 500 250 "红杯子"\nfollow off\n')
        self.assertEqual([(c.verb, c.text, c.label) for c in cmds], [("watch", "follow", "红杯子"), ("watch", "follow off", "")])
        self.assertEqual((cmds[0].x, cmds[0].y), (500, 200))
        self.assertFalse(cmds[0].is_write)

    def test_which_jobs_need_it(self):
        for s in ("看好星星在哪张牌下面，洗完牌点那张", "记住球在哪个杯子里，换完以后点它", "盯住红色小车，看它最后停在哪"):
            self.assertTrue(longjob.tracks(s), s)
        for s in ("帮我把这个软件装好", "帮我盯着这个会议，有人申请就点允许", "把这些图片按月份整理好", "帮我把这张报名表填完"):
            self.assertFalse(longjob.tracks(s), s)

    def test_can_point_at_an_earlier_picture(self):
        """亮出来的那一下常常只在前面某张小图里：图编上号，它说第几张，就从那一刻起跟。"""
        cmd = LineParser(1000, 800, "norm1000", ElementTable()).feed('follow 500 250 "星星" 图2\n')[0]
        self.assertEqual((cmd.text, cmd.label), ("follow 2", "星星"))
        me, asked = Moving(), []
        self.addCleanup(me.stop)
        run = me._desktop_runner
        run.gaze = SimpleNamespace(dead=False, point=lambda x, y, at, name: asked.append(at) or True)
        run.watch, run._looked_at = SimpleNamespace(film_at=[11.0, 12.0, 13.0]), 20.0
        ctx = SimpleNamespace(r=run, lasting=True, _add=lambda r: None)
        for text in ("follow 2", "follow", "follow 9"):
            cmd.text = text
            runner._Ctx._follow(ctx, cmd)
        run.watch = run.gaze = None
        self.assertEqual([round(a, 2) for a in asked], [12.0, 19.88, 19.88])

    def test_the_pictures_are_numbered_only_when_it_matters(self):
        pics = [np.full((30, 48, 3), 40 * i, np.uint8) for i in range(1, 6)]
        me = Moving('done "好了"\n', 'done "好了"\n')
        self.play(me, "把每一关都做完，一直到结束为止")
        req = me.planner.requests[0]
        req.long, req.clip = True, pics
        for tracking, n in ((True, 5), (False, 3)):
            req.tracking = tracking
            parts = _with_pictures(req, "说明", ("image/png", b"x"), False)
            self.assertEqual(len(parts), n + 2)
            self.assertEqual("图5" in parts[0]["text"], tracking)

    def test_asked_again_only_once_it_stops_and_told_where(self):
        states = []

        class Stub:
            name, dead, seen, busy_s, started, on, missed = "", False, 0, 0.0, False, False, False
            busy = property(lambda s: s.on and time.monotonic() < s.until)

            def point(self, x, y, at, name):
                self.name, self.on, self.started, self.until = name, True, True, time.monotonic() + 0.8
                states.append(("follow", x, y))
                return True

            def drop(self):
                states.append("drop")
                self.on = False

            def where(self):
                return (640, 200, 0.95, False) if self.on else None

            def size(self):
                return 80, 80

            def stop(self):
                states.append("stop")

        me = Moving('follow 300 250 "红杯子"\n', 'click 530 260 "红杯子"\n', 'done "找到了，全部结束。"\n', 'done "找到了，全部结束。"\n')      # 写偏了一点
        run, asked = me._desktop_runner, []
        me.screen.grab, run.keeps_watching = lambda: me.screen._pixels, True
        run._start_gaze = lambda: setattr(run, "gaze", run.gaze or Stub())
        with mock.patch.object(type(run), "_seen_between", lambda s, *a, **k: asked.append(time.monotonic()) or []):
            self.assertEqual(self.play(me, "盯住红杯子，换完位置以后点它，一直到全部结束为止"), "找到了，全部结束。")
        self.assertGreater(asked[1] - asked[0], 0.7)      # 还在动，不去问
        told = [h for h in me.planner.requests[1].history if h.startswith("[盯着的")]
        self.assertEqual(len(told), 1)
        self.assertIn("停住了，现在在 500 250", told[0])
        self.assertIn("drop", states)      # 点过了就不用再盯
        self.assertEqual([(c.x, c.y) for c in me.done if c.verb == "click"], [(640, 200)])      # 照程序跟到的位置点，不照模型写偏的
        self.assertEqual(states[-1], "stop")
        self.assertIsNone(run.gaze)

    def test_the_window_said_something_wakes_it(self):
        me = Moving()
        self.addCleanup(me.stop)
        run = me._desktop_runner
        run.ears = SimpleNamespace(fresh=lambda: True)
        ctx = SimpleNamespace(frame=SimpleNamespace(pixels=None), pace="off", idle=0, sentry=None)
        t = time.perf_counter()
        self.assertTrue(run._until_moves(ctx, 5.0))
        self.assertLess(time.perf_counter() - t, 1.0)

    def test_saying_it_again_is_just_waiting(self):
        """真机上出过的错：已经在听了还一轮一轮写 listen on，一秒问一次模型。没有新动静就等着，别再问。"""
        me, asked = Moving('listen on\n', *['listen on\n', 'watch fast\n'] * 2, 'done "全部结束了。"\n', 'done "全部结束了。"\n'), []
        run = me._desktop_runner
        run.ears.ask = lambda pid: {}
        run._until_moves = lambda ctx, most: asked.append(most) or False
        self.play(me, "玩「听声音点按钮」，照页面里说的点，一直到全部结束为止")
        self.assertGreaterEqual(len(asked), 4)

    def test_a_progress_report_is_not_the_end(self):
        """真实出过的错：说了句“第 5 回合开始”就收工了。"""
        for s in ("L3 第 5 回合开始。", "第 5 回合开始", "正在等下一关", "第三题进行中", "准备开始", "已点开始"):
            self.assertTrue(longjob.halfway(s), s)
        for s in ("五关都过了，成绩出来了。", "全部 6 轮结束了，找对 5 次", "装好了，可以用了。", "表填完了，已经提交", "第 5 轮做完了，全部完成", "文件都整理好了", "看到成绩了。", "电脑正在播放，都弄好了"):
            self.assertFalse(longjob.halfway(s), s)
        me = Moving('click 100 200 "第一关"\n', *['done "第 2 回合开始。"\n'] * 3, 'click 300 200 "第二关"\n', 'done "全部结束了。"\n', 'done "全部结束了。"\n')
        self.assertEqual(self.play(me, "把每一关都做完，一直到结束为止"), "全部结束了。")
        self.assertEqual([x for _, x in me.did()], ["第一关", "第二关"])


if __name__ == "__main__":
    unittest.main()
