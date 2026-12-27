import json,sys,re
import numpy as np
from pathlib import Path
from collections import Counter
W=Path(sys.argv[0]).parent; Q={q['item']:q for q in json.load(open(W/'q.json'))['items']}
han=lambda c:'\u4e00'<=c<='\u9fff'
ch=lambda v:[(c,p) for t,p in zip(v[1],v[2]) for c in t if han(c)]
D={s:[] for s in '1234'}; L={s:[] for s in '1234'}
for f in sorted((W/'raw').glob('*.jsonl')):
  for l in open(f):
    r=json.loads(l); q=Q[r['item']]; b=ch(r['r']['没有']); bt=''.join(c for c,_ in b)
    for s in '1234':
      for c in ('帮忙','误导'):
        a=ch(r['r'][f'{c}@{s}']); t=''.join(x for x,_ in a)
        w=q['target'] if c=='帮忙' else q['decoy']
        if t==bt and w in t:
          i=t.find(w); d=[x[1]-y[1] for x,y in zip(a,b)]; D[s].append(d[i]); L[s]+=d[i+1:i+len(w)]
for s in '1234':
  d=np.array(D[s]); print(s,len(d),'mean',d.mean().round(2),'pct',np.percentile(d,[1,5,10,25,50,75,90]).round(2),'near -s',(abs(d+int(s))<.05).mean().round(3),'zero',(abs(d)<.02).mean().round(3)); print('   hist',np.histogram(d,bins=[-15,-10,-8,-6,-5,-4,-3,-2,-1,-.5,-.02,.02,.5,15])[0]); print('   later chars mean',np.mean(L[s]).round(2),'zero',np.mean(np.abs(L[s])<.02).round(3))
