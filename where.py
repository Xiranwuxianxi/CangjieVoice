"""东西放哪儿。从源码跑时都在项目目录里，跟原来一样；打包成 .app 后程序自己不能改（会弄坏签名），
模型、对话记录、日志放到 AV_DATA_DIR（悬浮窗启动服务时会设好，macOS 上是 ~/Library/Application Support/AgentVoice）。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ["AV_DATA_DIR"]).expanduser() if (os.environ.get("AV_DATA_DIR") or "").strip() else ROOT
MODELS = DATA / "models"
HISTORY = DATA / "history"
LOG = DATA / "server.log"


def zh_words():
    """中文词频表（三十五万词，结巴分词，MIT）。有的语音合成模型包里带，默认下载的那个没有：用程序自带的这份，
    少了它，“读音对、字写错”就改不回来。"""
    return next(iter(sorted(MODELS.glob("*/dict/jieba.dict.utf8"))), ROOT / "assets" / "jieba.dict.utf8")


def en_lexicon():
    """英文读音表（十七万词）。只有 kokoro 的模型包里带；没装它的用程序自带的这份。
    少了它，合成时每个英文词都会被直接跳过：“用的是 DeepSeek v4.1 flash”只剩“用的是……四点一”。"""
    return next(iter(sorted(MODELS.glob("*/lexicon-us-en.txt"))), ROOT / "assets" / "lexicon-us-en.txt")
