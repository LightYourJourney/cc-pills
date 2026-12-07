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
                        XDG_CONFIG_HOME=self.cfg)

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
        for s in ('--with-subagent', '--with-conf', '--check', '--uninstall', '覆盖前把旧副本'):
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

    def points_to(self, cmd, dest, env=None):
        r = subprocess.run(['bash', '-c', '. "$1"; points_to "$2" statusline-command.sh "$3"; echo $?',
                            '_', os.path.join(REPO, 'tools', 'lib', 'points_to.sh'), cmd, dest],
                           capture_output=True, text=True, env=env or self.env, timeout=30)
        return int(r.stdout)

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

    def test_points_to_is_fast_on_long_commands(self):
        """20000 字符、大量空白 / 引号混合的命令：逐字符扫描在 /bin/bash 3.2 + UTF-8 下要十几秒
        （命令里没有脚本名时 doctor 也被拖到一分钟）。现在按片段跳读；timeout 给 10 s，
        避免慢机器误报，同时旧实现（>10 s）会被这条用例抓住。"""
        if not os.path.exists('/bin/bash'):
            self.skipTest('没有 /bin/bash')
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

    def test_installer_refuses_bash_3_2(self):
        """安装器自己要在 bash ≥ 4.2 下跑（渲染脚本用到关联数组等）：macOS 自带的 /bin/bash 是 3.2，
        直接拒绝、提示换新版 bash，且一个副本都不装。/bin/bash 不是 3.x 的机器上无从构造，跳过。"""
        if not os.path.exists('/bin/bash'):
            self.skipTest('没有 /bin/bash')
        ver = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        if ver != '3':
            self.skipTest(f'/bin/bash 主版本是 {ver}，不是 3.x')
        r = subprocess.run(['/bin/bash', INSTALL, '--with-subagent'], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('需要 bash', r.stderr)
        self.assertEqual(os.listdir(self.dest), [], '版本不够时不应安装任何副本')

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

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_backup_failure_keeps_the_local_copy(self):
        """备份失败还照样覆盖，用户对已安装副本的改动就没了。"""
        self.assertEqual(self.run_sh().returncode, 0)
        dst = os.path.join(self.dest, 'statusline-command.sh')
        with open(dst, 'a') as f:
            f.write('# 本地改动\n')
        os.chmod(dst, 0o000)                    # 读不了 → 备份失败
        r = self.run_sh()
        os.chmod(dst, 0o644)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(dst) as f:
            self.assertIn('# 本地改动', f.read(), '备份失败后仍覆盖了本地改动')
        self.assertFalse([n for n in os.listdir(self.dest) if '.bak.' in n],
                         '备份失败留下了空的 .bak 残留')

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

    def test_check_scrubs_credentials_from_settings_command(self):
        """--check 会把 settings 里的命令行打给用户照着修；命令里写着 ANTHROPIC_API_KEY=…
        时不能把密钥原样贴出来（doctor 对同一行会抹成 ***）。"""
        self.assertEqual(self.run_sh().returncode, 0)
        secret = 'sk-ant-api03-SECRETabcdef123456'
        s = self.cmds(sub=False)
        s['statusLine']['command'] = f'ANTHROPIC_API_KEY={secret} bash {self.dest}/statusline-command.sh'
        r = self.run_sh('--check', settings=s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stdout)
        # 安装模式同样会打印同一行
        r = self.run_sh(settings=s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stdout)

    def test_uninstall_scrubs_credentials_from_settings_command(self):
        """卸载提示里也会带出「路径不是安装副本」的命令行：同样要先抹凭据。"""
        self.assertEqual(self.run_sh().returncode, 0)
        secret = 'sk-ant-api03-SECRETabcdef123456'
        s = self.cmds(sub=False)
        s['statusLine']['command'] = f'ANTHROPIC_API_KEY={secret} bash statusline-command.sh'
        r = self.run_sh('--uninstall', settings=s)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stderr)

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
        # 只记写配置那一次（argv[0] 是 -）：依赖检查里的 python3 -c 不在本用例范围内
        with open(os.path.join(evil, 'sitecustomize.py'), 'w') as f:
            f.write('import sys\nif sys.argv[:1] == ["-"]:\n'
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
