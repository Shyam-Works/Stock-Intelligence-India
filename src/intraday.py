"""Rolling 24-hour event discovery from completed 15-minute NSE bars (Yahoo Finance).

Run: python -m src.intraday  (after src.anomalies, which downloads the bars)
NSE trades 09:15-15:30 IST with no after-hours session, so a 24-hour window usually holds at
most one regular session. Bars are delayed/unofficial; verify prices before acting.
"""
import json
import math
from datetime import timedelta

import pandas as pd

from .india import BENCHMARK, DATA, SETTINGS, bar_freshness, classify_session, write_json
from .scan_window import window

BAR = timedelta(minutes=15)
DELAY = timedelta(minutes=int(SETTINGS['market_data'].get('intraday_delay_minutes', 15)))
FEEDS = ('yahoo',)


def dt(x):
    try:
        t = pd.Timestamp(x)
        return t.to_pydatetime(warn=False) if not pd.isna(t) and t.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def summarize(raw, start, end, cutoff, feed='yahoo', calendar=None, complete=True):
    rows = {}
    for b in raw:
        try:
            t = dt(b.get('t')); c = float(b['c']); v = float(b['v']); op = float(b['o']); h = float(b['h']); low = float(b['l'])
            if (t is None or t + BAR > cutoff or not all(math.isfinite(x) for x in (c, v, op, h, low))
                    or min(c, op, low) <= 0 or h < max(c, op, low) or low > min(c, op) or v < 0):
                continue
            session = classify_session(t, calendar)
            if session != 'REGULAR':
                continue
            rows[t + BAR] = {'t': t + BAR, 'c': c, 'o': op, 'h': h, 'l': low, 'v': v, 'session': session}
        except (ValueError, TypeError, KeyError):
            continue
    rows = sorted(rows.values(), key=lambda x: x['t'])
    active = [r for r in rows if r['t'] - BAR >= start and r['t'] <= end]
    if not active:
        return {'status': 'NO_BARS_IN_WINDOW' if complete else 'INCOMPLETE_FEED'}
    last, first = active[-1], active[0]
    prior = [r for r in rows if r['t'] <= start]
    # NSE has an overnight gap: the baseline is the last bar before the window, if it exists
    # within the previous session (never more than ~4 days back).
    base = prior[-1] if prior and start - prior[-1]['t'] <= timedelta(days=4) else None

    def pct(a, b):
        return round((a / b - 1) * 100, 4)
    out = {'status': 'AVAILABLE' if complete else 'INCOMPLETE_FEED', 'feed': feed, 'bars': len(active),
           'latest_price': last['c'], 'latest_bar_end': last['t'].isoformat(), 'latest_session': last['session'],
           'age_minutes': round((end - last['t']).total_seconds() / 60, 1), 'first_bar_start': (first['t'] - BAR).isoformat(),
           'first_observed_move_pct': pct(last['c'], first['o']),
           'rolling_24h_pct': pct(last['c'], base['c']) if base else None,
           'rolling_baseline_at': base['t'].isoformat() if base else None,
           'window_high': max(r['h'] for r in active), 'window_low': min(r['l'] for r in active),
           'observed_volume': sum(r['v'] for r in active)}
    out['window_dollar_volume_estimate'] = round(sum(r['c'] * r['v'] for r in active), 2)
    out['last_bar_dollar_volume_estimate'] = round(last['c'] * last['v'], 2)
    for mins in (15, 30, 60, 240):
        target = last['t'] - timedelta(minutes=mins)
        segment = [r for r in rows if target < r['t'] <= last['t']]
        reference = next((r for r in rows if r['t'] == target), None)
        contiguous = (len(segment) == mins // 15 and all(r['t'] == target + BAR * (i + 1) for i, r in enumerate(segment))
                      and all(r['session'] == last['session'] for r in segment))
        if contiguous and target >= start:
            out[f'momentum_{mins}m_pct'] = pct(last['c'], reference['c'] if reference and reference['session'] == last['session'] else segment[0]['o'])
            out[f'dollar_volume_{mins}m_estimate'] = round(sum(r['c'] * r['v'] for r in segment), 2)
    recent = [r for r in active if last['t'] - timedelta(hours=1) < r['t'] <= last['t']]
    previous = [r for r in active if last['t'] - timedelta(hours=2) < r['t'] <= last['t'] - timedelta(hours=1)]
    both = previous + recent
    if len(previous) == len(recent) == 4 and all(r['session'] == last['session'] and r['t'] == last['t'] - BAR * (7 - i) for i, r in enumerate(both)):
        denom = sum(r['v'] for r in previous)
        if denom > 0:
            out['volume_last_hour_vs_previous_hour'] = round(sum(r['v'] for r in recent) / denom, 3)
    peaks = []
    for i, r in enumerate(active):
        if i == 0 or r['session'] != active[i - 1]['session'] or r['t'] - active[i - 1]['t'] > BAR:
            session_open = r['o']; session_start = r['t'] - BAR
        peaks.append((pct(r['c'], session_open), r, session_start))
    peak, row, begin = max(peaks, key=lambda x: x[0])
    out.update(peak_segment_move_pct=peak, peak_at=row['t'].isoformat(), peak_session=row['session'],
               peak_segment_start=begin.isoformat(),
               peak_segment_dollar_volume_estimate=round(sum(r['c'] * r['v'] for r in active if begin < r['t'] <= row['t']), 2))
    return out


def choose(rows, now=None):
    """Primary bar summary: recent, or the closing bar of the latest session when the market is shut."""
    fresh = {}
    for k, v in rows.items():
        if v.get('status') != 'AVAILABLE':
            continue
        if v.get('age_minutes', 999) <= 45:
            fresh[k] = {**v, 'freshness': 'LIVE'}
        elif now is not None and v.get('latest_bar_end') and bar_freshness(v['latest_bar_end'], now) == 'LAST_SESSION_CLOSE':
            fresh[k] = {**v, 'freshness': 'LAST_SESSION_CLOSE'}
    return next((fresh[f] for f in FEEDS if f in fresh), {})


def load_bars():
    path = DATA / 'intraday_bars.csv.gz'
    if not path.exists():
        raise RuntimeError('Run src.anomalies first (it downloads the 15-minute bars).')
    df = pd.read_csv(path)
    out = {}
    for s, g in df.groupby('symbol'):
        out[s] = [{'t': t, 'o': o, 'h': h, 'l': lo, 'c': c, 'v': v}
                  for t, o, h, lo, c, v in zip(g['timestamp'], g['open'], g['high'], g['low'], g['close'], g['volume'])]
    return out


def run():
    start, end = window()
    universe = json.loads((DATA / 'universe.json').read_text())
    symbols = sorted({r['symbol'] for r in universe['stocks']} | {BENCHMARK})
    bars = load_bars()
    cutoff = end - DELAY
    coverage = {'yahoo': {'requested': len(symbols), 'complete': len(set(bars) & set(symbols)),
                          'with_bars': len(set(bars) & set(symbols)), 'failed_batches': [], 'cutoff': cutoff.isoformat()}}
    print('Rolling research window UTC:', start.isoformat(), 'to', end.isoformat(), flush=True)
    snapshots = json.loads((DATA / 'market_anomalies.json').read_text()).get('all_observations', {})
    results = {s: {'yahoo': summarize(bars.get(s, []), start, end, cutoff, 'yahoo', None, s in bars)} for s in symbols}
    rows = []
    for s in symbols:
        feeds = results[s]
        primary = dict(choose(feeds, end))
        bench = results[BENCHMARK].get(primary.get('feed'), {})
        for horizon in (15, 30, 60, 240):
            key = f'momentum_{horizon}m_pct'
            if key in primary and key in bench and primary.get('latest_bar_end') == bench.get('latest_bar_end') and bench.get('status') == 'AVAILABLE':
                primary[f'rs_{horizon}m_pp'] = round(primary[key] - bench[key], 4)
        quotes = []
        for q in snapshots.get(s, {}).values():
            t = dt(q.get('timestamp_utc'))
            if t is not None and start <= t <= end and q.get('market_session') == 'REGULAR':
                price = q.get('price')
                if isinstance(price, (int, float)) and math.isfinite(price) and price > 0:
                    quotes.append({**q, 'age_at_trigger_minutes': round((end - t).total_seconds() / 60, 1)})
        last_snapshot = max(quotes, key=lambda q: dt(q['timestamp_utc'])) if quotes else {}
        available = [q for q in feeds.values() if q.get('status') == 'AVAILABLE']
        last_observed = max(available, key=lambda q: dt(q['latest_bar_end'])) if available else {}
        rows.append({'symbol': s, 'feeds': feeds, 'primary': primary, 'last_observed': last_observed,
                     'last_snapshot': last_snapshot, 'window_overnight_snapshots': []})
    output = {'window_start': start.isoformat(), 'window_end': end.isoformat(), 'calendar_status': 'AVAILABLE',
              'benchmark': BENCHMARK, 'coverage': coverage, 'stocks': rows,
              'note': ('Completed 15-minute Yahoo Finance bars for NSE regular session (09:15-15:30 IST). After the close, the last session\'s closing bars count as current until the next open. '
                       f'cutoff {int(DELAY.total_seconds() // 60)} minutes before trigger. Unofficial and possibly delayed. '
                       'Volume ratio compares the preceding hour, not a historical same-clock baseline. '
                       'Turnover estimates are bar close x volume in INR. Missing bars are not zero activity.')}
    write_json(DATA / 'intraday_intelligence.json', output)
    print('Intraday summary:', len(rows) - 1, 'stocks;', sum(bool(r['primary']) for r in rows if r['symbol'] != BENCHMARK), 'with recent bars')
    return output


if __name__ == '__main__':
    run()
