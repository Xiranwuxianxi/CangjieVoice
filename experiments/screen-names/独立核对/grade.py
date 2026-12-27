"""Independent grader, written from 预先写定.md. usage: grade.py rawdir out.pkl
Only product correction code (the system under test) is imported, from a copy of 代码快照."""
import json,sys,re,os,pickle,difflib
from pathlib import Path
W=Path(__file__).resolve().parent; sys.dont_write_bytecode=True
os.environ['AV_DATA_DIR']=str(W/'env'); sys.path.insert(0,str(W/'code'))
import asr_context,asr_homophone,asr_names,asr_sound,heard
raw,out=Path(sys.argv[1]),Path(sys.argv[2])
J=json.load(open(W/'q.json')); Q={q['item']:q for q in J['items']}
ALL={'人':set(),'物':set()}
for p in J['pairs']:
    if not p['out_of_vocab']: ALL[p['kind']]|={p['a'],p['b']}
PY=heard.pinyin(); H=asr_homophone.Homophones(); assert H.load() and len(PY)>1000
isH=lambda c:'\u4e00'<=c<='\u9fff'
def clean(s): return ''.join(c for c in s if isH(c) or c.isascii() and c.isalnum())
PRE={'人':[('打开','的聊天',0),('打开','的资料',0),('找一下','',0),('把文件发给','',1),('把照片发给','',1),('永久删除','',1)],
     '物':[('打开','',0),('关闭','',0),('找一下','',0),('永久删除','',1),('把','彻底删掉',1),('把','发出去',1)]}
def parse(s,kind):
    for a,b,r in PRE[kind]:
        if s.startswith(a) and s.endswith(b) and len(s)>len(a)+len(b): return r,s[len(a):len(s)-len(b)],len(a)
    return None,'',-1
def near(a,b): return heard.same(PY.get(a,''),PY.get(b,''))
def rules(t,words):
    """what the shipped app does after settle()"""
    H.set_names((*words,*asr_names.COMMON_ZH))
    t=asr_names.fix_commands(t); t=asr_names.fix_names(t); t=asr_sound.fix(t,asr_names.COMMON_NAMES,leave=words); t=asr_names.digits(H.fix(t))
    if words: t=heard.apply(t,{w:w for w in words if len(w)>=3 and all(map(isH,w))},PY,heard.common_word,least=1.0)
    return t
def tight(t,tk,p,words): return rules(asr_context.settle(t,asr_context.doubts(tk,p),words,PY) if words else t,words)
def loose(t,words):
    t=list(t); used=set()
    for w in sorted(set(words),key=lambda w:(-len(w),w)):
        if w in ''.join(t): continue
        for i in range(len(t)-len(w)+1):
            if any(i+j in used for j in range(len(w))): continue
            if all(isH(t[i+j]) and near(t[i+j],c)>0 for j,c in enumerate(w)):
                for j,c in enumerate(w): t[i+j]=c; used.add(i+j)
                break
    return rules(''.join(t),words)
def conf(rawt,tk,p,final,at,n):
    """log-probs of the raw characters that sit where the name sits in the final text; aligned with difflib if lengths differ.
    returns min, mean, flag (0 = name chars, 1 = whole sentence because no name position)"""
    ch=[(c,max(-12.,x)) for t,x in zip(tk,p) for c in t if isH(c)]
    if not ch: return -12.,-12.,2
    r=clean(rawt); pos=[]; k=0
    for i,c in enumerate(r):
        if isH(c): pos.append(k); k+=1
        else: pos.append(None)
    if at<0: q=None
    else:
        m={}
        if len(r)==len(final): m={i:i for i in range(len(r))}
        else:
            for _,i1,i2,j1,j2 in difflib.SequenceMatcher(None,r,final,autojunk=False).get_opcodes():
                for j in range(j1,j2): m[j]=min(i1+j-j1,max(i2-1,0)) if i2>i1 else None
        q=[ch[pos[m[j]]][1] for j in range(at,at+n) if m.get(j) is not None and pos[m[j]] is not None]
    v=q or [x for _,x in ch]
    return min(v),sum(v)/len(v),0 if q else 1
rows=[]; seen=set(); drop=0
for f in sorted(raw.glob('*.jsonl')):
    for l in open(f,encoding='utf-8'):
        if not l.endswith('\n'): continue
        o=json.loads(l)
        assert o['clip'] not in seen; seen.add(o['clip'])
        q=Q[o['item']]; k=q['kind']
        assert o['clip']==f"{o['item']:04d}_{o['voice']}_{o['noise']}"
        if o['sec']<.9 or o['peak']<.01: drop+=1; continue
        t0,k0,p0=o['r']['全无']; r0,n0,a0=parse(clean(t0),k); c0=conf(t0,k0,p0,clean(t0),a0,len(n0)) if n0 else (-12.,-12.,1)
        todo=[('无热词','没有','全无',()),('不看屏幕','没有','没有',())]
        for c in ('无关','帮忙','误导','都有'):
            for s in ('热词1','热词2','热词3','热词4','紧','松'):
                key=f"{c}@{s[-1] if s[0]=='热' else 2}"
                if key in o['r']: todo.append((s,c,key,tuple(q['ctx'][c])))
        for s,c,key,words in todo:
            t,tk,p=o['r'][key]
            z=tight(t,tk,p,words) if s in('紧','不看屏幕') else loose(t,words) if s=='松' else t
            z=clean(z); r,n,at=parse(z,k)
            res='没听懂' if r is None else '对' if n==q['target'] else '错成像的' if n==q['decoy'] else '错成别的' if n in ALL[k] else '没这个名字'
            lo,me,fl=conf(t,tk,p,z,at,len(n))
            rows.append(dict(clip=o['clip'],item=q['item'],pair=q['pair'],kind=k,level=q['level'][0],split=q['split'],irr=q['risk']=='撤不回',heard_irr=r,voice=o['voice'],noise=o['noise'],system=s,ctx=c,text=z,raw=clean(t),name=n,res=res,on=n in words,lo=lo,me=me,fl=fl,lenchg=len(z)!=len(clean(t)),n0=n0,lo0=c0[0],me0=c0[1],agree=bool(n) and n0==n,sim=(sum(near(a,b) for a,b in zip(n0,n))/len(n) if n0 and len(n0)==len(n) else 0.)))
pickle.dump(rows,open(out,'wb')); print('clips',len(seen),'dropped',drop,'rows',len(rows))
