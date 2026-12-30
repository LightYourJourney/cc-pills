"""Token 缓存新鲜度与跨窗口一致性。

后台刷新持续失败时，旧缓存不能无限期冒充当前值；当前 stdin 的额度百分比也不能被
上一窗口遗留的「用尽 / bad」覆盖。缓存旁的时间戳是生产者写的，缺失时按新鲜处理
（预览 / 测试假缓存与升级过渡）。
"""
import json
import os
import re
import subprocess
import time
import unittest

from _util import FIELDS, RENDERER_FACTS, SCRIPT, Sandbox, color_of, iso_utc, strip
from test_render import frozen_at


def write_ts(sb, sid, age=0):
    with open(os.path.join(sb.tmp, f'claude-sl-tok-{sid}.cache.ts'), 'w') as f:
        f.write(f'{int(time.time()) - age}\n')


class Freshness(unittest.TestCase):
    def test_stale_cache_hides_derived_items(self):
        with Sandbox() as sb:
            sb.write_tok('st', **{'in': '172M'}, out='1M', turn='9.9000', comp='2',
                         hit='98.4', q5lv='bad', q5out='用尽', msgs='517')
            write_ts(sb, 'st', age=10 * 86400)
            o = strip(sb.render(sb.stdin('st', q5=3, q7=40, cache=3000)))
            for item in ('+$9.90', 'hit ', 'm517', '用尽', 'out '):
                self.assertNotIn(item, o, f'陈旧缓存仍在展示 {item!r}')
            self.assertIn('ctx 42%', o)
            self.assertIn('5h 3%', o)

    def test_fresh_cache_still_shows_items(self):
        with Sandbox() as sb:
            sb.write_tok('fr', **{'in': '172M'}, out='1M', turn='9.9000', hit='98.4', msgs='517')
            write_ts(sb, 'fr', age=0)
            o = strip(sb.render(sb.stdin('fr', q5=20)))
            for item in ('+$9.90', 'hit 98.4%', 'm517'):
                self.assertIn(item, o)

    def test_missing_ts_is_treated_as_fresh(self):
        """升级过渡 / 预览与测试的假缓存没有 .ts，不能因此整段消失。"""
        with Sandbox() as sb:
            sb.write_tok('no', **{'in': '172M'}, out='1M', turn='9.9000', hit='98.4', msgs='517')
            o = strip(sb.render(sb.stdin('no', q5=20)))
            self.assertIn('+$9.90', o)
            self.assertIn('m517', o)

    def test_bad_level_cannot_override_fresh_quota(self):
        """缓存说「用尽」但 stdin 只有 3%：这个组合不可能属于当前窗口，必须丢弃。"""
        with Sandbox() as sb:
            sb.write_tok('bad', q5lv='bad', q5out='用尽', q7lv='bad', q7out='用尽')
            write_ts(sb, 'bad', age=0)
            out = sb.render(sb.stdin('bad', q5=3, q7=5))
            self.assertNotIn('用尽', strip(out))
            self.assertNotEqual(color_of(out, '3%'), sb.theme()['T_CRIT'], '3% 不应是强红')

    def test_leading_zero_ts_is_stale_not_an_error(self):
        """.ts 带前导 0（如 08）不是合法八进制：必须按十进制读成「很久以前」，而不是算术
        报错后把陈旧缓存当新鲜值展示。"""
        with Sandbox() as sb:
            sb.write_tok('lz', **{'in': '172M'}, turn='9.9000', msgs='517')
            with open(os.path.join(sb.tmp, 'claude-sl-tok-lz.cache.ts'), 'w') as f:
                f.write('08\n')
            r = sb.render(sb.stdin('lz', q5=20), raw=True)
            self.assertEqual(r.stderr, '')
            self.assertNotIn('m517', strip(r.stdout))

    def test_overflowing_cache_timestamps_do_not_wrap_into_the_present(self):
        with Sandbox(status='major') as sb:
            sb.write_tok('wrap', turn='9.9000', msgs='517')
            wrapped = (1 << 64) + int(time.time())
            for name, suffix in [('claude-sl-tok-wrap.cache.ts', ''), ('claude-sl-status.cache', '\tmajor')]:
                with open(os.path.join(sb.tmp, name), 'w') as f:
                    f.write(f'{wrapped}{suffix}\n')
            rendered = sb.render(sb.stdin('wrap', q5=20), raw=True)
            self.assertEqual(rendered.stderr, '')
            self.assertNotIn('+$9.90', strip(rendered.stdout))
            self.assertNotIn('major', strip(rendered.stdout))
            self.assertIn('ctx 42%', strip(rendered.stdout))

    def test_future_ts_is_stale_not_fresh(self):
        """时钟回拨留下的未来时间戳按「很旧」处理：否则 now - ts 为负，缓存永远「新鲜」，
        陈旧值在回拨期间一直冒充当前值。"""
        with Sandbox() as sb:
            sb.write_tok('fu', **{'in': '172M'}, turn='9.9000', msgs='517')
            with open(os.path.join(sb.tmp, 'claude-sl-tok-fu.cache.ts'), 'w') as f:
                f.write(f'{int(time.time()) + 3600}\n')
            r = sb.render(sb.stdin('fu', q5=20), raw=True)
            self.assertEqual(r.stderr, '')
            self.assertNotIn('m517', strip(r.stdout))

    def test_just_under_100_is_not_exhausted(self):
        """99.6% 还没用尽：不能四舍五入成 100 再显示「用尽」；满 100 才算。"""
        with Sandbox() as sb:
            o = strip(sb.render(sb.stdin('near', q5=99.6, q7=99.6,
                                         spend={'used_percentage': 99.7, 'period': 'daily'})))
            self.assertNotIn('用尽', o)
            for item in ('5h 99%', '7d 99%', '今日 99%'):
                self.assertIn(item, o)
            o = strip(sb.render(sb.stdin('full', q5=100, spend={'used_percentage': 100.2,
                                                                 'period': 'daily'})))
            self.assertEqual(o.count('用尽'), 2)
            self.assertIn('5h 100%', o)

    def test_first_frame_of_a_new_prompt_hides_the_previous_spend(self):
        """换提问后后台还没刷新：缓存里的本轮花费属于上一问，第一帧就要隐藏。stdin 没有 prompt_id（这个进程还没提过问：
        刚重启，或同一会话的第二个终端刚打开）时没有本轮，也不显示。"""
        with Sandbox() as sb:
            sb.write_tok('np', turn='1.8400', turnid='a-1_B')
            for pid, shown in (('a-1_B', True), ('b', False), (None, False)):
                extra = {} if pid is None else {'prompt_id': pid}
                o = strip(sb.render(sb.stdin('np', **extra)))
                self.assertEqual('+$1.84' in o, shown, (pid, o))
            sb.write_tok('np', turn='1.8400')            # 缓存不知道自己属于哪一问
            self.assertNotIn('+$1.84', strip(sb.render(sb.stdin('np', prompt_id='a-1_B'))))

    def test_every_reading_disappears_when_its_owner_changes(self):
        """缓存里每个读数都写明属于谁（窗口 / 日期 / 计价来源 / 提问）：身份相符时它在画面上，只改那一个身份时
        它不在。下表的键就是 FIELDS、归属就是脚本里 TOK_MAP 的归属——新增读数不写归属过不了这里。"""
        with open(SCRIPT, encoding='utf-8') as f:
            tok_map = [m.split(':') for m in re.search(r'^TOK_MAP="(.*)"$', f.read(), re.M).group(1).split()]
        relay_env = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox(conf_extra='gauge = off') as sb, Sandbox(conf_extra='gauge = off\nmotion = on') as moving:
            n = sb.now
            r5, r7, rsp = n + 2 * 3600 + 13 * 60 + 30, n + 47 * 3600 + 30 * 60 + 30, n + 8 * 3600 + 30
            identity = {'q5reset': r5, 'q7reset': r7, 'spwindow': f'{rsp},daily', 'turnid': 'p1'}
            # 归属字母 → 只改这一个身份
            changed = {'5': {'q5reset': r5 + 60}, '7': {'q7reset': r7 + 60}, 'g': {'spwindow': f'{rsp + 60},daily'},
                       'b': {'deta': n - 10}, 'd': {'rend': n - 10}, 's': {'rsource': 'local0123456789abcdef'},
                       'p': {'turnid': 'p0'}}

            def quota(q5=10, q7=10):
                return dict(q5=q5, q7=q7, spend={'used_percentage': 61, 'period': 'daily'}, prompt_id='p1')

            def sub(stdin=None, box=sb, cols=220, **cache):
                return dict(box=box, stdin=quota() if stdin is None else stdin, env=None, cols=cols, cache=cache)

            def relay(spend=False, cost=True, **cache):
                stdin = {'prompt_id': 'p1'}
                if spend:
                    stdin['spend'] = {'used_percentage': 61, 'period': 'daily'}
                base = {'rsource': 'local', 'rend': n + 3600}
                if cost:
                    base['rcost'] = '3.2100'
                return dict(box=sb, stdin=stdin, env=relay_env, cols=220, cache=dict(base, **cache))

            def text(want):
                return lambda out, th: want in strip(out)

            def crit(part):
                return lambda out, th: color_of(out, part) == th['T_CRIT']

            today = {'rtoday': '21', 'rlimit': '50'}
            day = dict(today, dlv='bad', dout='44m', deta=n + 3690)
            io = {'in': '172M', 'out': '1M'}
            # 读数 → (归属, 场景, 画面上认得出它的判据)；场景为 None = 只用于核对、不上屏
            table = {
                'in': ('', sub(**io), text('↑172M')),
                'out': ('', sub(**io), text('↓1M')),
                'comp': ('', sub(comp='2'), text('↻2')),
                'hit': ('', sub(hit='98.4'), text('hit 98.4%')),
                'hit0': ('', sub({}, cols=40, hit='97.5', hit0='97'), text('97%')),
                'hitpart': ('', sub(hit='98.4', hitpart='1'), text('~98.4%')),
                'msgs': ('', sub(msgs='517'), text('m517')),
                'q5lv': ('5', sub(q5lv='warn'), text('↺2h13m')),
                'q5out': ('5', sub(q5out='1h11m'), text('out 1h11m')),
                'q7lv': ('7', sub(q7lv='warn'), text('7d 10%')),
                'q7out': ('7', sub(quota(q7=60), q7out='1d2h'), text('out 1d2h')),
                'splv': ('g', sub(splv='bad'), crit('61%')),
                'spout': ('g', sub(spout='3h33m'), text('out 3h33m')),
                'turn': ('sp', sub(turn='1.8400'), text('+$1.84')),
                'turnat': ('sp', sub(box=moving, turn='1.8400', turnat=lambda: int(time.time())),   # 只亮几秒，写缓存时现取
                           lambda out, th: color_of(out, '+$1.84') == th['L_USD']),
                'dlv': ('sdb', relay(**day), crit('$21.00/$50.00')),
                'dout': ('sdb', relay(**day), text('out ')),          # 过期后旧的倒计时也不能留下
                'rsource': ('s', relay(rtoday='21', rgest='estimate'), text('~$21.00')),
                'rcost': ('s', relay(), text('$3.21')),
                'runpriced': ('s', relay(runpriced='2'), text('$3.21+')),
                'runcertain': ('s', relay(runcertain='1'), text('$3.21?')),
                'rpartial': ('s', relay(rpartial='unknown'), text('未定价')),
                'rest': ('s', relay(rest='estimate'), text('~$3.21')),
                'rgest': ('s', relay(rtoday='21', rgest='estimate'), text('~$21.00')),
                'rtoday': ('sd', relay(rtoday='21'), text('$21.00')),
                'rglobal': ('sd', relay(spend=True, rtoday='21', rglobal='33'), text('$33.00')),
                'rlimit': ('sd', relay(**today), text('/$50.00')),
                'ralert': ('sd', relay(rtoday='21', ralert='possible'), text('可能超支')),
                'rstate': ('sd', relay(cost=False, rstate='error'), text('计价异常')),
            }
            for key in ('q5reset', 'q7reset', 'spwindow', 'rdate', 'rend', 'q5eta', 'q7eta', 'deta', 'speta',
                        'q5raw', 'q7raw', 'turnid'):
                table[key] = ('', None, None)
            self.assertEqual(set(table), set(FIELDS))
            self.assertEqual({k: v[0] for k, v in table.items()}, {k: own for k, _, own in tok_map})
            self.assertEqual({k for k, v in table.items() if v[1] is None}, {k for k, var, _ in tok_map if not var},
                             '落到变量的读数都要有上屏判据')

            everything = {k: v for change in changed.values() for k, v in change.items()}
            for key, (owners, scene, shown) in table.items():
                if scene is None:
                    continue
                box = scene['box']

                def frame(change):
                    cache = dict(identity, **dict(scene['cache'], **change))
                    box.write_tok('own', **{k: v() if callable(v) else v for k, v in cache.items()})
                    out = box.render(box.stdin('own', **scene['stdin']), scene['cols'], env=scene['env'])
                    return out, shown(out, box.theme())

                for owner in owners or ['']:
                    with self.subTest(reading=key, owner=owner):
                        out, seen = frame({})
                        self.assertTrue(seen, f'身份相符却认不出读数：{strip(out)}')
                        out, seen = frame(changed[owner] if owner else everything)
                        self.assertEqual(seen, not owner, strip(out))

    def test_prediction_countdown_bounds(self):
        """缓存里的预测时刻：从现在算倒计时；已过、超过一年、不是 1–12 位数字的不可用，旧的倒计时不留在画面上。"""
        with Sandbox() as sb:
            d = sb.stdin('cd', q5=60)
            env, n = frozen_at(sb, sb.now), sb.now
            for eta, want in ((n, None), (n + 1, '1s'), (n + 59, '59s'), (n + 60, '1m'), (n + 3599, '59m'),
                              (n + 3600, '1h00m'), (n + 86399, '23h59m'), (n + 86400, '1d0h'),
                              (n + 31536000, '365d0h'), (n + 31536001, None), (f'{n + 60:012d}', '1m'),
                              (f'{n + 60:013d}', None), ((1 << 64) + n + 60, None), ('soon', None)):
                with self.subTest(eta=eta):
                    sb.write_tok('cd', q5out='stored', q5eta=eta)
                    r = sb.render(d, 220, env=env, raw=True)
                    self.assertEqual(r.stderr, '')
                    found = re.search(r'out (\w+)', strip(r.stdout))
                    self.assertEqual(found and found.group(1), want)

    def test_refresh_writes_timestamp(self):
        """生产者必须在缓存旁写 .ts；否则新鲜度检查只能永远按「旧缓存」处理。"""
        with Sandbox(conf_extra='status_page = off') as sb:
            tp = os.path.join(sb.dir, 'rt.jsonl')
            now = int(time.time())
            line = json.dumps({'type': 'assistant',
                               'timestamp': iso_utc(now),
                               'message': {'id': 'm1', 'model': 'claude-opus-5-5',
                                           'stop_reason': 'end_turn',
                                           'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                     'cache_creation_input_tokens': 0,
                                                     'cache_read_input_tokens': 0}}})
            with open(tp, 'w') as f:
                f.write(line + '\n')
            env = dict(sb.env, CLAUDE_SL_NO_REFRESH='1')
            subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, 'rt', 'sub'],
                           env=env, capture_output=True, timeout=60)
            cache = os.path.join(sb.tmp, 'claude-sl-tok-rt.cache')
            self.assertTrue(os.path.isfile(cache), '刷新没有写出 token 缓存')
            ts = cache + '.ts'
            self.assertTrue(os.path.isfile(ts), '刷新没有写出新鲜度时间戳')
            with open(ts) as f:
                self.assertLess(abs(now - int(f.read().strip())), 60)
            # 端到端：助手写的缓存，渲染脚本读得懂（两边的格式约定靠这条用例对上）
            o = strip(sb.render(sb.stdin('rt', q5=20)))
            self.assertIn('↑10 ↓1', o)
            self.assertIn('m1', o)
            self.assertIn('hit 0.0%', o)

    def test_cache_written_in_another_format_is_ignored(self):
        """升级后磁盘上还留着旧格式的缓存：按没有处理，等下一轮刷新重写，不能错位显示。"""
        with Sandbox() as sb:
            f = os.path.join(sb.tmp, 'claude-sl-tok-old.cache')
            for body in ('118M\t736k\t$4.9/h\t1\tok\t-\tok\t-\t-\t-\t-\t-\t-\t-\t98.2\t-\t-\t517\n',
                         'TOK=999\nin=118M\nout=736k\nrate=$4.9/h\nmsgs=517\n',
                         'in=118M\nout=736k\nmsgs=517\n',
                         'TOK=1\nin=118M\nmsgs=517\nhit=0.0\n',
                         f"in=118M\nout=736k\nmsgs=517\nTOK={RENDERER_FACTS['tok_v']}\n"):  # 版本行必须是首行
                with open(f, 'w') as fh:
                    fh.write(body)
                o = strip(sb.render(sb.stdin('old', q5=20, prompt_cache={'hit_ratio': 0.5})))
                for item in ('118M', '$4.9/h', 'm517', 'hit 0.0%'):
                    self.assertNotIn(item, o, f'读了别的格式的缓存：{body[:12]!r}')
                self.assertIn('5h 20%', o)
                self.assertIn('进程 hit 50.0%', o)

    def test_refresh_backfills_ts_from_cache_mtime(self):
        """升级迁移来的旧缓存没有 .ts：刷新要按缓存 mtime 补一个，否则会永久按新鲜展示。"""
        with Sandbox(conf_extra='status_page = off') as sb:
            sb.write_tok('legacy', **{'in': '172M'}, msgs='517')
            f = os.path.join(sb.tmp, 'claude-sl-tok-legacy.cache')
            old = time.time() - 10 * 86400
            os.utime(f, (old, old))
            subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, '-', 'legacy', 'sub'],
                           env=sb.env, capture_output=True, timeout=60)
            self.assertTrue(os.path.isfile(f + '.ts'), '刷新没有为无 .ts 的旧缓存补时间戳')
            o = strip(sb.render(sb.stdin('legacy', q5=20)))
            self.assertNotIn('m517', o, '旧缓存的 mtime 已超时，仍被当作新鲜值展示')

    def test_soon_exhausted_stays_red(self):
        """bad 但 out 是真实倒计时（不是「用尽」）：设计上仍应变红，不能被护栏误伤。"""
        with Sandbox() as sb:
            sb.write_tok('soon', q5lv='bad', q5out='36m')
            write_ts(sb, 'soon', age=0)
            out = sb.render(sb.stdin('soon', q5=3))
            self.assertIn('out 36m', strip(out))
            self.assertEqual(color_of(out, '3%'), sb.theme()['T_CRIT'])

    def test_future_status_page_timestamp_is_treated_as_stale(self):
        """状态页缓存的时间戳落在未来（时钟回拨）：按 0 = 很旧处理，否则过期的 indicator
        （如 claude major）会一直显示到时钟追平。"""
        with Sandbox(status='major') as sb:
            with open(os.path.join(sb.tmp, 'claude-sl-status.cache'), 'w') as f:
                f.write(f'{int(time.time()) + 3600}\tmajor\n')
            self.assertNotIn('major', strip(sb.render(sb.stdin('sp'))))

    def test_stale_status_page_is_hidden(self):
        """状态页缓存超过 STATUS_STALE 就隐藏：拉取持续失败时，旧的「claude major」不能无限期滞留。"""
        with Sandbox(status='major') as sb:
            self.assertIn('claude major', strip(sb.render(sb.stdin('sp'))))
            with open(os.path.join(sb.tmp, 'claude-sl-status.cache'), 'w') as f:
                f.write(f'{int(time.time()) - int(RENDERER_FACTS["status_stale"]) - 1}\tmajor\n')
            self.assertNotIn('major', strip(sb.render(sb.stdin('sp'))))


if __name__ == '__main__':
    unittest.main()
