"""极速流式语音直连大脑（0.6s 级首字开口 + 0-LLM 秒开桌面/打字/填表/礼貌回应）。

核心降延迟路径（全部标准库，Win / macOS / Linux 通用）：
1. 本地 0-LLM 秒回快通道：礼貌寒暄（0ms 缓存）、打开/切换软件、语音打字/替换/清空、自动填表（<25ms），不进大模型；
2. 持久化 HTTPS Keep-Alive 连接池（复用 TCP+TLS，省 300–450ms 握手）；
3. 默认关闭慢思考（enable_thinking=False + thinking={"type":"disabled"}），彻底消除 1.5–2.5s 隐藏 CoT 空等；
4. 边生成边按气口分句推送到 AgentVoice `/say (wait=false)`：首句 4–20 字一到立刻合成发声，总延迟压缩到 ~0.6–0.8s；
5. 硬滑动历史窗口（默认保留最近 12 轮），高强度连聊上百轮也不会越聊越慢。

用法：
  av chat                                   # 自动复用本机配置的极速模型（如 bailian deepseek-v4.1-flash-1214）
  av chat --model deepseek-v4.1-flash-1214 --base-url https://...
  av chat --once "你好你好"                 # 单轮压测（打印首字/首句/总耗时）
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop.deepseek import KeepAliveTransport, iter_sse  # noqa: E402
from desktop.protocol import ExecutionMode, Platform  # noqa: E402

DEFAULT_SYSTEM_PROMPT = (
    "你正在和用户实时通电话。像真人朋友一样自然干脆地回应：\n"
    "- 简单闲聊或确认只用 1 句（8–25 字），直接先给结论，不要铺垫和废话；\n"
    "- 复杂问题控制在 1–2 句核心要点，口语化，绝不用 Markdown、列表、代码块、链接或长路径；\n"
    "- 用户道谢、打招呼或道别时简短自然地礼貌回应。"
)

EXIT_RE = re.compile(r"^(?:结束语音|退出语音(?:模式)?|挂了吧|先挂了|关闭语音(?:对话)?)$")
FIRST_CLAUSE_BREAK = re.compile(r"[，。！？；：,!?;:\n]")
NEXT_CLAUSE_BREAK = re.compile(r"[。！？!?；;\n]")
SOFT_CLAUSE_BREAK = re.compile(r"[，,、：:]")
_COURTESY_THANKS = re.compile(
    r"^(?:(?:好的?|行|不用了?|没事了?|算了|不需要了?|可以了?)\s*[，,、。]?\s*)?"
    r"(?:谢谢(?:你|啦|哈|啊|哦|了)?|多谢(?:啦|了)?|非常感谢|太感谢了?|感谢(?:你|啦)?|辛苦了?|麻烦(?:你)?了?|"
    r"thanks?(?:\s+a\s+lot|\s+so\s+much)?|thank\s+you(?:\s+very\s+much|\s+so\s+much)?|thx|appreciate\s+it)$",
    re.I,
)
_COURTESY_HELLO = re.compile(r"^(?:你好(?:呀|啊|吗)?|哈喽|嗨|在吗|在不在|hello|hi(?:\s+there)?|hey(?:\s+there)?)$", re.I)
_COURTESY_BYE = re.compile(r"^(?:拜拜|再见|回头聊|先这样(?:吧|了)?|bye(?:\s*bye)?|goodbye|see\s+you)$", re.I)


def _fast_courtesy(text: str) -> str:
    s = re.sub(r"[。.!！?？~～\s]+$", "", (text or "").strip())
    if not s or len(s) > 24:
        return ""
    if _COURTESY_THANKS.match(s):
        return "不客气，随时叫我。"
    if _COURTESY_HELLO.match(s):
        return "我在，你说。"
    if _COURTESY_BYE.match(s):
        return "好的，回头聊。"
    return ""


def current_platform() -> Platform:
    if sys.platform.startswith("win"):
        return Platform.WINDOWS
    if sys.platform == "darwin":
        return Platform.MACOS
    return Platform.LINUX


@dataclass
class FastChatConfig:
    base_url: str = ""
    api_key: str = ""
    model: str = "deepseek-v4.1-flash-1214"
    thinking: str = "off"          # off | on
    max_tokens: int = 160
    temperature: float = 0.4
    max_turns: int = 12            # 保留最近 N 轮对话，防长聊变慢
    timeout: float = 30.0
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    agent_name: str = "AgentVoice"
    desktop_enabled: bool = True
    desktop_mode: str = "drive"    # drive | dry-run | guide

    @property
    def endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        return base if base.endswith("/chat/completions") else base + "/chat/completions"

    def public(self) -> dict:
        return {
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "thinking": self.thinking,
            "max_turns": self.max_turns,
            "desktop_enabled": self.desktop_enabled,
            "desktop_mode": self.desktop_mode,
        }


def _read_opencode_fallback(path: Optional[Path] = None) -> Tuple[str, str, str]:
    """只读读取本机 ~/.config/opencode/opencode.json 中已配好的极速模型，绝不打印密钥。"""
    p = path or (Path.home() / ".config" / "opencode" / "opencode.json")
    if not p.is_file():
        return "", "", ""
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return "", "", ""
    providers = data.get("provider") or {}
    if not isinstance(providers, dict):
        return "", "", ""
    # 优先选带 flash 模型的 OpenAI 兼容提供商（如 bailian）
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


def discover_config(
    env: Optional[Mapping[str, str]] = None,
    opencode_cfg: Optional[Path] = None,
    **overrides,
) -> FastChatConfig:
    env = os.environ if env is None else env
    base = (env.get("AV_CHAT_BASE_URL") or env.get("DEEPSEEK_BASE_URL") or env.get("OPENAI_BASE_URL") or "").strip()
    key = (env.get("AV_CHAT_API_KEY") or env.get("DEEPSEEK_API_KEY") or env.get("OPENAI_API_KEY") or "").strip()
    model = (env.get("AV_CHAT_MODEL") or env.get("AV_MODEL") or env.get("DEEPSEEK_MODEL") or "").strip()
    if not (base and key):
        fb_base, fb_key, fb_model = _read_opencode_fallback(opencode_cfg)
        base = base or fb_base
        key = key or fb_key
        model = model or fb_model
    model = model or "deepseek-v4.1-flash-1214"
    thinking = (env.get("AV_CHAT_THINKING") or env.get("AV_THINKING") or "off").strip().lower()
    cfg = FastChatConfig(base_url=base, api_key=key, model=model, thinking=thinking)
    for k, v in overrides.items():
        if v is not None and hasattr(cfg, k):
            setattr(cfg, k, v)
    return cfg


class ClauseStreamSplitter:
    """流式分句器：首句在 4–20 字遇到首个标点就立刻吐出压低首字延迟，后续按整句吐出保持真人连贯语调。"""

    def __init__(self, first_min: int = 4, first_max: int = 20, next_max: int = 44):
        self.first_min = first_min
        self.first_max = first_max
        self.next_max = next_max
        self.buf = ""
        self.emitted = 0

    def feed(self, delta: str) -> List[str]:
        if not delta:
            return []
        self.buf += delta
        out: List[str] = []
        while self.buf:
            if self.emitted == 0:
                m = FIRST_CLAUSE_BREAK.search(self.buf)
                if m and m.end() >= self.first_min:
                    piece = self.buf[:m.end()].strip()
                    self.buf = self.buf[m.end():].lstrip()
                    if piece:
                        out.append(piece)
                        self.emitted += 1
                    continue
                if len(self.buf) >= self.first_max:
                    piece = self.buf.strip()
                    self.buf = ""
                    if piece:
                        out.append(piece)
                        self.emitted += 1
                break
            m = NEXT_CLAUSE_BREAK.search(self.buf)
            if m:
                piece = self.buf[:m.end()].strip()
                self.buf = self.buf[m.end():].lstrip()
                if piece:
                    out.append(piece)
                    self.emitted += 1
                continue
            if len(self.buf) >= self.next_max:
                ms = list(SOFT_CLAUSE_BREAK.finditer(self.buf))
                cut = ms[-1].end() if ms else len(self.buf)
                piece = self.buf[:cut].strip()
                self.buf = self.buf[cut:].lstrip()
                if piece:
                    out.append(piece)
                    self.emitted += 1
                continue
            break
        return out

    def flush(self) -> Optional[str]:
        rest = self.buf.strip()
        self.buf = ""
        if rest:
            self.emitted += 1
            return rest
        return None


class LocalAVClient:
    """连接本机 AgentVoice 服务（127.0.0.1:8765）的持久化 HTTP 客户端，省去每句新建 TCP 连接。"""

    def __init__(self, url: str = "http://127.0.0.1:8765"):
        self.url = url.rstrip("/")
        u = urllib.parse.urlsplit(self.url)
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 8765
        self._conn: Optional[http.client.HTTPConnection] = None

    def _get_conn(self, timeout: float) -> http.client.HTTPConnection:
        if self._conn is None or self._conn.sock is None:
            self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        else:
            self._conn.timeout = timeout
            try:
                self._conn.sock.settimeout(timeout)
            except OSError:
                self._conn.close()
                self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        return self._conn

    def call(self, path: str, body: Optional[dict] = None, timeout: float = 15.0) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        method = "POST" if data is not None else "GET"
        headers = {"Connection": "keep-alive"}
        if data is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        for attempt in range(2):
            conn = self._get_conn(timeout)
            try:
                conn.request(method, path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
            except (http.client.HTTPException, OSError):
                if self._conn is not None:
                    self._conn.close()
                    self._conn = None
                if attempt == 1:
                    raise
        return {}

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class FastVoiceBrain:
    """极速语音大脑：本地 0-LLM 秒通道 + 持久化 Keep-Alive 无思考流式直连。"""

    def __init__(
        self,
        config: Optional[FastChatConfig] = None,
        transport: Optional[KeepAliveTransport] = None,
        desktop_executor: Optional[Callable[[str], Optional[str]]] = None,
        control_fn: Optional[Callable[[str, object], dict]] = None,
        clock: Callable[[], float] = time.perf_counter,
    ):
        self.config = config or discover_config()
        self.transport = transport or KeepAliveTransport(max_idle=2)
        self.desktop_executor = desktop_executor
        self.control_fn = control_fn
        self.clock = clock
        self.history: List[Dict[str, str]] = []
        self._runner = None
        self._instant_router = None

    def close(self) -> None:
        self.transport.close()

    def build_payload(self, user_text: str) -> dict:
        c = self.config
        msgs = [{"role": "system", "content": c.system_prompt}]
        if c.max_turns > 0 and self.history:
            msgs.extend(self.history[-(c.max_turns * 2):])
        msgs.append({"role": "user", "content": user_text})
        payload: dict = {
            "model": c.model,
            "messages": msgs,
            "stream": True,
            "max_tokens": int(c.max_tokens),
            "temperature": c.temperature,
        }
        if str(c.thinking).lower() in ("off", "false", "0", "disabled", "none"):
            payload["enable_thinking"] = False
            payload["thinking"] = {"type": "disabled"}
        return payload

    def _run_desktop_instant(self, text: str) -> Optional[str]:
        if not self.config.desktop_enabled:
            return None
        if self.desktop_executor is not None:
            return self.desktop_executor(text)
        try:
            from desktop.forms import parse_form_utterance
            from desktop.instant import InstantRouter
            from desktop.runner import DesktopRunner
        except Exception:
            return None
        if self._instant_router is None:
            self._instant_router = InstantRouter()
        plat = current_platform()
        mode = ExecutionMode.parse(self.config.desktop_mode)
        matched = self._instant_router.route(text, plat)
        form_req = None if matched else parse_form_utterance(text)
        if matched is None and form_req is None:
            return None
        if self._runner is None:
            from desktop.backends import default_backend
            self._runner = DesktopRunner(backend=default_backend(), planner=None)
        if form_req is not None:
            res = self._runner.fill_form(form_req.values, mode=mode, use_profile=form_req.use_profile)
            return res.summary or "表单已填好。"
        res = self._runner.run(text, mode=mode)
        return res.summary or "好的，已经帮你弄好了。"

    def _try_volume(self, text: str) -> Optional[str]:
        if self.control_fn is None:
            return None
        from server import parse_voice_volume_cmd
        cmd = parse_voice_volume_cmd(text)
        if not cmd:
            return None
        kind, val = cmd
        if kind == "set":
            r = self.control_fn("volume", val)
        elif kind == "delta":
            r = self.control_fn("volume_up" if val > 0 else "volume_down", abs(val))
        else:
            r = self.control_fn("volume_mute", None)
        pct = r.get("volume_pct")
        if pct is None and "volume" in r:
            pct = round(float(r["volume"]) * 100)
        if pct == 0:
            return "好的，我的声音已静音。"
        return f"好的，我的音量已调到百分之{pct}。" if pct is not None else "好的，我的音量已调好。"

    def try_instant(self, text: str) -> Optional[str]:
        """0-LLM 秒级拦截：独立音量调节 / 礼貌寒暄 / 打开切换软件 / 语音打字 / 表单填写。"""
        vol_reply = self._try_volume(text)
        if vol_reply:
            return vol_reply
        reply = _fast_courtesy(text)
        if reply:
            return reply
        return self._run_desktop_instant(text)

    def stream_deltas(self, user_text: str) -> Iterator[str]:
        """持久连接流式请求 LLM，仅产出可见正文增量（自动忽略 reasoning_content）。"""
        c = self.config
        if not (c.base_url and c.api_key):
            raise RuntimeError("未配置模型 API（请设置 AV_CHAT_API_KEY/BASE_URL 或在 opencode.json 配置提供商）")
        body = json.dumps(self.build_payload(user_text), ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {c.api_key}",
            "Connection": "keep-alive",
        }
        if KeepAliveTransport.proxied(c.endpoint):
            req = urllib.request.Request(c.endpoint, data=body, headers=headers)
            stream = urllib.request.urlopen(req, timeout=c.timeout)
            pooled = False
        else:
            stream = self.transport.post(c.endpoint, body, headers, timeout=c.timeout)
            pooled = True
        finished = False
        try:
            for data in iter_sse(stream):
                if data == "[DONE]":
                    finished = True
                    break
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                choices = ev.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content") or ""
                if piece:
                    yield piece
        finally:
            if pooled:
                stream.finish(drain=finished)
            else:
                stream.close()

    def _remember(self, user_text: str, reply_text: str) -> None:
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": reply_text})
        cap = max(2, self.config.max_turns * 2)
        if len(self.history) > cap:
            self.history = self.history[-cap:]

    def handle_turn(
        self,
        user_text: str,
        say_fn: Callable[[str, bool, bool], dict],
        record_fn: Optional[Callable[[str], None]] = None,
        is_interrupted: Optional[Callable[[], bool]] = None,
    ) -> dict:
        """处理一轮用户输入：优先走 0-LLM 秒通道，否则边流式生成边分句送播。"""
        t0 = self.clock()
        instant = self.try_instant(user_text)
        if instant is not None:
            dt_ms = round((self.clock() - t0) * 1000.0, 1)
            say_fn(instant, False, True)
            self._remember(user_text, instant)
            return {
                "reply": instant,
                "instant": True,
                "first_token_ms": dt_ms,
                "first_clause_ms": dt_ms,
                "total_ms": dt_ms,
                "clauses": [instant],
            }

        splitter = ClauseStreamSplitter()
        clauses: List[str] = []
        full: List[str] = []
        first_tok_ms: Optional[float] = None
        first_clause_ms: Optional[float] = None
        aborted = False
        for delta in self.stream_deltas(user_text):
            if first_tok_ms is None:
                first_tok_ms = round((self.clock() - t0) * 1000.0, 1)
            full.append(delta)
            for clause in splitter.feed(delta):
                if is_interrupted and is_interrupted():
                    aborted = True
                    break
                if first_clause_ms is None:
                    first_clause_ms = round((self.clock() - t0) * 1000.0, 1)
                clauses.append(clause)
                say_fn(clause, False, False)
            if aborted:
                break
        if not aborted:
            tail = splitter.flush()
            if tail:
                if first_clause_ms is None:
                    first_clause_ms = round((self.clock() - t0) * 1000.0, 1)
                clauses.append(tail)
                say_fn(tail, False, False)
        reply = "".join(full).strip() or " ".join(clauses).strip()
        if reply:
            self._remember(user_text, reply)
            if record_fn is not None:
                record_fn(reply)
        total_ms = round((self.clock() - t0) * 1000.0, 1)
        return {
            "reply": reply,
            "instant": False,
            "aborted": aborted,
            "first_token_ms": first_tok_ms or total_ms,
            "first_clause_ms": first_clause_ms or total_ms,
            "total_ms": total_ms,
            "clauses": clauses,
        }


def run_loop(cfg: FastChatConfig, av_url: str = "http://127.0.0.1:8765", timeout: float = 100.0) -> None:
    import av
    av.ensure_server()
    client = LocalAVClient(av_url)
    brain = FastVoiceBrain(
        cfg,
        control_fn=lambda action, value: client.call("/control", {"action": action, "value": value}, timeout=5.0),
    )
    agent = cfg.agent_name or "AgentVoice"

    def say_fn(text: str, wait: bool, record: bool) -> dict:
        return client.call("/say", {"agent": agent, "text": text, "wait": wait, "record": record},
                           timeout=600.0 if wait else 10.0)

    def record_fn(full_text: str) -> None:
        client.call("/history", {"agent": agent, "role": "agent", "text": full_text}, timeout=5.0)

    try:
        print(f"极速语音直连就绪（模型：{cfg.model}，慢思考：{cfg.thinking}，桌面秒通道：{'开' if cfg.desktop_enabled else '关'}）",
              flush=True)
        say_fn("我在，极速模式已就绪，你说。", False, True)
        while True:
            r = client.call("/listen", {"agent": agent, "timeout": timeout}, timeout=timeout + 30.0)
            text = (r.get("text") or "").strip()
            if not text:
                continue
            print(f"你：{text}", flush=True)
            if EXIT_RE.match(re.sub(r"[。.!！?？\s]+$", "", text)):
                say_fn("好的，回头聊。", True, True)
                break
            try:
                res = brain.handle_turn(text, say_fn=say_fn, record_fn=record_fn)
                tag = "秒通道" if res["instant"] else f"首句 {res['first_clause_ms']:.0f}ms / 总 {res['total_ms']:.0f}ms"
                print(f"我（{tag}）：{res['reply']}", flush=True)
            except Exception as e:
                print(f"回复失败：{e!r}", flush=True)
                say_fn("刚才网络卡了一下，你再说一遍。", False, True)
    except KeyboardInterrupt:
        pass
    finally:
        brain.close()
        client.close()


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="AgentVoice 极速无思考流式语音直连")
    ap.add_argument("--model", default=None)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--thinking", default=None, choices=["off", "on"])
    ap.add_argument("--mode", default="drive", choices=["drive", "dry-run", "guide"])
    ap.add_argument("--no-desktop", action="store_true")
    ap.add_argument("--agent", default="AgentVoice")
    ap.add_argument("--url", default=os.environ.get("AV_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--timeout", type=float, default=100.0)
    ap.add_argument("--once", default="", help="单轮文本测试并打印首字/首句耗时（不播报）")
    a = ap.parse_args(argv)
    cfg = discover_config(
        model=a.model,
        base_url=a.base_url,
        api_key=a.api_key,
        thinking=a.thinking,
        desktop_enabled=not a.no_desktop,
        desktop_mode=a.mode,
        agent_name=a.agent,
    )
    if a.once:
        brain = FastVoiceBrain(cfg)
        try:
            res = brain.handle_turn(a.once, say_fn=lambda *_: {"queued": True})
            print(json.dumps(res, ensure_ascii=False))
        finally:
            brain.close()
        return
    run_loop(cfg, av_url=a.url, timeout=a.timeout)


if __name__ == "__main__":
    main()
