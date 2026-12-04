import pandas as pd, numpy as np, json
from backtest_v2 import load, first_cross
spx,vix,sdex=load("SPX"),load("VIX"),load("SDEX")
x=pd.concat([sdex.close.rename("s"),vix.close.rename("v")],axis=1,join="inner").dropna()
x=x[x.index.isin(spx.index)];spx=spx[spx.index>=x.index[0]]
r=x.s/x.v;idx=spx.index
v30=first_cross(x.v,x.v>30,20);sg=first_cross(r,r<2.0,20)
rows=[];used=set()
for d in v30:
    i=idx.get_loc(d)
    cand=[s for s in sg if -10<=idx.get_loc(s)-i<=60]
    s=cand[0] if cand else None
    if s: used.add(s)
    ev=idx[i+63] if i+63<len(idx) else None
    e1=spx.open.iloc[i+1]
    row={"vix30":d.strftime("%Y-%m-%d"),"vix30_entry":round(e1,2),"sdex_sig":s.strftime("%Y-%m-%d") if s else None}
    if s:
        j=idx.get_loc(s);e2=spx.open.iloc[j+1]
        row["lag_days"]=j-i;row["entry_diff_pct"]=round((e2/e1-1)*100,2)
        end=max(i,j)+64
        if end<len(idx):
            c=spx.close.iloc[end]
            row["ret_vix30_to_end"]=round((c/e1-1)*100,2);row["ret_sdex_to_end"]=round((c/e2-1)*100,2)
        row["MAEl_vix30_63"]=round(min(spx.low.iloc[i+1:i+64].min()/e1-1,0)*100,2)
        row["MAEl_sdex_63"]=round(min(spx.low.iloc[j+1:j+64].min()/e2-1,0)*100,2)
    else:
        row["MAEl_vix30_63"]=round(min(spx.low.iloc[i+1:i+64].min()/e1-1,0)*100,2)
        row["ret_vix30_63"]=round((spx.close.iloc[i+63]/e1-1)*100,2) if i+63<len(idx) else None
    rows.append(row)
orphan=[s.strftime("%Y-%m-%d") for s in sg if s not in used]
# lag test: signal known one day later -> entry open of i+2
lag=[]
for s in sg:
    j=idx.get_loc(s)
    for L in (1,2):
        e=spx.open.iloc[j+L]
        lag.append({"sig":s.strftime("%Y-%m-%d"),"entry_day":L,"entry":round(e,2),"1M":round((spx.close.iloc[j+21]/e-1)*100,2),"3M":round((spx.close.iloc[j+63]/e-1)*100,2),"MAEl_1M":round(min(spx.low.iloc[j+L:j+22].min()/e-1,0)*100,2)})
lg=pd.DataFrame(lag)
out={"events":rows,"orphan_sdex":orphan,"lag":lg.groupby("entry_day")[["1M","3M","MAEl_1M"]].median().round(2).to_dict(),"lag_up1M":lg.groupby("entry_day")["1M"].apply(lambda z:round((z>0).mean()*100,1)).to_dict()}
json.dump(out,open("same_event.json","w"),indent=1)
for z in rows:print(z)
print("orphan",orphan);print(out["lag"],out["lag_up1M"])
