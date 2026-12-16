"""Token 缓存新鲜度与跨窗口一致性。

后台刷新持续失败时，旧缓存不能无限期冒充当前值；当前 stdin 的额度百分比也不能被
上一窗口遗留的「用尽 / bad」覆盖。缓存旁的时间戳是生产者写的，缺失时按新鲜处理
（预览 / 测试假缓存与升级过渡）。
"""
import json
import os
import subprocess
import time
import unittest

from _util import RENDERER_FACTS, SCRIPT, Sandbox, color_of, iso_utc, strip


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
