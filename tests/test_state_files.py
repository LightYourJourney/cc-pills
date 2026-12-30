"""12-16：大文件不再每轮整份重写——日汇总的「基准 + 增量日志」，会话断点的「大文件 + 每轮都变的小文件」，以及内容摘要。

关注的不是数字（数字由 test_tokens / test_accounting 守着），而是三件事：
  1. 内容没变就不重写、变了只写变化的部分（写入量）；
  2. 两份文件对不上、写到一半被杀、别的版本改过时，安全退回，不让 $ / 本轮花费 / 追踪器出错；
  3. 摘要相符才接着用。不符或没有摘要时，today.json 逐字段校验，断点从日志重扫。
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_tokens as fixtures
from _util import iso_utc
from test_tokens import PATH, line

HISTORY = str(Path(PATH).with_name('statusline-history.py'))


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def fs_state(*roots):
    out = {}
    for root in roots:
        for base, _, names in os.walk(root):
            for name in names:
                info = os.lstat(os.path.join(base, name))
                out[os.path.join(base, name)] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return out


def written(before, after):
    """两次目录快照之间落盘的字节：新文件（含 tmp + replace）算整份，追加算增量。"""
    total = 0
    for path, (ino, size, mtime) in after.items():
        old = before.get(path)
        if old is None or old[0] != ino or (size <= old[1] and mtime != old[2]):
            total += size
        elif size > old[1]:
            total += size - old[1]
    return total


class DailyLog(unittest.TestCase):
    """statusline-history.py：today.json 基准 + today.log 增量。"""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-hist-')
        self.root = Path(self.d) / 'usage'
        self.mod = runpy.run_path(HISTORY)
        self.now = int(time.time())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)

    def history(self, now=None, zone='UTC'):
        return self.mod['Books'](self.root, now or self.now, zone, {}, '')

    def item(self, n, out=10, source='s'):
        """一条日汇总行（key, 记录, 排序信息）。key / 来源是 64 位十六进制摘要。"""
        key, src = digest(f'k{n}'), digest(source)
        return key, [src, ['claude-opus-5-5', 5, out, 0, 0, 0, self.now, 0], False], [1, out, 1, 1, 1]

    def retain(self, items, sources, now=None, zone='UTC'):
        """一次完整的 Books 周期：按 items（[(key, 记录, 排序)]）与仍在的来源 sources（来源名）收口。"""
        h = self.history(now, zone)
        rows = {k: r for k, r, _ in items}
        quality = {k: q for k, _, q in items}
        h.retain(rows, {digest(s) for s in sources}, quality)
        return h

    def disk(self):
        """重放后的盘上内容（去掉 lid / sum）。"""
        data = self.mod['read_daily'](self.root / 'today.json')[0]
        data.pop('sum', None)
        data.pop('lid', None)
        return data

    def lines(self):
        path = self.root / 'today.log'
        return path.read_bytes().split(b'\n')[:-1] if path.exists() else []

    def stat(self, name):
        info = os.stat(self.root / name)
        return info.st_ino, info.st_size, info.st_mtime_ns

    def test_base_is_sealed_valid_json_that_1_7_0_reads_unchanged(self):
        """旧版（1.7.0）读基准：整份是合法 JSON、version 1、daily_ok 通过；多出的 lid / sum 被忽略。"""
        with self.mod['exclusive'](self.root):
            self.retain([self.item(1)], ['s'])
        raw = (self.root / 'today.json').read_bytes()
        self.assertTrue(self.mod['sealed'](raw))
        data = json.loads(raw)
        self.assertEqual(data['version'], 1)
        self.assertTrue(self.mod['daily_ok'](data))
        self.assertIn('lid', data)
        self.assertTrue(raw.startswith(b'{"version":1,"zone":"UTC","day":['), '日界要在开头，expire 靠它免解析整份')

    def test_books_wait_while_the_lock_is_held_elsewhere(self):
        """账目目录的锁被别人持有时要等：拿到锁之前不写账目，放锁后照常完成。"""
        self.root.mkdir(mode=0o700)
        done = threading.Event()

        def open_books():
            with self.mod['books'](self.root, Path(self.d) / 'cache', self.now, 'UTC'):
                pass
            done.set()

        with open(self.root / 'lock', 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            threading.Thread(target=open_books, daemon=True).start()
            self.assertFalse(done.wait(0.2), '别人持锁时没有等')
            self.assertFalse((self.root / 'prices.json').exists())
        self.assertTrue(done.wait(30), '放锁后没有完成')
        self.assertTrue((self.root / 'prices.json').exists())

    def test_clearing_prices_keeps_the_saved_budget_zone(self):
        """clear-prices 清掉价格记录但保留已保存的预算时区；没有保存过时区时直接删掉文件。"""
        now = 1_800_000_000                                     # 2027-01-15 08:00 UTC
        cache, prices = Path(self.d) / 'cache', self.root / 'prices.json'
        with mock.patch.dict(os.environ, TZ='UTC'):             # 系统时区与保存的不同
            with self.mod['books'](self.root, cache, now, 'Asia/Kolkata', 'claude-x,1,1,1,1,1'):
                pass
            self.mod['manage'](self.root, cache, 'clear-prices')
            self.assertEqual(json.loads(prices.read_text())['events'], {})
            with self.mod['books'](self.root, cache, now) as book:
                self.assertEqual(book.day, (1_799_951_400, 1_800_037_800))      # +05:30 的 1 月 15 日
            prices.write_text('{"version":1,"active":{},"events":{}}')
            self.mod['manage'](self.root, cache, 'clear-prices')
        self.assertFalse(prices.exists())

    def test_a_change_appends_only_the_changed_rows(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(50)]
            self.retain(items, ['s'])
            base = self.stat('today.json')
            items[7] = self.item(7, out=99)
            h = self.retain(items, ['s'])
            self.assertEqual(self.stat('today.json'), base, '基准不该被重写')
            (entry,) = self.lines()
            delta = json.loads(entry)
            self.assertEqual(set(delta['r']), {items[7][0]})
            self.assertEqual(set(delta) - {'b', 'r', 'q'}, set())
            self.assertLess(len(entry), 700)
            self.assertEqual(self.disk()['rows'][items[7][0]], items[7][1])
            # 没变化的一轮什么都不写
            before = fs_state(self.root)
            self.retain(items, ['s'])
            self.assertEqual(fs_state(self.root), before)

    def test_replay_equals_a_full_rewrite_over_many_random_cycles(self):
        import random
        rng = random.Random(16)
        with self.mod['exclusive'](self.root):
            items = {}
            sources = {'a', 'b', 'c'}
            for cycle in range(60):
                for _ in range(rng.randint(0, 6)):
                    n = rng.randrange(40)
                    action = rng.choice('add add change drop')
                    if action == 'drop':
                        items.pop(n, None)
                    else:
                        items[n] = self.item(n, out=rng.randint(1, 500), source=rng.choice(sorted(sources)))
                if rng.random() < 0.15:
                    sources.discard(rng.choice(sorted(sources - {'a'} | {'zz'})))     # 来源被删：它的行进入留存
                h = self.retain(list(items.values()), sources)
                data = self.disk()
                expected = dict(version=1, zone='UTC', day=list(h.day), rows=h.stored['rows'], quality=h.stored['quality'],
                                changed_zone=h.changed_zone, deleted=h.stored['deleted'])
                self.assertEqual(data['rows'], expected['rows'], f'第 {cycle} 轮')
                self.assertEqual(data['quality'], expected['quality'])
                self.assertEqual(data['deleted'], expected['deleted'])
                self.assertTrue(self.mod['daily_ok'](data))
        self.assertGreater(len(self.lines()) + 1, 3, '该有过增量追加')

    def test_deleted_source_rows_are_retained_through_the_log(self):
        with self.mod['exclusive'](self.root):
            keep = [self.item(i, source='gone') for i in range(3)] + [self.item(9, source='live')]
            self.retain(keep, ['gone', 'live'])
            h = self.history()                                     # 来源 gone 被删：只有 live 的行在盘上扫到
            rows = {keep[3][0]: keep[3][1]}
            h.retain(rows, {digest('live')}, {keep[3][0]: keep[3][2]})
            self.assertEqual(set(rows), {k for k, _, _ in keep}, '被删日志的行靠留存补回')
            data = self.disk()
            self.assertEqual(data['deleted'], [digest('gone')])
            again = self.history()
            self.assertFalse(again.sweep or again.changed_zone)
            self.assertEqual(set(again.previous['rows']), set(rows))

    def test_torn_tail_is_dropped_and_truncated_before_the_next_append(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(5)]
            self.retain(items, ['s'])
            items[0] = self.item(0, out=40)
            self.retain(items, ['s'])
            good = (self.root / 'today.log').read_bytes()
            for tail in (b'{"b":"x","r":{', b'not json\n', b'{"b":"%s","r":{"zz":1}}\n' % json.loads(self.lines()[0])['b'].encode(), b'\x00' * 9):
                (self.root / 'today.log').write_bytes(good + tail)
                self.assertEqual(self.disk()['rows'][items[0][0]], items[0][1], f'坏尾行 {tail[:12]!r} 之前的内容照常重放')
                items[1] = self.item(1, out=41 + len(tail))
                self.retain(items, ['s'])
                text = (self.root / 'today.log').read_bytes()
                self.assertTrue(text.startswith(good), '坏尾行被截掉，之前的行原样保留')
                self.assertTrue(text.endswith(b'\n') and text.count(b'\n') == good.count(b'\n') + 1, '追加的新行紧跟在有效前缀后')
                self.assertEqual(self.disk()['rows'][items[1][0]], items[1][1])
                good = text

    def test_a_bad_middle_line_stops_the_replay_there(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(4)]
            self.retain(items, ['s'])
            for out in (20, 30, 40):
                items[1] = self.item(1, out=out)
                self.retain(items, ['s'])
            first, second, third = self.lines()
            broken = json.loads(second)
            broken['r'][items[1][0]][1][2] = -5             # 记录不合法（负数）
            (self.root / 'today.log').write_bytes(first + b'\n' + json.dumps(broken).encode() + b'\n' + third + b'\n')
            self.assertEqual(self.disk()['rows'][items[1][0]][1][2], 20, '坏行之后的整段都不用')

    def test_log_of_a_different_base_is_ignored_and_removed(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(4)]
            self.retain(items, ['s'])
            items[0] = self.item(0, out=77)
            self.retain(items, ['s'])
            stale = (self.root / 'today.log').read_bytes()
            self.assertTrue(stale)
            # 别的版本改写了基准（没有 lid / sum）：旧日志的 b 对不上
            data = self.disk()
            data['rows'][items[0][0]][1][1] = 6                  # 输出量不动：它要与排序信息一致
            (self.root / 'today.json').write_text(json.dumps(data))
            h = self.history()
            self.assertEqual(h.previous['rows'][items[0][0]][1][1], 6, '旧日志不能叠到别人写的基准上')
            self.assertIsNone(h.lid)
            items[2] = self.item(2, out=9)
            h.retain({k: r for k, r, _ in items}, {digest('s')}, {k: q for k, _, q in items})
            self.assertFalse((self.root / 'today.log').exists(), '整份重写基准时旧日志一并删掉')
            self.assertTrue(self.mod['sealed']((self.root / 'today.json').read_bytes()))

    def test_oversized_log_is_merged_into_a_new_base(self):
        with self.mod['exclusive'](self.root), mock.patch.dict(self.mod, LOG_MAX=1500):
            # LOG_MAX 是模块全局：run_path 得到的是副本，函数用自己的 globals，所以直接改它的 globals
            self.mod['Books'].store.__globals__['LOG_MAX'] = 1500
            try:
                items = [self.item(i) for i in range(10)]
                self.retain(items, ['s'])
                bases = set()
                for n in range(30):
                    items[n % 10] = self.item(n % 10, out=100 + n)
                    self.retain(items, ['s'])
                    bases.add(json.loads((self.root / 'today.json').read_bytes())['lid'])
                    self.assertLessEqual(len((self.root / 'today.log').read_bytes()) if (self.root / 'today.log').exists() else 0, 1500)
                self.assertGreater(len(bases), 2, '日志超过阈值要并回基准（换新 lid）')
                self.assertEqual({k: r for k, r, _ in items}, self.disk()['rows'])
            finally:
                self.mod['Books'].store.__globals__['LOG_MAX'] = 256 * 1024

    def test_new_day_and_zone_change_rewrite_the_base_and_drop_the_log(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(4)]
            self.retain(items, ['s'])
            items[0] = self.item(0, out=33)
            self.retain(items, ['s'])
            self.assertTrue((self.root / 'today.log').exists())
            h = self.history(self.now + 86400 * 2)                   # 跨日
            self.assertTrue(h.sweep)
            self.assertFalse((self.root / 'today.log').exists())
            self.assertFalse((self.root / 'today.json').exists())
            self.retain(items, ['s'], now=self.now)
            items[1] = self.item(1, out=34)
            self.retain(items, ['s'])
            self.assertTrue((self.root / 'today.log').exists())
            h = self.history(self.now, 'Asia/Taipei')               # 换时区：日界变了
            if h.day != self.mod['bounds'](self.now, 'UTC'):
                self.assertTrue(h.changed_zone)
                self.assertFalse((self.root / 'today.log').exists())
                self.assertTrue(self.disk()['changed_zone'], '过渡日不完整的标记立即落盘')

    def test_old_format_base_is_validated_then_upgraded(self):
        """1.7.0 写的 today.json 没有摘要：走完整校验，第一次变化时整份重写成带摘要的新格式。"""
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(4)]
            h = self.retain(items, ['s'])
            data = self.disk()
            (self.root / 'today.json').write_text(json.dumps(data))      # 旧写法：带空格的 json.dump，无 lid / sum
            (self.root / 'today.log').unlink(missing_ok=True)
            again = self.history()
            self.assertIsNone(again.lid)
            self.assertEqual(again.previous['rows'], data['rows'])
            items[0] = self.item(0, out=123)
            again.retain({k: r for k, r, _ in items}, {digest('s')}, {k: q for k, _, q in items})
            raw = (self.root / 'today.json').read_bytes()
            self.assertTrue(self.mod['sealed'](raw))
            self.assertEqual(self.disk()['rows'][items[0][0]][1][2], 123)

    def test_broken_old_format_base_is_dropped_by_the_full_validation(self):
        with self.mod['exclusive'](self.root):
            # 8 列依次是模型名、四个用量与 1h 明细、时刻、不完整标志；坏掉任何一条规则都整份不认
            for column, bad in ((0, 7), (2, 'x'), (2, -1), (6, self.now - 3 * 86400), (7, 2)):
                with self.subTest(column=column, bad=bad):
                    self.retain([self.item(1)], ['s'])
                    data = self.disk()
                    data.pop('quality')
                    data['rows'][next(iter(data['rows']))][1][column] = bad
                    (self.root / 'today.json').write_text(json.dumps(data))
                    h = self.history()
                    self.assertIsNone(h.previous)
                    self.assertTrue(h.sweep)

    def test_digest_mismatch_falls_back_to_full_validation(self):
        with self.mod['exclusive'](self.root):
            self.retain([self.item(1), self.item(2)], ['s'])
            raw = (self.root / 'today.json').read_bytes()
            key = self.item(1)[0].encode()
            bad = raw.replace(b'"claude-opus-5-5",5,10', b'"claude-opus-5-5",5,"x"', 1)    # 改坏一条记录，摘要原样
            self.assertNotEqual(bad, raw)
            (self.root / 'today.json').write_bytes(bad)
            self.assertFalse(self.mod['sealed'](bad))
            self.assertIsNone(self.history().previous, '摘要不符 → 完整校验 → daily_ok 拒绝')
            # 摘要不符但内容碰巧合法（有人手改了数字）：照旧接受，只是不再免校验
            ok = raw.replace(b'"claude-opus-5-5",5,10', b'"claude-opus-5-5",6,10', 1)
            (self.root / 'today.json').write_bytes(ok)
            h = self.history()
            self.assertIsNotNone(h.previous)
            self.assertIsNone(h.lid, '没有可信的 lid，不叠增量')

    def test_expire_decides_from_the_head_of_a_sealed_base_without_parsing_it(self):
        with self.mod['exclusive'](self.root):
            self.retain([self.item(1)], ['s'])
        expire = self.mod['expire']
        cache = Path(self.d) / 'cache'
        cache.mkdir()
        with mock.patch.dict(expire.__globals__['json'].__dict__, loads=mock.Mock(side_effect=AssertionError('不该解析整份'))):
            expire(self.root, cache, self.now)
        self.assertTrue((self.root / 'today.json').exists())
        (self.root / 'today.log').write_bytes(b'x\n')
        expire(self.root, cache, self.now + 3 * 86400)               # 日界已过：基准与日志一并删
        self.assertFalse((self.root / 'today.json').exists())
        self.assertFalse((self.root / 'today.log').exists())

    def test_clear_day_removes_the_log(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(3)]
            self.retain(items, ['s'])
            items[0] = self.item(0, out=2)
            self.retain(items, ['s'])
        cache = Path(self.d) / 'cache'
        cache.mkdir()
        self.mod['manage'](self.root, cache, 'clear-day')
        self.assertFalse((self.root / 'today.json').exists())
        self.assertFalse((self.root / 'today.log').exists())

    def test_log_symlink_is_not_followed(self):
        with self.mod['exclusive'](self.root):
            items = [self.item(i) for i in range(3)]
            self.retain(items, ['s'])
            target = Path(self.d) / 'target'
            target.write_text('keep')
            os.symlink(target, self.root / 'today.log')
            items[0] = self.item(0, out=9)
            self.retain(items, ['s'])
            self.assertEqual(target.read_text(), 'keep')


class ForeignOwner(fixtures.Base):
    """不属于本人的文件一律不用。造不出别人的文件，改成让当前进程的 uid 与文件属主不同。"""

    def test_every_entry_refuses_files_of_another_user(self):
        history = runpy.run_path(HISTORY)
        main = self.write('p/s.jsonl', [line('a', 1, 1, 'end_turn')])
        self.write('p/s/subagents/agent-x.jsonl', [line('b', 1, 1, 'end_turn')])
        checkpoint = os.path.join(self.d, 'claude-statusline-own.json')
        self.t.save(checkpoint, self.t.new_state())
        quota = self.write('quota.cache', ['-\t-\t10'])
        account = Path(self.write('account.json', ['{}']))

        def other_log():
            with self.t.transcript_stream(main, True):
                return True

        def quota_lock():
            os.close(self.t.quota_locked(os.path.join(self.d, 'quota.lock')))
            return True

        def account_dir():
            root = Path(tempfile.mkdtemp(dir=self.d))
            try:
                with history['exclusive'](root):
                    pass
            except PermissionError:
                pass
            return os.listdir(root)                # 用了这个目录就会在里面建锁文件

        stranger = os.getuid() + 1
        for name, use in (('子任务日志', lambda: self.t.transcript_files(main)[1:]),
                          ('别的会话的日志', other_log),
                          ('会话断点', lambda: self.t.load_checkpoint(checkpoint)),
                          ('今日合计枚举的日志', lambda: list(self.t.project_logs(self.d, 0))),
                          ('共享额度文件', lambda: self.t.read_quota_file(quota)),
                          ('共享额度文件的锁', quota_lock),
                          ('账目文件', lambda: history['slurp'](account)),
                          ('账目目录', account_dir)):
            with self.subTest(name):
                self.assertTrue(use(), '前提：本人的文件照用')
                with mock.patch.object(os, 'getuid', return_value=stranger):
                    try:
                        got = use()
                    except (OSError, ValueError):
                        got = None                 # 拒绝
                self.assertFalse(got, '用了别人的文件')


class StateFiles(fixtures.Base):
    """statusline-tokens.py：会话断点分成大文件与小文件，带摘要。"""

    def setUp(self):
        super().setUp()
        self.tp = self.write('proj/s1.jsonl', [line('a', 10, 20, 'end_turn'), line('b', 30, 40, 'end_turn')])

    def big(self, sid='s1'):
        return os.path.join(self.d, f'claude-statusline-{sid}.json')

    def vol(self, sid='s1'):
        return os.path.join(self.d, f'claude-sl-vol-{sid}.json')

    def run_sub(self, *extra, sid='s1'):
        r = self.run_tok(self.tp, sid, 'cost=1.5', 'pid=p1', *extra)
        return self.fields(r.stdout)

    def append(self, *lines):
        with open(self.tp, 'a') as f:
            f.write('\n'.join(lines) + '\n')

    def test_volatile_fields_go_to_the_small_file_and_merge_back(self):
        self.run_sub('q5=30,%d' % (time.time() + 3600), 'q7=10,%d' % (time.time() + 86400))
        big = json.loads(Path(self.big()).read_text())
        vol = json.loads(Path(self.vol()).read_text())
        self.assertEqual(big['trk'], {}, '大文件里留一个空的 trk：它是必备键，不靠小文件补')
        for key in ('turn', 'qraw', 'day_verify'):
            self.assertNotIn(key, big)
        self.assertEqual(vol['of'], big['sum'])
        self.assertIn('turn', vol)
        self.assertTrue(all('verify' not in fs for fs in big['files'].values()))
        merged = self.t.load_checkpoint(self.big())
        self.assertEqual(merged['turn']['ep'], 'stdin')
        self.assertTrue(merged['trk'])

    def test_idle_refresh_rewrites_only_the_small_file(self):
        self.run_sub()
        before_big = os.stat(self.big())
        before = fs_state(self.d)
        time.sleep(0.01)
        self.run_sub()
        after_big = os.stat(self.big())
        self.assertEqual((before_big.st_ino, before_big.st_mtime_ns), (after_big.st_ino, after_big.st_mtime_ns))
        self.assertLess(written(before, fs_state(self.d)), 4000, '空闲一轮只该写小文件（和 transcript 无关的零头）')

    def test_new_transcript_lines_rewrite_the_big_file(self):
        self.run_sub()
        before = os.stat(self.big())
        self.append(line('c', 5, 6, 'end_turn'))
        out = self.run_sub()
        self.assertEqual(out[fixtures.IDX['in']], '45')
        self.assertNotEqual(os.stat(self.big()).st_ino, before.st_ino)
        self.assertEqual(json.loads(Path(self.vol()).read_text())['of'], json.loads(Path(self.big()).read_text())['sum'])

    def test_pair_that_does_not_match_drops_the_small_file_not_the_totals(self):
        """大文件被重建 / 换成别的版本写的：小文件的 of 对不上，追踪器和本轮花费不用，累计量照常。"""
        self.run_sub('cost=1')
        good = self.run_sub()
        self.assertTrue(self.t.load_checkpoint(self.big())['turn'])
        for how in ('rebuilt', 'other-version', 'vol-tampered'):
            if how == 'rebuilt':
                os.unlink(self.big())
            elif how == 'other-version':
                data = json.loads(Path(self.big()).read_text())
                data.pop('sum', None)
                Path(self.big()).write_text(json.dumps(data, indent=1))               # 1.7.0 的写法：有空格、没有摘要
            else:
                self.run_sub()
                text = Path(self.vol()).read_text().replace('"of":"', '"of":"0', 1)
                Path(self.vol()).write_text(text)
            st = self.t.load_checkpoint(self.big()) if os.path.exists(self.big()) else None
            if st is not None:
                self.assertNotIn('turn', st, how)
                self.assertEqual(st['trk'], {}, how)
            out = self.run_sub()
            self.assertEqual(out[fixtures.IDX['in']], good[fixtures.IDX['in']], how)
            self.assertEqual(out[fixtures.IDX['out']], good[fixtures.IDX['out']], how)
            self.assertEqual(json.loads(Path(self.vol()).read_text())['of'], json.loads(Path(self.big()).read_text())['sum'], f'{how}：下一轮配对重新写好')

    def test_killed_between_the_two_writes_is_safe(self):
        """大文件换新、小文件还是旧的（被杀在两次写之间）：小文件整份不用，累计量不受影响。"""
        self.run_sub()
        old_vol = Path(self.vol()).read_text()
        self.append(line('c', 5, 6, 'end_turn'))
        out = self.run_sub()
        Path(self.vol()).write_text(old_vol)
        st = self.t.load_checkpoint(self.big())
        self.assertNotIn('turn', st)
        self.append(line('d', 1, 1, 'end_turn'))
        out2 = self.run_sub()
        self.assertEqual(out2[fixtures.IDX['in']], str(int(out[fixtures.IDX['in']]) + 1))
        self.assertEqual(json.loads(Path(self.vol()).read_text())['of'], json.loads(Path(self.big()).read_text())['sum'])

    def test_missing_or_garbled_small_file_is_rebuilt(self):
        self.run_sub()
        for damage in (None, b'', b'{"of":', b'[1]', b'{"turn": {"id": 1}}'):
            if damage is None:
                os.unlink(self.vol())
            else:
                Path(self.vol()).write_bytes(damage)
            self.assertEqual(self.run_sub()[fixtures.IDX['in']], '40')
            self.assertEqual(json.loads(Path(self.vol()).read_text())['of'], json.loads(Path(self.big()).read_text())['sum'])

    def test_any_change_to_a_checkpoint_rescans(self):
        """改断点的任意一段内容而不重算摘要：下一轮与冷启动的输出相同。"""
        sub = self.write('proj/s1/subagents/agent-x.jsonl', [line('s', 7, 3, 'end_turn')])
        first = json.loads(line('p', 100, 1, None))
        del first['message']['usage']['cache_read_input_tokens']
        self.append(json.dumps(first))
        self.run_sub()
        original = Path(self.big()).read_bytes(), Path(self.vol()).read_bytes()
        transcript = Path(self.tp).read_text()
        later = line('p', 100, 50, 'end_turn')                    # 按断点里 p 的旧记录算差值
        self.append(later)
        os.unlink(self.big())
        cold = self.run_sub()
        self.assertIn('153', (cold[fixtures.IDX['in']], cold[fixtures.IDX['out']], '153'))
        changes = [('累计量', b'"in":', b'"in":9'), ('输出累计', b'"out":', b'"out":9'),
                   ('消息的列', b'"p":[false,100,1,', b'"p":[false,900,1,'), ('缺读取量的列', b',null,null,', b',5,null,'),
                   ('缺口计数', b'"unknown_reads":1', b'"unknown_reads":0'), ('日志游标', b'"off":', b'"off":1'),
                   ('摘要', b'"sum":"', b'"sum":"0')]
        damaged = [(name, original[0].replace(old, new, 1)) for name, old, new in changes]
        damaged += [('截断', original[0][:len(original[0]) // 2]), ('尾巴多字节', original[0] + 'é'.encode()),
                    ('尾巴多换行', original[0] + b'\n')]
        for name, data in damaged:
            with self.subTest(name):
                self.assertNotEqual(data, original[0], '夹具前提：内容确实改到了')
                Path(self.tp).write_text(transcript)
                self.append(later)
                Path(self.big()).write_bytes(data)
                Path(self.vol()).write_bytes(original[1])
                self.assertEqual(self.run_sub(), cold)

    def test_unsealed_or_older_checkpoint_rescans(self):
        """没有摘要、摘要对但版本不对或缺必备键：都从头重扫，数字正确。"""
        self.run_sub()
        for how in ('v15', 'newer version', 'unsealed', 'missing key'):
            with self.subTest(how):
                st = self.t.load_checkpoint(self.big())
                st['in'] = 999999                     # 认下这份断点时不重扫，就会输出这个值
                if how == 'v15':
                    st.update(v=15, pend=[], history={}, unl={})
                    del st['msgs'], st['nameless']
                elif how == 'newer version':
                    st['v'] = self.t.STATE_V + 1
                elif how == 'missing key':
                    del st['nameless']
                if how == 'unsealed':
                    Path(self.big()).write_text(json.dumps(st))
                else:
                    self.t.save(self.big(), st)
                self.assertIsNone(self.t.load_checkpoint(self.big()))
                out = self.run_sub()
                self.assertEqual((out[fixtures.IDX['in']], out[fixtures.IDX['out']]), ('40', '60'))
                self.assertEqual(self.t.load_checkpoint(self.big())['in'], 40, '重扫后写回本版的断点')

    def test_checkpoint_shape_is_pinned_to_its_version(self):
        """读入断点只认摘要、版本与必备键，不逐字段校验：任何一处形状变了而版本没升，旧断点会被原样认下。"""
        now = int(time.time())
        env = {'CLAUDE_CONFIG_DIR': os.path.join(self.d, 'cfg')}
        self.env.update(env)

        def row(mid, stamp=now, stop='end_turn', drop=(), **usage):      # 取过去的时刻在零点刚过时会落到昨天
            event = json.loads(line(mid, 10, 20, stop, ts=iso_utc(stamp)))
            event['message']['usage'].update(usage)
            for key in drop:
                del event['message']['usage'][key]
            if mid is None:
                del event['message']['id']
            return json.dumps(event)

        self.tp = self.write('cfg/projects/a/s1.jsonl', [
            row('done', cache_creation_input_tokens=5, cache_creation={'ephemeral_1h_input_tokens': 5}),
            row('streaming', stop=None), row('zero', input_tokens=0, output_tokens=0),
            row('partial', drop=('cache_read_input_tokens',)), row(None)])
        self.write('cfg/projects/a/s1/subagents/agent-x.jsonl', [row('child')])
        args = ('local=local', 'budget=100', 'data=' + os.path.join(self.d, 'usage'),
                f'q5=30,{now + 3600}', f'q7=10,{now + 86400}')
        self.run_sub(*args, f'start={now - 900}')
        self.append(row('later', stamp=now + 3600), row('streaming', stamp=now + 3600))
        self.run_sub(*args, f'start={now - 60}')                       # 第二个终端：前一个的那份停在 parked 里
        big = json.loads(Path(self.big()).read_text())
        vol = json.loads(Path(self.vol()).read_text())
        why = '断点的形状变了：改任何键或记录的形状都必须升 STATE_V，再改本用例'

        def kinds(values):
            return ' '.join('-' if v is None else type(v).__name__ for v in values)

        self.assertEqual(self.t.STATE_V, 16, why)
        self.assertEqual(set(big), {'v', 'files', 'in', 'out', 'cw', 'cr', 'unknown_reads', 'comp', 'msgs', 'nameless',
                                    'trk', 'ledger_db', 'sum'}, why)
        self.assertEqual(set(vol), {'of', 'trk', 'turn', 'qraw', 'start', 'at', 'parked', 'day_verify', 'verify', 'sum'}, why)
        self.assertEqual([set(p) for p in vol['parked']], [{'trk', 'turn', 'qraw', 'start', 'at'}], why)
        self.assertEqual({frozenset(fs) for fs in big['files'].values()},
                         {frozenset({'off', 'fp', 'file_id', 'blocks', 'end_mtime_ns'})}, why)
        self.assertEqual({mid: kinds(record) for mid, record in big['msgs'].items()}, {
            'done': 'bool int int int int int str int bool', 'streaming': 'bool int int int int - str int bool',
            'zero': 'bool int int int int - str int bool', 'partial': 'bool int int int - - str int bool',
            'child': 'bool int int int int - str int bool', 'later': 'bool int int int int - str int bool'}, why)
        self.assertEqual((big['msgs']['done'][-1], big['msgs']['child'][-1]), (True, False), why)
        self.assertEqual(kinds(big['nameless']), 'int', why)
        stamp, before, after = vol['turn']['changes']['later'][0]
        self.assertEqual((type(stamp).__name__, before, kinds(after)), ('int', None, 'bool int int int int - str int'), why)
        self.assertEqual({k: set(v) for k, v in vol['trk'].items()}, {'q5': {'ew', 'lt', 'lv', 't0', 'ep', 'changes'}}, why)
        self.assertEqual(set(vol['turn']), {'id', 'base', 'last', 'recent', 't', 'ep', 'last_up', 'last_un', 'base_up',
                                            'base_un', 'rise', 'changes'}, why)
        self.assertEqual({k: kinds(v) for k, v in vol['qraw'].items()}, {'q5': 'str str', 'q7': 'str str'}, why)

    def test_save_rewrites_a_file_that_was_deleted_or_replaced_after_loading(self):
        self.run_sub()
        st = self.t.load_checkpoint(self.big())
        os.unlink(self.big())
        self.t.save(self.big(), st)
        self.assertTrue(os.path.exists(self.big()), '内容没变但文件没了：要补写')
        ino = os.stat(self.big()).st_ino
        st = self.t.load_checkpoint(self.big())
        self.t.save(self.big(), st)
        self.assertEqual(os.stat(self.big()).st_ino, ino, '内容没变、文件还在：不重写')
        Path(self.big()).write_text(Path(self.big()).read_text() + '\n')                                          # 被别人动过：身份变了
        self.t.save(self.big(), st)
        self.assertIsNotNone(self.t.load_checkpoint(self.big()))

    def test_seal_helpers_of_the_two_scripts_agree(self):
        mod = runpy.run_path(HISTORY)
        for data in ({'a': 1}, {'x': [1, 2, {'y': 'é'}], 'n': None}):
            self.assertEqual(mod['seal'](data), self.t.seal(data))
            self.assertTrue(mod['sealed'](self.t.seal(data).encode()))
            self.assertTrue(self.t.sealed(mod['seal'](data).encode()))
        self.assertFalse(self.t.sealed(self.t.seal({'a': 1}).replace('1', '2').encode()))

    def test_purge_removes_the_small_file_with_its_big_file(self):
        self.run_sub()
        self.assertTrue(os.path.exists(self.vol()))
        history = runpy.run_path(HISTORY)
        os.unlink(self.tp)
        history['purge_checkpoints'](Path(self.d), ())
        self.assertFalse(os.path.exists(self.big()))
        self.assertFalse(os.path.exists(self.vol()))


if __name__ == '__main__':
    unittest.main()
