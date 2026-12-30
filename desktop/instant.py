"""中英双语零模型快通道：高频单步口令在 1ms 内直译成标准 DSL，不调用大模型。

只处理“整句就是一个动作”的口令（整句正则 fullmatch），含“然后/并且/接着/and/then”等多步连接词、
或带额外宾语的复杂语句一律返回 None 交给大模型。命中后产出的 DSL 仍由 runner 走同一条 SafetyGate 与模式检查。
浏览器专属快捷键（查找/后退/前进/刷新/新建/切换/关闭标签）只在前台是浏览器时生效（浏览器守卫）。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from . import apps, draft, editing, everyday, explorer, gist, seek, sites
from .roll import HERE, PAGE, loose as rolls, roll
from .protocol import Platform

REPEAT_WINDOW_S = 15.0
MAX_LEN = 48
MAX_TYPE_LEN = 240  # 语音打字口令允许更长内容（如邮箱、地址、一整句话）

RETYPE_WINDOW_S = 60.0
_EDITOR = re.compile(r"notepad|textedit|text-editor|gedit|\bkate\b|mousepad|pluma|\bxed\b|typora|obsidian|sublime|markdown|wordpad|onenote|notion|evernote|\bnotes\b|^pages$|soffice|libreoffice|\bcode\b|cursor|idea|pycharm|webstorm|devenv", re.I)
_TERMINAL = re.compile(r"terminal|iterm|konsole|powershell|\bcmd\b|alacritty|kitty", re.I)
# 网页里写着的整篇东西、一封封邮件、一张张照片：在这些页面上全选再删，删掉的不是输入框里的字
_HOLDS = re.compile(r"文档|表格|幻灯片|笔记|语雀|石墨|飞书|notion|\bdocs\b|\bsheets\b|邮箱|邮件|收件箱|mail|outlook|网盘|云盘|相册|\bdrive\b|photos|编辑", re.I)
_VIDEO = re.compile(r"哔哩|bilibili|youtube|优酷|爱奇艺|腾讯视频|芒果|抖音|西瓜视频|快手|twitch|netflix|vimeo|虎牙|斗鱼|视频|直播|影院|第.{1,4}集", re.I)
_PLAYER = re.compile(r"vlc|potplayer|mpv|mplayer|\biina\b|quicktime|totem|celluloid", re.I)
# 光说“保存”时还没有名字的新文件：弹出来的是“存到哪”，不是已经存好了
_UNNAMED = re.compile(r"^\*?\s*(?:无标题|未命名|untitled|新建|文档\s*\d|文字文稿\s*\d|工作簿\s*\d|演示文稿\s*\d|document\s*\d|book\s*\d|presentation\s*\d)", re.I)
# “刷新下”“保存下”就是“……一下”；“放下”“留下”“往下”不是
_XIA = re.compile(r"^(刷新|保存|复制|粘贴|撤销|重做|全选|截图|截屏|录屏|打印|放大|缩小|加粗|居中|剪切|求和|最小化|最大化|暂停|静音|后退|前进|返回|重命名)下(?=$|[吧呗啊呀了。.!！])")
_NTH = (r"(?:(?:下|上|前|后|最后|左|右|另外?|旁)(?:面|边)?的?(?:那|一|这)*|第[一二两三四五六七八九十\d]+)(?:个|张|首|集|页|项|条|章|封|份|篇)(?:(?:文件|视频|链接|图片|照片|结果|邮件|消息|页面|网页|窗口|标签页?|选项|按钮))?"
        r"|(?:上|下|左|右|旁|里)(?:面|边)的?(?:那个|这个)|文件|软件|程序|应用|窗口|页面|网页|链接")

_CHAT = re.compile(r"weixin|wechat|wxwork|wecom|企业微信|qq(?!browser|music|live)|tim\b|dingtalk|feishu|lark|telegram|discord|slack|teams", re.I)

_MULTI_STEP = re.compile(
    r"然后|并且|接着|随后|之后|以后再|再然后|同时|而且|顺便|完了|最后|首先|先.+再|[，,；;。].*\S"
    r"|\b(?:and|then|after|before|also|afterwards)\b", re.I)
_PREFIX = re.compile(r"^(?:请|麻烦|帮我|给我|你|请你|帮忙|please|pls|can you|could you|hey)\s*", re.I)
_SUFFIX = re.compile(r"(?:(?:一下|一点)?(?:吧|呗|啊|呀|了|谢谢)?|please|thanks)\s*[。.!！?？~]*$", re.I)

# “输入法怎么切换”“输入框里”“写入速度太慢了”“写上去的东西没了”：在说输入这件事，不是要打这几个字
_NOT_TYPING = (r"(?!(?<=上)[面边头](?:的|那|这|去|来|吧|呢|啊|呀|了|一[点些]|[，,。.！!？?\s]|$)|法(?![国律语院式官兰])|[框栏](?![架目])|输出|(?:密码|账号|文字|中文|英文|拼音|东西|内容)?的?时候|的(?:东西|内容|字|密码|文字)|[上进]?去(?:的|了|吧|啊|吗|没有?)*(?:东西|内容|字|$)|(?:速度|失败|权限|错误)(?:太|很|好|有点|怎么|不|了|$)|"
               r"(?:有点|太|好|真|很|这么|老是?|总是?|一直)?(?:慢|卡|累|费劲|不了|不进去|不上)(?:了|啊|呀|吗|死了)*[。.!！?？\s]*$|.{0,8}(?:有(?:什么|啥)?用吗|是(?:什么|啥)意思)[?？\s]*$)")

_BROWSERS = ("chrome", "msedge", "edge", "firefox", "safari", "brave", "opera", "vivaldi", "arc", "chromium",
             "360se", "qqbrowser", "sogouexplorer", "tabbit", "浏览器")
# 文件管理器（Arke 替代 Explorer）：不是浏览器，浏览器专属快捷键不在这里生效
_FILE_MANAGERS = ("arke", "explorer", "finder", "nautilus", "dolphin", "thunar")

_KEY_WORDS = {
    "回车": "enter", "enter": "enter", "return": "enter", "确认键": "enter", "空格": "space", "space": "space",
    "esc": "esc", "escape": "esc", "退出键": "esc", "tab": "tab", "退格": "backspace", "backspace": "backspace",
    "删除键": "delete", "delete": "delete", "home": "home", "end": "end",
    "上": "up", "下": "down", "左": "left", "右": "right", "上键": "up", "下键": "down", "左键": "left", "右键": "right",
}


@dataclass
class InstantMatch:
    label: str
    dsl: List[str]
    browser_only: bool = False
    elapsed_ms: float = 0.0
    where: str = ""          # 滚动：说了滚哪一块（见 Roll）
    side: str = ""
    more: List["InstantMatch"] = field(default_factory=list)      # “左边往下，右边往上”：后面还有的那几块


@dataclass
class _State:
    last_scroll: Optional[List[str]] = None
    last_scroll_at: float = -1e9
    last_type_at: float = -1e9
    last_part: bool = False      # 刚滚的是页面里单独的一块
    page_full: bool = False      # 网页是我按全屏的：退出时按同一个键


def _is_file_manager(process_name: str = "", window_title: str = "") -> bool:
    proc = (process_name or "").lower().removesuffix(".exe")
    return proc in _FILE_MANAGERS or (window_title or "").rstrip().endswith(" - Arke")


def _is_browser(process_name: str = "", window_title: str = "") -> bool:
    if _is_file_manager(process_name, window_title):
        return False  # 例如 Arke 里打开的文件夹叫 “Chrome 下载” 也不能当浏览器
    blob = f"{process_name} {window_title}".lower()
    return any(b in blob for b in _BROWSERS)


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


class InstantRouter:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.state = _State()

    def route(self, text: str, platform: Platform = None, process_name: str = "",
              window_title: str = "") -> Optional[InstantMatch]:
        t0 = time.perf_counter()
        plat = Platform.parse(platform) if platform else Platform.current()
        m = self._route(text, plat, process_name, window_title)
        if m is None or m.label == "open":      # “回到正文开头”不是要打开一个叫“正文开头”的软件
            m = self._rolls(text or "", plat) or m
        if m is not None:
            m.elapsed_ms = (time.perf_counter() - t0) * 1000
            if m.label.startswith("scroll"):
                self.state.last_part = m.label == "scroll-part" or m.where == HERE
                self.state.last_scroll, self.state.last_scroll_at = list(m.dsl), self.clock()
        return m

    def _rolls(self, text: str, plat: Platform) -> Optional[InstantMatch]:
        """平常话里的滚动：语序随便、带口头禅、一句里说两块。"""
        st, out = self.state, []
        fresh = self.clock() - st.last_scroll_at <= 4 * REPEAT_WINDOW_S and bool(st.last_scroll)
        for r in rolls(text, fresh):
            if not r.direction:
                return InstantMatch("scroll-repeat", list(st.last_scroll))
            part = r.where not in ("", PAGE, HERE) or bool(r.side)
            if r.amount == 50 and not part and r.where != PAGE and not (fresh and st.last_part):      # 整页到顶、到底
                keys = ("cmd+up", "cmd+down") if plat is Platform.MACOS else ("ctrl+home", "ctrl+end")
                out.append(InstantMatch("scroll-top" if r.direction == "up" else "scroll-bottom", ["press " + keys[r.direction == "down"]]))
                continue
            out.append(InstantMatch("scroll-part" if part else "scroll-" + r.direction, [f"scroll {r.direction} {r.amount}"], where=r.where or ("" if part or r.amount != 50 else HERE), side=r.side))
        if not out or len(out) > 1 and not all(m.label == "scroll-part" for m in out):
            return out[-1] if out else None
        out[0].more = out[1:]
        return out[0]

    def _recent_scroll(self) -> str:
        """刚才往哪边滚的，反过来；没滚过返回空串。"""
        st = self.state
        way = next((w for w in ("down", "up", "left", "right") if w in " ".join(st.last_scroll or ())), "") if self.clock() - st.last_scroll_at <= REPEAT_WINDOW_S else ""
        return {"down": "up", "up": "down", "left": "right", "right": "left"}.get(way, "")

    # ------------------------------------------------------------------
    def _route(self, text, plat, proc, title) -> Optional[InstantMatch]:
        if not text:
            return None
        raw = text.strip()
        if not raw or "\n" in raw:
            return None
        mod = plat.primary_modifier
        mac = plat is Platform.MACOS
        browser = _is_browser(proc, title)

        writing = bool(proc) and not browser and (bool(everyday.place(proc, False, False, title)) or bool(_EDITOR.search(proc)))
        # 全选再删，只有在输入框里才不毁东西。邮件、照片、云盘里说“全部删除”，删掉的是真东西：不认得的软件一律看着屏幕办
        box = not proc or browser and not _HOLDS.search(title or "") or bool(_CHAT.search(proc))
        raw = _XIA.sub(r"\1", raw)
        # 日常动作表（整句就是一个动作，先认它：“最后一个标签页”“改成斜体”不能被下面的规则当成别的）
        if len(raw) <= MAX_LEN:
            spot = everyday.place(proc, browser, _is_file_manager(proc, title), title)
            said = _PREFIX.sub("", raw)
            move = everyday.find(re.sub(r"[\s。.!！?？~～]+$", "", said).lower(), spot) or everyday.find(_SUFFIX.sub("", said).strip().lower(), spot)
            if move is not None and (keys := everyday.mac_dsl(move.label, proc or "") if mac else everyday.linux_dsl(move) if plat is Platform.LINUX else move.dsl):
                return InstantMatch(move.label, keys)

            typed = editing.match(raw, mac, text_here=not {"sheet", "ppt", "files"} & set(spot) and (writing or browser or box or bool(_TERMINAL.search(proc))), writing=writing)      # 删几个字、挪光标、标点、右键
            if typed is not None:
                return InstantMatch(*typed)

        # ---- 极速语音打字 / 替换输入框（允许较长文本，优先于 MAX_LEN 与 _MULTI_STEP 截断）
        tm = re.match(
            r"^(?:请|麻烦|帮我|给我|你|please|can you)?\s*"
            r"(?:替换成|替换为|改成|改为|replace\s+with)(?!功(?![夫能率课德]))\s*[:：]?\s*(.+)$",
            raw, re.I,
        )
        # “改成二级标题”“改成 1.5 倍”说的是格式：只有刚替他打过字，“改成……”才是换掉那几个字。文档里绝不全选清空
        just_typed = self.clock() - self.state.last_type_at <= RETYPE_WINDOW_S
        if tm and len(raw) <= MAX_TYPE_LEN and box and (just_typed or not re.search(r"改成|改为", raw)):
            val = tm.group(1).strip().strip("“”\"'「」")
            if val:
                return InstantMatch("replace-text", [f"press {mod}+a", "press backspace", f"type {_q(val)}"])

        tm = re.match(
            r"^(?:请|麻烦|帮我|给我|你|please|can you)?\s*"
            r"(?:输入|打字|打上|写上|写入|填入|帮我打(?!开|印|断|包|折|电话|车|算)|type|write)" + _NOT_TYPING + r"(?:一下(?!子))?\s*[:：]?\s*(.+)$",
            raw, re.I,
        )
        if tm and len(raw) <= MAX_TYPE_LEN:
            val = tm.group(1).strip().strip("“”\"'「」")
            if re.fullmatch(r"我的?(?:邮箱|邮箱地址|手机号?|手机号码|电话|电话号码|地址|名字|姓名|学校|公司)[。.]?", val):
                return None      # 要的是记着的那个，不是这几个字
            if val and (_CHAT.search(proc or "") or re.search(r"邮箱|邮件|mail|outlook", f"{proc} {title}", re.I)):      # “输入我到楼下了，先别发”：后半句是交代，不是要打的字
                body, hold, _ = draft.split(val)
                val = body.strip() if hold and body.strip() else val
            if val:
                self.state.last_type_at = self.clock()
                return InstantMatch("type-text", [f"type {_q(val)}"])

        if len(raw) > MAX_LEN:
            return None
        r = roll(raw)      # 放在分步的判断前面：“接着往下滑”里的“接着”不是下一步
        if r is not None:
            part = r.where not in ("", PAGE, HERE) or bool(r.side)
            if r.pages and not part and r.where != HERE:
                return InstantMatch("page-" + r.direction, [f"press page{r.direction}"] * r.pages)
            return InstantMatch("scroll-part" if part else "scroll-" + r.direction, [f"scroll {r.direction} {r.amount}"], where=r.where, side=r.side)
        s = _SUFFIX.sub("", _PREFIX.sub("", raw)).strip()
        q = seek.web(s) if seek.box(s, title) is None and not gist.points(raw) else ""      # “高铁能带猫吗，帮我查查”“查一下那个叫什么，二十四节气”：先理出要搜的是哪几个字
        if q:
            rest = s.replace(q, "")
            on = "百度一下" if "百度" in rest else "网上搜" if re.search("网上|上网", rest) else "搜一下"
            hit = everyday.web_search(on + q, sites.of_title(title) if browser else None, browser or "cangjievoice" in (proc or "").lower())
            if hit is not None:
                return InstantMatch("web-search", [f"open {_q(hit[0])}"])
        if not s or _MULTI_STEP.search(s):
            return None
        low = s.lower()

        # 上网搜：直接开搜索结果页，不去页面上找搜索框
        hit = None if q == "" else everyday.web_search(s, sites.of_title(title) if browser else None, browser or "cangjievoice" in (proc or "").lower())      # 正往我的输入框里打字：前面那个窗口是我自己，照样上网搜
        if hit is not None:
            return InstantMatch("web-search", [f"open {_q(hit[0])}"])
        if re.fullmatch(r"(?:最大化窗口|窗口最大化)", low):
            return InstantMatch("maximize-window", ["press win+up" if not mac else "press ctrl+cmd+f"])
        if re.fullmatch(r"(?:最小化窗口|窗口最小化)", low):
            return InstantMatch("minimize-window", ["press win+down" if not mac else "press cmd+m"])

        if re.fullmatch(r"(?:帮我|给我)?(?:我(?:要|想))?(?:显示|回到?|返回|看看?|切换?到|换到|切回到?)桌面(?:去|上去?|吧)?|(?:把)?(?:所有|全部)(?:的)?窗口(?:都|全部?)?(?:最小化|收起来)|(?:把)?窗口(?:都|全部?|全都)(?:给我)?(?:最小化|收起来|收了)|最小化(?:所有|全部)(?:的)?窗口|show desktop", low):
            return InstantMatch("show-desktop", ["press win+d" if not mac else "press f11"])

        # 整台电脑的音量（说明了是“电脑 / 系统”的；没说明的是调助手自己的声音）
        m = re.fullmatch(r"(?:把)?(?:电脑|系统|windows)(?:的)?(?:(?:声音|音量)(?:给我)?(?:调|开|弄)?(?:得)?(大|高|小|低)(?:一?点儿?|一些)?|(取消静音|静音))", low)
        if m and not mac:
            if m.group(2):
                return InstantMatch("system-mute", ["press volumemute"])
            return InstantMatch("system-volume", ["press " + ("volumeup" if m.group(1) in "大高" else "volumedown")] * 5)

        # 媒体快捷键仅在浏览器或已知播放器的前台窗口中生效。
        media = browser and (not title or bool(_VIDEO.search(title))) or bool(_PLAYER.search(proc or ""))
        if browser and not media and re.fullmatch(r"全屏", low):      # 不是视频的网页，按 f 是往里打字
            self.state.page_full = True
            return InstantMatch("page-full", ["press ctrl+cmd+f" if mac else "press f11"])
        if browser and not media and re.fullmatch(r"(?:退出|不要|取消)(?:一下)?全屏了?", low):
            was, self.state.page_full = self.state.page_full, False
            return InstantMatch("video-exit-fullscreen", ["press esc" if not was else "press ctrl+cmd+f" if mac else "press f11"])
        if media:
            for pattern, label, key in (
                (r"(?:把)?(?:这个|那个)?视频(?:全屏|放大)|全屏", "video-fullscreen", "f"),
                (r"(?:退出|不要|取消)(?:一下)?全屏了?", "video-exit-fullscreen", "esc"),
                (r"暂停(?:视频|播放)?|继续播放|播放视频", "video-play-pause", "space"),
                (r"静音|取消静音", "video-mute", "m"),
                (r"快进|往后跳", "video-forward", "right"),
                (r"快退|往前跳", "video-back", "left"),
                (r"下一个视频", "video-next", "shift+n"),
            ):
                if re.fullmatch(pattern, low):
                    return InstantMatch(label, ["press " + key])

        # ---- 表单导航与常用编辑快捷键
        # Tab 只在表单和表格里是“下一个”：Word 里会多打一个空档，播放器、相册里说的是下一首、下一张
        form = not proc or browser and not media or "sheet" in everyday.place(proc, browser, False, title) or re.search(r"输入框|表单项|字段|field|input|box", low) is not None
        if form and re.fullmatch(r"(?:下一项|下一个(?:输入框|表单项|字段)?|跳到下一(?:格|项|个)|next\s*(?:field|input|box))", low):
            return InstantMatch("next-field", ["press tab"])
        if form and re.fullmatch(r"(?:上一项|上一个(?:输入框|表单项|字段)?|跳到上一(?:格|项|个)|(?:previous|prev)\s*(?:field|input|box))", low):
            return InstantMatch("prev-field", ["press shift+tab"])
        # 网页上光说“清空”“全部删除”，可能是购物车、回收站：刚替他打过字，或者说了是输入框，才是这几个字
        if box and (not browser or just_typed or "输入框" in low) and re.fullmatch(r"(?:清空(?:输入框|内容|这里|全部)?|全选删除|全部删除|clear\s*(?:field|input|all|text)?)", low):
            return InstantMatch("clear-field", [f"press {mod}+a", "press backspace"])
        if re.fullmatch(r"(?:全选|全部选中|选中全部|select\s*all)", low):
            return InstantMatch("select-all", [f"press {mod}+a"])
        if re.fullmatch(r"(?:复制|copy)|(?:复制|拷贝)(?:选中|选好|所选)的?(?:文字|内容|东西|文件|这些|部分)?|(?:把)?(?:选中|所选)的?(?:文字|内容|东西|文件|这些|部分)?(?:给我)?(?:复制|拷贝)(?:下来)?", low) \
                or _is_file_manager(proc, title) and re.fullmatch(r"(?:复制|拷贝)(?:这|那)?(?:一?个|几个|些)?文件夹?|(?:把)?(?:这一?个|这几个|这些)文件夹?(?:给我)?(?:复制|拷贝)", low):
            return InstantMatch("copy", [f"press {mod}+c"])
        if re.fullmatch(r"(?:粘贴|paste)|(?:粘贴|贴)(?:到|在|进)(?:这里|这儿|这里面|当前位置|这个文件夹里?)(?:来)?|贴(?:上[去来]?|进[去来]|过来)|(?:在)?(?:这里|这儿)粘贴", low):
            return InstantMatch("paste", [f"press {mod}+v"])
        if re.fullmatch(r"(?:保存|存)(?:一下)?(?:这个|这份|当前)?(?:文档|文件|表格|幻灯片|ppt|修改)|保存|存(?:盘|个档)?|save", low):
            # 网页上的“保存”是页面里的按钮，聊天、听歌的地方没东西可存：按了键也不是存好了
            if proc and (browser and not re.search(r"文档|表格|幻灯片|语雀|石墨|docs|sheets", title or "", re.I) or _CHAT.search(proc) or _is_file_manager(proc, title)):
                return None
            return InstantMatch("save-new" if _UNNAMED.match(title or "") else "save", [f"press {mod}+s"])
        if re.fullmatch(r"(?:换[一个]?行|另起一行|new\s*line)", low):
            return InstantMatch("newline", ["press shift+enter"])

        # 重复上次滚动（15 秒内）
        if re.fullmatch(r"(?:再来一次|再来|继续滚?|再[翻滚拉划](?:一?点儿?|一?下|[翻滚拉划])?|再滚(?:一下|一点)?|接着滚|还要多?|多一点|多|again|more|keep (?:going|scrolling)|once more)", low):
            st = self.state
            if st.last_scroll and self.clock() - st.last_scroll_at <= REPEAT_WINDOW_S:
                return InstantMatch("scroll-repeat", list(st.last_scroll))
            return None

        # 滚动
        m = re.fullmatch(r"scroll\s*(down|up|left|right)(?:\s*(a bit|a little|a lot|more))?", low)
        if m:
            return InstantMatch("scroll-" + m[1], [f"scroll {m[1]} {15 if m[2] in ('a lot', 'more') else 5}"])
        if re.fullmatch(r"(?:翻|滚|滑|拉|划|刷)过(?:头)?了?|往回(?:再)?(?:翻|滚|滑|拉|划|走)?(?:一?点儿?|一些|一下)?|(?:滚|滑|翻|拉|划)回(?:去|来)?一?点儿?", low):
            back = self._recent_scroll()      # 滚过头了：往反方向退一点
            return InstantMatch("scroll-" + back, [f"scroll {back} 3"], where=HERE) if back else None
        if re.fullmatch(r"(?:直接)?(?:滚|回|跳|翻|拉|滑|划|去|到)?(?:动)?(?:到|去)?(?:页面|网页)?(?:的)?(?:最)?(?:顶部|(?<=[到去])顶|顶端|顶上|开头|最上面|最上边|(?<=[到去])上面)(?:去)?|(?:scroll to |go to )?(?:the )?top", low):
            return InstantMatch("scroll-top", [f"press {'cmd+up' if mac else 'ctrl+home'}"])
        if re.fullmatch(r"(?:直接)?(?:滚|回|跳|翻|拉|滑|划|去|到)?(?:动)?(?:到|去)?(?:页面|网页)?(?:的)?(?:最)?(?:底部|(?<=[到去])底|底端|(?<=[到去最])底下|结尾|最下面|最下边|(?<=[到去])下面)(?:去)?|(?:scroll to |go to )?(?:the )?bottom", low):
            return InstantMatch("scroll-bottom", [f"press {'cmd+down' if mac else 'ctrl+end'}"])

        # 翻页
        if re.fullmatch(r"(?:下一页|往下翻一?页|向下翻一?页|翻页|下翻一?页|page\s*down|next page)", low):
            return InstantMatch("page-down", ["press pagedown"])
        if re.fullmatch(r"(?:上一页|往上翻一?页|向上翻一?页|上翻一?页|page\s*up|previous page|prev page)", low):
            return InstantMatch("page-up", ["press pageup"])

        # 缩放
        if re.fullmatch(r"(?:再)?(?:放大(?:一点)?(?:页面|网页)?|(?:把)?(?:页面|网页)(?:再)?(?:放大|调大)(?:一?点)?|(?:网页|页面)?字(?:再)?大(?:一?点)?|zoom\s*in)", low):
            return InstantMatch("zoom-in", [f"press {mod}+="])
        if re.fullmatch(r"(?:再)?(?:缩小(?:一点)?(?:页面|网页)?|(?:把)?(?:页面|网页)(?:再)?(?:缩小|调小)(?:一?点)?|(?:网页|页面)?字(?:再)?小(?:一?点)?|zoom\s*out)", low):
            return InstantMatch("zoom-out", [f"press {mod}+-"])
        if re.fullmatch(r"(?:恢复缩放|还原缩放|恢复原始大小|实际大小|reset zoom|actual size)", low):
            return InstantMatch("zoom-reset", [f"press {mod}+0"])

        # 全局撤销 / 重做
        if re.fullmatch(r"(?:撤销|撤回上一步|撤销上一步|undo)|(?:再)?(?:撤销?|撤回)(?:一[步次下]|上一步)|再撤销?|(?:往回)?撤一?步" + (r"|(?:退|撤)?回(?:退|到)?上一步" if writing else ""), low):
            return InstantMatch("undo", [f"press {mod}+z"])
        if re.fullmatch(r"(?:重做|恢复上一步|redo)", low):
            return InstantMatch("redo", ["press cmd+shift+z" if mac else "press ctrl+y"])

        # 浏览器守卫快捷键
        bm = self._browser(low, s, mac, mod)
        if bm is not None:
            return bm if browser else None

        # 原地点击
        if re.fullmatch(r"(?:点击?|点一下|单击|按一下|click(?: here| it)?)", low):
            return InstantMatch("click-here", ["click"])
        if re.fullmatch(r"(?:双击|double[ -]?click(?: here| it)?)", low):
            return InstantMatch("double-here", ["double"])

        # 按组合键 / 单键
        m = re.fullmatch(r"(?:按下?|敲|press|hit)\s*(.+?)(?:键)?", s, re.I)
        if m:
            spec = m.group(1).strip()
            key = _KEY_WORDS.get(spec.lower())
            if key:
                return InstantMatch("press", [f"press {key}"])
            if re.fullmatch(r"(?:(?:ctrl|control|shift|alt|option|cmd|command|win|super)\s*\+\s*)+[a-z0-9=\-]+|f\d{1,2}|[a-z0-9]",
                            spec, re.I):
                return InstantMatch("press", ["press " + re.sub(r"\s+", "", spec).lower()])
            return None

        # 打开或切换应用 / 网址 / 文件夹（先剥离口语客套前缀，如“帮我在浏览器打开小红书”）
        s_open = re.sub(
            r"^(?:(?:请|麻烦|可以|能不能)?(?:帮我|给我|替我)?(?:在浏览器(?:里|中)?|在电脑(?:上|里)?|用浏览器)?\s*)+",
            "", s, flags=re.I,
        ).strip() or s
        if (go := re.fullmatch(r"(?:去|上|逛|刷)(?:一下|一?逛|逛)?(.{2,10}?)(?:逛逛|看看|玩玩|转转)?", s_open)) and sites.find(go[1]) is not None:
            s_open = "打开" + go[1]      # “上淘宝”“去B站看看”：真是认识的网站才算
        if (go := re.fullmatch(r"(?:访问|浏览|进入?|去|上|看看?)(?:一下)?\s*(\S+)", s_open)) and apps.is_domain(go[1]):
            s_open = "打开" + go[1]      # “访问 xiranya.cn”
        s_open = re.sub(r"^再(?=打开|开|启动|切)|(?<=打开)一次(?=.{2})|(?<=^打开)那个(?=.{2})|(?<=^开一下)那个(?=.{2})", "", s_open)
        if re.match(r"^.{0,8}?(?:在|用)浏览器", s) and (web := re.match(r"(?:打开|进入|上|开)\s*(.+)$", s_open)) and sites.find(web.group(1)):
            s_open = f"打开{web.group(1).strip()}网页版"     # 点名要在浏览器里开：别去开软件
        # “把微信打开”“微信打开一下”“我要用Word”“我想看B站”：确实是个软件 / 网站的名字才算
        m = re.fullmatch(r"(?:把)?\s*(.{1,14}?)\s*(?:给我)?(?:打开|启动|开)(?:一下|起来)?|(?:我(?:想|要)|想)(?:用|看|上|刷|逛|打开)(?:一下)?\s*(.{1,14})|开(?:一下|个)?\s*(.{1,14}?)(?:看看)?|(?:我(?:现在)?(?:想|要)(?:上|用))(.{1,14}?)(?:看看|了)|(.{1,14}?)打开看看", s_open)
        name = next((g for g in m.groups() if g), "").strip() if m else ""
        if name and (sites.find(name) is not None or apps.norm_key(name) in apps.APP_ALIAS_TABLE):
            s_open = "打开" + name
        s_open = re.sub(r"^(打开)窗口(?:那个|这个)?\s*", r"\1", s_open)
        s_open = re.sub(r"^把我(?:之前)?打开的(?:那个|这个)?\s*(.+?)\s*(?:调出来|切出来)$", r"切到\1", s_open)
        m = re.fullmatch(
            r"(?:(?:打开|启动|运行|开启|切到|切换到|切回到?(?!来|去(?!哪)))(?:[一以]下|下(?!载|[一个面方])(?=.))?|回到(?!上一|下一|顶|底|刚|原来|开头|最)|open|launch|start|switch\s+to|focus\s+)\s*(.+)"
            r"|把\s*(.+?)\s*(?:(?:放|提|调)到(?:最)?前面|置前)"
            r"|显示\s*(.+?)\s*窗口"
            r"|bring\s+(.+?)\s+to\s+(?:the\s+)?front",
            s_open, re.I,
        )
        if m:
            target = next(group for group in m.groups() if group is not None).strip().strip("“”\"'「」")
            target = re.sub(r"(?<=[^这那])(?:这边|那边|这儿|那儿|这里|那里)(?:啊|呀|吧)?$", "", target)  # “打开谷歌这边”
            if everyday.IN_APP.fullmatch(target) and not explorer.names_place(target) or (writing or _CHAT.match(proc or "")) and not self._openable(target):
                return None        # 眼前这个软件里的东西：看着屏幕点。微信里说“点开李老师”，李老师不是软件
            if re.fullmatch(r"(?:它|这个?|那个?)(?:网站|网页|软件|程序|东西|文件夹?|链接|页面)?", target) or re.search(r".(?:是不是|要不要|会不会|能不能|难不难|(?:需?要|得)?多久|为什么|怎么|(?:太|好|很|这么)[慢卡])", target):
                return None        # “打开它”得看着屏幕；“打开微信要多久”是在问
            if re.match(r"回到", s_open) and not self._openable(target):
                return None        # “回到正文开头”“回到刚看的地方”：没有这个软件，就不是要打开它
            if re.fullmatch(_NTH, target):
                return None        # “打开下一个”“切到上面那个”：说的是眼前的第几个，没有软件叫这个
            if (only := re.sub(r"(?<=.{2})(?:来)?(?:看看|看一下|瞧瞧|瞅瞅)$", "", target)) != target and self._openable(only):
                target = only      # “打开回收站看看”：看看是顺嘴说的
            two = [x.strip() for x in re.split(r"和|跟|还有|、|(?:然后|再|，)+(?:打开|开)", target)]
            if len(two) > 1 and not self._openable(target) and all(x and self._openable(x) for x in two):
                return InstantMatch("open", [f"open {_q(x)}" for x in two])
            if re.match(r"(?:搜索|搜一?下)(?![栏框])\S", target):      # “打开搜索xiranya”：是要搜，没有软件叫这个
                hit = everyday.web_search(target, sites.of_title(title) if browser else None, True)
                return InstantMatch("web-search", [f"open {_q(hit[0])}"]) if hit is not None else None
            if not target or len(target) > 60 or re.search(r"[，,；;。]{1,}|[|&<>`$]", target):
                return None
            if re.search(r".{2,}(?:看看|看一下|算一?下|算算|搜一?下|搜索(?!栏|框)|查一?下|找一?下|写上|写一|写(?=[今明昨我他她你])|输入(?!法)|帮我|告诉我|播放(?!器)|放一?首)", target):
                return None   # “打开计算器算一下……”：后面还有事，整句不是一个软件名
            if re.fullmatch(r"(?:https?://)?(?:[a-z0-9_-]+\.)+[a-z]{2,}(?:/\S*)?", target, re.I) and not target.startswith("http"):
                target = "https://" + target
            return InstantMatch("open", [f"open {_q(target)}"])
        return None

    @staticmethod
    def _openable(target: str) -> bool:
        """电脑上真有这个软件 / 文件夹，或者是认识的网站。"""
        try:
            return apps.default_index().resolve(target, wait=False).known
        except Exception:
            return True

    def _browser(self, low: str, s: str, mac: bool, mod: str) -> Optional[InstantMatch]:
        if re.fullmatch(r"(?:后退|返回)(?:一[页步下])?|(?:返回到?|退?回到?|退到)上一?[个]?(?:页|页面|网页)|上一个(?:页面|网页)|go back|back", low):
            return InstantMatch("back", ["press cmd+[" if mac else "press alt+left"], browser_only=True)
        if re.fullmatch(r"前进(?:一[页步下])?|下一个(?:页面|网页)|go forward|forward", low):
            return InstantMatch("forward", ["press cmd+]" if mac else "press alt+right"], browser_only=True)
        if re.fullmatch(r"(?:刷新|重新加载)(?:一下)?(?:当前|这个|这一?)?(?:网页|页面|页)?|(?:这个|当前)?(?:网页|页面)刷新一?下?|reload|refresh", low):
            return InstantMatch("reload", ["press cmd+r" if mac else "press f5"], browser_only=True)
        if re.fullmatch(r"(?:新建|新开|打开|再开|再打开|开)(?:一?个)?(?:新的?)?(?:空白)?标签页?|new tab|open (?:a )?new tab", low):
            return InstantMatch("new-tab", [f"press {mod}+t"], browser_only=True)
        if re.fullmatch(r"(?:下一个|切到下一个|切换到下一个|右边的?)标签页?|next tab", low):
            return InstantMatch("next-tab", ["press ctrl+tab"], browser_only=True)
        if re.fullmatch(r"(?:上一个|切到上一个|切换到上一个|左边的?)标签页?|previous tab|prev tab", low):
            return InstantMatch("prev-tab", ["press ctrl+shift+tab"], browser_only=True)
        if re.fullmatch(r"(?:关闭|关掉|关了)(?:当前的?|这个|这一?)?(?:标签页?|网页|页面|页)"
                        r"|(?:把)?(?:当前|这个|这一?)(?:标签页?|网页|页面|页)(?:给我)?(?:关闭|关掉|关了|关上|关)|close (?:this |the )?tab"
                        r"|(?:删掉|删除|删了|叉掉|去掉)(?:当前|这个|这一?)?标签页?|(?:把)?(?:当前|这个|这一?)标签页?(?:给我)?(?:删掉|删除|删了|删|叉掉|叉|去掉)", low):
            return InstantMatch("close-tab", [f"press {mod}+w"], browser_only=True)
        m = re.fullmatch(r"(?:查找|搜索页面|页面内查找|在页面(?:里|中)查找|find(?: in page)?)(?:\s+(.{1,30}))?", s, re.I)
        if m:
            lines = [f"press {mod}+f"]
            if m.group(1):
                lines.append(f"type {_q(m.group(1).strip())}")
            return InstantMatch("find", lines, browser_only=True)
        return None
