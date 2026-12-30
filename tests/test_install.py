"""install.sh：statusLine 与 subagentStatusLine 的安装 / 检查 / 卸载覆盖。

两个键都要检查：只装脚本不配键、键指向不存在的脚本、卸载后 settings 仍指向
已删除脚本，都必须被指出来（卸载不自动改用户 settings）。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from pathlib import Path
from _util import multibyte_locales, need_system_bash, sandbox_git_env

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(REPO, 'install.sh')
VERSION_LIB = os.path.join(REPO, 'tools', 'lib', 'version.sh')


class Install(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-inst-')
        self.dest = os.path.join(self.d, 'claude')
        self.cfg = os.path.join(self.d, 'cfg')
        os.makedirs(self.dest)
        os.makedirs(self.cfg)
        self.env = dict(os.environ, HOME=self.d, CLAUDE_CONFIG_DIR=self.dest,
                        XDG_CONFIG_HOME=self.cfg, TMPDIR=os.path.join(self.d, 'T'))
        os.makedirs(self.env['TMPDIR'])
        # 继承来的缓存根 / 面板状态目录会让跑 --doctor 的用例读到真实数据（12-10）
        for k in ('CLAUDE_SL_TMP', 'CLAUDE_SUBAGENT_SL_STATE'):
            self.env.pop(k, None)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def run_sh(self, *args, settings=None, env=None):
        e = env or self.env
        if settings is not None:
            dest = e.get('CLAUDE_CONFIG_DIR', self.dest)
            with open(os.path.join(dest, 'settings.json'), 'w') as f:
                json.dump(settings, f)
        return subprocess.run(['bash', INSTALL, *args], capture_output=True,
                              text=True, env=e, timeout=60)

    def minimal_path(self, omit=()):
        """只含安装器需要的工具的临时 bin：用来模拟缺 git 之类的依赖。"""
        b = os.path.join(self.d, 'bin')
        os.makedirs(b, exist_ok=True)
        for n in ('bash', 'sh', 'jq', 'python3', 'env', 'uname', 'sw_vers', 'stat',
                  'mktemp', 'rm', 'mv', 'mkdir', 'rmdir', 'chmod', 'cmp', 'cp', 'sed',
                  'grep', 'tr', 'cut', 'head', 'tail', 'sort', 'date', 'id', 'basename',
                  'dirname', 'cat', 'find', 'readlink', 'sleep', 'awk', 'wc', 'tput', 'git'):
            if n in omit:
                continue
            p = shutil.which(n)
            if p and not os.path.exists(os.path.join(b, n)):
                os.symlink(p, os.path.join(b, n))
        return b

    def cmds(self, sub=True):
        out = {'statusLine': {'type': 'command',
                              'command': f'bash {self.dest}/statusline-command.sh'}}
        if sub:
            out['subagentStatusLine'] = {'type': 'command',
                                         'command': f'bash {self.dest}/subagent-statusline.sh'}
        return out

    def test_install_reports_both_keys_and_check_passes(self):
        r = subprocess.run(['bash', os.path.join(os.path.basename(REPO), 'install.sh'), '--with-subagent'],
                           cwd=os.path.dirname(REPO), env=dict(self.env, CDPATH='.'),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('statusLine', r.stdout)
        self.assertIn('subagentStatusLine', r.stdout, '装面板脚本后必须提示第二个键')
        for f in ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py',
                  'subagent-statusline.sh'):
            self.assertTrue(os.path.isfile(os.path.join(self.dest, f)), f)
        r = self.run_sh('--check', settings=self.cmds())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('subagentStatusLine', r.stdout)

    def test_statusline_advice_tells_missing_from_foreign_command(self):
        """/statusline 会让模型另写一份状态栏脚本、可能覆盖刚装好的，不能建议运行它。没配置时指向
        --configure；已配置别的程序时照实说（--configure 不会改它），命令默认不显示。"""
        r = self.run_sh()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('尚未配置 statusLine。运行 bash install.sh --configure 自动写入（先备份）', r.stdout)
        by_hand, = (json.loads('{' + l + '}') for l in r.stdout.splitlines() if l.startswith('  "statusLine"'))
        self.assertEqual(self.run_sh('--configure').returncode, 0)
        self.assertEqual(json.loads(Path(self.dest, 'settings.json').read_text()), by_hand)
        Path(self.dest, 'settings.json').unlink()
        self.assertNotIn('/statusline ', r.stdout)
        other = {'statusLine': {'type': 'command', 'command': 'node /opt/other-bar.js'}}
        r = self.run_sh(settings=other)
        self.assertIn('statusLine 配置的是别的程序（未改动）', r.stdout)
        self.assertIn('要换成 cc-pills，请手工改成：', r.stdout)
        self.assertIn('"statusLine": {"type": "command"', r.stdout)
        for absent in ('尚未配置 statusLine', '--configure', '/statusline ', 'other-bar'):
            self.assertNotIn(absent, r.stdout)
        self.assertIn('node /opt/other-bar.js', self.run_sh('--verbose').stdout)

    def test_install_warns_when_all_hooks_are_disabled(self):
        """disableAllHooks 为 true 时装好、指对了也不会运行。"""
        r = self.run_sh(settings=dict(self.cmds(sub=False), disableAllHooks=True))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('statusLine 已指向它', r.stdout)
        self.assertIn('⚠ settings.json 里 disableAllHooks 为 true：Claude Code 不运行 statusLine', r.stdout)
        r = self.run_sh(settings=self.cmds(sub=False))
        self.assertIn('statusLine 已指向它', r.stdout)
        self.assertNotIn('disableAllHooks', r.stdout)

    def test_rollback_reports_the_panel_script_it_removes(self):
        self.assertEqual(self.run_sh().returncode, 0)
        self.assertEqual(self.run_sh('--with-subagent').returncode, 0)
        r = self.run_sh('--manage', 'rollback', 'main')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.dest, 'subagent-statusline.sh')))
        self.assertIn('  已删除 subagent-statusline.sh（上一组安装里没有它）', r.stdout)
        self.assertIn('settings.json 的 subagentStatusLine 若仍指向它，请删掉该键', r.stdout)

    def test_configure_only_merges_missing_key_with_private_backup(self):
        before = {'env': {'HELLO': 'world'}, 'permissions': {'allow': []}}
        settings = Path(self.dest) / 'settings.json'
        r = self.run_sh('--manage', 'install', 'main', '--configure', settings=before)
        self.assertEqual(r.returncode, 0, r.stderr)
        config = json.loads(settings.read_text())
        self.assertEqual(config.pop('statusLine'), {
            'type': 'command', 'command': 'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"',
            'refreshInterval': 2})
        self.assertEqual(config, before)
        backup, = Path(self.dest).glob('settings.json.bak.*')
        self.assertEqual(json.loads(backup.read_text()), before)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.run_sh('--check').returncode, 0)
        other = {'statusLine': {'type': 'command', 'command': 'unrelated'}}
        r = self.run_sh('--configure', settings=other)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('先从 settings.json 删掉 statusLine，再运行一次', r.stderr)
        self.assertEqual(json.loads(settings.read_text()), other)
        self.assertNotEqual(self.run_sh('--configure', '--check').returncode, 0)

    def test_configure_leaves_a_setting_that_already_points_here(self):
        """README 的安装命令带 --configure：自己写过 statusLine、写法不同但指向安装副本的，重跑时照常
        安装，设置一个字节不动（链接也不拒绝，反正不写）。"""
        real = Path(self.d, 'dotfiles.json')
        settings = Path(self.dest, 'settings.json')
        real.write_text(json.dumps(self.cmds(sub=False)))
        before = real.read_bytes()
        for link in (False, True):
            with self.subTest(link=link):
                shutil.rmtree(self.dest)
                os.makedirs(self.dest)
                settings.symlink_to(real) if link else settings.write_bytes(before)
                r = self.run_sh('--configure')
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(settings.read_bytes(), before)
                self.assertEqual(settings.is_symlink(), link)
                self.assertEqual(list(Path(self.dest).glob('settings.json.bak.*')), [])
                self.assertEqual(self.run_sh('--check').returncode, 0)

    def test_configure_tells_what_to_do_next(self):
        """刚写进 statusLine 的那一次说明还要做什么；更新或只装脚本时不重复。"""
        r = self.run_sh('--configure')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('重启 Claude Code', r.stdout)
        self.assertIn('Use built-in Powerline glyphs', r.stdout)
        self.assertIn('Nerd Font', r.stdout)
        self.assertIn(f'glyphs = ascii 写进 {self.cfg}/claude-statusline.conf', r.stdout)
        for args in ((), ('--configure',)):
            with self.subTest(args=args):
                r = self.run_sh(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn('重启 Claude Code', r.stdout)

    def test_repair_of_modern_missing_history_does_not_create_broken_rollback(self):
        self.assertEqual(self.run_sh('--configure').returncode, 0)
        history = Path(self.dest, 'statusline-history.py')
        renderer = Path(self.dest, 'statusline-command.sh')
        for unreleased in (False, True):
            with self.subTest(unreleased=unreleased):
                if unreleased:
                    # 1.5.0 的开发版已引用 helper，但还没改 1.4.1 的 VERSION。
                    renderer.write_text(re.sub(r'^VERSION=\d+\.\d+\.\d+', 'VERSION=1.4.1',
                                               renderer.read_text(), count=1, flags=re.M))
                history.unlink()
                self.assertEqual(self.run_sh('--manage', 'update', 'main').returncode, 0)
                self.assertEqual(self.run_sh('--check').returncode, 0)
                r = self.run_sh('--manage', 'rollback', 'main')
                self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue(history.is_file())
                self.assertEqual(self.run_sh('--check').returncode, 0)

    def test_rollback_refuses_incomplete_snapshot_created_before_the_fix(self):
        self.assertEqual(self.run_sh('--configure').returncode, 0)
        dest = Path(self.dest)
        renderer = dest / 'statusline-command.sh'
        with renderer.open('a') as out:
            out.write('# Previous copy\n')
        self.assertEqual(self.run_sh('--manage', 'update', 'main').returncode, 0)
        manifest = dest / '.cc-pills-previous.json'
        snapshot = json.loads(manifest.read_text())
        # 模拟旧安装器写出的 manifest：三个 CORE 摘要都对，实际少了运行时必需的第四件。
        snapshot['previous'].pop('statusline-history.py')
        snapshot['checksums'].pop('statusline-history.py')
        manifest.write_text(json.dumps(snapshot))
        r = self.run_sh('--manage', 'rollback', 'main')
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.run_sh('--check').returncode, 0)

    def test_rollback_refuses_snapshot_that_fails_its_checksum(self):
        """快照里某个脚本的内容与记录的摘要不符：拒绝回滚，已装的文件不动。"""
        import base64

        self.assertEqual(self.run_sh().returncode, 0)
        dest = Path(self.dest)
        with (dest / 'statusline-command.sh').open('a') as out:
            out.write('# Previous copy\n')
        self.assertEqual(self.run_sh().returncode, 0)
        manifest = dest / '.cc-pills-previous.json'
        snapshot = json.loads(manifest.read_text())
        snapshot['previous']['statusline-tokens.py'] = base64.b64encode(b'# tampered\n').decode('ascii')
        manifest.write_text(json.dumps(snapshot))
        before = {f.name: f.read_bytes() for f in dest.iterdir()}
        r = self.run_sh('--manage', 'rollback', 'main')
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('快照校验失败', r.stdout + r.stderr)
        self.assertEqual({f.name: f.read_bytes() for f in dest.iterdir()}, before)

    def test_uninstall_and_same_version_reinstall_cannot_revive_old_snapshot(self):
        self.assertEqual(self.run_sh('--configure').returncode, 0)
        with Path(self.dest, 'statusline-command.sh').open('a') as out:
            out.write('# Preserve this copy in the user backup\n')
        self.assertEqual(self.run_sh('--manage', 'update', 'main').returncode, 0)
        backup, = Path(self.dest).glob('statusline-command.sh.bak.*')
        original = backup.read_bytes()
        self.assertEqual(self.run_sh('--uninstall').returncode, 0)
        self.assertEqual(self.run_sh('--configure').returncode, 0)
        self.assertEqual(self.run_sh('--check').returncode, 0)
        r = self.run_sh('--manage', 'rollback', 'main')
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.run_sh('--check').returncode, 0)
        self.assertEqual(backup.read_bytes(), original)

    def test_main_snapshot_supports_old_three_file_set_and_rejects_drift(self):
        dest = Path(self.dest)
        old = '#!/usr/bin/env bash\nVERSION=1.4.1\n'
        (dest / 'statusline-command.sh').write_text(old)
        for name in ('statusline-tokens.py', 'statusline-theme.py'):
            (dest / name).write_text('# previous ' + name)
        self.assertEqual(self.run_sh('--configure').returncode, 0)
        settings = (dest / 'settings.json').read_bytes()
        self.assertEqual(self.run_sh().returncode, 0)
        rollback = ('--manage', 'rollback', 'main')
        r = self.run_sh(*rollback)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('  已删除 statusline-history.py（上一组安装里没有它）', r.stdout)
        self.assertNotIn('subagentStatusLine', r.stdout)
        self.assertEqual((dest / 'statusline-command.sh').read_text(), old)
        self.assertFalse((dest / 'statusline-history.py').exists())
        self.assertEqual((dest / 'settings.json').read_bytes(), settings)
        self.assertEqual(self.run_sh(*rollback).returncode, 0)
        self.assertEqual(self.run_sh('--check').returncode, 0)
        (dest / 'statusline-tokens.py').write_text('manual change')
        self.assertNotEqual(self.run_sh(*rollback).returncode, 0)
        self.assertEqual((dest / 'statusline-tokens.py').read_text(), 'manual change')

    def test_plugin_failure_does_not_undo_successful_main_install(self):
        env = dict(self.env, PATH=self.minimal_path())
        r = self.run_sh('--manage', 'install', 'both', env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('主栏成功', r.stdout)
        self.assertIn('AgentRow', r.stderr)
        self.assertTrue((Path(self.dest) / 'statusline-history.py').exists())

    def load_manage(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ccpills_manage', os.path.join(REPO, 'tools', 'manage.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.DEST = Path(self.dest)
        return module

    def test_manage_refuses_plugin_while_bash_panel_is_active(self):
        """旧 bash 面板与 AgentRow 二选一：脚本或 subagentStatusLine 还在时不安装/更新插件。"""
        manage = self.load_manage()
        calls = []
        manage.cli = lambda *args: calls.append(args) or ('2.1.346 (Claude Code)' if args[0] == '--version' else '[]')
        for action in ('install', 'update', 'rollback'):
            with self.subTest(action=action):
                (Path(self.dest) / 'subagent-statusline.sh').write_text('#!/bin/sh\n')
                with self.assertRaises(ValueError) as error:
                    manage.plugin(action)
                self.assertIn('旧 bash 面板', str(error.exception))
                os.remove(os.path.join(self.dest, 'subagent-statusline.sh'))
                Path(self.dest, 'settings.json').write_text(json.dumps(self.cmds(sub=True)))
                with self.assertRaises(ValueError) as error:
                    manage.plugin(action)
                self.assertIn('subagentStatusLine', str(error.exception))
                os.remove(os.path.join(self.dest, 'settings.json'))
        self.assertEqual([c for c in calls if len(c) > 1 and c[:2] == ('plugin', 'install')], [])
        self.assertEqual([c for c in calls if len(c) > 1 and c[:2] == ('plugin', 'update')], [])

    def test_manage_settings_directory_reports_clean_error(self):
        os.makedirs(os.path.join(self.dest, 'settings.json'))
        manage = self.load_manage()
        manage.cli = lambda *args: '2.1.346 (Claude Code)'
        with self.assertRaises(ValueError) as error:
            manage.plugin('install')
        self.assertIn('settings.json 不是普通文件', str(error.exception))
        self.assertNotIn('Errno', str(error.exception))

    def test_manage_settings_fifo_does_not_block(self):
        """settings.json 是 FIFO 时 manage 不能阻塞在读取上（O_NONBLOCK + 普通文件检查）。"""
        os.mkfifo(os.path.join(self.dest, 'settings.json'))
        script = (
            'import importlib.util, pathlib\n'
            f'spec = importlib.util.spec_from_file_location("m", {os.path.join(REPO, "tools", "manage.py")!r})\n'
            'm = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n'
            f'm.DEST = pathlib.Path({self.dest!r})\n'
            'm.cli = lambda *a: "2.1.346 (Claude Code)"\n'
            'try:\n    m.plugin("install")\nexcept ValueError as e:\n    print(e)\n'
        )
        r = subprocess.run(['python3', '-I', '-c', script], capture_output=True, text=True, timeout=10)
        self.assertIn('settings.json 不是普通文件', r.stdout)

    def test_manage_refuses_unverified_cli_and_foreign_marketplace(self):
        """CLI 版本没验证过，或已有的同名市场不归本工具管（来源不是目录、目录不是自己那个）：
        拒绝，不建插件快照目录，也不调 install / update。"""
        manage = self.load_manage()
        for label, release, markets, message in (
                ('CLI 版本不在名单', '9.9.9', [], 'Claude Code 9.9.9 未通过本地市场切换验证'),
                ('同名市场来自 github', '2.1.346', [{'name': 'cc-pills', 'source': 'github'}], '同名市场'),
                ('同名市场是别的目录', '2.1.346',
                 [{'name': 'cc-pills', 'source': 'directory', 'path': self.cfg}], '同名市场')):
            with self.subTest(label):
                calls = []

                def cli(*args):
                    calls.append(args)
                    if args[0] == '--version':
                        return release + ' (Claude Code)'
                    return json.dumps(markets if args[:3] == ('plugin', 'marketplace', 'list') else [])

                manage.cli = cli
                with self.assertRaisesRegex(ValueError, message):
                    manage.plugin('install')
                self.assertFalse([c for c in calls if c[:2] in (('plugin', 'install'), ('plugin', 'update'))])
                self.assertEqual(os.listdir(self.dest), [])

    def test_manage_restores_old_plugin_when_update_fails_verification(self):
        """更新后核验不过：市场目录换回旧版，让 CLI 再更新一次回到旧版，然后报错；
        上一版快照 previous 不动。"""
        manage = self.load_manage()
        root = Path(self.dest) / '.cc-pills-agent-row'
        root.mkdir(mode=0o700)
        manage.REPO = Path(self.d) / 'newrepo'
        market, previous = root / 'market', root / 'previous'
        manifest = 'mods/agent-row/.claude-plugin/plugin.json'
        for folder, release in ((manage.REPO, '2.0.0'), (market, '1.0.0'), (previous, '0.9.0')):
            (folder / '.claude-plugin').mkdir(parents=True)
            (folder / manifest).parent.mkdir(parents=True)
            (folder / manifest).write_text(json.dumps({'name': 'cc-pills-agent-row', 'version': release}))
        updates = []                              # 每次 update 时市场目录里的版本

        def cli(*args):
            if args[0] == '--version':
                return '2.1.346 (Claude Code)'
            if args[:3] == ('plugin', 'marketplace', 'list'):
                return json.dumps([{'name': 'cc-pills', 'source': 'directory', 'path': str(market)}])
            if args[:2] == ('plugin', 'update'):
                updates.append(json.loads((market / manifest).read_text())['version'])
                return ''
            # CLI 一直报旧版：更新到 2.0.0 之后的核验过不了
            return json.dumps([{'id': manage.ID, 'scope': 'user', 'version': '1.0.0', 'enabled': True}])

        manage.cli = cli
        with self.assertRaisesRegex(ValueError, '未通过核验'):
            manage.plugin('update')
        self.assertEqual(updates, ['2.0.0', '1.0.0'])
        for folder, release in ((market, '1.0.0'), (previous, '0.9.0')):
            self.assertEqual(json.loads((folder / manifest).read_text())['version'], release, folder.name)
        self.assertEqual(sorted(os.listdir(root)), ['market', 'previous'])

    def test_installer_lists_and_verified_cli_versions_agree(self):
        """安装文件名单三处、插件管理版本白名单与 CI 作业两处必须同步，缺一处就会漏装或错配。"""
        import runpy

        files = re.search(r'^FILES=\(([^)]*)\)', Path(REPO, 'install.sh').read_text(), re.M).group(1).split()
        lib = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))
        doctor = Path(REPO, 'tools/doctor/install.sh').read_text()
        loop = re.search(r'^for f in ([^;]+); do', doctor, re.M).group(1).split()
        self.assertEqual(set(lib['SCRIPTS']), set(loop))
        self.assertEqual(set(files) | {'subagent-statusline.sh'}, set(lib['SCRIPTS']))
        self.assertEqual(set(lib['CORE']), set(files) - {'statusline-history.py'})
        manage = Path(REPO, 'tools/manage.py').read_text()
        verified = set(re.findall(r"'([^']+)'", re.search(r'^VERIFIED = \{([^}]*)\}', manage, re.M).group(1)))
        workflow = Path(REPO, '.github/workflows/tests.yml').read_text()
        clis = set(re.findall(r"'([^']+)'", re.search(r'claude: \[([^\]]*)\]', workflow).group(1)))
        self.assertEqual(verified, set(re.findall(r"matrix\.claude == '([^']+)'", workflow)))
        self.assertTrue(verified <= clis)

    def test_check_flags_dangling_subagent_key(self):
        self.run_sh('--with-subagent')
        s = self.cmds()
        s['subagentStatusLine']['command'] = 'bash /nonexistent/subagent-statusline.sh'
        r = self.run_sh('--check', settings=s)
        self.assertEqual(r.returncode, 1)
        self.assertIn('subagentStatusLine', r.stdout)

    def test_check_flags_missing_key_when_panel_installed(self):
        self.run_sh('--with-subagent')
        r = self.run_sh('--check', settings=self.cmds(sub=False))
        self.assertEqual(r.returncode, 1)
        self.assertIn('subagentStatusLine', r.stdout)

    def test_uninstall_warns_but_keeps_settings(self):
        self.run_sh('--with-subagent')
        s = self.cmds()
        self.run_sh('--check', settings=s)
        with open(os.path.join(self.dest, 'settings.json')) as f:
            before = f.read()
        r = self.run_sh('--uninstall')
        self.assertEqual(r.returncode, 0, r.stderr)
        for f in ('statusline-command.sh', 'subagent-statusline.sh'):
            self.assertFalse(os.path.exists(os.path.join(self.dest, f)))
        self.assertIn('仍指向已删除', r.stderr, '卸载后要提示悬空的 settings 键')
        with open(os.path.join(self.dest, 'settings.json')) as f:
            self.assertEqual(f.read(), before, '卸载不应改写用户 settings')

    def test_uninstall_warns_for_official_command_form(self):
        """README 建议的 ${CLAUDE_CONFIG_DIR:-$HOME/.claude}/... 写法也要被识别。"""
        self.run_sh('--with-subagent')
        s = {'statusLine': {'type': 'command',
                            'command': 'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"'},
             'subagentStatusLine': {'type': 'command',
                                    'command': 'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh"'}}
        r = self.run_sh('--check', settings=s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_sh('--uninstall')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('仍指向已删除', r.stderr)

    def test_help_includes_full_header(self):
        r = self.run_sh('--help')
        self.assertEqual(r.returncode, 0)
        for s in ('--with-subagent', '--with-conf', '--check', '--uninstall', '<文件名>.bak.<时间戳>'):
            self.assertIn(s, r.stdout)
        self.assertNotIn('set -u', r.stdout)

    def test_check_accepts_home_shortcuts(self):
        """$HOME/.claude/... 与 ~/.claude/... 在默认 DEST 下是等价写法，不能误判。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh('--with-subagent', env=env).returncode, 0)
        s = {'statusLine': {'type': 'command',
                            'command': 'bash "$HOME/.claude/statusline-command.sh"'},
             'subagentStatusLine': {'type': 'command',
                                    'command': 'bash ~/.claude/subagent-statusline.sh'}}
        r = self.run_sh('--check', settings=s, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_config_dir_without_default_needs_a_value(self):
        dest = os.path.join(self.d, '.claude')
        for value in (None, '', dest):
            env = dict(self.env)
            if value is None:
                del env['CLAUDE_CONFIG_DIR']
            else:
                env['CLAUDE_CONFIG_DIR'] = value
            for prefix in ('$CLAUDE_CONFIG_DIR', '${CLAUDE_CONFIG_DIR}'):
                cmd = f'bash "{prefix}/statusline-command.sh"'
                self.assertEqual(self.points_to(cmd, dest, env=env), 0 if value else 2, cmd)

    def test_double_quoted_tilde_is_not_expanded(self):
        """双引号里的 ~ 不展开（/bin/bash 3.2 与 bash 5 实测都是 No such file）：
        bash "~/.claude/…" 与 CLAUDE_CONFIG_DIR 未设时的 bash "${CLAUDE_CONFIG_DIR:-~/.claude}/…"
        跑的不是安装副本，只能算「路径不明」（rc=2），不能判成指向。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d)
        env.pop('CLAUDE_CONFIG_DIR', None)          # 未设：默认值 ~ 才是实际执行的那一段
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        for cmd in ('bash "~/.claude/statusline-command.sh"',
                    'bash "${CLAUDE_CONFIG_DIR:-~/.claude}/statusline-command.sh"'):
            self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
        # 对照：$HOME 写法在双引号里照常展开，仍算指向
        self.assertEqual(self.points_to('bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"',
                                        home_dest, env=env), 0)

    def points_to(self, cmd, dest, env=None, shell='bash'):
        r = subprocess.run([shell, '-c', '. "$1"; points_to "$2" statusline-command.sh "$3"; echo $?',
                            '_', os.path.join(REPO, 'tools', 'lib', 'points_to.sh'), cmd, dest],
                           capture_output=True, text=True, env=env or self.env, timeout=30)
        return int(r.stdout)

    def test_dash_probe_never_runs_a_program_from_settings(self):
        dash = os.path.join(self.d, 'dash')
        marker = os.path.join(self.d, 'ran')
        with open(dash, 'w') as f:
            f.write('#!/bin/sh\n: > "$HOME/ran"\n')
        os.chmod(dash, 0o755)
        sh = os.path.join(self.d, 'sh')
        os.symlink(dash, sh)
        for program in (dash, sh):
            for option in ('-p', '-o pipefail', '-o privileged'):
                cmd = f"{program} {option} -c '$CLAUDE_CONFIG_DIR/statusline-command.sh'"
                status = self.points_to(cmd, self.dest)
                self.assertFalse(os.path.exists(marker), cmd)
                self.assertEqual(status, 2, cmd)

    def test_check_requires_script_in_executable_position(self):
        self.assertEqual(self.run_sh().returncode, 0)
        script = self.dest + '/statusline-command.sh'
        for cmd in (f'echo {script}', f'printf "%s" {script}', f'true # {script}',
                    f'echo bash -c "{script}"', f"bash -c 'echo {script}'",
                    f'bash /tmp/other {script}', f'bash -n {script}', f'bash -s {script}',
                    f'tool --file {script}', f'P={script} echo ok', f'cat {script}'):
            with self.subTest(command=cmd):
                result = self.run_sh('--check', settings={'statusLine': {'type': 'command', 'command': cmd}})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('无法确认', result.stdout)
        for cmd in (f'exec bash "{script}"', f'bash -- {script}', f'env FOO=1 bash {script}'):
            self.assertEqual(self.points_to(cmd, self.dest), 0, cmd)

    def test_points_to_follows_symlinked_config_dir(self):
        """~/.claude 是符号链接、settings 写的是解析后的真实路径：命令执行的就是已安装的那一份，
        不能因为路径前缀对不上判成「路径不明」（doctor 会报 FAIL、--check rc=1）。"""
        real = os.path.join(self.d, 'dotfiles', 'claude')
        os.makedirs(real)
        os.symlink(real, os.path.join(self.d, '.claude'))
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=os.path.join(self.d, '.claude'))
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        cmd = f'bash {real}/statusline-command.sh'
        self.assertEqual(self.points_to(cmd, os.path.join(self.d, '.claude'), env=env), 0, cmd)
        s = {'statusLine': {'type': 'command', 'command': cmd}}
        r = self.run_sh('--check', settings=s, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_uninstall_warns_after_symlinked_dest_removal(self):
        """~/.claude 是符号链接、settings 写解析后的真实路径：安装时报「已指向它」，卸载删完
        文件后 -ef 就比不上，不能把同一条命令改报成「路径不是安装副本」——判定要用删除前的
        结果（否则前后矛盾，用户会以为配置指向了别处）。"""
        real = os.path.join(self.d, 'dotfiles', 'claude')
        os.makedirs(real)
        os.symlink(real, os.path.join(self.d, '.claude'))
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=os.path.join(self.d, '.claude'))
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        s = {'statusLine': {'type': 'command',
                            'command': f'bash {real}/statusline-command.sh'}}
        r = self.run_sh('--check', settings=s, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_sh('--uninstall', env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('仍指向已删除', r.stderr)
        self.assertNotIn('路径不是安装副本', r.stderr)

    def test_points_to_accepts_home_with_trailing_slash(self):
        """HOME=$H/ 时 ~/.claude/… 与 $HOME/.claude/… 是同一个已安装副本：目录一侧归一化后
        两侧才比得上，否则 11-30 之前的 rc=0 会退回 rc=2。"""
        home = self.d + '/'
        env = dict(self.env, HOME=home)
        dest = home + '.claude'
        for cmd in ('bash ~/.claude/statusline-command.sh',
                    'bash $HOME/.claude/statusline-command.sh'):
            self.assertEqual(self.points_to(cmd, dest, env=env), 0, cmd)

    def test_points_to_follows_paths_with_spaces_and_quotes(self):
        """真实路径含空格 / 单引号时，引号段整段、反斜杠转义的空格都要按一个路径词比 inode：
        按空白与引号硬切会让这些等价写法退回 rc=2（doctor 误报 FAIL、--check rc=1）。"""
        # 1) ~/.claude 是符号链接，settings 写解析后的真实路径，目录名带空格
        real = os.path.join(self.d, 'real dot', 'claude')
        os.makedirs(real)
        os.symlink(real, os.path.join(self.d, '.claude'))
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=os.path.join(self.d, '.claude'))
        lnk = os.path.join(self.d, '.claude')
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        real_sh = os.path.join(real, 'statusline-command.sh')
        for cmd in (f'bash "{real_sh}"', f"bash '{real_sh}'",
                    'bash ' + real_sh.replace(' ', r'\ ')):
            self.assertEqual(self.points_to(cmd, lnk, env=env), 0, cmd)
        # 2) 非默认 DEST 带空格：命令用反斜杠转义
        cfgdir = os.path.join(self.d, 'cfg dir')
        os.makedirs(cfgdir)
        env2 = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=cfgdir)
        self.assertEqual(self.run_sh(env=env2).returncode, 0)
        cmd = 'bash ' + os.path.join(cfgdir, 'statusline-command.sh').replace(' ', r'\ ')
        self.assertEqual(self.points_to(cmd, cfgdir, env=env2), 0, cmd)
        # 3) 真实路径本身含单引号，只能写在双引号里
        apos = os.path.join(self.d, "it's claude")
        os.makedirs(apos)
        env3 = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=apos)
        self.assertEqual(self.run_sh(env=env3).returncode, 0)
        cmd = 'bash "%s"' % os.path.join(apos, 'statusline-command.sh')
        self.assertEqual(self.points_to(cmd, apos, env=env3), 0, cmd)

    def test_single_quoted_variable_forms_are_not_pointing(self):
        """单引号里的 $HOME / ~ / $CLAUDE_CONFIG_DIR 不会展开，命令跑的不是安装副本；
        引号里的字面绝对路径仍算。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        for cmd in ("bash '$HOME/.claude/statusline-command.sh'",
                    "bash '~/.claude/statusline-command.sh'",
                    "bash '$CLAUDE_CONFIG_DIR/statusline-command.sh'",
                    "bash '${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh'"):
            self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
        self.assertEqual(self.points_to(f"bash '{home_dest}/statusline-command.sh'",
                                        home_dest, env=env), 0)

    def test_points_to_unwraps_shell_dash_c(self):
        """settings 写成 <shell> -c '…' 包一层：内层 shell 会展开单引号里的 $HOME / ~，命令
        能跑，不能因为「单引号里不展开」判成路径不明（doctor 会报 FAIL）。内层当另一条命令
        再判；sh|bash|zsh|dash 的 -c 与 -lc / -ic 这种合并短选项（末字母是 c）都算。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        for cmd in ("bash -c '$HOME/.claude/statusline-command.sh'",
                    "sh -c 'exec \"$HOME/.claude/statusline-command.sh\"'",
                    "bash -lc '~/.claude/statusline-command.sh'",
                    "zsh -ic '$HOME/.claude/statusline-command.sh'",
                    "dash -c '$HOME/.claude/statusline-command.sh'"):
            self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
        # 内层双引号里的 ~ 不展开，仍只是文件名 → rc=2
        self.assertEqual(self.points_to('bash -c \'"~/.claude/statusline-command.sh"\'',
                                        home_dest, env=env), 2)
        # 没有 -c：单引号里的 $HOME 不会展开，不能当成指向
        self.assertEqual(self.points_to("echo '$HOME/.claude/statusline-command.sh'",
                                        home_dest, env=env), 2)
        # 内层指向别处：只是同名文件，非 0
        self.assertNotEqual(self.points_to("bash -c '$HOME/other/statusline-command.sh'",
                                           home_dest, env=env), 0)

    def test_points_to_unwraps_shell_paths_env_and_option_forms(self):
        """-c 的 shell 不止裸名：按 basename 认 /bin/bash、/usr/local/bin/zsh，env 后面（可跟
        VAR=值 赋值词）的 shell 也认；合并短选项只要含 c（-ce / -ec）、-o / +O 的参数词与
        -- 长选项都不能挡住后面的 -c。不是 shell 的程序（/bin/echo）带 -c 不能误判；-c 之后
        紧跟的词不是单引号参数时，它就是命令串本身。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        inner = '$HOME/.claude/statusline-command.sh'
        for cmd in (f"/bin/bash -c '{inner}'",
                    f"/bin/sh -c '{inner}'",
                    f"/usr/local/bin/zsh -c '{inner}'",
                    f"bash -o pipefail -c '{inner}'",
                    f"bash +O extglob -c '{inner}'",
                    f"bash -ce '{inner}'",
                    f"bash -ec '{inner}'",
                    f"bash --norc -c '{inner}'",
                    f"/usr/bin/env bash -c '{inner}'",
                    f"/usr/bin/env VAR=1 bash -c '{inner}'"):
            self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
        # 不是 shell 的程序：-c 后面的单引号内容不是由 shell 展开的新命令
        self.assertNotEqual(self.points_to(f"/bin/echo -c '{inner}'", home_dest, env=env), 0)
        # -c 的下一个词不是单引号参数时，它就是命令串本身（这里的 --norc 是 -c 的参数，
        # 后面的引号只是位置参数），不能继续把 --norc 当「跳过不清零」的长选项
        self.assertEqual(self.points_to(f"bash -c --norc '{inner}'", home_dest, env=env), 2)
        self.assertEqual(self.points_to(f"bash -c -o pipefail '{inner}'", home_dest, env=env), 2)

    def run_real(self, cmd, env):
        """用真实的 sh -c 跑一遍命令：已安装的脚本换成只打印 RAN 的假脚本，返回是否真的跑到了它。
        points_to 认不认一种写法，以 shell 实际执不执行为准（12-10 用户裁定逐种用它实跑确认）。"""
        fake = os.path.join(self.d, '.claude', 'statusline-command.sh')
        with open(fake, 'w') as f:
            f.write('#!/bin/sh\necho RAN\n')
        os.chmod(fake, 0o755)
        with open(os.path.join(self.d, 'rc.sh'), 'w') as f:
            f.write('echo RCFILE\n')
        r = subprocess.run(['/bin/sh', '-c', cmd], capture_output=True, text=True, env=env,
                           cwd=self.d, timeout=20)
        return r.stdout.split() == ['RAN']

    def forms_12_10(self):
        """12-10 裁定的写法清单：(home_dest, env, yes, no_real, no_guess)。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        sc = '$HOME/.claude/statusline-command.sh'
        tl = '~/.claude/statusline-command.sh'
        rc = os.path.join(self.d, 'rc.sh')
        yes = (f"bash -eo pipefail -c '{sc}'",
               f"bash -euo pipefail -c '{sc}'",
               f"bash -co pipefail '{sc}'",
               f"bash -c -- '{sc}'",
               f'bash -c "{sc}"',
               'bash -c "~/.claude/statusline-command.sh"',
               f"bash --rcfile {rc} -c '{sc}'",
               f"bash --init-file {rc} -c '{sc}'",
               f'bash --rcfile {rc} -c "{sc}"',
               # 双引号配 ~：旧实现（只认单引号）一律判成路径不明，只有新路径才会走到这里
               f'bash --rcfile {rc} -c "{tl}"',
               f'bash --init-file {rc} -c "{tl}"',
               f'bash -eo pipefail -c "{tl}"',
               f'bash -euo pipefail -c "{tl}"',
               f'bash -co pipefail "{tl}"',
               f'bash -c -- "{tl}"')
        # 相近但不该算为「明确指向」的写法，shell 实跑也确实执行不到安装副本
        no_real = (f"bash -e --rcfile {rc} -c '{sc}'",    # 长选项必须在短选项前：bash 报 invalid option
                   f"bash --rcfile={rc} -c '{sc}'",       # bash 不认 --rcfile=文件
                   f"bash -- -c '{sc}'",                  # -- 之后是脚本路径，-c 只是个文件名
                   'bash -c "\\"~/.claude/statusline-command.sh\\""',   # 内层双引号里 ~ 不展开
                   'bash -c "~/other/statusline-command.sh"')
        # 不明确，保守按「路径不明」报（含反斜杠 / 反引号的双引号参数不猜；zsh 的 --rcfile 不认；
        # 不是 shell 的程序；-c 的下一个词是命令串本身）
        no_guess = (f"zsh --rcfile {rc} -c '{sc}'",
                    f"bash -c -o pipefail '{sc}'",
                    'bash -c "`~/.claude/statusline-command.sh`"',
                    f"echo -c '{sc}'",
                    f"echo -c '~/.claude/statusline-command.sh'",
                    # 双引号参数里含反斜杠 / 反引号 / $(：外层 shell 怎么展开说不准，不猜（实跑其实会执行）
                    'bash -c "~/.claude/statusline-command.sh; echo \\$HOME"',
                    'bash -c "~/.claude/statusline-command.sh; echo `true`"',
                    'bash -c "~/.claude/statusline-command.sh; echo $(true)"')
        return home_dest, env, yes, no_real, no_guess

    def test_points_to_dash_c_12_10_forms(self):
        """12-10 用户裁定（改写 12-01「-c 只认单引号」）：下列写法 shell 实际会执行到安装副本，
        points_to 必须认；每一条在「相近但不该算」的写法旁成对给出，两边都用真实 sh -c 实跑对照。"""
        home_dest, env, yes, no_real, no_guess = self.forms_12_10()
        for cmd in yes:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.run_real(cmd, env), f'shell 实际没有执行到安装副本：{cmd}')
        for cmd in no_real + no_guess:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
        for cmd in no_real:
            with self.subTest(cmd=cmd, real=True):
                self.assertFalse(self.run_real(cmd, env), f'shell 居然执行到了：{cmd}')

    def test_points_to_dash_c_12_10_forms_under_system_bash(self):
        """同一批写法在 macOS 自带的 /bin/bash 3.2 下结论相同（PATH 上的 bash 通常是 5.x，
        两边行为要一致）。没有 /bin/bash 或不是 3.x 时走 need_system_bash。"""
        self.need_bash_3()
        home_dest, env, yes, no_real, no_guess = self.forms_12_10()
        for cmd in yes:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env, shell='/bin/bash'), 0, cmd)
        for cmd in no_real + no_guess:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env, shell='/bin/bash'), 2, cmd)

    def need_bash_3(self):
        if not os.path.exists('/bin/bash'):
            need_system_bash(self, '没有 /bin/bash')
        ver = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        if ver != '3':
            need_system_bash(self, f'/bin/bash 主版本是 {ver}，不是 3.x')

    def test_points_to_config_dir_default_value_forms(self):
        """${CLAUDE_CONFIG_DIR:-"$HOME/.claude"}（默认值带双引号）与 ${CLAUDE_CONFIG_DIR-$HOME/.claude}
        （无冒号：变量已设为空时展开成空串，跑的是 /<脚本名>）。变量未设 / 已设非空 / 已设为空三种环境
        逐一对照，期望值取自真实 shell 的执行结果。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        base = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=base).returncode, 0)
        sc = 'statusline-command.sh'
        # (命令, {环境: 是否指向})
        cases = (('bash "${CLAUDE_CONFIG_DIR:-"$HOME/.claude"}/' + sc + '"', (1, 1, 1)),
                 ('bash ${CLAUDE_CONFIG_DIR:-"$HOME/.claude"}/' + sc, (1, 1, 1)),
                 ('bash ${CLAUDE_CONFIG_DIR-$HOME/.claude}/' + sc, (1, 1, 0)),
                 ('bash "${CLAUDE_CONFIG_DIR-$HOME/.claude}/' + sc + '"', (1, 1, 0)),
                 ('bash ${CLAUDE_CONFIG_DIR-"$HOME/.claude"}/' + sc, (1, 1, 0)),
                 ('bash ${CLAUDE_CONFIG_DIR-${HOME}/.claude}/' + sc, (1, 1, 0)),
                 # 默认值指向别处：变量未设时跑的是别处的脚本
                 ('bash ${CLAUDE_CONFIG_DIR-$HOME/other}/' + sc, (0, 0, 0)),
                 ('bash ${CLAUDE_CONFIG_DIR:-"$HOME/other"}/' + sc, (0, 0, 0)))
        for cmd, wants in cases:
            for name, want in zip(('未设', '非空', '为空'), wants):
                env = dict(base)
                if name == '未设':
                    del env['CLAUDE_CONFIG_DIR']
                elif name == '为空':
                    env['CLAUDE_CONFIG_DIR'] = ''
                with self.subTest(cmd=cmd, var=name):
                    got = self.points_to(cmd, home_dest, env=env)
                    self.assertEqual(got == 0, bool(want), f'{cmd} / 变量{name} → rc={got}')
                    if want and 'other' not in cmd:
                        self.assertTrue(self.run_real(cmd, env), f'shell 没执行到：{cmd}')
                    if not want and 'other' not in cmd:
                        self.assertFalse(self.run_real(cmd, env), f'shell 居然执行到了：{cmd}')

    def test_points_to_cpu_time_is_flat_when_name_is_at_the_tail(self):
        """长命令的耗时不能随脚本名的位置、也不能随词数平方增长（12-10）。/bin/bash 3.2 上这些写法
        原先是平方 / 立方级：strip_dirty 与 has_path_tok 的 ${rest%%"$2"*}（尾部 20000 字符 1.4 s CPU，
        头部 0.09 s）、case 里的 *-*c*[引号]*（`/a/<脚本名> ` 重复 800 次 11 s）、norm_path_cmd 的
        ${c//'/…}（4000 个 'a b' 词后接 -c：十几秒）。三种形态各自与「脚本名在头部」的对照比：
        用子进程 CPU 时间（getrusage 差值）的相对比值断言，不看墙钟绝对值，慢机器也不误报。"""
        if not os.path.exists('/bin/bash'):
            need_system_bash(self, '没有 /bin/bash')
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        sc = 'statusline-command.sh'
        lib = os.path.join(REPO, 'tools', 'lib', 'points_to.sh')
        import resource

        def cpu(cmd):
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            r = subprocess.run(['/bin/bash', '-c', '. "$1"; points_to "$2" statusline-command.sh "$3"; echo $?',
                                '_', lib, cmd, home_dest], capture_output=True, text=True, env=env, timeout=120)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            return (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime), int(r.stdout)

        cpu('bash x')                                     # 预热
        # 基准：20000 字符、脚本名在头部（线性，≈ bash 启动 + 一趟扫描）。取三次里最小的一次，
        # 单次采样碰上调度抖动会让上限忽松忽紧
        samples = [cpu(f'bash ~/.claude/{sc} FOO=' + 'x' * 20000) for _ in range(3)]
        self.assertEqual({rc for _, rc in samples}, {0})
        base = max(min(t for t, _ in samples), 0.04)
        shapes = (('长词在后、脚本名在尾部', 'FOO=' + 'x' * 20000 + f' bash ~/.claude/{sc}', 0, 5),
                  ('带空格的路径词 ×800', f'/a/{sc} ' * 800, 2, 25),
                  ('4000 个引号词后接 -c', "'a b' " * 4000 + f"-c '~/.claude/{sc}'", 2, 40),
                  # 引号后紧跟 /：norm_path_cmd 里 ${c//'/…} 有命中时，引号越多越慢
                  ('4000 个引号词后接 -c \'/…\'', "'a b' " * 4000 + f"-c '/x/{sc}'", 2, 40),
                  # 左边界不成立的长串：has_path_tok 逐处截取要反复量剩余串。旧上限 3 倍只比实测的
                  # 1.9–2.2 倍宽一点；平方级退化是十几倍，放到 6 倍既不误报也抓得住
                  ('脚本路径前黏着 20000 个字符', 'x' * 20000 + f'{home_dest}/{sc} yyyyyyyyyy', 2, 6),
                  ('脚本名后缀不干净 ×800', f'/a/{sc}.bak ' * 800, 1, 25),
                  # 第一个引号在 40000 字符之后：${1#*[引号]} 在 3.2 上要 7 分钟，${1%%[引号]*} 不受影响
                  ('第一个引号在 20000 个字符之后', 'x' * 20000 + f" '/x/{sc}' " + 'y' * 20000, 2, 6))
        for name, cmd, want_rc, factor in shapes:
            with self.subTest(shape=name):
                t, rc = cpu(cmd)
                self.assertEqual(rc, want_rc, name)
                # 线性实现下约是基准的 1–16 倍；平方 / 立方级的旧实现是几十到几百倍
                self.assertLess(t, base * factor, f'{name}：{t:.2f}s CPU，基准 {base:.2f}s，上限 {factor} 倍')

    def test_points_to_cpu_is_linear_on_backslash_escapes_in_double_quotes(self):
        """双引号段里大量 \\" 转义（12-11 复审）：dash_c_inner 每个转义都往越来越长的词上追加四次，
        耗时随段长平方增长（/bin/bash 3.2 上 20000 个约 3 s）。现在段内容先攒在一窗大小的缓冲里。
        转义数放大 8 倍，线性实现的 CPU 约 8 倍，旧实现 18 倍以上；上限给 13 倍。ef_word_match 同类但
        轻得多（20000 个时约 12 倍），这里分不开，没有改。"""
        if not os.path.exists('/bin/bash'):
            need_system_bash(self, '没有 /bin/bash')
        import resource
        lib = os.path.join(REPO, 'tools', 'lib', 'points_to.sh')

        def cpu(call, k):
            cmd = 'bash -c "' + '\\"' * k + '" /x/statusline-command.sh'
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            r = subprocess.run(['/bin/bash', '-c', '. "$1"; LC_ALL=C; ' + call + '; echo $?',
                                '_', lib, cmd, os.path.join(self.d, '.claude')],
                               capture_output=True, text=True, env=self.env, timeout=120)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            self.assertEqual(r.stdout.strip(), '1', r.stderr)
            return (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)

        for call in ('dash_c_inner "$2"',):
            with self.subTest(call=call):
                small = max(min(cpu(call, 2500) for _ in range(2)), 0.05)
                big = min(cpu(call, 20000) for _ in range(2))
                self.assertLess(big, small * 13, f'20000 个转义 {big:.2f}s CPU，2500 个 {small:.2f}s')

    def test_points_to_cpu_is_linear_on_quotes_after_dash_c_path(self):
        """-c 参数是无引号的路径、后面跟大量引号：耗时随引号数线性增长。`[[ $1 == *[引号]*"脚本名"* ]]`
        这类写法在 /bin/bash 3.2 上是平方级。数量放大 4 倍，线性约 4 倍，平方约 16 倍，上限 8 倍。
        空格分开的引号词会让切词提前结束，平方级的部分在这一形态里最显眼。"""
        if not os.path.exists('/bin/bash'):
            need_system_bash(self, '没有 /bin/bash')
        import resource
        lib = os.path.join(REPO, 'tools', 'lib', 'points_to.sh')

        def cpu(tail):
            cmd = 'bash -c /x/statusline-command.sh ' + tail
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            r = subprocess.run(['/bin/bash', '-c', '. "$1"; points_to "$2" statusline-command.sh "$3"; echo $?',
                                '_', lib, cmd, os.path.join(self.d, '.claude')],
                               capture_output=True, text=True, env=self.env, timeout=120)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            self.assertEqual(r.stdout.strip(), '2', r.stderr)
            return (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)

        for unit, k in (("'", 5000), ("'a b' ", 4000)):
            with self.subTest(unit=unit):
                small = max(min(cpu(unit * k) for _ in range(2)), 0.05)
                big = min(cpu(unit * k * 4) for _ in range(2))
                self.assertLess(big, small * 8, f'{unit!r}×{k * 4} {big:.2f}s CPU，×{k} {small:.2f}s')

    def test_norm_path_cmd_cpu_is_flat_on_quote_and_dot_runs(self):
        """norm_path_cmd 的跨窗 carry 不能无限增长（13 条终审发现的第 7 条）：窗尾连续的引号 / 点斜杠
        原先整串留给下一窗，20000 个 \' 在 3.2 下 CPU 101 s，\'/.\' ×5000 在 bash 5 下 6 s
        （整串替换只要 0.02 s）。只有窗边界两个字符会参与匹配，carry 截到 2 个字符。"""
        import resource
        lib = os.path.join(REPO, 'tools', 'lib', 'points_to.sh')

        def cpu(shell, cmd):
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            r = subprocess.run([shell, '-c', '. "$1"; norm_path_cmd "$2"; printf %s "${#NORM}"', '_', lib, cmd],
                               capture_output=True, text=True, env=self.env, timeout=60)
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            return (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime), r.stdout
        for sh in self.shells_for_window_tests():
            cpu(sh, 'x')
            base = max(min(cpu(sh, 'a' * 20000)[0] for _ in range(3)), 0.03)
            for name, cmd in (('20000 个单引号', "'" * 20000),
                              ("'/.' ×5000", "'/.'" * 5000),
                              ('"/. ×5000', '"/.' * 5000),
                              ('/. ×10000', '/.' * 10000),
                              ('// ×10000', '//' * 10000)):
                with self.subTest(shell=sh, shape=name):
                    t, out = cpu(sh, cmd)
                    self.assertEqual(out, str(len(self.ref_norm(cmd))), name)
                    self.assertLess(t, base * 30, f'{name}：{t:.2f}s CPU，基准 {base:.2f}s')

    def test_points_to_is_fast_on_long_commands(self):
        """20000 字符、大量空白 / 引号混合的命令：逐字符扫描在 /bin/bash 3.2 + UTF-8 下要十几秒
        （命令里没有脚本名时 doctor 也被拖到一分钟）。现在按片段跳读；timeout 给 10 s，
        避免慢机器误报，同时旧实现（>10 s）会被这条用例抓住。"""
        if not os.path.exists('/bin/bash'):
            need_system_bash(self, '没有 /bin/bash')
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)

        def long_cmd(head):
            parts = ('  ', 'word', ' "dq x"', " 'sq y'", r' esc\ ap', '\t')
            s = head
            i = 0
            while len(s) < 20000:
                s += parts[i % len(parts)]
                i += 1
            return s[:20000]

        # 不含脚本名 → rc=1；含脚本名但指向别处 → rc=2
        for cmd, want in ((long_cmd('bash /usr/local/bin/other-panel.sh '), 1),
                          (long_cmd('bash /elsewhere/statusline-command.sh '), 2)):
            self.assertGreaterEqual(len(cmd), 19000)
            r = subprocess.run(
                ['/bin/bash', '-c', '. "$1"; points_to "$2" statusline-command.sh "$3"; echo $?',
                 '_', os.path.join(REPO, 'tools', 'lib', 'points_to.sh'), cmd, home_dest],
                capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(int(r.stdout), want, r.stderr)

    def test_inode_match_can_finish_in_the_next_window(self):
        dest = os.path.join(self.d, 'installed')
        alternate = os.path.join(self.d, 'alias')
        os.mkdir(dest)
        os.symlink(dest, alternate)
        script = 'statusline-command.sh'
        with open(os.path.join(dest, script), 'w') as f:
            f.write('#!/bin/sh\n')
        # 最后一个 / 在窗口结尾，文件名和闭引号还在下一窗。
        path_prefix = 'bash "' + alternate + '/'
        cmd = ' ' * (512 - len(path_prefix)) + path_prefix + script + '" ' + 'x' * 800
        self.assertEqual(self.points_to(cmd, dest), 0)

    def real_shells(self, *names):
        return [n for n in names if shutil.which(n)]

    def test_points_to_option_clusters_and_long_options_follow_real_shells(self):
        """合并短选项、长选项、单独的 - 怎么解析，逐条用真实 shell 实测（13 条终审发现的第 2/3/4/12 条）：
        - 单横线的长选项（bash -norc / -restricted）、含 n / r 的簇（-nc 不执行，-rc 受限）不是「含 c 的簇」；
        - 以 O 结尾吃掉下一个词只有 bash 成立（zsh 的 -O 不带参数，dash 没有 -O）；
        - 单独的 - 与 -- 一样结束选项；
        - 长选项必须排在所有短选项之前（bash -e --norc -c 报 invalid option）。
        期望值 0 的写法实跑必须执行到安装副本，期望值 2 的写法实跑必须执行不到。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        P = '~/.claude/statusline-command.sh'
        bad = []      # 实跑执行不到
        good = []     # 实跑执行得到
        by_ver = []   # 看本机 dash 版本：判定要与实跑一致（12-11 CI：Ubuntu 26.04 的 dash 认 pipefail，24.04 不认）
        for q in ("'", '"'):
            a = f'{q}{P}{q}'
            bad += [f'bash -norc {a}', f'bash -restricted {a}', f'bash -nc {a}', f'bash -rc {a}',
                    f'bash - -c {a}', f'bash -e --norc -c {a}', f'bash -e --posix -c {a}',
                    f'bash -l --login -c {a}', f'bash -e -login -c {a}']
            good += [f'bash -norc -c {a}', f'bash -login -c {a}',   # bash 的单横线长选项（后面跟 -c）照常执行
                     f'bash -cO extglob {a}', f'bash -eO extglob -c {a}', f'bash -ecO extglob {a}',
                     f'bash --norc -c {a}', f'bash --noprofile --norc -e -c {a}']
            if self.real_shells('zsh'):
                bad += [f'zsh - -c {a}', f'zsh -cO extglob {a}', f'zsh -eO extglob -c {a}',
                        f'zsh --norc -c {a}', f'zsh -norc {a}']
                good += [f'zsh -ceo pipefail {a}', f'zsh -eo pipefail -c {a}', f'zsh -l --login -c {a}']
            bad += [f'dash -cO extglob {a}', f'dash - -c {a}']
            # 12-11 复审：放行集按 shell 种类分。zsh 的 -b 结束选项（后面的 -c 成了脚本名），dash 没有 -t；
            # -o 的选项名也要认得（noexec 不执行）
            bad += [f'dash -t -c {a}', f'dash -tc {a}', f'dash +t -c {a}', f'dash -et -c {a}',
                    f'bash -o noexec -c {a}', f'bash -eo noexec -c {a}']
            if self.real_shells('dash'):
                by_ver += [f'dash -eo pipefail -c {a}', f'dash -o pipefail -c {a}', f'dash +o pipefail -c {a}',
                           f'dash -p -c {a}', f'dash -ep -c {a}', f'dash -o privileged -c {a}']
            good += [f'bash -o posix -c {a}', f'bash +o errexit -c {a}',
                     # 12-11「按实测精确化」：bash 认得的 -o 名都算（+o noexec 只是保持执行）；-O 的 shopt 名
                     # 要是 3.2 与 5 都有的，写错名字 bash 报错退出
                     f'bash -o hashall -c {a}', f'bash -o braceexpand -c {a}', f'bash -eo errtrace -c {a}',
                     f'bash +o noexec -c {a}', f'bash +O extglob -c {a}', f'bash -O nullglob -c {a}']
            bad += [f'bash -O nosuchopt -c {a}', f'bash -eO nosuchopt -c {a}', f'bash -o nosuchopt -c {a}']
            if self.real_shells('zsh'):
                bad += [f'zsh -b -c {a}', f'zsh -eb -c {a}', f'zsh -bc -- {a}',
                        # zsh 的名字不分大小写、忽略下划线、no 前缀取反；只有 exec 关掉、restricted 打开不执行
                        f'zsh -o NO_EXEC -c {a}', f'zsh +o exec -c {a}', f'zsh -o restricted -c {a}',
                        f'zsh +o norestricted -c {a}', f'zsh -o nosuchopt -c {a}', f'zsh -o nonoexec -c {a}']
                good += [f'zsh -o PIPE_FAIL -c {a}', f'zsh -o no_nomatch -c {a}', f'zsh +o NO_EXEC -c {a}',
                         f'zsh -o autocd -c {a}', f'zsh -o nullglob -c {a}', f'zsh +o restricted -c {a}']
                good += [f'zsh -d -f -c {a}', f'zsh -df -c {a}', f'zsh -y -c {a}', f'zsh -O -c {a}', f'zsh -1 -c {a}']
            if self.real_shells('dash'):
                good += [f'dash -I -c {a}', f'dash -V -c {a}', f'dash -eo errexit -c {a}']
        # 引号没闭合：命令本身是语法错误（12-11 用户裁定，单引号也一样）
        bad += [f"bash -c '{P}", f'bash -c "{P}']
        for cmd in bad:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
                self.assertFalse(self.run_real(cmd, env), f'shell 居然执行到了：{cmd}')
        for cmd in good:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.run_real(cmd, env), f'shell 实际没有执行到安装副本：{cmd}')
        real_by_ver = {cmd: self.run_real(cmd, env) for cmd in by_ver}
        for cmd in by_ver:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0 if real_by_ver[cmd] else 2, cmd)
        # /bin/bash 3.2 下同样
        if os.path.exists('/bin/bash'):
            for cmd in bad + good + by_ver:
                with self.subTest(cmd=cmd, shell='/bin/bash'):
                    want = 0 if cmd in good or real_by_ver.get(cmd) else 2
                    self.assertEqual(self.points_to(cmd, home_dest, env=env, shell='/bin/bash'), want, cmd)
        # sh 按本机 sh 实际是谁判（12-11 用户裁定「按实测精确化」）：macOS 上是 bash，Linux 上常是 dash，
        # 判定要与本机实跑结果一致
        for cmd in (f"sh -t -c '{P}'", f"sh -p -c '{P}'", f"sh -o pipefail -c '{P}'", f"sh -o posix -c '{P}'",
                    f"sh -O extglob -c '{P}'", f"sh -e -c '{P}'"):
            with self.subTest(cmd=cmd):
                want = 0 if self.run_real(cmd, env) else 2
                self.assertEqual(self.points_to(cmd, home_dest, env=env), want, cmd)

    def test_points_to_sh_follows_what_sh_links_to(self):
        """sh 的选项按它实际是哪个 shell 判（12-11 用户裁定「按实测精确化」）：顺着符号链接看到 dash 就按
        dash（没有 -t），看到 bash 就按 bash；认不出（如指向 mksh）才取两者共有的字母。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        P = '~/.claude/statusline-command.sh'
        cases = []
        for name, target in (('d', shutil.which('dash')), ('b', '/bin/bash'), ('u', os.path.join(self.d, 'nope', 'mksh'))):
            if target is None or (name != 'u' and not os.path.exists(target)):
                continue
            os.makedirs(os.path.join(self.d, name, 'lnk'))
            sh = os.path.join(self.d, name, 'lnk', 'sh')
            os.symlink(os.path.join('..', 'sh2'), sh)          # 相对链接再链一层
            os.symlink(target, os.path.join(self.d, name, 'sh2'))
            cases.append((name, sh))
        self.assertTrue(cases)
        for name, sh in cases:
            for opt in ('-t', '-p', '-e', '-o pipefail'):
                cmd = f"{sh} {opt} -c '{P}'"
                with self.subTest(cmd=cmd):
                    got = self.points_to(cmd, home_dest, env=env)
                    if name == 'u':                            # 认不出：只认 bash 与 dash 共有的
                        self.assertEqual(got, 0 if opt == '-e' else 2, cmd)
                    else:
                        self.assertEqual(got, 0 if self.run_real(cmd, env) else 2, cmd)

    def bash_only_script_env(self):
        """已安装的脚本换成只有 bash / zsh 能跑的版本（数组赋值在 dash 里是语法错误），返回 (home_dest, env)。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        fake = os.path.join(home_dest, 'statusline-command.sh')
        with open(fake, 'w') as f:
            # x=(…)：dash 语法错误；$((1 + 1))：zsh forcefloat 下不等于 2；跨行双引号：zsh cshjunkiequotes 报错；
            # echo k=1：bash -k 下 k=1 进了环境、echo 什么也不打；-t / onecmd / stdin 类选项下脚本后半段不执行
            f.write('#!/bin/bash\nx=(RAN)\ny=$((1 + 1)); [ "$y" = 2 ] || exit 1\nz="a\nb"\n'
                    '[ -n "$(echo k=1)" ] || exit 1\necho "${x[*]}"\n')
        os.chmod(fake, 0o755)
        return home_dest, env

    def real_run(self, cmd, env, shell='/bin/sh'):
        r = subprocess.run([shell, '-c', cmd], capture_output=True, text=True, env=env, cwd=self.d, timeout=20,
                           stdin=subprocess.DEVNULL)
        return r.stdout.split() == ['RAN']

    def test_points_to_direct_script_needs_an_interpreter_that_can_run_bash(self):
        """解释器直接跑脚本路径：bash、zsh 能跑；dash 语法错误；认不出是谁的 sh 不猜。
        sh 按它实际链接到谁判。sh -c 'bash 路径' / dash -c 'bash 路径' / dash -c '路径' 不受影响。"""
        home_dest, env = self.bash_only_script_env()
        P = '~/.claude/statusline-command.sh'
        for a in (P, '"$HOME/.claude/statusline-command.sh"'):
            yes = [f'bash {a}', f'/bin/bash {a}', f'bash -e {a}']
            no = [f'dash {a}', f'/bin/dash {a}']
            if self.real_shells('zsh'):
                yes.append(f'zsh {a}')
            for cmd in yes:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                    self.assertTrue(self.real_run(cmd, env), cmd)
            for cmd in no:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
                    if shutil.which('dash') and cmd.startswith('dash'):
                        self.assertFalse(self.real_run(cmd, env), cmd)
        for cmd in (f"sh -c 'bash {P}'", f"dash -c 'bash {P}'", f"dash -c '{P}'", f"sh -c '{P}'"):
            with self.subTest(cmd=cmd):
                if cmd.startswith('dash') and not shutil.which('dash'):
                    continue
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.real_run(cmd, env), cmd)
        # sh 链接到谁就按谁判：bash 放行，dash 与认不出的（mksh）判不明
        for name, target, want in (('b', '/bin/bash', 0), ('d', shutil.which('dash'), 2),
                                   ('u', os.path.join(self.d, 'nope', 'mksh'), 2)):
            if target is None or (name != 'u' and not os.path.exists(target)):
                continue
            os.makedirs(os.path.join(self.d, name))
            sh = os.path.join(self.d, name, 'sh')
            os.symlink(target, sh)
            cmd = f'{sh} {P}'
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), want, cmd)
                if name != 'u':
                    self.assertEqual(self.real_run(cmd, env), want == 0, cmd)
        # 本机的 sh：判 0 就必须跑得到
        got = self.points_to(f'sh {P}', home_dest, env=env)
        self.assertTrue(got == 2 or self.real_run(f'sh {P}', env), 'sh 路径 判成指向，实跑却跑不到')

    def test_points_to_script_path_breaks_on_options_that_dash_c_tolerates(self):
        """bash 的 -t / -k / -o onecmd / -o keyword，zsh 的 -t 与 -o cshjunkiequotes / shinstdin / stdin /
        onecmd / singlecommand / forcefloat（大小写、下划线、+o no… 取反都算）：-c 时不坏，
        跑脚本路径时坏。逐条用真实 shell 对照；+ 号形式、-c 形式判定不变。"""
        home_dest, env = self.bash_only_script_env()
        P = '~/.claude/statusline-command.sh'
        bad = ['bash -t', 'bash -k', 'bash -ek', 'bash -o onecmd', 'bash -o keyword', 'bash -eo keyword']
        good = ['bash +t', 'bash +k', 'bash +o onecmd', 'bash +o keyword', 'bash -o posix']
        if self.real_shells('zsh'):
            bad += ['zsh -t', 'zsh -o cshjunkiequotes', 'zsh -o shinstdin', 'zsh -o stdin', 'zsh -o onecmd',
                    'zsh -o singlecommand', 'zsh -o forcefloat', 'zsh -o FORCE_FLOAT', 'zsh -o csh_junkie_quotes',
                    'zsh +o noforcefloat', 'zsh +o no_onecmd']
            good += ['zsh +t', 'zsh +o forcefloat', 'zsh -o noforcefloat', 'zsh -o nostdin', 'zsh -o autocd',
                     'zsh -o pipefail']
        for opts in bad:
            for a in (P, f'"{P}"'):
                cmd = f'{opts} {a}'
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
                    self.assertFalse(self.real_run(cmd, env), f'shell 居然跑到了：{cmd}')
            # -c 的判定不变
            cmd = f"{opts} -c '{P}'"
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.real_run(cmd, env), cmd)
        for opts in good:
            cmd = f'{opts} {P}'
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.real_run(cmd, env), cmd)
        if os.path.exists('/bin/bash'):
            for cmd in [f'{o} {P}' for o in bad]:
                if cmd.startswith('bash'):
                    with self.subTest(cmd=cmd, shell='/bin/bash'):
                        self.assertEqual(self.points_to(cmd, home_dest, env=env, shell='/bin/bash'), 2, cmd)
        # 本机的 sh：判 0 就必须跑得到
        for opts in ('-t', '-k', '-o onecmd', '-o keyword', '+t'):
            cmd = f'sh {opts} {P}'
            with self.subTest(cmd=cmd):
                got = self.points_to(cmd, home_dest, env=env)
                self.assertIn(got, (0, 2), cmd)
                if got == 0:
                    self.assertTrue(self.real_run(cmd, env), cmd)

    def test_points_to_prefix_assignment_changes_what_c_inner_expands(self):
        """前缀赋值（含 env 后的）改了 CLAUDE_CONFIG_DIR / HOME，-c 的内层命令含 $ / ~：内层用新值展开，
        判不明。内层是绝对路径、不带 -c 的写法（外层先展开）不受影响。"""
        home_dest, env = self.bash_only_script_env()
        other = os.path.join(self.d, 'elsewhere')
        inner = '${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh'
        unknown = [f'CLAUDE_CONFIG_DIR={other} sh -c \'bash "{inner}"\'',
                   f'CLAUDE_CONFIG_DIR={other} bash -c \'"{inner}"\'',
                   f'env CLAUDE_CONFIG_DIR={other} sh -c \'bash "{inner}"\'',
                   f'HOME={other} sh -c \'bash "$HOME/.claude/statusline-command.sh"\'',
                   f'HOME={other} sh -c \'bash ~/.claude/statusline-command.sh\'',
                   f'env X=1 HOME={other} bash -c \'$HOME/.claude/statusline-command.sh\'']
        for cmd in unknown:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
                self.assertFalse(self.real_run(cmd, env), f'shell 居然跑到了：{cmd}')
        fine = [f"CLAUDE_CONFIG_DIR={other} sh -c 'bash {home_dest}/statusline-command.sh'",
                f"HOME={other} sh -c 'bash {home_dest}/statusline-command.sh'",
                f'CLAUDE_CONFIG_DIR={other} bash "{inner}"',         # 不带 -c：外层先展开
                f'HOME={other} bash "{inner}"',
                f"sh -c 'CLAUDE_CONFIG_DIR={other} bash \"{inner}\"'",   # 赋值在内层：内层的 $ 先展开
                f"FOO=1 sh -c 'bash \"{inner}\"'"]
        for cmd in fine:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.real_run(cmd, env), cmd)
        # 双引号的 -c "…$HOME…" 由外层展开，前缀赋值其实不影响；这里保守判不明，只要求不误报指向
        cmd = f'HOME={other} sh -c "bash \\"$HOME/.claude/statusline-command.sh\\""'
        self.assertIn(self.points_to(cmd, home_dest, env=env), (0, 2))
        if self.points_to(cmd, home_dest, env=env) == 0:
            self.assertTrue(self.real_run(cmd, env), cmd)

    def test_points_to_assignment_word_with_split_command_substitution(self):
        """X=$(echo bash 路径 )：命令替换被空白切开，X=$(echo 不是完整赋值，后面的 bash 路径只是 echo 的
        参数，实际没执行。圆括号不配对或反引号为奇数个判不明；X=$(date) bash 路径、X="a b" bash 路径照常。"""
        home_dest, env = self.bash_only_script_env()
        P = '~/.claude/statusline-command.sh'
        for cmd in (f'X=$(echo bash {P} )', f'X=`echo bash {P} `', f'env X=$(echo bash {P} )',
                    f'env X=$(date) bash {P}',
                    f'env X=`date` bash {P}', f'X=$(echo; bash {P} )', f'X=$((1 + 2)) bash {P}'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 2, cmd)
                # env X=$(echo bash 路径 ) 按空白切开后，env 恰好拿到路径当命令、真能跑到：判不明是保守
                if not cmd.startswith('env X=$(echo bash') and '; bash' not in cmd and '1 + 2' not in cmd:
                    self.assertFalse(self.real_run(cmd, env), cmd)
        for cmd in (f'X=$(date) bash {P}', f'X="a b" bash {P}', f'X=`date` bash {P}', f'X=1 Y=2 bash {P}'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.points_to(cmd, home_dest, env=env), 0, cmd)
                self.assertTrue(self.real_run(cmd, env), cmd)

    def test_points_to_double_quote_backslash_does_not_resync_the_word_scanner(self):
        """双引号里的 \\" 不结束引号（13 条终审发现的第 5 条）：按下一个 " 截断会让后面的内容被当成
        另一条命令的词，捡到 `bash -c "…"`。两条的真实执行结果都不是跑安装副本。"""
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        env = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        P = '~/.claude/statusline-command.sh'
        cmds = ('bash -c "x\\" bash -c "' + P + '" y"',
                'bash -c "echo \\" bash -c \'' + P + '\' \\""',
                'echo "a\\" bash -c \'' + P + '\'"')
        for cmd in cmds:
            for shell in ('bash', '/bin/bash'):
                if shell == '/bin/bash' and not os.path.exists(shell):
                    continue
                with self.subTest(cmd=cmd, shell=shell):
                    self.assertEqual(self.points_to(cmd, home_dest, env=env, shell=shell), 2, cmd)
            self.assertFalse(self.run_real(cmd, env), f'shell 居然执行到了：{cmd}')

    def available_locales(self):
        r = subprocess.run(['locale', '-a'], capture_output=True, text=True, timeout=30)
        return set(r.stdout.split())

    def test_points_to_dash_c_survives_non_utf8_multibyte_locales(self):
        """LC_ALL 是 Big5 / eucJP / GB2312 / SJIS 时，含非 ASCII 字符的命令照样能展开 -c（13 条终审
        发现的第 1 条）：[[ =~ ]] 遇到非法字节序列会匹配失败，整个 -c 内层就丢了。SJIS 下 `文\\` 是一个
        字符（第二字节是 0x5c），逐字符扫描没有兜底分支时 /bin/bash 3.2 会不返回（第 13 条）。"""
        have = self.available_locales()
        home_dest = os.path.join(self.d, '.claude')
        os.makedirs(home_dest, exist_ok=True)
        base = dict(self.env, HOME=self.d, CLAUDE_CONFIG_DIR=home_dest)
        self.assertEqual(self.run_sh(env=base).returncode, 0)
        P = '~/.claude/statusline-command.sh'
        want = {f"FOO=中文目录é bash -c '{P}'": 0,
                f'FOO=中文目录é bash -c "{P}"': 0,
                f"echo 文\\x -c '{P}'": 2,                      # SJIS 下会死循环的写法
                f"echo 中文\\ bash -c '{P}'": 2,
                f"bash -c '{P}' 文\\ x": 0}
        ran = False
        for loc in ('zh_TW.Big5', 'ja_JP.eucJP', 'zh_CN.GB2312', 'ja_JP.SJIS'):
            if loc not in have:
                continue
            ran = True
            env = dict(base, LC_ALL=loc)
            for shell in ('bash', '/bin/bash'):
                if shell == '/bin/bash' and not os.path.exists(shell):
                    continue
                for cmd, rc in want.items():
                    with self.subTest(locale=loc, shell=shell, cmd=cmd):
                        try:
                            self.assertEqual(self.points_to(cmd, home_dest, env=env, shell=shell), rc, cmd)
                        except subprocess.TimeoutExpired:
                            self.fail(f'{shell} 在 {loc} 下不返回：{cmd}')
        if not ran:
            self.skipTest('这台机器没有 Big5 / eucJP / GB2312 / SJIS 的 locale')

    def test_check_and_preview_run_in_non_utf8_multibyte_locales(self):
        """同一批 locale 下，安装器与预览脚本自己的中文也会把引号吃掉：语法错误，什么都没做就退出。"""
        locales = multibyte_locales()
        if not locales:
            self.skipTest('这台机器没有非 UTF-8 的多字节 locale')
        self.assertEqual(self.run_sh(settings=self.cmds(sub=False)).returncode, 0)

        def run(script, shell, loc, *args):
            r = subprocess.run([shell, script, *args], capture_output=True, text=True, timeout=120,
                               env=dict(self.env, LC_ALL=loc, PREVIEW_COLS='100'))
            return r.returncode, r.stdout, r.stderr

        shells = ['bash'] + ['/bin/bash'] * os.path.exists('/bin/bash')
        for shell in shells:
            want = run(INSTALL, shell, 'C', '--check')
            self.assertEqual((want[0], want[2]), (0, ''), want)
            for loc in locales:
                with self.subTest(shell=shell, locale=loc):
                    self.assertEqual(run(INSTALL, shell, loc, '--check'), want)
        preview = os.path.join(REPO, 'tools', 'preview.sh')
        for loc in locales:
            with self.subTest(preview=loc):
                rc, out, err = run(preview, 'bash', loc, 'tint')
                self.assertEqual((rc, err), (0, ''))
                self.assertIn('ctx', out)

    def test_dash_c_inner_terminates_on_multibyte_char_ending_in_backslash(self):
        """直接调 dash_c_inner（不经过 points_to 里的按字节处理）：SJIS 下 `文\\` 是单个字符，
        case $ch 没有兜底分支时 pre 为空又不进任何分支，循环不返回。必须在限时内返回。"""
        if 'ja_JP.SJIS' not in self.available_locales():
            self.skipTest('没有 ja_JP.SJIS')
        self.need_bash_3()
        lib = os.path.join(REPO, 'tools', 'lib', 'points_to.sh')
        try:
            r = subprocess.run(['/bin/bash', '-c', '. "$1"; dash_c_inner "$2"; echo rc=$?',
                                '_', lib, "echo 文\\x -c '~/.claude/statusline-command.sh'"],
                               capture_output=True, text=True, timeout=20,
                               env=dict(self.env, LC_ALL='ja_JP.SJIS'))
        except subprocess.TimeoutExpired:
            self.fail('dash_c_inner 在 SJIS 下不返回')
        self.assertEqual(r.stdout.strip(), 'rc=1', r.stderr)

    def lines_through(self, shell, fn, lines, *extra):
        """在同一个 shell 进程里把每行输入喂给 points_to.sh 里的函数，返回每行的结果（NORM / CLEAN）。"""
        var = {'norm_path_cmd': 'NORM', 'strip_dirty': 'CLEAN'}[fn]
        r = subprocess.run([shell, '-c',
                            '. "$1"; shift; while IFS= read -r l; do ' + fn + ' "$l" "$@"; '
                            'printf "%s\\n" "$' + var + '"; done',
                            '_', os.path.join(REPO, 'tools', 'lib', 'points_to.sh'), *extra],
                           input='\n'.join(lines) + '\n', capture_output=True, text=True,
                           env=self.env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.split('\n')
        self.assertEqual(out.pop(), '')
        return out

    @staticmethod
    def ref_norm(c):
        c = c.replace('"/', '/').replace("'/", '/')
        prev = None
        while c != prev:
            prev = c
            c = c.replace('//', '/').replace('/./', '/')
        return c

    @staticmethod
    def ref_strip(s, name):
        out, i = [], 0
        while True:
            j = s.find(name, i)
            if j < 0:
                out.append(s[i:])
                return ''.join(out)
            out.append(s[i:j])
            k = j + len(name)
            if not (s[k:k + 1] and (s[k].isascii() and s[k].isalnum() or s[k] in '_./-')):
                out.append(name)
            i = k

    def shells_for_window_tests(self):
        shells = ['bash']
        if os.path.exists('/bin/bash'):
            shells.append('/bin/bash')
        return shells

    def test_norm_path_cmd_windows_match_whole_string_replacement(self):
        """norm_path_cmd 按 512 字符的窗做替换，跨窗的 "/ 、'/ 、// 、/./ 以及它们连成的串都要和整串替换
        的结果一致（窗边界的 carry 没有用例守护时，删掉任何一行 carry 测试照样全过）。"""
        cmds = []
        pats = ['"/', "'/", '//', '/./', '/././', '"//', "'\"/", '"\'/', '/.//./', '//./', '"/./"/']
        for pat in pats:
            for w in (512, 1024):
                for off in range(w - len(pat) - 3, w + 3):
                    cmds.append('a' * off + pat + 'b' * 20)
        # 窗边界上的长引号 / 点斜杠串
        for run in ("'", '"', '/', '/.', "'/", '"/.'):
            for off in (500, 508, 510, 511, 512):
                cmds.append('a' * off + run * 40 + '/z')
        for sh in self.shells_for_window_tests():
            got = self.lines_through(sh, 'norm_path_cmd', cmds)
            for c, g in zip(cmds, got):
                if g != self.ref_norm(c):
                    self.fail(f'{sh}: norm_path_cmd 与整串替换不一致：{c[-60:]!r} → {g[-60:]!r}'
                              f' 应为 {self.ref_norm(c)[-60:]!r}')

    def test_strip_dirty_windows_match_sequential_scan(self):
        """strip_dirty 的两处窗口边界处理各有直接用例：(1) 文件名贴着窗尾、判后缀的那个字符在下一窗
        （.bak 之类的后缀不能漏判）；(2) 文件名横跨窗边界（窗尾留下文件名那么长的一段接到下一窗）。"""
        name = 'statusline-command.sh'
        cmds = []
        for suffix in ('.bak', ' x', '', '/y', '-z', '"'):
            for w in (512, 1024):
                for off in range(w - len(name) - 3, w + 3):
                    cmds.append('a ' * (off // 2) + 'b' * (off % 2) + name + suffix + ' tail')
        # 同一条里既有脏的又有干净的、紧挨着的两处
        for off in (480, 500, 505, 510, 511, 512, 513):
            cmds.append('x' * off + name + name + ' ' + name + '.bak ' + name)
        for sh in self.shells_for_window_tests():
            got = self.lines_through(sh, 'strip_dirty', cmds, name)
            for c, g in zip(cmds, got):
                if g != self.ref_strip(c, name):
                    self.fail(f'{sh}: strip_dirty 与顺序扫描不一致：…{c[480:560]!r} → …{g[480:560]!r}')

    def test_home_shortcuts_must_name_the_installed_file(self):
        """$HOME/.claude/ 与 ~/.claude/ 后面必须紧跟脚本名：子目录里的同名脚本、前缀黏住的
        文件名、复合命令里的另一个脚本跑的都不是安装副本（克隆在 ~/.claude/cc-pills 时会误判）。"""
        home_dest = os.path.join(self.d, '.claude')
        for cmd in ('bash $HOME/.claude/cc-pills/src/statusline-command.sh',
                    'bash ~/.claude/backup/statusline-command.sh',
                    'bash $HOME/.claude/my-statusline-command.sh',
                    'bash $HOME/.claude/statusline-tokens.py; bash /opt/x/statusline-command.sh'):
            self.assertEqual(self.points_to(cmd, home_dest), 2, cmd)
        self.assertEqual(self.points_to('bash $HOME/.claude/statusline-command.sh', home_dest), 0)
        self.assertEqual(self.points_to('bash ${HOME}/.claude/statusline-command.sh', home_dest), 0)
        self.assertEqual(self.points_to('bash "$CLAUDE_CONFIG_DIR/statusline-command.sh"', self.dest), 0)
        # 设了 CLAUDE_CONFIG_DIR=/别处 时，$HOME/.claude/… 跑的是默认目录里的另一份
        self.assertEqual(self.points_to('bash $HOME/.claude/statusline-command.sh', self.dest), 2)

    def test_with_conf_does_not_freeze_default_steps(self):
        r = self.run_sh('--with-conf')
        self.assertEqual(r.returncode, 0, r.stderr)
        conf = os.path.join(self.cfg, 'claude-statusline.conf')
        self.assertTrue(os.path.isfile(conf))
        with open(conf) as f:
            text = f.read()
        active = [l for l in text.splitlines() if l.strip().startswith('step')]
        self.assertEqual(active, [], '安装的配置不应带 active step（否则冻结默认序列）')
        self.assertIn('# step = drop    api', text)

    @unittest.skipIf(os.geteuid() == 0, 'root 不受目录权限限制')
    def test_copy_failure_exits_nonzero(self):
        """目标目录写不进去时不能报成功：否则用户以为装好了，状态栏却还是旧的。"""
        os.chmod(self.dest, 0o500)
        r = self.run_sh()
        os.chmod(self.dest, 0o700)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('安装失败', r.stderr)

    def test_low_python_is_refused(self):
        """安装时就该拦下 <3.9：装完才发现 token / 色板静默失效是最差的失败方式。"""
        b = os.path.join(self.d, 'bin')
        os.makedirs(b, exist_ok=True)
        with open(os.path.join(b, 'python3'), 'w') as f:
            # -c 版本探针按 <3.9 失败，-V 报出具体版本供提示使用
            f.write('#!/bin/sh\ncase "$1" in -c) exit 1;; -V) echo "Python 3.7.9";; esac\nexit 0\n')
        os.chmod(os.path.join(b, 'python3'), 0o755)
        r = self.run_sh(env=dict(self.env, PATH=b + os.pathsep + self.env['PATH']))
        self.assertEqual(r.returncode, 1)
        self.assertIn('3.9', r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'statusline-command.sh')),
                         '依赖不满足时不应安装任何副本')

    def test_python_runs_in_the_install_folder(self):
        """python3 可能是 pyenv / asdf 的垫片，按所在目录选解释器。助手从安装目录启动，版本要在那里问（还没建就在家目录），
        安装本身也在那里跑：在钉了别的版本的项目目录里照样装得上。"""
        import sys
        b = os.path.join(self.d, 'bin')
        os.makedirs(b)
        low = os.path.join(b, 'low')
        with open(os.path.join(b, 'python3'), 'w') as f:
            f.write(f'#!/bin/sh\nif [ "$(pwd -P)" = "$(cat "{low}")" ]; then echo "Python 3.7.9"; exit 1; fi\n'
                    f'exec "{sys.executable}" "$@"\n')
        os.chmod(os.path.join(b, 'python3'), 0o755)
        env = dict(self.env, PATH=b + os.pathsep + self.env['PATH'])
        fresh = dict(env, CLAUDE_CONFIG_DIR=os.path.join(self.d, 'not-yet'))
        for where, e, code in ((os.getcwd(), env, 0), (self.dest, env, 1), (self.d, fresh, 1), (self.dest, fresh, 0)):
            with self.subTest(where=where, dest=e['CLAUDE_CONFIG_DIR']):
                with open(low, 'w') as f:
                    f.write(os.path.realpath(where))
                r = self.run_sh(env=e)
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                self.assertEqual('当前 Python 3.7.9' in r.stderr, code == 1, r.stderr)
                if code == 0:
                    r = self.run_sh('--manage', 'install', 'main', env=e)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_relative_config_folders_are_resolved_where_the_installer_runs(self):
        env = dict(self.env, CLAUDE_CONFIG_DIR='rel/claude', XDG_CONFIG_HOME='rel/xdg')
        for args in (('--with-conf',), ('--manage', 'install', 'main')):
            with self.subTest(args=args):
                r = subprocess.run(['bash', INSTALL, *args], capture_output=True, text=True, env=env, timeout=60, cwd=self.d)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue(os.path.isfile(os.path.join(self.d, 'rel/claude/statusline-command.sh')))
                self.assertTrue(os.path.isfile(os.path.join(self.d, 'rel/xdg/claude-statusline.conf')))

    def test_uninstall_refuses_hand_edited_copy_without_force(self):
        """线上副本与仓库不同（被手改过）时卸载拒绝删它、返回 1，别的未改动副本照删；加 --force
        才删：用户对已安装脚本的改动不能被一条 --uninstall 悄悄带走。"""
        self.assertEqual(self.run_sh().returncode, 0)
        edited = os.path.join(self.dest, 'statusline-command.sh')
        with open(edited, 'a') as f:
            f.write('# 本地改动\n')
        r = self.run_sh('--uninstall')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('statusline-command.sh 与本仓库不同', r.stderr)
        self.assertIn('--force', r.stderr)
        with open(edited) as f:
            self.assertIn('# 本地改动', f.read(), '被手改的副本没有 --force 就被删了')
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'statusline-tokens.py')),
                         '未改动的副本应照常删除')
        r = self.run_sh('--uninstall', '--force')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(edited), '--force 没有删掉被手改的副本')

    def test_old_bash_switches_to_a_newer_one(self):
        """macOS 自带的 /bin/bash 是 3.2，安装器要 ≥ 4.2：换到已装好的新版重跑，参数原样带过去；
        一个都找不到才拒绝，且什么都不装。/bin/bash 不是 3.x 的机器上无从构造，跳过。"""
        if not os.path.exists('/bin/bash'):
            need_system_bash(self, '没有 /bin/bash')
        ver = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        if ver != '3':
            need_system_bash(self, f'/bin/bash 主版本是 {ver}，不是 3.x')
        repo = os.path.join(self.d, 'repo')
        shutil.copytree(REPO, repo, ignore=shutil.ignore_patterns('.git', 'docs', 'tests', '__pycache__'))
        lib = Path(repo, 'tools/lib/version.sh')
        cand = 'for b in /opt/homebrew/bin/bash /usr/local/bin/bash /usr/bin/bash; do'
        self.assertEqual(lib.read_text().count(cand), 1)
        lib.write_text(lib.read_text().replace(cand, 'for b in /nonexistent/bash /bin/bash; do'))
        r = subprocess.run(['/bin/bash', os.path.join(repo, 'install.sh'), '--with-subagent'], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('需要 bash ≥ 4.2（当前 3.2', r.stderr)
        self.assertEqual(os.listdir(self.dest), [], '版本不够时不应安装任何副本')
        if not any(os.access(b, os.X_OK) for b in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash')):
            need_system_bash(self, '候选位置没有新版 bash')
        r = subprocess.run(['/bin/bash', INSTALL, '--configure', '--with-subagent'], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, 'subagent-statusline.sh')))
        self.assertIn('statusLine', json.loads(Path(self.dest, 'settings.json').read_text()))

    def test_missing_tools_come_with_one_command(self):
        """缺哪样照旧逐条说；macOS 上再给一条能一次装齐的命令。别的系统包管理器各不相同，不猜。"""
        b = self.minimal_path(omit=('jq',))
        for ostype, shown in (('darwin25', True), ('linux-gnu', False)):
            with self.subTest(ostype=ostype):
                r = self.run_sh(env=dict(self.env, PATH=b, OSTYPE=ostype))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn('缺少依赖：jq', r.stderr)
                self.assertEqual('brew install bash jq python' in r.stderr, shown, r.stderr)

    def test_uninstall_warns_when_command_only_names_the_script(self):
        """settings 命令只含脚本名、路径不是安装副本（points_to 返回 2）也算「仍指向」：卸载后
        同样提示，只有完全无关的命令（返回 1）才不吵。"""
        self.assertEqual(self.run_sh('--with-subagent').returncode, 0)
        s = {'statusLine': {'type': 'command', 'command': 'bash statusline-command.sh'},
             'subagentStatusLine': {'type': 'command',
                                    'command': 'bash /elsewhere/subagent-statusline.sh'}}
        r = self.run_sh('--uninstall', settings=s)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, r'statusLine 仍指向已删除的 \S*/statusline-command\.sh')
        self.assertRegex(r.stderr, r'subagentStatusLine 仍指向已删除的 \S*/subagent-statusline\.sh')
        self.assertEqual(r.stderr.count('仍指向已删除'), 2, r.stderr)

    def test_check_flags_panel_command_pointing_elsewhere_when_panel_not_installed(self):
        """面板脚本没装、settings 的 subagentStatusLine 却含面板脚本名（只有文件名，或路径在别处）：
        --check 报「指向面板脚本，但文件未安装」并返回 1；配的是毫不相干的程序则不算失败。"""
        self.assertEqual(self.run_sh().returncode, 0)
        for cmd in ('bash subagent-statusline.sh', 'bash /elsewhere/subagent-statusline.sh'):
            s = self.cmds(sub=False)
            s['subagentStatusLine'] = {'type': 'command', 'command': cmd}
            r = self.run_sh('--check', settings=s)
            self.assertEqual(r.returncode, 1, f'{cmd}\n{r.stdout}')
            self.assertIn('指向面板脚本，但文件未安装', r.stdout, cmd)
        s['subagentStatusLine']['command'] = 'bash /usr/local/bin/other-panel.sh'
        r = self.run_sh('--check', settings=s)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn('配置的是别的程序', r.stdout)

    def test_plain_reinstall_updates_installed_panel(self):
        """README：拉取后重跑 bash install.sh。已经装过的面板脚本必须一起更新，否则它悄悄
        停在旧版，直到 --check 才报不一致。"""
        self.assertEqual(self.run_sh('--with-subagent').returncode, 0)
        panel = os.path.join(self.dest, 'subagent-statusline.sh')
        with open(panel, 'a') as f:
            f.write('# 旧版\n')
        r = self.run_sh()
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(panel) as f, open(os.path.join(REPO, 'src', 'subagent-statusline.sh')) as g:
            self.assertEqual(f.read(), g.read(), '重装没有更新已安装的面板脚本')
        self.assertEqual(self.run_sh('--check', settings=self.cmds()).returncode, 0)

    def test_fresh_install_without_flag_does_not_add_panel(self):
        self.assertEqual(self.run_sh().returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'subagent-statusline.sh')))

    def test_backup_failure_keeps_the_local_copy(self):
        """备份写到一半磁盘满：整次安装停下，用户改过的副本原样，不留半截的 .bak。"""
        import errno
        import runpy
        from unittest.mock import patch

        install = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))['install']
        names = ['statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py']
        dest = Path(self.dest)
        for name in names:
            (dest / name).write_text('本地改动 ' + name)

        def disk_full(src, dst, **kwargs):
            Path(dst).write_bytes(Path(src).read_bytes()[:4])
            raise OSError(errno.ENOSPC, 'No space left on device')

        with patch.dict(install.__globals__, report=lambda *args: None), patch('shutil.copy2', disk_full), \
                self.assertRaisesRegex(OSError, 'No space left'):
            install(Path(REPO), dest, None, names)
        self.assertEqual(sorted(os.listdir(dest)), sorted(names))
        for name in names:
            self.assertEqual((dest / name).read_text(), '本地改动 ' + name)

    def test_group_install_rollback(self):
        """在最后一次替换注入故障。先前的普通文件、断链、空位和新配置都要恢复。"""
        import runpy
        from pathlib import Path
        from unittest.mock import patch

        install = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))['install']
        names = ['statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py',
                 'subagent-statusline.sh']
        dest = Path(self.dest)
        cfg = Path(self.cfg) / 'claude-statusline.conf'
        original, link, absent, last = [dest / name for name in names]
        original.write_text('old')
        original.chmod(0o700)
        link.symlink_to('missing')
        last.write_text('old panel')
        replace = os.replace
        for mode in ('new', 'edited', 'replaced', 'existing'):
            with self.subTest(mode=mode):
                if mode == 'existing':
                    cfg.write_text('user config')

                def fail_last(src, dst):
                    if dst == last:
                        if mode == 'edited':
                            cfg.write_text('user edit')
                        if mode == 'replaced':
                            tmp = cfg.with_suffix('.new')
                            tmp.write_bytes(cfg.read_bytes())
                            replace(tmp, cfg)
                        raise OSError('injected')
                    replace(src, dst)

                with patch.dict(install.__globals__, report=lambda *args: None), patch('os.replace', fail_last), \
                        self.assertRaisesRegex(OSError, 'injected'):
                    install(Path(REPO), dest, cfg, names)
                self.assertEqual(original.read_text(), 'old')
                self.assertEqual(original.stat().st_mode & 0o777, 0o700)
                self.assertEqual(os.readlink(link), 'missing')
                self.assertFalse(absent.exists())
                self.assertEqual(last.read_text(), 'old panel')
                self.assertFalse(list(dest.glob('.cc-pills-*')))
                self.assertEqual(cfg.exists(), mode != 'new')
                if mode == 'edited':
                    self.assertEqual(cfg.read_text(), 'user edit')
                if mode == 'existing':
                    self.assertEqual(cfg.read_text(), 'user config')
                if cfg.exists():
                    cfg.unlink()

    def test_target_changed_by_someone_else_is_never_overwritten(self):
        """安装期间别人改了某个目标：保留别人的内容，其余撤回原样。替换前发现就停下；撤销时才发现
        已换好的目标又被改了，还要留下恢复目录（里面有旧副本）并说明。"""
        import runpy
        from unittest.mock import patch

        install = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))['install']
        names = ['statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py']
        dest = Path(self.dest)
        replace = os.replace
        # (场景, 换到哪个目标时别人动手, 被改的目标, 这次替换本身是否失败, 异常, 是否留恢复目录)
        for label, at, victim, fails, error, kept in (
                ('替换前被改', names[0], names[1], False, '安装期间目标有变化', False),
                ('换好后被改，随后安装失败', names[2], names[0], True, 'injected', True)):
            with self.subTest(label):
                for f in dest.iterdir():
                    f.unlink() if f.is_file() else shutil.rmtree(f)
                for name in names:
                    (dest / name).write_text('old ' + name)
                messages = []

                def meddle(src, dst):
                    if dst == dest / at and not str(src).endswith('.old'):
                        (dest / victim).write_text('别人的内容')
                        if fails:
                            raise OSError('injected')
                    replace(src, dst)

                with patch.dict(install.__globals__, report=lambda message, stream=None: messages.append(message)), \
                        patch('os.replace', meddle), self.assertRaisesRegex(OSError, error):
                    install(Path(REPO), dest, None, names)
                for name in names:
                    self.assertEqual((dest / name).read_text(), '别人的内容' if name == victim else 'old ' + name, name)
                stages = list(dest.glob('.cc-pills-*'))
                self.assertEqual(len(stages), int(kept), stages)
                failures = [m for m in messages if '回滚失败' in m]
                self.assertEqual(len(failures), int(kept), messages)
                if kept:
                    self.assertEqual((stages[0] / (victim + '.old')).read_text(), 'old ' + victim)
                    for part in (str(dest / victim), '保留现场', f'恢复目录 {stages[0]}'):
                        self.assertIn(part, failures[0])

    def test_concurrent_installer_waits_for_the_directory_lock(self):
        """另一个安装器持有安装目录的锁时，这一个排队等着、什么都不写；放锁后正常装完。"""
        import fcntl
        import sys

        names = ['statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py']
        fd = os.open(self.dest, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with subprocess.Popen([sys.executable, '-I', os.path.join(REPO, 'tools/lib/install_files.py'),
                               REPO, self.dest, '', *names], env=self.env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.5)
                self.assertEqual(os.listdir(self.dest), [])
                fcntl.flock(fd, fcntl.LOCK_UN)
                self.assertEqual(proc.wait(timeout=60), 0)
            finally:
                proc.kill()
        self.assertEqual(sorted(os.listdir(self.dest)), sorted(names))

    def test_rollback_main_after_user_removed_the_old_panel(self):
        """装有面板时 update main，按安装说明删掉面板脚本后回滚：视为已停用，不装回来也不拒绝；
        面板内容变了、核心脚本缺失或改动、面板是断链仍拒绝。"""
        dest = Path(self.dest)
        core = ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py')
        panel = dest / 'subagent-statusline.sh'
        previous = {name: '# previous ' + name for name in core + ('subagent-statusline.sh',)}
        previous['statusline-command.sh'] = '#!/usr/bin/env bash\nVERSION=1.4.1\n'

        def prepare():
            for f in dest.iterdir():
                f.unlink() if f.is_file() or f.is_symlink() else shutil.rmtree(f)
            for name, contents in previous.items():
                (dest / name).write_text(contents)
            r = self.run_sh('--manage', 'update', 'main')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(panel.exists())

        prepare()
        panel.unlink()
        r = self.run_sh('--manage', 'rollback', 'main')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.lexists(panel), '回滚把已停用的面板装回来了')
        for name in core:
            self.assertEqual((dest / name).read_text(), previous[name])
        for label, mutate in (('面板内容变了', lambda: panel.write_text('edited')),
                              ('面板是断链', lambda: (panel.unlink(), panel.symlink_to('gone'))),
                              ('核心脚本缺失', lambda: (panel.unlink(), (dest / core[1]).unlink())),
                              ('核心脚本改动', lambda: (panel.unlink(), (dest / core[1]).write_text('x')))):
            with self.subTest(label):
                prepare()
                mutate()
                r = self.run_sh('--manage', 'rollback', 'main')
                self.assertNotEqual(r.returncode, 0, label)
                self.assertIn('已变化，拒绝覆盖', r.stderr)

    def test_second_sigint_during_install_rollback_cannot_leave_mixed_versions(self):
        """安装失败后回滚途中再收到 SIGINT：回滚要走完（忽略 SIGINT），结束后恢复原处理器；
        非主线程里 signal 抛 ValueError 也不能影响回滚。"""
        import runpy
        import signal
        import threading
        from unittest.mock import patch

        install = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))['install']
        names = ['statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py']
        dest = Path(self.dest)
        replace = os.replace
        for name in names:
            (dest / name).write_text('old ' + name)

        def run(fault, in_thread=False):
            def fake(src, dst):
                if dst == dest / names[-1] and not str(src).endswith('.old'):
                    raise KeyboardInterrupt()          # 第一次 Ctrl-C：安装中断
                if str(src).endswith('.old'):
                    fault()                            # 回滚途中的第二次
                replace(src, dst)

            def go():
                with patch.dict(install.__globals__, report=lambda *args: None), patch('os.replace', fake):
                    try:
                        install(Path(REPO), dest, None, names)
                    except KeyboardInterrupt:
                        pass
            if in_thread:
                t = threading.Thread(target=go)
                t.start()
                t.join(30)
            else:
                go()
            for name in names:
                self.assertEqual((dest / name).read_text(), 'old ' + name, name)
            self.assertFalse(list(dest.glob('.cc-pills-*')))

        before = signal.getsignal(signal.SIGINT)
        run(lambda: os.kill(os.getpid(), signal.SIGINT))
        self.assertIs(signal.getsignal(signal.SIGINT), before, '回滚后没有恢复原 SIGINT 处理器')
        run(lambda: None, in_thread=True)

    def test_configure_refuses_symlinked_settings_with_clear_message(self):
        real = os.path.join(self.d, 'real-settings.json')
        with open(real, 'w') as f:
            f.write('{}')
        os.symlink(real, os.path.join(self.dest, 'settings.json'))
        r = self.run_sh('--configure')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('符号链接', r.stderr)
        self.assertIn('手动', r.stderr)
        self.assertNotIn('Errno', r.stderr)
        with open(real) as f:
            self.assertEqual(f.read(), '{}')
        # 照它说的去掉 --configure：给出要手工加的那一行，不再叫人回去用 --configure
        r = self.run_sh()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('它是符号链接，--configure 不改写，请手工写入：\n  "statusLine": {', r.stdout)
        self.assertNotIn('install.sh --configure', r.stdout)

    def test_configure_refuses_broken_or_non_object_settings(self):
        """settings.json 损坏或不是 JSON 对象：--configure 拒绝，文件一个字节不变，脚本也不装。"""
        settings = Path(self.dest) / 'settings.json'
        for content, message in ((b'{broken', 'settings.json 不是合法 JSON'), (b'', 'settings.json 不是合法 JSON'),
                                 (b'[]', 'settings.json 须为 JSON 对象'), (b'"x"', 'settings.json 须为 JSON 对象')):
            with self.subTest(content=content):
                settings.write_bytes(content)
                r = self.run_sh('--configure')
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(message, r.stderr)
                self.assertEqual(settings.read_bytes(), content)
                self.assertEqual(os.listdir(self.dest), ['settings.json'])

    def test_configure_refuses_settings_owned_by_someone_else(self):
        """settings.json 不属于运行安装器的用户：--configure 拒绝，不改它，也不装脚本。"""
        import runpy
        from unittest.mock import patch

        install = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))['install']
        dest = Path(self.dest)
        (dest / 'settings.json').write_text('{}')
        other = os.getuid() + 1
        with patch.dict(install.__globals__, report=lambda *args: None), patch('os.getuid', lambda: other), \
                self.assertRaisesRegex(OSError, '不是本人的普通文件'):
            install(Path(REPO), dest, None, ['statusline-command.sh'], configure=True)
        self.assertEqual((dest / 'settings.json').read_text(), '{}')
        self.assertEqual(os.listdir(dest), ['settings.json'])

    def test_configure_keeps_settings_mode_and_creates_new_private(self):
        settings = Path(self.dest) / 'settings.json'
        for mode in (0o644, 0o640):
            with self.subTest(mode=oct(mode)):
                for f in Path(self.dest).glob('settings.json*'):
                    f.unlink()
                settings.write_text('{}')
                settings.chmod(mode)
                r = self.run_sh('--configure')
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(settings.stat().st_mode & 0o777, mode)
                backup, = Path(self.dest).glob('settings.json.bak.*')
                self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        settings.unlink()
        r = self.run_sh('--configure')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)

    def test_manage_survives_non_utf8_stdout_and_still_runs_plugin_step(self):
        """stdout / stderr 是 latin-1 时，主栏装完后 print 中文不能抛 UnicodeEncodeError、
        插件步骤要照常执行（用假 claude 记录调用）。manage.py 正式是 python3 -I 调用，
        这里不带 -I 才能让 PYTHONIOENCODING 生效，等价于非 UTF-8 locale。"""
        bindir = os.path.join(self.d, 'fakebin')
        os.makedirs(bindir)
        log = os.path.join(self.d, 'claude.log')
        fake = os.path.join(bindir, 'claude')
        with open(fake, 'w') as f:
            f.write('#!/bin/sh\necho "$*" >> "$FAKE_CLAUDE_LOG"\n'
                    'case "$1" in --version) echo "2.1.346 (Claude Code)";; *) echo "[]";; esac\n')
        os.chmod(fake, 0o755)
        env = dict(self.env, PYTHONIOENCODING='latin-1', FAKE_CLAUDE_LOG=log,
                   PATH=bindir + os.pathsep + os.environ['PATH'])
        r = subprocess.run(['python3', os.path.join(REPO, 'tools', 'manage.py'), 'bash', 'update', 'both'],
                           capture_output=True, env=env, timeout=120)
        self.assertNotIn(b'UnicodeEncodeError', r.stderr)
        self.assertIn('主栏成功'.encode('utf-8'), r.stdout)
        with open(log) as f:
            self.assertIn('--version', f.read(), '插件步骤没有执行')

    def test_reinstall_replaces_dangling_panel_symlink(self):
        """面板脚本在 DEST 里是断链时，普通重装也要把它换成新副本（-L 判断）；
        否则它悄悄停在坏链接，直到 --check 才报。"""
        self.assertEqual(self.run_sh('--with-subagent').returncode, 0)
        panel = os.path.join(self.dest, 'subagent-statusline.sh')
        os.unlink(panel)
        os.symlink(os.path.join(self.d, 'gone'), panel)
        r = self.run_sh()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(panel) and not os.path.islink(panel),
                        '重装没有把断链换成普通文件')
        with open(panel) as f, open(os.path.join(REPO, 'src', 'subagent-statusline.sh')) as g:
            self.assertEqual(f.read(), g.read(), '重装没有更新面板脚本')

    def test_with_conf_does_not_follow_dangling_symlink(self):
        """配置路径是断链时（-L 判断），--with-conf 不能顺着链接把示例配置写到目标位置。"""
        target = os.path.join(self.d, 'elsewhere.conf')
        conf = os.path.join(self.cfg, 'claude-statusline.conf')
        os.symlink(target, conf)
        r = self.run_sh('--with-conf')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(target), '顺着断链写了配置目标')
        self.assertTrue(os.path.islink(conf), '断链被换成了普通文件')

    def test_invalid_settings_json_is_not_reported_as_unconfigured(self):
        """settings.json 解析失败时说它坏了，而不是引导用户再粘贴一个已经有的键。"""
        with open(os.path.join(self.dest, 'settings.json'), 'w') as f:
            f.write('{"statusLine": {"type": "command", "command": "bash x"},}\n')
        for args, rc in (((), 0), (('--check',), 1)):
            r = self.run_sh(*args)
            self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
            self.assertIn('不是合法 JSON', r.stdout, args)
            self.assertNotIn('尚未配置', r.stdout, args)
            self.assertNotIn('未指向', r.stdout, args)

    def test_check_rejects_config_dir_default_pointing_elsewhere(self):
        """${CLAUDE_CONFIG_DIR:-/别处} 在变量未设时跑的是别处的脚本，不能当成指向已安装副本。"""
        self.assertEqual(self.run_sh().returncode, 0)
        s = {'statusLine': {'type': 'command',
                            'command': 'bash "${CLAUDE_CONFIG_DIR:-/opt/stale}/statusline-command.sh"'}}
        r = self.run_sh('--check', settings=s)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn('路径不是已安装副本', r.stdout)
        s['statusLine']['command'] = 'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"'
        self.assertEqual(self.run_sh('--check', settings=s).returncode, 0, '建议写法被误判')

    def test_directory_symlink_is_refused_without_writing_inside_it(self):
        target = os.path.join(self.d, 'directory')
        os.mkdir(target)
        os.symlink(target, os.path.join(self.dest, 'statusline-command.sh'))
        r = self.run_sh()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(os.listdir(target), [])

    def test_reinstall_preserves_each_backup_from_the_same_second(self):
        b = os.path.join(self.d, 'bin')
        os.mkdir(b)
        date = os.path.join(b, 'date')
        with open(date, 'w') as f:
            f.write('#!/bin/sh\necho 20260101000000\n')
        os.chmod(date, 0o755)
        env = dict(self.env, PATH=b + os.pathsep + self.env['PATH'])
        name = 'statusline-command.sh'
        for previous in ('first', 'second'):
            with open(os.path.join(self.dest, name), 'w') as f:
                f.write(previous)
            self.assertEqual(self.run_sh(env=env).returncode, 0)
        contents = []
        for backup in os.listdir(self.dest):
            if backup.startswith(name + '.bak.'):
                with open(os.path.join(self.dest, backup)) as f:
                    contents.append(f.read())
        self.assertCountEqual(contents, ['first', 'second'])

    def test_only_contents_git_does_not_have_are_backed_up(self):
        """旧副本是仓库里有过的版本就不留 .bak，更新与回滚都一样；手改过的照旧留一份（12-29 用户裁定）。
        没有 git 时无从判断，也照旧留。"""
        repo, dest = Path(self.d, 'repo'), Path(self.dest)
        repo.mkdir()
        shutil.copy(INSTALL, repo)
        for part in ('src', 'tools'):
            shutil.copytree(os.path.join(REPO, part), repo / part)
        scripts = ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py', 'statusline-history.py')

        def commit(message):
            for args in (('init', '-q'), ('add', '-A'), ('commit', '-qm', message)):
                subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
                               check=True, capture_output=True, env=sandbox_git_env(self.env), timeout=60)

        def next_version(message):   # 相当于 git pull 到下一版：每个脚本都变
            for name in scripts:
                with (repo / 'src' / name).open('a') as f:
                    f.write(f'# {message}\n')
            commit(message)

        def install(*args, **env):
            r = subprocess.run(['bash', repo / 'install.sh', *args], capture_output=True, text=True,
                               env=dict(self.env, **env), timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return sorted(p.name.split('.bak.')[0] for p in dest.glob('*.bak.*'))

        commit('first')
        self.assertEqual(install(), [])
        next_version('second')
        self.assertEqual(install(), [], '更新留下了备份')
        self.assertEqual(install('--manage', 'rollback', 'main'), [], '回滚留下了备份')
        theme = dest / 'statusline-theme.py'
        self.assertNotIn('# second', theme.read_text())
        with theme.open('a') as f:
            f.write('# 手改\n')
        edited = theme.read_text()
        self.assertEqual(install(), ['statusline-theme.py'])
        backup, = dest.glob('*.bak.*')
        self.assertEqual(backup.read_text(), edited)
        backup.unlink()
        next_version('third')
        self.assertEqual(install(PATH=self.minimal_path(omit=('git',))), sorted(scripts))

    def test_fifo_script_is_reported_without_reading_or_overwriting_it(self):
        path = os.path.join(self.dest, 'statusline-tokens.py')
        os.mkfifo(path)
        for args in ((), ('--check',), ('--doctor',)):
            r = self.run_sh(*args)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn('不是普通文件', r.stdout + r.stderr)
            self.assertTrue(os.path.exists(path) and not os.path.isfile(path))

    def test_check_requires_a_single_settings_object(self):
        self.run_sh()
        with open(os.path.join(self.dest, 'settings.json'), 'w') as f:
            f.write(json.dumps(self.cmds(False)) + '\n{}')
        self.assertNotEqual(self.run_sh('--check').returncode, 0)

    def test_check_accepts_config_dir_with_trailing_slash(self):
        env = dict(self.env, CLAUDE_CONFIG_DIR=self.dest + '//')
        self.assertEqual(self.run_sh(env=env).returncode, 0)
        r = self.run_sh('--check', settings=self.cmds(sub=False), env=env)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_points_to_rejects_dir_suffix_and_parent_prefix(self):
        """同名目录后接子路径与父目录前缀均不能误判为 rc=0 指向已安装副本。"""
        self.assertEqual(self.points_to(f'bash {self.dest}/statusline-command.sh/other.sh', self.dest), 1)
        self.assertEqual(self.points_to(f'bash /tmp/backup{self.dest}/statusline-command.sh', self.dest), 2)
        self.assertEqual(self.points_to('bash /backup${CLAUDE_CONFIG_DIR}/statusline-command.sh', self.dest), 2)
        # 引号归一化只合并同一个路径段，不能被 /x- 前缀或子目录骗过
        self.assertEqual(self.points_to(f'bash "{self.dest}/x-statusline-command.sh"', self.dest), 2)
        self.assertEqual(self.points_to(f'bash "{self.dest}/sub"/statusline-command.sh', self.dest), 2)

    def test_points_to_accepts_quoted_and_redundant_path_forms(self):
        """shell 里等价的写法（引号、//、/./、嵌套花括号）都要判成指向已安装副本。"""
        dest = self.dest
        for cmd in (f'bash "{dest}"/statusline-command.sh',
                    f'bash "{os.path.join(self.d, "claude")}"/statusline-command.sh',
                    f'bash {dest}//statusline-command.sh',
                    f'bash {dest}/./statusline-command.sh',
                    'bash "$CLAUDE_CONFIG_DIR"/statusline-command.sh',
                    'bash "${CLAUDE_CONFIG_DIR:-${HOME}/.claude}/statusline-command.sh"'):
            self.assertEqual(self.points_to(cmd, dest), 0, cmd)
        # 目标目录自己带 // 或 /./（CLAUDE_CONFIG_DIR="$TMPDIR/x"，而 macOS 的 TMPDIR 以 / 结尾）：
        # 只折叠命令那一侧的话，原样照抄的命令反而对不上
        for odd in (dest.replace('/claude', '//claude'), dest.replace('/claude', '/./claude')):
            self.assertNotEqual(odd, dest)
            self.assertEqual(self.points_to(f'bash {odd}/statusline-command.sh', odd), 0, odd)
            self.assertEqual(self.points_to(f'bash {dest}/statusline-command.sh', odd), 0, odd)

    def test_install_refuses_directory_target_and_check_handles_missing_jq(self):
        """目标位置是目录时拒绝覆盖；缺少 jq 时 --check 报缺依赖而不是误报 JSON 语法错误。"""
        os.makedirs(os.path.join(self.dest, 'statusline-command.sh'))
        r = self.run_sh()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('是目录', r.stderr)
        os.rmdir(os.path.join(self.dest, 'statusline-command.sh'))
        self.assertEqual(self.run_sh().returncode, 0)
        b = os.path.join(self.d, 'nojq')
        os.makedirs(b)
        for n in ('bash', 'cmp', 'sed', 'dirname'):
            p = shutil.which(n)
            if p:
                os.symlink(p, os.path.join(b, n))
        r = self.run_sh('--check', settings=self.cmds(sub=False), env=dict(self.env, PATH=b))
        self.assertEqual(r.returncode, 1)
        self.assertIn('缺少依赖 jq', r.stdout)
        self.assertNotIn('不是合法 JSON', r.stdout)

    def test_commands_are_private_by_default(self):
        self.assertEqual(self.run_sh().returncode, 0)
        s = self.cmds(sub=False)
        s['statusLine']['command'] = 'curl --cookie sid=private-sentinel /other/statusline-command.sh'
        for args in ((), ('--check',), ('--doctor',), ('--uninstall',)):
            r = self.run_sh(*args, settings=s)
            self.assertNotIn('private-sentinel', r.stdout + r.stderr)
            self.assertNotIn('/other/', r.stdout + r.stderr)

    def test_check_scrubs_credentials_from_settings_command(self):
        """--check --verbose 会把 settings 里的命令行打给用户照着修；命令里写着 ANTHROPIC_API_KEY=…
        时不能把密钥原样贴出来（doctor 对同一行会抹成 ***）。"""
        self.assertEqual(self.run_sh().returncode, 0)
        secret = 'sk-ant-api03-SECRETabcdef123456'
        s = self.cmds(sub=False)
        s['statusLine']['command'] = f'ANTHROPIC_API_KEY={secret} bash {self.dest}/statusline-command.sh'
        r = self.run_sh('--check', '--verbose', settings=s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stdout)
        # 安装模式同样会打印同一行
        r = self.run_sh('--verbose', settings=s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stdout)

    def test_uninstall_scrubs_credentials_from_settings_command(self):
        """卸载提示里也会带出「路径不是安装副本」的命令行：同样要先抹凭据。"""
        self.assertEqual(self.run_sh().returncode, 0)
        secret = 'sk-ant-api03-SECRETabcdef123456'
        s = self.cmds(sub=False)
        s['statusLine']['command'] = f'ANTHROPIC_API_KEY={secret} bash statusline-command.sh'
        r = self.run_sh('--uninstall', '--verbose', settings=s)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stderr)

    def test_doctor_must_be_the_first_argument(self):
        """--doctor 只在第一个参数时是别名（其余参数原样交给 tools/doctor.sh）；排在别的参数后面
        要明说原因，而不是报「未知参数」，退出码 2（12-10）。"""
        for args in (('--with-conf', '--doctor'), ('--check', '--doctor')):
            with self.subTest(args=args):
                r = self.run_sh(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn('--doctor 必须是第一个参数', r.stderr)
                self.assertNotIn('未知参数', r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'statusline-command.sh')), '报错前不能装任何东西')
        self.assertIn('--doctor 必须是第一个参数', self.run_sh('--help').stdout, '--help 要同步这句')

    def test_unknown_argument_exits_2(self):
        r = self.run_sh('--no-such-option')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('未知参数', r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'statusline-command.sh')))

    def test_check_reports_dangling_settings_symlink_as_broken(self):
        """settings.json 是断开的符号链接：-e 为假，只判 -e 会当成「没有 settings」报尚未配置，
        把一个坏掉的配置说成没配置（引导用户再粘贴一遍）。要像对待解析失败那样如实说它坏了。"""
        self.assertEqual(self.run_sh().returncode, 0)
        os.symlink(os.path.join(self.d, 'gone.json'), os.path.join(self.dest, 'settings.json'))
        r = self.run_sh('--check')
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('不是合法 JSON', r.stdout + r.stderr)
        self.assertNotIn('尚未配置', r.stdout + r.stderr)

    def test_uninstall_does_not_block_on_fifo_target(self):
        """已安装的「副本」是 FIFO：cmp -s 会阻塞在读它上（没有写端就永远不返回）。卸载必须先判
        不是普通文件就当「与仓库不同」处理：不加 --force 保留并报告，加了才删。subprocess 带 timeout，
        超时后杀整个进程组，不留下卡住的 cmp。"""
        import signal
        self.assertEqual(self.run_sh().returncode, 0)
        fifo = os.path.join(self.dest, 'statusline-tokens.py')
        os.unlink(fifo)
        os.mkfifo(fifo)

        def run(*args):
            p = subprocess.Popen(['bash', INSTALL, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=self.env, start_new_session=True)
            try:
                out, err = p.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.communicate()
                self.fail(f'卸载 {args} 阻塞在 FIFO 上（cmp 读它）')
            return p.returncode, out, err

        rc, out, err = run('--uninstall')
        self.assertEqual(rc, 1, out + err)
        self.assertIn('statusline-tokens.py', err)
        self.assertTrue(os.path.exists(fifo), '没加 --force 不能删')
        rc, out, err = run('--uninstall', '--force')
        self.assertEqual(rc, 0, out + err)
        self.assertFalse(os.path.lexists(fifo))

    def test_check_and_uninstall_are_mutually_exclusive(self):
        """--check 承诺不改任何文件；与 --uninstall 同时给出时必须拒绝（退出 2），
        结果不能取决于哪个参数排在最后。"""
        self.assertEqual(self.run_sh().returncode, 0)
        installed = os.path.join(self.dest, 'statusline-command.sh')
        for args in (('--check', '--uninstall'), ('--uninstall', '--check')):
            with self.subTest(args=args):
                r = self.run_sh(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn('互斥', r.stderr)
                self.assertTrue(os.path.exists(installed), f'{args} 把已安装副本删了')

    def test_unusable_target_refuses_before_touching_installed_copies(self):
        """某个目标路径是目录 / 非普通文件时整体拒绝（12-01 用户裁定）：逐个处理的话前面的
        文件已经覆盖、到这个才失败，主脚本与助手版本错开。"""
        dst = os.path.join(self.dest, 'statusline-command.sh')
        with open(dst, 'w') as f:
            f.write('OLD-COPY\n')
        os.makedirs(os.path.join(self.dest, 'statusline-theme.py'))   # 排在主脚本之后
        r = self.run_sh()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('是目录', r.stderr)
        self.assertIn('未安装任何副本', r.stderr)
        with open(dst) as f:
            self.assertEqual(f.read(), 'OLD-COPY\n', '目标不可用时改动了别的已安装副本')
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'statusline-tokens.py')))
        self.assertFalse([n for n in os.listdir(self.dest) if '.bak.' in n], '留下了备份')

    def test_missing_source_file_refuses_before_touching_installed_copies(self):
        """src/ 缺文件时不能半装：cmp -s 对缺失的源返回 2（被当成「不同」），会先备份、
        再 cp 失败，留下半装状态和一个多余的 .bak。现在循环开始前整体拒绝、退出 1。"""
        repo = os.path.join(self.d, 'repo')
        os.makedirs(os.path.join(repo, 'src'))
        os.makedirs(os.path.join(repo, 'tools', 'lib'))
        shutil.copy(INSTALL, os.path.join(repo, 'install.sh'))
        for lib in ('version.sh', 'points_to.sh', 'scrub.sh'):
            shutil.copy(os.path.join(REPO, 'tools', 'lib', lib),
                        os.path.join(repo, 'tools', 'lib', lib))
        for f in ('statusline-command.sh', 'statusline-tokens.py'):   # 故意缺 statusline-theme.py
            shutil.copy(os.path.join(REPO, 'src', f), os.path.join(repo, 'src', f))
        dst = os.path.join(self.dest, 'statusline-command.sh')
        with open(dst, 'w') as f:
            f.write('OLD-COPY\n')
        r = subprocess.run(['bash', os.path.join(repo, 'install.sh')], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('缺少源文件', r.stderr)
        self.assertIn('statusline-theme.py', r.stderr)
        with open(dst) as f:
            self.assertEqual(f.read(), 'OLD-COPY\n', '缺源文件时改动了已安装副本')
        self.assertFalse([n for n in os.listdir(self.dest)
                          if n.startswith('statusline-command.sh.bak.')],
                         '缺源文件时留下了备份')
        self.assertFalse(os.path.exists(os.path.join(self.dest, 'statusline-theme.py')))

    def test_missing_requested_config_template_does_not_partly_install(self):
        repo = os.path.join(self.d, 'repo')
        os.mkdir(repo)
        shutil.copy(INSTALL, repo)
        for part in ('src', 'tools'):
            os.symlink(os.path.join(REPO, part), os.path.join(repo, part))
        command = ['bash', os.path.join(repo, 'install.sh'), '--with-conf']
        r = subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(os.listdir(self.dest), [])
        with open(os.path.join(self.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = nord\n')
        r = subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_unwritable_config_destination_preserves_installed_scripts(self):
        dst = os.path.join(self.dest, 'statusline-command.sh')
        with open(dst, 'w') as f:
            f.write('old copy\n')
        r = self.run_sh('--with-conf', env=dict(self.env, XDG_CONFIG_HOME=dst))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(os.listdir(self.dest), ['statusline-command.sh'])
        with open(dst) as f:
            self.assertEqual(f.read(), 'old copy\n')

    def test_config_created_during_install_is_preserved(self):
        bindir = self.minimal_path(omit=('mkdir',))
        mkdir = os.path.join(bindir, 'mkdir')
        with open(mkdir, 'w') as f:
            f.write('#!/bin/sh\n"$REAL_MKDIR" "$@" || exit 1\n'
                    'if [ "$2" = "$XDG_CONFIG_HOME" ]; then\n'
                    '  echo "theme = nord" > "$2/claude-statusline.conf"\nfi\n')
        os.chmod(mkdir, 0o755)
        r = self.run_sh('--with-conf', env=dict(self.env, PATH=bindir, REAL_MKDIR=shutil.which('mkdir')))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.cfg, 'claude-statusline.conf')) as f:
            self.assertEqual(f.read(), 'theme = nord\n')

    def test_config_created_between_check_and_write_is_preserved(self):
        """确认配置不存在之后、写入示例之前，用户的配置出现了：不覆盖它。"""
        import runpy
        from unittest.mock import patch

        install = runpy.run_path(os.path.join(REPO, 'tools/lib/install_files.py'))['install']
        cfg = Path(self.cfg) / 'claude-statusline.conf'
        real = tempfile.TemporaryDirectory
        messages = []

        def user_writes_first(*args, **kwargs):
            if kwargs.get('dir') == cfg.parent:
                cfg.write_text('theme = nord\n')
            return real(*args, **kwargs)

        with patch.dict(install.__globals__, report=lambda message, stream=None: messages.append(message)), \
                patch('tempfile.TemporaryDirectory', user_writes_first):
            install(Path(REPO), Path(self.dest), cfg, ['statusline-command.sh'])
        self.assertEqual(cfg.read_text(), 'theme = nord\n')
        self.assertIn(f'  配置已存在，未覆盖：{cfg}', messages)
        self.assertEqual(os.listdir(self.cfg), ['claude-statusline.conf'])

    def repo_copy(self):
        """把安装器要用到的部分复制成一份可改动的仓库（src / config 是真副本，可以 chmod）。"""
        repo = os.path.join(self.d, 'repo')
        os.mkdir(repo)
        shutil.copy(INSTALL, repo)
        for part in ('src', 'config'):
            shutil.copytree(os.path.join(REPO, part), os.path.join(repo, part),
                            ignore=shutil.ignore_patterns('__pycache__'))
        os.symlink(os.path.join(REPO, 'tools'), os.path.join(repo, 'tools'))
        return repo

    def test_install_and_uninstall_protect_source_directory(self):
        repo = self.repo_copy()
        src = os.path.join(repo, 'src')
        alias = os.path.join(repo, 'alias')
        os.symlink(src, alias)
        before = {f: os.stat(os.path.join(src, f)).st_ino for f in os.listdir(src)}
        for dest in (src, alias, os.path.join(src, '..', 'src')):
            for args in ([], ['--uninstall'], ['--uninstall', '--force']):
                r = subprocess.run(['bash', os.path.join(repo, 'install.sh'), *args],
                                   env=dict(self.env, CLAUDE_CONFIG_DIR=dest),
                                   capture_output=True, text=True, timeout=20)
                self.assertEqual(r.returncode, 1, (dest, args, r.stdout))
                self.assertIn('src', r.stderr)
                self.assertEqual({f: os.stat(os.path.join(src, f)).st_ino for f in os.listdir(src)}, before)

    def test_manage_refuses_when_install_dir_is_the_source_directory(self):
        """安装目录就是仓库 src：--manage 在动任何东西之前拒绝。"""
        repo = self.repo_copy()
        # manage.py 按自身解析后的位置认仓库，tools 要真复制一份
        tools = os.path.join(repo, 'tools')
        os.unlink(tools)
        shutil.copytree(os.path.join(REPO, 'tools'), tools, ignore=shutil.ignore_patterns('__pycache__'))
        src = os.path.join(repo, 'src')
        before = sorted(os.listdir(src))
        env = dict(self.env, CLAUDE_CONFIG_DIR=src, PATH=self.minimal_path())   # PATH 里没有 claude
        for args in (('rollback', 'main'), ('install', 'plugin')):
            with self.subTest(args=args):
                r = subprocess.run(['bash', os.path.join(repo, 'install.sh'), '--manage', *args],
                                   env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn('安装目录与源码相同', r.stderr)
                self.assertEqual(sorted(os.listdir(src)), before)

    def test_non_regular_renderer_is_rejected_before_version_probe(self):
        repo = self.repo_copy()
        renderer = os.path.join(repo, 'src', 'statusline-command.sh')
        os.unlink(renderer)
        os.mkfifo(renderer)
        r = subprocess.run(['bash', os.path.join(repo, 'install.sh')], env=self.env,
                           capture_output=True, text=True, timeout=5)
        self.assertEqual(r.returncode, 1)
        self.assertIn('缺少源文件', r.stderr)
        self.assertEqual(os.listdir(self.dest), [])

    @unittest.skipIf(os.geteuid() == 0, 'root 读得了 000 的文件')
    def test_unreadable_source_file_refuses_before_installing_anything(self):
        """源文件在但不可读：只判 -f 的话前面几个照装、到它才 cp 失败，留下主脚本与助手错开的半装。"""
        repo = self.repo_copy()
        bad = os.path.join(repo, 'src', 'statusline-theme.py')
        os.chmod(bad, 0o000)
        r = subprocess.run(['bash', os.path.join(repo, 'install.sh')], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('statusline-theme.py', r.stderr)
        self.assertIn('未安装任何副本', r.stderr)
        self.assertEqual(os.listdir(self.dest), [], '源文件不可读时仍装了部分副本')

    @unittest.skipIf(os.geteuid() == 0, 'root 读得了 000 的文件')
    def test_unreadable_config_template_installs_nothing_and_creates_no_config_dir(self):
        """--with-conf 而示例配置不可读：要在动任何东西之前拒绝，脚本不装、配置目录也不建。"""
        repo = self.repo_copy()
        example = os.path.join(repo, 'config', 'claude-statusline.conf.example')
        os.chmod(example, 0o000)
        cfg = os.path.join(self.d, 'no-such-cfg')
        r = subprocess.run(['bash', os.path.join(repo, 'install.sh'), '--with-conf'],
                           capture_output=True, text=True, timeout=60,
                           env=dict(self.env, XDG_CONFIG_HOME=cfg))
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('示例配置', r.stderr)
        self.assertEqual(os.listdir(self.dest), [], '示例配置不可读时仍装了副本')
        self.assertFalse(os.path.lexists(cfg), '示例配置不可读时仍建了配置目录')

    def test_with_conf_does_not_import_modules_from_cwd_or_pythonpath(self):
        """`python3 -` 的 sys.path[0] 是当前目录：cwd 里的 pathlib.py / types.py / operator.py 不能被
        当成标准库执行。-I 同时不认 PYTHONPATH，那里的 sitecustomize.py 也不能在写配置的那次 python 里跑。"""
        evil = os.path.join(self.d, 'evil')
        os.mkdir(evil)
        marker = os.path.join(self.d, 'executed')
        for name in ('pathlib', 'types', 'operator'):
            with open(os.path.join(evil, name + '.py'), 'w') as f:
                f.write(f'open({marker!r}, "a").write({name!r} + "\\n")\nraise SystemExit(7)\n')
        # 只记写配置那一次（argv[0] 是 install_files.py 路径）：依赖检查里的 python3 -c 不在本用例范围内
        with open(os.path.join(evil, 'sitecustomize.py'), 'w') as f:
            f.write('import sys\nif sys.argv[0].endswith("install_files.py"):\n'
                    f'    open({marker!r}, "a").write("sitecustomize\\n")\n')
        r = subprocess.run(['bash', INSTALL, '--with-conf'], cwd=evil, capture_output=True,
                           text=True, timeout=60, env=dict(self.env, PYTHONPATH=evil))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(marker), '执行了 cwd / PYTHONPATH 里的伪造模块')
        self.assertIn('已写入示例配置', r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.cfg, 'claude-statusline.conf')))
        self.assertTrue(os.path.isfile(os.path.join(self.dest, 'statusline-command.sh')))

    def test_with_conf_survives_non_utf8_locale(self):
        """非 UTF-8 的输出编码下 Python 打印中文会抛 UnicodeEncodeError：配置已写、脚本却没装。"""
        env = dict(self.env, PYTHONIOENCODING='ascii', PYTHONUTF8='0')
        locales = subprocess.run(['locale', '-a'], capture_output=True, text=True,
                                 errors='replace', timeout=60).stdout.split()
        if 'en_US.ISO8859-1' in locales:
            env['LC_ALL'] = 'en_US.ISO8859-1'
        r = subprocess.run(['bash', INSTALL, '--with-conf'], capture_output=True, env=env, timeout=60)
        out = r.stdout.decode('utf-8', 'replace')
        self.assertEqual(r.returncode, 0, out + r.stderr.decode('utf-8', 'replace'))
        self.assertIn('已写入示例配置', out)
        self.assertTrue(os.path.isfile(os.path.join(self.cfg, 'claude-statusline.conf')))
        for f in ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py'):
            self.assertTrue(os.path.isfile(os.path.join(self.dest, f)), f)

    def test_with_conf_mode_is_644_capped_by_umask(self):
        """按 0666 创建的话 umask 000 时配置对所有人可写；应是 0644 再过 umask。"""
        for umask, want in (('000', 0o644), ('022', 0o644), ('077', 0o600)):
            with self.subTest(umask=umask):
                cfg = os.path.join(self.d, 'cfg-' + umask)
                r = subprocess.run(['bash', '-c', 'umask "$1"; exec bash "$2" --with-conf',
                                    '_', umask, INSTALL], capture_output=True, text=True,
                                   timeout=60, env=dict(self.env, XDG_CONFIG_HOME=cfg))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                mode = os.stat(os.path.join(cfg, 'claude-statusline.conf')).st_mode & 0o777
                self.assertEqual(mode, want, oct(mode))

    def test_installed_files_are_executable(self):
        """安装副本要能直接执行；漏掉 chmod 时两个 .py 助手会保持源码的 0644。"""
        self.assertEqual(self.run_sh('--with-subagent').returncode, 0)
        for f in ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py',
                  'subagent-statusline.sh'):
            p = os.path.join(self.dest, f)
            self.assertTrue(os.stat(p).st_mode & 0o111, f'{f} 没有执行位')

    def test_missing_git_warns_but_does_not_block_install(self):
        """git 只影响分支 / 目录状态项：缺了提示一句照常安装、退出 0，与 doctor 的 WARN 一致。"""
        r = self.run_sh(env=dict(self.env, PATH=self.minimal_path(omit=('git',))))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('未找到 git', r.stderr)
        for f in ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py'):
            self.assertTrue(os.path.isfile(os.path.join(self.dest, f)), f)

    def test_check_does_not_dump_non_string_command(self):
        """statusLine.command 是数组 / 对象时 jq -r 会打印多行 JSON；提示里不能出现这堆垃圾。"""
        self.assertEqual(self.run_sh().returncode, 0)
        s = self.cmds(sub=False)
        s['statusLine']['command'] = ['bash', f'{self.dest}/statusline-command.sh']
        r = self.run_sh('--check', settings=s)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn('"bash",', r.stdout)
        self.assertNotIn('\n  "', r.stdout)


class VerGe(unittest.TestCase):
    """tools/lib/version.sh 的直接单元测试（安装器与 doctor 共用）。"""

    CASES = [
        ('1.6', '1.6', True),              # 相等也必须通过（次级比较写成 -gt 会在这里挂）
        ('1.5', '1.6', False),
        ('1.6.1', '1.6', True),
        ('jq-1.8.1-dirty', '1.6', True),
        ('1.7rc1', '1.6', True),           # jq 真发布过预发布版，不能拒
        ('1.7rc2', '1.7', True),
        ('10.0', '9.9', True),             # 按数值而不是字典序
        ('', '1.6', False),
    ]

    def test_matrix_under_shipped_and_system_bash(self):
        shells = ['bash']
        if os.path.exists('/bin/bash'):
            shells.append('/bin/bash')     # macOS 自带 3.2：同一份脚本要能跑
        for sh in shells:
            for a, b, want in self.CASES:
                with self.subTest(shell=sh, a=a, b=b):
                    r = subprocess.run([sh, '-c', '. "$1"; ver_ge "$2" "$3"',
                                        '_', VERSION_LIB, a, b],
                                       capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0 if want else 1, r.stderr)


if __name__ == '__main__':
    unittest.main()
