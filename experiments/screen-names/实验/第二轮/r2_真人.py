"""小规模真人核对：AISHELL-1（OpenSLR 33，Apache-2.0）的 dev/test 录音 + AISHELL-NER（Apache-2.0）标出的人名。
用法：r2_真人.py pick ner夹 lexicon tokens 输出.json ｜ r2_真人.py run k/n 考题.json 音频夹 输出夹"""
import json, random, re, sys
from pathlib import Path
import 近音


def pick(ner, lex, tok, out):
    one, word = 近音.load(lex); vocab = {ln.split(" ")[0] for ln in open(tok, encoding="utf-8")}; rnd = random.Random(20261226); U = []
    for part in ("dev", "test"):
        for ln in open(Path(ner) / f"aishell_ner_transcript.{part}.txt", encoding="utf-8"):
            uid, _, s = ln.strip().partition(" "); names = re.findall(r"\[([^\[\]]+)\]", s)
            names = [n for n in names if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", n) and all("\u2581" + c in vocab and c in one for c in n)]
            if names: U.append((uid, part, re.sub(r"[\[\]<>()\s]", "", s), names[0]))
    pool = sorted({n for *_, n in U}); chars = sorted({c for n in pool for c in n}); P = lambda n: 近音.read(n, one); rnd.shuffle(U); cnt, items = {}, []
    for uid, part, text, t in U:
        if cnt.get(t, 0) >= 5: continue                # 一个名字最多 5 句，免得几个名人说了算
        want = 1 + len(items) % 3; d = None             # 三档差别轮着来
        for _ in range(4000):
            i = rnd.randrange(len(t)); c = rnd.choice(chars); w = t[:i] + c + t[i + 1:]
            if c != t[i] and w not in text and 近音.level(P(t), P(w)) == want: d = w; break
        if not d: continue
        fill = []
        for w in rnd.sample(pool, len(pool)):
            if w in text or w in (t, d) or len(set(w) & set(t)) > 1 or any(近音.level(P(w), P(o)) is not None for o in (t, d)): continue
            fill.append(w)
            if len(fill) == 20: break
        at = rnd.randrange(20); cnt[t] = cnt.get(t, 0) + 1
        items.append(dict(item=len(items), uid=uid, part=part, spk=uid[6:11], text=text, target=t, decoy=d, level=("", "1只差声调", "2口音易混", "3差一个音")[want],
                          ctx={"无关": fill, "帮忙": [*fill[:at], t, *fill[at + 1:]], "误导": [*fill[:at], d, *fill[at + 1:]]}))
    json.dump(dict(items=items), open(out, "w", encoding="utf-8"), ensure_ascii=False); print(len(U), "句有人名，用", len(items), "句，", len(cnt), "个名字，", len({i["spk"] for i in items}), "位说话人")


def run(kn, qf, wav, out):
    import numpy as np, soundfile as sf
    import r2_跑 as R
    k, n = map(int, kn.split("/")); Path(out).mkdir(parents=True, exist_ok=True); asr = R.make_asr(1); have = {f.stem: f for f in Path(wav).rglob("*.wav")}
    with open(Path(out) / f"real_{k:03d}.jsonl", "w", encoding="utf-8") as g:
        for q in json.load(open(qf, encoding="utf-8"))["items"]:
            if q["item"] % n != k: continue
            if q["uid"] not in have: print("缺", q["uid"]); continue
            x, sr = sf.read(have[q["uid"]], dtype="float32"); assert sr == 16000
            r = {c: R.listen(asr, x, w) for c, w in (("全无", None), ("没有", ()), *((c, q["ctx"][c]) for c in ("无关", "帮忙", "误导")))}
            g.write(json.dumps(dict(item=q["item"], uid=q["uid"], part=q["part"], spk=q["spk"], target=q["target"], decoy=q["decoy"], level=q["level"], sec=round(len(x) / 16000, 2), r=r), ensure_ascii=False) + "\n")


if __name__ == "__main__":
    pick(*sys.argv[2:6]) if sys.argv[1] == "pick" else run(*sys.argv[2:6])
