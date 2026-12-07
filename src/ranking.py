"""Rank independent stock research queues. No network requests or trade execution.
Run: python -m src.ranking
"""
import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import Counter
import pandas as pd

from .india import BENCHMARK, IST, SETTINGS

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
NY = IST  # Backward-compatible alias.
LIMIT = 10
INR = SETTINGS['inr_thresholds']


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def ts(x):
    try:
        t = pd.Timestamp(x)
        return t.tz_convert('UTC') if not pd.isna(t) and t.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def read(name):
    return json.loads((DATA / name).read_text(encoding='utf-8'))


def lookup(obj):
    return {r['symbol']: r for r in obj.get('stocks', [])}


def metric(f, name):
    entry = (f.get('metrics') or {}).get(name) or {}
    return num(entry.get('value'))


def swing(p, latest):
    # Cap related signals at family level; unusual moves have no positive weight.
    weights = {'BREAKOUT': 20, 'BREAKOUT_WATCH': 12, 'MOVING_AVERAGE_RECLAIM': 20,
               'MOVING_AVERAGE_BOUNCE': 22, 'CHANNEL': 22, 'REVERSAL': 12,
               'MOMENTUM': 10, 'TREND_REVERSAL': 12, 'BUYING_PRESSURE': 10,
               'RELATIVE_STRENGTH': 8, 'TREND': 8}
    families = {}
    evidence = []
    for s in p.get('signals', []):
        cat = s.get('category')
        if cat not in weights:
            continue
        if cat == 'CHANNEL' and 'support bounce' not in s.get('name','').lower():
            continue
        family = 'MA_SETUP' if cat in {'MOVING_AVERAGE_RECLAIM','MOVING_AVERAGE_BOUNCE'} else cat
        families[family] = max(families.get(family, 0), weights[cat])
        evidence.append(s['name'])
    change = num(p.get('daily_change_pct'))
    rsi = num(p.get('rsi'))
    ext = num(latest.get('distance_sma_20_pct'))
    atr = num(p.get('atr_pct'))
    rvol = num(p.get('relative_volume'))
    penalties = []
    if change is not None and change >= 5:
        penalties.append(('Already rose at least 5% in last completed session', 15))
    if rsi is not None and rsi >= 70:
        penalties.append(('Elevated RSI', 12))
    if ext is not None and ext >= 10:
        penalties.append(('Extended above 20-day SMA', 15))
    if atr is not None and atr >= 6:
        penalties.append(('High volatility', 10))
    if rvol is not None and rvol < 0.8:
        penalties.append(('Low relative volume', 5))
    if num(latest.get('cmf_20')) is not None and num(latest.get('cmf_20')) < -0.15:
        penalties.append(('Negative money flow estimate', 8))
    setup = any(k in families for k in ('BREAKOUT','BREAKOUT_WATCH','MA_SETUP','CHANNEL','REVERSAL','TREND_REVERSAL'))
    score = max(0, min(100, sum(families.values()) - sum(v for _,v in penalties)))
    return score, setup, evidence, [k for k,_ in penalties]


def long_term(f, latest, industry, company=None):
    # Broad, transparent quality screen, not a fair-value model.
    keys = ['revenue_growth_ttm_yoy_pct','eps_growth_ttm_yoy_pct','net_margin_ttm_pct','operating_margin_ttm_pct','free_cash_flow_per_share_ttm']
    m = {k: metric(f,k) for k in keys}
    score = 0
    evidence = []
    cautions = []
    for k, weight in zip(keys, [20,15,20,15,15]):
        v = m[k]
        if v is None:
            cautions.append(k + ' unavailable')
        elif v > 0:
            score += weight
            evidence.append(f'{k}: {v:.2f}')
        else:
            cautions.append(f'{k}: {v:.2f} (nonpositive)')
    distance = num(latest.get('distance_sma_200_pct'))
    if distance is not None and -10 <= distance <= 5:
        score += 10
        evidence.append('Within -10% to +5% of SMA200; research context only')
    pe = metric(f,'pe_ttm')
    if pe is None or pe <= 0:
        cautions.append('Positive trailing P/E unavailable; valuation needs alternative methods')
    else:
        evidence.append(f'Trailing P/E {pe:.2f}; not assessed against peers')
    debt = metric(f, 'total_debt_to_equity')
    liquidity = metric(f, 'current_ratio')
    fcf = num(((f.get('financials') or {}).get('annual_free_cash_flow_estimate') or {}).get('value'))
    utility = any(w in industry.lower() for w in ['utility','utilities','electric','power'])
    if fcf is not None and fcf < 0:
        score -= 10 if utility else 20
        cautions.append('Negative annual free cash flow; assess investment capex and financing')
    if debt is not None and (debt < 0 or debt > (4 if utility else 2)):
        score -= 15
        cautions.append('High or negative debt/equity; verify capital structure')
    if liquidity is not None and liquidity < 1 and not utility:
        score -= 5
        cautions.append('Current ratio below 1; assess liquidity')
    # Indian large/mid caps trade at structurally higher multiples than US peers.
    if pe is not None and pe > 60:
        score -= 10
        cautions.append('High trailing P/E; verify growth and peer valuation')
    headlines = [str(x.get('headline','')).lower() for x in ((company or {}).get('news') or {}).get('articles', [])]
    event_risk = any(any(k in h for k in ('merger-arb','merger arb','going private','take-private','take private','acquisition agreement')) for h in headlines)
    if event_risk:
        cautions.append('Potential corporate transaction in news; independently verify deal status and capped upside')
        score -= 15
    cautions.append('Sector-specific financial health and valuation not assessed')
    # Banks, insurers, REITs etc need sector-specific frameworks.
    special = any(word in industry.lower() for word in ['bank','insurance','reit','invit','real estate','realty','financial','finance','nbfc','capital market','asset management','housing finance','investment'])
    if special:
        cautions.append('Sector requires specialized quality assessment')
    adequate = (not special and sum(v is not None for v in m.values()) >= 4 and m['net_margin_ttm_pct'] is not None and m['net_margin_ttm_pct'] > 0)
    return max(0,min(100,score)), adequate and not event_risk, evidence, cautions


def current_swing(p, latest, intraday):
    historical, setup, evidence, penalties = swing(p, latest)
    q = intraday.get('primary') or {}
    # Historical setups provide context. No current signal => watch only.
    score = historical * .45
    evidence = ['Historical setup: '+v for v in evidence]
    blockers = []
    if not q:
        return round(score,2), setup, evidence, penalties, ['No recent complete intraday bars']
    m15, m30, m60, m240 = [num(q.get(f'momentum_{n}m_pct')) for n in (15,30,60,240)]
    v = num(q.get('volume_last_hour_vs_previous_hour'))
    rs = num(q.get('rs_60m_pp'))
    # Provisional research gates, not optimized trading thresholds. A one-bar bounce is insufficient.
    # Turnover estimates are INR (bar close x volume).
    liquid30=(num(q.get('dollar_volume_30m_estimate')) or 0)>=INR['turnover_30m']
    liquid60=(num(q.get('dollar_volume_60m_estimate')) or 0)>=INR['turnover_60m']
    sustained=(m30 is not None and m30>=.4 and liquid30 and m60 is not None and m60>=.4 and liquid60)
    support=setup or (rs is not None and rs>=.25) or (v is not None and v>=1.5)
    confirmed=sustained and support
    if not sustained: penalties.append('Insufficient sustained recent momentum or turnover')
    if not support: penalties.append('No supporting setup, relative strength or volume signal')
    if m15 is not None and m15<=-.75 or m60 is not None and m60<=-.75:
        confirmed=False; penalties.append('Recent momentum weakening')
    if not confirmed: blockers.append('No confirmed developing intraday bullish momentum')
    else:
        evidence.append('Recent same-feed bullish momentum'); score+=25
        if m60 is not None and m60>=.5: score+=8
        if m30 is not None and m30>=.3: score+=5
        if rs is not None and rs>=.25: score+=8; evidence.append('Recent relative strength vs NIFTY 50')
        if v is not None and v>=1.5: score+=10; evidence.append('Volume acceleration vs previous hour')
    px = num(q.get('latest_price')); ma = num(latest.get('sma_20')); resistance = num(latest.get('prior_high_20'))
    observed_at=ts(q.get('latest_bar_end'))
    if px and ma and px/ma>=1.15: blockers.append('Current price extended above historical SMA20')
    if px and resistance and px/resistance>1.08: penalties.append('Extended above prior 20-day high'); score-=10
    snap=intraday.get('last_snapshot') or {}
    snap_time=ts(snap.get('timestamp_utc')); snap_px=num(snap.get('price'))
    if px and snap_px and observed_at is not None and snap_time is not None and snap_time>observed_at and snap_px/px-1<=-.02:
        blockers.append('Newer sampled trade materially below momentum bar; verify reversal and feed differences')
    events = intraday_events(intraday)[1]
    if any((e.get('change_pct') or 0)>=10 for e in events): blockers.append('Already surged at least 10% in observed window; avoid chasing')
    if any(e.get('change_pct',0)>=5 for e in events): score-=12; penalties.append('Already surged in 24-hour window')
    if q.get('feed')=='yahoo': penalties.append('Unofficial possibly delayed Yahoo bars; verify on NSE before entry')
    return round(max(0,min(100,score)),2), setup or confirmed, evidence, penalties, blockers


def intraday_events(row):
    """Only events observed in the anchored window. Never score a daily return."""
    events=[]
    for feed,q in (row.get('feeds') or {}).items():
        if q.get('status')!='AVAILABLE': continue
        candidates=[('WINDOW_MOVE',q.get('rolling_24h_pct'),q.get('latest_bar_end'),q.get('latest_session')),('FIRST_OBSERVED_MOVE',q.get('first_observed_move_pct'),q.get('latest_bar_end'),q.get('latest_session')),('SESSION_SEGMENT_PEAK',q.get('peak_segment_move_pct'),q.get('peak_at'),q.get('peak_session'))]
        candidates += [(f'MOMENTUM_{n}M',q.get(f'momentum_{n}m_pct'),q.get('latest_bar_end'),q.get('latest_session')) for n in (15,30,60,240)]
        qualified=[]
        for kind,change,t,session in candidates:
            change=num(change)
            thresholds={'MOMENTUM_15M':2.0,'MOMENTUM_30M':2.5,'MOMENTUM_60M':3.0,'MOMENTUM_240M':4.0}
            threshold=thresholds.get(kind,5.0)
            dollar_key=('dollar_volume_'+kind.removeprefix('MOMENTUM_').lower()+'_estimate' if kind.startswith('MOMENTUM_') else 'peak_segment_dollar_volume_estimate' if kind=='SESSION_SEGMENT_PEAK' else 'window_dollar_volume_estimate')
            liquidity=num(q.get(dollar_key)) or 0
            # INR turnover floor so thin moves in small stocks do not qualify.
            if change is not None and change>=threshold and t and liquidity>=INR['turnover_30m']:
                qualified.append({'type':kind,'timestamp':t,'session':session,'feed':feed,'change_pct':change,'recency':'IN_24H_WINDOW','points':min(65,15+change*4)})
        if qualified: events.append(max(qualified,key=lambda e:e['points']))
        v=num(q.get('volume_last_hour_vs_previous_hour')); m=num(q.get('momentum_60m_pct'))
        # Hour-over-hour acceleration is not a historical RVOL measure. Ignore routine close-hour spikes alone.
        if v is not None and v>=3 and m is not None and m>=1 and (num(q.get('dollar_volume_60m_estimate')) or 0)>=INR['volume_acceleration_60m']:
            events.append({'type':'VOLUME_ACCELERATION','timestamp':q['latest_bar_end'],'session':q.get('latest_session'),'feed':feed,'relative_volume':v,'recency':'IN_24H_WINDOW','points':min(25,8+4*v)})
    # An overnight snapshot may capture a gap relative to the previous regular close,
    # but is not a pure overnight return. The upstream file filters timestamps.
    for q in row.get('window_overnight_snapshots',[]):
        move=num(q.get('change_pct'))
        if move is not None and move>=3:
            events.append({'type':'OVERNIGHT_SNAPSHOT_VS_REGULAR_CLOSE','timestamp':q['timestamp_utc'],'session':'OVERNIGHT','feed':q.get('feed'),'change_pct':move,'reference_date':q.get('reference_date'),'recency':'IN_24H_WINDOW','points':min(55,15+move*3)})
    price=max([e['points'] for e in events if 'change_pct' in e]+[0]); volume=max([e['points'] for e in events if e['type']=='VOLUME_ACCELERATION']+[0])
    return round(min(90,price+volume),2),events


def anomaly(p, a, o, scan_time, market_date, intraday=None, start=None, end=None):
    base, events = intraday_events(intraday or {})
    if o.get('status') == 'COMPLETED' and start is not None and end is not None:
        # India: end-of-day F&O bhavcopy. Timestamp = session close; only counts inside the window.
        stamp=ts(o.get('_cutoff'))
        turnover=num(o.get('unusual_turnover_inr')) or 0
        if stamp is not None and start<=stamp<=end and o.get('unusual_volume_count') and turnover>=INR['options_turnover_unusual']:
            events.append({'type':'UNUSUAL_FNO_VOLUME','largest_observed_premium':turnover,'timestamp':stamp.isoformat(),'premium_kind':'EOD_CONTRACT_TURNOVER','recency':'IN_24H_WINDOW','points':10 if turnover<5*INR['options_turnover_unusual'] else 20,'direction':'UNKNOWN','contracts':o.get('unusual_volume_count'),'note':'Gross option turnover in contracts trading far above their recent average; not net inflow or bullish intent'})
            base+=events[-1]['points']
    return round(min(100,base),2),events


def run_ranking_engine():
    universe = read('universe.json')
    quality = read('market_data_quality.json')
    patterns = read('pattern_signals.json')
    anomalies = read('market_anomalies.json')
    options = read('options_intelligence.json')
    company = read('company_intelligence.json')
    fundamentals = read('fundamental_intelligence.json')
    market_date = quality['latest_completed_session']
    ready_symbols = set(quality['ready_symbols']) - set(quality.get('stale_symbols', [])) - set(quality.get('missing_symbols', [])) - set(quality.get('insufficient_history', []))
    if BENCHMARK not in ready_symbols:
        raise RuntimeError('Historical benchmark not eligible for analysis')
    for name,obj,key in [('patterns',patterns.get('summary',{}),'market_session'),('options',options,'completed_market_session'),('company',company,'completed_market_session'),('fundamentals',fundamentals,'completed_market_session')]:
        if obj.get(key) != market_date:
            raise RuntimeError(f'{name} is from a different market session; rerun upstream modules.')
    for name,obj in [('options',options),('company',company),('fundamentals',fundamentals)]:
        if not obj.get('scan_complete'):
            raise RuntimeError(f'{name} scan incomplete; finish it first.')
    rolling = read('intraday_intelligence.json')
    start, scan_time = ts(rolling.get('window_start')), ts(rolling.get('window_end'))
    if start is None or scan_time is None or scan_time-start!=pd.Timedelta(hours=24): raise RuntimeError('Invalid rolling window')
    for obj in (options,company):
        if obj.get('window_start') != rolling['window_start'] or obj.get('window_end') != rolling['window_end']: raise RuntimeError('Research event window mismatch; run main.py')
    intraday_lookup = lookup(rolling)
    latest_df = pd.read_csv(DATA/'latest_indicators.csv')
    latest_lookup = latest_df.set_index('symbol').to_dict('index')
    u,a,o,c,f = map(lookup,[universe,anomalies,options,company,fundamentals])
    # Enriched files must refer to the same shortlist.
    if set(o) != set(c) or set(c) != set(f):
        raise RuntimeError('Research shortlist mismatch; rerun intelligence and fundamentals.')
    queues = {k:[] for k in ['swing','unusual_activity','long_term','watchlist']}
    all_rows = []
    for p in patterns['stocks']:
        s = p['symbol']
        if s == BENCHMARK or s not in ready_symbols or s not in u:
            continue
        l = latest_lookup.get(s,{})
        if p.get('date') != market_date or str(l.get('date')) != market_date:
            continue
        fs = f.get(s,{})
        industry = str((fs.get('profile') or {}).get('industry') or u.get(s,{}).get('sector') or 'Unknown')
        verified = (c.get(s,{}).get('price_verification') or {}).get('status','NOT_CHECKED')
        recent=intraday_lookup.get(s,{})
        sw,setup,se,sp,current_blockers = current_swing(p,l,recent)
        lt,adequate,le,lp = long_term(fs,l,industry,c.get(s,{})) if fs else (None,False,[],['Fundamentals not researched'])
        op = dict(o.get(s,{})); op['_cutoff'] = options.get('historical_data_cutoff')
        an,ae = anomaly(p,a.get(s,{}),op,scan_time,market_date,recent,start,scan_time)
        change = num(p.get('daily_change_pct'))
        risks = list(p.get('risk_flags',[]))
        blockers = list(current_blockers)
        if verified in ('PRICE_MISMATCH','NOT_CHECKED'): blockers.append('Daily price verification: '+verified)
        if verified in ('UNAVAILABLE','PENDING_CURRENT_SESSION'): risks.append('Current daily source agreement not available; external price verification required before entry')
        prior_check=(c.get(s,{}).get('price_verification') or {}).get('previous_close_check',{})
        if prior_check.get('status')=='PRICE_MISMATCH': blockers.append('Previous-session independent close mismatch; investigate corporate actions or data')
        if not fs or not fs.get('metric_count'): blockers.append('Financial metrics not researched or unavailable')
        gaps=quality.get('internal_gap_counts',{}).get(s,0)
        # One or two missing Yahoo days barely move 20/50/200-day windows; more can distort them.
        if gaps>=3: blockers.append(f'{gaps} historical sessions missing; technical windows may be distorted')
        elif gaps: risks.append(f'{gaps} historical session(s) missing in Yahoo data; verify chart on NSE')
        if change is None: blockers.append('Daily context unavailable')
        rsi = num(p.get('rsi'))
        if rsi is not None and rsi >= 75: blockers.append('Historical RSI elevated')
        row = {'symbol':s,'name':(fs.get('profile') or {}).get('name') or u.get(s,{}).get('name'), 'industry':industry,'market_session':market_date,'close':num(p.get('close')),'daily_change_pct':change,'relative_volume':num(p.get('relative_volume')),'rsi':rsi,'distance_sma_200_pct':num(p.get('distance_sma_200_pct')),'price_verification':verified,'fundamentals_available':bool(fs.get('metric_count')),'swing_score':sw,'swing_evidence':se,'swing_penalties':sp,'swing_blockers':blockers,'intraday':recent,'anomaly_score':an,'anomaly_evidence':ae,'long_term_score':lt,'long_term_evidence':le,'long_term_cautions':lp,'risk_flags':risks,'catalyst_status':'UNCONFIRMED','options_status':op.get('status','NOT_RESEARCHED')}
        all_rows.append(row)
        if setup and sw >= 30 and not blockers:
            queues['swing'].append(row)
        elif setup and sw >= 25:
            queues['watchlist'].append(row)
        # A small standalone options print or routine volume change alone does not qualify.
        if an>=30 or any(e.get('type')=='UNUSUAL_FNO_VOLUME' and e.get('points',0)>=20 for e in ae):
            queues['unusual_activity'].append(row)
        if adequate and lt >= 45 and verified in ('SOURCE_AGREEMENT','UNAVAILABLE','PENDING_CURRENT_SESSION') and prior_check.get('status')!='PRICE_MISMATCH':
            queues['long_term'].append(row)
    for key,score in [('swing','swing_score'),('unusual_activity','anomaly_score'),('long_term','long_term_score')]:
        queues[key].sort(key=lambda r:(-r[score],r['symbol']))
    # Researched candidates first; unresearched setups follow and are labelled by their blockers.
    queues['watchlist'].sort(key=lambda r:(not r['fundamentals_available'],-r['swing_score'],r['symbol']))
    inst_path=DATA/'institutional_intelligence.json'
    inst=read('institutional_intelligence.json') if inst_path.exists() else {}
    coverage = {'universe_count':len(u),'ranked_count':len(all_rows),'enriched_count':len(f),'price_verified_count':sum(r['price_verification']=='SOURCE_AGREEMENT' for r in all_rows),'additional_universe_complete':universe.get('additional_coverage_complete'), 'pending_universe_profiles':universe.get('pending_profile_checks'), 'anomaly_scan_at':str(scan_time), 'window_start':rolling['window_start'], 'window_end':rolling['window_end'], 'intraday_coverage':rolling['coverage'], 'recent_bar_count':sum(bool(r.get('primary')) for r in rolling['stocks'] if r['symbol']!=BENCHMARK),'last_observed_count':sum(bool(r.get('last_observed')) for r in rolling['stocks'] if r['symbol']!=BENCHMARK),'previous_close_verified_count':sum((x.get('price_verification') or {}).get('previous_close_check',{}).get('status')=='SOURCE_AGREEMENT' for x in c.values()),'current_daily_pending_count':sum(r['price_verification']=='PENDING_CURRENT_SESSION' for r in all_rows),'options_cutoff':options.get('historical_data_cutoff'),'institutional_deals_status':inst.get('status','NOT_RUN')}
    coverage['market_data_ready_count'] = len(ready_symbols)
    coverage['market_data_excluded_symbols'] = quality.get('excluded_symbols', sorted(set(u) - ready_symbols))
    coverage['market_data_ready_coverage_pct'] = quality.get('ready_coverage_pct')
    output = {'generated_at':datetime.now(timezone.utc).isoformat(),'market_session':market_date,'coverage':coverage,'queue_counts':{k:len(v) for k,v in queues.items()},'rankings':{k:v[:LIMIT] for k,v in queues.items()},'all_stocks':all_rows,'notes':['Scores are untested research priorities, not probabilities or recommendations.','Long-term screening covers enriched shortlist only; valuation and sector-specific risk need research.','Intraday observations (Yahoo, possibly delayed) are not independently price verified. F&O data are end-of-day and direction unknown.','Watchlist includes candidates without enriched evidence and blocked swing candidates.','No current entry, target, or stop is calculated. Verify fresh quotes before decisions.','Unusual activity is limited to the anchored 24h window, and historical indicators are context. Missing fresh bars block swing qualification.']}
    path = DATA/'rankings.json'; tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(output,indent=2,allow_nan=False),encoding='utf-8'); tmp.replace(path)
    pd.DataFrame([{k:v for k,v in r.items() if not isinstance(v,list)} for r in all_rows]).to_csv(DATA/'rankings.csv',index=False)
    print('='*65+'\nSTOCK INTELLIGENCE - RANKING SUMMARY\n'+'='*65)
    for k,v in coverage.items(): print(f'{k}: {v}')
    for key,score in [('swing','swing_score'),('unusual_activity','anomaly_score'),('long_term','long_term_score'),('watchlist','swing_score')]:
        print(f'\n{key.upper()} | qualifying: {len(queues[key])}')
        for r in queues[key][:LIMIT]:
            print(f"{r['symbol']:8} | score: {r[score]:6.2f} | daily: {r['daily_change_pct']}% | {r['price_verification']}")
            if key=='watchlist' and r['swing_blockers']: print('  Blockers: '+'; '.join(r['swing_blockers']))
    print('\nSaved: data/rankings.json\nSaved: data/rankings.csv')
    return output


if __name__ == '__main__':
    run_ranking_engine()
