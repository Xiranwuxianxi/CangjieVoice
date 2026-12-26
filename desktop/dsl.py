"""逐行流式 DSL 解析 + StreamGuard。

模型每输出一整行就解析出一条命令立即执行，不等整段回复结束。语法（每行一条）：

  click X Y [left|right|middle]   click #N      click（原地）；click / double 末尾可带目标上的字 "…"
  double X Y                      double #N     double（原地）
  move X Y                        drag X1 Y1 X2 Y2 ["拖的那个" "拖到哪"]（后面再多写几个 X Y：按住一笔画过这些点；末尾写 curve 就画成圆滑的弯线）
  scroll up|down|left|right [N]   scroll X Y up|down|left|right [N]（也认 scroll #N down；末尾多写了那一块的名字不碍事）
  type "文本"                     type #N "文本"（先聚焦 #N 再输入）
  code "整份代码"                  code X Y "整份代码"（把代码框里的内容整份换掉，并读回来核对，见 desktop.codebox）
  press ctrl+f                    press #N（按下元素，等同 click #N）
  focus #N                        wait 秒
  click … ctrl|shift              （按住再点：多选、连选）
  open "应用名、网址或路径"       say "要对用户说的话"
  office "第二段字号改成小四"      （Word / Excel / PPT 里直接办，标准说法见 desktop.office.MENU）
  find "名字"                     find "名字" E（在本机硬盘里找文件夹 / 文件，结果下一轮给模型看）
  chase X Y "是什么" [秒]          追着点一下会动的；cover 罩着不放；avoid 躲开它
  align X1 Y1 X2 Y2 [秒]          按住前一个，一直对着后一个，到时候松手（这四条在本机闭环做，见 desktop.chase）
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
CHASE_S, CHASE_MOST_S = 4.0, 20.0      # 跟着会动的东西：没写多久就这么久；最多多久
_TOOL_MARK = re.compile(r"<\s*/?\s*[｜|]\s*DSML\s*[｜|]")


def _tool_line(name: str, params: Dict[str, str]) -> str:
    """模型偶尔把命令写成自己的工具调用格式（<｜DSML｜ invoke name="click">…）：还原成一行 DSL。
    name 里可能已经带着参数（name="click #10）。还原后的命令照常走解析、元素校验和安全闸门。"""
    m = re.match(r"\s*([A-Za-z]+)\W*?(#\d+.*|[\d\s.,\-]+|\s.*)?$", name, re.S)
    if not m:
        return name
    verb, inline = m.group(1).lower(), (m.group(2) or "").strip()
    if inline:
        if verb not in ("type", "open", "say", "done", "office", "code"):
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
    if verb in SCENE_VERBS:      # go / close / left……：参数名随它怎么叫，认的是 T2、W1 这种编号
        return f"{verb} " + next((v.upper() for v in p.values() if re.fullmatch(r"[TtWw]\d+", v)), "")
    text = first("text", "code", "content", "message", "value", "summary", "name", "app", "url", "target")
    if verb in ("type", "open", "say", "done", "office", "code"):
        if not text and len(p) == 1 and not eid:      # 只有一个参数，名字随它怎么叫：arg="https://…"
            text = next(iter(p.values()))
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
MAX_STROKE = 60          # 一笔最多几个点

# 千问一类的模型会写成另一种工具调用：<tool_call> <function=open> <parameter=url> … </parameter> </function> </tool_call>，或者里面放一段 JSON
_CALL_OPEN = re.compile(r"<\s*(?:tool_call|function\s*=)", re.I)
_CALL_CLOSE = re.compile(r"<\s*/\s*(?:tool_call|function)\s*>", re.I)
_CALL_ACTIONS = {"key": "press", "hotkey": "press", "press": "press", "press_key": "press", "type": "type", "input_text": "type", "scroll": "scroll", "wait": "wait",
                 "open": "open", "open_url": "open", "open_app": "open", "navigate": "open", "goto": "open"}


def _call_lines(body: str) -> List[str]:
    """一整段工具调用 → 几行 DSL；看不懂就报错。只有坐标、没写点的是什么的点击不还原：那个位置多半是随手编的。"""
    calls: List[Tuple[str, Dict[str, str]]] = []
    text = re.sub(r"<\s*/?\s*tool_call\s*>", "", body, flags=re.I).strip()
    fn = re.search(r"<\s*function\s*=\s*\"?([^>\"]+)\"?\s*>(.*)", text, re.S | re.I)
    if fn:
        params = re.findall(r"<\s*parameter\s*=\s*\"?([^>\"]+)\"?\s*>(.*?)<\s*/\s*parameter\s*>", fn[2], re.S | re.I)
        calls.append((fn[1].strip(), {k.strip(): v.strip() for k, v in params}))
    else:
        try:
            data = json.loads(text)
        except ValueError:
            raise DSLError("工具调用的格式认不出来") from None
        if isinstance(data, dict) and isinstance(data.get("commands") or data.get("command"), (list, str)):
            got = data.get("commands") or data.get("command")
            return [str(x) for x in (got if isinstance(got, list) else got.splitlines()) if str(x).strip()]
        args = data.get("arguments") or data.get("parameters") or {} if isinstance(data, dict) else None
        if not isinstance(args, dict) or not data.get("name"):
            raise DSLError("工具调用的格式认不出来")
        calls.append((str(data["name"]), {str(k): str(v) for k, v in args.items()}))
    out = []
    for name, params in calls:
        many = params.get("commands") or params.get("command")
        if many and re.match(r"[a-z]+\b", many):
            out += [x for x in many.splitlines() if x.strip()]
            continue
        act = params.pop("action", "")
        if act:
            name = _CALL_ACTIONS.get(act.lower(), "")
            if not name:
                raise DSLError(f"{act} 要写成规定的命令")
        line = _tool_line(name, params)
        if re.match(r"(?:click|double|drag|move)\s+[\d.]", line):
            raise DSLError("点击要写成 click X Y \"目标上的字\"")
        out.append(line)
    return out


class DSLError(ValueError):
    """DSL 行无法解析。"""


def _unquote(s: str, code: bool = False) -> str:
    s = s.strip()
    if not code and re.match(r'"\s*(?:[A-Za-z]:|\\\\)', s) and "\\" in s.replace("\\\\", ""):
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
            return json.loads('"' + raw + '"', strict=not code)      # 代码里直接写了制表符也认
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
        self.seen = image_size        # 发给模型的那张图有多大；没发图、不知道是 None
        self.elements = elements if elements is not None else ElementTable()
        self.source = source
        self._buf = ""
        self.errors: List[Tuple[str, str]] = []
        self.dropped: Optional[str] = None
        self.lines_seen = 0
        self._tool: Optional[Tuple[str, Dict[str, str]]] = None  # 正在接收的工具调用（见 _tool_line）
        self._call: Optional[List[str]] = None                   # 正在接收的另一种工具调用（见 _call_lines）
        self._plain = 0                                          # 已经有几条照规矩写的命令

    # -- 流式接口
    def feed(self, chunk: str) -> List[ActionCommand]:
        self._buf += chunk
        out: List[ActionCommand] = []
        while True:
            i = self._buf.find("\n")
            if i < 0:
                break
            line, self._buf = self._buf[:i], self._buf[i + 1:]
            out += self._read(line)
        return out

    def finish(self, truncated: bool = False) -> List[ActionCommand]:
        rest, self._buf = self._buf, ""
        if not rest.strip() and not self._call:
            return []
        if truncated:
            self.dropped = rest
            return []
        out = self._read(rest)
        if self._call:
            self.errors.append((re.sub(r"\s+", " ", "".join(self._call)).strip()[:160], "没写完"))
            self._call = None
        return out

    def parse_all(self, text: str, truncated: bool = False) -> List[ActionCommand]:
        return self.feed(text) + self.finish(truncated)

    def _read(self, line: str) -> List[ActionCommand]:
        """一行文字 → 命令（多半一条；工具调用要凑齐一整段，里面可能有几条）。"""
        if self._call is not None and not re.search(r"[<{]", "".join(self._call[1:]) + line) and not re.search(r"function|\{", self._call[0]) and line.strip():
            self._call = None      # 只有个空标签，里面照规矩写着命令：当普通的一行
        if self._call is None and not _CALL_OPEN.search(line):
            cmd = self._parse_safe(line)
            self._plain += cmd is not None
            return [cmd] if cmd is not None else []
        self._call = (self._call or []) + [line]
        if not _CALL_CLOSE.search(line):
            return []
        body, self._call = "\n".join(self._call), None
        flat = re.sub(r"\s+", " ", body).strip()[:160]
        self.lines_seen += 1
        if self._plain:      # 命令已经好好写过了，后面拖着的这段是它顺手编的
            self.errors.append((flat, "前面已有命令，这段多余"))
            return []
        try:
            return [self.parse_line(x.strip()) for x in _call_lines(body)]
        except DSLError as e:
            self.errors.append((flat, str(e)))
            return []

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
        if (at := self._as_pixels(x, y)) is not None:
            return at
        self._in_range((x, y))
        return self.mapper.to_px(x, y)

    def _as_pixels(self, x: float, y: float) -> Optional[Tuple[int, int]]:
        """该写 0–1000 的写成了屏幕像素：大得连发给它的那张图都装不下、又在屏幕里面，只可能是屏幕像素，照着换。
        图里也有这个位置的说不准是哪一种，不猜。"""
        m, seen = self.mapper, self.seen
        if self.source != "model" or m.space != "norm1000" or max(x, y) <= 1020 or min(x, y) < 0 or x >= m.width or y >= m.height or seen is None:
            return None
        if tuple(seen) == (m.width, m.height) or x >= seen[0] or y >= seen[1]:
            return int(round(x)), int(round(y))
        return None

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
        onto = ""
        if verb == "drag":      # 末尾可带拖的是哪个、拖到哪个上：drag 200 300 700 600 "滑雪.jpg" "2月"
            names = re.findall(r'"((?:[^"\\]|\\.)*)"', rest)
            rest = re.sub(r'\s*"(?:[^"\\]|\\.)*"?|\s*(?:→|->)\s*', " ", rest).strip()
            label, onto = [*(n.strip() for n in names[:2]), "", ""][:2]
        toks = re.sub(r"(?<=\d)\s*[,，]\s*(?=-?\d)", " ", rest).split() if verb in ("click", "double", "move", "drag") else rest.split()      # “382,109” 也认
        held: Tuple[str, ...] = ()
        if verb == "click" and len(toks) > 1 and toks[-1].lower() in ("ctrl", "shift", "cmd"):
            held = (toks.pop().lower(),)

        if verb in ("click", "double", "move"):
            if not toks:
                if verb == "move":
                    raise DSLError("move 需要坐标")
                return mk(verb=verb)
            if verb == "click" and len(toks) == 1 and toks[0].lower() in ("right", "middle"):      # 就在指针现在的位置
                return mk(verb=verb, button=toks[0].lower())
            if verb != "move" and len(toks) == 1 and toks[0].isdigit() and label:      # 编号漏写了 #：那个编号上写的正是这几个字才认
                e = self.elements.get(int(toks[0]))
                if e is not None and e.name.strip() == label:
                    toks = ["#" + toks[0]]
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

        if verb in ("chase", "cover", "avoid", "align"):
            m = re.search(r'\s+(\d+(?:\.\d+)?)\s*(?:s|秒)?\s*$', rest) if '"' in rest else None
            names = re.findall(r'"((?:[^"\\]|\\.)*)"', rest)
            bare = re.sub(r"(?<=\d)\s*[,，]\s*(?=-?\d)", " ", re.sub(r'\s*"(?:[^"\\]|\\.)*"?', " ", rest[:m.start()] if m else rest)).split()
            secs = float(m.group(1)) if m else 0.0
            need = 4 if verb == "align" else 2
            if bare and (eid := _elem_ref(bare[0])) is not None and need == 2:
                pts, bare = [self._element_center(eid, line)], bare[1:]
            else:
                if len(bare) < need:
                    raise DSLError(f'{verb} 需要位置：{verb} {"X1 Y1 X2 Y2" if need == 4 else "X Y"} "是什么" 秒：{line!r}')
                a, bare = _nums(bare[:need], need, line), bare[need:]
                pts = [self._pt(a[i], a[i + 1]) for i in range(0, need, 2)]
            if bare:
                secs = _nums(bare[:1], 1, line)[0]
            secs = max(0.5, min(CHASE_MOST_S, secs or CHASE_S))
            return mk(verb={"chase": "click", "align": "drag"}.get(verb, "move"), x=pts[0][0], y=pts[0][1], x2=pts[-1][0] if need == 4 else None, y2=pts[-1][1] if need == 4 else None,
                      direction="avoid" if verb == "avoid" else None, seconds=secs, label=names[0].strip() if names else "", text=names[1].strip() if len(names) > 1 else None)

        if verb == "drag":
            bent = toks.pop().lower() if len(toks) > 4 and toks[-1].lower() == "curve" else None
            n = len(toks) if 4 < len(toks) <= 2 * MAX_STROKE and len(toks) % 2 == 0 else 4
            a = _nums(toks, n, line)
            pts = tuple(self._pt(a[i], a[i + 1]) for i in range(0, n, 2))
            return mk(verb="drag", x=pts[0][0], y=pts[0][1], x2=pts[-1][0], y2=pts[-1][1], path=pts if n > 4 else (), direction=bent, label=label, text=onto or None)

        if verb in ("scroll", "press", "wait", "focus") and '"' in rest and (names := re.findall(r'"([^"]*)"?', rest)):      # 顺手把那一块、那个键的名字也写上了：不碍事，记下来
            bare = re.sub(r'\s*"[^"]*"?\s*', " ", rest).strip()
            if bare:
                rest, label, toks = bare, names[-1].strip()[:40], bare.split()
        if verb == "scroll":
            pt, eid = None, None
            toks = re.sub(r"(?<=\d)\s*[,，]\s*(?=-?\d)", " ", re.sub(r"(?<=\d)\s*(?:格|下|次|times?|lines?)$", "", rest)).split()
            if toks and _elem_ref(toks[0]) is not None:
                eid = _elem_ref(toks[0])
                pt, toks = self._element_center(eid, line), toks[1:]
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
            return mk(verb="scroll", x=pt[0] if pt else None, y=pt[1] if pt else None, element_id=eid,
                      direction=toks[0].lower(), amount=amount, label=label)

        if verb == "type":
            eid = None
            m = re.match(r"#(\d+)\s+", rest) or re.match(r'"#?(\d+)"\s+(?="[^"]*"$)', rest)      # 编号也加了引号：type "18" "你好"，不能连编号一起打进去
            if m:
                eid = int(m.group(1))
                rest = rest[m.end():]
            text = _unquote(rest)
            if eid is not None:
                x, y = self._element_center(eid, line)
                return mk(verb="type", text=text, element_id=eid, x=x, y=y)
            return mk(verb="type", text=text)

        if verb == "code":       # 整份代码：code "…" / code X Y "…" / code #N "…"
            m = re.match(rf'(?:#(\d+)|({_NUM})[\s,，]+({_NUM}))\s+(?=")', rest)
            body = rest[m.end():] if m else rest
            if not (len(body) >= 2 and body[0] == body[-1] == '"'):
                raise DSLError('整份代码写在一行里：换行写 \\n，引号写 \\"，前后各一个双引号')
            text = _unquote(body, code=True)
            if not text.strip():
                raise DSLError("code 后面要有代码")
            eid = int(m.group(1)) if m and m.group(1) else None
            x, y = (None, None) if m is None else self._element_center(eid, line) if eid is not None else self._pt(float(m.group(2)), float(m.group(3)))
            return mk(verb="code", x=x, y=y, element_id=eid, text=text, label="代码")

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
                have = len(self.scene.tabs if ref[0] == "T" else self.scene.windows) if self.scene is not None else 0
                kind = "标签页" if ref[0] == "T" else "窗口"
                raise DSLError(f"清单里没有 {ref}，" + (f"{kind}只有 {ref[0]}1 到 {ref[0]}{have}" if have else f"这次没有{kind}清单，别再用 {verb} {ref[0]}…，照着截图点") + f"：{line!r}")
            return mk(verb=verb, text=ref, label=item.name[:60])

        if verb in ("say", "think", "office"):
            return mk(verb=verb, text=_unquote(rest) if rest.startswith('"') else rest)

        if verb == "talk":      # 后面写的话不念，只用来看它是不是光说打算、没动手
            return mk(verb=verb, text=_unquote(rest) if rest.startswith('"') else rest)
        if verb == "watch":      # 接下来画面要传多密：fast 连着传，slow 隔一会儿传几张，off 只看截图
            how = rest.strip('" ').lower()
            if how not in ("fast", "slow", "off"):
                raise DSLError(f"watch 后面要写 fast、slow 或 off：{line!r}")
            return mk(verb="watch", text=how)
        if verb == "follow":      # 盯住这个东西，它怎么动都在本机跟着（follow.py）；不算动手
            if rest.strip('" ').lower() == "off":
                return mk(verb="watch", text="follow off")
            m = re.match(rf'(?:#(\d+)|({_NUM})[\s,，]+({_NUM}))\s*(?:"([^"]*)")?\s*(?:图\s*(\d+))?', rest)
            if not m:
                raise DSLError(f'follow 需要位置：follow X Y "是什么"：{line!r}')
            x, y = self._element_center(int(m.group(1)), line) if m.group(1) else self._pt(float(m.group(2)), float(m.group(3)))
            return mk(verb="watch", text="follow" + (f" {m.group(5)}" if m.group(5) else ""), x=x, y=y, label=(m.group(4) or "").strip()[:20])
        if verb == "listen":      # 听不听窗口里说什么：跟 watch 一样只改怎么看怎么听，不算动手
            how = rest.strip('" ').lower() or "on"
            if how not in ("on", "off"):
                raise DSLError(f"listen 后面要写 on 或 off：{line!r}")
            return mk(verb="watch", text=f"listen {how}")
        if verb == "look":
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
