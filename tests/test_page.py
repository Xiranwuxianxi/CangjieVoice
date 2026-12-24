"""页面分析、先发文字再给截图、提前算。假屏幕 + 假文字识别，不联网。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fast_chat  # noqa: E402
from desktop import ocr, page  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner, build_messages  # noqa: E402
from desktop.protocol import Platform, ScreenFrame  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

W, H = 1400, 900
TITLES = ["植护大包抽纸整箱", "洁柔粉盒抽纸", "维达超韧抽纸小包", "清风原木纸巾", "雕牌超效洗洁精", "蓝月亮洗衣液", "心相印茶语抽纸", "得宝加厚手帕纸"]


def line(text, x, y, h=20):
    return ocr.Line([(c, (x + i * h, y, x + i * h + h - 2, y + h)) for i, c in enumerate(text)])


def shop(titles=TITLES, cols=4):
    out = [line("淘宝", 20, 20), line("搜索", 700, 20), line("综合", 20, 70), line("销量", 90, 70), line("价格", 160, 70)]
    for i, t in enumerate(titles):
        x, y = 30 + i % cols * 330, 360 + i // cols * 380
        out += [line(t, x, y), line(f"¥{9 + i}.9", x, y + 34), line("旗舰店", x + 130, y + 34)]
    return out


class Screen(FakeBackend):
    def __init__(self, lines=None, opens=True):
        self.lines, self.opens, self.reads = lines if lines is not None else shop(), opens, 0
        super().__init__(W, H, platform=Platform.WINDOWS, process_name="tabbit.exe", window_title="纸巾_淘宝搜索", elements=[])
        self._pixels = np.full((H, W, 3), 240, np.uint8)

    def grab(self):
        return self._pixels.copy()

    def foreground_info(self):
        return self.window_title, self.process_name

    def _apply(self, cmd, mode):
        self.log.append(cmd.to_dsl())
        if cmd.verb == "click" and self.opens:
            self.window_title = "商品详情"
        return "ok"

    disabled = False

    def read(self, px, box=None, scale=1):
        self.reads += 1
        l, t, r, b = box or (0, 0, W, H)
        return [x for x in self.lines if l <= (x.box[0] + x.box[2]) / 2 <= r and t <= (x.box[1] + x.box[3]) / 2 <= b]

    def close(self):
        pass


def runner(s, *script):
    p = FakePlanner(list(script) or ['done "不该问模型"\n'])
    p.supports_text_only = True
    r = DesktopRunner(s, planner=p, mode="drive", input_guard_ms=0, max_rounds=4, text_first="page", confirm=lambda *_: True)
    r.aimer.reader = s
    r.page_wait_s = r.look_wait_s = 0.2
    r.look_ahead()
    return r, p


def frame(s):
    return ScreenFrame(W, H, pixels=s.grab(), window_title=s.window_title, process_name=s.process_name)


class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        self.page = page.analyze(frame(Screen()), shop())

    def test_items_are_counted_like_a_person(self):
        self.assertEqual([i.title for i in self.page.items], TITLES)
        self.assertIn("¥9.9", self.page.items[0].more)

    def test_nth(self):
        for said, title in (("我要看第四个。", "清风原木纸巾"), ("第四个", "清风原木纸巾"), ("点开第8个吧", "得宝加厚手帕纸"), ("看第二个抽纸", "洁柔粉盒抽纸"), ("第三个抽纸", "维达超韧抽纸小包")):
            self.assertEqual(self.page.nth(said)[1].title, title, said)
        for said in ("第九个", "第四集", "第二个手机", "第四个多少钱", "把第四个关掉"):
            self.assertIsNone(self.page.nth(said), said)

    def test_named(self):
        self.assertEqual(self.page.named("打开那个手帕纸").title, "得宝加厚手帕纸")
        self.assertEqual(self.page.named("看看洗洁精那个").title, "雕牌超效洗洁精")
        for said in ("打开那个抽纸", "打开微信", "打开洗洁精", "那个手机"):      # 不止一个 / 可能是软件名 / 没有
            self.assertIsNone(self.page.named(said), said)

    def test_menus_and_plain_text_are_not_items(self):
        menu = [line(t, 30 + i * 200, 20) for i, t in enumerate(["首页推荐", "电影频道", "电视剧集", "综艺节目"])]
        prose = [line("这是一段很长的正文内容一直写到这里", 60, 100 + i * 40) for i in range(8)]
        self.assertEqual(page.analyze(frame(Screen()), menu + prose).items, [])

    def test_prompt(self):
        full, short = self.page.prompt(), self.page.prompt(full=False)
        self.assertIn("第4个 清风原木纸巾", full)
        self.assertIn("销量 @", full)
        self.assertNotIn("销量 @", short)

    def test_stale_page_is_not_used(self):
        s = Screen()
        self.assertTrue(self.page.same(frame(s)))
        s._pixels[:300] = 10
        self.assertFalse(self.page.same(frame(s)))
        s = Screen()
        s.window_title = "别的网页"
        self.assertFalse(self.page.same(frame(s)))


class RunTests(unittest.TestCase):
    def test_nth_needs_no_model(self):
        s = Screen()
        r, p = runner(s)
        rep = r.run("我要看第四个")
        self.assertEqual((rep.done, len(p.requests), len(s.log)), ("第四个打开了。", 0, 1))

    def test_that_one_is_not_an_app(self):
        s = Screen()
        r, p = runner(s)
        self.assertEqual(r.run("打开那个手帕纸").done, "打开了。")
        self.assertFalse(any(x.startswith("open") for x in s.log))

    def test_text_is_enough(self):
        s = Screen()
        r, p = runner(s, 'done "得宝那个 16.9。"\n')
        self.assertEqual(r.run("手帕纸多少钱").done, "得宝那个 16.9。")
        self.assertIs(p.requests[0].vision, False)
        text = build_messages(p.requests[0])[1]["content"]
        self.assertIsInstance(text, str)          # 没有图
        self.assertIn("第8个 得宝加厚手帕纸", text)

    def test_screenshot_when_words_are_not_enough(self):
        for first in ("look\n", 'done "没看到你说的那个。"\n', 'done "你指的是哪个？"\n', 'click 900 900 "不存在的字"\ndone "点了。"\n'):
            s = Screen()
            r, p = runner(s, first, 'done "是左边那个。"\n')
            rep = r.run("哪个卖得好一点")
            self.assertEqual((rep.done, [q.vision for q in p.requests], s.log), ("是左边那个。", [False, None], []), first)

    def test_giving_up_in_a_chatty_tone_still_needs_the_picture(self):
        """真出过：“挑两件，加起来正好两百，加进去”，它光看字就说“我算了一下，凑不出来”，其实有。"""
        for first in ('talk "我算了一下，加起来不够，页面上没有正好的"\n', 'talk "这两样凑不出两百"\n'):
            r, p = runner(Screen(), first, 'done "加好了。"\n')
            r.can_talk = True
            r.run("帮我挑两件放进去")
            self.assertEqual([q.vision for q in p.requests], [False, None], first)

    def test_chatting_about_the_page_is_left_alone(self):
        for said, reply in (("你觉得哪个好", "没有特别好的"), ("这里面有没有便宜的", "没有便宜的"), ("帮我挑两件放进去", "这两件都挺好的，你想要哪种颜色")):
            r, p = runner(Screen(), f'talk "{reply}"\n', 'done "不该再问"\n')
            r.can_talk = True
            rep = r.run(said)
            self.assertEqual((len(p.requests), rep.extra.get("talk")), (1, True), said)

    def test_unread_is_seen_not_read(self):
        """没读过的只是字粗一点、前面有个点：光看字分不出来，别先白问一趟。"""
        for t in ("把没读过的那封标上星", "打开最早的未读邮件"):
            self.assertTrue(page.VISUAL.search(t), t)

    def test_visual_questions_and_corrections_get_the_picture_at_once(self):
        r, p = runner(Screen(), 'done "左边那张。"\n')
        r.run("哪张图片好看")
        self.assertIsNone(p.requests[0].vision)
        r, p = runner(Screen(), 'done "换了。"\n')
        r.retry = "注意"
        r.run("看看那边")
        self.assertIsNone(p.requests[0].vision)

    def test_no_analysis_no_waiting(self):
        r, p = runner(Screen(), 'done "好。"\n')
        r.page = None
        t = time.perf_counter()
        r.run("说说看")
        self.assertLess(time.perf_counter() - t, 1.0)
        self.assertIsNone(p.requests[0].vision)

    def test_opening_what_he_said_ends_there(self):
        for said, asked, told in (("看看洗洁精", 0, "打开了「雕牌超效洗洁精」。"), ("给我看看洗洁精", 1, "打开了。")):      # 光念名字，屏幕上只有一处：本机点；模型点开的，也不再问第二遍
            s = Screen()
            r, p = runner(s, f'click {90 * 1000 // W} {750 * 1000 // H} "雕牌超效洗洁精"\n')
            self.assertEqual((r.run(said).done, len(p.requests), len(s.log)), (told, asked, 1), said)

    def test_trouble_after_the_click_is_not_success(self):
        """点完换了页，可换来的是报错、登录框：不说打开了，交给看着屏幕的。"""
        for came in ([line("页面不存在", 500, 300)], [line("扫码登录", 500, 300), line("忘记密码", 500, 360)]):
            s = Screen()
            r, p = runner(s, 'done "没打开，页面不在了。"\n')
            first, s.read = s.read, lambda px, box=None, scale=1, s=s, came=came: came if s.window_title == "商品详情" else first(px, box, scale)
            self.assertEqual((r.run("洗洁精").done, len(s.log), len(p.requests)), ("没打开，页面不在了。", 1, 1))

    def test_a_bare_name_does_not_wait_for_slow_reading(self):
        """只念了个名字，页面还没认完、认得又慢：等一小会儿就往下走。"""
        s = Screen()
        r, p = runner(s, 'done "好。"\n')
        r.page, first = None, s.read
        s.read = lambda *a: time.sleep(5.0) or first(*a)
        t = time.perf_counter()
        r.run("观看历史")
        self.assertLess(time.perf_counter() - t, 3.5)      # 平时 1.3 秒；机器忙时慢一点，也远不到读完的 5 秒
        self.assertEqual((s.log, len(p.requests)), ([], 1))

    def test_touching_the_mouse_keeps_the_picture(self):
        s = Screen()
        r, _ = runner(s)
        s.user_idle_ms = lambda: 0
        f, _ = r.observe()
        self.assertTrue(r._frame_still_valid(f, 0.5))
        s._pixels[100:140, 100:140] = 0
        self.assertFalse(r._frame_still_valid(f, 0.5))


class ForeseeTests(unittest.TestCase):
    def test_same_words_use_the_early_answer(self):
        r, p = runner(Screen(), 'done "16.9 一包。"\n', 'done "又问了一遍"\n')
        self.assertTrue(r.foresee("手帕纸多少钱", [], False, ""))
        rep = r.run("手帕纸多少钱？")
        self.assertEqual((rep.done, len(p.requests)), ("16.9 一包。", 1))
        self.assertIn("foreseen_ms", rep.timing)

    def test_changed_words_ask_again(self):
        r, p = runner(Screen(), 'done "旧的"\n', 'done "新的"\n')
        r.foresee("手帕纸多少", [], False, "")
        self.assertEqual((r.run("手帕纸多少张一包").done, len(p.requests)), ("新的", 2))

    def test_changed_screen_asks_again(self):
        s = Screen()
        r, p = runner(s, 'done "旧的"\n', 'done "新的"\n')
        r.foresee("手帕纸多少钱", [], False, "")
        s._pixels[:400] = 0
        self.assertEqual(r.run("手帕纸多少钱").done, "新的")

    def test_nothing_is_done_early(self):
        s = Screen()
        r, _ = runner(s, 'click 60 480 "雕牌超效洗洁精"\n')
        r.foresee("看看洗洁精", [], False, "")
        time.sleep(0.05)
        self.assertEqual(s.log, [])

    def test_simple_things_are_not_asked(self):
        r, p = runner(Screen())
        for said in ("打开记事本", "第四个", "打开那个手帕纸", "加购物车", "哪张图片好看"):
            self.assertFalse(r.foresee(said, [], False, ""), said)
        self.assertEqual(p.requests, [])

    def test_brain_only_foresees_plain_requests(self):
        seen = []
        b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
        b.__dict__.update(clock=lambda: 100.0, busy=False, notes=SimpleNamespace(on=False), memory=None, _ask=None, _sure=None, _sure_pc=None, _asked=None, _attempts=[], _dialogue=[], _talked=(-1e9, ""),
                          config=SimpleNamespace(desktop_enabled=True, desktop_always=True, base_url="x", api_key="x"),
                          _get_desktop_runner=lambda: SimpleNamespace(foresee=lambda *a: seen.append(a[0]) or True))
        b.foresee("点一下销量")
        b.busy = True
        b.foresee("点一下价格")
        b.busy, b._asked = False, (99.0, "要打开吗？", "")
        b.foresee("对打开吧")
        self.assertEqual(seen, ["点一下销量"])


if __name__ == "__main__":
    unittest.main()
