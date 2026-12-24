"""它自己关掉：说一句就关，久了没人叫也关；网页里的视频按一次就停；眼前的文件说“打开”就双击。"""
from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import attention  # noqa: E402
import fast_chat  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import _OPENS_NAMED, DesktopRunner  # noqa: E402


class Rest(unittest.TestCase):
    def test_ways_to_say_stop_listening(self):
        for s in ("别听了", "把收音关掉", "收音关一下", "你自己静音", "把自己静音一下", "电脑，你先休息吧", "仓颉，休息吧", "电脑，静音一会儿"):
            self.assertTrue(attention.wants_quiet(s), s)

    def test_tv_lines_and_other_things_do_not_shut_it(self):
        """关错了，他会以为它聋了：没叫名字的“休息吧”、电脑静音、会议软件的麦克风，都不算。"""
        for s in ("休息吧", "你先休息吧", "退下吧", "静音", "把电脑静音", "关闭麦克风", "电脑休息一下再关机", "电脑，休息十分钟提醒我", "电脑睡觉"):
            self.assertFalse(attention.wants_quiet(s), s)

    def test_close_itself(self):
        for s in ("自我关闭", "你自己关掉吧", "关闭自己", "把你自己关掉"):
            self.assertTrue(fast_chat.QUIT_RE.match(s), s)
        for s in ("自己关掉的窗口", "关闭自己的账号", "自己退出群聊"):
            self.assertFalse(fast_chat.QUIT_RE.match(s), s)

    def svc(self, mins, quiet, muted=False, mode="vad"):
        store, done = settings_store.SettingsStore.memory(), []
        if mins is not None:
            store.update({"preferences": {"rest_min": mins}})
        me = types.SimpleNamespace(settings=store, muted=muted, mode=mode, quiet_for=lambda: quiet, set_listening=lambda on, rested=False: done.append((on, rested)), emit_state=lambda: None)
        return server.VoiceService.rest_if_idle(me), done

    def test_idle_long_enough_turns_listening_off(self):
        self.assertEqual(self.svc(10, 601), (True, [(False, True)]))
        for case in ((None, 1e6), (0, 1e6), (10, 599), (10, 1e6, True), (10, 1e6, False, "ptt")):      # 没设过就一直听着；还没到点、已经关着、按住才说的，都不动
            self.assertEqual(self.svc(*case), (False, []), case)

    def test_someone_using_it_is_never_idle(self):
        """在听、在说、派出去的活没干完、还有话没办，都算有人用；旁边的人聊天不算叫它。"""
        def quiet(**kw):
            base = dict(user_speaking=False, speaking_agent="", ptt_buf=None, crew=[], used_at=server.time.monotonic() - 3600, _queue_for_active_mode=lambda: types.SimpleNamespace(qsize=lambda: 0))
            return server.VoiceService.quiet_for(types.SimpleNamespace(**{**base, **kw}))
        self.assertGreater(quiet(), 3599)
        for kw in ({"user_speaking": True}, {"speaking_agent": "a"}, {"ptt_buf": []}, {"crew": ["x"]}, {"_queue_for_active_mode": lambda: types.SimpleNamespace(qsize=lambda: 1)}):
            self.assertEqual(quiet(**kw), 0.0, kw)
        me = types.SimpleNamespace(talk=None, subs=[], used_at=0.0, turn_at=0.0)
        server.VoiceService.emit(me, "level", rms=0.1)
        self.assertEqual(me.used_at, 0.0)
        server.VoiceService.emit(me, "step", text="点一下")
        self.assertGreater(me.used_at, 0.0)

    def test_next_start_listens_again_unless_he_turned_it_off(self):
        """自己歇的不记到下次，不然重新打开它还是聋的；他亲口关的才记。"""
        for rested, kept in ((True, False), (False, True)):
            with tempfile.TemporaryDirectory() as d:
                me = types.SimpleNamespace(volume=1.0, muted=True, rested=rested, _prefs_path=lambda: Path(d) / "v.json")
                server.VoiceService._save_volume(me)
                self.assertIs(json.loads(me._prefs_path().read_text(encoding="utf-8"))["muted"], kept)

    def test_only_offered_values_are_kept(self):
        store = settings_store.SettingsStore.memory()
        for bad in (5, -1, "10", True):
            with self.assertRaises(settings_store.SettingsError):
                store.update({"preferences": {"rest_min": bad}})


class Page(FakeBackend):
    """Safari 里一个网页视频：空格切换；画面在放才动；停了以后系统还要过一阵才说没声音。"""

    def __init__(self, playing, deaf=False, box=False, muted=False, slide=False):
        super().__init__(300, 200, window_title="看剧AI - KANJU.AI", process_name="Safari")
        self.platform, self.playing, self.deaf, self.box, self.muted, self.presses, self.n, self.lag, self.slide = Platform.MACOS, playing, deaf, box, muted, 0, 0, playing, slide

    def in_a_box(self):
        return self.box

    def grab(self):
        self.n += 1
        return np.full((200, 300, 3), 40 + self.n * 37 % 180 if self.playing and not self.slide else 40, np.uint8)

    def heard(self, _proc):
        return (self.playing or self.lag) and not self.muted

    def _apply(self, cmd, mode):
        if cmd.verb == "press" and tuple(cmd.keys) == ("space",):
            self.presses += 1
            if not self.deaf:
                self.playing = not self.playing
                self.lag = True
        return "ok"


def play(page, said, *script):
    p = FakePlanner(list(script) or ['done "好了。"\n'])
    r = DesktopRunner(page, planner=p, mode="drive", input_guard_ms=0, max_rounds=3, text_first="off")
    r.media, r.audible = types.SimpleNamespace(disabled=False, sessions=lambda: [], play=lambda *_: False, pause=lambda *_: False), page.heard
    return r, r.run(said), p


class WebVideo(unittest.TestCase):
    def test_pressed_once_and_never_guessed(self):
        for playing, said, done, presses in ((True, "暂停", "暂停了。", 1), (False, "播放。", "继续播了。", 1), (True, "播放", "在播了。", 0), (False, "暂停啊。", "已经停了。", 0)):
            page = Page(playing)
            _, rep, p = play(page, said)
            self.assertEqual((rep.done, page.presses, len(p.requests)), (done, presses, 0), said)

    def test_right_after_pausing_the_system_still_says_it_plays(self):
        page = Page(True)
        r, _, p = play(page, "暂停")
        self.assertEqual((r.run("暂停").done, page.presses), ("已经停了。", 1))
        self.assertEqual((r.run("播放").done, page.presses, page.playing), ("继续播了。", 2, True))
        self.assertEqual(p.requests, [])

    def test_a_muted_video_can_be_paused(self):
        page = Page(True, muted=True)
        self.assertEqual((play(page, "暂停")[1].done, page.presses), ("暂停了。", 1))

    def test_a_lecture_whose_picture_never_moves(self):
        """真实出过的错：放着讲算法的课件，连说三次“暂停”，它都回“已经停了”。"""
        page = Page(True, slide=True)
        r, rep, p = play(page, "暂停")
        self.assertEqual((rep.done, page.playing, page.presses, p.requests), ("暂停了。", False, 1, []))
        self.assertEqual((r.run("播放").done, page.playing, page.presses, p.requests), ("继续播了。", True, 2, []))
        page = Page(True, slide=True, muted=True)      # 又没声音又不动：看不出来，说错一次；再说就去看图，不嘴硬，也不盲按
        r, rep, p = play(page, "暂停")
        self.assertEqual((rep.done, page.presses, len(p.requests)), ("已经停了。", 0, 0))
        r.run("暂停")
        self.assertEqual((page.presses, len(p.requests)), (0, 1))
        self.assertIn("他又说了一遍暂停", "".join(p.requests[0].history))

    def test_the_system_knows_who_is_playing(self):
        """系统那张“谁在放视频”的清单最准：静音的课件也看得出来，停没停一问就知道。"""
        page = Page(True, slide=True, muted=True)
        page.videos = lambda: {"safari"} if page.playing else set()
        r, rep, p = play(page, "暂停")
        self.assertEqual((rep.done, page.playing, page.presses), ("暂停了。", False, 1))
        self.assertEqual((r.run("暂停").done, r.run("播放").done, page.playing, page.presses, p.requests), ("已经停了。", "继续播了。", True, 2, []))

    def test_a_video_behind_another_window(self):
        for deaf in (False, True):
            page, keys = Page(True), []
            page.window_title, page.process_name = "聊天", "Claude"
            page.videos = lambda: {"safari"} if page.playing else set()
            page.play_key = lambda: (keys.append(1), None if deaf else setattr(page, "playing", not page.playing))
            r, rep, p = play(page, "暂停")
            self.assertEqual((page.playing, page.presses, len(keys)), (deaf, 0, 1))
            if deaf:      # 按了没用：不说停了，去画面里点，也不再按
                self.assertIn("已经按过一次系统的", "".join(p.requests[0].history))
            else:
                self.assertEqual((rep.done, r.run("播放").done, page.playing, len(keys), p.requests), ("暂停了。", "继续播了。", True, 2, []))

    @unittest.skipUnless(sys.platform == "darwin", "只有 Mac 要问")
    def test_the_helper_that_plays_for_safari_counts_as_safari(self):
        import macsys
        class P:
            def __init__(self, pid): self.pid = pid
            def exe(self): return {7: "/S/WebKit.framework/XPCServices/com.apple.WebKit.GPU.xpc/Contents/MacOS/com.apple.WebKit.GPU", 8: "/S/Safari.app/Contents/MacOS/Safari"}[self.pid]
        with mock.patch.object(macsys, "audio_processes", lambda **_: [(8, False), (7, True)]), mock.patch("psutil.Process", P), \
                mock.patch.object(macsys, "_owner", lambda pid: P(8).exe()):
            self.assertEqual(macsys.audio_levels()["safari"], (True, 1.0))

    def test_when_space_does_nothing_the_model_looks_and_is_told(self):
        page = Page(True, deaf=True)
        _, _, p = play(page, "暂停")
        self.assertEqual(page.presses, 1)
        self.assertIn("不要再按空格", "".join(p.requests[0].history))

    def test_space_is_not_typed_into_a_box(self):
        page = Page(True, box=True)
        play(page, "暂停")
        self.assertEqual(page.presses, 0)

    def test_other_systems_are_untouched(self):
        page = Page(True)
        page.platform = Platform.WINDOWS
        self.assertNotEqual(play(page, "暂停")[1].done, "暂停了。")


class Names(unittest.TestCase):
    def test_open_plus_a_name_in_front(self):
        self.assertEqual([m and m[1] for m in map(_OPENS_NAMED.fullmatch, ("打开四上", "帮我打开人教课本封面这个文件", "打开第三个", "打开这个", "四上"))],
                         ["四上", "人教课本封面", None, None, None])


if __name__ == "__main__":
    unittest.main()
