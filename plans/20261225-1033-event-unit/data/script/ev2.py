import pickle,os,math
from collections import defaultdict,Counter
key,w,seeds=pickle.load(open("key.pkl","rb")); D,J,S,ts,P=pickle.load(open("w.pkl","rb")); A0,CM,*_=pickle.load(open("d.pkl","rb")); W=pickle.load(open("p2.pkl","rb"))
cl={r[0]:r[1] for r in CM}
rd=lambda f:{l.split("\t")[0]:l.rstrip("\n").split("\t")[1:] for l in open(f,encoding="utf-8-sig") if l.strip()}
A,B=rd("lab_A.tsv"),rd("lab_B.tsv"); m=lambda x:x in "CRE"
gold={k:m(A[k][0]) and m(B[k][0]) for k,*_ in key}; dis={k for k,*_ in key if m(A[k][0])!=m(B[k][0])}
sim={}
for s,i,j,_ in P: sim[(i,j)]=sim[(j,i)]=s
strat=dict((k,st) for k,(i,st) in enumerate(seeds)); ns=Counter(strat.values()); wt={s:w[s]/ns[s] for s in w}
def wil(k,n,z=1.96):
  if not n: return(0,0)
  p=k/n;d=1+z*z/n;c=p+z*z/2/n;r=z*math.sqrt(p*(1-p)/n+z*z/4/n/n);return((c-r)/d,(c+r)/d)
def ev(name,pred,keys):
  tp=fp=fn=0; sev=[]; g=defaultdict(list)
  for k,i,j,st in keys:
    p=pred(k,i,j); y=gold[k]; tp+=p and y; fp+=p and not y; fn+=(not p) and y; g[int(k[:2])].append((p,y))
    if p and not y: sev.append((k,A[k][0]+B[k][0]))
  sd={int(k[0][:2]) for k in keys}; bp=br=tw=0
  for s in sd:
    q=g[s]; c=1+sum(p for p,_ in q); h=1+sum(y for _,y in q); o=1+sum(p and y for p,y in q); x=wt[strat[s]]; bp+=x*o/c; br+=x*o/h; tw+=x
  l,u=wil(tp,tp+fp); l2,u2=wil(tp,tp+fn)
  print(f"{name:22} P={tp/max(tp+fp,1):.3f} [{l:.2f}-{u:.2f}] R={tp/max(tp+fn,1):.3f} [{l2:.2f}-{u2:.2f}] tp{tp} fp{fp} fn{fn} | B3 P={bp/tw:.3f} R={br/tw:.3f} | N/T gộp {sum('N' in x or 'T' in x for _,x in sev)}",end=""); print("  ",sev[:9])
p1=lambda k,i,j:cl.get(D[i][0],0)==cl.get(D[j][0],1)
dev=[k for k in key if int(k[0][:2])%2==0]; tst=[k for k in key if int(k[0][:2])%2]
sets=[("DEV",dev),("TEST",tst),("TẤT CẢ",key),("BỎ CẶP LỆCH",[k for k in key if k[0] not in dis])]
P3=rd("lab_P3.tsv") if os.path.exists("lab_P3.tsv") else None
if P3: print("P3 thiếu",[k for k,*_ in key if k not in P3])
U=lambda t:(lambda k,i,j:W[t][i]==W[t][j] or p1(k,i,j))
for n,ks in sets:
  print("\n##",n,len(ks)); ev("P1",p1,ks)
  for t,x in W.items(): ev(f"P2 {t}",lambda k,i,j:x[i]==x[j],ks)
  ev("P1 hoặc P2 .4",U(.4),ks); ev("P1 hoặc P2 .45",U(.45),ks)
  if P3:
    ev("P3 mọi cặp",lambda k,i,j:m(P3[k][0]),ks)
    ev("P3 lọc cos>=.3",lambda k,i,j:m(P3[k][0]) and (sim.get((i,j),0)>=.3 or p1(k,i,j)),ks)
    ev("P3 lọc, tin cậy>=2",lambda k,i,j:m(P3[k][0]) and int(P3[k][1])>=2 and (sim.get((i,j),0)>=.3 or p1(k,i,j)),ks)
    H=lambda k,i,j:p1(k,i,j) or (m(P3[k][0]) and int(P3[k][1])>=2 and sim.get((i,j),0)>=.3)
    [ev(f"P1 hoac (P2 {t} va P3)",(lambda t:lambda k,i,j:p1(k,i,j) or (W[t][i]==W[t][j] and m(P3[k][0]) and int(P3[k][1])>=2))(t),ks) for t in (.35,.4)]
    ev("P3 lọc, tin cậy 3",lambda k,i,j:m(P3[k][0]) and int(P3[k][1])>=3 and (sim.get((i,j),0)>=.3 or p1(k,i,j)),ks)
print("vàng dưới cos .3:",sum(gold[k] and sim.get((i,j),0)<.3 for k,i,j,_ in key),"/",sum(gold.values()))
c3=[p for p in P if p[0]>=.3]; print("cặp cos>=.3/tuần",len(c3),"bài",len({x for p in c3 for x in p[1:3]}))
