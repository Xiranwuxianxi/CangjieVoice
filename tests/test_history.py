"""对话记录离线测试：不用麦克风、扬声器、模型和外网。

  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
import argparse
import json
import os
import queue
import shutil
import socket
import subprocess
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

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import history  # noqa: E402
import server  # noqa: E402  只导入，不加载模型


def today():
    return history.day_of(time.time())


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="av-hist-"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class HistoryStoreTest(TempDirCase):
    def test_writes_jsonl_and_markdown(self):
        st = history.HistoryStore(self.dir)
        st.add("user", "今天有什么待办", agent="opencode", asr_ms=120)
        st.add("agent", "有三项：**写报告**、开会、回邮件。", agent="opencode")
        st.add("user", "等一下，先说第二项", agent="opencode", interrupted=True, asr_ms=95)
        self.assertIsNone(st.add("user", "   ", agent="opencode"), "空文本不记录")

        lines = (self.dir / f"{today()}.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        recs = [json.loads(x) for x in lines]
        self.assertEqual([r["role"] for r in recs], ["user", "agent", "user"])
        self.assertEqual(recs[0]["asr_ms"], 120)
        self.assertEqual(recs[1]["text"], "有三项：**写报告**、开会、回邮件。", "agent 记原文")
        self.assertTrue(recs[2]["interrupted"])
        for r in recs:
            self.assertEqual(r["session_id"], st.session_id)
            self.assertEqual(r["agent"], "opencode")
            for k in ("id", "ts", "date", "time"):
                self.assertIn(k, r)

        md = (self.dir / f"{today()}.md").read_text(encoding="utf-8")
        self.assertTrue(md.startswith(f"# CangjieVoice 对话记录 {today()}"))
        self.assertEqual(md.count(f"## 会话 {st.session_id}"), 1)
        self.assertIn("你**：今天有什么待办", md)
        self.assertIn("opencode**：有三项", md)
        self.assertIn("你** [打断]：等一下，先说第二项", md)
        self.assertEqual(st.file_path("md"), str(self.dir / f"{today()}.md"))

    def test_reload_on_restart(self):
        st = history.HistoryStore(self.dir)
        st.add("user", "第一句", agent="claude")
        st.add("agent", "第一句回答", agent="claude")
        st2 = history.HistoryStore(self.dir)
        self.assertEqual([it["text"] for it in st2.query()], ["第一句", "第一句回答"])
        self.assertEqual(st2.session_id, st.session_id, "刚写过记录，重启后接着原会话")
        it = st2.add("user", "重启后第三句", agent="claude")
        self.assertEqual(it["id"], 3, "编号接着往下")
        md = (self.dir / f"{today()}.md").read_text(encoding="utf-8")
        self.assertEqual(md.count("## 会话 "), 1, "同一会话不重复写标题")

    def test_reload_ring_buffer_and_bad_lines(self):
        st = history.HistoryStore(self.dir, max_items=5)
        for i in range(8):
            st.add("user", f"第{i}句", agent="a")
        with open(self.dir / f"{today()}.jsonl", "a", encoding="utf-8") as f:
            f.write("这不是 JSON\n\n")
        st2 = history.HistoryStore(self.dir, max_items=5)
        self.assertEqual([it["text"] for it in st2.query()], [f"第{i}句" for i in range(3, 8)])

    def test_filters(self):
        st = history.HistoryStore(self.dir)
        st.add("user", "问 claude", agent="claude")
        st.add("agent", "claude 答", agent="claude")
        s1 = st.session_id
        s2 = st.new_session()
        st.add("user", "问 opencode", agent="opencode")
        st.add("agent", "opencode 答", agent="opencode")
        st.add("agent", "opencode 补充", agent="opencode")
        self.assertNotEqual(s1, s2)
        self.assertEqual([it["text"] for it in st.query(agent="claude")], ["问 claude", "claude 答"])
        self.assertEqual(len(st.query(session=s1)), 2)
        self.assertEqual([it["text"] for it in st.query(session="current")], ["问 opencode", "opencode 答", "opencode 补充"])
        self.assertEqual([it["text"] for it in st.query(limit=2)], ["opencode 答", "opencode 补充"])
        self.assertEqual(st.query(limit=0), [])
        self.assertEqual([it["text"] for it in st.query(limit=1, agent="claude")], ["claude 答"])
        md = st.markdown()
        self.assertIn(f"## 会话 {s1}", md)
        self.assertIn(f"## 会话 {s2}", md)
        self.assertLess(md.index(s1), md.index(s2))
        filemd = (self.dir / f"{today()}.md").read_text(encoding="utf-8")
        self.assertIn(f"## 会话 {s2}", filemd, "新会话在文件里另起一节")

    def test_new_session_and_clear_memory_keep_files(self):
        events = []
        st = history.HistoryStore(self.dir, on_change=lambda kind, payload: events.append(kind))
        st.add("user", "一", agent="a")
        st.add("agent", "二", agent="a")
        old = st.session_id
        new = st.new_session()
        self.assertNotEqual(old, new)
        self.assertEqual(st.session_id, new)
        self.assertEqual(st.query(session="current"), [])
        self.assertEqual(st.clear_memory(), 2)
        self.assertEqual(st.query(), [])
        self.assertEqual(events, ["add", "add", "reset", "reset"])
        self.assertEqual(len((self.dir / f"{today()}.jsonl").read_text(encoding="utf-8").splitlines()), 2,
                         "清空只清内存，归档文件不动")
        st.add("user", "三", agent="a")
        self.assertEqual([it["text"] for it in st.query()], ["三"])

    def test_no_persist(self):
        st = history.HistoryStore(self.dir / "sub", persist=False)
        st.add("user", "不落盘", agent="a")
        self.assertEqual(len(st.query()), 1)
        self.assertFalse((self.dir / "sub").exists())
        self.assertIsNone(st.file_path("md"))

    def test_multiline_markdown(self):
        md = history.to_markdown([{"ts": 0, "time": "10:00:00", "role": "agent", "agent": "codex",
                                   "text": "第一行\n第二行", "session_id": "s1", "interrupted": False}])
        self.assertIn("**10:00:00 codex**：第一行\n  第二行", md)
        self.assertIn("暂无对话记录", history.to_markdown([]))

    def test_thread_safety(self):
        st = history.HistoryStore(self.dir)

        def worker(n):
            for i in range(25):
                st.add("user", f"{n}-{i}", agent=f"a{n}")

        ts = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(st.query()), 100)
        self.assertEqual(sorted(it["id"] for it in st.query()), list(range(1, 101)))
        lines = (self.dir / f"{today()}.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 100)
        for x in lines:
            json.loads(x)


def make_service(directory, no_history=False):
    """只初始化状态，不加载模型、不打开音频设备。"""
    a = argparse.Namespace(history_dir=str(directory), no_history=no_history, barge_in=False, no_aec=True,
                           out="test.wav", wav="", speed=1.0, threads=1, tts="auto")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    return svc


class _FakeVoice:
    sr = 16000

    def say(self, text, speed):
        return np.zeros(160, np.float32)


class _FakePlayer:
    def push(self, x):
        pass

    def busy(self, *a):
        return False

    def stop(self):
        pass


class ServerRecordingTest(TempDirCase):
    def test_say_records_raw_agent_text(self):
        svc = make_service(self.dir)
        svc.voice, svc.player = _FakeVoice(), _FakePlayer()
        r = svc.say("opencode", "看 `todo.md` 和 [文档](https://example.com)。")
        self.assertFalse(r["interrupted"])
        items = svc.history.query()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["role"], "agent")
        self.assertEqual(items[0]["agent"], "opencode")
        self.assertEqual(items[0]["text"], "看 `todo.md` 和 [文档](https://example.com)。")

    def test_got_speech_records_delivered_and_interrupt(self):
        svc = make_service(self.dir)
        svc.rec = None  # 识别器由下面的 mock 代替
        seg = np.zeros(16000, np.float32)
        with mock.patch.object(server.engine, "transcribe", return_value="附近有人在说话"):
            svc.got_speech(seg, 0.4)  # 没有 agent 在对话：不进入对话，不记录
        self.assertEqual(svc.history.query(), [])

        svc.listeners["opencode"] = 1
        with mock.patch.object(server.engine, "transcribe", return_value="帮我看看明天的天气"):
            svc.got_speech(seg, 0.4)
        it = svc.history.query()[-1]
        self.assertEqual((it["role"], it["agent"], it["text"], it["interrupted"]), ("user", "opencode", "帮我看看明天的天气", False))
        self.assertIsInstance(it["asr_ms"], int)
        del svc.listeners["opencode"]

        svc.speaking_agent = "claude"
        svc.say_text = "今天的待办一共有三项"
        svc.interrupt.set()
        with mock.patch.object(server.engine, "transcribe", return_value="停一下换个话题"):
            svc.got_speech(seg, 0.4)
        it = svc.history.query()[-1]
        self.assertEqual((it["agent"], it["text"], it["interrupted"]), ("claude", "停一下换个话题", True))
        self.assertEqual(svc.heard_during_say, "停一下换个话题")
        self.assertEqual(len((self.dir / f"{today()}.jsonl").read_text(encoding="utf-8").splitlines()), 2)


class HttpServerCase(TempDirCase):
    """在随机端口上跑真正的 HTTP handler（服务只初始化状态，不加载模型）。"""

    def setUp(self):
        super().setUp()
        self.svc = make_service(self.dir)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.svc))
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        h = self.svc.history
        h.add("user", "你好 claude", agent="claude", asr_ms=80)
        h.add("agent", "你好，我在。", agent="claude")
        h.add("user", "opencode 帮我跑测试", agent="opencode", asr_ms=90)
        h.add("agent", "好，测试全部通过。", agent="opencode")
        h.add("user", "等等", agent="opencode", interrupted=True, asr_ms=60)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def get(self, path):
        with urllib.request.urlopen(self.url + path, timeout=5) as r:
            return r.status, r.headers.get("Content-Type"), r.read().decode("utf-8")

    def post(self, path, body):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))


class ServerHttpTest(HttpServerCase):
    def test_get_history_json(self):
        code, ctype, body = self.get("/history")
        self.assertEqual(code, 200)
        self.assertIn("application/json", ctype)
        d = json.loads(body)
        self.assertEqual(d["count"], 5)
        self.assertEqual(d["session_id"], self.svc.history.session_id)
        self.assertEqual(d["file_md"], str(self.dir / f"{today()}.md"))
        self.assertTrue(d["persist"])

        d = json.loads(self.get("/history?limit=2&agent=opencode")[2])
        self.assertEqual([it["text"] for it in d["items"]], ["好，测试全部通过。", "等等"])
        self.assertTrue(d["items"][1]["interrupted"])
        d = json.loads(self.get("/history?agent=claude")[2])
        self.assertEqual(d["count"], 2)
        d = json.loads(self.get("/history?session=no-such-session")[2])
        self.assertEqual(d["count"], 0)

    def test_get_history_markdown(self):
        code, ctype, body = self.get("/history?format=md&agent=opencode")
        self.assertEqual(code, 200)
        self.assertIn("text/markdown", ctype)
        self.assertIn("# CangjieVoice 对话记录", body)
        self.assertIn(f"## 会话 {self.svc.history.session_id}", body)
        self.assertIn("你**：opencode 帮我跑测试", body)
        self.assertIn("opencode**：好，测试全部通过。", body)
        self.assertIn("[打断]：等等", body)
        self.assertNotIn("你好 claude", body)

    def test_get_history_bad_params(self):
        for q in ("limit=abc", "limit=-1", "format=xml"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self.get("/history?" + q)
            self.assertEqual(cm.exception.code, 400)

    def test_control_new_session(self):
        old = self.svc.history.session_id
        r = self.post("/control", {"action": "new_session"})
        self.assertTrue(r["ok"])
        self.assertNotEqual(r["session_id"], old)
        self.assertEqual(r["session_id"], self.svc.history.session_id)
        self.assertEqual(json.loads(self.get("/state")[2])["session_id"], r["session_id"])
        self.assertEqual(json.loads(self.get("/history?session=current")[2])["count"], 0)
        self.assertEqual(json.loads(self.get("/history")[2])["count"], 5, "旧会话仍在内存视图里")

    def test_control_clear_history(self):
        r = self.post("/control", {"action": "clear_history"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["cleared"], 5)
        self.assertEqual(json.loads(self.get("/history")[2])["count"], 0)
        lines = (self.dir / f"{today()}.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 5, "归档文件不删")

    def test_control_unknown_action_still_errors(self):
        self.assertIn("error", self.post("/control", {"action": "nope"}))

    def test_events_push_state_then_history(self):
        port = self.srv.server_address[1]
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            s.sendall(b"GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            buf = b""
            deadline = time.time() + 5
            while buf.count(b"data: ") < 2 or not buf.endswith(b"\n\n"):
                if time.time() > deadline:
                    self.fail("SSE 没有按时推送 state/history：" + buf.decode("utf-8", "replace"))
                buf += s.recv(65536)
            evs = [json.loads(line[6:]) for line in buf.decode("utf-8").splitlines() if line.startswith("data: ")]
            self.assertEqual(evs[0]["type"], "state")
            self.assertEqual(evs[1]["type"], "history")
            self.assertEqual(evs[1]["session_id"], self.svc.history.session_id)
            self.assertEqual(evs[1]["file_md"], str(self.dir / f"{today()}.md"))
            self.assertEqual(len(evs[1]["items"]), 5)

            self.svc.history.add("agent", "新的一句", agent="claude")  # 之后的记录实时推送
            buf = b""
            while b"history_item" not in buf:
                if time.time() > deadline:
                    self.fail("没有推送 history_item")
                buf += s.recv(65536)
            self.assertIn("新的一句", buf.decode("utf-8"))
        finally:
            s.close()


class McpRunner:
    """以子进程运行 av.py mcp，按 JSON-RPC id 收回应。"""

    def __init__(self, env):
        self.p = subprocess.Popen([sys.executable, str(ROOT / "av.py"), "mcp"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=str(ROOT))
        self.q = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            line = line.strip()
            if line:
                self.q.put(json.loads(line.decode("utf-8")))

    def request(self, mid, method, params=None):
        msg = {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                r = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if r.get("id") == mid:
                return r
        raise AssertionError(f"MCP 没有回应 {method}")

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.p.stdout.close()
        self.p.stderr.close()


def av_env(url, history_dir):
    env = dict(os.environ)
    env.update({"AV_URL": url, "AV_HISTORY_DIR": str(history_dir), "AV_NO_WINDOW": "1", "PYTHONIOENCODING": "utf-8"})
    return env


class AvMcpTest(HttpServerCase):
    def test_tools_list_and_voice_history_via_server(self):
        mcp = McpRunner(av_env(self.url, self.dir))
        try:
            init = mcp.request(1, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "opencode"}})
            self.assertIn("voice_history", init["result"]["instructions"])
            tools = mcp.request(2, "tools/list")["result"]["tools"]
            names = [t["name"] for t in tools]
            self.assertIn("voice_history", names)
            for n in ("voice_reply", "voice_say", "voice_listen", "voice_status"):
                self.assertIn(n, names)
            vh = next(t for t in tools if t["name"] == "voice_history")
            self.assertEqual(set(vh["inputSchema"]["properties"]), {"limit", "agent"})

            r = mcp.request(3, "tools/call", {"name": "voice_history", "arguments": {"limit": 2, "agent": "opencode"}})["result"]
            self.assertFalse(r["isError"])
            text = r["content"][0]["text"]
            self.assertIn("# CangjieVoice 对话记录 · 最近 2 条 · agent=opencode", text)
            self.assertIn("来源：语音服务", text)
            self.assertIn(f"完整记录文件：{self.dir / (today() + '.md')}", text)
            self.assertIn(f"## 会话 {self.svc.history.session_id}", text)
            self.assertIn("opencode**：好，测试全部通过。", text)
            self.assertIn("你** [打断]：等等", text)
            self.assertNotIn("帮我跑测试", text, "limit=2 只取最后两条")

            r = mcp.request(4, "tools/call", {"name": "voice_history", "arguments": {}})["result"]
            self.assertIn("最近 5 条", r["content"][0]["text"])
        finally:
            mcp.close()


class AvOfflineTest(TempDirCase):
    """语音服务没运行时，voice_history / av history 直接读当天文件，且不会去启动服务。"""

    def setUp(self):
        super().setUp()
        st = history.HistoryStore(self.dir)
        st.add("user", "离线也能看记录吗", agent="gemini")
        st.add("agent", "可以，直接读文件。", agent="gemini")
        st.add("agent", "别的 agent", agent="codex")
        self.env = av_env(f"http://127.0.0.1:{free_port()}", self.dir)

    def test_mcp_voice_history_offline(self):
        mcp = McpRunner(self.env)
        try:
            mcp.request(1, "initialize", {"clientInfo": {"name": "gemini-cli-mcp-client"}})
            r = mcp.request(2, "tools/call", {"name": "voice_history", "arguments": {"agent": "gemini"}})["result"]
            text = r["content"][0]["text"]
            self.assertFalse(r["isError"])
            self.assertIn("本地文件（语音服务未运行）", text)
            self.assertIn("最近 2 条", text)
            self.assertIn("你**：离线也能看记录吗", text)
            self.assertNotIn("别的 agent", text)
            self.assertIn(str(self.dir / f"{today()}.md"), text)
        finally:
            mcp.close()

    def test_cli_history(self):
        r = subprocess.run([sys.executable, str(ROOT / "av.py"), "history", "--limit", "1"], env=self.env,
                           cwd=str(ROOT), capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        text = r.stdout.decode("utf-8")
        self.assertIn("最近 1 条", text)
        self.assertIn("codex**：别的 agent", text)
        r = subprocess.run([sys.executable, str(ROOT / "av.py"), "history", "--agent", "gemini"], env=self.env,
                           cwd=str(ROOT), capture_output=True, timeout=30)
        text = r.stdout.decode("utf-8")
        self.assertIn("最近 2 条 · agent=gemini", text)
        self.assertNotIn("codex", text)


if __name__ == "__main__":
    unittest.main()
