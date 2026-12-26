"""听懂他在填表：眼前有哪几个框 + 他说的一句话 → 哪一栏写什么（纯标准库，不联网，不动手，一句不到一毫秒）。

- boxes_of：把控件表理成“这张表有哪几栏”；浏览器地址栏、搜索框、聊天框、代码框不算；
- understand：“名字叫夕阳”“邮箱是 abc 艾特 qq 点 com”“把名字改成李雷”“重写”“X I N”“勾上同意”→ 一串要做的步骤；不是在填表回 None；
- Memo：刚填的是哪一栏、在等他答哪一栏。“重写”“不对，是李雷”、光说一个值，都靠它；
- question / read_answer：本机对不全时问模型一小句，只发文字。
动手、读回来核对在 runner._form_do。密码、验证码、付款的一律不写、不念，只把光标放过去。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .forms import EDITABLE_ROLES, is_sensitive_field
from .protocol import ElementTable, UIElement

LIVE_S = 300.0        # 填完一栏以后，多久之内还记得这张表
ANSWER_S = 120.0      # 问了“邮箱填什么”，多久之内他光说一个值算是在答
MAX_SAID = 400

# ---------------------------------------------------------------- 每一栏是问什么的

# 种类: (跟他说话时叫什么, 中文写法, 英文写法)
KINDS: Dict[str, Tuple[str, str, str]] = {
    "name": ("名字", "姓名 名字 全名 真名 真实姓名 名称 联系人 申请人 报名人 参赛者 称呼 中文名 英文名", "name|full name|your name|real name|contact name|contact person|fullname"),
    "surname": ("姓", "姓氏", "last name|surname|family name|lastname"),
    "given": ("名", "", "first name|given name|firstname|forename"),
    "user": ("用户名", "用户名 用户名字 用户名称 用户昵称 账号 帐号 账户 帐户 账户名 登录名 登陆名 昵称 网名 用户id", "username|user name|user id|userid|login|login name|login id|account|account name|nickname|nick name|screen name|display name|handle"),
    "email": ("邮箱", "邮箱 电子邮箱 邮箱地址 电子邮箱地址 电子邮件 电子邮件地址 邮件地址 电邮 邮件 邮箱号", "email|e mail|email address|e mail address|mail"),
    "phone": ("电话", "手机 手机号 手机号码 电话 电话号 电话号码 联系电话 联系方式 座机 固话 移动电话", "phone|phone number|mobile|mobile number|mobile phone|cell phone|cell|telephone|tel|contact number|telephone number"),
    "company": ("公司", "公司 公司名 公司名称 单位 单位名称 工作单位 企业 企业名称 机构 机构名称 组织 所在公司 就职公司", "company|company name|organization|organisation|employer|workplace|business name"),
    "dept": ("部门", "部门 所在部门 科室", "department|dept|team"),
    "job": ("职位", "职位 岗位 头衔 职务 职称 应聘职位 应聘岗位 期望职位 求职意向 职业", "job title|position|occupation|role|job"),
    "address": ("地址", "地址 详细地址 住址 收货地址 收件地址 联系地址 家庭地址 家庭住址 居住地 居住地址 现居地 现住址 通讯地址 街道 街道地址", "address|street|street address|address line 1|home address|mailing address|shipping address|delivery address"),
    "city": ("城市", "城市 所在城市 居住城市", "city|town"),
    "province": ("省份", "省份 所在省份", "province|state|region"),
    "district": ("区县", "区县 所在区县", "district|county"),
    "country": ("国家", "国家 国籍 国家地区", "country|nationality|country region"),
    "zip": ("邮编", "邮编 邮政编码", "zip|zip code|zipcode|postal code|postcode"),
    "school": ("学校", "学校 院校 毕业院校 毕业学校 大学 学校名称 就读学校", "school|university|college|institution"),
    "major": ("专业", "专业 所学专业 学科", "major|field of study"),
    "degree": ("学历", "学历 学位 最高学历", "degree|education|education level"),
    "grade": ("班级", "班级 年级", "grade|class"),
    "sid": ("学号", "学号 工号 编号", "student id|employee id"),
    "website": ("网址", "网址 网站 主页 个人主页 个人网站 链接 博客", "website|url|homepage|home page|site|link|web site|blog"),
    "wechat": ("微信", "微信 微信号 微信账号", "wechat|wechat id|weixin"),
    "qq": ("QQ", "qq号 qq号码 扣扣", "qq"),
    "title": ("标题", "标题 主题 题目", "subject|title|topic|headline"),
    "to": ("收件人", "收件人 收货人 签收人 抄送", "to|cc|recipient|recipients"),
    "birthday": ("生日", "生日 出生日期 出生年月 出生年月日 出生时间", "birthday|date of birth|birth date|birthdate|dob"),
    "date": ("日期", "日期 入职日期 到岗日期 预约日期 开始日期 结束日期 入住日期 离店日期 到岗时间 入职时间", "date|start date|end date|check in|check out"),
    "time": ("时间", "时间 预约时间", "time"),
    "age": ("年龄", "年龄 年纪 岁数", "age"),
    "gender": ("性别", "性别", "gender|sex"),
    "count": ("人数", "人数 数量 件数 随行人数", "quantity|qty|number of guests|number of people|guests"),
    "salary": ("薪资", "薪资 期望薪资 期望薪水 薪水 月薪 工资", "salary|expected salary"),
    "idno": ("证件号", "身份证 身份证号 身份证号码 证件号 证件号码 护照号 护照号码", "id number|passport number"),
    "nation": ("民族", "民族", "ethnicity"),
    "native": ("籍贯", "籍贯 户籍", "hometown"),
    "hobby": ("爱好", "爱好 兴趣 兴趣爱好 特长", "hobby|hobbies|interests"),
    "note": ("备注", "备注 留言 说明 简介 描述 内容 正文 自我介绍 个人简介 个人介绍 意见 建议 反馈 理由 原因 申请理由 工作经历 工作经验 项目经历 教育经历 补充说明 自我评价 签名 个性签名",
             "note|notes|comment|comments|message|description|bio|remark|remarks|details|feedback|suggestion|suggestions|about you|about me|cover letter|additional information|reason|summary"),
    "password": ("密码", "密码 口令 登录密码 支付密码", "password|passcode|passwd|pass word|pin"),
    "code": ("验证码", "验证码 校验码 动态码 短信验证码 图形验证码", "verification code|captcha|otp|one time code"),
    "pay": ("卡号", "银行卡 银行卡号 卡号 信用卡 信用卡号 有效期 安全码 持卡人", "card number|credit card|cvv|cvc|security code|expiry|expiry date|expiration date|cardholder name|name on card"),
}
SECRET = frozenset({"password", "code", "pay"})
_SECRET_NAME = re.compile(r"信用卡|安全码|持卡人|card ?holder|name on card|card number|security code|expir(?:y|ation)", re.I)
_PROSE = frozenset({"note"})                                       # 一整段话：逗号、别的栏的名字都可能是内容
_LONG = frozenset({"note", "address", "company", "school", "title", "job"})      # 里面常常带着别的栏的名字（“大学城”“城市广场”）
_SHAPED = frozenset({"email", "phone", "birthday", "date", "age", "gender", "zip", "qq", "count", "idno"})      # 看样子就知道对不对
_CHOICE = frozenset({"gender", "degree", "province", "city", "district", "country", "nation", "count", "time", "grade"})
# 他说的那栏页面上没有，就看这几种
_NEXT_BEST = {"name": ("user", "to"), "user": ("name", "email", "phone"), "address": ("city",), "city": ("address",), "birthday": ("date",),
              "email": ("user",), "phone": ("user",), "job": ("title",), "surname": ("name",), "given": ("name",)}
_LOGIN = re.compile(r"账[号户]|帐[号户]|登[录陆]|account|login|sign ?in", re.I)

_HAN = "\u4e00-\u9fff"
_TERMS: Dict[str, str] = {}
for _k, (_say, _zh, _en) in KINDS.items():
    for _t in [*_zh.split(), *_en.split("|")]:
        _TERMS.setdefault(_t, _k)


def _any(words: Iterable[str]) -> str:
    out = []
    for w in sorted(words, key=len, reverse=True):
        body = re.escape(w).replace(r"\ ", r"[ _-]?")
        out.append(rf"(?<![a-z]){body}(?![a-z])" if re.match(r"[a-z]", w) else body)
    return "|".join(out)


_TERM = re.compile(_any(_TERMS), re.I)
_ONE = {"姓": "surname", "名": "given", "省": "province", "市": "city", "区": "district"}      # 单字的：页面上真有这一栏才认


def _kind_of(term: str) -> str:
    t = re.sub(r"[\s_-]+", " ", term.lower())
    return _TERMS.get(t) or next((k for w, k in _TERMS.items() if w.replace(" ", "") == t.replace(" ", "")), "")


def norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", str(s or "")).lower()


# ---------------------------------------------------------------- 眼前这张表

_FLUFF = re.compile(r"请(?:正确|如实|先)?(?:输入|填写|填入|选择|输|填)|输入(?=.)|填写(?=.)|您的?|你的?|[（(](?:必填|选填|可选|非必填|required|optional)[)）]|必填项?|选填|非必填|"
                    r"\b(?:please\s+)?(?:enter|type|fill in|input|select|choose)\b(?:\s+(?:your|a|an|the))?|\byour\b|\brequired\b|\boptional\b|[*＊:：]", re.I)
_OPTIONAL = re.compile(r"选填|可选|非必填|optional", re.I)
_NOT_A_BOX = re.compile(
    r"地址和搜索|地址栏|搜索或输入|输入网址|在此页面中?查找|address and search|address bar|enter address|search or (?:type|enter)|omnibox|find in page|"
    r"搜索|搜一下|查找|\bsearch\b|"
    r"输入消息|发消息|发送消息|发一条|写评论|发(?:表)?评论|说点什么|弹幕|问点什么|有问题.{0,4}问|给.{1,12}发|send a message|type a message|message (?:chatgpt|claude|gemini)|ask anything|write a (?:reply|comment)|"
    r"editor content|code editor|代码|screen reader|terminal|控制台", re.I)
# 写文章、写代码、聊天、命令行：在这些里头说“标题改成……”不是在填表
_PAPERS = re.compile(r"winword|microsoft word|powerpnt|powerpoint|^excel|microsoft excel|^et(?:\.exe)?$|^wpp?(?:\.exe)?$|^wps|soffice|libreoffice|^pages|^numbers|^keynote|notepad|textedit|文本编辑|"
                     r"^notes|备忘录|stickies|gedit|texteditor|kate$|kwrite|wordpad|^code(?:\.exe)?$|visual studio|cursor(?:\.exe)?$|pycharm|idea|webstorm|xcode|sublime|terminal|终端|iterm|powershell|^cmd|konsole|"
                     r"weixin|wechat|微信|wxwork|企业微信|^qq(?:\.exe)?$|^tim(?:\.exe)?$|dingtalk|钉钉|feishu|飞书|lark|telegram|slack|discord|whatsapp|explorer\.exe|^finder|访达|nautilus", re.I)
_PAPER_TITLE = re.compile(r"(?:语雀|石墨文档|腾讯文档|飞书云?文档|google (?:docs|sheets|slides)|notion|overleaf)", re.I)
_CONFIRM = re.compile(r"确认|再次|重复|再输|confirm|again|repeat|re-?type|re-?enter|verify", re.I)
_AGREE_BOX = re.compile(r"同意|条款|协议|隐私|agree|terms|privacy|policy", re.I)


@dataclass
class Box:
    el: UIElement
    type: str = "text"                # text / pick（下拉）/ radio（几选一）/ check / secret（人自己打）
    name: str = ""                    # 去掉“请输入”“*”以后的名字
    kinds: Tuple[str, ...] = ()
    qual: str = ""                    # “备用手机”里的“备用”
    say: str = ""                     # 跟他说话时怎么叫
    options: List[UIElement] = field(default_factory=list)
    key: Tuple[str, str, int] = ("", "", 0)      # 换一次控件表编号就变：靠它认出还是那一栏
    optional: bool = False

    @property
    def kind(self) -> str:
        return self.kinds[0] if self.kinds else ""


def fillable(process: str, title: str) -> bool:
    return not _PAPERS.search(process or "") and not _PAPER_TITLE.search(title or "")


@lru_cache(maxsize=512)
def _read_name(raw: str) -> Tuple[str, Tuple[str, ...], str]:
    """框的名字 →（干净的名字, 哪几种, 限定词）。“联系人电话”是电话，“手机号/邮箱”两样都行。"""
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(raw or "")).replace("\n", " ")
    s = re.sub(r"\s{2,}", " ", _FLUFF.sub(" ", s)).strip(" ，,。.;；-_—!！?？")
    kinds, qual = [], ""
    parts = [p for p in re.split(r"\s*[/／、|]\s*|或者?|\bor\b", s) if p.strip()]
    for p in parts:
        hits = list(_TERM.finditer(p))
        if hits:
            # 中文的中心词在后面（公司地址是地址）；英文 “Name of school” 也是。“of / for”前面的才是问什么：Date of … 已经整个收在词表里
            m = hits[-1]
            kinds.append(_kind_of(m[0]))
            qual = qual or norm(p[:m.start()] + p[m.end():])
        elif norm(p) in _ONE:
            kinds.append(_ONE[norm(p)])
    return s, tuple(dict.fromkeys(kinds)), qual if len(parts) == 1 else ""


def _rows(els: List[UIElement]) -> List[UIElement]:
    """从上到下、从左到右。同一行的框高低差几个点也算一行。"""
    out: List[List[UIElement]] = []
    for e in sorted(els, key=lambda e: e.center[1]):
        if out and abs(e.center[1] - out[-1][0].center[1]) <= max(8, 0.5 * min(e.bounds[3], out[-1][0].bounds[3])):
            out[-1].append(e)
        else:
            out.append([e])
    return [e for row in out for e in sorted(row, key=lambda e: e.bounds[0])]


def boxes_of(elements: ElementTable) -> List[Box]:
    out: List[Box] = []
    masked = list(getattr(elements, "masked", ()))
    secret = {id(e) for e in masked}
    for e in _rows([e for e in [*elements, *masked] if e.enabled and not e.where and e.bounds[2] > 0 and e.bounds[3] > 0]):
        role = (e.role or "").lower()
        if role in ("radio", "checkbox"):
            if not e.name.strip():
                continue
            if role == "checkbox":
                name, kinds, qual = _read_name(e.name)
                out.append(Box(e, "check", name, (), qual))
                continue
            last = next((b for b in reversed(out) if b.type == "radio"), None)
            near = last is not None and (abs(last.options[-1].center[1] - e.center[1]) <= 12 or abs(last.options[-1].bounds[0] - e.bounds[0]) <= 12 and e.bounds[1] - last.options[-1].bounds[1] <= 60)
            if last is not None and (last.el.group == e.group if e.group or last.el.group else near):
                last.options.append(e)
                continue
            name, kinds, qual = _read_name(e.group)
            out.append(Box(e, "radio", name, kinds, qual, options=[e]))
            continue
        if not (e.is_input or role in EDITABLE_ROLES):
            continue
        if role in ("search", "searchbox") or _NOT_A_BOX.search(e.name or ""):
            continue
        name, kinds, qual = _read_name(e.name)
        hidden = id(e) in secret or is_sensitive_field(e.name) or bool(_SECRET_NAME.search(e.name or "")) or any(k in SECRET for k in kinds)
        pick = role == "combobox" and not (kinds and kinds[0] not in _CHOICE and kinds[0] in ("name", "user", "email", "phone", "address", "company", "school", "website", "title", "note", "to"))
        out.append(Box(e, "secret" if hidden else "pick" if pick else "text", name, kinds, qual, optional=bool(_OPTIONAL.search(e.name or ""))))
    seen: Dict[Tuple[str, str], int] = {}
    for i, b in enumerate(out):
        if b.type == "radio" and not b.kinds and {_same_word(o.name) for o in b.options} & {"男", "女"}:
            b.kinds = ("gender",)
        k = (b.type, norm(b.name))
        seen[k] = seen.get(k, 0) + 1
        b.key = (*k, seen[k])
        own = re.search(rf"[{_HAN}]", b.name) and len(b.name) <= 10
        b.say = b.name if own else KINDS[b.kind][0] if b.kind else b.name[:18] if b.name else f"第{i + 1}个框"
        if b.type == "secret" and not own and b.kind not in SECRET:
            b.say = "密码" if not b.name else b.name[:18]
        if not own and b.kind and _CONFIRM.search(b.name):
            b.say = "确认" + b.say
    count: Dict[str, int] = {}
    for b in out:
        count[b.say] = count.get(b.say, 0) + 1
    for i, b in enumerate(out):
        if count[b.say] > 1:      # 两栏叫法一样，说出来分不清：念它自己的名字
            b.say = b.name[:18] if b.name and sum(x.name == b.name for x in out) == 1 else f"第{i + 1}个框"
    return out


# ---------------------------------------------------------------- 他说的值写成什么样

_D = {**dict(zip("零〇洞幺一二两三四五六七八九", "00011223456789")), "O": "0"}
_DH = "零〇洞幺一二两三四五六七八九"
_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_TAIL = re.compile(r"(?:[\s，,。.!！~～]|就可以了?|就行了?|就好了?|谢谢你?|吧|啊|呀|哦|呗|哈)+$")
_QUOTES = "“”\"'「」『』《》"


def _digits(s: str) -> str:
    s = re.sub(rf"([两二三四五六])个([{_DH}\d])", lambda m: _D.get(m[2], m[2]) * int(_D[m[1]]), s)
    return "".join(_D.get(c, c) for c in s)


def number(s: str) -> Optional[int]:
    s = s.strip()
    if re.fullmatch(r"\d+", s):
        return int(s)
    if s and all(c in _DH for c in s):
        return int("".join(_D[c] for c in s))
    if not s or not re.fullmatch(rf"[{_DH}十百千万\d]+", s):
        return None
    total = part = digit = 0
    last = 1
    for c in s:
        if c == "万":
            total, part, digit, last = (total + part + digit) * 10000, 0, 0, 10000
        elif c in _UNITS:
            part += (digit or 1) * _UNITS[c]
            digit, last = 0, _UNITS[c]
        elif c in "零〇":
            last = 1
        else:
            digit = int(_D.get(c, c)) + (digit * 10 if c.isdigit() else 0)
    return total + part + digit * (last // 10 if last >= 100 and digit and s[-1] in _DH else 1)      # “一万五”是 15000


_SPOKEN = ((r"艾特|爱特|圈[aA]|小老鼠|\bat\b|＠", "@"), (r"下划线|底线", "_"), (r"中划线|横杠|横线|减号|短横|杠", "-"), (r"[点典。．]|\bdot\b", "."), (r"斜杠", "/"), (r"冒号", ":"), (r"加号", "+"),
           (r"康姆|抗姆|空姆", "com"))
_MAILS = {"qq": "qq.com", "163": "163.com", "126": "126.com", "gmail": "gmail.com", "谷歌": "gmail.com", "outlook": "outlook.com", "hotmail": "hotmail.com", "foxmail": "foxmail.com",
          "sina": "sina.com", "新浪": "sina.com", "icloud": "icloud.com", "网易": "163.com"}


def _symbols(s: str) -> str:
    for pat, to in _SPOKEN:
        s = re.sub(rf"\s*(?:{pat})\s*", to, s, flags=re.I)
    return s


_CASE = r"(?:全部?|都|统一)?(?:是|用)?(?P<case>大写|小写)(?:的|字母)*"
_LETTER_RUN = re.compile(rf"(?:(?:大写|小写)的?|字母|英文|两个|双|[A-Za-z]|[{_DH}\d]|下划线|横杠|减号|点|[\s.,，、。·-])+")


def spelled(text: str) -> str:
    """一个字母一个字母念的 → 连起来的词。“X I N”→ XIN，“大写 X 小写 i n”→ Xin。不是在念字母就回空串。"""
    s = str(text or "").strip().strip(_QUOTES)
    case = ""
    m = re.search(rf"[\s，,、]*(?:(?P<first>首字母)大写|{_CASE})$", s)
    if m and re.search(r"[A-Za-z]", s[:m.start()]):
        case, s = "first" if m["first"] else m["case"], s[:m.start()]
    s = s.rstrip(" ，,。.!！")
    if not s or not _LETTER_RUN.fullmatch(s) or not re.search(r"[A-Za-z]", s):
        return ""
    words = re.findall(r"[A-Za-z]+", s)
    apart = all(len(w) == 1 for w in words)
    if not apart and not (len(words) == 1 and words[0].isupper() and len(words[0]) <= 12) and not all(w.isupper() or len(w) == 1 for w in words):
        return ""
    out, now, twice = [], "", 1
    for t in re.findall(rf"大写|小写|两个|双|下划线|横杠|减号|点|[A-Za-z]|[{_DH}\d]", s):
        if t in ("大写", "小写"):
            now = t
        elif t in ("两个", "双"):
            twice = 2
        else:
            t = {"下划线": "_", "横杠": "-", "减号": "-", "点": "."}.get(t, _D.get(t, t) if t != "O" else t)
            out.append((t.upper() if now == "大写" else t.lower() if now == "小写" else t) * twice)
            twice = 1
            if now == "大写" and apart and "小写" not in s:
                now = ""      # “大写 X i n”：只管后面那一个
    word = "".join(out)
    return word.upper() if case == "大写" else word.lower() if case == "小写" else word[:1].upper() + word[1:].lower() if case == "first" else word


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.A)
_REL = {"今天": 0, "明天": 1, "后天": 2, "昨天": -1}
_YMD = re.compile(rf"(?:(?P<y>\d{{4}}|\d{{2}}|[{_DH}]{{2,4}})\s*(?:年|[-/.])\s*)?(?P<m>\d{{1,2}}|[{_DH}十]{{1,3}})\s*(?:月份?|[-/.])\s*(?:(?P<d>\d{{1,2}}|[{_DH}十]{{1,3}})\s*[日号]?)?")


def _date(s: str, kind: str, hint: str) -> str:
    now = time.localtime()
    if s in _REL:
        now = time.localtime(time.time() + 86400 * _REL[s])
        y, m, d = now.tm_year, now.tm_mon, now.tm_mday
    else:
        if re.fullmatch(r"\d{8}", s):
            s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
        got = _YMD.fullmatch(s.replace(" ", ""))
        if not got:
            return ""
        y, m, d = number(got["y"]) if got["y"] else 0, number(got["m"]) or 0, number(got["d"]) if got["d"] else 0
        if y and y < 100:
            y += 1900 if y > now.tm_year % 100 else 2000
        if not y:
            if kind == "birthday" or not d:
                return ""      # 生日少了年份：不替他猜
            y = now.tm_year + ((m, d) < (now.tm_mon, now.tm_mday))
        if not 1 <= m <= 12 or not 0 <= (d or 0) <= 31:
            return ""
    h = hint.lower()
    if not d:
        return f"{m:02d}/{y}" if re.search(r"mm\s*/\s*yyyy", h) else f"{y}-{m:02d}"
    if re.search(r"mm\s*/\s*dd\s*/\s*yyyy", h):
        return f"{m:02d}/{d:02d}/{y}"
    if re.search(r"dd\s*/\s*mm\s*/\s*yyyy", h):
        return f"{d:02d}/{m:02d}/{y}"
    if re.search(r"yyyy\s*/\s*mm", h):
        return f"{y}/{m:02d}/{d:02d}"
    return f"{y}-{m:02d}-{d:02d}"


_WHICH_CHAR = re.compile(rf"(?:[{_HAN}]是)?([{_HAN}]{{1,5}})的([{_HAN}]{{1,3}})(?:字)?")


def _by_words(s: str) -> str:
    """“夕阳的夕，太阳的阳”→ 夕阳。整句都是这样说字的才算。"""
    parts = [p for p in re.split(r"[，,、。\s]+", s) if p]
    got = [_WHICH_CHAR.fullmatch(p) for p in parts]
    return "".join(m[2] for m in got) if len(got) >= 2 and all(got) and all(len(m[2]) == 1 and m[2] in m[1] for m in got) else ""


def tidy(kind: str, raw: str, hint: str = "") -> Tuple[str, str]:
    """→（写进框里的样子, 不成的话该问他的那句）。两个都空 = 这不像是这一栏的内容。"""
    s = str(raw or "").strip().strip(_QUOTES)
    if kind in _PROSE:
        return s.strip(" ，,"), ""
    s = _TAIL.sub("", s).strip().strip(_QUOTES).strip(" ，,：:")
    if not s:
        return "", ""
    if kind == "email":
        t = _symbols(s)
        t = re.sub(r"(?:的)?(?:邮箱|信箱)$", "", t)
        user, at, host = t.partition("@")
        host = _digits(host.replace(" ", "")).strip("，,").lower()
        host = _MAILS.get(host, host)
        t = _digits(re.sub(r"[\s，,、]+", "", user)).lower() + at + host
        if _EMAIL.fullmatch(t):
            return t, ""
        if at:
            return "", "邮箱没听全，从头到尾再说一遍？"
        return "", "邮箱里没听到 @，整个再说一遍？" if re.fullmatch(r"[A-Za-z0-9._-]{3,}", t) else ""
    if kind in ("phone", "zip", "qq", "idno"):
        t = re.sub(r"[\s，,、.。()（）]+", "", _digits(re.sub(r"^加|\s*加(?=8|八)", "+", s)))
        t = re.sub(r"(?<=\d)[-—](?=\d)", "-", t)
        short, most = {"phone": (5, 20), "zip": (4, 10), "qq": (5, 12), "idno": (6, 20)}[kind]
        if re.fullmatch(r"\+?\d[\d-]*[Xx]?" if kind != "idno" else r"[A-Za-z]?\d+[Xx]?", t):
            return (t.upper() if kind == "idno" else t, "") if short <= len(t) <= most else ("", f"{KINDS[kind][0]}没听全，再说一遍？")
        return "", ""
    if kind in ("birthday", "date"):
        t = _date(re.sub(r"(?:出生|生日|生的?|那天)$", "", s), kind, hint)
        return t, "" if t else "是哪年哪月哪日？" if re.search(r"月", s) else ""
    if kind == "age":
        n = number(re.sub(r"(?:周?岁|了)+$", "", re.sub(r"^今年", "", s)).strip())
        return (str(n), "") if n is not None and 0 < n < 130 else ("", "")
    if kind == "count":
        n = number(re.sub(r"[个位人件份名张]+$", "", s))
        return (str(n), "") if n is not None else ("", "")
    if kind == "gender":
        g = _same_word(s)
        return (g, "") if g in ("男", "女") else ("", "")
    if kind == "salary":
        n = number(re.sub(r"(?:块钱?|元)$", "", s))
        return (str(n) if n is not None else s), ""
    if kind == "website":
        t = _symbols(s)
        return re.sub(r"\s+", "", t), ""
    if (word := _by_words(s)):
        return word, ""
    m = re.match(rf"^(.+?)[，,。\s]+(.+)$", s)
    if m and kind in ("name", "user", "given", "surname") and (word := _by_words(m[2])) and len(word) == len(m[1]):      # “夕阳，夕阳的夕，太阳的阳”
        return word, ""
    if m and kind in ("name", "user", "given", "surname") and all(_WHICH_CHAR.fullmatch(p) for p in re.split(r"[，,、。\s]+", m[2]) if p):      # 只说了其中一两个字是哪个
        word = m[1]
        for p in filter(None, re.split(r"[，,、。\s]+", m[2])):
            now = _spell_out(p, word)
            word = now if now != p else word
        return word, ""
    if kind in ("name", "user", "given", "surname", "sid", "wechat", "") and (word := spelled(s)):
        return word, ""
    if kind in ("user", "sid", "wechat"):
        t = re.sub(rf"(?<=[A-Za-z0-9_])\s*([{_DH}]+)", lambda m: _digits(m[1]), re.sub(r"下划线", "_", s))
        return re.sub(r"\s+", "", t), ""
    if not re.search(r"[A-Za-z0-9]", s):
        s = re.sub(r"\s+", "", s)
    return s, ""


# 选项里的同一个意思
_SAME = (("男", "男性", "男生", "男的", "男士", "先生", "男孩", "male", "man", "m", "mr", "mr."), ("女", "女性", "女生", "女的", "女士", "小姐", "女孩", "female", "woman", "f", "ms", "ms.", "mrs"),
         ("是", "有", "需要", "要", "yes", "y"), ("否", "不是", "没有", "无", "不需要", "不要", "no", "n"), ("本科", "学士", "大学本科", "大学", "bachelor", "bachelor's", "bachelors", "bachelor's degree"),
         ("硕士", "研究生", "硕士研究生", "master", "master's", "masters", "master's degree"), ("博士", "博士研究生", "phd", "doctor", "doctorate"), ("大专", "专科", "associate"), ("高中", "high school"),
         ("中国", "中国大陆", "中华人民共和国", "china", "mainland china"), ("美国", "united states", "usa", "united states of america"), ("英国", "united kingdom", "uk"), ("已婚", "married"), ("未婚", "单身", "single"),
         ("保密", "不方便透露", "不愿透露", "prefer not to say", "other", "其他"))
_SAME_OF = {w: g[0] for g in _SAME for w in g}
_TICK_SAME = ((r"同意|协议|条款|隐私|agree|accept|terms|privacy|policy|consent",), (r"记住|保持登录|remember|keep me|stay signed",), (r"订阅|推广|邮件通知|newsletter|subscribe|updates|offers|marketing",))


def _same_word(s: str) -> str:
    t = re.sub(r"\s+", " ", str(s or "").strip().lower()).strip("。.，, ")
    return _SAME_OF.get(t, t)


def option(options: Sequence[UIElement], said: str) -> Optional[UIElement]:
    """他说的是哪一项；拿不准（两项都像）回 None。"""
    s = re.sub(r"^(?:是|选|那个|这个)+|(?:那个|这个|那一?项|的)$", "", _TAIL.sub("", str(said or "")).strip()) or str(said or "")
    want, key = _same_word(s), norm(s)
    if not key:
        return None
    for test in (lambda n: norm(n) == key, lambda n: _same_word(n) == want, lambda n: key in norm(n) and (len(key) >= 2 or len(norm(n)) <= 4), lambda n: len(norm(n)) >= 2 and norm(n) in key):
        hits = [o for o in options if test(o.name)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None
    m = re.fullmatch(r"第([一二两三四五六七八九十\d]+)个?(?:选项|项)?", s)
    n = number(m[1]) if m else None
    return options[n - 1] if n and n <= len(options) else None


# ---------------------------------------------------------------- 记着这张表

@dataclass
class Memo:
    where: Tuple[str, str, int] = ("", "", 0)        # 软件、标题、窗口
    at: float = -1e9
    boxes: List[Box] = field(default_factory=list)   # 上次看到的那几栏
    last: Optional[Box] = None        # 刚写的那一栏
    asked: Optional[Box] = None       # 正等他说这一栏
    filled: Dict[tuple, str] = field(default_factory=dict)
    called: Dict[tuple, str] = field(default_factory=dict)      # 他管这一栏叫什么（Username 他叫“名字”）
    skipped: set = field(default_factory=set)
    misses: int = 0                   # 同一栏连着没听准几次
    choose: tuple = ()                # 问了“是工作邮箱，还是个人邮箱？”：（那几栏, 要写的）

    def live(self, where: Tuple[str, str, int], now: float) -> bool:
        same = self.where[0] == where[0] and (self.where[1] == where[1] or self.where[2] == where[2] != 0)
        return same and now - self.at <= LIVE_S and self.last is not None or same and now - self.at <= LIVE_S and self.asked is not None

    def say(self, b: Box) -> str:
        return self.called.get(b.key) or b.say


def find_again(b: Optional[Box], boxes: Sequence[Box]) -> Optional[Box]:
    if b is None:
        return None
    same = [x for x in boxes if x.key == b.key]
    if b.name or not same:
        return same[0] if same else None
    return min(same + [x for x in boxes if x.type == b.type and not x.name], key=lambda x: abs(x.el.center[0] - b.el.center[0]) + abs(x.el.center[1] - b.el.center[1]))      # 没名字的框：按位置认


# ---------------------------------------------------------------- 听懂

@dataclass
class Step:
    box: Box
    how: str                          # write / add（接着写）/ clear / pick / tick / untick / hand（光标放过去，他自己打）
    value: str = ""
    word: str = ""                    # 他管这一栏叫什么
    opt: Optional[UIElement] = None
    changed: bool = False             # 原来写着别的，换掉了


@dataclass
class Talk:
    steps: List[Step] = field(default_factory=list)
    ask: str = ""                     # 要问他的那句
    asked: Optional[Box] = None       # 问的是哪一栏
    puzzle: str = ""                  # 没对上的那半句
    missing: List[str] = field(default_factory=list)      # 他说了、页面上没有的栏
    submit: bool = False
    closing: bool = False             # 他说就填到这
    skip: Optional[Box] = None
    sure: bool = False                # 明摆着是在填表
    begin: bool = False               # 只说了“帮我填一下这个表单”
    redo: bool = False                # 刚清掉，等他重说
    choose: tuple = ()                # 分不清是哪一栏：（候选的几栏, 要写的）


_MISHEARD = tuple((re.compile(a), b) for a, b in (
    (r"[油友右由]箱(?=[是填写叫为改：:\s]|地址)|邮向|邮香", "邮箱"), (r"性名|姓明|姓民", "姓名"), (r"名子|明字(?=[是叫填写改])", "名字"), (r"手机好(?=[是填写])", "手机号"), (r"用户明|用户民", "用户名"), (r"地止|地纸", "地址"),
    (r"昵成|昵程", "昵称"), (r"表丹|表担|表弹", "表单"), (r"勾尚|够上|钩上|沟上|购上(?=同意)", "勾上"), (r"[天田](?=[写表一]{1,2}(?:这|个|张|表|下))", "填"), (r"艾[特忒]|爱特|哎特|诶特", "艾特"), (r"备住|备柱", "备注")))
_SPACE_DOT = re.compile(r"(?<=[A-Za-z0-9])\s*[。．]\s*(?=(?:com|cn|net|org|edu|gov|io|co|me|cc)\b)", re.I)

_PLEASE = r"(?:请|麻烦你?|帮我|帮忙|给我|替我|你|来|先|那|嗯|呃|就|现在|我要|我想|开始|接着|继续|再)*"
_FORM = r"(?:(?:这|那|眼前|当前|上面|页面上)的?(?:一?[个张份页])?)?\s*(?:的)?(?:网页|页面|注册|报名|申请|登记|个人|基本|联系|调查|收货)?(?:的)?(?:表单|表格?|信息|资料|问卷|登记表|申请表|报名表|内容|栏目)"
_LEAD = re.compile(rf"^{_PLEASE}(?:把|将)?(?:(?:自动)?(?:填写|填|录入|登记|写|注册|报名)(?:一下|一个|一填|好|上|个|下|入)*\s*(?:{_FORM})|{_FORM}(?:帮我|给我)?(?:填写|填|录入|登记|写)(?:一下|好|上|一填)*|报(?:个|一下)?名|(?:登记|注册|报名)(?:一下|个)|填写一下|填一下|填表|自动填表|"
                   r"fill\s+(?:in\s+|out\s+)?(?:the\s+|this\s+)?form)(?:吧|啊|呀|里|里面|上)*[\s，,:：。.、]*(?:内容|信息)?(?:如下|是这样的?)?[\s，,:：。.]*", re.I)
_WHOLE_JOB = re.compile(r"填完|填好|答完|做完|写完|全部填|全填|都填|填满")
_FILL = re.compile(r"填|勾|录入")

_WHERE = r"(?:的?(?:那|这)?一?个?(?:[栏项格空]|(?:输入|文本|选择|下拉)?框)|那里|这里|那儿|里面?|上面|处|的话|嘛|呢|后面)"
_WRONG = r"(?:(?:还是|又)?(?:不对|错了|写错了|填错了|打错了|听错了|不是这个)[\s，,。]*(?:应该|要|我说的)?)"
_VERB = r"(?:叫做?|是|为|等于|填(?:成|上|写|入|的是|个)?|写(?:成|上|的是|作|个)?|输入?|打上|录入|改(?:成|为|回|一下[，,\s]*改?成?)?|换(?:成|为)|变成|选(?:择|成|上|中(?![国文学专等级间])|个)?|用|设(?:成|为|置为)|[:：=])"
_HELPS = r"(?:我|就|要|也|先|请|帮我|给我|再|都|应该|这次|全部)"
_LINK = re.compile(rf"(?P<at>\s*{_WHERE}+(?=\s*[，,]?\s*(?:{_WRONG})?{_HELPS}*{_VERB}))?\s*[，,]?\s*(?P<wrong>{_WRONG}(?=\s*{_HELPS}*{_VERB}))?(?P<v>(?:[\s，,]*{_HELPS}*{_VERB})+)?[\s，,:：]*", re.I)
_FILLER = r"(?:我的|他的|她的|它的|你的|本人的?|对方的?|把|将|给|在|那个|这个|那|这|然后|还有|接着|最后|首先|另外|以及|和|跟|帮我|请|麻烦你?|填写|填上|填|写|改一下|改|选择|选|就|的|输入|一下|嗯+|呃+|啊|哦|再|先|新的?|个人|也|都|顺便|第[一二三四五]|不对|错了|不是|哎|是)"
_LEFT = re.compile(rf"(?:^|[\s，,。；;、:：！!])(?:{_FILLER}[\s，,]*)*$")
_COMMA = re.compile(r"[，,；;。！!\n]+")
_NTH = re.compile(r"第([一二两三四五六七八九十\d]{1,3})(?:个|栏|项|格)?(?:输入)?(?:框|空|栏|项|格)?(?=\s*(?:里面?|就|要)*(?:填|写|输|选(?!项)|改|是|叫))")
_POINT = re.compile(r"(?P<next>(?:再)?下一?(?:个|栏|项|格)(?:输入)?(?:框|空|栏|项|格)?)|(?P<back>上一?(?:个|栏|项|格)(?:框|空)?|刚才那一?(?:个|栏|项)(?:框)?|刚刚那一?(?:个|栏))|(?P<here>这里面?|这儿|这一?(?:栏|格|项|个(?:输入)?[框空])|此处|光标(?:这里|处|那里))")

_QUESTION = re.compile(r"[?？]\s*$|(?:吗|呢|么)[。.\s]*$|什么|怎么|为什么|为啥|多少|哪[个里儿些位天]|是不是|能不能|有没有|谁的?$|几[点号个岁]|干嘛|好不好|行不行")
_ORDER = re.compile(
    r"^(?:请|麻烦你?|帮我|给我|你|再|先|快)*(?:打开|关闭|关掉|关上|关了|切换|切到|切回|切|播放|播|暂停|继续播|停|搜|查|找|发给|发送|发消息|发一|给.{1,8}(?:发|说|打)|截图|截屏|复制|粘贴|撤销|保存|存一下|往[上下左右]|向[上下左右]|翻到?|滚动?|"
    r"点击|点一?下|点开|点那|双击|右键|返回|后退|前进|刷新|最[大小]化|全屏|退出|锁屏|关机|重启|提醒|记住|记一下|声音|音量|静音|看看|看一?下|看(?=这|那)|告诉|写一[个段篇封首份]|写个|写段|画|总结|翻译|解释|朗读|读一?[下遍]|运行|跑一下|提交|登[录陆]|"
    r"下一[页首集曲章]|上一[页首集曲章]|下一个(?:视频|标签|窗口|桌面)|新建|放大|缩小|调[高低大小到]|亮度|设(?:置|个)|定个|订|买|下载|安装|卸载|删除|删了|移动|回到|回去|去(?!年)|进入|讲|说一?[下说]|聊|唱|放(?:首|个|点|一)|把)", re.I)
_SMALL_TALK = re.compile(
    r"^(?:你|我觉得|我想|我们|咱|他们|今天|昨天|现在|刚才|好像|其实|因为|所以|但是|不过|如果|原来|感觉|等一?[下等会]|稍等|不知道|随便|谢谢|哈哈|好的|行|可以|对|嗯|哦|是的|没事|算了|停|不用)(?:.*)$", re.I)
_CHATTY = re.compile(r"^(?:真|很|太|挺|好(?=[听看记难多])|有点|不[^，,]{0,3}$|没|已经|忘|怎|打不|发[给我]|在哪|写得|起得|取得|得|不对|不错|错|好了?$|完了?$|对了?$|过了?$)|(?:好听|好看|难听|难记|不通|没电|静音|欠费|关机|坏了|丢了|满了|是我的|给我|告诉我|发我|打开|播放|搜一下|加班|开会|放假|倒闭|上市|的时候|的那个人?|的那首歌?|的歌|的视频|的文件夹?|的电影|的窗口|的群|在哪|一下)$|了(?:没有?)?[。.]?$|^谁|谁写|(?:没有|多少)$")
_STYLE = re.compile(r".{0,3}(?:体|雅黑|级标题|号字?|色|加粗|居中|对齐)|(?:再)?[大小粗细](?:一?点|一些)?|(?:最|更)[大小]")
_DOING = re.compile(r"打开|关掉|关闭|^别|不要|先别|搜|快进|放大|缩小|页面|网页|窗口|桌面|屏幕|新建|删|换成|改成|复制|粘贴|发给|发过去|打个|^按|点(?:跳过|确定|开|一?下|击)|首页|到底$|[上下]一[个首页张集]|声音|浏览器|试试|瞧瞧|看不清|"
                    r"一遍|文件|文档|表格|图片|截图|感叹号|[逗句问冒]号|^[进回]入|^恭喜|^听|^让|^放|^插|^掷|^搜|多久|在哪|哪种|星期几|回车|十秒|[退翻]|没有$|[一有]点(?:儿)?$")
_OTHER_PLACE = re.compile(r"地址栏|搜索[框栏]|公式栏|标题栏|聊天框|弹幕|代码框|评论区|终端")
_NO_GOOD = re.compile(r"^(?:好|完|对|错|过|得|不|没)(?:了|吗|的|没|好|对|错)*$|^(?:一下|一遍|它|这个|那个|啊|呀|吧)+$")
_BYE = re.compile(r"(?:好了?[，,\s]*)?(?:就(?:这样|这些|这么多|到这)|填(?:好|完)了|好了|可以了|没了|没有了|不填了|先不填了?|先(?:这样|到这)|到此为止|完了|不用填了?|不用了|算了|(?:其他|其它|其余|剩下|后面|别)的?(?:的)?(?:我|都|先|就)*(?:自己|不用|先不|不填|不要).*)(?:吧|啊|儿|里|了)*")
_SKIP = re.compile(r"(?:这个|这一?[栏项个]|它)?(?:先|就|都)?(?:跳过|不填|空着|不用填|留空|略过|没有|不写|不要填|下一[个栏项])(?:吧|了|它|这个|这一?[栏项]|啊)*")
_REDO_V = r"(?:重新|从新|重|从|虫|崇|冲|再)(?:来?填写?|来?写|输入?|打|说|念|来|录)"
_REDO = re.compile(rf"(?:(?:不对|错了|不是|哎|不行|写错了|填错了|听错了)[\s，,。]*)*(?:帮我|给我|请)?(?:把|将|给)?(?P<w>[^，,。]{{0,14}}?)(?:给我|帮我|要|得|再)?{_REDO_V}(?:(?:成|为|上|个|一?下|一遍|一次|过|[\s，,：:])*(?P<v>.*))?")
_COMPLAIN = re.compile(r"(?P<w>[^，,。]{0,8}?)(?:还是|又|也|都|给我|你)*(?:没听(?:准|清楚?|对|懂|见)|听错|写错|填错|打错|搞错|弄错|(?<![不没点])错|不对|不是(?:这个|的)?)(?:了|啊|吧|呀|的|呢)*")
_ORBIT = r"(?:它|他|这个|那个|这一?[栏项个格]|那一?[栏项个格]|刚才的?那?个?|刚刚的?那?个?|这|那|里面|的|字|内容|东西|写的|填的|刚|才|\s)*"
_CLEAR = re.compile(r"(?:帮我|给我|请)?(?:把|将)?(?P<w>[^，,。]{0,16}?)(?:(?:里面?|中)?的?(?<=[里面中的])(?:字|内容|东西)?)?(?:给我|帮我)?(?P<all>全部?|都)?(?P<v>清空|清掉|清除|清一下|清干净|删掉|删了|去掉|擦掉|抹掉|不要了)(?:掉|吧|了|一下)*(?:[\s，,]*(?P<again>(?:重新?|从新?|再).{1,3}))?")
_ALL = re.compile(r"(?:这|那|整)?个?(?:表单|表格?|所有的?框?|全部的?框?|所有内容|都)")
_FIX = re.compile(r"(?:哎呀?[\s，,。]*)?(?:(?:不对|不是|错了|不(?=[\s，,。])|搞错了|写错了|填错了|听错了|应该(?=是|叫|写|填)|我说的(?=是))[\s，,。]*)+(?:(?P<x>[^，,。]{1,20}?)[\s，,]+(?:而?是|叫|应该[是叫]))?(?:而?是|应该是|应该叫|叫做?|要?填|改成|换成|写成?|要?写)?\s*(?P<y>.+)")
_SWAP = re.compile(r"(?:把|将)?(?P<x>[^，,。]{1,30}?)(?:这个字|那个字|这几个字)?(?:改成|改为|换成|换为|改回)(?P<y>[^，,。]{1,40})")
_INTO = re.compile(r"(?:把|将)?(?P<v>.{1,60}?)(?:填写?|写|输入?|放|录)(?:到|进|在|入)(?:去)?(?P<w>[^，,。]{1,20}?)(?:里面?|那?一?[栏格项]|(?:输入)?框|中|上|去|的|位置|地方|那里)*")
_ADD = re.compile(r"^(?:再|后面|最后|另外)*(?:加上?一?[句个段]?|补上?一?[句个段]?|接着写|追加)[\s，,：:]*")
_TICK = re.compile(rf"{_PLEASE}(?:把|将)?(?P<a>[^，,。；;]{{0,24}}?)(?:前面|旁边)?(?:的?那?个?(?:框|勾|选项))?(?:给我|帮我|也|都|一起)*(?P<no>不要?|别|取消|不)?(?:打(?:上|个)?[勾钩]|勾选?(?:上|一下|中|住)?|选中|选上|点上勾)(?:上|了|吧|一下)*(?P<b>[^，,。；;]{{0,40}})")
_UNTICK = re.compile(rf"{_PLEASE}(?:把|将)?(?P<a>[^，,。；;]{{0,24}}?)的?(?:勾选?|钩)(?:给我|帮我)?(?:去掉|取消|拿掉|点掉)(?:了|吧|掉)*(?P<b>)")
_SUBMIT = re.compile(r"[\s，,。]*(?:然后|再|最后|并且?|填(?:好|完)了?|写(?:好|完)了?|之后|以后|就|直接|帮我|给我|点)*(?:提交上?去?|交上去|and submit|提交表单)(?:一下|吧|了|按钮|表单|掉)*[\s。.!！]*$", re.I)
_CLOSER = re.compile(r"(?:好了?|谢谢你?|就这样|就这些|就行|没了|可以了|别的不用|其他(?:的)?(?:先)?(?:不用|不填|不管|空着).*|填好(?:了)?告诉我|辛苦了?|吧|啊|嗯|哦)+")
_SELF = tuple((re.compile(p), k) for p, k in (
    (r"我叫(?![你他她它谁别])做?", "name"), (r"(?:我)?今年(?=\s*[\d零一二两三四五六七八九十]+\s*周?岁)", "age"), (r"我?(?:现在|目前)?(?:家)?住在?", "address"), (r"我(?:现在|目前)?(?:就职于|任职于|在)(?=[^，,。]{2,20}(?:上班|工作))", "company"),
    (r"我(?:现在|目前)?(?:就读于|在)(?=[^，,。]{2,20}(?:上学|读书|念书))", "school"), (r"我(?:是(?:个|一个)?)(?=[男女](?:的|生|性|士|孩)?(?:[，,。\s]|$))", "gender")))


@dataclass
class _Hit:
    start: int
    end: int
    word: str
    kind: str = ""
    qual: str = ""
    box: Optional[Box] = None         # 页面上就叫这个名字的
    value: str = ""
    linked: bool = False              # 名字后面有“叫、是、填”
    told: bool = False                # 说的是“填、写、改成、选”：明摆着叫我写
    lone: bool = False
    append: bool = False


def _fold(text: str) -> str:
    s = str(text or "").strip()
    for pat, to in _MISHEARD:
        s = pat.sub(to, s)
    return _SPACE_DOT.sub(".", s)


def _any_of(words: Sequence[str]) -> str:
    return "|".join(re.escape(w) for w in words)


def _names(s: str, boxes: Sequence[Box]) -> List[_Hit]:
    """这句话里提到了哪几栏的名字：通用的叫法，加上页面上写着的原名。"""
    hits = [_Hit(m.start(), m.end(), m[0], _kind_of(m[0])) for m in _TERM.finditer(s)]
    low = s.lower()
    for b in boxes:
        n = (b.el.group if b.type == "radio" else b.name).strip().lower()
        n = _FLUFF.sub("", n).strip()
        for part in {n, *re.split(r"\s*[/／]\s*|或者?", n)}:
            if len(part) < 2 or b.type == "check" or len(part) > 24:
                continue
            at = low.find(part)
            while at >= 0:
                edge = not re.match(r"[a-z]", part) or not re.search(r"[a-z]$", low[:at]) and not re.match(r"[a-z]", low[at + len(part):])
                if edge:
                    hits.append(_Hit(at, at + len(part), s[at:at + len(part)], b.kind, "", b))
                at = low.find(part, at + 1)
    quals = sorted({b.qual for b in boxes if b.qual and re.search(rf"[{_HAN}]", b.qual)} | {"备用", "紧急联系人", "紧急", "公司", "单位", "家庭", "工作", "个人", "第二", "另一个"}, key=len, reverse=True)
    for m in re.finditer(rf"({_any_of(quals)})(?:的|那个|那一?栏|的那个)+(?=\s*(?:填|写|是|改|叫|选))", s):      # “备用的填……”
        if len(some := [b for b in boxes if b.type != "check" and m[1] in norm(b.name)]) == 1:
            hits.append(_Hit(m.start(), m.end(), some[0].say, some[0].kind, "", some[0]))
    for h in hits:
        if h.box is None:
            q = next((q for q in quals if low[:h.start].endswith(q)), "")
            if q:
                h.start, h.qual, h.word = h.start - len(q), q, s[h.start - len(q):h.end]
    out: List[_Hit] = []
    for h in sorted(hits, key=lambda h: (h.start, -(h.end - h.start), h.box is None)):
        if out and h.start < out[-1].end:
            if h.end - h.start > out[-1].end - out[-1].start:
                out[-1] = h
            continue
        out.append(h)
    if any(b.kind in _ONE.values() for b in boxes):
        have = {b.kind for b in boxes}
        for i, c in enumerate(s):
            if _ONE.get(c) in have and not any(h.start <= i < h.end for h in out) and _LEFT.search(s[:i]):
                out.append(_Hit(i, i + 1, c, _ONE[c], lone=True))
        out.sort(key=lambda h: h.start)
    return out


def _shaped(kind: str, value: str) -> bool:
    return kind in _SHAPED and bool(tidy(kind, _first_part(kind, value.strip(" ，,"))[0])[0])


def _cut(s: str, boxes: Sequence[Box], strong: bool, points: bool = True) -> Tuple[str, List[_Hit]]:
    """切成一栏一栏的。→（第一个名字前面剩的, [名字 + 值]）"""
    hits = _names(s, boxes)
    for pat, kind in _SELF:
        for m in pat.finditer(s):
            if _LEFT.search(s[:m.start()]) and strong:
                hits.append(_Hit(m.start(), m.end(), KINDS[kind][0], kind, linked=True))
    if points:
        for m in [*_NTH.finditer(s), *_POINT.finditer(s)]:
            if _LEFT.search(s[:m.start()]) and not any(h.start <= m.start() < h.end for h in hits):
                word = m[0]
                hits.append(_Hit(m.start(), m.end(), word, "#" + (m[1] if m.re is _NTH else m.lastgroup or "")))
    hits.sort(key=lambda h: h.start)
    keep: List[_Hit] = []
    begin = 0                                  # 上一栏的值从哪儿开始
    for i, h in enumerate(hits):
        if keep and h.start < begin:
            continue
        if keep and keep[-1].kind in ("email", "website") and h.kind in ("qq", "email", "website", "user") and not re.search(r"[，,。；;]\s*(?:%s)*$" % _FILLER, s[:h.start]):
            continue      # “abc 艾特 qq 点 com”里的 qq
        link = _LINK.match(s, h.end)
        value_at, linked = link.end(), bool(link["v"] or link["at"] or link["wrong"]) or h.linked
        left, prev = _LEFT.search(s[:h.start]) is not None, keep[-1] if keep else None
        gap = s[begin:h.start] if prev is not None else ""
        if prev is not None and not re.sub(rf"(?:{_FILLER}|[\s，,])+", "", gap) and not h.lone:
            if prev.kind in _PROSE and prev.linked:
                continue      # “备注写电话打不通就发短信”：是内容
            if not prev.kind.startswith("#") and not prev.linked and not re.search(r"[，,。；;]", gap):      # “公司电话”：前一个只是在说哪个电话
                keep.pop()
                h = _Hit(prev.start, h.end, s[prev.start:h.end], h.kind, norm(prev.word), h.box)
                prev = keep[-1] if keep else None
                left = True
        rest = s[value_at:]
        if prev is None:
            ok = left
        elif prev.kind in _PROSE:
            ok = left and linked and re.search(r"[，,。；;\s]\s*(?:然后|还有|再|把|我的)*$", s[:h.start]) is not None
        elif left:
            ok = linked or _shaped(h.kind, rest) or (strong or not prev.linked) and re.search(r"[，,。；;]\s*(?:%s)*$" % _FILLER, s[:h.start]) is not None or strong and prev.kind not in _LONG
        else:
            ok = not h.lone and (linked and re.match(r"[\s，,]*(?:叫|是|为|填|写|改|选|[:：=])", s[h.end:]) is not None or _shaped(h.kind, rest) or strong and prev.kind not in _LONG)
        if not ok:
            continue
        h.linked, h.end, begin = linked, value_at, value_at
        h.told = re.search(r"[填写输录改换选]", link["v"] or "") is not None
        if prev is not None:
            prev.value = s[prev.end:h.start]
        h.value = rest
        keep.append(h)
    for h in keep:
        h.value = re.sub(rf"(?:[\s，,。；;、]+(?:然后|还有|接着|再|把|将|我的|另外|以及|和|那个|最后|第[一二三四五])*)+$", "", h.value) if h.kind not in _PROSE else h.value.strip(" ，,；;")
        if m := _ADD.match(h.value):
            h.append, h.value = True, h.value[m.end():]
    return (s[:keep[0].start] if keep else s), keep


def _match(h: _Hit, boxes: Sequence[Box], used: Sequence[Box], memo: Optional[Memo]) -> Tuple[Optional[Box], List[Box]]:
    """他说的这一栏是页面上哪一栏。分不清时回候选。"""
    if h.kind.startswith("#"):
        real = [b for b in boxes if b.type != "check"]
        if h.kind[1:] in ("next", "back", "here"):
            return _pointed(h.kind[1:], boxes, used, memo), []
        n = number(h.kind[1:])
        return (real[n - 1] if n and n <= len(real) else None), []
    if h.box is not None:
        same = [b for b in boxes if b.type != "check" and norm(b.name) == norm(h.box.name)]
        return next((b for b in same if b not in used), h.box), []
    free = [b for b in boxes if b.type != "check"]
    for n, kind in enumerate((h.kind, *_NEXT_BEST.get(h.kind, ()))):
        some = [b for b in free if kind in b.kinds]
        if n and kind == "user" and h.kind in ("email", "phone"):
            some = [b for b in some if _LOGIN.search(b.name)]
        if h.qual:
            some = [b for b in some if h.qual in b.qual or h.qual in norm(b.name)] or [b for b in some if not b.qual] or some
        if memo is not None and len(some) > 1:      # 上次他管哪一栏叫这个
            some = [b for b in some if memo.called.get(b.key) == h.word] or some
        if len(some) > 1:
            some = [b for b in some if h.word.lower() == b.name.lower()] or [b for b in some if not b.qual] or [b for b in some if not _CONFIRM.search(b.name)] or some
        if len(some) > 1:
            some = [b for b in some if norm(h.word) in norm(b.name)] or some
        if len(some) > 1 and len({norm(b.name) for b in some}) == 1:
            some = [next((b for b in some if b not in used), some[0])]      # 几个框名字一模一样：按顺序来
        if len(some) == 1:
            return some[0], []
        if some:
            return None, some
    return None, []


def _pointed(how: str, boxes: Sequence[Box], used: Sequence[Box], memo: Optional[Memo]) -> Optional[Box]:
    real = [b for b in boxes if b.type not in ("check", "secret")]
    last = used[-1] if used else find_again(memo.last, boxes) if memo is not None else None
    asked = find_again(memo.asked, boxes) if memo is not None and not used else None
    if how == "back":
        return last
    if asked is not None:
        return asked
    if how == "next" and last is not None:
        at = next((i for i, b in enumerate(real) if b is last), -1)
        return real[at + 1] if at + 1 < len(real) else None
    if how == "here":
        return last if last is not None else real[0] if len(real) == 1 else None
    return real[0] if real and how == "next" else None


def _label(word: str, boxes: Sequence[Box], memo: Optional[Memo]) -> Tuple[Optional[Box], str]:
    """整个词就是一栏的名字：“名字”“用户名那一栏”。→（那一栏, 他的叫法）"""
    w = re.sub(rf"^(?:{_FILLER})+(?=.)|{_WHERE}+$|的$|[\s，,]+", "", word or "")
    if not w:
        return None, ""
    for h in _names(w, boxes):
        if h.start == 0 and h.end == len(w):
            b, some = _match(h, boxes, (), memo)
            return b or (some[0] if some else None), h.word
    return None, ""


def _write(box: Box, raw: str, word: str = "", append: bool = False) -> Tuple[Optional[Step], str]:
    """这一栏写这个值 →（步骤, 不成时要问他的）。"""
    if box.type == "secret":
        return Step(box, "hand", "", word), ""
    raw = str(raw or "").strip()
    if box.type == "radio":
        o = option(box.options, raw)
        return (Step(box, "tick", o.name.strip(), word, o), "") if o is not None else (None, f"{word or box.say}选{'还是'.join(o.name.strip()[:8] for o in box.options[:4])}？")
    if box.type == "pick":
        v = _TAIL.sub("", raw).strip(" ，," + _QUOTES)
        got = tidy(box.kind, v, box.el.name)[0] if box.kind in ("gender", "birthday", "date", "count", "age") else v
        v = got or v
        if v and box.name and not re.search(rf"[{_HAN}]", box.name):      # 英文页面，选项也是英文的
            v = next((w.title() for g in _SAME if _same_word(v) == g[0] for w in g if w.isascii()), v)
        return (Step(box, "pick", v, word), "") if v else (None, "")
    why = ""
    for k in box.kinds or ("",):
        v, why2 = tidy(k, raw, f"{box.el.name} {box.el.value}")
        if v:
            return Step(box, "add" if append else "write", v, word), ""
        why = why or why2
    return None, why


def _ticks(s: str, boxes: Sequence[Box], live: bool = False) -> Tuple[str, List[Step], bool]:
    """“勾上同意”“把记住我的勾去掉”“选男”：先挑出来，剩下的再当成“哪栏写什么”。→（剩下的话, 步骤, 有没有对不上的）"""
    checks = [b for b in boxes if b.type == "check"]
    radios = [b for b in boxes if b.type == "radio"]
    left, steps, lost = [], [], False
    for part in re.split(r"(?<=[，,。；;])|(?=然后|并且|再(?=勾|选))", s):
        bare = re.sub(r"^(?:然后|并且?|再|还有|也|顺便|同时)+", "", part.strip(" ，,。；;！!"))
        m = _UNTICK.fullmatch(bare) or _TICK.fullmatch(bare)
        if m and checks:
            off = m.re is _UNTICK or bool(m["no"]) or re.search(r"取消|不要|别$", m["a"] or "") is not None
            what = re.sub(r"^(?:我|那个|这个|下面的?|上面的?|所有的?)+|(?:那个|这个|的|那一?项|取消|不要|别)+$", "", (m["b"] or m["a"] or "").strip())
            got = _tick_box(checks, what) if re.search(r"[勾钩]", bare) or len(what) > 1 and not re.fullmatch(r"全部|所有", what) else []
            if got:
                steps += [Step(b, "untick" if off else "tick", b.name, opt=b.el) for b in got]
                continue
            lost = lost or re.search(r"勾|钩", bare) is not None
        m = re.fullmatch(rf"{_PLEASE}(?:选择?|勾选?|点选|选上|选中)(?:一?个|那个|上)?(?P<o>[^，,。；;]{{1,16}})", bare)
        if m and radios and (live or not m["o"].startswith("第")):
            hits = [(b, o) for b in radios if (o := option(b.options, m["o"])) is not None]
            if len(hits) == 1:
                steps.append(Step(hits[0][0], "tick", hits[0][1].name.strip(), opt=hits[0][1]))
                continue
        if radios and (m := re.fullmatch(r"(?:我是)?(?:个)?(?P<o>[男女](?:的|生|性|士))", bare)) and steps:
            hits = [(b, o) for b in radios if (o := option(b.options, m["o"])) is not None]
            if len(hits) == 1:
                steps.append(Step(hits[0][0], "tick", hits[0][1].name.strip(), opt=hits[0][1]))
                continue
        many = _group_ticks(checks, bare)
        if many:
            steps += many
            continue
        left.append(part)
    return "".join(left).strip(" ，,；;"), steps, lost


def _tick_box(checks: Sequence[Box], what: str) -> List[Box]:
    if not what:
        return list(checks) if len(checks) == 1 else []
    o = option([b.el for b in checks], what)
    if o is not None:
        return [b for b in checks if b.el is o]
    if re.fullmatch(r"全部|都|所有", what):
        return list(checks)
    for (pat,) in _TICK_SAME:
        if re.search(pat, what, re.I):
            hits = [b for b in checks if re.search(pat, b.name, re.I)]
            return hits if len(hits) == 1 or pat.startswith("同意") else []
    return []


def _group_ticks(checks: Sequence[Box], s: str) -> List[Step]:
    """“爱好选篮球和音乐”：一问可以勾几个。"""
    groups = {b.el.group for b in checks if b.el.group}
    for g in groups:
        name, kinds, _ = _read_name(g)
        words = {name, *(t for t in KINDS.get(kinds[0], ("", "", ""))[1].split())} if kinds else {name}
        m = next((m for w in sorted(words, key=len, reverse=True) if w and (m := re.fullmatch(rf"(?:我的|把)?{re.escape(w)}(?:那?一?栏)?(?:就|要|我)*(?:选择?|勾选?|是|填|写|有)(?:上|了)?[\s，,：:]*(.+)", s, re.I))), None)
        if m:
            mine = [b for b in checks if b.el.group == g]
            got = [option([b.el for b in mine], w) for w in re.split(r"和|跟|、|还有|以及|\s+", m[1]) if w.strip()]
            if got and all(o is not None for o in got):
                return [Step(b, "tick", b.name, opt=b.el) for b in mine if any(b.el is o for o in got)]
    return []


def _twice(step: Step, boxes: Sequence[Box]) -> List[Step]:
    """“再输一次邮箱”那种栏：跟着写一样的。"""
    if step.how != "write" or not step.box.kind or _CONFIRM.search(step.box.name):
        return []
    return [Step(b, "write", step.value, b.say) for b in boxes if b is not step.box and b.type == "text" and step.box.kind in b.kinds and _CONFIRM.search(b.name)]


_SURNAMES = "欧阳 司马 上官 诸葛 东方 皇甫 尉迟 公孙 慕容 令狐 夏侯 司徒 端木 南宫 独孤 长孙 宇文 轩辕"


def _split_name(value: str, boxes: Sequence[Box], word: str) -> List[Step]:
    """页面把姓和名分成两栏，他说的是整个名字。"""
    one, two = next((b for b in boxes if "surname" in b.kinds), None), next((b for b in boxes if "given" in b.kinds), None)
    if one is None or two is None or one.type == "secret" or two.type == "secret":
        return []
    if re.fullmatch(rf"[{_HAN}]{{2,4}}", value):
        n = 2 if len(value) > 2 and value[:2] in _SURNAMES.split() else 1
        last, first = value[:n], value[n:]
    elif len(parts := value.split()) >= 2:
        first, last = " ".join(parts[:-1]), parts[-1]
    else:
        return []
    return [Step(b, "write", v, b.say) for b, v in ((one, last), (two, first))]


def elsewhere(s: str, known: Optional[Callable[[str], bool]] = None) -> bool:
    """这句是在说别的事：开软件、提问、闲聊。"""
    s = s.strip(" 。.!！")
    return bool(_ORDER.search(s) or _SMALL_TALK.search(s) or _QUESTION.search(s)) or bool(known is not None and re.search(rf"[{_HAN}]", s) and known(s))


def understand(text: str, boxes: Sequence[Box], memo: Optional[Memo] = None, now: float = 0.0, known: Optional[Callable[[str], bool]] = None, sure: bool = True) -> Optional[Talk]:
    """这句话是不是在填眼前这张表。是 → 要做的几步（或该问他的）；不是 → None，照常走别的路。

    sure=False：门口没把握是对我说的，只有说得很明白的才算。"""
    s = _fold(text).strip(" ，,。.!！~～")
    if not s or not boxes or len(s) > MAX_SAID or _OTHER_PLACE.search(s) or not any(b.type != "check" or b.name for b in boxes):
        return None
    if memo is not None:
        got = _about_last(s, boxes, memo, now, known)
        if got is not None:
            return got if got.steps or got.ask or got.closing or got.skip else None
    m = _LEAD.match(s)
    lead = m is not None
    body = s[m.end():] if m else s
    if lead and re.match(r"(?:填)?(?:完|好|满)", body) and not _names(body, boxes):
        return None      # “把这张表填完”：是件长活，要看着屏幕一栏一栏想
    if lead and not body.strip(" ，,。吧啊呀"):
        return None if _WHOLE_JOB.search(s) or not any(b.type in ("text", "pick", "radio") for b in boxes) else Talk(sure=True, begin=True)
    if not lead and (_QUESTION.search(s) or re.search(r"你自己的|不要填我|别填我", s)):
        return None
    if memo is None and (m := _CLEAR.fullmatch(s) or _REDO.fullmatch(s)) and m["w"].strip():      # “把名字清空”“名字重新填”：点了名的，不用先填过
        box, word = _label(m["w"], boxes, None)
        if box is not None and m.re is _CLEAR and m["v"] in ("清空", "清掉", "清除", "清一下", "清干净") and not m["again"] and box.type == "text":
            return Talk([Step(box, "clear", word=word)], sure=True)
        if box is not None and not (m["v"] or "").strip() and m.re is _REDO:
            return _again(box, word, Memo())
    submit = _SUBMIT.search(body)
    if submit:
        body = body[:submit.start()]
        if not body.strip(" ，,"):
            return None      # 光说“提交”：不归这里管
    body, steps, lost = _ticks(body, boxes, memo is not None)
    talk = Talk(steps, sure=lead or bool(steps), submit=submit is not None)
    if not body:
        return talk
    into = _into(body, boxes, memo)
    if into is not None:
        talk.steps.append(into)
        talk.sure = True
        return talk
    live = memo is not None
    filling = lead or live or bool(_FILL.search(body)) or bool(steps)
    if (m := re.fullmatch(rf"(?:我)?姓([{_HAN}]{{1,2}})[，,\s]*(?:名(?:字)?|叫)(?:叫|是)?([{_HAN}]{{1,3}})", body)) and (two := _split_name(m[1] + m[2], boxes, "")):
        two[0].value, two[1].value = m[1], m[2]
        talk.steps += two
        return talk
    head, hits = _cut(body, boxes, filling)
    filling = filling or bool(hits) and hits[0].told and not re.match(r"[的得了过着完好错]", hits[0].value)
    head = re.sub(r"^(?:在?(?:这里|这儿|这边|这一?页))?(?:填写?|登记)?(?:一下)?[\s，,。：:]*$", "", head) if hits else head
    head = re.sub(rf"^(?:{_FILLER}|[\s，,。：:])+", "", re.sub(rf"(?:[\s，,。；;：:]|{_FILLER})+$", "", head)) if hits else head.strip()
    asked = find_again(memo.asked, boxes) if memo is not None and now - memo.at <= ANSWER_S else None
    if hits and head and asked is not None and not elsewhere(head, known) and not _rambles(asked, head):      # 问了名字，他答“张三，邮箱是……”
        step, _ = _write(asked, head, memo.say(asked))
        if step is not None:
            talk.steps.append(step)
            head = ""
    if not hits:
        if steps and not lost:
            talk.puzzle = "" if _CLOSER.fullmatch(body) else body if lead or live else ""
            return talk if lead or live or not body or _CLOSER.fullmatch(body) else None
        only = [b for b in boxes if b.type in ("text", "pick")]
        if lead or lost and live:
            if lead and len(only) == 1 and not elsewhere(body):
                step, why = _write(only[0], body)
                if step is not None:
                    talk.steps.append(step)
                    return talk
            talk.puzzle = body
            return talk
        return None
    if not lead and (len(head) > 3 and not _CLOSER.fullmatch(head) and not re.search(r"填|表", head) or len(hits) == 1 and not hits[0].told and (hits[0].kind.startswith("#") and not hits[0].linked or not hits[0].linked and re.match(r"的", hits[0].value))):
        return None      # “存到桌面上，名字叫会议记录”“下一个视频”
    loose = 0                         # 没有“叫、是、填”，光把名字和值连着说的
    for h in hits:
        value, extra = h.value, ""
        if h.kind not in _PROSE:
            value, extra = _first_part(h.kind, value)
        value = re.sub(r"^(?:的|呢|嘛)(?=.{2})", "", value.strip())
        box, some = _match(h, boxes, [st.box for st in talk.steps], memo)
        secret = box is not None and box.type == "secret" or h.kind in SECRET
        if secret:
            if not (lead or live or h.linked or h.told or not value and re.search(r"填|输", body)) or value and _CHATTY.search(value) or h.value.startswith("的") or head and not lead and not _CLOSER.fullmatch(head):
                return None if not talk.steps else talk
            if box is None and some:      # 卡号、有效期、安全码都在：说的是哪一个
                box = next((b for b in some if re.search(r"安全码|cv[vc]|security", h.word, re.I) and re.search(r"安全码|cv[vc]|security", b.name, re.I)), some[0])
            if box is None:
                talk.missing.append(h.word)
            else:
                talk.steps.append(Step(box, "hand", "", h.word))
            continue
        if h.kind.startswith("#") and _NO_GOOD.match(value or "一下"):
            continue      # “这里填一下，姓名是……”
        if h.kind == "title" and not lead and _STYLE.fullmatch(value):
            return None      # “把标题改成黑体”：说的是样子
        if not value or _NO_GOOD.match(value) or _QUESTION.search(value) and h.kind not in _PROSE:
            if not value and len(hits) == 1 and filling and (h.linked or lead) and box is not None:      # “帮我填一下邮箱”：没说填什么
                return Talk(talk.steps, ask_for(box, h.word), box, sure=True)
            if len(hits) == 1:
                return None if not talk.steps else talk
            talk.puzzle = f"{talk.puzzle} {h.word}{h.value}".strip()
            continue
        if not (lead or h.told) and (_CHATTY.search(value) or elsewhere(value) or len(value) > 60 or re.search(r"[他她它你]的", s[max(0, h.start - 3):h.start + 2])) and not _shaped(h.kind, value):
            return None
        if not lead and (h.told and re.match(r"[的得了过着]", h.value) or not h.linked and not _shaped(h.kind, value) and re.search(r"[了着过]|^(?:里|的)", h.value)):
            return None
        split = _split_name(tidy("name", value)[0], boxes, h.word) if h.kind == "name" and (box is None or set(box.kinds) & {"surname", "given", "user", "to", "title"}) else []
        if split:
            talk.steps += split
            continue
        if some and not filling:
            return None
        if some:
            names = [b.say for b in some[:3]]
            talk.ask, talk.asked, talk.choose = f"是{'，还是'.join(names)}？", some[0], (some[:3], value)
            talk.puzzle = ""
            continue
        if box is None:
            if h.kind.startswith("#"):
                talk.puzzle = f"{talk.puzzle} {h.word}{value}".strip()
            else:
                talk.missing.append(h.word)
            continue
        step, why = _write(box, value, h.word if not h.kind.startswith("#") else "", h.append)
        if step is None:
            if not filling and not why:
                return None
            if why:
                talk.ask, talk.asked = talk.ask or why, talk.asked or box
            else:
                talk.puzzle = f"{talk.puzzle} {h.word}{value}".strip()
            continue
        loose += not h.linked
        talk.steps.append(step)
        talk.steps += _twice(step, boxes)
        if extra and not _CLOSER.fullmatch(extra):
            talk.puzzle = f"{talk.puzzle} {extra}".strip()
    if head and not _CLOSER.fullmatch(head):
        talk.puzzle = f"{head} {talk.puzzle}".strip()
    if not lead and (talk.puzzle and (not talk.steps or elsewhere(talk.puzzle)) or not talk.steps and not talk.ask) and not (live and re.search(r"[填勾]|写成|改成", s) and not elsewhere(s)):
        return None      # 正填着表也可能在跟别人说话：对不上又没说“填”，就不是在说它
    if not talk.steps and not talk.ask and not talk.puzzle:
        return None      # 说的栏这页都没有：可能在下面，让会翻页的去找
    if not filling:      # 没说“填”，也没在填着：得每一样都对得上，才敢说是在填表
        shaped = all(st.how == "hand" or st.box.kind in _SHAPED for st in talk.steps)
        if talk.puzzle or talk.missing or not talk.steps and not talk.ask or loose and not shaped and len(hits) < 2 and not _just_so(hits[0]) or not sure and len(hits) < 2 or re.search(r"[他她它]的|你的|谁|公司的名字", s[:hits[0].end + 1]):
            return None
    talk.sure = talk.sure or filling or len(hits) > 1
    return talk


_ADDRESSY = re.compile(r"[省市区县镇乡村路街道巷弄号楼栋座室层单元院小区大厦广场]")


_ONE_SURNAME = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦许何吕张孔曹严金魏陶姜谢邹章苏潘范彭鲁韦马方任袁柳唐薛雷贺罗郝安常傅齐康伍余顾孟黄萧尹姚邵汪毛戴宋庞熊纪董梁杜阮蓝季贾江郭林钟徐邱高夏蔡田胡霍万卢莫丁邓石崔龚程陆翁段侯武刘龙叶黎白赖温廖曾"
_NAMED = re.compile(r"(?:真实)?姓名|收[货件]人|联系人|用户名|昵称|user ?name|full name", re.I)


def _just_so(h: _Hit) -> bool:
    """“姓名张三”“用户名 sunset”：没说“是”，可也只能是在填。"""
    v = h.value.strip(" 。.")
    return _NAMED.fullmatch(h.word) is not None and (re.fullmatch(rf"[{_ONE_SURNAME}][{_HAN}]{{1,2}}|[A-Za-z][A-Za-z0-9_ ]{{2,19}}", v) is not None and not _CHATTY.search(v))


def _first_part(kind: str, value: str) -> Tuple[str, str]:
    """值到哪儿为止：第一个逗号。电话念成一截一截的、地址分两句说的、解释是哪个字的，接着算。"""
    parts = [p.strip() for p in _COMMA.split(value) if p.strip()]
    if len(parts) < 2:
        return value.strip(" ，,。；;"), ""
    n = 1
    while n < len(parts):
        p = parts[n]
        more = kind in ("phone", "zip", "qq", "idno") and re.fullmatch(rf"[{_DH}\d\s-]+", p) or kind == "address" and (_ADDRESSY.search(p) or re.search(r"\d", p)) and not elsewhere(p) \
            or kind in ("name", "user", "given") and (_WHICH_CHAR.fullmatch(p) or re.fullmatch(r"(?:全部?|都|首字母)?[大小]写.{0,4}", p)) \
            or kind == "email" and "@" not in _symbols("，".join(parts[:n])) and re.search(r"@|\.", _symbols(p)) or kind in ("name", "user") and spelled("，".join(parts[:n + 1])) \
            or kind == "hobby" and len(p) <= 6
        if not more:
            break
        n += 1
    return "，".join(parts[:n]), "，".join(parts[n:])


def _into(s: str, boxes: Sequence[Box], memo: Optional[Memo]) -> Optional[Step]:
    """“把夕阳填到名字里”。"""
    m = _INTO.fullmatch(s)
    if m is None:
        return None
    box, word = _label(m["w"], boxes, memo)
    if box is None:
        return None
    return _write(box, m["v"], word)[0]


def _about_last(s: str, boxes: Sequence[Box], memo: Memo, now: float, known: Optional[Callable[[str], bool]]) -> Optional[Talk]:
    """正填着：重写、清空、不对、下一个、光说一个值。认不出来回 None；空的 Talk = 明说了是别的事。"""
    last, asked = find_again(memo.last, boxes), find_again(memo.asked, boxes)
    fresh = now - memo.at <= ANSWER_S
    if not fresh:
        asked = None
    if last is None and asked is None:
        return None
    if asked is not None and _BYE.fullmatch(s):
        return Talk(closing=True, sure=True)
    if asked is not None and _SKIP.fullmatch(s):
        return Talk(skip=asked, sure=True)
    here = last if last is not None else asked
    if fresh and memo.choose:
        some, value = [find_again(b, boxes) for b in memo.choose[0]], memo.choose[1]
        said = norm(re.sub(r"^(?:是|就|填|写|选|那个?|用)+|(?:那个|那一?[栏个]|的|吧|啊|呀)+$", "", s))
        nth = 0 if re.fullmatch(r"第[一1]个?|前[面一]个?|上面", said) else 1 if re.fullmatch(r"第[二2]个?|后[面一]个?|下面", said) else 2 if re.fullmatch(r"第[三3]个?", said) else -1
        hit = [some[nth]] if 0 <= nth < len(some) else [b for b in some if b is not None and norm(b.name) == said] or [b for b in some if b is not None and said and said in norm(b.name)]
        if len(hit) == 1 and hit[0] is not None:
            step, _ = _write(hit[0], value)
            if step is not None:
                return Talk([step], sure=True)

    def which(word: str) -> Tuple[Optional[Box], str]:
        if not word or re.fullmatch(_ORBIT, word):
            return here, memo.say(here)
        for k, v in memo.filled.items():
            if norm(v) == norm(word) and (b := next((x for x in boxes if x.key == k), None)) is not None:
                return b, memo.say(b)
        return _label(word, boxes, memo)

    m = _REDO.fullmatch(s)
    if m:
        box, word = which(m["w"].strip())
        v = re.sub(r"^(?:叫做?|是|写成?|填)(?=.)", "", (m["v"] or "").strip(" ，,。吧"))
        if v and "再来" in s:      # “再来一个新标签页”
            return None
        if box is not None and not _names(v, boxes):
            if not v:
                return _again(box, word, memo)
            if not elsewhere(v, known):
                step, why = _write(box, v, word)
                return Talk([step], sure=True) if step is not None else Talk(ask=why, asked=box, sure=True) if why else None
    m = _CLEAR.fullmatch(s)
    if m:
        if _ALL.fullmatch(m["w"].strip()) or m["all"] and not m["w"].strip():
            done = [b for b in boxes if b.key in memo.filled and b.type == "text"]
            return Talk([Step(b, "clear", word=memo.say(b)) for b in done], sure=True) if done else None
        box, word = which(m["w"].strip())
        if box is not None and box.type == "text":
            return _again(box, word, memo) if m["again"] else Talk([Step(box, "clear", word=word)], sure=True)
        if box is not None and box.type == "secret":
            return Talk([Step(box, "hand", word=word)], sure=True)
    m = _COMPLAIN.fullmatch(s)
    if m and not re.search(r"代码|视频|声音|窗口|题|页", s) and not elsewhere(m["w"]):
        box, word = which(m["w"].strip()) if _names(m["w"], boxes) else (here, memo.say(here))
        if box is not None and (box.key in memo.filled or box is asked or box is last):
            again = "，一个字母一个字母念也行，或者打字" if memo.misses >= 1 else ""
            return Talk(ask=f"那{word}写什么？再说一遍{again}。" if again else f"那{word}写什么？", asked=box, sure=True, redo=True)
    if not re.match(r"(?:不对|错了|不是)", s) and any(h.value or h.linked for h in _cut(s, boxes, True)[1]) and not (asked is not None and asked.kind == "email" and tidy("email", s)[0]):
        return None      # 说了栏名：照“哪栏写什么”来听
    if (m := _SWAP.fullmatch(s)) and not elsewhere(m["x"]):
        box, word = which(re.sub(r"^(?:不对|错了|不是)[，,\s]*", "", m["x"]).strip())
        if box is not None:
            step, _ = _write(box, m["y"], word)
            if step is not None:
                return Talk([step], sure=True)
        old = memo.filled.get(here.key, "")
        x, y = m["x"].strip(), m["y"].strip()
        if old and x in old and here.type == "text":      # “把阳改成洋”
            return Talk([Step(here, "write", old.replace(x, y, 1), memo.say(here))], sure=True)
    if (m := _FIX.fullmatch(s)):
        if _names(m["y"], boxes):
            return None
        x, y = (m["x"] or "").strip(), m["y"].strip()
        if (two := re.fullmatch(r"(.{1,20}?)[，,\s]*(?:而?是|叫|应该是)(.{1,40})", y)) and not x and re.match(r"不是", s):
            x, y = two[1], two[2]
        box, word = which(x) if x else (here, memo.say(here))
        box = box or here
        if not elsewhere(y, known) and not _rambles(box, y):
            step, why = _write(box, _spell_out(y, memo.filled.get(box.key, "")), word or memo.say(box))
            if step is not None:
                return Talk([step], sure=True)
            if why:
                return Talk(ask=why, asked=box, sure=True)
    v = re.sub(r"^(?:(?:嗯|呃|那个(?=[\s，,])|那(?!个)|就|就是|是|叫做?|填上?|写上?|输入|用|那就|就叫|就填|就写|我的是)[\s，,]*)+(?=.)", "", s)
    letters = spelled(v)
    if letters and last is not None and fresh and last.type == "text" and last.kind not in _PROSE | _SHAPED and (asked is None or asked is not last and asked.kind in _SHAPED | {"address"}):
        return Talk([Step(last, "write", letters, memo.say(last))], sure=True)      # 刚写完名字，他一个字母一个字母地念：是在改它，不是在答邮箱
    if asked is None:
        return None
    if re.match(r"(?:选|勾)", v):
        return None
    if asked.type in ("text", "pick") and asked.kind not in _SHAPED and (elsewhere(s, known) or elsewhere(v, known)):
        return None
    if asked.type == "text" and not letters and _rambles(asked, v):
        return None
    if asked.kind in _SHAPED and elsewhere(s):
        return None
    step, why = _write(asked, _spell_out(v, memo.filled.get(asked.key, "")), memo.say(asked))
    if step is not None:
        return Talk([step, *_twice(step, boxes)], sure=True)
    if asked.type == "radio" or not why:
        return None
    return Talk(ask=why, asked=asked, sure=True)


def _rambles(box: Box, v: str) -> bool:
    """这么长、这么说，不像是这一栏的内容。"""
    if box.kind in _PROSE:
        return False
    if box.kind in _SHAPED:      # 除了数字、字母、“艾特、点、年月日”还剩好些字：不是没听全，是在说别的
        return not tidy(box.kind, v)[0] and len(re.findall(rf"[{_HAN}]", re.sub(rf"[{_DH}年月日号点杠减横线艾特爱圈下划康姆邮箱是]", "", v))) > 3
    han = re.search(rf"[{_HAN}]", v) is not None
    who = box.kind in ("name", "user", "surname", "given")
    if _by_words(v) or who and any(m[2] in m[1] and len(m[2]) == 1 for m in _WHICH_CHAR.finditer(v)) and len(v) <= 24:
        return False
    if _COMMA.search(v) and not (box.kind == "address" and _ADDRESSY.search(v)):
        return True
    return bool(_CHATTY.search(v) or han and _DOING.search(v)) or len(v) > (10 if han and who else 40) or han and re.search(r"[你我他她]|这个|那个|大家|还是|今天|明天|昨天|最近|分钟|[吧啊吗呢]$|好(?:看|累|吵)|有点", v) is not None or who and han and re.search(r"[的了着吧吗呢啊把被很太都也就还]|这|那|我|你|他|她", v) is not None


def _spell_out(v: str, old: str) -> str:
    """“夕是东西的西”“太阳的阳”：只说了其中一个字，换掉读音一样的那个。"""
    m = re.fullmatch(rf"(?:那个|第.个字)?(?:[{_HAN}]?是)?([{_HAN}]{{1,5}})的([{_HAN}])(?:字)?", v)
    if m is None or m[2] not in m[1] or not old:
        return v
    from .phonetic import table
    t = table()
    at = [i for i, c in enumerate(old) if t.get(c) and t.get(c) == t.get(m[2])]
    return old[:at[0]] + m[2] + old[at[0] + 1:] if len(at) == 1 else v


def _again(box: Box, word: str, memo: Memo) -> Talk:
    if box.type == "secret":
        return Talk([Step(box, "hand", word=word)], sure=True)
    if box.type != "text":
        return Talk(ask=ask_for(box, word), asked=box, sure=True, redo=True)
    return Talk([Step(box, "clear", word=word)], ask=f"好，{word}写什么？", asked=box, sure=True, redo=True)


# ---------------------------------------------------------------- 问哪一栏、问什么

def ask_for(box: Box, word: str = "") -> str:
    w = word or box.say
    if box.type == "radio":
        names = [o.name.strip()[:8] for o in box.options]
        return f"{w}选{'、'.join(names[:-1])}还是{names[-1]}？" if 1 < len(names) <= 4 else f"{w}选哪个？"
    return f"{w}选什么？" if box.type == "pick" else f"{w}是哪天？" if box.kind in ("birthday", "date") else f"{w}填什么？"


_EMPTYISH = re.compile(r"(?:请?选择.*|select\b.*|choose\b.*|-+.*-*|无|未选择|yyyy.*|年\s*/.*|mm\s*/.*)", re.I)


def repeats(box: Box) -> bool:
    return bool(_CONFIRM.search(box.name))


def is_terms(box: Box) -> bool:
    return bool(_AGREE_BOX.search(box.name)) and re.search(r"订阅|推广|newsletter|marketing", box.name, re.I) is None


def is_empty(box: Box, value: Optional[str]) -> bool:
    """框里现在的字算不算还空着：提示语、“请选择”不算填了。"""
    v = str(value or "").strip()
    return not v or norm(v) == norm(box.el.name) or norm(v) == norm(box.name) != "" or box.type == "pick" and bool(_EMPTYISH.fullmatch(v))


def next_box(boxes: Sequence[Box], after: Optional[Box], memo: Memo, value: Callable[[Box], Optional[str]]) -> Optional[Box]:
    """接下来该问哪一栏：刚写的那栏往后数，第一个还空着的。选填的、他说跳过的、人自己打的不问。"""
    at = next((i for i, b in enumerate(boxes) if b is after), -1)
    for b in [*boxes[at + 1:], *boxes[:max(0, at)]]:
        if b.type in ("secret", "check") or b.optional or b.key in memo.filled or b.key in memo.skipped or b.kind == "note" and re.search(r"备注|其他|其它|补充|remark|note|additional", b.name, re.I):
            continue
        if not b.name and not b.kinds or _CONFIRM.search(b.name):
            continue      # 没名字的框问不清楚
        if b.type == "radio":
            if not any(value(Box(o, "check")) == "1" for o in b.options):
                return b
        elif is_empty(b, value(b)):
            return b
    return None


# ---------------------------------------------------------------- 写进去的对不对

def same_value(box: Box, want: str, got: str) -> bool:
    """读回来的跟要写的是不是一回事：电话中间自己加的空格、邮箱大小写、日期换了写法，都算。"""
    a, b = str(want).strip(), str(got or "").replace("\u200b", "").replace("\u00a0", " ").strip()
    if a == b:
        return True
    if box.kind in ("phone", "zip", "idno", "qq", "salary", "count"):
        x, y = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
        return x == y or len(x) >= 7 and y.endswith(x)
    if box.kind in ("birthday", "date"):
        nums = lambda s: sorted(int(n) for n in re.findall(r"\d+", s))      # noqa: E731
        return nums(a) == nums(b) != []
    if box.kind in ("email", "website"):
        return a.lower().rstrip("/") == re.sub(r"^https?://", "", b.lower()).rstrip("/") or a.lower() == b.lower()
    return re.sub(r"\s+", "", a) == re.sub(r"\s+", "", b)


# ---------------------------------------------------------------- 要不要去看这一屏

_COLD_LINK = re.compile(rf"\s*(?:{_WHERE}+\s*)?[，,]?\s*(?:{_WRONG})?{_HELPS}*{_VERB}", re.I)
_COLD_VERB = re.compile(rf"^(?:{_FILLER}[\s，,]*)*[^，,。\s]{{1,10}}?(?:{_WHERE})?(?:就|要)?(?:填(?!空|充)(?:成|上|写)?|选(?!中|择题|手|举|修|项)(?:成|择)?)[^，,。]")


def sounds(text: str, memo: Optional[Memo] = None, now: float = 0.0, known: Optional[Callable[[str], bool]] = None) -> bool:
    """光听这句像不像在填表。像才去截屏、读控件；平常的话几十微秒就过去，不多花时间。"""
    s = _fold(text).strip(" ，,。.!！~～")
    if not s or len(s) > MAX_SAID:
        return False
    if memo is not None and memo.boxes and understand(s, memo.boxes, memo, now, known) is not None:
        return True
    if _LEAD.match(s):
        return True
    if _QUESTION.search(s):
        return False
    if re.search(r"[勾钩]", s) and (_TICK.fullmatch(_COMMA.split(s)[0]) or _UNTICK.fullmatch(_COMMA.split(s)[0])):
        return True
    if (m := _CLEAR.fullmatch(s) or _REDO.fullmatch(s)) and _TERM.search(m["w"]):
        return True
    for m in _TERM.finditer(s):
        if _LEFT.search(s[:m.start()]) or m.start() <= 6 and not _ORDER.search(s):
            if _COLD_LINK.match(s, m.end()) or _shaped(_kind_of(m[0]), s[m.end():]) or _just_so(_Hit(0, 0, m[0], value=s[m.end():])):
                return True
    if _ORDER.search(re.sub(r"^把|^将", "", s)):
        return False
    return bool(_COLD_VERB.match(s) or _NTH.search(s) and re.search(r"填|写|选", s) or (m := re.match(rf"{_PLEASE}(?:选择?|勾选?)(?:一?个|那个|上)?(.{{1,8}})$", s)) and _same_word(m[1]) in _SAME_OF.values() or (m := _POINT.match(s)) and re.match(r"(?:里|就|要)*(?:填|写|选)", s[m.end():]) or _INTO.fullmatch(s) and re.search(r"填|写|输", s) and _TERM.search(s)
                or re.match(rf"(?:我)?姓[{_HAN}]{{1,2}}[，,\s]*名", s))


def warm(text: str) -> None:
    """正则先编好，第一句不用等。"""
    boxes = [Box(UIElement(i + 1, "edit", n, (0, 40 * i, 200, 30)), "text", *_read_name(n)[:3], n, key=("text", n, 1)) for i, n in enumerate(("姓名", "邮箱", "电话", "生日"))]
    memo = Memo(("", "", 0), 0.0, boxes, boxes[0], boxes[1])
    for s in (text, "帮我填一下这个表单，名字叫夕阳，邮箱是 abc 艾特 qq 点 com，生日是98年3月5号", "重写", "X I N", "把名字清空", "勾上同意"):
        sounds(s, memo)
        understand(s, boxes)


# ---------------------------------------------------------------- 本机对不全：问模型一小句

SYSTEM = """他在对着电脑填一张表，下面是这张表的栏和他说的话（语音转的字，可能听错字、断错句）。把他说的内容对到栏上。
只回一行 JSON：
{"编号":"写进去的内容", ...}   单选、下拉写选项的名字
{"问":"一句很短的问题"}   两种意思都说得通，或者不知道填哪一栏
{}   他不是在填这张表
规矩：内容只能是他说的，一个字都不许编；他没提到的栏不写；邮箱、电话、日期写成正规样子（“艾特”是 @，“点”是 .）；一个字母一个字母念的连起来；标着“他自己打”的栏绝不写。不解释。"""


def redact(text: str) -> str:
    """密码、验证码、卡号后面说的那串不留底、不外发。"""
    words = "|".join(sorted((w for k in SECRET for w in KINDS[k][1].split()), key=len, reverse=True))
    return re.sub(rf"((?:{words}|password|passcode|cvv|pin)\s*(?:{_WHERE})?[\s，,]*(?:{_HELPS}*{_VERB}[\s，,]*)*)(?!\s*(?:我|你|他|呢|吗|怎|不|没|错|框|了))([^，,。；;]{{2,60}})", r"\1…", str(text or ""), flags=re.I)


def question(text: str, boxes: Sequence[Box], memo: Optional[Memo] = None) -> List[dict]:
    lines = []
    for i, b in enumerate(boxes[:60], 1):
        more = "：" + "/".join(o.name.strip()[:12] for o in b.options[:12]) if b.options else ""
        flag = "（他自己打）" if b.type == "secret" else "（勾选）" if b.type == "check" else "（下拉）" if b.type == "pick" else "（已写）" if memo is not None and b.key in memo.filled else ""
        lines.append(f"{i} {(b.name or '没名字的框')[:40]}{more}{flag}")
    tail = f"\n刚写的是：{memo.last.name or memo.last.say}" if memo is not None and memo.last is not None else ""
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "这张表：\n" + "\n".join(lines) + tail + f"\n\n他说：{redact(text)}"}]


def read_answer(raw: str, text: str, boxes: Sequence[Box]) -> Optional[Talk]:
    """模型回的那行 JSON → 步骤。不是他说过的内容、该他自己打的栏，一概不认。"""
    m = re.search(r"\{.*\}", str(raw or ""), re.S)
    try:
        got = json.loads(m[0]) if m else None
    except ValueError:
        return None
    if not isinstance(got, dict):
        return None
    ask = str(got.get("问") or "").strip()
    if ask:
        return Talk(ask=ask.rstrip("？?。")[:40] + "？", sure=True)
    said = norm(_digits(_symbols(_fold(text))))
    talk = Talk(sure=True)
    for k, v in got.items():
        n = int(k) if str(k).strip().isdigit() else 0
        v = str(v if v is not None else "").strip()
        if not 1 <= n <= len(boxes) or not v or len(v) > 500:
            continue
        b = boxes[n - 1]
        if b.type == "secret":
            talk.steps.append(Step(b, "hand"))
            continue
        if b.type == "check":
            if norm(b.name) and v.lower() not in ("否", "不", "0", "false", "no"):
                talk.steps.append(Step(b, "tick", b.name, opt=b.el))
            continue
        step, _ = _write(b, v)
        bits = [c for c in norm(_digits(v))]
        if step is not None and (b.type != "text" or sum(c in said for c in bits) >= 0.8 * len(bits)):
            talk.steps.append(step)
    return talk
