"""P2 nguyên mẫu: tất định trên đầu ra đã có của article-processor. Không đọc nhãn."""
import pickle,re
import numpy as np
from collections import defaultdict
D,J,S,ts,P=pickle.load(open("w.pkl","rb")); A,CM,*_=pickle.load(open("d.pkl","rb"))
cl={r[0]:r[1] for r in CM}
num=re.compile(r"\d+(?:[.,]\d+)*")
def nums(a,j):
  s={re.sub("[.,]","",x) for x in num.findall(a[1]+" "+j['summary'])}
  return {x for x in s if len(x)>=2 and not(len(x)==4 and x[:2] in('19','20'))}
N=[nums(a,j) for a,j in zip(D,J)]
norm=lambda t:re.sub(r"\s+"," ",t.lower()).strip()
date=re.compile(r"\b\d{1,2}/\d{1,2}\b|\bngày \d{1,2} \d{1,2}\b")
def series(i,j):
  a,b=norm(D[i][1]),norm(D[j][1])
  if a==b: return abs(ts[i]-ts[j])>20 and num.search(a) is None and False
  da,db=set(date.findall(a)),set(date.findall(b))
  return bool(da and db and da!=db) or (num.search(a) is not None and num.sub('#',a)==num.sub('#',b))
def edge(s,i,j,thr):
  if series(i,j): return False
  dt=abs(ts[i]-ts[j]); e=len(S[i]&S[j]); n=len(N[i]&N[j]); clash=bool(N[i] and N[j] and not n)
  if clash: return s>=thr+.2 and dt<=48
  return s>=thr and dt<=72 and (n>=2 or (n>=1 and e>=1) or (e>=1 and s>=thr+.1) or s>=thr+.15)
def cluster(thr):
  C={i:[i] for i in range(len(D))}; w={i:i for i in range(len(D))}; sim={}
  for s,i,j,_ in P: sim[(i,j)]=s
  for s,i,j,_ in sorted(P,key=lambda p:-p[0]):
    if s<thr: break
    a,b=w[i],w[j]
    if a==b or not edge(s,i,j,thr): continue
    av=np.mean([sim.get((min(x,y),max(x,y)),0) for x in C[a] for y in C[b]])   # nối trung bình, chống bắc cầu
    if av<thr*.8: continue
    C[a]+=C[b]
    for y in C.pop(b): w[y]=a
  return w
if __name__=="__main__":
  W={t:cluster(t) for t in(.35,.4,.45,.5,.55,.6)}; pickle.dump(W,open("p2.pkl","wb"))
  from collections import Counter
  for t,w in W.items():
    z=Counter(Counter(w.values()).values()); print(t,"cụm>=2",sum(v for k,v in z.items() if k>1),"lớn nhất",max(z),"bài trong cụm",sum(k*v for k,v in z.items() if k>1))
