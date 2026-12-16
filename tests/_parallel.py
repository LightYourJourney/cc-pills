"""并行跑测试：把各模块的用例按轮转切成 N 片，每片一个 `python3 -m unittest` 进程。

每个渲染用例本来就在独立沙箱里（私有缓存根、XDG 配置、HOME、隔离的 git 配置），
彼此不共享状态，可以并行。
对时序敏感的模块（tokens 的共享时间预算、subagent 的并发抢锁）在并行段之后串行跑，
免得被别的分片抢 CPU 而误报。用法见 run_tests.sh。
"""
import concurrent.futures
import os
import re
import subprocess
import sys
import unittest


def _mods(name, default):
    """模块列表可用环境变量覆盖（逗号分隔）：test_parallel 拿临时目录里的假模块跑本文件的两道守卫。
    未设时就是原先写死的列表。"""
    v = os.environ.get(name)
    return [m for m in v.split(',') if m] if v is not None else default


PARALLEL = _mods('CCP_PARALLEL', ['test_render', 'test_theme', 'test_cache',
                                  'test_freshness', 'test_install', 'test_doctor', 'test_parallel',
                                  'test_infra', 'test_compat'])
SERIAL = _mods('CCP_SERIAL', ['test_tokens', 'test_accounting', 'test_subagent', 'test_state_files'])


def test_ids(mods):
    """模块里全部用例的 id。导入时 `sys.exit(0)` 之类的 SystemExit 会穿过 loadTestsFromNames、
    让整个汇总以 0 退出（什么都没跑也是绿的），所以在这里接住、按导入失败处理。"""
    out = []

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                out.append(t.id())
    try:
        walk(unittest.defaultTestLoader.loadTestsFromNames(mods))
    except SystemExit as e:
        raise ImportError(f'导入测试模块时退出（SystemExit {e.code!r}）：{" ".join(mods)}') from None
    return out


def run(ids):
    try:
        r = subprocess.run([sys.executable, '-m', 'unittest', *ids],
                           capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired as e:
        # 某一片挂住时直接抛出会丢掉汇总行，CI 里看不出还有哪些片跑完了。记为该片失败照常汇总。
        return 1, f'分片超时（{len(ids)} 项，上限 600 s）：{e}\n'
    return r.returncode, r.stderr + r.stdout


def tally(text):
    """unittest 输出末尾的「Ran N tests」与「(skipped=M)」→ (N, M)。"""
    ran = re.search(r'^Ran (\d+) test', text, re.M)
    skipped = re.search(r'skipped=(\d+)', text)
    return int(ran.group(1)) if ran else 0, int(skipped.group(1)) if skipped else 0


def main():
    # 模块列表被环境变量覆盖时（test_parallel 用假模块跑守卫）不扫目录：那里验的不是归段
    if 'CCP_PARALLEL' not in os.environ and 'CCP_SERIAL' not in os.environ:
        here = os.path.dirname(os.path.abspath(__file__))
        found = {f[:-3] for f in os.listdir(here) if f.startswith('test_') and f.endswith('.py')}
        missing = found - set(PARALLEL) - set(SERIAL)
        if missing:                            # 新加的模块必须归到某一段，不能被静默漏跑
            print(f'未归段的测试模块：{" ".join(sorted(missing))}（加进 _parallel.py 的 PARALLEL 或 SERIAL）')
            return 1
    if os.environ.get('CCPILLS_SERIAL') == '1':   # 全部串行 = 一片，走同一套汇总
        jobs = 1
    else:
        try:
            jobs = int(os.environ.get('CCPILLS_JOBS') or min(os.cpu_count() or 2, 8))
            if jobs < 1:
                raise ValueError
        except ValueError:
            print('CCPILLS_JOBS 必须是正整数', file=sys.stderr)
            return 2
    try:
        ids, serial_n = test_ids(PARALLEL), len(test_ids(SERIAL))
    except ImportError as e:
        print(e)
        return 1
    jobs = min(jobs, len(ids))
    shards = [ids[i::jobs] for i in range(jobs)]
    print(f'并行段：{len(ids)} 项，{len(shards)} 片', flush=True)
    if shards:
        with concurrent.futures.ThreadPoolExecutor(len(shards)) as ex:
            results = list(ex.map(run, shards))
    else:
        results = []                    # 并行段模块全为空：ThreadPoolExecutor(0) 会抛 ValueError
    print(f'串行段：{", ".join(SERIAL)}', flush=True)
    if SERIAL:
        results.append(run(SERIAL))
    rc = total = skipped = 0
    for code, text in results:
        n, k = tally(text)
        total += n
        skipped += k
        if code:
            rc = 1
            print(text, flush=True)
    # 各片实际跑的项数之和必须等于分出去的：用例里 os._exit(0) 之类会让一片提前以 0 退出，
    # 只看返回码就把没跑的用例当成通过
    if rc == 0 and total != len(ids) + serial_n:
        rc = 1
        print(f'实际跑了 {total} 项，应为 {len(ids) + serial_n} 项（有分片提前退出）', flush=True)
    # 跳过数要打出来：成功时不打印 unittest 原文，CI 日志里只能靠这一行看出有没有用例被跳过
    print(f'共 {total} 项，跳过 {skipped} 项：{"OK" if rc == 0 else "FAILED"}', flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
