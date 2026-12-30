"""收得住：活停了线也停，喊停马上断，没额度说得准，密码不留底，删了的找得回来。都是假屏幕、本机的假服务。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import coder  # noqa: E402
import fast_chat  # noqa: E402
import filejobs  # noqa: E402
import quota  # noqa: E402
import settings_store  # noqa: E402
import steward  # noqa: E402
import test_popups as pop  # noqa: E402
from desktop import hush, longjob, popups  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, FakePlanner, KeepAliveTransport, PlannerError, PlanTiming, _PooledResponse  # noqa: E402


def watchers():
    return [t for t in threading.enumerate() if t.name == "fresher"]


def gone(most=3.0):
    end = time.monotonic() + most
    while watchers() and time.monotonic() < end:
        time.sleep(0.02)
    return not watchers()


class Watcher(unittest.TestCase):
    """盯弹窗的那条线：那件事收场了，它也得停。"""

    def job(self, stream):
        w = pop.World()
        screen = pop.FakeBackend(pop.W, pop.H, elements=[])
        screen._pixels, screen.grab = w.pixels(), w.pixels
        real, look = screen.execute, screen.capture

        def capture():
            screen._pixels = w.pixels()
            return look()

        def execute(cmd, mode):
            if cmd.verb == "click":
                w.press(cmd.x, cmd.y)
            return real(cmd, mode)

        screen.capture, screen.execute = capture, execute
        plan = FakePlanner(["wait 1\n"] * 20)
        plan.stream = stream
        run = pop.DesktopRunner(screen, planner=plan, mode="drive", input_guard_ms=0, max_rounds=3, text_first="off", confirm=lambda *_: True)
        run.aimer.reader, run.keeps_watching, run.hang_up, run.asides = w, True, lambda: None, []
        self.addCleanup(run.cancel.set)
        return w, run

    def test_it_ends_when_the_model_call_blows_up(self):
        def boom(_):
            time.sleep(0.4)
            "“sk”".encode("latin-1")      # 密钥里混进了中文引号

        w, run = self.job(boom)
        with mock.patch.object(longjob, "WATCH_MOST_S", 1.0), mock.patch.object(longjob, "WATCH_S", 0.3):
            with self.assertRaises(UnicodeEncodeError):
                run.run(pop.SAY)
            self.assertTrue(gone(), "活没了，线还在")
            slow = FakePlanner(["wait 1\n"])

            def think(req):
                time.sleep(1.0)
                return slow.stream(req)

            run.planner.stream = think
            threading.Timer(0.4, w.add, ("赵一",)).start()
            run.run("帮我盯着下载进度，下完了告诉我")
        self.assertEqual(w.clicks, [], "上一件事的规矩点了这一件事里的弹窗")

    def test_it_ends_when_told_to_stop_or_the_job_changed(self):
        w, run = self.job(None)
        for end in ("喊停", "换了一件"):
            ctx = NS(sentry=NS(ready=True, look=lambda px: ""), finished=False, rep=NS(stopped=False))
            run._at_work = ctx
            t = threading.Thread(target=run._fresher, args=(w.pixels(), threading.Event(), threading.Event(), ctx, False), name="fresher", daemon=True)
            t.start()
            time.sleep(0.3)
            self.assertTrue(t.is_alive())
            if end == "喊停":
                run.cancel.set()
            else:
                run.cancel.clear()
                run._at_work = object()
            t.join(2)
            self.assertFalse(t.is_alive(), end)
            run.cancel.clear()

    def test_it_looks_again_right_before_pressing(self):
        """等手空出来的这一会儿他喊了停：不点了。"""
        from desktop.runner import _Ctx
        off, ctx = threading.Event(), NS(hands=threading.RLock())
        ctx.hands.acquire()
        got = []
        t = threading.Thread(target=lambda: got.append(_Ctx.by_rule(ctx, popups.Card("允许", (5, 5), "王芳申请加入会议", (), (0, 0), (0, 0, 9, 9)), (0.0, None), off.is_set)), daemon=True)
        t.start()
        off.set()
        ctx.hands.release()
        t.join(2)
        self.assertEqual(got, [False])


class Hush(BaseHTTPRequestHandler):
    """还没开口的三种样子：不回头；回了头只发“: keep-alive”；一直在想。/talk 是已经开口了。"""
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        how, line = self.path.split("/")[1], lambda **d: b"data: " + json.dumps({"choices": [{"delta": d}]}).encode() + b"\n\n"
        try:
            if how == "head":
                time.sleep(3)
            self.send_response(200)
            if how == "close":
                self.send_header("Connection", "close")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for _ in range(6 if how != "talk" else 3):
                self.chunk({"queue": b": keep-alive\n\n", "talk": line(content="一")}.get(how, line(reasoning_content="x", content="")))
                time.sleep(0.5)
            self.chunk(line(content="完") + b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass

    def chunk(self, b):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(b), b))
        self.wfile.flush()

    def log_message(self, *_):
        pass


class Quiet(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *_):
        pass


class Stopping(unittest.TestCase):
    def setUp(self):
        self.srv = Quiet(("127.0.0.1", 0), Hush)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        p = mock.patch.object(KeepAliveTransport, "proxied", staticmethod(lambda _: False))
        p.start()
        self.addCleanup(p.stop)

    def ask(self, how, after=0.6):
        p = DeepSeekFlashPlanner(DeepSeekConfig(api_key="test-only", base_url=f"http://127.0.0.1:{self.srv.server_port}/{how}"))
        self.addCleanup(p.transport.close)
        cut = []
        threading.Timer(after, lambda: (cut.append(time.monotonic()), p.transport.abort())).start()
        try:
            got = "".join(t for _, t in p._run({"model": "m", "stream": True, "messages": []}, PlanTiming(model="m", kind="screen")))
        except PlannerError:
            got = None
        return got, time.monotonic() - cut[0], p.transport

    def test_stop_cuts_a_model_that_has_not_spoken(self):
        for how in ("head", "queue", "think", "close"):
            got, took, pool = self.ask(how)
            self.assertIsNone(got, how)
            self.assertLess(took, 0.4, how)
            self.assertEqual((len(pool._open), sum(map(len, pool._idle.values()))), (0, 0), how)      # 掐断的不能放回去再用

    def test_one_that_is_speaking_is_left_to_its_reader(self):
        got, _, pool = self.ask("talk")
        self.assertEqual(got, "一一一完")
        self.assertEqual(len(pool._open), 0)

    def test_however_the_system_puts_it_a_cut_is_a_cut(self):
        """Windows 上读的那头抛的是“这不是套接字”。"""
        class Broken:
            fp, will_close = None, False

            def __iter__(self):
                yield b": keep-alive\n"
                raise OSError(10038, "not a socket")

        for dropped, want in ((True, ConnectionAbortedError), (False, OSError)):
            r = _PooledResponse(KeepAliveTransport(), ("http", "x", 80), NS(sock=None), Broken())
            r.dropped = dropped
            with self.assertRaises(OSError) as e:
                list(r)
            self.assertIs(type(e.exception), want)

    def test_stopping_a_chat_is_not_a_network_error(self):
        b = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url=f"http://127.0.0.1:{self.srv.server_port}/think", api_key="test-only", model="m"))
        self.addCleanup(b.close)
        stop = threading.Event()
        threading.Timer(0.6, lambda: (stop.set(), b.transport.abort())).start()
        t = time.monotonic()
        self.assertEqual("".join(b._model({"model": "m", "stream": True, "messages": []}, stop)), "")
        self.assertLess(time.monotonic() - t, 1.5)


PER_MINUTE = json.dumps({"error": {"code": 429, "message": "You exceeded your current quota, please check your plan and billing details. " + "For more information, head to the docs. " * 60
                         + "Quota exceeded for metric: generate_content_free_tier_requests, limit: 15", "status": "RESOURCE_EXHAUSTED",
                         "details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]}]}})
GROQ = "Rate limit reached for model `m` in organization `o` on tokens per day (TPD): Limit 100000, Used 99990, Requested 900. Please try again in 1h2m3.5s."
ROUTER = "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day"


def refused(code, body):
    return urllib.error.HTTPError("https://x.test/v1", code, "no", {}, io.BytesIO(body.encode("utf-8")))


class Lacking(unittest.TestCase):
    def setUp(self):
        quota.clear()
        self.addCleanup(quota.clear)

    def test_the_whole_text_decides_not_the_first_lines(self):
        said = settings_store.describe_error(refused(429, PER_MINUTE))
        self.assertIn("每分钟", said)
        self.assertNotIn("用完", said)
        self.assertLessEqual(len(said), 400)
        self.assertIsNone(quota.read(said), "首次设置拿截短的这句再判断一次，也不能当成用完了")
        self.assertIsNone(quota.read(quota.text_of(refused(429, PER_MINUTE))))

    def test_volcengine_overdue_is_owed(self):
        body = json.dumps({"error": {"code": "AccountOverdueError", "message": "The request failed because your account has an overdue balance.", "type": "Forbidden"}})
        self.assertEqual(quota.read("HTTP 403 Forbidden: " + body).kind, quota.OWED)
        self.assertIn("充值", settings_store.describe_error(refused(403, body)))

    def test_used_up_for_today(self):
        for text in (GROQ, ROUTER):
            x = quota.read("HTTP 429 Too Many Requests: " + text, now=1000.0)
            self.assertEqual((x.kind, x.one_model), (quota.DAY, True), text)      # 换个型号还能用
            for said in (quota.full(x, now=1000.0), quota.explain(text)):
                self.assertIn("今天的次数用完了", said)
                self.assertIn("换一个", said)
                self.assertNotRegex(said, "充值|欠费|套餐")
            self.assertIn("today", quota.full(x, en=True))
        self.assertEqual(quota.read(GROQ, now=1000.0).until, 1000.0 + 3723.5)
        self.assertIn("明天再来", quota.full(quota.read(ROUTER)))
        self.assertEqual(quota.read(settings_store.describe_error(refused(429, ROUTER))).kind, quota.DAY)

    def test_per_minute_token_limits_are_not_used_up(self):
        self.assertIsNone(quota.read("HTTP 429: Rate limit reached for model `m` on tokens per minute (TPM): Limit 6000. Please try again in 7s."))


class NotKept(unittest.TestCase):
    def test_the_ways_people_say_a_secret(self):
        for said, secret in (("取款密码六个八", "六个八"), ("密码 三个六三个八", "三个六"), ("口令 芝麻开门", "芝麻开门"), ("锁屏码 2580", "2580"), ("登录码是 553201", "553201"), ("553201 是登录码", "553201"),
                             ("短信里那个 6 位数是 553201", "553201"), ("短信里那个六位数是五五三二零一", "五五三二零一"), ("谷歌的 AIzaSyA1234567890abcdefghijklmnopqrstuv 填进去", "AIza"),
                             ("智谱的 0123456789abcdef0123456789abcdef.AbCdEfGhIjKlMnOp 填进去", "0123456789abcdef")):
            self.assertNotIn(secret, hush.redact(said), said)

    def test_ordinary_words_stay(self):
        for said in ("口令 怎么改", "口令：在哪儿看", "口令 忘记了", "口令红包怎么发", "锁屏码忘了怎么办", "登录码没收到", "解锁码是干什么用的", "卡号有三个一模一样", "验证码发了两个一个都没收到", "密码要六个数字",
                     "收到 6 位客户的 2024 报价", "短信里说 6 位数的那种", "手机上那 4 位同事 2024 年来的", "给我六个八寸的蛋糕", "提交号 0123456789abcdef0123456789abcdef", "打开 AIza 文件夹"):
            self.assertEqual(hush.redact(said), said)

    def test_long_text_does_not_get_slow(self):
        for unit in ("口令 芝麻开", "密码六个八", "短信里 6 位数", "锁屏码是", "口令:::   ", "8个8 "):
            t = time.process_time()
            hush.redact("密码 " + unit * (8000 // len(unit)))
            self.assertLess(time.process_time() - t, 0.5, unit)

    def test_what_was_clicked_and_aimed_at(self):
        cmd = lambda verb, text="", label="": NS(verb=verb, text=text, label=label, to_dsl=lambda: f'{verb} "{text}"', source="model")      # noqa: E731
        rep = NS(route="", rounds=1, done="", errors=[], parse_errors=[], dropped=[], timing={}, extra={"aimed": {"name": "Hx7788kk", "at": [3, 4]}, "tab": {"query": "验证码 883219", "score": 0.5}},
                 results=[NS(command=cmd("type", "Hx7788kk"), status="executed", detail=""), NS(command=cmd("click", "", "Hx7788kk 已复制"), status="executed", detail=""),
                          NS(command=cmd("click", "", "确定"), status="executed", detail="")])
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"AV_HISTORY_DIR": d}):
            fast_chat._trace_desktop("填进去", "填进去", rep, "好了")
            raw = next(Path(d).glob("desktop-*.jsonl")).read_text("utf-8")
        self.assertNotIn("Hx7788kk", raw)
        self.assertNotIn("883219", raw)
        row = json.loads(raw)
        self.assertEqual((row["extra"]["aimed"]["at"], row["extra"]["tab"]["score"]), ([3, 4], 0.5))      # 别的照旧，查原因还得靠它
        self.assertIn("〔确定〕", raw)

    def test_what_is_printed_when_jobs_fail(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            job = NS(state="running", ended=0.0, name="页面", new=True)
            with contextlib.suppress(AttributeError):      # 后面还要叫人、收尾，这里只看打印的
                coder.Coder._finish(NS(_lock=threading.RLock(), clock=time.time, _news=[], _why=lambda e: ""), job, "", "登录失败，密码是 Hx7788kk")
            t = NS(who=next(iter(steward.agents.BY_ID)), name="把密码改成 Hx7788kk", state="running", ended=0.0, error="登录失败，密码是 Hx7788kk", said="", files=[], new=False, batch=None)
            with contextlib.suppress(AttributeError):
                steward.Steward._finish(NS(_lock=threading.RLock(), clock=time.time, _news=[]), t)
        self.assertIn("后台写代码没成", out.getvalue())
        self.assertIn("没干成", out.getvalue())
        self.assertNotIn("Hx7788kk", out.getvalue())


@unittest.skipUnless(os.name == "nt", "回收站这一套是 Windows 的")
class WindowsBin(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="小明 的[1]")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        filejobs._undo.clear()

    def binned(self, p):
        done, stuck = [], []
        with filejobs._noting("删除") as done:
            filejobs._bin([p], done, stuck)
        self.assertFalse(os.path.lexists(p))

    def test_the_folder_is_made_again(self):
        d = self.base / "一月 [旧]" / "里面"
        d.mkdir(parents=True)
        (d / "合同 终稿.txt").write_text("原来的", "utf-8")
        self.binned(d / "合同 终稿.txt")
        shutil.rmtree(d.parent)
        filejobs.undo()
        self.assertEqual((d / "合同 终稿.txt").read_text("utf-8"), "原来的")

    def test_a_new_one_with_the_same_name_is_not_touched(self):
        for name, second in (("报表[1].txt", "报表[1] 2.txt"), ("没后缀", "没后缀 2"), (".藏着的", ".藏着的 2")):
            p = self.base / name
            p.write_text("原来的", "utf-8")
            self.binned(p)
            p.write_text("后来的", "utf-8")
            filejobs.undo()
            self.assertEqual((p.read_text("utf-8"), (self.base / second).read_text("utf-8")), ("后来的", "原来的"), name)

    def test_a_folder_too(self):
        d = self.base / "资料 v1.2"
        d.mkdir()
        (d / "a.txt").write_text("原来的", "utf-8")
        self.binned(d)
        d.mkdir()
        filejobs.undo()
        self.assertEqual((self.base / "资料 v1.2 2" / "a.txt").read_text("utf-8"), "原来的")


if __name__ == "__main__":
    unittest.main()
