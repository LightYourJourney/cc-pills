"""独立算例，覆盖增量读取、计价、账本重放与展示。"""
import calendar
from contextlib import closing
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import runpy
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

from _util import Sandbox, _load, iso_utc, strip
import test_tokens as fixtures


HISTORY = str(Path(fixtures.PATH).with_name('statusline-history.py'))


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
            got = self.t.msg_cost([5, 25, 0.5, 6.25], self.t.Usage('m', True, a, b, w, r, h, 'm', 0))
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

    def test_incomplete_message_is_claimed_only_by_its_identity(self):
        """缺输出或读取量的消息不按四种用量配账本行（缺的数不能当 0 比），只认 session:<id>。"""
        for key, out_tokens, shown in (('output_tokens', 0, '0.5050'), ('cache_read_input_tokens', 200, '0.5100')):
            with self.subTest(key):
                self.query('delete from proxy_request_logs')
                Path(self.d, 'claude-statusline-sess.json').unlink(missing_ok=True)
                event = json.loads(self.row(key, age=60))
                del event['message']['usage'][key]
                self.write('a.jsonl', [json.dumps(event)])
                self.query("insert into proxy_request_logs values('same','sess','p','claude','proxy',200,?,1000,?,0,0,'0.5')",
                           (self.now - 60, out_tokens))
                result = self.read()
                self.assertEqual((result['rcost'], result['runcertain']), (shown, '1'))
                self.proxy('session:' + key, amount='2')
                result = self.read()
                self.assertEqual(result['rcost'], '2.5000')
                self.assertNotIn('runcertain', result)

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

    def test_interleaved_and_late_corrections(self):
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
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            env = {'ANTHROPIC_BASE_URL': 'https://gateway.example'}
            sb.write_tok('t1', rsource='ccswitch', rcost='1', rtoday='4', rglobal='10', rlimit='20')
            spend = dict(period='weekly', used_percentage=50, used_usd=10, limit_usd=20)
            self.assertIn('$1.00 全库 $10.00', strip(sb.render(sb.stdin(spend=spend), env=env)))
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
        for now, value in ((1560, 62), (1620, 65), (1680, 68)):         # 近期速率可信（≥3 次、跨度 ≥60 秒）
            self.t.track(st, 'q5', value, now)
        self.assertNotEqual(self.t.forecast(st, 'q5', 68, 19000, 1680, [50, 80], {})[1], '-')
        w = dict(kind='q5', reset=19000, observations=[[4600, 50]])
        result = replay([w, dict(w, exhausted_at=8200), dict(w, exhausted_at=None),
                         dict(w, exhausted_at=8300), dict(w, exhausted_at=8100)])
        self.assertEqual(result['samples'], 4)
        self.assertEqual(result['skipped_windows'], 1)
        self.assertEqual(result['false_positive_rate'], 1)
        self.assertAlmostEqual(result['mae_seconds'], 200/3)
        self.assertEqual(result['early_rate'], 1/3)
        self.assertEqual(result['late_rate'], 1/3)

    def test_only_recent_pace_warns_before_confirmed_eta(self):
        """日限额（及网关日限额）：只有近期速率预测用完时先报「偏快」，满三次正增量且跨一分钟后才报倒计时。
        5h 不再输出「偏快」（12-16 用户裁定）。"""
        state = {'trk': {}}
        for now, value in [(4000, 0), (4390, 5), (4400, 10)]:
            self.t.track(state, 'day', value, now)
        fields = {}
        self.assertEqual(self.t.window_pace(state, 'day', 10, 100, 13600, 4400, 1800, True, 4400, [50,80], fields),
                         ('warn', 'risk'))
        self.assertEqual(fields, {})
        self.t.track(state, 'day', 15, 4490)
        self.t.window_pace(state, 'day', 15, 100, 13510, 4490, 1800, True, 4490, [50,80], fields)
        self.assertGreater(int(fields['deta']), 4490)

    def read_turn(self, pid):
        result = self.run_tok(self.tp, 'sess', 'relay=' + self.db, 'pid=' + pid)
        self.assertTrue(result.stdout, result.stderr)
        return dict(x.split('=', 1) for x in result.stdout.splitlines())

    def shift_turn_time(self, seconds):
        st = self.state('sess')
        st['turn']['t'] -= seconds
        self.put_state('sess', st)

    def test_delayed_billing_is_not_new_spend(self):
        """账本里迟到的旧行（时间早于上次采样）不是本轮花费：起点平移，本轮花费保持 0。"""
        self.append(self.row(age=1600))
        self.read_turn('a')
        self.shift_turn_time(300)
        self.proxy('late', age=1600, amount='20')
        out = self.read_turn('b')
        self.assertEqual(out['rcost'], '20.0000')
        self.assertEqual(out['turn'], '0.0000')

    def test_streaming_completion_after_a_refresh_counts_toward_the_ledger_turn(self):
        first = json.loads(self.row('s', age=400, input_tokens=0, output_tokens=1))
        first['message']['stop_reason'] = None
        self.write('a.jsonl', [json.dumps(first)])
        self.read_turn('a')
        self.shift_turn_time(200)
        self.append(self.row('s', age=100, input_tokens=0, output_tokens=400000))
        out = self.read_turn('b')
        self.assertGreater(float(out['turn']), 5)                       # 补全的 400000 输出 ≈ $10

    def test_bill_matches_from_ten_minutes_before_to_one_hour_after_the_message(self):
        """账本行与消息按时刻认同一笔：一条响应可以流十几分钟（消息的时刻是首块的，账本行写在结束时），
        账本行最多晚一小时、早 600 秒。认得出的只计账本金额；认不出的账本行与自算尾部都计。"""
        for late, cost in ((-700, '0.5100'), (-500, '0.5000'), (1400, '0.5000'), (3500, '0.5000'), (3700, '0.5100')):
            with self.subTest(late=late):
                self.write('a.jsonl', [self.row('m', age=4000)])
                self.query('delete from proxy_request_logs')
                self.proxy('r', age=4000 - late, amount='0.5')
                out = self.read()
                self.assertEqual((out['rcost'], 'runcertain' in out), (cost, False))

    def test_estimate_replaced_by_a_cheaper_bill_lowers_the_turn(self):
        """账本行取代尾部估算时会话金额会回落（供应商倍率小于 1）：改的是本轮的账，本轮花费跟着降，不能比整个会话还贵。"""
        self.read_turn('a')                                                 # 空会话：从 0 起算
        self.append(self.row())
        out = self.read_turn('a')
        self.assertEqual(out['turn'], out['rcost'])
        self.assertGreater(float(out['turn']), 0.004)
        self.proxy('r', amount='0.002')
        out = self.read_turn('a')
        self.assertEqual((out['turn'], out['rcost']), ('0.0020', '0.0020'))

    def test_overlapping_samples_do_not_count_a_billed_row_twice(self):
        """相邻采样区间重叠 TURN_LAG 秒：上次已计入的账本行不能再算新发生，否则同一轮里的历史补记会漏进本轮花费。"""
        self.append(self.row(age=1600))
        self.proxy('old', age=1600, amount='5')
        self.read_turn('a')
        self.proxy('r1', age=self.now - int(time.time()) + 1, amount='1')
        first = self.read_turn('b')
        self.proxy('late', age=7200, amount='2')
        self.assertEqual((first['turn'], self.read_turn('b')['turn']), ('1.0000', '1.0000'))

    def test_rows_in_the_margin_of_the_first_sample_are_not_new_spend(self):
        """第一次采样就记下前 5 秒内已计入的账本行：下一轮区间还会扫到它，不扣掉的话同额的历史补记会漏进本轮。"""
        self.proxy('r1', age=self.now - int(time.time()) + 1, amount='1')
        self.read_turn('a')
        self.proxy('late', age=7200, amount='2')
        self.assertEqual(self.read_turn('b')['turn'], '0.0000')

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
        st = self.t.new_state()
        bill = self.t.ccswitch_bill(self.db, 'sess', st, self.t.Turn(st), self.now)
        self.assertEqual((bill.total, bill.today_all, bill.today),
                         tuple(Decimal(value) / 10000 for value in (session, local, provider)))


class LocalAccounting(fixtures.Base):
    def setUp(self):
        super().setUp()
        self.env['CLAUDE_CONFIG_DIR'] = os.path.join(self.d, 'cfg')
        self.now = int(time.time())
        self.start = int(self.t.day_bounds(self.now)[0])
        self.tp = self.write('cfg/projects/a/main.jsonl', [self.row('m')])

    def row(self, mid, model='claude-opus-5-5', stamp=None, count=1000000):
        event = json.loads(fixtures.line(mid, count, 0, 'end_turn', iso_utc(self.now if stamp is None else stamp)))
        event['message']['model'] = model
        return json.dumps(event)

    def local(self, *extra):
        result = self.run_tok(self.tp, 'test', 'local=local', 'budget=15', *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split('=', 1) for line in result.stdout.splitlines())

    def test_final_block_preserves_missing_fields_but_accepts_explicit_zero(self):
        first = json.loads(self.row('m', count=2000000))
        first['message']['stop_reason'] = None
        first['message']['usage']['output_tokens'] = 100
        for usage, expected in [({}, '8.0020'), ({'output_tokens': 150}, '8.0030'),
                                (dict.fromkeys(first['message']['usage'], 0), '0.0000')]:
            with self.subTest(usage=usage):
                self.write('cfg/projects/a/main.jsonl', [json.dumps(first)])
                self.assertEqual(self.local()['rcost'], '8.0020')
                final = dict(message=dict(id='m', stop_reason='end_turn', usage=usage))
                with open(self.tp, 'a') as f:
                    f.write(json.dumps(final) + '\n')
                result = self.local('budget=7')
                self.assertEqual(result['rcost'], expected)
                self.assertEqual(result['rtoday'], expected)
                self.assertEqual(result.get('dout'), '用尽' if expected != '0.0000' else None)
                self.assertNotIn('rpartial', result)

    def test_zero_usage_start_preserves_metadata_across_refreshes(self):
        first = json.loads(self.row('m', count=0))
        first['message']['stop_reason'] = None
        self.write('cfg/projects/a/main.jsonl', [json.dumps(first)])
        self.assertEqual(self.local()['rcost'], '0.0000')
        final = dict(message=dict(id='m', stop_reason='end_turn', usage={'input_tokens': 1000000}))
        with open(self.tp, 'a') as f:
            f.write(json.dumps(final) + '\n')
        result = self.local()
        self.assertEqual(result['rcost'], '4.0000')
        self.assertEqual(result['rtoday'], '4.0000')
        self.assertNotIn('rpartial', result)

    def test_daily_conflicting_child_is_independent_of_active_session(self):
        self.write('cfg/projects/a/main/subagents/child.jsonl', [self.row('m', count=2000000)])
        other = self.write('cfg/projects/b/empty.jsonl', [])
        for path, sid in ((self.tp, 'test'), (other, 'other'), (self.tp, 'test')):
            with self.subTest(sid=sid):
                output = self.run_tok(path, sid, 'local=local', 'budget=6').stdout
                result = dict(line.split('=', 1) for line in output.splitlines())
                self.assertEqual(result.get('rtoday'), '8.0000')
                self.assertEqual(result.get('rpartial'), 'day')
                self.assertEqual(result.get('ralert'), 'possible')
                self.assertNotIn('rlimit', result)
                self.assertNotIn('dout', result)

    def test_new_session_is_priced_before_its_log_exists(self):
        """Claude Code 从会话一开始就给出日志路径，文件要等第一问才建。还没花过钱的按空日志算，今日合计与日预算
        照常给出；token 与消息数来自日志，没有日志就不报。"""
        new = os.path.join(self.d, 'cfg/projects/a/new.jsonl')

        def run(sid, *extra):
            out = self.run_tok(new, sid, 'local=local', 'budget=3', *extra).stdout
            return dict(l.split('=', 1) for l in out.splitlines())

        got = run('new', 'cost=0')
        self.assertEqual((got['rcost'], got['rtoday'], got['dout']), ('0.0000', '4.0000', '用尽'))
        self.assertFalse({'in', 'out', 'msgs'} & got.keys())
        # 第一问从 0 起算，哪怕第一次见到它时首个响应已经写进日志
        self.write('cfg/projects/a/new.jsonl', [self.row('n')])
        self.assertEqual(run('new', 'cost=4', 'pid=p1')['turn'], '4.0000')
        # 没有可信读数的不出数（渲染侧沿用旧缓存）：日志被删、花费未知、断链
        os.unlink(new)
        self.assertEqual(run('new', 'cost=0'), {}, '日志被删')
        self.assertEqual(run('new', 'cost=8'), {}, '日志被删，又花了钱')
        self.assertEqual(run('unknown'), {}, '花费未知')
        os.symlink(os.path.join(self.d, 'nowhere'), new)
        self.assertEqual(run('link', 'cost=0'), {}, '断链')

    def test_spending_without_ever_a_log_withdraws_the_zero(self):
        """从不写日志的会话（CLAUDE_CODE_SKIP_PROMPT_HISTORY=1）：提问之前按空日志给过 0。花了钱就算不出花费，要写一份
        不带金额的缓存换掉那个 0（渲染侧回落到 $x*）；什么都不输出的话，旧缓存里的 0 会一直显示下去。"""
        path = os.path.join(self.d, 'cfg/projects/a/never.jsonl')
        sources = {'local': 'local=local', 'ccswitch': 'relay=' + fixtures.Relay.make_db(self, self.now), 'stdin': 'x=x'}
        for name, source in sources.items():
            def run(sid, *args):
                out = self.run_tok(path, sid, source, 'budget=5', *args).stdout
                return dict(l.split('=', 1) for l in out.splitlines())

            for sid in (name, name + '-first-seen-late'):
                with self.subTest(sid):
                    if sid == name:
                        self.assertEqual(run(sid, 'cost=0').get('rcost'), None if name == 'stdin' else '0.0000')
                    got = run(sid, 'cost=7', 'pid=p1')
                    self.assertEqual(got.get('tp'), path, '末行是 tp= 的完整输出才会覆盖旧缓存')
                    self.assertFalse({'rcost', 'rtoday', 'rlimit', 'rsource', 'in', 'out', 'msgs'} & got.keys(), got)
                    self.assertEqual(got.get('turn'), '7.0000' if sid == 'stdin' else None, '订阅的金额不靠日志')

    def test_a_new_session_is_compared_with_the_total_of_its_own_category(self):
        """会话还没有自己的消息：类别按 stdin 的模型定，不拿 Claude 与第三方的总和去比日预算。日志里有了就以日志为准。"""
        self.write('cfg/projects/b/other.jsonl', [self.row('d', 'custom-x')])
        asked = self.write('cfg/projects/a/asked.jsonl', ['{"type":"user","message":{"role":"user","content":"hi"}}'])
        new = os.path.join(self.d, 'cfg/projects/a/new.jsonl')
        both, claude, third = ('6.0000', True), ('4.0000', False), ('2.0000', False)
        for name, path, model, want in (
                ('还没有日志', new, 'claude-opus-5-5', claude), ('还没有日志', new, 'custom-x', third),
                ('已提问、没有响应', asked, 'claude-opus-5-5', claude), ('模型名取不到', new, None, both),
                ('日志里已有消息', self.tp, 'custom-x', claude)):
            with self.subTest(name, model=model):
                args = ['local=local', self.CUSTOM, 'budget=5', 'cost=0'] + [f'model={model}'] * bool(model)
                out = self.run_tok(path, f's-{model}-{os.path.basename(path)}', *args).stdout
                got = dict(l.split('=', 1) for l in out.splitlines())
                self.assertEqual((got['rtoday'], got.get('dout') == '用尽'), want)

    def test_partial_day_drops_the_day_rate_tracker(self):
        """今日不完整时合计偏低：丢掉日限额的追踪器，补齐后的差额不当成增速。"""
        self.local()
        self.assertIn('day', self.state('test')['trk'])
        self.write('cfg/projects/b/other.jsonl', [self.row('u', 'claude-unknown')])
        self.assertEqual(self.local()['rpartial'], 'day')
        self.assertNotIn('day', self.state('test')['trk'])

    def test_zero_completion_in_another_file_replaces_billable_partial_usage(self):
        self.write('cfg/projects/a/main.jsonl',
                   [fixtures.line('m', 1000000, 0, None, iso_utc(self.now))])
        self.write('cfg/projects/b/other.jsonl', [self.row('m', count=0)])
        result = self.local('budget=3')
        self.assertEqual(result.get('rtoday'), '0.0000')
        self.assertNotIn('dout', result)

    def test_conflict_still_disables_budget_when_selected_copy_is_zero(self):
        self.write('cfg/projects/a/main.jsonl', [self.row('m'), self.row('reliable', count=500000)])
        self.write('cfg/projects/b/other.jsonl', [self.row('m', model='zero-alias', count=0)])
        result = self.local('budget=3')
        self.assertEqual(result.get('rtoday'), '2.0000')
        self.assertEqual(result.get('rpartial'), 'day')
        self.assertNotIn('rlimit', result)
        self.assertNotIn('dout', result)

    def test_zero_start_in_another_file_keeps_original_day_and_model(self):
        self.write('cfg/projects/a/main.jsonl',
                   [fixtures.line('m', 0, 0, None, iso_utc(self.start - 1))])
        final = json.loads(self.row('m', stamp=self.start + 1))
        del final['message']['model']
        self.write('cfg/projects/b/other.jsonl', [json.dumps(final)])
        result = self.local()
        self.assertEqual(result.get('rtoday'), '0.0000')
        self.assertNotIn('rpartial', result)

    def test_daily_cost_independent_of_active_fork(self):
        event = json.loads(self.row('shared', count=0))
        usage = event['message']['usage']
        usage['cache_creation_input_tokens'] = 1000000
        self.write('cfg/projects/a/main.jsonl', [json.dumps(event)])
        usage['cache_creation'] = {'ephemeral_1h_input_tokens': 1000000}
        other = self.write('cfg/projects/b/other.jsonl', [json.dumps(event)])
        for tp, sid in ((self.tp, 'a'), (other, 'b'), (self.tp, 'a')):
            result = self.run_tok(tp, sid, 'local=local', 'budget=7').stdout
            self.assertIn('rtoday=8.0000', result)
            self.assertIn('dout=用尽', result)

    def test_conflicting_fork_readings_are_stable_but_do_not_predict(self):
        other = self.write('cfg/projects/b/other.jsonl', [self.row('m', count=2000000)])
        amounts = []
        for tp, sid in ((self.tp, 'a'), (other, 'b')):
            output = self.run_tok(tp, sid, 'local=local', 'budget=3').stdout
            values = dict(item.split('=', 1) for item in output.splitlines())
            self.assertEqual(values['rpartial'], 'day')
            self.assertNotIn('rlimit', values)
            self.assertNotIn('dout', values)
            amounts.append(values['rtoday'])
        self.assertEqual(amounts[0], amounts[1])

    def test_only_explicit_same_rank_fields_can_conflict(self):
        self.write('cfg/projects/a/main.jsonl',
                   [fixtures.line('m', 1000000, 0, None, iso_utc(self.now))])
        final = json.loads(self.row('m'))
        del final['message']['usage']['input_tokens']
        self.write('cfg/projects/b/omitted.jsonl', [json.dumps(final)])
        self.write('cfg/projects/b/complete.jsonl', [self.row('m', count=2000000)])
        result = self.local('budget=6')
        self.assertEqual(result.get('rtoday'), '8.0000')
        self.assertNotIn('rpartial', result)
        self.assertEqual(result.get('dout'), '用尽')

    def test_anonymous_usage_only_affects_its_own_day(self):
        for external in (True, False):
            with self.subTest(external=external):
                name = 'cfg/projects/b/other.jsonl' if external else 'cfg/projects/a/main.jsonl'
                today = [] if external else [self.row('m')]
                for stamp, partial in [(self.start - 1, False), (self.start, True), (self.start - 1, False)]:
                    path = self.write(name, today + [self.row(None, stamp=stamp)])
                    result = self.local('budget=3')
                    self.assertEqual(result['rtoday'], '4.0000')
                    self.assertEqual(result.get('rpartial'), 'day' if partial else None)
                    self.assertEqual(result.get('dout'), None if partial else '用尽')
                if external:
                    os.unlink(path)

    def test_other_session_rewrite_and_append_matches_cold_scan(self):
        name = 'cfg/projects/b/other.jsonl'
        self.write(name, [self.row('a'), self.row('b')])
        self.assertEqual(self.local()['rtoday'], '12.0000')
        self.write(name, [self.row('a', count=3000000), self.row('b'), self.row('c')])
        warm = self.local('budget=20')
        self.assertEqual(warm['rtoday'], '24.0000')
        self.assertEqual(warm['dout'], '用尽')
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(self.env, CLAUDE_SL_TMP=tmp):
            self.assertEqual(self.local('budget=20'), warm)

    def run_in_process(self, *extra):
        argv = [fixtures.PATH, self.tp, 'test', 'local=local', 'budget=15', *extra]
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(self.t, 'emit') as emit:
            self.t.main()
        return dict(item.split('=', 1) for item in emit.call_args.args[0])

    def test_budget_spent_inside_current_log_cannot_restart_in_daily_scan(self):
        other = self.write('cfg/projects/b/other.jsonl', [self.row('b')])
        clock = [0]
        scan = self.t.scan_chunk

        def spend_budget(path, *args):
            clock[0] += self.t.TIME_BUDGET
            self.assertEqual(path, self.tp)
            return scan(path, *args)

        with mock.patch.object(self.t.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(self.t, 'scan_chunk', side_effect=spend_budget):
            first = self.run_in_process()
        self.assertEqual(first['rcost'], '4.0000')
        self.assertNotIn('rtoday', first)
        self.assertFalse(os.path.exists(self.t.daily_checkpoint(other)))
        self.assertEqual(self.run_in_process()['rtoday'], '8.0000')

    def test_warm_checkpoint_validation_cannot_starve_new_log(self):
        warm = self.write('cfg/projects/b/warm.jsonl', [self.row('warm')])
        self.assertEqual(self.local()['rtoday'], '8.0000')
        self.write('cfg/projects/z/last.jsonl', [self.row('new')])

        clock = [0]
        checkpoint = self.t.daily_checkpoint(warm)
        read = self.t.load_checkpoint

        def slow_read(path):
            # 校验已追平的断点很慢，待处理的新日志仍必须推进并计入本轮。
            if path == checkpoint:
                clock[0] += 2 * self.t.TIME_BUDGET
            return read(path)

        with mock.patch.object(self.t.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(self.t, 'load_checkpoint', side_effect=slow_read):
            result = self.run_in_process()
        self.assertEqual(result.get('rtoday'), '12.0000')
        self.assertNotIn('rstate', result)

    def test_interrupted_daily_scan_resumes_last_completed_chunk(self):
        lines = [self.row('msg' + str(i)) for i in range(6)]
        other = self.write('cfg/projects/b/other.jsonl', lines)
        size = len((lines[0] + '\n').encode())
        self.t.MAX_CHUNK = size * 2
        scan = self.t.scan_chunk
        offsets = []

        def interrupted(path, fs, *args):
            if path == other:
                offsets.append(fs['off'])
                if len(offsets) == 3:
                    raise KeyboardInterrupt
            return scan(path, fs, *args)

        with mock.patch.object(self.t, 'scan_chunk', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.run_in_process()
            checkpoint = self.t.daily_checkpoint(other)
            self.assertEqual(self.t.load_checkpoint(checkpoint)['files'][other]['off'], 4*size)
            self.assertEqual(self.run_in_process()['rtoday'], '28.0000')
            self.assertEqual(offsets, [0, 2*size, 4*size, 4*size])
        with mock.patch.object(self.t, 'save', wraps=self.t.save) as saves:
            self.assertEqual(self.run_in_process()['rtoday'], '28.0000')
            self.assertNotIn(checkpoint, [call.args[0] for call in saves.call_args_list])

    def test_daily_checkpoint_rejects_stale_version_and_tampering(self):
        other = self.write('cfg/projects/b/other.jsonl', [self.row('b')])
        self.assertEqual(self.local()['rtoday'], '8.0000')
        path = self.t.daily_checkpoint(other)
        for how in ('version', 'missing key', 'unsealed'):
            with self.subTest(how):
                st = self.t.load_checkpoint(path)
                st['msgs']['b'][1] = 9000000                  # 认下这份断点时，今日合计就用这个输入量
                if how == 'version':
                    st['v'] = self.t.STATE_V - 1
                elif how == 'missing key':
                    del st['unknown_reads']
                if how == 'unsealed':
                    Path(path).write_text(json.dumps(st))
                else:
                    self.t.save(path, st)
                self.assertEqual(self.local()['rtoday'], '8.0000')
                self.assertEqual(self.t.load_checkpoint(path)['v'], self.t.STATE_V)

    def test_daily_rotation_eventually_detects_rewrite_outside_tail(self):
        self.t.VERIFY_BLOCK = 512
        name = 'cfg/projects/b/other.jsonl'
        lines = [self.row(str(i)) for i in range(8)]
        path = self.write(name, lines)
        self.assertEqual(self.run_in_process()['rtoday'], '36.0000')
        lines[0] = self.row('0', count=3000000)
        self.write(name, lines + [self.row('8')])
        for _ in range(os.path.getsize(path) // 512 + 2):
            if self.run_in_process()['rtoday'] == '48.0000':
                break
        else:
            self.fail('旧区块从未被复核，早期改写未计入')
        self.assertEqual(self.run_in_process()['rtoday'], '48.0000')

    def test_final_output_retains_model_timestamp_and_hour_detail(self):
        first = json.loads(self.row('m', count=0))
        msg = first['message']
        msg['stop_reason'] = None
        msg['usage'].update(cache_creation_input_tokens=1000000,
                            cache_creation={'ephemeral_1h_input_tokens': 1000000})
        self.write('cfg/projects/a/main.jsonl', [json.dumps(first)])
        self.assertEqual(self.local()['rcost'], '8.0000')
        end = dict(message=dict(id='m', stop_reason='end_turn', usage={'output_tokens': 50}))
        with open(self.tp, 'a') as f:
            f.write(json.dumps(end) + '\n')
        result = self.local()
        self.assertEqual(result['rcost'], '8.0010')
        self.assertEqual(result['rtoday'], result['rcost'])
        self.assertNotIn('rpartial', result)
        # 写入量变了、这一块没带明细：原来的 1h 明细对不上新的写入量，不继承（按 5 分钟价）
        end['message']['usage'] = {'output_tokens': 60, 'cache_creation_input_tokens': 500000}
        with open(self.tp, 'a') as f:
            f.write(json.dumps(end) + '\n')
        self.assertEqual(self.local()['rcost'], '2.5012')

    def test_local_never_uses_ccswitch_and_has_no_30_day_cutoff(self):
        db = fixtures.Relay.make_db(self, self.now)
        self.write('cfg/projects/a/main.jsonl', [self.row('m'), self.row('old', stamp=1577836800)])
        result = self.local('relay=' + db, 'cost=9999')
        self.assertEqual(result['rsource'], 'local')
        self.assertEqual(result['rcost'], '8.0000')
        self.assertEqual(result['rtoday'], '4.0000')
        self.assertEqual(result['rlimit'], '15.0000')
        self.assertEqual(result['runcertain'], '1')

    def quote_full(self, row, spec=''):
        """走生产用的 Books.quote 计价 → (金额, 是否存疑)；每次用独立目录，互不沾染价格事件。"""
        module = runpy.run_path(HISTORY)
        root = Path(tempfile.mkdtemp(dir=self.d))
        with module['books'](root, root / 'cache', self.now, 'UTC', spec) as book:
            return book.quote(module['Row'](*row))

    def quote(self, row, spec=''):
        return self.quote_full(row, spec)[0]

    def test_local_price_units_and_strict_model_matching(self):
        row = ['claude-sonnet-4-5-20250929', 1000000, 1000000, 1000000, 2000000, 1000000, self.now, 0]
        self.assertEqual(self.quote(row), Decimal('28.05'))
        spec = 'custom,1,2,3,4,5;custom,10,20,30,40,50;'
        row[0] = 'custom'
        self.assertEqual(self.quote(row, spec), Decimal('150'))
        for model in ('unknown', 'other/claude-opus-5-5', 'claude-opus-5-50'):
            row[0] = model
            self.assertIsNone(self.quote(row, spec))

    def test_legal_fixed_point_override_rates_roundtrip_before_pricing(self):
        for rate in ('0.000000000', '0.000000001'):
            with self.subTest(rate=rate):
                result = self.local(f'prices=tiny,{rate},1,2,3,4')
                self.assertEqual(result.get('rcost'), '4.0000')  # unrelated built-in model still prices.
                self.assertNotIn('rstate', result)

    def test_long_context_uses_individual_prompt_including_cache(self):
        row = ['claude-haiku-5-5', 1, 0, 99999, 0, 0, self.now, 0]
        self.assertEqual(self.quote(row), Decimal('0.00100009'))
        row[4] = 1                                           # 缓存写入
        self.assertEqual(self.quote(row), Decimal('0.005001075'))

    def test_one_hour_detail_cannot_exceed_the_cache_write_total(self):
        row = ['claude-opus-5-5', 0, 0, 0, 1000000, 3000000, self.now, 0]
        self.assertEqual(self.quote(row), Decimal('8'))     # 按 1h 价算写入总数，5 分钟部分不能是负数

    # 官方价目表逐行照抄（2026-12-29），不引用生产代码：输入、5 分钟写入、1 小时写入、缓存读取、输出，美元 / 百万 token
    # https://platform.claude.com/docs/en/about-claude/pricing
    OFFICIAL = '''
        claude-fable-5-2    8     10     16    0.20  40
        claude-mythos-5-2   8     10     16    0.20  40
        claude-fable-5-1    10    12.50  20    0.25  50
        claude-mythos-5-1   10    12.50  20    0.25  50
        claude-fable-5      10    12.50  20    1     50
        claude-mythos-5     10    12.50  20    1     50
        claude-opus-5-6     4     5      8     0.20  20
        claude-opus-5-5     4     5      8     0.20  20
        claude-opus-5       5     6.25   10    0.50  25
        claude-opus-4-8     5     6.25   10    0.50  25
        claude-opus-4-7     5     6.25   10    0.50  25
        claude-opus-4-6     5     6.25   10    0.50  25
        claude-opus-4-5     5     6.25   10    0.50  25
        claude-opus-4-1     15    18.75  30    1.50  75
        claude-opus-4       15    18.75  30    1.50  75
        claude-sonnet-5-6   2     2.50   4     0.10  10
        claude-sonnet-5-5   2     2.50   4     0.10  10
        claude-sonnet-5     2     2.50   4     0.20  10
        claude-sonnet-4-6   3     3.75   6     0.30  15
        claude-sonnet-4-5   3     3.75   6     0.30  15
        claude-sonnet-4     3     3.75   6     0.30  15
        claude-haiku-5-5    0.10  0.125  0.20  0.01  0.50
        claude-haiku-4-5    1     1.25   2     0.10  5'''

    def test_builtin_claude_prices_match_the_official_table(self):
        module = runpy.run_path(HISTORY)
        root = Path(tempfile.mkdtemp(dir=self.d))
        n = 100000                                           # Haiku 5.5 超过它才按长上下文价
        with module['books'](root, root / 'cache', self.now, 'UTC') as book:
            def quote(model, *counts):                       # 输入、输出、缓存读、缓存写、其中 1 小时写
                return book.quote(module['Row'](model, *counts, self.now, 0))

            for line in self.OFFICIAL.strip().splitlines():
                model, *prices = line.split()
                with self.subTest(model):
                    got = [quote(model, *counts) for counts in
                           ((n, 0, 0, 0, 0), (0, 0, 0, n, 0), (0, 0, 0, n, n), (0, 0, n, 0, 0), (0, n, 0, 0, 0))]
                    self.assertEqual(got, [(Decimal(price) / 10, False) for price in prices])
            # Haiku 5.5 长上下文：0.50 + 2.50 + 0.05 + 0.625 + 1
            self.assertEqual(quote('claude-haiku-5-5', *(10*n, 10*n, 10*n, 20*n, 10*n)), (Decimal('4.675'), False))

    def test_each_builtin_table_counts_from_its_own_check_date(self):
        """新型号单独成表：它在自己的核对日之前标存疑，早就核对过的型号不受影响。"""
        before, after = calendar.timegm((2026, 12, 28, 15, 59, 59)), calendar.timegm((2026, 12, 28, 16, 0, 0))
        for model, stamp, uncertain in (('claude-opus-5-6', before, True), ('claude-opus-5-6', after, False),
                                        ('claude-opus-5-5', before, False)):
            with self.subTest(model=model, stamp=stamp):
                self.assertEqual(self.quote_full([model, 1000000, 0, 0, 0, 0, stamp, 0]), (Decimal(4), uncertain))

    def utc(self, day, clock):
        return calendar.timegm(time.strptime(f'2026-12-{day} {clock}', '%Y-%m-%d %H:%M:%S'))

    def test_deepseek_peak_hours_follow_utc_weekdays_with_half_open_bounds(self):
        """高峰 = UTC 周一到周五 01:00–04:00 与 06:00–10:00，左闭右开；周末全天平时价。"""
        flash = ['deepseek-v4.1-flash', 1000000, 1000000, 1000000, 0, 0, 0, 0]
        pro = ['deepseek-v4-pro'] + flash[1:]
        cases = [(18, '00:59:59', False), (18, '01:00:00', True), (18, '03:59:59', True),
                 (18, '04:00:00', False), (18, '05:59:59', False), (18, '06:00:00', True),
                 (18, '09:59:59', True), (18, '10:00:00', False), (18, '23:59:59', False),
                 (19, '02:00:00', False), (19, '07:00:00', False), (20, '08:00:00', False),
                 (21, '00:59:59', False), (21, '01:00:00', True)]       # 12-18 周五，12-19 / 20 周末，12-21 周一
        for day, clock, peak in cases:
            for row, expected in ((flash, ('0.753', '1.506')), (pro, ('2.662', '5.324'))):
                with self.subTest(day=day, clock=clock, model=row[0]):
                    row[6] = self.utc(day, clock)
                    self.assertEqual(self.quote_full(row), (Decimal(expected[peak]), False))

    def test_deepseek_names_follow_official_aliases_and_nothing_else(self):
        row = ['', 1000000, 1000000, 1000000, 0, 0, self.utc(19, '12:00:00'), 0]
        for model in ('deepseek-flash', 'deepseek-v4.1-flash', 'deepseek-v4.1-flash-1214', 'DeepSeek-V4.1-Flash-1214[1M]',
                      'deepseek-v4-flash', 'deepseek-v4-flash-vision-exp', 'deepseek-flash[1m]', 'deepseek-flash-0101'):
            with self.subTest(model=model):
                row[0] = model
                self.assertEqual(self.quote(row), Decimal('0.753'))
        for model in ('deepseek-v4-pro', 'deepseek-v4-pro-0813', 'deepseek-v4-pro[1m]'):
            with self.subTest(model=model):
                row[0] = model
                self.assertEqual(self.quote(row), Decimal('2.662'))
        for model in ('deepseek-v4.1-pro', 'deepseek-chat', 'deepseek-v4.1-flash-1314', 'deepseek-v4.1-flash-1232',
                      'deepseek-v4.1-flash-20261214', 'deepseek-v4.1-flash-12', 'deepseek-v4-pro-max',
                      'openrouter/deepseek-v4.1-flash', 'deepseek/deepseek-v4-pro', 'deepseek-flash-pro',
                      'deepseek-v4.1-flash-1214-1214', 'deepseek', ''):
            with self.subTest(model=model):
                row[0] = model
                self.assertIsNone(self.quote(row))

    def test_deepseek_cache_writes_cost_the_miss_price(self):
        row = ['deepseek-v4.1-flash', 0, 0, 0, 2000000, 1000000, self.utc(19, '12:00:00'), 0]
        self.assertEqual(self.quote(row), Decimal('0.30'))                  # 5 分钟与 1 小时写入都按未命中价
        row[6] = self.utc(18, '02:00:00')
        self.assertEqual(self.quote(row), Decimal('0.60'))
        row[0] = 'deepseek-v4-pro'
        self.assertEqual(self.quote(row), Decimal('2.64'))

    def test_deepseek_unknown_time_uses_off_peak_and_is_marked_uncertain(self):
        row = ['deepseek-v4.1-flash', 1000000, 1000000, 1000000, 0, 0, -1, 0]
        self.assertEqual(self.quote_full(row), (Decimal('0.753'), True))

    def test_deepseek_before_the_check_date_is_marked_uncertain_like_other_builtin_prices(self):
        row = ['deepseek-v4.1-flash', 1000000, 1000000, 1000000, 0, 0, 0, 0]
        for stamp, expected in ((calendar.timegm((2026, 12, 15, 15, 59, 59)), ('0.753', True)),
                                (calendar.timegm((2026, 12, 15, 16, 0, 0)), ('0.753', False)),
                                (self.utc(15, '02:00:00'), ('1.506', True))):      # 早于核对时间：峰价照判，标存疑
            row[6] = stamp
            self.assertEqual(self.quote_full(row), (Decimal(expected[0]), expected[1]))

    def test_custom_price_overrides_deepseek_builtin_with_a_flat_rate(self):
        # 自定义价从首次检测到（now）起生效：消息取 now 之后最近一个工作日的 02:00 UTC（高峰），写死日期过了那天就必败
        peak = next(t for t in range((self.now // 86400 + 1) * 86400 + 7200, self.now + 5 * 86400, 86400)
                    if time.gmtime(t).tm_wday < 5)
        row = ['deepseek-v4.1-flash', 1000000, 1000000, 1000000, 0, 0, peak, 0]
        self.assertEqual(self.quote_full(row, 'deepseek-v4.1-flash,1,2,3,4,5'), (Decimal(6), False))
        row[0] = 'deepseek-v4.1-flash-1214'      # 日期后缀同样用配给无后缀名的价（与 Claude 一致）；配了完整名的优先
        self.assertEqual(self.quote_full(row, 'deepseek-v4.1-flash,1,2,3,4,5'), (Decimal(6), False))
        self.assertEqual(self.quote(row, 'deepseek-v4.1-flash,1,2,3,4,5;deepseek-v4.1-flash-1214,2,2,2,2,2'), Decimal(6))
        row[0] = 'deepseek-flash'                # 别名之间不互相套用
        self.assertEqual(self.quote(row, 'deepseek-v4.1-flash,1,2,3,4,5'), Decimal('1.506'))

    def test_old_price_file_gains_deepseek_prices_and_stays_readable_by_older_readers(self):
        module = runpy.run_path(HISTORY)
        older = _load('history_without_deepseek', HISTORY)
        older.EXTRA_CATALOG = ()                                  # 还没有 DeepSeek 表的版本
        root = Path(self.d) / 'rates-upgrade'
        flash = ['deepseek-v4.1-flash', 1000000, 1000000, 1000000, 0, 0, self.utc(18, '02:00:00'), 0]
        with module['exclusive'](root):
            older.Books(root, self.now, 'UTC', {}, '')
            old = json.loads((root / 'prices.json').read_text())
            self.assertEqual(list(old['catalog']), [module['LOCAL_PRICES_DATE']])
            # 旧文件没有 DeepSeek：升级后同一次读取就能计价，且旧日期的表原样保留
            upgraded = module['Books'](root, self.now, '', {}, '')
            self.assertEqual(upgraded.quote(module['Row'](*flash)), (Decimal('1.506'), False))
            new = json.loads((root / 'prices.json').read_text())
            self.assertEqual(new['catalog'][module['LOCAL_PRICES_DATE']], old['catalog'][module['LOCAL_PRICES_DATE']])
            table = new['catalog'][module['DEEPSEEK_PRICES_DATE']]
            self.assertEqual(set(table), {'deepseek-flash', 'deepseek-flash:peak', 'deepseek-v4-pro', 'deepseek-v4-pro:peak'})
            self.assertEqual(table['deepseek-flash'], ['0.15', '0.60', '0.003', '0.15', '0.15'])
            self.assertEqual(table['deepseek-flash:peak'], ['0.30', '1.20', '0.006', '0.30', '0.30'])
            self.assertEqual(table['deepseek-v4-pro:peak'], ['1.32', '3.96', '0.044', '1.32', '1.32'])
            # 1.6.0 对 catalog 的全部要求：每张表的每一项都是五个定点数字符串，且新日期可解析
            for day, tbl in new['catalog'].items():
                module['parse_date'](day + 'T00:00:00+08:00')
                for values in tbl.values():
                    module['rate_values'](values)
            # 旧版读写同一个文件（不认识的日期表原样带过）后，新版依旧能给 DeepSeek 计价
            older.Books(root, self.now + 5, '', {}, '')
            again = module['Books'](root, self.now + 10, '', {}, '')
            self.assertEqual(again.quote(module['Row'](*flash)), (Decimal('1.506'), False))
        module['manage'](root, Path(self.d), 'clear-prices')
        with module['exclusive'](root):
            fresh = module['Books'](root, self.now + 20, '', {}, '')
            self.assertEqual(fresh.quote(module['Row'](*flash)), (Decimal('1.506'), False))

    def test_deepseek_session_is_priced_end_to_end_by_the_message_time(self):
        friday = self.utc(18, '02:00:00')                         # 高峰
        events = [fixtures.line('p', 1000000, 1000000, 'end_turn', iso_utc(friday), None),
                  fixtures.line('q', 1000000, 1000000, 'end_turn', iso_utc(friday + 3 * 3600), None)]
        events = [e.replace('claude-opus-5-5', 'deepseek-v4.1-flash-1214') for e in events]
        self.write('cfg/projects/a/main.jsonl', events[:1])
        with mock.patch.object(time, 'time', return_value=friday + 600):
            result = self.run_in_process('zone=UTC')
        self.assertEqual((result['rcost'], result['rtoday'], result['runpriced']), ('1.5000', '1.5000', '0'))
        self.assertNotIn('rpartial', result)
        with open(self.tp, 'a') as f:                             # 05:00 平时
            f.write(events[1] + '\n')
        with mock.patch.object(time, 'time', return_value=friday + 4 * 3600):
            result = self.run_in_process('zone=UTC')
        self.assertEqual((result['rcost'], result['rtoday']), ('2.2500', '2.2500'))
        self.assertNotIn('rpartial', result)

    # ── 今日按模型类别分开算 ────────────────────────────────────────────
    CUSTOM = 'dated=2020-01-01T00:00:00Z,custom-x,2,0,0,0,0'

    def session(self, path, sid, *extra):
        result = self.run_tok(path, sid, 'local=local', 'budget=15', *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split('=', 1) for line in result.stdout.splitlines())

    def category(self, st):
        """当前会话的类别：今日合计按主日志用量认出来的那个。"""
        root = Path(tempfile.mkdtemp(dir=self.d))
        with runpy.run_path(HISTORY)['books'](root, root / 'cache', self.now, 'UTC') as book:
            return book.today([], st.messages(main=True), False, '').category

    def test_model_category_and_session_category(self):
        def alone(model):
            st = self.t.new_state()
            st.add(self.t.Usage('m', True, 1, 0, 0, 0, 0, model, 10), True)
            return self.category(st)

        for model in ('claude-opus-5-5', 'CLAUDE-sonnet-5', 'anthropic/claude-x', 'my-claude-proxy'):
            self.assertEqual(alone(model), 'claude', model)
        for model in ('deepseek-v4.1-flash', 'gpt-5', 'custom-x'):
            self.assertEqual(alone(model), 'other', model)
        for model in ('', '  ', '<synthetic>', '<SYNTHETIC>'):
            self.assertIsNone(alone(model), repr(model))
        def state(*entries):
            st = self.t.new_state()
            for mid, model, stamp, main in entries:
                st.add(self.t.Usage(mid, True, 1, 0, 0, 0, 0, model, stamp), main)
            return st

        st = state(('a', 'claude-opus-5-5', 10, True), ('b', 'deepseek-flash', 30, True), ('c', '<synthetic>', 40, True),
                   ('d', '', 50, True), ('e', 'claude-opus-5-5', 20, True), ('f', 'claude-opus-5-5', 99, False))
        self.assertEqual(self.category(st), 'other')      # 取时间最近的真实模型名；子任务日志不算
        st = state(('c', '<synthetic>', 40, True), ('d', '', 50, True))
        self.assertIsNone(self.category(st))
        st = state(('x', 'claude-a', None, True), ('y', 'gpt-5', None, True))
        self.assertEqual(self.category(st), 'other')      # 时间都未知时，后写入的为准

    def test_category_tie_goes_to_the_message_that_got_usage_last(self):
        """同一时刻按「变成有用量」的先后：先到的零用量块不占位置，用量清零后再回来也排到最后。"""
        st = self.t.new_state()

        def add(mid, model, stop, inp, out):
            st.add(self.t.Usage(mid, stop, inp, out, 0, 0, 0, model, 10), True)
            return self.category(st)

        self.assertIsNone(add('x', 'claude-a', False, 0, 0), '没有用量的消息不决定类别')
        self.assertEqual(add('y', 'gpt-5', True, 1, 0), 'other')
        self.assertEqual(add('x', 'claude-a', False, 5, 1), 'claude')
        self.assertEqual(add('x', 'claude-a', True, 0, 0), 'other')
        add('z', 'gpt-5', True, 1, 0)
        self.assertEqual(add('x', 'claude-a', True, 5, 1), 'claude')

    def test_time_before_1970_counts_as_unknown(self):
        self.write('cfg/projects/a/main.jsonl', [self.row('m', stamp=-100)])
        result = self.local()
        self.assertEqual((result['runcertain'], result['rpartial']), ('1', 'day'))

    def copy_of(self, mid, count=1000000, model='claude-opus-5-5', stamp=None, stop='end_turn', drop=(), **usage):
        event = json.loads(self.row(mid, model, stamp, count))
        event['message']['stop_reason'] = stop
        event['message']['usage'].update(usage)
        for key in drop:
            del event['message']['usage'][key]
        return json.dumps(event)

    def test_deleted_copy_with_the_better_record_keeps_its_charge(self):
        """副本优先级依次看完成块、输出量、用量完整、有模型名：删掉更好的那份日志后，留存的仍是它，
        不换成剩下那份读数更大的。"""
        nameless = json.loads(self.copy_of('model', 2000000))
        del nameless['message']['model']
        cases = [('done', self.copy_of('done'), self.copy_of('done', 2000000, stop=None), '4.0000'),
                 ('output', self.copy_of('output', output_tokens=100), self.copy_of('output', 2000000, output_tokens=50),
                  '4.0020'),
                 ('complete', self.copy_of('complete'), self.copy_of('complete', 2000000, drop=('cache_read_input_tokens',)),
                  '4.0000'),
                 ('model', self.copy_of('model'), json.dumps(nameless), '4.0000')]
        total = Decimal(4)
        for name, better, weaker, charge in cases:
            with self.subTest(name):
                best = self.write(f'cfg/projects/b/{name}.jsonl', [better])
                self.write(f'cfg/projects/c/{name}.jsonl', [weaker])
                total += Decimal(charge)
                self.assertEqual(Decimal(self.local()['rtoday']), total)
                os.remove(best)
                self.assertEqual(Decimal(self.local()['rtoday']), total)

    def test_copies_that_differ_only_in_model_or_cache_detail_are_uncertain(self):
        write = dict(cache_creation_input_tokens=1000000)
        cases = [('model', self.copy_of('model'), self.copy_of('model', model='claude-sonnet-5-5')),
                 ('hour', self.copy_of('hour', cache_creation={'ephemeral_1h_input_tokens': 0}, **write),
                  self.copy_of('hour', cache_creation={'ephemeral_1h_input_tokens': 1000000}, **write))]
        for name, one, other in cases:
            with self.subTest(name):
                first = self.write('cfg/projects/b/copy.jsonl', [one])
                self.assertNotIn('rpartial', self.local('data=' + os.path.join(self.d, name)))
                second = self.write('cfg/projects/c/copy.jsonl', [other])
                self.assertEqual(self.local('data=' + os.path.join(self.d, name))['rpartial'], 'day')
                os.remove(first)
                os.remove(second)

    def test_retained_time_is_the_earliest_among_copies(self):
        """分叉副本时刻不同：按最早的那个算价，即使优先级低的副本时刻更晚。"""
        if self.now - self.start < 120:
            self.skipTest('太靠近日界')
        self.write('cfg/projects/b/one.jsonl', [self.copy_of('s', model='custom', stamp=self.start + 100, stop=None)])
        self.write('cfg/projects/c/two.jsonl', [self.copy_of('s', model='custom', stamp=self.start + 10)])
        self.write('cfg/projects/a/main.jsonl', [])
        dates = f'dated=2020-01-01T00:00:00Z,custom,2,0,0,0,0;{iso_utc(self.start + 60)},custom,3,0,0,0,0'
        self.assertEqual(self.local(dates)['rtoday'], '2.0000')

    def test_idle_refresh_does_not_rewrite_the_daily_file(self):
        self.local()
        root = Path(self.d) / 'usage'

        def files():
            return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.glob('today.*')}

        before = files()
        self.local()
        self.assertEqual(files(), before)

    def test_response_after_a_modelless_zero_block_counts_toward_the_turn(self):
        """零用量首块没有模型名、查不到价：按 0 算，不能因此把后续块这笔当成历史补记。"""
        self.local('pid=a')
        zero = json.loads(self.row('s', count=0, stamp=int(time.time())))
        del zero['message']['model']
        zero['message']['stop_reason'] = None
        with open(self.tp, 'a') as f:
            f.write(json.dumps(zero) + '\n')
        self.append_row('s')
        self.assertEqual(self.local('pid=b')['turn'], '4.0000')

    def test_nameless_message_is_recorded_only_when_it_has_usage(self):
        """没有 ID 的消息只记有用量的：全零的那种不让今日合计标不完整、不算未计价。"""
        def nameless(count):
            event = json.loads(self.row('n', 'mystery-model', count=count))
            del event['message']['id'], event['timestamp']
            return json.dumps(event)

        self.write('cfg/projects/a/main.jsonl', [self.row('m'), nameless(0)])
        result = self.local()
        self.assertEqual((result['rtoday'], result['runpriced']), ('4.0000', '0'))
        self.assertNotIn('rpartial', result)
        with open(self.tp, 'a') as f:
            f.write(nameless(5) + '\n')
        result = self.local()
        self.assertEqual((result['runpriced'], result['rpartial']), ('1', 'day'))

    def test_id_shared_with_a_subtask_counts_once_and_keeps_the_main_category(self):
        """同一 ID 在主日志与子任务日志里都出现：只算一次；子任务日志里的完成块改了读数，类别仍按它首见于主日志算。"""
        if self.now - self.start < 120:
            self.skipTest('太靠近日界')
        first = json.loads(self.row('m', stamp=self.now - 30))
        first['message']['stop_reason'] = None
        self.write('cfg/projects/a/main.jsonl', [json.dumps(first)])
        self.write('cfg/projects/a/main/subagents/child.jsonl', [self.row('m', stamp=self.now - 5)])
        self.write('cfg/projects/b/third.jsonl', [self.row('x', 'custom-x')])
        result = self.session(self.tp, 'test', self.CUSTOM)
        self.assertEqual((result['msgs'], result['rcost'], result['rtoday']), ('1', '4.0000', '4.0000'))

    def test_today_counts_only_the_sessions_own_category(self):
        if self.now - self.start < 120:
            self.skipTest('太靠近日界')
        other = self.write('cfg/projects/b/other.jsonl', [self.row('x', 'custom-x')])      # $2，第三方
        claude = self.session(self.tp, 'test', self.CUSTOM)
        self.assertEqual((claude['rcost'], claude['rtoday'], claude['rglobal']), ('4.0000', '4.0000', '4.0000'))
        self.assertNotIn('rpartial', claude)
        third = self.session(other, 'other', self.CUSTOM)
        self.assertEqual((third['rcost'], third['rtoday'], third['rglobal']), ('2.0000', '2.0000', '2.0000'))
        stored = json.loads((Path(self.d) / 'usage' / 'today.json').read_text())
        self.assertEqual(len(stored['rows']), 2)                   # 存储仍是全部消息，过滤只在汇总时做

    def test_other_category_gaps_and_conflicts_do_not_mark_this_category_uncertain(self):
        self.write('cfg/projects/b/mystery.jsonl', [self.row('u', 'mystery-model')])          # 第三方，无价
        self.write('cfg/projects/b/f1.jsonl', [self.row('c', 'custom-x')])
        self.write('cfg/projects/b/f2.jsonl', [self.row('c', 'custom-x', count=2000000)])     # 同一消息读数冲突
        claude = self.session(self.tp, 'test', self.CUSTOM, 'budget=3')
        self.assertEqual(claude['rtoday'], '4.0000')
        self.assertNotIn('rpartial', claude)
        self.assertNotIn('ralert', claude)
        self.assertEqual(claude['dout'], '用尽')                    # 预测没有被另一类的缺口停掉
        third = self.session(self.write('cfg/projects/c/third.jsonl', [self.row('t', 'custom-x')]), 'third',
                             self.CUSTOM, 'budget=3')
        self.assertIn(third['rpartial'], ('day', 'both'))
        self.assertNotIn('dout', third)

    def test_same_category_gap_still_marks_today_uncertain_and_alert_only_sees_own_category(self):
        self.write('cfg/projects/b/gap.jsonl', [self.row('g', 'claude-mystery')])           # Claude 类但无价
        self.write('cfg/projects/b/third.jsonl', [self.row('x', 'custom-x', count=5000000)])   # $10
        claude = self.session(self.tp, 'test', self.CUSTOM, 'budget=3')
        self.assertEqual((claude['rtoday'], claude['rpartial'], claude['ralert']), ('4.0000', 'day', 'reached'))
        self.assertNotIn('rlimit', claude)
        third = self.session(self.write('cfg/projects/c/s.jsonl', [self.row('s', 'custom-x')]), 's',
                             self.CUSTOM, 'budget=11')
        self.assertEqual(third['rtoday'], '12.0000')              # 另两条第三方 $10 + $2；Claude 的 $4 不计
        self.assertEqual(third['rlimit'], '11.0000')
        self.assertNotIn('rpartial', third)
        self.assertNotIn('ralert', third)

    def test_daily_budget_prediction_sees_only_the_own_category(self):
        self.write('cfg/projects/b/third.jsonl', [self.row('x', 'custom-x', count=5000000)])   # $10
        claude = self.session(self.tp, 'test', self.CUSTOM, 'budget=3.5')
        self.assertEqual((claude['rtoday'], claude.get('dout')), ('4.0000', '用尽'))
        third = self.session(self.write('cfg/projects/c/s.jsonl', [self.row('s', 'custom-x')]), 's',
                             self.CUSTOM, 'budget=11')
        self.assertEqual((third['rtoday'], third['rlimit']), ('12.0000', '11.0000'))
        self.assertEqual(third.get('dout'), '用尽')
        third = self.session(self.write('cfg/projects/c/s.jsonl', [self.row('s', 'custom-x')]), 's',
                             self.CUSTOM, 'budget=13')
        self.assertNotEqual(third.get('dout'), '用尽')            # 合计 $16 会判用尽；只看本类 $12 不会

    def test_other_category_message_without_a_timestamp_does_not_mark_this_category_uncertain(self):
        stampless = self.row('t', 'custom-x').replace(iso_utc(self.now), 'unknown')
        other = self.write('cfg/projects/b/other.jsonl', [stampless])
        claude = self.session(self.tp, 'test', self.CUSTOM)
        self.assertEqual(claude['rtoday'], '4.0000')
        self.assertNotIn('rpartial', claude)
        self.assertEqual(self.session(other, 'other', self.CUSTOM)['rpartial'], 'day')   # 本类仍标不完整

    def test_subagent_models_do_not_decide_the_session_category(self):
        if self.now - self.start < 120:
            self.skipTest('太靠近日界')
        self.write('cfg/projects/a/main.jsonl', [self.row('m', stamp=self.now - 30)])
        self.write('cfg/projects/a/main/subagents/child.jsonl', [self.row('c', 'custom-x', stamp=self.now - 5)])
        result = self.session(self.tp, 'test', self.CUSTOM)
        self.assertEqual((result['rcost'], result['rtoday']), ('6.0000', '4.0000'))

    def test_unknown_category_keeps_the_all_models_total(self):
        nameless = json.loads(self.row('n'))
        del nameless['message']['model']
        self.write('cfg/projects/a/main.jsonl', [json.dumps(nameless)])
        self.write('cfg/projects/b/claude.jsonl', [self.row('c')])
        self.write('cfg/projects/b/third.jsonl', [self.row('x', 'custom-x')])
        result = self.session(self.tp, 'test', self.CUSTOM)
        self.assertEqual(result['rtoday'], '6.0000')              # 没有模型名：不分类，沿用全部合计
        self.assertIn(result['rpartial'], ('day', 'both'))        # 无名用量不能定价，仍沿用不完整口径

    def test_latest_real_model_decides_the_category_and_resets_the_day_tracker(self):
        if self.now - self.start < 120:
            self.skipTest('太靠近日界')
        self.write('cfg/projects/a/main.jsonl', [self.row('m', stamp=self.now - 30)])
        self.write('cfg/projects/b/other.jsonl', [self.row('x', 'custom-x', count=3000000)])    # 第三方 $6
        first = self.session(self.tp, 'test', self.CUSTOM)
        trk = self.state('test')['trk']['day']
        self.assertEqual((first['rcost'], first['rtoday']), ('4.0000', '4.0000'))
        with open(self.tp, 'a') as f:
            f.write(self.row('y', 'custom-x', stamp=self.now - 20) + '\n')
        flipped = self.session(self.tp, 'test', self.CUSTOM)
        after = self.state('test')['trk']['day']
        self.assertEqual((flipped['rcost'], flipped['rtoday']), ('6.0000', '8.0000'))   # 会话仍是整个会话
        self.assertNotEqual(after['ep'], trk['ep'])
        self.assertEqual((after['lv'], after['ew']), (8.0, 0.0))  # 重新起算，$4 → $8 的差额不是增速
        with open(self.tp, 'a') as f:
            f.write(self.row('z', stamp=self.now - 10, count=2000000) + '\n')
        back = self.session(self.tp, 'test', self.CUSTOM)
        self.assertEqual((back['rcost'], back['rtoday']), ('14.0000', '12.0000'))
        self.assertNotEqual(self.state('test')['trk']['day']['ep'], after['ep'])

    def history(self, root, now, zone, overrides, dated):
        module = runpy.run_path(HISTORY)
        return module, module['Books'](root, now, zone, overrides, dated)

    def test_removed_undated_price_falls_back_to_configured_dated_price(self):
        root = Path(self.d) / 'rates-dated'
        model = 'claude-opus-5-5'
        dated = f'{iso_utc(self.now - 1000)},{model},2,2,2,2,2'
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        with module['exclusive'](root):
            self.history(root, self.now, 'UTC', {model: (2,)*5}, '')
            _, later = self.history(root, self.now + 60, '', {}, dated)
            # 删掉 undated 行后写入的 None 事件晚于 dated 事件，仍应按配置里的 dated 价
            self.assertEqual(later.rates(model, model, self.now - 1, False), ((2,)*5, False))
            self.assertEqual(later.rates(model, model, self.now + 120, False), ((2,)*5, False))
            self.assertEqual(later.quote(module['Row'](model, 1000000, 0, 0, 0, 0, self.now + 120, 0))[0], Decimal(2))
            # 已经落盘的坏 None 事件同样自愈；dated 也删掉后回到内置价
            _, healed = self.history(root, self.now + 90, '', {}, dated)
            self.assertEqual(healed.rates(model, model, self.now + 120, False)[0], (2,)*5)
            # 同一生效秒写了两条：以最后一条为准，与没有 None 事件时一致
            twice = f'{iso_utc(self.now - 1000)},{model},9,9,9,9,9;{dated}'
            _, last = self.history(root, self.now + 95, '', {}, twice)
            self.assertEqual(last.rates(model, model, self.now + 120, False)[0], (2,)*5)
            _, plain = self.history(root, self.now + 100, '', {}, '')
            self.assertEqual(plain.rates(model, model, self.now + 120, False),
                             (module['LOCAL_PRICES'][model], False))

    def test_removed_undated_price_keeps_configured_dated_price_end_to_end(self):
        if self.start + 86400 - self.now < 300:
            self.skipTest('太靠近日界')
        stamp = self.now + 30
        self.write('cfg/projects/a/main.jsonl', [self.row('a', 'my-model', stamp)])
        self.assertEqual(self.local('prices=my-model,3,0,0,0,0')['rcost'], '3.0000')
        with open(self.tp, 'a') as f:
            f.write(self.row('b', 'my-model', stamp) + '\n')
        result = self.local('dated=2020-01-01T00:00:00Z,my-model,3,0,0,0,0')
        self.assertEqual((result['rcost'], result['runpriced']), ('6.0000', '0'))
        self.assertNotIn('rpartial', result)

    def test_removing_last_override_preserves_previously_effective_dated_interval(self):
        now = 1800000000
        model = 'claude-opus-5-5'
        dated = f'{iso_utc(now-1000)},{model},2,2,2,2,2'
        root = Path(self.d) / 'rates-interval'
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        with module['exclusive'](root):
            self.history(root, now, 'UTC', {model: (3,)*5}, dated)
            _, before = self.history(root, now + 60, '', {}, dated)
            self.assertEqual(before.rates(model, model, now + 90, False)[0], (2,)*5)
            _, after = self.history(root, now + 120, '', {}, '')
            self.assertEqual(after.rates(model, model, now + 30, False)[0], (3,)*5)
            self.assertEqual(after.rates(model, model, now + 90, False)[0], (2,)*5)
            self.assertEqual(after.rates(model, model, now + 180, False)[0], module['LOCAL_PRICES'][model])

    def test_removing_only_dated_overrides_closes_live_and_cancels_future_prices(self):
        now = 1800000000
        model = 'claude-opus-5-5'
        dated = f'{iso_utc(now-1000)},{model},2,2,2,2,2;{iso_utc(now+120)},{model},3,3,3,3,3'
        root = Path(self.d) / 'rates-remove-only'
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        with module['exclusive'](root):
            self.history(root, now, 'UTC', {}, dated)
            _, after = self.history(root, now + 60, '', {}, '')
            self.assertEqual(after.rates(model, model, now - 30, False)[0], (2,)*5)
            for stamp in (now + 90, now + 180):
                self.assertEqual(after.rates(model, model, stamp, False)[0], module['LOCAL_PRICES'][model])

    def streaming_pair(self, first_stamp, last_stamp):
        first = json.loads(fixtures.line('s', 0, 1, None, iso_utc(first_stamp)))
        last = json.loads(fixtures.line('s', 0, 400000, 'end_turn', iso_utc(last_stamp)))
        return json.dumps(first), json.dumps(last)

    def shift_turn_time(self, seconds):
        st = self.state('test')
        st['turn']['t'] -= seconds
        self.put_state('test', st)

    def test_streaming_completion_after_a_refresh_still_counts_toward_the_turn(self):
        first, last = self.streaming_pair(self.now - 400, self.now - 100)
        self.write('cfg/projects/a/main.jsonl', [first])
        self.local('pid=a')
        self.shift_turn_time(200)
        with open(self.tp, 'a') as f:
            f.write(last + '\n')
        result = self.local('pid=b')
        self.assertEqual(result['rcost'], '8.0000')
        self.assertAlmostEqual(float(result['turn']), 8, places=3)   # 起点是第一块（1 个输出 token）记账后的金额

    def test_v1_price_history_preserves_effective_prices_during_upgrade(self):
        now = 1800000000
        model = 'claude-opus-5-5'
        root = Path(self.d) / 'rates-legacy'
        root.mkdir(mode=0o700)
        legacy = dict(version=1, zone='UTC', active={}, events={
            model: {str(now-200): [['2']*5, 'explicit'], str(now-100): [None, 'observed']}
        })
        (root / 'prices.json').write_text(json.dumps(legacy), encoding='utf-8')
        dated = f'{iso_utc(now-200)},{model},2,2,2,2,2'
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        with module['exclusive'](root):
            self.history(root, now, '', {}, dated)
            _, after = self.history(root, now + 60, '', {}, '')
            self.assertEqual(after.rates(model, model, now - 10, False)[0], (2,)*5)
            self.assertEqual(after.rates(model, model, now + 90, False)[0], module['LOCAL_PRICES'][model])

    def test_streaming_cost_counts_only_fresh_delta_when_old_child_is_backfilled(self):
        previous, now = self.now - 200, self.now
        self.write('cfg/projects/a/main.jsonl',
                   [fixtures.line('s', 1000000, 0, None, iso_utc(previous - 100))])
        with mock.patch.object(time, 'time', return_value=previous):
            self.run_in_process('pid=a')
        with open(self.tp, 'a') as f:
            f.write(fixtures.line('s', 1000000, 5000, 'end_turn', iso_utc(now - 30)) + '\n')
        self.write('cfg/projects/a/main/subagents/late.jsonl',
                   [fixtures.line('backfill', 1000000, 0, 'end_turn', iso_utc(previous - 1000))])
        with mock.patch.object(time, 'time', return_value=now):
            result = self.run_in_process('pid=b')
        self.assertEqual(result.get('rcost'), '8.1000')
        self.assertEqual(result.get('turn'), '0.1000')  # 只有新发生的 $0.10；两笔 $4 在采样区间之前，补记的那笔不算本轮

    def test_completion_cheaper_than_its_first_block_lowers_the_turn(self):
        """完成块的用量比首块少：首块已经计进本轮的金额跟着改低。"""
        first, last = self.streaming_pair(int(time.time()), int(time.time()))
        self.local()
        with open(self.tp, 'a') as f:
            f.write(last.replace('"end_turn"', 'null') + '\n')                  # 未完成，却报了 400000 输出
        self.assertEqual(self.local('pid=a')['turn'], '8.0000')
        with open(self.tp, 'a') as f:
            f.write(first.replace('null', '"end_turn"') + '\n')
        out = self.local('pid=a')
        self.assertEqual((out['turn'], out['rcost']), ('0.00002', '4.00002'))

    def test_late_backfill_of_an_old_message_is_still_not_spend(self):
        first, last = self.streaming_pair(self.now - 4000, self.now - 3900)
        self.write('cfg/projects/a/main.jsonl', [first])
        self.local('pid=a')
        self.shift_turn_time(200)
        with open(self.tp, 'a') as f:
            f.write(last + '\n')
        self.assertEqual(Decimal(self.local('pid=b')['turn']), 0)

    def test_turn_follows_the_prompt_and_rounds_up_new_responses(self):
        """本地计价：新提问的起点是上次见到的金额；同一提问内后续响应累加。"""
        self.assertNotIn('turn', self.local('pid=a'))               # 中途接手（$4 已在账上）：本轮不显示
        self.append_row('m2')
        self.assertEqual(self.local('pid=b')['turn'], '4.0000')
        self.append_row('m3')
        self.assertEqual(self.local('pid=b')['turn'], '8.0000')
        self.assertEqual(self.local('pid=c')['turn'], '0.0000')

    def test_two_terminals_writing_one_log(self):
        """同一会话开在两个终端里、写同一份日志：会话金额是合起来的，各自的本轮花费是它自己那一问起会话金额涨了多少。"""
        one, two = 'start=1798541289', 'start=1798541306'
        self.local(one)
        for mid, frames in (('m2', ((one, 'pid=a', '4.0000'), (two, 'pid=', '4.0000'))),
                            ('m3', ((two, 'pid=b', '4.0000'), (one, 'pid=a', '8.0000'))),
                            ('m4', ((one, 'pid=a', '12.0000'), (two, 'pid=b', '8.0000')))):
            self.append_row(mid)
            for start, pid, want in frames:
                with self.subTest(mid, pid=pid):
                    self.assertEqual(self.local(start, pid)['turn'], want)

    def test_an_idle_terminal_is_not_charged_for_the_other_one(self):
        """闲着的进程不出帧（没设 refreshInterval）、另一个接着花钱：会话金额是合起来的，闲着的那个的下一问从会话最近的
        金额算起，不是从它自己上次出帧时见到的。回到同一问则照旧接着算，这期间的历史补记不算进去。"""
        one, two = 'start=1798541289', 'start=1798541306'
        self.local(one)
        self.append_row('m2')
        self.assertEqual(self.local(one, 'pid=a')['turn'], '4.0000')
        self.append_row('m3')
        self.append_row('old', stamp=int(time.time()) - 3600)
        self.assertEqual(self.local(two, 'pid=b')['turn'], '4.0000')
        self.assertEqual(self.local(one, 'pid=a')['turn'], '8.0000', '同一问：另一个进程花的也是这一问期间花的，补记的不是')
        for mid in ('m4', 'm5'):
            self.append_row(mid)
            self.local(two, 'pid=b')
        self.append_row('m6')
        self.assertEqual(self.local(one, 'pid=c')['turn'], '4.0000', '下一问：m4、m5 是另一个进程花的')

    def test_a_parked_turn_from_another_source_is_not_published(self):
        """中转站换回订阅：停着的进程那份还是中转站的金额，不替它写进缓存，它自己刷新时才按新来源重新起算。"""
        one, two = 'start=1798541289', 'start=1798541306'
        self.local(one)
        self.append_row('m2')
        self.assertEqual(self.local(one, 'pid=a')['turn'], '4.0000')
        self.assertIn('turnid=a\n', self.run_tok(self.tp, 'test', 'local=local', two, 'pid=b').stdout)
        out = self.run_tok(self.tp, 'test', two, 'cost=1', 'pid=b').stdout
        self.assertNotIn('turnid=a\n', out)
        self.assertNotIn('rcost=', out)

    def test_a_terminal_idle_for_hours_still_shows_its_next_turn(self):
        """停了几个小时的进程回来提问：订阅与中转站的本轮花费都照常，不因为停得久就从头记起。停着的多半已经退出，
        超过 15 分钟没刷新的不再替它写进缓存。"""
        one, two = 'start=1798541289', 'start=1798541306'
        for source, spent in (('local=local', '4.0000'), ('x=x', '3.0000')):
            with self.subTest(source):
                clock = self.now

                def turns(*args):
                    argv = [fixtures.PATH, self.tp, source, source, *args]
                    with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, 'argv', argv), \
                            mock.patch.object(time, 'time', lambda: clock), mock.patch.object(self.t, 'emit') as emit:
                        self.t.main()
                    return re.findall(r'^turnid=(.*)\nturn=(.*)$', '\n'.join(emit.call_args.args[0]), re.M)

                turns(one, 'cost=1')
                turns(one, 'cost=2', 'pid=a')
                for wait, seen in ((800, 'ab'), (3600, 'b'), (3600, 'b')):
                    clock += wait
                    self.append_row(f'{source}{clock}', stamp=clock)
                    self.assertEqual(''.join(asked for asked, _ in turns(two, f'cost={clock - self.now}', 'pid=b')), seen)
                clock += 60
                self.append_row(source, stamp=clock)
                self.assertEqual(dict(turns(one, 'cost=5', 'pid=c'))['c'], spent)

    def test_a_line_written_just_after_the_last_read_still_counts(self):
        """日志行的时间戳早于落盘：响应夹在上次读日志与上次采样之间时，下一轮要算进本轮，不能当成历史补记。"""
        self.local('pid=a')
        self.append_row('m2', stamp=int(time.time()) - 2)              # 时间戳早于上次采样，上次却没读到
        self.assertEqual(self.local('pid=b')['turn'], '4.0000')

    def test_changes_survive_a_scan_spread_over_several_refreshes(self):
        """一轮扫不完时中途落盘：已扫到的变动（主日志与子任务日志的）要留到追平那一轮结算，丢了会被当成历史补记。"""
        self.local('pid=a')
        for mid in ('m2', 'm3'):
            self.append_row(mid)
        self.write('cfg/projects/a/main/subagents/agent-x.jsonl', [self.row('m4', stamp=int(time.time()))])
        argv = [fixtures.PATH, self.tp, 'test', 'local=local', 'budget=15', 'pid=b']
        runs = 0
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(self.t, 'MAX_CHUNK', 500), mock.patch.object(self.t, 'TIME_BUDGET', 1e-9), \
                mock.patch.object(self.t, 'emit') as emit:
            while not emit.called and runs < 20:
                self.t.main()
                runs += 1
        self.assertGreater(runs, 2, '夹具前提：分好几轮才追平')
        result = dict(item.split('=', 1) for item in emit.call_args.args[0])
        self.assertEqual(result['turn'], '12.0000')

    def append_row(self, mid, unstamped=False, **kw):
        """追加一条「刚刚」的消息：时间戳取当前时刻（self.now 是 setUp 的时刻，跨秒后会落在上次采样之前，
        被当成补记而不是本轮的新花费）；unstamped = 时间戳写成 unknown（不确定的消息）。"""
        kw.setdefault('stamp', int(time.time()))
        text = self.row(mid, **kw)
        if unstamped:
            text = text.replace(iso_utc(kw['stamp']), 'unknown')
        with open(self.tp, 'a') as f:
            f.write(text + '\n')

    def test_turn_ignores_old_unpriced_messages_but_hides_new_ones(self):
        """会话里以前就有的未定价消息不影响本轮花费（此前 $/h 在这种情况下整个隐藏）；本轮新增的才隐藏。"""
        self.append_row('u', model='claude-unknown')                   # 未定价（Claude 类但没有价）
        self.local('pid=a')
        self.append_row('m2')
        result = self.local('pid=b')
        self.assertEqual((result['turn'], result['runpriced']), ('4.0000', '1'))
        self.append_row('u2', model='claude-unknown')
        result = self.local('pid=b')
        self.assertEqual(result['runpriced'], '2')
        self.assertNotIn('turn', result, '本轮新增了未定价消息：差额偏低，隐藏')
        self.append_row('m3')
        self.assertNotIn('turn', self.local('pid=b'))
        self.append_row('m4')
        self.assertEqual(self.local('pid=c')['turn'], '4.0000', '下一次提问：以前的未定价消息不再影响；起点是上次见到的金额')
        self.append_row('m5')
        self.assertEqual(self.local('pid=c')['turn'], '8.0000')

    def test_turn_hides_when_an_uncertain_message_is_new_in_the_turn(self):
        """不确定（runcertain）的消息若是本轮新增也隐藏；以前就有的不影响。"""
        self.append_row('t', unstamped=True)
        result = self.local('pid=a')
        self.assertEqual(result['runcertain'], '1')
        self.append_row('m2')
        self.assertEqual(self.local('pid=b')['turn'], '4.0000')
        self.append_row('t2', unstamped=True)
        result = self.local('pid=b')
        self.assertEqual(result['runcertain'], '1')
        self.assertNotIn('turn', result)
        self.assertIn('turn', self.local('pid=c'))

    def test_turn_drops_the_record_when_the_price_config_changes(self):
        """计价来源变了（换价格配置，本地计价键变）：丢掉记录，等下一次提问。"""
        self.local('pid=a')
        self.append_row('m2')
        self.assertNotIn('turn', self.local('pid=b', 'local=local1'), '来源变了：本轮不显示')
        self.assertEqual(self.state('test')['turn']['ep'], 'local1')
        self.append_row('m3')
        self.assertEqual(self.local('pid=c', 'local=local1')['turn'], '4.0000', '下一次提问：起点是新来源下上次见到的金额')

    def test_zone_switch_with_unfinished_first_scan_keeps_transition_flag(self):
        self.write('cfg/projects/b/other.jsonl', [self.row('b')])
        self.assertNotIn('rpartial', self.local('zone=Asia/Taipei'))
        self.write('cfg/projects/b/extra.jsonl', [self.row('c')])
        with mock.patch.object(self.t, 'TIME_BUDGET', 0):
            first = self.run_in_process('zone=America/New_York')
        self.assertNotIn('rtoday', first)
        for _ in range(2):
            result = self.local('zone=America/New_York')
            self.assertEqual(result['rpartial'], 'day')
            self.assertNotIn('rlimit', result)
            self.assertNotIn('dout', result)
        # 次日（时区没变）恢复正常
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        root = Path(self.d) / 'usage'
        with module['exclusive'](root):
            _, tomorrow = self.history(root, self.now + 2 * 86400, '', {}, '')
            self.assertFalse(tomorrow.changed_zone)

    def test_zone_switch_with_same_day_bounds_keeps_flag_until_scan_settles(self):
        root = Path(self.d) / 'rates-same-day'
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        with module['exclusive'](root):
            first = self.history(root, self.now, 'UTC', {}, '')[1]
            first.retain({}, set(), {}, True)
            for _ in range(2):                  # 没有 retain（扫描未追平）的轮次不会丢标记
                self.assertTrue(self.history(root, self.now, 'Etc/UTC', {}, '')[1].changed_zone)

    def delete_complete_copy(self, complete, partial):
        full = fixtures.line('x', 0, 1000000, 'end_turn', iso_utc(self.now))
        stub = fixtures.line('x', 0, 10, None, iso_utc(self.now))
        a = self.write(complete, [full])
        self.write(partial, [stub])
        before = self.local()['rtoday']
        os.remove(a)
        self.assertEqual(self.local()['rtoday'], before)
        self.write(complete, [full])
        self.assertEqual(self.local()['rtoday'], before)
        self.assertEqual(before, '24.0000')

    def test_deleting_the_complete_fork_keeps_its_amount(self):
        self.delete_complete_copy('cfg/projects/b/full.jsonl', 'cfg/projects/c/stub.jsonl')

    def test_deleting_the_complete_fork_keeps_its_amount_with_paths_swapped(self):
        self.delete_complete_copy('cfg/projects/c/full.jsonl', 'cfg/projects/b/stub.jsonl')

    def test_deleting_complete_child_preserves_daily_but_not_session_total(self):
        self.write('cfg/projects/a/main.jsonl', [fixtures.line('m', 0, 1, None, iso_utc(self.now))])
        child = self.write('cfg/projects/a/main/subagents/child.jsonl',
                           [fixtures.line('m', 0, 1000000, 'end_turn', iso_utc(self.now))])
        self.assertEqual(self.local().get('rtoday'), '20.0000')
        os.remove(child)
        result = self.local()
        self.assertEqual(result.get('rcost'), '0.00002')
        self.assertEqual(result.get('rtoday'), '20.0000')

    def test_removing_copy_with_only_cache_hour_detail_does_not_lower_today(self):
        event = json.loads(self.row('m', count=0))
        usage = event['message']['usage']
        usage['cache_creation_input_tokens'] = 1000000
        self.write('cfg/projects/a/main.jsonl', [json.dumps(event)])
        usage['cache_creation'] = {'ephemeral_1h_input_tokens': 1000000}
        full = self.write('cfg/projects/b/other.jsonl', [json.dumps(event)])
        self.assertEqual(self.local().get('rtoday'), '8.0000')
        os.remove(full)
        result = self.local('budget=7')
        self.assertEqual(result.get('rtoday'), '8.0000')
        self.assertEqual(result.get('dout'), '用尽')

    def test_shrinking_a_live_copy_still_takes_the_new_reading(self):
        path = self.write('cfg/projects/b/other.jsonl', [self.row('b', count=3000000)])
        self.assertEqual(self.local()['rtoday'], '16.0000')
        self.write('cfg/projects/b/other.jsonl', [self.row('b', count=1000000)])
        self.assertEqual(self.local()['rtoday'], '8.0000')

    def test_a_log_replaced_by_a_link_to_another_drops_its_old_usage(self):
        """两个路径是同一个文件时只读一次，但两个来源都算还在：被换掉的内容不当成删掉的日志留存。"""
        other = self.write('cfg/projects/b/other.jsonl', [self.row('c')])
        replaced = self.write('cfg/projects/c/replaced.jsonl', [self.row('b')])
        self.assertEqual(self.local()['rtoday'], '12.0000')
        os.remove(replaced)
        os.link(other, replaced)
        self.assertEqual(self.local()['rtoday'], '8.0000')

    def test_the_only_current_log_is_not_scanned_again_for_today(self):
        clock = [0]
        scan = self.t.scan_chunk

        def spend_budget(*args):
            clock[0] += self.t.TIME_BUDGET
            return scan(*args)

        with mock.patch.object(self.t.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(self.t, 'scan_chunk', side_effect=spend_budget):
            self.assertEqual(self.run_in_process().get('rtoday'), '4.0000')

    def test_a_later_block_that_only_adds_cache_hour_detail_counts_toward_the_turn(self):
        event = json.loads(self.row('s', count=0))
        usage = event['message']['usage']
        usage['cache_creation_input_tokens'] = 1000000
        event['message']['stop_reason'] = None
        self.write('cfg/projects/a/main.jsonl', [json.dumps(event)])
        self.assertEqual(self.local('pid=a')['rcost'], '5.0000')
        self.shift_turn_time(200)
        usage['cache_creation'] = {'ephemeral_1h_input_tokens': 1000000}
        event['message']['stop_reason'] = 'end_turn'
        with open(self.tp, 'a') as f:
            f.write(json.dumps(event) + '\n')
        result = self.local('pid=b')
        self.assertEqual((result['rcost'], result.get('turn')), ('8.0000', '3.0000'))

    def test_all_projects_active_subagents_forks_and_midnight(self):
        self.write('cfg/projects/a/main/subagents/sub.jsonl', [self.row('a')])
        self.write('cfg/projects/b/other.jsonl', [
            self.row('m'), self.row('b', stamp=self.start), self.row('yesterday', stamp=self.start - 1)])
        self.write('cfg/projects/b/other/subagents/workflows/w/work.jsonl', [self.row('w')])
        self.write('cfg/projects/b/other/subagents/sub.jsonl', [self.row('s')])
        link = self.write('not-in-projects.jsonl', [self.row('x')])
        os.symlink(link, os.path.join(self.d, 'cfg/projects/b/link.jsonl'))
        self.write('cfg/projects/b/random/junk.jsonl', [self.row('trash')])
        result = self.local()
        self.assertEqual(result['rcost'], '8.0000')
        self.assertEqual(result['rtoday'], '20.0000')
        self.assertEqual(result['dout'], '用尽')
        self.assertEqual(self.local()['rtoday'], '20.0000')

    def test_symlinked_projects_root_does_not_import_other_profile_usage(self):
        alt = Path(self.d, 'alt')
        self.tp = self.write('alt/explicit.jsonl', [self.row('local')])
        self.env['CLAUDE_CONFIG_DIR'] = str(alt)
        self.write('other/projects/p/main.jsonl', [self.row('foreign', count=7000000)])
        (alt / 'projects').symlink_to(Path(self.d, 'other', 'projects'), target_is_directory=True)
        result = self.local()
        self.assertEqual(result['rcost'], '4.0000')
        self.assertEqual(result['rtoday'], '4.0000')
        self.assertNotEqual(result.get('dout'), '用尽')
        self.assertEqual(result['rpartial'], 'day', '没枚举其它会话时今日金额要标不完整')

    def test_linked_project_with_other_usage_today_marks_today_incomplete(self):
        """链接进来的项目目录不跟进去读，也不能当它不存在：里面今天还有别的日志，今日合计就标不完整。"""
        projects = Path(self.d, 'cfg/projects')
        other = self.write('elsewhere/p/other.jsonl', [self.row('x')])
        (projects / 'shared').symlink_to(Path(other).parent, target_is_directory=True)
        (projects / 'moved').symlink_to(projects / 'a', target_is_directory=True)      # 指向同一层的目录：那边已经数过
        result = self.local()
        self.assertEqual((result['rtoday'], result['rpartial']), ('4.0000', 'day'))
        self.tp = str(projects / 'shared/other.jsonl')                                  # 当前会话自己的日志不算漏
        result = self.local()
        self.assertEqual((result['rcost'], result['rtoday'], result.get('rpartial')), ('4.0000', '8.0000', None))
        self.tp = str(projects / 'a/main.jsonl')
        os.utime(other, (self.start - 1,) * 2)                                          # 今天没有动过
        self.assertNotIn('rpartial', self.local())

    def test_other_session_incremental_append_replacement_and_delete(self):
        other = self.write('cfg/projects/b/session.jsonl', [self.row('b')])
        self.assertEqual(self.local()['rtoday'], '8.0000')
        with open(other, 'a') as f:
            f.write(self.row('c') + '\n')
        self.assertEqual(self.local()['rtoday'], '12.0000')
        os.replace(self.write('replace', [self.row('b', count=500000)]), other)
        self.assertEqual(self.local()['rtoday'], '6.0000')
        os.remove(other)
        self.assertEqual(self.local()['rtoday'], '6.0000')
        self.assertFalse(os.path.exists(self.t.daily_checkpoint(other)))
        self.write('cfg/projects/b/session.jsonl', [self.row('b', count=500000)])
        self.assertEqual(self.local()['rtoday'], '6.0000')

    def test_first_usage_decides_day_and_historical_price(self):
        before = json.loads(self.row('shared', 'custom', self.start - 1))
        before['message']['stop_reason'] = None
        lines = [json.dumps(before), self.row('shared', 'custom', self.start + 1)]
        self.write('cfg/projects/a/main.jsonl', lines)
        dates = f'dated=2020-01-01T00:00:00Z,custom,2,0,0,0,0;{iso_utc(self.start)},custom,3,0,0,0,0'
        result = self.local(dates)
        self.assertEqual((result['rcost'], result['rtoday']), ('2.0000', '0.0000'))
        self.write('cfg/projects/b/other.jsonl', lines)
        self.write('cfg/projects/a/main.jsonl', [self.row('new', 'custom')])
        self.assertEqual(self.local(dates)['rtoday'], '3.0000')

    def test_deleted_log_repricing_retains_only_digests_and_numeric_inputs(self):
        path = self.write('cfg/projects/b/private-name.jsonl', [self.row('secret-id', 'claude-custom')])
        self.assertEqual(self.local('dated=2020-01-01T00:00:00Z,claude-custom,2,0,0,0,0')['rtoday'], '6.0000')
        os.remove(path)
        self.assertEqual(self.local('dated=2020-01-01T00:00:00Z,claude-custom,3,0,0,0,0')['rtoday'], '7.0000')
        root = Path(self.d) / 'usage'
        text = (root / 'today.json').read_text()
        for secret in ('secret-id', 'private-name', self.d):
            self.assertNotIn(secret, text)
        self.assertEqual((root / 'today.json').stat().st_mode & 0o777, 0o600)
        history = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        history['manage'](root, Path(self.d), 'clear-day')
        self.assertEqual(self.local()['rtoday'], '4.0000')
        history['expire'](root, Path(self.d), self.now + 90000)
        self.assertFalse((root / 'today.json').exists())
        self.assertTrue((root / 'prices.json').exists())

    def test_v1_daily_record_retains_deleted_usage_during_upgrade(self):
        other = self.write('cfg/projects/b/other.jsonl', [self.row('other')])
        self.assertEqual(self.local().get('rtoday'), '8.0000')
        today = Path(self.d) / 'usage' / 'today.json'
        legacy = json.loads(today.read_text(encoding='utf-8'))
        legacy.pop('quality', None)
        today.write_text(json.dumps(legacy), encoding='utf-8')
        os.remove(other)
        self.assertEqual(self.local().get('rtoday'), '8.0000')

    def test_undated_change_history_timezone_and_uncertain_cap(self):
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        root = Path(self.d) / 'rates'
        with module['exclusive'](root):
            first = module['Books'](root, self.now, 'Asia/Taipei', {'x': (2,)*5}, '')
            last = module['Books'](root, self.now+60, '', {'x': (3,)*5}, '')
            self.assertEqual(first.day, module['bounds'](self.now, 'Asia/Taipei'))
            self.assertEqual(last.rates('x', 'x', self.now-1, False), ((2,)*5, True))
            self.assertEqual(last.rates('x', 'x', self.now, False), ((2,)*5, False))
            self.assertEqual(last.rates('x', 'x', self.now+60, False), ((3,)*5, False))
        self.write('cfg/projects/b/other.jsonl', [self.row('u', 'claude-custom')])
        prices = 'dated=2099-01-01T00:00:00Z,claude-custom,5,0,0,0,0'
        self.assertEqual(self.local(prices, 'budget=7')['ralert'], 'possible')
        self.assertEqual(self.local(prices, 'budget=3')['ralert'], 'reached')

    def test_future_event_falls_back_to_earlier_builtin_catalog_price(self):
        """自定义价事件晚于消息时刻：先问内置历史价，而不是把未来事件当「最早可用价」标 ?。"""
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        root = Path(self.d) / 'rates-catalog'
        model = 'claude-opus-5-5'
        with module['exclusive'](root):
            history = module['Books'](root, self.now, 'Asia/Taipei', {model: (2,)*5}, '')
            self.assertEqual(history.rates(model, model, self.now - 1, False),
                             (module['LOCAL_PRICES'][model], False))
            self.assertEqual(history.rates(model, model, self.now, False), ((2,)*5, False))

    def test_corrupt_daily_file_is_discarded_not_reported_as_pricing_error(self):
        root = Path(self.d, 'usage')
        root.mkdir(mode=0o700, exist_ok=True)
        for junk in ('{not json', json.dumps({'version': 1}),
                     json.dumps({'version': 1, 'day': [1, 2]}),
                     json.dumps({'version': 1, 'zone': 'Asia/Taipei', 'day': 'x', 'rows': {}})):
            with self.subTest(junk=junk):
                (root / 'today.json').write_text(junk)
                result = self.local()
                self.assertNotIn('rstate', result)
                self.assertEqual(result['rtoday'], '4.0000')
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        (root / 'today.json').write_text(json.dumps({'version': 1}))
        module['manage'](root, Path(self.d), 'expire')
        self.assertFalse((root / 'today.json').exists())
        with self.assertRaises(ValueError) as error:
            module['manage'](root, Path(self.d), 'nope')
        self.assertIn('expire', str(error.exception))

    def test_malformed_price_history_reports_error_instead_of_silence(self):
        root = Path(self.d, 'usage')
        root.mkdir(mode=0o700, exist_ok=True)
        cases = [
            {'version': 1, 'zone': 'UTC', 'active': ['x'], 'events': {}},
            {'version': 1, 'zone': 'UTC', 'active': {}, 'events': []},
            {'version': 1, 'zone': 'UTC', 'active': {}, 'events': {}, 'catalog': {'2026-01-01': []}},
            {'version': 1, 'zone': 'UTC', 'active': {}, 'events': {'x': {'1': ['bad']}}},
            {'version': 1, 'zone': 'UTC', 'active': {}, 'events': {'x': {'1': ['1'] * 5}}},
            {'version': 1, 'zone': None, 'active': {}, 'events': {}},
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                (root / 'prices.json').write_text(json.dumps(bad))
                result = self.local()
                self.assertEqual(result.get('rstate'), 'error')
        (root / 'prices.json').write_text(json.dumps(
            {'version': 1, 'zone': 'Bad/Zone', 'active': {}, 'events': {}}))
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        module['manage'](root, Path(self.d), 'clear-prices')
        self.assertFalse((root / 'prices.json').exists())

    def test_nested_corrupt_daily_and_symlink_daily_are_discarded(self):
        root = Path(self.d, 'usage')
        self.assertEqual(self.local()['rtoday'], '4.0000')
        data = json.loads((root / 'today.json').read_text())
        key = next(iter(data['rows']))
        for bad in (
            {**data, 'rows': {key: []}},
            {**data, 'deleted': [['x']]},
            {**data, 'rows': {key: data['rows'][key][:2] + ['notbool']}},
            {**data, 'changed_zone': None},
            {**data, 'changed_zone': 1},
        ):
            with self.subTest(bad=bad):
                (root / 'today.json').write_text(json.dumps(bad))
                result = self.local()
                self.assertNotIn('rstate', result)
                self.assertEqual(result['rtoday'], '4.0000')
        target = Path(self.d, 'target.json')
        target.write_text(json.dumps(data))
        (root / 'today.json').unlink()
        os.symlink(target, root / 'today.json')
        result = self.local()
        self.assertNotIn('rstate', result)
        self.assertEqual(result['rtoday'], '4.0000')
        self.assertTrue(target.exists())
        self.assertFalse((root / 'today.json').is_symlink())

    def test_deeply_nested_corrupt_files_report_error_or_recover(self):
        root = Path(self.d, 'usage')
        root.mkdir(mode=0o700, exist_ok=True)
        deep = '[' * 50000 + ']' * 50000
        (root / 'prices.json').write_text(deep)
        result = self.local()
        self.assertEqual(result.get('rstate'), 'error')
        (root / 'prices.json').unlink()
        (root / 'today.json').write_text(deep)
        result = self.local()
        self.assertNotIn('rstate', result)
        self.assertEqual(result['rtoday'], '4.0000')
        self.assertFalse((root / 'today.json').read_text() == deep)

    def test_account_directory_open_to_others_is_refused(self):
        """账目目录对同组或其他人开放时拒绝使用：只报计价异常，不往里写账目。"""
        usage = Path(self.d, 'usage')
        for mode in (0o750, 0o705):
            with self.subTest(mode=oct(mode)):
                usage.mkdir(exist_ok=True)
                usage.chmod(mode)
                result = self.local()
                self.assertEqual(result.get('rstate'), 'error')
                self.assertNotIn('rcost', result)
                self.assertEqual(os.listdir(usage), [])

    def test_unreadable_project_directory_is_skipped(self):
        if os.geteuid() == 0:
            self.skipTest('root 读得了 0 权限目录')
        blocked = Path(self.d, 'cfg/projects/blocked')
        blocked.mkdir(parents=True)
        (blocked / 'other.jsonl').write_text(self.row('b') + '\n')
        os.chmod(blocked, 0)
        try:
            result = self.local()
            self.assertEqual(result['rtoday'], '4.0000')
            self.assertNotIn('rstate', result)
        finally:
            os.chmod(blocked, 0o700)

    def test_bounds_handles_midnight_dst_fold(self):
        module = runpy.run_path(str(Path(fixtures.PATH).with_name('statusline-history.py')))
        from datetime import datetime
        from zoneinfo import ZoneInfo
        zone = 'Atlantic/Azores'
        tz = ZoneInfo(zone)
        now = int(datetime(2026, 10, 25, 0, 30, tzinfo=tz, fold=1).timestamp())
        start = int(datetime(2026, 10, 25, 0, 0, tzinfo=tz).timestamp())
        end = int(datetime(2026, 10, 26, 0, 0, tzinfo=tz).timestamp())
        self.assertEqual(module['bounds'](now, zone), (start, end))

    def test_unreadable_or_vanished_logs_are_skipped(self):
        other = self.write('cfg/projects/b/locked.jsonl', [self.row('b')])
        if os.geteuid() != 0:
            os.chmod(other, 0)
            try:
                result = self.local()
                self.assertEqual(result['rtoday'], '4.0000')
                self.assertNotIn('rstate', result)
            finally:
                os.chmod(other, 0o600)
        os.remove(other)
        decoy = self.write('decoy.txt', ['x'])
        ghost = os.path.join(self.d, 'cfg/projects/b/ghost.jsonl')
        real_logs = self.t.project_logs

        def with_ghost(root, midnight, linked=False):
            yield from real_logs(root, midnight, linked)
            if not linked:
                yield ghost, os.stat(decoy)
        with mock.patch.object(self.t, 'project_logs', with_ghost):
            output = self.run_in_process()
        self.assertEqual(output['rtoday'], '4.0000')
        self.assertNotIn('rstate', output)

    def test_unusual_daily_file_is_skipped_instead_of_erroring(self):
        """枚举后被替换成 FIFO 等非常规文件的日志：ValueError 同样跳过，不拖垮整日合计。"""
        decoy = self.write('decoy.txt', ['x'])
        fifo = os.path.join(self.d, 'cfg/projects/a/fifo.jsonl')
        os.mkfifo(fifo)
        real_logs = self.t.project_logs

        def with_fifo(root, midnight, linked=False):
            yield from real_logs(root, midnight, linked)
            if not linked:
                yield fifo, os.stat(decoy)
        with mock.patch.object(self.t, 'project_logs', with_fifo):
            output = self.run_in_process()
        self.assertEqual(output['rtoday'], '4.0000')
        self.assertNotIn('rstate', output)

    def test_direct_helper_run_expires_stale_daily_without_data_argument(self):
        path = Path(self.d, 'usage', 'today.json')
        path.parent.mkdir(mode=0o700)
        path.write_text(json.dumps(dict(version=1, zone='Asia/Taipei', day=[1, 2], rows={})))
        self.run_tok(self.tp, 'plain')
        self.assertFalse(path.exists())

    def test_unfinished_cross_session_scan_hides_only_today_and_recovers(self):
        self.write('cfg/projects/other/log.jsonl', [self.row('b')])
        self.local()
        self.write('cfg/projects/other/extra.jsonl', [self.row('c')])
        with mock.patch.object(self.t, 'TIME_BUDGET', 0):
            output = self.run_in_process()
        self.assertEqual(output['rcost'], '4.0000')
        self.assertNotIn('rtoday', output)
        self.assertNotIn('rlimit', output)
        self.assertEqual(self.local()['rtoday'], '12.0000')

    def test_parallel_profiles_of_same_day_update_a_single_consistent_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor
        paths = [self.tp] + [self.write(f'cfg/projects/b/{i}.jsonl', [self.row(str(i))]) for i in range(3)]
        def read(index):
            return self.run_tok(paths[index], f'r{index}', 'local=local', 'budget=10').stdout
        with ThreadPoolExecutor(max_workers=4) as pool:
            for out in pool.map(read, range(4)):
                self.assertIn('rtoday=16.0000', out)
        data = json.loads(Path(self.d, 'usage/today.json').read_text())
        self.assertEqual(len(data['rows']), 4)

    def test_refresh_without_transcript_removes_expired_daily_usage(self):
        import subprocess
        from _util import SCRIPT
        with Sandbox() as sb:
            path = Path(sb.tmp, 'usage/today.json')
            path.parent.mkdir(mode=0o700)
            # 没有日志路径；新会话的日志还没建；日志没了（花过钱却没有日志）
            for tp, cost in (('-', 0), (os.path.join(sb.dir, 'new.jsonl'), 0), (os.path.join(sb.dir, 'gone.jsonl'), 3)):
                with self.subTest(tp=os.path.basename(tp)):
                    path.write_text(json.dumps(dict(version=1, day=[1, 2], rows={})))
                    subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, 'idle', 'sub', f'cost={cost}'], env=sb.env,
                                   timeout=20, check=True)
                    self.assertFalse(path.exists())

    def test_refresh_without_transcript_ignores_a_file_named_dash(self):
        """tp=- 是「无 transcript」哨兵；工作目录里恰好有名为 - 的文件时也要过期清理。"""
        import subprocess
        from _util import SCRIPT
        with Sandbox() as sb:
            path = Path(sb.tmp, 'usage/today.json')
            path.parent.mkdir(mode=0o700)
            path.write_text(json.dumps(dict(version=1, zone='Asia/Taipei', day=[1, 2], rows={})))
            (Path(sb.repo) / '-').write_text('not a transcript')
            subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, '-', 'idle', 'sub'], env=sb.env,
                           timeout=20, check=True)
            self.assertFalse(path.exists())

    def test_unavailable_ccswitch_cache_does_not_stay_calculating(self):
        """ccswitch 模式拿不到账本时回落 $x*；只有从未刷新过（没有缓存）才标「计算中」。"""
        env = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            data = sb.stdin('t', transcript_path=os.path.join(sb.repo, 'x.jsonl'))
            self.assertIn('计算中', strip(sb.render(data, 220, env=env)))
            sb.write_tok('t')
            out = strip(sb.render(data, 220, env=env))
            self.assertNotIn('计算中', out)
            self.assertIn('$17.54*', out)

    def test_expired_day_state_is_cleared_with_the_daily_totals(self):
        """跨日后旧缓存的 rstate/r_alert 不能留下「计价异常」「今日不全」「可能超支」。"""
        env = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox() as sb:
            for field, value in (('rend', str(sb.now - 100)), ('rdate', '19990101')):
                with self.subTest(field=field):
                    sb.write_tok('t', rsource='local', **{field: value, 'rstate': 'error', 'ralert': 'possible'})
                    out = strip(sb.render(sb.stdin('t'), 220, env=env))
                    self.assertNotIn('计价异常', out)
                    self.assertNotIn('可能超支', out)

    def test_no_sqlite_needed_for_local_pricing(self):
        argv = [fixtures.PATH, self.tp, 'test', 'local=local']
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(self.t, 'sqlite3', None), mock.patch.object(self.t, 'emit') as emit:
            self.t.main()
        self.assertIn('rcost=4.0000', emit.call_args.args[0])

    def test_unknown_or_partial_does_not_predict_budget(self):
        self.write('cfg/projects/b/session.jsonl', [self.row('u', 'claude-unknown')])
        result = self.local()
        self.assertEqual(result['rpartial'], 'day')
        self.assertNotIn('rlimit', result)
        self.assertNotIn('dout', result)
        self.assertEqual(result['rcost'], '4.0000')
        self.write('cfg/projects/a/main.jsonl', [self.row('m', 'claude-unknown')])
        result = self.local()
        self.assertEqual(result['rpartial'], 'both')
        self.assertNotIn('rtoday', result)
        self.assertNotIn('turn', result)
        self.assertEqual(self.local('prices=claude-unknown,2,3,4,5,6')['rtoday'], '4.0000')

    def test_source_switch_does_not_reuse_rates_or_matched_rows(self):
        db = fixtures.Relay.make_db(self, self.now)
        self.local()
        result = self.run_tok(self.tp, 'test', 'relay=' + db)
        self.assertIn('rsource=ccswitch', result.stdout)
        self.assertEqual(self.state('test')['turn']['ep'], 'ccswitch')
        self.assertEqual(self.local()['rcost'], '4.0000')
        self.assertEqual(self.state('test')['turn']['ep'], 'local')

    def test_provenance_warnings_and_stale_display(self):
        env = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox() as sb:
            sb.write_tok('t', rcost='2', rest='estimate', rtoday='21', rgest='estimate',
                         rpartial='day', ralert='possible')
            out = strip(sb.render(sb.stdin('t'), 220, env=env))
            for label in ('~$2.00', '~$21.00?', '可能超支'):
                self.assertIn(label, out)
            Path(sb.tmp, 'claude-sl-tok-t.cache.ts').write_text('1\\n')
            self.assertIn('已过期', strip(sb.render(sb.stdin('t'), 220, env=env)))
            self.assertIn('偏快', self.render_risk(sb))
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            sb.write_tok('t', rsource='ccswitch', rcost='2', rest='mixed', rtoday='7', rgest='ledger')
            out = strip(sb.render(sb.stdin('t'), 220, env=env))
            self.assertIn('含估$2.00', out)
            self.assertIn('全库 $7.00', out)

    def render_risk(self, sb):
        sb.write_tok('r', q5lv='warn', q5out='risk')
        return strip(sb.render(sb.stdin('r', q5=10), 220))

    def test_config_to_renderer_with_gateway_and_manual_rollback(self):
        from _util import SCRIPT
        import subprocess
        with Sandbox(conf_extra='model_price_at = 2020-01-01T00:00:00Z,claude-opus-5-5,2,9,0.1,3,4\ndaily_budget_usd = 9.50') as sb:
            argv = ['bash', SCRIPT, '--refresh', sb.repo, self.tp, 'local', 'relay', 'cost=999']
            def refresh():
                subprocess.run(argv, check=True, capture_output=True, env=sb.env, timeout=60)

            def render():
                return strip(sb.render(sb.stdin('local', cost=999, spend={'period': 'daily', 'used_percentage': 33}),
                                       env={'ANTHROPIC_BASE_URL': 'https://example.com'}))

            refresh()
            out = render()
            self.assertIn('$2.00/$9.50', out)
            self.assertIn('UTC 今日', out)
            self.assertNotIn('$999', out)
            conf = os.path.join(sb.cfg, 'claude-statusline.conf')
            with open(conf, 'a') as f:
                f.write('cost_source = ccswitch\n')
            self.assertNotIn('$2.00', render())
            refresh()
            self.assertIn('$999.00*', render())
            with open(conf, 'a') as f:
                f.write('cost_source = local\nmodel_price_at = 2020-01-01T00:00:00Z,claude-opus-5-5,3,9,0.1,3,4\n')
            refresh()
            self.assertIn('$3.00/$9.50', render())


class LocalBooks(unittest.TestCase):
    """statusline-history.py 的今日合计：直接喂内存里的 Usage，不经过扫描。
    claude-opus-5-5 的输出价是 $20 / 百万；custom-x 配成 $2 / 百万。"""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='ccpills-books-'))
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.h = runpy.run_path(HISTORY)
        self.t = fixtures.load()
        self.now = int(time.time())
        self.midnight = self.h['bounds'](self.now, 'UTC')[0]

    def usage(self, mid, model='claude-opus-5-5', out=1000000, inp=0, stop=True, stamp=...):
        return self.t.Usage(mid, stop, inp, out, 0, 0, 0, model, self.now if stamp is ... else stamp)

    def log(self, name, *usages, nameless=()):
        return hashlib.sha256(name.encode()).hexdigest(), usages, nameless

    def books(self, now=None):
        return self.h['books'](self.d / 'usage', self.d / 'cache', now or self.now, 'UTC', 'custom-x,0,2,0,0,0')

    def today(self, logs, own=(), now=None, partial=False):
        with self.books(now) as book:
            return book.today(logs, own, partial, '')

    def record(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.d / 'usage').glob('today.*')}

    def broken(self):
        yield self.log('b', self.usage('y'))
        raise OSError('gone')

    def test_the_fuller_copy_decides_and_is_retained_after_its_log_is_deleted(self):
        stub, full = self.usage('x', out=10, stop=False), self.usage('x')
        both = self.today([self.log('a', stub), self.log('b', full)])
        self.assertEqual(tuple(both), (20, False, 20, None, None))
        self.assertEqual(self.today([self.log('a', stub)]).amount, 20)

    def test_a_record_without_quality_keeps_the_fuller_reading_of_a_deleted_log(self):
        """早期版本写的 today.json 没有排序信息：删掉的来源与剩下的副本比输出量，相同时比用量是否完整。"""
        complete = self.usage('x', inp=1000000)                               # 输入 $4 + 输出 $20
        cases = [(complete, self.usage('x', out=500000), 24),                 # 删掉的那份输出多
                 (complete, self.usage('x', inp=None), 24),                   # 输出相同，剩下的缺输入
                 (complete, self.usage('x'), 20)]                             # 都完整：取还在的
        for gone, live, amount in cases:
            with self.subTest(live=live):
                shutil.rmtree(self.d / 'usage', ignore_errors=True)
                self.today([self.log('a', gone)])
                path = self.d / 'usage' / 'today.json'
                data = json.loads(path.read_text())
                data.pop('quality')
                path.write_text(json.dumps(data))
                self.assertEqual(self.today([self.log('b', live)]).amount, amount)

    def test_conflicting_copies_make_today_incomplete_and_are_not_counted_as_certain(self):
        result = self.today([self.log('a', self.usage('x', inp=100), self.usage('clean', out=100000)),
                             self.log('b', self.usage('x', inp=200))])
        self.assertEqual((result.partial, result.state, result.reliable), (True, None, 2))
        self.assertGreater(result.amount, 22)

    def test_only_the_category_of_this_session_is_summed(self):
        claude, third = self.usage('c'), self.usage('d', 'custom-x')
        logs = [self.log('a', claude, third)]
        self.assertEqual(self.today(logs, own=[claude])[:2], (20, False))
        self.assertEqual(self.today(logs, own=[third])[:2], (2, False))
        self.assertEqual(self.today(logs)[:2], (22, False))                  # 类别取不到：全部合计
        # 没有模型名的用量可能属于本类：不排除，查不到价格所以标不完整
        self.assertTrue(self.today([self.log('a', claude, self.usage('n', ''))], own=[claude]).partial)

    def test_copies_that_disagree_on_the_category_are_not_left_out(self):
        result = self.today([self.log('a', self.usage('x')), self.log('b', self.usage('x', 'custom-x'))],
                            own=[self.usage('o')])
        self.assertEqual((result.amount, result.partial), (2, True))         # 合并后读数是 custom-x 那份

    def test_usage_without_an_id_matters_only_if_it_may_be_from_today(self):
        for stamp, partial in ((self.now, True), (None, True), (self.midnight - 1, False)):
            with self.subTest(stamp=stamp):
                self.assertEqual(self.today([self.log('a', self.usage('c'), nameless=[stamp])]).partial, partial)

    def test_an_unfinished_log_is_pending_and_leaves_the_record_alone(self):
        self.today([self.log('a', self.usage('x'))])
        before = self.record()
        result = self.today([self.log('b', self.usage('y')), None])
        self.assertEqual(tuple(result), (None, True, None, 'pending', None))
        self.assertEqual(self.record(), before)

    def test_a_failure_while_reading_logs_is_an_error_and_leaves_the_record_alone(self):
        self.today([self.log('a', self.usage('x'))])
        before = self.record()
        self.assertEqual(tuple(self.today(self.broken())), (None, True, None, 'error', None))
        self.assertEqual(self.record(), before)

    def test_nothing_priced_gives_no_total(self):
        result = self.today([self.log('a', self.usage('u', 'unknown-model'))])
        self.assertEqual(tuple(result), (None, True, 0, 'incomplete', None))

    def test_the_first_copy_decides_the_day_and_old_rows_drop_out(self):
        early = self.usage('z', stamp=self.midnight - 1)
        result = self.today([self.log('a', self.usage('x'), early), self.log('b', self.usage('z'))])
        self.assertEqual((result.amount, result.partial), (20, False))       # z 归昨天
        tomorrow = self.now + 86400
        result = self.today([self.log('b', self.usage('y', out=100000, stamp=tomorrow))], now=tomorrow)
        self.assertEqual((result.amount, result.partial), (2, False))        # a 删了，它昨天的行不再算

    def test_closing_the_books_sweeps_checkpoints_after_a_new_day_or_a_removed_log(self):
        cache = self.d / 'cache'
        cache.mkdir()
        orphan = cache / '.claude-sl-day-x.json'

        def leave():
            orphan.write_text(json.dumps({'files': {str(self.d / 'gone.jsonl'): {}}}))

        live = [self.log('a', self.usage('x'))]
        leave()
        self.today(live)                                   # 还没有今天的留存 = 日界换过
        self.assertFalse(orphan.exists())
        leave()
        self.today(live)
        self.assertTrue(orphan.exists(), '同一天、没有日志消失：不清扫')
        self.today([])                                     # a 删了
        self.assertFalse(orphan.exists())
        leave()
        self.today([])
        self.assertTrue(orphan.exists(), '已经记下删掉的来源不再触发')
        self.today(live)
        self.assertTrue(orphan.exists(), '日志又回来了：没有新删掉的，不清扫')
        self.today([], partial=True)
        self.assertTrue(orphan.exists(), '调用方没列全日志：不在里面的不等于删了，不清扫')
        with self.assertRaises(KeyError), self.books(self.now + 86400):
            raise KeyError('pricing')
        self.assertTrue(orphan.exists(), '中途抛异常不清扫')
        self.assertEqual(self.today(self.broken(), now=self.now + 2 * 86400).state, 'error')
        self.assertFalse(orphan.exists(), '今日出错不影响清扫')
