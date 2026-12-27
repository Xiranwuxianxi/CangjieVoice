import glob, sys, numpy as np, collections
from grade import *
NB = 4000
rng = np.random.default_rng(20261224)
def ci(a): return np.percentile(a, [2.5, 97.5])
def show(name, pt, bs, k=100):
    lo, hi = ci(bs)
    print(f'  {name:<46s}{pt*k:8.3f}  [{lo*k:7.3f}, {hi*k:7.3f}]')
def boot_w(n): 
    return np.vstack([np.ones(n)] + [np.bincount(rng.integers(0, n, n), minlength=n) for _ in range(NB)]).astype(float)

CTX = ['无关', '帮忙', '误导']
pairs, items, known, tpls = questions(E + '/第二轮/r2_考题.json')
clips = [r for f in sorted(glob.glob(E + '/结果-第二轮/原始/r2_*.jsonl')) for r in lines(f)]
short = [r for r in clips if r['sec'] < 0.9]; quiet = [r for r in clips if r['peak'] < 0.01]
print(f'round-two clips {len(clips)}; <0.9 s: {len(short)}; peak<0.01: {len(quiet)} (min peak {min(r["peak"] for r in clips)})')
clips = [r for r in clips if r['sec'] >= 0.9 and r['peak'] >= 0.01]
hom = lambda i: i['level'].startswith('0')

def policy_block(anytpl):
    T = tpls if anytpl else None
    S = [r for r in clips if items[r['item']]['risk'] == '撤不回' and not hom(items[r['item']])]
    pid = sorted({items[r['item']]['pair'] for r in S}); ix = {p: k for k, p in enumerate(pid)}
    n = len(S); P = np.array([ix[items[r['item']]['pair']] for r in S])
    print(f'\n##### policies; {"any template of the kind" if anytpl else "own template only"}; clips {n}, pairs {len(pid)}')
    STAT.update(aligned=0, fallback=0)
    def col(c):
        v, cf, nm = np.zeros(n, int), np.zeros(n), []
        for k, r in enumerate(S):
            it = items[r['item']]; h = heard(r['r'][c][3], it, known, T)
            nm.append(h and h[0]); v[k] = verdict(h and h[0], it)
            cf[k] = confidence(r['r'][c], h) if h else 0.
        return v, cf, np.array(nm, object)
    C = {c: col(c) for c in CTX + ['没有']}
    print('confidence alignment', STAT)
    for c in C: print('  ', c, 'ok/decoy/other/unrecognised', np.bincount(C[c][0], minlength=4))
    v0, cf0, n0 = C['没有']
    W = boot_w(len(pid))
    def groups(cf, mask):          # sorted distinct confidences
        u, inv = np.unique(cf[mask], return_inverse=True); return len(u), inv
    def remain(ng, inv, w, bad, good, k):
        """ask the k (weighted) least confident, ties shared; return wrong, right still acted on"""
        g = np.bincount(inv, w, ng); cum = np.cumsum(g); k = min(max(k, 0.), cum[-1])
        before = np.concatenate([[0.], cum[:-1]])
        keep = np.where(g > 0, 1 - np.clip((k - before) / np.where(g > 0, g, 1), 0, 1), 0)
        return (keep * np.bincount(inv, w * bad, ng)).sum(), (keep * np.bincount(inv, w * good, ng)).sum()
    for label, mix in [('1/3 each', (1/3, 1/3, 1/3)), ('误导 5%', (.475, .475, .05)), ('误导 1%', (.495, .495, .01))]:
        V = np.concatenate([C[c][0] for c in CTX]); F = np.concatenate([C[c][1] for c in CTX])
        N = np.concatenate([C[c][2] for c in CTX]); M = np.repeat(mix, n); PP = np.tile(P, 3)
        rec = V != NONE; same = rec & (N == np.tile(n0, 3)); diff = rec & ~same
        rec0 = v0 != NONE
        g3 = groups(F, rec); g4 = groups(cf0, rec0)
        res = collections.defaultdict(list)
        bad, good = ((V == DECOY) | (V == OTHER)).astype(float), (V == OK).astype(float)
        bad0, good0 = ((v0 == DECOY) | (v0 == OTHER)).astype(float), (v0 == OK).astype(float)
        for wp in W:
            w = wp[PP] * M; w0 = wp[P]; tot = w0.sum(); R = (w * rec).sum(); R0 = (w0 * rec0).sum()
            ask5 = (w * diff).sum()
            b5, c5 = (w * bad * same).sum(), (w * good * same).sum()
            b1, c1 = (w * bad).sum(), (w * good).sum(); b2, c2 = (w0 * bad0).sum(), (w0 * good0).sum()
            b3, c3 = remain(*g3, w[rec], bad[rec], good[rec], ask5)
            b4, c4 = remain(*g4, w0[rec0], bad0[rec0], good0[rec0], ask5)
            b4t, c4t = remain(*g4, w0[rec0], bad0[rec0], good0[rec0], ask5 + (tot - R) - (tot - R0))
            for k, (b, q, c, u) in {1: (b1, 0, c1, tot-R), 2: (b2, 0, c2, tot-R0), 3: (b3, ask5, c3, tot-R),
                                    4: (b4, ask5, c4, tot-R0), 5: (b5, ask5, c5, tot-R), 6: (0, R, 0, tot-R)}.items():
                res[k, 'wrong'].append(b/tot); res[k, 'question'].append(q/tot); res[k, 'question+unrecognised'].append((q+u)/tot)
                res[k, 'right direct'].append(c/tot)
            res['H1 (5-3)/recognised'].append((b5-b3)/R); res['H2 (5-4)/all, equal questions'].append((b5-b4)/tot)
            res['H2alt (5-4)/all, equal questions+unrecognised'].append((b5-b4t)/tot)
            res['5 wrong /recognised'].append(b5/R); res['3 wrong /recognised'].append(b3/R)
            res['4 wrong, alt matching'].append(b4t/tot)
        print(f'\n=== mix {label}')
        for k, x in res.items():
            if label != '1/3 each' and isinstance(k, tuple) and k[0] not in (3, 4, 5): continue
            x = np.array(x); show(k if isinstance(k, str) else f'policy {k[0]} {k[1]}', x[0], x[1:])

def h3_block(title, rows, its, kn, tp):
    """rows: list of (item, {'old': texts, 'new': texts})"""
    rows = [(its[i], t) for i, t in rows if not hom(its[i])]
    pid = sorted({i['pair'] for i, _ in rows}); ix = {p: k for k, p in enumerate(pid)}
    P = np.array([ix[i['pair']] for i, _ in rows]); W = boot_w(len(pid)); den = W @ np.bincount(P, minlength=len(pid))
    print(f'\n##### H3 {title}: clips {len(rows)}, pairs {len(pid)}')
    for T, tag in ((None, 'own template'), (tp, 'any template')):
        r = {}
        for sw in rows[0][1]:
            for c, code, nm in (('误导', DECOY, 'decoy'), ('无关', DECOY, 'decoy'), ('帮忙', OK, 'right')):
                x = np.zeros(len(rows))
                for k, (i, t) in enumerate(rows):
                    h = heard(t[sw][c], i, kn, T); x[k] = verdict(h and h[0], i) == code
                r[sw, c] = W @ np.bincount(P, x, len(pid)) / den
                show(f'{tag}: {sw} {c} {nm}', r[sw, c][0], r[sw, c][1:])
            d = r[sw, '误导'] - r[sw, '无关']; show(f'{tag}: {sw} 误导-无关 decoy', d[0], d[1:])
        if len(rows[0][1]) == 2:
            for c, nm in (('误导', 'decoy old-new'), ('帮忙', 'right old-new')):
                d = r['old', c] - r['new', c]; show(f'{tag}: {c} {nm}', d[0], d[1:])

for a in (False, True): policy_block(a)

p1, i1, k1, t1 = questions(E + '/考题/考题.json')
RP = E + '/结果-第二轮/重放/'
o, w = ({x['clip']: x['t'] for x in lines(RP + f)} for f in ('一旧.jsonl', '一新.jsonl'))
assert set(o) == set(w)
use = [c for c in o if not p1[i1[int(c[:4])]['pair']]['out_of_vocab']]
print(f'\nround-one clips {len(o)}, usable vocabulary {len(use)}')
h3_block('round-one sound', [(int(c[:4]), {'old': o[c], 'new': w[c]}) for c in use], i1, k1, t1)
new = {r['clip']: {c: v[3] for c, v in r['r'].items()} for r in clips}; ci_ = {r['clip']: r['item'] for r in clips}
if os.path.exists(RP + '二旧.jsonl'):
    X = lines(RP + '二旧.jsonl'); o2 = {x['clip']: x['t'] for x in X}
    print(f'\n二旧: lines {len(X)}, clips {len(o2)}, missing {len(set(new)-set(o2))}, extra {len(set(o2)-set(new))}')
    h3_block('round-two sound', [(ci_[c], {'old': o2[c], 'new': new[c]}) for c in new if c in o2], items, known, tpls)
else:
    print('\n二旧.jsonl ABSENT: new software only'); h3_block('round-two sound', [(ci_[c], {'new': new[c]}) for c in new], items, known, tpls)

Y = [y for f in sorted(glob.glob(E + '/结果-第二轮/真人/real_0*.jsonl')) for y in lines(f)]
names = sorted({y['target'] for y in Y}); ix = {x: k for k, x in enumerate(names)}
P = np.array([ix[y['target']] for y in Y]); W = boot_w(len(names)); den = W @ np.bincount(P, minlength=len(names))
print(f'\n##### H5 real speech: clips {len(Y)}, target names {len(names)}, speakers {len({y["spk"] for y in Y})}, <0.9 s {sum(y["sec"]<.9 for y in Y)}')
r = {}
for c in ('没有', '无关', '帮忙', '误导'):
    t = [bare(y['r'][c][3]) for y in Y]
    g = np.array([y['target'] in s for y, s in zip(Y, t)]); d = np.array([y['decoy'] in s for y, s in zip(Y, t)]) & ~g
    for nm, x in (('right', g), ('decoy', d)):
        r[c, nm] = W @ np.bincount(P, x, len(names)) / den; show(f'{c} {nm}', r[c, nm][0], r[c, nm][1:])
d = r['误导', 'decoy'] - r['无关', 'decoy']; show('H5 误导-无关 decoy', d[0], d[1:])
