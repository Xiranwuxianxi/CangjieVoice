"""锁屏、睡眠、关机、重启：按键模拟不了锁屏，在开始菜单里打字关机又慢又容易错，直接用系统自带的命令。

锁屏和睡眠马上做；关机、重启、注销没保存的东西会丢，一定先问一句，答应了也留 20 秒反悔（“取消关机”）。
"""
from __future__ import annotations

import re
import subprocess
import sys
from typing import Optional

DELAY_S = 20
_LEAD = r"(?:(?:那|好|嗯|行|你|请|麻烦|给我|帮我|帮忙|让|我要|现在|马上|直接|就|可以|，|,|\s)*(?:把|将)?(?:我的|这台|这个|我)?(?:电脑|机器|系统|屏幕|主机)?\s*(?:给我|给)?)"
_TAIL = r"(?:一下|起来|掉|了|吧|啊|呀|电脑|屏幕?|\s)*"
_WHAT = (("cancel", r"(?:取消|不要?|别|先别|停止)(?:关机|重启|注销|关电脑|重启电脑)"), ("lock", r"锁(?:个|一?下)?屏|锁定?(?:电脑|屏幕?)?|锁上"), ("sleep", r"睡眠|休眠|进入睡眠|待机"),
         ("off", r"关(?:一下|个)?机|关电脑"), ("restart", r"重启|重新启动"), ("logout", r"注销"))
NAMES = {"off": "关机", "restart": "重启", "logout": "注销"}


def parse(text: str) -> str:
    """整句就是要锁屏 / 关机……时返回动作名；“重启一下微信”“怎么关机”这类不算。"""
    s = re.sub(r"[\s。.!！?？~～]+$", "", text or "")
    for name, pat in _WHAT:
        if re.fullmatch(_LEAD + rf"(?:{pat})" + _TAIL, s):
            return name
    return "off" if re.fullmatch(r"(?:那|你|请|给我|帮我|现在|\s)*(?:把)?电脑(?:给我)?(?:关了|关掉|关上)(?:吧|啊)?", s) else ""


def run(what: str, call=None) -> Optional[str]:
    """执行；返回要说的话，做不了返回 None。"""
    call = call or (lambda args: subprocess.run(args, capture_output=True, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode)
    if sys.platform == "darwin":
        return _mac(what)
    if not sys.platform.startswith("win"):
        return _linux(what)
    if what == "lock":
        import ctypes
        return "锁上了。" if ctypes.windll.user32.LockWorkStation() else None
    if what == "sleep":
        call(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        return ""
    if what == "cancel":
        return "取消了，不关了。" if call(["shutdown", "/a"]) == 0 else "本来就没有要关机。"
    if what == "logout":
        return "" if call(["shutdown", "/l"]) == 0 else None
    ok = call(["shutdown", "/s" if what == "off" else "/r", "/t", str(DELAY_S)]) == 0
    return f"{DELAY_S} 秒后{NAMES[what]}，反悔就说取消{NAMES[what]}。" if ok else None


_leaving: list = []      # Linux：等着关机的那个定时器


def _linux(what: str) -> Optional[str]:
    import threading

    import linuxsys
    if what == "cancel":
        had = any(t.is_alive() for t in _leaving)
        while _leaving:
            _leaving.pop().cancel()
        return "取消了，不关了。" if had else "本来就没有要关机。"
    if what == "lock":
        linuxsys.lock()
        return "锁上了。"
    if what == "sleep":
        linuxsys.leave("sleep")
        return ""
    if what == "logout":
        linuxsys.leave("logout")
        return ""
    t = threading.Timer(DELAY_S, linuxsys.leave, (what,))
    t.daemon = True
    _leaving.append(t)
    t.start()
    return f"{DELAY_S} 秒后{NAMES[what]}，反悔就说取消{NAMES[what]}。"


def _mac(what: str) -> Optional[str]:
    import macsys
    if what == "cancel":
        return "取消了，不关了。" if macsys.cancel() else "本来就没有要关机。"
    if what in ("lock", "sleep"):
        getattr(macsys, what)()
        return "锁上了。" if what == "lock" else ""
    macsys.leave(what, 1.5 if what == "logout" else DELAY_S)
    return "" if what == "logout" else f"{DELAY_S} 秒后{NAMES[what]}，反悔就说取消{NAMES[what]}。"
