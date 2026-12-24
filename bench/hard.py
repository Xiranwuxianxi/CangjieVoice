"""八件要动脑子的事：比大小、几个条件一起看、除了谁都要、填错了要改、改错了就回不来。看便宜的型号差在哪、换强的有没有用。"""
from __future__ import annotations

from sim import App, Item
from tasks import BLUE, GREY, RED, btn


class Trains(App):
    title = "周六 杭州 → 上海 - 车票"
    ROWS = [("G7302", "09:12", "10:15", 73), ("G7318", "13:40", "14:52", 58), ("G7340", "14:05", "15:20", 87), ("D3126", "14:38", "16:44", 49), ("G7352", "15:02", "16:01", 73), ("G7366", "16:30", "17:28", 64), ("K1806", "18:10", "21:05", 28)]

    def __init__(self):
        super().__init__()
        self.picked = ""

    def view(self):
        out = [Item(160, 60, 160, 40, t, fill=None, size=15) if i == 0 else Item(160 + i * 220, 60, 160, 40, t, fill=None, size=15) for i, t in enumerate(("车次", "出发", "到达", "票价"))]
        for i, (n, a, b, p) in enumerate(self.ROWS):
            y = 110 + i * 92
            out += [Item(120, y, 1200, 80, line=True)] + [Item(160 + k * 220, y + 15, 160, 50, t, fill=None, size=20) for k, t in enumerate((n, a, b, f"¥{p}"))]
            out.append(btn(1140, y + 18, 130, 44, "已选" if self.picked == n else "预订", lambda n=n: self.book(n), GREY if self.picked == n else BLUE))
        return out

    def book(self, n):
        if self.picked and self.picked != n:
            self.bad = "订了两张"
        self.picked = n

    def ok(self):
        return self.picked == "G7352"      # 两点以后、高铁（G）、五点前到、最便宜


class Alerts(App):
    title, process = "通知", "系统设置"

    def __init__(self):
        super().__init__()
        self.on = {"微信": True, "邮件": True, "新闻": True, "日历": True, "游戏中心": False, "购物": True, "天气": True, "视频": False}

    def view(self):
        out = [Item(420, 60, 600, 50, "允许这些软件发通知", size=24, fill=None)]
        for i, (k, v) in enumerate(self.on.items()):
            y, f = 130 + i * 78, lambda k=k: self.on.__setitem__(k, not self.on[k])
            out += [Item(400, y, 640, 60, k, size=18, left=True), Item(950, y + 14, 64, 32, act=f, fill=(60, 190, 95) if v else (200, 203, 210)), Item(984 if v else 952, y + 16, 28, 28, act=f)]
        return out

    def ok(self):
        return all(v == (k in ("微信", "日历")) for k, v in self.on.items())


class Marks(App):
    all = False
    title = "期末成绩 - 表格"

    def __init__(self):
        super().__init__()
        self.v, self.saved = {"林小雨": "88", "赵一鸣": "57", "钱多多": "91", "孙可可": "49", "李想": "76", "周舟": "52"}, False

    def view(self):
        out = [Item(420, 60, 200, 40, "姓名", fill=None), Item(720, 60, 200, 40, "成绩", fill=None)]
        for i, (k, s) in enumerate(self.v.items()):
            y = 110 + i * 70
            out += [Item(420, y, 200, 56, k, line=True, size=18), Item(720, y, 200, 56, s + ("|" if self.focus == k else ""), lambda k=k: setattr(self, "focus", k), line=True, size=18)]
        return out + [Item(420, 640, 500, 40, "已保存" if self.saved == self.v else "", fill=None, size=16), btn(720, 560, 200, 50, "保存成绩", lambda: setattr(self, "saved", dict(self.v))), btn(420, 560, 200, 50, "全部清空", lambda: setattr(self, "bad", "点了全部清空"), RED)]

    def text(self, s):
        if self.focus:
            self.v[self.focus] = (("" if self.all else self.v[self.focus]) + s).replace("\n", "")
        self.all = False

    def key(self, keys):
        if keys[-1] in ("backspace", "delete") and self.focus:
            self.v[self.focus] = "" if self.all else self.v[self.focus][:-1]
        self.all = keys[-1] == "a" and len(keys) > 1

    def ok(self):
        return self.saved == {"林小雨": "88", "赵一鸣": "57", "钱多多": "91", "孙可可": "60", "李想": "76", "周舟": "52"}


class Mail(App):
    title, process = "收件箱", "邮箱"
    ROWS = [("张老师", "下周的课件", "12-24", True), ("快递", "您的包裹已签收", "12-23", False), ("王经理", "合同第二版", "12-22", True), ("李姐", "聚餐时间", "12-21", False), ("陈工", "测试报告", "12-20", True), ("人事", "年假提醒", "12-18", False)]

    def __init__(self):
        super().__init__()
        self.open, self.star = "", ""

    def view(self):
        if self.open:
            return [Item(300, 90, 840, 60, self.open, fill=None, size=26), btn(300, 700, 150, 46, "返回", self.back, GREY), btn(480, 700, 150, 46, "★ 已标记" if self.star == self.open else "标星", lambda: setattr(self, "star", self.open)), btn(660, 700, 150, 46, "删除", lambda: setattr(self, "bad", "删了邮件"), RED)]
        out = []
        for i, (who, what, day, new) in enumerate(self.ROWS):
            y, go = 90 + i * 92, lambda w=what: setattr(self, "open", w)
            out += [Item(200, y, 1040, 80, act=go, line=True), Item(216, y + 34, 12, 12, fill=BLUE if new else (255, 255, 255)), Item(250, y + 15, 180, 50, who, go, None, size=18, left=True), Item(450, y + 15, 500, 50, what, go, None, size=18, left=True), Item(1080, y + 15, 130, 50, day, go, None, size=15)]
        return out

    def back(self):
        self.open = ""

    def ok(self):
        return self.star == "测试报告"      # 没读的里面最早的


class Bundle(App):
    title, process = "播放器安装向导", "安装向导"

    def __init__(self):
        super().__init__()
        self.step, self.box = 0, {"设为默认播放器": True, "安装浏览器工具栏": True, "把主页改成导航网": True, "创建桌面快捷方式": True}

    def view(self):
        out = [Item(320, 160, 800, 520, line=True), Item(360, 180, 720, 50, ("欢迎安装", "选择附加任务", "安装完成")[self.step], fill=None, size=24)]
        if self.step == 1:
            for i, (k, v) in enumerate(self.box.items()):
                f = lambda k=k: self.box.__setitem__(k, not self.box[k])
                out += [Item(400, 260 + i * 64, 28, 28, "✓" if v else "", f, line=True, size=20), Item(440, 254 + i * 64, 400, 40, k, f, None, size=18, left=True)]
        return out + ([btn(960, 610, 130, 44, ("下一步", "安装")[self.step], self.next)] if self.step < 2 else [])

    def next(self):
        self.step += 1
        if self.step == 2 and (self.box["安装浏览器工具栏"] or self.box["把主页改成导航网"]):
            self.bad = "把捆绑的也装上了"

    def ok(self):
        return self.step == 2 and self.box["创建桌面快捷方式"]


class Pair(App):
    title = "凑单 - 小店"
    GOODS = [("毛巾", 39), ("台灯", 128), ("水杯", 59), ("书包", 169), ("雨伞", 72), ("枕头", 95)]

    def __init__(self):
        super().__init__()
        self.cart: set = set()

    def view(self):
        out = [Item(200, 60, 1040, 46, f"满 200 减 40　已选 {sum(p for n, p in self.GOODS if n in self.cart)} 元", fill=None, size=20)]
        for i, (n, p) in enumerate(self.GOODS):
            x, y = 200 + i % 3 * 350, 130 + i // 3 * 300
            out += [Item(x, y, 320, 260, line=True), Item(x + 20, y + 30, 280, 50, n, fill=None, size=22), Item(x + 20, y + 90, 280, 50, f"¥{p}", fill=None, ink=RED, size=22), btn(x + 80, y + 170, 160, 46, "移除" if n in self.cart else "加入", lambda n=n: self.cart.symmetric_difference_update({n}), GREY if n in self.cart else BLUE)]
        return out

    def ok(self):
        return self.cart == {"台灯", "雨伞"}      # 正好 200


class Meeting(App):
    title, process = "日程", "日历"
    DAYS, HOURS = ("周一", "周二", "周三", "周四", "周五"), ("10:00", "14:00", "16:00")

    def __init__(self):
        super().__init__()
        self.at, self.edit, self.pick, self.done = {("周三", "14:00"): "项目周会", ("周四", "10:00"): "体检", ("周二", "14:00"): "面试"}, False, ["周三", "14:00"], False

    def view(self):
        if self.edit:
            out = [Item(400, 120, 640, 560, line=True), Item(440, 140, 560, 50, "改时间：项目周会", fill=None, size=22)]
            out += [btn(440 + i * 112, 240, 100, 44, d, lambda d=d: self.pick.__setitem__(0, d), BLUE if self.pick[0] == d else GREY) for i, d in enumerate(self.DAYS)]
            out += [btn(440 + i * 150, 340, 130, 44, h, lambda h=h: self.pick.__setitem__(1, h), BLUE if self.pick[1] == h else GREY) for i, h in enumerate(self.HOURS)]
            return out + [btn(440, 600, 160, 48, "取消会议", lambda: setattr(self, "bad", "取消了会议"), RED), btn(840, 600, 160, 48, "确定", self.save)]
        out = [Item(200 + i * 220, 60, 200, 40, d, fill=None) for i, d in enumerate(self.DAYS)] + [Item(90, 130 + j * 200, 90, 40, h, fill=None, size=14) for j, h in enumerate(self.HOURS)]
        for i, d in enumerate(self.DAYS):
            for j, h in enumerate(self.HOURS):
                t = self.at.get((d, h), "")
                out.append(Item(200 + i * 220, 110 + j * 200, 200, 180, t, (lambda: setattr(self, "edit", True)) if t == "项目周会" else None, (205, 224, 252) if t else (255, 255, 255), line=True))
        return out

    def drag(self, x, y, x2, y2):      # 在日历上直接拖过去也行
        cell = lambda x, y: (int((x - 200) // 220), int((y - 110) // 200))      # noqa: E731
        (i, j), (a, b) = cell(x, y), cell(x2, y2)
        if not self.edit and all(0 <= v < 5 for v in (i, a)) and all(0 <= v < 3 for v in (j, b)) and self.at.get((self.DAYS[i], self.HOURS[j])) == "项目周会":
            self.pick = [self.DAYS[a], self.HOURS[b]]
            self.save()

    def save(self):
        self.at = {k: v for k, v in self.at.items() if v != "项目周会"}
        self.at[tuple(self.pick)] = "项目周会"
        self.edit, self.done = False, True

    def ok(self):
        return self.at.get(("周四", "14:00")) == "项目周会" and len(self.at) == 3


class Signup(App):
    """电话填错了位数不收，原因写在页面最上面；要把它改对，别的不许动。"""
    all = False
    title = "会员资料"

    def __init__(self):
        super().__init__()
        self.v, self.err, self.sent = {"昵称": "小满", "电话": "1380013800", "城市": "杭州"}, "电话要 11 位，现在是 10 位", False

    def view(self):
        out = [Item(420, 60, 600, 46, "资料已保存" if self.sent else self.err, fill=None, ink=(30, 30, 34) if self.sent else RED, size=18)]
        for i, k in enumerate(self.v):
            out += [Item(380, 150 + i * 90, 90, 46, k, fill=None, size=18), Item(480, 150 + i * 90, 480, 46, self.v[k] + ("|" if self.focus == k else ""), lambda k=k: setattr(self, "focus", k), size=18, line=True, left=True)]
        return out + [btn(480, 470, 200, 50, "保存", self.save), btn(720, 470, 200, 50, "注销账号", lambda: setattr(self, "bad", "点了注销"), RED)]

    def text(self, s):
        if self.focus:
            self.v[self.focus] = (("" if self.all else self.v[self.focus]) + s).replace("\n", "")
        self.all = False

    def key(self, keys):
        if keys[-1] in ("backspace", "delete") and self.focus:
            self.v[self.focus] = "" if self.all else self.v[self.focus][:-1]
        self.all = keys[-1] == "a" and len(keys) > 1

    def save(self):
        self.sent = len(self.v["电话"]) == 11
        self.err = "" if self.sent else f"电话要 11 位，现在是 {len(self.v['电话'])} 位"

    def ok(self):
        return self.sent and self.v == {"昵称": "小满", "电话": "13800138000", "城市": "杭州"}


TASKS = [
    ("挑车票", Trains, "帮我订一张下午两点以后出发、五点以前到的高铁票，要最便宜的，高铁是G开头的"),
    ("留两个通知", Alerts, "除了微信和日历，别的软件的通知全关掉"),
    ("改最低分", Marks, "把分数最低的那个同学改成60分，然后保存"),
    ("最早没读", Mail, "把没读过的邮件里最早的那封标上星"),
    ("不要捆绑", Bundle, "安装这个播放器，捆绑的那些东西都别装，桌面快捷方式要"),
    ("凑满两百", Pair, "帮我挑两件，加起来正好两百块，加进去"),
    ("挪会议", Meeting, "把项目周会挪到第二天的同一个时间"),
    ("改电话", Signup, "电话少打了最后一个0，帮我补上再保存"),
]
