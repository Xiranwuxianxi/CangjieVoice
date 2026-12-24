"""来回点的要停下来，该一直点的不能拦。假屏幕、假模型，画面是真画出来的。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

W, H = 1280, 800


class Screen(FakeBackend):
    """几个按钮；每个按钮上的花纹跟着它现在的状态变，就像“加入”变成“移除”。"""

    def __init__(self, at, press, looks, keys=None):
        self.at, self.press, self.looks, self.keys, self.clicked = at, press, looks, keys or (lambda k: None), []
        super().__init__(W, H, window_title="凑单", elements=[])
        self.draw()

    def draw(self):
        px = np.full((H, W, 3), 250, np.uint8)
        for (x, y), code in self.looks().items():      # 八根竖条当作字：哪几根是黑的由状态定
            for i in range(8):
                if code >> i & 1:
                    px[y - 10:y + 10, x - 40 + i * 10:x - 36 + i * 10] = 20
        self._pixels = px

    def grab(self):
        return self._pixels.copy()

    def _apply(self, cmd, mode):
        if cmd.verb == "click":
            name = min(self.at, key=lambda n: abs(self.at[n][0] - cmd.x) + abs(self.at[n][1] - cmd.y))
            self.clicked.append(name)
            self.press(name)
        elif cmd.verb == "press":
            self.keys(tuple(cmd.keys))
        self.draw()
        return "ok"


def toggles(n=3):
    at, on = {f"加入{i}": (200 + i * 300, 400) for i in range(n)}, set()
    s = Screen(at, lambda k: on.symmetric_difference_update({k}), lambda: {**{p: 0b10110101 if k in on else 0b01101011 for k, p in at.items()}, (640, 100): 0x81 + sum(2 << i for i, k in enumerate(at) if k in on)})
    s.on = on
    return s


def tap(s, name):
    x, y = s.at[name]
    return f'click {x * 1000 // W} {y * 1000 // H} "{name}"\n'


def run(s, said, *script, rounds=14):
    p = FakePlanner(list(script))
    r = DesktopRunner(s, planner=p, mode="drive", input_guard_ms=0, max_rounds=rounds, text_first="off", confirm=lambda *_: True)
    r.page_wait_s = r.look_wait_s = 0.2
    return r.run(said), p


BUY = "帮我挑两件，加起来正好两百块，加进去"


class Stops(unittest.TestCase):
    def test_on_off_on_again_is_told_to_think_then_asked(self):
        s = toggles()
        rep, p = run(s, BUY, *[tap(s, "加入1")] * 12)
        self.assertLessEqual(len(s.clicked), 5)
        self.assertLessEqual(len(p.requests), 7)
        self.assertTrue(rep.done.endswith("？") and "加入1" in rep.done, rep.done)
        told = [q for q in p.requests if any("算清楚" in h for h in q.history)]
        self.assertTrue(told)

    def test_thinking_it_over_still_gets_it_done(self):
        s = toggles()
        rep, _ = run(s, BUY, tap(s, "加入1"), tap(s, "加入1"), tap(s, "加入1"), 'think 128+72=200，要 1 和 2\n' + tap(s, "加入1") + tap(s, "加入2"), 'done "挑好了。"\n')
        self.assertEqual((s.on, rep.done), ({"加入1", "加入2"}, "挑好了。"))

    def test_a_whole_set_flipped_in_one_go(self):
        s = toggles()
        every = "".join(tap(s, n) for n in s.at)
        rep, p = run(s, BUY, *[every] * 9)
        self.assertLessEqual(len(s.clicked), 13)
        self.assertTrue(rep.done.endswith("？"), rep.done)

    def test_back_to_the_same_page_and_the_same_link(self):
        page = ["list"]
        s = Screen({"条目": (300, 300)}, lambda k: page.__setitem__(0, "item"), lambda: {(300, 300): 0x5b, (700, 600): 0xa5} if page[0] == "list" else {(640, 200): 0xff},
                   keys=lambda k: page.__setitem__(0, "list"))
        rep, p = run(s, "看看退货要几天", *[tap(s, "条目"), "press esc\n"] * 6)
        self.assertLessEqual(len(s.clicked), 3)


class LetsThrough(unittest.TestCase):
    def counter(self, name="下一步"):
        n = [0]
        s = Screen({name: (900, 600), "别的": (300, 600)}, lambda k: k == name and n.__setitem__(0, n[0] + 1), lambda: {(900, 600): 0x6d, (300, 600): 0x33, (640, 100): 1 + n[0]})
        s.n = n
        return s

    def same(self, s, said, name, times):
        rep, _ = run(s, said, *[tap(s, name)] * times, 'done "好了。"\n')
        self.assertNotIn("to_and_fro", rep.extra, said)
        return rep

    def test_next_many_times(self):
        s = self.counter()
        self.same(s, "一直点下一步直到最后", "下一步", 8)
        self.assertEqual(s.n, [8])

    def test_adding_five(self):
        s = self.counter("加号")
        self.same(s, "可乐加五份", "加号", 5)
        self.assertEqual(s.n, [5])

    def test_adding_with_no_sign_of_it(self):
        """加进去只闪了一下提示，画面跟没加一样：说了要几个，就照着点。"""
        s = Screen({"加号": (900, 600), "别的": (300, 600)}, lambda k: None, lambda: {(900, 600): 0x6d, (300, 600): 0x33})
        rep, _ = run(s, "可乐加三份，薯条加三份", *[tap(s, "加号") + tap(s, "别的")] * 3, 'done "好了。"\n')
        self.assertNotIn("to_and_fro", rep.extra)

    def test_he_asked_for_back_and_forth(self):
        s = toggles()
        rep, _ = run(s, "把第一个来回切换几遍", *[tap(s, "加入0")] * 4, 'done "好了。"\n')
        self.assertNotIn("to_and_fro", rep.extra)

    def test_each_one_once(self):
        s = toggles(4)
        rep, _ = run(s, "全都选上", "".join(tap(s, n) for n in s.at), 'done "好了。"\n')
        self.assertEqual((len(s.on), "to_and_fro" in rep.extra), (4, False))

    def test_turned_on_by_mistake_and_off_again(self):
        s = toggles()
        rep, _ = run(s, "只要中间那个", tap(s, "加入0"), tap(s, "加入0"), tap(s, "加入1"), 'done "好了。"\n')
        self.assertNotIn("to_and_fro", rep.extra)


if __name__ == "__main__":
    unittest.main()
