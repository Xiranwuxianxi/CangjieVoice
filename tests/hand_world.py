"""动的练习场：一块假屏幕，上面的东西会滚、会被挤下去、会被弹窗盖住、会自己走。测“边看边调”用（tests/test_hand.py、bench/hand.py）。

画面按真的钟走，截一张、按一下都要花工夫，跟真机一样；点到了谁、拖到了哪儿，看那一刻东西在哪，不听程序自己说。"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import numpy as np

from desktop.backends.base import DesktopBackend, thin
from desktop.protocol import ElementTable, Platform, ScreenFrame

try:
    from desktop.backends.base import rest, way
except ImportError:      # 拿改之前的代码来比：那时候拖动只照算好的路线走
    def way(cmd, pts):
        yield from pts

    def rest(cmd, s):
        time.sleep(s)

W, H = 1920, 1080


def words(rng, n, ink=40, paper=255, size=16):
    """一串认不出是什么、但每个都不一样的“字”。"""
    out = np.full((size + 4, n * (size + 2) + 4, 3), paper, np.uint8)
    for i in range(n):
        g = np.repeat(np.repeat(rng.random((size // 2, size // 2)) < 0.42, 2, 0), 2, 1)
        out[2:2 + size, 2 + i * (size + 2):2 + i * (size + 2) + size][g] = ink
    return out


def box(w, h, color, text=None, edge=None):
    out = np.empty((h, w, 3), np.uint8)
    out[:] = color
    if edge is not None:
        out[:2] = out[-2:] = out[:, :2] = out[:, -2:] = edge
    if text is not None:
        th, tw = text.shape[:2]
        y, x = (h - th) // 2, (w - tw) // 2
        ink = text.min(axis=2) < 128
        out[y:y + th, x:x + tw][ink] = 255 if np.mean(color) < 140 else 30
    return out


class Sprite:
    """屏幕上的一样东西。at(t) 说它这一刻在哪；None 是不在。"""

    def __init__(self, name, pic, x, y, pane="page", at=None, solid=True):
        self.name, self.pic, self.x, self.y, self.pane, self.solid = name, pic, x, y, pane, solid
        self.move = at
        self.gone = False

    @property
    def size(self):
        return self.pic.shape[1], self.pic.shape[0]


class World(DesktopBackend):
    name, accessibility = "fake", "fake"
    platform = Platform.WINDOWS

    def __init__(self, seed=0, grab_s=0.02, press_s=0.012, clock=time.monotonic):
        self.rng = np.random.default_rng(seed)
        self.clock, self.t0 = clock, clock()
        self.grab_s, self.press_s = grab_s, press_s
        self.items, self.log, self.paths = [], [], []
        self.shift = {"page": [0.0, 0.0], "win": [0.0, 0.0], "top": [0.0, 0.0]}
        self.slides = []      # (哪一层, 从什么时候, 多久, dx, dy)
        self.plans = []       # (什么时候, 做什么)
        self.title, self.back = "列表 - 浏览器", np.full((H, W, 3), 255, np.uint8)
        self.clip = {}        # 哪一层只露出这一块
        self.pointer, self.held = (W // 2, H // 2), None
        self.his = None       # 他自己把鼠标挪到了哪
        self.stop = False
        self.grabs = 0
        self.lock = threading.RLock()

    # -- 布置
    def add(self, *a, **k):
        s = Sprite(*a, **k)
        self.items.append(s)
        return s

    when = None      # 正在补做一件早该发生的事：按它该发生的那一刻算

    def now(self):
        return self.clock() - self.t0 if self.when is None else self.when

    def later(self, after, what):
        with self.lock:
            self.plans.append((self.now() + after, what))
            self.plans.sort(key=lambda p: p[0])

    def slide(self, pane, dx, dy, over=0.0):
        """这一层从现在起挪这么多，用这么久。"""
        self.slides.append((pane, self.now(), over, dx, dy))

    def _due(self, t):
        while self.plans and self.plans[0][0] <= t:
            self.when, what = self.plans.pop(0)
            try:
                what()
            finally:
                self.when = None

    def off(self, pane, t):
        x, y = self.shift.get(pane, (0, 0))
        for p, t0, over, dx, dy in self.slides:
            if p == pane or p == "win" and pane != "top":
                k = 1.0 if t >= t0 + over else max(0.0, (t - t0) / over) if over else 0.0
                k = 1 - (1 - k) ** 3
                x, y = x + dx * k, y + dy * k
        return x, y

    def place(self, s, t):
        """(左, 上)；不在了是 None。"""
        if s.gone:
            return None
        if s is self.held_item():
            return self.pointer[0] - self.held[1], self.pointer[1] - self.held[2]
        at = s.move(t) if s.move is not None else (s.x, s.y)
        if at is None:
            return None
        dx, dy = self.off(s.pane, t)
        return at[0] + dx, at[1] + dy

    def held_item(self):
        return self.held[0] if self.held and self.held[0] is not None and self.held[3] else None

    def middle(self, s, t=None):
        t = self.now() if t is None else t
        with self.lock:
            p = self.place(s, t)
        return None if p is None else (p[0] + s.size[0] / 2, p[1] + s.size[1] / 2)

    # -- 看
    def paint(self, t):
        px = self.back.copy()
        for s in self.items:
            p = self.place(s, t)
            if p is None:
                continue
            x, y = round(p[0]), round(p[1])
            l, t0, r, b = self.clip.get(s.pane, (0, 0, W, H))
            x0, y0, x1, y1 = max(x, l), max(y, t0), min(x + s.size[0], r), min(y + s.size[1], b)
            if x1 > x0 and y1 > y0:
                px[y0:y1, x0:x1] = s.pic[y0 - y:y1 - y, x0 - x:x1 - x]
        return px

    def grab(self):
        end = time.perf_counter() + self.grab_s
        with self.lock:
            t = self.now()
            self._due(t)
            self.grabs += 1
            px = self.paint(t // self.refresh_s * self.refresh_s if self.refresh_s else t)
        time.sleep(max(0.0, end - time.perf_counter()))
        return px

    def glimpse(self, wide=480):
        return thin(self.grab()[..., 1], wide)

    refresh_s = 0.0      # 画面多久才刷新一次：慢的电脑上连截两张常常一模一样
    seen_at = 0.0      # 送给模型看的那张是什么时候的

    def capture(self):
        at = self.now()
        px = self.grab()
        self.seen_at = at
        return ScreenFrame(W, H, pixels=px, timestamp=time.time() - (self.now() - at), platform=self.platform, window_title=self.title, process_name="edge.exe")

    def elements(self, frame=None):
        return ElementTable([])

    def foreground_info(self):
        return self.title, "edge.exe"

    def screen_size(self):
        return W, H

    def cursor_position(self):
        return self.his or self.pointer

    def emergency_stop(self):
        return self.stop

    # -- 动
    def under(self, x, y, t=None):
        t = self.now() if t is None else t
        for s in reversed(self.items):
            p = self.place(s, t)
            l, t0, r, b = self.clip.get(s.pane, (0, 0, W, H))
            if p is not None and s.solid and s is not self.held_item() and p[0] <= x < p[0] + s.size[0] and p[1] <= y < p[1] + s.size[1] and l <= x < r and t0 <= y < b:
                return s
        return None

    draggable = ()      # 哪些能拖着走

    def _press(self, x, y):
        with self.lock:
            t = self.now()
            self._due(t)
            self.pointer = (x, y)
            s = self.under(x, y, t)
            p = self.place(s, t) if s is not None else None
            self.held = (s, x - p[0], y - p[1], s.name in self.draggable) if s is not None else (None, 0, 0, False)
            return s

    def _to(self, x, y):
        with self.lock:
            self._due(self.now())
            self.pointer = (x, y)

    def _lift(self):
        with self.lock:
            t = self.now()
            self._due(t)
            at, (s, dx, dy, takes) = self.pointer, self.held
            onto = self.under(*at, t)
            if s is not None and takes:
                s.x, s.y, s.move = at[0] - dx - self.off(s.pane, t)[0], at[1] - dy - self.off(s.pane, t)[1], None
            self.held = None
            return onto

    def _drive(self, cmd):
        v = cmd.verb
        if v in ("click", "double"):
            time.sleep(self.press_s)
            s = self._press(cmd.x, cmd.y)
            self.held = None
            self.log.append(SimpleNamespace(verb=v, t=self.now(), hit=s.name if s else "", x=cmd.x, y=cmd.y))
            return f"点到了 {s.name if s else '空处'}"
        if v == "move":
            self._to(cmd.x, cmd.y)
            self.paths.append((self.now(), cmd.x, cmd.y))
            return "挪过去"
        if v == "drag":
            s = self._press(cmd.x, cmd.y)
            time.sleep(0.08)
            pts = [(cmd.x + (cmd.x2 - cmd.x) * k, cmd.y + (cmd.y2 - cmd.y) * k) for k in (0.03, 0.08, 0.2, 0.35, 0.5, 0.65, 0.8, 0.92, 1.0)] if not cmd.path else list(cmd.path)
            for x, y in way(cmd, pts):
                self._to(x, y)
                self.paths.append((self.now(), x, y))
                time.sleep(0.03)
            rest(cmd, 0.12)
            onto = self._lift()
            self.log.append(SimpleNamespace(verb=v, t=self.now(), hit=s.name if s else "", onto=onto.name if onto else "", x=self.pointer[0], y=self.pointer[1]))
            return f"把 {s.name if s else '空处'} 拖到 {onto.name if onto else '空处'}"
        if v == "type":
            if cmd.has_point:
                s = self._press(cmd.x, cmd.y)
                self.held = None
                self.log.append(SimpleNamespace(verb=v, t=self.now(), hit=s.name if s else "", x=cmd.x, y=cmd.y))
            return "打了字"
        return v


# ---------------------------------------------------------------- 几种页面

def listing(world, rows=22, pitch=64, icons=False):
    """一张长列表：每行左边是名字，右边是一模一样的按钮。"""
    rng = world.rng
    world.clip["page"] = (300, 120, 1620, 1000)
    world.add("左栏", box(260, 900, (240, 242, 246)), 20, 110, "win", solid=False)
    for i in range(9):
        world.add(f"栏{i}", words(rng, int(rng.integers(3, 7)), paper=242), 50, 140 + i * 48, "win")
    world.add("标题", words(rng, 12), 320, 40, "win")
    act = words(rng, 2)
    out = []
    for i in range(rows):
        y = 140 + i * pitch
        world.add(f"行{i}", words(rng, int(rng.integers(5, 14))), 340, y + 10, solid=False)
        world.add(f"日期{i}", words(rng, 4, ink=120), 1100, y + 10, solid=False)
        out.append(world.add(f"按钮{i}", box(30, 30, (70, 70, 70), edge=(200, 200, 200)) if icons else box(84, 34, (50, 110, 220), act), 1440, y))
        world.add(f"线{i}", box(1280, 1, (225, 225, 225)), 320, y + pitch - 14, solid=False)
    return out


def folders(world, n=5):
    """左边几个文件，右边几个文件夹。"""
    rng = world.rng
    files = [world.add(f"文件{i}", box(120, 90, (250, 240, 200), words(rng, 4), (180, 160, 90)), 360, 150 + i * 150) for i in range(n)]
    homes = [world.add(f"夹{i}", box(170, 100, (190, 215, 250), words(rng, 3), (90, 130, 200)), 1200, 150 + i * 150) for i in range(n)]
    world.draggable = tuple(f.name for f in files)
    return files, homes


def popup(world, x=700, y=300, w=560, h=360, dim=False):
    """弹出一个窗口。"""
    if dim:
        world.back = (world.back * 0.5).astype(np.uint8)
        for s in world.items:
            s.pic = (s.pic * 0.5).astype(np.uint8)
    out = world.add("弹窗", box(w, h, (252, 252, 252), edge=(120, 120, 120)), x, y, "top")
    world.add("弹窗字", words(world.rng, 14), x + 60, y + 60, "top", solid=False)
    world.add("弹窗按钮", box(110, 40, (220, 70, 60), words(world.rng, 2)), x + w - 160, y + h - 70, "top")
    return out


KINDS = ["没变", "滚动", "滚整行", "横幅", "窗口挪了", "换了次序", "删了这行", "弹窗", "变暗弹窗", "换了页", "分不清"]


def scene(seed, kind):
    """(一张长列表, 要点的那个按钮, 叫一下画面就变)。单数的 seed 按钮是没字的小图标。"""
    w = World(seed)
    rng, icons = np.random.default_rng(seed + 1000), bool(seed % 2)
    btn = listing(w, icons=icons)
    i = int(rng.integers(2, 10))
    goal, row = btn[i], lambda n: (f"行{n}", f"日期{n}", f"按钮{n}")      # noqa: E731
    if kind == "分不清":      # 每一行都写得一样，又挪了：哪一行都说得通
        pic = {k: next(s.pic for s in w.items if s.name == k + "0") for k in ("行", "日期")}
        for s in w.items:
            s.pic = pic.get(s.name.rstrip("0123456789"), s.pic)

    def change():
        if kind == "滚动":
            w.slide("page", 0, float(rng.choice([-1, 1]) * rng.integers(20, 90)), 0.0 if seed % 3 else 0.18)
        elif kind == "滚整行":
            w.slide("page", 0, float(rng.choice([-1, 1]) * 64))
        elif kind == "分不清":
            w.slide("page", 0, 32)
        elif kind == "横幅":
            w.add("横幅", box(1320, 70, (255, 244, 214), words(w.rng, 10)), 300, 120, "win")
            w.clip["page"] = (300, 190, 1620, 1000)
            w.slide("page", 0, 70)
        elif kind == "窗口挪了":
            dx, dy = int(rng.integers(20, 90) * rng.choice([-1, 1])), int(rng.integers(-50, 60))
            w.slide("win", dx, dy)
            l, t, r, b = w.clip["page"]
            w.clip["page"] = (l + dx, t + dy, r + dx, b + dy)
        elif kind == "删了这行":
            for s in w.items:
                n = s.name.lstrip("行日期按钮线")
                if s.pane == "page" and n.isdigit():
                    s.gone, s.y = s.gone or int(n) == i, s.y - 64 * (int(n) > i)
        elif kind == "换了次序":
            j = i + 1 + int(rng.integers(0, 2))
            for s in w.items:
                s.y += 64 * (j - i) * ((s.name in row(i)) - (s.name in row(j)))
        elif kind in ("弹窗", "变暗弹窗"):
            x, y = w.middle(goal)
            popup(w, round(min(1300, x - 300)), round(max(20, min(700, y - 180))), dim=kind == "变暗弹窗")
        elif kind == "换了页":
            w.items.clear()
            listing(w, icons=icons)
            for s in w.items:
                s.name = "新" + s.name
    return w, goal, change


DRAGS = ["没变", "想着就挪了", "半路滚动", "半路横幅", "半路连着滚", "半路弹窗", "自己让开"]


def drag_scene(seed, kind):
    """(画面, 要拖的文件, 要放的文件夹, 叫一下画面就变)。半路变的只有右边那一栏跟着滚，手上的文件不动。"""
    w = World(seed)
    rng = np.random.default_rng(seed + 2000)
    files, homes = folders(w)
    for s in files:
        s.pane = "win"
    w.clip["page"] = (1000, 100, 1900, 1060)
    for i in range(12):
        w.add(f"说明{i}", words(w.rng, 6, ink=90), 1420, 130 + i * 76, solid=False)
    f, home = files[int(rng.integers(0, 4))], homes[int(rng.integers(1, 4))]

    def change():
        if kind in ("想着就挪了", "半路滚动"):
            w.slide("page", 0, float(rng.choice([-1, 1]) * rng.integers(60, 130)), 0.0 if seed % 2 else 0.15)
        elif kind == "半路横幅":
            w.add("横幅", box(900, 70, (255, 244, 214), words(w.rng, 10)), 1000, 100, "win")
            w.slide("page", 0, 70)
        elif kind == "半路连着滚":
            w.slide("page", 0, float(rng.integers(150, 260) * rng.choice([-1, 1]) * (1 if home not in (homes[1], homes[3]) else 0.4)), 0.4)
        elif kind == "半路弹窗":
            x, y = w.middle(home)
            popup(w, round(x - 280), round(min(700, max(20, y - 180))))
        elif kind == "自己让开":      # 排序的列表：要放的那一格给手上这个腾地方，别的都不动
            home.move = lambda t, x=home.x, y=home.y: (x, y + 40)
    return w, f, home, change


MOVES = ["直着走", "碰边弹回", "绕圈", "忽快忽慢", "忽然掉头", "一样的几个交错"]


def path_of(rng, kind, speed, inside=(200, 150, 1720, 930)):
    """一条走法：t → (x, y)。"""
    l, t0, r, b = inside
    x0, y0, a = float(rng.uniform(l + 200, r - 200)), float(rng.uniform(t0 + 150, b - 150)), float(rng.uniform(0, 2 * np.pi))
    fold = lambda v, lo, hi: hi - abs((v - lo) % (2 * (hi - lo)) - (hi - lo))      # noqa: E731 碰边弹回
    if kind == "绕圈":
        w = speed / 220
        return lambda t: (x0 + 220 * np.cos(a + w * t), min(max(y0, t0 + 220), b - 220) + 220 * np.sin(a + w * t))
    if kind == "忽快忽慢":
        return lambda t: (fold(x0 + speed * np.cos(a) * (t + 0.35 * np.sin(2.6 * t)), l, r), fold(y0 + speed * np.sin(a) * (t + 0.35 * np.sin(2.6 * t)), t0, b))
    if kind == "忽然掉头":
        turns = np.cumsum(rng.uniform(0.5, 1.3, 40))

        def at(t):
            d, last, sign = 0.0, 0.0, 1
            for v in turns:
                if t <= v:
                    break
                d, last, sign = d + sign * (v - last), v, -sign
            d += sign * (t - last)
            return fold(x0 + speed * np.cos(a) * d, l, r), fold(y0 + speed * np.sin(a) * d, t0, b)
        return at
    return lambda t: (fold(x0 + speed * np.cos(a) * t, l, r), fold(y0 + speed * np.sin(a) * t, t0, b))


def moving_scene(seed, kind, speed=260.0, size=56, others=6):
    """(画面, 会动的那个)。一地站着不动的东西，中间有一个在走；“一样的几个交错”是几个一模一样的一起走。"""
    w = World(seed)
    rng = np.random.default_rng(seed + 3000)
    for i in range(others):
        w.add(f"站着{i}", box(90, 40, (225, 230, 240), words(w.rng, 3)), int(rng.integers(100, 1700)), int(rng.integers(100, 950)))
    color = tuple(int(v) for v in rng.integers(40, 200, 3))
    pic = box(size, size, color, words(w.rng, 2, size=12), (20, 20, 20))
    n = 4 if kind == "一样的几个交错" else 1
    goal = [w.add(f"球{i}", pic, 0, 0, at=path_of(rng, "碰边弹回" if n > 1 else kind, speed)) for i in range(n)][0]
    return w, goal


def norm(p):
    return f"{p[0] * 1000 / (W - 1):.2f} {p[1] * 1000 / (H - 1):.2f}"
