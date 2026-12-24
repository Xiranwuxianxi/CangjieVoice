"""看得见整个桌面（所有窗口 / 标签页 / 任务栏）、英文听成中文也能对上、用户重复就换办法。纯离线。"""
from __future__ import annotations

import os
import tempfile
import time
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
from desktop import apps, phonetic, window_words  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.backends.uia import BROWSER_TAB_CLASS  # noqa: E402
from desktop.deepseek import SYSTEM_PROMPT, FakePlanner, PlanRequest, build_messages  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ActionCommand, ElementTable, UIElement  # noqa: E402
from desktop.runner import DesktopRunner, open_query, tab_query  # noqa: E402
from desktop.safety import SafetyGate  # noqa: E402
from desktop.scene import Scene, TabInfo, WindowInfo, tab_title  # noqa: E402

TABS = ["爱听写 - 免费雅思机考网 - 属于未命名群组", "coding_agent_from_scratch_lecture.py - Google 云端硬盘 - 属于未命名群组",
        "个人中心 · 魔搭社区 - 属于“SGLang课程资料”群组", "提示词精修 - 属于“实用工具”群组 - 内存用量 - 95.0 MB",
        "Cloud_Library_Social - Google 云端硬盘", "模型路由器解析 - Google Gemini - 内存用量 - 340 MB", "周周练-写作话题词(1).pdf"]
LEXICON = bool(phonetic.table())


class DeskFake(FakeBackend):
    """两个浏览器窗口以外还有 Word；标签页全在后面的浏览器窗口里。"""

    def __init__(self, selected=3, front="Word", works=True):
        super().__init__(process_name="WINWORD.EXE", window_title="作业.docx - Word")
        self.selected, self.front, self.works = selected, front, works
        self.switched, self.ops = [], []

    def scene(self):
        return Scene([WindowInfo(1, 11, "作业.docx - Word", "WINWORD.EXE", foreground=self.front == "Word"),
                      WindowInfo(2, 22, "提示词精修 - 页问", "Tabbit Browser.exe", foreground=self.front != "Word"),
                      WindowInfo(3, 33, "小记 · 语雀", "语雀.exe", minimized=True)],
                     [TabInfo(i + 1, 22, n, i, i == self.selected, "W2") for i, n in enumerate(TABS)])

    def switch_tab(self, tab):
        self.switched.append(tab.name)
        return self.works

    def window_op(self, win, op):
        self.ops.append((op, win.title))
        return self.works


def run(backend, text, *rounds, retry="", mode="drive"):
    planner = FakePlanner(list(rounds) or ['done "?"\n'])
    r = DesktopRunner(backend, planner=planner, mode=mode, input_guard_ms=0, max_rounds=5, text_first="off", confirm=lambda cmd, why: True)
    r.retry = retry
    return r.run(text), planner


@unittest.skipUnless(LEXICON, "需要 models/ 里的拼音词典")
class SoundTests(unittest.TestCase):
    def test_english_names_heard_as_chinese(self):
        for said, name in (("谷歌ja妹奶", TABS[5]), ("杰米尼", TABS[5]), ("吉特哈布", "foo/bar · GitHub"), ("诺神", "Notion"),
                           ("谷歌jam栏", TABS[5])):
            self.assertGreaterEqual(phonetic.cross_score(said, name), 0.7, (said, name))

    def test_plain_chinese_does_not_hit_english_names(self):
        for said in ("提示词进修", "我队伍成绩", "周周练写作话题", "窗口最小化"):
            for name in ("Building Persistent Agents", "Docker Desktop", "modern-software-dev-assignments", TABS[5]):
                self.assertLess(phonetic.cross_score(said, name), 0.7, (said, name))

    def test_hint_names_the_tab(self):
        hits = phonetic.similar("打开左边浏览器的谷歌ja妹奶。", DeskFake().scene().names())
        self.assertEqual(hits[0][0], "T6")

    def test_sound_decides_between_google_tabs(self):
        b = DeskFake()
        _, planner = run(b, "打开左边浏览器的谷歌jam栏。")
        self.assertEqual((b.switched, planner.requests), (["模型路由器解析 - Google Gemini"], []))

    def test_site_name_alone_is_not_a_match(self):
        """Gemini 那页没开着时，不能因为都带“谷歌”就切到云端硬盘还说打开了。"""
        drive = "我的云端硬盘 - Google 云端硬盘"
        for said in ("打开左边浏览器的谷歌ja妹奶。", "打开左边浏览器的谷歌jam栏。", "打开云端硬盘里那个 cloud library 的页面"):
            b = DeskFake()
            b.scene = lambda: Scene([WindowInfo(2, 22, "x", "Tabbit Browser.exe", foreground=True)],
                                    [TabInfo(1, 22, drive, 0, False, "W2"), TabInfo(2, 22, "两数之和 - 力扣", 1, True, "W2")])
            _, planner = run(b, said)
            self.assertEqual((b.switched, len(planner.requests)), ([], 1), said)
        b = DeskFake()
        b.scene = lambda: Scene([WindowInfo(2, 22, "x", "Tabbit Browser.exe", foreground=True)], [TabInfo(1, 22, drive, 0, False, "W2")])
        run(b, "切到谷歌云端硬盘那个标签页")
        self.assertEqual(b.switched, [drive])

    def test_gemini_window_is_hinted_even_without_google_in_its_name(self):
        from desktop import phonetic
        names = [("W1", "Gemini"), ("W2", "WorkBuddy"), ("W3", "Claude"), ("T1", "我的云端硬盘 - Google 云端硬盘"),
                 ("T2", "(7) Stanford CS336 Language Modeling from Scratch"), ("T3", "openworker/harness/README.md at main")]
        for said in ("打开左边浏览器的谷歌jam栏。", "打开左边浏览器的谷歌ja妹奶。"):
            self.assertEqual([h[0] for h in phonetic.similar(said, names)], ["W1"], said)
        self.assertEqual(phonetic.similar("打开谷歌浏览器", names), [])

    def test_key_word_check_keeps_good_matches(self):
        from desktop.runner import _key_missing
        for said, name in (("谷歌ja妹奶", "Google Gemini"), ("谷歌jam栏", "Google Gemini"), ("gemini 那个 tab", "Google Gemini"),
                           ("我的队伍成绩modtocope", "我的队伍成绩 - ModelScope"), ("open worker 那个 read me", "OpenWorker/README.md at main"),
                           ("谷歌", "我的云端硬盘 - Google 云端硬盘"), ("git hub", "GitHub"), ("力扣", "两数之和 - 力扣")):
            self.assertFalse(_key_missing(said, name), said)

    def test_misheard_gemini_tab_opens_without_model(self):
        b = DeskFake()
        rep, planner = run(b, "打开左边浏览器的谷歌ja妹奶。")
        self.assertEqual((b.switched, rep.done, planner.requests), (["模型路由器解析 - Google Gemini"], "打开了。", []))


class ManyTabs(DeskFake):
    """真实浏览器的样子：关掉一页后，后面的往前挪；urls 是每一页的网址。"""

    def __init__(self, names, urls=None, selected=0, **kw):
        super().__init__(selected=selected, front="Browser", **kw)
        self.open = [[n, u] for n, u in zip(names, urls or [f"site/{n}" for n in names])]
        self.at, self.closed = self.open[selected], []

    def scene(self):
        return Scene([WindowInfo(1, 22, "x", "Tabbit Browser.exe", foreground=True)],
                     [TabInfo(i + 1, 22, t[0], i, t is self.at, "W1") for i, t in enumerate(self.open)])

    def select_tab(self, tab):
        assert self.open[tab.index][0] == tab.name
        self.at = self.open[tab.index]
        return True

    def page_url(self, hwnd):
        return self.at[1]

    def close_tab(self, tab):
        if not self.works:
            return self.works
        self.select_tab(tab)
        self.closed.append(self.open.pop(tab.index))
        self.at = self.open[min(tab.index, len(self.open) - 1)]
        return True


class CloseTabsTests(unittest.TestCase):
    """2026-12-22 真人试用：“取消重复的标签页”点了 21 下侧栏，一页也没关掉。"""
    NAMES = ["雅思", "雅思", "Gemini", "雅思", "新标签页", "作业", "新标签页"]

    def test_what_people_say(self):
        from desktop.tab_words import wants_dedupe
        hist = "近期用户原话（仅作参考）：取消重复的标签页。重新查看真实屏幕。当前用户要求："
        for said in ("取消重复的标签页", "把一样的标签页都关了", "让你直接关闭多的标签页， 同样的标签页关掉。", "重复的网页只留一个", "删掉重复的标签", "呃， 雅思解作评分标准打开了三个， 保佑一个就行了。",
                     "浏览器是打开了三个同样的文件夹， 你只要保留了一个就行了。",
                     hist + "一样的全都删掉。", hist + "我说让你删标签页。", hist + "直接点叉关掉就行了呀， 为什么要那么麻烦呢？", hist + "同样的关掉， 不要点那么多出来。"):
            self.assertTrue(wants_dedupe(said), said)
        for said in ("一样的全都删掉。", "关掉这个标签页", "别关重复的标签页", "有没有重复的标签页", "删掉重复的文件", "太多的标签页了", "打开了三个文档，保留一个", "留一个给我", "关掉雅思那个标签页", "重复的标签页关了吗",
                     hist + "谁让你给我点那么多呀？", hist + "你点那个干嘛？", hist + "关掉记事本", hist + "打开 Gemini"):
            self.assertFalse(wants_dedupe(said), said)

    def test_keeps_one_of_each_and_returns_to_the_page_in_view(self):
        for selected in range(len(self.NAMES)):
            b = ManyTabs(self.NAMES, selected=selected)
            seen = b.at[0]
            rep, planner = run(b, "取消重复的标签页")
            self.assertEqual(sorted(t[0] for t in b.open), sorted(set(self.NAMES)), selected)
            self.assertEqual((b.at[0], rep.done, planner.requests), (seen, "关掉了3个重复的。", []))

    def test_only_the_named_one_when_named(self):
        b = ManyTabs(self.NAMES)
        run(b, "雅思打开了三个，保留一个就行了")
        self.assertEqual(sorted(t[0] for t in b.open), sorted(["雅思", "Gemini", "新标签页", "作业", "新标签页"]))

    def test_complaint_does_not_send_it_back_to_clicking(self):
        b = ManyTabs(self.NAMES)
        rep, planner = run(b, "近期用户原话：取消重复的标签页。当前用户要求：我说让你删标签页。", retry="x")
        self.assertEqual((len(b.closed), planner.requests), (3, []))

    def test_same_name_other_page_is_kept(self):
        b = ManyTabs(["Gemini", "Gemini", "Gemini"], ["g/1", "g/2", "g/1"])
        rep, _ = run(b, "关掉重复的标签页")
        self.assertEqual([t[1] for t in b.open], ["g/1", "g/2"])
        self.assertEqual(rep.done, "关掉了1个重复的。还有1个名字一样、内容不同，我留着了。")

    def test_nothing_to_close_and_failure_are_said_plainly(self):
        self.assertEqual(run(ManyTabs(["a1", "b1"]), "关掉重复的标签页")[0].done, "没有重复的标签页了。")
        rep, _ = run(ManyTabs(["a1", "a1"], works=False), "关掉重复的标签页")
        self.assertEqual(rep.done, "有一个没关掉，你看看它是不是在问什么。")

    def test_no_answer_never_closes_one_too_many(self):
        for really in (True, False):       # 超时了：有时其实已经关掉，有时真没关
            b = ManyTabs(["a1", "a1", "b1"])
            real, calls = b.close_tab, []

            def flaky(tab):
                calls.append(tab.ref)
                if len(calls) == 1:
                    if really:
                        real(tab)
                    return None
                return real(tab)
            b.close_tab = flaky
            rep, _ = run(b, "关掉重复的标签页")
            self.assertEqual(([t[0] for t in b.open], rep.done, len(calls)), (["a1", "b1"], "关掉了1个重复的。", 1 if really else 2))

    def test_edge_memory_note_is_not_part_of_the_name(self):
        self.assertEqual(tab_title("作业 - 内存使用量 - 19.7 MB"), "作业")

    def test_planner_can_close_several_tabs_in_one_go(self):
        b = ManyTabs(self.NAMES, selected=5)
        rep, _ = run(b, "把雅思那几个标签页全关掉", 'close T1\nclose T2\nclose T4\ndone "雅思的都关了。"\n')
        self.assertEqual(([t[0] for t in b.open], b.at[0], rep.done), (["Gemini", "新标签页", "作业", "新标签页"], "作业", "雅思的都关了。"))

    def test_planner_may_not_close_unasked(self):
        b = ManyTabs(self.NAMES)
        run(b, "看看雅思那页讲了什么", 'close T1\ndone "好"\n', 'done "没看到。"\n')
        self.assertEqual(b.closed, [])

    def test_long_click_run_is_cut(self):
        b = DeskFake()
        rep, _ = run(b, "整理一下左边", "".join(f"click 100 {100 + 40 * i}\n" for i in range(20)), 'done "没弄成。"\n')
        self.assertEqual(sum(r.command.verb == "click" and r.status == "executed" for r in rep.results), 5)

    def test_delete_wording_closes_current_tab(self):
        from desktop.instant import InstantRouter
        for said in ("删掉这个标签页", "把这个标签页删了", "叉掉当前标签页", "关掉这个标签页"):
            self.assertEqual(InstantRouter().route(said, "windows", "chrome.exe", "x").label, "close-tab", said)
        got = InstantRouter().route("删除这个页面", "windows", "chrome.exe", "x")   # Notion 里是删文档
        self.assertIsNone(got)


class SceneTests(unittest.TestCase):
    def test_title_and_group(self):
        s = DeskFake().scene()
        self.assertEqual((s.tabs[0].name, s.tabs[0].group), ("爱听写 - 免费雅思机考网", ""))
        self.assertEqual((s.tabs[2].name, s.tabs[2].group), ("个人中心 · 魔搭社区", "SGLang课程资料"))
        self.assertEqual(tab_title(TABS[3]), "提示词精修")
        self.assertIs(s.get("t6"), s.tabs[5])
        self.assertIsNone(s.get("T99"))

    def test_only_browser_tabs_not_page_tabs(self):
        for cls in ("Tab", "TabView", "EdgeTab", "tabbrowser-tab"):
            self.assertTrue(BROWSER_TAB_CLASS.search(cls), cls)
        for cls in ("tab", "nav-tab active", "ant-tabs-tab", ""):
            self.assertFalse(BROWSER_TAB_CLASS.search(cls), cls)

    def test_model_sees_every_window_and_tab(self):
        b = DeskFake()
        req = PlanRequest(task="看看", frame=b.capture(), elements=ElementTable(), scene=b.scene())
        text = build_messages(req, vision=False)[1]["content"]
        for need in ('W3 "小记 · 语雀" 语雀.exe [已最小化]', 'T6 "模型路由器解析 - Google Gemini" W2', "[正显示]"):
            self.assertIn(need, text)
        self.assertIn("go T5", SYSTEM_PROMPT)

    def test_element_says_where_it_is(self):
        t = ElementTable([UIElement(1, "button", "企业微信", (10, 10, 40, 40), where="任务栏")])
        self.assertIn("在:任务栏", t.to_prompt(100, 100))

    def test_commands(self):
        p = LineParser(100, 100, scene=DeskFake().scene())
        cmds = p.parse_all('go T6\nminimize w1\nclose W3\ngo T99\nminimize T1\nthink "上次点错了"\n')
        self.assertEqual([(c.verb, c.text) for c in cmds],
                         [("go", "T6"), ("minimize", "W1"), ("close", "W3"), ("think", "上次点错了")])
        self.assertEqual(len(p.errors), 2)
        gate = SafetyGate(mode="drive")
        self.assertEqual([gate.check(c).verdict for c in cmds[:3]], ["allow", "allow", "confirm"])

    def test_planner_switches_window_and_failure_is_not_hidden(self):
        b = DeskFake()
        said = "看看语雀里记了些东西的那个窗口"      # 说得绕，本机对不上名字，得模型来切
        rep, planner = run(b, said, 'go W3\ndone "出来了。"')
        self.assertEqual((b.ops, rep.done, len(planner.requests)), ([("go", "小记 · 语雀")], "出来了。", 1))
        rep, _ = run(DeskFake(works=False), said, 'go W3\ndone "出来了。"', 'done "没切过去。"')
        self.assertEqual(rep.done, "没切过去。")

    def test_bare_name_switches_window_and_failure_is_not_hidden(self):
        """光念名字，本机就切；没切成不许说到了，接着交给看着屏幕的。"""
        b = DeskFake()
        rep, planner = run(b, "看看语雀")
        self.assertEqual((b.ops, rep.done, planner.requests), ([("go", "小记 · 语雀")], "到前面了。", []))
        rep, planner = run(DeskFake(works=False), "看看语雀", 'go W3\ndone "出来了。"', 'done "没切过去。"')
        self.assertEqual((rep.done, len(planner.requests)), ("没切过去。", 2))

    def test_dry_run_does_not_touch_windows(self):
        b = DeskFake()
        run(b, "看看语雀", 'go W3\ndone "出来了。"', mode="dry-run")
        self.assertEqual(b.ops, [])


class OpenTabTests(unittest.TestCase):
    def test_open_query(self):
        self.assertEqual(open_query("帮我打开Gemini。"), "Gemini")
        for t in ("打开微信，然后发消息", "新建标签页", "播放", "关闭 Gemini"):
            self.assertIsNone(open_query(t), t)
        self.assertIsNone(tab_query("帮我打开浏览器"))

    def test_open_site_prefers_the_tab_already_open(self):
        b = DeskFake()
        with mock.patch.object(apps.default_index(), "resolve", return_value=SimpleNamespace(kind="url", known=True)):
            rep, planner = run(b, "打开 Gemini")
        self.assertEqual((b.switched, rep.route, planner.requests), (["模型路由器解析 - Google Gemini"], "tab", []))

    def test_installed_app_wins_over_tab(self):
        b = DeskFake()
        with mock.patch.object(apps.default_index(), "resolve", return_value=SimpleNamespace(kind="path", known=True)):
            run(b, "打开 Gemini", 'done "?"')
        self.assertEqual(b.switched, [])

    def test_two_alike_tabs_go_to_model(self):
        b = DeskFake()
        _rep, planner = run(b, "打开浏览器里谷歌那个页面", 'done "要哪一个？"')
        self.assertEqual(b.switched, [])
        self.assertEqual(len(planner.requests[0].scene.tabs), len(TABS))

    def test_letters_in_common_are_not_a_match(self):
        """“哔哩哔哩”没开着时，不能因为字母都出现过就切到 Cloud_Library_Social。"""
        b = DeskFake()
        run(b, "切到哔哩哔哩的页面", 'done "没看到。"')
        self.assertEqual(b.switched, [])

    def test_failed_switch_is_not_reported_as_done(self):
        rep, planner = run(DeskFake(works=False), "切到周周练写作话题那个标签页", 'done "没切过去。"')
        self.assertEqual(rep.done, "没切过去。")
        self.assertTrue(any("没成功" in h for h in planner.requests[0].history))


class RetryTests(unittest.TestCase):
    def test_already_open_is_not_repeated_when_user_insists(self):
        b = DeskFake(selected=5, front="browser")
        rep, _ = run(b, "切到 Gemini 那个标签页")
        self.assertEqual(rep.done, "已经在这页了。")
        rep, planner = run(b, "切到 Gemini 那个标签页", 'think "已经在这页"\ndone "已经开着了。"', 'go T5\ndone "切过去了。"',
                           retry="注意：用户又说了一遍")
        self.assertEqual((b.switched, rep.done), (["Cloud_Library_Social - Google 云端硬盘"], "切过去了。"))
        self.assertTrue(any("一步都没做" in h for h in planner.requests[1].history))
        self.assertIn("又说了一遍", build_messages(planner.requests[0], vision=False)[1]["content"])

    def test_complaint_without_a_name_never_switches_on_its_own(self):
        b = DeskFake()
        run(b, "你没打开打开浏览器，那个我打开窗口页。", 'done "要哪一页？"', retry="注意")
        self.assertEqual(b.switched, [])

    def test_insisting_model_ends_with_a_question(self):
        rep, _ = run(DeskFake(), "打开浏览器", 'done "已经开着了。"', 'done "浏览器开着呢。"', retry="注意")
        self.assertIn("哪一个", rep.done)

    def test_question_or_refusal_is_accepted_at_once(self):
        rep, planner = run(DeskFake(), "打开浏览器", 'done "要 Gemini 还是云盘？"', retry="注意")
        self.assertEqual((rep.done, len(planner.requests)), ("要 Gemini 还是云盘？", 1))

    def brain(self, *reports):
        seen, now = [], [100.0]
        runner = mock.Mock(retry="")
        it = iter(reports)
        runner.run.side_effect = lambda *a, **k: (seen.append(runner.retry), next(it))[1]
        b = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m"),
                                     desktop_runner=runner, clock=lambda: now[0])
        return b, seen, now, runner

    @staticmethod
    def report(done, dsl=("click", 353, 33)):
        cmd = ActionCommand(verb=dsl[0], x=dsl[1], y=dsl[2])
        return SimpleNamespace(ok=True, done=done, errors=[], stopped=False, route="planner", rounds=1, extra={}, timing={},
                               results=[SimpleNamespace(command=cmd, status="executed", detail="")])

    def test_real_failure_replayed(self):
        """2026-12-22 00:35 那三句：第三句是在抱怨，必须带着前两次做过什么去重新想。"""
        b, seen, now, runner = self.brain(*[self.report("谷歌打开了。")] * 3)
        for t in ("打开谷歌这边啊。", "把左边浏览器的谷歌ja妹奶弄出来。", "你没打开打开浏览器，那个我打开窗口页。"):
            b.handle_turn(t, lambda *a: {})
            now[0] += 10
        self.assertEqual(seen[:2], ["", ""])
        for need in ("上次没做对", "click 353 33", "谷歌ja妹奶", "think"):
            self.assertIn(need, seen[2])
        self.assertEqual(runner.retry, "")

    def test_same_sentence_again_is_a_retry_and_escalates(self):
        b, seen, now, _ = self.brain(*[self.report("好了。")] * 3)
        for t in ("把字幕打开一下", "把字幕打开一下。", "把字幕给打开一下"):
            b.handle_turn(t, lambda *a: {})
            now[0] += 8
        self.assertEqual(seen[0], "")
        self.assertIn("又说了一遍", seen[1])
        self.assertIn("连续 2 次", seen[2])

    def test_things_people_say_repeatedly_are_not_retries(self):
        for t in ("往下翻一点看看", "点下一个视频", "声音再大一点"):
            b, seen, now, _ = self.brain(*[self.report("好了。")] * 2)
            for _i in range(2):
                b.handle_turn(t, lambda *a: {})
                now[0] += 5
            self.assertFalse(any(seen), t)

    def test_old_or_unrelated_request_is_not_a_retry(self):
        b, seen, now, _ = self.brain(*[self.report("好了。")] * 3)
        b.handle_turn("把字幕打开一下", lambda *a: {})
        now[0] += 5
        b.handle_turn("把左边那个文件夹拖到桌面", lambda *a: {})
        now[0] += fast_chat.RETRY_WINDOW_S + 1
        b.handle_turn("把左边那个文件夹拖到桌面", lambda *a: {})
        self.assertEqual(seen, ["", "", ""])


class ClosedForRealTests(unittest.TestCase):
    """真实记录里：连着三次点同一个空白角落，每次都说“关掉了”。"""

    def test_click_at_nothing_is_not_closed(self):
        b = DeskFake()
        rep, planner = run(b, "屏幕上那个小窗关掉它", 'click 990 990\ndone "关掉了。"\n', 'done "没找到那个小窗，它在哪？"\n')
        self.assertEqual(len(planner.requests), 2)
        self.assertNotIn("关掉了", rep.done)


class EverydayQuestionTests(unittest.TestCase):
    def test_what_is_open_is_answered_from_the_list(self):
        b = DeskFake()
        rep, planner = run(b, "现在开着哪些窗口啊")
        self.assertEqual(len(planner.requests), 0)
        self.assertIn("开着3个窗口", rep.done)
        self.assertIn("语雀", fast_chat._report_text(rep, ""))
        rep, _ = run(b, "浏览器里打开了哪些网页")
        self.assertIn(f"开着{len(TABS)}个网页", rep.done)
        self.assertNotIn("内存用量", rep.done)
        self.assertEqual((b.switched, b.ops), ([], []))

    def test_bring_a_window_out_without_model(self):
        b = DeskFake()
        rep, planner = run(b, "帮我把语雀调出来看看")
        self.assertEqual((len(planner.requests), b.ops), (0, [("go", "小记 · 语雀")]))
        self.assertEqual(rep.done, "调出来了。")

    def test_bring_failure_goes_to_the_model(self):
        _rep, planner = run(DeskFake(works=False), "把语雀调出来")
        self.assertGreaterEqual(len(planner.requests), 1)

    def test_place_words_are_not_part_of_the_name(self):
        self.assertEqual(open_query("打开 Gemini 这边啊。"), "Gemini")
        self.assertEqual(open_query("把周周练那个文档调出来看看"), "周周练")

    def close_case(self, said, element):
        """返回 (点了没有, 是不是因为“没说要关”被拦下)。"""
        b = DeskFake()
        with mock.patch.object(b, "elements", lambda frame=None: ElementTable([element])):
            rep, _ = run(b, said, f"click #{element.id}\n", 'done "没看到字幕开关，是哪个软件？"\n')
        clicks = [r for r in rep.results if r.command.verb == "click"]
        return any(r.status == "executed" for r in clicks), any("没说要关" in r.detail for r in clicks)

    def test_never_closes_things_the_user_did_not_mention(self):
        bar = UIElement(1, "button", "×", (900, 2, 20, 20))
        self.assertEqual(self.close_case("把字幕打开一下", bar), (False, True))
        self.assertEqual(self.close_case("把右上角那个叉点掉", bar), (True, False))
        self.assertFalse(self.close_case("把字幕打开一下", UIElement(1, "button", "关闭", (500, 500, 40, 20), popup=True))[1])


class SceneReuseTests(unittest.TestCase):
    """窗口清单短时复用：没动过才复用，动过、换了窗口、用户碰了键鼠都要重读。"""

    def setUp(self):
        self.b = DeskFake()
        self.reads = 0
        plain = self.b.scene

        def scene():
            self.reads += 1
            return plain()
        self.b.scene = scene
        self.front, self.idle = ("作业.docx - Word", "WINWORD.EXE"), 60000
        self.b.foreground_info = lambda: self.front
        self.b.user_idle_ms = lambda: self.idle
        self.r = DesktopRunner(self.b, planner=FakePlanner(['done "?"\n']), mode="drive", input_guard_ms=0)
        self.r.frame_cache.ttl_ms = 1200

    def test_reused_until_something_happens(self):
        self.r._scene()
        self.r._scene()
        self.assertEqual(self.reads, 1)
        self.r.invalidate_frame()               # 做过动作
        self.r._scene()
        self.assertEqual(self.reads, 2)
        self.front = ("语雀", "语雀.exe")        # 前台换了
        self.r._scene()
        self.assertEqual(self.reads, 3)
        time.sleep(0.06)
        self.idle = 0                           # 用户刚碰过键鼠
        self.r._scene()
        self.assertEqual(self.reads, 4)

    def test_off_when_frames_are_not_cached(self):
        self.r.frame_cache.ttl_ms = 0
        self.r._scene()
        self.r._scene()
        self.assertEqual(self.reads, 2)


class NewPageTests(unittest.TestCase):
    """去新网址不能冲掉用户正看着的网页。"""

    def pressed(self, text, *rounds, proc="Tabbit Browser.exe", title="提示词精修 - 页问"):
        b = DeskFake()
        b.process_name, b.window_title = proc, title
        b.foreground_info = lambda: (title, proc)
        rep, _ = run(b, text, *rounds)
        return ["+".join(r.command.keys) for r in rep.results if r.command.verb == "press"]

    def test_opens_its_own_tab(self):
        go = 'press ctrl+l\ntype "gemini.google.com"\npress enter\ndone "开了。"\n'
        self.assertEqual(self.pressed("帮我上网看一下 Gemini 官网", go)[:1], ["ctrl+t"])
        self.assertEqual(self.pressed("帮我上网看一下 Gemini 官网", "press ctrl+t\n" + go)[:2], ["ctrl+t", "ctrl+l"])

    def test_leaves_other_cases(self):
        go = 'press ctrl+l\ndone "好了。"\n'
        self.assertEqual(self.pressed("把当前这页的网址改成百度", go)[:1], ["ctrl+l"])
        self.assertEqual(self.pressed("帮我去下载目录", go, proc="Arke.exe", title="下载 - Arke")[:1], ["ctrl+l"])


class BrowserLiveFindings(unittest.TestCase):
    """2026-12-22 真机实测抓到的：窗口在屏幕中间时把标签页的叉当弹窗叉点了；没点开也说点开了；没有上一页也说退回去了。"""

    def browser(self, els=(), title="雅思写作评分标准 - 搜索 - 页问"):
        b = FakeBackend(elements=list(els), window_title=title, process_name="Tabbit Browser.exe")
        b.scene = lambda: Scene([WindowInfo(1, 11, title, "Tabbit Browser.exe", foreground=True)], [])
        return b

    def test_tab_close_button_in_a_mid_screen_window(self):
        w, h = FakeBackend().capture().width, FakeBackend().capture().height
        tab = UIElement(1, "tab", "雅思写作评分标准", (int(.30 * w), int(.68 * h), int(.13 * w), int(.02 * h)))
        cross = UIElement(2, "button", "关闭", (int(.41 * w), int(.685 * h), int(.01 * w), int(.01 * h)))
        popup = UIElement(3, "button", "关闭", (int(.70 * w), int(.50 * h), int(.01 * w), int(.01 * h)))
        b = self.browser([tab, cross, popup])
        run(b, "往下找找评分表", 'click #2\n', 'done "没找到。"\n')
        self.assertFalse([x for x in b.log if "click" in x])
        b = self.browser([tab, cross, popup])
        run(b, "往下找找评分表", 'click #3\n', 'done "没找到。"\n')
        self.assertTrue([x for x in b.log if "click" in x])

    def test_link_must_really_open(self):
        rep, _ = run(self.browser(), "点开第一个结果", 'click 500 500 "评分标准"\ndone "第一个结果点开了。"\n', *['done "第一个结果点开了。"\n'] * 3)
        self.assertIn("没点开", rep.done)

    def test_window_already_in_front_is_never_questioned(self):
        title = "*今天要交数 - Notepad"
        b = FakeBackend(elements=[], window_title=title, process_name="Notepad.exe")
        b.scene = lambda: Scene([WindowInfo(1, 11, title, "Notepad.exe", foreground=True)], [])
        b.window_op = lambda w, op: True
        rep, _ = run(b, "存到桌面的仓颉测试里，叫数学", 'go W1\npress ctrl+s\ndone "没存上。"\n')
        self.assertTrue([x for x in b.log if "ctrl+s" in x], rep.results)

    def test_done_as_soon_as_the_page_changes(self):
        b = self.browser()
        real = b.execute

        def execute(cmd, mode):
            if cmd.verb == "click":
                b.window_title = "评分细则 - 页问"
            return real(cmd, mode)
        b.execute = execute
        rep, planner = run(b, "点开第二个结果", 'click 500 500 "评分细则"\n', 'go W1\n')
        self.assertEqual((rep.done, len(planner.requests)), ("点开了。", 1))

    def test_going_in_circles_is_stopped(self):
        rep, _ = run(self.browser(), "找到评分表给我看", *['click 500 500 "评分表"\n', 'click 300 300 "返回"\n'] * 4)
        self.assertLessEqual(sum(r.status == "executed" and r.command.verb == "click" for r in rep.results), 4)

    def test_nothing_to_go_back_to(self):
        rep, _ = run(self.browser(), "返回上一页")
        self.assertIn("退不了", rep.done)

    def test_back_from_a_link_opened_in_a_new_tab(self):
        old = "雅思写作评分标准 - 搜索"
        b = self.browser(title="评分细则 - 页问")
        b.scene = lambda: Scene([WindowInfo(1, 11, "评分细则 - 页问", "Tabbit Browser.exe", foreground=True)],
                                [TabInfo(1, 11, old, 0, False, "W1"), TabInfo(2, 11, "评分细则", 1, True, "W1")])
        went = []
        b.switch_tab = lambda t: went.append(t.name) or True
        r = DesktopRunner(b, planner=FakePlanner([]), mode="drive", input_guard_ms=0, text_first="off", confirm=lambda *_: True)
        r._opener = old + " - 页问"
        self.assertIn("切回", r.run("返回上一页").done)
        self.assertEqual(went, [old])

    def test_waits_for_a_loading_page(self):
        with mock.patch("desktop.runner.time.sleep"):
            rep, planner = run(self.browser(), "看看评分有几项", 'done "页面还在加载，没看到。"\n', 'done "一共四项。"\n')
        self.assertEqual((rep.done, len(planner.requests)), ("一共四项。", 2))

    def test_new_targets_are_not_repeats(self):
        for a, b, same in (("打开D盘", "打开E盘", False), ("打开第一个", "打开第二个", False), ("把记事本最小化", "把记事本最大化", False),
                           ("打开谷歌浏览器", "打开谷歌浏览器啊", True), ("打开微信", "打开微信", True)):
            self.assertEqual(fast_chat._same_ask(a, b), same, (a, b))


class WindowWordTests(unittest.TestCase):
    """收放窗口的话：听懂就直接做；不是说窗口的绝不能碰。"""

    def test_understood(self):
        for said, want in (("把当前窗口最小化。", ("minimize", "")), ("将当前窗口最小化。当前窗口最小化。", ("minimize", "")),
                           ("最小化", ("minimize", "")), ("帮我把这个窗口最大化一下", ("maximize", "")), ("最大化窗口", ("maximize", "")),
                           ("把语雀最小化", ("minimize", "语雀")), ("关闭当前窗口", ("close", "")), ("把 Word 关掉吧。", ("close", "Word")),
                           ("关掉语雀", ("close", "语雀")), ("恢复窗口", ("restore", "")), ("把这个窗口关了", ("close", "")),
                           ("把这个窗口放到左边", ("left", "")), ("把计算器放到右边", ("right", "计算器")), ("把记事本移到屏幕左半边", ("left", "记事本")),
                           ("微信靠右", ("right", "微信")), ("把浏览器窗口挪到左侧去", ("left", "浏览器"))):
            self.assertEqual(window_words.parse(said), want, said)

    def test_left_alone(self):
        for said in ("不要把浏览器关掉", "别关掉", "关掉", "关闭这个标签页", "关掉这个网页", "把声音关掉", "把字幕关掉", "没关掉你。",
                     "把悬浮窗关掉", "关掉所有窗口", "你把浏览器关掉了吗", "可以把浏览器关掉吗？", "把微信和语雀关掉", "把窗口最小化，然后打开微信", "打开语雀",
                     "放到左边", "把记事本和计算器左右并排", "把这个文件移到左边"):
            self.assertIsNone(window_words.parse(said), said)

    def test_it_means_the_one_just_opened(self):
        """“把它关掉”：刚打开的、还在最前面的那个。打开了有一会儿就不猜，看着屏幕定。"""
        self.assertEqual(window_words.parse("把它关掉"), ("close", window_words.LAST))
        self.assertEqual(window_words.parse("把它放到右边"), ("right", window_words.LAST))
        b = DeskFake()
        rep, planner = run(b, "把它关掉")
        self.assertEqual(b.ops, [])
        self.assertNotEqual(rep.route, "window")

    def test_done_without_model(self):
        for said, op in (("把当前窗口最小化。", ("minimize", "作业.docx - Word")), ("把语雀关掉", ("close", "小记 · 语雀")),
                         ("把浏览器最大化", ("maximize", "提示词精修 - 页问")), ("把浏览器放到右边", ("right", "提示词精修 - 页问"))):
            b = DeskFake()
            rep, planner = run(b, said)
            self.assertEqual((b.ops, planner.requests, rep.route), ([op], [], "window"), said)

    def test_window_found_by_its_program(self):
        """语雀窗口的标题是文档名，不带“语雀”。"""
        b = DeskFake()
        plain = b.scene
        b.scene = lambda: Scene([WindowInfo(w.id, w.hwnd, "提示词提升" if w.process == "语雀.exe" else w.title, w.process, w.minimized, w.foreground)
                                 for w in plain().windows], plain().tabs)
        _, planner = run(b, "把语雀调出来")
        run(b, "把语雀最小化")
        self.assertEqual((b.ops, planner.requests), ([("go", "提示词提升"), ("minimize", "提示词提升")], []))

    def test_page_name_never_closes_the_browser(self):
        b = DeskFake()
        run(b, "把提示词精修关掉")
        self.assertEqual(b.ops, [])

    def test_close_that_did_not_happen_is_not_claimed(self):
        rep, _ = run(DeskFake(works=False), "把语雀关掉")
        self.assertIn("还没关上", fast_chat._report_text(rep, "好了。"))

    def test_close_asks_when_confirmation_is_on(self):
        b, asked = DeskFake(), []
        r = DesktopRunner(b, planner=FakePlanner(['done "?"\n']), mode="drive", input_guard_ms=0,
                          confirm=lambda cmd, why: asked.append(why) and False)
        r.run("把语雀关掉")
        self.assertEqual((len(asked), b.ops), (1, []))

    def test_restore_brings_back_what_was_just_hidden(self):
        b = DeskFake()
        r = DesktopRunner(b, planner=FakePlanner(['done "?"\n']), mode="drive", input_guard_ms=0)
        r.run("把语雀最小化")
        r.run("恢复窗口")
        self.assertEqual(b.ops, [("minimize", "小记 · 语雀"), ("go", "小记 · 语雀")])


if __name__ == "__main__":
    unittest.main()
