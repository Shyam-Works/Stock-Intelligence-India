"""News, exchange announcements and independent price checks for the research shortlist.

Run: python -m src.intelligence
- Price check: Yahoo Finance daily close vs official NSE bhavcopy close (two independent sources).
- News: Google News India RSS search + Yahoo Finance headlines.
- Exchange filings: NSE corporate announcements (optional; NSE often blocks cloud IPs).
"""
import email.utils
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from .india import (BENCHMARK, BROWSER, DATA, IST, SourceError, equity_bhavcopy, nse, utc_now,
                    write_json, yf_ticker)
from .scan_window import window

NY = IST  # Backward-compatible alias; local time is IST.
NEWS_LOOKBACK_DAYS = 7
FILINGS_LOOKBACK_DAYS = 14
PRICE_DIFFERENCE_THRESHOLD = 1.0
RETURN_DIFFERENCE_THRESHOLD = 1.0
GOOGLE_NEWS = 'https://news.google.com/rss/search'

session = requests.Session()
session.headers.update(BROWSER)

CATALYST_KEYWORDS = {
    'EARNINGS': ['results', 'quarterly', 'q1', 'q2', 'q3', 'q4', 'profit', 'revenue', 'ebitda', 'guidance', 'earnings'],
    'EXECUTIVE_CHANGE': ['resigns', 'resignation', 'steps down', 'appoints', 'managing director', 'new ceo', 'cfo'],
    'ANALYST_ACTIVITY': ['upgrade', 'downgrade', 'target price', 'price target', 'buy rating', 'sell rating', 'brokerage'],
    'ACQUISITION': ['acquisition', 'acquire', 'merger', 'takeover', 'demerger', 'stake'],
    'REGULATORY': ['sebi', 'rbi', 'usfda', 'approval', 'regulator', 'investigation', 'penalty', 'ban', 'nclt'],
    'BUSINESS_DEVELOPMENT': ['order', 'contract', 'partnership', 'agreement', 'launch', 'expansion', 'capacity'],
    'CAPITAL_ACTIVITY': ['buyback', 'dividend', 'bonus', 'split', 'qip', 'rights issue', 'ofs', 'block deal', 'bulk deal', 'pledge'],
    'MACRO_SECTOR': ['rbi policy', 'repo rate', 'inflation', 'budget', 'gst', 'monsoon', 'fii', 'tariff', 'rupee'],
}


def load_json(filename):
    return json.loads((DATA / filename).read_text(encoding='utf-8'))


def load_candidates():
    options = load_json('options_intelligence.json')
    rolling = load_json('intraday_intelligence.json')
    from .ranking import intraday_events
    patterns = {x['symbol']: x for x in load_json('pattern_signals.json')['stocks']}
    anomaly = {x['symbol']: {'alerts': [{'type': e['type'], 'change_pct': e.get('change_pct'), 'evidence': {'timestamp_utc': e.get('timestamp')}}
                                        for e in intraday_events(x)[1]]} for x in rolling['stocks']}
    return [{'symbol': x['symbol'], 'reasons': x.get('reasons', []), 'pattern': patterns.get(x['symbol'], {}),
             'anomaly': anomaly.get(x['symbol'], {}), 'options_status': x.get('status')} for x in options['stocks']]


# --------------------------------------------------
# Independent price check
# --------------------------------------------------

def load_price_verification():
    prices = pd.read_csv(DATA / 'historical_prices.csv.gz')
    completed = load_json('market_data_quality.json')['latest_completed_session']
    dates = sorted(d for d in prices.loc[prices['symbol'] == BENCHMARK, 'date'].astype(str).unique() if d <= completed)
    if len(dates) < 2:
        raise RuntimeError('Insufficient benchmark history')
    previous = dates[-2]
    filled = set(load_json('market_data_quality.json').get('nse_filled_symbols') or [])
    out = {'nse_filled': filled, 'completed_date': completed, 'previous_date': previous, 'current': {}, 'previous': {},
           'current_error': None, 'previous_error': None,
           'historical': {(r.symbol, r.date): r.close for r in prices.itertuples() if r.date in (completed, previous)}}
    for key, day in (('current', completed), ('previous', previous)):
        try:
            bhav, _ = equity_bhavcopy(day)
            out[key] = {s: {'c': float(c)} for s, c in bhav['close'].items() if pd.notna(c)}
        except SourceError as exc:
            out[key + '_error'] = 'HTTP 404' if '404' in str(exc) else str(exc)[:200]
    if filled and (DATA / 'intraday_bars.csv.gz').exists():
        bars = pd.read_csv(DATA / 'intraday_bars.csv.gz')
        bars['ist_date'] = pd.to_datetime(bars['timestamp'], utc=True).dt.tz_convert(IST).dt.strftime('%Y-%m-%d')
        last = bars[bars['ist_date'] == completed].sort_values('timestamp').groupby('symbol').tail(1)
        out['intraday_close'] = {s: float(c) for s, c in zip(last['symbol'], last['close']) if pd.notna(c) and c > 0}
    print(f"NSE bhavcopy check: current {completed} {'OK' if out['current'] else out['current_error']} | previous {previous} {'OK' if out['previous'] else out['previous_error']}")
    return out


def verify_price(symbol, v):
    import math
    day, prev_day = v['completed_date'], v['previous_date']
    y_close, y_prev = v['historical'].get((symbol, day)), v['historical'].get((symbol, prev_day))
    n_close, n_prev = v['current'].get(symbol, {}).get('c'), v['previous'].get(symbol, {}).get('c')
    result = {'date': day, 'previous_date': prev_day, 'yahoo_close': y_close, 'nse_close': n_close,
              'status': 'UNAVAILABLE', 'live_price_verified': False,
              'previous_close_check': {'date': prev_day, 'status': 'UNAVAILABLE'}}

    def ok(x):
        return isinstance(x, (int, float)) and math.isfinite(x) and x > 0
    if ok(y_prev) and ok(n_prev):
        diff = (y_prev / n_prev - 1) * 100
        result['previous_close_check'].update(status='PRICE_MISMATCH' if abs(diff) >= PRICE_DIFFERENCE_THRESHOLD else 'SOURCE_AGREEMENT',
                                              yahoo_close=y_prev, nse_close=n_prev, price_difference_pct=round(diff, 4))
    # NSE publishes the bhavcopy in the evening; a missing current file is "pending", not a mismatch.
    if (v.get('current_error') and '404' in str(v['current_error']) and not v.get('previous_error') and v.get('previous')
            and day == window()[1].astimezone(IST).date().isoformat()):
        result['status'] = 'PENDING_CURRENT_SESSION'
        result['reason'] = 'Today\'s NSE bhavcopy not yet published; previous close check is historical only. Live price remains unverified.'
        return result
    if symbol in v.get('nse_filled', ()):
        # Yahoo's daily row was invalid; compare NSE's official close with Yahoo's last 15-minute bar instead.
        last_bar = v.get('intraday_close', {}).get(symbol)
        if ok(n_close) and ok(last_bar):
            diff = (n_close / last_bar - 1) * 100
            result.update(status='PRICE_MISMATCH' if abs(diff) >= 2.0 else 'SOURCE_AGREEMENT', yahoo_last_bar_close=last_bar,
                          price_difference_pct=round(diff, 4), method='NSE close vs Yahoo last 15-minute bar (Yahoo daily row invalid)')
            return result
        result['reason'] = 'Yahoo had no valid row for this session and no last 15-minute bar; no independent comparison exists.'
        return result
    if not all(ok(x) for x in (y_close, y_prev, n_close, n_prev)):
        result['reason'] = 'Missing independent price records; do not infer agreement.'
        return result
    pdiff = (y_close / n_close - 1) * 100
    yret, nret = (y_close / y_prev - 1) * 100, (n_close / n_prev - 1) * 100
    mismatch = abs(pdiff) >= PRICE_DIFFERENCE_THRESHOLD or abs(yret - nret) >= RETURN_DIFFERENCE_THRESHOLD
    result.update(status='PRICE_MISMATCH' if mismatch else 'SOURCE_AGREEMENT', price_difference_pct=round(pdiff, 4),
                  yahoo_return_pct=round(yret, 4), nse_return_pct=round(nret, 4),
                  return_difference_percentage_points=round(yret - nret, 4))
    if mismatch:
        result['reason'] = 'Yahoo and NSE disagree; check corporate actions (split/bonus) or data errors.'
    return result


# --------------------------------------------------
# News
# --------------------------------------------------

def classify_news(headline, summary):
    text = f'{headline} {summary}'.lower()
    return [k for k, words in CATALYST_KEYWORDS.items() if any(w in text for w in words)]


def normalize_news(records):
    """records: dicts with headline, summary, source, url, published_at (ISO) or datetime (epoch)."""
    articles, urls, heads = [], set(), set()
    for item in records:
        headline = str(item.get('headline') or '').strip()
        summary = re.sub(r'<[^>]+>', ' ', str(item.get('summary') or '')).strip()
        url = item.get('url') or ''
        if not headline or headline.casefold() in heads or (url and url in urls):
            continue
        published = item.get('published_at')
        if not published and item.get('datetime') is not None:
            try:
                published = datetime.fromtimestamp(int(item['datetime']), tz=timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                published = None
        heads.add(headline.casefold())
        if url:
            urls.add(url)
        articles.append({'headline': headline, 'summary': summary[:800], 'source': item.get('source'), 'url': url,
                         'published_at': published, 'potential_categories': classify_news(headline, summary)})
    articles.sort(key=lambda x: x['published_at'] or '', reverse=True)
    return articles


def mark_news_window(articles):
    start, end = window()
    out = []
    for a in articles:
        try:
            published = datetime.fromisoformat(a['published_at'])
        except (TypeError, ValueError, KeyError):
            continue
        if published > end:
            continue
        out.append({**a, 'research_window': 'LAST_24H' if published >= start else 'BACKGROUND'})
    return out


def parse_rss(xml_text):
    root = ET.fromstring(xml_text)
    rows = []
    for item in root.iter('item'):
        title = (item.findtext('title') or '').strip()
        source = item.find('source')
        src = source.text.strip() if source is not None and source.text else None
        if src and title.endswith(' - ' + src):
            title = title[: -len(' - ' + src)]
        try:
            published = email.utils.parsedate_to_datetime(item.findtext('pubDate')).astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            published = None
        rows.append({'headline': title, 'summary': item.findtext('description') or '', 'source': src,
                     'url': item.findtext('link') or '', 'published_at': published})
    return rows


def google_news(query):
    params = {'q': f'{query} when:{NEWS_LOOKBACK_DAYS}d', 'hl': 'en-IN', 'gl': 'IN', 'ceid': 'IN:en'}
    try:
        r = session.get(GOOGLE_NEWS, params=params, timeout=30)
        time.sleep(1)
        if r.status_code != 200:
            return [], f'HTTP {r.status_code}'
        return parse_rss(r.text), None
    except (requests.RequestException, ET.ParseError) as exc:
        return [], type(exc).__name__


def yahoo_news(symbol):
    try:
        items = yf_ticker(symbol).news or []
    except Exception as exc:  # yfinance raises varied errors
        return [], type(exc).__name__
    rows = []
    for it in items:
        c = it.get('content', it)
        url = ((c.get('canonicalUrl') or {}).get('url') if isinstance(c.get('canonicalUrl'), dict) else None) or c.get('link') or ''
        published = c.get('pubDate') or c.get('displayTime')
        if not published and c.get('providerPublishTime'):
            published = datetime.fromtimestamp(int(c['providerPublishTime']), tz=timezone.utc).isoformat()
        if published:
            try:
                published = pd.Timestamp(published).tz_convert('UTC').isoformat() if pd.Timestamp(published).tzinfo else pd.Timestamp(published).tz_localize('UTC').isoformat()
            except (ValueError, TypeError):
                published = None
        provider = c.get('provider') or {}
        rows.append({'headline': c.get('title'), 'summary': c.get('summary') or '', 'url': url, 'published_at': published,
                     'source': provider.get('displayName') if isinstance(provider, dict) else c.get('publisher')})
    return rows, None


def company_query(symbol, name):
    clean = re.sub(r'\b(ltd|limited|ltd\.)\b\.?', '', str(name or ''), flags=re.I).strip()
    return f'"{clean}"' if clean else f'{symbol} NSE'


def get_company_news(symbol, name=None):
    g, ge = google_news(company_query(symbol, name) + ' share OR stock OR results')
    y, ye = yahoo_news(symbol)
    if ge and ye and not g and not y:
        return {'status': 'ERROR', 'error': f'google: {ge}; yahoo: {ye}', 'articles': []}
    articles = mark_news_window(normalize_news(g + y))
    return {'status': 'AVAILABLE' if articles else 'NO_NEWS_RETURNED', 'raw_article_count': len(g) + len(y),
            'unique_article_count': len(articles), 'source_errors': {'google_news': ge, 'yahoo': ye}, 'articles': articles}


def get_general_news():
    g, ge = google_news('Sensex OR Nifty stock market India')
    if ge and not g:
        return {'status': 'UNAVAILABLE', 'error': ge, 'articles': []}
    articles = mark_news_window(normalize_news(g))
    return {'status': 'AVAILABLE' if articles else 'EMPTY', 'articles': articles}


# --------------------------------------------------
# NSE corporate announcements
# --------------------------------------------------

def nse_time(value):
    for fmt in ('%d-%b-%Y %H:%M:%S', '%Y-%m-%d %H:%M:%S', '%d-%b-%Y'):
        try:
            return pd.Timestamp(datetime.strptime(str(value).strip(), fmt).replace(tzinfo=IST))
        except (TypeError, ValueError):
            continue
    return None


def get_exchange_filings(symbol, today):
    params = {'index': 'equities', 'symbol': symbol,
              'from_date': (today - timedelta(days=FILINGS_LOOKBACK_DAYS)).strftime('%d-%m-%Y'), 'to_date': today.strftime('%d-%m-%Y')}
    try:
        rows = nse().get('/api/corporate-announcements', params)
    except SourceError as exc:
        return {'status': 'UNAVAILABLE', 'error': str(exc), 'filings': []}
    rows = rows if isinstance(rows, list) else (rows or {}).get('data', []) if isinstance(rows, dict) else []
    filings = []
    for r in rows:
        stamp = nse_time(r.get('an_dt') or r.get('sort_date'))
        filings.append({'form': r.get('desc') or 'Announcement', 'filing_date': stamp.date().isoformat() if stamp is not None else None,
                        'acceptance_timestamp': stamp.isoformat() if stamp is not None else None,
                        'items': str(r.get('attchmntText') or '')[:300], 'url': r.get('attchmntFile')})
    filings.sort(key=lambda x: x['acceptance_timestamp'] or '', reverse=True)
    return {'status': 'AVAILABLE' if filings else 'NO_RECENT_FILINGS', 'source': 'NSE corporate announcements', 'filings': filings[:25]}


def build_timeline(candidate, news):
    events = []
    for alert in candidate['anomaly'].get('alerts', []):
        t = pd.to_datetime((alert.get('evidence') or {}).get('timestamp_utc'), utc=True, errors='coerce')
        if pd.isna(t):
            continue
        before, after = [], []
        for a in news['articles']:
            p = pd.to_datetime(a['published_at'], utc=True, errors='coerce')
            if pd.isna(p):
                continue
            h = (p - t).total_seconds() / 3600
            entry = {'headline': a['headline'], 'url': a['url'], 'published_at': a['published_at'],
                     'hours_relative_to_observation': round(h, 2), 'potential_categories': a['potential_categories']}
            (before if -48 <= h <= 0 else after if 0 < h <= 48 else []).append(entry)
        events.append({'event_type': alert['type'], 'observed_at': str(t), 'change_pct': alert.get('change_pct'),
                       'news_before_observation': before, 'news_after_observation': after,
                       'interpretation': 'Timing association only; the bar time is an observation, not the start of the move.'})
    return events


def run_intelligence_engine():
    print('=' * 65 + '\nSTOCK INTELLIGENCE INDIA - NEWS, FILINGS AND PRICE CHECKS\n' + '=' * 65)
    now = utc_now()
    start, end = window()
    today = end.astimezone(IST).date()
    candidates = load_candidates()
    names = {x['symbol']: x.get('name') for x in load_json('universe.json')['stocks']}
    verification = load_price_verification()
    general = get_general_news()
    results = []
    dest = DATA / 'company_intelligence.json'
    for i, c in enumerate(candidates, 1):
        s = c['symbol']
        price = verify_price(s, verification)
        news = get_company_news(s, names.get(s))
        filings = get_exchange_filings(s, today)
        results.append({'symbol': s, 'research_reasons': c['reasons'], 'price_verification': price, 'news': news,
                        'exchange_filings': filings, 'catalyst_timeline': build_timeline(c, news), 'catalyst_status': 'UNCONFIRMED'})
        print(f"[{i}/{len(candidates)}] {s}: price {price['status']} | news {len(news['articles'])} | filings {filings['status']}")
        write_json(dest, {'generated_at': now.isoformat(), 'window_start': start.isoformat(), 'window_end': end.isoformat(),
                          'completed_market_session': verification['completed_date'], 'candidate_count': len(candidates),
                          'processed_count': len(results), 'scan_complete': len(results) == len(candidates),
                          'verification_errors': {'current': verification['current_error'], 'previous': verification['previous_error']},
                          'general_market_news': general, 'stocks': results})
    if not candidates:
        raise RuntimeError('No research candidates')
    for status in ('SOURCE_AGREEMENT', 'PRICE_MISMATCH', 'PENDING_CURRENT_SESSION', 'UNAVAILABLE'):
        print(f"{status}: {sum(r['price_verification']['status'] == status for r in results)}")
    print('Saved: data/company_intelligence.json')
    return results


if __name__ == '__main__':
    run_intelligence_engine()
