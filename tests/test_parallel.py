"""tests/_parallel.py 的几道守卫（用临时目录里的假模块跑真的 _parallel.py）。

  - 模块导入时 `sys.exit(0)`：SystemExit 会穿过 loadTestsFromNames，不接住的话汇总以 0 退出、
    「什么都没跑」也显示成绿；
  - 用例里 `os._exit(0)`：分片提前以 0 退出，只看返回码会把没跑的用例当成通过；
  - 分片里有用例失败：汇总必须是 FAILED、返回 1；
  - 目录里有没归段的 test_*.py：直接失败，不能静默漏跑。

假模块放在临时目录，靠 CCP_PARALLEL / CCP_SERIAL 指定；子进程的 cwd / PYTHONPATH 指向临时目录
与 tests 目录，HOME 等也指向临时目录，不碰本机的任何配置。归段检查扫的是 _parallel.py 所在的
目录、且设了 CCP_* 就不做，所以那一条把 _parallel.py 拷进临时目录、不设 CCP_* 来跑。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import _parallel

TESTS = os.path.dirname(os.path.abspath(__file__))
RUNNER = os.path.join(TESTS, '_parallel.py')

# 正常模块：并行段放一个两项的，串行段再放一个一项的
OK_PAR = '''\
import unittest


class Ok(unittest.TestCase):
    def test_a(self):
        self.assertTrue(True)

    def test_b(self):
        self.assertTrue(True)
'''

OK_SER = '''\
import unittest


class One(unittest.TestCase):
    def test_only(self):
        pass
'''

# 导入时就退出：test_ids 里不接住 SystemExit，整个汇总会以 0 退出
IMPORT_EXIT = '''\
import sys

sys.exit(0)
'''

# 用例里调用 os._exit(0)：这一片（含还没跑的 test_c）提前以 0 退出，Ran 行也就没了
MID_EXIT = '''\
import os
import unittest


class Mid(unittest.TestCase):
    def test_a(self):
        pass

    def test_b(self):
        os._exit(0)

    def test_c(self):
        pass
'''

# 一项通过、一项失败：项数对得上，能把这一片判成失败的只有它的返回码
FAILING = '''\
import unittest


class Bad(unittest.TestCase):
    def test_ok(self):
        pass

    def test_bad(self):
        self.fail('fake-failure-marker')
'''


class Guards(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-par-')
        for name, body in [('test_fake_ok_par.py', OK_PAR), ('test_fake_ok_ser.py', OK_SER),
                           ('test_fake_import_exit.py', IMPORT_EXIT), ('test_fake_midexit.py', MID_EXIT),
                           ('test_fake_failing.py', FAILING)]:
            with open(os.path.join(self.d, name), 'w') as f:
                f.write(body)
        self.env = dict(os.environ,
                        HOME=self.d, CLAUDE_CONFIG_DIR=os.path.join(self.d, 'cfg'),
                        PYTHONPATH=os.pathsep.join([self.d, TESTS]),
                        CCPILLS_JOBS='1')
        self.env.pop('CCPILLS_SERIAL', None)   # 外层若全量串行，这里也不受影响（本来就一片）

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def par(self, parallel, serial='test_fake_ok_ser'):
        env = dict(self.env, CCP_PARALLEL=parallel, CCP_SERIAL=serial)
        r = subprocess.run([sys.executable, RUNNER], cwd=self.d, env=env,
                           capture_output=True, text=True, timeout=180)
        return r.returncode, r.stdout + r.stderr

    def test_import_exit_counts_as_failure(self):
        """导入时 sys.exit(0)：必须报成导入失败（返回非 0），不能静默当绿。"""
        rc, out = self.par('test_fake_import_exit')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('导入测试模块时退出', out)

    def test_shard_early_exit_counts_as_failure(self):
        """分片里 os._exit(0)：各片实跑项数之和对不上，必须报出来。"""
        rc, out = self.par('test_fake_midexit')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('有分片提前退出', out)
        self.assertIn('应为 4 项', out)          # 并行 3 项 + 串行 1 项

    def test_normal_modules_pass(self):
        """正例：两块正常模块的项数刚好对上，返回 0。"""
        rc, out = self.par('test_fake_ok_par')
        self.assertEqual(rc, 0, out)
        self.assertIn('共 3 项，跳过 0 项：OK', out)

    def test_empty_serial_selection_skips_discovery(self):
        # 无参数的 unittest 会自动发现当前目录里的其它模块。
        for name in ('test_fake_import_exit.py', 'test_fake_midexit.py', 'test_fake_failing.py'):
            os.unlink(os.path.join(self.d, name))
        rc, out = self.par('test_fake_ok_par', serial='')
        self.assertEqual(rc, 0, out)
        self.assertIn('共 2 项，跳过 0 项：OK', out)

    def test_failing_shard_fails_the_run(self):
        """分片里有用例失败：汇总行是 FAILED、返回 1，并把那一片的 unittest 原文打出来。"""
        rc, out = self.par('test_fake_failing')
        self.assertEqual(rc, 1, out)
        self.assertIn('共 3 项，跳过 0 项：FAILED', out)   # 并行 2 项 + 串行 1 项，项数是对得上的
        self.assertIn('fake-failure-marker', out)
        self.assertNotIn('有分片提前退出', out)

    def test_unclassified_module_fails_before_running(self):
        """目录里有 test_*.py 没归进 PARALLEL / SERIAL：直接失败并点名，一项都不跑。
        归了段的名字（各取一个，内容是假的）不在名单里。"""
        shutil.copy(RUNNER, os.path.join(self.d, '_parallel.py'))
        for name in (_parallel.PARALLEL[0], _parallel.SERIAL[0]):
            with open(os.path.join(self.d, name + '.py'), 'w') as f:
                f.write(OK_SER)
        fakes = sorted(f[:-3] for f in os.listdir(self.d) if f.startswith('test_fake_'))
        # PYTHONPATH 不带 tests 目录：就算这道检查失效，也导入不到真的测试模块、不会把整套测试跑起来
        env = dict(self.env, PYTHONPATH=self.d)
        env.pop('CCP_PARALLEL', None)
        env.pop('CCP_SERIAL', None)
        r = subprocess.run([sys.executable, os.path.join(self.d, '_parallel.py')], cwd=self.d, env=env,
                           capture_output=True, text=True, timeout=180)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        self.assertIn(f'未归段的测试模块：{" ".join(fakes)}（加进', out)
        self.assertNotIn('并行段', out)


if __name__ == '__main__':
    unittest.main()
