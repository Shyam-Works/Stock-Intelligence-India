"""Run the Stock Intelligence India pipeline from the project root (Python 3.10+). No API keys needed."""
import argparse
import json
import os
import subprocess
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
REPORTS = ROOT / 'reports'
STATUS = REPORTS / 'scan_status.json'
LOCK = REPORTS / '.scan.lock'
LATEST = REPORTS / 'latest_prompt.txt'

STAGES = [
    ('market_data', ['data/historical_prices.csv.gz', 'data/latest_daily_prices.csv', 'data/market_data_quality.json']),
    ('indicators', ['data/technical_history.csv.gz', 'data/latest_indicators.csv', 'data/indicator_quality.json']),
    ('patterns', ['data/pattern_signals.json', 'data/pattern_signals.csv']),
    ('anomalies', ['data/market_anomalies.json', 'data/market_anomalies.csv']),
    ('intraday', ['data/intraday_intelligence.json']),
    ('fundamental_screen', ['data/fundamental_screen.json']),
    ('options', ['data/options_intelligence.json']),
    ('intelligence', ['data/company_intelligence.json']),
    ('fundamentals', ['data/fundamental_intelligence.json']),
    ('institutional', ['data/institutional_intelligence.json']),
    ('ranking', ['data/rankings.json', 'data/rankings.csv']),
    ('validation', ['data/validation.json']),
    ('backtesting', ['data/backtest_summary.json','data/backtest_observations.csv']),
    ('performance', ['data/performance_ledger.json']),
    ('prompt_generator', ['reports/latest_prompt.txt']),
]


def now():
    return datetime.now(timezone.utc)


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_status(state):
    temp = STATUS.with_suffix('.tmp')
    temp.write_text(json.dumps(state, indent=2), encoding='utf-8')
    temp.replace(STATUS)


def fingerprint(path):
    if not path.is_file():
        return None
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def refresh_needed(force, reuse):
    path = DATA / 'universe.json'
    if not path.exists():
        return True
    if force:
        return True
    try:
        universe = read(path)
        generated = datetime.fromisoformat(universe['generated_at'].replace('Z', '+00:00'))
        if not universe.get('stocks'):
            return True
        if reuse:
            return False
        settings = read(ROOT / 'config/settings.json')
        days = settings['universe'].get('refresh_days', 7)
        return (now() - generated >= timedelta(days=days)
                or (not universe.get('additional_coverage_complete', False) and now() - generated >= timedelta(hours=settings['universe'].get('incomplete_refresh_hours',24))))
    except (KeyError, ValueError, TypeError, OSError):
        return True


def run_stage(name, files):
    paths = [ROOT / f for f in files]
    before = {p: fingerprint(p) for p in paths}
    started = time.monotonic()
    print(f'\n>>> Starting {name}', flush=True)
    env = dict(os.environ, PYTHONUNBUFFERED='1')
    subprocess.run([sys.executable, '-m', f'src.{name}'], cwd=ROOT, env=env, check=True)
    for path in paths:
        after = fingerprint(path)
        if after is None or after[1] == 0 or after == before[path]:
            raise RuntimeError(f'{name}: missing, empty or unchanged output: {path.name}')
    return round(time.monotonic() - started, 1)


def validate(stage, warnings):
    def get(file):
        return read(DATA / file)

    def warn(message):
        if message not in warnings:
            warnings.append(message)
            print(f'[WARNING] {message}', flush=True)

    if stage == 'universe':
        u = get('universe.json')
        if not u.get('stocks'):
            raise RuntimeError('Stock universe is empty')
        if not u.get('additional_coverage_complete'):
            warn(f"Additional universe coverage incomplete: {u.get('pending_profile_checks')} pending profiles")
        return
    if stage == 'market_data':
        q = get('market_data_quality.json')
        if not q.get('benchmark_available') or not q.get('latest_completed_session'):
            raise RuntimeError('Historical benchmark or completed session missing')
        if q.get('failed_batches'):
            raise RuntimeError('Historical market data batch failure; rerun before ranking')
        settings = read(ROOT / 'config/settings.json')['market_data']
        threshold = float(settings.get('minimum_ready_coverage', 0.95))
        if not 0 < threshold <= 1:
            raise RuntimeError('minimum_ready_coverage must be in (0, 1]')
        requested = q.get('requested_symbols', 0)
        ready = set(q.get('ready_symbols', []))
        excluded = set(q.get('missing_symbols', [])) | set(q.get('stale_symbols', [])) | set(q.get('insufficient_history', []))
        if not requested or q.get('benchmark', 'NIFTYBEES') not in ready or ready & excluded or len(ready) + len(excluded) != requested:
            raise RuntimeError('Inconsistent historical market data quality report')
        coverage = len(ready) / requested
        if coverage < threshold:
            raise RuntimeError(f'Historical market data coverage {coverage:.2%} below minimum {threshold:.2%}')
        if q.get('nse_filled_symbols'):
            warn(f"{len(q['nse_filled_symbols'])} symbols used NSE bhavcopy for {q['latest_completed_session']} (Yahoo row missing/invalid)")
        if q.get('session_fallback_from'):
            warn(f"Session {q['session_fallback_from']} unavailable; scan uses {q['latest_completed_session']}")
        if q.get('missing_symbols'):
            warn('Missing historical data; excluded: ' + ', '.join(q['missing_symbols']))
        if q.get('stale_symbols'):
            warn('Stale historical data after retry; excluded: ' + ', '.join(q['stale_symbols']))
        if excluded:
            warn(f'Historical market data coverage {len(ready)}/{requested} ({coverage:.2%}); {len(excluded)} symbols excluded')
        if q.get('internal_gap_counts'):
            big = sum(v >= 3 for v in q['internal_gap_counts'].values())
            warn(f"{len(q['internal_gap_counts'])} symbols miss internal Yahoo sessions ({big} with 3+, blocked from swing)")
        if q.get('insufficient_history'):
            warn(f"{len(q['insufficient_history'])} symbols have fewer than 200 daily bars")
        return
    date = get('market_data_quality.json')['latest_completed_session']
    if stage == 'indicators':
        obj = get('indicator_quality.json')
        if obj.get('market_session') != date or not obj.get('current_stocks'):
            raise RuntimeError('Indicator session mismatch or no current stocks')
        if obj.get('stale_stocks'):
            raise RuntimeError('Stale indicators detected')
    elif stage == 'patterns':
        obj = get('pattern_signals.json')
        if obj.get('summary', {}).get('market_session') != date or not obj.get('stocks'):
            raise RuntimeError('Pattern session mismatch or no stocks')
    elif stage == 'anomalies':
        obj = get('market_anomalies.json')
        coverage = obj.get('summary', {}).get('feed_coverage', {})
        if not coverage or not any(x.get('received', 0) for x in coverage.values()):
            warn('No Yahoo 15-minute bars received; latest-price observations unavailable')
        if obj.get('summary', {}).get('nse_eod_error'): warn('NSE bhavcopy (delivery %) unavailable: ' + str(obj['summary']['nse_eod_error'])[:160])
        if obj.get('summary',{}).get('calendar_status') != 'AVAILABLE': warn('Exchange calendar unavailable; session labels provisional')
        for name, item in coverage.items():
            if item.get('failed_batches') or item.get('received', 0) < item.get('requested', 0):
                warn(f"{name} snapshot coverage: {item.get('received')}/{item.get('requested')}")
    elif stage == 'intraday':
        obj = get('intraday_intelligence.json')
        if obj.get('window_end') != os.environ.get('SI_SCAN_AS_OF'):
            raise RuntimeError('Intraday scan window mismatch')
        if not any(v.get('complete',0) for v in obj.get('coverage',{}).values()):
            warn('Yahoo 15-minute bars unavailable; swing queue will be empty (long-term research still runs)')
        for feed,v in obj['coverage'].items():
            if v.get('complete',0) < v.get('requested',0): warn(f'{feed} intraday coverage incomplete: {v.get("complete",0)}/{v.get("requested",0)}')
        if obj.get('calendar_status') != 'AVAILABLE': warn('Intraday exchange calendar unavailable')
        if not any(r.get('primary') for r in obj.get('stocks',[]) if r['symbol'] != obj.get('benchmark')): warn('No recent intraday bars (market closed or data delayed); current swing queue may be empty')
    elif stage in ('options', 'intelligence', 'fundamentals'):
        files = {'options':'options_intelligence.json', 'intelligence':'company_intelligence.json', 'fundamentals':'fundamental_intelligence.json'}
        obj = get(files[stage])
        rows = obj.get('stocks', [])
        if (obj.get('completed_market_session') != date or not obj.get('scan_complete')
                or not rows or len(rows) != obj.get('candidate_count')
                or len(rows) != obj.get('processed_count')):
            raise RuntimeError(f'{stage}: incomplete or mismatched research dataset')
        if stage == 'options':
            errors = sum(r.get('status') == 'ERROR' for r in rows)
            if errors:
                warn(f'F&O: {errors} candidates could not be analyzed')
            if obj.get('fo_errors'):
                warn('F&O bhavcopy missing for: ' + ', '.join(sorted(obj['fo_errors'])))
        elif stage == 'intelligence':
            statuses=[r.get('price_verification',{}).get('status') for r in rows]
            if 'PENDING_CURRENT_SESSION' in statuses: warn(f"Current-session independent prices pending for {statuses.count('PENDING_CURRENT_SESSION')} candidates; live quotes not independently verified")
            not_verified=sum(s not in ('SOURCE_AGREEMENT','PENDING_CURRENT_SESSION') for s in statuses)
            if not_verified: warn(f'{not_verified} other daily price agreement exceptions')
        else:
            missing = sum(not r.get('metric_count') for r in rows)
            if missing:
                warn(f'{missing} research candidates lack financial metrics')
    elif stage == 'ranking':
        obj = get('rankings.json')
        if obj.get('market_session') != date or not obj.get('all_stocks'):
            raise RuntimeError('Ranking session mismatch or no ranked stocks')
    elif stage == 'validation':
        for message in get('validation.json').get('warnings',[]): warn(message)
    elif stage == 'fundamental_screen':
        obj=get('fundamental_screen.json')
        if obj.get('market_session')!=date: raise RuntimeError('Fundamental screen session mismatch')
        if obj.get('fresh_profile_count',0)<obj.get('universe_eligible',0): warn('Independent fundamental screening coverage incomplete')
    elif stage == 'institutional':
        obj=get('institutional_intelligence.json')
        if obj.get('status')!='SAMPLED_AVAILABLE': warn('NSE bulk/block deals '+str(obj.get('status')))
        if (obj.get('fii_dii') or {}).get('status')!='AVAILABLE': warn('FII/DII flows unavailable (NSE website API)')
    elif stage == 'prompt_generator':
        if not LATEST.read_text(encoding='utf-8').strip():
            raise RuntimeError('Generated prompt is empty')


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--refresh-universe', action='store_true', help='Force a universe refresh')
    group.add_argument('--reuse-universe', action='store_true', help='Reuse existing universe, even if incomplete or older')
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env')
    try:
        import yfinance  # noqa: F401
    except ImportError:
        print('Missing dependency: python -m pip install -r requirements.txt', file=sys.stderr)
        return 1
    DATA.mkdir(exist_ok=True)
    REPORTS.mkdir(exist_ok=True)
    try:
        with LOCK.open('x', encoding='utf-8') as f:
            f.write(f'PID: {os.getpid()}\nStarted: {now().isoformat()}\n')
    except FileExistsError:
        print(f'Another scan may be active. Check {LOCK} before removing it.', file=sys.stderr)
        return 1

    state = {'status':'RUNNING', 'started_at':now().isoformat(), 'stages':[], 'warnings':[], 'active_stage':None}
    start = time.monotonic()
    os.environ['SI_SCAN_AS_OF'] = state['started_at']
    state['window_end'] = state['started_at']
    state['window_start'] = (datetime.fromisoformat(state['started_at']) - timedelta(hours=24)).isoformat()
    old_prompt = fingerprint(LATEST)
    try:
        write_status(state)
        # Preserve the previous report separately so a failed run cannot present it as new.
        if LATEST.exists():
            shutil.copy2(LATEST, REPORTS / 'previous_prompt.txt')
        state['previous_prompt_available'] = LATEST.exists()
        state['prompt_is_new'] = False
        if refresh_needed(args.refresh_universe, args.reuse_universe):
            stages = [('universe', ['data/universe.json', 'data/universe.csv'])] + STAGES
        else:
            print('Reusing existing stock universe.', flush=True)
            validate('universe', state['warnings'])
            stages = STAGES
        state['total_stages'] = len(stages)
        state['progress_percent'] = 0
        for name, files in stages:
            state['active_stage'] = name
            write_status(state)
            seconds = run_stage(name, files)
            validate(name, state['warnings'])
            state['stages'].append({'name':name, 'seconds':seconds, 'status':'COMPLETED'})
            state['progress_percent'] = round(100*len(state['stages'])/len(stages))
            write_status(state)
            print(f'<<< {name} completed in {seconds:.1f}s', flush=True)
        state['status'] = 'COMPLETED_WITH_WARNINGS' if state['warnings'] else 'COMPLETED'
        state['market_session'] = read(DATA / 'market_data_quality.json')['latest_completed_session']
        state['prompt_path'] = 'reports/latest_prompt.txt'
        state['prompt_is_new'] = True
        state['prompt_characters'] = len(LATEST.read_text(encoding='utf-8'))
        return_code = 0
    except (Exception, KeyboardInterrupt) as exc:
        state['status'] = 'FAILED'
        state['error'] = f'{type(exc).__name__}: {exc}'
        if fingerprint(LATEST) != old_prompt and LATEST.exists():
            LATEST.replace(REPORTS / 'failed_run_prompt.txt')
            if old_prompt is not None and (REPORTS / 'previous_prompt.txt').exists():
                shutil.copy2(REPORTS / 'previous_prompt.txt',LATEST)
        state['prompt_is_new'] = False
        print(f"\nScan failed at {state['active_stage']}: {state['error']}", file=sys.stderr)
        print('No new report published. Any retained latest prompt is from a previous scan; check status.', file=sys.stderr)
        return_code = 1
    finally:
        state['finished_at'] = now().isoformat()
        state['elapsed_seconds'] = round(time.monotonic() - start, 1)
        if state['status'] != 'FAILED':
            state['active_stage'] = None
        try:
            write_status(state)
        finally:
            LOCK.unlink(missing_ok=True)
    print('\n' + '='*65 + '\nSTOCK INTELLIGENCE INDIA - FULL SCAN SUMMARY\n' + '='*65)
    print('Status:', state['status'])
    print('Research window UTC:', state['window_start'], 'to', state['window_end'])
    print('Completed stages:', len(state['stages']))
    print('Elapsed minutes:', round(state['elapsed_seconds']/60, 2))
    for warning in state['warnings']:
        print('Warning:', warning)
    if return_code == 0:
        print('Market session:', state['market_session'])
        print('Prompt characters:', state['prompt_characters'])
        print('Saved:', state['prompt_path'])
    print('Scan status: reports/scan_status.json')
    return return_code


if __name__ == '__main__':
    sys.exit(run())
