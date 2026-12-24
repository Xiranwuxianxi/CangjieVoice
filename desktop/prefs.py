"""本地配置后台偏好的软读取（纯标准库）：虚拟光标节奏预设 / 主题、模型自适应补偿档位。

desktop 包必须能脱离仓库根目录独立使用，所以 settings_store 一律通过 importlib.import_module 软导入：
不存在、读失败、AV_DESKTOP_SETTINGS=0 时都退回内置默认值，绝不抛错。

热生效：按配置文件 (mtime_ns, size, inode) 做签名缓存。配置后台（语音服务进程）保存后文件签名变化，
桌面 MCP 进程下一次操作前读到的就是新值，无需重启；签名不变时只花一次 os.stat。
"""
from __future__ import annotations

import importlib
import os
import threading
from typing import Any, Dict, Mapping, Optional

# 节奏预设 → 基准滑行时长（毫秒，实际再按距离做 adaptive_motion_ms 自适应）；off = 关闭虚拟光标
CURSOR_PRESETS: Dict[str, float] = {"natural": 220.0, "gentle": 290.0, "fast": 110.0, "off": 0.0}
CURSOR_THEMES = ("cyan", "emerald", "amber", "violet")
ASSIST_TIERS = ("auto", "strong", "standard", "assisted")

_LOCK = threading.Lock()
_CACHE: Dict[str, tuple] = {}


def defaults() -> Dict[str, Any]:
    return {"cursor_preset": None, "cursor_theme": None, "assist_tier": "auto", "hold_s": None, "learn_me": True, "source": "default"}


def settings_disabled(env: Optional[Mapping[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("AV_DESKTOP_SETTINGS") or "1").strip().lower() in ("0", "false", "no", "off")


def _extract(prefs: Any, desk: Any) -> Dict[str, Any]:
    out = defaults()
    prefs = prefs if isinstance(prefs, dict) else {}
    desk = desk if isinstance(desk, dict) else {}
    p = str(prefs.get("cursor_preset") or "").strip().lower()
    if p in CURSOR_PRESETS:
        out["cursor_preset"] = p
    t = str(prefs.get("cursor_theme") or "").strip().lower()
    if t in CURSOR_THEMES:
        out["cursor_theme"] = t
    h = prefs.get("hold_s")
    if isinstance(h, (int, float)) and not isinstance(h, bool) and 0 <= h <= 10:
        out["hold_s"] = float(h)
    out["learn_me"] = prefs.get("learn_me") is not False
    a = str(desk.get("assist_tier") or "auto").strip().lower()
    out["assist_tier"] = a if a in ASSIST_TIERS else "auto"
    out["source"] = "settings"
    return out


def read_desktop_prefs(env: Optional[Mapping[str, str]] = None, store: Any = None) -> Dict[str, Any]:
    """返回 {cursor_preset, cursor_theme, assist_tier, source}。

    store 可注入任意带 get(section) 的对象（测试 / 进程内）；否则读 settings_store 默认配置文件（带签名缓存）。"""
    if store is not None:
        try:
            return _extract(store.get("preferences"), store.get("desktop"))
        except Exception:
            return defaults()
    env = os.environ if env is None else env
    if settings_disabled(env):
        return defaults()
    try:
        ss = importlib.import_module("settings_store")
    except ImportError:
        return defaults()
    try:
        path = ss.default_config_path(None if env is os.environ else env)
        st = os.stat(path)
    except (OSError, ValueError, TypeError, AttributeError):
        return defaults()
    sig = (st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))
    key = str(path)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == sig:
            return dict(hit[1])
    try:
        snap = ss.SettingsStore(path, persist=False)  # persist=False：只读，绝不回写用户配置
        out = _extract(snap.get("preferences"), snap.get("desktop"))
    except Exception:
        return defaults()
    with _LOCK:
        _CACHE[key] = (sig, dict(out))
    return out


def cursor_overrides(env: Optional[Mapping[str, str]] = None, store: Any = None) -> Dict[str, Any]:
    """配置后台里的虚拟光标偏好 → VirtualCursor.configure() 参数；已被环境变量显式覆盖的项不返回。

    AV_VIRTUAL_CURSOR 覆盖开关、AV_VIRTUAL_CURSOR_MS 覆盖滑行时长、AV_VIRTUAL_CURSOR_THEME 覆盖主题。"""
    env_map = os.environ if env is None else env
    p = read_desktop_prefs(env, store)
    out: Dict[str, Any] = {}
    preset = p.get("cursor_preset")
    if preset:
        if not (env_map.get("AV_VIRTUAL_CURSOR") or "").strip():
            out["enabled"] = preset != "off"
        if preset != "off" and not (env_map.get("AV_VIRTUAL_CURSOR_MS") or "").strip():
            out["motion_ms"] = CURSOR_PRESETS[preset]
        out["preset"] = preset
    theme = p.get("cursor_theme")
    if theme and not (env_map.get("AV_VIRTUAL_CURSOR_THEME") or "").strip():
        out["theme"] = theme
    return out


def assist_tier_override(env: Optional[Mapping[str, str]] = None, store: Any = None) -> str:
    """生效的补偿档位：环境变量 AV_MODEL_ASSIST（非 auto）优先，其次配置后台 desktop.assist_tier，默认 auto。"""
    env_map = os.environ if env is None else env
    ev = (env_map.get("AV_MODEL_ASSIST") or "").strip().lower()
    if ev and ev != "auto":
        return ev
    return read_desktop_prefs(env, store).get("assist_tier") or "auto"


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()
