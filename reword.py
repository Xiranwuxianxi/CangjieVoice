"""本机听不懂的一句话，请模型翻成一句明白的口令，再由本机马上去办（“滑到旁边那个桌子上”→“切到右边的桌面”）。

只让它听懂，不让它动手：回来的只有一行字，还要照普通口令的规矩走一遍。关掉、删掉、发出去这类，他原话里没说就不认。
它也拿不准时回一个短问题，拿去问用户。纯标准库。
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable, Iterable, Iterator, Optional, Tuple

WAIT_S = 1.6         # 从问出去算起，最多等这么久（实测一半在 0.8 秒内、九成在 1.35 秒内）；等不到就照老办法看着屏幕办
MAX_SAID = 26
MISSES, REST_S = 2, 60.0      # 连着这么多次没等到（断网、模型慢），就歇这么久再问：不然句句白等

COMMANDS = """切到左边的桌面 / 切到右边的桌面 / 切到第N个桌面 / 看看所有窗口 / 显示桌面
打开X（软件、网站、文件夹）/ 切到X窗口 / 切到X标签页 / 第N个标签页 / 下一个标签页 / 上一个标签页 / 新建标签页
关闭当前窗口 / 关闭当前标签页 / 最小化窗口 / 最大化窗口 / 全屏 / 退出全屏 / 切换窗口
往下翻 / 往上翻 / 回到顶部 / 滚到底部 / 返回 / 前进 / 刷新 / 放大页面 / 缩小页面
暂停 / 继续播放 / 下一个视频 / 快进 / 快退
电脑声音大一点 / 电脑声音小一点 / 电脑静音 / 屏幕亮一点 / 屏幕暗一点 / 截图 / 锁屏 / 几点了 / 还有多少电
点击X（X 是眼前写着的字）/ 搜索X / 输入X / 复制 / 粘贴 / 撤销 / 全选 / 保存"""

SYSTEM = f"""你只负责听懂，不动手。用户对着电脑说了一句话，是语音转成的字，可能听错字、多字、少字。把它翻成一句标准口令。
标准口令只有这些：
{COMMANDS}

只回一行，四选一：
做：<一句标准口令>    意思清楚，一句口令就办完
问：<一句很短的问题>  两种意思都说得通，而且做错了麻烦
聊                    他在提问、闲聊，不是要动手
看                    要看着屏幕找位置、要好几步、口令里没有的

规矩：
- X 用他说的、或者下面列出来的名字；读音像、意思对得上、中英文对得上的，都照列出来的那个写。
- 只念了一个名字：列出来的里有，就是点击它；是个软件或网站，就是打开它。
- 打开、点击、切到后面的 X，得是他话里提到的（字一样、读音像、中英文对得上）；他没提到叫什么（“用我这个”“点四”），回“看”，不许挑一个替他填上。
- 说的是感觉（太吵、太黑、看不清、字小），翻成能解决它的那句。
- 说得省，就接着“刚才说过”的那件事想；刚打开了什么又说关了，就是关闭当前窗口。
- 他没说关、删、退出、发送，就绝不翻成那些。
- 他说了要做什么就是什么：说点击就是点击，说打开就是打开，不许换成切到、关闭；说了名字就用那个名字，不许换成“当前窗口”。口令里没有的动作（双击、弹出、退出某个软件）回“看”。
- 八成有把握就“做”，别动不动就问；完全对不上才回“看”。不解释。

例子：
我想用一下计算器 → 做：打开计算器
声音有点吵 → 做：电脑声音小一点
看看我收藏的那些（名字里有“收藏夹”）→ 做：点击收藏夹
改特哈布（名字里有“GitHub”）→ 做：点击GitHub
这段话帮我改通顺 → 看
右边第二个按钮 → 看
明天要不要带伞 → 聊"""

_LINE = re.compile(r"\s*(做|问|聊|看)\s*(?:[：:]\s*(.*))?$")
_NAME = r"(?!.*(?:然后|接着|并且|告诉|转告|发给|发消息|回复他|，|,|；|;|。))[^\n]{1,30}"
_N = r"[一二两三四五六七八九十\d]{1,3}"
_FORMS = re.compile(      # 跟 COMMANDS 一一对应，加一种口令两边都要写
    rf"切到(?:左边|右边|第{_N}个)的?桌面|看看所有窗口|显示桌面|(?:打开|切到|点击){_NAME}|(?:切到)?第{_N}个标签页|(?:切到)?[上下]一个标签页|新建标签页|"
    rf"关闭当前(?:窗口|标签页)|最[大小]化窗口|(?:退出)?全屏|切换窗口|往[上下]翻(?:一点|一页)?|回到顶部|滚到底部|返回|前进|刷新(?:页面)?|(?:放大|缩小)页面|"
    rf"暂停|继续播放|[上下]一个视频|快[进退](?:{_N}秒)?|电脑声音[大小]一点|(?:电脑|取消)静音|屏幕[亮暗]一点|截图|锁屏|几点了|还有多少电|"
    rf"搜索[^\n]{{1,36}}|输入[^\n]{{1,36}}|复制|粘贴|撤销|全选|保存")
_BARE = re.compile(r"(?:切到|切换|打开|点击|关闭|往[上下]翻|回到顶部|滚到底部|返回|前进|刷新|放大|缩小|暂停|继续播放|电脑|屏幕|截图|锁屏|搜索|最[大小]化|新建|[上下]一个)")

# “那个事情成不成呢”“这题难不难”：明摆着在问，翻不成口令，别让他白等。“换个桌面好不好”是客气地吩咐，照样去问
_PLAIN_ASK = re.compile(r"(?:贵不贵|难不难|冷不冷|热不热|远不远|准不准|值不值|累不累|忙不忙|靠不靠谱|划不划算|严不严重|重不重要|安不安全)(?:呢|啊|呀)?$|"
                        r"^(?:那个|这个|那件|这件|那种|这种|[我你他她咱]们?的)[^帮把给让将]{0,6}?(?:事情|事儿?|问题|办法|方案|想法|主意|计划|方法|说法)(?:到底|究竟)?(?:成不成|行不行|好不好|对不对|可不可行|可不可以)(?:呢|啊|呀)?$")


# 数着第几个、说着位置的按钮、要发给谁的：一句口令办不完，等它也是白等
_NOT_ONE = re.compile(r"第\s*[一二两三四五六七八九十\d]|倒数|[左右][上下]角|(?:[左右上下]|中间|旁)(?:边|面|侧)?的?(?:那|这)?(?:一)?(?:个|张|条)?(?:按钮|图标|链接|选项|图片?|输入框|菜单|头像)|"
                      r"(?:发|转|传|寄)(?:给|到)|转告|告诉(?!我)|[跟和].{1,6}[说讲]|给(?!我).{1,6}(?:发|回|打(?!开))|回(?:他|她|一?[个条句])")


# 他自己说出口的动作 → 模型翻出来的口令可以是哪几种；空的是口令里根本没有的，翻成什么都是换了一件事
_ACTS = (("double", r"双击", ()), ("menu", r"右键(?:点击?|单击)?|右击", ()), ("eject", r"弹出|推出", ()), ("quit", r"退出|退掉", ("close", "other")), ("close", r"关闭|关掉|关上|关了|关一下|叉掉", ("close", "other")),
         ("delete", r"删除|删掉|删了|卸载|移除", ("click",)), ("change", r"安装|更新|升级|重启|重命名|拖动|移动", ("click",)),
         ("open", r"打开|点开|启动|运行", ("open", "switch", "click", "other")), ("switch", r"切换?到|切回", ("switch", "open", "click", "other")), ("click", r"点击|单击|点一下|按一下|点(?!歌|赞|餐|外卖|播)", ("click",)))
_POLITE = r"(?:请|麻烦|你|帮我|帮忙|给我|直接|再|就|那|嗯|，|,|\s)*"
_END = r"(?:一下|吧|呗|啊|呀|啦|了|去|来|谢谢|[。.!！?？~～\s])*"
_FULLY = r"(?:彻底|完全|立刻|立即|马上|赶紧|直接|都|给我|\s)*"
_HERE = re.compile(r"(?:(?:这|那|当前|现在|眼前|最前面)(?:的|一)?(?:个|页|张)?(?:的)?|它|刚(?:才|刚)?(?:打开|开)?的?)*(?:窗口|标签页?|网页|页面?|软件|程序|应用|界面|东西|全屏(?:模式)?|那?个|的)?")
_LATIN = re.compile(r"[A-Za-z]{2}")


def told(said: str) -> Tuple[str, str, Tuple[str, ...]]:
    """他自己说了要做什么、对什么做 → (动作, 名字, 可以翻成哪几种)。没说动作（“声音有点吵”）是空的；名字空着是说眼前这个。"""
    s = str(said or "").strip()
    for i, form in enumerate((rf"{_FULLY}(?:%s)(?:一下)?(?P<x>.*?)", rf"(?:把|将)(?P<x>.+?){_FULLY}(?:%s)", rf"(?P<x>.+?){_FULLY}(?:%s)")):      # 动词打头的先认：“点那个删除”是点击
        for act, words, ok in _ACTS:
            words = words.split("|点(?!")[0] if i and act == "click" else words      # “再翻一点”的点不是点击
            m = re.fullmatch(_POLITE + form % words + _END, s)
            if m:
                x = m["x"].strip(" “”\"'「」")
                return act, "" if _HERE.fullmatch(x) else re.sub(r"^(?:那个|这个|我的)(?=.{2})", "", x), ok
    return "", "", ()


def _same_thing(his: str, made: str) -> bool:
    """模型写的名字是不是他说的那个：字面带着、读音像、中英文对得上、是同一个软件，都算。"""
    from desktop import apps, phonetic
    a, b = apps.norm_key(his), apps.norm_key(made)
    if a in b or len(b) >= 2 and b in a:
        return True
    ix = apps.default_index()
    one, two = ix.resolve(his, wait=False), ix.resolve(made, wait=False)
    if one.known:      # 他说的是认得的软件、网站：就得还是它
        return two.known and one.target == two.target
    if phonetic.score(his, made) >= 0.6 or phonetic.cross_score(his, made) >= 0.6:
        return True
    if _LATIN.search(his):
        return False
    return bool(_LATIN.search(made)) or any(a[i:i + 2] in b for i in range(len(a) - 1))      # “刷题那个页面”→ LeetCode：字面比不出来，信它


# 同一样东西的两种叫法（字和读音都比不出来的）
_ALIKE = tuple(re.compile(x, re.I) for x in (
    r"注册|sign ?up|register|创建账号", r"登[录陆]|log ?in|sign ?in", r"退出登录|注销|log ?out|sign ?out", r"设[置制]|偏好|settings?|preferences|options", r"搜索?|查找|search|find", r"下载|download", r"上传|upload",
    r"保存|save", r"取消|cancel", r"确[定认]|好的|\bok\b|confirm", r"关闭|close", r"继续|continue", r"下一[步页个]|next", r"上一[步页个]|返回|back|previous", r"首页|主页|home", r"播放|play", r"暂停|pause", r"编辑|edit",
    r"分享|share", r"复制|copy", r"新建|new|create", r"开始|start|begin", r"帮助|help", r"历史|以前看过|看过的|history", r"收藏|favou?rites?|bookmarks?|starred", r"讨论|discuss\w*", r"评论|comments?", r"问题|problems?|issues?|questions?",
    r"消息|messages?", r"通知|notifications?", r"个人(?:资料|主页|中心)|头像|profile|account|账[号户]", r"文件|files?", r"视频|videos?", r"图片|照片|相册|photos?|images?|gallery", r"听歌|歌单|放歌|音乐|music", r"上网|网页|浏览器|browser|chrome|safari|edge",
    r"拍照|自拍|相机|摄像头|camera", r"邮[箱件]|e?-?mail|outlook", r"日历|日程|calendar", r"地图|导航|maps?", r"计算器|算[个一数账]|calc\w*", r"天气|weather", r"终端|命令行|terminal", r"代码|code", r"扣扣|企鹅|qq", r"微信|wechat|weixin",
    r"访达|finder", r"表格|excel|numbers", r"文档|word|pages", r"幻灯片|演示|ppt|powerpoint|keynote", r"接受|同意|accept|agree|allow", r"跳过|skip", r"更多|more", r"菜单|menu"))
# 句句都有、说明不了是哪个东西的字
_COMMON = frozenset("我你他她它们这那哪个些的地得了着过吧呢啊呀嘛吗哈哦嗯哎就也都还再又很太真不没有是在和跟把被给让帮用要想会能可以来去到上下里外前后左右中大小多少一二两三四五六七八九十几第点开关看说做弄打放按切换回找走好行对么什怎样子时候现今天人事东西家先快慢")


def _mentioned(said: str, made: str) -> bool:
    """模型写的这个名字，他话里到底提到过没有：字面、读音、中英文、另一种叫法，有一样对得上就算。真实出过的错：“用我这个”翻成了“点击 Claude”。"""
    from desktop import apps, phonetic
    his, x = heard_as(said), heard_as(made)
    if not x or x in his or len(his) >= 2 and his in x or set(x) & set(his) - _COMMON & set(re.sub(r"[a-z0-9]", "", x)):
        return True
    if any(a.search(made) and a.search(said) for a in _ALIKE) or len(phonetic.syllables(made)) >= 2 and phonetic.related(said, made):
        return True
    words = {w for w in re.findall(r"[a-z]{3,}", phonetic.canon(made))}
    hard = re.sub(r"g(?=[iey])", "k", made, flags=re.I)      # GitHub 的 g 念硬的
    if words & set(re.findall(r"[a-z]{3,}", phonetic.canon(said))) or _LATIN.search(made) and max((phonetic.cross_score(said[i:i + n], name) for name in {made, hard} for n in (3, 4, 5, 6) for i in range(max(1, len(said) - n + 1))), default=0) >= 0.8:
        return True
    ix = apps.default_index()      # 同一个软件的另一个名字
    want = ix.resolve(made, wait=False)
    return want.known and any((got := ix.resolve(his[i:i + n], wait=False)).known and got.target == want.target for n in range(2, 7) for i in range(len(his) - n + 1))


def _names_one(said: str) -> bool:
    from desktop import apps
    s = re.sub(r"(?:我|就)?(?:不要|不用|不想要|不看|用完|看完|弄掉|收掉|收起来).*$", "", str(said or "").strip()).strip()
    s = re.sub(rf"^{_POLITE}(?:把|将)?(?:那个|这个)?", "", s)
    return bool(_LATIN.search(s)) or len(s) >= 2 and apps.default_index().resolve(s, wait=False).known


def _named_by_him(said: str, line: str) -> bool:
    """“打开X”“点击X”“切到X窗口”里的 X 是他提到的，不是模型替他挑的。别的口令没有名字，不管。"""
    m = re.fullmatch(r"(?:打开|点击|切到)(.+?)(?:窗口|标签页)?", line)
    return m is None or bool(re.search(r"桌面$|^第.{1,3}个|^[上下]一个", m[1])) or _mentioned(said, m[1])


def kept(said: str, line: str) -> bool:
    """口令还是不是他说的那件事：动作没换，名字没换。真实出过的错：“把 CC Switch 彻底退出”翻成“关闭当前窗口”，关掉了他正用着的另一个软件。"""
    act, name, ok = told(said)
    if not act:      # “CC Switch 不要了”：没说动词，可点了名，也不能拿眼前这个去关
        return not (line.startswith("关闭当前") and _names_one(said)) and _named_by_him(said, line)
    if not (name and len(name) >= 2) and not _named_by_him(said, line):      # “点四”“点这个”：没说名字，或者只剩一个字
        return False
    m = re.match(r"(打开|切到|点击|关闭)", line)
    kind = {"打开": "open", "切到": "switch", "点击": "click", "关闭": "close"}.get(m[1] if m else "", "other")
    if kind == "switch" and re.search(r"(?:桌面|标签页)$", line) and re.search(r"第|[左右]边", line):
        kind = "other"
    if kind == "close":      # 只有“当前窗口 / 标签页”两种：点了名的、说的是另一种的，都不能关眼前这个
        return kind in ok and not name and not (re.search(r"标签|网页|页", said) and line.endswith("窗口") or "窗口" in said and line.endswith("标签页"))
    if kind == "click" and heard_as(line[2:]) == heard_as(said):
        return True      # “退出登录”→“点击退出登录”：是照着他念的那几个字去点
    if kind not in ok:
        return heard_as(line) in heard_as(said)      # “点一下返回”→“返回”
    if act in ("delete", "change"):
        return heard_as(line[2:]) in heard_as(said) and not name
    if kind == "other":
        return not _LATIN.search(name)
    return not name or _same_thing(name, line[2:].removesuffix("窗口").removesuffix("标签页"))


def heard_as(text: str) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


def worth(said: str) -> bool:
    """短短一句、像是一件事的才问；一长串、好几步的直接看着屏幕办。"""
    s = str(said or "").strip()
    act, name, ok = told(s)
    if act and (not ok or act in ("quit", "close") and name):      # 双击、弹出、退出某个软件：口令里没有，问了也是白等
        return False
    n = len(re.sub(r"[\W_]+", "", s))
    from desktop import heavy
    if heavy.only_named(s):      # “结账”“Delete”：翻成“点击结账”等于替他点头，看着屏幕办
        return False
    return 2 <= n <= MAX_SAID and not _NOT_ONE.search(s) and not _PLAIN_ASK.search(re.sub(r"[\s。.？?！!]+$", "", s)) and not re.search(r"然后|接着再|，再|之后|先.{1,12}再|写一|总结|翻译|整理|第.{1,3}[个条张篇].{0,3}(?:视频|商品|结果|文章|问题)", s)


def read(line: str, said: str) -> Optional[Tuple[str, str]]:
    """模型回的那一行 → ("do", 口令) / ("ask", 问题)；别的都是 None，照老办法办。"""
    first = (str(line or "").strip().splitlines() or [""])[0]
    m = _LINE.match("做：" + first if _BARE.match(first) else first)      # 有时会漏写“做：”
    if m is None:
        return None
    kind, rest = m.group(1), (m.group(2) or "").strip().strip("“”\"'「」<>。")
    if kind == "问" and 3 <= len(rest) <= 40:
        return "ask", rest.rstrip("？?") + "？"
    if kind != "做" or not 1 < len(rest) <= 40 or " / " in rest or re.search(r"[XN](?![a-zA-Z])", rest) and not re.search(r"[XN](?![a-zA-Z])", said, re.I):
        return None
    from desktop import heavy      # 用到才引：光引入这个文件只靠标准库
    form = _FORMS.fullmatch(rest)
    if form is None:      # 只认上面列着的那几种口令：发消息、睡眠、扔进回收站这些，绝不由模型起头
        return None
    if not rest.startswith("搜索") and heavy.unsaid(rest, said):
        return None      # 收不回来的、要关掉什么的：他自己没说，就不能是模型替他说的
    if not kept(said, rest):
        return None      # 他说了做什么、对谁做，模型不能换成别的
    same = lambda t: re.sub(r"[\W_]+", "", t).lower()      # noqa: E731
    if rest.startswith("输入") and same(rest[2:]) not in same(said):
        return None      # 要打的字得是他说的
    if heavy.only_named(said) and same(re.sub(r"^点击", "", rest)) == same(said):
        return None      # 他光念了“结账”，没说点它
    return None if same(rest) == same(said) else ("do", rest)


def prompt(said: str, front: str, names: Iterable[str], lately: Iterable[Tuple[str, str]]) -> str:
    seen = list(dict.fromkeys(n.strip()[:30] for n in names if n and n.strip()))[:70]
    talk = "\n".join(f"他：{u[:60]}\n电脑：{a[:40]}" for u, a in list(lately)[-3:])
    return f"最前面：{front[:80] or '桌面'}\n眼前和开着的名字：{'、'.join(seen) or '（没有）'}\n刚才说过：\n{talk or '（没有）'}\n\n现在他说：{said}"


def start(ask: Callable[[list, threading.Event], Iterator[str]], messages: list, said: str, wait_s: float = WAIT_S,
          tell: Callable[[bool], None] = lambda came: None) -> Callable[[], Optional[Tuple[str, str]]]:
    """马上在后台问出去；返回一个函数，要用的时候调它等结果，过了时候返回 None 并断开。tell 告诉外面这次等没等到回话。"""
    stop, done, got = threading.Event(), threading.Event(), [""]
    at = time.monotonic()

    def work() -> None:
        try:
            for piece in ask(messages, stop):
                got[0] += piece
                if "\n" in got[0].strip() or len(got[0]) > 80 or got[0].strip()[:1] in ("看", "聊"):      # 不是一句口令能办的：不用听它说完
                    break
        except Exception:  # noqa: BLE001 —— 问不到就当没这回事
            got[0] = ""
        finally:
            done.set()

    threading.Thread(target=work, name="reword", daemon=True).start()

    def result(cancel: Optional[threading.Event] = None) -> Optional[Tuple[str, str]]:
        end = at + wait_s
        while not done.wait(min(0.03, max(0.0, end - time.monotonic()))):
            quit_ = cancel is not None and cancel.is_set()
            if quit_ or time.monotonic() >= end:      # 他喊停、改口了，或者到时候了
                stop.set()
                if not quit_:
                    tell(False)
                return None
        stop.set()
        tell(bool(got[0].strip()))
        return None if cancel is not None and cancel.is_set() else read(got[0], said)
    result.drop = stop.set      # 本机已经办了：不用它了
    return result
