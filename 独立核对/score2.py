import sys
src=open('score.py').read(); exec(src[:src.index("print('\\n[rates, test")])
exec("FE="+src.split("\nFE=")[1].split("\n")[0]); exec("def lr"+src.split("def lr")[1].split("\nFE=")[0])
E={'无关':1,'帮忙':1,'误导':1}
A['on']=A['on'].astype(float); ix={(a,b,c):i for i,(a,b,c) in enumerate(zip(A['clip'],A['system'],A['ctx']))}
# error source for 紧/松
for s in('紧','松'):
    I=np.where(DS&TE&(A['system']==s)&(A['ctx']=='误导')&LK)[0]; I=np.array([i for i in I if not LK[ix[A['clip'][i],s,'无关']]]); h=np.array([ix[A['clip'][i],'热词2','误导'] for i in I]); t=np.percentile(A['lo'][DV&DS&(A['system']==s)&(A['ctx']=='无关')&OK],10)
    cf=A['lo'][I]>=t; print(s,'newly misled',len(I),'| recogniser itself wrote decoy',int(LK[h].sum()),'| recogniser wrote the TRUE name, rule overwrote',int(OK[h].sum()),'| other',int((~LK[h]&~OK[h]).sum()),'|| confident ones',int(cf.sum()),'of which recogniser wrote TRUE name',int((cf&OK[h]).sum()),'wrote decoy',int((cf&LK[h]).sum()))
# placebo-adjusted drop
for s in S6[:4]:
    def d(c,sel,same=False):
        I=np.where(DS&TE&(A['system']==s)&(A['ctx']==c)&sel)[0]; Z=np.array([ix[A['clip'][i],s,'无关'] for i in I]); k=OK[Z]; k&=(A['raw'][I]==A['raw'][Z]) if same else True; return (A['lo'][I]-A['lo'][Z])[k]
    a,b=d('误导',LK),d('帮忙',OK,True); print(s,'drop when misled %.2f'%a.mean(),'drop when nothing changed but name is a hotword %.2f'%b.mean(),len(a),len(b))
# H2 at exact ask rate, by voice subset
def h2(vs,s='紧',r=.2):
    v=np.isin(A['voice'],vs); base=v&DS&IR&(A['system']==s)&np.isin(A['ctx'],C3)&FD; dd,t=base&DV,base&TE; e=WR[t].astype(float); o={}
    for n in('合并','分开','合并+agree','分开-agree-sim'):
        X=lambda m:np.stack([A[c][m].astype(float) for c in FE[n]],1); F=lr(X(dd),(~WR[dd]).astype(float),np.ones(dd.sum()),1.); sc=F(X(t)); k=np.argsort(sc,kind='stable'); act=np.ones(len(sc)); act[k[:int(np.ceil(r*len(k)))]]=0; o[n]=act
    print(vs,s,'test n',t.sum(),'err',{n:f((e*o[n]).mean()) for n in o},{n:' '.join(f(z) for z in (lambda x:(x[0],*q(x[1])))(cl(t,e*(o[n]-o['合并']))[0])) for n in o if n!='合并'})
V=['matcha','Tingting','Meijia']
for vs in(V,V[1:],V[:1]): h2(vs)
h2(V,'松'); h2(V,'热词4'); h2(V,'热词2')
for vs in(V[1:],V[:1]):
    v=np.isin(A['voice'],vs)
    for s in('热词2','紧'):
        m=v&DS&TE&(A['system']==s); a=m&(A['ctx']=='误导'); b=m&(A['ctx']=='无关'); print('H1a',vs,s,f(LK[b].mean()),f(LK[a].mean()))
m=DS&TE&IR&(A['system']=='紧')&np.isin(A['ctx'],C3); print('irreversible test: must ask anyway',f((~FD[m]).mean()),'→ asking 20% of the rest = total ask',f((~FD[m]).mean()+.2*FD[m].mean()))
for v in V: print('correct, no hotwords, test non-homophone',v,{n:f(OK[DS&TE&(A['system']=='无热词')&(A['voice']==v)&(A['noise']==n)].mean()) for n in('静','5分贝','0分贝')})
