"""模型强弱自适应能力补偿层（纯标准库，100% 原创）。

核心理念：不同模型的推理、视觉定位和格式化能力差异很大，但用户体感应该尽量一致——
“模型弱一点，工具侧就自动多托一把”：
1. 自动分级（strong / standard / assisted，也可由用户/环境变量 AV_MODEL_ASSIST 手动指定）；
2. 候选控件锚定：为中弱模型提前从 UIA/AX/AT-SPI 元素表里挑出 Top-3 最可能目标控件（含编号、角色和区域），
   让弱模型直接输出 `click #3` 而不用盲猜像素坐标；
3. 极简 Few-Shot 脚手架：弱模型自动注入 3 行极短 DSL 示范，把格式出错率压到最低；
4. 容错输出修复：自动剥离 `<think>...</think>` 泄露思维链、Markdown 围栏、序号列表，
   把中文伪指令（“点击 #3”“输入 '你好'”“按回车”“打开 小红书”）或残缺 JSON 无损修成合法 DSL；
5. 语音流式思维链过滤（ThinkTagFilter）与口语归一化：哪怕弱模型自带 `<think>` 或长篇 Markdown，
   念给用户听时依旧像真人一样干脆利落。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

from .protocol import ElementTable, UIElement

TIERS = ("strong", "standard", "assisted")

_STRONG_RE = re.compile(
    r"(?:claude[-_ ]?(?:3[._-]7|sonnet[-_ ]?4|opus[-_ ]?4|4)|gpt[-_ ]?(?:5|6|4\.1(?!-mini)|4o(?!-mini))|"
    r"gemini[-_ ]?(?:2\.5[-_ ]?pro|3)|deepseek[-_ ]?v4[-_ ]?pro|qwen[-_ ]?(?:4[-_ ]?max|max)|\bo[34]\b)",
    re.I,
)
_ASSISTED_RE = re.compile(
    r"(?:(?:^|[-_:/ ])(?:0\.5b|1\.5b|2b|3b|4b|7b|8b|9b|12b|14b)(?:$|[-_:/ ])|"
    r"ollama|nano|tiny|lite|small|gemma-?2b|phi-?3|llama-?3(?:\.\d)?-?8b)",
    re.I,
)

ASSISTED_FEW_SHOT = (
    "【输出示例（只输出 DSL 行，绝不写解释或编号）】\n"
    "click #3\n"
    'type #5 "你好"\n'
    'done "已完成"'
)


@dataclass(frozen=True)
class ModelCapabilityProfile:
    tier: str                      # strong | standard | assisted
    model: str
    vision: bool = True
    inject_candidates: bool = True
    inject_examples: bool = False
    repair_output: bool = True
    stuck_recovery: bool = True

    def to_dict(self) -> dict:
        return {
            "tier": self.tier,
            "model": self.model,
            "vision": self.vision,
            "inject_candidates": self.inject_candidates,
            "inject_examples": self.inject_examples,
            "repair_output": self.repair_output,
            "stuck_recovery": self.stuck_recovery,
        }


def infer_capability(
    model_name: str = "",
    vision: bool = True,
    wire_format: str = "openai_chat",
    override: Optional[str] = None,
) -> ModelCapabilityProfile:
    """根据模型名、是否具备视觉以及用户覆写，推断最合适的工具补偿档位。"""
    ov = (override if override is not None else os.environ.get("AV_MODEL_ASSIST", "auto")).strip().lower()
    if ov in ("max", "high", "weak", "assisted"):
        tier = "assisted"
    elif ov in ("standard", "medium", "normal"):
        tier = "standard"
    elif ov in ("strong", "min", "low", "off"):
        tier = "strong"
    else:
        name = (model_name or "").strip()
        if not vision or wire_format == "custom_http" or _ASSISTED_RE.search(name):
            tier = "assisted"
        elif _STRONG_RE.search(name):
            tier = "strong"
        else:
            tier = "standard"
    return ModelCapabilityProfile(
        tier=tier,
        model=model_name,
        vision=bool(vision),
        inject_candidates=(tier in ("standard", "assisted")),
        inject_examples=(tier == "assisted"),
        repair_output=True,
        stuck_recovery=(tier in ("standard", "assisted")),
    )


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", str(s or "")).lower()


def _bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else ({s} if s else set())


def rank_candidate_elements(task: str, elements: ElementTable, limit: int = 3) -> List[Tuple[float, UIElement]]:
    """从无障碍元素表中按中英文词项/二元组相似度选出最相关的 Top-K 候选控件，显著降低弱模型定位错误。"""
    if not elements or not task:
        return []
    t_norm = _norm(task)
    t_words = set(re.findall(r"[a-z0-9]+", task.lower()))
    t_grams = _bigrams(t_norm)
    scored: List[Tuple[float, UIElement]] = []
    for e in elements:
        if not e.enabled or e.sensitive:
            continue
        name = (e.name or "").strip()
        if not name:
            continue
        n = _norm(name)
        if len(n) < 1:
            continue
        if len(n) >= 2 and n in t_norm:
            score = 1.0
        else:
            words = re.findall(r"[a-z0-9]+", name.lower())
            if words and all(w.isascii() for w in words):
                score = sum(w in t_words for w in words) / len(words)
            else:
                g = _bigrams(n)
                score = len(g & t_grams) / len(g) if g else 0.0
        # 若用户意图明确是“输入/填/搜索”，给输入框小幅加权
        if e.role in ("edit", "searchbox", "combobox") and re.search(r"输入|打字|填写|搜索|标题|正文|写", task):
            score = min(1.0, score + 0.18)
        if score >= 0.34:
            scored.append((round(score, 3), e))
    scored.sort(key=lambda item: (-item[0], item[1].id))
    return scored[:max(1, limit)]


def format_candidate_hints(task: str, elements: ElementTable, limit: int = 3) -> str:
    hits = rank_candidate_elements(task, elements, limit=limit)
    if not hits:
        return ""
    lines = ["【优先候选控件（直接用 #编号 最准确）】"]
    for score, e in hits:
        lines.append(f"  #{e.id} [{e.role}] \"{e.name}\" (匹配度 {int(score * 100)}%)")
    return "\n".join(lines)


# ---------------------------------------------------------------- 容错输出修复

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)、])\s+")
_ZH_KEY_MAP = {"回车": "enter", "确认": "enter", "换行": "enter", "空格": "space", "退格": "backspace",
               "删除": "delete", "逃逸": "esc", "取消": "esc", "制表": "tab"}


def strip_think_blocks(text: str) -> str:
    """剥离弱模型/推理模型偶发泄露到正文里的 <think>...</think> 区块。"""
    if not text:
        return ""
    s = _THINK_BLOCK_RE.sub("", text)
    # 若流式或截断导致只有开头 <think> 没闭合，截掉未闭合段
    idx = s.lower().find("<think>")
    if idx != -1:
        s = s[:idx]
    return s.strip()


def repair_dsl_line(line: str) -> str:
    """把弱模型产出的不规范单行指令（序号、反引号、中文伪 DSL、单引号）修复为标准 DSL。"""
    s = (line or "").strip()
    if not s or s.startswith("```"):
        return ""
    s = _BULLET_PREFIX_RE.sub("", s).strip()
    if s.startswith("`") and s.endswith("`") and len(s) >= 2:
        s = s[1:-1].strip()
    if not s:
        return ""

    # 1) 中文伪动作：点击 #3 / 点击 500 300 / 双击 #4 / 右键 #2
    m = re.fullmatch(r"(?:左键)?(?:点击|点一下|单击)\s*(#\d+|\d+\s*[,，\s]\s*\d+)", s)
    if m:
        pt = re.sub(r"[,，\s]+", " ", m.group(1)).strip()
        return f"click {pt}"
    m = re.fullmatch(r"双击\s*(#\d+|\d+\s*[,，\s]\s*\d+)", s)
    if m:
        pt = re.sub(r"[,，\s]+", " ", m.group(1)).strip()
        return f"double {pt}"
    m = re.fullmatch(r"右键(?:点击)?\s*(#\d+|\d+\s*[,，\s]\s*\d+)", s)
    if m:
        pt = re.sub(r"[,，\s]+", " ", m.group(1)).strip()
        return f"click {pt} right"

    # 2) 中文输入 / 打字：输入 "你好" / 输入 #3 "你好"
    m = re.fullmatch(r"(?:输入|打字|填写)\s*(?:#(\d+)\s+)?(.+)", s)
    if m:
        val = m.group(2).strip().strip("“”\"'「」")
        if val:
            q = json.dumps(val, ensure_ascii=False)
            return f"type #{m.group(1)} {q}" if m.group(1) else f"type {q}"

    # 3) 中文按键：按 回车 / 按 ctrl+s
    m = re.fullmatch(r"(?:按下?|敲)\s*(.+?)(?:键)?", s)
    if m:
        k = m.group(1).strip().lower()
        k = _ZH_KEY_MAP.get(k, k)
        if re.fullmatch(r"[a-z0-9_+]+", k):
            return f"press {k}"

    # 4) 中文打开：打开 "小红书" / 打开 小红书
    m = re.fullmatch(r"打开\s*(.+)", s)
    if m:
        val = m.group(1).strip().strip("“”\"'「」")
        if val:
            return f"open {json.dumps(val, ensure_ascii=False)}"

    # 5) 英文动作带逗号坐标：click 500, 300 / click(500, 300)
    m = re.fullmatch(r"(click|double|move)\s*\(?\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)?", s, re.I)
    if m:
        return f"{m.group(1).lower()} {m.group(2)} {m.group(3)}"

    # 6) 英文 type/open/say/done 用单引号或未加引号的常见失误
    m = re.fullmatch(r"(type|open|say|done)\s+'([^']*)'", s, re.I)
    if m:
        return f"{m.group(1).lower()} {json.dumps(m.group(2), ensure_ascii=False)}"

    return s


class ThinkTagFilter:
    """流式过滤 `<think>...</think>` 增量文本，保证任何推理/弱模型流式播报绝不把思考标签念出来。"""

    def __init__(self):
        self.in_think = False
        self._buf = ""

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._buf += delta
        out: List[str] = []
        while self._buf:
            low = self._buf.lower()
            if self.in_think:
                end = low.find("</think>")
                if end != -1:
                    self._buf = self._buf[end + 8:]
                    self.in_think = False
                    continue
                # 保留末尾最多 8 字符防跨 chunk 拆分 `</think>`
                if len(self._buf) > 8:
                    self._buf = self._buf[-8:]
                break
            start = low.find("<think>")
            if start != -1:
                if start > 0:
                    out.append(self._buf[:start])
                self._buf = self._buf[start + 7:]
                self.in_think = True
                continue
            # 尾部可能是不完整的 `<thi` 前缀，暂留最多 6 字符
            keep = 0
            for k in range(min(6, len(self._buf)), 0, -1):
                if "<think>".startswith(low[-k:]):
                    keep = k
                    break
            if keep:
                if len(self._buf) > keep:
                    out.append(self._buf[:-keep])
                    self._buf = self._buf[-keep:]
                break
            out.append(self._buf)
            self._buf = ""
        return "".join(out)

    def flush(self) -> str:
        if self.in_think:
            self._buf = ""
            return ""
        rest, self._buf = self._buf, ""
        return rest
