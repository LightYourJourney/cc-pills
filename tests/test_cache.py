"""缓存目录隔离、权限与缓存内容安全。

默认缓存目录必须是每用户私有（0700），文件只允许本人读写（0600）；读取前还要确认
所有者是当前进程（跨用户预置的文件一律忽略）。token / theme 缓存来自磁盘，按不可信
数据对待：控制字符不得进入状态栏输出。
"""
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from _util import SCRIPT, TOKENS, Sandbox, color_of, run_facts, strip, tok_line
from _util import THEME as theme


_PALETTE = []


def palette(*lines, first='THEME=dracula/12/tint/on/v8'):
    """一份完整的色板（真实助手按 dracula / tint 算出的全部颜色键）后接要测的那几行；后写的同名键
    覆盖前面的。缺键的色板整份不可用（12-10），只写两三个键的色板到不了被测的那段代码。
    不带 W_* / X_*：字重与 256 色备用色号由用例自己给，才看得出「没有时的回落」。"""
    if not _PALETTE:
        d = tempfile.mkdtemp(prefix='ccpills-palette-')
        try:
            out = os.path.join(d, 'p')
            subprocess.run([sys.executable, theme.__file__, 'dracula', out, '12', 'tint', '7'],
                           check=True, timeout=60)
            with open(out) as f:
                _PALETTE.extend(l for l in f.read().splitlines() if l[:2] in ('P_', 'T_', 'L_', 'F_', 'E_', 'B_'))
        finally:
            shutil.rmtree(d, ignore_errors=True)
    return '\n'.join([first] + _PALETTE + list(lines)) + '\n'


class CacheBase(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-cache-')
        self.tmpdir = os.path.join(self.d, 'T')      # 模拟 TMPDIR 私有根
        os.makedirs(self.tmpdir, mode=0o700)
        self.cfg = os.path.join(self.d, 'cfg')
        os.makedirs(self.cfg)
        with open(os.path.join(self.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = dracula\nstatus_page = off\n')
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ('CLAUDE_SL_TMP', 'CLAUDE_SL_NO_REFRESH', 'TERM_PROGRAM',
                                 'LC_TERMINAL', 'ITERM_PROFILE', 'ANTHROPIC_BASE_URL',
                                 'CLAUDE_CONFIG_DIR')}
        self.env.update(TMPDIR=self.tmpdir, XDG_CONFIG_HOME=self.cfg, HOME=self.d,
                        COLORTERM='truecolor', TERM='xterm-256color')

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def private(self):
        return os.path.join(self.tmpdir, f'claude-sl-{os.getuid()}')

    def render(self, sid='cachetest', env=None, cols=200, raw=False):
        data = json.dumps({
            'session_id': sid, 'cwd': self.d, 'model': {'display_name': 'Opus 5.5'},
            'context_window': {'used_percentage': 42, 'total_input_tokens': 419000,
                               'context_window_size': 1000000},
            'cost': {'total_cost_usd': 17.54, 'total_api_duration_ms': 1000}})
        e = dict(self.env, COLUMNS=str(cols), CLAUDE_SL_NO_REFRESH='1', **(env or {}))
        r = subprocess.run(['bash', SCRIPT], input=data, capture_output=True,
                           text=True, env=e, timeout=60)
        return r if raw else r.stdout

    def refresh(self, env):
        return subprocess.run(['bash', SCRIPT, '--refresh', self.d, '-', 'cachetest', 'sub'],
                              capture_output=True, env=env, timeout=60)


class DefaultDir(CacheBase):
    def test_preview_skips_fifo_config(self):
        conf = os.path.join(self.cfg, 'claude-statusline.conf')
        os.unlink(conf)
        os.mkfifo(conf)
        # 若回归，超时关闭这个写端后可唤醒阻塞的读取进程。
        fd = os.open(conf, os.O_RDWR | os.O_NONBLOCK)
        try:
            result = subprocess.run(['bash', 'tools/preview.sh', 'tint'], cwd=os.path.dirname(os.path.dirname(SCRIPT)),
                                    env=dict(self.env, PREVIEW_COLS='70', CDPATH='.'),
                                    capture_output=True, text=True, timeout=20)
        finally:
            os.close(fd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('━━ 场景'), 3)

    def test_preview_ignores_outer_claude_config_dir(self):
        profile = os.path.join(self.d, 'profile')
        os.makedirs(profile)
        r = subprocess.run(['bash', 'tools/preview.sh', 'tint'],
                           cwd=os.path.dirname(os.path.dirname(SCRIPT)),
                           env=dict(self.env, PREVIEW_COLS='160', CLAUDE_CONFIG_DIR=profile),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('118M', strip(r.stdout))

    def test_default_dir_is_per_user_private(self):
        """没有 CLAUDE_SL_TMP 时只读 $TMPDIR/claude-sl-<uid>，不读 /tmp 的旧位置。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        with open(os.path.join(p, 'claude-sl-tok-cachetest.cache'), 'w') as f:
            f.write(tok_line(**{'in': '777M'}, msgs='999'))
        out = self.render()
        self.assertIn('↑777M', out, '默认缓存目录不是每用户私有目录')
        self.assertIn('m999', out)

    def test_refresh_creates_private_dir(self):
        self.refresh(self.env)
        p = self.private()
        self.assertTrue(os.path.isdir(p), '后台刷新没有创建私有缓存目录')
        st = os.stat(p)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)
        self.assertEqual(st.st_uid, os.getuid())

    def test_explicit_cache_dir_is_not_created(self):
        """显式 CLAUDE_SL_TMP 的生命周期归调用方：目录不存在时渲染与后台刷新都不代为创建
        （doctor 据此报 FAIL 并给出 mkdir 命令；代建会把写错的路径悄悄变成一个新缓存根）。"""
        slt = os.path.join(self.d, 'missing-slt')
        r = self.refresh(dict(self.env, CLAUDE_SL_TMP=slt))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b'', b''))
        self.assertFalse(os.path.exists(slt), '后台刷新代建了显式 CLAUDE_SL_TMP')
        self.assertIn('ctx 42%', self.render(env={'CLAUDE_SL_TMP': slt}))
        self.assertFalse(os.path.exists(slt), '渲染代建了显式 CLAUDE_SL_TMP')

    def test_new_private_dir_is_0700_under_permissive_umask(self):
        """权限不能指望调用方的 umask：umask 000 时 mkdir 默认给 0777，同机其他用户就能读。"""
        p = self.private()
        self.assertFalse(os.path.exists(p))
        subprocess.run(['bash', '-c', 'umask 000; exec "$@"', 'x', 'bash', SCRIPT,
                        '--refresh', self.d, '-', 'cachetest', 'sub'],
                       env=self.env, capture_output=True, timeout=60)
        self.assertTrue(os.path.isdir(p), '没有创建私有缓存目录')
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o700, 'umask 000 下缓存根不是 0700')

    def test_existing_private_dir_is_tightened(self):
        """上次被杀在 mkdir 与 chmod 之间、或旧版本留下的宽松权限：每次刷新都要收紧。"""
        p = self.private()
        os.makedirs(p, mode=0o755)
        os.chmod(p, 0o755)
        self.refresh(self.env)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o700, '已存在的宽松缓存根没有被收紧')

    def test_migration_does_not_overwrite_the_private_copy(self):
        """私有根已有同名文件时不迁入：共享 /tmp 里旧版本留下的值不能盖掉新值。"""
        sid = f'ccpills-mig2-{os.getpid()}-{time.time_ns()}'
        name = f'claude-sl-tok-{sid}.cache'
        src = os.path.join('/tmp', name)

        def cleanup():
            if os.path.exists(src):
                os.unlink(src)
        self.addCleanup(cleanup)
        with open(src, 'w') as f:
            f.write(tok_line(**{'in': '777M'}, msgs='999'))
        p = self.private()
        os.makedirs(p, mode=0o700, exist_ok=True)
        dst = os.path.join(p, name)
        with open(dst, 'w') as f:
            f.write(tok_line(**{'in': '30M'}, msgs='1'))
        subprocess.run(['bash', SCRIPT, '--refresh', self.d, '-', sid, 'sub'],
                       env=self.env, capture_output=True, timeout=60)
        with open(dst) as f:
            self.assertNotIn('777M', f.read(), '共享 /tmp 的旧文件覆盖了私有根里的新值')

    def test_legacy_tmp_files_are_migrated(self):
        """旧版写在共享 /tmp 的本会话文件要迁入私有目录（唯一名字，跑完清理）。"""
        sid = f'ccpills-mig-{os.getpid()}-{time.time_ns()}'
        names = (f'claude-sl-tok-{sid}.cache', f'claude-sl-skip-{sid}',
                 f'claude-statusline-{sid}.json')
        paths = [os.path.join('/tmp', n) for n in names]

        def cleanup():
            for p in paths:
                try:
                    os.unlink(p)
                except OSError:
                    pass
        self.addCleanup(cleanup)
        with open(paths[0], 'w') as f:
            f.write(tok_line(**{'in': '30M'}, msgs='1'))
        with open(paths[1], 'w') as f:
            f.write('sig\t1\n')
        with open(paths[2], 'w') as f:
            f.write('{"v":9}')
        r = subprocess.run(['bash', SCRIPT, '--refresh', self.d, '-', sid, 'sub'],
                           env=self.env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0)
        p = self.private()
        for n in names:
            self.assertTrue(os.path.isfile(os.path.join(p, n)), f'{n} 未迁移')
            self.assertFalse(os.path.exists(os.path.join('/tmp', n)), f'/tmp/{n} 仍在')
        # 重复迁移要幂等：第二次刷新既不能把文件搬回去，也不能覆盖已迁移的内容
        def read(n):
            with open(os.path.join(p, n)) as f:
                return f.read()
        before = {n: read(n) for n in names}
        r = subprocess.run(['bash', SCRIPT, '--refresh', self.d, '-', sid, 'sub'],
                           env=self.env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0)
        for n in names:
            self.assertTrue(os.path.isfile(os.path.join(p, n)), f'重复刷新后 {n} 消失')
            self.assertFalse(os.path.exists(os.path.join('/tmp', n)), f'重复刷新把 {n} 搬回了 /tmp')
        self.assertEqual(read(names[1]), before[names[1]], '重复迁移覆盖了已迁移的跳过标记')


class Modes(CacheBase):
    def test_cache_files_are_owner_only(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        r = self.refresh(dict(self.env, CLAUDE_SL_TMP=slt))
        self.assertEqual(r.returncode, 0)
        files = [f for f in os.listdir(slt) if os.path.isfile(os.path.join(slt, f))]
        self.assertTrue(files, '刷新没有写出任何缓存')
        for f in files:
            mode = stat.S_IMODE(os.stat(os.path.join(slt, f)).st_mode)
            self.assertEqual(mode, 0o600, f'{f} 的模式是 {oct(mode)}，应为 0600')


class ContentSafety(CacheBase):
    def test_token_cache_cannot_inject_escapes(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        with open(os.path.join(slt, 'claude-sl-tok-inj.cache'), 'w') as f:
            f.write(tok_line(**{'in': '30M\x1b]52;c;SGVsbG8=\x07', 'out': '290k',
                                'turn': '1.8400', 'hit': '97.4', 'msgs': '1'}))
        out = self.render('inj', {'CLAUDE_SL_TMP': slt})
        self.assertNotIn('\x1b]52;', out, '缓存内容里的 OSC 序列进入了状态栏')
        self.assertIn('hit 97.4%', out, '合法内容不应被整段丢弃')

    def test_token_cache_values_must_have_the_expected_shape(self):
        """缓存里的值只按生产者会写的形状收（宁缺勿假）：字母数字加 . $ / 或「用尽」，形状不对
        的那一项按没有处理，别的项照常显示。"""
        with Sandbox() as sb:
            sb.write_tok('shape', **{'in': '30M', 'out': '290k', 'turn': '1.8400', 'hit': '97.4',
                                     'msgs': 'a[$(id)]', 'comp': '1 2', 'q5out': '$(id)'})
            out = strip(sb.render(sb.stdin('shape', q5=40), cols=240))
        for bad in ('id)', 'a[', '1 2'):
            self.assertNotIn(bad, out, '形状不对的缓存值上了屏')
        for good in ('↑30M', '↓290k', '+$1.84', 'hit 97.4%', '5h 40%'):
            self.assertIn(good, out, '形状正确的值不应受牵连')

    def test_token_cache_values_have_a_length_cap(self):
        """缓存里的值另有长度上限 64（12-10 用户裁定）：生产者写得出的最长值约 31 个字符
        （窗口标识「1.7976931348623157e+308,monthly」），超长的只能是坏数据，按没有处理——
        否则一个字符集合法的超长值会原样上屏。恰好 64 个字符的照收。"""
        with Sandbox() as sb:
            for n, shown in ((64, True), (65, False)):
                sb.write_tok('len', **{'in': '9' * n, 'out': '290k', 'hit': '97.4'})
                out = strip(sb.render(sb.stdin('len'), cols=400))
                self.assertEqual('↑' + '9' * n in out, shown, f'{n} 个字符的值：{out}')
                self.assertIn('hit 97.4%', out, '一个值超长，别的项不应受牵连')
            # 窗口标识走另一条字符集分支，同样受限：超长的标识按没有处理，预测按旧缓存（无标识）显示
            d = sb.stdin('lenw', q5=60)
            reset = str(d['rate_limits']['five_hour']['resets_at'])
            for value, shown in (('1' * 64, False), ('1' * 65, True), (reset, True)):
                sb.write_tok('lenw', q5lv='warn', q5out='36m', q5reset=value)
                out = strip(sb.render(d, cols=400))
                self.assertEqual('out 36m' in out, shown, f'q5reset 长 {len(value)}：{out}')

    def test_comp_must_be_a_short_decimal(self):
        """comp 要进 [ -gt ]：非数字 / 超过 9 位会让 [ ] 报「需要整数」写 stderr；前导零按十进制规范化。"""
        with Sandbox() as sb:
            # 2^64 + 1：不限位数的话 $((10#…)) 会静默回绕成 1，显示「↻1」
            for comp, want in (('x', ''), ('1.5', ''), ('9999999999999999999', ''),
                               ('18446744073709551617', ''), ('1000000000', ''), ('999999999', '↻999999999'),
                               ('000', ''), ('007', '↻7'), ('3', '↻3')):
                sb.write_tok('cp', comp=comp)
                r = sb.render(sb.stdin('cp', q5=20), raw=True)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'comp={comp!r}')
                if want:
                    self.assertIn(want, o, f'comp={comp!r}')
                else:
                    self.assertNotIn('↻', o, f'comp={comp!r} 仍被展示')

    def test_malformed_money_does_not_take_down_the_cost_group(self):
        """1.2.3 能过取值形状检查，进算术就报错，整个费用组（会话费用、本轮花费、今日）一起消失。
        会话费用本身隐藏时本轮花费跟着隐藏（12-11 用户裁定：附属项不单独出现），今日照常。"""
        with Sandbox() as sb:
            sb.write_tok('money', **{'rcost': '1.2.3', 'turn': '1.8400', 'rtoday': '23.4000'})
            r = sb.render(sb.stdin('money'), cols=240, raw=True,
                          env={'ANTHROPIC_BASE_URL': 'https://relay.example'})
        out = strip(r.stdout)
        self.assertIn('$23.40', out, '一个金额坏了，同组的其他项也跟着消失')
        self.assertNotIn('+$', out, '会话费用隐藏了，本轮花费却单独留下')
        self.assertEqual(r.stderr, '', '金额形状不对时报了错')

    def test_unknown_level_renders_like_no_level(self):
        """等级读入时不单独认（见 DECISIONS），由 verdict 只认四个已知值：缓存里写未知
        等级，渲染结果与不写等级逐字节相同。另用 warn 对照，证明这三项等级确实进了渲染。"""
        lv = ('q5lv', 'q7lv', 'splv')
        with Sandbox() as sb:
            st = sb.stdin('lv', q5=40, q7=30, spend={'used_percentage': 30, 'period': 'daily'})
            outs = {}
            for name, val in (('none', None), ('zzz', 'zzz'), ('warn', 'warn')):
                sb.write_tok('lv', **({k: val for k in lv} if val else {}))
                outs[name] = sb.render(st, cols=240)
        self.assertEqual(outs['zzz'], outs['none'], '未知等级被当成了某个已知等级')
        self.assertNotEqual(outs['warn'], outs['none'], '对照失效：已知等级没有改变渲染')

    def test_theme_cache_color_values(self):
        """色板里的颜色值只收三段十进制 R;G;B，别的写法按缺这个键算；缺的键没有可退的旧键时整份色板
        不用（无色）。收下的值前导零按十进制读，超过 255 截到 255。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        cache = os.path.join(slt, 'claude-sl-theme-term-other.cache')
        for value, want in (('a;b;c', None), ('1;2\x1b]0;pwn\x07', None), ('1;2', None), ('1;2;3;4', None),
                            ('1;;3', None), (';2;3', None), ('1;2;', None),
                            ('008;200;031', '8;200;31'), ('300;8;31', '255;8;31'),
                            ('18446744073709551616;000000000000000000008;31', '255;8;31')):
            with self.subTest(value=value):
                with open(cache, 'w') as f:
                    f.write(re.sub(r'(?m)^L_CTX=.*$', lambda _: f'L_CTX={value}', palette()))
                r = self.render('th', {'CLAUDE_SL_TMP': slt}, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''))
                self.assertIn('ctx 42%', strip(r.stdout))
                if want is None:
                    self.assertNotIn('\x1b', r.stdout)
                else:
                    self.assertIn(f'38;2;{want}mctx', r.stdout)

    def test_optional_palette_values_cannot_come_from_environment(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt)
        with open(os.path.join(slt, 'claude-sl-theme-term-other.cache'), 'w') as f:
            f.write(palette('L_CTX=200;200;100', 'X_L_CTX=999', 'W_ACC=8'))
        out = self.render('env', {'CLAUDE_SL_TMP': slt, 'COLORTERM': '',
                                  'X_L_CTX': 'bad-override', 'W_ACC': 'bad-weight'})
        self.assertIn(f'38;5;{theme.q256([200, 200, 100])}mctx', out)
        self.assertRegex(out, r'\x1b\[1;38;5;\d+m\$17\.54')

    def test_theme_cache_rejects_non_numeric_weight(self):
        """W_* 是字重 SGR，会原样拼进 "[<W_ACC>;38;…m"：缓存里写非数字（带真实 OSC）就是
        注入点。数字校验不过时该项按没有处理，回落到默认字重 1。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        with open(os.path.join(slt, 'claude-sl-theme-term-other.cache'), 'w') as f:
            f.write(palette('W_ACC=1m\x1b]0;PWNED\x07\x1b[1'))
        out = self.render('thw', {'CLAUDE_SL_TMP': slt})
        self.assertNotIn('PWNED', out, '色板缓存里的 W_* 非数值被拼进了 SGR')
        self.assertNotIn('\x1b]', out, 'W_* 里的 OSC 序列进入了状态栏')
        self.assertIn('42%', strip(out), '合法内容不应被整段丢弃')
        self.assertRegex(out, r'\x1b\[1;38;2;[0-9;]+m\$17\.54', '费用没有回落到默认字重 1')

    def test_theme_cache_x_override_validated_as_16_to_255(self):
        """X_<键> 是 256 色备用色号，会原样进 "38;5;<n>"：只接受纯十进制 16–255。
        越界 / 非数字 / 多段 / 空一律丢弃并回落正常量化（不报错）；前导零按 10# 读，
        所以 00123 与 123 等价——若按 8# 读会变成 83。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        cache = os.path.join(slt, 'claude-sl-theme-term-other.cache')
        def run(value):
            with open(cache, 'w') as f:
                f.write(palette('L_CTX=200;200;100', f'X_L_CTX={value}'))
            return self.render('thx', {'CLAUDE_SL_TMP': slt, 'COLORTERM': ''}, raw=True)

        # 16 与 255 是合法边界（检查改成 -ge 17 / -le 254 时要失败）
        for value, want in (('123', 123), ('00123', 123), ('16', 16), ('255', 255)):
            r = run(value)
            self.assertEqual((r.returncode, r.stderr), (0, ''), f'X_L_CTX={value!r} 报错')
            self.assertIn(f'38;5;{want}mctx', r.stdout,
                          f'X_L_CTX={value!r} 没有被采用（前导零要按十进制读）')
        for value in ('300', '15', 'abc', '1;2', '', '000300'):
            r = run(value)
            self.assertEqual((r.returncode, r.stderr), (0, ''), f'X_L_CTX={value!r} 报错')
            self.assertNotIn('38;5;123', r.stdout, f'X_L_CTX={value!r} 越界/非法值仍被采用')
            self.assertIn(f'38;5;{theme.q256([200, 200, 100])}', r.stdout,
                          f'X_L_CTX={value!r} 被丢弃后没有回落正常量化')
            self.assertIn('42%', strip(r.stdout))

    def test_theme_cache_x_alias_does_not_fall_back_to_source_key(self):
        """T_MODEL / T_TER / T_CRIT / L_Q7 缺 X_ 行时不能沿用源键的备用色号：tokyo-glass 的
        T_MODEL 是冷蓝、T_TER 是三级灰、T_CRIT 是强红，各自与源键不同色；T_CRIT 缺 X_ 只说明
        它自身量化后达标，不说明可以借用 T_BAD 的 X_。本键有值、没有 X_ 时按自身量化。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        with open(os.path.join(slt, 'claude-sl-theme-term-other.cache'), 'w') as f:
            f.write(palette('T_MODEL=120;30;40', 'X_T_NEU=123'))
        r = self.render('thx', {'CLAUDE_SL_TMP': slt, 'COLORTERM': ''}, raw=True)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        self.assertNotIn('38;5;123mOpus', r.stdout,
                         'X_T_MODEL 缺失时借用了 X_T_NEU（T_MODEL 应按自身量化）')
        self.assertIn(f'38;5;{theme.q256([120, 30, 40])}mOpus', r.stdout,
                      'T_MODEL 有值但没有 X_ 时没有按自身量化')
        # 液位的分界恰好落在 42% 中间（已填 / 未填换底色），所以只认到第一个字符
        self.assertIn('38;5;123m 4', r.stdout, 'T_NEU 自己的 X_ 没有生效')

    def test_theme_cache_key_cannot_run_commands(self):
        """printf -v 的目标名来自缓存：数组下标里的 $(…) 会被求值，键必须先按字符集校验。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        marker = os.path.join(self.d, 'pwned')
        with open(os.path.join(slt, 'claude-sl-theme-term-other.cache'), 'w') as f:
            f.write('THEME=dracula/12/tint/on/v8\nP_NEU=40;40;40\nP_CTX=40;40;40\nT_NEU=230;230;230\n'
                    f'P_x[$(touch {marker})]=1;2;3\n')
        out = self.render('thk', {'CLAUDE_SL_TMP': slt})
        self.assertFalse(os.path.exists(marker), '色板缓存的键触发了命令执行')
        self.assertIn('42%', strip(out))

    def test_theme_cache_for_another_theme_is_not_used(self):
        """色板缓存首行的主题名必须与配置的 theme 相符：别的主题的色板不能给当前主题上色（整行
        无色，等后台按首行不符重算）；相符时才有 24 位色。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        color = re.compile(r'\x1b\[[0-9;]*[34]8;2;')
        for theme, colored in (('nord', False), ('dracula', True)):
            with open(os.path.join(slt, 'claude-sl-theme-term-other.cache'), 'w') as f:
                f.write(palette(first=f'THEME={theme}/12/tint/on/v8'))
            out = self.render('thm', {'CLAUDE_SL_TMP': slt})
            self.assertIn('42%', strip(out))
            self.assertEqual(bool(color.search(out)), colored,
                             f'缓存主题 {theme}、配置 dracula：着色与否不对 {out!r}')

    def test_token_cache_number_cannot_run_commands(self):
        """命中率要进算术展开取整：$((…)) 会把变量内容当表达式求值，非数字必须先丢弃。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        marker = os.path.join(self.d, 'pwned')
        with open(os.path.join(slt, 'claude-sl-tok-arith.cache'), 'w') as f:
            f.write(tok_line(**{'in': '30M', 'out': '290k', 'hit': f'a[$(touch {marker})].5'}))
        out = self.render('arith', {'CLAUDE_SL_TMP': slt})
        self.assertFalse(os.path.exists(marker), 'token 缓存的命中率字段触发了命令执行')
        self.assertNotIn('hit', out, '非数字的命中率不该显示')
        self.assertIn('↑30M', out, '其余合法字段不应被连带丢弃')

    def test_token_cache_hit_must_be_digits_dot_digits(self):
        """命中率只收「数字.数字」：1.2.3 与 x.9 能过前面的取值字符集（字母数字 . $ /），但不是
        生产者会写的形状，须在进取整之前丢掉——不显示、不报错，其余字段照常。"""
        for bad in ('1.2.3', 'x.9'):
            with Sandbox() as sb:
                sb.write_tok('hitshape', **{'in': '30M', 'out': '290k', 'hit': bad})
                r = sb.render(sb.stdin('hitshape'), cols=240, raw=True)
            out = strip(r.stdout)
            self.assertNotIn('hit', out, f'形状不对的命中率 {bad} 上了屏')
            self.assertEqual(r.stderr, '', f'命中率 {bad} 进了算术展开')
            self.assertIn('↑30M', out, '其余合法字段不应被连带丢弃')

    def test_hit_ratio_rounds_half_up_in_short_form(self):
        """窄屏只写取整后的「N%」：小数部分 ≥ .5 进位（97.5 → 98%），.4 舍去（97.4 → 97%）。"""
        with Sandbox() as sb:
            for hit, want in (('97.5', '98%'), ('97.4', '97%')):
                sb.write_tok('round', hit=hit)
                out = strip(sb.render(sb.stdin('round'), cols=40))
                self.assertNotIn('hit', out, '40 列应已降到只剩取整百分比')
                self.assertTrue(out.rstrip().endswith(want + ''),
                                f'命中率 {hit} 应显示 {want}，实际 {out!r}')

    def test_compact_hit_uses_the_original_ratio(self):
        with Sandbox() as sb:
            d = sb.stdin('precise', prompt_cache={'hit_ratio': 0.9845})
            self.assertIn('hit 98.5%', strip(sb.render(d)))
            self.assertIn('98%', strip(sb.render(d, cols=40)))
            sb.write_tok('precise', hit='97.5', hit0='97')
            self.assertIn('97%', strip(sb.render(d, cols=40)))

    def test_process_hit_has_a_source_and_rounds_decimal_ties(self):
        with Sandbox() as sb:
            for ratio, wide, narrow in ((0.5005, '50.1', 50), (0.145, '14.5', 15),
                                        (0.5004999999999998, '50.0', 50), (0.14499999999999996, '14.5', 14),
                                        (1e-8, '0.0', 0), (1, '100.0', 100)):
                d = sb.stdin(prompt_cache={'hit_ratio': ratio})
                self.assertIn(f'进程 hit {wide}%', strip(sb.render(d, 240)), ratio)
                self.assertIn(f'进程{narrow}%', strip(sb.render(d, 40)), ratio)
            sb.write_tok('t1', hit='87.3', hit0='12')
            self.assertIn('hit 87.3%', strip(sb.render(d, 240)))
            compact = strip(sb.render(d, 40))
            self.assertIn('87%', compact)
            self.assertNotIn('进程', compact)
            self.assertNotIn('12%', compact)

    def test_partial_hit_is_prefixed_in_both_forms(self):
        with Sandbox() as sb:
            d = sb.stdin(prompt_cache={'hit_ratio': 0.5})
            sb.write_tok('t1', hit='97.8', hit0='98', hitpart='1')
            self.assertIn('hit ~97.8%', strip(sb.render(d, 240)))
            self.assertIn('~98%', strip(sb.render(d, 40)))
            sb.write_tok('t1', hitpart='1')                 # 只有标记、没有会话值：进程读数不加 ~
            self.assertIn('进程 hit 50.0%', strip(sb.render(d, 240)))

    def test_subscription_mode_hides_relay_turn(self):
        """模式刚切换时缓存里还留着中转站口径的 rcost + turn：订阅模式下本轮花费与中转站金额
        都必须隐藏，否则会显示不属于当前模式的 +$1.84。"""
        with Sandbox() as sb:
            sb.write_tok('rr', rcost='3.2100', turn='1.8400')
            o = strip(sb.render(sb.stdin('rr')))
            self.assertIn('$17.54', o)
            self.assertNotIn('+$1.84', o, '订阅模式显示了中转站口径的本轮花费')
            o = strip(sb.render(sb.stdin('rr'), env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
            self.assertIn('+$1.84', o, '对照失效：中转站模式本应显示本轮花费')

    def test_relay_mode_hides_a_turn_without_a_matching_ledger_cost(self):
        """中转站模式下缓存里没有（或口径对不上的）rcost，会话费用回落到 stdin 的「$x*」：缓存里残留的本轮花费
        （订阅口径的 stdin 差额）不能挂在它后面。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox() as sb:
            sb.write_tok('rt', turn='1.8400')
            o = strip(sb.render(sb.stdin('rt'), env=relay))
            self.assertIn('$17.54*', o)
            self.assertNotIn('+$1.84', o)
            sb.write_tok('rt', rcost='3.2100', rsource='local-stale', turn='1.8400')    # 口径（计价配置）对不上
            o = strip(sb.render(sb.stdin('rt'), env=relay))
            self.assertNotIn('+$1.84', o)
            sb.write_tok('rt', rsource='local', turn='1.8400')            # 口径对得上，只是没有账本金额
            o = strip(sb.render(sb.stdin('rt'), env=relay))
            self.assertIn('$17.54*', o)
            self.assertNotIn('+$1.84', o)

    def test_leading_zero_hit_ratio_is_decimal(self):
        """hit=08.5 要按十进制读成 8.5（短写法 9%），不能让它进算术展开时报非法八进制。"""
        with Sandbox() as sb:
            sb.write_tok('hz', hit='08.5')
            r = sb.render(sb.stdin('hz', q5=20), cols=40, raw=True)
            self.assertEqual(r.stderr, '', '前导零命中率进了算术展开')
            o = strip(r.stdout)
            self.assertNotIn('08.5', o)
            self.assertRegex(o, r'(?<![\d.])9%', '08.5 没有按十进制进位成 9%')

    def test_subscription_quota_wins_over_relay_env(self):
        """stdin 里有 5h / 7d 额度就是订阅，即使同时设了非官方 ANTHROPIC_BASE_URL（例如把别的
        工具的环境变量带进来了）：费用仍是 $17.54，不加中转站口径的 * 标记。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example/v1'}
        with Sandbox() as sb:
            self.assertIn('$17.54*', strip(sb.render(sb.stdin(), env=relay)), '对照失效：只有 BASE_URL 时应按中转站')
            for q in ({'q5': 40}, {'q7': 40}):
                out = strip(sb.render(sb.stdin(**q), env=relay))
                self.assertIn('$17.54', out)
                self.assertNotIn('$17.54*', out, f'有 {list(q)[0]} 额度时被判成了中转站')

    def test_only_predictions_from_the_current_window_are_shown(self):
        with Sandbox() as sb:
            d = sb.stdin('window', q5=4, q7=7, spend={'used_percentage': 9, 'period': 'daily'})
            rl = d['rate_limits']
            q5, q7, sp = (rl[key]['resets_at'] for key in ('five_hour', 'seven_day', 'spend_limit'))
            sb.write_tok('window', q5reset=q5, q7reset=q7, spwindow=f'{sp},daily',
                         q5lv='bad', q5out='11m', q7lv='warn', q7out='22m', splv='bad', spout='33m')
            def render():
                return strip(sb.render(d, cols=400))
            out = render()
            for eta in ('out 11m', 'out 22m', 'out 33m'):
                self.assertIn(eta, out)
            rl['five_hour']['resets_at'] += 18000
            del rl['seven_day']['resets_at']
            rl['spend_limit']['period'] = 'weekly'
            out = render()
            self.assertNotIn('out ', out)
            self.assertIn('5h 4%', out)
            self.assertNotIn('7d 7%', out)
            self.assertIn('本周 9%', out)
            rl['five_hour']['resets_at'] = float(q5)
            self.assertIn('out 11m', render())

    def test_relay_daily_cache_expires_at_local_midnight(self):
        with Sandbox() as sb:
            env = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
            d = sb.stdin('rollover')
            sb.write_tok('rollover', rcost='4.20', rtoday='17.23', rlimit='50', dlv='bad',
                         dout='11m', rdate='20000101')
            out = strip(sb.render(d, env=env))
            self.assertIn('$4.20', out)
            self.assertNotIn('$17.23', out)
            self.assertNotIn('out 11m', out)

    def test_spend_exhausted_in_cache_is_dropped_below_100(self):
        """网关花费限额的跨窗口护栏：stdin 里已用 <100% 时，缓存里的「用尽」只可能是上一个窗口
        的遗留，等级与文案一并丢弃（与 5h / 7d 同规则）。"""
        with Sandbox() as sb:
            sb.write_tok('spx', splv='bad', spout='用尽')
            out = sb.render(sb.stdin('spx', spend={'used_percentage': 30, 'period': 'daily'}))
            self.assertIn('今日 30%', strip(out))
            self.assertNotIn('用尽', strip(out), '上一窗口遗留的「用尽」上了屏')
            self.assertEqual(color_of(out, '30%'), sb.theme()['T_NEU'], '遗留的 bad 等级染红了 30%')


class Lifecycle(CacheBase):
    """缓存生命周期：默认根里 30 天没动的缓存由后台每天清一次，显式根不清理。"""

    def old(self, path, days=40):
        t = time.time() - days * 86400
        os.utime(path, (t, t))

    def refresh(self, env, sid='life'):
        return subprocess.run(['bash', SCRIPT, '--refresh', self.d, '-', sid, 'sub'],
                              capture_output=True, env=env, timeout=60)

    def test_prune_keeps_session_state_while_transcript_exists(self):
        """会话状态是重扫断点：transcript 还在就不能删，哪怕状态文件很旧。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        tp = os.path.join(self.d, 'live\nsession.jsonl\n')
        with open(tp, 'w') as f:
            f.write('{}\n')
        state = os.path.join(p, 'claude-statusline-live.json')
        with open(state, 'w') as f:
            json.dump({'v': 9, 'files': {tp: {'off': 3}}}, f)
        self.old(state, days=400)
        dead = os.path.join(p, 'claude-statusline-dead.json')
        with open(dead, 'w') as f:
            json.dump({'v': 9, 'files': {os.path.join(self.d, 'gone.jsonl'): {'off': 3}}}, f)
        self.old(dead, days=400)
        legacy = os.path.join(p, 'claude-statusline-relative.json')
        with open(legacy, 'w') as f:
            json.dump({'v': 9, 'files': {'old/project.jsonl': {}, '/missing/abs.jsonl': {}}}, f)
        self.old(legacy, days=400)
        self.refresh(self.env)
        self.assertTrue(os.path.exists(legacy), '无法解析旧相对路径时误删了断点')
        self.assertTrue(os.path.exists(state), 'transcript 仍在的会话状态被清理了')
        self.assertFalse(os.path.exists(dead), 'transcript 已不存在的死会话状态没有被清理')

    def test_prune_keeps_recent_dead_session_state(self):
        p = self.private()
        os.makedirs(p, mode=0o700)
        dead = os.path.join(p, 'claude-statusline-recent.json')
        with open(dead, 'w') as f:
            json.dump({'v': 9, 'files': {os.path.join(self.d, 'gone.jsonl'): {'off': 3}}}, f)
        self.refresh(self.env)
        self.assertTrue(os.path.exists(dead), '未超过 30 天的会话状态不应被清理')

    def test_prune_removes_only_stale_files_in_default_root(self):
        p = self.private()
        os.makedirs(p, mode=0o700)
        files = {n: os.path.join(p, n) for n in (
            'claude-sl-tok-old.cache', 'claude-sl-tok-old.cache.ts',
            'claude-sl-skip-old', 'claude-sl-git-k.cache', 'claude-sl-seen-old.cache',
            'claude-sl-quota-1797408000.cache', 'claude-sl-quota-1797408000.lock',
            'claude-statusline-old.json',
            'claude-sl-tok-live.cache', 'claude-sl-tok-live.cache.ts', 'claude-sl-seen-live.cache',
            'claude-sl-quota-1797408001.cache')}
        for n, f in files.items():
            with open(f, 'w') as fh:
                fh.write('x\n')
        # 合法但没有任何 transcript 的会话状态应当被清；损坏 / 读不出的保留（不误删断点）
        with open(files['claude-statusline-old.json'], 'w') as fh:
            json.dump({'v': 9, 'files': {}}, fh)
        corrupt = os.path.join(p, 'claude-statusline-corrupt.json')
        with open(corrupt, 'w') as fh:
            fh.write('not json\n')
        self.old(corrupt)
        for n in ('claude-sl-tok-old.cache', 'claude-sl-tok-old.cache.ts',
                  'claude-sl-skip-old', 'claude-sl-git-k.cache', 'claude-sl-seen-old.cache',
                  'claude-sl-quota-1797408000.cache', 'claude-sl-quota-1797408000.lock',
                  'claude-statusline-old.json'):
            self.old(files[n])
        # 不在清理名单里的东西即使很旧也不能删
        keep = {'claude-sl-theme-term-other.cache': 'THEME=dracula/12/tint/on/v8\n',
                'claude-sl-status.cache': '1\tnone\n',
                'claude-subagent-sl-%d.json' % os.getuid(): '{"t":{}}\n'}
        for n, body in keep.items():
            with open(os.path.join(p, n), 'w') as fh:
                fh.write(body)
            self.old(os.path.join(p, n))
        self.refresh(self.env)
        for n in ('claude-sl-tok-old.cache', 'claude-sl-tok-old.cache.ts',
                  'claude-sl-skip-old', 'claude-sl-git-k.cache', 'claude-sl-seen-old.cache',
                  'claude-sl-quota-1797408000.cache', 'claude-sl-quota-1797408000.lock',
                  'claude-statusline-old.json'):
            self.assertFalse(os.path.exists(files[n]), f'{n} 已超 30 天但没有被清理')
        for n in ('claude-sl-tok-live.cache', 'claude-sl-tok-live.cache.ts', 'claude-sl-seen-live.cache',
                  'claude-sl-quota-1797408001.cache') + tuple(keep):
            self.assertTrue(os.path.exists(os.path.join(p, n)), f'{n} 不该被清理')
        self.assertTrue(os.path.exists(corrupt), '读不出的会话状态被误删（无法确认 transcript 已消失）')

    def test_non_numeric_stat_output_does_not_disable_pruning(self):
        """GNU stat 的 -f 是文件系统信息：-c 失败回落到 -f 拿到多行文本时，mtime 必须按取不到处理，
        不能让算术报错使每日清理永久跳过。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        victim = os.path.join(p, 'claude-sl-tok-old.cache')
        with open(victim, 'w') as f:
            f.write('x\n')
        self.old(victim)
        b = os.path.join(self.d, 'fakebin')
        os.makedirs(b)
        real = shutil.which('stat')
        shim = os.path.join(b, 'stat')
        with open(shim, 'w') as f:
            f.write('#!/bin/sh\ncase "$1 $2" in\n'
                    '  "-c %Y") exit 1 ;;\n'
                    '  "-f %m") printf \'  File: "%s"\\n    ID: 0 Namelen: 255 Type: tmpfs\\n\' "$3"; exit 0 ;;\n'
                    'esac\nexec "' + real + '" "$@"\n')
        os.chmod(shim, 0o755)
        r = self.refresh(dict(self.env, OSTYPE='linux', PATH=b + os.pathsep + self.env['PATH']))
        self.assertEqual(r.stderr, b'', r.stderr)
        self.assertFalse(os.path.exists(victim), 'mtime 拿到多行文本时每日清理没有运行')

    def test_prune_covers_every_temp_file_name(self):
        """被杀进程遗留的临时文件靠 .claude-sl-* 谓词回收：每个生产者的临时名都得落在里面。"""
        src = os.path.dirname(SCRIPT)
        names = [TOKENS.TMP_PREFIX + 'abc123', '.claude-sl-theme-term-other.cache.abc123']
        for sh in glob.glob(os.path.join(src, '*.sh')):
            with open(sh, encoding='utf-8') as f:
                for tpl in re.findall(r'mktemp "[^"]*/([^"/]+)\.XXXXXX"', f.read()):
                    names.append(re.sub(r'\$\{?\w+\}?', 'x', tpl) + '.abc123')
        self.assertGreaterEqual(len(names), 4, '没扫到 mktemp 模板，正则该跟着改了')
        p = self.private()
        os.makedirs(p, mode=0o700)
        for n in names:
            with open(os.path.join(p, n), 'w') as fh:
                fh.write('x\n')
            self.old(os.path.join(p, n))
        self.refresh(self.env)
        left = [n for n in names if os.path.exists(os.path.join(p, n))]
        self.assertEqual(left, [], '这些临时文件名不在每日清理的谓词里')

    def test_prune_threshold_is_exactly_30_days(self):
        """30 天是精确阈值：用落在 30~31 天之间的文件，-mtime 的整天取整会漏掉它。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        # 30.5 天：find -mtime +30 不匹配（它按整天取整，要超过 31 天才算），-mmin 才命中
        between = os.path.join(p, 'claude-sl-tok-30d12h.cache')
        fresh = os.path.join(p, 'claude-sl-tok-29d.cache')
        for f, days in ((between, 30.5), (fresh, 29)):
            with open(f, 'w') as fh:
                fh.write('x\n')
            self.old(f, days=days)
        self.refresh(self.env)
        self.assertFalse(os.path.exists(between), '30.5 天前的缓存没有被清理（阈值不是精确 30 天）')
        self.assertTrue(os.path.exists(fresh), '29 天前的缓存被误删')

    def test_helpers_ignore_pythonpath(self):
        """后台助手一律 python3 -I：PYTHONPATH 里的 sitecustomize.py 不能在刷新里执行。"""
        evil = os.path.join(self.d, 'evil')
        os.makedirs(evil)
        marker = os.path.join(self.d, 'sitecustomize-ran')
        with open(os.path.join(evil, 'sitecustomize.py'), 'w') as f:
            f.write(f'open({marker!r}, "a").write("x")\n')
        tp = os.path.join(self.d, 'live.jsonl')
        with open(tp, 'w') as f:
            f.write('{}\n')
        env = dict(self.env, PYTHONPATH=evil)
        r = subprocess.run(['bash', SCRIPT, '--refresh', self.d, tp, 'pyt', 'sub'],
                           capture_output=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(marker), 'PYTHONPATH 里的 sitecustomize 在后台助手里执行了')

    def test_prune_skips_symlinks_and_subdirectories(self):
        p = self.private()
        os.makedirs(p, mode=0o700)
        victim = os.path.join(self.d, 'victim.txt')
        with open(victim, 'w') as f:
            f.write('keep me')
        self.old(victim)
        link = os.path.join(p, 'claude-sl-tok-link.cache')
        os.symlink(victim, link)
        self.old(link)
        sub = os.path.join(p, 'claude-sl-tok-sub.cache')
        os.makedirs(sub)
        self.old(sub)
        # 名字必须匹配清理模式，否则即使真的递归进去也删不到它，测不出 -maxdepth 1
        inside = os.path.join(sub, 'claude-sl-tok-old.cache')
        with open(inside, 'w') as f:
            f.write('x')
        self.old(inside)
        self.refresh(self.env)
        self.assertTrue(os.path.exists(victim), '清理跟随符号链接删掉了缓存目录之外的文件')
        self.assertTrue(os.path.islink(link))
        self.assertTrue(os.path.isfile(inside), '清理递归进了子目录')

    def test_prune_removes_old_empty_refresh_locks(self):
        """已结束会话被杀时留下的空刷新锁：30 天后由每日清理 rmdir（只删空目录，不递归、不跟随链接）；
        新的空锁、非空锁目录与指向目录的符号链接都不动。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        old_empty = os.path.join(p, 'claude-sl-lock-ended')
        old_owned = os.path.join(p, 'claude-sl-lock-owned')
        new_empty = os.path.join(p, 'claude-sl-lock-recent')
        full = os.path.join(p, 'claude-sl-lock-full')
        for d in (old_empty, old_owned, new_empty, full):
            os.makedirs(d)
        owned_f = os.path.join(old_owned, 'owner')
        with open(owned_f, 'w') as f:
            f.write('999.1\n')
        inside = os.path.join(full, 'x')
        with open(inside, 'w') as f:
            f.write('x')
        target = os.path.join(self.d, 'target-dir')
        os.makedirs(target)
        link = os.path.join(p, 'claude-sl-lock-link')
        os.symlink(target, link)
        for d in (owned_f, old_owned, old_empty, full, link, target):
            self.old(d)
        self.old(new_empty, days=29)
        self.refresh(self.env)
        self.assertFalse(os.path.exists(old_empty), '30 天以上的空残锁没有被清理')
        self.assertFalse(os.path.exists(old_owned), '30 天以上只含 owner 的残锁应在当轮清理中一起删掉')
        self.assertTrue(os.path.isdir(new_empty), '不足 30 天的空锁被误删')
        self.assertTrue(os.path.isfile(inside), '非空锁目录被清理（或被递归）')
        self.assertTrue(os.path.islink(link) and os.path.isdir(target), '清理碰了符号链接或其目标')

    def test_prune_runs_at_most_once_a_day(self):
        p = self.private()
        os.makedirs(p, mode=0o700)
        f = os.path.join(p, 'claude-sl-tok-old.cache')
        with open(f, 'w') as fh:
            fh.write('x\n')
        self.old(f)
        self.refresh(self.env)
        self.assertFalse(os.path.exists(f))
        stamp = os.path.join(p, 'claude-sl-prune.stamp')
        self.assertTrue(os.path.isfile(stamp), '清理后没有留下时间戳')
        # 同一天内新建的过期文件不触发第二次清理
        again = os.path.join(p, 'claude-sl-tok-old2.cache')
        with open(again, 'w') as fh:
            fh.write('x\n')
        self.old(again)
        self.refresh(self.env)
        self.assertTrue(os.path.exists(again), '同一天内又跑了一次清理')

    def test_future_prune_stamp_does_not_block_cleanup(self):
        """节流戳的 mtime 落在未来（时钟回拨）：按 0 = 很旧处理，否则清理在回拨期间一直不跑。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        stamp = os.path.join(p, 'claude-sl-prune.stamp')
        with open(stamp, 'w') as f:
            f.write('x\n')
        future = time.time() + 3600
        os.utime(stamp, (future, future))
        old = os.path.join(p, 'claude-sl-tok-old.cache')
        with open(old, 'w') as f:
            f.write('x\n')
        self.old(old)
        self.refresh(self.env)
        self.assertFalse(os.path.exists(old), '未来 mtime 的清理节流戳让清理停摆了')

    def test_prune_stamps_before_running(self):
        """清理节流戳必须在 find 之前写下，否则并发刷新在清理进行期间会重复跑整轮。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        stamp = os.path.join(p, 'claude-sl-prune.stamp')
        b = os.path.join(self.d, 'fakebin')
        os.makedirs(b, exist_ok=True)
        saw = os.path.join(self.d, 'saw-stamp')
        with open(os.path.join(b, 'find'), 'w') as f:
            f.write(f'#!/bin/sh\n[ -f "{stamp}" ] && echo yes > "{saw}"\nexec {shutil.which("find")} "$@"\n')
        os.chmod(os.path.join(b, 'find'), 0o755)
        self.refresh(dict(self.env, PATH=b + os.pathsep + self.env['PATH']))
        self.assertTrue(os.path.isfile(saw), 'find 启动时节流戳还没落盘')

    def test_explicit_cache_dir_is_never_pruned(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        f = os.path.join(slt, 'claude-sl-tok-old.cache')
        with open(f, 'w') as fh:
            fh.write('x\n')
        self.old(f)
        self.refresh(dict(self.env, CLAUDE_SL_TMP=slt))
        self.assertTrue(os.path.exists(f), '显式 CLAUDE_SL_TMP 的目录被清理了')
        self.assertFalse(os.path.exists(os.path.join(slt, 'claude-sl-prune.stamp')))

    def test_occupied_refresh_lock_is_cleared(self):
        """主栏刷新锁被普通文件占住时清掉重试；否则该会话后台永久退出。"""
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        lock = os.path.join(slt, 'claude-sl-lock-life')
        with open(lock, 'w') as f:
            f.write('x')
        r = self.refresh(dict(self.env, CLAUDE_SL_TMP=slt), sid='life')
        self.assertEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(lock), '被普通文件占住的刷新锁没有被清除')

    def test_deleted_cache_dir_is_recreated(self):
        p = self.private()
        os.makedirs(p, mode=0o700)
        self.refresh(self.env)
        shutil.rmtree(p)
        self.refresh(self.env)
        self.assertTrue(os.path.isdir(p), '缓存目录被删后没有自动重建')
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o700)

    def test_read_only_cache_dir_degrades_quietly(self):
        """无写权限的缓存根：渲染照常出（读得到的缓存仍生效），刷新静默退出，不报错。"""
        p = self.private()
        os.makedirs(p, mode=0o700)
        with open(os.path.join(p, 'claude-sl-tok-ro.cache'), 'w') as f:
            f.write(tok_line(**{'in': '555M'}, msgs='77'))
        with open(os.path.join(p, 'claude-sl-tok-ro.cache.ts'), 'w') as f:
            f.write(f'{int(time.time())}\n')
        os.chmod(p, 0o500)
        try:
            out = self.render('ro')
            self.assertIn('↑555M', out, '只读根里已缓存的项应当照常生效')
            r = self.refresh(self.env)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(r.stderr, b'', '只读缓存根不应向状态栏输出错误')
        finally:
            os.chmod(p, 0o700)


class Hardening(CacheBase):
    def test_symlinked_cache_root_is_not_used(self):
        """缓存根是符号链接时整个不用：里面现成的新鲜缓存不读，也不往里写，--facts 的 slt_ok 是 0。"""
        target = os.path.join(self.d, 'target')
        os.makedirs(target, mode=0o700)
        with open(os.path.join(target, 'claude-sl-tok-cachetest.cache'), 'w') as f:
            f.write(tok_line(**{'in': '777M'}, msgs='999'))
        self.old_ts(target, 'cachetest')
        files = set(os.listdir(target))
        self.assertIn('↑777M', self.render(env={'CLAUDE_SL_TMP': target}), '对照失效：真实目录里应当显示')
        for name in set(os.listdir(target)) - files:          # 对照那一帧写下的状态文件
            os.unlink(os.path.join(target, name))
        os.symlink(target, self.private())
        self.assertNotIn('↑', self.render())
        self.assertEqual(set(os.listdir(target)), files, '把缓存写进了符号链接指向的目录')
        self.assertEqual(run_facts(SCRIPT, self.env)[0]['slt_ok'], '0')

    def test_cache_root_owned_by_another_user_is_not_used(self):
        """缓存根是别人的目录时不用：--facts 的 slt_ok 是 0。"""
        other = '/usr/share'
        if not os.path.isdir(other) or os.path.islink(other) or os.stat(other).st_uid == os.getuid():
            self.skipTest(f'{other} 不是别人拥有的真实目录（以 root 运行时如此）')
        facts, _ = run_facts(SCRIPT, dict(self.env, CLAUDE_SL_TMP=other))
        self.assertEqual((facts['slt'], facts['slt_ok']), (other, '0'))

    def test_symlinked_token_cache_is_ignored(self):
        slt = os.path.join(self.d, 'slt')
        os.makedirs(slt, mode=0o700)
        real = os.path.join(self.d, 'tok')
        with open(real, 'w') as f:
            f.write(tok_line(**{'in': '777M'}, msgs='999'))
        self.old_ts(slt, 'sym')
        os.symlink(real, os.path.join(slt, 'claude-sl-tok-sym.cache'))
        out = self.render('sym', {'CLAUDE_SL_TMP': slt})
        self.assertNotIn('↑777M', out, '符号链接被当作 token 缓存读取了')

    def test_symlinked_timestamp_is_not_trusted(self):
        """.ts 是符号链接时不信任（指向的时间戳再新也不算）：读数隐藏，只留 stdin 的值；
        换成同内容的普通文件才显示——对照证明隐藏确实来自符号链接。"""
        with Sandbox() as sb:
            sb.write_tok('lnk', turn='9.9000', msgs='517')
            fresh = os.path.join(sb.dir, 'fresh-ts')
            with open(fresh, 'w') as f:
                f.write(f'{int(time.time())}\n')
            ts = os.path.join(sb.tmp, 'claude-sl-tok-lnk.cache.ts')
            os.symlink(fresh, ts)
            out = strip(sb.render(sb.stdin('lnk', q5=20)))
            self.assertIn('5h 20%', out)
            for item in ('+$9.90', 'm517'):
                self.assertNotIn(item, out, f'符号链接的 .ts 被信任了：{item!r} 仍在展示')
            os.unlink(ts)
            shutil.copy(fresh, ts)
            out = strip(sb.render(sb.stdin('lnk', q5=20)))
            for item in ('+$9.90', 'm517'):
                self.assertIn(item, out, '对照失效：普通文件的新鲜 .ts 应当显示')

    def test_dangling_ts_symlink_is_treated_as_stale(self):
        """悬空的 .ts 符号链接也算「有 .ts」：目标不存在时仍不能信任缓存（派生值隐藏）；
        按「没有时间戳 = 新鲜」处理会让它一直冒充当前值。"""
        with Sandbox() as sb:
            sb.write_tok('dang', turn='9.9000', msgs='517')
            os.symlink(os.path.join(sb.dir, 'nowhere'),
                       os.path.join(sb.tmp, 'claude-sl-tok-dang.cache.ts'))
            o = strip(sb.render(sb.stdin('dang', q5=20)))
            for item in ('+$9.90', 'm517'):
                self.assertNotIn(item, o, f'悬空 .ts 被当成「没有时间戳」：{item!r} 仍在展示')
            self.assertIn('5h 20%', o)

    def old_ts(self, slt, sid, age=0):
        with open(os.path.join(slt, f'claude-sl-tok-{sid}.cache.ts'), 'w') as f:
            f.write(f'{int(time.time()) - age}\n')

    def test_tmpdir_trailing_slash_and_unicode(self):
        t = os.path.join(self.d, 'T M P 空')
        os.makedirs(t, mode=0o700)
        env = dict(self.env, TMPDIR=t + os.sep)
        subprocess.run(['bash', SCRIPT, '--refresh', self.d, '-', 'x', 'sub'],
                       capture_output=True, env=env, timeout=60)
        want = os.path.join(t, f'claude-sl-{os.getuid()}')
        self.assertTrue(os.path.isdir(want), f'含空格 / 中文的 TMPDIR 未归一（{want}）')

    def test_unset_tmpdir_falls_back_to_tmp(self):
        """TMPDIR 未设置时缓存根是 /tmp/claude-sl-<uid>。--facts 只读，不建目录、不写 /tmp。"""
        env = {k: v for k, v in self.env.items() if k != 'TMPDIR'}
        f_, r = run_facts(SCRIPT, env)
        self.assertEqual(r.stderr, '')
        self.assertEqual(f_['slt'], f'/tmp/claude-sl-{os.getuid()}')
        self.assertEqual(f_['slt_explicit'], '0')

    def test_relative_tmpdir_is_pinned_to_the_starting_directory(self):
        """相对的 TMPDIR 与相对的 CLAUDE_SL_TMP 一样要在入口钉成绝对路径（后台刷新会 cd）。
        只跑 --facts：不建目录，也碰不到真实的缓存根。"""
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        env = {k: v for k, v in self.env.items() if k not in ('TMPDIR', 'CLAUDE_SL_TMP', 'PWD')}
        r = subprocess.run(['bash', SCRIPT, '--facts'], capture_output=True, text=True, cwd=base,
                           stdin=subprocess.DEVNULL, env=dict(env, TMPDIR='rel/'), timeout=20)
        f_ = dict(l.split('=', 1) for l in r.stdout.splitlines() if '=' in l)
        self.assertEqual(r.stderr, '')
        self.assertEqual(f_['slt'], f'{base}/rel/claude-sl-{os.getuid()}')
        self.assertEqual(os.listdir(base), [], '--facts 不该建目录')


class RefreshState(unittest.TestCase):
    """后台刷新的时间状态机：git 缓存的 TTL 与 HEAD 失效、残锁接管、色板失败退避、token 助手节流。

    时间戳都在缓存文件内容里（git 缓存第 4 段、.fail、skip 文件），锁目录年龄用 mtime——
    所以直接改文件就能构造「过去」，不需要 sleep，也不需要给脚本加时钟注入。
    """

    def setUp(self):
        self.sb = Sandbox(conf_extra='status_page = off').__enter__()
        self.addCleanup(self.sb.__exit__, None, None, None)
        self.now = int(time.time())

    def git_cache_path(self):
        names = [f for f in os.listdir(self.sb.tmp) if f.startswith('claude-sl-git-')]
        self.assertEqual(len(names), 1, names)
        return os.path.join(self.sb.tmp, names[0])

    def git_cache(self):
        with open(self.git_cache_path()) as f:
            return f.read().rstrip('\n').split('\t')

    def plant_git_cache(self, branch, age):
        """把 git 缓存改写成 <branch>、写入时刻 = age 秒前；.git 的 HEAD / index 推到更早。"""
        with open(self.git_cache_path(), 'w') as f:
            f.write(f'{self.sb.repo}\t{branch}\t-\t{self.now - age}\n')
        for name in ('HEAD', 'index'):
            p = os.path.join(self.sb.repo, '.git', name)
            if os.path.exists(p):
                os.utime(p, (self.now - 3600, self.now - 3600))

    def fake_python(self, body):
        """PATH 最前面放一个假 python3（留调用标记），返回 (环境变量, 标记文件)。"""
        b = os.path.join(self.sb.dir, 'fakebin')
        os.makedirs(b, exist_ok=True)
        marker = os.path.join(self.sb.dir, 'python-calls')
        with open(os.path.join(b, 'python3'), 'w') as f:
            f.write(f'#!/bin/sh\necho x >> "{marker}"\n{body}\n')
        os.chmod(os.path.join(b, 'python3'), 0o755)
        return dict(self.sb.env, PATH=b + os.pathsep + self.sb.env['PATH']), marker

    def calls(self, marker):
        if not os.path.exists(marker):
            return 0
        with open(marker) as f:
            return len(f.read().split())

    # ── 交给 token 助手的参数表与跳过签名 ────────────────────────────────
    def stub_helper(self):
        """假 python3 只应答 token 助手：记下最近一次收到的参数、输出一份完整（以 tp= 行结尾）的结果。
        → (环境变量, 调用次数的函数, 最近一次参数表的函数)。"""
        log = os.path.join(self.sb.dir, 'helper-args')
        env, _ = self.fake_python(
            f'case "$*" in *statusline-tokens.py*) printf \'%s\\0\' "$@" > "{log}"; echo x >> "{log}.n"; '
            'printf \'tp=/x\\n\' ;; esac')

        def args():                                  # 去掉 -I 与脚本路径
            with open(log, 'rb') as f:
                return f.read().decode().split('\0')[2:-1]
        return env, lambda: self.calls(log + '.n'), args

    def test_every_helper_argument_is_part_of_the_skip_signature(self):
        """跳过签名就是交给助手的参数表：包里任何一项（含助手不认识的键，只有 start 除外）、阈值、价格、定时价、日预算、
        时区、计价来源，改了就重跑、改回来也重跑；都没变才跳过。"""
        env, calls, _ = self.stub_helper()
        tp = os.path.join(self.sb.dir, 't.jsonl')
        with open(tp, 'w') as f:
            f.write('{}\n')
        conf = os.path.join(self.sb.cfg, 'claude-statusline.conf')
        with open(conf) as f:
            base_conf = f.read()
        r5, r7 = self.now + 7200, self.now + 3 * 86400
        pack = {'start': '1798541289', 'cost': '1.5', 'q5': f'24,{r5}', 'q7': f'40,{r7}', 'sp': f'30,{r7},daily',
                'pid': 'p1', 'zz': '1'}

        def run(pack, extra=''):
            with open(conf, 'w') as f:
                f.write(base_conf + extra + '\n')
            skip = os.path.join(self.sb.tmp, 'claude-sl-skip-sig')
            if os.path.exists(skip):                  # 时间戳续到现在：重跑只能是因为签名变了
                with open(skip) as f:
                    rows = [row.split('\t') for row in f.read().splitlines()]
                with open(skip, 'w') as f:
                    f.writelines(f'{sig}\t{int(time.time())}\t{asked}\n' for sig, _, asked in rows)
            before = calls()
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'sig', 'relay',
                            *(f'{k}={v}' for k, v in pack.items())],
                           env=env, capture_output=True, check=True, timeout=60)
            return calls() - before

        self.assertEqual(run(pack), 1)
        self.assertEqual(run(pack), 0, '什么都没变却又跑了一次 token 助手')
        self.assertEqual(run(dict(pack, start='1798541290')), 0, '进程启动时刻是倒推的，各帧差一秒：不进签名')
        self.assertEqual(run(dict(pack, pid='p9')), 1, '换了提问却沿用旧结果')
        changes = [(k, dict(pack, **{k: v}), '') for k, v in
                   (('cost', '1.6'), ('q5', 'expired'), ('q7', f'41,{r7}'), ('sp', f'31,{r7},daily'), ('zz', '2'))]
        changes += [(line, pack, line) for line in (
            'warn_at = 60', 'bad_at = 70', 'model_price = custom-x,1,2,3,4,5',
            'model_price_at = 2026-12-14T00:00:00Z,custom-x,1,2,3,4,5', 'daily_budget_usd = 20',
            'budget_timezone = Asia/Taipei', 'cost_source = ccswitch')]
        for name, changed, extra in changes:
            with self.subTest(name):
                self.assertEqual(run(changed, extra), 1, '改了却沿用旧结果')
                self.assertEqual(run(changed, extra), 0)
                self.assertEqual(run(pack), 1, '改回来却沿用旧结果')

    def test_two_terminals_taking_turns_do_not_restart_the_helper(self):
        """同一会话开在两个终端里，两边的输入不同、轮流出帧：各和自己那一问上次的比，都没变就都跳过。日志或自己的输入
        变了照样重算，间隔满了也各算各的。"""
        env, calls, _ = self.stub_helper()
        tp = os.path.join(self.sb.dir, 't.jsonl')
        skip = os.path.join(self.sb.tmp, 'claude-sl-skip-duo')

        def frame(asked, cost):
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'duo', 'sub', f'cost={cost}', f'pid={asked}'],
                           env=env, capture_output=True, check=True, timeout=60)
            return calls()

        def log(text):
            with open(tp, 'a') as f:
                f.write(text)

        log('{}\n')
        self.assertEqual([frame(*x) for x in (('a', 1), ('b', 2), ('a', 1), ('b', 2), ('a', 1))], [1, 2, 2, 2, 2])
        self.assertEqual([frame(*x) for x in (('a', 1.5), ('b', 2), ('a', 1.5))], [3, 3, 3], '只有自己的输入变了')
        log('{}\n')
        self.assertEqual([frame(*x) for x in (('a', 1.5), ('b', 2), ('a', 1.5), ('b', 2))], [4, 5, 5, 5], '日志变了')

        def asked(expire=''):                               # 跳过文件里有哪几问；expire 里的改成一分钟前算的
            with open(skip) as f:
                rows = [row.split('\t') for row in f.read().splitlines()]
            with open(skip, 'w') as f:
                f.writelines(f'{sig}\t{int(at) - 60 * (who in expire)}\t{who}\n' for sig, at, who in rows)
            return [who for _, _, who in rows]

        self.assertEqual(asked(expire='a'), ['a', 'b'])
        self.assertEqual([frame(*x) for x in (('b', 2), ('a', 1.5), ('b', 2), ('a', 1.5))], [5, 6, 6, 6], '只有 a 满了间隔')
        self.assertEqual(asked(expire='ab'), ['b', 'a'])
        frame('c', 0)
        self.assertEqual(asked(), ['c'], '满了间隔的反正要重算，不留')

    def test_refresh_forwards_the_pack_untouched(self):
        """--refresh 在 mode 之后的参数原样交给助手：逐项、按序，不认识的键也照转。"""
        env, _, args = self.stub_helper()
        tp = os.path.join(self.sb.dir, 't.jsonl')
        with open(tp, 'w') as f:
            f.write('{}\n')
        pack = ['pid=p1', 'future_key=a b *', 'q5=expired', 'cost=0', '17.54']
        subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'fwd', 'sub', *pack],
                       env=env, capture_output=True, check=True, timeout=60)
        got = args()
        self.assertEqual(got[:2], [tp, 'fwd'])
        self.assertEqual([a.split('=')[0] for a in got[2:5]], ['th', 'fmt', 'data'])
        self.assertEqual(got[5:], pack)

    def test_tabs_and_newlines_in_the_arguments_do_not_defeat_the_skip(self):
        """跳过文件每条一行、tab 分隔：会话 ID 或 transcript 路径里的制表符 / 换行写进签名前换成空格，
        否则读回来永远对不上、每轮都重跑。"""
        env, calls, _ = self.stub_helper()
        for i, ch in enumerate('\t\n'):
            for where in ('sid', 'path'):
                with self.subTest(ch=ch, where=where):
                    sid = f'ws{i}{ch}x' if where == 'sid' else f'wp{i}'
                    tp = os.path.join(self.sb.dir, f't{i}{ch}{where}' if where == 'path' else 't.jsonl')
                    with open(tp, 'w') as f:
                        f.write('{}\n')
                    old = set(os.listdir(self.sb.tmp))
                    before = calls()
                    for _ in range(2):
                        subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, sid, 'sub'],
                                       env=env, capture_output=True, check=True, timeout=60)
                    self.assertEqual(calls() - before, 1, '输入没变却又跑了一次 token 助手')
                    new = [n for n in set(os.listdir(self.sb.tmp)) - old if n.startswith('claude-sl-skip-')]
                    self.assertEqual(len(new), 1, new)
                    with open(os.path.join(self.sb.tmp, new[0]), newline='') as f:
                        line = f.read()
                    self.assertEqual((line.count('\n'), line.count('\t')), (1, 2), repr(line))

    def test_helpers_do_not_use_the_python_a_project_pins(self):
        """python3 可能是 pyenv / asdf / mise 的垫片，按工作目录里钉的版本选解释器。项目钉的版本没装时，
        色板、token、历史与时区核实照常要跑。相对的 transcript 路径仍按工作目录找。"""
        import sys
        proj = os.path.join(self.sb.dir, 'pinned')
        os.makedirs(proj)
        with open(os.path.join(proj, 'log.jsonl'), 'w') as f:
            f.write('{}\n')
        env, _ = self.fake_python(f'case "$(pwd -P)/" in "{proj}/"*) echo "version 3.8.1 is not installed" >&2; exit 1 ;; '
                                  f'esac\nexec "{sys.executable}" "$@"')
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'a') as f:
            f.write('budget_timezone = No/Where\n')

        def run(*args):
            return subprocess.run(['bash', SCRIPT, *args], cwd=proj, env=env, capture_output=True, text=True, timeout=60)

        def palettes():
            return [f for f in os.listdir(self.sb.tmp) if f.startswith('claude-sl-theme-') and f.endswith('.cache')]
        for name in palettes():
            os.remove(os.path.join(self.sb.tmp, name))
        run('--refresh', proj, 'log.jsonl', 'pin', 'sub')
        self.assertTrue(palettes(), '色板没有生成')
        with open(os.path.join(self.sb.tmp, 'claude-sl-tok-pin.cache')) as f:
            self.assertEqual(f.read().splitlines()[-1], f'tp={proj}/log.jsonl')
        r = run('--history', 'prices')
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, '{}', ''))
        self.assertRegex(run('--facts').stdout, r'(?m)^conf_bad=.*budget_timezone')
        today = os.path.join(self.sb.tmp, 'usage', 'today.json')
        with open(today, 'w') as f:
            f.write('{}')
        run('--refresh', proj, '-', 'pin', 'sub')
        self.assertFalse(os.path.exists(today), '过期的日汇总没有清理')

    # ── git 缓存 ─────────────────────────────────────────────────────────
    def test_fresh_git_cache_is_reused(self):
        """GIT_TTL 内且 HEAD / index 没动：不重算（git status 是后台刷新里最贵的一项）。"""
        self.plant_git_cache('cached', age=0)
        self.sb.refresh(self.sb.repo)
        self.assertEqual(self.git_cache()[1], 'cached')

    def test_git_cache_expires_after_ttl(self):
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo)
        self.assertEqual(self.git_cache()[1], 'main', '超过 GIT_TTL 的 git 缓存没有重算')

    def test_head_change_invalidates_git_cache_within_ttl(self):
        """切分支后不等 TTL：HEAD 不比缓存旧就立即重算。"""
        self.plant_git_cache('main', age=0)
        subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/feature'], cwd=self.sb.repo, check=True,
                       timeout=60, env=self.sb.env)
        self.sb.refresh(self.sb.repo)
        self.assertEqual(self.git_cache()[1], 'feature', '切分支后 TTL 内没有重算')

    def test_repo_fsmonitor_hook_is_not_run(self):
        """core.fsmonitor 是仓库 .git/config 里可写的命令：拷来的仓库能借它在每轮刷新里执行任意
        命令。状态栏的 git 调用一律关掉它。"""
        marker = os.path.join(self.sb.dir, 'fsmonitor-ran')
        subprocess.run(['git', 'config', 'core.fsmonitor', f'touch {marker}; false'], cwd=self.sb.repo,
                       check=True, timeout=60, env=self.sb.env)
        with open(os.path.join(self.sb.repo, 'f.txt'), 'w') as f:
            f.write('x')
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo)
        self.assertEqual(self.git_cache()[1], 'main')
        self.assertFalse(os.path.exists(marker), '后台刷新执行了仓库配置的 fsmonitor 钩子')

    def test_put_refuses_a_directory_target(self):
        """缓存路径被同名目录占住：put 必须拒绝写入，不能把临时文件 mv 进目录里。"""
        gc = self.git_cache_path()
        os.remove(gc)
        os.mkdir(gc)
        self.sb.refresh(self.sb.repo, sid='putdir')
        self.assertTrue(os.path.isdir(gc), 'git 缓存路径上的目录被替换了')
        self.assertEqual(os.listdir(gc), [], 'put 把临时文件 mv 进了目标目录')

    def test_render_reads_git_cache(self):
        """同步路径读的是缓存，不现算：缓存里写什么分支就显示什么。"""
        self.plant_git_cache('from-cache', age=0)
        self.assertIn('from-cache', strip(self.sb.render(self.sb.stdin())))

    def test_refresh_via_symlink_warms_the_rendered_directory(self):
        os.unlink(self.git_cache_path())
        alias = os.path.join(self.sb.dir, 'linked-repo')
        os.symlink(self.sb.repo, alias)
        with open(os.path.join(self.sb.repo, 'untracked'), 'w'):
            pass
        self.sb.refresh(alias)
        self.assertIn('[?]', strip(self.sb.render(self.sb.stdin(cwd=alias))))

    # ── 刷新锁 ───────────────────────────────────────────────────────────
    def test_stale_refresh_lock_is_taken_over(self):
        """被杀的刷新留下空锁目录：超过 LOCK_STALE 后接管，否则该会话后台永久停摆。"""
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-lk')
        os.mkdir(lock)
        os.utime(lock, (self.now - 3600, self.now - 3600))
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='lk')
        self.assertEqual(self.git_cache()[1], 'main', '残锁没有被接管，刷新没跑')
        self.assertFalse(os.path.exists(lock), '接管后的锁没有释放')

    def test_live_refresh_lock_is_respected(self):
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-lk')
        os.mkdir(lock)
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='lk')
        self.assertEqual(self.git_cache()[1], 'stale', '锁还新鲜时不该并行再跑一轮刷新')
        self.assertTrue(os.path.isdir(lock), '别人的锁被删了')

    def test_lock_created_after_first_attempt_crosses_a_second(self):
        """争锁才跨秒时，另一进程的新锁仍是活锁，不得回收或发布刷新。"""
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-race')
        b = os.path.join(self.sb.dir, 'fake-mkdir')
        os.mkdir(b)
        mkdir = os.path.join(b, 'mkdir')
        attempted = os.path.join(b, 'attempted')
        # 在 mkdir 边界模拟调度停顿：等真实时钟跨一秒，再代表另一进程获取锁。
        with open(mkdir, 'w') as f:
            f.write("""#!/bin/sh
if [ "$1" = "$TEST_LOCK" ] && [ ! -f "$TEST_ATTEMPTED" ]; then
  exec "$TEST_PYTHON" -I -c '
import os, pathlib, sys, time
lock = pathlib.Path(sys.argv[1])
now = time.time()
time.sleep(int(now) + 1.02 - now)
lock.mkdir()
(lock / "owner").write_text(os.environ["TEST_OWNER"])
pathlib.Path(os.environ["TEST_ATTEMPTED"]).touch()
sys.exit(1)
' "$1"
fi
exec "$TEST_MKDIR" "$@"
""")
        os.chmod(mkdir, 0o755)
        owner = f'{os.getpid()}.1'
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='race', env={
            'PATH': b + os.pathsep + self.sb.env['PATH'], 'TEST_LOCK': lock,
            'TEST_ATTEMPTED': attempted, 'TEST_OWNER': owner,
            'TEST_PYTHON': sys.executable, 'TEST_MKDIR': shutil.which('mkdir')})
        self.assertTrue(os.path.isfile(attempted), '跨秒争用夹具没有运行')
        self.assertTrue(os.path.isdir(lock), '争用方误删了刚获取的活锁')
        with open(os.path.join(lock, 'owner')) as f:
            self.assertEqual(f.read(), owner)
        self.assertEqual(self.git_cache()[1], 'stale')

    def test_future_lock_mtime_is_taken_over(self):
        """时钟回拨把锁目录的 mtime 推到未来：按 0 = 很旧处理。否则该会话的后台刷新
        在回拨期间一直停摆（锁永远「还很新」）。"""
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-lk')
        os.mkdir(lock)
        os.utime(lock, (self.now + 3600, self.now + 3600))
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='lk')
        self.assertEqual(self.git_cache()[1], 'main', '未来 mtime 的锁没有被当作残锁')
        self.assertFalse(os.path.exists(lock), '接管后的锁没有释放')

    def test_near_future_lock_mtime_keeps_the_live_lock(self):
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-lk')
        os.mkdir(lock)
        now = time.time() + 2
        os.utime(lock, (now, now))
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='lk')
        self.assertEqual(self.git_cache()[1], 'stale')
        self.assertTrue(os.path.isdir(lock))

    def test_stale_lock_with_owner_is_reclaimed(self):
        """崩溃的刷新会在锁目录里留下 owner 文件：回收残锁必须连它一起清，否则 rmdir
        与 mkdir 都失败，该会话后台永久退出。"""
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-lk')
        os.mkdir(lock)
        with open(os.path.join(lock, 'owner'), 'w') as f:
            f.write('999.1\n')
        os.utime(lock, (self.now - 3600, self.now - 3600))
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='lk')
        self.assertEqual(self.git_cache()[1], 'main', '带 owner 的残锁没有被回收')
        self.assertFalse(os.path.exists(lock))

    def test_live_lock_with_owner_is_left_alone(self):
        """锁还新鲜时（哪怕带着别人的 owner）一律不动：刷新退出时只删自己那把。"""
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-lk')
        os.mkdir(lock)
        with open(os.path.join(lock, 'owner'), 'w') as f:
            f.write('1.1\n')
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='lk')
        self.assertEqual(self.git_cache()[1], 'stale', '锁还新鲜时不该再跑一轮刷新')
        self.assertTrue(os.path.isfile(os.path.join(lock, 'owner')), '别人的锁被删了')

    def test_release_lock_keeps_other_owners_lock(self):
        """持锁期间若 owner 已被别的接管进程改写，本进程退出时绝不能删掉新锁。"""
        lock = os.path.join(self.sb.tmp, 'claude-sl-lock-own')
        b = os.path.join(self.sb.dir, 'fakegit')
        os.makedirs(b, exist_ok=True)
        with open(os.path.join(b, 'git'), 'w') as f:
            f.write(f'#!/bin/sh\nprintf "999999.9\\n" > "{lock}/owner"\nexec {shutil.which("git")} "$@"\n')
        os.chmod(os.path.join(b, 'git'), 0o755)
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, sid='own', env=dict(self.sb.env, PATH=b + os.pathsep + self.sb.env['PATH']))
        self.assertTrue(os.path.isdir(lock), '退出时删掉了属主已变更的新锁')
        with open(os.path.join(lock, 'owner')) as f:
            self.assertEqual(f.read().strip(), '999999.9')

    def test_refresh_missing_dir_does_not_poison_git_cache(self):
        """目标目录已不存在时跳过 git 缓存，不能把原工作目录的分支写进它的缓存键。"""
        missing = os.path.join(self.sb.dir, 'deleted-repo')
        before = set(os.listdir(self.sb.tmp))
        self.sb.refresh(missing, sid='gone')
        added = [f for f in set(os.listdir(self.sb.tmp)) - before if f.startswith('claude-sl-git-')]
        self.assertEqual(added, [], f'不存在的目录写出了 git 缓存：{added}')

    def test_relative_slt_is_pinned_before_refresh_cd(self):
        """相对 CLAUDE_SL_TMP 要在入口钉成绝对路径：刷新里 cd 到目标目录后相对路径失准，
        git 缓存写不进去、刷新锁目录留成残锁。"""
        with Sandbox(conf_extra='status_page = off') as sb:
            base, other = os.path.join(sb.dir, 'base'), os.path.join(sb.dir, 'other')
            slt = os.path.join(base, 'slt')
            os.makedirs(slt, mode=0o700)
            os.makedirs(other)
            subprocess.run(['git', 'init', '-q', '.'], cwd=other, check=True, timeout=60, env=sb.env)
            # 带上 transcript，让 token 助手也跑：它自己读环境里的 CLAUDE_SL_TMP，只在 bash 里改
            # 局部变量而不回写环境的话，助手在 cd 之后会把状态文件写到 other/slt
            tp = os.path.join(sb.dir, 'rel.jsonl')
            with open(tp, 'w') as f:
                f.write(json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                                    'message': {'id': 'm1', 'model': 'claude-opus-5-5',
                                                'stop_reason': 'end_turn',
                                                'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                          'cache_creation_input_tokens': 0,
                                                          'cache_read_input_tokens': 0}}}) + '\n')
            env = dict(sb.env, CLAUDE_SL_TMP='slt')
            r = subprocess.run(['bash', SCRIPT, '--refresh', other, tp, 'rel', 'sub', 'cost=1.5'],
                               cwd=base, env=env, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0)
            files = os.listdir(slt)
            self.assertIn('claude-sl-tok-rel.cache', files)
            self.assertIn('claude-statusline-rel.json', files, 'token 助手的状态文件没落在 base/slt')
            self.assertTrue(any(f.startswith('claude-sl-git-') for f in files),
                            f'git 缓存没写进 base/slt：{files}')
            self.assertFalse(any(f.startswith('claude-sl-lock-') for f in files),
                             '刷新锁留成了残锁')
            self.assertFalse(os.path.exists(os.path.join(other, 'slt')),
                             '相对路径被带到了 cd 之后的目录')

    def test_relative_cache_and_config_reach_the_spawned_refresh(self):
        """同步路径切到工作目录后派生刷新进程，后台仍应使用启动时的缓存根、主题和状态页设置。"""
        with Sandbox(conf_extra='status_page = off') as sb:
            base, other = os.path.join(sb.dir, 'base'), os.path.join(sb.dir, 'other')
            slt = os.path.join(base, 'slt')
            os.makedirs(slt, mode=0o700)
            os.mkdir(os.path.join(base, 'cfg'))
            with open(os.path.join(base, 'cfg', 'claude-statusline.conf'), 'w') as f:
                f.write('theme = nord\nstatus_page = off\n')
            marker = os.path.join(base, 'unexpected-network')
            with open(os.path.join(base, 'curl'), 'w') as f:
                f.write('#!/bin/sh\n: > "$NETWORK_MARKER"\n')
            os.chmod(os.path.join(base, 'curl'), 0o755)
            os.makedirs(other)
            subprocess.run(['git', 'init', '-q', '.'], cwd=other, check=True, timeout=60, env=sb.env)
            env = {k: v for k, v in sb.env.items() if k != 'CLAUDE_SL_NO_REFRESH'}
            tp = os.path.join(base, '逐字%2F\\c\t档案\nmsgs=999\n')
            with open(tp, 'w') as f:
                f.write('{}\n')
            stdin = sb.stdin(cwd=other, transcript_path=tp)
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(stdin), cwd=base,
                               env=dict(env, CLAUDE_SL_TMP='slt', XDG_CONFIG_HOME='cfg', COLUMNS='200',
                                        NETWORK_MARKER=marker, PATH=base + os.pathsep + env['PATH']),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            deadline = time.time() + 20
            while time.time() < deadline:
                files = os.listdir(slt)
                if any(f.startswith('claude-sl-git-') for f in files) \
                        and not any(f.startswith('claude-sl-lock-') for f in files):
                    break
                time.sleep(0.1)
            else:
                self.fail(f'后台刷新没把 git 缓存写进 base/slt（或锁没放）：{os.listdir(slt)}')
            with open(os.path.join(slt, 'claude-statusline-t1.json')) as f:
                self.assertIn(tp, json.load(f)['files'])
            self.assertFalse(os.path.exists(marker), '后台丢失 status_page=off 后尝试联网')
            palette = next(f for f in files if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
            with open(os.path.join(slt, palette)) as f:
                self.assertTrue(f.readline().startswith('THEME=nord/'))
            with open(os.path.join(slt, 'claude-sl-tok-t1.cache')) as f:
                cache = f.read().splitlines()
            self.assertIn('tp=', cache)
            self.assertNotIn('msgs=999', cache)
            self.assertFalse(os.path.exists(os.path.join(other, 'slt')))

    def test_relative_tmpdir_reaches_the_spawned_refresh_as_absolute(self):
        """相对的 TMPDIR 与相对的 CLAUDE_SL_TMP 同理：同步路径 cd 到工作目录后才派生刷新，
        入口不回写解析出的绝对路径的话，刷新会对着工作目录解析 TMPDIR，缓存写不进正确的根。"""
        with Sandbox(conf_extra='status_page = off') as sb:
            base, other = os.path.join(sb.dir, 'base'), os.path.join(sb.dir, 'other')
            os.makedirs(base)
            os.makedirs(os.path.join(base, 'rel'), mode=0o700)   # 相对 TMPDIR 指向已存在的目录
            os.makedirs(other)
            subprocess.run(['git', 'init', '-q', '.'], cwd=other, check=True, timeout=60, env=sb.env)
            env = {k: v for k, v in sb.env.items() if k not in ('CLAUDE_SL_TMP', 'CLAUDE_SL_NO_REFRESH')}
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin(cwd=other)), cwd=base,
                               env=dict(env, TMPDIR='rel', COLUMNS='200'),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            root = os.path.join(base, 'rel', f'claude-sl-{os.getuid()}')
            deadline = time.time() + 20
            while time.time() < deadline:
                files = os.listdir(root) if os.path.isdir(root) else []
                if any(f.startswith('claude-sl-git-') for f in files) \
                        and not any(f.startswith('claude-sl-lock-') for f in files):
                    break
                time.sleep(0.1)
            else:
                self.fail(f'后台刷新没把 git 缓存写进 base/rel（或锁没放）：{files}')
            self.assertFalse(os.path.exists(os.path.join(other, 'rel')),
                             '相对 TMPDIR 被带到了 cd 之后的目录')

    def test_index_change_invalidates_git_cache_within_ttl(self):
        """git add 只改 .git/index、不动 HEAD：TTL 内也要重算，否则暂存的新文件最多晚 5 秒才显示。"""
        self.sb.refresh(self.sb.repo, sid='ix')
        self.assertEqual(self.git_cache()[2], '-', '干净的仓库状态不该有旗标')
        with open(os.path.join(self.sb.repo, 'staged.txt'), 'w') as f:
            f.write('x')
        subprocess.run(['git', 'add', 'staged.txt'], cwd=self.sb.repo, check=True, timeout=60, env=self.sb.env)
        self.sb.refresh(self.sb.repo, sid='ix')          # TTL 内
        self.assertIn('+', self.git_cache()[2], '暂存后 .git/index 变了，缓存却没有重算')

    def test_status_fetch_stamps_try_before_running(self):
        """先写尝试时刻再拉取：否则并发的会话都看到旧的 last、各拉一次（最多重复 N 次）。"""
        with Sandbox(conf_extra='status_page = on') as sb:
            tryf = os.path.join(sb.tmp, 'claude-sl-status.try')
            stale = int(time.time()) - 3600
            with open(tryf, 'w') as f:
                f.write(f'{stale}\n')
            b = os.path.join(sb.dir, 'bin')
            os.makedirs(b, exist_ok=True)
            mark = os.path.join(sb.dir, 'saw-try')
            with open(os.path.join(b, 'curl'), 'w') as f:
                f.write('#!/bin/sh\ncat "%s" > "%s"\n'
                        'printf \'{"status":{"indicator":"minor"}}\'\n' % (tryf, mark))
            os.chmod(os.path.join(b, 'curl'), 0o755)
            sb.refresh(sb.repo, env=dict(sb.env, PATH=b + os.pathsep + sb.env['PATH']))
            with open(mark) as f:
                seen = f.read().strip()
            self.assertNotEqual(seen, str(stale), 'curl 启动时尝试时刻还没写：并发会话会各拉一次')
            self.assertGreaterEqual(int(seen), int(time.time()) - 60)

    def test_failed_or_invalid_status_response_preserves_last_alert(self):
        with Sandbox(conf_extra='status_page = on', status='major') as sb:
            b = os.path.join(sb.dir, 'fake-status')
            os.mkdir(b)
            curl = os.path.join(b, 'curl')
            with open(curl, 'w') as f:
                f.write('#!/bin/sh\n[ "$1" = -q ] || exit 2\nprintf "%s" "$RESPONSE"\nexit "$CURL_RC"\n')
            os.chmod(curl, 0o755)
            path = os.path.join(sb.tmp, 'claude-sl-status.cache')
            good = json.dumps({'status': {'indicator': 'none'}})
            for body, rc in ((good, 18), (good + '\n' + good, 0),
                             (json.dumps({'status': {'indicator': 'unrecognized'}}), 0), (good, 0)):
                with self.subTest(body=body, rc=rc):
                    with open(path, 'w') as f:
                        f.write(f'{sb.now - 30}\tmajor\n')
                    os.unlink(os.path.join(sb.tmp, 'claude-sl-status.try'))
                    sb.refresh(sb.repo, env={'PATH': b + os.pathsep + sb.env['PATH'],
                                             'RESPONSE': body, 'CURL_RC': str(rc)})
                    with open(path) as f:
                        value = f.read()
                    if body == good and rc == 0:
                        self.assertEqual(value.strip().split('\t')[-1], 'none')
                    else:
                        self.assertEqual(value, f'{sb.now - 30}\tmajor\n')

    def test_future_status_try_timestamp_still_fetches(self):
        """拉取尝试时刻落在未来（时钟回拨）：按 0 处理，否则状态页在回拨期间永远不再请求。"""
        with Sandbox(conf_extra='status_page = on') as sb:
            tryf = os.path.join(sb.tmp, 'claude-sl-status.try')
            with open(tryf, 'w') as f:
                f.write(f'{int(time.time()) + 3600}\n')
            b = os.path.join(sb.dir, 'bin')
            os.makedirs(b, exist_ok=True)
            mark = os.path.join(sb.dir, 'curl-ran')
            with open(os.path.join(b, 'curl'), 'w') as f:
                f.write('#!/bin/sh\necho x > "%s"\nprintf \'{"status":{"indicator":"minor"}}\'\n' % mark)
            os.chmod(os.path.join(b, 'curl'), 0o755)
            sb.refresh(sb.repo, env=dict(sb.env, PATH=b + os.pathsep + sb.env['PATH']))
            self.assertTrue(os.path.exists(mark), '未来时刻的尝试时间戳让状态页一直不拉取')

    def test_future_git_cache_timestamp_is_refreshed(self):
        """写入时刻落在未来（时钟回拨）：按 0 处理并重算，否则 git 分支会冻结到回拨结束。"""
        with open(self.git_cache_path(), 'w') as f:
            f.write(f'{self.sb.repo}\tfuture\t-\t{self.now + 3600}\n')
        self.sb.refresh(self.sb.repo, sid='gk')
        self.assertEqual(self.git_cache()[1], 'main', '未来时间戳让 git 缓存永不过期')

    # ── 超过 64 位的时间戳：回绕后恰好等于「现在」，不能被当成刚写的 ──────────
    def wrapped(self):
        return (1 << 64) + int(time.time())

    def refresh_clean(self, *args, env=None):
        """跑一轮后台刷新，要求退出码 0、stderr 为空。"""
        r = subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, *args], env=env or self.sb.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ''))

    def test_overflowing_theme_fail_timestamp_does_not_extend_backoff(self):
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        with open(tc, 'w') as f:
            f.write('THEME=bogus\n')
        want = run_facts(SCRIPT, self.sb.env)[0]['theme_want']
        with open(tc + '.fail', 'w') as f:
            f.write(f'{self.wrapped()}\t{want}\n')
        env, marker = self.fake_python('exit 1')
        self.refresh_clean('-', 'wrapfail', 'sub', env=env)
        self.assertEqual(self.calls(marker), 1, '回绕的失败退避时刻把色板重算挡住了')

    def test_overflowing_git_cache_timestamp_is_refreshed(self):
        self.plant_git_cache('wrapped', age=0)
        with open(self.git_cache_path(), 'w') as f:
            f.write(f'{self.sb.repo}\twrapped\t-\t{self.wrapped()}\n')
        self.refresh_clean('-', 'wrapgit', 'sub')
        self.assertEqual(self.git_cache()[1], 'main', '回绕的写入时刻让 git 缓存被当成新鲜')

    def test_overflowing_skip_timestamp_does_not_freeze_helper(self):
        tp, env, marker = self._gap_fixture()
        self.refresh_clean(tp, 'wrapskip', 'sub', 'cost=1.5', env=env)
        self.assertEqual(self.calls(marker), 1)
        skip = os.path.join(self.sb.tmp, 'claude-sl-skip-wrapskip')
        with open(skip) as f:
            sig = f.read().split('\t')[0]
        with open(skip, 'w') as f:
            f.write(f'{sig}\t{self.wrapped()}\n')
        self.refresh_clean(tp, 'wrapskip', 'sub', 'cost=1.5', env=env)
        self.assertEqual(self.calls(marker), 2, '回绕的跳过时刻让 token 助手被节流')

    def test_overflowing_status_try_timestamp_still_fetches(self):
        with Sandbox(conf_extra='status_page = on') as sb:
            with open(os.path.join(sb.tmp, 'claude-sl-status.try'), 'w') as f:
                f.write(f'{self.wrapped()}\n')
            b = os.path.join(sb.dir, 'bin')
            os.makedirs(b, exist_ok=True)
            mark = os.path.join(sb.dir, 'curl-ran')
            with open(os.path.join(b, 'curl'), 'w') as f:
                f.write('#!/bin/sh\necho x > "%s"\nprintf \'{"status":{"indicator":"minor"}}\'\n' % mark)
            os.chmod(os.path.join(b, 'curl'), 0o755)
            r = subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, '-', 'wraptry', 'sub'],
                               env=dict(sb.env, PATH=b + os.pathsep + sb.env['PATH']),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertTrue(os.path.exists(mark), '回绕的尝试时刻让状态页不再拉取')

    # ── 色板失败退避 ─────────────────────────────────────────────────────
    def break_theme(self, fail_age):
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        with open(tc, 'w') as f:
            f.write('THEME=bogus\n')
        with open(tc + '.fail', 'w') as f:
            f.write(f'{self.now - fail_age}\n')

    def test_theme_failure_backs_off(self):
        """色板生成刚失败过：THEME_TTL 内不再每轮重跑 python。"""
        self.break_theme(fail_age=5)
        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 0, '退避期内仍然重跑了色板生成')

    def test_theme_retries_after_backoff(self):
        self.break_theme(fail_age=3600)
        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '退避期过后没有重试色板生成')

    def test_theme_failure_backs_off_for_aged_palette_too(self):
        """首行相符、只是超过 THEME_TTL 的色板：python 失败后同样退避。此前判成功只看首行，旧色板
        首行本来就相符，于是删掉退避标记，之后每轮刷新都重跑一次 python。"""
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        os.utime(tc, (self.now - 3600, self.now - 3600))
        env, marker = self.fake_python('exit 1')
        for _ in range(3):
            self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '色板生成失败后没有退避，每轮刷新都在重跑')

    def test_fresh_truncated_palette_is_retried_and_verified(self):
        facts, _ = run_facts(SCRIPT, self.sb.env)
        tc = facts['theme_cache']
        with open(tc, 'w') as f:
            f.write(facts['theme_want'] + '\n')
        env, marker = self.fake_python('exit 0')  # 助手退出成功，文件仍只剩首行
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1)
        self.assertTrue(os.path.isfile(tc + '.fail'))
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1)
        os.unlink(tc + '.fail')
        self.sb.refresh(self.sb.repo)
        self.assertEqual(run_facts(SCRIPT, self.sb.env)[0]['palette_usable'], '1')

    def test_future_palette_mtime_is_treated_as_old(self):
        """色板 mtime 落在未来（时钟回拨）：按 0 = 很旧处理，否则 THEME_TTL 判定为负数，
        色板永远不重算。首行保持相符，只让年龄触发重算。"""
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        future = self.now + 3600
        os.utime(tc, (future, future))
        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '未来 mtime 的色板被当成新鲜，没有重算')

    def test_future_theme_fail_timestamp_does_not_extend_backoff(self):
        """失败退避的时刻落在未来：按 0 处理，否则改坏的色板在回拨期间永远不再重试。"""
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        with open(tc, 'w') as f:
            f.write('THEME=bogus\n')
        want = run_facts(SCRIPT, self.sb.env)[0]['theme_want']
        with open(tc + '.fail', 'w') as f:
            f.write(f'{self.now + 3600}\t{want}\n')
        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '未来时刻的失败退避把重算永久挡住了')

    def test_theme_config_change_bypasses_stale_backoff(self):
        """退避期间用户切换 theme / pill_style 配置后，跳过旧配置的退避立即重算。"""
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        with open(tc, 'w') as f:
            f.write('THEME=bogus\n')
        with open(tc + '.fail', 'w') as f:
            f.write(f'{self.now - 5}\tTHEME=dracula/12/tint/on/v8\n')
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = nord\nstatus_page = off\n')
        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '切换主题后仍被旧配置的退避拦住')

    def test_stale_palette_version_triggers_recompute(self):
        """首行格式版本不符（v4 = 新增 X_* 之前的缓存）立即重算，不等 THEME_TTL 也不等失败退避；
        版本相符且新鲜时不跑 python。新增 X_* 时必须把 PALETTE_V 从 4 升到 5，否则旧色板
        （没有 256 色复核结论）会一直用到过期。"""
        tc = next(os.path.join(self.sb.tmp, f) for f in os.listdir(self.sb.tmp)
                  if f.startswith('claude-sl-theme-') and f.endswith('.cache'))

        def set_version(v):
            with open(tc) as f:
                lines = f.read().split('\n')
            lines[0] = re.sub(r'/v\d+$', f'/v{v}', lines[0])
            with open(tc, 'w') as f:
                f.write('\n'.join(lines))
            os.utime(tc, (self.now, self.now))          # 只让版本触发重算，年龄保持新鲜

        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 0, '版本相符的新鲜色板被重算了')
        set_version(4)
        env, marker = self.fake_python('exit 1')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '旧版本色板没有立即重算')

    # ── token 助手节流 ───────────────────────────────────────────────────
    def test_session_ids_keep_caches_and_checkpoints_separate(self):
        ids = ('team/run', 'team run', 'team_run', 'other/run', 'Run', 'run',
               '工/作', 'z' * 280 + 'a', '工' * 100 + 'b')
        with Sandbox(conf_extra='status_page = off') as sb:
            for n, sid in enumerate(ids, 1):
                tp = os.path.join(sb.dir, f'{n}.jsonl')
                with open(tp, 'w') as f:
                    f.write(json.dumps({'message': {'id': 'm', 'usage': {'input_tokens': n,
                                      'cache_read_input_tokens': 0, 'output_tokens': 1}}}) + '\n')
                subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, sid, 'sub'],
                               env=sb.env, capture_output=True, check=True, timeout=60)
            for n, sid in enumerate(ids, 1):
                with self.subTest(sid=sid):
                    self.assertIn(f'↑{n} ↓1', strip(sb.render(sb.stdin(sid=sid), cols=240)))
            upper = sb.render(sb.stdin(sid='Run'), cols=240, env={'BASHOPTS': 'nocasematch'})
            self.assertIn('↑5 ↓1', strip(upper))
            caches = glob.glob(os.path.join(sb.tmp, 'claude-sl-tok-*.cache'))
            self.assertEqual(len(caches), len(ids))
            for cache in caches:
                key = os.path.basename(cache)[len('claude-sl-tok-'):-len('.cache')]
                self.assertTrue(os.path.isfile(os.path.join(sb.tmp, f'claude-statusline-{key}.json')))

            # 摘要只定位文件，错放在同一键下的记录仍需核对完整会话 ID。
            for cache in caches:
                if os.path.basename(cache).startswith('claude-sl-tok-_h'):
                    with open(cache) as f:
                        lines = f.readlines()
                    sid = lines[1].rstrip('\n').removeprefix('sid=')
                    lines[1] = 'sid=other\n'
                    with open(cache, 'w') as f:
                        f.writelines(lines)
                    self.assertNotIn('↑', strip(sb.render(sb.stdin(sid=sid), cols=240)))

    def test_session_key_length_boundaries_match_token_helper(self):
        """session_key 的两处分界与 statusline-tokens.py 一致：常规 ID 至多 180 字符保留原名；
        特殊 ID 至多 89 字节用 _x 十六进制，再长走 _h 摘要。两边差一位，缓存与断点就落到不同的键。"""
        cases = (('a' * 180, ''), ('a' * 181, '_h'),
                 ('A' + 'a' * 88, '_x'), ('A' + 'a' * 89, '_h'),
                 ('工' * 29 + 'ab', '_x'), ('工' * 30, '_h'))       # 按 UTF-8 字节计：89 / 90
        with Sandbox(conf_extra='status_page = off') as sb:
            for n, (sid, kind) in enumerate(cases, 1):
                with self.subTest(length=len(sid.encode()), kind=kind):
                    key = TOKENS.session_key(sid)
                    self.assertEqual(key[:2] if kind else key, kind or sid)
                    tp = os.path.join(sb.dir, f'b{n}.jsonl')
                    with open(tp, 'w') as f:
                        f.write(json.dumps({'message': {'id': 'm', 'usage': {'input_tokens': n,
                                          'cache_read_input_tokens': 0, 'output_tokens': 1}}}) + '\n')
                    r = subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, sid, 'sub'],
                                       env=sb.env, capture_output=True, text=True, timeout=60)
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    self.assertTrue(os.path.isfile(os.path.join(sb.tmp, f'claude-sl-tok-{key}.cache')),
                                    '渲染器写的 token 缓存不在 token 助手算出的会话键下')
                    self.assertTrue(os.path.isfile(os.path.join(sb.tmp, f'claude-statusline-{key}.json')))
                    self.assertIn(f'↑{n} ↓1', strip(sb.render(sb.stdin(sid=sid), cols=240)))

    def test_token_helper_skipped_when_inputs_unchanged(self):
        """输入没变且距上次不足 TOK_MIN_GAP：跳过 python；transcript 变了就再跑。"""
        import sys
        tp = os.path.join(self.sb.dir, 'gap.jsonl')
        row = json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                          'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn',
                                      'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                'cache_creation_input_tokens': 0,
                                                'cache_read_input_tokens': 0}}})
        with open(tp, 'w') as f:
            f.write(row + '\n')
        link = os.path.join(self.sb.dir, 'current.jsonl')
        os.symlink(tp, link)
        env, marker = self.fake_python(f'exec "{sys.executable}" "$@"')

        def run():
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, link, 'gap', 'sub', 'cost=1.5'],
                           env=env, capture_output=True, timeout=60)
        run()
        self.assertEqual(self.calls(marker), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.sb.tmp, 'claude-sl-tok-gap.cache')))
        run()
        self.assertEqual(self.calls(marker), 1, '输入没变却又跑了一次 token 助手')
        with open(tp, 'a') as f:
            f.write(row.replace('"m1"', '"m2"') + '\n')
        run()
        self.assertEqual(self.calls(marker), 2, 'transcript 变了却没有重跑 token 助手')

        replacement = tp + '.new'
        with open(tp) as src, open(replacement, 'w') as dst:
            dst.write(src.read().replace('"input_tokens": 10', '"input_tokens": 90'))
        os.replace(replacement, tp)
        run()
        self.assertEqual(self.calls(marker), 3, '目标被等长文件替换后仍沿用旧统计')
        with open(os.path.join(self.sb.tmp, 'claude-sl-tok-gap.cache')) as f:
            self.assertIn('in=180', f.read().splitlines())

    def test_shared_quota_change_reruns_the_helper_but_only_when_the_display_value_moves(self):
        """额度共享（12-16）：跳过签名带上共享值的整数取整。别的会话把共享值推到新的整数时，空闲会话要重算预测；
        同一个整数内的小数波动不算，免得每次响应都让每个会话多跑一次 python。"""
        import sys
        tp = os.path.join(self.sb.dir, 'share.jsonl')
        with open(tp, 'w') as f:
            f.write(json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                                'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn',
                                            'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                      'cache_creation_input_tokens': 0,
                                                      'cache_read_input_tokens': 0}}}) + '\n')
        env, marker = self.fake_python(f'exec "{sys.executable}" "$@"')
        r5, r7 = self.now + 7200, self.now + 3 * 86400
        shared = os.path.join(self.sb.tmp, f'claude-sl-quota-{r7}.cache')

        def run():
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'share', 'sub',
                            f'q5=24,{r5}', f'q7=40,{r7}'], env=env, capture_output=True, timeout=60)

        def publish(a, b):
            with open(shared, 'w') as f:
                f.write(f'{r5}\t{a}\t{b}\n')
        publish('24', '40')
        run()
        self.assertEqual(self.calls(marker), 1)
        run()
        self.assertEqual(self.calls(marker), 1, '共享值没变却又跑了一次 token 助手')
        publish('24.2', '40.3')
        run()
        self.assertEqual(self.calls(marker), 1, '整数没变的小数波动不该重跑 token 助手')
        publish('25', '40.3')
        run()
        self.assertEqual(self.calls(marker), 2, '共享的 5h 变了却没有重跑，空闲会话的预测不更新')
        publish('25', '41')
        run()
        self.assertEqual(self.calls(marker), 3, '共享的 7d 变了却没有重跑')
        os.unlink(shared)
        publish('25', '41')
        run()
        self.assertEqual(self.calls(marker), 3, '共享文件重建成同样的值不该重跑')

    def _gap_fixture(self):
        """一条 transcript + 假 python（计数后转给真解释器），返回 (tp, env, marker)。"""
        import sys
        tp = os.path.join(self.sb.dir, 'gap2.jsonl')
        row = json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                          'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn',
                                      'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                'cache_creation_input_tokens': 0,
                                                'cache_read_input_tokens': 0}}})
        with open(tp, 'w') as f:
            f.write(row + '\n')
        env, marker = self.fake_python(f'exec "{sys.executable}" "$@"')
        return tp, env, marker

    def test_idle_new_session_does_not_start_python_every_frame(self):
        """日志还没建的新会话算过一次就照常节流：没提问前每帧都起 python 是白耗电。有当日留存时也不另起一个去清。"""
        _, env, marker = self._gap_fixture()
        usage = os.path.join(self.sb.tmp, 'usage')
        os.mkdir(usage, 0o700)
        with open(os.path.join(usage, 'today.json'), 'w') as f:
            json.dump({'version': 1, 'zone': 'UTC', 'day': [self.now - 3600, self.now + 3600], 'rows': {}}, f)
        for _ in range(3):
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, os.path.join(self.sb.dir, 'new.jsonl'), 'new', 'sub',
                            'cost=0'], env=env, check=True, capture_output=True, timeout=60)
        self.assertEqual(self.calls(marker), 1)

    def test_token_helper_output_must_end_with_tp_line(self):
        """token 助手总是最后打印 tp=…：输出不以 tp= 行结尾就是半截（非 UTF-8 locale 下打印
        「用尽」抛异常时出现过），拿它覆盖会把完整的旧缓存换成缺项的——旧缓存、.ts、跳过标记都不动。"""
        tp, _, _ = self._gap_fixture()
        files = {name: os.path.join(self.sb.tmp, name) for name in
                 ('claude-sl-tok-half.cache', 'claude-sl-tok-half.cache.ts', 'claude-sl-skip-half')}
        old = {'claude-sl-tok-half.cache': tok_line(**{'in': '111'}, q5out='用尽') + 'tp=/old\n',
               'claude-sl-tok-half.cache.ts': f'{self.now - 100}\n',
               'claude-sl-skip-half': f'oldsig\t{self.now - 100}\n'}

        def run(body):
            for name, text in old.items():
                with open(files[name], 'w') as f:
                    f.write(text)
            env, marker = self.fake_python(
                f'case "$*" in *statusline-tokens.py*) printf \'{body}\' ;; *) exit 1 ;; esac')
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'half', 'sub', 'cost=1.5'],
                           env=env, capture_output=True, timeout=60)
            self.assertGreaterEqual(self.calls(marker), 1, '假 token 助手没被调用，用例没测到目标')
            got = {}
            for name in files:
                with open(files[name]) as f:
                    got[name] = f.read()
            return got

        head = tok_line(**{'in': '999'}).replace('\n', '\\n')
        for body in (head, head + 'q5out=', head + 'xtp=/x\\n', 'tp=/x\\n' + head):
            with self.subTest(body=body):
                self.assertEqual(run(body), old, '缺 tp= 末行的半截输出覆盖了旧缓存')
        got = run(head + 'tp=/new\\n')
        self.assertEqual(got['claude-sl-tok-half.cache'], tok_line(**{'in': '999'}) + 'tp=/new\n',
                         '完整输出（以 tp= 行结尾）没有写进缓存')
        self.assertNotEqual(got['claude-sl-tok-half.cache.ts'], old['claude-sl-tok-half.cache.ts'])
        self.assertNotEqual(got['claude-sl-skip-half'], old['claude-sl-skip-half'])
        # tp= 的值为空也是完整输出（主路径含换行时助手就这么写）
        self.assertIn('tp=\n', run(head + 'tp=\\n')['claude-sl-tok-half.cache'])

    def test_every_git_call_passes_no_optional_locks(self):
        """约束 1：所有 git 调用带 --no-optional-locks——status 默认会顺手刷新 index 并为此抢 index.lock，
        每两秒一次的后台刷新会和用户自己的 git 命令撞锁。垫一个记参数的 git，逐条核对。"""
        b = os.path.join(self.sb.dir, 'loggit')
        os.makedirs(b)
        log = os.path.join(self.sb.dir, 'git-args')
        with open(os.path.join(b, 'git'), 'w') as f:
            f.write(f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> "{log}"\nexec {shutil.which("git")} "$@"\n')
        os.chmod(os.path.join(b, 'git'), 0o755)
        env = dict(self.sb.env, PATH=b + os.pathsep + self.sb.env['PATH'])
        self.plant_git_cache('stale', age=60)
        self.sb.refresh(self.sb.repo, env=env)                 # 后台：rev-parse / symbolic-ref / status
        fresh = os.path.join(self.sb.dir, 'fresh')
        os.makedirs(fresh)
        self.sb.render(self.sb.stdin(cwd=fresh), env={'PATH': env['PATH']})   # 同步回退：没有 git 缓存的目录
        with open(log) as f:
            calls = f.read().splitlines()
        self.assertTrue(any(' status ' in c for c in calls), f'没跑到 git status，用例没测到目标：{calls}')
        self.assertGreaterEqual(len(calls), 4)
        for c in calls:
            self.assertIn('--no-optional-locks', c.split(), f'git 调用没带 --no-optional-locks：{c}')

    def test_fresh_palette_missing_a_key_is_recomputed(self):
        """首行相符、P_CTX 也在，但缺别的键的色板（写了一半 / 手工改过）渲染不会用：后台也要当它
        不可用、当轮重算，不能等 THEME_TTL 过期——期间整行无色。"""
        facts, _ = run_facts(SCRIPT, self.sb.env)
        tc = facts['theme_cache']
        with open(tc) as f:
            lines = f.read().splitlines()
        self.assertTrue(any(l.startswith('T_SEC=') for l in lines))
        with open(tc, 'w') as f:
            f.write('\n'.join(l for l in lines if not l.startswith('T_SEC=')) + '\n')
        self.assertEqual(run_facts(SCRIPT, self.sb.env)[0]['palette_usable'], '0')
        env, marker = self.fake_python('exit 0')     # 助手退出成功，文件仍然缺键
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '缺键的色板被当成可用，没有重算')
        self.assertTrue(os.path.isfile(tc + '.fail'), '重算后色板仍缺键，却没有记失败退避')
        os.unlink(tc + '.fail')
        self.sb.refresh(self.sb.repo)
        self.assertEqual(run_facts(SCRIPT, self.sb.env)[0]['palette_usable'], '1')

    def test_palette_keys_do_not_carry_over_between_reads(self):
        """后台一轮会读两次色板（助手运行前后各判一次「可用吗」）：第一次读到的键不能算进第二次。
        第一份缺 T_DIM、第二份（助手写出的）缺 T_SEC——两份各自都不可用，混在一起却凑齐了。"""
        facts, _ = run_facts(SCRIPT, self.sb.env)
        tc = facts['theme_cache']
        with open(tc) as f:
            lines = f.read().splitlines()
        first = os.path.join(self.sb.dir, 'palette-second')
        with open(first, 'w') as f:
            f.write('\n'.join(l for l in lines if not l.startswith('T_SEC=')) + '\n')
        with open(tc, 'w') as f:
            f.write('\n'.join(l for l in lines if not l.startswith('T_DIM=')) + '\n')
        env, marker = self.fake_python(f'cp "{first}" "$4"')
        self.sb.refresh(self.sb.repo, env=env)
        self.assertEqual(self.calls(marker), 1, '缺键的色板被当成可用，没有重算')
        self.assertTrue(os.path.isfile(tc + '.fail'), '助手写出的色板缺键，却被第一次读到的键补齐、判成可用')

    def test_future_skip_timestamp_does_not_freeze_helper(self):
        """跳过标记的时间戳落在未来（时钟回拨）：按 0 处理，否则输入没变时 token 助手
        会一直按「距上次不足 TOK_MIN_GAP 秒」跳过。"""
        tp, env, marker = self._gap_fixture()

        def run():
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'gap2', 'sub', 'cost=1.5'],
                           env=env, capture_output=True, timeout=60)
        run()
        self.assertEqual(self.calls(marker), 1)
        skip = os.path.join(self.sb.tmp, 'claude-sl-skip-gap2')
        with open(skip) as f:
            sig = f.read().split('\t')[0]
        with open(skip, 'w') as f:
            f.write(f'{sig}\t{self.now + 3600}\n')
        run()
        self.assertEqual(self.calls(marker), 2, '未来时刻的跳过标记让 token 助手一直不跑')

    def test_mode_switch_reruns_token_helper_within_min_gap(self):
        """跳过签名包含计价来源的参数：切到中转站时输入没变也要重算，否则最多延迟 TOK_MIN_GAP 秒
        才换成中转站口径。"""
        tp, env, marker = self._gap_fixture()

        def run(mode):
            subprocess.run(['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'modegap', mode, 'cost=1.5'],
                           env=env, capture_output=True, timeout=60)
        run('sub')
        self.assertEqual(self.calls(marker), 1)
        run('relay')
        self.assertEqual(self.calls(marker), 2, '切到中转站后仍按旧签名跳过了 token 助手')

    def test_token_refresh_uses_current_thresholds_and_restores_missing_cache(self):
        tp, env, marker = self._gap_fixture()
        cache = os.path.join(self.sb.tmp, 'claude-sl-tok-level.cache')
        args = ['bash', SCRIPT, '--refresh', self.sb.repo, tp, 'level', 'sub',
                f'q5=75,{self.now + 17999}']

        def refresh():
            subprocess.run(args, env=env, capture_output=True, check=True, timeout=60)
            with open(cache) as f:
                return f.read().splitlines()

        self.assertIn('q5lv=ok', refresh())
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'a') as f:
            f.write('\nbad_at = 70\n')
        self.assertIn('q5lv=high', refresh())
        os.remove(cache)
        self.assertIn('q5lv=high', refresh())
        self.assertEqual(self.calls(marker), 3)


class X256SemanticColors(unittest.TestCase):
    """端到端：真实 theme.py 生成的 256 色备用色号必须按各自的键复核。

    catppuccin + tokyo-glass 的默认深色背景上，T_BAD 量化后不达标（有 X_T_BAD），
    强红 T_CRIT 自身量化已达标（没有 X_T_CRIT）——两者不能因为「同色回退」而共用 X_T_BAD：
    ctx 96%（强红）与 91%（红）会变成同一个色号。"""

    def test_tokyo_glass_crit_and_bad_have_distinct_256_sgr(self):
        with Sandbox(style='tokyo-glass', conf_extra='theme = catppuccin') as sb:
            th = sb.theme()
            self.assertIn('X_T_BAD', th, '前提不成立：T_BAD 量化后应当不达标')
            self.assertNotIn('X_T_CRIT', th, '前提不成立：T_CRIT 自身量化后应当达标、没有 X_')

            def sgr(ctx):
                r = sb.render(sb.stdin(ctx=ctx), env={'COLORTERM': ''}, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'ctx {ctx}%')
                m = re.search(r'\x1b\[([0-9;]*)m[^\x1b]*\b%d%%' % ctx, r.stdout)
                self.assertIsNotNone(m, f'ctx {ctx}% 的着色片段没找到')
                n = re.search(r'38;5;(\d+)', m.group(1))
                self.assertIsNotNone(n, f'ctx {ctx}% 不是 256 色前景')
                return int(n.group(1))

            crit = sgr(96)
            bad = sgr(91)
            self.assertEqual(crit, theme.q256([int(x) for x in th['T_CRIT'].split(';')]),
                             '强红档没有按 T_CRIT 自身的量化值着色')
            self.assertEqual(bad, int(th['X_T_BAD']), '普通红档没有用 X_T_BAD')
            self.assertNotEqual(crit, bad, 'ctx 96%（强红）与 91%（红）在 256 色下同色')


if __name__ == '__main__':
    unittest.main()

class ProfileIsolation(unittest.TestCase):
    def test_unset_status_page_is_off_and_profiles_do_not_share_state(self):
        with Sandbox() as sb:
            os.remove(os.path.join(sb.cfg, 'claude-statusline.conf'))
            roots = []
            for name in ('one', 'two'):
                env = dict(sb.env, CLAUDE_CONFIG_DIR=os.path.join(sb.home, name))
                args = ['bash', SCRIPT]
                facts = dict(line.split('=', 1) for line in subprocess.check_output(
                    args + ['--facts'], env=env, text=True, timeout=15).splitlines() if '=' in line)
                self.assertEqual(facts['status_page'], 'off')
                roots.append(facts['slt'])
                subprocess.run(args + ['--refresh', sb.repo, '-', 'same'], env=env, check=True, timeout=15)
                self.assertTrue(os.path.isdir(roots[-1]))
                self.assertFalse(os.path.exists(os.path.join(roots[-1], 'claude-sl-status.try')))
            self.assertNotEqual(roots[0], roots[1])

    def test_scoped_default_root_is_sibling_and_created_on_refresh(self):
        """自定义 CLAUDE_CONFIG_DIR + 默认缓存根：路径是 claude-sl-<uid>-profile-<PK> 兄弟目录，
        刷新能创建它，且与面板状态目录一致。"""
        with Sandbox() as sb:
            tmp = os.path.join(sb.dir, 'tmp')
            os.makedirs(tmp, mode=0o700)
            cfg = os.path.join(sb.home, 'profile')
            os.makedirs(cfg)
            env = {k: v for k, v in sb.env.items() if k != 'CLAUDE_SL_TMP'}
            env.update(TMPDIR=tmp, CLAUDE_CONFIG_DIR=cfg)
            facts, _ = run_facts(SCRIPT, env)
            root = facts['slt']
            self.assertTrue(root.startswith(os.path.join(tmp, f'claude-sl-{os.getuid()}-profile-')), root)
            self.assertEqual(facts['slt_ok'], '0')
            subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, '-', 'same'], env=env, check=True, timeout=15)
            self.assertTrue(os.path.isdir(root), '刷新没有创建自定义配置目录的缓存根')
            self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)
            panel, _ = run_facts(os.path.join(os.path.dirname(SCRIPT), 'subagent-statusline.sh'), env)
            self.assertEqual(os.path.dirname(panel['state']), root)

    def test_scoped_explicit_symlink_root_is_rejected(self):
        """显式根是符号链接时，即使目标里有同名 profile 子目录也不能通过 root_ok。"""
        with Sandbox() as sb:
            target = os.path.join(sb.dir, 'target')
            os.makedirs(target, mode=0o700)
            link = os.path.join(sb.dir, 'linkroot')
            os.symlink(target, link)
            cfg = os.path.join(sb.home, 'profile')
            os.makedirs(cfg)
            env = dict(sb.env, CLAUDE_SL_TMP=link, CLAUDE_CONFIG_DIR=cfg)
            facts, _ = run_facts(SCRIPT, env)
            nested = facts['slt']
            self.assertTrue(nested.startswith(link + '/profile-'), nested)
            os.makedirs(os.path.join(target, os.path.basename(nested)), mode=0o700)
            again, _ = run_facts(SCRIPT, env)
            self.assertEqual(again['slt_ok'], '0', '符号链接父根下的 profile 目录被接受了')
            subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, '-', 'same'], env=env, check=True, timeout=15)
            self.assertEqual(os.listdir(os.path.join(target, os.path.basename(nested))), [],
                             '刷新把缓存写进了符号链接目标')

    def test_private_dir_is_created_only_where_allowed(self):
        """refresh 与 --history 共用一套建目录规则：显式根且 scoped 时父根不安全（符号链接）就不建；
        显式根且不 scoped 时绝不建（--history 以 1 退出）；默认根缺失则刷新建成 0700，--history 不建也不退出。"""
        with Sandbox() as sb:
            cfg = os.path.join(sb.home, 'profile')
            os.makedirs(cfg)
            target = os.path.join(sb.dir, 'target')
            os.makedirs(target, mode=0o700)
            link = os.path.join(sb.dir, 'linkroot')
            os.symlink(target, link)
            base = {k: v for k, v in sb.env.items() if k not in ('CLAUDE_SL_TMP', 'CLAUDE_CONFIG_DIR')}
            run = lambda env, *args: subprocess.run(['bash', SCRIPT, *args], env=env, capture_output=True,
                                                    text=True, timeout=30)
            # 显式 + scoped + 父根是符号链接：刷新与 --history 都不在目标里建 profile 子目录
            env = dict(base, CLAUDE_SL_TMP=link, CLAUDE_CONFIG_DIR=cfg)
            for args in (('--refresh', sb.repo, '-', 'same'), ('--history', 'prices')):
                r = run(env, *args)
                self.assertEqual(os.listdir(target), [], f'{args[0]} 在不安全的父根下建了目录')
            self.assertEqual(r.returncode, 1)
            # 显式 + scoped + 父根安全：两者都建 0700
            safe = os.path.join(sb.dir, 'safe')
            os.makedirs(safe, mode=0o700)
            env = dict(base, CLAUDE_SL_TMP=safe, CLAUDE_CONFIG_DIR=cfg)
            self.assertEqual(run(env, '--history', 'prices').returncode, 0)
            (child,) = os.listdir(safe)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(safe, child)).st_mode), 0o700)
            # 显式 + 不 scoped：目录不存在就不建
            gone = os.path.join(sb.dir, 'gone')
            env = dict(base, CLAUDE_SL_TMP=gone, HOME=sb.home)
            self.assertEqual(run(env, '--refresh', sb.repo, '-', 'same').returncode, 0)
            self.assertEqual(run(env, '--history', 'prices').returncode, 1)
            self.assertFalse(os.path.exists(gone))
            # 默认根缺失：刷新建成 0700，--history 不建也不退出
            tmp = os.path.join(sb.dir, 'tmpdir')
            os.makedirs(tmp, mode=0o700)
            env = dict(base, TMPDIR=tmp, HOME=sb.home)
            root = os.path.join(tmp, f'claude-sl-{os.getuid()}')
            self.assertEqual(run(env, '--history', 'prices').returncode, 0)
            self.assertFalse(os.path.exists(root))
            self.assertEqual(run(env, '--refresh', sb.repo, '-', 'same').returncode, 0)
            self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)

    def test_explicit_cache_history_works_before_profile_directory_exists(self):
        """自定义配置目录 + 显式 CLAUDE_SL_TMP：profile 子目录尚未被刷新创建时，
        --history 也要能读/清本地记录，而不是静默以 1 退出。"""
        with Sandbox() as sb:
            root = os.path.join(sb.dir, 'explicit')
            os.makedirs(root)
            env = dict(sb.env, CLAUDE_CONFIG_DIR=os.path.join(sb.home, 'profile'), CLAUDE_SL_TMP=root)
            r = subprocess.run(['bash', SCRIPT, '--history', 'prices'],
                               capture_output=True, text=True, env=env, timeout=15)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout), {})
