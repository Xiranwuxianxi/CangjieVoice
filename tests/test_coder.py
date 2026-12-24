"""边聊边写代码：假的 Claude Code 进程，不联网、不花额度。"""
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

import coder  # noqa: E402
import fast_chat  # noqa: E402

SAFE = coder.safe_folder


class FakeProc:
    def __init__(self, args, cwd, result, files, gate):
        self.args, self.cwd, self.pid, self.code = args, cwd, 0, None
        self.stdin = io.StringIO()
        self.stdin.close = lambda: None
        self.gate, self.result, self.files = gate, result, files
        self.stdout = self._lines()

    def _lines(self):
        yield json.dumps({"type": "system", "session_id": "s-1"})
        for f in self.files:
            Path(self.cwd, f).write_text("x", "utf-8")
            yield json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": str(Path(self.cwd, f))}}]}})
        self.gate.wait(5)
        if self.code is None:
            ok = not self.result.startswith("!")
            yield json.dumps({"type": "result", "subtype": "success" if ok else "error", "is_error": not ok, "result": self.result.lstrip("!"), "session_id": "s-1"})

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.code = self.code or 0
        return self.code


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: [t.join(3) for t in threading.enumerate() if t.name == "coder"])      # 后台还在写就删目录会撞车
        self.root = Path(self.tmp.name)
        self.project = self.root / "Opc" / "autoPost"
        self.project.mkdir(parents=True)
        safe = mock.patch.object(coder, "safe_folder", lambda p: True)      # 临时目录在 AppData 里，本来是不让碰的
        safe.start()
        self.addCleanup(safe.stop)
        self.gate, self.procs, self.opened = threading.Event(), [], []
        self.result, self.files = "倒计时和暂停都有了。", ["index.html"]

        def popen(args, cwd, **kw):
            self.procs.append(FakeProc(args, cwd, self.result, self.files, self.gate))
            self.env = kw["env"]
            return self.procs[-1]
        self.c = coder.Coder(find=lambda n: [(str(self.project), True)] if n.lower() in ("autopost", "自动发布") else [], cli=["claude"],
                             home=self.root / "out", popen=popen, opener=self.opened.append)
        kill = coder.Coder._kill

        def fake_kill(p):
            p.code = 1
            self.gate.set()
        coder.Coder._kill = staticmethod(fake_kill)
        self.addCleanup(setattr, coder.Coder, "_kill", staticmethod(kill))
        self.addCleanup(self.gate.set)

    def until(self, ok):
        t = time.time() + 5
        while not ok():
            self.assertLess(time.time(), t, "等太久")
            time.sleep(0.005)

    def finish(self):
        self.gate.set()
        self.until(lambda: self.c.now is None)
        self.gate.clear()
        return self.c.due()


class CoderTests(Case):
    def test_new_thing_runs_in_background(self):
        self.assertIn("接着聊", self.c.handle("帮我写个番茄钟网页"))
        self.until(lambda: self.c.now.files)
        self.assertIn("番茄钟网页还在弄", self.c.handle("写得怎么样了"))
        self.assertIsNone(self.c.handle("今天天气怎么样"))        # 别的话照样聊
        self.assertIsNone(self.c.handle("打开微信"))
        self.assertEqual(self.finish(), ["番茄钟网页写好了。倒计时和暂停都有了。要打开看看吗？"])
        self.assertEqual(self.c.handle("好啊"), "番茄钟网页打开了。")
        self.assertTrue(self.opened[0].endswith("index.html"))
        self.assertEqual(self.procs[0].stdin.getvalue(), "帮我写个番茄钟网页")

    def test_only_safe_tools(self):
        self.c.handle("写一个计算器")
        self.until(lambda: self.procs)
        a = self.procs[0].args
        self.assertEqual(a[a.index("--tools") + 1], "Read,Glob,Grep,Edit,Write")
        for need in ("--restricted", "--strict-mcp-config"):
            self.assertIn(need, a)
        self.assertNotIn("bypassPermissions", a)
        self.assertNotIn("--dangerously-skip-permissions", a)

    def test_existing_project_asks_once(self):
        ask = "在autoPost项目里加个失败重试的功能"
        self.assertEqual(self.c.handle(ask), "要改的是 Opc 里的 autoPost，对吧？")
        self.assertFalse(self.procs)
        self.assertIn("在后台改", self.c.handle("对"))
        self.until(lambda: self.procs)
        self.assertEqual(Path(self.procs[0].cwd), self.project)
        self.finish()
        self.assertIn("在后台改", self.c.handle("把autoPost项目的代码优化一下"))   # 点过头的不再问

    def test_reply_does_not_depend_on_how_fast_it_starts(self):
        start = self.c._start

        def slow(job):
            start(job)
            self.until(lambda: job.session)      # 会话号在回话之前就到了
        self.c._start = slow
        self.assertIn("在后台写", self.c.handle("帮我写个番茄钟网页"))

    def test_refusal_and_which_project(self):
        self.assertIn("哪个项目", self.c.handle("帮我改一下代码里的bug"))
        self.assertIn("Opc 里的 autoPost", self.c.handle("autoPost"))
        self.assertEqual(self.c.handle("不是"), "好，那就不弄。")
        self.assertFalse(self.procs)

    def test_follow_up_resumes_same_folder(self):
        self.c.handle("帮我写个番茄钟网页")
        self.until(lambda: self.c.now.files)
        self.assertIn("接着弄", self.c.handle("再加个暂停按钮"))      # 还在写：排队
        self.gate.set()
        self.until(lambda: len(self.procs) == 2 and self.c.now is None)
        self.assertEqual(self.procs[0].cwd, self.procs[1].cwd)
        self.assertEqual(self.procs[1].args[-2:], ["--resume", "s-1"])

    def test_stop(self):
        self.c.handle("帮我写个番茄钟网页")
        self.until(lambda: self.c.now.files)
        self.assertEqual(self.c.handle("别写了"), "停了。已经写的那部分还在。")
        self.until(lambda: self.c.now is None)
        self.assertEqual(self.c.due(), [])

    def test_failure_is_told_honestly(self):
        self.result, self.files = "!You've hit your usage limit", []
        self.c.handle("帮我写个番茄钟网页")
        self.assertEqual(self.finish(), ["番茄钟网页没写成，Claude Code 的额度用完了，晚点再试。"])
        self.assertFalse((self.root / "out" / "番茄钟网页").exists())

    def test_not_installed(self):
        self.c._cli = []
        self.assertIn("没装 Claude Code", self.c.handle("帮我写个番茄钟网页"))

    def test_other_sentences_are_left_alone(self):
        for s in ("你会写代码吗", "这个程序怎么写", "打开网页", "把网页放大", "写一段话发给药灵", "我写了个程序", "做什么工具好", "关掉这个程序",
                  "给这个网页加个书签", "在记事本里写一段代码", "这个软件是干什么的", "我在做一个网页", "播放小游戏视频", "下载一个软件", "帮我想想这个工具怎么做",
                  "改代码的话，你不用改", "打开看看", "好", "暂停", "停", "别说了", "进度条拖到一半", "写得怎么样了"):
            self.assertIsNone(self.c.handle(s), s)
        self.assertFalse(self.procs)

    def test_ways_to_ask(self):
        for s in ("帮我写个贪吃蛇小游戏", "写一个批量改文件名的脚本", "我想让你做一个记账的小工具", "你帮我做个网站介绍我的团队", "边聊边帮我写个计算器吧", "能不能给我写一个爬虫"):
            c = coder.Coder(cli=["x"], home=self.root / "q")
            c._start = lambda job, c=c: setattr(c, "last", job)
            self.assertIn("接着聊", c.handle(s) or "", s)

    @unittest.skipUnless(os.name == "nt", "盘符只有 Windows 有")
    def test_real_sentences_about_the_binary_tree(self):
        # 用户原话，当时没做成
        shown = []
        for s, editor in (("来 E 盘新建一个文件夹， 写一下那个二叉树的算法， z 加加的。", False),
                          ("不是跟你说用那个 VS Code 写个二叉树算法嘛， 刚才你不是新建一个文件夹嘛， 为什么还没弄好？", True),
                          ("用 VS Code 写个二叉树算法", True)):
            c = coder.Coder(cli=["x"], home=self.root / "q")
            jobs = []
            c._start = jobs.append
            with mock.patch.object(coder.Path, "exists", lambda p: p == p.parent):
                reply = c.handle(s)
            self.assertIn("接着聊", reply or "", s)
            self.assertEqual((jobs[0].name, jobs[0].editor), ("二叉树算法", editor), s)
            if "E 盘" in s:
                self.assertEqual(str(jobs[0].folder), "E:\\二叉树算法")
                self.assertIn("C++", jobs[0].ask)
            c._editor = lambda f: shown.append(f) or True
            c.now = jobs[0]
            self.assertIn("正在写", c.handle("用 VS Code 写。"))
        self.assertEqual(len(shown), 3)

    def test_whole_disk_is_refused(self):
        for p in (Path(self.root.anchor), Path.home(), coder.desktop_dir()):
            self.assertFalse(SAFE(p), p)
        self.assertTrue(SAFE(Path(__file__).resolve().parents[1]))

    def test_spoken_result_has_no_markup(self):
        self.assertEqual(coder.spoken("做好了，**双击**就能用。\n```js\nx\n```\n- 有 `暂停` 按钮"), "做好了，双击就能用。有 暂停 按钮。")

    def test_nested_session_variables_are_dropped(self):
        env = coder.clean_env({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "x", "ANTHROPIC_BASE_URL": "y", "PATH": "p", "CLAUDE_CONFIG_DIR": "d"})
        self.assertEqual(env, {"PATH": "p", "CLAUDE_CONFIG_DIR": "d"})


class BrainTests(Case):
    def brain(self):
        b = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(api_key="k", base_url="http://127.0.0.1:9/v1", model="m", desktop_enabled=False))
        b.coder = self.c
        self.addCleanup(b.close)
        return b

    def test_turn_returns_at_once_and_news_waits_while_busy(self):
        b, said = self.brain(), []
        res = b.handle_turn("帮我写个番茄钟网页", say_fn=lambda t, w, r: said.append(t))
        self.assertIn("接着聊", res["reply"])
        self.gate.set()
        self.until(lambda: self.c.now is None)
        b.busy = True
        self.assertEqual(b.coding_news(), [])
        b.busy = False
        self.assertIn("写好了", b.coding_news()[0])
        self.assertIn("写好了", b.history[-1]["content"])

    def test_chat_can_hand_over(self):
        b = self.brain()
        b._model = lambda payload, stop=None, kind="": iter(["[写] 做一个", "能记账的网页"])
        res = b._talk("那就按刚才说的弄吧", lambda t, w, r: None, None, 0.0)
        self.assertIn("接着聊", res["reply"])
        self.until(lambda: self.procs and self.procs[0].stdin.getvalue())
        self.assertEqual(self.procs[0].stdin.getvalue(), "做一个能记账的网页")


if __name__ == "__main__":
    unittest.main()
