"""Linux（X11）自己的鼠标：谁寄事件、谁用第二套鼠标、谁只能借用户的；认准一个被盖住的窗口。假的 X 服务器，哪个系统上都能跑。
真的点没点到，是在云端 Linux 上用真 Chrome、GTK、Qt、Tk、xterm 配五种窗口管理器测的。"""
from __future__ import annotations

import unittest
from unittest import mock

import numpy as np

from desktop.backends import linux
from desktop.protocol import ActionCommand

ROOT, WM = 1, 1 << 21
WEB, GTK, QT, TERM, JAVA = (n << 21 | 2 for n in (3, 4, 5, 6, 7))
MENU, WEB2 = 3 << 21 | 9, 3 << 21 | 40
FRAME = {w: WM + 10 + i for i, w in enumerate((WEB, GTK, QT, TERM, JAVA, WEB2))}


class FakeX:
    """窗口从下往上排；每个软件窗口外面套一层框（上边 20 像素是标题栏）。"""
    same = staticmethod(linux.OwnMouse.same)

    def __init__(self, *stack, active=0):
        self.root, self.xi, self.xt, self.xc = ROOT, True, True, True
        self.boxes, self.stack, self.now, self.did = {}, [], active, []
        self.kinds = {WEB: "web", WEB2: "web", GTK: "", QT: "qt", TERM: "", JAVA: "no", MENU: "web"}
        self.props = {}
        self.hidden, self.have_pointer, self.drag_at = set(), True, None
        for w, box in stack:
            self.boxes[w] = box
            self.stack.append(w)

    def _top(self, w):
        return w if w == MENU else FRAME[w]

    def tree(self, w):
        return (0, [self._top(k) for k in self.stack]) if w == ROOT else (ROOT, [])

    def path(self, x, y):
        for w in reversed(self.stack):
            left, top, right, bottom = self.boxes[w]
            if w not in self.hidden and left <= x < right and top - (0 if w == MENU else 20) <= y < bottom:
                return [w] if w == MENU else [FRAME[w]] if y < top else [FRAME[w], w]
        return []

    def client(self, top):
        return next((w for w, f in FRAME.items() if f == top or w == top), 0)

    def prop(self, w, name):
        return [1] if name == "WM_STATE" and w in FRAME else self.props.get((w, name), [])

    loose = staticmethod(lambda w: w == MENU)
    inner = staticmethod(lambda w, x, y: w)
    top = _top

    def box(self, w): return self.boxes.get(w)
    def shown(self, w): return w in self.boxes and w not in self.hidden or w in [self._top(k) for k in self.stack]
    def active(self): return self.now
    def kind(self, w): return self.kinds[w]
    def ready(self): return self.have_pointer
    def layout(self): pass
    def together(self): self.did.append("together")
    def dragging(self): return 77 if self.drag_at is not None and sum(d[0] == "send" for d in self.did) > self.drag_at else 0
    def code(self, name): return {"ctrl": 37, "shift": 50, "Escape": 9}.get(name, 100)
    def paste(self, onto, top, trim=()):
        if onto is not None:
            self.did.append(("paste", top))
        return next((w for w in self.stack if self._top(w) == top), None) not in self.hidden

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a: self.did.append((name, *a))


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(linux.time, "sleep", lambda s: None).start()

    def backend(self, *stack, active=TERM):
        b = linux.LinuxBackend(session="x11")
        b._hand = x = FakeX(*stack, active=active)
        b._ensure_watch = lambda: None
        b.ran = []
        b._run = lambda args, *_: b.ran.append(args) or b""
        return b, x

    def cmd(self, verb, **k):
        return ActionCommand(verb=verb, **k)

    SIDE = (WEB, (0, 20, 1000, 800)), (TERM, (1100, 20, 1500, 400))

    def names(self, x):
        return [d[0] if isinstance(d, tuple) else d for d in x.did]


class Ghost(Base):
    def test_browser_click_is_sent_and_told_it_has_focus_first(self):
        """先说“你有焦点了”再点，不然 Chrome 会自己跳到最前面、抢走用户的焦点。"""
        b, x = self.backend(*self.SIDE)
        self.assertIn("click @ 100,200", b._ghost(self.cmd("click", x=100, y=200)))
        self.assertEqual(x.did[0], ("focus", WEB, True))
        self.assertEqual([d[2] for d in x.did[1:]], [linux.MOVE, linux.PRESS, linux.RELEASE])
        self.assertEqual({d[1] for d in x.did}, {WEB})
        self.assertEqual(b.ran, [])      # xdotool 一次都没用：用户的鼠标没人碰

    def test_window_in_use_needs_no_fake_focus(self):
        b, x = self.backend(*self.SIDE, active=WEB)
        b._ghost(self.cmd("click", x=100, y=200))
        self.assertNotIn("focus", self.names(x))

    def test_buttons_modifiers_and_double(self):
        b, x = self.backend(*self.SIDE)
        b._ghost(self.cmd("click", x=5, y=30, button="right", keys=("ctrl",)))
        self.assertEqual(x.did[-2], ("send", WEB, linux.PRESS, 5, 30, 3, 4))
        self.assertEqual(x.did[-1], ("send", WEB, linux.RELEASE, 5, 30, 3, 4 | 1024))
        x.did.clear()
        b._ghost(self.cmd("double", x=5, y=30))
        self.assertEqual(sum(d[2:3] == (linux.PRESS,) for d in x.did), 2)
        x.did.clear()
        b._ghost(self.cmd("scroll", x=5, y=30, direction="up", amount=3))
        self.assertEqual([d[5] for d in x.did if d[2] == linux.PRESS], [4, 4, 4])

    def test_drag_keeps_the_button_down_along_the_whole_path(self):
        b, x = self.backend(*self.SIDE)
        c = self.cmd("drag", x=100, y=200, x2=300, y2=400, path=((100, 200), (300, 200), (300, 400)))
        self.assertIsNotNone(b._ghost(c))
        moves = [d for d in x.did if d[0] == "send" and d[2] == linux.MOVE][1:]
        self.assertEqual({d[6] for d in moves}, {256})
        self.assertIn((300, 200), [d[3:5] for d in moves])
        self.assertEqual(x.did[-1], ("send", WEB, linux.RELEASE, 300, 400, 1, 256))

    def test_dragging_something_out_is_called_off_and_left_to_the_real_mouse(self):
        """网页里能拖的东西一拖起来只认用户的鼠标：趁没放下按 Esc 退掉，松手也松在原处。"""
        b, x = self.backend(*self.SIDE)
        x.drag_at = 3
        self.assertIsNone(b._ghost(self.cmd("drag", x=100, y=200, x2=300, y2=400)))
        self.assertIn(("tap", [9], WEB), x.did)
        self.assertEqual(x.did[-1], ("send", WEB, linux.RELEASE, 100, 200, 1, 256))

    def test_the_same_drag_again_uses_the_real_mouse(self):
        """寄了没拖动，又来同样的一下：别再寄，换真鼠标。换个地方的照样寄。"""
        b, x = self.backend(*self.SIDE)
        self.assertIsNotNone(b._ghost(self.cmd("drag", x=100, y=200, x2=300, y2=400)))
        x.did.clear()
        self.assertIsNone(b._ghost(self.cmd("drag", x=104, y=198, x2=301, y2=404)))
        self.assertEqual(x.did, [])
        for c in ((100, 200, 500, 400), (300, 200, 500, 400)):
            self.assertIsNotNone(b._ghost(self.cmd("drag", x=c[0], y=c[1], x2=c[2], y2=c[3])))

    def test_dragging_a_self_drawn_title_bar_is_left_to_the_real_mouse(self):
        b, x = self.backend(*self.SIDE)
        self.assertIsNone(b._ghost(self.cmd("drag", x=300, y=30, x2=400, y2=300)))
        self.assertEqual(x.did, [])
        x.props[WEB, "_NET_FRAME_EXTENTS"] = [1, 1, 20, 1]      # 标题栏是窗口管理器画的：顶上那条就是网页
        self.assertIsNotNone(b._ghost(self.cmd("drag", x=300, y=30, x2=400, y2=300)))

    def test_other_apps_get_the_second_pointer(self):
        b, x = self.backend((GTK, (0, 20, 1000, 800)), self.SIDE[1])
        self.assertIn("第二个鼠标", b._ghost(self.cmd("click", x=100, y=200)))
        self.assertEqual(x.did, [("push", 100, 200), ("press", 100, 200, 1), ("lift", 1)])
        x.did.clear()
        self.assertIn("第二把键盘", b._ghost(self.cmd("type", text="你好")))
        self.assertEqual(x.did, [("push", 100, 200), ("focus", GTK, True), ("listen", True), ("write", "你好", 0, GTK), ("listen", False), ("focus", GTK, False)])      # 打完就不听了

    def test_nothing_is_sent_when_it_cannot(self):
        java = (JAVA, (0, 20, 1000, 800))
        for stack, at, pointer in ((self.SIDE, (1050, 700), True), (self.SIDE, (1200, 10), True), ((java, self.SIDE[1]), (100, 200), True),
                                   (((GTK, java[1]), self.SIDE[1]), (100, 200), False)):      # 桌面、标题栏、没把握的软件、加不了第二个鼠标
            with self.subTest(at=at):
                b, x = self.backend(*stack)
                x.have_pointer = pointer
                self.assertIsNone(b._ghost(self.cmd("click", x=at[0], y=at[1])))
                self.assertEqual((x.did, b.ran), ([], []))
        self.assertIsNone(b._ghost(self.cmd("open", text="计算器")))

    def test_qt_wheel_needs_the_second_pointer(self):
        b, x = self.backend((QT, (0, 20, 1000, 800)), self.SIDE[1])
        self.assertIn("寄给窗口", b._ghost(self.cmd("click", x=100, y=200)))
        self.assertIn("第二个鼠标", b._ghost(self.cmd("scroll", x=100, y=200, direction="down", amount=1)))

    def test_typing_follows_the_last_click_until_the_user_moves_on(self):
        b, x = self.backend(*self.SIDE)
        b._ghost(self.cmd("click", x=100, y=200))
        self.assertIn("寄给窗口", b._ghost(self.cmd("type", text="ab")))
        self.assertEqual(x.did[-1], ("write", "ab", WEB))
        self.assertIn("ctrl+a", b._ghost(self.cmd("press", keys=("ctrl", "a"))))
        self.assertEqual(x.did[-1], ("tap", [37, 100], WEB))
        x.now = GTK      # 用户换了个窗口：没指明的字该打在他眼前
        self.assertIsNone(b._ghost(self.cmd("type", text="cd")))
        self.assertIsNone(b._ghost(self.cmd("press", keys=("enter",))))

    def test_keys_for_the_desktop_are_really_pressed(self):
        b, x = self.backend(*self.SIDE)
        b._ghost(self.cmd("click", x=100, y=200))
        for keys in (("win", "d"), ("alt", "tab"), ("alt", "f4"), ("ctrl", "alt", "t"), ("printscreen",)):
            with self.subTest(keys=keys):
                self.assertTrue(b._for_system(keys))
        for keys in (("ctrl", "t"), ("alt", "left"), ("f5",), ("esc",)):
            self.assertFalse(b._for_system(keys), keys)

    def test_a_real_key_goes_to_the_window_just_clicked(self):
        """alt+f4 只能真的按：得先让刚点过的窗口到最前面，不然关掉的是用户正在用的。按给桌面的不用。"""
        for keys, want in ((("alt", "f4"), 1), (("win", "d"), 0)):
            b, x = self.backend(*self.SIDE)
            b._ghost(self.cmd("click", x=100, y=200))
            c = self.cmd("press", keys=keys)
            self.assertIsNone(b._ghost(c))
            with mock.patch.object(linux, "IS_LINUX", True):
                b._drive(c)
            self.assertEqual(b.ran.count(linux.xdotool_activate_args(str(WEB))), want, keys)
            self.assertEqual(b.ran[-1][1], "key")

    def test_same_app_other_window(self):
        """用户正用着同一个浏览器的另一个窗口：Chrome 分得清；Qt、GTK 的键盘会跟着跑，不碰。"""
        b, x = self.backend(*self.SIDE, (WEB2, (1100, 420, 1500, 800)), active=WEB2)
        self.assertIsNotNone(b._ghost(self.cmd("click", x=100, y=200)))
        x.kinds[WEB] = "qt"
        self.assertIsNone(b._ghost(self.cmd("click", x=100, y=200)))

    def test_wayland_keeps_the_old_way(self):
        b = linux.LinuxBackend(session="wayland")
        self.assertIsNone(b._ghost(self.cmd("click", x=1, y=1)))
        self.assertFalse(b.hold(WEB))
        self.assertTrue(b.busy_here())
        with mock.patch.object(linux, "which", lambda c: None):
            self.assertIn("Wayland", b.doctor()["own_mouse"])


class Hold(Base):
    COVERED = (WEB, (0, 20, 1000, 800)), (TERM, (50, 70, 900, 700))

    def test_covered_browser_still_gets_it(self):
        b, x = self.backend(*self.COVERED)
        self.assertTrue(b.hold(WEB))
        self.assertFalse(b.busy_here())
        self.assertEqual(b.front_box(), (0, 20, 1000, 800))
        for c in (self.cmd("click", x=100, y=200), self.cmd("type", text="a"), self.cmd("press", keys=("enter",)), self.cmd("scroll", direction="down", amount=1)):
            self.assertIn("寄给窗口", b._ghost(c), c.verb)
        self.assertEqual({d[1] for d in x.did if d[0] in ("send", "focus")}, {WEB})
        x.now = WEB
        self.assertTrue(b.busy_here())

    def test_covered_others_borrow_the_mouse_after_coming_to_the_front(self):
        """做不到就借用户的鼠标，但得先把认准的窗口叫到最前面：不然这一下点在盖着它的窗口上。"""
        b, x = self.backend((GTK, (0, 20, 1000, 800)), self.COVERED[1])
        self.assertTrue(b.hold(GTK))
        self.assertIsNone(b._ghost(self.cmd("click", x=100, y=200)))
        self.assertIsNone(b._ghost(self.cmd("type", text="a")))
        self.assertNotIn("push", self.names(x))
        with mock.patch.object(linux, "IS_LINUX", True):
            b._drive(self.cmd("click", x=100, y=200))
        did = [r for r in b.ran if "getmouselocation" not in r]
        self.assertEqual(did[0], linux.xdotool_activate_args(str(GTK)))
        self.assertIn("click", did[1])
        self.assertEqual(did[2:], [linux.xdotool_activate_args(str(TERM))])      # 做完把他的窗口还回去

    def test_it_ends(self):
        b, x = self.backend(*self.COVERED)
        b.hold(WEB)
        b._ghost(self.cmd("click", x=100, y=200))
        self.assertFalse(b.hold(0))
        self.assertIn(("focus", WEB, False), x.did)      # 收回“你有焦点了”
        self.assertIn("together", x.did)
        self.assertTrue(b.busy_here())
        self.assertIsNone(b.front_box())

    def test_minimized_cannot_be_held(self):
        b, x = self.backend(*self.COVERED)
        x.hidden.add(WEB)
        self.assertFalse(b.hold(WEB))
        self.assertFalse(b.hold(999 << 21))
        self.assertEqual(b._held, 0)

    def test_picture_has_the_window_then_its_own_menus(self):
        b, x = self.backend(*self.COVERED, (MENU, (100, 100, 200, 200)))
        b.hold(WEB)
        x.did.clear()
        with mock.patch.object(x, "client", wraps=x.client, create=True) as looked:
            b._paste(np.zeros((4, 4, 4), np.uint8))
            self.assertEqual([d for d in x.did if d[0] == "paste"], [("paste", FRAME[WEB]), ("paste", MENU)])      # 盖着它的终端不贴
            looked.reset_mock()
            b._paste(np.zeros((4, 4, 4), np.uint8))
            self.assertNotIn(mock.call(FRAME[TERM]), looked.mock_calls)      # 是不是它弹的，一个窗口只查一次

    def test_glimpse_and_grab_paste_only_while_held(self):
        b, x = self.backend(*self.COVERED)
        seen = []

        class Screen:
            def grab(self, take=None, paste=None):
                seen.append(paste)
                return np.zeros((2, 2, 3), np.uint8) if take is None else take(np.zeros((900, 900, 4), np.uint8))
        b._xlib = Screen()
        with mock.patch.object(linux, "IS_LINUX", True):
            b.glimpse(), b.grab()
            b.hold(WEB)
            b.glimpse(), b.grab()
        self.assertEqual([p is not None for p in seen], [False, False, True, True])

    def test_names_and_elements_are_about_the_held_window(self):
        b, x = self.backend(*self.COVERED)
        b.hold(WEB)
        asked = []
        b._run = lambda args, *_: asked.append(args) or (b"42" if args[1] == "getwindowpid" else "账单".encode())
        with mock.patch.object(b, "_proc_name", lambda pid: "chrome"):
            self.assertEqual(b.foreground_info(), ("账单", "chrome"))
        self.assertEqual({a[2] for a in asked}, {str(WEB)})
        done = mock.Mock(stdout="APP\tchrome\nWIN\t账单\tframe\nEL\tpush button\t提交\t1\t2\t30\t40\ttrue\tfalse\n".encode())
        with mock.patch.object(linux, "IS_LINUX", True), mock.patch.object(linux.subprocess, "run", return_value=done) as run, \
                mock.patch.object(linux, "which", lambda c: "/usr/bin/" + c):
            self.assertEqual([e.name for e in b.elements()], ["提交"])
        self.assertEqual(run.call_args[0][0][-2:], ["42", "账单"])


class Kinds(unittest.TestCase):
    def test_toolkit(self):
        for maps, want in (("7f00 r--p 0 08:01 9 /opt/google/chrome/resources.pak\n", "web"), ("x /usr/share/code/chrome_100_percent.pak\n", "web"),
                           ("x /usr/lib/libQt6XcbQpa.so.6.4\n", "qt"), ("x /usr/lib/libgtk-3.so.0\n", ""), ("x /usr/lib/jvm/lib/server/libjvm.so\n", "no"),
                           ("x /opt/google/chrome/resources.pak\nx /usr/lib/libQt6XcbQpa.so.6\n", "web"), ("", "")):
            self.assertEqual(linux.toolkit(maps), want, maps)

    def test_atspi_script_still_compiles(self):
        compile(linux.ATSPI_SCRIPT, "atspi", "exec")


class Threads(unittest.TestCase):
    def test_told_that_several_threads_will_use_it_before_anything_else(self):
        """真出过：Ubuntu 22.04 上一个线程截屏、另一个看急停键，libX11 直接让整个程序退出。"""
        did, lib = [], mock.MagicMock()
        for n in ("XInitThreads", "XOpenDisplay", "XDefaultScreen"):
            setattr(lib, n, mock.Mock(side_effect=lambda *_, n=n: did.append(n) or 1))
        with mock.patch.object(linux, "IS_LINUX", True), mock.patch.object(linux.ctypes.util, "find_library", return_value="x"), \
                mock.patch.object(linux.ctypes.cdll, "LoadLibrary", return_value=lib):
            linux._Xlib()
        self.assertEqual(["XInitThreads", "XOpenDisplay"], did[:2])


class SlowApp:
    """假的 X 服务器加一个忙不过来的软件：按键先攒着，被问到或攒多了才认，认的时候看的是那一刻的键位表。"""
    SHIFT, PING = 50, 7

    def __init__(self, spare):
        self.map = {38: (97, 65), 39: (98, 66), 10: (49, 33), 65: (32, 32), 36: (0xFF0D, 0xFF0D), self.SHIFT: (0xFFE1, 0xFFE1), 121: (0x1008FF12, 0x1008FF12), **{c: (0, 0) for c in range(200, 200 + spare)}}
        self.queue, self.text, self.up, self.no, self.group = [], "", False, None, 1

    def catch_up(self):
        for code, down in self.queue:
            if code == self.SHIFT:
                self.up = bool(down)
            elif down:
                sym = self.map[code][self.up]
                self.text += {0xFF0D: "\n", 0: "□"}.get(sym) or chr(sym & 0xFFFFFF)
        self.queue = []

    XOpenDisplay = staticmethod(lambda _: 1)
    XCloseDisplay = XSync = XFlush = XSelectInput = XkbGetMap = staticmethod(lambda *_: 0)
    XStringToKeysym = staticmethod(lambda n: 0xFFE1 if n == b"Shift_L" else 0)

    def XkbKeycodeToKeysym(self, d, c, group, up):
        return self.map.get(c, (1, 1))[up]

    def XKeysymToKeycode(self, d, sym):
        return next((c for c, both in self.map.items() if sym and sym in both), 0)

    def XChangeKeyboardMapping(self, d, first, per, syms, n):
        for i in range(n):
            self.map[first + i] = tuple(syms[i * per:i * per + 2])

    def XTestFakeKeyEvent(self, d, code, down, _):
        self.queue.append((code, down))
        if len(self.queue) > 150:
            self.catch_up()

    def XSendEvent(self, d, win, *rest):
        self.catch_up()
        self.no = rest[-1]._obj.data[1]

    def XCheckTypedEvent(self, d, kind, got):
        got._obj.data[0], got._obj.data[1] = self.PING, self.no
        return 1

    def XkbGetState(self, d, dev, state):
        state[0] = self.group

    def XkbLockGroup(self, d, dev, to):
        self.group = to


class Typing(unittest.TestCase):
    def own(self, spare):
        own, app = object.__new__(linux.OwnMouse), SlowApp(spare)
        own.x = own.xt = app
        own.d, own.k, own.root, own.master, own._last, own._lent, own._mine, own._learnt, own._mute = 2, None, 1, 0, 0, {}, {}, set(), set()
        own.atom, own.prop = lambda n: app.PING, lambda w, n: [app.PING]
        for p in (mock.patch.object(linux.time, "sleep"),):
            p.start()
            self.addCleanup(p.stop)
        return own, app

    def test_a_slow_app_still_gets_every_character(self):
        for spare in (1, 3, 40):
            with self.subTest(spare=spare):
                own, app = self.own(spare)
                want = ""
                for s in ("小明 abAB1!", "小小明明", "一二三四五六七八九十\n一一二二", "哈哈哈哈"):
                    own.write(s, 0, 9, True)
                    want += s
                own.heard(9, 0)
                self.assertEqual((app.text, app.group), (want, 1))      # 打完换回他原来那种布局
                self.assertEqual(app.map[121][0], 0x1008FF12)      # 音量键还是音量键

    def test_keys_are_reused_and_given_back(self):
        own, app = self.own(40)
        own.write("小明", 0, 9, True)
        with mock.patch.object(own, "_map") as change:
            own.write("明小明", 0, 9, True)
        self.assertEqual([c.args[1] for c in change.call_args_list if c.args[1]], [])      # 写过的字不用再改键位表
        fresh, _ = self.own(0)
        fresh.x = fresh.xt = app      # 上一个程序没还：接着用，最后一起还
        fresh.write("大", 0, 9, True)
        own.d = own.k = None
        fresh._bye = None
        with mock.patch.object(linux.atexit, "unregister"):
            fresh.close()
        self.assertEqual({both for c, both in app.map.items() if c >= 200}, {(0, 0)})


if __name__ == "__main__":
    unittest.main()
