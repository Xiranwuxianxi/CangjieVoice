"""没把握是不是对它说的，只做看得见、退得回的；会丢东西的先问一句。都是离线的，不碰真电脑。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import attention  # noqa: E402
import careful  # noqa: E402
import fast_chat  # noqa: E402
from tests import test_callname  # noqa: E402
from tests.test_converse import Brain, planner_runner  # noqa: E402

CHAT = ("你昨天那个方案老板怎么说", "他说还行，就是预算超了一点", "那咱们周末再对一遍吧")


def brain(*plans, unsure=True, reword=None):
    b = Brain("嗯。", runner=planner_runner(*plans))
    b.unsure, b._reword = unsure, lambda *a: reword
    b.did = lambda: [x.split(":", 1)[-1] for x in b._desktop_runner.backend.log]
    return b


class Unsure(unittest.TestCase):
    """真实出过的错：旁边的杂话引出了搜索、点击，还往正在写的地方打了字。"""

    def test_unsure_words_never_type_or_click(self):
        for plan, asks in (('type "面"\n', "打上「面」"), ('click 100 200 "登录"\n', "点「登录」"), ('press cmd+p\n', "按 cmd+p"), ('open "https://www.baidu.com/s?wd=马马虎虎"\n', "搜「马马虎虎」")):
            b = brain(plan)
            b.turn("还是马马虎虎那样子")
            self.assertEqual(b.did(), [], plan)
            self.assertIn(asks, b.said[-1])
            self.assertTrue(b.said[-1].endswith("吗？"), b.said)

    def test_a_nod_does_it_once(self):
        b = brain('click 100 200 "登录"\n', 'click 100 200 "登录"\n', 'done "点了。"\n')
        b.turn("还是马马虎虎那样子")
        b.unsure = False
        b.turn("对")
        self.assertEqual(len([x for x in b.did() if x.startswith("click")]), 1, b.did())

    def test_no_or_something_else_leaves_it_alone(self):
        for said in ("不要", "算了"):
            b = brain('click 100 200 "登录"\n')
            b.turn("还是马马虎虎那样子")
            b.turn(said)
            self.assertEqual((b.did(), b.said[-1]), ([], "好，不动它。"))

    def test_what_can_be_seen_and_undone_is_still_done(self):
        b = brain('scroll down 5\n', 'done "好了。"\n')
        b.turn("还差那么一点点下面")
        self.assertTrue([x for x in b.did() if x.startswith("scroll")], b.said)

    def test_a_clear_order_is_not_held_back(self):
        for unsure, said in ((True, "点一下登录"), (False, "还是马马虎虎那样子")):
            b = brain('click 100 200 "登录"\n', 'done "点了。"\n', unsure=unsure)
            b.turn(said)
            self.assertTrue([x for x in b.did() if x.startswith("click")], (said, b.said))


def gate(used=None):
    """used：多少秒以前它刚替他办过事；没有就是一直没用。"""
    now = [1000.0]
    g = attention.Gate(clock=lambda: now[0])
    if used is not None:
        g.took("打开微信")
        now[0] += 1
        g.replied("打开了。")
        now[0] += used
    g.wait = lambda s: now.__setitem__(0, now[0] + s)
    return g


class Hush(unittest.TestCase):
    def test_not_catching_it_is_kept_to_itself(self):
        """本来就没把握是对它说的，又没弄明白：别出声反问。"""
        for said in ("「甲乙」这句我没听准，是要我做什么？", "这个没弄成，我没找准是哪一个。", "你说的是哪个？", "这个没弄成。"):
            self.assertTrue(attention.only_confused(said), said)
        for said in ("打开了。", "刚才那句，是要我搜「红烧肉」吗？", "要关掉微信吗？"):
            self.assertFalse(attention.only_confused(said), said)


class Door(unittest.TestCase):
    """他真用过的记录里挑出来的几种（都改写过）：旁边的话少放进来，他自己的话少漏。"""

    def test_only_a_score_is_not_enough_when_nobody_was_using_it(self):
        for said in ("歇多长时间", "标签是红色的", "再吸进去一点", "讲给鬼听", "还差一点点往下", "都让我瞧瞧", "一切吧"):
            self.assertFalse(gate().judge(said).ok, said)

    def test_the_same_words_said_twice_get_in(self):
        g = gate()
        self.assertFalse(g.judge("把刚才复制的粘到这里").ok)      # 以后练得更好、头一遍就收了，换一句
        g.wait(4)
        self.assertTrue(g.judge("把刚才复制的粘到这里").ok)
        self.assertTrue(gate().judge("听个相声").ok)

    def test_saying_it_again_with_i_said(self):
        for said, order in (("我说把这页关掉", "把这页关掉"), ("我是说打开微信", "打开微信"), ("我说，往下翻", "往下翻")):
            v = gate(20).judge(said)
            self.assertEqual((v.ok, v.text), (True, order))
        for said in ("我说他昨天把窗口关了", "我说你怎么还不走", "我说把窗户关上他不听"):
            self.assertFalse(gate(20).judge(said).ok, said)

    def test_timers_and_sign_ups(self):
        for said in ("计时八分钟", "定时八分钟", "帮我申请一个账号吧", "帮我注册一下吧", "帮我签个到吧"):
            self.assertTrue(gate().judge(said).ok, said)

    def test_telling_it_that_was_wrong(self):
        for said in ("不是我打什么你就搜什么", "谁让你关的", "我没让你点那个"):
            self.assertTrue(gate(60).judge(said).ok, said)
            self.assertFalse(gate().judge(said).ok, said)      # 没在用它，多半是说给人听的
        self.assertFalse(gate(60).judge("你怎么把那么重要的邮件给删了").ok)

    def test_people_talking_nearby_close_nothing(self):
        for said in ("收起来", "关了吧", "放那儿就行"):
            g = gate(30)
            for line in CHAT:
                g.judge(line)
                g.wait(2)
            self.assertFalse(g.judge(said).ok, said)

    def test_a_clear_order_after_people_talking_still_works(self):
        for said in ("打开微信", "把声音关小一点", "往下翻一页", "电脑，收起来"):
            g = gate(30)
            for line in CHAT:
                g.judge(line)
                g.wait(2)
            self.assertTrue(g.judge(said).ok, said)


class Undo(unittest.TestCase):
    """旁边的话万一还是让它收起、切走了窗口：说一声“撤回”就回来，不能拿 Ctrl+Z 去撤销编辑。"""

    def screen(self, plat):
        from desktop.protocol import Platform
        from desktop.runner import DesktopRunner
        from desktop.deepseek import FakePlanner
        from tests.test_jobs import Screen
        from desktop.scene import Scene, WindowInfo
        s = Screen(("草稿", "TextEdit"), ("微信", "WeChat"), ("访达", "Finder"))
        s.platform, s.front, s.hidden = Platform.parse(plat), 100, set()
        s.scene = lambda: Scene([WindowInfo(i + 1, 100 + i, t, p, 100 + i in s.hidden, 100 + i == s.front) for i, (t, p) in enumerate(s.wins)])
        s.front_hwnd = lambda: s.front

        def op(win, what):
            s.ops.append((what, win.process))
            (s.hidden.add if what == "minimize" else s.hidden.discard)(win.hwnd)
            s.front = win.hwnd if what == "go" else s.front
            return True
        s.window_op = op
        return s, DesktopRunner(s, planner=FakePlanner(['done "MODEL"\n'] * 9), mode="drive", input_guard_ms=0, max_rounds=1, confirm=lambda *_: True)

    def test_window_moves_come_back(self):
        for plat in ("windows", "macos"):
            for back in ("撤回", "撤销", "弄回来", "切回来"):
                s, r = self.screen(plat)
                r.run("把窗口收起来")
                r.run(back)
                self.assertEqual(s.ops, [("minimize", "TextEdit"), ("go", "TextEdit")], (plat, back))
                s, r = self.screen(plat)
                r.run("把其他窗口都收起来")
                r.run(back)
                self.assertEqual((s.hidden, s.front), (set(), 100), (plat, back))
                self.assertEqual([x for x in s.log if "+z" in x], [])

    def test_only_right_after(self):
        s, r = self.screen("windows")
        r.run("把窗口收起来")
        r.run("往下翻")
        r.run("撤销")      # 中间办过别的：还是平常的撤销
        self.assertEqual(s.ops, [("minimize", "TextEdit")])
        self.assertTrue([x for x in s.log if "+z" in x], s.log)


class Typing(unittest.TestCase):
    def test_up_there_is_a_place_not_words_to_type(self):
        from desktop.instant import InstantRouter
        from desktop.protocol import Platform
        for said, typed in (("打上面", None), ("写上边", None), ("打上头", None), ("写上面试时间", "面试时间"), ("打上面包", "面包"), ("打上头条两个字", "头条两个字"), ("打上你好", "你好")):
            m = InstantRouter().route(said, Platform.MACOS)
            self.assertEqual(m and m.dsl, typed and [f'type "{typed}"'], said)


class Words(unittest.TestCase):
    def test_what_loses_something_gets_a_short_question(self):
        for said, asks in (("把微信关了", "要把微信关掉吗？"), ("关掉微信", "要关掉微信吗？"), ("把这个文件删掉", "要把这个文件删掉吗？"), ("退出播放器", "要退出播放器吗？"),
                           ("关掉它", "要关掉眼前这个吗？"), ("跟我妈讲一声我晚点到", "要跟我妈讲一声我晚点到吗？"), ("清空回收站", "要清空回收站吗？"), ("浏览器关了吧", "要把浏览器关掉吗？")):
            self.assertEqual(careful.ask(said), asks)
        for said in ("把窗口收起来", "切到微信", "把声音关了", "退出全屏", "搜索怎么关掉自动更新", "打开相机", "往下翻", "写一封道歉的邮件", "输入删除线三个字", "别关微信", "跟我讲讲这页说了什么", "给孩子讲个故事"):      # 讲故事、讲这一页，不是发消息
            self.assertEqual(careful.ask(said), "", said)

    def test_clear_orders_are_plain(self):
        for said in ("把微信关了", "关掉这个窗口", "帮我把桌面上的草稿删掉", "把这个网页关掉", "给王伟发消息说我到了"):
            self.assertTrue(careful.plain(said), said)
        for said in ("关了吧", "删掉", "这样弄完以后你要是没别的事就把它关掉", "他昨天把窗口关了", "发出去"):
            self.assertFalse(careful.plain(said), said)

    def test_nods(self):
        for said in ("对", "关吧", "对，关吧", "嗯", "好的", "删了吧", "不用保存，关吧", "发吧"):
            self.assertTrue(careful.yes(said) and not careful.no(said), said)
        for said in ("不要", "别关", "算了", "先别", "不对"):
            self.assertTrue(careful.no(said) and not careful.yes(said), said)
        self.assertFalse(careful.yes("打开微信") or careful.no("打开微信"))


class Sounds(unittest.TestCase):
    def test_songs_do_not_count(self):
        """歌里冒不出“把微信关了”：听着歌叫它关东西，不用句句都问。视频、网页里的声音照样算。"""
        for name in ("cloudmusic.exe", "qqmusic.exe", "spotify", "music", "音乐", "网易云音乐", "qq音乐"):
            self.assertFalse(careful.playing(lambda: {name: (True, 0.3)}), name)
        for name in ("chrome.exe", "safari", "vlc.exe", "哔哩哔哩"):
            self.assertTrue(careful.playing(lambda: {"cloudmusic.exe": (True, 0.3), name: (True, 0.3)}), name)
        self.assertFalse(careful.playing(lambda: {"chrome.exe": (False, 0.0)}))


class Leaving(unittest.TestCase):
    """旁人一句“你把自己退了吧”，它不能当场就没了；他自己说的，一遍就退。"""

    def ask(self, *said, unsure=False, doubt=""):
        now, out = [0.0], []
        b = mock.Mock(typed=False, unsure=unsure, doubt=doubt, _leave=-1e9, clock=lambda: now[0])
        for one in said:
            if isinstance(one, (int, float)):
                now[0] += one
                continue
            out.append(fast_chat.FastVoiceBrain.leaving(b, one))
            b.unsure, b.doubt = False, ""
        return out

    def test_plainly_told_it_leaves(self):
        self.assertEqual(["go"], self.ask("把自己关掉"))
        self.assertEqual([""], self.ask("把微信关掉", unsure=True))

    def test_when_in_doubt_it_asks_first(self):
        for why in ({"unsure": True}, {"doubt": "chat"}):
            self.assertEqual(["ask", "go"], self.ask("你把自己退了吧", "对", **why))
            self.assertEqual(["ask", "stay", ""], self.ask("你把自己退了吧", "不用", "对", **why))
            self.assertEqual(["ask", "", ""], self.ask("你把自己退了吧", "今天天气怎么样", "对", **why))
            self.assertEqual(["ask", ""], self.ask("你把自己退了吧", 60, "对", **why))


class Heard(test_callname.Service):
    """从服务收下一句话，到交给大脑：哪儿不对劲跟着一起过去。"""

    def setUp(self):
        super().setUp()
        self.sounds = {}
        self.s._levels = lambda: self.sounds
        self.now = [1000.0]
        self.s.gate.clock = lambda: self.now[0]

    def odd(self, said, after=()):
        self.s.doubts = {}
        for line in after:
            self.hear(line)
            self.now[0] += 1.5
        while self.handed() is not None:
            pass
        self.hear(said)
        got = self.handed()
        self.now[0] += 60
        return None if got is None else self.s.doubts.get(got, "")

    def test_a_clear_order_goes_straight_through(self):
        for said in ("把微信关了", "关掉这个窗口", "把桌面上的草稿删掉"):
            self.assertEqual(self.odd(said), "", said)

    def test_no_name_for_it_is_fine_while_he_is_using_it(self):
        self.assertEqual(self.odd("关掉它"), "cut")
        self.s.gate.sure_at = self.now[0]
        self.assertEqual(self.odd("关掉它"), "")

    def test_right_after_people_talking_it_asks(self):
        self.assertIn("chat", self.odd("把微信关了", CHAT))
        self.assertEqual(self.odd("仓颉，把微信关了", CHAT), "")
        self.assertEqual(self.odd("打开微信", CHAT), "")      # 不会丢东西的照做

    def test_with_the_computer_playing_it_asks(self):
        self.sounds = {"chrome": (True, 0.4)}
        self.assertEqual(self.odd("把微信关了"), "sound")
        self.assertEqual(self.odd("把这个视频关了"), "")      # 要关的正是在响的那个
        self.s.say_end = __import__("time").time()
        self.assertEqual(self.odd("把微信关了"), "")      # 刚才响的是它自己
        self.s.say_end = 0.0
        self.assertEqual(self.odd("仓颉，把微信关了"), "")

    def test_a_verb_it_did_not_catch_asks(self):
        self.s.heard_well = lambda seg: False
        self.assertEqual(self.odd("把微信关了"), "heard")

    def test_only_a_verb_heard_badly_counts(self):
        import types
        for p, well in ((-0.3, True), (-2.6, False)):
            self.s.rec = types.SimpleNamespace(_hear=lambda x, sr, hot: types.SimpleNamespace(tokens=["关", "掉", "微", "信"], ys_log_probs=[p, -0.1, -3.0, -3.0]))
            self.assertIs(self.s.heard_well([0.0] * 16000), well)

    def test_a_nod_lost_in_other_talk_does_not_count(self):
        g = self.s.gate
        g.took("把微信关了")
        self.now[0] += 1
        g.replied("要关掉微信吗？")
        self.now[0] += 2
        self.assertTrue(g.judge("对", peek=True).ok)
        self.assertEqual(g.judge("对，关吧", peek=True).why, "answer")
        g.judge("他说还行，就是预算超了一点")
        self.now[0] += 2
        self.assertNotEqual(g.judge("对", peek=True).why, "answer")
        self.assertEqual(g.judge("关吧", peek=True).why, "answer")

    def test_a_new_name_from_the_side_is_asked_first(self):
        name = lambda: self.s.settings.get("preferences")["own_name"]  # noqa: E731
        for line in CHAT:
            self.hear(line)
            self.now[0] += 1.5
        self.assertEqual(self.hear("以后你就叫小鱼"), "要给我改名叫小鱼吗？")
        self.assertIsNone(name())
        self.now[0] += 2
        self.assertEqual(self.hear("不要"), "好，不改。")
        self.assertIsNone(name())
        self.now[0] += 60
        self.sounds = {"chrome": (True, 0.4)}
        self.assertEqual(self.hear("从今天开始你就叫旺财"), "要给我改名叫旺财吗？")
        self.now[0] += 2
        self.assertIn("旺财", self.hear("对"))
        self.assertEqual(name(), "旺财")

    def test_a_clear_new_name_is_taken_at_once(self):
        self.assertIn("小鱼", self.hear("以后你就叫小鱼"))
        self.sounds = {"chrome": (True, 0.4)}
        self.assertIn("旺财", self.hear("小鱼，以后你就叫旺财"))


for _name in dir(test_callname.Service):      # 只借它的 setUp，不把那边的测试再跑一遍
    if _name.startswith("test_"):
        setattr(Heard, _name, None)


class Asked(unittest.TestCase):
    """有不对劲的才问；点了头就办原来那件，只办一次。"""

    def brain(self):
        b = brain('press cmd+q\n', 'done "关了。"\n', unsure=False)
        return b

    def test_asks_then_does_it_on_a_nod(self):
        b = self.brain()
        b.doubt = "chat"
        b.turn("关掉微信")
        self.assertEqual((b.said, b.did()), (["要关掉微信吗？"], []))
        b.doubt, seen = "", []
        b._turn = lambda text, *a: seen.append(text) or dict(fast_chat._HUSH)
        b.turn("关吧")
        self.assertEqual(seen, ["关掉微信"])
        b.turn("关吧")      # 只算一次
        self.assertNotEqual(seen, ["关掉微信", "关掉微信"])

    def test_nothing_wrong_nothing_asked(self):
        b, seen = self.brain(), []
        b._turn = lambda text, *a: seen.append(text) or dict(fast_chat._HUSH)
        b.turn("关掉微信")
        b.doubt, b.typed = "chat", True      # 打字来的
        b.turn("关掉微信")
        self.assertEqual((seen, b.said), (["关掉微信"] * 2, []))

    def test_a_doubtful_one_is_not_slipped_into_the_job_at_hand(self):
        b = self.brain()
        b._acting, b._hearing = True, "把表格做完"
        b.interrupted("把微信关了", False, "chat")
        self.assertEqual(b.asides.said, [])


class Stutter(unittest.TestCase):
    def test_the_same_word_over_and_over_does_not_hang(self):
        """结巴、哼哼、识别原地打转，都会吐出一长串一样的字：认话不能越长越慢。"""
        import time
        import attention
        from desktop import spot
        for word in ("嗯", "啊", "看", "点", "那个", "给我", "请你", "全都", "打开", "给我帮我", "删掉这个"):
            for name, does in (("开头的虚字", lambda s: attention._FILL.sub("", s)), ("光有动作", attention._VAGUE.match), ("客气话", lambda s: careful._SOFT.sub("", s)), ("前后的虚字", lambda s: spot._AROUND.sub("", s))):
                t0 = time.perf_counter()
                does(word * 60 + "文")
                self.assertLess(time.perf_counter() - t0, 0.5, (word, name))


if __name__ == "__main__":
    unittest.main()
