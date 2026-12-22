"""独立虚拟 AI 鼠标光标与无抢占虚拟点击测试（离线可跑 + 原子还原验证）。

覆盖：
1. desktop/cursor.py 贝塞尔平滑轨迹、矢量预乘 BGRA 渲染（指针 + 涟漪 + 双击双环 + 淡出 alpha）
2. VirtualCursor 控制器（move_to / pulse / click_at / drag_to / demo / configure / disable）
3. DesktopRunner 自动联动虚拟光标（drive / background / dry-run preview_dry_run）
4. WindowsBackend._click_at 原子 SendInput 还原用户物理鼠标位置（restore_cursor=True vs False）
5. desktop/cli.py MCP desktop_cursor 工具与 CLI cursor 子命令
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop import cli, cursor  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.backends.linux import LinuxBackend  # noqa: E402
from desktop.backends.macos import MacOSBackend  # noqa: E402
from desktop.backends.windows import WindowsBackend  # noqa: E402
from desktop.protocol import ActionCommand, ExecutionMode  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


class RecordingOverlay(cursor._OverlayBase):
    native = False

    def __init__(self):
        self.moves: list[tuple[int, int]] = []
        self.pulses: list[tuple[int, int, str, float]] = []
        self.themes: list[str] = []
        self.hidden = 0

    def move(self, x: int, y: int) -> None:
        self.moves.append((x, y))

    def pulse(self, x: int, y: int, kind: str = "left", ripple_ms: float = 240.0) -> None:
        self.pulses.append((x, y, kind, ripple_ms))

    def set_theme(self, theme: str) -> None:
        self.themes.append(theme)

    def hide(self) -> None:
        self.hidden += 1


class TestVirtualCursor(unittest.TestCase):
    def test_bezier_glide_and_premultiplied_bgra_render(self):
        pts = cursor.bezier_glide((100, 100), (500, 300), duration_ms=120.0, fps=60)
        self.assertGreaterEqual(len(pts), 4)
        self.assertEqual(pts[-1], (500, 300))
        self.assertEqual(cursor.bezier_glide((100, 100), (500, 300), duration_ms=0.0), [(500, 300)])

        # 人手节奏自适应耗时：短距轻快、跨屏沉稳不瞬移，且支持 0ms 关闭
        short_ms = cursor.adaptive_motion_ms((100, 100), (140, 110), base_ms=220.0)
        far_ms = cursor.adaptive_motion_ms((100, 100), (1800, 950), base_ms=220.0)
        self.assertGreater(far_ms, short_ms)
        self.assertGreaterEqual(short_ms, 130.0)
        self.assertLessEqual(far_ms, 380.0)
        self.assertEqual(cursor.adaptive_motion_ms((100, 100), (500, 500), base_ms=0.0), 0.0)

        # 正常指针渲染 + 点击涟漪 + 双击双环 + 透明度淡出
        plain = cursor.render_cursor_bgra(theme="cyan", ripple_progress=0.0, alpha=1.0)
        self.assertEqual(plain.shape, (cursor.CANVAS_H, cursor.CANVAS_W, 4))
        self.assertEqual(plain.dtype, np.uint8)
        self.assertGreater(int(plain[..., 3].max()), 200)
        # 预乘 Alpha 约束：每个像素 B/G/R <= A
        self.assertTrue(np.all(plain[..., 0] <= plain[..., 3]))
        self.assertTrue(np.all(plain[..., 1] <= plain[..., 3]))
        self.assertTrue(np.all(plain[..., 2] <= plain[..., 3]))

        rip = cursor.render_cursor_bgra(theme="emerald", ripple_progress=0.45, ripple_kind="double", alpha=1.0)
        self.assertGreater(int((rip[..., 3] > 0).sum()), int((plain[..., 3] > 0).sum()))

        faded = cursor.render_cursor_bgra(theme="amber", ripple_progress=0.0, alpha=0.2)
        self.assertLessEqual(int(faded[..., 3].max()), 60)

    def test_virtual_cursor_controller_and_runner_hooks(self):
        ov = RecordingOverlay()
        cur = cursor.VirtualCursor(
            cursor.CursorConfig(enabled=True, theme="cyan", motion_ms=60.0, ripple_ms=180.0),
            overlay=ov,
            sleep=lambda _: None,
            native=False,
        )
        backend = FakeBackend()
        runner = DesktopRunner(backend, planner=None, mode=ExecutionMode.DRIVE, confirm=lambda *_: True, cursor=cur)
        rep = runner.act("click 500 500\ndouble 250 250\ndrag 100 100 300 300", mode=ExecutionMode.DRIVE)
        self.assertTrue(rep.ok)
        self.assertGreaterEqual(len(ov.moves), 3)
        self.assertEqual([p[2] for p in ov.pulses], ["left", "double", "left"])

        # 关闭后不再触发移动或涟漪
        ov.moves.clear()
        ov.pulses.clear()
        cur.configure(enabled=False)
        self.assertEqual(ov.hidden, 1)
        runner.act("click 400 400", mode=ExecutionMode.DRIVE)
        self.assertEqual(ov.moves, [])
        self.assertEqual(ov.pulses, [])

    def test_voice_assistant_leaves_mouse_where_it_clicked(self):
        """抖音的通知面板要鼠标停在图标上才显示：点完把鼠标送回原位，面板就收了。"""
        import os
        import fast_chat
        for env, want in ((None, False), ("1", True)):
            with mock.patch.dict(os.environ):
                os.environ.pop("AV_RESTORE_CURSOR", None)
                if env is not None:
                    os.environ["AV_RESTORE_CURSOR"] = env
                wb = WindowsBackend(cursor_glide_ms=0.0, uia=False)
                self.assertTrue(wb.restore_cursor)      # 别的 agent 当后台助理用时，照旧送回去
                brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(api_key="t"))
                with mock.patch("desktop.backends.create_backend", return_value=wb):
                    self.assertIs(brain._get_desktop_runner().backend.restore_cursor, want)

    def test_windows_atomic_click_restores_user_cursor(self):
        wb = WindowsBackend(cursor_glide_ms=0.0, uia=False, restore_cursor=True, click_settle_ms=0.0)
        sent_batches: list[list] = []
        with mock.patch.object(wb, "screen_size", return_value=(1920, 1080)), \
             mock.patch.object(wb, "cursor_position", return_value=(100, 200)), \
             mock.patch.object(wb, "_send", side_effect=lambda batch: sent_batches.append(batch)):
            wb._click_at(960, 540, "left", 1)
        self.assertEqual([len(b) for b in sent_batches], [1, 1, 1, 1])
        self.assertNotEqual(sent_batches[0][0].u.mi.dx, sent_batches[-1][0].u.mi.dx)

        # 关闭 restore_cursor 时保持 3 条事件（[move(target), down, up]）
        wb.restore_cursor = False
        sent_batches.clear()
        with mock.patch.object(wb, "screen_size", return_value=(1920, 1080)), \
             mock.patch.object(wb, "cursor_position", return_value=(100, 200)), \
             mock.patch.object(wb, "_send", side_effect=lambda batch: sent_batches.append(batch)):
            wb._click_at(960, 540, "left", 1)
        self.assertEqual([len(b) for b in sent_batches], [1, 1, 1])
        sent_batches.clear()
        with mock.patch.object(wb, "screen_size", return_value=(1920, 1080)), \
             mock.patch.object(wb, "_send", side_effect=lambda batch: sent_batches.append(batch)):
            wb._click_at(960, 540, "left", 2)
        self.assertEqual([len(b) for b in sent_batches], [1, 1, 1, 1, 1])
        self.assertEqual(sent_batches[1][0].u.mi.dwFlags, sent_batches[3][0].u.mi.dwFlags)
        self.assertEqual(sent_batches[2][0].u.mi.dwFlags, sent_batches[4][0].u.mi.dwFlags)

    def test_mcp_desktop_cursor_tool(self):
        ov = RecordingOverlay()
        cur = cursor.VirtualCursor(cursor.CursorConfig(motion_ms=0.0), overlay=ov, sleep=lambda _: None, native=False)
        runner = DesktopRunner(FakeBackend(), planner=None, mode=ExecutionMode.DRY_RUN, cursor=cur)
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "desktop_cursor", "arguments": {"action": "config", "theme": "emerald", "motion_ms": 80}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "desktop_cursor", "arguments": {"action": "demo"}}},
        ]
        stdin = io.BytesIO(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"))
        stdout = io.BytesIO()
        cli.mcp_serve(runner, stdin=stdin, stdout=stdout)
        resps = {m["id"]: json.loads(m["result"]["content"][0]["text"])
                 for m in (json.loads(l) for l in stdout.getvalue().decode("utf-8").splitlines() if l.strip())}
        self.assertEqual(resps[1]["virtual_cursor"]["theme"], "emerald")
        self.assertEqual(resps[1]["virtual_cursor"]["motion_ms"], 80.0)
        self.assertTrue(resps[2]["ok"])
        self.assertEqual(len(ov.pulses), 3)

    def test_macos_and_linux_restore_cursor_and_native_overlays(self):
        # 1) macOS Quartz 点击后归位真实鼠标
        mb = MacOSBackend(restore_cursor=True)
        events: list[tuple] = []
        warps: list[tuple[float, float]] = []
        with mock.patch.object(mb, "cursor_position", return_value=(120, 240)), \
             mock.patch.object(mb, "_mouse_event", side_effect=lambda *a: events.append(a)), \
             mock.patch.object(mb, "_warp_to", side_effect=lambda x, y: warps.append((x, y))):
            mb._click(800, 600, "left", 1)
        self.assertEqual(len(events), 3)  # move + down + up
        self.assertEqual(warps, [(120, 240)])

        warps.clear()
        mb.restore_cursor = False
        with mock.patch.object(mb, "cursor_position", return_value=(120, 240)), \
             mock.patch.object(mb, "_mouse_event", side_effect=lambda *a: events.append(a)), \
             mock.patch.object(mb, "_warp_to", side_effect=lambda x, y: warps.append((x, y))):
            mb._click(800, 600, "left", 1)
        self.assertEqual(warps, [])

        # 2) Linux X11 xdotool 单次原子 mousemove restore
        cmd_click = ActionCommand("click", x=640, y=360, button="left")
        self.assertEqual(
            LinuxBackend.xdotool_click_args(cmd_click, restore_cursor=True),
            ["mousemove", "640", "360", "click", "--repeat", "1", "1", "mousemove", "restore"],
        )
        self.assertEqual(
            LinuxBackend.xdotool_click_args(cmd_click, restore_cursor=False),
            ["mousemove", "640", "360", "click", "--repeat", "1", "1"],
        )
        lb = LinuxBackend(session="x11", restore_cursor=True)
        ran: list[list[str]] = []
        with mock.patch.object(lb, "_run", side_effect=lambda a: ran.append(a) or b""):
            lb._drive_xdotool(ActionCommand("type", x=100, y=200, text="hi"))
        self.assertEqual(ran[0], ["xdotool", "mousemove", "100", "200", "click", "1", "mousemove", "restore"])

        # 3) macOS 坐标系换算（Retina 2x：左上物理像素 -> 左下逻辑点）
        ox, oy = cursor.macos_window_origin(1000, 400, screen_h_pt=900.0, scale=2.0)
        self.assertEqual(ox, 500.0 - cursor.HOTSPOT_X)
        self.assertEqual(oy, 900.0 - 200.0 - (cursor.CANVAS_H - cursor.HOTSPOT_Y))

        # 4) MacOSCursorOverlay 子进程 IPC 协议验证
        written: list[str] = []

        class CaptureStdin:
            def write(self, s: str) -> int:
                written.append(s)
                return len(s)

            def flush(self) -> None:
                pass

            def close(self) -> None:
                pass

        class FakeProc:
            def __init__(self):
                self.stdin = CaptureStdin()
                self.stdout = io.StringIO("READY\n")
                self.waited = False

            def wait(self, timeout=None):
                self.waited = True
                return 0

        fp = FakeProc()
        ov = cursor.MacOSCursorOverlay(theme="emerald", idle_hide_s=2.0, spawn=lambda _: fp)
        self.assertTrue(ov._ok)
        ov.move(300, 400)
        ov.pulse(300, 400, kind="double", ripple_ms=200)
        ov.set_theme("amber")
        ov.hide()
        ov.close()
        msgs = [json.loads(l) for l in "".join(written).splitlines() if l.strip()]
        self.assertEqual([m["cmd"] for m in msgs], ["move", "pulse", "theme", "hide", "quit"])
        self.assertEqual(msgs[1]["kind"], "double")
        self.assertTrue(fp.waited)

        # 5) create_native_overlay 无图形会话/禁用时优雅降级
        self.assertFalse(cursor.create_native_overlay(cursor.CursorConfig(enabled=False), "linux").native)
        self.assertFalse(cursor.create_native_overlay(cursor.CursorConfig(enabled=True), "linux", env={}).native)


if __name__ == "__main__":
    unittest.main()


class WallClockRegression(unittest.TestCase):
    def test_real_sleep_reaches_target_promptly(self):
        import time
        overlay = RecordingOverlay()
        cur = cursor.VirtualCursor(cursor.CursorConfig(), overlay=overlay, native=False)
        start = time.perf_counter()
        cur.move_to(400, 300, start=(0, 0), duration_ms=80)
        elapsed = time.perf_counter() - start
        self.assertEqual(overlay.moves[-1], (400, 300))
        self.assertLess(elapsed, 0.3)
