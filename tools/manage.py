"""One entry point, independent commit and recovery for each component."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
DEST = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').absolute()
PLUGIN = 'cc-pills-agent-row'
ID = PLUGIN + '@cc-pills'
VERIFIED = {'2.1.346'}
RECOVERY = ('自动恢复仅适用于已验证的 CLI 和本工具管理的本地市场。'
            '其他安装请用 claude plugin list --json 核对版本，在原市场选择上一版来源，'
            '确认后运行 claude plugin update cc-pills-agent-row@cc-pills --scope user，再重启核验。')


def cli(*args):
    return subprocess.check_output(['claude', *args], text=True, timeout=90, cwd=DEST,
                                   env=dict(os.environ, CLAUDE_CONFIG_DIR=str(DEST), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1'))


def installed():
    matches = [p for p in json.loads(cli('plugin', 'list', '--json')) if p['id'] == ID]
    if matches and (len(matches) != 1 or matches[0].get('scope') != 'user'):
        raise ValueError('存在其它作用域的 AgentRow，请先核对安装范围')
    return matches[0] if matches else {}


def version(root):
    manifest = root / 'mods/agent-row/.claude-plugin/plugin.json'
    doc = json.loads(manifest.read_text(encoding='utf-8'))
    if doc['name'] != PLUGIN or not re.fullmatch(r'\d+\.\d+\.\d+', doc['version']):
        raise ValueError('AgentRow 清单不完整')
    return doc['version']


def verify(expected, enabled):
    row = installed()
    if row.get('version') != expected or row.get('enabled') != enabled:
        raise ValueError('插件版本或启用状态未通过核验')


def settings_doc():
    """Read settings.json without blocking on FIFOs or devices (O_NONBLOCK + regular-file check)."""
    path = DEST / 'settings.json'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError('无法读取 settings.json，确认旧 bash 面板是否已停用后再安装 AgentRow')
    try:
        info = os.fstat(fd)
    except OSError:
        os.close(fd)
        raise ValueError('无法读取 settings.json，确认旧 bash 面板是否已停用后再安装 AgentRow')
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise ValueError('settings.json 不是普通文件，无法确认旧 bash 面板是否已停用后再安装 AgentRow')
    try:
        with os.fdopen(fd, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        raise ValueError('无法读取 settings.json，确认旧 bash 面板是否已停用后再安装 AgentRow')


def plugin(action):
    left = []
    if os.path.lexists(DEST / 'subagent-statusline.sh'):
        left.append(f'删除 {DEST / "subagent-statusline.sh"}')
    doc = settings_doc()
    if doc is not None and not isinstance(doc, dict):
        raise ValueError('settings.json 不是 JSON 对象，确认旧 bash 面板是否已停用后再安装 AgentRow')
    if isinstance(doc, dict) and doc.get('subagentStatusLine') is not None:
        left.append('从 settings.json 删掉 subagentStatusLine')
    if left:
        raise ValueError('旧 bash 面板与 AgentRow 会同时画两行，先停用旧面板：' + '，'.join(left))
    release = cli('--version').split()[0]
    if release not in VERIFIED:
        raise ValueError(f'Claude Code {release} 未通过本地市场切换验证。{RECOVERY}')
    root = DEST / '.cc-pills-agent-row'
    market, previous = root / 'market', root / 'previous'
    registered = [m for m in json.loads(cli('plugin', 'marketplace', 'list', '--json'))
                  if m.get('name') == 'cc-pills']
    if registered and (len(registered) != 1 or registered[0].get('source') != 'directory'
                       or Path(registered[0]['path']).resolve() != market.resolve()):
        raise ValueError('检测到外部管理的同名市场，保留原设置。' + RECOVERY)
    active = installed()
    if active and (not registered or active.get('version') != version(market)):
        raise ValueError('安装与本地市场不一致。' + RECOVERY)
    if action == 'rollback' and (not active or not previous.is_dir()):
        raise ValueError('没有上一次插件快照。' + RECOVERY)
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('插件快照目录不安全')
    for folder in (market, previous):
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise ValueError('插件市场路径异常')
    source = previous if action == 'rollback' else REPO
    expected = version(source)
    if active and expected == active['version']:
        print(f'AgentRow 已是 {expected}')
        return
    enabled = active.get('enabled', True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        new, old = Path(tmp) / 'new', Path(tmp) / 'old'
        for part in ('.claude-plugin', 'mods/agent-row'):
            folder = source / part
            if folder.is_symlink() or any(p.is_symlink() for p in folder.rglob('*')):
                raise ValueError('市场快照不能包含符号链接')
            shutil.copytree(folder, new / part)
        if market.exists():
            market.rename(old)
        try:
            new.rename(market)
            if active:
                cli('plugin', 'update', ID, '--scope', 'user')
            else:
                cli('plugin', 'install', PLUGIN, '--marketplace', str(market), '--scope', 'user')
            verify(expected, enabled)
            if old.exists() and active:
                if previous.exists():
                    previous.rename(Path(tmp) / 'retired')
                old.rename(previous)
        except BaseException:
            # Never edit Claude's cache. The CLI performs any downgrade and verification.
            if old.exists():
                if market.exists():
                    market.rename(Path(tmp) / 'failed')
                old.rename(market)
                if active:
                    cli('plugin', 'update', ID, '--scope', 'user')
                    verify(active['version'], enabled)
            raise
    print(f'AgentRow {expected} 已核验，重启 Claude Code 后生效')


def main():
    # 非 UTF-8 的 locale 下 print 中文会抛 UnicodeEncodeError，主栏装完后插件步骤就不执行了
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    parser = argparse.ArgumentParser()
    parser.add_argument('bash')
    parser.add_argument('action', choices=['install', 'update', 'rollback'])
    parser.add_argument('target', choices=['main', 'plugin', 'both'])
    parser.add_argument('--configure', action='store_true')
    args = parser.parse_args()
    if args.configure and (args.target == 'plugin' or args.action == 'rollback'):
        parser.error('--configure 只适用于安装或更新主栏')
    if DEST.resolve() == (REPO / 'src').resolve():
        parser.error('安装目录与源码相同')
    DEST.mkdir(mode=0o700, parents=True, exist_ok=True)
    failed = False
    if args.target in ('main', 'both'):
        if args.action == 'rollback':
            cmd = [sys.executable, '-I', REPO / 'tools/lib/install_files.py', REPO, DEST, '--rollback']
        else:
            cmd = [args.bash, REPO / 'install.sh'] + (['--configure'] if args.configure else [])
        result = subprocess.run(cmd)
        failed = result.returncode != 0
        print('主栏失败' if failed else '主栏成功', flush=True)
    if args.target in ('plugin', 'both'):
        try:
            with os.fdopen(os.open(DEST / '.cc-pills-agent-row.lock',
                                   os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR | os.O_NONBLOCK, 0o600), 'r+') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                plugin(args.action)
        except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError) as error:
            print(f'AgentRow 失败，主栏结果保留。{error}', file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
