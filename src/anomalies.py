"""Latest-price observations and completed-session anomalies for NSE stocks.

Run: python -m src.anomalies
- Downloads 15-minute Yahoo Finance bars once (saved for the intraday stage).
- Latest completed bar = snapshot observation vs the previous completed close.
- Official NSE bhavcopy adds delivery % (share of traded volume taken into demat delivery,
  an India-specific sign of investors buying to hold rather than intraday churn).
"""
import json
from datetime import timedelta

import numpy as np
import pandas as pd

from .india import (BENCHMARK, DATA, IST, SETTINGS, SourceError, bar_freshness, classify_session, equity_bhavcopy,
                    utc_now, write_json, yf_bars)
from .scan_window import window

CONFIG = SETTINGS['scanner']
MD = SETTINGS['market_data']
FEED = 'yahoo'
BAR = timedelta(minutes=15)
DELAY = timedelta(minutes=int(MD.get('intraday_delay_minutes', 15)))
NY = IST  # Backward-compatible alias for older imports; all local times are IST.


def load_inputs():
    universe = json.loads((DATA / 'universe.json').read_text(encoding='utf-8'))
    symbols = sorted({x['symbol'] for x in universe['stocks']})
    historical = pd.read_csv(DATA / 'historical_prices.csv.gz')
    historical['date'] = historical['date'].astype(str)
    history = {s: g.sort_values('date').reset_index(drop=True) for s, g in historical.groupby('symbol')}
    latest = pd.read_csv(DATA / 'latest_indicators.csv').set_index('symbol').to_dict(orient='index')
    return symbols, history, latest


def get_reference_close(history, timestamp, market_session=None):
    """Close of the last completed session strictly before the observation's IST date."""
    if history is None or history.empty:
        return None, None
    day = pd.Timestamp(timestamp).tz_convert(IST).date().isoformat()
    eligible = history[history['date'] < day]
    if eligible.empty:
        return None, None
    ref = eligible.iloc[-1]
    return float(ref['close']), ref['date']


def download_intraday(symbols):
    raw, failed = yf_bars(symbols, interval='15m', period=MD.get('intraday_period', '5d'))
    if not raw.empty:
        raw['timestamp'] = pd.to_datetime(raw['timestamp'], utc=True)
        raw.to_csv(DATA / 'intraday_bars.csv.gz', index=False, compression='gzip')
    else:
        pd.DataFrame(columns=['symbol', 'timestamp', 'open', 'high', 'low', 'close', 'volume']).to_csv(
            DATA / 'intraday_bars.csv.gz', index=False, compression='gzip')
    return raw, failed


def analyze_snapshot(symbol, bars, history, end):
    """Latest completed 15-minute bar as a delayed price observation."""
    if bars is None or bars.empty:
        return None
    done = bars[pd.to_datetime(bars['timestamp'], utc=True) + BAR <= end - DELAY]
    if done.empty:
        return None
    last = done.iloc[-1]
    bar_end = pd.Timestamp(last['timestamp']).tz_convert('UTC') + BAR
    session = classify_session(bar_end - timedelta(seconds=1))
    price = float(last['close'])
    ref, ref_date = get_reference_close(history, bar_end)
    if not ref or not np.isfinite(price) or price <= 0:
        return None
    return {'symbol': symbol, 'feed': FEED, 'market_session': session, 'price': price,
            'reference_close': ref, 'reference_date': ref_date, 'reference_warning': None,
            'change_pct': (price / ref - 1) * 100, 'timestamp_utc': bar_end.isoformat(),
            'timestamp_ist': bar_end.tz_convert(IST).isoformat(),
            'age_minutes': round((end - bar_end).total_seconds() / 60, 1)}


def classify_anomaly(obs):
    if obs is None or obs.get('reference_warning') or obs['market_session'] == 'CLOSED_OR_UNKNOWN':
        return []
    if obs['age_minutes'] > CONFIG.get('max_alert_age_hours', 24) * 60:
        return []
    change = obs['change_pct']
    if change < 3:
        return []
    severity = 'EXCEPTIONAL' if change >= 10 else 'HIGH' if change >= 5 else 'MODERATE'
    return [{'type': f"{obs['market_session']}_BULLISH_MOVEMENT", 'severity': severity, 'change_pct': change, 'evidence': obs}]


def analyze_daily_volume(symbol, ind):
    if not ind or not ind.get('is_current_session', False):
        return None
    rv, chg = ind.get('relative_volume_20'), ind.get('return_1d_pct')
    if pd.isna(rv) or pd.isna(chg) or rv < CONFIG.get('relative_volume_threshold', 2) or chg <= 0:
        return None
    return {'symbol': symbol, 'type': 'UNUSUAL_DAILY_VOLUME', 'severity': 'HIGH' if rv >= 4 else 'MODERATE',
            'date': ind.get('date'), 'daily_change_pct': float(chg), 'relative_volume': float(rv),
            'volume': ind.get('volume'), 'average_volume_20': ind.get('average_volume_20'), 'close': ind.get('close')}


def analyze_delivery(symbol, eod, ind):
    """High delivery % on an up day with above-average volume: completed-session context only."""
    if not eod or eod.get('delivery_pct') is None or not ind:
        return None
    chg, rv = ind.get('return_1d_pct'), ind.get('relative_volume_20')
    if pd.isna(chg) or pd.isna(rv):
        return None
    if eod['delivery_pct'] >= CONFIG.get('high_delivery_percent', 60) and chg > 0 and rv >= 1.5:
        return {'symbol': symbol, 'type': 'HIGH_DELIVERY_BUYING', 'severity': 'MODERATE',
                'date': eod.get('date'), 'delivery_pct': eod['delivery_pct'], 'daily_change_pct': float(chg),
                'relative_volume': float(rv), 'note': 'Completed-session delivery data; not a live signal and not proof of institutional buying.'}
    return None


def clean_json(value):
    if isinstance(value, dict):
        return {k: clean_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_json(v) for v in value]
    if isinstance(value, np.generic):
        return clean_json(value.item())
    if isinstance(value, float):
        return value if np.isfinite(value) else None
    return value


def run_anomaly_scanner():
    print('=' * 65 + '\nSTOCK INTELLIGENCE INDIA - MARKET ANOMALIES\n' + '=' * 65)
    symbols, history, indicators = load_inputs()
    quality = json.loads((DATA / 'market_data_quality.json').read_text(encoding='utf-8'))
    session = quality['latest_completed_session']
    _, end = window()
    requested = sorted(set(symbols) | {BENCHMARK})
    raw, failed = download_intraday(requested)
    by_symbol = {s: g.sort_values('timestamp') for s, g in raw.groupby('symbol')} if not raw.empty else {}
    coverage = {FEED: {'requested': len(requested), 'received': len(by_symbol), 'failed_batches': [failed] if failed else []}}

    eod, eod_error, eod_source = {}, None, None
    try:
        bhav, eod_source = equity_bhavcopy(session)
        for s in symbols:
            if s in bhav.index:
                b = bhav.loc[s]
                eod[s] = {'date': session, 'close': float(b['close']), 'prev_close': float(b['prev_close']),
                          'volume': float(b['volume']), 'turnover_inr': float(b['turnover_inr']),
                          'delivery_pct': None if pd.isna(b['delivery_pct']) else float(b['delivery_pct']),
                          'source': eod_source}
    except SourceError as exc:
        eod_error = str(exc)
        print(f'[WARNING] NSE bhavcopy unavailable for {session}: {exc}')

    results, all_observations = [], {}
    for symbol in symbols:
        obs = analyze_snapshot(symbol, by_symbol.get(symbol), history.get(symbol), end)
        observations = {FEED: obs} if obs else {}
        alerts = classify_anomaly(obs) if obs and bar_freshness(obs['timestamp_utc'], end) != 'STALE' else []
        for extra in (analyze_daily_volume(symbol, indicators.get(symbol)),
                      analyze_delivery(symbol, eod.get(symbol), indicators.get(symbol))):
            if extra:
                alerts.append(extra)
        all_observations[symbol] = observations
        if alerts:
            moves = [a.get('change_pct', a.get('daily_change_pct', 0)) for a in alerts]
            results.append({'symbol': symbol, 'maximum_detected_move_pct': max(moves, default=0), 'alerts': alerts,
                            'observations': observations, 'nse_eod': eod.get(symbol),
                            'catalyst_status': 'NOT_RESEARCHED', 'requires_price_verification': True})
    results.sort(key=lambda x: x['maximum_detected_move_pct'], reverse=True)
    summary = {'calendar_status': 'AVAILABLE', 'calendar_basis': 'NSE weekday hours 09:15-15:30 IST plus configured holidays',
               'generated_at': utc_now().isoformat(), 'stocks_requested': len(symbols), 'stocks_with_alerts': len(results),
               'overnight_alert_count': 0, 'feed_coverage': coverage, 'nse_eod_session': session,
               'nse_eod_source': eod_source, 'nse_eod_error': eod_error, 'nse_eod_count': len(eod)}
    output = {'summary': summary, 'stocks': results, 'all_observations': all_observations, 'nse_eod': eod, 'overnight_alerts': []}
    write_json(DATA / 'market_anomalies.json', clean_json(output))
    pd.DataFrame([{'symbol': r['symbol'], 'maximum_detected_move_pct': r['maximum_detected_move_pct'],
                   'alert_count': len(r['alerts']), 'alert_types': ' | '.join(a['type'] for a in r['alerts'])}
                  for r in results], columns=['symbol', 'maximum_detected_move_pct', 'alert_count', 'alert_types']).to_csv(DATA / 'market_anomalies.csv', index=False)
    print(f"15m bars: {len(by_symbol)}/{len(requested)} | NSE EOD rows: {len(eod)} | stocks with alerts: {len(results)}")
    print('Saved: data/market_anomalies.json, data/market_anomalies.csv, data/intraday_bars.csv.gz')
    return output


if __name__ == '__main__':
    run_anomaly_scanner()
