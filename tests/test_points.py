"""他把要点的说全了（换个说法、说了在哪一边、右键、只把鼠标放过去、关掉挡着的那层、往搜索框里打字）：本机认字和控件表就办得了，不问模型。
对不上一字不差的唯一一处，就照旧问。假屏幕、假模型，不联网。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from desktop import spot  # noqa: E402
from desktop.protocol import UIElement  # noqa: E402
from test_quick import H, W, Screen, line, runner  # noqa: E402

TITLE = "某某网 - Google Chrome"


def el(i, role, name, x, y, w=120, h=44, **kw):
    return UIElement(i, role, name, (x, y, w, h), **kw)


BASE = [el(1, "link", "登录", 2400, 200), el(2, "tab", "图片", 500, 400), el(3, "button", "取消", 300, 1200), el(4, "button", "设置", 2700, 200)]
CROSS = el(9, "button", "关闭", 1900, 700, 44, 44)
SEARCH = el(5, "edit", "搜索框", 1200, 200, 600)


def blank(els, **kw):
    """框都空着、读得出来的一屏。"""
    s = Screen([], **{"title": TITLE, "elements": els, **kw})
    s.boxes = {e.id: "" for e in els if e.role == "edit"}
    return s


class PointTests(unittest.TestCase):
    def go(self, said, els=BASE, lines=None, does="page", title=TITLE):
        s = Screen([line(e.name, *e.bounds[:2]) for e in els if e.name != "关闭"] if lines is None else lines, title=title, elements=els)

        def hit(cmd):
            if does == "page":
                s._pixels = 255 - s._pixels
            elif does == "gone":
                s._pixels = s._pixels.copy()
                s._pixels[600:1000, 1000:2000] = 0
                s._elements = [e for e in s._elements if not e.contains(cmd.x, cmd.y)]
        s.on_click = hit
        r, p = runner(s)
        rep = r.run(said)
        return rep, len(p.requests), [x.command for x in rep.results if x.status == "executed"]

    def on(self, cmds, e, how="click", button="left"):
        self.assertEqual([(c.verb, c.button) for c in cmds], [(how, button)])
        self.assertTrue(e.contains(cmds[0].x, cmds[0].y), (cmds[0].x, cmds[0].y))

    def test_any_word_order(self):
        for said in ("登录点一下", "把登录点一下", "那个登录点一下", "点登录那里", "点右上角的登录", "点右上角那个登录", "右上角的登录点一下吧"):
            with self.subTest(said=said):
                rep, asked, cmds = self.go(said)
                self.assertEqual((asked, rep.done), (0, "点了「登录」。"))
                self.on(cmds, BASE[0])

    def test_right_click_and_just_the_mouse(self):
        rep, asked, cmds = self.go("右键点图片")
        self.assertEqual((asked, rep.done), (0, "右键点了「图片」。"))
        self.on(cmds, BASE[1], button="right")
        for said in ("鼠标放到设置上", "鼠标移到设置那里", "悬停在设置上"):
            rep, asked, cmds = self.go(said, does="")
            self.assertEqual((asked, rep.done), (0, "鼠标放到「设置」上了。"), said)
            self.on(cmds, BASE[3], how="move")

    def test_not_sure_it_was_said_to_me_then_nothing_is_pressed(self):
        for said, els in (("点登录", BASE), ("把登录点一下", BASE), ("右键点图片", BASE), ("把弹窗关了", BASE + [CROSS])):
            with self.subTest(said=said):
                s = Screen([line(e.name, *e.bounds[:2]) for e in els if e.name != "关闭"], title=TITLE, elements=els)
                r, p = runner(s)
                r.unsure = True
                rep = r.run(said)
                self.assertEqual([x.command.verb for x in rep.results if x.status == "executed"], [])
                self.assertEqual((rep.route, len(p.requests)), ("held", 0))
                self.assertEqual(rep.extra["held"].verb, "click")

    def test_stop_right_before_the_click(self):
        for said in ("点登录", "把登录点一下"):
            with self.subTest(said=said):
                s = Screen([line(e.name, *e.bounds[:2]) for e in BASE], title=TITLE, elements=BASE)
                r, p = runner(s)
                look = r.read_page
                r.read_page = lambda f: (r.cancel.set(), look(f))[1]      # 正认着字，他喊停了
                rep = r.run(said)
                self.assertTrue(rep.stopped)
                self.assertEqual((len(p.requests), [x for x in rep.results if x.status == "executed"]), (0, []))

    def test_which_side_picks_one_of_two(self):
        two = BASE + [el(6, "button", "取消", 2500, 1200)]
        rep, asked, cmds = self.go("点左边那个取消", two)
        self.assertEqual(asked, 0)
        self.on(cmds, BASE[2])
        rep, asked, cmds = self.go("点右边的取消", two)
        self.on(cmds, two[-1])

    def test_not_exactly_one_is_asked(self):
        two = BASE + [el(6, "button", "取消", 700, 1200)]
        for said, els in (("取消点一下", two), ("点左边那个取消", two), ("点左上角的登录", BASE), ("把注册点一下", BASE), ("点设置旁边的登录", BASE), ("登录点一下", [el(1, "link", "登录后查看更多", 2400, 200)])):
            with self.subTest(said=said):
                rep, asked, cmds = self.go(said, els)
                self.assertEqual((asked, cmds), (1, []))

    def test_vague_or_paying_words_are_not_names(self):
        for said in ("点第二个", "点开那个视频", "点赞", "点立即购买", "把立即付款点一下", "外卖点一下", "点一下图片右边那个", "先点登录再点取消", "别点登录", "登录点一下然后填密码", "光标移到末尾", "鼠标坏了", "快点登录"):
            self.assertIsNone(spot.pointed(said), said)

    def test_ok_is_pressed_only_when_nothing_serious_is_on_screen(self):
        ok = [el(1, "button", "确定", 1500, 900)]
        rep, asked, cmds = self.go("点确定", ok, [line("设置已修改", 1200, 700), line("确定", 1500, 900)])
        self.assertEqual((asked, rep.done), (0, "点了「确定」。"))
        for words in ("要删除这三个文件吗", "支付三百元", "我已阅读许可协议", "发送给所有人"):
            with self.subTest(words=words):
                rep, asked, cmds = self.go("点确定", ok, [line(words, 1200, 700), line("确定", 1500, 900)])
                self.assertEqual((asked, cmds), (1, []))

    def test_next_step_is_a_name(self):
        for word in ("下一步", "下一页"):
            rep, asked, cmds = self.go("点" + word, [el(1, "button", word, 1500, 900)])
            self.assertEqual((asked, rep.done), (0, f"点了「{word}」。"))

    def test_closes_the_layer_in_the_way(self):
        for said in ("把弹窗关了", "关掉这个广告", "关掉弹窗", "点那个叉", "点叉"):
            with self.subTest(said=said):
                rep, asked, cmds = self.go(said, BASE + [CROSS], does="gone")
                self.assertEqual((asked, rep.done), (0, "关掉了。"))
                self.on(cmds, CROSS)

    def test_never_the_window_or_a_guess(self):
        """窗口、标签页上的叉不是弹窗的；有两个小叉分不清；点了还在，不说关掉了。"""
        top, tab = el(9, "button", "关闭", 2800, 20, 44, 44), el(8, "tab", "某某网", 300, 250, 300)
        for els in (BASE + [top], BASE + [tab, el(9, "button", "关闭", 560, 250, 40, 40)], BASE + [CROSS, el(10, "button", "关闭", 900, 1000, 44, 44)], BASE + [el(9, "button", "关闭", 1900, 700, 300, 60)], BASE):
            rep, asked, cmds = self.go("把弹窗关了", els, does="gone")
            self.assertEqual((asked, cmds), (1, []))
        rep, asked, cmds = self.go("把弹窗关了", BASE + [CROSS], does="page")
        self.assertEqual(asked, 1)
        self.assertNotEqual(rep.done, "关掉了。")
        self.assertFalse(spot.closes_layer("把窗口关了"))

    def test_types_into_the_search_box(self):
        s = blank(BASE + [SEARCH])
        r, p = runner(s)
        rep = r.run("在搜索框里输入猫")
        self.assertEqual((len(p.requests), rep.done, s.boxes), (0, "「猫」打上了。", {5: "猫"}))
        s = blank(BASE + [SEARCH])
        apply = s._apply

        def enter(cmd, mode):
            if cmd.verb == "press":
                s.window_title = "猫 - 搜索结果 - Google Chrome"
            return apply(cmd, mode)
        s._apply = enter
        r, p = runner(s)
        rep = r.run("在搜索框里输入猫然后回车")
        self.assertEqual((len(p.requests), rep.done, s.boxes), (0, "搜了「猫」。", {5: "猫"}))

    def test_a_search_box_in_doubt_is_left_to_the_model(self):
        full = blank(BASE + [SEARCH])
        full.boxes[5] = "狗"      # 里面已经有字：是接着写还是换掉，说不准
        for s, said in ((full, "在搜索框里输入猫"), (blank(BASE + [SEARCH, el(6, "edit", "站内搜索", 300, 700, 600)]), "在搜索框里输入猫"),
                        (blank(BASE + [el(5, "edit", "地址和搜索栏", 1200, 20, 600)]), "在搜索框里输入猫"), (blank([SEARCH], title="微信", proc="WeChat"), "在搜索框里输入猫"),
                        (blank(BASE + [SEARCH]), "在搜索框里输入猫然后点第一个")):
            r, p = runner(s)
            r.run(said)
            self.assertEqual(len(p.requests), 1, said)
            self.assertFalse([x for x in s.log if x.startswith(("type", "press"))], said)


if __name__ == "__main__":
    unittest.main()
