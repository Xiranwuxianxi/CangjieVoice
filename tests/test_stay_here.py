"""他说的就是眼前这个网页里的事：不切走、不点标签栏；走丢了切回来，网页没了就停下，不去点别的软件。真考试里出过的错。"""
from __future__ import annotations

import sys
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from desktop import longjob  # noqa: E402
from desktop.scene import Scene, TabInfo, WindowInfo  # noqa: E402
from test_longjob import NEXT, Moving  # noqa: E402

JOB = "请在当前网页玩这个小游戏：点击“开始”一次，每关自动开始，看到结算画面就停下，不要切换窗口"
END = 'done "全部五关都过了，结算出来了。"\n'


class StayHere(unittest.TestCase):
    def play(self, *rounds, text=JOB, change=None, box=(0, 40, 1000, 1000), own=False):
        """change(第几下, 桌面)：做完第几下以后，桌面变成什么样。"""
        me, desk = Moving(*rounds), {"front": 50, "tabs": [("小游戏", True)], "open": True}
        self.addCleanup(me.stop)
        b, real, me.back = me.screen, me.screen.execute, []

        def scene():
            ws = [WindowInfo(2, 60, "CC Switch", "CC Switch", foreground=desk["front"] == 60)]
            if desk["open"]:
                ws.insert(0, WindowInfo(1, 50, "小游戏 - Edge", "Microsoft Edge", foreground=desk["front"] == 50))
            return Scene(ws, [TabInfo(i + 1, 50, n, i, on, "W1") for i, (n, on) in enumerate(desk["tabs"])] if desk["open"] else [])

        def execute(cmd, mode):
            res = real(cmd, mode)
            if change and cmd.verb in ("click", "drag"):
                change(sum(c.verb in ("click", "drag") for c in me.done), desk)
            return res

        def window_op(win, op):
            me.back.append(win.title)
            desk["front"] = win.hwnd
            return True

        def switch_tab(tab):
            me.back.append(tab.name)
            desk["tabs"] = [(n, n == tab.name) for n, _ in desk["tabs"]]
            return True
        me.held, b.own_mouse, b.busy_here = [], own, lambda: desk["front"] == 50
        b.hold = lambda hwnd: me.held.append(hwnd) or True
        b.user_idle_ms = lambda: 0 if own and desk["front"] == 60 else 60_000
        b.scene, b.execute, b.window_op, b.switch_tab, b.front_box = scene, execute, window_op, switch_tab, lambda: box
        b.foreground_info = lambda: ("小游戏 - Edge", "Microsoft Edge") if desk["front"] == 50 and desk["open"] else ("CC Switch", "CC Switch")
        me.reply = me.handle_turn(text, say_fn=lambda t, *_: me.said.append(t) or {})["reply"]
        me.clicked = [x for v, x in me.did() if v == "click"]
        me.notes = "\n".join("\n".join(r.history) for r in me.planner.requests)
        return me

    def test_the_page_is_gone_so_it_stops(self):
        """真实出过的错：网页关掉以后，它切到 CC Switch 点了几下，又去点百度网盘。"""
        for how in ({"open": False, "front": 60}, {"tabs": [("新建标签页", True)]}):
            me = self.play('click 500 500 "开始"\n', 'go W2 "CC Switch"\n', 'click 500 300 "用量"\n', 'click 500 400 "百度网盘"\n', END,
                           change=lambda n, d, how=how: d.update(how))
            self.assertEqual((me.clicked, me.back), (["开始"], []), how)
            self.assertIn("不见了", me.reply)

    def test_it_comes_back_when_it_wandered_off(self):
        me = self.play('click 500 500 "开始"\n', 'click 500 300 "用量"\n', 'click 500 600 "第一题"\n', *[END] * 3,
                       change=lambda n, d: n == 1 and d.update(front=60))
        self.assertEqual((me.clicked, me.back), (["开始", "第一题"], ["小游戏 - Edge"]))
        self.assertIn("已经切回来了", me.notes)
        me = self.play('click 500 500 "开始"\n', 'click 500 300 "保留"\n', 'click 500 600 "第一题"\n', *[END] * 3,
                       change=lambda n, d: n == 1 and d.update(tabs=[("小游戏", False), ("新建标签页", True)]))
        self.assertEqual((me.clicked, me.back), (["开始", "第一题"], ["小游戏"]))

    def test_he_works_elsewhere_and_it_carries_on(self):
        """两个鼠标各用各的：他切去别的窗口、手一直没停，这边照样在原来那个网页里做，不抢窗口，也不停下等他。"""
        t = time.monotonic()
        me = self.play('click 500 500 "开始"\n', 'click 500 300 "第一题"\n', 'click 500 600 "第二题"\n', *[END] * 3, own=True,
                       change=lambda n, d: n == 1 and d.update(front=60))
        self.assertEqual((me.clicked, me.back), (["开始", "第一题", "第二题"], []))
        self.assertEqual(me.held, [50, 0])      # 干完就松开
        self.assertNotIn("用户刚", me.notes)
        self.assertLess(time.monotonic() - t, 5)

    def test_it_does_not_leave_or_touch_the_tabs(self):
        me = self.play('click 500 500 "开始"\n', 'click 240 52\n', 'go W2 "CC Switch"\n', 'click 500 600 "第一题"\n', *[END] * 3)
        self.assertEqual((me.clicked, me.back), (["开始", "第一题"], []))
        self.assertIn("标签页和窗口按钮", me.notes)
        self.assertIn("不用切到别处", me.notes)

    def test_a_page_that_renames_itself_is_still_here(self):
        me = self.play('click 500 500 "开始"\n', 'click 500 300 "第一题"\n', 'click 500 600 "第二题"\n', *[END] * 3,
                       change=lambda n, d: d.update(tabs=[(f"第 {n} 关", True)]))
        self.assertEqual((me.clicked, me.back), (["开始", "第一题", "第二题"], []))

    def test_jobs_across_windows_go_where_they_need_to(self):
        """要去别处的活照旧：说了记到备忘录、下载、装软件的，都不拦。"""
        me = self.play('click 500 500 "价格"\n', 'go W2 "CC Switch"\n', *[END] * 3, text="看当前网页，把价格一个个抄到 CC Switch 里，全部抄完为止")
        self.assertEqual(me.back, ["CC Switch"])
        for said in ("把这张报名表填完", JOB):
            self.assertTrue(longjob.stays(said), said)
        for said in ("把这个页面的表单填好，不懂的去网上查一下", "把这个软件装好", "把下载文件夹里的图片按月份整理好", "看这个网页，把价格记到备忘录里"):
            self.assertFalse(longjob.stays(said), said)
        self.assertFalse(longjob.stays(JOB, ("打开微信看一下",)))


class HisHands(unittest.TestCase):
    """非得用真鼠标的那一下，三个系统都走这里：等他手停下来。"""

    def wait(self, idle, spots=((5, 5),)):
        from desktop.backends.base import DesktopBackend
        clock, at, idles = [0.0], list(spots), list(idle)
        b = mock.Mock(user_idle_ms=lambda: idles.pop(0) if len(idles) > 1 else idles[0], cursor_position=lambda: at.pop(0) if len(at) > 1 else at[0], emergency_stop=lambda: False)
        with mock.patch("desktop.backends.base.time.monotonic", lambda: clock[0]), mock.patch("desktop.backends.base.time.sleep", lambda s: clock.__setitem__(0, clock[0] + s)):
            DesktopBackend.his_hands_off(b)
        return clock[0]

    def test_it_waits_until_his_hands_are_still(self):
        self.assertEqual(self.wait([5000]), 0.0)
        self.assertGreater(self.wait([0, 100, 200, 1600]), 0.2)
        with self.assertRaisesRegex(OSError, "他正在用"):
            self.wait([10])
        self.assertGreater(self.wait([None], [(i, 0) for i in range(8)]), 1.4)      # 问不出来的系统：看光标停没停
        self.assertEqual(self.wait([None], [None]), 0.0)      # 光标也看不到的，不干等

    def test_no_value_hides_a_function_of_the_same_name(self):
        """真出过的错：新加的变量跟原来的一个函数同名，一到要核对的步骤就崩。"""
        import ast
        for path in (Path(__file__).resolve().parents[1] / "desktop").rglob("*.py"):
            for c in [n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.ClassDef)]:
                defs = {f.name for f in c.body if isinstance(f, ast.FunctionDef) and not f.decorator_list}
                for t in [t for n in ast.walk(c) if isinstance(n, (ast.Assign, ast.AnnAssign)) for t in (n.targets if isinstance(n, ast.Assign) else [n.target])]:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                        self.assertNotIn(t.attr, defs, f"{path.name} {c.name} 第 {t.lineno} 行")


if __name__ == "__main__":
    unittest.main()
