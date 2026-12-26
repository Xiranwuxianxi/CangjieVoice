"""跨平台零大模型智能表单自动填写引擎（Windows UIA / macOS AX / Linux AT-SPI，100% 标准库洁净室实现）。

核心能力：
1. 口语填表解析（parse_form_utterance）：把“帮我填表：姓名张三，邮箱 a@b.com，电话 13800138000”解析成字段字典；
2. 中英文语义字段匹配（FIELD_SYNONYMS）：自动把“姓名↔Name/Full Name/联系人”“邮箱↔Email”“手机↔Phone/Mobile”等
   与前台窗口的无障碍控件表（ElementTable）精准配对；
3. 安全护航：自动跳过 `sensitive=True` 或名称含密码/验证码/银行卡等高敏词的输入框（永不静默填密码），
   生成的每条 DSL 仍由 DesktopRunner 全程走 SafetyGate 与 dry-run/drive 模式；
4. 可选本机常用资料卡（~/.agentvoice/profile.json 或 AV_PROFILE_PATH），支持“用我的资料填表”。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .protocol import ElementTable, Platform, UIElement

# 可编辑输入控件角色集合（对齐 protocol.py / uia.py / macos.py / linux.py 统一角色词表）
EDITABLE_ROLES = frozenset({"edit", "input", "text", "textarea", "combobox", "search", "spinbutton"})
SUBMIT_ROLES = frozenset({"button", "menuitem", "link"})

# 敏感输入框关键词：即使控件没标 ES_PASSWORD，也不允许自动静默填写
_SENSITIVE_FIELD_RE = re.compile(
    r"密码|口令|验证码|校验码|动态码|短信码|银行卡|卡号|cvv|cvc|password|passwd|passcode|(?<![a-z])(?:pin|otp|secret|token|ssn)(?![a-z])",      # 短的要整个词：shipping 里也有 pin
    re.I,
)

# 语义同义词组：同一组内的中英文字段名与控件标签可互相匹配
FIELD_SYNONYMS: Tuple[Tuple[str, ...], ...] = (
    ("姓名", "名字", "真实姓名", "全名", "联系人", "称呼", "name", "fullname", "yourname", "contactname", "realname"),
    ("姓", "姓氏", "lastname", "surname", "familyname"),
    ("名", "firstname", "givenname"),
    ("用户名", "账号", "登录名", "昵称", "username", "account", "nickname", "handle", "userid"),
    ("邮箱", "电子邮箱", "邮件", "电邮", "email", "mail", "emailaddress"),
    ("手机", "手机号", "手机号码", "电话", "电话号码", "联系电话", "联系方式", "phone", "mobile", "tel", "telephone", "phonenumber"),
    ("公司", "单位", "企业", "机构", "组织", "company", "organization", "org", "employer", "workplace"),
    ("部门", "团队", "department", "dept", "team"),
    ("职位", "岗位", "头衔", "职务", "title", "jobtitle", "position", "role"),
    ("地址", "详细地址", "住址", "收货地址", "联系地址", "address", "street", "streetaddress"),
    ("城市", "所在城市", "市", "city", "town"),
    ("省份", "省", "州", "province", "state", "region"),
    ("国家", "国家地区", "country"),
    ("邮编", "邮政编码", "zip", "zipcode", "postal", "postalcode"),
    ("学校", "院校", "毕业院校", "大学", "school", "university", "college"),
    ("专业", "学科", "major", "fieldofstudy"),
    ("学历", "学位", "degree", "education"),
    ("网址", "网站", "主页", "链接", "website", "url", "homepage", "site"),
    ("微信", "微信号", "wechat", "weixin"),
    ("qq", "qq号"),
    ("标题", "主题", "subject", "heading", "topic"),
    ("搜索", "查找", "关键词", "search", "query", "keyword"),
    ("备注", "留言", "说明", "简介", "描述", "内容", "正文", "消息", "note", "notes", "comment", "message", "description", "bio", "remark", "details"),
)

_SUBMIT_LABELS = ("提交", "submit", "注册", "报名", "signup", "register", "createaccount", "发送", "send", "保存", "save", "确定", "确认", "confirm", "下一步", "next", "登录", "signin", "login", "ok")

_FORM_TRIGGER_RE = re.compile(
    r"^(?:请|麻烦|帮我|给我|你)?\s*(?:填写表单|填表单|填一下表|填个表|填表|自动填表|填入表单|fill\s+(?:in\s+|out\s+)?(?:the\s+)?form)\s*[:：,\s]*(.*)$",
    re.I,
)
_PROFILE_TRIGGER_RE = re.compile(
    r"^(?:请|麻烦|帮我|给我)?\s*(?:用我的资料|用个人资料|用常用资料|按我的信息|自动)\s*(?:填表|填写表单|填一下)(?:并提交)?$",
    re.I,
)


def _norm(s: str) -> str:
    return re.sub(r"[\s_\-:：*＊()（）\[\]【】\"'“”.,，。?!！？/\\]+", "", (s or "").strip().lower())


def _synonym_group(norm_key: str) -> Optional[int]:
    if not norm_key:
        return None
    for idx, grp in enumerate(FIELD_SYNONYMS):
        for term in grp:
            if norm_key == term:
                return idx
    for idx, grp in enumerate(FIELD_SYNONYMS):
        for term in grp:
            if len(term) >= 2 and (term in norm_key or (len(norm_key) >= 2 and norm_key in term)):
                return idx
    return None


def is_sensitive_field(name: str, element: Optional[UIElement] = None) -> bool:
    if element is not None and element.sensitive:
        return True
    return bool(_SENSITIVE_FIELD_RE.search(name or "")) or bool(element and _SENSITIVE_FIELD_RE.search(element.name or ""))


def parse_form_utterance(text: str) -> Optional[Dict[str, str]]:
    """解析口语填表指令为 {字段名: 值}；不是填表指令或提不出字段则返回 None。

    支持格式：
    - 帮我填表：姓名张三，邮箱 a@b.com，电话 13800138000
    - 填表 姓名=张三 邮箱=a@b.com
    - 填写表单：姓名：张三；公司：白泽科技
    - fill form name=Alice, email=alice@example.com
    """
    raw = (text or "").strip()
    m = _FORM_TRIGGER_RE.match(raw)
    if not m:
        return None
    body = m.group(1).strip()
    if not body:
        return None
    # 按中英文逗号、分号、顿号、换行拆分；若无分隔符则按空格+键值对拆分
    chunks = [c.strip() for c in re.split(r"[，,；;、\n]+", body) if c.strip()]
    if len(chunks) == 1 and re.search(r"\s+\S+\s*[:：=]", chunks[0]):
        chunks = [c.strip() for c in re.split(r"\s+(?=[^\s:=：]+\s*[:：=])", chunks[0]) if c.strip()]

    known_terms = sorted({t for grp in FIELD_SYNONYMS for t in grp}, key=len, reverse=True)
    fields: Dict[str, str] = {}
    for ch in chunks:
        kv = re.match(r"^([^:=：=]{1,24}?)\s*[:：=]\s*(.+)$", ch)
        if not kv:
            kv = re.match(r"^([^:=：=\s]{1,16})\s+(.+)$", ch)
        if kv:
            k, v = kv.group(1).strip(), kv.group(2).strip().strip("。.!！")
            if k and v:
                fields[k] = v
                continue
        # 无分隔符的中文紧连写法，如“姓名张三”“公司白泽科技”“邮箱a@b.com”
        low = ch.lower()
        for term in known_terms:
            if len(term) >= 2 and low.startswith(term) and len(ch) > len(term):
                rest = ch[len(term):].lstrip("是为：:= ").rstrip("。.!！")
                if rest:
                    fields[ch[:len(term)]] = rest
                    break
    return fields or None


def wants_profile_fill(text: str) -> bool:
    return bool(_PROFILE_TRIGGER_RE.match((text or "").strip()))


def default_profile_path(env=None) -> Path:
    env = os.environ if env is None else env
    if env.get("AV_PROFILE_PATH"):
        return Path(env["AV_PROFILE_PATH"]).expanduser()
    return Path.home() / ".agentvoice" / "profile.json"


def load_profile(path: Optional[Path] = None, env=None) -> Dict[str, str]:
    """读取用户可选的本机常用表单资料卡（JSON 对象），过滤敏感字段键名。"""
    p = Path(path) if path is not None else default_profile_path(env)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k).strip()
        if not ks or v is None or is_sensitive_field(ks):
            continue
        vs = str(v).strip()
        if vs:
            out[ks] = vs
    return out


@dataclass
class FieldMatch:
    field_name: str
    value: str
    element_id: int
    element_name: str
    score: float


@dataclass
class FormPlan:
    dsl: List[str] = field(default_factory=list)
    matched: List[FieldMatch] = field(default_factory=list)
    unmatched: List[str] = field(default_factory=list)
    skipped_sensitive: List[str] = field(default_factory=list)
    submit_element_id: Optional[int] = None

    def to_dict(self) -> dict:
        return {
            "matched": [{"field": m.field_name, "element_id": m.element_id, "element_name": m.element_name, "score": m.score}
                        for m in self.matched],
            "unmatched": list(self.unmatched),
            "skipped_sensitive": list(self.skipped_sensitive),
            "submit_element_id": self.submit_element_id,
            "dsl": list(self.dsl),
        }


def _match_score(field_name: str, elem: UIElement) -> float:
    fk = _norm(field_name)
    ek = _norm(elem.name)
    if not fk or not ek:
        return 0.0
    if fk == ek:
        return 1.0
    fg, eg = _synonym_group(fk), _synonym_group(ek)
    if fg is not None and fg == eg:
        return 0.92
    if len(fk) >= 2 and (fk in ek or ek in fk):
        return 0.8
    return 0.0


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def submit_button(elements) -> Optional[UIElement]:
    """提交这张表的按钮。按钮排在链接前面，“提交”排在“下一步”“登录”前面：页头常有个“登录”链接。"""
    best = None
    for el in elements:
        role, ek = (el.role or "").lower(), _norm(el.name)
        if role not in SUBMIT_ROLES or not el.enabled or len(ek) > 24:
            continue
        for i, lbl in enumerate(_SUBMIT_LABELS):
            if ek == lbl or (ek.startswith(lbl) if lbl.isascii() and len(lbl) > 2 else not lbl.isascii() and lbl in ek):      # “Cookies”里也有 ok
                rank = (role != "button", i)
                if best is None or rank < best[0]:
                    best = (rank, el)
                break
    return best[1] if best else None


def plan_form_fill(elements: ElementTable, fields: Dict[str, str], platform: Platform = None,
                   clear_first: bool = True, submit: bool = False) -> FormPlan:
    """把字段字典与当前无障碍控件表匹配，生成标准安全 DSL（不直接执行，由 DesktopRunner 过 SafetyGate）。"""
    plat = Platform.parse(platform) if platform else Platform.current()
    mod = plat.primary_modifier
    plan = FormPlan()

    editable = [e for e in elements if e.is_input or (e.role or "").lower() in EDITABLE_ROLES or not e.role]
    used_ids: set = set()

    for fname, raw_val in fields.items():
        val = str(raw_val or "").strip()
        if not val:
            continue
        if is_sensitive_field(fname):
            plan.skipped_sensitive.append(fname)
            continue

        best: Optional[Tuple[float, UIElement]] = None
        for el in editable:
            if el.id in used_ids:
                continue
            sc = _match_score(fname, el)
            if sc > 0 and (best is None or sc > best[0]):
                best = (sc, el)

        if best is None:
            plan.unmatched.append(fname)
            continue
        sc, el = best
        if is_sensitive_field(fname, el):
            plan.skipped_sensitive.append(fname)
            continue
        used_ids.add(el.id)
        plan.matched.append(FieldMatch(fname, val, el.id, el.name, sc))
        plan.dsl.append(f"click #{el.id}")
        if clear_first:
            plan.dsl.append(f"press {mod}+a")
            plan.dsl.append("press backspace")
        plan.dsl.append(f"type {_q(val)}")

    if submit and plan.matched and (el := submit_button(elements)) is not None:
        plan.submit_element_id = el.id
        plan.dsl.append(f"click #{el.id}")

    return plan
