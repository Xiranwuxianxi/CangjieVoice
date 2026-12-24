"""装和第一次用：下模型时说清楚卡在哪、自己接着试；没麦克风、放错地方说得出来；发布页写明下哪一个。纯离线。"""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import re
import shutil
import socket
import ssl
import subprocess
import sys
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
import first_run  # noqa: E402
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
        for e, says in ((urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), "没连上网"), (TimeoutError("timed out"), "GitHub"),
                        (urllib.error.URLError(ConnectionRefusedError(61, "refused")), "手机热点"), (OSError(errno.ENOSPC, "No space left"), "磁盘满了"),
                        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "bad cert")), "公司网络"), (PermissionError(13, "denied"), "杀毒软件"),
                        (urllib.error.HTTPError("u", 504, "Gateway", None, None), "GitHub")):
            with self.subTest(e=e):
                said = first_run.trouble(e)
                self.assertIn(says, said)
                self.assertNotRegex(said, r"关掉杀毒|关闭杀毒|[Ee]rror|Errno|SSL|DNS")

    def test_a_cut_line_goes_on_from_where_it_was(self):
        site, m = Site(self, broken=2), first_run.Models(self.dir)
        with mock.patch.object(first_run.time, "sleep"):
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
                me.busy, me.error = False, "没连上网。网好了，它会自己接着下。"
                return None
            return real(me)

        with mock.patch.object(first_run.Models, "_run", run), mock.patch.object(first_run, "RETRY_S", 0.05):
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
        for w in ("没找到麦克风", "先把它搬进“应用程序”", "大约还要", "一直下不动"):
            self.assertIn(w, page)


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

    def test_settings_go_only_when_someone_says_yes(self):
        ask, wipe = self.TEXT.index("$(Wipe)\" /SD IDNO IDNO keep"), self.TEXT.index('RMDir /r "$LOCALAPPDATA\\AgentVoice"')
        self.assertLess(ask, wipe)
        self.assertIn("MB_DEFBUTTON2", self.TEXT)      # 随手按回车是留着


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
        r = subprocess.run(["node", "--check", "-"], input=code, capture_output=True, text=True, timeout=20)
        self.assertEqual(0, r.returncode, r.stderr)


if __name__ == "__main__":
    unittest.main()
