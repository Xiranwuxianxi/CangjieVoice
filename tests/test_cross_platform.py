"""三端（Windows / macOS / Linux）兼容性的离线测试：只读源码、建临时目录，不编译、不联网。

  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import av  # noqa: E402  只用标准库，导入无副作用
import install  # noqa: E402  main() 有 __name__ 保护，导入不会改任何配置

TAURI = ROOT / "app" / "src-tauri"


def rust_fns(src, name):
    """返回 {cfg 条件或 None: 函数体} —— 同名函数按 #[cfg(...)] 区分。"""
    out = {}
    pat = re.compile(r"((?:#\[[^\]]*\]\s*\n)*)fn " + re.escape(name) + r"\b[^{]*\{", re.M)
    for m in pat.finditer(src):
        cfg = re.search(r"#\[cfg\(([^)]*)\)\]", m.group(1))
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        out[cfg.group(1) if cfg else None] = src[m.end():i - 1]
    return out


def preceding_attr(src, needle):
    """needle 所在行的上一行（去空白）。"""
    lines = src.splitlines()
    for i, line in enumerate(lines):
        if needle in line:
            return lines[i - 1].strip() if i else ""
    raise AssertionError(f"源码里找不到 {needle!r}")


class TauriConfTest(unittest.TestCase):
    def setUp(self):
        self.conf = json.loads((TAURI / "tauri.conf.json").read_text("utf-8"))

    def test_identifier_not_app_suffix(self):
        ident = self.conf["identifier"]
        self.assertFalse(ident.endswith(".app"), ident)
        self.assertEqual(ident, "local.agentvoice.desktop")

    def test_icons_cover_all_platforms(self):
        icons = self.conf["bundle"]["icon"]
        for need in ("icons/icon.ico", "icons/icon.icns", "icons/icon.png"):
            self.assertIn(need, icons)
        for rel in icons:
            self.assertTrue((TAURI / rel).is_file(), rel)

    def test_window_is_manually_resizable_with_handles(self):
        win = self.conf["app"]["windows"][0]
        self.assertTrue(win["resizable"])
        self.assertLessEqual(win["minWidth"], 240)
        self.assertLessEqual(win["minHeight"], 80)
        caps = json.loads((TAURI / "capabilities" / "default.json").read_text("utf-8"))
        self.assertIn("core:window:allow-start-resize-dragging", caps["permissions"])
        html = (ROOT / "app" / "ui" / "index.html").read_text("utf-8")
        self.assertIn("startResizeDragging", html)


class MainRsTest(unittest.TestCase):
    def setUp(self):
        self.src = (TAURI / "src" / "main.rs").read_text("utf-8")

    def test_has_both_cfg_branches(self):
        self.assertIn("#[cfg(windows)]", self.src)
        self.assertIn("#[cfg(unix)]", self.src)

    def test_port_unchanged(self):
        self.assertRegex(self.src, r"const PORT: u16 = 8765;")
        self.assertIn("[127, 0, 0, 1]", self.src)

    def test_windows_only_items_are_gated(self):
        self.assertEqual(preceding_attr(self.src, "use std::os::windows::process::CommandExt"), "#[cfg(windows)]")
        self.assertEqual(preceding_attr(self.src, "const CREATE_NO_WINDOW"), "#[cfg(windows)]")
        self.assertEqual(preceding_attr(self.src, "use std::os::unix::process::CommandExt"), "#[cfg(unix)]")
        # 每处 creation_flags 都必须在 Windows 分支里：要么紧跟 cfg 属性，要么在 cfg(windows) 函数体内
        win_bodies = "".join(b for c, b in rust_fns(self.src, "kill_server").items() if c == "windows")
        for line in self.src.splitlines():
            if "creation_flags(" in line and line.strip() not in win_bodies:
                self.assertEqual(preceding_attr(self.src, line.strip()), "#[cfg(windows)]", line)

    def test_a_frozen_service_is_replaced_but_a_slow_start_is_not(self):
        """端口通着也可能是卡死了。没答过话的（还在载入模型）不算；答过又连着不吭声的才结束它。"""
        watch = rust_fns(self.src, "watch")[None]
        self.assertIn("else if alive", watch)
        self.assertRegex(watch, r"silent >= [3-9]")
        self.assertIn("watch(&mut child)", rust_fns(self.src, "keep_server")[None])
        self.assertIn("GET /health", rust_fns(self.src, "answers")[None])

    def test_find_python_per_platform(self):
        fns = rust_fns(self.src, "find_python")
        self.assertEqual(set(fns), {"windows", "unix"})
        self.assertIn('"Scripts"', fns["windows"])
        self.assertIn('"python.exe"', fns["windows"])
        unix = fns["unix"]
        self.assertIn('"bin"', unix)
        venv = unix[unix.index('".venv"'):]
        self.assertLess(venv.index('"python3"'), venv.index('"python"'))
        self.assertIn('PathBuf::from("python3")', unix)  # 系统 python3 兜底

    def test_kill_per_platform(self):
        fns = rust_fns(self.src, "kill_server")
        self.assertEqual(set(fns), {"windows", "unix"})
        self.assertIn('"taskkill"', fns["windows"])
        self.assertNotIn('"/T"', fns["windows"])      # 连整棵树一起掐，会把用语音打开的记事本也关掉
        self.assertIn('"python.exe"', fns["windows"])
        self.assertIn("CREATE_NO_WINDOW", fns["windows"])
        unix = fns["unix"]
        self.assertNotIn("taskkill", unix)
        self.assertIn('"-TERM"', unix)
        self.assertIn('format!("-{pid}")', unix)  # 先按进程组
        self.assertIn("pid.to_string()", unix)  # 失败回退单个进程
        self.assertNotIn("taskkill", rust_fns(self.src, "stop_spawned_server")[None])

    def test_spawn_server(self):
        body = rust_fns(self.src, "spawn_server")[None]
        self.assertIn("find_python(&root)", body)
        self.assertIn("process_group(0)", body)
        self.assertEqual(preceding_attr(self.src, "cmd.process_group(0)"), "#[cfg(unix)]")
        self.assertEqual(preceding_attr(self.src, "cmd.creation_flags(CREATE_NO_WINDOW)"), "#[cfg(windows)]")
        self.assertNotRegex(self.src, r"try_clone\(\)\s*\.unwrap\(\)")

    def test_find_root(self):
        body = rust_fns(self.src, "find_root")[None]
        self.assertIn("AGENTVOICE_HOME", body)
        self.assertIn("search_up", body)
        self.assertIn("server.py", rust_fns(self.src, "search_up")[None])

    def test_no_placeholders(self):
        for p in (TAURI / "src" / "main.rs", ROOT / "av", ROOT / "av.py", ROOT / "install.py"):
            self.assertNotRegex(p.read_text("utf-8"), r"\b(TODO|FIXME|XXX)\b", p.name)


class AvShellTest(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / "av").read_bytes()
        self.text = self.raw.decode("utf-8")

    def test_lf_and_shebang(self):
        self.assertTrue(self.text.startswith("#!/bin/sh"))
        self.assertNotIn(b"\r\n", self.raw)

    def test_lookup_order(self):
        code = "\n".join(l for l in self.text.splitlines() if not l.lstrip().startswith("#"))
        order = [".venv/bin/python3", ".venv/bin/python\"", ".venv/Scripts/python.exe", "exec python3 "]
        pos = [code.find(s) for s in order]
        self.assertTrue(all(p >= 0 for p in pos), pos)
        self.assertEqual(pos, sorted(pos))
        self.assertIn("command -v python3", self.text)

    @unittest.skipUnless(shutil.which("sh"), "没有 sh")
    def test_runs_venv_bin_python(self):
        """临时目录里放假的 .venv/bin/python3 / python，确认 av 按顺序选中并透传参数。"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            shutil.copy2(ROOT / "av", d / "av")
            (d / ".venv" / "bin").mkdir(parents=True)

            def fake(name, tag):
                p = d / ".venv" / "bin" / name
                p.write_bytes(f'#!/bin/sh\necho "{tag} $*"\n'.encode())
                p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                return p

            def run():
                r = subprocess.run([shutil.which("sh"), str(d / "av"), "status", "x y"], capture_output=True,
                                   timeout=30)
                return r.stdout.decode("utf-8", "replace").strip()

            p3 = fake("python3", "bin-python3")
            fake("python", "bin-python")
            out = run()
            self.assertTrue(out.startswith("bin-python3 "), out)
            self.assertTrue(out.endswith("av.py status x y"), out)
            p3.unlink()
            self.assertTrue(run().startswith("bin-python "))


class AvPyPathsTest(unittest.TestCase):
    def test_app_candidates(self):
        r = Path("/r")
        rel = r / "app" / "src-tauri" / "target" / "release"
        self.assertEqual(av.app_candidates(r, "win32"), [rel / "cangjievoice.exe", rel / "agentvoice.exe"])
        self.assertEqual(av.app_candidates(r, "darwin"),
                         [rel / "bundle" / "macos" / "CangjieVoice.app" / "Contents" / "MacOS" / "cangjievoice",
                          rel / "bundle" / "macos" / "AgentVoice.app" / "Contents" / "MacOS" / "agentvoice",
                          rel / "cangjievoice", rel / "agentvoice"])
        self.assertEqual(av.app_candidates(r, "linux"), [rel / "cangjievoice", rel / "agentvoice"])

    def test_find_app(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            rel = d / "app" / "src-tauri" / "target" / "release"
            self.assertIsNone(av.find_app(d, "linux"))
            rel.mkdir(parents=True)
            (rel / "agentvoice").write_bytes(b"")
            self.assertEqual(av.find_app(d, "linux"), rel / "agentvoice")
            self.assertEqual(av.find_app(d, "darwin"), rel / "agentvoice")
            self.assertIsNone(av.find_app(d, "win32"))
            mac = rel / "bundle" / "macos" / "CangjieVoice.app" / "Contents" / "MacOS"
            mac.mkdir(parents=True)
            (mac / "cangjievoice").write_bytes(b"")
            self.assertEqual(av.find_app(d, "darwin"), mac / "cangjievoice")  # .app 包优先
            (rel / "agentvoice.exe").write_bytes(b"")
            self.assertEqual(av.find_app(d, "win32"), rel / "agentvoice.exe")  # 只有旧名编译产物时兜底
            (rel / "cangjievoice.exe").write_bytes(b"")
            self.assertEqual(av.find_app(d, "win32"), rel / "cangjievoice.exe")

    def test_find_venv_python(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            self.assertEqual(av.find_venv_python(d, "linux"), Path(sys.executable))  # 没有 venv 用当前解释器
            (d / ".venv" / "bin").mkdir(parents=True)
            (d / ".venv" / "bin" / "python").write_bytes(b"")
            self.assertEqual(av.find_venv_python(d, "linux"), d / ".venv" / "bin" / "python")
            (d / ".venv" / "bin" / "python3").write_bytes(b"")
            self.assertEqual(av.find_venv_python(d, "darwin"), d / ".venv" / "bin" / "python3")
            (d / ".venv" / "Scripts").mkdir()
            (d / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
            self.assertEqual(av.find_venv_python(d, "win32"), d / ".venv" / "Scripts" / "pythonw.exe")
            self.assertEqual(av.find_venv_python(d, "linux"), d / ".venv" / "bin" / "python3")

    def test_windows_detach_kept(self):
        src = (ROOT / "av.py").read_text("utf-8")
        self.assertIn("Win32_Process", src)  # Windows 仍经 WMI 脱离进程树
        self.assertIn("creationflags=subprocess.CREATE_NO_WINDOW", src)
        self.assertIn("start_new_session=True", src)  # Unix 独立会话
        self.assertIn("http://127.0.0.1:8765", src)


class InstallPathsTest(unittest.TestCase):
    def test_launcher_path(self):
        r = Path("/r")
        self.assertEqual(install.launcher_path(r, windows=True), r / "av.cmd")
        self.assertEqual(install.launcher_path(r, windows=False), r / "av")
        self.assertEqual(install.AV_CMD, str(ROOT / ("av.cmd" if os.name == "nt" else "av")))
        self.assertTrue(Path(install.AV_CMD).is_file())

    def test_ensure_executable_skipped_on_windows(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "av"
            p.write_text("#!/bin/sh\n")
            self.assertFalse(install.ensure_executable(p, windows=True))
            self.assertFalse(install.ensure_executable(Path(d) / "missing", windows=False))

    @unittest.skipIf(os.name == "nt", "Windows 没有 Unix 可执行位")
    def test_ensure_executable_unix(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "av"
            p.write_text("#!/bin/sh\n")
            p.chmod(0o644)
            self.assertTrue(install.ensure_executable(p, windows=False))
            self.assertTrue(os.access(p, os.X_OK))
            self.assertFalse(install.ensure_executable(p, windows=False))  # 已经可执行就不再改

    def test_agent_config_paths_unchanged(self):
        h = install.HOME
        self.assertEqual({k: v[0] for k, v in install.MCP.items()}, {
            "Claude Code": h / ".claude", "opencode": h / ".config" / "opencode",
            "Gemini CLI": h / ".gemini", "Codex": h / ".codex"})
        self.assertEqual(install.SKILL_DIRS, {
            "Claude Code": h / ".claude" / "skills", "pi": h / ".pi" / "agent" / "skills",
            "opencode": h / ".config" / "opencode" / "skills", "Codex": h / ".codex" / "skills",
            "Gemini CLI": h / ".gemini" / "skills"})
        src = (ROOT / "install.py").read_text("utf-8")
        for frag in ('["mcp", "servers", NAME]', '{"type": "local", "command": [AV_CMD, "mcp"], "enabled": True}',
                     '{"command": AV_CMD, "args": ["mcp"], "timeout": 600000}',
                     '{"type": "stdio", "command": AV_CMD, "args": ["mcp"], "env": {}}',
                     'HOME / ".codex" / "config.toml"', "tool_timeout_sec = 600"):
            self.assertIn(frag, src)


if __name__ == "__main__":
    unittest.main()
