"""Budgeted independent fundamental discovery. Rotates through the whole universe."""
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from .fundamentals import extract_metrics, number
from .india import yf_ticker


def yahoo_info(symbol):
    try:
        return yf_ticker(symbol).info or {}, None
    except Exception as exc:  # yfinance raises varied errors, including rate limits
        return {}, type(exc).__name__
ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/'data'; CACHE=ROOT/'cache'/'fundamental_screen.json'

def write(path, obj):
    path.parent.mkdir(exist_ok=True,parents=True)
    tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(obj,indent=2,allow_nan=False),encoding='utf-8'); tmp.replace(path)

def score(metrics):
    def v(k): return number((metrics.get(k) or {}).get('value'))
    rev, eps, margin, pe, debt = (v(k) for k in ('revenue_growth_ttm_yoy_pct','eps_growth_ttm_yoy_pct','net_margin_ttm_pct','pe_ttm','total_debt_to_equity'))
    if margin is None or margin <= 0 or pe is None or pe<=0 or rev is None: return None
    return max(0, (20 if rev>0 else 0)+(15 if eps is not None and eps>0 else 0)+20+(20 if pe<=25 else 10 if pe<=45 else 0)+(15 if debt is not None and 0<=debt<=2 else 0))

def run():
    settings=json.loads((ROOT/'config/settings.json').read_text())['scanner']; now=datetime.now(timezone.utc)
    universe=json.loads((DATA/'universe.json').read_text())['stocks']; patterns=json.loads((DATA/'pattern_signals.json').read_text()); eligible={r['symbol'] for r in patterns['stocks']}
    try: cache=json.loads(CACHE.read_text())
    except (OSError,ValueError): cache={}
    def fresh(r):
        try: return now-datetime.fromisoformat(r['checked_at']) < timedelta(days=settings['fundamental_cache_days'])
        except (ValueError,KeyError,TypeError): return False
    symbols=sorted(r['symbol'] for r in universe if r['symbol'] in eligible)
    pending=sorted((s for s in symbols if not fresh(cache.get(s,{}))),key=lambda s:(s in cache,cache.get(s,{}).get('checked_at',''),s))
    for s in pending[:settings['fundamental_profile_budget']]:
        raw,error=yahoo_info(s)
        if not error and not raw.get('trailingPE') and not raw.get('profitMargins'): error='NO_METRICS'
        if error:
            print(f'{s}: unavailable ({error})')
            # Avoid a failed provider request permanently starving later symbols.
            cache[s]={'checked_at':now.isoformat(),'score':None,'metric_count':0,'error':error}; write(CACHE,cache); continue
        metrics=extract_metrics(raw); cache[s]={'checked_at':now.isoformat(),'score':score(metrics),'metric_count':sum(x is not None for x in metrics.values())}; write(CACHE,cache)
    rows=[{'symbol':s,**cache[s]} for s in symbols if s in cache and fresh(cache[s]) and cache[s].get('score') is not None]
    rows.sort(key=lambda x:(-x['score'],x['symbol']))
    result={'generated_at':now.isoformat(),'market_session':patterns['summary']['market_session'],'universe_eligible':len(symbols),'fresh_profile_count':sum(fresh(cache.get(s,{})) and bool(cache[s].get('metric_count')) for s in symbols),'candidates':rows[:30],'note':'Rotating budgeted screen, not full-universe valuation. Sector-specific metrics and corporate events require deeper research.'}; write(DATA/'fundamental_screen.json',result); print('Fundamental screen:',result['fresh_profile_count'],'/',len(symbols),'fresh profiles; candidates:',len(rows)); return result
if __name__=='__main__': run()
