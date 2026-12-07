"""Institutional activity for Indian markets: FII/DII cash flows and bulk/block deals.

Run: python -m src.institutional
- Bulk deals (>0.5% of a company's shares in a day) and block deals from NSE archive files,
  matched to universe stocks by NSE symbol (exact, no guessing).
- Market-wide FII/FPI and DII net buying from the NSE website API (optional).
A deal shows a disclosed trade by a named client on one day. It does not reveal the reason,
the client's total position, or whether the position is still held.
"""
import json

from .india import DATA, SETTINGS, SourceError, bulk_block_deals, nse, num, utc_now, write_json

CONFIG = SETTINGS['institutional']


def fii_dii():
    try:
        rows = nse().get('/api/fiidiiTradeReact')
    except SourceError as exc:
        return {'status': 'UNAVAILABLE', 'error': str(exc)}
    out = []
    for r in rows if isinstance(rows, list) else []:
        out.append({'category': str(r.get('category', '')).replace('*', '').strip(), 'date': r.get('date'),
                    'buy_value_inr_crore': num(r.get('buyValue')), 'sell_value_inr_crore': num(r.get('sellValue')),
                    'net_value_inr_crore': num(r.get('netValue'))})
    return {'status': 'AVAILABLE' if out else 'EMPTY', 'rows': out,
            'note': 'Provisional exchange data for the cash market, INR crore. Market-wide, not stock-level.'}


def run():
    universe = {x['symbol'] for x in json.loads((DATA / 'universe.json').read_text())['stocks']}
    deals, errors = bulk_block_deals() if CONFIG.get('enabled', True) else ([], {'all': 'disabled'})
    floor = CONFIG.get('deal_value_floor_inr', 0)
    matches = {}
    for d in deals:
        if d['symbol'] in universe and (d['value_inr'] or 0) >= floor:
            matches.setdefault(d['symbol'], []).append(d)
    for rows in matches.values():
        rows.sort(key=lambda x: -(x['value_inr'] or 0))
    flows = fii_dii() if CONFIG.get('enabled', True) else {'status': 'DISABLED'}
    status = 'DISABLED' if not CONFIG.get('enabled', True) else 'SAMPLED_AVAILABLE' if deals else 'UNAVAILABLE'
    output = {'generated_at': utc_now().isoformat(), 'status': status, 'deal_count': len(deals), 'deal_errors': errors,
              'ticker_matches': matches, 'fii_dii': flows,
              'note': ('NSE bulk/block deals for the latest published day, matched by exact NSE symbol. '
                       'A buy deal is one disclosed trade, not proof of a continuing position or of future buying.')}
    write_json(DATA / 'institutional_intelligence.json', output)
    print('Deals:', len(deals), '| universe matches:', len(matches), '| FII/DII:', flows.get('status'), '| status:', status)
    return output


if __name__ == '__main__':
    run()
