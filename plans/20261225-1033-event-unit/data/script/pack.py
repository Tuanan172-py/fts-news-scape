import pickle,json,random
from collections import defaultdict,Counter
A,CM,SC,AG,L1,meta=pickle.load(open("d.pkl","rb")); D,J,S,ts,P=pickle.load(open("w.pkl","rb"))
cl={r[0]:r[1] for r in CM}; n=len(D); nb=defaultdict(dict)
for s,i,j,c in P: nb[i][j]=s; nb[j][i]=s
by=defaultdict(list)
for i,a in enumerate(D):
  if a[0] in cl: by[cl[a[0]]].append(i)
s1=[i for i in range(n) if len(by.get(cl.get(D[i][0]),[]))>1]; s1s=set(s1)
s2=[i for i in range(n) if i not in s1s and max(nb[i].values(),default=0)>=.35]; s2s=set(s2)
s3=[i for i in range(n) if i not in s1s and i not in s2s]
random.seed(20261225); seeds=[(i,'S1') for i in random.sample(s1,22)]+[(i,'S2') for i in random.sample(s2,32)]+[(i,'S3') for i in random.sample(s3,8)]
print({'S1':len(s1),'S2':len(s2),'S3':len(s3)}); random.shuffle(seeds)
out=[];key=[]
for k,(i,st) in enumerate(seeds):
  pool=set(j for j in by.get(cl.get(D[i][0]),[]) if j!=i)
  pool|=set(sorted(nb[i],key=lambda j:-nb[i][j])[:6])
  ent=[j for j in range(n) if j!=i and abs(ts[i]-ts[j])<=96 and len(S[i]&S[j])>=2 and j not in pool]
  pool|=set(sorted(ent,key=lambda j:(-len(S[i]&S[j])/len(S[i]|S[j]),abs(ts[i]-ts[j])))[:2])
  pool=list(pool); random.shuffle(pool)
  f=lambda x:f"{str(D[x][3])[:16]} | {D[x][2]} | {D[x][1]}\n    TÓM TẮT: {J[x]['summary'][:330]}\n    ĐẦU BÀI: {' '.join((D[x][5] or '').split())[:320]}"
  out.append(f"=== MỒI {k:02d}\n  {f(i)}\n"+"\n".join(f"  -- {k:02d}-{m}\n    {f(j)}" for m,j in enumerate(pool)))
  key+= [(f"{k:02d}-{m}",i,j,st) for m,j in enumerate(pool)]
h=len(out)//2
open("pack1.txt","w",encoding="utf8").write("\n\n".join(out[:h])); open("pack2.txt","w",encoding="utf8").write("\n\n".join(out[h:]))
pickle.dump((key,{'S1':len(s1),'S2':len(s2),'S3':len(s3)},seeds),open("key.pkl","wb")); print("cặp",len(key),sum(map(len,out)))
