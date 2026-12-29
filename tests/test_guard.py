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


class FrontTests(unittest.TestCase):
    """倒数的那几秒、打完字到按回车之间，别的软件、别的窗口跳到了前面：回车不能按进去。"""

    def send(self, jump=None, when="倒数", hold=0.3):
        w = hw.World(4)
        hw.listing(w)
        front, asked, did, drive, cap = ["跟王老师的聊天", "WeChat.exe"], [], [], w._drive, w.capture
        w.title = front[0]
        w.foreground_info = lambda: tuple(front)

        def capture():
            f = cap()
            f.process_name, f.window_title = front[1], front[0]
            return f

        def driven(cmd):
            if cmd.verb not in ("type", "press"):
                return drive(cmd)
            did.append((cmd.verb, front[1], front[0]))
        w.capture, w._drive = capture, driven

        def answer(req):
            asked.append(req)
            return 'type "明天请假"\npress enter\n' if len(asked) == 1 else 'done "发了。"\n'
        r = runner(w, answer, think=0.02)
        r.hold_s, r.planner.ask = hold, lambda *a, **k: "放行"

        def holding(what, secs=0.0):
            if secs and jump and when == "倒数":
                threading.Timer(0.1, lambda: front.__setitem__(slice(None), jump)).start()
        r.holding = holding
        if jump and when == "刚打完":      # 打完字、还没按回车的那一小会儿
            step = r.about_to
            fg = [0]

            def about(cmd, mode):
                step(cmd, mode)
                if cmd.verb == "type":
                    fg[0] = 1
            r.about_to = about
            real = r._foreground_fast

            def look():
                got = real()
                if fg[0]:
                    fg[0] += 1
                    if fg[0] == 2:      # 记下打字那会儿在哪之后，马上换掉
                        front[:] = jump
                return got
            r._foreground_fast = look
        t = time.monotonic()
        rep = r.run("给王老师发消息说明天请假")
        return did, rep, asked, time.monotonic() - t

    def test_enter_stays_out_of_what_jumped_in_front(self):
        for jump in (["确认删除这 12 张照片？", "Photos.exe"], ["跟李老师的聊天", "WeChat.exe"], ["", "WeChat.exe"]):
            did, rep, asked, _ = self.send(jump)
            with self.subTest(jump=jump):
                self.assertEqual([d[0] for d in did], ["type"])
                self.assertIn("画面变了，重新看一眼再点", [x.detail for x in rep.results])
                self.assertIn("最前面换成了别的窗口", " ".join(asked[1].history))
                self.assertIn("没做", rep.done)      # 模型硬说“发了”也不照着说

    def test_also_between_the_words_and_the_enter(self):
        did, _, _, _ = self.send(["确认删除这 12 张照片？", "Photos.exe"], when="刚打完")
        self.assertEqual([d[0] for d in did], ["type"])

    def test_a_count_in_the_title_is_not_another_window(self):
        for jump in (["(3) 跟王老师的聊天", "WeChat.exe"], ["● 跟王老师的聊天", "wechat.exe"]):
            did, _, asked, _ = self.send(jump)
            self.assertEqual(([d[0] for d in did], len(asked)), (["type", "press"], 2), jump)

    def test_nothing_changed_nothing_waits(self):
        did, _, _, took = self.send(hold=0.3)
        self.assertEqual([d[0] for d in did], ["type", "press"])
        self.assertLess(took, 3.0)


class RestlessTests(unittest.TestCase):
    """画面一直在变：连着三次对不上就不做，说一句；不照着旧位置碰运气。"""

    def go(self, answer, change, seed=1, said="点一下那个按钮"):
        """每次模型想的工夫，画面都变一下。"""
        w = hw.World(seed)
        asked = []

        def think(req):
            asked.append(1)
            if w.log:
                return 'done "好了。"\n'
            line = answer(w, len(asked))
            w.later(0.05, lambda: change(w, len(asked)))
            return line
        return w, asked, think, said

    def page(self, w, n):
        w.items.clear()
        hw.listing(w)
        for s in w.items:
            s.name = f"第{n}页·" + s.name

    def test_a_page_that_keeps_changing_is_not_clicked(self):
        for seed in range(3):
            w, asked, think, said = self.go(lambda w, n: f'click {hw.norm(w.middle(next(s for s in w.items if s.name.endswith("按钮4"))))} "处理"\n', self.page, seed)
            hw.listing(w)
            rep = runner(w, think).run(said)
            with self.subTest(seed=seed):
                self.assertEqual(([e.hit for e in w.log], len(asked), rep.done), ([], 3, "画面一直在变，我没点。"))

    def test_typing_is_not_let_through_the_third_time_either(self):
        w = hw.World(4)
        hw.listing(w)
        front, typed, drive, cap = ["列表 - 浏览器", "edge.exe"], [], w._drive, w.capture
        w.foreground_info = lambda: tuple(front)

        def capture():
            front[:] = ["列表 - 浏览器", "edge.exe"]
            return cap()
        w.capture, w._drive = capture, lambda cmd: typed.append(cmd.text) if cmd.verb == "type" else drive(cmd)

        def think(req):
            front[:] = ["跟王老师的聊天", "WeChat.exe"]
            return 'type "今天开会"\n'
        rep = runner(w, think).run("在这儿写上今天开会")
        self.assertEqual((typed, rep.done), ([], "最前面老是换成别的窗口，我没打字。"))

    def test_twice_is_still_worth_another_look(self):
        w, asked, think, said = self.go(lambda w, n: f'click {hw.norm(w.middle(next(s for s in w.items if s.name.endswith("按钮4"))))} "处理"\n', lambda w, n: self.page(w, n) if n < 3 else None)
        hw.listing(w)
        runner(w, think).run(said)
        self.assertEqual([e.hit for e in w.log], ["第2页·按钮4"])

    def test_a_playing_video_can_still_be_clicked(self):
        """它每一眼都不一样，可就在原处自己放着，周围没变。"""
        w = hw.World(3)
        film = lambda: w.rng.integers(0, 255, (9, 16, 3), np.uint8).repeat(20, 0).repeat(20, 1)      # noqa: E731
        video = w.add("视频", film(), 700, 380)
        for i in range(10):
            w.add(f"字{i}", hw.words(w.rng, 8), 440 if i % 2 else 1060, 330 + i * 26, solid=False)
        real = w.paint

        def paint(t):
            video.pic = film()
            return real(t)
        w.paint = paint
        runner(w, lambda req: 'done "好了。"\n' if w.log else f'click {hw.norm(w.middle(video))} "正在放的视频"\n').run("点一下那个视频")
        self.assertEqual([e.hit for e in w.log], ["视频"])


if __name__ == "__main__":
    unittest.main()
