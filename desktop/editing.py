"""逐字改、挪光标、标点、鼠标：“删三个字”“光标往左移两个字”“加个逗号”“按两下退格”“右键”“往下滚三下”“插入今天的日期”。

整句就是这么一个动作才认，返回一串 DSL；别的返回 None。鼠标的动作都是在指针现在的位置。
“删掉这一行”是选中整行再删，说“撤销”就回来。
"""
from __future__ import annotations

import json
import re
import time
from typing import List, Optional, Tuple

from . import spoken

_LEAD = r"^(?:请|麻烦|帮我|给我|帮忙|你|再|先|然后|就|把|在这里|这里|\s)+"
_TAIL = r"(?:一下|吧|呗|啊|呀|了|谢谢|\s|[。.!！?？~～])+$"
_N = r"(?P<n>\d{1,2}|[一二两三四五六七八九十]{1,3}|几)"
_MARKS = {"逗号": "，", "句号": "。", "问号": "？", "感叹号": "！", "叹号": "！", "冒号": "：", "分号": "；", "顿号": "、", "省略号": "……", "破折号": "——", "空格": " ", "书名号": "《》", "双引号": "“”", "引号": "“”", "括号": "（）",
          "斜杠": "/", "下划线": "_", "井号": "#", "星号": "*", "艾特": "@", "at符号": "@", "百分号": "%"}
_KEYS = {"回车": "enter", "回车键": "enter", "退格": "backspace", "退格键": "backspace", "删除键": "backspace", "空格": "space", "空格键": "space", "tab": "tab", "制表键": "tab", "esc": "esc", "退出键": "esc",
         **{f"{a}{b}": k for a, k in (("上", "up"), ("下", "down"), ("左", "left"), ("右", "right")) for b in ("箭头", "方向键", "键")}, "向上键": "up", "向下键": "down", "向左键": "left", "向右键": "right",
         "翻页键": "pagedown", "下翻键": "pagedown", "上翻键": "pageup"}
_MODS = {"command": "cmd", "cmd": "cmd", "control": "ctrl", "ctrl": "ctrl", "控制": "ctrl", "shift": "shift", "上档": "shift", "option": "alt", "alt": "alt", "win": "win", "windows": "win"}


def _n(raw: Optional[str], default: int = 1) -> int:
    if not raw:
        return default
    v = 3 if raw == "几" else spoken.number(raw)
    return 0 if v is None else int(v)


def today(now: Optional[float] = None) -> str:
    t = time.localtime(now)
    return f"{t.tm_year}年{t.tm_mon}月{t.tm_mday}日"


def clock(now: Optional[float] = None) -> str:
    return time.strftime("%H:%M", time.localtime(now))


def match(text: str, mac: bool, now: Optional[float] = None, text_here: bool = True, writing: bool = False) -> Optional[Tuple[str, List[str]]]:
    s = re.sub(_TAIL, "", str(text or "").strip())
    s = re.sub(r"(?<=[\u4e00-\u9fff]) +| +(?=[\u4e00-\u9fff])", "", re.sub(_LEAD, "", s).strip())      # “按 Command 加 C”
    if not s or len(s) > 24:
        return None
    low, mod = s.lower(), "cmd" if mac else "ctrl"
    full = lambda pat: re.fullmatch(pat, low)
    press = lambda *keys: ["press " + k for k in keys]
    typed = lambda t: ["type " + json.dumps(t, ensure_ascii=False)]

    if not text_here and re.search(r"删|去掉|清掉|退格|选中|空.{0,2}行", low):      # 表格里的“这一行”、文件夹里的“退格”是别的意思，会改坏东西
        return None
    # ---- 删
    m = full(rf"(?:退格|删掉?|删除|去掉|往回删|往前删)(?:最后|前面|后面的?)?(?:的)?{_N}?(?:个|几个)?(?:字|字符|下|格)") or full(rf"(?:退格|往回删){_N}(?:下|次|格)?") or full(r"退格")
    if m:
        n = _n(m.groupdict().get("n"))
        return ("erase", press("backspace") * n) if 0 < n <= 40 else None
    line = r"(?:这|当前|本)?一?整?行"
    if full(rf"(?:删掉?|删除|去掉|清掉){line}|{line}(?:给我)?(?:删掉?|删除|不要)"):
        return "erase-line", press("cmd+right", "cmd+shift+left", "backspace") if mac else press("end", "shift+home", "backspace")
    # ---- 选、挪光标
    if full(rf"选中?{line}|{line}(?:给我)?选中"):
        return "pick-line", press("cmd+left", "cmd+shift+right") if mac else press("home", "shift+end")
    if full(r"选中?(?:上一?|前一)(?:段|行)"):
        return "pick-up", press("alt+shift+up") if mac else press("ctrl+shift+up")
    if full(r"选中?(?:这一?|当前)段"):
        return "pick-para", press("alt+up", "alt+shift+down") if mac else press("ctrl+up", "ctrl+shift+down")
    m = full(rf"(?:光标)?(?:往|向)?(?P<d>左|右|前|后|上|下)(?:边|面)?(?:移动?|挪动?|走|跳)(?:动)?{_N}?(?:个)?(?P<u>字|格|字符|行|位)?") or full(rf"光标(?:往|向)?(?P<d>左|右|前|后|上|下)(?:边|面)?(?:移动?|挪动?|走)?{_N}(?:个)?(?P<u>字|格|字符|行|位)")
    if m and ("光标" in low or m["u"]):
        n = _n(m["n"])
        key = {"左": "left", "前": "left", "右": "right", "后": "right", "上": "up", "下": "down"}[m["d"]]
        return ("caret", press(key) * n) if 0 < n <= 60 else None
    m = full(r"光标(?:移|挪|放|跳|回|去)?(?:动)?(?:到)?(?:文档|全文|文章)?(?:的)?(?P<e>最?(?:开头|前面|最前|上面)|最?(?:末尾|后面?|结尾|下面))")
    if m:
        up = bool(re.search("开头|前|上", m["e"]))
        return "caret-end", press(("cmd+up" if up else "cmd+down") if mac else ("ctrl+home" if up else "ctrl+end"))
    # ---- 写一点固定的
    m = full(rf"(?:加|打|输入|写|来|插入|补)(?:上)?(?:一?个|{_N}个)?(?:中文)?(?P<k>{'|'.join(sorted(_MARKS, key=len, reverse=True))})")
    if m is None and writing and text_here:      # 正写着东西，光说一个“逗号”：就是要这个标点
        m = full(r"(?P<k>逗号|句号|问号|感叹号|叹号|冒号|分号|顿号|省略号)")
    if m:
        k = _MARKS[m["k"]]
        return "mark", typed(k) + (press("left") if len(k) == 2 and k[0] != k[1] else [])      # 成对的，光标留在中间
    m = full(rf"空(?:一|{_N})?格") or full(rf"空{_N}个字")
    if m:
        return "space", typed(" " * (_n(m["n"]) or 1))
    m = full(rf"空(?:一|{_N})?行")
    if m:
        return "blank-line", press("enter") * (min(9, _n(m["n"])) + 1)
    m = full(r"(?:输入|插入|打上?|写上?|填上?|加上?)(?:一下)?(?P<w>今天的?(?:日期|年月日)|当前日期|日期|(?:现在|当前)的?时间|时间|(?:日期和时间|日期时间))")
    if m:
        w = m["w"]
        return "stamp", typed(f"{today(now)} {clock(now)}" if "和" in w or w == "日期时间" else today(now) if "日" in w else clock(now))
    # ---- 组合、重复
    if full(r"(?:全选|全部选中|选中全部|全都选中)(?:，|,)?(?:然后|再|并且|并)?复制|复制(?:全部|全文|所有)(?:内容|文字)?"):
        return "copy-all", press(mod + "+a", mod + "+c")
    m = full(rf"(?:撤销|撤回|后悔){_N}(?:次|步|下)")
    if m:
        n = _n(m["n"])
        return ("undo", press(mod + "+z") * n) if 0 < n <= 20 else None
    names = "|".join(sorted(map(re.escape, _KEYS), key=len, reverse=True))
    m = full(rf"(?:按|敲|点)(?:住)?(?:{_N}(?:下|次)|一下)?(?:键盘(?:上)?的?)?(?P<k>{names})(?:{_N.replace('?P<n>', '?P<n2>')}(?:下|次)|键)?")
    if m and not low.startswith(("按住", "点")):
        n = _n(m["n"] or m["n2"])
        return ("press", press(_KEYS[m["k"]]) * n) if 0 < n <= 30 else None
    m = full(rf"按(?:下)?(?P<mods>(?:(?:{'|'.join(_MODS)})(?:键)?(?:加|和|\+|\s)*)+)(?P<k>[a-z0-9]|f\d{{1,2}}|{names})")
    if m:
        mods = list(dict.fromkeys(_MODS[x] for x in re.findall("|".join(sorted(_MODS, key=len, reverse=True)), m["mods"])))
        return "press", press("+".join(mods + [_KEYS.get(m["k"], m["k"])]))
    # ---- 鼠标（都在指针现在的位置）
    if full(r"(?:点|按)?(?:一下)?(?:鼠标)?(?:的)?(?:右键|右击)(?:点?一下|单击)?|点(?:一下)?鼠标右键"):
        return "right-click", ["click right"]
    m = full(rf"(?:连点|连续点|点){_N}(?:下|次)|连击{_N.replace('?P<n>', '?P<n2>')}(?:下|次)")
    if m:
        n = _n(m["n"] or m["n2"])
        return ("click-here", ["click"] * n) if 0 < n <= 10 else None
    m = full(rf"(?:页面|网页)?(?:往|向)?(?P<d>上|下)(?:滚|滑|翻|拉)(?:动)?{_N}(?:下|次|格)")
    if m:
        n = _n(m["n"])
        return ("scroll-" + ("up" if m["d"] == "上" else "down"), [f"scroll {'up' if m['d'] == '上' else 'down'} {min(50, 5 * n)}"]) if n > 0 else None
    m = full(rf"(?:页面|网页)?(?:往|向)?(?P<d>上|下)(?:滚|滑|翻|拉)(?:动)?(?:{_N}|一)?(?:个)?(?:屏|页)")
    if m:
        n = _n(m["n"])
        return ("page-" + ("up" if m["d"] == "上" else "down"), press("pageup" if m["d"] == "上" else "pagedown") * n) if 0 < n <= 20 else None
    return None
