"""排序只点一次且核对方向、打开最便宜的、在眼前的网站里搜。假屏幕，不联网。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop import apps, everyday, instant, page, sites, spot  # noqa: E402
from tests.test_page import H, TITLES, W, Screen, frame, line, runner, shop  # noqa: E402

PRICES = [32.9, 12.9, 45, 18.8, 9.9, 24.9, 21.9, 30.9]


def goods(order=range(8), prices=PRICES, dot="."):
    out = [line("综合", 20, 70), line("销量", 90, 70), line("价格", 160, 70)]
    for n, i in enumerate(order):
        x, y = 30 + n % 4 * 330, 360 + n // 4 * 380
        out += [line(TITLES[i], x, y), line(f"¥{prices[i]:.1f}".replace(".", dot), x, y + 34)]
    return out


class Shop(Screen):
    """点“价格”先从低到高、再点反过来；点“销量”倒过来排。frozen：点了只变颜色，顺序不动。"""

    def __init__(self, frozen=False):
        super().__init__(goods(), opens=False)
        self.up, self.frozen, self.clicks = False, frozen, []

    def _apply(self, cmd, mode):
        if cmd.verb == "click":
            self.clicks.append((cmd.x, cmd.y))
            self._pixels[60:400] = 40 + 60 * (len(self.clicks) % 3)
            if not self.frozen and cmd.y < 100:
                if cmd.x > 150:
                    self.up = not self.up
                    self.lines = goods(sorted(range(8), key=lambda i: PRICES[i] if self.up else -PRICES[i]))
                else:
                    self.lines = goods(range(7, -1, -1))
        return "ok"


class SortTests(unittest.TestCase):
    def test_what_counts_as_sorting(self):
        for said, want in (("按销量排一下", ("销量", "")), ("按价格排一下。", ("价格", "")), ("价格从低到高排", ("价格", "up")), ("帮我把价格从高到低", ("价格", "down")),
                           ("按价钱排序", ("价格", "")), ("销量优先", ("销量", "")), ("按照价格从便宜到贵排", ("价格", "up"))):
            self.assertEqual(spot.sort_key(said), want, said)
        for said in ("价格", "价格多少", "销量最高的打开", "按销量排一下然后打开第一个", "排一下座位", "这个价格怎么样"):
            self.assertIsNone(spot.sort_key(said), said)

    def test_one_click_without_the_model(self):
        for said, done in (("按销量排一下", "按销量排好了。"), ("按价格排一下", "按价格排好了，从低到高。"), ("价格从低到高排", "按价格排好了，从低到高。")):
            s = Shop()
            r, p = runner(s)
            rep = r.run(said)
            self.assertEqual((rep.done, len(s.clicks), len(p.requests)), (done, 1, 0), said)

    def test_the_other_way_round_takes_two(self):
        s = Shop()
        r, p = runner(s)
        self.assertEqual((r.run("价格从高到低").done, len(s.clicks), len(p.requests)), ("按价格排好了，从高到低。", 2, 0))

    def test_order_did_not_change_so_it_does_not_claim(self):
        s = Shop(frozen=True)
        r, p = runner(s, 'done "没排成，这页好像不能排。"\n')
        self.assertEqual((r.run("按价格排一下").done, len(s.clicks)), ("没排成，这页好像不能排。", 1))
        self.assertTrue(any("再点一次会反过来" in h for h in p.requests[0].history))

    def test_the_model_may_not_undo_its_own_click(self):
        at = f'click {180 * 1000 // W} {80 * 1000 // H + 1} "价格"\n'
        for said, clicks in (("便宜的放前面", 1), ("便宜的放前面，再点一次价格", 2)):
            s = Shop()
            r, p = runner(s, at, at + 'wait 0.1\ndone "好了。"\n', 'done "便宜的在前面了。"\n')
            rep = r.run(said)
            self.assertEqual(len(s.clicks), clicks, said)
            self.assertTrue(rep.done, said)

    def test_it_may_insist_after_looking_again(self):
        at = f'click {180 * 1000 // W} {80 * 1000 // H + 1} "价格"\n'
        s = Shop()
        r, _ = runner(s, at, at, at, 'done "贵的在前面了。"\n')
        self.assertEqual((r.run("贵的放前面").done, len(s.clicks)), ("贵的在前面了。", 2))


class CheapestTests(unittest.TestCase):
    def test_price_is_not_glued_to_the_sales_count(self):
        ln = line("¥9.9", 30, 400)
        ln2 = line("300+人付款", 30 + 4 * 20 + 16, 400)
        ln.words.extend(ln2.words)
        self.assertEqual(page.split([ln])[0].text, "¥9.9 300+人付款")

    def test_price(self):
        for text, want in (("¥9·9 300+人付款", 9.9), ("¥18，8 1200+人付款", 18.8), ("￥1,299 旗舰店", 1299), ("¥1,299.50", 1299.5), ("¥45", 45), ("¥1.2万", None), ("旗舰店", None)):
            self.assertEqual(page.price(page.Item("x", text, (0, 0))), want, text)

    def test_opens_the_right_one_without_the_model(self):
        for said, title, done in (("打开最便宜的那个", TITLES[4], "这一屏里最便宜的打开了，9.9块。"), ("点开最贵的", TITLES[2], "这一屏里最贵的打开了，45块。")):
            s = Screen(goods(dot="·"))
            r, p = runner(s)
            self.assertEqual(r.page.extreme(said)[0].title, title)
            self.assertEqual((r.run(said).done, len(p.requests), len(s.log)), (done, 0, 1), said)

    def test_not_sure_so_it_asks_the_model(self):
        lines = [x for x in goods() if x.text != "¥24.9"]
        self.assertIsNone(page.analyze(frame(Screen()), lines).extreme("打开最便宜的那个"))      # 有一格没认出价钱
        self.assertIsNone(page.analyze(frame(Screen()), goods(prices=[9.9] * 8)).extreme("打开最便宜的那个"))
        for said in ("最便宜的多少钱", "打开最便宜的手帕纸", "打开最便宜的然后加购物车"):
            self.assertIsNone(page.analyze(frame(Screen()), goods()).extreme(said), said)


class SearchHereTests(unittest.TestCase):
    def test_site_from_search_and_shop_titles(self):
        for title, name in (("纸巾_淘宝搜索 - Tabbit", "淘宝"), ("雕牌洗洁精-淘宝网 - Google Chrome", "淘宝"), ("纸巾 - 商品搜索 - 京东", "京东"), ("京东(JD.COM)-正品低价、品质保障", "京东"),
                            ("猫 - 小红书搜索", "小红书"), ("纸巾_百度搜索", "百度"), ("如何评价淘宝搜索 - 知乎", "知乎")):
            self.assertEqual(sites.of_title(title).names[0], name, title)
        for title in ("新标签页 - Tabbit", "纸巾 - 搜索", "网", "校园网 - 首页"):
            self.assertIsNone(sites.of_title(title), title)

    def test_goods_here_questions_on_the_web(self):
        here = sites.of_title("纸巾_淘宝搜索")
        self.assertTrue(everyday.web_search("帮我搜一下牙膏", here, True)[0].startswith("https://s.taobao.com/search"))
        for q in ("帮我搜一下明天天气", "搜一下量子计算是什么意思"):
            self.assertTrue(everyday.web_search(q, here, True)[0].startswith("https://www.bing.com"), q)
        for q in ("搜索xiranya.cn", "搜索 xiranya.cn", "百度xiranya.cn", "帮我搜一下github.com/a"):      # 网址不在淘宝里搜，“搜索”两个字也不会混进网址
            for front in ((here, True), (None, False)):
                self.assertRegex(everyday.web_search(q, *front)[0], r"^https://www\.(?:bing|baidu)\.com/\S+=(?:xiranya\.cn|github\.com%2Fa)$", q)
        go = lambda t, p="CangjieVoice": (m := instant.InstantRouter().route(t, process_name=p)) and m.dsl[0]  # noqa: E731
        for q in ("搜索xiranya", "打开搜索xiranya"):      # 正在我自己的输入框里打字，也照样去搜
            self.assertEqual(go(q), 'open "https://www.bing.com/search?q=xiranya"', q)
        self.assertIsNone(go("搜索xiranya", "Finder"))
        for q in ("访问xiranya.cn", "打开xiranya.cn", "去 xiranya.cn"):
            self.assertEqual(go(q), 'open "https://xiranya.cn"', q)
        self.assertFalse(apps.is_domain("搜索xiranya.cn"))
        self.assertIsNone(go("搜索西雅亚点 C N"))      # 念的是网址、又对不上记着的：不照字面搜，交给模型想
        self.assertTrue(everyday.web_search("在淘宝搜天气瓶", here, True)[0].startswith("https://s.taobao.com"))


if __name__ == "__main__":
    unittest.main()
