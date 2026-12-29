"""Reproducible warm renders, local transcript pricing and SQLite reconciliation. JSON on stdout."""
import argparse
from decimal import Decimal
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
        sb.write_tok('t1', **{'in': '30.1M'}, out='290k', turn='1.8400', hit='97.4')
        if not list(Path(sb.tmp).glob('claude-sl-git-*')):
            raise ValueError('Missing warm Git cache')

        def check(result):
            line = result.stdout
            required = ['demo', 'main', 'Opus 5.5', 'ctx 42% 419k', '5h 21%', '$17.54', '↑30.1M']
            required += ['97%'] if columns == 80 else ['7d 50%', '+$1.84', 'hit 97.4%', '↓290k', 'api 52m']
            return (result.returncode == 0 and not result.stderr and len(line.splitlines()) == 1
                    and all(label in strip(line) for label in required) and width(line) <= columns - 4)

        return measure(lambda: sb.render(payload, columns, raw=True), check, count)


def local_pricing(count):
    """Two projects, one copied message, 5,000 unique requests. Never inspect the user's projects."""
    with tempfile.TemporaryDirectory() as tmp:
        now = int(time.time())
        stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
        for project, start, end in [('a', 0, 2500), ('b', 2499, 5000)]:
            folder = Path(tmp) / 'projects' / project
            folder.mkdir(parents=True)
            with (folder / 'main.jsonl').open('w') as f:
                for i in range(start, end):
                    msg = dict(id=str(i), model='claude-sonnet-4-6', stop_reason='end_turn',
                               usage=dict(input_tokens=1000, output_tokens=200,
                                          cache_read_input_tokens=0, cache_creation_input_tokens=0))
                    f.write(json.dumps(dict(timestamp=stamp, message=msg)) + '\n')
        env = dict(os.environ, CLAUDE_CONFIG_DIR=tmp, CLAUDE_SL_TMP=tmp)
        args = [sys.executable, '-I', TOKENS.__file__, str(Path(tmp) / 'projects/a/main.jsonl'),
                'main', 'local=local', 'budget=100']
        def run():
            out = subprocess.check_output(args, env=env, text=True, timeout=30)
            return dict(line.split('=', 1) for line in out.splitlines())

        def correct(r):
            return (r.get('rcost') == '15.0000' and r.get('rtoday') == '30.0000'
                    and r.get('rlimit') == '100.0000' and r.get('runpriced') == '0')

        def cold():
            with tempfile.TemporaryDirectory(dir=tmp) as isolated:
                env['CLAUDE_SL_TMP'] = isolated
                try:
                    return run()
                finally:
                    env['CLAUDE_SL_TMP'] = tmp

        return {'local_5000': measure(run, correct, count),
                'local_5000_cold': measure(cold, correct, count)}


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
            expected = Decimal(size // 2 * 35 + size % 2 * 30) / 1000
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
                    lambda: TOKENS.relay_ledger(db, 's', TOKENS.new_state(), now, *bounds), check, count)
            return scenarios
        finally:
            conn.close()


def backlog(count):
    """5,000 messages share one usage signature. Only 2,500 have local proxy rows."""
    now = int(time.time())
    bounds = TOKENS.day_bounds(now)
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, 'backlog.db')
        conn = sqlite3.connect(db)
        try:
            conn.executescript("""
                CREATE TABLE proxy_request_logs(request_id TEXT, session_id TEXT, provider_id TEXT,
                    app_type TEXT, data_source TEXT, status_code INTEGER, created_at INTEGER,
                    input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
                    cache_creation_tokens INTEGER, total_cost_usd TEXT);
                CREATE INDEX session_idx ON proxy_request_logs(session_id);
                CREATE TABLE model_pricing(model_id TEXT, input_cost_per_million TEXT,
                    output_cost_per_million TEXT, cache_read_cost_per_million TEXT,
                    cache_creation_cost_per_million TEXT);
                INSERT INTO model_pricing VALUES('demo','5','25','0','0');
                CREATE TABLE providers(id TEXT, app_type TEXT, is_current INTEGER, limit_daily_usd TEXT, meta TEXT);
                INSERT INTO providers VALUES('A','claude',1,'100','{}');
                CREATE TABLE usage_daily_rollups(date TEXT, app_type TEXT, provider_id TEXT, total_cost_usd TEXT);
            """)
            conn.executemany("INSERT INTO proxy_request_logs VALUES (?, ?, ?, 'claude','proxy',200,?,1000,200,0,0,'0.02')",
                             ((str(i), 'local' if i < 2500 else 'other', 'A' if i < 2500 else 'B', now)
                              for i in range(10000)))
            conn.execute("INSERT INTO usage_daily_rollups VALUES (?,'claude','A','1.25')",
                         (time.strftime('%Y-%m-%d', time.localtime(now)),))
            conn.commit()
            st = TOKENS.new_state()
            for i in range(5000):
                st.add(TOKENS.Usage(str(i), True, 1000, 200, 0, 0, 0, 'demo', now), True)

            def check(result):
                # 金额说明一半入账、一半自算：账本 2500 × 0.02 + 尾部 2500 × 0.01
                return (result['cost'] == 75 and result['today_global'] == Decimal('226.25')
                        and result['today_cur'] == Decimal('51.25') and result['uncertain'])

            return measure(lambda: TOKENS.relay_ledger(db, 'local', st, now, *bounds), check, count)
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
    results.update(local_pricing(args.samples))
    results['reconcile_5000'] = backlog(args.samples)
    for size in args.rows:
        results.update(ledger(size, args.samples))
    print(json.dumps(dict(environment=env, results=results), indent=2))


if __name__ == '__main__':
    main()
