"""名字听错了：按读音对上、改对一次就记住、实在认不出就请他打字。纯离线。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import fast_chat  # noqa: E402
import heard  # noqa: E402
import server  # noqa: E402
from desktop import phonetic  # noqa: E402
from desktop.deepseek import PlanRequest, _sound_hints  # noqa: E402
from desktop.protocol import ScreenFrame  # noqa: E402
from settings_store import SettingsStore  # noqa: E402

T = dict(zip("青茶差山爱抚夫视频专辑质智朴谱轻清言颜福胡建人发花哥飞灰机场小猫冬雪季度报表做要我看的打开微信",
             "qing cha cha shan ai fu fu shi pin zhuan ji zhi zhi pu pu qing qing yan yan fu hu jian ren fa hua ge fei hui ji chang xiao mao dong xue ji du bao biao zuo yao wo kan de da kai wei xin".split()))
ORD = lambda w: len(heard.plain(w)) <= 2  # noqa: E731


class MatchTests(unittest.TestCase):
    def tearDown(self):
        heard.ACCENT.clear()

    def test_name_in_a_request(self):
        for said, want in (("我要看青茶山爱抚的视频", "青茶山爱抚"), ("我要看这个在标签页的青茶山 F 的视频专辑", "青茶山 F"), ("把青茶山爱抚打开", "青茶山爱抚"),
                           ("在B站搜索青茶山爱抚然后播放", "青茶山爱抚"), ("打开浏览器", ""), ("三到八嗯。", ""), ("开个棒。", ""), ("打开第二集", ""),
                           ("你觉得今天天气怎么样", ""), ("声音大一点", ""), ("看一下几点了", ""), ("帮我把桌面整理一下", "")):
            self.assertEqual(heard.name_in(said), want, said)

    def test_same_sound_on_screen(self):
        self.assertEqual(heard.pair("青茶山爱抚", "青茶山IF 视频专辑 - 哔哩哔哩", T), "青茶山IF")
        self.assertEqual(heard.pair("青茶山 F", "青茶山IF 视频专辑", T), "青茶山IF")
        self.assertEqual(heard.pair("质朴轻言", "打开 智谱清言", T), "智谱清言")
        for said, name in (("青茶山爱抚", "青茶山视频"), ("冬季度报表", "雪季度报表"), ("青茶山", "青茶山视频"), ("报表第2集", "报表第3集")):
            self.assertEqual(heard.pair(said, name, T), "", (said, name))

    def test_spoken_then_typed(self):
        self.assertEqual(heard.align("我要看青茶山爱抚的视频", "我要看青茶山IF的视频", T), ("青茶山爱抚", "青茶山IF"))
        self.assertEqual(heard.align("我要看青茶山爱抚的视频", "打开微信", T), ("", ""))
        self.assertEqual(heard.align("打开报表第2集", "打开报表第3集", T), ("", ""))

    def test_learned_name_is_used(self):
        w = heard.merge(heard.merge({}, "青茶山爱抚", "青茶山IF", ORD), "质朴轻言", "智谱清言", ORD)
        for said, want in (("我要看青差山爱夫的视频", "我要看青茶山IF的视频"), ("打开质朴清颜", "打开智谱清言"), ("做人要质朴", "做人要质朴"), ("青茶山IF", "青茶山IF")):
            self.assertEqual(heard.apply(said, w, T, ORD), want)

    def test_ordinary_word_is_not_rewritten(self):
        w = heard.merge({}, "质朴", "智谱", ORD)
        self.assertEqual(w, {"智谱": "智谱"})
        self.assertLessEqual(len(heard.merge({f"错{i}字": f"对{i}字" for i in range(200)}, "青茶山爱抚", "青茶山IF", ORD)), heard.MAX_KEEP)

    def test_accent_needs_two_words(self):
        self.assertEqual(heard.learn_accent({"胡建人": "福建人"}, T), set())
        self.assertEqual(heard.same("hui", "fei"), 0.0)
        self.assertEqual(heard.learn_accent({"胡建人": "福建人", "灰机场": "飞机场"}, T), {frozenset("fh")})
        self.assertEqual(heard.same("hua", "fa"), heard.NEAR)      # 没教过的字也听得懂了
        self.assertEqual(heard.same("hua", "da"), 0.0)

    def test_page_text_is_searched_by_sound(self):
        with mock.patch.object(phonetic, "_table", T):
            hint = _sound_hints(PlanRequest(task="我要看青茶山爱抚的视频", frame=ScreenFrame(1000, 800), lines=[("@ 300 400", "青茶山IF 第一期"), ("@ 1 1", "小猫")]))
        self.assertIn("@ 300 400", hint)
        self.assertNotIn("小猫", hint)


class SpeltTests(unittest.TestCase):
    """真出过：说“搜索一下西然呀”听成“西洋呀”，他打字写了 xiranya.cn，却没跟听错的那个对上。"""
    BOOK = {**T, **dict(zip("西洋然呀你好搜索一下", "xi yang ran ya ni hao sou suo yi xia".split()))}
    COMMON = staticmethod(lambda w: w in ("西洋", "你好", "搜索", "一下"))

    def test_pinyin_names(self):
        self.assertEqual(heard.sounded("xiranya.cn", self.BOOK), ["xi", "ran", "ya"])
        for w in ("claude", "python.org", "abc", "github"):
            self.assertEqual(heard.sounded(w, self.BOOK), [], w)

    def test_said_then_typed(self):
        self.assertEqual(heard.align("帮我搜索一下西洋呀。", "搜索xiranya.cn", self.BOOK), ("西洋呀", "xiranya.cn"))
        self.assertEqual(heard.align("帮我搜索一下你好。", "搜索xiranya.cn", self.BOOK), ("", ""))

    def test_next_time_it_is_right(self):
        svc = ServerTests.service(self)
        with mock.patch.object(heard, "pinyin", lambda: self.BOOK), mock.patch.object(heard, "common_word", self.COMMON):
            svc.control("learn", {"heard": "西洋呀", "word": "xiranya.cn"})
            self.assertEqual(svc.known_names("帮我搜索一下西洋呀。"), "帮我搜索一下xiranya.cn。")
            self.assertEqual(svc.known_names("搜索西然呀"), "搜索xiranya.cn")      # 换个听错法，读音对得上也认得
            for plain in ("西洋呀，真好看", "这是西洋呀", "搜索西洋画"):      # 平常的话不动
                self.assertEqual(svc.known_names(plain), plain)

    def test_an_address_read_aloud(self):
        """真出过：说“搜索 xiranya.cn”听成“搜索西雅亚点 C N”，本机不认得，绕去问模型，花了八秒。"""
        book = {**self.BOOK, **dict(zip("雅亚设置", "ya ya she zhi".split()))}
        words = {"xiranya.cn": "xiranya.cn", "三仙归洞": "三仙归洞"}
        for said, right in {"搜索西雅亚点 C N": "搜索xiranya.cn", "帮我搜索一下西然呀点cn。": "帮我搜索一下xiranya.cn。", "打开 github 点 com": "打开 github.com",
                            "打开x i r a n y a 点 c n": "打开xiranya.cn", "访问 example 点 com 点 cn": "访问 example.com.cn", "搜索 xiranya.cn": "搜索 xiranya.cn"}.items():
            self.assertEqual(heard.said_address(said, words, book), right)
        for same in ("搜索西雅亚点 com", "打开设置点 C N", "搜索你好点 C N", "打开 word 点 AI", "邮箱是 abc 艾特 qq 点 com", "点第一个", "把音量调大点", "搜索西雅亚", "我觉得西雅亚点 C N 挺好看", "打开 CC Switch 点 com"):
            self.assertEqual(heard.said_address(same, words, book), same)
        two = {**words, "xiyanya.cn": "xiyanya.cn"}      # 两个都像：不猜
        self.assertEqual(heard.said_address("搜索西亚亚点 C N", {**two, "xi": "x"}, {**book, "烟": "yan"}), "搜索西亚亚点 C N")
        svc = ServerTests.service(self)
        with mock.patch.object(heard, "pinyin", lambda: book), mock.patch.object(heard, "common_word", self.COMMON):
            svc.control("learn", {"heard": "", "word": "xiranya.cn"})
            self.assertEqual(svc.known_names("搜索西雅亚点 C N"), "搜索xiranya.cn")


class ServerTests(unittest.TestCase):
    def service(self):
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.settings, svc.screen_words, svc.events = SettingsStore.memory(), (), []
        svc.emit = lambda kind, **k: svc.events.append((kind, k))
        return svc

    def test_learn_use_forget(self):
        svc = self.service()
        with mock.patch.object(heard, "pinyin", lambda: T), mock.patch.object(heard, "common_word", ORD):
            self.assertTrue(svc.control("learn", {"heard": "青茶山爱抚", "word": "青茶山IF"})["changed"])
            self.assertEqual(svc.known_names("我要看青差山爱夫的视频"), "我要看青茶山IF的视频")
            self.assertFalse(svc.control("learn", {})["changed"])
            self.assertIn("error", svc.control("learn", {"heard": "青茶山爱抚", "word": "密码123"}))
            self.assertIn("error", svc.control("learn", {"heard": "a", "word": "甲=乙"}))
            self.assertEqual(svc.control("learn", {"forget": "青茶山if"})["words"], {})

    def test_screen_name_never_replaces_finished_text(self):
        """到这一步只剩文字，不知道哪个字没听准：光在屏幕上的不换，他登记过的才换。"""
        svc = self.service()
        svc.screen_words = ("智谱清言", "青茶山")
        with mock.patch.object(heard, "pinyin", lambda: T), mock.patch.object(heard, "common_word", ORD):
            self.assertEqual(svc.known_names("打开质朴轻言"), "打开质朴轻言")
            svc.control("learn", {"word": "智谱清言"})
            self.assertEqual(svc.known_names("打开质朴轻言"), "打开智谱清言")
            self.assertEqual(svc.known_names("我要看微信"), "我要看微信")

    def test_another_name_on_screen_is_not_the_taught_one(self):
        """教过“青茶山”，屏幕上写着同音的“清茶山”，他说的就是后面这个：不换。屏幕上没有，才换成教过的。"""
        svc = self.service()
        with mock.patch.object(heard, "pinyin", lambda: {**T, "清": T["青"]}), mock.patch.object(heard, "common_word", ORD):
            svc.control("learn", {"word": "青茶山"})
            self.assertEqual(svc.known_names("打开清茶山"), "打开青茶山")
            svc.screen_words = ("清茶山",)
            self.assertEqual(svc.known_names("打开清茶山"), "打开清茶山")

    def test_ask_opens_the_typing_box(self):
        svc = self.service()
        svc.control("ask_name", "青茶山爱抚")
        self.assertEqual(svc.events, [("ask_name", {"heard": "青茶山爱抚"})])


class LearnTests(unittest.TestCase):
    """完整走一遍：说、没找到、打字、照着做、记住。"""

    def setUp(self):
        p = mock.patch.object(phonetic, "_table", T)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(heard.ACCENT.clear)
        self.now, self.words, self.asked, self.tasks, self.said = [100.0], {}, [], [], []
        self.reports = []
        runner = mock.Mock()
        runner.run.side_effect = lambda task, **k: (self.tasks.append(task), self.reports.pop(0))[1]

        def control(action, value):
            if action == "ask_name":
                self.asked.append(value)
                return {"ok": True}
            if action == "learn":
                old = dict(self.words)
                if value.get("forget"):
                    self.words = {k: v for k, v in self.words.items() if value["forget"] not in (k, v)}
                elif value.get("word"):
                    self.words = heard.merge(self.words, value["heard"], value["word"], ORD)
                return {"ok": True, "words": self.words, "changed": self.words != old}
            return {}
        self.brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m"), desktop_runner=runner,
                                              control_fn=control, clock=lambda: self.now[0])

    def report(self, done, *steps):
        rs = [SimpleNamespace(status="executed", detail="", command=SimpleNamespace(is_write=True, verb="go", text="T2", label=n, told="", to_dsl=lambda: "go T2")) for n in steps]
        return SimpleNamespace(ok=True, results=rs, executed=len(rs), done=done, errors=[], stopped=False, route="planner", rounds=1, extra={}, timing={})

    def turn(self, text, report=None, typed=False):
        self.now[0] += 8
        if report is not None:
            self.reports.append(report)
        self.brain.typed = typed
        return self.brain.handle_turn(text, lambda t, *_: self.said.append(t) or {})["reply"]

    def test_asks_then_remembers(self):
        reply = self.turn("我要看青茶山爱抚的视频", self.report("「青茶山爱抚」这个名字我没听准。"))
        self.assertIn("你打字告诉我", reply)
        self.assertEqual(self.asked, ["青茶山爱抚"])
        self.turn("青茶山IF", self.report("打开了。"), typed=True)
        self.assertIn("我要看青茶山IF的视频", self.tasks[-1])      # 不用再说一遍，直接接着办
        self.assertEqual(self.words["青茶山爱抚"], "青茶山IF")
        self.assertTrue(any("记住了" in s for s in self.said))
        self.assertIn("青茶山IF", self.brain._known())
        self.assertIn("绝不要切到", self.brain._desktop_runner.run.call_args.kwargs["initial_history"][0])      # 没有就是没有，不拿别的顶替

    def test_a_loose_de_is_not_part_of_the_name(self):
        """真出过：“打开可二的。”，他打字说是 claude，结果去开一个叫“claude的”的软件。"""
        self.assertIn("你打字告诉我", self.turn("打开可二的。", self.report("「可二」这个名字我没听准。")))
        self.turn("claude", self.report("打开了。"), typed=True)
        self.assertRegex(self.tasks[-1], r"打开claude。?$")

    def test_offer_first_then_ask(self):
        self.assertNotIn("打字", self.turn("我要看青茶山爱抚的视频", self.report("没看到青茶山爱抚的视频，要我去B站搜一下吗？")))
        self.assertIn("打字", self.turn("我要看青茶山爱抚的视频", self.report("没看到青茶山爱抚的视频，要我去B站搜一下吗？")))
        self.assertNotIn("打字", self.turn("我要看青茶山爱抚的视频", self.report("没看到青茶山爱抚的视频。")))      # 问过一次，不追着问

    def test_name_on_screen_is_used_at_once(self):
        self.brain.on_screen = ("起始页", "青茶山IF 视频专辑 - 哔哩哔哩")
        self.turn("我要看青茶山爱抚的视频", self.report("打开了。", "青茶山IF 视频专辑"))
        self.assertIn("我要看青茶山IF的视频", self.tasks[-1])
        self.now[0] += 30
        self.brain.settle_names()
        self.assertEqual(self.words, {"青茶山爱抚": "青茶山IF"})
        self.brain.on_screen = ("青茶山IF 视频", "青茶山AF 视频", "青茶山视频")      # 对得上的不止一个：不替他猜
        self.assertEqual(self.brain._sounds_like("我要看青茶山 F 的视频"), ("我要看青茶山 F 的视频", "", ""))

    def test_unrelated_guess_asks_at_once_but_close_guess_does_not(self):
        self.assertIn("打字", self.turn("切到标签页里的青茶山爱抚", self.report("标签页里没有青茶山爱抚，是 GitHub 那个吗？")))
        self.brain._names_asked = []
        self.assertNotIn("打字", self.turn("打开质朴轻言", self.report("列表里没看到质朴轻言，有个智谱清言，是它吗？")))

    def test_name_written_on_screen_is_not_questioned(self):
        self.brain.on_screen = ("青茶山IF 视频专辑",)
        self.turn("我要看青茶山爱抚的视频", self.report("没看到能播的视频。"))
        self.assertEqual(self.asked, [])

    def test_quick_path_asks_too(self):
        self.brain.try_instant = lambda *a, **k: setattr(self.brain, "_instant_report", self.report("没找到")) or "没找到青茶山爱抚。"
        self.assertIn("打字", self.turn("切到青茶山爱抚"))
        self.assertEqual(self.asked, ["青茶山爱抚"])

    def test_noise_never_opens_the_box(self):
        for noise in ("三到八嗯。", "三位七开头。", "一些听觉的特质"):
            self.turn(noise, self.report("没听清，你是要找哪个应用？"))
        self.assertEqual(self.asked, [])

    def test_new_request_typed_instead_of_a_name(self):
        self.turn("我要看青茶山爱抚的视频", self.report("「青茶山爱抚」这个名字我没听准。"))
        self.turn("把小猫报表打开", self.report("打开了。"), typed=True)
        self.assertEqual(self.words, {})
        self.assertIn("小猫报表", self.tasks[-1])

    def test_typing_the_whole_request_teaches_too(self):
        self.turn("我要看青茶山爱抚的视频", self.report("没看到青茶山爱抚的视频，要我去B站搜一下吗？"))
        self.turn("我要看青茶山IF的视频", self.report("打开了。"), typed=True)
        self.assertEqual(self.words.get("青茶山爱抚"), "青茶山IF")

    def test_learns_from_the_screen_unless_he_objects(self):
        ok = lambda: self.report("打开了。", "青茶山IF 视频专辑")  # noqa: E731
        self.turn("我要看青茶山爱抚的视频", ok())
        self.assertEqual(self.words, {})                  # 先不急着记
        self.turn("不对，不是这个", self.report("那是哪个？"))
        self.assertEqual(self.words, {})
        self.brain._attempts = []
        self.turn("我要看青茶山爱抚的视频", ok())
        self.now[0] += 30
        self.brain.settle_names()
        self.assertEqual(self.words, {"青茶山爱抚": "青茶山IF"})

    def test_special_word_typed_once(self):
        with mock.patch.object(phonetic, "_table", SpeltTests.BOOK):
            self.brain.try_instant = lambda *a, **k: setattr(self.brain, "_instant_report", self.report("搜出来了。")) or "搜出来了。"
            self.turn("帮我搜索一下西洋呀。")
            self.turn("搜索xiranya.cn", typed=True)
            self.assertEqual(self.words, {"西洋呀": "xiranya.cn"})
            self.words.clear()
            self.brain.words, self.brain._attempts = {}, []
            self.turn("搜索xiranya", typed=True)      # 没先说过，光打了一次，也记住
            self.assertEqual(self.words, {"xiranya": "xiranya"})
            self.turn("搜索python教程", typed=True)
            self.assertEqual(self.words, {"xiranya": "xiranya"})

    def test_name_read_on_screen_is_kept(self):
        """“我要看苍山老猫的视频”，屏幕上单独写着“苍山老猫 · 3天前”：用过就记住。标题里的半截、普通词不记。"""
        for said, label, kept in (("我要看苍山老猫的视频", "苍山老猫 · 3天前", {"苍山老猫": "苍山老猫"}),
                                  ("我要看冬雪季度的视频", "冬雪季度报表全记录", {})):
            self.words, self.brain.words, self.brain._attempts = {}, {}, []
            self.turn(said, self.report("在播了。", label))
            self.assertEqual(self.words, {})
            self.now[0] += 30
            self.brain.settle_names()
            self.assertEqual(self.words, kept)

    def test_forget(self):
        self.brain._learn_name(heard="青茶山爱抚", word="青茶山IF")
        self.turn("忘掉青茶山IF这个名字")
        self.assertEqual(self.words, {})

    def test_known_name_is_not_asked_again(self):
        self.brain._learn_name(heard="青茶山爱抚", word="青茶山IF")
        self.turn("我要看青茶山IF的视频", self.report("没找到青茶山IF。"))
        self.assertEqual(self.asked, [])

    def test_typed_name_reaches_the_runner_even_for_switching(self):
        seen = []
        runner = self.brain._desktop_runner
        run = runner.run.side_effect
        runner.run.side_effect = lambda task, **k: (seen.append(runner.exact), run(task, **k))[1]
        self.brain.try_instant = lambda *a, **k: None
        self.turn("切到标签页里的青茶山爱抚", self.report("标签页里没有青茶山爱抚，是 GitHub 那个吗？"))
        self.brain.try_instant = mock.Mock(side_effect=AssertionError("写明了名字的这句不走快速通道"))
        self.turn("青茶山IF", self.report("没看到。"), typed=True)
        self.assertEqual(seen[-1], "青茶山IF")
        self.assertEqual(runner.exact, "")


class ExactNameTests(unittest.TestCase):
    def test_other_tab_is_not_a_substitute(self):
        from desktop.backends.fake import FakeBackend
        from desktop.deepseek import FakePlanner
        from desktop.runner import DesktopRunner
        from desktop.scene import Scene, TabInfo, WindowInfo
        for tab, moved in (("GitHub", False), ("青茶山IF 视频专辑", True)):
            b, went = FakeBackend(), []
            b.scene = lambda tab=tab: Scene([WindowInfo(1, 1, "起始页", "Safari", False, True)], [TabInfo(1, 1, "起始页", 0, True, "W1"), TabInfo(2, 1, tab, 1, False, "W1")])
            b.switch_tab = lambda t, went=went: went.append(t.name) or True
            r = DesktopRunner(b, planner=FakePlanner(["go T2"] * 3), mode="drive", instant=False, max_rounds=3, input_guard_ms=0, text_first="off")
            r.exact = "青茶山IF"
            rep = r.run("看看这个")
            self.assertEqual(bool(went), moved, tab)
            if not moved:
                self.assertIn("没看到开着「青茶山IF」", rep.done)


class TypedFlagTests(unittest.TestCase):
    def test_listen_says_it_was_typed(self):
        import json
        import urllib.request
        svc = mock.Mock()
        svc.typed, svc.starting, svc.doubts = "青茶山IF", False, {}
        svc.listen.side_effect = ["青茶山IF", "青茶山爱抚"]
        svc.swaps_in.side_effect = lambda text: [("张千", "张谦", ["张倩"])] if text == "青茶山爱抚" else []
        make = getattr(server, "make_handler", None)
        if make is None:
            self.skipTest("没有单独的处理器工厂")
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), make(svc))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        got = []
        for _ in range(2):
            req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_port}/listen", json.dumps({"agent": "a", "timeout": 1}).encode(), {"Content-Type": "application/json"})
            got.append(json.loads(urllib.request.urlopen(req, timeout=5).read()))
        self.assertEqual([x["typed"] for x in got], [True, False])
        self.assertEqual([x.get("swaps") for x in got], [None, [["张千", "张谦", ["张倩"]]]])      # 改过字的名字一起交过去；没改过的不带


class WhichNameTests(unittest.TestCase):
    """名字不是识别器原样写的：发送、删除、付款之前先问是哪个；没改过的、平常的事不多问。"""

    PY = {**T, **dict(zip("张倩谦千给发消息说开会删除文件夹里合同李静婧是第一二个付款转一百块到", "zhang qian qian qian gei fa xiao xi shuo kai hui shan chu wen jian jia li he tong li jing jing shi di yi er ge fu kuan zhuan yi bai kuai dao".split()))}
    TWINS = ("张千", "张谦", ["张倩"])

    def setUp(self):
        for p in (mock.patch.object(heard, "pinyin", lambda: self.PY), mock.patch.object(phonetic, "_table", self.PY)):
            p.start()
            self.addCleanup(p.stop)
        LearnTests.setUp(self)

    report, turn = LearnTests.report, LearnTests.turn

    def say(self, text, *swaps, report=None):
        self.brain.swaps = swaps
        return self.turn(text, report)

    def test_both_names_are_offered_and_the_answer_is_used(self):
        for said in ("给张谦发消息说开会", "删除张谦的合同", "付款给张谦"):
            for answer, got in (("第二个", "张倩"), ("张倩", "张倩"), ("第一个", "张谦")):
                self.tasks.clear()
                reply = self.say(said, self.TWINS)
                self.assertIn("「张谦」，还是「张倩」？", reply)
                self.assertEqual(self.tasks, [], said)      # 问之前什么都没做
                self.assertEqual([c["say"] for c in self.brain._choices(reply)][:2], ["张谦", "张倩"])
                self.say(answer, report=self.report("办好了。", "发送"))
                self.assertEqual([t.rsplit("当前用户要求：", 1)[-1] for t in self.tasks], [said.replace("张谦", got)])
        self.assertEqual(self.words, {})      # 挑一次不等于教过它：下回说张谦还是张谦

    def test_something_odd_and_an_uncertain_name_is_one_question(self):
        """声音不对劲、名字又改过字：只问是哪个，不先问“要……吗”再问一遍。"""
        self.brain.doubt = "sound"
        self.assertIn("「张谦」，还是「张倩」？", self.say("删除张谦的合同", self.TWINS))
        self.assertEqual(self.tasks, [])
        self.brain.doubt = ""

    def test_a_nod_does_not_lose_the_uncertain_name(self):
        """先问了“要……吗”，他答“对”：那句“对”没有改过的名字，原来那句有，要一直带着。"""
        import careful
        self.brain._twice = (self.brain.clock(), "删除张谦的合同", (self.TWINS,))
        self.assertTrue(careful.yes("对"))
        self.assertIn("「张谦」，还是「张倩」？", self.say("对"))
        self.assertEqual(self.tasks, [])

    def test_an_unclear_answer_is_asked_again(self):
        """两个听着一样，他答的那句也可能被改过、写成第三种字：不算数，请他说第几个。"""
        self.say("给张谦发消息说开会", self.TWINS)
        self.assertIn("第一个，还是第二个", self.say("张谦", self.TWINS))
        self.assertIn("第一个，还是第二个", self.say("是张千"))
        self.assertEqual(self.tasks, [])
        self.say("第二个", report=self.report("发出去了。", "发送"))
        self.assertEqual(self.tasks, ["给张倩发消息说开会"])

    def test_one_name_is_still_confirmed(self):
        self.assertIn("是「李静」，还是「李婧」？", self.say("给李静发消息说开会", ("李婧", "李静", ["李婧"])))
        self.say("算了")
        self.assertIn("是「张谦」，还是「张千」？", self.say("给张谦发消息说开会", ("张千", "张谦", [])))      # 眼前只有张谦，他要的也可能就是原来写的那个
        self.assertIn("第一个，还是第二个", self.say("是的"))
        self.say("第一个", report=self.report("发出去了。", "发送"))
        self.assertEqual(self.tasks, ["给张谦发消息说开会"])
        self.assertIn("是「青茶山」吗？", self.say("把青茶山删掉", ("清差", "青茶山", [])))
        self.say("是的", report=self.report("删掉了。", "删除"))
        self.assertTrue(self.tasks[-1].endswith("把青茶山删掉"))

    def test_nothing_extra_is_asked(self):
        for said, swaps in (("给张谦发消息说开会", ()), ("打开张谦的合同", (self.TWINS,)), ("给张倩发消息说开会", (self.TWINS,)), ("删除这个文件夹", (("文价", "文件", None),)),
                            ("给张谦发消息说开会", (("凯", "开", None),))):
            self.tasks.clear()
            self.say(said, *swaps, report=self.report("办好了。", "发送"))
            self.assertEqual([t.rsplit("当前用户要求：", 1)[-1] for t in self.tasks], [said], swaps)
        self.brain.words = {"张千": "张谦"}      # 教过它“写成张千就是张谦”，眼前又没有第二个像的
        self.tasks.clear()
        self.say("给张谦发消息说开会", ("张千", "张谦", []), report=self.report("办好了。", "发送"))
        self.assertEqual(self.tasks, ["给张谦发消息说开会"])

    def test_found_out_only_when_about_to_send(self):
        """话里没说要发，办着办着要点“发送”了：执行器停下来问，答了接着办。"""
        rep = self.report("名字没听准，说第几个就行：是「张谦」，还是「张倩」？")
        rep.extra = {"which": "张谦"}
        self.assertIn("还是「张倩」", self.say("把合同转到张谦那里", self.TWINS, report=rep))
        self.say("第二个", report=self.report("办好了。", "发送"))
        self.assertTrue(self.tasks[-1].endswith("把合同转到张倩那里"), self.tasks[-1])

    def test_the_service_remembers_what_was_written(self):
        svc = ServerTests.service(self)
        svc.rec_lock, svc.screen_words = threading.Lock(), ("张谦", "张倩")
        svc.rec = SimpleNamespace(set_words=lambda *a, **k: None, raw="给张千发消息。")
        with mock.patch.object(server.engine, "transcribe", lambda rec, x: "给张谦发消息。"):
            self.assertEqual(svc.recognize(None), "给张谦发消息。")
        raw, near = svc.raws["给张谦发消息。"]
        self.assertEqual(raw, "给张千发消息。")
        svc.swaps = (("给张谦发消息。", server.asr_context.swapped(raw, "给张谦发消息。", near, self.PY)),)
        self.assertEqual(svc.swaps_in("打开微信"), [])
        self.assertEqual(svc.swaps_in("嗯 给张谦发消息。"), [("张千", "张谦", ["张倩"])])
        self.assertEqual(svc.swaps_in("给张谦发消息。"), [])      # 交过一次就不再算


if __name__ == "__main__":
    unittest.main()
