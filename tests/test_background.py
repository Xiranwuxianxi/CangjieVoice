"""旁边在放视频：不接话、不动屏幕；真对它说的一句都不能丢。都是离线的，不碰真电脑。"""
from __future__ import annotations

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import attention  # noqa: E402
import server  # noqa: E402
from desktop import heavy  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import ActionCommand, Platform, normalize_keys  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop.safety import SafetyGate  # noqa: E402
from desktop.scene import Scene, TabInfo, WindowInfo  # noqa: E402
from tests.test_converse import Brain, planner_runner  # noqa: E402

ROWS = [x.rstrip("\n").split("|") for x in (ROOT / "tests" / "door_phrases.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#"]
ASKS = "哈哈，有意思。你说的是什么情况？"      # 万一放进来一句，它多半会这样接


class Listener:
    """门口那道，时间自己拨。"""

    def __init__(self):
        self.now = 1000.0
        self.gate = attention.Gate(clock=lambda: self.now, own=server.parse_voice_volume_cmd, seen=lambda: ("Safari", "浏览器"))

    def hear(self, said):
        v = self.gate.judge(said)
        if v.ok:
            self.gate.took(v.text, v.sure or v.why == "hello")
        return v

    def used(self, ago):
        self.gate.took("打开微信")
        self.now += 1
        self.gate.replied("打开了。")
        self.now += ago
        return self


class Door(unittest.TestCase):
    # 真机上误接过的五句，都是视频里的；隔了多少秒照当时的记录
    FIVE = (("牛逼的体系。", 206), ("的关键一环短短一分钟", 20), ("也在最后关头背水一战。", 24), ("TTG 从眼前撤走。", 10),
            ("Go together, some super clouds probably around. And you can go to bed. So", 600))

    def test_the_five_that_got_in(self):
        for ago in (None, 5):
            for said, _ in self.FIVE:
                self.assertFalse((Listener().used(ago) if ago else Listener()).hear(said).ok, (said, ago))
        me = Listener().used(0)
        for said, gap in self.FIVE:
            me.now += gap
            self.assertFalse(me.hear(said).ok, said)

    def test_one_mistake_does_not_let_in_the_next(self):
        """就算头一句放错了、它还反问了一句，后面的也不能当成回答。"""
        for sure in (True, False):
            me = Listener()
            me.gate.took("牛逼的体系。", sure)
            me.gate.replied("你这是在忙什么？", chat=True)
            for said, _ in self.FIVE[1:]:
                me.now += 2
                self.assertFalse(me.hear(said).ok, (said, sure))

    def test_background_stays_out(self):
        singles, talks = [r[1] for r in ROWS if r[0] == "bg"], [r[1].split("=>") for r in ROWS if r[0] == "seq"]
        self.assertGreaterEqual(len(singles) + sum(map(len, talks)), 150)
        for ago in (None, 8, 20):
            got = [s for s in singles if (Listener().used(ago) if ago else Listener()).hear(s).ok]
            self.assertLessEqual(len(got) / len(singles), 0.11, got)
        for start in ("cold", "used", "chat"):      # 连着放，放进来一句它就接一句
            got = []
            for talk in talks:
                me = Listener().used(8) if start == "used" else Listener()
                if start == "chat":
                    me.gate.took("仓颉，我今天有点累")
                    me.gate.replied("那早点歇着。今天忙什么了？", chat=True)
                    me.now += 6
                for s in talk:
                    if me.hear(s).ok:
                        got.append(s)
                        me.now += 3
                        me.gate.replied(ASKS, chat=True)
                    me.now += 9
            self.assertLessEqual(len(got) / sum(map(len, talks)), 0.22, (start, got))

    def test_real_words_still_get_in(self):
        says = [r[1] for r in ROWS if r[0] == "say"]
        missed = [s for s in says if not Listener().used(60).hear(s).ok]
        self.assertLessEqual(len(missed), 1, missed)
        lost = []
        for kind, before, reply, ago, said in (r for r in ROWS if r[0] in ("next", "chat")):
            me = Listener()
            if not me.hear(before).ok:
                me.gate.took(before)
            me.now += 1.5
            me.gate.replied(reply, chat=kind == "chat")
            me.now += float(ago)
            if not me.hear(said).ok:
                lost.append((before, reply, said))
        self.assertEqual(lost, [])

    def test_both_small_models_are_shipped(self):
        """少带一个不报错，只是门口悄悄变松。"""
        for name in ("model.json", "video.json"):
            self.assertTrue(attention._load(name), name)
            for script in ("packaging/stage.sh", "packaging/macos/build.sh"):
                self.assertIn("attention_data/" + name, (ROOT / script).read_text("utf-8"), script)

    def test_the_service_knows_when_it_is_only_chatting(self):
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.init_state(argparse.Namespace(history_dir=tempfile.mkdtemp(), no_history=True, barge_in=True, no_aec=True, out="", wav="", speed=1, threads=1, tts="matcha-zh-en"))
        self.assertFalse(svc.chatting)
        svc.control("chat", True)
        self.assertTrue(svc.chatting)
        svc.control("chat", False)
        self.assertFalse(svc.chatting)


class Quiet(unittest.TestCase):
    def test_a_doubtful_remark_gets_no_reply(self):
        """看着屏幕也没事可做、又没问它什么：不接话，也不再问一次模型。"""
        for unsure, said in ((True, []), (False, ["是挺累的。"])):
            b = Brain("是挺累的。", runner=planner_runner('talk "x"\n'))
            b.unsure, b._reword = unsure, lambda *a: None      # 翻口令那一步另有测试
            b.turn("股价连续三天下跌")
            self.assertEqual((b.said, len(b.sent)), (said, len(said)))
        b = Brain("因为业绩不好。", runner=planner_runner('talk "x"\n'))
        b.unsure, b._reword = True, lambda *a: None
        b.turn("股价连着跌，帮我看看")      # 是在问它
        self.assertEqual(b.said, ["因为业绩不好。"])

    def test_a_name_nobody_knows_moves_nothing(self):
        for unsure in (True, False):
            r = planner_runner('press cmd+w\ndone "好了"\n')
            b = Brain(runner=r)
            b.unsure = unsure
            with mock.patch.object(b, "_known_app", lambda name: False):
                b.turn("TTG 从眼前撤走。")
            self.assertEqual((r.backend.log, r.planner.requests), ([], []))
            self.assertEqual(b.said, [] if unsure else ["「TTG」是哪个？我这儿没看到。"])

    def test_known_names_and_plain_orders_are_not_questioned(self):
        b = Brain(runner=planner_runner())
        b.on_screen = ("TTG 训练计划 - 浏览器",)
        with mock.patch.object(b, "_known_app", lambda name: name == "Notion"):
            for said in ("TTG 从眼前撤走", "Notion 从眼前撤走", "打开 TTG", "把 TTG 收起来", "TTG 是什么意思", "这一页的 PDF 往后挪"):
                self.assertEqual(b._nobody_knows(said), "", said)

    def test_tells_the_service_when_it_chats(self):
        b = Brain("你想先说哪件？", runner=planner_runner('done "好了"\n'))
        told = []
        b.control_fn = lambda action, value: told.append((action, value)) if action == "chat" else None
        b.turn("今天有点累")
        b.turn("往下翻")
        self.assertEqual(told, [("chat", True), ("chat", False)])


class Desk(FakeBackend):
    """开着两个窗口；open 会多出一个窗口，按 cmd+t 会多出一个标签页。"""

    def __init__(self, platform, proc="Safari", title="周报 - Safari"):
        super().__init__(1400, 900, platform=platform, process_name=proc, window_title=title, elements=[])
        self.wins, self.tabs, self.front = [(11, title, proc), (22, "合同", "TextEdit")], [(11, title)], 11
        self.keys = []

    def foreground_info(self):
        return next((t, p) for h, t, p in self.wins if h == self.front)

    def scene(self):
        wins = [WindowInfo(i + 1, h, t, p, foreground=h == self.front) for i, (h, t, p) in enumerate(self.wins)]
        return Scene(wins, [TabInfo(i + 1, h, t, i, i == len(self.tabs) - 1, "W1") for i, (h, t) in enumerate(self.tabs)])

    def _apply(self, cmd, mode):
        if cmd.verb == "open":
            self.wins.append((33, "图片预览", "Preview"))
            self.front = 33
        elif cmd.verb == "press":
            self.keys.append("+".join(cmd.keys))
            if cmd.keys[-1] == "t":
                self.tabs.append((11, "新标签页"))
        return "ok"


def go(said, *steps, platform=Platform.MACOS, **k):
    b = Desk(platform, **k)
    r = DesktopRunner(b, planner=FakePlanner([s + "\n" for s in steps] + ['done "好了"\n'] * 4), mode="drive", input_guard_ms=0, max_rounds=len(steps) + 1, text_first="off", confirm=lambda *_: True)
    return b, r.run(said)


class Shut(unittest.TestCase):
    MAC = ("cmd+w", "cmd+q", "cmd+shift+w", "cmd+option+w", "cmd+option+esc", "cmd+shift+q")
    PC = ("alt+f4", "ctrl+w", "ctrl+f4", "ctrl+shift+w", "ctrl+q")

    def test_keys_count_as_closing(self):
        for plat, keys in ((Platform.MACOS, self.MAC), (Platform.WINDOWS, self.PC), (Platform.LINUX, self.PC)):
            for key in keys:
                for said in ("把字调大一点然后看看", "这是最关键的一环，相关的都看看"):
                    b, rep = go(said, "press " + key, platform=plat)
                    self.assertEqual(b.keys, [], (plat, key, said))
                    self.assertIn("用户没说要关东西", [r.detail for r in rep.results], (plat, key))
        for plat, proc, keys in ((Platform.MACOS, "Finder", ("cmd+backspace", "cmd+option+backspace")), (Platform.WINDOWS, "explorer.exe", ("delete", "shift+delete", "ctrl+d")),
                                 (Platform.LINUX, "nautilus", ("delete",))):
            for key in keys:
                b, rep = go("看看这个文件夹里有几张图", "press " + key, platform=plat, proc=proc, title="下载")
                self.assertEqual(b.keys, [], (plat, key))
                self.assertIn("用户没说要删文件", [r.detail for r in rep.results], (plat, key))

    def test_when_he_asked_it_still_works(self):
        for said in ("把这个窗口关了然后看看下面那个", "这一页不要了，换下一个看看", "看完就退出它然后歇着", "你给我按一下那个 command 加 W 然后看看"):
            self.assertEqual(go(said, "press cmd+w")[0].keys, ["cmd+w"], said)
        self.assertEqual(go("把这张图删掉然后看看剩几张", "press cmd+backspace", proc="Finder", title="下载")[0].keys, ["cmd+backspace"])
        self.assertEqual(go("把字调大一点然后看看", "press delete", platform=Platform.WINDOWS)[0].keys, ["delete"])      # 不在文件管理器里，只是删字

    def test_what_it_opened_itself_may_be_closed(self):
        self.assertEqual(go("看看那张图是什么颜色然后告诉我", 'open "图片预览"', "press cmd+w")[0].keys, ["cmd+w"])
        self.assertEqual(go("看看那个网站写了什么然后告诉我", "press cmd+t", "press cmd+w")[0].keys, ["cmd+t", "cmd+w"])
        self.assertEqual(go("看看那个网站写了什么然后告诉我", "press cmd+t", "press cmd+shift+w")[0].keys, ["cmd+t"])      # 会把他原来那页也关掉
        self.assertEqual(go("看看那个网站写了什么然后告诉我", "press esc")[0].keys, ["esc"])

    def test_modifier_order_does_not_matter(self):
        """按键念成 cmd+shift+w，存下来是 shift+cmd+w：安全表原来因此一直没对上。"""
        gate = SafetyGate(Platform.MACOS, "drive")
        for key in ("cmd+shift+w", "shift+cmd+w", "cmd+option+esc", "option+cmd+delete"):
            self.assertEqual(gate.check(ActionCommand(verb="press", keys=normalize_keys(key), raw="press " + key)).verdict, "confirm", key)
            self.assertTrue(heavy.shuts(normalize_keys(key), True, True), key)
        self.assertEqual([heavy.shuts(normalize_keys(k), True) for k in ("cmd+c", "cmd+shift+t", "esc", "enter", "cmd+m")], [""] * 5)


if __name__ == "__main__":
    unittest.main()
