"""离线契约矩阵。输入均为合成样本，版本来源及验证范围见 docs/COMPATIBILITY.md。"""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import time
import unittest

from _util import IDX, Sandbox, strip
import test_tokens


def fixtures(name):
    return json.loads((Path(__file__).parent / 'contracts' / (name + '.json')).read_text(encoding='utf-8'))


class ClaudeInputs(test_tokens.Base):
    def test_frames_and_transcripts(self):
        cases = fixtures('claude-code')
        self.assertTrue({'2.1.90', '2.1.251', '2.1.346'} <= {c['version'] for c in cases})
        with Sandbox() as sb:
            for case in cases:
                with self.subTest(version=case['version']):
                    sid = 'sample' + case['version'].replace('.', '')
                    event = json.dumps(dict(type='assistant', message=case['message']))
                    tp = self.write(sid + '.jsonl', [event, event])
                    totals = self.fields(self.run_tok(tp, sid).stdout)
                    self.assertEqual([totals[IDX['in']], totals[IDX['out']]], case['totals'])
                    frame = dict(case['stdin'], session_id=sid, cwd=sb.repo, transcript_path=tp)
                    rendered = strip(sb.render(frame, env={'ANTHROPIC_BASE_URL': 'https://gateway.example'}))
                    for item in case['visible']:
                        self.assertIn(item, rendered)

    def test_missing_counter_is_not_zero(self):
        sample = fixtures('claude-code')[0]['message']
        event = self.t.transcript_event(json.dumps({'message': sample}).encode(), True)
        self.assertIsNone(event.read)
        sample['usage']['cache_read_input_tokens'] = 0
        self.assertEqual(self.t.transcript_event(json.dumps({'message': sample}).encode(), True).read, 0)


class SwitchSchema(test_tokens.Base):
    def test_versions(self):
        cases = fixtures('cc-switch')
        self.assertTrue({'3.10.0', '3.12.0', '4.0.21'} <= {c['version'] for c in cases})
        now = 1760000000
        day = time.strftime('%Y-%m-%d', time.localtime(now))
        for case in cases:
            with self.subTest(version=case['version']):
                db = str(Path(self.d) / (case['version'] + '.db'))
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute(f"PRAGMA user_version = {case['schema']}")
                    for table, columns in case['tables'].items():
                        conn.execute(f'CREATE TABLE {table} ({columns})')
                    conn.execute("""INSERT INTO providers (id,app_type,is_current,limit_daily_usd,meta)
                                    VALUES ('p','claude',1,'12','{}')""")
                    conn.execute("INSERT INTO model_pricing VALUES ('model','Model','1','2','3','4')")
                    conn.execute("""INSERT INTO proxy_request_logs (request_id,provider_id,app_type,session_id,
                                    input_tokens,output_tokens,cache_read_tokens,cache_creation_tokens,
                                    created_at,total_cost_usd,status_code)
                                    VALUES ('r','p','claude','s',5,6,7,8,?,'0.25',200)""", (now,))
                    if case['schema'] >= 6:
                        conn.execute("""INSERT INTO usage_daily_rollups (date,provider_id,app_type,total_cost_usd)
                                        VALUES (?,'p','claude','0.50')""", (day,))
                    if case['schema'] >= 23:
                        conn.execute("UPDATE proxy_request_logs SET data_source='proxy'")
                        conn.execute("""INSERT INTO proxy_request_logs (request_id,provider_id,app_type,session_id,
                                        input_tokens,output_tokens,cache_read_tokens,cache_creation_tokens,
                                        created_at,total_cost_usd,status_code,data_source)
                                        VALUES ('other','_session','claude','s',100,0,0,0,?,'0.05',200,'session_log')""",
                                     (now,))
                before = Path(db).read_bytes()
                state = {'unl': {'direct': ['model', 5, 6, 7, 8, 0, now, False],
                                 'tail': ['model', 100, 0, 0, 0, 0, now, False]}}
                result = self.t.relay_ledger(db, 's', state, now, *self.t.day_bounds(now))
                self.assertEqual(set(state['matched']), {'direct'})
                self.assertEqual(set(state['unl']), {'tail'})
                amount = Decimal('0.3001' if case['schema'] >= 23 else '0.2501')
                rollup = Decimal('0.50' if case['schema'] >= 6 else '0')
                self.assertEqual(result['cost'], amount)
                self.assertEqual(result['today_global'], amount + rollup)
                self.assertEqual(result['today_cur'], Decimal('0.25') + rollup)
                self.assertEqual(result['limit'], Decimal(12))
                self.assertEqual(Path(db).read_bytes(), before)

    def test_metadata_only_and_missing_pricing(self):
        with closing(sqlite3.connect(':memory:')) as conn:
            conn.execute('CREATE TABLE providers(id, app_type, is_current, meta)')
            conn.execute("""INSERT INTO providers VALUES ('p','claude',1,'{"limitDailyUsd":3.5}')""")
            ledger = self.t.CCSwitchLedger(conn)
            self.assertEqual(ledger.current_provider(), ('p', Decimal('3.5')))
            self.assertIsNone(ledger.find_pricing('model'))


class AlternativeLedger(unittest.TestCase):
    def test_no_sql_or_provider_schema_required(self):
        t = test_tokens.load()

        class Ledger:
            def candidates(self, sid):
                return [(True, 'a', None, 100)]

            def session_amounts(self, sid):
                return [(Decimal('2'), True, 100)]

            def estimate(self, entry):
                return Decimal('0.25')

            def current_provider(self):
                return None, None

            def today_totals(self, pid, start, end, day, tail):
                return Decimal('4') + tail, None

        state = {'unl': {k: ['m', 1, 2, 0, 0, 0, 100, False] for k in ('a', 'b')}}
        result = t.aggregate_ledger(Ledger(), 's', state, 100, 0, 86400)
        self.assertEqual(set(state['matched']), {'a'})
        self.assertEqual(result['cost'], Decimal('2.25'))
        self.assertEqual(result['today_global'], Decimal('4.25'))
