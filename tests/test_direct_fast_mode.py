"""Offline tests for dual brain mode, hotwords, direct fast-brain desktop planning and docs/UI."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import subprocess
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

import av  # noqa: E402
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
import heard  # noqa: E402
import server  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import DeepSeekFlashPlanner, FakePlanner  # noqa: E402
from desktop.protocol import ExecutionMode  # noqa: E402
from settings_store import SettingsError, SettingsStore, apply_hotwords  # noqa: E402


class TestReflectionFastMode(unittest.TestCase):
    def test_instant_failure_passes_history_to_planner(self):
        from types import SimpleNamespace as NS
        failure = NS(command=NS(is_write=True), status="error", detail="missing")
        class Runner:
            def __init__(self):
                self.calls = []
            def run(self, target, mode=None, initial_history=None, use_instant=None):
                self.calls.append((initial_history, use_instant))
                if len(self.calls) == 1:
                    return NS(ok=False, results=[failure], errors=[])
                return NS(ok=True, results=[], done="已打开网站")
        runner = Runner()
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(), desktop_runner=runner)
        brain._instant_router = mock.Mock()
        brain._instant_router.route.return_value = object()
        result = brain.handle_turn("打开目标", lambda *args: {})
        self.assertIn("missing", runner.calls[1][0][0])
        self.assertIs(runner.calls[1][1], False)
        self.assertEqual(result["reply"], "打开网站了。")

    def test_recovered_report_and_prompt(self):
        from types import SimpleNamespace as NS
        from desktop.deepseek import SYSTEM_PROMPT
        failure = NS(command=NS(is_write=True), status="error", detail="missing")
        report = NS(ok=False, executed=1, results=[failure], errors=[], done="已打开网站")
        self.assertEqual(fast_chat._report_text(report, "兜底"), "已打开网站")
        for word in ("文件管理器", "网页", "文章", "反思", "同音", "语音识别", "切走", "alt+left", "cmd+[", "后退"):
            self.assertIn(word, SYSTEM_PROMPT)


class TestRequestedFastFixes(unittest.TestCase):
    def test_default_and_spoken_domains(self):
        from settings_store import default_settings
        from desktop.apps import AppIndex
        self.assertEqual(default_settings()["brain_mode"], "direct")
        index = AppIndex()
        for name, url in [("X", "https://x.com"), ("推特", "https://x.com"),
                          ("X点com", "https://x.com"), ("X点 co", "https://x.com"),
                          ("github点com", "https://github.com")]:
            with self.subTest(name=name):
                result = index.resolve(name)
                self.assertEqual((result.kind, result.target), ("url", url))

    def test_no_key_is_said_even_after_something_was_done(self):
        """真实走到的：没接模型，先让它开了计算器，再问要用模型的，它只说“这个没弄成”，不说该去接模型。"""
        from types import SimpleNamespace as NS
        for before in (False, True):
            brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="", api_key="", desktop_always=True))
            self.addCleanup(brain.close)
            hand = mock.Mock(page=None, awaiting=None, _msg_ask=None)
            hand.run.return_value = NS(ok=False, results=[], errors=[], done="", route="planner", extra=None, stopped=False)
            brain._desktop_runner, brain._runner = hand, hand if before else None      # 本机办成过一件以后，_runner 就有了
            self.assertEqual(fast_chat.NO_MODEL, brain.handle_turn("看看屏幕上有什么", lambda *a: {})["reply"])

    def test_failed_instant_falls_back(self):
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig())
        brain._instant_router = mock.Mock()
        brain._instant_router.route.return_value = object()
        brain._runner = mock.Mock()
        brain._runner.run.return_value.ok = False
        self.assertIsNone(brain._run_desktop_instant("打开X"))
        brain.close()


class TestTruthfulDirectMode(unittest.TestCase):
    def test_defaults_and_report(self):
        from types import SimpleNamespace as NS
        self.assertFalse(fast_chat.FastChatConfig().require_confirm)
        self.assertEqual(fast_chat._report_text(NS(done="已执行 1 步。"), "兜底"), "兜底")
        failed = NS(command=NS(is_write=True), status="blocked", detail="拒绝")
        report = NS(done="已发送", executed=0, results=[failed])
        self.assertNotIn("已发送", fast_chat._report_text(report, "兜底"))

    def test_feedback_routes_to_desktop(self):
        from types import SimpleNamespace as NS
        for feedback in ("没看见", "没发出去"):
            runner = mock.Mock()
            runner.run.return_value = NS(done="正在核查", results=[])
            brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(), desktop_runner=runner)
            brain._last_desktop_task = ("给小明发消息", brain.clock())
            result = brain.handle_turn(feedback, lambda *args: {})
            self.assertTrue(result["desktop"])
            self.assertIn("重新查看真实屏幕", runner.run.call_args.args[0])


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


def make_svc(directory: Path, settings_path: Path | None = None):
    a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=True, no_aec=True,
                           out="test.wav", wav="", speed=1.15, threads=1, tts="matcha-zh-en")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    svc.rec = None
    svc.voice = FakeVoice()
    svc.player = FakePlayer()
    if settings_path is not None:
        svc.settings = SettingsStore(settings_path, persist=True)
    return svc


class FakeProcess:
    created: list["FakeProcess"] = []
    wait_timeout = False

    def __init__(self, args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self._poll = None
        self.terminated = 0
        self.killed = 0
        self.waits: list[float | None] = []
        FakeProcess.created.append(self)

    def poll(self):
        return self._poll

    def terminate(self):
        self.terminated += 1
        self._poll = 0

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.wait_timeout and self.terminated and not self.killed:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return 0

    def kill(self):
        self.killed += 1
        self._poll = -9


class HotwordTests(unittest.TestCase):
    def test_longest_match_and_no_cascade(self):
        self.assertEqual(apply_hotwords("廖云和廖", {"廖": "甲", "廖云": "药灵", "药灵": "乙"}),
                         "药灵和甲")

    def test_empty_mapping(self):
        text = "原文"
        self.assertIs(apply_hotwords(text, {}), text)

    def test_save_reload_and_validation(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            store.update({"hotwords": {"廖云": "药灵"}})
            self.assertEqual(SettingsStore(path).get("hotwords"), {"廖云": "药灵"})
            for invalid in ({"": "a"}, {"a": ""}, {"x": 1}, {str(i): "a" for i in range(heard.MAX_KEEP + 1)}):
                with self.assertRaises(SettingsError):
                    store.update({"hotwords": invalid})

    def test_brain_mode_default_and_validation(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            self.assertEqual(store.get("brain_mode"), "direct")
            store.update({"brain_mode": "direct"})
            self.assertEqual(SettingsStore(path).get("brain_mode"), "direct")
            with self.assertRaises(SettingsError):
                store.update({"brain_mode": "other"})

    def test_asr_flow_applies_hotwords_and_reloads_settings(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            td = Path(directory)
            cfg = td / "settings.json"
            svc = make_svc(td, settings_path=cfg)
            # 另一个进程/命令行写入热词后，ASR 流程会 reload 并立刻生效
            SettingsStore(cfg, persist=True).update({"hotwords": {"廖云": "药灵"}, "attention": "everything"})     # 这里只测热词，不挑话
            svc.listeners["CangjieVoice"] = 1
            svc.last_listen = time.time()
            seg = np.full(4000, 0.2, np.float32)
            with mock.patch.object(server.engine, "transcribe", return_value="廖云，帮我看看"):
                svc.got_speech(seg, 0.2)
            self.assertEqual(svc._direct_utter.get_nowait()[1], "药灵，帮我看看")

    def test_av_hotword_cli_add_list_remove(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            cfg = Path(directory) / "settings.json"
            with mock.patch.dict(os.environ, {"AV_CONFIG_PATH": str(cfg)}):
                with mock.patch.object(av, "out"):
                    av.main(["hotword", "add", "廖云", "药灵"])
                self.assertEqual(SettingsStore(cfg).get("hotwords"), {"廖云": "药灵"})
                with mock.patch.object(av, "out") as fake_out:
                    av.main(["hotword", "list"])
                self.assertEqual(json.loads(fake_out.call_args[0][0]), {"廖云": "药灵"})
                with mock.patch.object(av, "out"):
                    av.main(["hotword", "remove", "廖云"])
                self.assertEqual(SettingsStore(cfg).get("hotwords"), {})


class BrainModeServerTests(unittest.TestCase):
    def test_server_source_has_no_forbidden_word(self):
        src = (ROOT / "server.py").read_text(encoding="utf-8").lower()
        self.assertNotIn("desktop", src)

    def test_state_and_control_brain_mode_managed_process(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            td = Path(directory)
            cfg = td / "settings.json"
            svc = make_svc(td, settings_path=cfg)
            self.assertEqual(svc.state()["brain_mode"], "direct")

            FakeProcess.created = []
            FakeProcess.wait_timeout = False
            with mock.patch("server.subprocess.Popen", side_effect=FakeProcess):
                r1 = svc.control("brain_mode", "direct")
                self.assertEqual(r1["brain_mode"], "direct")
                self.assertEqual(SettingsStore(cfg).get("brain_mode"), "direct")
                self.assertEqual(len(FakeProcess.created), 1)
                proc = FakeProcess.created[0]
                self.assertEqual(proc.args[0], sys.executable)
                self.assertTrue(str(proc.args[1]).endswith("fast_chat.py"))
                self.assertEqual(list(proc.args[2:4]), ["--agent", "CangjieVoice"])
                if sys.platform == "win32":
                    self.assertEqual(proc.kwargs.get("creationflags"), subprocess.CREATE_NO_WINDOW)

                # 已运行时不重复拉起
                svc.control("brain_mode", "direct")
                self.assertEqual(len(FakeProcess.created), 1)

                r2 = svc.control("brain_mode", "external")
                self.assertEqual(r2["brain_mode"], "external")
                self.assertEqual(SettingsStore(cfg).get("brain_mode"), "external")
                self.assertEqual(proc.terminated, 1)
                self.assertGreaterEqual(len(proc.waits), 1)
                self.assertIsNone(svc._brain_process)

            # invalid value rejected
            bad = svc.control("brain_mode", "weird")
            self.assertIn("error", bad)

    def test_non_windows_does_not_pass_creationflags(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            td = Path(directory)
            svc = make_svc(td, settings_path=td / "settings.json")
            FakeProcess.created = []
            FakeProcess.wait_timeout = False
            with mock.patch("server.sys.platform", "linux"), \
                    mock.patch("server.subprocess.Popen", side_effect=FakeProcess):
                svc.control("brain_mode", "direct")
                self.assertEqual(len(FakeProcess.created), 1)
                self.assertNotIn("creationflags", FakeProcess.created[0].kwargs)
                svc.control("brain_mode", "external")

    def test_terminate_kill_fallback(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            td = Path(directory)
            svc = make_svc(td, settings_path=td / "settings.json")
            FakeProcess.created = []
            FakeProcess.wait_timeout = True
            with mock.patch("server.subprocess.Popen", side_effect=FakeProcess):
                svc.control("brain_mode", "direct")
                proc = FakeProcess.created[0]
                svc.control("brain_mode", "external")
                self.assertEqual(proc.terminated, 1)
                self.assertEqual(proc.killed, 1)
                self.assertEqual(len(proc.waits), 2)

    def test_patch_settings_brain_mode_and_hotwords(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            td = Path(directory)
            cfg = td / "settings.json"
            svc = make_svc(td, settings_path=cfg)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                body = json.dumps({"brain_mode": "direct", "hotwords": {"廖云": "药灵"}, "preferences": {"hide_ring": True}}, ensure_ascii=False).encode("utf-8")
                c.request("PATCH", "/api/settings", body=body, headers={"Content-Type": "application/json"})
                r = c.getresponse()
                data = json.loads(r.read().decode("utf-8"))
                self.assertEqual(r.status, 200)
                self.assertTrue(data.get("ok"))
                c.close()
            finally:
                srv.shutdown()
                srv.server_close()
            loaded = SettingsStore(cfg)
            self.assertEqual(loaded.get("brain_mode"), "direct")
            self.assertEqual(loaded.get("hotwords"), {"廖云": "药灵"})
            state = svc.state()
            self.assertEqual(state["brain_mode"], "direct")
            self.assertIs(state["hide_ring"], True)      # 界面马上知道圆环要藏，不用重开


class DocsAndUiTests(unittest.TestCase):
    FILES = ["app/ui/index.html", "app/ui/settings.html", "README.zh-CN.md", "skill/agent-voice/SKILL.md"]

    def test_mode_names_present_without_parenthetical_annotation(self):
        for rel in self.FILES:
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(file=rel):
                self.assertIn("极速直连模式", text)
                self.assertIn("外部 Agent 模式", text)
                self.assertNotIn("外部 Agent 模式（", text)

    def test_ui_and_docs_hotword_and_control_hooks(self):
        index = (ROOT / "app/ui/index.html").read_text(encoding="utf-8")
        self.assertIn('post("brain_mode"', index)
        self.assertIn("st.brain_mode", index)
        settings = (ROOT / "app/ui/settings.html").read_text(encoding="utf-8")
        self.assertIn("语音热词/人名纠偏", settings)
        self.assertIn('method: "PATCH"', settings)
        self.assertIn("parseHotwords", settings)
        for rel in ("README.zh-CN.md", "skill/agent-voice/SKILL.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("语音热词/人名纠偏", text)
            self.assertIn("av hotword", text)


class DirectBrainDesktopTests(unittest.TestCase):
    def test_is_desktop_task_classification(self):
        positives = [
            "打开企业微信，向药灵发送一条消息，说今天天气怎么样",
            "点一下屏幕右上角的设置",
            "把文件夹里的图片传上去",
            "帮我看看当前屏幕上有什么",
        ]
        negatives = ["今天周几", "解释一下快速排序", "今天天气怎么样", "讲个笑话", "什么是量子力学"]
        for text in positives:
            with self.subTest(text=text):
                self.assertTrue(fast_chat.is_desktop_task(text))
        for text in negatives:
            with self.subTest(text=text):
                self.assertFalse(fast_chat.is_desktop_task(text))

    def test_tier2_planner_reuses_config_and_transport(self):
        cfg = fast_chat.FastChatConfig(base_url="https://example.test/v1", api_key="demo-key",
                                       model="deepseek-v4.1-flash-1214", thinking="off")
        brain = fast_chat.FastVoiceBrain(cfg)
        planner = brain._build_desktop_planner()
        self.assertIsInstance(planner, DeepSeekFlashPlanner)
        self.assertEqual(planner.config.base_url, "https://example.test/v1")
        self.assertEqual(planner.config.api_key, "demo-key")
        self.assertEqual(planner.config.model, "deepseek-v4.1-flash-1214")
        self.assertEqual(planner.config.thinking, "disabled")
        self.assertTrue(planner.config.annotate_som)
        self.assertEqual(planner.coordinate_space, "norm1000")
        self.assertIs(planner.transport, brain.transport)
        brain.close()

    def test_tier2_ack_first_then_streaming_desktop_dsl_result(self):
        cfg = fast_chat.FastChatConfig(base_url="https://example.test/v1", api_key="k", model="m",
                                       desktop_mode="drive", speak_ack=True)
        events: list[tuple] = []

        class Report:
            def summary(self):
                return "已经帮你发出消息了。"

        class Runner:
            def __init__(self):
                self.calls = []

            def run(self, text, mode=None):
                events.append(("runner", text, mode))
                return Report()

        runner = Runner()
        brain = fast_chat.FastVoiceBrain(cfg, desktop_runner=runner, desktop_planner=object())

        def say_fn(text, wait, record):
            events.append(("say", text, wait, record))
            return {"ok": True}

        recorded: list[str] = []
        result = brain.handle_turn("打开企业微信，向药灵发送一条消息，说今天天气怎么样",
                                   say_fn=say_fn, record_fn=recorded.append)
        self.assertEqual(events[0], ("say", "好，马上处理。", False, False))
        self.assertEqual(events[1][0], "runner")
        self.assertEqual(events[1][1], "打开企业微信，向药灵发送一条消息，说今天天气怎么样")
        self.assertEqual(events[1][2], ExecutionMode.DRIVE)
        self.assertEqual(events[2], ("say", "已经帮你发出消息了。", False, False))
        self.assertTrue(result.get("desktop"))
        self.assertFalse(result["instant"])
        self.assertEqual(recorded, ["已经帮你发出消息了。"])
        self.assertEqual(brain.history[-1], {"role": "assistant", "content": "已经帮你发出消息了。"})

    def test_on_clause_callback_used_for_ack(self):
        cfg = fast_chat.FastChatConfig(base_url="https://example.test/v1", api_key="k", model="m", speak_ack=True)
        events: list[tuple] = []

        class Runner:
            def run(self, text, mode=None):
                class R:
                    def summary(self):
                        return "好了。"

                return R()

        brain = fast_chat.FastVoiceBrain(cfg, desktop_runner=Runner())
        result = brain.handle_turn(
            "点一下屏幕右上角的设置",
            say_fn=lambda t, w, r: events.append(("say", t)) or {},
            on_clause=lambda t: events.append(("clause", t)),
        )
        self.assertEqual(events[0], ("clause", "好，马上处理。"))
        self.assertEqual(result["clauses"], ["好，马上处理。", "好了。"])

    def test_default_no_ack(self):
        from types import SimpleNamespace
        cfg = fast_chat.FastChatConfig()
        self.assertFalse(cfg.speak_ack)
        runner = mock.Mock()
        runner.run.return_value = SimpleNamespace(ok=True, results=[], done="好了。")
        brain = fast_chat.FastVoiceBrain(cfg, desktop_runner=runner)
        spoken = []
        result = brain.handle_turn("点一下屏幕右上角的设置", lambda t, w, r: spoken.append(t))
        self.assertEqual(spoken, [result["reply"]])
        self.assertEqual(result["clauses"], [result["reply"]])
        self.assertNotIn("好，马上处理。", spoken)

    def test_som_changes_image(self):
        import base64
        from desktop.backends.base import decode_png_rgb
        from desktop.deepseek import build_messages, SYSTEM_PROMPT, PlanRequest
        backend = FakeBackend()
        frame = backend.capture()
        elements = backend.elements(frame)
        req = PlanRequest(task="点击", frame=frame, elements=elements)
        def pixels(annotate):
            content = build_messages(req, elements=elements, annotate=annotate)[1]["content"]
            return decode_png_rgb(base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1]))
        self.assertTrue(np.any(pixels(True) != pixels(False)))
        self.assertIn("ctrl+shift+a", SYSTEM_PROMPT)

    def test_instant_report_summary_method_is_serializable_string(self):
        cfg = fast_chat.FastChatConfig(base_url="https://example.test/v1", api_key="k", model="m")

        class Report:
            def summary(self):
                return "已经打开计算器了。"

        class Runner:
            def run(self, text, mode=None):
                return Report()

        class Router:
            def route(self, text, plat):
                return object()

        brain = fast_chat.FastVoiceBrain(cfg)
        brain._runner = Runner()
        brain._instant_router = Router()
        out = brain._run_desktop_instant("随便来一下")
        self.assertIsInstance(out, str)
        self.assertEqual(out, "已经打开计算器了。")
        self.assertEqual(json.loads(json.dumps(out, ensure_ascii=False)), "已经打开计算器了。")
        brain.close()

    def test_friendly_error_maps_404_model_error(self):
        msg = fast_chat._friendly_error(RuntimeError("HTTP 404 Model not exist"))
        self.assertEqual(msg, "模型名不存在，请在设置页检查模型名称。")
        self.assertNotIn("刚才网络卡了一下", msg)
        self.assertEqual(fast_chat._friendly_error(RuntimeError("HTTP 401 Unauthorized")),
                         "模型的密钥不对，或者过期了，去设置里重新填一下。")
        self.assertEqual(fast_chat._friendly_error(RuntimeError("HTTP 429 rate limit")),
                         "模型那边太忙了，等一分钟再说。")
        self.assertEqual(fast_chat._friendly_error(TimeoutError("timed out")), "刚才网络卡了一下，你再说一遍。")
        self.assertEqual(fast_chat._friendly_error(ValueError("boom")), "刚才处理出了点小问题，详情已记在日志里。")

    def test_voice_confirm_blocks_and_allows_high_risk_action(self):
        cfg = fast_chat.FastChatConfig(base_url="https://example.test/v1", api_key="k", model="m",
                                       desktop_mode="drive")
        asked = []

        def confirm_false(cmd, reason):
            asked.append(reason)
            return False

        brain = fast_chat.FastVoiceBrain(
            cfg,
            desktop_planner=FakePlanner(responses={"删": "click #3\ndone\n"}),
            confirm_fn=confirm_false,
        )
        with mock.patch("desktop.backends.create_backend", return_value=FakeBackend()):
            runner = brain._get_desktop_runner()
            self.assertIs(runner.confirm, confirm_false)
            rep = runner.run("删", mode=ExecutionMode.DRIVE)
        self.assertTrue(asked)
        self.assertEqual(rep.results[0].status, "blocked")
        self.assertEqual(runner.backend.log, [])

        asked2 = []

        def confirm_true(cmd, reason):
            asked2.append(reason)
            return True

        brain2 = fast_chat.FastVoiceBrain(
            cfg,
            desktop_planner=FakePlanner(responses={"删": "click #3\ndone\n"}),
            confirm_fn=confirm_true,
        )
        with mock.patch("desktop.backends.create_backend", return_value=FakeBackend()):
            runner2 = brain2._get_desktop_runner()
            rep2 = runner2.run("删", mode=ExecutionMode.DRIVE)
        self.assertTrue(asked2)
        self.assertEqual(rep2.results[0].status, "executed")
        self.assertTrue(any(entry.startswith("drive:click") for entry in runner2.backend.log))


if __name__ == "__main__":
    unittest.main()

class DirectIsolationRegression(unittest.TestCase):
    def test_direct_ack_suppressed_and_vad_ducks_and_interrupt_drains_queue(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            svc = make_svc(Path(directory))
            svc.settings.update({"brain_mode": "direct"})
            svc._brain_process = FakeProcess([])
            with mock.patch.object(svc, "_ack_conf") as conf:
                svc._arm_think_ack("agent", "a sufficiently long phrase")
                conf.assert_not_called()
            svc.a.out = ""
            svc.vad = mock.Mock()
            svc.vad.is_speech_detected.return_value = True
            svc.vad.empty.return_value = True
            svc.last_listen = 0
            svc.ducker = mock.Mock()
            svc.ducker.config.idle = False
            svc.process_chunk(np.zeros(512, np.float32), now=1)
            svc.ducker.touch.assert_called_with("user_vad", ttl_s=0.2)
            svc.say_queue.put(("agent", "queued"))
            svc.async_pending = 1
            svc.trigger_interrupt()
            self.assertTrue(svc.say_queue.empty())
            self.assertEqual(svc.async_pending, 0)

    def test_competing_listeners_and_switch(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            svc = make_svc(Path(directory))
            svc.settings.update({"brain_mode": "direct"})
            svc._brain_process = FakeProcess([])
            result = {}
            t = threading.Thread(target=lambda: result.setdefault("external", svc.listen("opencode", 0.4)))
            t.start()
            for i in range(3):
                svc.submit_text(str(i), interrupt=False)
                self.assertEqual(svc.listen("CangjieVoice", 0.2), str(i))
            t.join()
            self.assertIsNone(result["external"])
            svc.set_brain_mode("external")
            svc.submit_text("外部", interrupt=False)
            self.assertEqual(svc.listen("opencode", 0.2), "外部")

    def test_intent_and_report(self):
        self.assertTrue(fast_chat.is_desktop_task("向2月玲发个消息说你好吗？"))
        report = type("Report", (), {"done": "好了，已执行 2 步（L3 快路径）第三级规划", "ok": True})()
        self.assertEqual(fast_chat._report_text(report, "完成"), "好了")

    def test_compound_bypasses_router(self):
        runner = mock.Mock()
        runner.router = object()
        runner.run.return_value = type("Report", (), {"done": "完成", "ok": True})()
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(), desktop_runner=runner)
        text = "帮我打开企业微信，向药灵发个消息，你好"
        brain.handle_turn(text, lambda *args: {})
        runner.run.assert_called_once()
        self.assertEqual(runner.run.call_args.args[0], text)

    def test_runner_configuration(self):
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig())
        with mock.patch("desktop.backends.create_backend", return_value=FakeBackend()), mock.patch("desktop.runner.DesktopRunner") as factory:
            brain._get_desktop_runner()
        self.assertEqual(factory.call_args.kwargs["max_rounds"], 20)
        self.assertEqual(factory.call_args.kwargs["input_guard_ms"], 0)
        self.assertEqual(factory.call_args.kwargs["text_first"], "page")

    def test_default_routes_unmatched_utterances_with_screenshot(self):
        cfg = fast_chat.FastChatConfig()
        self.assertIs(cfg.desktop_always, True)
        for utterance in ("大李子那个", "给我弄一下右边那个蓝色的小方块", "今天周几"):
            with self.subTest(utterance=utterance):
                planner = FakePlanner(responses=['done "收到。"\n'])
                brain = fast_chat.FastVoiceBrain(cfg, desktop_planner=planner)
                self.addCleanup(brain.close)
                with mock.patch("desktop.backends.create_backend", return_value=FakeBackend()), \
                     mock.patch.object(brain, "stream_deltas") as text_chat:
                    result = brain.handle_turn(utterance, lambda *args: {})
                text_chat.assert_not_called()
                self.assertIs(result["desktop"], True)
                self.assertEqual(result["reply"], "收到。")
                self.assertEqual(len(planner.requests), 1)
                self.assertEqual(planner.requests[0].task, utterance)
                self.assertGreater(planner.requests[0].frame.width, 0)
                self.assertIsNot(planner.requests[0].vision, False)

    def test_hello_after_desktop_task_keeps_context(self):
        now = [10.0]
        runner = mock.Mock()
        runner.run.return_value = type("Report", (), {"done": "收到。"})()
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(), desktop_runner=runner, clock=lambda: now[0])
        self.addCleanup(brain.close)
        say = mock.Mock()
        brain.handle_turn("给云梦晓发消息", say)
        now[0] += 5
        result = brain.handle_turn("你好", say)
        self.assertIs(result["desktop"], True)
        self.assertNotIn("我在，你说。", result["clauses"])
        self.assertEqual(runner.run.call_count, 2)
        target = runner.run.call_args.args[0]
        self.assertIn("给云梦晓发消息", target)
        self.assertTrue(target.endswith("当前用户要求：你好"))
        now[0] += 90
        brain.handle_turn("没看见", say)
        target = runner.run.call_args.args[0]
        self.assertIn("给云梦晓发消息；你好", target)
        self.assertEqual(target.count("近期用户原话"), 1)
        now[0] += 121
        self.assertEqual(brain.handle_turn("你好", say)["reply"], "我在，你说。")
        self.assertEqual(runner.run.call_count, 3)

    def test_video_intent_and_image_config(self):
        for text in ("我想刷大李子，切切你在首页的这个视频", "我就要看这个第一个视频", "帮我点开第二个视频", "全屏播放"):
            self.assertTrue(fast_chat.is_desktop_task(text), text)
        for text in ("今天周几", "解释一下快速排序", "今天天气怎么样", "讲个笑话", "什么是量子力学"):
            self.assertFalse(fast_chat.is_desktop_task(text), text)
        cfg = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig())._build_desktop_planner().config
        self.assertEqual((cfg.image_format, cfg.max_image_side), ("auto", 1800))

    def test_alive_direct_brain_accepts_input(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            svc = make_svc(Path(directory))
            svc.settings.update({"brain_mode": "direct"})
            svc._brain_process = FakeProcess([])
            self.assertEqual(svc.state()["state"], "thinking")
            with mock.patch.object(server.engine, "transcribe", return_value="打开视频"):
                svc.got_speech(np.full(4000, 0.2, np.float32), 0.2)
            self.assertEqual(svc._direct_utter.get_nowait()[1], "打开视频")
            self.assertTrue(svc.submit_text("继续", interrupt=False)["queued"])
