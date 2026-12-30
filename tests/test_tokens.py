"""statusline-tokens.py 单元测试：计数去重、追踪器、节奏分级、花费限额、中转站对账。"""
import atexit
import contextlib
from decimal import Decimal
import fcntl
import importlib.util
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from _util import DISPLAY, FIELDS, IDX, RENDERER_FACTS, REPO, SRC, iso_utc

PATH = os.path.join(SRC, 'statusline-tokens.py')
# 用例看到的家目录，里面没有 ~/.claude。整个进程共用一个，不建在用例自己的目录里：苹果自带的 python 把字节码
# 缓存写在 HOME 下，每条用例换一个就次次重新编译，还会让核对目录内容的用例看到多出来的目录。
HOME = tempfile.mkdtemp(prefix='ccpills-home-')
atexit.register(shutil.rmtree, HOME, ignore_errors=True)


def load():
    spec = importlib.util.spec_from_file_location('sltokens', PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def line(mid, inp, out, stop, ts='2026-10-28T06:00:00Z', extra=None):
    m = {'id': mid, 'model': 'claude-opus-5-5', 'stop_reason': stop,
         'usage': {'input_tokens': inp, 'output_tokens': out,
                   'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0}}
    if extra:
        m['content'] = [extra]
    return json.dumps({'type': 'assistant', 'timestamp': ts, 'message': m})


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-tok-')
        # 子进程与进程内的调用都不读运行者的 ~/.claude 与 CC Switch 账本
        isolated = mock.patch.dict(os.environ, HOME=HOME)
        isolated.start()
        self.addCleanup(isolated.stop)
        os.environ.pop('CLAUDE_CONFIG_DIR', None)
        self.env = dict(os.environ, CLAUDE_SL_TMP=self.d)
        self.t = load()
        self.t.TMP = self.d
        # 用例按「今天」造数据，中途跨过本地零点就对不上：离零点不足 5 秒时先等过去
        left = self.t.day_bounds(time.time())[1] - time.time()
        if left < 5:
            time.sleep(left + 0.1)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def run_tok(self, tp, sid, *args):
        return subprocess.run([sys.executable, PATH, tp, sid, *args], capture_output=True, text=True, env=self.env, timeout=60)

    def fields(self, stdout):
        """「键=值」输出 → 按 FIELDS 排好的列表（没输出的键记 '-'）；整体无输出返回 []。"""
        if not stdout.strip():
            return []
        kv = dict(l.split('=', 1) for l in stdout.splitlines())
        self.assertEqual(set(kv) - set(FIELDS), {'TOK', 'tp'}, '输出了 FIELDS 之外的键，或缺格式版本行 / tp 行')
        return [kv.get(k, '-') for k in FIELDS]

    def state(self, sid):
        """会话断点：大文件与每轮都变的小文件（claude-sl-vol-*）合并后的内容。"""
        return dict(self.t.load_checkpoint(os.path.join(self.d, f'claude-statusline-{sid}.json')))

    def put_state(self, sid, st):
        """把改过的断点按本程序的写法存回去（带摘要，下一轮会认）。"""
        self.t.save(os.path.join(self.d, f'claude-statusline-{sid}.json'), st)

    def write(self, name, lines):
        p = os.path.join(self.d, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write('\n'.join(lines) + '\n')
        return p


class Counting(Base):
    def test_relative_transcript_checkpoint_identifies_the_source_directory(self):
        first = self.write('first/log.jsonl', [line('a', 10, 20, 'end_turn')])
        second = self.write('second/log.jsonl', [line('b', 30, 40, 'end_turn')])
        for path, expected in ((first, ('10', '20')), (second, ('30', '40'))):
            r = subprocess.run([sys.executable, PATH, 'log.jsonl', 'relative'], cwd=os.path.dirname(path),
                               env=self.env, capture_output=True, text=True, check=True, timeout=60)
            out = self.fields(r.stdout)
            self.assertEqual((out[IDX['in']], out[IDX['out']]), expected)
            recorded = self.state('relative')['files']
            self.assertEqual(list(recorded), [os.path.realpath(path)])
            self.assertIn('tp=' + os.path.realpath(path), r.stdout.splitlines())

    def test_changed_main_transcript_excludes_previous_existing_file(self):
        first = self.write('first.jsonl', [line('a', 1, 2, None)])
        second = self.write('second.jsonl', [line('b', 3, 4, None)])
        self.run_tok(first, 'moved')
        out = self.fields(self.run_tok(second, 'moved').stdout)
        self.assertEqual(out[IDX['in']], '3')
        self.assertEqual(set(self.state('moved')['files']), {second})

    def test_replaced_transcript_with_identical_size_and_tail(self):
        tp = self.write('session.jsonl', [line('a', 10, 20, 'end_turn')])
        replacement = self.write('replacement.jsonl', [line('a', 90, 80, 'end_turn')])
        size = os.path.getsize(tp)
        self.assertEqual(size, os.path.getsize(replacement))
        self.assertEqual(self.t.tail_fp(tp, size), self.t.tail_fp(replacement, size))
        self.assertEqual(self.fields(self.run_tok(tp, 'replace').stdout)[IDX['in']], '10')
        os.replace(replacement, tp)
        out = self.fields(self.run_tok(tp, 'replace').stdout)
        self.assertEqual((out[IDX['in']], out[IDX['out']]), ('90', '80'))

    def test_same_size_in_place_edit_before_fingerprint(self):
        tp = self.write('edit.jsonl', [line('a', 10, 20, 'end_turn')])
        self.assertEqual(self.fields(self.run_tok(tp, 'edit').stdout)[IDX['in']], '10')
        old = os.stat(tp)
        self.write('edit.jsonl', [line('a', 90, 80, 'end_turn')])
        os.utime(tp, ns=(old.st_atime_ns, old.st_mtime_ns + 1_000_000_000))
        out = self.fields(self.run_tok(tp, 'edit').stdout)
        self.assertEqual((out[IDX['in']], out[IDX['out']]), ('90', '80'))

    def test_replaced_transcript_with_identical_size_tail_and_mtime(self):
        """等长、同尾、连 mtime 也相同的替换，只有设备号 + inode 认得出（约束 6）。"""
        tp = self.write('same.jsonl', [line('a', 10, 20, 'end_turn')])
        replacement = self.write('same-new.jsonl', [line('a', 90, 80, 'end_turn')])
        size = os.path.getsize(tp)
        self.assertEqual(size, os.path.getsize(replacement))
        self.assertEqual(self.t.tail_fp(tp, size), self.t.tail_fp(replacement, size))
        self.assertEqual(self.fields(self.run_tok(tp, 'same').stdout)[IDX['in']], '10')
        old = os.stat(tp)
        os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
        os.replace(replacement, tp)
        new = os.stat(tp)
        self.assertEqual(new.st_mtime_ns, old.st_mtime_ns, '夹具前提：替换前后 mtime 一致')
        self.assertNotEqual(new.st_ino, old.st_ino, '夹具前提：替换后是另一个 inode')
        out = self.fields(self.run_tok(tp, 'same').stdout)
        self.assertEqual((out[IDX['in']], out[IDX['out']]), ('90', '80'))

    def test_dedup_stop_reason_then_larger_output(self):
        tp = self.write('a.jsonl', [line('m1', 10, 5, None), line('m1', 10, 300, 'end_turn'),
                                    line('m1', 10, 100, None), line('m2', 20, 40, 'end_turn')])
        out = self.fields(self.run_tok(tp, 'c1').stdout)
        self.assertEqual([out[IDX['in']], out[IDX['out']]], ['30', '340'])

    def test_malformed_lines_do_not_stall_counting(self):
        """形状不对的行只当没有：不能让异常在游标落盘前抛出——那样每轮都从同一片重读、
        再死一次，该会话的统计永久停更（外层兜底把异常吞掉，表面看不出）。"""
        bad_tok = json.dumps({'type': 'assistant', 'message': {
            'id': 'mbad', 'usage': {'input_tokens': '7', 'output_tokens': 1}}})
        tp = self.write('mal.jsonl', [
            '"compact_boundary"',                                   # 合法 JSON，但不是对象
            bad_tok,                                                # token 数是字符串
            line('minf', 1, 1, 'end_turn').replace('"input_tokens": 1', '"input_tokens": 1e400'),
            json.dumps({'type': 'assistant', 'message': {'id': ['x'], 'usage': {'input_tokens': 3}}}),
            line('mneg', -4, 2, 'end_turn'),                        # 负数
            line('m2', 20, 40, 'end_turn')])
        for _ in range(2):
            out = self.fields(self.run_tok(tp, 'mal').stdout)
            self.assertTrue(out, '一行形状不对就让整个会话不出数')
        self.assertEqual([out[IDX['in']], out[IDX['out']]], ['23', '44'])   # 3 + 20；形状不对的值按 0

    def test_token_counts_from_two_to_the_53_count_as_unreported(self):
        """token 数 ≥ 2^53 按没有上报处理（累计里只剩正常值），2^53 − 1 照收（累计大到不显示）。
        没有上界时 10^400 这样的合法 JSON 整数让 fmt 的除法抛 OverflowError，该会话以后永久不出数。"""
        for i, (count, shown) in enumerate(((10 ** 400, '20'), (2 ** 53, '20'), (2 ** 53 - 1, '-'))):
            with self.subTest(row=i):
                tp = self.write(f'huge{i}.jsonl', [line('mhuge', count, 0, 'end_turn'),
                                                   line('m2', 20, 40, 'end_turn')])
                for _ in range(2):                    # 第二次走已落盘的状态
                    out = self.fields(self.run_tok(tp, f'huge{i}').stdout)
                    self.assertTrue(out, '超大整数让整个会话不出数')
                    self.assertEqual([out[IDX['in']], out[IDX['out']]], [shown, '40'])

    def test_unforeseen_extraction_error_drops_only_that_line(self):
        """字段守卫之外的意外（将来新加字段漏了守卫）只丢那一行：不能让异常逃出 scan_chunk，
        也不能留下改了一半的状态。用会抛异常的 nonneg / parse_ts 模拟漏掉的守卫。"""
        ts = '2026-10-28T06:00:00Z'
        tp = self.write('ux.jsonl', [line('m1', 7777, 1, 'end_turn', ts=ts), line('m2', 20, 40, 'end_turn', ts=ts),
                                     line('m3', 5, 5, 'end_turn', ts='boom')])
        orig_nn, orig_ts = self.t.nonneg, self.t.parse_ts

        def nn(v, default=0):
            if v == 7777:
                raise ValueError(v)
            return orig_nn(v, default)

        def pts(s):
            if s == 'boom':
                raise ValueError(s)
            return orig_ts(s)
        self.t.nonneg, self.t.parse_ts = nn, pts
        try:
            for priced in (False, True):
                st = self.t.new_state()
                fs = {'off': 0, 'fp': 0}
                self.t.scan_chunk(tp, fs, st, True, priced)
                self.assertEqual(fs['off'], os.path.getsize(tp), '被丢的行也要推进游标')
                # 中转站模式下 m3 的时间戳也要取，所以只有它被丢；普通模式只丢 m1
                self.assertEqual([u.mid for u in st.messages()], ['m2'] if priced else ['m2', 'm3'],
                                 '被丢的行不能留在状态里')
                self.assertEqual((st['in'], st['out']), (20, 40) if priced else (25, 45), priced)
        finally:
            self.t.nonneg, self.t.parse_ts = orig_nn, orig_ts

    def test_zero_usage_message_is_not_priced(self):
        """零用量的合成消息（usage 全 0）没有任何花费可算：查不到价也不记未计价，消息数照记。"""
        zero = json.loads(line('m0', 0, 0, 'end_turn', ts=iso_utc(int(time.time()))))
        zero['message']['model'] = 'mystery-9'
        tp = self.write('z0.jsonl', [json.dumps(zero), line('m1', 10, 1, 'end_turn', ts=zero['timestamp'])])
        out = self.run_tok(tp, 'z0', 'local=local', 'data=' + os.path.join(self.d, 'usage'))
        kv = dict(l.split('=', 1) for l in out.stdout.splitlines())
        self.assertEqual((kv['runpriced'], kv['msgs'], kv['in']), ('0', '2', '10'))
        db = Relay.make_db(self, int(time.time()))             # 中转站模式同样不拿它对账、估价
        only = self.write('z1.jsonl', [json.dumps(zero)])
        out = self.fields(self.run_tok(only, 'r1', f'relay={db}').stdout)
        self.assertEqual((out[IDX['runpriced']], out[IDX['rest']]), ('0', 'ledger'))

    def test_completed_block_beats_a_larger_interim_one(self):
        tp = self.write('done.jsonl', [line('m', 10, 300, None), line('m', 20, 100, 'end_turn'),
                                       line('m', 30, 900, None)])
        out = self.fields(self.run_tok(tp, 'done').stdout)
        self.assertEqual((out[IDX['in']], out[IDX['out']]), ('20', '100'))

    def test_compact_counts_main_conversation_only(self):
        """compact 次数只算主对话、非 sidechain：主文件里 isSidechain=true 的行与 subagent 文件
        里的 compact 都属于另一个上下文，算进来会虚报主对话被压缩的次数。"""
        side = json.dumps({'type': 'system', 'subtype': 'compact_boundary', 'isSidechain': True})
        tp = self.write('cp.jsonl', [line('m1', 10, 1, 'end_turn'),
                                     json.dumps({'type': 'system', 'subtype': 'compact_boundary'}),
                                     side])
        self.write('cp/subagents/agent-x.jsonl', [
            line('s1', 1, 1, 'end_turn'),
            json.dumps({'type': 'system', 'subtype': 'compact_boundary'})])
        out = self.fields(self.run_tok(tp, 'cp').stdout)
        self.assertEqual(out[IDX['comp']], '1', 'sidechain / subagent 的 compact 被计入了主对话')

    def test_line_longer_than_chunk_does_not_stall_cursor(self):
        """单行超过一整片时跳过着读、仍要推进游标：不推进就永远读回同一片，该文件后面
        的行再也读不到（每轮刷新都卡在这里，会话永久停更）。"""
        good = line('m2', 20, 40, 'end_turn')
        # 超长坏行的尾部恰好是完整 JSON；从分片边界恢复不能把它误当独立消息。
        tp = self.write('big.jsonl', ['x' * 1000 + line('bogus', 777, 888, 'end_turn'), good])
        self.assertLess(len(good), 500, '夹具前提：普通行短于一片，才能被正常读到')
        self.t.MAX_CHUNK = 500
        st, fs = self.t.new_state(), {'off': 0, 'fp': 0}
        for _ in range(10):
            if self.t.scan_chunk(tp, fs, st, True, False):
                break
        self.assertGreater(fs['off'], 0, '超长行所在的那一片被反复重读，游标没有前进')
        self.assertEqual(fs['off'], os.path.getsize(tp))
        self.assertEqual((st['in'], st['out']), (20, 40), '超长行之后的行没有被计入')

    def test_compact_substring_does_not_drop_usage(self):
        tp = self.write('b.jsonl', [
            line('m1', 10, 300, 'tool_use', extra={'type': 'tool_use', 'name': 'Grep',
                                                   'input': {'pattern': 'compact_boundary'}}),
            json.dumps({'type': 'system', 'subtype': 'compact_boundary'})])
        out = self.fields(self.run_tok(tp, 'c2').stdout)
        self.assertEqual((out[IDX['in']], out[IDX['out']], out[IDX['comp']]), ('10', '300', '1'))

    def test_deleted_subagent_triggers_rescan(self):
        tp = self.write('c.jsonl', [line('m1', 10, 5, 'end_turn')])
        sub = self.write('c/subagents/agent-x.jsonl', [line('s1', 7, 3, 'end_turn')])
        o = self.fields(self.run_tok(tp, 'c3').stdout)
        self.assertEqual([o[IDX['in']], o[IDX['out']]], ['17', '8'])
        os.remove(sub)
        r = self.run_tok(tp, 'c3')
        o = self.fields(r.stdout)
        self.assertEqual([o[IDX['in']], o[IDX['out']]], ['10', '5'])
        self.assertEqual(r.stderr, '')

    def test_subagents_found_under_glob_metacharacters(self):
        """transcript 路径里有 [ ] * ?（如 CLAUDE_CONFIG_DIR=~/claude[1]）时 subagent 照样计入：
        路径要先转义再拼 glob 模式，否则 [1] 被当成字符类，只匹配到别处。"""
        tp = self.write('cfg[1]*?/g.jsonl', [line('m1', 10, 5, 'end_turn')])
        self.write('cfg[1]*?/g/subagents/agent-x.jsonl', [line('s1', 7, 3, 'end_turn')])
        self.write('cfg[1]*?/g/subagents/workflows/w1/agent-y.jsonl', [line('s2', 1, 1, 'end_turn')])
        o = self.fields(self.run_tok(tp, 'cg').stdout)
        self.assertEqual([o[IDX['in']], o[IDX['out']], o[IDX['msgs']]], ['18', '9', '3'])

    def test_unopenable_subagent_path_is_skipped(self):
        """glob 列出的断链 / 名为 *.jsonl 的目录 / 无权读的文件打不开：不能让整轮中止、
        游标不落盘——那样每轮都死在同一处，该会话永久不出数。"""
        if os.getuid() == 0:
            self.skipTest('root 读得了 0 权限文件')
        tp = self.write('u.jsonl', [line('m1', 10, 5, 'end_turn')])
        self.write('u/subagents/agent-a.jsonl', [line('s1', 7, 3, 'end_turn')])
        os.symlink('/nonexistent', os.path.join(self.d, 'u/subagents/agent-b.jsonl'))
        os.makedirs(os.path.join(self.d, 'u/subagents/agent-c.jsonl'))
        locked = self.write('u/subagents/agent-d.jsonl', [line('s2', 1, 1, 'end_turn')])
        os.chmod(locked, 0)
        try:
            for _ in range(2):
                r = self.run_tok(tp, 'un')
                o = self.fields(r.stdout)
                self.assertTrue(o, r.stderr)
                self.assertEqual([o[IDX['in']], o[IDX['out']]], ['17', '8'])
        finally:
            os.chmod(locked, 0o600)

    def test_symlinked_subagent_log_is_not_counted(self):
        """子任务日志只认本人的普通文件：指向外部 JSONL 的符号链接不计入会话合计。"""
        tp = self.write('s.jsonl', [line('m1', 10, 5, 'end_turn')])
        outside = self.write('outside.jsonl', [line('x1', 100, 100, 'end_turn')])
        os.makedirs(os.path.join(self.d, 's/subagents'), exist_ok=True)
        os.symlink(outside, os.path.join(self.d, 's/subagents/agent-link.jsonl'))
        o = self.fields(self.run_tok(tp, 'sym').stdout)
        self.assertEqual([o[IDX['in']], o[IDX['out']]], ['10', '5'])

    def test_symlinked_session_directory_does_not_import_other_profile_subtasks(self):
        tp = self.write('profile-a/projects/p/d.jsonl', [line('main', 10, 5, 'end_turn')])
        outside = self.write('profile-b/projects/p/b/subagents/agent-x.jsonl',
                             [line('foreign', 100, 100, 'end_turn')])
        os.symlink(os.path.dirname(os.path.dirname(outside)), tp.removesuffix('.jsonl'))
        out = self.fields(self.run_tok(tp, 'sym-session').stdout)
        self.assertEqual([out[IDX['in']], out[IDX['out']], out[IDX['msgs']]], ['10', '5', '1'])

    def test_symlinked_subagent_directory_is_not_followed(self):
        """subagents / workflows 目录本身是符号链接时与今日合计同口径：整棵不计入。"""
        tp = self.write('d.jsonl', [line('m1', 10, 5, 'end_turn')])
        outside = self.write('outside-dir/agent-x.jsonl', [line('x1', 100, 100, 'end_turn')])
        os.makedirs(os.path.join(self.d, 'd'), exist_ok=True)
        os.symlink(os.path.dirname(outside), os.path.join(self.d, 'd/subagents'))
        o = self.fields(self.run_tok(tp, 'symdir').stdout)
        self.assertEqual([o[IDX['in']], o[IDX['out']]], ['10', '5'])

    def test_output_is_versioned_key_value_lines(self):
        """首行是调用方传入的格式版本（版本号只在 bash 一处维护），其后每行「键=值」；
        拿不到的读数整行不写，不用占位符。"""
        tp = self.write('d.jsonl', [line('m1', 1, 1, 'end_turn')])
        out = self.run_tok(tp, 'c4', 'fmt=7').stdout.splitlines()
        self.assertEqual(out[0], 'TOK=7')
        kv = dict(l.split('=', 1) for l in out[1:])
        self.assertEqual((kv['in'], kv['out'], kv['msgs']), ('1', '1', '1'))
        # tp 只给诊断：主 transcript 路径，用来判断已陈旧的缓存属于活跃会话还是已结束的会话
        self.assertEqual(kv.pop('tp'), tp)
        self.assertLessEqual(set(kv), set(FIELDS))
        self.assertNotIn('-', kv.values())
        self.assertNotIn('q5lv', kv, '没给 5h 额度却输出了等级')

    def test_message_count_by_id_changes(self):
        """同一 id 的多行只计一次；id 连续变化逐个计；subagent 也计入。"""
        tp = self.write('m.jsonl', [line('a', 10, 1, None), line('a', 10, 2, None),
                                    line('a', 10, 5, 'end_turn'), line('b', 10, 1, 'end_turn'),
                                    line('c', 10, 1, 'end_turn')])
        self.write('m/subagents/agent-1.jsonl', [line('s1', 1, 1, 'end_turn')])
        out = self.fields(self.run_tok(tp, 'c7').stdout)
        self.assertEqual(out[IDX['msgs']], '4', '主对话 3 条（a 的三行只算一次）+ subagent 1 条')

    def test_time_budget_shared_across_files(self):
        """一次刷新的扫描预算由所有日志共用：这一轮扫不完的下一轮接着扫，追平之前不出数。"""
        tp = self.write('e.jsonl', [line('m0', 1, 1, 'end_turn')])
        for i in range(1, 6):
            self.write(f'e/subagents/agent-{i}.jsonl', [line(f'm{i}', 1, 1, 'end_turn')])
        clock, scanned, scan = [0], [], self.t.scan_chunk

        def slow(path, *args):
            clock[0] += 0.4 * self.t.TIME_BUDGET            # 每片耗掉四成预算：一轮够扫三片
            scanned.append(path)
            return scan(path, *args)

        with mock.patch.object(self.t.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(self.t, 'scan_chunk', side_effect=slow), \
                mock.patch.object(self.t, 'emit') as emit, mock.patch.object(sys, 'argv', ['x', tp, 'c5']):
            self.t.main()
            self.assertEqual(len(scanned), 3)
            emit.assert_not_called()
            self.t.main()
        self.assertEqual((len(scanned), len(set(scanned))), (6, 6))
        self.assertIn('in=6', emit.call_args.args[0])

    def test_fifo_checkpoint_is_replaced_without_blocking(self):
        tp = self.write('fifo.jsonl', [line('m1', 10, 1, 'end_turn')])
        os.mkfifo(os.path.join(self.d, 'claude-statusline-fifo.json'))
        out = self.fields(self.run_tok(tp, 'fifo').stdout)
        self.assertEqual(out[IDX['in']], '10')
        self.assertEqual(self.state('fifo')['files'][tp]['off'], os.path.getsize(tp))

    def test_state_symlink_is_not_followed(self):
        """约束 9：状态文件按不可信磁盘数据对待，用 O_NOFOLLOW 打开。链接指向一份「看起来
        合法」的状态时绝不能读——否则紧跟链接就会把别人写好的累计数（这里是 777777）
        当成自己的会话统计显示出来。"""
        tp = self.write('sl.jsonl', [line('m1', 10, 5, 'end_turn')])
        self.run_tok(tp, 'src')
        decoy = self.state('src')
        decoy.update({'in': 777777, 'out': 888888})
        real = os.path.join(self.d, 'decoy.json')
        self.t.save(real, decoy)                      # 摘要、版本与指纹都对：只靠 O_NOFOLLOW 才拦得住
        shutil.copy(real, os.path.join(self.d, 'claude-statusline-copy.json'))
        self.assertEqual(self.fields(self.run_tok(tp, 'copy').stdout)[IDX['in']], '778k', '前提：不经链接时会认下')
        os.symlink(real, os.path.join(self.d, 'claude-statusline-sym.json'))
        out = self.fields(self.run_tok(tp, 'sym').stdout)
        self.assertEqual((out[IDX['in']], out[IDX['out']]), ('10', '5'), '跟随了符号链接的状态文件')

    def test_long_session_id_resumes_from_its_checkpoint(self):
        """走摘要文件名的长 sid 要把完整 sid 存进断点：读回时按它核对归属，没存就每轮都对不上，
        整体重扫、追踪器与本轮花费的记录清空。"""
        sid = 'a' * 200
        tp = self.write('long.jsonl', [line('a', 10, 5, 'end_turn')])
        r = self.run_tok(tp, sid, 'cost=10')
        self.assertIn('sid=' + sid, r.stdout.splitlines())
        key = self.t.session_key(sid)
        self.assertTrue(key.startswith('_h'), '夹具前提：200 字符的 sid 走摘要文件名')
        first = self.state(key)
        self.assertEqual(first.get('sid'), sid)
        self.run_tok(tp, sid, 'cost=11')
        self.assertEqual(self.state(key)['turn']['base'], first['turn']['base'],
                         '第二轮没有沿用断点，本轮花费的记录被清空')

    def test_hashed_checkpoint_of_another_session_is_discarded(self):
        """摘要文件名可能相撞：断点里的 sid 不是本会话时不能认，否则显示的是别的会话的累计数。"""
        sid = 'b' * 200
        tp = self.write('other.jsonl', [line('a', 10, 5, 'end_turn')])
        self.run_tok(tp, sid)
        key = self.t.session_key(sid)
        st = self.state(key)
        st['sid'] = 'c' * 200
        st['in'] = 999999                     # 认下这份断点时不重扫，就会输出这个值
        self.put_state(key, st)
        kv = dict(l.split('=', 1) for l in self.run_tok(tp, sid).stdout.splitlines())
        self.assertEqual((kv.get('in'), kv.get('sid')), ('10', sid))

    def test_blank_or_control_character_session_id_is_refused(self):
        """空 sid 与带控制字符（含 C1 段的 U+0085）的 sid 不出数、不落盘。"""
        tp = self.write('ctl.jsonl', [line('a', 10, 5, 'end_turn')])
        for sid in ('', 'x\u0085y', 'a\tb', 'a\x7fb'):
            with self.subTest(sid=sid):
                self.assertEqual(self.run_tok(tp, sid).stdout, '')
        self.assertEqual(os.listdir(self.d), ['ctl.jsonl'], '被拒绝的 sid 仍写出了状态文件')

    def test_session_key_length_boundaries(self):
        """原样使用到 180 字符为止；其余按 UTF-8 字节数，89 字节以内十六进制展开（正好 180 字符），
        再长改用摘要。两个界限与渲染器共用，差一位两边就各读各的文件。"""
        key = self.t.session_key
        self.assertEqual(key('a' * 180), 'a' * 180)
        self.assertRegex(key('a' * 181), r'^_h[0-9a-f]{16}-181$')
        self.assertEqual(key('A' * 89), '_x' + '41' * 89)
        self.assertRegex(key('A' * 90), r'^_h[0-9a-f]{16}-90$')
        self.assertEqual(key('é' * 44 + 'A'), '_x' + 'c3a9' * 44 + '41')
        self.assertRegex(key('é' * 45), r'^_h[0-9a-f]{16}-90$')


class Incremental(Base):
    """跨调用的增量扫描：游标续读、半行保留、去重记录持久化、原地改写重扫、被杀只丢一片。"""

    def io(self, tp, sid):
        o = self.fields(self.run_tok(tp, sid).stdout)
        return [o[IDX['in']], o[IDX['out']], o[IDX['msgs']]]

    def test_appended_lines_are_counted_once(self):
        tp = self.write('i1.jsonl', [line('a', 10, 5, 'end_turn'), line('b', 20, 7, 'end_turn')])
        self.assertEqual(self.io(tp, 'i1'), ['30', '12', '2'])
        with open(tp, 'a') as f:
            f.write(line('c', 100, 1, 'end_turn') + '\n')
        self.assertEqual(self.io(tp, 'i1'), ['130', '13', '3'], '追加的行没计入，或旧行被重复计')
        self.assertEqual(self.state('i1')['files'][tp]['off'], os.path.getsize(tp))

    def test_partial_last_line_waits_for_newline(self):
        """写到一半的行留给下次：既不能丢，也不能在补全后被跳过。"""
        tp = self.write('i2.jsonl', [line('a', 10, 5, 'end_turn')])
        rest = line('b', 20, 7, 'end_turn')
        with open(tp, 'a') as f:
            f.write(rest[:40])
        self.assertEqual(self.io(tp, 'i2'), ['10', '5', '1'])
        with open(tp, 'a') as f:
            f.write(rest[40:] + '\n')
        self.assertEqual(self.io(tp, 'i2'), ['30', '12', '2'])

    def test_dedup_survives_across_invocations(self):
        """同一 message.id 的修正行出现在下一次调用里：靠持久化的逐条记录按差值修正，不重复累计。"""
        tp = self.write('i3.jsonl', [line('a', 10, 5, None)])
        self.assertEqual(self.io(tp, 'i3'), ['10', '5', '1'])
        with open(tp, 'a') as f:
            f.write(line('a', 10, 300, 'end_turn') + '\n')
        self.assertEqual(self.io(tp, 'i3'), ['10', '300', '1'])

    def test_in_place_rewrite_triggers_rescan(self):
        """文件没变短但内容被原地改写（尾部指纹不符）：整体重扫，而不是从旧游标接着读。"""
        tp = self.write('i4.jsonl', [line('a', 10, 5, 'end_turn'), line('b', 20, 7, 'end_turn')])
        self.assertEqual(self.io(tp, 'i4'), ['30', '12', '2'])
        size = os.path.getsize(tp)
        # 指纹只看游标前 FP_BYTES 字节，所以改写要落在末行尾部（真实 transcript 的行尾是 uuid / 时间戳）
        last = line('b', 88, 7, 'end_turn').replace('"cache_read_input_tokens": 0', '"cache_read_input_tokens": 9')
        self.write('i4.jsonl', [line('a', 77, 5, 'end_turn'), last])
        self.assertEqual(os.path.getsize(tp), size, '夹具前提：改写前后等长，只有指纹能发现')
        self.assertEqual(self.io(tp, 'i4'), ['174', '12', '2'])

    def test_large_log_edited_just_before_the_cursor_is_rescanned_at_once(self):
        """超过一个校验区块（256 KB）的日志每轮只轮换核对一块；已读末尾附近被原地改写、同时又有追加时，
        当轮就要靠末尾指纹发现并整份重扫。"""
        head = [line('a', 10, 5, 'end_turn'), ' ' * 300000]
        tp = self.write('i6.jsonl', head + [line('b', 20, 7, 'end_turn')])
        self.assertEqual(self.io(tp, 'i6'), ['30', '12', '2'])
        edited = line('b', 20, 7, 'end_turn').replace('"cache_read_input_tokens": 0', '"cache_read_input_tokens": 9')
        self.write('i6.jsonl', head + [edited, line('c', 100, 1, 'end_turn')])      # 同一个 inode，b 那行等长
        self.assertEqual(self.io(tp, 'i6'), ['139', '13', '3'])

    def test_progress_is_saved_after_each_chunk(self):
        """约束 1：每片之后落盘。读到第 3 片时被杀，前两片的进度必须已经在状态文件里。"""
        rows = [line(f'm{i}', 10, 1, 'end_turn') for i in range(9)]
        tp = self.write('i5.jsonl', rows)
        self.t.MAX_CHUNK = (len(rows[0]) + 1) * 3            # 每片正好 3 行
        orig, n = self.t.scan_chunk, [0]

        def killed(*a, **k):
            n[0] += 1
            if n[0] == 3:
                raise KeyboardInterrupt
            return orig(*a, **k)
        self.t.scan_chunk = killed
        sys.argv = ['x', tp, 'i5']
        with self.assertRaises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            self.t.main()
        st = self.state('i5')
        self.assertEqual(st['files'][tp]['off'], self.t.MAX_CHUNK * 2, '前两片的进度没有落盘')
        self.assertEqual(st['in'], 60)
        self.assertEqual(self.io(tp, 'i5'), ['90', '9', '9'], '从断点续读后总量不对')

    def test_idle_call_with_many_files_still_outputs(self):
        """已追平的文件不落盘。否则每个文件写一遍整份状态，文件一多就把 1 s 预算耗光：
        排在后面的文件永远轮不到、永远不出数（实测约 75 个文件即触发）。"""
        tp = self.write('many.jsonl', [line('m', 10, 1, 'end_turn')])
        for i in range(30):
            self.write(f'many/subagents/agent-{i:02d}.jsonl', [line(f's{i}', 1, 1, 'end_turn')])
        self.assertEqual(self.io(tp, 'many')[2], '31')
        orig, n = self.t.save, [0]

        def slow(*a, **k):                                  # 模拟大状态文件的序列化成本
            n[0] += 1
            time.sleep(0.05)
            return orig(*a, **k)
        self.t.save = slow

        def unexpected_read(*args):
            self.fail('已追平的文件不应重读数据块')

        self.t.scan_chunk = unexpected_read
        sys.argv = ['x', tp, 'many']
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.t.main()
        self.assertEqual(len(self.fields(buf.getvalue())), len(FIELDS), '文件一多就不出数')
        self.assertLessEqual(n[0], 1, '没有新内容却反复落盘')

    def test_append_keeps_trackers(self):
        """追加只续读：文件变长后 mtime 必然与断点记下的不同，这不是替换，追踪器要保留。"""
        tp = self.write('keep.jsonl', [line('a', 10, 5, 'end_turn')])
        self.run_tok(tp, 'keep', 'cost=10')
        base = self.state('keep')['turn']['base']
        old = os.stat(tp)
        with open(tp, 'a') as f:
            f.write(line('b', 20, 7, 'end_turn') + '\n')
        os.utime(tp, ns=(old.st_atime_ns, old.st_mtime_ns + 1_000_000_000))
        out = self.fields(self.run_tok(tp, 'keep', 'cost=11').stdout)
        self.assertEqual([out[IDX['in']], out[IDX['out']]], ['30', '12'])
        self.assertEqual(self.state('keep')['turn']['base'], base, '追加一行就整体重扫，本轮花费的记录被清空')

    def test_append_during_scan_does_not_leave_a_stale_end_mtime(self):
        """扫描期间又有追加：游标越过了本轮 stat 到的文件尾，断点里上一轮的 end_mtime_ns 已不对应
        任何文件尾，必须清掉。留着时下一轮「大小 = 游标、mtime 不符」被当成原地改写，整体重扫。"""
        tp = self.write('race.jsonl', [line('a', 10, 5, 'end_turn')])
        self.run_tok(tp, 'race', 'cost=10')
        first = self.state('race')
        mtime = os.stat(tp).st_mtime_ns
        self.assertEqual(first['files'][tp].get('end_mtime_ns'), mtime, '前提：追平后记下文件尾的 mtime')
        with open(tp, 'a') as f:
            f.write(line('b', 20, 7, 'end_turn') + '\n')
        orig = self.t.scan_chunk

        def racing(path, *a):
            with open(path, 'a') as f:        # stat 之后、读取之前又追加一行
                f.write(line('c', 100, 1, 'end_turn') + '\n')
            return orig(path, *a)
        self.t.scan_chunk = racing
        old_argv = sys.argv
        sys.argv = ['x', tp, 'race', 'cost=11']
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.t.main()
        finally:
            sys.argv = old_argv
        fs = self.state('race')['files'][tp]
        self.assertEqual(fs['off'], os.path.getsize(tp), '夹具前提：这一轮把扫描期间追加的行也读完了')
        self.assertNotIn('end_mtime_ns', fs)
        os.utime(tp, ns=(mtime, mtime + 2_000_000_000))
        self.assertEqual(self.io(tp, 'race'), ['130', '13', '3'])
        self.assertEqual(self.state('race')['turn']['base'], first['turn']['base'],
                         '陈旧的 end_mtime_ns 让下一轮整体重扫，本轮花费的记录被清空')


class Trackers(Base):
    """track / rate 的 EWMA 本身（用 day 追踪器：半衰期 600 秒、预热 120 秒）。"""

    def test_bias_correction_warms_to_true_rate(self):
        st = {'trk': {}}
        for k in range(0, 1201, 10):
            self.t.track(st, 'day', 12 * k / 3600, 1000 + k, epoch='x')
        self.assertAlmostEqual(self.t.rate(st, 'day', 2200) * 3600, 12, delta=0.5)

    def test_rate_is_hidden_during_warmup(self):
        """TRACK 的预热期（day 120s）：预热未满时速率没有意义（样板里 ew 还在爬坡），
        必须返回 None——否则刚启动的会话会给出一个偏小的速率，比不给更误导。"""
        st = {'trk': {}}
        for k in range(0, 61):
            self.t.track(st, 'day', 12 * k / 3600, 1000 + k, epoch='x')
        self.assertIsNone(self.t.rate(st, 'day', 1110), '预热期（110s < 120s）就输出了速率')
        self.assertAlmostEqual(self.t.rate(st, 'day', 1130) * 3600, 12, delta=0.5,
                               msg='预热期满后应给出真实速率')

    def test_clock_rollback_is_safe(self):
        """时钟回拨（now < lt 或 now < t0）重新起算基线且不抛 OverflowError。"""
        st = {'trk': {}}
        self.t.track(st, 'day', 10.0, 2000, epoch='x')
        self.t.track(st, 'day', 12.0, 2600, epoch='x')
        # 时钟大幅回拨并伴随小幅回落：不得制造 lt < t0 或 OverflowError
        self.t.track(st, 'day', 11.9, 1000, epoch='x')
        self.assertGreaterEqual(st['trk']['day']['lt'], st['trk']['day']['t0'])
        self.assertIsNone(self.t.rate(st, 'day', 1000))

    def test_subsecond_spike_keeps_state_reusable(self):
        st = dict(self.t.EMPTY, trk={})
        self.t.track(st, 'day', 0.0, 1000)
        self.t.track(st, 'day', 1e308, 1000.25)
        self.assertTrue(math.isfinite(st['trk']['day']['ew']))
        self.assertGreater(st['trk']['day']['ew'], 0)

    def test_clock_rollback_after_window_start_resets_baseline(self):
        """now 落在「窗口起点之后、上次读数之前」（t0 ≤ now < lt）：基线必须重置。
        只拦 now < t0 时，这次回拨被当成正常的增量计算，EWMA 与 t0 仍是回拨前的窗口——
        回拨多久，速率就带着一段不存在的时长虚高多久。"""
        st = {'trk': {}}
        self.t.track(st, 'day', 10.0, 2000, epoch='x')
        self.t.track(st, 'day', 12.0, 2600, epoch='x')
        self.assertGreater(st['trk']['day']['ew'], 0, '前提：两次正常读数后 EWMA 非零')
        self.t.track(st, 'day', 13.0, 2300, epoch='x')
        t = st['trk']['day']
        self.assertEqual((t['t0'], t['lt'], t['lv'], t['ew']), (2300, 2300, 13.0, 0.0),
                         't0 ≤ now < lt 的时钟回拨没有重置基线')

    def test_only_a_drop_of_more_than_half_restarts_the_warmup(self):
        """追踪值回落超过一半按重置处理、从头预热；回落不到一半只挪基准，已有的速率保留。"""
        for value, kept in ((66, True), (64, False)):
            with self.subTest(value=value):
                st = {'trk': {}}
                for k in range(0, 301, 10):
                    self.t.track(st, 'day', 100 + k / 10, 1000 + k, epoch='x')      # 末值 130
                self.t.track(st, 'day', value, 1310, epoch='x')
                latest = self.t.rate(st, 'day', 1310)
                if kept:
                    self.assertGreater(latest, 0)
                else:
                    self.assertIsNone(latest)

    def test_gap_over_fifteen_minutes_restarts_sampling(self):
        st = {'trk': {}}
        self.t.track(st, 'day', 10.0, 2000, epoch='x')
        self.t.track(st, 'day', 12.0, 2600, epoch='x')
        self.t.track(st, 'day', 13.0, 3501, epoch='x')
        self.assertEqual((st['trk']['day']['t0'], st['trk']['day']['changes']), (3501, []))


class TurnSpend(Base):
    """本轮花费（12-16 用户裁定，取代 $/h）：从用户发出当前提问起累计的花费。规则见 Turn。
    单元用例按采样喂给 settle，断言 (本轮花费, rise, 提问 ID)。"""

    def step(self, st, now, pid, total, dated=None, unpriced=0, uncertain=0, source='stdin'):
        """采一次样。dated 是 [(mid | None, 时刻, 金额)]，None 表示只有总额。"""
        if dated is not None:
            dated = [(mid, stamp, Decimal(str(amount))) for mid, stamp, amount in dated]
        turn = self.t.Turn(st)
        spent = turn.settle(pid, source, now, Decimal(str(total)), dated, unpriced, uncertain)
        return spent, turn.rise, turn.id

    def test_rule1_new_prompt_starts_from_the_last_seen_amount(self):
        """没设 refreshInterval 时第一帧已含首个响应的花费：起点是「上次见到的金额」，不是当前金额。"""
        st = {}
        self.assertEqual(self.step(st, 100, None, 10), (None, 0, None), '首次提问前没有 prompt_id：只记金额，不显示')
        self.assertEqual(self.step(st, 110, 'a', 12), (2, 110, 'a'))     # 第一帧 12 已含首个响应 2
        self.assertEqual(self.step(st, 120, 'a', 15), (5, 120, 'a'))
        self.assertEqual(self.step(st, 130, 'a', 15), (5, 120, 'a'), '没涨：rise 不动')
        self.assertEqual(self.step(st, 140, 'b', 15.5), (Decimal('0.5'), 140, 'b'))   # 起点 15，不是 15.5
        self.assertEqual(self.step(st, 150, 'b', 20), (5, 150, 'b'))
        self.assertEqual(self.step(st, 160, None, 21), (6, 160, 'b'), '提问 ID 缺席（字段偶尔不给）时沿用上一问')
        self.assertEqual(self.step(st, 170, 'c', 21), (0, 160, 'c'))

    def test_rule2_no_old_record(self):
        """没有旧记录：没有 prompt_id 就记下金额；有 prompt_id 时只有金额为 0 才能以 0 为起点，
        否则本轮不显示，等下一次提问（中途接手的会话无法归属）。"""
        st = {}
        self.assertEqual(self.step(st, 100, 'a', 0), (0, 0, 'a'))         # 金额为 0：起点就是 0
        self.assertEqual(self.step(st, 110, 'a', 3), (3, 110, 'a'))
        st = {}
        self.assertEqual(self.step(st, 100, 'a', 7), (None, 0, 'a'), '中途接手：起点未知，不能把 7 全算进本轮')
        self.assertEqual(self.step(st, 110, 'a', 9), (None, 110, 'a'))
        self.assertEqual(self.step(st, 120, 'b', 11), (2, 120, 'b'))      # 下一次提问：起点 = 上次见到的 9
        st = {}
        self.assertEqual(self.step(st, 100, None, 7), (None, 0, None))
        self.assertEqual(self.step(st, 110, None, 8), (None, 110, None), '没有提问 ID 的记录不显示')
        self.assertEqual(self.step(st, 120, 'a', 9), (1, 120, 'a'))

    def test_rule2_basis_change_drops_the_record(self):
        """计价来源变了（订阅 ↔ 中转站、换价格配置）：丢掉记录，从头采样。"""
        st = {}
        self.step(st, 100, 'a', 0)
        self.assertEqual(self.step(st, 110, 'a', 3), (3, 110, 'a'))
        self.assertEqual(self.step(st, 120, 'a', 50, source='ccswitch'), (None, 0, 'a'), '来源换了，两种金额不能相减')
        self.assertEqual(self.step(st, 130, 'a', 52, source='ccswitch'), (None, 130, 'a'), '同一次提问内仍不显示')
        self.assertEqual(self.step(st, 140, 'b', 55, source='ccswitch'), (3, 140, 'b'), '起点是新来源下上次见到的金额')
        self.assertEqual(self.step(st, 150, 'b', 60, source='local1234'), (None, 0, 'b'), '再换一次')
        self.assertEqual(self.step(st, 160, 'c', 61, source='local1234'), (1, 160, 'c'))
        self.assertEqual(self.step(st, 170, 'c', 0), (0, 0, 'c'), '新来源下金额为 0：以 0 为起点')

    def test_rule3_amount_fall_shifts_the_baseline(self):
        """金额回落（重启后重算）：起点随之平移，已算出的本轮花费不变，不出现负数。"""
        st = {}
        self.step(st, 100, 'a', 0)
        self.assertEqual(self.step(st, 110, 'a', 5), (5, 110, 'a'))
        self.assertEqual(self.step(st, 120, 'a', 3), (5, 110, 'a'), '回落不能改变已算出的本轮花费')
        self.assertEqual(self.step(st, 130, 'a', 4), (6, 130, 'a'))
        self.assertEqual(self.step(st, 140, 'a', 1), (6, 130, 'a'))       # 起点平移到负数，本轮花费仍非负
        self.assertEqual(self.step(st, 150, 'b', 0.5), (0, 130, 'b'), '回落的同一轮出现新提问：起点取回落后的金额')
        self.assertEqual(self.step(st, 160, 'b', 0.75), (Decimal('0.25'), 160, 'b'))

    def test_rule4_backfill_and_repricing_do_not_count(self):
        """历史补记、调价（总额 − 本区间内新发生的，高于上次金额的部分）：平移起点，不算进本轮。"""
        st = {}
        self.step(st, 100, 'a', 0)
        self.assertEqual(self.step(st, 110, 'a', 4, [('m', 109, 4)]), (4, 110, 'a'))
        self.assertEqual(self.step(st, 120, 'a', 30, [('n', 119, 2)]), (6, 120, 'a'), '补记的 24 不算，新发生的 2 算')
        self.assertEqual(self.step(st, 130, 'a', 130), (106, 130, 'a'), '只有总额（stdin）时全部算本轮')
        self.assertEqual(self.step(st, 140, 'b', 140, []), (0, 130, 'b'), '新提问当帧的补记同样不算，rise 也不动')
        self.assertEqual(self.step(st, 150, 'b', 190, []), (0, 130, 'b'), '全是补记 / 调价：本轮花费不变')
        self.assertEqual(self.step(st, 160, 'b', 191, [('o', 159, 1)]), (1, 160, 'b'))

    def test_rule5_interval_reaches_five_seconds_before_the_last_sample(self):
        """本区间 = 上次采样时刻取整秒再往前 5 秒 → 现在，两端都含。"""
        st = {}
        self.step(st, 1000.9, 'a', 0)
        dated = [('early', 994, 1), ('low', 995, 2), ('high', 1010, 4), ('future', 1011, 8)]
        self.assertEqual(self.step(st, 1010, 'a', 15, dated), (6, 1010, 'a'))

    def test_rule6_ledger_rows_counted_last_time_are_subtracted(self):
        """账本行每轮重新读到：重叠的几秒里上次已计入的合计扣掉、下限 0；第一次采样也要记下。"""
        for first in (dict(source='ccswitch'), None):
            with self.subTest('来源刚换' if first is None else '第一次采样'):
                st = {}
                if first is None:
                    self.step(st, 900, 'z', 0)                                 # 旧来源的记录
                rows = [(None, 994, 16), (None, 995, 1), (None, 1000, 2)]
                self.step(st, 1000, 'a', 19, rows, source='ccswitch')
                # 补记了 30；重叠区里的 1 + 2 已计入，新发生的只有 4
                got = self.step(st, 1001, 'b', 53, rows + [(None, 1001, 4)], source='ccswitch')
                self.assertEqual(got, (4, 1001, 'b'))
        st = {}
        self.step(st, 1000, 'a', 0, [], source='ccswitch')
        self.step(st, 1001, 'a', 3, [(None, 1001, 3)], source='ccswitch')
        # 上次计入的行被删掉了：扣到 0 为止，不能倒扣消息变动
        got = self.step(st, 1002, 'a', 10, [('m', 1002, 2)], source='ccswitch')
        self.assertEqual(got, (5, 1002, 'a'))

    def test_rule6_message_changes_are_settled_once(self):
        """消息变动每条只记一次：结算后丢掉时刻不晚于 now 的，晚于 now 的留到下一次。"""
        st = {}
        self.step(st, 1000, 'a', 0)
        turn = self.t.Turn(st)
        row = self.t.Usage('m', True, 1, 1, 0, 0, 0, 'x', 1000)
        for stamp in (1000, 1010, 1011):
            turn.saw(f'm{stamp}', stamp, None, row)
        self.assertEqual([c[0] for c in turn.changes()], ['m1000', 'm1010', 'm1011'])
        self.step(st, 1010, 'a', 1, [])
        self.assertEqual([(mid, stamp) for mid, stamp, _, _ in self.t.Turn(st).changes()], [('m1011', 1011)])

    def test_rule7_changes_of_one_message_are_summed_before_the_floor(self):
        """中间块比完成块贵时变动是负的：同一条消息先合计再取下限 0，不能抵掉别的消息。"""
        st = {}
        self.step(st, 1000, 'a', 0)
        self.assertEqual(self.step(st, 1010, 'a', 30, [('m', 1001, 10), ('m', 1002, -4)]), (6, 1010, 'a'))
        st = {}
        self.step(st, 1000, 'a', 0)
        self.assertEqual(self.step(st, 1010, 'a', 30, [('m', 1001, -4), ('n', 1002, 10)]), (10, 1010, 'a'))

    def test_rule8_changes_are_priced_one_by_one(self):
        """改前 / 改后有一个查不到价格的变动跳过；没有记录、没有用量按 0，不查价。"""
        st = {}
        self.step(st, 1000, 'a', 0)
        turn = self.t.Turn(st)
        usage = lambda out, model: self.t.Usage('m', True, 0, out, 0, 0, 0, model, 1001)
        turn.saw('m', 1001, usage(0, ''), usage(3, 'priced'))  # 改前没有用量
        turn.saw('m', 1001, usage(3, 'priced'), usage(5, 'unknown'))
        turn.saw('m', 1001, usage(5, 'unknown'), usage(7, 'priced'))
        turn.saw('m', 1001, usage(7, 'priced'), usage(10, 'priced'))
        turn.saw('other', 1001, None, usage(50, 'priced'))     # 没计进总额的消息不交
        quote = lambda u: Decimal(u.out) if u.model == 'priced' else None
        self.assertEqual(sum(d[2] for d in self.t.dated_changes(turn, {'m'}, quote)), 6)

    def test_rule9_unpriced_and_uncertain_messages_new_in_the_turn_hide_it(self):
        """本轮内新增的未定价 / 不确定消息：差额偏低，隐藏；会话里以前就有的不影响。"""
        for kw in ('unpriced', 'uncertain'):
            with self.subTest(kw):
                st = {}
                self.step(st, 100, 'a', 0, **{kw: 2})
                self.assertEqual(self.step(st, 110, 'a', 3, **{kw: 2}), (None, 110, 'a'), '起点是金额为 0 的那一刻')
                st = {}
                self.step(st, 100, None, 5, **{kw: 2})                      # 起点 5，已有 2 条
                self.assertEqual(self.step(st, 110, 'a', 7, **{kw: 2})[0], 2, '以前就有的不影响')
                self.assertIsNone(self.step(st, 120, 'a', 8, **{kw: 3})[0], '本轮新增一条')
                self.assertIsNone(self.step(st, 130, 'a', 9, **{kw: 3})[0])
                self.assertEqual(self.step(st, 140, 'b', 10, **{kw: 3})[0], 1, '下一次提问：新增的那条已是「以前就有的」')
                self.assertEqual(self.step(st, 150, 'b', 11, **{kw: 2})[0], 2, '数量变少（补上了价格）不隐藏')
                self.assertIsNone(self.step(st, 160, 'b', 12, **{kw: 3})[0], '起点随数量下降平移：再回到 3 就是新增')

    def test_rule9_arriving_with_the_first_frame_of_a_prompt_is_new(self):
        """新提问当帧已含的未定价 / 不确定消息属于本轮（起点的计数取上次见到的，不是当前的）。"""
        for kw in ('unpriced', 'uncertain'):
            with self.subTest(kw):
                st = {}
                self.step(st, 100, None, 5, **{kw: 1})
                self.assertIsNone(self.step(st, 110, 'a', 7, **{kw: 2})[0])
                st = {}
                self.step(st, 100, None, 5, **{kw: 1})
                self.assertEqual(self.step(st, 110, 'a', 7, **{kw: 1})[0], 2)

    def test_rule10_absurd_amounts_leave_the_record_alone(self):
        st = {}
        self.step(st, 100, None, 5)
        before = json.dumps(st)
        for total in ('1e12', '1e300', 'Infinity', 'NaN', '-1'):
            self.assertIsNone(self.step(st, 110, 'a', total)[0], total)
            self.assertEqual(json.dumps(st), before, f'{total}：离谱的金额改动了记录')
        st = {}
        self.step(st, 100, None, 0)
        self.assertEqual(self.step(st, 110, 'a', '0.1234567890123456789')[0], Decimal('0.123456789012'), '金额存 12 位小数')

    def test_rule11_nothing_is_recorded_before_the_first_sample(self):
        """还没有记录就没有区间起点；之后也只记本区间里、有 ID 和时刻、改了计价内容的变动。"""
        st = {}
        turn = self.t.Turn(st)
        row = self.t.Usage('m', False, 1, 1, 0, 0, 0, 'x', 1000)
        turn.saw('m', 1000, None, row)
        self.assertEqual((st, list(turn.changes())), ({}, []))
        self.step(st, 1000.9, 'a', 0)
        turn.saw('m', 994, None, row)                             # 早于本区间
        turn.saw(None, 1000, None, row)
        turn.saw('m', None, None, row)
        turn.saw('m', 1000, row, row._replace(stop=True))         # 计价内容没变
        self.assertEqual(list(turn.changes()), [])
        # 计数没变、只补上模型名或首见时刻的也要记：单价取决于这两样
        later = [row._replace(out=2), row._replace(model='y'), row._replace(stamp=999)]
        for after in later:
            turn.saw('m', 995, row, after)
        self.assertEqual(list(turn.changes()), [('m', 995, row, after) for after in later])

    # ── 端到端：助手的命令行 ────────────────────────────────────────────────

    def go(self, tp, *args, sid='tn'):
        r = self.run_tok(tp, sid, *args)
        self.assertEqual(r.stderr, '')
        return dict(zip(FIELDS, self.fields(r.stdout)))

    def test_helper_reports_the_turn_in_the_cache_format(self):
        tp = self.write('t.jsonl', [line('a', 1, 1, 'end_turn')])
        self.assertEqual(self.go(tp, 'cost=10')['turn'], '-')                       # 没有提问 ID
        self.assertEqual(self.go(tp, 'cost=12.34567', 'pid=p1')['turn'], '2.34567')
        out = self.go(tp, 'cost=13.5', 'pid=p1')
        self.assertEqual(out['turn'], '3.5000')                                   # 起点 10：上次见到的金额
        out = self.go(tp, 'cost=13.5', 'pid=p2')
        self.assertEqual(out['turn'], '0.0000', '新提问当帧：起点 = 上次见到的 13.5')
        self.assertEqual(out['turnid'], 'p2', '本轮花费带着它属于哪一问（花费为 0 时也带）')
        self.assertEqual(self.go(tp, 'cost=20', 'pid=p2')['turn'], '6.5000')

    def test_one_session_in_two_terminals(self):
        """同一会话开在两个终端里（第一个还开着就 claude -c）：会话 ID 与日志相同，费用、提问 ID 各是各的。两边轮流出帧
        时各记各的；混成一份的话，没有新花费时每个来回都把整个会话的钱再算一遍。"""
        tp = self.write('t.jsonl', [line('a', 1, 1, 'end_turn')])
        one, two = 1798541289, 1798541306

        def turn(start, *args):
            return self.go(tp, f'start={start}', *args)['turn']

        turn(one, 'cost=10')
        self.assertEqual(turn(one, 'cost=10.5', 'pid=a'), '0.5000')
        turn(two, 'cost=0')
        for k in (1, 2, 3):
            self.assertEqual(turn(one + k % 2, 'cost=10.5', 'pid=a'), '0.5000')     # 启动时刻是倒推的，各帧会差一秒
            self.assertEqual(turn(two - k % 2, f'cost=0.{k}', 'pid=b'), f'0.{k}000')
        self.assertEqual(turn(one, 'cost=12', 'pid=c'), '1.5000', '第一个终端的下一问从它自己上次的金额算起')
        self.assertEqual(turn(two, 'cost=0.4', 'pid=b'), '0.4000')

    def test_every_terminal_finds_its_own_turn_in_the_shared_cache(self):
        """缓存整个会话只有一份：停着的进程各自的本轮花费也写进去，本进程的在最后，画面按提问 ID 各取各的。"""
        tp = self.write('t.jsonl', [line('a', 1, 1, 'end_turn')])
        one, two = 1798541289, 1798541306

        def turns(start, *args):
            out = self.run_tok(tp, 'tn', f'start={start}', *args).stdout
            self.assertTrue(out.splitlines()[-1].startswith('tp='), out)
            self.assertEqual(out.count('turnat='), sum(v != '0.0000' for v in re.findall(r'^turn=(.*)$', out, re.M)))
            return re.findall(r'^turnid=(.*)\nturn=(.*)$', out, re.M)

        turns(one, 'cost=10')
        self.assertEqual(turns(one, 'cost=10.5', 'pid=a'), [('a', '0.5000')])
        for cost, spent in ((11, '1.0000'), (17, '7.0000')):
            self.assertEqual(turns(two, 'cost=0')[1:], [], '刚打开、还没提问：接着记金额，但那一问不是它的')
            self.assertEqual(turns(one, f'cost={cost}', 'pid=a'), [('a', spent)])
        self.assertEqual(turns(two, 'cost=0'), [('a', '7.0000')])
        self.assertEqual(turns(two, 'cost=0.3', 'pid=b'), [('a', '7.0000'), ('b', '0.3000')])
        self.assertEqual(turns(one, 'cost=18', 'pid=a'), [('b', '0.3000'), ('a', '8.0000')])
        self.assertEqual(turns(one, 'cost=18', 'pid=c'), [('b', '0.3000'), ('c', '0.0000')])
        turns(two, 'cost=0.4', 'pid=b')
        self.assertEqual(turns(two + 60, 'cost=0.5', 'pid=b')[-1], ('b', '0.5000'), '启动时刻倒推得不准：同一问接着算')

    def test_parked_processes_are_bounded(self):
        """最多记得八个停着的进程。停多久都留着自己那份，回来接着用：接着别的进程那份算，会把两边金额的差当成花费。"""
        st = self.t.new_state()
        self.t.enter_process(st, 100, 1000, 'p')
        st['turn'] = ['a']
        self.t.enter_process(st, 200, 1010, 'p')
        self.assertEqual(st['turn'], ['a'], '没见过的进程按重启处理：接着当前那份')
        st['turn'].append('b')                                    # 从此各记各的
        for now in (1020, 50000):
            self.t.enter_process(st, 200, now, 'p')
        self.t.enter_process(st, 100, 99000, 'p')
        self.assertEqual(st.get('turn'), ['a'], '另一个进程一直在用，停了一天的回来仍是自己那份')
        self.t.enter_process(st, 200, 99999, 'p')
        self.assertEqual(st['turn'], ['a', 'b'])
        for k in range(12):
            self.t.enter_process(st, 5000 + 10 * k, 99999 + k, 'p')
        self.assertEqual(len(st['parked']), 8)
        # 不知道启动时刻（旧版 Claude Code）：一律当同一个进程
        self.t.enter_process(st, None, 100020, 'p')
        self.assertEqual((st['turn'], len(st['parked'])), (['a', 'b'], 8))

    def test_invalid_prompt_ids_are_treated_as_absent(self):
        tp = self.write('t.jsonl', [line('a', 1, 1, 'end_turn')])
        self.go(tp, 'cost=10')
        for bad in ('a b', 'a/b', 'é', 'x' * 65, '', '../x', 'a;b', 'a\nb', 'a.b'):
            with self.subTest(bad):
                out = self.go(tp, 'cost=11', f'pid={bad}')
                self.assertEqual(out['turn'], '-')
                self.assertIsNone(self.state('tn')['turn']['id'])
        longest = 'Ab_-9' * 12 + 'abcd'                           # 恰好 64 个字符
        self.assertEqual(self.go(tp, 'cost=12', 'pid=' + longest)['turn'], '1.0000')
        self.assertEqual(self.state('tn')['turn']['id'], longest)

    def test_non_finite_and_absurd_costs_give_no_turn(self):
        """cost=nan / 接近 DBL_MAX：没有本轮花费，不抛、不输出 inf，记录保持合法。"""
        tp = self.write('t.jsonl', [line('a', 1, 1, 'end_turn')])
        self.go(tp, 'cost=3')
        for cost in ('nan', 'inf', '1.7976931348623157e+308', '-5'):
            out = self.go(tp, f'cost={cost}', 'pid=a', 'th=50')
            self.assertEqual(out['turn'], '-', cost)
            self.assertNotIn('inf', ' '.join(out.values()).lower())
        self.assertEqual(self.go(tp, 'cost=5', 'pid=a')['turn'], '2.0000', '离谱的金额改动了记录')


class Pace(Base):
    def seeded(self, key, now, rate):
        """造一个已预热、速率为 rate（单位/秒）的追踪器。"""
        hl, _ = self.t.TRACK[key]
        t0 = now - 1000
        w = 1 - math.exp(-(now - t0) * math.log(2) / hl)
        return {'ew': rate * w, 'lt': now, 'lv': 50.0, 't0': t0, 'ep': 1,
                'changes': [[now - 60, 1], [now, 1]]}

    def test_urgent_thresholds_for_day_and_sp_are_one_hour(self):
        """URGENT 里 day / sp 的阈值是 3600 秒：2900 秒外用完判 bad，4000 秒外只判 warn。
        阈值写成别的值时，日限额 / 网关限额的「很快用完」会在错误的时间点亮起（或永远不亮）。"""
        now = 1_000_000
        for key in ('day', 'sp'):
            for eta, want in ((3000, 'bad'), (4000, 'warn')):
                st = {'trk': {key: self.seeded(key, now, 50.0 / eta)}}
                lvl, _ = self.t.window_pace(st, key, 50.0, 100.0, 10000, 100, 1800, True, now, [50, 80])
                self.assertEqual(lvl, want, f'{key}: 预计 {eta}s 后用完，等级应为 {want}')

    def test_window_reset_beyond_one_window_is_clamped(self):
        """resets_at 比整窗还远时（上游报了个偏远的时刻），left 必须按窗口长度封顶：
        不封顶时投影按多出来的时长外推，近期速率把「还没怎么用」的窗口判成 warn。"""
        now = int(time.time())
        tp = self.write('clamp.jsonl', [line('m1', 1, 1, 'end_turn')])
        for key, win, rate in (('sp', 86400, 0.0007),):    # q5 另有 Q5_MIN_USED 与 45 分钟分段，不再走这条外推
            resets = now + 2 * win
            sid = 'clamp' + key
            self.run_tok(tp, sid)
            st = self.state(sid)
            st['trk'][key] = dict(self.seeded(key, now, rate), ep=float(resets), lv=10.0)
            self.put_state(sid, st)
            arg = f'{key}=10,{resets}' + (',daily' if key == 'sp' else '')
            out = self.fields(self.run_tok(tp, sid, arg).stdout)
            self.assertEqual([out[IDX[key + 'lv']], out[IDX[key + 'out']]], ['ok', '-'],
                             f'{key}: 重置时刻在 2 个窗口之外时没有把 left 封顶到窗口长度')

    # ── 5h 预测（12-16 用户裁定）：已用 < 20% 不预测；近期速率可信才外推、且只外推 45 分钟 ──

    def q5_state(self, now, used, rate, changes=((120, 1), (60, 1), (0, 1)), t0_age=1000):
        """已预热、近期速率为 rate（%/秒）的 q5 追踪器；changes = (距今秒数, 增量)。"""
        w = 1 - math.exp(-t0_age * math.log(2) / self.t.TRACK['q5'][0])
        return {'trk': {'q5': {'ew': rate * w, 'lt': now, 'lv': float(used), 't0': now - t0_age, 'ep': 1,
                               'changes': [[now - ago, v] for ago, v in changes]}}}

    def q5(self, st, used, left, now=1_000_000):
        out = {}
        return self.t.q5_pace(st, used, left, 18000 - left, now, [50, 80], out), out

    def test_q5_no_prediction_below_twenty_percent(self):
        """19% / 20% 边界：不到 20% 即使近期速率与窗口均速都很快也不预测（无 out、等级只由百分比定）。"""
        now = 1_000_000
        self.assertEqual(self.t.Q5_MIN_USED, 20)
        for used, predicted in ((19, False), (19.99, False), (20, True), (20.5, True)):
            st = self.q5_state(now, used, 0.05)
            (lvl, eta), out = self.q5(st, used, 8000, now)
            self.assertEqual(eta != '-', predicted, used)
            self.assertEqual('q5eta' in out, predicted, used)
            self.assertEqual(lvl, 'bad' if predicted else 'ok', used)
        (lvl, eta), _ = self.q5(self.q5_state(now, 19, 0.05), 19, 8000, now)
        self.assertEqual((lvl, eta), ('ok', '-'))
        # 低于 20% 但已用 ≥ 阈值（th 可调）仍按百分比判 high
        self.assertEqual(self.t.q5_pace(self.q5_state(now, 19, 0.05), 19, 8000, 10000, now, [10, 15], None),
                         ('high', '-'))

    def test_q5_recent_pace_only_extrapolates_for_forty_five_minutes(self):
        """可信时：base = 已用 ÷ max(已过秒数, 1800)，hi = max(近期速率, base)，需要 need = 100 − 已用。
        hi × 2700 ≥ need → eta = need ÷ hi；否则 eta = 2700 + (need − hi × 2700) ÷ base。"""
        now, used, left = 1_000_000, 60.0, 10000            # 窗口已过 8000 秒
        base, need = used / 8000, 40.0
        cases = (
            (0.02, need / 0.02),                             # 54 ≥ 40：45 分钟内用完，纯近期速率
            (0.01, 2700 + (need - 0.01 * 2700) / base),      # 27 < 40：近期速度只外推 45 分钟，其余按窗口均速
            (0.001, 2700 + (need - base * 2700) / base),     # 近期慢于窗口均速：hi = base，全程均速
        )
        for latest, expected in cases:
            st = self.q5_state(now, used, latest)
            (lvl, eta), out = self.q5(st, used, left, now)
            self.assertAlmostEqual(int(out['q5eta']), now + expected, delta=1, msg=latest)
            self.assertEqual(eta, self.t.dur(expected), latest)
        # 连续性：恰在分界上两个公式相等
        edge = need / 2700
        st = self.q5_state(now, used, edge)
        self.assertAlmostEqual(int(self.q5(st, used, left, now)[1]['q5eta']), now + 2700, delta=1)
        # 窗口刚开（已过 < 1800）：分母取 1800
        st = self.q5_state(now, 30.0, 0.001)
        (_, _), out = self.q5(st, 30.0, 17000, now)
        self.assertAlmostEqual(int(out['q5eta']), now + 2700 + (70 - 0.0166667 * 2700) / (30 / 1800), delta=2)

    def test_q5_untrusted_recent_pace_falls_back_to_the_window_average(self):
        """近期速率不可信（正增量 < 3 次 / 跨度 < 60 秒 / 单次贡献 > 90% / rate() 没值 / 增量落在两个半衰期之外）
        时只用窗口均速：已用 ÷ 已过秒数，窗口已过 ≥ 1800 秒才有；不报「偏快」。"""
        now, used, left = 1_000_000, 60.0, 10000
        avg_eta = 40.0 / (used / 8000)
        fast = 0.05
        scenarios = {
            'two-steps': dict(changes=((60, 1), (0, 1))),
            'short-span': dict(changes=((50, 1), (20, 1), (0, 1))),
            'one-dominates': dict(changes=((120, 20), (60, 1), (0, 1))),
            'cold': dict(t0_age=200),
            'old-steps': dict(changes=((3700, 1), (3650, 1), (3600, 1))),
        }
        for name, kw in scenarios.items():
            with self.subTest(name):
                st = self.q5_state(now, used, fast, **kw)
                (lvl, eta), out = self.q5(st, used, left, now)
                self.assertNotEqual(eta, 'risk')
                self.assertAlmostEqual(int(out['q5eta']), now + avg_eta, delta=1, msg='应只按窗口均速')
        # 可信的同一份追踪器：快速率生效，eta 明显更短
        (_, eta), out = self.q5(self.q5_state(now, used, fast), used, left, now)
        self.assertLess(int(out['q5eta']), now + avg_eta - 1000)
        # 窗口刚开（已过 < 1800 秒）且近期速率不可信：窗口均速不可用，没有预测
        st = self.q5_state(now, 30.0, 0.05, changes=((60, 1), (0, 1)))
        (lvl, eta), out = self.q5(st, 30.0, 17000, now)
        self.assertEqual((lvl, eta, 'q5eta' in out), ('ok', '-', False))

    def test_q5_never_reports_risk_but_day_still_does(self):
        """q5 不再输出「偏快」；日限额的行为不变（只有近期速率预测用完时先报 risk，满三次正增量且跨一分钟后报倒计时）。"""
        now = 4400
        for key in ('q5', 'day'):
            state = {'trk': {}}
            for at, value in [(4000, 0), (4390, 5), (4400, 10)]:
                self.t.track(state, key, value, at)
            fields = {}
            if key == 'day':
                got = self.t.window_pace(state, 'day', 10, 100, 13600, 4400, 1800, True, now, [50, 80], fields)
                self.assertEqual(got, ('warn', 'risk'))
            else:
                self.assertEqual(self.t.forecast(state, 'q5', 10, 18000, now, [50, 80], fields), ('ok', '-'))
            self.assertEqual(fields, {})

    def test_q5_eta_after_the_reset_is_not_reported_and_urgent_is_bad(self):
        now = 1_000_000
        st = self.q5_state(now, 25.0, 0.0001)                 # 慢：均速 25/10000 → 要 30000 秒
        (lvl, eta), out = self.q5(st, 25.0, 8000, now)
        self.assertEqual((lvl, eta, 'q5eta' in out), ('ok', '-', False))
        (lvl, eta), _ = self.q5(self.q5_state(now, 70.0, 0.04), 70.0, 8000, now)   # 30/0.04 = 750 秒 < 1800
        self.assertEqual((lvl, eta), ('bad', '12m'))
        (lvl, eta), _ = self.q5(self.q5_state(now, 70.0, 0.0099), 70.0, 8000, now)   # 2700 + (30 − 26.73) ÷ 0.007 ≈ 3170 秒：只提醒
        self.assertEqual((lvl, eta), ('warn', '52m'))
        self.assertEqual(self.q5(self.q5_state(now, 100, 0.01), 100, 8000, now)[0], ('bad', '用尽'))

    def test_q5_eta_close_to_the_reset_is_not_reported(self):
        """预计用完的时刻要比重置早 30 分钟以上才报：贴着重置的差距小于预测误差。用尽与百分比分级不受影响。"""
        now, used = 1_000_000, 60.0
        eta = 40 / 0.02                                       # 近期速率够快：2000 秒后用完
        for left, shown in ((eta + 1800 + 5, True), (eta + 1800 - 5, False), (eta + 60, False)):
            (lvl, out), fields = self.q5(self.q5_state(now, used, 0.02), used, left, now)
            self.assertEqual((out != '-', 'q5eta' in fields), (shown, shown), left)
            self.assertEqual(lvl, 'warn' if shown else 'ok', left)
        self.assertEqual(self.q5(self.q5_state(now, 90, 0.02), 90, 600, now)[0], ('high', '-'))
        self.assertEqual(self.q5(self.q5_state(now, 100, 0.02), 100, 600, now)[0], ('bad', '用尽'))

    def test_levels(self):
        p, th = self.t.pace, [50, 80]
        self.assertEqual(p(36, 100, 13020, [64 / 8820], th, 1800)[0], 'warn')
        self.assertEqual(p(70, 100, 7200, [30 / 1200], th, 1800)[0], 'bad')
        self.assertEqual(p(82, 100, 7200, [1 / 3600], th, 1800), ('high', '-'))
        self.assertEqual(p(40, 100, 9000, [40 / 9000], th, 1800), ('ok', '-'))
        self.assertEqual(p(85, 100, 9000, [], th, 1800), ('high', '-'))

    def test_eta_after_reset_is_not_a_warning(self):
        cap = 100.0
        used = math.nextafter(cap, 0.0)
        rate = (cap - used) / 2  # 2 秒后才用尽，1 秒后就已重置
        self.assertEqual(self.t.pace(used, cap, 1, [rate], [50, 80], 1800), ('high', '-'))
        self.assertEqual(self.t.pace(used, cap, 2, [rate], [50, 80], 1800), ('bad', '2s'))

    def test_exhausted_and_zero_cap(self):
        self.assertEqual(self.t.pace(100, 100, 3600, [0.01], [50, 80], 1800), ('bad', '用尽'))
        self.assertEqual(self.t.pace(104, 100, 3600, [], [50, 80], 1800), ('bad', '用尽'))
        self.assertEqual(self.t.pace(5, 0, 100, [1], [50, 80], 1800), ('ok', '-'))

    def test_spend_limit_fields(self):
        tp = self.write('f.jsonl', [line('m1', 1, 1, 'end_turn')])
        now = int(time.time())
        out = self.fields(self.run_tok(tp, 'c6', f'sp=60,{now + 40000},daily').stdout)
        self.assertEqual(out[IDX['splv']], 'warn')
        self.assertNotEqual(out[IDX['spout']], '-')
        out = self.fields(self.run_tok(tp, 'c6', f'sp=60,{now + 40000},hourly').stdout)
        self.assertEqual([out[IDX['splv']], out[IDX['spout']]], ['-', '-'])

    def test_seven_day_extrapolates_only_after_a_full_day(self):
        """7d 只用窗口均速、且窗口过满 1 天才外推（文档 5）：周窗口有昼夜节律，开窗头几小时
        按 24h 连续外推一整周会系统性高估（实测开窗 6.9h 用 30% 就被判「16 小时后用完」）。
        同样的「已用 ÷ 已过时长」在窗口过了半天以后就该外推。"""
        now = int(time.time())
        tp = self.write('q7.jsonl', [line('m1', 1, 1, 'end_turn')])
        resets = now + 604800 - 6.9 * 3600
        out = self.fields(self.run_tok(tp, 'q7a', f'q7=30,{int(resets)}').stdout)
        self.assertEqual([out[IDX['q7lv']], out[IDX['q7out']]], ['ok', '-'],
                         '开窗 6.9h 用 30% 不该外推成「很快用完」')
        resets = now + 604800 - 3 * 86400 + 6 * 3600
        out = self.fields(self.run_tok(tp, 'q7b', f'q7=60,{int(resets)}').stdout)
        self.assertEqual(out[IDX['q7lv']], 'warn', '窗口已过 3 天，按均速会在重置前用完，应判 warn')

    def test_seven_day_running_out_within_six_hours_is_urgent(self):
        """7d 预计 6 小时内用完判 bad，晚于 6 小时只判 warn。已用 90%（告警线设 95%）时，
        按窗口均速用完剩下的 10% 要花已过时长的九分之一。"""
        now = 1_000_000
        for elapsed, want in ((189_270, ('bad', '5h50m')), (200_070, ('warn', '6h10m'))):
            with self.subTest(elapsed=elapsed):
                got = self.t.forecast({'trk': {}}, 'q7', 90, now + 604800 - elapsed, now, [50, 95], {})
                self.assertEqual(got, want)

    def test_past_reset_windows_are_hidden(self):
        """已过重置时刻的窗口输出 '-'：窗口已经重开，旧百分比不再代表现在（拿它算节奏会
        按负的剩余时长外推出荒谬的倒计时）。刚好等于 now 也算过期。"""
        tp = self.write('exp.jsonl', [line('m1', 1, 1, 'end_turn')])
        now = int(time.time())
        for i, resets in enumerate((now - 3600, now, now + 3600)):
            out = self.fields(self.run_tok(tp, f'exp{i}', f'q5=40,{resets}', f'q7=40,{resets}',
                                           f'sp=40,{resets},daily').stdout)
            if resets > now:
                self.assertEqual([out[IDX[k]] for k in ('q5reset', 'q7reset', 'spwindow')],
                                 [str(resets), str(resets), f'{resets},daily'])
                self.assertNotEqual(out[IDX['q5lv']], '-', '前提：未过期的窗口要出等级')
                continue
            self.assertEqual([out[IDX['q5lv']], out[IDX['q5out']], out[IDX['q7lv']], out[IDX['q7out']],
                              out[IDX['splv']], out[IDX['spout']]], ['-'] * 6, f'resets={resets - now:+}')


class Format(Base):
    def test_shared_integer_token_units(self):
        for n, want in DISPLAY['tokens']:
            if isinstance(n, int):
                self.assertEqual(self.t.fmt(n), want, n)

    def test_no_four_digit_mantissa(self):
        """「1000k」「1000M」都该进位到下一档：三位数 M 不留小数时，999.5M 会被格式化成 1000M。"""
        for n in (999_499, 999_500, 99_950_000, 999_449_999, 999_450_000, 999_499_999, 999_500_000):
            self.assertNotRegex(self.t.fmt(n), r'^1000', n)

    def test_missing_read_counter_is_unknown_until_message_is_completed(self):
        good = json.loads(line('a', 100, 1, 'end_turn'))
        good['message']['usage']['cache_read_input_tokens'] = 900
        good['message']['usage']['cache_creation_input_tokens'] = 100
        tp = self.write('hit.jsonl', [json.dumps(good)])
        missing = json.loads(line('b', 100, 1, 'end_turn'))
        del missing['message']['usage']['cache_read_input_tokens']
        child = self.write('hit/subagents/agent.jsonl', [json.dumps(missing)])

        def read_hit():
            out = self.fields(self.run_tok(tp, 'hit').stdout)
            self.assertEqual(out[IDX['msgs']], '2')
            return out[IDX['hit']], out[IDX['hit0']]

        self.assertEqual(read_hit(), ('-', '-'))
        self.assertEqual(read_hit(), ('-', '-'))  # 断点续读
        missing['message']['usage']['cache_read_input_tokens'] = 0
        with open(child, 'a') as f:
            f.write(json.dumps(missing) + '\n')
        self.assertEqual(read_hit(), ('75.0', '75'))  # 900 / (100 + 100 + 100 + 900)

    def test_zero_read_counter_and_empty_denominator(self):
        tp = self.write('empty.jsonl', [line('m', 0, 8, 'end_turn')])
        self.assertEqual(self.fields(self.run_tok(tp, 'h').stdout)[IDX['hit']], '-')
        with open(tp, 'a') as f:
            f.write(line('n', 50, 1, 'end_turn') + '\n')
        self.assertEqual(self.fields(self.run_tok(tp, 'h').stdout)[IDX['hit']], '0.0')

    def test_hit_precision_comes_from_original_counts(self):
        row = json.loads(line('hit', 31, 0, 'end_turn'))
        row['message']['usage']['cache_read_input_tokens'] = 1969  # 98.45%
        tp = self.write('hit.jsonl', [json.dumps(row)])
        out = self.fields(self.run_tok(tp, 'h1').stdout)
        self.assertEqual((out[IDX['hit']], out[IDX['hit0']]), ('98.5', '98'))

    def test_token_rounding_matches_the_panels(self):
        for n, want in ((2500, '3k'), (1_250_000, '1.3M'), (101_460_000, '101M'),
                        (101_500_000, '102M'), (1_250_000_000, '1.3B'),
                        (999_949_999_999, '999.9B'), (999_950_000_000, '-')):
            self.assertEqual(self.t.fmt(n), want, n)

    def usage_row(self, mid, stop, inp, out, cw, cr=None):
        """只带给定用量字段的一行；cr=None 表示不写 cache_read_input_tokens。"""
        usage = {'input_tokens': inp, 'output_tokens': out, 'cache_creation_input_tokens': cw}
        if cr is not None:
            usage['cache_read_input_tokens'] = cr
        return json.dumps({'type': 'assistant', 'message': {'id': mid, 'stop_reason': stop, 'usage': usage}})

    def totals(self, sid, rows):
        out = self.fields(self.run_tok(self.write(sid + '.jsonl', rows), sid).stdout)
        return out[IDX['in']], out[IDX['out']], out[IDX['hit']], out[IDX['hit0']]

    def test_compact_hit_rounds_half_up(self):
        self.assertEqual(self.totals('half', [self.usage_row('a', 'end_turn', 3, 0, 0, 197)])[2:], ('98.5', '99'))

    def test_cache_write_without_read_counter_is_unknown(self):
        """只有缓存写入、没有读取量的消息同样进分母：读取量未知，比例不能当 0% 报。"""
        self.assertEqual(self.totals('cw', [self.usage_row('a', 'end_turn', 0, 1, 100)])[2:], ('-', '-'))

    def test_message_without_input_does_not_need_a_read_counter(self):
        """没有输入也没有缓存写入的消息不进分母，缺读取量不影响已知的比例。"""
        rows = [self.usage_row('a', 'end_turn', 100, 1, 0, 900), self.usage_row('b', 'end_turn', 0, 5, 0)]
        self.assertEqual(self.totals('noin', rows), ('1k', '6', '90.0', '90'))

    def test_missing_input_or_write_counter_is_unknown(self):
        """输入与缓存写入任一没上报，这条消息的分母就缺数；缓存写入没上报、其余为 0 也一样。"""
        usage = {'input_tokens': 100, 'output_tokens': 1, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 900}
        for key in ('input_tokens', 'cache_creation_input_tokens'):
            with self.subTest(key):
                row = {'type': 'assistant', 'message': {'id': 'a', 'stop_reason': 'end_turn',
                                                        'usage': {k: v for k, v in usage.items() if k != key}}}
                self.assertEqual(self.totals(key, [json.dumps(row)])[2:], ('-', '-'))

    def test_invalid_read_counter_is_unknown(self):
        """字段在但值非法（负数）与缺失同样是未知，不能按 0 读取量算出 0%。"""
        self.assertEqual(self.totals('neg', [self.usage_row('a', 'end_turn', 100, 1, 0, -5)])[2:], ('-', '-'))

    def test_small_gap_is_excluded_and_marked_partial(self):
        """缺口 ≤ 5%：整条剔除缺读取量的消息（连同它的 input），并标 hitpart。"""
        good = [self.usage_row(f'm{i}', 'end_turn', 100, 1, 0, 900) for i in range(19)]
        bad = self.usage_row('bad', 'end_turn', 50_000, 1, 0)
        out = self.fields(self.run_tok(self.write('gap.jsonl', good + [bad]), 'gap').stdout)
        self.assertEqual((out[IDX['hit']], out[IDX['hit0']], out[IDX['hitpart']]), ('90.0', '90', '1'))
        self.assertEqual(out[IDX['in']], '69k')               # 累计输入仍含缺口消息
        # 19 条里缺 1 条（> 5%）仍按未知处理
        out = self.fields(self.run_tok(self.write('wide.jsonl', good[:18] + [bad]), 'wide').stdout)
        self.assertEqual((out[IDX['hit']], out[IDX['hit0']], out[IDX['hitpart']]), ('-', '-', '-'))

    def test_partial_mark_clears_once_the_gap_is_filled(self):
        rows = [self.usage_row(f'm{i}', 'end_turn', 100, 1, 0, 900) for i in range(19)]
        tp = self.write('heal.jsonl', rows + [self.usage_row('bad', 'end_turn', 100, 1, 0)])
        self.assertEqual(self.fields(self.run_tok(tp, 'heal').stdout)[IDX['hitpart']], '1')
        with open(tp, 'a') as f:
            f.write(self.usage_row('bad', 'end_turn', 100, 1, 0, 900) + '\n')
        out = self.fields(self.run_tok(tp, 'heal').stdout)
        self.assertEqual((out[IDX['hit']], out[IDX['hitpart']]), ('90.0', '-'))

    def test_gap_without_message_id_stays_unknown(self):
        """没有消息 ID 的缺口无法从累计量里剔除，比例保持未知。"""
        rows = [self.usage_row(f'm{i}', 'end_turn', 100, 1, 0, 900) for i in range(40)]
        rows.append(self.usage_row(None, 'end_turn', 100, 1, 0))
        out = self.fields(self.run_tok(self.write('anon.jsonl', rows), 'anon').stdout)
        self.assertEqual((out[IDX['hit']], out[IDX['hitpart']]), ('-', '-'))

    def test_equal_blocks_with_conflicting_counts_do_not_fill_gaps(self):
        """同优先级的两块读数互相冲突时整块不认：连缺的读取量也不从后一块补。"""
        rows = [self.usage_row('a', 'end_turn', 100, 5, 0), self.usage_row('a', 'end_turn', 200, 5, 0, 900)]
        self.assertEqual(self.totals('clash', rows), ('100', '5', '-', '-'))

    def test_read_fill_requires_identical_usage(self):
        """补全读取量只接受其余用量相同的块：output 更小的块不是同一份用量的补全，不能顶替。"""
        rows = [self.usage_row('a', None, 100, 50, 0), self.usage_row('a', None, 100, 10, 0, 900)]
        self.assertEqual(self.totals('fill', rows), ('100', '50', '-', '-'))

    def test_known_read_counter_is_not_replaced_by_an_equal_block(self):
        """读取量已知的消息不走补全：同优先级、其余用量相同的后续块不能改写它。"""
        rows = [self.usage_row('a', 'end_turn', 100, 5, 0, 900), self.usage_row('a', 'end_turn', 100, 5, 0, 0)]
        self.assertEqual(self.totals('known', rows), ('1k', '5', '90.0', '90'))


class DayBounds(Base):
    def test_dst_day_is_not_assumed_86400s(self):
        """日限额的「距重置」= 下一个本地零点 − 现在；夏令时结束那天有 25 小时，不能按 86400 秒算。"""
        old = os.environ.get('TZ')
        os.environ['TZ'] = 'America/New_York'
        time.tzset()
        try:
            noon = time.mktime((2026, 11, 1, 12, 0, 0, 0, 0, -1))      # 当天凌晨 2 点回拨一小时
            midnight, nxt = self.t.day_bounds(noon)
            self.assertEqual((noon - midnight, nxt - noon), (13 * 3600, 12 * 3600))
            noon = time.mktime((2026, 11, 2, 12, 0, 0, 0, 0, -1))
            midnight, nxt = self.t.day_bounds(noon)
            self.assertEqual((noon - midnight, nxt - noon), (12 * 3600, 12 * 3600))
        finally:
            if old is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = old
            time.tzset()


class Relay(Base):
    def make_db(self, now):
        db = os.path.join(self.d, 'cc.db')
        c = sqlite3.connect(db)
        c.execute('create table proxy_request_logs(request_id text, session_id text, provider_id text, '
                  'app_type text, data_source text, status_code int, created_at int, input_tokens int, '
                  'output_tokens int, cache_read_tokens int, cache_creation_tokens int, total_cost_usd text)')
        c.execute('create table model_pricing(model_id text, input_cost_per_million real, output_cost_per_million real, '
                  'cache_read_cost_per_million real, cache_creation_cost_per_million real)')
        c.execute("insert into model_pricing values('claude-opus-5-5', 5, 25, 0.5, 6.25)")
        c.execute('create table providers(id text, app_type text, is_current int, limit_daily_usd text, meta text)')
        c.execute("insert into proxy_request_logs values('session:old', 'r1', '_session', 'claude', 'session_log', "
                  "200, ?, 1, 1, 0, 0, '30')", (now - 86400 * 5,))
        c.commit()
        c.close()
        return db

    def test_relay_rebuilds_tail_after_subscription_and_missing_db(self):
        now = int(time.time())
        tp = self.write('switch.jsonl', [line('new', 1000, 100, 'end_turn', ts=iso_utc(now))])
        self.run_tok(tp, 'r1', 'cost=20')
        db = os.path.join(self.d, 'cc.db')
        self.run_tok(tp, 'r1', f'relay={db}', 'cost=99')
        self.assertEqual(Decimal(self.state('r1')['turn']['last']), 20, '读库失败时不能改喂 stdin 费用')
        self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into proxy_request_logs values('session:new', 'r1', 'p', 'codex', "
                         "'session_log', 200, ?, 1000, 100, 0, 0, '9')", (now,))
        for _ in range(2):
            out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
            self.assertEqual(out[IDX['in']], '1k')
            self.assertEqual(out[IDX['rcost']], '30.0075')

    def test_ledger_plus_tail_and_retention(self):
        now = int(time.time())
        db = self.make_db(now)
        tp = self.write('g.jsonl', [line('mold', 1000000, 0, 'end_turn', ts=iso_utc(now - 86400 * 40)),
                                    line('mnew', 1000, 100, 'end_turn', ts=iso_utc(now - 60))])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}', 'cost=10').stdout)
        self.assertAlmostEqual(float(out[IDX['rcost']]), 30 + (1000 * 5 + 100 * 25) / 1e6, places=6,
                               msg='早于库内最早记录的消息不应再自算')
        st = self.state('r1')
        self.assertEqual(st['turn']['ep'], 'ccswitch')
        # 读库失败时不把 stdin 费用喂进本轮花费的记录
        os.rename(db, db + '.bak')
        with open(db, 'w') as f:
            f.write('not a db')
        self.run_tok(tp, 'r1', f'relay={db}', 'cost=999')
        st = self.state('r1')
        self.assertEqual(st['turn']['ep'], 'ccswitch')
        self.assertLess(Decimal(st['turn']['last']), 100)

    def test_session_logged_message_is_not_counted_twice(self):
        """会话日志已入账（request_id = 'session:<message.id>'）的消息要移出未入账集合，
        否则账本与自算尾部各算一次（见文档 4）。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into proxy_request_logs values('session:m1', 'r1', '_session', 'claude', 'session_log', "
                  "200, ?, 1000, 100, 0, 0, '0.0075')", (now - 120,))
        c.commit()
        c.close()
        tp = self.write('dd.jsonl', [line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 120))])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertAlmostEqual(float(out[IDX['rcost']]), 30.0075, places=6, msg='已入账的消息又按自算尾部计了一次')

    def test_malformed_relay_fields_do_not_stall_counting(self):
        """中转站模式多读 model 与 cache_creation 两个字段，形状不对同样只当没有：
        异常在游标落盘前抛出，就每轮从同一片重读、再死一次，该会话永久停更。"""
        now = int(time.time())
        db = self.make_db(now)
        ts = iso_utc(now - 60)

        def bad(mid, usage=None, msg=None):
            o = json.loads(line(mid, 10, 1, 'end_turn', ts=ts))
            o['message']['usage'].update(usage or {})
            o['message'].update(msg or {})
            return json.dumps(o)
        tp = self.write('rm.jsonl', [bad('m1', usage={'cache_creation': 'x'}),
                                     bad('m2', usage={'cache_creation': [1]}),
                                     bad('m3', usage={'cache_creation': {'ephemeral_1h_input_tokens': '5'}}),
                                     bad('m4', msg={'model': {'id': 'x'}}), line('m5', 10, 1, 'end_turn', ts=ts)])
        for _ in range(2):
            out = self.fields(self.run_tok(tp, 'rm', f'relay={db}').stdout)
            self.assertTrue(out, '一行形状不对就让整个会话不出数')
        self.assertEqual([out[IDX['in']], out[IDX['out']]], ['50', '5'])
        self.assertNotEqual(out[IDX['rcost']], '-')

    def test_huge_token_in_relay_mode_keeps_ledger_fields(self):
        """2**63 超过 sqlite 绑定上限：nonneg 的上界把它按 0 处理后，账本字段照常输出。
        没有上界时这条消息进未入账集合，去重查询绑定 2**63 抛 OverflowError，整轮账本被吞。"""
        now = int(time.time())
        db = self.make_db(now)
        tp = self.write('rh.jsonl', [line('mhuge', 2 ** 63, 1, 'end_turn', ts=iso_utc(now - 60))])
        r = self.run_tok(tp, 'rh', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out, '超大 token 让中转站模式整轮无输出')
        self.assertNotEqual(out[IDX['rcost']], '-', 'sqlite 绑定溢出吞掉了账本')

    def test_oversized_model_is_unpriced_without_losing_ledger(self):
        now = int(time.time())
        db = self.make_db(now)
        row = json.loads(line('long', 1000, 100, 'end_turn', ts=iso_utc(now - 60)))
        row['message']['model'] = 'qwen-2-' + 'a' * 51_000
        tp = self.write('long.jsonl', [json.dumps(row)])
        for _ in range(2):
            out = self.fields(self.run_tok(tp, 'long', f'relay={db}').stdout)
            self.assertNotEqual(out[IDX['rcost']], '-')
            self.assertNotEqual(out[IDX['rtoday']], '-')
            self.assertEqual(out[IDX['runpriced']], '1')
        self.assertEqual(self.t.pricing_candidates('claude-opus' + '-low' * 300), [])

    def test_model_ending_with_unicode_digits_does_not_break_ledger(self):
        """模型名以 Unicode 数字结尾（²、① 的 isdigit() 也为真）时不能走日期后缀分支：
        随后 int('²²') 抛 ValueError，整份账单被吞，rcost / rtoday / $h 全消失。"""
        now = int(time.time())
        db = self.make_db(now)
        o = json.loads(line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 60)))
        o['message']['model'] = 'claude-x-²²²²²²'
        tp = self.write('rd.jsonl', [json.dumps(o)])
        r = self.run_tok(tp, 'rd', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out, 'Unicode 数字后缀让整个会话不出数')
        self.assertNotEqual(out[IDX['rcost']], '-', 'Unicode 数字后缀吞掉了账本')
        self.assertNotEqual(out[IDX['rtoday']], '-')
        self.assertEqual(out[IDX['runpriced']], '1', '查不到价格的模型应计 1 条未计价')

    def test_delayed_proxy_replaces_estimate(self):
        """超过旧的 15 分钟阈值后仍然核对同会话迟到的账本行。"""
        now = int(time.time())
        db = self.make_db(now)
        ts = now - 960
        tp = self.write('dr.jsonl', [line('m1', 1000, 100, 'end_turn', ts=iso_utc(ts))])
        self.assertEqual(self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)[IDX['rcost']], '30.0075')
        c = sqlite3.connect(db)                    # 直连消息之后才补记的代理行
        c.execute("insert into proxy_request_logs values('p1', 'r1', 'B', 'claude', 'proxy', 200, ?, "
                  "1000, 100, 0, 0, '0.5')", (ts,))
        c.commit()
        c.close()
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rcost']], '30.5000')

    def test_lone_surrogate_message_id_does_not_break_ledger(self):
        """JSON 里的 "\\ud800" 不能编码成 UTF-8，绑定 sqlite 会抛 UnicodeEncodeError；
        这种 id 按「没有 id」处理，消息仍计入统计、账本照常读。"""
        now = int(time.time())
        db = self.make_db(now)
        tp = self.write('rs.jsonl', [line('\ud800', 1000, 100, 'end_turn', ts=iso_utc(now - 60))])
        r = self.run_tok(tp, 'rs', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertNotEqual(out[IDX['rcost']], '-', '孤立代理项的 message id 让整轮账本失败')
        self.assertEqual(out[IDX['in']], '1k')

    def test_lone_surrogate_model_does_not_break_ledger(self):
        """model 是孤立代理项时按空 model 处理（与「非字符串 id 按没有」同口径）：
        它会进查价 SQL，绑定时抛 UnicodeEncodeError，整轮账本字段消失且每轮复发。"""
        now = int(time.time())
        db = self.make_db(now)
        o = json.loads(line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 60)))
        o['message']['model'] = '\ud800'
        tp = self.write('rsm.jsonl', [json.dumps(o)])
        r = self.run_tok(tp, 'rsm', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertNotEqual(out[IDX['rcost']], '-', '孤立代理项的 model 让整轮账本失败')
        self.assertEqual(out[IDX['runpriced']], '1', '空 model 查不到价格，应计 1 条未计价')

    def test_non_2xx_proxy_row_does_not_settle_a_message(self):
        """代理行去重必须限定 2xx：CC Switch 只把成功的代理请求与消息对上。去掉状态条件后，
        一条 500 的同 token 行会把消息当成已入账移出尾部，会话费用凭空少一截。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into proxy_request_logs values('p500', 'r1', 'B', 'claude', 'proxy', 500, ?, "
                  "1000, 100, 0, 0, '0')", (now - 60,))
        c.commit()
        c.close()
        tp = self.write('r5.jsonl', [line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 60))])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertAlmostEqual(float(out[IDX['rcost']]), 30 + (1000 * 5 + 100 * 25) / 1e6, places=6,
                               msg='非 2xx 的代理行把消息顶替成了已入账')

    def test_find_pricing_rejects_nonfinite_and_negative_prices(self):
        """价格表里的 inf / 负价不能当成报价：inf 会把会话费用变成 inf，负价会凭空减少。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into model_pricing values('bad-inf', 5, 25, 0.5, ?)", (float('inf'),))
        c.execute("insert into model_pricing values('bad-neg', -1, 25, 0.5, 6.25)")
        c.commit()
        c.close()
        conn = sqlite3.connect(db)
        try:
            self.assertIsNone(self.t.CCSwitchLedger(conn).find_pricing('bad-inf'), 'inf 价格被当成有效报价')
            self.assertIsNone(self.t.CCSwitchLedger(conn).find_pricing('bad-neg'), '负价被当成有效报价')
        finally:
            conn.close()

    def test_failed_reconciliation_is_not_remembered(self):
        now = int(time.time())
        db = self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into proxy_request_logs values('session:settled', 'r1', '_session', "
                         "'claude', 'session_log', 200, ?, 1000, 100, 0, 0, '0.0075')", (now - 120,))
            conn.execute("update proxy_request_logs set total_cost_usd = '1e999' where request_id = 'session:old'")
        tp = self.write('reconcile.jsonl', [
            line('settled', 1000, 100, 'end_turn', ts=iso_utc(now - 120)),
            line('direct', 2, 3, 'end_turn', ts=iso_utc(now - 1800))])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rcost']], '-')

        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("delete from proxy_request_logs where request_id = 'session:settled'")
            conn.execute("update proxy_request_logs set total_cost_usd = '30' where request_id = 'session:old'")
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertGreater(float(out[IDX['rcost']]), 30.0075)

    def test_failed_late_query_does_not_mark_tail_as_direct(self):
        now = int(time.time())
        db = self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("update proxy_request_logs set total_cost_usd = '1e999'")
        tp = self.write('direct.jsonl', [line('d', 4, 8, 'end_turn', ts=iso_utc(now - 1800))])
        self.run_tok(tp, 'r1', f'relay={db}')
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("update proxy_request_logs set total_cost_usd = '30'")
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rcost']], '30.00022', '读库失败那一轮没能对账的消息仍要自算')

    def test_ledger_adds_decimal_amounts_before_rounding_to_cents(self):
        now = int(time.time())
        db = self.make_db(now)
        tp = self.write('half.jsonl', [])
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("update proxy_request_logs set total_cost_usd='0.03', created_at=?", (now,))
            conn.execute("insert into proxy_request_logs values('extra','r1','p','claude','proxy',"
                         "200,?,1,1,0,0,'0.005')", (now,))
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        for key in ('rcost', 'rtoday'):
            self.assertEqual(out[IDX[key]], '0.0350')

    def test_ledger_amount_is_rounded_only_at_display(self):
        now = int(time.time())
        db = self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("update proxy_request_logs set total_cost_usd='1.23496', created_at=?", (now,))
        out = self.fields(self.run_tok(self.write('small.jsonl', []), 'r1', f'relay={db}').stdout)
        for key in ('rcost', 'rtoday'):
            self.assertEqual(out[IDX[key]], '1.23496')

    def test_large_per_million_price_has_finite_message_cost(self):
        row = self.t.Usage('m', True, 10**9, 0, 0, 0, 0, 'm', 0)
        self.assertAlmostEqual(self.t.msg_cost([1e300, 0, 0, 0], row) / Decimal('1e303'), 1)

    def test_nonfinite_tail_cost_hides_ledger_fields(self):
        """账本费用超出可表示范围时隐藏相关字段。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into model_pricing values('claude-huge', 1e308, 25, 0.5, 6.25)")
        c.commit()
        c.close()
        o = json.loads(line('mhuge', 10 ** 9, 0, 'end_turn', ts=iso_utc(now - 60)))
        o['message']['model'] = 'claude-huge'
        tp = self.write('rp.jsonl', [json.dumps(o)])
        r = self.run_tok(tp, 'r1', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out, '非有限的尾部费用让整个会话不出数')
        self.assertNotIn('inf', ' '.join(out), '费用字段里出现了 inf')
        self.assertEqual(out[IDX['rcost']], '-', '会话费用非有限时仍输出了 inf / 被当成 0')
        self.assertEqual(out[IDX['rtoday']], '-', '今日费用非有限时仍输出了 inf / 被当成 0')

    def test_indeterminate_ledger_sum_does_not_report_zero(self):
        now = int(time.time())
        db = self.make_db(now)
        tp = self.write('indeterminate.jsonl', [line('m', 1000, 100, 'end_turn', ts=iso_utc(now))])
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            for cost in ('1e999', '-1e999'):
                conn.execute("insert into proxy_request_logs values(?, 'r1', 'p', 'claude', 'proxy', "
                             "200, ?, 1, 1, 0, 0, ?)", (cost, now, cost))
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rcost']], '-')
        self.assertEqual(out[IDX['rtoday']], '-')
        self.assertEqual(out[IDX['msgs']], '1')

    def test_proxy_matching_honours_timestamp_offset(self):
        now = int(time.time())
        db = self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into proxy_request_logs values('proxy', 'r1', 'p', 'claude', 'proxy', "
                         "200, ?, 1000, 100, 0, 0, '1')", (now,))
        # 与代理记录同一时刻，transcript 以 UTC+8 写出。
        stamp = time.strftime('%Y-%m-%dT%H:%M:%S.123456789+08:00', time.gmtime(now + 8 * 3600))
        tp = self.write('offset.jsonl', [line('m', 1000, 100, 'end_turn', ts=stamp)])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(float(out[IDX['rcost']]), 31)

    def test_overflowing_session_sum_is_not_treated_as_zero(self):
        """账本 SUM 溢出（两条 1.5e308 相加）时 SQLite 返回 (inf,)：不能当成 0（_ledger_sum
        对非有限值抛错），否则会话费用静默变成 $0.00。行放在昨天，只让会话 SUM 溢出（今日 SUM 不溢出）。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        for i in range(2):
            c.execute("insert into proxy_request_logs values(?, 'r1', 'p', 'claude', 'session_log', 200, ?, "
                      "10, 1, 0, 0, '1.5e308')", (f'ov{i}', now - 86400 * 2))
        c.commit()
        c.close()
        tp = self.write('ovs.jsonl', [line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 60))])
        r = self.run_tok(tp, 'r1', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out, '会话求和溢出让整个会话不出数')
        self.assertNotIn('inf', ' '.join(out), '费用字段里出现了 inf')
        self.assertEqual(out[IDX['rcost']], '-', '账本 SUM 溢出被当成 0')

    def test_overflowing_today_sum_is_not_treated_as_zero(self):
        """别人的会话里两条 1.5e308：本会话账本和仍有限，只有今日 SUM 溢出。今日费用不能
        折成 0（静默 $0.00），由 _ledger_sum 抛错、按读库失败隐藏账本字段。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        for i in range(2):
            c.execute("insert into proxy_request_logs values(?, 'other', 'p', 'claude', 'session_log', 200, ?, "
                      "10, 1, 0, 0, '1.5e308')", (f'ovt{i}', now))
        c.commit()
        c.close()
        tp = self.write('ovt.jsonl', [line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 86400 * 2))])
        r = self.run_tok(tp, 'r1', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out, '今日求和溢出让整个会话不出数')
        self.assertNotIn('inf', ' '.join(out), '费用字段里出现了 inf')
        self.assertEqual(out[IDX['rtoday']], '-', '今日 SUM 溢出被当成 0')
        self.assertEqual(out[IDX['rcost']], '-', '读库失败时账本字段应一起隐藏')

    def test_overflowing_rollup_sum_is_not_treated_as_zero(self):
        """今日费用还包含 usage_daily_rollups：汇总表的 SUM 溢出同样按读库失败处理。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute('create table usage_daily_rollups(provider_id text, app_type text, date text, '
                  'total_cost_usd text)')
        day = time.strftime('%Y-%m-%d', time.localtime(now))
        for i in range(2):
            c.execute("insert into usage_daily_rollups values('p', 'claude', ?, '1.5e308')", (day,))
        c.commit()
        c.close()
        tp = self.write('ovr.jsonl', [line('m1', 1000, 100, 'end_turn', ts=iso_utc(now - 86400 * 2))])
        r = self.run_tok(tp, 'r1', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(out, '汇总求和溢出让整个会话不出数')
        self.assertNotIn('inf', ' '.join(out), '费用字段里出现了 inf')
        self.assertEqual(out[IDX['rtoday']], '-', '汇总 SUM 溢出被当成 0')

    def test_unreadable_db_hides_turn_instead_of_freezing_it(self):
        """库读不了时本轮花费的记录停在上一次账本读数：不能把旧差额当现值输出（bash 侧每轮都
        刷新 .ts，陈旧判据拦不住它）；也不能改喂 stdin 费用（两种来源的金额不能相减）。"""
        now = int(time.time())
        db = self.make_db(now)
        tp = self.write('fz.jsonl', [line('m1', 1, 1, 'end_turn')])
        self.run_tok(tp, 'fz', f'relay={db}', 'pid=a')               # 记下起点（账本金额 30，不是 0：本轮不显示）
        st = self.state('fz')
        self.assertEqual((type(st['turn']['last_un']), st['turn']['last_un']), (int, 0), '没有候选消息时不确定数是整数 0')
        st['turn']['t'] -= 30                                         # 新账本行的时间要落在上次采样之后
        self.put_state('fz', st)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into proxy_request_logs values('r2', 'fz', 'p', 'claude', 'proxy', "
                         "200, ?, 1, 1, 0, 0, '4')", (now,))
        out = self.fields(self.run_tok(tp, 'fz', f'relay={db}', 'pid=b').stdout)
        self.assertEqual(out[IDX['turn']], '4.0000', '前提：库可读时给得出本轮花费')
        os.rename(db, db + '.bak')
        with open(db, 'w') as f:
            f.write('not a db')
        out = self.fields(self.run_tok(tp, 'fz', f'relay={db}', 'pid=b', 'cost=999').stdout)
        self.assertEqual(out[IDX['turn']], '-', '读库失败时输出了冻结的旧差额')
        self.assertLess(Decimal(self.state('fz')['turn']['last']), 100, '读库失败时改喂了 stdin 费用')

    def test_db_path_with_url_metacharacters_stays_read_only(self):
        """库路径拼进 URI：# / ? 会截断 mode=ro，SQLite 改以读写方式打开截断后的路径（约束 7）。"""
        now = int(time.time())
        sub = os.path.join(self.d, 'a#b?c')
        os.makedirs(sub)
        db = os.path.join(sub, 'cc.db')
        os.rename(self.make_db(now), db)
        tp = self.write('ro.jsonl', [line('m1', 1000, 100, 'end_turn')])
        out = self.fields(self.run_tok(tp, 'ro', f'relay={db}').stdout)
        self.assertNotEqual(out[IDX['rcost']], '-', '路径带 # ? 的库读不出账本')
        r = subprocess.run([sys.executable, PATH, '--provider-state', db], capture_output=True, text=True,
                           env=self.env, timeout=60)
        self.assertTrue(r.stdout.strip(), '探针读不出路径带 # ? 的库')
        self.assertEqual(sorted(os.listdir(self.d)), sorted(['a#b?c', 'claude-statusline-ro.json', 'claude-sl-vol-ro.json', 'ro.jsonl']),
                         '在截断后的路径上建出了新文件（读写打开）')

    def test_double_slash_db_path_reads_and_stays_read_only(self):
        """HOME=/ 时 CCSWITCH_DB 是「//.cc-switch/…」：路径以 // 开头若写成「file:」+ 路径，
        // 会被当成 URI 的主机名（invalid uri authority），账本整轮读不出。"""
        now = int(time.time())
        db = '/' + self.make_db(now)               # 绝对路径前再加一个 / → //…
        tp = self.write('ds.jsonl', [line('m1', 1000, 100, 'end_turn')])
        out = self.fields(self.run_tok(tp, 'ds', f'relay={db}').stdout)
        self.assertNotEqual(out[IDX['rcost']], '-', '路径以 // 开头的库读不出账本')
        r = subprocess.run([sys.executable, PATH, '--provider-state', db], capture_output=True, text=True,
                           env=self.env, timeout=60)
        self.assertTrue(r.stdout.strip(), '探针读不出路径以 // 开头的库')
        # 仍只读打开：同一 URI 上写必须被拒绝（读写打开会在地址前多出的 / 上另建库）
        conn = sqlite3.connect(self.t.ro_uri(db), uri=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("insert into providers values('x', 'claude', 1, '1', '')")
        finally:
            conn.close()
        self.assertEqual(sorted(os.listdir(self.d)), sorted(['cc.db', 'claude-statusline-ds.json', 'claude-sl-vol-ds.json', 'ds.jsonl']),
                         '在双斜杠路径上建出了新文件（读写打开）')

    def test_ledger_reads_share_one_snapshot(self):
        """账本的几条 SELECT 要在同一个读事务里：autocommit 下每条各看各的已提交状态，CC Switch
        在「是否已入账」与「求和」之间提交一批会话日志时，同一批消息会被账本与自算尾部各算一次。"""
        import sqlite3 as real
        now = int(time.time())
        db = self.make_db(now)
        seen = []

        class Shim:
            def __getattr__(self, k):
                return getattr(real, k)

            def connect(self, *a, **kw):
                c = real.connect(*a, **kw)
                c.set_trace_callback(seen.append)
                return c
        self.t.sqlite3 = Shim()
        st = self.t.new_state()
        st.add(self.t.Usage('m1', True, 1, 1, 0, 0, 0, 'claude-opus-5-5', now - 60), True)
        self.assertIsNotNone(self.t.ccswitch_bill(db, 'r1', st, self.t.Turn(st), now))
        selects = [i for i, q in enumerate(seen) if q.lstrip().upper().startswith('SELECT')]
        self.assertTrue(selects)
        self.assertTrue(seen[0].strip().upper().startswith('BEGIN'), seen[:2])

    def test_today_counts_headless_claude_not_codex(self):
        """今日按 app_type 统计：没渲染过状态栏的 Claude 会话（无头）也计入，Codex 不计。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into proxy_request_logs values('h1', 'headless-sid', '_session', 'claude', 'session_log', "
                  "200, ?, 10, 1, 0, 0, '2.5')", (now,))
        c.execute("insert into proxy_request_logs values('c1', 'codex-sid', 'codex-provider', 'codex', 'codex_session', "
                  "200, ?, 10, 1, 0, 0, '9')", (now,))
        c.commit()
        c.close()
        tp = self.write('i.jsonl', [line('m1', 1, 1, 'end_turn')])
        out = self.fields(self.run_tok(tp, 'r3', f'relay={db}').stdout)
        # 今日 = 本会话账本 0 + 无头 Claude 2.5 + 本会话尾部 0.00003（四位小数下不可见），Codex 的 9 排除
        self.assertAlmostEqual(float(out[IDX['rtoday']]), 2.5, places=4)

    def test_proxy_rows_dedup_only_claude(self):
        """代理已记账的消息不重复自算；Codex 的同 token 行不能顶替 Claude 消息。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into proxy_request_logs values('p1', 'r2', 'B', 'claude', NULL, 200, ?, 2000, 200, 0, 0, '0.5')",
                  (now - 60,))
        c.execute("insert into proxy_request_logs values('p2', 'cx', 'codex-provider', 'codex', 'proxy', 200, ?, 3000, 300, 0, 0, '9')",
                  (now - 60,))
        c.commit()
        c.close()
        ts = iso_utc(now - 60)
        tp = self.write('h.jsonl', [line('mprox', 2000, 200, 'end_turn', ts=ts),
                                    line('mcodex', 3000, 300, 'end_turn', ts=ts)])
        out = self.fields(self.run_tok(tp, 'r2', f'relay={db}').stdout)
        self.assertAlmostEqual(float(out[IDX['rcost']]), 0.5 + (3000 * 5 + 300 * 25) / 1e6, places=6)

    def test_pricing_candidates(self):
        c = self.t.pricing_candidates
        self.assertIn('claude-opus-5-5', c('anthropic/claude-opus-5-5-20261001[1m]'))
        self.assertIn('claude-sonnet-5-5', c('Claude-Sonnet-5-5@20261001'))
        self.assertEqual(c('unknown'), [])

    def test_six_digit_date_suffix_falls_back_to_base_model(self):
        """日期后缀有 8 位与 6 位（YYMMDD）两种写法：6 位那条只认月 1–12、日 1–31。
        只认 8 位时，带 6 位日期的模型名查不到基础模型的报价，整条消息被算成未计价。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into model_pricing values('claude-sonnet-4', 3, 15, 0.3, 3.75)")
        c.commit()
        c.close()
        o = json.loads(line('m6', 1000, 100, 'end_turn', ts=iso_utc(now - 60)))
        o['message']['model'] = 'claude-sonnet-4-261001'
        tp = self.write('d6.jsonl', [json.dumps(o)])
        out = self.fields(self.run_tok(tp, 'r6', f'relay={db}').stdout)
        self.assertEqual(out[IDX['runpriced']], '0', '6 位日期后缀没有回落到基础模型')
        self.assertAlmostEqual(float(out[IDX['rcost']]), (1000 * 3 + 100 * 15) / 1e6, places=6,
                               msg='6 位日期后缀查不到基础模型的报价，尾部被当成免费')

    def test_prefix_fallback_covers_o1_o3_names(self):
        """o1 / o3 系列只有一段后缀（o3-mini），不像 claude-* 要 3 个连字符：缺这条分支时
        价格表里的 o3-mini-2025-01-31 永远匹配不到，整轮都算未计价。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into model_pricing values('o3-mini-2025-01-31', 1, 4, 0.1, 1.25)")
        c.commit()
        c.close()
        conn = sqlite3.connect(db)
        try:
            self.assertIsNotNone(self.t.CCSwitchLedger(conn).find_pricing('o3-mini'),
                                 'o3-mini 没有走 LIKE 前缀回落')
        finally:
            conn.close()
        self.assertTrue(self.t.prefix_ok('o3-mini'))
        self.assertTrue(self.t.prefix_ok('o1-preview'))
        self.assertFalse(self.t.prefix_ok('o3'), '没有连字符的家族名不是完整模型名')
        self.assertFalse(self.t.prefix_ok('claude-opus'), 'claude-* 至少要 3 个连字符')

    def test_one_hour_cache_write_costs_1_6x_the_5m_price(self):
        """calculator.rs 的规则（文档 4）：1h 缓存写入按 5m 单价 ×1.6 计价；且 1h 的 token
        数不能超过缓存写入总数（min(cw1, cw)）——超了会让 (cw - cw1) 变成负数，把写缓存
        算成负花费，会话花费凭空变少。"""
        p = [5.0, 25.0, 0.5, 6.25]
        priced = lambda inp, out, cr, cw, cw1: self.t.msg_cost(
            p, self.t.Usage('m', True, inp, out, cw, cr, cw1, 'claude-opus-5-5', 0))
        self.assertAlmostEqual(priced(0, 0, 0, 1000000, 1000000), 10.0, places=6,
                               msg='1h 缓存写入应按 6.25 × 1.6 = $10/M')
        self.assertAlmostEqual(priced(0, 0, 0, 0, 0), 0.0, places=9)
        self.assertAlmostEqual(priced(1000, 100, 2000, 0, 0),
                               Decimal('0.0085'), places=9)
        self.assertAlmostEqual(priced(0, 0, 0, 1000000, 3000000), 10.0, places=6,
                               msg='cw1 超过 cw 时应按 cw 截住，不能算出负数')

    def test_unpriced_messages_are_counted_from_ledger_and_tail(self):
        """runpriced（`+` 下限标记的来源）= 账本里记了 token 却费用为 0 的行 + 尾部里查不到
        价格的消息。两处都要计：只算账本时尾部那些没价格的消息被静默当成免费，
        只算尾部时账本里的零费用行也被当成免费。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into proxy_request_logs values('z0', 'r1', 'B', 'claude', 'proxy', 200, ?, 5, 5, 0, 0, '0')",
                  (now - 60,))                 # 账本：有 token、费用 0 → 未计价 1
        c.commit()
        c.close()
        o = json.loads(line('mystery', 1000, 100, 'end_turn', ts=iso_utc(now - 60)))
        o['message']['model'] = 'mystery-9'       # 价格表里查不到 → 尾部未计价 1
        tp = self.write('up.jsonl', [json.dumps(o)])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['runpriced']], '2', '账本零费用行 + 尾部无价格消息各算 1 条')
        self.assertAlmostEqual(float(out[IDX['rcost']]), 30.0, places=6,
                               msg='无价格的消息不能凭空折算出花费')

    def test_cache_only_usage_with_unknown_price_is_unpriced(self):
        now = int(time.time())
        db = self.make_db(now)
        o = json.loads(line('m0', 0, 0, 'end_turn', ts=iso_utc(now - 60)))
        o['message']['usage']['cache_read_input_tokens'] = 1000
        o['message']['model'] = 'mystery-9'       # 价格表里查不到，且 in + out = 0
        tp = self.write('u0.jsonl', [json.dumps(o)])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['runpriced']], '1', '纯缓存消息也有费用')

    def test_tail_today_excludes_messages_before_local_midnight(self):
        """今日尾部只算本地零点之后的消息：昨天（甚至更早）未入账的消息属于昨日花费，
        算进今日会让「剩余预算」凭空缩水。总额（rcost）仍然包含它。"""
        now = int(time.time())
        db = self.make_db(now)
        ts = iso_utc(now - 2 * 86400)
        tp = self.write('tt.jsonl', [line('mold', 1000, 100, 'end_turn', ts=ts)])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertAlmostEqual(float(out[IDX['rcost']]), 30 + 0.0075, places=6,
                               msg='前提：旧消息仍在未入账尾部里')
        self.assertEqual(out[IDX['rtoday']], '0.0000', '昨天的尾部被算进了今日')

    def test_find_pricing_escapes_like_wildcards_and_zero_replacement_is_not_charged(self):
        """LIKE 前缀匹配必须转义 _ / %；重复 mid 被全零行替换后不再计费；布尔日限额被拒。"""
        now = int(time.time())
        db = self.make_db(now)
        c = sqlite3.connect(db)
        c.execute("insert into model_pricing values('qwen-2x5-coder-instruct', 9, 9, 0, 0)")
        c.commit()
        c.close()
        conn = sqlite3.connect(db)
        try:
            self.assertIsNone(self.t.CCSwitchLedger(conn).find_pricing('qwen-2_5-coder'),
                              '_ 被当作 SQLite LIKE 单字符通配符误匹配了其他模型')
        finally:
            conn.close()
        self.assertEqual(self.t.limit_state(None, '{"limitDailyUsd": true}'), ('bad', None))
        ts = iso_utc(now - 60)
        tp = self.write('zrep.jsonl', [line('m1', 100, 10, None, ts=ts),
                                       line('m1', 0, 0, 'end_turn', ts=ts)])
        out = self.fields(self.run_tok(tp, 'r1', f'relay={db}').stdout)
        self.assertEqual((out[IDX['rcost']], out[IDX['msgs']]), ('30.0000', '1'), '被全零行替换后仍按旧用量计费')

    def test_parse_ts_tolerates_zone_suffixes(self):
        """%z 认不出的写法：纯小时偏移补成 ±HH00，小写 z 同 Z，其余后缀按 UTC 读前 19 位
        （v1.0.15 的口径）。带偏移的照常换算，逗号小数秒同点号。"""
        now = int(time.time())
        wall = iso_utc(now)[:19]
        for zone, want in (('', now), ('Z', now), ('+08:00', now - 28800), ('-0330', now + 12600),
                           ('+08', now - 28800), ('-03', now + 10800), ('z', now), ('.5z', now),
                           (' UTC', now), ('?!', now), ('.123+08', now - 28800),
                           (',123456789+08:00', now - 28800)):
            self.assertEqual(self.t.parse_ts(wall + zone), want, zone)
        for bad in (None, wall[:18], 'not a timestamp at all'):
            self.assertIsNone(self.t.parse_ts(bad), bad)

    def test_old_message_with_unrecognised_zone_is_not_counted_today(self):
        """60 天前的消息、时间戳后缀认不出：不能改用扫描时刻——那样它躲过「早于库内最早记录
        不自算」，还被计进今日。"""
        now = int(time.time())
        db = self.make_db(now)                     # 库内最早记录在 5 天前
        wall = iso_utc(now - 86400 * 60)[:19]
        for i, zone in enumerate(('+08', 'z', ' UTC', '?!')):
            with self.subTest(zone=zone):
                sid = f'zone{i}'
                tp = self.write(sid + '.jsonl', [line('m60', 1000, 100, 'end_turn', ts=wall + zone)])
                out = self.fields(self.run_tok(tp, sid, f'relay={db}').stdout)
                self.assertEqual((out[IDX['rcost']], out[IDX['rtoday']]), ('0.0000', '0.0000'))

    def test_overflowing_tail_from_yesterday_hides_session_cost(self):
        """尾部自算溢出、且那条消息在昨天：今日合计不含它，只有会话合计非有限，同样要隐藏。"""
        now = int(time.time())
        db = self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into model_pricing values('claude-huge', 1e308, 25, 0.5, 6.25)")
        o = json.loads(line('mhuge', 10 ** 9, 0, 'end_turn', ts=iso_utc(self.t.day_bounds(now)[0] - 3600)))
        o['message']['model'] = 'claude-huge'
        out = self.fields(self.run_tok(self.write('ry.jsonl', [json.dumps(o)]), 'ry', f'relay={db}').stdout)
        self.assertTrue(out, '非有限的尾部费用让整个会话不出数')
        self.assertNotIn('inf', ' '.join(out).lower(), '费用字段里出现了 inf')
        self.assertEqual(out[IDX['rcost']], '-', '会话费用非有限时仍被输出')

    def test_today_total_overflowing_only_after_adding_rollup(self):
        """明细与当日汇总各自有限（1.5e308），相加才溢出：合计同样按读库失败处理。"""
        now = int(time.time())
        db = self.make_db(now)
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into proxy_request_logs values('big', 'other', 'p', 'claude', 'proxy', 200, ?, "
                         "1, 1, 0, 0, '1.5e308')", (now,))
            conn.execute('create table usage_daily_rollups(provider_id text, app_type text, date text, '
                         'total_cost_usd text)')
            conn.execute("insert into usage_daily_rollups values('p', 'claude', ?, '1.5e308')",
                         (time.strftime('%Y-%m-%d', time.localtime(now)),))
        out = self.fields(self.run_tok(self.write('rs2.jsonl', []), 'rs2', f'relay={db}').stdout)
        self.assertTrue(out, '今日合计溢出让整个会话不出数')
        self.assertNotIn('inf', ' '.join(out).lower(), '费用字段里出现了 inf')
        self.assertEqual(out[IDX['rtoday']], '-', '今日合计非有限时仍被输出')


class DailyLimit(Base):
    """日限额口径：与 CC Switch check_provider_limits 一致——只算当前供应商可归属的行。

    上游 v4.0.21：限额在 providers.meta.limitDailyUsd（旧库只有 limit_daily_usd 列）；
    今日 = proxy_request_logs + usage_daily_rollups 中 provider_id=当前供应商 的行。
    provider_id='_session' 是会话日志的哨兵，无法归属供应商，上游也不把它算进限额。
    全局今日（无日限额时显示）仍是全部 Claude 行 + 本会话尾部。
    """

    def provider_db(self, now, current=('B',), a_meta=None, b_meta='{"limitDailyUsd":"50"}',
                    a_col='', b_col='', rollup=0.0):
        fd, db = tempfile.mkstemp(dir=self.d, prefix='lim-', suffix='.db')
        os.close(fd)
        c = sqlite3.connect(db)
        c.execute('create table proxy_request_logs(request_id text primary key, session_id text, '
                  'provider_id text, app_type text, data_source text, status_code int, created_at int, '
                  'input_tokens int, output_tokens int, cache_read_tokens int, cache_creation_tokens int, '
                  'total_cost_usd text)')
        c.execute('create table model_pricing(model_id text, input_cost_per_million real, '
                  'output_cost_per_million real, cache_read_cost_per_million real, '
                  'cache_creation_cost_per_million real)')
        c.execute("insert into model_pricing values('claude-opus-5-5', 5, 25, 0.5, 6.25)")
        c.execute('create table providers(id text, app_type text, is_current int, '
                  'limit_daily_usd text, meta text)')
        c.execute("insert into providers values('A','claude',?,?,?)",
                  (1 if 'A' in current else 0, a_col, a_meta))
        c.execute("insert into providers values('B','claude',?,?,?)",
                  (1 if 'B' in current else 0, b_col, b_meta))
        # 用 now 而不是 now-1h：刚过本地零点时，减一小时会落到昨天，测试会误判「今日」
        c.execute("insert into proxy_request_logs values('a1','other','A','claude','proxy',200,?,0,0,0,0,'30')",
                  (now,))
        c.execute("insert into proxy_request_logs values('b1','sess','B','claude','proxy',200,?,0,0,0,0,'5')",
                  (now,))
        c.execute("insert into proxy_request_logs values('s1','direct','_session','claude','session_log',200,?,0,0,0,0,'7')",
                  (now,))
        if rollup:
            c.execute('create table usage_daily_rollups(date text, app_type text, provider_id text, '
                      'total_cost_usd text)')
            c.execute("insert into usage_daily_rollups values(?, 'claude', 'B', ?)",
                      (time.strftime('%Y-%m-%d', time.localtime(now)), str(rollup)))
        c.commit()
        c.close()
        return db

    def test_daily_details_and_rollups_are_scanned_once(self):
        now = int(time.time())
        db = self.provider_db(now, rollup='0.005')
        queries = []
        connect = sqlite3.connect

        def trace(*args, **kwargs):
            c = connect(*args, **kwargs)
            c.set_trace_callback(queries.append)
            return c

        st = self.t.new_state()
        with mock.patch.object(self.t.sqlite3, 'connect', trace):
            bill = self.t.ccswitch_bill(db, 'sess', st, self.t.Turn(st), now)
        self.assertEqual((bill.today, bill.today_all), (Decimal('5.005'), Decimal('42.005')))
        self.assertEqual(sum('created_at >=' in q for q in queries), 1, queries)
        self.assertEqual(sum('FROM usage_daily_rollups' in q for q in queries), 1, queries)

    def test_half_cent_from_daily_rollup_is_preserved(self):
        now = int(time.time())
        db = self.provider_db(now, rollup='0.005')
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("update proxy_request_logs set total_cost_usd='0.03' where request_id='b1'")
        out = self.fields(self.run_tok(self.write('half.jsonl', []), 'sess', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rtoday']], '0.0350')

    def test_limit_uses_current_provider_only(self):
        """当前供应商 B 今日 $5；全局今日 $42（A $30 + B $5 + _session $7）。"""
        now = int(time.time())
        db = self.provider_db(now)
        tp = self.write('lim1.jsonl', [])
        out = self.fields(self.run_tok(tp, 'l1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rdate']], time.strftime('%Y%m%d', time.localtime(now)))
        self.assertEqual(out[IDX['rtoday']], '5.0000', '日限额分子只能是当前供应商可归属费用')
        self.assertEqual(out[IDX['rlimit']], '50.0000')
        # 无日限额时 today 项回到全局口径（DECISIONS「今日花费」）
        db2 = self.provider_db(now, b_meta='{}')
        tp2 = self.write('lim2.jsonl', [])
        out2 = self.fields(self.run_tok(tp2, 'l2', f'relay={db2}').stdout)
        self.assertEqual(out2[IDX['rtoday']], '42.0000')
        self.assertEqual(out2[IDX['rlimit']], '-')

    def test_unattributable_provider_hides_limit_and_retains_global_total(self):
        now = int(time.time())
        db = self.provider_db(now)
        tp = self.write('unknown-provider.jsonl', [])
        for pid in (None, '', '  ', '_session'):
            with self.subTest(pid=pid):
                conn = sqlite3.connect(db)
                try:
                    conn.execute('update providers set id=? where is_current=1', (pid,))
                    conn.commit()
                finally:
                    conn.close()
                out = self.fields(self.run_tok(tp, 'unattributed', f'relay={db}').stdout)
                self.assertEqual([out[IDX[k]] for k in ('rtoday', 'rlimit', 'dlv', 'dout')],
                                 ['42.0000', '-', '-', '-'])
                self.assertTrue(self.probe(db).endswith('\t1\tunattributed\n'))

    def test_provider_today_ignores_other_app_types(self):
        """provider 主键是 (id, app_type)：codex 与 claude 可能共用 id。明细与 rollup 两条查询
        少了 app_type = 'claude'，codex 的今日用量会混进日限额的分子（这里 7 会变成 147）。"""
        now = int(time.time())
        db = self.provider_db(now, rollup=2.0)      # 当前供应商 B：claude 明细 5 + claude rollup 2
        c = sqlite3.connect(db)
        c.execute("insert into proxy_request_logs values('x1','codex','B','codex','proxy',200,?,0,0,0,0,'40')",
                  (now,))
        c.execute("insert into usage_daily_rollups values(?, 'codex', 'B', '100')",
                  (time.strftime('%Y-%m-%d', time.localtime(now)),))
        c.commit()
        c.close()
        tp = self.write('lim_app.jsonl', [])
        out = self.fields(self.run_tok(tp, 'lapp', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rtoday']], '7.0000', '其它 app_type 的用量混进了日限额分子')

    def test_huge_daily_limit_is_treated_as_unset(self):
        """limitDailyUsd 是 401 位整数：float() 抛 OverflowError（不只 TypeError/ValueError），
        按「没有限额」处理。漏掉时整轮账本与 --provider-state 探针都无输出。"""
        now = int(time.time())
        huge = json.dumps({'limitDailyUsd': 10 ** 400})
        db = self.provider_db(now, b_meta=huge)
        tp = self.write('rl.jsonl', [])
        r = self.run_tok(tp, 'rl', f'relay={db}')
        out = self.fields(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertNotEqual(out[IDX['rcost']], '-', '超大日限额让整轮账本失败')
        self.assertEqual(out[IDX['rlimit']], '-')
        self.assertEqual([out[IDX['dlv']], out[IDX['dout']]], ['-', '-'])
        probe = self.probe(db).rstrip('\n')
        self.assertTrue(probe, '超大日限额让 --provider-state 探针无输出')
        self.assertTrue(probe.endswith('\tbad'), probe)

    def test_limit_meta_wins_over_legacy_column(self):
        now = int(time.time())
        db = self.provider_db(now, b_meta='{"limitDailyUsd":"50"}', b_col='60')
        tp = self.write('lim3.jsonl', [])
        out = self.fields(self.run_tok(tp, 'l3', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rlimit']], '50.0000')

    def test_limit_hidden_when_unknown(self):
        """多个 current / 限额值损坏：不猜、不显示、不外推。未知不能当 0。"""
        now = int(time.time())
        db = self.provider_db(now, current=('A', 'B'), b_meta='{}', a_col='20', b_col='50')
        tp = self.write('lim4.jsonl', [])
        out = self.fields(self.run_tok(tp, 'l4', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rlimit']], '-')
        self.assertEqual(out[IDX['dlv']], '-')
        self.assertEqual(out[IDX['dout']], '-')
        self.assertEqual(out[IDX['rtoday']], '42.0000')
        db2 = self.provider_db(now, b_meta='{"limitDailyUsd":"abc"}', b_col='50')
        out2 = self.fields(self.run_tok(tp, 'l5', f'relay={db2}').stdout)
        self.assertEqual(out2[IDX['rlimit']], '-', 'meta 明确写了非法值时不回落到旧列')
        self.assertEqual(out2[IDX['dlv']], '-')
        for i, bad in enumerate(('not json', '[]', 'null')):
            db3 = self.provider_db(now, b_meta=bad, b_col='50')
            out3 = self.fields(self.run_tok(tp, f'l5b{i}', f'relay={db3}').stdout)
            self.assertEqual(out3[IDX['rlimit']], '-', f'meta={bad!r} 时不应回落旧列')

    def test_limit_hidden_on_rollup_schema_drift(self):
        """汇总表存在但列漂移 = 未知，不能当 0（否则限额分子偏小、预测错误）。"""
        now = int(time.time())
        db = self.provider_db(now)
        c = sqlite3.connect(db)
        c.execute('create table usage_daily_rollups(date text, provider_id text)')  # 缺 total_cost_usd
        c.commit()
        c.close()
        tp = self.write('lim7.jsonl', [])
        out = self.fields(self.run_tok(tp, 'l8', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rlimit']], '-')
        self.assertEqual(out[IDX['dlv']], '-')
        self.assertEqual(out[IDX['rtoday']], '-')
        self.assertNotEqual(out[IDX['rcost']], '-')

    def test_limit_includes_rollup_excludes_tail(self):
        """日限额分子含 usage_daily_rollups；不含尚未入账的尾部（尾部将记为 _session）。"""
        now = int(time.time())
        db = self.provider_db(now, rollup=2.0)
        ts = iso_utc(now)
        tp = self.write('lim5.jsonl', [line('mt', 1000, 100, 'end_turn', ts=ts)])
        out = self.fields(self.run_tok(tp, 'l6', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rtoday']], '7.0000', 'B 的 $5 + rollup $2；尾部不计入限额分子')
        self.assertAlmostEqual(float(out[IDX['rcost']]), (1000 * 5 + 100 * 25) / 1e6, places=6)

    def test_day_tracker_resets_on_provider_switch(self):
        now = int(time.time())
        db = self.provider_db(now, a_meta='{"limitDailyUsd":"20"}',
                              b_meta='{"limitDailyUsd":"50"}')
        tp = self.write('lim6.jsonl', [])
        out1 = self.fields(self.run_tok(tp, 'l7', f'relay={db}').stdout)
        self.assertEqual((out1[IDX['rtoday']], out1[IDX['rlimit']]), ('5.0000', '50.0000'))
        ep1 = self.state('l7')['trk']['day']['ep']
        self.assertTrue(str(ep1).endswith(':B'))
        c = sqlite3.connect(db)
        c.execute("update providers set is_current = (id = 'A')")
        c.commit()
        c.close()
        out2 = self.fields(self.run_tok(tp, 'l7', f'relay={db}').stdout)
        self.assertEqual((out2[IDX['rtoday']], out2[IDX['rlimit']]), ('30.0000', '20.0000'))
        ep2 = self.state('l7')['trk']['day']['ep']
        self.assertTrue(str(ep2).endswith(':A'))
        self.assertNotEqual(ep1, ep2, '切换供应商必须重置日速率追踪，不能把两家的速率混在一起')

    def test_next_midnight_charges_do_not_consume_todays_budget(self):
        now = int(time.time())
        db = self.provider_db(now)
        tomorrow = self.t.day_bounds(now)[1]
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("insert into proxy_request_logs values('next','sess','B','claude','proxy',"
                         "200,?,0,0,0,0,'19')", (tomorrow,))
        st = self.t.new_state()
        st.add(self.t.Usage('pending', True, 1000, 100, 0, 0, 0, 'claude-opus-5-5', tomorrow), True)
        bill = self.t.ccswitch_bill(db, 'sess', st, self.t.Turn(st), now)
        self.assertEqual(bill.total, Decimal('24.0075'))
        self.assertEqual(bill.today, 5)
        self.assertEqual(bill.today_all, 42)

    def test_ledger_distinguishes_global_cur_unattr(self):
        """返回值必须同时保留三个口径，供展示层选择；unattr 不能悄悄并进 cur。"""
        now = int(time.time())
        db = self.provider_db(now)
        st = self.t.new_state()
        bill = self.t.ccswitch_bill(db, 'nobody', st, self.t.Turn(st), now)
        self.assertAlmostEqual(bill.today_all, 42, places=6)
        self.assertAlmostEqual(bill.today, 5, places=6)
        self.assertAlmostEqual(bill.today_all - bill.today, 37, places=6,
                               msg='不可归属 = 全局 - 当前供应商（其它供应商 + _session + 尾部）')

    def test_today_global_includes_daily_rollups(self):
        """无日限额时 today_global 同样累加当日 usage_daily_rollups，与 provider_today 同口径。"""
        now = int(time.time())
        db = self.provider_db(now, b_meta='{}', rollup=11.5)
        tp = self.write('glob_roll.jsonl', [])
        out = self.fields(self.run_tok(tp, 'gr1', f'relay={db}').stdout)
        self.assertEqual(out[IDX['rtoday']], '53.5000', 'today_global 漏算了当日 usage_daily_rollups')

    def test_provider_today_rejects_sum_overflowing_after_rollup(self):
        """当前供应商的明细与当日汇总各自有限、相加溢出：不能把 inf 当作日限额的分子。"""
        now = int(time.time())
        db = self.provider_db(now, rollup=1.5e308)
        midnight, tomorrow = self.t.day_bounds(now)
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute("update proxy_request_logs set total_cost_usd = '1.5e308' where request_id = 'b1'")
            with self.assertRaises(ValueError):
                self.t.CCSwitchLedger(conn).today_totals('B', midnight, tomorrow,
                                    time.strftime('%Y-%m-%d', time.localtime(now)), self.t.Decimal(0))

    def test_legacy_providers_table_without_meta_column(self):
        """旧版 CC Switch 库的 providers 表没有 meta 列：回落读 limit_daily_usd 列，日限额照常
        生效。回落分支直接放弃时，限额与当前供应商一起丢，today 退回全局口径。"""
        now = int(time.time())
        db = self.provider_db(now, b_col='40')
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            # 重建成没有 meta 列的表（不用 DROP COLUMN：SQLite 3.35 才有）
            conn.execute('create table legacy as select id, app_type, is_current, limit_daily_usd from providers')
            conn.execute('drop table providers')
            conn.execute('alter table legacy rename to providers')
        tp = self.write('legacy.jsonl', [])
        out = self.fields(self.run_tok(tp, 'legacy', f'relay={db}').stdout)
        self.assertEqual([out[IDX['rtoday']], out[IDX['rlimit']]], ['5.0000', '40.0000'],
                         '没有 meta 列的旧库没有回落读 limit_daily_usd 列')
        self.assertTrue(self.probe(db).endswith('\t1\tok\n'), self.probe(db))

    def probe(self, db):
        return subprocess.run([sys.executable, PATH, '--provider-state', db],
                              capture_output=True, text=True, env=self.env, timeout=60).stdout

    def test_provider_probe_reports_what_the_renderer_would_use(self):
        """--provider-state：诊断工具问「限额口径能不能确定」，答案来自渲染用的同一段代码。"""
        now = int(time.time())
        cases = [(dict(), '1\tok'),
                 (dict(current=()), '0\t-'),
                 (dict(current=('A', 'B')), '2\t-'),
                 (dict(b_meta=None, b_col=None), '1\tnone'),
                 (dict(b_meta='{"limitDailyUsd":"abc"}'), '1\tbad'),
                 (dict(b_meta='not json'), '1\tbad'),
                 (dict(b_meta='{}', b_col='12.5'), '1\tok')]
        for kw, want in cases:
            out = self.probe(self.provider_db(now, **kw)).rstrip('\n')
            n, rest = out.split('\t', 1)
            self.assertTrue(n.isdigit() and int(n) > 0, out)
            self.assertEqual(rest, want, kw)
        self.assertEqual(self.probe(os.path.join(self.d, 'nope.db')), '', '打不开的库应当无输出')


class Bills(Base):
    """三个计价来源对一次刷新给同一种账单（Bill）；本轮花费、日限额追踪器与缓存只认账单。"""

    def test_every_source_answers_with_the_same_bill(self):
        now = int(time.time())
        midnight, tomorrow = self.t.day_bounds(now)
        st = self.t.new_state()
        st.add(self.t.Usage('m', True, 1000, 100, 0, 0, 0, 'claude-opus-5-5', now), True)
        turn = self.t.Turn(st)

        def local(**kv):
            with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': os.path.join(self.d, 'cfg')}):
                return self.t.local_bill(st, turn, now, dict(local='local', **kv), self.t.ScanBudget())

        def ccswitch(**db):
            return self.t.ccswitch_bill(DailyLimit.provider_db(self, now, **db), 'sess', st, turn, now)

        bills = {'stdin': self.t.stdin_bill(12.5), 'local': local(), 'local+limit': local(budget='9.50'),
                 'ccswitch': ccswitch(b_meta='{}'), 'ccswitch+limit': ccswitch()}
        for name, bill in bills.items():
            with self.subTest(name):
                source, limited = name.split('+')[0], name.endswith('+limit')
                self.assertIsInstance(bill, self.t.Bill)
                self.assertEqual(bill.source, source)
                self.assertIsInstance(bill.total, Decimal)
                self.assertEqual((bill.limit is not None, bill.today is not None, bill.tracker is not None),
                                 (limited,) * 3)
                fields = self.t.bill_fields(bill, now)
                if source == 'stdin':
                    self.assertEqual((bill.basis, bill.dated, fields), (None, None, {}))
                    continue
                self.assertIn(bill.basis, ('estimate', 'ledger', 'mixed'))
                self.assertIn(bill.today_basis, ('estimate', 'ledger'))
                self.assertEqual(bill.day, (midnight, tomorrow))
                self.assertTrue(all(len(entry) == 3 for entry in bill.dated))
                shown = bill.today if limited else bill.today_all
                self.assertEqual((fields['rsource'], fields['rend'], fields['rtoday']),
                                 (source, str(int(tomorrow)), self.t.ledger_amount(shown)))
        self.assertEqual((bills['ccswitch+limit'].today, bills['ccswitch+limit'].today_all, bills['ccswitch+limit'].limit),
                         (5, Decimal('42.0075'), 50))
        # 口径：本地计价都是估算；账本加上没入账的尾部是 mixed / estimate，只有账本行是 ledger
        empty = self.t.new_state()
        booked = self.t.ccswitch_bill(DailyLimit.provider_db(self, now), 'sess', empty, self.t.Turn(empty), now)
        self.assertEqual([(b.basis, b.today_basis) for b in (bills['local'], bills['ccswitch'], booked)],
                         [('estimate', 'estimate'), ('mixed', 'estimate'), ('ledger', 'ledger')])
        # 读不了账本：本地计价仍给一份出错的账单，CC Switch 没有账单
        broken = local(data=self.write('not-a-folder', ['x']))
        self.assertEqual((broken.source, broken.total, broken.limit, broken.partial), ('local', None, None, False))
        self.assertEqual(self.t.bill_fields(broken, now), {'rsource': 'local', 'rstate': 'error'})
        self.assertIsNone(self.t.ccswitch_bill(self.write('not-a-db', ['x']), 'sess', st, turn, now))

    def test_bill_fields(self):
        now = int(time.time())
        bill = self.t.Bill('local', Decimal('1.5'), basis='estimate', dated=[], today_all=Decimal(7),
                           today_basis='estimate', day=(0, 86400.0))
        base = dict(rsource='local', rcost='1.5000', runpriced='0', rtoday='7.0000', rglobal='7.0000',
                    rest='estimate', rgest='estimate', rend='86400',
                    rdate=time.strftime('%Y%m%d', time.localtime(now)))
        cases = (
            (dict(), dict()),
            (dict(limit=Decimal(20), today=Decimal(5)), dict(rtoday='5.0000', rlimit='20.0000')),
            (dict(limit=Decimal(20), today=Decimal(0)), dict(rtoday='0.0000', rlimit='20.0000')),
            (dict(source='ccswitch', basis='mixed', today_basis='ledger'),
             dict(rsource='ccswitch', rest='mixed', rgest='ledger')),
            (dict(basis='ledger'), dict(rest='ledger')),
            (dict(unpriced=2, uncertain=3), dict(runpriced='2', runcertain='1')),
            (dict(partial=True), dict(rpartial='day')),
            (dict(unknown=True), dict(rpartial='unknown')),
            (dict(partial=True, unknown=True), dict(rpartial='both')),
            (dict(alert='possible', state='pending'), dict(ralert='possible', rstate='pending')),
            (dict(today_all=Decimal(0)), dict(rtoday='0.0000', rglobal='0.0000')),
            (dict(today_all=None), dict(rtoday=None, rglobal=None)),
        )
        for change, expected in cases:
            with self.subTest(change=change):
                want = {k: v for k, v in dict(base, **expected).items() if v is not None}
                self.assertEqual(self.t.bill_fields(bill._replace(**change), now), want)

    def test_unfinished_scan_records_the_stdin_spend_but_never_for_a_relay(self):
        """订阅的金额来自 stdin，日志没追平也记下（下一问的起点才对）；设了中转站时不拿它结算——计价来源不同。"""
        tp = self.write('slow.jsonl', [line(f'm{i}', 1, 1, 'end_turn') for i in range(6)])
        for sid, extra, recorded in (('sub', (), True), ('rel', ('relay=' + os.path.join(self.d, 'no.db'),), False),
                                     ('loc', ('local=local',), False)):
            with self.subTest(sid), mock.patch.object(self.t, 'MAX_CHUNK', 100), \
                    mock.patch.object(self.t, 'TIME_BUDGET', 1e-9), mock.patch.object(self.t, 'emit') as emit, \
                    mock.patch.object(sys, 'argv', ['tok', tp, sid, 'cost=3', 'pid=a', *extra]):
                self.t.main()
                emit.assert_not_called()
                turn = self.state(sid).get('turn')
                self.assertEqual(turn and (turn['ep'], Decimal(turn['last'])), ('stdin', 3) if recorded else None)


class RawOut:
    """记下每一次写入的假 stdout；buffer 指向自己，文本层与字节层的写入都落在 chunks 里。"""

    def __init__(self):
        self.buffer = self
        self.chunks = []

    def write(self, data):
        self.chunks.append(data)
        return len(data)

    def flush(self):
        pass


class OutputEncoding(Base):
    """输出固定 UTF-8、一次写出（12-10）。stdout 的编码随 locale / PYTHONIOENCODING 变时，「用尽」
    或非 ASCII 的 sid / 路径曾让 print 中途抛 UnicodeEncodeError（被约束 3 吞掉），已缓冲的前几行
    照常刷出，渲染脚本拿半截输出覆盖了完整的旧缓存。这里用 PYTHONIOENCODING 模拟非 UTF-8 的
    stdout：不依赖机器上装了哪些 locale，UTF-8 模式下的 python 也同样生效。"""

    def run_raw(self, enc, tp, sid, *args):
        r = subprocess.run([sys.executable, PATH, tp, sid, *args], capture_output=True,
                           env=dict(self.env, PYTHONIOENCODING=enc), timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, b''))
        return r.stdout.split(b'\n')

    def test_exhausted_marker_does_not_truncate_output(self):
        tp = self.write('enc.jsonl', [line('m1', 10, 20, 'end_turn')])
        future = int(time.time()) + 3600
        for enc in ('latin-1', 'ascii', 'gbk'):     # 前两个编不出「用尽」；GBK 编得出，但不是 UTF-8 字节
            with self.subTest(enc=enc):
                lines = self.run_raw(enc, tp, 'enc-' + enc, 'fmt=3', f'q5=100,{future}', f'q7=30,{future}')
                self.assertEqual(lines[0], b'TOK=3')
                self.assertIn('q5out=用尽'.encode('utf-8'), lines)
                self.assertIn(b'msgs=1', lines, '「用尽」之后的字段丢了')
                self.assertEqual(lines[-2:], [b'tp=' + os.fsencode(tp), b''], '输出不是以 tp= 行结尾')

    def test_non_ascii_transcript_path_keeps_the_tp_line(self):
        tp = self.write('项目/log.jsonl', [line('m1', 10, 20, 'end_turn')])
        for enc in ('latin-1', 'ascii'):
            with self.subTest(enc=enc):
                lines = self.run_raw(enc, tp, 'path-' + enc)
                self.assertIn(b'in=10', lines)
                self.assertEqual(lines[-2:], [b'tp=' + os.fsencode(tp), b''], '非 ASCII 路径丢了 tp= 末行')

    def test_non_ascii_session_id_keeps_the_owner_line(self):
        tp = self.write('sid.jsonl', [line('m1', 10, 20, 'end_turn')])
        sid = '会话' * 20                             # 120 字节：超过 89 字节走摘要键，第二行是 sid=
        for enc in ('latin-1', 'ascii'):
            with self.subTest(enc=enc):
                lines = self.run_raw(enc, tp, sid)
                self.assertEqual(lines[:2], [b'TOK=0', b'sid=' + sid.encode('utf-8')])
                self.assertIn(b'in=10', lines, 'sid= 行之后的字段丢了')
                self.assertEqual(lines[-2:], [b'tp=' + os.fsencode(tp), b''])

    def test_output_is_written_in_one_piece(self):
        """要么完整输出、要么不输出：全部行拼好、编码完，再一次写到 stdout 的字节层。逐行写时
        中途任何异常都会留下半截。"""
        tp = self.write('one.jsonl', [line('m1', 10, 20, 'end_turn')])
        out = RawOut()
        with mock.patch.object(sys, 'argv', ['x', tp, 'one', 'fmt=3']), contextlib.redirect_stdout(out):
            self.t.main()
        self.assertEqual(len(out.chunks), 1, out.chunks)
        self.assertIsInstance(out.chunks[0], bytes)
        lines = out.chunks[0].split(b'\n')
        self.assertEqual((lines[0], lines[-2:]), (b'TOK=3', [b'tp=' + os.fsencode(tp), b'']))

    def test_undecodable_argv_bytes_are_written_back_verbatim(self):
        """Linux 的文件名可以是任意字节：argv 里不合法的 UTF-8 字节被解码成代理字符，写出时还原成
        原字节。严格编码会抛错，整份不出，这个会话的缓存就永远写不出来。"""
        out = RawOut()
        with contextlib.redirect_stdout(out):
            self.t.emit(['q5out=用尽', 'tp=/a/\udcff.jsonl'])
        self.assertEqual(out.chunks, ['q5out=用尽\n'.encode('utf-8') + b'tp=/a/\xff.jsonl\n'])

    def test_echoed_arguments_keep_their_original_bytes(self):
        """sid= 与 tp= 是 argv 的回显，bash 侧按字节比对。Linux 的非 UTF-8 locale 下 argv 按 locale
        解码（UTF-8 的「é」读成「Ã©」），直接按 UTF-8 写出就成了另外四个字节：要先按 argv 的解码
        方式（os.fsencode）逆回原字节。macOS 的文件系统编码恒为 UTF-8，这里把 os.fsencode 换成
        Latin-1 来模拟那种环境。"""
        sid = 'Ã©' * 50                              # argv 字节是「é」×50（100 字节，走摘要键）
        tp = self.write('Ã©/log.jsonl', [line('m1', 10, 20, 'end_turn')])
        out = RawOut()
        with mock.patch.object(sys, 'argv', ['x', tp, sid]), contextlib.redirect_stdout(out), \
                mock.patch.object(os, 'fsencode', lambda s: s.encode('latin-1')):
            self.t.main()
        lines = b''.join(out.chunks).split(b'\n')
        self.assertEqual(lines[1], b'sid=' + 'é'.encode('utf-8') * 50)
        self.assertEqual(lines[-2], b'tp=' + tp.encode('latin-1'))
        self.assertEqual(self.state(self.t.session_key('é' * 50))['sid'], 'é' * 50)


class QuotaShare(Base):
    """账号级额度共享（12-16）：5h / 7d 额度是账号级的，但每个会话只在自己收到 API 响应时才拿到新读数。
    共享文件 claude-sl-quota-<7d 重置时刻>.cache 一行 tab 分隔：5h 重置 / 5h 百分比 / 7d 百分比（没有 5h 时两项写 -）。"""

    def setUp(self):
        super().setUp()
        now = int(time.time())
        self.r5, self.r7 = now + 2 * 3600 + 600, now + 3 * 86400 + 600
        self.tp = self.write('q.jsonl', [line('a', 1, 1, 'end_turn')])

    def raw_go(self, sid, q5=None, q7=None, r5=None, r7=None, expired5=False, start=None):
        args = [] if start is None else [f'start={start}']
        if q5 is not None:
            args.append(f'q5={q5},{r5 or self.r5}')
        elif expired5:
            args.append('q5=expired')
        if q7 is not None:
            args.append(f'q7={q7},{r7 or self.r7}')
        r = self.run_tok(self.tp, sid, *args)
        self.assertEqual(r.stderr, '')
        return r.stdout

    def go(self, *args, **kw):
        return dict(zip(FIELDS, self.fields(self.raw_go(*args, **kw))))

    def state(self, sid):
        return super().state(self.t.session_key(sid))

    def path(self, r7=None):
        return os.path.join(self.d, f'claude-sl-quota-{r7 or self.r7}.cache')

    def shared(self, r7=None):
        """共享文件的第一行（含换行）；第二行的追踪器见 shared_tracker。"""
        try:
            with open(self.path(r7)) as f:
                return f.readline()
        except FileNotFoundError:
            return None

    def shared_tracker(self, r7=None):
        """共享文件第二行解析出的追踪器；没有或不合法返回 None。"""
        res = self.t.read_quota_file(self.path(r7))
        return res[3] if res else None

    def put_shared(self, text, r7=None):
        with open(self.path(r7), 'w') as f:
            f.write(text)

    def test_two_terminals_of_one_session_are_two_readers(self):
        """同一会话开在两个终端里，空闲的那个一直报旧读数。两边轮流刷新时旧读数不是「变小了」，新读数也不是「又涨了」：
        否则共享值来回跳，每次回升都进追踪器，同账号所有会话都误报很快用完。两边的读数都写进缓存，本进程的在后：
        空闲的那边靠它认出自己的旧读数助手见过，改显示共享值。"""
        idle, busy = 1798541289, 1798541306
        self.go('S', q5=30, q7=40, start=idle)
        self.go('S', q5=33, q7=41, start=busy)
        rises = [c[1] for c in self.shared_tracker()['changes']]
        for _ in range(3):
            for start, q5, q7 in ((idle, 30, 40), (busy, 33, 41)):
                out = self.raw_go('S', q5=q5, q7=q7, start=start)
                self.assertEqual(self.shared(), f'{self.r5}\t33\t41\n')
                pairs = sorted(((30, 40), (33, 41)), key=lambda pair: pair == (q5, q7))
                self.assertEqual(re.findall(r'^q[57]raw=.*$', out, re.M),
                                 [f'{k}raw={v},{r}' for pair in pairs for k, v, r in zip(('q5', 'q7'), pair, (self.r5, self.r7))])
        self.assertEqual([c[1] for c in self.shared_tracker()['changes']], rises)

    def test_a_terminal_without_readings_keeps_the_forecast(self):
        """第二个终端刚打开、还没有响应时，stdin 没有额度读数。它写的缓存照样带着预测（按这个会话上次见到的读数），否则第一个
        画面上的「out …」一轮有、一轮没有。读数不是它的，不替它写 raw。"""
        first, second = 1798541289, 1798541306
        self.go('S', q5=79, q7=40, start=first)
        want = self.go('S', q5=80, q7=41, start=first)
        self.assertNotIn('-', [want['q5out'], want['q7lv']])
        out = self.raw_go('S', start=second)
        got = dict(zip(FIELDS, self.fields(out)))
        for k in ('q5lv', 'q5out', 'q5reset', 'q7lv', 'q7reset'):
            self.assertEqual(got[k], want[k], k)
        self.assertEqual(re.findall(r'^q[57]raw=.*$', out, re.M), [f'q5raw=80,{self.r5}', f'q7raw=41,{self.r7}'])
        self.assertEqual(self.shared(), f'{self.r5}\t80\t41\n')

    def test_idle_session_follows_the_shared_value_without_a_big_jump(self):
        """问题证据：同窗口各会话显示 24 / 25 / 29 / 30%，空闲会话一醒来跳 17–22 个点进了自己的追踪器。
        A 空闲（raw 一直是 24），B 一路涨到 30：A 的有效值跟着共享值走，追踪器里没有大跳。"""
        self.go('A', q5=24, q7=40)
        self.assertEqual(self.shared(), f'{self.r5}\t24\t40\n')
        for v in (26, 28, 30):
            time.sleep(0.05)
            self.go('B', q5=v, q7=v + 16)
            time.sleep(0.05)
            out = self.go('A', q5=24, q7=40)                      # A 的 stdin 没变
            self.assertEqual(out['q5raw'], f'24,{self.r5}')
        self.assertEqual(self.shared(), f'{self.r5}\t30\t46\n')
        time.sleep(0.05)
        self.go('A', q5=31, q7=47)                                 # A 醒来拿到自己的新读数
        changes = [c[1] for c in self.state('A')['trk']['q5']['changes']]
        self.assertEqual(self.state('A')['trk']['q5']['lv'], 31)
        self.assertTrue(changes and max(changes) <= 3, f'空闲会话的追踪器出现了大跳：{changes}')

    def test_idle_sessions_agree_on_the_seven_day_forecast(self):
        """7d 的预测只看窗口均速：各会话的有效值一致，out 就一致（此前一个 2d10h、一个 3d3h）。"""
        r7 = int(time.time()) + 3 * 86400 + 6 * 3600          # 窗口已过 ~3.75 天
        a = self.go('A', q5=24, q7=60, r7=r7)
        b = self.go('B', q5=30, q7=66, r7=r7)
        self.assertNotEqual(a['q7eta'], b['q7eta'], '前提：不共享时两个会话的 eta 不同')
        self.assertLess(abs(int(a['q7eta']) - int(b['q7eta'])), 3600 * 20, '前提：差距要够大')
        a2 = self.go('A', q5=24, q7=60, r7=r7)
        self.assertLess(abs(int(a2['q7eta']) - int(b['q7eta'])), 60, '空闲会话没有跟上共享的 7d 读数')

    def test_stdin_raw_is_published_for_the_renderer(self):
        out = self.go('A', q5=24.5, q7=40)
        self.assertEqual((out['q5raw'], out['q7raw']), (f'24.5,{self.r5}', f'40,{self.r7}'))
        self.assertEqual(self.shared(), f'{self.r5}\t24.5\t40\n')

    def test_changed_raw_above_shared_wins(self):
        self.go('A', q5=24, q7=40)
        self.go('B', q5=30, q7=46)
        self.go('A', q5=35, q7=50)
        self.assertEqual(self.shared(), f'{self.r5}\t35\t50\n')

    def test_lower_reading_propagates_within_a_window(self):
        """中途升级套餐：本会话的读数比自己上次见到的小，照样胜出，别的会话跟着降。"""
        self.go('A', q5=80, q7=70)
        self.go('B', q5=80, q7=70)
        self.go('A', q5=40, q7=35)
        self.assertEqual(self.shared(), f'{self.r5}\t40\t35\n')
        out = self.go('B', q5=80, q7=70)                        # B 的 stdin 没变：跟着共享值
        self.assertEqual(self.shared(), f'{self.r5}\t40\t35\n')
        self.assertEqual(self.state('B')['trk']['q5']['lv'], 40)
        self.assertEqual(out['q5raw'], f'80,{self.r5}')

    def test_first_sight_of_a_lower_stale_value_does_not_overwrite(self):
        self.go('A', q5=30, q7=46)
        self.go('C', q5=24, q7=40)                              # 刚启动的会话，读数是旧的
        self.assertEqual(self.shared(), f'{self.r5}\t30\t46\n')

    def test_slightly_higher_reading_below_the_shared_one_does_not_regress_it(self):
        """A 的响应早于 B 的，但 A 的后台发布晚于 B：A 的读数相对自己上次是涨的、却低于共享值，
        说明共享值更新，不能把 B 刚发布的 33 退回 31。（读数比自己上次还小才是真降级。）"""
        self.go('A', q5=24, q7=40)
        self.go('B', q5=33, q7=49)
        self.go('A', q5=31, q7=47)
        self.assertEqual(self.shared(), f'{self.r5}\t33\t49\n')

    def test_later_five_hour_window_wins_and_old_window_sessions_follow(self):
        new5 = self.r5 + 2 * 3600
        self.go('A', q5=90, q7=60)
        self.go('B', q5=3, q7=61, r5=new5)
        self.assertEqual(self.shared(), f'{new5}\t3\t61\n')
        out = self.go('A', q5=90, q7=60)                        # A 还拿着旧窗口的读数
        self.assertEqual(self.shared(), f'{new5}\t3\t61\n', '旧窗口会话把新窗口覆盖了')
        self.assertEqual(out['q5reset'], str(new5), '旧窗口会话的预测还按旧窗口算')
        self.assertEqual(out['q5raw'], f'90,{self.r5}')

    def test_session_with_expired_five_hour_window_adopts_the_new_one(self):
        new5 = self.r5 + 2 * 3600
        self.go('B', q5=3, q7=61, r5=new5)
        out = self.go('A', q7=61, expired5=True)
        self.assertEqual(out['q5reset'], str(new5))
        self.assertNotEqual(out['q5lv'], '-')
        out = self.go('Z', q7=61)                                # 本会话没有 5h 读数（也没有过期标记）
        self.assertEqual((out['q5reset'], out['q5lv']), ('-', '-'))

    def test_older_five_hour_window_does_not_replace_the_shared_one(self):
        self.go('B', q5=3, q7=61, r5=self.r5 + 2 * 3600)
        self.go('A', q5=90, q7=60)                              # 第一次见到，但窗口更早
        self.assertTrue(self.shared().startswith(f'{self.r5 + 2 * 3600}\t3\t'))

    def test_expired_shared_five_hour_window_is_replaced_by_a_live_one(self):
        self.put_shared(f'{int(time.time()) - 100}\t99\t40\n')
        self.go('A', q5=2, q7=41)
        self.assertEqual(self.shared(), f'{self.r5}\t2\t41\n')

    def test_impossible_five_hour_window_is_dropped_not_followed(self):
        """重置时刻晚于 5 小时之后的共享窗口不可信：「更晚的窗口胜出」会让它一直粘着。按没有处理，并被真实读数替换；
        本会话自己的离谱重置时刻同样不发布。"""
        far = int(time.time()) + 30 * 86400
        self.put_shared(f'{far}\t3\t40\n')
        out = self.go('A', q5=62, q7=41)
        self.assertEqual(self.shared(), f'{self.r5}\t62\t41\n')
        self.assertEqual(out['q5reset'], str(self.r5))
        self.go('B', q5=3, q7=41, r5=far)
        self.assertEqual(self.shared(), f'{self.r5}\t62\t41\n')

    def test_different_seven_day_resets_do_not_interact(self):
        other = self.r7 + 7 * 86400
        self.go('A', q5=30, q7=46)
        self.go('B', q5=10, q7=20, r7=other)
        self.assertEqual(self.shared(), f'{self.r5}\t30\t46\n')
        self.assertEqual(self.shared(other), f'{self.r5}\t10\t20\n')

    def test_no_valid_seven_day_reset_means_no_sharing(self):
        """没有 7d、或 7d 重置时刻不合法：不建文件、有效值就是 raw（行为同改动之前）。"""
        out = self.go('A', q5=24)
        self.assertEqual(out['q5reset'], str(self.r5))
        self.assertNotEqual(out['q5lv'], '-')
        for bad in ('1.5e9', '0', '-5', '12345678901234'):
            self.run_tok(self.tp, 'A', f'q5=24,{self.r5}', f'q7=40,{bad}')
        self.assertEqual([f for f in os.listdir(self.d) if 'quota' in f], [])

    def test_unreadable_shared_file_falls_back_to_raw_silently(self):
        for name, body in (('corrupt', 'garbage\n'), ('range', f'{self.r5}\t101\t40\n'),
                           ('fields', f'{self.r5}\t30\n'), ('long', '9' * 100000), ('empty', '')):
            with self.subTest(name):
                self.put_shared(body)
                out = self.go('A', q5=24, q7=40)
                self.assertEqual(out['q5raw'], f'24,{self.r5}')
                self.assertEqual(out['q5reset'], str(self.r5))
                self.assertEqual(self.shared(), f'{self.r5}\t24\t40\n', '坏文件应当被好内容替换')

    def test_symlink_and_directory_placeholders_are_left_alone(self):
        victim = os.path.join(self.d, 'victim')
        with open(victim, 'w') as f:
            f.write('keep\n')
        os.symlink(victim, self.path())
        out = self.go('A', q5=24, q7=40)
        self.assertEqual(out['q5raw'], f'24,{self.r5}')
        self.assertTrue(os.path.islink(self.path()))
        with open(victim) as f:
            self.assertEqual(f.read(), 'keep\n', '写穿了符号链接')
        os.unlink(self.path())
        os.mkdir(self.path())
        out = self.go('A', q5=25, q7=41)
        self.assertEqual(out['q5raw'], f'25,{self.r5}')
        self.assertTrue(os.path.isdir(self.path()))

    def test_unchanged_value_does_not_rewrite_the_file(self):
        """没有 5h 读数时没有追踪器要更新，第一行也没变：不重写（有 5h 读数时追踪器每次都在前进，会重写）。"""
        self.go('A', q7=40)
        os.utime(self.path(), (1, 1))
        self.go('A', q7=40)
        self.go('B', q7=30)                                     # 第一次见到较小：共享值不变
        self.assertEqual(os.stat(self.path()).st_mtime, 1, '值没变也重写了文件')

    def test_concurrent_helpers_do_not_lose_the_newer_value(self):
        """读-改-写必须在锁里：A 读完共享值后慢了一拍，B 在这段时间里不能插进来写。"""
        t = self.t
        real = t.read_quota_file

        def slow(path):
            r = real(path)
            if threading.current_thread().name == 'A':
                time.sleep(0.4)
            return r
        errors = []

        def work(name, v):
            try:
                if name == 'B':
                    time.sleep(0.1)
                kv = {'q5': f'{v},{self.r5}', 'q7': f'{v + 16},{self.r7}'}
                t.quota_effective({}, kv, time.time())
            except Exception as e:  # pragma: no cover
                errors.append(e)
        with mock.patch.object(t, 'read_quota_file', slow):
            ths = [threading.Thread(target=work, args=(n, v), name=n) for n, v in (('A', 40), ('B', 50))]
            for th in ths:
                th.start()
            for th in ths:
                th.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.shared(), f'{self.r5}\t50\t66\n', '并发写丢了较新的值')

    def test_lock_unavailable_falls_back_to_raw_quickly(self):
        """拿不到锁不能卡住、也不能没有输出：静默用 raw。"""
        lock = os.path.join(self.d, f'claude-sl-quota-{self.r7}.lock')
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            start = time.time()
            out = self.go('A', q5=24, q7=40)
            self.assertLess(time.time() - start, 20)
            self.assertEqual(out['q5raw'], f'24,{self.r5}')
            self.assertNotEqual(out['q5lv'], '-')
            self.assertIsNone(self.shared())
        finally:
            os.close(fd)

    def test_precision_keeps_the_display_rounding(self):
        """共享值按三位小数截断存：四舍五入到整数与 raw 一致（29.4999 不能变成 29.5）。"""
        self.go('A', q5=29.4999, q7=99.9996)
        self.assertEqual(self.shared(), f'{self.r5}\t29.499\t99.999\n')
        self.go('A', q5=29.5, q7=0.00001)
        self.assertEqual(self.shared().split('\t')[1], '29.5')

    # ── 5h 追踪器共享（共享文件第二行）──────────────────────────────────────

    def merge(self, st, now, q5, q7=None):
        """进程内跑一次 quota_effective（now 可指定），返回有效值。"""
        kv = {'q5': f'{q5},{self.r5}', 'q7': f'{q7 if q7 is not None else q5 + 16},{self.r7}'}
        return self.t.quota_effective(st, kv, now)

    def refresh(self, sid, now, q5, q7):
        """进程内跑一次 main（time.time 固定为 now），返回助手输出的键值。"""
        argv = ['tok', self.tp, sid, f'q5={q5},{self.r5}', f'q7={q7},{self.r7}']
        with mock.patch.object(sys, 'argv', argv), mock.patch.object(self.t.time, 'time', return_value=now), \
                mock.patch.object(self.t, 'emit') as emit:
            self.t.main()
        return dict(l.split('=', 1) for l in emit.call_args.args[0] if '=' in l)

    def test_two_sessions_alternating_share_one_tracker_and_agree(self):
        """用户裁定：各会话各带一个 EWMA 追踪器，新起算的追踪器除以很小的 w，5% 就报 out 2h28m 而别的会话不报。
        共享追踪器：A 一路涨、B 空闲（stdin 一直是 40），交替刷新；每次之后会话里的追踪器与文件里的一致，
        最后同一时刻两边的 q5 等级 / 倒计时 / 绝对时刻完全相同。"""
        t0 = int(time.time())
        st = {'A': {'trk': {}}, 'B': {'trk': {}}}
        raws = {'A': 40, 'B': 40}
        for k in range(10):
            sid = 'AB'[k % 2]
            if sid == 'A':
                raws['A'] += 2
            self.merge(st[sid], t0 + 50 * k, raws[sid])
            self.assertEqual(st[sid]['trk']['q5'], self.shared_tracker(), f'第 {k} 次：会话追踪器与共享文件不一致')
        end = t0 + 50 * 10
        self.merge(st['A'], end, raws['A'])
        self.merge(st['B'], end, raws['B'])
        results = []
        for sid in 'AB':
            used, reset, _ = self.merge(st[sid], end, raws[sid])['q5']
            fields = {}
            results.append((self.t.forecast(st[sid], 'q5', used, reset, end, [50, 80], fields), fields))
        self.assertEqual(results[0], results[1])
        self.assertNotEqual(results[0][0][1], '-', '前提：近期速率可信、已用 ≥ 20% 时应有预测')
        self.assertEqual(st['A']['trk']['q5'], st['B']['trk']['q5'])

    def test_main_alternating_refreshes_report_the_same_q5_eta(self):
        """端到端（main）：A 涨、B 空闲，交替刷新；同一时刻 A、B 的 q5lv / q5out / q5eta 一样。"""
        t0 = int(time.time())
        for k in range(10):
            sid = 'AB'[k % 2]
            self.refresh(sid, t0 + 50 * k, 40 + 2 * (k // 2 + 1) if sid == 'A' else 40, 60)
        end = t0 + 500
        a = self.refresh('A', end, 50, 60)
        b = self.refresh('B', end, 40, 60)
        for key in ('q5lv', 'q5out', 'q5eta'):
            self.assertIn(key, a)
            self.assertEqual(a[key], b[key], key)

    def test_each_refresh_feeds_the_five_hour_tracker_exactly_once(self):
        """共享时在锁里喂一次，不能再喂会话自己的；不能共享时（没有 7d）照旧只喂会话的那一个。"""
        real = self.t.track
        for shared in (True, False):
            with self.subTest(shared=shared):
                calls = []

                def spy(st, key, *a, **kw):
                    calls.append(key)
                    return real(st, key, *a, **kw)
                argv = ['tok', self.tp, f'once{shared}', f'q5=40,{self.r5}'] + ([f'q7=50,{self.r7}'] if shared else [])
                with mock.patch.object(sys, 'argv', argv), mock.patch.object(self.t, 'track', spy), \
                        mock.patch.object(self.t, 'emit'):
                    self.t.main()
                self.assertEqual(calls.count('q5'), 1)
                self.assertEqual(self.state(f'once{shared}')['trk']['q5']['lv'], 40)
        self.assertIsNotNone(self.shared_tracker())

    def test_unshared_session_keeps_its_own_tracker(self):
        """没有 7d：不建共享文件，追踪器就是会话自己的（行为同此前）。"""
        st = {'trk': {}}
        kv = lambda v: {'q5': f'{v},{self.r5}'}
        for k, v in enumerate((40, 42, 44)):
            self.t.quota_effective(st, kv(v), 1000 + 30 * k)
        self.assertEqual([c[1] for c in st['trk']['q5']['changes']], [2, 2])
        self.assertEqual([f for f in os.listdir(self.d) if 'quota' in f], [])

    def test_tracker_time_slightly_ahead_is_the_same_instant(self):
        """别的会话在本进程等锁 / 扫描期间写入，共享追踪器的 lt 可能比本进程的 now 晚几秒：当作同一时刻，
        不重置（track 对 now < lt 一律重置）；超过 QUOTA_SKEW 的倒退才是时钟回拨，照旧重置。"""
        t0 = int(time.time())
        a = {'trk': {}}
        for k, v in enumerate((40, 42, 44)):
            self.merge(a, t0 + 30 * k, v)
        before = self.shared_tracker()
        self.assertEqual((before['t0'], before['lt']), (t0, t0 + 60))
        self.assertEqual(len(before['changes']), 2)
        b = {'trk': {}}
        self.merge(b, t0 + 60 - self.t.QUOTA_SKEW, 44)
        after = self.shared_tracker()
        self.assertEqual((after['t0'], after['lt'], after['changes']), (t0, t0 + 60, before['changes']))
        self.assertEqual(b['trk']['q5'], after)
        self.merge(b, t0 + 60 - self.t.QUOTA_SKEW - 1, 44)
        rolled = self.shared_tracker()
        self.assertEqual((rolled['t0'], rolled['lt'], rolled['changes']), (t0 + 49, t0 + 49, []))

    def test_corrupt_second_line_leaves_the_first_line_usable(self):
        """第二行按不可信数据处理，坏了按没有：第一行照用、追踪器重建、坏行被好内容替换。
        第一行格式不变，旧版助手与 bash 侧只读它。"""
        now = int(time.time())
        good = {'ew': 0.001, 'lt': now - 10, 'lv': 30.0, 't0': now - 400, 'ep': self.r5, 'changes': [[now - 50, 2.0]]}
        ok = self.t.quota_tracker_text(good)
        bad = {
            'garbage': 'garbage', 'keys': '{"ew":1}', 'extra-key': ok[:-1] + ',"x":1}', 'nan': ok.replace('0.001', 'NaN'),
            'long': '{"x":"' + '9' * 2000 + '"}', 'extra-line': ok + '\nmore', 'percent': ok.replace('30.0', '130.0'),
            'negative-step': ok.replace('2.0', '-2.0'), 'order': ok.replace(f'"lt":{now - 10}', f'"lt":{now - 500}'),
            'too-many-steps': ok.replace('"ch":[[', '"ch":[' + '[1,1],' * 9 + '['), 'deep': '[' * 500,
            'type': ok.replace('"ew":0.001', '"ew":"0.001"'), 'nonascii': ok + '\u00e9',
        }
        self.assertIsNotNone(self.t.quota_tracker_parse(ok), '前提：好的追踪器能解析')
        for name, text in bad.items():
            with self.subTest(name):
                self.put_shared(f'{self.r5}\t30\t46\n{text}\n')
                self.assertIsNone(self.shared_tracker())
                out = self.go('C', q5=24, q7=40)                   # 刚启动、读数偏旧：第一行的 30 胜出
                self.assertEqual(out['q5raw'], f'24,{self.r5}')
                self.assertEqual(self.shared(), f'{self.r5}\t30\t46\n')
                self.assertEqual(self.state('C')['trk']['q5']['lv'], 30)
                fixed = self.shared_tracker()
                self.assertIsNotNone(fixed, '坏的第二行没有被好内容替换')
                self.assertEqual(fixed, self.state('C')['trk']['q5'])
                self.assertEqual(fixed['changes'], [])
        self.put_shared(f'{self.r5}\t30\t46\n{ok}\n')
        self.assertEqual(self.shared_tracker(), good)
        self.assertEqual(self.t.quota_tracker_parse(self.t.quota_tracker_text(good)), good)

    def test_oversized_file_keeps_only_the_first_line(self):
        self.put_shared(f'{self.r5}\t30\t46\n' + 'x' * 5000)
        self.assertIsNone(self.shared_tracker())
        res = self.t.read_quota_file(self.path())
        self.assertEqual(res[:3], (self.r5, Decimal(30), Decimal(46)))

    def test_first_line_format_is_unchanged_when_a_tracker_is_stored(self):
        """旧版助手只读第一行（读 65 字节、按换行切）、bash 侧 read -n 65 到换行为止：带第二行的文件对它们不变。"""
        self.go('A', q5=24.5, q7=40)
        with open(self.path(), 'rb') as f:
            raw = f.read()
        first, second, rest = raw.split(b'\n')
        self.assertEqual((first, rest), (f'{self.r5}\t24.5\t40'.encode(), b''))
        self.assertTrue(second.startswith(b'{'))
        self.assertLessEqual(len(raw), self.t.QUOTA_FILE_MAX)

    def test_tracker_of_another_window_is_not_reused(self):
        """5h 窗口换了（重置时刻变）：追踪器按 ep 重新起算，不把旧窗口的增量带进来。"""
        self.go('A', q5=40, q7=50)
        self.go('A', q5=44, q7=52)
        new5 = self.r5 + 2 * 3600
        self.go('B', q5=3, q7=53, r5=new5)
        trk = self.shared_tracker()
        self.assertEqual((trk['ep'], trk['lv'], trk['changes']), (new5, 3, []))


class TokenProtocol(unittest.TestCase):
    """token 缓存的跨语言契约：生产者能写的键，渲染脚本与预览假数据都要认。"""

    def test_renderer_reads_every_key_the_producer_emits(self):
        self.assertEqual(RENDERER_FACTS['tok_keys'].split(), list(FIELDS),
                         'statusline-tokens.py 的 FIELDS 与渲染脚本的 TOK_MAP 不一致')

    def test_preview_fake_tokens_use_known_keys(self):
        """preview.sh 的假缓存只能用 FIELDS 里的键，且要带消息数——曾少一段，预览里看不到 m517。"""
        with open(os.path.join(REPO, 'tools', 'preview.sh')) as f:
            src = f.read()
        block = re.search(r'^SCENES=\((.*?)^\)', src, re.S | re.M).group(1)
        scenes = [l for l in block.splitlines() if '|' in l]
        self.assertTrue(scenes, '没找到 preview.sh 的场景表')
        for l in scenes:
            keys = [w.split('=', 1)[0] for w in l.split('|')[-1].strip().strip('"').split()]
            self.assertLessEqual(set(keys), set(FIELDS), l.strip())
            self.assertIn('msgs', keys, l.strip())


class ConfigProtocol(unittest.TestCase):
    """示例配置与脚本内置默认序列的契约：默认不冻结、注释里的顺序与 STEPS 一致。"""

    def test_example_has_no_active_steps_and_matches_default(self):
        with open(os.path.join(SRC, 'statusline-command.sh')) as f:
            src = f.read()
        block = re.search(r'^STEPS=\((.*?)^\)', src, re.S | re.M).group(1)
        default = re.findall(r'"(\w+) (\w+)"', block)
        with open(os.path.join(REPO, 'config', 'claude-statusline.conf.example')) as f:
            conf = f.read()
        active = re.findall(r'^\s*step\s*=\s*(\w+)\s+(\w+)', conf, re.M)
        self.assertEqual(active, [], '示例配置有 active step，会冻结用户拿到的默认序列')
        commented = re.findall(r'^\s*#\s*step\s*=\s*(\w+)\s+(\w+)', conf, re.M)
        self.assertEqual(commented, default, '注释里的默认序列与脚本 STEPS 不一致')
        ids = re.search(r'^ITEM_IDS="(.*?)"', src, re.S | re.M).group(1).split()
        self.assertEqual([i for _, i in default if i not in ids], [], 'STEPS 用了 ITEM_IDS 之外的项')


if __name__ == '__main__':
    unittest.main()
