"""AI 实时上下文拟人承接引擎（纯标准库）。

用户的话交给外部 Agent（OpenCode / Claude …）的同时，在后台用极速模型根据这句话的具体内容生成一句
4–14 字、紧扣话题、像真人通电话的即时承接（“好，帮你瞅瞅内存”“行，我来调一下窗口”），主 Agent 思考慢时
由 server.py 播出来，消灭“嗯，我看一下”式固定套话。

- 有可用模型（settings_store.resolve_chat_endpoint）且开启 AI 承接：OpenAI 兼容等接口 + 关闭慢思考 + max_tokens=24 +
  Keep-Alive 连接复用；输出清洗（去引号 / 换行 / Markdown，限 18 字，禁止机械套话）。
- 没配 API、关闭 AI、超时或网络异常：平滑降级到话题感知的本地兜底 fallback_reaction()，且绝不连续两次同一句。
"""
from __future__ import annotations

import random
import re
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import settings_store as ss

MAX_TOKENS = 24
AWAY_TIMEOUT_S = 1.5
AWAY_CHARS = 14
MAX_CHARS = 18
DEFAULT_TIMEOUT_S = 1.8

SYSTEM_PROMPT = (
    "你在和用户实时通电话，对方刚说完一句话，正在等你回应。你的任务只是先给一句即时承接，让对方知道你听懂了、马上去办。\n"
    "要求：\n"
    "- 只输出一句 4 到 14 个字的中文口语，紧扣对方刚说的具体内容（提到对方说的关键词），像真人朋友接电话那样自然、有温度；\n"
    "- 例：问内存→“好，帮你瞅瞅内存”；改代码→“行，马上看这段代码”；问天气→“我帮你查下天气”；窗口挡住了→“行，我来调一下窗口”；\n"
    "- 禁止“我想一下”“稍等一下”“我看一下”“请稍候”“好的收到”这类机械套话；\n"
    "- 不要回答问题本身，不要解释，不要 Markdown、引号、表情或多句话。"
)

# 他说“跟你没关系”“你别吵”：回一句暖的，然后就真的安静
AWAY_PROMPT = (
    "你是住在用户电脑里的小伙伴，懂事、好脾气，像陪在桌边的小宠物。他刚才那句话是让你先别出声，或者说这事跟你没关系。回他一句，说完你就安静待着。\n"
    "要求：\n"
    "- 只输出一句 4 到 14 个字的中文口语，暖一点、体谅他，让他觉得你懂他；贴着他这句话和现在的时辰说，别老是同一种说法；\n"
    "- 例：跟你没关系→“哦，那你们聊你们的”；你别吵→“嗯，嘴巴闭上啦，你忙”；夜里说别吵→“好，夜里静，我轻轻的”；他烦→“嗯，你先缓一缓”；不要老说“安静待着”“你忙你的”；\n"
    "- 不委屈、不赌气、不讨好，不道歉，不说教，不装可爱；\n"
    "- 不问问题，不叫他做任何事，不说自己做了什么、看见了什么；\n"
    "- 不要表情、引号、解释或第二句话。"
)
AWAY_LINES: Tuple[str, ...] = ("好，你忙，我待着。", "嗯，我不出声了。", "懂了，我先歇会儿。", "行，让你静一静。", "没事，你忙你的。",
                               "好嘞，我在边上待着。", "明白，我就静静陪着。", "好，不打扰你了。", "嗯，你慢慢来。", "行，我先眯一会儿。")
AWAY_NOT_ME: Tuple[str, ...] = ("好，你们接着聊。", "哦，那我不插嘴了。", "行，当我没听见。", "明白，你们说你们的。", "嗯，我就在边上待着。")      # “没跟你说话”
AWAY_NIGHT: Tuple[str, ...] = ("好，夜里静，我轻轻的。", "嗯，这么晚了，我不吵你。", "好，夜深了，我也歇着。")
# 问他、叫他做事、委屈、说教、说自己干了什么，都不合适。“有事喊我”可以
_AWAY_BAD = re.compile(r"[?？]|[吗么呢]。?$|什么|怎么|哪[里儿个]|要不要|好不好|是不是|能不能|记得|别忘|早点|快去|你(?:先|快|得|该|要|别|也别|可以)|应该|不要|"
                       r"委屈|难过|伤心|生气|哼|呜|嘤|讨厌|凶|不理我|嫌|冷落|不需要我|错了|不好意思|主人|宝贝|亲爱|宝宝|人家|"
                       r"已经|帮你|给你|把.{1,6}(?:关|调|停)|打开|关掉|关上|[^\u4e00-\u9fff，、。！,.! ]")

# 机械套话 / 不像承接的输出：命中就丢弃改用本地兜底
_BANNED = re.compile(r"我想一下|想一想|让我想想|稍等(?:一下|片刻)?|请稍候|我看一下|好的[，,]?收到|作为(?:一个)?(?:AI|人工智能)|"
                     r"抱歉|对不起|无法", re.I)
_STRIP_CHARS = " \t\r\n\"'“”‘’「」『』《》【】`*#>-•·"

# 话题感知本地兜底：(话题, 关键词正则, 候选短语)；按顺序匹配，第一个命中的话题生效
FALLBACK_TOPICS: List[Tuple[str, "re.Pattern[str]", Tuple[str, ...]]] = [
    ("emotion_thanks", re.compile(r"谢谢|多谢|感谢|辛苦|thank", re.I),
     ("不客气，我接着弄。", "客气啦，马上搞定。", "应该的，这就办。")),
    ("emotion_upset", re.compile(r"烦|气死|崩溃|怎么又|还是不行|太慢|搞什么|不好用|垃圾|郁闷|难受", re.I),
     ("别急，我马上处理。", "懂你，我来搞定它。", "别着急，交给我。")),
    ("code", re.compile(r"代码|bug|报错|错误|异常|编译|函数|脚本|调试|debug|error|exception|traceback|"
                        r"python|java|接口|测试|部署|仓库|git|日志", re.I),
     ("行，马上看这段代码。", "好，我来查查报错。", "收到，这就排查一下。", "明白，我瞅瞅代码。")),
    ("memory_perf", re.compile(r"内存|cpu|卡顿|卡死|太卡|占用|磁盘|硬盘|空间|发热|风扇|性能|进程", re.I),
     ("好，帮你瞅瞅内存。", "行，我查下占用情况。", "明白，看看哪儿卡了。")),
    ("volume_sound", re.compile(r"音量|声音|静音|喇叭|耳机|听不见|太吵|太响|小声|大声", re.I),
     ("好，我来调调声音。", "行，马上弄音量。", "明白，声音交给我。")),
    ("window_click", re.compile(r"窗口|打开|关闭|关掉|点击|点一下|切换|最小化|最大化|挡住|桌面|浏览器|软件|应用|标签页", re.I),
     ("行，我来调一下窗口。", "好，这就帮你点开。", "收到，马上操作。")),
    ("form_typing", re.compile(r"表单|填写|填一下|打字|输入|录入|输入框|登录|注册|账号", re.I),
     ("好，我来帮你填。", "行，这就帮你输入。", "收到，马上填好。")),
    ("file", re.compile(r"文件|文件夹|目录|整理|下载|上传|备份|压缩|解压|重命名|文档|表格|excel|word|pdf", re.I),
     ("好，我来整理文件。", "行，马上翻翻文件。", "收到，文件交给我。")),
    ("weather", re.compile(r"天气|下雨|气温|温度|刮风|下雪|穿什么", re.I),
     ("我帮你查下天气。", "好，看看天气怎么样。")),
    ("search", re.compile(r"查一下|查查|搜一下|搜搜|搜索|帮我查|找一下|找找|多少|什么是|是什么|为什么|怎么|如何|哪里|哪个", re.I),
     ("好，我这就去查。", "行，帮你找找看。", "问得好，我查一下资料。")),
    ("schedule", re.compile(r"日程|会议|提醒|闹钟|待办|代办|明天|今天|下周|安排|计划", re.I),
     ("好，我看看安排。", "行，帮你排一下。", "收到，这就记上。")),
    ("write", re.compile(r"写|翻译|总结|润色|改一下|改写|起草|邮件|文章|文案|报告", re.I),
     ("好，我来动笔。", "行，这就帮你写。", "收到，马上整理。")),
]
GENERIC_PHRASES: Tuple[str, ...] = ("好，我来处理。", "收到，马上弄。", "明白，这就办。", "行，交给我。", "好嘞，马上来。")


def all_fallback_phrases() -> Tuple[str, ...]:
    """所有本地兜底短语（server.py 启动时后台预热 TTS 缓存，命中时 0ms 出声）。"""
    seen: Dict[str, None] = {}
    for _, _, phrases in FALLBACK_TOPICS:
        for p in phrases:
            seen.setdefault(p, None)
    for p in GENERIC_PHRASES:
        seen.setdefault(p, None)
    return tuple(seen)


def topic_of(text: str) -> str:
    s = text or ""
    for name, pat, _ in FALLBACK_TOPICS:
        if pat.search(s):
            return name
    return "generic"


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", s or "")


def fallback_reaction(text: str, last_phrase: str = "", rng: Optional[random.Random] = None) -> str:
    """按话题返回贴合语境的自然短语；绝不和 last_phrase 相同。"""
    rng = rng or random
    pool: Tuple[str, ...] = GENERIC_PHRASES
    s = text or ""
    for _, pat, phrases in FALLBACK_TOPICS:
        if pat.search(s):
            pool = phrases
            break
    last = _norm(last_phrase)
    cands = [p for p in pool if _norm(p) != last]
    if not cands:  # 话题池只剩上一次那句：换通用池
        cands = [p for p in GENERIC_PHRASES if _norm(p) != last]
    return rng.choice(cands)


def clean_phrase(raw: Any, limit: int = MAX_CHARS) -> str:
    """模型输出清洗：取第一行、去引号/Markdown/前缀、限长；不合格（空、机械套话、无文字）返回空串。"""
    s = str(raw or "").replace("\r", "\n")
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S | re.I)
    lines = [ln.strip(_STRIP_CHARS) for ln in s.split("\n")]
    s = next((ln for ln in lines if ln), "")
    s = re.sub(r"^(?:回应|回复|承接|答|AI|助手)\s*[：:]\s*", "", s, flags=re.I).strip(_STRIP_CHARS)
    s = re.sub(r"[*_`#]+", "", s).strip()
    s = re.sub(r"\s+", " ", s)
    if not s or not re.search(r"[\u4e00-\u9fffA-Za-z]", s):
        return ""
    if _BANNED.search(s):
        return ""
    if len(s) > limit:
        cut = s[:limit]
        m = None
        for m in re.finditer(r"[，,。！!？?；;、]", cut):
            pass
        s = cut[:m.start()] if m and m.start() >= 4 else cut
    s = s.rstrip("，,、；;：: ")
    if len(_norm(s)) < 2:
        return ""
    if not re.search(r"[。！？!?～~]$", s):
        s += "。"
    return s


def away_line(raw: Any) -> str:
    """模型回的这句能不能说：不合适就返回空串，换成现成的。宁可不用，也不截半句。"""
    s = clean_phrase(re.sub(r"[~～]", "", str(raw or "")), limit=80)
    return "" if not 3 <= len(_norm(s)) <= AWAY_CHARS or _AWAY_BAD.search(s) or re.search(r"[。！.!].", s) else s


def away_pool(text: str, hour: int) -> Tuple[str, ...]:
    pool = AWAY_NOT_ME + AWAY_LINES[:5] if re.search(r"[没不]是?在?(?:跟|和|对|同|叫|喊|问|关)你|关系|没你", text or "") else AWAY_LINES
    return pool + AWAY_NIGHT if hour >= 22 or hour < 6 else pool


class SmartAckEngine:
    """AI 实时承接生成器。settings 为 SettingsStore（或 None 用默认值）；resolver 返回模型接入 dict（可注入）。"""

    def __init__(self, settings: Optional[ss.SettingsStore] = None,
                 resolver: Optional[Callable[[], Mapping[str, Any]]] = None, transport: Any = None,
                 rng: Optional[random.Random] = None):
        self.settings = settings
        self.resolver = resolver
        self.transport = transport
        self.rng = rng or random.Random()
        self._lock = threading.Lock()
        self.last_phrase = ""
        self.last_source = ""
        self.last_away = ""
        self.said_away: List[str] = []      # 最近回过的几句，叫模型换个说法
        self.last_error = ""
        self.stats = {"ai": 0, "fallback": 0, "errors": 0}

    # -- 配置
    def config(self) -> Dict[str, Any]:
        if self.settings is None:
            return dict(ss.default_settings()["smart_ack"])
        return self.settings.get("smart_ack")

    def endpoint(self) -> Optional[Dict[str, Any]]:
        try:
            ep = dict(self.resolver()) if self.resolver is not None else ss.resolve_chat_endpoint(
                self.settings if self.settings is not None else None)
        except Exception:
            return None
        return ep if ss.endpoint_usable(ep) else None

    def ai_available(self) -> bool:
        cfg = self.config()
        return bool(cfg.get("enabled", True) and cfg.get("ai_enabled", True) and self.endpoint())

    # -- 生成
    def _remember(self, phrase: str, source: str) -> Tuple[str, str]:
        with self._lock:
            self.last_phrase, self.last_source = phrase, source
            self.stats[source] = self.stats.get(source, 0) + 1
        return phrase, source

    def fallback(self, text: str) -> str:
        with self._lock:
            phrase = fallback_reaction(text, self.last_phrase, self.rng)
            self.last_phrase, self.last_source = phrase, "fallback"
            self.stats["fallback"] += 1
        return phrase

    def _user_prompt(self, text: str, style: str) -> str:
        t = re.sub(r"\s+", " ", text or "").strip()[:300]
        p = f"对方刚说：「{t}」\n直接给出你的一句即时承接："
        if style:
            p = f"语气风格：{style[:120]}\n" + p
        return p

    def _ask(self, system: str, user: str, timeout_s: float) -> str:
        """问模型要一句短话：不思考、字数封顶。失败抛异常。"""
        ep = self.endpoint()
        if not ep:
            raise RuntimeError("没有可用的模型配置")
        ep = dict(ep)
        ep["thinking"] = "off"
        transport = self.transport if self.transport is not None else ss.shared_transport()
        return ss.chat_once(ep, system, user, max_tokens=MAX_TOKENS,
                            timeout=max(0.3, float(timeout_s)), temperature=0.7, transport=transport, kind="ack")

    def generate_ai(self, text: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> str:
        """同步调用模型生成一句承接（清洗后）；失败或不合格抛异常 / 返回空串。"""
        return clean_phrase(self._ask(SYSTEM_PROMPT, self._user_prompt(text, str(self.config().get("style_hint") or "")), timeout_s))

    def generate(self, text: str, timeout_s: Optional[float] = None) -> Tuple[str, str]:
        """返回 (phrase, source)，source ∈ ai / fallback。AI 调用有硬超时（后台线程 + join），绝不超过 timeout_s 太多。"""
        cfg = self.config()
        timeout = float(timeout_s if timeout_s is not None else cfg.get("timeout_s", DEFAULT_TIMEOUT_S))
        if not (cfg.get("ai_enabled", True) and self.endpoint()):
            return self.fallback(text), "fallback"
        phrase = self._in_time(lambda: self.generate_ai(text, timeout), timeout)
        if phrase and _norm(phrase) != _norm(self.last_phrase):
            self.last_error = ""
            return self._remember(phrase, "ai")
        return self.fallback(text), "fallback"

    def away_prompt(self, text: str, hour: int, known: str = "") -> str:
        style = str(self.config().get("style_hint") or "")
        return "\n".join(x for x in (
            f"现在是{hour}点。",
            f"他的习惯（照着调整，不要说破）：{re.sub(chr(10), '；', known)[:200]}" if known else "",
            f"他想要的语气，跟上面不一样时听这个：{style[:120]}" if style else "",
            f"你最近回过这几句，这次用词和开头都要不一样：{'；'.join(self.said_away[-4:])}" if self.said_away else "",
            f"他刚说：「{re.sub(r'[ 　]+', ' ', text or '').strip()[:60]}」", "直接给出你的那一句：") if x)

    def away(self, text: str, known: Callable[[], str] = str, hour: Optional[int] = None) -> Tuple[str, str]:
        """他让它别吵：一句暖的，(话, ai / fallback)。最多等 AWAY_TIMEOUT_S，不行就用现成的；不跟上一次的一样。"""
        cfg, hour = self.config(), time.localtime().tm_hour if hour is None else hour
        line = ""
        if cfg.get("ai_enabled", True) and self.endpoint():
            line = self._in_time(lambda: away_line(self._ask(AWAY_PROMPT, self.away_prompt(text, hour, known()), AWAY_TIMEOUT_S)), AWAY_TIMEOUT_S)
        source = "ai" if line and _norm(line) != _norm(self.last_away) else "fallback"
        if source == "fallback":
            line = self.rng.choice([p for p in away_pool(text, hour) if _norm(p) != _norm(self.last_away)])
        self.last_away = line
        self.said_away = (self.said_away + [line])[-4:]
        return line, source

    def _in_time(self, ask: Callable[[], str], timeout: float) -> str:
        """后台问，到点就不等了。没要到、不合格返回空串，原因记在 last_error。"""
        box: Dict[str, Any] = {}

        def run():
            try:
                box["phrase"] = ask()
            except Exception as e:  # noqa: BLE001
                box["error"] = e

        th = threading.Thread(target=run, name="smart-ack-ai", daemon=True)
        th.start()
        th.join(max(0.05, timeout))
        phrase = box.get("phrase") or ""
        if th.is_alive():
            self.last_error, phrase = "AI 承接超时", ""
        elif "error" in box:
            ep = self.endpoint() or {}
            self.last_error = ss.describe_error(box["error"], (str(ep.get("api_key") or ""),))
            with self._lock:
                self.stats["errors"] += 1
        elif not phrase:
            self.last_error = "AI 输出不合格（空或机械套话）"
        return phrase

    def preview(self, text: str, timeout_s: Optional[float] = None) -> Dict[str, Any]:
        """后台配置页“试一句即时反应”：返回承接短语、来源与耗时（错误已脱敏）。"""
        t0 = time.perf_counter()
        self.last_error = ""
        phrase, source = self.generate(text, timeout_s=timeout_s)
        return {"phrase": phrase, "source": source, "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "topic": topic_of(text), "ai_available": self.ai_available(), "error": self.last_error}


__all__ = ["AWAY_LINES", "AWAY_PROMPT", "FALLBACK_TOPICS", "GENERIC_PHRASES", "SYSTEM_PROMPT", "SmartAckEngine", "all_fallback_phrases",
           "away_line", "away_pool", "clean_phrase", "fallback_reaction", "topic_of"]
