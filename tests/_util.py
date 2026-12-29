"""测试公共工具：在隔离目录里渲染真实脚本，结果确定、不碰本机任何线上缓存。

隔离与确定性（每个渲染一个独立沙箱）：
  - CLAUDE_SL_TMP → 沙箱目录：色板 / git / token / 状态 / 锁全部写在里面
  - CLAUDE_SL_NO_REFRESH=1：不派生后台刷新进程；色板与 git 缓存由一次同步 --refresh 预先生成
  - XDG_CONFIG_HOME → 沙箱配置：示例配置 + theme = dracula（主题固定，不读 iTerm 偏好）
  - HOME → 沙箱里的空目录：中转站口径要读的 CC Switch 账本（$HOME/.cc-switch/cc-switch.db）等
    从家目录拼出来的路径都落在沙箱里，不会打开用户的真实文件
  - 清掉 TERM_PROGRAM / LC_TERMINAL / ITERM_PROFILE / ANTHROPIC_BASE_URL，固定 truecolor 与 UTF-8 locale
  - Claude 状态页缓存与「上次拉取时刻」都预先写好：不会联网
  - 工作目录是沙箱里新建的 git 仓库 demo（分支 main）
  - 时间相关字段都取 now + 「整分钟再加 30 秒」的偏移，运行跨秒也不改变显示的分钟数
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Claude 插件测试只能导入插件目录内的代码。数据模块只含 export default 和 JSON，禁止执行 TS。
with open(os.path.join(REPO, 'mods/agent-row/hooks/display-cases.ts'), encoding='utf-8') as _display:
    DISPLAY = json.loads(_display.read().removeprefix('export default '))
SRC = os.path.join(REPO, 'src')
SCRIPT = os.path.join(SRC, 'statusline-command.sh')
EXAMPLE_CONF = os.path.join(REPO, 'config', 'claude-statusline.conf.example')
ANSI = re.compile(r'\x1b\[[0-9;]*m')


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 风格表与输出字段顺序直接取自被测模块：新增风格 / 字段会自动进入测试
THEME = _load('ccptheme', os.path.join(SRC, 'statusline-theme.py'))
STYLES = tuple(THEME.STYLES)
TOKENS = _load('sltokens', os.path.join(SRC, 'statusline-tokens.py'))


def utf8_locale():
    try:
        out = subprocess.run(['locale', '-a'], capture_output=True, text=True, timeout=30).stdout.split()
    except (OSError, subprocess.SubprocessError):
        # 最小系统（alpine 等）没有 locale 命令：导入就抛 FileNotFoundError 会让整套测试起不来。
        # 回落到 glibc / musl 都自带的 C.UTF-8
        return 'C.UTF-8'
    low = {x.lower().replace('-', ''): x for x in out}
    for want in ('c.utf8', 'en_us.utf8', 'zh_cn.utf8'):
        if want in low:
            return low[want]
    return 'C.UTF-8'


LOCALE = utf8_locale()


def multibyte_locales():
    """本机装了的非 UTF-8 多字节 locale（macOS 自带；Linux 上多半没有，用例跳过）。"""
    try:
        have = subprocess.run(['locale', '-a'], capture_output=True, text=True, timeout=30).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return []
    want = {'zh_cn.gb2312', 'zh_cn.gbk', 'zh_cn.gb18030', 'zh_tw.big5', 'ja_jp.sjis', 'ja_jp.eucjp', 'ko_kr.euckr'}
    return [x for x in have if x.lower() in want]


def iso_utc(t):
    """unix 秒 → transcript 的时间戳写法（UTC ISO8601，…Z）。"""
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def strip(s):
    return ANSI.sub('', s)


def sandbox_git_env(env):
    """测试会创建仓库、切分支、写 index；不要继承 Git 钩子指向调用者仓库的环境变量。"""
    isolated = {k: v for k, v in env.items() if not k.startswith('GIT_')}
    return dict(isolated, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')


def width(s):
    """显示宽度：东亚宽 / 全角字符两列，其余（含歧义宽度与私用区字形）一列——与脚本的宽度模型一致。"""
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in strip(s))


# 单次渲染 / 刷新的上限：挂住时让用例失败，而不是让整套测试（和 CI）一直等下去。
# 留得很宽——高负载的机器上一次渲染也只要几百毫秒。
TIMEOUT = 60

FIELDS = list(TOKENS.FIELDS)
IDX = {k: i for i, k in enumerate(FIELDS)}


def run_facts(script=SCRIPT, env=None, bash='bash'):
    """跑脚本的自述模式（--facts），返回 (键 → 值, 进程结果)。"""
    r = subprocess.run([bash, script, '--facts'], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, env=env, timeout=20)
    return dict(l.split('=', 1) for l in r.stdout.splitlines() if '=' in l), r


# 渲染脚本自述：token 缓存的格式版本等不在测试里另抄一份。
# 每个测试模块导入时都会跑这一次，所以不能带着调用者的环境：自述模式会读用户配置
# （claude-statusline.conf）、看缓存根里的色板。家目录、配置目录与缓存根都指到一条不可能存在的路径上
# （12-10：此前直接继承环境，读的是用户真实的配置）。
_NOWHERE = os.path.join(os.devnull, 'ccpills-nowhere')
RENDERER_FACTS = run_facts(env=dict(
    {k: v for k, v in os.environ.items() if k != 'CLAUDE_CONFIG_DIR'},
    HOME=_NOWHERE, XDG_CONFIG_HOME=_NOWHERE, CLAUDE_SL_TMP=_NOWHERE))[0]


def need_system_bash(test, reason):
    """「要在系统自带的 bash 3.x 下跑」的用例前提不满足时（没有 /bin/bash、不是 3.x、守卫的候选位置
    没有新版 bash）统一走这里：平时跳过。CI 的 macOS 作业是这些用例唯一真跑的地方，那里设
    CCPILLS_REQUIRE_SYSTEM_BASH=1，前提不满足就按失败算——否则 runner 镜像哪天变了，
    用例全被跳过而 CI 照样是绿的（12-10 用户裁定）。"""
    if os.environ.get('CCPILLS_REQUIRE_SYSTEM_BASH') == '1':
        test.fail(reason)
    test.skipTest(reason)


def tok_line(**kw):
    """token 缓存（见 statusline-tokens.py 文档）：首行格式版本，其后每行「键=值」，没有的键不写。"""
    return f"TOK={RENDERER_FACTS['tok_v']}\n" + ''.join(f'{k}={v}\n' for k, v in kw.items())


class Sandbox:
    """一个隔离的渲染环境。用法：with Sandbox(style='tint') as sb: sb.render(stdin, cols)"""

    def __init__(self, style='tint', conf_extra='', status='none'):
        self.style, self.conf_extra, self.status = style, conf_extra, status

    def __enter__(self):
        # realpath：macOS 的临时目录在 /var → /private/var 链接下，渲染侧 cd -P 后按物理路径取
        # git 缓存键；不归一的话 refresh 写的键与渲染读的键对不上，每次渲染都走同步 git 回退
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix='ccpills-test-'))
        self.tmp = os.path.join(self.dir, 'slt')
        self.cfg = os.path.join(self.dir, 'cfg')
        self.repo = os.path.join(self.dir, 'demo')
        # HOME 单独一个子目录，不直接用沙箱根：工作目录都建在沙箱根下，那样目录项会被缩成 ~/…
        # （12-10：此前 HOME 是真实的，relay 刷新把用户的 CC Switch 账本路径交给了 token 助手）
        self.home = os.path.join(self.dir, 'home')
        for d in (self.tmp, self.cfg, self.repo, self.home):
            os.makedirs(d)
        with open(EXAMPLE_CONF) as f:
            conf = f.read()
        conf = '\n'.join(l for l in conf.split('\n')
                         if not re.match(r'\s*(pill_style|theme|status_page)\s*=', l))
        with open(os.path.join(self.cfg, 'claude-statusline.conf'), 'w') as f:
            # motion = off：动效随时间与帧历史变（呼吸、跨档提示靠状态文件），颜色断言要确定；
            # 要测动效的用例在 conf_extra 里写 motion = on（后写的覆盖先写的）
            f.write(conf + f'\nstatus_page = on\ntheme = dracula\npill_style = {self.style}\nmotion = off\n{self.conf_extra}\n')
        self.now = int(time.time())
        self.set_status(self.status)
        self.env = {k: v for k, v in sandbox_git_env(os.environ).items()
                    if k not in ('TERM_PROGRAM', 'LC_TERMINAL', 'ITERM_PROFILE', 'ANTHROPIC_BASE_URL',
                                 'CLAUDE_CONFIG_DIR', 'CLAUDE_SUBAGENT_SL_STATE')}
        self.env.update(CLAUDE_SL_TMP=self.tmp, CLAUDE_SL_NO_REFRESH='1', XDG_CONFIG_HOME=self.cfg,
                        HOME=self.home, COLORTERM='truecolor', TERM='xterm-256color', LC_ALL=LOCALE, LANG=LOCALE)
        subprocess.run(['git', 'init', '-q', '.'], cwd=self.repo, check=True, timeout=TIMEOUT, env=self.env)
        subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/main'], cwd=self.repo, check=True,
                       timeout=TIMEOUT, env=self.env)
        self.refresh(self.repo)
        return self

    def __exit__(self, *a):
        shutil.rmtree(self.dir, ignore_errors=True)

    def set_status(self, status):
        with open(os.path.join(self.tmp, 'claude-sl-status.cache'), 'w') as f:
            f.write(f'{self.now}\t{status}\n')
        with open(os.path.join(self.tmp, 'claude-sl-status.try'), 'w') as f:
            f.write(f'{self.now}\n')

    def refresh(self, cwd, sid='test-init', mode='sub', env=None):
        r = subprocess.run(['bash', SCRIPT, '--refresh', cwd, '-', sid, mode],
                           env=dict(self.env, **(env or {})), capture_output=True, timeout=TIMEOUT)
        if r.returncode != 0:
            raise AssertionError(f'--refresh 失败（{r.returncode}）：{r.stderr.decode(errors="replace")}')

    def write_tok(self, sid, **kw):
        if 'rcost' in kw:
            kw.setdefault('rsource', 'local')
        with open(os.path.join(self.tmp, f'claude-sl-tok-{sid}.cache'), 'w') as f:
            f.write(tok_line(**kw))

    def stdin(self, sid='t1', ctx=42, ctx_tok=419000, q5=None, q7=None, cache=None, cwd=None,
              model='Opus 5.5', effort='high', cost=17.54, api_ms=3120000, spend=None, **extra):
        """cache：None 不给 prompt_cache；'cold' 已过期；整数 = 剩余秒数（另加 30 s 余量）。"""
        n = self.now
        d = {'session_id': sid, 'transcript_path': '', 'cwd': cwd or self.repo,
             'model': {'display_name': model}, 'effort': {'level': effort},
             'cost': {'total_cost_usd': cost, 'total_api_duration_ms': api_ms},
             'context_window': {'total_input_tokens': ctx_tok, 'context_window_size': 1000000,
                                'used_percentage': ctx}}
        rl = {}
        if q5 is not None:
            rl['five_hour'] = {'used_percentage': q5, 'resets_at': n + 2 * 3600 + 13 * 60 + 30}
        if q7 is not None:
            rl['seven_day'] = {'used_percentage': q7, 'resets_at': n + 47 * 3600 + 30 * 60 + 30}
        if spend is not None:
            rl['spend_limit'] = dict({'resets_at': n + 8 * 3600 + 30}, **spend)
        if rl:
            d['rate_limits'] = rl
        if cache is not None:
            exp = n - 60 if cache == 'cold' else n + cache + 30   # +30 s：跨秒运行也不改变显示的分钟数
            d['prompt_cache'] = {'warm': cache != 'cold', 'caching_observed': True, 'ttl': '1h',
                                 'expires_at': exp, 'recache_tokens_if_cold': ctx_tok}
        d.update(extra)
        return d

    def render(self, stdin, cols=220, env=None, raw=False):
        data = stdin if isinstance(stdin, str) else json.dumps(stdin)
        r = subprocess.run(['bash', SCRIPT], input=data, capture_output=True, text=True,
                           env=dict(self.env, COLUMNS=str(cols), **(env or {})), timeout=TIMEOUT)
        return r if raw else r.stdout

    def theme(self):
        name = next(f for f in os.listdir(self.tmp) if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
        with open(os.path.join(self.tmp, name)) as f:
            return dict(l.rstrip('\n').split('=', 1) for l in f if '=' in l)


def color_of(out, text):
    """渲染结果里包含 text 的那一段的前景色 "R;G;B"（truecolor）。"""
    cur = None
    for m in re.finditer(r'\x1b\[([0-9;]*)m|([^\x1b]+)', out):
        if m.group(1) is not None:
            mm = re.search(r'38;2;(\d+;\d+;\d+)', m.group(1))
            if mm:
                cur = mm.group(1)
        elif text in m.group(2):
            return cur
    return None
