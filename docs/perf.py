import sys,statistics as st, collections
sys.path.insert(0,'/home/claude/pdfsrc'); from records import R
seen={}; 
for r in R:
    if r['status']!='CLOSED' or r.get('booked') is None: continue
    key=(r['tkr'],r['date'],r['exp'],r['futq'],tuple(l[1] for l in r['legs']))
    if key in seen and r['page']!=23: continue
    seen[key]=r
U=list(seen.values()); print('unique closed trades',len(U))
tot=[r['booked']+r['mmpl'] for r in U]; print('total pnl sum %.2f  mean %.2f  min %.2f  losers %d'%(sum(tot),st.mean(tot),min(tot),sum(t<0 for t in tot)))
print('booked<0:',sum(r['booked']<0 for r in U),' booked share of total %.0f%%'%(100*sum(r['booked'] for r in U)/sum(tot)))
from datetime import date
held=[(date.fromisoformat(r['end'])-date.fromisoformat(r['date'])).days for r in U]; print('holding days median',st.median(held),'max',max(held))
by=collections.defaultdict(list)
for r in U: by[r['tkr']].append(r['booked']+r['mmpl'])
for k,v in sorted(by.items()): print(k,len(v),round(sum(v),2))
# exp-net vs booked capture
cap=[(r['booked'])/max(r['eUE'] if r['direction']=='UPSIDE' else r['eDE'] or 1,1) for r in U if (r['eUE'] if r['direction']=='UPSIDE' else r['eDE'])]
print('booked / estimated expiry net (direction side) median %.2f'%st.median(cap))
ret=[ (r['booked']+r['mmpl'])/r['inv']*100 for r in U]; print('return on investment per trade median %.2f%%'%st.median(ret))
inv_ratio=[r['inv']/(abs(r['futq'])*r['fute']) for r in U]; print('investment / futures notional median %.2f min %.2f max %.2f'%(st.median(inv_ratio),min(inv_ratio),max(inv_ratio)))
