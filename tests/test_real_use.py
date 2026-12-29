"""翻他真实用过的记录找出来的毛病：每条都拿该改的、不该动的两边一起考，三种电脑都走一遍。电脑、模型都是假的，句子都是编的。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop.scene import Scene, TabInfo, WindowInfo  # noqa: E402
from tests.test_short import Brain  # noqa: E402

KINDS = (Platform.MACOS, Platform.WINDOWS, Platform.LINUX)
NAMES = {Platform.MACOS: ("Safari", "WeChat", "TextEdit"), Platform.WINDOWS: ("chrome.exe", "Weixin.exe", "notepad.exe"), Platform.LINUX: ("google-chrome", "wechat", "gnome-text-editor")}


def lines(text):
    return [x.strip() for x in text.strip().splitlines()]


class Desk(FakeBackend):
    """最前面是浏览器，开着四页；后面还有一个聊天窗口、一个记事本。关了就真的没了。deaf：头几下关闭快捷键没反应。"""

    def __init__(self, plat, deaf=0, listed=True, front=0):
        web, chat, note = NAMES[plat]
        self.wins = [[11, "", web], [22, "微信", chat], [33, "购物单", note]]
        self.wins = self.wins[front:] + self.wins[:front]
        self.pages, self.gone, self.deaf, self.listed = ["天气", "菜谱", "地图", "新闻"], [], deaf, listed
        super().__init__(1400, 900, platform=plat, process_name=web, window_title="天气", elements=[])

    def name(self, w):
        return (self.pages[0] if self.pages else "") if w[0] == 11 else w[1]

    def foreground_info(self):
        return (self.name(self.wins[0]), self.wins[0][2]) if self.wins else ("", "")

    def scene(self):
        if not self.listed:
            return None
        return Scene([WindowInfo(i + 1, w[0], self.name(w), w[2], foreground=i == 0) for i, w in enumerate(self.wins)],
                     [TabInfo(i + 1, 11, t, i, i == 0, "W1") for i, t in enumerate(self.pages)])

    def close_tab(self, tab):
        self.pages.remove(tab.name)
        self.gone.append(tab.name)
        return True

    def select_tab(self, tab):
        return True

    def window_op(self, win, op):
        if op in ("close", "quit"):
            self.gone.append(win.title)
            self.wins = [w for w in self.wins if w[0] != win.hwnd]
        return True

    def _apply(self, cmd, mode):
        if cmd.verb == "press" and cmd.keys[-1] in ("w", "f4", "q"):
            if self.deaf:
                self.deaf -= 1
            elif self.wins and self.wins[0][0] == 11 and len(self.pages) > 1:
                self.gone.append(self.pages.pop(0))
            elif self.wins:
                self.gone.append(self.wins.pop(0)[1])
        return "ok"


def closes(said, *rounds, **k):
    b = Desk(**k)
    r = DesktopRunner(b, planner=FakePlanner([x + "\n" for x in rounds] + ['done "弄好了"\n'] * 4), mode="drive", input_guard_ms=0, max_rounds=len(rounds) + 1, text_first="off",
                      cursor=False, confirm=lambda *_: True)
    # 只考模型那条路上的数量核对：本机规则先办掉的，本来就只关一个
    r._window_fast = r._tab_fast = lambda *a: None
    return b, r.run(said)


class CloseOne(unittest.TestCase):
    ONE = lines("""
        把这页关掉
        关掉现在这页
        帮我把这个标签页关了呗
        那个，嗯，就是，关掉现在这页，然后看看下面有什么
        我都说了把这页关掉
        都几点了，把这个窗口关了吧
        把第三个标签页关一下
        这一页不要了，换下一个看看
        把那个叉掉
        把刚才打开的那个网页关掉
        把菜谱那个页面关了
        你先把这个关了，然后帮我看看天气怎么样
        呃你把那个，把那个页面，关掉，关掉现在这页，我们继续
        我说把这页关掉
        看完了，关掉吧
        这个视频看完了把它关了
        不是让你关微信，是把这个网页关掉
        把右边那个窗口关掉，左边的别关
        把广告那个窗口叉掉
        把这个窗口关了我要睡觉了
        那这页没用了你关一下
        关一下这个页面，然后跟我说说新闻
    """)
    MANY = lines("""
        关掉这三个
        全关了
        都关了吧
        把这几个标签页都关掉
        把所有窗口关掉
        其他的标签页帮我关掉
        除了这个别的都关了
        把剩下的关了
        这三个标签页，帮我关了
        一个一个给我关掉
        一直关到只剩最后一页
        把没用的标签页清理一下
        把这些网页关了
        只留这一个，别的叉掉
        挨个关掉
        把淘宝的那几页全关了
        左边三个窗口关了
        统统关掉
        把那些没看的网页都给我关了
        开着的窗口全部关闭
        后面那三页关掉吧
    """)

    def test_one_means_one(self):
        """真实出过的错：一句又长又断的话里夹着“关掉现在这页”，关掉了七个窗口和标签页。"""
        for plat in KINDS:
            key = "cmd+w" if plat is Platform.MACOS else "ctrl+w"
            for said in self.ONE:
                for rounds in (("press %s\npress %s\npress %s\nclose W2" % (key, key, key),), ("press " + key, "press " + key, "close W2"), ("close T1", "close T2", "close W2")):
                    with self.subTest(plat=plat.value, said=said, rounds=rounds):
                        b, rep = closes(said, *rounds, plat=plat)
                        self.assertEqual(len(b.gone), 1, b.gone)
                        if rep.route == "planner":      # 本机规则一下就办完的，没有第二下可问
                            self.assertRegex(rep.done, "也要关掉吗？$")

    def test_many_means_many(self):
        for plat in KINDS:
            key = "cmd+w" if plat is Platform.MACOS else "ctrl+w"
            for said in self.MANY:
                with self.subTest(plat=plat.value, said=said):
                    b, rep = closes(said, "press " + key, f"press {key}\npress {key}", plat=plat)
                    self.assertEqual((b.gone, rep.done), (["天气", "菜谱", "地图"], "弄好了"))

    def test_as_many_as_he_named(self):
        for plat in KINDS:
            for said, n in (("关掉微信和记事本", 2), ("把微信关了，再把记事本关了", 2), ("这个关掉，那个也关了", 2), ("把微信、记事本、浏览器关了", 3), ("关掉微信然后关掉记事本", 2)):
                with self.subTest(plat=plat.value, said=said):
                    b, rep = closes(said, "close W3", "close W2", "close W1", plat=plat)
                    self.assertEqual(len(b.gone), n, b.gone)

    def test_one_that_did_not_close_is_tried_again(self):
        """头一下没关掉，换个办法再关还是同一个，不许多问；列不出窗口的电脑上按次数算。"""
        for plat in KINDS:
            key = "alt+f4" if plat is not Platform.MACOS else "cmd+w"
            b, rep = closes("那个，把现在这页关掉", "press " + key, "press " + key, plat=plat, deaf=1)
            self.assertEqual((b.gone, rep.done), (["天气"], "弄好了"))
            b, rep = closes("那个，把现在这页关掉", "press " + key, "press " + key, plat=plat, listed=False)
            self.assertEqual(len(b.gone), 1)
            self.assertRegex(rep.done, "也要关掉吗？$")

    def test_yes_closes_the_one_it_asked_about(self):
        for plat in KINDS:
            for said, left in (("对", 2), ("关吧", 2), ("要的", 2), ("不用", 3)):
                with self.subTest(plat=plat.value, said=said):
                    b = Desk(plat)
                    r = DesktopRunner(b, planner=FakePlanner(["close T1\nclose T2\n", 'close T1\ndone "关掉了。"\n']), mode="drive", input_guard_ms=0, max_rounds=1, text_first="off", cursor=False, confirm=lambda *_: True)
                    r._window_fast = r._tab_fast = lambda *a: None
                    me = Brain(r)
                    self.assertIn("「菜谱」也要关掉吗", me.turn("那个，把现在这页，关掉，我们接着看")["reply"])
                    del r._window_fast, r._tab_fast
                    me.turn(said)
                    self.assertEqual(len(b.pages), left, (b.gone, b.log))


if __name__ == "__main__":
    unittest.main()
