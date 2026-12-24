"""离线测试：只用假会话、内存音频与本地回环 HTTP，不改变主机音量。"""
import io
import json
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

import av
import media_duck as md
import server


class Recorder:
    def __init__(self):
        self.events = []
        self.started = threading.Event()
        self.restored = threading.Event()

    def apply(self, mode, level):
        self.events.append((mode, level))
        self.started.set()

    def restore(self):
        self.events.append("restore")
        self.restored.set()


class ControllerTest(unittest.TestCase):
    def create(self, hold=0.08):
        self.b = Recorder()
        self.d = md.MediaDucker(md.MediaDuckConfig(hold_s=hold), self.b)
        self.addCleanup(self.d.close)

    def test_defaults_env_and_clamp(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(md.MediaDuckConfig.from_env(), md.MediaDuckConfig(True, "duck", .12, 1.2, False))
            os.environ.update(AV_MEDIA_DUCK="0", AV_MEDIA_DUCK_MODE="mute", AV_MEDIA_DUCK_LEVEL="1",
                              AV_MEDIA_DUCK_IDLE="1", AV_MEDIA_DUCK_HOLD_S="-1")
            self.assertEqual(md.MediaDuckConfig.from_env(), md.MediaDuckConfig(False, "mute", .8, 0, True))
            os.environ.update(AV_MEDIA_DUCK_LEVEL="nan", AV_MEDIA_DUCK_MODE="invalid")
            self.assertEqual(md.MediaDuckConfig.from_env().level, .12)
            self.assertEqual(md.MediaDuckConfig.from_env().mode, "duck")

    def test_ptt_nested_and_concurrent_say(self):
        self.create()
        self.d.acquire("ptt")
        self.d.acquire("ptt")
        self.assertTrue(self.b.started.wait(2))
        self.d.acquire("agent_say")
        self.d.release("ptt")
        self.d.release("agent_say")
        self.assertEqual(self.d.status()["reasons"], ["ptt"])
        self.assertFalse(self.b.restored.wait(.12))
        self.d.release("ptt")
        self.assertTrue(self.b.restored.wait(2))
        self.assertEqual(self.b.events, [("duck", .12), "restore"])

    def test_vad_renew_hold_and_handoff(self):
        self.create(1.2)      # 几个数之间都留足半秒以上：机器忙时晚一点也不会误报
        self.d.touch("user_vad", .05)
        self.assertTrue(self.b.started.wait(2))
        self.d.touch("user_vad", .15)
        self.assertFalse(self.b.restored.wait(.6))
        self.assertEqual(self.d.status()["reasons"], [])
        self.d.acquire("agent_say")
        self.assertFalse(self.b.restored.wait(1.4))
        self.d.release("agent_say")
        self.assertFalse(self.b.restored.wait(.5))
        self.assertTrue(self.b.restored.wait(4))
        self.assertEqual((set(self.b.events[:-1]), self.b.events[-1]), ({("duck", .12)}, "restore"))      # 压着的时候会隔一会儿再压一次；中途没恢复过，最后恢复一次

    def test_touch_expires_without_release(self):
        self.create()
        self.d.touch("user_vad", .8)
        self.assertTrue(self.b.started.wait(2))
        self.assertFalse(self.b.restored.wait(.2))
        self.assertTrue(self.b.restored.wait(2))

    def test_close_during_speech_and_double_close(self):
        self.create(30)
        self.d.acquire("agent_say")
        self.assertTrue(self.b.started.wait(2))
        self.d.close()
        self.d.close()
        self.d.acquire("ptt")
        self.assertEqual(self.b.events, [("duck", .12), "restore"])
        self.assertFalse(self.d.status()["active"])

    def test_reconfigure_during_ptt_and_disable(self):
        self.create(30)
        self.d.acquire("ptt")
        self.assertTrue(self.b.started.wait(2))
        self.b.started.clear()
        self.d.configure("mute")
        self.assertTrue(self.b.started.wait(2))
        self.assertEqual(self.b.events, [("duck", .12), "restore", ("mute", .12)])
        self.b.restored.clear()
        self.d.configure("off")
        self.assertTrue(self.b.restored.wait(2))
        self.d.release("ptt")
        self.assertFalse(self.d.status()["enabled"])

    def test_slow_backend_does_not_block_mic(self):
        self.create()
        done = threading.Event()
        entered = threading.Event()
        self.b.apply = lambda *_: (entered.set(), done.wait(3))
        self.addCleanup(done.set)
        self.d.acquire("ptt")
        self.assertTrue(entered.wait(2))
        start = time.monotonic()
        for _ in range(1000):
            self.d.touch("user_vad", .1)
        self.d.acquire("agent_say")
        self.d.release("ptt")
        self.assertLess(time.monotonic() - start, .5)

    def test_parent_pipe_eof_restores(self):
        b = Recorder()
        md._serve(b, io.BytesIO(b'["mute",0.12]\n'), io.BytesIO())
        self.assertEqual(b.events, [("mute", .12), "restore"])

    def test_disable_release_does_not_leave_stale_hold(self):
        self.create(30)
        self.d.configure("off")
        self.d.acquire("ptt")
        self.d.release("ptt")
        self.d.configure("on")
        self.assertFalse(self.b.started.wait(.1))

    def test_partial_failure_still_restored(self):
        self.create()

        def fail(*args):
            self.b.started.set()
            raise OSError("unavailable")

        self.b.apply = fail
        self.d.acquire("ptt")
        self.assertTrue(self.b.started.wait(2))
        self.d.close()
        self.assertTrue(self.b.restored.is_set())


OTHER = os.getpid() + 10000


def stream(idx=7, pid=OTHER, corked="no", muted="no"):
    return f'''Sink Input #{idx}
    Corked: {corked}
    Mute: {muted}
    Volume: front-left: 32768 /  50% / -18.06 dB,   front-right: 16384 / 25% / -36 dB
    Properties:
        application.process.id = "{pid}"
'''


class PlatformTest(unittest.TestCase):
    def test_parse_sink_inputs(self):
        rows = md.parse_pactl_sink_inputs(stream() + stream(10, corked="yes") + "Sink Input #11\n")
        self.assertEqual(rows[0], dict(index=7, pid=OTHER, corked=False, muted=False, volume=50,
                                       channels=[32768, 16384]))
        self.assertTrue(rows[1]["corked"])
        self.assertIsNone(rows[2]["pid"])
        self.assertIsNone(rows[2]["corked"])
        self.assertEqual(md.parse_pactl_sink_inputs(""), [])

    @mock.patch.object(md, "_run")
    def test_linux_filters_and_restores_channel_values(self, run):
        run.return_value = (stream() + stream(8, os.getpid()) + stream(9, corked="yes") +
                            stream(10, muted="yes") + stream(11, OTHER + 1) + stream(12, "unknown"))
        b = md.LinuxAudioDucker(OTHER + 1)
        b.apply("duck", .25)
        b.apply("duck", .25)
        b.restore()
        self.assertEqual([c.args for c in run.call_args_list if c.args[1] != "list"], [
            ("pactl", "set-sink-input-volume", "7", "16384", "8192"),
            ("pactl", "set-sink-input-volume", "7", "32768", "16384")])

    @mock.patch.object(md, "_run")
    def test_linux_mute_and_reused_index(self, run):
        b = md.LinuxAudioDucker()
        run.return_value = stream() + stream(10, muted="yes")
        b.apply("mute", .12)
        b.restore()
        b.apply("pause", .12)
        run.return_value = stream(pid=os.getpid())
        b.restore()
        self.assertEqual([c.args for c in run.call_args_list if c.args[1] != "list"],
                         [("pactl", "set-sink-input-mute", "7", v) for v in ("1", "0", "1")])

    @mock.patch.object(md, "_run")
    def test_mac_only_resume_own_pause(self, run):
        run.side_effect = ["", "paused", ""]
        b = md.MacOSAudioDucker()
        b.apply("pause", .12)
        b.restore()
        scripts = [c.args[-1] for c in run.call_args_list]
        self.assertTrue(all(c.args[:2] == ("osascript", "-e") for c in run.call_args_list))
        self.assertEqual(len(scripts), 3)
        self.assertIn("if player state is playing then\npause\n", scripts[1])
        self.assertIn('application "Spotify" is running', scripts[2])
        self.assertIn("if player state is paused then play", scripts[2])

    @mock.patch.object(md, "_run")
    def test_mac_volume_duck_and_mute(self, run):
        for mode, target in (("duck", 12), ("mute", 0)):
            run.reset_mock()
            run.side_effect = ["65", "", "", ""]
            b = md.MacOSAudioDucker()
            b.apply(mode, .12)
            b.apply(mode, .12)
            b.restore()
            scripts = [c.args[-1] for c in run.call_args_list]
            self.assertEqual(len(scripts), 4)
            self.assertIn(f"if originalVolume > {target} then", scripts[0])
            self.assertIn(f"set sound volume to {target}", scripts[0])
            self.assertIn("Spotify", scripts[2])
            self.assertIn("set sound volume to 65", scripts[3])

    @mock.patch.object(md, "_run")
    def test_restore_failure_isolated_and_retried(self, run):
        run.side_effect = ["65", "78", OSError("closed"), "", ""]
        b = md.MacOSAudioDucker()
        b.apply("duck", .12)
        with self.assertRaises(OSError):
            b.restore()
        self.assertEqual(list(b.saved), ["Music"])
        b.restore()
        self.assertFalse(b.saved)

    def test_windows_eligible(self):
        self.assertTrue(md._eligible(OTHER, 1, False))
        for args in ((0, 1, False), (os.getpid(), 1, False), (OTHER, 1, False, OTHER),
                     (OTHER, 0, False), (OTHER, 2, False), (OTHER, 1, True)):
            self.assertFalse(md._eligible(*args))

    def test_windows_duck_mute_and_smtc_fallback(self):
        rows = [("one", 1, dict(volume=.75, muted=False)), ("two", 2, dict(volume=.5, muted=True)),
                ("quiet", 3, dict(volume=.01, muted=False))]
        for mode in ("duck", "mute", "pause"):
            b = md.Win32AudioDucker()
            with mock.patch.object(md, "_com"), mock.patch.object(md, "_sessions", return_value=rows), \
                    mock.patch.object(md, "_call") as call, mock.patch.object(b, "_pause", return_value=False):
                b.apply(mode, .25)
                b.apply(mode, .25)
                b.restore()
                writes = [(p, s, v.value) for p, s, v, *_ in
                          (c.args for c in call.call_args_list if c.args[1] in (3, 5))]
                self.assertEqual(writes, [(1, 3, .25), (1, 3, .75)] if mode == "duck" else
                                 [(1, 5, 1), (3, 5, 1), (1, 5, 0), (3, 5, 0)])

    @mock.patch.object(md.subprocess, "Popen")
    def test_windows_smtc_unavailable(self, popen):
        proc = popen.return_value
        proc.stdout.readline.return_value = b""
        proc.__enter__.return_value = proc
        b = md.Win32AudioDucker()
        with mock.patch.object(md, "_com"), mock.patch.object(md, "_call") as call, \
                mock.patch.object(md, "_sessions", return_value=[("s", 1, dict(volume=.4, muted=False))]):
            b.apply("pause", .2)
            self.assertEqual(call.call_args_list[0].args[1], 5)
            b.restore()
            self.assertEqual(call.call_args_list[2].args[2].value, 0)

    @mock.patch.object(md.subprocess, "Popen")
    def test_windows_smtc_owns_pause_until_eof(self, popen):
        proc = popen.return_value
        proc.stdout.readline.return_value = b"paused\r\n"
        proc.poll.return_value = None
        proc.__enter__.return_value = proc
        b = md.Win32AudioDucker()
        with mock.patch.object(md, "_com", side_effect=AssertionError):
            b.apply("pause", .12)
            b.apply("pause", .12)
            b.restore()
        popen.assert_called_once()
        self.assertIn("Hidden", popen.call_args.args[0])
        self.assertIn("-eq 'Playing'", md._SMTC)
        self.assertIn("$paused += $s", md._SMTC)
        proc.stdin.close.assert_called_once()


class ServiceTest(unittest.TestCase):
    def setUp(self):
        svc = self.svc = server.VoiceService.__new__(server.VoiceService)
        with mock.patch.object(md, "_Guard", side_effect=AssertionError("real audio")), \
                mock.patch.dict(os.environ, {"AV_MEDIA_DUCK": "1", "AV_MEDIA_DUCK_IDLE": "0"}):
            svc.init_state(SimpleNamespace(no_history=True, out="test.wav", barge_in=False, speed=1.0),
                           realtime=True)
        self.addCleanup(svc.ducker.close)
        svc.vad = mock.Mock()
        svc.vad.empty.return_value = True
        svc.vad.is_speech_detected.return_value = True
        svc.player = mock.Mock()
        svc.player.busy.return_value = False
        svc.voice = SimpleNamespace(sr=16000, say=lambda *_: np.zeros(512, np.float32))

    def test_idle_muted_and_listening(self):
        s = self.svc
        chunk = np.zeros(512, np.float32)
        with mock.patch.object(s.ducker, "touch") as touch:
            s.process_chunk(chunk)
            s.listeners["a"] = 1
            s.muted = True
            s.process_chunk(chunk)
            s.muted = False
            s.vad.is_speech_detected.return_value = False
            s.process_chunk(chunk)
            touch.assert_not_called()
            s.vad.is_speech_detected.return_value = True
            s.process_chunk(chunk)
            touch.assert_called_once_with("user_vad", ttl_s=.2)
            s.listeners.clear()
            s.last_listen = time.time()
            s.process_chunk(chunk)
            self.assertEqual(touch.call_count, 2)

    def test_idle_opt_in(self):
        s = self.svc
        with mock.patch.dict(os.environ, {"AV_MEDIA_DUCK_IDLE": "1", "AV_MEDIA_DUCK": "1"}):
            s.ducker = md.MediaDucker(backend=md.NoopAudioDucker())
        s.process_chunk(np.zeros(512, np.float32))
        self.assertEqual(s.state()["media_duck"]["reasons"], ["user_vad"])

    def test_ptt_repeat_and_say_release_even_on_failure(self):
        s = self.svc
        s.control("ptt_down")
        self.assertEqual(s.control("ptt_down")["media_duck"]["reasons"], ["ptt"])
        self.assertEqual(s.control("ptt_up")["media_duck"]["reasons"], [])
        observed = []
        s.player.push.side_effect = lambda x: observed.append(s.state()["media_duck"]["reasons"])
        s.say("a", "你好")
        self.assertEqual(observed, [["agent_say"]])
        s.player.push.side_effect = RuntimeError("playback failed")
        with self.assertRaises(RuntimeError):
            s.say("a", "出错")
        self.assertEqual(s.state()["media_duck"]["reasons"], [])

    def test_http_control_and_state(self):
        def request(value=None):
            method = "GET /state" if value is None else "POST /control"
            body = b"" if value is None else json.dumps(dict(action="media_duck", value=value)).encode()
            headers = f"{method} HTTP/1.0\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            response = io.BytesIO()
            sock = SimpleNamespace(makefile=lambda *_: io.BytesIO(headers + body), sendall=response.write)
            server.make_handler(self.svc)(sock, ("127.0.0.1", 0), None)
            head, data = response.getvalue().split(b"\r\n\r\n", 1)
            self.assertIn(b"200 OK", head)
            return json.loads(data)

        volume = request()["volume"]
        self.assertFalse(request("off")["media_duck"]["enabled"])
        self.assertTrue(request("on")["media_duck"]["enabled"])
        for mode in ("mute", "pause", "duck"):
            self.assertEqual(request(mode)["media_duck"]["mode"], mode)
        cfg = request(dict(enabled=True, mode="mute", level=.42))["media_duck"]
        self.assertEqual((cfg["mode"], cfg["level"]), ("mute", .42))
        for invalid in ("invalid", {"enabled": "invalid"}, {"level": None}, {"mode": "oops"}):
            self.assertIn("error", request(invalid))
        self.assertEqual(request()["media_duck"], cfg)
        self.assertEqual(request()["volume"], volume)

    @mock.patch.object(av, "ensure_server")
    @mock.patch.object(av, "call", return_value={"media_duck": {"enabled": True}})
    @mock.patch.object(av, "out")
    def test_cli(self, out, call, ensure):
        av.main(["duck", "pause"])
        call.assert_called_with("/control", {"action": "media_duck", "value": "pause"})
        av.main(["duck", "status"])
        call.assert_called_with("/state")
        self.assertEqual(json.loads(out.call_args.args[0]), {"enabled": True})

