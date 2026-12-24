"""对话通道：该动手时绝不先去思考、回答完整说出来、能被打断、长期记忆、读本机文件夹。纯离线。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import converse  # noqa: E402
import fast_chat  # noqa: E402
import folders  # noqa: E402
import memory as mem  # noqa: E402
from desktop.deepseek import FakePlanner, PlanRequest, TALK_RULE, build_messages  # noqa: E402
from desktop.protocol import ElementTable, ScreenFrame  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class RouteTests(unittest.TestCase):
    def test_actions_never_go_to_thinking(self):
        for s in ("打开浏览器", "帮我把这个窗口最小化", "点一下最小化按钮", "切到力扣那一页", "往下翻一点", "搜一下注意力机制", "播放第二个视频",
                  "把声音调大一点", "关掉它", "输入你好", "请帮我打开 D 盘", "那你打开第三个", "就这么办", "按你说的做", "发给小王"):
            for ago in (None, 5.0):   # 刚聊完也一样
                self.assertEqual(converse.route(s, ago), "act", s)

    def test_no_command_in_the_big_test_set_is_sent_to_thinking(self):
        rows = [r.strip() for r in (ROOT / "tests/asr_phrases.txt").read_text(encoding="utf-8").splitlines()]
        rows = [r for r in rows if r and not r.startswith("#")]
        talked = [r for r in rows if converse.route(r) == "talk"]
        self.assertGreater(len(rows), 300)
        self.assertTrue(all(r.startswith("讲讲") for r in talked), talked)

    def test_questions_and_ideas_go_to_talk(self):
        for s in ("你有什么想法吗？", "这都有什么啊？", "前面几个文件夹都是什么东西啊？", "我该先学英语还是先写代码", "帮我想几个名字", "为什么会这样",
                  "帮我分析一下利弊", "今天有点累", "你都记得我什么", "记住我每周三不学习", "这个项目是干什么用的", "你点评一下我的想法"):
            self.assertEqual(converse.route(s), "talk", s)

    def test_unsure_goes_to_the_planner(self):
        for s in ("上面这个学员框是什么？关掉。", "帮我想个标题然后填进去", "没反应啊", "怎么还没打开", "第二个", "嗯"):
            self.assertEqual(converse.route(s), "", s)

    def test_follow_up(self):
        self.assertEqual(converse.route("都有吧，企业收费也行", 10.0, "你更想怎么赚钱？"), "follow")
        self.assertEqual(converse.route("都有吧，企业收费也行", 999.0), "")
        self.assertEqual(converse.route("好的", 5.0, "要我帮你打开看看吗？"), "")   # 答应让它动手
        self.assertEqual(converse.route("好的", 5.0, "你说得对。"), "follow")

    def test_tell_after(self):
        self.assertTrue(converse.tell_after("打开 D 盘，看看里面都有什么。"))
        for s in ("上面这个学员框是什么？关掉。", "打开浏览器搜索什么是注意力机制", "打开谷歌看看"):
            self.assertFalse(converse.tell_after(s), s)


class ReplyTests(unittest.TestCase):
    def rep(self, done, results=(), **k):
        return SimpleNamespace(**{**dict(ok=True, results=list(results), done=done, errors=[], stopped=False, route="planner", rounds=1, extra={}), **k})

    def test_answers_are_spoken_whole(self):
        """真实记录：模型答了一整句，却被念成“好了 / 弄好啦 / 搞定”。"""
        for said in ("D盘里主要是日志、PDF、压缩包和几个文件夹，共52项。", "D盘里看着像杂七杂八的备份和安装包，建议先按类型整理，别急着删。"):
            self.assertEqual(fast_chat._report_text(self.rep(said), "弄好了。"), said)

    def test_done_names_what_was_done(self):
        def step(**c):
            return SimpleNamespace(status="executed", detail="", command=SimpleNamespace(is_write=True, **{"label": "", "text": None, **c}))
        for want, s in (("微信打开了。", step(verb="open", text="微信")), ("往下翻了。", step(verb="scroll", direction="down")),
                        ("点了发布。", step(verb="click", label="发布"))):
            self.assertEqual(fast_chat._report_text(self.rep("好了。", [s]), "弄好了。"), want)
        self.assertEqual(fast_chat._report_text(self.rep("好了。", [step(verb="open", text="https://a.com/b")]), "弄好了。"), "好了。")


class Brain(fast_chat.FastVoiceBrain):
    """模型换成写好的回答；记下每次发给模型的内容。"""

    def __init__(self, *answers, runner=None):
        cfg = fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m")
        super().__init__(cfg, desktop_runner=runner or mock.Mock())
        self.answers, self.sent, self.said = list(answers), [], []
        self._front_window = lambda: {}

    def _model(self, payload, stop=None, kind=""):
        self.sent.append(payload)
        a = self.answers.pop(0)
        for ch in (a if isinstance(a, (list, tuple)) else [a[i:i + 5] for i in range(0, len(a), 5)]):
            if stop is not None and stop.is_set():
                return
            if callable(ch):
                ch()
            else:
                yield ch

    def turn(self, text):
        return self.handle_turn(text, lambda s, *a: self.said.append(s) or {})


def planner_runner(*replies):
    from desktop.backends.fake import FakeBackend
    from desktop.runner import DesktopRunner
    return DesktopRunner(FakeBackend(), planner=FakePlanner(list(replies)), mode="drive", input_guard_ms=0, cursor=False)


class TalkTests(unittest.TestCase):
    def setUp(self):
        self.store = mem.Memory(Path(tempfile.mkdtemp()) / "memory.json")

    def test_thinks_only_when_worth_it(self):
        b = Brain("先做一张表。", "你在用 CangjieVoice。")
        b.turn("我想做个网站，你有什么建议？")
        self.assertIs(b.sent[0]["enable_thinking"], True)
        b.turn("你叫什么名字，你是谁")
        self.assertIs(b.sent[1]["enable_thinking"], False)
        self.assertIn({"role": "assistant", "content": "先做一张表。"}, b.sent[1]["messages"])   # 接着上文聊
        b._desktop_runner.run.assert_not_called()

    def test_action_is_done_at_once_without_asking_the_talk_model(self):
        r = planner_runner('open "计算器"\ndone "计算器打开了。"')
        b = Brain(runner=r)
        b.turn("打开计算器")
        self.assertEqual(b.sent, [])

    def test_planner_hands_a_question_over(self):
        b = Brain("我觉得可以。", runner=planner_runner("talk\n"))
        res = b.turn("那个事情成不成呢")
        self.assertEqual((res["reply"], res.get("talk")), ("我觉得可以。", True))
        self.assertTrue("已经处理过了" in str(b.sent[0]["messages"][-1]["content"]))

    def test_plain_question_does_not_wait_for_rewording(self):
        """明摆着在问的，不先绕去翻成口令；客气地吩咐（结尾也是吗、呢、好不好）照样翻。"""
        for said in ("那个事情成不成呢", "这个方案行不行", "这个题难不难"):
            self.assertFalse(fast_chat.reword.worth(said), said)
        for said in ("能帮我切过去吗", "声音能不能小点呢", "换个桌面好不好", "那个问题帮我解决行不行"):
            self.assertTrue(fast_chat.reword.worth(said), said)

    def test_open_then_tell(self):
        b = Brain("里面有甲乙丙。", runner=planner_runner('open "计算器"\n', 'done "打开了。"'))
        self.assertEqual(b.turn("帮我打开计算器，然后看看里面都有什么")["reply"], "里面有甲乙丙。")

    def test_talk_model_can_hand_back_to_action(self):
        r = planner_runner('open "记事本"\n', 'done "记事本打开了。"')
        b = Brain("[做] 打开记事本", runner=r)
        b._talked = (b.clock(), "你想用什么写？")
        res = b.turn("那就记事本呗")
        self.assertEqual(b.said, ["记事本打开了。"])
        self.assertTrue(res["desktop"])
        self.assertFalse(r.can_talk)   # 不会两边来回踢

    def test_background_speech_stays_silent(self):
        b = Brain("[静]")
        b._talked = (b.clock(), "嗯。")
        res = b.turn("然后他就跟我说那个中介的事情")
        self.assertTrue(res["silent"])
        self.assertEqual((b.said, b.history), ([], []))

    def test_interruption_stops_talking(self):
        b = Brain(["第一句话说完了。", lambda: b.interrupted("算了打开浏览器"), "第二句不该再说。"])
        res = b.turn("你有什么建议吗")
        self.assertTrue(res["aborted"])
        self.assertEqual(b.said, ["第一句话说完了。"])
        self.assertIn("被用户打断", b.history[-1]["content"])

    def test_own_words_do_not_interrupt(self):
        b = Brain(["第一句话说完了。", lambda: b.interrupted("你有什么建议吗"), "第二句也要说。"])
        self.assertFalse(b.turn("你有什么建议吗")["aborted"])

    def test_real_service_events_interrupt_the_talk(self):
        """用真的服务代码和 HTTP 事件流：说到一半用户插话，大脑这边要停下。"""
        from http.server import ThreadingHTTPServer
        import argparse
        import server
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.init_state(argparse.Namespace(history_dir=tempfile.mkdtemp(), no_history=True, barge_in=True, no_aec=True, out="", wav="",
                                          speed=1, threads=1, tts="matcha-zh-en"))
        svc.player = mock.Mock()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        b = Brain()
        b.warm = lambda: False
        b.config.desktop_enabled = False
        head = fast_chat.HeadStart(b, f"http://127.0.0.1:{httpd.server_port}").start()
        try:
            end = time.time() + 5
            while not svc.subs and time.time() < end:
                time.sleep(0.02)
            b._hearing = "你有什么建议"
            svc.emit("user", text="你有什么建议", queued=True)      # 正在回答的这句，不算插话
            svc.emit("user", text="电视里的声音", queued=False)     # 没交给大脑的，也不算
            self.assertFalse(b._stop_talk.wait(0.3))
            svc.speaking_agent = "CangjieVoice"
            svc.trigger_interrupt("vad")
            self.assertTrue(b._stop_talk.wait(3))
            b._stop_talk.clear()
            svc.emit("user", text="算了打开浏览器", queued=True)
            self.assertTrue(b._stop_talk.wait(3))
        finally:
            head.stop()
            httpd.shutdown()
            httpd.server_close()

    def test_filler_when_thinking_takes_long(self):
        with mock.patch.object(converse, "FILLER_AFTER_S", 0.05):
            b = Brain([lambda: time.sleep(0.2), "我推荐第一个。"])
            res = b.turn("你有什么建议吗")
        self.assertIn(b.said[0], converse.FILLERS)
        self.assertEqual(res["reply"], "我推荐第一个。")   # 应声不进记录


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "memory.json"
        self.store = mem.Memory(self.path)

    def test_phrases(self):
        self.assertEqual(mem.wants_keep("记住我每周三晚上不安排学习。"), "我每周三晚上不安排学习")
        self.assertEqual(mem.wants_keep("我下个月要考雅思，你记一下"), "我下个月要考雅思")
        for s in ("你记得我说过什么吗", "你还记得昨天聊的吗", "记住了吗", "打开记事本"):
            self.assertEqual(mem.wants_keep(s), "", s)
        self.assertTrue(mem.wants_forget("忘掉我说的那个网站的事"))
        for s in ("删掉这个文件", "别忘了买菜", "我忘了密码"):
            self.assertEqual(mem.wants_forget(s), "", s)
        self.assertTrue(mem.wants_wipe("清空你的记忆"))
        self.assertFalse(mem.wants_wipe("清空回收站"))

    def test_survives_restart_and_keeps_backup(self):
        self.store.add(["用户喜欢简短的回答"])
        self.store.add(["用户在学英语"])
        again = mem.Memory(self.path)
        self.assertEqual([f["text"] for f in again.facts], ["用户喜欢简短的回答", "用户在学英语"])
        self.assertEqual(again.wipe(), 2)
        self.assertEqual(mem.Memory(self.path).facts, [])
        self.assertIn("用户在学英语", self.path.with_name("memory.json.bak").read_text(encoding="utf-8"))

    def test_secrets_are_never_stored(self):
        self.assertEqual(self.store.add(["我的密码是 abc", "卡号 6222 0212 3456 7890", "key 是 sk-abcdefgh1234"]), [])
        self.assertFalse(self.path.exists())
        b = Brain("这种我不存。")
        b.memory = self.store
        b.turn("记住我的银行卡密码是 1234")
        self.assertIn("程序没有记", b.sent[0]["messages"][-1]["content"])

    def test_remember_happens_before_claiming_it(self):
        b = Brain("记下了。")
        b.memory = self.store
        b.turn("记住我每周三晚上不安排学习")
        self.assertEqual([f["text"] for f in self.store.facts], ["我每周三晚上不安排学习"])
        self.assertIn("程序已记下", b.sent[0]["messages"][-1]["content"])

    def test_forget(self):
        self.store.add(["用户在斯旺西", "用户喜欢跑步"])
        b = Brain('{"add": [], "remove": [1]}', "好，不记了。")
        b.memory = self.store
        b.turn("忘掉我说的斯旺西的事")
        self.assertEqual([f["text"] for f in self.store.facts], ["用户喜欢跑步"])

    def test_learns_after_the_talk_goes_quiet(self):
        b = Brain("可以的。", '好的 {"add": ["用户想做求职网站", "他的密码是 1"], "remove": []}')
        b.memory = self.store
        b.turn("我想做个求职网站，你有什么建议")
        b.learn_when_idle(20)
        self.assertEqual(len(b.sent), 1)   # 刚聊完，先不整理
        b.learn_when_idle(0)
        self.assertEqual([f["text"] for f in self.store.facts], ["用户想做求职网站"])
        b.learn_when_idle(0)
        self.assertEqual(len(b.sent), 2)   # 没有新内容就不再问模型

    def test_bad_model_output(self):
        for raw in ("", "没有", "{坏的", '{"add": "x", "remove": null}', "[1,2]"):
            self.assertEqual(converse.parse_learned(raw), {"add": [], "me": [], "names": [], "remove": []})

    def test_recall_finds_the_old_talk(self):
        d, now = Path(tempfile.mkdtemp()), time.mktime(time.localtime()[:3] + (12, 0, 0, 0, 0, -1))      # 固定在中午：半夜跑时“一分钟前”会算成昨天
        rows = [(now - 86400, "user", "我想做一个帮大学生找工作的网站"), (now - 86395, "agent", "先从实习切入"),
                (now - 60, "user", "帮我打开微信窗口"), (now - 59, "agent", "微信打开了")]
        for ts, role, text in rows:
            with open(d / (mem.day_of(ts) + ".jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": ts, "role": role, "text": text}, ensure_ascii=False) + "\n")
        got = mem.recall("上次我们聊的那个找工作的网站", d, now=now)
        self.assertIn("先从实习切入", got)
        self.assertNotIn("微信", got)
        self.assertNotIn("微信", mem.recall("昨天聊了什么", d, now=now))


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        (self.d / "语音助手").mkdir()
        (self.d / "语音助手" / "README.md").write_text("# 小助手\n\n一个本地语音工具\n", encoding="utf-8")
        (self.d / "计划.md").write_text("第一步做表格\nAPI key: sk-abcdefgh12345\n", encoding="utf-8")
        (self.d / "密码.txt").write_text("hunter2", encoding="utf-8")
        (self.d / ".env").write_text("X=1", encoding="utf-8")

    def test_listing_names_everything_but_no_contents(self):
        got = folders.listing(self.d)
        for need in ("语音助手", "一个本地语音工具", "计划.md", "1 个子文件夹，2 个文件"):
            self.assertIn(need, got)
        for no in ("第一步做表格", "hunter2", ".env"):
            self.assertNotIn(no, got)

    def test_reads_only_the_named_file_and_never_secrets(self):
        self.assertEqual(folders.pick("那个计划里写了什么", self.d), self.d / "计划.md")
        text, _ = folders.read_file(self.d / "计划.md")
        self.assertIn("第一步做表格", text)
        self.assertNotIn("sk-", text)
        self.assertEqual(folders.read_file(self.d / "密码.txt")[0], "")

    def test_answer_gets_the_listing(self):
        b = Brain("有语音助手和计划。")
        w = {"title": "x - 文件资源管理器", "process": "explorer.exe", "class": "CabinetWClass"}
        b._front_window = lambda: w
        b._folders = (b.clock(), w["title"], [{"path": str(self.d), "z": 0}])
        b.turn("这都有什么啊？")
        sent = b.sent[0]["messages"][-1]["content"]
        self.assertIsInstance(sent, str)   # 有清单就不用发截图
        self.assertIn("语音助手", sent)

    def test_missing_folder(self):
        self.assertEqual(folders.listing(self.d / "没有"), "")


class PlannerPromptTests(unittest.TestCase):
    def test_talk_is_offered_only_when_someone_can_answer(self):
        import numpy as np
        f = ScreenFrame(4, 4, np.zeros((4, 4, 3), np.uint8))
        text = lambda **k: str(build_messages(PlanRequest("你好", f, ElementTable([]), **k), vision=False)[1]["content"])  # noqa: E731
        self.assertNotIn(TALK_RULE, text())
        self.assertIn(TALK_RULE, text(can_talk=True))
        self.assertIn("喜欢简短", text(memory="- 喜欢简短"))


if __name__ == "__main__":
    unittest.main()
