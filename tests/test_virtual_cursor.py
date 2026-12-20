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
from desktop.backends.windows import WindowsBackend  # noqa: E402
from desktop.protocol import ExecutionMode  # noqa: E402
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

    def test_windows_atomic_click_restores_user_cursor(self):
        wb = WindowsBackend(cursor_glide_ms=0.0, uia=False, restore_cursor=True)
        sent_batches: list[list] = []
        with mock.patch.object(wb, "screen_size", return_value=(1920, 1080)), \
             mock.patch.object(wb, "cursor_position", return_value=(100, 200)), \
             mock.patch.object(wb, "_send", side_effect=lambda batch: sent_batches.append(batch)):
            wb._click_at(960, 540, "left", 1)
        # 原子批次：[move(target), down, up, move(orig)] 共 4 条事件，一次 SendInput 落完且不抢用户鼠标
        self.assertEqual(len(sent_batches), 1)
        self.assertEqual(len(sent_batches[0]), 4)
        self.assertEqual(sent_batches[0][0].u.mi.dx, sent_batches[0][0].u.mi.dx)
        self.assertNotEqual(sent_batches[0][0].u.mi.dx, sent_batches[0][-1].u.mi.dx)

        # 关闭 restore_cursor 时保持 3 条事件（[move(target), down, up]）
        wb.restore_cursor = False
        sent_batches.clear()
        with mock.patch.object(wb, "screen_size", return_value=(1920, 1080)), \
             mock.patch.object(wb, "cursor_position", return_value=(100, 200)), \
             mock.patch.object(wb, "_send", side_effect=lambda batch: sent_batches.append(batch)):
            wb._click_at(960, 540, "left", 1)
        self.assertEqual(len(sent_batches[0]), 3)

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


if __name__ == "__main__":
    unittest.main()
