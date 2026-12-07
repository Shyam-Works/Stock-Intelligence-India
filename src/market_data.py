"""Historical daily NSE prices from Yahoo Finance (split-adjusted, INR).

Run: python -m src.market_data
Output schema is unchanged from the US version so indicators/patterns/ranking work as before.
"""
import json
from datetime import timedelta

import pandas as pd

from .india import (BENCHMARK, DATA, IST, SETTINGS, SourceError, completed_session, equity_bhavcopy, ist_now, utc_now,
                    write_json, yf_bars)

CONFIG = SETTINGS['market_data']


def load_universe():
    path = DATA / 'universe.json'
    if not path.exists():
        raise FileNotFoundError('Run python -m src.universe first.')
    universe = json.loads(path.read_text(encoding='utf-8'))
    return sorted({x['symbol'] for x in universe['stocks']} | {BENCHMARK})


def normalize_bars(raw, completed_date):
    df = raw.copy()
    if df.empty:
        return pd.DataFrame(columns=['symbol', 'timestamp', 'date', 'open', 'high', 'low', 'close', 'volume', 'trade_count', 'vwap'])
    stamps = pd.to_datetime(df['timestamp'], errors='coerce')
    # Daily Yahoo bars are exchange-local dates without time zone.
    if getattr(stamps.dt, 'tz', None) is not None:
        stamps = stamps.dt.tz_convert(IST).dt.tz_localize(None)
    df['date'] = stamps.dt.strftime('%Y-%m-%d')
    df['timestamp'] = stamps.dt.tz_localize(IST).dt.tz_convert('UTC')
    df = df[df['date'] <= completed_date].copy()
    for c in ('open', 'high', 'low', 'close', 'volume'):
        df[c] = pd.to_numeric(df[c], errors='coerce')
    df = df.dropna(subset=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
    df = df[(df['open'] > 0) & (df['close'] > 0) & (df['low'] > 0) & (df['volume'] >= 0)
            & (df['high'] >= df[['open', 'close', 'low']].max(axis=1))
            & (df['low'] <= df[['open', 'close']].min(axis=1))]
    df['trade_count'] = float('nan')
    df['vwap'] = float('nan')  # Yahoo daily bars carry no VWAP
    return (df.drop_duplicates(['symbol', 'date'], keep='last')
              .sort_values(['symbol', 'date']).reset_index(drop=True))


def collect_market_data():
    print('=' * 65 + '\nSTOCK INTELLIGENCE INDIA - HISTORICAL MARKET DATA\n' + '=' * 65)
    symbols = load_universe()
    now = ist_now()
    start = (now.date() - timedelta(days=CONFIG['historical_days'])).isoformat()
    end = (now.date() + timedelta(days=1)).isoformat()
    print(f'Symbols: {len(symbols)} | Benchmark: {BENCHMARK} | Start: {start}')

    raw, failed = yf_bars(symbols, interval='1d', start=start, end=end)
    bench = raw[raw['symbol'] == BENCHMARK]
    if bench.empty:
        raise RuntimeError(f'Benchmark {BENCHMARK} history unavailable from Yahoo Finance')
    bench_dates = pd.to_datetime(bench['timestamp']).dt.strftime('%Y-%m-%d').unique().tolist()
    completed_date = completed_session(bench_dates, now)
    print(f'Completed NSE session: {completed_date}')

    df = normalize_bars(raw, completed_date)
    latest = df.groupby('symbol')['date'].max().to_dict()
    retry = sorted((s for s in symbols if latest.get(s) != completed_date), key=lambda s: (s != BENCHMARK, s))
    budget = int(CONFIG.get('individual_retry_budget', 25))
    retry_errors = {}
    for symbol in retry[:budget]:
        extra, bad = yf_bars([symbol], interval='1d', start=start, end=end, chunk=1)
        if bad:
            retry_errors[symbol] = 'No Yahoo data'
            continue
        df = (pd.concat([df, normalize_bars(extra, completed_date)], ignore_index=True)
                .drop_duplicates(['symbol', 'date'], keep='last').sort_values(['symbol', 'date']).reset_index(drop=True))

    # Diagnostics: what Yahoo returned for the benchmark's last rows, before validation.
    tail = raw[raw['symbol'] == BENCHMARK].tail(3)
    benchmark_raw_tail = [{k: (str(v) if k == 'timestamp' else (None if pd.isna(v) else float(v))) for k, v in r.items() if k != 'symbol'}
                          for r in tail.to_dict('records')]

    # Yahoo sometimes returns an incomplete/invalid last daily row (seen after IST midnight).
    # Fill the completed session from the official NSE bhavcopy for symbols that lack it.
    latest = df.groupby('symbol')['date'].max().to_dict()
    lacking = [s for s in symbols if latest.get(s) is not None and latest[s] < completed_date]
    nse_filled, fill_error = [], None
    if lacking:
        try:
            bhav, source = equity_bhavcopy(completed_date)
            stamp = pd.Timestamp(completed_date).tz_localize(IST).tz_convert('UTC')
            rows = []
            for s in lacking:
                if s in bhav.index:
                    b = bhav.loc[s]
                    rows.append({'symbol': s, 'timestamp': stamp, 'date': completed_date, 'open': b['open'], 'high': b['high'],
                                 'low': b['low'], 'close': b['close'], 'volume': b['volume'], 'trade_count': float('nan'), 'vwap': float('nan')})
            fill = pd.DataFrame(rows)
            if not fill.empty:
                fill = fill.dropna(subset=['open', 'high', 'low', 'close', 'volume'])
                fill = fill[(fill['close'] > 0) & (fill['high'] >= fill[['open', 'close', 'low']].max(axis=1)) & (fill['low'] <= fill[['open', 'close']].min(axis=1))]
                nse_filled = sorted(fill['symbol'])
                df = pd.concat([df, fill], ignore_index=True).drop_duplicates(['symbol', 'date'], keep='first').sort_values(['symbol', 'date']).reset_index(drop=True)
            print(f'Filled {len(nse_filled)}/{len(lacking)} missing {completed_date} rows from NSE bhavcopy ({source})')
        except SourceError as exc:
            fill_error = str(exc)[:200]
            print(f'[WARNING] NSE bhavcopy fill unavailable: {fill_error}')
    # If the benchmark still lacks the session, fall back to its latest valid date rather than fail.
    bench_valid = df.loc[df['symbol'] == BENCHMARK, 'date']
    session_fallback = None
    if not bench_valid.empty and bench_valid.max() < completed_date:
        session_fallback = completed_date
        completed_date = bench_valid.max()
        df = df[df['date'] <= completed_date]
        print(f'[WARNING] {session_fallback} unavailable from Yahoo and NSE; using {completed_date}')

    counts = df.groupby('symbol').size()
    latest_dates = df.groupby('symbol')['date'].max()
    received = set(counts.index) & set(symbols)
    missing = sorted(set(symbols) - received)
    insufficient = sorted(counts[counts < 200].index.tolist())
    stale = sorted(latest_dates[latest_dates < completed_date].index.tolist())
    ready = sorted(received - set(insufficient) - set(stale))
    bench_dates = set(df.loc[df['symbol'] == BENCHMARK, 'date'])
    gaps, gap_dates = {}, {}
    for symbol, g in df.groupby('symbol'):
        seen = set(g['date'])
        expected = {d for d in bench_dates if min(seen) <= d <= max(seen)}
        if expected - seen:
            gaps[symbol] = len(expected - seen)
            gap_dates[symbol] = sorted(expected - seen)[-5:]

    quality = {
        'generated_at': utc_now().isoformat(), 'feed': 'yahoo_daily', 'currency': 'INR',
        'adjustment': 'split', 'benchmark': BENCHMARK, 'latest_completed_session': completed_date,
        'requested_symbols': len(symbols), 'received_symbols': len(received), 'total_daily_bars': len(df),
        'symbols_with_200_bars': int((counts >= 200).sum()), 'ready_symbols': ready, 'ready_symbol_count': len(ready),
        'missing_symbols': missing, 'insufficient_history': insufficient, 'stale_symbols': stale,
        'failed_batches': [], 'download_failures': failed, 'individual_retry_symbols': retry[:budget],
        'individual_retry_errors': retry_errors, 'individual_retry_skipped': retry[budget:],
        'ready_coverage_pct': round(100 * len(ready) / len(symbols), 4),
        'excluded_symbols': sorted(set(symbols) - set(ready)), 'internal_gap_counts': gaps, 'internal_gap_dates': gap_dates,
        'benchmark_available': BENCHMARK in ready,
        'nse_filled_symbols': nse_filled, 'nse_fill_error': fill_error,
        'session_fallback_from': session_fallback, 'benchmark_raw_tail': benchmark_raw_tail,
    }
    analysis = df[df['symbol'].isin(ready)].copy()
    quality['published_daily_bars'] = len(analysis)
    analysis.to_csv(DATA / 'historical_prices.csv.gz', index=False, compression='gzip')
    write_json(DATA / 'market_data_quality.json', quality)
    analysis.groupby('symbol').tail(1).reset_index(drop=True).to_csv(DATA / 'latest_daily_prices.csv', index=False)
    print(f"Ready: {len(ready)}/{len(symbols)} | missing {len(missing)} | stale {len(stale)} | <200 bars {len(insufficient)}")
    print('Saved: data/historical_prices.csv.gz, data/latest_daily_prices.csv, data/market_data_quality.json')
    return analysis, quality


if __name__ == '__main__':
    collect_market_data()
