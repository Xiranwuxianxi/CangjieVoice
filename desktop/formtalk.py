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

from . import draft
from .forms import EDITABLE_ROLES, is_sensitive_field
from .protocol import ElementTable, UIElement

LIVE_S = 300.0        # 填完一栏以后，多久之内还记得这张表
ANSWER_S = 120.0      # 问了“邮箱填什么”，多久之内他光说一个值算是在答
MAX_SAID = 400

# ---------------------------------------------------------------- 每一栏是问什么的

# 种类: (跟他说话时叫什么, 中文写法, 英文写法)
KINDS: Dict[str, Tuple[str, str, str]] = {
    "name": ("名字", "姓名 名字 全名 真名 真实姓名 名称 联系人 申请人 报名人 参赛者 称呼 中文名 英文名 学生姓名 家长姓名 监护人 监护人姓名 患者姓名 就诊人 乘客姓名 旅客姓名 乘机人 入住人 投保人 被保险人 法人 法定代表人 推荐人 介绍人 邀请人 负责人 经办人", "patient name|passenger name|guest name|student name|parent name|guardian name|guardian|referred by|referrer|name|full name|your name|real name|contact name|contact person|fullname"),
    "urgent": ("紧急联系人", "紧急联系人 紧急联络人", "emergency contact|emergency contact name"),
    "surname": ("姓", "姓氏", "last name|surname|family name|lastname"),
    "given": ("名", "", "first name|given name|given names|forename|forenames|firstname|forename"),
    "user": ("用户名", "用户名 用户名字 用户名称 用户昵称 账号 帐号 账户 帐户 账户名 登录名 登陆名 昵称 网名 用户id", "username|user name|user id|userid|login|login name|login id|account|account name|nickname|nick name|screen name|display name|handle"),
    "email": ("邮箱", "邮箱 电子邮箱 邮箱地址 电子邮箱地址 电子邮件 电子邮件地址 邮件地址 电邮 邮件 邮箱号", "email|e mail|email address|e mail address|mail"),
    "phone": ("电话", "手机 手机号 手机号码 电话 电话号 电话号码 联系电话 联系方式 座机 固话 移动电话", "phone|phone number|mobile|mobile number|mobile phone|cell phone|cell|telephone|tel|contact number|telephone number"),
    "company": ("公司", "公司 公司名 公司名称 单位 单位名称 工作单位 雇主 雇主名称 企业 企业名称 机构 机构名称 组织 所在公司 就职公司", "company|company name|organization|organisation|employer|workplace|business name"),
    "dept": ("部门", "部门 所在部门 科室", "department|dept|team"),
    "job": ("职位", "职位 岗位 头衔 职务 职称 应聘职位 应聘岗位 期望职位 求职意向 职业", "job title|position|occupation|role|job"),
    "address": ("地址", "地点 活动地点 会议地点 集合地点 地址 详细地址 住址 收货地址 收件地址 联系地址 家庭地址 家庭住址 居住地 居住地址 现居地 现住址 通讯地址 街道 街道地址", "address|street|street address|address line 1|home address|mailing address|shipping address|delivery address"),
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
    "title": ("标题", "标题 主题 题目 会议名称 活动名称 项目名称 作品名称 课程名称", "event name|project name|meeting title|subject|title|topic|headline"),
    "sender": ("寄件人", "寄件人 发件人 寄货人", "sender|sender name"),
    "to": ("收件人", "收件人 收货人 签收人 抄送", "to|cc|recipient|recipients|recipient name|receiver|consignee"),
    "birthday": ("生日", "生日 出生日期 出生年月 出生年月日 出生时间", "birthday|date of birth|birth date|birthdate|dob"),
    "depart": ("出发日期", "出发日期 出发时间 去程日期 离开日期", "departure date|depart date|leaving on"),
    "back": ("返回日期", "返回日期 返程日期 回程日期 返回时间", "return date"),
    "checkin": ("入住日期", "入住日期 入住时间", "check in|check in date|arrival date"),
    "checkout": ("离店日期", "离店日期 退房日期 离店时间", "check out|check out date"),
    "issued": ("签发日期", "签发日期 发证日期 办证日期", "date of issue|issue date|issued on"),
    "expiry": ("到期日期", "到期日期 失效日期 到期日", "date of expiry|date of expiration|passport expiry"),
    "begin": ("开始日期", "开始日期 入职日期 到岗日期 到岗时间 入职时间 可入职时间 起始日期 起租日期 生效日期", "start date|available from|from date"),
    "finish": ("结束日期", "结束日期 离职日期 截止日期", "end date|to date"),
    "date": ("日期", "日期 预约日期 就诊日期 毕业时间 入学时间 参加工作时间", "date|appointment date|graduation date|preferred date"),
    "measure": ("里程", "里程 行驶里程 公里数 面积 建筑面积 使用面积 套内面积", "mileage|area|floor area"),
    "year": ("年份", "年份 出版年份 入学年份 毕业年份 年度", "year|graduation year|year of graduation"),
    "temp": ("体温", "体温", "temperature|body temperature"),
    "time": ("时间", "时间 预约时间 开始时间 结束时间 上门时间 取件时间 会议时间 活动时间", "time"),
    "age": ("年龄", "年龄 年纪 岁数", "age"),
    "gender": ("性别", "性别", "gender|sex"),
    "count": ("人数", "人数 数量 库存 库存数量 件数 随行人数 份数 房间数 成人数 儿童数 天数 晚数 成人 儿童 婴儿", "adults|children|rooms|nights|number of nights|number of rooms|quantity|qty|number of guests|number of people|guests"),
    "salary": ("薪资", "薪资 期望薪资 期望薪水 薪水 月薪 工资 月收入 年收入 收入 年薪", "salary|expected salary|monthly income|annual income|income|household income"),
    "idno": ("证件号", "身份证 身份证号 身份证号码 证件号 证件号码 护照号 护照号码 护照", "id number|passport number|passport no|passport|national id"),
    "years": ("工作年限", "工作年限 经验年限 从业年限 工作年数 工龄 司龄 教龄 驾龄 经验年数 从业时间", "years of experience|years experience|years of work experience|experience years|total experience|work experience years"),
    "blood": ("血型", "血型", "blood type|blood group"),
    "height": ("身高", "身高", "height"),
    "weight": ("体重", "体重 重量 毛重 净重", "weight"),
    "health": ("病史", "过敏史 过敏药物 药物过敏 过敏源 过敏原 病史 既往病史 症状 主诉 病情 病情描述 正在服用的药物 用药情况", "allergies|known allergies|drug allergies|medical history|symptoms|current medications|medications|reason for visit"),
    "hospital": ("医院", "医院 就诊医院", "hospital|clinic"),
    "doctor": ("医生", "医生 主治医生 就诊医生", "doctor|physician|doctor name"),
    "insure": ("医保号", "医保号 医保卡号 社保号 社保卡号 保单号 保险单号", "insurance number|policy number|member id|insurance id"),
    "head": ("发票抬头", "发票抬头 抬头 开票单位", "invoice title|bill to|billing name"),
    "taxno": ("税号", "税号 纳税人识别号 统一社会信用代码 信用代码", "tax id|tax number|vat number|vat id|tax identification number"),
    "bank": ("开户行", "开户行 开户银行 开户网点", "bank name|bank"),
    "amount": ("金额", "金额 价格 预算 报销金额 费用 单价 总价 总金额 租金 房租 月租 押金 定金 运费 每月支出 人均消费", "amount|price|budget|cost|total amount"),
    "plate": ("车牌号", "车牌号 车牌 车牌号码", "license plate|plate number|license plate number"),
    "flight": ("航班号", "航班号 航班 车次", "flight number|flight no|train number|flight"),
    "from": ("出发地", "出发地 始发地 出发城市 出发站", "departure city|origin|leaving from|from"),
    "dest": ("目的地", "目的地 到达城市 到达地 到达站", "destination|arrival city|going to"),
    "room": ("房间号", "房间号 门牌号 宿舍号 房号 会议室 会议室号 教室 教室号 座位号 桌号", "room number|apartment|apt|suite|unit number"),
    "order": ("单号", "订单号 快递单号 运单号 单号 订单编号", "order number|tracking number|order id"),
    "invite": ("邀请码", "邀请码 推荐码 优惠码 兑换码", "invite code|invitation code|referral code|coupon code|promo code"),
    "relation": ("关系", "关系 与本人关系 与患者关系 与申请人关系", "relationship|relation"),
    "language": ("语言", "语言 外语 母语 外语水平", "language|languages|native language|preferred language"),
    "skill": ("技能", "技能 专业技能", "skills|skill"),
    "ielts": ("雅思成绩", "雅思 雅思成绩 雅思分数", "ielts|ielts score"),
    "toefl": ("托福成绩", "托福 托福成绩 托福分数", "toefl|toefl score"),
    "score": ("成绩", "成绩 绩点 分数 总分 评分", "gpa|score"),
    "size": ("尺码", "尺码 尺寸 鞋码", "size"),
    "marital": ("婚姻状况", "婚姻状况 婚姻", "marital status"),
    "party": ("政治面貌", "政治面貌", "political status"),
    "source": ("了解渠道", "了解渠道 来源", "how did you hear about us|referral source"),
    "fax": ("传真", "传真 传真号", "fax|fax number"),
    "nation": ("民族", "民族", "ethnicity"),
    "native": ("籍贯", "籍贯 户籍", "hometown"),
    "hobby": ("爱好", "爱好 兴趣 兴趣爱好 特长", "hobby|hobbies|interests"),
    "note": ("备注", "备注 留言 说明 简介 描述 内容 正文 自我介绍 个人简介 个人介绍 意见 建议 反馈 理由 原因 申请理由 工作经历 工作经验 项目经历 教育经历 补充说明 自我评价 签名 个性签名 事由 来访事由 出行目的 求职信 特殊要求 议程 配送说明 介绍 店铺介绍 经过 事故经过 短评 评语 感想",
             "note|notes|comment|comments|message|description|bio|remark|remarks|details|feedback|suggestion|suggestions|about you|about me|cover letter|additional information|reason|summary|purpose|purpose of visit|special requests|special requirements|anything else|instructions|delivery instructions|special instructions|agenda|notes for driver"),
    "password": ("密码", "密码 口令 登录密码 支付密码", "password|passcode|passwd|pass word|pin"),
    "code": ("验证码", "验证码 校验码 动态码 短信验证码 图形验证码", "verification code|captcha|otp|one time code"),
    "pay": ("卡号", "银行卡 银行卡号 银行账号 银行账户 收款账号 卡号 信用卡 信用卡号 有效期 安全码 持卡人", "bank account|bank account number|account number|iban|routing number|card number|credit card|cvv|cvc|security code|expiry|expiry date|expiration date|cardholder name|name on card"),
}
_DATES = frozenset({"issued", "expiry", "birthday", "date", "depart", "back", "checkin", "checkout", "begin", "finish"})
SECRET = frozenset({"password", "code", "pay"})
_SECRET_NAME = re.compile(r"信用卡|银行账[号户]|收款账号|account number|iban|routing number|安全码|持卡人|card ?holder|name on card|card number|security code|expir(?:y|ation)", re.I)
_PROSE = frozenset({"health", "note"})                                       # 一整段话：逗号、别的栏的名字都可能是内容
_NAMES_ONLY = frozenset({"name", "surname", "given", "to", "doctor", "urgent"})      # 人名里没有数字
_LONG = frozenset({"note", "head", "hospital", "bank", "address", "company", "school", "title", "job"})      # 里面常常带着别的栏的名字（“大学城”“城市广场”）
_SHAPED = _DATES | frozenset({"email", "phone", "age", "gender", "zip", "qq", "count", "idno"})      # 看样子就知道对不对
# 数字、号码、网址：光答一个值，样子不对就不是在答它。_SOFT 里的，点了名说的可以写成别的（“薪资填面议”）
_SOFT = frozenset({"year", "temp", "measure", "ielts", "toefl", "salary", "years", "amount", "height", "weight", "score", "room", "size", "blood", "insure", "sid", "wechat", "invite", "order"})
_PLAIN = _SHAPED | {"temp", "amount", "salary", "issued", "expiry", "measure", "ielts", "toefl", "score", "years", "height", "weight", "taxno", "plate"}      # 名字和值连着念、没说“是”，也认得出是在填
_STRICT = _SHAPED | _SOFT | {"website", "taxno", "plate", "flight", "fax"}
_CHOICE = frozenset({"years", "blood", "relation", "language", "size", "marital", "party", "source", "gender", "degree", "province", "city", "district", "country", "nation", "count", "time", "grade"})
# 他说的那栏页面上没有，就看这几种
_NEXT_BEST = {"name": ("user", "to"), "user": ("name", "email", "phone"), "address": ("city",), "city": ("address",), "birthday": ("date",), **{k: ("date",) for k in ("depart", "back", "checkin", "checkout", "begin", "finish")},
              "email": ("user",), "phone": ("user",), "job": ("title",), "surname": ("name",), "given": ("name",), "to": ("name",), "sender": ("name",)}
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
    r"editor content|code editor|代码(?:编辑|框|区|块)|^(?:在?此?处?(?:输入|编写|写))?代码$|screen reader|terminal|控制台", re.I)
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


def on_top(els: Sequence[UIElement], pixels) -> List[UIElement]:
    """弹出来的对话框盖着原来的页面：底下那一层是暗的，留下亮的这一层。看不出来就原样还回去。"""
    put = [(i, e) for i, e in enumerate(els) if (e.is_input or (e.role or "").lower() in EDITABLE_ROLES) and e.bounds[2] >= 20 and e.bounds[3] >= 12]
    if pixels is None or len(put) < 2:
        return list(els)
    high, wide = pixels.shape[:2]

    def light(b) -> float:      # 框里头底色有多亮：字、光标只占一小半，取中间那个数
        x, y, w, h = b
        cut = pixels[max(0, y + h // 4):min(high, y + h - h // 4):3, max(0, x + 4):min(wide, x + w - 4):5, :3]
        if not cut.size:
            return -1.0
        n = max(1, cut.shape[1] // 6)      # 对话框只压着它一半：两头和中间各看一眼，最暗的那处才是它
        return min(float(sorted(part.reshape(-1).tolist())[part.size // 2]) for part in (cut, cut[:, :n], cut[:, -n:]))
    lit = [(i, e, light(e.bounds)) for i, e in put]
    lit = [x for x in lit if x[2] >= 0]
    if len(lit) < 2 or max(x[2] for x in lit) - min(x[2] for x in lit) < 40:
        return list(els)
    mid = (max(x[2] for x in lit) + min(x[2] for x in lit)) / 2
    ups, downs = [v for *_, v in lit if v > mid], [v for *_, v in lit if v <= mid]
    if max(ups) - min(ups) > 16 or max(downs) - min(downs) > 60:      # 花花绿绿的，不是一层暗一层亮
        return list(els)
    up = [(i, e) for i, e, v in lit if v > mid]
    first = max((i for i, _, v in lit if v <= mid), default=-1)
    top = [(i, e) for i, e in up if i > first] or up      # 对话框总是后画的：排在所有变暗的后面
    if min(i for i, _ in top) < first:
        return list(els)
    l, t = min(e.bounds[0] for _, e in top), min(e.bounds[1] for _, e in top)
    rr, bb = max(e.bounds[0] + e.bounds[2] for _, e in top), max(e.bounds[1] + e.bounds[3] for _, e in top)
    if not any(t - 25 <= e.center[1] <= bb + 25 for i, e, _ in lit if i <= first):
        return list(els)      # 上半页暗、下半页亮，各排各的：不是一层盖一层
    return [e for i, e in enumerate(els) if i > first and l - 80 <= e.center[0] <= rr + 80 and t - 160 <= e.center[1] <= bb + 200]


_SAY_NOTE = ((r"cover letter", "求职信"), (r"message|comment", "留言"), (r"feedback|suggest", "意见"), (r"about|bio", "自我介绍"), (r"descri|detail", "说明"), (r"reason|purpose", "原因"), (r"request|requirement", "特殊要求"))


def _short(name: str) -> str:
    """念给他听的名字：太长就截，英文不从词中间截断。"""
    if len(name) <= 18 or re.search(rf"[{_HAN}]", name):
        return name[:18]
    return name if len(name) <= 28 else re.sub(r"\s+\S*$", "", name[:28])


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
        if not kinds and re.match(r"请|enter|your", e.hint, re.I):      # 名字是“联系方式”，框里写着“请输入手机号”
            kinds = _read_name(e.hint)[1]
        kinds = kinds or (("note",) if e.multiline and e.name.strip() else ())      # 好几行的大框，问的是一段话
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
        b.say = b.name if own else next((zh for en, zh in _SAY_NOTE if b.kind == "note" and re.search(en, b.name, re.I)), "") or KINDS[b.kind][0] if b.kind else _short(b.name) if b.name else f"第{i + 1}个框"
        if b.type == "secret" and not own and b.kind not in SECRET:
            b.say = "密码" if not b.name else _short(b.name)
        if not own and b.kind and _CONFIRM.search(b.name):
            b.say = "确认" + b.say
    count: Dict[str, int] = {}
    for b in out:
        count[b.say] = count.get(b.say, 0) + 1
    for i, b in enumerate(out):
        if count[b.say] > 1:      # 两栏叫法一样，说出来分不清：念它自己的名字
            b.say = _short(b.name) if b.name and sum(x.name == b.name for x in out) == 1 else f"第{i + 1}个框"
    return out


# ---------------------------------------------------------------- 他说的值写成什么样

_D = {**dict(zip("零〇洞幺一二两三四五六七八九", "00011223456789")), "O": "0"}
_DH = "零〇洞幺一二两三四五六七八九"
_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_TAIL = re.compile(r"(?:[\s，,。.!！~～]|就可以了?|就行了?|就好了?|谢谢你?|吧|啊|呀|哦|呗|哈)+$")
_QUOTES = "“”\"'「」『』"


def _unquote(s: str) -> str:
    """两头的引号去掉；书名号括着整个的才去，“《三体》读后感”里的留着。"""
    s = s.strip().strip(_QUOTES)
    return s[1:-1].strip() if re.fullmatch(r"《[^《》]*》", s) else s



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


# 长的在前：“斜杠”要先于“杠”
_SPOKEN = ((r"双斜杠|两个斜杠", "//"), (r"反斜杠", r"\\"), (r"[斜写协鞋]杠|斜线", "/"), (r"下划线|下滑线|下华线|下横线|底线|底杠", "_"), (r"中划线|中横线|短横线|横杠|横线|短横|减号|连字符|杠", "-"),
           (r"艾特|爱特|圈[aA]|小老鼠|\bat\b|＠", "@"), (r"井号|井字号", "#"), (r"冒号", ":"), (r"加号", "+"), (r"等于?号", "="), (r"问号", "?"), (r"百分号", "%"), (r"星号", "*"), (r"[点典。．]|\bdot\b", "."),
           (r"康姆|抗姆|空姆", "com"), (r"空格", " "))
_MAILS = {"qq": "qq.com", "163": "163.com", "126": "126.com", "gmail": "gmail.com", "谷歌": "gmail.com", "outlook": "outlook.com", "hotmail": "hotmail.com", "foxmail": "foxmail.com",
          "sina": "sina.com", "新浪": "sina.com", "icloud": "icloud.com", "网易": "163.com"}


def _symbols(s: str) -> str:
    for pat, to in _SPOKEN:
        s = re.sub(rf"\s*(?:{pat})\s*", to, s, flags=re.I)
    return s


_SITE = re.compile(r"(?:https?://)?[\w-]+(?:\.[\w-]+)+(?::\d+)?(?:[/?#]\S*)?", re.A | re.I)
_UNIT_OF = {"measure": r"(?:公里|千米|平方米|平米|平方?|㎡)", "years": r"周?年(?:整|多|左右)?", "amount": r"(?:块钱?|元|人民币|美元|美金)?(?:整|左右)?(?:一个月|每个?月|一?月|一晚|一天)?", "height": r"(?:厘米|公分|cm)", "weight": r"(?:公斤|千克|kg|斤)", "score": r"分", "salary": r"(?:块钱?|元)?(?:一个月|每个?月|一?月|一年)?", "size": r"码", "room": r"(?:号房?|房间?|室)", "order": r"号?"}


def _amount(kind: str, s: str) -> str:
    """“五年”→ 5，“三到五年”→ 3-5，“一米七五”→ 175，“三点八”→ 3.8。不是数就回空串。"""
    t = re.sub(r"^(?:大概|大约|差不多|约|有|是|一共|总共|已经)+|(?:左右|上下|吧)$", "", s.strip())
    if kind == "height" and (m := re.fullmatch(rf"([一二两12])\s*[米.]\s*([{_DH}\d]{{1,2}})", t)):
        rest = _digits(m[2])
        return f"{_digits(m[1])}{rest if len(rest) == 2 else rest + '0'}"
    if kind in ("amount", "salary") and (m := re.fullmatch(rf"(.+?)[块元]([{_DH}\d]{{1,2}})(?:毛|角|分)?", t)) and (n := number(m[1].replace("两", "二") if m[1] == "两" else m[1])) is not None:
        return f"{n}.{_digits(m[2])}"      # “九块九”
    more = re.search(r"(?:以上|以下|以内|多)$", t)
    t = re.sub(rf"(?:{_UNIT_OF.get(kind, '')})?(?:以上|以下|以内)?$", "", t) if kind in _UNIT_OF else t
    t = re.sub(r"^两(?![百千万])", "二", t)
    one = lambda x: str(number(x)) if number(x) is not None else f"{number(m[1])}.{_digits(m[2])}" if (m := re.fullmatch(rf"(.+?)\s*[点.]\s*([{_DH}\d]+)", x)) and number(m[1]) is not None else ""      # noqa: E731
    if two := re.fullmatch(r"(.+?)\s*(?:到|至|-|~)\s*(.+)", t):
        a, b = one(two[1]), one(two[2])
        if a and b and two[1][-1] not in _UNITS and two[2][-1] in _UNITS and int(float(a)) < 10:      # “八到十千”不管，“一到两万”是 10000-20000
            a = str(int(float(a)) * _UNITS[two[2][-1]])
        return f"{a}-{b}" if a and b else ""
    got = one(t)
    return got + s.strip()[more.start() - len(s.strip()):] if got and more and more[0] != "多" else got


_CLOCK = re.compile(rf"(?P<day>.{{1,11}}?[天日号一二三四五六])?的?\s*(?P<part>早上|上午|中午|下午|傍晚|晚上?|凌晨)?\s*(?P<h>[{_DH}十两\d]{{1,3}})\s*[点:：]\s*(?:钟|整)?(?P<m>半|[一三]刻|[{_DH}十\d]{{1,3}}分?)?")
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
        s = re.sub(r"^(今|明|去|后)年", lambda m: f"{now.tm_year + dict(今=0, 明=1, 去=-1, 后=2)[m[1]]}年", s)
        if m := re.fullmatch(rf"(这|本|下)个?月([{_DH}十\d]{{1,3}})[号日]", s):
            y, m_ = divmod(now.tm_year * 12 + now.tm_mon - 1 + (m[1] == "下"), 12)
            s = f"{y}年{m_ + 1}月{number(m[2])}日"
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
    s = _unquote(str(raw or ""))
    if kind in _PROSE:
        return s.strip(" ，,"), ""
    if kind == "to" and re.search(r"艾特|爱特|小老鼠|圈[aA]|[@＠]|\bat\b", s):      # 收件人念的是邮箱地址
        kind = "email"
    s = _unquote(_TAIL.sub("", s)).strip(" ，,：:")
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
    if kind in ("phone", "zip", "qq", "idno", "fax"):
        if kind == "zip" and re.fullmatch(r"[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}|[A-Z]\d[A-Z]\d[A-Z]\d", t := re.sub(r"\s+", "", _digits(s)).upper()):      # 英国、加拿大的带字母
            return f"{t[:-3]} {t[-3:]}", ""
        kind = "phone" if kind == "fax" else kind
        t = re.sub(r"[\s，,、.。()（）]+", "", _digits(re.sub(r"^加|\s*加(?=8|八)", "+", s)))
        t = re.sub(r"(?<=\d)[-—](?=\d)", "-", t)
        short, most = {"phone": (5, 20), "zip": (4, 10), "qq": (5, 12), "idno": (6, 20)}[kind]
        if re.fullmatch(r"\+?\d[\d-]*[Xx]?" if kind != "idno" else r"[A-Za-z]?\d+[Xx]?", t):
            return (t.upper() if kind == "idno" else t, "") if short <= len(t) <= most else ("", f"{KINDS[kind][0]}没听全，再说一遍？")
        return "", ""
    if kind in _DATES:
        s = re.sub(r"(?:入住|离店|退房|出发|返回|回来?|走|到|开始|结束)$", "", s)
        t = _date(re.sub(r"(?:出生|生日|生的?|那天)$", "", s), kind, hint)
        return t, "" if t else "是哪年哪月哪日？" if re.search(r"月", s) else ""
    if kind == "age":
        if half := re.fullmatch(rf"([{_DH}十两\d]{{1,3}})岁半", s):
            return f"{number(half[1].replace('两', '二'))}.5", ""
        n = number(re.sub(r"(?:周?岁|了)+$", "", re.sub(r"^今年", "", s)).strip())
        return (str(n), "") if n is not None and 0 < n < 130 else ("", "")
    if kind == "count":
        n = number(re.sub(r"[个位人件份名张间晚天套]+$", "", re.sub(r"^(?:大概|大约|差不多|约|一共|总共)+|(?:左右|上下|吧)$", "", s)).replace("两", "二"))
        return (str(n), "") if n is not None else ("", "具体是多少？" if re.search(rf"[{_DH}十百\d](?:多|几|来)", s) else "")
    if kind == "time" and (day := _date(s, "date", "")):
        return day, ""
    if kind == "time" and (m := _CLOCK.fullmatch(s)):
        day = _date(m["day"], "date", "") if m["day"] else ""
        h, late = number(m["h"].replace("两", "二")), re.match(r"下午|傍晚|晚上?", m["part"] or "")
        n = 30 if m["m"] == "半" else {"一": 15, "三": 45}.get(m["m"][0], 0) if m["m"] and m["m"].endswith("刻") else number(m["m"].strip("分零")) if m["m"] else 0
        if h is not None and h < 24 and n is not None and n < 60 and (day or not m["day"]):
            late = late or not m["part"] and 1 <= h <= 6      # 光说“四点”，约的多半是下午；念回去他听得见
            return f"{day} {h + 12 if late and h < 12 else h:02d}:{n:02d}".strip(), ""
    if kind == "gender":
        g = _same_word(s)
        return (g, "") if g in ("男", "女") else ("", "")
    if kind == "weight" and (m := re.fullmatch(r"(.+?)(?<!公)斤", s)) and (n := _amount(kind, m[1])):      # “一百斤”：按公斤填的表要除二
        if re.search(r"kg|公斤|千克", hint, re.I) or not re.search(r"斤", hint):
            half = float(n) / 2 if re.fullmatch(r"[\d.]+", n) else 0
            return (f"{half:g}" if re.search(r"kg|公斤|千克", hint, re.I) and half else f"{n}斤"), ""
        return n, ""
    if kind in ("salary", "years", "amount", "height", "weight", "score", "ielts", "toefl", "measure"):
        return _amount("score" if kind in ("ielts", "toefl") else kind, s) or ("面议" if s == "面议" else ""), ""
    if kind == "year":
        return (_digits(m[1]), "") if (m := re.fullmatch(rf"([{_DH}\d]{{4}})\s*(?:年|届|级)?", s)) else ("", "")
    if kind == "temp":      # “三十八度五”
        m = re.fullmatch(rf"([{_DH}十\d]{{1,3}}(?:[点.][{_DH}\d]{{1,2}})?)\s*(?:摄氏)?度?\s*([{_DH}\d])?", re.sub(r"度半$", "度五", s))
        n = _amount("score", m[1]) if m else ""
        return (n + (f".{_digits(m[2])}" if m[2] else ""), "") if n else ("", "")
    if kind == "" and re.fullmatch(rf"[{_DH}\d][{_DH}\d\s-]{{3,}}", s) and re.search(rf"[{_DH}]", s):      # 一串号码：“九七八七五零……”
        return re.sub(r"\s+", "", _digits(s)), ""
    if kind == "blood":
        m = re.fullmatch(r"(A\s?B|[ABO0欧])\s*型?(?:血)?", s, re.I)
        return (m[1].upper().replace(" ", "").replace("0", "O").replace("欧", "O") + "型", "") if m else ("", "")
    if kind == "website":
        t = re.sub(r"\s+", "", _symbols(re.sub(r"(?<![A-Za-z])w\s*w\s*w(?![A-Za-z])|三个\s*w|三\s*w", "www", s, flags=re.I)))
        t = re.sub(rf"[{_DH}]+", lambda m: _digits(m[0]), t)
        return (t, "") if _SITE.fullmatch(t) else ("", "网址没听全，整个再说一遍？" if re.search(r"[A-Za-z]", t) and "." in t else "")
    if kind == "room" and re.fullmatch(r"[A-Za-z]{3,}\s+[A-Za-z0-9-]{1,6}", s):
        return s, ""      # “Flat 3B”
    if kind in ("sid", "wechat", "order", "insure", "invite", "taxno", "flight", "room", "size", "plate"):      # 编号、号码：字母数字连着的
        t = re.sub(r"\s+", "", _symbols(re.sub(rf"(?:{_UNIT_OF.get(kind, '(?!)')})$", "", s)))
        t = re.sub(rf"[{_DH}]+", lambda m: _digits(m[0]), t)
        if kind == "plate":
            return (t.upper(), "") if re.fullmatch(rf"[{_HAN}]?[·.]?[A-Za-z][·.]?[A-Za-z0-9]{{4,6}}[{_HAN}]?", t) else ("", "")
        if kind in ("room", "size") and number(t) is not None:
            return str(number(t)), ""
        return (t.upper() if kind in ("taxno", "flight") else t, "") if re.fullmatch(r"(?=.*[A-Za-z0-9])[A-Za-z0-9_\-/#.+]{1,32}", t) and (kind in ("wechat", "size", "invite") or re.search(r"\d", t)) else ("", "")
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
    if kind in ("name", "user", "given", "surname", "") and (word := spelled(s)):
        return word, ""
    if re.search(r"[A-Za-z]", s) and re.search(r"空格|斜杠|横杠|减号|井号|加号|冒号|下划线", s) and not re.search(rf"[{_HAN}]", t := re.sub(rf"[{_DH}]+", lambda m: _digits(m[0]), _symbols(s))):
        return t if kind != "user" else re.sub(r"\s+", "", t), ""      # 整个都是字母和念出来的符号
    if kind == "user":
        t = re.sub(rf"(?<=[A-Za-z0-9_])\s*([{_DH}]+)", lambda m: _digits(m[1]), re.sub(r"下划线", "_", s))
        return re.sub(r"\s+", "", t), ""
    if not re.search(r"[A-Za-z0-9]", s):
        s = re.sub(r"\s+", "", s)
    return s, ""


# 选项里的同一个意思
_SAME = (("邮箱", "邮件", "电子邮件", "email", "e-mail"), ("电话", "打电话", "phone", "phone call"), ("男", "男性", "男生", "男的", "男士", "先生", "男孩", "male", "man", "m", "mr", "mr."), ("女", "女性", "女生", "女的", "女士", "小姐", "女孩", "female", "woman", "f", "ms", "ms.", "mrs"),
         ("是", "有", "需要", "要", "可以", "能", "yes", "y"), ("否", "不是", "没有", "无", "不需要", "不要", "不可以", "不能", "no", "n"), ("本科", "学士", "大学本科", "大学", "bachelor", "bachelor's", "bachelors", "bachelor's degree"),
         ("硕士", "研究生", "硕士研究生", "master", "master's", "masters", "master's degree"), ("博士", "博士研究生", "phd", "doctor", "doctorate"), ("大专", "专科", "associate"), ("高中", "high school"),
         ("中国", "中国大陆", "中华人民共和国", "china", "mainland china"), ("美国", "united states", "usa", "united states of america"), ("英国", "united kingdom", "uk"), ("全职", "full-time", "full time"), ("兼职", "part-time", "part time"), ("实习", "internship", "intern"), ("合同工", "合同制", "contract", "contractor"), ("已婚", "married"), ("未婚", "单身", "single"),
         ("离异", "离婚", "divorced"), ("保密", "不方便透露", "不愿透露", "prefer not to say", "other", "其他"))
_SAME_OF = {w: g[0] for g in _SAME for w in g}
_TICK_SAME = ((r"同意|协议|条款|隐私|agree|accept|terms|privacy|policy|consent",), (r"记住|保持登录|remember|keep me|stay signed",), (r"订阅|推广|邮件通知|newsletter|subscribe|updates|offers|marketing",), (r"在职|至今|currently work|present",))


def _same_word(s: str) -> str:
    t = re.sub(r"\s+", " ", str(s or "").strip().lower()).strip("。.，, ")
    return _SAME_OF.get(t, t)


def option(options: Sequence[UIElement], said: str) -> Optional[UIElement]:
    """他说的是哪一项；拿不准（两项都像）回 None。"""
    s = re.sub(r"^(?:是|选|用|通过|那个|这个)+|(?:那个|这个|那一?项|联系|的)$", "", _TAIL.sub("", str(said or "")).strip()) or str(said or "")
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
    if n:
        return options[n - 1] if n <= len(options) else None
    from .dropdown import minutes
    if (t := minutes(s)) is not None:      # “14:00”和“下午2:00”是一回事
        hits = [o for o in options if minutes(o.name) == t]
        return hits[0] if len(hits) == 1 else None
    if (n := number(re.sub(r"(?:周?年|周?岁|人|个|元|块|k|千)$", "", s))) is not None:      # “五年”落在“3-5年”“5年以上”哪一档
        hits = [o for o in options if (span := _span(o.name)) and span[0] <= n <= span[1]]
        return hits[-1] if hits and (len(hits) == 1 or _span(hits[-1].name)[0] == n) else None
    same = _sound(s)      # 听成了同音字：“浙将”
    hits = [o for o in options if same and (_sound(o.name) == same or _sound(re.sub(r"(?:省|市|区|县|自治区|型|族)$", "", o.name.strip())) == same)]
    return hits[0] if len(hits) == 1 else None


def _span(name: str) -> Optional[Tuple[float, float]]:
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(name).replace(",", ""))]
    if len(nums) == 2 and re.search(r"[-~～—–至到]", name):
        return nums[0], nums[1]
    if len(nums) == 1:
        return (nums[0], 1e12) if re.search(r"以上|及以上|\+|more|over", name, re.I) else (0, nums[0]) if re.search(r"以下|以内|不到|less|under", name, re.I) else (nums[0], nums[0])
    return None


def _sound(s: str) -> str:
    """不带声调的拼音；有认不出的字就回空串。"""
    han = re.sub(rf"[^{_HAN}]", "", str(s or ""))
    if not 2 <= len(han) <= 10:
        return ""
    from heard import fold
    from .phonetic import table
    t = table()
    got = [fold(t.get(c, "")) for c in han]      # 平翘舌、前后鼻音听混了也算
    return " ".join(got) if all(got) else ""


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
    warned: str = ""                  # 说过“密码还空着”了：他再说一遍就照办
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
    doubt: bool = False               # 光说了几个字，不太像这一栏的内容：先问清楚再写
    send: str = ""                    # 要按的按钮：“提交”“下一步”
    held: bool = False                # 写着邮件，他说“先别发，我再看看”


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
_VERB = r"(?:叫做?|是(?!不是)|为|等于|填(?:成|上|写|入|的是|个)?|写(?:成|上|的是|作|个)?|输入?|打上|录入|改(?:成|为|回|一下[，,\s]*改?成?)?|换(?:成|为)|变成|选(?:择|成|上|中(?![国文学专等级间])|个)?|用|设(?:成|为|置为)|[:：=])"
_HELPS = r"(?:我|就|要|也|先|请|帮我|给我|再|都|应该|这次|全部)"
_LINK = re.compile(rf"(?P<at>\s*{_WHERE}+(?=\s*[，,]?\s*(?:{_WRONG})?{_HELPS}*{_VERB}))?\s*[，,]?\s*(?P<wrong>{_WRONG}(?=\s*{_HELPS}*{_VERB}))?(?P<v>(?:[\s，,]*{_HELPS}*{_VERB})+)?[\s，,:：]*", re.I)
_FILLER = r"(?:我的|他的|她的|它的|你的|本人的?|对方的?|把|将|给|在|那个|这个|那|这|然后|还有|接着|最后|首先|另外|以及|和|跟|帮我|请|麻烦你?|填上|填|写|改|选择|选|就|的|输入|一下|嗯|呃|啊|哦|再|先|新的?|个人|也|都|顺便|第[一二三四五]|不对|错了|不是|哎|是)"
_LEFT = re.compile(rf"(?:^|[\s，,。；;、:：！!])(?:{_FILLER}[\s，,]*)*$")
_COMMA = re.compile(r"[，,；;。！!\n]+")
_NTH = re.compile(r"第([一二两三四五六七八九十\d]{1,3})(?:个|栏|项|格)?(?:输入)?(?:框|空|栏|项|格)?(?=\s*(?:里面?|就|要)*(?:填|写|输|选(?!项)|改|是|叫))")
_POINT = re.compile(r"(?P<next>(?:再)?下一?(?:个(?!月|星期|礼拜|周)|栏|项|格)(?:输入)?(?:框|空|栏|项|格)?)|(?P<back>上一?(?:个|栏|项|格)(?:框|空)?|刚才那一?(?:个|栏|项)(?:框)?|刚刚那一?(?:个|栏))|(?P<here>这里面?|这儿|这一?(?:栏|格|项|个(?:输入)?[框空])|此处|光标(?:这里|处|那里))")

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
                    r"一遍|文件|文档|表格|图片|截图|感叹号|[逗句问冒]号|^[进回]入|^恭喜|^听|^让|^放|^插|^掷|^搜|多久|调[到高低大小成窄宽]|改成|改得|换[首到一]|分[个一]|[插加]入?[一个]|导出|存成|另起|显示|恢复|标为|统一成|录[一个]|启动|设置|锁个|静个?音|暂停|保存|看看|听听|念念|欣赏|有请|请从|选中|菜单|[关开]一下|关了|进一下|多长时间|几[天个]|会不会|[加减乘除]以?[一二三四五六七八九十]|屏$|亮一点|大声|小声|小点声|桌[面布]|微信|打印|多少|就睡|收看|坐$|清晰度|在哪|哪种|星期几|回车|十秒|[退翻]|没有$|[一有]点(?:儿)?$")
_PRONOUN = re.compile(r"[你我他她]|这个|那个|大家|还是|今天|明天|昨天|最近|分钟|[吧啊吗呢]$|好(?:看|累|吵)|有点")
_OTHER_PLACE = re.compile(r"地址栏|搜索[框栏]|公式栏|标题栏|聊天框|弹幕|代码框|评论区|终端")
_NO_GOOD = re.compile(r"^(?:好|完|对|错|过|得|不|没)(?:了|吗|的|没|好|对|错)*$|^(?:一下|一遍|它|这个|那个|啊|呀|吧)+$")
_BYE = re.compile(r"(?:好了?[，,\s]*)?(?:就(?:这样|这些|这么多|到这)|填(?:好|完)了|好了|可以了|没了|没有了|不填了|先不填了?|先(?:这样|到这)|到此为止|完了|不用填了?|不用了|算了|(?:其他|其它|其余|剩下|后面|别)的?(?:的)?(?:我|都|先|就)*(?:自己|不用|先不|不填|不要).*)(?:吧|啊|儿|里|了)*")
_SKIP = re.compile(r"(?:这个|这一?[栏项个]|它)?(?:先|就|都)?(?:跳过|不填|空着|不用填|留空|略过|没有|不写|不要填|下一[个栏项])(?:吧|了|它|这个|这一?[栏项]|啊)*")
_REDO_V = r"(?:重新|从新|重|从|虫|崇|冲|再)(?:来?填写?|来?写|输入?|打|说|念|来|录)"
_REDO = re.compile(rf"(?:(?:不对|错了|不是|哎|不行|写错了|填错了|听错了)[\s，,。]*)*(?:帮我|给我|请)?(?:把|将|给)?(?P<w>[^，,。]{{0,14}}?)(?:给我|帮我|要|得|再)?{_REDO_V}(?:(?:成|为|上|个|一?下|一遍|一次|过|[\s，,：:])*(?P<v>.*))?")
_COMPLAIN = re.compile(r"(?P<w>[^，,。]{0,8}?)(?:还是|又|也|都|给我|你)*(?:没听(?:准|清楚?|对|懂|见)|听错|写错|填错|打错|搞错|弄错|(?<![不没点])错|不对|不是(?:这个|的)?)(?:了|啊|吧|呀|的|呢)*")
WIPE = "\0"      # memo.choose 里要写的是这个：问的是清不清空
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
    (r"我叫(?![你他她它谁别])做?", "name"), (r"(?:我)?(?:家)?(?:孩子|宝宝|女儿|儿子|小孩)(?:的?名字)?叫(?!什么|谁|你|他|她|人|车|外卖|一[下声])", "name"), (r"(?:我)?今年(?=\s*[\d零一二两三四五六七八九十]+\s*周?岁)", "age"), (r"我?(?:现在|目前)?(?:家)?住(?![了过着宿院校满几多这那得])在?", "address"), (r"我(?:现在|目前)?(?:就职于|任职于|在)(?=[^，,。]{2,20}(?:上班|工作))", "company"),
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
    stop: int = 0                     # 名字这几个字到哪儿为止（end 是值从哪儿开始）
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
    quals = sorted({b.qual for b in boxes if b.qual and re.search(rf"[{_HAN}]", b.qual)} | {"家长", "监护人", "父亲", "母亲", "爸爸", "妈妈", "配偶", "推荐人", "担保人", "收件人", "寄件人", "开票", "备用", "紧急联系人", "紧急", "公司", "单位", "家庭", "工作", "个人", "第二", "另一个"}, key=len, reverse=True)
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
    if kind not in _PLAIN:
        return False
    v = _first_part(kind, value.strip(" ，,"))[0]
    if tidy(kind, v)[0]:
        return True
    m = _TERM.search(v, 1)      # “寄件人电话13800138000收件人姓名……”：到下一个栏名为止
    return m is not None and bool(tidy(kind, re.sub(r"(?:收件|寄件|联系|家长|的)+人?的?$", "", v[:m.start()]))[0])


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
        if keep and (keep[-1].kind in ("email", "website") or keep[-1].kind == "to" and re.search(r"艾特|爱特|[@＠]", s[keep[-1].end:h.start])) and h.kind in ("qq", "email", "website", "user") and not re.search(r"[，,。；;]\s*(?:%s)*$" % _FILLER, s[:h.start]):
            continue      # “abc 艾特 qq 点 com”里的 qq
        link = _LINK.match(s, h.end)
        value_at, linked = link.end(), bool(link["v"] or link["at"] or link["wrong"]) or h.linked
        if h.kind == "address" and (at := re.match(r"(?:就|定)?在(?=\S{2})", s[value_at:])):      # “地点在图书馆二楼”
            value_at, linked = value_at + at.end(), True
        left, prev = _LEFT.search(s[:h.start]) is not None, keep[-1] if keep else None
        gap = s[begin:h.start] if prev is not None else ""
        if prev is not None and not re.sub(rf"(?:{_FILLER}|[\s，,])+", "", gap) and not h.lone:
            if prev.kind in _PROSE and prev.linked:
                continue      # “备注写电话打不通就发短信”：是内容
            if not prev.kind.startswith("#") and not prev.linked and not re.search(r"[，,。；;]", s[prev.stop:h.start]):      # “公司电话”：前一个只是在说哪个电话
                keep.pop()
                h = _Hit(prev.start, h.end, s[prev.start:h.end], h.kind, norm(prev.word), h.box)
                prev = keep[-1] if keep else None
                left = True
        rest = s[value_at:]
        if prev is not None and h.word == prev.word and gap.strip() and not re.search(r"[，,。；;\s]$", gap) and not linked and re.match(r"[，,。；;\s]|$", rest):
            continue      # “出版社作家出版社”：后一个是名字里的
        if prev is None:
            ok = left
        elif prev.kind in _PROSE:
            ok = left and linked and re.search(r"[，,。；;\s]\s*(?:然后|还有|再|把|我的)*$", s[:h.start]) is not None
        elif left:
            ok = linked or _shaped(h.kind, rest) or (strong or not prev.linked) and re.search(r"[，,。；;]\s*(?:%s)*$" % _FILLER, s[:h.start]) is not None or strong and prev.kind not in _LONG
        else:
            ok = not h.lone and (h.box is not None and len(h.word) >= 4 and re.search(rf"[{_HAN}]", h.word) is not None or linked and re.match(r"[\s，,]*(?:叫|是|为|填|写|改|选|[:：=])", s[h.end:]) is not None or _shaped(h.kind, rest) or strong and prev.kind not in _LONG)
        if ok and prev is not None and prev.linked and not linked and h.box is None and not _shaped(h.kind, rest) and not re.search(r"[，,。；;\s]$", s[:h.start]) \
                and (len(re.split(r"[，,。；;\s]", rest)[0]) < 2 or not any(h.kind in b.kinds for b in boxes)):
            continue      # “专业填应用语言学”：“语言”不是另一栏
        if not ok:
            continue
        h.stop, h.linked, h.end, begin = h.end, linked, value_at, value_at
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


_OTHER = re.compile(r"家长|监护人|父亲|母亲|爸爸|妈妈|配偶|推荐人|担保人|收件人|寄件人|紧急|备用|第二|另一个")


def _match(h: _Hit, boxes: Sequence[Box], used: Sequence[Box], memo: Optional[Memo]) -> Tuple[Optional[Box], List[Box]]:
    """他说的这一栏是页面上哪一栏。分不清时回候选。"""
    box, some = _match_any(h, boxes, used, memo)
    who = _OTHER.search(f"{h.qual} {h.word}")
    if box is not None and who and who[0] not in box.name and box.type != "check" and (box in used or memo is not None and memo.filled.get(box.key)):
        return None, []      # “家长电话”：这页只有他自己的手机，还填过了。家长那栏多半在下面，别把他的盖掉
    return box, some


def _match_any(h: _Hit, boxes: Sequence[Box], used: Sequence[Box], memo: Optional[Memo]) -> Tuple[Optional[Box], List[Box]]:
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
        if n and h.kind in ("to", "sender"):      # 页面上写的是“收件人姓名”
            some = [b for b in some if h.word[:2] in b.name]
        if h.qual:
            some = [b for b in some if h.qual in b.qual or h.qual in norm(b.name)] or [b for b in some if not b.qual] or some
        if memo is not None and len(some) > 1:      # 上次他管哪一栏叫这个
            some = [b for b in some if memo.called.get(b.key) == h.word] or some
        if len(some) > 1:
            some = [b for b in some if h.word.lower() == b.name.lower()] or [b for b in some if not b.qual] or [b for b in some if not _CONFIRM.search(b.name)] or some
        if len(some) > 1:
            some = [b for b in some if norm(h.word) in norm(b.name)] or some
        if len(some) > 1 and h.kind in ("name", "phone") and not _OTHER.search(f"{h.qual} {h.word}"):      # 没说是谁的，就是他（孩子）自己的
            some = [b for b in some if not _OTHER.search(b.name)] or some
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


def _write(box: Box, raw: str, word: str = "", append: bool = False, bare: bool = False) -> Tuple[Optional[Step], str]:
    """这一栏写这个值 →（步骤, 不成时要问他的）。"""
    if box.type == "secret":
        return Step(box, "hand", "", word), ""
    raw = str(raw or "").strip()
    if box.type == "radio":
        o = option(box.options, raw)
        return (Step(box, "tick", o.name.strip(), word, o), "") if o is not None else (None, f"{word or box.say}选{'还是'.join(o.name.strip()[:8] for o in box.options[:4])}？")
    if box.type == "pick":
        v = _TAIL.sub("", raw).strip(" ，," + _QUOTES)
        got = tidy(box.kind, v, f"{box.el.name} {box.el.hint}")[0] if box.kind in _DATES | {"gender", "count", "age", "time"} else v
        v = got or v
        if v and box.name and not re.search(rf"[{_HAN}]", box.name):      # 英文页面，选项也是英文的
            v = next((w.title() for g in _SAME if _same_word(v) == g[0] for w in g if w.isascii()), v)
        return (Step(box, "pick", v, word), "") if v else (None, "")
    why = ""
    for k in box.kinds or ("",):
        v, why2 = tidy(k, raw, f"{box.el.name} {box.el.hint} {box.el.value}")
        if v:
            return Step(box, "add" if append else "write", v, word), ""
        why = why or why2
    if not bare and box.kind in _SOFT and len(raw) <= 14 and not re.search(r"[，,]", raw):      # 点了名说的：“薪资填面议”“工作年限应届生”
        return Step(box, "write", _TAIL.sub("", raw).strip(), word), ""
    return None, why


_BUTTONS = (("提交", r"提交|submit|send|apply|报名|注册|完成|finish|done|sign ?up|register|create account"), ("注册", r"注册|sign ?up|register|create (?:an )?account|join"), ("报名", r"报名|enroll?|register|sign ?up|apply"),
            ("保存", r"保存|save"), ("下一步", r"下一步|下一页|继续|next|continue"), ("登录", r"登[录陆]|sign ?in|log ?in"), ("发送", r"发送|发出|send"), ("预约", r"预约|book|schedule"), ("申请", r"申请|apply"), ("完成", r"完成|finish|done|complete"),
            ("确认", r"确认|确定|confirm|ok(?:ay)?"), ("确定", r"确定|确认|ok(?:ay)?|confirm"))
_SEND = re.compile(rf"{_PLEASE}(?:可以|直接|就|好了?|填好了?|写好了?|没问题|[，,\s])*(?:点(?:一?下|击)?|按(?:一?下)?)?(?P<w>(?:确认|立即|马上)?(?P<k>提交|注册|报名|保存|下一步|登[录陆]|发送|预约|申请|完成|确认|确定)(?:申请|报名|注册|表单|信息|预约|登记|资料|问卷|反馈|并?继续)?|submit|next|sign ?up|register|save|send)(?:那?个?按钮|上去|掉|它|这个表单?|一下|吧|了|啊|呀|就行|\s)*", re.I)
COLD_SEND = frozenset({"提交", "注册", "报名", "保存", "下一步", "登录"})


def send_word(s: str) -> str:
    """“提交”“帮我点一下注册”→ 要按的是哪种按钮。别的话回空串。"""
    m = _SEND.fullmatch(s)
    if m is None:
        return ""
    k = (m["k"] or m["w"]).lower().replace("登陆", "登录")
    return k if m["k"] else next((n for n, pat in _BUTTONS if re.fullmatch(pat, k)), "提交")


def send_button(elements: Iterable[UIElement], word: str, said: str = "") -> Optional[UIElement]:
    """按哪一个：名字跟他说的一样的先选，再是同一个意思的（“提交”→ Submit）。几个都像，要按钮不要链接，要靠下的。"""
    pat, best = dict(_BUTTONS).get(word, word), None
    full = norm(said)
    for e in elements:
        role, n = (e.role or "").lower(), norm(e.name)
        if role not in ("button", "link", "splitbutton", "menuitem") or not e.enabled or not n or len(e.name.strip()) > 28:
            continue
        rank = 0 if n in full and word in n else 1 if n == word else 2 if word in n else 3 if re.fullmatch(rf"\W*(?:{pat})\b.*|.*(?:{pat})", e.name.strip(), re.I) and re.search(pat, e.name, re.I) else 9
        if rank < 9 and not re.search(r"取消|不|已有|have an account|with |用.{1,6}(?:登录|注册)", e.name, re.I):
            key = (role != "button", rank, -e.center[1])
            if best is None or key < best[0]:
                best = (key, e)
    return best[1] if best else None


# ---------------------------------------------------------------- 不说栏名、光说答案的：“不住宿”“已婚”“设为默认地址”

_NO = r"(?:不(?:需要|可以|用|要|想|会|是|能|行|接受|参加|同意)?|没有?|无需?|未|非|否|别)"
_YES = r"(?:需要|要|有|是|会|可以|能|接受|参加|同意|想要?|已经?)"


_ASK_EN = (("visa", "签证"), ("smok", "吸烟"), ("smok", "抽烟"), ("sponsor", "担保"), ("relocat", "搬家"), ("relocat", "异地"), ("insur", "保险"), ("invoice", "发票"), ("accommodat|housing|dorm", "住宿"), ("park", "停车"), ("pet", "宠物"),
           ("child|kid", "孩子"), ("member", "会员"), ("licen[sc]e", "驾照"), ("disab", "残疾"), ("vaccin", "疫苗"), ("vegetarian", "素食"), ("allerg", "过敏"), ("medica", "服药"), ("pregnan", "怀孕"), ("remote", "远程"), ("overtime", "加班"), ("travel", "出差"), ("degree", "学位"))


def _whether(b: Box) -> List[str]:
    """“是否需要住宿”问的是哪件事 →“住宿”。英文的问题给几个中文叫法。不是问是不是的回空的。"""
    asks = re.search(r"是否|有无|有没有|是不是|要不要|需不需要|能否|可否", b.name)
    yes_no = b.type == "radio" and {_same_word(o.name) for o in b.options} == {"是", "否"}
    if not asks and not yes_no:
        return []
    if not re.search(rf"[{_HAN}]", b.name):
        return [zh for en, zh in _ASK_EN if re.search(en, b.name, re.I)]
    return [re.sub(r"是否|有无|有没有|是不是|要不要|需不需要|能否|可否|需要|接受|[您你有吗要？?\s]|情况", "", b.name)]


def _choice(b: Box, yes: bool) -> Optional[Step]:
    if b.type == "pick":
        return Step(b, "pick", "是" if yes else "否")
    o = next((o for o in b.options if _same_word(o.name) == ("是" if yes else "否")), None)
    return Step(b, "tick", o.name.strip(), opt=o) if o is not None else None


def _shares(a: str, b: str) -> bool:
    return any(a[i:i + 2] in b for i in range(len(a) - 1))


def _says(s: str, boxes: Sequence[Box], asked: Optional[Box]) -> Optional[Step]:
    """一小句话正好是哪道选择题的答案。"""
    t = re.sub(rf"^{_PLEASE}(?:我(?:的)?)?|(?:的话|吧|啊|呀|哦|了)+$", "", s.strip(" ，,。；;")) or s
    t = re.sub(r"^(?:我|它|他|她)?(?:还|都|也|现在|目前|暂时|从来|已经|早就)+(?=.)", "", t.replace("抽烟", "吸烟"))
    if _COMMA.search(t):      # 两小句答两道题的，拆开一句一句来
        return None
    ask = [(b, w.replace("抽烟", "吸烟")) for b in boxes if b.type in ("radio", "pick") for w in _whether(b)]
    if asked is not None and any(b is asked for b, _ in ask):
        if re.fullmatch(rf"{_NO}|不了|没|没有过?|不是的?|不需要的?|不用了?", t):
            return _choice(asked, False)
        if re.fullmatch(rf"{_YES}(?:的|过)?|对的?|嗯+|好的?|当然|需要的", t):
            return _choice(asked, True)
        if len(t) <= 8 and not _QUESTION.search(t) and (m := re.fullmatch(r"(?P<no>不是|没|不).{1,6}|是.{1,6}|(?:做|有|去|参加|打|来).{0,2}过", t)):      # “是第一次”“没做过”“做过了”
            return _choice(asked, not m["no"])
    n = norm(t)
    for b in boxes:      # 勾选框的名字原样念出来
        if b.type == "check" and len(norm(b.name)) >= 2:
            if n == norm(b.name):
                return Step(b, "tick", b.name, opt=b.el)
            if (m := re.fullmatch(rf"{_NO}(.+)", n)) and m[1] == norm(b.name):
                return Step(b, "untick", b.name, opt=b.el)
    if (m := re.fullmatch(r"(?:不(?:需要|用|要|想)?|别)(.{2,8})", n)) and len(got := _tick_box([b for b in boxes if b.type == "check"], m[1])) == 1:      # “不要订阅”
        return Step(got[0], "untick", got[0].name, opt=got[0].el)
    if re.fullmatch(r"(?:已阅读并?)?同意.{0,8}(?:条款|协议|政策|隐私|规则|声明).{0,4}", t) and len(got := _tick_box([b for b in boxes if b.type == "check"], "同意")) == 1:
        return Step(got[0], "tick", got[0].name, opt=got[0].el)
    hits = [(b, o) for b in boxes if b.type == "radio" for o in b.options if len(norm(o.name)) >= 2 and _same_word(o.name) not in ("是", "否") and (norm(o.name) == n or _same_word(o.name) == _same_word(t))]
    hits = hits or [(b, o) for b in boxes if b.type == "radio" for o in b.options if len(o.name.strip()) == 1 and re.fullmatch(rf"(?:是|选)?{re.escape(o.name.strip())}的", t)]      # “是母的”
    if len(hits) == 1:
        return Step(hits[0][0], "tick", hits[0][1].name.strip(), opt=hits[0][1])
    if len(t) > 14:
        return None
    for b, topic in ask:
        if len(topic) < 2:
            continue
        if m := re.fullmatch(rf"{re.escape(topic)}(?:这个|那个|就|我|选|填|写|是|，|\s)*(?P<no>{_NO})(?:的|了|有|过)?|{re.escape(topic)}(?:这个|就|我|选|填|写|，|\s)*{_YES}(?:的)?", t):
            return _choice(b, not m["no"])
        m = re.fullmatch(rf"(?P<no>{_NO})?(?:{_YES})?(?P<x>.+)", t)
        x = m["x"] if m else t
        if len(x) <= len(topic) + 4 and (topic in x or x in topic and (len(x) >= 2 or b is asked) or _shares(x, topic)) and not _QUESTION.search(t):
            return _choice(b, not (m and m["no"] or re.search(r"[没不未无]", t.replace(topic, ""))))
    return None


_TURN = re.compile(r"(?:[\s，,。；;]+|(?<=[0-9A-Za-z])(?=(?:不对|错了)(?:应该)?是))(?:哦|啊|哎呀?|呃|嗯)?(?:不对不对|不对|说错了|错了|不是|不不不?|更正(?:一下)?|改一下)[\s，,。]*(?:应该)?(?P<told>(?:是|叫|为|写|填)(?!的))?\s*", re.I)


_DATE_THEN = re.compile(rf"((?:\d{{4}}年|[{_DH}]{{4}}年|明年|今年)?[{_DH}十\d]{{1,3}}月[{_DH}十\d]{{1,3}}[号日])(?:去|来|的)?(入住|离店|退房|出发|返回|返程|回来|回)(?=$|[\s，,。；;、])")
_DATE_WORD = {"入住": "入住日期", "离店": "离店日期", "退房": "离店日期", "出发": "出发日期"}


def _date_first(s: str) -> str:
    """“一月三号入住，一月五号离店”：日期说在前头。两样都说了才换过来，单说一句可能是闲聊。"""
    got = _DATE_THEN.findall(s) if "月" in s else ()
    return _DATE_THEN.sub(lambda m: f"{_DATE_WORD.get(m[2], '返回日期')}{m[1]}", s) if len(got) > 1 else s


def _corrected(s: str, boxes: Sequence[Box]) -> str:
    """“名字叫李四，不对，李思”→“名字叫李思”。改的是前面刚说的那一栏；后面又点了名的，照点的来。"""
    for _ in range(3):
        m = next((m for m in _TURN.finditer(s) if m.start() > 1), None)
        if m is None:
            return s
        one, two = s[:m.start()], s[m.end():]
        if not two.strip():
            return s
        hits = _cut(one, boxes, True)[1]
        if not hits or hits[-1].kind in _PROSE and not m["told"]:
            return s
        head, later = _cut(two, boxes, True)
        head = head.strip(" ，,。")
        if later and not head:
            s = f"{one}，{two}"
            if not _TURN.search(s, len(one) + 1):
                return s
            continue
        at = one.rfind(hits[-1].value) if hits[-1].value else -1
        if at < 0:
            return s
        s = one[:at] + two
    return s


def _true_labels(s: str, boxes: Sequence[Box]) -> str:
    """栏名听成了同音字：“身份选浙江”，这页有“省份”没有“身份”。"""
    names = {b.name: _sound(b.name) for b in boxes if 2 <= len(b.name) <= 8 and b.type != "check"}
    if not any(names.values()):
        return s

    def fix(m) -> str:
        if _TERM.fullmatch(m[2]) and any(_kind_of(m[2]) in b.kinds for b in boxes) or m[2] in names:
            return m[0]
        got = [n for n, p in names.items() if p and p == _sound(m[2])]
        return m[1] + got[0] if len(got) == 1 else m[0]
    return re.sub(rf"((?:^|[，,。；;\s])(?:{_FILLER})*)([{_HAN}]{{2,8}}?)(?={_WHERE}?{_HELPS}*(?:叫|是|为|填|写|选|改|[:：]))", fix, s)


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
            several = [_tick_box(checks, w) for w in re.split(r"和|跟|、|还有|以及", what)]
            got = [b for g in several for b in g] if len(several) > 1 and all(several) else _tick_box(checks, what) if re.search(r"[勾钩]", bare) or len(what) > 1 and not re.fullmatch(r"全部|所有", what) else []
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
        if parts[0].startswith("姓"):
            first, last = " ".join(parts[1:]), parts[0]
        last = re.sub(r"^姓(?=.)", "", last)      # “名字是 Lily，姓陈”
    else:
        return []
    return [Step(b, "write", v, b.say) for b, v in ((one, last), (two, first))]


def mail(boxes: Sequence[Box]) -> bool:
    """眼前是在写邮件：收件人和主题都有。"""
    return any("to" in b.kinds for b in boxes) and any("title" in b.kinds for b in boxes)


def elsewhere(s: str, known: Optional[Callable[[str], bool]] = None) -> bool:
    """这句是在说别的事：开软件、提问、闲聊。"""
    s = s.strip(" 。.!！")
    return bool(_ORDER.search(s) or _SMALL_TALK.search(s) or _QUESTION.search(s)) or bool(known is not None and re.search(rf"[{_HAN}]", s) and known(s))


def understand(text: str, boxes: Sequence[Box], memo: Optional[Memo] = None, now: float = 0.0, known: Optional[Callable[[str], bool]] = None, sure: bool = True) -> Optional[Talk]:
    """这句话是不是在填眼前这张表。先看是不是在改刚填的那几个字；直着听没听全的，把绕着弯的话理一理再听一遍（见 formfix）。"""
    from . import formfix, gist
    s = _fold(text).strip(" ，,。.!！~～")
    if not s or not boxes or len(s) > MAX_SAID or formfix.NOT_NOW.search(s) and _LEAD.match(s) is None:
        return None
    if formfix.asking(s):
        return None
    if (memo is None or not memo.choose) and (got := formfix.fix(s, boxes, memo)) is not None:
        return got
    s = formfix.tidy_up(s)
    got = formfix.unblank(_hear(s, boxes, memo, now, known, sure), memo)
    if formfix.denied(got, s):
        return None
    if (got is None or got.puzzle or got.doubt) and not gist.points(s):
        fresh = memo is not None and now - memo.at <= ANSWER_S
        for how in (formfix.loosen, formfix.gather) if sure else ():
            plain = how(s, boxes, memo, fresh)
            more = _hear(plain, boxes, memo, now, None, sure) if plain and plain != s else None
            if more is not None and more.steps and not (more.puzzle or more.doubt or more.missing or formfix.denied(more, s)):
                return more
    return got


def _hear(text: str, boxes: Sequence[Box], memo: Optional[Memo] = None, now: float = 0.0, known: Optional[Callable[[str], bool]] = None, sure: bool = True) -> Optional[Talk]:
    """这句话是不是在填眼前这张表。是 → 要做的几步（或该问他的）；不是 → None，照常走别的路。

    sure=False：门口没把握是对我说的，只有说得很明白的才算。"""
    s = _fold(text).strip(" ，,。.!！~～")
    if not s or not boxes or len(s) > MAX_SAID or _OTHER_PLACE.search(s) or not any(b.type != "check" or b.name for b in boxes):
        return None
    if mail(boxes):      # 写邮件：“先别发”是在交代我，不写进正文；“发吧”就是按发送
        if memo is not None and (go := draft.follow(s, "")) is not None and go.do == "go" and not go.weak:
            return Talk(send="发送", sure=True)
        body, hold, kept = draft.split(s)
        if hold and (kept == s or not body.strip()):
            return Talk(held=True, sure=True) if memo is not None else None
        s = body.strip(" ，,。.!！~～") if hold else s
    if word := send_word(s):      # “提交”“下一步”：有没有那个按钮，动手的那边再看
        return Talk(send=word, sure=True) if (memo is not None or word in COLD_SEND) and any(b.type in ("text", "secret", "pick", "radio") for b in boxes) else None
    s = _true_labels(s, boxes)
    if memo is not None:
        got = _about_last(s, boxes, memo, now, known)
        if got is not None:
            return got if got.steps or got.ask or got.closing or got.skip or got.puzzle else None
    s = _corrected(_date_first(s), boxes)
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
    named, quiet = False, []
    alone = _COLD_SAYS.fullmatch(body) is not None      # “不需要发票”：正好有这道题才算
    if memo is not None or lead or steps or alone or len(re.split(r"[，,。；;]", body)) > 1:
        keep = []
        waits = find_again(memo.asked, boxes) if memo is not None and now - memo.at <= ANSWER_S else None
        for part in re.split(r"(?<=[，,。；;])", body):      # “……，已婚，不住宿”
            got = None if named else _says(part, boxes, waits)
            if got is None:
                keep.append(part)
                named = named or any(h.kind in _PROSE for h in _names(part, boxes))
            else:
                quiet.append(got)
        if quiet and (memo is not None or lead or steps or alone or _cut("".join(keep), boxes, True)[1]):
            steps, body = steps + quiet, "".join(keep).strip(" ，,；;。")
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
    if (m := re.fullmatch(r"(?:我)?姓\s*([A-Za-z]{2,20})[，,\s]*(?:名(?:字)?|叫)(?:叫|是)?\s*([A-Za-z][A-Za-z ]{1,24})", body)) and (two := _split_name(f"{m[2]} {m[1]}", boxes, "")):
        talk.steps += two
        return talk
    if (m := re.fullmatch(rf"(?:我)?姓([{_HAN}]{{1,2}})[，,\s]*(?:名(?:字)?|叫)(?:叫|是)?([{_HAN}]{{1,3}})", body)) and (two := _split_name(m[1] + m[2], boxes, "")):
        two[0].value, two[1].value = m[1], m[2]
        talk.steps += two
        return talk
    head, hits = _cut(body, boxes, filling)
    if not filling and re.match(r"我叫|(?:我)?(?:家)?(?:孩子|宝宝|女儿|儿子|小孩)(?:的?名字)?叫", body):      # “我叫赵敏，手机是……”
        head, hits = more if len((more := _cut(body, boxes, True))[1]) > 1 else (head, hits)
    elif not filling and hits and hits[0].linked and not head and len((more := _cut(body, boxes, True))[1]) > max(2, len(hits)) and any(_shaped(h.kind, h.value) for h in more[1]):
        head, hits, filling = *more, True      # “公司叫白泽科技，联系人李雷，工作邮箱……”：一连报了好几栏，里头还有邮箱、电话
    filling = filling or bool(hits) and hits[0].told and not re.match(r"[的得了过着完好错]", hits[0].value)
    head = re.sub(r"^(?:在?(?:这里|这儿|这边|这一?页))?(?:填写?|登记)?(?:一下)?[\s，,。：:]*$", "", head) if hits else head
    head = re.sub(rf"^(?:{_FILLER}|[\s，,。：:])+", "", re.sub(rf"(?:[\s，,。；;：:]|{_FILLER})+$", "", head)) if hits else head.strip()
    asked = find_again(memo.asked, boxes) if memo is not None and now - memo.at <= ANSWER_S else None
    if hits and head and asked is not None and not elsewhere(head, known) and _fits(asked, head) == 2:      # 问了名字，他答“张三，邮箱是……”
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
    year = ""
    loose = 0                         # 没有“叫、是、填”，光把名字和值连着说的
    for h in hits:
        value, extra = h.value, ""
        if h.kind not in _PROSE:
            value, extra = _first_part(h.kind, value)
        value = re.sub(r"^(?:的|呢|嘛)(?=.{2})", "", value.strip())
        box, some = _match(h, boxes, [st.box for st in talk.steps], memo)
        if some and talk.steps and (who := re.search(r"收[件货]人?|寄件人?|家长|监护人|紧急联系人|推荐人|担保人", talk.steps[-1].box.name)):      # “收件人韩梅梅，电话……”：说的是这个人的电话
            box, some = (near[0], []) if len(near := [b for b in some if who[0] in b.name]) == 1 else (box, some)
        if h.kind in _DATES and h.kind != "birthday":      # “2027年3月1号出发，3月8号回”：后一个跟着前一个的年份
            if y := re.match(rf"\s*(\d{{4}}|[{_DH}]{{4}})\s*[年.-]", value):
                year = y[1]
            elif year and re.match(rf"\s*[{_DH}十\d]{{1,3}}\s*月", value):
                value = f"{year}年{value.strip()}"
        secret = box is not None and box.type == "secret" or h.kind in SECRET
        if secret:
            if not (lead or live or talk.steps and box is not None or h.linked or h.told or not value and re.search(r"填|输", body)) or value and _CHATTY.search(value) or h.value.startswith("的") or head and not lead and not _CLOSER.fullmatch(head):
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
        if re.fullmatch(r"(?:(?:公司|单位|个人|自己|你|我|他|她)们?)?的?(?:全称|名称|名字|全名|抬头|信息)", value) and not lead:
            return None      # “发票抬头就写公司全称”：在讲该写什么，没说写的是哪几个字
        if not value or _NO_GOOD.match(value) or _QUESTION.search(value) and h.kind not in _PROSE:
            if not value and len(hits) == 1 and filling and (h.linked or lead) and box is not None:      # “帮我填一下邮箱”：没说填什么
                return Talk(talk.steps, ask_for(box, h.word), box, sure=True)
            if len(hits) == 1:
                return None if not talk.steps else talk
            talk.puzzle = f"{talk.puzzle} {h.word}{h.value}".strip()
            continue
        if box is not None and box.kind in _NAMES_ONLY and re.search(r"\d{5}", value):      # 名字里夹着一串号码：后面那栏没切开，别整串写进去
            talk.puzzle = f"{talk.puzzle} {h.word}{value}".strip()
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
    talk.steps = [st for i, st in enumerate(talk.steps) if st.how != "write" or not any(x.box is st.box and x.how == "write" for x in talk.steps[i + 1:])]
    if head and not _CLOSER.fullmatch(head):
        talk.puzzle = f"{head} {talk.puzzle}".strip()
    if len([st for st in talk.steps if st.box.kind in _PLAIN]) > 1 and not elsewhere(talk.puzzle):
        filling = True      # 两样都对得上样子，剩下一句没听懂也肯定是在填表
    if not lead and (talk.puzzle and (not talk.steps or elsewhere(talk.puzzle)) or not talk.steps and not talk.ask) and not (live and re.search(r"[填勾]|写成|改成", s) and not elsewhere(s)):
        return None      # 正填着表也可能在跟别人说话：对不上又没说“填”，就不是在说它
    if not talk.steps and not talk.ask and not talk.puzzle:
        return None      # 说的栏这页都没有：可能在下面，让会翻页的去找
    if not filling:      # 没说“填”，也没在填着：得每一样都对得上，才敢说是在填表
        shaped = all(st.how == "hand" or st.box.kind in _PLAIN for st in talk.steps)
        if talk.puzzle or talk.missing and len(talk.steps) < 2 or not talk.steps and not talk.ask or loose and not shaped and len(hits) < 2 and not _just_so(hits[0]) or not sure and len(hits) < 2 or re.search(r"[他她它]的|你的|谁|公司的名字", s[:hits[0].end + 1]):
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
    if asked is not None and asked.type in ("radio", "pick") and re.fullmatch(rf"(?:从来|还|都|暂时|目前|我)*{_NO}(?:了|的|过)?", s) and (got := _choice(asked, False)) is not None and (asked.type == "radio" or _whether(asked)):      # “签证被拒过吗”“没有”：是答案，不是跳过
        return Talk([got], sure=True)
    if asked is not None and _SKIP.fullmatch(s):
        return Talk(skip=asked, sure=True)
    if asked is not None and (m := re.fullmatch(r"(?:我)?(?:们)?(?:暂时|目前|还)?(?:没有|没|无|不填|不写)(.{1,8}?)(?:的|了|呢)?", s)) and (norm(m[1]) in norm(asked.name + asked.say) or asked.kind and _kind_of(m[1]) == asked.kind) and asked.type == "text":
        return Talk(skip=asked, sure=True)      # “没有网站”
    here = last if last is not None else asked
    if len(memo.choose) == 2 and memo.choose[1] == WIPE:      # 问了“姓名、电话都清空吗？”：只认紧跟着的那一声，别的话一来就不算了
        if now - memo.at > 20 or not re.fullmatch(r"(?:对|是的?|嗯+|好|要|可以|行|没错|确定|都|全部?|清空|清掉|清|删掉|删)(?:的|了|吧|啊|呀|都|全部?|清空|清掉|清|删掉|删|，|,|\s)*", s):
            memo.choose = ()
            return Talk()
        return Talk([Step(b, "clear", word=memo.say(b)) for x in memo.choose[0] if (b := find_again(x, boxes)) is not None], sure=True)
    if fresh and len(memo.choose) == 2 and len(memo.choose[0]) == 1:      # 问了“「……」填在公司这一栏吗？”
        box = find_again(memo.choose[0][0], boxes)
        if box is not None and re.fullmatch(r"(?:对|是|嗯+|好|填|写|可以|行|没错|就是|要)(?:的|了|吧|啊|呀|上|这样|它|对|是|，|,|\s)*", s):
            step, _ = _write(box, memo.choose[1], memo.say(box))
            return Talk([step], sure=True) if step is not None else None
        if box is not None and re.fullmatch(r"(?:不|不是|不对|不用|别|不要|错了|不填)(?:的|了|吧|啊|填|写|，|,|\s)*", s):
            return Talk(ask=ask_for(box, memo.say(box)), asked=box, sure=True, redo=True)
    if fresh and memo.choose and len(memo.choose[0]) > 1:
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

    m = _REDO.fullmatch(s) if not re.match(r"从来[没不]", s) else None
    if m:
        box, word = which(m["w"].strip())
        v = re.sub(r"^(?:叫做?|是|写成?|填)(?=.)", "", (m["v"] or "").strip(" ，,。吧"))
        if v and "再来" in s:      # “再来一个新标签页”
            return None
        if box is not None and not _names(v, boxes):
            loose = not m["w"].strip() and not re.search(r"(?:重新?|从新?|虫|崇|冲)[填写输打录]", s)      # “再说一遍”“重新来”“再写一封给李四”：没说是哪一栏，也没说重写，不许就清掉、改掉
            if loose and (not v or re.match(r"一?[封个篇条份首段张遍次]", v)):
                return Talk()
            if not v:
                return _again(box, word, memo)
            if not elsewhere(v, known):
                step, why = _write(box, v, word)
                return Talk([step], sure=True) if step is not None else Talk(ask=why, asked=box, sure=True) if why else None
    m = _CLEAR.fullmatch(s)
    if m:
        if _ALL.fullmatch(m["w"].strip()) or m["all"] and not m["w"].strip():
            done = [b for b in boxes if b.key in memo.filled and b.type == "text"]
            return Talk(ask=f"{'、'.join(memo.say(b) for b in done[:4])}{f'等 {len(done)} 栏' if len(done) > 4 else ''}{'都' if len(done) > 1 else ''}清空吗？", choose=(done, WIPE), sure=True) if done else None
        if not re.search(r"[栏项格框里字刚填写内容]", m["w"]) and re.fullmatch(_ORBIT + "|那|都", m["w"].strip()) and m["v"] in ("删掉", "删了", "去掉", "不要了"):      # 光一句“不要了”：不要的是什么，没说
            return Talk()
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
    if not re.match(r"(?:不对|错了|不是)", s) and any(h.linked or h.value and (h.box is not None or h.kind.startswith("#") or _match(h, boxes, [], memo) != (None, []) or _shaped(h.kind, h.value)) and not (asked is not None and asked.kind == "address" and h.kind != "address" and not h.linked and _ADDRESSY.search(s) and not _shaped(h.kind, h.value))
                                                         for h in _cut(s, boxes, True)[1]) and not (asked is not None and asked.kind == "email" and tidy("email", s)[0]):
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
        if not x and (two := re.fullmatch(r"(.{1,20}?)[，,\s]*(?:而)?不是(.{1,20})", y)):      # “错了，是李四不是李思”：写的是李四；哪一栏写着这两个字，改的就是哪一栏
            was = [(b, v) for b in boxes if b.type == "text" and (v := memo.filled.get(b.key)) and (two[2] in v or v == two[1])]
            step = _write(was[0][0], was[0][1].replace(two[2], two[1], 1))[0] if len(was) == 1 else None
            return Talk([step], sure=True) if step is not None else Talk()
        box, word = which(x) if x else (here, memo.say(here))
        box = box or here
        if not elsewhere(y, known) and _fits(box, y):
            step, why = _write(box, _spell_out(y, memo.filled.get(box.key, "")), word or memo.say(box))
            if step is not None:
                return Talk([step], sure=True)
            if why:
                return Talk(ask=why, asked=box, sure=True)
    v = re.sub(r"^(?:(?:嗯|呃|那个(?=[\s，,])|那(?!个)|就|就是|是|叫做?|填上?|写上?|输入|用|那就|就叫|就填|就写|我的是)[\s，,]*)+(?=.)", "", s)
    if asked is not None and asked.kind == "finish" and re.fullmatch(r"(?:到|至)?(?:今|现在|目前|如今)", v):      # 结束日期“到现在”：有“目前在职”就勾它
        got = _tick_box([b for b in boxes if b.type == "check"], "在职")
        return Talk([Step(got[0], "tick", got[0].name, opt=got[0].el)], sure=True) if len(got) == 1 else Talk(ask="这一栏要写日期，哪年哪月？", asked=asked, sure=True)
    if asked is not None and asked.kind in _NAMES_ONLY:      # “他爸爸叫林大海”
        v = re.sub(r"^(?:他|她|我|孩子)?的?(?:爸爸?|妈妈?|父亲|母亲|老公|老婆|丈夫|妻子|爱人|爷爷|奶奶|外公|外婆|哥哥|姐姐|朋友)(?:的?名字)?(?:叫做?|是)(?=.{2})", "", v)
    if asked is not None and asked.kind == "address":
        v = re.sub(r"^(?:我)?(?:家)?(?:就|住)*在(?=.{2})", "", v)
    letters = spelled(v)
    if letters and last is not None and fresh and last.type == "text" and last.kind not in _PROSE | _SHAPED and (last.kind not in _NAMES_ONLY or not re.search(r"\d", letters)) and not (asked is not None and _fits(asked, v) == 2 and asked.kind in _STRICT) and (asked is None or asked is not last and asked.kind in _SHAPED | {"address"}):
        return Talk([Step(last, "write", letters, memo.say(last))], sure=True)      # 刚写完名字，他一个字母一个字母地念：是在改它，不是在答邮箱
    if asked is None:
        return None
    if re.match(r"(?:选|勾)", v):
        return None
    coded = asked.type == "text" and re.search(r"[A-Za-z]", v) is not None and asked.kind != "" and re.fullmatch(r"[\x21-\x7e]+", tidy(asked.kind, v)[0]) is not None or asked.kind == "time" and _CLOCK.fullmatch(v) is not None \
        or asked.kind in ("hobby", "skill") and len(v) <= 14 and not (known is not None and known(s)) and not _QUESTION.search(s) and not _PRONOUN.search(v)      # “lilei 下划线 2026”
    if not coded and asked.type in ("text", "pick") and asked.kind not in _SHAPED | _PROSE and (elsewhere(s, known) or elsewhere(v, known)):
        return None
    if (asked.kind not in _PROSE or len(s) <= 8) and (got := _says(s, boxes, asked)) is not None:      # 正等着紧急联系人，他说“已婚”：那是另一道题的答案
        return Talk([got], sure=True)
    story = asked.kind in _PROSE and not (known is not None and known(s)) and not _QUESTION.search(s)      # 问的是简介、备注：什么话都可能是内容
    if story and len(v) >= 8 and _SMALL_TALK.search(v) and not _DOING.match(v):      # “我们是一个喜欢读书的社团……”
        return Talk([Step(asked, "write", tidy(asked.kind, v)[0] or v, memo.say(asked))], sure=True)
    if asked.kind in _PROSE and len(v) >= 6 and (elsewhere(s, known) or elsewhere(v, known)) and re.match(r"[^，,]{1,5}了[，,]", v) and not _DOING.match(v):      # “看哭了，想再看一遍”：在讲经过，也可能真是吩咐，问一句
        return Talk([Step(asked, "write", v, memo.say(asked))], sure=True, doubt=True, asked=asked)
    if asked.kind in _PROSE and (elsewhere(s, known) or elsewhere(v, known)) and not (story and _ORDER.search(v) and len(v) <= 12):
        return None
    if story and _ORDER.search(v) and len(v) <= 12:      # “放门口就行”：像吩咐也像备注，问一句
        return Talk([Step(asked, "write", v, memo.say(asked))], sure=True, doubt=True, asked=asked)
    if asked.kind in _STRICT and elsewhere(s):
        return None
    fit = 2 if asked.type == "radio" or coded or letters and asked.kind not in _STRICT else _fits(asked, v)
    if fit < 2 and asked.kind not in _PROSE and not elsewhere(v):      # 问的是网址，他说了个手机号：写到手机那一栏去
        some = [b for b in boxes if b.type == "text" and b is not asked and b.kind in ("email", "phone", "birthday", "idno", "website") and (b.key not in memo.filled or b.kind == "phone" and len(re.sub(r"\D", "", memo.filled[b.key])) < 7) and _write(b, v, bare=True)[0] is not None and (b.kind != "phone" or re.fullmatch(r"\+?\d*1\d{10}|0\d{2,3}-?\d{7,8}|\+\d{8,}", _write(b, v, bare=True)[0].value))]
        if len(some) == 1 or some and len({b.kind for b in some}) == 1:
            return Talk([_write(some[0], v, bare=True)[0]], sure=True)
    if asked.type in ("radio", "pick") and len(v) <= 8 and _write(asked, v, memo.say(asked), bare=True)[0] is None and not elsewhere(v) and not _DOING.search(v):      # “挺满意的”：不是哪一项的原话，问问模型像哪一项
        return Talk(puzzle=v, doubt=True, asked=asked)
    if fit == 0:
        return Talk(puzzle=v, doubt=True, asked=asked) if _own_label(v) else None
    step, why = _write(asked, _spell_out(v, memo.filled.get(asked.key, "")), memo.say(asked), bare=True)
    if step is not None:
        return Talk([step, *_twice(step, boxes)], sure=True) if fit == 2 else Talk([step], sure=True, doubt=True, asked=asked)
    if asked.kind in _STRICT and not why:
        return Talk(puzzle=v, doubt=True, asked=asked) if _own_label(v) else None
    if asked.type == "radio" or not why:
        return None
    return Talk(ask=why, asked=asked, sure=True)


_ORG = re.compile(r"(?:公司|集团|科技|网络|传媒|银行|医院|大学|学院|学校|中学|小学|一中|附中|幼儿园|工作室|事务所|研究院|研究所|中心|协会|基金会?|局|厅|委|部|处|科|室|组|厂|店|站|社|队|馆|所|有限|股份|控股|实业|软件|电子|食品|教育|咨询|文化|跳动|自由职业|个体)$")
_JOBS = re.compile(r"(?:师|员|经理|主管|总监|助理|专员|顾问|设计|开发|运营|产品|销售|会计|出纳|编辑|记者|老师|医生|护士|司机|工人|实习生?|学生|老板|总裁|主任|科长|处长|部长|校长|院长|董事长?|创始人|合伙人|工程|策划|翻译|律师|法务|人事|行政|前台|保安|厨师|自由职业|个体|退休)$")
_LABELLED = re.compile(rf"(?![这那哪谁我你他她它])[{_HAN}]{{2,6}}?(?:是|为|叫|填|写|选|[:：])(?![得了过着不])\s*\S.{{0,20}}|(?![这那哪谁我你他她它])[{_HAN}]{{2,6}}[{_DH}十百千万\d]{{1,12}}(?:[年月天个岁元块人次码斤分级层楼号米]|公斤|厘米|千克)?")


def _own_label(v: str) -> bool:
    """“工龄五年”“部门写市场部”：带着栏名说的，只是本机不认得这个叫法。"""
    return _LABELLED.fullmatch(v) is not None and re.search(rf"[填写选\d{_DH}]", v) is not None and not (_PRONOUN.search(v) or _CHATTY.search(v) or _DOING.search(v) or _QUESTION.search(v))


def _fits(box: Box, v: str) -> int:
    """光说了几个字，像不像这一栏的内容。2 像，直接写；1 拿不准，问清楚再写；0 是在说别的。"""
    if box.kind in _PROSE:
        return 1 if len(v) <= 10 and _DOING.match(v) else 2
    if box.kind in _STRICT:      # 样子不对的一律不写；除了数字、字母、“艾特、点、年月日”还剩好些字：不是没听全，是在说别的
        return 2 if _write(box, v, bare=True)[0] is not None else 0 if _off_shape(v) else 1
    han = re.search(rf"[{_HAN}]", v) is not None
    who = box.kind in ("name", "user", "surname", "given", "to", "doctor", "urgent")
    if _by_words(v) or who and any(m[2] in m[1] and len(m[2]) == 1 for m in _WHICH_CHAR.finditer(v)) and len(v) <= 24:
        return 2
    if _COMMA.search(v) and not (box.kind == "address" and _ADDRESSY.search(v)):
        return 0
    if len(v) > (18 if han and box.kind not in ("address", "") and not _ORG.search(v) else 40) or _CHATTY.search(v) or han and (_DOING.search(v) or _PRONOUN.search(v)) or who and han and (len(v) > 10 or re.search(r"[的了着吧吗呢啊把被很太都也就还]", v)):
        return 0
    if not han:
        return 2 if len(v.split()) <= (4 if who else 8) else 1
    if box.kind == "address" and _ADDRESSY.search(v) or box.kind in ("company", "school", "dept", "hospital", "bank", "head") and _ORG.search(v) or box.kind == "job" and _JOBS.search(v):
        return 2
    if box.kind == "time" and (tidy("time", v)[0] != v or re.search(r"[点:：]|全天|小时", v)) or box.kind == "" and re.fullmatch(rf"[{_DH}\d][{_DH}\d\s-]{{3,}}", v) or re.fullmatch(rf"每[天日周月年][{_HAN}\d]{{1,4}}", v):
        return 2
    if _LABELLED.fullmatch(v):      # “工作年限五年”：自己就带着栏名，不是在答这一栏
        return 1
    if box.kind in ("name", "surname", "given", "to", "doctor", "urgent"):
        return 2 if len(v) <= 4 or "·" in v else 1
    return 2 if len(v) <= (4 if box.kind in _LONG else 6) else 1


def _off_shape(v: str) -> bool:
    return not re.search(rf"[A-Za-z0-9@{_DH}十百]|艾特", v) or len(re.findall(rf"[{_HAN}]", re.sub(rf"[{_DH}十百千万年月日号点杠减横线艾特爱圈下划康姆邮箱是斜冒]", "", v))) > 3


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
        names = [_same_word(o.name) if _same_word(o.name) in ("是", "否") and o.name.isascii() else o.name.strip()[:8] for o in box.options]
        return f"{w}选{'、'.join(names[:-1])}还是{names[-1]}？" if 1 < len(names) <= 4 else f"{w}选哪个？"
    return f"{w}选什么？" if box.type == "pick" else f"{w}是哪天？" if box.kind in _DATES else f"{w}填什么？"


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

# 按了提交以后，页面说不行 / 说好了
COMPLAINS = re.compile(r"不能为空|不可为空|不正确|不对|有误|错误|格式|无效|请(?:先|输入|填写|选择|勾选|同意|完善|重新)|必填|必须|至少|不一致|不匹配|已被?(?:注册|占用|使用|存在)|已存在|失败|超过|太[长短]|过期|"
                       r"invalid|incorrect|required|must|please|can(?:'|’|no)t be|at least|already|do(?:es)? ?n(?:o|'|’)t match|fail|error|wrong|too (?:short|long)", re.I)
PLEASED = re.compile(r"成功|谢谢|感谢|已(?:提交|保存|收到|完成|发送|预约|报名)|完成了|恭喜|success|thank|submitted|saved|received|congrat|welcome|all set", re.I)


def about(text: str, boxes: Sequence[Box]) -> Optional[Box]:
    """页面抱怨的是哪一栏：“请输入正确的手机号”。说不准回 None。"""
    low = norm(text)
    hits = [b for b in boxes if b.type != "check" and len(norm(b.name)) >= 2 and norm(b.name) in low] or [b for b in boxes if b.type != "check" and any(k in b.kinds for k in {_kind_of(m[0]) for m in _TERM.finditer(text)})]
    return max(hits, key=lambda b: len(b.name)) if hits and (len(hits) == 1 or len({len(b.name) for b in hits}) > 1) else None


def same_value(box: Box, want: str, got: str) -> bool:
    """读回来的跟要写的是不是一回事：电话中间自己加的空格、邮箱大小写、日期换了写法，都算。"""
    a, b = str(want).strip(), str(got or "").replace("\u200b", "").replace("\u00a0", " ").strip()
    if a == b:
        return True
    if box.kind in ("phone", "zip", "idno", "qq", "salary", "count"):
        x, y = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
        return x == y or len(x) >= 7 and y.endswith(x)
    if box.kind in _DATES:
        nums = lambda s: sorted(int(n) for n in re.findall(r"\d+", s))      # noqa: E731
        return nums(a) == nums(b) != []
    if box.kind in ("email", "website"):
        return a.lower().rstrip("/") == re.sub(r"^https?://", "", b.lower()).rstrip("/") or a.lower() == b.lower()
    return re.sub(r"\s+", "", a) == re.sub(r"\s+", "", b)


# ---------------------------------------------------------------- 要不要去看这一屏

_COLD_SAY = rf"(?:我)?(?:(?:不需要|没有|不要|不用|需要|无)[{_HAN}]{{2,6}}|已婚|未婚|离异|单身|同意[{_HAN}]{{2,6}})"
_COLD_SAYS = re.compile(rf"{_COLD_SAY}(?:[，,、；;\s]+{_COLD_SAY})*")
_COLD_LINK = re.compile(rf"\s*(?:{_WHERE}+\s*)?[，,]?\s*(?:{_WRONG})?{_HELPS}*{_VERB}", re.I)
_COLD_VERB = re.compile(rf"^(?:{_FILLER}[\s，,]*)*[^，,。\s]{{1,10}}?(?:{_WHERE})?(?:就|要)?(?:填(?!空|充)(?:成|上|写)?|选(?!中|择题|手|举|修|项)(?:成|择)?)[^，,。]")


def sounds(text: str, memo: Optional[Memo] = None, now: float = 0.0, known: Optional[Callable[[str], bool]] = None) -> bool:
    """光听这句像不像在填表。像才去截屏、读控件；平常的话几十微秒就过去，不多花时间。"""
    s = _fold(text).strip(" ，,。.!！~～")
    if not s or len(s) > MAX_SAID:
        return False
    from . import formfix
    if formfix.smells(s):
        return True
    if memo is not None and memo.boxes and understand(s, memo.boxes, memo, now, known) is not None:
        return True
    if _LEAD.match(s) or send_word(s) in COLD_SEND or _COLD_SAYS.fullmatch(s):
        return True
    if _QUESTION.search(s):
        return False
    if re.search(r"[勾钩]", s) and (_TICK.fullmatch(_COMMA.split(s)[0]) or _UNTICK.fullmatch(_COMMA.split(s)[0])):
        return True
    if (m := _CLEAR.fullmatch(s) or _REDO.fullmatch(s)) and _TERM.search(m["w"]):
        return True
    s = _date_first(s)
    if _TURN.search(s):
        s = _corrected(s, ())
    for i, m in enumerate(_TERM.finditer(s)):
        k, rest = _kind_of(m[0]), s[m.end():]
        if (i or k in ("phone", "email", "idno")) and _shaped(k, rest):      # “学生姓名李小明电话138……”：一路念下来
            return True
        if _LEFT.search(s[:m.start()]) or m.start() <= 6 and not _ORDER.search(s):
            if _COLD_LINK.match(s, m.end()) or _shaped(_kind_of(m[0]), s[m.end():]) or _just_so(_Hit(0, 0, m[0], value=_COMMA.split(rest)[0])):
                return True
    if _ORDER.search(re.sub(r"^把|^将", "", s)):
        return False
    return bool(_COLD_VERB.match(s) or re.fullmatch(rf"{_PLEASE}选(?:择|上|中)?\s*[A-Za-z][A-Za-z -]{{1,20}}", s) or _NTH.search(s) and re.search(r"填|写|选", s) or (m := re.match(rf"{_PLEASE}(?:选择?|勾选?)(?:一?个|那个|上)?(.{{1,8}})$", s)) and _same_word(m[1]) in _SAME_OF.values() or (m := _POINT.match(s)) and re.match(r"(?:里|就|要)*(?:填|写|选)", s[m.end():]) or _INTO.fullmatch(s) and re.search(r"填|写|输", s) and _TERM.search(s)
                or re.match(rf"(?:我)?姓\s*(?:[{_HAN}]{{1,2}}|[A-Za-z]{{2,20}})[，,\s]*名", s))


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
