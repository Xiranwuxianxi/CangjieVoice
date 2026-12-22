"""播放 / 暂停幂等 + 点开视频后按真实播放状态立即完成 + 操作结果短播报。纯离线（假媒体会话）。"""
from __future__ import annotations

import os
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
from desktop import runner as runner_mod  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.media import MediaControl, MediaSession, media_intent, playing_session  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


class FakeMedia:
    disabled = False

    def __init__(self, status="Paused", title="视频A", app="TabbitBrowser.XYZ", start_on_click=False):
        self.s = MediaSession(app, status, title)
        self.calls = []
        self.start_on_click = start_on_click

    def sessions(self):
        self.calls.append("status")
        return [self.s]

    def play(self, hint=""):
        self.calls.append("play")
        self.s = MediaSession(self.s.app, "Playing", self.s.title)
        return True

    def pause(self, hint=""):
        self.calls.append("pause")
        self.s = MediaSession(self.s.app, "Paused", self.s.title)
        return True


class PlayOnClickBackend(FakeBackend):
    """点击即开始播放（模拟点开视频封面）；记录点击次数。"""

    def __init__(self, media, **kw):
        super().__init__(process_name="Tabbit Browser.exe", **kw)
        self.media = media
        self.clicks = 0

    def execute(self, cmd, *args, **kw):
        if cmd.verb == "click":
            self.clicks += 1
            st = "Playing" if self.media.s.status != "Playing" else "Paused"  # 播放器的切换语义
            self.media.s = MediaSession(self.media.s.app, st, "视频B")
        return super().execute(cmd, *args, **kw)


def make_runner(backend, planner, media):
    r = DesktopRunner(backend=backend, planner=planner, mode="drive", max_rounds=4, input_guard_ms=0)
    r.router = None
    r.media = media
    r.media_poll_s = 0.3
    return r


class IntentTests(unittest.TestCase):
    def test_intents(self):
        cases = {"播放": "resume", "继谢播放。": "resume", "继续播放": "resume", "接着放": "resume",
                 "暂停": "pause", "停一下": "pause", "播放第五条": "play", "点开那个视频": "play",
                 "打开B站": None, "分屏": None, "继续": None,
                 "近期用户原话（仅作参考）：播放。当前用户要求：继续播放": "resume"}
        for text, want in cases.items():
            self.assertEqual(media_intent(text), want, text)

    def test_playing_session_prefers_foreground_app(self):
        ss = [MediaSession("Spotify", "Playing", "歌"), MediaSession("TabbitBrowser.X", "Paused", "视频")]
        self.assertIsNone(playing_session(ss, "Tabbit Browser.exe"))
        self.assertEqual(playing_session(ss, "chrome.exe").title, "歌")

    def test_media_control_disabled_off_windows_returns_none(self):
        m = MediaControl(spawn=lambda: (_ for _ in ()).throw(OSError("no powershell")))
        self.assertIsNone(m.sessions())


class IdempotentRunTests(unittest.TestCase):
    def test_resume_when_already_playing_does_nothing(self):
        media = FakeMedia(status="Playing")
        backend = PlayOnClickBackend(media)
        planner = FakePlanner(["click 500 500\n"])
        rep = make_runner(backend, planner, media).run("继续播放")
        self.assertEqual(rep.done, "在播了。")
        self.assertEqual(backend.clicks, 0)
        self.assertEqual(planner.requests, [])
        self.assertEqual(media.s.status, "Playing")

    def test_resume_when_paused_uses_smtc_play(self):
        media = FakeMedia(status="Paused")
        backend = PlayOnClickBackend(media)
        rep = make_runner(backend, FakePlanner(["click 500 500\n"]), media).run("播放")
        self.assertEqual(rep.done, "继续播了。")
        self.assertIn("play", media.calls)
        self.assertEqual(backend.clicks, 0)

    def test_smtc_play_ignored_falls_back_to_planner_click_once(self):
        # 实测：Tabbit 对 SMTC TryPlay 返回成功却不播；也不能盲按空格（切换键）→ 规划器点一次播放键，按真实状态完成
        class IgnoringMedia(FakeMedia):
            def play(self, hint=""):
                self.calls.append("play")
                return True

        media = IgnoringMedia(status="Paused")
        backend = PlayOnClickBackend(media)
        planner = FakePlanner(["click 500 500\n", "click 500 500\n"])
        r = make_runner(backend, planner, media)
        r.router = runner_mod.InstantRouter()  # 有快通道也不能走“press space”
        rep = r.run("继续播放")
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(len(planner.requests), 1)
        self.assertEqual(media.s.status, "Playing")
        self.assertEqual(rep.done, "在播了。")
        self.assertEqual(rep.timing.get("media_fallback"), "resume")

    def test_smtc_pause_ignored_falls_back_and_verifies(self):
        class IgnoringMedia(FakeMedia):
            def pause(self, hint=""):
                self.calls.append("pause")
                return True

        media = IgnoringMedia(status="Playing")
        backend = PlayOnClickBackend(media)
        planner = FakePlanner(["click 500 500\n", "click 500 500\n"])
        rep = make_runner(backend, planner, media).run("暂停")
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(media.s.status, "Paused")
        self.assertEqual(rep.done, "暂停了。")

    def test_audible_counts_as_playing_but_silence_is_not_proof(self):
        class NoSessions(FakeMedia):
            def sessions(self):
                return []

        media = NoSessions()
        backend = PlayOnClickBackend(media)
        r = make_runner(backend, FakePlanner(["click 500 500\n"]), media)
        r.audible = lambda proc: True
        self.assertEqual(r.run("继续播放").done, "在播了。")
        self.assertEqual(backend.clicks, 0)
        r2 = make_runner(PlayOnClickBackend(media), FakePlanner(['done "好了。"\n']), media)
        r2.audible = lambda proc: False   # 静音（对话时媒体被压低）不等于没在播 → 状态未知，走原路径
        self.assertEqual(r2.run("继续播放").route, "planner")

    def test_pause_idempotent(self):
        media = FakeMedia(status="Paused")
        rep = make_runner(PlayOnClickBackend(media), FakePlanner([]), media).run("暂停")
        self.assertEqual(rep.done, "已经停了。")
        self.assertNotIn("pause", media.calls)
        media2 = FakeMedia(status="Playing")
        rep2 = make_runner(PlayOnClickBackend(media2), FakePlanner([]), media2).run("暂停")
        self.assertEqual(rep2.done, "暂停了。")
        self.assertEqual(media2.s.status, "Paused")

    def test_click_to_play_stops_without_second_click(self):
        # 实测问题：第一轮点开视频已经在播，第二轮模型又点一下把它停了
        media = FakeMedia(status="Paused", title="视频A")
        backend = PlayOnClickBackend(media)
        planner = FakePlanner(["click 500 500\n", "click 500 500\n", "click 500 500\n"])
        rep = make_runner(backend, planner, media).run("播放第五条视频")
        self.assertEqual(backend.clicks, 1)
        self.assertEqual(media.s.status, "Playing")
        self.assertEqual(rep.done, "在播了。")
        self.assertEqual(len(planner.requests), 1)
        self.assertTrue(rep.timing.get("media_verified"))

    def test_unknown_media_state_keeps_old_path(self):
        class NoMedia:
            disabled = False

            def sessions(self):
                return None

        backend = FakeBackend()
        planner = FakePlanner(['done "好了。"\n'])
        rep = make_runner(backend, planner, NoMedia()).run("播放")
        self.assertEqual(len(planner.requests), 1)
        self.assertEqual(rep.done, "好了。")

    def test_runner_without_media_unchanged(self):
        r = make_runner(FakeBackend(), FakePlanner(['done "好了。"\n']), None)
        self.assertEqual(r.run("播放").done, "好了。")
        self.assertTrue(hasattr(runner_mod, "MEDIA_POLL_S"))


class BriefReplyTests(unittest.TestCase):
    def test_brief(self):
        b = fast_chat._brief
        self.assertEqual(b("已开始播放第 5 条音频 Test 5-横向测试。"), "在播了。")
        self.assertEqual(b("你想打开哪个？现在前台是 Claude 的 CangjieVoice 会话，后面还有浏览器"), "你想打开哪个？")
        self.assertEqual(b("已切回浏览器页面。"), "已切回浏览器页面。")
        self.assertEqual(b("好了。"), "好了。")
        self.assertLessEqual(len(b("刚才没有把内容分成一半一半，只是打开了 chapter 3 名词的 PDF 和音频列表。")), 15)


if __name__ == "__main__":
    unittest.main()
