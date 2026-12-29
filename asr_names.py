"""中英混说的识别辅助（纯标准库）：常用英文名字名单、听歪的名字纠正、中文数字转阿拉伯数字、从 bpe.model 导出词表。

识别模型对普通话很准，难的是夹在中文里的产品名（GitHub、LeetCode……）。两道办法：
1. 识别时把 COMMON_NAMES 当热词，让模型在拿不准时偏向这些名字；
2. 识别后把“不是英文单词、又和某个名字只差一点”的词改回来（Litcode → LeetCode）。真实存在的英文单词一律不动。
"""
from __future__ import annotations

import difflib
import os
import re
import struct
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

import where

COMMON_NAMES = tuple(x.strip() for x in """
GitHub, Kaggle, LeetCode, ModelScope, YouTube, ChatGPT, Claude, Claude Code, Codex, VS Code, Visual Studio Code, Docker,
Hugging Face, Notion, Cursor, Bilibili, Gemini, Google, Chrome, WorkBuddy, Python, Twitter, Spotify, Excel, Word, PDF, Submit,
Download, Sign in, Tabbit, DeepSeek, OpenAI, OpenCode, Antigravity, Gmail, Outlook, Figma, Slack, Discord, Telegram, WhatsApp,
Zoom, Steam, Photoshop, Premiere, PowerPoint, OneDrive, Facebook, Instagram, TikTok, Reddit, Netflix, Amazon, Microsoft, Windows,
Linux, JavaScript, TypeScript, Markdown, README, API, token, MCP, Qwen, Ollama, Whisper, Perplexity, Copilot, Obsidian, Anaconda,
Jupyter, PyCharm, Kubernetes, Vercel, Stack Overflow, CangjieVoice,
GitLab, Gitee, Bitbucket, npm, Node.js, React, Vue, Angular, Svelte, Next.js, Tailwind, Vite, Webpack, Django, Flask, FastAPI,
PyTorch, TensorFlow, NumPy, Pandas, MySQL, PostgreSQL, SQLite, MongoDB, Redis, Nginx, Kafka, Grafana, Jenkins, Terraform, Ubuntu,
Debian, macOS, iPhone, iPad, MacBook, Android, Bluetooth, Wi-Fi, Edge, Firefox, Safari, Opera, Arxiv, Overleaf, LaTeX, Zotero,
Mendeley, Endnote, Grammarly, DeepL, Coursera, Udemy, Wikipedia, Quora, Medium, Substack, LinkedIn, Pinterest, Twitch, Patreon,
Trello, Jira, Asana, Airtable, Confluence, Dropbox, Evernote, Canva, Blender, Audacity, Unity, Unreal, AutoCAD, SolidWorks, MATLAB,
Midjourney, Stable Diffusion, Runway, Suno, Sora, Kling, Grok, Llama, Mistral, Anthropic, Windsurf, Cline, Dify, Coze, LangChain,
Playwright, Selenium, Postman, Wireshark, Cloudflare, Netlify, Supabase, Firebase, WordPress, Shopify, PayPal, Terminal, PowerShell,
Dashboard, Settings, prompt, agent, commit, branch, merge, debug, bug, demo, email, deadline, Transformer, softmax, sigmoid,
C 盘, D 盘, E 盘, F 盘, U 盘, B 站, QQ, K 线, control c, control v, control z, alt tab, Java,
CodeBuddy, ComfyUI, Hermes, Sonnet, Opus, Typora, Roam Research, Raspberry Pi, TeamViewer, PotPlayer, Airbnb, Khan Academy, Final Cut, Revit, KeyShot, Genshin
""".replace("\n", " ").split(","))
# 词典里没有、又常被听成同音字的中文名和术语（只用来纠正同音字和当热词，不会凭空出现）
COMMON_ZH = tuple("""
通义千问 智谱清言 文心一言 腾讯元宝 豆包 即梦 可灵 混元 星火大模型 阶跃星辰 月之暗面 扣子空间 秘塔搜索 夸克 魔搭 魔搭社区 飞书 飞书妙记 飞书文档
语雀 剪映 必剪 讯飞听见 钉钉 企业微信 微信读书 腾讯会议 腾讯文档 石墨文档 印象笔记 网易云音乐 汽水音乐 喜马拉雅 哔哩哔哩 小红书 知乎 知网 豆瓣
力扣 牛客网 洛谷 掘金 码云 稀土掘金 百度网盘 阿里云盘 夸克网盘 蓝奏云 迅雷 微信文件传输助手 文件资源管理器 任务管理器 控制面板 回收站
饿了么 美团 拼多多 淘宝 闲鱼 得物 高德地图 滴滴出行 铁路十二三零六 支付宝 抖音 快手 微博 贴吧 虎扑 今日头条 央视频 爱奇艺 优酷 芒果台
稚晖君 何同学 罗翔 洛天依 初音未来 李沐 吴恩达 黑神话悟空 原神 崩坏星穹铁道 绝区零 王者荣耀 英雄联盟 和平精英 明日方舟 我的世界 蛋仔派对
弹幕 倍速 投币 一键三连 稍后再看 控件 标签页 置顶 最小化 最大化 悬浮窗 快捷键 输入框 下拉框 复选框 状态栏 任务栏 截图 截屏 录屏 续写 润色 查重 降重
注意力机制 反向传播 卷积神经网络 循环神经网络 梯度下降 强化学习 知识蒸馏 向量数据库 检索增强生成 提示词 提示词工程 大语言模型 微调 预训练 智能体 多模态
过拟合 欠拟合 正则化 损失函数 激活函数 嵌入向量 上下文窗口 思维链 贝叶斯 傅里叶变换 拉普拉斯变换 薛定谔方程 麦克斯韦方程组 拉格朗日 泰勒展开 洛必达法则
正弦 余弦 正切 偏导数 定积分 不定积分 特征值 特征向量 协方差 正态分布 泊松分布 哈希表 红黑树 二叉树 动态规划 两数之和 快速排序 编译原理 可持续发展
布洛芬 阿莫西林 幽门螺杆菌 甲状腺结节 腰椎间盘突出 毕业论文 参考文献 答辩 开题报告 奖学金 教务系统 四六级 雅思 托福 考研 保研
内卷 躺平 摸鱼 破防 显眼包 绝绝子 尊嘟假嘟 泰裤辣 赛博朋克 电子榨菜 南无阿弥陀佛 打工人 松弛感 多巴胺 断舍离 仓颉
同程旅行 盒马 朴朴超市 奈雪的茶 霸王茶姬 茶百道 必胜客 菜鸟裹裹 申通 极兔 酷我 黄油相机 稿定设计 创客贴 陌陌 讯飞输入法 天翼云盘 扇贝单词 百词斩 墨墨背单词 多邻国 小猿搜题 智慧树 粉笔公考 智谱 天工 通义灵码 宇树科技 骁龙 罗技 影驰 铭瑄 大疆 影石 威联通 小鹏 赛力斯 燕云十六声 永劫无间 逆水寒 恋与深空 
""".split())
_ORDINARY = {"medium", "unity", "unreal", "edge", "opera", "safari", "terminal", "settings", "prompt", "agent", "commit", "branch", "merge",
             "debug", "bug", "demo", "email", "deadline", "dashboard", "transformer", "runway", "canva", "react", "flask", "submit", "download", "sign in", "token", "word", "excel", "windows", "zoom", "steam", "cursor", "slack", "discord"}
_TOKEN = re.compile(r"[A-Za-z]+")
_CLAUDE = re.compile(r"((?:打开|切到|切换到|启动|关掉|问一?下?|用)\s*)cloud(?=[\s。，,.!！?？]*$)", re.I)  # 单说“打开 cloud”，指的是 Claude
_HAN = re.compile(r"[\u4e00-\u9fff]")
NEAR = 0.8  # 和名字的相似度至少这么高才改


# ---------------------------------------------------------------- 热词
def hotword(w: str, vocab: Iterable[str] = ()) -> str:
    """一个名字 → 模型认识的写法：小写，每个汉字单独成词。含模型不认识的字时返回空
    （sherpa-onnx 只要有一个字不认识，就会丢掉整串热词）。"""
    w = re.sub(r"([\u4e00-\u9fff])", r" \1 ", re.sub(r"[^A-Za-z\u4e00-\u9fff]+", " ", str(w))).strip().lower()
    if vocab and any("\u4e00" <= c <= "\u9fff" and "\u2581" + c not in vocab for c in w):
        return ""
    w = re.sub(r"\s+", " ", w)
    return w if 2 <= len(w) <= 40 else ""


def hotwords(user_words: Iterable[str] = (), vocab: Iterable[str] = ()) -> str:
    """拼成 sherpa-onnx 的热词串（斜杠分隔）。用户登记的正确写法、屏幕上的名字排在前面。"""
    out = dict.fromkeys(h for h in (hotword(w, vocab) for w in (*user_words, *COMMON_NAMES, *COMMON_ZH)) if h)
    return "/".join(out)


_SPLIT = re.compile(r"[^\u4e00-\u9fffA-Za-z.]+|的|和|与|及")


def screen_words(names: Iterable[str], limit: int = 150) -> List[str]:
    """从窗口 / 标签页 / 按钮的名字里挑出对识别有用的词：2–8 个字的中文名、不是普通单词的英文名。
    普通英文单词识别器本来就会，放进去只会添乱（实测反而略降）。"""
    out: dict = {}
    for name in names:
        name = str(name or "")
        if len(re.findall(r"[\u4e00-\u9fff]", name)) > 24:
            continue  # 一整句话，不是名字
        for part in _SPLIT.split(name[:120]):
            for w in re.findall(r"(?<![\u4e00-\u9fff])[\u4e00-\u9fff]{2,8}(?![\u4e00-\u9fff])|[A-Za-z][A-Za-z.]{3,}", part):
                w = w.strip(".")
                if w.isascii() and (len(w) < 4 or is_word(w.replace(".", ""))):
                    continue
                out.setdefault(w)
                if len(out) >= limit:
                    return list(out)
    return list(out)


# ---------------------------------------------------------------- 听歪的英文名字
_words: Optional[bytes] = None


def _lexicon() -> bytes:
    """语音合成模型自带的英文词典（十几万词），用来判断一个词是不是真单词。没有词典时返回空。"""
    global _words
    if _words is None:
        _words = b""
        try:
            _words = b"\n" + b"\n".join(ln.split(b" ", 1)[0].lower() for ln in where.en_lexicon().read_bytes().splitlines()) + b"\n"
        except OSError:
            pass
    return _words


def is_word(w: str) -> bool:
    lex = _lexicon()
    return not lex or b"\n" + w.lower().encode() + b"\n" in lex


def _key(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


_NAMES = {_key(n): n for n in COMMON_NAMES if n.lower() not in _ORDINARY and len(_key(n)) >= 5}


def fix_names(text: str, extra: Iterable[str] = (), leave: Iterable[str] = ()) -> str:
    """把一个（或相邻两个连起来的）英文词改回名单里的名字。只在它不是真单词、并且明显最像某一个名字时才改。
    leave：屏幕上确实写着的、刚聊过的，就是它自己：屏幕上有 Codexa，不改成 Codex。"""
    if not _TOKEN.search(text or ""):
        return text
    text = _CLAUDE.sub(r"\1Claude", text)
    names = dict(_NAMES, **{_key(n): n for n in extra if len(_key(n)) >= 5})
    there = {_key(w) for n in leave for w in _TOKEN.findall(str(n))} - {""}
    toks = [(m.start(), m.end(), m.group()) for m in _TOKEN.finditer(text)]
    out, pos, i = [], 0, 0
    while i < len(toks):
        s, e, w = toks[i]
        hit = None
        if _key(w) not in there and i + 1 < len(toks) and text[e:toks[i + 1][0]] in (" ", "-") and not (is_word(w) and is_word(toks[i + 1][2])):
            # “Chat GP”“Kub ernetes”：拆成两截的名字。两截都是真单词（open code review）时不猜
            hit = _nearest(w + toks[i + 1][2], names, 0.85, pair=True)
        if hit:
            e, i = toks[i + 1][1], i + 1
        elif _key(w) in names:  # 名字本身没错，只统一大小写（whatsapp → WhatsApp）；也是普通单词的只在中文句子里改
            hit = names[_key(w)] if " " not in names[_key(w)] and (_HAN.search(text) or not is_word(w)) else None
        elif len(w) >= 5 and _key(w) not in there and not is_word(w):
            hit = _nearest(w, names, NEAR)
        if hit:
            out += [text[pos:s], hit]
            pos = e
        i += 1
    return "".join(out) + text[pos:]


def _nearest(w: str, names: dict, need: float, pair: bool = False) -> Optional[str]:
    k = _key(w)
    if len(k) < 5:
        return None
    if k in names:
        return names[k]
    scored = sorted(((difflib.SequenceMatcher(None, k, n, autojunk=False).ratio(), n) for n in names
                     if n[0] == k[0] and abs(len(n) - len(k)) <= 2), reverse=True)
    if not scored or scored[0][0] < need or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05):
        return None
    return names[scored[0][1]]


# ---------------------------------------------------------------- 句首的指令词
# “打开”听歪一个声调，整句就没法执行。只看一句话的开头（和“帮我 / 请”之后），成语之类的真词除外。
_HEAD = r"(^|[。，,；;]\s*)((?:请|麻烦|你|帮我|给我|再|先|然后)*)"
_COMMANDS = [(re.compile(_HEAD + a), rf"\1\2{b}") for a, b in (
    (r"大开(?!眼界|大合|杀戒|脑洞|眼戒|绿灯|方便|中门|门|口|的|着|了)(?=\s*\S)", "打开"),
    (r"[窃且怯妾]到(?=\s*\S)|切道(?=\s*\S)", "切到"),
    (r"[店电垫殿]一下(?=\s*\S)", "点一下"),
    (r"(?:扳|犯|翻|反)回上一", "返回上一"),
    (r"[官管]闭(?=\s*\S)", "关闭"),
    (r"发布道(?=\s*\S)", "发布到"),
)]
_DEEPSEEK = re.compile(r"\bdeep\s?(?:sea|seat|seeker?|sick)\b", re.I)


def fix_commands(text: str) -> str:
    """“大开微信”→“打开微信”，“店一下保存”→“点一下保存”；中文句子里的 deep sea → DeepSeek。"""
    for pat, to in _COMMANDS:
        text = pat.sub(to, text)
    return _DEEPSEEK.sub("DeepSeek", text) if _HAN.search(text) else text


# ---------------------------------------------------------------- 中文数字 → 阿拉伯数字
_D = {c: i for i, c in enumerate("零一二三四五六七八九")}
_D.update({"幺": 1, "两": 2, "〇": 0})
_U = {"十": 10, "百": 100, "千": 1000}
_NUM = "零〇一二两三四五六七八九十百千"
_PCT = re.compile(rf"(?<![{_NUM}])百分之([{_NUM}]+)(?:点([零〇一二三四五六七八九]+))?")
_SEQ = re.compile(r"(?<![零〇幺一二三四五六七八九十百千万亿])[零〇幺一二三四五六七八九]{3,}(?![零〇幺一二三四五六七八九十百千万亿])")
_INT = re.compile(rf"(?<![{_NUM}万亿第几])[{_NUM}]{{2,}}(?![{_NUM}万亿几]|分之)")


def _parse(s: str) -> Optional[int]:
    """“一百零五”→105；写法不成立（三五十、七八百……）返回 None。"""
    total, digit, last = 0, None, 10 ** 9
    for i, c in enumerate(s):
        if c in _U:
            u = _U[c]
            if u >= last or (digit is None and not (u == 10 and i == 0)):
                return None
            total, digit, last = total + (1 if digit is None else digit) * u, None, u
        elif c in "零〇":
            if digit is not None or i == 0:
                return None
        else:
            if digit is not None:
                return None
            digit = _D[c]
    if digit is None:
        return total
    if last in (100, 1000) and s[-2] in _U:  # “一百五”= 150
        digit *= last // 10
    return total + digit


def digits(text: str) -> str:
    """只转写成数字更清楚的：百分比、带十百千的整数、三位以上的号码。“一个”“第三集”“万一”这类保持原样。"""
    def pct(m):
        n = _D.get(m.group(1)) if len(m.group(1)) == 1 else _parse(m.group(1))
        n = 10 if m.group(1) == "十" else 100 if m.group(1) == "百" else n
        if n is None:
            return m.group()
        return f"{n}" + ("." + "".join(str(_D[c]) for c in m.group(2)) if m.group(2) else "") + "%"

    def whole(m):
        n = _parse(m.group()) if any(c in _U for c in m.group()) else None
        return m.group() if n is None else str(n)

    if not re.search(rf"[{_NUM}幺]", text or ""):
        return text
    text = _PCT.sub(pct, text)
    text = _SEQ.sub(lambda m: "".join(str(_D[c]) for c in m.group()), text)
    return _INT.sub(whole, text)


# ---------------------------------------------------------------- bpe.model → bpe.vocab（热词要用；免装 sentencepiece）
def read_pieces(model: bytes) -> List[Tuple[str, float]]:
    """解析 sentencepiece 的 protobuf：取出每个 piece 的文字和分数。"""
    def varint(b, i):
        r = s = 0
        while True:
            c = b[i]
            i += 1
            r |= (c & 127) << s
            s += 7
            if c < 128:
                return r, i

    def fields(b):
        i = 0
        while i < len(b):
            k, i = varint(b, i)
            wire = k & 7
            if wire == 0:
                v, i = varint(b, i)
            elif wire == 2:
                n, i = varint(b, i)
                v, i = b[i:i + n], i + n
            elif wire in (1, 5):
                n = 8 if wire == 1 else 4
                v, i = b[i:i + n], i + n
            else:
                raise ValueError("不认识的 bpe.model 格式")
            yield k >> 3, wire, v

    out = []
    for f, wire, v in fields(model):
        if f == 1 and wire == 2:
            piece, score = "", 0.0
            for f2, w2, v2 in fields(v):
                if f2 == 1 and w2 == 2:
                    piece = v2.decode("utf-8")
                elif f2 == 2 and w2 == 5:
                    score = struct.unpack("<f", v2)[0]
            out.append((piece, score))
    return out


def ensure_vocab(model_dir: Path) -> Path:
    vocab = Path(model_dir) / "bpe.vocab"
    if not vocab.is_file() or not vocab.stat().st_size:
        pieces = read_pieces((Path(model_dir) / "bpe.model").read_bytes())
        tmp = vocab.with_suffix(f".{os.getpid()}.tmp")      # 两份同时启动时别抢同一个临时文件
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(f"{p}\t{s}\n" for p, s in pieces))
        tmp.replace(vocab)
    return vocab
