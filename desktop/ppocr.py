"""Linux 上认屏幕的字：百度的 PP-OCRv6 小模型，本机运行、不联网。

两步：先在图上找哪儿有字（det），再把每一行剪下来认（rec）。跑模型用的是语音识别包里已经带着的 ONNX Runtime，
从它的 C 接口直接调（ctypes），不多装任何东西；前后要做的缩放、连块、解码都用 numpy 写。

由 ocr.py 另起一个低优先级的小进程来跑：再怎么出错也碰不到语音服务，闲着时整个关掉，内存就都还了。
一行一问：“宽 高 灰度图（base64）” → {"lines": [[[字, 左, 上, 右, 下], …], …]}，跟 Windows 那边一模一样。
"""
from __future__ import annotations

import base64
import collections
import ctypes
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import numpy as np

Box = Tuple[int, int, int, int]
DET, REC, WORDS = "ppocrv6-tiny-det.onnx", "ppocrv6-tiny-rec.onnx", "ppocrv6-tiny-rec.yml"
MEAN, STD = np.array([0.485, 0.456, 0.406], np.float32), np.array([0.229, 0.224, 0.225], np.float32)
INK, SCORE, GROW = 0.2, 0.4, 1.4      # 找字的三个数照模型自带的说明（inference.yml）
SURE = 0.5            # 一行平均把握不到一半：多半是图标、花纹，不算字
HIGH, STEP = 48, 8    # 认字的模型要 48 像素高，每 8 像素宽出一个答案
BIG, SMALL = 4_000_000, 400_000      # 比这大的先缩小一半再找字；比这小的不值得记住上次的
BAND, EXTRA = 256, 48  # 一次找这么高的一段；上下各多带这么多
TWIN = "内內"
KEEP = 600            # 记住最近认过的这么多行：屏幕上多数行没变，不用重认


def ready(folder: Path) -> bool:
    """模型下齐了没有。下的时候先叫别的名字，核对过才改成这几个，所以有就是好的。"""
    return all((folder / n).is_file() for n in (DET, REC, WORDS))


# ---------------------------------------------------------------- 跑模型

def library() -> Path:
    """识别库自带的那份 ONNX Runtime。只找位置，不载入识别库。"""
    spec = importlib.util.find_spec("sherpa_onnx")
    folder = Path(spec.origin).parent / "lib"
    return next(p for p in sorted(folder.iterdir()) if p.name.startswith(("onnxruntime.dll", "libonnxruntime.dylib", "libonnxruntime.so")))


class Net:
    """一个模型：一张图进去，一个数组出来。编号是 ONNX Runtime C 接口表里的位置，官方只增不改。"""
    _api = _env = None

    def __init__(self, path: Path, threads: int):
        if Net._api is None:
            lib = ctypes.CDLL(str(library()))
            lib.OrtGetApiBase.restype = ctypes.POINTER(ctypes.c_void_p)
            api = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_uint32)(lib.OrtGetApiBase()[0])(14)
            if not api:
                raise RuntimeError("识别库的版本对不上")
            Net._api, Net._env = ctypes.cast(api, ctypes.POINTER(ctypes.c_void_p)), ctypes.c_void_p()
            self._call(3, 3, b"ocr", ctypes.byref(Net._env))      # CreateEnv
        opt, self.ses, self.mem, pool = (ctypes.c_void_p() for _ in range(4))
        self._call(10, ctypes.byref(opt))      # CreateSessionOptions
        self._call(23, opt, 99)                # SetSessionGraphOptimizationLevel：全开
        self._call(24, opt, threads)           # SetIntraOpNumThreads
        self._call(25, opt, 1)                 # SetInterOpNumThreads
        self._call(17, opt)                    # DisableMemPattern：图的大小每次不同
        self._call(130, opt, b"session.intra_op.allow_spinning", b"0")      # 算完就歇，不空转占着核
        self._call(7, Net._env, os.fsencode(path) if os.name != "nt" else str(path), opt, ctypes.byref(self.ses))      # CreateSession
        self._free(100, opt)
        self._call(69, 1, 0, ctypes.byref(self.mem))      # CreateCpuMemoryInfo
        self._call(78, ctypes.byref(pool))     # GetAllocatorWithDefaultOptions
        self.names = []
        for i in (36, 37):      # SessionGetInputName / SessionGetOutputName
            name = ctypes.c_void_p()
            self._call(i, self.ses, ctypes.c_void_p(0), pool, ctypes.byref(name))
            self.names.append(ctypes.string_at(name))      # 一共两小段，不还了

    def _call(self, i: int, *args) -> None:
        kinds = [ctypes.c_int if isinstance(a, int) else ctypes.c_wchar_p if isinstance(a, str) else ctypes.c_char_p if isinstance(a, bytes) else ctypes.c_void_p for a in args]
        bad = ctypes.CFUNCTYPE(ctypes.c_void_p, *kinds)(self._api[i])(*args)
        if bad:
            why = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p)(self._api[2])(bad).decode("utf-8", "replace")
            self._free(93, ctypes.c_void_p(bad))
            raise RuntimeError(why)

    def _free(self, i: int, what) -> None:
        ctypes.CFUNCTYPE(None, ctypes.c_void_p)(self._api[i])(what)

    def __call__(self, x: np.ndarray) -> np.ndarray:
        x = np.ascontiguousarray(x, np.float32)
        shape, given, out = (ctypes.c_int64 * x.ndim)(*x.shape), ctypes.c_void_p(), ctypes.c_void_p()
        n = ctypes.c_void_p      # 这几个参数是 64 位的数，借指针的样子传
        self._call(49, self.mem, x.ctypes.data_as(ctypes.c_void_p), n(x.nbytes), shape, n(x.ndim), 1, ctypes.byref(given))      # CreateTensorWithDataAsOrtValue
        try:
            one = lambda s: (ctypes.c_char_p * 1)(s)      # noqa: E731
            self._call(9, self.ses, None, one(self.names[0]), (ctypes.c_void_p * 1)(given.value), n(1), one(self.names[1]), n(1), ctypes.byref(out))      # Run
            info, dims, data = ctypes.c_void_p(), ctypes.c_size_t(), ctypes.c_void_p()
            self._call(65, out, ctypes.byref(info))      # GetTensorTypeAndShape
            self._call(61, info, ctypes.byref(dims))
            size = (ctypes.c_int64 * dims.value)()
            self._call(62, info, size, n(dims.value))
            self._free(99, info)
            self._call(51, out, ctypes.byref(data))      # GetTensorMutableData
            return np.ctypeslib.as_array(ctypes.cast(data, ctypes.POINTER(ctypes.c_float)), tuple(size)).copy()
        finally:
            self._free(96, given)
            if out:
                self._free(96, out)


# ---------------------------------------------------------------- 找字

def blobs(p: np.ndarray, ink: float = INK) -> List[Tuple[Box, float]]:
    """概率图上连在一起的一块块：[(外框, 平均把握)]。先按行切成一段段，上下碰着的并成一块。"""
    h, w = p.shape
    d = np.diff(np.pad(p > ink, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    row, s = np.nonzero(d == 1)
    e = np.nonzero(d == -1)[1]
    n = len(row)
    if not n:
        return []
    key = row * (w + 2)
    lo, hi = np.searchsorted(key + e, key + w + 2 + s, "right"), np.searchsorted(key + s, key + w + 2 + e, "left")      # 下一行里跟它碰着的是哪几段
    many = np.maximum(0, hi - lo)
    a = np.repeat(np.arange(n), many)
    b = np.arange(len(a)) - np.repeat(np.cumsum(many) - many, many) + np.repeat(lo, many)
    mine = np.arange(n)
    while True:
        m = np.minimum(mine[a], mine[b])
        new = mine.copy()
        np.minimum.at(new, mine[a], m)
        np.minimum.at(new, mine[b], m)
        new = new[new]
        if (new == mine).all():
            break
        mine = new
    _, at = np.unique(mine, return_inverse=True)
    k = at.max() + 1
    box = np.stack([np.full(k, w), np.full(k, h), np.zeros(k, int), np.zeros(k, int)], 1)
    np.minimum.at(box[:, 0], at, s)
    np.minimum.at(box[:, 1], at, row)
    np.maximum.at(box[:, 2], at, e)
    np.maximum.at(box[:, 3], at, row + 1)
    run = np.concatenate([[0.0], np.cumsum(p, dtype=np.float64)])
    total = np.bincount(at, run[row * w + e] - run[row * w + s])
    return [(tuple(int(v) for v in q), float(t)) for q, t in zip(box, total / np.bincount(at, e - s))]


def spots(p: np.ndarray, shape: Tuple[int, int]) -> List[Box]:
    """哪儿有字。模型只标出每行字的芯子，照它的比例往外放回原来大小。"""
    h, w = shape
    out = []
    for (l, t, r, b), sure in blobs(p):
        a, c = r - l, b - t
        if sure < SCORE or min(a, c) < 3:
            continue
        g = a * c * GROW / (2 * (a + c))
        out.append((max(0, int(l - g)), max(0, int(t - g)), min(w, int(r + g + 1)), min(h, int(b + g + 1))))
    return sorted((q for q in out if q[2] - q[0] >= 4 and q[3] - q[1] >= 6), key=lambda q: (q[1], q[0]))


# ---------------------------------------------------------------- 认字

def resize(g: np.ndarray, high: int, wide: int) -> np.ndarray:
    """双线性缩放。缩小一半以上时先按块平均，免得丢笔画。"""
    k = int(g.shape[0] / high)
    if k > 1:
        h, w = g.shape[0] // k * k, max(k, g.shape[1] // k * k)
        g = np.pad(g, ((0, 0), (0, max(0, w - g.shape[1]))), "edge")[:h, :w].reshape(h // k, k, w // k, k).mean((1, 3))
    g = g.astype(np.float32)
    for axis, n in ((0, high), (1, wide)):
        size = g.shape[axis]
        at = np.clip((np.arange(n, dtype=np.float32) + 0.5) * size / n - 0.5, 0, size - 1)
        i = at.astype(int)
        j, f = np.minimum(i + 1, size - 1), at - i
        f = f[:, None] if axis == 0 else f
        g = g.take(i, axis) * (1 - f) + g.take(j, axis) * f
    return g


def decode(p: np.ndarray, words: Sequence[str]) -> Tuple[List[Tuple[str, float]], float]:
    """一行的答案 → ([(字, 中心在第几步)], 平均把握)。同一个字连着几步算一个，空的不算。"""
    best = p.argmax(1)
    if TWIN[0] in words and TWIN[1] in words:      # “内”和繁体的“內”小字几乎一个样，拿不准就算简体
        plain, old = map(words.index, TWIN)
        best[(best == old) & (p[:, plain] > 0.05)] = plain
    edge = np.flatnonzero(np.diff(best, prepend=-1))
    got, sure = [], []
    for a, b in zip(edge, [*edge[1:], len(best)]):
        c = int(best[a])
        if c and c < len(words):
            peak = p[a:b, c]
            got.append((words[c], float((np.arange(a, b) * peak).sum() / peak.sum()) + 0.5))
            sure.append(float(peak.max()))
    return got, float(np.mean(sure)) if sure else 0.0


def place(crop: np.ndarray, got: Sequence[Tuple[str, float]], step: float) -> List[Tuple[str, Box]]:
    """每个字在这一行图里的准确位置：两个字中间最空的那一竖就是分界，再收到有笔画的地方。step：一步是几个像素。"""
    h, w = crop.shape
    g = crop.astype(np.int16)
    ink = np.abs(g - np.median(np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])))      # 四边一圈是底色
    ink = ink > max(16, int(ink.max()) // 3)
    rows, col = np.flatnonzero(ink.any(1)), ink.sum(0)
    if not len(rows):
        return []
    top, low = int(rows[0]), int(rows[-1]) + 1
    at = [min(w - 1.0, c * step) for _, c in got]
    cut = [0]
    for a, b in zip(at, at[1:]):
        mid, reach = (a + b) / 2, max(1.0, (b - a) * 0.35)
        l, r = max(cut[-1], int(mid - reach)), min(w, int(mid + reach) + 1)
        if r <= l:
            cut.append(min(w, max(cut[-1], int(mid))))
            continue
        span = np.arange(l, r)
        cut.append(int(span[np.argmin(col[l:r] + np.abs(span - mid) / (reach + 1))]))
    cut.append(w)
    out = []
    for (c, _), x, l, r in zip(got, at, cut, cut[1:]):
        if c.isspace():
            continue
        l, r = max(l, int(x - h * 0.75)), min(r, int(x + h * 0.75) + 1)
        xs = np.flatnonzero(col[l:r])
        out.append((c, (l + int(xs[0]), top, l + int(xs[-1]) + 1, low) if len(xs) else (int(x) - 1, top, int(x) + 1, low)))
    return out


def join(chars: Sequence[Tuple[str, Box]], got: Sequence[Tuple[str, float]]) -> List[Tuple[str, Box]]:
    """英文和数字连着的并成一个词，中文一个字一个；跟另外两个系统给的一样。"""
    out: List[Tuple[str, Box]] = []
    it, glue = iter(chars), False
    for c, _ in got:
        if c.isspace():
            glue = False
            continue
        _, b = next(it)
        if glue and c.isascii():
            t, q = out[-1]
            out[-1] = (t + c, (q[0], min(q[1], b[1]), b[2], max(q[3], b[3])))
        else:
            out.append((c, b))
        glue = c.isascii()
    return out


def read_words(path: Path) -> List[str]:
    """模型自带说明里的字表：第 0 个是“空”，最后一个是空格。"""
    text, words = path.read_text("utf-8").split("character_dict:\n", 1)[1], [""]
    for ln in text.split("\n"):
        ln = ln.lstrip(" ") if ln.lstrip(" ").startswith("- ") else ""
        if ln:
            v = ln[2:]
            if v[:1] == "'" and v[-1:] == "'" and len(v) > 2:
                v = v[1:-1].replace("''", "'")
            elif v[:1] == '"' and v[-1:] == '"' and len(v) > 2:
                v = json.loads(v)
            words.append(v)
    return words + [" "]


def _touch(a: Box, b: Box, room: int = 0) -> bool:
    return a[0] < b[2] + room and b[0] < a[2] + room and a[1] < b[3] + room and b[1] < a[3] + room


class Reader:
    def __init__(self, folder: Path, threads: int = 2, batch: int = 1, names: Sequence[str] = (DET, REC, WORDS), band: int = BAND):
        self.words = read_words(folder / names[2])
        self.det, self.rec, self.batch = Net(folder / names[0], threads), Net(folder / names[1], threads), batch
        self.band = band
        self.seen: "collections.OrderedDict[bytes, list]" = collections.OrderedDict()
        self.last: Tuple[np.ndarray, List[Box]] = (np.zeros((0, 0), np.uint8), [])
        self.spent: Dict[str, float] = {}

    def find(self, gray: np.ndarray, half: bool = False) -> List[Box]:
        """哪儿有字。half：先缩小一半再找，两倍大小的屏幕上一样准，快四倍。"""
        if half and min(gray.shape) >= 64:
            h, w = gray.shape[0] // 2 * 2, gray.shape[1] // 2 * 2
            g = gray[:h, :w].astype(np.uint16)
            return [(2 * l, 2 * t, 2 * r, 2 * b) for l, t, r, b in self.find((g[::2, ::2] + g[1::2, ::2] + g[::2, 1::2] + g[1::2, 1::2] + 2 >> 2).astype(np.uint8))]
        h, w = gray.shape
        p, top = np.empty((h, w), np.float32), 0
        while top < h:      # 一段一段地找，用的内存少一大半；上下各多带一点，接缝上的字照样整个看得到
            low = min(h, top + self.band) if h - top - self.band > EXTRA else h
            a, b = max(0, top - EXTRA), min(h, low + EXTRA)
            x = np.pad(gray[a:b], ((0, (a - b) % 32), (0, -w % 32)), "edge").astype(np.float32) / 255
            p[top:low] = self.det(((x[..., None] - MEAN) / STD).transpose(2, 0, 1)[None])[0, 0][top - a:low - a, :w]
            top = low
        return spots(p, (h, w))

    def look(self, gray: np.ndarray) -> List[Box]:
        """整屏的只重新找变了的那一块（弹出个菜单、打了几个字），别处照上次的。"""
        half, (old, boxes) = gray.size > BIG, self.last
        if gray.size < SMALL:
            return self.find(gray)
        if old.shape == gray.shape:
            diff = old != gray
            rows, cols = np.flatnonzero(diff.any(1)), np.flatnonzero(diff.any(0))
            if not len(rows):
                return boxes
            area = int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1
            near = None
            while near is None or near != area:      # 碰着的那几行整行都算进来，不从字中间切开
                near = area
                for b in boxes:
                    if _touch(area, b, 8):
                        area = min(area[0], b[0]), min(area[1], b[1]), max(area[2], b[2]), max(area[3], b[3])
            l, t, r, b = max(0, area[0] - 24), max(0, area[1] - 24), min(gray.shape[1], area[2] + 24), min(gray.shape[0], area[3] + 24)
            if (r - l) * (b - t) < 0.5 * gray.size:
                new = [(x0 + l, y0 + t, x1 + l, y1 + t) for x0, y0, x1, y1 in self.find(gray[t:b, l:r], half)]
                mine = lambda q: area[0] <= (q[0] + q[2]) / 2 <= area[2] and area[1] <= (q[1] + q[3]) / 2 <= area[3]      # noqa: E731 边上露出来的半截是别的行，照旧
                boxes = sorted([q for q in boxes if not _touch(q, area, 8)] + [q for q in new if mine(q)], key=lambda q: (q[1], q[0]))
                self.last = gray, boxes
                return boxes
        self.last = gray, self.find(gray, half)
        return self.last[1]

    def read(self, gray: np.ndarray) -> List[List[Tuple[str, Box]]]:
        t0 = time.perf_counter()
        boxes = self.look(gray)
        t1 = time.perf_counter()
        got: Dict[int, list] = {}
        todo, net = [], 0.0
        for i, (l, t, r, b) in enumerate(boxes):
            crop = gray[t:b, l:r]
            key = b"%d %d " % crop.shape + crop.tobytes()
            if key in self.seen:
                self.seen.move_to_end(key)
                got[i] = self.seen[key]
            else:
                todo.append((max(16, round((r - l) * HIGH / (b - t))), i, key, crop))
        todo.sort(key=lambda q: q[0])
        for at in range(0, len(todo), self.batch):
            part = todo[at:at + self.batch]
            wide = -(-part[-1][0] // STEP) * STEP
            x = np.zeros((len(part), 1, HIGH, wide), np.float32)
            for k, (w, _, _, crop) in enumerate(part):
                x[k, 0, :, :w] = resize(crop, HIGH, w) / 127.5 - 1
            t2 = time.perf_counter()
            p = self.rec(np.repeat(x, 3, 1))
            net += time.perf_counter() - t2
            for k, (w, i, key, crop) in enumerate(part):
                chars, sure = decode(p[k], self.words)
                got[i] = join(place(crop, chars, crop.shape[1] / w * wide / p.shape[1]), chars) if sure >= SURE else []
                self.seen[key] = got[i]
        while len(self.seen) > KEEP:
            self.seen.popitem(last=False)
        self.spent = {"det": t1 - t0, "rec": time.perf_counter() - t1, "net": net, "lines": len(boxes), "new": len(todo)}
        return [[(c, (l + a, t + b, l + d, t + e)) for c, (a, b, d, e) in got[i]] for i, (l, t, _, _) in enumerate(boxes) if got[i]]


def serve(folder: Path) -> None:
    def say(what: dict) -> None:
        sys.stdout.write(json.dumps(what, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    try:
        reader = Reader(folder)
    except Exception as e:  # noqa: BLE001
        print(repr(e), file=sys.stderr, flush=True)
        return say({"ready": False})
    say({"ready": True})
    for raw in sys.stdin.buffer:
        if raw.strip() == b"quit":
            break
        try:
            w, h, data = raw.split(b" ", 2)
            gray = np.frombuffer(base64.b64decode(data), np.uint8).reshape(int(h), int(w))
            say({"lines": [[[c, *b] for c, b in ln] for ln in reader.read(gray)]})
        except Exception as e:  # noqa: BLE001
            print(repr(e), file=sys.stderr, flush=True)
            say({"error": True})


if __name__ == "__main__":
    if os.name == "posix":
        try:
            os.nice(5)
        except OSError:      # 已经是最低的了
            pass
    sys.stdout.reconfigure(encoding="utf-8")
    serve(Path(sys.argv[1]))
