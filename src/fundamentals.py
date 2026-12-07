"""Fundamentals, earnings dates and insider (SEBI PIT) disclosures for the research shortlist.

Run: python -m src.fundamentals
- Metrics: Yahoo Finance company data (INR). Provider fields are recorded next to every value.
- Earnings/board meetings: Yahoo calendar, NSE event calendar when reachable.
- Insider trades: NSE SEBI (Prohibition of Insider Trading) disclosures when reachable.
"""
import json
from collections import Counter
from datetime import date, datetime, timedelta

import pandas as pd

from .india import DATA, IST, SourceError, nse, num, utc_now, write_json, yf_ticker

NY = IST  # Backward-compatible alias.

# name -> (Yahoo info field, multiplier). Yahoo gives growth/margins as fractions and
# debtToEquity as a percentage; convert to the units the ranking engine expects.
METRICS = {
    'pe_ttm': ('trailingPE', 1),
    'forward_pe': ('forwardPE', 1),
    'price_to_sales_ttm': ('priceToSalesTrailing12Months', 1),
    'price_to_book': ('priceToBook', 1),
    'revenue_growth_ttm_yoy_pct': ('revenueGrowth', 100),
    'eps_growth_ttm_yoy_pct': ('earningsGrowth', 100),
    'net_margin_ttm_pct': ('profitMargins', 100),
    'operating_margin_ttm_pct': ('operatingMargins', 100),
    'gross_margin_ttm_pct': ('grossMargins', 100),
    'roe_ttm_pct': ('returnOnEquity', 100),
    'current_ratio': ('currentRatio', 1),
    'total_debt_to_equity': ('debtToEquity', 0.01),
    'beta': ('beta', 1),
    'dividend_yield_pct': ('dividendYield', 1),
    'promoter_insider_holding_pct': ('heldPercentInsiders', 100),
    'institutional_holding_pct': ('heldPercentInstitutions', 100),
}


def number(value):
    return num(value)


def extract_metrics(info):
    info = info if isinstance(info, dict) else {}
    out = {}
    for name, (field, mult) in METRICS.items():
        v = number(info.get(field))
        out[name] = {'value': round(v * mult, 4), 'provider_field': field} if v is not None else None
    fcf, shares = number(info.get('freeCashflow')), number(info.get('sharesOutstanding'))
    out['free_cash_flow_per_share_ttm'] = {'value': round(fcf / shares, 4), 'provider_field': 'freeCashflow/sharesOutstanding'} if fcf is not None and shares else None
    return out


def annual_fcf(ticker):
    try:
        cf = ticker.cashflow
    except Exception as exc:
        return {'status': 'UNAVAILABLE', 'error': type(exc).__name__}
    if cf is None or cf.empty:
        return {'status': 'UNAVAILABLE'}
    row = next((cf.loc[k] for k in ('Free Cash Flow', 'FreeCashFlow') if k in cf.index), None)
    if row is None:
        return {'status': 'UNAVAILABLE'}
    row = row.dropna()
    if row.empty:
        return {'status': 'UNAVAILABLE'}
    end = pd.Timestamp(row.index[0]).date().isoformat()
    return {'status': 'AVAILABLE', 'annual_free_cash_flow_estimate': {'value': float(row.iloc[0]), 'currency': 'INR', 'end': end}}


def earnings_events(ticker, symbol, today):
    events, errors = [], {}
    try:
        cal = ticker.calendar or {}
        dates = cal.get('Earnings Date') if isinstance(cal, dict) else None
        for d in dates or []:
            d = pd.Timestamp(d).date()
            if today <= d <= today + timedelta(days=90):
                events.append({'date': d.isoformat(), 'source': 'Yahoo', 'epsEstimate': number(cal.get('Earnings Average'))})
    except Exception as exc:
        errors['yahoo'] = type(exc).__name__
    try:
        rows = nse().get('/api/event-calendar', {'index': 'equities', 'symbol': symbol})
        for r in rows if isinstance(rows, list) else []:
            try:
                d = datetime.strptime(r.get('date', ''), '%d-%b-%Y').date()
            except ValueError:
                continue
            if today <= d <= today + timedelta(days=90):
                events.append({'date': d.isoformat(), 'source': 'NSE board meeting', 'purpose': r.get('purpose') or r.get('bm_desc')})
    except SourceError as exc:
        errors['nse'] = str(exc)
    events.sort(key=lambda x: x['date'])
    return {'status': 'AVAILABLE' if events else 'NO_EVENTS_RETURNED' if len(errors) < 2 else 'UNAVAILABLE', 'events': events, 'errors': errors}


def parse_nse_date(value):
    text = str(value or '').strip()
    for candidate, fmt in ((text, '%d-%b-%Y'), (text[:11], '%d-%b-%Y'), (text[:10], '%d-%m-%Y'), (text[:10], '%Y-%m-%d')):
        try:
            return datetime.strptime(candidate, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def insider_summary(payload, today):
    """NSE PIT disclosures -> purchases/sales in the last 90 days. `today` is an ISO date."""
    rows = payload.get('data') if isinstance(payload, dict) else payload if isinstance(payload, list) else None
    if not isinstance(rows, list):
        return {'status': 'INVALID_RESPONSE', 'transactions': []}
    start = (date.fromisoformat(today) - timedelta(days=90)).isoformat()
    selected, seen = [], set()
    skipped = Counter()
    pledges = Counter()
    latest_disclosure = None
    for r in rows:
        if not isinstance(r, dict):
            skipped['not_a_record'] += 1
            continue
        kind = str(r.get('tdpTransactionType') or r.get('acqMode') or '').upper()
        side = 'PURCHASE' if 'BUY' in kind or 'ACQUI' in kind or 'PURCHASE' in kind else 'SALE' if 'SELL' in kind or 'DISPOS' in kind or 'SALE' in kind else None
        filed_any = parse_nse_date(r.get('intimDt') or r.get('date'))
        if filed_any and filed_any <= today and (latest_disclosure is None or filed_any > latest_disclosure):
            latest_disclosure = filed_any
        if side is None:
            skipped['type:' + kind[:30]] += 1
            # Promoter share pledges are an India-specific risk signal; count recent ones separately.
            if 'PLEDGE' in kind and filed_any and start <= filed_any <= today:
                pledges['REVOKE' if 'REVOK' in kind or 'RELEASE' in kind else 'CREATE' if 'INVOK' not in kind else 'INVOKE'] += 1
            continue

        iso = parse_nse_date
        traded, filed = iso(r.get('acqfromDt') or r.get('date')), iso(r.get('intimDt') or r.get('date'))
        if not traded or not filed:
            skipped['unparsed_date'] += 1
            continue
        if traded < start or traded > today or filed > today:
            skipped['outside_90d'] += 1
            continue
        qty, value = number(r.get('secAcq')), number(r.get('secVal'))
        identity = (r.get('acqName'), side, traded, qty, value)
        if identity in seen:
            continue
        seen.add(identity)
        selected.append({'name': r.get('acqName'), 'category': r.get('personCategory'), 'type': side, 'mode': r.get('acqMode'),
                         'transaction_date': traded, 'filing_date': filed, 'quantity': qty, 'estimated_transaction_value': value})
    selected.sort(key=lambda x: (x['filing_date'], x['transaction_date']), reverse=True)
    counts = Counter(x['type'] for x in selected)

    def total(kind):
        vals = [x['estimated_transaction_value'] for x in selected if x['type'] == kind and x['estimated_transaction_value'] is not None]
        return sum(vals) if vals else None
    return {'status': 'AVAILABLE' if rows else 'NO_RECORDS_RETURNED', 'source_record_count': len(rows),
            'purchase_records': counts['PURCHASE'], 'sale_records': counts['SALE'],
            'purchase_value_estimate': total('PURCHASE'), 'sale_value_estimate': total('SALE'), 'transactions': selected,
            'skipped_reasons': dict(skipped.most_common(8)),
            'latest_disclosure_date': latest_disclosure,
            'pledge_events_90d': dict(pledges),
            'sample_raw_record': next(({k: r.get(k) for k in list(r)[:25]} for r in rows if isinstance(r, dict)), None),
            'note': 'SEBI PIT disclosures (promoters, directors, designated persons). Pledges, ESOP allotments and inter-se transfers need checking; values are INR as reported.'}


def insider_trades(symbol, today):
    d = date.fromisoformat(today)
    attempts = [{'index': 'equities', 'symbol': symbol, 'from_date': (d - timedelta(days=90)).strftime('%d-%m-%Y'), 'to_date': d.strftime('%d-%m-%Y')},
                {'index': 'equities', 'symbol': symbol}]
    result, shape = None, []
    for params in attempts:
        try:
            payload = nse().get('/api/corporates-pit', params)
        except SourceError as exc:
            return {'status': 'UNAVAILABLE', 'error': str(exc), 'transactions': []}
        shape.append(type(payload).__name__ + (':' + ','.join(sorted(payload)[:8]) if isinstance(payload, dict) else f':{len(payload)}' if isinstance(payload, list) else ''))
        result = insider_summary(payload, today)
        if result.get('source_record_count'):
            break
    result['response_shape'] = shape  # diagnostics: lets us see what NSE actually returned
    return result


def run_fundamentals_engine():
    now = utc_now()
    today = now.astimezone(IST).date()
    day = today.isoformat()
    source = json.loads((DATA / 'company_intelligence.json').read_text(encoding='utf-8'))
    if not source.get('scan_complete'):
        raise RuntimeError('Complete src.intelligence before running fundamentals.')
    candidates = source['stocks']
    dest = DATA / 'fundamental_intelligence.json'
    print('STOCK INTELLIGENCE INDIA - FUNDAMENTALS AND INSIDERS')
    results = []
    for i, item in enumerate(candidates, 1):
        s = item['symbol']
        ticker = yf_ticker(s)
        try:
            info, e_info = ticker.info or {}, None
        except Exception as exc:
            info, e_info = {}, type(exc).__name__
        metrics = extract_metrics(info)
        available = sum(v is not None for k, v in metrics.items() if k not in ('promoter_insider_holding_pct', 'institutional_holding_pct'))
        cap = number(info.get('marketCap'))
        fin = annual_fcf(ticker)
        trades = insider_trades(s, day)
        cal = earnings_events(ticker, s, today)
        filings = (item.get('exchange_filings') or {}).get('filings', [])
        holding_filings = [f for f in filings if any(k in str(f.get('form', '')).lower() for k in ('shareholding', 'sast', 'substantial', 'pledge', 'encumbrance'))]
        results.append({'symbol': s,
                        'profile': {'name': info.get('longName') or info.get('shortName'), 'industry': info.get('industry'), 'sector': info.get('sector'),
                                    'currency': info.get('financialCurrency') or info.get('currency') or 'INR',
                                    'market_cap_inr_crore': round(cap / 1e7, 2) if cap else None},
                        'metrics': metrics, 'metric_count': available,
                        'metric_status': 'AVAILABLE' if available else 'UNAVAILABLE' if e_info else 'NO_SUPPORTED_METRICS',
                        'insider_90d': trades, 'earnings_calendar': cal, 'financials': fin,
                        'ownership': {'promoter_insider_holding_pct': (metrics.get('promoter_insider_holding_pct') or {}).get('value'),
                                      'institutional_holding_pct': (metrics.get('institutional_holding_pct') or {}).get('value'),
                                      'recent_holding_filings': holding_filings},
                        'source_errors': {'yahoo_info': e_info, 'insider': trades.get('error'), 'earnings': cal.get('errors') or None}})
        print(f"[{i}/{len(candidates)}] {s}: metrics {available} | insider P/S {trades.get('purchase_records', 'N/A')}/{trades.get('sale_records', 'N/A')} | next result {cal['events'][0]['date'] if cal['events'] else '-'}")
        write_json(dest, {'generated_at': now.isoformat(), 'completed_market_session': source.get('completed_market_session'),
                          'candidate_count': len(candidates), 'processed_count': len(results),
                          'scan_complete': len(results) == len(candidates), 'stocks': results})
    print('Saved: data/fundamental_intelligence.json')
    return results


if __name__ == '__main__':
    run_fundamentals_engine()
