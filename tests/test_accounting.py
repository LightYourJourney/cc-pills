"""独立算例，覆盖增量读取、计价、账本重放与展示。"""
import calendar
from contextlib import closing
from decimal import Decimal
import json
import os
import random
import sqlite3
import sys
import time
from unittest import mock

from _util import Sandbox, iso_utc, strip
import test_tokens as fixtures


class Accounting(fixtures.Base):
    make_db = fixtures.Relay.make_db

    def setUp(self):
        super().setUp()
        self.now = int(time.time())
        self.db = self.make_db(self.now)
        self.tp = self.write('a.jsonl', [])

    def row(self, mid='m', age=0, **usage):
        o = json.loads(fixtures.line(mid, 1000, 200, 'end_turn', iso_utc(self.now - age)))
        o['message']['usage'].update(usage)
        return json.dumps(o)

    def append(self, *rows):
        with open(self.tp, 'a') as f:
            for row in rows:
                f.write(row + '\n')

    def read(self):
        result = self.run_tok(self.tp, 'sess', 'relay=' + self.db)
        self.assertTrue(result.stdout, result.stderr)
        return dict(x.split('=', 1) for x in result.stdout.splitlines())

    def query(self, sql, args=()):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute(sql, args)

    def proxy(self, rid, sid='sess', age=0, amount='0.01'):
        self.query("insert into proxy_request_logs values(?,?,'p','claude','proxy',200,?,1000,200,0,0,?)",
                   (rid, sid, self.now - age, amount))

    def test_reference_prices(self):
        rng = random.Random(14)
        for i in range(2000):
            a, b, r, w = [rng.randrange(100000) for _ in range(4)]
            h = rng.randrange(w + 1)
            if i < 200:
                a, b, r, w, h = 1000 - 5*i, i, 0, 0, 0
            # 单价 × 4 后全程整数运算，独立于生产代码的 Decimal 和 1.6 倍折算。
            ref = Decimal(20*a + 100*b + 2*r + 25*(w-h) + 40*h) / 4000000
            got = self.t.msg_cost([5, 25, 0.5, 6.25], ['m', a, b, r, w, h, 0, 0])
            self.assertEqual(got, ref)
        self.append(self.row(input_tokens=990, output_tokens=2))
        self.assertEqual(Decimal(self.read()['rcost']), Decimal('0.005'))
        self.assertEqual(self.t.pace(4.52, 5.65, 60, [], [50, 80], 3600)[0], 'high')

    def test_new_database_and_foreign_app_do_not_expire_recent_tail(self):
        self.query('delete from proxy_request_logs')
        self.append(self.row(age=120))
        self.assertEqual(self.read()['rcost'], '0.0100')
        self.proxy('codex')
        self.query("update proxy_request_logs set app_type='codex'")
        self.assertEqual(self.read()['rcost'], '0.0100')

    def test_session_and_single_use(self):
        self.append(self.row('a'), self.row('b'))
        self.proxy('foreign', 'elsewhere')
        self.proxy('session:a', 'elsewhere')
        self.assertEqual(self.read()['rcost'], '0.0200')
        self.proxy('one')
        self.assertEqual(self.read()['rcost'], '0.0200')
        self.proxy('two')
        self.assertEqual(self.read()['rcost'], '0.0200')
        self.query("delete from proxy_request_logs where session_id='sess'")
        self.assertEqual(self.read()['rcost'], '0.0200')

    def test_unassigned_stays_visible(self):
        self.append(self.row())
        self.proxy('loose', None)
        out = self.read()
        self.assertEqual(out['rcost'], '0.0100')
        self.assertEqual(out['runcertain'], '1')
        with Sandbox() as sb:
            sb.write_tok('acct', rcost=out['rcost'], runcertain='1')
            result = sb.render(sb.stdin('acct'), env={'ANTHROPIC_BASE_URL': 'https://gw.example'})
            self.assertIn('$0.01?', strip(result))

    def test_late_reconciliation_is_reversible(self):
        self.append(self.row(age=1200))
        self.assertEqual(self.read()['rcost'], '0.0100')
        self.proxy('late', age=1200, amount='0.50')
        self.assertEqual(self.read()['rcost'], '0.5000')
        self.query("delete from proxy_request_logs where request_id='late'")
        self.assertEqual(self.read()['rcost'], '0.0100')
        os.unlink(os.path.join(self.d, 'claude-statusline-sess.json'))
        self.assertEqual(self.read()['rcost'], '0.0100')

    def test_interleaved_and_evicted_corrections(self):
        self.append(self.row('a'), self.row('b'), self.row('a'))
        self.write('a/subagents/child.jsonl', [self.row('a')])
        self.assertEqual(self.read()['msgs'], '2')
        self.append(*(self.row(str(i)) for i in range(4100)))
        self.read()
        self.append(self.row('a', output_tokens=300))
        current = self.read()
        self.assertEqual(current['msgs'], '4102')
        st = self.state('sess')
        self.assertEqual((st['in'], st['out']), (4102000, 820500))
        os.unlink(os.path.join(self.d, 'claude-statusline-sess.json'))
        self.assertEqual(self.read(), current)

    def test_late_ttl_and_incomplete_inputs(self):
        self.append(self.row(cache_creation_input_tokens=1000000))
        self.assertEqual(self.read()['rcost'], '6.2600')
        self.append(self.row(cache_creation_input_tokens=1000000,
                             cache_creation={'ephemeral_1h_input_tokens': 1000000}))
        self.assertEqual(self.read()['rcost'], '10.0100')
        for key in ('input_tokens', 'cache_creation_input_tokens'):
            self.append(self.row(key, cache_read_input_tokens=500, **{key: None}))
            self.assertNotIn('hit', self.read())
            self.append(self.row(key, cache_read_input_tokens=500))
            self.assertIn('hit', self.read())

    def test_missing_identity_and_timestamp(self):
        self.append(self.row(None), self.row().replace(iso_utc(self.now), 'unknown'))
        out = self.read()
        self.assertEqual(out['runpriced'], '1')
        self.assertEqual(out['rtoday'], '0.0000')
        self.assertEqual(out['runcertain'], '1')

    def test_edit_then_append(self):
        self.write('a.jsonl', [self.row(input_tokens=10) + ' '*100])
        self.read()
        self.write('a.jsonl', [self.row(input_tokens=90) + ' '*100, self.row('b', input_tokens=2)])
        self.assertEqual(self.read()['in'], '92')

    def test_gateway_natural_month(self):
        for year, month in [(2026, 2), (2028, 2), (2026, 4), (2026, 12)]:
            start = calendar.timegm((year, month, 1, 0, 0, 0))
            reset = start + calendar.monthrange(year, month)[1]*86400
            argv = ['tok', self.tp, 'sess', f'sp=10,{reset},monthly']
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(self.t.time, 'time', return_value=start+172800), \
                    mock.patch.object(self.t, 'emit') as emit:
                self.t.main()
            self.assertIn('spout=18d0h', emit.call_args.args[0])

    def test_weekly_gateway_and_delayed_dollars(self):
        with Sandbox() as sb:
            env = {'ANTHROPIC_BASE_URL': 'https://gateway.example'}
            sb.write_tok('t1', rcost='1', rtoday='4', rglobal='10', rlimit='20')
            spend = dict(period='weekly', used_percentage=50, used_usd=10, limit_usd=20)
            self.assertIn('$1.00 $10.00', strip(sb.render(sb.stdin(spend=spend), env=env)))
            spend.update(period='daily', used_percentage=100)
            result = strip(sb.render(sb.stdin(spend=spend), env=env))
            self.assertIn('UTC 今日 100% 用尽', result)
            self.assertNotIn('$10.00', result)
            spend.update(used_percentage=70)
            self.assertIn('UTC 今日 70%', strip(sb.render(sb.stdin(spend=spend), env=env)))

    def test_absolute_eta_ages_and_expires(self):
        with Sandbox() as sb:
            frame = sb.stdin(q5=97)
            for remaining, expected in [(140, 'out 2m'), (-120, None)]:
                sb.write_tok('t1', q5lv='bad', q5out='12m', q5eta=str(sb.now + remaining))
                result = strip(sb.render(frame))
                self.assertNotIn('out 12m', result)
                if expected:
                    self.assertIn(expected, result)
                else:
                    self.assertNotIn('out ', result)
                    self.assertNotIn('用尽', result)

    def test_burst_and_history_replay(self):
        import runpy
        replay = runpy.run_path(os.path.join(fixtures.REPO, 'tools', 'forecast.py'))['evaluate']
        st = {'trk': {}}
        self.t.track(st, 'q5', 0, 1000)
        self.t.track(st, 'q5', 50, 1400)
        self.assertEqual(self.t.forecast(st, 'q5', 50, 19000, 1400, [50, 80], {}), ('ok', '-'))
        self.t.track(st, 'q5', 60, 1500)
        self.assertNotEqual(self.t.forecast(st, 'q5', 60, 19000, 1500, [50, 80], {})[1], '-')
        w = dict(kind='q5', reset=19000, observations=[[4600, 50]])
        result = replay([w, dict(w, exhausted_at=8200), dict(w, exhausted_at=None),
                         dict(w, exhausted_at=8300), dict(w, exhausted_at=8100)])
        self.assertEqual(result['samples'], 4)
        self.assertEqual(result['skipped_windows'], 1)
        self.assertEqual(result['false_positive_rate'], 1)
        self.assertAlmostEqual(result['mae_seconds'], 200/3)
        self.assertEqual(result['early_rate'], 1/3)
        self.assertEqual(result['late_rate'], 1/3)

    def test_delayed_billing_is_not_new_spend(self):
        self.append(self.row(age=1600))
        self.read()
        st = self.state('sess')
        st['trk']['cost'].update(t0=self.now-900, lt=self.now-300)
        with open(os.path.join(self.d, 'claude-statusline-sess.json'), 'w') as f:
            json.dump(st, f)
        self.proxy('late', age=1600, amount='20')
        out = self.read()
        self.assertEqual(out['rcost'], '20.0000')
        self.assertEqual(out['rate'], '$0.00/h')

    def test_rotating_history_and_duplicate_across_files(self):
        self.write('a.jsonl', [self.row('one'), ' '*300000, self.row('two')])
        self.assertEqual(self.read()['msgs'], '2')
        self.write('a.jsonl', [self.row('one'), ' '*300000, self.row('two', output_tokens=900), self.row('three')])
        for _ in range(3):
            self.read()
        self.assertEqual(self.state('sess')['out'], 1300)

    def test_reference_across_accounts_days_and_rollups(self):
        rng = random.Random(537)
        midnight, tomorrow = map(int, self.t.day_bounds(self.now))
        day = time.strftime('%Y-%m-%d', time.localtime(self.now))
        session = local = provider = 0
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("insert into providers values ('A','claude',1,'90','{}')")
            c.execute('create table usage_daily_rollups(date text, app_type text, provider_id text, total_cost_usd text)')
            for i in range(3000):
                sid = rng.choice(('sess', 'other'))
                app = rng.choice(('claude', 'codex'))
                pid = rng.choice(('_session', 'A', 'B'))
                stamp = rng.choice((midnight-1, midnight, self.now, tomorrow-1, tomorrow))
                amount = rng.randrange(1, 1000)
                price = str(Decimal(amount) / 10000)
                date = time.strftime('%Y-%m-%d', time.localtime(stamp))
                if i % 3:
                    c.execute("insert into proxy_request_logs values(?,?,?,?, 'proxy',200,?,1,2,0,0,?)",
                              (str(i), sid, pid, app, stamp, price))
                    if app == 'claude' and sid == 'sess':
                        session += amount
                else:
                    c.execute('insert into usage_daily_rollups values(?,?,?,?)', (date, app, pid, price))
                if date == day and app == 'claude':
                    local += amount
                    if pid == 'A':
                        provider += amount
        result = self.t.relay_ledger(self.db, 'sess', {'unl': {}}, self.now, midnight, tomorrow)
        for key, value in [('cost', session), ('today_global', local), ('today_cur', provider)]:
            self.assertEqual(result[key], Decimal(value) / 10000)
