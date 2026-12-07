"""Check that every India data source is reachable from this machine. Run: python check_sources.py

Run it once on your PC and once in GitHub Actions. NSE often blocks cloud servers; the
scanner keeps working without the optional sources, but the prompt will contain less evidence.
"""

from src import india
from src.intelligence import google_news
from src.universe import recent_bhavcopy


def check(label, fn, required):
    try:
        detail = fn()
        print(f'  OK    {label}: {detail}')
        return True
    except Exception as exc:  # report everything; this is a diagnostic script
        print(f"  {'FAIL ' if required else 'SKIP '} {label}: {type(exc).__name__}: {str(exc)[:160]}")
        return not required


def main():
    print('Required sources')
    ok = all([
        check('NIFTY 500 list', lambda: f"{len(india.index_constituents('ind_nifty500list.csv')[0])} stocks", True),
        check('Yahoo daily bars', lambda: f"{len(india.yf_bars(['RELIANCE', india.BENCHMARK], period='1mo')[0])} rows", True),
        check('Yahoo 15-minute bars', lambda: f"{len(india.yf_bars(['RELIANCE'], interval='15m', period='5d')[0])} rows", True),
        check('Yahoo fundamentals', lambda: f"PE {india.yf_ticker('RELIANCE').info.get('trailingPE')}", True),
    ])
    print('Strongly recommended (NSE archive files)')
    check('NSE equity bhavcopy + delivery %', lambda: '{} ({})'.format(*recent_bhavcopy(india.equity_bhavcopy))[:80], False)
    check('NSE F&O bhavcopy', lambda: f"{recent_bhavcopy(india.fo_bhavcopy)[0]}", False)
    check('NSE bulk/block deals', lambda: f"{len(india.bulk_block_deals()[0])} deals", False)
    print('Optional (NSE website API, often blocked from cloud servers)')
    check('FII/DII flows', lambda: str(india.nse().get('/api/fiidiiTradeReact'))[:80], False)
    check('Corporate announcements', lambda: f"{len(india.nse().get('/api/corporate-announcements', {'index': 'equities', 'symbol': 'RELIANCE'}))} rows", False)
    check('Insider trades (SEBI PIT) response shape', lambda: (lambda p: f"{type(p).__name__}: {list(p)[:8] if isinstance(p, dict) else len(p)} | sample {str((p.get('data') if isinstance(p, dict) else p)[:1])[:300]}")(india.nse().get('/api/corporates-pit', {'index': 'equities', 'symbol': 'RELIANCE'})), False)
    check('Google News India', lambda: f"{len(google_news('Nifty')[0])} headlines", False)
    print('\nResult:', 'READY' if ok else 'NOT READY. A required source failed; check internet access or Yahoo rate limits.')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
