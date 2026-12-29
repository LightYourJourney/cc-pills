"""测试设施自己的守卫：tests/_util.py 的沙箱隔离与 need_system_bash、CI 工作流里的开关、run_tests.sh。

run_tests.sh 是拿 PATH 垫片跑的真脚本（脚本里不为测试留开关）：
  - 假 claude：按 FAKE_* 环境变量扮演不同的 CLI（帮助文本、报错、退出码、卡住），并把每次调用的
    参数、工作目录、CLAUDE_CONFIG_DIR 记进日志；
  - 假 python3：`python3 _parallel.py` / `python3 -m unittest …` 只记一笔就退出（不真跑整套测试），
    其余调用（run_timeout 的 `python3 -c`）转给真解释器；FAKE_SECS=原秒数=新秒数 时把那一档超时
    换短，脚本里写死的 30 s / 600 s 不用真等。
HOME、TMPDIR、CLAUDE_CONFIG_DIR 都指向临时目录，PATH 里去掉了含真 claude 的目录：不碰本机配置。
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import _util
from _util import REPO, SCRIPT, TIMEOUT, Sandbox

RUN_TESTS = os.path.join(REPO, 'run_tests.sh')
WORKFLOW = os.path.join(REPO, '.github', 'workflows', 'tests.yml')
TESTS = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))


class SandboxIsolation(unittest.TestCase):
    """Sandbox 的 HOME 必须在沙箱里：渲染脚本从 $HOME 拼 CC Switch 账本路径，中转站口径的刷新
    会把它交给 token 助手去打开——HOME 是真的，打开的就是用户的账本，旁边还可能留下 -shm / -wal。"""

    def test_home_is_inside_sandbox(self):
        with Sandbox() as sb:
            home = sb.env['HOME']
            self.assertTrue(home.startswith(sb.dir + os.sep), f'HOME={home!r} 不在沙箱 {sb.dir!r} 里')
            self.assertTrue(os.path.isdir(home))

    def test_relay_refresh_passes_sandboxed_ledger_to_token_helper(self):
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            tp = os.path.join(sb.dir, 'relay.jsonl')
            with open(tp, 'w') as f:
                f.write(json.dumps({'type': 'assistant', 'timestamp': '2026-12-10T06:00:00Z',
                                    'message': {'id': 'm1', 'model': 'claude-opus-5-5',
                                                'usage': {'input_tokens': 10, 'output_tokens': 1}}}) + '\n')
            # 假 python3 只记参数、不转给真解释器：账本路径不对时也不会真去打开
            b = os.path.join(sb.dir, 'fakebin')
            os.makedirs(b)
            log = os.path.join(sb.dir, 'python-args')
            with open(os.path.join(b, 'python3'), 'w') as f:
                f.write(f'#!/bin/sh\nprintf \'%s\\n\' "$@" >> {shlex.quote(log)}\n')
            os.chmod(os.path.join(b, 'python3'), 0o755)
            subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, 'relayhome', 'relay', 'cost=1.5'],
                           env=dict(sb.env, PATH=b + os.pathsep + sb.env['PATH']),
                           capture_output=True, timeout=TIMEOUT)
            with open(log) as f:
                relay = [a[len('relay='):] for a in f.read().splitlines() if a.startswith('relay=')]
            self.assertEqual(len(relay), 1, 'token 助手没有以中转站口径被调用')
            self.assertTrue(relay[0].startswith(sb.dir + os.sep), f'账本路径 {relay[0]!r} 不在沙箱里')
            self.assertEqual(relay[0], os.path.join(sb.env['HOME'], '.cc-switch', 'cc-switch.db'))

    def test_import_time_facts_ignore_the_callers_config_and_cache(self):
        """_util 导入时跑的那次 --facts 不读调用者的配置、不看调用者的缓存根：在家目录与 XDG 目录里
        各放一份带未知键的配置，自述结果里不能出现它们。"""
        d = os.path.realpath(tempfile.mkdtemp(prefix='ccpills-facts-'))
        self.addCleanup(shutil.rmtree, d, True)
        home, xdg, slt = (os.path.join(d, n) for n in ('home', 'xdg', 'slt'))
        for cfg in (os.path.join(home, '.config'), xdg):
            os.makedirs(cfg)
            with open(os.path.join(cfg, 'claude-statusline.conf'), 'w') as f:
                f.write('planted_key = 1\n')
        os.makedirs(slt, mode=0o700)
        for env in ({'HOME': home, 'XDG_CONFIG_HOME': xdg, 'CLAUDE_SL_TMP': slt},
                    {'HOME': home, 'XDG_CONFIG_HOME': None, 'CLAUDE_SL_TMP': None}):
            with self.subTest(env=env):
                e = {k: v for k, v in os.environ.items() if k not in env}
                e.update({k: v for k, v in env.items() if v is not None})
                r = subprocess.run([sys.executable, '-c',
                                    'import json, _util; print(json.dumps(_util.RENDERER_FACTS))'],
                                   cwd=TESTS, env=e, capture_output=True, text=True, timeout=TIMEOUT)
                facts = json.loads(r.stdout)
                self.assertEqual(facts['tok_v'], _util.RENDERER_FACTS['tok_v'])
                self.assertEqual((facts['conf_readable'], facts['conf_unknown']), ('0', ''))
                for key in ('conf', 'slt', 'ccswitch_db'):
                    self.assertFalse(facts[key].startswith(d + os.sep), f'{key}={facts[key]!r}')
                    self.assertFalse(os.path.exists(facts[key]), f'{key}={facts[key]!r}')


class NeedSystemBash(unittest.TestCase):
    """系统 bash 3.x 用例的前提不满足时：默认跳过；CI 的 macOS 作业设了开关，必须失败。"""

    def call(self, value):
        env = {k: v for k, v in os.environ.items() if k != 'CCPILLS_REQUIRE_SYSTEM_BASH'}
        if value is not None:
            env['CCPILLS_REQUIRE_SYSTEM_BASH'] = value
        with mock.patch.dict(os.environ, env, clear=True):
            _util.need_system_bash(unittest.TestCase(), '/bin/bash 不是 3.x（5）')

    def test_skips_without_the_switch(self):
        for value in (None, '', '0'):
            with self.subTest(value=value):
                with self.assertRaises(unittest.SkipTest) as cm:
                    self.call(value)
                self.assertEqual(str(cm.exception), '/bin/bash 不是 3.x（5）')

    def test_fails_when_required(self):
        raised = None
        try:
            self.call('1')
        except Exception as e:      # 不用 assertRaises：SkipTest 漏出去的话，这条用例自己也成了「跳过」
            raised = e
        self.assertIsInstance(raised, AssertionError)
        self.assertIn('/bin/bash 不是 3.x（5）', str(raised))

    def test_only_the_macos_job_sets_the_switch(self):
        """开关只在 macOS 作业里：那里是这些用例唯一真跑的地方；ubuntu 的 /bin/bash 是 5.x，设了必挂。"""
        with open(WORKFLOW) as f:
            parts = re.split(r'^  (\w+):[ \t]*$', f.read().split('\njobs:\n', 1)[1], flags=re.M)
        jobs = dict(zip(parts[1::2], parts[2::2]))
        self.assertGreaterEqual(len(jobs), 2, jobs.keys())
        on = [name for name, body in jobs.items()
              if re.search(r"^\s+CCPILLS_REQUIRE_SYSTEM_BASH: '1'[ \t]*$", body, re.M)]
        self.assertEqual(on, ['macos'])


HELP_HEAD = '''Usage: claude plugin|plugins [options] [command]

Manage Claude Code plugins

Commands:
  list [options]             List installed plugins
'''
# 「latest」里有 test 这四个字母：没有 test 子命令的帮助不能因此被认成有
HELP_TAIL = '''  update [options] <plugin>  Update a plugin to the latest version
  validate [options] <path>  Validate a plugin or marketplace manifest
'''
HELP_WITH_TEST = HELP_HEAD + "  test [dir]                 Run a mod's tests\n" + HELP_TAIL
HELP_NO_TEST = HELP_HEAD + HELP_TAIL

FAKE_CLAUDE = r'''#!/bin/sh
d=nodir; [ -d "${CLAUDE_CONFIG_DIR:-}" ] && d=dir
printf 'claude\t%s\t%s\t%s\t%s\t%s\n' "$*" "$(pwd -P)" "${CLAUDE_CONFIG_DIR:-}" "$d" \
  "${CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC:-}" >> "$FAKE_LOG"
case "$*" in
  'plugin --help')
    [ -z "${FAKE_HELP_SLEEP:-}" ] || sleep "$FAKE_HELP_SLEEP"
    printf '%s' "${FAKE_HELP_OUT:-}"
    printf '%s' "${FAKE_HELP_ERR:-}" >&2
    exit "${FAKE_HELP_RC:-0}" ;;
  'plugin test '*)
    [ -z "${FAKE_TEST_SLEEP:-}" ] || sleep "$FAKE_TEST_SLEEP"
    if [ -n "${FAKE_TEST_OUT+x}" ]; then printf '%s' "$FAKE_TEST_OUT"; else printf '  40 pass\n  0 fail\n'; fi
    exit "${FAKE_TEST_RC:-0}" ;;
esac
exit 99
'''

FAKE_PYTHON = r'''#!/bin/sh
case "$1" in
  _parallel.py|-m) printf 'python3\t%s\t%s\n' "$*" "$(pwd -P)" >> "$FAKE_LOG"; exit "${FAKE_PY_RC:-0}" ;;
esac
if [ "$1" = -c ] && [ -n "${FAKE_SECS:-}" ] && [ "$3" = "${FAKE_SECS%%=*}" ]; then
  code=$2; shift 3
  exec REAL_PYTHON -c "$code" "${FAKE_SECS#*=}" "$@"
fi
exec REAL_PYTHON "$@"
'''

PROBE = 'plugin --help'
PLUGIN_TEST = 'plugin test ../mods/agent-row'


class RunTestsSh(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix='ccpills-runtests-'))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.tmp = os.path.join(self.d, 'tmp')            # 脚本的 mktemp 落在这里
        self.user_cfg = os.path.join(self.d, 'user-claude')   # 扮演「用户真实的配置目录」，不能传给 CLI
        self.pybin, self.clbin = os.path.join(self.d, 'pybin'), os.path.join(self.d, 'clbin')
        for p in (self.tmp, self.user_cfg, self.pybin, self.clbin, os.path.join(self.d, 'home')):
            os.makedirs(p)
        self.log = os.path.join(self.d, 'calls.log')
        for path, body in ((os.path.join(self.clbin, 'claude'), FAKE_CLAUDE),
                           (os.path.join(self.pybin, 'python3'),
                            FAKE_PYTHON.replace('REAL_PYTHON', shlex.quote(sys.executable)))):
            with open(path, 'w') as f:
                f.write(body)
            os.chmod(path, 0o755)

    def run_sh(self, *args, claude=True, **fake):
        """跑 run_tests.sh；fake 的键转成假 CLI / 假 python3 的 FAKE_<键> 环境变量。"""
        rest = [p for p in os.environ.get('PATH', '').split(os.pathsep)
                if p and not os.path.exists(os.path.join(p, 'claude'))]
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CCPILLS_', 'CCP_', 'FAKE_'))}
        env.update(PATH=os.pathsep.join([self.pybin] + ([self.clbin] if claude else []) + rest),
                   HOME=os.path.join(self.d, 'home'), TMPDIR=self.tmp, CLAUDE_CONFIG_DIR=self.user_cfg,
                   FAKE_LOG=self.log, **{'FAKE_' + k.upper(): str(v) for k, v in fake.items()})
        return subprocess.run([shutil.which('bash'), RUN_TESTS, *args], env=env, cwd=self.d,
                              capture_output=True, text=True, timeout=120)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [l.split('\t') for l in f.read().splitlines()]

    def names(self):
        return [c[1] if c[0] == 'claude' else 'python3 ' + c[1] for c in self.calls()]

    def assert_scratch_removed(self):
        self.assertEqual(os.listdir(self.tmp), [], '临时 Claude 配置目录没有删掉')

    def test_named_modules_run_serially_without_plugin_tests(self):
        r = self.run_sh('tokens', 'parallel', py_rc=5)
        self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [['python3', '-m unittest test_tokens test_parallel', TESTS]])

    def test_missing_claude_skips_plugin_tests(self):
        r = self.run_sh(claude=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('skip: 未找到 claude CLI', r.stdout)
        self.assertEqual(self.calls(), [['python3', '_parallel.py', TESTS]])

    def test_plugin_tests_get_a_temp_config_dir(self):
        """CLI 两次调用拿到的都是临时配置目录（不是外层的 CLAUDE_CONFIG_DIR）、关掉非必要联网；
        跑完删掉；之后照常进 python 段，退出码就是它的。"""
        r = self.run_sh(help_out=HELP_WITH_TEST, py_rc=7)
        self.assertEqual(r.returncode, 7, r.stdout + r.stderr)
        self.assertEqual(self.names(), [PROBE, PLUGIN_TEST, 'python3 _parallel.py'])
        probe, test = self.calls()[:2]
        for call in (probe, test):
            _, _, cwd, cfg, kind, traffic = call
            self.assertEqual(cwd, TESTS)
            self.assertTrue(cfg.startswith(os.path.join(self.tmp, 'ccpills-plugin-test.')), cfg)
            self.assertEqual((kind, traffic), ('dir', '1'))
        self.assertEqual(probe[3], test[3])
        self.assertTrue(os.path.isdir(os.path.join(TESTS, '..', 'mods', 'agent-row')))
        self.assert_scratch_removed()
        self.assertEqual(os.listdir(self.user_cfg), [])

    def test_probe_timeout_is_failure(self):
        t0 = time.time()
        r = self.run_sh(help_out=HELP_WITH_TEST, help_sleep=60, secs='30=2')
        self.assertLess(time.time() - t0, 25, '探针没有被超时杀掉')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('claude plugin --help 超时', r.stderr)
        self.assertEqual(self.names(), [PROBE])
        self.assert_scratch_removed()

    def test_probe_nonzero_exit_is_failure(self):
        """--help 非零退出不是「CLI 不支持 plugin test」：按失败算，并把 CLI 的报错带出来。
        只有点名不认识 plugin 子命令的报错才算不支持，别的 unknown … 不算。"""
        for rc, out, err in ((3, '', 'Error: settings.json is corrupted\n'),
                             (1, HELP_WITH_TEST, ''),
                             (1, '', "error: unknown option '--help'\n"),
                             (1, '', "error: unknown command 'plugins-x'\n")):
            with self.subTest(rc=rc, err=err):
                if os.path.exists(self.log):
                    os.unlink(self.log)
                r = self.run_sh(help_rc=rc, help_out=out, help_err=err)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f'claude plugin --help 以 {rc} 退出', r.stderr)
                self.assertIn(err, r.stderr)
                self.assertNotIn('skip', r.stdout)
                self.assertEqual(self.names(), [PROBE])
                self.assert_scratch_removed()

    def test_unknown_plugin_subcommand_is_skip(self):
        r = self.run_sh(help_rc=1, help_err="error: unknown command 'plugin'\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('skip: 当前 claude CLI 不认识 plugin 子命令', r.stdout)
        self.assertEqual(self.names(), [PROBE, 'python3 _parallel.py'])

    def test_help_without_test_subcommand_is_skip(self):
        r = self.run_sh(help_out=HELP_NO_TEST)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('skip: 当前 claude CLI 未提供 plugin test', r.stdout)
        self.assertEqual(self.names(), [PROBE, 'python3 _parallel.py'])

    def test_plugin_test_failure_fails_the_run(self):
        r = self.run_sh(help_out=HELP_WITH_TEST, test_rc=1)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.names(), [PROBE, PLUGIN_TEST])
        self.assert_scratch_removed()

    def test_plugin_test_without_passes_or_with_fail_lines_fails(self):
        """退出 0 不等于通过：与 CI 同判据，必须报告至少一个 pass 且 0 fail。"""
        for out in ('  0 pass\n  0 fail\n', '  40 pass\n  1 fail\n', '  40 pass\n'):
            with self.subTest(out=out):
                if os.path.exists(self.log):
                    os.unlink(self.log)
                r = self.run_sh(help_out=HELP_WITH_TEST, test_out=out)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn('没有报告通过的用例', r.stderr)
                self.assertEqual(self.names(), [PROBE, PLUGIN_TEST])

    def test_plugin_test_timeout_fails_the_run(self):
        t0 = time.time()
        r = self.run_sh(help_out=HELP_WITH_TEST, test_sleep=60, secs='600=2')
        self.assertLess(time.time() - t0, 25, 'plugin test 没有被超时杀掉')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('超时', r.stderr)
        self.assertEqual(self.names(), [PROBE, PLUGIN_TEST])
        self.assert_scratch_removed()


class GuideCommands(unittest.TestCase):
    def test_commands_can_be_pasted_into_zsh(self):
        """macOS 默认的 zsh 在提示符里不认注释：命令后面写的说明会连同 # 一起当成参数（bash install.sh --uninstall  # …
        报「未知参数」）。让用户照抄的命令块里不写注释，说明放在正文或表格里。"""
        guides = ['README.md', 'README.zh.md'] + [
            os.path.join('docs', f) for f in sorted(os.listdir(os.path.join(REPO, 'docs')))
            if f.endswith('.md') and f not in ('DECISIONS.md', 'HISTORY.md')]
        seen = 0
        for guide in guides:
            with open(os.path.join(REPO, guide), encoding='utf-8') as f:
                for block in re.findall(r'^```bash\n(.*?)^```', f.read(), re.M | re.S):
                    for line in block.splitlines():
                        seen += 1
                        with self.subTest(guide=guide, line=line):
                            self.assertNotRegex(line, r'(^|\s)#')
        self.assertGreater(seen, 10)


class ReleaseGate(unittest.TestCase):
    def test_only_complete_success_for_exact_push_can_publish(self):
        import runpy
        api = runpy.run_path(os.path.join(REPO, 'tools/release.py'))
        verify = api['verify_ci']
        workflow = dict(status='completed', conclusion='success', head_sha='abc',
                        head_branch='main', event='push', path='.github/workflows/tests.yml')
        jobs = [dict(name=n, head_sha='abc', status='completed', conclusion='success')
                for n in sorted(api['REQUIRED'])]
        with open(WORKFLOW) as f:
            workflow_jobs = f.read().split('\njobs:\n')[1]
        names = set(re.findall(r'^  (\w+):[ \t]*$', workflow_jobs, re.M))
        names.remove('plugin')
        self.assertIn('name: plugin-${{ matrix.claude }}', workflow_jobs)
        versions = json.loads(re.search(r'^ +claude: (\[.*\])$', workflow_jobs, re.M)[1].replace("'", '"'))
        self.assertGreaterEqual(len(set(versions)), 2)
        self.assertIn('contracts', names)
        self.assertEqual(names | {'plugin-' + v for v in versions}, api['REQUIRED'])
        verify('abc', workflow, jobs)
        for field, value in [('head_sha', 'old'), ('event', 'pull_request'), ('head_branch', 'dev'),
                             ('conclusion', 'failure'), ('status', 'in_progress'), ('path', 'other')]:
            with self.assertRaises(ValueError):
                verify('abc', dict(workflow, **{field: value}), jobs)
        for altered in (jobs[:-1], [dict(jobs[0], conclusion='skipped')] + jobs[1:],
                        [dict(jobs[0], head_sha='old')] + jobs[1:]):
            with self.assertRaises(ValueError):
                verify('abc', workflow, altered)


class Benchmark(unittest.TestCase):
    def test_results_and_invalid_sample(self):
        import runpy
        benchmark = runpy.run_path(os.path.join(REPO, 'tools/benchmark.py'))
        with self.assertRaises(ValueError):
            benchmark['measure'](lambda: 0, bool, 2)
        result = benchmark['ledger'](5, 2)
        self.assertEqual(set(result), {'ledger_5_global', 'ledger_5_limit'})
        for stats in [*result.values(), benchmark['render'](80, 2), benchmark['render'](220, 2)]:
            self.assertEqual(len(stats['samples_ms']), 2)
            self.assertGreaterEqual(stats['p95_ms'], stats['median_ms'])


if __name__ == '__main__':
    unittest.main()
