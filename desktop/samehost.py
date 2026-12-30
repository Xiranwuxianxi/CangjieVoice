"""带着密钥的请求只去存着的那一家：换了主机、端口，或者从 https 退回 http，都不算同一家。走标准库（开着代理时）的请求，也能随时掐断（Call）。"""
from __future__ import annotations

import functools
import http.client
import os
import queue
import re
import socket
import threading
import urllib.request
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlsplit


def same_place(old: str, new: str) -> bool:
    """两个地址是不是同一家：协议、主机、端口都一样，路径不管；只有 http 升成 https 也算。"""
    try:
        a, b = urlsplit(str(old or "").strip()), urlsplit(str(new or "").strip())
        ports = [p.port or {"http": 80, "https": 443}.get(p.scheme, 0) for p in (a, b)]
    except ValueError:
        return False
    if not a.hostname or a.hostname != b.hostname or "\\" in a.netloc + b.netloc:      # “https://坏人\@好人”：各处拆法不一样
        return False
    return (a.scheme, ports[0]) == (b.scheme, ports[1]) or (a.scheme, b.scheme, ports) == ("http", "https", [80, 443])


class _StayHere(urllib.request.HTTPRedirectHandler):
    """对方叫它转去别家就不去：标准库会把请求头里的密钥一起带过去。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if same_place(req.full_url, newurl) else None


def _told(cls: type, req: urllib.request.Request) -> Callable:
    """建连接时告诉这次请求用的是哪一条，要掐断时才找得到它。"""
    call = getattr(req, "call", None)

    def make(*a, **k):
        conn = cls(*a, **k)
        if call is not None:
            call.on(conn)
        return conn
    return make


class _Http(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_told(http.client.HTTPConnection, req), req)


class _Https(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_told(http.client.HTTPSConnection, req), req, context=self._context)


@functools.lru_cache(maxsize=4)
def _opener(proxies: tuple) -> urllib.request.OpenerDirector:
    """备好一个一直用：每回新做的话，都要把系统证书重读一遍。代理换了就另做。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler(dict(proxies)), _StayHere, _Http, _Https)


def open_url(req: urllib.request.Request, timeout: float) -> Any:
    """urllib.request.urlopen，只是不跟着转去别家。"""
    return _opener(tuple(sorted(urllib.request.getproxies().items()))).open(req, timeout=timeout)


# ---------------------------------------------------------------- 随时能掐断

def cut(sock) -> None:
    """把别的线程正等着的连接当场断开。"""
    try:
        if os.name == "nt":      # 只 shutdown 在 Windows 上叫不醒正在等的那一头，得真把它关掉
            socket.close(sock.detach())
        else:      # 别的系统上 shutdown 就能叫醒，由等着的那一头自己关。这边抢着关，它偶尔来不及醒，会一直干等（实测 40 次里有 5 次）
            sock.shutdown(socket.SHUT_RDWR)
    except (OSError, AttributeError, TypeError):
        pass


# 流里的这一行有没有真说出话来：排队的“: keep-alive”、光在想的 reasoning 都不算
_SPOKE = re.compile(rb'"(?:content|arguments|partial_json)"\s*:\s*"[^"]|^(?!.*reasoning).*"(?:text|delta)"\s*:\s*"[^"]')


class Reply:
    """一个正在收的回应：按行读，开口了没有（spoke）、是不是我们自己掐断的（dropped）都记着。掐断的一律抛 ConnectionAbortedError。"""
    stop: Any = None      # 归谁叫停
    over: Callable[[Any], None] = staticmethod(lambda _: None)      # 收完了告诉谁

    def __init__(self, resp, conn=None):
        self._resp, self.spoke, self.dropped = resp, False, False
        self.sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None) or getattr(conn, "sock", None)      # 说好用完就关的连接，conn 上已经没有它了

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._resp, name)

    def __iter__(self) -> Iterator[bytes]:
        try:
            for line in self._resp:
                if not self.spoke and _SPOKE.search(line):
                    self.spoke = True
                yield line
        except Exception:  # noqa: BLE001 —— 正读着被掐断，各系统抛的不一样（Windows 是“这不是套接字”），下面统一说成“不等了”
            if not self.dropped:
                raise
        if self.dropped:
            raise ConnectionAbortedError("不等了")

    def read(self, *a) -> bytes:
        try:
            got = self._resp.read(*a)
        except Exception:  # noqa: BLE001
            if not self.dropped:
                raise
        if self.dropped:
            raise ConnectionAbortedError("不等了")
        return got

    def drop(self) -> None:
        self.dropped = True
        cut(self.sock)

    def close(self) -> None:
        self.over(self)
        self._resp.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Call:
    """走标准库问一次。在另一条线里问，这边只等结果：连代理、等代理接通、握手、等回话，哪一步都能马上不等。"""

    def __init__(self, stop: Any = None):
        self.stop, self.dropped = stop, False
        self._conn: Optional[http.client.HTTPConnection] = None
        self._reply: Optional[Reply] = None
        self._out: "queue.Queue" = queue.Queue()
        self._lock = threading.Lock()

    def on(self, conn) -> None:
        """这次用的是这条连接。刚连上就发现不等了的，一个字也不发出去。"""
        self._conn, connect = conn, conn.connect

        def go():
            connect()
            if self.dropped:
                raise ConnectionAbortedError("不等了")
        conn.connect = go

    def open(self, opener: Callable, request: urllib.request.Request, timeout: float) -> Reply:
        request.call = self

        def work():
            try:
                ok, got = True, opener(request, timeout=timeout)
            except BaseException as e:  # noqa: BLE001 —— 交给等着的那一头去抛
                ok, got = False, e
            with self._lock:
                late = self.dropped
                if not late:
                    self._out.put((ok, got))
            if late and ok:
                got.close()

        threading.Thread(target=work, name="ask-out", daemon=True).start()
        ok, got = self._out.get()
        if not ok:
            raise got
        r = self._reply = Reply(got)
        r.stop = self.stop
        if self.dropped:      # 回话和叫停撞在一起
            r.close()
            raise ConnectionAbortedError("不等了")
        return r

    def drop(self) -> None:
        with self._lock:
            self.dropped = True
            self._out.put((False, ConnectionAbortedError("不等了")))
        if self._reply is not None:
            self._reply.drop()
        cut(getattr(self._conn, "sock", None))
