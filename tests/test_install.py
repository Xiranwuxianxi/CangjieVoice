"""装和第一次用：下模型时说清楚卡在哪、自己接着试；没麦克风、放错地方说得出来；发布页写明下哪一个。纯离线。"""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import io
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import certs  # noqa: E402
import engine  # noqa: E402
import first_run  # noqa: E402
import mirrors  # noqa: E402
import settings_store  # noqa: E402
import updates  # noqa: E402

GOOD = bytes(range(256)) * 1200


class Site:
    """本机的假下载站：前 broken 次只给一半就断。"""

    def __init__(self, case, broken=0):
        self.ranges, self.broken, me = [], broken, self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                r = self.headers.get("Range") or ""
                me.ranges.append(r)
                start = int(re.search(r"\d+", r).group()) if r else 0
                self.send_response(206 if r else 200)
                self.send_header("Content-Length", str(len(GOOD) - start))
                self.end_headers()
                me.broken -= 1
                self.wfile.write(GOOD[start:start + (len(GOOD) - start) // 2] if me.broken >= 0 else GOOD[start:])

        web = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        case.addCleanup(web.server_close)
        case.addCleanup(web.shutdown)
        for name, value in (("BASE", f"http://127.0.0.1:{web.server_port}"),
                            ("NEEDED", (("x/silero_vad.onnx", "silero_vad.onnx", "silero_vad.onnx", len(GOOD), hashlib.sha256(GOOD).hexdigest()),))):
            p = mock.patch.object(first_run, name, value)
            p.start()
            case.addCleanup(p.stop)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def test_every_reason_is_said_in_plain_words(self):
        for e, says in ((urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), "没连上网"), (TimeoutError("timed out"), "几个下载地址"),
                        (urllib.error.URLError(ConnectionRefusedError(61, "refused")), "自己接着试"), (OSError(errno.ENOSPC, "No space left"), "磁盘满了"),
                        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "bad cert")), "证书不对"), (PermissionError(13, "denied"), "杀毒软件"),
                        (mirrors.WrongFile("x"), "核对不上"), (urllib.error.HTTPError("u", 504, "Gateway", None, None), "几个下载地址")):
            with self.subTest(e=e):
                said = first_run.trouble(e)
                self.assertIn(says, said)
                self.assertNotRegex(said, r"关掉杀毒|关闭杀毒|代理|热点|点一下|[Ee]rror|Errno|SSL|DNS")

    def test_a_cut_line_goes_on_from_where_it_was(self):
        site, m = Site(self, broken=2), first_run.Models(self.dir)
        with mock.patch.object(mirrors.time, "sleep"):
            m._run()
        self.assertEqual(("", GOOD), (m.error, (self.dir / "silero_vad.onnx").read_bytes()))
        self.assertEqual(site.ranges[0], "")
        self.assertTrue(all(r.startswith("bytes=") for r in site.ranges[1:]))

    def test_it_tries_again_by_itself(self):
        Site(self)
        m, real, runs = first_run.Models(self.dir), first_run.Models._run, []

        def run(me):
            runs.append(1)
            if len(runs) == 1:
                me.busy, me._why = False, "没连上网。网好了，它会自己接着下。"
                return None
            return real(me)

        with mock.patch.object(first_run.Models, "_run", run), mock.patch.object(first_run, "RETRY_S", (0.05,)):
            m.start()
            for _ in range(200):
                if (self.dir / "silero_vad.onnx").is_file() and not m.busy:
                    break
                time.sleep(0.02)
        self.assertEqual((2, ""), (len(runs), m.error))

    def test_full_disk_is_noticed_before_downloading(self):
        site, m = Site(self), first_run.Models(self.dir)
        with mock.patch.object(first_run.shutil, "disk_usage", return_value=mock.Mock(free=1000)):
            m._run()
        self.assertIn("磁盘满了", m.error)
        self.assertEqual([], site.ranges)

    def test_what_was_already_there_counts(self):
        Site(self)
        (self.dir / "silero_vad.onnx.part").write_bytes(GOOD[:1000])
        m = first_run.Models(self.dir)
        with mock.patch.object(first_run.Models, "_fetch", lambda *a: None):
            m._run()
        self.assertEqual((1000, len(GOOD)), (m.got, m.total))

    def test_time_left_follows_the_real_speed(self):
        m, now = first_run.Models(self.dir), time.monotonic()
        m.total, m.got = 300, 100
        self.assertIsNone(m.left())
        m._pace.extend([(now - 10, 0), (now, 100)])
        self.assertAlmostEqual(20, m.left(), delta=1)


class Place:
    """一个假的下载地址。kind：good / dead（不答话）/ slow / wrong（大小对、内容错）/ page（报错页）/ whole（不管从哪接都从头给）/ cut（给 cut 个字节就断）。"""

    def __init__(self, case, kind="good", cut=0, data=GOOD):
        self.kind, self.cut, self.data, self.asked, me = kind, cut, data, [], self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                span = self.headers.get("Range") or ""
                me.asked.append(span)
                if me.kind == "dead":
                    time.sleep(4)
                    return
                data = {"wrong": bytes(len(me.data)), "page": b"<html>busy</html>"}.get(me.kind, me.data)
                at = int(re.search(r"\d+", span).group()) if span and me.kind != "whole" else 0
                self.send_response(206 if at else 200)
                if at:
                    self.send_header("Content-Range", f"bytes {at}-{len(data) - 1}/{len(data)}")
                self.send_header("Content-Length", str(len(data) - at))
                self.end_headers()
                try:
                    if me.kind == "slow":
                        while at < len(data):
                            self.wfile.write(data[at:at + 8000])
                            at += 8000
                            time.sleep(0.05)
                    else:
                        self.wfile.write(data[at:at + me.cut] if me.cut and span else data[at:at + me.cut] if me.cut and len(me.asked) > 1 else data[at:])
                except OSError:
                    pass

        web = ThreadingHTTPServer(("127.0.0.1", 0), H)
        web.daemon_threads = True
        web.handle_error = lambda *a: None
        threading.Thread(target=web.serve_forever, daemon=True).start()
        case.addCleanup(web.server_close)
        case.addCleanup(web.shutdown)
        self.url = f"http://127.0.0.1:{web.server_port}/"


class MirrorTests(unittest.TestCase):
    """用户定的：模型要自己下好，不让人选、不让人点。用真的本机网站试，每一种坏法都要自己走到底。"""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.part = Path(d.name) / "a.part"
        for k, v in {"FIRST_S": 2.0, "PROBE_S": 2.0, "WAIT_S": 2.0, "LOOK_S": 0.5, "BETTER": 4.0}.items():
            p = mock.patch.object(mirrors, k, v)
            p.start()
            self.addCleanup(p.stop)

    def go(self, github, one, two, pick="auto", have=0):
        for p in (mock.patch.object(mirrors, "MIRRORS", {"github": github.url, "mirror1": one.url, "mirror2": two.url}), mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        route = mirrors.Route(lambda: pick)
        if have:
            self.part.write_bytes(GOOD[:have])
        route.begin("a", len(GOOD))
        route.pull("a", self.part, len(GOOD), hashlib.sha256(GOOD).hexdigest())
        self.assertEqual(GOOD, self.part.read_bytes())
        return route

    def test_official_first_and_nobody_else_is_asked(self):
        one, two = Place(self), Place(self)
        self.assertEqual("github", self.go(Place(self), one, two).at)
        self.assertEqual([], one.asked + two.asked)

    def test_official_blocked(self):
        self.assertEqual("mirror2", self.go(Place(self, "dead"), Place(self, "dead"), Place(self)).at)

    def test_official_crawls(self):
        two = Place(self)
        self.assertEqual("mirror2", self.go(Place(self, "slow"), Place(self, "dead"), two).at)
        self.assertTrue(any(two.asked), "下过的要接着下，不从头来")

    def test_slow_everywhere_stays_put(self):
        """慢可是在走：别处不快一倍就不换来换去。"""
        one, two = Place(self, "slow"), Place(self, "slow")
        self.assertEqual("github", self.go(Place(self, "slow"), one, two).at)
        self.assertTrue(one.asked and two.asked)
        self.assertLessEqual(len(one.asked), 5)      # 越看越稀，不是一直去比

    def test_a_wrong_file_is_never_used(self):
        for kind in ("wrong", "page", "whole"):
            with self.subTest(kind=kind):
                self.part.unlink(missing_ok=True)
                r = self.go(Place(self, "dead"), Place(self, kind), Place(self, "slow" if kind == "wrong" else "good"), have=1000 if kind == "whole" else 0)
                self.assertEqual("mirror2", r.at)

    def test_a_break_in_the_middle(self):
        self.go(Place(self, cut=70_000), Place(self), Place(self, "dead"), have=0)

    def test_a_pinned_address_is_the_only_one(self):
        gh, one, two = Place(self), Place(self), Place(self)
        self.assertEqual("mirror1", self.go(gh, one, two, pick="mirror1").at)
        self.assertEqual([], gh.asked + two.asked)

    def test_all_dead_gives_the_reason_and_leaves_what_is_there(self):
        with self.assertRaises(OSError):
            self.go(Place(self, "dead"), Place(self, "dead"), Place(self, "dead"), have=5000)
        self.assertEqual(GOOD[:5000], self.part.read_bytes())

    def test_nothing_is_said_until_it_has_failed_for_a_while(self):
        m = first_run.Models(self.part.parent)
        m._failed(TimeoutError())
        self.assertEqual("", m.error)
        m._stuck -= first_run.SAY_S
        self.assertIn("自己接着试", m.error)
        m._count("a", 10)
        self.assertEqual("", m.error)
        m._failed(OSError(errno.ENOSPC, "full"))      # 这个得他来办，马上说
        self.assertIn("磁盘满了", m.error)

    def test_the_old_model_works_until_the_new_one_is_complete_and_checked(self):
        """真下一遍：先给错的，再给对的。核对过、解开、放到位之前，用的一直是旧的。"""
        d = self.part.parent
        old, new = d / "sherpa-onnx-x-asr-old", d / first_run.XASR
        for f in [old / n for n in engine.XASR_FILES] + [d / "silero_vad.onnx", d / "vocos-16khz-univ.onnx", d / "matcha-icefall-zh-en/model-steps-3.onnx"]:
            f.parent.mkdir(exist_ok=True)
            f.write_bytes(b"x")
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w:bz2") as t:
            for n in engine.XASR_FILES:
                i = tarfile.TarInfo(f"{new.name}/{n}")
                i.size = 3
                t.addfile(i, io.BytesIO(b"new"))
        data = b.getvalue()
        site = Place(self, "wrong", data=data)
        need = [n if n[1] != new.name else (*n[:3], len(data), hashlib.sha256(data).hexdigest()) for n in first_run.NEEDED]
        with mock.patch.object(first_run, "NEEDED", need), mock.patch.object(first_run, "BASE", site.url), mock.patch("builtins.print"), mock.patch.object(mirrors.time, "sleep"):
            m = first_run.Models(d)
            self.assertTrue(m.ready())      # 旧的在，照常能听
            self.assertEqual([new.name], [n[1] for n in m.missing()])
            m._run()
            self.assertEqual((old.name, False, True), (engine._xasr_dir(d), new.exists(), m.ready()))
            site.kind = "good"
            seen, real = [], tarfile.TarFile.extractall

            def unpack(*a, **k):
                seen.append(engine._xasr_dir(d))
                real(*a, **k)
                seen.append(engine._xasr_dir(d))
            with mock.patch.object(tarfile.TarFile, "extractall", unpack):
                m._run()
        self.assertEqual([old.name, old.name], seen)
        self.assertEqual((new.name, []), (engine._xasr_dir(d), m.missing()))
        (new / engine.XASR_FILES[0]).unlink()      # 缺一个文件也不算齐
        self.assertEqual(old.name, engine._xasr_dir(d))

    def test_the_choice_is_only_in_settings(self):
        page = (ROOT / "app/ui/settings.html").read_text("utf-8")
        for v in mirrors.PICKS:
            self.assertIn(f'data-v="{v}"', page)
        self.assertIn("镜像是别人办的", page)
        s = settings_store.SettingsStore.memory()
        s.update({"preferences": {"download_from": "mirror2"}})
        self.assertEqual("mirror2", first_run._from(s)())
        with self.assertRaises(settings_store.SettingsError):
            s.update({"preferences": {"download_from": "https://example.com/"}})


class CertificateTests(unittest.TestCase):
    """真实量到的：根证书少的 Windows 上，浏览器能上网，Python 却说所有网站的证书都不对。"""

    def test_windows_checks_with_its_own_store(self):
        lib = mock.Mock()
        with mock.patch.dict(sys.modules, {"truststore": lib}):
            with mock.patch.object(certs.sys, "platform", "win32"):
                self.assertTrue(certs.use_system())
            with mock.patch.object(certs.sys, "platform", "linux"):
                self.assertFalse(certs.use_system())
        lib.inject_into_ssl.assert_called_once()

    def test_without_the_library_checking_stays_on(self):
        """没装、装坏了：退回 Python 原来的核对，绝不是不核对。"""
        broken = mock.Mock()
        broken.inject_into_ssl.side_effect = OSError("坏了")
        for lib in (None, broken):
            with self.subTest(lib=lib):
                with mock.patch.dict(sys.modules, {"truststore": lib}), mock.patch.object(certs.sys, "platform", "win32"), mock.patch("builtins.print"):
                    self.assertFalse(certs.use_system())
                c = ssl.create_default_context()
                self.assertEqual((ssl.CERT_REQUIRED, True), (c.verify_mode, c.check_hostname))

    @unittest.skipUnless(shutil.which("openssl"), "这台机器没有 openssl，造不出假证书")
    def test_a_self_made_certificate_is_refused(self):
        """三个系统都真连一次：换了核对的办法以后，来路不明的证书照样不认。"""
        with tempfile.TemporaryDirectory() as d:
            pem = Path(d) / "a.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                            "-keyout", str(pem), "-out", str(Path(d) / "c.pem")], check=True, capture_output=True, timeout=60)
            c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            c.load_cert_chain(Path(d) / "c.pem", pem)
            web = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
            web.handle_error = lambda *a: None
            web.socket = c.wrap_socket(web.socket, server_side=True)
            threading.Thread(target=web.serve_forever, daemon=True).start()
            try:
                go = ("import certs, ssl, sys, urllib.request, urllib.error\nprint('system', certs.use_system())\n"
                      "try: urllib.request.build_opener(urllib.request.ProxyHandler({})).open(sys.argv[1], timeout=20); print('LET IN')\n"
                      "except urllib.error.URLError as e: print('refused', isinstance(e.reason, ssl.SSLCertVerificationError))")
                out = subprocess.run([sys.executable, "-c", go, f"https://localhost:{web.server_port}/"], cwd=ROOT, capture_output=True, text=True, timeout=60)
            finally:
                web.shutdown()
                web.server_close()
        self.assertIn("refused True", out.stdout, out.stderr)
        if sys.platform == "win32" and importlib.util.find_spec("truststore"):
            self.assertIn("system True", out.stdout)

    def test_every_process_that_goes_online_does_it(self):
        for f in ("server.py", "fast_chat.py", "desktop/cli.py"):
            self.assertRegex((ROOT / f).read_text("utf-8"), r"def main\([^\n]*\n(?:    (?!ap |args).*\n){0,4}?.*certs.*\n?.*use_system\(\)", f)
        self.assertIn("truststore", (ROOT / "requirements.txt").read_text("utf-8"))

    def test_nobody_turns_checking_off(self):
        for f in [*ROOT.glob("*.py"), *(ROOT / "desktop").glob("*.py"), *(ROOT / "packaging").rglob("*.py")]:
            self.assertNotRegex(f.read_text("utf-8"), r"CERT_NONE|_create_unverified|check_hostname\s*=\s*False", f.name)


class WhereItIsTests(unittest.TestCase):
    def test_running_from_the_disk_image_is_noticed(self):
        home = Path.home()
        for at, says in (("/Volumes/CangjieVoice/CangjieVoice.app", "disk"), ("/private/var/folders/x/AppTranslocation/1/d/CangjieVoice.app", "loose"),
                         (str(home / "Downloads/CangjieVoice.app"), "loose"), ("/Applications/CangjieVoice.app", ""), (str(home / "Applications/CangjieVoice.app"), "")):
            with self.subTest(at=at), mock.patch.object(first_run, "app_path", return_value=Path(at)):
                self.assertEqual(says, first_run.misplaced())
        with mock.patch.object(first_run, "app_path", return_value=None):
            self.assertEqual("", first_run.misplaced())

    def test_when_nothing_comes_he_can_pick_the_address_right_there(self):
        """语音模型没下好时设置页还用不了，所以这时在引导页上也得能换。只认那几个地址。"""
        s, models = settings_store.SettingsStore.memory(), mock.Mock()
        self.assertTrue(first_run.act(s, {"action": "from", "value": "mirror1"}, models)["ok"])
        self.assertEqual("mirror1", first_run._from(s)())
        models.start.assert_called_once()
        self.assertFalse(first_run.act(s, {"action": "from", "value": "https://evil.example/"}, models)["ok"])
        self.assertEqual("mirror1", first_run._from(s)())
        models.start.assert_called_once()

    def test_no_key_yet_still_gets_in(self):
        """真实走到的：语音模型都好了，手上没密钥的人还卡在贴密钥那一页，Windows 上连圆环都不出来。"""
        s, ready = settings_store.SettingsStore.memory(), mock.Mock()
        ready.ready.return_value, ready.status.return_value = True, {"ready": True}
        with mock.patch.object(first_run, "permissions", return_value={}):
            see = lambda: (first_run.status(s, ready)["done"], first_run.status(s, ready)["later"], first_run.Flow().window(s, ready)["left"])      # noqa: E731
            self.assertEqual((False, False, True), see())
            self.assertTrue(first_run.act(s, {"action": "later"})["ok"])
            self.assertEqual((True, True, False), see())
            self.assertFalse(first_run.status(s, ready)["key"]["ok"])      # 没接就是没接，不说接上了
            s.update({"chat": {"base_url": "http://x/v1", "api_key": "k", "model": "m"}})
            self.assertEqual((True, False, False), see())

    def test_only_known_sites_are_opened(self):
        """页面只能点名“哪一家”，开哪个网址由这边定。"""
        self.assertLessEqual(set(first_run.SITES), set(settings_store.PROVIDER_PRESETS))
        with mock.patch.object(first_run.webbrowser, "open") as go:
            self.assertTrue(first_run.act(None, {"action": "site", "preset": "deepseek"})["ok"])
            self.assertFalse(first_run.act(None, {"action": "site", "preset": "https://evil.example"})["ok"])
        go.assert_called_once_with("https://platform.deepseek.com/api_keys")

    def test_microphone_trouble_never_breaks_the_guide(self):
        first_run._mic_seen[:] = -1e9, ""
        self.addCleanup(first_run._mic_seen.__setitem__, slice(None), [-1e9, ""])
        with mock.patch.object(first_run.sys, "platform", "linux"), mock.patch.object(first_run, "_mic_linux", side_effect=OSError("x")) as ask:
            self.assertEqual("", first_run.mic_problem())
            self.assertEqual("", first_run.mic_problem())
        ask.assert_called_once()      # 引导页一秒多来问一次，不能次次都去查

    def test_only_loopback_of_the_speaker_is_no_microphone(self):
        for out, says in (("0\talsa_output.pci.monitor\tx\n", "none"), ("0\ta.monitor\tx\n1\talsa_input.usb\tx\n", "")):
            with mock.patch.object(first_run.shutil, "which", return_value="/usr/bin/pactl"), \
                    mock.patch.object(first_run.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=out)):
                self.assertEqual(says, first_run._mic_linux())

    def test_the_page_can_say_all_of_it(self):
        page = (ROOT / "app/ui/welcome.html").read_text("utf-8")
        s = first_run.status(settings_store.SettingsStore.memory())
        for k in ("mic", "misplaced", "hands_off"):
            self.assertIn(k, s)
            self.assertIn(f"r.{k}", page)
        for w in ("没找到麦克风", "先把它搬进“应用程序”", "大约还要", "不用管它"):
            self.assertIn(w, page)

    def test_a_stuck_download_is_seen_without_scrolling(self):
        """真实看到的：768 高的屏幕上，出错的那行在窗口最底下，被切掉一半。"""
        page = (ROOT / "app/ui/welcome.html").read_text("utf-8")
        self.assertRegex(page, r'if \(m\.error && !\$\("key"\)\.value.*\$\("sKey"\)\.before\(\$\("sModel"\)\)')
        self.assertIn("它会自己接着试", page)
        fold = page[page.index('<details id="byHand" hidden>'):].split("</details>")[0]      # 都下不动了才露出来的那一栏
        self.assertNotRegex(page.replace(fold, ""), "国内镜像|换一个下载地址|再试</button>")      # 平时不要人选地址、点重试
        for v in mirrors.PICKS:
            self.assertIn(f'data-v="{v}"', fold)
        self.assertIn(".aside > p:not(.msg)", page)      # 真实看到的：栏里“怎么办”那几句也被藏掉，只剩一排文件名


class ReleasePageTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("release_notes", ROOT / "packaging/release_notes.py")
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.guide = (ROOT / "packaging/release-notes.md").read_text("utf-8")

    def test_each_person_gets_one_link_and_twice_is_once(self):
        page = self.m.join("修了几处", self.guide, "a/b", "v1.2.0")
        for f in updates.ASSETS.values():
            self.assertEqual(1, page.count(f"https://github.com/a/b/releases/download/v1.2.0/{f}"))
        self.assertTrue(page.rstrip().endswith("修了几处"))
        self.assertEqual(page, self.m.join(page, self.guide, "a/b", "v1.2.0"))
        self.assertNotRegex(page, r"[{}]")

    def test_people_who_already_have_it_do_not_see_it(self):
        page = self.m.join("修了几处", self.guide, "a/b", "v1.2.0")
        self.assertEqual("修了几处", updates._GUIDE.sub("", page).strip())

    def test_nobody_is_told_to_lower_their_guard(self):
        for p in ("packaging/release-notes.md", "packaging/macos/安装说明.txt", "README.md", "README.zh-CN.md", "app/ui/welcome.html", "app/ui/starting.html"):
            self.assertNotRegex((ROOT / p).read_text("utf-8"), r"spctl|xattr|(?:关掉|关闭|停用)(?:杀毒|防火墙|SmartScreen|Gatekeeper)|(?:disable|turn off) (?:your )?(?:antivirus|Gatekeeper|SmartScreen)")


class WindowsInstallerTests(unittest.TestCase):
    TEXT = (ROOT / "packaging/windows/installer.nsi").read_text("utf-8-sig")

    def test_both_languages_say_everything(self):
        said = {w: {n for n, at in re.findall(r"LangString (\w+) \$\{LANG_(\w+)\}", self.TEXT) if at == w} for w in ("SIMPCHINESE", "ENGLISH")}
        self.assertEqual(said["SIMPCHINESE"], said["ENGLISH"])
        used = set(re.findall(r'"\$\((\w+)\)"', self.TEXT))
        self.assertLessEqual(used, said["ENGLISH"])

    def test_it_does_not_open_behind_the_browser(self):
        """真实走到的：浏览器铺满时点了“仍要运行”，安装窗口开在后面，像没反应。"""
        self.assertIn("!define MUI_CUSTOMFUNCTION_GUIINIT InFront", self.TEXT)
        self.assertLess(self.TEXT.index("MUI_CUSTOMFUNCTION_GUIINIT"), self.TEXT.index("!insertmacro MUI_LANGUAGE"))      # 晚了就不算数
        up, down = (self.TEXT.index(f"SetWindowPos(p $HWNDPARENT, p {n},") for n in (-1, -2))
        self.assertLess(up, down)      # 放上去就放开，不一直压着别的窗口

    def test_settings_go_only_when_someone_says_yes(self):
        ask, wipe = self.TEXT.index("$(Wipe)\" /SD IDNO IDNO keep"), self.TEXT.index('RMDir /r "$LOCALAPPDATA\\AgentVoice"')
        self.assertLess(ask, wipe)
        self.assertIn("MB_DEFBUTTON2", self.TEXT)      # 随手按回车是留着
        self.assertEqual(1, self.TEXT.count('"$LOCALAPPDATA\\AgentVoice"'))      # 装和更新都不碰：模型、整理好的那份、登记过的声音全在里面
        for word in ("登记过的声音", "enrolled voices"):
            self.assertIn(word, self.TEXT)


class StartingPageTests(unittest.TestCase):
    HTML = (ROOT / "app/ui/starting.html").read_text("utf-8")

    def test_it_stands_alone(self):
        self.assertNotRegex(self.HTML, r'(?:src|href)="|@import|url\(')
        self.assertIn('role="status"', self.HTML)
        self.assertIn("prefers-reduced-motion", self.HTML)
        shell = (ROOT / "app/src-tauri/src/pages.rs").read_text("utf-8")
        for w in ("taken", "slow"):
            self.assertIn(f'"{w}"', shell)
        self.assertIn("function why(", self.HTML)

    @unittest.skipUnless(shutil.which("node"), "没有 node")
    def test_script_has_no_syntax_error(self):
        code = re.search(r"<script>(.*?)</script>", self.HTML, re.S).group(1)
        r = subprocess.run(["node", "--check", "-"], input=code, capture_output=True, text=True, timeout=120)
        self.assertEqual(0, r.returncode, r.stderr)


if __name__ == "__main__":
    unittest.main()
