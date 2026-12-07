"""Rolling event discovery using completed 15-minute bars, not daily gainers."""
import json
import math
import time
from datetime import timedelta
from .anomalies import DATA, BASE_URL, get_json, classify_session, NY
from .scan_window import window
import pandas as pd

BAR = timedelta(minutes=15)
DELAY = timedelta(minutes=20)
BATCH = 40
MAX_PAGES = 12
FEEDS = ('sip', 'boats', 'iex')


def dt(x):
    try:
        t = pd.Timestamp(x)
        return t.to_pydatetime(warn=False) if not pd.isna(t) and t.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def fetch(symbols, feed, start, end):
    all_rows = {}
    failed = []
    complete_symbols = set()
    for i in range(0, len(symbols), BATCH):
        batch = symbols[i:i+BATCH]
        params = {'symbols': ','.join(batch), 'timeframe': '15Min', 'start': start.isoformat(), 'end': end.isoformat(), 'feed': feed, 'limit': 10000, 'adjustment': 'raw'}
        token = None
        seen = set()
        try:
            for _ in range(MAX_PAGES):
                if token: params['page_token'] = token
                response = get_json(f'{BASE_URL}/v2/stocks/bars', params)
                bars = response.get('bars')
                if not isinstance(bars, dict):
                    raise RuntimeError('Unexpected bars response')
                for s, rows in bars.items():
                    if s in batch: all_rows.setdefault(s, []).extend(rows or [])
                token = response.get('next_page_token')
                if not token:
                    complete_symbols.update(batch)
                    break
                if token in seen: raise RuntimeError('Repeated pagination token')
                seen.add(token)
            else: raise RuntimeError('Pagination cap reached')
        except (RuntimeError, ValueError, TypeError) as exc:
            failed.append({'symbols':batch, 'error':str(exc)})
            if i==0 and str(exc) in ('HTTP 401','HTTP 403'):
                failed[-1]['symbols']=symbols
                break
        print(f'{feed} bars {min(i+BATCH,len(symbols))}/{len(symbols)}', flush=True)
        time.sleep(.35)
    return all_rows, complete_symbols, failed


def summarize(raw, start, end, cutoff, feed, calendar, complete=True):
    rows = {}
    for b in raw:
        try:
            t = dt(b.get('t')); c=float(b['c']); v=float(b['v']); op=float(b['o']); h=float(b['h']); low=float(b['l'])
            if t is None or t+BAR > cutoff or not all(math.isfinite(x) for x in (c,v,op,h,low)) or min(c,op,low)<=0 or h<max(c,op,low) or low>min(c,op) or v<0: continue
            session = classify_session(t, calendar)
            if session == 'CLOSED_OR_UNKNOWN' or (feed=='boats' and session!='OVERNIGHT') or (feed!='boats' and session=='OVERNIGHT'): continue
            rows[t+BAR]={'t':t+BAR,'c':c,'o':op,'h':h,'l':low,'v':v,'session':session}
        except (ValueError, TypeError, KeyError): continue
    rows=sorted(rows.values(),key=lambda x:x['t'])
    active=[r for r in rows if r['t']-BAR>=start and r['t']<=end]
    if not active: return {'status':'NO_BARS_IN_WINDOW' if complete else 'INCOMPLETE_FEED'}
    last=active[-1]; first=active[0]
    prior=[r for r in rows if r['t']<=start and start-r['t']<=BAR]
    base=prior[-1] if prior else None
    def pct(a,b): return round((a/b-1)*100,4)
    out={'status':'AVAILABLE' if complete else 'INCOMPLETE_FEED','feed':feed,'bars':len(active),'latest_price':last['c'],'latest_bar_end':last['t'].isoformat(),'latest_session':last['session'],'age_minutes':round((end-last['t']).total_seconds()/60,1),'first_bar_start':(first['t']-BAR).isoformat(),'first_observed_move_pct':pct(last['c'],first['o']),'rolling_24h_pct':pct(last['c'],base['c']) if base else None,'rolling_baseline_at':base['t'].isoformat() if base else None,'window_high':max(r['h'] for r in active),'window_low':min(r['l'] for r in active),'observed_volume':sum(r['v'] for r in active)}
    out['window_dollar_volume_estimate']=round(sum(r['c']*r['v'] for r in active),2)
    out['last_bar_dollar_volume_estimate']=round(last['c']*last['v'],2)
    # Require contiguous bars for short-horizon momentum, never bridge a market closure.
    for mins in (15,30,60,240):
        target=last['t']-timedelta(minutes=mins)
        segment=[r for r in rows if target < r['t'] <= last['t']]
        reference=next((r for r in rows if r['t']==target),None)
        contiguous=len(segment)==mins//15 and all(r['t']==target+BAR*(i+1) for i,r in enumerate(segment)) and all(r['session']==last['session'] for r in segment)
        if contiguous and target>=start:
            out[f'momentum_{mins}m_pct']=pct(last['c'],reference['c'] if reference and reference['session']==last['session'] else segment[0]['o'])
            out[f'dollar_volume_{mins}m_estimate']=round(sum(r['c']*r['v'] for r in segment),2)
    recent=[r for r in active if last['t']-timedelta(hours=1)<r['t']<=last['t']]
    previous=[r for r in active if last['t']-timedelta(hours=2)<r['t']<=last['t']-timedelta(hours=1)]
    both=previous+recent
    if len(previous)==len(recent)==4 and all(r['session']==last['session'] and r['t']==last['t']-BAR*(7-i) for i,r in enumerate(both)):
        denom=sum(r['v'] for r in previous)
        if denom>0: out['volume_last_hour_vs_previous_hour']=round(sum(r['v'] for r in recent)/denom,3)
    # Largest observed within-session move from that session's first retained open; timestamp the peak.
    peaks=[]
    for i,r in enumerate(active):
        if i==0 or r['session']!=active[i-1]['session'] or r['t']-active[i-1]['t']>BAR: session_open=r['o']; session_start=r['t']-BAR
        peaks.append((pct(r['c'],session_open),r,session_start))
    peak, row, begin=max(peaks,key=lambda x:x[0]); out.update(peak_segment_move_pct=peak,peak_at=row['t'].isoformat(),peak_session=row['session'],peak_segment_start=begin.isoformat(),peak_segment_dollar_volume_estimate=round(sum(r['c']*r['v'] for r in active if begin < r['t'] <= row['t']),2))
    return out


def choose(rows):
    good={k:v for k,v in rows.items() if v.get('status')=='AVAILABLE'}
    fresh={k:v for k,v in good.items() if v['age_minutes']<=45}
    # Prefer consolidated evidence when available; IEX is a limited-venue fallback.
    primary=fresh.get('sip') or fresh.get('boats') or fresh.get('iex')
    if primary and fresh.get('boats') and dt(fresh['boats']['latest_bar_end'])>dt(primary['latest_bar_end']) and primary['latest_session']!='OVERNIGHT': primary=fresh['boats']
    return primary or {}


def run():
    start,end=window(); settings=json.loads((DATA.parent/'config/settings.json').read_text())
    universe=json.loads((DATA/'universe.json').read_text()); symbols=sorted({r['symbol'] for r in universe['stocks']}|{'SPY'})
    try:
        days=get_json('https://paper-api.alpaca.markets/v2/calendar',{'start':(start.astimezone(NY).date()-timedelta(days=2)).isoformat(),'end':(end.astimezone(NY).date()+timedelta(days=2)).isoformat()}); calendar={r['date']:r for r in days}
    except (RuntimeError,TypeError,KeyError,ValueError): calendar=None
    results={s:{} for s in symbols}; coverage={}
    print('Rolling research window UTC:',start.isoformat(),'to',end.isoformat(),flush=True)
    for feed in FEEDS:
        cutoff=end if feed=='iex' else end-DELAY
        records,complete,fail=fetch(symbols,feed,start-BAR*2,cutoff)
        coverage[feed]={'requested':len(symbols),'complete':len(complete),'with_bars':len(records),'failed_batches':fail,'cutoff':cutoff.isoformat()}
        for s in symbols: results[s][feed]=summarize(records.get(s,[]),start,end,cutoff,feed,calendar,s in complete)
    snapshots=json.loads((DATA/'market_anomalies.json').read_text()).get('all_observations',{})
    rows=[]
    for s in symbols:
        feeds=results[s]; primary=dict(choose(feeds)); spy=results['SPY'].get(primary.get('feed'),{})
        for horizon in (15,30,60,240):
            key=f'momentum_{horizon}m_pct'
            if key in primary and key in spy and primary.get('latest_bar_end')==spy.get('latest_bar_end') and spy.get('status')=='AVAILABLE': primary[f'rs_{horizon}m_pp']=round(primary[key]-spy[key],4)
        overnight=[]; quotes=[]
        for q in snapshots.get(s,{}).values():
            t=dt(q.get('timestamp_utc'))
            if t is not None and start<=t<=end and q.get('market_session') in ('REGULAR','PRE_MARKET','AFTER_HOURS','OVERNIGHT'):
                price=q.get('price')
                if isinstance(price,(int,float)) and math.isfinite(price) and price>0:
                    quotes.append({**q,'age_at_trigger_minutes':round((end-t).total_seconds()/60,1)})
                if q.get('market_session')=='OVERNIGHT' and not q.get('reference_warning'): overnight.append(q)
        last_snapshot=max(quotes,key=lambda q:dt(q['timestamp_utc'])) if quotes else {}
        available=[q for q in feeds.values() if q.get('status')=='AVAILABLE']
        last_observed=max(available,key=lambda q:dt(q['latest_bar_end'])) if available else {}
        rows.append({'symbol':s,'feeds':feeds,'primary':primary,'last_observed':last_observed,'last_snapshot':last_snapshot,'window_overnight_snapshots':overnight})
    output={'window_start':start.isoformat(),'window_end':end.isoformat(),'calendar_status':'AVAILABLE' if calendar else 'CLOCK_ONLY','coverage':coverage,'stocks':rows,'note':'Completed 15-minute raw bars; SIP/BOATS cutoff 20 minutes before trigger; IEX limited venue. No continuous cross-feed 24h return. First observed move is not an exact 24h return. Volume ratio compares preceding hour, not historical same-clock volume. Partial or missing feeds are not zero activity.'}
    path=DATA/'intraday_intelligence.json'; tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(output,allow_nan=False,indent=2),encoding='utf-8'); tmp.replace(path)
    print('Intraday summary:',len(rows)-1,'stocks;',sum(bool(r['primary']) for r in rows if r['symbol']!='SPY'),'with recent bars;',[(k,v['complete']) for k,v in coverage.items()]); return output

if __name__=='__main__': run()
