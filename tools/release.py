"""Check the main push workflow for this exact commit. Only --publish creates a tag."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
REPO = 'LightYourJourney/cc-pills'
REQUIRED = {'macos', 'linux', 'jq16', 'python39', 'bash42', 'contracts',
            'plugin-2.1.330', 'plugin-2.1.341', 'plugin-2.1.346'}


def run(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True, timeout=90).strip()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_ci(sha, workflow, jobs):
    require(workflow['head_sha'] == sha and workflow['head_branch'] == 'main'
            and workflow['event'] == 'push' and workflow['path'] == '.github/workflows/tests.yml',
            'CI 提交、分支或工作流不匹配')
    require(workflow['status'] == 'completed' and workflow['conclusion'] == 'success',
            'CI 尚未成功完成')
    passed = {job['name'] for job in jobs if job['head_sha'] == sha and job['status'] == 'completed'
              and job['conclusion'] == 'success'}
    require(REQUIRED <= passed, f'缺少通过的必要作业 {sorted(REQUIRED - passed)}')


def release(publish):
    require(run('git', 'branch', '--show-current') == 'main', '请在 main 发布')
    require(not run('git', 'status', '--porcelain'), '工作区有未提交的改动')
    sha = run('git', 'rev-parse', 'HEAD')
    for flag in ([], ['--push']):
        url = run('git', 'remote', 'get-url', *flag, 'origin').removesuffix('.git')
        require(url in (f'git@github.com:{REPO}', f'https://github.com/{REPO}'), 'origin 与目标仓库不匹配')
    source = run('git', 'show', sha + ':src/statusline-command.sh')
    versions = re.findall(r'^VERSION=(\d+\.\d+\.\d+)(?:\s|$)', source, re.M)
    require(len(versions) == 1, '找不到唯一发布版本')
    version = versions[0]
    tag = 'v' + version
    ref = 'refs/tags/' + tag
    api = f'repos/{REPO}/actions'
    runs = json.loads(run('gh', 'api', '--hostname', 'github.com',
                          f'{api}/workflows/tests.yml/runs?branch=main&event=push&head_sha={sha}&per_page=1'))
    require(runs['workflow_runs'], '未找到当前提交的 main push CI')
    workflow = runs['workflow_runs'][0]
    jobs = json.loads(run('gh', 'api', '--hostname', 'github.com',
                          f"{api}/runs/{workflow['id']}/attempts/{workflow['run_attempt']}/jobs?per_page=100"))
    verify_ci(sha, workflow, jobs['jobs'])
    remote = run('git', 'ls-remote', 'origin', 'refs/heads/main', ref)
    require(remote == sha + '\trefs/heads/main', '远端 main 已变化或远端标签已存在')
    require(run('git', 'rev-parse', 'HEAD') == sha, '本地提交已变化')
    print(f"验证通过 {tag} {sha} {workflow['html_url']}", flush=True)
    if publish:
        if run('git', 'tag', '--list', tag):
            require(run('git', 'cat-file', '-t', ref) == 'tag' and
                    run('git', 'rev-parse', ref + '^{}') == sha, '本地同名标签有冲突')
        else:
            run('git', 'tag', '-a', tag, sha, '-m', version)
        run('git', 'push', 'origin', ref)
        require(run('git', 'ls-remote', 'origin', ref + '^{}') == sha + '\t' + ref + '^{}',
                '远端标签校验失败')
        print(f'已推送并核验 {tag}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true')
    try:
        release(parser.parse_args().publish)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f'发布未完成 {error}')
