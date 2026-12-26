"""Windows 上自己的鼠标：他的鼠标不动、他在用的窗口不丢焦点，目标被盖着也能点、能拖、能打字、看得见。窗口全是假的，哪个系统上都能跑。"""
from __future__ import annotations

import types
import unittest
from unittest import mock

import numpy as np

from desktop.backends import windows as W
from desktop.protocol import ActionCommand

HIS, PAGE, VIEW, GPU, FORM, EDIT, BUTTON, WPF, GROUP = 10, 20, 21, 22, 30, 31, 32, 40, 33
C = ActionCommand


class Desk:
    """假的 user32：几个窗口、谁在上面、谁在最前面，投了什么消息都记着。"""

    def __init__(self):
        self.win = {}
        self.z = []            # 上面的在前
        self.front, self.cursor, self.posted, self.log = HIS, (5, 5), [], []
        self.keys, self.refuse, self.hung, self.capture, self.focus, self.active = bytes(256), set(), set(), 0, 0, 0
        self.add(HIS, "Notepad", (0, 0, 1000, 700), "他的稿子")
        self.add(PAGE, "Chrome_WidgetWin_1", (100, 50, 900, 650), "小游戏 - Edge")
        self.add(VIEW, "Chrome_RenderWidgetHostHWND", (110, 130, 890, 640), up=PAGE)
        self.add(GPU, "Intermediate D3D Window", (100, 50, 900, 650), up=PAGE)
        self.add(FORM, "#32770", (200, 100, 600, 500), "设置")
        self.add(EDIT, "Edit", (220, 200, 400, 230), up=FORM)
        self.add(GROUP, "Button", (210, 300, 500, 400), up=FORM, style=7)
        self.add(BUTTON, "Button", (220, 320, 300, 350), up=FORM)
        self.add(WPF, "HwndWrapper[x]", (0, 0, 500, 300), "报表")

    def add(self, h, cls, rect, title="", up=0, owner=0, style=0, ex=0, pid=0):
        self.win[h] = types.SimpleNamespace(cls=cls, rect=rect, title=title, up=up, owner=owner, style=style, ex=ex, pid=pid or h // 10, alpha=255, iconic=False, gone=False)
        if not up:
            self.z.append(h)

    def kids(self, h):
        return [k for k, w in self.win.items() if w.up == h]

    # -- user32
    def IsWindow(self, h): return h in self.win and not self.win[h].gone
    def IsWindowVisible(self, h): return self.IsWindow(h)
    def IsWindowEnabled(self, h): return 1
    def IsIconic(self, h): return self.win[h].iconic
    def IsHungAppWindow(self, h): return h in self.hung
    def GetForegroundWindow(self): return self.front
    def GetSystemMetrics(self, i): return (1000, 700)[i]
    def MapVirtualKeyW(self, vk, how): return 57 if vk == 0x20 else 1
    def GetWindowThreadProcessId(self, h, p):
        if p is not None:
            p._obj.value = self.win[h].pid
        return self.win[h].pid

    def GetAncestor(self, h, how):
        w = self.win.get(h)
        if w is None or how == 1:
            return w.up if w else 0
        while w.up:
            h, w = w.up, self.win[w.up]
        while how == 3 and w.owner:
            h, w = w.owner, self.win[w.owner]
        return h

    def GetWindow(self, h, how):
        if how == 5:
            return next(iter(self.kids(h)), 0)
        row = self.kids(self.win[h].up) if self.win[h].up else self.z
        i = row.index(h) + (-1 if how == 3 else 1)
        return row[i] if 0 <= i < len(row) else 0

    def GetWindowRect(self, h, r):
        r._obj.left, r._obj.top, r._obj.right, r._obj.bottom = self.win[h].rect
        return 1

    def ScreenToClient(self, h, p):
        p._obj.x -= self.win[h].rect[0]
        p._obj.y -= self.win[h].rect[1]

    def WindowFromPoint(self, p):
        return next((h for h in self.z if self.win[h].rect[0] <= p.x < self.win[h].rect[2] and self.win[h].rect[1] <= p.y < self.win[h].rect[3]), 0)

    def EnumWindows(self, each, _): return all(each(h, 0) for h in list(self.z))

    def GetCursorPos(self, p):
        p._obj.x, p._obj.y = self.cursor
        return 1

    def GetWindowLongW(self, h, i): return self.win[h].ex if i == W.GWL_EXSTYLE else self.win[h].style
    def SetWindowLongW(self, h, i, v):
        if h not in self.refuse:
            self.win[h].ex = v

    def SetLayeredWindowAttributes(self, h, key, alpha, how):
        if h in self.refuse:
            return 0
        self.win[h].alpha = alpha
        return 1

    def GetLayeredWindowAttributes(self, h, key, alpha, how):
        alpha._obj.value, how._obj.value = self.win[h].alpha, 2
        return 1

    def SetWindowPos(self, h, after, *_):
        self.z.remove(h)
        self.z.insert(0 if after < 0 else self.z.index(after) + 1, h)
        self.log.append(("z", h, after))

    def ShowWindow(self, h, how): self.win[h].iconic = False
    def NotifyWinEvent(self, *a): self.log.append(("event", a[1]))
    def LockSetForegroundWindow(self, how): self.log.append(("lock", how)); return 1
    def AllowSetForegroundWindow(self, pid): self.log.append(("allow", pid)); return 1
    def AttachThreadInput(self, a, b, on): self.log.append(("attach", b, on)); return 1
    def GetKeyboardState(self, a): return 1
    def SetKeyboardState(self, a): self.keys = bytes(a); return 1
    def GetGUIThreadInfo(self, tid, g): g._obj.hwndCapture, g._obj.hwndFocus, g._obj.hwndActive = self.capture, self.focus, self.active; return 1
    def SendMessageTimeoutW(self, h, msg, w, l, *_):
        _[-1]._obj.value = 1 if msg == W.WM_NCHITTEST else 0
        return 1

    def PostMessageW(self, h, msg, w, l):
        if h in self.refuse:
            return 0
        self.posted.append((h, msg, w, (l & 0xFFFF, l >> 16 & 0xFFFF), sum(1 for k in self.keys if k)))
        return 1


class Case(unittest.TestCase):
    def setUp(self):
        self.d, self.uia = Desk(), mock.Mock(disabled=False)
        self.uia.invoke_in.return_value = self.uia.fill_in.return_value = None
        self.b = b = W.WindowsBackend(uia=False)
        b._uia, self.drove = self.uia, []
        b._cloaked, b._seen_rect, b._ensure_watch = lambda h: False, lambda h: W.RECT(*self.d.win[h].rect), lambda: None
        b._window_text, b._class_name = lambda h: self.d.win[h].title, lambda h: self.d.win[h].cls if h in self.d.win else ""
        b._process_name, b._drive_now, b._type_text = lambda p: "x.exe", lambda c: self.drove.append((c.verb, self.d.front)) or "SendInput", lambda t: self.drove.append(t)
        b.bring_to_front = lambda h: setattr(self.d, "front", h) or True
        for p in (mock.patch.object(W, "_WIN", types.SimpleNamespace(user32=self.d, kernel32=types.SimpleNamespace(GetCurrentThreadId=lambda: 1), EnumProc=lambda f: f)),
                  mock.patch.object(W.time, "sleep", lambda s: None), mock.patch.object(W.atexit, "register")):
            p.start()
            self.addCleanup(p.stop)

    def do(self, verb, **k):
        r = self.b.execute(C(verb=verb, **k), "drive")
        self.assertEqual(r.status, "executed", r.detail)
        return r.detail

    def seen(self, *msgs):
        return [p for p in self.d.posted if p[1] in msgs]


class Page(Case):
    """网页类软件，整个藏在他正在用的窗口后面。"""

    def setUp(self):
        super().setUp()
        self.assertTrue(self.b.hold(VIEW))      # 给的是里面的小窗口也认得出是哪个

    def tearDown(self):
        self.assertEqual((self.d.front, self.d.cursor, self.drove), (HIS, (5, 5), []))

    def test_click_lands_on_the_page_not_on_what_covers_it(self):
        self.assertEqual(self.do("click", x=310, y=330), "PostMessage click @ 310,330")
        self.assertEqual([p[:4] for p in self.d.posted], [(VIEW, 0x200, 0, (200, 200)), (VIEW, 0x201, 1, (200, 200)), (VIEW, 0x202, 0, (200, 200))])
        order = [x[:2] for x in self.d.log if x[0] in ("allow", "lock")]
        self.assertEqual(order[-3:], [("allow", W.os.getpid()), ("lock", 1), ("lock", 2)])      # 不许它趁机跳到最前面

    def test_the_browser_bar_goes_to_the_outer_window(self):
        self.do("click", x=300, y=80)
        self.assertEqual({p[0] for p in self.d.posted}, {PAGE})      # 不是显卡进程那层

    def test_double_right_and_ctrl_click(self):
        self.do("double", x=310, y=330)
        self.assertEqual([p[1] for p in self.d.posted], [0x200, 0x201, 0x202, 0x203, 0x202])
        self.d.posted.clear()
        self.do("click", x=310, y=330, button="right")
        self.assertEqual([p[1:3] for p in self.d.posted], [(0x200, 0), (0x204, 2), (0x205, 0)])
        self.d.posted.clear()
        self.do("click", x=310, y=330, keys=("ctrl",))
        self.assertEqual([p[2] for p in self.d.posted], [8, 9, 8])
        self.assertEqual([p[4] for p in self.d.posted], [0, 2, 2])
        self.assertEqual((sum(self.d.keys), self.d.log[-1]), (0, ("attach", 2, False)))      # 按完松开

    def test_drag_keeps_the_button_down_through_every_corner(self):
        path = ((200, 200), (400, 300), (400, 500))
        self.assertTrue(self.do("drag", x=200, y=200, x2=400, y2=500, path=path).startswith("PostMessage drag"))
        moves = self.seen(0x200)[1:]
        self.assertTrue(len(moves) > 20 and all(p[2] == 1 for p in moves))
        self.assertIn((290, 170), [p[3] for p in moves])
        self.assertEqual(self.d.posted[-1][:4], (VIEW, 0x202, 0, (290, 370)))

    def test_what_the_system_would_carry_away_is_put_back(self):
        """一拖就变成系统拖放的东西：会落在他的鼠标底下。取消掉，换真鼠标。"""
        self.d.add(90, "CLIPBRDWNDCLASS", (0, 0, 0, 0), up=PAGE)
        self.d.capture, post = 90, self.d.PostMessageW

        def esc(h, msg, w, l):
            if h == 90 and w == W.VK_ESCAPE:
                self.d.capture = 0
            return post(h, msg, w, l)
        self.d.PostMessageW = esc
        self.assertIsNone(self.b._ghost(C(verb="drag", x=200, y=200, x2=600, y2=500)))
        self.assertEqual((self.d.capture, self.d.posted[-1][1]), (0, 0x202))
        self.assertLess(self.d.posted[-1][3][0], 200)      # 松在原地附近，不是松在终点

    def test_typing_goes_to_the_page_while_he_types_elsewhere(self):
        self.do("click", x=310, y=330)
        self.d.active = PAGE
        self.d.posted.clear()
        self.assertEqual(self.do("type", text="好\n😀"), "PostMessage type 3 字")
        self.assertEqual([(p[0], p[1], p[2]) for p in self.d.posted],
                         [(PAGE, 0x102, 0x597D), (PAGE, 0x100, 13), (PAGE, 0x101, 13), (PAGE, 0x102, 0xD83D), (PAGE, 0x102, 0xDE00)])

    def test_keys(self):
        self.assertEqual(self.do("press", keys=("space",)), "PostMessage press space")
        self.assertEqual([p[:3] for p in self.d.posted], [(PAGE, 6, 1), (PAGE, 0x100, 0x20), (PAGE, 0x101, 0x20)])      # 他切走以后，先告诉网页轮到它了
        self.assertEqual(self.d.posted[1][3][1], 57)      # 带位置码，网页游戏认的是它
        self.d.posted.clear()
        self.d.active = PAGE
        self.do("press", keys=("ctrl", "a"))
        self.assertEqual([(p[1], p[2], p[4]) for p in self.d.posted], [(0x100, 0x41, 2), (0x101, 0x41, 2)])
        self.assertEqual(sum(self.d.keys), 0)

    def test_wheel_under_cover_leaves_the_order_as_it_was(self):
        self.d.add(50, "Tip", (0, 0, 5, 5), owner=PAGE)
        self.d.z = [HIS, 50, PAGE, FORM, WPF]
        ex = self.d.win[PAGE].ex
        self.do("scroll", x=310, y=330, direction="down", amount=2)
        self.assertEqual([p[:4] for p in self.d.posted], [(VIEW, 0x20A, (-120 & 0xFFFF) << 16, (310, 330))] * 2)
        self.assertLess(self.d.z.index(HIS), self.d.z.index(PAGE))
        self.assertEqual((self.d.win[PAGE].ex, self.d.win[PAGE].alpha), (ex, 255))

    def test_a_menu_it_opened_is_clicked_too(self):
        self.d.add(60, "Chrome_WidgetWin_1", (300, 400, 400, 500), owner=PAGE, pid=2)
        self.d.z = [60, HIS, PAGE]
        self.b._view = None
        self.do("click", x=350, y=450)
        self.assertEqual(self.d.posted[1][:4], (60, 0x201, 1, (50, 50)))

    def test_told_apart_from_his_window(self):
        self.assertFalse(self.b.busy_here())
        self.assertEqual((self.b.front_hwnd(), self.b.foreground_info()[0]), (PAGE, "小游戏 - Edge"))
        self.d.front = PAGE
        self.assertTrue(self.b.busy_here())
        self.d.front = HIS
        self.b.hold(0)
        self.assertTrue(self.b.busy_here())
        self.assertEqual(self.b.front_hwnd(), HIS)

    def test_kept_awake_and_put_back(self):
        """整个被盖住的网页会停住不画。盖着它的调成 254：看不出来，它就醒着；松手调回去。"""
        self.assertEqual((self.d.win[HIS].alpha, self.d.win[HIS].ex), (254, W.WS_EX_LAYERED))
        self.assertIn(("event", HIS), self.d.log)
        self.b.hold(0)
        self.assertEqual((self.d.win[HIS].alpha, self.d.win[HIS].ex), (255, 0))

    def test_his_other_window_of_the_same_program(self):
        """他用一个 Edge 窗口，我们用另一个：锁不住，一点就跳到前面。一跳就换回去，打字的打完再换。"""
        post, heard = self.d.PostMessageW, []

        def jumps(h, msg, w, l):
            if msg in (0x201, W.WM_ACTIVATE):
                self.d.front = PAGE
            heard.append((msg, self.d.front))
            return post(h, msg, w, l)
        self.d.PostMessageW = jumps
        for verb, k in (("click", dict(x=310, y=330)), ("double", dict(x=310, y=330)), ("drag", dict(x=200, y=200, x2=600, y2=500)), ("press", dict(keys=("space",))), ("type", dict(text="ab")), ("type", dict(x=310, y=330, text="ab"))):
            del heard[:]
            self.do(verb, **k)
            self.assertEqual(self.d.front, HIS, verb)
            self.assertTrue(all(who == PAGE for msg, who in heard if msg in (0x100, 0x102)), verb)      # 没轮到它时按键会被扔掉
            if verb == "drag":
                self.assertEqual({who for msg, who in heard if msg == 0x200}, {HIS})      # 拖的那半秒，焦点早就还给他了

    def test_window_above_us_in_rights(self):
        self.d.refuse = {VIEW}
        self.assertIsNone(self.b._ghost(C(verb="click", x=310, y=330)))
        self.assertIsNone(self.b._ghost(C(verb="drag", x=310, y=330, x2=400, y2=400)))
        self.d.refuse, self.d.hung = set(), {PAGE}
        self.assertIsNone(self.b._ghost(C(verb="click", x=310, y=330)))
        self.assertEqual(self.d.posted, [])


class Others(Case):
    def test_system_controls(self):
        self.b.hold(FORM)
        self.assertEqual(self.d.win[HIS].alpha, 255)      # 不是网页类，不用叫醒
        self.do("click", x=240, y=330)
        self.assertEqual(self.d.posted[1][:4], (BUTTON, 0x201, 1, (20, 10)))      # 分组框在它上面，不挡
        self.d.posted.clear()
        self.do("type", x=230, y=210, text="a\nb")
        self.assertEqual([p[2] for p in self.d.posted if p[1] == 0x102], [97, 13, 98])
        self.assertEqual({p[0] for p in self.d.posted}, {EDIT})
        self.assertEqual((self.d.front, self.drove), (HIS, []))

    def test_a_button_that_looks_under_the_mouse_is_told_directly(self):
        self.d.win[BUTTON].cls = "WindowsForms10.BUTTON.app.0.1"
        self.b.hold(FORM)
        self.assertEqual(self.do("click", x=240, y=330), "PostMessage click @ 240,330")
        self.assertEqual([p[:3] for p in self.d.posted], [(BUTTON, 0xF5, 0)])
        self.assertIsNone(self.b._ghost(C(verb="click", x=240, y=330, button="right")))
        self.assertEqual(len(self.d.posted), 1)

    def test_nobody_in_front_is_not_left_that_way(self):
        self.b.hold(WPF)
        self.uia.invoke_in.side_effect = lambda *_: setattr(self.d, "front", 0) or "UIA.Invoke"
        self.do("click", x=50, y=50)
        self.assertEqual(self.d.front, HIS)

    def test_other_drawn_windows_press_themselves_or_say_no(self):
        self.b.hold(WPF)
        for verb, k in (("click", {}), ("double", {}), ("drag", dict(x2=100, y2=100)), ("scroll", dict(direction="down", amount=1)), ("move", {}), ("type", dict(text="a"))):
            self.assertIsNone(self.b._ghost(C(verb=verb, x=50, y=50, **k)), verb)
        self.assertEqual(self.d.posted, [])
        self.uia.invoke_in.return_value, self.uia.fill_in.return_value = "UIA.Invoke", "UIA.SetValue"
        self.assertEqual(self.do("click", x=50, y=50), "UIA.Invoke click @ 50,50")
        self.uia.invoke_in.assert_called_with(WPF, 50, 50, False)
        self.assertEqual(self.do("type", x=50, y=50, text="ab"), "UIA.SetValue 2 字 @ 50,50")
        self.assertIsNone(self.b._ghost(C(verb="click", x=50, y=50, button="right")))

    def test_a_control_that_jumps_forward_is_sent_back(self):
        self.b.hold(WPF)
        self.uia.invoke_in.side_effect = lambda *_: setattr(self.d, "front", WPF) or "UIA.Invoke"
        self.do("click", x=50, y=50)
        self.assertEqual(self.d.front, HIS)

    def test_only_real_keys_will_do_borrows_the_front_and_gives_it_back(self):
        """alt 这类键交不了：绝不能敲进他的窗口。"""
        self.b.hold(PAGE)
        self.b._until = lambda ok, wait: ok()
        self.assertEqual(self.do("press", keys=("alt", "f4")), "SendInput")
        self.assertEqual((self.drove, self.d.front), ([("press", PAGE)], HIS))
        self.b.bring_to_front = lambda h: False
        r = self.b.execute(C(verb="press", keys=("alt", "f4")), "drive")
        self.assertEqual((r.status, len(self.drove)), ("error", 1))
        self.b.bring_to_front = mock.Mock()      # 他手没停：根本不去换窗口
        self.b.his_hands_off = mock.Mock(side_effect=OSError("他正在用"))
        self.assertEqual(self.b.execute(C(verb="press", keys=("alt", "f4")), "drive").status, "error")
        self.b.bring_to_front.assert_not_called()

    def test_nothing_held_his_own_window(self):
        self.d.z, self.d.front = [PAGE, HIS], PAGE
        self.assertIsNone(self.b._ghost(C(verb="press", keys=("space",))))
        self.assertIsNone(self.b._ghost(C(verb="click")))
        self.do("type", x=310, y=330, text="ab")
        self.assertEqual((self.drove, len(self.d.posted)), (["ab"], 3))      # 点是自己点的，字照常敲

    def test_keys_follow_the_last_click_until_he_switches(self):
        self.d.z = [PAGE, HIS]
        self.do("click", x=310, y=330)
        self.assertEqual(self.do("type", text="a"), "PostMessage type 1 字")
        self.d.front = FORM
        self.assertIsNone(self.b._ghost(C(verb="type", text="a")))

    def test_own_ring_is_never_the_target(self):
        self.d.add(70, "Chrome_WidgetWin_1", (300, 300, 350, 350), "CangjieVoice")
        self.d.z = [70, PAGE, HIS]
        self.do("click", x=310, y=330)
        self.assertEqual({p[0] for p in self.d.posted}, {VIEW})

    def test_firefox(self):
        self.d.win[WPF].cls = "MozillaWindowClass"
        self.b.hold(WPF)
        self.do("drag", x=50, y=50, x2=300, y2=200)
        self.assertTrue(all(p[4] == 1 for p in self.seen(0x200)[1:]))      # 它自己查鼠标键按着没有
        self.assertEqual(self.d.posted[-1][1::3], (0x202, 0))
        self.assertIsNone(self.b._ghost(C(verb="scroll", x=50, y=50, direction="down", amount=1)))

    def test_cannot_hold(self):
        self.assertFalse(self.b.hold(999))
        self.d.win[PAGE].iconic = True
        self.assertTrue(self.b.hold(PAGE))      # 缩着的放出来，垫在他的窗口后面
        self.assertEqual((self.d.z.index(PAGE) > self.d.z.index(HIS), self.d.front), (True, HIS))
        self.d.win[PAGE].gone = True
        self.assertEqual((self.b.front_hwnd(), self.b.busy_here()), (HIS, True))


class Look(Case):
    def setUp(self):
        super().setUp()
        self.blits, self.prints, self.now = 0, 0, 100.0
        screen, page = np.full((700, 1000, 4), 9, np.uint8), np.full((600, 800, 4), 200, np.uint8)
        dibs = {}

        def gdi(w, h, slot="_gdi"):
            return dibs.setdefault(slot, {"size": (w, h), "mem": slot, "bgra": np.zeros((h, w, 4), np.uint8)})

        def blit(*a):
            self.blits += 1
            dibs["_gdi"]["bgra"][:] = screen
            return 1

        def draw(h, mem, how):
            self.prints += 1
            self.now += 0.04
            dibs[mem]["bgra"][:] = page
            return how == 2
        self.b._ensure_gdi, self.b._zoom, self.d.PrintWindow = gdi, lambda h: 1.0, draw
        self.d.GetDC = self.d.ReleaseDC = lambda *a: 1
        W._WIN.gdi32 = types.SimpleNamespace(BitBlt=blit, GdiFlush=lambda: 1)
        p = mock.patch.object(W.time, "monotonic", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)

    def shot(self):
        return self.b._grab_screen(1000, 700)

    def test_its_own_picture_where_it_stands(self):
        self.assertEqual(self.shot()[300, 300, 0], 9)
        self.b.hold(PAGE)
        px = self.shot()
        self.assertEqual((px[50, 100, 0], px[649, 899, 2], px[49, 100, 0], px[650, 899, 0]), (200, 200, 9, 9))

    def test_plain_way_when_nothing_covers_it(self):
        self.d.z = [PAGE, HIS]
        self.b.hold(PAGE)
        self.shot()
        self.b.glimpse()
        self.assertEqual((self.prints, self.blits), (0, 2))

    def test_glimpses_stay_cheap(self):
        """画一次 40 毫秒：一秒看三十眼，最多一半时间在画，后面那张底图半秒才换一次。"""
        self.b.hold(PAGE)
        end, n = self.now + 1.0, 0
        while self.now < end:
            small, k = self.b.glimpse()
            self.now += 1 / 30
            n += 1
        self.assertTrue(8 <= self.prints <= 14 and self.blits <= 3, (n, self.prints, self.blits))
        self.assertEqual((small[300 // k, 300 // k], small[10 // k, 10 // k]), (200, 9))

    def test_a_stuck_window_is_not_waited_for(self):
        self.b.hold(PAGE)
        self.shot()
        self.d.hung = {PAGE}
        self.assertEqual((self.shot()[300, 300, 0], self.prints), (200, 1))

    def test_an_old_program_the_system_enlarges(self):
        self.b._zoom = lambda h: 0.5
        with mock.patch.object(self.b, "_ensure_gdi", lambda w, h, s: {"mem": s, "bgra": np.arange(h * w * 4, dtype=np.uint32).reshape(h, w, 4)}):
            self.d.PrintWindow = lambda *a: 1
            got = self.b._paint(PAGE, (100, 50, 900, 650), "_gdi_held")
        self.assertEqual((got.shape, got[3, 5, 0]), ((600, 800, 4), (1 * 800 + 2) * 4))


class Cover(unittest.TestCase):
    def test_least(self):
        me = (0, 0, 100, 100)
        self.assertEqual(W.least_covered(me, []), [])
        self.assertEqual(W.least_covered(me, [(0, 0, 100, 50)]), [])
        self.assertEqual(W.least_covered(me, [(-9, -9, 200, 200), (0, 0, 50, 100)]), [0])      # 只动一个就够
        self.assertEqual(W.least_covered(me, [(0, 0, 60, 100), (40, 0, 100, 100)]), [0])
        self.assertEqual(W.least_covered(me, [(0, 0, 60, 100), (40, 0, 100, 100)], {0}), [1])
        self.assertEqual(W.least_covered(me, [(0, 0, 100, 100)], {0}), [])

    def test_a_late_press_never_comes(self):
        """等不及了就作废；已经按下去的不能说没按。"""
        from desktop.backends.uia import UIAFinder
        f = UIAFinder()
        f._run_pattern = lambda name, args, timeout: args[-1].setdefault("who", "UIA.Invoke") and None
        self.assertEqual(f.invoke_in(1, 2, 3), "UIA.Invoke")
        kept = []
        f._run_pattern = lambda name, args, timeout: kept.append(args[-1])
        self.assertIsNone(f.invoke_in(1, 2, 3))
        self.assertNotEqual(kept[0].setdefault("who", "UIA.Invoke"), "UIA.Invoke")


if __name__ == "__main__":
    unittest.main()
