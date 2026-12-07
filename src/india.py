"""Shared Indian-market data layer: NSE calendar rules, Yahoo Finance and NSE public files.

No API keys are needed. Sources:
- Yahoo Finance via yfinance (NSE symbols with the .NS suffix): daily and 15-minute bars,
  company fundamentals and headlines. Unofficial and possibly delayed.
- NSE public archive files (nsearchives.nseindia.com): end-of-day bhavcopy with delivery
  percentages, F&O bhavcopy, bulk and block deals. Official exchange end-of-day data.
- NSE website JSON (www.nseindia.com/api): announcements, insider (PIT) trades, board meetings,
  FII/DII flows. Needs a cookie warm-up and is often blocked from cloud IPs, so every caller
  must treat it as optional.
"""
import io
import json
import math
import time
import zipfile
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
CACHE = ROOT / 'cache'
IST = ZoneInfo('Asia/Kolkata')
SETTINGS = json.loads((ROOT / 'config/settings.json').read_text(encoding='utf-8'))
MARKET = SETTINGS.get('market', {})

# NIFTY 50 tracker ETF. Trades with real volume, so it fills the role SPY had.
BENCHMARK = MARKET.get('benchmark', 'NIFTYBEES')
BENCHMARK_LABEL = MARKET.get('benchmark_label', 'NIFTY 50 (NIFTYBEES ETF)')
CURRENCY = 'INR'
PRE_OPEN = (dtime(9, 0), dtime(9, 15))
REGULAR = (dtime(9, 15), dtime(15, 30))
HOLIDAYS = set(MARKET.get('nse_holidays', []))

BROWSER = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0 Safari/537.36'),
    'Accept': '*/*',
    'Accept-Language': 'en-IN,en;q=0.9',
}
ARCHIVES = 'https://nsearchives.nseindia.com'
NSE = 'https://www.nseindia.com'


class SourceError(RuntimeError):
    pass


# --------------------------------------------------
# Symbols, numbers and time
# --------------------------------------------------

def yahoo(symbol):
    """NSE symbol -> Yahoo ticker. Index-style tickers starting with ^ pass through."""
    return symbol if symbol.startswith('^') or symbol.endswith('.NS') else symbol + '.NS'


def from_yahoo(ticker):
    return ticker[:-3] if ticker.endswith('.NS') else ticker


def num(value):
    if isinstance(value, bool):
        return None
    try:
        v = float(str(value).replace(',', '').strip()) if isinstance(value, str) else float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def ist_now():
    from .scan_window import anchor
    return anchor().astimezone(IST)


def is_trading_day(day):
    return day.weekday() < 5 and day.isoformat() not in HOLIDAYS


def classify_session(timestamp, calendar=None):
    """Label a timestamp by NSE session. NSE has no after-hours or overnight equity session."""
    t = pd.Timestamp(timestamp)
    if t.tzinfo is None:
        t = t.tz_localize('UTC')
    local = t.tz_convert(IST)
    day = local.date()
    if calendar is not None and day.isoformat() not in calendar:
        return 'CLOSED_OR_UNKNOWN'
    if not is_trading_day(day):
        return 'CLOSED_OR_UNKNOWN'
    clock = local.time()
    if PRE_OPEN[0] <= clock < PRE_OPEN[1]:
        return 'PRE_OPEN'
    if REGULAR[0] <= clock <= REGULAR[1]:
        return 'REGULAR'
    return 'CLOSED_OR_UNKNOWN'


def session_close(day):
    return datetime.combine(day, REGULAR[1], tzinfo=IST)


def next_session_open(timestamp):
    """Next NSE regular-session open strictly after `timestamp`."""
    local = pd.Timestamp(timestamp).tz_convert(IST)
    day = local.date()
    if not (is_trading_day(day) and local.time() < REGULAR[0]):
        day += timedelta(days=1)
        while not is_trading_day(day):
            day += timedelta(days=1)
    return datetime.combine(day, REGULAR[0], tzinfo=IST)


def bar_freshness(bar_end, now, max_age_minutes=45):
    """LIVE if the bar is recent; LAST_SESSION_CLOSE if it is the closing bar of the latest
    session and no new session has opened since (NSE has no after-hours trading); else STALE."""
    end = pd.Timestamp(bar_end)
    now = pd.Timestamp(now)
    if (now - end).total_seconds() <= max_age_minutes * 60:
        return 'LIVE'
    local = end.tz_convert(IST)
    if local.time() >= dtime(15, 15) and now < next_session_open(end):
        return 'LAST_SESSION_CLOSE'
    return 'STALE'


def completed_session(dates, now=None, settle_minutes=30):
    """Latest trading date whose close is at least `settle_minutes` old. Dates are ISO strings."""
    now = (now or ist_now()).astimezone(IST)
    done = [d for d in dates if now >= session_close(date.fromisoformat(d)) + timedelta(minutes=settle_minutes)]
    if not done:
        raise SourceError('No completed NSE session in benchmark history')
    return max(done)


# --------------------------------------------------
# HTTP helpers
# --------------------------------------------------

_archive = requests.Session()
_archive.headers.update(BROWSER)


def archive_bytes(path, retries=3):
    """Fetch a static NSE archive file. Returns bytes, raises SourceError (404 = not published)."""
    url = path if path.startswith('http') else ARCHIVES + path
    for attempt in range(retries):
        try:
            r = _archive.get(url, timeout=45)
        except requests.RequestException as exc:
            if attempt == retries - 1:
                raise SourceError(f'{type(exc).__name__} for {url}') from None
            time.sleep(3 * (attempt + 1))
            continue
        if r.status_code == 200 and r.content:
            return r.content
        if r.status_code in (403, 404):
            raise SourceError(f'HTTP {r.status_code} for {url}')
        time.sleep(3 * (attempt + 1))
    raise SourceError(f'Retries exhausted for {url}')


class NSEClient:
    """Cookie-primed client for www.nseindia.com/api. Optional: callers must handle SourceError."""

    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({**BROWSER, 'Referer': NSE + '/', 'X-Requested-With': 'XMLHttpRequest'})
        self.ready = False
        self.failures = 0

    def warm(self):
        try:
            self.s.get(NSE + '/', timeout=20)
            self.s.get(NSE + '/market-data/live-equity-market', timeout=20)
            self.ready = True
        except requests.RequestException as exc:
            raise SourceError(f'NSE cookie warm-up failed: {type(exc).__name__}') from None

    def get(self, path, params=None, pace=0.6):
        if self.failures >= 5:
            raise SourceError('NSE website API disabled for this run after repeated failures')
        if not self.ready:
            self.warm()
        for attempt in range(2):
            try:
                r = self.s.get(NSE + path, params=params, timeout=25)
                time.sleep(pace)
                if r.status_code == 200:
                    self.failures = 0
                    return r.json()
                if r.status_code in (401, 403) and attempt == 0:
                    self.ready = False
                    self.warm()
                    continue
                self.failures += 1
                raise SourceError(f'NSE HTTP {r.status_code}')
            except (requests.RequestException, ValueError) as exc:
                self.failures += 1
                raise SourceError(f'NSE {type(exc).__name__}') from None
        self.failures += 1
        raise SourceError('NSE access denied')


_client = None


def nse():
    global _client
    if _client is None:
        _client = NSEClient()
    return _client


# --------------------------------------------------
# NSE end-of-day files
# --------------------------------------------------

def _strip(df):
    df.columns = [str(c).strip() for c in df.columns]
    for c in df.columns:
        if df[c].dtype == object or pd.api.types.is_string_dtype(df[c]):
            df[c] = df[c].astype(str).str.strip()
    return df


def parse_security_bhavcopy(text):
    """sec_bhavdata_full CSV -> EQ-series rows keyed by symbol (prices INR, delivery %)."""
    df = _strip(pd.read_csv(io.StringIO(text)))
    df = df[df['SERIES'].isin(['EQ', 'BE', 'BZ'])].copy()
    out = pd.DataFrame({
        'symbol': df['SYMBOL'], 'series': df['SERIES'],
        'open': pd.to_numeric(df['OPEN_PRICE'], errors='coerce'),
        'high': pd.to_numeric(df['HIGH_PRICE'], errors='coerce'),
        'low': pd.to_numeric(df['LOW_PRICE'], errors='coerce'),
        'close': pd.to_numeric(df['CLOSE_PRICE'], errors='coerce'),
        'prev_close': pd.to_numeric(df['PREV_CLOSE'], errors='coerce'),
        'volume': pd.to_numeric(df['TTL_TRD_QNTY'], errors='coerce'),
        'turnover_inr': pd.to_numeric(df['TURNOVER_LACS'], errors='coerce') * 1e5,
        'trades': pd.to_numeric(df['NO_OF_TRADES'], errors='coerce'),
        'delivery_qty': pd.to_numeric(df['DELIV_QTY'], errors='coerce'),
        'delivery_pct': pd.to_numeric(df['DELIV_PER'], errors='coerce'),
    })
    # EQ wins over trade-to-trade series when a symbol appears twice.
    out['rank'] = out['series'].map({'EQ': 0, 'BE': 1, 'BZ': 2})
    return out.sort_values('rank').drop_duplicates('symbol').drop(columns='rank').set_index('symbol')


def parse_udiff_cm(blob):
    """UDiFF CM bhavcopy zip -> same shape as parse_security_bhavcopy (no delivery data)."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        df = _strip(pd.read_csv(z.open(z.namelist()[0])))
    df = df[df['SctySrs'].isin(['EQ', 'BE', 'BZ'])]
    out = pd.DataFrame({
        'symbol': df['TckrSymb'], 'series': df['SctySrs'],
        'open': pd.to_numeric(df['OpnPric'], errors='coerce'), 'high': pd.to_numeric(df['HghPric'], errors='coerce'),
        'low': pd.to_numeric(df['LwPric'], errors='coerce'), 'close': pd.to_numeric(df['ClsPric'], errors='coerce'),
        'prev_close': pd.to_numeric(df['PrvsClsgPric'], errors='coerce'), 'volume': pd.to_numeric(df['TtlTradgVol'], errors='coerce'),
        'turnover_inr': pd.to_numeric(df['TtlTrfVal'], errors='coerce'), 'trades': pd.to_numeric(df.get('TtlNbOfTxsExctd'), errors='coerce'),
        'delivery_qty': float('nan'), 'delivery_pct': float('nan')})
    return out.drop_duplicates('symbol').set_index('symbol')


def equity_bhavcopy(day):
    """Official NSE end-of-day equity prices for an ISO date. Raises SourceError if unpublished."""
    d = date.fromisoformat(day)
    try:
        text = archive_bytes(f'/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv').decode('utf-8', 'replace')
        return parse_security_bhavcopy(text), 'NSE_SEC_BHAVDATA_FULL'
    except (SourceError, KeyError, ValueError, pd.errors.ParserError) as first:
        try:
            blob = archive_bytes(f'/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip')
            return parse_udiff_cm(blob), 'NSE_UDIFF_CM'
        except (SourceError, KeyError, ValueError, zipfile.BadZipFile, pd.errors.ParserError) as second:
            raise SourceError(f'{day}: {first}; {second}') from None


def parse_udiff_fo(blob):
    """UDiFF F&O bhavcopy zip -> one row per stock/index derivative contract."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        df = _strip(pd.read_csv(z.open(z.namelist()[0])))
    kind = df['FinInstrmTp'].astype(str).str.upper()
    option = df['OptnTp'].astype(str).str.upper()
    out = pd.DataFrame({
        'underlying': df['TckrSymb'],
        'instrument': kind,
        'is_index': kind.str.startswith('ID'),
        'contract_type': option.where(option.isin(['CE', 'PE']), 'FUT'),
        'expiry': pd.to_datetime(df['XpryDt'], errors='coerce').dt.strftime('%Y-%m-%d'),
        'strike': pd.to_numeric(df['StrkPric'], errors='coerce'),
        'close': pd.to_numeric(df['ClsPric'], errors='coerce'),
        'settle': pd.to_numeric(df.get('SttlmPric'), errors='coerce'),
        'prev_close': pd.to_numeric(df['PrvsClsgPric'], errors='coerce'),
        'underlying_price': pd.to_numeric(df.get('UndrlygPric'), errors='coerce'),
        'open_interest': pd.to_numeric(df['OpnIntrst'], errors='coerce'),
        'oi_change': pd.to_numeric(df['ChngInOpnIntrst'], errors='coerce'),
        'volume': pd.to_numeric(df['TtlTradgVol'], errors='coerce'),
        'turnover_inr': pd.to_numeric(df['TtlTrfVal'], errors='coerce'),
        'lot_size': pd.to_numeric(df.get('NewBrdLotQty'), errors='coerce'),
    })
    return out


def fo_bhavcopy(day):
    d = date.fromisoformat(day)
    blob = archive_bytes(f'/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip')
    try:
        return parse_udiff_fo(blob)
    except (KeyError, ValueError, zipfile.BadZipFile, pd.errors.ParserError) as exc:
        raise SourceError(f'F&O bhavcopy {day} unreadable: {exc}') from None


def parse_deals(text, kind):
    df = _strip(pd.read_csv(io.StringIO(text)))
    cols = {c.lower(): c for c in df.columns}

    def col(*names):
        for n in names:
            for k, v in cols.items():
                if k.startswith(n):
                    return v
        return None
    rows = []
    for _, r in df.iterrows():
        side = str(r.get(col('buy/sell', 'buy / sell'), '')).upper()
        qty = num(r.get(col('quantity traded', 'quantity')))
        price = num(r.get(col('trade price', 'price')))
        rows.append({'kind': kind, 'date': str(r.get(col('date'), '')), 'symbol': str(r.get(col('symbol'), '')),
                     'security': str(r.get(col('security name'), '')), 'client': str(r.get(col('client name'), '')),
                     'side': 'BUY' if side.startswith('B') else 'SELL' if side.startswith('S') else side,
                     'quantity': qty, 'price': price,
                     'value_inr': round(qty * price, 2) if qty and price else None})
    return [r for r in rows if r['symbol'] and r['symbol'] != 'nan']


def bulk_block_deals():
    out, errors = [], {}
    for kind, path in (('BULK', '/content/equities/bulk.csv'), ('BLOCK', '/content/equities/block.csv')):
        try:
            out += parse_deals(archive_bytes(path).decode('utf-8', 'replace'), kind)
        except (SourceError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
            errors[kind] = str(exc)[:200]
    return out, errors


def index_constituents(index_file):
    """NIFTY index list CSV (e.g. ind_nifty500list.csv) -> DataFrame[symbol, name, industry, isin]."""
    errors = []
    for base in ('https://niftyindices.com/IndexConstituent/', ARCHIVES + '/content/indices/'):
        try:
            df = _strip(pd.read_csv(io.BytesIO(archive_bytes(base + index_file))))
            df = df[df['Series'].isin(['EQ', 'BE'])] if 'Series' in df else df
            return pd.DataFrame({'symbol': df['Symbol'], 'name': df['Company Name'],
                                 'industry': df.get('Industry', 'Unknown'), 'isin': df.get('ISIN Code')}), base
        except (SourceError, KeyError, ValueError, pd.errors.ParserError) as exc:
            errors.append(str(exc)[:150])
    raise SourceError('Index constituents unavailable: ' + ' | '.join(errors))


# --------------------------------------------------
# Yahoo Finance
# --------------------------------------------------

def yf_bars(symbols, interval='1d', period=None, start=None, end=None, chunk=100):
    """Download OHLCV for NSE symbols. Returns (long DataFrame, failed symbols).

    Daily bars are split-adjusted, not dividend-adjusted (auto_adjust=False). Intraday timestamps
    are bar start times in UTC.
    """
    import yfinance as yf
    frames, failed = [], []
    for i in range(0, len(symbols), chunk):
        batch = symbols[i:i + chunk]
        tickers = [yahoo(s) for s in batch]
        raw = None
        for attempt in range(3):
            try:
                raw = yf.download(tickers, period=period, start=start, end=end, interval=interval,
                                  auto_adjust=False, actions=False, group_by='ticker', threads=True,
                                  progress=False, prepost=False, timeout=30)
                break
            except Exception as exc:  # yfinance raises many types, including rate-limit errors
                print(f'[WARNING] Yahoo {interval} batch {i // chunk + 1}: {type(exc).__name__}', flush=True)
                time.sleep(15 * (attempt + 1))
        if raw is None or raw.empty:
            failed += batch
            continue
        for s, t in zip(batch, tickers):
            try:
                part = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
            except KeyError:
                failed.append(s)
                continue
            part = part.dropna(how='all')
            if part.empty:
                failed.append(s)
                continue
            part = part.rename(columns=str.lower).reset_index()
            part = part.rename(columns={part.columns[0]: 'timestamp'})
            part['symbol'] = s
            frames.append(part[['symbol', 'timestamp', 'open', 'high', 'low', 'close', 'volume']])
        print(f'Yahoo {interval}: {min(i + chunk, len(symbols))}/{len(symbols)} symbols', flush=True)
        time.sleep(1)
    if not frames:
        return pd.DataFrame(columns=['symbol', 'timestamp', 'open', 'high', 'low', 'close', 'volume']), failed
    return pd.concat(frames, ignore_index=True), failed


def yf_ticker(symbol):
    import yfinance as yf
    return yf.Ticker(yahoo(symbol))


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, indent=2, allow_nan=False, default=str), encoding='utf-8')
    tmp.replace(path)


def utc_now():
    return datetime.now(timezone.utc)
