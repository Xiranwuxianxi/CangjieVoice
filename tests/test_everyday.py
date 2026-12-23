"""日常电脑动作、打开先软件后网页、不看了、答应、提醒、电脑设置。句子大多来自用户真实说过的话。纯离线。"""
from __future__ import annotations

import datetime as dt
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
import pc  # noqa: E402
import reminders  # noqa: E402
from desktop import apps, everyday, sites, spoken  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner, KeepAliveTransport  # noqa: E402
from desktop.instant import InstantRouter  # noqa: E402
from desktop.media import MediaSession, leaving, media_intent, seek_intent  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

FRONT = {"web": ("chrome.exe", "首页 - Google Chrome"), "office": ("wps.exe", "WPS Office"), "text": ("wps.exe", "作业.docx - WPS Office"),
         "word": ("wps.exe", "作业.docx - WPS Office"), "msword": ("WINWORD.EXE", "作业.docx - Word"), "sheet": ("et.exe", "成绩.xlsx - WPS 表格"),
         "msexcel": ("EXCEL.EXE", "成绩.xlsx - Excel"), "ppt": ("POWERPNT.EXE", "答辩.pptx - PowerPoint"),
         "files": ("Arke.exe", "下载 - Arke"), "any": ("notepad.exe", "记事本")}


def route(text, where="web", title=None):
    proc, t = FRONT[where]
    return InstantRouter().route(text, Platform.WINDOWS, proc, title or t)


class EverydayTableTests(unittest.TestCase):
    def test_every_example_does_its_own_thing(self):
        for m in everyday.MOVES:
            for say in m.says:
                for tail in ("", "。", "吧"):
                    got = route(say + tail, m.where)
                    self.assertIsNotNone(got, (m.label, say + tail))
                    self.assertEqual((got.label, got.dsl), (m.label, m.dsl), say + tail)

    def test_keys_are_real_and_need_no_screenshot(self):
        from desktop.backends.windows import vk_for
        for m in everyday.MOVES:
            cmds = DesktopRunner.zero_capture_commands(m.dsl)
            self.assertEqual(len(cmds or []), len(m.keys), m.label)
            for c in cmds:
                for k in c.keys:
                    self.assertTrue(vk_for(k), (m.label, k))
            self.assertTrue(m.reply, m.label)

    def test_only_where_it_belongs(self):
        self.assertIsNone(route("加粗", "web"))
        self.assertIsNone(route("新建文件夹", "web"))
        self.assertEqual(route("后退", "files").dsl, ["press alt+left"])
        self.assertEqual(route("刷新", "web").label, "reload")
        for s in ("打印机设置", "收藏这个视频", "截图发给张三", "打开历史老师的文件", "通知张三开会", "录屏软件哪个好"):
            m = route(s)
            self.assertTrue(m is None or m.label not in everyday.REPLIES, (s, m))

    def test_doc_lists_every_example(self):
        doc = (Path(__file__).resolve().parents[1] / "docs" / "EVERYDAY.zh-CN.md").read_text("utf-8")
        for m in everyday.MOVES:
            for say in m.says:
                self.assertIn(say, doc, m.label)


class NotInstalledTests(unittest.TestCase):
    """没装的软件走网页；简称不会碰上同名的命令行小工具。"""

    def test_web_version_exists(self):
        from desktop import sites
        for name in ("微信", "Word", "Excel", "PPT", "WPS", "QQ", "腾讯会议", "网易云音乐", "QQ音乐", "爱奇艺", "优酷", "腾讯视频", "剪映", "有道词典", "滴答清单", "饿了么", "1688", "唯品会", "番茄小说"):
            self.assertTrue((lambda s: s is not None and s.home.startswith("https://"))(sites.find(name)), name)

    def test_nicknames_are_not_command_line_tools(self):
        from desktop.apps import APP_ALIAS_TABLE, norm_key
        for name in ("PS", "PR", "AE", "闹钟"):
            self.assertIn(norm_key(name), APP_ALIAS_TABLE, name)


class WebSearchTests(unittest.TestCase):
    def test_named_site(self):
        for s, head in (("在B站搜王者荣耀", "https://search.bilibili.com/all?keyword="), ("去淘宝搜机械键盘", "https://s.taobao.com/search?q="),
                        ("百度一下天气预报", "https://www.baidu.com/s?wd="), ("用谷歌搜一下openai", "https://www.google.com/search?q="),
                        ("在网上搜蛋炒饭怎么做", "https://www.bing.com/search?q=")):
            for where in ("web", "any"):
                m = route(s, where)
                self.assertTrue(m and m.label == "web-search" and m.dsl[0].startswith(f'open "{head}'), (s, m))

    def test_unnamed_goes_where_he_is(self):
        self.assertIn("bing.com", route("帮我搜一下哈尼斯是什么").dsl[0])
        self.assertIn("search.bilibili.com", route("搜一下猫猫", title="某视频_哔哩哔哩_bilibili - Tabbit Browser").dsl[0])
        self.assertIsNone(route("搜一下张三", "any"))        # 前台不是网页：说的可能是软件里的搜索

    def test_not_the_web(self):
        for s in ("搜一下我的文件", "在微信里搜张三", "搜索栏", "查一下电量", "搜一下这个", "查找 天气"):
            m = route(s)
            self.assertTrue(m is None or m.label != "web-search", (s, m))


class OpenTests(unittest.TestCase):
    def index(self, installed=()):
        reg = [(n, f"C:/{n}.exe") for n in installed]
        idx = apps.AppIndex(platform="win32", roots=[], which_fn=lambda _: None, reg_reader=lambda: [], uwp_reader=lambda: [])
        idx.installed = lambda names: next((apps.ResolvedApp("path", p, n) for n, p in reg for x in names if apps.norm_key(n) == apps.norm_key(x)), None)
        return idx

    def test_software_first_then_web(self):
        self.assertEqual(self.index().resolve("B站").target, "https://www.bilibili.com")
        self.assertEqual(self.index(["哔哩哔哩"]).resolve("B站").target, "C:/哔哩哔哩.exe")

    def test_web_when_he_says_web(self):
        idx = self.index(["哔哩哔哩"])
        for s in ("B站网页版", "B站官网", "网页版B站"):
            self.assertEqual(idx.resolve(s).target, "https://www.bilibili.com", s)
        self.assertEqual(route("在浏览器打开B站").dsl, ['open "B站网页版"'])

    def test_says_it_is_the_web_page(self):
        cmd = SimpleNamespace(verb="open", text="B 站", is_write=True)
        rep = SimpleNamespace(timing={"instant": "open"}, results=[SimpleNamespace(command=cmd, status="executed", detail="ShellExecute https://www.bilibili.com")])
        self.assertEqual(fast_chat._did(rep), "B 站网页打开了。")


class FakeMedia:
    disabled = False

    def __init__(self, status="Playing", pos=100.0, length=1800.0, obeys=True):
        self.s, self.obeys, self.calls = MediaSession("Chrome", status, "视频A", pos, length), obeys, []

    def sessions(self):
        return [self.s]

    def _to(self, **kw):
        if self.obeys:
            self.s = MediaSession(**{**self.s.__dict__, **kw})
        return True

    def play(self, hint=""):
        return self._to(status="Playing")

    def pause(self, hint=""):
        self.calls.append("pause")
        return self._to(status="Paused")

    def seek(self, at, hint=""):
        self.calls.append(("seek", at))
        return self._to(pos=at)

    def skip(self, which, hint=""):
        self.calls.append(which)
        return self._to(title="视频B")


class MediaWordsTests(unittest.TestCase):
    def runner(self, media):
        b = FakeBackend(platform="windows")
        b.foreground_info = lambda: ("某视频_哔哩哔哩_bilibili - Google Chrome", "chrome.exe")
        r = DesktopRunner(b, FakePlanner(), mode="drive")
        r.media = media
        return r, b

    def test_words(self):
        for s in ("不看了", "不要看了。", "我不要看啊。", "不想看了", "别放了", "算了不听了", "看完了"):
            self.assertTrue(leaving(s) and media_intent(s) == "pause" and converse.route(s) == "act" or s == "看完了", s)
        for s in ("没看到", "看不清啊", "不要看这个文件", "别听他的", "你看不了吗"):
            self.assertFalse(leaving(s), s)
        for s, want in (("第十六分钟", ("to", 960)), ("跳到两分三十", ("to", 150)), ("快进三十秒", ("by", 30)), ("快退一分钟", ("by", -60)),
                        ("从头开始放", ("to", 0)), ("下一首", ("next", 0)), ("上一首歌", ("prev", 0)), ("看十分钟", None), ("下一集", None),
                        ("十分钟后提醒我", None), ("第二个视频", None)):
            self.assertEqual(seek_intent(s), want, s)

    def test_not_watching_pauses_then_closes(self):
        media = FakeMedia()
        r, b = self.runner(media)
        rep = r.run("不要看了。")
        self.assertEqual((rep.done, media.calls), ("暂停了。", ["pause"]))
        with mock.patch.object(r, "_leave_page", return_value=True) as close:
            r.retry = "他又说了一遍"        # 又说一遍：已经停着了，那就是要关掉
            r.run("不看了")
            close.assert_called_once()

    def test_jump_is_checked(self):
        media = FakeMedia()
        r, _ = self.runner(media)
        self.assertEqual(r.run("第十六分钟").done, "到 16 分了。")
        self.assertEqual(r.run("快进三十秒").done, "到 16 分 30 秒了。")
        self.assertIn("一共才", r.run("跳到四十分钟").done)
        self.assertEqual(r.run("下一首").done, "换下一首了。")

    def test_player_ignores_it(self):
        r, _ = self.runner(FakeMedia(obeys=False))
        r._until = lambda ok, timeout: ok()
        rep = r.run("第十六分钟")
        self.assertIn("没起作用", rep.extra["media_hint"])
        self.assertNotIn("到 16", rep.done or "")


class OneClickTests(unittest.TestCase):
    """实测过：点中了，但网页还没换过来就截图，以为没点中又点一次，开了两份，还把刚播的点停了。"""

    def run_page(self, delay, text="我想看人民大会堂吃饭的视频"):
        b = FakeBackend(platform="windows")
        run, seen = b.execute, []

        def execute(cmd, mode):
            if cmd.verb == "click" and delay is not None:
                threading.Timer(delay, lambda: setattr(b, "window_title", "人民大会堂吃一顿多少钱_哔哩哔哩_bilibili - Google Chrome")).start()
            return run(cmd, mode)

        b.execute = execute

        class Planner(FakePlanner):
            def stream(self, req):
                seen.append((req.frame.window_title, "\n".join(req.history)))
                return super().stream(req)

        r = DesktopRunner(b, planner=Planner(['click 300 300 "人民大会堂吃一顿多少钱"\n', 'done "点开了。"']), mode="drive",
                          instant=False, max_rounds=3, input_guard_ms=0, text_first="off")
        r.page_wait_s, r.look_wait_s = 1.5, 0.2
        return r.run(text), seen

    def test_slow_page_is_waited_for(self):
        rep, seen = self.run_page(0.6)
        self.assertEqual(sum(x.command.verb == "click" for x in rep.results), 1)
        self.assertIn("人民大会堂", seen[1][0])          # 第二次看的是新页面，不是旧截图

    def test_really_missed_is_told(self):
        _, seen = self.run_page(None)
        self.assertIn("没点进去", seen[1][1])


class PcTests(unittest.TestCase):
    def test_parse(self):
        for s, want in (("电脑音量调到五十", ("volume", 50)), ("把电脑音量调到最大", ("volume", 100)), ("亮度调到50", ("brightness", 50)),
                        ("屏幕亮一点", ("brightness-by", 20)), ("屏幕太亮了", ("brightness-by", -20)), ("打开深色模式", ("dark", True)),
                        ("关掉夜间模式", ("dark", False)), ("打开蓝牙", ("bluetooth", True)), ("把蓝牙关掉", ("bluetooth", False)),
                        ("关闭wifi", ("wifi", False)), ("清空回收站", ("empty-bin", None)), ("强制关闭微信", ("kill", "微信")),
                        ("强制关掉这个窗口", ("kill", "")), ("现在几点了", ("time", None)), ("今天星期几", ("date", None)),
                        ("还有多少电", ("battery", None)), ("D盘还剩多少空间", ("disk", "D")), ("电脑怎么这么卡", ("load", None))):
            d = pc.parse(s)
            self.assertEqual(d and (d.name, d.value), want, s)
        for s in ("声音大一点", "音量调到五十", "怎么打开蓝牙", "蓝牙耳机多少钱", "这个视频几点发的", "关掉记事本", "强制刷新", "打开网络设置", "明天几点开会"):
            self.assertIsNone(pc.parse(s), s)

    def test_risky_ones_ask(self):
        self.assertTrue(all(pc.parse(s).risky for s in ("清空回收站", "强制关闭微信", "关闭wifi")))
        self.assertFalse(any(pc.parse(s).risky for s in ("打开wifi", "关闭蓝牙", "亮度调到50")))


class ReminderTests(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 22, 15, 0).timestamp()

    def test_when(self):
        for s, want in (("十分钟后提醒我喝水", ("12-22 15:10", "喝水", "")), ("过一个半小时提醒我开会", ("12-22 16:30", "开会", "")),
                        ("明天早上八点半提醒我去考试", ("12-23 08:30", "考试", "")), ("五点提醒我接孩子", ("12-22 17:00", "接孩子", "")),
                        ("两点一刻提醒我打电话", ("12-23 14:15", "打电话", "")), ("每天九点提醒我打卡", ("12-23 09:00", "打卡", "daily")),
                        ("周五下午三点提醒我交作业", ("12-25 15:00", "交作业", "")), ("定一个十分钟的闹钟", ("12-22 15:10", "", "")),
                        ("今晚十点提醒我睡觉", ("12-22 22:00", "睡觉", "")), ("晚上十二点提醒我抢票", ("12-23 00:00", "抢票", ""))):
            at, what, every = reminders.parse(s, self.NOW)
            self.assertEqual((dt.datetime.fromtimestamp(at).strftime("%m-%d %H:%M"), what, every), want, s)
        for s in ("告诉我现在几点", "他叫我去吃饭", "别叫我老板", "这个视频提醒我很多", "打开闹钟", "提醒我妈吃药"):
            self.assertIsNone(reminders.parse(s, self.NOW), s)

    def test_life(self):
        with tempfile.TemporaryDirectory() as d:
            f, now = Path(d) / "r.json", [self.NOW]
            r = reminders.Reminders(f, lambda: now[0])
            self.assertEqual(r.handle("提醒我买牛奶"), "什么时候提醒你？")
            self.assertEqual(r.handle("五点半"), "好，下午 5 点 30 分提醒你买牛奶。")
            self.assertEqual(r.handle("每天九点提醒我打卡"), "好，每天上午 9 点提醒你打卡。")
            self.assertIn("2 个", r.handle("我有哪些提醒"))
            r = reminders.Reminders(f, lambda: now[0])       # 重启后还在
            self.assertEqual(r.due(), [])
            now[0] = dt.datetime(2026, 12, 22, 17, 30, 1).timestamp()
            self.assertEqual(r.due(), ["时间到了，买牛奶。"])
            self.assertEqual(r.due(), [])
            now[0] += 86400 * 2
            self.assertIn("没开着", r.due()[0])
            self.assertEqual(len(r.items), 1)                # 每天的还留着
            self.assertIn("取消了", r.handle("取消打卡的提醒"))
            self.assertIsNone(r.handle("打开B站"))


class BrainTests(unittest.TestCase):
    def brain(self, runner=None):
        cfg = fast_chat.FastChatConfig(base_url="http://127.0.0.1:9/v1", api_key="k", model="m")
        b = fast_chat.FastVoiceBrain(cfg, desktop_runner=runner)
        b.said = []
        return b

    def turn(self, b, text):
        return b.handle_turn(text, say_fn=lambda t, w, r: b.said.append(t) or {})

    def test_pc_jobs_ask_before_what_cannot_be_undone(self):
        b = self.brain(mock.Mock())
        b.pc = mock.Mock(parse=pc.parse, question=mock.Mock(return_value="要清吗？"), run=mock.Mock(return_value="清空了。"))
        self.assertEqual(self.turn(b, "清空回收站")["reply"], "要清吗？")
        b.pc.run.assert_not_called()
        self.assertEqual(self.turn(b, "清吧")["reply"], "清空了。")
        self.turn(b, "清空回收站")
        self.assertEqual(self.turn(b, "算了")["reply"], "好，不动它。")
        self.assertEqual(b.pc.run.call_count, 1)

    def test_failure_is_told(self):
        b = self.brain(mock.Mock())
        b.pc = mock.Mock(parse=pc.parse, run=mock.Mock(side_effect=OSError("x")))
        self.assertIn("没弄成", self.turn(b, "打开蓝牙")["reply"])

    def agreed(self, question, before, answer):
        b = self.brain(mock.Mock())
        b._note_dialogue(before, question)
        return b._agreed(answer)

    def test_saying_yes_means_do_it(self):
        q = "没看到，要点「人民大会堂吃一顿多少钱」吗？"
        for s in ("一样的呀", "分点呀", "快点呀。", "对啊", "点吧", "是的，就是这个"):
            self.assertEqual(self.agreed(q, "我想看人民大会堂吃饭的视频", s), "点开「人民大会堂吃一顿多少钱」", s)
        self.assertEqual(self.agreed("B 站，你是想打开它吧？", "B 站。", "打开"), "打开B 站")
        for s in ("不是", "不要这个", "我说的是上面那个", "打开微信"):
            self.assertEqual(self.agreed(q, "x", s), "", s)
        self.assertEqual(self.agreed("你平时喜欢看什么呀？", "无聊", "对啊"), "")
        self.assertEqual(self.agreed("要不要我给你讲点别的？", "无聊", "好啊"), "")

    def test_new_request_takes_over_a_stuck_one(self):
        r = mock.Mock(cancel=threading.Event())
        b = self.brain(r)
        b._acting, b._hearing = True, "打开"
        b.transport = mock.Mock(waiting_s=lambda: 1.0)
        b.interrupted("打开 b 站。")
        self.assertFalse(r.cancel.is_set())         # 正常速度：不打断，按顺序来
        b.transport.waiting_s = lambda: 5.0
        b.interrupted("嗯那个")
        self.assertFalse(r.cancel.is_set())         # 不是明确的要求
        b.interrupted("打开 b 站。")
        self.assertTrue(r.cancel.is_set())
        b.transport.abort.assert_called_once()


class AbortTests(unittest.TestCase):
    def test_waiting_request_can_be_dropped(self):
        import socket
        srv = socket.create_server(("127.0.0.1", 0))      # 收下连接，永远不回应
        t, out = KeepAliveTransport(), []

        def go():
            t0 = time.monotonic()
            try:
                t.post(f"http://127.0.0.1:{srv.getsockname()[1]}/x", b"{}", {}, 20)
            except Exception as e:  # noqa: BLE001
                out.append((type(e), time.monotonic() - t0))

        th = threading.Thread(target=go)
        th.start()
        time.sleep(0.4)
        self.assertGreater(t.waiting_s(), 0.2)
        t.abort()
        th.join(3)
        srv.close()
        self.assertTrue(out and issubclass(out[0][0], (OSError, Exception)) and out[0][1] < 2.0, out)
        self.assertEqual(t.waiting_s(), 0.0)


    def test_dropping_never_hangs(self):
        """喊停时偶尔断不开（40 次里有 5 次）：等着的那头没醒，照样干等。多试几份。"""
        import socket
        left = []

        def one():
            srv, t = socket.create_server(("127.0.0.1", 0)), KeepAliveTransport()

            def go():
                try:
                    t.post(f"http://127.0.0.1:{srv.getsockname()[1]}/x", b"{}", {}, 20)
                except Exception:  # noqa: BLE001
                    pass

            th = threading.Thread(target=go, daemon=True)
            th.start()
            time.sleep(0.4)
            t.abort()
            th.join(3)
            left.append(th.is_alive())
            srv.close()

        many = [threading.Thread(target=one) for _ in range(30)]
        for x in many:
            x.start()
        for x in many:
            x.join()
        self.assertEqual(left, [False] * 30)


class SpokenTests(unittest.TestCase):
    def test_numbers(self):
        for s, n in (("二十三", 23), ("一百五", 150), ("一百零五", 105), ("十六", 16), ("30", 30)):
            self.assertEqual(spoken.number(s), n, s)
        for s, n in (("一个半小时", 5400), ("两分三十", 150), ("半小时", 1800), ("十分半", 630), ("你好", None)):
            self.assertEqual(spoken.seconds(s), n, s)

    def test_site_of_title(self):
        self.assertEqual(sites.of_title("某某_哔哩哔哩_bilibili - Tabbit Browser").names[0], "B站")
        self.assertIsNone(sites.of_title("新标签页 - Tabbit"))


if __name__ == "__main__":
    unittest.main()
