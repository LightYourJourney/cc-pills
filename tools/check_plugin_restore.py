"""Isolated CLI integration test with a synthetic older manifest, never touch a real profile."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        env = dict(HOME=tmp, TMPDIR=tmp, PATH=os.environ['PATH'], DISABLE_AUTOUPDATER='1',
                   CLAUDE_CONFIG_DIR=str(home / 'profile'), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        old = home / 'old'
        for part in ('.claude-plugin', 'mods/agent-row'):
            shutil.copytree(ROOT / part, old / part)
        (old / 'tools').mkdir()
        for part in ('install.sh', 'tools/manage.py'):
            shutil.copyfile(ROOT / part, old / part)
        manifest = old / 'mods/agent-row/.claude-plugin/plugin.json'
        data = json.loads(manifest.read_text())
        current = data['version']
        data['version'] = '0.0.1'
        manifest.write_text(json.dumps(data))
        for source, action, expected in [(old, 'install', data['version']), (ROOT, 'update', current),
                                         (ROOT, 'rollback', data['version'])]:
            subprocess.run(['bash', source / 'install.sh', '--manage', action, 'plugin'],
                           cwd=tmp, env=env, timeout=120, check=True)
            result = subprocess.check_output(['claude', 'plugin', 'list', '--json'], cwd=tmp, env=env, timeout=30)
            row, = [p for p in json.loads(result) if p['id'] == 'cc-pills-agent-row@cc-pills']
            if row['version'] != expected or not row['enabled'] or row['scope'] != 'user':
                raise ValueError('unexpected AgentRow version, scope or activation')


if __name__ == '__main__':
    main()
