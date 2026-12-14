"""Reproducible warm renders and synthetic SQLite reconciliation. JSON on stdout."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
from _util import Sandbox, TOKENS, strip, width


def measure(run, check, count):
    samples = []
    for i in range(count + 1):
        start = time.perf_counter_ns()
        result = run()
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if not check(result):
            raise ValueError(f'Incorrect benchmark result: {result!r}')
        if i:  # exclude one warmup
            samples.append(round(elapsed, 3))
    ordered = sorted(samples)
    return {'median_ms': statistics.median(samples),
            'p95_ms': ordered[math.ceil(count * .95) - 1], 'samples_ms': samples}


def render(columns, count):
    with Sandbox(conf_extra='status_page = off') as sb:
        payload = sb.stdin(q5=21, q7=50, cache=3000)
        sb.write_tok('t1', **{'in': '30.1M'}, out='290k', rate='$4.9/h', hit='97.4')
        if not list(Path(sb.tmp).glob('claude-sl-git-*')):
            raise ValueError('Missing warm Git cache')

        def check(result):
            line = result.stdout.rstrip('\n')
            return (result.returncode == 0 and not result.stderr and len(line.splitlines()) == 1
                    and 'ctx 42%' in strip(line) and width(line) <= columns - 4)

        return measure(lambda: sb.render(payload, columns, raw=True), check, count)


def ledger(size, count):
    now = int(time.time())
    bounds = TOKENS.day_bounds(now)
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, 'synthetic.db')
        conn = sqlite3.connect(db)
        try:
            conn.executescript("""
                CREATE TABLE proxy_request_logs(session_id TEXT, provider_id TEXT, app_type TEXT,
                    created_at INTEGER, total_cost_usd TEXT, input_tokens INTEGER, output_tokens INTEGER);
                CREATE TABLE providers(id TEXT, app_type TEXT, is_current INTEGER, limit_daily_usd TEXT, meta TEXT);
                INSERT INTO providers VALUES ('B','claude',1,'','{}');
            """)
            conn.executemany("INSERT INTO proxy_request_logs VALUES ('s','B','claude',?,?,10,20)",
                             ((now, ('0.03', '0.005')[i % 2]) for i in range(size)))
            expected = (size // 2 * 35 + size % 2 * 30) / 1000
            scenarios = {}
            for limited in (False, True):
                conn.execute('UPDATE providers SET limit_daily_usd=?', ('50' if limited else '',))
                conn.commit()

                def check(result):
                    return (result['cost'] == result['today_global'] == expected
                            and result['unpriced'] == 0
                            and result['today_cur'] == (expected if limited else None)
                            and result['limit'] == (50 if limited else None))

                key = f"ledger_{size}_" + ('limit' if limited else 'global')
                scenarios[key] = measure(
                    lambda: TOKENS.relay_ledger(db, 's', {'unl': {}}, now, *bounds), check, count)
            return scenarios
        finally:
            conn.close()


def command(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True, timeout=10).splitlines()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=25)
    parser.add_argument('--rows', type=int, nargs='+', default=[20000, 100000, 300000])
    args = parser.parse_args()
    if min(args.samples, *args.rows) < 1:
        parser.error('samples and rows must be positive')
    env = dict(commit=command('git', 'rev-parse', 'HEAD'), os=platform.platform(),
               arch=platform.machine(), python=platform.python_version(), sqlite=sqlite3.sqlite_version,
               bash=command('bash', '--version'), jq=command('jq', '--version'))
    results = {f'render_{cols}': render(cols, args.samples) for cols in (80, 220)}
    for size in args.rows:
        results.update(ledger(size, args.samples))
    print(json.dumps(dict(environment=env, results=results), indent=2))


if __name__ == '__main__':
    main()
