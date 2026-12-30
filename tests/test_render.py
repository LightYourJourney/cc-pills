"""主状态栏渲染测试：回归金样、宽度性质、健壮性、语义。

更新金样（有意改变了渲染结果时）：UPDATE_GOLDEN=1 bash run_tests.sh render
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
import unittest

from _util import (DISPLAY, EXAMPLE_CONF, LOCALE, RENDERER_FACTS, SCRIPT, STYLES, THEME, Sandbox, color_of,
                   multibyte_locales, need_system_bash, run_facts, strip, tok_line, width)

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'golden', 'render.json')
WIDTHS = (220, 120, 80)
SAFE = 4            # SAFE_MARGIN：可用宽度 = COLUMNS − 4（docs/DECISIONS.md）


def x256(r, g, b):
    """xterm 256 色里离 (r, g, b) 最近的索引：色块六档 0/95/135/175/215/255，灰阶 8 + 10k。"""
    def c6(v):
        c = 0 if v < 48 else 1 if v < 115 else min((v - 35) // 40, 5)
        return c, (55 + 40 * c if c else 0)
    (ri, rl), (gi, gl6), (bi, bl) = c6(r), c6(g), c6(b)
    cd = (r - rl) ** 2 + (g - gl6) ** 2 + (b - bl) ** 2
    k = min(max(int(((r + g + b) // 3 - 3) / 10), 0), 23)
    gv = 8 + 10 * k
    gd = (r - gv) ** 2 + (g - gv) ** 2 + (b - gv) ** 2
    return 232 + k if gd < cd else 16 + 36 * ri + 6 * gi + bi


def scenarios(sb):
    """(名称, stdin, token 缓存字段, 额外环境变量, Claude 状态)。"""
    cjk = os.path.join(sb.repo, '课程资料', '量子力学作业')
    os.makedirs(cjk, exist_ok=True)
    tok = dict(**{'in': '30.1M'}, out='290k', turn='1.8400', comp='1', hit='97.4')
    return [
        ('常态', sb.stdin('s1', q5=20, q7=40, cache=3000), dict(tok, q5lv='ok', q7lv='ok'), {}, 'none'),
        ('提前用完', sb.stdin('s2', ctx=18, ctx_tok=175000, q5=58, q7=88, cache=500),
         dict(tok, q5lv='warn', q5out='2h00m', q7lv='high', q7out='16h21m'), {}, 'none'),
        ('告警全开', sb.stdin('s3', ctx=96, ctx_tok=960000, q5=82, q7=97, cache='cold'),
         dict(tok, q5lv='warn', q5out='36m', q7lv='bad', q7out='3h42m'), {}, 'major'),
        ('中转站', sb.stdin('s4', cache=3000),
         dict(tok, rcost='3.2100', runpriced='1', rtoday='23.4000', rlimit='50.0000', dlv='warn', dout='3h10m'),
         {'ANTHROPIC_BASE_URL': 'https://relay.example/v1'}, 'minor'),
        ('网关花费限额', sb.stdin('s5', spend={'used_percentage': 47, 'used_usd': 23.4, 'limit_usd': 50,
                                               'period': 'weekly'}),
         dict(tok, splv='warn', spout='1d2h'), {'ANTHROPIC_BASE_URL': 'https://gw.example'}, 'none'),
        ('长模型名与中文目录', sb.stdin('s6', q5=60, q7=82, cache=360, cwd=cjk,
                                       model='Claude Opus 5.5 (1M context)'),
         dict(tok, q5lv='warn', q5out='1h42m', q7lv='high', q7out='1d1h'), {}, 'none'),
    ]


def each_scenario(sb):
    """逐个场景写好 token 缓存与 Claude 状态，产出 (名称, stdin, 额外环境变量)。"""
    for name, d, tok, env, status in scenarios(sb):
        sb.write_tok(d['session_id'], **tok)
        sb.set_status(status)
        yield name, d, env


def render_all():
    out = {}
    for st in STYLES:
        with Sandbox(style=st, conf_extra='motion = off') as sb:     # 动效随时间变（呼吸）、跨档提示靠状态文件：金样要确定
            frozen = frozen_now(sb)           # 时间也钉死：cache 液位的列数按剩余秒数取整，跨秒会在进位边界上抖（12-16）
            for name, d, env in each_scenario(sb):
                for c in WIDTHS:
                    out[f'{st}|{name}|{c}'] = sb.render(d, c, env=dict(env, BASH_ENV=frozen))
    return out


def wants_golden_update(env=os.environ):
    """只认 UPDATE_GOLDEN=1：=0 / 空串 / 任何别的值都不更新（否则 =0 也会静默覆盖金样）。"""
    return env.get('UPDATE_GOLDEN') == '1'


def broken_outputs(got):
    """输出为空或带 Traceback 的组合：不能固化成金样（渲染挂了时，更新会把错误结果当成标准答案）。"""
    return sorted(k for k, v in got.items() if not v.strip() or 'Traceback' in v)


def frozen_now(sb):
    """返回一个 BASH_ENV 文件，让脚本看到的 now 固定为建沙箱时的第二。

    resets_at == now 这类边界如果是「跑之前取当前秒」，脚本启动可能已跨秒（或早一秒），
    变异（<= 改成 <）会时灵时不灵。函数覆盖 printf 只拦脚本取时间的那一次调用，其余原样委托。
    """
    p = os.path.join(sb.dir, 'frozen-now.sh')
    with open(p, 'w') as f:
        f.write('printf() {\n'
                "  if [ \"$1\" = '-v' ] && [ \"$2\" = 'now' ] && [ \"$3\" = '%(%s)T' ]; then\n"
                f"    builtin printf -v now '%s' {sb.now}; return 0\n"
                '  fi\n'
                '  builtin printf "$@"\n'
                '}\n')
    return p


class Golden(unittest.TestCase):
    def test_golden(self):
        got = render_all()
        if wants_golden_update():
            bad = broken_outputs(got)
            self.assertFalse(bad, f'{len(bad)} 组输出为空或含 Traceback，拒绝写入金样：{bad[:3]}')
            os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
            with open(GOLDEN, 'w') as f:
                json.dump(got, f, ensure_ascii=False, indent=0, sort_keys=True)
            self.skipTest(f'已更新金样 {len(got)} 组')
        with open(GOLDEN) as f:
            want = json.load(f)
        self.assertEqual(sorted(got), sorted(want), '场景 / 风格 / 宽度组合与金样不一致')
        bad = [k for k in want if got[k] != want[k]]
        msg = '\n'.join(f'{k}\n  金样 {strip(want[k])}\n  实际 {strip(got[k])}' for k in bad[:5])
        self.assertFalse(bad, f'{len(bad)}/{len(want)} 组与金样不同：\n{msg}')


class GoldenGuard(unittest.TestCase):
    def test_update_only_when_exactly_1(self):
        for val, want in (('1', True), ('0', False), ('', False), ('true', False), ('11', False)):
            self.assertEqual(wants_golden_update({'UPDATE_GOLDEN': val}), want, f'UPDATE_GOLDEN={val!r}')
        self.assertFalse(wants_golden_update({}))

    def test_empty_or_traceback_output_is_refused(self):
        self.assertEqual(broken_outputs({'a': 'ok', 'b': '', 'c': ' \n', 'd': 'x\nTraceback (most recent call last):'}),
                         ['b', 'c', 'd'])
        self.assertEqual(broken_outputs({'a': 'ok'}), [])


class WidthProperty(unittest.TestCase):
    """超出预算（COLUMNS − 4）只允许发生在所有项都已降到底时（永不丢弃项本身放不下）。"""

    # 倒计时按真实时钟算，两次渲染之间跨过分钟边界就会改文本（8m → 7m）。
    # 只归一化「数字 + 时长单位」，百分比、token 量、美元都不受影响。
    COUNTDOWN = re.compile(r'\d+[dhms]')

    @classmethod
    def stable(cls, s):
        return cls.COUNTDOWN.sub('#', strip(s))

    def test_never_overflow_while_degradable(self):
        with Sandbox() as sb:
            for name, d, env in each_scenario(sb):
                for c in range(30, 221, 5):
                    o = sb.render(d, c, env=env)
                    if width(o) > c - SAFE:
                        # 现场渲染最小形态（C=12 必然全部降级），只比较倒计时以外的内容
                        minimal = sb.render(d, 12, env=env)
                        self.assertEqual(self.stable(o), self.stable(minimal),
                                         f'{name} C={c}：宽 {width(o)} 超预算 {c - SAFE}，但还能降级')

    def test_backfill_leaves_little_slack(self):
        """回填：有降级时剩余空间应小于任何一项可恢复内容（实测各场景 ≤ 7 列；无回填的旧版 100 列时余 16 列）。

        判据按宽度：现有 drop / shrink 步骤都严格减宽；将来加入等宽降级，这条要跟着改。
        """
        with Sandbox() as sb:
            for name, d, env in each_scenario(sb):
                full_w = width(sb.render(d, 400, env=env))
                for c in range(40, 221, 4):
                    o = sb.render(d, c, env=env)
                    # 用宽度而不是文本判断「是否降级」：倒计时跨分钟会改文本、通常不改宽度
                    if width(o) < full_w and width(o) <= c - SAFE:
                        self.assertLessEqual(c - SAFE - width(o), 10, f'{name} C={c}：降级后还空着 {c - SAFE - width(o)} 列')

    def test_invalid_utf8_bytes_count_as_one_column(self):
        """孤立的 0xD0（非法 UTF-8）在 UTF-8 locale 下被 ${#s} 算作 1 个字符、终端显示成
        U+FFFD 也占 1 列：宽度模型按首字节扣半列会把它算窄，长分支名让整行超出预算。"""
        with Sandbox() as sb:
            subprocess.run([b'git', b'symbolic-ref', b'HEAD', b'refs/heads/' + b'x\xd0' * 20],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin()).encode(),
                               capture_output=True, env=dict(sb.env, COLUMNS='60'), timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, b''))
            o = strip(r.stdout.decode('utf-8', 'replace'))
            self.assertIn('\ufffd', o, '分支名里的非法字节没进输出，用例没测到目标')
            self.assertLessEqual(width(o), 60 - SAFE,
                                 f'行宽 {width(o)} 超出预算 {60 - SAFE}：非法 UTF-8 被算窄了')

    def test_backfill_restores_by_priority(self):
        """后降级的（优先级高的）先恢复：110 列时完整模型名回来，低优先级的额度间距仍是紧凑写法。"""
        with Sandbox() as sb:
            d = sb.stdin('bf', q5=60, q7=82, cache=360, model='Claude Opus 5.5 (1M context)')
            sb.write_tok('bf', **{'in': '30.1M'}, out='290k', turn='1.8400', comp='2', hit='97.4',
                         q5lv='warn', q5out='1h42m', q7lv='high', q7out='1d1h')
            self.assertNotIn('(1M context)', strip(sb.render(d, 100)))
            o = strip(sb.render(d, 110))
            self.assertIn('Claude Opus 5.5 (1M context)', o)
            self.assertIn('5h60%', o)

    def test_backfill_tries_the_main_item_dropped_by_the_last_step(self):
        """最后一步把主项连同附属项一起丢掉时，主项单独放得下就要回来：窄 1 到 7 列只该少一段「 +$1.84」。"""
        with Sandbox(conf_extra='step = drop cost') as sb:
            sb.write_tok('bl', turn='1.8400')
            d = sb.stdin('bl')
            full = width(sb.render(d, 400)) + SAFE
            self.assertIn('$17.54 +$1.84', strip(sb.render(d, full)))
            for c in (full - 1, full - len(' +$1.84')):
                o = strip(sb.render(d, c))
                self.assertIn('$17.54', o, f'C={c}')
                self.assertNotIn('+$1.84', o, f'C={c}')

    # 附属项的文字自己不带标签（↺12m、out 3h、+$1.84、+275k）：主项不在时看不出它属于谁
    # （DECISIONS「信息项与降级」）。所以任何胶囊的第一项都不该是这种写法。
    DEPENDENT = re.compile(r'↺|out |!|用尽|\+')

    def assert_no_orphan(self, o, where, pairs=()):
        """pairs：同一胶囊里靠位置区分、正则认不出的附属项 → (附属项文字, 主项文字)。"""
        o = strip(o)
        for p in re.split('[]', o):
            self.assertIsNone(self.DEPENDENT.match(p), f'{where}：胶囊「{p}」只剩附属项｜{o}')
        for dep, main in pairs:
            if dep in o:
                self.assertIn(main, o, f'{where}：「{dep}」在、它的主项「{main}」不在｜{o}')

    def test_backfill_does_not_restore_a_dependent_without_its_main_item(self):
        """回填按逆序撤销降级步骤：主项（7d 百分比 / 会话费用）太宽放不回来时，更窄的附属项
        （重置倒计时 / 本轮花费 / 今日金额）此前会单独回来，行里只剩一个「↺12m」「+$1.84」（12-10）。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox() as sb:
            d = sb.stdin('bo1', q5=20, q7=62, cost=1234.56)
            d['rate_limits']['seven_day']['resets_at'] = sb.now + 12 * 60 + 30
            self.assertRegex(strip(sb.render(d, 400)), r'7d 62% ↺1\dm', '前提：宽屏时倒计时跟在 7d 后面')
            for c in (64, 65, 75, 76):
                self.assert_no_orphan(sb.render(d, c), f'订阅 7d C={c}')
            sb.write_tok('bo2', turn='2.4000')
            d = sb.stdin('bo2', cost=27.35)
            self.assertIn('$27.35 +$2.40', strip(sb.render(d, 400)))
            for c in range(50, 70):
                self.assert_no_orphan(sb.render(d, c), f'订阅 本轮花费 C={c}')
            sb.write_tok('bo3', rcost='1234.56', turn='1.8400', rtoday='23.40')
            sb.write_tok('bo4', rcost='1234.56', turn='1.8400', rtoday='23.40',
                         **{'in': '30.1M'}, out='290k', hit='97.4')
            self.assertIn('$1234.56 +$1.84 $23.40', strip(sb.render(sb.stdin('bo4'), 400, env=relay)))
            for sid, widths in (('bo3', (57, 58)), ('bo4', (70, 71))):
                for c in widths:
                    self.assert_no_orphan(sb.render(sb.stdin(sid), c, env=relay), f'中转站 {sid} C={c}',
                                          [('$23.40', '$1234.56')])
            # 主项在场时附属项照常回填：86 列时模型名已缩短（说明走到了序列后段），7d 放不回来，
            # 会话费用回来了，本轮花费跟着回来（把规则写成「附属项一律不恢复」时这里只剩 $27.35）
            sb.write_tok('bo5', turn='2.4000', **{'in': '30.1M'}, out='290k', hit='97.4', msgs='517')
            d = sb.stdin('bo5', q5=55, q7=62, cost=27.35, model='Claude Opus 5.5 (1M context)')
            o = strip(sb.render(d, 86))
            self.assertIn('\ue0b6$27.35 +$2.40\ue0b4', o)
            self.assertNotIn('(1M context)', o)
            self.assertNotIn('7d', o)

    def test_backfill_does_not_restore_out_without_its_main_item(self):
        """「out 3h」同样是附属项。正常情况下有 out 必在风险态、主项不可丢；缓存自相矛盾（有 out 却没有
        风险等级，缓存内容不可信）时主项会被丢，回填不能把 out / ! 单独放回来。宽度取自实测：这些列数下
        序列走到了「drop q7out / dout / spout」之后，缩短模型名省出的空间足够放回一个 out。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        tail = dict(**{'in': '30.1M'}, out='290k', hit='97.4', msgs='517')
        long = 'Claude Opus 5.5 (1M context)'
        with Sandbox() as sb:
            sb.write_tok('oq', q7out='3h', **tail)
            sb.write_tok('od', rcost='3.21', rtoday='923.40', rlimit='5000.00', dout='3h10m', **tail)
            sb.write_tok('os', spout='1d2h', **tail)
            spend = {'used_percentage': 47, 'used_usd': 2340.5, 'limit_usd': 5000, 'period': 'weekly'}
            for name, d, env, widths in (
                    ('7d', sb.stdin('oq', q5=20, q7=62, model=long), {}, (76, 80)),
                    ('日限额', sb.stdin('od', model=long), relay, (70, 76)),
                    ('网关限额', sb.stdin('os', spend=spend, model=long), relay, (70, 76))):
                self.assertIn('out ', strip(sb.render(d, 400, env=env)), f'{name}：前提是宽屏时有 out')
                for c in widths:
                    self.assert_no_orphan(sb.render(d, c, env=env), f'{name} C={c}')

    def test_no_dependent_item_without_its_main_item_at_any_width(self):
        """不变量：若干代表性输入 × 一段连续宽度，附属项都不会在主项缺席时出现。输入特意让主项
        很宽（四位数的费用、长模型名）——回填时主项放不回、附属项放得回的情形才会出现。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        tail = dict(**{'in': '30.1M'}, out='290k', hit='97.4', msgs='517')
        with Sandbox() as sb:
            soon = sb.now + 12 * 60 + 30
            cases = []
            d = sb.stdin('ia', q5=20, q7=62, cost=1234.56, cache=1200)
            d['rate_limits']['seven_day']['resets_at'] = soon
            sb.write_tok('ia', turn='2.4000', comp='2', **tail)
            cases.append(('订阅 7d + 四位数费用', d, {}, []))
            d = sb.stdin('ib', q5=55, q7=62, cost=1234.56, model='Claude Opus 5.5 (1M context)')
            d['rate_limits']['seven_day']['resets_at'] = soon
            sb.write_tok('ib', turn='2.4000', **tail)
            cases.append(('订阅 长模型名', d, {}, []))
            sb.write_tok('ic', rcost='1234.56', turn='1.8400', rtoday='23.40', **tail)
            cases.append(('中转站 今日', sb.stdin('ic'), relay, [('$23.40', '$1234.56')]))
            sb.write_tok('id', rcost='1234.56', turn='1.8400', rtoday='923.40', rlimit='5000.00',
                         dlv='ok', **tail)
            cases.append(('中转站 日限额', sb.stdin('id', model='Claude Opus 5.5 (1M context)'), relay, []))
            for name, d, env, pairs in cases:
                for c in range(48, 126):
                    self.assert_no_orphan(sb.render(d, c, env=env), f'{name} C={c}', pairs)

    def test_backfill_orphans_with_configured_drop_of_a_never_dropped_main_item(self):
        """配置里写 step = drop git / ctx / cache / q5 时，默认永不丢弃的主项也会被丢；它们的附属项
        （[状态]、↻ compact、419k、+重写 token、↺ 重置倒计时）同样不能在主项缺席时单独回填（12-10）。
        步骤按「附属项先、主项后、再一个宽项」写（默认序列的次序）：宽项让行放得下，回填时主项放不回、
        更窄的附属项放得回。宽度范围取自实测：旧代码下这些列数都会留下孤儿。"""
        plant_git = lambda sb: self.plant_git_status(sb)
        cases = (
            # (名字, 配置步骤, 准备, 孤儿的判据)
            ('q5r', 'drop q5r\ndrop q5', lambda sb: sb.stdin('bq5', q5=60), lambda p: p.startswith('↺')),
            # out 缩成「!」之后比 5h 窄：缓存自相矛盾（有 out 却没有风险等级）时主项才会被丢
            ('q5out', 'shrink q5out\ndrop q5out\ndrop q5',
             lambda sb: (sb.write_tok('bqo', q5lv='ok', q5out='36m'), sb.stdin('bqo', q5=40))[1],
             lambda p: p.startswith('!')),
            ('recache', 'drop recache\ndrop cache', lambda sb: sb.stdin('brc', q5=20, cache='cold'),
             lambda p: p.startswith('+')),
            ('comp', 'drop comp\ndrop ctx', lambda sb: sb.stdin('bcp', q5=20),
             lambda p: '↻' in p and 'ctx' not in p),
            ('ctxin', 'drop ctxin\ndrop ctx', lambda sb: sb.stdin('bci', q5=20),
             lambda p: re.search(r'\d[kM]\b', p) and 'ctx' not in p),
            ('gitst', 'drop gitst\ndrop git', lambda sb: (plant_git(sb), sb.stdin('bgs', q5=20))[1],
             lambda p: '[' in p and 'main' not in p),
        )
        for name, steps, prep, orphan in cases:
            conf = ''.join(f'step = {x}\n' for x in steps.split('\n')) + 'step = drop api\n'
            with Sandbox(conf_extra=conf) as sb:
                # 附属项以外的内容改变每一步放得下与否，宽度窗口是按这些输入实测的
                for sid in ('bcp', 'bci', 'bgs'):
                    sb.write_tok(sid, turn='2.4000', comp='2', msgs='517')
                d = prep(sb)
                if name == 'q5r':
                    d['rate_limits']['five_hour']['resets_at'] = sb.now + 750      # 「↺12m」比「5h 60%」窄
                self.assertIn({'q5r': '↺12m', 'q5out': 'out 36m', 'recache': '+419k', 'comp': '↻2', 'ctxin': '419k',
                               'gitst': '[?1]'}[name], strip(sb.render(d, 400)), f'{name}：前提是宽屏时有附属项')
                for c in range(60, 92):
                    o = strip(sb.render(d, c))
                    bad = [q for q in re.split('[\ue0b4\ue0b6]', o) if orphan(q)]
                    self.assertEqual(bad, [], f'{name} C={c}：主项被丢，附属项单独回来了｜{o}')

    def test_dropping_main_first_also_hides_its_dependents(self):
        conf = '\n'.join('step = drop ' + k for k in ('ctx', 'cost', 'q5', 'cache', 'git'))
        with Sandbox(conf_extra=conf) as sb:
            self.plant_git_status(sb)
            sb.write_tok('deps', turn='2.4000', comp='2')
            d = sb.stdin('deps', q5=60, cache='cold')
            wide = strip(sb.render(d, 400))
            narrow = strip(sb.render(d, 20))
            for value in ('419k', '↻2', '+$2.40', '↺', '+419k', '[?1]'):
                self.assertIn(value, wide)
                self.assertNotIn(value, narrow)

    def plant_git_status(self, sb):
        """直接改写 git 缓存里的状态字段（渲染只读缓存）。"""
        gc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp) if f.startswith('claude-sl-git-'))
        with open(gc, 'w') as f:
            f.write(f'{sb.repo}\tmain\t?1\t{sb.now}\n')


class ColumnsTrust(unittest.TestCase):
    def test_columns_at_or_below_10_does_not_degrade(self):
        """COLUMNS ≤ 10 视为宿主没报准（或用 0 表示「不知道」）：照常渲染完整内容，不降级
        （11-30 用户裁定）。把门槛改成 > 0 时这里会退化成最小形态。"""
        with Sandbox() as sb:
            d = sb.stdin('c10', q5=60, q7=82, cache=360)
            sb.write_tok('c10', **{'in': '30.1M'}, out='290k', turn='1.8400', comp='1',
                         hit='97.4', q5lv='warn', q7lv='high')
            self.assertEqual(sb.render(d, 10), sb.render(d, 400))
            self.assertEqual(sb.render(d, 2**64 + 60), sb.render(d, 400))
            self.assertEqual(sb.render(d, '000000000060'), sb.render(d, 60))


class Robustness(unittest.TestCase):
    def test_unicode_separators_do_not_split_the_display_line(self):
        with Sandbox() as sb:
            child = os.path.join(sb.repo, 'left\u2028right')
            os.mkdir(child)
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/one\u2029two'],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            for loc in (LOCALE, 'C'):
                with self.subTest(locale=loc):
                    out = strip(sb.render(sb.stdin(cwd=child, model='alpha\u2029beta'),
                                          env={'LC_ALL': loc, 'LANG': loc}))
                    self.assertIn('left right', out)
                    self.assertIn('one two', out)
                    self.assertIn('alpha beta', out)
                    self.assertEqual(len(out.splitlines()), 1)

    def test_escape_injection_in_dir_names(self):
        with Sandbox() as sb:
            for name in ('a\\cb', 'e\\033[41mRED', 'esc\x1b[42mX'):
                d = os.path.join(sb.repo, name)
                os.makedirs(d)
                o = sb.render(sb.stdin(cwd=d))
                self.assertIn('ctx 42%', strip(o), f'{name!r}：整行被截断')
                self.assertNotIn('\x1b[41m', o)
                self.assertNotIn('\x1b[42m', o)

    def test_wrong_field_types_only_affect_that_item(self):
        with Sandbox() as sb:
            for k, v in (('effort', 'high'), ('prompt_cache', True), ('rate_limits', [1]),
                         ('model', 'Opus'), ('cost', 'x'), ('workspace', 3)):
                d = sb.stdin()
                d[k] = v
                self.assertIn('ctx 42%', strip(sb.render(d)), f'.{k}={v!r} 拖垮了整行')
            for bad in ('[1,2]', 'not json', '', '{}'):
                r = sb.render(bad, raw=True)
                self.assertEqual(r.returncode, 0, f'stdin={bad!r} 退出码非 0')
                self.assertEqual(r.stderr, '', f'stdin={bad!r} 有 stderr 输出')

    def test_money_keeps_exponents_and_carries_across_cents(self):
        with Sandbox() as sb:
            out = strip(sb.render('{"cost":{"total_cost_usd":1e2}, "rate_limits":{"spend_limit":'
                                  '{"period":"daily","used_percentage":12.5,"used_usd":1.25e2,"limit_usd":1e3}}}'))
            self.assertIn('$100.00', out)
            self.assertIn('今日 $125.00/$1000.00', out)
            # 进位贯穿整数部分的连续 9（一百万美元以上按不可信隐藏，见 test_absurd_api_duration_and_money_are_hidden）
            sb.write_tok('carry', rcost='99999.995')
            out = strip(sb.render(sb.stdin('carry'), env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
            self.assertIn('$100000.00', out)

    def test_invalid_input_stream_does_not_select_a_session(self):
        with Sandbox() as sb:
            sb.write_tok('stream', hit='91.7')
            payload = json.dumps(sb.stdin('stream', model='stream-model'))
            expected = sb.render('{}')
            for suffix in (' {}', ' broken', '\x00', '\x00{}'):
                with self.subTest(suffix=suffix):
                    r = sb.render(payload + suffix, raw=True)
                    self.assertEqual((r.returncode, r.stderr, r.stdout), (0, '', expected))

    def test_main_token_units_match_session_totals(self):
        with Sandbox() as sb:
            for raw, expected in DISPLAY['singleLine']:
                self.assertIn(expected, strip(sb.render(sb.stdin(model=raw))))
            for n, want in DISPLAY['tokens']:
                if not isinstance(n, int):
                    continue  # 主栏与累计统计只接收整数
                out = strip(sb.render(sb.stdin(ctx_tok=n, cache='cold')))
                self.assertIn('ctx 42% ' + want, out)
                self.assertIn('+' + want, out)

    def test_hit_ratio_must_be_a_probability(self):
        with Sandbox() as sb:
            d = sb.stdin(prompt_cache={'hit_ratio': 1.5})
            self.assertNotIn('hit ', strip(sb.render(d)))
            d['prompt_cache']['hit_ratio'] = 0.75
            for bad in ('100.1', '18446744073709551616.5'):
                sb.write_tok('t1', hit=bad)
                self.assertIn('hit 75.0%', strip(sb.render(d)))

    def test_expired_quota_cannot_report_exhaustion_or_switch_cost_source(self):
        with Sandbox() as sb:
            d = sb.stdin('expired', q5=100, q7=100)
            for window in d['rate_limits'].values():
                window['resets_at'] = sb.now - 10
            sb.write_tok('expired', q5lv='bad', q5out='用尽', q7lv='bad', q7out='用尽', rcost='23.45')
            out = strip(sb.render(d, env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
            self.assertIn('$17.54', out)
            for stale in ('5h', '7d', '用尽', '$23.45', '$17.54*'):
                self.assertNotIn(stale, out)
            del d['rate_limits']['seven_day']['resets_at']
            out = strip(sb.render(d))
            self.assertIn('7d 100% 用尽', out)
            self.assertNotIn('5h', out)

    def test_negative_numeric_fields_are_hidden(self):
        """非负字段收到负数时按缺失隐藏，不输出 -999、+-500、api -12s 或把负费用伪造成 $0.00。"""
        with Sandbox() as sb:
            d = sb.stdin(ctx=10, ctx_tok=-999, cost=-5.2, api_ms=-12000, cache='cold',
                         spend={'used_percentage': 40, 'used_usd': -1, 'limit_usd': 50, 'period': 'daily'})
            d['prompt_cache']['recache_tokens_if_cold'] = -500
            r = sb.render(d, raw=True)
            o = strip(r.stdout)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('ctx 10%', o)
            self.assertIn('今日 40%', o)
            for bad in ('-999', '$0.00', '+-500', 'api -12s', '$-1'):
                self.assertNotIn(bad, o, f'负数输入渲染出了 {bad!r}：{o!r}')

    def test_256_color_malformed_palette_and_edge_inputs(self):
        """256 色畸形色板（08;09;10 / 缺段 / 四段）、前导零 COLUMNS、负 hit_ratio、两位小数 t_hit、
        超大费用、缺 r_today 与缺 t_out 均不得报错、溢出或伪造值。"""
        with Sandbox() as sb:
            tc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp) if f.startswith('claude-sl-theme-'))
            with open(tc, 'w') as f:
                f.write('THEME=dracula/12/tint/on/v8\nP_NEU=08;09;10\nP_CTX=40;40;40;40\nT_NEU=250;250;250\nT_DIM=;\n')
            # 四段色值必须被拒收：只剩三段才能进 $((10#…))，否则两种色深都报算术错误
            for ct in ('truecolor', ''):
                r = sb.render(sb.stdin(), cols='080', env={'COLORTERM': ct}, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''),
                                 f'COLORTERM={ct!r}：四段色值 / 前导零 / COLUMNS=080 报错')
                self.assertIn('ctx 42%', strip(r.stdout))
            # 负 hit_ratio 隐藏；大额费用不溢出为负；t_hit=98.05 窄屏不误进位成 99%；缺 t_out 不留悬空 ↓
            d = sb.stdin('edge', cost=10 ** 17, cache=3000)
            d['prompt_cache']['hit_ratio'] = -0.055
            o = strip(sb.render(d))
            self.assertNotIn('hit', o)
            self.assertNotIn('$-', o)
            sb.write_tok('edge', **{'in': '30M'}, hit='98.05')
            o2 = strip(sb.render(sb.stdin('edge'), cols=40))
            self.assertIn('98%', o2)
            self.assertNotIn('99%', o2)
            self.assertNotIn('↓', o2)
            # 中转站缺 r_today 时不伪造 $0.00
            sb.write_tok('rnotoday', rcost='3.2100', rlimit='50.0000')
            o3 = strip(sb.render(sb.stdin('rnotoday'), env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
            self.assertIn('$3.21', o3)
            self.assertNotIn('$0.00', o3)

    def test_model_abbrev_edges_remaining_pct_and_nodrop_protection(self):
        """[ 在 - 前的模型名缩略不反向变长；-foo 不缩成空胶囊；remaining_percentage 回落生效；
        网关 spend_limit 优先于 CC Switch 日限额；风险态额度在窄屏下不被 drop。"""
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            o = strip(sb.render(sb.stdin(model='glm[1M]-flash', effort=''), cols=35))
            self.assertNotIn('[1M][1M]', o)
            r = sb.render(sb.stdin(model='-foo', effort=''), cols=25, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('-foo', strip(r.stdout))
            # remaining_percentage 回落
            d = sb.stdin()
            del d['context_window']['used_percentage']
            d['context_window']['remaining_percentage'] = 30
            self.assertIn('ctx 70%', strip(sb.render(d)))
            # spend_limit 优先于 CC Switch 日限额
            sb.write_tok('spwin', rsource='ccswitch', rcost='3.2100', rtoday='12.0000', rlimit='50.0000', splv='warn', spout='1h')
            d2 = sb.stdin('spwin', spend={'used_percentage': 60, 'used_usd': 30, 'limit_usd': 50, 'period': 'daily'})
            o2 = strip(sb.render(d2, cols=220, env={'ANTHROPIC_BASE_URL': 'https://gw.example'}))
            self.assertIn('今日 $30.00/$50.00', o2)
            self.assertNotIn('$12.00/$50.00', o2)
            # 风险态 7d 与 spend 在窄屏下不可丢（NODROP 生效）
            sb.write_tok('nd', q7lv='warn', q7out='3h')
            o3 = strip(sb.render(sb.stdin('nd', q5=40, q7=60), cols=55))
            self.assertIn('7d', o3, '风险态 7d 在窄屏被 drop 了')

    def test_invalid_session_id_does_not_select_another_sessions_cache(self):
        with Sandbox() as sb:
            sb.write_tok('123', hit='91.7')
            for sid in (123, '1\x0023'):
                out = strip(sb.render(sb.stdin(sid=sid, prompt_cache={'hit_ratio': 0.5}), cols=240))
                self.assertIn('进程 hit 50.0%', out)
                self.assertNotIn('91.7%', out)
            self.assertIn('hit 91.7%', strip(sb.render(sb.stdin(sid='123'), cols=240)))

    def test_empty_string_fields_do_not_shift(self):
        with Sandbox() as sb:
            d = sb.stdin(q5=58)
            d['model']['display_name'] = ''
            d['effort']['level'] = ''
            o = strip(sb.render(d))
            self.assertIn('ctx 42%', o)
            self.assertIn('5h 58%', o)

    def test_invalid_workspace_uses_cwd_and_ignores_malformed_labels(self):
        with Sandbox() as sb:
            os.mkdir(os.path.join(sb.dir, '123'))
            for current_dir in (123, '', 'bad\tpath'):
                with self.subTest(current_dir=current_dir):
                    d = sb.stdin(workspace={'current_dir': current_dir}, model={'bad-model': 1},
                                 effort=['bad-effort'])
                    r = subprocess.run(['bash', SCRIPT], input=json.dumps(d), cwd=sb.dir,
                                       capture_output=True, text=True,
                                       env=dict(sb.env, COLUMNS='240'), timeout=60)
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    out = strip(r.stdout)
                    self.assertIn(os.path.basename(sb.repo), out)
                    self.assertIn('ctx 42%', out)
                    self.assertNotIn('bad-model', out)
                    self.assertNotIn('bad-effort', out)

    def test_config_leading_zero(self):
        with Sandbox(conf_extra='safe_margin = 08') as sb:
            r = sb.render(sb.stdin(), 60, raw=True)
            self.assertEqual(r.stderr, '')
            self.assertLessEqual(width(r.stdout), 52)

    def test_absurd_numbers_do_not_reach_arithmetic(self):
        """COLUMNS 不是整数、expires_at 大到 jq 输出成 1e+300：进 $(( )) 会报错写 stderr，
        并丢掉那一整条命令（cache 段 / 整个降级）。"""
        with Sandbox() as sb:
            r = sb.render(sb.stdin(), '80x', raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('ctx 42%', strip(r.stdout))
            d = sb.stdin()
            d['prompt_cache'] = {'warm': True, 'caching_observed': True, 'ttl': '1h', 'expires_at': 1e300}
            r = sb.render(d, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotIn('cache', strip(r.stdout))
            # 整数写法（不是 1e+19）：jq 1.7 保留整数精度，原样打出 19 位剩余秒数，
            # 旧守卫只挡指数写法，[ -ge ] 直接报错；1.8 起改用指数写法，两种都不能出错
            for huge in (10 ** 19, 10 ** 20):
                d['prompt_cache'] = {'warm': True, 'caching_observed': True, 'ttl': '1h',
                                     'expires_at': huge}
                r = sb.render(d, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'expires_at={huge!r} 写了 stderr')
                self.assertNotIn('cache', strip(r.stdout), f'expires_at={huge!r} 显示了荒唐的倒计时')

    def test_config_last_line_without_newline(self):
        """很多编辑器不补文件末尾的换行；最后一行配置不能因此被丢掉。"""
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'w') as f:
                f.write('theme = dracula\ntruncate_length = 1')
            deep = os.path.join(sb.repo, 'a', 'b')
            os.makedirs(deep)
            o = strip(sb.render(sb.stdin(cwd=deep)))
            self.assertNotIn('a/b', o, '末行 truncate_length = 1 没生效')

    def test_non_utf8_multibyte_locales_render_like_the_c_locale(self):
        """GB2312、eucJP 这类 locale 下 bash 按双字节切源码里的中文，切剩的半个字符吃掉后面的引号：整个脚本
        语法错误，一行都不出。画面应与 C locale 相同。"""
        locales = multibyte_locales()
        if not locales:
            self.skipTest('这台机器没有非 UTF-8 的多字节 locale')
        with Sandbox() as sb:
            d = sb.stdin(q5=100, q7=82)
            want = sb.render(d, env={'LC_ALL': 'C', 'LANG': 'C'})
            self.assertIn('用尽', strip(want))
            for loc in locales:
                for env in ({'LC_ALL': loc, 'LANG': loc}, {'LC_ALL': '', 'LANG': loc}):
                    with self.subTest(env=env):
                        r = sb.render(d, raw=True, env=env)
                        self.assertEqual((r.returncode, r.stderr, r.stdout), (0, '', want))

    def test_c1_controls_stripped_in_c_locale(self):
        """C locale 下 [[:cntrl:]] 只认单字节，U+009B（UTF-8 终端里等同 CSI）的两个字节会漏过去；
        stdin 里的文本字段在 jq 里按 Unicode 剔除控制字符。"""
        with Sandbox() as sb:
            o = sb.render(sb.stdin(model='Opus\u009b31m5.5', effort='hi\u0085gh'), env={'LC_ALL': 'C'})
            self.assertNotIn('\u009b', o)
            self.assertNotIn('\u0085', o)
            self.assertIn('Opus31m5.5', strip(o))

    def test_c1_controls_stripped_from_git_and_path(self):
        """分支名来自 git 缓存、路径来自 $PWD，都没有 jq 的 \\p{Cc} 那一层：C locale 下
        [[:cntrl:]] 认不出 UTF-8 编码的 C1（U+009B 在会处理 C1 的终端里就是 CSI），
        恶意仓库的分支名 / 工作目录名可以注入控制序列。可打印的两字节字符不能被误删。"""
        c1 = 'br\u009bX\u0085'
        with Sandbox() as sb:
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/' + c1],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            # 路径走的是 $PWD：stdin 的 cwd 在 jq 里已被剔除，所以用一个带 C1 的进程工作目录、
            # stdin 不给 cwd，让 cd -P . 后的 $PWD 原样带进来（这正是「$PWD 没有 jq 这一层」）
            c1dir = os.path.join(sb.dir, 'q\u009bX\u0085')
            os.makedirs(c1dir)
            for loc in (LOCALE, 'C'):
                r = sb.render(sb.stdin(), raw=True, env={'LC_ALL': loc, 'LANG': loc})
                self.assertEqual((r.returncode, r.stderr), (0, ''), loc)
                for bad in ('\u009b', '\u0085'):
                    self.assertNotIn(bad, r.stdout, f'{loc}：分支名里的 {bad!r} 漏进了输出')
                self.assertIn('brX', strip(r.stdout))
                d = sb.stdin()
                del d['cwd']                      # sb.stdin 会把空 cwd 换回默认；删掉才让 $PWD 说话
                r = subprocess.run(['bash', SCRIPT], input=json.dumps(d),
                                   capture_output=True, text=True, cwd=c1dir,
                                   env=dict(sb.env, COLUMNS='220', LC_ALL=loc, LANG=loc),
                                   timeout=60)
                self.assertEqual((r.returncode, r.stderr), (0, ''), loc)
                for bad in ('\u009b', '\u0085'):
                    self.assertNotIn(bad, r.stdout, f'{loc}：路径里的 {bad!r} 漏进了输出')
                self.assertIn('qX', strip(r.stdout))
            # é = \xc3\xa9、U+00A0 = \xc2\xa0：不在 C1 范围，必须保留
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/caf\u00e9\u00a0x'],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            for loc in (LOCALE, 'C'):
                o = sb.render(sb.stdin(), env={'LC_ALL': loc, 'LANG': loc})
                self.assertIn('caf\u00e9\u00a0x', strip(o), f'{loc}：合法两字节字符被误删')

    def test_c0_and_c1_controls_stripped_from_git_status(self):
        """git 状态旗标从 git 缓存读入（没有 jq 那一层）：第 3 段含 C0（ESC）与 UTF-8 C1
        （\\xc2\\x9b）时，[[:cntrl:]] 与 UTF-8 C1 清理两道都要生效。用无色模式避开渲染自身的
        SGR，输出里只要有 ESC 就来自缓存。"""
        with Sandbox() as sb:
            names = [f for f in os.listdir(sb.tmp) if f.startswith('claude-sl-git-')]
            self.assertEqual(len(names), 1, names)
            gc = os.path.join(sb.tmp, names[0])
            with open(gc, 'wb') as f:
                f.write(sb.repo.encode() + b'\tmain\t'
                        + b'\x1b]0;x\x07\x1b[2J\xc2\x9b' + b'\t' + str(sb.now).encode() + b'\n')
            r = sb.render(sb.stdin(), raw=True,
                          env={'LC_ALL': 'C', 'LANG': 'C', 'TERM': 'dumb', 'COLORTERM': ''})
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotIn('\x1b', r.stdout, 'git 状态旗标里的 C0 控制字符漏进了输出')
            self.assertNotIn('\u009b', r.stdout, 'git 状态旗标里的 UTF-8 C1 漏进了输出')
            self.assertIn('ctx 42%', strip(r.stdout))

    def test_c1_strip_repeats_until_no_new_sequence_forms(self):
        """\\xc2 \\xc2\\x80 \\x9b：删掉中间那一对之后，剩下的 \\xc2 与 \\x9b 又拼出一个 C1（CSI）。
        只删一轮会把它留在输出里。分支名可以是任意字节，按字节比对。"""
        with Sandbox() as sb:
            subprocess.run([b'git', b'symbolic-ref', b'HEAD', b'refs/heads/b\xc2\xc2\x80\x9bz'],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            for loc in (LOCALE, 'C'):
                r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin()).encode(),
                                   capture_output=True, timeout=60,
                                   env=dict(sb.env, COLUMNS='220', LC_ALL=loc, LANG=loc))
                self.assertEqual((r.returncode, r.stderr), (0, b''), loc)
                self.assertNotIn(b'\xc2\x9b', r.stdout, f'{loc}：删一轮后拼出的 CSI 漏进了输出')
                self.assertNotIn(b'\xc2\x80', r.stdout, loc)
                self.assertIn(b'bz', r.stdout, loc)

    def test_cwd_option_like_and_cdpath_do_not_reach_output(self):
        """cd 的目录参数是不可信输入："--help" 会被当成选项打印帮助（多行），CDPATH 命中时
        cd 会把新路径打印到 stdout——两者都会混进状态栏。选项要用 -- 挡住、stdout 要屏蔽。"""
        with Sandbox() as sb:
            r = sb.render(sb.stdin(cwd='--help'), cols=120, raw=True)
            self.assertEqual(r.stderr, '')
            self.assertNotIn('\n', r.stdout, f'"--help" 目录把帮助文字带进了输出：{r.stdout!r}')
            self.assertNotIn('cd:', r.stdout)
            self.assertIn('ctx 42%', strip(r.stdout))
            # CDPATH 命中：cd 会把解析出的绝对路径打印出来，开头多一行
            base = os.path.realpath(os.path.join(sb.dir, 'cdpath'))
            other = os.path.join(base, 'proj')
            os.makedirs(other)
            r = sb.render(sb.stdin(cwd='proj'), cols=120, raw=True, env={'CDPATH': base})
            self.assertEqual(r.stderr, '')
            self.assertNotIn('\n', r.stdout, f'CDPATH 的路径打印混进了输出：{r.stdout!r}')
            self.assertNotIn(other, r.stdout, 'CDPATH 解析出的绝对路径出现在输出里')
            self.assertIn('ctx 42%', strip(r.stdout))

    def test_relative_cwd_that_looks_like_an_option(self):
        """stdin 的目录字段也可以给相对路径："-P" / "-x" 会被 cd 当成选项（"-P" 单独一个时
        cd 会回落到家目录）。-- 之后必须真的进那个目录，显示 …/w/-P、…/w/-x。"""
        with Sandbox() as sb:
            w = os.path.join(sb.dir, 'w')
            for name in ('-P', '-x'):
                os.makedirs(os.path.join(w, name))
            for name in ('-P', '-x'):
                r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin(cwd=name)), cwd=w,
                                   capture_output=True, text=True,
                                   env=dict(sb.env, COLUMNS='220'), timeout=60)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), name)
                self.assertIn('/w/' + name, o, f'{name}：相对目录被当成选项，cd 进了别的目录')
                self.assertNotIn('~', o, f'{name}：cd 回落到家目录')

    def test_tab_in_repo_root_does_not_shift_git_fields(self):
        """仓库目录名含 tab 时，git_data 把 root 原样拼进 tab 分隔的三段，分支段会变成路径后半截
        （同步回退与缓存两条路径都错）。root 含 tab / 换行时不能参与拼装，分支必须照常显示。"""
        with Sandbox() as sb:
            repo = os.path.join(sb.dir, 'de\tmo')
            os.makedirs(repo)
            subprocess.run(['git', 'init', '-q', '.'], cwd=repo, check=True, timeout=60, env=sb.env)
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/tab-branch'], cwd=repo,
                           check=True, timeout=60, env=sb.env)
            d = sb.stdin()
            del d['cwd']          # 让进程 cwd（带 tab 的仓库）说话
            for phase in ('同步回退', '缓存'):
                if phase == '缓存':
                    sb.refresh(repo)
                r = subprocess.run(['bash', SCRIPT], input=json.dumps(d), cwd=repo,
                                   capture_output=True, text=True,
                                   env=dict(sb.env, COLUMNS='220'), timeout=60)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), phase)
                br = o.split(' ')[1].split('')[0].split(' ')[0]
                self.assertEqual(br, 'tab-branch', f'{phase}：仓库根里的 tab 挤掉了分支字段（显示成 {br!r}）')
                self.assertNotIn('\t', r.stdout, f'{phase}：tab 漏进了输出')

    def test_newline_in_repo_root_does_not_shift_git_fields(self):
        """仓库目录名含换行时，git_data 的 tab 分隔三段同样会被读歪：root 含 tab 和换行都要
        记成 "-"。同步回退与缓存两条路径都断言分支正确（只处理 tab 时这里会失败）。"""
        with Sandbox() as sb:
            repo = os.path.join(sb.dir, 'de\nmo')
            os.makedirs(repo)
            subprocess.run(['git', 'init', '-q', '.'], cwd=repo, check=True, timeout=60, env=sb.env)
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/nl-branch'], cwd=repo,
                           check=True, timeout=60, env=sb.env)
            d = sb.stdin()
            del d['cwd']          # 让进程 cwd（带换行的仓库）说话
            for phase in ('同步回退', '缓存'):
                if phase == '缓存':
                    sb.refresh(repo)
                r = subprocess.run(['bash', SCRIPT], input=json.dumps(d), cwd=repo,
                                   capture_output=True, text=True,
                                   env=dict(sb.env, COLUMNS='220'), timeout=60)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), phase)
                br = o.split(' ')[1].split('')[0].split(' ')[0]
                self.assertEqual(br, 'nl-branch', f'{phase}：仓库根里的换行挤掉了分支字段（显示成 {br!r}）')
                self.assertNotIn('\n', r.stdout, f'{phase}：换行漏进了输出')

    def test_control_chars_in_stdin_cwd_fall_back_to_process_cwd(self):
        """stdin 的目录字段含 tab / 换行时，jq 会把它们换成空格：拿改写后的路径去 cd，遇到同名
        空格目录就显示隔壁仓库的分支。这种字段必须当作没有，回落到进程 cwd。"""
        with Sandbox() as sb:
            w = os.path.join(sb.dir, 'w')
            os.makedirs(w)
            tabd = os.path.join(w, 'my\tproj')
            spaced = os.path.join(w, 'my proj')
            for d, br in ((tabd, 'tab-branch'), (spaced, 'space-branch')):
                os.makedirs(d)
                subprocess.run(['git', 'init', '-q', '.'], cwd=d, check=True, timeout=60, env=sb.env)
                subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/' + br], cwd=d,
                               check=True, timeout=60, env=sb.env)
                sb.refresh(d)
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin(cwd=tabd)), cwd=w,
                               capture_output=True, text=True,
                               env=dict(sb.env, COLUMNS='220'), timeout=60)
            o = strip(r.stdout)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotIn('space-branch', o, '带 tab 的 stdin cwd 被改写成空格目录，显示了隔壁仓库的分支')
            self.assertNotIn('my proj', o, '带 tab 的 stdin cwd 被改写成同名空格目录')
            self.assertIn('/w', o, '没有回落到进程 cwd')
            self.assertNotIn('\t', r.stdout)

    def test_esc_in_stdin_cwd_falls_back_to_process_cwd(self):
        """dirfield 的 \\p{Cc} 不能只认 tab / 换行：ESC（以及其它 C0）同样会在下面的 map 里
        被删掉，"my\\x1bproj" 会变成隔壁 "myproj" 的路径，显示别家仓库的分支。"""
        with Sandbox() as sb:
            w = os.path.join(sb.dir, 'w')
            os.makedirs(w)
            escd = os.path.join(w, 'my\x1bproj')
            plain = os.path.join(w, 'myproj')
            for d, br in ((escd, 'esc-branch'), (plain, 'other-branch')):
                os.makedirs(d)
                subprocess.run(['git', 'init', '-q', '.'], cwd=d, check=True, timeout=60, env=sb.env)
                subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/' + br], cwd=d,
                               check=True, timeout=60, env=sb.env)
                sb.refresh(d)
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin(cwd=escd)), cwd=w,
                               capture_output=True, text=True,
                               env=dict(sb.env, COLUMNS='220'), timeout=60)
            o = strip(r.stdout)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotIn('other-branch', o, '带 ESC 的 stdin cwd 被删成隔壁仓库的路径，显示了别家分支')
            self.assertIn('/w', o, '没有回落到进程 cwd')

    def test_home_with_trailing_slash_is_abbreviated(self):
        """HOME 带尾斜杠时 "$HOME"/* 变成 "…//*"，家目录下的路径永远匹配不上——比较前要
        去掉尾斜杠（只动局部副本）。HOME=/ 去斜杠后为空，不能把所有绝对路径都缩成 ~。"""
        with Sandbox() as sb:
            home = os.path.join(sb.dir, 'home')
            sub = os.path.join(home, 'sub')
            os.makedirs(sub)
            for h in (home + '/', home + '///'):
                o = strip(sb.render(sb.stdin(cwd=sub), env={'HOME': h}))
                self.assertIn('~/sub', o, f'HOME={h!r} 时家目录没有缩成 ~')
                self.assertNotIn(home, o)
            o = strip(sb.render(sb.stdin(cwd='/usr/lib'), env={'HOME': '/'}))
            self.assertIn('/usr/lib', o)
            self.assertNotIn('~', o, 'HOME=/ 被当成空以外的语义，绝对路径被缩成了 ~')

    def test_truncate_length_zero_keeps_full_directory(self):
        """truncate_length = 0 是「不截断」：不能因为「取末 0 段」把目录项整个弄没。"""
        with Sandbox(conf_extra='truncate_length = 0') as sb:
            d = os.path.join(sb.dir, 'aa', 'bb')
            os.makedirs(d)
            o = strip(sb.render(sb.stdin(cwd=d)))
            self.assertIn('aa/bb', o, 'truncate_length = 0 时目录项消失了')

    def test_old_palette_missing_t_crit_and_l_q7_falls_back(self):
        """旧版色板缓存缺后加的 T_CRIT / L_Q7：回退到 T_BAD / L_QUOTA，不能拼出 "38;m"
        这种缺颜色值的非法 SGR（iTerm 会连带丢掉那一格的底色）。"""
        with Sandbox(style='tokyo-glass') as sb:
            tc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp)
                      if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
            with open(tc) as f:
                first = f.readline().rstrip('\n')
            th = sb.theme()
            self.assertNotEqual(th['T_CRIT'], th['T_BAD'], '风格表变了：这条用例需要可区分的两级红')
            with open(tc, 'w') as f:
                f.write(first + '\n')
                for k, v in th.items():
                    if k not in ('THEME', 'T_CRIT', 'L_Q7'):
                        f.write(f'{k}={v}\n')
            r = sb.render(sb.stdin('oldpal', q5=95, q7=90), raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotRegex(r.stdout, r'\x1b\[[0-9;]*;m', '缺键回退后拼出了非法 SGR')
            self.assertEqual(color_of(r.stdout, '95%'), th['T_BAD'], 'T_CRIT 没有回退到 T_BAD')

    @staticmethod
    def sgr_valid(params):
        """SGR 参数串是否合法：38 / 48 后面必须跟 2;R;G;B 或 5;N，其余是 0..107 的单个数字（或空）。"""
        t, i = params.split(';'), 0
        while i < len(t):
            if t[i] in ('38', '48'):
                if t[i + 1:i + 2] == ['2'] and len(t) >= i + 5 and all(x.isdigit() and int(x) < 256 for x in t[i + 2:i + 5]):
                    i += 5
                elif t[i + 1:i + 2] == ['5'] and len(t) >= i + 3 and t[i + 2].isdigit() and int(t[i + 2]) < 256:
                    i += 3
                else:
                    return False
            elif t[i] == '' or (t[i].isdigit() and int(t[i]) <= 107):
                i += 1
            else:
                return False
        return True

    def test_palette_missing_a_rendered_key_is_not_used(self):
        """色板首行与 P_CTX 都合法、但缺别的键（写了一半 / 手工改过）：缺的那个颜色会拼出 ESC[22;38;m、
        ESC[38;m、ESC[48;m 这类非法 SGR。渲染要用到的键缺一个就整份不用（整行无色，等后台重算），
        --facts 的 palette_usable 同口径（doctor 靠它判断能不能上色）。有同层级回退的键缺了照常上色。"""
        fallback = {'P_GIT', 'P_MODEL', 'P_Q5', 'P_Q7', 'P_USD', 'P_TAIL', 'T_MODEL', 'T_TER', 'T_CRIT', 'L_Q7'}
        with Sandbox() as sb:
            tc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp)
                      if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
            with open(tc) as f:
                first = f.readline().rstrip('\n')
            th = sb.theme()
            keys = [k for k in th if k[:2] in ('P_', 'T_', 'L_')]
            self.assertLess(fallback, set(keys), '色板的键变了：这条用例的回退名单要跟着改')
            # 每种角色、每个胶囊都出现：PRI ctx、CRIT 5h、WARN out、BAD 7d / cache、ACC 费用、尾段
            sb.write_tok('pal', **{'in': '30.1M'}, out='290k', hit='97.4', q5lv='warn', q5out='36m')
            d = sb.stdin('pal', q5=95, q7=85, cache='cold')
            # 每个键都要经 sgr() 改写成当前色深的片段：漏改的键会把原始「R;G;B」拼进序列（如 ESC[48;98;114;164m）
            for extra in ({}, {'COLORTERM': ''}):
                o = sb.render(d, 400, env=extra)
                self.assertIn('\x1b[', o)
                for params in re.findall(r'\x1b\[([0-9;]*)m', o):
                    self.assertTrue(self.sgr_valid(params), f'非法 SGR ESC[{params}m（{extra}）')
            for k in keys:
                with self.subTest(missing=k):
                    with open(tc, 'w') as f:
                        f.write(first + '\n' + ''.join(f'{n}={v}\n' for n, v in th.items()
                                                       if n not in ('THEME', k)))
                    r = sb.render(d, 400, raw=True)
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    self.assertNotRegex(r.stdout, r'\x1b\[[0-9;]*;m', f'缺 {k} 时拼出了非法 SGR')
                    usable = facts(sb)[0]['palette_usable']
                    if k in fallback:
                        self.assertIn('38;2;', r.stdout, f'{k} 有同层级回退，缺它不该整行无色')
                        self.assertEqual(usable, '1')
                    else:
                        self.assertNotIn('\x1b', r.stdout, f'缺 {k} 的色板仍被用来上色')
                        self.assertEqual(usable, '0', f'缺 {k}：--facts 仍说色板可用')
                    self.assertIn('ctx 42%', strip(r.stdout))

    def test_absurd_reset_times_and_token_counts_are_hidden(self):
        """离谱数值（12-10 用户裁定）：resets_at 是 1e19 / 1e300 时倒计时显示成
        「↺115740740719943d15h」「↺1.1574074074074075e+295d15h」——超过一年就隐藏倒计时（与 cache
        倒计时的一年上限同口径），百分比照常；token 数四舍五入后超出最大单位 B 能写的范围
        （≥ 1000B）时隐藏该读数，不输出「1e+291B」。"""
        year = 31536000
        with Sandbox() as sb:
            frozen = {'BASH_ENV': frozen_now(sb)}
            for ra, shown in ((1e19, ''), (1e300, ''), (10 ** 19, ''), (sb.now + year + 1, ''),
                              (sb.now + year, '↺365d0h'), (sb.now + 3600, '↺1h00m')):
                d = sb.stdin('abs', q5=60, q7=62)
                d['rate_limits']['five_hour']['resets_at'] = d['rate_limits']['seven_day']['resets_at'] = ra
                r = sb.render(d, 400, env=frozen, raw=True)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'resets_at={ra!r}')
                if shown:
                    self.assertIn(f'5h 60% {shown}', o)
                    self.assertIn(f'7d 62% {shown}', o)
                else:
                    self.assertNotIn('↺', o, f'resets_at={ra!r} 显示了离谱的倒计时')
                    self.assertIn('5h 60%', o, '倒计时隐藏时百分比要照常显示')
                    self.assertIn('7d 62%', o)
            for n, want in ((999_949_999_999, '999.9B'), (999_950_000_000, ''), (10 ** 12, ''),
                            (10 ** 19, ''), (1e300, '')):
                r = sb.render(sb.stdin(ctx_tok=n, cache='cold'), 400, raw=True)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'token={n!r}')
                if want:
                    self.assertIn(f'ctx 42% {want}', o)
                    self.assertIn(f'cache cold +{want}', o)
                else:
                    self.assertIn('ctx 42%', o, f'token={n!r} 显示了离谱的 token 数')
                    self.assertIn('cache cold', o, f'token={n!r} 显示了离谱的重写 token 数')

    def test_absurd_api_duration_and_money_are_hidden(self):
        """离谱数值（12-10 主会话延伸裁定）：api 时长超过一年不显示（1e300 毫秒曾打出「api 1.157e+292d15h」）；
        金额一百万美元以上视为不可信、隐藏该项（1e300 曾打出 301 位数字），其余项照常显示
        （本轮花费例外：费用隐藏时它跟着隐藏，12-11 用户裁定），限额写法的金额不可信时退回百分比，不拼出「今日 /$5.00」。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        year_ms = 31536000 * 1000
        with Sandbox() as sb:
            for ms, shown in ((year_ms, 'api 365d0h'), (year_ms + 1000, ''), (10 ** 19, ''), (1e300, '')):
                r = sb.render(sb.stdin(api_ms=ms), 400, raw=True)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'api_ms={ms!r}')
                self.assertIn('ctx 42%', o)
                if shown:
                    self.assertIn(shown, o)
                else:
                    self.assertNotIn('api', o, f'api_ms={ms!r} 显示了离谱的 api 时长')
                    self.assertIn('$17.54', o, 'api 隐藏不能带走别的项')

            def only_sane(o, what):
                self.assertNotRegex(o, r'\d{8,}|e\+', f'{what}：输出里有离谱的数字｜{o}')

            sb.write_tok('mo1', turn='2.4000')
            for cost, shown in ((999999.994, '$999999.99'), (999999.996, ''), (10 ** 6, ''), (1e300, '')):
                for cols in (400, 80):
                    r = sb.render(sb.stdin('mo1', cost=cost), cols, raw=True)
                    o = strip(r.stdout)
                    self.assertEqual((r.returncode, r.stderr), (0, ''), f'cost={cost!r}')
                    only_sane(o, f'cost={cost!r}')
                    self.assertIn('ctx 42%', o)
                    if shown:
                        self.assertIn(f'{shown} +$2.40', o)
                    else:
                        self.assertNotIn('$', o, f'cost={cost!r}：费用没有隐藏，或本轮花费单独留下｜{o}')
                        if cols == 400:
                            self.assertIn('api 52m', o, '费用隐藏不能带走别的项')
                # 中转站里没有缓存的费用时回落到 stdin 的费用、写法带「*」：金额隐藏时不能剩下孤零零的「*」
                o = strip(sb.render(sb.stdin('mo9', cost=cost), 400, env=relay))
                self.assertEqual('*' in o, bool(shown), f'cost={cost!r}｜{o}')
            # 中转站：会话费用 / 今日 / 日限额各自不可信时隐藏该项，其余照常
            for rc, rt, rl, want, gone in (
                    ('1e300', '23.40', '5000', ('$23.40/$5000.00',), '$1e'),   # 费用没了，本轮花费跟着隐藏，其余照常
                    ('5', '1e300', '5000', ('$5.00 +$1.84',), '/$'),
                    ('5', '23.40', '1e300', ('$5.00 +$1.84', '$23.40'), '/$'),     # 限额不可信：退回只显示今日
                    ('999999.99', '23.40', '5000', ('$999999.99 +$1.84', '$23.40/$5000.00'), None)):
                sb.write_tok('mo2', rcost=rc, rtoday=rt, rlimit=rl, turn='1.8400')
                o = strip(sb.render(sb.stdin('mo2'), 400, env=relay))
                only_sane(o, f'relay {rc} {rt} {rl}')
                self.assertEqual('+$1.84' in o, rc != '1e300', f'relay {rc}：本轮花费随会话费用隐藏｜{o}')
                for w in want:
                    self.assertIn(w, o, f'relay {rc} {rt} {rl}')
                if gone:
                    self.assertNotIn(gone, o, f'relay {rc} {rt} {rl}')
            # 网关花费限额：已用 / 限额任一不可信，退回百分比
            for used, limit, want in ((2000, 5000, '本周 $2000.00/$5000.00'), (1e300, 5000, '本周 40%'),
                                      (5, 1e300, '本周 40%'), (10 ** 6, 5000, '本周 40%')):
                sp = {'used_percentage': 40, 'used_usd': used, 'limit_usd': limit, 'period': 'weekly'}
                o = strip(sb.render(sb.stdin('mo3', spend=sp), 400, env=relay))
                only_sane(o, f'spend {used} {limit}')
                self.assertIn(want, o)

    def test_turn_hidden_with_absurd_cost_or_own_value(self):
        """本轮花费的离谱口径（12-11 用户裁定沿用到 12-16 的本轮花费）：会话费用因 ≥100 万美元被隐藏时它跟着隐藏
        （订阅与中转站），其余项不受影响；自身整数部分 ≥7 位或写法不对也隐藏，四舍五入后是 $0.00 同样隐藏。"""
        relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
        with Sandbox() as sb:
            sb.write_tok('r1', turn='2.4000')
            o = strip(sb.render(sb.stdin('r1', cost=2000000), 400))
            self.assertNotIn('+$', o)
            self.assertIn('api 52m', o)
            sb.write_tok('r2', rcost='1234567.5', rtoday='12.50', rlimit='50', turn='2.4000')
            o = strip(sb.render(sb.stdin('r2'), 400, env=relay))
            self.assertNotIn('+$', o)
            self.assertIn('$12.50/$50.00', o)
            for turn, shown in (('999999.9', '+$999999.90'), ('1000000', ''), ('1e300', ''), ('9' * 40, ''),
                                ('1.2.3', ''), ('-1.5', ''), ('0', ''), ('0.0000', ''), ('0.0049', ''),
                                ('0.0050', '+$0.01'), ('0.0149', '+$0.01'), ('12.3456', '+$12.35')):
                sb.write_tok('r3', rcost='5', turn=turn)
                o = strip(sb.render(sb.stdin('r3'), 400, env=relay))
                self.assertEqual('+$' in o, bool(shown), f'中转站 turn={turn}｜{o}')
                self.assertIn(shown, o)
                self.assertIn('$5.00', o)
                sb.write_tok('r4', turn=turn)
                o = strip(sb.render(sb.stdin('r4', cost=5), 400))
                self.assertEqual('+$' in o, bool(shown), f'订阅 turn={turn}｜{o}')
                self.assertIn(shown, o)
                self.assertIn('$5.00', o)

    def plant_branch(self, sb, branch):
        """直接改写 git 缓存里的分支名（渲染只读缓存）：不必为每个名字跑一遍 git 与后台刷新。"""
        gc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp) if f.startswith('claude-sl-git-'))
        with open(gc, 'w') as f:
            f.write(f'{sb.repo}\t{branch}\t-\t{sb.now}\n')

    def test_c_locale_truncation_keeps_whole_utf8_characters(self):
        """LC_ALL=C 下 ${branch:0:20}、${m1:0:1} 按字节截，会切在多字节字符中间，输出里出现非法
        UTF-8（12-10 用户裁定）：截断后去掉末尾不完整的序列，模型首字取完整的第一个字符。
        UTF-8 locale 下截断本来就落在字符边界，结果不变。"""
        def render(sb, d, loc):
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(d).encode(), capture_output=True,
                               env=dict(sb.env, COLUMNS='50', LC_ALL=loc, LANG=loc), timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, b''))
            try:
                return strip(r.stdout.decode('utf-8'))
            except UnicodeDecodeError as e:
                self.fail(f'LC_ALL={loc}：输出不是合法 UTF-8（{e}）：{r.stdout!r}')

        with Sandbox() as sb:
            self.plant_branch(sb, '功能分支测试用的很长的名字啊啊啊啊')
            d = sb.stdin(model='智谱 GLM-5')
            o = render(sb, d, 'C')
            self.assertIn(' 功能分支测试…', o, '前 20 字节 = 6 个整字 + 半个字，半个要去掉')
            self.assertIn('智GLM-5', o, '模型首字要是完整的一个字符')
            u = render(sb, d, LOCALE)
            self.assertIn(' 功能分支测试用的很长…', u, 'UTF-8 locale 的截断结果变了')
            self.assertIn('智GLM-5', u)
            # 截断点落在二 / 三 / 四字节字符的每一个中间位置；首字是二 / 四字节字符
            for pad, ch in ((19, 'é'), (19, '中'), (18, '中'), (19, '😀'), (18, '😀'), (17, '😀')):
                with self.subTest(pad=pad, ch=ch):
                    self.plant_branch(sb, 'a' * pad + ch * 10)
                    self.assertIn(' ' + 'a' * pad + '…', render(sb, sb.stdin(), 'C'))
            self.plant_branch(sb, 'a' * 16 + '😀' * 10)
            self.assertIn(' ' + 'a' * 16 + '😀…', render(sb, sb.stdin(), 'C'), '完整的字符不该被去掉')
            for first in ('é', '😀'):
                with self.subTest(first=first):
                    self.assertIn(f'{first}GLM-5', render(sb, sb.stdin(model=f'{first}x GLM-5'), 'C'))

    def test_empty_home_does_not_turn_absolute_paths_into_home_paths(self):
        """HOME 为空时 "$HOME"/* 就是 /*：/usr/lib 会被显示成 ~/usr/lib。"""
        with Sandbox() as sb:
            r = sb.render(sb.stdin(cwd='/usr/lib'), raw=True, env={'HOME': ''})
            o = strip(r.stdout)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('/usr/lib', o)
            self.assertNotIn('~', o)

    def test_config_with_crlf_and_bom(self):
        """Windows 编辑器存的配置：CRLF 行尾不能让 step 行被判非法，开头的 BOM 不能让首个键变成未知键。"""
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'wb') as f:
                f.write('\ufefftheme = nord\r\nstep = drop api\r\nstep = drop msgs\r\n'.encode())
            got = facts(sb)[0]
        self.assertEqual((got['theme'], got['conf_unknown'], got['conf_bad']), ('nord', '', ''))

    def test_ascii_caps_have_background(self):
        with Sandbox(conf_extra='glyphs = ascii') as sb:
            o = sb.render(sb.stdin())
            self.assertRegex(o, r'^\x1b\[48;2;[\d;]+m \x1b\[48;')
            self.assertNotIn('', o)

    def test_no_color_and_256_color(self):
        with Sandbox() as sb:
            o = sb.render(sb.stdin(), env={'TERM': 'dumb', 'COLORTERM': ''})
            self.assertNotIn('\x1b', o)
            # 无色时端帽换成空格：私用区胶囊字形在无色终端里没有意义
            self.assertNotIn('', o, '无色模式仍画了左端帽字形')
            self.assertNotIn('', o, '无色模式仍画了右端帽字形')
            self.assertTrue(o.startswith(' ') and o.endswith(' '), '无色模式的端帽不是空格')
            o = sb.render(sb.stdin(), env={'COLORTERM': ''})
            self.assertTrue(re.search(r'[34]8;5;\d+m', o))
            self.assertNotIn('8;2;', o)
            self.assertNotRegex(o, r'\x1b\[[0-9;]*;m', '出现了缺颜色值的非法 SGR')
            # 每个 256 色索引都得是色板里某个颜色按 xterm 色块（六档 0/95/135/175/215/255，
            # 不等距）与 24 级灰阶取最近的结果；X_<键> 是色板生成时复核过的备用色号，直接用
            want = {x256(*map(int, v.split(';'))) for v in sb.theme().values()
                    if re.fullmatch(r'\d+;\d+;\d+', v)}
            want |= {int(v) for k, v in sb.theme().items() if k.startswith('X_')}
            got = {int(n) for n in re.findall(r'[34]8;5;(\d+)', o)}
            self.assertLessEqual(got, want, '256 色换算不是按 xterm 色块与灰阶取最近')

    def test_256_color_x_override_and_malformed_values(self):
        """色板生成时已复核过 256 色量化后的对比度：X_<键> 是给 CDEPTH=5 的备用色号。
        越界 / 非数字 / 多段 / 空的一律忽略、回落正常量化且 stderr 为空；真彩完全忽略 X_。"""
        with Sandbox() as sb:
            tc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp)
                      if f.startswith('claude-sl-theme-'))
            with open(tc) as f:
                base = [l for l in f.read().split('\n') if not l.startswith('X_L_CTX=')]
            ctx = next(l.split('=', 1)[1] for l in base if l.startswith('L_CTX='))
            fallback = x256(*map(int, ctx.split(';')))

            def set_override(value):
                with open(tc, 'w') as f:
                    f.write('\n'.join(base + [f'X_L_CTX={value}']) + '\n')

            # 16 与 255 是合法边界（检查改成 -ge 17 / -le 254 时要失败）
            for value, want in (('123', 123), ('00123', 123), ('16', 16), ('255', 255)):
                set_override(value)
                r = sb.render(sb.stdin(), env={'COLORTERM': ''}, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'X_L_CTX={value!r} 报错')
                self.assertIn(f'38;5;{want}mctx', r.stdout,
                              f'X_L_CTX={value!r} 的色号没有被采用')
                self.assertTrue(re.search(r'[34]8;5;\d+m', r.stdout))
                self.assertNotIn('38;2;', r.stdout)

            # 真彩完全忽略 X_：仍输出 24 位色
            r = sb.render(sb.stdin(), env={'COLORTERM': 'truecolor'}, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('38;2;', r.stdout)
            self.assertNotIn('38;5;123', r.stdout, '真彩模式用了 256 色备用色号')

            for value in ('300', '15', 'abc', '1;2', '', '000300'):
                set_override(value)
                r = sb.render(sb.stdin(), env={'COLORTERM': ''}, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), f'X_L_CTX={value!r} 报错')
                self.assertNotIn('38;5;123', r.stdout, f'X_L_CTX={value!r} 非法值仍被采用')
                self.assertIn(f'38;5;{fallback}', r.stdout,
                              f'X_L_CTX={value!r} 被丢弃后没有回落正常量化')
                self.assertNotRegex(r.stdout, r'\x1b\[[0-9;]*;m', '出现了缺颜色值的非法 SGR')

    def test_long_paths_and_key_collisions(self):
        with Sandbox() as sb:
            lp = os.path.join(sb.repo, 'L' * 120, 'M' * 120, 'N' * 60)
            os.makedirs(lp)
            sb.refresh(lp)
            self.assertTrue(any(f.startswith('claude-sl-git-h') for f in os.listdir(sb.tmp)),
                            '超长路径的 git 缓存没写进去')
            for p in ('x/y_z', 'x_y/z'):
                os.makedirs(os.path.join(sb.dir, p))
            subprocess.run(['git', 'init', '-q', '.'], cwd=os.path.join(sb.dir, 'x/y_z'), check=True,
                           timeout=60, env=sb.env)
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/feat-collide'],
                           cwd=os.path.join(sb.dir, 'x/y_z'), check=True, timeout=60, env=sb.env)
            sb.refresh(os.path.join(sb.dir, 'x/y_z'))
            sb.refresh(os.path.join(sb.dir, 'x_y/z'))
            self.assertIn('feat-collide', strip(sb.render(sb.stdin(cwd=os.path.join(sb.dir, 'x/y_z')))))
            self.assertNotIn('feat-collide', strip(sb.render(sb.stdin(cwd=os.path.join(sb.dir, 'x_y/z')))))

    def test_two_byte_scripts_are_one_column(self):
        """西里尔 / 希腊 / 带重音的拉丁字母是 UTF-8 双字节、显示占 1 列：宽度模型不能按字节多算，
        否则刚好放得下的一行会被白白降级。"""
        with Sandbox() as sb:
            outs = []
            for name in ('Dokumenty_proekta', 'Документы_проекта'):
                d = os.path.join(sb.repo, name)
                os.makedirs(d)
                sb.refresh(d)
                st = sb.stdin(cwd=d, q5=60)
                full = width(sb.render(st, 400))
                outs.append((full, width(sb.render(st, full + SAFE))))
        self.assertEqual(outs[0], outs[1], '同长度的西里尔目录名被按更宽处理')
        self.assertEqual(outs[1][0], outs[1][1], '刚好放得下时不应降级')

    def test_four_byte_emoji_are_two_columns_each(self):
        """4 字节 UTF-8（emoji）每个占 2 列；多个字符不能因 /2 取整算宽，否则刚好放得下也会降级。"""
        with Sandbox() as sb:
            d = os.path.join(sb.repo, 'a😀😀')
            os.makedirs(d)
            sb.refresh(d)
            st = sb.stdin(cwd=d, q5=60)
            full = width(sb.render(st, 400))
            self.assertEqual(width(sb.render(st, full + SAFE)), full,
                             'emoji 目录名让刚好放得下的行降级了')

    def test_cjk_branch_truncated_by_display_width(self):
        with Sandbox() as sb:
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/功能/超长中文分支名称测试显示宽度截断'],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            o = strip(sb.render(sb.stdin(), 80))
            br = o.split(' ')[1].split('')[0].split(' ')[0]
            self.assertTrue(br.endswith('…'))
            self.assertLessEqual(width(br), 21)

    def test_long_ascii_branch_truncated_to_20_columns(self):
        """超长分支名缩到 20 列 + …（与「从全名逐字去尾」结果相同，但不按全名长度逐字量宽）。"""
        with Sandbox() as sb:
            name = 'feature/' + 'x' * 101
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/' + name], cwd=sb.repo, check=True,
                           timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            o = strip(sb.render(sb.stdin(), 80))
            self.assertIn(' ' + name[:20] + '…', o)
            self.assertIn(name, strip(sb.render(sb.stdin(), 400)), '宽屏应显示全名')

class Semantics(unittest.TestCase):
    def test_git_cache_key_survives_case_insensitive_fs(self):
        """只差大小写的两个仓库目录（区分大小写的卷上可以并存），缓存键在不区分大小写的缓存根上
        也必须不同：此前 …_dFoo 与 …_dfoo 是同一个文件，5 秒内会显示另一个仓库的分支。"""
        with Sandbox() as sb:
            keys = []
            for name in ('Foo', 'foo'):
                d = os.path.join(sb.dir, 'p', name)
                os.makedirs(d)
                subprocess.run(['git', 'init', '-q', '.'], cwd=d, check=True, timeout=60, env=sb.env)
                before = set(os.listdir(sb.tmp))
                sb.refresh(d)
                new = [f for f in set(os.listdir(sb.tmp)) - before if f.startswith('claude-sl-git-')]
                self.assertEqual(len(new), 1, new)
                keys.append(new[0].lower())
                shutil.rmtree(d)                    # 不区分大小写的卷上两个目录不能并存
            self.assertNotEqual(keys[0], keys[1])

    def test_uncached_git_dir_skips_status_on_sync_path(self):
        """还没有 git 缓存的目录：同步回退只取分支，不跑 git status——大仓库的 status 要几秒，
        后台写出缓存之前每帧都会卡住。状态旗标等后台刷新补上（11-25 用户裁定）。"""
        with Sandbox() as sb:
            d = os.path.join(sb.dir, 'fresh')
            os.makedirs(d)
            subprocess.run(['git', 'init', '-q', '.'], cwd=d, check=True, timeout=60, env=sb.env)
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/feat'], cwd=d, check=True,
                           timeout=60, env=sb.env)
            with open(os.path.join(d, 'u.txt'), 'w') as f:
                f.write('x')
            o = strip(sb.render(sb.stdin(cwd=d)))
            self.assertIn('feat', o)
            self.assertNotIn('[?]', o, '同步路径跑了 git status')
            sb.refresh(d)
            self.assertIn('feat [?]', strip(sb.render(sb.stdin(cwd=d))), '后台刷新没补上状态旗标')

    def test_quota_colored_by_current_value(self):
        with Sandbox() as sb:
            th = sb.theme()
            self.assertEqual(color_of(sb.render(sb.stdin(q5=20, q7=82)), '82%'), th['T_BAD'],
                             '没有 token 缓存时 7d 82% 也应是红色')
            sb.write_tok('t1', q5lv='high', q7lv='high')
            self.assertEqual(color_of(sb.render(sb.stdin(q5=3, q7=40)), '3%'), th['T_NEU'],
                             '窗口刚重置、旧缓存为 high 时 5h 3% 不应变红')
        for conf, key in (('', 'T_NEU'), ('bad_at = 60', 'T_BAD')):
            with Sandbox(conf_extra=conf) as sb:
                self.assertEqual(color_of(sb.render(sb.stdin(q5=70)), '70%'), sb.theme()[key],
                                 f'配置 {conf!r} 下 5h 70% 的颜色')

    def test_exhausted(self):
        with Sandbox() as sb:
            o = strip(sb.render(sb.stdin(q5=100, q7=60)))
            self.assertIn('用尽', o)
            self.assertIn('↺', o)

    def test_exhausted_seven_day_from_stdin(self):
        """stdin 的 7d 已用 ≥ 100% 时同步路径直接判「用尽」：不能等后台缓存（5h / spend
        各有用例，7d 这条分支此前没有）。"""
        with Sandbox() as sb:
            o = strip(sb.render(sb.stdin('q7x', q5=20, q7=100)))
            self.assertIn('7d 100%', o)
            self.assertIn('用尽', o, '7d 已用 100% 却没有显示「用尽」')

    def test_status_page_critical_and_maintenance(self):
        """critical 与 major 同为红色告警；maintenance 与 minor 一样只在尾段弱化显示。"""
        with Sandbox(status='critical') as sb:
            th = sb.theme()
            o = sb.render(sb.stdin('spc'))
            self.assertIn('claude critical', strip(o))
            self.assertEqual(color_of(o, 'claude critical'), th['T_BAD'], 'critical 不是红色告警')
        with Sandbox(status='maintenance') as sb:
            self.assertIn('claude maintenance', strip(sb.render(sb.stdin('spm'))))

    def test_low_used_with_risk_shows_reset_countdown(self):
        """已用低于 WARN_AT、但缓存等级是 warn（节奏风险）时，5h 的重置倒计时仍要显示。"""
        with Sandbox() as sb:
            sb.write_tok('risk', q5lv='warn')
            o = strip(sb.render(sb.stdin('risk', q5=30)))
            self.assertIn('5h 30%', o)
            self.assertIn('↺', o, '已用低于 warn_at 但处于风险态时丢掉了重置倒计时')

    def test_risk_shows_7d_below_warn_at_and_says_pace_is_fast(self):
        with Sandbox() as sb:
            sb.write_tok('risk', q7lv='warn', q7out='risk')
            o = strip(sb.render(sb.stdin('risk', q7=30)))
            self.assertIn('7d 30%', o)
            self.assertIn('偏快', o)

    def test_used_up_7d_shows_at_once_whatever_the_thresholds(self):
        """warn_at / bad_at 配到 100 以上时 7d 平时不显示，用满了照样当场露面，不等后台写出等级。"""
        with Sandbox(conf_extra='warn_at = 101\nbad_at = 101') as sb:
            self.assertNotIn('7d', strip(sb.render(sb.stdin(q7=99))))
            self.assertRegex(strip(sb.render(sb.stdin(q7=100))), r'7d 100% ↺\S+ 用尽')

    def test_expired_spend_limit_does_not_mask_current_provider_limit(self):
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            sb.write_tok('t1', rsource='ccswitch', rcost='12', rtoday='8', rlimit='20')
            data = sb.stdin(spend={'period': 'weekly', 'used_percentage': 100,
                                   'resets_at': sb.now - 10})
            out = strip(sb.render(data, env={'ANTHROPIC_BASE_URL': 'https://gw.example'}))
            self.assertNotIn('用尽', out)
            self.assertIn('$8.00/$20.00', out)

    def test_spend_limit(self):
        base = {'ANTHROPIC_BASE_URL': 'https://gw.example'}
        with Sandbox() as sb:
            o = strip(sb.render(sb.stdin(spend={'used_percentage': 47, 'used_usd': 23.4, 'limit_usd': 50,
                                                'period': 'daily'}), env=base))
            self.assertIn('今日 $23.40/$50.00', o)
            o = sb.render(sb.stdin(spend={'used_percentage': 85, 'period': 'weekly'}), env=base)
            self.assertIn('本周 85%', strip(o))
            self.assertEqual(color_of(o, '85%'), sb.theme()['T_BAD'])
            o = strip(sb.render(sb.stdin(spend={'used_percentage': 104, 'used_usd': 52, 'limit_usd': 50,
                                                'period': 'monthly'}), env=base))
            self.assertIn('用尽', o)

    def test_today_is_hidden_only_by_a_daily_gateway_limit(self):
        """按日的网关限额替掉「今日」（同一件事）；按周 / 按月 / 周期未知时今日金额仍显示，
        CC Switch 的日限额项不与网关限额并排（网关优先）。"""
        base = {'ANTHROPIC_BASE_URL': 'https://gw.example'}
        sp = {'used_percentage': 47, 'used_usd': 23.4, 'limit_usd': 50}
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            for tok in ({'rtoday': '8'}, {'rtoday': '8', 'rlimit': '20'}):
                sb.write_tok('t1', rsource='ccswitch', rcost='12', **tok)
                o = strip(sb.render(sb.stdin(spend=dict(sp, period='daily')), 300, env=base))
                self.assertIn('今日 $23.40/$50.00', o)
                self.assertNotIn('$8.00', o, f'{tok}：按日限额下不该再有今日金额')
                for per, label in (('weekly', '本周'), ('monthly', '本月'), (None, '限额')):
                    o = strip(sb.render(sb.stdin(spend=dict(sp, period=per)), 300, env=base))
                    self.assertIn(f'{label} $23.40/$50.00', o, f'{tok} {per}')
                    self.assertIn('$8.00', o, f'{tok} {per}：今日金额被网关限额盖掉了')
                    self.assertNotIn('$8.00/$20.00', o, f'{tok} {per}：日限额项不该与网关限额并排')

    def test_today_display_by_source_and_gateway(self):
        """今日怎么显示只看来源与网关限额。期望值是费用那几个胶囊的全部文字（按屏幕次序）。"""
        def spend(period):
            return {'used_percentage': 47, 'used_usd': 23.4, 'limit_usd': 50, 'period': period}

        def gate(label):
            return f'{label} $23.40/$50.00'

        def check(sb, period, label, tok, *want):
            sb.write_tok('t1', rcost='4.20', **tok)
            data = sb.stdin(spend=spend(period) if label else None)
            out = strip(sb.render(data, 300, env={'ANTHROPIC_BASE_URL': 'https://gw.example'}))
            pills = [p.strip() for p in re.findall('\ue0b6(.*?)\ue0b4', out)]
            self.assertEqual(pills[3:-1], list(want), f'{period if label else "无网关限额"} {tok}')

        gates = (('daily', 'UTC 今日'), ('weekly', '本周'), ('monthly', '本月'), (None, '限额'))
        estimate = dict(rgest='estimate', runcertain='1')
        with Sandbox() as sb:                                   # 本地计价：任何网关限额下写法都一样
            for period, label in ((None, None),) + gates:
                day = [gate(label)] if label else []
                budget = dict(estimate, rtoday='17', rlimit='50', rpartial='day')
                check(sb, period, label, budget, '$4.20?', ' '.join(['~$17.00/$50.00'] + day))
                for partial, cost, mark in (('day', '$4.20', '?'), ('both', '未定价', '?'), ('unknown', '未定价', ''),
                                            (None, '$4.20', '')):
                    tok = dict(rtoday='21', rgest='estimate', **({'rpartial': partial} if partial else {}))
                    check(sb, period, label, tok, f'{cost} ~$21.00{mark}', *day)
                check(sb, period, label, dict(rtoday='21', rgest='ledger', runcertain='1'), '$4.20? $21.00', *day)
                check(sb, period, label, dict(rtoday='21', rpartial='day', ralert='reached'),
                      '$4.20 $21.00?', ' '.join(['已达预算'] + day))
            for state, text in (('pending', '计算中'), ('incomplete', '今日不全'), ('error', '计价异常')):
                check(sb, None, None, dict(rstate=state), f'$4.20 {text}')     # 还没有今日金额
        with Sandbox(conf_extra='cost_source = ccswitch') as sb:
            src = dict(rsource='ccswitch')
            limit = dict(src, **estimate, rtoday='8', rglobal='33', rlimit='20', rpartial='day')
            plain = dict(src, rtoday='8', rglobal='8', rgest='ledger', rpartial='day')
            # 没有网关限额：有日限额时不带任何标记，否则「全库」
            check(sb, None, None, limit, '$4.20?', '$8.00/$20.00')
            check(sb, None, None, plain, '$4.20 全库 $8.00')
            check(sb, None, None, dict(plain, **estimate), '$4.20? 全库 含估$8.00?')
            # 日网关限额：今日整项不显示，状态文字也不显示
            for tok in (limit, plain, dict(src, rstate='pending'), dict(src, rstate='incomplete'),
                        dict(src, rstate='error')):
                check(sb, 'daily', 'UTC 今日', tok, '$4.20?' if tok is limit else '$4.20', gate('UTC 今日'))
            # 周 / 月 / 周期不明：全库金额（没有 rglobal 时用 rtoday），不对照供应商日限额
            for period, label in gates[1:]:
                check(sb, period, label, limit, '$4.20? 全库 含估$33.00?', gate(label))
                check(sb, period, label, dict(src, rtoday='8', rlimit='20'), '$4.20 全库 $8.00', gate(label))

    def test_mode_detection(self):
        with Sandbox() as sb:
            o = strip(sb.render(sb.stdin()))
            self.assertIn('$17.54', o)
            self.assertNotIn('$17.54*', o, '无额度、无 BASE_URL 应按订阅口径')
            o = strip(sb.render(sb.stdin(), env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
            self.assertIn('$17.54*', o)
            o = strip(sb.render(sb.stdin(), env={'ANTHROPIC_BASE_URL': 'https://API.ANTHROPIC.COM:443/v1'}))
            self.assertIn('$17.54', o)
            self.assertNotIn('$17.54*', o)

    def test_cache_cold_only_when_expired(self):
        """未到期时只有 warm 是 true 才显示倒计时（弱化与黄色告警两档都一样），也不判 cold；过期才判 cold。"""
        with Sandbox() as sb:
            for left, shown in ((900, 'cache 15m'), (300, 'cache 5m')):
                self.assertIn(shown, strip(sb.render(sb.stdin(cache=left))), '对照失效：warm 时应当显示')
                for warm in (False, None, 'true'):
                    d = sb.stdin(cache=left)
                    if warm is None:
                        del d['prompt_cache']['warm']
                    else:
                        d['prompt_cache']['warm'] = warm
                    self.assertNotIn('cache', strip(sb.render(d)), f'warm={warm!r} 剩 {left} 秒')
            self.assertIn('cache cold', strip(sb.render(sb.stdin(cache='cold'))))

    def test_cache_is_not_cold_unless_caching_was_observed(self):
        """caching_observed 不是 true（没观察到缓存、字段缺失或类型不对）时 expires_at 没有意义：
        已过期也不判 cold——否则从没用过缓存的会话一上来就是一个红色告警。"""
        with Sandbox() as sb:
            for observed in (False, None, 'true', 1):
                d = sb.stdin(cache='cold')
                if observed is None:
                    del d['prompt_cache']['caching_observed']
                else:
                    d['prompt_cache']['caching_observed'] = observed
                self.assertNotIn('cache', strip(sb.render(d)), f'caching_observed={observed!r} 仍判了 cold')

    def test_spend_limit_amounts_fall_back_to_percentage(self):
        """网关金额用不上时只显示百分比：limit_usd ≤ 0 不是限额；金额 ≥ 100 万美元不可信；金额与
        百分比不在「用尽」的同一侧（金额晚于百分比更新）时不拼金额。"""
        with Sandbox() as sb:
            for percent, used, limit, want in (
                    (99.6, 49.8, 50, '本周 $49.80/$50.00'),          # 对照：同一侧，金额照常显示
                    (40, 5, 0, '本周 40%'), (40, 5, -50, '本周 40%'),
                    (40, 400000, 1000000, '本周 40%'), (40, 1200000, 3000000, '本周 40%'),
                    (99.6, 50, 50, '本周 99%'), (100.4, 49.9, 50, '本周 100%')):
                with self.subTest(percent=percent, used=used, limit=limit):
                    d = sb.stdin(spend={'used_percentage': percent, 'used_usd': used, 'limit_usd': limit,
                                        'period': 'weekly'})
                    o = strip(sb.render(d, env={'ANTHROPIC_BASE_URL': 'https://gw.example'}))
                    self.assertIn(want, o)

    def test_risky_five_hour_survives_a_configured_drop_step(self):
        """默认序列不丢 5h，配置里写了 step = drop q5 才看得出：风险态（会提前用完 / 已用 ≥ BAD_AT）
        时这一步失效，百分比随 out 一起留下；不在风险态时照配置丢掉。"""
        with Sandbox(conf_extra='step = drop q5') as sb:
            sb.write_tok('nd5', q5lv='warn', q5out='36m')
            o = strip(sb.render(sb.stdin('nd5', q5=40), 30))
            self.assertIn('5h 40%', o, '风险态的 5h 被配置的 drop 步骤丢掉了，只剩 out')
            self.assertIn('out 36m', o)
            self.assertIn('5h 85%', strip(sb.render(sb.stdin('nd5b', q5=85), 30)))
            self.assertNotIn('5h', strip(sb.render(sb.stdin('nd5c', q5=40), 30)),
                             '不在风险态时 drop q5 本应生效（对照失效）')

    def test_message_count_item(self):
        with Sandbox() as sb:
            d = sb.stdin('mc', q5=20)
            sb.write_tok('mc', **{'in': '172M'}, out='1M', turn='8.4000', hit='98.4', msgs='517')
            o = strip(sb.render(d, 220))
            self.assertIn('m517', o)
            tail = o.split(o[0])[-1]        # 左端帽取自渲染结果本身（与脚本的 PL_LCAP 同源）
            self.assertIn('m517', tail, '消息数应在尾段胶囊里')

    def test_third_party_model_abbreviation(self):
        """无空格的模型名：紧凑级取首个 "-" 段并保留方括号；DeepSeek 缩成 ds-<档位>，不与同家族别的档位混。"""
        with Sandbox() as sb:
            tok = dict(**{'in': '172M'}, out='1M', turn='8.4000', hit='98.4', msgs='517')
            d = sb.stdin('mm', model='deepseek-flash[1M]', effort='xhigh')
            sb.write_tok('mm', **tok)
            self.assertIn('deepseek-flash[1M] xhigh', strip(sb.render(d, 220)))
            self.assertIn('ds-flash[1M]·XH', strip(sb.render(d, 55)))
            for name, short in (('deepseek-v4.1-flash-1214', 'ds-flash'), ('DeepSeek-V4-Pro', 'ds-Pro'),
                                ('kimi-k2-0905[256k]', 'kimi[256k]'), ('deepseek', 'deepseek')):
                d = sb.stdin('mm', model=name, effort='high')
                self.assertIn(f' \ue0b6{short}·H\ue0b4', strip(sb.render(d, 44)), name)
            d = sb.stdin('mg', model='gpt-6.1-sol', effort='high')
            sb.write_tok('mg', **tok)
            self.assertIn('gpt·H', strip(sb.render(d, 50)))

    def test_long_deepseek_name_shrinks_before_the_costs_go(self):
        """DeepSeek 的长名先于本轮花费、会话费用让位；宽度够时仍是全名，也不抢在今日合计前面缩。自定义 step 同样生效。"""
        tok = dict(**{'in': '1.3B'}, out='3.1M', hit='98.2', hit0='98', msgs='3436', comp='3', rcost='9.36', rtoday='28.70',
                   rglobal='28.70', turn='0.06', runpriced='0', rest='estimate', rgest='estimate')
        relay = {'ANTHROPIC_BASE_URL': 'http://127.0.0.1:1'}
        for extra in ('', 'step = drop api\nstep = drop msgs\nstep = drop today\nstep = shrink io\nstep = shrink hit\n'
                          'step = drop rate\nstep = drop cost\nstep = shrink model\nstep = shrink model'):
            with self.subTest(extra=extra), Sandbox(conf_extra=extra) as sb:
                sb.write_tok('dm', rdate=time.strftime('%Y%m%d'), rend=str(sb.now + 3600), **tok)
                d = sb.stdin('dm', ctx=52, ctx_tok=490000, model='deepseek-v4.1-flash', effort='high')
                wide = strip(sb.render(d, 100, env=relay))
                self.assertIn('deepseek-v4.1-flash high', wide)
                narrow = strip(sb.render(d, 82, env=relay))
                self.assertIn('ds-flash high', narrow)
                self.assertIn('+$0.06', narrow, '先缩名字，本轮花费还在')

    def miss_input(self, sb, **kw):
        d = sb.stdin('ms', cache=3500)
        d['prompt_cache'].update({'misses': 1, 'miss_recache_tokens': 326000, 'last_miss_at': sb.now - 20,
                                  'last_miss_cause': {'causes': ['tools_changed']}}, **kw)
        return d

    def test_unexpected_cache_miss_is_shown_for_five_minutes(self):
        """缓存意外失效：300 秒内显示 cache miss 与重写量；多次时带次数（两个数都是会话累计）。"""
        with Sandbox() as sb:
            show = lambda **kw: strip(sb.render(self.miss_input(sb, **kw)))
            self.assertIn('\ue0b6cache miss +326k\ue0b4', show())
            self.assertIn('cache miss x3 +900k', show(misses=3, miss_recache_tokens=900000))
            self.assertIn('cache miss', show(last_miss_at=sb.now - 200))
            self.assertIn('\ue0b6cache miss\ue0b4', show(misses=None, miss_recache_tokens=None), '缺数只给提示，不编数')
            self.assertIn('cache miss', show(last_miss_cause=None), '官方说不出原因时也算意外')
            for kw in ({'last_miss_at': sb.now - 320}, {'last_miss_at': None}, {'last_miss_at': 1e300},
                       {'last_miss_at': sb.now + 600}, {'last_miss_at': 'x'}, {'caching_observed': False}):
                self.assertNotIn('miss', show(**kw), kw)

    def test_cache_miss_yields_to_expiry(self):
        """只因 TTL 到期的不算意外；快到期 / 已冷的提醒更要紧，优先显示。"""
        with Sandbox() as sb:
            show = lambda **kw: strip(sb.render(self.miss_input(sb, **kw)))
            self.assertNotIn('miss', show(last_miss_cause={'causes': ['ttl_expired_5m']}))
            self.assertIn('cache miss', show(last_miss_cause={'causes': ['ttl_expired_5m', 'tools_changed']}))
            self.assertIn('cache miss', show(last_miss_cause={'causes': []}))
            soon = show(expires_at=sb.now + 330)
            self.assertIn('cache 5m', soon)
            self.assertNotIn('miss', soon)
            self.assertNotIn('miss', show(expires_at=sb.now - 5))

    def test_status_page_off(self):
        with Sandbox(conf_extra='status_page = off', status='major') as sb:
            self.assertNotIn('major', strip(sb.render(sb.stdin())))
            os.remove(os.path.join(sb.tmp, 'claude-sl-status.try'))
            sb.refresh(sb.repo)
            self.assertFalse(os.path.exists(os.path.join(sb.tmp, 'claude-sl-status.try')),
                             'status_page = off 时不应发起状态页请求')

    def test_ctx_turns_yellow_at_ctx_warn(self):
        """ctx 已用 ≥ CTX_WARN（70）黄、≥ CTX_BAD（90）红；金样里没有 70–89 这一档。"""
        with Sandbox() as sb:
            th = sb.theme()
            self.assertEqual(color_of(sb.render(sb.stdin(ctx=75)), '75%'), th['T_WARN'])
            self.assertEqual(color_of(sb.render(sb.stdin(ctx=69)), '69%'), th['T_NEU'])

    def test_hit_ratio_falls_back_to_stdin(self):
        """token 缓存没有会话级命中率时，回落 stdin 的 prompt_cache.hit_ratio。"""
        with Sandbox() as sb:
            d = sb.stdin('hr', cache=3000)
            d['prompt_cache']['hit_ratio'] = 0.873
            self.assertIn('hit 87.3%', strip(sb.render(d)))
            sb.write_tok('hr', hit='97.4')
            self.assertIn('hit 97.4%', strip(sb.render(d)), '会话级累计应优先于 stdin')

    def test_reset_countdown_pads_minutes(self):
        with Sandbox() as sb:
            d = sb.stdin(q5=60)
            d['rate_limits']['five_hour']['resets_at'] = sb.now + 3 * 3600 + 5 * 60 + 30
            self.assertIn('↺3h05m', strip(sb.render(d)))

    def test_cache_countdown_tiers(self):
        """TTL 1h：剩余 ≥ 30m 隐藏；10–30m 在尾段弱化显示；< 10m 升为黄色胶囊。"""
        with Sandbox() as sb:
            th = sb.theme()
            self.assertNotIn('cache', strip(sb.render(sb.stdin(cache=2400))))
            o = sb.render(sb.stdin(cache=1200))
            self.assertIn('cache 20m', strip(o))
            self.assertNotEqual(color_of(o, '20m'), th['T_WARN'], '过半未到 1/6 只弱化，不告警')
            o = sb.render(sb.stdin(cache=300))
            self.assertIn('cache 5m', strip(o))
            self.assertEqual(color_of(o, 'cache 5m'), th['T_WARN'])

    def test_negative_zero_percentages_render_as_zero(self):
        """JSON 的 -0.0：jq 的 clamp / round / tostring 会打出「-0」，渲染出 ctx -0%、5h -0%。"""
        with Sandbox() as sb:
            d = sb.stdin(ctx=-0.0, q5=-0.0, spend={'used_percentage': -0.0, 'period': 'daily'})
            r = sb.render(d, raw=True, env={'ANTHROPIC_BASE_URL': 'https://gw.example'})
            o = strip(r.stdout)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotIn('-0', o)
            for item in ('ctx 0%', '5h 0%', '今日 0%'):
                self.assertIn(item, o)

    def test_spend_limit_period_must_be_a_known_string(self):
        """period 类型不对（数组 / 对象 / 数字）整项隐藏：jq 的 index 对数组 / 对象入参做子数组 / 键匹配，
        ["daily"]、{"a":1} 都能通过白名单，畸形值会一路传给 token 助手。缺失或不认识的周期则照常显示，
        标签退成「限额」。"""
        base = {'ANTHROPIC_BASE_URL': 'https://gw.example'}
        sp = {'used_percentage': 47, 'used_usd': 23.4, 'limit_usd': 50}
        with Sandbox() as sb:
            for per in (['daily'], {'a': 1}, 7, True):
                r = sb.render(sb.stdin(spend=dict(sp, period=per)), env=base, raw=True)
                o = strip(r.stdout)
                self.assertEqual((r.returncode, r.stderr), (0, ''), repr(per))
                for bad in ('$23.40', '限额', '今日', '本周', '本月'):
                    self.assertNotIn(bad, o, f'period={per!r} 时仍显示了花费限额')
            for d in (dict(sp), dict(sp, period='bogus'), dict(sp, period=None)):
                r = sb.render(sb.stdin(spend=d), env=base, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), repr(d))
                self.assertIn('限额 $23.40/$50.00', strip(r.stdout), repr(d))
            self.assertIn('今日 $23.40/$50.00',
                          strip(sb.render(sb.stdin(spend=dict(sp, period='daily')), env=base)))

    def test_unpriced_marker_only_when_there_are_unpriced_messages(self):
        """费用后的「+」是「下限」标记：runpriced 为 0 / 缺失时不能出现，>0 才有。"""
        with Sandbox() as sb:
            for kw, plus in (({}, False), ({'runpriced': '0'}, False), ({'runpriced': '1'}, True)):
                sb.write_tok('up', rcost='3.2100', **kw)
                o = strip(sb.render(sb.stdin('up'),
                                    env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
                self.assertIn('$3.21', o, f'{kw}')
                self.assertEqual('$3.21+' in o, plus, f'runpriced={kw.get("runpriced")!r}')

    def test_risky_boundary_at_bad_at_is_kept_on_narrow_screen(self):
        """风险态的 80 边界：恰好等于 BAD_AT 也算风险态，q7 的 drop 失效；79% 未到，窄屏下被 drop。"""
        with Sandbox() as sb:
            self.assertIn('7d', strip(sb.render(sb.stdin(q7=80), 60)),
                          '恰好 80% 应算风险态，7d 不能被 drop')
            self.assertNotIn('7d', strip(sb.render(sb.stdin(q7=79), 60)),
                             '79% 未到风险态，60 列时本应被 drop（对照失效）')

    def test_pl_boundary_at_crit_at(self):
        """百分比定色的 95 边界：恰好等于 CRIT_AT（默认 95）就是强红，94 仍是普通红。
        只有 tokyo-glass 的 T_CRIT 与 T_BAD 不同，正好用来区分。"""
        with Sandbox(style='tokyo-glass') as sb:
            th = sb.theme()
            self.assertNotEqual(th['T_CRIT'], th['T_BAD'], '风格表变了：这条用例需要可区分的两级红')
            for q, want in ((94, th['T_BAD']), (95, th['T_CRIT'])):
                self.assertEqual(color_of(sb.render(sb.stdin(q5=q)), f'{q}%'), want, f'q5={q}')

    def test_resets_at_equal_to_now_is_not_counted_down(self):
        """resets_at == now：重置已到时倒计时与 spend_limit 都应隐藏（判定是 <=，不是 <）。"""
        with Sandbox() as sb:
            env = {'BASH_ENV': frozen_now(sb)}
            d = sb.stdin(q5=60)
            d['rate_limits']['five_hour']['resets_at'] = sb.now
            o = strip(sb.render(d, env=env))
            self.assertNotIn('↺', o, 'resets_at == now 仍显示了倒计时')
            d = sb.stdin(spend={'used_percentage': 47, 'period': 'daily'})
            d['rate_limits']['spend_limit']['resets_at'] = sb.now
            o = strip(sb.render(d, env=dict(env, ANTHROPIC_BASE_URL='https://gw.example')))
            self.assertNotIn('今日', o, 'resets_at == now 仍显示了花费限额')

    def test_relay_mode_keeps_prewarmed_git_flags(self):
        """relay_env 临时打开 nocasematch 比主机名，返回前必须关掉：残留的话 pathkey 会把小写字母
        也当大写转义，同步路径算出的 git 缓存键与后台写的对不上，预热过的状态旗标就没了。"""
        with Sandbox() as sb:
            with open(os.path.join(sb.repo, 'untracked.txt'), 'w') as f:
                f.write('x\n')
            for name in os.listdir(sb.tmp):
                if name.startswith('claude-sl-git-'):
                    os.remove(os.path.join(sb.tmp, name))   # 不等 GIT_TTL：让下一次刷新重写 git 缓存
            sb.refresh(sb.repo)
            for env in ({}, {'ANTHROPIC_BASE_URL': 'https://relay.example/v1'}):
                with self.subTest(env=env):
                    r = sb.render(sb.stdin(), cols=240, env=env, raw=True)
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    self.assertIn('[?]', strip(r.stdout))

    def test_relay_today_without_limit_has_no_denominator(self):
        """今日花费没有 CC Switch 日限额、也没有网关限额：只显示金额，不能拼出「/$0.00」。"""
        with Sandbox() as sb:
            sb.write_tok('nolimit', rcost='4.20', rtoday='17.23')
            o = strip(sb.render(sb.stdin('nolimit'), cols=240,
                                env={'ANTHROPIC_BASE_URL': 'https://relay.example/v1'}))
            self.assertIn('$4.20 $17.23', o)
            self.assertNotIn('/$', o)

    def test_relay_invalid_session_cost_is_hidden(self):
        """缓存里的 rcost 不是金额：会话费用项整项隐藏，不显示 $0.00，也不留下孤零零的「+」。"""
        with Sandbox() as sb:
            for bad in ('1.2.3', '1ex'):                # 多个小数点；带 e 却不是指数写法
                with self.subTest(rcost=bad):
                    sb.write_tok('badcost', rcost=bad, runpriced='1', rtoday='17.23')
                    r = sb.render(sb.stdin('badcost'), cols=240, raw=True,
                                  env={'ANTHROPIC_BASE_URL': 'https://relay.example/v1'})
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    o = strip(r.stdout)
                    self.assertIn('$17.23', o)
                    self.assertNotIn('$0.00', o)
                    self.assertNotIn('+', o)
                    self.assertNotIn(bad, o)

    def test_relay_invalid_today_cost_is_hidden(self):
        """缓存里的 rtoday 不是金额：今日项整项隐藏，不能只剩「/$限额」。"""
        with Sandbox() as sb:
            sb.write_tok('badtoday', rcost='4.20', rtoday='1.2.3', rlimit='50.00')
            r = sb.render(sb.stdin('badtoday'), cols=240, raw=True,
                          env={'ANTHROPIC_BASE_URL': 'https://relay.example/v1'})
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            o = strip(r.stdout)
            self.assertIn('$4.20', o)
            self.assertNotIn('$50.00', o)
            self.assertNotIn('$0.00', o)
            self.assertNotIn('/$', o)

    def test_non_scalar_effort_is_dropped_without_losing_the_model(self):
        """effort.level 是数组：只丢 effort，模型名照常显示，数组的 JSON 文本不进状态栏。"""
        with Sandbox() as sb:
            r = sb.render('{"model":{"display_name":"Opus"},"effort":{"level":["bad-effort"]}}',
                          cols=240, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            o = strip(r.stdout)
            self.assertIn('Opus', o)
            self.assertNotIn('bad-effort', o)

    def test_cdpath_does_not_redirect_relative_cwd(self):
        """相对工作目录按进程 cwd 解析：CDPATH 里有同名目录也不能被带到那边去。"""
        with Sandbox() as sb:
            for d in ('base', 'other'):
                os.makedirs(os.path.join(sb.dir, d, 'proj'))
            r = subprocess.run(['bash', SCRIPT], input=json.dumps(sb.stdin(cwd='proj')),
                               cwd=os.path.join(sb.dir, 'base'), capture_output=True, text=True,
                               env=dict(sb.env, COLUMNS='240', CDPATH=os.path.join(sb.dir, 'other')),
                               timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            o = strip(r.stdout)
            self.assertIn('base/proj', o)
            self.assertNotIn('other/proj', o)

    def test_transcript_path_with_nul_is_treated_as_missing(self):
        """transcript_path 含 NUL：bash 变量存不下 NUL，解码后只剩 NUL 之前那一截。按缺失处理，
        不能把截断出来的另一个路径交给 token 助手。"""
        with Sandbox() as sb:
            truncated = os.path.join(sb.dir, 'a')        # 截断后恰好是一份真实的 transcript
            with open(truncated, 'w') as f:
                f.write(json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                                    'message': {'id': 'm1', 'model': 'claude-opus-5-5',
                                                'stop_reason': 'end_turn',
                                                'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                          'cache_creation_input_tokens': 0,
                                                          'cache_read_input_tokens': 0}}}) + '\n')
            # 后台刷新的顺序是 token 助手 → 状态页：假 curl 留下标记即说明 token 那一步已经过去
            b = os.path.join(sb.dir, 'bin')
            os.makedirs(b)
            mark = os.path.join(sb.dir, 'curl-ran')
            with open(os.path.join(b, 'curl'), 'w') as f:
                f.write('#!/bin/sh\necho x > "%s"\nprintf \'{"status":{"indicator":"none"}}\'\n' % mark)
            os.chmod(os.path.join(b, 'curl'), 0o755)
            with open(os.path.join(sb.tmp, 'claude-sl-status.try'), 'w') as f:
                f.write(f'{sb.now - 3600}\n')
            d = sb.stdin('nul', transcript_path=truncated + '\x00b/x.jsonl')
            r = sb.render(d, cols=240, raw=True,
                          env={'CLAUDE_SL_NO_REFRESH': '', 'PATH': b + os.pathsep + sb.env['PATH']})
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('ctx 42%', strip(r.stdout))
            lock = os.path.join(sb.tmp, 'claude-sl-lock-nul')
            deadline = time.time() + 30
            while time.time() < deadline and not (os.path.exists(mark) and not os.path.exists(lock)):
                time.sleep(0.05)
            self.assertTrue(os.path.exists(mark), '后台刷新没有跑到状态页那一步')
            self.assertFalse(os.path.exists(os.path.join(sb.tmp, 'claude-sl-tok-nul.cache')),
                             '截断后的路径被当成 transcript 交给了 token 助手')

    def test_turn_lights_up_while_it_is_growing(self):
        """本轮花费最近 10 秒内还在涨：费用组色、不加粗；停涨后、motion = off、时刻坏掉或在未来时是次值灰。文字不变。"""
        for motion in ('on', 'off'):
            with Sandbox(conf_extra=f'motion = {motion}') as sb:
                th = sb.theme()
                d = sb.stdin('lit', cost=36.32)
                for at, lit in ((sb.now, True), (sb.now - 9, True), (sb.now - 10, False), (sb.now + 60, False),
                                ('x', False), (None, False)):
                    sb.write_tok('lit', turn='1.84', **({} if at is None else {'turnat': str(at)}))
                    out = sb.render(d, 200, env=frozen_at(sb, sb.now))
                    want = th['L_USD'] if lit and motion == 'on' else th['T_SEC']
                    self.assertIn(f'\033[22;38;2;{want}m+$1.84', out, (motion, at))
                    self.assertIn('$36.32 +$1.84', strip(out))

    def test_each_terminal_picks_its_own_turn_from_the_shared_cache(self):
        """同一会话开在几个终端里：缓存里每个进程一组 turnid / turn / turnat，各取自己那一问的；都不是自己的不显示。"""
        with Sandbox(conf_extra='motion = on') as sb:
            groups = [('a', '0.5000', sb.now), ('b', '0.3000', sb.now - 60), ('c', '0.0000', None)]
            with open(os.path.join(sb.tmp, 'claude-sl-tok-two.cache'), 'w') as f:
                f.write(tok_line() + ''.join(f'turnid={i}\nturn={v}\n' + (f'turnat={at}\n' if at else '')
                                             for i, v, at in groups))
            lit, plain = sb.theme()['L_USD'], sb.theme()['T_SEC']
            for prompt, want in (('a', (lit, '+$0.50')), ('b', (plain, '+$0.30')), ('c', None), ('d', None)):
                with self.subTest(prompt):
                    out = sb.render(sb.stdin('two', prompt_id=prompt), env=frozen_at(sb, sb.now))
                    if want:
                        self.assertIn(f'\033[22;38;2;{want[0]}m{want[1]}', out)
                    self.assertEqual(strip(out).count('+$'), int(want is not None))

    def test_prompt_id_flows_from_stdin_to_the_turn_capsule(self):
        """端到端：stdin 的 prompt_id（jq 里取出、只收 [A-Za-z0-9_-]{1,64}）→ --refresh 参数 → 助手的本轮花费 →
        token 缓存 → 同步路径渲染成「+$x.xx」。换提问时要立即重算：签名带上提问 ID，不等 TOK_MIN_GAP（10 秒）。"""
        with Sandbox() as sb:
            tp = os.path.join(sb.dir, 't.jsonl')
            with open(tp, 'w') as f:
                f.write(json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                                    'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn',
                                                'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                          'cache_creation_input_tokens': 0,
                                                          'cache_read_input_tokens': 0}}}) + '\n')
            cache = os.path.join(sb.tmp, 'claude-sl-tok-pid1.cache')
            live = {'CLAUDE_SL_NO_REFRESH': ''}

            def frame(cost, **extra):
                return sb.stdin('pid1', cost=cost, transcript_path=tp, **extra)

            def turn_cache(want, what, wait=40):
                """等后台刷新写出缓存里的 turn（没有该键时 want = None）。"""
                deadline = time.time() + wait
                got = 'unset'
                while time.time() < deadline:
                    time.sleep(0.1)
                    if not os.path.exists(cache) or os.path.exists(os.path.join(sb.tmp, 'claude-sl-lock-pid1')):
                        continue
                    with open(cache) as f:
                        kv = dict(l.rstrip('\n').split('=', 1) for l in f if '=' in l)
                    got = kv.get('turn')
                    if got == want:
                        return
                self.fail(f'{what}：缓存里的 turn 是 {got!r}，应为 {want!r}')

            sb.render(frame(5.0), env=live)                           # 没有提问 ID：只记下金额
            turn_cache(None, '首次提问前')
            sb.render(frame(7.0, prompt_id='abc-123_X'), env=live)    # 新提问：起点 = 上次见到的 5
            turn_cache('2.0000', '新提问')
            o = strip(sb.render(frame(7.0, prompt_id='abc-123_X')))   # 同步路径只读缓存
            self.assertIn('$7.00 +$2.00', o)
            o = strip(sb.render(frame(7.0, prompt_id='next')))        # 刷新写出的 turnid 是上一问的：第一帧就不显示
            self.assertIn('$7.00', o)
            self.assertNotIn('+$', o)
            sb.render(frame(7.0, prompt_id='next'), env=live)         # 金额没变、只换了提问：立即重算
            turn_cache('0.0000', '换提问', wait=6)                     # 远短于 TOK_MIN_GAP：靠签名里的提问 ID，不是靠间隔
            self.assertNotIn('+$', strip(sb.render(frame(7.0, prompt_id='next'))), '$0.00 不显示')
            # 不合格的提问 ID 按没有：不改动记录里的提问
            sb.render(frame(9.0, prompt_id='bad id!'), env=live)
            turn_cache('2.0000', '坏的提问 ID 不切换提问')

    def test_two_terminals_on_one_session_keep_showing_their_own_turn(self):
        """端到端（真助手 + 真渲染）：同一会话开在两个终端里、轮流刷新，不管缓存最后是谁写的，两边的画面各有各的本轮花费。
        第二个刚打开、还没提问时没有可显示的，也不能让第一个的停在它打开那一刻。"""
        with Sandbox() as sb:
            tp = os.path.join(sb.dir, 't.jsonl')
            with open(tp, 'w') as f:
                f.write('{}\n')

            def refresh(start, cost, *pid):
                r = subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, 'duo', 'sub', f'cost={cost}',
                                    *(f'pid={p}' for p in pid), f'start={sb.now - start}'], env=sb.env, capture_output=True, timeout=60)
                self.assertEqual((r.returncode, r.stderr), (0, b''))

            def shown(cost, pid):
                return re.findall(r'\+\$[0-9.]+', strip(sb.render(sb.stdin('duo', cost=cost, prompt_id=pid))))

            refresh(500, 5)
            for a in (5.5, 6):
                refresh(500, a, 'one')
                refresh(100, 0)
                self.assertEqual((shown(a, 'one'), shown(0, None)), ([f'+${a - 5:.2f}'], []))
            for a, b in ((7, 0.25), (7, 0.5), (8, 0.5)):
                for cost, start, pid in ((a, 500, 'one'), (b, 100, 'two')):
                    refresh(start, cost, pid)
                    self.assertEqual(shown(cost, pid), [f'+${cost - (5 if pid == "one" else 0):.2f}'])
                self.assertEqual(shown(a, 'one'), [f'+${a - 5:.2f}'], '缓存最后是另一个进程写的')

    def test_only_well_formed_prompt_ids_reach_the_helper(self):
        """jq 里只收 [A-Za-z0-9_-]{1,64}：别的字符（含空格、换行、非 ASCII）、超长、空串、非字符串，整个按没有——
        不给助手 pid= 参数。假 python3 记下助手收到的参数。"""
        with Sandbox() as sb:
            tp = os.path.join(sb.dir, 't.jsonl')
            with open(tp, 'w') as f:
                f.write('{}\n')
            b = os.path.join(sb.dir, 'fakebin')
            os.makedirs(b)
            log = os.path.join(sb.dir, 'args.log')
            with open(os.path.join(b, 'python3'), 'w') as f:
                f.write('#!/bin/sh\n{ printf "ARGS\\n"; for a in "$@"; do printf "%s\\n" "$a"; done; '
                        'printf "END\\n"; } >> "' + log + '"\nexit 0\n')
            os.chmod(os.path.join(b, 'python3'), 0o755)
            env = {'CLAUDE_SL_NO_REFRESH': '', 'PATH': b + os.pathsep + sb.env['PATH']}
            cases = [('ok-1_X', True), ('a' * 64, True), ('a b', False), ('a' * 65, False), ('é', False),
                     ('a\nb', False), ('a/b', False), ('', False), (123, False), (['a'], False), (None, False)]
            for i, (pid, ok) in enumerate(cases):
                sid = f'pf{i}'
                d = sb.stdin(sid, transcript_path=tp)
                if pid is not None:
                    d['prompt_id'] = pid
                sb.render(d, env=env)
                deadline = time.time() + 30
                args = None
                while time.time() < deadline and args is None:
                    time.sleep(0.05)
                    if os.path.exists(log):
                        with open(log) as f:
                            blocks = [x for x in f.read().split('ARGS\n') if x.endswith('END\n')]
                        args = next((x.split('\n') for x in blocks if sid in x.split('\n') and 'statusline-tokens' in x), None)
                self.assertIsNotNone(args, f'prompt_id={pid!r}：助手没有被调用')
                got = [a for a in args if a.startswith('pid=')]
                self.assertEqual(got, [f'pid={pid}'] if ok else [], f'prompt_id={pid!r}')

    def test_stdin_fields_reach_the_helper_as_one_pack(self):
        """端到端：一帧 stdin 里交给 token 助手的字段由 jq 打成「键=值」包，经 --refresh 原样转交。
        没有的、过期的、不合格的项不出现；过期的 5h 例外，传 q5=expired。假 python3 记下助手收到的参数。"""
        with Sandbox() as sb:
            tp = os.path.join(sb.dir, 't.jsonl')
            with open(tp, 'w') as f:
                f.write('{}\n')
            b = os.path.join(sb.dir, 'fakebin')
            os.makedirs(b)
            log = os.path.join(sb.dir, 'args.log')
            with open(os.path.join(b, 'python3'), 'w') as f:
                f.write('#!/bin/sh\n{ printf "ARGS\\n"; for a in "$@"; do printf "%s\\n" "$a"; done; '
                        'printf "END\\n"; } >> "' + log + '"\nexit 0\n')
            os.chmod(os.path.join(b, 'python3'), 0o755)
            env = {'CLAUDE_SL_NO_REFRESH': '', 'PATH': b + os.pathsep + sb.env['PATH']}
            r5, r7, rs, past = sb.now + 7200, sb.now + 3 * 86400, sb.now + 9000, sb.now - 60
            short, week = {'used_percentage': 24, 'resets_at': r5}, {'used_percentage': 40, 'resets_at': r7}
            gate = {'used_percentage': 30, 'resets_at': rs, 'period': 'weekly'}
            full = {'cost': 'cost=7.5', 'q5': f'q5=24,{r5}', 'q7': f'q7=40,{r7}', 'sp': f'sp=30,{rs},weekly',
                    'pid': 'pid=abc'}
            env.update(frozen_at(sb, sb.now))

            def frame(cost=7.5, short=short, week=week, gate=gate, pid='abc', lasted=None):
                rl = {k: v for k, v in (('five_hour', short), ('seven_day', week), ('spend_limit', gate)) if v}
                money = {'total_cost_usd': cost, 'total_duration_ms': lasted}
                return {'cost': {k: v for k, v in money.items() if v is not None}, 'rate_limits': rl,
                        **({} if pid is None else {'prompt_id': pid})}

            def without(key):
                return [v for k, v in full.items() if k != key]

            cases = [
                ('全部字段', frame(), list(full.values())),
                ('费用为 0', frame(cost=0), ['cost=0'] + without('cost')),
                ('费用缺失', frame(cost=None), without('cost')),
                ('5h 窗口过期', frame(short=dict(short, resets_at=past)),
                 [full['cost'], 'q5=expired', full['q7'], full['sp'], full['pid']]),
                ('7d 过期', frame(week=dict(week, resets_at=past)), without('q7')),
                ('网关过期', frame(gate=dict(gate, resets_at=past)), without('sp')),
                ('网关没有周期', frame(gate=dict(gate, period=None)), without('sp')),
                ('网关没有重置时刻', frame(gate={'used_percentage': 30, 'period': 'weekly'}), without('sp')),
                ('提问 ID 不合格', frame(pid='a b'), without('pid')),
                ('进程启动时刻由总时长倒推', frame(lasted=90999), [*full.values(), f'start={sb.now - 90}']),
                ('总时长离谱', frame(lasted=1e300), list(full.values())),
                ('总时长是负数', frame(lasted=-5), list(full.values())),
                ('模型名里空白与通配符换成 _', {**frame(lasted=90999), 'model': {'id': 'us.claude-x[1m] *é'}},
                 [*full.values(), 'model=us.claude-x_1m____', f'start={sb.now - 90}']),
                ('模型名是空串', {**frame(), 'model': {'id': ''}}, list(full.values())),
                ('模型名不是字符串', {**frame(), 'model': {'id': 5}}, list(full.values())),
                ('全部缺失', frame(cost=None, short=None, week=None, gate=None, pid=None), []),
            ]
            for i, (name, fields, want) in enumerate(cases):
                with self.subTest(name):
                    sid = f'pack{i}'
                    d = sb.stdin(sid, transcript_path=tp)
                    d.update(fields)
                    sb.render(d, env=env)
                    deadline = time.time() + 30
                    args = None
                    while time.time() < deadline and args is None:
                        time.sleep(0.05)
                        if os.path.exists(log):
                            with open(log) as f:
                                blocks = [x.split('\n') for x in f.read().split('ARGS\n') if x.endswith('END\n')]
                            args = next((x[:-2] for x in blocks
                                         if sid in x and any('statusline-tokens' in a for a in x)), None)
                    self.assertIsNotNone(args, '助手没有被调用')
                    start = next(n for n, a in enumerate(args) if a.startswith('data=')) + 1
                    self.assertEqual(args[start:], want)

    def test_context_tokens_just_under_one_million_round_to_1m(self):
        """999600 四舍五入到千位已是 1000k：应进位显示成 1M。"""
        with Sandbox() as sb:
            o = strip(sb.render(sb.stdin(ctx_tok=999600), cols=240))
            self.assertIn('ctx 42% 1M', o)
            self.assertNotIn('1000k', o)

    def test_float_spend_reset_matches_cached_window(self):
        """resets_at 写成浮点（….0）与整数是同一个窗口：窗口标识按数值规范化，缓存里的预测照常显示。"""
        with Sandbox() as sb:
            resets = sb.now + 8 * 3600 + 30
            sb.write_tok('flt', splv='warn', spout='3h10m', spwindow=f'{resets},daily')
            d = sb.stdin('flt', spend={'used_percentage': 47, 'period': 'daily', 'resets_at': float(resets)})
            self.assertIn(f'"resets_at": {resets}.0', json.dumps(d))
            o = strip(sb.render(d, cols=240, env={'ANTHROPIC_BASE_URL': 'https://gw.example'}))
            self.assertIn('今日 47% out 3h10m', o)

    def test_negative_zero_cost_renders_as_zero(self):
        """total_cost_usd 为 -0.0：数值上就是 0，显示 $0.00，不因 jq 打出「-0」而整项消失。"""
        with Sandbox() as sb:
            d = sb.stdin(cost=-0.0)
            self.assertIn('"total_cost_usd": -0.0', json.dumps(d))
            self.assertIn('$0.00', strip(sb.render(d, cols=240)))


class SyncPathProcesses(unittest.TestCase):
    """约束 17：同步路径只允许 jq 一个外部进程，其余全用内建——多一次 fork（$(date)、$(pwd)、管道）
    每帧都要多付几毫秒。

    数法：BASH_ENV 给被测 bash 挂一个 CHLD trap，每回收一个子进程记一笔——命令替换、外部命令、
    管道都算，写成绝对路径的 /bin/date 也算（只在 PATH 里放垫片拦不到它）。PATH 最前面另垫一个
    记账的 jq，确认那唯一的子进程就是 jq。"""

    def counting_env(self, sb):
        self.children = os.path.join(sb.dir, 'children')
        self.jq_calls = os.path.join(sb.dir, 'jq-calls')
        hook = os.path.join(sb.dir, 'count-children.sh')
        with open(hook, 'w') as f:
            # 只在真正渲染的 bash（≥ 4.2）里记：3.2 的版本守卫换壳前自己要起子进程探测版本
            f.write('[ "$((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1]))" -ge 402 ] &&\n'
                    f"  trap 'printf x >> \"{self.children}\"' CHLD\n")
        b = os.path.join(sb.dir, 'jqbin')
        os.makedirs(b)
        with open(os.path.join(b, 'jq'), 'w') as f:
            f.write(f'#!/bin/sh\necho x >> "{self.jq_calls}"\nexec "{shutil.which("jq")}" "$@"\n')
        os.chmod(os.path.join(b, 'jq'), 0o755)
        return {'BASH_ENV': hook, 'PATH': b + os.pathsep + sb.env['PATH']}

    def counted(self):
        n = []
        for p in (self.children, self.jq_calls):
            n.append(os.path.getsize(p) if os.path.exists(p) else 0)
            if os.path.exists(p):
                os.remove(p)
        return n[0], n[1] // 2          # 垫片每次写 "x\n"

    def test_sync_render_forks_only_jq(self):
        with Sandbox(conf_extra='motion = on') as sb:
            env = self.counting_env(sb)
            probe = os.path.join(sb.dir, 'probe.sh')
            with open(probe, 'w') as f:
                f.write('a=$(:)\n/usr/bin/env true\nb=$(jq -n 1)\n')
            subprocess.run(['bash', probe], env=dict(sb.env, **env), capture_output=True, timeout=60)
            if self.counted() != (3, 1):
                self.skipTest('这个 bash 的 CHLD trap 数不出子进程')
            relay = {'ANTHROPIC_BASE_URL': 'https://relay.example'}
            for name, d, tok, extra, status in scenarios(sb):
                sb.write_tok(d['session_id'], **tok)
                sb.set_status(status)
                sb.refresh(d['cwd'])        # 约束 17 的唯一例外是目录还没有 git 缓存：先让后台写好
                for i, c in enumerate((220, 80, 40)):
                    r = sb.render(d, c, env=dict(extra, **env), raw=True)
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    self.assertIn('ctx', strip(r.stdout))
                    # 约束 17 的例外二：会话第一次记录跨档状态的那一帧多一个 mv，之后档位没变的帧都不多
                    self.assertEqual(self.counted(), (2, 1) if i == 0 else (1, 1),
                                     f'{name} C={c}：（子进程数, jq 次数）应当是 {(2, 1) if i == 0 else (1, 1)}')
            # 长分支名截断、无色、256 色、中转站空缓存这几条分支也不许 fork
            subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/功能/超长中文分支名称测试显示宽度截断'],
                           cwd=sb.repo, check=True, timeout=60, env=sb.env)
            sb.refresh(sb.repo)
            for i, extra in enumerate(({}, {'COLORTERM': ''}, {'COLORTERM': '', 'TERM': 'dumb'}, {'LC_ALL': 'C'}, relay)):
                r = sb.render(sb.stdin('none', q5=60, q7=82, cache=360), 60, env=dict(extra, **env), raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''))
                want = (2, 1) if i == 0 else (1, 1)           # 第一帧写跨档状态（多一个 mv）；无色不读不写
                self.assertEqual(self.counted(), want, f'{extra}：（子进程数, jq 次数）应当是 {want}')
            # motion = off：任何一帧都不多进程、不写状态
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'a') as f:
                f.write('\nmotion = off\n')
            r = sb.render(sb.stdin('quiet', q5=60, ctx=90), 60, env=env, raw=True)
            self.assertEqual(self.counted(), (1, 1), 'motion = off 仍多了进程')


    def test_shared_quota_forks_nothing_extra(self):
        """额度共享（12-16）：读共享文件、校验、取整、换新窗口的倒计时全是内建，不多一个进程。"""
        with Sandbox(conf_extra='motion = on') as sb:
            env = self.counting_env(sb)
            probe = os.path.join(sb.dir, 'probe.sh')
            with open(probe, 'w') as f:
                f.write('a=$(:)\n/usr/bin/env true\nb=$(jq -n 1)\n')
            subprocess.run(['bash', probe], env=dict(sb.env, **env), capture_output=True, timeout=60)
            if self.counted() != (3, 1):
                self.skipTest('这个 bash 的 CHLD trap 数不出子进程')
            d = sb.stdin('sq', q5=90, q7=60, cache=360)
            r5 = d['rate_limits']['five_hour']['resets_at']
            r7 = d['rate_limits']['seven_day']['resets_at']
            sb.write_tok('sq', q5lv='ok', q5reset=str(r5), q7reset=str(r7), q5raw=f'90,{r5}', q7raw=f'60,{r7}')
            sb.refresh(d['cwd'])
            for window, pct, want in ((r5, 91, '5h 91%'), (r5 + 2 * 3600, 55, '5h 55%')):   # 同窗口 / 换新窗口（倒计时另算）
                with open(os.path.join(sb.tmp, f'claude-sl-quota-{r7}.cache'), 'w') as f:
                    f.write(f'{window}\t{pct}\t66.5\n')
                r = sb.render(d, 220, env=env, raw=True)          # 档位变化的那一帧可以多一个 mv（约束 17 的例外二）
                self.assertIn(want, strip(r.stdout))
                self.assertLessEqual(self.counted(), (2, 1))
                for c in (220, 80, 40):
                    r = sb.render(d, c, env=env, raw=True)
                    self.assertEqual((r.returncode, r.stderr), (0, ''))
                    self.assertIn(want if c > 40 else want.replace(' ', ''), strip(r.stdout))
                    self.assertEqual(self.counted(), (1, 1), f'共享额度读取多了进程（{window} C={c}）')


class OldBash(unittest.TestCase):
    """bash < 4.2（macOS 自带 3.2）走开头的版本守卫：换用新版 bash 重跑，找不到才出最简行。"""

    def setUp(self):
        v = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True,
                           text=True, timeout=60).stdout.strip() if os.path.exists('/bin/bash') else ''
        if v != '3':
            need_system_bash(self, f'/bin/bash 不是 3.x（{v or "不存在"}）')

    def test_reexecs_into_newer_bash(self):
        with Sandbox() as sb:
            d = sb.stdin(q5=60)
            new = sb.render(d)
            r = subprocess.run(['/bin/bash', SCRIPT], input=json.dumps(d), capture_output=True, text=True,
                               env=dict(sb.env, COLUMNS='220'), timeout=60)
        if not any(os.access(b, os.X_OK) for b in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash')):
            need_system_bash(self, '守卫的候选位置没有新版 bash')
        self.assertEqual(r.stdout, new, '3.2 换壳后的渲染与直接用新版 bash 不同')

    def test_minimal_line_when_no_newer_bash(self):
        """候选位置都没有新版 bash：只出「模型 · ctx%」，--refresh 直接退出。候选路径写死在脚本里，
        所以在一份把候选换成不存在路径的副本上跑。"""
        with Sandbox() as sb:
            with open(SCRIPT) as f:
                src = f.read()
            cand = 'for b in /opt/homebrew/bin/bash /usr/local/bin/bash /usr/bin/bash; do'
            self.assertEqual(src.count(cand), 1)
            copy = os.path.join(sb.dir, 'statusline-command.sh')
            with open(copy, 'w') as f:
                f.write(src.replace(cand, 'for b in /nonexistent/bash; do'))
            r = subprocess.run(['/bin/bash', copy], input=json.dumps(sb.stdin(ctx=42)), capture_output=True,
                               text=True, env=sb.env, timeout=60)
            self.assertEqual((r.stdout, r.returncode), ('Opus 5.5 · 42%\n', 0))
            # 最简行同样要剔除控制字符（约束 16）
            r = subprocess.run(['/bin/bash', copy], input=json.dumps(sb.stdin(ctx=42, model='Opus\x1b[31m\u009b5.5')),
                               capture_output=True, text=True, env=sb.env, timeout=60)
            self.assertEqual(r.stdout, 'Opus[31m5.5 · 42%\n')
            r = subprocess.run(['/bin/bash', copy], input=json.dumps(sb.stdin()) + '{}',
                               capture_output=True, text=True, env=sb.env, timeout=60)
            self.assertEqual((r.stdout.strip(), r.stderr, r.returncode), ('', '', 0))
            for model, window, expected in (
                ({'bad-model': 1}, {'remaining_percentage': 24.5}, '76%'),
                ('Opus', {'used_percentage': 105}, 'Opus · 100%'),
                ('Opus', {'used_percentage': '12'}, 'Opus'),
            ):
                with self.subTest(window=window):
                    d = sb.stdin(model=model, context_window=window)
                    r = subprocess.run(['/bin/bash', copy], input=json.dumps(d), capture_output=True,
                                       text=True, env=sb.env, timeout=60)
                    self.assertEqual((r.stdout, r.stderr, r.returncode), (expected + '\n', '', 0))
            r = subprocess.run(['/bin/bash', copy, '--refresh', sb.repo, '-', 'x', 'sub'], capture_output=True,
                               text=True, env=sb.env, timeout=60)
            self.assertEqual((r.stdout, r.stderr, r.returncode), ('', '', 0))


def facts(sb, env=None, bash='bash'):
    """--facts：渲染脚本自述它解析出的配置、路径与常量（诊断工具读它，而不是另抄一份）。"""
    return run_facts(SCRIPT, dict(sb.env, **(env or {})), bash)


class Facts(unittest.TestCase):
    def test_extra_step_arguments_do_not_replace_the_default_sequence(self):
        with Sandbox(conf_extra='step = drop ctx leftover') as sb:
            self.assertIn('step(drop ctx)', facts(sb)[0]['conf_bad'])
            self.assertIn('ctx', strip(sb.render(sb.stdin(), 20)))

    def test_legacy_step_name_rate_still_works_as_turn(self):
        """费用胶囊的 $/h 换成本轮花费后，项名从 rate 改成 turn；配置里已有的 step = drop rate 必须继续有效，
        诊断也不能把它报成不认识的项名（用户配置：step = drop rate）。"""
        with Sandbox(conf_extra='step = drop rate\nstep = drop api') as sb:
            f_, r = facts(sb)
            self.assertEqual(r.stderr, '')
            self.assertEqual(f_['conf_bad'], '', '旧项名 rate 被报成非法')
            sb.write_tok('lg', turn='2.4000')
            d = sb.stdin('lg')
            self.assertIn('$17.54 +$2.40', strip(sb.render(d, 400)))
            narrow = strip(sb.render(d, 40))
            self.assertNotIn('+$2.40', narrow, 'step = drop rate 没有丢掉本轮花费')
            self.assertIn('$17.54', narrow, '丢掉的不该是会话费用')
        with Sandbox(conf_extra='step = drop turn') as sb:                 # 新名同样有效
            self.assertEqual(facts(sb)[0]['conf_bad'], '')
            sb.write_tok('lg', turn='2.4000')
            self.assertNotIn('+$2.40', strip(sb.render(sb.stdin('lg'), 40)))
        with Sandbox(conf_extra='step = drop rates') as sb:                  # 别的写错的项名照旧报
            self.assertIn('step(drop rates)', facts(sb)[0]['conf_bad'])

    def test_reports_parsed_config(self):
        conf = ('theme = nord\npill_style = jewel\npill_chroma = 7\nstatus_page = off\n'
                'no_such_key = 1\nglyphs = fancy\nwarn_at = abc\npill_chroma = 99\n'
                'step = drop nothing\nstep = explode cost\nstep = drop api\n')
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'w') as f:
                f.write(conf)
            f_, r = facts(sb)
            self.assertEqual(r.stderr, '')
            self.assertEqual(f_['cc-pills-facts'], '6')
            self.assertEqual((f_['bash_min'], f_['py_min']), ('4.2', '3.9'))
            self.assertRegex(f_['version'], r'^\d+\.\d+\.\d+$')
            self.assertTrue(f_['tok_v'].isdigit())
            self.assertTrue(f_['cache_max_age'].isdigit())
            self.assertEqual((f_['theme'], f_['pill_style'], f_['pill_chroma'], f_['status_page']),
                             ('nord', 'jewel', '7', 'off'))
            self.assertEqual(f_['conf_readable'], '1')
            self.assertEqual(f_['conf_unknown'].split(), ['no_such_key'])
            self.assertEqual(f_['conf_bad'].split(' ', 3)[:3], ['glyphs', 'warn_at', 'pill_chroma'])
            self.assertIn('step(drop nothing)', f_['conf_bad'])
            self.assertIn('step(explode)', f_['conf_bad'])
            self.assertNotIn('api', f_['conf_bad'])

    def test_facts_escapes_newlines_and_backslashes_in_paths(self):
        """路径含换行 / 反斜杠时 --facts 的单行键值协议仍完整（\\、\n、\r 转义）。"""
        with Sandbox() as sb:
            slt = os.path.join(sb.dir, 'a\nb\\c')
            os.makedirs(slt, mode=0o700)
            f_, r = facts(sb, env={'CLAUDE_SL_TMP': slt})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn('\n', f_['slt'])
            self.assertEqual(f_['slt'], slt.replace('\\', '\\\\').replace('\n', '\\n'))

    def test_theme_key_strips_c1_controls_in_c_locale(self):
        """LC_ALL=C 下 [[:cntrl:]] 不认 UTF-8 C1 控制字符：色板键的剔除不能依赖 locale。"""
        with Sandbox() as sb:
            f_, r = facts(sb, env={'LC_ALL': 'C', 'LANG': 'C', 'TERM_PROGRAM': 'iTerm.app',
                                   'ITERM_PROFILE': 'a\u009bb'})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn('\u009b', f_['theme_cache'])
            self.assertIn('ab', f_['theme_cache'])

    def test_accepts_every_theme_and_style_the_palette_helper_knows(self):
        """配置白名单落后于 statusline-theme.py 时，合法的 theme / pill_style 会被静默忽略。"""
        with Sandbox() as sb:
            conf = os.path.join(sb.cfg, 'claude-statusline.conf')
            for key, values in (('theme', ['auto'] + list(THEME.THEMES)), ('pill_style', list(THEME.STYLES))):
                for v in values:
                    with open(conf, 'w') as f:
                        f.write(f'{key} = {v}\n')
                    f_, _ = facts(sb)
                    self.assertEqual((f_[key], f_['conf_bad']), (v, ''), f'{key} = {v} 没被接受')

    def test_every_default_step_is_accepted_from_config(self):
        """示例配置里注释着的默认序列，取消注释后每一行都必须被认——项名单曾跨行书写，
        行尾的 today 后面跟的是换行而不是空格，`step = drop today` 被静默忽略。"""
        with open(EXAMPLE_CONF) as f:
            steps = re.findall(r'^\s*#\s*(step\s*=\s*\w+\s+\w+)', f.read(), re.M)
        self.assertGreater(len(steps), 30)
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'w') as f:
                f.write('\n'.join(steps) + '\n')
            self.assertEqual(facts(sb)[0]['conf_bad'], '')

    def test_missing_config_is_not_an_error(self):
        with Sandbox() as sb:
            os.remove(os.path.join(sb.cfg, 'claude-statusline.conf'))
            f_, r = facts(sb)
            self.assertEqual((f_['conf_readable'], f_['theme'], r.stderr), ('0', 'auto', ''))

    def test_paths_are_the_ones_refresh_writes(self):
        with Sandbox(style='jewel') as sb:
            f_, _ = facts(sb)
            self.assertEqual((f_['slt'], f_['slt_explicit'], f_['slt_ok']), (sb.tmp, '1', '1'))
            self.assertTrue(os.path.isfile(f_['theme_cache']), '自述的色板路径不是刷新实际写的那个')
            with open(f_['theme_cache']) as f:
                self.assertEqual(f.readline().rstrip('\n'), f_['theme_want'])
            self.assertEqual((f_['palette_usable'], f_['color_depth']), ('1', '2'))
            os.remove(f_['theme_cache'])
            self.assertEqual(facts(sb)[0]['palette_usable'], '0')
            self.assertEqual(facts(sb, {'COLORTERM': '', 'TERM': 'dumb'})[0]['color_depth'], '0')

    def test_theme_cache_key_is_distinct_per_profile(self):
        """色板按 profile 背景算：键有损（非 ASCII 与空格都换成 _）时「深色」「浅色」共用一份，
        浅色会话用上深色的色板。缓存根在不区分大小写的文件系统上（macOS 默认），只差大小写的
        两个名字也不能落到同一个文件。"""
        with Sandbox() as sb:
            names = ['深色', '浅色', 'Dark Mode', 'Dark_Mode', 'Dark/Mode', 'dark mode']
            paths = [facts(sb, {'TERM_PROGRAM': 'iTerm.app', 'ITERM_PROFILE': n})[0]['theme_cache']
                     for n in names]
            self.assertEqual(len({p.lower() for p in paths}), len(names), dict(zip(names, paths)))
            for p in paths:
                self.assertEqual(os.path.dirname(p), sb.tmp, p)
            ctl = facts(sb, {'TERM_PROGRAM': 'iTerm.app', 'ITERM_PROFILE': 'a\nb'})[0]['theme_cache']
            self.assertNotIn('\n', ctl)

    def test_relay_judgement_follows_base_url(self):
        with Sandbox() as sb:
            for url, want in (('', '0'), ('https://api.anthropic.com', '0'),
                              ('https://api.anthropic.com/v1', '0'), ('HTTPS://Api.Anthropic.Com:443/v1', '0'),
                              ('https://api.anthropic.com?mode=test', '0'), ('https://relay.example/v1', '1'),
                              ('https://api.anthropic.com.example', '1'), ('https://api.anthropic.com:8443', '1'),
                              ('https://api.anthropic.com@relay.example', '1'), ('http://api.anthropic.com', '1')):
                self.assertEqual(facts(sb, {'ANTHROPIC_BASE_URL': url})[0]['relay_env'], want, url)

    def test_has_no_side_effects(self):
        """诊断是只读的：自述模式不读 stdin、不建缓存目录、不派生后台刷新。"""
        with Sandbox() as sb:
            root = os.path.join(sb.dir, 'T')
            os.makedirs(root)
            env = {k: v for k, v in sb.env.items() if k not in ('CLAUDE_SL_TMP', 'CLAUDE_SL_NO_REFRESH')}
            f_ = run_facts(SCRIPT, dict(env, TMPDIR=root))[0]
            self.assertEqual((f_['slt_explicit'], f_['slt_ok']), ('0', '0'))
            self.assertEqual(f_['slt'], os.path.join(root, f'claude-sl-{os.getuid()}'))
            self.assertEqual(os.listdir(root), [], '自述模式动了缓存目录')

    def test_runs_on_system_bash_3_2(self):
        """诊断要在只有 bash 3.2 的机器上也能回答问题，所以自述模式不走版本守卫。"""
        v = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True, text=True,
                           timeout=60).stdout.strip() if os.path.exists('/bin/bash') else ''
        if v != '3':
            need_system_bash(self, f'/bin/bash 不是 3.x（{v or "不存在"}）')
        with Sandbox() as sb:
            old, r = facts(sb, bash='/bin/bash')
            self.assertEqual(r.stderr, '')
            self.assertEqual(old, facts(sb)[0])
            self.assertEqual(old['bash_min'], '4.2')

    def test_huge_config_integer_rejected_and_slt_trailing_slash_trimmed(self):
        """配置数值超 9 位拒收进 conf_bad（防 64 位整数回绕）；显式 CLAUDE_SL_TMP 尾斜杠归一。"""
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'w') as f:
                f.write('pill_chroma = 9999999999999999999\nctx_bad = 9999999999999999999\n')
            f_, _ = facts(sb, {'CLAUDE_SL_TMP': sb.tmp + '///'})
            self.assertEqual(f_['slt'], sb.tmp)
            self.assertIn('pill_chroma', f_['conf_bad'])
            self.assertIn('ctx_bad', f_['conf_bad'])
            self.assertEqual(f_['pill_chroma'], '12')


RELAY = {'ANTHROPIC_BASE_URL': 'https://relay.example'}


class RelayDayColour(unittest.TestCase):
    """日预算 / 供应商日限额：颜色看当前已用百分比（r_today / r_limit），不只靠后台缓存的等级。
    液位关掉：分界会把金额切成两段，color_of 按整段文字找（液位见 RelayGauge）。"""

    def paint(self, sb, text, today='17', limit='20', cols=220, extra_env=None, **tok):
        sb.write_tok('d', rcost='4.20', rtoday=today, rlimit=limit, **tok)
        return color_of(sb.render(sb.stdin('d'), cols, env=dict(RELAY, **(extra_env or {}))), text)

    def test_used_at_bad_at_stays_red_whatever_the_cached_level(self):
        with Sandbox(conf_extra='gauge = off') as sb:
            bad, plain = sb.theme()['T_BAD'], sb.theme()['T_NEU']
            for name, tok in (('high', dict(dlv='high')),
                              ('偏快', dict(dlv='warn', dout='risk')),
                              ('预测过期', dict(dlv='high', dout='3h10m', deta=str(sb.now - 10))),
                              ('无等级', {})):
                self.assertEqual(self.paint(sb, '$17.00/$20.00', **tok), bad, name)
            self.assertEqual(self.paint(sb, '$5.00/$20.00', today='5', dlv='ok'), plain)
            self.assertEqual(self.paint(sb, '$5.00/$20.00', today='5', dlv='warn', dout='risk'), plain,
                             '低于 bad_at 时「偏快」只让 out 变黄，百分比保持原色')

    def test_used_up_budget_says_so_without_waiting_for_the_cached_level(self):
        with Sandbox(conf_extra='gauge = off') as sb:
            crit = sb.theme()['T_CRIT']
            sb.write_tok('d', rcost='4.20', rtoday='20', rlimit='20', dlv='ok')
            out = sb.render(sb.stdin('d'), env=RELAY)
            self.assertIn('$20.00/$20.00 用尽', strip(out))
            self.assertEqual(color_of(out, '用尽'), crit)

    def test_percentage_is_floored_and_follows_bad_at_and_crit_at(self):
        with Sandbox(conf_extra='gauge = off\nbad_at = 50\ncrit_at = 90') as sb:
            t = sb.theme()
            for today, limit, want in (('10', '20', t['T_BAD']), ('9.9999', '20', t['T_NEU']),
                                       ('19', '20', t['T_CRIT']), ('25', '20', t['T_CRIT'])):
                self.assertEqual(self.paint(sb, f'/${float(limit):.2f}', today=today, limit=limit), want,
                                 f'{today}/{limit}')

    def test_unusable_amounts_keep_the_old_behaviour(self):
        with Sandbox(conf_extra='gauge = off') as sb:
            plain = sb.theme()['T_NEU']
            # 限额为 0、金额格式不对、位数过长：不猜百分比，按缓存等级（这里无等级 → 普通色）
            for today, limit in (('17', '0'), ('17', '0.0000'), ('1e+1', '20'), ('1.2.3', '20'),
                                 ('9' * 13, '20')):
                sb.write_tok('d', rcost='4.20', rtoday=today, rlimit=limit)
                out = sb.render(sb.stdin('d'), env=RELAY)
                self.assertNotIn('Traceback', out)
                for seg in re.findall(r'\$[0-9.]+/\$[0-9.]+', strip(out)):
                    self.assertEqual(color_of(out, seg), plain, f'{today}/{limit}')
            sb.write_tok('d', rcost='4.20', rtoday='17', rlimit='0', dlv='high')   # 没有百分比时 high 仍然算数
            self.assertEqual(color_of(sb.render(sb.stdin('d'), env=RELAY), '$17.00/$0.00'), sb.theme()['T_BAD'])

    def test_red_day_limit_is_never_dropped_at_narrow_widths(self):
        with Sandbox(conf_extra='gauge = off') as sb:
            def shown(cols, today, **kw):
                sb.write_tok('d', rcost='4.20', rtoday=today, rlimit='20', **kw)
                return '/$20.00' in strip(sb.render(sb.stdin('d'), cols, env=RELAY))
            squeezed = [c for c in range(30, 140) if not shown(c, '5', dlv='ok')]
            self.assertTrue(squeezed, '前提：普通状态下窄宽度会丢掉日限额')
            for c in squeezed:
                for name, kw in (('high', dict(dlv='high')), ('偏快', dict(dlv='warn', dout='risk')),
                                 ('无等级', {})):
                    self.assertTrue(shown(c, '17', **kw), f'{name} C={c} 红色日限额被丢弃')


def zoneinfo_works(name='Asia/Taipei'):
    r = subprocess.run(['python3', '-I', '-c', 'import sys, zoneinfo; zoneinfo.ZoneInfo(sys.argv[1])', name],
                       capture_output=True, timeout=30)
    return r.returncode == 0


class PriceConfigValues(unittest.TestCase):
    """model_price_at 的时间与 budget_timezone 要真实存在：外形对但日期 / 时区不存在的值进 conf_bad，
    否则诊断报 PASS，而计价助手会因它整体报错。"""
    GOOD_TS = ('2028-02-29T00:00:00Z', '2000-02-29T12:00:00Z', '2026-12-31T23:59:59+23:59',
               '2026-01-01T00:00:00-05:30', '1970-01-01T00:00:00Z', '2026-04-30T00:00:00Z')
    BAD_TS = ('2026-02-30T00:00:00Z', '2027-02-29T00:00:00Z', '2100-02-29T00:00:00Z', '2026-13-01T00:00:00Z',
              '2026-00-10T00:00:00Z', '2026-01-00T00:00:00Z', '2026-04-31T00:00:00Z', '2026-01-32T00:00:00Z',
              '2026-01-01T24:00:00Z', '2026-01-01T23:60:00Z', '2026-01-01T23:59:60Z',
              '2026-01-01T00:00:00+24:00', '2026-01-01T00:00:00-00:60', '1969-12-31T23:59:59Z',
              '2026-11-31T00:00:00Z')

    def conf_facts(self, sb, text, env=None):
        with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'a') as f:
            f.write('\n' + text + '\n')
        return facts(sb, env)[0]

    def test_calendar_and_clock_checks_for_price_dates(self):
        with Sandbox() as sb:
            conf = os.path.join(sb.cfg, 'claude-statusline.conf')
            with open(conf) as f:
                base = f.read()
            for ts in self.GOOD_TS + self.BAD_TS:
                with open(conf, 'w') as f:
                    f.write(base + f'\nmodel_price_at = {ts},m1,1,2,3,4,5\n')
                got = facts(sb)[0]['conf_bad']
                self.assertEqual(got, '' if ts in self.GOOD_TS else 'model_price_at', ts)

    def test_leading_zero_fields_are_decimal(self):
        """08 / 09 不能当八进制：月 08、日 09、时 08 都是合法的十进制。"""
        with Sandbox() as sb:
            got = self.conf_facts(sb, 'model_price_at = 2026-08-09T08:09:08+08:09,m1,1,2,3,4,5')
            self.assertEqual(got['conf_bad'], '')

    def test_a_terminal_1m_model_suffix_is_valid_in_both_price_fields(self):
        for suffix in ('[1m]', '[1M]'):
            with self.subTest(suffix=suffix), Sandbox(conf_extra=(
                f'model_price = my-model{suffix},3,0,0,0,0\n'
                f'model_price_at = 2020-01-01T00:00:00Z,my-model{suffix},3,0,0,0,0'
            )) as sb:
                got = facts(sb)[0]
                self.assertEqual(got['cc-pills-facts'], '6')
                self.assertEqual(got['conf_bad'], '')

    def test_other_bracket_uses_remain_invalid_in_price_fields(self):
        for model in ('[1m]', 'my[1m]-model', 'my-model[1m][1m]', 'my-model[2m]'):
            with self.subTest(model=model), Sandbox(conf_extra=(
                f'model_price = {model},3,0,0,0,0\n'
                f'model_price_at = 2020-01-01T00:00:00Z,{model},3,0,0,0,0'
            )) as sb:
                self.assertEqual(facts(sb)[0]['conf_bad'], 'model_price model_price_at')

    def test_refresh_and_render_price_a_custom_model_copied_from_the_transcript(self):
        tp_root = os.path.join('.claude', 'projects', 'fixture')
        for key, when in (('model_price', ''), ('model_price_at', '2020-01-01T00:00:00Z,')):
            with self.subTest(key=key), Sandbox(conf_extra=(
                f'budget_timezone = UTC\n{key} = {when}my-model[1m],3,0,0,0,0'
            )) as sb:
                logs = os.path.join(sb.home, tp_root)
                os.makedirs(logs)
                tp = os.path.join(logs, 'fixture.jsonl')
                with open(tp, 'w') as f:
                    json.dump(dict(type='assistant', timestamp='2026-01-01T01:00:00Z', message=dict(
                        id='m', model='my-model[1m]', usage=dict(input_tokens=1000000, output_tokens=0,
                        cache_read_input_tokens=0, cache_creation_input_tokens=0), stop_reason='end_turn')), f)
                    f.write('\n')
                subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, 't', 'relay'],
                               env=sb.env, capture_output=True, check=True, timeout=60)
                out = strip(sb.render(sb.stdin('t', transcript_path=tp),
                                      env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
                self.assertIn('$3.00', out)
                self.assertNotIn('未定价', out)

    def test_bad_timezone_is_reported_in_facts_but_rendering_keeps_it(self):
        if not zoneinfo_works():
            self.skipTest('本机 python3 没有 zoneinfo 或时区库')
        with Sandbox() as sb:
            self.assertEqual(self.conf_facts(sb, 'budget_timezone = Asia/Taipei')['conf_bad'], '')
        with Sandbox() as sb:
            self.assertEqual(self.conf_facts(sb, 'budget_timezone = Asia/Nowhere')['conf_bad'], 'budget_timezone')
        with Sandbox() as sb:        # 外形本来就不合法时不重复记
            got = self.conf_facts(sb, 'budget_timezone = Asia/Nowhere\nbudget_timezone = bad zone!')
            self.assertEqual(got['conf_bad'].split(), ['budget_timezone'])

    def test_timezone_is_not_judged_without_python(self):
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'a') as f:
                f.write('\nbudget_timezone = Asia/Nowhere\n')
            empty = os.path.join(sb.dir, 'empty-path')
            os.makedirs(empty)
            bash = shutil.which('bash')
            f_, r = run_facts(SCRIPT, dict(sb.env, PATH=empty), bash)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(f_['conf_bad'], '')


class CostKeyDigest(unittest.TestCase):
    """cost_key 把价格 / 预算 / 时区配置摘要成缓存键：任何字段变化都要换键，渲染与刷新两侧必须同键。
    用桩替换 token 助手，直接读到刷新传给它的 local=<键>。"""

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix='ccpills-key-')
        cls.src = os.path.join(cls.root, 'src')
        shutil.copytree(os.path.dirname(SCRIPT), cls.src)
        with open(os.path.join(cls.src, 'statusline-tokens.py'), 'w') as f:
            f.write("import os, sys\n"
                    "args = sys.argv[3:]\n"
                    "key = next(a[6:] for a in args if a.startswith('local='))\n"
                    "open(os.path.join(os.environ['CLAUDE_SL_TMP'], 'args.txt'), 'w').write('\\n'.join(args))\n"
                    "print('TOK=' + next(a[4:] for a in args if a.startswith('fmt=')))\n"
                    "print('rcost=5')\nprint('rsource=' + key)\nprint('tp=x')\n")
        cls.script = os.path.join(cls.src, os.path.basename(SCRIPT))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def run_refresh(self, sb, conf):
        """把 conf 追加进配置并跑一次刷新，返回助手拿到的参数。"""
        with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'a') as f:
            f.write('\n' + conf + '\n')
        for name in os.listdir(sb.tmp):
            if name.startswith(('claude-sl-skip-', 'claude-sl-tok-', 'args.txt')):
                os.remove(os.path.join(sb.tmp, name))
        tp = os.path.join(sb.dir, 'transcript.jsonl')
        open(tp, 'w').close()
        env = dict(sb.env, ANTHROPIC_BASE_URL='https://relay.example')
        r = subprocess.run(['bash', self.script, '--refresh', sb.repo, tp, 'k1', 'relay'], env=env,
                           capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(sb.tmp, 'args.txt')) as f:
            args = f.read().split('\n')
        return args

    def key_of(self, conf):
        with Sandbox() as sb:
            args = self.run_refresh(sb, conf)
            return next(a[6:] for a in args if a.startswith('local='))

    def test_key_shape_and_default(self):
        k = self.key_of('model_price = m1,1,2,3,4,5')
        self.assertRegex(k, r'^local[0-9a-f]{16}$')
        self.assertEqual(self.key_of(''), 'local')

    def test_every_field_and_ordering_changes_the_key(self):
        base = ('model_price = m1,1,2,3,4,5\nmodel_price = m2,5,4,3,2,1\n'
                'model_price_at = 2026-01-01T00:00:00Z,m1,9,9,9,9,9\ndaily_budget_usd = 20\n'
                'budget_timezone = Asia/Taipei\n')
        keys = {'base': self.key_of(base)}
        variants = {
            'name': base.replace('m1,1,2', 'm3,1,2'), 'price digit': base.replace('1,2,3,4,5', '1,2,3,4,6'),
            'swap rows': base.replace('model_price = m1,1,2,3,4,5\nmodel_price = m2,5,4,3,2,1\n',
                                      'model_price = m2,5,4,3,2,1\nmodel_price = m1,1,2,3,4,5\n'),
            'date': base.replace('2026-01-01', '2026-01-02'), 'dated price': base.replace('9,9,9,9,9', '9,9,9,9,8'),
            'budget': base.replace('= 20', '= 21'), 'zone': base.replace('Taipei', 'Tokyo'),
            'drop one': base.replace('model_price = m2,5,4,3,2,1\n', ''),
            'at sign in name': base.replace('m1,1,2', 'm@1,1,2'), 'dot in name': base.replace('m1,1,2', 'm.1,1,2'),
            'move across fields': base.replace('daily_budget_usd = 20\n', '').replace('Asia/Taipei', 'Asia/Taipei2')
        }
        for name, conf in variants.items():
            keys[name] = self.key_of(conf)
        self.assertEqual(len(set(keys.values())), len(keys), keys)

    def test_leading_and_trailing_zeros_are_distinct(self):
        ks = {self.key_of(f'model_price = m1,{x},2,3,4,5') for x in ('1', '01', '1.0', '001', '1.00', '10')}
        self.assertEqual(len(ks), 6)
        ks = {self.key_of(f'daily_budget_usd = {x}') for x in ('1', '1.0', '1.00', '10', '100', '0.10')}
        self.assertEqual(len(ks), 6)

    def test_escaped_characters_cannot_impersonate_each_other(self):
        """转义是单射的：某字符及其转义写法（. → @1、- → @5 …）、不同标点之间都不能得到同一个键。"""
        names = ['m' + c for c in './:+-@'] + ['m@0', 'm@1', 'm@2', 'm@3', 'm@4', 'm@5', 'm@@1', 'm@01']
        keys = {n: self.key_of(f'model_price = {n},1,2,3,4,5') for n in names}
        self.assertEqual(len(set(keys.values())), len(names), keys)

    def test_model_suffix_aliases_share_the_same_cache_key(self):
        plain = ('model_price = m1,1,2,3,4,5\n'
                 'model_price_at = 2020-01-01T00:00:00Z,m2,9,8,7,6,5')
        aliases = plain.replace('m1,', 'm1[1m],').replace('m2,', 'm2[1M],')
        self.assertEqual(self.key_of(plain), self.key_of(aliases))

    def test_trailing_block_leading_zero_does_not_collide(self):
        """末块 'Z' 与 '0Z' 按 base-64 取值相等，要靠混入长度区分。"""
        self.assertNotEqual(self.key_of('budget_timezone = aaaaZ'), self.key_of('budget_timezone = aaaa0Z'))

    def test_long_configs_stay_distinct_in_every_block_position(self):
        rows = ''.join(f'model_price = model-{i:03d}-x,1,2,3,4,5\n' for i in range(100))
        base = self.key_of(rows)
        seen = {base}
        for pos in (0, 9, 10, 11, 49, 50, 99):
            # 改某一行里的一位数字
            lines = rows.splitlines()
            lines[pos] = lines[pos].replace(',1,2', ',1,3')
            seen.add(self.key_of('\n'.join(lines) + '\n'))
        self.assertEqual(len(seen), 8)

    def test_render_and_refresh_agree_on_the_key(self):
        conf = ('model_price = m1,1,2,3,4,5\nmodel_price_at = 2026-01-01T00:00:00Z,m1,9,9,9,9,9\n'
                'daily_budget_usd = 20\nbudget_timezone = Asia/Taipei\n')
        with Sandbox() as sb:
            self.run_refresh(sb, conf)
            out = strip(subprocess.run(['bash', self.script], input=json.dumps(sb.stdin('k1')), text=True,
                                       capture_output=True, timeout=60, env=dict(
                                           sb.env, COLUMNS='220', ANTHROPIC_BASE_URL='https://relay.example')).stdout)
            self.assertIn('$5.00', out)
        with Sandbox() as sb:       # 对照：配置变了，旧缓存不再沿用
            self.run_refresh(sb, conf)
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'a') as f:
                f.write('daily_budget_usd = 21\n')
            out = strip(subprocess.run(['bash', self.script], input=json.dumps(sb.stdin('k1')), text=True,
                                       capture_output=True, timeout=60, env=dict(
                                           sb.env, COLUMNS='220', ANTHROPIC_BASE_URL='https://relay.example')).stdout)
            self.assertNotIn('$5.00', out)

    def test_bad_date_line_is_ignored_and_other_prices_still_apply(self):
        good = 'model_price_at = 2026-01-01T00:00:00Z,m1,9,9,9,9,9\nmodel_price = m2,1,2,3,4,5\n'
        bad = 'model_price_at = 2026-02-30T00:00:00Z,m3,1,1,1,1,1\n'
        self.assertEqual(self.key_of(bad + good), self.key_of(good))
        self.assertNotEqual(self.key_of(good), self.key_of(''))

    def test_bad_timezone_still_reaches_the_pricing_helper(self):
        """渲染不把错误时区悄悄忽略（那样日界会静默换成别的）：照旧交给助手，由诊断提示。"""
        with Sandbox() as sb:
            args = self.run_refresh(sb, 'budget_timezone = Asia/Nowhere\ndaily_budget_usd = 20')
            self.assertIn('zone=Asia/Nowhere', args)


# ── 液位胶囊与动效 ─────────────────────────────────────────────────────────
CAP_L, CAP_R = '', ''
SGR_RE = re.compile(r'\x1b\[([0-9;]*)m')


def cells(out):
    """渲染结果 → 列表 [(字符, 该列的底色 "R;G;B")]，宽字符占两列。底色：胶囊端帽字形是前景色，
    其余列取背景色（ascii 端帽是带底色的空格，也取背景色）。只认真彩 SGR。"""
    fg = bg = None
    res = []
    pos = 0
    for m in SGR_RE.finditer(out):
        res += _text_cells(out[pos:m.start()], fg, bg)
        pos = m.end()
        p = m.group(1).split(';') if m.group(1) else ['0']
        i = 0
        while i < len(p):
            if p[i] == '0':
                fg = bg = None
            elif p[i] in ('38', '48') and p[i + 1:i + 2] == ['2']:
                col = ';'.join(p[i + 2:i + 5])
                if p[i] == '38':
                    fg = col
                else:
                    bg = col
                i += 4
            i += 1
    return res + _text_cells(out[pos:], fg, bg)


def _text_cells(text, fg, bg):
    res = []
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in 'WF' else 1
        res += [(ch, fg if ch in (CAP_L, CAP_R) else bg)] * w
    return res


def pills_of(out):
    """把一行按胶囊切开：[[(字符, 底色)…], …]，端帽在内。ascii 端帽（空格）不认，用于 nerd 字形。"""
    cs, res, cur = cells(out), [], None
    for c in cs:
        if c[0] == CAP_L:
            cur = [c]
        elif cur is not None:
            cur.append(c)
            if c[0] == CAP_R:
                res.append(cur)
                cur = None
    return res


def pill_with(out, word):
    for pill in pills_of(out):
        if word in ''.join(c for c, _ in pill):
            return pill
    raise AssertionError(f'没有包含 {word!r} 的胶囊：{strip(out)!r}')


def fill_count(pill, color):
    return sum(1 for _, c in pill if c == color)


def expected_fill(width, p):
    """填充列数 = 总宽 × 已用% 四舍五入（半数进位）；0 < p < 100 夹在 1..总宽-1，0 为 0，≥100 为全宽。"""
    if p <= 0:
        return 0
    if p >= 100:
        return width
    return min(max((width * p * 2 + 100) // 200, 1), width - 1)


def frozen_at(sb, t, name='frozen.sh'):
    """BASH_ENV 文件：脚本取时间的那一次调用固定返回 t（比 frozen_now 多一个时刻参数）。"""
    p = os.path.join(sb.dir, name)
    with open(p, 'w') as f:
        f.write('printf() {\n'
                "  if [ \"$1\" = '-v' ] && [ \"$2\" = 'now' ] && [ \"$3\" = '%(%s)T' ]; then\n"
                f"    builtin printf -v now '%s' {t}; return 0\n"
                '  fi\n'
                '  builtin printf "$@"\n'
                '}\n')
    return {'BASH_ENV': p}


def rgb_of(th, key):
    return th[key]


class Gauge(unittest.TestCase):
    """液位胶囊：ctx / 5h / 7d 的底色从左填到已用百分比，总宽不变。"""

    def render(self, sb, **kw):
        return sb.render(sb.stdin(**kw), 220)

    def test_fill_columns_follow_percent(self):
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            for p in (0, 1, 2, 3, 25, 49, 50, 51, 73, 98, 99, 100):
                out = self.render(sb, sid=f'g{p}', ctx=p)
                pill = pill_with(out, 'ctx')
                width = len(pill)
                self.assertEqual(fill_count(pill, th['F_CTX']), expected_fill(width, p), f'ctx {p}%（总宽 {width}）')
                self.assertEqual(fill_count(pill, th['F_CTX']) + fill_count(pill, th['E_CTX']), width,
                                 f'ctx {p}%：有列既不是已填色也不是未填色')

    def test_fill_for_5h_and_7d_and_caps_follow_position(self):
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            for p in (1, 99, 100):
                out = self.render(sb, sid=f'h{p}', q5=p, q7=max(p, 50))
                for word, key, pct in (('5h', 'Q5', p), ('7d', 'Q7', max(p, 50))):
                    pill = pill_with(out, word)
                    n = expected_fill(len(pill), pct)
                    self.assertEqual(fill_count(pill, th['F_' + key]), n, (word, pct))
                    # 左帽是第 0 列、右帽是最后一列：有一点用量左帽就是已填色，只有全满右帽才是
                    self.assertEqual(pill[0][1], th['F_' + key])
                    self.assertEqual(pill[-1][1], th['F_' + key] if pct >= 100 else th['E_' + key])

    def test_zero_percent_leaves_left_cap_empty(self):
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            pill = pill_with(self.render(sb, sid='z', ctx=0), 'ctx')
            self.assertEqual({c for _, c in pill}, {th['E_CTX']})

    def test_boundary_can_land_inside_text(self):
        """分界落在文字中间时，一个词里前半截是已填色、后半截是未填色。"""
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            inside = 0
            for p in range(10, 95, 3):
                pill = pill_with(self.render(sb, sid=f'in{p}', ctx=p), 'ctx')
                for a, b in zip(pill[1:-1], pill[2:-1]):
                    if a[0].strip() and b[0].strip() and a[1] == th['F_CTX'] and b[1] == th['E_CTX']:
                        inside += 1
            self.assertGreater(inside, 5, '没有一次分界落在非空白字符之间')

    def test_other_pills_unchanged(self):
        """只有 ctx / 5h / 7d 与黄色 cache（CacheGauge 另测）画液位：其余胶囊每一列都是同一个底色。"""
        with Sandbox(conf_extra='motion = off') as sb:
            for pill in pills_of(self.render(sb, ctx=42, q5=60, q7=82, cache=300)):
                word = ''.join(c for c, _ in pill)
                if not any(w in word for w in ('ctx', '5h', '7d', 'cache')):
                    self.assertEqual(len({c for _, c in pill}), 1, word)

    def test_text_identical_to_gauge_off(self):
        """去掉 SGR 后的文字与 gauge=off 完全一致（含各场景、各宽度、ascii 字形）。"""
        for extra in ('', 'glyphs = ascii'):
            with Sandbox(conf_extra=f'motion = off\n{extra}') as on, Sandbox(conf_extra=f'gauge = off\nmotion = off\n{extra}') as off:
                for (name, d, env), (_, d2, _) in zip(each_scenario(on), each_scenario(off)):
                    for c in (220, 100, 70):
                        self.assertEqual(strip(on.render(d, c, env=env)), strip(off.render(d2, c, env=env)),
                                         f'{name} C={c} {extra}')

    def test_gauge_off_has_no_fill_and_no_gauge_keys(self):
        with Sandbox(conf_extra='gauge = off') as sb:
            th = sb.theme()
            self.assertFalse([k for k in th if k[:2] in ('F_', 'E_', 'B_')])
            self.assertTrue(th['THEME'].endswith('/off/v8'), th['THEME'])
            pill = pill_with(self.render(sb, ctx=42), 'ctx')
            self.assertEqual(len({c for _, c in pill}), 1)

    def test_no_color_unchanged(self):
        with Sandbox(conf_extra='motion = off') as sb:
            o = sb.render(sb.stdin(q5=60, q7=82), env={'TERM': 'dumb', 'COLORTERM': ''})
            self.assertNotIn('\x1b', o)
            self.assertIn(' ctx 42% 419k ', o)

    def test_ascii_glyphs_fill(self):
        """ascii 端帽是带底色的空格：端帽同样随分界上色，宽度不变。"""
        with Sandbox(conf_extra='motion = off\nglyphs = ascii') as sb, Sandbox(conf_extra='motion = off') as nerd:
            th = sb.theme()
            d = sb.stdin(sid='a', ctx=60)
            cs = cells(sb.render(d, 220))
            text = ''.join(c for c, _ in cs)
            i = text.index('ctx 60%')
            # 向左找到本胶囊的左端帽：紧挨 "ctx" 的前一列（空格，随 60% 的填充是已填色）
            self.assertEqual(cs[i - 1][1], th['F_CTX'])
            j = text.index('419k') + 4
            self.assertEqual(cs[j][1], th['E_CTX'], '右端帽（最后一列）在没满时是未填色')
            # 同一数据 nerd 字形的胶囊总宽与 ascii 相同
            n = pill_with(nerd.render(nerd.stdin(sid='a', ctx=60), 220), 'ctx')
            width_ascii = j + 1 - (i - 1)
            self.assertEqual(len(n), width_ascii)
            self.assertEqual(fill_count(n, nerd.theme()['F_CTX']), expected_fill(len(n), 60))

    def test_256_colour_uses_distinct_cells_for_f_and_e(self):
        with Sandbox(conf_extra='motion = off') as sb:
            o = sb.render(sb.stdin(sid='x', ctx=50), 220, env={'COLORTERM': ''})
            self.assertNotRegex(o, r'\x1b\[[0-9;]*;m')
            th = sb.theme()
            xf, xe = th.get('X_F_CTX'), th.get('X_E_CTX')
            f = int(xf) if xf else x256(*map(int, th['F_CTX'].split(';')))
            e = int(xe) if xe else x256(*map(int, th['E_CTX'].split(';')))
            self.assertNotEqual(f, e)
            nums = [int(n) for n in re.findall(r'48;5;(\d+)', o)]
            self.assertIn(f, nums)
            self.assertIn(e, nums)

    def test_utf8_valid_in_c_locale_for_every_boundary(self):
        """LC_ALL=C 下分界按字节切会落进多字节字符（↻ 三个字节）里：每个百分比的输出都必须是合法 UTF-8，
        文字与 UTF-8 locale 下相同。"""
        with Sandbox(conf_extra='motion = off') as sb:
            sb.write_tok('c1', comp='3', q5lv='ok', q5out='1h42m', **{'in': '30.1M'}, out='290k')
            for p in range(2, 100, 7):
                d = sb.stdin('c1', ctx=p, q5=60, q7=82, cache=300)
                r = subprocess.run(['bash', SCRIPT], input=json.dumps(d).encode(), capture_output=True,
                                   env=dict(sb.env, COLUMNS='220', LC_ALL='C', LANG='C'), timeout=60)
                self.assertEqual((r.returncode, r.stderr), (0, b''))
                text = r.stdout.decode('utf-8')                 # 非法序列会在这里抛 UnicodeDecodeError
                self.assertIn('↻3', strip(text), p)
                self.assertEqual(strip(text), strip(sb.render(d, 220)), f'ctx {p}%：C locale 与 UTF-8 的文字不同')

    def test_wide_characters_are_never_split(self):
        """gput 单测：分界落在「用尽」中间时，宽字符整个归已填一侧，输出仍是合法 UTF-8（C 与 UTF-8 两种 locale）。"""
        with open(SCRIPT) as f:
            src = f.read()
        funcs = ''.join(re.search(rf'^{n}\(\) \{{.*?^\}}\n', src, re.M | re.S).group(0)
                        for n in ('utf8_first', 'gw', 'gbg', 'gsplit', 'gput'))
        for loc in ('C', LOCALE):
            for gn in range(0, 7):
                prog = (funcs + "E=$'\\033'; GFC='2;1;1;1'; GEC='2;2;2;2'; GX=0; GBG=''; out=''\n"
                        f'GN={gn} GT=-1\ngput "" "用尽 1" 6\nprintf "%s" "$out"\n')
                r = subprocess.run(['bash', '--noprofile', '--norc', '-c', prog], capture_output=True,
                                   env=dict(os.environ, LC_ALL=loc), timeout=60)
                self.assertEqual((r.returncode, r.stderr), (0, b''), (loc, gn))
                out = r.stdout.decode('utf-8')
                cs = cells(out)
                self.assertEqual(''.join(c for c, _ in cs[::1]).replace('用用', '用').replace('尽尽', '尽'), '用尽 1', (loc, gn))
                filled = fill_count(cs, '1;1;1')
                # 宽字符按起始列归属：起始列 < GN 的字符整个已填
                want = {0: 0, 1: 2, 2: 2, 3: 4, 4: 4, 5: 5, 6: 6}[gn]
                self.assertEqual(filled, want, (loc, gn, out))


class TimeTick(unittest.TestCase):
    """时间刻度（12-16）：5h / 7d 胶囊里，窗口时间过了多少就给那一列的字符加下划线。"""

    @staticmethod
    def ticks_full(out, word):
        """含 word 的胶囊里带下划线的列（从左端帽算第 0 列，宽字符按起始列）、胶囊总宽、按列排的字符
        （宽字符的第二列为空串，两端帽为空串）。"""
        for m in re.finditer(CAP_L + '(.*?)' + CAP_R, out):
            if word not in strip(m.group(1)):
                continue
            col, under, res, line = 1, False, [], ['']
            for sgr, ch in re.findall(r'\x1b\[([0-9;]*)m|([^\x1b])', m.group(1)):
                if ch:
                    if under:
                        res.append(col)
                    wide = unicodedata.east_asian_width(ch) in 'WF'
                    line += [ch, ''] if wide else [ch]
                    col += 2 if wide else 1
                elif sgr in ('4', '24', '0'):
                    under = sgr == '4'
            return res, col + 1, line + ['']
        raise AssertionError(strip(out))

    @classmethod
    def ticks(cls, out, word):
        """含 word 的胶囊里带下划线的列与胶囊总宽（见 ticks_full）。"""
        return cls.ticks_full(out, word)[:2]

    @staticmethod
    def want_col(w, left, window, line):
        """期望的刻度列：窗口已过占比 × 总宽向下取整、夹在两端帽之间；那一列是空格就顺延一列。"""
        c = min(w - 2, max(1, w * (window - left) // window))
        return c + 1 if line[c] == ' ' else c

    def frame(self, sb, t, left5=9000, left7=302400, env=None, tok=None, cols=220, **kw):
        d = sb.stdin('tk', **kw)
        for k, left in (('five_hour', left5), ('seven_day', left7)):
            if k in d.get('rate_limits', {}):
                d['rate_limits'][k]['resets_at'] = t + left
        if tok is not None:
            sb.write_tok('tk', **tok)
        return sb.render(d, cols, env=dict(frozen_at(sb, t), **(env or {})))

    def test_column_follows_elapsed_time(self):
        with Sandbox() as sb:
            for left in (18000, 17999, 13500, 9000, 4321, 60, 1):
                for env in ({}, {'LC_ALL': 'C'}):
                    got, w, line = self.ticks_full(self.frame(sb, sb.now, left5=left, q5=60, env=env), '5h')
                    self.assertEqual(got, [self.want_col(w, left, 18000, line)], (left, w, env))
            got, w, line = self.ticks_full(self.frame(sb, sb.now, left7=100000, q7=60), '7d')
            self.assertEqual(got, [self.want_col(w, 100000, 604800, line)])

    def test_shared_window_moves_the_tick_too(self):
        """本会话的 5h 窗口已过、显示的是别的会话共享的新窗口时，刻度也按新窗口算。"""
        with Sandbox() as sb:
            with open(os.path.join(sb.tmp, f'claude-sl-quota-{sb.now + 302400}.cache'), 'w') as f:
                f.write(f'{sb.now + 9000}\t60\t50\n')
            got, w, line = self.ticks_full(self.frame(sb, sb.now, left5=-10, q5=90, q7=50), '5h')
            self.assertEqual(got, [self.want_col(w, 9000, 18000, line)])

    def test_text_and_fill_are_unchanged(self):
        with Sandbox() as on, Sandbox(conf_extra='gauge = off') as off:
            a, b = (self.frame(sb, on.now, q5=60, q7=82) for sb in (on, off))
            self.assertEqual(strip(a), strip(b))
            self.assertNotIn('\x1b[4m', b, 'gauge = off 时没有液位可比，不画刻度')
            pill = pill_with(a, '5h')
            self.assertEqual(fill_count(pill, on.theme()['F_Q5']), expected_fill(len(pill), 60))

    def test_absent_when_window_is_unknown_or_used_up(self):
        with Sandbox() as sb:
            self.assertEqual(self.ticks(self.frame(sb, sb.now, q5=100), '5h')[0], [])
            self.assertEqual(self.ticks(self.frame(sb, sb.now, left5=18001, q5=60), '5h')[0], [])
            self.assertNotIn('\x1b[4m', self.frame(sb, sb.now, ctx=60), 'ctx 没有时间窗口')
            d = sb.stdin('tk', q5=60)
            del d['rate_limits']['five_hour']['resets_at']
            self.assertNotIn('\x1b[4m', sb.render(d))

    def test_tick_yields_to_flashing_number_and_keeps_wide_text_whole(self):
        with Sandbox(conf_extra='motion = on') as sb:
            self.frame(sb, sb.now, q5=60)
            for left, shown in ((12000, False), (6000, True)):         # 落在反显的数字上时让位，别处照画
                out = self.frame(sb, sb.now + 2, left5=left, q5=82)
                got, w, line = self.ticks_full(out, '5h')
                self.assertEqual(got, [self.want_col(w, left, 18000, line)] if shown else [], (left, shown))
                self.assertIn(f'48;2;{sb.theme()["T_BAD"]}m82%', out)
        with Sandbox() as sb:
            tok = dict(q5lv='bad', q5out='用尽')                       # 不拆宽字符
            for left in range(100, 18000, 900):
                for env in ({}, {'LC_ALL': 'C'}):
                    out = self.frame(sb, sb.now, left5=left, q5=99, tok=tok, env=env)
                    got, w, line = self.ticks_full(out, '5h')
                    self.assertEqual(len(got), 1, (left, env))
                    self.assertIn(min(w - 2, max(1, w * (18000 - left) // 18000)) - got[0], (-1, 0, 1))   # 宽字符第二列归起始列；空格顺延 +1
                    self.assertNotEqual(line[got[0]], ' ', (left, env, line))


    # ── 不落在空格上（12-16）：那一列是空格就顺延到下一列，像 `7d 60%_out 2d3h` 里多出来的一条横线才不会出现 ──
    def test_tick_never_underlines_a_space(self):
        with Sandbox(conf_extra='motion = off') as sb:
            tok = dict(q5lv='warn', q5out='1h42m', q7lv='high', q7out='1d1h')
            sb.write_tok('tk', **tok)
            seen, shifted, kinds = 0, 0, set()
            for window, word, key in ((18000, '5h', 'left5'), (604800, '7d', 'left7')):
                for left in range(60, window, window // 97):
                    for env in ({}, {'LC_ALL': 'C'}):
                        out = self.frame(sb, sb.now, **{key: left}, q5=60, q7=82, env=env)
                        got, w, line = self.ticks_full(out, word)
                        base = min(w - 2, max(1, w * (window - left) // window))
                        self.assertEqual(len(got), 1, (word, left, env))
                        self.assertNotEqual(line[got[0]], ' ', (word, left, env, line))
                        self.assertEqual(got, [self.want_col(w, left, window, line)], (word, left, env))
                        seen += 1
                        if line[base] == ' ':
                            shifted += 1
                            self.assertEqual(got[0], base + 1)
                            kinds.add('label' if line[base - 1] in 'hd' and base <= 4 else 'item')
            self.assertGreater(seen, 300)
            self.assertGreater(shifted, 10, '扫过的位置里应当有不少落在空格上，否则这条用例形同虚设')
            self.assertEqual(kinds, {'label', 'item'}, '标签后的空格与各项之间的空格都要碰到')

    def test_shift_keeps_wide_text_whole_and_stays_between_the_caps(self):
        with Sandbox(conf_extra='motion = off') as sb:
            tok = dict(q5lv='bad', q5out='用尽')
            for left in range(60, 18000, 83):
                for env in ({}, {'LC_ALL': 'C'}):
                    out = self.frame(sb, sb.now, left5=left, q5=99, tok=tok, env=env)
                    got, w, line = self.ticks_full(out, '5h')
                    out.encode('utf-8')                                  # 输出仍是合法 UTF-8
                    self.assertEqual(len(got), 1, (left, env))
                    self.assertTrue(1 <= got[0] <= w - 2, (left, env, got, w))
                    self.assertNotIn(line[got[0]], (' ', ''), (left, env, line))   # 既不是空格，也不是宽字符的后半列

    def test_text_and_fill_unchanged_by_the_shift(self):
        with Sandbox() as on, Sandbox(conf_extra='gauge = off') as off:
            for left in (14000, 9000, 5555, 1200):
                a, b = (self.frame(sb, on.now, left5=left, q5=60, q7=82) for sb in (on, off))
                self.assertEqual(strip(a), strip(b), left)
                pill = pill_with(a, '5h')
                self.assertEqual(fill_count(pill, on.theme()['F_Q5']), expected_fill(len(pill), 60), left)


class RelayGauge(unittest.TestCase):
    """日预算 / 网关限额胶囊的液位（12-16）。"""

    def pill(self, sb, word, spend=None, env=None, **tok):
        sb.write_tok('rg', rcost='4.20', **tok)
        return pill_with(sb.render(sb.stdin('rg', **({'spend': spend} if spend else {})), 220,
                                   env=dict(RELAY, **(env or {}))), word)

    def check(self, sb, pill, pct, fill='F_USD'):
        th = sb.theme()
        n, i = expected_fill(len(pill), pct), 0
        while i < n:                        # 宽字符在 pill 里占两格，不拆：起始列已填就整个算已填
            i += 2 if unicodedata.east_asian_width(pill[i][0]) in 'WF' else 1
        self.assertEqual([bg for _, bg in pill], [th[fill]] * i + [th['E_USD']] * (len(pill) - i), pct)

    def test_daily_budget_fills_by_amount(self):
        with Sandbox() as sb:
            for today, pct in (('0', 0), ('0.1', 0), ('5', 25), ('17', 85), ('18.1234567891', 90), ('20', 100), ('31', 100)):
                self.check(sb, self.pill(sb, '/$20.00', rtoday=today, rlimit='20', dlv='ok'), pct)

    def test_gateway_limit_fills_with_wide_label_in_any_locale(self):
        with Sandbox() as sb:
            for pct in range(0, 101, 7):
                for env in ({}, {'LC_ALL': 'C'}):
                    sp = {'used_percentage': pct, 'period': 'weekly'}
                    self.check(sb, self.pill(sb, '本周', spend=sp, env=env), pct)

    def test_both_limits_in_one_pill_follow_the_fuller_one(self):
        with Sandbox() as sb:
            for today, sp, want in (('5', 60, 60), ('17', 60, 85)):
                pill = self.pill(sb, '本周', spend={'used_percentage': sp, 'period': 'weekly'},
                                 rsource='local', rtoday=today, rlimit='20', dlv='ok')
                self.assertIn('/$20.00', ''.join(c for c, _ in pill))
                self.check(sb, pill, want)

    def test_fuller_limit_owns_fill_and_breathing(self):
        """日预算与网关限额同在一个胶囊：画已用% 更高的那个、呼吸也只看它，相等画预算；
        预算是「可能超支」时整个胶囊不画，「已达预算」按 100 比。"""
        def amount(today, lv='ok'):
            return dict(rtoday=str(today), rlimit='100', dlv=lv)

        def alert(kind):
            return dict(rtoday='21', rpartial='day', ralert=kind)

        with Sandbox(conf_extra='motion = on') as sb:
            env = frozen_at(sb, sb.now - sb.now % 4 + 2)          # 呼吸落在 B 这一拍

            def pill(sp, **tok):
                return self.pill(sb, '本周', spend={'used_percentage': sp, 'period': 'weekly'}, env=env, **tok)

            for name, tok, sp, splv, pct, fill in (
                    ('预算高，预算强红', amount(97), 60, 'ok', 97, 'B_USD'),
                    ('预算高，只有限额强红', amount(85), 60, 'bad', 85, 'F_USD'),
                    ('限额高，限额强红', amount(60), 97, 'ok', 97, 'B_USD'),
                    ('限额高，只有预算强红', amount(60, 'bad'), 85, 'ok', 85, 'F_USD'),
                    ('相等，只有预算强红', amount(90, 'bad'), 90, 'ok', 90, 'B_USD'),
                    ('相等，只有限额强红', amount(90), 90, 'bad', 90, 'F_USD'),
                    ('已达预算', alert('reached'), 60, 'ok', 100, 'B_USD')):
                with self.subTest(name):
                    self.check(sb, pill(sp, splv=splv, **tok), pct, fill)
            self.assertEqual({bg for _, bg in pill(97, **alert('possible'))}, {sb.theme()['P_USD']}, '可能超支')

    def test_dropped_limit_no_longer_fills_the_pill(self):
        """降级步骤丢掉其中一项后，液位只看还在场的那项（丢掉的那项原本更高）。"""
        for step, today, sp, gone in (('drop day', '70', 60, '/$100.00'), ('drop spend', '60', 70, '本周')):
            with self.subTest(step), Sandbox(conf_extra=f'step = {step}') as sb:
                sb.write_tok('rg', rcost='4.20', rtoday=today, rlimit='100', dlv='ok')
                d = sb.stdin('rg', spend={'used_percentage': sp, 'period': 'weekly'})
                word = '/$100.00' if gone == '本周' else '本周'
                wide, narrow = (pill_with(sb.render(d, c, env=RELAY), word) for c in (220, 40))
                self.check(sb, wide, 70)
                self.assertNotIn(gone, ''.join(c for c, _ in narrow))
                self.check(sb, narrow, 60)

    def test_budget_alerts_without_amount(self):
        """「已达预算」按满画；「可能超支」没有可信百分比，保持纯色。"""
        with Sandbox() as sb:
            tok = dict(rsource='local', rtoday='21', rpartial='day')
            self.check(sb, self.pill(sb, '达', ralert='reached', **tok), 100)
            pill = self.pill(sb, '能', ralert='possible', env={'PCT': '40'}, **tok)
            self.assertEqual({bg for _, bg in pill}, {sb.theme()['P_USD']})

    def test_breathes_only_when_the_fuller_limit_is_critical(self):
        with Sandbox(conf_extra='motion = on') as sb:
            t = sb.now - sb.now % 4 + 2
            for pct, fill in ((97, 'B_USD'), (90, 'F_USD')):
                pill = self.pill(sb, '本周', spend={'used_percentage': pct, 'period': 'weekly'}, env=frozen_at(sb, t))
                self.check(sb, pill, pct, fill)

    def test_inherited_environment_does_not_skip_width_calculation(self):
        with Sandbox() as sb:
            sb.env.pop('COLUMNS', None)
            pill = pill_with(sb.render(sb.stdin('wc', ctx=60), None, env={'WCALC': '1'}), 'ctx')
            self.assertEqual(fill_count(pill, sb.theme()['F_CTX']), expected_fill(len(pill), 60))

    def test_text_is_unchanged_and_cost_pill_stays_plain(self):
        with Sandbox() as on, Sandbox(conf_extra='gauge = off') as off:
            outs = []
            for sb in (on, off):
                sb.write_tok('rg', rcost='4.20', rtoday='5', rlimit='20', dlv='warn', dout='3h10m')
                outs.append(sb.render(sb.stdin('rg'), 220, env=RELAY))
            self.assertEqual(strip(outs[0]), strip(outs[1]))
            self.assertEqual({bg for _, bg in pill_with(outs[0], '$4.20')}, {on.theme()['P_USD']})


class CacheGauge(unittest.TestCase):
    """cache 将过期的黄色胶囊的液位（12-16）：已填比例 = 剩余秒数 ÷ (TTL/6)，从左填起，往下退；
    只用于黄色告警，cold（红）与 gauge = off 保持纯色；去掉 SGR 后的文字不变。"""

    TTL = {'1h': 3600, '5m': 300}

    def frame(self, sb, left, ttl='1h', env=None, sid='cg'):
        """剩余 left 秒（≤ 0 即已过期）的一帧；时间钉在 sb.now，省得跨秒。"""
        d = sb.stdin(sid)
        d['prompt_cache'] = {'warm': True, 'caching_observed': True, 'ttl': ttl, 'expires_at': sb.now + left,
                             'recache_tokens_if_cold': 326000}
        return sb.render(d, 220, env=dict(frozen_at(sb, sb.now), **(env or {})))

    def want(self, left, ttl):
        """期望的填充百分比：剩余 ÷ (TTL/6) 向下取整，还有剩余时至少 1。"""
        p = left * 600 // self.TTL[ttl]
        return max(p, 1) if left > 0 else 0

    def test_fill_follows_remaining_time_for_both_ttls(self):
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            for ttl, lefts in (('1h', (599, 540, 450, 300, 150, 60, 6, 1)), ('5m', (49, 40, 25, 10, 5, 1))):
                fills, widths = [], []
                for left in lefts:
                    pill = pill_with(self.frame(sb, left, ttl), 'cache')
                    f, e = fill_count(pill, th['F_NEU']), fill_count(pill, th['E_NEU'])
                    self.assertEqual(f, expected_fill(len(pill), self.want(left, ttl)), (ttl, left, len(pill)))
                    self.assertEqual(f + e, len(pill), f'{ttl} {left}s：有列既不是已填色也不是未填色')
                    fills.append(f)
                    widths.append(len(pill))
                self.assertEqual(fills, sorted(fills, reverse=True), f'{ttl}：液面该一直往下退 {fills}')
                self.assertEqual(fills[0], widths[0] - 1, f'{ttl}：刚出现时接近满（没满，右帽不填）')
                self.assertEqual(fills[-1], 1, f'{ttl}：没到 0 时至少留一列')

    def test_half_and_full_scale_columns(self):
        """剩余恰为一半（TTL/12）时填一半；刚出现（TTL/6 − 1 秒）几乎满；剩余不足 1 秒（不到 0）时空。"""
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            for ttl, half, top in (('1h', 300, 599), ('5m', 25, 49)):
                w = len(pill_with(self.frame(sb, half, ttl), 'cache'))
                self.assertEqual(fill_count(pill_with(self.frame(sb, half, ttl), 'cache'), th['F_NEU']), (w + 1) // 2, ttl)
                self.assertEqual(fill_count(pill_with(self.frame(sb, top, ttl), 'cache'), th['F_NEU']), w - 1, ttl)
            d = sb.stdin('cg')                                   # 剩 0.5 秒：还没过期，已填为 0
            d['prompt_cache'] = {'warm': True, 'caching_observed': True, 'ttl': '1h', 'expires_at': sb.now + 0.5,
                                 'recache_tokens_if_cold': 1}
            pill = pill_with(sb.render(d, 220, env=frozen_at(sb, sb.now)), 'cache 0s')
            self.assertEqual((fill_count(pill, th['F_NEU']), fill_count(pill, th['E_NEU'])), (0, len(pill)))

    def test_only_the_warning_state_draws_a_level(self):
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            pill = pill_with(self.frame(sb, -5), 'cache cold')              # cold：纯色 P_NEU
            self.assertEqual({bg for _, bg in pill}, {th['P_NEU']})
            for left in (600, 1200, 3000):                                   # 未到 TTL/6：不是黄色胶囊
                out = self.frame(sb, left)
                self.assertFalse({bg for _, bg in cells(out)} & {th['F_NEU'], th['E_NEU']}, left)
            tail = pill_with(self.frame(sb, 1000), 'cache 16m')              # 尾段弱化显示：照旧
            self.assertEqual({bg for _, bg in tail}, {th['P_TAIL']})

    def test_text_is_unchanged_and_gauge_off_is_plain(self):
        with Sandbox(conf_extra='motion = off') as on, Sandbox(conf_extra='gauge = off\nmotion = off') as off:
            th = off.theme()
            self.assertFalse([k for k in th if 'NEU' in k and k[:2] in ('F_', 'E_')])
            for ttl, left in (('1h', 450), ('1h', 6), ('5m', 25)):
                a, b = self.frame(on, left, ttl), self.frame(off, left, ttl)
                self.assertEqual(strip(a), strip(b), (ttl, left))
                self.assertIn('cache', strip(a))
                self.assertEqual({bg for _, bg in pill_with(b, 'cache')}, {th['P_NEU']}, 'gauge = off 时仍是纯色')

    def test_no_colour_ascii_and_256_colour(self):
        with Sandbox(conf_extra='motion = off') as sb:
            d = {'TERM': 'dumb', 'COLORTERM': ''}
            o = self.frame(sb, 300, env=d)
            self.assertNotIn('\x1b', o)
            bare = lambda x: ' '.join(strip(x).replace('\ue0b6', '').replace('\ue0b4', '').split())   # 去掉端帽 / 多余空格
            self.assertEqual(bare(o), bare(self.frame(sb, 300)))
            th = sb.theme()
            o = self.frame(sb, 300, env={'COLORTERM': ''})
            self.assertNotRegex(o, r'\x1b\[[0-9;]*;m')
            f = int(th.get('X_F_NEU') or x256(*map(int, th['F_NEU'].split(';'))))
            e = int(th.get('X_E_NEU') or x256(*map(int, th['E_NEU'].split(';'))))
            self.assertNotEqual(f, e)
            nums = [int(n) for n in re.findall(r'48;5;(\d+)', o)]
            self.assertIn(f, nums)
            self.assertIn(e, nums)
        with Sandbox(conf_extra='motion = off\nglyphs = ascii') as sb, Sandbox(conf_extra='motion = off') as nerd:
            th = sb.theme()
            cs = cells(self.frame(sb, 300))
            text = ''.join(c for c, _ in cs)
            i, j = text.index('cache 5m'), text.index('+326k') + len('+326k')
            pill = cs[i - 1:j + 1]                                           # ascii 端帽是带底色的空格，也算一列
            n = pill_with(self.frame(nerd, 300), 'cache')
            self.assertEqual(len(pill), len(n))
            self.assertEqual(fill_count(pill, th['F_NEU']), expected_fill(len(pill), 50))
            self.assertEqual(fill_count(pill, th['F_NEU']) + fill_count(pill, th['E_NEU']), len(pill))

    def test_separators_and_text_stay_on_the_level(self):
        """胶囊内的分隔符、黄色文字都按列落在已填 / 未填色上（只有 F_NEU / E_NEU 两种底色，没有串到别的色）。"""
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            for left in (580, 320, 90):
                pill = pill_with(self.frame(sb, left), 'cache')
                f = fill_count(pill, th['F_NEU'])
                self.assertEqual([bg for _, bg in pill], [th['F_NEU']] * f + [th['E_NEU']] * (len(pill) - f), left)

    def test_old_palette_without_the_neutral_pair_falls_back_to_plain(self):
        """升级前的色板（首行版本不符、没有 F_NEU / E_NEU）：先按胶囊底色显示，不闪无色；版本相符却缺键则整份不用。"""
        with Sandbox(conf_extra='motion = off') as sb:
            tc = next(os.path.join(sb.tmp, f) for f in os.listdir(sb.tmp)
                      if f.startswith('claude-sl-theme-') and f.endswith('.cache'))
            th = sb.theme()
            with open(tc) as f:
                first = f.readline().rstrip('\n')
            self.assertTrue(first.endswith('/v8'), first)
            body = ''.join(f'{k}={v}\n' for k, v in th.items() if k not in ('THEME', 'F_NEU', 'E_NEU'))
            with open(tc, 'w') as f:
                f.write(first[:-1] + '7\n' + body)                          # 旧版本：缺键回退成 P_NEU
            o = self.frame(sb, 300)
            self.assertIn('38;2;', o)
            self.assertNotRegex(o, r'\x1b\[[0-9;]*;m')
            self.assertEqual({bg for _, bg in pill_with(o, 'cache')}, {th['P_NEU']})
            self.assertIn('cache 5m', strip(o))
            with open(tc, 'w') as f:
                f.write(first + '\n' + body)                                # 版本相符却缺键：整行无色
            o = self.frame(sb, 300)
            self.assertNotIn('\x1b', o)
            self.assertIn('cache 5m', strip(o))


class Motion(unittest.TestCase):
    """动效：呼吸（强红时液面在 F 与 B 间切换）与跨档提示（档位变化后 6 秒反显百分比数字）。"""

    @staticmethod
    def reverse(th, fg_key, bg_key):
        """反显块的 SGR：粗体 + 字色 + 底色。"""
        return f'\x1b[1;38;2;{th[fg_key]};48;2;{th[bg_key]}m'

    def frame(self, sb, t, sid='m1', **kw):
        """在时刻 t（脚本看到的 now）渲染一帧。"""
        return sb.render(sb.stdin(sid, **kw), 220, env=frozen_at(sb, t))

    def seen(self, sb, sid='m1'):
        p = os.path.join(sb.tmp, f'claude-sl-seen-{sid}.cache')
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return f.read()

    # ── 呼吸 ─────────────────────────────────────────────────────────────
    def test_breathing_alternates_every_two_seconds_when_critical(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            base = sb.now - sb.now % 4              # (t/2)%2：t 为 4 的倍数 → 0（F），+2 → 1（B）
            for t, key in ((base, 'F_Q5'), (base + 1, 'F_Q5'), (base + 2, 'B_Q5'), (base + 3, 'B_Q5'), (base + 4, 'F_Q5')):
                pill = pill_with(self.frame(sb, t, q5=97, sid=f'b{t}'), '5h')
                self.assertEqual(fill_count(pill, th[key]), expected_fill(len(pill), 97), (t, key))
                self.assertEqual(fill_count(pill, th['E_Q5']), len(pill) - expected_fill(len(pill), 97), t)

    def test_no_breathing_below_critical_or_when_motion_off(self):
        with Sandbox(conf_extra='motion = on') as sb, Sandbox(conf_extra='motion = off') as off:
            base = sb.now - sb.now % 4
            for t in (base, base + 2):
                pill = pill_with(self.frame(sb, t, q5=90, sid=f'n{t}'), '5h')       # BAD 档，非 CRIT
                self.assertEqual(fill_count(pill, sb.theme()['F_Q5']), expected_fill(len(pill), 90), t)
                pill = pill_with(self.frame(off, t, q5=97, sid=f'o{t}'), '5h')      # motion = off
                self.assertEqual(fill_count(pill, off.theme()['F_Q5']), expected_fill(len(pill), 97), t)

    def test_breathing_covers_ctx_and_7d_and_needs_gauge(self):
        with Sandbox(conf_extra='motion = on') as sb, Sandbox(conf_extra='motion = on\ngauge = off') as nog:
            th = sb.theme()
            t = sb.now - sb.now % 4 + 2
            out = self.frame(sb, t, ctx=97, q7=98, sid='c')
            for word, key, p in (('ctx', 'B_CTX', 97), ('7d', 'B_Q7', 98)):
                pill = pill_with(out, word)
                self.assertEqual(fill_count(pill, th[key]), expected_fill(len(pill), p), word)
            pill = pill_with(self.frame(nog, t, ctx=97, sid='c'), 'ctx')
            self.assertEqual(len({c for _, c in pill}), 1, 'gauge = off 时没有液面可呼吸')

    # ── 跨档提示 ─────────────────────────────────────────────────────────
    def test_first_frame_records_without_flash(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            out = self.frame(sb, sb.now, ctx=75, q5=60, sid='f1')
            self.assertNotIn('\x1b[1;38;2;' + th['E_CTX'], out)
            self.assertEqual(self.seen(sb, 'f1'), '1\t0\t1\t0\t-\t-\n')       # ctx 75 ≥ CTX_WARN(70)、5h 60 ≥ WARN_AT(50)；7d 没有

    def test_hidden_7d_still_records_its_tier(self):
        """7d 低于 WARN_AT 时不显示，档位照记：涨到要显示的那一帧就反显。"""
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            out = self.frame(sb, sb.now, ctx=None, q7=30, sid='h7')              # ctx、5h 都没有时也要记
            self.assertNotIn('7d', strip(out))
            self.assertEqual(self.seen(sb, 'h7'), '-\t-\t-\t-\t0\t0\n')
            out = self.frame(sb, sb.now + 1, ctx=None, q7=60, sid='h7')
            self.assertIn(self.reverse(th, 'E_Q7', 'T_NEU') + '60%', out)

    def test_crossing_flashes_for_six_seconds_then_stops(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            t0 = sb.now
            self.frame(sb, t0, ctx=50, sid='x1')                               # 记录：ctx 档 0
            out = self.frame(sb, t0 + 10, ctx=75, sid='x1')                    # 升到 WARN 档
            self.assertIn(self.reverse(th, 'E_CTX', 'T_WARN') + '75%', out)
            self.assertEqual(self.seen(sb, 'x1'), f'1\t{t0 + 10}\t-\t-\t-\t-\n')
            for dt, want in ((0, True), (3, True), (5, True), (6, False), (20, False)):   # 跨档那一帧在 t0 + 10
                out = self.frame(sb, t0 + 10 + dt, ctx=75, sid='x1')
                self.assertEqual(self.reverse(th, 'E_CTX', 'T_WARN') in out, want, f'跨档后 +{dt}s')
            # 反显只盖数字与 %，标签与空格不动，去掉 SGR 后文字不变
            out = self.frame(sb, t0 + 11, ctx=75, sid='x1')
            seq = self.reverse(th, 'E_CTX', 'T_WARN')
            before, after = out.split(seq)
            self.assertTrue(before.endswith(' ') or strip(before).endswith('ctx '), repr(before[-40:]))
            self.assertTrue(after.startswith('75%'))
            self.assertIn('ctx 75% 419k', strip(out))

    def test_downward_crossing_also_flashes(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            self.frame(sb, sb.now, q5=85, sid='d1')
            out = self.frame(sb, sb.now + 1, q5=40, sid='d1')                  # 降到 0 档，角色回到 PRI：底 = T_NEU
            self.assertIn(self.reverse(th, 'E_Q5', 'T_NEU') + '40%', out)

    def test_flash_colours_follow_the_role(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            # (前一帧, 这一帧, ctx 的角色色, 5h 的角色色)：ctx ≥ 70 黄、≥ 90 红、≥ 95 强红；额度 ≥ 80 红、≥ 95 强红，其余常态
            for p0, p, ctx_role, q5_role in ((50, 85, 'T_WARN', 'T_BAD'), (85, 97, 'T_CRIT', 'T_CRIT'),
                                             (40, 75, 'T_WARN', 'T_NEU'), (85, 40, 'T_NEU', 'T_NEU')):
                sid = f'r{p0}-{p}'
                self.frame(sb, sb.now, ctx=p0, q5=p0, sid=sid)
                out = self.frame(sb, sb.now + 1, ctx=p, q5=p, sid=sid)
                self.assertIn(self.reverse(th, 'E_Q5', q5_role) + f'{p}%', out, (p0, p, '5h'))
                self.assertIn(self.reverse(th, 'E_CTX', ctx_role) + f'{p}%', out, (p0, p, 'ctx'))

    def test_same_tier_does_not_flash_or_rewrite(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            self.frame(sb, sb.now, ctx=30, sid='s1')
            path = os.path.join(sb.tmp, 'claude-sl-seen-s1.cache')
            os.utime(path, (1, 1))
            out = self.frame(sb, sb.now + 1, ctx=60, sid='s1')                 # 同在 0 档
            self.assertNotIn('\x1b[1;38;2;' + th['E_CTX'], out)
            self.assertEqual(os.stat(path).st_mtime, 1, '档位没变也重写了状态文件')

    def test_flash_also_works_with_gauge_off(self):
        with Sandbox(conf_extra='motion = on\ngauge = off') as sb:
            th = sb.theme()
            self.frame(sb, sb.now, ctx=50, sid='go')
            out = self.frame(sb, sb.now + 1, ctx=75, sid='go')
            self.assertIn(self.reverse(th, 'P_CTX', 'T_WARN') + '75%', out)    # 字 = 胶囊底色 P_
            pill = pill_with(out, 'ctx')
            tail = out.split(self.reverse(th, 'P_CTX', 'T_WARN'))[1]
            self.assertTrue(tail.startswith('75%\x1b[48;2;' + th['P_CTX'] + 'm'), '反显之后底色没有回到胶囊底色')
            self.assertEqual(len({c for _, c in pill} - {th['T_WARN']}), 1)

    def test_missing_item_keeps_old_record(self):
        with Sandbox(conf_extra='motion = on') as sb:
            self.frame(sb, sb.now, ctx=30, q5=60, sid='k1')
            self.assertEqual(self.seen(sb, 'k1'), '0\t0\t1\t0\t-\t-\n')
            self.frame(sb, sb.now + 5, ctx=75, sid='k1')                       # 5h 这一帧缺失
            self.assertEqual(self.seen(sb, 'k1'), f'1\t{sb.now + 5}\t1\t0\t-\t-\n')
            th = sb.theme()
            out = self.frame(sb, sb.now + 6, ctx=75, q5=85, sid='k1')          # 5h 回来：旧记录是 1，现在 2 → 提示
            self.assertIn(self.reverse(th, 'E_Q5', 'T_BAD') + '85%', out)
            self.assertEqual(self.seen(sb, 'k1'), f'1\t{sb.now + 5}\t2\t{sb.now + 6}\t-\t-\n')

    def test_tiers_use_the_right_thresholds(self):
        with Sandbox(conf_extra='motion = on\nctx_warn = 20\nctx_bad = 40\nwarn_at = 10\nbad_at = 30\ncrit_at = 50') as sb:
            for ctx, tier in ((19, 0), (20, 1), (39, 1), (40, 2), (49, 2), (50, 3), (100, 3)):
                self.frame(sb, sb.now, ctx=ctx, sid=f'th{ctx}')
                self.assertTrue(self.seen(sb, f'th{ctx}').startswith(f'{tier}\t'), (ctx, self.seen(sb, f'th{ctx}')))
            for q5, tier in ((9, 0), (10, 1), (29, 1), (30, 2), (49, 2), (50, 3)):
                d = sb.stdin(f'tq{q5}', q5=q5)
                sb.render(d, 220, env=frozen_at(sb, sb.now))
                self.assertIn(f'\t{tier}\t0\t', self.seen(sb, f'tq{q5}'), (q5, self.seen(sb, f'tq{q5}')))

    # ── 状态文件不可信 ────────────────────────────────────────────────────
    def test_bad_state_files_are_treated_as_absent(self):
        bad = ('garbage', '', '9\t0\t-\t-\t-\t-', '1\tx\t-\t-\t-\t-', '1\t0\t-\t-\t-', '1\t0\t-\t-\t-\t-\textra',
               '1\t0\t-\t-\t-\t-' + ' ' * 200, '1\t' + '9' * 19 + '\t-\t-\t-\t-', '1\t5\t0\t-\t-\t-', '\t\t\t\t\t')
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            for i, content in enumerate(bad):
                sid = f'bad{i}'
                with open(os.path.join(sb.tmp, f'claude-sl-seen-{sid}.cache'), 'w') as f:
                    f.write(content + '\n')
                r = sb.render(sb.stdin(sid, ctx=75), 220, env=frozen_at(sb, sb.now), raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''), content)
                self.assertNotIn('\x1b[1;38;2;' + th['E_CTX'], r.stdout, f'坏状态文件触发了提示：{content!r}')
                self.assertEqual(self.seen(sb, sid), '1\t0\t-\t-\t-\t-\n', f'坏状态文件没有被重写：{content!r}')

    def test_symlinked_state_file_is_not_followed(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            target = os.path.join(sb.dir, 'target')
            with open(target, 'w') as f:
                f.write(f'0\t{sb.now}\t-\t-\t-\t-\n')                 # 若被读取：ctx 档 0、刚刚记录 → 75% 时会提示
            os.symlink(target, os.path.join(sb.tmp, 'claude-sl-seen-sl.cache'))
            r = sb.render(sb.stdin('sl', ctx=75), 220, env=frozen_at(sb, sb.now), raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertNotIn('\x1b[1;38;2;' + th['E_CTX'], r.stdout, '跟随了符号链接里的记录')
            with open(target) as f:
                self.assertEqual(f.read(), f'0\t{sb.now}\t-\t-\t-\t-\n', '符号链接的目标被改写了')

    def test_future_timestamp_counts_as_old(self):
        with Sandbox(conf_extra='motion = on') as sb:
            th = sb.theme()
            with open(os.path.join(sb.tmp, 'claude-sl-seen-fu.cache'), 'w') as f:
                f.write(f'1\t{sb.now + 100000}\t-\t-\t-\t-\n')
            out = self.frame(sb, sb.now, ctx=75, sid='fu')                   # 档位相同，时刻在未来 → 按 0 算 → 不提示
            self.assertNotIn('\x1b[1;38;2;' + th['E_CTX'], out)

    def test_unwritable_or_directory_state_path_is_silent(self):
        with Sandbox(conf_extra='motion = on') as sb:
            os.mkdir(os.path.join(sb.tmp, 'claude-sl-seen-dr.cache'))
            r = sb.render(sb.stdin('dr', ctx=75), 220, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn('ctx 75%', strip(r.stdout))
            self.assertEqual(os.listdir(os.path.join(sb.tmp, 'claude-sl-seen-dr.cache')), [], '写进了同名目录')

    # ── 开关与前提 ────────────────────────────────────────────────────────
    def test_motion_off_is_static_and_writes_nothing(self):
        with Sandbox(conf_extra='motion = off') as sb:
            th = sb.theme()
            base = sb.now - sb.now % 4
            outs = []
            for t in (base, base + 2, base + 4):
                outs.append(self.frame(sb, t, ctx=50, q5=97, sid='mo'))
                outs.append(self.frame(sb, t, ctx=75, q5=60, sid='mo'))
            self.assertEqual(outs[0::2][0], outs[0::2][1], '呼吸没有关掉')
            self.assertEqual(outs[0::2][0], outs[0::2][2])
            for o in outs:
                self.assertNotIn('\x1b[1;38;2;' + th['E_CTX'], o, '跨档提示没有关掉')
            self.assertEqual([f for f in os.listdir(sb.tmp) if f.startswith(('claude-sl-seen-', '.claude-sl-seen-'))], [])

    def test_no_session_id_or_no_cache_root_skips_state(self):
        with Sandbox(conf_extra='motion = on') as sb:
            d = sb.stdin('x', ctx=75)
            del d['session_id']
            r = sb.render(d, 220, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            r = sb.render(sb.stdin('nr', ctx=75), 220, env={'CLAUDE_SL_TMP': os.path.join(sb.dir, 'nonexistent')}, raw=True)
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertEqual([f for f in os.listdir(sb.tmp) if 'seen' in f], [])
            self.assertFalse(os.path.exists(os.path.join(sb.dir, 'nonexistent')))

    def test_no_colour_skips_state(self):
        with Sandbox(conf_extra='motion = on') as sb:
            sb.render(sb.stdin('nc', ctx=75), 220, env={'TERM': 'dumb', 'COLORTERM': ''})
            self.assertIsNone(self.seen(sb, 'nc'))

    def test_state_file_is_private_and_leaves_no_temp_files(self):
        with Sandbox(conf_extra='motion = on') as sb:
            self.frame(sb, sb.now, ctx=75, sid='pv')
            st = os.stat(os.path.join(sb.tmp, 'claude-sl-seen-pv.cache'))
            self.assertEqual(st.st_mode & 0o777, 0o600)
            self.assertEqual([f for f in os.listdir(sb.tmp) if f.startswith('.claude-sl-seen-')], [])

    def test_config_and_facts(self):
        with Sandbox(conf_extra='gauge = off\nmotion = off') as sb:
            f = facts(sb)[0]
            self.assertEqual((f['gauge'], f['motion'], f['conf_bad']), ('off', 'off', ''))
        with Sandbox(conf_extra='motion = on\ngauge = on') as sb:
            f = facts(sb)[0]
            self.assertEqual((f['gauge'], f['motion'], f['conf_bad']), ('on', 'on', ''))
        with Sandbox(conf_extra='gauge = maybe\nmotion = 1') as sb:        # 非法值：忽略（沿用此前的值）并报给诊断
            f = facts(sb)[0]
            self.assertEqual((f['gauge'], f['motion'], f['conf_bad']), ('on', 'off', 'gauge motion'))
        # 没有配置文件时两者都默认开（RENDERER_FACTS 在不存在的配置目录下取自述）
        self.assertEqual((RENDERER_FACTS['gauge'], RENDERER_FACTS['motion']), ('on', 'on'))
        self.assertTrue(RENDERER_FACTS['theme_want'].endswith('/on/v8'), RENDERER_FACTS['theme_want'])


class QuotaShareRender(unittest.TestCase):
    """账号级额度共享（12-16）的同步路径：读 $SLT/claude-sl-quota-<7d 重置时刻>.cache，
    只用内建、不 fork。逐项决定显示值：stdin 的 raw 与 token 缓存里的 q5raw / q7raw 不同
    （刚变、后台还没发布）或缓存没有 raw → 用 stdin；否则用共享值。"""

    def setUp(self):
        self.sb = Sandbox(conf_extra='status_page = off')
        self.sb.__enter__()
        self.addCleanup(self.sb.__exit__, None, None, None)

    def case(self, sid='a', q5=24, q7=40, shared=None, raw=True, cache_extra=None, stdin_edit=None):
        """写好 token 缓存（带本会话上次发布的 raw）与共享文件，返回 (stdin, 渲染结果去色)。"""
        sb = self.sb
        d = sb.stdin(sid, q5=q5, q7=q7)
        if stdin_edit:
            stdin_edit(d)
        rl = d['rate_limits']
        r5, r7 = rl['five_hour']['resets_at'], rl['seven_day']['resets_at']
        tok = dict(q5lv='ok', q5out='1h10m', q5reset=str(r5), q7reset=str(r7))
        if raw:
            tok.update(q5raw=f'{q5},{r5}', q7raw=f'{q7},{r7}')
        tok.update(cache_extra or {})
        sb.write_tok(sid, **tok)
        if shared is not None:
            self.put(r7, shared if isinstance(shared, str) else f'{r5}\t{shared[0]}\t{shared[1]}\n')
        return d, strip(sb.render(d, 220))

    def put(self, r7, text):
        with open(os.path.join(self.sb.tmp, f'claude-sl-quota-{r7}.cache'), 'w') as f:
            f.write(text)

    def test_idle_session_shows_the_shared_value(self):
        _, out = self.case(q5=24, q7=60, shared=(30, 66))
        self.assertIn('5h 30%', out)
        self.assertIn('7d 66%', out)

    def test_without_a_shared_file_stdin_is_used(self):
        _, out = self.case(q5=24, q7=60)
        self.assertIn('5h 24%', out)
        self.assertIn('7d 60%', out)

    def test_own_new_reading_is_used_at_once(self):
        """stdin 的 raw 与缓存里的不同（刚收到响应、后台还没发布）：立即用 stdin，不等后台。"""
        _, out = self.case(q5=31, q7=61, shared=(30, 66), cache_extra=dict(q5raw='24,1', q7raw='60,1'))
        self.assertIn('5h 31%', out)
        self.assertIn('7d 61%', out)

    def test_a_reading_seen_in_any_terminal_of_the_session_counts_as_seen(self):
        """同一会话开在几个终端里：缓存里有每个进程上次的 raw。哪一份与本帧相同都算助手见过，用共享值；都不同才用 stdin。"""
        sb = self.sb
        rl = sb.stdin('a', q5=24, q7=60)['rate_limits']
        r5, r7 = rl['five_hour']['resets_at'], rl['seven_day']['resets_at']
        self.put(r7, f'{r5}\t30\t66\n')
        with open(os.path.join(sb.tmp, 'claude-sl-tok-a.cache'), 'w') as f:
            f.write(tok_line() + ''.join(f'q5raw={p5},{r5}\nq7raw={p7},{r7}\n' for p5, p7 in ((24, 60), (28, 64), (30, 66))))
        for own, want in (((24, 60), (30, 66)), ((28, 64), (30, 66)), ((30, 66), (30, 66)), ((31, 67), (31, 67))):
            with self.subTest(own):
                out = strip(sb.render(sb.stdin('a', q5=own[0], q7=own[1]), 220))
                self.assertIn(f'5h {want[0]}%', out)
                self.assertIn(f'7d {want[1]}%', out)

    def test_cache_without_raw_uses_stdin(self):
        _, out = self.case(q5=24, q7=60, shared=(30, 66), raw=False)
        self.assertIn('5h 24%', out)
        self.assertIn('7d 60%', out)

    def test_stale_token_cache_ignores_raw_and_shared_ones_alike(self):
        """token 缓存过期后读数与 raw 一并丢弃：缓存没有 raw → 用 stdin。"""
        self.case(q5=24, q7=60, shared=(30, 66))
        with open(os.path.join(self.sb.tmp, 'claude-sl-tok-a.cache.ts'), 'w') as f:
            f.write(f'{self.sb.now - 10 * 86400}\n')
        out = strip(self.sb.render(self.sb.stdin('a', q5=24, q7=60), 220))
        self.assertIn('5h 24%', out)

    def test_shared_value_rounds_like_stdin(self):
        for n, (shared, want) in enumerate((('29.6', '30'), ('29.499', '29'), ('29.5', '30'), ('99.6', '99'),
                                            ('99.999', '99'), ('100', '100'), ('0', '0'), ('0.4', '0'))):
            with self.subTest(shared=shared):
                d, out = self.case(sid=f'r{n}', q5=10, q7=10, shared=(shared, '10'))
                same, out2 = self.case(sid=f's{n}', q5=float(shared), q7=10, raw=False)     # 同一个数从 stdin 来
                got = re.search(r'5h (\d+)%|5h(\d+)%', out).group(1)
                self.assertEqual(got, want)
                self.assertEqual(re.search(r'5h (\d+)%', out2).group(1), want, 'stdin 与共享值取整口径不同')

    def test_exhausted_shared_value_shows_exhausted(self):
        _, out = self.case(q5=90, q7=60, shared=(100, 66))
        self.assertIn('5h 100%', out)
        self.assertIn('用尽', out)

    def test_newer_five_hour_window_replaces_the_old_one(self):
        """本会话还拿着旧 5h 窗口的读数，别的会话已进入新窗口：显示新窗口的百分比与倒计时。"""
        sb = self.sb
        d = sb.stdin('a', q5=90, q7=60)
        r5 = d['rate_limits']['five_hour']['resets_at']
        new5 = r5 + 2 * 3600
        d, out = self.case(q5=90, q7=60, shared=f'{new5}\t55\t66\n')
        self.assertIn('5h 55%', out)
        self.assertIn('↺4h13m', out)
        self.assertNotIn('90%', out)

    def test_expired_own_window_adopts_the_shared_new_one(self):
        def expire(d):
            d['rate_limits']['five_hour']['resets_at'] = self.sb.now - 5
        new5 = self.sb.now + 4 * 3600 + 30
        d, out = self.case(q5=90, q7=60, shared=f'{new5}\t55\t66\n', stdin_edit=expire)
        self.assertIn('5h 55%', out)

    def test_expired_own_window_without_a_newer_shared_one_hides_the_item(self):
        def expire(d):
            d['rate_limits']['five_hour']['resets_at'] = self.sb.now - 5
        past = self.sb.now - 3
        _, out = self.case(q5=90, q7=60, shared=f'{past}\t55\t66\n', stdin_edit=expire)
        self.assertNotIn('5h', out)

    def test_shared_window_that_is_already_over_is_ignored(self):
        past = self.sb.now - 3
        _, out = self.case(q5=24, q7=60, shared=f'{past}\t99\t66\n')
        self.assertIn('5h 24%', out)
        self.assertIn('7d 66%', out)

    def test_impossible_shared_window_is_ignored(self):
        _, out = self.case(q5=24, q7=60, shared=f'{self.sb.now + 30 * 86400}\t3\t66\n')
        self.assertIn('5h 24%', out)
        self.assertIn('7d 66%', out)

    def test_older_shared_window_does_not_override_stdin(self):
        r5 = self.sb.stdin('a', q5=1)['rate_limits']['five_hour']['resets_at']
        _, out = self.case(q5=24, q7=60, shared=f'{r5 - 3600}\t80\t66\n')
        self.assertIn('5h 24%', out)

    def test_forecast_follows_the_window_it_was_computed_for(self):
        """缓存里的 out 只属于 q5reset 那个窗口：显示共享的新窗口时，旧窗口的 out 不能挂上去。"""
        r5 = self.sb.stdin('a', q5=1)['rate_limits']['five_hour']['resets_at']
        new5 = r5 + 2 * 3600
        _, out = self.case(q5=90, q7=60, shared=f'{new5}\t55\t66\n')
        self.assertNotIn('out 1h10m', out)
        _, out = self.case(sid='b', q5=90, q7=60, shared=f'{new5}\t55\t66\n',
                           cache_extra=dict(q5reset=str(new5), q5out='45m'))
        self.assertIn('out 45m', out)

    def test_other_seven_day_reset_is_not_shared(self):
        d = self.sb.stdin('a', q5=24, q7=60)
        r5 = d['rate_limits']['five_hour']['resets_at']
        r7 = d['rate_limits']['seven_day']['resets_at']
        self.put(r7 + 1, f'{r5}\t99\t99\n')
        _, out = self.case(q5=24, q7=60)
        self.assertIn('5h 24%', out)

    def test_five_hour_without_stdin_reading_is_not_invented(self):
        d = self.sb.stdin('a', q7=60)
        r7 = d['rate_limits']['seven_day']['resets_at']
        self.sb.write_tok('a', q7reset=str(r7), q7raw=f'60,{r7}')
        self.put(r7, f'{self.sb.now + 3600}\t55\t66\n')
        out = strip(self.sb.render(d, 220))
        self.assertNotIn('5h', out)
        self.assertIn('7d 66%', out)

    def test_unusable_shared_files_fall_back_to_stdin(self):
        d = self.sb.stdin('a', q5=24, q7=60)
        r5 = d['rate_limits']['five_hour']['resets_at']
        r7 = d['rate_limits']['seven_day']['resets_at']
        target = os.path.join(self.sb.dir, 'victim')
        with open(target, 'w') as f:
            f.write(f'{r5}\t30\t66\n')
        path = os.path.join(self.sb.tmp, f'claude-sl-quota-{r7}.cache')
        good = f'{r5}\t30\t66\n'
        bads = {'garbage': 'garbage\n', 'pct>100': f'{r5}\t101\t66\n', 'neg': f'{r5}\t-3\t66\n',
                'word': f'{r5}\tabc\t66\n', 'two fields': f'{r5}\t30\n', 'four fields': good.rstrip() + '\t1\n',
                'dash 5h reset only': f'-\t30\t66\n', 'empty': '', 'overlong': good.rstrip() + ' ' * 100 + '\n',
                'no newline overlong': '9' * 200, 'reset 13 digits': f'1234567890123\t30\t66\n',
                'float reset': f'{r5}.5\t30\t66\n', 'leading zero reset': f'0{r5}\t30\t66\n',
                'sign': f'+{r5}\t30\t66\n', 'dollar': f'{r5}\t$(true)\t66\n', 'too many decimals': f'{r5}\t30.12345\t66\n',
                'exp': f'{r5}\t3e1\t66\n', 'missing 7d': f'{r5}\t30\t\n', '7d dash': f'{r5}\t30\t-\n'}
        self.sb.write_tok('a', q5lv='ok', q5reset=str(r5), q7reset=str(r7), q5raw=f'24,{r5}', q7raw=f'60,{r7}')
        for name, body in bads.items():
            with self.subTest(name):
                if os.path.lexists(path):
                    os.unlink(path)
                with open(path, 'w') as f:
                    f.write(body)
                r = self.sb.render(d, 220, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''))
                self.assertIn('5h 24%', strip(r.stdout))
        for name in ('symlink', 'directory', 'fifo-less other-owner skipped'):
            if os.path.lexists(path):
                if os.path.isdir(path) and not os.path.islink(path):
                    os.rmdir(path)
                else:
                    os.unlink(path)
            if name == 'symlink':
                os.symlink(target, path)
            elif name == 'directory':
                os.mkdir(path)
            else:
                continue
            with self.subTest(name):
                r = self.sb.render(d, 220, raw=True)
                self.assertEqual((r.returncode, r.stderr), (0, ''))
                self.assertIn('5h 24%', strip(r.stdout))

    def test_two_real_sessions_converge_through_the_background_helper(self):
        """端到端（真助手 + 真渲染）：A 空闲（读数 60 / 60），B 更新到 66 / 66；A 的显示立即跟上，
        A 重新跑一轮后台后预测与 B 一致；A 自己收到新读数时立即用 A 的。"""
        sb = self.sb
        tp = os.path.join(sb.dir, 'e2e.jsonl')
        with open(tp, 'w') as f:
            f.write(json.dumps({'type': 'assistant', 'timestamp': '2026-10-28T06:00:00Z',
                                'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'stop_reason': 'end_turn',
                                            'usage': {'input_tokens': 10, 'output_tokens': 1,
                                                      'cache_creation_input_tokens': 0,
                                                      'cache_read_input_tokens': 0}}}) + '\n')

        def helper(sid, q5, q7):
            d = sb.stdin(sid, q5=q5, q7=q7)
            rl = d['rate_limits']
            r = subprocess.run(['bash', SCRIPT, '--refresh', sb.repo, tp, sid, 'sub',
                                f"q5={q5},{rl['five_hour']['resets_at']}", f"q7={q7},{rl['seven_day']['resets_at']}"],
                               env=sb.env, capture_output=True, timeout=60)
            self.assertEqual((r.returncode, r.stderr), (0, b''))
            return d

        def tok(sid):
            with open(os.path.join(sb.tmp, f'claude-sl-tok-{sid}.cache')) as f:
                return dict(l.rstrip('\n').split('=', 1) for l in f if '=' in l)
        a = helper('ea', 60, 60)
        self.assertIn('5h 60%', strip(sb.render(a, 220)))
        helper('eb', 66, 66)
        out = strip(sb.render(a, 220))                       # A 的 stdin 没变
        self.assertIn('5h 66%', out)
        self.assertIn('7d 66%', out)
        self.assertIn('5h 70%', strip(sb.render(sb.stdin('ea', q5=70, q7=66), 220)), '自己的新读数应当立即显示')
        helper('ea', 60, 60)                                  # 空闲会话的下一轮后台：预测按共享值算
        self.assertEqual(tok('ea')['q7reset'], tok('eb')['q7reset'])
        if 'q7eta' in tok('ea') or 'q7eta' in tok('eb'):
            self.assertLess(abs(int(tok('ea')['q7eta']) - int(tok('eb')['q7eta'])), 60)

    def test_c_locale_renders_the_same(self):
        d, utf8 = self.case(q5=24, q7=60, shared=(30, 66))
        out = strip(self.sb.render(d, 220, env={'LC_ALL': 'C', 'LANG': 'C'}))
        self.assertIn('5h 30%', out)
        self.assertIn('7d 66%', out)

    def test_gauge_and_hint_follow_the_effective_value(self):
        """液位与跨档提示都基于有效值：共享值 82 → 红档（≥ BAD_AT）。"""
        _, out = self.case(q5=24, q7=60, shared=(82, 66))
        raw = self.sb.render(self.sb.stdin('a', q5=24, q7=60), 220)
        self.assertEqual(color_of(raw, '82%'), self.sb.theme()['T_BAD'])

    def test_relay_mode_and_sessions_without_rate_limits_are_untouched(self):
        sb = self.sb
        d = sb.stdin('r', cache=300)
        sb.write_tok('r', rcost='3.2100', runpriced='0', rtoday='23.4000', rlimit='50.0000')
        before = sb.render(d, 220, env={'ANTHROPIC_BASE_URL': 'https://relay.example/v1'})
        self.put(1797408000, f'{sb.now + 3600}\t55\t66\n')
        self.assertEqual(sb.render(d, 220, env={'ANTHROPIC_BASE_URL': 'https://relay.example/v1'}), before)
        self.assertNotIn('5h', strip(before))


if __name__ == '__main__':
    unittest.main()
