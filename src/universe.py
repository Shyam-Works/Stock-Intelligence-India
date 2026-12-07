"""Build the NSE stock universe: NIFTY index constituents filtered by price and liquidity.

Run: python -m src.universe
Sources: niftyindices.com constituent CSV (NSE archive fallback) and the official NSE
end-of-day bhavcopy for price/turnover. F&O eligibility comes from the NSE F&O bhavcopy.
"""
from datetime import timedelta

import pandas as pd

from .india import (DATA, SETTINGS, SourceError, equity_bhavcopy, fo_bhavcopy, index_constituents,
                    ist_now, is_trading_day, utc_now, write_json)

CONFIG = SETTINGS['universe']


def recent_bhavcopy(loader, max_days=10):
    """Most recent published file at or before today (IST). Returns (date, data)."""
    today = ist_now().date()
    errors = []
    for offset in range(max_days):
        day = today - timedelta(days=offset)
        if not is_trading_day(day):
            continue
        try:
            return day.isoformat(), loader(day.isoformat())
        except SourceError as exc:
            errors.append(str(exc)[:120])
    raise SourceError('No recent NSE file: ' + ' | '.join(errors[-3:]))


def fno_underlyings():
    try:
        day, fo = recent_bhavcopy(fo_bhavcopy)
        stocks = fo[~fo['is_index']]
        return day, set(stocks['underlying'].unique()), None
    except SourceError as exc:
        return None, set(), str(exc)


def build_universe():
    print('=' * 60 + '\nSTOCK INTELLIGENCE INDIA - UNIVERSE\n' + '=' * 60)
    members, source = index_constituents(CONFIG['index_file'])
    print(f"{CONFIG['index_label']} constituents: {len(members)} ({source})")

    bhav_date, bhav_error, bhav = None, None, None
    try:
        bhav_date, (bhav, bhav_source) = recent_bhavcopy(equity_bhavcopy)
        print(f'NSE bhavcopy for liquidity filter: {bhav_date} ({bhav_source})')
    except SourceError as exc:
        bhav_error = str(exc)
        print(f'[WARNING] Liquidity filter unavailable; keeping all constituents. {bhav_error}')

    fo_date, fno, fo_error = fno_underlyings()
    print(f'F&O stocks: {len(fno)}' + (f' ({fo_date})' if fo_date else f' (unavailable: {fo_error})'))

    stocks, excluded = [], {}
    for row in members.itertuples(index=False):
        symbol = str(row.symbol).strip()
        item = {'symbol': symbol, 'name': row.name, 'sector': row.industry, 'industry': row.industry,
                'isin': row.isin, 'source': CONFIG['index_label'].upper().replace(' ', '_'),
                'market_cap': None, 'fno_eligible': symbol in fno if fno else None}
        if bhav is not None:
            if symbol not in bhav.index:
                excluded[symbol] = 'Not in latest bhavcopy (suspended or renamed?)'
                continue
            b = bhav.loc[symbol]
            price, turnover = b['close'], b['turnover_inr']
            if pd.isna(price) or price < CONFIG['minimum_price']:
                excluded[symbol] = f'Price below ₹{CONFIG["minimum_price"]}'
                continue
            if pd.isna(turnover) or turnover < CONFIG['minimum_daily_turnover_inr']:
                excluded[symbol] = 'Daily turnover below minimum'
                continue
            item.update(reference_price=float(price), reference_volume=float(b['volume']),
                        turnover_inr=float(turnover),
                        delivery_pct=None if pd.isna(b['delivery_pct']) else float(b['delivery_pct']))
        stocks.append(item)
    if not stocks:
        raise RuntimeError('Universe empty after filters')

    result = {
        'generated_at': utc_now().isoformat(), 'exchange': 'NSE', 'currency': 'INR',
        'index': CONFIG['index_label'], 'index_source': source,
        'market_reference_date': bhav_date, 'liquidity_filter_applied': bhav is not None,
        'liquidity_filter_error': bhav_error, 'fno_reference_date': fo_date, 'fno_error': fo_error,
        'index_count': len(members), 'total_count': len(stocks), 'excluded_count': len(excluded),
        'excluded': excluded,
        # Kept for pipeline compatibility: index membership needs no per-company profile checks.
        'additional_coverage_complete': bhav is not None, 'pending_profile_checks': 0,
        'stocks': sorted(stocks, key=lambda x: x['symbol']),
    }
    write_json(DATA / 'universe.json', result)
    pd.DataFrame(result['stocks']).to_csv(DATA / 'universe.csv', index=False)
    print(f"Universe: {len(stocks)} stocks | excluded: {len(excluded)} | F&O eligible: {sum(bool(s['fno_eligible']) for s in stocks)}")
    print('Saved: data/universe.json, data/universe.csv')
    return result


if __name__ == '__main__':
    build_universe()
