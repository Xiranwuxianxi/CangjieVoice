"""模型强弱自适应能力补偿层测试（离线可跑，纯标准库）。

覆盖：
1. infer_capability：自动识别强/中/弱模型、无视觉降级、自定义 HTTP、环境变量/显式覆写
2. rank_candidate_elements / format_candidate_hints：跳过禁用与敏感控件、输入框意图加权
3. repair_dsl_line：中文伪指令、编号前缀、反引号、单引号、逗号坐标修复
4. ThinkTagFilter：跨 chunk 拆分 `<think>...</think>` 与未闭合思维链剥离
5. ProviderPlanner 端到端：弱模型输出 `<think>` + 序号 + 中文伪 DSL 时自动补偿为可执行标准 DSL
6. DesktopRunner：画面无变化时向历史注入纠偏提示帮助弱模型跳出死循环
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from desktop import model_adapter  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import PlanRequest, PlanStream, PlanTiming  # noqa: E402
from desktop.protocol import ElementTable, ExecutionMode, ScreenFrame, UIElement  # noqa: E402
from desktop.providers import CustomModelSpec, ProviderPlanner  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402


class _FakeSSEResp:
    def __init__(self, chunks: list[str]):
        lines = []
        for c in chunks:
            ev = {"choices": [{"delta": {"content": c}, "finish_reason": None}]}
            lines.append(("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode("utf-8"))
        lines.append(b"data: [DONE]\n\n")
        self._buf = io.BytesIO(b"".join(lines))

    def __iter__(self):
        return self

    def __next__(self):
        line = self._buf.readline()
        if not line:
            raise StopIteration
        return line

    def close(self):
        self._buf.close()


class TestModelAdapter(unittest.TestCase):
    def test_infer_capability_tiers_and_overrides(self):
        strong = model_adapter.infer_capability("claude-sonnet-4", vision=True, override="auto")
        self.assertEqual(strong.tier, "strong")
        self.assertFalse(strong.inject_examples)
        self.assertFalse(strong.inject_candidates)

        std = model_adapter.infer_capability("deepseek-v4.1-flash-1214", vision=True, override="auto")
        self.assertEqual(std.tier, "standard")
        self.assertTrue(std.inject_candidates)
        self.assertFalse(std.inject_examples)

        weak_local = model_adapter.infer_capability("qwen2.5vl:7b", vision=True, override="auto")
        self.assertEqual(weak_local.tier, "assisted")
        self.assertTrue(weak_local.inject_candidates)
        self.assertTrue(weak_local.inject_examples)

        text_only = model_adapter.infer_capability("claude-sonnet-4", vision=False, override="auto")
        self.assertEqual(text_only.tier, "assisted")

        forced = model_adapter.infer_capability("claude-sonnet-4", vision=True, override="weak")
        self.assertEqual(forced.tier, "assisted")
        self.assertEqual(model_adapter.infer_capability("qwen2.5:7b", override="strong").tier, "strong")

    def test_candidate_ranking_skips_sensitive_and_boosts_inputs(self):
        table = ElementTable([
            UIElement(1, "password", "密码", (10, 10, 190, 30), sensitive=True, enabled=True),
            UIElement(2, "button", "上传图文", (10, 60, 190, 40), enabled=True),
            UIElement(3, "button", "上传图文（禁用）", (10, 110, 190, 40), enabled=False),
            UIElement(4, "edit", "填写标题", (10, 160, 390, 40), enabled=True),
        ])
        hits = model_adapter.rank_candidate_elements("帮我点击上传图文", table, limit=3)
        self.assertEqual([e.id for _, e in hits], [2])

        input_hits = model_adapter.rank_candidate_elements("帮我输入标题你好世界", table, limit=3)
        self.assertEqual(input_hits[0][1].id, 4)
        hint_text = model_adapter.format_candidate_hints("帮我输入标题你好世界", table)
        self.assertIn("#4", hint_text)
        self.assertNotIn("#1", hint_text)

    def test_repair_dsl_line_common_weak_model_mistakes(self):
        cases = [
            ("1. 点击 #3", "click #3"),
            ("- `双击 500, 300`", "double 500 300"),
            ("右键 #2", "click #2 right"),
            ("输入 #5 「测试标题」", 'type #5 "测试标题"'),
            ("按回车键", "press enter"),
            ("打开 小红书", 'open "小红书"'),
            ("click(400, 250)", "click 400 250"),
            ("done '已完成发布'", 'done "已完成发布"'),
            ("```dsl", ""),
        ]
        for raw, expected in cases:
            self.assertEqual(model_adapter.repair_dsl_line(raw), expected, raw)

    def test_think_tag_filter_streaming_and_unclosed(self):
        f = model_adapter.ThinkTagFilter()
        chunks = ["<th", "ink>先思考一下", "怎么点</thi", "nk>好的，", "已经点好了。"]
        out = "".join(f.feed(c) for c in chunks) + f.flush()
        self.assertEqual(out, "好的，已经点好了。")

        f2 = model_adapter.ThinkTagFilter()
        out2 = f2.feed("前面可见<think>未闭合的内心戏") + f2.flush()
        self.assertEqual(out2, "前面可见")

    def test_provider_planner_end_to_end_compensates_messy_weak_model(self):
        spec = CustomModelSpec(
            name="local-7b",
            wire_format="openai_chat",
            base_url="http://127.0.0.1:11434/v1",
            model="qwen2.5vl:7b",
            auth="none",
            vision=False,
        )
        messy_chunks = [
            "<think>我应该先点击发布按钮 #2</think>\n",
            "```dsl\n",
            "1. 点击 #2\n",
            "2. done '点好了'\n",
            "```\n",
        ]
        planner = ProviderPlanner(spec, urlopen=lambda req, timeout=None: _FakeSSEResp(messy_chunks), env={})
        self.assertEqual(planner.capability.tier, "assisted")
        self.assertEqual(planner.public()["capability"]["tier"], "assisted")

        frame = ScreenFrame(1280, 720, window_title="小红书创作平台", process_name="chrome.exe")
        elements = ElementTable([
            UIElement(1, "button", "草稿箱", (10, 10, 90, 40)),
            UIElement(2, "button", "发布笔记", (200, 200, 120, 50)),
        ])
        req = PlanRequest(task="帮我点击发布笔记", frame=frame, elements=elements, mode=ExecutionMode.DRIVE)
        prep, _, _ = planner.prepare(req)
        # 弱模型系统提示自动注入 Few-Shot，用户上下文自动注入候选控件提示
        self.assertIn("输出示例", prep.body["messages"][0]["content"])
        self.assertIn("优先候选控件", prep.body["messages"][1]["content"])
        self.assertIn("#2", prep.body["messages"][1]["content"])

        stream = planner.stream(req)
        emitted = "".join(chunk for _, chunk in stream)
        self.assertEqual(emitted, 'click #2\ndone "点好了"\n')

    def test_runner_injects_stuck_recovery_hint_on_unchanged_screen(self):
        seen_histories: list[list[str]] = []

        class _LoopingWeakPlanner:
            coordinate_space = "norm1000"
            supports_text_only = True
            vision = True
            capability = model_adapter.infer_capability("qwen2.5vl:7b", override="assisted")

            def stream(self, req: PlanRequest):
                seen_histories.append(list(req.history))
                lines = ["click 500 500\n"] if req.round == 1 else ['done "已换策略"\n']
                return PlanStream(iter([(0, "".join(lines))]), PlanTiming(model="qwen2.5vl:7b"),
                                  coordinate_space="norm1000")

        backend = FakeBackend()
        runner = DesktopRunner(backend, planner=_LoopingWeakPlanner(), mode=ExecutionMode.DRIVE,
                               confirm=lambda *_: True, instant=False, max_rounds=2, text_first="off")
        rep = runner.run("点一下屏幕中间试试")
        self.assertTrue(rep.ok)
        self.assertEqual(len(seen_histories), 2)
        self.assertTrue(any("纠偏提示" in h for h in seen_histories[1]), seen_histories[1])


if __name__ == "__main__":
    unittest.main()
