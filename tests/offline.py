"""考试用的“连不上的模型”：一问就断，跟拔了网线一个结果。不去连一个没人听的端口：Windows 上光被拒绝就要等两秒。"""
from __future__ import annotations

from desktop.deepseek import KeepAliveTransport


class NoModel(KeepAliveTransport):
    def post(self, *a, **k):
        raise ConnectionRefusedError("考试不联网")

    def warm(self, *a, **k):
        return False
