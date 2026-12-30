"""他常做的事：只数真办成的；“老样子”接得上；拿不准就问；关得掉、删得掉；该核对的一步不少。例子都是编的。"""
import argparse
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import attention  # noqa: E402
import habits  # noqa: E402
import kept  # noqa: E402
import memory as mem  # noqa: E402
import server  # noqa: E402
import test_manners as tm  # noqa: E402
from habits import Deed  # noqa: E402
from test_manners import done, report  # noqa: E402

NOON = time.mktime((2026, 5, 20, 14, 0, 0, 0, 0, -1))
DAY = 86400.0


def opened(name, detail="", instant="open"):
    r = report(done(verb="open", text=name), say=f"{name}打开了。")
    r.route, r.timing = "instant", {"instant": instant}
    r.results[0].detail = detail or f"open -a {name}"
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "habits.json"
        self.wall = [NOON]
        self.store = habits.Habits(self.path, clock=lambda: self.wall[0])

    def used(self, kind, name, days=3, each=1, front="", hour=0.0):
        for d in range(days):
            for i in range(each):
                self.store.saw([(Deed(kind, name), NOON - d * DAY + hour * 3600 - i * 60, front)])


class CountTests(Base):
    def test_enough_and_recent(self):
        self.used("open", "计算器", days=1, each=5)
        self.assertEqual(self.store.usual(("open",)), ([], False))      # 一天里来回开，不等于天天用
        self.used("open", "哔哩哔哩", days=3)
        rows, clear = self.store.usual(("open",))
        self.assertEqual(([r["name"] for r in rows], clear), (["哔哩哔哩"], True))

    def test_fades_and_stays_small(self):
        self.used("open", "哔哩哔哩", days=5)
        self.wall[0] += 30 * DAY
        self.assertEqual(self.store.usual(("open",))[0], [])
        self.wall[0] += 40 * DAY
        for i in range(habits.MAX_KEPT + 20):
            self.store.saw([(Deed("open", f"软件{i}号"), self.wall[0], "")])
        names = [r["name"] for r in self.store.rows]
        self.assertEqual((len(names), "哔哩哔哩" in names), (habits.MAX_KEPT, False))
        self.wall[0] = NOON
        for i in range(200):
            self.store.saw([(Deed("open", "计算器"), NOON - i * 3600, "")])
        self.assertLessEqual(max(len(r["hits"]) for r in self.store.rows), habits.MAX_HITS)

    def test_time_and_front_app_matter(self):
        self.used("open", "邮箱", days=4, hour=-5)      # 早上九点
        self.used("open", "哔哩哔哩", days=4, hour=6)      # 晚上八点
        self.wall[0] = NOON + DAY - 5 * 3600
        self.assertEqual(self.store.usual(("open",))[0][0]["name"], "邮箱")
        self.wall[0] = NOON + DAY + 6 * 3600
        self.assertEqual(self.store.usual(("open",))[0][0]["name"], "哔哩哔哩")
        self.assertEqual(self.store.usual(("open",), front="哔哩哔哩")[0][0]["name"], "邮箱")      # 已经在眼前的不用再开

    def test_broken_or_missing_file_means_no_habits(self):
        self.assertEqual((self.store.items(), self.store.brief()), ([], ""))
        for bad in ("{坏了", "[]", "null", '{"habits": 3}', '{"habits": [{"id": "x"}, {"id": 1, "kind": "open", "name": "我的密码是 1", "hits": []}, 5]}'):
            self.path.write_text(bad, encoding="utf-8")
            self.assertEqual((habits.Habits(self.path).items(), self.store.usual(("open", "msg"))), ([], ([], False)), bad)
        self.used("open", "哔哩哔哩")
        self.assertEqual(len(habits.Habits(self.path).items()), 1)

    def test_a_file_in_use_is_tried_again(self):
        """Windows 上别的进程正开着它，换文件会被拒绝：等一下再试；一直不行就原样留着，不算两遍，也不留半截文件。"""
        self.used("open", "哔哩哔哩")
        real, n = os.replace, []

        def busy(a, b, left=0):
            n.append(a)
            if len(n) <= left:
                raise PermissionError(13, "拒绝访问")
            return real(a, b)
        with mock.patch.object(kept, "TRIES", 6), mock.patch.object(habits.time, "sleep"):
            with mock.patch.object(habits.os, "replace", lambda a, b: busy(a, b, 4)):
                self.store.saw([(Deed("open", "抖音"), NOON, "")])
            self.assertEqual([r["name"] for r in habits.Habits(self.path).rows], ["哔哩哔哩", "抖音"])
            with mock.patch.object(habits.os, "replace", lambda a, b: busy(a, b, 10 ** 6)), self.assertRaises(PermissionError):
                self.store.saw([(Deed("open", "抖音"), NOON - 60, "")])
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["habits.json", "habits.json.lock"])
        self.store.saw([(Deed("open", "抖音"), NOON - 60, "")])
        self.assertEqual(self.store.items()[1]["times"], 2)

    def test_unreadable_is_not_empty(self):
        """这会儿读不出来，不等于一条没有：不能拿空的写回去。"""
        self.used("open", "微信")
        self.used("open", "哔哩哔哩")
        real, n = Path.read_text, []

        def read(p, *a, left=0, **k):
            if p == self.path:
                n.append(1)
                if len(n) <= left:
                    raise PermissionError(13, "拒绝访问")
            return real(p, *a, **k)
        with mock.patch.object(habits.time, "sleep"):
            with mock.patch.object(Path, "read_text", lambda p, *a, **k: read(p, *a, left=1, **k)):      # 刚启动，头一次正好碰上
                h = habits.Habits(self.path, clock=lambda: NOON)
                h.saw([(Deed("open", "抖音"), NOON, "")])
            self.assertEqual([r["name"] for r in habits.Habits(self.path).rows], ["微信", "哔哩哔哩", "抖音"])
            before = self.path.read_bytes()
            with mock.patch.object(Path, "read_text", lambda p, *a, **k: read(p, *a, left=10 ** 6, **k)):      # 一直读不出来：哪种改法都不写
                h = habits.Habits(self.path, clock=lambda: NOON)
                for change in (lambda: h.saw([(Deed("open", "计算器"), NOON, "")]), lambda: h.judged(1, "下午", True), lambda: h.edit(1, "抖音"), lambda: h.remove([1]), lambda: h.forget("打开微信"), h.wipe):
                    self.assertRaises(OSError, change)
                self.assertEqual(server.change_habits(h, {"action": "wipe"})["ok"], False)
        self.assertEqual(self.path.read_bytes(), before)
        h.saw([(Deed("open", "计算器"), NOON, "")])
        self.assertEqual(len(h.rows), 4)

    def test_a_broken_file_is_kept_aside(self):
        self.path.write_text('{"habits": [{"id": 1, "name": "微信"', encoding="utf-8")
        h = habits.Habits(self.path, clock=lambda: NOON)
        self.assertEqual(h.rows, [])
        h.saw([(Deed("open", "抖音"), NOON, "")])
        bad = self.path.with_name("habits.json.bad")
        self.assertIn("微信", bad.read_text(encoding="utf-8"))
        self.assertEqual([r["name"] for r in habits.Habits(self.path).rows], ["抖音"])
        h.wipe()      # 他要清空：留着的那份也清
        self.assertFalse(bad.exists())

    def test_forgets_only_the_one_he_named(self):
        have = [("open", "微信"), ("open", "微信读书"), ("open", "抖音"), ("open", "B站"), ("search", "B站"), ("msg", "小雨")]
        for said, gone in (("忘掉打开微信读书这个习惯", [("open", "微信读书")]), ("忘掉打开微信这个习惯", [("open", "微信")]),
                           ("忘掉打开微信和抖音的习惯", [("open", "微信"), ("open", "抖音")]), ("忘掉打开微信和微信读书的习惯", [("open", "微信"), ("open", "微信读书")]),
                           ("忘掉打开微信阅读这个习惯", []), ("忘掉打开哔哩哔哩这个习惯", [("open", "B站")]), ("忘掉在B站搜东西的习惯", [("search", "B站")]),
                           ("忘掉给小雨发消息这个习惯", [("msg", "小雨")]), ("忘掉早上打开抖音的习惯", [("open", "抖音")])):
            with self.subTest(said):
                h = habits.Habits(Path(tempfile.mkdtemp()) / "h.json", clock=lambda: NOON)
                h.saw([(Deed(k, n), NOON, "") for k, n in have])
                h.forget(habits.wants_drop(said))
                left = [(r["kind"], r["name"]) for r in h.rows]
                self.assertEqual([x for x in have if x not in left], gone)

    def test_two_writers_never_share_a_half_written_file(self):
        seen, real = [], os.replace
        with mock.patch.object(habits.os, "replace", lambda a, b: (seen.append(str(a)), real(a, b))):
            over = threading.Event()      # 两个都写完才放走：先走的那个，线程号会被后一个拿去用
            threads = [threading.Thread(target=lambda s=habits.Habits(self.path): (s.saw([(Deed("open", "抖音"), NOON, "")]), over.wait(20))) for _ in range(2)]
            for t in threads:
                t.start()
            until = time.monotonic() + 15
            while len(seen) < 2 and time.monotonic() < until:
                time.sleep(0.01)
            over.set()
            for t in threads:
                t.join()
        self.assertEqual(len(set(seen)), 2, seen)
        self.assertTrue(all(str(os.getpid()) in s for s in seen))

    def test_two_processes_share_one_file(self):
        self.used("open", "哔哩哔哩")
        page = habits.Habits(self.path, clock=lambda: self.wall[0])
        self.assertTrue(page.edit(1, "抖音"))
        self.assertEqual(self.store.usual(("open",))[0][0]["name"], "抖音")
        page.remove([1])
        self.assertEqual(self.store.items(), [])


class IdleTests(Base):
    """后台那个“闲着时整理”的线程：哪一步出错，都不能让记忆、名字、习惯到重启前全停。"""

    def test_one_failure_does_not_stop_learning(self):
        import fast_chat
        ticks, over = {"learn_when_idle": 0, "settle_names": 0, "settle_habits": 0}, threading.Event()

        def step(name):
            def go(brain, *a):
                ticks[name] += 1
                if ticks["settle_habits"] >= 3:
                    over.set()
                raise PermissionError(13, "拒绝访问")
            return go

        class Client:
            def __init__(self, *a):
                pass

            def call(self, path, body=None, timeout=0):
                if path == "/listen":
                    over.wait(10)
                    raise KeyboardInterrupt
                return {}

            def close(self):
                pass

        real = threading.Event.wait
        env = {"AV_CHILD": "1", "AV_HABITS_PATH": str(self.path), "AV_MEMORY_PATH": str(self.path.with_name("memory.json")), "AV_HISTORY_DIR": str(self.path.parent)}
        with mock.patch.dict(os.environ, env), mock.patch.object(fast_chat, "LocalAVClient", Client), mock.patch.object(fast_chat.HeadStart, "start", lambda s: s), mock.patch.object(fast_chat.usage, "start", lambda *a, **k: None), \
                mock.patch.multiple(fast_chat.FastVoiceBrain, **{k: step(k) for k in ticks}), mock.patch.object(threading.Event, "wait", lambda e, t=None: real(e, 0.02 if t == 5.0 else t)), \
                mock.patch.object(threading, "excepthook", lambda a: None):
            fast_chat.run_loop(fast_chat.FastChatConfig(model="m", base_url="http://127.0.0.1:9/v1", api_key="", desktop_enabled=False))
        self.assertTrue(all(n >= 3 for n in ticks.values()), ticks)

    def test_what_could_not_be_written_is_written_later(self):
        import fast_chat
        b = object.__new__(fast_chat.FastVoiceBrain)
        b.habits, b.busy, b._deed, b._counts = self.store, False, None, lambda: True
        b._counted = [("saw", [(Deed("open", n), NOON, "")], "", 0) for n in ("哔哩哔哩", "抖音")]
        real, n = os.replace, []

        def once(a, c):
            n.append(1)
            if len(n) == 2:      # 第一件写成了，第二件没写成
                raise OSError(28, "磁盘满了")
            return real(a, c)
        with mock.patch.object(habits.os, "replace", once):
            with self.assertRaises(OSError):
                b.settle_habits()
            self.assertEqual(len(b._counted), 1)
            b.settle_habits()
        self.assertEqual({(i["name"], i["times"]) for i in self.store.items()}, {("哔哩哔哩", 1), ("抖音", 1)})
        self.assertEqual(b._counted, [])


class DeedTests(unittest.TestCase):
    def test_what_counts(self):
        step = lambda verb, text="", label="", detail="": [(verb, text, label, detail)]      # noqa: E731
        for said, steps, want in (
                ("打开计算器", step("open", "计算器", "", "open -a Calculator"), [Deed("open", "计算器")]),
                ("打开 b 站", step("open", "b 站", "", "ShellExecute https://www.bilibili.com"), [Deed("open", "B站")]),
                ("切到计算器窗口", step("go", "W2", "计算器", "已核对"), [Deed("open", "计算器")]),
                ("打开图片", step("open", "图片", "", "open /home/someone/Pictures"), []),
                ("打开合同", step("open", "合同.docx", "", "open 合同.docx"), []),
                ("第三个标签页", step("go", "T3", "别人的文章 - 某某网", "已核对"), []),
                ("今天天气怎么样", step("open", "天气", "", "open -a Weather"), [Deed("open", "天气")])):
            self.assertEqual(habits.deeds(said, steps), want, said)
        self.assertEqual(habits.deeds("全屏", [], "video-fullscreen"), [Deed("full", "全屏")])

    def test_contents_are_never_kept(self):
        got = habits.deeds("在B站搜索我的秘密爱好", [("open", "https://search.bilibili.com/all?keyword=我的秘密爱好", "", "")])
        self.assertEqual(got, [Deed("search", "B站")])
        self.assertEqual(habits.deeds("搜索我的秘密爱好", [("open", "https://www.bing.com/search?q=我的秘密爱好", "", "")]), [])      # 搜索引擎是我替他选的
        self.assertEqual(habits.deeds("打开那篇", [("open", "https://example.com/private/page?id=9", "", "")]), [Deed("open", "example.com")])
        for bad in ("我的密码是abc", "13800001111", "someone@example.com", "验证码", "这是很长很长很长很长很长很长很长很长的一段正文"):
            self.assertEqual(habits.deeds("打开它", [("open", bad, "", "")], sent_to=bad), [], bad)


class WordTests(unittest.TestCase):
    def test_half_sentences(self):
        for s in ("老样子", "照旧吧", "跟平时一样", "按老样子来"):
            self.assertEqual(habits.wants(s), habits.Ask(), s)
        for s, kind, task in (("打开平时那个", "open", "打开〔哪个〕"), ("老样子搜一下猫", "search", "在〔哪个〕搜索猫"), ("给他发消息说我到了", "msg", "给〔哪个〕发消息说我到了"),
                              ("打开第一个视频，跟平时一样", "full", "打开第一个视频，然后全屏")):
            got = habits.wants(s)
            self.assertEqual((got.kind, got.task), (kind, task), s)

    def test_everyday_talk_is_left_alone(self):
        for s in ("他还是老样子", "最近还是老样子", "跟平时一样的价格", "一切照旧", "打开微信", "给小雨发消息说我到了", "发消息给小雨，说跟平时一样", "老样子是什么意思", "你怎么还是老样子"):
            self.assertIsNone(habits.wants(s), s)

    def test_forgetting(self):
        for s in ("忘掉我的习惯", "清空我的习惯", "把我的习惯都忘掉", "忘掉我平时做的那些事"):
            self.assertTrue(habits.wants_wipe(s), s)
        for s in ("忘掉我的生日", "习惯了", "删掉这个文件", "我的习惯是早起"):
            self.assertFalse(habits.wants_wipe(s) or habits.wants_drop(s), s)
        self.assertEqual(habits.wants_drop("忘掉打开微信这个习惯"), "打开微信")
        for s in ("忘掉我的习惯", "忘掉打开微信这个习惯"):      # 没叫它、也没正说着话，照样听得见；没把握，所以先问一声再清
            v = attention.Gate().judge(s)
            self.assertEqual((v.ok, v.sure), (True, False), s)
        for s in ("他忘掉了我的习惯", "忘掉一个习惯要三周", "老样子"):
            self.assertFalse(attention.Gate().judge(s).ok, s)

    def test_the_door_lets_it_in_right_after_use(self):
        now = [1000.0]
        g = attention.Gate(clock=lambda: now[0])
        g.took("打开计算器")
        g.replied("计算器打开了。")
        for s in ("老样子吧", "忘掉我的习惯"):
            self.assertTrue(g.judge(s, peek=True).ok, s)


class Talking(tm.Brain):
    """真的大脑，假的手。"""

    def setUp(self):
        super().setUp()
        self.wall = [NOON]
        d = Path(tempfile.mkdtemp())
        self.store = self.b.habits = habits.Habits(d / "habits.json", clock=lambda: self.wall[0])
        self.on = True
        mock.patch("desktop.prefs.read_desktop_prefs", side_effect=lambda *a, **k: {"learn_me": self.on, "hold_s": None}).start()
        self.runner._foreground_fast = lambda: ("", self.front)
        self.front = ""
        self.b.memory = mem.Memory(d / "memory.json")

    used = Base.used

    def hear(self, text, *reports, **kw):
        if reports:
            self.next = list(reports)
        self.now[0] += 200      # 隔了一阵子
        return self.say(text, **kw)

    def rest(self):
        self.now[0] += 60
        self.b.settle_habits()

    def names(self, kind="open"):
        return {r["name"]: len(r["hits"]) for r in self.store.sync().rows if r["kind"] == kind}


class LearnTests(Talking):
    def test_only_what_really_worked_counts(self):
        self.hear("打开计算器", opened("计算器"))
        self.rest()
        self.assertEqual(self.names(), {"计算器": 1})
        failed, cut, wrong = opened("地图"), opened("日历"), opened("备忘录")
        failed.ok, failed.errors, cut.stopped, wrong.done = False, ["没打开"], True, "没找到备忘录。"
        for r in (failed, cut, wrong):
            self.hear(f"打开{r.results[0].command.text}", r)
            self.rest()
        self.b.unsure = True      # 旁边飘来的
        self.hear("打开天气", opened("天气"))
        self.b.unsure = False
        self.hear("请在当前网页打开「某某」连续做题，一直做到第五关通过为止，不要停下来", opened("某某"))      # 考试、长活
        self.rest()
        self.assertEqual(self.names(), {"计算器": 1})

    def test_taken_back_does_not_count(self):
        self.hear("打开计算器", opened("计算器"))
        self.next = [opened("日历")]
        self.say("不对，是日历")
        self.rest()
        self.assertEqual(self.names(), {"日历": 1})      # 以改正后的为准
        self.hear("打开地图", opened("地图"))
        self.say("打开地图")
        self.rest()
        self.assertEqual(self.names(), {"日历": 1, "地图": 1})      # 又说了一遍同样的：只算一次

    def test_messages_keep_the_name_only(self):
        self.hear("给小雨发消息说明天八点老地方见", report(done(verb="press", keys=("enter",)), say="发给小雨了。", message={"ok": True, "app": "qq", "draft": False, "who": "小雨"}))
        self.hear("给小宇发消息说你好", report(done(verb="type", text="你好"), say="打好了，没发。", message={"ok": True, "app": "qq", "draft": True, "who": "小宇"}))
        self.rest()
        self.assertEqual(self.names("msg"), {"小雨": 1})
        self.assertNotIn("老地方", self.store.path.read_text(encoding="utf-8"))

    def test_switched_off_nothing_is_kept_or_used(self):
        self.used("open", "计算器")
        self.on = False
        self.hear("打开地图", opened("地图"))
        self.rest()
        self.assertEqual((self.names(), self.b._known()), ({"计算器": 3}, ""))
        n = len(self.ran)
        self.hear("老样子")
        self.assertEqual(len(self.ran), n)
        self.assertIn("边用边记", self.said[-1])

    def test_wiped_on_the_page_stays_wiped(self):
        self.used("open", "计算器")
        self.hear("打开地图", opened("地图"))
        mem.Memory(self.b.memory.path).wipe()      # 设置页上“全部清掉”
        self.rest()
        self.assertEqual(self.names(), {})


class UseTests(Talking):
    def test_the_usual_is_done_and_said(self):
        self.used("open", "哔哩哔哩")
        self.hear("老样子", opened("哔哩哔哩"))
        self.assertEqual(self.ran[-1], "打开哔哩哔哩")
        self.assertRegex(self.said[-1], r"^照老样子，哔哩哔哩.*打开了")
        self.assertTrue(any("习惯" in p for p in self.plans))

    def test_no_habits_yet_says_so(self):
        self.hear("老样子")
        self.assertEqual((self.ran, self.ends[-1:]), ([], []))
        self.assertIn("还没摸清", self.said[-1])
        self.hear("打开那个")      # 没习惯可用：照原来的办法看着屏幕办
        self.assertEqual(self.ran, ["打开那个"])

    def test_not_sure_asks_with_choices(self):
        self.used("open", "哔哩哔哩")
        self.used("open", "计算器")
        self.hear("打开平时那个")
        self.assertEqual((self.ran, self.ends[-1][0]), ([], "ask"))
        self.assertEqual(sorted(self.ends[-1][2]), sorted(["哔哩哔哩", "计算器", "都不是"]))
        self.next = [opened("计算器")]
        self.say("计算器")
        self.assertEqual(self.ran, ["打开计算器"])
        self.rest()
        self.hear("打开平时那个", opened("计算器"))      # 挑过一次，同一个时段不再问
        self.assertEqual(self.ran, ["打开计算器"] * 2)

    def test_a_correction_is_remembered(self):
        self.used("open", "哔哩哔哩")
        self.hear("老样子", opened("哔哩哔哩"))
        self.next = [opened("计算器")]
        self.say("不对，是计算器")
        self.assertEqual(self.ran, ["打开哔哩哔哩", "打开计算器"])
        self.rest()
        self.assertEqual(self.names(), {"哔哩哔哩": 3, "计算器": 1})
        self.hear("老样子", opened("计算器"))
        self.assertEqual(self.ran[-1], "打开计算器")
        self.say("不对")
        self.assertIn("记住了", self.said[-1])
        self.next = [opened("地图")]
        self.say("地图")
        self.assertEqual(self.ran[-1], "打开地图")
        self.rest()
        self.hear("老样子", opened("地图"))
        self.assertEqual(self.ran[-1], "打开地图")

    def test_same_kind_of_thing(self):
        self.used("search", "哔哩哔哩")
        self.used("full", "全屏")
        self.hear("老样子搜一下猫")
        self.assertEqual(self.ran[-1], "在哔哩哔哩搜索猫")
        self.hear("打开第一个视频，跟平时一样")
        self.assertEqual(self.ran[-1], "打开第一个视频，然后全屏")

    def test_that_one_means_what_was_just_said(self):
        self.used("open", "哔哩哔哩")
        self.hear("看看桌面有什么", report(say="有一个文件夹叫旅行。"))
        self.say("打开那个")
        self.assertEqual(self.ran[-1], "打开那个")

    def test_an_answer_to_a_question_is_not_an_order(self):
        self.used("open", "哔哩哔哩")
        self.b._asked = (self.now[0] + 200, "最近怎么样？", "聊聊")
        self.hear("老样子")
        self.assertEqual(self.ran, ["老样子"])

    def test_the_model_sees_one_short_line_without_contacts(self):
        for n in ("哔哩哔哩", "计算器", "地图", "日历", "备忘录"):
            self.used("open", n)
        self.used("search", "哔哩哔哩")
        self.used("full", "全屏")
        self.used("msg", "小雨", days=6)
        line = self.b._known()
        self.assertLessEqual(len(line), 60)
        self.assertNotIn("小雨", line)
        self.assertIn("哔哩哔哩", line)

    def test_costs_next_to_nothing(self):
        for i in range(habits.MAX_KEPT):
            self.used("open", f"软件{i}号", days=3)
        t = time.perf_counter()
        for _ in range(200):
            habits.wants("把这个窗口放到左边然后打开计算器")
            habits.deeds("打开计算器", [("open", "计算器", "", "open -a Calculator")])
        self.assertLess((time.perf_counter() - t) / 200, 0.005)


class GuardTests(Talking):
    def test_a_guessed_receiver_is_always_asked(self):
        self.used("msg", "小雨", days=6)
        self.hear("给他发消息说我到了")
        self.assertEqual((self.ran, self.said[-1], self.ends[-1][2]), ([], "是发给「小雨」吗？", ["是", "不是"]))
        self.say("是的")
        self.assertEqual(self.ran, ["给小雨发消息说我到了"])      # 接着走平常那一路，找人、核对、发送一步不少
        self.hear("老样子")
        self.assertEqual(len(self.ran), 1)
        self.assertIn("？", self.said[-1])
        self.say("不用")
        self.assertEqual(len(self.ran), 1)

    def test_him_in_an_open_chat_is_the_one_on_screen(self):
        self.used("msg", "小雨", days=6)
        self.front = "WeChat"
        self.hear("给他发消息说我到了")
        self.assertEqual(self.ran, ["给他发消息说我到了"])

    def test_the_usual_is_never_a_yes(self):
        self.used("open", "哔哩哔哩")
        self.b.power_fn, self.b.finder = mock.Mock(), lambda *a, **k: []
        self.hear("关机")
        waiting = self.b._sure
        self.assertIsNotNone(waiting)
        self.say("老样子")
        self.b.power_fn.assert_not_called()
        self.assertIs(self.b._sure, waiting)
        self.assertEqual(self.ran, [])
        self.assertIn("亲口说", self.said[-1])

    def test_never_acts_on_its_own(self):
        self.used("open", "哔哩哔哩", days=6)
        self.rest()
        self.b.unsure = True      # 没把握是不是对我说的：只问，不动
        self.hear("老样子")
        self.assertEqual(self.ran, [])
        self.assertIn("吗", self.said[-1])

    def test_one_sentence_clears_it(self):
        self.used("open", "哔哩哔哩")
        self.used("msg", "小雨")
        self.hear("忘掉打开计算器这个习惯")      # 没有叫这个的：照实说，别去打开它，也别拿像的凑数
        self.assertIn("没记着", self.said[-1])
        self.assertEqual((self.names(), self.ran), ({"哔哩哔哩": 3}, []))
        self.hear("忘掉打开哔哩哔哩这个习惯")
        self.assertEqual((self.names(), self.names("msg")), ({}, {"小雨": 3}))
        self.hear("忘掉我的习惯")
        self.assertEqual(self.store.items(), [])
        self.assertNotIn("小雨", "".join(p.read_text(encoding="utf-8") for p in self.store.path.parent.iterdir()))
        self.used("open", "哔哩哔哩")
        self.assertTrue(self.b._memory_command("清空记忆")[0])
        self.assertEqual(self.store.items(), [])
        self.assertEqual(self.ran, [])


class PageTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"AV_MEMORY_PATH": str(Path(d) / "memory.json")})
        env.start()
        self.addCleanup(env.stop)
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.init_state(argparse.Namespace(history_dir=d, no_history=True, barge_in=True, no_aec=True, out="", wav="", speed=1, threads=1, tts="matcha-zh-en"))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, path="/api/habits", body=None, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{self.httpd.server_port}{path}", headers={"Content-Type": "application/json", **headers},
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_seen_changed_removed(self):
        brain = habits.Habits()
        brain.saw([(Deed("open", "哔哩哔哩"), time.time(), ""), (Deed("msg", "小雨"), time.time(), "")])
        items = self.call()[1]["items"]
        self.assertEqual({(i["kind"], i["name"], i["times"], i["known"]) for i in items}, {("open", "哔哩哔哩", 1, False), ("msg", "小雨", 1, False)})
        self.assertEqual(self.call(body={"action": "edit", "id": 1, "name": "抖音"})[0], 200)
        self.assertEqual({i["name"] for i in brain.items()}, {"抖音", "小雨"})
        for bad in ({"action": "edit", "id": 1, "name": "我的密码是 1234"}, {"action": "edit", "id": 99, "name": "抖音"}, {"action": "edit", "id": 1, "name": ""}, {"action": "drop"}, {}):
            self.assertEqual(self.call(body=bad)[0], 400, bad)
        self.assertEqual(len(self.call(body={"action": "remove", "id": 1})[1]["items"]), 1)
        self.call("/api/memory", {"action": "wipe"})      # “全部清掉”连这个一起
        self.assertEqual((self.call()[1]["items"], brain.items()), ([], []))

    def test_other_sites_cannot_read_it(self):
        self.assertEqual(self.call(Origin="https://evil.example")[0], 403)
        self.assertEqual(self.call(body={"action": "wipe"}, Origin="https://evil.example")[0], 403)


if __name__ == "__main__":
    unittest.main()
