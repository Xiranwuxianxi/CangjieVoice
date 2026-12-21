"""CangjieVoice 第二阶段：三端桌面 GUI 控制。

  截屏 → 快通道（instant），未命中时交给宿主 Agent（MCP 默认，免 Key）或可选的内置流式规划（deepseek / providers）→ StreamGuard + 逐行 DSL 解析（dsl）
  → 四级安全闸门（safety）→ 平台后端执行（backends）；runner 负责串联，并经 HTTP 接入 CangjieVoice 语音总线。
  providers：通用模型接入（OpenAI Chat / Responses、Anthropic、Gemini、自定义结构模型 custom_http）与快慢双模型路由。

只依赖标准库和 numpy；python -m desktop --help 查看命令行。
"""
from __future__ import annotations

__version__ = "0.3.0"

from .backends import BackendUnavailable, DesktopBackend, FakeBackend, create_backend  # noqa: E402
from .deepseek import (DeepSeekConfig, DeepSeekFlashPlanner, FakePlanner, PlannerError, PlanRequest,  # noqa: E402
                       PlanStream, PlanTiming)
from .dsl import DSLError, LineParser, StreamGuard  # noqa: E402
from .instant import InstantMatch, InstantRouter  # noqa: E402
from .protocol import (COORD_SPACES, ActionCommand, ActionResult, ChangeGate, CoordMapper, ElementTable,  # noqa: E402
                       ExecutionMode, Platform, ScreenFrame, UIElement, norm1000_to_px, px_to_norm1000)
from .providers import (REGISTRY, CustomModelSpec, DualModelPlanner, ProviderPlanner, ProviderRegistry,  # noqa: E402
                        load_model_config)
from .runner import CangjieVoiceBridge, DesktopRunner, RunReport  # noqa: E402
from .safety import SafetyDecision, SafetyGate  # noqa: E402

__all__ = [
    "__version__", "COORD_SPACES", "CoordMapper", "CustomModelSpec", "DualModelPlanner", "ProviderPlanner",
    "ProviderRegistry", "REGISTRY", "load_model_config", "ActionCommand", "ActionResult", "CangjieVoiceBridge", "BackendUnavailable", "ChangeGate",
    "DSLError", "DeepSeekConfig", "DeepSeekFlashPlanner", "DesktopBackend", "DesktopRunner", "ElementTable",
    "ExecutionMode", "FakeBackend", "FakePlanner", "InstantMatch", "InstantRouter", "LineParser", "Platform",
    "PlanRequest", "PlanStream", "PlanTiming", "PlannerError", "RunReport", "SafetyDecision", "SafetyGate",
    "ScreenFrame", "StreamGuard", "UIElement", "create_backend", "norm1000_to_px", "px_to_norm1000",
]
