"""tools/doctor.sh：故障场景 → PASS / WARN / FAIL / SKIP / UNKNOWN。

每个用例都在临时 HOME / CLAUDE_CONFIG_DIR / XDG_CONFIG_HOME / TMPDIR 里跑：不碰线上安装、
不碰用户缓存、不读真实 CC Switch 库、不联网。依赖缺失与版本过低用临时 PATH 里的假可执行
文件模拟。先建一份「健康」安装，再逐项破坏——诊断工具最常见的毛病是误报，所以健康态
必须零 FAIL 也是用例之一。
"""
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from _util import (LOCALE, REPO, THEME, TOKENS, multibyte_locales, need_system_bash, run_facts, sandbox_git_env,
                   tok_line)

DOCTOR = os.path.join(REPO, 'tools', 'doctor.sh')
PAL_KEYS = ('P_NEU P_GIT P_MODEL P_CTX P_Q5 P_Q7 P_USD P_TAIL T_NEU T_SEC T_DIR T_GIT T_MODEL T_TER T_CRIT '
            'L_CTX L_QUOTA L_Q7 L_USD T_WARN T_BAD T_MUTED T_DIM '
            'F_CTX F_Q5 F_Q7 F_USD E_CTX E_Q5 E_Q7 E_USD B_CTX B_Q5 B_Q7 B_USD F_NEU E_NEU').split()
DOCTOR_LIB = os.path.join(REPO, 'tools', 'doctor')
INSTALL = os.path.join(REPO, 'install.sh')
SRC = os.path.join(REPO, 'src')
SCRUB_LIB = os.path.join(REPO, 'tools', 'lib', 'scrub.sh')

def doctor_sources():
    """入口 + 四组检查模块：契约测试要覆盖全部源码。"""
    return [DOCTOR] + sorted(glob.glob(os.path.join(DOCTOR_LIB, '*.sh')))
# 测试自身必须用真 bash 启动 doctor：PATH 会被换成假的，不能靠 PATH 解析
BASE_BASH = os.path.realpath(shutil.which('bash') or '/bin/bash')
BASE_PATH = os.environ.get('PATH', '/usr/bin:/bin')
STATUS = re.compile(r'^\[(PASS|WARN|FAIL|SKIP|UNKNOWN)\] (\S+) +(.*)$', re.M)


def run_scrub(text, bash=BASE_BASH, sed=None):
    """直接跑 tools/lib/scrub.sh 的 scrub()。sed 给路径时用临时 bin 里的同名软链替换系统 sed。"""
    env = dict(os.environ)
    tmp = None
    try:
        if sed:
            tmp = tempfile.mkdtemp(prefix='ccpills-sed-')
            os.symlink(sed, os.path.join(tmp, 'sed'))
            env['PATH'] = tmp + os.pathsep + env.get('PATH', '')
        return subprocess.run([bash, '-c', '. "$1"; printf \'%s\' "$2" | scrub',
                               '_', SCRUB_LIB, text],
                              capture_output=True, text=True, env=env, timeout=60).stdout
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def blocks_wal_ro(py):
    """py 链接的 SQLite 以 mode=ro 打不打得开「WAL 模式、没有旁文件」的库：macOS 自带的 python3
    链接苹果的 SQLite，打不开；标准 SQLite 会自己建旁文件。只在自己的临时目录里试。"""
    if not (py and os.access(py, os.X_OK)):
        return False
    d = tempfile.mkdtemp(prefix='ccpills-walq-')
    try:
        db = make_wal_db(os.path.join(d, 'p.db'))
        code = ('import sqlite3, sys\n'
                'try:\n'
                '    c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)\n'
                '    c.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()\n'
                '    print("ok")\n'
                'except sqlite3.Error:\n'
                '    print("blocked")\n')
        r = subprocess.run([py, '-I', '-c', code, db], capture_output=True, text=True, timeout=60)
        return r.stdout.strip() == 'blocked'
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        shutil.rmtree(d, ignore_errors=True)


def make_wal_db(db, setup=None):
    """建一个 WAL 模式、旁边没有 -wal / -shm 的库（CC Switch 退出后的样子）。苹果的 SQLite 关闭
    连接后会把旁文件留下，所以统一再删一遍。"""
    con = sqlite3.connect(db)
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('CREATE TABLE IF NOT EXISTS proxy_request_logs (x)')
    if setup:
        setup(con)
    con.commit()
    con.close()
    for suffix in ('-wal', '-shm'):
        if os.path.exists(db + suffix):
            os.unlink(db + suffix)
    with open(db, 'rb') as f:
        assert f.read(20)[18:20] == b'\x02\x02', '前提：库是 WAL 模式'
    return db


APPLE_PY = '/usr/bin/python3'       # macOS 自带（Xcode 命令行工具）的 python3，链接苹果的 SQLite


def read_const(name, path=os.path.join(SRC, 'statusline-command.sh')):
    """从渲染脚本读常量：doctor 里的同一数值由契约测试守护，不在测试里重复硬编码。"""
    with open(path) as f:
        m = re.search(rf'^{name}=(\d+)\s', f.read(), re.M)
    assert m, f'{path} 里没有 {name}'
    return m.group(1)


PALETTE_V = read_const('PALETTE_V')
THEME_TTL = int(read_const('THEME_TTL'))
TOK_STALE = int(read_const('TOK_STALE'))
STATUS_STALE = int(read_const('STATUS_STALE'))
LOCK_STALE = int(read_const('LOCK_STALE'))
CACHE_MAX_AGE = int(read_const('CACHE_MAX_AGE'))
PANEL_FAIL_STALE = int(read_const('PANEL_FAIL_STALE', DOCTOR))
FACTS_V = read_const('FACTS_V', DOCTOR)
# 面板写回失败的原因码 → doctor 文案里的关键词（集合由契约测试与两边源码对齐）
PANEL_FAIL_TEXT = {'busy': '抢锁超时', 'merge': '状态合并失败', 'tmp': '临时文件创建失败',
                   'write': '写入失败', 'mv': '替换失败'}


# 只实现 doctor 与渲染脚本用到的 GNU stat 写法（-c / -Lc 配 %a %Y %s）：%a 带 setgid 位，macOS 自带的
# stat -f %Lp 不带，在 macOS 上要靠它模拟 Linux
GNU_STAT = """#!{py}
import os, stat, sys
flag, fmt, *paths = [a for a in sys.argv[1:] if a != '--']
for p in paths:
    s = os.stat(p) if 'L' in flag else os.lstat(p)
    print(format(stat.S_IMODE(s.st_mode), 'o') if fmt == '%a'
          else {{'%Y': int(s.st_mtime), '%s': s.st_size}}[fmt])
"""


class DoctorSandbox:
    """临时 HOME + 临时配置目录 + 临时 TMPDIR。"""

    def __init__(self):
        self.d = tempfile.mkdtemp(prefix='ccpills-doctor-')
        self.home = os.path.join(self.d, 'home')
        self.dest = os.path.join(self.home, '.claude')
        self.cfg = os.path.join(self.d, 'xdg')
        self.tmp = os.path.join(self.d, 'tmp')
        for p in (self.home, self.dest, self.cfg, self.tmp):
            os.makedirs(p, exist_ok=True)
        self.cache = os.path.join(self.tmp, f'claude-sl-{os.getuid()}')
        self.env = {k: v for k, v in sandbox_git_env(os.environ).items()
                    if k not in ('TERM_PROGRAM', 'LC_TERMINAL', 'ITERM_PROFILE', 'CLAUDE_CONFIG_DIR',
                                 'CLAUDE_SL_TMP', 'CLAUDE_SUBAGENT_SL_STATE',
                                 'ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY')}
        self.env.update(HOME=self.home, TMPDIR=self.tmp, XDG_CONFIG_HOME=self.cfg,
                        PATH=BASE_PATH, COLORTERM='truecolor', TERM='xterm-256color')

    def close(self):
        shutil.rmtree(self.d, ignore_errors=True)

    # ── 运行 ────────────────────────────────────────────────────────────
    def run(self, *args, env=None):
        return subprocess.run([BASE_BASH, DOCTOR, *args], capture_output=True, text=True,
                              env=dict(self.env, **(env or {})), timeout=120)

    def check_install(self):
        return subprocess.run([BASE_BASH, INSTALL, '--check'], capture_output=True,
                              text=True, env=self.env, timeout=60)

    @staticmethod
    def checks(r):
        return {m.group(2): (m.group(1), m.group(3)) for m in STATUS.finditer(r.stdout)}

    def status(self, r, name):
        c = self.checks(r)
        assert name in c, f'输出里没有 {name}：\n{r.stdout}'
        return c[name][0]

    def detail(self, r, name):
        return self.checks(r)[name][1]

    # ── 造健康安装 ──────────────────────────────────────────────────────
    def install(self, subagent=True, settings=True):
        args = ['--with-subagent'] if subagent else []
        r = subprocess.run([BASE_BASH, INSTALL, *args], capture_output=True, text=True, env=self.env, timeout=60)
        assert r.returncode == 0, r.stderr
        if settings:
            s = {'statusLine': {'type': 'command',
                                'command': f'bash {self.dest}/statusline-command.sh'}}
            if subagent:
                s['subagentStatusLine'] = {'type': 'command',
                                           'command': f'bash {self.dest}/subagent-statusline.sh'}
            self.write_settings(s)

    def set_installed(self, body, name='statusline-command.sh'):
        """换掉已安装副本。body 是新内容，或「原文 → 新内容」的函数。"""
        p = os.path.join(self.dest, name)
        if callable(body):
            with open(p) as f:
                body = body(f.read())
        os.remove(p)
        with open(p, 'w') as f:
            f.write(body)

    def render_stub(self, body):
        """已安装副本换成「能正常自述（--facts），渲染却是 body」的脚本：冒烟只跑答得出自述的
        副本（答不出的不执行），所以占位 / 透传这类坏渲染要挂在真实的自述分支后面才测得到。"""
        def stub(src):
            i = src.index('if [ "${1:-}" = --facts ]')
            end = src.index('\nfi\n', i) + 4
            return src[:end] + re.sub(r'\A#!.*\n', '', body)
        self.set_installed(stub)

    def write_settings(self, obj):
        p = os.path.join(self.dest, 'settings.json')
        with open(p, 'w') as f:
            f.write(obj if isinstance(obj, str) else json.dumps(obj))

    def make_cache(self, mode=0o700, tok_age=0, theme_line=None, theme_age=0):
        os.makedirs(self.cache, exist_ok=True)
        os.chmod(self.cache, mode)
        if theme_line is not None:
            p = os.path.join(self.cache, 'claude-sl-theme-term-other.cache')
            with open(p, 'w') as f:
                # 渲染要用的键缺一个整份色板就不可用（12-10），所以写全；名单与 statusline-command.sh 的 PAL_KEYS 一致
                f.write(theme_line + '\nNAME=dracula\n' + ''.join(f'{k}=98;114;164\n' for k in PAL_KEYS))
            os.utime(p, (time.time() - theme_age, time.time() - theme_age))
            os.chmod(p, 0o600)
        if tok_age is not None:
            p = os.path.join(self.cache, 'claude-sl-tok-doctor.cache')
            with open(p, 'w') as f:
                f.write(tok_line(hit='98.0', msgs='12'))
            ts = os.path.join(self.cache, 'claude-sl-tok-doctor.cache.ts')
            with open(ts, 'w') as f:
                f.write(f'{int(time.time() - tok_age)}\n')
            for q in (p, ts):
                os.chmod(q, 0o600)
        return self.cache

    def make_ccswitch(self, rows=(), columns='full', wal=False):
        """建 CC Switch 库；rows=(id, app_type, is_current, [limit, [meta]])。
        wal=True：WAL 模式且旁边没有 -wal / -shm（CC Switch 退出后的样子）。

        columns: full（含 meta）/ no_meta（旧库缺 meta 列）/ minimal（只到 is_current）/
        None（不建 providers 表）。代理日志表只被 COUNT(*)，不需要具体列。
        """
        db = os.path.join(self.home, '.cc-switch', 'cc-switch.db')
        os.makedirs(os.path.dirname(db), exist_ok=True)
        if os.path.exists(db):
            os.unlink(db)
        if wal:
            make_wal_db(db)
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE IF NOT EXISTS proxy_request_logs (x)')
        if columns:
            cols = {
                'full': 'id TEXT, app_type TEXT, is_current INTEGER, limit_daily_usd REAL, meta TEXT',
                'no_meta': 'id TEXT, app_type TEXT, is_current INTEGER, limit_daily_usd REAL',
                'minimal': 'id TEXT, app_type TEXT, is_current INTEGER',
            }[columns]
            con.execute(f'CREATE TABLE providers ({cols})')
            for row in rows:
                con.execute('INSERT INTO providers VALUES (' + ','.join('?' * len(row)) + ')', row)
        con.commit()
        con.close()
        if wal:
            for suffix in ('-wal', '-shm'):
                if os.path.exists(db + suffix):
                    os.unlink(db + suffix)
        return db

    def use_ccswitch(self):
        with open(os.path.join(self.cfg, 'claude-statusline.conf'), 'a') as f:
            f.write('\ncost_source = ccswitch\n')

    def enable_status_page(self):
        with open(os.path.join(self.cfg, 'claude-statusline.conf'), 'a') as f:
            f.write('status_page = on\n')

    def healthy(self, relay=False, tok_age=0):
        """健康态：装好副本、settings 两个键、私有缓存目录、新鲜色板与 token 缓存。"""
        self.install()
        line = f'THEME=auto/12/tint/on/v{PALETTE_V}'
        self.make_cache(theme_line=line, tok_age=tok_age)
        env = {}
        if relay:
            self.use_ccswitch()
            env['ANTHROPIC_BASE_URL'] = 'https://relay.example/v1'
        return env

    def panel_path(self, suffix):
        """面板状态文件的伴生路径：suffix 为 .lock / .fail。"""
        return os.path.join(self.cache, f'claude-subagent-sl-{os.getuid()}.json{suffix}')

    def make_panel_fail(self, reason='busy', age=0, line=None):
        """写面板的写回失败标记（单行 "epoch 原因码"）：age 把时间戳拨回去，line 直接给整行。"""
        p = self.panel_path('.fail')
        with open(p, 'w') as f:
            f.write(line if line is not None else f'{int(time.time()) - age} {reason}\n')
        return p

    def minimal_path(self, extra=None):
        """只含常用工具的临时 bin（默认不含 jq / curl），用来模拟缺依赖。"""
        b = os.path.join(self.d, 'bin')
        os.makedirs(b, exist_ok=True)
        for n in ('bash', 'sh', 'python3', 'git', 'uname', 'sw_vers', 'stat', 'mktemp',
                  'rm', 'mv', 'mkdir', 'rmdir', 'chmod', 'cmp', 'cp', 'sed', 'grep', 'tr', 'cut',
                  'head', 'tail', 'sort', 'date', 'id', 'basename', 'dirname', 'cat', 'find',
                  'readlink', 'sleep', 'awk', 'env', 'wc', 'printf', 'test'):
            p = shutil.which(n)
            if p and not os.path.exists(os.path.join(b, n)):
                os.symlink(p, os.path.join(b, n))
        for name, body in (extra or {}).items():
            self.fake(b, name, body)
        return b

    @staticmethod
    def fake(b, name, body):
        """在临时 bin 里造一个假可执行文件。

        先 unlink 再写：minimal_path 会把真实工具**软链**进来，直接 open(p,'w') 会写穿
        符号链接、覆盖掉本机的真程序（开发本测试时真的踩过一次）。再加一道解析路径的
        守卫，让同样的错误不可能再发生。
        """
        p = os.path.join(b, name)
        b_real = os.path.realpath(b)
        if os.path.exists(p) or os.path.islink(p):
            os.unlink(p)
        assert os.path.realpath(os.path.dirname(p)) == b_real, f'拒绝写到临时 bin 之外：{p}'
        with open(p, 'w') as f:
            f.write(body)
        os.chmod(p, 0o755)
        return p


class Doctor(unittest.TestCase):
    def setUp(self):
        self.sb = DoctorSandbox()
        self.addCleanup(self.sb.close)

    # ── scrub 的直接单元测试（不经 doctor 的排版）────────────────────────
    def scrub_variants(self):
        """同一份 scrub 要在两种 bash、两种 sed 上给出一致结果。"""
        out = [('新版 bash + 系统 sed', BASE_BASH, None)]
        if os.path.exists('/bin/bash'):
            out.append(('/bin/bash + 系统 sed', '/bin/bash', None))
        gsed = shutil.which('gsed')
        if gsed:
            out.append(('新版 bash + GNU sed', BASE_BASH, gsed))
        return out

    def assert_scrub(self, text, present=(), absent=()):
        got = {name: run_scrub(text, bash=bash, sed=sed)
               for name, bash, sed in self.scrub_variants()}
        values = list(got.values())
        self.assertEqual(values, [values[0]] * len(values), f'各实现结果不一致：{got}')
        for s in present:
            self.assertIn(s, values[0], f'{s!r} 没有被保留：{values[0]!r}')
        for s in absent:
            self.assertNotIn(s, values[0], f'{s!r} 泄露了：{values[0]!r}')
        return values[0]

    # ── 健康态：诊断工具首先不能误报 ────────────────────────────────────
    def test_healthy_install_has_no_fail(self):
        env = self.sb.healthy()
        r = self.sb.run(env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        fails = [k for k, (s, _) in self.sb.checks(r).items() if s == 'FAIL']
        self.assertEqual(fails, [], r.stdout)
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS')

    def test_concatenated_settings_objects_fail_diagnosis(self):
        env = self.sb.healthy()
        with open(os.path.join(self.sb.dest, 'settings.json'), 'a') as f:
            f.write('\n{}')
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '安装/settings.json'), 'FAIL')

    def test_healthy_run_writes_nothing(self):
        """默认只读：除临时目录里的冒烟沙箱（跑完即删）外不落任何文件。"""
        env = self.sb.healthy()

        def snap():
            out = set()
            for root in (self.sb.home, self.sb.cfg, self.sb.tmp):
                for dp, dn, fn in os.walk(root):
                    for f in fn:
                        p = os.path.join(dp, f)
                        with open(p, 'rb') as fh:
                            out.add((p, hashlib.sha256(fh.read()).hexdigest()))
                    out.update(os.path.join(dp, d) + '/' for d in dn)
            return out

        before = snap()
        self.sb.run(env=env)
        self.assertEqual(snap(), before)

    # ── 1. 依赖缺失 / 版本过低 ──────────────────────────────────────────
    def test_missing_jq_is_fail(self):
        self.sb.install()
        r = self.sb.run(env={'PATH': self.sb.minimal_path()})
        self.assertEqual(self.sb.status(r, '环境/jq'), 'FAIL')
        self.assertEqual(r.returncode, 1)

    def test_old_jq_fails_install_and_diagnosis(self):
        """jq 版本不够时安装器必须整体拒绝，一个副本都不装（假 PATH 里补上 cp 等安装需要的
        命令，只让 jq 的版本不合格；否则是 cp 缺失让安装失败，删掉 miss=1 也测不出来）。"""
        b = self.sb.minimal_path()
        jq = shutil.which('jq')
        self.sb.fake(b, 'jq', f'#!/bin/sh\nif [ "$1" = --version ]; then echo jq-1.5; else exec "{jq}" "$@"; fi\n')
        env = dict(self.sb.env, PATH=b)
        r = subprocess.run([BASE_BASH, INSTALL], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('需要 jq ≥ 1.6', r.stderr)
        self.assertEqual(os.listdir(self.sb.dest), [], 'jq 版本不够时不应安装任何副本')
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '环境/jq'), 'FAIL')

    def test_low_python_is_fail(self):
        self.sb.healthy()                     # 缓存根存在，确保走的是版本分支而不是「根不可用」
        b = self.sb.minimal_path()
        self.sb.fake(b, 'python3', '#!/bin/sh\necho "Python 3.7.9"\n')
        r = self.sb.run(env={'PATH': b})
        self.assertEqual(self.sb.status(r, '环境/python3'), 'FAIL')
        self.assertIn('3.9', self.sb.detail(r, '环境/python3'))
        self.assertEqual(self.sb.status(r, '缓存/后台刷新'), 'SKIP')
        self.assertIn('3.7.9', self.sb.detail(r, '缓存/后台刷新'))

    def test_python_is_asked_where_the_helpers_start(self):
        """python3 可能是 pyenv / asdf 的垫片，按所在目录选解释器。助手从安装目录启动，所以诊断也在那里问，与运行诊断时
        所在的目录无关。垫片说「没装」时附原话，不能从报错里抠出版本号当成装好了。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')])
        b = self.sb.minimal_path()
        proj = os.path.join(self.sb.d, 'proj')
        os.makedirs(proj)

        def run(where, answer):
            self.sb.fake(b, 'python3', f'#!/bin/sh\ncase "$(pwd -P)/" in "{os.path.realpath(where)}/"*) {answer} ;; '
                                       f'esac\nexec "{sys.executable}" "$@"\n')
            return subprocess.run([BASE_BASH, DOCTOR], cwd=proj, env=dict(self.sb.env, **env, PATH=b),
                                  capture_output=True, text=True, timeout=120)
        missing = 'echo "version 3.12.1 is not installed" >&2; exit 1'
        r = run(proj, missing)
        self.assertEqual(self.sb.status(r, '环境/python3'), 'PASS', r.stdout)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS', r.stdout)
        r = run(self.sb.dest, missing)
        self.assertEqual(self.sb.status(r, '环境/python3'), 'FAIL', r.stdout)
        self.assertIn('version 3.12.1 is not installed', self.sb.detail(r, '环境/python3'))
        self.assertEqual(self.sb.status(r, '缓存/后台刷新'), 'SKIP')
        self.assertIn('无法运行', self.sb.detail(r, '缓存/后台刷新'))
        r = run(self.sb.dest, 'echo "Python 3.7.9"; exit 0')
        self.assertIn('3.7.9 低于最低', self.sb.detail(r, '环境/python3'))
        # 安装目录还没建：与安装器一样退到家目录问，仍与运行诊断时所在的目录无关
        env['CLAUDE_CONFIG_DIR'] = os.path.join(self.sb.d, 'not-yet')
        for where, want in ((proj, 'PASS'), (self.sb.home, 'FAIL')):
            r = run(where, missing)
            self.assertEqual(self.sb.status(r, '环境/python3'), want, r.stdout)

    def test_low_bash_is_reported(self):
        """PATH 里是 3.2 时必须报出来。本机若另装了 ≥4.2 的 bash，脚本的换壳守卫能接管，
        此时正确结论是 WARN；没有替代才是 FAIL——两种都算「查到了」，不能一律 FAIL。"""
        self.sb.install()
        b = self.sb.minimal_path()
        self.sb.fake(b, 'bash', '#!/bin/sh\n'
                                'case "$1" in -c) echo "3.2";; *) echo "GNU bash, version 3.2.57(1)-release";; esac\n')
        r = self.sb.run(env={'PATH': b})
        alt = False
        for p in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', '/usr/bin/bash'):
            if os.access(p, os.X_OK):
                v = subprocess.run([p, '-c', 'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"'],
                                   capture_output=True, text=True, timeout=60).stdout.strip()
                try:
                    major, minor = (int(x) for x in v.split('.'))
                except ValueError:
                    continue
                if (major, minor) >= (4, 2):
                    alt = True
                    break
        self.assertEqual(self.sb.status(r, '环境/bash'), 'WARN' if alt else 'FAIL', r.stdout)
        self.assertIn('4.2', r.stdout)

    def test_bash_below_minimum_without_substitute_is_fail(self):
        """PATH 里的 bash 低于下限、固定候选位置也没有够新的：FAIL。下限取自脚本自述，这里把已安装
        副本的下限抬到哪个 bash 都达不到。"""
        self.sb.install(subagent=False)
        self.sb.set_installed(lambda src: src.replace('BASH_MIN=402 ', 'BASH_MIN=9900 ', 1))
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '环境/bash'), 'FAIL', r.stdout)
        self.assertIn('低于 99.0', self.sb.detail(r, '环境/bash'))
        self.assertIn('找不到', self.sb.detail(r, '环境/bash'))

    def test_missing_bash_and_python_are_fail(self):
        b = self.sb.minimal_path()
        os.unlink(os.path.join(b, 'bash'))
        os.unlink(os.path.join(b, 'python3'))
        r = self.sb.run(env={'PATH': b})
        self.assertEqual(self.sb.status(r, '环境/bash'), 'FAIL', r.stdout)
        self.assertIn('没有 bash', self.sb.detail(r, '环境/bash'))
        self.assertEqual(self.sb.status(r, '环境/python3'), 'FAIL', r.stdout)
        self.assertIn('未找到', self.sb.detail(r, '环境/python3'))
        self.assertEqual(r.returncode, 1)

    # ── 2. settings.json：缺失 / 损坏 / 路径错误 ────────────────────────
    def test_missing_settings_is_fail(self):
        self.sb.install(settings=False)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/settings.json'), 'FAIL')
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL')
        self.assertIn('statusLine', r.stdout)

    def test_unconfigured_status_line_is_fixed_by_one_command(self):
        """没有 settings.json、或里面没有 statusLine：建议的那条命令照抄就能修好。"""
        self.sb.install(settings=False)
        for settings, item in ((None, '安装/settings.json'), ({}, '安装/statusLine')):
            with self.subTest(item=item):
                if settings is not None:
                    self.sb.write_settings(settings)
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, item), 'FAIL')
                fix = r.stdout.split(f'[FAIL] {item}', 1)[1].split('修：', 1)[1].split('\n', 1)[0]
                self.assertEqual(fix, 'bash install.sh --configure')

    def test_symlinked_settings_are_not_sent_to_configure(self):
        """settings.json 链接到 dotfiles：--configure 不改写符号链接，照它做必然失败。指向安装器会打印的那一行。"""
        self.sb.install(settings=False)
        real = os.path.join(self.sb.d, 'dotfiles.json')
        with open(real, 'w') as f:
            f.write('{}')
        link = os.path.join(self.sb.dest, 'settings.json')
        os.symlink(real, link)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL')
        fix = r.stdout.split('[FAIL] 安装/statusLine', 1)[1].split('修：', 1)[1].split('\n', 1)[0]
        self.assertNotRegex(fix, r'install\.sh --configure')
        self.assertIn(f'bash install.sh，把它打印的 statusLine 那一行加进 {link}', fix)

    def test_corrupt_settings_is_fail(self):
        self.sb.install(settings=False)
        self.sb.write_settings('{ not json')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/settings.json'), 'FAIL')
        self.assertIn('解析', self.sb.detail(r, '安装/settings.json'))

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_unreadable_settings_reports_permission_not_syntax(self):
        """chmod 000 是读不到，不是 JSON 写错；原因与修复建议必须对得上。"""
        self.sb.install()
        sj = os.path.join(self.sb.dest, 'settings.json')
        os.chmod(sj, 0)
        self.addCleanup(os.chmod, sj, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/settings.json'), 'FAIL')
        d = self.sb.detail(r, '安装/settings.json')
        self.assertIn('不可读', d)
        self.assertIn('chmod', r.stdout)
        self.assertNotIn('JSON', d)

    def test_statusline_pointing_at_missing_file_is_fail(self):
        self.sb.install()
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': 'bash /nonexistent/statusline-command.sh'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL')

    def test_dest_regular_file_is_not_reported_as_missing(self):
        """$DEST 被普通文件占住时要说「不是目录」，不能报「不存在」——后者会把人引向错的修法。"""
        os.rmdir(self.sb.dest)
        with open(self.sb.dest, 'w') as f:
            f.write('x')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/目录'), 'FAIL')
        d = self.sb.detail(r, '安装/目录')
        self.assertIn('不是目录', d)
        self.assertNotIn('不存在', d)

    def test_missing_config_dir_is_fail(self):
        """安装目录不存在：目录与脚本副本都 FAIL。同一次运行里临时目录也建不出来，冒烟只能 SKIP。"""
        os.rmdir(self.sb.dest)
        r = self.sb.run(env={'TMPDIR': os.path.join(self.sb.d, 'no-such-tmp')})
        for name, word in (('安装/目录', '不存在'), ('安装/副本-statusline-command.sh', '未安装')):
            self.assertEqual(self.sb.status(r, name), 'FAIL', r.stdout)
            self.assertIn(word, self.sb.detail(r, name))
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'SKIP', r.stdout)
        self.assertIn('临时目录', self.sb.detail(r, '数据/stdin'))
        self.assertEqual(r.returncode, 1)

    def test_settings_path_that_is_not_a_file_is_fail(self):
        self.sb.install(settings=False)
        sj = os.path.join(self.sb.dest, 'settings.json')
        for kind in ('dir', 'dangling'):
            with self.subTest(kind=kind):
                if kind == 'dir':
                    os.mkdir(sj)
                else:
                    os.symlink(os.path.join(self.sb.d, 'gone'), sj)
                r = self.sb.run()
                (os.rmdir if kind == 'dir' else os.unlink)(sj)
                self.assertEqual(self.sb.status(r, '安装/settings.json'), 'FAIL', r.stdout)
                self.assertIn('不是普通文件', self.sb.detail(r, '安装/settings.json'))

    def test_repository_with_missing_sources_skips_what_needs_them(self):
        """仓库缺源文件时，对应副本的比对与限额探针都是 SKIP。渲染脚本在诊断途中消失（如并发卸载）时
        冒烟也是 SKIP：假 mktemp 在冒烟建临时目录时删掉它。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 50, None)])
        repo = os.path.join(self.sb.d, 'repo')
        for part in ('tools', 'src'):
            shutil.copytree(os.path.join(REPO, part), os.path.join(repo, part))
        os.remove(os.path.join(repo, 'src', 'statusline-tokens.py'))
        b = os.path.join(self.sb.d, 'bin')
        os.makedirs(b)
        self.sb.fake(b, 'mktemp', f'#!/bin/sh\nrm -f "{repo}/src/statusline-command.sh"\n'
                                  f'exec "{shutil.which("mktemp")}" "$@"\n')
        r = subprocess.run([BASE_BASH, os.path.join(repo, 'tools', 'doctor.sh')], capture_output=True,
                           text=True, env=dict(self.sb.env, **env, PATH=b + os.pathsep + BASE_PATH), timeout=120)
        for name, word in (('安装/副本-statusline-tokens.py', '没有对应源文件'),
                           ('数据/stdin', '找不到'),
                           ('数据/CCSwitch库', '找不到')):
            self.assertEqual(self.sb.status(r, name), 'SKIP', r.stdout)
            self.assertIn(word, self.sb.detail(r, name))

    def test_script_path_not_regular_file_is_named(self):
        """主脚本路径是目录 / FIFO 时，「安装/statusLine」与「安装/副本-…」要说同一句话。"""
        for kind in ('dir', 'fifo'):
            with self.subTest(kind=kind):
                self.sb.install(subagent=False)
                p = os.path.join(self.sb.dest, 'statusline-command.sh')
                os.remove(p)
                if kind == 'dir':
                    os.makedirs(p)
                else:
                    os.mkfifo(p)
                r = self.sb.run()
                (os.rmdir if kind == 'dir' else os.unlink)(p)
                self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL')
                self.assertIn('不是普通文件', self.sb.detail(r, '安装/statusLine'))
                self.assertEqual(self.sb.status(r, '安装/副本-statusline-command.sh'), 'FAIL')
                self.assertIn('不是普通文件',
                              self.sb.detail(r, '安装/副本-statusline-command.sh'))

    def test_non_string_command_is_reported_without_json_dump(self):
        """command 是数组 / 对象时 Claude Code 不会执行它；诊断要一句话说清，不能把 jq
        的多行输出直接贴出来。"""
        for value in (['bash', 'x'], {'cmd': 'bash x'}):
            with self.subTest(value=value):
                self.sb.install(subagent=False)
                self.sb.write_settings({'statusLine': {'type': 'command', 'command': value}})
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL')
                self.assertIn('不是字符串', self.sb.detail(r, '安装/statusLine'))
                self.assertNotIn('"bash",', r.stdout)
                self.assertNotIn('\n]\n', r.stdout)

    def test_malformed_statusline_fields_are_not_reported_as_ready(self):
        self.sb.install(subagent=False)
        cmd = f'bash "{self.sb.dest}/statusline-command.sh"'
        cases = (
            ('type', {'command': cmd}),
            ('type', {'type': 'typo', 'command': cmd}),
            ('command', {'type': 'command', 'command': cmd + '\0'}),
            ('refreshInterval', {'type': 'command', 'command': cmd, 'refreshInterval': 0}),
            ('padding', {'type': 'command', 'command': cmd, 'padding': '2'}),
            ('hideVimModeIndicator', {'type': 'command', 'command': cmd, 'hideVimModeIndicator': 1}),
        )
        for label, entry in cases:
            with self.subTest(entry=entry):
                self.sb.write_settings({'statusLine': entry})
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL', r.stdout)
                self.assertIn(label, self.sb.detail(r, '安装/statusLine'))
                check = self.sb.check_install()
                self.assertEqual(check.returncode, 1, check.stdout)
                self.assertIn(label, check.stdout)
        # Optional documented fields are permitted, as are unfamiliar future fields.
        self.sb.write_settings({'statusLine': {'type': 'command', 'command': cmd, 'refreshInterval': 5,
                                               'padding': 0, 'hideVimModeIndicator': False, 'future': True}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS', r.stdout)
        check = self.sb.check_install()
        self.assertEqual(check.returncode, 0, check.stdout)

    def test_only_direct_statusline_invocation_requires_execute_permission(self):
        self.sb.install(subagent=False)
        path = os.path.join(self.sb.dest, 'statusline-command.sh')
        os.chmod(path, 0o644)
        for cmd, want, rc in ((f'"{path}"', 'FAIL', 1),
                              (f"""bash -c '"{path}"'""", 'FAIL', 1),
                              (f'bash "{path}"', 'PASS', 0),
                              (f"""bash -c 'bash "{path}"'""", 'PASS', 0)):
            with self.subTest(command=cmd):
                self.sb.write_settings({'statusLine': {'type': 'command', 'command': cmd}})
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '安装/statusLine'), want, r.stdout)
                check = self.sb.check_install()
                self.assertEqual(check.returncode, rc, check.stdout)
                if rc:
                    self.assertIn('不可执行', self.sb.detail(r, '安装/statusLine'))
                    self.assertIn('不可执行', check.stdout)

    def test_panel_checks_share_the_same_command_and_permissions_validation(self):
        self.sb.install()
        path = os.path.join(self.sb.dest, 'subagent-statusline.sh')
        os.chmod(path, 0o644)
        main = {'type': 'command', 'command': f'bash "{self.sb.dest}/statusline-command.sh"'}
        for panel, detail in (({'command': f'bash "{path}"'}, 'type'),
                              ({'type': 'command', 'command': f'"{path}"'}, '不可执行')):
            with self.subTest(panel=panel):
                self.sb.write_settings({'statusLine': main, 'subagentStatusLine': panel})
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'FAIL', r.stdout)
                self.assertIn(detail, self.sb.detail(r, '安装/subagentStatusLine'))
                check = self.sb.check_install()
                self.assertEqual(check.returncode, 1, check.stdout)
                self.assertIn(detail, check.stdout)

    def test_bare_filename_is_not_accepted(self):
        """只有文件名、路径不明：install.sh --check 也不认，两边判断必须一致。"""
        self.sb.install(subagent=False, settings=False)
        self.assertEqual(self._points_to_verdict('statusline-command.sh'), 'FAIL')

    def test_symlinked_config_dir_pointing_to_real_path_passes(self):
        """~/.claude → dotfiles/claude、settings 写的是解析后的真实路径：命令执行的是同一份
        已安装副本，不能因为路径前缀不同判成「路径不明」报 FAIL。"""
        real = os.path.join(self.sb.d, 'dotfiles', 'claude')
        os.makedirs(real)
        os.rmdir(self.sb.dest)                  # setUp 建的空目录，换成指向真实目录的符号链接
        os.symlink(real, self.sb.dest)
        self.sb.install(subagent=False, settings=False)
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': f'bash {real}/statusline-command.sh'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS', r.stdout)
        self.assertNotEqual(r.returncode, 1, r.stdout)

    def test_home_with_trailing_slash_is_not_misreported(self):
        """HOME 带尾斜杠时 ~/.claude/… 与 $HOME/.claude/… 仍是已安装副本：目录一侧必须与
        HOME 拼接走同一种归一化，否则两者都退回 rc=2、doctor 报 FAIL。"""
        self.sb.install(subagent=False, settings=False)
        home = self.sb.home + '/'
        for cmd in ('bash ~/.claude/statusline-command.sh',
                    'bash $HOME/.claude/statusline-command.sh'):
            self.sb.write_settings({'statusLine': {'type': 'command', 'command': cmd}})
            r = subprocess.run([BASE_BASH, DOCTOR], capture_output=True, text=True,
                               env=dict(self.sb.env, HOME=home), timeout=60)
            self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS', f'{cmd}\n{r.stdout}')

    def test_subagent_key_missing_warns_when_installed(self):
        self.sb.install(subagent=True, settings=False)
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': f'bash {self.sb.dest}/statusline-command.sh'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'WARN')

    @staticmethod
    def panel_fix(r):
        fixes = [line.strip() for line in r.stdout.splitlines() if line.strip().startswith('修：')]
        panel = [f for f in fixes if 'subagentStatusLine' in f or 'subagent-statusline.sh' in f]
        assert panel, r.stdout
        return panel[0]

    def test_subagent_installed_but_unconfigured_offers_both_routes(self):
        """面板脚本已装、settings 没配：修复建议要给两条路——已改用 mod（cc-pills-agent-row）的删掉
        $DEST/subagent-statusline.sh，继续用 bash 面板的才写 subagentStatusLine。只让人写键的话，
        已装 mod 的人照做就两个面板都启用了（安装说明与 DECISIONS 要求二选一）。两条路都要真能变好。"""
        self.sb.install(subagent=True, settings=False)
        main = {'type': 'command', 'command': f'bash {self.sb.dest}/statusline-command.sh'}
        self.sb.write_settings({'statusLine': main})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'WARN')
        panel = os.path.join(self.sb.dest, 'subagent-statusline.sh')
        fix = self.panel_fix(r)
        self.assertIn('删掉', fix)
        self.assertIn(panel, fix)
        self.assertIn('写入', fix)
        self.assertIn('cc-pills-agent-row', fix)
        # 路线 1：删掉面板脚本（改用 mod）→ 不再 WARN / FAIL
        os.remove(panel)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'SKIP', r.stdout)
        self.assertIn('此项不检查 cc-pills-agent-row 插件', r.stdout)
        self.assertNotIn('未使用 agent 面板', r.stdout)
        # 路线 2：继续用 bash 面板，重装脚本并写入键 → PASS
        self.sb.install(subagent=True, settings=False)
        self.sb.write_settings({'statusLine': main,
                                'subagentStatusLine': {'type': 'command',
                                                       'command': f'bash {panel}'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'PASS', r.stdout)

    def test_subagent_bare_filename_without_script_uses_panel_fix(self):
        """面板命令只有文件名、路径不明（rc=2）且面板脚本没装：建议「改成绝对路径」照做仍 FAIL，
        这种情况要改用第二轮加的面板修复（改用 mod，或 bash install.sh --with-subagent）。
        主栏键的建议不受影响。"""
        self.sb.install(subagent=False, settings=False)
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': f'bash {self.sb.dest}/statusline-command.sh'},
                                'subagentStatusLine': {'type': 'command',
                                                       'command': 'subagent-statusline.sh'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'FAIL', r.stdout)
        fix = self.panel_fix(r)
        self.assertIn('--with-subagent', fix)
        self.assertIn('cc-pills-agent-row', fix)
        self.assertNotIn('绝对路径', fix)
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS', r.stdout)

    def test_subagent_bare_filename_with_script_keeps_absolute_path_advice(self):
        """面板脚本已装时，rc=2 的「改成指向 $DEST/… 的绝对路径」是可照做的，保持不变。"""
        self.sb.install(subagent=True, settings=False)
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': f'bash {self.sb.dest}/statusline-command.sh'},
                                'subagentStatusLine': {'type': 'command',
                                                       'command': 'subagent-statusline.sh'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'FAIL', r.stdout)
        self.assertIn('绝对路径', self.panel_fix(r), r.stdout)

    def test_subagent_fix_suggests_with_subagent(self):
        """面板脚本没装、settings 却指向它：修复建议必须可照做——普通 bash install.sh 不装
        面板（install.sh:43），照旧提示会让用户装完 FAIL 依旧；建议里要带 --with-subagent，
        并给出改用 mod 的替代。主栏键的建议不受影响。"""
        self.sb.install(subagent=False, settings=False)
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': f'bash {self.sb.dest}/statusline-command.sh'},
                                'subagentStatusLine': {'type': 'command',
                                                       'command': f'bash {self.sb.dest}/subagent-statusline.sh'}})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'FAIL')
        fixes = [line.strip() for line in r.stdout.splitlines() if line.strip().startswith('修：')]
        panel_fixes = [f for f in fixes if 'subagentStatusLine' in f]
        self.assertTrue(panel_fixes, r.stdout)
        self.assertIn('--with-subagent', panel_fixes[0])
        self.assertIn('cc-pills-agent-row', panel_fixes[0])
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS', r.stdout)

    def test_third_party_panel_is_skipped_when_ours_is_not_installed(self):
        """面板没装、subagentStatusLine 配的是别的程序：与本项目无关，不能报 FAIL 让人换掉它；
        install --check 也不算失败。命令里提到本项目脚本名（装漏了）仍是 FAIL。"""
        self.sb.install(subagent=False, settings=False)
        main = {'type': 'command', 'command': f'bash {self.sb.dest}/statusline-command.sh'}
        for cmd, want, rc in (('node /opt/other-panel.js', 'SKIP', 0),
                              (f'bash {self.sb.dest}/subagent-statusline.sh', 'FAIL', 1)):
            self.sb.write_settings({'statusLine': main,
                                    'subagentStatusLine': {'type': 'command', 'command': cmd}})
            r = self.sb.run()
            self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), want, cmd)
            chk = subprocess.run([BASE_BASH, INSTALL, '--check'], capture_output=True,
                                 text=True, env=self.sb.env, timeout=60)
            self.assertEqual(chk.returncode, rc, f'{cmd}\n{chk.stdout}')

    def test_disable_all_hooks_fails_the_statusline_key(self):
        """disableAllHooks 为 true 时 Claude Code 不运行 statusLine：doctor 与 install --check 都要说出来。
        只认顶层的布尔 true；本来就 FAIL 的键保持原来的原因，面板键不重复报。"""
        self.sb.healthy()
        main = {'type': 'command', 'command': f'bash {self.sb.dest}/statusline-command.sh'}
        panel = {'type': 'command', 'command': f'bash {self.sb.dest}/subagent-statusline.sh'}
        base = {'statusLine': main, 'subagentStatusLine': panel}
        self.sb.write_settings(dict(base, disableAllHooks=True))
        r = self.sb.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL', r.stdout)
        self.assertEqual(self.sb.detail(r, '安装/statusLine'),
                         'settings.json 里 disableAllHooks 为 true：Claude Code 不运行 statusLine')
        self.assertIn('修：删掉 disableAllHooks 或设为 false', r.stdout)
        self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'), 'PASS', r.stdout)
        self.assertEqual(r.stdout.count('disableAllHooks 为 true'), 1, r.stdout)
        check = self.sb.check_install()
        self.assertEqual(check.returncode, 1, check.stdout)
        self.assertIn('disableAllHooks 为 true：Claude Code 不运行 statusLine', check.stdout)
        for extra in ({'disableAllHooks': False}, {'disableAllHooks': 'true'},
                      {'env': {'disableAllHooks': True}}):
            with self.subTest(extra=extra):
                self.sb.write_settings(dict(base, **extra))
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '安装/statusLine'), 'PASS', r.stdout)
                check = self.sb.check_install()
                self.assertEqual(check.returncode, 0, check.stdout)
                self.assertNotIn('disableAllHooks', check.stdout)
        self.sb.write_settings({'statusLine': {'type': 'command', 'command': 'unrelated'},
                                'disableAllHooks': True})
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/statusLine'), 'FAIL', r.stdout)
        self.assertIn('未指向', self.sb.detail(r, '安装/statusLine'))

    # ── 3. 安装副本不一致 ───────────────────────────────────────────────
    def test_installed_copy_drift_warns(self):
        self.sb.healthy()
        with open(os.path.join(self.sb.dest, 'statusline-tokens.py'), 'a') as f:
            f.write('# 本地改动\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/副本-statusline-tokens.py'), 'WARN')
        self.assertIn('install.sh', r.stdout)

    # ── 4. 缓存：缺失 / 过期 / 权限 ─────────────────────────────────────
    def test_missing_cache_root_is_skip_not_fail(self):
        self.sb.install()
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/根'), 'SKIP')
        self.assertNotEqual(self.sb.status(r, '缓存/色板'), 'FAIL')

    def test_cache_root_that_is_a_file_or_symlink_is_fail(self):
        """缓存根被普通文件占住或是符号链接（渲染不跟随）时整轮放弃写缓存，必须 FAIL。默认根、显式
        CLAUDE_SL_TMP、自定义配置目录下的父根与 profile 子目录都一样。"""
        self.sb.install()
        profile = os.path.join(self.sb.d, 'profile')
        target = os.path.join(self.sb.d, 'target')
        os.makedirs(profile)
        os.makedirs(target, mode=0o700)
        explicit = os.path.join(self.sb.d, 'slt')
        scoped = {'CLAUDE_CONFIG_DIR': profile, 'CLAUDE_SL_TMP': explicit}
        sub = run_facts(env=dict(self.sb.env, **scoped))[0]['slt']
        self.assertEqual(os.path.dirname(sub), explicit, '前提：profile 子目录在显式根下面')
        for where, env, path in (('默认根', {}, self.sb.cache),
                                 ('显式根', {'CLAUDE_SL_TMP': explicit}, explicit),
                                 ('父根', scoped, explicit),
                                 ('profile 子目录', scoped, sub)):
            for kind, word in (('file', '不是目录'), ('symlink', '符号链接')):
                if where == '父根' and kind == 'symlink':
                    continue                          # 见 test_scoped_explicit_symlink_root_fails
                with self.subTest(where=where, kind=kind):
                    if path == sub:
                        os.mkdir(explicit, 0o700)
                    if kind == 'file':
                        with open(path, 'w') as f:
                            f.write('x')
                    else:
                        os.symlink(target, path)
                    r = self.sb.run(env=env)
                    os.unlink(path)
                    if path == sub:
                        os.rmdir(explicit)
                    self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL', r.stdout)
                    self.assertIn(word, self.sb.detail(r, '缓存/根'))

    @unittest.skipIf(os.geteuid() == 0, '运行者是 root 时没有「别人的目录」')
    def test_cache_root_owned_by_another_user_is_fail(self):
        """缓存根不属于本人时渲染拒绝读取。用系统里 root 拥有的 /usr 当显式根（默认模式只读）。"""
        profile = os.path.join(self.sb.d, 'profile')
        os.makedirs(profile)
        for env in ({}, {'CLAUDE_CONFIG_DIR': profile}):
            with self.subTest(env=env):
                r = self.sb.run(env=dict(env, CLAUDE_SL_TMP='/usr'))
                self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL', r.stdout)
                self.assertIn('不属于当前用户', self.sb.detail(r, '缓存/根'))

    def test_symlinked_token_cache_warns(self):
        self.sb.healthy()
        cache = os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache')
        real = os.path.join(self.sb.d, 'real-tok')
        shutil.move(cache, real)
        os.symlink(real, cache)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('符号链接', self.sb.detail(r, '缓存/token'))

    def test_panel_state_lives_in_cache_root(self):
        """面板状态与主栏共用缓存根：路径必须与 subagent-statusline.sh 的推导一致。"""
        self.sb.healthy()
        st = os.path.join(self.sb.cache, f'claude-subagent-sl-{os.getuid()}.json')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/面板状态'), 'SKIP')   # 还没渲染过
        with open(st, 'w') as f:
            f.write('{}')
        os.chmod(st, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/面板状态'), 'PASS', r.stdout)

    def test_panel_state_loose_mode_warns(self):
        self.sb.healthy()
        st = os.path.join(self.sb.cache, f'claude-subagent-sl-{os.getuid()}.json')
        with open(st, 'w') as f:
            f.write('{}')
        os.chmod(st, 0o644)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/面板状态'), 'WARN')
        self.assertIn('chmod 600', r.stdout)

    def test_panel_state_symlink_warns(self):
        self.sb.healthy()
        st = os.path.join(self.sb.cache, f'claude-subagent-sl-{os.getuid()}.json')
        real = os.path.join(self.sb.d, 'panel.json')
        with open(real, 'w') as f:
            f.write('{}')
        os.symlink(real, st)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/面板状态'), 'WARN')
        self.assertIn('符号链接', self.sb.detail(r, '缓存/面板状态'))

    def test_panel_state_skipped_when_explicit(self):
        self.sb.healthy()
        r = self.sb.run(env={'CLAUDE_SUBAGENT_SL_STATE': os.path.join(self.sb.d, 'own.json')})
        self.assertEqual(self.sb.status(r, '缓存/面板状态'), 'SKIP')
        self.assertIn('CLAUDE_SUBAGENT_SL_STATE', self.sb.detail(r, '缓存/面板状态'))

    def test_panel_lock_occupied_by_file_warns(self):
        """结构问题（锁路径被非目录占住）当场判，与写回是否失败无关；面板每轮先清掉再抢锁、能自愈，
        所以是 WARN 而不是 FAIL（与主栏刷新锁同一条，11-22 用户裁定）。"""
        self.sb.healthy()
        with open(self.sb.panel_path('.lock'), 'w') as f:
            f.write('x')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'WARN')
        self.assertIn('普通文件或符号链接', self.sb.detail(r, '缓存/面板锁'))

    def test_panel_lock_no_marker_passes(self):
        self.sb.healthy()
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'PASS')
        self.assertIn('无写回失败记录', self.sb.detail(r, '缓存/面板锁'))

    def test_panel_lock_fresh_marker_decodes_every_reason(self):
        """新标记：每个原因码都有自己的文案，不认识的码报「未知原因」；说明会自动清除。"""
        self.sb.healthy()
        for code, text in dict(PANEL_FAIL_TEXT, bogus='未知原因').items():
            with self.subTest(code=code):
                self.sb.make_panel_fail(code)
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'WARN')
                d = self.sb.detail(r, '缓存/面板锁')
                self.assertIn(f'原因：{text}', d)
                self.assertIn('下次成功写回会自动清除', d)

    def test_panel_lock_stale_marker_means_stopped(self):
        """标记超过 PANEL_FAIL_STALE = 此后没有写回尝试：文案换成「可能已停跑」。"""
        self.sb.healthy()
        for age, stopped in ((PANEL_FAIL_STALE - 60, False), (PANEL_FAIL_STALE + 60, True)):
            with self.subTest(age=age):
                self.sb.make_panel_fail('write', age=age)
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'WARN')
                self.assertEqual('可能已停跑' in self.sb.detail(r, '缓存/面板锁'), stopped)

    def test_panel_lock_marker_not_regular_file_warns(self):
        """标记是符号链接或目录：不读内容，报出来并给清理命令。"""
        for kind in ('symlink', 'dir'):
            with self.subTest(kind=kind):
                self.sb.healthy()
                p = self.sb.panel_path('.fail')
                if kind == 'symlink':
                    os.symlink('/nonexistent-marker', p)
                else:
                    os.makedirs(p)
                r = self.sb.run()
                (os.unlink if kind == 'symlink' else os.rmdir)(p)
                self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'WARN')
                self.assertIn('不是普通文件', self.sb.detail(r, '缓存/面板锁'))

    def test_panel_lock_odd_marker_does_not_abort(self):
        """标记读不出（权限 000）、时间戳带前导 0（当八进制会算术报错）或写在未来：
        doctor 必须跑完整轮、这一行照常出现、不漏 stderr，年龄不为负。"""
        cases = {'unreadable': None, 'leading_zero': '08 busy\n',
                 'future': f'{int(time.time()) + 5000} busy\n'}
        for name, line in cases.items():
            with self.subTest(case=name):
                self.sb.healthy()
                p = self.sb.make_panel_fail('busy', line=line)
                if line is None:
                    os.chmod(p, 0o000)
                r = self.sb.run()
                os.chmod(p, 0o600)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn('汇总', r.stdout, '诊断提前中断')
                self.assertEqual(r.stderr, '', f'不该有 stderr 泄漏：{r.stderr!r}')
                self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'WARN')
                self.assertRegex(self.sb.detail(r, '缓存/面板锁'), r'[（ ]\d+s 前',
                                 '年龄应是非负整数')

    def test_panel_lock_skipped_with_explicit_state(self):
        self.sb.healthy()
        r = self.sb.run(env={'CLAUDE_SUBAGENT_SL_STATE': os.path.join(self.sb.d, 'own.json')})
        self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'SKIP')

    def test_scoped_explicit_symlink_root_fails(self):
        profile = os.path.join(self.sb.d, 'profile')
        os.makedirs(profile)
        target = os.path.join(self.sb.d, 'target')
        os.makedirs(target, mode=0o700)
        link = os.path.join(self.sb.d, 'linkroot')
        os.symlink(target, link)
        r = self.sb.run(env={'CLAUDE_CONFIG_DIR': profile, 'CLAUDE_SL_TMP': link})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL', r.stdout)
        self.assertIn('符号链接', self.sb.detail(r, '缓存/根'))
        dangling = os.path.join(self.sb.d, 'dangling')
        os.symlink(os.path.join(self.sb.d, 'gone'), dangling)
        r = self.sb.run(env={'CLAUDE_CONFIG_DIR': profile, 'CLAUDE_SL_TMP': dangling})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL', r.stdout)
        self.assertIn('符号链接', self.sb.detail(r, '缓存/根'))

    def test_newline_cache_path_is_diagnosed(self):
        """CLAUDE_SL_TMP 含换行：--facts 转义送达，doctor 解码后按真实路径检查。"""
        slt = os.path.join(self.sb.d, 'a\nb')
        os.makedirs(slt, mode=0o700)
        r = self.sb.run(env={'CLAUDE_SL_TMP': slt})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'PASS', r.stdout)

    def test_scoped_explicit_cache_root_status(self):
        """自定义 CLAUDE_CONFIG_DIR + 显式 CLAUDE_SL_TMP：profile 子目录由刷新创建；父根缺失才是
        显式路径错误，且要报出实际缺失的根而不是让 --facts 加载失败。"""
        profile = os.path.join(self.sb.d, 'profile')
        os.makedirs(profile)
        slt_root = os.path.join(self.sb.d, 'slt')
        os.makedirs(slt_root, mode=0o700)
        r = self.sb.run(env={'CLAUDE_CONFIG_DIR': profile, 'CLAUDE_SL_TMP': slt_root})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'SKIP', r.stdout)
        self.assertIn('首次后台刷新会以 0700 创建', self.sb.detail(r, '缓存/根'))
        missing = os.path.join(self.sb.d, 'missing-slt')
        r = self.sb.run(env={'CLAUDE_CONFIG_DIR': profile, 'CLAUDE_SL_TMP': missing})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL', r.stdout)
        self.assertIn(missing, self.sb.detail(r, '缓存/根'))
        self.assertIn('CLAUDE_SL_TMP', self.sb.detail(r, '缓存/根'))

    def test_explicit_tmp_missing_fails(self):
        """显式 CLAUDE_SL_TMP 不存在时渲染不会创建，不能报「首次刷新会创建」。"""
        self.sb.install()
        r = self.sb.run(env={'CLAUDE_SL_TMP': os.path.join(self.sb.d, 'missing-slt')})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL')
        self.assertIn('CLAUDE_SL_TMP', self.sb.detail(r, '缓存/根'))

    def test_sl_tmp_value_ending_with_equals_is_not_truncated(self):
        """--facts 的「键=值」行里值以 = 结尾（显式 CLAUDE_SL_TMP=…/slt=）时不能被 read
        吃掉一个 =：截断后的路径不存在，会误报 缓存/权限 WARN 与 缓存/后台刷新 FAIL。"""
        self.sb.install()
        cache = os.path.join(self.sb.d, 'slt=')
        os.makedirs(cache)
        os.chmod(cache, 0o700)
        r = self.sb.run(env={'CLAUDE_SL_TMP': cache})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'PASS', r.stdout)
        self.assertIn(cache, self.sb.detail(r, '缓存/根'))
        self.assertEqual(self.sb.status(r, '缓存/权限'), 'PASS', r.stdout)
        self.assertEqual(self.sb.status(r, '缓存/后台刷新'), 'PASS', r.stdout)

    def test_fifo_session_state_does_not_hang(self):
        """陈旧 token 缓存的会话状态是 FIFO 时，jq 一打开就会阻塞到有写端——诊断会永久挂住。
        必须先按普通文件判掉；这个用例的短 timeout 就是「挂住即失败」。"""
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        os.mkfifo(os.path.join(self.sb.cache, 'claude-statusline-doctor.json'))
        r = subprocess.run([BASE_BASH, DOCTOR], capture_output=True, text=True,
                           env=dict(self.sb.env, **env), timeout=20)
        self.assertIn('汇总', r.stdout, '诊断没有跑完')
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN', r.stdout)

    def test_fifo_theme_backoff_does_not_hang(self):
        """色板退避文件是 FIFO 时，read 一打开就会阻塞——必须先按普通文件判掉，
        非普通文件的退避无效。短 timeout 就是「挂住即失败」。"""
        self.sb.healthy()
        os.mkfifo(os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'))
        r = subprocess.run([BASE_BASH, DOCTOR], capture_output=True, text=True,
                           env=self.sb.env, timeout=20)
        self.assertIn('汇总', r.stdout, '诊断没有跑完')
        self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN', r.stdout)

    def test_loose_cache_dir_mode_warns(self):
        self.sb.healthy()
        os.chmod(self.sb.cache, 0o755)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/权限'), 'WARN')
        self.assertIn('chmod 700', r.stdout)

    def test_setgid_bit_on_cache_dir_is_not_a_permission_problem(self):
        """Linux 上父目录带 setgid 时新建目录是 2700，chmod 700 去不掉这一位：权限只看后三位。"""
        self.sb.healthy()
        b = os.path.join(self.sb.d, 'gnustat')
        os.makedirs(b)
        self.sb.fake(b, 'stat', GNU_STAT.format(py=sys.executable))
        env = {'OSTYPE': 'linux-gnu', 'PATH': b + os.pathsep + BASE_PATH}
        os.chown(self.sb.cache, -1, os.getgid())                 # macOS 的 /tmp 下新目录属 wheel 组，设不上 setgid 位
        for mode, want, shown in ((0o2700, 'PASS', '0700'), (0o2750, 'WARN', '目录权限 750，')):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.sb.cache, mode)
                self.assertTrue(os.stat(self.sb.cache).st_mode & 0o2000, '前提：setgid 位设上了')
                r = self.sb.run(env=env)
                self.assertEqual(self.sb.status(r, '缓存/权限'), want, r.stdout)
                self.assertIn(shown, self.sb.detail(r, '缓存/权限'))

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_read_only_cache_root_is_fail(self):
        """缓存目录不可写 → 后台刷新永远落不了盘，必须 FAIL（渲染本身仍能读旧缓存）。"""
        self.sb.healthy()
        os.chmod(self.sb.cache, 0o500)
        try:
            r = self.sb.run()
            self.assertEqual(self.sb.status(r, '缓存/后台刷新'), 'FAIL')
            self.assertIn('不可写', self.sb.detail(r, '缓存/后台刷新'))
        finally:
            os.chmod(self.sb.cache, 0o700)

    def test_stale_token_cache_warns(self):
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')

    def session_state(self, transcript_age=None, body=None):
        """给 doctor 会话写一份会话状态：记一个 transcript_age 秒前写过的 transcript，或原样写 body。"""
        if body is None:
            tp = os.path.join(self.sb.home, 'proj', 'doctor.jsonl')
            os.makedirs(os.path.dirname(tp), exist_ok=True)
            with open(tp, 'w') as f:
                f.write('{}\n')
            t = time.time() - transcript_age
            os.utime(tp, (t, t))
            body = json.dumps({'v': 9, 'files': {tp: {'off': 3, 'fp': 0}}})
        with open(os.path.join(self.sb.cache, 'claude-statusline-doctor.json'), 'w') as f:
            f.write(body)

    def old_cache_without_ts(self):
        """从旧版本迁移来、还没回填时间戳的 token 缓存（mtime 已超过 TOK_STALE）。"""
        self.sb.install()
        self.sb.make_cache(tok_age=0)
        tok = os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache')
        os.unlink(tok + '.ts')
        old = time.time() - TOK_STALE - 600
        os.utime(tok, (old, old))

    def test_stale_cache_warns_while_only_subagent_is_active(self):
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        main = self.stale_cache('doctor', transcript_age=TOK_STALE + 50)
        child = os.path.join(self.sb.d, 'active-agent.jsonl')
        with open(child, 'w') as f:
            f.write('{}\n')
        self.session_state(body=json.dumps({'files': {main: {}, child: {}}}))
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('TOK_STALE', self.sb.detail(r, '缓存/token'))

    def test_newline_in_transcript_path_preserves_activity(self):
        env = self.sb.healthy(tok_age=None)
        main = self.stale_cache('doctor', transcript_age=TOK_STALE + 60)
        child = os.path.join(self.sb.d, 'workflow\nagent.jsonl\n')
        with open(child, 'w') as f:
            f.write('{}\n')
        self.session_state(body=json.dumps({'files': {main: {}, child: {}}}))
        self.assertEqual(self.sb.status(self.sb.run(env=env), '缓存/token'), 'WARN')
        old = time.time() - TOK_STALE - 60
        os.utime(child, (old, old))
        os.mkdir(child.split('\n')[0])  # 切断后的片段恰好是刚创建的目录
        self.assertEqual(self.sb.status(self.sb.run(env=env), '缓存/token'), 'PASS')

    def test_stale_cache_of_idle_session_passes(self):
        """会话已结束（transcript 也超过 TOK_STALE 没写过）时缓存陈旧是常态，不是故障：不报 WARN，
        只在 PASS 里点一句（此前每次 doctor 都因已结束的会话报 WARN）。"""
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        self.session_state(transcript_age=TOK_STALE + 50)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'PASS')
        self.assertIn('闲置', self.sb.detail(r, '缓存/token'))

    def test_stale_cache_of_active_session_warns(self):
        """transcript 近 TOK_STALE 内还在写、缓存却超过 TOK_STALE：后台没跟上，照报 WARN。"""
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        self.session_state(transcript_age=30)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('TOK_STALE', self.sb.detail(r, '缓存/token'))

    def test_stale_cache_with_unreadable_session_state_warns(self):
        """会话状态读不出（损坏）、files 不是对象或一条路径都没记：判断不了是否闲置，照报 WARN，
        文案不能断言「transcript 有写入」。"""
        for body in ('not json\n', '{"v": 9, "files": {}}', '{"v": 9, "files": ["/x.jsonl"]}'):
            with self.subTest(body=body):
                env = self.sb.healthy(tok_age=TOK_STALE + 60)
                self.session_state(body=body)
                r = self.sb.run(env=env)
                self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
                self.assertIn('无法判断', self.sb.detail(r, '缓存/token'))

    def stale_cache(self, sid, transcript_age):
        """一份超过 TOK_STALE 的 token 缓存，带 tp= 行（1.0.7 起生产者写），指向 transcript_age 秒前写过的
        主 transcript；返回该 transcript 路径。"""
        tp = os.path.join(self.sb.home, 'proj', f'{sid}.jsonl')
        os.makedirs(os.path.dirname(tp), exist_ok=True)
        with open(tp, 'w') as f:
            f.write('{}\n')
        t = time.time() - transcript_age
        os.utime(tp, (t, t))
        p = os.path.join(self.sb.cache, f'claude-sl-tok-{sid}.cache')
        with open(p, 'w') as f:
            f.write(tok_line(hit='98.0', msgs='12', tp=tp))
        with open(p + '.ts', 'w') as f:
            f.write(f'{int(time.time() - TOK_STALE - 60)}\n')
        return tp

    def test_symlink_transcript_uses_target_age_and_size(self):
        env = self.sb.healthy(tok_age=None)
        link = self.stale_cache('doctor', transcript_age=TOK_STALE + 60)
        target = link + '.real'
        os.rename(link, target)
        os.symlink(target, link)
        r = self.sb.run('--transcript', link, env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'PASS')
        self.assertIn('3 字节', self.sb.detail(r, '数据/transcript'))
        old = time.time() - TOK_STALE - 60
        os.utime(link, (old, old), follow_symlinks=False)
        os.utime(target, None)
        self.assertEqual(self.sb.status(self.sb.run(env=env), '缓存/token'), 'WARN')

    def test_legacy_relative_transcript_cannot_establish_inactivity(self):
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        self.session_state(body=json.dumps({'files': {'relative/transcript.jsonl': {}}}))
        self.assertEqual(self.sb.status(self.sb.run(env=env), '缓存/token'), 'WARN')

    def test_main_transcript_activity_when_state_only_lists_idle_child(self):
        """状态里只记有闲置子任务时，tp= 仍能识别主会话重新开始写入。"""
        env = self.sb.healthy(tok_age=None)
        self.session_state(transcript_age=TOK_STALE + 60)
        os.rename(os.path.join(self.sb.home, 'proj', 'doctor.jsonl'),
                  os.path.join(self.sb.home, 'proj', 'sub.jsonl'))
        self.session_state(body=json.dumps({'v': 9, 'files': {
            os.path.join(self.sb.home, 'proj', 'sub.jsonl'): {'off': 3}}}))
        self.stale_cache('doctor', transcript_age=TOK_STALE + 50)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'PASS')
        self.assertIn('闲置', self.sb.detail(r, '缓存/token'))
        self.stale_cache('doctor', transcript_age=30)
        self.assertEqual(self.sb.status(self.sb.run(env=env), '缓存/token'), 'WARN')

    def test_several_stale_sessions_are_judged_separately(self):
        """多个陈旧缓存的 transcript 一次 stat 取完，结论仍逐会话对应：会话 a 无 tp=、回落会话状态里的两个
        旧文件（闲置），会话 b 的 tp= 刚写过（活跃）→ 只报 1 个。两会话路径数不同，取错下标就会报错。"""
        env = self.sb.healthy(tok_age=None)
        old = [self.stale_cache(n, transcript_age=TOK_STALE + 50) for n in ('a1', 'a2')]
        for n in ('a1', 'a2'):
            os.unlink(os.path.join(self.sb.cache, f'claude-sl-tok-{n}.cache'))
            os.unlink(os.path.join(self.sb.cache, f'claude-sl-tok-{n}.cache.ts'))
        p = os.path.join(self.sb.cache, 'claude-sl-tok-a.cache')
        with open(p, 'w') as f:
            f.write(tok_line(hit='98.0'))
        with open(p + '.ts', 'w') as f:
            f.write(f'{int(time.time() - TOK_STALE - 60)}\n')
        with open(os.path.join(self.sb.cache, 'claude-statusline-a.json'), 'w') as f:
            json.dump({'v': 9, 'files': {q: {'off': 3} for q in old}}, f)
        self.stale_cache('b', transcript_age=30)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('有 1 个缓存', self.sb.detail(r, '缓存/token'))

    def test_session_state_jq_calls_do_not_grow_with_sessions(self):
        """陈旧会话的状态文件要交给同一次 jq，不能每个会话 fork 一次（300 个会话时 CPU 0.75s → 3.7s）。
        PATH 上的假 jq 记调用次数：5 个与 30 个陈旧会话时次数相同。结论仍逐会话对应——序号是 5 的
        倍数的状态文件是坏的（只影响它自己，回落 tp= 的旧 transcript → 闲置），其余奇数号的子任务
        transcript 刚写过（活跃）、偶数号的也是旧的（闲置）。"""
        env = self.sb.healthy(tok_age=None)
        b = os.path.join(self.sb.d, 'jqbin')
        os.makedirs(b)
        log = os.path.join(self.sb.d, 'jq-calls')
        self.sb.fake(b, 'jq', f'#!/bin/sh\necho x >> "{log}"\nexec "{shutil.which("jq")}" "$@"\n')
        env = dict(env, PATH=b + os.pathsep + BASE_PATH)
        calls, made = {}, 0
        for n in (5, 30):
            for i in range(made, n):
                main = self.stale_cache(f's{i}', transcript_age=TOK_STALE + 50)
                body = 'not json\n'
                if i % 5:
                    child = os.path.join(self.sb.d, f'agent 子任务 {i}.jsonl')
                    with open(child, 'w') as f:
                        f.write('{}\n')
                    if i % 2 == 0:
                        old = time.time() - TOK_STALE - 50
                        os.utime(child, (old, old))
                    body = json.dumps({'files': {main: {}, child: {}}})
                with open(os.path.join(self.sb.cache, f'claude-statusline-s{i}.json'), 'w') as f:
                    f.write(body)
            made = n
            open(log, 'w').close()
            r = self.sb.run(env=env)
            with open(log) as f:
                calls[n] = len(f.readlines())
            self.assertEqual(r.stderr, '')
            live = sum(1 for i in range(n) if i % 5 and i % 2)
            self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
            self.assertIn(f'有 {live} 个缓存', self.sb.detail(r, '缓存/token'))
        self.assertGreater(calls[5], 0, '假 jq 没被调用，计数无效')
        self.assertEqual(calls[5], calls[30], f'jq 调用次数随陈旧会话数增长：{calls}')

    def test_oversized_timestamps_are_rejected_not_wrapped(self):
        """19 位以上的数字进 $((10#…)) 会溢出回绕（2**64+now 回绕成 now，被当成刚写的合法时间戳），
        进 [ -gt ] 则报 integer expression expected。四处时间戳都要在算术之前按损坏判掉。"""
        self.sb.healthy()
        self.sb.enable_status_page()
        now = int(time.time())
        wrap = 2**64 + now                                   # 回绕后恰好是「现在」
        with open(os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache.ts'), 'w') as f:
            f.write(f'{wrap}\n')
        with open(os.path.join(self.sb.cache, 'claude-sl-git-x.cache'), 'w') as f:
            f.write(f'/repo\tmain\t-\t{wrap}\n')        # 旗标段不能空：连续的 tab 会被 read 并成一个
        stf = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(stf, 'w') as f:
            f.write(f'{wrap}\tminor\n')
        os.chmod(stf, 0o600)
        # 回绕后是一个早就过了 PANEL_FAIL_STALE 的时刻；按损坏处理则算「刚刚」
        self.sb.make_panel_fail(line=f'{wrap - PANEL_FAIL_STALE - 100} busy\n')
        repo = os.path.join(self.sb.d, 'repo')
        os.mkdir(repo)
        subprocess.run(['git', 'init', '-q', '.'], cwd=repo, check=True, timeout=60, env=self.sb.env)
        r = self.sb.run('--dir', repo)
        self.assertEqual(r.stderr, '', f'不该有 stderr 泄漏：{r.stderr!r}')
        self.assertIn('汇总', r.stdout, '诊断提前中断')
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('时间戳损坏', self.sb.detail(r, '缓存/token'))
        self.assertIn('1 个格式异常', self.sb.detail(r, '缓存/git'))
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN')
        self.assertIn('格式损坏', self.sb.detail(r, '缓存/状态页'))
        self.assertEqual(self.sb.status(r, '缓存/面板锁'), 'WARN')
        self.assertNotIn('可能已停跑', self.sb.detail(r, '缓存/面板锁'))

    def test_deleted_transcript_means_idle(self):
        """tp= 指的 transcript 已删：会话已结束，陈旧不报 WARN。"""
        env = self.sb.healthy(tok_age=None)
        os.unlink(self.stale_cache('gone', transcript_age=30))
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'PASS')
        self.assertIn('闲置', self.sb.detail(r, '缓存/token'))

    def test_idle_session_without_ts_passes(self):
        """无 .ts 的旧缓存同理：会话已闲置时回填后隐藏读数也无所谓，不报 WARN。"""
        self.old_cache_without_ts()
        self.session_state(transcript_age=TOK_STALE + 600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/token'), 'PASS')

    def test_theme_header_mismatch_warns(self):
        """首行与配置不符：主题相同还能按旧色板上色；主题不同就不能上色，此时再有生成失败的退避
        记录，要说没有可用色板。"""
        self.sb.install()
        self.sb.make_cache(theme_line=f'THEME=auto/12/tint/on/v{PALETTE_V}old')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN')
        self.assertIn('仍按旧色板', self.sb.detail(r, '缓存/色板'))
        self.sb.make_cache(theme_line=f'THEME=nord/12/tint/on/v{PALETTE_V}')
        with open(os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'), 'w') as f:
            f.write(f'{int(time.time())}\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN', r.stdout)
        self.assertIn('不能上色', self.sb.detail(r, '缓存/色板'))
        self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN', r.stdout)
        self.assertIn('没有可用色板', self.sb.detail(r, '缓存/退避'))

    def test_palette_rerun_advice_works_in_any_folder(self):
        """「手工重跑看报错」给的命令照抄就能用：在钉了没装的 python 的项目里，看到的也是色板助手的输出，不是垫片的报错。"""
        self.sb.install()
        self.sb.make_cache()
        with open(os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'), 'w') as f:
            f.write(f'{int(time.time())}\n')
        r = self.sb.run()
        self.assertIn('手工重跑看报错：', r.stdout)
        command = r.stdout.split('手工重跑看报错：', 1)[1].splitlines()[0]
        self.assertIn('/tmp/palette.txt', command)
        b, proj, out = self.sb.minimal_path(), os.path.join(self.sb.d, 'proj'), os.path.join(self.sb.d, 'palette.txt')
        os.makedirs(proj)
        self.sb.fake(b, 'python3', f'#!/bin/sh\nif [ "$(pwd -P)" = "{os.path.realpath(proj)}" ]; then '
                                   f'echo "version 3.12.1 is not installed" >&2; exit 1; fi\nexec "{sys.executable}" "$@"\n')
        r = subprocess.run([BASE_BASH, '-c', command.replace('/tmp/palette.txt', out)], cwd=proj,
                           env=dict(self.sb.env, PATH=b), capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, os.path.isfile(out)), (0, True), r.stdout + r.stderr)

    def test_future_palette_time_passes_and_symlinked_backoff_warns(self):
        """色板时间戳在未来不算故障，说明里点出时钟回拨；退避文件是符号链接时渲染不读它，WARN。"""
        self.sb.install()
        self.sb.make_cache(theme_line=f'THEME=auto/12/tint/on/v{PALETTE_V}', theme_age=-3600)
        target = os.path.join(self.sb.d, 'fail-target')
        with open(target, 'w') as f:
            f.write(f'{int(time.time())}\n')
        os.symlink(target, os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS', r.stdout)
        self.assertIn('时钟回拨', self.sb.detail(r, '缓存/色板'))
        self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN', r.stdout)
        self.assertIn('符号链接', self.sb.detail(r, '缓存/退避'))

    def test_missing_palette_names_the_terminal_readably(self):
        """终端键在文件名里是转义过的（iterm-_cDark_sMode），给人看时要还原。"""
        self.sb.install()
        self.sb.make_cache()
        r = self.sb.run(env={'TERM_PROGRAM': 'iTerm.app', 'ITERM_PROFILE': 'Dark Mode_x'})
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN')
        self.assertIn('本终端（iterm-Dark Mode_x）', self.sb.detail(r, '缓存/色板'))

    def test_old_theme_cache_is_still_usable(self):
        """渲染侧读色板不看 mtime：年龄只影响后台何时重算，不算故障（没有活跃会话时必然偏旧）。"""
        self.sb.install()
        self.sb.make_cache(theme_line=f'THEME=auto/12/tint/on/v{PALETTE_V}', theme_age=THEME_TTL + 60)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS')
        self.assertIn('按需', self.sb.detail(r, '缓存/色板'))

    def test_old_cache_without_ts_reports_round_then_refresh(self):
        """无 .ts 的旧缓存本轮仍沿用，但刷新按 mtime 回填 .ts 后下一轮会隐藏读数。"""
        self.old_cache_without_ts()
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        d = self.sb.detail(r, '缓存/token')
        self.assertIn('沿用', d)
        self.assertIn('回填', d)
        self.assertIn('隐藏', d)

    def test_fresh_status_cache_passes(self):
        self.sb.healthy()
        self.sb.enable_status_page()
        p = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(p, 'w') as f:
            f.write(f'{int(time.time())}\tminor\n')
        os.chmod(p, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'PASS')

    def stale_status_cache(self):
        """开着状态页、状态缓存超过 STATUS_STALE；返回后台记「上次尝试拉取时刻」的 .try 路径。"""
        self.sb.healthy()
        self.sb.enable_status_page()
        p = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(p, 'w') as f:
            f.write(f'{int(time.time()) - STATUS_STALE - 60}\tminor\n')
        os.chmod(p, 0o600)
        return os.path.join(self.sb.cache, 'claude-sl-status.try')

    def test_stale_status_cache_warns(self):
        """近期尝试拉取过、缓存却没更新：拉取在失败。"""
        with open(self.stale_status_cache(), 'w') as f:
            f.write(f'{int(time.time()) - STATUS_STALE + 60}\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN')
        self.assertIn('隐藏', self.sb.detail(r, '缓存/状态页'))

    def test_stale_status_cache_without_recent_attempt_passes(self):
        """没有会话在跑就没人拉取，状态缓存变旧是正常的。"""
        stry = self.stale_status_cache()
        now = int(time.time())
        for label, body in (('没有尝试记录', None), ('尝试也很久以前', f'{now - STATUS_STALE - 60}\n'),
                            ('内容不合法', 'a[$(id)]\n'), ('时间戳在未来', f'{now + 5000}\n')):
            with self.subTest(label):
                if body is not None:
                    with open(stry, 'w') as f:
                        f.write(body)
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '缓存/状态页'), 'PASS', r.stdout)
                self.assertIn('这段时间没有后台刷新，属正常', self.sb.detail(r, '缓存/状态页'))
                self.assertEqual(r.stderr, '')

    def test_corrupt_status_cache_warns(self):
        self.sb.healthy()
        self.sb.enable_status_page()
        p = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(p, 'w') as f:
            f.write('garbage\n')
        os.chmod(p, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN')
        self.assertIn('损坏', self.sb.detail(r, '缓存/状态页'))

    def test_unknown_status_indicator_warns_even_when_fresh(self):
        self.sb.healthy()
        self.sb.enable_status_page()
        with open(os.path.join(self.sb.cache, 'claude-sl-status.cache'), 'w') as f:
            f.write(f'{int(time.time())}\tunexpected\n')
        self.assertEqual(self.sb.status(self.sb.run(), '缓存/状态页'), 'WARN')

    def test_status_page_off_skips_cache_check(self):
        self.sb.healthy()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('status_page = off\n')
        p = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(p, 'w') as f:
            f.write(f'{int(time.time()) - STATUS_STALE - 60}\tminor\n')
        os.chmod(p, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'SKIP')

    def test_status_cache_directory_warns(self):
        self.sb.healthy()
        self.sb.enable_status_page()
        os.makedirs(os.path.join(self.sb.cache, 'claude-sl-status.cache'))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN')
        self.assertIn('普通文件', self.sb.detail(r, '缓存/状态页'))

    def test_status_cache_without_indicator_warns(self):
        self.sb.healthy()
        self.sb.enable_status_page()
        p = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(p, 'w') as f:
            f.write(f'{int(time.time())}\t\n')
        os.chmod(p, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN')
        self.assertIn('indicator', self.sb.detail(r, '缓存/状态页'))

    def test_token_cache_in_another_format_is_flagged(self):
        """首行不是当前格式版本的缓存（旧版留下的、被截断的）渲染侧整份不读，不能只看时间戳。"""
        env = self.sb.healthy()
        for body in ('-\t-\t-\n', 'TOK=999\nhit=98.0\n', ''):
            with open(os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache'), 'w') as f:
                f.write(body)
            r = self.sb.run(env=env)
            self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN', repr(body))
            self.assertIn('格式', self.sb.detail(r, '缓存/token'))

    def test_corrupt_ts_is_reported_as_stale(self):
        """渲染侧把非数字 .ts 判为陈旧；doctor 按 .ts 的 mtime 回退会漏报，必须同样判陈旧。"""
        env = self.sb.healthy()
        with open(os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache.ts'), 'w') as f:
            f.write('garbage\n')
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('时间戳', self.sb.detail(r, '缓存/token'))

    def test_dangling_ts_symlink_is_reported_as_stale(self):
        """渲染侧用 -e || -L 认 .ts：悬空链接也判陈旧；doctor 只看 -e 会漏报成 PASS。"""
        env = self.sb.healthy()
        ts = os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache.ts')
        os.unlink(ts)
        os.symlink('/nonexistent-ccpills-target', ts)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('时间戳', self.sb.detail(r, '缓存/token'))

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_unreadable_config_warns_not_fails(self):
        """渲染脚本对不可读配置只是静默用默认值，状态栏照常工作——不能判 FAIL。"""
        self.sb.install()
        conf = os.path.join(self.sb.cfg, 'claude-statusline.conf')
        with open(conf, 'w') as f:
            f.write('theme = dracula\n')
        os.chmod(conf, 0)
        self.addCleanup(os.chmod, conf, 0o600)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/配置文件'), 'WARN')
        self.assertIn('默认', self.sb.detail(r, '安装/配置文件'))

    def test_config_path_directory_warns(self):
        """配置路径是目录时重定向会失败、配置被忽略；不能因为 -r 通过就报 PASS。"""
        self.sb.healthy()
        conf = os.path.join(self.sb.cfg, 'claude-statusline.conf')
        if os.path.exists(conf):
            os.unlink(conf)
        os.makedirs(conf)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/配置文件'), 'WARN')
        self.assertIn('普通文件', self.sb.detail(r, '安装/配置文件'))

    def test_changed_copies_require_runtime_even_with_valid_markers(self):
        self.sb.healthy()
        marker = os.path.join(self.sb.d, 'executed')
        for name in ('statusline-command.sh', 'subagent-statusline.sh'):
            self.sb.set_installed(lambda src: f'echo {name} >> "{marker}"\n' + src, name)
        r = self.sb.run()
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'SKIP')
        self.assertIn('--runtime', r.stdout)
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS')
        with open(marker) as f:
            self.assertEqual(set(f.read().splitlines()), {'statusline-command.sh', 'subagent-statusline.sh'})

    def test_facts_come_from_installed_copy_first(self):
        """诊断回答的是「装着的那一版会怎么做」：已安装副本能自述（--facts）就以它为准，
        答不出（旧版、被换成别的脚本）才问仓库里的源文件。"""
        self.sb.healthy()

        def nord(src):
            self.assertEqual(src.count('\nTHEME=auto '), 1)
            return src.replace('\nTHEME=auto ', '\nTHEME=nord ')
        self.sb.set_installed(nord)
        self.assertIn('不能上色', self.sb.detail(self.sb.run('--runtime'), '缓存/色板'), '没按已安装副本的 theme=nord 判读')
        self.sb.set_installed('#!/bin/sh\necho hello\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS', '已安装副本答不出时应回落到仓库源文件')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'SKIP', '答不出自述的副本不执行，冒烟也不跑')

    def test_facts_with_nonzero_exit_are_not_used(self):
        """已安装副本打印了看似完整的自述却以非 0 退出（中途出错）：这份输出不可信，问仓库源文件。"""
        self.sb.healthy()
        src = os.path.join(SRC, 'statusline-command.sh')
        self.sb.set_installed('#!/usr/bin/env bash\n# cc-pills-facts=\n'
                              f'"$BASH" "{src}" --facts | sed "s/^theme=.*/theme=nord/"\nexit 3\n')
        r = self.sb.run('--runtime')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('仓库源文件', r.stdout.splitlines()[0])
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS', '用了非 0 退出的副本报出的 theme=nord')

    def test_old_installed_copy_is_not_executed(self):
        """只读承诺：不认识 --facts 的旧副本会把它当普通参数、照常跑一遍（建缓存目录）。
        所以脚本里没有自述标记就不执行它，直接问仓库源文件，并在首行说明装的是旧版。冒烟也
        不跑它：这个文件名不专属于 cc-pills，也不能指望它认 CLAUDE_SL_TMP 这类隔离变量。"""
        self.sb.install()
        ran = os.path.join(self.sb.dest, 'ran')
        for name in ('statusline-command.sh', 'subagent-statusline.sh'):
            self.sb.set_installed('#!/usr/bin/env bash\nmkdir -p "$TMPDIR/claude-sl-$(id -u)"\n'
                                  f'touch "{ran}"\necho hello\n', name)
        r = self.sb.run()
        self.assertFalse(os.path.exists(self.sb.cache), '诊断执行了答不出 --facts 的旧副本')
        self.assertFalse(os.path.exists(ran), '诊断执行了答不出 --facts 的旧副本')
        self.assertEqual(self.sb.status(r, '缓存/根'), 'SKIP')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'SKIP')
        self.assertIn('重装', self.sb.detail(r, '数据/stdin'))
        first = r.stdout.splitlines()[0]
        self.assertIn('旧版', first)
        self.assertIn('install.sh', first)

    def test_facts_of_another_version_are_not_used(self):
        """自述格式版本不认识（比诊断工具新或旧的副本）：它的键不能按这一版的含义读，问仓库源文件。"""
        self.sb.healthy()

        def other_version(src):
            self.assertEqual(src.count('cc-pills-facts=' + FACTS_V), 1)
            return src.replace('cc-pills-facts=' + FACTS_V, 'cc-pills-facts=999').replace('\nTHEME=auto ', '\nTHEME=nord ')
        self.sb.set_installed(other_version)
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS', '用了别的自述版本报出的 theme=nord')
        self.assertIn('仓库源文件', r.stdout.splitlines()[0])

    def test_old_copy_caches_are_not_judged_by_the_new_format(self):
        """装着旧版时磁盘上的 token 缓存是旧格式、旧渲染脚本照常读它：不能按仓库这一版的格式
        报「渲染侧整份不读」。"""
        env = self.sb.healthy()
        self.sb.set_installed('#!/usr/bin/env bash\necho hello\n')
        with open(os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache'), 'w') as f:
            f.write('118M\t736k\t$4.9/h\t1\n')
        r = self.sb.run(env=env)
        self.assertNotIn('格式', self.sb.detail(r, '缓存/token'))
        self.assertEqual(self.sb.status(r, '缓存/token'), 'PASS')

    def test_old_copy_palette_version_is_not_judged(self):
        """装着旧副本时色板缓存是它按自己的格式版本写的：只比主题 / 彩度 / 风格，不比版本。"""
        self.sb.install()
        self.sb.set_installed('#!/usr/bin/env bash\necho hello\n')
        self.sb.make_cache(theme_line=f'THEME=auto/12/tint/on/v{int(PALETTE_V) - 1}')
        self.assertEqual(self.sb.status(self.sb.run(), '缓存/色板'), 'PASS')

    def test_leftover_old_format_caches_do_not_hide_a_stale_one(self):
        """升级后已结束会话的旧格式缓存会留到被清理为止；其间活跃会话的陈旧告警不能被它盖住。"""
        env = self.sb.healthy(tok_age=TOK_STALE + 60)
        ended = os.path.join(self.sb.cache, 'claude-sl-tok-ended.cache')
        with open(ended, 'w') as f:
            f.write('118M\t736k\t-\t1\n')
        with open(ended + '.ts', 'w') as f:
            f.write(f'{int(time.time())}\n')
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertIn('TOK_STALE', self.sb.detail(r, '缓存/token'))

    def test_reports_installed_version(self):
        """提 issue 时要能说清装的是哪一版：首行给出已安装副本的版本；与仓库不同时两个都给。"""
        self.sb.install()
        first = self.sb.run().stdout.splitlines()[0]
        self.assertRegex(first, r'^cc-pills \d+\.\d+\.\d+ ')
        self.assertNotIn('仓库', first)
        self.sb.set_installed(lambda src: re.sub(r'(?m)^VERSION=\S+', 'VERSION=0.0.7', src, count=1))
        first = self.sb.run('--runtime').stdout.splitlines()[0]
        self.assertIn('cc-pills 0.0.7 ', first)
        self.assertRegex(first, r'仓库 \d+\.\d+\.\d+')

    def test_config_last_line_without_newline_is_checked(self):
        """末行没有换行符也要解析：渲染侧会读它，诊断不能漏看这一行。"""
        self.sb.install()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = dracula\nno_such_key = 1')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/配置文件'), 'WARN')
        self.assertIn('no_such_key', self.sb.detail(r, '安装/配置文件'))

    def test_nonexistent_price_date_and_timezone_are_flagged(self):
        """外形对、日期 / 时区不存在的配置值，计价助手会因它报错：配置检查不能报 PASS。"""
        self.sb.install()
        conf = os.path.join(self.sb.cfg, 'claude-statusline.conf')
        for line, word in (('model_price_at = 2026-02-30T00:00:00Z,m1,1,2,3,4,5', 'model_price_at'),
                           ('budget_timezone = Asia/Nowhere', 'budget_timezone')):
            if word == 'budget_timezone':
                z = subprocess.run(['python3', '-I', '-c', 'import zoneinfo; zoneinfo.ZoneInfo("Asia/Taipei")'],
                                   capture_output=True, timeout=30)
                if z.returncode != 0:
                    continue
            with open(conf, 'w') as f:
                f.write(line + '\n')
            r = self.sb.run()
            self.assertEqual(self.sb.status(r, '安装/配置文件'), 'WARN', line)
            self.assertIn(word, self.sb.detail(r, '安装/配置文件'))
        with open(conf, 'w') as f:
            f.write('model_price_at = 2028-02-29T00:00:00Z,m1,1,2,3,4,5\n')
        self.assertEqual(self.sb.status(self.sb.run(), '安装/配置文件'), 'PASS')

    def test_invalid_p_ctx_is_not_colourable(self):
        """渲染侧只接受 [0-9;] 的 P_CTX，非法值等于没有：此时整行无色，不能报 PASS。"""
        self.sb.install()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = dracula\n')
        os.makedirs(self.sb.cache, exist_ok=True)
        os.chmod(self.sb.cache, 0o700)
        p = os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache')
        with open(p, 'w') as f:
            f.write(f'THEME=dracula/12/tint/on/v{PALETTE_V}\nNAME=dracula\nP_CTX=garbage\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN')
        self.assertIn('无色', self.sb.detail(r, '缓存/色板'))

    def test_palette_missing_a_rendered_key_is_not_colourable(self):
        """P_CTX 合法、但缺 T_DIM 这类没有同层级旧键可退的颜色（写了一半 / 手工改过）：渲染会拼出非法 SGR，
        整份不用（12-10）。诊断同口径，不能报 PASS。"""
        self.sb.install()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = dracula\n')
        self.sb.make_cache(theme_line=f'THEME=dracula/12/tint/on/v{PALETTE_V}')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS', '前提：写全的色板可用')
        p = os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache')
        with open(p) as f:
            rows = [l for l in f if not l.startswith('T_DIM=')]
        with open(p, 'w') as f:
            f.writelines(rows)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN')
        self.assertIn('无色', self.sb.detail(r, '缓存/色板'))

    def test_leftover_lock_passes(self):
        """超过 LOCK_STALE 的空锁不需要处理：活跃会话下一轮刷新就抢掉，已结束会话的由每日清理在 30 天后
        删掉——报 PASS 并说明，而不是一条永远不必处理的 WARN。"""
        self.sb.healthy()
        lock = os.path.join(self.sb.cache, 'claude-sl-lock-doctor')
        os.makedirs(lock)
        old = time.time() - LOCK_STALE - 60
        os.utime(lock, (old, old))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'PASS')
        d = self.sb.detail(r, '缓存/锁')
        self.assertIn('残锁', d)
        self.assertIn('下次刷新时会清除', d)
        self.assertIn(f'{CACHE_MAX_AGE} 天', d)
        d = self.sb.detail(self.sb.run(env={'CLAUDE_SL_TMP': self.sb.cache}), '缓存/锁')
        self.assertNotIn(f'{CACHE_MAX_AGE} 天', d, '显式 CLAUDE_SL_TMP 不清理，不能说多少天后会删')
        self.assertIn('CLAUDE_SL_TMP', d)
        # 天数取自已安装副本的自述，不在诊断侧另抄；装着答不出这一版自述的旧副本时不知道它清不清理锁
        # （1.0.6 及更早不清理）：不能说会删
        self.sb.set_installed(lambda src: src.replace('CACHE_MAX_AGE=30 ', 'CACHE_MAX_AGE=7 ', 1))
        self.assertIn('7 天', self.sb.detail(self.sb.run('--runtime'), '缓存/锁'))
        self.sb.set_installed(lambda src: src.replace('cc-pills-facts=' + FACTS_V, 'cc-pills-facts=2', 1))
        d = self.sb.detail(self.sb.run('--runtime'), '缓存/锁')
        self.assertNotIn(' 天后', d)
        self.assertIn('rmdir', d)

    def test_backoff_does_not_claim_no_colour_when_theme_still_matches(self):
        """渲染侧只要求缓存的主题部分与当前 THEME 相同、且有 P_CTX 就上色；chroma / 风格 /
        版本不符只会触发后台重算。此时 .fail 存在也不能说「整行无色」。"""
        self.sb.install()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('theme = dracula\n')
        # 主题相同、格式版本旧：渲染侧照常上色
        self.sb.make_cache(theme_line=f'THEME=dracula/12/tint/on/v{PALETTE_V}old')
        with open(os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'), 'w') as f:
            f.write(f'{int(time.time())}\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN')
        self.assertNotIn('整行无色', self.sb.detail(r, '缓存/退避'))

    def test_inactive_theme_backoff(self):
        self.sb.healthy()
        cache = os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache')
        os.unlink(cache)
        now = int(time.time())
        for stamp, reason in ((str(2**64 + now), '时间戳无效'), ('bad', '时间戳无效'),
                              (str(now + 3600), '时间戳无效'),
                              (str(now) + '\tTHEME=old', '配置已改变'),
                              (str(now - THEME_TTL), '退避期已过')):
            with self.subTest(stamp=stamp):
                with open(cache + '.fail', 'w') as f:
                    f.write(stamp + '\n')
                r = self.sb.run()
                self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN')
                detail = self.sb.detail(r, '缓存/退避')
                self.assertIn(reason, detail)
                self.assertIn('下次刷新', detail)

    def test_theme_backoff_file_is_reported(self):
        self.sb.healthy()
        with open(os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'), 'w') as f:
            f.write(f'{int(time.time())}\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN')

    # ── 5. 数据来源：CC Switch 库 ───────────────────────────────────────
    def test_default_relay_does_not_probe_ccswitch(self):
        self.sb.healthy()
        self.sb.make_ccswitch(columns=None)
        r = self.sb.run(env={'ANTHROPIC_BASE_URL': 'https://relay.example'})
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'SKIP')
        self.assertIn('本地 Transcript', self.sb.detail(r, '数据/CCSwitch库'))

    def test_relay_from_settings_env_warns(self):
        """CC Switch 的标准写法是把 BASE_URL 写进 settings.json 的 env；只查 shell 变量会得出
        相反结论（SKIP 而不是「中转站但没库」）。"""
        self.sb.healthy()
        self.sb.use_ccswitch()
        s = {'statusLine': {'type': 'command',
                            'command': f'bash {self.sb.dest}/statusline-command.sh'},
             'subagentStatusLine': {'type': 'command',
                                    'command': f'bash {self.sb.dest}/subagent-statusline.sh'},
             'env': {'ANTHROPIC_BASE_URL': 'https://relay.example?token=SUPERSECRET123',
                     'ANTHROPIC_AUTH_TOKEN': 'tok_live_should_not_leak'}}
        self.sb.write_settings(s)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        d = self.sb.detail(r, '数据/CCSwitch库')
        self.assertIn('settings.json', d)
        self.assertIn('ANTHROPIC_BASE_URL=relay.example', d)
        self.assertNotIn('SUPERSECRET123', r.stdout)
        self.assertNotIn('tok_live_should_not_leak', r.stdout)

    def test_relay_host_hides_password_with_slash(self):
        """密码里有未编码的 /：先截路径再去 user:pass@ 会把「user:pass 的前半」当成 host 显示。"""
        self.sb.healthy()
        self.sb.use_ccswitch()
        self.sb.write_settings({'statusLine': {'type': 'command',
                                               'command': f'bash {self.sb.dest}/statusline-command.sh'},
                                'env': {'ANTHROPIC_BASE_URL': 'https://usr:pa/ss@relay.example/v1'}})
        r = self.sb.run()
        self.assertIn('ANTHROPIC_BASE_URL=relay.example', self.sb.detail(r, '数据/CCSwitch库'))
        self.assertNotIn('usr:pa', r.stdout)

    def test_relay_from_settings_env_beats_shell_official(self):
        """Claude Code 把 settings 的 env 注入状态栏进程；shell 里的旧官方地址不能盖掉它。"""
        self.sb.healthy()
        self.sb.use_ccswitch()
        s = {'statusLine': {'type': 'command',
                            'command': f'bash {self.sb.dest}/statusline-command.sh'},
             'env': {'ANTHROPIC_BASE_URL': 'https://relay.example/v1'}}
        self.sb.write_settings(s)
        r = self.sb.run(env={'ANTHROPIC_BASE_URL': 'https://api.anthropic.com'})
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        d = self.sb.detail(r, '数据/CCSwitch库')
        self.assertIn('relay.example', d)
        self.assertIn('settings.json', d)

    def test_invalid_settings_base_url_falls_back_to_shell(self):
        """不是字符串 / 空串 / 含 NUL（进不了环境变量）的值按没有处理，回落 shell。"""
        self.sb.healthy()
        self.sb.use_ccswitch()
        for value in ({'bad': 'invalid-shape'}, '', 'https://invalid\0-host'):
            with self.subTest(value=value):
                self.sb.write_settings({'env': {'ANTHROPIC_BASE_URL': value}})
                r = self.sb.run(env={'ANTHROPIC_BASE_URL': 'https://relay.example'})
                self.assertEqual(r.stderr, '')
                detail = self.sb.detail(r, '数据/CCSwitch库')
                self.assertIn('ANTHROPIC_BASE_URL=relay.example（shell', detail)
                self.assertNotIn('invalid', detail)

    def test_settings_base_url_with_control_chars_is_judged_by_renderer(self):
        """settings 的值带控制字符（尾部 \n / \t）时算不算中转站由渲染脚本的自述判（12-08 用户裁定）：
        doctor 不自己过滤、不回落 shell，结论与 --facts 的 relay_env 一致；只在显示 host 时剔除控制字符。
        官方地址带尾部换行时渲染侧按中转站处理，所以值必须原样（含尾部换行）交给它。"""
        self.sb.healthy()
        self.sb.use_ccswitch()
        official = 'https://api.anthropic.com'
        for value, host in ((official + '\n', 'api.anthropic.com'), (official + '\t', 'api.anthropic.com'),
                            ('https://relay.example\n', 'relay.example'),
                            ('https://re\tlay.example\x1b[31m/v1\n', 'relay.example[31m')):
            with self.subTest(value=value):
                facts = subprocess.run([BASE_BASH, os.path.join(SRC, 'statusline-command.sh'), '--facts'],
                                       env=dict(self.sb.env, ANTHROPIC_BASE_URL=value), text=True,
                                       capture_output=True, stdin=subprocess.DEVNULL, timeout=60).stdout
                self.assertIn('\nrelay_env=1\n', facts, '前提：渲染脚本把这个值当中转站')
                self.sb.write_settings({'env': {'ANTHROPIC_BASE_URL': value}})
                r = self.sb.run(env={'ANTHROPIC_BASE_URL': official})   # shell 里是官方地址：回落就会报订阅
                self.assertEqual(r.stderr, '')
                self.assertNotEqual(self.sb.status(r, '数据/CCSwitch库'), 'SKIP', r.stdout)
                self.assertIn(f'ANTHROPIC_BASE_URL={host}（settings.json 的 env）',
                              self.sb.detail(r, '数据/CCSwitch库'))
                self.assertIn('「中转站」', self.sb.detail(r, '数据/计费模式'))
                self.assertFalse(re.search(r'[\x00-\x09\x0b-\x1f\x7f]', r.stdout), '控制字符进了输出')

    def test_db_is_not_opened_in_subscription_mode(self):
        """订阅模式渲染侧从不打开 CC Switch 库（tokens.py 约束 7），诊断也不该打开。"""
        self.sb.healthy()
        d = os.path.dirname(self.sb.make_ccswitch(columns=None))
        before = sorted(os.listdir(d))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'SKIP')
        self.assertIn('不会打开', self.sb.detail(r, '数据/CCSwitch库'))
        self.assertEqual(sorted(os.listdir(d)), before)

    def test_relay_without_db_warns(self):
        env = self.sb.healthy(relay=True)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')

    def test_ccswitch_db_fifo_warns_without_hanging(self):
        """库路径是 FIFO 时 -e / -r 都通过，但 python 一打开就会阻塞到有写端——诊断会永久挂住。
        必须在读之前按普通文件判掉；这个用例的短 timeout 就是「挂住即失败」。"""
        env = self.sb.healthy(relay=True)
        db = os.path.join(self.sb.home, '.cc-switch', 'cc-switch.db')
        os.makedirs(os.path.dirname(db), exist_ok=True)
        os.mkfifo(db)
        r = subprocess.run([BASE_BASH, DOCTOR], capture_output=True, text=True,
                           env=dict(self.sb.env, **env), timeout=30)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN', r.stdout)
        self.assertIn('普通文件', self.sb.detail(r, '数据/CCSwitch库'))

    def test_unreadable_db_warns(self):
        env = self.sb.healthy(relay=True)
        db = os.path.join(self.sb.home, '.cc-switch', 'cc-switch.db')
        os.makedirs(os.path.dirname(db))
        with open(db, 'w') as f:
            f.write('这不是数据库' * 100)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        self.assertIn('$x*', self.sb.detail(r, '数据/CCSwitch库'))

    def test_db_is_opened_read_only(self):
        """真实库只允许只读：跑完之后字节完全不变。"""
        env = self.sb.healthy(relay=True)
        db = self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')])
        os.chmod(db, 0o600)
        with open(db, 'rb') as f:
            before = hashlib.sha256(f.read()).hexdigest()
        mtime = os.stat(db).st_mtime
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS')
        with open(db, 'rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), before)
        self.assertEqual(os.stat(db).st_mtime, mtime)

    def test_db_without_providers_table_warns(self):
        """旧库没有 providers 表：渲染侧容忍（只是隐藏日限额），诊断不能判 FAIL。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch(columns=None)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        self.assertIn('providers', self.sb.detail(r, '数据/CCSwitch库'))

    def test_db_without_limit_column_warns(self):
        """providers 缺 limit_daily_usd 列时渲染侧返回 (None, None)、隐藏日限额。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1)], columns='minimal')
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        self.assertIn('日限额', self.sb.detail(r, '数据/CCSwitch库'))

    def test_db_without_limit_is_skip(self):
        """供应商唯一但没有日限额：日限额项本来就不显示，属正常配置，不该报 WARN。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, None, None)])
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'SKIP')
        self.assertIn('正常', self.sb.detail(r, '数据/CCSwitch库'))

    def test_modified_installed_tokens_helper_is_not_executed(self):
        """默认只运行仓库里的 tokens 助手；与自述同一信任边界，有差异的已安装副本仅在 --runtime 执行。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 50, None)])
        marker = os.path.join(self.sb.d, 'tokens-ran')
        with open(os.path.join(self.sb.dest, 'statusline-tokens.py'), 'w') as f:
            f.write('#!/usr/bin/env python3\nimport sys\n'
                    f'open({marker!r}, "a").write("x")\nprint("1\\t1\\tok")\nsys.exit(0)\n')
        r = self.sb.run(env=env)
        self.assertFalse(os.path.exists(marker), '默认 doctor 执行了有差异的已安装 tokens 助手')
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS', r.stdout)
        r = self.sb.run('--runtime', env=env)
        self.assertTrue(os.path.exists(marker), '--runtime 应允许执行差异副本')

    def test_db_with_invalid_limit_warns(self):
        """限额为 0 / 非数字时渲染侧按「未设置」处理，诊断不能说「口径可确定」。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 0, None)])
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        self.assertIn('日限额', self.sb.detail(r, '数据/CCSwitch库'))

    def test_limit_state_matches_tokens_current_provider(self):
        """doctor 经 --provider-state 调用的探针与 CCSwitchLedger.current_provider 同源（limit_state）；
        这里锁的是 doctor 把探针结果映射成状态的那一层，以 current_provider 为 oracle。

        唯一必须锁死的语义是「PASS ⇔ 上游认为限额可用」；未设置与非法值都隐藏，
        至于报 SKIP 还是 WARN 是诊断自身的分级，不在这里约束。
        """
        env = self.sb.healthy(relay=True)
        cases = [
            ('full', '{"limitDailyUsd": 50}', 99),      # meta 压过旧列
            ('full', '{"limitDailyUsd": "abc"}', 50),   # 非法值不回落旧列
            ('full', '{}', 50),                         # 空对象回落旧列
            ('full', None, 50),                         # 没有 meta 回落旧列
            ('full', '[1]', 50),                        # meta 不是对象
            ('full', '{"limitDailyUsd": null}', 50),    # 明确写 null
            ('no_meta', None, 50),                      # 旧库没有 meta 列
        ]
        for columns, meta, col in cases:
            with self.subTest(meta=meta, col=col):
                row = ('p1', 'claude', 1, col) + ((meta,) if columns == 'full' else ())
                db = self.sb.make_ccswitch([row], columns=columns)
                ro = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
                try:
                    _, lim = TOKENS.CCSwitchLedger(ro).current_provider()
                finally:
                    ro.close()
                r = self.sb.run(env=env)
                st = self.sb.status(r, '数据/CCSwitch库')
                if lim is not None:
                    self.assertEqual(st, 'PASS', r.stdout)
                else:
                    self.assertNotEqual(st, 'PASS', r.stdout)

    def test_relay_without_unique_provider_warns(self):
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([])
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
        self.assertIn('供应商', self.sb.detail(r, '数据/CCSwitch库'))

    def test_unattributable_current_provider_warns(self):
        """当前供应商唯一但 ID 为空 / 是 _session：账本行归不到它头上，日限额与预测隐藏，要单独说明
        （不能并进「日限额值非法」——限额本身是好的）。"""
        env = self.sb.healthy(relay=True)
        for pid in ('', '   ', '_session'):
            with self.subTest(pid=pid):
                db = self.sb.make_ccswitch([(pid, 'claude', 1, 50, None)])
                probe = subprocess.run(['python3', os.path.join(SRC, 'statusline-tokens.py'),
                                        '--provider-state', db], capture_output=True, text=True, timeout=60)
                self.assertEqual(probe.stdout.split('\t')[1:], ['1', 'unattributed\n'], '前提：探针报 unattributed')
                r = self.sb.run(env=env)
                self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN')
                self.assertIn('可归属', self.sb.detail(r, '数据/CCSwitch库'))

    # ── 已安装副本不可读（chmod 000）────────────────────────────────────
    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_unreadable_installed_copy_fails_with_chmod_advice(self):
        """副本在但读不了：bash 读不进来，状态栏是空的。不能把 Permission denied 漏到 stderr，
        不能说成「旧版，先重装」或「与仓库不一致」，结论不能是「可以工作」；修法是 chmod。"""
        env = self.sb.healthy()
        p = os.path.join(self.sb.dest, 'statusline-command.sh')
        os.chmod(p, 0)
        self.addCleanup(os.chmod, p, 0o755)
        r = self.sb.run(env=env)
        self.assertEqual(r.stderr, '', f'泄漏了 stderr：{r.stderr!r}')
        first = r.stdout.splitlines()[0]
        self.assertIn('不可读', first)
        self.assertNotIn('旧版', r.stdout)
        self.assertNotIn('重装', r.stdout)
        for name in ('安装/副本-statusline-command.sh', '安装/statusLine'):
            self.assertEqual(self.sb.status(r, name), 'FAIL', r.stdout)
            self.assertIn('存在但不可读', self.sb.detail(r, name))
        self.assertEqual(r.stdout.count(f'修：chmod u+r "{p}"'), 2, r.stdout)
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'SKIP', r.stdout)
        self.assertIn('不可读', self.sb.detail(r, '数据/stdin'))
        self.assertEqual(r.returncode, 1)
        self.assertNotIn('可以工作', r.stdout)
        self.assertIn('很可能不工作', r.stdout)

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_unreadable_helper_copies_fail(self):
        """tokens / theme 助手与面板脚本同理：读不了等于没装，报 FAIL 与 chmod，不说「与仓库不一致」。
        中转站的限额探针此时改用仓库里的 tokens 助手，不把「助手读不了」说成「库打不开」。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')])
        for name in ('statusline-tokens.py', 'statusline-theme.py', 'subagent-statusline.sh'):
            with self.subTest(name=name):
                p = os.path.join(self.sb.dest, name)
                mode = os.stat(p).st_mode & 0o777
                os.chmod(p, 0)
                try:
                    r = self.sb.run(env=env)
                finally:
                    os.chmod(p, mode)
                self.assertEqual(r.stderr, '', f'泄漏了 stderr：{r.stderr!r}')
                self.assertEqual(self.sb.status(r, f'安装/副本-{name}'), 'FAIL', r.stdout)
                self.assertIn('存在但不可读', self.sb.detail(r, f'安装/副本-{name}'))
                self.assertIn(f'修：chmod u+r "{p}"', r.stdout)
                self.assertNotIn('不一致', r.stdout)
                self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS', r.stdout)
                self.assertEqual(self.sb.status(r, '安装/subagentStatusLine'),
                                 'FAIL' if name == 'subagent-statusline.sh' else 'PASS', r.stdout)
                self.assertEqual(r.returncode, 1)

    # ── 默认缓存根还没创建：各项说法要一致 ──────────────────────────────
    def test_uncreated_default_root_is_not_called_unusable(self):
        """默认根还没创建时 缓存/根 说「首次后台刷新会创建」，后面各项就不能再说「缓存根不可用」
        「后台刷新会整轮放弃写缓存」。显式 CLAUDE_SL_TMP 不存在才是不可用（不会代建），文案照旧。"""
        self.sb.install()
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/根'), 'SKIP')
        self.assertIn('首次后台刷新会以 0700 创建', self.sb.detail(r, '缓存/根'))
        cache = {k: v for k, v in self.sb.checks(r).items() if k.startswith('缓存/')}
        for name in ('缓存/权限', '缓存/色板', '缓存/token', '缓存/状态页', '缓存/锁', '缓存/面板状态',
                     '缓存/面板锁', '缓存/后台刷新'):
            self.assertEqual(cache[name][0], 'SKIP', r.stdout)
            self.assertIn('缓存根还没创建', cache[name][1])
        for name, (_, detail) in cache.items():
            self.assertNotIn('不可用', detail, name)
            self.assertNotIn('放弃', detail, name)
        self.assertIn('首次后台刷新会创建', cache['缓存/后台刷新'][1])
        r = self.sb.run(env={'CLAUDE_SL_TMP': os.path.join(self.sb.d, 'missing-slt')})
        self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL')
        self.assertIn('后台刷新不会创建', self.sb.detail(r, '缓存/根'))
        self.assertEqual(self.sb.detail(r, '缓存/后台刷新'), '缓存根不可用，后台刷新会整轮放弃写缓存')
        for name in ('缓存/权限', '缓存/色板', '缓存/token', '缓存/状态页', '缓存/锁', '缓存/面板状态',
                     '缓存/面板锁'):
            self.assertEqual(self.sb.detail(r, name), '缓存根不可用')

    # ── 苹果 SQLite：只读打不开没有旁文件的 WAL 库 ───────────────────────
    def apple_python_env(self, env):
        """PATH 里的 python3 换成 macOS 自带的那个（链接苹果的 SQLite）；本机没有这个限制就跳过。"""
        if not blocks_wal_ro(APPLE_PY):
            self.skipTest(f'{APPLE_PY} 没有苹果 SQLite 的只读限制（不是 macOS，或没装命令行工具）')
        b = os.path.join(self.sb.d, 'applebin')
        os.makedirs(b, exist_ok=True)
        self.sb.fake(b, 'python3', f'#!/bin/sh\nexec {APPLE_PY} "$@"\n')
        return dict(env, PATH=b + os.pathsep + BASE_PATH)

    def test_apple_sqlite_cannot_read_wal_ledger_without_side_files(self):
        """12-10 用户裁定：账本是 WAL 模式、旁边没有 -wal，而 python3 链接的是苹果的 SQLite 时，
        只读打不开，费用悄悄回落成 $x*。诊断要说出原因和两条出路；判断过程不能在账本旁边留下
        任何文件，也不改账本。"""
        env = self.apple_python_env(self.sb.healthy(relay=True))
        db = self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')], wal=True)
        with open(db, 'rb') as f:
            before = f.read()
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN', r.stdout)
        d = self.sb.detail(r, '数据/CCSwitch库')
        for s in ('WAL', '-wal', '只读', '苹果', '$x*'):
            self.assertIn(s, d)
        self.assertRegex(r.stdout, r'修：打开 CC Switch.*python3 指向非系统自带的 python')
        self.assertNotIn('无法只读打开', r.stdout)
        self.assertEqual(os.listdir(os.path.dirname(db)), ['cc-switch.db'], '账本旁边多了文件')
        with open(db, 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(r.stderr, '')
        self.assertEqual(r.returncode, 0, r.stdout)
        # 探测用的 python 不能被当前目录里的同名模块带偏（诊断通常就在用户的项目目录里跑）
        proj = os.path.join(self.sb.d, 'proj')
        os.makedirs(proj)
        with open(os.path.join(proj, 'sqlite3.py'), 'w') as f:
            f.write('raise ImportError("项目里的同名模块")\n')
        r = subprocess.run([BASE_BASH, DOCTOR], capture_output=True, text=True, cwd=proj,
                           env=dict(self.sb.env, **env), timeout=120)
        self.assertIn('WAL', self.sb.detail(r, '数据/CCSwitch库'), r.stdout)

    def test_apple_sqlite_hint_needs_a_wal_ledger_without_wal_file(self):
        """同一个 python3，账本不是 WAL、或 -wal 在（CC Switch 开着）时读得了：不出提示，照常判限额。
        账本不存在 / 订阅模式也不出提示。"""
        env = self.apple_python_env(self.sb.healthy(relay=True))
        row = ('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')
        db = self.sb.make_ccswitch([row])                       # 不是 WAL
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS', r.stdout)
        db = self.sb.make_ccswitch([row], wal=True)             # WAL，写连接开着：-wal 在
        writer = sqlite3.connect(db)
        try:
            writer.execute('INSERT INTO proxy_request_logs VALUES (1)')
            writer.commit()
            self.assertTrue(os.path.exists(db + '-wal'), '前提：写连接开着时 -wal 在')
            r = self.sb.run(env=env)
        finally:
            writer.close()
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS', r.stdout)
        self.assertNotIn('WAL', r.stdout)
        for suffix in ('', '-wal', '-shm'):
            if os.path.exists(db + suffix):
                os.unlink(db + suffix)
        with open(db, 'wb') as f:                               # 第 18–19 字节凑巧是 02 02 的非 SQLite 文件
            f.write(b'\x02' * 4096)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN', r.stdout)
        self.assertIn('无法只读打开', self.sb.detail(r, '数据/CCSwitch库'))
        self.assertNotIn('WAL', r.stdout)
        os.unlink(db)
        r = self.sb.run(env=env)                                # 账本不存在
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN', r.stdout)
        self.assertIn('未找到', self.sb.detail(r, '数据/CCSwitch库'))
        self.assertNotIn('WAL', r.stdout)
        db = self.sb.make_ccswitch([row], wal=True)             # 订阅模式：根本不看账本
        r = self.sb.run(env={k: v for k, v in env.items() if k != 'ANTHROPIC_BASE_URL'})
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'SKIP', r.stdout)
        self.assertNotIn('WAL', r.stdout)
        self.assertEqual(os.listdir(os.path.dirname(db)), ['cc-switch.db'])

    def test_standard_sqlite_reads_wal_ledger_without_hint(self):
        """python3 链接标准 SQLite 时，没有旁文件的 WAL 账本只读打得开（与渲染同一种访问）：
        不出苹果 SQLite 的提示，照常判限额。"""
        if blocks_wal_ro(shutil.which('python3')):
            self.skipTest('PATH 里的 python3 就是带苹果 SQLite 限制的那个')
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')], wal=True)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'PASS', r.stdout)
        self.assertNotIn('WAL', r.stdout)

    def test_billing_mode_is_unknown_without_stdin(self):
        self.sb.healthy()
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '数据/计费模式'), 'UNKNOWN')

    # ── 6. 冒烟：用夹具真跑一次已安装脚本 ───────────────────────────────
    def test_smoke_render_parses_fixture(self):
        env = self.sb.healthy()
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS')
        self.assertIn('不同', self.sb.detail(r, '数据/stdin'))

    def test_smoke_in_tmpdir_with_json_metacharacters(self):
        self.sb.install()
        tmpdir = os.path.join(self.sb.d, 'tmp "quoted"\\directory')
        os.mkdir(tmpdir)
        r = subprocess.run([BASE_BASH, 'tools/doctor.sh'], cwd=REPO,
                           env=dict(self.sb.env, TMPDIR=tmpdir, CDPATH='.'),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS', r.stdout)

    def test_incomplete_facts_fall_back_to_repository(self):
        self.sb.install()
        for script in ('statusline-command.sh', 'subagent-statusline.sh'):
            self.sb.set_installed(f'echo cc-pills-facts={FACTS_V}\n', script)
        r = self.sb.run('--runtime')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'SKIP')
        self.assertIn('仓库源文件', r.stdout.splitlines()[0])

    def test_facts_missing_cost_source_fall_back_to_repository(self):
        """自述版本相符但缺必填键 cost_source（旧格式的键不能按新版含义读）：改问仓库源文件。"""
        self.sb.install()
        self.sb.set_installed(lambda src: src.replace('  facts_line cost_source "$COST_SOURCE"\n', '', 1))
        r = self.sb.run('--runtime')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('仓库源文件', r.stdout.splitlines()[0])

    def test_relative_config_dir_smoke_passes(self):
        """CLAUDE_CONFIG_DIR 是相对路径时，冒烟会先 cd 到临时目录再执行脚本；入口必须把它
        转成绝对路径，否则健康安装被误报冒烟失败。"""
        rel = os.path.join('rel', 'claude')
        dest = os.path.join(self.sb.d, rel)
        os.makedirs(dest, exist_ok=True)
        env = dict(self.sb.env, CLAUDE_CONFIG_DIR=rel)
        r = subprocess.run([BASE_BASH, INSTALL], cwd=self.sb.d, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(dest, 'settings.json'), 'w') as f:
            json.dump({'statusLine': {'type': 'command',
                                      'command': f'bash {dest}/statusline-command.sh'}}, f)
        r = subprocess.run([BASE_BASH, DOCTOR], cwd=self.sb.d, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS', r.stdout)
        self.assertIn('不同', self.sb.detail(r, '数据/stdin'))

    def test_smoke_detects_stub_that_only_echoes_pwd(self):
        """两份夹具必须在同目录里跑：否则只 printf "$PWD" 的脚本也会因 cwd 不同而「通过」。"""
        self.sb.install()
        self.sb.render_stub('#!/usr/bin/env bash\nprintf "%s" "$PWD"\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')
        self.assertIn('相同', self.sb.detail(r, '数据/stdin'))

    def test_smoke_detects_stub_that_ignores_stdin(self):
        """只会 echo 的脚本也能「非空」，必须靠两份夹具结果不同才判通过。"""
        self.sb.install()
        self.sb.render_stub('#!/usr/bin/env bash\necho hello\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')
        self.assertIn('相同', self.sb.detail(r, '数据/stdin'))

    def test_smoke_detects_passthrough_stub(self):
        """cat 会把两份不同夹具原样输出，差分成立但主渲染没执行——必须拒绝 stdin 原文。"""
        self.sb.install()
        self.sb.render_stub('#!/usr/bin/env bash\ncat\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')
        self.assertIn('原文', self.sb.detail(r, '数据/stdin'))

    def test_smoke_detects_single_field_extractor(self):
        """只提取一个字段的占位脚本也会因两份夹具不同而通过差分，所以要求 ctxin 加任一可辨识字段的渲染形态。"""
        self.sb.install()
        self.sb.render_stub('#!/usr/bin/env bash\njq -r .model.display_name\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')
        self.assertIn('渲染形态', self.sb.detail(r, '数据/stdin'))

    def test_smoke_detects_multi_field_extractor(self):
        """提取 model+ctx% 两个字段的脚本仍不是渲染器：没有 ctxin 的渲染形态（123k）就判 FAIL。"""
        self.sb.install()
        self.sb.render_stub("#!/usr/bin/env bash\n"
                    "jq -r '\"\\(.model.display_name) \\(.context_window.used_percentage)%\"'\n")
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')
        self.assertIn('渲染形态', self.sb.detail(r, '数据/stdin'))

    def test_smoke_is_independent_of_custom_steps(self):
        """即使边距大到会触发自定义降级，冒烟也应检查完整渲染。"""
        env = self.sb.healthy()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('safe_margin = 300\nstep = drop ctx\nstep = drop model\nstep = drop cost\n')
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS')

    def test_smoke_tolerates_truncated_directory(self):
        """truncate_length=1 时目录只剩末段，不能因为匹配不到完整路径就判 FAIL。"""
        self.sb.healthy()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('truncate_length = 1\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'PASS')

    def test_smoke_render_fails_on_silent_script(self):
        self.sb.install()
        self.sb.render_stub('#!/usr/bin/env bash\nexit 0\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')

    def test_smoke_render_detects_guard_fallback(self):
        """bash 版本守卫的最简行「Opus 5.5 · 37%」不能算冒烟通过——那说明主渲染没跑起来。"""
        self.sb.install()
        self.sb.render_stub('#!/usr/bin/env bash\nprintf "Opus 5.5 · 37%%"\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '数据/stdin'), 'FAIL')
        self.assertIn('最简行', self.sb.detail(r, '数据/stdin'))

    # ── 7. 敏感信息过滤 / 不联网 ────────────────────────────────────────
    def test_command_is_scrubbed(self):
        """命令要能显示（否则没法照着修），但凭据形态必须被抹掉。"""
        self.sb.install()
        self.sb.write_settings({'statusLine': {
            'type': 'command',
            'command': 'ANTHROPIC_API_KEY=plain123456; ANTHROPIC_AUTH_TOKEN=tok_live_abcdef; '
                       'echo sk-ant-api03-SECRETabcdef123456; '
                       'curl https://user:pw@relay.example/x; '
                       'x-api-key: possesscret789; Authorization: Basic dXNlcjpwYXNz; '
                       'bearer BearerTOKENvalue123456 bash /wrong/statusline-command.sh'}})
        r = self.sb.run('--verbose')
        self.assertNotIn('user:pw', r.stdout)
        self.assertNotIn('possesscret789', r.stdout)
        self.assertNotIn('dXNlcjpwYXNz', r.stdout)
        self.assertNotIn('plain123456', r.stdout)
        self.assertNotIn('tok_live_abcdef', r.stdout)
        self.assertNotIn('SECRETabcdef123456', r.stdout)
        self.assertNotIn('BearerTOKENvalue123456', r.stdout)
        self.assertIn('ANTHROPIC_API_KEY=***', r.stdout)
        self.assertIn('AUTH_TOKEN=***', r.stdout)
        self.assertIn('sk-***', r.stdout)
        self.assertIn('/wrong/statusline-command.sh', r.stdout, '路径必须留下，否则无法修')

    def test_quoted_and_query_credentials_are_scrubbed(self):
        """DECISIONS 承诺「值可带引号」；URL query 里的 token 也不能漏；Authorization 不带
        scheme、值中间有 #（shell 里是字面字符）也要整段抹掉。"""
        self.sb.install()
        self.sb.write_settings({'statusLine': {
            'type': 'command',
            'command': 'Bearer "tok_secret"; api_key="low secret"; x-api-key: "key secret"; '
                       'Authorization: Basic "auth secret"; '
                       'curl "https://relay.example/x?token=SECRET987&key=SECRET888&page=2"; '
                       'curl -H "Authorization: noscheme777"; API_KEY=abc#hashtail666; '
                       # 11-25 用户裁定扩充的形态
                       'PASSWORD=pw111 DB_SECRET=sec222 GITHUB_PAT=pat333 --api-key ak444 --token tk555 '
                       '-H "X-Auth-Token: xat666" -H "api-key: hk777" ghp_abcdefghijklmnop888 '
                       'github_pat_11ABCDEFGHIJ999xyz PATH=/keep/me; '
                       'bash /wrong/statusline-command.sh'}})
        r = self.sb.run('--verbose')
        for s in ('tok_secret', 'low secret', 'key secret', 'auth secret',
                  'SECRET987', 'SECRET888', 'noscheme777', 'hashtail666', 'pw111', 'sec222', 'pat333',
                  'ak444', 'tk555', 'xat666', 'hk777', 'abcdefghijklmnop888', 'ABCDEFGHIJ999xyz'):
            self.assertNotIn(s, r.stdout, f'{s!r} 泄露到诊断输出')
        self.assertIn('&page=', r.stdout, 'query 参数结构必须保留，只抹值')
        self.assertIn('PATH=/keep/me', r.stdout, '只抹凭据形态：PATH= 不是 PAT=')
        self.assertIn('/wrong/statusline-command.sh', r.stdout, '路径必须留下，否则无法修')

    def test_scrub_keeps_paths_and_non_credential_names(self):
        """sk- / ghp_ 要有左边界，PAT / AUTH 与 --flag 要有关键词边界：路径与普通名字不能被抹成 ***。"""
        text = ('/Users/leo/task-runner-tool/x.sh risk-analysis disk-usage '
                'high_ghp_abcdefghijklmnopqrst author=leo path=/x OAUTH_URL=x '
                'COMPAT=1 EXPAT=2 --keyboard us --tokenizer x --monkey 1')
        self.assertEqual(self.assert_scrub(text), text)

    def test_scrub_variable_names_ending_with_a_long_keyword(self):
        """名字以 KEY / TOKEN / PASSWORD / PASSWD / SECRET 结尾就抹，不要求前面有 _ / -：
        漏抹 MYKEY= 的代价是密钥被贴出去，误抹 monkey= 只是多几个星号。"""
        self.assert_scrub(
            'MYKEY=k1 DBPASSWORD=p2 ACCESSTOKEN=t3 APPSECRET=s4 ROOTPASSWD=w5 privatekey = v6',
            present=('MYKEY=***', 'DBPASSWORD=***', 'ACCESSTOKEN=***', 'APPSECRET=***',
                     'ROOTPASSWD=***'),
            absent=('k1', 'p2', 't3', 's4', 'w5', 'v6'))

    def test_scrub_quoted_escaped_multiline_and_command_substitution(self):
        """引号 / 转义 / 跨行 / $(…) 里都是同一个值，必须整段抹掉，不能留尾巴。"""
        cases = [
            ('OPENAI_API_KEY=\'q "q\'',
             ('OPENAI_API_KEY=***',), ('q "q', "q'")),
            ('ANTHROPIC_AUTH_TOKEN="aaa\\"bbb ccc" rest',
             ('ANTHROPIC_AUTH_TOKEN=***', ' rest'), ('aaa', 'bbb', 'ccc')),
            # 引号没闭合：抹到输入末尾，不能把后半截留在屏幕上
            ("API_TOKEN='ddd eee", ('API_TOKEN=***',), ('ddd', 'eee')),
            ('API_KEY="fff ggg', ('API_KEY=***',), ('fff', 'ggg')),
            ('X_API_KEY=a\\ b cmd',
             ('X_API_KEY=***', 'cmd'), (' b cmd',)),
            ('TOKEN=$(cat /tmp/x) run',
             ('TOKEN=***', 'run'), ('/tmp/x',)),
            ("SECRET_KEY='abc\ndef' run",
             ('SECRET_KEY=***', 'run'), ('abc', 'def')),
        ]
        for text, present, absent in cases:
            with self.subTest(text=text):
                out = self.assert_scrub(text, present, absent)
                self.assertNotIn('\n', out, f'多行值留下了换行：{out!r}')

    def test_scrub_expanded_variable_and_flag_forms(self):
        """11-30 用户裁定：*PASSWD / *AUTH / bearer=、等号两边空格、-- 参数泛化。"""
        self.assert_scrub(
            'AUTH=abc DB_PASSWD=pw bearer=bk aws_secret_access_key = abc APIKEY=xyz MYAPIKEY=zzz',
            present=('AUTH=***', 'DB_PASSWD=***', 'bearer=***', 'APIKEY=***', 'MYAPIKEY=***'),
            absent=('abc', 'pw', 'bk', 'xyz', 'zzz'))
        self.assert_scrub(
            '--access-token A1 --client-secret=B2 --apikey C3 --api-key D4 --auth-token E5 '
            '--token=F6 --password G7 --passwd H8 --secret I9',
            present=('--access-token ***', '--client-secret=***', '--apikey ***', '--api-key ***',
                     '--auth-token ***', '--token=***', '--password ***', '--passwd ***',
                     '--secret ***'),
            absent=('A1', 'B2', 'C3', 'D4', 'E5', 'F6', 'G7', 'H8', 'I9'))
        self.assert_scrub(
            '--pat J1x --pat=J2x --auth K3x --auth=K4x --proxy-auth L5x --proxy-auth=L6x',
            present=('--pat ***', '--pat=***', '--auth ***', '--auth=***',
                     '--proxy-auth ***', '--proxy-auth=***'),
            absent=('J1x', 'J2x', 'K3x', 'K4x', 'L5x', 'L6x'))
        # 反例：只是以这些关键词开头的参数名不动
        plain = '--patch file --author name --path x'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_pass_and_pwd_names(self):
        """12-01 用户裁定：pass / pwd 作为名字片段加入名单，与 password / secret / token 同等
        对待——变量、export、JSON、YAML、--flag 各形态都要抹。例外：shell 的工作目录变量
        PWD / OLDPWD（整名）的值是路径不是密钥，原样保留。"""
        self.assert_scrub(
            'DB_PASS=hunter2 MYSQL_PWD=hunter2 DB_PWD=hunter2',
            present=('DB_PASS=***', 'MYSQL_PWD=***', 'DB_PWD=***'), absent=('hunter2',))
        self.assert_scrub('export DB_PASS=hunter2', present=('export DB_PASS=***',),
                          absent=('hunter2',))
        self.assert_scrub('{"pass": "hunter2"}', present=('"pass": "***"',),
                          absent=('hunter2',))
        self.assert_scrub('pass: hunter2', present=('pass: ***',), absent=('hunter2',))
        self.assert_scrub('{"db_pwd": "hunter2"}', present=('"db_pwd": "***"',), absent=('hunter2',))
        self.assert_scrub('pwd: hunter2', present=('pwd: ***',), absent=('hunter2',))
        self.assert_scrub('--pass hunter2 --pass=hunter2 --db-pwd hunter2',
                          present=('--pass ***', '--pass=***', '--db-pwd ***'),
                          absent=('hunter2',))
        # 例外：PWD / OLDPWD 是 shell 的工作目录，值是路径，整名原样保留
        for text in ('PWD=/Users/x/proj', 'OLDPWD=/tmp',
                     'PWD=/Users/x/proj OLDPWD=/tmp'):
            self.assertEqual(self.assert_scrub(text), text)

    def test_scrub_passphrase_forms(self):
        """12-01 用户裁定：PASSPHRASE 与 PASS / PASSWORD 同等——变量名以它结尾、--passphrase
        参数（空格与 = 两种）、JSON / YAML 键名含它，都要抹掉值。"""
        self.assert_scrub('GPG_PASSPHRASE=hunter2', present=('GPG_PASSPHRASE=***',),
                          absent=('hunter2',))
        self.assert_scrub('--passphrase hunter2 --passphrase=hunter2',
                          present=('--passphrase ***', '--passphrase=***'), absent=('hunter2',))
        self.assert_scrub('{"passphrase": "hunter2"}', present=('"passphrase": "***"',),
                          absent=('hunter2',))
        self.assert_scrub('passphrase: hunter2', present=('passphrase: ***',), absent=('hunter2',))
        # 反例：名字不以 PASSPHRASE 结尾（PASSPHRASE_HINT）不动
        self.assertEqual(self.assert_scrub('PASSPHRASE_HINT=keep'), 'PASSPHRASE_HINT=keep')

    def test_scrub_sshpass_and_mysql_passwords(self):
        """12-01 用户裁定：只抹 sshpass 后的 -p 值（-p 值 / -p值）；只抹 mysql 系命令后的
        -p值（-p 单独出现是交互式提示，不动后面的词）与 --password=值。"""
        self.assert_scrub('sshpass -p hunter2 ssh host',
                          present=('sshpass -p ***',), absent=('hunter2',))
        self.assert_scrub('sshpass -phunter2 ssh host',
                          present=('sshpass -p***',), absent=('hunter2',))
        for value in ('"two words"', "'two words'", r'two\ words', '"two\nwords"'):
            self.assert_scrub(f'sshpass -p {value} ssh host',
                              present=('sshpass -p *** ssh host',), absent=('two', 'words'))
            self.assert_scrub(f'mysql -u root -p{value} db',
                              present=('mysql -u root -p*** db',), absent=('two', 'words'))
        for cmd in ('mysql -u root -psecret db', 'mariadb -h db -psecret',
                    'mysqldump -uroot -psecret db', 'mysqladmin -psecret ping',
                    '/usr/bin/mysql -psecret db'):
            with self.subTest(cmd=cmd):
                self.assert_scrub(cmd, absent=('secret',))
        self.assert_scrub('mysql --password=hunter2 db',
                          present=('--password=***',), absent=('hunter2',))
        # 反例：-p 在别的命令里是端口；mysql 的 -p 不带空格才是密码
        for plain in ('ssh -p 2222 host', 'docker run -p 8080:80 img',
                      'mysql -p mydb', 'mysql -p'):
            with self.subTest(plain=plain):
                self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_shell_single_quote_backslash_is_literal(self):
        """shell 单引号里反斜杠是字面量：KEY='x\\' 到第二个引号就结束，后面的 TOKEN 要照常抹。
        JSON / Python / YAML 的 \\' 转义规则不受影响（上面的用例）。"""
        self.assert_scrub("KEY='x\\' TOKEN='my secret' bash x",
                          present=('KEY=***', 'TOKEN=***', 'bash x'), absent=('secret', 'my', "'"))
        self.assert_scrub("run --token 'a\\' --password 'b c' go",
                          present=('--token ***', '--password ***', 'go'), absent=('b c', ' c'))
        self.assert_scrub("sshpass -p 'a\\' ssh -o 'x y' host",
                          present=('-p ***', 'ssh -o'), absent=("'a",))
        # 连写的 '' 仍是同一个值
        self.assert_scrub("KEY='it''s' rest", present=('KEY=*** rest',), absent=('it', 's\''))

    def test_scrub_mysql_sshpass_password_after_quoted_arguments(self):
        """-p 之前有带引号的参数（"db.local" / 'a b' / --defaults-file="a b"）时密码照样抹；
        mysql -p db（交互提示）的 db 保留；; 后面别的命令不被牵连；sshpass 的命令词之后的 -p 是端口。"""
        for cmd, kept in (
            ('mysql -h "db.local" -psecret db', 'mysql -h "db.local" -p*** db'),
            ("mysql -h 'db local' -psecret db", "mysql -h 'db local' -p*** db"),
            ('mysql --defaults-file="a b" -e "select 1" -psecret db',
             'mysql --defaults-file="a b" -e "select 1" -p*** db'),
            ('mysqldump -h "x" -u root -p"two words" db', 'mysqldump -h "x" -u root -p*** db'),
            ('mysql -h a 2>&1 -psecret db', 'mysql -h a 2>&1 -p*** db'),
            ('sshpass -P "x" -p hunter2 ssh h', 'sshpass -P "x" -p *** ssh h'),
            ('sshpass -f "a b" -p hunter2 ssh h', 'sshpass -f "a b" -p *** ssh h'),
            ("sshpass -P 'x y' -phunter2 ssh h", "sshpass -P 'x y' -p*** ssh h"),
        ):
            with self.subTest(cmd=cmd):
                got = self.assert_scrub(cmd, absent=('secret', 'hunter2', 'two words'))
                self.assertEqual(got, kept)
        for plain in ('mysql -p db', 'mysql -h "db.local" -p db',
                      'mysql -h a; foo -pXX',
                      'sshpass -e ssh h -p 2222', 'sshpass -P "x" ssh -p 2222 h'):
            with self.subTest(plain=plain):
                self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_mysql_sshpass_long_commands_stay_fast(self):
        """20 KB 的命令：中间参数按完整 shell 词匹配，BSD / GNU sed 的回溯都不能出现指数或明显平方级耗时。"""
        for head, tail in (('mysql ', '-h "d b" x '), ('mysql ', "'a b' "), ('mysql ', 'a '),
                           ('sshpass ', '-f "a b" -x '), ('sshpass ', '-e ')):
            text = head + tail * (20000 // len(tail)) + ' -pleakedpw db'
            for name, bash, sed in self.scrub_variants():
                with self.subTest(head=head, tail=tail, variant=name):
                    t = time.time()
                    out = run_scrub(text, bash=bash, sed=sed)
                    self.assertLess(time.time() - t, 10, '耗时异常')
                    self.assertNotIn('leakedpw', out)

    def test_scrub_expanded_token_prefixes(self):
        """Slack / GitLab / npm / Stripe / AWS 令牌前缀（都带左边界）。"""
        text = ('xoxb-1234567890-abcdefghij xoxp-1234567890-abcdefghij '
                'glpat-ABCDEFGHIJKLMNOPQRST npm_abcdefghijklmnopqrst '
                'sk_live_abcdefghijkl sk_test_abcdefghijkl AKIAABCDEFGHIJKLMNOP')
        self.assert_scrub(text,
                          present=('xoxb-***', 'xoxp-***', 'glpat-***', 'npm_***',
                                   'sk_***', 'AKIA***'),
                          absent=('1234567890', 'ABCDEFGHIJKLMNOPQRST', 'abcdefghijklmnopqrst',
                                  'sk_live_abcdefghijkl', 'sk_test_abcdefghijkl',
                                  'AKIAABCDEFGHIJKLMNOP'))
        # 只认列出的形态：别的 xox 前缀、太短的 AKIA 都不动
        self.assertEqual(self.assert_scrub('xoxq-1234567890 AKIASHORT xoxb-'),
                         'xoxq-1234567890 AKIASHORT xoxb-')

    def test_scrub_json_fragments(self):
        """JSON 里「键名含 key/token/secret/password + 冒号 + 带引号的值」只抹值，键名保留。"""
        text = '{"apiKey":"abc","token": "abc123","client_secret" : "x","path":"/keep/me"}'
        self.assert_scrub(text,
                          present=('"apiKey":"***"', '"token": "***"',
                                   '"client_secret" : "***"', '"path":"/keep/me"'),
                          absent=('abc123', '"x"'))

    def test_scrub_json_with_escaped_quotes(self):
        """shell 双引号里转义过的 JSON（\\"api_key\\": \\"值\\"）也要抹值：键名与值的引号两侧
        允许可选的 \\，结构与转义原样保留，否则命令里的密钥会原样显示。"""
        text = 'echo "{\\"api_key\\": \\"abc123secret\\"}"'
        out = self.assert_scrub(text, present=('api_key',), absent=('abc123secret',))
        self.assertIn(r'\"api_key\": \"***\"', out, out)

    def test_scrub_json_and_python_mixed_quotes(self):
        """JSON / Python 字典里键与值各自的引号可以是单引号或双引号，混用（{"api_key": '…'}、
        {'api_key': "…"}）也不能漏抹：只抹值，键名与引号结构保留。"""
        for text in ('{"api_key": \'abcdef123456\'}',
                     "{'api_key': \"abcdef123456\"}"):
            with self.subTest(text=text):
                self.assert_scrub(text, present=('api_key',), absent=('abcdef123456',))
        self.assertEqual(self.assert_scrub('{"api_key": \'abcdef123456\'}'),
                         '{"api_key": \'***\'}')
        self.assertEqual(self.assert_scrub("{'api_key': \"abcdef123456\"}"),
                         "{'api_key': \"***\"}")

    def test_scrub_json_bare_numeric_value(self):
        """名单内的键跟裸数字值（{"token": 123456789012345}）同样要抹：不是所有 JSON 都加引号。
        单引号键、shell 里转义过的写法（{\\"token\\": 123…}）也要抹。"""
        self.assertEqual(self.assert_scrub("{'token': 123456789012345}", absent=('123456789012345',)),
                         "{'token': ***}")
        self.assertEqual(self.assert_scrub('{"token": 123456789012345}', absent=('123456789012345',)),
                         '{"token": ***}')
        self.assertEqual(self.assert_scrub('{\\"token\\": 123456789012}',
                                           absent=('123456789012',)),
                         '{\\"token\\": ***}')

    def test_scrub_unclosed_json_and_python_value(self):
        """引号没闭合的 JSON / Python 值与变量 / --flag 形态一致：抹到输入末尾，不把半截凭据
        留在屏幕上（普通引号与 shell 里转义过的 \\" 都算）。"""
        for text in ('{"token": "abc', "{'api_key': 'abc",
                     'echo "{\\"token\\": \\"abc'):
            with self.subTest(text=text):
                self.assert_scrub(text, absent=('abc',))
        self.assertEqual(self.assert_scrub('{"token": "abc'), '{"token": "***"')
        self.assertEqual(self.assert_scrub("{'api_key': 'abc"), "{'api_key': '***'")

    def test_scrub_json_keys_with_spaces(self):
        """JSON 键名里的关键词前后允许空格："db pass" / "api key" 同样只抹值、保留键名。"""
        self.assert_scrub('{"db pass": "hunter2", "api key": "abc123"}',
                          present=('"db pass": "***"', '"api key": "***"'),
                          absent=('hunter2', 'abc123'))
        # 反例：键名不含关键词的普通 JSON 不动
        plain = '{"db name": "app", "api url": "https://x"}'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_curl_user_password(self):
        """curl 的 -u / --user：只抹冒号后的密码，保留用户名与参数名；= 与空格两种分隔都算。
        没有冒号（curl 会提示输入密码）不动；-u 只认前面是空白或行首，foo-u 不是参数。"""
        text = ('curl -u admin:hunter2pass x --user=alice:s3cret y -u=bob:pw4 z '
                "--user carol:pw5 w -u 'dave:pw6'")
        out = self.assert_scrub(
            text,
            present=('-u admin:***', '--user=alice:***', '-u=bob:***', '--user carol:***',
                     "-u 'dave:***'"),
            absent=('hunter2pass', 's3cret', 'pw4', 'pw5', 'pw6'))
        self.assertIn('admin:***', out, '用户名必须保留，否则看不出用的是哪个账号')
        # 反例：没有冒号时不抹；foo-u 里的 -u 不是参数
        plain = 'curl -u admin --user bob foo-u carol:dave'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_curl_password_with_the_other_quote(self):
        """密码里带另一种引号（-u "admin:hun'ter" / -u 'admin:hun"ter'）时按开头那个引号配对、
        抹到同一种引号为止：不能停在密码里的另一种引号上留下尾巴。"""
        for text, want in (('curl -u "admin:hun\'ter"', 'curl -u "admin:***"'),
                           ("curl -u 'admin:hun\"ter'", "curl -u 'admin:***'")):
            with self.subTest(text=text):
                self.assertEqual(self.assert_scrub(text, absent=('hun', 'ter"', "ter'")), want)

    def test_scrub_bash_u_is_not_curl_user(self):
        """bash -u 是 nounset 开关，不是 curl 的 --user：后面 ${CLAUDE_CONFIG_DIR:-…} 里的冒号
        不能被当成 user:pass 抹掉，路径必须原样留下（否则用户没法照着修）。curl -u 仍照常抹。"""
        text = 'bash -u "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"'
        self.assertEqual(self.assert_scrub(text), text)
        self.assert_scrub('curl -u admin:secret', present=('curl -u admin:***',), absent=('secret',))

    def test_scrub_curl_user_with_shell_variable(self):
        """curl -u 的用户名允许 $NAME 与完整的 ${NAME}：三种写法都要抹掉冒号后的密码，
        用户名与引号结构保留。未闭合的 ${NAME:-…（bash -u 那条路径）仍不被当成 user:pass。"""
        cases = (
            ('curl -u "$USER:hunter2" https://x', 'curl -u "$USER:***" https://x'),
            ('curl -u $USER:hunter2', 'curl -u $USER:***'),
            ('curl -u ${USER}:hunter2', 'curl -u ${USER}:***'),
        )
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(self.assert_scrub(text, absent=('hunter2',)), want)
        # 反例：未闭合的 ${NAME:-… 不是完整变量名，路径原样保留
        path = 'bash -u "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"'
        self.assertEqual(self.assert_scrub(path), path)

    def test_scrub_pwd_protection_on_later_lines_and_after_quotes(self):
        """PWD / OLDPWD 的保护要在每一行都生效（第一段把换行换成了占位符，左边界要认它），
        且引号后的 PWD= 也是整名：env "PWD=/home/x" a 不能变成 PWD=***。"""
        for text in ('line1\nPWD=/home/x', "line1\nOLDPWD=/tmp/x",
                     'env "PWD=/home/x" a', "env 'OLDPWD=/tmp/x' a"):
            with self.subTest(text=text):
                self.assertEqual(self.assert_scrub(text), text)
        # 仍照常抹：MYSQL_PWD 等不是整名 PWD
        self.assert_scrub('MYSQL_PWD=hunter2 DB_PWD=hunter2',
                          present=('MYSQL_PWD=***', 'DB_PWD=***'), absent=('hunter2',))

    def test_scrub_basic_scheme_and_json_auth_key(self):
        """Basic 与 Bearer 同样处理；JSON 键名含 auth 的带引号值也要抹（键名保留）。"""
        self.assert_scrub('Basic dXNlcjpwYXNz', present=('Basic ***',), absent=('dXNlcjpwYXNz',))
        self.assert_scrub('Authorization: Basic dXNlcjpwYXNz',
                          present=('Authorization: Basic ***',), absent=('dXNlcjpwYXNz',))
        self.assert_scrub(
            '{"Authorization": "topsecret", "x-auth-token": "tok999"}',
            present=('"Authorization"', '"x-auth-token"'),
            absent=('topsecret', 'tok999'))
        # 反例：Basic 后面不是空格（普通单词）不动
        self.assertEqual(self.assert_scrub('Basicity abc'), 'Basicity abc')

    def test_scrub_bearer_with_extra_spaces(self):
        """scheme 与令牌之间允许一个或多个空白：Bearer  abc 也要抹掉。"""
        self.assert_scrub('Bearer  abc', present=('Bearer  ***',), absent=('abc',))
        self.assert_scrub('Authorization: Bearer   tok_xyz',
                          present=('Authorization: Bearer   ***',), absent=('tok_xyz',))

    def test_scrub_header_whitespace_and_basic_extra_spaces(self):
        """请求头的冒号 / scheme 与值之间允许制表符等空白：Authorization:\\tBearer tok 与
        Bearer <空格><Tab> tok 都不能漏；Basic 与 Bearer 一样，一个或多个空白都算。"""
        self.assert_scrub('Authorization:\tBearer tok999',
                          present=('Authorization:\tBearer ***',), absent=('tok999',))
        self.assert_scrub('Authorization: Bearer \t  tok123',
                          present=('Authorization: Bearer \t  ***',), absent=('tok123',))
        self.assert_scrub('X-Foo: Basic  dXNlcjpwYXNzd29yZA',
                          present=('X-Foo: Basic  ***',), absent=('dXNlcjpwYXNzd29yZA',))
        # 反例：普通单词（后面不是空白）不动
        self.assertEqual(self.assert_scrub('Basicity abc'), 'Basicity abc')

    def test_scrub_yaml_key_value(self):
        """YAML：键名含 key/token/secret/password/auth 时抹冒号后的值，保留键名与冒号；
        裸词与单 / 双引号串都算值。URL 的冒号后面没有空白，不能当成键值。"""
        self.assert_scrub(
            'api_key: abc123\npassword: hunter2\nTOKEN: xyz\n'
            "client_secret: \"s3 cret\"\nauth_url: 'https://x/y'\n"
            'url: https://example.com/path\n',
            present=('api_key:', 'password:', 'TOKEN:', 'client_secret:', 'auth_url:',
                     'https://example.com/path'),
            absent=('abc123', 'hunter2', 'xyz', 's3 cret', 'https://x/y'))
        # 反例：冒号后没有空白（URL / api_key:hint）不动
        plain = 'see https://host/path for api_key:hint'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_yaml_quoted_with_escapes_or_unclosed(self):
        """YAML 引号值：双引号里的 \" 不截断抹除；未闭合引号抹到行尾，不留半截凭据。"""
        for text, kept, gone in (
            ('password: "pa\\"ss"', 'password: ***', 'pa\\"ss'),
            ('password: "secret', 'password: ***', 'secret'),
            ("password: 'secret", 'password: ***', 'secret'),
            ("password: 'pa''ss'", 'password: ***', "pa''ss"),
            ("api_key: 'ab\\'cd'", 'api_key: ***', "ab\\'cd"),
        ):
            with self.subTest(text=text):
                got = self.assert_scrub(text)
                self.assertEqual(got, kept)
                self.assertNotIn(gone, got)

    def test_scrub_python_dict(self):
        """Python 字典字面量 {'api_key': 'abc123'}：只抹值，键名与引号结构保留。"""
        self.assert_scrub("{'api_key': 'abc123', 'name': 'leo'}",
                          present=("'api_key':", "'name': 'leo'"), absent=('abc123',))
        # 反例：键名不含关键词的普通字典不动
        self.assertEqual(self.assert_scrub("{'color': 'blue'}"), "{'color': 'blue'}")

    def test_scrub_google_and_huggingface_prefixes(self):
        """AIza…（Google）/ hf_…（HuggingFace）与已有前缀一样要求左边界。"""
        google = 'AIza' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
        hf = 'hf_' + 'Ab3dEf6hIj9kLm2nOp5q'
        self.assert_scrub(f'{google} {hf}', present=('AIza***', 'hf_***'),
                          absent=(google, hf))
        # 反例：太短与左边界不算
        plain = f'AIzaSHORT hf_short x{google}'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_variable_names_with_numeric_suffix(self):
        """KEY / TOKEN / PASSWORD / PASSWD / SECRET 后面允许跟数字或 _数字；PAT / AUTH / BEARER
        的收紧规则不变。"""
        self.assert_scrub(
            'OPENAI_KEY2=k2 API_TOKEN_1=t1 DB_PASSWORD3=p3 ROOT_PASSWD_4=w4 APP_SECRET_5=s5',
            present=('OPENAI_KEY2=***', 'API_TOKEN_1=***', 'DB_PASSWORD3=***',
                     'ROOT_PASSWD_4=***', 'APP_SECRET_5=***'),
            absent=('k2', 't1', 'p3', 'w4', 's5'))
        # 反例：COMPAT2 / EXPAT_1 / AUTHOR2 不含 PAT / AUTH 的整名
        plain = 'COMPAT2=keep1 EXPAT_1=keep2 AUTHOR2=keep3'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_telegram_bot_token_in_path(self):
        """Telegram 路径里的 bot<数字>:<令牌> 只抹令牌，路径原样保留。"""
        tok = 'AAH-abc_DEFghiJKLmnoPQR'
        self.assert_scrub(f'https://api.telegram.org/bot123456789:{tok}/sendMessage',
                          present=('bot123456789:***', '/sendMessage'), absent=(tok,))
        # 反例：不是 bot<数字>: 开头、令牌太短都不抹
        plain = 'https://x/bot123:short robot123:AAH-abc_DEFghiJKLmnoPQR'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_curl_user_in_combined_short_options(self):
        """12-10 用户裁定：-u 并在其他短选项后面（curl -su / -fsSLu）同样只抹冒号后的密码，
        带引号、$USER 用户名的写法与独立的 -u 一致。"""
        cases = (
            ('curl -su user:hunter2 https://x', 'curl -su user:*** https://x'),
            ('curl -fsSLu user:hunter2 https://x', 'curl -fsSLu user:*** https://x'),
            ("curl -sSu 'user:hun ter2' https://x", "curl -sSu 'user:***' https://x"),
            ('curl -4su "$USER:hunter2" https://x', 'curl -4su "$USER:***" https://x'),
        )
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(self.assert_scrub(text, absent=('hunter2', 'ter2')), want)
        # 反例：短选项里没有 u、没有冒号、双横线长选项、词中间的 -su 都不动；bash -eu 后面
        # ${CLAUDE_CONFIG_DIR:-…} 的路径与 bash -u 一样必须原样留下
        for plain in ('curl -sS user:hunter2', 'curl -su user https://x', 'tool --menu a:b',
                      'foo-su user:hunter2',
                      'bash -eu "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"'):
            with self.subTest(plain=plain):
                self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_cookie_header(self):
        """12-10 用户裁定：Cookie 请求头的值整段抹掉（多值 a=1; b=2 一起），引号与后面的命令保留。"""
        cases = (
            ('Cookie: session=abc123', 'Cookie: ***'),
            ("curl -H 'Cookie: a=v1x; b=v2y' https://x/p", "curl -H 'Cookie: ***' https://x/p"),
            ('curl -H "COOKIE:sid=s3cr3t" https://x/p', 'curl -H "COOKIE:***" https://x/p'),
            ('cookie: sid=s3cr3t; bash /wrong/statusline-command.sh',
             'cookie: ***; bash /wrong/statusline-command.sh'),
            ('Set-Cookie: sid=abc123; Path=/; HttpOnly', 'Set-Cookie: ***; HttpOnly'),
            ('Cookie: opaque123 next', 'Cookie: *** next'),
            ('Cookie: a=v1x ;b=v2y x', 'Cookie: *** x'),
        )
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    self.assert_scrub(text, absent=('abc123', 'v1x', 'v2y', 's3cr3t', 'opaque123')), want)
        # 反例：不是请求头（后面没有冒号）的 cookie 字样不动
        plain = 'curl --cookie-jar /tmp/jar.txt cookie-file.txt Cookies: none; eat a cookie now'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_append_assignment(self):
        """12-10 用户裁定：KEY+=值 与 KEY=值 同样抹；整名 PWD / OLDPWD 的 += 仍是路径。"""
        self.assert_scrub(
            'API_KEY+=abc123 export DB_PASSWORD+=pw456; GITHUB_PAT+=pat789 AUTH+=au000',
            present=('API_KEY+=***', 'DB_PASSWORD+=***', 'GITHUB_PAT+=***', 'AUTH+=***'),
            absent=('abc123', 'pw456', 'pat789', 'au000'))
        # 反例：名字不在名单里的 += 不动
        plain = 'COUNT+=1 PATH+=:/keep/bin PWD+=/sub OLDPWD+=/x COMPAT+=keep'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_single_dash_flags(self):
        """12-10 用户裁定：单横线的 Go 风格参数 -token / -password / -secret / -key（含 -api-key
        这类以 - / _ 接关键词的复合名）后面空格分隔的值要抹；openssl -key <路径> 的路径也被抹
        是已接受的代价。"""
        self.assertEqual(
            self.assert_scrub('tool -token abc123 -password hunter2 -secret s3cr3t -key k3yv run',
                              absent=('abc123', 'hunter2', 's3cr3t', 'k3yv')),
            'tool -token *** -password *** -secret *** -key *** run')
        self.assertEqual(
            self.assert_scrub('tool -api-key ak111 -auth_token at222 -TOKEN "a b" next\n-key k333 x',
                              absent=('ak111', 'at222', 'a b', 'k333')),
            'tool -api-key *** -auth_token *** -TOKEN *** next\n-key *** x')
        self.assertEqual(self.assert_scrub('openssl rsa -key /etc/ssl/server.pem -out x',
                                           absent=('server.pem',)),
                         'openssl rsa -key *** -out x')
        self.assertEqual(self.assert_scrub('OPTS="-token abc123 -x" y', absent=('abc123',)),
                         'OPTS="-token *** -x" y')
        # 反例：词中间的 -key / -token（不是参数）、只是以关键词开头的参数名、后面没有值
        plain = 'ssh-key path my-token abc -keyboard us -tokenizer x -keys list -k v -monkey 1 -token'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_json_array_values(self):
        """12-10 用户裁定：名单内的键跟数组值时整个数组抹成 [***]（元素个数不限，字符串里可以
        有 ]，没闭合就抹到末尾），数组后面的结构保留。"""
        cases = (
            ('{"api_key":["abc123"]}', '{"api_key":[***]}'),
            ('{"tokens": ["t1x", "t2y"], "path": "/keep/me"}', '{"tokens": [***], "path": "/keep/me"}'),
            ("{'api_key': ['abc123']}", "{'api_key': [***]}"),
            ('{"secret":[12345678, "ab]cd"],"n":1}', '{"secret":[***],"n":1}'),
            ('echo "{\\"api_key\\": [\\"abc123\\"]}" rest', 'echo "{\\"api_key\\": [***]}" rest'),
            ('{"api_key":["abc123', '{"api_key":[***]'),
        )
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    self.assert_scrub(text, absent=('abc123', 't1x', 't2y', '12345678', 'cd"')), want)
        # 反例：键名不在名单里的数组不动
        plain = '{"paths":["/keep/me"],"args":["--x","y"]}'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_yaml_array_values(self):
        """12-11 用户裁定：YAML / 配置写法（键不带引号）的值是数组时同样整个抹成 [***]——此前只抹到
        开头的 [，api_key: ["v"] 被抹成 api_key: ***"v"]，口令留在屏幕上。"""
        cases = (
            ('api_key: ["abc123"]', 'api_key: [***]'),
            ("tokens:  ['t1x', 't2y'] # 注释", "tokens:  [***] # 注释"),
            ('db_password: [abc123, "x]y"]', 'db_password: [***]'),
            ('secret: ["abc123', 'secret: [***]'),
        )
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(self.assert_scrub(text, absent=('abc123', 't1x', 't2y', 'y"')), want)
        # 反例：键名不在名单里的数组不动；裸值写法维持原规则
        for plain in ('paths: ["/keep/me"]', 'args: [--x, y]'):
            self.assertEqual(self.assert_scrub(plain), plain)
        self.assertEqual(self.assert_scrub('api_key: abc123'), 'api_key: ***')

    def test_scrub_empty_assignment_keeps_the_next_word(self):
        """12-10 用户裁定：等号后面紧跟空白时值为空，后面的词是命令不是口令（此前
        ANTHROPIC_API_KEY= bash x 被抹成 ANTHROPIC_API_KEY=*** x）；制表符与空格一样是分隔符。
        代价是 key= 值（等号前没有空格、后面有）的口令会漏，已接受。"""
        for plain in ('ANTHROPIC_API_KEY= bash x', 'TOKEN=\tbash x', 'GITHUB_PAT= gh x',
                      'DB_PASSWORD=  ', 'API_KEY=\nbash x'):
            with self.subTest(plain=plain):
                self.assertEqual(self.assert_scrub(plain), plain)
        self.assertEqual(self.assert_scrub('A_KEY=v1x\tbash x', absent=('v1x',)), 'A_KEY=***\tbash x')
        self.assertEqual(self.assert_scrub('--token v1x\tbash x', absent=('v1x',)),
                         '--token ***\tbash x')
        # 两边都有空格、两边都没有、只有前面有：仍然抹
        self.assertEqual(
            self.assert_scrub('key = v1x K_KEY=v2y privatekey =v3z GH_PAT = v4w AUTH=v5u pwd\t=\tv6t',
                              absent=('v1x', 'v2y', 'v3z', 'v4w', 'v5u', 'v6t')),
            'key =*** K_KEY=*** privatekey =*** GH_PAT =*** AUTH=*** pwd\t=***')

    def test_scrub_every_github_prefix(self):
        """gho_ / ghu_ / ghs_ / ghr_ 与 ghp_ 一样抹（此前只有 ghp_ 有用例，名单收窄成 gh[p] 测不出来）。"""
        tail = 'abcdefghijklmnop1234'
        for p in 'opusr':
            with self.subTest(prefix=p):
                self.assertEqual(self.assert_scrub(f'x gh{p}_{tail} y', absent=(tail,)), f'x gh{p}_*** y')
        # 反例：名单外的前缀、太短的不动
        plain = f'ghx_{tail} gho_short'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_scrub_yaml_value_keeps_digest_and_negotiate_scheme(self):
        """键值写法里 Digest / Negotiate 与 Basic / Bearer 一样只是 scheme：保留它、抹后面的凭据
        （不认的话 scheme 被当成值抹掉，真正的凭据原样留下）。"""
        for scheme, cred in (('Digest', 'dGVzdDEyMw'), ('NEGOTIATE', 'YIIabc123'), ('negotiate', 'YIIabc123')):
            with self.subTest(scheme=scheme):
                self.assertEqual(self.assert_scrub(f'auth_header: {scheme} {cred}', absent=(cred,)),
                                 f'auth_header: {scheme} ***')
        self.assertEqual(self.assert_scrub('Authorization: Digest dGVzdDEyMw', absent=('dGVzdDEyMw',)),
                         'Authorization: Digest ***')

    def test_scrub_authorization_scheme_with_digits_or_hyphens(self):
        """方案名带数字、连字符或下划线时分不清它是方案还是令牌：从它起到引号 / 分号 / 行尾整段抹掉。
        AWS4 的 SignedHeaders 列表里的分号不算结束，否则 Signature 漏出来。"""
        for text, want, secrets in (
                ('curl -H "Authorization: Api-Key SEKRIT99" https://x',
                 'curl -H "Authorization: ***" https://x', ('SEKRIT99',)),
                ("curl -H 'Authorization: AWS4-HMAC-SHA256 Credential=AKID/20130524/us-east-1/s3/aws4_request, "
                 "SignedHeaders=host;range;x-amz-date, Signature=fe5f80f7' url",
                 "curl -H 'Authorization: ***' url", ('AKID', 'fe5f80f7', 'SignedHeaders')),
                ('authorization:\tApiKey2 "SEKRIT99"; bash /x', 'authorization:\t***; bash /x', ('SEKRIT99',)),
                ('Authorization: token-v2 SEKRIT99 tail77; bash /x', 'Authorization: ***; bash /x',
                 ('SEKRIT99', 'tail77')),
                ('Authorization: Api_Key SEKRIT99', 'Authorization: ***', ('SEKRIT99',)),
                ('Authorization: Api-Key SEKRIT99\nbash /x', 'Authorization: ***\nbash /x', ('SEKRIT99',))):
            with self.subTest(text=text):
                self.assertEqual(self.assert_scrub(text, absent=secrets), want)

    def test_scrub_url_fragment_parameters(self):
        """# 后面的参数（OAuth 回调把令牌放在 fragment 里）与 ? / & 后面的一样只抹值。"""
        self.assertEqual(
            self.assert_scrub('https://x/cb#code=abc123&state=xyz789 next', absent=('abc123', 'xyz789')),
            'https://x/cb#code=***&state=*** next')
        # 反例：# 后面不是「名字=值」的不动
        plain = 'https://x/page#section-2 # comment'
        self.assertEqual(self.assert_scrub(plain), plain)

    def test_no_network(self):
        self.sb.install()
        marker = os.path.join(self.sb.d, 'curl-was-called')
        # 用重定向记下调用：临时 PATH 里没有 touch
        b = self.sb.minimal_path(extra={'curl': f'#!/bin/sh\n: > "{marker}"\nexit 7\n'})
        self.sb.run(env={'PATH': b})
        self.assertFalse(os.path.exists(marker), 'doctor 默认不得发起任何网络请求')
        # 状态页开着、缓存已过期：这时也只读缓存
        self.stale_status_cache()
        r = self.sb.run(env={'PATH': b})
        self.assertIn('status_page = on', self.sb.detail(r, '环境/curl'), '前提：状态页开着')
        self.assertIn('缓存/状态页', self.sb.checks(r))
        self.assertFalse(os.path.exists(marker), 'status_page = on 时 doctor 也不得联网')

    # ── 8. 契约：常量与判据不得与渲染脚本漂移 ───────────────────────────
    def _points_to_verdict(self, cmd):
        """写 settings → 跑 doctor 与 install --check，断言两者一致，返回 doctor 结论。"""
        self.sb.write_settings({'statusLine': {'type': 'command', 'command': cmd}})
        d = self.sb.run()
        chk = subprocess.run([BASE_BASH, INSTALL, '--check'], capture_output=True,
                             text=True, env=self.sb.env, timeout=60)
        got = self.sb.status(d, '安装/statusLine')
        self.assertEqual(chk.returncode == 0, got == 'PASS',
                         f'写法 {cmd!r}：install --check rc={chk.returncode}，doctor={got}\n{chk.stdout}')
        return got

    def test_bak_only_reference_is_not_a_hit(self):
        """`.bak` 指向的是另一个文件；作为脚本参数不影响真调用。复合命令无法确认执行关系。"""
        self.sb.install(subagent=False, settings=False)   # 只装主脚本：--check 就不会因面板键未配而红
        d = self.sb.dest
        for cmd, want in ((f'bash {d}/statusline-command.sh.bak', 'FAIL'),
                          (f'bash {d}/statusline-command.sh.bak && bash /elsewhere/statusline-command.sh', 'FAIL'),
                          (f'cp {d}/statusline-command.sh {d}/statusline-command.sh.bak; '
                           f'bash {d}/statusline-command.sh', 'FAIL'),
                          (f'bash {d}/statusline-command.sh {d}/statusline-command.sh.bak', 'PASS')):
            self.assertEqual(self._points_to_verdict(cmd), want, cmd)

    def test_config_dir_forms_count_as_pointing(self):
        """运行时展开到已安装目录的几种写法都算指向（默认值只认默认目录）。
        双引号里的 ~ 不展开（bash 3.2 / 5 实测都是 No such file），默认值写成 ~ 的不算。"""
        self.sb.install(subagent=False, settings=False)
        home = self.sb.env['HOME']
        forms = ['bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"',
                 'bash "${CLAUDE_CONFIG_DIR}/statusline-command.sh"',
                 'bash "${CLAUDE_CONFIG_DIR:-' + home + '/.claude}/statusline-command.sh"']
        # 一种走 doctor 与 install --check 全程；其余直接调两者共用的 points_to，省掉 6 个子进程
        self.assertEqual(self._points_to_verdict(forms[0]), 'PASS', forms[0])
        r = subprocess.run([BASE_BASH, '-c', '. "$1"; shift; d=$1; shift; for c; do '
                            'points_to "$c" statusline-command.sh "$d" || echo "$?: $c"; done',
                            '_', os.path.join(REPO, 'tools', 'lib', 'points_to.sh'), self.sb.dest, *forms[1:]],
                           capture_output=True, text=True, env=dict(self.sb.env, CLAUDE_CONFIG_DIR=self.sb.dest), timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        # 反例：默认值写成 ~ 时 bash 不会展开，命令跑的是字面的 "~/.claude/…"（不存在）
        self.assertEqual(self._points_to_verdict(
            'bash "${CLAUDE_CONFIG_DIR:-~/.claude}/statusline-command.sh"'), 'FAIL')

    def test_panel_fail_codes_match_doctor(self):
        """面板写出的原因码与 doctor 解码的集合必须相等（也等于测试用的文案表）。"""
        with open(os.path.join(SRC, 'subagent-statusline.sh'), encoding='utf-8') as f:
            written = set(re.findall(r'\bmark_fail ([a-z]+)\b', f.read()))
        with open(os.path.join(DOCTOR_LIB, 'cache.sh'), encoding='utf-8') as f:
            decoded = set(re.findall(r'^\s+([a-z]+)\)\s+why=', f.read(), re.M))
        self.assertEqual(written, decoded)
        self.assertEqual(written, set(PANEL_FAIL_TEXT))

    def test_theme_cache_key_matches_renderer(self):
        """让真实渲染脚本写一次色板缓存，doctor 必须找到同一个文件名（不是测试自己编的名字）。"""
        self.sb.install()
        os.makedirs(self.sb.cache, exist_ok=True)
        os.chmod(self.sb.cache, 0o700)
        # 沙箱里跑 --refresh 也不能联网：关掉状态页拉取
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('status_page = off\n')
        subprocess.run([BASE_BASH, os.path.join(SRC, 'statusline-command.sh'), '--refresh',
                        self.sb.d, '-', 'doctor', 'sub'],
                       env=dict(self.sb.env, CLAUDE_SL_TMP=self.sb.cache, TERM_PROGRAM='wezterm'),
                       capture_output=True, timeout=60)
        self.assertIn('claude-sl-theme-term-wezterm.cache', os.listdir(self.sb.cache))
        r = self.sb.run(env={'TERM_PROGRAM': 'wezterm'})
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'PASS')

    def test_no_bare_var_before_multibyte(self):
        """`$var` 紧跟多字节字符时，bash 会把首字节吞进变量名（渲染脚本约束 6 同一条坑）。
        在 zh_CN.UTF-8 + bash 3.2 上会直接 unbound variable，所以一律写 ${var}。
        install.sh 同样会被 macOS 自带的 3.2 直接运行（它负责报「需要 bash ≥ 4.2」）。"""
        bad = []
        # tools/lib 由 doctor 与安装器 source，同样会跑在 3.2 上
        for p in doctor_sources() + [INSTALL] + sorted(glob.glob(os.path.join(REPO, 'tools', 'lib', '*.sh'))):
            with open(p, encoding='utf-8') as f:
                lines = f.read().splitlines()
            bad += [f'{os.path.basename(p)}:{i}: {l.strip()}' for i, l in enumerate(lines, 1)
                    if not l.lstrip().startswith('#')
                    and re.search(r'\$[A-Za-z_0-9][A-Za-z0-9_]*[^\x00-\x7f]', l)]
        self.assertEqual(bad, [], '这些行要改成 ${var} 写法')

    def test_no_empty_printf_v(self):
        """bash 4.2 的 `printf -v var ''` 不清空变量（5.x 才赋值空串）；必须给 '%s' 格式。

        实测 4.2.0：`v=-; printf -v v ''` 之后 v 仍是 `-`，占位符不会被清掉，状态栏
        会多出「5h -%」「out -」「hit -%」。"""
        bad = []
        for base in (SRC, REPO, os.path.join(REPO, 'tools'), os.path.join(REPO, 'tools', 'doctor'),
                     os.path.join(REPO, 'tools', 'lib')):
            for p in sorted(glob.glob(os.path.join(base, '*.sh'))):
                with open(p, encoding='utf-8') as f:
                    lines = f.read().splitlines()
                bad += [f'{os.path.basename(p)}:{i}: {l.strip()}' for i, l in enumerate(lines, 1)
                        if not l.lstrip().startswith('#')
                        and re.search(r"printf -v \S+ (''|\"\")(\s|;|$)", l)]
        self.assertEqual(bad, [], "printf -v 的格式不能是空串（bash 4.2 不赋值）")

    def test_runs_under_system_bash(self):
        """macOS 自带 /bin/bash 是 3.2，症状最重的环境里诊断必须还能跑。"""
        sysbash = '/bin/bash'
        if not os.path.exists(sysbash):
            need_system_bash(self, '没有 /bin/bash')
        v = subprocess.run([sysbash, '-c', 'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"'],
                           capture_output=True, text=True, timeout=60).stdout.strip()
        if not v.startswith('3.'):
            need_system_bash(self, f'/bin/bash 是 {v}，不是 3.2')
        sb = DoctorSandbox()
        self.addCleanup(sb.close)
        r = subprocess.run([sysbash, DOCTOR], capture_output=True, text=True, env=sb.env, timeout=60)
        self.assertNotIn('unbound variable', r.stderr)
        self.assertIn('汇总', r.stdout)

    def test_missing_module_exits_1(self):
        """模块缺失不是参数错误：exit 1，并说明缺哪个文件。"""
        tmp = tempfile.mkdtemp(prefix='ccpills-doctor-')
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copy(DOCTOR, os.path.join(tmp, 'doctor.sh'))
        r = subprocess.run([BASE_BASH, os.path.join(tmp, 'doctor.sh')],
                           capture_output=True, text=True, env=self.sb.env, timeout=30)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn('缺少诊断模块', r.stderr)

    def test_points_to_agrees_with_install_check(self):
        """doctor 与 install.sh --check 共用 tools/lib/points_to.sh，对同一组命令写法必须给出同一结论。"""
        self.sb.install(subagent=False, settings=False)
        dest = self.sb.dest
        home = self.sb.env['HOME']
        forms = [
            f'bash {dest}/statusline-command.sh',
            'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"',
            'bash "$HOME/.claude/statusline-command.sh"',
            'bash "~/.claude/statusline-command.sh"',
            # 带引号的变量 / 路径段后接路径，在 shell 里完全正常，不能判成「路径不明」
            f'bash "$HOME"/.claude/statusline-command.sh',
            f'bash "${{HOME}}"/.claude/statusline-command.sh',
            'bash "$CLAUDE_CONFIG_DIR"/statusline-command.sh',
            'bash "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/statusline-command.sh',
            f'bash "{dest}"/statusline-command.sh',
            f'bash "{home}"/.claude/statusline-command.sh',
            'bash "${CLAUDE_CONFIG_DIR:-${HOME}/.claude}/statusline-command.sh"',
            f'bash {dest}//statusline-command.sh',
            f'bash {dest}/./statusline-command.sh',
            f'bash {dest}//./statusline-command.sh',
            # 归一化不能放宽到别的文件 / 别的目录
            f'bash "{dest}/x-statusline-command.sh"',
            f'bash "{dest}/sub"/statusline-command.sh',
            'bash /elsewhere/statusline-command.sh',
            'statusline-command.sh',
            f'bash {dest}/statusline-command.sh.bak',
            # 含 .bak 的复合命令无法确认执行关系，两个入口都应返回非零
            f'cp {dest}/statusline-command.sh {dest}/statusline-command.sh.bak; '
            f'bash {dest}/statusline-command.sh',
            '',
        ]
        for cmd in forms:
            self._points_to_verdict(cmd)

    def test_invalid_step_is_flagged(self):
        """渲染器会静默忽略写错的 step；配置检查必须指出来（合法项名从渲染脚本的 ITEM_IDS 取）。"""
        self.sb.install()
        conf = os.path.join(self.sb.cfg, 'claude-statusline.conf')
        with open(conf, 'w') as f:
            f.write('step = drop cot\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/配置文件'), 'WARN')
        self.assertIn('cot', self.sb.detail(r, '安装/配置文件'))
        with open(conf, 'w') as f:
            f.write('step = drop api\nstep = shrink model\n')
        self.assertEqual(self.sb.status(self.sb.run(), '安装/配置文件'), 'PASS')

    def test_legacy_step_name_rate_is_not_flagged(self):
        """费用胶囊的项名从 rate 改成 turn（12-16）：用户配置里已有的 step = drop rate 仍然有效，
        配置检查不能把它报成非法项名。"""
        self.sb.install()
        conf = os.path.join(self.sb.cfg, 'claude-statusline.conf')
        with open(conf, 'w') as f:
            f.write('step = drop rate\nstep = drop api\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/配置文件'), 'PASS', self.sb.detail(r, '安装/配置文件'))
        with open(conf, 'w') as f:
            f.write('step = drop rates\n')
        self.assertEqual(self.sb.status(self.sb.run(), '安装/配置文件'), 'WARN')

    def test_lock_path_occupied_by_file_warns(self):
        """普通文件占住锁路径：刷新会先清掉它再抢锁、下一轮自愈，状态栏照常工作——WARN 而不是 FAIL。"""
        self.sb.healthy()
        with open(os.path.join(self.sb.cache, 'claude-sl-lock-doctor'), 'w') as f:
            f.write('x')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'WARN')
        self.assertIn('刷新会先清掉它再抢锁', self.sb.detail(r, '缓存/锁'))

    def test_lock_path_symlink_warns(self):
        """符号链接占住锁路径：同上，刷新先清掉再抢锁。"""
        self.sb.healthy()
        os.symlink('/nonexistent-lock-target',
                   os.path.join(self.sb.cache, 'claude-sl-lock-doctor'))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'WARN')
        self.assertIn('刷新会先清掉它再抢锁', self.sb.detail(r, '缓存/锁'))

    def test_nonempty_lock_dir_fails(self):
        """锁目录含 owner 之外的异常文件时，渲染侧清 owner 后 rmdir 仍删不掉：必须报 FAIL。"""
        self.sb.healthy()
        d = os.path.join(self.sb.cache, 'claude-sl-lock-doctor')
        os.makedirs(d)
        with open(os.path.join(d, 'junk'), 'w') as f:
            f.write('x')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'FAIL')
        self.assertIn('非空', self.sb.detail(r, '缓存/锁'))

    def test_lock_dir_with_only_owner_is_healthy(self):
        """1.0.9+ 刷新锁目录内写入普通文件 owner：活跃锁报「有刷新正在进行」，超龄锁报「残锁」，
        均不得误报 FAIL；但 owner 为符号链接时仍判异常 FAIL。"""
        self.sb.healthy()
        d = os.path.join(self.sb.cache, 'claude-sl-lock-live')
        os.makedirs(d)
        owner = os.path.join(d, 'owner')
        with open(owner, 'w') as f:
            f.write('12345.1\n')
        r = self.sb.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'PASS')
        self.assertIn('正在进行', self.sb.detail(r, '缓存/锁'))
        old = time.time() - LOCK_STALE - 60
        os.utime(d, (old, old))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'PASS')
        self.assertIn('残锁', self.sb.detail(r, '缓存/锁'))
        os.unlink(owner)
        os.symlink('/nonexistent', owner)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'FAIL')

    def test_lock_check_asks_the_differing_copy_for_its_version(self):
        """git pull 之后、重装之前，已安装副本与仓库不同，不运行它，判据取自仓库；锁却是那份副本写的，里面有 owner
        正不正常要看它自己的版本号。此前一律报 FAIL，还建议删掉正在用的锁（12-29）。"""
        self.sb.healthy()
        d = os.path.join(self.sb.cache, 'claude-sl-lock-live')
        os.makedirs(d)
        with open(os.path.join(d, 'owner'), 'w') as f:
            f.write('12345.1\n')
        for version, want in (('VERSION=1.0.9', 'PASS'), ('VERSION=1.0.8', 'FAIL'), ('', 'FAIL')):
            with self.subTest(version=version):
                self.sb.set_installed(lambda src: re.sub(r'(?m)^(VERSION=\S+)?(?=\s+# 发布版本)', version, src, count=1))
                r = self.sb.run()
                self.assertIn('已安装副本有差异', r.stdout.splitlines()[0])
                self.assertEqual(self.sb.status(r, '缓存/锁'), want, self.sb.detail(r, '缓存/锁'))
                self.assertEqual(r.stderr, '')

    def test_lock_owner_symlink_to_regular_file_fails(self):
        """owner 是指向普通文件的符号链接同样不是合法锁：渲染侧回收时不跟随、也删不干净；
        只看 -f（会跟随链接）会误报 PASS。"""
        self.sb.healthy()
        d = os.path.join(self.sb.cache, 'claude-sl-lock-live')
        os.makedirs(d)
        real = os.path.join(self.sb.d, 'owner-real')
        with open(real, 'w') as f:
            f.write('12345.1\n')
        os.symlink(real, os.path.join(d, 'owner'))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'FAIL', r.stdout)
        self.assertIn('非空', self.sb.detail(r, '缓存/锁'))

    def test_future_timestamps_match_renderer_staleness(self):
        """时钟回拨产生的未来时间戳：渲染侧 not_future 按 0（陈旧）处理并隐藏读数与服务状态，
        doctor 也必须报 WARN，不能报 PASS 或打印负秒数。"""
        env = self.sb.healthy()
        self.sb.enable_status_page()
        future = int(time.time()) + 3600
        with open(os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache.ts'), 'w') as f:
            f.write(f'{future}\n')
        stf = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(stf, 'w') as f:
            f.write(f'{future}\tminor\n')
        os.chmod(stf, 0o600)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN', r.stdout)
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN', r.stdout)
        self.assertIn('未来', self.sb.detail(r, '缓存/状态页'))
        self.assertNotIn('-', self.sb.detail(r, '缓存/状态页'))

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_unreadable_caches_report_cleanly_without_stderr(self):
        """不可读的色板 / token / 状态页缓存不泄漏 stderr 报错，且报可读 WARN。"""
        self.sb.healthy()
        self.sb.enable_status_page()
        tc = os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache')
        tok = os.path.join(self.sb.cache, 'claude-sl-tok-doctor.cache')
        stf = os.path.join(self.sb.cache, 'claude-sl-status.cache')
        with open(stf, 'w') as f:
            f.write(f'{int(time.time())}\tminor\n')
        for p in (tc, tok, stf):
            os.chmod(p, 0)
            self.addCleanup(os.chmod, p, 0o600)
        r = self.sb.run()
        self.assertEqual(r.stderr, '', f'不可读缓存泄漏了 stderr：{r.stderr!r}')
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN')
        self.assertIn('不可读', self.sb.detail(r, '缓存/色板'))
        self.assertEqual(self.sb.status(r, '缓存/token'), 'WARN')
        self.assertEqual(self.sb.status(r, '缓存/状态页'), 'WARN')

    def test_symlink_cache_root_does_not_leak_backoff_or_git(self):
        """缓存根是符号链接时，绝不跟随读取其中的 .fail 退避或 git 缓存。"""
        self.sb.install()
        target = os.path.join(self.sb.d, 'target')
        os.makedirs(target)
        with open(os.path.join(target, 'claude-sl-theme-term-other.cache.fail'), 'w') as f:
            f.write(f'{int(time.time())}\n')
        with open(os.path.join(target, 'claude-sl-git-x.cache'), 'w') as f:
            f.write('-\t-\t-\t1\n')
        os.symlink(target, self.sb.cache)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/根'), 'FAIL')
        self.assertNotIn('缓存/退避', self.sb.checks(r))
        self.assertIn('缓存 0 个', self.sb.detail(r, '缓存/git'))

    def test_scrub_handles_uppercase_headers_quoted_bearer_and_url_slashes(self):
        """全大写 header/scheme、引号内含空格的 Bearer、密码带 / 或 @ 的 URL 均须彻底脱敏。"""
        self.sb.install()
        self.sb.write_settings({'statusLine': {
            'type': 'command',
            'command': 'X-API-KEY: UPKEY111; API-KEY: UPKEY222; X-AUTH-TOKEN: UPTOK333; '
                       'AUTHORIZATION: BASIC UPBASIC444; BEARER "tok with space 555"; '
                       'https://usr:pa/ss@relay.example/v1 https://usr:p@ss@relay.example/v2 '
                       'bash /wrong/statusline-command.sh'}})
        r = self.sb.run('--verbose')
        self.assertIn('/wrong/statusline-command.sh', r.stdout, '前提：命令显示出来了')
        for sec in ('UPKEY111', 'UPKEY222', 'UPTOK333', 'UPBASIC444', 'tok with space 555',
                    'with space', 'pa/ss', 'p@ss'):
            self.assertNotIn(sec, r.stdout, f'{sec!r} 泄露到了诊断输出')

    def test_low_python_skips_ccswitch_db_check(self):
        """python3 < PY_MIN 时中转站 DB 检查直接 SKIP，不误报数据库损坏/独占。"""
        env = self.sb.healthy(relay=True)
        self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')])
        b = self.sb.minimal_path()
        self.sb.fake(b, 'python3', '#!/bin/sh\necho "Python 3.7.9"\n')
        r = self.sb.run(env=dict(env, PATH=b))
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'SKIP')

    def test_config_with_both_unknown_and_bad_reports_both(self):
        """配置同时含未知键与非法值时两者都要报出来，不能只报前者吞掉后者。"""
        self.sb.healthy()
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('no_such_key = 1\nglyphs = fancy\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '安装/配置文件'), 'WARN')
        d = self.sb.detail(r, '安装/配置文件')
        self.assertIn('no_such_key', d)
        self.assertIn('glyphs', d)

    def test_empty_dir_arg_exits_2(self):
        self.assertEqual(self.sb.run('--dir', '').returncode, 2)

    def test_owner_lock_under_pre_109_copy_still_fails(self):
        """1.0.8 及更早副本残锁回收只用 rmdir、不清 owner：含 owner 的锁目录仍必须报 FAIL。"""
        self.sb.healthy()
        self.sb.set_installed(lambda src: re.sub(r'(?m)^VERSION=\S+', 'VERSION=1.0.8', src, count=1))
        d = os.path.join(self.sb.cache, 'claude-sl-lock-old')
        os.makedirs(d)
        with open(os.path.join(d, 'owner'), 'w') as f:
            f.write('123.1\n')
        r = self.sb.run('--runtime')
        self.assertEqual(self.sb.status(r, '缓存/锁'), 'FAIL')

    def test_scrub_pat_boundary_keeps_compat_and_strips_pat(self):
        """scrub 对 PAT= 做边界匹配：不误伤 COMPAT=1 / EXPAT=1，同时抹掉 PAT= / GITHUB_PAT=。"""
        self.sb.install()
        self.sb.write_settings({'statusLine': {
            'type': 'command',
            'command': 'COMPAT=keep1 EXPAT=keep2 PAT=secretpat1 GH-PAT=secretpat2 '
                       'GITHUB_PAT=secretpat3 bash /wrong/statusline-command.sh'}})
        self.assertNotIn('COMPAT=keep1', self.sb.run().stdout)
        r = self.sb.run('--verbose')
        self.assertIn('COMPAT=keep1', r.stdout)
        self.assertIn('EXPAT=keep2', r.stdout)
        for sec in ('secretpat1', 'secretpat2', 'secretpat3'):
            self.assertNotIn(sec, r.stdout)

    def test_theme_fail_with_want_column_reports_clean_age(self):
        """双列 .fail（epoch\\tTHEME_WANT）被 doctor 正常解码，年龄为整数秒。"""
        self.sb.healthy()
        with open(os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache.fail'), 'w') as f:
            f.write(f'{int(time.time()) - 42}\tTHEME=auto/12/tint/on/v{PALETTE_V}\n')
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/退避'), 'WARN')
        self.assertRegex(self.sb.detail(r, '缓存/退避'), r'（4[2-9]s 前）')

    def test_credentials_in_base_url_are_stripped(self):
        self.sb.healthy(relay=True)
        r = self.sb.run(env={'ANTHROPIC_BASE_URL': 'https://user:pass@relay.example/v1'})
        self.assertNotIn('user:pass', r.stdout)
        self.assertIn('relay.example', r.stdout)

    # ── 变异审查补的缺口（12-10）：这些分支此前没有任何断言 ─────────────
    def test_missing_curl_warns_unless_status_page_is_off(self):
        """curl 只有状态页用：没有 curl 而 status_page = on 是 WARN；配了 off 就不需要它（SKIP）；
        有 curl 是 PASS。"""
        self.sb.healthy()
        self.sb.enable_status_page()
        nocurl = self.sb.minimal_path()
        self.assertFalse(os.path.exists(os.path.join(nocurl, 'curl')), '前提：临时 bin 里没有 curl')
        r = self.sb.run(env={'PATH': nocurl})
        self.assertEqual(self.sb.status(r, '环境/curl'), 'WARN', r.stdout)
        self.assertIn('status_page = on', self.sb.detail(r, '环境/curl'))
        self.assertEqual(self.sb.status(self.sb.run(), '环境/curl'), 'PASS')
        with open(os.path.join(self.sb.cfg, 'claude-statusline.conf'), 'w') as f:
            f.write('status_page = off\n')
        for path in (nocurl, BASE_PATH):
            self.assertEqual(self.sb.status(self.sb.run(env={'PATH': path}), '环境/curl'), 'SKIP')

    def test_missing_git_warns_and_skips_git_cache(self):
        """没有 git 只是少分支 / 目录状态项：环境/git 报 WARN（不是 FAIL），缓存/git 跟着 SKIP。"""
        self.sb.healthy()
        b = self.sb.minimal_path()
        os.unlink(os.path.join(b, 'git'))
        r = self.sb.run(env={'PATH': b})
        self.assertEqual(self.sb.status(r, '环境/git'), 'WARN', r.stdout)
        self.assertEqual(self.sb.status(r, '缓存/git'), 'SKIP', r.stdout)
        self.assertIn('git 不可用', self.sb.detail(r, '缓存/git'))
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '环境/git'), 'PASS', r.stdout)

    def fake_git(self, body):
        """PATH 最前面放一个假 git（脚本体是 sh）。"""
        b = os.path.join(self.sb.d, 'fakegit')
        os.makedirs(b, exist_ok=True)
        self.sb.fake(b, 'git', '#!/bin/sh\n' + body)
        return b + os.pathsep + BASE_PATH

    def test_git_that_cannot_run_warns_with_its_error(self):
        """git 在 PATH 里却跑不起来（macOS 升级后的 xcrun 报错）或什么都不输出：不是「不是 git 仓库」。"""
        self.sb.healthy()
        for body, word in (("printf '\\033[31mxcrun: error: invalid active developer path\\nsecond line\\n' >&2; exit 1\n",
                            'xcrun: error: invalid active developer path'),
                           ('exit 0\n', '没有任何输出')):
            with self.subTest(word=word):
                r = self.sb.run(env={'PATH': self.fake_git(body)})
                self.assertEqual(self.sb.status(r, '环境/git'), 'WARN', r.stdout)
                d = self.sb.detail(r, '环境/git')
                self.assertIn('git 无法运行：', d)
                self.assertIn(word, d)
                self.assertNotIn('\x1b', r.stdout, '错误信息里的控制字符要去掉')
                self.assertNotIn('second line', r.stdout, '只取首行')
                self.assertIn('xcode-select --install', r.stdout)
                self.assertEqual(self.sb.status(r, '缓存/git'), 'SKIP', r.stdout)
                self.assertNotIn('不是 git 仓库', r.stdout)

    def test_only_not_a_git_repository_is_called_that(self):
        """git 读不了仓库（dubious ownership）要照实报；只有它说 not a git repository 才说不是仓库，
        按 LC_ALL=C 问，翻译过的错误信息认不出。"""
        self.sb.healthy()
        version = 'case "$*" in --version) echo "git version 9.9.9"; exit 0 ;; esac\n'
        dubious = version + ('echo "fatal: detected dubious ownership in repository at \'/srv/x\'" >&2\n'
                             'echo "To add an exception for this directory, call:" >&2; exit 128\n')
        r = self.sb.run(env={'PATH': self.fake_git(dubious)})
        self.assertEqual(self.sb.status(r, '缓存/git'), 'WARN', r.stdout)
        d = self.sb.detail(r, '缓存/git')
        self.assertIn('git 读不了 ', d)
        self.assertIn("fatal: detected dubious ownership in repository at '/srv/x'", d)
        self.assertNotIn('To add an exception', r.stdout)
        self.assertIn('safe.directory', r.stdout)
        self.assertIn('分支', r.stdout)
        translated = version + ('if [ "${LC_ALL:-}" = C ]; then echo "fatal: not a git repository" >&2\n'
                                'else echo "致命错误：不是 git 仓库" >&2; fi; exit 128\n')
        r = self.sb.run(env={'PATH': self.fake_git(translated), 'LC_ALL': LOCALE})
        self.assertEqual(self.sb.status(r, '缓存/git'), 'SKIP', r.stdout)
        self.assertIn('不是 git 仓库', self.sb.detail(r, '缓存/git'))
        bare = os.path.join(self.sb.d, 'bare.git')
        subprocess.run(['git', 'init', '-q', '--bare', bare], check=True, env=self.sb.env, timeout=30)
        for where in (self.sb.home, bare):              # 真 git：不是仓库 / 裸仓库没有工作区
            r = self.sb.run('--dir', where)
            self.assertEqual(self.sb.status(r, '缓存/git'), 'SKIP', r.stdout)
            self.assertIn('不是 git 仓库', self.sb.detail(r, '缓存/git'))

    def test_runs_in_non_utf8_multibyte_locales(self):
        """GB2312、eucJP 下诊断脚本自己语法错误，GBK、Big5、SJIS 下中途因「未绑定变量」退出。结论应与 C locale 相同。"""
        locales = multibyte_locales()
        if not locales:
            self.skipTest('这台机器没有非 UTF-8 的多字节 locale')
        self.sb.healthy()

        def verdicts(shell, loc):
            r = subprocess.run([shell, DOCTOR], capture_output=True, text=True, timeout=120,
                               env=dict(self.sb.env, LC_ALL=loc, LANG=loc))
            return r.returncode, r.stderr, {k: v[0] for k, v in self.sb.checks(r).items()}

        for shell in [BASE_BASH] + ['/bin/bash'] * os.path.exists('/bin/bash'):
            want = verdicts(shell, 'C')
            self.assertGreater(len(want[2]), 20, want)
            for loc in locales:
                with self.subTest(shell=shell, locale=loc):
                    self.assertEqual(verdicts(shell, loc), want)

    def test_terminal_colour_depth_is_reported(self):
        """色深由渲染脚本按 COLORTERM / TERM 判：真彩与 256 色是 PASS，判成无色（状态栏退化成
        纯文本）是 WARN。"""
        self.sb.healthy()
        for env, status, word in (({'COLORTERM': 'truecolor', 'TERM': 'xterm'}, 'PASS', '真彩'),
                                  ({'COLORTERM': '', 'TERM': 'xterm-256color'}, 'PASS', '256 色'),
                                  ({'COLORTERM': '', 'TERM': 'dumb'}, 'WARN', '无色')):
            with self.subTest(env=env):
                r = self.sb.run(env=env)
                self.assertEqual(self.sb.status(r, '环境/终端'), status, r.stdout)
                self.assertIn(word, self.sb.detail(r, '环境/终端'))

    def test_transcript_that_is_not_a_readable_file_fails(self):
        """--transcript 指到目录（或读不了的文件）时存在性检查会通过，仍要报 FAIL。"""
        self.sb.install()
        r = self.sb.run('--transcript', self.sb.d)
        self.assertEqual(self.sb.status(r, '数据/transcript'), 'FAIL', r.stdout)
        self.assertIn('不是可读的普通文件', self.sb.detail(r, '数据/transcript'))
        if os.geteuid() != 0:                       # root 不受文件权限限制
            p = os.path.join(self.sb.d, 's.jsonl')
            with open(p, 'w') as f:
                f.write('{"x":1}\n')
            os.chmod(p, 0)
            self.addCleanup(os.chmod, p, 0o600)
            r = self.sb.run('--transcript', p)
            self.assertEqual(self.sb.status(r, '数据/transcript'), 'FAIL', r.stdout)
            self.assertEqual(r.stderr, '')

    def test_password_with_at_sign_is_not_shown_as_host(self):
        """密码里有未编码的 @：要去掉最后一个 @ 之前的全部，只去到第一个 @ 会把密码后半截当 host。"""
        self.sb.healthy()
        r = self.sb.run(env={'ANTHROPIC_BASE_URL': 'https://usr:p@ss@relay.example/v1'})
        self.assertIn('ANTHROPIC_BASE_URL=relay.example（', self.sb.detail(r, '数据/CCSwitch库'))
        self.assertNotIn('ss@', r.stdout)

    @unittest.skipIf(os.geteuid() == 0, 'root 不受文件权限限制')
    def test_ledger_without_read_permission_says_so(self):
        """账本是好的、只是没有读权限：要说「不可读」并给 chmod，不能笼统说「无法只读打开、确认
        是不是 SQLite 库」。"""
        env = self.sb.healthy(relay=True)
        db = self.sb.make_ccswitch([('p1', 'claude', 1, 50, '{"limitDailyUsd": 50}')])
        os.chmod(db, 0)
        self.addCleanup(os.chmod, db, 0o600)
        r = self.sb.run(env=env)
        self.assertEqual(self.sb.status(r, '数据/CCSwitch库'), 'WARN', r.stdout)
        self.assertIn('不可读', self.sb.detail(r, '数据/CCSwitch库'))
        self.assertIn(f'修：chmod u+r "{db}"', r.stdout)
        self.assertEqual(r.stderr, '')

    def test_symlinked_or_directory_colour_cache_warns(self):
        """色板缓存是符号链接 / 目录时渲染拒绝读取（整行无色），要报出来并给删除命令。"""
        self.sb.healthy()
        tc = os.path.join(self.sb.cache, 'claude-sl-theme-term-other.cache')
        real = os.path.join(self.sb.d, 'real-theme')
        shutil.move(tc, real)
        os.symlink(real, tc)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN', r.stdout)
        self.assertIn('不是属于本人的普通文件', self.sb.detail(r, '缓存/色板'))
        self.assertIn(f'修：删掉它：rm -f "{tc}"', r.stdout)
        os.unlink(tc)
        os.makedirs(tc)
        r = self.sb.run()
        self.assertEqual(self.sb.status(r, '缓存/色板'), 'WARN', r.stdout)
        self.assertIn('不是属于本人的普通文件', self.sb.detail(r, '缓存/色板'))

    def test_flags_have_behaviour(self):
        """--transcript / --dir 不能只出现在 help 里。"""
        self.sb.install()
        r = self.sb.run('--transcript', os.path.join(self.sb.d, 'nope.jsonl'))
        self.assertEqual(self.sb.status(r, '数据/transcript'), 'FAIL')
        p = os.path.join(self.sb.d, 's.jsonl')
        with open(p, 'w') as f:
            f.write('{"x":1}\n')
        self.assertEqual(self.sb.status(self.sb.run('--transcript', p), '数据/transcript'), 'PASS')
        r = self.sb.run('--dir', os.path.join(self.sb.d, 'missing'))
        self.assertEqual(self.sb.status(r, '缓存/git'), 'WARN')
        repo = os.path.join(self.sb.d, 'gitrepo')         # 自建仓库：源码树本身不一定是 git 检出（zip / tarball）
        os.makedirs(repo)
        # 不读用户的全局 / 系统 git 配置（与 _util.Sandbox 同一隔离口径）
        subprocess.run(['git', 'init', '-q', '.'], cwd=repo, check=True, timeout=60,
                       env=self.sb.env)
        self.assertEqual(self.sb.status(self.sb.run('--dir', repo), '缓存/git'), 'PASS')

    def test_render_path_never_calls_doctor(self):
        for name in ('statusline-command.sh', 'subagent-statusline.sh'):
            with open(os.path.join(SRC, name)) as f:
                self.assertNotIn('doctor', f.read(), f'{name} 不得引用 doctor')

    def test_help(self):
        r = self.sb.run('--help')
        self.assertEqual(r.returncode, 0)
        for s in ('--dir', '--transcript', '--doctor'):
            self.assertIn(s, r.stdout)

    def test_unknown_arg_exits_2(self):
        self.assertEqual(self.sb.run('--nope').returncode, 2)


class InstallAlias(unittest.TestCase):
    """install.sh --doctor 是别名：同一实现，不重复逻辑。"""

    def test_install_doctor_delegates(self):
        sb = DoctorSandbox()
        self.addCleanup(sb.close)
        r = subprocess.run([BASE_BASH, INSTALL, '--doctor', '--help'], capture_output=True,
                           text=True, env=sb.env, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn('--transcript', r.stdout)


if __name__ == '__main__':
    unittest.main()
