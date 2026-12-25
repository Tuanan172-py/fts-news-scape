import sqlite3,pickle,json,time
t=time.time()
c=sqlite3.connect("file:C:/data/news-scape/monocle.db?mode=ro",uri=True,timeout=10)
q=lambda s,*a:c.execute(s,a).fetchall()
A=q("select url_title_hash,title,source_domain,published_at,fetched_at,content_text,symbols,url from articles where fetched_at>='2026-12-07'")
print(len(A),time.time()-t)
ids={a[0] for a in A}
CM=q("select article_id,cluster_id,role,method,score,evidence,decided_at from cluster_members")
SC=q("select * from story_clusters")
AG={r[0]:r[1] for r in q("select article_id,output_json from agent_outputs where dod_pass=1 and created_at>='2026-12-07'") if r[0] in ids}
L1={r[0]:(r[1],r[2]) for r in q("select article_id,output_json,l1_source from l1_outputs where created_at>='2026-12-07'") if r[0] in ids}
meta=q("select url_title_hash,title,source_domain,published_at,fetched_at,substr(content_text,1,200) from articles where url_title_hash in (select article_id from cluster_members where cluster_id in (select cluster_id from story_clusters where n_members>=5))")
pickle.dump((A,CM,SC,AG,L1,meta),open("d.pkl","wb"));print(len(AG),len(L1),time.time()-t)
k=next(iter(AG)); print(AG[k][:2500]); print(L1.get(k,('',''))[0][:1500])
