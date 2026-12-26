"""一句话就办完的事要快：滚动在本机办，一句话只滚一下；做完了本机核对得了，就不再多问一轮模型。假屏幕、假模型，不联网。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop import ocr, roll  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import SYSTEM_PROMPT, FakePlanner, PlanRequest, build_messages  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.instant import InstantRouter  # noqa: E402
from desktop.protocol import ElementTable, Platform, ScreenFrame, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

W, H = 2880, 1800
# 整页滚、或者滚刚才那一块：不用截图
PLAIN = (
    "往下滑|往下滑动。|往上滑动。|往下拉|往下拉一点|往下拉一点点|往下翻翻|往下滚一下|往下滚三下|再往下一点|再往下拉一点|继续往下|继续往下翻|接着往下滑|往下看看|往下看|再往下看看|"
    "往上一点|往上翻|往上滚多一点|往下滚很多|往下拉一大段|多往下滚一点|稍微往下滚一点|稍微往上一点|下滑一下|上滑|下翻一点|上翻一下|滑下去一点|翻上来一点|拉下来一点|滚动一下|"
    "帮我往下滚一下|请往下滚动|你往下拉一下吧|往左滑|往右滑一下|向右滚动一点|往左拉一点|朝下滚|网页往下拉|页面往下拉一点|把页面往下拉一点|把网页往上滚一下|屏幕往下滑一下|这个页面往下翻|"
    "这里往下拉一点|把这个往下拉一下|往下滚半屏|往下划|往下划拉|向下滚动一下吧|往下刷|往下刷一刷|再往下来一点|往下滚两页|把这块往下滚"
).split("|")
# 说了滚哪一块：认着字找到它
PART = (
    "把那个系列往下拉一下。|右边那个列表往下拉|右边的列表往下滚一点|把右边往下拉一下|右边往下滑|左边的菜单往下滚|左边往下滚一下|评论区往下滑|评论往下翻|把评论区往上拉一点|往下拉一下那个系列|"
    "往下滚右边那个列表|往下翻评论|往下翻聊天记录|聊天记录往上翻|播放列表往下滚|把播放列表往下拉一拉|右侧栏往下滚|左侧边栏往下滑|目录往下翻一点|搜索结果往下拉|弹幕列表往上滚|把推荐列表往下划|"
    "中间那块往下滚|下面那个列表往上拉|把右边那一栏往下拉|视频选集往下翻|把热门广告往下翻|表格往右滚|代码往下滚一点|把右边列表拉到底|评论区拉到最下面|列表翻到最上面|把右边的往下滚两下|"
    "让右边的列表往下滚一点|那个系列再往下拉一点|在右边往下滚一下|右边列表往下滚一屏|消息列表往上滑动|题目往下拉"
).split("|")
# 都不是滚动
NOT = (
    "下拉框|打开下拉框|点下拉菜单|下拉列表|选下拉框第二个|拉黑|拉黑他|把他拉黑|往下拉黑|上一集|下一集|上一个|下一首|往上翻译|往上翻译这一段|翻译一下|翻译这个网页|再往下说|"
    "往下说|再翻翻旧账|往上走去拿那个红色的宝箱|对面打野往下路来了|把窗口往右拉|把窗口往左挪一点|窗口往下移|把音量往上拉|音量往下拉一点|把进度条往右拉|进度条往左拖|把图片往下拖|"
    "把这行往下拉|把第一列往右拉宽|把第一列往右拉|左滑删除|上滑解锁|右滑返回页面|往左滑到桌面|滑到左边的桌面|把滑块往右拉|房价往下拉|股价往下滑|成绩往下滑|往下拖|往上拽|把文件往下拖|"
    "把他往上拉一级|把亮度往下拉一点|往下滚然后点第三个|往下滑，打开第二个|往下拉不动|怎么往下滚|为什么往下滑|不要往下滚|别往下滚了|下划线|下滑线|光标往右走三格|往下翻译这段内容|"
    "把下拉框往下拉|往下走|一直往下滚|往下滑到评论|把菜单往下拉|把表格往右拉|拉一下|翻到第五页|把这张图往下移一点|往左转|往右靠|我往下翻了|老师往下翻了一页|往下排|把这个往右拖|"
    "他往下滑|把左边往右拉|往上报|右滑喜欢|左边的往右挪|上滑返回|往下写"
).split("|")


def line(text, x, y, h=30):
    return ocr.Line([(c, (x + i * h, y, x + i * h + h - 2, y + h)) for i, c in enumerate(text)])


def video_page():
    """视频页：左边是视频和标题（标题里也写着“系列”），右边是播放列表，下面是评论。"""
    out = [line("广告拍摄系列幕后第三期", 200, 200), line("12.3万播放", 200, 250), line("点赞", 200, 1300), line("投币", 400, 1300)]
    out += [line("热门广告/拉片系列", 2100, 420), line("12/58", 2600, 420)]
    out += [line(f"第{i}集怎么拍出高级感", 2100, 500 + i * 70) for i in range(1, 14)]
    return out + [line("评论123", 200, 1450), line("写得真好", 260, 1530), line("学到了", 260, 1600), line("收藏了", 260, 1670)]


class Screen(FakeBackend):
    """右边 2080 往右是一块单独的列表，别处是网页：滚哪块，哪块动。"""

    def __init__(self, lines=None, title="拉片_哔哩哔哩_bilibili", proc="Google Chrome", elements=()):
        self.lines, self.boxes, self.box, self.dead = video_page() if lines is None else lines, {}, None, False
        super().__init__(W, H, platform=Platform.MACOS, process_name=proc, window_title=title, elements=list(elements))
        self._pixels = np.random.default_rng(1).integers(0, 255, (H // 20, W // 20), np.uint8).repeat(20, 0).repeat(20, 1)[..., None].repeat(3, 2)
        self.on_click = None

    def grab(self):
        return self._pixels.copy()

    def front_box(self):
        return (0, 0, W, H)

    def foreground_info(self):
        return self.window_title, self.process_name

    def box_text(self, el):
        return self.boxes.get(el.id)

    def _apply(self, cmd, mode):
        self.log.append(cmd.to_dsl())
        if cmd.has_point:
            self.cursor = (cmd.x, cmd.y)
        if cmd.verb == "scroll" and not self.dead:
            part = np.s_[300:, 2080:] if self.cursor[0] >= 2080 else np.s_[:, :2080]
            self._pixels[part] = np.roll(self._pixels[part], -100 if cmd.direction == "down" else 100, 0)
        if cmd.verb == "click":
            self.box = next((e.id for e in self._elements if e.contains(cmd.x, cmd.y)), None)
            if self.on_click:
                self.on_click(cmd)
        if cmd.verb == "type" and self.box:
            self.boxes[self.box] = self.boxes.get(self.box, "") + cmd.text
        return "ok"

    disabled = False

    def read(self, px, box=None, scale=1):
        l, t, r, b = box or (0, 0, W, H)
        return [x for x in self.lines if l <= (x.box[0] + x.box[2]) / 2 <= r and t <= (x.box[1] + x.box[3]) / 2 <= b]

    def close(self):
        pass


def runner(s, script=()):
    p = FakePlanner(script if callable(script) else list(script) or ['done "不该问模型"\n'])
    r = DesktopRunner(s, planner=p, mode="drive", input_guard_ms=0, max_rounds=8, text_first="page", confirm=lambda *_: True)
    r.aimer.reader = s
    r.page_wait_s = r.look_wait_s = 0.2
    r.look_ahead()
    return r, p


def follow(said):
    return f"近期用户原话（仅作参考，那些已经做过了，不要再做一遍，也不用保持原样）：打开那个视频。重新查看真实屏幕。当前用户要求：{said}"


def scrolls(s):
    return [x.split() for x in s.log if x.startswith("scroll")]


class PhraseTests(unittest.TestCase):
    def route(self, said, proc="Google Chrome", title="拉片_哔哩哔哩"):
        return InstantRouter().route(said, Platform.MACOS, proc, title)

    def test_enough_phrases(self):
        self.assertGreaterEqual(len(set(PLAIN + PART)), 60)
        self.assertGreaterEqual(len(set(NOT)), 40)

    def test_plain(self):
        for said in PLAIN:
            m = self.route(said)
            self.assertTrue(m is not None and m.label.startswith(("scroll-", "page-")) and m.label != "scroll-part", (said, m))

    def test_part(self):
        for said in PART:
            m = self.route(said)
            self.assertTrue(m is not None and m.label == "scroll-part" and (m.where or m.side), (said, m))

    def test_not_scrolling(self):
        for said in NOT:
            m = self.route(said)
            self.assertFalse(m is not None and m.label.startswith(("scroll", "page-")), (said, m))
            self.assertIsNone(roll.roll(said), said)

    def test_way_and_amount(self):
        for said, dsl in (("往上滑动。", "scroll up 5"), ("往下拉一点点", "scroll down 3"), ("往下滚很多", "scroll down 15"), ("多往上滚一点", "scroll up 15"), ("往下滚三下", "scroll down 15"),
                          ("往右滑", "scroll right 5"), ("把那个系列往下拉一下。", "scroll down 5"), ("把右边列表拉到底", "scroll down 50"), ("列表翻到最上面", "scroll up 50"), ("滚动一下", "scroll down 5")):
            self.assertEqual(self.route(said).dsl, [dsl], said)
        self.assertEqual(self.route("往下滚两页").dsl, ["press pagedown"] * 2)

    def test_too_far(self):
        r = InstantRouter()
        self.assertIsNone(r.route("滚过头了", Platform.MACOS, "Google Chrome", ""))
        r.route("往下滚", Platform.MACOS, "Google Chrome", "")
        self.assertEqual(r.route("滚过头了", Platform.MACOS, "Google Chrome", "").dsl, ["scroll up 3"])
        self.assertEqual(r.route("往回一点", Platform.MACOS, "Google Chrome", "").dsl, ["scroll down 3"])


class ScrollTests(unittest.TestCase):
    def test_named_panel_is_scrolled_once_without_the_model(self):
        for said in ("把那个系列往下拉一下。", "右边那个列表往下拉", "播放列表往下滚一点", "把右边往下拉一下", "把热门广告往下翻"):
            s = Screen()
            r, p = runner(s)
            rep = r.run(follow(said))
            self.assertEqual((len(p.requests), len(scrolls(s)), rep.errors), (0, 1, []), said)
            x, y = map(int, scrolls(s)[0][1:3])
            self.assertTrue(x >= 2100 and 420 < y < 1500, (said, x, y))

    def test_next_one_goes_on_in_the_same_panel(self):
        s = Screen()
        r, p = runner(s)
        r.run("把那个系列往下拉一下。")
        for said in (follow("往上滑动。"), "再往上一点", "再来一次"):
            r.run(said)
        self.assertEqual({tuple(x[1:3]) for x in scrolls(s)}, {tuple(scrolls(s)[0][1:3])})
        self.assertEqual([x[3] for x in scrolls(s)], ["down", "up", "up", "up"])
        r.run("页面往下拉")
        self.assertLess(int(scrolls(s)[-1][1]), 2080)      # 说了页面，就不是刚才那一块了
        self.assertEqual(p.requests, [])

    def test_another_page_forgets_the_panel(self):
        s = Screen()
        r, _ = runner(s)
        r.run("把那个系列往下拉一下。")
        s.window_title = "首页_哔哩哔哩"
        r.run("往上滑动。")
        self.assertNotEqual(scrolls(s)[-1][1:3], scrolls(s)[0][1:3])

    def test_same_words_again_still_scroll(self):
        s = Screen()
        r, p = runner(s)
        r.retry = "用户又说了一遍"
        r.run("往下滚一下")
        self.assertEqual((len(p.requests), len(scrolls(s))), (0, 1))

    def test_comments(self):
        s = Screen()
        r, p = runner(s)
        r.run("评论区往下滑")
        self.assertEqual(len(p.requests), 0)
        self.assertLess(int(scrolls(s)[0][1]), 1000)

    def test_at_the_end_it_says_so(self):
        s = Screen()
        s.dead = True
        r, p = runner(s)
        self.assertEqual(r.run("把那个系列往下拉一下。").done, "已经到底了。")
        self.assertEqual((len(p.requests), len(scrolls(s))), (0, 1))

    def test_only_the_model_can_tell_where(self):
        s = Screen(lines=[line("视频标题", 200, 200)])
        r, p = runner(s, ['scroll 850 500 down 5 "拉片系列"\nscroll 850 500 down 5\nscroll 850 500 down 5\n', 'done "滚了"\n'])
        rep = r.run("把那个系列往下拉一下。")
        self.assertEqual((len(p.requests), len(scrolls(s)), rep.errors), (1, 1, []))
        self.assertIsNone(p.requests[0].vision)      # 光看字没用的，第一轮就给截图
        r.run("把那个系列往下拉一下。")
        self.assertEqual((len(p.requests), scrolls(s)[1][1:3]), (1, scrolls(s)[0][1:3]))      # 模型指过一次，再说就不用问了

    def test_model_points_at_a_dead_spot(self):
        s = Screen(lines=[line("视频标题", 200, 200)])
        s.dead = True
        r, p = runner(s, ["scroll 300 500 down 5\n", "scroll 850 500 down 5\n", "scroll 850 500 down 5\n"])
        self.assertEqual(r.run("把那个系列往下拉一下。").done, "滚不动了，像是到头了。")
        self.assertEqual(len(p.requests), 2)
        self.assertIn("scroll 300 500 down 5", " ".join(p.requests[1].history))      # 给它看的是它自己的坐标，不是屏幕像素

    def test_two_alike_are_not_guessed(self):
        s = Screen(lines=[line("甲系列", 200, 300), line("乙系列", 2100, 300)] + [line("内容内容", x, 400 + i * 80) for x in (200, 2100) for i in range(6)])
        r, p = runner(s, ["scroll 850 500 down 5\n"])
        r.run("把那个系列往下拉一下。")
        self.assertEqual((len(p.requests), len(scrolls(s))), (1, 1))

    def test_more_to_do_goes_to_the_model(self):
        s = Screen()
        r, p = runner(s, ["scroll 850 500 down 5\n", "scroll 850 500 down 5\n", 'done "到了。"\n'])
        r.run("把那个系列往下拉，看看有没有第五集")
        self.assertEqual(len(p.requests), 3)


class DoneTests(unittest.TestCase):
    NAME = UIElement(7, "edit", "姓名", (400, 400, 600, 60))
    PHONE = UIElement(8, "edit", "电话", (400, 500, 600, 60))

    def fill(self, said, *script, read=True, title="报名表"):
        s = Screen(lines=[], title=title, elements=[self.NAME, self.PHONE])
        if not read:
            s.box_text = lambda el: None
        r, p = runner(s, script)
        r.text_first, r._form_go = "off", lambda *a, **k: None      # 这里测的是本机没接住、模型来填的时候
        return r.run(said), p, s

    def test_typed_and_read_back_is_enough(self):
        rep, p, s = self.fill("帮我把名字填成夕阳", 'click #7\ntype "夕阳"\n', 'done "填好了。"\n')
        self.assertEqual((len(p.requests), rep.done, s.boxes), (1, "「夕阳」填上了。", {7: "夕阳"}))

    def test_not_read_back_or_not_all_done_looks_again(self):
        self.assertEqual(len(self.fill("帮我把名字填成夕阳", 'click #7\ntype "夕阳"\n', 'done "名字填上了。"\n', read=False)[1].requests), 2)
        for said in ("帮我把名字填成夕阳，电话填123", "把名字填成夕阳然后提交", "把名字填成夕阳再发给老师"):
            self.assertGreaterEqual(len(self.fill(said, 'click #7\ntype "夕阳"\n', 'done "名字填上了。"\n', 'done "名字填上了。"\n')[1].requests), 2, said)
        self.assertGreaterEqual(len(self.fill("帮我把名字填成夕阳", 'click #8\ntype "夕阳"\n', 'done "填上了。"\n', 'done "填上了。"\n')[1].requests), 2)      # 填到电话里去了

    def test_right_words_in_the_wrong_box_are_not_done(self):
        firm, bare = UIElement(9, "edit", "公司名称", (400, 600, 600, 60)), UIElement(5, "edit", "", (400, 800, 600, 60))
        for said, script, rounds in (("名字叫夕阳", 'click #7\ntype "夕阳"\n', 1), ("名字叫夕阳", 'click #9\ntype "夕阳"\n', 2), ("名字叫夕阳", 'click #5\ntype "夕阳"\n', 2),
                                     ("姓名填夕阳公司名称填仓颉", 'click #7\ntype "夕阳"\nclick #9\ntype "仓颉"\n', 1), ("姓名填夕阳公司名称填仓颉", 'click #9\ntype "夕阳"\nclick #7\ntype "仓颉"\n', 2),
                                     ("姓名填夕阳公司名称填仓颉", 'click #7\ntype "夕阳"\n', 2), ("名字不要叫夕阳", 'click #7\ntype "夕阳"\n', 2)):
            r, p = runner(Screen(lines=[], title="报名表", elements=[self.NAME, firm, bare]), [script, 'done "看过了"\n', 'done "看过了"\n'])
            r.text_first, r._form_go = "off", lambda *a, **k: None
            r.run(said)
            self.assertEqual(len(p.requests), rounds, (said, script))

    def press(self, said, *script, label="提交", shows=()):
        s = Screen(lines=[line("两数之和", 200, 200), line(label, 1400, 200)], title="两数之和 - 力扣（LeetCode）")

        def on(cmd):
            s._pixels[1200:1500, 800:2000] = 20
            s.lines = s.lines + list(shows)
        s.on_click = on
        r, p = runner(s, script)
        r.text_first = "off"
        r.keeps_watching = True
        return r.run(said), p, s

    def test_a_button_called_by_its_name(self):
        for said in ("提交", "帮我提交一下。", "提交吧"):
            rep, p, s = self.press(said, 'click 497 120 "提交"\n', "wait 0.1\n", 'done "交上去了。"\n')
            self.assertEqual((len(p.requests), rep.done, len([x for x in s.log if x.startswith("click")])), (1, "点了「提交」。", 1), said)

    def test_a_refusal_on_screen_is_looked_at(self):
        rep, p, _ = self.press("提交", 'click 497 120 "提交"\n', 'done "要先登录才能交。"\n', shows=[line("请先登录", 1200, 1300)])
        self.assertEqual((len(p.requests), rep.done), (2, "要先登录才能交。"))

    def test_words_after_the_click_are_not_waited_for(self):
        s = Screen(lines=[line("推荐视频", 200, 200)], title="哔哩哔哩")
        s.on_click = lambda cmd: setattr(s, "window_title", "第三个的标题_哔哩哔哩")
        r, p = runner(s, ['click 700 300 "怎么拍广告"\n' + "我点的是第一行第三个封面，它的标题是这个，接下来页面会打开。\n" * 40])
        full, seen = p.stream, []

        def slow(req):
            st = full(req)
            gen = st._gen

            def talk():
                for piece in gen:
                    seen.append(piece)
                    if len(seen) > 5:
                        time.sleep(0.02)
                    yield piece
            st._gen = talk()
            return st
        p.stream = slow
        t0 = time.perf_counter()
        rep = r.run("打开第三个视频")
        self.assertEqual((len(p.requests), rep.done, rep.errors), (1, "点开了。", []))
        self.assertLess(time.perf_counter() - t0, 3.0)
        self.assertIsNone(p.requests[0].vision)      # 本机没数清的“第三个”：第一轮就给截图


class OpenOnceTests(unittest.TestCase):
    URL = 'open "https://www.bing.com/search?q=xiranya.cn"\n'

    def opened(self, said, *rounds):
        screen = FakeBackend(elements=[])
        runner = DesktopRunner(screen, planner=FakePlanner(list(rounds)), mode="drive", input_guard_ms=0, max_rounds=6, text_first="off", confirm=lambda *_: True)
        self.addCleanup(runner.close)
        rep = runner.run(said)
        return sum(":open" in x for x in screen.log), rep

    def test_a_page_just_opened_is_not_opened_again(self):
        """真出过：搜索页打开了，模型看的还是旧画面，又开了一遍，多出一个一样的标签页。"""
        n, rep = self.opened("搜一下那个网站的介绍", self.URL, self.URL, 'done "出来了。"\n')
        self.assertEqual((n, rep.done), (1, "出来了。"))
        self.assertEqual(self.opened("搜一下那个网站的介绍", self.URL, "wait 0.1\n" + self.URL, self.URL, 'done "出来了。"\n')[0], 2)      # 看过新画面还坚持：让它开
        self.assertEqual(self.opened("那个网站的介绍再打开一次，开两个", self.URL, self.URL, 'done "好了。"\n')[0], 2)
        self.assertEqual(self.opened("比一下这几家", self.URL, 'open "https://a.cn"\n', self.URL, 'done "好了。"\n')[0], 3)      # 中间去过别处


class ParserTests(unittest.TestCase):
    def one(self, text, size=(2880, 1800), seen=(1800, 1125)):
        p = LineParser(*size, "norm1000", ElementTable([UIElement(4, "list", "列表", (100, 100, 200, 200))]), image_size=seen)
        got = p.parse_all(text + "\n")
        return got[0] if got else None, p.errors

    def test_a_name_after_the_command_does_no_harm(self):
        for text in ('scroll 850 720 up 3 "热门广告/拉片系列"', 'scroll 850 720 "热门广告/拉片系列" up 3', "scroll 850, 720 up 3 格", 'scroll 850,720 up 3'):
            c, errors = self.one(text)
            self.assertEqual((errors, c.direction, c.amount, c.x), ([], "up", 3, 2447), text)
        self.assertEqual(self.one('press enter "发送"')[0].keys, ("enter",))
        self.assertEqual(self.one("scroll #4 down 5")[0].x, 200)
        self.assertEqual(self.one('scroll down 3 "列表"')[0].x, None)
        for text in ("scroll 850 720 up 3 5", "scroll 850 720 up abc", "scroll 850 720", "press enter tab"):
            self.assertIsNone(self.one(text)[0], text)

    def test_screen_pixels_only_when_there_is_no_doubt(self):
        self.assertEqual((lambda c: (c.x, c.y))(self.one("scroll 2447 1349 up 3")[0]), (2447, 1349))
        self.assertEqual((lambda c: (c.x, c.y))(self.one('click 2447 1349 "下一集"')[0]), (2447, 1349))
        for text, seen in (("scroll 1500 900 up 3", (1800, 1125)), ("scroll 2447 1349 up 3", None), ("scroll 2900 900 up 3", (1800, 1125)), ("scroll 2447 -90 up 3", (1800, 1125))):
            c, errors = self.one(text, seen=seen)
            self.assertIsNone(c, text)
            self.assertIn("坐标超出范围", errors[0][1])
        self.assertEqual(self.one("scroll 1500 900 up 3", size=(1600, 1000), seen=(1600, 1000))[0].x, 1500)      # 发的就是原图：两种说法是一回事


class PromptTests(unittest.TestCase):
    def test_asks_for_commands_first_and_did_not_grow(self):
        f = ScreenFrame(W, H, pixels=np.zeros((90, 144, 3), np.uint8), platform=Platform.MACOS)
        user = build_messages(PlanRequest("打开第三个视频", f), vision=False)[1]["content"]
        self.assertTrue(user.endswith("第一个字就写命令。"))
        self.assertLessEqual(len(SYSTEM_PROMPT) + len("\n\n第一个字就写命令。"), 6050)
        self.assertNotIn("第一个字就写命令。", build_messages(PlanRequest("打开第三个视频", f, retry="第一行先输出 think"), vision=False)[1]["content"])


if __name__ == "__main__":
    unittest.main()
