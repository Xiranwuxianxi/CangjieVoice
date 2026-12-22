"""SoM 标注 + #N 点击精度：去重 / 容器 / 角标避让 / DPI 换算 / UIA 遮挡过滤 / 点击前命中测试。纯离线。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop.backends.base import annotate_som  # noqa: E402
from desktop.backends.uia import (UIARecord, drop_occluded, occlusion_suspects,  # noqa: E402
                                  records_to_elements, visible_point)
from desktop.deepseek import frame_image  # noqa: E402
from desktop.protocol import ElementTable, Platform, ScreenFrame, UIElement  # noqa: E402

BUTTON, LISTITEM, TAB = 50000, 50007, 50019


def _overlap(a, b):
    ix = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    iy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return ix > 0 and iy > 0


class AnnotateSomTests(unittest.TestCase):
    def canvas(self, w=1280, h=800):
        return np.full((h, w, 3), 255, np.uint8)

    def test_duplicate_boxes_marked_once(self):
        els = ElementTable([UIElement(1, "listitem", "聊天", (100, 100, 300, 40)),
                            UIElement(2, "button", "聊天", (100, 100, 300, 39))])
        marks = annotate_som(self.canvas(), els)
        self.assertEqual([m["id"] for m in marks], [1])

    def test_container_with_children_not_marked(self):
        els = ElementTable([UIElement(1, "link", "卡片", (100, 100, 400, 300)),
                            UIElement(2, "button", "封面", (110, 110, 380, 200)),
                            UIElement(3, "link", "标题", (110, 320, 380, 60))])
        ids = [m["id"] for m in annotate_som(self.canvas(), els)]
        self.assertEqual(ids, [2, 3])

    def test_dense_list_labels_never_overlap(self):
        # 竖排标签栏：40 个紧挨的 tab + 各自的关闭按钮，角标之间不能互相压住
        items = []
        for i in range(40):
            y = 60 + i * 18
            items.append(UIElement(len(items) + 1, "tab", f"标签{i}", (24, y, 160, 18)))
            items.append(UIElement(len(items) + 1, "button", "关闭", (166, y + 2, 14, 14)))
        marks = annotate_som(self.canvas(1280, 900), ElementTable(items))
        self.assertEqual(len(marks), len(items))
        labels = [m["label"] for m in marks]
        clashes = sum(1 for i in range(len(labels)) for j in range(i) if _overlap(labels[i], labels[j]))
        self.assertLessEqual(clashes, len(labels) // 10)  # 极密集时允许极少数，常规界面为 0

    def test_toolbar_labels_do_not_overlap(self):
        items = [UIElement(i + 1, "button", f"b{i}", (20 + i * 46, 20, 42, 42)) for i in range(20)]
        marks = annotate_som(self.canvas(), ElementTable(items))
        labels = [m["label"] for m in marks]
        self.assertFalse(any(_overlap(labels[i], labels[j]) for i in range(len(labels)) for j in range(i)))

    def test_all_elements_marked_up_to_uia_limit(self):
        items = [UIElement(i + 1, "button", f"b{i}", ((i % 20) * 60, (i // 20) * 60 + 10, 50, 40)) for i in range(120)]
        self.assertEqual(len(annotate_som(self.canvas(1280, 800), ElementTable(items))), 120)

    def test_frame_image_scale_uses_screen_width(self):
        # 截图像素是屏幕尺寸的一半（DPI 不一致），框仍要画在控件真实位置上
        px = np.full((500, 800, 3), 255, np.uint8)
        frame = ScreenFrame(width=1600, height=1000, platform=Platform.WINDOWS, pixels=px)
        els = ElementTable([UIElement(1, "button", "确定", (800, 400, 200, 100))])
        mime, data = frame_image(frame, 1280, "png", 80, els, True)
        from desktop.backends.base import decode_png_rgb
        img = decode_png_rgb(data)
        self.assertEqual(img.shape[:2], (500, 800))
        # 控件 (800,400)-(1000,500) 屏幕像素 → 图上 (400,200)-(500,250)，边框在左边线 x=400
        self.assertTrue((img[225, 400] != 255).any())
        self.assertTrue((img[225, 300] == 255).all())


class OcclusionTests(unittest.TestCase):
    def test_wrapper_listitem_dropped(self):
        recs = [UIARecord(LISTITEM, "雅思作文", (0, 0, 400, 46)), UIARecord(BUTTON, "雅思作文", (0, 0, 400, 45)),
                UIARecord(LISTITEM, "长列表项", (0, 50, 1000, 96)), UIARecord(50005, "链接", (0, 52, 300, 92))]
        els = records_to_elements(recs, screen=(2000, 1200))
        self.assertEqual([(e.role, e.name) for e in els],
                         [("button", "雅思作文"), ("listitem", "长列表项"), ("link", "链接")])

    def test_ghost_tabs_of_collapsed_group_dropped(self):
        # 实测：折叠分组里的标签页不标 offscreen，坐标压在后面可见的标签页上 → 只留靠后（画在上面）的
        recs = [UIARecord(TAB, "分组里的隐藏标签", (48, 1128, 357, 1176)),
                UIARecord(TAB, "可见标签A", (12, 1131, 357, 1179)),
                UIARecord(TAB, "可见标签B", (12, 1185, 357, 1233))]
        els = records_to_elements(recs, screen=(2520, 1680))
        self.assertEqual([e.name for e in els], ["可见标签A", "可见标签B"])

    def test_tabs_survive_truncation_before_page_content(self):
        recs = [UIARecord(BUTTON, f"网页按钮{i}", (400 + (i % 30) * 60, 100 + (i // 30) * 50, 450 + (i % 30) * 60,
                                                   140 + (i // 30) * 50)) for i in range(150)]
        for k in range(40):
            y = 200 + k * 50
            recs.append(UIARecord(TAB, f"标签页{k}", (12, y, 357, y + 48)))
            recs.append(UIARecord(BUTTON, "关闭", (315, y + 6, 351, y + 42)))
        els = records_to_elements(recs, limit=120, screen=(2520, 2400))
        names = [e.name for e in els]
        self.assertEqual(sum(1 for n in names if n.startswith("标签页")), 40)
        self.assertNotIn("关闭", names)  # 标签页里的小按钮让位给网页内容
        self.assertEqual(sum(e.role != "tab" for e in els), 120)  # 标签页另算名额，网页控件一个不少

    def test_suspects_and_renumber(self):
        toolbar = UIElement(1, "button", "搜索标签页", (12, 66, 345, 42))
        hidden = UIElement(2, "tab", "藏在工具栏后的标签", (48, 45, 309, 48))
        visible = UIElement(3, "tab", "可见标签", (48, 201, 309, 48))
        close = UIElement(4, "button", "关闭", (315, 207, 36, 36))  # 和 tab 部分相交，但排在后面
        sus = occlusion_suspects([toolbar, hidden, visible, close])
        self.assertIn(hidden, sus)
        self.assertNotIn(toolbar, sus)
        self.assertNotIn(visible, sus)
        out = drop_occluded([toolbar, hidden, visible, close], [2])
        self.assertEqual([(e.id, e.name) for e in out], [(1, "搜索标签页"), (2, "可见标签"), (3, "关闭")])

    def screen(self, rects):
        """rects：从上到下的 (l,t,r,b) 层，返回命中测试函数（最上层优先）。"""
        def hit(x, y):
            for r in rects:
                if r[0] <= x < r[2] and r[1] <= y < r[3]:
                    return r
            return None
        return hit

    def test_visible_point_ok(self):
        target = (100, 100, 200, 40)
        hit = self.screen([(110, 105, 180, 135), (100, 100, 300, 140)])  # 命中目标里的文字
        self.assertEqual(visible_point(200, 120, target, hit), (200, 120, "ok"))

    def test_visible_point_moves_off_partial_cover(self):
        target = (100, 100, 200, 40)
        cover = (0, 80, 400, 125)  # 工具栏压住目标上半部分（含中心）
        hit = self.screen([cover, (100, 100, 300, 140)])
        x, y, status = visible_point(200, 120, target, hit)
        self.assertEqual(status, "moved")
        self.assertGreaterEqual(y, 125)
        self.assertTrue(100 <= x < 300 and y < 140)

    def test_visible_point_fully_occluded(self):
        # 实测场景：滚上去的标签页，上半压在工具栏行、下半压在“搜索标签页”框下面
        target = (48, 45, 309, 48)
        hit = self.screen([(12, 66, 357, 108), (0, 0, 2520, 66)])
        self.assertEqual(visible_point(202, 69, target, hit)[2], "occluded")
        # 单个更大的控件把目标整个包住时无法和“父容器”区分，按属于目标处理（宁可照常点，不误拒）
        self.assertEqual(visible_point(202, 69, target, self.screen([(0, 0, 2520, 108)]))[2], "ok")

    def test_visible_point_unknown_without_uia(self):
        self.assertEqual(visible_point(5, 6, (0, 0, 10, 10), lambda x, y: None), (5, 6, "unknown"))
        self.assertEqual(visible_point(5, 6, None, lambda x, y: (0, 0, 1, 1)), (5, 6, "unknown"))


if __name__ == "__main__":
    unittest.main()
