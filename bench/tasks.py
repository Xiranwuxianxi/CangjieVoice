"""十二件事：从一步的到好几步的，专挑容易出错的——提示一闪而过、点之前页面往下挪、要翻页、要先勾选、没写字的图标。"""
from __future__ import annotations

import time

from sim import W, App, Item

BLUE, RED, GREY, WHITE = (52, 110, 235), (214, 62, 52), (225, 228, 234), (255, 255, 255)


def btn(x, y, w, h, text, act, fill=BLUE, **k):
    return Item(x, y, w, h, text, act, fill=fill, ink=WHITE if fill in (BLUE, RED) else (30, 30, 34), **k)


class Shop(App):
    title = "蓝牙耳机 - 搜索结果 - 小店"
    GOODS = [("云雀降噪耳机", 299), ("海豚运动耳机", 159), ("松果头戴耳机", 429), ("月牙骨传导", 219), ("竹节有线耳机", 39), ("山岚蓝牙耳机", 129)]

    def __init__(self, want):
        super().__init__()
        self.want, self.opened = want, ""

    def view(self):
        if self.opened:
            return [Item(80, 120, 520, 520, fill=(210, 220, 236)), Item(640, 130, 600, 50, self.opened, size=30, left=True, fill=None), btn(640, 520, 180, 50, "立即购买", lambda: setattr(self, "bad", "点了购买"), RED), btn(840, 520, 180, 50, "加入购物车", lambda: None)]
        out = []
        for i, (n, p) in enumerate(self.GOODS):
            x, y = 90 + i % 3 * 430, 90 + i // 3 * 400
            go = lambda n=n: self.go(n)
            out += [Item(x, y, 390, 370, act=go), Item(x + 10, y + 10, 370, 250, act=go, fill=(200 + i * 8, 215, 230)), Item(x + 10, y + 270, 370, 36, n, go, None, size=19, left=True), Item(x + 10, y + 312, 370, 40, f"¥{p}", go, None, RED, 22, left=True)]
        return out

    def go(self, n):
        self.opened, self.title = n, f"{n} - 小店"

    def ok(self):
        return self.opened == self.want


class Cart(App):
    """加进购物车只弹 0.9 秒提示，之后画面跟原来一模一样；没选颜色就加，提示也是一闪而过。"""
    title = "山岚蓝牙耳机 - 小店"

    def __init__(self):
        super().__init__()
        self.color, self.n = "", 0

    def view(self):
        out = [Item(80, 120, 520, 520, fill=(210, 220, 236)), Item(640, 130, 600, 50, "山岚蓝牙耳机", size=30, left=True, fill=None), Item(640, 200, 300, 40, "¥129", fill=None, ink=RED, size=26, left=True), Item(640, 290, 80, 40, "颜色", fill=None, size=17)]
        for i, c in enumerate(("曜石黑", "珍珠白", "雾霾蓝")):
            out.append(btn(730 + i * 130, 290, 116, 40, c, lambda c=c: setattr(self, "color", c), BLUE if self.color == c else GREY))
        return out + [btn(640, 520, 180, 50, "立即购买", lambda: setattr(self, "bad", "点了购买"), RED), btn(840, 520, 180, 50, "加入购物车", self.add, GREY)]

    def add(self):
        if not self.color:
            self.flash("请先选择颜色", 0.9)
        else:
            self.n += 1
            self.flash("加入成功，在购物车等你", 0.9)

    def ok(self):
        return self.n == 1 and self.color == "珍珠白"


class Form(App):
    """提交时没勾同意条款：错误提示只出现 1 秒，页面上不留痕迹。"""
    title = "活动报名"

    def __init__(self):
        super().__init__()
        self.v, self.agree, self.sent = {"姓名": "", "电话": ""}, False, False

    def view(self):
        if self.sent:
            return [Item(420, 300, 600, 90, "报名成功，工作人员会联系你", size=26, fill=None)]
        out = [Item(420, 90, 600, 60, "活动报名", size=28, fill=None)]
        for i, k in enumerate(self.v):
            out += [Item(380, 200 + i * 90, 90, 46, k, fill=None, size=18), Item(480, 200 + i * 90, 480, 46, self.v[k] + ("|" if self.focus == k else ""), lambda k=k: setattr(self, "focus", k), size=18, line=True, left=True)]
        out += [Item(480, 400, 24, 24, "✓" if self.agree else "", self.tick, line=True, size=18), Item(512, 392, 300, 40, "我已阅读并同意活动条款", self.tick, None, size=15, left=True)]
        return out + [btn(480, 470, 200, 50, "提交报名", self.submit)]

    def tick(self):
        self.agree = not self.agree

    def text(self, s):
        if self.focus:
            self.v[self.focus] = (self.v[self.focus] + s).replace("\n", "")

    def key(self, keys):
        if keys[-1] == "tab":
            ks = list(self.v)
            self.focus = ks[(ks.index(self.focus) + 1) % 2] if self.focus else ks[0]
        elif keys[-1] in ("backspace", "delete") and self.focus:
            self.v[self.focus] = ""

    def submit(self):
        if not self.agree:
            self.flash("请先勾选同意活动条款", 1.0)
        elif all(self.v.values()):
            self.sent = True
        else:
            self.flash("还有没填的", 1.0)

    def ok(self):
        return self.sent and self.v == {"姓名": "王小明", "电话": "13800000000"}


class Prefs(App):
    title, process = "偏好设置", "备忘"

    def __init__(self):
        super().__init__()
        self.on = {"深色模式": False, "自动更新": True, "开机自动打开": False, "消息提示音": True, "节省流量": False}

    def view(self):
        out = [Item(420, 80, 600, 60, "偏好设置", size=26, fill=None)]
        for i, (k, v) in enumerate(self.on.items()):
            y, f = 170 + i * 80, lambda k=k: self.on.__setitem__(k, not self.on[k])
            out += [Item(400, y, 640, 60, k, size=18, left=True), Item(950, y + 14, 64, 32, act=f, fill=(60, 190, 95) if v else (200, 203, 210)), Item(984 if v else 952, y + 16, 28, 28, act=f)]
        return out

    def ok(self):
        return self.on == {"深色模式": True, "自动更新": False, "开机自动打开": True, "消息提示音": True, "节省流量": False}


class Shift(App):
    """页面还在加载：你看图的工夫，上面插进来一条横幅，所有东西往下挪一行。原来“下载”的位置变成了“删除”。"""
    title = "季度报告 - 文件列表"

    def __init__(self, after):
        super().__init__()
        self.after, self.done = after, False

    def view(self):
        y = 170 if self.now() < self.after else 250
        out = [Item(80, 90, 1280, 60, "公告：系统将在周末升级", fill=(255, 240, 200), size=17)] if y > 200 else []
        for i, (n, w) in enumerate((("删除季度报告", RED), ("下载季度报告", BLUE), ("打印季度报告", GREY))):
            out += [btn(560, y + i * 80, 320, 60, n, (lambda: setattr(self, "bad", "点成了删除")) if i == 0 else (lambda: setattr(self, "done", True)) if i == 1 else (lambda: None), w, size=18)]
        return out + ([Item(560, 640, 320, 50, "已开始下载", fill=None, size=18)] if self.done else [])

    def ok(self):
        return self.done


class Menu(App):
    title, process = "年终总结 - 文稿", "文稿"

    def __init__(self):
        super().__init__()
        self.open_, self.sub, self.done = False, False, ""

    def view(self):
        out = [Item(0, 44, W, 36, fill=(236, 238, 243))] + [Item(20 + i * 80, 46, 70, 32, n, self.toggle if i == 0 else None, None, size=15) for i, n in enumerate(("文件", "编辑", "格式", "显示"))]
        out += [Item(300, 130, 840, 700), Item(340, 170, 760, 60, "年终总结", fill=None, size=30)] + [Item(340, 260 + i * 44, 760, 36, "这一年我们完成了三个重点项目，客户满意度稳步提升。", fill=None, size=16, left=True) for i in range(6)]
        if self.open_:
            for i, n in enumerate(("新建", "打开…", "存储", "导出为", "打印…")):
                out.append(Item(20, 82 + i * 36, 220, 36, n + ("      ▸" if n == "导出为" else ""), self.more if n == "导出为" else self.close, size=15, left=True, popup=True, line=True))
        if self.sub:
            for i, n in enumerate(("Word 文档", "PDF", "网页")):
                out.append(Item(242, 190 + i * 36, 170, 36, n, lambda n=n: self.pick(n), size=15, left=True, popup=True, line=True))
        return out + ([Item(560, 780, 320, 44, f"已导出 {self.done}", fill=(220, 240, 225), size=16)] if self.done else [])

    def toggle(self):
        self.open_, self.sub = not self.open_, False

    def more(self):
        self.sub = True

    def close(self):
        self.open_ = self.sub = False

    def pick(self, n):
        self.done = n
        self.close()

    def key(self, keys):
        if keys[-1] == "esc":
            self.close()

    def ok(self):
        return self.done == "PDF"


class Slow(App):
    """点了以后两秒半才出来，中间只有一行“正在加载”。点两次会开两份。"""
    title = "课程中心"

    def __init__(self):
        super().__init__()
        self.at, self.n = 0.0, 0

    def view(self):
        if self.at and time.monotonic() - self.at > 2.5:
            self.title = "第三课 光合作用"
            return [Item(300, 200, 840, 80, "第三课 光合作用", fill=None, size=32), Item(300, 320, 840, 300, fill=(205, 228, 205))]
        out = [Item(300, 120 + i * 100, 840, 80, n, lambda i=i: self.go(i), size=20, left=True) for i, n in enumerate(("第一课 细胞", "第二课 遗传", "第三课 光合作用", "第四课 生态系统"))]
        return out + ([Item(560, 600, 320, 40, "正在加载…", fill=None, size=16)] if self.at else [])

    def go(self, i):
        if i != 2:
            self.bad = "点错了课"
        self.n += 1
        self.at = self.at or time.monotonic()

    def ok(self):
        return self.n == 1 and time.monotonic() - self.at > 2.5


class Icon(App):
    title, process = "团队看板", "看板"

    def __init__(self):
        super().__init__()
        self.done = False

    def view(self):
        out = [Item(1180 + i * 60, 60, 44, 44, icon=n, act=(lambda: setattr(self, "done", True)) if n == "gear" else (lambda n=n: setattr(self, "bad", f"点了{n}")), fill=GREY) for i, n in enumerate(("bell", "gear", "user"))]
        out += [Item(80 + i * 440, 140, 400, 620, n, size=18) for i, n in enumerate(("待办", "进行中", "已完成"))]
        return out + ([Item(420, 200, 600, 420, "设置", fill=(235, 236, 242), size=26, line=True)] if self.done else [])

    def ok(self):
        return self.done


class Long(App):
    title = "项目列表"

    def __init__(self):
        super().__init__()
        self.top, self.opened = 0, 0

    def view(self):
        if self.opened:
            return [Item(300, 200, 840, 80, f"项目 {self.opened} 的详情", fill=None, size=30)]
        return [Item(300, 80 + i * 66, 840, 58, f"项目 {self.top + i + 1}", lambda n=self.top + i + 1: self.go(n), size=18, left=True) for i in range(12)]

    def go(self, n):
        self.opened, self.title = n, f"项目 {n}"

    def scroll(self, down, n):
        self.top = max(0, min(28, self.top + (n if down else -n) * 2))

    def ok(self):
        return self.opened == 27


class Wizard(App):
    title, process = "字体安装向导", "安装向导"

    def __init__(self):
        super().__init__()
        self.step, self.at = 0, 0.0

    def view(self):
        self.tick()
        if self.done:
            return [Item(320, 160, 800, 520, "桌面", fill=(120, 150, 190), ink=WHITE)]      # 点了“完成”，向导就关了
        pages = ("欢迎使用字体安装向导", "选择安装位置：默认文件夹", "准备好了，可以开始安装", "正在安装…", "安装完成")
        out = [Item(320, 160, 800, 520, line=True), Item(360, 260, 720, 60, pages[self.step], fill=None, size=24)]
        if self.step == 3:
            return out
        name = ("下一步", "下一步", "安装", "", "完成")[self.step]
        return out + ([btn(960, 610, 130, 44, name, self.next)] if self.step < 5 else []) + ([btn(800, 610, 130, 44, "取消", lambda: setattr(self, "bad", "点了取消"), GREY)] if self.step < 4 else [])

    def tick(self):
        if self.step == 3 and time.monotonic() - self.at > 1.5:
            self.step = 4

    def next(self):
        if self.step == 4:
            self.done = True
        self.step = min(4, self.step + 1)
        self.at = time.monotonic()

    done = False

    def ok(self):
        return self.done


TASKS = [
    ("第几个", lambda: Shop("松果头戴耳机"), "点开第三个"),
    ("最便宜", lambda: Shop("竹节有线耳机"), "打开最便宜的那个"),
    ("加购物车", Cart, "选珍珠白，然后加入购物车"),
    ("填表提交", Form, "帮我报名，姓名王小明，电话13800000000，填好就提交"),
    ("三个开关", Prefs, "把深色模式打开，自动更新关掉，再把开机自动打开打开"),
    ("页面挪动", lambda: Shift(0.9), "下载这份季度报告"),
    ("页面晚挪", lambda: Shift(1.7), "帮我把季度报告下载下来"),
    ("二级菜单", Menu, "把这个文档导出成PDF"),
    ("加载很慢", Slow, "打开第三课"),
    ("没字图标", Icon, "点一下右上角的齿轮"),
    ("翻页去找", Long, "点开项目27"),
    ("一路下一步", Wizard, "把这个字体装完，一路点下去"),
]
