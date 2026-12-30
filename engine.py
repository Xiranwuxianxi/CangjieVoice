"""CangjieVoice 语音引擎：VAD + ASR + TTS，纯 CPU（sherpa-onnx）。

被 bench.py（实测）和 talk.py（实时对话原型）共用。
"""
from __future__ import annotations

import contextlib
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import sherpa_onnx

import asr_context
import asr_homophone
import asr_names
import asr_sound
import heard
import warmcopy
import where

ROOT = Path(__file__).resolve().parent
M = where.MODELS
NAMES_LEXICON = ROOT / "assets" / "lexicon-names.txt"  # 常用产品名的读音（音标与 matcha-zh-en 自带词典一致）
SR = 16000  # ASR / VAD 采样率


def _min_silence(default: float = 0.30) -> float:
    """说完后静音多久算一句结束（秒）。环境变量 AV_MIN_SILENCE 可覆盖（限制在 0.1–2.0）；默认 0.30，兼顾跟手与防气口误断。"""
    try:
        v = float(os.environ.get("AV_MIN_SILENCE", "") or default)
    except ValueError:
        return default
    return min(2.0, max(0.1, v))


MIN_SILENCE = _min_silence()


def _p(*parts) -> str:
    p = M.joinpath(*parts)
    if not p.exists():
        raise FileNotFoundError(p)
    return str(p)


_standing = threading.Lock()      # 站在哪个文件夹是整个进程一起的：识别和出声同时载入时，一个一个来


@contextlib.contextmanager
def _inside(folder: Path):
    """Windows 用户名是中文时，识别库里有几处打不开带中文的路径（词表、念数字日期的规则、发音数据），整个服务起不来。
    先站到那个文件夹里，只报文件名。"""
    if os.name != "nt" or str(folder).isascii():
        yield lambda name: str(folder / name)
        return
    with _standing:
        was = os.getcwd()
        os.chdir(folder)
        try:
            yield lambda name: name
        finally:
            os.chdir(was)


def one_by_one() -> bool:
    """模型的路径里有中文的 Windows：_inside 要换“当前文件夹”，整个程序只有一个，两个模型只能一个一个载。"""
    return os.name == "nt" and not str(M).isascii()


def _cpu() -> str:
    """识别和合成用的 provider：带上 assets/onnxruntime.conf。文件读不到时 sherpa-onnx 会让整个进程退出，所以先确认读得到。"""
    conf = ROOT / "assets" / "onnxruntime.conf"
    try:
        conf.read_bytes()
    except OSError:
        return "cpu"
    return f"cpu:{conf}"


def threads(cores: "int | None" = None) -> int:
    """模型用几个线程：有几个真核用几个，最多四个。只有两个真核的旧电脑硬开四个，反而更慢，CPU 还多用三成。"""
    if cores is None:
        try:
            import psutil
            cores = psutil.cpu_count(logical=False)
        except Exception:  # noqa: BLE001 查不出来就按四个核算
            cores = None
    return max(1, min(4, cores or 4))


def make_vad(min_silence: float = MIN_SILENCE, min_speech: float = 0.25, threshold: float = 0.5, max_speech: float = 20) -> sherpa_onnx.VoiceActivityDetector:
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = _p("silero_vad.onnx")
    cfg.silero_vad.threshold = threshold
    cfg.silero_vad.min_silence_duration = min_silence  # 说完后静音多久算一句结束
    cfg.silero_vad.min_speech_duration = min_speech
    cfg.silero_vad.max_speech_duration = max_speech
    cfg.sample_rate = SR
    cfg.num_threads = 1
    return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)


REFRESH_S, REPLAY_S = 2.0, 0.5      # 一直安静的话，隔多久清一次断句器的记性；清完把最近多长的声音补给它


class FreshVad:
    """断句器听久了安静会变迟钝：它带着记性，十几秒没人说话以后，同样一声“外观”给的把握能从九成掉到三成，短词就漏了。
    所以没人说话时隔一会儿清一次记性，再把刚才那半秒补听一遍，正好在这时开口也不丢。位置照样从头算，用法不变。"""

    hold = False      # 自己正在出声时先别清：漏回来的那点声音，不能因此更像人说话

    def __init__(self, vad, every: float = REFRESH_S, replay: float = REPLAY_S):
        self.vad, self.every, self.replay = vad, int(every * SR), int(replay * SR)
        self.fed = self.base = self.quiet = 0      # 一共听了多少；清过以后它的 0 是哪儿；从哪儿起没有人声
        self.old = np.zeros(0, np.float32)

    def accept_waveform(self, x) -> None:
        x = np.asarray(x, np.float32)
        if self.vad.is_speech_detected() or not self.vad.empty():
            self.quiet = self.fed
        elif not self.hold and self.fed - self.quiet >= self.every:
            self.vad.reset()
            self.base, self.quiet = self.fed - len(self.old), self.fed
            for i in range(0, len(self.old), 512):      # 一次给太多，它会把起点算错
                self.vad.accept_waveform(self.old[i:i + 512])
        self.vad.accept_waveform(x)
        self.fed += len(x)
        self.old = np.concatenate([self.old, x])[-self.replay:]

    def is_speech_detected(self) -> bool:
        return self.vad.is_speech_detected()

    def empty(self) -> bool:
        return self.vad.empty()

    @property
    def front(self):
        f = self.vad.front
        return SimpleNamespace(start=self.base + f.start, samples=f.samples)

    def pop(self) -> None:
        self.vad.pop()


# ---------------- ASR：可插拔后端 + 后处理 ----------------
#
# AV_ASR_ENGINE   local_xasr | local_sensevoice | local_whisper | http_asr
#                 不填：装了 X-ASR 模型就用它（中英混说明显更准、也更快），没装用 SenseVoice；指定了日 / 韩 / 粤语也用 SenseVoice
# AV_ASR_LANG     auto（默认）| zh | en | ja | ko | yue —— auto 让中英混说、纯英文都能识别；
#                 杂音被识别成孤立日/韩文的问题交给 clean_text() 的滤网处理，而不是锁死中文
# AV_ASR_FIXES    纠偏表扩展：JSON 字符串 {"错词":"正词"}，或指向 JSON 文件的路径
# local_whisper:  AV_WHISPER_DIR（默认在 models/ 下找名字含 whisper 的目录，需 encoder/decoder/tokens）
# http_asr:       AV_ASR_URL（OpenAI 兼容，…/v1 或完整 …/audio/transcriptions）、AV_ASR_KEY、AV_ASR_MODEL

ASR_ENGINES = ("local_xasr", "local_sensevoice", "local_whisper", "http_asr")
XASR_FILES = ("encoder-epoch-99-avg-1.int8.onnx", "decoder-epoch-99-avg-1.onnx", "joiner-epoch-99-avg-1.int8.onnx", "tokens.txt", "bpe.model")


def _xasr_dir(models: Path, want: str = "sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03") -> str:
    """要的那一版还没下好，就先用上一版留下的。"""
    whole = lambda d: all((d / f).is_file() for f in XASR_FILES)  # noqa: E731
    old = [] if whole(models / want) or not models.is_dir() else sorted(d.name for d in models.glob("sherpa-onnx-x-asr-*") if whole(d))
    return old[-1] if old else want


XASR_DIR = _xasr_dir(M)
SENSEVOICE_DIR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"


def asr_lang(env=None) -> str:
    env = os.environ if env is None else env
    v = (env.get("AV_ASR_LANG") or "auto").strip().lower()
    return v if v in ("auto", "zh", "en", "ja", "ko", "yue") else "auto"


class AsrBackend:
    """统一接口：transcribe_raw(samples, sr) → 原始文本。后处理（滤网 / 纠偏）由模块级 transcribe() 统一做。"""

    name = "base"

    def transcribe_raw(self, samples: np.ndarray, sr: int = SR) -> str:
        raise RuntimeError(f"{type(self).__name__} 没有实现 transcribe_raw")

    def describe(self) -> dict:
        return {"engine": self.name}


class _SherpaOffline(AsrBackend):
    def __init__(self, rec):
        self.rec = rec

    def transcribe_raw(self, samples: np.ndarray, sr: int = SR) -> str:
        s = self.rec.create_stream()
        s.accept_waveform(sr, np.asarray(samples, np.float32))
        self.rec.decode_stream(s)
        return s.result.text.strip()


class SenseVoiceAsr(_SherpaOffline):
    name = "local_sensevoice"

    def __init__(self, threads: int = 2, lang: str = "auto"):
        self.lang = lang
        super().__init__(sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=_p(SENSEVOICE_DIR, "model.int8.onnx"), tokens=_p(SENSEVOICE_DIR, "tokens.txt"),
            num_threads=threads, use_itn=True, language=lang))

    def describe(self) -> dict:
        return {"engine": self.name, "lang": self.lang}


def _english(words) -> tuple:
    return tuple(w for w in dict.fromkeys(words) if re.search("[A-Za-z]{3}", w))


def _new_word(before: str, after: str, words) -> bool:
    """after 里有没有 before 里没有的、这份名单里的词。"""
    a, b = heard.plain(before), heard.plain(after)
    return a != b and any(w in b and w not in a for w in map(heard.plain, words))


class XAsr(_SherpaOffline):
    """X-ASR zipformer（中英）+ 热词。实测同一批中英混说录音：英文词 155/179，SenseVoice 105/179；中文持平，单句约快三成。"""

    name = "local_xasr"
    THREADS_MAX = 2       # 再多几乎不快（四个真核上 99 → 91 毫秒），电脑正忙时最慢的那几句反而慢一大截；把握分偶尔有出入，错字总数一样
    HOTWORDS_SCORE = 2.0  # 再高会把普通中文硬听成名单里的英文名
    _more: tuple = ()                                   # 设置里打开的词包
    _hot_more, _homo_more, _keep = "", None, None
    _call = ""                                          # 他给它起的名字，见 set_name
    raw = ""                                            # 刚才那句识别器原样写的，一个字没改过
    _names: tuple = asr_names.COMMON_NAMES              # 听歪的英文名往哪些名字上改：常用的，加上他自己登记的

    def __init__(self, threads: int = 2, lang: str = "auto"):
        self.lang = lang
        enc, dec, join, tok, _ = (_p(XASR_DIR, f) for f in XASR_FILES)
        vocab = asr_names.ensure_vocab(M / XASR_DIR)
        with _inside(vocab.parent) as at:
            super().__init__(warmcopy.load(lambda enc: sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=enc, decoder=dec, joiner=join, tokens=tok, num_threads=min(self.THREADS_MAX, threads),
                decoding_method="modified_beam_search", max_active_paths=8, modeling_unit="bpe",
                bpe_vocab=at(vocab.name), hotwords_score=self.HOTWORDS_SCORE,
                provider=_cpu()), enc))
        with open(tok, encoding="utf-8") as f:
            self._vocab = {ln.split(" ")[0] for ln in f}
        self._homo = asr_homophone.shared()
        self._words: tuple = ()
        self._own: tuple = ()
        self._set((), ())
        asr_sound.fix("打开 x y z", asr_names.COMMON_NAMES)  # 先把音标表载好

    @staticmethod
    def available() -> bool:
        return all((M / XASR_DIR / f).is_file() for f in XASR_FILES)

    def _set(self, words: tuple, own: tuple) -> None:
        self._words, self._own, self._hot = words, own, asr_names.hotwords(words, self._vocab)
        self._homo.set_names((*own, *asr_names.COMMON_ZH), keep=words)
        self._names = (*asr_names.COMMON_NAMES, *_english(own))
        if self._more:
            self._hot_more = asr_names.hotwords((*words, *self._more), self._vocab)
            self._homo_more = self._homo_more or self._homo.twin()
            self._homo_more.set_names((*own, *self._more, *asr_names.COMMON_ZH), keep=words)

    def set_words(self, words, own=()) -> None:
        """这一刻特别可能说到的词（用户登记的热词、刚聊过的、屏幕上的）；没变化时不重新拼。
        own：其中用户自己登记、教过的，同音就换；别的只在没听准时才换。"""
        words, own = tuple(words or ()), tuple(own or ())
        if (words, own) != (self._words, self._own):
            self._set(words, own)

    def set_name(self, name: str) -> None:
        """他给它起的名字。连着逗号一起当热词：叫它的时候后面多半有停顿，句子中间的“小雨”就不容易被带成“小鱼”。
        很吵的合成录音 300 句，叫名字听得出的从 105 句到 185 句；不带逗号是 188 句，可别的话被带歪的多出近一倍。"""
        w = asr_names.hotword(name, self._vocab) if name else ""
        self._call = f"/{w} ，" if w and "\u2581，" in self._vocab else ""

    def set_more(self, more, keep=None) -> None:
        """设置里打开的词包。keep(文字)：这句是不是一条完整的口令；是就不许词包改它。"""
        more, self._keep = tuple(more or ()), keep
        if more != self._more:
            self._more = more
            self._set(self._words, self._own)

    def transcribe_raw(self, samples: np.ndarray, sr: int = SR) -> str:
        if len(samples) < 0.1 * sr:  # 模型至少要 0.1 秒，更短的只可能是杂音
            return ""
        x = np.asarray(samples, np.float32)
        r = self._hear(x, sr, self._hot + self._call)
        text, self.raw = self._fixed(r, self._homo, self._names), r.text.strip()
        if not self._more or self._keep and self._keep(text):
            return text
        # 多几百个热词，会把不相干的字也带偏（“换一首”成了“买一首”）：真听到了词包里的词，才用带词包的那一遍。
        # 两遍分开听：放在一批里，量化的取值范围是一起算的，第一遍的结果也会跟着变
        r = self._hear(x, sr, self._hot_more + self._call)
        more = self._fixed(r, self._homo_more, (*self._names, *_english(self._more)))
        if not _new_word(text, more, self._more):
            return text
        self.raw = r.text.strip()
        return more

    def _hear(self, x: np.ndarray, sr: int, hot: str):
        s = self.rec.create_stream(hotwords=hot)
        s.accept_waveform(sr, x)
        self.rec.decode_stream(s)
        return s.result

    def _fixed(self, r, homo, names: tuple) -> str:
        text = asr_context.settle(r.text.strip(), asr_context.doubts(r.tokens, r.ys_log_probs), self._words, heard.pinyin()) if self._words else r.text.strip()
        text = asr_sound.fix(asr_names.fix_names(asr_names.fix_commands(text), names[len(asr_names.COMMON_NAMES):], self._words), names, leave=self._words)
        return asr_names.digits(homo.fix(text))

    def describe(self) -> dict:
        return {"engine": self.name, "lang": self.lang}


def find_whisper_dir(models_dir: Path = None, env=None) -> "Path | None":
    """找本地 sherpa-onnx Whisper 模型目录：AV_WHISPER_DIR 优先，否则 models/ 下名字含 whisper 的目录。
    目录里要有 *encoder*.onnx、*decoder*.onnx 和 *tokens.txt（优先 int8）。"""
    env = os.environ if env is None else env
    cands = []
    if env.get("AV_WHISPER_DIR"):
        cands.append(Path(env["AV_WHISPER_DIR"]))
    base = Path(models_dir) if models_dir is not None else M
    if base.is_dir():
        cands += sorted(d for d in base.iterdir() if d.is_dir() and "whisper" in d.name.lower())
    for d in cands:
        if whisper_files(d):
            return d
    return None


def whisper_files(d: Path) -> "tuple[str, str, str] | None":
    d = Path(d)
    if not d.is_dir():
        return None

    def pick(pattern: str):
        fs = sorted(d.glob(pattern))
        fs.sort(key=lambda f: (".int8." not in f.name, len(f.name)))  # 优先 int8，其次名字短的
        return str(fs[0]) if fs else None

    enc, dec, tok = pick("*encoder*.onnx"), pick("*decoder*.onnx"), pick("*tokens.txt")
    return (enc, dec, tok) if enc and dec and tok else None


class WhisperAsr(_SherpaOffline):
    name = "local_whisper"

    def __init__(self, model_dir: Path, threads: int = 2, lang: str = "auto"):
        files = whisper_files(model_dir)
        if not files:
            raise FileNotFoundError(f"{model_dir} 里没有 whisper encoder/decoder/tokens")
        self.model_dir, self.lang = Path(model_dir), lang
        enc, dec, tok = files
        super().__init__(sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=enc, decoder=dec, tokens=tok, language="" if lang in ("auto", "yue") else lang,
            task="transcribe", num_threads=threads))

    def describe(self) -> dict:
        return {"engine": self.name, "lang": self.lang, "model_dir": str(self.model_dir)}


def wav_bytes(samples: np.ndarray, sr: int = SR) -> bytes:
    """float32 [-1,1] → 16 bit 单声道 WAV（纯标准库 wave）。"""
    import io
    import wave
    pcm = (np.clip(np.asarray(samples, np.float32), -1, 1) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm)
    return buf.getvalue()


def multipart_body(fields: dict, files: dict, boundary: str = "") -> "tuple[bytes, str]":
    """手写 multipart/form-data：fields {名: 文本}，files {名: (文件名, 字节, MIME)} → (body, Content-Type)。"""
    import secrets
    boundary = boundary or "avb" + secrets.token_hex(12)
    out = []
    for k, v in fields.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    for k, (fname, data, mime) in files.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                   f"Content-Type: {mime}\r\n\r\n".encode("utf-8") + data + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


class HttpAsr(AsrBackend):
    """任意 OpenAI 兼容 /audio/transcriptions 接口；纯标准库 urllib + 手写 multipart 上传 WAV。"""

    name = "http_asr"

    def __init__(self, url: str, key: str = "", model: str = "whisper-1", lang: str = "auto",
                 timeout: float = 30.0, urlopen=None):
        if not url:
            raise ValueError("http_asr 需要 AV_ASR_URL")
        u = url.rstrip("/")
        self.url = u if u.endswith("/audio/transcriptions") else u + "/audio/transcriptions"
        self.key, self.model, self.lang, self.timeout = key, model or "whisper-1", lang, timeout
        from desktop.samehost import Call, open_url      # 用到云端识别才导入
        self._urlopen, self._Call, self._call = urlopen or open_url, Call, None

    def halt(self) -> None:
        """按了停止：正等着的这句不等了，当没听见。"""
        if (one := self._call) is not None:
            one.drop()

    def _redact(self, s: str) -> str:
        s = str(s)
        if self.key and len(self.key) >= 4:
            s = s.replace(self.key, "***")
        return re.sub(r"(?i)(bearer\s+)\S+", r"\1***", s)

    def transcribe_raw(self, samples: np.ndarray, sr: int = SR) -> str:
        import json
        import urllib.error
        import urllib.request
        fields = {"model": self.model, "response_format": "json"}
        if self.lang != "auto":
            fields["language"] = self.lang
        body, ctype = multipart_body(fields, {"file": ("speech.wav", wav_bytes(samples, sr), "audio/wav")})
        headers = {"Content-Type": ctype, "Accept": "application/json", "User-Agent": "agentvoice-asr/1.0"}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            call = self._call = self._Call()
            with call.open(self._urlopen, req, self.timeout) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                detail = e.read(500).decode("utf-8", "replace")
            except Exception:  # 读错误体失败不影响报错
                detail = ""
            raise RuntimeError(self._redact(f"http_asr HTTP {e.code}: {detail}")) from None
        except (urllib.error.URLError, OSError) as e:
            if call.dropped:
                return ""
            raise RuntimeError(self._redact(f"http_asr 连接 {self.url} 失败：{getattr(e, 'reason', e)}")) from None
        try:
            obj = json.loads(raw)
        except ValueError:
            return raw.strip()  # response_format=text 的服务
        return str(obj.get("text") or "").strip() if isinstance(obj, dict) else ""

    def describe(self) -> dict:
        return {"engine": self.name, "url": self.url, "model": self.model, "lang": self.lang, "key_set": bool(self.key)}


def make_asr(threads: int = 2, engine: str = None, env=None) -> AsrBackend:
    """按 AV_ASR_ENGINE 创建 ASR 后端。选的本地模型没装时换另一个（并打印原因），不让服务起不来。"""
    env = os.environ if env is None else env
    name = (engine or env.get("AV_ASR_ENGINE") or "").strip().lower()
    lang = asr_lang(env)
    if not name:
        name = "local_xasr" if XAsr.available() and lang in ("auto", "zh", "en") else "local_sensevoice"
    if name == "http_asr":
        return HttpAsr(env.get("AV_ASR_URL", ""), env.get("AV_ASR_KEY", ""), env.get("AV_ASR_MODEL", "whisper-1"), lang)
    if name == "local_whisper":
        d = find_whisper_dir(env=env)
        if d is not None:
            return WhisperAsr(d, threads, lang)
        print("AV_ASR_ENGINE=local_whisper 但 models/ 下没有 whisper 模型，回退 local_sensevoice", flush=True)
    elif name not in ASR_ENGINES:
        print(f"未知 AV_ASR_ENGINE={name}，使用 local_sensevoice", flush=True)
    if name == "local_xasr":
        if XAsr.available():
            try:
                return XAsr(threads, lang)
            except (OSError, RuntimeError, ValueError) as e:
                print(f"X-ASR 加载失败（{e}），回退 local_sensevoice", flush=True)
        else:
            print("没有 X-ASR 模型，回退 local_sensevoice；运行 scripts/download_models.sh 可以补上", flush=True)
    return SenseVoiceAsr(threads, lang)


# ---- 后处理 1：杂音滤网
_KANA_HANGUL = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'+#.-]*")
NOISE_MAX_S = 1.2      # 短于这个时长、又只有日/韩文字符的识别结果视为杂音
NOISE_RMS = 0.012      # 或者能量低于这个值


def noise_filter(text: str, samples: np.ndarray = None, sr: int = SR) -> str:
    """auto 模式下的杂音滤网：
    - 只含日/韩文（假名 / 谚文）字符的结果：片段很短（<1.2 秒）或能量很低时判为杂音，返回空串；
    - 中文 / 英文句子里夹着的 1–2 个孤立假名 / 谚文字符删掉（多半是尾音被误识别）；
    - 英文、中英混说、数字原样保留。"""
    t = (text or "").strip()
    if not t or not _KANA_HANGUL.search(t):
        return t
    has_main = bool(_HAN.search(t) or _LATIN_WORD.search(t))
    if not has_main:
        dur = len(samples) / sr if samples is not None else 0.0
        rms = float(np.sqrt(np.mean(np.square(samples)))) if samples is not None and len(samples) else 0.0
        if samples is None or dur < NOISE_MAX_S or rms < NOISE_RMS:
            return ""
        return t  # 长且响亮的整句日/韩语：用户可能真在说，保留
    # 主体是中文/英文：删掉孤立的（连续 ≤2 个）假名/谚文
    t = re.sub(r"(?<![\u3040-\u30ff\uac00-\ud7af])[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]{1,2}"
               r"(?![\u3040-\u30ff\uac00-\ud7af])", "", t)
    return re.sub(r"\s{2,}", " ", t).strip()


# ---- 后处理 2：技术英文词纠偏
DEFAULT_FIXES = {
    "pyython": "Python", "pyhton": "Python", "pythen": "Python", "python": "Python", "派森": "Python",
    "sky dive": "skydive", "skydive": "skydive",
    "open ai": "OpenAI", "openai": "OpenAI", "open a i": "OpenAI",
    "deep seek": "DeepSeek", "deepseek": "DeepSeek", "deep sick": "DeepSeek",
    "claude": "Claude", "lead code": "LeetCode", "leet code": "LeetCode", "lit code": "LeetCode", "lift code": "LeetCode", "lead coach": "LeetCode", "clock code": "Claude Code", "cock code": "Claude Code",
    "text script": "TypeScript", "word body": "WorkBuddy", "versal": "Vercel", "super base": "Supabase", "work buddy": "WorkBuddy", "work body": "WorkBuddy",
    "workbody": "WorkBuddy", "model scope": "ModelScope", "bili bili": "Bilibili", "hugging face": "Hugging Face", "v s code": "VS Code",
    "v s 口": "VS Code", "vs 口": "VS Code", "卡勾": "Kaggle", "卡高": "Kaggle", "keygo": "Kaggle", "kego": "Kaggle", "kiago": "Kaggle", "keigo": "Kaggle",
    "cool sera": "Coursera", "trailo": "Trello", "grock": "Grok", "奥拉玛": "Ollama", "欧拉玛": "Ollama", "拉玛": "Llama", "吉塔布": "GitHub",
    "control c": "Ctrl C", "control v": "Ctrl V", "打开地盘": "打开 D 盘", "gemina": "Gemini", "clawed": "Claude", "cloud code": "Claude Code", "claude code": "Claude Code", "克劳德": "Claude",
    "codex": "Codex", "code x": "Codex", "codecs": "Codex",
    "mcp": "MCP", "m c p": "MCP", "agent voice": "CangjieVoice", "agentvoice": "CangjieVoice",
    "cangjie voice": "CangjieVoice", "cang jie voice": "CangjieVoice", "仓颉 voice": "CangjieVoice", "仓颉voice": "CangjieVoice",
    "github": "GitHub", "git hub": "GitHub", "chat gpt": "ChatGPT", "chatgpt": "ChatGPT", "gpt": "GPT",
    "gemini": "Gemini", "javascript": "JavaScript", "typescript": "TypeScript", "json": "JSON", "api": "API",
    "vs code": "VS Code", "vscode": "VS Code", "linux": "Linux", "mac os": "macOS", "macos": "macOS",
    "角的差点": "角的叉点", "角的插点": "角的叉点", "角那个差": "角那个叉", "角那个插": "角那个叉", "打开元神": "打开原神", "启动元神": "启动原神",
    "尊都假都": "尊嘟假嘟", "尊督甲都": "尊嘟假嘟", "那么阿弥陀佛": "南无阿弥陀佛", "h r o": "H2O", "c o r": "CO2",
    "windows": "Windows", "ollama": "Ollama", "qwen": "Qwen", "whisper": "Whisper", "sense voice": "SenseVoice",
}


def load_fixes(env=None) -> dict:
    """默认纠偏表 + AV_ASR_FIXES（JSON 字符串或 JSON 文件路径）。格式错误时忽略扩展并打印原因。"""
    import json
    env = os.environ if env is None else env
    fixes = dict(DEFAULT_FIXES)
    spec = (env.get("AV_ASR_FIXES") or "").strip()
    if spec:
        try:
            if not spec.startswith("{"):
                spec = Path(spec).expanduser().read_text(encoding="utf-8")
            extra = json.loads(spec)
            if not isinstance(extra, dict):
                raise ValueError("顶层必须是对象")
            fixes.update({str(k): str(v) for k, v in extra.items() if str(k).strip()})
        except (OSError, ValueError) as e:
            print(f"AV_ASR_FIXES 无效，已忽略：{e}", flush=True)
    return fixes


def compile_fixes(fixes: dict):
    """编译成 [(正则, 替换)]：英文键按整词匹配、忽略大小写、词间空白可多可少；中文键按原文匹配。长键优先。"""
    out = []
    for k in sorted(fixes, key=len, reverse=True):
        v = fixes[k]
        key = k.strip()
        if re.search(r"[A-Za-z]", key):
            body = r"\s*".join(re.escape(w) for w in key.split())
            pat = re.compile(r"(?<![A-Za-z])" + body + r"(?![A-Za-z])", re.I)
        else:
            pat = re.compile(re.escape(key))
        out.append((pat, v))
    return out


_FIXES = None


def apply_fixes(text: str, compiled=None) -> str:
    global _FIXES
    if compiled is None:
        if _FIXES is None:
            _FIXES = compile_fixes(load_fixes())
        compiled = _FIXES
    for pat, rep in compiled:
        text = pat.sub(lambda m, r=rep: r, text)
    return text


def clean_text(text: str, samples: np.ndarray = None, sr: int = SR) -> str:
    """识别结果统一后处理：杂音滤网 → 纠偏表。"""
    t = noise_filter(text, samples, sr)
    return apply_fixes(t) if t else t


def transcribe(rec, samples: np.ndarray, sr: int = SR, clean: bool = True) -> str:
    """rec 可以是 AsrBackend，也可以是旧代码直接传进来的 sherpa-onnx OfflineRecognizer。"""
    if isinstance(rec, AsrBackend):
        text = rec.transcribe_raw(samples, sr)
    else:
        s = rec.create_stream()
        s.accept_waveform(sr, samples)
        rec.decode_stream(s)
        text = s.result.text.strip()
    return clean_text(text, samples, sr) if clean else text


# ---------------- TTS ----------------
def _fsts(d: str, at) -> str:
    return ",".join(at(f.name) for f in sorted((M / d).glob("*.fst")) if "heteronym" not in f.name)


TTS_DIR = {"matcha-zh-en": "matcha-icefall-zh-en", "matcha": "matcha-icefall-zh-baker", "melo": "vits-melo-tts-zh_en", "kokoro": "kokoro-multi-lang-v1_1",
           "kokoro-int8": "kokoro-int8-multi-lang-v1_1"}
TTS_NAMES = list(TTS_DIR)


def default_tts(env=None, models_dir: Path = None) -> str:
    """默认选用最快且单一稳定的中英混读音色（避免 auto 来回切声，也避免 kokoro fp32 的 1.2-2.7s 合成卡顿）。
    优先读 AV_TTS_ENGINE；未指定时在 models/ 里优先选 matcha-zh-en（~100ms 极速双语）→ kokoro-int8 → kokoro → matcha。"""
    env = os.environ if env is None else env
    forced = (env.get("AV_TTS_ENGINE") or "").strip().lower()
    if forced in ("auto", *TTS_NAMES):
        return forced
    base = Path(models_dir) if models_dir is not None else M
    if (base / "matcha-icefall-zh-en" / "model-steps-3.onnx").is_file() and (base / "vocos-16khz-univ.onnx").is_file():
        return "matcha-zh-en"
    if (base / "kokoro-int8-multi-lang-v1_1" / "model.int8.onnx").is_file():
        return "kokoro-int8"
    if (base / "kokoro-multi-lang-v1_1" / "model.onnx").is_file():
        return "kokoro"
    return "matcha"


def make_tts(name: str = "matcha-zh-en", threads: int = 2) -> sherpa_onnx.OfflineTts:
    with _inside(M / TTS_DIR.get(name, "")) as at:
        return _make_tts(name, threads, at)


def _make_tts(name: str, threads: int, at) -> sherpa_onnx.OfflineTts:
    if name in ("kokoro", "kokoro-int8"):
        d, f = ("kokoro-multi-lang-v1_1", "model.onnx") if name == "kokoro" else ("kokoro-int8-multi-lang-v1_1", "model.int8.onnx")
        model = sherpa_onnx.OfflineTtsModelConfig(
            kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                model=_p(d, f),
                voices=_p(d, "voices.bin"),
                tokens=_p(d, "tokens.txt"),
                data_dir=_p(d, "espeak-ng-data"),
                dict_dir=_p(d, "dict"),
                lexicon=_p(d, "lexicon-us-en.txt") + "," + _p(d, "lexicon-zh.txt"),
            ),
            num_threads=threads,
        )
    elif name == "melo":
        d = "vits-melo-tts-zh_en"
        model = sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=_p(d, "model.onnx"),  # 包里的 model.int8.onnx 是 git-lfs 指针，不可用
                lexicon=_p(d, "lexicon.txt"),
                tokens=_p(d, "tokens.txt"),
                dict_dir=_p(d, "dict"),
            ),
            num_threads=threads,
        )
    elif name == "matcha-zh-en":
        d = "matcha-icefall-zh-en"
        lex = _p(d, "lexicon.txt")
        en_lex = where.en_lexicon()
        if en_lex.is_file():
            lex = lex + "," + str(en_lex)
            if NAMES_LEXICON.is_file():  # Kaggle、Microsoft 这些词典里没有的名字：不补上会被直接跳过不念
                lex = lex + "," + str(NAMES_LEXICON)
        return warmcopy.load(lambda acoustic: sherpa_onnx.OfflineTts(_tts_config(sherpa_onnx.OfflineTtsModelConfig(
            matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                acoustic_model=acoustic,
                vocoder=_p("vocos-16khz-univ.onnx"),
                lexicon=lex,
                tokens=_p(d, "tokens.txt"),
                data_dir=_p(d, "espeak-ng-data") and at("espeak-ng-data"),
            ),
            num_threads=threads,
            provider=_cpu(),
        ), d, at)), _p(d, "model-steps-3.onnx"))
    elif name == "matcha":
        d = "matcha-icefall-zh-baker"
        model = sherpa_onnx.OfflineTtsModelConfig(
            matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                acoustic_model=_p(d, "model-steps-3.onnx"),
                vocoder=_p("vocos-22khz-univ.onnx"),
                lexicon=_p(d, "lexicon.txt"),
                tokens=_p(d, "tokens.txt"),
                dict_dir=_p(d, "dict"),
            ),
            num_threads=threads,
        )
    else:
        raise ValueError(name)
    return sherpa_onnx.OfflineTts(_tts_config(model, d, at))


def _tts_config(model, d: str, at) -> sherpa_onnx.OfflineTtsConfig:
    return sherpa_onnx.OfflineTtsConfig(model=model, rule_fsts=_fsts(d, at), max_num_sentences=1)


# kokoro v1.1 中文女声 zf_001 的 sid（见模型包说明，默认取一个中文音色）
_K = int(os.environ.get("AV_KOKORO_SID", "50"))
DEFAULT_SID = {"kokoro": _K, "kokoro-int8": _K, "melo": 0, "matcha": 0, "matcha-zh-en": 0}
