"""本地配置中心（settings_store）+ AI 实时拟人承接（smart_ack）+ server.py 配置后台接口 离线测试。

全部用内存 / 临时目录配置和 mock 传输层，绝不读写用户真实的 %APPDATA%\\AgentVoice\\config.json，也不联网。
测试里出现的密钥都是假的占位串。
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
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
import server  # noqa: E402
import settings_store as ss  # noqa: E402
import smart_ack as sa  # noqa: E402

FAKE_KEY = "sk-fake0123456789abcdefWXYZ"
FAKE_KEY2 = "sk-other9876543210zyxwvu5678"


# ------------------------------------------------------------------ 公共替身

class FakeResp:
    def __init__(self, payload):
        self._b = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.finished = False

    def read(self, *a):
        return self._b

    def finish(self, drain=True):
        self.finished = True


class FakeTransport:
    """模拟 KeepAliveTransport.post：记录请求，可延迟 / 抛错 / 自定义回复。"""

    def __init__(self, reply="好，帮你瞅瞅内存", delay=0.0, exc=None, wire="openai_chat"):
        self.reply, self.delay, self.exc, self.wire = reply, delay, exc, wire
        self.calls: list[dict] = []

    def post(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(body.decode("utf-8")), "headers": dict(headers),
                           "timeout": timeout})
        if self.delay:
            time.sleep(self.delay)
        if self.exc is not None:
            raise self.exc
        if self.wire == "anthropic":
            return FakeResp({"content": [{"type": "text", "text": self.reply}]})
        return FakeResp({"choices": [{"message": {"role": "assistant", "content": self.reply}}]})


class FakeModelTransport:
    """模拟模型列表 GET + 单模型探活 POST，记录全部请求。"""

    def __init__(self, models_payload=None, models_exc=None, reply="ok", post_exc=None):
        self.models_payload = models_payload
        self.models_exc = models_exc
        self.reply = reply
        self.post_exc = post_exc
        self.get_calls: list[dict] = []
        self.post_calls: list[dict] = []

    def get(self, url, headers, timeout):
        self.get_calls.append({"url": url, "headers": dict(headers), "timeout": timeout})
        if self.models_exc is not None:
            raise self.models_exc
        return FakeResp(self.models_payload)

    def post(self, url, body, headers, timeout):
        self.post_calls.append({"url": url, "body": json.loads(body.decode("utf-8")), "headers": dict(headers),
                                "timeout": timeout})
        if self.post_exc is not None:
            raise self.post_exc
        return FakeResp({"choices": [{"message": {"role": "assistant", "content": self.reply}}]})


class FakeVoice:
    sr = 16000
    engine_name = "fake"

    def __init__(self):
        self.calls: list[str] = []

    def say(self, text, speed):
        self.calls.append(text)
        return np.zeros(400, np.float32)


class FakePlayer:
    def __init__(self):
        self.chunks = []

    def push(self, x):
        self.chunks.append(x)

    def stop(self):
        pass

    def busy(self, tail=0.0):
        return False

    def save(self):
        pass

    def set_volume(self, v):
        self.volume = v


def make_svc(directory: Path):
    a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=True, no_aec=True,
                           out="test.wav", wav="", speed=1.15, threads=1, tts="fake")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    svc.rec = None
    svc.voice = FakeVoice()
    svc.player = FakePlayer()
    return svc


def drain(q) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith(("AV_THINK_ACK", "AV_CHAT_", "DEEPSEEK_",
                                                                      "OPENAI_", "AV_CONFIG"))}


# ================================================================== SettingsStore

class TestSettingsStore(unittest.TestCase):
    def test_platform_paths(self):
        home = Path("/home/u")
        self.assertEqual(ss.default_config_path({"AV_CONFIG_PATH": "/x/my.json"}, "win32", home), Path("/x/my.json"))
        self.assertEqual(ss.default_config_path({"AV_CONFIG_DIR": "/cfg"}, "linux", home), Path("/cfg/config.json"))
        self.assertEqual(ss.default_config_path({"APPDATA": r"C:\Users\u\AppData\Roaming"}, "win32", home),
                         Path(r"C:\Users\u\AppData\Roaming") / "AgentVoice" / "config.json")
        self.assertEqual(ss.default_config_path({}, "win32", home),
                         home / "AppData" / "Roaming" / "AgentVoice" / "config.json")
        self.assertEqual(ss.default_config_path({}, "darwin", home),
                         home / "Library" / "Application Support" / "AgentVoice" / "config.json")
        self.assertEqual(ss.default_config_path({}, "linux", home), home / ".config" / "agentvoice" / "config.json")
        self.assertEqual(ss.default_config_path({"XDG_CONFIG_HOME": "/xdg"}, "linux", home),
                         Path("/xdg") / "agentvoice" / "config.json")

    def test_presets_have_no_keys(self):
        for name in ("bailian", "deepseek", "openai", "anthropic", "gemini", "openrouter", "ollama", "custom"):
            p = ss.PROVIDER_PRESETS[name]
            self.assertTrue({"label", "base_url", "model", "wire_format"} <= set(p))
            self.assertIn(p["wire_format"], ss.WIRE_FORMATS)
            self.assertFalse(any("key" in k.lower() for k in p), name)
            self.assertNotRegex(json.dumps(p), r"sk-[A-Za-z0-9]{8,}")

    def test_roundtrip_atomic_and_mask(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sub" / "config.json"
            st = ss.SettingsStore(path)
            self.assertFalse(path.exists())  # 只读不写
            pub = st.update({"chat": {"preset": "deepseek", "base_url": "https://api.deepseek.com/v1/",
                                      "api_key": FAKE_KEY, "model": "deepseek-chat"},
                             "smart_ack": {"delay_s": 99, "style_hint": "活泼"}})
            self.assertTrue(path.is_file())
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["config.json", "config.json.bak", "config.json.lock"])  # 只多一份备份、一个排队用的空文件，没有遗留临时文件
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["chat"]["api_key"], FAKE_KEY)
            self.assertEqual(raw["chat"]["base_url"], "https://api.deepseek.com/v1")
            self.assertEqual(raw["smart_ack"]["delay_s"], 10.0)  # 钳到 0.2..10
            # 公开视图绝无明文
            self.assertNotIn(FAKE_KEY, json.dumps(pub))
            self.assertNotIn("api_key", pub["chat"])
            self.assertTrue(pub["chat"]["api_key_set"])
            self.assertEqual(pub["chat"]["api_key_masked"], "sk-****...WXYZ")
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            # 重新加载一致
            st2 = ss.SettingsStore(path)
            self.assertEqual(st2.get("chat")["model"], "deepseek-chat")
            self.assertEqual(st2.get("smart_ack")["style_hint"], "活泼")

    def test_keep_key_on_empty_or_mask_and_clear(self):
        st = ss.SettingsStore.memory()
        st.update({"chat": {"api_key": FAKE_KEY, "base_url": "https://x.test/v1"}})
        masked = st.public_dict()["chat"]["api_key_masked"]
        st.update({"chat": {"api_key": "", "model": "m1"}})
        self.assertEqual(st.get("chat")["api_key"], FAKE_KEY)
        st.update({"chat": {"api_key": masked, "api_key_set": True, "api_key_masked": masked}})
        self.assertEqual(st.get("chat")["api_key"], FAKE_KEY)
        st.update({"chat": {"api_key": "sk-****"}})
        self.assertEqual(st.get("chat")["api_key"], FAKE_KEY)
        st.update({"chat": {"api_key": FAKE_KEY2}})
        self.assertEqual(st.get("chat")["api_key"], FAKE_KEY2)
        st.update({"chat": {"clear_api_key": True, "api_key": ""}})
        self.assertEqual(st.get("chat")["api_key"], "")
        st.update({"chat": {"api_key": FAKE_KEY}})
        st.update({"clear_api_key": True})  # 顶层写法同样清 chat 密钥
        self.assertEqual(st.get("chat")["api_key"], "")

    def test_sensitive_headers_masked_and_preserved(self):
        st = ss.SettingsStore.memory()
        st.update({"chat": {"extra_headers": {"X-Api-Key": FAKE_KEY, "X-Trace": "on"}}})
        pub = st.public_dict()["chat"]["extra_headers"]
        self.assertNotIn(FAKE_KEY, json.dumps(pub))
        self.assertEqual(pub["X-Trace"], "on")
        st.update({"chat": {"extra_headers": pub}})  # 前端原样回传掩码
        self.assertEqual(st.get("chat")["extra_headers"]["X-Api-Key"], FAKE_KEY)

    def test_validation_rejects_and_keeps_old(self):
        st = ss.SettingsStore.memory()
        st.update({"chat": {"model": "ok"}})
        for bad in ({"chat": {"wire_format": "soap"}}, {"chat": {"base_url": "ftp://x"}}, {"chat": {"nope": 1}},
                    {"smart_ack": {"delay_s": "abc"}}, {"preferences": {"media_duck_mode": "loud"}},
                    {"unknown": {}}, {"chat": {"extra_body": "[1,2]"}}, {"active_profile": "missing"}):
            with self.assertRaises(ss.SettingsError, msg=str(bad)):
                st.update(bad)
        self.assertEqual(st.get("chat")["model"], "ok")
        self.assertIsNone(st.get("preferences")["update_mode"])      # 没设过：下载好提醒
        st.update({"preferences": {"update_mode": "auto"}})
        self.assertEqual(st.get("preferences")["update_mode"], "auto")
        with self.assertRaises(ss.SettingsError):
            st.update({"preferences": {"update_mode": "always"}})
        st.update({"preferences": {"volume": 60, "media_duck_level": 2, "history_keep_days": "7"}})
        p = st.get("preferences")
        self.assertEqual((p["volume"], p["media_duck_level"], p["history_keep_days"]), (0.6, 0.8, 7))
        st.update({"chat": {"extra_body": '{"top_p": 0.5}'}})
        self.assertEqual(st.get("chat")["extra_body"], {"top_p": 0.5})

    def test_profiles_save_switch_delete(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            st = ss.SettingsStore(path)
            st.update({"chat": {"preset": "bailian", "base_url": "https://a.test/v1", "api_key": FAKE_KEY,
                                "model": "fast-a"}})
            st.save_profile("百炼极速")
            st.save_profile("local", data={"chat": {"preset": "ollama", "base_url": "http://127.0.0.1:11434/v1",
                                                    "model": "qwen", "auth": "none", "clear_api_key": True}})
            self.assertEqual(st.get("chat")["model"], "qwen")
            pub = st.public_dict()
            self.assertEqual(pub["active_profile"], "local")
            self.assertEqual(set(pub["profiles"]), {"百炼极速", "local"})
            self.assertNotIn(FAKE_KEY, json.dumps(pub))
            self.assertTrue(pub["profiles"]["百炼极速"]["chat"]["api_key_set"])
            st.switch_profile("百炼极速")
            self.assertEqual((st.get("chat")["model"], st.get("chat")["api_key"]), ("fast-a", FAKE_KEY))
            st2 = ss.SettingsStore(path)  # 落盘后重新加载
            self.assertEqual(st2.public_dict()["active_profile"], "百炼极速")
            st2.delete_profile("百炼极速")
            self.assertEqual(st2.public_dict()["active_profile"], "")
            self.assertEqual(list(st2.public_dict()["profiles"]), ["local"])
            with self.assertRaises(ss.SettingsError):
                st2.switch_profile("百炼极速")
            with self.assertRaises(ss.SettingsError):
                st2.save_profile("bad/name")

    def test_corrupt_file_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            path.write_text("{not json", encoding="utf-8")
            st = ss.SettingsStore(path)
            self.assertTrue(st.load_error)
            self.assertEqual(st.get("smart_ack"), ss.default_settings()["smart_ack"])
            path.write_text(json.dumps({"chat": {"model": "m", "wire_format": "bogus"},
                                        "smart_ack": {"delay_s": 0.01}}), encoding="utf-8")
            st.reload()
            self.assertEqual((st.get("chat")["model"], st.get("chat")["wire_format"]), ("m", "openai_chat"))
            self.assertEqual(st.get("smart_ack")["delay_s"], 0.2)

    def test_resolve_priority(self):
        with tempfile.TemporaryDirectory() as td:
            oc = Path(td) / "opencode.json"
            oc.write_text(json.dumps({"provider": {"bailian": {
                "options": {"baseURL": "https://oc.test/v1", "apiKey": "oc-key-123"},
                "models": {"deepseek-v4.1-flash-1214": {}}}}}), encoding="utf-8")
            st = ss.SettingsStore.memory({"chat": {"base_url": "https://set.test/v1", "api_key": FAKE_KEY,
                                                   "model": "set-model", "thinking": "on"}})
            env = {"AV_CHAT_BASE_URL": "https://env.test/v1", "AV_CHAT_API_KEY": "env-k", "DEEPSEEK_API_KEY": "ds"}
            ep = ss.resolve_chat_endpoint(st, env=env, opencode_cfg=oc)
            self.assertEqual((ep["source"], ep["base_url"], ep["api_key"]), ("env", "https://env.test/v1", "env-k"))
            ep = ss.resolve_chat_endpoint(st, env={}, opencode_cfg=oc)
            self.assertEqual((ep["source"], ep["base_url"], ep["model"], ep["thinking"]),
                             ("settings", "https://set.test/v1", "set-model", "on"))
            ep = ss.resolve_chat_endpoint(ss.SettingsStore.memory(), env={}, opencode_cfg=oc)
            self.assertEqual((ep["source"], ep["base_url"]), ("opencode", "https://oc.test/v1"))
            ep = ss.resolve_chat_endpoint(False, env={}, opencode_cfg=False)
            self.assertEqual(ep["source"], "none")
            self.assertNotIn(FAKE_KEY, json.dumps(ss.public_endpoint(
                ss.resolve_chat_endpoint(st, env={}, opencode_cfg=False))))

    def test_connection_ok_and_redacted_error(self):
        cfg = {"base_url": "https://x.test/v1", "api_key": FAKE_KEY, "model": "m", "wire_format": "openai_chat"}
        t = FakeTransport(reply="ok")
        r = ss.test_connection(cfg, transport=t)
        self.assertTrue(r["ok"])
        self.assertEqual(r["reply"], "ok")
        self.assertGreaterEqual(r["latency_ms"], 0)
        body = t.calls[0]["body"]
        self.assertEqual(body["max_tokens"], 16)
        self.assertIs(body["enable_thinking"], False)
        self.assertEqual(t.calls[0]["url"], "https://x.test/v1/chat/completions")
        self.assertEqual(t.calls[0]["headers"]["Authorization"], f"Bearer {FAKE_KEY}")
        bad = FakeTransport(exc=RuntimeError(f"boom Authorization: Bearer {FAKE_KEY} key={FAKE_KEY}"))
        r2 = ss.test_connection(cfg, transport=bad)
        self.assertFalse(r2["ok"])
        self.assertNotIn(FAKE_KEY, json.dumps(r2))
        http_err = urllib.error.HTTPError("u", 401, "Unauthorized", None,
                                          __import__("io").BytesIO(f'{{"error":"bad key {FAKE_KEY}"}}'.encode()))
        r3 = ss.test_connection(cfg, transport=FakeTransport(exc=http_err))
        self.assertIn("401", r3["error"])
        self.assertNotIn(FAKE_KEY, r3["error"])
        self.assertIn("Base URL", ss.test_connection({"api_key": "k"})["error"])
        # anthropic 线协议
        ta = FakeTransport(reply="pong", wire="anthropic")
        r4 = ss.test_connection({"base_url": "https://api.anthropic.com/v1", "api_key": FAKE_KEY, "model": "c",
                                 "wire_format": "anthropic"}, transport=ta)
        self.assertTrue(r4["ok"])
        self.assertEqual(ta.calls[0]["headers"]["x-api-key"], FAKE_KEY)
        self.assertTrue(ta.calls[0]["url"].endswith("/messages"))


class TestListModels(unittest.TestCase):
    def cfg(self, **kw):
        base = {"base_url": "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
                "api_key": FAKE_KEY, "model": "qwen-flash", "wire_format": "openai_chat"}
        base.update(kw)
        return base

    def test_openai_list_warns_and_suggests(self):
        t = FakeModelTransport({"data": [{"id": "deepseek-v4.1-flash-1214"}, {"id": "glm-5.4"}]})
        r = ss.list_models(self.cfg(), transport=t)
        self.assertTrue(r["ok"])
        self.assertEqual(r["models"], ["deepseek-v4.1-flash-1214", "glm-5.4"])
        self.assertEqual(r["count"], 2)
        self.assertIs(r["current_in_list"], False)
        self.assertEqual(r["suggested_model"], "deepseek-v4.1-flash-1214")
        self.assertIn("qwen-flash", r["warning"])
        self.assertIn("404", r["warning"])
        self.assertTrue(r["models_endpoint_supported"])
        self.assertEqual(t.get_calls[0]["url"],
                         "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/models")
        self.assertEqual(t.get_calls[0]["headers"]["Authorization"], f"Bearer {FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, json.dumps(r))

    def test_current_in_list_no_warning(self):
        t = FakeModelTransport({"data": [{"id": "deepseek-v4.1-flash-1214"}, {"id": "glm-5.4"}]})
        r = ss.list_models(self.cfg(model="glm-5.4"), transport=t)
        self.assertTrue(r["ok"])
        self.assertIs(r["current_in_list"], True)
        self.assertEqual(r["warning"], "")
        self.assertEqual(r["suggested_model"], "")

    def test_gemini_models_prefix_stripped(self):
        t = FakeModelTransport({"models": [{"name": "models/gemini-2.5-flash"},
                                            {"name": "models/gemini-2.5-pro"}]})
        cfg = {"base_url": "https://generativelanguage.googleapis.com/v1beta",
               "api_key": FAKE_KEY, "model": "gemini-2.5-flash", "wire_format": "gemini",
               "auth": "header:x-goog-api-key"}
        r = ss.list_models(cfg, transport=t)
        self.assertTrue(r["ok"])
        self.assertEqual(r["models"], ["gemini-2.5-flash", "gemini-2.5-pro"])
        self.assertIs(r["current_in_list"], True)
        self.assertEqual(t.get_calls[0]["url"], "https://generativelanguage.googleapis.com/v1beta/models")
        self.assertEqual(t.get_calls[0]["headers"]["x-goog-api-key"], FAKE_KEY)

    def test_build_models_request_variants(self):
        u, h = ss.build_models_request({"base_url": "https://x.test/v1/chat/completions", "api_key": "k",
                                        "wire_format": "openai_chat"})
        self.assertEqual(u, "https://x.test/v1/models")
        self.assertEqual(h["Authorization"], "Bearer k")
        u, _ = ss.build_models_request({"base_url": "https://x.test/v1/responses", "api_key": "k",
                                        "wire_format": "openai_responses"})
        self.assertEqual(u, "https://x.test/v1/models")
        u, h = ss.build_models_request({"base_url": "https://api.anthropic.com/v1/messages", "api_key": "k",
                                        "wire_format": "anthropic"})
        self.assertEqual(u, "https://api.anthropic.com/v1/models")
        self.assertEqual(h["x-api-key"], "k")
        self.assertEqual(h["anthropic-version"], "2023-06-01")
        u, h = ss.build_models_request({"base_url": "https://g.test/v1beta/models/gemini-2.5-flash:generateContent",
                                        "api_key": "k", "wire_format": "gemini", "auth": "query"})
        self.assertEqual(u, "https://g.test/v1beta/models?key=k")
        u, _ = ss.build_models_request({"base_url": "https://x.test/v1/models", "api_key": "k",
                                        "wire_format": "custom_http"})
        self.assertEqual(u, "https://x.test/v1/models")

    def test_404_falls_back_to_probe(self):
        err = urllib.error.HTTPError("u", 404, "Not Found", None, __import__("io").BytesIO(b'{"error":"nope"}'))
        t = FakeModelTransport(models_exc=err, reply="ok")
        r = ss.list_models(self.cfg(), transport=t)
        self.assertTrue(r["ok"])
        self.assertFalse(r["models_endpoint_supported"])
        self.assertIs(r["verified"], True)
        self.assertIn("不支持 /models", r["warning"])
        self.assertEqual(len(t.post_calls), 1)
        self.assertEqual(t.post_calls[0]["body"]["max_tokens"], 16)
        self.assertNotIn(FAKE_KEY, json.dumps(r))

        # 探活也失败：给出脱敏后的真实报错
        err2 = urllib.error.HTTPError("u", 404, "Model not exist", None,
                                      __import__("io").BytesIO(b'{"error":"Model not exist"}'))
        t2 = FakeModelTransport(models_exc=err, post_exc=err2)
        r2 = ss.list_models(self.cfg(), transport=t2)
        self.assertFalse(r2["ok"])
        self.assertFalse(r2["models_endpoint_supported"])
        self.assertIs(r2["verified"], False)
        self.assertIn("404", r2["error"])
        self.assertIn("Model not exist", r2["error"])

        # 空列表同样回退探活
        t3 = FakeModelTransport({"data": []}, reply="ok")
        r3 = ss.list_models(self.cfg(), transport=t3)
        self.assertTrue(r3["ok"])
        self.assertFalse(r3["models_endpoint_supported"])
        self.assertIs(r3["verified"], True)

    def test_redacts_secrets_in_error_and_payload(self):
        t = FakeModelTransport(models_exc=RuntimeError(f"boom {FAKE_KEY} and {FAKE_KEY2}"))
        r = ss.list_models(self.cfg(), transport=t)
        self.assertFalse(r["ok"])
        self.assertNotIn(FAKE_KEY, json.dumps(r))
        self.assertNotIn(FAKE_KEY2, json.dumps(r))
        # 404 回退探活报错里带密钥
        err = urllib.error.HTTPError("u", 404, "Not Found", None,
                                     __import__("io").BytesIO(f'{{"error":"bad {FAKE_KEY} {FAKE_KEY2}"}}'.encode()))
        t2 = FakeModelTransport(models_exc=err, post_exc=err)
        r2 = ss.list_models(self.cfg(), transport=t2)
        self.assertFalse(r2["ok"])
        body = json.dumps(r2)
        self.assertNotIn(FAKE_KEY, body)
        self.assertNotIn(FAKE_KEY2, body)

    def test_missing_base_or_key(self):
        r = ss.list_models({"base_url": "", "api_key": FAKE_KEY, "model": "m"})
        self.assertFalse(r["ok"])
        self.assertIn("Base URL", r["error"])
        r2 = ss.list_models({"base_url": "https://x.test/v1", "api_key": "", "model": "m"})
        self.assertFalse(r2["ok"])
        self.assertIn("API Key", r2["error"])
        # auth=none 的本地服务不需要密钥
        t = FakeModelTransport({"models": [{"model": "qwen2.5:7b"}]})
        r3 = ss.list_models({"base_url": "http://127.0.0.1:11434/v1", "api_key": "", "model": "qwen2.5:7b",
                             "auth": "none"}, transport=t)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["models"], ["qwen2.5:7b"])


# ================================================================== SmartAckEngine

class TestSmartAck(unittest.TestCase):
    def engine(self, transport=None, **chat):
        st = ss.SettingsStore.memory({"chat": chat} if chat else None)
        return sa.SmartAckEngine(st, resolver=lambda: ss.resolve_chat_endpoint(st, env={}, opencode_cfg=False),
                                 transport=transport), st

    def test_clean_phrase(self):
        self.assertEqual(sa.clean_phrase('"好，帮你瞅瞅内存"\n解释：……'), "好，帮你瞅瞅内存。")
        self.assertEqual(sa.clean_phrase("**行，马上看这段代码！**"), "行，马上看这段代码！")
        self.assertEqual(sa.clean_phrase("回复：我帮你查下天气"), "我帮你查下天气。")
        long = sa.clean_phrase("好的，我现在马上就去帮你仔细检查一下电脑内存占用情况然后告诉你")
        self.assertLessEqual(len(long), sa.MAX_CHARS + 1)
        for bad in ("嗯，我想一下。", "好的，稍等一下", "我看一下", "", "……", "<think>x</think>"):
            self.assertEqual(sa.clean_phrase(bad), "", bad)

    def test_fallback_topics_and_no_repeat(self):
        self.assertIn(sa.fallback_reaction("帮我看看内存为什么占满了"), sa.FALLBACK_TOPICS[3][2])
        self.assertEqual(sa.topic_of("这段代码报错了"), "code")
        self.assertEqual(sa.topic_of("窗口挡住了"), "window_click")
        self.assertEqual(sa.topic_of("声音太小了"), "volume_sound")
        self.assertEqual(sa.topic_of("帮我填一下表单"), "form_typing")
        self.assertEqual(sa.topic_of("整理一下下载文件夹"), "file")
        self.assertEqual(sa.topic_of("今天天气怎么样"), "weather")
        self.assertEqual(sa.topic_of("嗯嗯然后呢"), "generic")
        for p in sa.all_fallback_phrases():
            self.assertEqual(sa.clean_phrase(p), p, p)  # 兜底短语本身也满足清洗规则
            self.assertLessEqual(len(p), sa.MAX_CHARS + 1)
        eng, _ = self.engine()
        prev = ""
        for text in ["帮我看看内存"] * 15 + ["谢谢"] * 10 + ["随便聊聊吧"] * 10 + ["今天天气"] * 10:
            cur = eng.fallback(text)
            self.assertNotEqual(cur, prev)
            prev = cur

    def test_ai_generation_payload_and_clean(self):
        t = FakeTransport(reply="「好，帮你瞅瞅内存」")
        eng, st = self.engine(t, base_url="https://x.test/v1", api_key=FAKE_KEY, model="flash")
        st.update({"smart_ack": {"style_hint": "像老朋友"}})
        phrase, source = eng.generate("帮我看看内存为什么占满了", timeout_s=1.0)
        self.assertEqual((phrase, source), ("好，帮你瞅瞅内存。", "ai"))
        body = t.calls[0]["body"]
        self.assertEqual(body["max_tokens"], sa.MAX_TOKENS)
        self.assertIs(body["enable_thinking"], False)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["model"], "flash")
        self.assertIn("帮我看看内存为什么占满了", body["messages"][-1]["content"])
        self.assertIn("像老朋友", body["messages"][-1]["content"])
        self.assertIn("我想一下", body["messages"][0]["content"])  # 系统提示明确禁止套话
        # 同一句不连续重复：AI 又给出同一句时改用兜底
        phrase2, source2 = eng.generate("帮我看看内存为什么占满了", timeout_s=1.0)
        self.assertEqual(source2, "fallback")
        self.assertNotEqual(phrase2, phrase)

    def test_degrades_to_fallback(self):
        eng, _ = self.engine()  # 没配 API
        self.assertEqual(eng.generate("这段代码报错了")[1], "fallback")
        self.assertFalse(eng.ai_available())
        t = FakeTransport()
        eng, st = self.engine(t, base_url="https://x.test/v1", api_key=FAKE_KEY, model="m")
        st.update({"smart_ack": {"ai_enabled": False}})
        self.assertEqual(eng.generate("这段代码报错了")[1], "fallback")
        self.assertEqual(t.calls, [])
        eng, _ = self.engine(FakeTransport(exc=OSError(f"net down {FAKE_KEY}")), base_url="https://x.test/v1",
                             api_key=FAKE_KEY, model="m")
        phrase, src = eng.generate("窗口挡住了")
        self.assertEqual(src, "fallback")
        self.assertIn(phrase, dict((n, p) for n, _, p in sa.FALLBACK_TOPICS)["window_click"])
        self.assertNotIn(FAKE_KEY, eng.last_error)
        eng, _ = self.engine(FakeTransport(reply="嗯，我想一下。"), base_url="https://x.test/v1", api_key=FAKE_KEY,
                             model="m")
        self.assertEqual(eng.generate("声音太小了")[1], "fallback")
        eng, _ = self.engine(FakeTransport(delay=1.5), base_url="https://x.test/v1", api_key=FAKE_KEY, model="m")
        t0 = time.perf_counter()
        phrase, src = eng.generate("帮我查一下天气", timeout_s=0.25)
        self.assertLess(time.perf_counter() - t0, 0.9)
        self.assertEqual(src, "fallback")
        self.assertEqual(eng.last_error, "AI 承接超时")
        pv = eng.preview("帮我整理文件", timeout_s=0.2)
        self.assertEqual(set(pv) >= {"phrase", "source", "latency_ms", "topic", "error"}, True)
        self.assertEqual(pv["topic"], "file")


# ================================================================== server.py 承接时序

class TestServerSmartAck(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, CLEAN_ENV, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.svc = make_svc(Path(self.td.name))

    def configure(self, transport, delay=0.3, timeout=1.8, **ack):
        self.svc.settings.update({"chat": {"base_url": "https://x.test/v1", "api_key": FAKE_KEY, "model": "flash"},
                                  "smart_ack": {"delay_s": delay, "timeout_s": timeout, **ack}})
        self.svc.smart_ack.transport = transport

    def backchannels(self, q):
        return [e for e in drain(q) if e["type"] == "backchannel"]

    def test_settings_isolated_in_tests(self):
        self.assertFalse(self.svc.settings.persist)
        self.assertIsNone(self.svc.settings.path)

    def test_slow_agent_gets_ai_ack_without_blocking_listen(self):
        t = FakeTransport(reply="好，帮你瞅瞅内存")
        self.configure(t, delay=0.3)
        q = self.svc.subscribe()
        self.svc.utter.put((time.time(), "帮我看看内存为什么占满了"))
        t0 = time.perf_counter()
        self.assertEqual(self.svc.listen("opencode", timeout=1.0), "帮我看看内存为什么占满了")
        self.assertLess(time.perf_counter() - t0, 0.15)  # listen 零等待返回
        time.sleep(0.2)
        self.assertEqual(len(self.svc.player.chunks), 0)  # 还没到 delay_s
        time.sleep(0.35)
        bc = self.backchannels(q)
        self.assertEqual(len(bc), 1)
        self.assertEqual((bc[0]["text"], bc[0]["source"], bc[0]["agent"]), ("好，帮你瞅瞅内存。", "ai", "opencode"))
        self.assertEqual(len(self.svc.player.chunks), 1)
        self.assertEqual(self.svc.history.query(), [])  # 不污染正式对话记录

    def test_late_ai_plays_when_ready(self):
        self.configure(FakeTransport(reply="行，马上看这段代码", delay=0.45), delay=0.2, timeout=1.5)
        q = self.svc.subscribe()
        self.svc._arm_think_ack("claude", "这段代码报错了帮我看看")
        time.sleep(0.3)
        self.assertEqual(self.backchannels(q), [])  # delay 已过但 AI 未返回：继续等
        time.sleep(0.4)
        bc = self.backchannels(q)
        self.assertEqual([(e["text"], e["source"]) for e in bc], [("行，马上看这段代码。", "ai")])

    def test_ai_timeout_plays_topic_fallback(self):
        self.configure(FakeTransport(delay=3.0), delay=0.2, timeout=0.4)
        q = self.svc.subscribe()
        self.svc._arm_think_ack("claude", "窗口挡住了帮我调一下")
        time.sleep(1.0)
        bc = self.backchannels(q)
        self.assertEqual(len(bc), 1)
        self.assertEqual(bc[0]["source"], "fallback")
        self.assertIn(bc[0]["text"], dict((n, p) for n, _, p in sa.FALLBACK_TOPICS)["window_click"])

    def test_fast_agent_cancels(self):
        self.configure(FakeTransport(reply="好，帮你瞅瞅内存", delay=0.1), delay=0.3)
        q = self.svc.subscribe()
        self.svc.utter.put((time.time(), "帮我看看内存为什么占满了"))
        self.svc.listen("opencode", timeout=1.0)
        self.svc.say("opencode", "内存主要被浏览器占了。")
        n = len(self.svc.player.chunks)
        time.sleep(0.6)
        self.assertEqual(self.backchannels(q), [])
        self.assertEqual(len(self.svc.player.chunks), n)
        # 静音 / 用户插话同样取消
        self.svc._arm_think_ack("opencode", "帮我看看内存为什么占满了")
        self.svc.control("mute")
        time.sleep(0.5)
        self.assertEqual(self.backchannels(q), [])
        self.svc.control("unmute")
        self.svc._arm_think_ack("opencode", "帮我看看内存为什么占满了")
        self.svc.submit_text("算了先不用了")
        time.sleep(0.5)
        self.assertEqual(self.backchannels(q), [])

    def test_disabled_by_settings(self):
        self.configure(FakeTransport(), delay=0.2, enabled=False)
        q = self.svc.subscribe()
        self.svc._arm_think_ack("opencode", "帮我看看内存为什么占满了")
        time.sleep(0.45)
        self.assertEqual(self.backchannels(q), [])

    def test_local_fallback_no_api_varies(self):
        self.svc.settings.update({"smart_ack": {"delay_s": 0.2}})
        q = self.svc.subscribe()
        texts = []
        for _ in range(4):
            self.svc._arm_think_ack("opencode", "帮我看看内存为什么占满了")
            got, end = [], time.monotonic() + 3      # 等到它出声为止：机器忙时晚一点也算
            while not got and time.monotonic() < end:
                time.sleep(0.02)
                got = [e["text"] for e in self.backchannels(q)]
            texts += got
        self.assertEqual(len(texts), 4)
        self.assertTrue(all(a != b for a, b in zip(texts, texts[1:])))
        self.assertFalse(any("我看一下" in x or "我想一下" in x for x in texts))


# ================================================================== server.py 配置后台 HTTP

class TestSettingsHttp(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, CLEAN_ENV, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.svc = make_svc(Path(self.td.name))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.svc))
        self.port = self.srv.server_address[1]
        self.svc.port = self.port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = None if body is None else json.dumps(body).encode("utf-8")
        h = {"Content-Type": "application/json", **(headers or {})}
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        ctype = r.getheader("Content-Type") or ""
        return r.status, (json.loads(raw) if "json" in ctype else raw.decode("utf-8"))

    def test_settings_page_and_get(self):
        st, html = self.req("GET", "/settings")
        self.assertEqual(st, 200)
        self.assertIn("CangjieVoice 设置", html)
        self.assertIn("/api/settings", html)
        self.assertIn("/api/settings/models", html)
        self.assertIn("cFetchModels", html)
        self.assertIn("dFetchModels", html)
        self.svc.settings.update({"chat": {"base_url": "https://x.test/v1", "api_key": FAKE_KEY, "model": "m"}})
        st, j = self.req("GET", "/api/settings")
        self.assertEqual(st, 200)
        self.assertNotIn(FAKE_KEY, json.dumps(j))
        self.assertTrue(j["settings"]["chat"]["api_key_set"])
        self.assertIn("bailian", j["presets"])
        self.assertIn("status", j)
        self.assertEqual(j["status"]["chat_endpoint"]["source"], "settings")
        self.assertFalse(j["persist"])

    def test_post_hot_update(self):
        st, j = self.req("POST", "/api/settings", {
            "chat": {"preset": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": FAKE_KEY,
                     "model": "deepseek-chat"},
            "smart_ack": {"delay_s": 0.5, "ai_enabled": False},
            "preferences": {"volume": 0.6, "media_duck_mode": "mute", "media_duck_level": 0.3}})
        self.assertEqual(st, 200, j)
        self.assertTrue(j["ok"])
        self.assertNotIn(FAKE_KEY, json.dumps(j))
        self.assertEqual(self.svc.volume, 0.6)
        self.assertEqual(self.svc.player.volume, 0.6)
        duck = self.svc.ducker.status()
        self.assertEqual((duck["mode"], duck["level"], duck["enabled"]), ("mute", 0.3, True))
        self.assertEqual(self.svc._ack_conf()["delay"], 0.5)
        self.assertFalse(self.svc._ack_conf()["ai"])
        # 前端回传掩码 / 空密钥：保留
        masked = j["settings"]["chat"]["api_key_masked"]
        st, j = self.req("POST", "/api/settings", {"chat": {"api_key": masked, "model": "deepseek-reasoner"}})
        self.assertEqual(self.svc.settings.get("chat")["api_key"], FAKE_KEY)
        self.req("POST", "/api/settings", {"preferences": {"media_duck_mode": "off"}})
        self.assertFalse(self.svc.ducker.status()["enabled"])
        st, j = self.req("POST", "/api/settings", {"chat": {"wire_format": "soap"}})
        self.assertEqual(st, 400)
        self.assertIn("wire_format", j["error"])

    def test_connection_endpoint_redacts(self):
        self.svc.settings.update({"chat": {"base_url": "https://x.test/v1", "api_key": FAKE_KEY, "model": "m"}})
        self.svc.settings_transport = FakeTransport(exc=RuntimeError(f"denied for {FAKE_KEY} / {FAKE_KEY2}"))
        st, j = self.req("POST", "/api/settings/test", {"api_key": FAKE_KEY2, "model": "m2"})
        self.assertEqual(st, 200)
        self.assertFalse(j["ok"])
        self.assertNotIn(FAKE_KEY, json.dumps(j))
        self.assertNotIn(FAKE_KEY2, json.dumps(j))
        ok = FakeTransport(reply="ok")
        self.svc.settings_transport = ok
        st, j = self.req("POST", "/api/settings/test", {"api_key": "sk-****...WXYZ"})  # 掩码 → 用已保存密钥
        self.assertTrue(j["ok"], j)
        self.assertEqual(ok.calls[0]["headers"]["Authorization"], f"Bearer {FAKE_KEY}")
        self.assertEqual(ok.calls[0]["body"]["max_tokens"], 16)
        st, j = self.req("POST", "/api/settings/test", {"target": "desktop"})  # reuse_chat 默认复用
        self.assertTrue(j["ok"], j)

    def test_models_endpoint(self):
        self.svc.settings.update({"chat": {"base_url": "https://x.test/v1", "api_key": FAKE_KEY,
                                            "model": "qwen-flash"}})
        t = FakeModelTransport({"data": [{"id": "deepseek-v4.1-flash-1214"}, {"id": "glm-5.4"}]})
        self.svc.settings_transport = t
        # 掩码密钥 → 沿用已保存的 FAKE_KEY
        st, j = self.req("POST", "/api/settings/models", {"api_key": "sk-****...WXYZ", "model": "qwen-flash"})
        self.assertEqual(st, 200, j)
        self.assertTrue(j["ok"])
        self.assertIs(j["current_in_list"], False)
        self.assertEqual(j["suggested_model"], "deepseek-v4.1-flash-1214")
        self.assertIn("qwen-flash", j["warning"])
        self.assertEqual(t.get_calls[0]["url"], "https://x.test/v1/models")
        self.assertEqual(t.get_calls[0]["headers"]["Authorization"], f"Bearer {FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, json.dumps(j))
        # 表单优先：新 Base URL + 新密钥
        t2 = FakeModelTransport({"data": [{"id": "m-new"}]})
        self.svc.settings_transport = t2
        st, j = self.req("POST", "/api/settings/models",
                         {"base_url": "https://form.test/v1", "api_key": FAKE_KEY2, "model": "m-new"})
        self.assertEqual(st, 200, j)
        self.assertTrue(j["ok"])
        self.assertIs(j["current_in_list"], True)
        self.assertEqual(t2.get_calls[0]["url"], "https://form.test/v1/models")
        self.assertEqual(t2.get_calls[0]["headers"]["Authorization"], f"Bearer {FAKE_KEY2}")
        self.assertNotIn(FAKE_KEY2, json.dumps(j))
        self.assertNotIn(FAKE_KEY, json.dumps(j))
        # 跨源请求 403
        st, _ = self.req("POST", "/api/settings/models", {"model": "x"},
                         headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)

    def test_preview_ack(self):
        st, j = self.req("POST", "/api/settings/preview_ack", {"text": "电脑声音太小了"})
        self.assertEqual(st, 200)
        self.assertEqual(j["source"], "fallback")
        self.assertIn(j["phrase"], dict((n, p) for n, _, p in sa.FALLBACK_TOPICS)["volume_sound"])
        self.svc.settings.update({"chat": {"base_url": "https://x.test/v1", "api_key": FAKE_KEY, "model": "m"}})
        # AI 回复刻意不同于任何兜底短语（否则“不连续重复”规则会正确地改用兜底）
        self.svc.smart_ack.transport = FakeTransport(reply="行，声音我给你调大点")
        st, j = self.req("POST", "/api/settings/preview_ack", {"text": "电脑声音太小了"})
        self.assertEqual((j["phrase"], j["source"]), ("行，声音我给你调大点。", "ai"))
        self.assertIn("latency_ms", j)
        self.assertEqual(self.req("POST", "/api/settings/preview_ack", {"text": ""})[0], 400)

    def test_profiles_endpoints(self):
        self.req("POST", "/api/settings", {"chat": {"base_url": "https://a.test/v1", "api_key": FAKE_KEY,
                                                    "model": "a"}})
        st, j = self.req("POST", "/api/settings/profiles", {"action": "save", "name": "方案A"})
        self.assertEqual(st, 200, j)
        st, j = self.req("POST", "/api/settings/profiles", {"action": "save", "name": "方案B",
                                                            "chat": {"model": "b", "api_key": FAKE_KEY2}})
        self.assertEqual(j["settings"]["active_profile"], "方案B")
        self.assertNotIn(FAKE_KEY2, json.dumps(j))
        st, j = self.req("POST", "/api/settings/profiles", {"action": "switch", "name": "方案A"})
        self.assertEqual(self.svc.settings.get("chat")["model"], "a")
        self.assertEqual(self.svc.smart_ack.endpoint()["api_key"], FAKE_KEY)  # 热生效
        st, j = self.req("DELETE", "/api/settings/profiles", {"name": "方案B"})
        self.assertEqual(st, 200, j)
        self.assertEqual(list(j["settings"]["profiles"]), ["方案A"])
        st, j = self.req("DELETE", "/api/settings/profiles?name=" + __import__("urllib.parse").parse.quote("方案A"))
        self.assertEqual(j["settings"]["profiles"], {})
        st, j = self.req("DELETE", "/api/settings/profiles", {"name": "不存在"})
        self.assertEqual(st, 400)

    def test_cross_origin_forbidden(self):
        st, _ = self.req("GET", "/api/settings", headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.req("POST", "/api/settings", {"chat": {"base_url": "https://evil.example/v1"}},
                         headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        self.assertEqual(self.svc.settings.get("chat")["base_url"], "")
        st, _ = self.req("GET", "/api/settings", headers={"Host": "evil.example:80"})
        self.assertEqual(st, 403)
        st, _ = self.req("GET", "/api/settings", headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(st, 200)
        st, _ = self.req("GET", "/api/settings", headers={"Origin": "tauri://localhost"})
        self.assertEqual(st, 200)

    def test_saving_something_else_is_not_setting_the_days(self):
        """没定过天数时页面上显示的是默认的 30；他只改了音量，30 跟着交回来，不算他定过。"""
        import housekeeper
        with mock.patch.dict(os.environ):
            os.environ.pop("AV_HISTORY_KEEP_DAYS", None)
            hk = housekeeper.Housekeeper(history_dir=None)
        with mock.patch.object(self.svc, "housekeeper", hk):
            shown = self.svc.settings_payload()["settings"]["preferences"]["history_keep_days"]
            self.assertEqual(shown, 30)
            self.svc.apply_settings({"preferences": {"history_keep_days": shown, "volume": 0.5}})
            self.assertEqual((self.svc.settings.get("preferences")["history_keep_days"], hk.said_so), (None, False))
            for days in (7, 30):      # 真改过的才算；改过再改回 30 也算
                self.svc.apply_settings({"preferences": {"history_keep_days": days}})
                self.assertEqual((self.svc.settings.get("preferences")["history_keep_days"], hk.said_so, hk.history_keep_days), (days, True, days))

    def test_no_other_page_can_put_it_in_a_frame(self):
        for method, path in (("GET", "/settings"), ("GET", "/"), ("GET", "/welcome"), ("GET", "/update"), ("GET", "/api/settings"), ("GET", "/state"), ("GET", "/events"), ("GET", "/没有"), ("OPTIONS", "/input"), ("POST", "/control")):
            with self.subTest(path):
                c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                self.addCleanup(c.close)
                c.request(method, urllib.parse.quote(path), body=b"{}" if method == "POST" else None)
                r = c.getresponse()
                self.assertEqual((r.getheader("X-Frame-Options"), r.getheader("Content-Security-Policy")), ("DENY", "frame-ancestors 'none'"))

    def test_control_open_settings(self):
        opened = threading.Event()
        urls = []
        with mock.patch.object(server.webbrowser, "open", side_effect=lambda u, new=0: (urls.append(u), opened.set())):
            st, j = self.req("POST", "/control", {"action": "open_settings"})
            self.assertTrue(opened.wait(2))
        self.assertEqual(st, 200)
        self.assertTrue(j["ok"])
        self.assertEqual(urls, [f"http://127.0.0.1:{self.port}/settings"])
        self.assertEqual(j["url"], urls[0])

    def test_index_has_settings_button(self):
        st, html = self.req("GET", "/")
        self.assertEqual(st, 200)
        for el in ('id="setbtn"', 'id="chatbtn"', 'id="hist"', 'id="vol"', 'data-dir="SouthEast"',
                   "open_settings"):
            self.assertIn(el, html)


# ================================================================== fast_chat.discover_config

class TestDiscoverConfig(unittest.TestCase):
    def test_env_then_settings_then_opencode(self):
        with tempfile.TemporaryDirectory() as td:
            oc = Path(td) / "opencode.json"
            oc.write_text(json.dumps({"provider": {"bailian": {
                "options": {"baseURL": "https://oc.test/v1", "apiKey": "oc-key-123"},
                "models": {"deepseek-v4.1-flash-1214": {}}}}}), encoding="utf-8")
            st = ss.SettingsStore.memory({"chat": {"base_url": "https://set.test/v1", "api_key": FAKE_KEY,
                                                   "model": "set-fast", "extra_body": {"top_p": 0.5}}})
            env = {"AV_CHAT_BASE_URL": "https://env.test/v1", "AV_CHAT_API_KEY": "k", "AV_CHAT_MODEL": "env-m"}
            c1 = fast_chat.discover_config(env=env, opencode_cfg=oc, store=st)
            self.assertEqual((c1.base_url, c1.model, c1.source), ("https://env.test/v1", "env-m", "env"))
            c2 = fast_chat.discover_config(env={}, opencode_cfg=oc, store=st)
            self.assertEqual((c2.base_url, c2.api_key, c2.model, c2.source),
                             ("https://set.test/v1", FAKE_KEY, "set-fast", "settings"))
            self.assertNotIn(FAKE_KEY, json.dumps(c2.public()))
            payload = fast_chat.FastVoiceBrain(c2).build_payload("你好")
            self.assertEqual(payload["top_p"], 0.5)
            self.assertIs(payload["enable_thinking"], False)
            c3 = fast_chat.discover_config(env={}, opencode_cfg=oc, store=ss.SettingsStore.memory())
            self.assertEqual((c3.base_url, c3.source), ("https://oc.test/v1", "opencode"))
            # 显式传 env 且不给 store：隔离调用，不读用户配置文件
            with mock.patch.object(ss.SettingsStore, "default", side_effect=AssertionError("must not read")):
                c4 = fast_chat.discover_config(env={}, opencode_cfg=oc)
            self.assertEqual(c4.source, "opencode")


if __name__ == "__main__":
    unittest.main()
