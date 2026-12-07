"""Stock Intelligence: fundamental, earnings and ownership evidence.
Run from the project root: python -m src.fundamentals
"""
import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .intelligence import (
    get_json, FINNHUB, FINNHUB_HEADERS, SEC_HEADERS
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
NY = ZoneInfo('America/New_York')

METRICS = {
    'pe_ttm': ['peTTM', 'peNormalizedAnnual'],
    'price_to_sales_ttm': ['psTTM'],
    'price_to_book': ['pbQuarterly', 'pbAnnual'],
    'revenue_growth_ttm_yoy_pct': ['revenueGrowthTTMYoy'],
    'eps_growth_ttm_yoy_pct': ['epsGrowthTTMYoy'],
    'net_margin_ttm_pct': ['netProfitMarginTTM'],
    'operating_margin_ttm_pct': ['operatingMarginTTM'],
    'gross_margin_ttm_pct': ['grossMarginTTM'],
    'roe_ttm_pct': ['roeTTM'],
    'current_ratio': ['currentRatioQuarterly', 'currentRatioAnnual'],
    'total_debt_to_equity': ['totalDebt/totalEquityQuarterly', 'totalDebt/totalEquityAnnual'],
    'beta': ['beta'],
    'dividend_yield_pct': ['dividendYieldIndicatedAnnual'],
    'free_cash_flow_per_share_ttm': ['freeCashFlowPerShareTTM'],
}
# Annual flow facts and point-in-time balance sheet facts are kept separate.
ANNUAL = {
    'revenue': ['RevenueFromContractWithCustomerExcludingAssessedTax', 'Revenues', 'SalesRevenueNet'],
    'net_income': ['NetIncomeLoss', 'ProfitLoss'],
    'operating_cash_flow': ['NetCashProvidedByUsedInOperatingActivities'],
    'capital_expenditure': ['PaymentsToAcquirePropertyPlantAndEquipment'],
}
BALANCE = {
    'cash_and_equivalents': ['CashAndCashEquivalentsAtCarryingValue'],
    'assets': ['Assets'],
    'liabilities': ['Liabilities'],
    'equity': ['StockholdersEquity', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'],
    'long_term_debt_noncurrent': ['LongTermDebtNoncurrent'],
    'long_term_debt_current': ['LongTermDebtCurrent'],
}
FORMS = {'10-K', '10-K/A', '10-Q', '10-Q/A', '20-F', '20-F/A', '40-F', '40-F/A'}


def number(value):
    if isinstance(value, bool):
        return None
    try:
        val = float(value)
        return val if math.isfinite(val) else None
    except (TypeError, ValueError, OverflowError):
        return None


def finnhub(path, **params):
    return get_json(FINNHUB + path, FINNHUB_HEADERS, params, pace=1.2)


def extract_metrics(payload):
    raw = payload.get('metric', {}) if isinstance(payload, dict) else {}
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for name, keys in METRICS.items():
        out[name] = None
        for key in keys:
            value = number(raw.get(key))
            if value is not None:
                out[name] = {'value': value, 'provider_field': key}
                break
    # Do not label a normalized annual P/E as TTM.
    pe = out['pe_ttm']
    if pe and pe['provider_field'] != 'peTTM':
        out['pe_normalized_annual'] = pe
        out['pe_ttm'] = None
    return out


def extract_facts(payload, concepts, annual, today):
    facts = payload.get('facts', {}).get('us-gaap', {})
    results = {}
    for label, tags in concepts.items():
        candidates = []
        for priority, tag in enumerate(tags):
            for row in facts.get(tag, {}).get('units', {}).get('USD', []):
                if row.get('form') not in FORMS:
                    continue
                filed, end, start = row.get('filed'), row.get('end'), row.get('start')
                if not filed or not end or filed > today or end > today:
                    continue
                value = number(row.get('val'))
                if value is None:
                    continue
                if annual:
                    if not start or row.get('form') not in {'10-K','10-K/A','20-F','20-F/A','40-F','40-F/A'}:
                        continue
                    try:
                        days = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days
                    except ValueError:
                        continue
                    if not 330 <= days <= 400:
                        continue
                elif start:
                    continue
                candidates.append((end, -priority, filed, {
                    'value_usd': value, 'concept': tag, 'start': start,
                    'end': end, 'filed': filed, 'form': row.get('form'),
                    'accession_number': row.get('accn'),
                }))
        # Prefer latest reporting period, then preferred tag, then latest filing.
        results[label] = max(candidates, key=lambda x: x[:3])[3] if candidates else None
    return results


def sec_financials(cik, today):
    if not cik or not str(cik).isdigit():
        return {'status': 'CIK_NOT_FOUND'}
    url = f'https://data.sec.gov/api/xbrl/companyfacts/CIK{str(cik).zfill(10)}.json'
    payload, err = get_json(url, SEC_HEADERS, pace=0.3)
    if err or not isinstance(payload, dict):
        return {'status': 'UNAVAILABLE', 'error': err or 'Invalid response', 'source_url': url}
    annual = extract_facts(payload, ANNUAL, True, today)
    balance = extract_facts(payload, BALANCE, False, today)
    stale_balance = {}
    latest_balance_date = max((v["end"] for v in balance.values() if v), default=None)
    for name, fact in balance.items():
        if fact and (datetime.fromisoformat(today) - datetime.fromisoformat(fact["end"])).days > 180:
            stale_balance[name] = fact
            balance[name] = None
        elif fact and latest_balance_date and fact["end"] != latest_balance_date:
            stale_balance[name] = fact
            balance[name] = None
    ocf, capex = annual['operating_cash_flow'], annual['capital_expenditure']
    fcf = None
    if ocf and capex and (ocf['start'], ocf['end']) == (capex['start'], capex['end']) and capex['value_usd'] >= 0:
        fcf = {'value_usd': ocf['value_usd'] - capex['value_usd'],
               'start': ocf['start'], 'end': ocf['end'],
               'method': 'Annual operating cash flow minus reported PP&E purchases'}
    return {'status': 'AVAILABLE' if any(annual.values()) or any(balance.values()) else 'NO_SUPPORTED_FACTS',
            'source_url': url, 'annual': annual, 'balance_sheet': balance, 'older_balance_facts_excluded': stale_balance,
            'annual_free_cash_flow_estimate': fcf,
            'note': 'USD US-GAAP facts only; periods may differ. Missing tags are not zero.'}


def insider_summary(payload, today):
    rows = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {'status': 'INVALID_RESPONSE', 'transactions': []}
    selected = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get('transactionCode') or '').upper()
        if code not in {'P', 'S'}:
            continue
        filing = row.get('filingDate')
        trade_date = row.get('transactionDate')
        if not filing or not trade_date or filing > today or trade_date > today or trade_date < (datetime.fromisoformat(today)-timedelta(days=90)).date().isoformat():
            continue
        change = number(row.get('change'))
        price = number(row.get('transactionPrice'))
        # Preserve source direction; do not turn inconsistent signs into purchases.
        shares = abs(change) if change is not None else None
        consistent = change is not None and ((code == 'P' and change > 0) or (code == 'S' and change < 0))
        amount = shares * price if consistent and price is not None and price > 0 else None
        identity = (row.get('name'), code, filing, trade_date, change, price, row.get('share'))
        if identity in seen:
            continue
        seen.add(identity)
        selected.append({'name': row.get('name'), 'code': code,
                         'type': 'PURCHASE' if code == 'P' else 'SALE',
                         'transaction_date': trade_date, 'filing_date': filing,
                         'reported_share_change': change, 'price_per_share': price,
                         'estimated_transaction_value': amount,
                         'direction_consistent': consistent})
    selected.sort(key=lambda r: (r['filing_date'], r['transaction_date']), reverse=True)
    counts = Counter(r['type'] for r in selected)
    return {'status': 'AVAILABLE' if rows else 'NO_RECORDS_RETURNED',
            'source_record_count': len(rows), 'purchase_records': counts['PURCHASE'],
            'sale_records': counts['SALE'],
            'purchase_value_estimate': sum(r['estimated_transaction_value'] for r in selected if r['type'] == 'PURCHASE' and r['estimated_transaction_value'] is not None) if any(r['type'] == 'PURCHASE' and r['estimated_transaction_value'] is not None for r in selected) else None,
            'sale_value_estimate': sum(r['estimated_transaction_value'] for r in selected if r['type'] == 'SALE' and r['estimated_transaction_value'] is not None) if any(r['type'] == 'SALE' and r['estimated_transaction_value'] is not None for r in selected) else None,
            'transactions': selected,
            'note': 'P/S are reported purchase/sale codes (open-market or private); estimated values cover priced consistent records only. Amendments and duplicate disclosures require verification.'}


def run_fundamentals_engine():
    now = datetime.now(timezone.utc)
    today = now.astimezone(NY).date()
    day = today.isoformat()
    source = json.loads((DATA / 'company_intelligence.json').read_text(encoding='utf-8'))
    if not source.get('scan_complete'):
        raise RuntimeError('Complete src.intelligence before running fundamentals.')
    results = []
    dest = DATA / 'fundamental_intelligence.json'
    candidates = source['stocks']
    print('STOCK INTELLIGENCE - FUNDAMENTALS AND OWNERSHIP')
    print(f'Research candidates: {len(candidates)}')
    for index, item in enumerate(candidates, 1):
        symbol = item['symbol']
        print(f'\n[{index}/{len(candidates)}] {symbol}')
        profile, e1 = finnhub('/stock/profile2', symbol=symbol)
        metric, e2 = finnhub('/stock/metric', symbol=symbol, metric='all')
        insider, e3 = finnhub('/stock/insider-transactions', symbol=symbol, **{'from': (today-timedelta(days=90)).isoformat(), 'to': day})
        earnings, e4 = finnhub('/calendar/earnings', symbol=symbol, **{'from': day, 'to': (today+timedelta(days=90)).isoformat()})
        profile = profile if isinstance(profile, dict) else {}
        cap = number(profile.get('marketCapitalization'))
        metrics = extract_metrics(metric)
        trades = {'status': 'UNAVAILABLE', 'error': e3, 'transactions': []} if e3 else insider_summary(insider, day)
        calendar = earnings.get('earningsCalendar') if isinstance(earnings, dict) else None
        dates = [r for r in calendar if isinstance(r, dict) and r.get('symbol') == symbol and day <= str(r.get('date') or '') <= (today+timedelta(days=90)).isoformat()] if isinstance(calendar, list) else []
        dates.sort(key=lambda x: x['date'])
        sec = item.get('sec') or {}
        financials = sec_financials(sec.get('cik'), day)
        ownership = [r for r in sec.get('filings', []) if '13D' in str(r.get('form')) or '13G' in str(r.get('form'))]
        available = sum(v is not None for v in metrics.values())
        result = {'symbol': symbol, 'profile': {'name': profile.get('name'), 'industry': profile.get('finnhubIndustry'), 'currency': profile.get('currency'), 'market_cap_provider_millions': cap, 'market_cap_currency_note': 'Reported provider value in millions; verify currency before comparison.'},
                  'metrics': metrics, 'metric_count': available,
                  'metric_status': 'AVAILABLE' if available else 'UNAVAILABLE' if e2 else 'NO_SUPPORTED_METRICS',
                  'insider_90d': trades,
                  'earnings_calendar': {'status': 'AVAILABLE' if dates else 'UNAVAILABLE' if e4 or not isinstance(calendar, list) else 'NO_EVENTS_RETURNED', 'events': dates},
                  'sec_financials': financials,
                  'ownership': {'recent_13d_13g_filings': ownership, 'filing_lookup_status': sec.get('status'), 'institutional_13f_status': 'SEPARATE_MODULE'},
                  'source_errors': {'profile': e1, 'metrics': e2, 'insider': e3, 'earnings': e4}}
        results.append(result)
        print(f'Metrics available: {available} | SEC financials: {financials["status"]}')
        print(f'Insider P/S records: {trades.get("purchase_records", "N/A")}/{trades.get("sale_records", "N/A")} | Next earnings: {dates[0]["date"] if dates else "Not returned"}')
        print(f'Recent 13D/G filing records: {len(ownership)}')
        output = {'generated_at': now.isoformat(), 'completed_market_session': source.get('completed_market_session'), 'candidate_count': len(candidates), 'processed_count': len(results), 'scan_complete': len(results) == len(candidates), 'stocks': results}
        tmp = dest.with_suffix('.tmp')
        tmp.write_text(json.dumps(output, indent=2, allow_nan=False), encoding='utf-8')
        tmp.replace(dest)
    print('\n' + '='*65)
    print('FUNDAMENTAL AND OWNERSHIP INTELLIGENCE SUMMARY')
    print('='*65)
    print('Stocks processed:', len(results))
    print('Stocks with financial metrics:', sum(r['metric_count'] > 0 for r in results))
    print('Stocks with SEC financial facts:', sum(r['sec_financials']['status'] == 'AVAILABLE' for r in results))
    print('Stocks with insider purchase records:', sum(r['insider_90d'].get('purchase_records', 0) > 0 for r in results))
    print('Stocks with upcoming earnings dates:', sum(bool(r['earnings_calendar']['events']) for r in results))
    print('Stocks with recent 13D/G filing records:', sum(bool(r['ownership']['recent_13d_13g_filings']) for r in results))
    print('Institutional 13F holdings comparison: see separate institutional stage')
    print('Saved: data/fundamental_intelligence.json')
    return results


if __name__ == '__main__':
    run_fundamentals_engine()
