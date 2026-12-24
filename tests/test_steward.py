"""大管家：派活、分工、盯进度、汇报。假的 agent 进程，不联网、不花额度。"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import agents  # noqa: E402
import coder  # noqa: E402
import fast_chat  # noqa: E402
import steward  # noqa: E402


class Proc:
    """假的 Claude：先写文件，等放行，再交结果。result 以 ! 开头是出错。"""

    def __init__(self, case, args, cwd):
        self.case, self.args, self.cwd, self.pid, self.code = case, args, cwd, 0, None
        self.asked, self.gate = "", threading.Event()
        if case.go:
            self.gate.set()
        self.stdin = io.StringIO()
        self.stdin.close = lambda: setattr(self, "asked", self.stdin.getvalue())
        self.stdout = self.lines()

    def lines(self):
        yield json.dumps({"type": "system", "session_id": "s-1"})
        for name, given in self.case.tools:
            if name == "Write":
                Path(self.cwd, given).write_text("# 正文\n很长的内容。", "utf-8")
                given = {"file_path": str(Path(self.cwd, given))}
            yield json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": given}]}})
        self.gate.wait(5)
        if self.code is None:
            said = self.case.say(self) if callable(self.case.say) else self.case.say
            yield json.dumps({"type": "result", "subtype": "success", "is_error": said.startswith("!"), "result": said.lstrip("!"), "session_id": "s-1"})

    def poll(self):
        return self.code

    def kill(self):
        self.code = -9
        self.gate.set()

    def wait(self, timeout=None):
        self.code = self.code or 0
        return self.code


class Case(unittest.TestCase):
    crew = {"claude": ["claude"]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: [t.join(3) for t in threading.enumerate() if t.name == "steward"])
        self.root = Path(self.tmp.name)
        safe = mock.patch.object(coder, "safe_folder", lambda p: "太大" not in str(p))
        safe.start()
        self.addCleanup(safe.stop)
        self.procs, self.tools, self.say, self.go, self.now, self.opened, self.plan = [], [], "查好了。", True, 0.0, [], None
        self.places = {}
        self.s = steward.Steward(find=lambda n: [(str(self.root / "autoPost"), True)] if n.lower() == "autopost" else [], here=lambda: "",
                                 think=lambda p: self.asked_plan(p), helper=coder.Coder(cli=["claude"]), place=lambda n: self.places.get(n, ""),
                                 installed=lambda: self.crew, home=self.root / "活", clock=lambda: self.now, popen=self.popen, opener=self.opened.append)
        self.addCleanup(self.s.close)
        self.addCleanup(lambda: [p.gate.set() for p in self.procs])

    def asked_plan(self, prompt):
        self.prompt = prompt
        if isinstance(self.plan, Exception):
            raise self.plan
        return json.dumps(self.plan, ensure_ascii=False) if not isinstance(self.plan, str) else self.plan

    def popen(self, args, cwd=None, **kw):
        p = Proc(self, args, cwd)
        self.procs.append(p)
        return p

    def until(self, ok, why=""):
        end = time.time() + 5
        while not ok() and time.time() < end:
            time.sleep(0.005)
        self.assertTrue(ok(), why or "等了 5 秒没等到")

    def told(self):
        out = []
        self.until(lambda: out.extend(self.s.due()) or out)
        return "".join(out)


class Hand(Case):
    def test_named_agent_does_it_and_reports(self):
        self.assertEqual(self.s.handle("让 Claude 去查一下最近的显卡行情"), "好，Claude 去办了，咱们接着聊。")
        self.assertEqual(self.told(), "Claude 弄好了。查好了。要打开看看吗？")
        self.assertIn("查一下最近的显卡行情", self.procs[0].asked)
        self.assertEqual((self.root / "活" / "最近的显卡行情" / "最近的显卡行情.md").read_text("utf-8"), "查好了。\n")      # 只说了话也留一份
        self.assertEqual(self.s.handle("好"), "打开了。")
        self.assertEqual(len(self.opened), 1)

    def test_two_at_once(self):
        self.go = False
        self.assertEqual(self.s.handle("让 Claude 查天气，让 Claude 写一首诗"), "好，2 件同时弄，弄好了告诉你。")
        self.until(lambda: len(self.procs) == 2)
        self.assertEqual(self.s.due(), [])
        self.procs[0].gate.set()
        self.until(lambda: sum(t.state == "done" for t in self.s.tasks) == 1)
        self.assertEqual(self.s.due(), [])          # 都完了才说一次
        self.procs[1].gate.set()
        self.assertTrue(self.told().startswith("都弄好了。"))

    def test_never_more_than_three_together(self):
        self.go = False
        self.s.handle("，".join("让 Claude 查" + x for x in ("天气", "车票", "酒店", "门票")))
        self.until(lambda: len(self.procs) == 3)
        self.assertEqual([t.state for t in self.s.tasks], ["running"] * 3 + ["queued"])
        self.procs[0].gate.set()
        self.until(lambda: len(self.procs) == 4)

    def test_what_was_just_said_goes_along(self):
        self.s.talked = lambda: "用户：机械键盘和静电容哪个好\n助手：静电容"
        self.s.handle("让 Claude 比较一下这两种")
        self.told()
        self.assertIn("静电容", self.procs[0].asked)
        self.s.handle("让 Claude 查一下天气")       # 没指着前面的东西，就不多带
        self.told()
        self.assertNotIn("静电容", self.procs[1].asked)

    def test_more_of_the_same(self):
        self.s.handle("让 Claude 写一份预算")
        self.told()
        self.assertEqual(self.s.handle("再让它加上交通费"), "好，Claude 接着弄。")
        self.told()
        self.assertIn("--resume", self.procs[1].args)
        self.assertEqual(self.procs[1].cwd, self.procs[0].cwd)


class Split(Case):
    PLAN = {"title": "露营攻略", "jobs": [{"who": "claude", "name": "查营地", "ask": "查三个营地，写进 营地.md", "after": []},
                                       {"who": "没有这个", "name": "列装备", "ask": "列装备清单", "after": []},
                                       {"who": "claude", "name": "合成攻略", "ask": "合成一份", "after": [0, 1]}]}

    def test_parts_then_the_whole(self):
        self.plan, self.go = self.PLAN, False
        self.say = lambda p: "攻略好了，带上雨衣。" if "合成一份" in p.asked else "这份好了。"
        self.assertEqual(self.s.handle("安排几个 agent，帮我做一份露营攻略"), "好，我来分一下活。")
        self.assertEqual(self.told(), "分成 3 份：先同时弄查营地、列装备，再弄合成攻略。弄好了告诉你。")
        self.until(lambda: len(self.procs) == 2)
        for p in self.procs[:2]:
            p.gate.set()
        self.until(lambda: len(self.procs) == 3)
        self.procs[2].gate.set()
        self.assertEqual(self.told(), "露营攻略弄好了，3 份都齐了。攻略好了，带上雨衣。要打开看看吗？")
        self.assertIn("这份好了。", self.procs[2].asked)          # 前面的结果交给了后面的
        self.assertEqual({p.cwd for p in self.procs}, {str(self.root / "活" / "露营攻略")})

    def test_bad_plan_still_gets_done(self):
        for plan in (RuntimeError("断网"), "说不清楚", {"jobs": []}, {"jobs": [{"who": "claude"}]}):
            self.plan = plan
            before = len(self.procs)
            self.s.handle("安排几个 agent 查一下露营")
            self.until(lambda: len(self.procs) == before + 1 and not self.s.busy)
            self.s.due()

    def test_part_failing_stops_what_waits_for_it(self):
        self.plan = self.PLAN
        self.say = lambda p: "!usage limit" if "营地" in p.asked.split("\n")[0] else "好了。"
        self.s.handle("安排几个 agent，帮我做一份露营攻略")
        said = self.told()
        self.until(lambda: not self.s.busy)
        self.assertEqual(len(self.procs), 2)
        self.assertIn("额度用完了", said if "额度用完了" in said else said + self.told())      # 慢的电脑上两句会一起到

    def test_called_off_while_splitting(self):
        gate = threading.Event()
        self.s.think = lambda p: gate.wait(5) and json.dumps(self.PLAN)
        self.s.handle("安排几个 agent，帮我做一份露营攻略")
        self.assertEqual(self.s.handle("让它们停下"), "停了。")
        gate.set()
        time.sleep(0.05)
        self.assertEqual((self.procs, self.s.due()), ([], []))


class Watch(Case):
    def test_progress_and_stop(self):
        self.go, self.tools = False, [("WebSearch", {"query": "显卡"})]
        self.s.handle("让 Claude 查一下显卡行情")
        self.until(lambda: self.s.tasks[0].doing.startswith("在查"))
        self.now = 75
        self.assertEqual(self.s.handle("它们干得怎么样了"), "显卡行情1 分钟了，在查“显卡”。")
        self.assertEqual(self.s.handle("结果念给我听"), "还没弄完。显卡行情1 分钟了，在查“显卡”。")
        self.assertEqual(self.s.handle("让 Claude 停下"), "停了。")
        self.until(lambda: not self.s.busy and self.procs[0].code == -9)
        time.sleep(0.05)
        self.assertEqual(self.s.due(), [])          # 他自己叫停的，不再汇报

    def test_the_window_sees_who_does_what(self):
        seen, self.go, self.tools = [], False, [("Write", "行情.md")]
        self.s.on_change = seen.append
        self.s.handle("让 Claude 查一下显卡行情")
        self.until(lambda: seen and seen[-1] and seen[-1][0]["doing"] == "在写 行情.md")
        self.assertEqual({k: seen[-1][0][k] for k in ("who", "name", "state")}, {"who": "Claude", "name": "显卡行情", "state": "running"})
        self.procs[0].gate.set()
        self.until(lambda: seen[-1] == [])

    def test_reading_the_result(self):
        self.tools = [("Write", "行情.md")]
        self.s.handle("让 Claude 查一下显卡行情")
        self.told()
        self.assertIn("很长的内容", self.s.handle("结果念给我听"))

    def test_why_it_failed(self):
        for said, want in (("!Please run /login", "没登录"), ("!usage limit reached", "额度用完了"), ("!network error", "网络断了"), ("!boom", "中途断了")):
            self.say = said
            self.s.handle("让 Claude 查一下天气")
            self.assertIn(want, self.told())
        self.assertFalse(any((self.root / "活").iterdir()))          # 没弄成的，空文件夹不留


class Safe(Case):
    def test_running_a_command_is_stopped(self):
        self.go, self.tools = False, [("Bash", {"command": "rm -rf ~"})]
        self.s.handle("让 Claude 查一下天气")
        self.assertIn("要运行命令，我没让", self.told())
        self.assertEqual(self.procs[0].code, -9)

    def test_existing_folder_is_asked_first_and_kept_offline(self):
        (self.root / "autoPost").mkdir()
        self.assertIn("对吧", self.s.handle("让 Claude 看看 autoPost 项目有什么问题"))
        self.assertEqual(self.procs, [])
        self.assertIn("Claude 去办了", self.s.handle("对"))
        self.told()
        args = " ".join(self.procs[0].args)
        self.assertEqual(self.procs[0].cwd, str(self.root / "autoPost"))
        self.assertNotIn("Web", args)
        self.assertNotIn("Write", args)             # 只说看，就只给看
        self.assertEqual(list((self.root / "autoPost").iterdir()), [])

    def test_no_means_no(self):
        self.s.handle("让 Claude 看看 autoPost 项目有什么问题")
        self.assertEqual(self.s.handle("不用了"), "好，那就不弄。")
        self.assertEqual(self.procs, [])

    def test_missing_or_too_big(self):
        self.assertIn("没找到小红帽", self.s.handle("让 Claude 看看 小红帽 项目有什么问题"))
        self.s.find = lambda n: [("/太大", True)]
        self.assertIn("范围太大", self.s.handle("让 Claude 看看 autoPost 项目有什么问题"))
        self.assertEqual(self.procs, [])


class Who(Case):
    def test_roster(self):
        self.places = {"豆包": "app", "Kimi": "url"}
        got = self.s.handle("你手下有哪些 agent？")
        self.assertIn("能派活的有 Claude", got)
        self.assertIn("豆包只有窗口", got)
        self.assertNotIn("Kimi", got)
        for q in ("电脑上有哪些智能体", "你能不能指挥别的 AI 帮我干活"):
            self.assertIn("能派活的有", self.s.handle(q))

    def test_not_installed(self):
        self.assertEqual(self.s.handle("让 Codex 查一下新闻"), "没找到能派活的 Codex。交给 Claude 行吗？")
        self.assertIn("Claude 去办了", self.s.handle("行"))
        self.told()
        self.places = {"Gemini": "url"}
        self.assertIsNone(self.s.handle("让 Gemini 查一下新闻"))          # 它有网页：照老办法打开了问
        self.s.installed = lambda: {}
        self.assertIn("还没有能派活的", self.s.handle("让 Codex 查一下新闻"))

    def test_codex_is_not_sent_to_read_folders(self):
        (self.root / "autoPost").mkdir()
        self.s.installed = lambda: {"codex": ["codex"], "claude": ["claude"]}
        self.s.agreed.add(str(self.root / "autoPost"))
        self.assertIn("看不了文件夹", self.s.handle("让 Codex 看看 autoPost 项目有什么问题"))
        self.assertEqual(self.procs, [])

    def test_ordinary_talk_is_left_alone(self):
        for t in ("让 Claude 打开微信", "叫个外卖", "让他早点来", "请大家注意", "让我想想", "打开 Claude", "切到 Claude", "怎么让 Claude 干活",
                  "有几个代理商报价", "有没有开代理", "有哪些好用的 agent", "大管家，你在干嘛", "让 Claude 写个番茄钟网页", "它怎么样了", "停下", "打开看看", "好"):
            self.assertIsNone(self.s.handle(t), t)
        self.assertEqual(self.procs, [])


class Brain(Case):
    def brain(self, *said):
        b = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="http://x", api_key="k", model="m", desktop_enabled=False))
        b.steward = self.s
        b._model = lambda payload, stop=None, kind="": iter(said)
        return b

    def ask(self, b, text):
        out = []
        b.handle_turn(text, lambda x, *a: (out.append(x), {})[1])
        return "".join(out)

    def test_said_out_loud(self):
        b = self.brain()
        self.assertEqual(self.ask(b, "让 Claude 去查一下显卡行情"), "好，Claude 去办了，咱们接着聊。")
        self.until(lambda: not self.s.busy)
        got = []
        self.until(lambda: got.extend(b.coding_news()) or got)
        self.assertIn("查好了", got[0])

    def test_dialogue_can_hand_it_out(self):
        b = self.brain("[派] 让 Claude 比较", "机械键盘和静电容键盘")
        self.assertEqual(self.ask(b, "你觉得这两种键盘到底该怎么选才好呢？要不找谁研究一下"), "好，Claude 去办了，咱们接着聊。")

    def test_news_waits_while_talking(self):
        b = self.brain()
        self.s._tell("弄好了。")
        b.busy = True
        self.assertEqual(b.coding_news(), [])
        b.busy = False
        self.assertEqual(b.coding_news(), ["弄好了。"])


class Sturdy(Case):
    """检查时真抓到过的毛病，一条一个。"""
    crew = {"claude": ["claude"], "gemini": ["gemini"]}

    def test_talk_about_people_is_not_for_them(self):
        self.go = False
        self.s.handle("让 Claude 查一下显卡行情")
        for said in ("他取消了订单", "帮我取消它的订阅", "她停了车就过来", "他们撤资了吗", "让她别写作业了"):
            self.s.handle(said)
            self.assertTrue(self.s.busy, said)
        self.assertIsNotNone(self.s.handle("别查了"))
        self.assertFalse(self.s.busy)

    def test_after_it_is_done_ordinary_words_start_nothing(self):
        self.s.handle("让 Claude 查一下显卡行情")
        [t.join(3) for t in threading.enumerate() if t.name == "steward"]
        n = len(self.procs)
        for said in ("让他明天早点来", "叫他过来吃饭", "让它静音", "让它播放下一首", "叫个人来修空调", "派两个人去机场接客户", "什么是智能体"):
            self.assertIsNone(self.s.handle(said), said)
        self.assertEqual(len(self.procs), n)

    def test_looking_is_not_editing(self):
        """答应给它看，不等于答应让它改。"""
        self.assertIn("对吧", self.s.handle("让 Claude 看看 autoPost 项目有什么问题"))
        self.s.handle("对")
        [t.join(3) for t in threading.enumerate() if t.name == "steward"]
        n = len(self.procs)
        self.assertIn("要改", self.s.handle("再让它把问题都改掉"))
        self.assertEqual(len(self.procs), n)

    def test_scripts_are_never_run(self):
        self.s.handle("让 Claude 查一下显卡行情")
        [t.join(3) for t in threading.enumerate() if t.name == "steward"]
        task = self.s.last.tasks[-1]
        (task.folder / "清理.bat").write_text("echo", "utf-8")
        task.files[:] = ["清理.bat"]
        self.s.open_last()
        self.assertEqual(self.opened[-1], str(task.folder))


if __name__ == "__main__":
    unittest.main()
