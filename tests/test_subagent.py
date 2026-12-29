"""Subagent 状态行：共享状态的并发写、残锁恢复与文件权限。

状态文件被本机所有会话共享。两个实例同时渲染时必须合并条目而不是后写覆盖先写；
进程被杀留下的锁要在超时后清除；状态文件只允许本人读写。
"""
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unittest

from _util import DISPLAY, run_facts

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, 'src', 'subagent-statusline.sh')


NARROW = {0x2026, 0x2191, 0x2193, 0x21BA, 0x21BB, 0x21E1, 0x21E3}


def w(s):
    """终端显示宽度：与脚本的 dw 同一模型（≤ 0x7FF 的码点占 1 列，3/4 字节字符占 2 列，
    已知按 1 列显示的 3 字节符号除外）。"""
    return sum(1 if ord(c) <= 0x7FF or ord(c) in NARROW else 2 for c in s)


def task(i):
    return json.dumps({'columns': 120, 'tasks': [{
        'id': i, 'name': 'agent', 'status': 'running', 'description': 'work',
        'label': 'work', 'startTime': 0, 'model': 'm',
        'tokenCount': 1000, 'contextWindowSize': 1000000}]})


class SubagentState(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-sub-')
        self.env = dict(os.environ, HOME=self.d)
        # 默认路径用例不应被外层隔离变量 / 自定义配置目录干扰（否则缓存根会多出 -profile- 后缀）
        for k in ('CLAUDE_SUBAGENT_SL_STATE', 'CLAUDE_SL_TMP', 'CLAUDE_CONFIG_DIR', 'XDG_CONFIG_HOME'):
            self.env.pop(k, None)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def spawn(self, state, ident, env=None, stdin=None):
        p = os.path.join(self.d, f'in-{ident}.json')
        with open(p, 'w') as f:
            f.write(task(ident) if stdin is None else stdin)
        e = dict(self.env, CLAUDE_SUBAGENT_SL_STATE=state)
        e.update(env or {})
        with open(p) as f:
            return subprocess.Popen(['bash', SCRIPT], stdin=f,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=e)

    def seeded(self):
        """建一份已有条目的状态文件，返回路径。"""
        st = os.path.join(self.d, 's.json')
        with open(st, 'w') as f:
            json.dump({'seed': {'t': time.time(), 'k': 1}}, f)
        return st

    def hold_lock(self, st):
        """超龄但持有者（本测试进程）仍存活的锁：抢锁方只能放弃，落 busy。"""
        lock = st + '.lock'
        os.makedirs(lock)
        with open(os.path.join(lock, 'owner'), 'w') as f:
            f.write(f'{os.getpid()}.1')
        old = time.time() - 30
        os.utime(lock, (old, old))
        return lock

    def reason(self, st):
        with open(st + '.fail') as f:
            return f.read().split()[1]

    def fake_clock(self, start, step=1):
        """可控时钟：bash 5 的 EPOCHSECONDS 在 BASH_ENV 里 unset 掉，脚本改走 PATH 上的假
        date（每次返回当前值再前进 step）；sleep 换成空操作，20 次重试不必真等 1 秒。
        这样「mtime 在未来」「等待期间跨秒」都能确定性复现，不靠抢秒边界。"""
        b = tempfile.mkdtemp(dir=self.d, prefix='bin-')
        tick = os.path.join(self.d, 'clock')
        with open(tick, 'w') as f:
            f.write(str(start))
        with open(os.path.join(b, 'date'), 'w') as f:
            f.write('#!/bin/sh\nn=$(cat "' + tick + '")\n'
                    'printf "%s\\n" "$n"\n'
                    'echo $((n + ' + str(step) + ')) > "' + tick + '"\n')
        with open(os.path.join(b, 'sleep'), 'w') as f:
            f.write('#!/bin/sh\nexit 0\n')
        for name in ('date', 'sleep'):
            os.chmod(os.path.join(b, name), 0o755)
        envfile = os.path.join(self.d, 'bash-env')
        with open(envfile, 'w') as f:
            f.write('unset EPOCHSECONDS\n')
        return {'PATH': b + os.pathsep + os.environ.get('PATH', ''), 'BASH_ENV': envfile}

    def shim(self, name, body):
        """在一个新的临时 bin 里放同名假命令（body 里用 $REAL 调真命令），返回带它的 PATH。"""
        b = tempfile.mkdtemp(dir=self.d, prefix='bin-')
        p = os.path.join(b, name)
        with open(p, 'w') as f:
            f.write(f'#!/bin/sh\nREAL={shutil.which(name)}\n{body}\n')
        os.chmod(p, 0o755)
        return {'PATH': b + os.pathsep + os.environ.get('PATH', '')}

    NOW = 1_700_000_500

    def pin_now(self, t):
        """假 jq：把渲染的 now as $now 与写回的 now as $wall 都换成固定时刻 t，时长、速率与写回的
        基线就都是确定值，不靠墙钟（机器再忙也一样）。返回带它的 PATH。"""
        b = tempfile.mkdtemp(dir=self.d, prefix='bin-')
        p = os.path.join(b, 'jq')
        with open(p, 'w') as f:
            f.write('#!/bin/bash\nREAL=' + shutil.which('jq') + '\n'
                    'args=("$@"); i=$((${#args[@]} - 1)); a=${args[$i]}\n'
                    "n='now as $now'; w='now as $wall'\n"
                    f"rn='{t} as $now'; rw='{t} as $wall'\n"
                    'a=${a//$n/$rn}; a=${a//$w/$rw}\n'
                    'args[$i]=$a\n'
                    'exec "$REAL" "${args[@]}"\n')
        os.chmod(p, 0o755)
        return {'PATH': b + os.pathsep + os.environ.get('PATH', '')}

    def pinned(self, state, tasks, cols=120):
        """在固定时刻 NOW 跑一帧（先写入状态 state）：返回 ({id: content}, 写回后的状态)。"""
        st = os.path.join(self.d, 'pin.json')
        with open(st, 'w') as f:
            json.dump(state, f)
        rows = self.panel({'columns': cols, 'tasks': tasks}, st, self.pin_now(self.NOW))
        with open(st) as f:
            return {r['id']: r['content'] for r in rows}, json.load(f)

    @unittest.skipIf(os.environ.get('CCPILLS_SKIP_CONCURRENCY') == '1',
                     'Linux CI runner 上两个独立进程能在 2µs 内同时 mkdir 同一条路径成功'
                     '（跨进程目录可见性异常，见 docs/DECISIONS.md），锁语义无法在此验证')
    def test_concurrent_writes_do_not_lose_entries(self):
        lost = []
        for n in range(30):
            st = os.path.join(self.d, f's{n}.json')
            with open(st, 'w') as f:
                json.dump({'seed': {'t': time.time(), 'k': 1}}, f)
            a = self.spawn(st, 'a')
            b = self.spawn(st, 'b')
            a.wait(timeout=60)
            b.wait(timeout=60)
            with open(st) as f:
                d = json.load(f)
            if not ('a' in d and 'b' in d and 'seed' in d):
                # 失败现场：留下了哪个条目、锁是否残留
                lost.append({'round': n, 'keys': sorted(d),
                             'lock': os.path.exists(st + '.lock')})
        self.assertEqual(lost, [], f'{len(lost)}/30 次并发写入丢失了另一实例的条目：{lost}')

    def test_late_writer_preserves_a_newer_baseline_for_the_same_task(self):
        # 在旧采样已渲染、尚未拿锁时，先让另一个实例完成一次正常写回。
        env = self.shim('mkdir',
                        'PATH="$ORIGINAL_PATH" "$BASH_BIN" "$PANEL" < "$NEW_FRAME" >/dev/null || exit 1\n'
                        'exec "$REAL" "$@"')
        frame = os.path.join(self.d, 'new-frame')
        env.update(ORIGINAL_PATH=os.environ['PATH'], BASH_BIN=shutil.which('bash'), PANEL=SCRIPT,
                   NEW_FRAME=frame)
        for old_status, new_count in (('completed', 1200), ('running', None)):
            with self.subTest(old_status=old_status):
                st = os.path.join(self.d, old_status + '.json')
                with open(frame, 'w') as f:
                    json.dump({'tasks': [{'id': 'a', 'status': 'running', 'tokenCount': new_count}]}, f)
                self.panel({'tasks': [{'id': 'a', 'status': old_status, 'tokenCount': 900}]}, st, env)
                with open(st) as f:
                    self.assertEqual(json.load(f)['a']['k'], new_count)

    def test_stale_lock_is_recovered(self):
        st = os.path.join(self.d, 's.json')
        with open(st, 'w') as f:
            json.dump({'seed': {'t': time.time(), 'k': 1}}, f)
        lock = st + '.lock'
        os.makedirs(lock)
        old = time.time() - 10
        os.utime(lock, (old, old))
        self.spawn(st, 'a').wait(timeout=60)
        self.assertFalse(os.path.exists(lock), '超过 5s 的残锁没有被清除')
        with open(st) as f:
            d = json.load(f)
        self.assertIn('a', d)
        self.assertIn('seed', d)

    def test_non_empty_stale_lock_is_recovered(self):
        """锁目录里被塞了文件时 rmdir 永远失败：超时后必须连内容一起清掉。"""
        st = os.path.join(self.d, 's.json')
        lock = st + '.lock'
        os.makedirs(lock)
        with open(os.path.join(lock, 'junk'), 'w') as f:
            f.write('x')
        old = time.time() - 10
        os.utime(lock, (old, old))
        self.spawn(st, 'a').wait(timeout=60)
        self.assertFalse(os.path.exists(lock), '非空残锁没有被清除')
        with open(st) as f:
            self.assertIn('a', json.load(f))

    def test_symlinked_owner_cannot_keep_a_stale_lock_alive(self):
        st = os.path.join(self.d, 's.json')
        lock = st + '.lock'
        os.mkdir(lock)
        target = os.path.join(self.d, 'other')
        with open(target, 'w') as f:
            f.write(f'{os.getpid()}.123')
        os.symlink(target, os.path.join(lock, 'owner'))
        old = time.time() - 10
        os.utime(lock, (old, old))
        self.spawn(st, 'a').wait(timeout=60)
        self.assertTrue(os.path.isfile(target))
        self.assertFalse(os.path.exists(lock))
        with open(st) as f:
            self.assertIn('a', json.load(f))

    def test_live_stale_lock_is_not_stolen(self):
        """残锁里的 PID 还活着就不能抢：宁少一帧，也不与正在写的进程并发读改写。"""
        st = self.seeded()
        lock = self.hold_lock(st)
        self.spawn(st, 'a').wait(timeout=60)
        self.assertTrue(os.path.exists(lock), '持有者 PID 仍存活时锁被抢走了')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy', '抢锁失败没有落 busy 标记')

    def test_future_mtime_lock_with_live_owner_is_not_stolen(self):
        """mtime 落在当前时刻之后（跨秒换了主人 / 时钟回拨）不能当成「已经放了很久」：
        仍要按残锁判据看 owner 的 PID。此前未来 mtime 被置 0，锁龄算成整个 epoch、跳过 PID
        检查，直接把一把属主活着的锁 rm -rf 掉，两个实例同时读改写。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        with open(os.path.join(lock, 'owner'), 'w') as f:
            f.write(f'{os.getpid()}.1')                  # 持有者（本测试进程）活着
        future = time.time() + 3600
        os.utime(lock, (future, future))
        self.spawn(st, 'a').wait(timeout=60)
        self.assertTrue(os.path.isdir(lock), '未来 mtime 的活锁被等锁方删掉了')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy', '抢锁失败没有落 busy 标记')

    def test_missing_lock_mtime_is_retried_not_treated_as_zero(self):
        """锁恰好在 mkdir 与 stat 之间被释放时 mtime 取不到：不能按 0 算（锁龄会变成整个
        epoch、跳过 PID 检查），重试即可。用 OSTYPE=linux 让脚本走 PATH 上的 stat，前两次
        （-c 与 -f 两条回退）注入失败，锁本身原样留着。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        with open(os.path.join(lock, 'owner'), 'w') as f:
            f.write(f'{os.getpid()}.1')                  # 持有者活着
        calls = os.path.join(self.d, 'stat-calls')
        env = self.shim('stat', 'n=$(cat "' + calls + '" 2>/dev/null || echo 0)\n'
                                'echo $((n + 1)) > "' + calls + '"\n'
                                '[ "$n" -lt 2 ] && exit 1\n'
                                'exec "$REAL" "$@"')
        env['OSTYPE'] = 'linux'                           # 强制走 PATH 上的 stat
        self.spawn(st, 'a', env=env).wait(timeout=60)
        self.assertTrue(os.path.isdir(lock), '取不到 mtime 时把活锁删掉了')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy')

    def run_raw(self, st, env=None, ident='a'):
        """跑一帧并留下 stdout / stderr（spawn 把两者都丢掉了）。"""
        e = dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st)
        e.update(env or {})
        return subprocess.run(['bash', SCRIPT], input=task(ident).encode(), capture_output=True,
                              env=e, timeout=60)

    def test_text_from_stat_is_retried_like_a_missing_mtime(self):
        """GNU stat 的 -f 是「文件系统信息」：-c 那次没取到（锁刚被释放）、回落到 -f 时锁又被别人建
        起来，stdout 就是多行文本而不是 mtime。当数字用时，多行文本让 [ -gt ] 与算术报错、往 stderr
        漏字并中止整个抢锁循环（落 busy）；非纯数字按没取到处理，下一轮重试。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        old = time.time() - 10
        os.utime(lock, (old, old))                # 无主残锁：取到真 mtime 就该回收
        calls = os.path.join(self.d, 'stat-calls')
        env = self.shim('stat', 'n=$(cat "' + calls + '" 2>/dev/null || echo 0)\n'
                                'echo $((n + 1)) > "' + calls + '"\n'
                                'if [ "$n" -lt 2 ]; then\n'
                                '  printf \'  File: "%s"\\n    ID: 0 Namelen: 255 Type: tmpfs\\n'
                                'Block size: 4096\\n\' "$3"\n'
                                '  exit 0\n'
                                'fi\n'
                                'exec "$REAL" "$@"')
        env['OSTYPE'] = 'linux'                   # 强制走 PATH 上的 stat
        r = self.run_raw(st, env)
        self.assertEqual((r.returncode, r.stderr), (0, b''))
        self.assertFalse(os.path.lexists(st + '.fail'), f'抢锁循环被中止，落了 {st}.fail')
        self.assertFalse(os.path.exists(lock), '取到真 mtime 之后残锁没有被回收')
        with open(st) as f:
            self.assertIn('a', json.load(f))

    def test_text_from_stat_never_counts_as_mtime_zero(self):
        """stat 一直吐单个词的文本：按没取到处理、每轮重试，最后只落 busy。当数字用时它在算术里是个
        未定义的变量名（按 0 算），锁龄成了整个 epoch、跳过 PID 检查，把属主还活着的锁删掉。"""
        st = self.seeded()
        lock = self.hold_lock(st)
        env = self.shim('stat', 'echo tmpfs')
        env['OSTYPE'] = 'linux'
        r = self.run_raw(st, env)
        self.assertEqual((r.returncode, r.stderr), (0, b''))
        self.assertTrue(os.path.isdir(lock), 'stat 吐文本时把活锁删掉了')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy')

    def test_fresh_lock_without_owner_is_not_stolen(self):
        """刚建（不足 5 秒）、还没来得及写 owner 的锁属于另一个正在起步的实例：不能当残锁回收，
        否则两个实例会同时读改写。抢锁方放弃本次写回、记 busy，锁目录原样留着。
        锁龄用假时钟钉在 4 秒（回收门槛 5 秒的下边界）：此前靠真时钟，而抢锁循环按 20 轮计、不按
        墙钟——机器很忙时 20 轮本身就拖过 5 秒，届时回收这把无主锁是设计内的行为（见
        test_lock_age_is_recomputed_on_every_failed_attempt），用例却报失败。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        os.utime(lock, (996, 996))                # 脚本看到的 nowsec 恒为 1000：锁龄 4 秒
        self.spawn(st, 'a', env=self.fake_clock(1000, step=0)).wait(timeout=60)
        self.assertTrue(os.path.isdir(lock), '不足 5 秒的锁被当残锁回收了')
        self.assertEqual(os.listdir(lock), [], '别人的锁里被写了东西')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy')

    def test_future_mtime_lock_without_owner_is_not_stolen(self):
        """等锁方取完 nowsec 后对方才跨进下一秒 mkdir、还没走到写 owner：锁的 mtime 落在等锁方
        手里那个 nowsec 之后。此前把未来 mtime 一律折算成「已超 5 秒」，owner 缺失时 case 不进
        等待分支、直接落到 rm -rf——活锁被当残锁删掉，两个进程同时持锁、丢条目。2 秒以内的
        未来 mtime 按新锁继续等；更远的未来（时钟回拨）仍可回收，见 self_heal 用例。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        os.utime(lock, (1001, 1001))              # mtime 比脚本看到的 nowsec（1000）晚一秒
        self.spawn(st, 'a', env=self.fake_clock(1000, step=0)).wait(timeout=60)
        self.assertTrue(os.path.isdir(lock), '未来 mtime 且尚未写 owner 的新锁被当成残锁回收了')
        self.assertEqual(os.listdir(lock), [], '别人的锁里被写了东西')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy', '抢锁失败没有落 busy 标记')

    def test_future_mtime_exactly_two_seconds_without_owner_is_not_stolen(self):
        """2 秒窗口的上边界：mtime 恰好比 nowsec 晚 2 秒仍算「对方刚跨秒建的新锁」，没有 owner
        也不能当残锁回收；抢锁方放弃本轮并记 busy。把 -le 2 改成 -le 1 时这把锁会被直接 rm 掉。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        os.utime(lock, (1002, 1002))              # 脚本看到的 nowsec 恒为 1000
        self.spawn(st, 'a', env=self.fake_clock(1000, step=0)).wait(timeout=60)
        self.assertTrue(os.path.isdir(lock), '2 秒以内未来 mtime 的无主新锁被当成残锁回收了')
        self.assertEqual(os.listdir(lock), [], '别人的锁里被写了东西')
        with open(st) as f:
            self.assertNotIn('a', json.load(f), '没有拿到锁却写回了状态')
        self.assertEqual(self.reason(st), 'busy', '抢锁失败没有落 busy 标记')

    def test_future_mtime_three_seconds_without_owner_is_reclaimed(self):
        """2 秒窗口之外：mtime 比 nowsec 晚 3 秒时按超过 5s 的残锁处理（owner 缺失），回收后本轮
        正常写入。把 -le 2 改成 -le 3000 时窗口被放大，这把锁会被一直当新锁等下去、只落 busy。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        os.utime(lock, (1003, 1003))              # 脚本看到的 nowsec 恒为 1000
        self.spawn(st, 'a', env=self.fake_clock(1000, step=0)).wait(timeout=60)
        self.assertFalse(os.path.exists(lock), '2 秒窗口之外的无主锁没有被回收')
        with open(st) as f:
            self.assertIn('a', json.load(f), '回收残锁后没有写回条目')

    def test_lock_age_is_recomputed_on_every_failed_attempt(self):
        """每次抢锁失败都重取时刻：没有 owner 的锁首次失败时只有 4 秒、等待中凑满 5 秒，就该按
        残锁回收（创建者 mkdir 后立刻写 owner，5 秒还没写就是死在中间了）。只取一次的话锁龄一直
        停在 4 秒，这一轮白等、记 busy。假时钟每读一次前进 1 秒。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        os.utime(lock, (996, 996))
        self.spawn(st, 'a', env=self.fake_clock(1000)).wait(timeout=60)
        with open(st) as f:
            self.assertIn('a', json.load(f), '锁龄没有随等待重算，残锁没被回收')

    def test_release_only_removes_own_lock(self):
        """释放锁前核对 owner：写回期间锁被别人接管（owner 变了）时，退出不能把别人的锁删掉。
        用假 jq 在合并那一步把 owner 改写成别人的 token。"""
        st = self.seeded()
        lock = st + '.lock'
        env = self.shim('jq', 'case "$*" in *with_entries*) printf %s intruder.1 > "' + lock +
                        '/owner" ;; esac; exec "$REAL" "$@"')
        self.spawn(st, 'a', env=env).wait(timeout=60)
        with open(st) as f:
            self.assertIn('a', json.load(f), '对照失效：写回本身应当成功')
        self.assertTrue(os.path.isdir(lock), '释放锁删掉了别人的锁')
        with open(os.path.join(lock, 'owner')) as f:
            self.assertEqual(f.read(), 'intruder.1')

    def test_write_back_prunes_entries_older_than_600s(self):
        """写回时剪掉 600 秒前的条目：本会话已不再出现的 subagent 不能永远留在共享状态里；
        没到 600 秒的照留。"""
        st = os.path.join(self.d, 's.json')
        now = time.time()
        with open(st, 'w') as f:
            json.dump({'old': {'t': now - 700, 'k': 1}, 'recent': {'t': now - 500, 'k': 1}}, f)
        self.spawn(st, 'a').wait(timeout=60)
        with open(st) as f:
            d = json.load(f)
        self.assertEqual(sorted(d), ['a', 'recent'], '700 秒前的条目没有被剪掉（或 500 秒前的被误剪）')

    def test_invalid_baseline_never_generates_a_rate(self):
        tasks = [{'id': 'a', 'tokenCount': 500, 'description': 'one\u2028two\u2029three'}]
        for k in (-100000, 10**12):
            rows, state = self.pinned({'a': {'t': self.NOW - 2, 'k': k}}, tasks)
            self.assertEqual(state['a'], {'t': self.NOW, 'k': 500, 'r': None})
            self.assertIn('one two three', rows['a'])
            self.assertNotIn('↑', self.pinned(state, tasks)[0]['a'])

    def test_oversized_reading_does_not_move_the_baseline(self):
        old = {'a': {'k': 100, 't': self.NOW - 2}}
        rows, state = self.pinned(old, [{'id': 'a', 'tokenCount': 999_950_000_000,
                                         'contextWindowSize': 1000, 'description': 'ok'}])
        self.assertEqual(rows['a'], 'ok')
        self.assertEqual(state, old)

    def test_baseline_moves_only_when_the_reading_changes(self):
        """速率基线是 tokenCount 上次「变化」的 (t, k)：读数没变就不动，哪怕已经过了好几秒。
        面板约 5 秒才读一次 tokenCount，事件驱动的重跑若挪了基线，下一次读数到来时 5 秒的
        增量会被算进 1–3 秒里（此前按「满 2 秒就刷新」，实测速率偏高 2–5 倍）。"""
        st = os.path.join(self.d, 's.json')
        now = time.time()
        with open(st, 'w') as f:
            json.dump({'a': {'t': now - 3, 'k': 1000, 'r': 42},     # 读数没变（task() 给的是 1000）
                       'c': {'t': now - 4, 'k': 600}}, f)          # 变了，且够久
        for i in 'ac':
            self.spawn(st, i).wait(timeout=60)
        with open(st) as f:
            d = json.load(f)
        self.assertEqual(d['a'], {'t': now - 3, 'k': 1000, 'r': 42}, '读数没变却挪了速率基线')
        self.assertEqual(d['c']['k'], 1000, '读数变了，基线没有推进')
        self.assertGreater(d['c']['t'], now - 1)
        # 这一段的速率 = 400 tok /（4 s + 到 c 实际运行为止的耗时）；慢机器上耗时不定，按区间判
        slowest = 400 / (time.time() - now + 4)
        self.assertTrue(slowest - 1 <= d['c']['r'] <= 101, f"这一段的速率记成了 {d['c']['r']}")

    def test_active_entry_past_600s_keeps_its_baseline(self):
        """本轮 tasks 里出现的条目不能参与 600 秒剪枝：剪掉后会被当成新条目按当前时刻重建，
        读数没变也会把基线挪到现在；650 秒前的条目在 100 秒后读数增加时会被当成 100 秒的
        增量（显示 ↑500/s，实际距上个变化点 750 秒，应该不显示）。"""
        st = os.path.join(self.d, 'p.json')
        now = time.time()
        old = now - 650
        with open(st, 'w') as f:
            json.dump({'a': {'t': old, 'k': 100000}}, f)
        row = {'id': 'a', 'status': 'running', 'description': 'work', 'tokenCount': 100000}
        self.panel({'columns': 120, 'tasks': [row]}, st)
        with open(st) as f:
            self.assertEqual(json.load(f)['a']['t'], old, '读数没变，600 秒剪枝却挪了基线')
        time.sleep(1.1)                                  # 让下一轮距「旧基线」明显超过 600 秒
        row['tokenCount'] = 150000
        content = self.panel({'columns': 120, 'tasks': [row]}, st)[0]['content']
        self.assertNotIn('↑', content, '距上个变化点已远超 600 秒，不该显示速率')

    def test_recorded_rate_uses_the_same_instant_as_the_displayed_one(self):
        """渲染与写回必须用同一个时刻：两边各取一次 now 时，中间几毫秒到几百毫秒的抢锁等待
        会让状态里记下的速率与刚显示的对不上（实测显示 ↑2.1k/s、状态记 1788）。这里让写回
        在渲染之后约 0.4 秒才开始（锁被本进程占着），两者必须仍然一致。"""
        st = os.path.join(self.d, 'rate.json')
        with open(st, 'w') as f:
            json.dump({'a': {'t': time.time() - 10, 'k': 95000}}, f)
        lock = st + '.lock'
        os.makedirs(lock)
        with open(os.path.join(lock, 'owner'), 'w') as f:
            f.write(f'{os.getpid()}.1')
        marker = os.path.join(self.d, 'rendered')
        # 按渲染过滤器的取样时刻标记「渲染已开始」
        env = self.shim('jq', 'case "$*" in *with_entries*) ;; '
                              f"*'now as $now'*) : > \"{marker}\" ;; esac; exec \"$REAL\" \"$@\"")
        p = os.path.join(self.d, 'in-rate.json')
        with open(p, 'w') as f:
            json.dump({'columns': 120, 'tasks': [{'id': 'a', 'status': 'running',
                                                  'description': 'work', 'tokenCount': 100000}]}, f)
        with open(p) as f:
            child = subprocess.Popen(['bash', SCRIPT], stdin=f, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL,
                                     env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st, **env))
        try:
            for _ in range(1000):
                if os.path.exists(marker):
                    break
                time.sleep(0.01)
            else:
                self.fail('渲染没有开始')
            time.sleep(0.4)
            shutil.rmtree(lock)                          # 放锁：写回在这里才开始
            out, _ = child.communicate(timeout=60)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        content = json.loads(out.decode().splitlines()[0])['content']
        shown = int(re.search(r'↑(\d+)/s', content).group(1))
        with open(st) as f:
            recorded = json.load(f)['a']['r']
        self.assertLessEqual(abs(round(recorded) - shown), 1,
                             f'状态记 {recorded}，显示 ↑{shown}/s：写回用了自己的 now')

    def test_render_reads_duration_and_rate_from_the_same_instant(self):
        """渲染里的时长与速率也必须用首行输出的 $now，而不是各自再调一次 jq 的 now——写回拿的
        就是首行那个时刻。用假 jq 只把「now as $now」换成固定值（写回的 now as $wall 不动）：
        时长与速率都得按这个固定值算。内部仍调 now 时时长会差到以 d 计、速率因间隔 >600 秒消失。"""
        st = os.path.join(self.d, 'same.json')
        with open(st, 'w') as f:
            json.dump({'r': {'t': 1700000499, 'k': 100000},
                       'compacted': {'t': 1700000498, 'k': 200000, 'r': 2000}}, f)
        b = tempfile.mkdtemp(dir=self.d, prefix='bin-')
        p = os.path.join(b, 'jq')
        with open(p, 'w') as f:
            f.write('#!/bin/bash\nREAL=' + shutil.which('jq') + '\n'
                    'args=("$@")\n'
                    'i=$((${#args[@]} - 1))\n'
                    'case ${args[$i]} in\n'
                    "  *'now as $now'*)\n"
                    "    args[$i]=$(printf '%s' \"${args[$i]}\" | "
                    "sed 's/now as \\$now/1700000500 as $now/')\n"
                    '    ;;\n'
                    'esac\n'
                    'exec "$REAL" "${args[@]}"\n')
        os.chmod(p, 0o755)
        env = {'PATH': b + os.pathsep + os.environ.get('PATH', '')}
        row = {'id': 'r', 'name': 'agent', 'status': 'running', 'description': 'work',
               'model': 'opus-5', 'startTime': 1_700_000_000_000,
               'tokenCount': 101000, 'contextWindowSize': 1_000_000}
        rows = self.panel({'columns': 120, 'tasks': [row, dict(row, id='compacted')]}, st, env)
        self.assertNotIn('↑', rows[1]['content'], '压缩后仍显示此前的增速')
        with open(st) as f:
            self.assertEqual(json.load(f)['compacted'], {'t': 1700000500, 'k': 101000, 'r': None})
        content = rows[0]['content']
        self.assertIn('8m20s', content, '时长没有用首行的 $now')
        self.assertIn('↑1.0k/s', content, '速率没有用首行的 $now')

    def test_write_back_uses_the_same_cleaned_status_as_the_renderer(self):
        """渲染对 status 做了 tostring + clean，写回却用原值：status 为 " running" 时这一帧
        照常显示速率，状态条目却被当成已结束 del 掉，下一帧速率凭空消失。"""
        st = os.path.join(self.d, 'st.json')
        now = time.time()
        with open(st, 'w') as f:
            json.dump({'a': {'t': now - 1, 'k': 1000, 'r': 500}}, f)
        row = {'id': 'a', 'status': ' running', 'description': 'work', 'tokenCount': 1000}
        self.assertIn('↑', self.panel({'columns': 120, 'tasks': [row]}, st)[0]['content'])
        with open(st) as f:
            self.assertIn('a', json.load(f), 'status 带空白被当成了非活跃，条目被删')

    def test_change_within_a_second_does_not_move_the_baseline(self):
        """读数变了、但距上个变化点不足 1 秒：不推进基线（太短的间隔算不出可信的速率，下一次
        从原来的变化点起算）。判据本身是墙钟时间：机器忙到一次运行超过 0.8 秒时这轮不做断言，
        最多重试 5 次。"""
        st = os.path.join(self.d, 's.json')
        for _ in range(5):
            t0 = time.time()
            with open(st, 'w') as f:
                json.dump({'b': {'t': t0, 'k': 7}}, f)
            self.spawn(st, 'b').wait(timeout=60)
            if time.time() - t0 < 0.8:
                with open(st) as f:
                    self.assertEqual(json.load(f)['b'], {'t': t0, 'k': 7}, '不足 1 秒就推进了基线')
                return
        self.skipTest('机器太忙：5 次运行都超过 0.8 秒，无法判定「不足 1 秒」')

    def test_reading_drop_resets_the_baseline_only_after_a_second(self):
        """读数回落：距上次采样满 1 秒才当成上下文压缩、重置基线；不满 1 秒的多半是带旧读数的
        并发进程晚到（新帧已写回 1200，旧帧的 1000 随后才渲染 / 拿锁），不动该条目——否则基线被
        拉回旧值、r 清空，下一次读数到来时速率偏高约 3 倍。渲染侧不分间隔：回落的这一帧都不出速率。"""
        st = os.path.join(self.d, 'drop.json')
        row = {'id': 'a', 'status': 'running', 'description': 'work', 'tokenCount': 1000}
        for _ in range(5):
            t0 = time.time()
            entry = {'t': t0, 'k': 1200, 'r': 300}
            with open(st, 'w') as f:
                json.dump({'a': entry}, f)
            content = self.panel({'columns': 120, 'tasks': [row]}, st)[0]['content']
            if time.time() - t0 < 0.8:
                self.assertNotIn('↑', content, '读数回落的这一帧仍显示速率')
                with open(st) as f:
                    self.assertEqual(json.load(f)['a'], entry, '不足 1 秒的回落改动了基线')
                break
        else:
            self.skipTest('机器太忙：5 次运行都超过 0.8 秒，无法判定「不足 1 秒」')
        t0 = time.time()
        with open(st, 'w') as f:
            json.dump({'a': {'t': t0 - 2, 'k': 1200, 'r': 300}}, f)
        content = self.panel({'columns': 120, 'tasks': [row]}, st)[0]['content']
        self.assertNotIn('↑', content, '压缩后仍显示此前的增速')
        with open(st) as f:
            got = json.load(f)['a']
        self.assertEqual((got['k'], got['r']), (1000, None), '满 1 秒的回落没有重置基线')
        self.assertGreaterEqual(got['t'], t0)

    def test_first_real_reading_after_zero_has_no_rate(self):
        st = os.path.join(self.d, 'first.json')
        with open(st, 'w') as f:
            json.dump({'a': {'k': 0, 't': time.time() - 5}}, f)
        rows = self.panel({'tasks': [{'id': 'a', 'tokenCount': 100000}]}, st)
        self.assertIn('tok 100k', rows[0]['content'])
        self.assertNotIn('↑', rows[0]['content'])
        with open(st) as f:
            entry = json.load(f)['a']
        self.assertEqual((entry['k'], entry['r']), (100000, None))

    def test_held_rate_is_shown_until_the_reading_goes_stale(self):
        """读数没变时沿用上一段的速率，10 秒没有新读数就隐藏；读数回落（压缩后）不出速率。"""
        st = os.path.join(self.d, 'h.json')
        row = {'id': 'h', 'status': 'running', 'description': 'work', 'tokenCount': 250000}
        for age, rest, want in ((3, {'k': 250000, 'r': 1500}, r'↑1\.5k/s'),
                                (11, {'k': 250000, 'r': 1500}, None),
                                (3, {'k': 250000}, None),              # 旧版状态没有 r
                                (5, {'k': 900000, 'r': 1500}, None),    # 读数回落
                                (50, {'k': 150000, 'r': 9}, r'↑(1\.9|2\.0)k/s')):   # 10 万 / 约 50 s
            entry = dict(rest, t=time.time() - age)
            with open(st, 'w') as f:
                json.dump({'h': entry}, f)
            content = self.panel({'columns': 120, 'tasks': [row]}, st)[0]['content']
            if want is None:
                self.assertNotIn('↑', content, f'{entry}: 不该有速率')
            else:
                self.assertRegex(content, want, str(entry))

    def test_stale_lock_past_60s_is_reclaimed_despite_live_pid(self):
        """SIGKILL 留下的锁，其 PID 被无关的长寿进程复用后：不能永远等它——所有会话的写回都会
        失败、每轮白等 1 秒。合法持有者只持锁几十毫秒，超过 60 秒的锁不再看 PID。"""
        st = self.seeded()
        lock = self.hold_lock(st)                 # owner 是本测试进程（活着）
        old = time.time() - 120
        os.utime(lock, (old, old))
        self.spawn(st, 'a').wait(timeout=60)
        self.assertFalse(os.path.exists(lock), '超过 60 秒的残锁没有被回收')
        with open(st) as f:
            self.assertIn('a', json.load(f))
        self.assertFalse(os.path.lexists(st + '.fail'))

    def test_garbage_stdin_is_silent_and_not_a_write_failure(self):
        """stdin 不是单个 JSON 对象是输入违约，不是写回失败；原始 NUL 字节也不能让 bash 往
        stderr 写「忽略 null 字节」的警告。"""
        st = self.seeded()
        e = dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st)
        with open(st, 'rb') as f:
            original = f.read()
        for raw in (b'not json', b'[]', b'"x"', b'{"tasks":"abc"}', b'{} {}',
                    b'{"tasks":[{"id":"a","description":"x\0y"}]}',
                    # NUL 之前已是完整合法的一帧：仍按整批违约丢弃，不能只渲染 NUL 前的那一段
                    b'{"tasks":[{"id":"a","description":"work","tokenCount":1000}]}\0junk'):
            r = subprocess.run(['bash', SCRIPT], input=raw, capture_output=True, env=e, timeout=60)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b'', b''), raw)
            self.assertFalse(os.path.lexists(st + '.fail'), f'{raw!r} 被记成了写回失败')
            with open(st, 'rb') as f:
                self.assertEqual(f.read(), original, raw)

    def test_nul_bytes_in_the_state_file_never_reach_stderr(self):
        """状态文件里混进 NUL 字节时，bash ≥ 4.4 的 $(< file) 往 stderr 打「命令替换：忽略输入中的
        null 字节」——渲染前那次读与锁内重读各一条，违反「绝不输出错误」。读到的内容（NUL 被丢掉）
        与写回照旧。"""
        st = os.path.join(self.d, 'nul.json')
        with open(st, 'wb') as f:
            f.write(json.dumps({'a': {'t': time.time() - 5, 'k': 500}, 'seed': {'t': time.time(), 'k': 1}})
                    .encode() + b'\0')
        r = self.run_raw(st)
        self.assertEqual((r.returncode, r.stderr), (0, b''))
        self.assertIn('↑', r.stdout.decode(), '丢掉 NUL 后仍是合法状态，应照常算出速率')
        with open(st) as f:
            saved = json.load(f)
        self.assertEqual((sorted(saved), saved['a']['k']), (['a', 'seed'], 1000))

    def test_nul_bytes_in_the_lock_owner_never_reach_stderr(self):
        """锁的 owner 文件同样用 $(< file) 读：残锁判定与释放前核对两处都不能漏 NUL 警告。"""
        st = self.seeded()
        lock = st + '.lock'
        os.makedirs(lock)
        with open(os.path.join(lock, 'owner'), 'wb') as f:
            f.write(b'12\0junk')
        old = time.time() - 10
        os.utime(lock, (old, old))                # 残锁：判定时读 owner
        r = self.run_raw(st)
        self.assertEqual((r.returncode, r.stderr), (0, b''))
        with open(st) as f:
            self.assertIn('a', json.load(f), 'owner 不是合法 PID 的残锁没有被回收')
        # 释放前核对：合并那一步把 owner 换成带 NUL 的别人的 token
        env = self.shim('jq', 'case "$*" in *with_entries*) printf \'intruder\\000.1\' > "' + lock +
                        '/owner" ;; esac; exec "$REAL" "$@"')
        r = self.run_raw(st, env, ident='b')
        self.assertEqual((r.returncode, r.stderr), (0, b''))
        self.assertTrue(os.path.isdir(lock), '释放锁删掉了别人的锁')

    def test_row_with_nothing_to_show_is_left_to_the_default_rendering(self):
        """没有任何可显示的段时不输出这一行（content 为空串会把行画成空白）。"""
        st = os.path.join(self.d, 'n.json')
        self.assertEqual(self.panel({'columns': 120, 'tasks': [{'id': 'n', 'description': ''}]}, st), [])

    def test_status_tag_only_row_has_no_leading_space(self):
        st = os.path.join(self.d, 'tag.json')
        rows = self.panel({'columns': 120, 'tasks': [{'id': 'x', 'status': 'failed'}]}, st)
        self.assertEqual([r['content'] for r in rows], ['[failed]'])

    def test_write_back_keeps_running_pending_and_empty_status_only(self):
        """写回只收运行中的行：running、pending、空串、缺 status（按 running）；已结束的不记
        速率基线。"""
        st = os.path.join(self.d, 's.json')
        tasks = {'columns': 120, 'tasks': [
            {'id': 'run', 'status': 'running'}, {'id': 'pend', 'status': 'pending'},
            {'id': 'empty', 'status': ''}, {'id': 'none'},
            {'id': 'done', 'status': 'completed'}, {'id': 'bad', 'status': 'failed'}]}
        for t in tasks['tasks']:
            t['tokenCount'] = 100
        tasks['tasks'].append({'id': 'unknown', 'status': 'running'})
        with open(st, 'w') as f:
            json.dump({'done': {'t': time.time(), 'k': 40}}, f)
        self.panel(tasks, st)
        with open(st) as f:
            saved = json.load(f)
        self.assertEqual(sorted(saved), ['empty', 'none', 'pend', 'run', 'unknown'])
        self.assertIsNone(saved['unknown']['k'])

    def test_write_failures_record_their_reason(self):
        """合并 / 建临时文件 / 写入 / 替换失败各落自己的原因码（假命令制造失败点）。"""
        cases = {
            # 合并那一次 jq 失败（stdin 合法）；stdin 本身不是 JSON 对象属于输入违约，不记账
            'merge': dict(env=self.shim(
                'jq', 'case "$*" in *with_entries*) exit 1 ;; esac; exec "$REAL" "$@"')),
            'tmp': dict(env=self.shim(
                'mktemp', 'case "$1" in *.claude-sl-panel.*) exit 1 ;; esac; exec "$REAL" "$@"')),
            # 临时文件「建成」了却是个目录：重定向写入必然失败（root 也一样）
            'write': dict(env=self.shim(
                'mktemp', 'case "$1" in *.claude-sl-panel.*) mkdir "${1%.XXXXXX}.d" && '
                          'echo "${1%.XXXXXX}.d"; exit ;; esac; exec "$REAL" "$@"')),
            'mv': dict(env=self.shim(
                'mv', 'for a; do :; done; case "$a" in *s.json) exit 1 ;; esac; exec "$REAL" "$@"')),
        }
        for code, kw in cases.items():
            with self.subTest(code=code):
                st = self.seeded()
                if os.path.lexists(st + '.fail'):
                    os.unlink(st + '.fail')
                self.spawn(st, 'a', **kw).wait(timeout=60)
                self.assertEqual(self.reason(st), code)
                with open(st) as f:
                    self.assertNotIn('a', json.load(f), '失败的写回不该改动状态')
                self.assertFalse(os.path.exists(st + '.lock'), '失败后没有释放锁')

    def test_empty_stdin_is_not_a_write_failure(self):
        """手工运行（没有 stdin）没有可记的 task：不抢锁、不落失败标记。"""
        st = self.seeded()
        self.hold_lock(st)
        self.spawn(st, 'a', stdin='').wait(timeout=60)
        self.assertFalse(os.path.lexists(st + '.fail'), '空 stdin 被记成了写回失败')

    def test_successful_write_clears_fail_marker(self):
        """上一次失败的标记在成功写回后必须消失，否则诊断会一直报失败。"""
        st = self.seeded()
        with open(st + '.fail', 'w') as f:
            f.write(f'{int(time.time()) - 60} busy\n')
        self.spawn(st, 'a').wait(timeout=60)
        self.assertFalse(os.path.lexists(st + '.fail'), '成功写回后失败标记没有被清除')

    def test_fail_marker_symlink_is_not_followed(self):
        """预置的符号链接标记：换成真标记，链接目标（文件或目录）一个字节都不能动。"""
        for kind in ('file', 'dir'):
            with self.subTest(target=kind):
                st = self.seeded()
                victim = os.path.join(self.d, f'victim-{kind}')
                if kind == 'file':
                    with open(victim, 'w') as f:
                        f.write('keep me')
                else:
                    os.makedirs(victim)
                os.symlink(victim, st + '.fail')
                lock = self.hold_lock(st)
                self.spawn(st, 'a').wait(timeout=60)
                shutil.rmtree(lock)
                if kind == 'file':
                    with open(victim) as f:
                        self.assertEqual(f.read(), 'keep me', '写标记改掉了链接目标')
                else:
                    self.assertEqual(os.listdir(victim), [], '标记被写进了链接指向的目录')
                self.assertFalse(os.path.islink(st + '.fail'), '符号链接标记没有被换掉')
                self.assertEqual(self.reason(st), 'busy')
                os.unlink(st + '.fail')

    def test_fail_marker_directory_is_left_alone(self):
        """标记路径是个目录：不是我们的东西，不往里塞文件（诊断会报它）。"""
        st = self.seeded()
        os.makedirs(st + '.fail')
        self.hold_lock(st)
        self.spawn(st, 'a').wait(timeout=60)
        self.assertEqual(os.listdir(st + '.fail'), [])

    def test_lock_path_occupied_by_file_is_recovered(self):
        st = os.path.join(self.d, 's.json')
        lock = st + '.lock'
        with open(lock, 'w') as f:
            f.write('not a lock')
        self.spawn(st, 'a').wait(timeout=60)
        self.assertFalse(os.path.exists(lock), '被普通文件占住的锁路径没有被清除')
        with open(st) as f:
            self.assertIn('a', json.load(f))

    def test_lock_path_occupied_by_symlink_is_recovered(self):
        st = os.path.join(self.d, 's.json')
        lock = st + '.lock'
        victim = os.path.join(self.d, 'victim')
        os.makedirs(victim)
        with open(os.path.join(victim, 'keep'), 'w') as f:
            f.write('x')
        os.symlink(victim, lock)
        self.spawn(st, 'a').wait(timeout=60)
        self.assertFalse(os.path.lexists(lock), '被符号链接占住的锁路径没有被清除')
        self.assertTrue(os.path.isfile(os.path.join(victim, 'keep')),
                        '清锁跟随了符号链接，删掉了目标目录里的文件')
        with open(st) as f:
            self.assertIn('a', json.load(f))

    def test_state_file_is_owner_only(self):
        st = os.path.join(self.d, 's.json')
        self.spawn(st, 'a').wait(timeout=60)
        mode = stat.S_IMODE(os.stat(st).st_mode)
        self.assertEqual(mode, 0o600, f'状态文件模式是 {oct(mode)}，应为 0600')

    def test_ctx_label_is_remaining(self):
        """主栏 ctx 是已用；面板数值是剩余——必须显式标「剩」，否则同名字会误读。"""
        p = os.path.join(self.d, 'in-ctx.json')
        with open(p, 'w') as f:
            json.dump({'columns': 120, 'tasks': [{
                'id': 'c', 'status': 'running', 'description': 'd', 'label': 'd',
                'model': 'm', 'tokenCount': 250000, 'contextWindowSize': 1000000}]}, f)
        st = os.path.join(self.d, 'ctx.json')
        with open(p) as f:
            out = subprocess.run(['bash', SCRIPT], stdin=f, capture_output=True, text=True,
                                 env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st), timeout=60).stdout
        self.assertIn('ctx 剩75%', out)

    def panel(self, tasks, st, env=None):
        """跑一次面板脚本（状态文件 st），返回输出的各行（已解析）。"""
        e = dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st)
        e.update(env or {})
        r = subprocess.run(['bash', SCRIPT], input=json.dumps(tasks), capture_output=True, text=True,
                           env=e, timeout=60)
        return [json.loads(l) for l in r.stdout.splitlines()]

    def test_malformed_task_only_drops_that_row(self):
        """一个 task 形状不对（id 不是字符串、task 本身不是对象）只让那一行回到默认渲染，前后的行
        照常输出、状态照常写回。此前 $prev[数字] 或任何一处类型错误都让整个 jq 中止：坏行之后全部
        丢失，写回记成 merge 失败。id 不是字符串的那行不写状态。其余字段类型不对（tokenCount 是
        字符串、description / model 是数字）不丢行，只隐藏那一段（12-10 起与 mod 同口径，细节见
        test_wrong_typed_fields_only_hide_their_own_segment）。"""
        st = os.path.join(self.d, 'bad.json')
        ok = lambda i: {'id': i, 'status': 'running', 'description': f'd{i}', 'model': 'm',
                        'tokenCount': 1000, 'contextWindowSize': 1000000}
        tasks = {'columns': 120, 'tasks': [
            ok('a'),
            ok(7),
            dict(ok('b'), tokenCount='2000'),
            dict(ok('c'), description=42),
            dict(ok('d'), model=5),
            5,
            ok('e')]}
        self.assertEqual([row['id'] for row in self.panel(tasks, st)], ['a', 'b', 'c', 'd', 'e'])
        with open(st) as f:
            self.assertEqual(sorted(json.load(f)), ['a', 'b', 'c', 'd', 'e'])
        self.assertFalse(os.path.exists(st + '.fail'), '写回被记成失败')

    def test_multi_value_state_is_treated_as_empty(self):
        """状态文件里有多个 JSON 值（「{} {}」）能骗过只看最后一个输出的 type 校验，随后
        --argjson 拒收多值：此前每轮零输出、记 merge，状态永不修复。stdin 违约给了两个对象时，
        多行的合并结果也不能落盘（下一轮就是这种坏状态）。"""
        st = os.path.join(self.d, 'mv.json')
        with open(st, 'w') as f:
            f.write('{} {}')
        tasks = {'columns': 120, 'tasks': [{'id': 'a', 'status': 'running', 'description': 'work'}]}
        self.assertEqual([row['id'] for row in self.panel(tasks, st)], ['a'])
        with open(st) as f:
            self.assertEqual(sorted(json.load(f)), ['a'])
        self.assertFalse(os.path.exists(st + '.fail'))
        two = json.dumps(tasks) + json.dumps({'tasks': [{'id': 'b', 'status': 'running'}]})
        subprocess.run(['bash', SCRIPT], input=two, capture_output=True, text=True,
                       env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st), timeout=60)
        with open(st) as f:
            json.load(f)                                  # 仍是单个 JSON 值

    def test_invalid_batch_leaves_rows_state_and_diagnostics_untouched(self):
        st = self.seeded()
        with open(st, 'rb') as f:
            original = f.read()
        with open(st + '.fail', 'w') as f:
            f.write('10 busy\n')
        for data in (task('a') + ' {}', task('a') + ' broken', '[]', '{"tasks":{}}'):
            with self.subTest(data=data):
                r = subprocess.run(['bash', SCRIPT], input=data, text=True, capture_output=True,
                                   env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st), timeout=60)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
                with open(st, 'rb') as f:
                    self.assertEqual(f.read(), original)
                self.assertEqual(self.reason(st), 'busy')

    def test_large_shared_state_still_renders_and_prunes(self):
        st = self.seeded()
        with open(st, 'w') as f:
            json.dump({'stale-' + 'a' * (2 * 1024 * 1024): {'t': 1, 'k': 200}}, f)
        self.assertEqual([r['id'] for r in self.panel(json.loads(task('current')), st)], ['current'])
        with open(st) as f:
            self.assertEqual(list(json.load(f)), ['current'])

    def test_non_numeric_columns_falls_back_to_default_width(self):
        """columns 不是数字时按默认宽度 120 渲染，而不是一行都不出。"""
        tasks = {'columns': '100', 'tasks': [{'id': 'a', 'status': 'running', 'description': 'work'}]}
        rows = self.panel(tasks, os.path.join(self.d, 'c.json'))
        self.assertEqual([row['content'] for row in rows], ['work'])

    def test_empty_label_controls_negative_tokens_and_bad_state_self_heal(self):
        """空 label 回退 description、窄屏无描述不留孤立分隔符、负 tokenCount 隐藏、换行/控制字符剔除、
        状态中非数字 t 与未来时间戳自愈、未来 mtime 残锁可回收。"""
        st = os.path.join(self.d, 'heal.json')
        now = time.time()
        with open(st, 'w') as f:
            json.dump({'a1': {'t': 'bad', 'k': 10}, 'fut': {'t': now + 3600, 'k': 10}}, f)
        lock = st + '.lock'
        os.makedirs(lock)
        os.utime(lock, (now + 3600, now + 3600))
        tasks = {'columns': 120, 'tasks': [
            {'id': 'a1', 'status': 'running', 'label': '', 'description': 'line1\n\x1b[31mline2',
             'model': 'm', 'tokenCount': -50, 'contextWindowSize': 200000},
            {'id': 'a2', 'status': 'running', 'label': '', 'description': '', 'model': 'opus-5'}]}
        rows = {r['id']: r['content'] for r in self.panel(tasks, st)}
        self.assertIn('line1', rows['a1'])
        self.assertNotIn('\n', rows['a1'])
        self.assertNotIn('\x1b', rows['a1'])
        self.assertNotIn('tok', rows['a1'])
        self.assertNotIn('ctx', rows['a1'])
        self.assertEqual(rows['a2'], 'opus-5', '无描述时不该残留前导 "  — "')
        self.assertFalse(os.path.exists(st + '.fail'), '坏 t 状态未自愈，写回仍报失败')
        self.assertFalse(os.path.exists(lock), '未来 mtime 的残锁没有被回收')
        with open(st) as f:
            saved = json.load(f)
        self.assertNotIn('fut', saved)
        self.assertIsInstance(saved['a1']['t'], (int, float))

    def test_panel_unifies_waiting_zero_token_kfmt_and_days(self):
        """A3 口径统一：waiting 计入运行态（计时/算速/写回）、tokenCount=0 隐藏 tok 与 ctx、
        kfmt 输出 1.2M / 1B 且无 1000M、速率固定 ↑x.yk/s、>24h 输出 XdYh。"""
        now = time.time()
        st = os.path.join(self.d, 'a3.json')
        with open(st, 'w') as f:
            json.dump({'w1': {'t': now - 10, 'k': 1_180_000}}, f)
        tasks = {'columns': 160, 'tasks': [
            {'id': 'w1', 'status': 'waiting', 'description': 'wait', 'model': 'm',
             'startTime': (now - 90_000) * 1000, 'tokenCount': 1_200_000, 'contextWindowSize': 2_000_000},
            {'id': 'z0', 'status': 'running', 'description': 'init', 'model': 'm',
             'tokenCount': 0, 'contextWindowSize': 1_000_000},
            {'id': 'b1', 'status': 'running', 'description': 'huge', 'model': 'm',
             'tokenCount': 999_499_999, 'contextWindowSize': 1_000_000_000}]}
        rows = {r['id']: r['content'] for r in self.panel(tasks, st)}
        self.assertRegex(rows['w1'], r'1\.2M ↑\d+\.\dk/s')
        self.assertIn('1d1h', rows['w1'])
        self.assertTrue(rows['w1'].endswith(' [waiting]'), rows['w1'])
        self.assertNotIn('tok', rows['z0'])
        self.assertNotIn('ctx', rows['z0'])
        self.assertIn('1B', rows['b1'])
        self.assertNotIn('1000M', rows['b1'])
        with open(st) as f:
            self.assertIn('w1', json.load(f))

    def test_token_millions_are_rounded_once(self):
        tasks = {'tasks': [{'id': 'millions', 'tokenCount': 101_460_000}]}
        rows = self.panel(tasks, os.path.join(self.d, 'millions.json'))
        self.assertIn('tok 101M', rows[0]['content'])

    def test_panel_line_fields(self):
        """面板行：名字、按宽度截断的描述、模型 / effort / tok 与增速 / ctx 剩余 / 时长，非运行态
        带 [状态] 且不计时长，剩余 < 20% 带 ⚠。"""
        now = time.time()
        st = os.path.join(self.d, 'f.json')
        with open(st, 'w') as f:
            json.dump({'p': {'t': now - 10, 'k': 200000}}, f)
        tasks = {'columns': 120, 'tasks': [
            {'id': 'p', 'name': 'reviewer', 'status': 'running', 'description': '审查' * 100,
             'model': 'claude-opus-5-5[1m]', 'effort': 'high', 'startTime': (now - 125) * 1000,
             'tokenCount': 250000, 'contextWindowSize': 1000000},
            {'id': 'q', 'name': 'agent', 'status': 'completed', 'description': 'done',
             'model': 'm', 'startTime': (now - 125) * 1000, 'tokenCount': 900000,
             'contextWindowSize': 1000000}]}
        out = subprocess.run(['bash', SCRIPT], input=json.dumps(tasks), capture_output=True, text=True,
                             env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st), timeout=60).stdout
        rows = {r['id']: r['content'] for r in map(json.loads, out.splitlines())}
        p = rows['p']
        self.assertTrue(p.startswith('reviewer 审查'), p)
        self.assertIn('…', p, '超宽描述没有截断')
        self.assertLessEqual(w(p), 120, '行宽按码点算会超宽')
        self.assertRegex(p, r'— opus-5-5 · high · tok 250k ↑[45]\.\dk/s · ctx 剩75% · 2m0[5-9]s$')
        q = rows['q']
        self.assertTrue(q.startswith('done  — '), q)
        self.assertIn('ctx 剩10%⚠', q)
        self.assertTrue(q.endswith(' [completed]'), q)
        self.assertNotRegex(q, r'\dm\d\ds', '非运行态不应显示时长')

    def test_cjk_description_fits_the_row(self):
        """中文描述按显示宽度截断。码点数只有实际列数的一半，按码点分预算会让整行超宽，
        面板于是把行尾的 tok / ctx 剩余 / 时长裁掉（80 列实测超 29 列）。"""
        st = os.path.join(self.d, 'w.json')
        for cols in (60, 80, 120):
            tasks = {'columns': cols, 'tasks': [
                {'id': 'c', 'name': 'reviewer', 'status': 'running',
                 'description': '审查这个模块的并发写与残锁恢复逻辑' * 10,
                 'model': 'claude-opus-5-5', 'effort': 'high',
                 'startTime': (time.time() - 125) * 1000,
                 'tokenCount': 250000, 'contextWindowSize': 1000000}]}
            out = subprocess.run(['bash', SCRIPT], input=json.dumps(tasks), capture_output=True,
                                 text=True, env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st),
                                 timeout=60).stdout
            row = json.loads(out.splitlines()[0])['content']
            self.assertLessEqual(w(row), cols, f'{cols} 列时超宽：{row!r}')
            self.assertIn('ctx 剩75%', row, '行尾的 ctx 段不见了')

    def test_tail_degrades_to_keep_waiting_state_and_context_in_bounds(self):
        task = dict(id='narrow', name='长名字' * 12, description='审查并发写' * 7,
                    status='waiting', model='claude-opus-5-5[1m]', effort='xhigh',
                    tokenCount=905000, contextWindowSize=1000000, startTime=(self.NOW - 900) * 1000)
        prev = {'narrow': {'t': self.NOW - 5, 'k': 900000}}
        for cols in (24, 30, 35, 40, 50, 60, 65, 70, 80):
            with self.subTest(cols=cols):
                rows, _ = self.pinned(prev, [task], cols)
                row = rows['narrow']
                self.assertLessEqual(w(row), cols, row)
                self.assertIn('ctx 剩9%⚠', row)
                self.assertTrue(row.endswith('[waiting]'), row)
                self.assertFalse(row.startswith((' ', '·', '—')), row)
                if cols == 80:
                    for text in ('opus-5-5', 'xhigh', 'tok 905k ↑1.0k/s', '15m00s'):
                        self.assertIn(text, row)

    def test_even_an_unknown_long_status_fits_when_it_is_the_only_field(self):
        status = '上游自定义状态' * 3
        task = dict(id='narrow', status=status)
        rows, _ = self.pinned({}, [task], 8)
        self.assertEqual(rows['narrow'], '[上游…]')

    def test_long_agent_name_is_truncated_to_the_row_width(self):
        """agent 名字也按显示宽度截断：24 个汉字的名字占 48 列，columns=60 时只截描述不够，
        整行仍会超出 columns（名字优先级低于尾段，先裁名字）。"""
        st = os.path.join(self.d, 'name.json')
        tasks = {'columns': 60, 'tasks': [
            {'id': 'n', 'name': '名' * 24, 'status': 'running', 'description': 'work',
             'model': 'm', 'startTime': (time.time() - 30) * 1000,
             'tokenCount': 1000, 'contextWindowSize': 1000000}]}
        row = self.panel(tasks, st)[0]['content']
        self.assertLessEqual(w(row), 60, f'名字没有参与截断，整行 {w(row)} 列：{row!r}')
        self.assertIn('…', row, '名字没有被截断')
        self.assertIn('ctx 剩99%', row, '名字挤掉了尾段')

    def test_name_fragment_uses_the_description_threshold_and_keeps_two_spaces(self):
        """名字残片与描述同一个 4 列门槛：剩 2–3 列只挤得出「r…」这样的 1 字符残片，宁可不放。
        名字后面那个空格只在真有描述时才加，否则名字（或描述）与「—」之间会比有描述时多一个
        空格（名字…＋两个空格＋—），无描述时变成三个空格。"""
        st = os.path.join(self.d, 'nm.json')
        base = {'id': 'n', 'name': 'reviewer', 'status': 'running', 'model': 'opus-5',
                'tokenCount': 250000, 'contextWindowSize': 1000000}

        def row(cols, desc='审查并发写'):
            return self.panel({'columns': cols, 'tasks': [dict(base, description=desc)]}, st)[0]['content']

        self.assertEqual(row(37), 'opus-5 · tok 250k · ctx 剩75%',
                         '开头只剩 3 列时应隐藏名字与描述')
        self.assertEqual(row(38), '审…  — opus-5 · tok 250k · ctx 剩75%',
                         '名字预算只剩 3 列（门槛 <4）时挤出了名字残片')
        self.assertEqual(row(40), 'revie…  — opus-5 · tok 250k · ctx 剩75%',
                         '名字与「—」之间应是两个空格')
        self.assertEqual(row(80, ''), 'reviewer  — opus-5 · tok 250k · ctx 剩75%',
                         '无描述时名字与「—」之间多了一个空格')
        # 无描述时名字后不接空格，42 列正好放得下完整名字＋尾段；预留那 1 列会把名字裁成「review…」
        self.assertEqual(row(42, ''),
                         'reviewer  — opus-5 · tok 250k · ctx 剩75%',
                         '无描述时仍为名字后的空格预留了 1 列，本可完整放下的名字被裁掉')
        self.assertEqual(row(42), 'reviewer  — opus-5 · tok 250k · ctx 剩75%',
                         '描述放不下时应把分隔空格的预算还给名字')

    def test_rate_just_below_1000_shows_as_1_0k(self):
        """kfmt 已防四位尾数，速率没有：999.7 tok/s 四舍五入成 ↑1000/s。999.5 起就走 k 格式。"""
        st = os.path.join(self.d, 'k.json')
        now = time.time()
        with open(st, 'w') as f:
            json.dump({'a': {'t': now - 1, 'k': 100000, 'r': 999.7}}, f)
        row = {'id': 'a', 'status': 'running', 'description': 'work', 'tokenCount': 100000}
        content = self.panel({'columns': 120, 'tasks': [row]}, st)[0]['content']
        self.assertIn('↑1.0k/s', content)
        self.assertNotIn('↑1000/s', content)

    def test_budget_under_four_columns_drops_the_description(self):
        """预算不足 4 列不放描述：剩 2–3 列只能挤出「re…」这样的残片（与 mod 同阈值）。"""
        st = os.path.join(self.d, 'budget.json')
        bare = {'id': 'b', 'status': 'running', 'description': 'review the write path',
                'model': 'opus-5', 'tokenCount': 0}
        rows = {}
        for cols in (14, 15):
            rows[cols] = self.panel({'columns': cols, 'tasks': [bare]}, st)[0]['content']
        self.assertEqual(rows[14], 'opus-5', '预算 3 列时仍放了描述残片')
        self.assertEqual(rows[15], 'rev…  — opus-5')

    def test_tab_is_folded_into_a_space(self):
        """描述里的制表符折成一个空格（不能直接删掉，否则两个词粘在一起）。"""
        st = os.path.join(self.d, 'tab.json')
        content = self.panel({'columns': 120, 'tasks': [
            {'id': 't', 'status': 'running', 'description': 'x\ty'}]}, st)[0]['content']
        self.assertEqual(content, 'x y')

    def test_c1_control_characters_are_stripped(self):
        """\\p{Cc} 也剔除 C1（U+009B 即 CSI）：bash 的 [[:cntrl:]] 在 C locale 下只认单字节。"""
        st = os.path.join(self.d, 'c1.json')
        content = self.panel({'columns': 120, 'tasks': [
            {'id': 'c', 'status': 'running', 'description': 'a\u009bb'}]}, st)[0]['content']
        self.assertEqual(content, 'ab')

    def test_leading_spaces_are_removed(self):
        """描述开头的空格去掉（行首不能顶着一片空白）。"""
        st = os.path.join(self.d, 'lead.json')
        content = self.panel({'columns': 120, 'tasks': [
            {'id': 'l', 'status': 'running', 'description': '  lead  '}]}, st)[0]['content']
        self.assertEqual(content, 'lead')

    def test_ellipsis_counts_as_one_column(self):
        """截断符 … 在终端里占 1 列：按 2 列算会把刚好放得下的描述多裁一段。"""
        st = os.path.join(self.d, 'ell.json')
        content = self.panel({'columns': 18, 'tasks': [
            {'id': 'e', 'status': 'running', 'description': 'a…bcdef',
             'model': 'opus-5', 'tokenCount': 0}]}, st)[0]['content']
        self.assertEqual(content, 'a…bcdef  — opus-5')

    def test_combining_marks_do_not_double_count(self):
        """2 字节的拉丁重音字符（é、ü）在终端里占 1 列，不能按宽字符算成 2。"""
        st = os.path.join(self.d, 'e.json')
        tasks = {'columns': 100, 'tasks': [
            {'id': 'e', 'status': 'running', 'description': 'café Zürich ' * 20,
             'model': 'm', 'tokenCount': 1000, 'contextWindowSize': 1000000}]}
        out = subprocess.run(['bash', SCRIPT], input=json.dumps(tasks), capture_output=True,
                             text=True, env=dict(self.env, CLAUDE_SUBAGENT_SL_STATE=st),
                             timeout=60).stdout
        row = json.loads(out.splitlines()[0])['content']
        self.assertLessEqual(w(row), 100)
        self.assertGreaterEqual(w(row), 94, '把 2 字节字符按宽字符算，行没填满就提前截断了')

    def test_wrong_typed_fields_only_hide_their_own_segment(self):
        """坏类型输入与 mod 同口径（12-10 用户裁定）：类型不对的字段按「没有」处理，只隐藏它自己那
        一段，其余照常。status 不是字符串当空状态（活跃、不加标签、速率条目照常推进）；effort 只认
        字符串与数字；tokenCount / contextWindowSize / startTime 不是数字只隐藏 tok 与 ctx / ctx /
        时长；model / label / description / name 不是字符串当空串。此前 status=5 显示 [5] 并删掉
        速率条目，effort 把对象原样打出来，其余几种让整行回到默认渲染。"""
        now = self.NOW
        base = {'status': 'running', 'description': 'work', 'model': 'm', 'effort': 'high',
                'tokenCount': 250000, 'contextWindowSize': 1000000, 'startTime': (now - 125) * 1000}
        full = 'work  — m · high · tok 250k ↑2.0k/s · ctx 剩75% · 2m05s'
        want = {'status': full, 'label': full, 'name': full,
                'effort': 'work  — m · tok 250k ↑2.0k/s · ctx 剩75% · 2m05s',
                'tokenCount': 'work  — m · high · 2m05s',
                'contextWindowSize': 'work  — m · high · tok 250k ↑2.0k/s · 2m05s',
                'startTime': 'work  — m · high · tok 250k ↑2.0k/s · ctx 剩75%',
                'model': 'work  — high · tok 250k ↑2.0k/s · ctx 剩75% · 2m05s',
                'description': 'm · high · tok 250k ↑2.0k/s · ctx 剩75% · 2m05s'}
        numeric = ('tokenCount', 'contextWindowSize', 'startTime')
        tasks, expect, state = [], {}, {}
        for field, content in want.items():
            bad = ['5' if field in numeric else 5, True, False, {}, {'level': 'high'}, ['x']]
            if field == 'effort':
                bad[0] = '  '                     # 数字是 effort 的合法类型，单独在下面测
            for n, v in enumerate(bad):
                i = f'{field}{n}'
                tasks.append(dict(base, id=i, **{field: v}))
                expect[i] = content
                state[i] = {'t': now - 5, 'k': 240000}
        tasks.append(dict(base, id='effort-number', effort=3))
        expect['effort-number'] = 'work  — m · 3 · tok 250k ↑2.0k/s · ctx 剩75% · 2m05s'
        state['effort-number'] = {'t': now - 5, 'k': 240000}
        rows, saved = self.pinned(state, tasks)
        for i in expect:
            self.assertEqual(rows.get(i), expect[i], f'{i}: {tasks[list(expect).index(i)]}')
        for i in expect:
            if i.startswith('tokenCount'):
                self.assertEqual(saved[i], state[i], f'{i}: 读不到 tokenCount 时不该动基线')
            else:
                self.assertEqual(saved[i], {'t': now, 'k': 250000, 'r': 2000}, i)

    def test_rate_rules_at_a_fixed_instant(self):
        """速率的几条门槛，固定时刻逐条卡边界：距上个变化点不足 1 秒不出速率也不推进基线、恰好 1 秒
        就出；已结束的行不出速率、条目删除；不足 1 tok/s 不显示、恰好 1 tok/s 显示。"""
        now = self.NOW
        state = {'half': {'t': now - 0.5, 'k': 100000}, 'one': {'t': now - 1, 'k': 100000},
                 'done': {'t': now - 5, 'k': 100000}, 'slow': {'t': now - 10, 'k': 1000},
                 'unit': {'t': now - 10, 'k': 1000}}

        def row(i, tc, status='running'):
            return {'id': i, 'status': status, 'description': 'work', 'tokenCount': tc}

        rows, saved = self.pinned(state, [row('half', 101000), row('one', 101000),
                                          row('done', 110000, 'completed'),
                                          row('slow', 1004), row('unit', 1010)])
        self.assertEqual(rows, {'half': 'work  — tok 101k', 'one': 'work  — tok 101k ↑1.0k/s',
                                'done': 'work  — tok 110k [completed]',
                                'slow': 'work  — tok 1k', 'unit': 'work  — tok 1k ↑1/s'})
        self.assertEqual(saved['half'], state['half'], '不足 1 秒就推进了基线')
        self.assertEqual(saved['one'], {'t': now, 'k': 101000, 'r': 1000})
        self.assertNotIn('done', saved)

    def test_pending_row_is_tagged_and_still_live(self):
        """pending 是排队不是运行：要带 [pending] 标签，但仍算活跃——时长与速率照出、条目照常写回。"""
        now = self.NOW
        rows, saved = self.pinned(
            {'p': {'t': now - 2, 'k': 100000}},
            [{'id': 'p', 'status': 'pending', 'description': 'work', 'tokenCount': 104000,
              'startTime': (now - 125) * 1000}])
        self.assertEqual(rows['p'], 'work  — tok 104k ↑2.0k/s · 2m05s [pending]')
        self.assertEqual(saved['p'], {'t': now, 'k': 104000, 'r': 2000})

    def test_duration_needs_epoch_milliseconds_and_is_clamped_at_zero(self):
        """时长只在 startTime 是可信的 epoch 毫秒（> 1e12）时显示：epoch 秒会被算成几十年；起点在
        未来（时钟不同步）钳到 0s，不出负数。顺带卡住 s / m / h / d 四档的进位边界。"""
        now = self.NOW
        cases = {'seconds': (1_700_000_000, 'work'), 'edge': (10 ** 12, 'work'),
                 'future': ((now + 30) * 1000, 'work  — 0s'),
                 's59': ((now - 60) * 1000 + 1, 'work  — 59s'),
                 'm1': ((now - 60) * 1000, 'work  — 1m00s'),
                 'm59': ((now - 3599) * 1000, 'work  — 59m59s'),
                 'h1': ((now - 3600) * 1000, 'work  — 1h00m'),
                 'h23': ((now - 86399) * 1000, 'work  — 23h59m'),
                 'd1': ((now - 86400) * 1000, 'work  — 1d0h')}
        rows, _ = self.pinned({}, [{'id': i, 'status': 'running', 'description': 'work', 'startTime': t}
                                   for i, (t, _) in cases.items()])
        self.assertEqual(rows, {i: want for i, (_, want) in cases.items()})

    def test_context_left_warns_below_twenty_and_is_clamped_at_zero(self):
        """ctx 剩余恰好 20% 不带 ⚠、19% 才带；读数超过窗口（压缩前的瞬间）钳到 0%，不出负数。"""
        st = os.path.join(self.d, 'pct.json')
        rows = self.panel({'columns': 120, 'tasks': [
            {'id': i, 'description': 'work', 'tokenCount': tc, 'contextWindowSize': 1000000}
            for i, tc in (('p20', 800000), ('p19', 800001), ('over', 1250000))]}, st)
        self.assertEqual({r['id']: r['content'] for r in rows},
                         {'p20': 'work  — tok 800k · ctx 剩20%', 'p19': 'work  — tok 800k · ctx 剩19%⚠',
                          'over': 'work  — tok 1.3M · ctx 剩0%⚠'})

    def test_token_count_carries_to_the_next_unit_at_the_display_boundary(self):
        """kfmt 按最终显示精度进位：999.5 起是 1k、999500 起是 1M、99950000 起是 100M（不出
        100.0M）、999450000 起是 1B；边界下面一格仍是上一个单位的最大值。"""
        cases = DISPLAY['tokens']
        for raw, expected in DISPLAY['singleLine']:
            tasks = [{'id': 'a', 'description': raw}]
            rows, _ = self.pinned({}, tasks)
            self.assertEqual(rows['a'], expected)
        st = os.path.join(self.d, 'kfmt.json')
        rows = self.panel({'tasks': [{'id': str(n), 'tokenCount': tc} for n, (tc, _) in enumerate(cases)]}, st)
        self.assertEqual([r['content'] for r in rows], [f'tok {want}' for _, want in cases])

    def test_model_name_only_loses_a_leading_claude_and_a_trailing_1m(self):
        """模型名只去掉开头的 claude- 与末尾的 [1m]：出现在中间的不动。"""
        cases = [('claude-opus-5-5[1m]', 'opus-5-5'), ('claude-sonnet-5-5', 'sonnet-5-5'),
                 ('opus-5[1m]', 'opus-5'), ('my-claude-x', 'my-claude-x'), ('x[1m]y', 'x[1m]y')]
        st = os.path.join(self.d, 'model.json')
        rows = self.panel({'tasks': [{'id': str(n), 'model': m} for n, (m, _) in enumerate(cases)]}, st)
        self.assertEqual([r['content'] for r in rows], [want for _, want in cases])

    def test_name_already_in_the_description_is_not_repeated(self):
        """描述里已经带着名字时不再在行首重复一遍。"""
        st = os.path.join(self.d, 'dup.json')
        rows = self.panel({'columns': 120, 'tasks': [
            {'id': 'in', 'name': 'reviewer', 'description': 'reviewer checks the lock', 'model': 'm'},
            {'id': 'out', 'name': 'reviewer', 'description': 'checks the lock', 'model': 'm'}]}, st)
        self.assertEqual([r['content'] for r in rows],
                         ['reviewer checks the lock  — m', 'reviewer checks the lock  — m'])

    def test_non_positive_columns_fall_back_to_default_width(self):
        """columns 为 0 或负数（面板还没量出宽度）按默认 120 列：当真的话预算是负的，描述整个不放。"""
        st = os.path.join(self.d, 'cols.json')
        for cols in (0, -10):
            rows = self.panel({'columns': cols, 'tasks': [
                {'id': 'a', 'description': 'q' * 200, 'model': 'm'}]}, st)
            self.assertEqual(rows[0]['content'], 'q' * 113 + '…  — m', f'columns={cols}')

    def test_every_narrow_symbol_counts_as_one_column(self):
        """…↑↓↺↻⇡⇣ 是 3 字节但终端按 1 列画：逐个验证恰好放得下的描述不被多裁；换成真正的宽字符
        就超出 1 列、必须截断。"""
        st = os.path.join(self.d, 'narrow.json')
        chars = [chr(c) for c in sorted(NARROW)] + ['中']
        rows = self.panel({'columns': 18, 'tasks': [
            {'id': str(n), 'status': 'running', 'description': f'a{ch}bcdef', 'model': 'opus-5'}
            for n, ch in enumerate(chars)]}, st)
        self.assertEqual([r['content'] for r in rows],
                         [f'a{ch}bcdef  — opus-5' for ch in chars[:-1]] + ['a中bcd…  — opus-5'])

    def test_symlinked_state_file_is_neither_read_nor_merged(self):
        """状态文件必须是本人的普通文件，符号链接不跟随。渲染前那次读与锁内重读都得拦：前者放过会
        拿链接目标里的条目算速率，后者放过会把目标的条目并进新状态。写回用 mv 换掉链接本身，目标
        一个字节都不动。"""
        target = os.path.join(self.d, 'elsewhere.json')
        now = time.time()
        with open(target, 'w') as f:
            json.dump({'a': {'t': now - 5, 'k': 200000}, 'other': {'t': now - 5, 'k': 1}}, f)
        with open(target, 'rb') as f:
            original = f.read()
        st = os.path.join(self.d, 'link.json')
        os.symlink(target, st)
        rows = self.panel({'columns': 120, 'tasks': [
            {'id': 'a', 'status': 'running', 'description': 'work', 'tokenCount': 250000}]}, st)
        self.assertEqual(rows[0]['content'], 'work  — tok 250k', '渲染读了链接目标里的基线')
        self.assertFalse(os.path.islink(st), '写回没有换掉符号链接')
        with open(st) as f:
            self.assertEqual(sorted(json.load(f)), ['a'], '锁内重读把链接目标的条目并了进来')
        with open(target, 'rb') as f:
            self.assertEqual(f.read(), original, '链接目标被改动了')

    def test_temp_files_carry_the_prefix_the_daily_sweep_collects(self):
        """状态与失败标记的临时文件都建在状态文件旁、以 .claude-sl- 开头：进程在 mktemp 与 mv 之间
        被杀时，残留由主栏每日清理按这个前缀收走；换了前缀就永远留在缓存目录里。"""
        st = self.seeded()
        log = os.path.join(self.d, 'mktemp-log')
        env = self.shim('mktemp', 'printf "%s\\n" "$1" >> "' + log + '"\nexec "$REAL" "$@"')
        self.spawn(st, 'a', env=env).wait(timeout=60)     # 成功写回：状态的临时文件
        self.hold_lock(st)
        self.spawn(st, 'b', env=env).wait(timeout=60)     # 抢不到锁：busy 标记的临时文件
        self.assertEqual(self.reason(st), 'busy')
        with open(log) as f:
            templates = f.read().splitlines()
        self.assertEqual(len(templates), 2, templates)
        for t in templates:
            self.assertEqual(os.path.dirname(t), self.d)
            self.assertTrue(os.path.basename(t).startswith('.claude-sl-'), t)

    @unittest.skipIf(os.geteuid() == 0, 'root 对任何目录都可写，-w 判不出来')
    def test_unwritable_state_dir_skips_the_lock_and_records_nothing(self):
        """状态目录不可写时 mkdir 锁必然失败：不去抢（不白等 20 轮），也不把它记成写回失败。"""
        sub = os.path.join(self.d, 'ro')
        os.makedirs(sub)
        st = os.path.join(sub, 's.json')
        with open(st, 'w') as f:
            json.dump({'seed': {'t': time.time(), 'k': 1}}, f)
        log = os.path.join(self.d, 'sleep-log')
        env = self.shim('sleep', 'echo x >> "' + log + '"\nexit 0')
        os.chmod(sub, 0o500)
        try:
            rows = self.panel(json.loads(task('a')), st, env)
            left = os.listdir(sub)
        finally:
            os.chmod(sub, 0o700)
        self.assertEqual([r['id'] for r in rows], ['a'])
        self.assertFalse(os.path.exists(log), '目录不可写仍去抢锁，等满了重试')
        self.assertEqual(left, ['s.json'])

    def test_state_path_that_is_a_directory_is_left_alone(self):
        """状态路径被一个目录占住时不抢锁、不写回：此前若去掉 `[ ! -d "$STATE" ]`，mv -f 会把临时文件
        搬进那个目录里（还报成功），既不是状态也没有失败标记（12-10 补的变异缺口）。"""
        st = os.path.join(self.d, 's.json')
        os.makedirs(st)
        rows = self.panel(json.loads(task('a')), st, {})
        self.assertEqual([r['id'] for r in rows], ['a'])
        self.assertEqual(os.listdir(st), [], '临时文件被搬进了占位目录')
        self.assertFalse(os.path.exists(st + '.lock'), '锁没有释放或根本不该抢')
        self.assertFalse(os.path.exists(st + '.fail'), '路径问题不该记成写回失败')

    def test_default_state_path_is_per_user(self):
        tmp = os.path.join(self.d, 'T')
        os.makedirs(tmp, mode=0o700)
        # 空值等同上界未设置；TMPDIR 带尾斜杠也要归一成同一个私有根。
        self.spawn(os.path.join(tmp, 'unused.json'), 'a',
                   env={'CLAUDE_SUBAGENT_SL_STATE': '', 'TMPDIR': tmp + os.sep}).wait(timeout=60)
        root = os.path.join(tmp, f'claude-sl-{os.getuid()}')
        want = os.path.join(root, f'claude-subagent-sl-{os.getuid()}.json')
        self.assertTrue(os.path.isfile(want), '默认状态路径没有按用户隔离')
        self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(want).st_mode), 0o600)

    def test_claude_sl_tmp_isolates_panel_state(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt)
        self.spawn(os.path.join(self.d, 'unused.json'), 'a',
                   env={'CLAUDE_SUBAGENT_SL_STATE': '', 'CLAUDE_SL_TMP': slt}).wait(timeout=60)
        want = os.path.join(slt, f'claude-subagent-sl-{os.getuid()}.json')
        self.assertTrue(os.path.isfile(want), 'CLAUDE_SL_TMP 没有同时隔离面板状态')

    def test_explicit_state_file_wins(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt)
        st = os.path.join(self.d, 'own.json')
        self.spawn(st, 'a', env={'CLAUDE_SL_TMP': slt,
                                 'CLAUDE_SUBAGENT_SL_STATE': st}).wait(timeout=60)
        self.assertTrue(os.path.isfile(st))
        self.assertFalse(os.path.exists(
            os.path.join(slt, f'claude-subagent-sl-{os.getuid()}.json')),
            '显式 CLAUDE_SUBAGENT_SL_STATE 应压过 CLAUDE_SL_TMP')

    def test_symlink_cache_root_is_not_used(self):
        tmp = os.path.join(self.d, 'T')
        target = os.path.join(self.d, 'target')
        os.makedirs(tmp, mode=0o700)
        os.makedirs(target)
        os.symlink(target, os.path.join(tmp, f'claude-sl-{os.getuid()}'))
        self.spawn(os.path.join(self.d, 'in.json'), 'a',
                   env={'CLAUDE_SUBAGENT_SL_STATE': '', 'TMPDIR': tmp}).wait(timeout=60)
        self.assertFalse(os.path.exists(
            os.path.join(target, f'claude-subagent-sl-{os.getuid()}.json')),
            '状态被写进了符号链接指向的目录')

    def test_state_is_not_kept_under_a_root_owned_by_someone_else(self):
        """缓存根是别人的目录（哪怕人人可写）时只渲染、不写状态；自定义配置目录下也不在里面建
        profile 子目录。"""
        root = next((p for p in ('/private/tmp', '/tmp') if os.path.isdir(p) and not os.path.islink(p)), None)
        if root is None or os.stat(root).st_uid == os.getuid() or not os.access(root, os.W_OK):
            self.skipTest('没有别人拥有、本人可写的真实目录（以 root 运行时如此）')

        def remove(paths):
            for p in paths:
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                elif os.path.lexists(p):
                    os.unlink(p)

        for case, extra in (('默认配置目录', {}),
                            ('自定义配置目录', {'CLAUDE_CONFIG_DIR': os.path.join(self.d, 'profile')})):
            with self.subTest(case):
                env = dict(extra, CLAUDE_SL_TMP=root, CLAUDE_SUBAGENT_SL_STATE='')
                state = self.panel_facts(env)['state']
                paths = [os.path.dirname(state)] if extra else [state, state + '.lock', state + '.fail']
                if any(os.path.lexists(p) for p in paths):
                    self.skipTest(f'{paths[0]} 运行前就在')
                self.addCleanup(remove, paths)              # 只清运行前不存在的
                rows = self.panel(json.loads(task('a')), '', env)
                self.assertEqual([r['id'] for r in rows], ['a'])
                self.assertEqual([p for p in paths if os.path.lexists(p)], [])

    def test_cache_path_with_spaces_and_unicode(self):
        tmp = os.path.join(self.d, 'T 空 格')
        os.makedirs(tmp, mode=0o700)
        self.spawn(os.path.join(self.d, 'in.json'), 'a',
                   env={'CLAUDE_SUBAGENT_SL_STATE': '', 'TMPDIR': tmp}).wait(timeout=60)
        want = os.path.join(tmp, f'claude-sl-{os.getuid()}',
                            f'claude-subagent-sl-{os.getuid()}.json')
        self.assertTrue(os.path.isfile(want), '含空格 / 中文的缓存路径不可用')

    def panel_facts(self, env):
        return run_facts(SCRIPT, dict(self.env, **env))[0]

    def test_facts_escape_newlines_in_state_path(self):
        slt = os.path.join(self.d, 's\nlt')
        os.makedirs(slt)
        f = self.panel_facts({'CLAUDE_SL_TMP': slt})
        want = os.path.join(slt, f'claude-subagent-sl-{os.getuid()}.json')
        self.assertEqual(f['state'], want.replace('\n', '\\n'))

    def test_panel_scoped_default_root_matches_main(self):
        from _util import REPO, run_facts
        cfg = os.path.join(self.d, 'cfg')
        os.makedirs(cfg)
        tmp = os.path.join(self.d, 'T')
        os.makedirs(tmp, mode=0o700)
        env = dict(self.env, CLAUDE_CONFIG_DIR=cfg, TMPDIR=tmp)
        main_facts, _ = run_facts(os.path.join(REPO, 'src', 'statusline-command.sh'), env)
        panel_facts, _ = run_facts(SCRIPT, env)
        state_dir = os.path.dirname(panel_facts['state'])
        self.assertEqual(state_dir, main_facts['slt'])
        self.assertTrue(state_dir.startswith(os.path.join(tmp, f'claude-sl-{os.getuid()}-profile-')))

    def test_facts_report_expected_state_path_for_invalid_scoped_explicit_root(self):
        cfg = os.path.join(self.d, 'cfg')
        os.makedirs(cfg)
        missing = os.path.join(self.d, 'missing')
        f = self.panel_facts({'CLAUDE_CONFIG_DIR': cfg, 'CLAUDE_SL_TMP': missing})
        self.assertTrue(f['state'].startswith(missing + '/profile-'), f['state'])
        self.assertFalse(f['state'].startswith('/claude-'), '显式根无效时自述了根目录下的虚假路径')

    def test_facts_report_state_path_without_touching_disk(self):
        """--facts：面板自述状态文件路径给诊断工具；只读，不建缓存目录。"""
        tmp = os.path.join(self.d, 'T')
        os.makedirs(tmp)
        f = self.panel_facts({'TMPDIR': tmp + os.sep})
        root = os.path.join(tmp, f'claude-sl-{os.getuid()}')
        self.assertEqual(f, {'cc-pills-facts': '6', 'state_explicit': '0',
                             'state': os.path.join(root, f'claude-subagent-sl-{os.getuid()}.json')})
        self.assertEqual(os.listdir(tmp), [], '自述模式建了缓存目录')
        slt = os.path.join(self.d, 'slt')
        self.assertEqual(self.panel_facts({'CLAUDE_SL_TMP': slt})['state'],
                         os.path.join(slt, f'claude-subagent-sl-{os.getuid()}.json'))
        f = self.panel_facts({'CLAUDE_SUBAGENT_SL_STATE': '/x/y.json', 'CLAUDE_SL_TMP': slt})
        self.assertEqual((f['state'], f['state_explicit']), ('/x/y.json', '1'))


if __name__ == '__main__':
    unittest.main()
