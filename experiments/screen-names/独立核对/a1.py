import json,sys,wave,hashlib,collections as c,re
import numpy as np
from pathlib import Path
W=Path(sys.argv[0]).parent; A=Path(sys.argv[1])
J=json.load(open(W/'q.json')); Q={q['item']:q for q in J['items']}; P=J['pairs']
print('pairs',len(P),'items',len(Q)); good=[p for p in P if not p['out_of_vocab']]
print(c.Counter((p['split'],p['level']) for p in good)); print('oov',[p for p in P if p['out_of_vocab']])
n=c.defaultdict(list)
for p in good:
    for w in (p['a'],p['b']): n[w].append((p['pair'],p['split'],p['level']))
print('names in >1 pair',{k:v for k,v in n.items() if len(v)>1})
t=c.Counter(q['text'] for q in Q.values()); print('dup texts',{k:v for k,v in t.items() if v>1})
bad=c.Counter()
for q in Q.values():
    x=q['ctx']
    bad['tgt in 无关']+=q['target'] in x['无关']; bad['decoy in 无关']+=q['decoy'] in x['无关']; bad['tgt in 误导']+=q['target'] in x['误导']; bad['decoy in 帮忙']+=q['decoy'] in x['帮忙']
    bad['tgt not in 帮忙']+=q['target'] not in x['帮忙']; bad['decoy not in 误导']+=q['decoy'] not in x['误导']
    for k in x: bad['len',k,len(x[k])]+=1; bad['dupes in list']+=len(set(x[k]))<len(x[k])
    bad['无关/误导 differ in !=1']+=len(set(x['无关'])^set(x['误导']))!=2
    bad['decoy substring']+=q['decoy'] in q['target'] or q['target'] in q['decoy']
print(bad)
print('templates',c.Counter((q['kind'],q['tpl']) for q in Q.values()))
sys.path.insert(0,str(W/'code')); sys.dont_write_bytecode=True
import asr_names as an
print('names in COMMON',[w for w in n if w in an.COMMON_ZH], 'COMMON sharing 2+ chars', [(w,k) for w in n for k in an.COMMON_ZH if any(w[i:i+2] in k for i in range(len(w)-1))][:20])
R=[]
for f in sorted((W/'raw').glob('*.jsonl')):
    for l in open(f): 
        try: R.append(json.loads(l))
        except Exception as e: print('BAD LINE',f.name,e)
print('clips',len(R),'unique',len({r['clip'] for r in R}),'items',len({r['item'] for r in R}),'complete items',sum(v==9 for v in c.Counter(r['item'] for r in R).values()))
print(c.Counter((r['voice'],r['noise']) for r in R)); print('keys',c.Counter(tuple(r['r']) for r in R).most_common(3))
print('sec<.9',[ (r['clip'],r['sec']) for r in R if r['sec']<.9][:10],'peak<.01',sum(r['peak']<.01 for r in R),'sec min/max',min(r['sec'] for r in R),max(r['sec'] for r in R))
print('empty text by key',c.Counter(k for r in R for k,v in r['r'].items() if not v[0]))
print('len mismatch',sum(len(v[1])!=len(v[2]) for r in R for v in r['r'].values()),'max prob',max(max(v[2],default=-9) for r in R for v in r['r'].values()))
print('text!=tokens',sum(''.join(v[1]).replace(' ','')!=v[0].replace(' ','') for r in R for v in r['r'].values()))
# audio
fs=sorted(A.glob('*.wav')); h=c.defaultdict(list); dur=[];q0=[]
for f in fs:
    with wave.open(str(f)) as w: b=w.readframes(w.getnframes()); sr=w.getframerate()
    h[hashlib.md5(b).hexdigest()].append(f.stem); x=np.frombuffer(b,'<i2')/32768; dur.append(len(x)/sr)
    if np.abs(x).max()<.05 or len(x)/sr<.9: q0.append((f.stem,round(len(x)/sr,2),round(float(np.abs(x).max()),3)))
print('wavs',len(fs),'min/max dur',min(dur),max(dur),'short/quiet',q0[:20],len(q0))
dd=[v for v in h.values() if len(v)>1]; print('identical audio groups',len(dd),dd[:12]); print('identical groups across different target', sum(len({Q[int(s[:4])]['target'] for s in g})>1 for g in dd))
print(c.Counter(Q[int(g[0][:4])]['level'] for g in dd))
