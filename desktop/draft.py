"""发消息时，他一句话里哪些是要写给对方的，哪些是交代我“先别发”的；写成草稿以后，他接着说的又是要怎样。

真实出过的错：“就说我到楼下了，先别发我看一眼”，整句都发出去了。规矩：
- 有“别发”的意思就只写不发；这几个字不写进去；
- 分不清是正文还是交代的，字留着，但一样不发；
- “先别发货”“别发朋友圈了”“我看一眼就回来”是正文，照写照发。
只看字，不联网，不到一毫秒。
"""
from __future__ import annotations

import re
from typing import List, NamedTuple, Optional, Tuple

DRAFT, UNSURE = "draft", "unsure"      # 他说了先别发 / 分不清，也不发

# 下面这些“(…|…)*”里，同一串字只许有一种拆法：“嗯+”外面再套星号、“急着”又能拆成“急”“着”，连着说十几遍就要算好几秒
_GAP = r"[\s，,。.；;、!！?？~～…—\-“”\"]"
_LATER = r"(?:等一?会儿?|待会儿?|一会儿?|过一?会儿?|等下|晚点儿?|回头|稍后|之后|到时候?|明天|改天|晚上)"
_SEND = r"(?:发(?:送|出去|过去|出|走|掉)?|按(?:下|一下)?(?:发送|回车|确定|确认)键?|[点敲摁](?:一?下|击)?(?:发送|回车|确定)键?|回车|送出去?|提交|寄出去?|\s*(?:send|enter)\b)"
_TO = r"(?:给(?:他们?|她们?|它|对方|人家))?"
_END = r"(?:就行|就好|就可以|一下|了|啊|呀|哈|哦|噢|喔|呢|嘛|吧|啦|昂|哟|呗|先|\s)*"
_PRE = r"(?:那个|这[条句个]|那[条句]|只要|等等|然后|但是?|不过|可是|只是|对了|另外|还是|最后|记得|注意|记住|千万|一定|可|你|您|就|还|都|也是?|暂时|现在|先|请|麻烦|帮我|给我|嗯|呃|啊|哎呀?|诶|电脑|等一?下|等会儿?|hold on|(?:写|打|编辑|编|弄)(?:好|完)?(?:字|上|进去|着)?(?:就行|就好|就可以)?(?:了|以后|之后)?|\s)*"
_NOT = r"(?:先别|别|先不要|不要|不用|甭|先不用?|暂不|先不忙|不急着?|不着急|不急|不许|不准|没让你|不(?=发))(?:着急|急|忙着|着|马上|立刻|立马|直接|自动|随便|真的?|给(?:他们?|她们?|对方)|帮我|帮忙|给我|替我|现在|就|把它|把这[条个]|轻易|手快|往外|\s)*"
_EYE = r"(?:看|瞅|瞧|瞄|检查|确认|核对|过目|过|审|琢磨|斟酌|考虑|想|改)(?:一?[眼下遍看瞅瞧想改过]|一?会儿?|一?两[眼遍]|几[眼遍]|过目|检查|确认|核对|考虑|琢磨)*"
_LOOK = rf"(?:先?让|先?给|容|叫)?我(?:先|再|得|要|还|来|自己|\s)*{_EYE}(?:先)?"

_KINDS = {
    # 别发出去、先别按回车、我没说发你别发
    "no": rf"{_PRE}(?:{_NOT}{_TO}(?:把?(?:它|这[条个段]))?{_SEND}{_TO}|我(?:没|不)(?:说|让你?|叫你?|同意|点头)(?:发|动|可以)?(?:之前|前|就|你|的话|{_GAP})*(?:先)?(?:别|不要|不许|不准)(?:发|动)(?:出去|送)?|(?:发送|回车)键?(?:先|你|就)*(?:别|不要|不用)(?:按|点|动|碰)?|hold ?住|先别)",
    # 等我说发再发、我看一眼再说、发之前给我看一眼
    "when": rf"{_PRE}(?:(?:得|要|一定)?(?:等|听)?(?:让|给)?我(?:先|再|自己|来|\s)*(?:说|喊|叫你?|让你?|点头|同意|满意|觉得|开口|吩咐|发话|回来|弄完|{_EYE})(?:了|过|完|好|一[声遍下眼]|可以|行|没问题|OK|能|要|发|以后|之后|的时候|你|{_GAP})*(?:再|才)(?:给[他她])?(?:{_SEND}|说|动|定|决定|弄)(?:出去)?|(?:到底)?发不发(?:的话)?(?:我|等|回头|待会儿?|之后|一会儿?|再|看|听我|说|决定|定|的)*|{_SEND}(?:之前|以前|前)(?:先|得|要|记得)*{_LOOK})",
    # 我自己发、发送我来按、等会儿再发
    "mine": rf"{_PRE}(?:(?:剩下的?|发送|回车|发)?(?:由|等|让)?(?:{_LATER})?我(?:自己|亲自|手动|来|再|会|要|得|先|{_LATER}|看完|改完|检查完|确认完|\s)*(?:自己|亲自|手动|来|再|看完|改完|{_LATER})(?:再|来|去)*(?:{_SEND}|按|点)|{_LATER}(?:我)?(?:自己)?(?:再|才)(?:自己)?(?:给[他她])?{_SEND})",
    # 写好就行、放那儿、存个草稿、只写不发
    "done": rf"{_PRE}(?:(?:只|光|就)?(?:写|打|输入|输|填|编辑|编|拟|敲)(?:好|完|上|进去?|到|在|成|着|个|为|字|文字|草稿箱?里?|(?:微信|聊天|输入|对话|那个)?框里?面?|里面?|[那这](?:儿|里|边)?|\s)*(?:以后|之后|了)?(?:就行|就好|就可以|就成|就得|就够|就停|即可|就别动|别动|别管)(?:了)?"
            rf"|(?:先|就)?(?:写|打)(?:好|完|上)?(?:了)?(?:先|就)?(?:放|搁|留|停|晾)(?:着|(?:在)?(?:[那这](?:儿|里|边)?|(?:微信|聊天|输入|对话)?框里?面?))(?:别动|就行|就好|就可以|不动)?|(?:先)?(?:只|光)(?:是)?(?:写|打|存)(?:着|字)?(?:不|别|先不|先别)(?:发|按)|(?:先)?(?:只|光)?(?:写|打|存|当|做|留|保存)?(?:个|成|为|一?份|作)*草稿(?:就行|就好|就可以)?|(?:先)?(?:写|放|留|停)[进在]?(?:微信|聊天|输入|对话)?框里?)",
    # 放那儿、先放着、存着就行
    "put": rf"{_PRE}(?:先|就)?(?:放|搁|留|停|晾|存)(?:好|着|(?:在)?[那这](?:儿|里|边)?)(?:别动|就行|就好|就可以|不动)?",
    "look": rf"{_PRE}(?:{_LOOK}|再说|看看再说|回头再说)",
    # 单说不算，跟“别发”连着说才是交代
    "me": rf"{_PRE}(?:我(?:自己)?来|hold on|等一?下|等等|先等等|(?:先|只|就|帮我|给我|你)*(?:写|打|编辑|编|输入|填|弄)(?:上|好|着|完|进去)(?:了)?(?:给我)?(?:告诉我|叫我|跟我说|喊我)?(?:一声)?)",
    "no_en": r"(?:嗯|呃|but|and|please|just|ok|okay|well|so|\s)*(?:(?:do ?n[o’']?t|do not|dont|never)(?: you)?(?: (?:actually|really|hit|press|click))* (?:send|submit|enter|post)(?: (?:it|that|this|them|out|off|him|her|to (?:him|her|them)|enter|send|return|button))*(?: (?:yet|now|right now|just yet|for now|please))*(?: (?:until|before|till|unless) [a-z’' ]{1,40})?|(?:do ?n[o’']?t|do not|dont) (?:hit|press|click)(?: the)? (?:enter|send|return)(?: (?:button|key|yet|now))*|hold off(?: on)?(?: sending)?(?: (?:it|that|this|yet|for now))*|hold it|not yet|without sending(?: it)?|(?:just |only )?(?:a )?draft(?: it| this| that| only)*|(?:just )?(?:leave|keep) it(?: (?:there|here|in|as|the|a|box|draft|input|text|for now))*|(?:just )?(?:type|write) it(?: (?:in|out|up|only|down))*)",
    "mine_en": r"(?:and |but |then )?(?:i(?:’|')?ll|i will|i(?:’|')?m gonna|let me) (?:just )?(?:send|hit send|press (?:send|enter)|do it|post)(?: (?:it|that|this))?(?: (?:myself|later|after.*|when.*))?",
    "look_en": r"(?:嗯+|呃+)?(?:and |but |please )?(?:let me|i (?:want|need) to|i(?:’|')?ll)(?: just| quickly| first)* (?:see|check|review|read|look|take a look|have a look|double[- ]check|proofread)(?: (?:it|that|this|over|at|through|again|first|before.*))*",
}
_STRONG = ("no", "when", "no_en")            # 一听就是在说发不发
_TAIL = {k: re.compile(rf"(?:{p}){_END}{_GAP}*\Z", re.I) for k, p in _KINDS.items()}
_WHOLE = {k: re.compile(rf"(?:{p}){_END}", re.I) for k, p in _KINDS.items()}
_SAYS = re.compile(r"(?:就|内容|正文|告诉[他她]|跟[他她]|给[他她]|的)*(?:说|内容[是为]?|正文[是为]|(?<!听)写(?!好|完|着|在|上|进|了))")
_TO_WHOM = re.compile(r"给|跟|向|告诉|回复|通知|用|在|打开|帮|把|微信|qq|钉钉|飞书|企业微信|发(?:一?[条个])?(?:消息|微信)?给", re.I)
# 上面那些说法都没对上，可话里有“别……发”“发送……我”“写好了……”的影子：宁可只写不发
_SHADOW = re.compile(r"(?:不(?=发)|别(?!忘|误|光|只|老|总)|不要|不用|不必|不许|不准|先不|暂不|甭|勿|没让|不急|不忙)[^，,。；;！!？?]{0,8}(?:发(?:送|出去|过去|出)?(?=$|[\s，,。；;！!？?吧啊呀哈哦呢嘛就我你您他她行先再等直自])|按(?=$|[，,。\s]|发送|回车|出去|那个键)|回车|\bsend)|(?:发送|回车)键?(?:先|我|你|别|不|留)|发不发(?=$|[，,。；;！!\s我再等你都])|发之前|草稿(?:就|里|箱)|输入框|"
                     r"(?:^|[，,。；;！!？?\s了吧呢啊吗])(?:先|只|就|你|帮我|给我|只要)*(?:写|打|编辑|输入)(?:好|上|着|完)(?:了|字)*(?:$|[，,。\s]|就|别|先|放|给我|告诉我|叫我|我)|(?:让|给)我(?:先|再)*(?:看|瞅|瞧|检查|确认|核对|过目|过一)[^，,。]{0,4}(?:先)?$|(?:等|听)我[^，,。]{1,8}再发|我(?:自己|来)(?:手动)?(?:发|按|点)|"
                     r"(?:只|光|就)(?:要|管|用|需要?)?(?:帮我|给我)?(?:写|打|编辑|输入)(?:出来|上去|进去|上|好|着|字)|发(?:不发)?的事|不用你(?:发|管|按|点)|(?:^|[，,。\s])先(?:存|搁|晾)着|等我(?:先|再)?(?:想|看|考虑|琢磨|检查|确认)(?:好|清楚|完)(?!.{0,3}(?:告诉|跟|给|回|找)?[你您])|(?:明早|明天|明儿|晚点|晚些|回头|待会儿?|等会儿?|过会儿?|一会儿?|改天|之后).{0,5}?再发(?!给?[你您])|(?:^|[^你您])先(?:看|瞅|检查|过)一?[眼下遍](?:再说)?$|"
                     r"(?:do ?n[o’']?t|not|hold|wait|before|until|without)\b[^，,。]{0,20}\bsend(?:ing)?\b(?! (?:the|a|my|any|me|him|her|money|your))", re.I)
_WORDS = re.compile(r"好的?|行|收到|在吗|嗯+|到了|ok(?:ay)?|谢谢|多谢|可以|没问题|是的|对的?|明白|知道了|早安?|晚安|哈+|你好|不用|好吧|hi|hello", re.I)
_NOUN = r"(?:企业微信|微信|消息|信息|短信|qq|钉钉|飞书)"
_WRITES = r"(?:写|编辑|编|拟|起草|准备|打|敲|弄|输入)(?:好|上|下)?(?:一?[个条段句份])?"
_REST = r"(?=(?:$|[，,：:\s“\"]|就|说|内容|写|告诉|跟|先|别|不|给))"
# 前面这一小段说完就是一整句、或者停顿了：后面另起一句
_PARTICLE = re.compile(r"[了吧呢啊吗呀哦哈啦嘛哟喔]$")
# 能发出去的东西：“合同有问题，先别发”多半是跟对方说的
_THING = r"(?:合同|文件|图(?![书个案])|照片|相片|稿子?|方案|报告|[周日月]报|邮件|通知|公告|版本|新版|安装包|链接|视频|表格|资料|货|纪要|快递|红包|工资条?|朋友圈|微博|帖子?|文章|推文|推送|名单|海报|请柬|请帖|试卷|卷子|优惠券|发票|截图|录音|素材|代码|数据|报价单?|ppt|文档|简历|材料|标书|清单|账单|作业)"
_LEFT_OVER = re.compile(rf"(?:{_GAP}|(?<={_GAP[:-1]}])(?:那个|然后|但是?|不过|嗯+|呃+|哎|啊|就|还有|and|but))+$", re.I)
_BARE = re.compile(r"[\W_]+")


def _bare(s: str) -> str:
    return _BARE.sub("", str(s or ""))


def _chain(s: str) -> Tuple[List[Tuple[str, int, bool]], str]:
    """从句尾往前，一段一段认出是交代的。→（[(哪一种, 从哪儿开始, 前面是不是断开的)]，最后那段在前；剩下的字）"""
    got: List[Tuple[str, int, bool]] = []
    rest = s
    while rest:
        best = None
        for kind, pat in _TAIL.items():
            m = pat.search(rest)
            while m is not None and m.end() > m.start() and kind.endswith("_en") and m.start() and re.match(r"[a-z’']", rest[m.start() - 1], re.I) and re.match(r"[a-z]", rest[m.start()], re.I):
                m = pat.search(rest, m.start() + 1)      # 不从一个词的中间开始
            if m is not None and m.end() > m.start() and (best is None or m.start() < best[1]):
                best = (kind, m.start())
        if best is None:
            break
        kind, at = best
        at += len(re.match(r"[了吧啊呀呢嘛哦\s]*", rest[at:])[0]) if at else 0      # 这几个字是前半句的尾巴
        before = rest[:at]
        apart = not before.strip() or re.search(rf"{_GAP}\Z", before) is not None or _PARTICLE.search(before) is not None
        got.append((kind, at, apart))
        rest = before
        if not rest.strip():
            break
    return got, rest


def _order(s: str) -> bool:
    """整段都是在交代发不发，没有别的。"""
    got, rest = _chain(s)
    return bool(got) and not _bare(rest) and any(k != "me" for k, *_ in got)


_GO_TAIL = re.compile(rf"(?:{_GAP}*(?:然后|写好|写完)(?:就|直接|马上|帮我|给我|\s)*|{_GAP}+(?:就|直接|马上|赶紧|快|你)*)(?:发(?:出去|过去|送)|直接发)(?:就行|就好|就可以|吧|了|哈|啊)*{_GAP}*(?:(?:不用|别)(?:再)?(?:问|给我看|跟我确认|等)(?:我)?(?:了)?)?{_GAP}*\Z")


_DONE_GO = re.compile(rf"{_GAP}+(?P<ok>(?:好了|行了|就这样|就这些|没了){_GAP}*)?(?:你|就|直接)*发(?:吧|出去吧?){_GAP}*\Z")      # “……。好了，发吧”


# “工资条先别发，……”“那批货你先别发”：开头就是一样东西，说的是别发它。把这句拿掉就不成话了，那是正文
_ABOUT = re.compile(rf"[^，,。；;！!？?]{{0,10}}{_THING}(?:你们?|您|我们?|那边|这边|先|也|就|都|还是|暂时)*(?:别|不要|不用|先不|不)(?:先|往外)?发(?!出去)(?:送)?(?:啊|呀|哈|了|吧|呢)*[，,。；;！!\s]+(?=\S)", re.I)
_MY_EYE = re.compile(rf"我(?:先|再|得|要|还要|还想|自己|来|\s)*(?:{_EYE}|发|按|点)|写好|打好|草稿|输入框|放着|等我说|让我|给我看")


def split(what: str, told: bool = True) -> Tuple[str, str, str]:
    """正文 →（该写的字, 发不发, 分不清所以留着的那几个字）。told：前面有没有“说、写、内容是”；没有的话，紧跟着的“先别发”不会是正文。"""
    s = str(what or "")
    if "”" in s and "“" not in s:                  # 引号里的就是正文
        inside, after = s.split("”", 1)
        return inside, (DRAFT if held(after) else ""), ""
    hold, kept = "", ""
    if (m := _ABOUT.match(s)) and not _MY_EYE.search(s[m.end():]) and not held(s[m.end():]) and not re.search(r"[，,]|了|好", m[0].rstrip(" ，,。；;！!")[:-2]):
        return s, "", ""
    if (m := _GO_TAIL.search(s)) and _bare(s[:m.start()]) and (re.search(r"问我|给我看|跟我确认", m[0]) or not re.search(rf"{_THING}|[把将]", s[:m.start()], re.I)):
        s = s[:m.start()]                          # “……然后直接发出去”“……，发出去就行不用问我”：说的是我
    elif (m := _DONE_GO.search(s)) and _bare(s[:m.start()]) and (m["ok"] or not re.search(_THING, s[:m.start()], re.I)):
        s = s[:m.start()]
    if not told:
        if _order(s):
            return "", DRAFT, ""
        for m in re.finditer(r"[，,。；;！!]+\s*|(?<![a-zA-Z])\s+|\s+(?![a-zA-Z\s])", s):
            if _order(s[:m.start()]):
                s, hold = s[m.end():], DRAFT
                break
    chain, _ = _chain(s)
    firm = {"no", "when", "mine", "done", "no_en", "mine_en"}
    while chain:
        kind, at, apart = chain[-1]
        later = {k for k, *_ in chain[:-1]}
        ours = bool(re.match(r"(?:先|再|你|\W)*(?:让|给)我", s[at:])) or kind == "look_en" and re.search(r"[\u4e00-\u9fff]\W*$", s[:at]) is not None      # “先让我看一眼”
        if kind in ("me", "put") and not (apart and (later or kind == "put")) or kind in ("look", "look_en") and not apart and not later & firm and not ours \
                or kind in ("look", "look_en") and not apart and re.search(r"[你您][^，,。]*$", s[:at]) and not later & firm \
                or kind == "done" and not apart and not later and re.search(rf"{_THING}$", s[:at], re.I) and not re.search(r"框|草稿|发", s[at:]):
            chain.pop()      # “图我看一眼”“作业写完就行”“快递放那儿就行”：是半句正文，不是交代
            continue
        break
    if chain:
        first, at, apart = chain[-1]
        kinds, body, tail = {k for k, *_ in chain}, s[:at], s[at:]
        if not _bare(body):
            if kinds & {"no", "no_en"} and not re.search(r"发(?:送|出去)?了", s) or "when" in kinds and "发" in s:
                return s, UNSURE, s                # “跟他说先别发”
        else:
            sure = len(kinds) > 1 or "when" in kinds or re.search(r"回车|按|点|框|草稿|急着|忙着|出去|看|检查|想想|考虑|写|给[他她对]", tail) is not None \
                or first.endswith("_en") and re.search(r"[\u4e00-\u9fff]\W*$", body) is not None
            about = re.search(rf"{_THING}(?:先|也|就|都|你|还是|暂时)*{_GAP}*$", body, re.I) if not apart else re.search(_THING, body, re.I)
            short = not apart and len(_bare(body)) <= 3 and not _WORDS.fullmatch(_bare(body))
            if not sure and about and kinds <= {"no", "mine", "look", "look_en", "mine_en"} or short or not apart and about:
                hold, kept = UNSURE, tail.strip(" ，,。.")
            else:
                s, hold = _LEFT_OVER.sub("", body), DRAFT
    parts = re.split(r"([，,。；;！!？?…\n]+)", s)
    for i in range(0, len(parts), 2):              # 说到一半插了一句“哎先别发”，后面接着说正文
        p = parts[i].strip()
        kind = next((k for k in _STRONG if _WHOLE[k].fullmatch(p)), "") if p else ""
        if not kind and not i and "".join(parts[1:]).strip(" ，,") and re.search(r"出去|回车|按|写|打|真发", p) and _order(p) and any(k not in ("me", "put") for k, *_ in _chain(p)[0]):
            s = "".join(parts[2:])                 # “跟王经理说，写好给我瞅一眼，……”：开头整段都是交代
            return (*split(s, told)[:1], hold or DRAFT, "")
        if kind and not i and "".join(parts[1:]).strip(" ，,") and re.search(r"出去|回车|按|写|打|真发", p):
            parts[i] = parts[i + 1] = ""
            hold = hold or DRAFT
            continue
        if not kind or not i and re.search(r"发(?:送|出去)?了", p) or kept and p in kept:
            continue
        hold = hold or UNSURE
        if i and "".join(parts[i + 1:]).strip() and not re.search(_THING, "".join(parts[:i]), re.I):
            parts[i] = parts[i + 1] = ""
    s = "".join(parts)
    if not hold and (m := _SHADOW.search(s)) and re.search(r"\S", s[:m.start()] + s[m.end():]) and not re.match(r"(?:别|不用?)发了", s):
        hold, kept = UNSURE, next((p.strip() for p in re.split(r"[，,。；;！!？?]", s[m.start():]) if p.strip()), "")
    return s, hold, kept


def before(s: str) -> Tuple[str, str]:
    """正文前头的交代拿掉，“写条微信”换成“发条微信”（没说发，就先不发）。→（规整好的话, 发不发）"""
    hold = ""
    for m in reversed(list(_TO_WHOM.finditer(s, 0, 48))):      # “先别发，给小雨发微信说……”
        lead = re.sub(rf"{_GAP}+$", "", s[:m.start()])
        if len(lead) > 2 and _order(lead):
            s, hold = s[m.start():], DRAFT
            break
    if m := re.match(r"(?:另外|重新)?(?:写|编辑|发)(?:一条|个|一个)(?:新的)?(?:给|跟)(?P<who>[^，,。！!？?：:]{1,16}?)(?:[，,：:\s]*(?:就)?(?:说|写)[，,：:\s]*|[，,：:]\s*)(?P<what>.+)", s, re.S):      # “再写一条给妈妈，说我到家了”
        return f"给{m['who']}发消息说{m['what']}", hold or ("" if "发" in m[0][:m.start("who")] else DRAFT)
    m = re.match(rf"(?:打开|点开|进入?|切到|找到?|去)(?:一下)?(?P<who>[^，,。]{{1,16}}?)(?:的?(?:聊天|对话|会话)|的微信)(?:窗口|框|界面)?{_GAP}*(?:然后|再)?(?:在)?(?:输入框|对话框|聊天框|框|下面)?里?面?(?:帮我)?(?:写|输入|打(?!开)|填)(?:上|下|入|进去|一?句)?{_GAP}*(?P<what>.{{2,}})", s, re.S)
    if m:
        return f"给{m['who']}发消息说{m['what']}", DRAFT
    new = re.sub(rf"((?:给|跟|向)[^，,。！!？?：:]{{1,16}}?){_WRITES}(?={_NOUN}{_REST})", r"\1发", s, count=1, flags=re.I)
    if new == s and (m := re.match(rf"{_WRITES}(?:发)?给([^，,。]{{1,16}}?)的({_NOUN})", s, re.I)):
        new = f"给{m[1]}发{m[2]}" + s[m.end():]
    new = re.sub(rf"^{_WRITES}(?={_NOUN}给)", "发", new, count=1, flags=re.I) if new == s else new
    if new != s:
        s, hold = new, hold or DRAFT
    if (m := re.search(rf"发(?:送)?(?:一?[条个句段])?{_NOUN}(?:过去)?", s, re.I)) and m.start() < 24:      # “给他发个微信，先别发，就说……”
        for n in _SAYS.finditer(s, m.end(), m.end() + 48):
            if _order(re.sub(rf"^{_GAP}+", "", s[m.end():n.start()])):
                s, hold = s[:m.end()] + "，" + s[n.start():], DRAFT
                break
    return s, hold


_ONLY_WRITE = re.compile(r"(?:写|拟|起草|编辑)(?:好|上|一下)?(?:一?[封个条段份])?(?:给[^，,。]{1,12}的)?(?:电子)?(?:邮件|email|e-mail|微信|消息|短信)", re.I)


_NO_NEED = re.compile(r"(?:不用|别|不必|无需|不要|甭)(?:再)?(?:给我|让我|跟我|来)?(?:问|看|确认|检查|核对)(?:我)?(?:了)?[，,\s]*(?=(?:就|直接|马上|赶紧|你)*(?:发|send))", re.I)      # “不用给我看直接发”：是叫我发
_FREE = re.compile(r"(?:不用|别|不必|无需|不要|甭)(?:再)?(?:给我|让我|跟我|来)?(?:问|看|确认|检查|核对|等)(?:我)?(?:了)?|(?:别|不要)忘了?|不对|不是|不好意思|(?:先|再|看)(?=给|跟|帮|告诉|去|来|打开|说|问|回|通知|提醒|发(?!之|前))|等于|再见|写得|写点", re.I)
_HARD = re.compile(r"别|不|甭|没(?:让|叫|说)|等|晚点|待会|一会|回头|稍后|过会|明早|明天再|看|瞅|瞧|瞄|检查|确认|核对|过目|过一[眼遍]|琢磨|考虑|想想|问我|告诉我|叫我|喊我|听我|跟我说|自己|我来|我(?:再|点|按)|停|慢着|先|再|\bwait\b|\bcheck\b|\bbefore\b|\buntil\b|n[’']?t\b|\bnot\b|\bhold\b|\blater\b|\bfirst\b|\bmyself\b|\breview\b", re.I)
_SOFT = re.compile(r"稿|写|编(?!号)|拟|起草|准备|敲|打(?!开|个?招呼|声招呼|电话)|存|草稿|框|搁|放|晾|\bdraft\b|\bwrite\b|\btype\b", re.I)
_SEND_IT = re.compile(r"发(?:出去|过去|送|掉|给|一?[条个句下]|消息|微信|信息|短信|qq|钉钉|飞书|吧|了|$)|\bsend\b", re.I)


def _spoken(said: str, body: str) -> Optional[str]:
    """他的话里去掉 body 那段，剩下的字；body 不是他的原话（“发个祝福”）回 None。"""
    import difflib
    a, b = str(said or ""), str(body or "")
    if not _bare(b):
        return None
    same = [m for m in difflib.SequenceMatcher(None, a, b, False).get_matching_blocks() if m.size > 1]
    if sum(len(_bare(b[m.b:m.b + m.size])) for m in same) < 0.6 * len(_bare(b)):
        return None
    at, rest = 0, []
    for m in same:
        rest.append(a[at:m.a])
        at = m.a + m.size
    return "，".join([*rest, a[at:]])


def covers(said: str, body: str) -> bool:
    return _spoken(said, body) is not None


def unspoken(said: str, body: str) -> bool:
    """他的话里去掉要发的那段，剩下的是在交代我的：里头有没有“先、别、等、看看、写好”这种意思。有就只写不发，不管是哪种说法。"""
    left = _spoken(said, body)
    if left is None:
        return False
    left = _FREE.sub("", left)
    return _HARD.search(left) is not None or _SOFT.search(left) is not None and _SEND_IT.search(left) is None


def held(said: str) -> bool:
    """不管要发到哪儿：他这句话里有没有“先别发”的意思。拿不准算有。"""
    s = _NO_NEED.sub("", str(said or "").strip())
    parts = [p.strip() for p in re.split(r"[，,。；;！!？?…\n]+|(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", s) if p.strip()]
    if any(_WHOLE[k].fullmatch(p) for p in parts for k in (*_STRONG, "mine", "mine_en")):
        return True
    chain, _ = _chain(s)
    if any(k in _STRONG or k in ("mine", "mine_en") and ok or k in ("look", "look_en", "done", "put") and ok and len(parts) > 1 and re.search(r"发|寄|写|send|mail|框|草稿", s, re.I) for k, _, ok in chain) or _SHADOW.search(s) is not None and re.search(r"别|不|发送|草稿|before|until|not|n[’']?t", _SHADOW.search(s)[0]) is not None:
        return True
    return _ONLY_WRITE.search(s) is not None and not re.search(r"发|寄|回复|send", s, re.I)


# ---------------------------------------------------------------- 倒数的时候

_STOP = re.compile(r"别发(?![愁呆火脾烧])|不发|先放|放着|谁(?:让|叫)|没(?:说|让|叫)(?:你|要|过)|先别|先不|别[急按点动送]|(?<!要)不要(?:发|按|点|送)|不要不要|等一?[下会]|等等|待会儿?再|停一?下|停停|慢着|慢点发|且慢|打住|住手|算了|取消|我(?:先|再|得|要|还得|还要|还想|想)*(?:看[看一下]|想[想一下]|检查|确认|核对|改)|让我(?:先|再)*(?:看|想|检查|改|确认)|再(?:看看|想想|检查|改改|看一|等等)|"
                   r"(?:写|打|说|发)错|没(?:写|说|弄|看)完|还没(?:好|完|看|同意|答应|想|定)|急什么|缓一?缓|(?:让我|我)(?:先|再)*(?:读|念|听)[一读念听]|(?:读|念|看)一?[遍眼]先|不能(?:这么|这样)?(?:说|发|写)|(?:少|多|漏|掉)了?[个几一两]+个?字|(?:话|语气|这么说|这样说|措辞).{0,4}(?:太|不太|有点)|有错|不对|发给谁|don[’']?t|do not|not yet|hold (?:on|off|it)|\bwait\b|\bstop\b|\bcancel\b|\bno,? no\b|let me (?:see|check|look|read|think)", re.I)


# 短短一句，开头就是这些；或者整句里有这些
_STOP_HEAD = re.compile(r"(?:啊|哎|诶|欸|哦|嗯|呃|呀|\W)*(?:停|别|不要|不对|不是|不用|不[发删付行可能好]|还不|先别|先不|等|慢|住手|算了|取消|打住|暂停|撤|删|留着|回来|哎呀|stop|wait|no\b|cancel|hold)", re.I)
_WRONG = re.compile(r"(?<![没不])错了|不行|不可以|换(?:一?个|成别)?人|改一?[下改]|留着|撤[回销]|删[掉了]|慢[点着]|慢一点|后面还有|还有(?:一句|没说)", re.I)


def stops(text: str) -> bool:
    """正倒数着要发、要删、要付钱：听到的话里有一点“先别”的意思，就停。白停一次不要紧。"""
    s = str(text or "").strip()
    if len(_bare(s)) <= 12 and (_STOP_HEAD.match(s) or _WRONG.search(s)):
        return True
    return _STOP.search(str(text or "")) is not None or re.fullmatch(r"[\W啊哎诶欸哦嗯]*(?:[停别]\W*)+", str(text or "")) is not None


def more(text: str) -> bool:
    """叫停的同时还说了要怎么改：“先别发，把楼下改成楼上”。"""
    return stops(text) and re.search(r"(?:把|将).{1,16}?(?:改|换|删|去)|(?:再|后面)?(?:补|加)(?:上|一?句)|[改换]成.|删掉.|重写", str(text or "")) is not None


# ---------------------------------------------------------------- 写成草稿以后，接着说的

class Next(NamedTuple):
    do: str             # go 发 / set 改成 text / clear 清掉 / keep 就放着 / who 要发给别人 / new 要重写，没说写成什么 / lost 没听懂改哪儿
    text: str = ""
    weak: bool = False  # “可以了”“算了”这种，不一定是在说它：先问一句
    then: bool = False  # 改完就发


_OKAY = r"(?:可以|没毛病|挺好|很好|不错|行|好|嗯|对|是|OK|okay|这样|这么|那|就|你|您|帮我|给我|快|赶紧|直接|现在|马上|看过|看完|看好|不改|不用改|改好|能|确认|确定|全|都|来|再|那个|哦|啊|呀|吧|的|了|嘛|呢|这个?意思|没错|没有?问题|please|yes|yeah|go ahead|and|now|[，,。！!\s])"
_GO = re.compile(rf"{_OKAY}*(?:给(?:他们?|她们?|人家|对方))?(?:发(?:送|出去|过去|走|出)?|按(?:下|一下)?(?:发送|回车)键?|点(?:一?下|击)?发送|送出去|send|发一下)(?:给(?P<who>[^，,。\s吧了啊]{{1,12}}))?(?:\s?(?:it|that|now))*(?P<end>(?:一下|得了|就行|就好|好了|了|吧|啊|呀|呗|嘛|哈|啦|\s)*)", re.I)
_WEAK = re.compile(r"(?:嗯|对|那|就|行|好)*(?:可以|没问题|没毛病|OK|okay|好了|行了|就这样|就这么着)(?:了|吧|啊|呀|的)*", re.I)
_YES = re.compile(r"(?:对|是|嗯|好|行|就这个|没错|确认|确定)(?:的|了|吧|啊|呀|对|是)*", re.I)
_IT = r"(?:它|这[条段句个]|那[条段句个]|刚才?的?|[写打]的|草稿|(?:输入|聊天|对话)?框里?的?|那些|字|话|都|全部?|内容)"
# 一段一段从左往右认，认过的不回头：整句都认得完才算
_CLEAR = re.compile(rf"(?:(?:把|将){_IT}+|{_IT}*)(?:先|给我|帮我|就)*(?:删|清|去(?=掉|了|除)|擦|撤|取消|作废)(?:掉|空|除|光)?了?(?:它|这[条段句]|那[条段句]|草稿|输入框|全部)?|(?:还是)?算了|不用了|用不着了?|没必要了?|never ?mind|forget it|(?:delete|clear|erase|scrap)(?: (?:it|that|this|all|everything))*|(?:那|这)(?:几?[条段句个些])?(?:话|字|消息)?(?=不要|不用|不发|作废)"
                    r"|不发了?|别发了|不用发了?|不要了|当我没说|吧|了|啊|呀|先|就|你|帮我|给我|\s", re.I)
_CLEARS = re.compile(r"算了|不用了|用不着|没必要|never|forget|delete|clear|erase|scrap|不发|别发了|不用发|不要了|取消|没说|作废|撤|删|清|去掉|擦")
_POINTS = re.compile(r"发|删|清|去|擦|撤|作废|[那这][条段句]|草稿|框|消息|delete|clear|erase|scrap", re.I)      # 指着这条说的；光一句“算了”“不用了”多半是在答旁边的人
# 说的是电脑上的东西，不是这条消息里的字
_ELSE = re.compile(r"静音|音量|亮度|全屏|窗口|模式|输入法|头像|壁纸|闹钟|提醒|日程|待办|字体|字号|颜色|背景|格式|表格|[a-z]\s?列|第.[行列页]|文件|文档|标签页|浏览器|网页|图片|照片|截图|桌面|下载|回收站|安装包|软件|应用|程序|歌|倍速|购物车|收藏|好友|备注|^(?:微信|qq|钉钉|飞书|英文|中文|繁体|简体)$", re.I)
_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6}
_Q = r"[，,：:\s“\"「]*"
_ADD = re.compile(rf"(?P<where>(?:在|再|然后|还有|，|,|\s)*(?:最?后面?|末尾|结尾|句尾|下面|前面|最前面|开头|句首)(?:那?里|处|边)?)?(?:再|还要?|又|另外|然后|帮我|给我|就|也)*(?:得|要)?(?:补充|追加|补|加|添|接|写|(?<=还得)说|(?<=还要)说|(?<=再)说)(?:上|个|了)?(?P<one>一?[句段条]|[两三几][个句]字?|一?个字)?(?:话)?(?P<say>说|写|是|叫|就说|：|:)?{_Q}(?P<x>.+)", re.S)
_CUT_LAST = re.compile(r"(?:把|将)?(?P<n>最后一?|第一|第二|第三|倒数第一|后面|前面|末尾|开头|结尾)(?:那|这)?(?:一)?(?:句|半句|段)(?:话)?(?:给我|都|就)*(?:删(?:掉|了|除)?|去(?:掉|了)|不要了?|拿掉|划掉|省(?:掉|了))(?:吧|了|啊)*"
                       r"|(?:删(?:掉|了|除)?|去掉|不要|拿掉)(?P<m>最后一?|第一|第二|第三|倒数第一|后面|前面|末尾|开头|结尾)(?:那|这)?(?:一)?(?:句|半句|段)(?:话)?(?:吧|了|啊)*")
_CUT = re.compile(rf"(?:把|将){_Q}(?P<a>.+?)[”\"」]?(?:这?[两三几四五]个字|那[两三几]个字|这个词|这句|那句)?(?:给我|都|就)*(?:删(?:掉|了|除)?|去(?:掉|了)|拿掉|划掉)(?:吧|了|啊)*|(?:删掉|去掉|不要){_Q}(?P<b>.{{1,20}}?)[”\"」]?(?:这?[两三几四五]个字|这个词|这句|那句)?(?:吧|了)*")
_CUT_PIECE = re.compile(rf"(?:把|将)?{_Q}(?P<a>.{{2,20}}?)[”\"」]?[那这]半?[句段](?:话)?(?:给我|都|就)*(?:删(?:掉|了|除)?|去(?:掉|了)|不要了?|拿掉|划掉)(?:吧|了|啊)*")
_BETTER = re.compile(rf"(?P<a>.{{2,12}}?)(?:听着|听起来|看着|感觉|显得|有点|太|不太|不好)[^，,。]{{0,10}}[，,]\s*(?:改|换)(?:成|为){_Q}(?P<b>.+)")
_SWAP = re.compile(rf"(?:把|将)?{_Q}(?P<a>.+?)[”\"」]?(?:这?[两三几四五]个字|那[两三几]个字|这个词|那里|那儿)?(?:给我)?(?:改|换|替换|变)(?:成|为|到|作){_Q}(?P<b>.+?)[”\"」]?")
_NOT_THIS = re.compile(rf"(?:不对|错了)?[，,\s]*(?:不是|别说){_Q}(?P<a>[^，,]{{1,16}}?)[”\"」]?[，,\s]*(?:应该)?(?:是|说){_Q}(?P<b>.{{1,30}}?)[”\"」]?")
_ALL = r"(?:整[句段条个]|全部?|都|这[句段条个]|内容|正文|(?:输入|对话|聊天)?框里?的?|刚才?那[句段条]|话|它|消息|草稿|一下)*"
# “重新写一遍”“整句重写一下”：没说写成什么
_WRITE_WHAT = re.compile(rf"(?:(?:感觉|觉得|好像)?(?:不太?[对好行]|不太?合适|有点怪|算了))?[，,\s]*(?:把|将)?{_ALL}(?:我想|你|帮我)?(?:改改|(?:重新?|再)(?:改|换|写|说|来|弄)|重写|改写|从头写|推倒重来|改|换)(?:成|为)?(?:一下|[一两]遍|一次|[一个]?个?(?:说法|句子?|话)|一?句话?|吧|啊|呀|了|嘛|呗|行吗|好吗)*")
_WRITE_NEW = re.compile(rf"(?:不对|不好|不行|算了)?[，,\s]*(?:(?:把|将)?{_ALL}(?:重新?|再|另外)?(?:改|换|写|改写)(?:成|为)|(?:把|将)?{_ALL}(?:重写|重新写|重新说|重来|换个说法|换一句|换句话)(?:一下|成|一句|一遍|个)?(?:说|写|是)?){_Q}(?P<x>.+?)[”\"」]?", re.S)
_SWAPS = re.compile(r"(?:把|将).{1,20}?(?:改|换|删|去掉)|(?:改|换)(?:成|为)(?=..|$)")
_ANEW = re.compile(rf".{{0,16}}?(?:重写|重新写|重来|重新来|从头写|推倒重来|全删了|都不要|整个换|全换)[^，,]{{0,4}}{_GAP}+(?:就)?(?:写成?|说|改成|换成){_Q}(?P<x>.+)", re.S)
_WHOLE_WORD = re.compile(r"整[句段条个]|全|内容|正文|框|重写|重新|重来|换一句|换句话|换个说法|那[句段条]|这[句段条]")


def follow(said: str, text: str, who: Optional[str] = None) -> Optional[Next]:
    """框里写着 text、还没发，他接着说了这句：要怎样。说的是别的事就回 None。who：写给谁的；空串是没记下来，None 是不管给谁。"""
    s = re.sub(r"^(?:嗯+|呃+|哦|啊|哎|诶|那个|你(?!改成|换成|改为)|帮我|给我|麻烦|请|\s|，|,)+(?=.{2})", "", str(said or "").strip())
    s = re.sub(rf"{_GAP}+$", "", s)
    if not s or re.search(r"[吗没么]$", s):
        return None
    if (m := _GO.fullmatch(s)) and not (m["end"].strip() == "了" and not re.search(r"可以|能|就|都|确认|直接", s[:m.start("end")])):
        name = re.sub(r"^(?:他们?|她们?|对方|它)$", "", m["who"] or "")
        return Next("who" if name and who is not None and not _only(name, who) else "go", name)
    if _WEAK.fullmatch(s):                     # “可以”“就这样”：不一定是在说它
        return Next("go", weak=True)
    clauses = [p for p in re.split(rf"[，,。；;！!]+", s) if _bare(p)]
    if _clears(s) or len(clauses) > 1 and not re.search(r"改|换|写(?!的)|补|加|发(?:吧|出去)", s) \
            and any(_clears(p.strip()) for p in (clauses[0], clauses[-1])) and not re.search(r"[句词字]|前|后", re.sub(r"(?:那|这)(?:几|些)?[句条段个]?(?:话|字)?|(?:字|话)(?=都|全)", "", s)):
        rest = "，".join(p for p in clauses if not _clears(p.strip()))
        if not re.search(_THING, rest, re.I) and not _ELSE.search(rest):      # “下载里那些安装包，都给我删掉”：不是说这条
            return Next("clear", weak=not any(_clears(p.strip()) and _POINTS.search(p) for p in clauses) or bool(rest) and not re.search(r"说|写|发|字|话|他|她|不对|不好|不行|唉", rest))
    if held(s) and not re.search(r"[补加添改换删重写]|去掉", s) or _YES.fullmatch(s):
        return Next("keep", weak=True)
    if len(clauses) > 1 and not re.search(r"[别不没改加删换把补说写]", re.sub(r"不用?改了?|没问题|没毛病|没错|不错", "", "".join(clauses[:-1]))) and all(len(_bare(p)) <= 10 for p in clauses[:-1]):
        last = re.sub(r"^(?:给(?P<n>[^，,。]{1,8}?))(?=发)", lambda m: "" if who is None or _only(m["n"], who) else m[0], clauses[-1].strip())
        if (m := _GO.fullmatch(last)) and not m["who"] and m["end"].strip() != "了":
            return Next("go")                      # “念得对，发送”“我看过了，挺好，给许知远发过去吧”
    s, then, waits = _then(s)
    if not s:
        return Next("keep")
    parts = [p for p in re.split(r"[，,。；;！!]+\s*|(?<![a-z])\s+(?![a-z\s])", s, flags=re.I) if p]      # “把 title 改成 weekly report”中间不断开
    if not ((m := _BETTER.fullmatch(s)) and _find(text, m["a"])) and (at := next((i for i, p in enumerate(parts) if _SWAPS.match(p)), 0)) and not re.search(r"[补加添删]|重写|不是", "".join(parts[:at])):      # “说早了还没到呢，把我到改成我快到”
        s = s[s.index(parts[at], sum(map(len, parts[:at]))):]
    if not then and len(parts) > 1 and all(not re.search(r"[别不没改加删换把]", p) and len(p) <= 12 for p in parts[:-1]) and (m := _GO.fullmatch(parts[-1])) and not m["who"] and m["end"].strip() != "了":
        return Next("go")      # “我看了一下挺好的，发吧”
    if _WRITE_WHAT.fullmatch(s):
        return Next("new")
    got = _edit(s, text)
    if got is None:
        return Next("go") if waits is False and then and re.fullmatch(rf"{_OKAY}*", s) else None
    new, sure = got
    if not new:
        return Next("lost", s)
    return Next("set", new, not sure, then and not waits)


def says_go(said: str) -> bool:
    """这句就是叫发的：“发吧”“可以发了”。"""
    got = follow(said, "", "")
    return got is not None and got.do == "go"


def _then(s: str) -> Tuple[str, bool, bool]:
    """“……，然后发出去”“……，先别发”：→（剩下的话, 改完就发, 说了先别发）"""
    m = re.search(rf"{_GAP}*(?:然后|再|就|改(?:完|好)(?:了)?就?|完了|之后|直接|可以|，|,)+(?:帮我|给我|就|直接|可以|把它)*(?:发(?:送|出去|过去|了)?|send(?: it)?)(?:吧|了|啊|呗)*\Z", s, re.I)
    if m and re.search(r"然后|再|就|完|好|之后|直接|可以", m[0]):
        return s[:m.start()], True, False
    if m:
        return s[:m.start()], False, True      # “补一句你慢慢来，发吧”：分不清“发吧”是不是要写的，先不发
    for m in re.finditer(r"[，,。；;！!\s]+", s):
        if s[m.end():] and _order(s[:m.start()]):
            s = s[m.end():]
            break
    lead = re.match(rf"(?:{_STOP.pattern}|{_GAP}|儿|啊|哎|诶|我|先)+(?=再|还[要得]|把|后面|前面|最后|加|补|改|换|删|整|重)", s, re.I)
    if lead and lead.end() < len(s):
        s = s[lead.end():]
    chain, rest = _chain(s)
    if chain and chain[-1][2] and any(k in _STRONG or k in ("done", "mine", "look", "put") for k, *_ in chain) and re.search(r"[补加添改换删重写]|去掉", rest):
        return re.sub(rf"{_GAP}+$", "", rest), False, True
    return s, False, False


def _edit(s: str, text: str) -> Optional[Tuple[str, bool]]:
    """→（改好的全文, 说得明不明白）；要改但没找到地方的全文是空串；不是在说改字回 None。"""
    pieces = [p for p in re.split(r"(?<=[，,。；;！!？?\n])", text) if p.strip()]
    if m := _CUT_LAST.fullmatch(s):
        n = m["n"] or m["m"]
        if len(pieces) < 2:
            return "", False
        i = {"第一": 0, "前面": 0, "开头": 0, "第二": 1, "第三": 2}.get(n, len(pieces) - 1)
        if i >= len(pieces):
            return "", False
        return _trim("".join(pieces[:i] + pieces[i + 1:])), True
    if m := re.fullmatch(r"(?:把)?(?:最后|后面)(?:那|这)?([一两二三四五六])个字(?:删(?:掉|了)|去掉|不要)(?:了|吧)*", s):
        return text[:-_NUM[m[1]]], True
    if m := _ANEW.fullmatch(s):
        return _trim(m["x"]), True
    s = re.sub(rf"(?<=.{{4}}){_GAP}+(?:帮我|给我|你)?(?:改|换|修)(?:一下|改|过来|掉)(?:吧|啊|哈)?(?:{_GAP}*先?别发)?$", "", s)      # “不是楼下，是停车场，改一下”
    if (m := _WRITE_NEW.fullmatch(s)) and (_WHOLE_WORD.search(s[:m.start("x")]) or not _elsewhere(m["x"]) and len(_bare(m["x"])) >= max(4, 0.6 * len(_bare(text)))):
        return _trim(m["x"]), True
    if (m := _BETTER.fullmatch(s)) and (at := _find(text, m["a"])) is not None:      # “别担心听着有点肉麻，换成有事找我”
        return text[:at[0]] + _trim(m["b"]) + text[at[1]:], True
    if m := _NOT_THIS.fullmatch(s) or _SWAP.fullmatch(s):
        at = _find(text, m["a"])
        if at is not None:
            new = _trim(m["b"])
            new = re.split(r"[，,。]", new)[0] if len(_bare(m["a"])) <= 2 and len(re.split(r"[，,。]", new)[0]) <= 3 else new      # “你改成您，客气点”：后半句是说明
            return text[:at[0]] + new + text[at[1]:], True
        return ("", False) if re.fullmatch(r"(?:最?[前后]面?|第.|最后.?|[前后]半)[句段](?:话)?|开头|结尾|语气|称呼|标点", m["a"]) else None      # 框里没有这几个字：说的是闹钟、头像、别处的字
    if m := _WRITE_NEW.fullmatch(s):               # “改成楼上”：只说了新的，看哪几个字跟它像
        x = _trim(m["x"])
        if _elsewhere(x):
            return None                            # “改成静音”“换成微信”
        if len(x) > 5:
            return ("", False) if re.match(r"[我你您咱他她它今明后]", x) else None
        spots = [i for i in range(len(text) - len(x) + 1) if 2 * sum(a == b for a, b in zip(text[i:i + len(x)], x)) >= len(x) > 1]
        return (text[:spots[0]] + x + text[spots[0] + len(x):], True) if len(spots) == 1 else ("", False) if spots else None
    if (m := _CUT_PIECE.fullmatch(re.sub(r"[，,。]\s*[^，,。改换删加补写发]{1,8}$", "", s))) and (at := _find(text, m["a"])) is not None:      # “别担心那句去掉吧，怪怪的”
        here = len(re.findall(r"[，,。；;！!？?\n]+(?=.)", text[:at[0] + 1]))
        return (_trim("".join(pieces[:here] + pieces[here + 1:])), True) if len(pieces) > 1 else ("", False)
    if (m := _CUT.fullmatch(s)) and (a := m["a"] or m["b"]):
        at = _find(text, a)
        return (_trim(text[:at[0]] + text[at[1]:]), True) if at is not None else None
    if m := re.fullmatch(r"(?:把|将)?(前|后)半[句段](?:话)?(?:给我|都|就)*(?:删(?:掉|了|除)?|去(?:掉|了)|不要了?|拿掉)(?:[，,].*)?", s):
        return (_trim("".join(pieces[1:] if m[1] == "前" else pieces[:-1])), True) if len(pieces) == 2 else ("", False)
    m = _ADD.fullmatch(s)
    if m and (m["one"] or m["where"] or re.match(r"(?:再|还要?|又)?(?:补充|追加|补|加上|加个|添)", s) and re.search(r"补|追加|[加添]上|再加|再添", s[:m.start("x")])):
        x, front = _trim(m["x"]), bool(re.search(r"前|开头|句首", m["where"] or ""))
        if re.match(r"(?:称呼|标点|表情|问候|落款|署名|名字|客套话?)", x):
            return "", False                       # “前面加个称呼，加上知远”：说的是加什么，不是照着写
        if re.search(r"条|封", m["one"] or "") and re.match(r"(?:给|跟|向|对|告诉)", x) or not (m["one"] or m["where"] or m["say"]) and _elsewhere(x):
            return None                            # “再写一条给妈妈，说我到家了”是另一条；“再加个闹钟”不是要写的字
        if (k := re.fullmatch(r"(.+?)[”\"」]?[这那]?([一两二三四五六])个字", x)) and len(_bare(k[1])) == _NUM[k[2]]:
            x = _trim(k[1])                        # “加上谢谢两个字”
        if not _bare(x) and not re.search(r"\S", x) or re.match(r"(?:行|列|页|空格|图|表情|附件)", x):
            return None
        glue = "" if re.match(r"[，,。！!？?~～…]", x) or not m["one"] and len(x) <= 1 or re.fullmatch(r"(?:感叹号|问号|句号)", x) else "，"
        x = {"感叹号": "！", "问号": "？", "句号": "。"}.get(x, x)
        return (x + glue + text if front else re.sub(r"[，,。\s]+$", "", text) + glue + x), True
    return None


def _trim(s: str) -> str:
    return re.sub(r"[\s，,。]+$", "", re.sub(r"^[\s，,。]+", "", s or "")).strip("“”\"「」")


def _elsewhere(x: str) -> bool:
    """短短一个词，说的是电脑上的东西；“文件我发你了”是要写的话。"""
    return _ELSE.search(x) is not None and (len(_bare(x)) <= 6 or re.search(r"(?:闹钟|提醒|日程|待办|格式|模式)$", x) is not None)


def _clears(s: str) -> bool:
    at = 0
    while at < len(s):
        m = _CLEAR.match(s, at)
        if m is None or m.end() == at:
            return False
        at = m.end()
    return _CLEARS.search(s) is not None


def _only(name: str, who: str) -> bool:
    """说的就是 who 这一个人；“张三和李四”不是，不知道写给谁的也不是。"""
    from .chat import names
    return bool(who) and (_bare(name) == _bare(who) or not names(name) and _near(name, who))


def _near(a: str, b: str) -> bool:
    from .chat import SURE, alike
    return alike(a, b) >= SURE


def _find(text: str, a: str) -> Optional[Tuple[int, int]]:
    """a 在 text 里的哪一段：一字不差的先认，没有再按读音找；有两处一样的不猜。"""
    from . import phonetic
    a = _trim(a)
    if not a:
        return None
    if text.count(a) == 1:
        return text.index(a), text.index(a) + len(a)
    if a in text or len(a) < 2:
        return None
    want = phonetic.syllables(a)
    hits = [i for i in range(len(text) - len(a) + 1) if len(phonetic.syllables(text[i:i + len(a)])) == len(want) == len(a) and all(phonetic.same(x, y) for x, y in zip(want, phonetic.syllables(text[i:i + len(a)])))]
    return (hits[0], hits[0] + len(a)) if len(hits) == 1 else None
