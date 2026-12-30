"""Independent grading, written only from 预先写定-第二轮.md and the raw data."""
import json, glob, unicodedata, os
B = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
E = os.path.join(B, '实验')
FLOOR = -12.0
OK, DECOY, OTHER, NONE = 0, 1, 2, 3

def lines(p):
    with open(p, encoding='utf-8') as f:
        return [json.loads(x) for x in f if x.strip()]

def bare(s):
    """drop punctuation, symbols and blanks"""
    return ''.join(c for c in s if unicodedata.category(c)[0] not in 'PZSC')

def questions(p):
    q = json.load(open(p, encoding='utf-8'))
    pairs = {x['pair']: x for x in q['pairs']}
    known = {}
    for x in q['pairs']:
        known.setdefault(x['kind'], set()).update((x['a'], x['b']))
    tpls = {}
    for i in q['items']:
        tpls.setdefault(i['kind'], set()).add(i['tpl'])
    return pairs, {i['item']: i for i in q['items']}, known, tpls

def slot(text, tpl):
    pre, post = (bare(x) for x in tpl.split('{}'))
    if len(text) > len(pre) + len(post) and text.startswith(pre) and text.endswith(post):
        return len(pre), len(text) - len(post)
    return None

def heard(final, item, known, tpls=None):
    """(name, start, end) or None. tpls given => accept any template of the kind."""
    t = bare(final)
    for tpl in [item['tpl']] + sorted((tpls or {}).get(item['kind'], ())):
        s = slot(t, tpl)
        if s and t[s[0]:s[1]] in known[item['kind']]:
            return t[s[0]:s[1]], s[0], s[1]
    return None

def verdict(name, item):
    if name is None: return NONE
    return OK if name == item['target'] else DECOY if name == item['decoy'] else OTHER

STAT = {'aligned': 0, 'fallback': 0}
def confidence(rec, h):
    raw, toks, lps, final = rec[:4]
    chars = []                       # one log-prob per bare character of the raw text
    for t, lp in zip(toks, lps):
        chars += [lp] * len(bare(t))
    if len(chars) == len(bare(raw)) == len(bare(final)):
        STAT['aligned'] += 1
        v = min(chars[h[1]:h[2]])
    else:
        STAT['fallback'] += 1
        v = min(lps) if lps else FLOOR
    return max(FLOOR, v)
