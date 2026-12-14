"""Stage the entire install beside its destination, then replace each script atomically."""
import os
from pathlib import Path
import shutil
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
        if dst.is_file() and dst.read_bytes() != new.read_bytes():
            prefix = name + time.strftime('.bak.%Y%m%d%H%M%S.')
            fd, backup = tempfile.mkstemp(dir=dest, prefix=prefix)
            os.close(fd)
            try:
                shutil.copy2(dst, backup)
            except OSError:
                os.unlink(backup)
                raise
            report(f'  备份旧副本 → {backup}')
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


def install(repo, dest, cfg, names):
    stage = Path(tempfile.mkdtemp(dir=dest, prefix='.cc-pills-'))
    applied = []
    created = None
    keep = False
    try:
        entries = prepare(repo, dest, stage, names)
        created = create_config(repo, cfg)
        for dst, new, old, before in entries:
            if identity(dst) != before:
                raise OSError(f'安装期间目标有变化：{dst}')
            applied.append((dst, old, before, identity(new)))
            os.replace(new, dst)
    except BaseException:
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
        raise
    finally:
        if not keep:
            shutil.rmtree(stage)
    if created:
        report(f'  已写入示例配置 → {cfg}')
    for name in names:
        report(f'  已安装 {name} → {dest / name}')


if __name__ == '__main__':
    repo, dest, cfg, *names = sys.argv[1:]
    try:
        install(Path(repo), Path(dest), Path(cfg) if cfg else None, names)
    except (OSError, KeyboardInterrupt) as error:
        report(f'安装失败：{error}', sys.stderr)
        sys.exit(1)
