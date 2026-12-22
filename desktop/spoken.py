"""把口头说的数和时间长度变成数字：“二十三”“一百零五”“半”“一个半小时”“两分三十秒”“3分20”。"""
from __future__ import annotations

import re
from typing import Optional

_D = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_U = {"十": 10, "百": 100, "千": 1000}
NUM = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千]+|半)"
_UNITS = (("个小时", 3600), ("小时", 3600), ("个钟头", 3600), ("钟头", 3600), ("个钟", 3600), ("分钟", 60), ("分", 60), ("秒钟", 1), ("秒", 1))
_UNIT = "|".join(u for u, _ in _UNITS)
SPAN = rf"(?:{NUM}(?:个半(?:小时|钟头|钟)|(?:{_UNIT})半?)(?:零|又|过)?)+(?:{NUM})?"


def number(text: str) -> Optional[float]:
    s = str(text or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    if s == "半":
        return 0.5
    if not s or any(c not in _D and c not in _U for c in s):
        return None
    if not any(c in _U for c in s):
        return float("".join(str(_D[c]) for c in s))      # “三五”“二零二六”
    total, cur = 0, None
    last = 1
    for c in s:
        if c in _U:
            total += (1 if cur is None else cur) * _U[c]
            cur, last = None, _U[c]
        else:
            cur = _D[c]
            if c in "零〇":
                last = 10
    if cur:
        total += cur * (last // 10 if last >= 100 else 1)      # “一百五” = 150，“一百零五” = 105
    return float(total)


def seconds(text: str) -> Optional[float]:
    """“一个半小时”→ 5400，“两分三十”→ 150；不是时间长度返回 None。"""
    s = re.sub(r"\s+", "", str(text or ""))
    if not re.fullmatch(SPAN, s):
        return None
    total, step, at = 0.0, 0, 0
    for m in re.finditer(rf"({NUM})(个半(?:小时|钟头|钟)|(?:{_UNIT})半?)", s):
        n, u = number(m.group(1)), m.group(2)
        if n is None:
            return None
        half = u.endswith("半") or u.startswith("个半")
        step = 3600 if u.startswith("个半") else next(v for k, v in _UNITS if u.startswith(k))
        total += (n + (0.5 if half else 0)) * step
        at = m.end()
    tail = re.sub(r"^[零又过]", "", s[at:])
    if tail:
        n = number(tail)
        if n is None or step < 60:
            return None
        total += n * step / 60
    return total
