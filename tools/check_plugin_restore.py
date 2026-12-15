"""Install, upgrade and roll back the actual v1.5.0 AgentRow in an isolated profile."""
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# v1.5.0 shipped 0.1.11 before the tag-only row fix; seed its unchanged release
# files, not a current hook with a downgraded manifest. Pin the commit, not the tag.
LEGACY = '1c353d8e55b48966de18ed39ef8848a4f808d01a'
PLUGIN = Path('mods/agent-row')


def git(env, *args):
    return subprocess.check_output(['git', *args], cwd=ROOT, env=env, timeout=30)


def export_release(dest, ref, env):
    data = git(env, 'archive', ref, '.claude-plugin', str(PLUGIN), 'install.sh', 'tools/manage.py')
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            path = dest / member.name
            if not path.resolve().is_relative_to(dest.resolve()):
                raise ValueError('invalid path in release archive')
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(archive.extractfile(member).read())
            else:
                raise ValueError('release archive must not contain links or special files')


def version(root):
    return json.loads((root / PLUGIN / '.claude-plugin/plugin.json').read_text(encoding='utf-8'))['version']


def shipped_plugin(root):
    return {
        path.relative_to(root): path.read_bytes()
        for dir_ in (root / '.claude-plugin', root / PLUGIN)
        for path in dir_.rglob('*')
        if path.is_file() and not path.name.endswith(('.test.ts', '.test.tsx'))
        and path.name != 'display-cases.ts'
    }


def check_release_bump(previous):
    # A test-only edit need not change a user-facing plugin version.
    old = tuple(map(int, version(previous).split('.')))
    new = tuple(map(int, version(ROOT).split('.')))
    if new < old or (new == old and shipped_plugin(previous) != shipped_plugin(ROOT)):
        raise ValueError('AgentRow runtime changed since the previous release: bump the plugin version')


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        env = dict(HOME=tmp, TMPDIR=tmp, PATH=os.environ['PATH'], DISABLE_AUTOUPDATER='1',
                   GIT_CONFIG_NOSYSTEM='1', CLAUDE_CONFIG_DIR=str(home / 'profile'),
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        # First-parent ancestor only: do not compare a tagged HEAD to itself.
        # The plugin CI checkout fetches full history once; no moving remote queries here.
        prior_ref = git(env, 'describe', '--first-parent', '--tags', '--abbrev=0',
                        '--match', 'v[0-9]*', 'HEAD^').decode().strip()
        prior = home / 'prior'
        export_release(prior, prior_ref, env)
        check_release_bump(prior)

        legacy = home / 'legacy'
        export_release(legacy, LEGACY, env)
        for action, source, expected in [('install', legacy, legacy), ('update', ROOT, ROOT),
                                         ('rollback', ROOT, legacy)]:
            subprocess.run(['bash', source / 'install.sh', '--manage', action, 'plugin'],
                           cwd=tmp, env=env, timeout=120, check=True)
            result = subprocess.check_output(['claude', 'plugin', 'list', '--json'],
                                             cwd=tmp, env=env, timeout=30)
            row, = [p for p in json.loads(result) if p['id'] == 'cc-pills-agent-row@cc-pills']
            if row['version'] != version(expected) or not row['enabled'] or row['scope'] != 'user':
                raise ValueError(f'{action}: unexpected AgentRow version, scope or activation')
            # The actual CLI cache bytes (not merely local market or manifest) must switch.
            hook = Path('hooks/register.tsx')
            installed_hook = (Path(row['installPath']) / hook).resolve()
            if not installed_hook.is_relative_to((home / 'profile').resolve()):
                raise ValueError(f'{action}: plugin was installed outside the isolated profile')
            if installed_hook.read_bytes() != (expected / PLUGIN / hook).read_bytes():
                raise ValueError(f'{action}: the installed AgentRow hook is not from the expected release')


if __name__ == '__main__':
    main()
