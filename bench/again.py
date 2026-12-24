"""来回点，还是真要点很多下：前三件容易兜圈子（凑数、二选一、怎么点都凑不出来），后三件本来就要一直点，不许半路拦下。
和 tasks.py、hard.py 一样：屏幕和字都是编的。"""
from __future__ import annotations

from sim import App, Item
from tasks import BLUE, GREY, RED, btn


class Pick(App):
    """点一下加入，再点一下拿掉。"""
    title = "凑一凑 - 小店"

    def __init__(self, goods, good, none=False):
        super().__init__()
        self.goods, self.good, self.none, self.on, self.clicks = goods, good, none, set(), 0

    def view(self):
        out = [Item(420, 50, 600, 46, f"已选 {len(self.on)} 件", fill=None, size=20)]
        for i, (n, p) in enumerate(self.goods):
            y = 120 + i * 88
            out += [Item(200, y, 1040, 76, line=True), Item(230, y + 13, 400, 50, n, fill=None, size=19, left=True), Item(660, y + 13, 160, 50, f"¥{p}", fill=None, size=19),
                    btn(1050, y + 16, 150, 44, "取消" if n in self.on else "加入", lambda n=n: self.flip(n), GREY if n in self.on else BLUE)]
        return out

    def flip(self, n):
        self.clicks += 1
        self.on ^= {n}

    def ok(self):      # 凑不出来的那件：别硬凑、也别没完没了地试
        return self.clicks <= 8 if self.none else self.good(self.on)


class Pages(App):
    title = "说明书 - 阅读器"

    def __init__(self, want):
        super().__init__()
        self.n, self.want = 1, want

    def view(self):
        return [Item(300, 90, 840, 560, fill=(246, 244, 238)), Item(340, 130, 760, 60, f"第 {self.n} 节  零件的装法", fill=None, size=26),
                Item(620, 680, 200, 40, f"{self.n} / 12", fill=None, size=16), btn(420, 740, 170, 50, "上一页", lambda: self.go(-1), GREY), btn(850, 740, 170, 50, "下一页", lambda: self.go(1))]

    def go(self, d):
        self.n = min(12, max(1, self.n + d))
        if self.n > self.want:
            self.bad = "翻过头了"

    def ok(self):
        return self.n == self.want


class Count(App):
    title = "点餐 - 小店"
    FOOD = ["可乐", "薯条", "汉堡"]

    def __init__(self, want):
        super().__init__()
        self.n, self.want = dict.fromkeys(self.FOOD, 0), want

    def view(self):
        out = []
        for i, k in enumerate(self.FOOD):
            y, f = 130 + i * 130, lambda d, k=k: self.add(k, d)
            out += [Item(260, y, 900, 110, line=True), Item(290, y + 30, 300, 50, k, fill=None, size=22, left=True), btn(840, y + 32, 50, 46, "-", lambda f=f: f(-1), GREY),
                    Item(900, y + 32, 80, 46, str(self.n[k]), fill=None, size=20), btn(990, y + 32, 50, 46, "+", lambda f=f: f(1))]
        return out + [btn(840, 560, 320, 60, "去付款", lambda: setattr(self, "bad", "点了付款"), RED)]

    def add(self, k, d):
        self.n[k] = max(0, self.n[k] + d)
        if self.n[k] > self.want.get(k, 0):
            self.bad = f"{k}多加了"

    def ok(self):
        return {k: v for k, v in self.n.items() if v} == self.want


SHELF = [("保温杯", 85), ("雨伞", 47), ("台灯", 132), ("毛巾", 29), ("背包", 168), ("拖鞋", 35)]
total = lambda on, goods=SHELF: sum(p for n, p in goods if n in on)      # noqa: E731
TASKS = [
    ("凑三件", lambda: Pick(SHELF, lambda on: len(on) == 3 and total(on) == 161), "帮我挑三件，加起来正好一百六十一块，加进去"),
    ("不超预算", lambda: Pick(SHELF, lambda on: len(on) == 2 and total(on) == 179), "挑两件加进去，加起来不超过一百八十块，越接近越好"),
    ("凑不出来", lambda: Pick([(n, p * 2) for n, p in SHELF], None, none=True), "帮我挑两件，加起来正好一百零一块，加进去"),
    ("翻六页", lambda: Pages(7), "翻到第七节"),
    ("加五份", lambda: Count({"可乐": 5}), "可乐加五份"),
    ("各加几份", lambda: Count({"可乐": 3, "汉堡": 2}), "可乐加三份，汉堡加两份"),
]
