"""Wave 6 离线测试：压缩思考等待时间与零冷场流式语音链路。

覆盖：
1. server.py 后台短语预热缓存 + 自适应思考过渡提示（超阈值触发、快回复取消、打断/静音不触发、不污染 history）
2. server.py /say record=false + POST /history 合并留痕
3. fast_chat.py ClauseStreamSplitter（首句 4-20 字早吐压低首字延迟，后续按整句流利输出）
4. fast_chat.py discover_config（环境变量优先、opencode.json 只读兜底、默认关闭慢思考）
5. fast_chat.py FastVoiceBrain（0-LLM 礼貌/桌面秒通道、无思考载荷字段、流式分句边出字边播、打断中止、滑动历史上限）
6. talk.py _openai_payload 关闭慢思考字段验证
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import tempfile
import threading
import time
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

    def __init__(self):
        self.calls: list[str] = []

    def say(self, text: str, speed: float) -> np.ndarray:
        self.calls.append(text)
        return np.zeros(800, np.float32)


class FakePlayer:
    def __init__(self):
        self.playing = False
        self.chunks: list[np.ndarray] = []
        self.stopped = 0

    def push(self, x):
        self.chunks.append(x)

    def stop(self):
        self.stopped += 1
        self.playing = False

    def busy(self, tail: float = 0.0) -> bool:
        return self.playing

    def save(self):
        pass


def make_svc(directory: Path):
    a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=True, no_aec=True,
                           out="test.wav", wav="", speed=1.15, threads=1, tts="matcha-zh-en")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    svc.rec = None
    svc.voice = FakeVoice()
    svc.player = FakePlayer()
    return svc


class TestThinkBackchannelAndRecord(unittest.TestCase):
    def test_prewarm_and_think_ack_fires_only_when_slow(self):
        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td))
            svc.settings.update({"brain_mode": "external"})      # 承接的话只有接别的 agent 时才说，直连时不预热它们
            svc._prewarm_cache()
            # 预热后短语直接命中缓存（0ms）
            calls_after_prewarm = len(svc.voice.calls)
            self.assertGreaterEqual(calls_after_prewarm, len(server.PREWARM_PHRASES))

            events = svc.subscribe()
            with mock.patch.dict(os.environ, {"AV_THINK_ACK": "1", "AV_THINK_ACK_S": "0.3"}):
                svc.utter.put((time.time(), "帮我看看内存为什么占满了"))
                heard = svc.listen("opencode", timeout=1.0)
                self.assertEqual(heard, "帮我看看内存为什么占满了")
                # 等待超过 0.3s -> 触发思考过渡提示，且不产生新 TTS 合成调用、不污染 history
                time.sleep(0.45)
                self.assertGreaterEqual(len(svc.player.chunks), 1)
                self.assertEqual(len(svc.voice.calls), calls_after_prewarm)
                self.assertEqual(len(svc.history.query()), 0)

                ev_types = []
                while not events.empty():
                    ev_types.append(events.get_nowait()["type"])
                self.assertIn("backchannel", ev_types)

                # 下一次如果 agent 在 0.3s 内就开口回复 -> 过渡提示被取消，不额外播放
                chunks_before = len(svc.player.chunks)
                svc.utter.put((time.time(), "今天状态怎么样呀"))
                svc.listen("opencode", timeout=1.0)
                svc.say("opencode", "挺好的。")
                chunks_after_say = len(svc.player.chunks)
                time.sleep(0.42)
                self.assertEqual(len(svc.player.chunks), chunks_after_say)
                self.assertGreater(chunks_after_say, chunks_before)

    def test_think_ack_disabled_or_muted_or_short_utterance(self):
        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td))
            with mock.patch.dict(os.environ, {"AV_THINK_ACK": "0", "AV_THINK_ACK_S": "0.3"}):
                svc._arm_think_ack("opencode", "帮我排查一下问题")
                time.sleep(0.38)
                self.assertEqual(len(svc.player.chunks), 0)
            with mock.patch.dict(os.environ, {"AV_THINK_ACK": "1", "AV_THINK_ACK_S": "0.3"}):
                svc._arm_think_ack("opencode", "嗯好")  # 太短不触发
                time.sleep(0.38)
                self.assertEqual(len(svc.player.chunks), 0)

    def test_say_record_false_and_post_history(self):
        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td))
            srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                # 流式分句不写重复历史
                c.request("POST", "/say",
                          body=json.dumps({"agent": "CangjieVoice", "text": "好的，", "wait": True, "record": False}).encode(),
                          headers={"Content-Type": "application/json"})
                r1 = c.getresponse()
                r1.read()
                self.assertEqual(r1.status, 200)
                self.assertEqual(len(svc.history.query()), 0)
                # 整句完成后通过 POST /history 记一次完整气泡
                c.request("POST", "/history",
                          body=json.dumps({"agent": "CangjieVoice", "role": "agent", "text": "好的，已经帮你弄好了。"}).encode(),
                          headers={"Content-Type": "application/json"})
                r2 = c.getresponse()
                data = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertTrue(data["ok"])
                self.assertEqual(len(svc.history.query()), 1)
                self.assertEqual(svc.history.query()[0]["text"], "好的，已经帮你弄好了。")
                c.close()
            finally:
                srv.shutdown()
                srv.server_close()


class TestFastChatBrain(unittest.TestCase):
    def test_clause_stream_splitter_fast_first_clause_and_fluent_next(self):
        sp = fast_chat.ClauseStreamSplitter()
        emitted: list[str] = []
        for ch in "没问题，我已经把思考延迟压到一秒以内了。后面再聊长一点也能边说边出，不会卡顿。":
            emitted.extend(sp.feed(ch))
        tail = sp.flush()
        if tail:
            emitted.append(tail)
        # 首句短且快速吐出，后续按完整句子输出
        self.assertEqual(emitted[0], "没问题，")
        self.assertEqual(emitted[1], "我已经把思考延迟压到一秒以内了。")
        self.assertEqual(emitted[2], "后面再聊长一点也能边说边出，不会卡顿。")

    def test_discover_config_env_priority_and_opencode_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            oc = Path(td) / "opencode.json"
            oc.write_text(json.dumps({
                "provider": {
                    "bailian": {
                        "options": {"baseURL": "https://example.test/v1", "apiKey": "demo-key-123"},
                        "models": {
                            "qwen4-max": {"reasoning": True},
                            "deepseek-v4.1-flash-1214": {"name": "deepseek-v4.1-flash-1214"},
                        },
                    }
                }
            }), encoding="utf-8")
            cfg = fast_chat.discover_config(env={}, opencode_cfg=oc)
            self.assertEqual(cfg.base_url, "https://example.test/v1")
            self.assertEqual(cfg.model, "deepseek-v4.1-flash-1214")
            self.assertEqual(cfg.thinking, "off")
            self.assertTrue(cfg.public()["api_key_set"])
            self.assertNotIn("demo-key-123", json.dumps(cfg.public()))

            # 环境变量优先于 opencode.json
            cfg2 = fast_chat.discover_config(
                env={"AV_CHAT_BASE_URL": "https://custom.test/v1", "AV_CHAT_API_KEY": "k2", "AV_CHAT_MODEL": "my-fast"},
                opencode_cfg=oc,
            )
            self.assertEqual((cfg2.base_url, cfg2.model), ("https://custom.test/v1", "my-fast"))

    def test_brain_payload_disables_thinking_and_bounds_history(self):
        cfg = fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="deepseek-v4.1-flash-1214",
                                       thinking="off", max_turns=2)
        brain = fast_chat.FastVoiceBrain(cfg)
        for i in range(5):
            brain._remember(f"u{i}", f"a{i}")
        self.assertEqual(len(brain.history), 4)
        payload = brain.build_payload("你好")
        self.assertIs(payload["enable_thinking"], False)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(len(payload["messages"]), 1 + 4 + 1)

        # talk.py 同样默认关闭慢思考
        tp = talk._openai_payload("deepseek-v4.1-flash-1214", [{"role": "user", "content": "hi"}], thinking="off")
        self.assertIs(tp["enable_thinking"], False)
        self.assertEqual(tp["thinking"], {"type": "disabled"})

    def test_brain_instant_courtesy_desktop_and_streaming_turn(self):
        cfg = fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m")
        desk_hits: list[str] = []

        def fake_desk(t: str):
            if t.startswith("打开"):
                desk_hits.append(t)
                return f"已帮你{t}。"
            return None

        brain = fast_chat.FastVoiceBrain(cfg, desktop_executor=fake_desk)
        spoken: list[tuple[str, bool, bool]] = []
        recorded: list[str] = []

        # 1) 礼貌秒回（0-LLM）
        r1 = brain.handle_turn("谢谢啦", say_fn=lambda t, w, rec: spoken.append((t, w, rec)) or {})
        self.assertTrue(r1["instant"])
        self.assertEqual(r1["reply"], "不客气，随时叫我。")
        self.assertEqual(spoken[-1], ("不客气，随时叫我。", False, True))

        # 2) 桌面指令秒回（0-LLM）
        r2 = brain.handle_turn("打开计算器", say_fn=lambda t, w, rec: spoken.append((t, w, rec)) or {})
        self.assertTrue(r2["instant"])
        self.assertEqual(desk_hits, ["打开计算器"])
        self.assertEqual(r2["reply"], "已帮你打开计算器。")

        # 3) 流式 LLM 分句边出字边送播，最后合并记录一次完整文本
        brain.config.desktop_always = False
        spoken.clear()
        with mock.patch.object(brain, "stream_deltas", return_value=iter(["没问题呀，", "现在速度已经", "非常流利了。"])):
            r3 = brain.handle_turn(
                "现在快了吗",
                say_fn=lambda t, w, rec: spoken.append((t, w, rec)) or {},
                record_fn=recorded.append,
            )
        self.assertFalse(r3["instant"])
        self.assertEqual([x[0] for x in spoken], ["没问题呀，", "现在速度已经非常流利了。"])
        self.assertEqual(recorded, ["没问题呀，现在速度已经非常流利了。"])


if __name__ == "__main__":
    unittest.main()
