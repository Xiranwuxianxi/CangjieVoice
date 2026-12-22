"""独立后台浏览器引擎（纯标准库 CDP / RFC 6455 WebSocket，Windows / macOS / Linux 通用）。

核心价值——真正的「键鼠独立、互不干扰的后台助理」：
1. 在独立持久化用户目录（~/.agentvoice/bg-browser-profile）启动无头/后台 Chromium（Edge / Chrome / Tabbit / Brave），
   不和用户正在看视频/查资料的主浏览器抢窗口、抢标签页，更绝不触碰用户的物理鼠标、物理键盘与系统剪贴板；
2. 全部网页操作通过 Chrome DevTools Protocol (CDP) 直达 DOM：
   - 精准按控件文本 / placeholder / aria-label / CSS 选择器点击与输入（兼容 React / Vue / contenteditable 富文本）；
   - 上传本地图片/视频直接调用 CDP `DOM.setFileInputFiles`（支持 `folder="open"` 自动读取 Arke / Explorer 正在打开的文件夹），
     彻底跳过系统「打开文件」弹窗，100% 精准且全程零弹窗、零抢键鼠；
3. 首次需要扫码登录（如小红书创作者平台）时，可按用户要求临时 `visible=True` 展示一次窗口，登录态永久保存在独立 profile 里，
   之后每次任务全程在后台静默完成；
4. 内置高危确认保护：命中“发布 / 删除 / 支付 / 付款 / 下单 / 转账”等高危按钮时默认拦截，要求先语音请用户确认。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from . import apps, explorer, sites, upload

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SENSITIVE_CLICK_RE = re.compile(
    r"发布|立即发布|确认发布|发布笔记|删除|永久删除|清空|注销|支付|付款|立即支付|去付款|提交订单|确认下单|转账|"
    r"\bpublish\b|\bdelete\b|\bpay\s*now\b|\bcheckout\b|\bplace\s*order\b",
    re.I,
)


class WebBGError(RuntimeError):
    """后台浏览器连接或执行错误（消息可直接展示给调用方）。"""


# ---------------------------------------------------------------- 浏览器发现

def default_profile_dir(home: Optional[Path] = None) -> Path:
    override = os.environ.get("AV_BG_BROWSER_PROFILE", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return (home or Path.home()) / ".agentvoice" / "bg-browser-profile"


def find_browser(platform_name: Optional[str] = None, env: Optional[Dict[str, str]] = None,
                 which: Callable[[str], Optional[str]] = shutil.which,
                 exists: Callable[[str], bool] = os.path.isfile) -> Optional[str]:
    """跨平台查找本机支持 CDP 的 Chromium 内核浏览器可执行文件。"""
    env = os.environ if env is None else env
    custom = (env.get("AV_BROWSER_BIN") or "").strip().strip("\"'")
    if custom and exists(custom):
        return custom
    plat = (platform_name or sys.platform).lower()
    candidates: List[str] = []
    if plat.startswith("win"):
        pf = env.get("ProgramFiles", r"C:\Program Files")
        pf86 = env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = env.get("LOCALAPPDATA", "")
        candidates = [
            os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(local, "Google", "Chrome", "Application", "chrome.exe") if local else "",
            os.path.join(pf, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            r"D:\soft\Tabbit Browser\Application\Tabbit Browser.exe",
        ]
        names = ("chrome", "msedge", "brave", "chromium")
    elif plat == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
        names = ("google-chrome", "chromium")
    else:
        names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "microsoft-edge", "brave-browser")
    for p in candidates:
        if p and exists(p):
            return p
    for n in names:
        hit = which(n)
        if hit:
            return hit
    return None


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def is_sensitive_web_action(text: str) -> bool:
    return bool(_SENSITIVE_CLICK_RE.search(str(text or "")))


def resolve_web_url(raw: str) -> str:
    """支持常见中文站点别名（如“小红书发布页”）与省略协议的域名。"""
    s = str(raw or "").strip().strip("\"'“”「」")
    if not s:
        raise WebBGError("url 不能为空")
    k = apps.norm_key(s)
    if k in apps.SITE_ALIASES:
        return apps.SITE_ALIASES[k]
    site = sites.find(sites.split(s)[0])
    if site is not None:
        return site.home
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
        return s
    if "." in s and " " not in s:
        return "https://" + s
    raise WebBGError(f"无法识别网址：{raw!r}（请提供完整 URL 或常用站点名如“小红书发布页”）")


# ---------------------------------------------------------------- 极简纯标准库 RFC 6455 WebSocket（CDP 专用）

def build_ws_frame(payload: bytes, opcode: int = 0x1, mask_key: Optional[bytes] = None) -> bytes:
    """构造客户端掩码帧（RFC 6455 §5.2，客户端发往服务端必须带 4 字节掩码）。"""
    mask = mask_key if mask_key is not None else os.urandom(4)
    n = len(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


class CDPWebSocket:
    """面向本机 127.0.0.1 CDP 的最小同步 WebSocket 客户端（纯标准库，线程安全）。"""

    def __init__(self, ws_url: str, timeout: float = 15.0):
        self.ws_url = ws_url
        self.timeout = float(timeout)
        self._sock: Optional[socket.socket] = None
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._seq = 0
        self._connect()

    def _connect(self) -> None:
        u = urllib.parse.urlsplit(self.ws_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or 80
        path = u.path + (f"?{u.query}" if u.query else "")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected = base64.b64encode(hashlib.sha1((key + _WS_MAGIC).encode("ascii")).digest()).decode("ascii")
        sock = socket.create_connection((host, port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        raw = bytearray()
        while b"\r\n\r\n" not in raw:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise WebBGError("CDP WebSocket 握手提前断开")
            raw.extend(chunk)
        head_end = raw.index(b"\r\n\r\n")
        head = raw[:head_end].decode("iso-8859-1", "replace")
        self._buf = bytearray(raw[head_end + 4:])
        if " 101 " not in head.splitlines()[0]:
            sock.close()
            raise WebBGError(f"CDP WebSocket 握手被拒：{head.splitlines()[0]}")
        if expected not in head:
            sock.close()
            raise WebBGError("CDP WebSocket Accept 校验失败")
        self._sock = sock

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            if self._sock is None:
                raise WebBGError("CDP WebSocket 已关闭")
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise WebBGError("CDP WebSocket 连接已断开")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _recv_message(self) -> str:
        chunks: List[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            data = self._read_exact(length)
            if mask is not None:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:  # Close
                raise WebBGError("CDP 目标页面已关闭")
            if opcode == 0x9:  # Ping -> Pong
                if self._sock is not None:
                    self._sock.sendall(build_ws_frame(data, opcode=0xA))
                continue
            if opcode == 0xA:  # Pong
                continue
            chunks.append(data)
            if fin:
                return b"".join(chunks).decode("utf-8", "replace")

    def call(self, method: str, params: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        with self._lock:
            if self._sock is None:
                raise WebBGError("CDP WebSocket 未连接")
            self._sock.settimeout(float(timeout or self.timeout))
            self._seq += 1
            cid = self._seq
            msg = json.dumps({"id": cid, "method": method, "params": params or {}}, ensure_ascii=False).encode("utf-8")
            self._sock.sendall(build_ws_frame(msg, opcode=0x1))
            deadline = time.monotonic() + float(timeout or self.timeout)
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise WebBGError(f"CDP 调用 {method} 超时")
                self._sock.settimeout(rem)
                raw = self._recv_message()
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                if ev.get("id") != cid:
                    continue
                if "error" in ev:
                    raise WebBGError(f"CDP {method} 失败：{ev['error']}")
                return ev.get("result") or {}

    def close(self) -> None:
        with self._lock:
            s, self._sock = self._sock, None
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


# ---------------------------------------------------------------- DOM 探针与交互脚本

_INSPECT_DOM_JS = r"""
(() => {
  const MAX = __MAX__;
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const vis = (el) => {
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && r.bottom >= 0 && r.right >= 0 && r.top <= window.innerHeight && r.left <= window.innerWidth;
  };
  const cssPath = (el) => {
    if (el.id && /^[A-Za-z_][\w-]*$/.test(el.id)) return '#' + el.id;
    const parts = [];
    let cur = el;
    for (let depth = 0; cur && cur.nodeType === 1 && depth < 5; depth++) {
      let sel = cur.tagName.toLowerCase();
      if (cur.id && /^[A-Za-z_][\w-]*$/.test(cur.id)) { parts.unshift('#' + cur.id); break; }
      const parent = cur.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
        if (sibs.length > 1) sel += `:nth-of-type(${sibs.indexOf(cur) + 1})`;
      }
      parts.unshift(sel);
      cur = parent;
    }
    return parts.join(' > ');
  };
  const nodes = document.querySelectorAll(
    'button, a[href], input, textarea, select, [contenteditable="true"], [contenteditable=""], ' +
    '[role="button"], [role="link"], [role="tab"], [role="textbox"], [role="menuitem"], [role="checkbox"], [role="radio"]'
  );
  const elements = [];
  const fileInputs = [];
  for (const el of nodes) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'file') {
      fileInputs.push({
        selector: cssPath(el),
        accept: el.getAttribute('accept') || '',
        multiple: !!el.multiple,
        name: norm(el.getAttribute('name') || el.getAttribute('aria-label') || ''),
      });
      continue;
    }
    if (tag === 'input' && type === 'password') continue; // 敏感密码框不暴露给模型
    if (!vis(el)) continue;
    const r = el.getBoundingClientRect();
    const role = (el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'textarea' || el.isContentEditable ? 'textbox' : tag)).toLowerCase();
    const label = norm(
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      (tag === 'input' ? el.value : el.innerText || el.textContent) || ''
    ).slice(0, 80);
    if (!label && role !== 'input' && role !== 'textbox' && !el.isContentEditable) continue;
    elements.push({
      idx: elements.length + 1,
      tag,
      role,
      name: label,
      placeholder: norm(el.getAttribute('placeholder') || '').slice(0, 60),
      selector: cssPath(el),
      editable: tag === 'textarea' || el.isContentEditable || (tag === 'input' && !['button','submit','checkbox','radio','hidden','file'].includes(type)),
      rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
    });
    if (elements.length >= MAX) break;
  }
  const textPreview = norm(document.body ? document.body.innerText : '').slice(0, 800);
  return {
    url: location.href,
    title: document.title || '',
    readyState: document.readyState,
    elements,
    file_inputs: fileInputs,
    text_preview: textPreview,
  };
})()
"""


def _match_dom_element(query: str, elements: Sequence[dict], prefer_editable: bool = False) -> Optional[dict]:
    """按 #idx、CSS 选择器或中英文名称/placeholder 模糊匹配最佳 DOM 元素（纯函数，可离线单测）。"""
    q = str(query or "").strip()
    if not q or not elements:
        return None
    m = re.fullmatch(r"#?(\d+)", q)
    if m:
        idx = int(m.group(1))
        for e in elements:
            if int(e.get("idx") or 0) == idx:
                return e
        return None
    ql = q.lower()
    qn = re.sub(r"[\W_]+", "", ql)
    scored: List[Tuple[float, int, dict]] = []
    for e in elements:
        sel = str(e.get("selector") or "")
        if sel == q:
            return e
        name = str(e.get("name") or "")
        ph = str(e.get("placeholder") or "")
        nl, pl = name.lower(), ph.lower()
        nn, pn = re.sub(r"[\W_]+", "", nl), re.sub(r"[\W_]+", "", pl)
        score = 0.0
        if ql == nl or ql == pl:
            score = 1.0
        elif qn and (qn == nn or qn == pn):
            score = 0.96
        elif qn and (qn in nn or qn in pn):
            score = 0.82
        elif len(nn) >= 2 and nn in qn:
            score = 0.72
        elif len(pn) >= 2 and pn in qn:
            score = 0.70
        if prefer_editable and e.get("editable"):
            score = min(1.0, score + 0.15) if score > 0 else 0.0
        if score > 0:
            scored.append((score, -int(e.get("idx") or 0), e))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return scored[0][2]


def choose_file_input_index(file_inputs: Sequence[dict], files: Sequence[Path]) -> int:
    """多个 <input type="file"> 时按扩展名匹配 accept 属性（例如小红书同时有视频和图文上传框）。"""
    if len(file_inputs) <= 1:
        return 0
    exts = {p.suffix.lower() for p in files}
    want_img = bool(exts & explorer.IMAGE_EXTS)
    want_vid = bool(exts & explorer.VIDEO_EXTS)
    best_idx, best_score = 0, -1
    for i, inp in enumerate(file_inputs):
        acc = str(inp.get("accept") or "").lower()
        sc = 0
        if want_img and ("image" in acc or any(ext in acc for ext in (".png", ".jpg", ".jpeg", ".webp"))):
            sc += 2
        if want_vid and ("video" in acc or any(ext in acc for ext in (".mp4", ".mov"))):
            sc += 2
        if len(files) > 1 and inp.get("multiple"):
            sc += 1
        if sc > best_score:
            best_score, best_idx = sc, i
    return best_idx


# ---------------------------------------------------------------- 后台浏览器管理器

class BackgroundBrowser:
    """独立后台浏览器会话（默认 headless=True：零弹窗、零抢鼠标、零抢键盘）。"""

    def __init__(self, browser_bin: Optional[str] = None, profile_dir: Optional[Path] = None,
                 headless: bool = True):
        self.browser_bin = browser_bin
        self.profile_dir = Path(profile_dir) if profile_dir else default_profile_dir()
        self.headless = bool(headless)
        self._proc: Optional[subprocess.Popen] = None
        self._port: Optional[int] = None
        self._ws: Optional[CDPWebSocket] = None
        self._target_id: str = ""
        self._lock = threading.Lock()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._port is not None

    def _http_json(self, path: str, timeout: float = 3.0) -> Any:
        url = f"http://127.0.0.1:{self._port}{path}"
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def _ensure_started(self, visible: Optional[bool] = None) -> None:
        want_headless = self.headless if visible is None else (not bool(visible))
        if self.is_running() and want_headless == self.headless:
            if self._ws is None:
                self._attach_first_page()
            return
        cur_url = ""
        if self.is_running() and want_headless != self.headless:
            try:
                st = self._eval_json("location.href")
                if isinstance(st, str) and st.startswith(("http://", "https://")):
                    cur_url = st
            except Exception:
                pass
            self.close()
        self.headless = want_headless
        exe = self.browser_bin or find_browser()
        if not exe:
            raise WebBGError("未找到本机 Chrome / Edge / Tabbit 浏览器（可设环境变量 AV_BROWSER_BIN 指定路径）")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        port = pick_free_port()
        args = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--window-size=1440,960",
        ]
        if self.headless:
            args += ["--headless=new", "--disable-gpu"]
        args.append(cur_url or "about:blank")
        kw: Dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
        if sys.platform == "win32" and self.headless:
            kw["creationflags"] = _HIDDEN
        self._proc = subprocess.Popen(args, **kw)
        self._port = port
        deadline = time.monotonic() + 12.0
        last_err: Optional[Exception] = None
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise WebBGError(f"后台浏览器启动后提前退出（code={self._proc.returncode}）")
            try:
                self._http_json("/json/version", timeout=1.0)
                self._attach_first_page()
                return
            except Exception as e:
                last_err = e
                time.sleep(0.15)
        self.close()
        raise WebBGError(f"连接后台浏览器 CDP 超时：{last_err}")

    def _attach_first_page(self) -> None:
        targets = self._http_json("/json/list", timeout=3.0)
        pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        if not pages:
            created = self._http_json("/json/new?about:blank", timeout=3.0)
            pages = [created] if created.get("webSocketDebuggerUrl") else []
        if not pages:
            raise WebBGError("后台浏览器没有可用的调试标签页")
        page = pages[0]
        if self._ws is not None:
            self._ws.close()
        self._ws = CDPWebSocket(page["webSocketDebuggerUrl"])
        self._target_id = str(page.get("id") or "")
        self._ws.call("Page.enable")
        self._ws.call("DOM.enable")
        self._ws.call("Runtime.enable")

    def _eval_json(self, expression: str, timeout: float = 12.0) -> Any:
        assert self._ws is not None
        res = self._ws.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=timeout)
        if "exceptionDetails" in res:
            raise WebBGError(f"页面脚本异常：{res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    def open(self, url: str, visible: Optional[bool] = None, wait_s: float = 2.5) -> dict:
        with self._lock:
            target = resolve_web_url(url)
            self._ensure_started(visible=visible)
            assert self._ws is not None
            self._ws.call("Page.navigate", {"url": target}, timeout=20.0)
            deadline = time.monotonic() + max(0.3, min(10.0, float(wait_s)))
            while time.monotonic() < deadline:
                ready = self._eval_json("document.readyState")
                if ready in ("interactive", "complete"):
                    time.sleep(0.35)
                    break
                time.sleep(0.15)
            st = self._inspect_state(limit=30)
            st["ok"] = True
            st["headless"] = self.headless
            st["profile"] = str(self.profile_dir)
            return st

    def _inspect_state(self, limit: int = 40) -> dict:
        js = _INSPECT_DOM_JS.replace("__MAX__", str(max(1, min(120, int(limit)))))
        data = self._eval_json(js) or {}
        data["headless"] = self.headless
        data["running"] = self.is_running()
        return data

    def state(self, limit: int = 40) -> dict:
        with self._lock:
            self._ensure_started()
            st = self._inspect_state(limit=limit)
            st["ok"] = True
            return st

    def click(self, query: str, allow_sensitive: bool = False) -> dict:
        with self._lock:
            self._ensure_started()
            st = self._inspect_state(limit=80)
            el = _match_dom_element(query, st.get("elements") or [], prefer_editable=False)
            if el is None:
                return {
                    "ok": False,
                    "error": f"后台网页里未找到匹配元素：{query!r}",
                    "url": st.get("url", ""),
                    "candidates": (st.get("elements") or [])[:12],
                }
            label = f"{el.get('name', '')} {el.get('placeholder', '')}".strip()
            if not allow_sensitive and (is_sensitive_web_action(query) or is_sensitive_web_action(label)):
                return {
                    "ok": False,
                    "blocked": True,
                    "error": f"安全闸门拦截高危网页操作“{label or query}”：请先语音请用户确认，或由用户自行点击",
                    "matched": el,
                }
            sel_js = json.dumps(el["selector"], ensure_ascii=False)
            rect = self._eval_json(f"""
                (() => {{
                  const e = document.querySelector({sel_js});
                  if (!e) return null;
                  e.scrollIntoView({{block:'center', inline:'center'}});
                  const r = e.getBoundingClientRect();
                  return [r.left + r.width / 2, r.top + r.height / 2];
                }})()
            """)
            if not rect:
                return {"ok": False, "error": f"元素已消失：{el['selector']}"}
            x, y = float(rect[0]), float(rect[1])
            assert self._ws is not None
            self._ws.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            self._ws.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
            self._ws.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
            time.sleep(0.25)
            after = self._inspect_state(limit=25)
            return {
                "ok": True,
                "matched": el,
                "url": after.get("url", ""),
                "title": after.get("title", ""),
                "headless": self.headless,
                "non_intrusive": True,
            }

    def type_text(self, query: str, text: str, replace: bool = True, enter: bool = False) -> dict:
        with self._lock:
            self._ensure_started()
            st = self._inspect_state(limit=80)
            el = _match_dom_element(query, st.get("elements") or [], prefer_editable=True)
            if el is None:
                return {
                    "ok": False,
                    "error": f"后台网页里未找到输入框：{query!r}",
                    "url": st.get("url", ""),
                    "candidates": [e for e in (st.get("elements") or []) if e.get("editable")][:10]
                    or (st.get("elements") or [])[:10],
                }
            sel_js = json.dumps(el["selector"], ensure_ascii=False)
            rect = self._eval_json(f"""
                (() => {{
                  const e = document.querySelector({sel_js});
                  if (!e) return null;
                  if (e.tagName === 'INPUT' && (e.type || '').toLowerCase() === 'password') return 'PASSWORD';
                  e.scrollIntoView({{block:'center', inline:'center'}});
                  e.focus();
                  if ({'true' if replace else 'false'}) {{
                    if ('value' in e && !e.isContentEditable) {{
                      const proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                      if (desc && desc.set) desc.set.call(e, ''); else e.value = '';
                      e.dispatchEvent(new Event('input', {{bubbles: true}}));
                    }} else if (e.isContentEditable) {{
                      const r = document.createRange();
                      r.selectNodeContents(e);
                      const sel = window.getSelection();
                      sel.removeAllRanges(); sel.addRange(r);
                    }}
                  }}
                  const r = e.getBoundingClientRect();
                  return [r.left + r.width / 2, r.top + r.height / 2];
                }})()
            """)
            if rect == "PASSWORD":
                return {"ok": False, "blocked": True, "error": "安全闸门拒绝向密码框输入"}
            if not rect:
                return {"ok": False, "error": f"输入框已消失：{el['selector']}"}
            x, y = float(rect[0]), float(rect[1])
            assert self._ws is not None
            self._ws.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
            self._ws.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
            if replace:
                # 兼容 contenteditable 清空已选区
                self._ws.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "windowsVirtualKeyCode": 8})
                self._ws.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "windowsVirtualKeyCode": 8})
            self._ws.call("Input.insertText", {"text": str(text)})
            if enter:
                self._ws.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "windowsVirtualKeyCode": 13})
                self._ws.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "windowsVirtualKeyCode": 13})
            return {
                "ok": True,
                "matched": el,
                "chars": len(str(text)),
                "headless": self.headless,
                "non_intrusive": True,
            }

    def upload(self, paths: Union[str, Sequence[str], None] = None, folder: Optional[str] = None,
               kind: str = "media", limit: int = upload.DEFAULT_LIMIT,
               selector: Optional[str] = None) -> dict:
        """零弹窗后台文件直传：通过 CDP DOM.setFileInputFiles 直接把本地/Arke 文件夹素材塞进 <input type=file>。"""
        with self._lock:
            files, meta = upload.collect_files(paths=paths, folder=folder, kind=kind, limit=limit)
            self._ensure_started()
            st = self._inspect_state(limit=20)
            file_inputs = st.get("file_inputs") or []
            if not file_inputs and not selector:
                return {
                    "ok": False,
                    "error": "当前后台网页里未检测到 <input type='file'> 文件上传控件（请先打开上传页或点击“上传图文”标签）",
                    "url": st.get("url", ""),
                    "files_ready": [str(f) for f in files],
                }
            assert self._ws is not None
            doc = self._ws.call("DOM.getDocument", {"depth": -1, "pierce": True})
            root_id = int((doc.get("root") or {}).get("nodeId") or 0)
            if not root_id:
                raise WebBGError("无法获取后台网页 DOM 根节点")
            if selector:
                qres = self._ws.call("DOM.querySelector", {"nodeId": root_id, "selector": selector})
                node_id = int(qres.get("nodeId") or 0)
                chosen_sel = selector
            else:
                qres = self._ws.call("DOM.querySelectorAll", {"nodeId": root_id, "selector": 'input[type="file"]'})
                node_ids = [int(nid) for nid in (qres.get("nodeIds") or []) if nid]
                if not node_ids:
                    return {"ok": False, "error": "DOM.querySelectorAll 未找到 input[type=file] 节点"}
                idx = min(choose_file_input_index(file_inputs, files), len(node_ids) - 1)
                node_id = node_ids[idx]
                chosen_sel = file_inputs[idx]["selector"] if idx < len(file_inputs) else 'input[type="file"]'
            if not node_id:
                return {"ok": False, "error": f"未找到上传节点：{chosen_sel}"}
            file_strs = [str(f) for f in files]
            self._ws.call("DOM.setFileInputFiles", {"nodeId": node_id, "files": file_strs})
            time.sleep(0.4)
            return {
                "ok": True,
                "uploaded": file_strs,
                "count": len(file_strs),
                "selector": chosen_sel,
                "meta": meta,
                "headless": self.headless,
                "non_intrusive": True,
                "note": "已通过后台 CDP 直接注入文件，未弹出系统对话框、未触碰用户键鼠",
            }

    def scroll(self, direction: str = "down", amount: int = 500) -> dict:
        with self._lock:
            self._ensure_started()
            d = str(direction or "down").lower()
            amt = max(50, min(5000, int(amount or 500)))
            dx = amt if d == "right" else (-amt if d == "left" else 0)
            dy = amt if d == "down" else (-amt if d == "up" else 0)
            self._eval_json(f"window.scrollBy({dx}, {dy}); true")
            return {"ok": True, "direction": d, "amount": amt, "headless": self.headless, "non_intrusive": True}

    def status(self) -> dict:
        return {
            "running": self.is_running(),
            "headless": self.headless,
            "port": self._port,
            "profile": str(self.profile_dir),
            "browser_bin": self.browser_bin or find_browser() or "",
        }

    def close(self) -> dict:
        with self._lock:
            if self._ws is not None:
                self._ws.close()
                self._ws = None
            p, self._proc = self._proc, None
            self._port = None
            self._target_id = ""
            if p is not None:
                try:
                    p.terminate()
                    p.wait(timeout=3.0)
                except Exception:
                    try:
                        p.kill()
                    except OSError:
                        pass
            return {"ok": True, "closed": True}


_DEFAULT_BROWSER: Optional[BackgroundBrowser] = None


def get_background_browser() -> BackgroundBrowser:
    global _DEFAULT_BROWSER
    if _DEFAULT_BROWSER is None:
        _DEFAULT_BROWSER = BackgroundBrowser(headless=True)
    return _DEFAULT_BROWSER


__all__ = [
    "BackgroundBrowser", "CDPWebSocket", "WebBGError", "build_ws_frame", "choose_file_input_index",
    "default_profile_dir", "find_browser", "get_background_browser", "is_sensitive_web_action",
    "pick_free_port", "resolve_web_url",
]
