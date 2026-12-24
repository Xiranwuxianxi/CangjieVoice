"""Wave 3 离线测试：
1. 单一稳定默认音色（永不因中英混杂变声）+ 预合成流水线 + 短语缓存
2. Win / Mac / Linux 三端 AppIndex 应用发现 + InstantRouter 切换/秒开
3. 同窗口「语音 + 文字」双通道（POST /input、静音可用、打断归属、GET / UI）
4. 礼貌与致谢必回应（空闲秒回、活跃不抢话、AV_COURTESY=0 开关）
5. Housekeeper 零负担定时清理（孤儿 desktop-cap-*、日志轮转、历史过期）+ 帧内存即时释放
"""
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
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import housekeeper  # noqa: E402
import server  # noqa: E402
from desktop import apps  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.instant import InstantRouter  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402


class FakeVoice:
    sr = 16000
    engine_name = "kokoro"

    def __init__(self):
        self.calls: list[str] = []

    def say(self, text: str, speed: float) -> np.ndarray:
        self.calls.append(text)
        return np.zeros(1600, np.float32)


class BusyPlayer:
    def __init__(self):
        self.playing = False
        self.stopped = 0
        self.pushed = 0

    def push(self, x):
        self.playing = True
        self.pushed += 1

    def stop(self):
        self.stopped += 1
        self.playing = False

    def busy(self, tail: float = 0.0) -> bool:
        return self.playing

    def save(self):
        pass


def make_svc(directory: Path, out: str = "test.wav"):
    a = argparse.Namespace(history_dir=str(directory), no_history=False, barge_in=True, no_aec=True,
                           out=out, wav="", speed=1.15, threads=1, tts="kokoro")
    svc = server.VoiceService.__new__(server.VoiceService)
    svc.init_state(a)
    svc.rec = None
    svc.voice = FakeVoice()
    svc.player = BusyPlayer()
    return svc


class TestSingleVoiceAndPipeline(unittest.TestCase):
    def test_default_tts_prefers_single_bilingual_voice(self):
        with tempfile.TemporaryDirectory() as td:
            m = Path(td)
            self.assertEqual(engine.default_tts(env={}, models_dir=m), "matcha")
            (m / "kokoro-multi-lang-v1_1").mkdir()
            (m / "kokoro-multi-lang-v1_1" / "model.onnx").write_bytes(b"x")
            self.assertEqual(engine.default_tts(env={}, models_dir=m), "kokoro")
            (m / "kokoro-int8-multi-lang-v1_1").mkdir()
            (m / "kokoro-int8-multi-lang-v1_1" / "model.int8.onnx").write_bytes(b"x")
            self.assertEqual(engine.default_tts(env={}, models_dir=m), "kokoro-int8")
            (m / "matcha-icefall-zh-en").mkdir()
            (m / "matcha-icefall-zh-en" / "model-steps-3.onnx").write_bytes(b"x")
            (m / "vocos-16khz-univ.onnx").write_bytes(b"x")
            self.assertEqual(engine.default_tts(env={}, models_dir=m), "matcha-zh-en")
            self.assertEqual(engine.default_tts(env={"AV_TTS_ENGINE": "auto"}, models_dir=m), "auto")

    def test_natural_phrasing_clean_and_trim_silence(self):
        import talk
        # 短句一口气说完，不再逢逗号硬切
        self.assertEqual(server.split_speech("好的，已经打开 VS Code 了。"), ["好的，已经打开 VS Code 了。"])
        # 长段首句在气口切分降首响，后续按整句连贯输出
        long_txt = "我已经把刚才发现的三个主要性能瓶颈全部排查完毕了，接下来先切换极速中英双语模型。然后去掉冗余静音并重新启动服务，马上就能感受到像真人一样流利。"
        pieces = server.split_speech(long_txt)
        self.assertGreaterEqual(len(pieces), 2)
        self.assertLessEqual(len(pieces[0]), 26)
        # 科技词驼峰拆词防 OOV 跳词
        cleaned = talk.Voice.clean("CangjieVoice 已经用 DeepSeek 打开 VS Code 了。")
        self.assertIn("仓颉 Voice", cleaned)
        self.assertIn("Deep Seek", cleaned)
        self.assertIn("V S Code", cleaned)
        # 首尾过长死静音被裁剪
        sr = 16000
        padded = np.concatenate([np.zeros(sr, np.float32), np.full(sr // 2, 0.2, np.float32), np.zeros(sr, np.float32)])
        trimmed = talk.Voice.trim_edge_silence(padded, sr)
        self.assertLess(len(trimmed), int(sr * 0.7))
        self.assertGreater(len(trimmed), int(sr * 0.5))

    def test_say_pipeline_and_short_phrase_cache(self):
        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td), out="x.wav")
            svc.say("opencode", "第一句先告诉你核心结论，已经彻底修好了。第二句补充一下细节，后面还有需要随时告诉我。")
            self.assertGreaterEqual(len(svc.voice.calls), 2)
            # 同一句短礼貌回复走缓存，不再重复合成
            svc.say("CangjieVoice", "不客气，随时叫我。")
            n_before = len(svc.voice.calls)
            svc.say("CangjieVoice", "不客气，随时叫我。")
            self.assertEqual(len(svc.voice.calls), n_before)


class TestAppIndexAndInstant(unittest.TestCase):
    def test_windows_index_aliases_lnk_reg_path_uwp_and_sites(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Visual Studio Code.lnk").write_bytes(b"lnk")
            (root / "指尖时光.lnk").write_bytes(b"lnk")
            (root / "Uninstall VSCode.lnk").write_bytes(b"lnk")
            idx = apps.AppIndex(
                platform="win32",
                roots=[root],
                which_fn=lambda name: r"C:\Windows\System32\notepad.exe" if name == "notepad" else None,
                reg_reader=lambda: [("WeChat", r"C:\WeChat\WeChat.exe")],
                uwp_reader=lambda: [("Microsoft Store", "Microsoft.WindowsStore_8wekyb3d8bbwe!App")],
            )
            r_vsc = idx.resolve("VS Code")
            self.assertEqual(r_vsc.kind, "path")
            self.assertTrue(r_vsc.target.endswith("Visual Studio Code.lnk"))
            self.assertEqual(idx.resolve("指尖时光").kind, "path")
            self.assertEqual(idx.resolve("微信").target, r"C:\WeChat\WeChat.exe")
            self.assertEqual(idx.resolve("记事本").kind, "command")
            self.assertEqual(idx.resolve("Microsoft Store").kind, "uwp")
            self.assertTrue(idx.resolve("Microsoft Store").target.startswith("shell:AppsFolder\\"))
            self.assertEqual(idx.resolve("B站").target, "https://www.bilibili.com")
            self.assertEqual(idx.resolve("example.com").target, "https://example.com")

    def test_a_slow_store_list_holds_nobody_up(self):
        """Windows 商店应用的名单读一次要好几秒：没读完时，问“是不是软件”马上答；明说要打开、别处又没有，才等它。"""
        ready, reads = threading.Event(), []
        self.addCleanup(ready.set)
        idx = apps.AppIndex(platform="win32", roots=[], which_fn=lambda _: None, reg_reader=lambda: [("微信", "C:/微信.exe")],
                            uwp_reader=lambda: (reads.append(1), ready.wait(20), [("照片", "Photos!App")])[2])
        t = time.monotonic()
        idx.warm()
        self.assertFalse(idx.resolve("照片", wait=False).known)
        self.assertEqual(idx.resolve("微信").target, "C:/微信.exe")      # 说了打开，手头就有：不等
        self.assertEqual(idx.resolve("B站").kind, "url")
        self.assertLess(time.monotonic() - t, 5)
        threading.Timer(0.2, ready.set).start()
        self.assertEqual(idx.resolve("照片").target, "shell:AppsFolder\\Photos!App")
        self.assertTrue(idx.resolve("照片", wait=False).known)
        self.assertEqual(len(reads), 1)

    def test_old_list_is_used_while_it_is_read_again(self):
        """名单旧了在后台重扫，这句话照旧的答；刚装的软件，明说要打开就等扫完。"""
        gate, scans, have = threading.Event(), [], [("微信", "C:/微信.exe")]
        self.addCleanup(gate.set)
        idx = apps.AppIndex(platform="win32", roots=[], which_fn=lambda _: None, uwp_reader=lambda: [("照片", "Photos!App")],
                            reg_reader=lambda: (scans.append(1), len(scans) == 1 or gate.wait(20), list(have))[2])
        self.assertTrue(idx.resolve("照片").known)
        idx._built_at = time.monotonic() - idx.ttl - 1
        have.append(("新装的那个", "C:/新装的那个.exe"))
        t = time.monotonic()
        self.assertTrue(idx.resolve("微信", wait=False).known)
        self.assertFalse(idx.resolve("新装的那个", wait=False).known)
        self.assertLess(time.monotonic() - t, 5)
        threading.Timer(0.2, gate.set).start()
        self.assertEqual(idx.resolve("新装的那个").target, "C:/新装的那个.exe")
        self.assertTrue(idx.resolve("照片", wait=False).known)      # 重扫没把商店应用丢了
        self.assertEqual(len(scans), 2)

    def test_store_list_that_failed_is_read_again_later(self):
        """刚开机太慢、没读成：不能从此当成一个商店应用都没有。"""
        out = [subprocess.TimeoutExpired("powershell", 1), mock.Mock(stdout="照片\tPhotos!App\n")]
        idx = apps.AppIndex(platform="win32", roots=[], which_fn=lambda _: None, reg_reader=lambda: [("微信", "C:/微信.exe")])
        with mock.patch.object(apps.sys, "platform", "win32"), mock.patch.object(apps.subprocess, "run", side_effect=out) as run:
            self.assertFalse(idx.resolve("照片").known)
            self.assertFalse(idx.resolve("照片").known)
            self.assertEqual(run.call_count, 1)      # 也不句句都去试
            idx._uwp_retry = 0.0
            self.assertEqual(idx.resolve("照片").kind, "uwp")

    def test_macos_and_linux_index(self):
        with tempfile.TemporaryDirectory() as td:
            mac_dir = Path(td) / "Applications"
            mac_dir.mkdir()
            (mac_dir / "Visual Studio Code.app").mkdir()
            mac_idx = apps.AppIndex(platform="darwin", roots=[mac_dir], which_fn=lambda _: None)
            r_mac = mac_idx.resolve("vscode")
            self.assertEqual((r_mac.kind, r_mac.target), ("app_name", "Visual Studio Code"))

            lin_dir = Path(td) / "desktop"
            lin_dir.mkdir()
            (lin_dir / "org.code.desktop").write_text(
                "[Desktop Entry]\nName=Visual Studio Code\nName[zh_CN]=代码编辑器\nExec=code %F\n", encoding="utf-8"
            )
            (lin_dir / "hidden.desktop").write_text(
                "[Desktop Entry]\nName=HiddenApp\nNoDisplay=true\nExec=hidden\n", encoding="utf-8"
            )
            lin_idx = apps.AppIndex(platform="linux", roots=[lin_dir], which_fn=lambda _: None)
            r_lin = lin_idx.resolve("代码编辑器")
            self.assertEqual((r_lin.kind, r_lin.target), ("desktop_id", "org.code"))
            self.assertEqual(lin_idx.resolve("HiddenApp").kind, "raw")

    def test_instant_router_switch_and_open(self):
        router = InstantRouter()
        m1 = router.route("切到 VS Code", Platform.WINDOWS)
        self.assertIsNotNone(m1)
        self.assertEqual(m1.dsl, ['open "VS Code"'])
        m2 = router.route("switch to Chrome", Platform.MACOS)
        self.assertIsNotNone(m2)
        self.assertEqual(m2.dsl, ['open "Chrome"'])


class TestUnifiedTextInputAndCourtesy(unittest.TestCase):
    def test_post_input_unified_stream_muted_and_interrupt(self):
        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td), out="")
            svc.muted = True  # 即使麦克风静音，打字依然正常投递
            srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                # GET / 返回带打字输入框的统一界面
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", "/")
                resp = c.getresponse()
                html = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn('id="txt"', html)
                self.assertIn("/input", html)

                # POST /input 进入同一条 listen 队列与 history（带 source="text"）
                svc.listeners["opencode"] = 1
                c.request("POST", "/input", body=json.dumps({"text": "打开 VS Code"}).encode("utf-8"),
                          headers={"Content-Type": "application/json"})
                r2 = c.getresponse()
                body = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertTrue(body["ok"])
                self.assertEqual(svc.listen("opencode", 1.0), "打开 VS Code")
                last = svc.history.query()[-1]
                self.assertEqual(last["source"], "text")
                self.assertEqual(last["text"], "打开 VS Code")
                self.assertIn("[文字]", svc.history.markdown())

                # agent 正在说话时，打字也能立即打断并归属到 heard_during_say
                out = {}
                t_say = threading.Thread(target=lambda: out.setdefault("r", svc.say("opencode", "这是一段很长的语音。")), daemon=True)
                t_say.start()
                deadline = time.time() + 2.0
                while not (svc.speaking_agent == "opencode" and svc.player.playing) and time.time() < deadline:
                    time.sleep(0.01)
                res_int = svc.submit_text("换成英文版本", interrupt=True)
                t_say.join(5)
                self.assertTrue(res_int["interrupted"])
                self.assertEqual(out["r"], {"interrupted": True, "heard": "换成英文版本"})
                c.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_courtesy_reply_idle_vs_active_and_disable_flag(self):
        self.assertEqual(server.courtesy_reply("不用了，谢谢。"), "不客气，随时叫我。")
        self.assertEqual(server.courtesy_reply("Thanks a lot!"), "不客气，随时叫我。")
        self.assertEqual(server.courtesy_reply("你好"), "我在，你说。")
        self.assertEqual(server.courtesy_reply("帮我写个快排代码"), "")

        with tempfile.TemporaryDirectory() as td:
            svc = make_svc(Path(td), out="x.wav")
            svc.gate.replied("弄好了。")        # 刚跟它打过交道，这声谢才是对它说的
            # 空闲态收到“不用了，谢谢。” -> 立即本地礼貌回应，绝不冷场
            with mock.patch.object(server.engine, "transcribe", return_value="不用了，谢谢。"):
                svc.got_speech(np.zeros(4000, np.float32), 0.2)
            svc.wait_async_idle(timeout=5)
            items = svc.history.query()
            self.assertEqual([i["role"] for i in items[-2:]], ["user", "agent"])
            self.assertEqual(items[-1]["text"], "不客气，随时叫我。")

            # 活跃态（有 agent 在听）-> 不抢话，正常投递给 agent
            svc.last_courtesy = 0.0
            svc.listeners["opencode"] = 1
            with mock.patch.object(server.engine, "transcribe", return_value="谢谢你"):
                svc.got_speech(np.zeros(4000, np.float32), 0.2)
            self.assertEqual(svc.listen("opencode", 1.0), "谢谢你")

            # AV_COURTESY=0 关闭本地快答
            svc.listeners.clear()
            svc.last_listen = 0.0
            svc.last_courtesy = 0.0
            with mock.patch.dict(os.environ, {"AV_COURTESY": "0"}):
                self.assertEqual(svc.maybe_courtesy_reply("谢谢"), "")


class TestHousekeeperAndFrameRelease(unittest.TestCase):
    def test_housekeeper_cleans_temp_rotates_log_and_expires_history(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            tmp_dir = base / "tmp"
            hist_dir = base / "history"
            tmp_dir.mkdir()
            hist_dir.mkdir()
            now = 1_800_000_000.0

            # 1) 孤儿截屏临时文件/目录：超过 10 分钟删除，刚创建的保留，无关文件不动
            old_file = tmp_dir / "desktop-cap-old.img"
            old_file.write_bytes(b"old")
            os.utime(old_file, (now - 900, now - 900))
            old_dir = tmp_dir / "desktop-cap-olddir"
            old_dir.mkdir()
            (old_dir / "shot.png").write_bytes(b"png")
            os.utime(old_dir, (now - 900, now - 900))
            fresh_file = tmp_dir / "desktop-cap-fresh.img"
            fresh_file.write_bytes(b"new")
            os.utime(fresh_file, (now - 30, now - 30))
            other_file = tmp_dir / "other-app.tmp"
            other_file.write_bytes(b"keep")
            os.utime(other_file, (now - 9000, now - 9000))

            # 2) 超限日志轮转
            log_path = base / "server.log"
            log_path.write_bytes(b"A" * 2048)

            # 3) 超期历史文件
            old_day = time.strftime("%Y-%m-%d", time.localtime(now - 45 * 86400))
            new_day = time.strftime("%Y-%m-%d", time.localtime(now - 2 * 86400))
            (hist_dir / f"{old_day}.jsonl").write_text("{}\n", encoding="utf-8")
            (hist_dir / f"{old_day}.md").write_text("# old\n", encoding="utf-8")
            (hist_dir / f"{new_day}.jsonl").write_text("{}\n", encoding="utf-8")

            hk = housekeeper.Housekeeper(
                history_dir=hist_dir, log_path=log_path, tmp_dir=tmp_dir,
                temp_ttl_s=600, log_max_bytes=1024, history_keep_days=30,
            )
            rep = hk.run_once(now=now)
            self.assertEqual(rep["temp_removed"], 2)
            self.assertTrue(rep["log_rotated"])
            self.assertEqual(rep["history_removed"], 2)
            self.assertFalse(old_file.exists())
            self.assertFalse(old_dir.exists())
            self.assertTrue(fresh_file.exists())
            self.assertTrue(other_file.exists())
            self.assertEqual(log_path.stat().st_size, 0)
            self.assertTrue((base / "server.log.1").is_file())
            self.assertTrue((hist_dir / f"{new_day}.jsonl").is_file())
            # keep_days=0 永不删历史
            self.assertEqual(housekeeper.cleanup_old_history(hist_dir, keep_days=0, now=now), 0)

    def test_runner_releases_frame_buffers_on_finish(self):
        import gc
        import weakref

        b = FakeBackend()
        refs = []
        runner = DesktopRunner(b, FakePlanner(responses=['done "ok"\n']), instant=False)
        orig_obs = runner.observe

        def spy_obs():
            f, e = orig_obs()
            refs.append(weakref.ref(f))
            return f, e

        runner.observe = spy_obs
        rep = runner.run("看看屏幕")
        self.assertEqual(rep.done, "ok")
        self.assertTrue(refs)
        # 清掉 FakePlanner 自己留下的测试引用后，runner 内部不得再残留任何 ScreenFrame
        runner.planner.requests.clear()
        gc.collect()
        self.assertTrue(all(r() is None for r in refs))


if __name__ == "__main__":
    unittest.main()
