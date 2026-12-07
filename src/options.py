"""F&O (futures and options) intelligence from the official NSE F&O bhavcopy.

Run: python -m src.options
India publishes no option trade prints, so this module works from end-of-day contract data:
- Futures build-up: price vs open-interest change (long build-up, short covering, ...).
- Option open interest: put-call ratio, highest call OI (resistance) and put OI (support) strikes.
- Contracts whose volume is far above their own recent average.
All of this is completed-session data. Gross turnover is not net inflow, and OI changes do not
reveal who bought or sold.
"""
import json
from datetime import date

import pandas as pd

from .india import (DATA, IST, SETTINGS, SourceError, fo_bhavcopy, session_close, utc_now, write_json)
from .scan_window import window

MAX_STOCKS = SETTINGS['scanner'].get('maximum_research_candidates', 30)
THRESH = SETTINGS['inr_thresholds']
LOOKBACK_SESSIONS = 5
START, NOW = window()
END = NOW


def load_json(filename):
    return json.loads((DATA / filename).read_text(encoding='utf-8'))


def numeric(v):
    try:
        f = float(v)
        return f if f == f and abs(f) != float('inf') else None
    except (TypeError, ValueError):
        return None


def select_candidates():
    """Research shortlist shared by options, intelligence and fundamentals."""
    patterns = load_json('pattern_signals.json')['stocks']
    quality = load_json('market_data_quality.json')
    universe = {x['symbol']: x for x in load_json('universe.json')['stocks']}
    lookup = {x['symbol']: x for x in patterns}
    selected = {}

    def add(symbol, reason):
        if symbol in selected:
            if reason not in selected[symbol]['reasons']:
                selected[symbol]['reasons'].append(reason)
            return
        if len(selected) >= MAX_STOCKS:
            return
        selected[symbol] = {'symbol': symbol, 'reasons': [reason], 'reference_price': lookup.get(symbol, {}).get('close'),
                            'fno_eligible': universe.get(symbol, {}).get('fno_eligible')}

    screen_path = DATA / 'fundamental_screen.json'
    screen = load_json('fundamental_screen.json') if screen_path.exists() else {}
    same_session = screen.get('market_session') == quality['latest_completed_session']
    if same_session:
        for item in screen.get('candidates', [])[:min(6, MAX_STOCKS // 5)]:
            add(item['symbol'], 'Independent fundamental screening')

    from .ranking import current_swing, intraday_events
    rolling = load_json('intraday_intelligence.json')
    if rolling.get('window_end') != NOW.isoformat():
        raise RuntimeError('Intraday and options scan window mismatch; run main.py for a complete scan')
    r = {x['symbol']: x for x in rolling['stocks']}
    latest = pd.read_csv(DATA / 'latest_indicators.csv').set_index('symbol').to_dict('index')
    ranked = []
    for item in patterns:
        s = item['symbol']; row = r.get(s, {})
        score, setup, _, _, blockers = current_swing(item, latest.get(s, {}), row)
        unusual, events = intraday_events(row)
        ranked.append((s, score, setup and not blockers, unusual, events))
    for s, _, _, score, _ in sorted(ranked, key=lambda x: (-x[3], x[0])):
        if score >= 30:
            add(s, '24h unusual price or volume activity')
            if sum('24h unusual price or volume activity' in x['reasons'] for x in selected.values()) >= 8:
                break
    for s, score, setup, _, _ in sorted(ranked, key=lambda x: (-x[1], x[0])):
        if setup and score >= 30:
            add(s, 'Developing intraday swing opportunity')
            if sum('Developing intraday swing opportunity' in x['reasons'] for x in selected.values()) >= 10:
                break
    for s, _, _, unusual, _ in sorted(ranked, key=lambda x: (-x[3], x[0])):
        if unusual >= 30:
            add(s, 'Additional high-priority rolling-window research')
    if same_session:
        for item in screen.get('candidates', []):
            add(item['symbol'], 'Fundamental research (historical context)')
    if not selected:
        # Market closed / quiet: keep the enrichment pipeline valid without inventing activity.
        for item in sorted(patterns, key=lambda x: (-(x.get('score') or 0), x['symbol']))[:min(6, MAX_STOCKS)]:
            add(item['symbol'], 'Context only; no current eligible activity')
    for s, item in selected.items():
        primary = r.get(s, {}).get('primary') or {}
        if primary:
            item['reference_price'] = primary['latest_price']
            item['reference_price_timestamp'] = primary['latest_bar_end']
    return list(selected.values())


def recent_sessions(completed, n):
    prices = pd.read_csv(DATA / 'historical_prices.csv.gz', usecols=['symbol', 'date'])
    from .india import BENCHMARK
    dates = sorted(d for d in prices.loc[prices['symbol'] == BENCHMARK, 'date'].astype(str).unique() if d <= completed)
    return dates[-n:]


def load_fo(sessions):
    books, errors = {}, {}
    for d in sessions:
        try:
            books[d] = fo_bhavcopy(d)
            print(f'F&O bhavcopy {d}: {len(books[d])} contracts', flush=True)
        except SourceError as exc:
            errors[d] = str(exc)[:200]
            print(f'[WARNING] F&O bhavcopy {d}: {exc}', flush=True)
    return books, errors


def contract_name(r):
    if r['contract_type'] == 'FUT':
        return f"{r['underlying']} FUT {r['expiry']}"
    return f"{r['underlying']} {r['expiry']} {r['strike']:g} {r['contract_type']}"


def buildup(price_change, oi_change):
    if price_change is None or oi_change is None or price_change == 0 or oi_change == 0:
        return 'NEUTRAL'
    if price_change > 0:
        return 'LONG_BUILDUP' if oi_change > 0 else 'SHORT_COVERING'
    return 'SHORT_BUILDUP' if oi_change > 0 else 'LONG_UNWINDING'


BUILDUP_MEANING = {
    'LONG_BUILDUP': 'Price up with rising open interest: new positions while price rose (often read as bullish).',
    'SHORT_COVERING': 'Price up with falling open interest: shorts closing; rallies can fade once covering ends.',
    'SHORT_BUILDUP': 'Price down with rising open interest: new positions while price fell (often read as bearish).',
    'LONG_UNWINDING': 'Price down with falling open interest: longs exiting.',
    'NEUTRAL': 'No clear price/open-interest relationship.',
}


def analyze_stock(candidate, completed, books):
    symbol = candidate['symbol']
    if candidate.get('fno_eligible') is False:
        return {**candidate, 'status': 'NOT_FNO', 'note': 'Not in NSE F&O segment; no derivatives evidence.'}
    today = books.get(completed)
    if today is None:
        return {**candidate, 'status': 'ERROR', 'error': f'F&O bhavcopy for {completed} unavailable'}
    rows = today[(today['underlying'] == symbol) & (~today['is_index'])]
    if rows.empty:
        return {**candidate, 'status': 'NOT_FNO', 'note': 'No stock derivatives found in the F&O bhavcopy.'}
    rows = rows[rows['expiry'] >= completed]
    futs = rows[rows['contract_type'] == 'FUT'].sort_values('expiry')
    opts = rows[rows['contract_type'].isin(['CE', 'PE'])]
    out = {**candidate, 'status': 'COMPLETED', 'session': completed, 'data_source': 'NSE F&O bhavcopy (UDiFF)',
           'chain_contracts': int(len(opts)), 'futures_contracts': int(len(futs))}

    # Futures build-up (near month).
    if not futs.empty:
        f = futs.iloc[0]
        px = (f['close'] / f['prev_close'] - 1) * 100 if f['prev_close'] else None
        prior_oi = f['open_interest'] - f['oi_change']
        oi_pct = (f['oi_change'] / prior_oi * 100) if prior_oi and prior_oi > 0 else None
        kind = buildup(px, f['oi_change'])
        out['futures'] = {'contract': contract_name(f), 'close': numeric(f['close']), 'price_change_pct': numeric(round(px, 3)) if px is not None else None,
                          'open_interest': numeric(f['open_interest']), 'oi_change': numeric(f['oi_change']),
                          'oi_change_pct': numeric(round(oi_pct, 3)) if oi_pct is not None else None,
                          'buildup': kind, 'meaning': BUILDUP_MEANING[kind], 'lot_size': numeric(f['lot_size'])}

    if not opts.empty:
        ce, pe = opts[opts['contract_type'] == 'CE'], opts[opts['contract_type'] == 'PE']
        ce_oi, pe_oi = ce['open_interest'].sum(), pe['open_interest'].sum()
        ce_vol, pe_vol = ce['volume'].sum(), pe['volume'].sum()
        out['pcr_oi'] = round(pe_oi / ce_oi, 3) if ce_oi else None
        out['pcr_volume'] = round(pe_vol / ce_vol, 3) if ce_vol else None
        out['option_turnover_inr'] = numeric(round(opts['turnover_inr'].sum(), 2))
        near = opts['expiry'].min()
        n = opts[opts['expiry'] == near]
        nce, npe = n[n['contract_type'] == 'CE'], n[n['contract_type'] == 'PE']
        out['near_expiry'] = near
        out['underlying_price'] = numeric(n['underlying_price'].dropna().iloc[0]) if n['underlying_price'].notna().any() else None
        if not nce.empty and nce['open_interest'].max() > 0:
            r = nce.loc[nce['open_interest'].idxmax()]
            out['max_call_oi_strike'] = {'strike': numeric(r['strike']), 'open_interest': numeric(r['open_interest']), 'read_as': 'possible resistance'}
        if not npe.empty and npe['open_interest'].max() > 0:
            r = npe.loc[npe['open_interest'].idxmax()]
            out['max_put_oi_strike'] = {'strike': numeric(r['strike']), 'open_interest': numeric(r['open_interest']), 'read_as': 'possible support'}
        adds = opts.sort_values('oi_change', ascending=False).head(4)
        out['largest_oi_additions'] = [{'contract': contract_name(r), 'oi_change': numeric(r['oi_change']), 'open_interest': numeric(r['open_interest']),
                                        'close': numeric(r['close']), 'volume': numeric(r['volume'])} for _, r in adds.iterrows() if r['oi_change'] > 0]

        # Contract volume vs its own average over earlier sessions.
        key = ['contract_type', 'expiry', 'strike']
        history = [books[d][(books[d]['underlying'] == symbol) & (~books[d]['is_index'])] for d in books if d < completed]
        unusual = []
        if history:
            base = pd.concat(history).groupby(key)['volume'].mean().rename('avg_volume')
            merged = opts.join(base, on=key)
            merged = merged[(merged['avg_volume'] > 0) & (merged['volume'] > 0)]
            merged['relative_volume'] = merged['volume'] / merged['avg_volume']
            hits = merged[(merged['relative_volume'] >= 3) & (merged['turnover_inr'] >= THRESH['options_turnover_unusual'] / 10)]
            for _, r in hits.sort_values('turnover_inr', ascending=False).head(5).iterrows():
                unusual.append({'contract': contract_name(r), 'type': r['contract_type'], 'strike': numeric(r['strike']),
                                'expiration': r['expiry'], 'date': completed, 'volume': numeric(r['volume']),
                                'relative_volume': numeric(round(r['relative_volume'], 2)), 'turnover_inr': numeric(r['turnover_inr']),
                                'open_interest': numeric(r['open_interest']), 'open_interest_date': completed})
        out['baseline_sessions'] = len(history)
        out['unusual_volume_contracts'] = unusual
        out['unusual_volume_count'] = len(unusual)
        out['unusual_turnover_inr'] = numeric(round(sum(x['turnover_inr'] or 0 for x in unusual), 2))
    out['interpretation'] = ('End-of-day exchange data. OI and volume do not show who bought or sold; '
                             'calls/puts do not prove direction; turnover is gross premium, not net inflow.')
    return out


def run_options_engine():
    print('=' * 65 + '\nSTOCK INTELLIGENCE INDIA - F&O INTELLIGENCE\n' + '=' * 65)
    candidates = select_candidates()
    completed = load_json('market_data_quality.json')['latest_completed_session']
    sessions = recent_sessions(completed, LOOKBACK_SESSIONS + 1)
    need_fo = any(c.get('fno_eligible') is not False for c in candidates)
    books, errors = load_fo(sessions) if need_fo else ({}, {})
    cutoff = session_close(date.fromisoformat(completed)).astimezone(IST)
    results = []
    for i, c in enumerate(candidates, 1):
        try:
            res = analyze_stock(c, completed, books)
        except (KeyError, ValueError, TypeError) as exc:
            res = {**c, 'status': 'ERROR', 'error': f'{type(exc).__name__}: {exc}'[:200]}
        results.append(res)
        fut = (res.get('futures') or {}).get('buildup', '-')
        print(f"[{i}/{len(candidates)}] {c['symbol']}: {res['status']} | build-up {fut} | PCR {res.get('pcr_oi', '-')} | unusual contracts {res.get('unusual_volume_count', 0)}")
    output = {'generated_at': utc_now().isoformat(), 'historical_data_cutoff': cutoff.isoformat(),
              'window_start': START.isoformat(), 'window_end': NOW.isoformat(), 'completed_market_session': completed,
              'fo_sessions_loaded': sorted(books), 'fo_errors': errors,
              'candidate_count': len(candidates), 'processed_count': len(results),
              'scan_complete': len(results) == len(candidates), 'stocks': results}
    write_json(DATA / 'options_intelligence.json', output)
    print(f"F&O analyzed: {sum(r['status'] == 'COMPLETED' for r in results)} | not F&O: {sum(r['status'] == 'NOT_FNO' for r in results)} | errors: {sum(r['status'] == 'ERROR' for r in results)}")
    print('Saved: data/options_intelligence.json')
    return output


if __name__ == '__main__':
    run_options_engine()
