import csv,pickle,sys
from collections import Counter
R=pickle.load(open(sys.argv[1],'rb')); T={(r['clip'],r['system'],r['ctx']):r for r in csv.DictReader(open(sys.argv[2],encoding='utf-8-sig'))}
M={(r['clip'],r['system'],r['ctx']):r for r in R}
print('rows mine',len(M),'theirs',len(T),'same keys',set(M)==set(T))
d=Counter(); ex={}
for k in set(M)&set(T):
    a,b=M[k],T[k]
    for n,x,y in (('res',a['res'],b['result']),('name',a['name'],b['name']),('on',int(a['on']),int(b['onscreen'])),('agree',int(a['agree']),int(b['agree']))):
        if x!=y: d[n,k[1]]+=1; ex.setdefault(n,[]).append((k,a['raw'],a['text'],b['text'],x,y))
    for n,x,y in (('lo',a['lo'],b['r_min']),('me',a['me'],b['r_mean']),('lo0',a['lo0'],b['a_min']),('sim',a['sim'],b['sim'])):
        if abs(x-float(y))>2e-3: d[n,k[1]]+=1; ex.setdefault(n,[]).append((k,a['raw'],a['text'],x,y,a['lenchg']))
print(d)
for n,v in ex.items(): print(n,len(v)); [print('   ',x) for x in v[:8]]
