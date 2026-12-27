import pickle,zlib,numpy as np
from collections import defaultdict
R=pickle.load(open('mine_partial.pkl','rb')); d=defaultdict(list); d2=defaultdict(list)
for r in R:
    if r['system']=='无热词' and r['noise']=='静':
        g=np.random.default_rng(zlib.crc32(f"{r['item']}|{r['voice']}".encode())); sp=int(g.integers(3)); pi=(0.92,1.0,1.09)[int(g.integers(3))]
        d[r['voice'],sp].append(r['res'] !='没听懂' and r['res']!='没这个名字'); d2[r['voice'],pi].append(r['res'] in('对','错成像的'))
        d[r['voice'],sp,'cmd'].append(r['res']!='没听懂')
for x in (d,d2): print({k:(round(float(np.mean(v)),2),len(v)) for k,v in sorted(x.items(),key=str)})
