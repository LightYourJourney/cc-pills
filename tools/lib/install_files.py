"""Stage the entire install beside its destination, then replace each script atomically."""
import base64
import hashlib
import fcntl
import json
import os
import stat
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time


def report(message, stream=None):
    (stream or sys.stdout).buffer.write((message + '\n').encode('utf-8', 'backslashreplace'))


def identity(path):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return None
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_mode


def in_git(contents):
    """Whether this repository holds the same contents, so that replacing them loses nothing. No git means unknown."""
    blob = hashlib.sha1(b'blob %d\0' % len(contents) + contents, usedforsecurity=False).hexdigest()
    try:
        return subprocess.run(['git', '-C', Path(__file__).resolve().parents[2], 'cat-file', '-e', blob],
                              capture_output=True).returncode == 0
    except OSError:
        return False


def prepare(repo, dest, stage, names):
    entries = []
    for name in names:
        dst, new, old = dest / name, stage / name, stage / (name + '.old')
        shutil.copyfile(repo / 'src' / name, new)
        new.chmod(0o755)
        if dst.is_symlink():
            old.symlink_to(os.readlink(dst))
        elif dst.exists():
            if not dst.is_file():
                raise OSError(f'{dst} 不是普通文件')
            os.link(dst, old)
        before = identity(dst)
        if dst.is_file() and (contents := dst.read_bytes()) != new.read_bytes() and not in_git(contents):
            prefix = name + time.strftime('.bak.%Y%m%d%H%M%S.')
            fd, backup = tempfile.mkstemp(dir=dest, prefix=prefix)
            os.close(fd)
            try:
                shutil.copy2(dst, backup)
            except OSError:
                os.unlink(backup)
                raise
            report(f'  备份旧副本（仓库里没有这份内容）→ {backup}')
        entries.append((dst, new, old, before))
    return entries


def create_config(repo, cfg):
    if cfg is None:
        return None
    if os.path.lexists(cfg):
        report(f'  配置已存在，未覆盖：{cfg}')
        return None
    template = (repo / 'config/claude-statusline.conf.example').read_bytes()
    # Only expose the complete file. link() never overwrites a concurrent creation.
    with tempfile.TemporaryDirectory(dir=cfg.parent) as directory:
        new = Path(directory) / 'example'
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), 'wb') as out:
            out.write(template)
        before = identity(new)
        try:
            os.link(new, cfg)
        except FileExistsError:
            report(f'  配置已存在，未覆盖：{cfg}')
            return None
    return before, template


CORE = ('statusline-command.sh', 'statusline-tokens.py', 'statusline-theme.py')
HISTORY = 'statusline-history.py'
SCRIPTS = CORE + (HISTORY, 'subagent-statusline.sh')
SNAPSHOT = '.cc-pills-previous.json'
COMMAND = 'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"'
# Claude Code only re-runs an idle status line when refreshInterval is set. Countdowns and highlights need it.
STATUS_LINE = {'type': 'command', 'command': COMMAND, 'refreshInterval': 2}


def private_json(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8') as f:
        info = os.fstat(f.fileno())
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
            raise OSError(f'不是本人的普通文件：{path}')
        return json.load(f)


def settings_entry(dest, stage):
    path = dest / 'settings.json'
    if path.is_symlink():
        raise ValueError('settings.json 是符号链接，--configure 不改写它。去掉 --configure 再运行，按提示手动加入 statusLine')
    before = identity(path)
    try:
        obj = private_json(path) if before else {}
    except ValueError as error:
        raise ValueError(f'settings.json 不是合法 JSON，没有改动：{error}')
    if not isinstance(obj, dict):
        raise ValueError('settings.json 须为 JSON 对象')
    if 'statusLine' in obj:
        current = obj['statusLine']
        if isinstance(current, dict) and current.get('type') == 'command' and current.get('command') == COMMAND:
            return None
        raise ValueError('settings.json 里已有别的 statusLine，没有改动。要换成 cc-pills，'
                         '先从 settings.json 删掉 statusLine，再运行一次')
    obj['statusLine'] = STATUS_LINE
    new = stage / 'settings.json'
    new.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    new.chmod(stat.S_IMODE(before[4]) if before else 0o600)   # 已有文件保留权限位，新建才用 0600
    old = stage / 'settings.json.old'
    if before:
        os.link(path, old)
        fd, backup = tempfile.mkstemp(dir=dest, prefix='settings.json.bak.')
        with os.fdopen(fd, 'wb') as out:
            out.write(path.read_bytes())
        report(f'  已备份设置 → {backup}')
    return path, new, old, before


def checksum(contents):
    return hashlib.sha256(contents).hexdigest()


def complete_bundle(files):
    if not set(CORE) <= files.keys() <= set(SCRIPTS):
        return False
    if HISTORY in files:
        return True
    # v1.5.0 introduced the required history helper. A development build may
    # still have the old VERSION value after introducing the dependency.
    renderer, tokens = (files[name] for name in CORE[:2])
    versions = re.findall(rb'^VERSION=(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?=\s|$)', renderer, re.M)
    return (len(versions) == 1 and tuple(map(int, versions[0])) < (1, 5, 0)
            and all(HISTORY.encode('ascii') not in script for script in (renderer, tokens)))


def snapshot(dest, stage, names, remove):
    # A single private manifest is the commit point. Never snapshot settings or credentials.
    path = dest / SNAPSHOT
    previous = {}
    for name in names + remove:
        old = stage / (name + '.old')
        if old.is_symlink():
            path.unlink(missing_ok=True)
            return
        if old.exists():
            previous[name] = old.read_bytes()
    if not complete_bundle(previous):
        # A fresh install (also after uninstall) or a repaired partial install
        # must not revive a manifest from an earlier installation.
        path.unlink(missing_ok=True)
        return
    current = {name: (dest / name).read_bytes() for name in names}
    if previous == current:
        return  # A no-op reinstall preserves the last actual rollback point.
    new = stage / SNAPSHOT
    new.write_text(json.dumps(dict(
        previous={name: base64.b64encode(contents).decode('ascii') for name, contents in previous.items()},
        current={name: checksum(contents) for name, contents in current.items()},
        checksums={name: checksum(contents) for name, contents in previous.items()})), encoding='utf-8')
    new.chmod(0o600)
    os.replace(new, path)


def restore(dest):
    path = dest / SNAPSHOT
    if not path.exists():
        raise ValueError('没有可用的上一组主栏快照')
    data = private_json(path)
    previous, current = data['previous'], data['current']
    for group in (previous, current):
        if not isinstance(group, dict) or not set(CORE) <= group.keys() <= set(SCRIPTS):
            raise ValueError('快照不完整')
    # 面板脚本已被用户删掉（停用旧面板）：视为已停用，不装回来也不拒绝；悬空链接另算（lexists）
    panel = 'subagent-statusline.sh'
    if panel in current and not os.path.lexists(dest / panel):
        previous.pop(panel, None)
        current.pop(panel)
    live = {}
    for name in previous.keys() | current.keys():
        dst = dest / name
        if dst.is_symlink() or (name in current and not dst.is_file()) or (
                name not in current and dst.exists()):
            raise ValueError(f'{name} 已变化，拒绝覆盖')
        if name in current:
            live[name] = dst.read_bytes()
            if checksum(live[name]) != current[name]:
                raise ValueError(f'{name} 已变化，拒绝覆盖')
    if not complete_bundle(live):
        raise ValueError('当前主栏文件组不完整，拒绝回滚')
    decoded = {}
    for name, encoded in previous.items():
        contents = base64.b64decode(encoded, validate=True)
        if checksum(contents) != data['checksums'][name]:
            raise ValueError(f'快照校验失败：{name}')
        decoded[name] = contents
    if not complete_bundle(decoded):
        raise ValueError('上一组主栏快照不完整，拒绝回滚')
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        repo = Path(tmp)
        (repo / 'src').mkdir()
        for name, contents in decoded.items():
            (repo / 'src' / name).write_bytes(contents)
        install(repo, dest, None, list(decoded), remove=sorted(current.keys() - decoded.keys()))
    report('主栏已恢复到上一组安装副本，配置保持不变')


def install(repo, dest, cfg, names, configure=False, remove=None):
    remove = remove or []
    stage = Path(tempfile.mkdtemp(dir=dest, prefix='.cc-pills-'))
    applied = []
    created = None
    keep = False
    try:
        setting = settings_entry(dest, stage) if configure else None
        entries = prepare(repo, dest, stage, names)
        for name in remove:
            dst = dest / name
            old = stage / (name + '.old')
            os.link(dst, old)
            entries.append((dst, None, old, identity(dst)))
        if setting:
            entries.append(setting)
        created = create_config(repo, cfg)
        for dst, new, old, before in entries:
            if identity(dst) != before:
                raise OSError(f'安装期间目标有变化：{dst}')
            applied.append((dst, old, before, identity(new) if new else None))
            if new:
                os.replace(new, dst)
            else:
                dst.unlink()
        snapshot(dest, stage, names, remove)
    except BaseException:
        # 回滚途中再来一次 Ctrl-C 会留下混合版本：先忽略 SIGINT，回滚完恢复（非主线程里 signal 会抛 ValueError）
        try:
            previous_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
        except ValueError:
            previous_handler = None
        try:
            for dst, old, before, after in reversed(applied):
                try:
                    current = identity(dst)
                    if current == before:
                        continue
                    if current != after:
                        raise OSError('目标在安装期间被修改，保留现场')
                    if before is None:
                        dst.unlink()
                    else:
                        os.replace(old, dst)
                except OSError as error:
                    keep = True
                    report(f'回滚失败：{dst}，{error}，恢复目录 {stage}', sys.stderr)
            if created:
                before, template = created
                try:
                    if identity(cfg) == before and cfg.read_bytes() == template and identity(cfg) == before:
                        cfg.unlink()
                    elif os.path.lexists(cfg):
                        report(f'配置已变化，保留：{cfg}', sys.stderr)
                except OSError as error:
                    report(f'未能回滚示例配置：{error}', sys.stderr)
        finally:
            if previous_handler is not None:
                signal.signal(signal.SIGINT, previous_handler)
        raise
    finally:
        if not keep:
            shutil.rmtree(stage)
    if created:
        report(f'  已写入示例配置 → {cfg}')
    for name in names:
        report(f'  已安装 {name} → {dest / name}')
    for name in remove:
        report(f'  已删除 {name}（上一组安装里没有它）')
        if name == 'subagent-statusline.sh':
            report('  settings.json 的 subagentStatusLine 若仍指向它，请删掉该键')


if __name__ == '__main__':
    repo, dest, cfg, *names = sys.argv[1:]
    try:
        fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        if cfg == '--rollback' and not names:
            restore(Path(dest))
        else:
            configure = names and names[-1] == '--configure'
            install(Path(repo), Path(dest), Path(cfg) if cfg else None, names[:-1] if configure else names, configure)
    except (OSError, KeyboardInterrupt, ValueError, KeyError, TypeError) as error:
        report(f'安装失败：{error}', sys.stderr)
        sys.exit(1)
