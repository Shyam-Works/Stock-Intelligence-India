"""Private Supabase persistence wrapper for Stock Intelligence (Python 3.10+)."""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
BUCKET = 'stock-intelligence'
STATE = 'state/latest.zip'
FILES = ('cache/company_profiles.json', 'cache/fundamental_screen.json',
         'data/universe.json', 'data/universe.csv', 'data/performance_ledger.json')
MAX_BYTES = 20 * 1024 * 1024
TERMINAL = {'COMPLETED', 'COMPLETED_WITH_WARNINGS'}


def now():
    return datetime.now(timezone.utc).isoformat()


class CloudError(RuntimeError):
    pass


class Cloud:
    def __init__(self):
        url = os.getenv('SUPABASE_URL', '').strip().rstrip('/')
        key = os.getenv('SUPABASE_SECRET_KEY', '').strip()
        if not re.fullmatch(r'https://[a-z0-9]+\.supabase\.co', url):
            raise CloudError('SUPABASE_URL must be the HTTPS project API URL')
        if not key.startswith('sb_secret_'):
            raise CloudError('SUPABASE_SECRET_KEY must be a server-side sb_secret_ key')
        self.url = url
        self.session = requests.Session()
        self.session.headers.update({'apikey': key})

    def request(self, method, path, **kwargs):
        for attempt in range(3):
            try:
                r = self.session.request(method, self.url + path,
                                         timeout=(10, 60), allow_redirects=False, **kwargs)
            except requests.RequestException:
                if attempt == 2:
                    raise CloudError(f'{method} {path}: network error') from None
            else:
                if 200 <= r.status_code < 300:
                    return r
                if r.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise CloudError(f'{method} {path}: HTTP {r.status_code}')
            time.sleep(2 ** attempt)
        raise CloudError('Unexpected request failure')

    def upsert(self, row):
        self.request('POST', '/rest/v1/scan_runs', params={'on_conflict': 'run_id'},
                     headers={'Prefer': 'resolution=merge-duplicates,return=minimal'}, json=row)

    def rows(self, run_id):
        return self.request('GET', '/rest/v1/scan_runs',
                            params={'run_id': 'eq.' + run_id, 'select': '*'}).json()

    def delete_row(self, run_id):
        self.request('DELETE', '/rest/v1/scan_runs', params={'run_id': 'eq.' + run_id})

    def put(self, name, data, mime='application/zip', overwrite=True):
        self.request('POST', f'/storage/v1/object/{BUCKET}/{name}', data=data,
                     headers={'Content-Type': mime, 'x-upsert': str(overwrite).lower()})

    def get(self, name):
        return self.request('GET', f'/storage/v1/object/authenticated/{BUCKET}/{name}').content

    def delete(self, name):
        self.request('DELETE', f'/storage/v1/object/{BUCKET}', json={'prefixes': [name]})

    def state_exists(self):
        rows = self.request('POST', f'/storage/v1/object/list/{BUCKET}',
                            json={'prefix': 'state', 'search': 'latest.zip', 'limit': 100}).json()
        return any(r.get('name') == 'latest.zip' for r in rows)

    def check_private(self):
        bucket = self.request('GET', f'/storage/v1/bucket/{BUCKET}').json()
        if bucket.get('public') is not False:
            raise CloudError('Storage bucket must be private')


def pack(root):
    out = io.BytesIO()
    total = 0
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            path = root / name
            if path.is_file():
                total += path.stat().st_size
                if total > MAX_BYTES:
                    raise CloudError('Persistent state exceeds 20 MiB uncompressed; review retention')
                z.write(path, name)
    return out.getvalue()


def restore(blob, root):
    if len(blob) > MAX_BYTES:
        raise CloudError('State archive too large')
    # Validate every member before writing any files; never extract arbitrary paths.
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        entries = z.infolist()
        names = [x.filename for x in entries]
        if (len(names) != len(set(names)) or any(n not in FILES for n in names)
                or sum(x.file_size for x in entries) > MAX_BYTES):
            raise CloudError('Invalid state archive')
        if 'data/universe.json' not in names:
            raise CloudError('Persistent universe is missing')
        payloads = {n: z.read(n) for n in names}
        for n, data in payloads.items():
            if n.endswith('.json'):
                json.loads(data)
        for n, data in payloads.items():
            path = root / n
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.cloud.tmp')
            tmp.write_bytes(data)
            tmp.replace(path)
    return len(names)


def status_row(run_id, state):
    keys = ('status', 'progress_percent', 'active_stage', 'total_stages', 'started_at',
            'finished_at', 'window_start', 'window_end', 'market_session', 'elapsed_seconds',
            'prompt_characters', 'stages', 'warnings', 'error')
    row = {k: state[k] for k in keys if k in state}
    row.update(run_id=run_id, updated_at=now(), completed_stages=len(state.get('stages', [])))
    if row.get('status') == 'RUNNING':
        row['progress_percent'] = min(99, row.get('progress_percent', 0))
    return row


def smoke(cloud):
    cloud.check_private()
    ident = 'probe-' + uuid.uuid4().hex
    path = 'checks/' + ident + '.txt'
    data = b'stock-intelligence storage check'
    try:
        cloud.upsert({'run_id': ident, 'status': 'CHECK', 'progress_percent': 0})
        cloud.upsert({'run_id': ident, 'progress_percent': 100})
        rows = cloud.rows(ident)
        if len(rows) != 1 or rows[0]['progress_percent'] != 100:
            raise CloudError('Database write/read verification failed')
        cloud.put(path, data, 'text/plain', overwrite=True)
        if cloud.get(path) != data:
            raise CloudError('Storage write/read verification failed')
    finally:
        # Independent cleanup attempts so one failure cannot suppress the other.
        try:
            cloud.delete(path)
        finally:
            cloud.delete_row(ident)
    print('PASS: private bucket and database write/read/update/delete checks', flush=True)


def seed(cloud):
    cloud.check_private()
    if cloud.state_exists():
        raise CloudError('Cloud state already exists; seed refused to prevent overwrite')
    if (ROOT / 'reports/.scan.lock').exists():
        raise CloudError('Stop local scan before seeding')
    if not (ROOT / 'data/universe.json').is_file():
        raise CloudError('Local universe missing')
    blob = pack(ROOT)
    # Validate local contents in memory before upload.
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for n in z.namelist():
            if n.endswith('.json'):
                json.loads(z.read(n))
    cloud.put(STATE, blob, overwrite=False)
    print('PASS: local universe, available cache and performance state seeded', flush=True)


def run(cloud, refresh=False):
    run_id = f"{os.getenv('GITHUB_RUN_ID', 'local-' + uuid.uuid4().hex)}-{os.getenv('GITHUB_RUN_ATTEMPT', '1')}"
    if not re.fullmatch(r'[a-zA-Z0-9-]+', run_id):
        raise CloudError('Invalid run identifier')
    start = now()
    state = {'status': 'RUNNING', 'progress_percent': 0, 'active_stage': 'restore_state',
             'started_at': start, 'stages': [], 'warnings': []}
    proc = None
    cloud.upsert(status_row(run_id, state))
    try:
        cloud.check_private()
        if cloud.state_exists():
            print(f'Restored {restore(cloud.get(STATE), ROOT)} persistent files', flush=True)
        else:
            print('No cloud state yet; starting with a fresh universe', flush=True)
        status_path = ROOT / 'reports/scan_status.json'
        if status_path.exists():
            raise CloudError('Cloud runner expects a fresh workspace; existing scan status found')
        args = [sys.executable, '-u', 'main.py']
        if refresh:
            args.append('--refresh-universe')
        # Only the wrapper needs the Supabase key; do not expose it to scanner subprocesses.
        env = {k: v for k, v in os.environ.items() if k not in ('SUPABASE_SECRET_KEY', 'SUPABASE_URL')}
        proc = subprocess.Popen(args, cwd=ROOT, env=env)
        last_raw, last_sent = None, 0.0
        while proc.poll() is None:
            if status_path.exists():
                try:
                    raw = status_path.read_text(encoding='utf-8')
                    current = json.loads(raw)
                except (OSError, ValueError):
                    time.sleep(2)
                    continue
                # Do not publish a completed status before durable uploads succeed.
                state = current
                if current.get('status') == 'RUNNING' and (raw != last_raw or time.monotonic() - last_sent >= 30):
                    try:
                        cloud.upsert(status_row(run_id, current))
                        last_raw, last_sent = raw, time.monotonic()
                    except CloudError:
                        print('WARNING: progress update failed; will retry', flush=True)
                        time.sleep(5)
            time.sleep(2)
        if status_path.exists():
            state = json.loads(status_path.read_text(encoding='utf-8'))
        if proc.returncode or state.get('status') not in TERMINAL or not state.get('prompt_is_new'):
            raise CloudError(f'Scanner failed (exit {proc.returncode}); previous cloud state retained')
        prompt = (ROOT / 'reports/latest_prompt.txt').read_bytes()
        if not prompt.strip():
            raise CloudError('New prompt is empty')
        ranking = json.loads((ROOT / 'data/rankings.json').read_text(encoding='utf-8'))
        row = status_row(run_id, state)
        counts = ranking['queue_counts']
        row.update(universe_count=ranking['coverage']['universe_count'],
                   swing_count=counts['swing'], unusual_activity_count=counts['unusual_activity'],
                   long_term_count=counts['long_term'], watchlist_count=counts['watchlist'],
                   summary={'coverage': ranking['coverage'], 'queue_counts': counts,
                            'rankings': {k: v[:7] for k, v in ranking['rankings'].items()}})
        path = f'reports/{run_id}.txt'
        cloud.upsert({'run_id': run_id, 'status': 'RUNNING', 'active_stage': 'publish_results',
                      'progress_percent': 99, 'updated_at': now()})
        cloud.put(path, prompt, 'text/plain; charset=utf-8')
        cloud.put(STATE, pack(ROOT))
        row['prompt_path'] = path
        row['updated_at'] = now()
        cloud.upsert(row)
        print('PASS: cloud scan results and persistent state saved', flush=True)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        # Do not send provider error bodies or credentials to database/logs.
        message = str(exc) if isinstance(exc, CloudError) else type(exc).__name__
        row = status_row(run_id, state)
        row.update(status='FAILED', error=message, finished_at=now(), updated_at=now(),
                   progress_percent=min(99, row.get('progress_percent', 0)))
        try:
            cloud.upsert(row)
        except CloudError:
            print('WARNING: could not publish failure status', flush=True)
        print('Cloud run failed: ' + message, file=sys.stderr, flush=True)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--seed', action='store_true')
    parser.add_argument('--refresh-universe', action='store_true')
    args = parser.parse_args()
    load_dotenv(ROOT / '.env')
    try:
        cloud = Cloud()
        if args.check:
            smoke(cloud)
        elif args.seed:
            seed(cloud)
        else:
            return run(cloud, args.refresh_universe)
        return 0
    except Exception as exc:
        print('Cloud setup failed: ' + (str(exc) if isinstance(exc, CloudError) else type(exc).__name__), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
