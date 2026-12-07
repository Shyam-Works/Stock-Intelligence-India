"""Offline consistency checks; not independent source verification."""
import json
from pathlib import Path
import pandas as pd
from datetime import datetime, timezone
from .india import BENCHMARK
ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/'data'
def run():
    def read(name): return json.loads((DATA/name).read_text())
    q=read('market_data_quality.json'); session=q['latest_completed_session']; p=read('pattern_signals.json'); r=read('rankings.json'); u=read('universe.json'); a=read('market_anomalies.json'); o=read('options_intelligence.json'); c=read('company_intelligence.json'); f=read('fundamental_intelligence.json')
    errors=[]; warnings=[]
    def check(test,message):
        if not test: errors.append(message)
    for name,obj,key in [('patterns',p['summary'],'market_session'),('ranking',r,'market_session'),('options',o,'completed_market_session'),('news',c,'completed_market_session'),('fundamentals',f,'completed_market_session')]: check(obj.get(key)==session,f'{name} session mismatch')
    for name,obj in [('options',o),('news',c),('fundamentals',f)]: check(obj.get('scan_complete') and len(obj['stocks'])==obj['candidate_count']==obj['processed_count'],f'{name} incomplete')
    sets=[{x['symbol'] for x in d['stocks']} for d in (o,c,f)]; check(sets[0]==sets[1]==sets[2],'Enrichment symbol mismatch')
    universe={x['symbol'] for x in u['stocks']}; check(len(universe)==len(u['stocks']),'Duplicate universe symbols'); check(sets[0]<=universe,'Enriched symbols outside universe')
    rolling=read('intraday_intelligence.json'); window_start=pd.Timestamp(rolling['window_start']); window_end=pd.Timestamp(rolling['window_end'])
    check(window_end-window_start==pd.Timedelta(hours=24),'Incorrect rolling window')
    check(all(obj.get('window_start')==rolling['window_start'] and obj.get('window_end')==rolling['window_end'] for obj in (o,c)), 'Research window mismatch')
    check(all(x['price_verification'] in ('SOURCE_AGREEMENT','UNAVAILABLE','PENDING_CURRENT_SESSION') and not x.get('swing_blockers') and x.get('intraday',{}).get('primary') for x in r['rankings']['swing']),'Blocked swing candidate')
    for item in r['rankings']['unusual_activity']:
        for e in item.get('anomaly_evidence',[]):
            check(bool(e.get('timestamp')) and window_start<=pd.Timestamp(e['timestamp'])<=window_end,'Missing or out-of-window anomaly timestamp')
    df=pd.read_csv(DATA/'historical_prices.csv.gz',usecols=['symbol','date','open','high','low','close','volume']); check(not df.duplicated(['symbol','date']).any(),'Duplicate daily bars'); check(bool((df['high']>=df[['open','close','low']].max(axis=1)).all() and (df['low']<=df[['open','close']].min(axis=1)).all() and (df['close']>0).all() and (df['volume']>=0).all()),'Invalid OHLCV'); check(str(df[df.symbol==BENCHMARK].date.max())==session,'Benchmark session mismatch')
    if not u.get('additional_coverage_complete'): warnings.append('Additional universe coverage incomplete')
    if q.get('internal_gap_counts'): warnings.append(f"{len(q['internal_gap_counts'])} symbols with internal session gaps")
    if not a.get('all_observations'): warnings.append('All-symbol quotes unavailable in saved input; live rescan required')
    if any(x.get('status')=='ERROR' for x in o['stocks']): warnings.append('Options API errors')
    if any(not v.get('pagination_complete') for x in o['stocks'] for v in x.get('coverage',{}).values()): warnings.append('Options pagination truncated')
    statuses=[x.get('price_verification',{}).get('status') for x in c['stocks']]
    if 'PENDING_CURRENT_SESSION' in statuses: warnings.append(f"Current-session independent prices pending for {statuses.count('PENDING_CURRENT_SESSION')} candidates; live quotes not independently verified")
    if any(s not in ('SOURCE_AGREEMENT','PENDING_CURRENT_SESSION') for s in statuses): warnings.append('Other daily price agreement exceptions remain')
    result={'generated_at':datetime.now(timezone.utc).isoformat(),'market_session':session,'errors':errors,'warnings':warnings,'status':'FAILED' if errors else 'PASSED_WITH_WARNINGS' if warnings else 'PASSED'}; (DATA/'validation.json').write_text(json.dumps(result,indent=2)); print(json.dumps(result,indent=2));
    if errors: raise RuntimeError('Data validation failed: '+'; '.join(errors))
    return result
if __name__=='__main__': run()
