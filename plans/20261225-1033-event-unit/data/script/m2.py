import pickle,json,random
from collections import Counter,defaultdict
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
A,CM,SC,AG,L1,meta=pickle.load(open("d.pkl","rb"))
cl={r[0]:r[1] for r in CM}; role={r[0]:r[2] for r in CM}
D=[a for a in A if a[0] in AG and '2026-12-14'<=(a[3] or a[4])[:10]<='2026-12-20']
print("bài trong tuần",sum('2026-12-14'<=(a[3] or a[4])[:10]<='2026-12-20' for a in A),"đã phân tích",len(D)); print(Counter(a[2] for a in D))
J=[json.loads(AG[a[0]]) for a in D]
def ents(a):
  try: return {e['entity_id'] for e in json.loads(L1[a[0]][0])['entities'] if e.get('role')=='primary' and e.get('provenance')!='CODE_ONLY'}
  except Exception: return set()
S=[ents(a) for a in D]
from datetime import datetime
ts=np.array([datetime.fromisoformat(a[3] or a[4]).replace(tzinfo=None).timestamp()/3600 for a in D])
X=TfidfVectorizer(ngram_range=(1,2),min_df=2,max_df=.1,sublinear_tf=True,token_pattern=r"\w+").fit_transform([a[1]+" "+a[1]+" "+j['summary']+" "+" ".join(j['key_points']) for a,j in zip(D,J)])
K=(X@X.T).tocoo(); P=[]
for i,j,s in zip(K.row,K.col,K.data):
  if i<j and s>=.2 and abs(ts[i]-ts[j])<=96: P.append((s,i,j,cl.get(D[i][0])==cl.get(D[j][0]) and D[i][0] in cl))
pickle.dump((D,J,S,ts,P),open("w.pkl","wb"))
for lo,hi in((.2,.3),(.3,.4),(.4,.5),(.5,.6),(.6,.7),(.7,1.1)):
  q=[p for p in P if lo<=p[0]<hi]; print("cos",lo,hi,"cặp",len(q),"cùng cụm",sum(p[3] for p in q))
by=defaultdict(list)
for i,a in enumerate(D):
  if a[0] in cl: by[cl[a[0]]].append(i)
print("cụm>=2",sum(len(v)>1 for v in by.values()),"cụm",len(by))
random.seed(7)
print("\n== TRONG CỤM (candidate)");mult=[v for v in by.values() if len(v)>1 and any(role[D[i][0]]=='candidate' for i in v)]
for v in random.sample(mult,22):
  print("#");[print("  ",role[D[i][0]],str(D[i][3])[5:16],D[i][2],"|",D[i][1][:120]) for i in v[:4]]
print("\n== NGOÀI CỤM")
for lo,hi,n in((.3,.4,14),(.4,.5,16),(.5,1.1,16)):
  q=[p for p in P if lo<=p[0]<hi and not p[3]]
  for s,i,j,_ in random.sample(q,min(n,len(q))): print(f"{s:.2f} dt={abs(ts[i]-ts[j]):.0f}h [{D[i][2]}] {D[i][1][:110]}\n       [{D[j][2]}] {D[j][1][:110]}")
