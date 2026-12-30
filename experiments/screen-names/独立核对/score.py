"""Independent scorer from 预先写定.md on my own graded rows. usage: score.py rows.pkl"""
import pickle,sys
import numpy as np
R=pickle.load(open(sys.argv[1],'rb')); g=np.random.default_rng(99); B=4000
A={k:np.array([r[k] for r in R]) for k in R[0]}
S6=['热词1','热词2','热词3','热词4','紧','松']; C3=['无关','帮忙','误导']
DS=A['level']!='0'; TE=A['split']=='test'; DV=~TE; IR=A['irr']
OK=A['res']=='对'; LK=A['res']=='错成像的'; OT=A['res']=='错成别的'; WR=LK|OT; FD=OK|WR
print('PARTIAL?' if len(set(A['clip']))<5148 else 'FULL','clips',len(set(A['clip'])),'items',len(set(A['item'])),'pairs',len(set(A['pair'])),'test pairs',len(set(A['pair'][TE])),'test non-homophone pairs',len(set(A['pair'][TE&DS])))
def cl(m,*num,w=None):
    """cluster bootstrap by pair with multinomial counts; returns point & samples of sum(num)/sum(w)"""
    w=np.ones(m.sum()) if w is None else w
    u,ix=np.unique(A['pair'][m],return_inverse=True); D=np.bincount(ix,w); N=[np.bincount(ix,n*w) for n in num]
    cnt=g.multinomial(len(u),np.ones(len(u))/len(u),size=B); d=cnt@D
    return [(n.sum()/D.sum(),(cnt@n)/d) for n in N]
q=lambda x:np.percentile(x,[2.5,97.5])
f=lambda x:f"{100*x:.1f}"
def diff(m,hit):
    """paired by clip: hit(误导)-hit(无关). one row per clip"""
    a=m&(A['ctx']=='误导'); b=m&(A['ctx']=='无关'); assert (A['clip'][a]==A['clip'][b]).all()
    u,ix=np.unique(A['pair'][a],return_inverse=True); d=hit[a].astype(float)-hit[b]
    D=np.bincount(ix); N=np.bincount(ix,d); cnt=g.multinomial(len(u),np.ones(len(u))/len(u),size=B); bs=(cnt@N)/(cnt@D)
    e=N/D; t=e.mean()/(e.std(ddof=1)/len(e)**.5)
    return hit[b].mean(),hit[a].mean(),d.mean(),q(bs),max(2*min((bs<=0).mean(),(bs>=0).mean()),1/B),t,len(u),int((N>0).sum()),int((N<0).sum())
print('\n[rates, test, %]  对/像/别/没名/没懂')
for nm,mm in (('读音不同',DS),('同音',~DS)):
    for s in ['无热词','不看屏幕']+S6:
        for c in (['没有'] if s in('无热词','不看屏幕') else C3):
            m=mm&TE&(A['system']==s)&(A['ctx']==c); print(' ',nm,s,c,' '.join(f((A['res'][m]==k).mean()) for k in ('对','错成像的','错成别的','没这个名字','没听懂')),m.sum())
print('\n[H1a] 误导-无关 错成像的'); H=[]
for nm,mm in (('读音不同',DS),('同音',~DS)):
    for s in S6:
        x=diff(mm&TE&(A['system']==s),LK); H.append((x[4],s)) if nm=='读音不同' else 0
        print(' ',nm,s,f(x[0]),'->',f(x[1]),'diff',f(x[2]),'CI',f(x[3][0]),f(x[3][1]),'pair-level t %.1f'%x[5],f'pairs {x[6]} up {x[7]} down {x[8]}')
H.sort(); r=0
for i,(p,s) in enumerate(H): r=max(r,min(1,p*(6-i))); print('  Holm',s,round(r,4),end=';')
print('\n[H1a by level] test')
for s in ('热词2','紧','松'):
    for lv in '0123':
        x=diff(TE&(A['system']==s)&(A['level']==lv),LK); print(' ',s,lv,f(x[0]),'->',f(x[1]),'diff',f(x[2]),'CI',f(x[3][0]),f(x[3][1]),'pairs',x[6])
print('[H1a by voice]',{(s,v):f(diff(TE&DS&(A['system']==s)&(A['voice']==v),LK)[2]) for s in('热词2','紧') for v in np.unique(A['voice'])})
print('\n[H1b] confidently wrong; line=10th pct of dev 无关 correct')
A['merged']=A['me']+2.0*A['on']
for col in ('lo','merged'):
    for s in S6:
        t=np.percentile(A[col][DV&DS&(A['system']==s)&(A['ctx']=='无关')&OK],10); x=diff(DS&TE&(A['system']==s),LK&(A[col]>=t)); print(' ',col,s,'line %.2f'%t,f(x[0]),'->',f(x[1]),'diff',f(x[2]),'CI',f(x[3][0]),f(x[3][1]))
print('\n[H1b paired] same clip, change in confidence 无关→ctx; all | only where 无关 was 对 | only where raw text (name span) identical in both')
ix={(a,b,c):i for i,(a,b,c) in enumerate(zip(A['clip'],A['system'],A['ctx']))}
def pch(I,Z,col):
    d=A[col][I]-A[col][Z]; u,k=np.unique(A['pair'][I],return_inverse=True); D=np.bincount(k); N=np.bincount(k,d); cnt=g.multinomial(len(u),np.ones(len(u))/len(u),size=B); b=(cnt@N)/np.maximum(cnt@D,1e-9)
    return f"{d.mean():+.2f} [{q(b)[0]:+.2f},{q(b)[1]:+.2f}] up {100*(d>0).mean():.0f}% n={len(d)}"
for s in S6:
    for nm,c,sel in (('misled','误导',LK),('helped','帮忙',OK)):
        I=np.where(DS&TE&(A['system']==s)&(A['ctx']==c)&sel)[0]; Z=np.array([ix[A['clip'][i],s,'无关'] for i in I]); bad=(~sel)[Z] if nm=='misled' else ~OK[Z]; I,Z=I[bad],Z[bad]
        o=[pch(I,Z,'lo')]
        k=OK[Z] if nm=='misled' else FD[Z]
        if k.sum()>9: o.append(pch(I[k],Z[k],'lo'))
        k=A['raw'][I]==A['raw'][Z]; o.append(pch(I[k],Z[k],'lo') if k.sum()>9 else f'n={k.sum()}')
        o.append(f"无关 no name span {100*(A['fl'][Z]>0).mean():.0f}%")
        print(' ',s,nm,' | '.join(o))
    I=np.where(DS&TE&(A['system']==s)&(A['ctx']=='帮忙')&OK)[0]; Z=np.array([ix[A['clip'][i],s,'无关'] for i in I]); k=OK[Z]&(A['raw'][I]==A['raw'][Z]); print('   placebo: right in both, same raw text',pch(I[k],Z[k],'lo'))
def lr(X,y,w,l2):
    mu=np.average(X,axis=0,weights=w); sd=np.sqrt(np.average((X-mu)**2,axis=0,weights=w))+1e-9; Z=np.c_[np.ones(len(X)),(X-mu)/sd]; b=np.zeros(Z.shape[1]); w=w/w.mean(); P=l2*np.eye(len(b)); P[0,0]=0
    for _ in range(100):
        p=1/(1+np.exp(-np.clip(Z@b,-30,30))); st=np.linalg.solve(Z.T@(Z*(w*p*(1-p))[:,None])+P,Z.T@(w*(y-p))-P@b); b+=st
        if abs(st).max()<1e-9: break
    return lambda X:np.c_[np.ones(len(X)),(X-mu)/sd]@b
FE={'合并':['lo','me','on'],'分开':['lo0','me0','agree','sim','on'],'合并+agree':['lo','me','on','agree'],'合并+agree+sim':['lo','me','on','agree','sim'],'分开-agree-sim':['lo0','me0','on'],'只有agree':['agree'],'两遍都用':['lo','me','lo0','me0','agree','sim','on'],'分开-把握':['agree','sim','on']}
def h2(s,mix,l2=1.0,bad=WR,fnd=FD,rates=(.1,.2,.3,.5),mm=DS,show=FE):
    base=mm&IR&(A['system']==s)&np.isin(A['ctx'],C3)&fnd; W=np.array([mix.get(c,0) for c in A['ctx']],float); d,t=base&DV,base&TE
    X=lambda n,m:np.stack([A[c][m].astype(float) for c in FE[n]],1); y=(~bad).astype(float); e=bad[t].astype(float)
    print(f'  {s} {mix} l2={l2}: dev {d.sum()} ({int(bad[d].sum())} wrong) test {t.sum()} ({int(e.sum())} wrong), pairs',len(set(A["pair"][t])),'base err',f(np.average(e,weights=W[t])))
    F={n:lr(X(n,d),y[d],W[d],l2) for n in show}
    def cut(sc,w,r): o=np.argsort(sc,kind='stable'); return sc[o][min(np.searchsorted(np.cumsum(w[o])/w.sum(),r),len(o)-1)]
    for r in rates:
        act={n:F[n](X(n,t))>cut(F[n](X(n,d)),W[d],r) for n in show}; ex={n:F[n](X(n,t))>cut(F[n](X(n,t)),W[t],r) for n in show}
        out=[]
        for n in show:
            res=cl(t,e*act[n],(~act[n]).astype(float),w=W[t]); out.append(f"{n}: ask {f(res[1][0])} err {f(res[0][0])}")
        print(f'   r={r}','; '.join(out))
        for n in show:
            if n=='合并': continue
            a=cl(t,e*(act[n].astype(float)-act['合并']),w=W[t])[0]; b=cl(t,e*(ex[n].astype(float)-ex['合并']),w=W[t])[0]; print(f"      {n}-合并: {f(a[0])} [{f(q(a[1])[0])},{f(q(a[1])[1])}]  exact-rate {f(b[0])} [{f(q(b[1])[0])},{f(q(b[1])[1])}]")
print('\n[H2 primary] 紧, equal mix'); E={'无关':1,'帮忙':1,'误导':1}
main={k:FE[k] for k in ('合并','分开')}
h2('紧',E,show=main); h2('紧',E,l2=1e-3,rates=(.2,),show=main)
print('[H2 ablation]'); h2('紧',E,rates=(.2,.3))
print('[H2 错成别的 not acted on]'); h2('紧',E,bad=LK,fnd=OK|LK,rates=(.2,),show=main)
h2('松',E,rates=(.2,),show=main); h2('热词4',E,rates=(.2,),show=main); h2('紧',{'无关':35,'帮忙':60,'误导':5},rates=(.2,),show=main)
m=DS&TE&IR&(A['system']=='紧')&np.isin(A['ctx'],C3)
print('\n[command type] found but heard as other risk class:',{s:(int((FD&(A['system']==s)&(A['heard_irr']!=A['irr'].astype(int))).sum()),int((FD&(A['system']==s)).sum())) for s in S6})
print('[reached grader without a matching name] 紧 irreversible test',f((~FD[m]).mean()),'错成别的 rows',int(OT[m].sum()))
print('[name span missing -> whole sentence conf]',f((A['fl']>0).mean()),'length changed',f(A['lenchg'].mean()))
