import pickle,sys,json,re
import numpy as np
from collections import Counter,defaultdict
R=pickle.load(open('mine_partial.pkl','rb')); T=[r for r in R if r['split']=='test' and r['level']!='0']
K={(r['clip'],r['system'],r['ctx']):r for r in R}
# misled by tight: what did the recogniser itself write?
for s in ('紧','松'):
    c=Counter(); hi=0
    for r in T:
        if r['system']==s and r['ctx']=='误导' and r['res']=='错成像的':
            z=K[r['clip'],s,'无关']
            if z['res']=='错成像的': continue
            h=K[r['clip'],'热词2','误导']; c['raw = '+h['res']]+=1
            if h['res']=='对': hi+=r['lo']>=-1.73
    print(s,'misled clips by what the recogniser wrote before correction',c,'raw right and confident',hi)
print('accuracy 无热词 by voice/noise',{(v,n):round(np.mean([r['res']=='对' for r in T if r['system']=='无热词' and r['voice']==v and r['noise']==n]),2) for v in('matcha','Tingting','Meijia') for n in('静','5分贝','0分贝')})
u=[r for r in R if r['system']=='无热词' and r['res']=='没听懂']; print('not understood',Counter((r['voice'],r['noise']) for r in u)); 
Q={q['item']:q for q in json.load(open('q.json'))['items']}
print([(Q[r['item']]['text'],r['raw']) for r in u if r['noise']=='静'][:40])
c=Counter(Q[r['item']]['tpl'] for r in u); n=Counter(Q[r['item']]['tpl'] for r in R if r['system']=='无热词'); print({k:round(c[k]/n[k],2) for k in n})
z=[r for r in R if r['system']=='无热词' and r['res']=='没这个名字' and r['noise']=='静']; print(len(z),[(Q[r['item']]['target'],r['name'],r['voice']) for r in z[::12]][:50])
# homophone spelled differently share
import os; os.environ['AV_DATA_DIR']='env'; sys.path.insert(0,'code'); import heard
P=heard.pinyin(); zz=[r for r in T if r['system']=='无热词' and r['res']=='没这个名字']
sm=[len(r['name'])==len(Q[r['item']]['target']) and all(P.get(a,'')==P.get(b,'') for a,b in zip(r['name'],Q[r['item']]['target'])) for r in zz]; print('没这个名字: same toneless sound as target',np.mean(sm),len(zz))
pw=defaultdict(int)
for r in R:
    if r['system']=='无热词' and r['noise']=='静': pw[r['pair'],r['level'],r['split']]+=r['res']=='对'
print('pairs never heard right in quiet',[k for k,v in pw.items() if v==0])
sys.argv=['x','/nonexist','x']
src=open('grade.py').read().split("rows=[]; seen=set()")[0].replace("Path(__file__).resolve().parent","Path('.').resolve()"); exec(src)
bad=Counter(); ex=[]
for q in J['items']:
    for c in ('无关','帮忙','误导'):
        w=tuple(q['ctx'][c]); t=q['text']; tk=list(t); p=[-.05]*len(t)
        for s,z in (('紧',tight(t,tk,p,w)),('松',loose(t,w))):
            r,n,_=parse(clean(z),q['kind']); res='对' if n==q['target'] else '像' if n==q['decoy'] else '别'
            bad[s,c,q['level'],res]+=1
            if s=='紧' and c!='误导' and res!='对': ex.append((t,z,c))
for k in sorted(bad): print(k,bad[k])
print(ex[:10])
