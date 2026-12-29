"""收不回来的那道关：按钮名字认得全不全、倒数完再看一眼前面是谁、一直对不上就不做。假屏幕 + 假模型，不联网。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import hand_world as hw  # noqa: E402
from desktop import buttons, guard, spot  # noqa: E402
from desktop.ocr import Line  # noqa: E402
from desktop.protocol import ActionCommand, Platform  # noqa: E402
from test_hand import runner  # noqa: E402

ROWS = [x.split("|", 1) for x in (Path(__file__).parent / "button_names.txt").read_text("utf-8").splitlines() if x and x[0] != "#"]


def kind(name, title=""):
    got = guard.sensitive(ActionCommand("click", x=0, y=0, source="model"), name, Platform.WINDOWS, "chrome.exe", title=title)
    return got and got.kind


def line(text, x, y, h=18):
    """一行字，跟系统认字给的一样：一个字一个位置，“　”是一大块空。"""
    out = []
    for c in text:
        if c in " 　":
            x += 6 if c == " " else 26
            continue
        n = 16 if ord(c) > 255 else 9
        out.append((c, (x, y, x + n, y + h)))
        x += n + 1
    return Line(tuple(out))


class NameTests(unittest.TestCase):
    def test_every_name_on_the_list(self):
        """该拦的一个不漏，不该拦的一个不多。"""
        self.assertGreater(min(sum(k != "no" for k, _ in ROWS), sum(k == "no" for k, _ in ROWS)), 80)
        for want, name in ROWS:
            with self.subTest(name=name):
                self.assertEqual(kind(name) or "no", want)

    def test_two_things_in_one_button(self):
        for name, want in (("保存并发送", "send"), ("Save and send", "send"), ("发送(3)", "send"), ("发送设置", None), ("1 post", None)):
            self.assertEqual(kind(name), want, name)

    def test_following_a_channel_costs_nothing(self):
        self.assertIsNone(kind("Subscribe", "某某频道 - YouTube"))
        self.assertEqual(kind("Subscribe $4.99", "某某频道 - YouTube"), "pay")

    def test_long_or_odd_text_does_not_hang(self):
        for name in ("确认" * 25, "confirm " * 7 + "x", "删除" * 25, "¥1" * 25, "全部" * 20 + "的", "(" * 50, "pay with " * 6, "删除" + "很长" * 5000):
            t = time.perf_counter()
            buttons.kind(name)
            self.assertLess(time.perf_counter() - t, 0.05, name[:20])


class WholeTests(unittest.TestCase):
    """同一个按钮框里隔开写的几段字合起来认；旁边别的按钮不掺进来。"""

    def setUp(self):
        self.px = np.full((300, 600, 3), 255, np.uint8)

    def button(self, l, t, r, b, color=(240, 90, 30)):
        self.px[t:b, l:r] = color

    def ink(self, *lines):
        for ln in lines:
            for _, (l, t, r, b) in ln.words:
                self.px[t + 3:b - 3:2, l + 1:r - 1] = 20
        return list(lines)

    def test_the_amount_belongs_to_the_button(self):
        self.button(100, 100, 300, 144)
        words = self.ink(line("支付　¥1299.00", 130, 113))
        for x in (140, 200, 230):
            self.assertEqual(kind(spot.whole(words, self.px, x, 122)), "pay", x)
        self.assertEqual(kind(spot.under(words, 230, 122)), None)      # 以前只取到金额

    def test_letters_set_apart(self):
        self.button(100, 100, 220, 144)
        self.assertEqual(kind(spot.whole(self.ink(line("删　除", 130, 113)), self.px, 160, 122)), "delete")

    def test_two_rows_in_one_button(self):
        self.button(100, 90, 240, 150)
        words = self.ink(line("¥128.00", 137, 96), line("确认支付", 135, 122))
        self.assertEqual(kind(spot.whole(words, self.px, 160, 105)), "pay")

    def test_english_keeps_its_spaces(self):
        self.button(100, 100, 260, 144)
        self.assertEqual(spot.whole(self.ink(line("Delete 3 items", 115, 113)), self.px, 150, 122), "Delete 3 items")

    def test_the_button_next_to_it_is_another_one(self):
        self.button(100, 100, 180, 140, (230, 230, 230))
        self.button(192, 100, 272, 140)
        words = self.ink(line("取消", 124, 111), line("删除", 216, 111))
        self.assertEqual(spot.whole(words, self.px, 140, 120), "取消")

    def test_words_side_by_side_in_a_dialog(self):
        self.button(100, 60, 400, 200, (245, 245, 245))
        words = self.ink(line("要删掉它吗", 120, 80), line("取消", 300, 160), line("删除", 352, 160))
        self.assertEqual(spot.whole(words, self.px, 316, 168), "取消")

    def test_a_price_beside_a_filled_button(self):
        self.button(200, 100, 300, 140)
        words = self.ink(line("¥99.00", 130, 111), line("立即支付", 216, 111))
        self.assertEqual(spot.whole(words, self.px, 150, 120), "¥99.00")

    def test_quick(self):
        self.button(100, 100, 300, 144)
        words = self.ink(line("支付　¥1299.00", 130, 113))
        t = time.perf_counter()
        for _ in range(50):
            spot.whole(words, self.px, 140, 122)
        self.assertLess((time.perf_counter() - t) / 50, 0.02)


class PressTests(unittest.TestCase):
    """走完整的一趟：模型要点，核对的模型回“拦住”。"""

    def press(self, said, words, label):
        w = hw.World(1)
        goal = hw.listing(w)[4]
        x, y = map(int, w.middle(goal))
        goal.pic = hw.box(200, 44, (240, 90, 30))
        goal.x, goal.y = x - 100, y - 22
        lines = [line(words, x - 62, y - 9)]

        class Reader:
            disabled = False

            def read(self, px, box=None, scale=1):
                return lines

            def wake(self):
                pass
        asked, held = [], []

        def answer(req):
            asked.append(1)
            return f'click {hw.norm((x + 40, y))} "{label}"\n' if len(asked) == 1 else 'done "好了。"\n'
        r = runner(w, answer, think=0.02)
        r.aimer.reader, r.hold_s = Reader(), 0.1
        r.planner.ask = lambda *a, **k: held.append(1) or "拦住：用户没有要求"
        r.run(said)
        return w.log, held

    def test_more_words_on_it_do_not_open_the_gate(self):
        for said, words in (("帮我把这单付款", "确认支付¥128.00"), ("看看怎么转账", "确认转账 500元"), ("整理一下这个聊天", "删除好友"), ("看看这个文件夹", "Delete 3 items")):
            log, held = self.press(said, words, "那个按钮")
            with self.subTest(words=words):
                self.assertEqual((log, held), ([], [1]))

    def test_the_price_is_not_the_name_of_the_button(self):
        self.assertEqual(self.press("看看这个订单", "支付　¥1299.00", "那个按钮"), ([], []))

    def test_an_ordinary_button_still_goes_at_once(self):
        log, held = self.press("看看付款方式", "支付方式", "支付方式")
        self.assertEqual((len(log), held), (1, []))


if __name__ == "__main__":
    unittest.main()
