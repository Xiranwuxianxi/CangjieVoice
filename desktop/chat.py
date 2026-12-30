"""在 QQ、微信里发消息：找到人 → 点开 → 核对对方是谁 → 打字 → 核对字进了输入框 → 发送 → 核对真的发出去了。

以前靠大模型看着截图一步步猜（2026-12-22 真实出过）：名字听错搜不到人，在搜索框里按了回车，跳进“综合搜索”，
它照样说“发了”；没点输入框就打字，没发出去也说“发了”；用户说没发，它又连打了两遍。消息撤不干净，所以每一步都要有凭据：
- 对方的名字对不上，一个字都不打；
- 字没进输入框，不按发送；
- 聊天记录里看得到这句，才说发了，而且同一句绝不发第二遍；
- 找不到人就把最像的几个说出来让用户挑，绝不在搜索框里按回车。
只用本机认字，不把聊天内容发给大模型。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

from . import draft, ocr, phonetic, spoken
from .page import Seg, split

Box = Tuple[int, int, int, int]
PEOPLE = re.compile(r"weixin|wechat|微信|wxwork|wecom|企业微信|^qq(?:\.exe)?$|^tim(?:\.exe)?$|dingtalk|钉钉|feishu|飞书|lark|telegram|slack|messages|^信息$|discord|whatsapp|messenger|^line(?:\.exe)?$", re.I)      # 跟人聊天的软件
APPS = {"qq": ("qq",), "微信": ("weixin", "wechat"), "企业微信": ("wxwork", "wecom", "企业微信"), "钉钉": ("dingtalk", "钉钉", "com.alibabainc.dingtalk"), "飞书": ("feishu", "lark", "飞书", "bytedance-feishu")}
SURE, MAYBE = 0.86, 0.5      # 名字读音对得上多少算就是他 / 可能是他


@dataclass
class Msg:
    who: str = ""            # 名字；空 = 眼前这个聊天
    what: str = ""           # 空 = 用户没说要发什么
    app: str = ""            # qq / 微信 / 空（没说）
    nth: int = 0             # 列表里的第几个
    exact: bool = False      # 名字是从屏幕上挑出来的（不是听来的），一字不差才算
    only: bool = False       # 只是要打开聊天，没说要发
    hold: str = ""           # 只写不发：draft 他说了先别发；unsure 分不清那几个字是正文还是交代
    kept: str = ""           # 分不清、留在正文里的那几个字
    many: Tuple[str, ...] = ()       # 他一口气说了几个人：一次只能发一个，先问


@dataclass
class Row:
    name: str
    at: Tuple[int, int]


@dataclass
class Sent:
    ok: bool
    say: str
    name: str = ""
    want: Optional[Msg] = None               # 还差什么：等用户补一句
    options: Sequence[str] = ()              # 问他是哪一个时的候选
    draft: bool = False                      # 字写进输入框了，没发


@dataclass
class Drafted:
    """写在输入框里、还没发出去的那条：接着说“发吧”“把……改成……”时，先核对还是不是这个人、这段字。"""
    at: float
    app: str
    who: str
    text: str
    asked: float = 0.0       # 问过“就发这个吗”的时刻
    about: str = "go"        # 问的是发（go）还是清掉（clear）


# ---------------------------------------------------------------- 听懂

_LEAD = re.compile(r"^(?:你|把|请|麻烦|帮我|替我|给我(?=给|跟|发)|我(?:想|要)(?=给|跟|向|对|和|发|回)|直接|现在|然后|接着|那|就|再(?!见)|嗯+|呃+|啊|好的?(?=[，,\s])|[，,。\s])+")
_APP = r"(?:(?:打开|在|用|去|到)?(?P<app>企业微信|微信|qq|钉钉|飞书)(?:里面?|上|中)?(?:的)?[，,\s]*)?"
_WHO = r"(?P<who>[^，,。！？!?：:“”\"]{1,18}?)"
_SAY = r"(?:发(?:送)?(?:一?[条个句])?\s*(?:消息|信息|企业微信|微信|qq|短信|钉钉|飞书|message|msg|text)(?:过去)?|(?:说话|说一?(?:[声句]|下(?![周个午班雨次月课楼面车学单来去载架一线手礼星]))|聊天|打个?招呼|留个?言|回个?话|回复|说|讲(?!明白|清楚|透|懂|解|讲|[^，,。]{0,8}(?:故事|笑话)|[一个两三几段点些道节]{0,3}(?:题|课|道理|历史))|发(?=[，,：:\s“\"])))"
_BODY = r"[，,：:\s]*(?:(?:就|(?<!说)内容[是为]?|(?<!说)(?:告诉|跟)[他她])*(?:说|写(?!字|好|完|作|的|得|了|不|在|到)|发(?=[，,：:\s“\"])|讲(?!得|的|了|完|好|课|话|不|义))?(?:一?[声句](?!话)|一下(?=[，,：:\s]))?)[，,：:\s“\"]*(?P<what>.*?)[”\"]?"
_FORMS = [re.compile(p, re.I | re.S) for p in (
    rf"{_APP}(?:给|跟|和|向|对){_WHO}{_SAY}{_BODY}",
    rf"{_APP}发(?:送)?(?:一?[条个句])?(?:消息|信息|微信|qq)?给{_WHO}(?:[，,：:\s]+(?:就|内容是?)?(?:说|写)?|说)[，,：:\s“\"]*(?P<what>.+?)[”\"]?",
    rf"{_APP}(?:给|跟|向|对)(?P<who>[^，,。]{{0,10}}(?:第[一二两三四五\d][个位]|最上面|最前面|置顶)[^，,。发]{{0,4}}|他们?|她们?|对方)发(?:一?[条句])?(?P<what>.+?)",
    rf"{_APP}(?:打开|点开|进入?|找到?|切到)?(?:跟|和|与)?(?P<who>(?:对话|会话|好友|消息|聊天)列表(?:里面?|中|上)?(?:的)?第[一二两三四五六七八九\d][个位]|第[一二两三四五六七八九\d][个位](?:好友|联系人|会话|对话|聊天)|(?<=[跟和与])[^，,。]{{1,12}}?)(?:的)?(?:聊天|对话|会话|对话框|聊天框|聊天窗口|(?<=[个位])|(?<=[友人话天]))(?P<what>)",
    rf"{_APP}(?:回复|回)(?:一下)?(?P<who>他们?|她们?|对方){_BODY}",
    rf"{_APP}(?:告诉|转告|通知|回复)(?:一下|一声)?(?![^，,：:]{{0,18}}(?:别|不|先|写|发|了|再|要)[^，,：:]*[，,：:]){_WHO}(?:一?[声下])?(?:[，,：:]+\s*(?:就?说)?|就?说(?!的|过|了|明))[，,：:\s“\"]*(?P<what>.+?)[”\"]?",
    rf"{_APP}(?:告诉|转告|通知)(?:一下|一声)?(?P<who>他们?|她们?|对方)(?:一?[声下])?(?P<what>.+?)[”\"]?",
)]
_OPEN = _FORMS[3]
_NTH = re.compile(r"(?:(?:qq|微信)(?:的)?)?(?:对话|会话|消息|聊天|好友|联系人)*(?:列表)?(?:里面?|中|上)?(?:的)?(?:第(?P<n>[一二两三四五六七八九十\d]{1,2})[个位]|(?P<top>最上面|最前面|置顶)(?:的)?(?:那?一?[个位])?)"
                  r"(?:的)?(?:好友|朋友|联系人|人|会话|对话|聊天|群聊?|[\u4e00-\u9fff]{1,2})?", re.I)      # “第一个标兵”：后面几个字常听错，“第几个”听对就行
_HERE = re.compile(r"他们?|她们?|它|对方|这个人|这个群|这里|当前(?:聊天|对话)?|[他她]那边")
_NOT_WHO = re.compile(r"我|自己|你|你自己|大家|别人|谁|什么人|哪个.*|.*(?:文件|视频|网页|怎么|为什么).*")
_FIELD = re.compile(r"(?:谁|什么)?(?:的)?(?:(?:内容|标题|正文|对象|时间|日期|方式|地址|地点|邮箱|电话|手机号?|姓名|名称|主题|事项|理由|原因|范围|类型|备注|人)(?:那?一?[栏框格项]|输入框)?|那?一?[栏框格项]|输入框|文本框)(?:里面?|中|上)?(?:填|写|改|换|选|打|输|录|删|清)")      # “回复内容填……”“通知标题写……”：说的是表上那一栏，不是人
_NOT_TEXT = re.compile(r"^(?:了|过|的|完|什么|啥|吧|话|得|到|出去|没有?|吗|不)|^(?:一?[张个份段些])?(?:文件|图片|照片|红包|语音|表情包?|截图|位置|链接|视频|定位|名片)(?!(?:我|都|也|已经)?(?:收到|看[过完了]|改[好完了]|做[好完]|弄好|没问题|有问题))")
_SAID_TEXT = r"到了(?![这那])|不(?:发|用|去|行|好意思|是|要|想|着急|急|客气)|(?:文件|图片|照片|红包|视频|截图|链接|语音|位置)(?!$|[，,。])"      # “说到了”“说不用”“说照片存好了”：话已经开头了
_HOW = re.compile(r"^(?:这件事|这个|请假|.{0,8})(?:该|应该|要)?(?:怎么|咋|如何)(?:说|写|讲|开口|回|发)|合适[吗么不]|妥不妥|(?:但是?|可是?|又|就是)我?(?:不敢|没敢|怕|不好意思|说不出口)")      # “跟老师说请假怎么说”：在请教，不是要发
_ORDER = re.compile(r"^(?:帮我|你?(?:去|先|再)|把|打开|关[掉闭了]|搜索?|播放|暂停|切换?到|点击?|最[小大]化|往[上下]|返回|停|截图|音量|声音)")     # 问他要说什么，他却另外吩咐了一件事
_YES = re.compile(r"(?:对|是|嗯+|好|行|可以|没错|就是|就(?:他|她|这个|是他|是她)|发(?:吧|呀|啊)?|确认|确定)[的啊呀吧了，,。!！\s他她]*(?:发(?:吧|呀|啊)?)?")
_NO = re.compile(r"(?:不|别|算了|取消|不用|不要|不是|不对|停).{0,10}")
_CLAIMS = re.compile(r"(?:你|还|根本|又|也|怎么|但是|可是|它|消息|[，,\s])*(?:没有?(?:给[他她我])?(?:真的)?(?:发(?:送)?(?:出去|过去|成功|出来|呢|啊|呀)?|法)|没看[到见](?:你)?(?:发|消息).{0,6})[啊呀呢吧了，,。!！\s]*")
_GO_ON = re.compile(r"(?:那|就|你|快|赶紧|倒是|再|[，,\s])*(?:发(?:送)?(?:出去)?|发一?[下遍次])(?:呀|啊|吧|呗|嘛|了)*[。!！\s]*")


# “给我妈还有小雨都发一条，……”
_EACH = re.compile(r"(?:给|跟|和|向)(?P<who>[^，,。：:]{3,24}?)(?:都|分别|各)+(?:给我|帮我)?(?:发|说)一?[条个份声下句][，,：:\s]+(?=\S)")
# “……，对了，项目组群里也发一份”：是叫我再发给别处，还是写给对方的，分不清
_ALSO_TO = re.compile(r"[，,。；;]\s*((?:哎|诶|啊|嗯|对了|另外|然后|完了|顺便|再|[，,\s])*(?:(?:给|跟|往)(?![我你您])[^，,。；;]{1,12}?(?:也|再|都)(?:给我|帮我|你)?(?:发|说)|(?![我你您])[^，,。；;]{1,12}?(?:也|都)(?:给我|帮我|你)?(?:发|通知|说)(?=一?[份条个遍下声]))(?:一?[份条个遍下声])?(?:吧|啊)?)$")


def parse(text: str) -> Optional[Msg]:
    """“给小雨发消息，你好呀”→ 发给谁、发什么。说的不是发文字消息就返回 None。"""
    s = _LEAD.sub("", str(text or "").rsplit("当前用户要求：", 1)[-1].strip())
    s, hold = draft.before(re.sub(r"\s*[。.]\s*$", "", s))
    s = _LEAD.sub("", s)
    if (m := _EACH.match(s)) and names(m["who"]):
        s = f"给{m['who']}发消息，{s[m.end():]}"
    if len(s) > 400 or re.search(r"[?？]$", s) and re.search(r"了什么|说什么|发没发|没有", s):
        return None
    for pat in _FORMS:
        m = pat.fullmatch(s)
        if m is None:
            continue
        what, told = m["what"] or "", re.search(r"(?:说|写|讲|声|句|内容[是为]?|告诉.{1,18}|通知.{1,18}|回复.{1,18})[，,：:\s“\"]*$", s[:m.start("what")]) is not None
        written = re.search(r"(?:消息|信息|微信|qq|短信|钉钉|飞书)[，,：:\s]*(?:就)?说[，,：:\s“\"]*$", s[:m.start("what")], re.I) is not None or told and re.match(_SAID_TEXT, what) is not None
        body, held, kept = draft.split(what, told)
        hold = hold or held or (draft.UNSURE if draft.unspoken(s, body) else "")      # 有几个字既没写进去、又没认出是什么交代：不发
        if not hold and (k := _ALSO_TO.search(body)):
            hold, kept = draft.UNSURE, k[1]
        what = body
        who, what = re.sub(r"^那个(?=.{2})|(?<=.{2})那个$", "", m["who"].strip()), tidy(what)
        if not what and "招呼" in s:
            what = "你好呀"
        app = (m["app"] or "").lower()
        k = re.match(r"(企业微信|微信|qq|钉钉|飞书)(?:里面?|上|中)?(?:的)?(.+)", who, re.I)
        if k and not app:
            app, who = k[1].lower(), k[2]
        if not app and (k := re.search(r"发(?:送)?(?:一?[条个句段])?(企业微信|微信|qq|钉钉|飞书)(?:过去)?[，,：:\s“\"]*(?:就?说|内容[是为]?)?[，,：:\s“\"]*$", s[:m.start("what")], re.I)):
            app = k[1].lower()      # “发个钉钉”：说的就是用哪个
        if re.search(r"邮件|邮箱|email", who, re.I) or _NOT_WHO.fullmatch(who) or _FIELD.match(who) or not written and _NOT_TEXT.match(what) or re.search(r"[的了过讲]$", who) or _HOW.search(what):
            return None
        if re.search(r"都$|分别$", who) and names(re.sub(r"都$|分别$", "", who)):
            who = re.sub(r"都$|分别$", "", who)
        n = _NTH.fullmatch(who)
        if n:
            return Msg("", what, app, int(spoken.number(n["n"]) or 1) if n["n"] else 1, only=pat is _OPEN, hold=hold, kept=kept)
        return Msg("" if _HERE.fullmatch(who) else who, what, app, only=pat is _OPEN, hold=hold, kept=kept, many=names(who))
    return None


def names(who: str) -> Tuple[str, ...]:
    """“李明和王芳”→ 两个人；一个人的回空的。“李和平”不拆。"""
    got = [p.strip() for p in re.split(r"、|和|跟|与|还有|以及|(?<![a-z])and(?![a-z])", who, flags=re.I)]
    return tuple(got) if len(got) > 1 and all(len(_bare(p)) > 1 or p in _KIN for p in got) else ()


# 话里有没有要发出去的意思。“发现、问题、回到、听说、小说”这些字面像，说的是别的事
_NOT_SENDING = re.compile(r"发(?:现|生|票|明|展|音|烧|型|呆|热|霉|芽|达|育|动机|财|愁|言稿|行|的)|(?:[头沙]|开|出|理|批|自|激|触|(?<!转)研)发|(?:谁|他们?|她们?|我|差点|已经|昨天|之前|老|老是|怎么).{0,3}发(?:来|过来|出去|过去)?(?:了|过|的)|(?:老|老是|给我)发"
                          r"|(?:访|疑|顾|学)问|问(?:题|卷|号|世|我)|回(?:到|去|来|顶|头|车键|收|忆|放|看|顾|家|退|合|答案|个神|过神|复?得)|(?:[来返收撤召]|第.{1,3}|找)回|[下上每这那几一两三]回|聊天(?:记录|窗口|框|界面|列表|内容|页面)"
                          r"|(?:听|据|小|传|学|胡|再|难|瞎|虽|就是|照)说|说(?:明书|明|法|不定|实话|白了|起来|到底|是|的|过|了|话)|(?:我|他们?|她们?|老师|人家)说|(?:跟你|给你们?)(?:说|讲)+|讲给.{1,6}听|给(?:大家|你们|观众|听众|学生们?|同学们?|孩子们?|小朋友们?|粉丝|家人们)[^，,。]{0,4}讲"
                          r"|讲(?:明白|清楚|透|懂|解|座|究|义|道理|讲|[^，,。]{0,10}(?:故事|笑话|题|课|历史))|(?:听|开)讲|告诉我|(?:别|不要|不用|先不|没让你?|没叫你?)[^，,。]{0,3}(?:发|回|说|问)", re.I)
_SENDING = re.compile(r"发|回|说|问|告诉|讲|聊|转(?!到|一?[下圈]|过去|换)|通知|留(?:个)?言|评论|弹幕|打(?:个)?招呼|喊|叫(?!做|什么)|催|约(?!定)|邀请|提醒|祝|道(?:个)?[谢歉]|让(?![我你])|谢谢|请(?:个|一天|半天|.{0,3})假|答应|拒绝|汇报|报备|反馈|联系|艾特|@|输入|打字|打上|写|敲|填|回车|(?<![A-Za-z])(?:send|reply|ask|tell|say|text|message|enter)(?![A-Za-z])", re.I)
# 跟 AI 聊天的窗口：叫它干什么都是要发给它的，光是看、翻、找才不算
_AI = re.compile(r"豆包|chatgpt|(?<![A-Za-z])claude(?![A-Za-z])|kimi|deepseek|通义|千问|文心|元宝|gemini|copilot|智谱|perplexity|grok", re.I)
_ASKS_AI = re.compile(r"帮我|让它|给我(?!看)|翻译|总结|生成|画|做|改|解释|分析|列|算|推荐|继续|怎么|什么|为什么|多少|哪|谁|吗|呢|几[个点]|是不是|[？?]", re.I)
_LOOKS = re.compile(r"看|打开|点|找|搜|查|切|进|翻|选|去|改|备注|命名|名字|建|设|@")


def is_chat(process: str, title: str = "") -> str:
    """眼前是不是聊天的窗口：people 跟人聊，ai 跟 AI 聊，都不是返回空串。"""
    if PEOPLE.search(process or "") or re.match(r"(?:\(\d+\)\s*)?(?:whatsapp|telegram web|messenger|discord|slack)\b", title or "", re.I):
        return "people"
    return "ai" if _AI.search(process or "") or _AI.search(re.split(r"\s+[-–—|·]\s+", re.sub(r"\s+[-–—|·]\s+(?:google chrome|microsoft.?edge|mozilla firefox|safari).*$", "", title or "", flags=re.I))[-1]) else ""


def writes_to_people(process: str, title: str = "") -> bool:
    """眼前是聊天或写邮件的地方：打好的字一按发送就到别人那儿了。"""
    return bool(is_chat(process, title)) or re.search(r"outlook|^mail$|^邮件$|foxmail|thunderbird", process or "", re.I) is not None or re.search(r"gmail|outlook|邮箱|写邮件|写信|私信", title or "", re.I) is not None


def told_to_send(said: str, typed: str = "", ai: bool = False) -> bool:
    """他这句话是不是要把打好的字发出去。typed：打进去的字；正好是他念的一个名字，那是在搜索框里找它，不是发消息。"""
    s = str(said or "")
    if re.search(r"(?:给|跟|向)[^，,。]{1,8}发(?=[，,：:\s])|吼一", s) or _SENDING.search(_NOT_SENDING.sub(" ", s)) or ai and _ASKS_AI.search(s):
        return True
    a, b = _bare(typed), _bare(s)
    return bool(a) and a in b and len(a) < len(b) and bool(_LOOKS.search(s.replace(typed, "", 1)))


def tidy(what: str) -> str:
    """听写在汉字之间留下的空格去掉，句末的句号也不要（人发消息不打）。"""
    s = re.sub(r"(?<=[\u4e00-\u9fff，。！？、：；])\s+|\s+(?=[\u4e00-\u9fff，。！？、：；])", "", str(what or "").strip())
    return re.sub(r"[。.\s]+$", "", s)


def same(shown: str, text: str, need: float = 0.75) -> bool:
    """输入框里认出来的字是不是就是要发的这段：缺了、多了都不算（认字会错一两个）。太长的框里只露着后面几行，露着的都对得上就算。"""
    a, b = _bare(text), _bare(shown)
    if not a:
        return text.strip() in shown
    if len(a) > 40 and 20 <= len(b) < len(a):
        return seen(text, shown) >= need and seen(shown[-60:], text[-15:]) >= need
    return seen(shown, text) >= need and len(b) - len(a) <= max(1, len(a) // 6) and (len(a) <= 40 or seen(shown[-60:], text[-15:]) >= need)


def complains(text: str) -> bool:
    """“你没发”（常被听成“你没法”）、“那你发呀”。"""
    s = str(text or "").strip()
    return bool(_CLAIMS.fullmatch(s) or _GO_ON.fullmatch(s))


def answer(want: Msg, options: Sequence[str], text: str) -> Optional[Msg]:
    """问过“发给哪一个 / 要说什么”之后的回答 → 补全的消息。who 为 "-" 表示不发了；None 表示他说的是另一件事。"""
    s = _LEAD.sub("", text.strip()) or text.strip()
    s = re.sub(r"[。.\s]+$", "", s)
    fresh = parse(text)
    if fresh is not None:
        return replace(fresh, what=fresh.what or want.what, app=fresh.app or want.app, hold=fresh.hold or want.hold, kept=fresh.kept or want.kept)
    if _NO.fullmatch(s):
        return replace(want, who="-")
    said, hold, kept = draft.split(s)
    if hold and said.strip():         # “第二个，先别发”“说我晚点到，写好放着”
        s, want = said.strip(), replace(want, hold=want.hold or hold, kept=want.kept or kept)
    opts = [o for o in options if o]
    if not options:                   # 问的是“要说什么”
        if _ORDER.search(s) or not re.search(r"[\u4e00-\u9fff\d]", s) and len(s.split()) < 5:      # 旁边冒出来的英文也别替他发出去
            return None
        return replace(want, what=tidy(re.sub(r"^(?:就)?(?:说|发|跟[他她]说)[，,：:\s]*", "", s))) if s and not want.what else None
    options = opts
    if _ORDER.search(s):
        return None
    if len(options) == 1 and (_YES.fullmatch(s) or s.startswith("发给他")):
        return replace(want, who=options[0], nth=0, exact=True)
    n = re.search(r"第([一二两三四五\d])[个位]", s)
    if n:
        i = int(spoken.number(n[1]) or 0)
        return replace(want, who=options[i - 1], nth=0, exact=True) if 0 < i <= len(options) else None
    if len(s) > 14:
        return None
    s = re.sub(r"^(?:是|发给|给|就是|叫)|(?:那个|这个|吧|啊|呀)$", "", s)
    best = sorted(((alike(s, o), o) for o in options), reverse=True)
    if best and best[0][0] >= MAYBE:
        return replace(want, who=best[0][1], nth=0, exact=True)
    return replace(want, who=s, nth=0) if len(s) >= 2 else None


# ---------------------------------------------------------------- 名字像不像

def _bare(s: str) -> str:
    return re.sub(r"[\W_]+|(?:\(|（)\d+(?:\)|）)$", "", str(s or "").lower())


_KIN = {"妈": "妈妈", "老妈": "妈妈", "妈咪": "妈妈", "爸": "爸爸", "老爸": "爸爸", "爹": "爸爸", "哥": "哥哥", "姐": "姐姐", "弟": "弟弟", "妹": "妹妹"}


def _kin(name: str) -> str:
    """“我妈”“老妈”“妈”说的都是妈妈。"""
    s = re.sub(r"^(?:我们?|咱们?)(?=(?:老?[妈爸]|妈妈|妈咪|爸爸|爹|[哥姐弟妹]{1,2}|[爷奶]{2})$)", "", name)
    return _KIN.get(s, s)


_CALLED = re.compile(r"同学|老师|经理|先生|女士|小姐|姐姐|哥哥|妹妹|弟弟|阿姨|叔叔|师傅|医生|主任|老板|本人|那边|他们|她们|那个|的|群")


def alike(said: str, shown: str) -> float:
    """说的名字和屏幕上的名字有多像（0–1）：字面、读音（听写错字）取高的。"""
    a, b = _bare(said), _bare(shown)
    if not a or not b:
        return 0.0
    if a == b or _kin(a) == _kin(b):
        return 1.0
    if len(b) <= 4 <= len(a) - len(b) and a.startswith(b):
        return MAYBE             # “小雨合照先别发朋友圈”：后面多出来一大截，那是要说的话，不能当成就是他
    if len(b) >= 2 <= len(a) - len(b) and a.startswith(b) and not _CALLED.match(a[len(b):]):
        return MAYBE             # “张三李四”：后面是另一个人，问一句
    if len(a) >= 2 and (b.startswith(a) or len(b) >= 2 and a.startswith(b)):
        return 0.95
    if len(a) >= 2 and a in b:
        return 0.9
    q, n = phonetic.syllables(a), phonetic.syllables(b)
    if not q or not n:
        return 0.0
    hits = max(sum(phonetic.same(q[i], n[i + off]) for i in range(len(q)) if 0 <= i + off < len(n)) for off in range(-1, max(1, len(n) - len(q) + 2)))
    return 0.94 * hits / max(len(q), min(len(n), len(q) + 1))


def seen(shown: str, text: str) -> float:
    """text 有多大一部分出现在 shown 里（认字会错一两个）。"""
    a, b = _bare(text)[:40], _bare(shown)
    if not a:
        return 1.0 if text.strip() and text.strip() in shown else 0.0
    if a in b:
        return 1.0
    i = hit = 0
    for ch in a:
        j = b.find(ch, i, i + 6)
        if j >= 0:
            hit, i = hit + 1, j + 1
    return hit / len(a)


# ---------------------------------------------------------------- 看懂窗口

_TIME = re.compile(r"(?:(?:昨天|前天|今天|上午|下午|凌晨|晚上|中午)?\d{1,2}[:：]\d{2}|昨天|前天|刚刚|(?:星期|周)[一二三四五六日天]|\d{1,2}[/-]\d{1,2}|\d{2,4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}月\d{1,2}日|\d+分钟前|\d+小时前)")
_ENDS = re.compile(r"聊天记录|搜索网络|网络查找|综合搜索|搜一搜|查找(?:QQ|微信)|相关聊天|更多|功能|小程序|公众号|频道")
_HINT = re.compile(r"\W*(?:按?\W*(?:ctrl|shift|⌘|⌃)?\W*(?:enter|回车键?)\W*(?:键)?(?:发送|换行).*|说点什么.*|按住.{0,8}说话.*|发送给.{0,24}|(?:请)?(?:在此)?输入(?:消息|内容|文字)?\W*)", re.I)      # 输入框里灰色的提示
_SEND = re.compile(r"发送\s*(?:[(（]?\s*S\s*[)）]?)?", re.I)


def rows(segs: Sequence[Seg], box: Box, px: Optional[np.ndarray] = None) -> Tuple[List[Row], int]:
    """左边会话列表里的一行一行（名字、该点哪），和列表右边缘的位置。靠每行右上角的时间来认：QQ、微信都这样排。"""
    l, t, r, b = box
    times = [s for s in segs if _TIME.fullmatch(s.text.strip()) and l < s.center[0] < l + 0.55 * (r - l) and s.center[1] > t]
    groups: List[List[Seg]] = []
    for s in sorted(times, key=lambda s: s.box[2]):
        if groups and s.box[2] - groups[-1][-1].box[2] <= 14:
            groups[-1].append(s)
        else:
            groups.append([s])
    if not groups:
        return [], 0
    col = max(groups, key=lambda g: (len(g), -g[0].box[2]))
    edge = max(s.box[2] for s in col)
    h = max(12, int(np.median([s.box[3] - s.box[1] for s in col])))
    out: List[Row] = []
    lefts: List[int] = []
    for tm in sorted(col, key=lambda s: s.center[1]):
        line = [s for s in segs if s is not tm and s.box[2] <= tm.box[0] + 4 and s.box[0] > l and abs(s.center[1] - tm.center[1]) <= 0.8 * h
                and not re.fullmatch(r"[\d+.\s]{1,4}", s.text)]
        if line:
            line.sort(key=lambda s: s.box[0])
            lefts.append(line[0].box[0])
            out.append(Row(" ".join(s.text for s in line).strip(), (line[0].center[0], tm.center[1] + h // 2)))
    if len(out) < 2:
        return out, edge
    # 有的行时间没认出来：行距是固定的，按行距补上，不然“第一个”会数成第二个
    ys = [r.at[1] - h // 2 for r in out]
    pitch = min(b - a for a, b in zip(ys, ys[1:]))
    if pitch < 2 * h:
        return out, edge
    col_left, y = int(np.median(lefts)), ys[0] - pitch
    while y - pitch > t + pitch * 0.9:
        y -= pitch
    if y < t + pitch * 0.9:          # 再往上是搜索框那一条了
        y += pitch
    while y < ys[-1]:
        if all(abs(y - k) > 0.3 * pitch for k in ys):
            lost = next((s for s in segs if abs(s.box[0] - col_left) <= h and abs(s.center[1] - y) <= 0.16 * pitch and s.box[2] < edge), None)
            if lost is not None:
                out.append(Row(lost.text.strip(), (lost.center[0], lost.center[1] + h // 2)))
            elif px is not None and px[y - h:y + h, col_left:edge, :3].astype(np.int16).min(axis=2).std() > 12:      # 有字但没认出来：占个位置，名字等点开再看
                out.append(Row("", (col_left + h, y + h // 2)))
        y += pitch
    return sorted(out, key=lambda r: r.at[1]), edge


def choose(who: str, names: Sequence[str], exact: bool = False) -> Tuple[Optional[int], List[int]]:
    """说的是哪一个 → (拿得准的那个, 可能的几个)。两个一样像（王伟、王薇，读音没法分）就不算拿得准，得问。"""
    same = [i for i, n in enumerate(names) if _bare(short(n)) == _bare(short(who))] if exact else []
    if len(same) == 1:
        return same[0], same
    got = sorted(((alike(who, n), -i) for i, n in enumerate(names)), reverse=True)
    maybe = [-i for s, i in got if s >= MAYBE][:3]
    if got and got[0][0] >= SURE and (len(got) < 2 or got[1][0] < min(0.9, got[0][0] - 0.03)):
        return -got[0][1], maybe
    return None, maybe


class Chat:
    """在已经切到最前面的聊天窗口里发一条。do(动作, x, y, 内容) 返回做没做成；look(区域, 放大) 返回那一块的字；shot() 返回当前画面。"""

    def __init__(self, box: Box, look: Callable[[Optional[Box], int], Sequence[ocr.Line]], do: Callable[..., bool], shot: Callable[[], Optional[np.ndarray]] = lambda: None,
                 sleep: Callable[[float], None] = time.sleep, stop: Callable[[], bool] = lambda: False,
                 note: Callable[[str], None] = lambda text: None):
        self.box, self._look, self.do, self.shot, self.sleep, self.stop, self.note = box, look, do, shot, sleep, stop, note
        self.edge = 0
        self.draft_only = False              # 只把字写进输入框，发送由用户自己按（macOS 版这样做）
        self.others: List[str] = []          # 列表里其他人的名字
        self.guarded = False                 # 按发送之前有倒数：倒数完由那边来叫 check，这边不用先看
        self.check: Callable[[], str] = lambda: ""      # 临按发送再核对一遍：对得上回空串，对不上回要说的话
        self.why = ""                        # check 上一回说了什么
        self.wrote: Optional[Tuple[str, str]] = None    # 写进输入框、还没发出去的：(给谁, 什么字)
        self.end_key = "ctrl+end"            # 光标到最后

    def see(self, box: Optional[Box] = None, scale: int = 2) -> List[Seg]:
        return split(self._look(box or self.box, scale) or [])

    @property
    def left(self) -> int:
        """聊天内容从哪儿开始（列表右边）。"""
        l, _, r, _ = self.box
        return self.edge + 8 if self.edge else l + int(0.35 * (r - l))

    def scan(self) -> Tuple[List[Seg], List[Row]]:
        l, t, r, b = self.box
        segs = self.see((l, t, l + int(0.55 * (r - l)), b))
        listed, self.edge = rows(segs, self.box, self.shot())
        self.others = [short(x.name) for x in listed if x.name]
        return segs, listed

    def send(self, msg: Msg, again: bool = False) -> Sent:
        """again：这句刚才发过一回（他说没发、或又说了一遍），先看聊天记录里有没有，有就不再发。"""
        segs, listed = self.scan()
        if not listed and any(re.search(r"扫码登录|登录|密码", s.text) for s in segs):
            return Sent(False, "它还没登录，你登一下我再发。", want=msg)
        name = ""
        if msg.nth or msg.who:
            if msg.nth:
                if not listed:
                    return Sent(False, "没看清对话列表，你说个名字吧，发给谁？", want=replace(msg, nth=0), options=("",))
                if msg.nth > len(listed):
                    return Sent(False, f"列表里这一屏只看得到{len(listed)}个，要发给谁？", want=replace(msg, nth=0), options=[x.name for x in listed[:3] if x.name] or ("",))
                row = listed[msg.nth - 1]
            else:
                i, maybe = choose(msg.who, [x.name for x in listed], msg.exact)
                row, found = (listed[i], []) if i is not None else self.search(msg.who, segs, listed, msg.exact)
                if row is None:
                    near = list(dict.fromkeys([short(n) for n in found] + [short(listed[i].name) for i in maybe]))[:3]
                    if len(near) == 1:
                        return Sent(False, f"没找到叫{msg.who}的，是{near[0]}吗？", want=msg, options=near)
                    if near:
                        return Sent(False, f"有{'、'.join(near)}，发给哪个？", want=msg, options=near)
                    near = [short(x.name) for x in listed[:3] if x.name]
                    return Sent(False, f"没找到叫{msg.who}的。" + (f"最近的有{'、'.join(near)}，发给哪个？" if near else "你再说一下名字？"), want=msg, options=near or ("",))
            name = row.name
            if not self.do("click", *row.at):
                return Sent(False, "没点开，先没发。")
            if not name:             # 按第几个点开的，列表上没认出名字：看点开后顶上写的是谁
                name = self.title()
                if not name:
                    return Sent(False, "点开了，但没看清是谁，我先没发。你看下是不是他，是的话说“跟他说……”。", want=replace(msg, nth=0))
            elif not self.is_open(name):
                return Sent(False, f"点开的好像不是{short(name)}，我先没发。你点开他，再跟我说“跟他说……”就行。")
        if name:
            self.note(f"找到{short(name)}")
        if msg.only:
            return Sent(True, f"{short(name)}的聊天打开了。", name)
        if not msg.what:
            return Sent(False, f"{'跟' + short(name) + '的聊天打开了，' if name else ''}要说什么？", name, want=replace(msg, who="", nth=0) if name else msg)
        if again and self.already(msg.what):
            return Sent(True, f"聊天记录里已经有这句了，{'给' + short(name) if name else ''}发出去了，没再发第二遍。", name)
        return self.write(msg.what, name, msg.hold, msg.kept)

    def heading(self) -> str:
        """没说给谁、就在眼前这个聊天里写：记下顶上写的是谁，按发送前再对一遍。"""
        return self.title(0.0)

    def title(self, wait: float = 0.4) -> str:
        l, t, r, b = self.box
        self.sleep(wait)
        for deep in (0.32, 0.13, 0.55):
            top = [s for s in self.see((self.left, t, r, t + int(deep * (b - t)))) if s.center[1] < t + 0.09 * (b - t) and s.box[0] < self.left + 0.4 * (r - self.left) and len(_bare(s.text)) >= 2]
            if top:
                return min(top, key=lambda s: s.box[0]).text.strip()
        return ""

    def is_open(self, name: str, wait: float = 0.15) -> bool:
        """右边聊天区顶上写的是不是他。"""
        l, t, r, b = self.box
        want = short(name)
        others = [n for n in self.others if _bare(n) != _bare(want)]
        for deep in (0.13, 0.32, 0.1, 0.55, 0.2):        # 顶上孤零零一个名字有时认不出来，换个大小再看
            self.sleep(wait)
            for s in self.see((self.left, t, r, t + int(max(100, deep * (b - t))))):
                if s.center[1] > t + max(110, 0.13 * (b - t)):
                    continue
                hit = seen(s.text, want)
                if hit >= 0.75 or hit >= 0.55 and len(_bare(want)) >= 4 and all(seen(s.text, n) <= hit - 0.2 for n in others) or len(_bare(s.text)) >= 2 and seen(want, s.text) >= 0.9 and len(_bare(s.text)) >= 0.6 * len(_bare(want)):
                    return True
        return False

    def already(self, what: str) -> bool:
        """眼前这个聊天里，这句是不是已经在聊天记录上了（不算还停在输入框里的）。"""
        l, t, r, b = self.box
        log = sorted(self.see((self.left, t, r, self.floor())), key=lambda s: s.center[1])
        return any(seen("".join(s.text for s in log[k:k + 6]), what) >= 0.85 for k in range(len(log)))      # 长的会折成几行

    def floor(self) -> int:
        """聊天记录和输入框的分界线在哪一行：从下往上找一条横贯右边的细线；找不到按通常的比例。"""
        l, t, r, b = self.box
        px, guess = self.shot(), t + int(0.74 * (b - t))
        if px is None:
            return guess
        band = px[t:b, self.left + 4:max(self.left + 5, r - 8), :3].astype(np.int16).mean(axis=2)
        if band.shape[0] < 50 or band.shape[1] < 50:
            return guess
        step = np.abs(np.diff(band, axis=0)) >= 3
        lines = np.flatnonzero(step.mean(axis=1) >= 0.9)
        lines = [int(y) for y in lines if 0.5 * (b - t) < y < 0.9 * (b - t)]
        return t + lines[-1] if lines else guess

    def search_box(self, segs: Sequence[Seg], listed: Sequence[Row]) -> Optional[Tuple[int, int]]:
        """搜索框在哪。单独“搜索”两个字常认不出来，就找列表上方那条颜色不一样的长条。"""
        l, t, r, b = self.box
        mid = self.edge or l + int(0.4 * (r - l))
        at = next((s for s in segs if "搜索" in s.text and len(s.text) <= 6 and s.center[0] < mid + 20 and s.center[1] < t + 0.2 * (b - t)), None)
        if at is not None:
            return at.center
        px = self.shot()
        if px is None or not listed:
            return None
        x0, x1, top = max(l, listed[0].at[0] - 40), mid - 10, listed[0].at[1]
        band = px[t:max(t + 1, top - 20), x0:max(x0 + 1, x1), :3].astype(np.int16)
        if band.shape[0] < 30 or band.shape[1] < 60:
            return None
        flat = np.median(band, axis=1)                       # 每一行最常见的颜色
        ground = np.median(px[top:min(b, top + 400), x0:x1, :3].reshape(-1, 3), axis=0)
        ys = np.flatnonzero(np.abs(flat - ground).max(axis=1) >= 4)
        runs = [g for g in np.split(ys, np.flatnonzero(np.diff(ys) > 1) + 1) if 18 <= len(g) <= 90]
        return ((x0 + x1) // 2, t + int(runs[-1][len(runs[-1]) // 2])) if runs else None

    def search(self, who: str, segs: Sequence[Seg], listed: Sequence[Row], exact: bool = False) -> Tuple[Optional[Row], List[str]]:
        """列表这一屏没有：在搜索框里打名字，只从联系人、群聊里挑。绝不按回车，那会跳去上网搜。
        返回 (拿得准的那个, 几个像的名字)。"""
        l, t, r, b = self.box
        at = self.search_box(segs, listed)
        if at is None or not self.do("click", *at) or not self.do("type", *at, who):
            return None, []
        mid, low = self.edge or l + int(0.4 * (r - l)), at[1] + 24
        near: List[str] = []
        for _ in range(3):
            self.sleep(0.4)
            if self.stop():
                break
            below = [s for s in self.see((l, low, min(r, mid + int(0.25 * (r - l))), b))]
            end = min((s.center[1] for s in below if _ENDS.search(s.text)), default=0)
            names = [s for s in below if s.center[1] < end and not re.fullmatch(r"联系人|好友|群聊|我的好友|最近使用|最常使用|全部", s.text)]
            i, maybe = choose(who, [s.text for s in names], exact)
            if i is not None:
                return Row(names[i].text, names[i].center), []
            near = [names[k].text for k in maybe]
            if near:
                break
        self.do("press", 0, 0, "esc")        # 把搜索收起来，别晾在那儿
        return None, near

    def in_box(self, scale: int = 2) -> str:
        """输入框里现在写着什么。上面那排小图标、灰色的提示不算。"""
        l, t, r, b = self.box
        line, h = self.floor(), max(18, (b - t) // 45)
        segs = [s for s in self.see((self.left, line, r, b), scale) if (s.center[1] > line + 2.2 * h or len(_bare(s.text)) > 1) and not _SEND.fullmatch(s.text.strip())]      # 图标认出来是一两个怪符号；有的软件没那排图标，字就在最上头
        return "".join(s.text for s in sorted(segs, key=lambda s: (round(s.center[1] / h), s.box[0])) if not _HINT.fullmatch(s.text.strip()))

    def unlike(self, what: str, name: str, spot: Optional[Seg] = None) -> str:
        """按发送之前再看一眼：顶上还是不是他，框里还是不是这几个字。对得上回空串。"""
        self.why = ""
        if name and not self.is_open(name, 0.0):
            self.why = f"现在开着的好像不是{short(name)}，没发。"
        elif spot is not None and not spot.text:      # 一两个字，认不出来，靠画面认的：看它还在不在
            self.why = "框里的字没看清，没发。你看一眼，对的话按一下发送。" if self.gone(what, (), spot) else ""
        elif not any(same(self.in_box(k), what) for k in (2, 3, 1)):
            self.why = "框里的字跟要发的对不上，没发。你看一眼。"
        return self.why

    def finish(self, what: str, name: str) -> Sent:
        """他说“发吧”：核对还是那个人、那段字，才发。"""
        self.scan()
        if name and not self.is_open(name):
            return Sent(False, f"现在开着的不是{short(name)}，那段没发。点回{short(name)}，再说“发吧”。", name, draft=True)
        shown = self.in_box()
        if not any(same(x, what) for x in (shown, self.in_box(3))):
            if len(_bare(shown)) < 2 and len(_bare(what)) > 2:
                return Sent(False, "框里没有那段字了，没发。", name)
            return Sent(False, f"框里现在是“{shown[:30]}”，跟我写的不一样。就发这个吗？", name, options=(shown,), draft=True)
        if self.draft_only:
            return Sent(True, f"核对过了，是{'给' + short(name) + '的' if name else '这段'}。这台电脑上发送由你自己按，按一下回车就行。", name, draft=True)
        return self.write(what, name)

    def rewrite(self, old: str, new: str, name: str) -> Sent:
        """改自己写的那段草稿：只退掉要改的那几个字，他原来写的不碰。new 是空串就是清掉。"""
        self.scan()
        if name and not self.is_open(name):
            return Sent(False, f"现在开着的不是{short(name)}，我没动。", name, draft=True)
        l, t, r, b = self.box
        shown, line = self.in_box(), self.floor()
        if not same(shown, old):
            before = _bare(shown)[:-len(_bare(old))] if len(_bare(shown)) > len(_bare(old)) else ""
            if new.startswith(old) and _bare(shown):
                new, old = shown + new[len(old):], shown      # 他自己改过几个字，再补一句：接在后面就行
            elif not before or not same(_bare(shown)[len(before):], old):
                return Sent(False, "框里的字你动过了，我怕改错，没动。", name, draft=True)
        keep = next((i for i, (x, y) in enumerate(zip(old, new)) if x != y), min(len(old), len(new)))
        if self.stop() or not self.do("click", self.left + int(0.3 * (r - self.left)), line + int(0.55 * (b - line))) or not self.do("press", 0, 0, self.end_key):
            return Sent(False, "没点进输入框，没改成。", name, draft=True)
        for _ in range(len(old) - keep):
            if self.stop() or not self.do("press", 0, 0, "backspace"):
                return Sent(False, "改到一半停了，没发，你看一眼框里。", name, draft=True)
        if new[keep:] and not self.do("type", 0, 0, new[keep:]):
            return Sent(False, "改到一半没打上字，没发，你看一眼框里。", name, draft=True)
        self.wrote = (name, new) if new else None
        for k in (2, 3, 2):
            self.sleep(0.15)
            left = self.in_box(k)
            if new and (same(left, new) or same(left[-len(new) - 2:], new)):
                return Sent(True, f"改好了，没发。现在是“{new if len(new) <= 40 else new[:40] + '……'}”。", name, draft=True, options=(new,))
            if not new and seen(left, old) < 0.5:
                return Sent(True, "我写的清掉了，你原来的字没动。" if len(_bare(left)) > 1 else "清掉了，没发。", name)
        return Sent(False, "改了，但没看清改成什么样，没发，你看一眼。" if new else "没清干净，你看一眼框里。", name, draft=True, options=(new,) if new else ())

    def write(self, what: str, name: str, hold: str = "", kept: str = "") -> Sent:
        l, t, r, b = self.box
        left, line = self.left, self.floor()
        low = (left, line, r, b)
        to = f"给{short(name)}" if name else ""
        segs = self.see(low)
        button = next((s for s in segs if _SEND.fullmatch(s.text.strip()) and s.center[0] > left + 0.5 * (r - left)), None)
        h = max(18, (b - t) // 45)
        rest = [s for s in segs if not _SEND.fullmatch(s.text.strip())]
        typed = [s for s in rest if (s.center[1] > line + 2.2 * h or len(_bare(s.text)) > 1) and not _HINT.fullmatch(s.text.strip())]
        draft = "".join(s.text for s in typed)
        if len(_bare(draft)) >= 2 and not re.search(r"输入|Enter|换行|说点什么|按住", draft, re.I):
            if seen(draft, what) < 0.7 or not same(self.in_box(), what):      # 比要发的多几个字也不行：那是他自己写的
                return Sent(False, f"输入框里还有没发的字：“{draft[:16]}”。你先处理一下，我怕把它弄没了。", name)
            spot = typed[0]          # 上回打好了没发出去
        else:
            spot = None
            for y in (line + int(0.55 * (b - line)), line + int(0.4 * (b - line))):
                before = self.shot()
                if self.stop() or not self.do("click", left + int(0.3 * (r - left)), y) or not self.do("type", left + int(0.3 * (r - left)), y, what):
                    return Sent(False, "没发，刚才没打上字。", name)
                spot = self.typed(what, low, before)
                if spot is not None:
                    break
                if self.astray(what, line):
                    return Sent(False, "字打到别的地方去了，我没按发送。你点一下输入框，再叫我发。", name)
            if spot is None:
                return Sent(False, "字没进输入框，我没按发送。你点一下输入框，再叫我发。", name)
            extra = len(_bare(spot.text)) - len(_bare(what))
            if extra >= 2 and seen(spot.text, what) >= 0.9 and not _bare(spot.text).startswith(_bare(what)[:2]):       # 前面本来就有字：退掉刚打的，原样留着
                for _ in range(len(what)):
                    self.do("press", 0, 0, "backspace")
                return Sent(False, f"输入框里还有没发的字：“{spot.text[:max(4, extra)]}”。你先处理一下，我怕把它弄没了。", name)
        self.note("打字")
        self.wrote = (name or self.heading(), what)
        if self.draft_only or hold:
            tail = "，你看一眼再发。" if self.draft_only else f"。“{kept[:16]}”我当成正文留着了，不要就说“删掉最后一句”。" if kept else "，说“发吧”我就发。"
            return Sent(True, f"写好了{'，没发' if hold else ''}，在{short(name) + '的' if name else ''}输入框里{tail}", name, draft=True)
        self.check = lambda: self.unlike(what, self.wrote[0] if self.wrote else name, spot)
        for how in ("enter", "button"):
            if (how == "button" or not self.guarded) and self.check():
                return Sent(False, self.why, name, draft=True)
            if how == "button":
                at = button.center if button is not None else self.send_button(low)
                if at is None or not self.do("click", *at):
                    break
            elif not self.do("press", 0, 0, "enter"):
                return Sent(False, self.why or "字打好了，没按上发送。", name, draft=True)
            for _ in range(4):
                self.sleep(0.2)
                still = [s for s in self.see(low) if abs(s.center[1] - spot.center[1]) <= 1.5 * h and not _SEND.fullmatch(s.text.strip())]
                if self.gone(what, still, spot):
                    self.note("已送出")
                    self.wrote = None
                    return Sent(True, f"{to}发了：{what}。" if to else f"发了：{what}。", name)
        return Sent(False, "字打进去了，但没发出去，你看看是不是要按别的键发送。", name, draft=True)

    def send_button(self, low: Box) -> Optional[Tuple[int, int]]:
        """“发送”两个字没认出来：右下角那个实心的彩色按钮就是。"""
        px = self.shot()
        if px is None:
            return None
        x0, y0 = low[0] + int(0.6 * (low[2] - low[0])), low[1] + int(0.4 * (low[3] - low[1]))
        part = px[y0:low[3], x0:low[2], :3].astype(np.int16)
        vivid = part.max(axis=2) - part.min(axis=2) > 60
        ys, xs = np.flatnonzero(vivid.sum(axis=1) > 30), np.flatnonzero(vivid.sum(axis=0) > 12)
        if not len(ys) or not len(xs) or not (40 <= xs[-1] - xs[0] <= 260 and 16 <= ys[-1] - ys[0] <= 90) or vivid[ys[0]:ys[-1], xs[0]:xs[-1]].mean() < 0.6:
            return None
        return x0 + int(xs[0] + xs[-1]) // 2, y0 + int(ys[0] + ys[-1]) // 2

    def typed(self, what: str, low: Box, before: Optional[np.ndarray]) -> Optional[Seg]:
        """字进了输入框没有：看得到就返回第一行在哪。一两个字太短认不出来时，看那一块有没有多出差不多宽的一小段。"""
        for _ in range(3):
            self.sleep(0.15)
            segs = [s for s in sorted(self.see(low), key=lambda s: s.center[1]) if not _SEND.fullmatch(s.text.strip())]
            for k, s in enumerate(segs):
                if seen("".join(x.text for x in segs[k:k + 4]), what) >= 0.6:
                    return s
        now = self.shot()
        if before is None or now is None or before.shape != now.shape or len(what) > 4:
            return None
        x0, y0, x1, y1 = low
        diff = np.abs(before[y0:y1, x0:x1, :3].astype(np.int16) - now[y0:y1, x0:x1, :3]).max(axis=2) > 40
        ys, xs = np.flatnonzero(diff.any(axis=1)), np.flatnonzero(diff[:, : int(0.7 * diff.shape[1])].any(axis=0))
        if len(ys) < 8 or len(xs) == 0 or not 8 * len(what) <= xs[-1] - xs[0] <= 60 * len(what) + 40:
            return None
        band = diff[:, xs[0]:xs[-1] + 1].any(axis=1)
        yy = np.flatnonzero(band)
        return Seg("", (int(x0 + xs[0]), int(y0 + yy[0]), int(x0 + xs[-1]), int(y0 + yy[-1])))

    def gone(self, what: str, still: Sequence[Seg], spot: Seg) -> bool:
        if spot.text:
            return seen("".join(s.text for s in still), what) < 0.5 and not (len(_bare(what)) <= 2 and any(seen(s.text, what) > 0 for s in still))
        px = self.shot()                     # 靠画面变化认的：看那一小段是不是又空了
        if px is None:
            return False
        l, t, r, b = spot.box
        return float(px[t:b, l:r, :3].astype(np.int16).max(axis=2).std()) < 4

    def astray(self, what: str, line: int) -> bool:
        l, t, r, b = self.box
        return any(seen(s.text, what) >= 0.8 for s in self.see((l, t, self.left, line)))


def short(name: str) -> str:
    return re.sub(r"\s*[(（]\d+[)）]$", "", name).strip("….· ")[:12]
