"""带着密钥的请求只去存着的那一家：换了主机、端口，或者从 https 退回 http，都不算同一家。"""
from __future__ import annotations

import functools
import urllib.request
from typing import Any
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


@functools.lru_cache(maxsize=4)
def _opener(proxies: tuple) -> urllib.request.OpenerDirector:
    """备好一个一直用：每回新做的话，都要把系统证书重读一遍。代理换了就另做。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler(dict(proxies)), _StayHere)


def open_url(req: urllib.request.Request, timeout: float) -> Any:
    """urllib.request.urlopen，只是不跟着转去别家。"""
    return _opener(tuple(sorted(urllib.request.getproxies().items()))).open(req, timeout=timeout)
