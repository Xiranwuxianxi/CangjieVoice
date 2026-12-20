"""Arke 原生支持、文件夹强置顶可见、虚拟光标防假死/高DPI缩放、以及 UIA/点击精准度测试（全离线）。

覆盖：
1. Arke settings.json 解析（session_windows / session / recent）、list_open_folders 合并 Arke+Explorer 按 Z 序排序；
2. open_folder 复用已打开 Arke/Explorer 窗口强置前、新开尊重 Arke 默认处理器（不传 CREATE_NO_WINDOW）并轮询置前；
3. Win32CursorOverlay 高 DPI 缩放渲染（1.0 默认兼容 / 1.75 放大 / 预乘 Alpha 约束）、静态帧缓存、消息泵与 HWND_TOPMOST 代码核查；
4. uia.records_to_elements：350ms 默认超时、120 上限、HelpText 补齐空名输入框、过滤超大容器、有名称图片与短文本补充且不挤占交互控件；
5. desktop/runner.py click_element 交互控件优先于纯 label 节点，apps/instant 支持 Arke 与 Tabbit Browser。
"""
from __future__ import annotations

import inspect
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop import apps, cursor, explorer, instant  # noqa: E402
from desktop.backends import uia, windows as win_backend  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.protocol import ElementTable, ExecutionMode, Platform, ScreenFrame, UIElement  # noqa: E402
from desktop.runner import DesktopRunner, match_element  # noqa: E402


class TestArkeAndFolderFront(unittest.TestCase):
    def test_parse_arke_settings_and_merge_z_order(self):
        raw = {
            "open_folders_in_arke": True,
            "session_windows": [
                {
                    "tabs": [
                        {"panes": [r"E:\Opc\Wallpapermaker\云端奶油烘焙屋\宣传发布包_Social"], "active_pane": 0},
                        {"panes": [r"D:\Stroage\OneDrive"], "active_pane": 0},
                    ],
                    "active": 0,
                }
            ],
            "recent": [r"E:\Fallback\Backup_Social"],
        }
        parsed = explorer.parse_arke_settings(raw)
        self.assertTrue(parsed["open_folders_in_arke"])
        self.assertEqual(parsed["active_paths"], [r"E:\Opc\Wallpapermaker\云端奶油烘焙屋\宣传发布包_Social"])
        self.assertEqual(len(parsed["all_tabs"]), 2)

        windows = [
            {"hwnd": 200, "title": "宣传发布包_Social - Arke", "class": "ArkeWnd", "process": "arke.exe", "z": 1},
            {"hwnd": 100, "title": "Downloads", "class": "CabinetWClass", "process": "explorer.exe", "z": 4},
        ]
        shell_json = json.dumps([{"title": "Downloads", "path": r"C:\Users\u\Downloads", "selected": [], "hwnd": 100}])
        merged = explorer.list_open_folders(
            platform_name="win32",
            runner=lambda _cmd: shell_json,
            window_lister=lambda: windows,
            arke_settings=parsed,
        )
        self.assertEqual([m["app"] for m in merged], ["arke", "explorer"])
        self.assertEqual(merged[0]["path"], r"E:\Opc\Wallpapermaker\云端奶油烘焙屋\宣传发布包_Social")
        self.assertEqual(merged[0]["hwnd"], 200)
        self.assertEqual(len(merged[0]["tabs"]), 2)

        # 只有 Arke 时跳过 PowerShell Shell.Application 查询
        called = []
        only_arke = explorer.list_open_folders(
            platform_name="win32",
            runner=lambda cmd: called.append(cmd) or "[]",
            window_lister=lambda: [windows[0]],
            arke_settings=parsed,
        )
        self.assertEqual(called, [])
        self.assertEqual(len(only_arke), 1)
        self.assertEqual(only_arke[0]["app"], "arke")

    def test_open_folder_reuses_and_raises_existing_arke_window(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "宣传发布包_Social"
            folder.mkdir()
            fronted = []
            opened = []
            res = explorer.open_folder(
                str(folder),
                platform_name="win32",
                opener=lambda p: opened.append(p),
                list_open=lambda: [{"title": folder.name, "path": str(folder), "hwnd": 999, "app": "arke"}],
                front=lambda h: fronted.append(h) or True,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["reused"])
            self.assertTrue(res["brought_to_front"])
            self.assertEqual(res["app"], "arke")
            self.assertEqual(fronted, [999])
            self.assertEqual(opened, [])

    def test_open_folder_launches_and_polls_to_bring_to_front(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "MyMedia"
            folder.mkdir()
            polls = [
                [],
                [{"hwnd": 777, "title": "MyMedia - Arke", "class": "ArkeWnd", "process": "arke.exe", "z": 2}],
            ]
            idx = {"n": 0}

            def fake_lister():
                i = min(idx["n"], len(polls) - 1)
                idx["n"] += 1
                return polls[i]

            fronted = []
            opened = []
            res = explorer.open_folder(
                str(folder),
                platform_name="win32",
                opener=lambda p: opened.append(p),
                list_open=lambda: [],
                window_lister=fake_lister,
                front=lambda h: fronted.append(h) or True,
                sleep=lambda _: None,
                timeout=0.5,
                interval=0.05,
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["reused"])
            self.assertTrue(res["brought_to_front"])
            self.assertEqual(res["app"], "arke")
            self.assertEqual(opened, [str(folder)])
            self.assertEqual(fronted, [777])

    def test_apps_and_instant_recognize_arke_and_tabbit(self):
        self.assertTrue(instant._is_browser("Tabbit Browser.exe", "小红书 - 页问"))
        self.assertFalse(instant._is_browser("arke.exe", "Chrome 下载 - Arke"))
        self.assertIn("Tabbit Browser", apps.APP_ALIAS_TABLE["浏览器"]["win32"])
        self.assertIn("Arke", apps.APP_ALIAS_TABLE["arke"]["win32"])


class TestVirtualCursorVisibilityAndScale(unittest.TestCase):
    def test_dpi_scale_canvas_render_and_static_cache(self):
        self.assertEqual(cursor.dpi_to_scale(96), 1.0)
        self.assertEqual(cursor.dpi_to_scale(168), 1.75)
        self.assertEqual(cursor.dpi_to_scale(300), cursor.MAX_SCALE)
        self.assertEqual(cursor.scaled_canvas(1.0), (cursor.CANVAS_W, cursor.CANVAS_H, cursor.HOTSPOT_X, cursor.HOTSPOT_Y))

        hi_w, hi_h, _, _ = cursor.scaled_canvas(1.75)
        self.assertGreater(hi_w, cursor.CANVAS_W)
        img1 = cursor.render_cursor_bgra(theme="cyan", scale=1.75)
        img2 = cursor.render_cursor_bgra(theme="cyan", scale=1.75)
        self.assertEqual(img1.shape, (hi_h, hi_w, 4))
        self.assertIs(img1, img2)  # 静态帧缓存命中同一数组
        # 预乘 Alpha 合法性：B/G/R <= A
        self.assertTrue(np.all(img1[..., 0] <= img1[..., 3]))
        self.assertTrue(np.all(img1[..., 1] <= img1[..., 3]))
        self.assertTrue(np.all(img1[..., 2] <= img1[..., 3]))

    def test_win32_overlay_has_message_pump_topmost_and_hit_overrides(self):
        self.assertEqual(cursor.cursor_wndproc_override(cursor.WM_NCHITTEST), cursor.HTTRANSPARENT)
        self.assertEqual(cursor.cursor_wndproc_override(cursor.WM_MOUSEACTIVATE), cursor.MA_NOACTIVATE)
        self.assertIsNone(cursor.cursor_wndproc_override(0x0001))

        src = inspect.getsource(cursor.Win32CursorOverlay._run)
        self.assertIn("PeekMessageW", src)
        self.assertIn("DispatchMessageW", src)
        self.assertIn("SetWindowPos", src)
        self.assertIn("_HWND_TOPMOST", src)
        self.assertIn("SetProcessDpiAwarenessContext", inspect.getsource(cursor.Win32CursorOverlay._enable_dpi_awareness))


class TestUIAAndClickPrecision(unittest.TestCase):
    def test_uia_defaults_helptext_container_filter_and_supplements(self):
        self.assertGreaterEqual(uia.DEFAULT_TIMEOUT, 0.30)
        self.assertGreaterEqual(uia.MAX_ELEMENTS, 100)
        self.assertGreaterEqual(win_backend.TYPE_FOCUS_DELAY, 0.05)

        records = [
            # 超大容器应被过滤
            uia.UIARecord(50000, "整页容器", (0, 0, 2400, 1500), enabled=True),
            # 空名输入框靠 HelpText 补齐名称
            uia.UIARecord(50004, "", (100, 200, 500, 250), enabled=True, help_text="填写标题会有更多赞哦"),
            # 标准按钮
            uia.UIARecord(50000, "上传图文", (100, 300, 260, 350), enabled=True),
            # 按钮内部的重复文字节点（落在按钮内部，应被去重）
            uia.UIARecord(50020, "上传图文", (110, 310, 240, 340), enabled=True),
            # 独立的网页短文本点击项（补充为 label）
            uia.UIARecord(50020, "定时发布", (400, 310, 500, 340), enabled=True),
            # 无名装饰图应被丢弃
            uia.UIARecord(50006, "", (600, 300, 640, 340), enabled=True),
            # 有名图标按钮保留为 button
            uia.UIARecord(50006, "添加表情", (700, 300, 740, 340), enabled=True),
        ]
        els = uia.records_to_elements(records, screen=(2520, 1680))
        names = [e.name for e in els]
        self.assertNotIn("整页容器", names)
        self.assertIn("填写标题会有更多赞哦", names)
        self.assertEqual(names.count("上传图文"), 1)
        self.assertIn("定时发布", names)
        self.assertIn("添加表情", names)
        # 标准交互控件排在补充候选之前
        btn_idx = next(i for i, e in enumerate(els) if e.name == "上传图文")
        lbl_idx = next(i for i, e in enumerate(els) if e.name == "定时发布")
        self.assertLess(btn_idx, lbl_idx)

    def test_click_element_prefers_interactive_over_label(self):
        table = ElementTable([
            UIElement(1, "label", "发布笔记", (100, 100, 120, 40), enabled=True),
            UIElement(2, "button", "发布笔记", (100, 200, 120, 40), enabled=True),
        ])
        el, _, _, _ = match_element("发布笔记", table)
        self.assertIsNotNone(el)
        self.assertEqual(el.id, 2)
        self.assertEqual(el.role, "button")

    def test_clamp_point_keeps_clicks_inside_bounds_and_screen(self):
        px, py = win_backend.clamp_point(100, 100, bounds=(100, 100, 40, 20), screen=(2520, 1680), inset=2)
        self.assertEqual((px, py), (102, 102))


if __name__ == "__main__":
    unittest.main()
