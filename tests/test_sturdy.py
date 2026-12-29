"""坏情况：文件坏了、设备拔了、网断了。不能丢东西，不能闷着，原因要说对。"""
from __future__ import annotations

import json
import os
import queue
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import fast_chat  # noqa: E402
import memory  # noqa: E402
import numpy as np  # noqa: E402
import reminders  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402
import talk  # noqa: E402


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def store(self):
        return settings_store.SettingsStore(self.dir / "config.json")

    def test_a_damaged_settings_file_does_not_lose_the_key(self):
        s = self.store()
        s.update({"chat": {"api_key": "test-key-0000"}, "hotwords": {"廖云": "药灵"}})
        (self.dir / "config.json").write_text('{"chat": {"api_', "utf-8")
        again = self.store()
        self.assertEqual(again.endpoint_for("chat")["api_key"], "test-key-0000")
        again.update({"brain_mode": "direct"})      # 启动时必写一次：以前就是这一下把空的盖上去
        self.assertEqual(self.store().endpoint_for("chat")["api_key"], "test-key-0000")
        self.assertEqual(self.store().get("hotwords"), {"廖云": "药灵"})
        self.assertTrue((self.dir / "config.json.bad").is_file())

    def test_a_removed_key_is_gone_from_the_copy_too(self):
        s = self.store()
        s.update({"chat": {"api_key": "test-key-0000"}})
        s.update({"chat": {"clear_api_key": True}})
        for f in self.dir.iterdir():
            self.assertNotIn("test-key-0000", f.read_text("utf-8"), f.name)

    @unittest.skipUnless(os.name == "posix", "权限位只有 Mac、Linux 有")
    def test_the_copy_is_private(self):
        self.store().update({"chat": {"api_key": "test-key-0000"}})
        self.assertEqual((self.dir / "config.json.bak").stat().st_mode & 0o777, 0o600)

    def test_damaged_memory_comes_back_from_the_copy(self):
        good = json.dumps({"facts": [{"id": 1, "text": "每周三不排课", "at": 1}]}, ensure_ascii=False)
        (self.dir / "memory.json").write_text("{坏了", "utf-8")
        (self.dir / "memory.json.bak").write_text(good, "utf-8")
        m = memory.Memory(self.dir / "memory.json")
        self.assertEqual([f["text"] for f in m.facts], ["每周三不排课"])

    def test_reminders_still_speak_when_nothing_can_be_saved(self):
        r = reminders.Reminders(self.dir / "r.json")
        r.items = [{"at": time.time() - 5, "what": "关火", "every": ""}]
        with mock.patch.object(r, "_save", side_effect=OSError(28, "满了")), mock.patch("builtins.print"):
            self.assertIn("关火", "".join(r.due()))


class Causes(unittest.TestCase):
    def test_says_what_is_really_wrong(self):
        for raw, want in (("HTTP Error 402: Payment Required", "额度"), ("HTTP Error 403: AllocationQuota.FreeTierOnly free tier", "额度"), ("HTTP Error 401", "密钥"),
                          ("HTTP Error 429", "太忙"), ("HTTP Error 503", "故障"), ("[Errno 8] nodename nor servname provided", "没连上网"), ("回来的是网页，不是模型的回答", "登录")):
            self.assertIn(want, fast_chat._friendly_error(RuntimeError(raw)), raw)
            self.assertIn(want, fast_chat._trouble(raw), raw)

    def test_disk_full_is_not_the_network(self):
        self.assertIn("磁盘", fast_chat._friendly_error(OSError(28, "No space left on device", "/x")))


class Sound(unittest.TestCase):
    def test_a_speaker_that_stopped_asking_is_stuck(self):
        with mock.patch.object(talk.sd, "OutputStream", return_value=mock.Mock()):
            p = talk.Player(16000)
        p.push(np.ones(1600, np.float32))
        self.assertFalse(p.stuck())
        p.beat -= 3
        self.assertTrue(p.stuck())
        p.stop()
        self.assertFalse(p.stuck())

    def service(self):
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.a, svc.muted, svc.ptt_buf = types.SimpleNamespace(wav="", out=""), False, None
        svc.player, svc.said, svc.resets = mock.Mock(busy=lambda *_: False), [], []
        svc.emit = lambda t, **k: svc.said.append(k.get("text")) if t == "mic_error" else None
        svc.emit_state, svc.start_asr_worker, svc.process_chunk = lambda: None, lambda: None, mock.Mock()
        svc.mic_lock, svc._mic_on = threading.Lock(), lambda: None
        svc._audio_reset = lambda: svc.resets.append(1)
        threading.Thread(target=svc.mic_loop, daemon=True).start()
        for _ in range(200):
            if getattr(svc, "mic_q", None) is not None:
                return svc
            time.sleep(0.005)
        raise AssertionError("没起来")

    def until(self, ok, s=4.0):
        end = time.monotonic() + s
        while not ok() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(ok())

    def test_unplugged_microphone_is_said_and_comes_back(self):
        svc = self.service()
        svc.mic_at = time.monotonic() - 60
        self.until(lambda: svc.resets)
        self.assertIn("断开", svc.said[0])
        svc.mic_q.put(np.ones(512, np.float32))
        self.until(lambda: len(svc.said) > 1)
        self.assertIn("好了", svc.said[-1])

    def test_never_cuts_itself_off_to_look_for_a_microphone(self):
        svc = self.service()
        svc.player.busy = lambda *_: True
        svc.mic_at = time.monotonic() - 60
        self.until(lambda: svc.said)
        self.assertEqual(svc.resets, [])

    def test_all_zero_sound_is_no_sound(self):
        svc = self.service()
        svc.mic_at = time.monotonic()
        for _ in range(4):
            svc.mic_q.put(np.zeros(server.engine.SR, np.float32))
        self.until(lambda: svc.said)
        self.assertIn("一点声音都没有", svc.said[0])

    def test_a_quiet_room_is_not_a_broken_microphone(self):
        """带降噪的麦克风，没人说话时给的就是全 0：听到过声音的，停几秒不能说它坏了。"""
        svc = self.service()
        for n in (1.0, *[0.0] * 8, 1.0):
            svc.mic_q.put(np.full(server.engine.SR, n, np.float32))
        self.until(lambda: svc.process_chunk.call_count == 10)
        self.assertEqual([], svc.said)
        for _ in range(server.SILENT_S + 2):
            svc.mic_q.put(np.zeros(server.engine.SR, np.float32))
        self.until(lambda: svc.said)
        self.assertIn("一点声音都没有", svc.said[0])

    def test_one_bad_piece_does_not_make_it_deaf(self):
        svc = self.service()
        svc.process_chunk = mock.Mock(side_effect=[RuntimeError("坏"), None])
        with mock.patch.object(server.traceback, "print_exc"):
            svc.mic_q.put(np.ones(512, np.float32))
            svc.mic_q.put(np.ones(512, np.float32))
            self.until(lambda: svc.process_chunk.call_count == 2)


class Lean(unittest.TestCase):
    """省内存不拿质量换：模型、线程、听法都不动，只关掉白占的。"""

    def test_the_setting_file_is_there_and_missing_is_survivable(self):
        import engine
        conf = engine._cpu().removeprefix("cpu:")
        self.assertEqual(sorted(Path(conf).read_text("utf-8").split()), ["EnableCpuMemArena=0", "SessionConfig.session.intra_op.allow_spinning=0"])
        with mock.patch.object(engine, "ROOT", Path("/没有这个文件夹")):      # 读不到时 sherpa-onnx 会让整个进程退出：不能交给它
            self.assertEqual(engine._cpu(), "cpu")

    def test_a_chinese_windows_user_name_does_not_stop_it(self):
        """识别库读词表那一处不认带中文的路径，会让整个进程退出：站进那个文件夹，只给文件名，出来时站回原处。"""
        import engine
        with tempfile.TemporaryDirectory() as t:
            home, was = Path(t) / "小明" / "models", os.getcwd()
            home.mkdir(parents=True)
            with mock.patch.object(engine.os, "name", "nt"), engine._inside(home) as at:
                self.assertEqual((at("bpe.vocab"), os.path.samefile(os.getcwd(), home)), ("bpe.vocab", True))
            self.assertEqual(os.getcwd(), was)
            with engine._inside(home) as at:
                self.assertTrue(at("bpe.vocab").endswith("bpe.vocab"))

    def test_long_lived_threads_give_back_what_the_system_lent(self):
        from desktop.backends import tidy
        with tidy():
            pass
        src = (Path(__file__).resolve().parents[1] / "fast_chat.py").read_text("utf-8")
        self.assertEqual(src.count("with tidy():"), 2)


if __name__ == "__main__":
    unittest.main()
