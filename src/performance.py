"""Forward research tracking. Anchor at next session open, never retroactively enter at signal close."""
import json
from pathlib import Path
from datetime import datetime,timezone
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/'data'; FILE=DATA/'performance_ledger.json'
def run():
    r=json.loads((DATA/'rankings.json').read_text()); cfg=json.loads((ROOT/'config/settings.json').read_text())['backtesting']; day=r['market_session']; horizons=cfg['horizons']; now=datetime.now(timezone.utc).isoformat()
    ledger=json.loads(FILE.read_text()) if FILE.exists() else {'records':[]}; records=ledger['records']; seen={(x['symbol'],x['category'],x['signal_session']) for x in records}
    for cat in ('swing','unusual_activity','long_term','watchlist'):
        for x in r['rankings'][cat][:5]:
            key=(x['symbol'],cat,day)
            if key not in seen: records.append({'symbol':key[0],'category':cat,'signal_session':day,'recorded_at':now,'score':x.get({'swing':'swing_score','unusual_activity':'anomaly_score','long_term':'long_term_score','watchlist':'swing_score'}[cat]),'signal_close':x['close'],'outcomes':{}}); seen.add(key)
    prices=pd.read_csv(DATA/'historical_prices.csv.gz',usecols=['symbol','date','open','close','low','high']); by={s:g.set_index('date').sort_index() for s,g in prices.groupby('symbol')}; spy=by['SPY']; dates=list(spy.index)
    for x in records:
        # Do not backdate a newly observed signal to a session before recording.
        from zoneinfo import ZoneInfo
        recorded=pd.Timestamp(x['recorded_at']).tz_convert(ZoneInfo('America/New_York'))
        # Conservative: first session strictly after the actual recorded local date.
        anchor=max(x['signal_session'],recorded.date().isoformat()); future=[d for d in dates if d>anchor]; g=by.get(x['symbol'])
        if g is None or not future: continue
        entry=future[0]
        if entry not in g.index: continue
        for h in horizons:
            k=str(h)
            if k in x['outcomes'] or len(future)<h: continue
            window=future[:h]
            if not set(window)<=set(g.index): continue
            end=window[-1]; entry_px=float(g.loc[entry,'open']); spy_px=float(spy.loc[entry,'open']); ret=(float(g.loc[end,'close'])/entry_px-1)*100; bench=(float(spy.loc[end,'close'])/spy_px-1)*100
            x['outcomes'][k]={'entry_session':entry,'exit_session':end,'entry_price_split_adjusted':entry_px,'return_pct':round(ret,4),'spy_return_pct':round(bench,4),'excess_pct':round(ret-bench,4),'max_adverse_excursion_pct':round((float(g.loc[window,'low'].min())/entry_px-1)*100,4),'net_after_assumed_cost_pct':round(ret-cfg['transaction_cost_bps']/100,4)}
    ledger.update({'updated_at':now,'note':'Research observation tracking, not executed trades. Next session after recording, split-adjusted price returns excluding dividends, estimated round-trip cost. Missing/delisted outcomes remain unresolved.'}); tmp=FILE.with_suffix('.tmp'); tmp.write_text(json.dumps(ledger,indent=2,allow_nan=False)); tmp.replace(FILE); print('Performance ledger:',len(records),'observations;',sum(len(x['outcomes']) for x in records),'matured horizons'); return ledger
if __name__=='__main__': run()
