"""Historical technical-only exploratory test; uses current universe (survivorship bias)."""
import json
from pathlib import Path
from datetime import datetime,timezone
import pandas as pd
from .india import BENCHMARK
ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/'data'
def run():
    cfg=json.loads((ROOT/'config/settings.json').read_text())['backtesting']; horizons=cfg['horizons']; df=pd.read_csv(DATA/'technical_history.csv.gz',usecols=['symbol','date','open','close','sma_20','sma_50','sma_200','relative_volume_20','prior_high_20','rsi_14']); by={s:g.sort_values('date').set_index('date') for s,g in df.groupby('symbol')}; spy=by[BENCHMARK]; dates=list(spy.index); symbols=sorted(s for s in by if s!=BENCHMARK); # deterministic spread across alphabet, not performance selected
    if len(symbols)>cfg['maximum_symbols']:
        symbols=[symbols[int(i*len(symbols)/cfg['maximum_symbols'])] for i in range(cfg['maximum_symbols'])]
    rows=[]
    if cfg.get('enabled'):
        for s in symbols:
            g=by[s].reindex(dates); prev=g.close.shift(); prev20=g.sma_20.shift(); rules={'SMA20_RECLAIM':(prev<=prev20)&(g.close>g.sma_20)&(g.sma_20>g.sma_50)&(g.rsi_14<70),'BREAKOUT_20':(g.close>g.prior_high_20)&(prev<=g.prior_high_20)&(g.relative_volume_20>=1.2)&(g.rsi_14<75)}
            for name,signal in rules.items():
                last=-1000
                for i in range(len(dates)-1):
                    if not bool(signal.iloc[i]) or i-last<max(horizons): continue
                    last=i; entry=i+1
                    for h in horizons:
                        end=i+h
                        if end>=len(dates) or g.iloc[entry:end+1].close.isna().any() or pd.isna(g.open.iloc[entry]) or g.open.iloc[entry]<=0: continue
                        ret=(g.close.iloc[end]/g.open.iloc[entry]-1)*100; bench=(spy.close.iloc[end]/spy.open.iloc[entry]-1)*100
                        rows.append({'symbol':s,'rule':name,'signal_date':dates[i],'entry_date':dates[entry],'exit_date':dates[end],'horizon':h,'net_return_pct':float(ret-cfg['transaction_cost_bps']/100),'benchmark_return_pct':float(bench),'net_excess_pct':float(ret-cfg['transaction_cost_bps']/100-bench)})
    result={'generated_at':datetime.now(timezone.utc).isoformat(),'status':'EXPLORATORY' if cfg.get('enabled') else 'DISABLED','symbols_sampled':len(symbols),'observations':len(rows),'groups':[],'limitations':['Current-universe survivorship and selection bias; no point-in-time membership','Price returns only; no dividends, delisting adjustment, slippage model beyond assumed round-trip cost','Technical rules only, not the full scanner or its ranking weights','Overlapping signals across companies are not independent','No out-of-sample validation; not evidence of expected profit']}
    if rows:
        for (rule,h),g in pd.DataFrame(rows).groupby(['rule','horizon']): result['groups'].append({'rule':rule,'horizon':int(h),'n':len(g),'mean_net_return_pct':float(g.net_return_pct.mean()),'median_net_return_pct':float(g.net_return_pct.median()),'positive_fraction':float((g.net_return_pct>0).mean()),'mean_net_excess_pct':float(g.net_excess_pct.mean())})
    (DATA/'backtest_summary.json').write_text(json.dumps(result,indent=2,allow_nan=False)); pd.DataFrame(rows,columns=['symbol','rule','signal_date','entry_date','exit_date','horizon','net_return_pct','benchmark_return_pct','net_excess_pct']).to_csv(DATA/'backtest_observations.csv',index=False); print('Exploratory backtest:',len(rows),'observations across',len(symbols),'symbols'); return result
if __name__=='__main__': run()
