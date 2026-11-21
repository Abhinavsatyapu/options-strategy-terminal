import sys, json, statistics as st
from datetime import date
sys.path.insert(0,'/home/claude/pdfsrc'); from records import R
def d(s): return date.fromisoformat(s)
def classify(r):
    C=[l for l in r['legs'] if l[0]=='C']; P=[l for l in r['legs'] if l[0]=='P']
    lc=[l for l in C if l[2]>0][0]; sc=[l for l in C if l[2]<0][0]
    lp=[l for l in P if l[2]>0][0]; sp=[l for l in P if l[2]<0][0]
    bull = lc[1] < sc[1]   # long lower call => bull call debit
    return lc,sc,lp,sp,bull
def payoff(r,S):
    v=0
    for t,k,q,p in r['legs']:
        intr=max(S-k,0) if t=='C' else max(k-S,0)
        if p is None: return None
        v+=q*(intr-p)
    return v
def tol(a,b,t): return a is not None and b is not None and abs(a-b)<=t
out=dict(fut=[0,0],net=[0,0],upE=[0,0],dnE=[0,0],apy=[0,0],ratio=[0,0])
rows=[]
for r in R:
    if r['page']==71: continue
    lc,sc,lp,sp,bull=classify(r)
    S0=r['fute']
    # futures pnl
    for a,b in ((r['upF'],r['futq']*r['up']),(r['dnF'],-r['futq']*r['dn'])):
        out['fut'][1]+=1; out['fut'][0]+=tol(a,b,1.5)
    # net = opt + fut + mml
    for o,f,e in ((r['upT'],r['upF'],r['eUT']),(r['dnT'],r['dnF'],r['eDT']),(r['upE'],r['upF'],r['eUE']),(r['dnE'],r['dnF'],r['eDE'])):
        if None in (o,f,e): continue
        out['net'][1]+=1; out['net'][0]+=tol(o+f+r['mml'],e,1.5)
    # expiry option P&L at short strikes
    pu=payoff(r,sc[1]); pd=payoff(r,sp[1])
    if pu is not None:
        out['upE'][1]+=1; out['upE'][0]+=tol(pu,r['upE'],60)
        out['dnE'][1]+=1; out['dnE'][0]+=tol(pd,r['dnE'],60)
    # APY
    if r.get('apy') and r.get('inv') and r.get('end'):
        days=max((d(r['end'])-d(r['date'])).days,1)
        apy=(r['booked']+r['mmpl'])/r['inv']*365/days*100
        out['apy'][1]+=1; out['apy'][0]+=tol(apy,r['apy'],1.0)
    deb_q=abs(lc[2]) if bull else abs(lp[2]); cr_q=abs(sp[2]) if bull else abs(sc[2])
    out['ratio'][1]+=1; out['ratio'][0]+= (cr_q==2*deb_q)
    Fbal_today=(r['dnT']-r['upT'])/(r['up']+r['dn']) if r['upT'] is not None else None
    Fbal_exp=(r['dnE']-r['upE'])/(r['up']+r['dn'])
    deb_long = lc[1] if bull else lp[1]; deb_short= sc[1] if bull else sp[1]
    cr_short = sp[1] if bull else sc[1]; cr_long = lp[1] if bull else lc[1]
    net_prem = None if any(l[3] is None for l in r['legs']) else -sum(l[2]*l[3] for l in r['legs'])
    rows.append(dict(page=r['page'],tkr=r['tkr'],dir='BULL' if bull else 'BEAR',S=S0,
      deb_long_off=round((deb_long-S0)/S0*100,2), deb_width=abs(deb_short-deb_long), cr_width=abs(cr_short-cr_long),
      up_vs_shortcall=round(sc[1]-(S0+r['up']),2), dn_vs_shortput=round(sp[1]-(S0-r['dn']),2),
      up_pct=round(r['up']/S0*100,2), dn_pct=round(r['dn']/S0*100,2), bd_pct=round(r['bd']/S0*100,2),
      deb_q=deb_q,cr_q=cr_q,futq=r['futq'],F_today=None if Fbal_today is None else round(Fbal_today,1),F_exp=round(Fbal_exp,1),
      net_prem=net_prem, dte=(d(r['exp'])-d(r['date'])).days, status=r['status'], direction=r.get('direction'),
      total=(r.get('booked') or 0)+(r.get('mmpl') or 0) if r.get('booked') is not None else None))
print(json.dumps({k:f"{v[0]}/{v[1]}" for k,v in out.items()}))
import csv
w=csv.DictWriter(open('/home/claude/analysis/derived.csv','w'),fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
# futures qty fit
fr=[(x['futq'],x['F_today'],x['F_exp']) for x in rows if x['F_today']]
rt=[q/ft for q,ft,fe in fr]; re=[q/fe for q,ft,fe in fr if fe]
print('futq/F_today median %.3f mean %.3f min %.2f max %.2f'%(st.median(rt),st.mean(rt),min(rt),max(rt)))
print('futq/F_exp   median %.3f mean %.3f min %.2f max %.2f'%(st.median(re),st.mean(re),min(re),max(re)))
sign=sum(1 for x in rows if (x['futq']>0)==(x['dir']=='BEAR')); print('fut opposite to debit spread direction:',sign,'/',len(rows))
for k in ('deb_long_off','up_pct','dn_pct','bd_pct','dte'):
    v=[x[k] for x in rows]; print(k,'median',st.median(v),'min',min(v),'max',max(v))
np=[x['net_prem'] for x in rows if x['net_prem'] is not None]; print('net premium (credit +) median',st.median(np),'min',min(np),'max',max(np))
cw=[x['cr_width']/x['deb_width'] for x in rows]; print('credit width / debit width median %.2f min %.2f max %.2f'%(st.median(cw),min(cw),max(cw)))
uc=[x['up_vs_shortcall'] for x in rows]; dp=[x['dn_vs_shortput'] for x in rows]
print('short call - (S+up) median',st.median(uc),' short put - (S-dn) median',st.median(dp))
