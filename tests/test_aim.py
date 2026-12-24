"""点得准、点不动就换地方：合成画面 + 假的文字识别，不碰真实桌面。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop import ocr  # noqa: E402
from desktop.aim import Aimer  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import ElementTable, Platform, ScreenFrame, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

W, H = 1200, 800


def screen(*blocks):
    px = np.full((H, W, 4), 250, np.uint8)
    for (l, t, r, b), v in blocks:
        px[t:b, l:r, :3] = v
    return px


def frame(px, title="页面"):
    return ScreenFrame(W, H, pixels=px, platform=Platform.WINDOWS, window_title=title, process_name="t.exe")


def word(text, l, t, h=20, w=20):
    return ocr.Line([(c, (l + i * w, t, l + i * w + w - 2, t + h)) for i, c in enumerate(text)])


class Reader:
    disabled = False

    def __init__(self, *lines):
        self.lines, self.scripts = list(lines), []

    def read(self, px, box=None, scale=1):
        return self.scripts.pop(0) if self.scripts else self.lines

    def close(self):
        pass


def aimer(*lines):
    a = Aimer()
    a.reader = Reader(*lines)
    return a


NONE = ElementTable([])


class AimTests(unittest.TestCase):
    def test_click_just_below_a_button_lands_on_it(self):
        # 真实出过的错：“+ 关注”在 303–348，点在了 354
        px = screen(((800, 303, 1050, 348), 90))
        a = aimer(word("+关注108万", 830, 315))
        x, y = a.aim(frame(px), NONE, 920, 354, "关注")
        self.assertTrue(800 <= x <= 1050 and 303 <= y <= 348, (x, y))

    def test_neighbour_is_not_mistaken(self):
        a = aimer(word("消息", 500, 60), word("动态", 600, 60))
        x, _ = a.aim(frame(screen()), NONE, 545, 70, "动态")
        self.assertTrue(600 <= x <= 640, x)

    def test_input_box_is_left_alone(self):
        a = aimer(word("搜索", 500, 60))
        self.assertEqual(a.aim(frame(screen()), NONE, 420, 72, "搜索框"), (420, 72))
        box = ElementTable([UIElement(1, "Edit", "搜索", (300, 50, 180, 40))])
        self.assertEqual(a.aim(frame(screen()), box, 420, 72, "搜索"), (420, 72))

    def test_named_control_wins(self):
        table = ElementTable([UIElement(1, "Button", "提交", (400, 400, 100, 40))])
        self.assertEqual(aimer().aim(frame(screen()), table, 450, 450, "提交"), (450, 420))

    def test_works_without_text_recognition(self):
        self.assertEqual(Aimer().aim(frame(screen()), NONE, 450, 450, "提交"), (450, 450))


class DeadSpotTests(unittest.TestCase):
    def test_no_reaction_is_remembered_and_told(self):
        px = screen(((800, 303, 1050, 348), 90))
        a, f = aimer(word("关注", 900, 315), word("关注", 100, 600)), frame(px)
        a.clicked(f, 920, 325, "关注")
        how, note = a.outcome(frame(px.copy()))
        self.assertEqual(how, "dead")
        self.assertIn("别再点", note)
        self.assertRegex(note, r"坐标：\d+ \d+")          # 别处同样的字也告诉它
        self.assertIsNotNone(a.is_dead(f, 925, 320))
        self.assertIsNone(a.is_dead(f, 120, 610))
        self.assertIsNone(a.is_dead(frame(px, "另一页"), 925, 320))

    def test_spot_revives_when_it_looks_different(self):
        px = screen(((800, 303, 1050, 348), 90))
        a, f = aimer(), frame(px)
        a.clicked(f, 920, 325, "提交")
        a.outcome(frame(px.copy()))
        self.assertIsNone(a.is_dead(frame(screen(((800, 303, 1050, 348), 200))), 920, 325))

    def test_advice_changes_every_time(self):
        a, f = aimer(), frame(screen())
        notes = []
        for x in (100, 300, 500):
            a.clicked(f, x, 100, "提交")
            notes.append(a.outcome(frame(screen()))[1])
        self.assertEqual(len(set(notes)), 3)

    def test_small_change_counts_as_done(self):
        a = aimer()
        a.reader.scripts = [[word("关注", 900, 315)], [word("已关注", 890, 315)]]
        a.clicked(frame(screen(((800, 303, 1050, 348), 90))), 920, 325, "关注")
        how, note = a.outcome(frame(screen(((800, 303, 1050, 348), 200))))
        self.assertEqual(how, "changed")
        self.assertIn("已关注", note)

    def test_a_button_it_did_not_name_is_told_too(self):
        """没写点的是什么：手底下那几个字变了也要告诉它；旁边别的字变了不算在这个按钮头上。"""
        for before, after, told in (("加入", "移除", True), ("说明", "帮助", False)):
            a = aimer()
            at = 900 if told else 700
            a.reader.scripts = [[word(before, at, 315)], [word(after, at, 315)]]
            a.clicked(frame(screen(((800, 303, 1050, 348), 90))), 920, 325, "")
            how, note = a.outcome(frame(screen(((800, 303, 1050, 348), 200))))
            self.assertEqual((how, "再点一次可能就取消了" in note), ("changed", told))

    def test_next_sentence_does_not_hit_the_same_place(self):
        b = FakeBackend(window_title="页面")
        planner = FakePlanner(['click 500 500 "关注"\n'] * 12)
        r = DesktopRunner(b, planner=planner, mode="drive", input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda *_: True)
        clicks = lambda rep: sum(x.status == "executed" and x.command.verb == "click" for x in rep.results)
        self.assertEqual(clicks(r.run("点关注按钮")), 1)
        again = r.run("就是那个关注按钮")
        self.assertEqual(clicks(again), 0)
        self.assertIn("换了几种办法", again.done)


if __name__ == "__main__":
    unittest.main()
