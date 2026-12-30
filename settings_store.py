"""CangjieVoice 本地用户配置中心（纯标准库，Win / macOS / Linux 通用，零第三方依赖）。

配置文件独立于代码目录，打包升级不丢配置：
  1. 环境变量 AV_CONFIG_PATH（完整文件路径）或 AV_CONFIG_DIR（目录，文件名 config.json）
  2. Windows  %APPDATA%\\AgentVoice\\config.json
     macOS    ~/Library/Application Support/AgentVoice/config.json
     Linux    $XDG_CONFIG_HOME/agentvoice/config.json（默认 ~/.config/agentvoice/config.json），POSIX 下权限 0600

安全规则：
  - public_dict() 永远不返回明文 api_key，只给 api_key_masked（如 sk-****...1234）和 api_key_set；
  - update() 收到空串或带 **** 掩码的 api_key 时保留原密钥，只有 clear_api_key=true 才清空；
  - 所有错误信息、测试连接结果都会把密钥脱敏。

统一凭据解析 resolve_chat_endpoint()：显式环境变量（AV_CHAT_* > DEEPSEEK_* > OPENAI_*）→ 本配置中心 →
只读兜底 ~/.config/opencode/opencode.json。
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Tuple

import callname
import kept
import mirrors
import quota
from desktop.samehost import open_url, same_place
from heard import MAX_KEEP
from wordbook import PACKS

SCHEMA_VERSION = 1
WIRE_FORMATS = ("openai_chat", "openai_responses", "anthropic", "gemini", "custom_http")
THINKING_MODES = ("off", "on")
MEDIA_DUCK_MODES = ("duck", "mute", "pause", "off")
COORD_SPACES = ("norm1000", "norm1", "pixel", "image_pixel", "box_yx")
ACTION_PROTOCOLS = ("streaming_dsl", "json_actions", "tool_call")
CURSOR_PRESETS = ("natural", "gentle", "fast", "off")   # 虚拟光标节奏：自然人手 220ms / 舒缓 290ms / 轻快 110ms / 关闭
CURSOR_THEMES = ("cyan", "emerald", "amber", "violet")
ASSIST_TIERS = ("auto", "strong", "standard", "assisted")  # 内置桌面模型的强弱自适应补偿档位
DEFAULT_CHAT_MODEL = "deepseek-v4.1-flash-1214"
MASK = "****"
ENDPOINT_SECTIONS = ("chat", "desktop")  # 带模型接入信息（含密钥）的配置段
PROFILE_NAME_RE = re.compile(r"^[\w\u4e00-\u9fff .\-]{1,40}$")

# 预设只含公开的默认 base_url / model / wire_format / label，绝不含任何密钥
PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "bailian": {"label": "阿里云百炼", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "qwen-flash", "wire_format": "openai_chat", "auth": "bearer",
                "note": "OpenAI 兼容模式；也可填百炼上的 DeepSeek 等模型名。注意：Token Plan 地址可用模型与通用百炼不同，建议先点「检测模型列表」选可用模型"},
    "deepseek": {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
                 "wire_format": "openai_chat", "auth": "bearer", "note": "OpenAI 兼容"},
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini",
               "wire_format": "openai_chat", "auth": "bearer", "note": "Chat Completions"},
    "anthropic": {"label": "Anthropic", "base_url": "https://api.anthropic.com/v1", "model": "claude-haiku-5-5",
                  "wire_format": "anthropic", "auth": "x-api-key", "note": "Messages API"},
    "gemini": {"label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta",
               "model": "gemini-2.5-flash", "wire_format": "gemini", "auth": "header:x-goog-api-key",
               "note": "generateContent"},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-4.1-mini",
                   "wire_format": "openai_chat", "auth": "bearer", "note": "OpenAI 兼容聚合网关"},
    "ollama": {"label": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b",
               "wire_format": "openai_chat", "auth": "none", "note": "本机模型，无需 API Key"},
    "custom": {"label": "别家（自己填地址）", "base_url": "", "model": "", "wire_format": "openai_chat", "auth": "bearer",
               "note": "要填接口地址和型号"},
}

_CHAT_DEFAULT: Dict[str, Any] = {
    "preset": "custom", "base_url": "", "api_key": "", "model": "", "thinking": "off", "wire_format": "openai_chat",
    "auth": "", "extra_headers": {}, "extra_body": {},
}
_DESKTOP_DEFAULT: Dict[str, Any] = {
    "reuse_chat": True, "preset": "custom", "base_url": "", "api_key": "", "model": "", "wire_format": "openai_chat",
    "coord_space": "norm1000", "action_protocol": "streaming_dsl", "extra_headers": {}, "extra_body": {},
    "assist_tier": "auto",
}
_SMART_ACK_DEFAULT: Dict[str, Any] = {
    "enabled": True, "ai_enabled": True, "delay_s": 0.85, "timeout_s": 1.8, "style_hint": "",
}
# None = 沿用服务当前值（prefs.json / 环境变量 / 内置默认）
_PREFS_DEFAULT: Dict[str, Any] = {
    "volume": None, "media_duck_mode": None, "media_duck_level": None, "history_keep_days": None,
    "cursor_preset": None, "cursor_theme": None, "update_mode": None, "download_from": None, "rest_min": None, "hold_s": None, "learn_me": None,
    "own_name": None,          # 他给它起的名字（callname.py）；没改过就叫仓颉
    "ignore_playback": None,   # 不把电脑放的声音当成有人说话（loopback.py）；没设过：Mac 上关着，别的系统开着
    "hide_ring": None,         # 关掉收音时把圆环藏起来；没设过就一直露着
    "key_later": None,         # 引导里点了“先不接”：没有密钥也先用着，别每次打开都来要
    "token_prices": None,      # {型号: [发出去, 收回来, 命中缓存的]}，每一百万 token 多少钱；他自己填的，没填就不算钱
}


# requests = 只理会让电脑做事的话（默认）；everything = 听到什么都当成对它说的
ATTENTION_MODES = ("requests", "everything")
# 新版本：ask = 下载好提醒（没设过就是它），auto = 没人用时自己换，off = 不自动检查
UPDATE_MODES = ("ask", "auto", "off")
REST_MINS = (0, 10, 30, 60)      # 多少分钟没叫它，就自己关掉收音；0 是一直听着


def default_settings() -> Dict[str, Any]:
    return {
        "version": SCHEMA_VERSION,
        "hotwords": {},
        "word_packs": [],
        "brain_mode": "direct",
        "attention": "requests",
        "active_profile": "",
        "profiles": {},
        "chat": copy.deepcopy(_CHAT_DEFAULT),
        "desktop": copy.deepcopy(_DESKTOP_DEFAULT),
        "smart_ack": copy.deepcopy(_SMART_ACK_DEFAULT),
        "instant_reflex": {"enabled": True},
        "preferences": copy.deepcopy(_PREFS_DEFAULT),
    }


class SettingsError(ValueError):
    """配置校验失败（消息可直接展示给用户，不含密钥）。"""


def _validate_hotwords(value):
    if not isinstance(value, dict) or len(value) > MAX_KEEP:
        raise SettingsError(f"hotwords 必须是最多 {MAX_KEEP} 条的对象")
    if any(not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
           for k, v in value.items()):
        raise SettingsError("hotwords 的键和值都必须是非空字符串")
    return {k.strip(): v.strip() for k, v in value.items()}


def _validate_packs(value) -> list:
    if not isinstance(value, (list, tuple)) or any(p not in PACKS for p in value):
        raise SettingsError(f"word_packs 只能是这几个里的：{', '.join(PACKS)}")
    return [p for p in PACKS if p in value]


def apply_hotwords(text, hotwords):
    """Replace original matches once, preferring the longest key."""
    if not hotwords:
        return text
    pattern = re.compile("|".join(re.escape(k) for k in sorted(hotwords, key=lambda k: (-len(k), k))))
    return pattern.sub(lambda match: hotwords[match.group()], text)


# ======================================================================== 路径

def default_config_path(env: Optional[Mapping[str, str]] = None, platform: Optional[str] = None,
                        home: Optional[Path] = None) -> Path:
    env = os.environ if env is None else env
    p = (env.get("AV_CONFIG_PATH") or "").strip()
    if p:
        return Path(p).expanduser()
    d = (env.get("AV_CONFIG_DIR") or "").strip()
    if d:
        return Path(d).expanduser() / "config.json"
    platform = platform or sys.platform
    home = Path(home) if home is not None else Path.home()
    if platform.startswith("win"):
        base = (env.get("APPDATA") or "").strip()
        root = Path(base) if base else home / "AppData" / "Roaming"
        return root / "AgentVoice" / "config.json"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "AgentVoice" / "config.json"
    xdg = (env.get("XDG_CONFIG_HOME") or "").strip()
    return (Path(xdg) if xdg else home / ".config") / "agentvoice" / "config.json"


# ======================================================================== 脱敏

def mask_key(key: str) -> str:
    key = str(key or "").strip()
    if not key:
        return ""
    if len(key) < 12:
        return MASK
    return f"{key[:3]}{MASK}...{key[-4:]}"


_SECRET_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}"), "sk-***"),
    (re.compile(r"(?i)((?:api[_-]?key|x-api-key|x-goog-api-key|authorization|token|key)[\"']?\s*[:=]\s*[\"']?)"
                r"[^\s\"',;&}]+"), r"\1***"),
]


def redact(text: Any, secrets: Tuple[str, ...] = ()) -> str:
    s = str(text)
    for sec in secrets:
        if sec and len(str(sec)) >= 4:
            s = s.replace(str(sec), "***")
    for pat, rep in _SECRET_PATTERNS:
        s = pat.sub(rep, s)
    return s


_SENSITIVE_HEADER = re.compile(r"(?i)auth|key|token|secret|cookie")


def _mask_headers(h: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (mask_key(str(v)) or MASK if _SENSITIVE_HEADER.search(str(k)) else v) for k, v in (h or {}).items()}


def _public_section(sec: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(sec)
    if "api_key" in out:
        key = out.pop("api_key") or ""
        out["api_key_set"] = bool(key)
        out["api_key_masked"] = mask_key(key)
    if isinstance(out.get("extra_headers"), dict):
        out["extra_headers"] = _mask_headers(out["extra_headers"])
    return out


# ======================================================================== 校验工具

def _as_bool(v: Any, name: str) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    raise SettingsError(f"{name} 必须是开关值（true/false）")


def _as_float(v: Any, name: str, lo: float, hi: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} 必须是数字") from None
    if x != x:  # NaN
        raise SettingsError(f"{name} 必须是数字")
    return round(min(hi, max(lo, x)), 3)


def _as_dict(v: Any, name: str) -> Dict[str, Any]:
    if v is None or v == "":
        return {}
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            raise SettingsError(f"{name} 必须是 JSON 对象") from None
    if not isinstance(v, dict):
        raise SettingsError(f"{name} 必须是 JSON 对象")
    return v


def _as_text(v: Any, name: str, limit: int = 500) -> str:
    if v is None:
        return ""
    if not isinstance(v, (str, int, float)):
        raise SettingsError(f"{name} 必须是字符串")
    s = str(v).strip()
    if len(s) > limit:
        raise SettingsError(f"{name} 太长（最多 {limit} 字符）")
    return s


def _check_url(u: str, name: str) -> str:
    if not u:
        return ""
    parts = urllib.parse.urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SettingsError(f"{name} 必须是 http(s):// 开头的地址")
    return u.rstrip("/")


def _auth_ok(a: str) -> bool:
    return a in ("", "bearer", "x-api-key", "query", "none") or (a.lower().startswith("header:") and len(a) > 7)


def _is_masked(v: str) -> bool:
    return MASK in v or v in ("***",)


def _merge_endpoint(cur: Dict[str, Any], patch: Dict[str, Any], name: str, desktop: bool = False) -> Dict[str, Any]:
    """校验并合并一个模型接入段（chat / desktop / profile 内的段）。"""
    out = copy.deepcopy(cur)
    p = dict(patch)
    clear = _as_bool(p.pop("clear_api_key", False), f"{name}.clear_api_key")
    for k in ("api_key_set", "api_key_masked"):  # 前端回传的只读展示字段
        p.pop(k, None)
    if "api_key" in p:
        v = _as_text(p.pop("api_key"), f"{name}.api_key", 4096)
        if v and not _is_masked(v):
            out["api_key"] = v
    if clear:
        out["api_key"] = ""
    known = set(_DESKTOP_DEFAULT if desktop else _CHAT_DEFAULT)
    unknown = sorted(set(p) - known)
    if unknown:
        raise SettingsError(f"{name} 有未知字段：{', '.join(unknown)}")
    for k, v in p.items():
        if k == "reuse_chat":
            out[k] = _as_bool(v, f"{name}.{k}")
        elif k == "preset":
            v = _as_text(v, f"{name}.preset", 40) or "custom"
            if v not in PROVIDER_PRESETS:
                raise SettingsError(f"{name}.preset 只能是 {' / '.join(PROVIDER_PRESETS)}")
            out[k] = v
        elif k == "base_url":
            out[k] = _check_url(_as_text(v, f"{name}.base_url", 500), f"{name}.base_url")
        elif k == "model":
            out[k] = _as_text(v, f"{name}.model", 200)
        elif k == "thinking":
            v = _as_text(v, f"{name}.thinking", 10).lower() or "off"
            if v not in THINKING_MODES:
                raise SettingsError(f"{name}.thinking 只能是 off / on")
            out[k] = v
        elif k == "wire_format":
            v = _as_text(v, f"{name}.wire_format", 40) or "openai_chat"
            if v not in WIRE_FORMATS:
                raise SettingsError(f"{name}.wire_format 只能是 {' / '.join(WIRE_FORMATS)}")
            out[k] = v
        elif k == "auth":
            v = _as_text(v, f"{name}.auth", 80)
            if not _auth_ok(v):
                raise SettingsError(f"{name}.auth 只能是 bearer / x-api-key / query / none / header:<Name>")
            out[k] = v if v.lower().startswith("header:") else v.lower()
        elif k == "coord_space":
            v = _as_text(v, f"{name}.coord_space", 40) or "norm1000"
            if v not in COORD_SPACES:
                raise SettingsError(f"{name}.coord_space 只能是 {' / '.join(COORD_SPACES)}")
            out[k] = v
        elif k == "action_protocol":
            v = _as_text(v, f"{name}.action_protocol", 40) or "streaming_dsl"
            if v not in ACTION_PROTOCOLS:
                raise SettingsError(f"{name}.action_protocol 只能是 {' / '.join(ACTION_PROTOCOLS)}")
            out[k] = v
        elif k == "assist_tier":
            v = _as_text(v, f"{name}.assist_tier", 20).lower() or "auto"
            if v not in ASSIST_TIERS:
                raise SettingsError(f"{name}.assist_tier 只能是 {' / '.join(ASSIST_TIERS)}")
            out[k] = v
        elif k == "extra_headers":
            new = {str(hk): str(hv) for hk, hv in _as_dict(v, f"{name}.extra_headers").items()}
            old = cur.get("extra_headers") or {}
            for hk, hv in list(new.items()):  # 敏感头回传的是掩码：保留原值
                if _is_masked(hv) and hk in old:
                    new[hk] = old[hk]
            out[k] = new
        elif k == "extra_body":
            out[k] = _as_dict(v, f"{name}.extra_body")
    return out


NEW_KEY = "换了接口地址，原来那把密钥不会带过去。请重新填这一家的密钥"


def leave_secrets(old: Mapping[str, Any], new: Dict[str, Any], typed: Any) -> Dict[str, Any]:
    """存着的密钥只跟原来那一家走。换了地址又没填新密钥（typed）就不办：不然本机随便哪个程序改一下地址，就能把密钥骗走。"""
    if old.get("base_url") == new.get("base_url") or same_place(old.get("base_url"), new.get("base_url")):
        return new
    mine = old.get("extra_headers") or {}
    new["extra_headers"] = {k: v for k, v in (new.get("extra_headers") or {}).items() if not (_SENSITIVE_HEADER.search(str(k)) and mine.get(k) == v)}
    if new.get("api_key") and not (isinstance(typed, str) and typed.strip() and not _is_masked(typed)):
        if new.get("auth") != "none":
            raise SettingsError(NEW_KEY)
        new["api_key"] = ""
    return new


def _change_endpoint(cur: Dict[str, Any], patch: Dict[str, Any], name: str, desktop: bool = False) -> Dict[str, Any]:
    return leave_secrets(cur, _merge_endpoint(cur, patch, name, desktop), patch.get("api_key"))


def _merge_smart_ack(cur: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(cur)
    unknown = sorted(set(patch) - set(_SMART_ACK_DEFAULT))
    if unknown:
        raise SettingsError(f"smart_ack 有未知字段：{', '.join(unknown)}")
    for k, v in patch.items():
        if k in ("enabled", "ai_enabled"):
            out[k] = _as_bool(v, f"smart_ack.{k}")
        elif k == "delay_s":
            out[k] = _as_float(v, "smart_ack.delay_s", 0.2, 10.0)
        elif k == "timeout_s":
            out[k] = _as_float(v, "smart_ack.timeout_s", 0.3, 10.0)
        elif k == "style_hint":
            out[k] = _as_text(v, "smart_ack.style_hint", 120)
    return out


def _token_prices(v: Any) -> Optional[Dict[str, list]]:
    name, out = "preferences.token_prices", {}
    for model, p in _as_dict(v, name).items():
        if not isinstance(p, (list, tuple)) or not 2 <= len(p) <= 3:
            raise SettingsError(f"{name} 每个型号要填两到三个数")
        if all(x is None for x in p):
            continue
        if p[0] is None or p[1] is None:
            raise SettingsError(f"{str(model)[:40]}：发出去的和收回来的单价都要填")
        if len(out) >= 50:
            raise SettingsError("最多给 50 个型号填单价")
        out[str(model).strip()[:200]] = [_as_float(x, name, 0.0, 100000.0) if x is not None else None for x in (list(p) + [None])[:3]]
    return out or None


def _merge_prefs(cur: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(cur)
    unknown = sorted(set(patch) - set(_PREFS_DEFAULT))
    if unknown:
        raise SettingsError(f"preferences 有未知字段：{', '.join(unknown)}")
    for k, v in patch.items():
        if v is None or v == "":
            out[k] = None
        elif k == "volume":
            x = _as_float(v, "preferences.volume", 0.0, 150.0)
            out[k] = round(min(1.5, x / 100.0 if x > 1.5 else x), 2)
        elif k == "media_duck_mode":
            v = _as_text(v, "preferences.media_duck_mode", 10).lower()
            if v not in MEDIA_DUCK_MODES:
                raise SettingsError("preferences.media_duck_mode 只能是 duck / mute / pause / off")
            out[k] = v
        elif k == "media_duck_level":
            out[k] = _as_float(v, "preferences.media_duck_level", 0.0, 0.8)
        elif k == "history_keep_days":
            out[k] = int(_as_float(v, "preferences.history_keep_days", 0, 3650))
        elif k == "cursor_preset":
            v = _as_text(v, "preferences.cursor_preset", 20).lower()
            if v not in CURSOR_PRESETS:
                raise SettingsError(f"preferences.cursor_preset 只能是 {' / '.join(CURSOR_PRESETS)}")
            out[k] = v
        elif k == "cursor_theme":
            v = _as_text(v, "preferences.cursor_theme", 20).lower()
            if v not in CURSOR_THEMES:
                raise SettingsError(f"preferences.cursor_theme 只能是 {' / '.join(CURSOR_THEMES)}")
            out[k] = v
        elif k == "hold_s":
            out[k] = _as_float(v, "preferences.hold_s", 0, 10)
        elif k == "token_prices":
            out[k] = _token_prices(v)
        elif k in ("learn_me", "ignore_playback", "hide_ring", "key_later"):
            if not isinstance(v, bool):
                raise SettingsError(f"preferences.{k} 只能是 true / false")
            out[k] = v
        elif k == "own_name":
            if not isinstance(v, str) or callname.tidy(v) and not callname.shaped(v):
                raise SettingsError(f"名字要两到{callname.MOST_HAN}个汉字，或者一个英文名")
            out[k] = callname.tidy(v) or None
        elif k == "download_from":
            if v not in mirrors.PICKS:
                raise SettingsError(f"preferences.download_from 只能是 {' / '.join(mirrors.PICKS)}")
            out[k] = v
        elif k == "rest_min":
            if isinstance(v, bool) or v not in REST_MINS:
                raise SettingsError(f"preferences.rest_min 只能是 {' / '.join(map(str, REST_MINS))}（0 是一直听着）")
            out[k] = v
        elif k == "update_mode":
            v = _as_text(v, "preferences.update_mode", 10).lower()
            if v not in UPDATE_MODES:
                raise SettingsError(f"preferences.update_mode 只能是 {' / '.join(UPDATE_MODES)}")
            out[k] = v
    return out


def _normalize(data: Any) -> Dict[str, Any]:
    """把磁盘上读到的（可能旧版 / 手改过的）数据规整成完整结构；坏字段回落默认值。"""
    base = default_settings()
    if not isinstance(data, dict):
        return base
    if data.get("brain_mode") in ("direct", "external"):
        base["brain_mode"] = data["brain_mode"]
    if data.get("attention") in ATTENTION_MODES:
        base["attention"] = data["attention"]
    try:
        base["hotwords"] = _validate_hotwords(data.get("hotwords", {}))
    except SettingsError:
        pass
    if isinstance(data.get("word_packs"), list):      # 以后去掉了哪个词包，也不影响别的设置
        base["word_packs"] = [p for p in PACKS if p in data["word_packs"]]
    if isinstance(data.get("instant_reflex"), dict):
        try:
            base["instant_reflex"]["enabled"] = _as_bool(data["instant_reflex"].get("enabled", True), "instant_reflex.enabled")
        except SettingsError:
            pass
    for sec, merger in (("chat", lambda c, p: _merge_endpoint(c, p, "chat")),
                        ("desktop", lambda c, p: _merge_endpoint(c, p, "desktop", desktop=True)),
                        ("smart_ack", _merge_smart_ack), ("preferences", _merge_prefs)):
        raw = data.get(sec)
        if isinstance(raw, dict):
            for k, v in raw.items():  # 逐字段合并：一个坏字段不连累整段
                try:
                    base[sec] = merger(base[sec], {k: v})
                except SettingsError:
                    pass
    profiles = data.get("profiles")
    if isinstance(profiles, list):
        profiles = {str(p.get("name")): p for p in profiles if isinstance(p, dict) and p.get("name")}
    if isinstance(profiles, dict):
        for name, prof in profiles.items():
            if not (isinstance(prof, dict) and PROFILE_NAME_RE.match(str(name))):
                continue
            entry = {"label": str(prof.get("label") or name)[:60], "chat": copy.deepcopy(_CHAT_DEFAULT),
                     "desktop": copy.deepcopy(_DESKTOP_DEFAULT), "updated": float(prof.get("updated") or 0)}
            for sec, desk in (("chat", False), ("desktop", True)):
                if isinstance(prof.get(sec), dict):
                    for k, v in prof[sec].items():
                        try:
                            entry[sec] = _merge_endpoint(entry[sec], {k: v}, f"profiles.{name}.{sec}", desktop=desk)
                        except SettingsError:
                            pass
            base["profiles"][str(name)] = entry
    act = str(data.get("active_profile") or "")
    base["active_profile"] = act if act in base["profiles"] else ""
    return base


# ======================================================================== 存储

def _object(path: Path) -> Dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except RecursionError:
        raw = None
    if not isinstance(raw, dict):
        raise ValueError("不是配置文件")
    return raw


class SettingsStore:
    """线程安全的持久化配置。path=None 或 persist=False 时只在内存里（测试 / 隔离运行）。"""

    def __init__(self, path: Optional[os.PathLike] = None, persist: bool = True,
                 on_change: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.path = Path(path) if path else None
        self.persist = bool(persist and self.path)
        self.on_change = on_change
        self.load_error = ""
        self._seen: Optional[tuple] = None      # 上回读、写完时文件的样子：变了就是别的进程改过
        self._unread = self._broken = False
        self._lock = threading.RLock()
        self._data = default_settings()
        self.reload(wait=True)

    @classmethod
    def default(cls, env: Optional[Mapping[str, str]] = None) -> "SettingsStore":
        return cls(default_config_path(env), persist=True)

    @classmethod
    def memory(cls, data: Optional[Dict[str, Any]] = None) -> "SettingsStore":
        st = cls(None, persist=False)
        if data:
            st._data = _normalize(data)
        return st

    # -- 读
    def reload(self, wait: bool = False) -> None:
        """wait：读不出来等半秒再试（启动、要改的时候）；平常读不出来就用手上的，不耽误他。"""
        with self._lock:
            self.load_error, self._unread, self._broken = "", False, False
            if not (self.path and self.path.is_file()):
                return
            self._seen = kept.stamp(self.path)
            try:
                raw = kept.patient(lambda: _object(self.path)) if wait else _object(self.path)
            except (OSError, ValueError) as e:
                self.load_error = f"配置文件读取失败，已使用默认值：{type(e).__name__}"
                self._unread, self._broken = isinstance(e, OSError), isinstance(e, ValueError)
                try:      # 上次存好的还有一份
                    raw = _object(self.path.with_name(self.path.name + ".bak"))
                except (FileNotFoundError, ValueError):
                    return
                except OSError:      # 两份都读不出来：手上的不作数，先不许写
                    self._unread = True
                    return
                self.load_error = ""
            self._data = _normalize(raw)

    def catch_up(self, wait: bool = False) -> None:
        """别的进程改过，或者上回没读出来：重新读。没变只看一眼时间。"""
        with self._lock:
            if self.persist and (self._unread or kept.stamp(self.path) not in (self._seen, None)):
                self.reload(wait)

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        """要改之前：跟别的进程排队，接着文件里现在的改；读不出来就不改，不然会拿空的盖掉他的密钥和词。"""
        with self._lock:
            if not self.persist:
                yield
                return
            line = kept.alone(self.path)
            self._try(line.__enter__)
            try:
                self.catch_up(wait=True)
                if self._unread:
                    raise SettingsError(f"配置文件这会儿读不出来，没改。过一会儿再试；一直这样，多半是这个文件没有读的权限：{self.path}")
                yield
            finally:
                line.__exit__(None, None, None)

    def _look(self) -> None:
        if self._unread:      # 启动时正好没读出来：能读了就接上，不能一直当他没设置过
            self.catch_up()

    def snapshot(self) -> Dict[str, Any]:
        """内部完整数据（含明文密钥）的副本：只给进程内逻辑用，绝不能直接返回给 HTTP。"""
        with self._lock:
            self._look()
            return copy.deepcopy(self._data)

    def get(self, section: str) -> Dict[str, Any]:
        with self._lock:
            self._look()
            return copy.deepcopy(self._data[section])

    def desktop_effective(self) -> Dict[str, Any]:
        """桌面操控实际要用的接入段：reuse_chat 时复用 chat（坐标/动作协议仍取 desktop 段）。"""
        with self._lock:
            self._look()
            d = copy.deepcopy(self._data["desktop"])
            if d.get("reuse_chat"):
                c = self._data["chat"]
                for k in ("preset", "base_url", "api_key", "model", "wire_format", "extra_headers", "extra_body"):
                    d[k] = copy.deepcopy(c.get(k))
                d["auth"] = c.get("auth", "")
            return d

    def endpoint_for(self, target: str = "chat") -> Dict[str, Any]:
        """按用途取实际生效的接入段（含明文密钥，仅进程内使用）：chat 或 desktop（desktop 会处理 reuse_chat）。"""
        return self.desktop_effective() if target == "desktop" else self.get("chat")

    def public_dict(self) -> Dict[str, Any]:
        with self._lock:
            self._look()
            d = copy.deepcopy(self._data)
        d["chat"] = _public_section(d["chat"])
        d["desktop"] = _public_section(d["desktop"])
        for name, prof in d["profiles"].items():
            prof["chat"] = _public_section(prof["chat"])
            prof["desktop"] = _public_section(prof["desktop"])
        return d

    # -- 写
    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """校验并合并部分更新，成功后原子落盘；返回 public_dict()。失败抛 SettingsError，原配置不变。"""
        if not isinstance(patch, dict):
            raise SettingsError("配置更新必须是 JSON 对象")
        patch = dict(patch)
        top_clear = patch.pop("clear_api_key", None)
        unknown = sorted(set(patch) - {"brain_mode", "attention", "hotwords", "word_packs", "chat", "desktop", "smart_ack", "instant_reflex", "preferences", "active_profile", "version",
                                       "profiles"})
        if unknown:
            raise SettingsError(f"未知配置项：{', '.join(unknown)}")
        with self._changing():
            new = copy.deepcopy(self._data)
            if "brain_mode" in patch:
                if patch["brain_mode"] not in ("direct", "external"):
                    raise SettingsError("brain_mode 必须是 direct 或 external")
                new["brain_mode"] = patch["brain_mode"]
            if "attention" in patch:
                if patch["attention"] not in ATTENTION_MODES:
                    raise SettingsError("attention 必须是 requests 或 everything")
                new["attention"] = patch["attention"]
            if "hotwords" in patch:
                new["hotwords"] = _validate_hotwords(patch["hotwords"])
            if "word_packs" in patch:
                new["word_packs"] = _validate_packs(patch["word_packs"])
            if patch.get("instant_reflex") is not None:
                reflex = _as_dict(patch["instant_reflex"], "instant_reflex")
                if set(reflex) - {"enabled"}:
                    raise SettingsError("instant_reflex 有未知字段")
                if "enabled" in reflex:
                    new["instant_reflex"]["enabled"] = _as_bool(reflex["enabled"], "instant_reflex.enabled")
            chat_patch = _as_dict(patch.get("chat"), "chat")
            if top_clear is not None:
                chat_patch = {**chat_patch, "clear_api_key": top_clear}
            if chat_patch:
                new["chat"] = _change_endpoint(new["chat"], chat_patch, "chat")
            if patch.get("desktop") is not None:
                new["desktop"] = _change_endpoint(new["desktop"], _as_dict(patch["desktop"], "desktop"), "desktop",
                                                  desktop=True)
            if patch.get("smart_ack") is not None:
                new["smart_ack"] = _merge_smart_ack(new["smart_ack"], _as_dict(patch["smart_ack"], "smart_ack"))
            if patch.get("preferences") is not None:
                new["preferences"] = _merge_prefs(new["preferences"], _as_dict(patch["preferences"], "preferences"))
            if "active_profile" in patch and patch["active_profile"]:
                name = str(patch["active_profile"])
                if name not in new["profiles"]:
                    raise SettingsError(f"没有名为 {name!r} 的配置方案")
                new["active_profile"] = name
            self._commit(new)
        return self.public_dict()

    def save_profile(self, name: str, label: str = "", data: Optional[Dict[str, Any]] = None,
                     activate: bool = True) -> Dict[str, Any]:
        """把当前 chat/desktop（可先叠加 data 里的修改）存成命名方案。"""
        name = str(name or "").strip()
        if not PROFILE_NAME_RE.match(name):
            raise SettingsError("方案名 1–40 个字符，只能含中英文、数字、空格、点、下划线和短横线")
        with self._changing():
            new = copy.deepcopy(self._data)
            if data:
                data = _as_dict(data, "profile")
                if data.get("chat") is not None:
                    new["chat"] = _change_endpoint(new["chat"], _as_dict(data["chat"], "chat"), "chat")
                if data.get("desktop") is not None:
                    new["desktop"] = _change_endpoint(new["desktop"], _as_dict(data["desktop"], "desktop"), "desktop",
                                                      desktop=True)
            if name not in new["profiles"] and len(new["profiles"]) >= 50:
                raise SettingsError("最多保存 50 个配置方案")
            new["profiles"][name] = {"label": (str(label).strip() or name)[:60], "chat": copy.deepcopy(new["chat"]),
                                     "desktop": copy.deepcopy(new["desktop"]), "updated": round(time.time(), 1)}
            if activate:
                new["active_profile"] = name
            self._commit(new)
        return self.public_dict()

    def switch_profile(self, name: str) -> Dict[str, Any]:
        with self._changing():
            prof = self._data["profiles"].get(str(name or ""))
            if prof is None:
                raise SettingsError(f"没有名为 {name!r} 的配置方案")
            new = copy.deepcopy(self._data)
            new["chat"] = copy.deepcopy(prof["chat"])
            new["desktop"] = copy.deepcopy(prof["desktop"])
            new["active_profile"] = str(name)
            self._commit(new)
        return self.public_dict()

    def delete_profile(self, name: str) -> Dict[str, Any]:
        with self._changing():
            if str(name or "") not in self._data["profiles"]:
                raise SettingsError(f"没有名为 {name!r} 的配置方案")
            new = copy.deepcopy(self._data)
            del new["profiles"][str(name)]
            if new["active_profile"] == name:
                new["active_profile"] = ""
            self._commit(new)
        return self.public_dict()

    def _commit(self, new: Dict[str, Any]) -> None:
        if self.persist:
            self._write(new)
        self._data = new
        cb = self.on_change
        if cb is not None:
            try:
                cb(self.public_dict())
            except Exception:
                pass

    def _write(self, data: Dict[str, Any]) -> None:
        """原子保存：同目录临时文件写完 fsync 再 os.replace；POSIX 下文件权限 0600。"""
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        if self._broken:      # 坏的那份留着，别盖没了
            self._try(lambda: kept.aside(self.path))
        self._try(lambda: kept.put(self.path, payload))
        self._broken, self._seen = False, kept.stamp(self.path)
        try:      # 一模一样再存一份：正本坏了还有它（删掉的密钥，两份里都没有）
            self._try(lambda: kept.put(self.path.with_name(self.path.name + ".bak"), payload))
        except SettingsError:
            pass

    @staticmethod
    def _try(do: Callable[[], None]) -> None:
        try:
            do()
        except OSError as e:
            raise SettingsError(f"配置保存失败：{type(e).__name__}: {e.strerror or e}") from None


# ======================================================================== 凭据解析

def read_opencode_fallback(path: Optional[Path] = None) -> Tuple[str, str, str]:
    """只读读取本机 ~/.config/opencode/opencode.json 中已配好的极速模型（兼容开发机），绝不打印密钥。"""
    p = Path(path) if path else (Path.home() / ".config" / "opencode" / "opencode.json")
    if not p.is_file():
        return "", "", ""
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return "", "", ""
    providers = data.get("provider") or {}
    if not isinstance(providers, dict):
        return "", "", ""
    ordered = sorted(providers.items(), key=lambda kv: 0 if kv[0] == "bailian" else 1)
    for _, prov in ordered:
        if not isinstance(prov, dict):
            continue
        opts = prov.get("options") or {}
        base = str(opts.get("baseURL") or opts.get("base_url") or "").strip()
        key = str(opts.get("apiKey") or opts.get("api_key") or "").strip()
        models = prov.get("models") or {}
        if not (base and key and isinstance(models, dict) and models):
            continue
        model_ids = list(models.keys())
        pick = next((m for m in model_ids if "flash" in m.lower() or "mini" in m.lower()), "")
        if not pick:
            pick = next((m for m in model_ids if not (isinstance(models[m], dict) and models[m].get("reasoning"))),
                        model_ids[0])
        return base, key, pick
    return "", "", ""


def endpoint_usable(ep: Optional[Mapping[str, Any]]) -> bool:
    if not ep or not ep.get("base_url"):
        return False
    return bool(ep.get("api_key")) or str(ep.get("auth") or "") == "none"


def resolve_chat_endpoint(store: Any = None, env: Optional[Mapping[str, str]] = None,
                          opencode_cfg: Any = None) -> Dict[str, Any]:
    """统一解析对话模型凭据。

    优先级：显式环境变量（AV_CHAT_* > DEEPSEEK_* > OPENAI_*）→ 本配置中心已保存的 chat 段 →
    只读兜底 opencode.json（仅在前两者都没配全时补缺）。
    store=None 读默认配置文件，store=False 跳过；opencode_cfg=False 跳过 opencode 兜底。
    返回 dict（含明文 api_key，只给进程内调用方用），source ∈ env / settings / opencode / none。"""
    env = os.environ if env is None else env
    base = (env.get("AV_CHAT_BASE_URL") or env.get("DEEPSEEK_BASE_URL") or env.get("OPENAI_BASE_URL") or "").strip()
    key = (env.get("AV_CHAT_API_KEY") or env.get("DEEPSEEK_API_KEY") or env.get("OPENAI_API_KEY") or "").strip()
    model = (env.get("AV_CHAT_MODEL") or env.get("AV_MODEL") or env.get("DEEPSEEK_MODEL") or "").strip()
    thinking = (env.get("AV_CHAT_THINKING") or env.get("AV_THINKING") or "").strip().lower()
    ep: Dict[str, Any] = {"base_url": base, "api_key": key, "model": model, "thinking": thinking,
                          "wire_format": "openai_chat", "auth": "", "extra_headers": {}, "extra_body": {},
                          "preset": "", "source": "env" if (base and key) else "none"}
    if not (base and key):
        st = None
        if store is None:
            try:
                st = SettingsStore.default(env if env is not os.environ else None)
            except Exception:
                st = None
        elif store is not False:
            st = store
        chat = st.get("chat") if st is not None else None
        if chat and endpoint_usable(chat):
            ep.update({"base_url": base or chat["base_url"], "api_key": chat.get("api_key", ""),      # 只给了环境变量里的密钥、没给地址：那把是别家的，不往这个地址发
                       "model": model or chat.get("model", ""), "thinking": thinking or chat.get("thinking", "off"),
                       "wire_format": chat.get("wire_format") or "openai_chat", "auth": chat.get("auth", ""),
                       "extra_headers": dict(chat.get("extra_headers") or {}),
                       "extra_body": dict(chat.get("extra_body") or {}), "preset": chat.get("preset", ""),
                       "source": "settings"})
        elif opencode_cfg is not False:
            fb_base, fb_key, fb_model = read_opencode_fallback(opencode_cfg or None)
            if fb_base or fb_key:
                ep.update({"base_url": base or fb_base, "api_key": key or fb_key, "model": model or fb_model,
                           "source": "opencode"})
    ep["thinking"] = ep["thinking"] if ep["thinking"] in THINKING_MODES else "off"
    if not endpoint_usable(ep):
        ep["source"] = "none"
    return ep


def public_endpoint(ep: Mapping[str, Any]) -> Dict[str, Any]:
    return {"source": ep.get("source", "none"), "base_url": ep.get("base_url", ""), "model": ep.get("model", ""),
            "wire_format": ep.get("wire_format", "openai_chat"), "api_key_set": bool(ep.get("api_key")),
            "api_key_masked": mask_key(ep.get("api_key", "")), "usable": endpoint_usable(ep)}


# ======================================================================== 一次性对话请求（测试连接 / 拟人承接共用）

def _default_auth(wire: str) -> str:
    return {"anthropic": "x-api-key", "gemini": "header:x-goog-api-key"}.get(wire, "bearer")


def _thinking_off_fields(base_url: str) -> Dict[str, Any]:
    # OpenAI 官方接口会拒绝不认识的参数；其余 OpenAI 兼容网关（百炼 / DeepSeek / Qwen…）用这两个字段关慢思考
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if host == "api.openai.com":
        return {}
    return {"enable_thinking": False, "thinking": {"type": "disabled"}}


def build_request(cfg: Mapping[str, Any], system: str, user: str, max_tokens: int,
                  temperature: float = 0.6) -> Tuple[str, bytes, Dict[str, str]]:
    """按 wire_format 组装 (url, body, headers)。"""
    wire = str(cfg.get("wire_format") or "openai_chat")
    base = str(cfg.get("base_url") or "").rstrip("/")
    model = str(cfg.get("model") or "")
    key = str(cfg.get("api_key") or "")
    auth = str(cfg.get("auth") or "") or _default_auth(wire)
    thinking_on = str(cfg.get("thinking") or "off") == "on"
    headers: Dict[str, str] = {"Content-Type": "application/json", "Accept": "application/json"}
    if wire == "anthropic":
        url = base if base.endswith("/messages") else base + "/messages"
        headers["anthropic-version"] = "2023-06-01"
        body: Dict[str, Any] = {"model": model, "max_tokens": max_tokens, "temperature": temperature,
                                "messages": [{"role": "user", "content": user}]}
        if system:
            body["system"] = system
    elif wire == "gemini":
        url = base if ":generateContent" in base else f"{base}/models/{urllib.parse.quote(model, safe='')}:generateContent"
        body = {"contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature}}
        if not thinking_on:
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
    elif wire == "openai_responses":
        url = base if base.endswith("/responses") else base + "/responses"
        body = {"model": model, "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "max_output_tokens": max(16, max_tokens)}
    else:  # openai_chat / custom_http（custom_http 的 base_url 视为完整端点）
        if wire == "custom_http":
            url = base
        else:
            url = base if base.endswith("/chat/completions") else base + "/chat/completions"
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
        body = {"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": temperature,
                "stream": False}
        if not thinking_on:
            body.update(_thinking_off_fields(base))
    extra_body = cfg.get("extra_body") or {}
    if isinstance(extra_body, dict):
        body.update(copy.deepcopy(extra_body))
    if key:
        a = auth.lower()
        if a == "bearer":
            headers["Authorization"] = f"Bearer {key}"
        elif a == "x-api-key":
            headers["x-api-key"] = key
        elif a == "query":
            url += ("&" if "?" in url else "?") + "key=" + urllib.parse.quote(key, safe="")
        elif a.startswith("header:"):
            headers[auth.split(":", 1)[1].strip()] = key
    for hk, hv in (cfg.get("extra_headers") or {}).items():
        headers[str(hk)] = str(hv)
    return url, json.dumps(body, ensure_ascii=False).encode("utf-8"), headers


def parse_reply(wire: str, data: Any) -> str:
    """从各家非流式响应里取出文本。"""
    if not isinstance(data, dict):
        return ""
    try:
        if wire == "anthropic":
            return "".join(b.get("text", "") for b in data.get("content") or [] if isinstance(b, dict))
        if wire == "gemini":
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        if wire == "openai_responses":
            if isinstance(data.get("output_text"), str):
                return data["output_text"]
            out = []
            for item in data.get("output") or []:
                for c in (item.get("content") or []) if isinstance(item, dict) else []:
                    if isinstance(c, dict) and c.get("type") in ("output_text", "text"):
                        out.append(c.get("text", ""))
            return "".join(out)
        choices = data.get("choices")
        if choices:
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                return "".join(c.get("text", "") for c in content if isinstance(c, dict))
            return str(content or choices[0].get("text") or "")
        for k in ("text", "output", "reply", "content"):
            v = data.get(k)
            if isinstance(v, str):
                return v
            if isinstance(v, dict) and isinstance(v.get("text"), str):
                return v["text"]
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""
    return ""


_TRANSPORT_LOCK = threading.Lock()
_SHARED_TRANSPORT: Any = None


def shared_transport() -> Any:
    """进程内共享的 Keep-Alive 连接池（desktop.deepseek.KeepAliveTransport）；不可用时返回 None 走 urllib。"""
    global _SHARED_TRANSPORT
    with _TRANSPORT_LOCK:
        if _SHARED_TRANSPORT is None:
            try:
                from desktop.deepseek import KeepAliveTransport
                _SHARED_TRANSPORT = KeepAliveTransport(max_idle=2)
            except Exception:
                _SHARED_TRANSPORT = False
        return _SHARED_TRANSPORT or None


METER: Optional[Callable] = None      # 记用量的，usage.start() 会接上：(哪一种, 发的内容, 服务商报的数, 收到几个字, 多问的几份, 没成, 型号)


def post_json(url: str, body: bytes, headers: Dict[str, str], timeout: float, transport: Any = None, kind: str = "test") -> Any:
    """POST 并解析 JSON。transport 需有 post(url, body, headers, timeout) → 带 read() 的响应（可注入 mock）。kind：用在哪，只用来记用量。"""
    if METER is None:
        return _post_json(url, body, headers, timeout, transport)[0]
    sent = json.loads(body)
    named = str(sent.get("model") or "") or urllib.parse.unquote((re.findall(r"/models/([^/:?]+):", url) or [""])[0])      # Gemini 的型号写在地址里
    try:
        data, resp = _post_json(url, body, headers, timeout, transport)
    except Exception as e:
        METER(kind, sent, None, 0, (), e, named)
        raise
    told = data if isinstance(data, dict) else {}
    METER(kind, sent, told.get("usage") or told.get("usageMetadata"), 8, getattr(resp, "again", ()), None, getattr(resp, "model", "") or named)
    return data


def _post_json(url: str, body: bytes, headers: Dict[str, str], timeout: float, transport: Any) -> Tuple[Any, Any]:
    t = transport if transport is not None else shared_transport()
    proxied = bool(t is not None and callable(getattr(t, "proxied", None)) and t.proxied(url))
    if t is not None and not proxied:
        resp = t.post(url, body, headers, timeout)
        try:
            raw = resp.read()
        finally:
            fin = getattr(resp, "finish", None)
            if callable(fin):
                fin(drain=True)
    else:
        resp = None
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with quota.through(open_url, req, timeout) as r:  # noqa: S310 - 用户自己配置的模型地址
            raw, ask = r.read(), getattr(r, "ask", None)
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    ask = getattr(resp, "ask", None) if resp is not None else ask
    if isinstance(ask, quota.Ask):
        ask.heard(raw.decode("utf-8", "replace"))
    return json.loads(raw.decode("utf-8") or "{}"), resp


def describe_error(e: BaseException, secrets: Tuple[str, ...] = ()) -> str:
    if isinstance(e, urllib.error.HTTPError):
        detail = quota.body_of(e).decode("utf-8", "replace")
        head = f"HTTP {e.code} {e.reason or ''}".strip()
        msg = head + (f"：{detail[:300]}" if detail else "")
        if said := quota.explain(f"{head}：{detail}"):      # 额度没了、问得太密：拿整段原文判断，先说人话，原文截一段留在后面
            msg = f"{said}（{msg}）"
    elif isinstance(e, urllib.error.URLError):
        msg = f"网络错误：{e.reason}"
    elif isinstance(e, TimeoutError) or "timed out" in str(e).lower():
        msg = "请求超时"
    elif isinstance(e, ValueError):
        msg = f"响应不是有效 JSON：{e}"
    else:
        msg = f"{type(e).__name__}: {e}"
    return redact(msg, secrets)[:400]


def chat_once(cfg: Mapping[str, Any], system: str, user: str, max_tokens: int = 24, timeout: float = 5.0,
              temperature: float = 0.6, transport: Any = None, kind: str = "test") -> str:
    url, body, headers = build_request(cfg, system, user, max_tokens, temperature)
    data = post_json(url, body, headers, timeout, transport, kind)
    return parse_reply(str(cfg.get("wire_format") or "openai_chat"), data)


def build_models_request(cfg: Mapping[str, Any]) -> Tuple[str, Dict[str, str]]:
    """按 wire_format 组装拉取可用模型列表的 GET (url, headers)。"""
    wire = str(cfg.get("wire_format") or "openai_chat")
    base = str(cfg.get("base_url") or "").rstrip("/")
    key = str(cfg.get("api_key") or "")
    auth = str(cfg.get("auth") or "") or _default_auth(wire)
    headers: Dict[str, str] = {"Accept": "application/json"}
    if wire == "anthropic":
        if base.endswith("/messages"):
            base = base[:-len("/messages")]
        elif "/models/" in base:
            base = base.split("/models/", 1)[0]
        url = base if base.endswith("/models") else base + "/models"
        headers["anthropic-version"] = "2023-06-01"
    elif wire == "gemini":
        if base.endswith(":generateContent"):
            base = base[:-len(":generateContent")]
        if "/models/" in base:
            base = base.split("/models/", 1)[0]
        url = base if base.endswith("/models") else base + "/models"
    else:  # openai_chat / openai_responses / custom_http
        for suffix in ("/chat/completions", "/responses"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        url = base if base.endswith("/models") else base + "/models"
    if key:
        a = auth.lower()
        if a == "bearer":
            headers["Authorization"] = f"Bearer {key}"
        elif a == "x-api-key":
            headers["x-api-key"] = key
        elif a == "query":
            url += ("&" if "?" in url else "?") + "key=" + urllib.parse.quote(key, safe="")
        elif a.startswith("header:"):
            headers[auth.split(":", 1)[1].strip()] = key
    for hk, hv in (cfg.get("extra_headers") or {}).items():
        headers[str(hk)] = str(hv)
    return url, headers


def get_json(url: str, headers: Dict[str, str], timeout: float, transport: Any = None) -> Any:
    """GET 并解析 JSON。transport 可注入 mock：需有 get(url, headers, timeout) → 带 read() 的响应。"""
    if transport is not None and callable(getattr(transport, "get", None)):
        resp = transport.get(url, headers, timeout)
        try:
            raw = resp.read()
        finally:
            fin = getattr(resp, "finish", None)
            if callable(fin):
                fin(drain=True)
    else:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with open_url(req, timeout) as r:  # noqa: S310 - 用户自己配置的模型地址
            raw = r.read()
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return json.loads(raw.decode("utf-8", "replace") or "{}")


def parse_model_ids(data: Any) -> list:
    """兼容 OpenAI / 百炼 / DeepSeek / Anthropic / Gemini / Ollama 的模型列表 JSON，去重保序。"""
    entries: list = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        if isinstance(data.get("data"), list):
            entries = data["data"]
        elif isinstance(data.get("models"), list):
            entries = data["models"]
        elif isinstance(data.get("data"), dict) and isinstance(data["data"].get("models"), list):
            entries = data["data"]["models"]
    out: list = []
    seen = set()
    for item in entries:
        s = ""
        if isinstance(item, str):
            s = item.strip()
        elif isinstance(item, dict):
            for k in ("id", "name", "model"):
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    s = v.strip()
                    break
        if s.startswith("models/"):
            s = s[len("models/"):].strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _suggest_model(models: list) -> str:
    for m in models:
        low = str(m).lower()
        if "flash" in low or "mini" in low or "chat" in low:
            return str(m)
    return str(models[0]) if models else ""


def list_models(cfg: Mapping[str, Any], transport: Any = None, timeout: float = 10.0,
                verify_current: bool = False) -> Dict[str, Any]:
    """GET /models 检测该网关可用模型列表，并校验当前填入的模型是否在其中。

    /models 返回 404 / 405 / 501 或空列表且有当前模型时，自动回退单模型探活（test_connection）。
    返回值所有字符串一律脱敏。"""
    cfg = dict(cfg or {})
    api_key = str(cfg.get("api_key") or "")
    secrets = tuple(s for s in (api_key,) if s)
    base_url = str(cfg.get("base_url") or "").strip()
    current_model = str(cfg.get("model") or "").strip()
    out: Dict[str, Any] = {
        "ok": False, "models": [], "count": 0, "current_model": current_model, "current_in_list": None,
        "suggested_model": "", "warning": "", "verified": None, "verify_reply": "", "latency_ms": 0.0,
        "error": "", "base_url": base_url, "models_endpoint_supported": True,
    }
    if not base_url:
        out["error"] = "请先填写 Base URL"
        return out
    if not api_key and str(cfg.get("auth") or "") != "none":
        out["error"] = "请先填写 API Key（本地 Ollama 等无需密钥的服务请把鉴权设为 none）"
        return out
    t0 = time.perf_counter()
    models: list = []
    list_error = ""
    unsupported = False
    try:
        url, headers = build_models_request(cfg)
        data = get_json(url, headers, timeout, transport)
        models = parse_model_ids(data)
    except Exception as e:  # noqa: BLE001 - 任何失败都转成脱敏后的提示
        list_error = describe_error(e, secrets)
        unsupported = isinstance(e, urllib.error.HTTPError) and e.code in (404, 405, 501)
    if unsupported or not models:
        if current_model and (unsupported or not list_error):
            r = test_connection(cfg, transport=transport, timeout=timeout)
            out["models_endpoint_supported"] = False
            out["verified"] = bool(r.get("ok"))
            out["verify_reply"] = redact(str(r.get("reply") or ""), secrets)[:120]
            if r.get("ok"):
                out["ok"] = True
                out["warning"] = "该网关不支持 /models 列表接口，但已实测当前模型可用"
                out["error"] = ""
            else:
                out["ok"] = False
                out["error"] = redact(str(r.get("error") or "") or list_error or "模型探活失败", secrets)[:400]
        else:
            out["models_endpoint_supported"] = not unsupported
            out["error"] = redact(list_error or "该地址未返回可用模型列表", secrets)[:400]
        out["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        out["current_model"] = redact(current_model, secrets)
        out["base_url"] = redact(base_url, secrets)
        return out
    models = [redact(m, secrets) for m in models]
    out["ok"] = True
    out["models"] = models
    out["count"] = len(models)
    cur = redact(current_model, secrets)
    if cur:
        in_list = cur in models
        out["current_in_list"] = in_list
        if not in_list:
            suggested = _suggest_model(models)
            out["suggested_model"] = suggested
            out["warning"] = redact(
                f"当前填入的模型「{current_model}」不在该地址的可用列表中，直接调用可能报 404，建议从下方可用模型中选择", secrets)
            if suggested:
                out["warning"] += f"（推荐：{suggested}）"
    else:
        out["suggested_model"] = _suggest_model(models)
    if verify_current and current_model:
        r = test_connection(cfg, transport=transport, timeout=timeout)
        out["verified"] = bool(r.get("ok"))
        out["verify_reply"] = redact(str(r.get("reply") or ""), secrets)[:120]
        if not r.get("ok"):
            err = redact(str(r.get("error") or ""), secrets)[:300]
            note = "当前模型实测未通过" + (f"：{err}" if err else "")
            out["warning"] = (out["warning"] + "；" + note) if out["warning"] else note
    out["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    out["current_model"] = cur
    out["base_url"] = redact(base_url, secrets)
    return out


def test_connection(cfg: Mapping[str, Any], transport: Any = None, timeout: float = 12.0) -> Dict[str, Any]:
    """发一个极小请求（max_tokens=16，关闭慢思考）测连通与首响延迟。返回值与错误一律脱敏。"""
    cfg = dict(cfg or {})
    secrets = tuple(s for s in (str(cfg.get("api_key") or ""),) if s)
    out: Dict[str, Any] = {"ok": False, "latency_ms": 0.0, "reply": "", "error": "",
                           "model": str(cfg.get("model") or ""), "base_url": str(cfg.get("base_url") or "")}
    if not cfg.get("base_url"):
        out["error"] = "请先填写 Base URL"
        return out
    if not cfg.get("api_key") and str(cfg.get("auth") or "") != "none":
        out["error"] = "请先填写 API Key（本地 Ollama 等无需密钥的服务请把鉴权设为 none）"
        return out
    if not cfg.get("model") and str(cfg.get("wire_format") or "") != "custom_http":
        out["error"] = "请先填写模型名"
        return out
    cfg["thinking"] = "off"
    t0 = time.perf_counter()
    try:
        reply = chat_once(cfg, "", "ping，只回复 ok", max_tokens=16, timeout=timeout, temperature=0.0,
                          transport=transport)
        out["ok"] = True
        out["reply"] = redact(reply.strip(), secrets)[:120]
    except Exception as e:  # noqa: BLE001 - 任何失败都转成脱敏后的提示
        out["error"] = describe_error(e, secrets)
    out["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


__all__ = ["ASSIST_TIERS", "CURSOR_PRESETS", "CURSOR_THEMES", "PROVIDER_PRESETS", "SettingsError", "SettingsStore", "WIRE_FORMATS", "build_models_request", "build_request", "chat_once",
           "default_config_path", "default_settings", "endpoint_usable", "get_json", "list_models", "mask_key", "parse_model_ids", "parse_reply",
           "public_endpoint", "read_opencode_fallback", "redact", "resolve_chat_endpoint", "test_connection"]
