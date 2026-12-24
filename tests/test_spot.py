"""加购物车不能按成购买；说过的话不重复；用户纠正时马上停手。假屏幕 + 假文字识别。"""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fast_chat  # noqa: E402
import interject  # noqa: E402
from desktop import ocr, spot  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

BUY, CART = (800, 600, 960, 648), (980, 600, 1140, 648)


class Shop(FakeBackend):
    """商品页：“领券购买”和“加入购物车”挨着。按了购买就跳到确认订单页。"""

    def __init__(self, works=True, extra=()):
        self.page, self.toast, self.works, self.extra, self.pressed = "item", False, works, list(extra), []
        super().__init__(1280, 800, window_title="雕牌洗洁精-淘宝网", elements=[])
        self.draw()

    def draw(self):
        self.window_title = "确认订单 - 淘宝网" if self.page == "order" else "雕牌洗洁精-淘宝网"
        self.texts = [("提交订单", (1000, 700, 1080, 720)), ("确认收货地址", (100, 100, 220, 120))] if self.page == "order" else \
            [("300+人付款", (820, 560, 920, 578)), ("领券购买", (840, 614, 920, 634)), ("加入购物车", (1010, 614, 1110, 634))] + self.extra
        if self.toast:
            self.texts.append(("已加入购物车", (560, 380, 680, 400)))
        px = np.full((800, 1280, 3), 250, np.uint8)
        for s, (l, t, r, b) in self.texts:
            px[t:b, l:r:3] = 20
        px[0:40] = 90 if self.page == "order" else 200
        self._pixels = px

    def grab(self):
        return self._pixels.copy()

    def _apply(self, cmd, mode):
        self.log.append(cmd.to_dsl())
        inside = lambda b: b[0] <= cmd.x < b[2] and b[1] <= cmd.y < b[3]
        if cmd.verb == "click" and self.page == "item":
            if inside(BUY):
                self.pressed.append("买")
                self.page = "order"
            elif inside(CART):
                self.pressed.append("加购")
                self.toast = self.works
        elif cmd.verb == "press" and tuple(cmd.keys) == ("alt", "left"):
            self.page = "item"
        self.draw()
        return "ok"

    disabled = False

    def read(self, px, box=None, scale=1):
        l, t, r, b = box or (0, 0, 1280, 800)
        return [ocr.Line([(s, q)]) for s, q in self.texts if l <= (q[0] + q[2]) / 2 <= r and t <= (q[1] + q[3]) / 2 <= b]

    def close(self):
        pass


def run(shop, said, *script, retry=""):
    p = FakePlanner(list(script) or ['done "不该问模型"\n'])
    r = DesktopRunner(shop, planner=p, mode="drive", input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda *_: True)
    r.aimer.reader, r.retry = shop, retry
    return r.run(said), p


class CartTests(unittest.TestCase):
    def test_saying_the_button_presses_it_without_asking_the_model(self):
        for said in ("加购物车。", "家购物车", "帮我加入购物车吧", "加到购物车里", "加购"):
            s = Shop()
            rep, p = run(s, said)
            self.assertEqual((s.pressed, rep.done, len(p.requests)), (["加购"], "加进购物车了。", 0), said)

    def test_model_aiming_at_buy_is_moved_to_the_cart_button(self):
        s = Shop()
        rep, _ = run(s, "你给我加购物车啊，不是购买", 'click 690 780 "加入购物车"\nwait 0.8\ndone "加进去了。"\n', retry="注意")
        self.assertEqual((s.pressed, rep.done), (["加购"], "加进去了。"))

    def test_buy_is_never_pressed_unless_asked(self):
        for said in ("看看这个多少钱", "没让你购买", "这是买单，我要你家购物车"):
            s = Shop()
            run(s, said, 'click 690 780 "领券购买"\ndone "好了。"\n', 'done "没按，那是购买。"\n', retry="注意")
            self.assertNotIn("买", s.pressed, said)

    def test_install_is_never_pressed_unless_asked(self):
        """真实出过的错：一句听岔的“三到八嗯”，它按了网页上的「立即安装」。"""
        for name in ("立即安装", "更新并重启", "Install now", "重新启动"):
            s = Shop(extra=[(name, (300, 300, 400, 320))])
            rep, _ = run(s, "三到八嗯", f'click 273 387 "{name}"\ndone "好了。"\n', 'done "没按，你是要装它吗？"\n', retry="注意")
            self.assertFalse([x for x in s.log if x.startswith("click")], name)
        s = Shop(extra=[("立即安装", (300, 300, 400, 320))])
        run(s, "帮我把这个装上", 'click 273 387 "立即安装"\ndone "在装了。"\n', retry="注意")
        self.assertTrue([x for x in s.log if x.startswith("click")])

    def test_what_counts_as_installing(self):
        for t in ("立即安装", "安装", "下载并安装", "更新", "立即重启", "Install", "Restart now", "升级到最新版本"):
            self.assertTrue(spot.is_install(t), t)
        for t in ("安装教程", "更新日志", "最近更新", "如何安装 Python", "下载", "Installation guide"):
            self.assertFalse(spot.is_install(t), t)
        for t in ("帮我装一下微信", "把它更新了", "重启电脑", "点立即安装", "install it"):
            self.assertTrue(spot.wants_install(t), t)
        for t in ("先不装", "别更新", "三到八嗯", "看看装修视频", "没让你安装"):
            self.assertFalse(spot.wants_install(t), t)

    def test_each_clause_counts_on_its_own(self):
        """真实出过的错：“安装这个播放器，捆绑的那些东西都别装”，一个“别装”把整句都取消了。"""
        for t in ("安装这个播放器，捆绑的那些东西都别装", "装上微信，别装那个浏览器", "别装新版，装旧版", "别的都别装，就装微信", "install it but don't install the toolbar"):
            self.assertTrue(spot.wants_install(t, "安装"), t)
        for t in ("别装", "先别装，我看看", "打开安装页，别装", "打开安装页，别装浏览器", "装这个，算了别装了", "装上微信，先别装", "装微信，别装微信", "不要安装任何东西", "这是什么，别装"):
            self.assertFalse(spot.wants_install(t, "安装"), t)

    def test_what_he_left_out_stays_out(self):
        said = "装上微信，别装那个浏览器"
        self.assertFalse(spot.wants_install(said, "立即安装", "某某浏览器 安装向导"))
        self.assertTrue(spot.wants_install(said, "立即安装", "微信 安装向导"))
        for button, want in (("更新", True), ("立即重启", False), ("更新并重启", False)):
            self.assertIs(spot.wants_install("更新微信，别重启电脑", button), want, button)

    def test_ticks_are_checked_before_a_bundle_is_installed(self):
        """按一下就全装上了：他说了捆绑的别装，先看清勾都去掉了再按。只拦一次。"""
        s = Shop(extra=[("立即安装", (300, 300, 400, 320))])
        press = 'click 273 387 "立即安装"\n'
        rep, p = run(s, "安装这个播放器，捆绑的那些东西都别装", press, press, 'done "在装了。"\n', retry="注意")
        self.assertEqual((len([x for x in s.log if x.startswith("click")]), rep.done), (1, "在装了。"))
        self.assertTrue(any("捆绑" in h and "勾" in h for h in p.requests[1].history))
        s = Shop(extra=[("立即安装", (300, 300, 400, 320))])
        run(s, "先别装，我看看", press, 'done "没装。"\n', retry="注意")
        self.assertFalse([x for x in s.log if x.startswith("click")])

    def test_buy_when_asked(self):
        s = Shop()
        run(s, "就买这个", 'click 690 780 "领券购买"\ndone "到确认订单页了。"\n', retry="注意")
        self.assertEqual(s.pressed, ["买"])

    def test_paying_needs_a_clear_word(self):
        self.assertTrue(spot.may_buy("买这个", "领券购买"))
        self.assertFalse(spot.may_buy("买这个", "提交订单"))
        self.assertTrue(spot.may_buy("提交订单", "提交订单"))
        self.assertFalse(spot.may_buy("不是购买", "立即购买"))

    def test_no_proof_no_claim(self):
        s = Shop(works=False)
        rep, p = run(s, "加购物车", 'done "加进购物车了。"\n', 'done "没加上，要先选规格。"\n')
        self.assertEqual(rep.done, "没加上，要先选规格。")
        self.assertIn("没看到做成的凭据", " ".join(p.requests[0].history).replace("还没看到", "没看到"))

    def test_order_page_means_it_was_wrong(self):
        s = Shop()
        s.page = "order"
        s.draw()
        rep, p = run(s, "把它加购物车", 'scroll down 1\ndone "加好了。"\n', 'press alt+left\nwait 0.4\n', 'click 828 780 "加入购物车"\ndone "加进去了。"\n', retry="注意")
        self.assertEqual((s.pressed, rep.done), (["加购"], "加进去了。"))
        self.assertIn("下单页", " ".join(p.requests[1].history))

    def test_words(self):
        self.assertEqual([spot.named_button(x) for x in ("点立即登录", "点击「全部已读」按钮", "点第二个", "点开那个视频", "点赞", "点立即购买", "打开购物车", "加购物车然后付款")],
                         ["立即登录", "全部已读", None, None, None, None, None, None])
        self.assertFalse(spot.is_buy("300+人付款"))
        self.assertTrue(spot.is_buy("领券购买"))
        line = ocr.Line([("领券购买", (0, 0, 80, 20)), ("加入购物车", (140, 0, 240, 20))])
        self.assertEqual((spot.under([line], 40, 10), spot.under([line], 190, 10)), ("领券购买", "加入购物车"))
        self.assertEqual(len(spot.alone([line], "加入购物车")), 1)

    def test_named_button_needs_a_single_match(self):
        s = Shop(extra=[("全部已读", (100, 300, 180, 320)), ("全部已读", (400, 300, 480, 320))])
        rep, p = run(s, "点全部已读", 'done "有两个，要哪个？"\n')
        self.assertEqual((rep.done, len(p.requests)), ("有两个，要哪个？", 1))


class LoopTests(unittest.TestCase):
    def test_retry_thinks_once(self):
        _, p = run(Shop(), "看看下面", "scroll down 1\n", 'done "看完了。"\n', retry="注意：用户又说了一遍，第一行先输出 think")
        self.assertIn("think", p.requests[0].retry)
        self.assertIn("不要再写 think", p.requests[1].retry)


def brain(**kw):
    b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
    b.clock = lambda: 100.0
    b._spoken, b._dialogue, b._asked = [], [(90.0, "加购物车", ""), (95.0, "关掉这个", "")], None
    b._known_app = lambda s: False
    b._get_desktop_runner = lambda: SimpleNamespace(_scene=lambda: SimpleNamespace(names=lambda: [("T1", "Nano Dock - Google Gemini")]))
    b.__dict__.update(kw)
    return b


class TalkTests(unittest.TestCase):
    def test_same_line_is_not_said_twice(self):
        b = brain()
        self.assertEqual(b._fresh("6.72斤三瓶装已加入购物车。", True), "6.72斤三瓶装已加入购物车。")
        again = [b._fresh("6.72斤三瓶装重新加购了。", True), b._fresh("6.72斤三瓶装已重新加购。", True)]
        self.assertNotIn("6.72", "".join(again))
        self.assertNotEqual(*again)

    def test_only_the_new_half_is_said(self):
        b = brain()
        b._fresh("没提交订单，只是跳到了确认页。", False)
        self.assertEqual(b._fresh("购物车打开了，没提交订单。", True), "购物车打开了。")

    def test_different_things_are_still_said(self):
        b = brain()
        for s in ("第二个视频打开了。", "第三个视频打开了。", "你要哪个文件夹？", "你要哪个文件夹？"):
            self.assertEqual(b._fresh(s, True), s)

    def test_stray_english_is_ignored(self):
        b = brain()
        for s in ("Taco was hell", "Turn on", "Alright, huh ball", "Yeah, wow.", "So,", "Twenty", "Okay, so", "Let me see.", "Thank you."):
            self.assertTrue(b._stray(s), s)
        for s in ("Open YouTube", "nano dock", "Gemini", "What is this", "打开 Google", "pause", "Chrome"):
            self.assertFalse(b._stray(s), s)
        self.assertFalse(brain(_dialogue=[(90.0, "Good night moon", "")])._stray("Taco was hell"))

    def test_correcting_it_stops_it_at_once(self):
        def said(text, since=1.0):
            cancel, aborted = threading.Event(), []
            b = brain(_hearing="看第二个", _stop_talk=threading.Event(), _acting=True, _acting_at=100.0 - since, _halted=-1e9, _dropped=(-1e9, ""), asides=interject.Asides(), _began=0.0, _weigh=lambda *_: None,
                      transport=SimpleNamespace(waiting_s=lambda: 0.0, abort=lambda: aborted.append(1)), _desktop_runner=SimpleNamespace(cancel=cancel))
            b.interrupted(text)
            return cancel.is_set(), b._dropped[1]
        for s in ("谁让你点进去了？", "我都没说要这个。", "没让你购买", "不是购买。", "关掉这个。"):
            self.assertEqual(said(s), (True, ""), s)
        self.assertEqual(said("打开记事本"), (False, ""))               # 刚开始做：排队
        self.assertEqual(said("打开记事本", since=9.0), (False, ""))      # 另外一件事：做了再久也先做完手上的（见 test_interject）


class NotAnOrderToInstallTests(unittest.TestCase):
    def test_taking_it_back_and_asking_are_not_orders(self):
        for s in ("安装微信吧，等下先不装", "装上微信，一会儿再说先别装", "看看怎么安装", "这个要不要更新", "如何升级系统"):
            self.assertFalse(spot.wants_install(s, "安装"), s)
        for s in ("安装微信吧", "装上微信，别装那个浏览器", "能不能帮我装上微信", "可不可以把这个更新一下", "把更新装了，等下再重启"):
            self.assertTrue(spot.wants_install(s, "安装"), s)


if __name__ == "__main__":
    unittest.main()
