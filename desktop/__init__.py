"""CangjieVoice 第二阶段：三端桌面 GUI 控制。

  截屏 → 快通道（instant），未命中时交给宿主 Agent（MCP 默认，免 Key）或可选的内置流式规划（deepseek / providers）→ StreamGuard + 逐行 DSL 解析（dsl）
  → 四级安全闸门（safety）→ 平台后端执行（backends）；runner 负责串联，并经 HTTP 接入 CangjieVoice 语音总线。
  providers：通用模型接入（OpenAI Chat / Responses、Anthropic、Gemini、自定义结构模型 custom_http）与快慢双模型路由。

只依赖标准库和 numpy；python -m desktop --help 查看命令行。
"""
from __future__ import annotations

__version__ = "0.3.0"

# 用到哪个才引哪个：语音服务只要这里头一两个小文件，不该一启动就把整套电脑操作都读进来
_FROM = {
    "backends": "BackendUnavailable DesktopBackend FakeBackend create_backend",
    "deepseek": "DeepSeekConfig DeepSeekFlashPlanner FakePlanner PlannerError PlanRequest PlanStream PlanTiming",
    "dsl": "DSLError LineParser StreamGuard",
    "instant": "InstantMatch InstantRouter",
    "protocol": "COORD_SPACES ActionCommand ActionResult ChangeGate CoordMapper ElementTable ExecutionMode Platform "
                "ScreenFrame UIElement norm1000_to_px px_to_norm1000",
    "providers": "REGISTRY CustomModelSpec DualModelPlanner ProviderPlanner ProviderRegistry load_model_config",
    "runner": "CangjieVoiceBridge DesktopRunner RunReport",
    "safety": "SafetyDecision SafetyGate",
}
_WHERE = {name: mod for mod, names in _FROM.items() for name in names.split()}


def __getattr__(name: str):
    from importlib import import_module
    if name in _FROM:
        return import_module("." + name, __name__)
    if name in _WHERE:
        value = globals()[name] = getattr(import_module("." + _WHERE[name], __name__), name)
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted({*globals(), *_WHERE, *_FROM})


__all__ = [
    "__version__", "COORD_SPACES", "CoordMapper", "CustomModelSpec", "DualModelPlanner", "ProviderPlanner",
    "ProviderRegistry", "REGISTRY", "load_model_config", "ActionCommand", "ActionResult", "CangjieVoiceBridge", "BackendUnavailable", "ChangeGate",
    "DSLError", "DeepSeekConfig", "DeepSeekFlashPlanner", "DesktopBackend", "DesktopRunner", "ElementTable",
    "ExecutionMode", "FakeBackend", "FakePlanner", "InstantMatch", "InstantRouter", "LineParser", "Platform",
    "PlanRequest", "PlanStream", "PlanTiming", "PlannerError", "RunReport", "SafetyDecision", "SafetyGate",
    "ScreenFrame", "StreamGuard", "UIElement", "create_backend", "norm1000_to_px", "px_to_norm1000",
]
