"""CangjieVoice 独立音量控制测试（仅缩放本应用输出，绝不改动系统主音量）。

覆盖：
1. talk.Player 实时 PCM 缩放 + [-1, 1] 限幅 + AEC 参考回传缩放后波形 + --out 录制缩放
2. server.parse_volume_value / clamp_volume / parse_voice_volume_cmd（明确忽略“电脑/系统/音乐音量”）
3. server.VoiceService /control（volume / volume_up / volume_down / volume_mute）、/state 字段、prefs.json 跨重启持久化
4. 空闲态语音/文字独立调音指令（不污染系统音量）
5. fast_chat.FastVoiceBrain 0-LLM 秒级独立调音拦截
6. GET / 悬浮窗页面包含独立音量滑块 #vol 与静音按钮 #volmute
"""
from __future__ import annotations

import os
import argparse
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
import server  # noqa: E402
import talk  # noqa: E402


class FakeVoice:
    sr = 16000
    engine_name = "matcha-zh-en"

    def say(self, text: str, speed: float) -> np.ndarray:
        return np.full(800, 0.5, np.float32)


def make_svc(directory: Path):
    a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=True, no_aec=True,
                           out="test.wav", wav="", speed=1.15, threads=1, tts="matcha-zh-en")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    svc.rec = None
    svc.voice = FakeVoice()
    svc.player = talk.Player(16000, out_path="test.wav", volume=svc.volume)
    return svc


class NoSoundDeviceTests(unittest.TestCase):
    """没接音箱或麦克风的电脑：以前语音服务一启动就崩。"""

    def test_no_speaker_still_runs_and_never_looks_busy(self):
        with mock.patch.object(talk.sd, "OutputStream", side_effect=talk.sd.PortAudioError("Error querying device -1")):
            p = talk.Player(16000)
        p.push(np.full(16000, 0.5, np.float32))
        self.assertFalse(p.busy())
        p.pause(), p.resume(), p.stop()

    def test_no_microphone_does_not_kill_the_listening_thread(self):
        with tempfile.TemporaryDirectory() as d:
            svc, told = make_svc(Path(d)), []
            svc.muted, svc.a.mic = False, None
            svc.emit = lambda kind, **k: told.append(kind)
            svc.start_asr_worker = mock.Mock(side_effect=InterruptedError)      # 走到这一步就算没死在前面
            with mock.patch.object(server.sd, "InputStream", side_effect=server.sd.PortAudioError("no device")), self.assertRaises(InterruptedError):
                svc.mic_loop()
            self.assertIn("mic_error", told)


class TestIndependentVolume(unittest.TestCase):
    def test_player_pcm_scaling_clipping_and_aec_reference(self):
        # 1) --out 离线模式缩放与限幅
        p = talk.Player(16000, out_path="x.wav", volume=0.5)
        p.push(np.full(16, 0.8, np.float32))
        self.assertAlmostEqual(float(p.rec[-1][0]), 0.4, places=5)
        p.set_volume(1.5)
        p.push(np.full(16, 0.9, np.float32))
        self.assertAlmostEqual(float(p.rec[-1][0]), 1.0, places=5)  # 限幅防爆音
        p.set_volume(0.0)
        p.push(np.full(16, 0.8, np.float32))
        self.assertAlmostEqual(float(p.rec[-1][0]), 0.0, places=5)

        # 2) 实时回调 _cb 缩放，并且 AEC on_played 拿到的是缩放后的真实播放波形
        aec_refs: list[np.ndarray] = []
        p_live = talk.Player.__new__(talk.Player)
        p_live.sr = 16000
        p_live.buf = np.full(8, 0.8, np.float32)
        p_live.lock = threading.Lock()
        p_live.on_played = lambda x: aec_refs.append(x)
        p_live.volume = 0.25
        p_live.last_audio = 0.0
        p_live.out_path = ""
        p_live.rec = []
        out = np.zeros((8, 1), np.float32)
        p_live._cb(out, 8)
        self.assertAlmostEqual(float(out[0, 0]), 0.2, places=5)
        self.assertAlmostEqual(float(aec_refs[0][0]), 0.2, places=5)

    def test_volume_parsers_and_os_audio_guard(self):
        self.assertEqual(server.parse_volume_value(0.6), 0.6)
        self.assertEqual(server.parse_volume_value(60), 0.6)
        self.assertEqual(server.parse_volume_value("45%"), 0.45)
        self.assertEqual(server.parse_volume_value("+15%", current=0.5), 0.65)
        self.assertEqual(server.parse_volume_value("-20%", current=0.1), 0.0)
        self.assertEqual(server.parse_volume_value(200), 1.5)
        self.assertIsNone(server.parse_volume_value("abc"))

        # 口语指令：仅针对 CangjieVoice 自身
        self.assertEqual(server.parse_voice_volume_cmd("把你的音量调到50%"), ("set", 0.5))
        self.assertEqual(server.parse_voice_volume_cmd("声音调到百分之三十"), None)
        self.assertEqual(server.parse_voice_volume_cmd("声音调到百分之30"), ("set", 0.3))
        self.assertEqual(server.parse_voice_volume_cmd("声音小一点"), ("delta", -server.VOLUME_STEP))
        self.assertEqual(server.parse_voice_volume_cmd("声音大一点"), ("delta", server.VOLUME_STEP))
        self.assertEqual(server.parse_voice_volume_cmd("你的声音静音"), ("set", 0.0))
        self.assertEqual(server.parse_voice_volume_cmd("恢复你的音量"), ("unmute", 0.0))
        # 明确提到电脑/系统/音乐/视频音量时不拦截
        self.assertIsNone(server.parse_voice_volume_cmd("把电脑音量调小一点"))
        self.assertIsNone(server.parse_voice_volume_cmd("系统音量调到50%"))
        self.assertIsNone(server.parse_voice_volume_cmd("把音乐声音调小一点"))

    def test_control_api_persistence_and_ui_slider(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            svc = make_svc(d)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                # GET / 包含独立音量滑块
                c.request("GET", "/")
                html = c.getresponse().read().decode("utf-8")
                self.assertIn('id="vol"', html)
                self.assertIn('id="volmute"', html)
                self.assertIn("volume_mute", html)

                # POST /control 设置 40%
                c.request("POST", "/control", body=json.dumps({"action": "volume", "value": "40%"}).encode(),
                          headers={"Content-Type": "application/json"})
                st = json.loads(c.getresponse().read().decode("utf-8"))
                self.assertEqual(st["volume"], 0.4)
                self.assertEqual(st["volume_pct"], 40)
                self.assertAlmostEqual(svc.player.volume, 0.4, places=3)

                # volume_up / volume_down / volume_mute 切换
                c.request("POST", "/control", body=json.dumps({"action": "volume_up"}).encode(),
                          headers={"Content-Type": "application/json"})
                st2 = json.loads(c.getresponse().read().decode("utf-8"))
                self.assertEqual(st2["volume_pct"], 55)

                c.request("POST", "/control", body=json.dumps({"action": "volume_mute"}).encode(),
                          headers={"Content-Type": "application/json"})
                st3 = json.loads(c.getresponse().read().decode("utf-8"))
                self.assertEqual(st3["volume_pct"], 0)

                c.request("POST", "/control", body=json.dumps({"action": "volume_mute"}).encode(),
                          headers={"Content-Type": "application/json"})
                st4 = json.loads(c.getresponse().read().decode("utf-8"))
                self.assertEqual(st4["volume_pct"], 55)

                # 持久化到 prefs.json，重启后自动恢复 55%
                svc2 = make_svc(d)
                self.assertEqual(svc2.volume, 0.55)
                self.assertEqual(svc2.state()["volume_pct"], 55)
                c.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_idle_voice_and_fast_chat_volume_shortcut(self):
        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td))
            r = svc.submit_text("把你的音量调到35%")
            svc.wait_async_idle(timeout=5)
            self.assertTrue(r["ok"])
            self.assertEqual(svc.volume, 0.35)
            self.assertIn("35", r["reply"])

        # fast_chat 0-LLM 秒级独立调音
        calls: list[tuple[str, object]] = []

        def fake_ctrl(action: str, value: object) -> dict:
            calls.append((action, value))
            return {"volume": 0.4, "volume_pct": 40}

        brain = fast_chat.FastVoiceBrain(
            fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m"),
            control_fn=fake_ctrl,
        )
        res = brain.handle_turn("音量调到40%", say_fn=lambda *_: {"queued": True})
        self.assertTrue(res["instant"])
        self.assertEqual(calls, [("volume", 0.4)])
        self.assertIn("40", res["reply"])


if __name__ == "__main__":
    unittest.main()
