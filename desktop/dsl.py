"""逐行流式 DSL 解析 + StreamGuard。

模型每输出一整行就解析出一条命令立即执行，不等整段回复结束。语法（每行一条）：

  click X Y [left|right|middle]   click #N      click（原地）；click / double 末尾可带目标上的字 "…"
  double X Y                      double #N     double（原地）
  move X Y                        drag X1 Y1 X2 Y2
  scroll up|down|left|right [N]   scroll X Y up|down|left|right [N]
  type "文本"                     type #N "文本"（先聚焦 #N 再输入）
  press ctrl+f                    press #N（按下元素，等同 click #N）
  focus #N                        wait 秒
  click … ctrl|shift              （按住再点：多选、连选）
  open "应用名、网址或路径"       say "要对用户说的话"
  office "第二段字号改成小四"      （Word / Excel / PPT 里直接办，标准说法见 desktop.office.MENU）
  find "名字"                     find "名字" E（在本机硬盘里找文件夹 / 文件，结果下一轮给模型看）
  done ["总结"]

坐标默认按 norm1000（0–1000）解释并转成屏幕像素；coordinate_space 还支持 norm1 / pixel(px) / image_pixel / box_yx，
click / double / move 也接受 4 个数的框（取中心），换算规则见 protocol.CoordMapper。
空行、``` 代码围栏、// 注释行忽略。字符串用 JSON 双引号语法（支持 \\n \\" 转义）。
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Tuple

from .protocol import COORD_SPACES, SCENE_VERBS, ActionCommand, CoordMapper, ElementTable, normalize_keys, parse_coord_space

_STR = re.compile(r'"((?:[^"\\]|\\.)*)"')
_NUM = r"-?\d+(?:\.\d+)?"
_DIRS = ("up", "down", "left", "right")
MAX_WAIT_S = 10.0
_TOOL_MARK = re.compile(r"<\s*/?\s*[｜|]\s*DSML\s*[｜|]")


def _tool_line(name: str, params: Dict[str, str]) -> str:
    """模型偶尔把命令写成自己的工具调用格式（<｜DSML｜ invoke name="click">…）：还原成一行 DSL。
    name 里可能已经带着参数（name="click #10）。还原后的命令照常走解析、元素校验和安全闸门。"""
    m = re.match(r"\s*([A-Za-z]+)\W*?(#\d+.*|[\d\s.,\-]+|\s.*)?$", name, re.S)
    if not m:
        return name
    verb, inline = m.group(1).lower(), (m.group(2) or "").strip()
    if inline:
        if verb not in ("type", "open", "say", "done", "office"):
            inline = inline.replace('"', " ").strip()
        return f"{verb} {inline}".strip()
    p = {k.lower(): v.strip() for k, v in params.items()}
    first = lambda *ks: next((p[k] for k in ks if p.get(k)), "")  # noqa: E731
    eid = first("element_id", "element", "id", "ref", "target", "index")
    eid = "#" + eid.lstrip("#") if re.fullmatch(r"#?\d+", eid) else ""
    if not eid and verb in ("click", "double", "focus", "type", "press"):  # 编号被塞进别的参数名里：url="#10"
        eid = next((v for v in p.values() if re.fullmatch(r"#\d+", v)), "")
        if not eid and verb in ("click", "double", "focus") and len(p) == 1 and next(iter(p.values())).isdigit():
            eid = "#" + next(iter(p.values()))  # 只有一个数字参数：num="2"
    text = first("text", "content", "message", "value", "summary", "name", "app", "url", "target")
    if verb in ("type", "open", "say", "done", "office"):
        q = json.dumps(text, ensure_ascii=False)
        return " ".join(x for x in (verb, eid if verb == "type" else "", q) if x)
    if verb == "press":
        return f"press {eid or first('keys', 'key', 'combo', 'text')}"
    if verb == "wait":
        return f"wait {first('seconds', 'secs', 'time', 'duration')}"
    xy = " ".join(x for x in (p.get("x", ""), p.get("y", "")) if x)
    if verb == "scroll":
        return " ".join(x for x in (verb, xy, first("direction", "dir"), first("amount", "clicks")) if x)
    if verb == "drag":
        return " ".join(x for x in (verb, first("x1", "x"), first("y1", "y"), first("x2"), first("y2")) if x)
    return " ".join(x for x in (verb, eid or xy, "" if eid else p.get("button", "")) if x)
MAX_SCROLL = 50


class DSLError(ValueError):
    """DSL 行无法解析。"""


def _unquote(s: str) -> str:
    s = s.strip()
    if re.match(r'"\s*(?:[A-Za-z]:|\\\\)', s) and "\\" in s.replace("\\\\", ""):
        # Windows 路径照字面写的（"E:\Opc"、"D:\"、"E:\new"）：不是转义，按原样取
        return re.sub(r"\\{2,}", r"\\", s.strip('"').strip())
    m = _STR.fullmatch(s)
    if not m:
        if not (len(s) >= 2 and s[0] == s[-1] == '"'):
            raise DSLError(f"需要用双引号括起的字符串：{s!r}")
        body = re.sub(r'(?<!\\)"', r'\\"', s[1:-1])   # 句子里自己带了双引号
    else:
        body = m.group(1)
    for raw in (body, re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", body)):   # 第二遍：不认识的 \x 当成普通反斜杠
        try:
            return json.loads('"' + raw + '"')
        except ValueError:
            continue
    raise DSLError(f"字符串转义无效：{s!r}")


def _nums(tokens: List[str], n: int, line: str) -> List[float]:
    if len(tokens) != n or not all(re.fullmatch(_NUM, t) for t in tokens):
        raise DSLError(f"需要 {n} 个数字：{line!r}")
    return [float(t) for t in tokens]


def _elem_ref(tok: str) -> Optional[int]:
    m = re.fullmatch(r"#(\d+)", tok)
    return int(m.group(1)) if m else None


class LineParser:
    """把模型的流式文本逐行解析成 ActionCommand。

    feed(chunk) 返回本次新凑齐的完整行解析出的命令；
    finish(truncated) 处理最后一段没有换行的残余：truncated=True（命中 max_tokens）时直接丢弃，
    防止 "click 640 300" 被截成 "click 640 3" 后误点。
    解析失败的行记录在 errors 里，不会产出命令。
    """

    def __init__(self, width: int, height: int, coordinate_space: str = "norm1000",
                 elements: Optional[ElementTable] = None, source: str = "model",
                 image_size: Optional[Tuple[int, int]] = None, scene=None):
        self.scene = scene            # 窗口 / 标签页清单（desktop.scene.Scene），go W2 / go T5 用
        try:
            space = parse_coord_space(coordinate_space)
        except ValueError:
            raise ValueError("coordinate_space 只能是 " + " / ".join(COORD_SPACES) + "（px 是 pixel 的别名）") from None
        self.width, self.height = width, height
        self.space = "px" if space == "pixel" else space  # 兼容旧代码对 .space == "px" 的判断
        self.mapper = CoordMapper(space, max(1, width), max(1, height), image_size)
        self.elements = elements if elements is not None else ElementTable()
        self.source = source
        self._buf = ""
        self.errors: List[Tuple[str, str]] = []
        self.dropped: Optional[str] = None
        self.lines_seen = 0
        self._tool: Optional[Tuple[str, Dict[str, str]]] = None  # 正在接收的工具调用（见 _tool_line）

    # -- 流式接口
    def feed(self, chunk: str) -> List[ActionCommand]:
        self._buf += chunk
        out: List[ActionCommand] = []
        while True:
            i = self._buf.find("\n")
            if i < 0:
                break
            line, self._buf = self._buf[:i], self._buf[i + 1:]
            cmd = self._parse_safe(line)
            if cmd is not None:
                out.append(cmd)
        return out

    def finish(self, truncated: bool = False) -> List[ActionCommand]:
        rest, self._buf = self._buf, ""
        if not rest.strip():
            return []
        if truncated:
            self.dropped = rest
            return []
        cmd = self._parse_safe(rest)
        return [cmd] if cmd is not None else []

    def parse_all(self, text: str, truncated: bool = False) -> List[ActionCommand]:
        return self.feed(text) + self.finish(truncated)

    # -- 单行
    def _parse_safe(self, line: str) -> Optional[ActionCommand]:
        s = line.strip().rstrip("\r").strip()
        if not s or s.startswith("```") or s.startswith("//"):
            return None
        if _TOOL_MARK.search(s):
            s = self._feed_tool(s)
            if not s:
                return None
        self.lines_seen += 1
        try:
            return self.parse_line(s)
        except DSLError as e:
            self.errors.append((s, str(e)))
            return None

    def _feed_tool(self, s: str) -> str:
        """工具调用格式的一行；凑齐一个 invoke（见到结束标记）才返回还原出的 DSL，否则返回空串。"""
        m = re.search(r'invoke\s+name\s*=\s*"([^<>]*)', s)
        if m:
            self._tool = (re.sub(r'"\s*$', "", m.group(1)), {})
        if self._tool is not None:
            for k, v in re.findall(r'parameter\s+name\s*=\s*"([^"]+)"[^>]*>(.*?)<', s, re.S):
                self._tool[1][k] = v
            if re.search(r"/\s*[｜|]\s*DSML\s*[｜|]\s*invoke", s):
                (name, params), self._tool = self._tool, None
                return _tool_line(name, params)
        return ""

    def _pt(self, x: float, y: float) -> Tuple[int, int]:
        """模型坐标 → 屏幕像素（五种坐标系见 protocol.CoordMapper）。"""
        self._in_range((x, y))
        return self.mapper.to_px(x, y)

    def _in_range(self, nums) -> None:
        """明显出界的坐标是写错了（多半用错了坐标系）：拉回屏幕边上只会点到别的窗口，所以不点。"""
        top = {"norm1000": 1000.0, "box_yx": 1000.0, "norm1": 1.0}.get(self.mapper.space)
        if self.source == "model" and top and any(n > top * 1.02 or n < -top * 0.02 for n in nums):
            raise DSLError(f"坐标超出范围，只能是 0 到 {top:g}")

    def _element_center(self, eid: int, line: str) -> Tuple[int, int]:
        e = self.elements.get(eid)
        if e is None:
            raise DSLError(f"元素 #{eid} 不存在（或为敏感控件）：{line!r}")
        return e.center

    def parse_line(self, line: str) -> ActionCommand:
        line = re.sub(r"^\s*(?:[-*]\s+|\d+[.)]\s+)", "", line)  # 容忍模型加的列表符号
        verb, _, rest = line.partition(" ")
        verb = verb.lower()
        rest = rest.strip()
        mk = lambda **kw: ActionCommand(raw=line, source=self.source, **kw)  # noqa: E731
        label = ""
        if verb in ("click", "double", "move"):  # 末尾可带目标上的字：click 250 80 "下一集"
            m = re.search(r'\s*"((?:[^"\\]|\\.)*)"?\s*$', rest)
            if m and m.start() > 0:
                label, rest = m.group(1).strip(), rest[:m.start()].strip()
        toks = rest.split()
        held: Tuple[str, ...] = ()
        if verb == "click" and len(toks) > 1 and toks[-1].lower() in ("ctrl", "shift", "cmd"):
            held = (toks.pop().lower(),)

        if verb in ("click", "double", "move"):
            if not toks:
                if verb == "move":
                    raise DSLError("move 需要坐标")
                return mk(verb=verb)
            eid = _elem_ref(toks[0])
            if eid is not None:
                side = toks.pop().lower() if verb == "click" and len(toks) == 2 and toks[-1].lower() in ("left", "right", "middle") else "left"
                if len(toks) != 1:
                    raise DSLError(f"多余参数：{line!r}")
                x, y = self._element_center(eid, line)
                return mk(verb=verb, x=x, y=y, element_id=eid, label=label, button=side, keys=held)
            button = "left"
            if verb == "click" and len(toks) in (3, 5) and toks[-1].lower() in ("left", "right", "middle"):
                button = toks.pop().lower()
            if len(toks) == 4:  # 框：box_yx 下是 ymin xmin ymax xmax，其余是 x1 y1 x2 y2，取中心
                box = _nums(toks, 4, line)
                self._in_range(box)
                x, y = self.mapper.box_to_px(*box)
                return mk(verb=verb, x=x, y=y, button=button, label=label, keys=held)
            x, y = self._pt(*_nums(toks, 2, line))
            return mk(verb=verb, x=x, y=y, button=button, label=label, keys=held)

        if verb == "drag":
            a = _nums(toks, 4, line)
            x, y = self._pt(a[0], a[1])
            x2, y2 = self._pt(a[2], a[3])
            return mk(verb="drag", x=x, y=y, x2=x2, y2=y2)

        if verb == "scroll":
            pt = None
            if len(toks) >= 3 and re.fullmatch(_NUM, toks[0]) and re.fullmatch(_NUM, toks[1]):
                pt = self._pt(float(toks[0]), float(toks[1]))
                toks = toks[2:]
            if not toks or toks[0].lower() not in _DIRS:
                raise DSLError(f"scroll 需要方向 up/down/left/right：{line!r}")
            amount = 5
            if len(toks) == 2:
                if not toks[1].isdigit():
                    raise DSLError(f"scroll 格数必须是正整数：{line!r}")
                amount = int(toks[1])
            elif len(toks) > 2:
                raise DSLError(f"多余参数：{line!r}")
            amount = max(1, min(MAX_SCROLL, amount))
            return mk(verb="scroll", x=pt[0] if pt else None, y=pt[1] if pt else None,
                      direction=toks[0].lower(), amount=amount)

        if verb == "type":
            eid = None
            m = re.match(r"#(\d+)\s+", rest)
            if m:
                eid = int(m.group(1))
                rest = rest[m.end():]
            text = _unquote(rest)
            if eid is not None:
                x, y = self._element_center(eid, line)
                return mk(verb="type", text=text, element_id=eid, x=x, y=y)
            return mk(verb="type", text=text)

        if verb == "pick":       # 选下拉框里的一项：pick #7 "14:00" / pick 560 270 "14:00"
            m = re.fullmatch(rf'(?:#(\d+)|({_NUM})[\s,，]+({_NUM}))\s*(?:"[^"]*"\s*)??"([^"]+)"', rest)
            if not m:
                raise DSLError(f'pick 需要下拉框和选项：pick #N "选项" 或 pick X Y "选项"：{line!r}')
            eid = int(m.group(1)) if m.group(1) else None
            x, y = self._element_center(eid, line) if eid is not None else self._pt(float(m.group(2)), float(m.group(3)))
            return mk(verb="pick", x=x, y=y, element_id=eid, text=m.group(4).strip())

        if verb == "press":
            if not toks:
                raise DSLError("press 需要按键或元素")
            eid = _elem_ref(toks[0])
            if eid is not None:
                if len(toks) != 1:
                    raise DSLError(f"多余参数：{line!r}")
                x, y = self._element_center(eid, line)
                return mk(verb="click", x=x, y=y, element_id=eid)
            if len(toks) != 1:
                raise DSLError(f"press 一次只能一个组合键：{line!r}")
            try:
                keys = normalize_keys(toks[0])
            except ValueError as e:
                raise DSLError(str(e)) from e
            return mk(verb="press", keys=keys)

        if verb == "focus":
            eid = _elem_ref(rest)
            if eid is None:
                raise DSLError(f"focus 需要元素编号 #N：{line!r}")
            x, y = self._element_center(eid, line)
            return mk(verb="focus", x=x, y=y, element_id=eid)

        if verb == "wait":
            secs = _nums(toks, 1, line)[0]
            if secs < 0:
                raise DSLError("wait 不能为负")
            return mk(verb="wait", seconds=min(MAX_WAIT_S, secs))

        if verb == "open":
            target = _unquote(rest) if rest.startswith('"') else rest
            if not target:
                raise DSLError("open 需要目标")
            return mk(verb="open", text=target)

        if verb == "find":
            m = re.fullmatch(r'"(.+?)"(?:\s+"?([A-Za-z])(?::[\\/]?|盘)?"?)?', rest)
            if not m:
                raise DSLError(f'find 需要名字：find "名字" 或 find "名字" E：{line!r}')
            return mk(verb="find", text=m.group(1).strip(), label=(m.group(2) or "").upper())

        if verb in SCENE_VERBS:
            ref = toks[0].lstrip("#").upper() if toks else ""
            if not re.fullmatch(r"[WT]\d+", ref):
                raise DSLError(f"{verb} 需要窗口 W2 或标签页 T5：{line!r}")
            if ref[0] == "T" and verb not in ("go", "close"):
                raise DSLError(f"{verb} 只能用于窗口：{line!r}")
            item = self.scene.get(ref) if self.scene is not None else None
            if item is None:
                raise DSLError(f"清单里没有 {ref}：{line!r}")
            return mk(verb=verb, text=ref, label=item.name[:60])

        if verb in ("say", "think", "office"):
            return mk(verb=verb, text=_unquote(rest) if rest.startswith('"') else rest)

        if verb in ("talk", "look"):
            return mk(verb=verb)

        if verb == "done":
            return mk(verb="done", text=_unquote(rest) if rest else "")

        raise DSLError(f"未知命令：{line!r}")


class StreamGuard:
    """按字符 offset 拼接流式分片：重复分片去重、乱序分片缓存、代理重试的前缀分叉检测。

    accept(offset, text) 返回可以交给解析器的“新增连续文本”。已经交出去的文本永远不会再交一次，
    所以同一条命令不会因为代理重试而执行两次；重试内容与已交出的前缀不一致时 diverged=True，
    之后一律返回空串，由调用方中止。
    """

    def __init__(self):
        self.text = ""
        self.diverged = False
        self.duplicates = 0
        self._pending: Dict[int, str] = {}

    def accept(self, offset: int, chunk: str) -> str:
        if self.diverged or not chunk:
            return ""
        if offset < 0:
            raise ValueError("offset 不能为负")
        if offset > len(self.text):
            prev = self._pending.get(offset, "")
            if len(chunk) > len(prev):
                self._pending[offset] = chunk
            return ""
        out = self._merge(offset, chunk)
        if self.diverged:
            return ""
        while True:
            ready = [o for o in self._pending if o <= len(self.text)]
            if not ready:
                break
            for o in sorted(ready):
                piece = self._pending.pop(o)
                out += self._merge(o, piece)
                if self.diverged:
                    return ""
        return out

    def _merge(self, offset: int, chunk: str) -> str:
        known = self.text[offset:]
        overlap = min(len(known), len(chunk))
        if known[:overlap] != chunk[:overlap]:
            self.diverged = True
            self._pending.clear()
            return ""
        new = chunk[overlap:]
        if not new:
            self.duplicates += 1
        self.text += new
        return new
