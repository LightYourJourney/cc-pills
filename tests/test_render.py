"""主状态栏渲染测试：回归金样、宽度性质、健壮性、语义。

更新金样（有意改变了渲染结果时）：UPDATE_GOLDEN=1 bash run_tests.sh render
"""
import json
import os
import re
import shutil
import subprocess
import time
import unittest

from _util import EXAMPLE_CONF, LOCALE, SCRIPT, STYLES, THEME, Sandbox, color_of, run_facts, strip, width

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
    tok = dict(**{'in': '30.1M'}, out='290k', rate='$4.9/h', comp='1', hit='97.4')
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
        with Sandbox(style=st) as sb:
            for name, d, env in each_scenario(sb):
                for c in WIDTHS:
                    out[f'{st}|{name}|{c}'] = sb.render(d, c, env=env)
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
            sb.write_tok('bf', **{'in': '30.1M'}, out='290k', rate='$4.9/h', comp='2', hit='97.4',
                         q5lv='warn', q5out='1h42m', q7lv='high', q7out='1d1h')
            self.assertNotIn('(1M context)', strip(sb.render(d, 100)))
            o = strip(sb.render(d, 110))
            self.assertIn('Claude Opus 5.5 (1M context)', o)
            self.assertIn('5h60%', o)


class ColumnsTrust(unittest.TestCase):
    def test_columns_at_or_below_10_does_not_degrade(self):
        """COLUMNS ≤ 10 视为宿主没报准（或用 0 表示「不知道」）：照常渲染完整内容，不降级
        （11-30 用户裁定）。把门槛改成 > 0 时这里会退化成最小形态。"""
        with Sandbox() as sb:
            d = sb.stdin('c10', q5=60, q7=82, cache=360)
            sb.write_tok('c10', **{'in': '30.1M'}, out='290k', rate='$4.9/h', comp='1',
                         hit='97.4', q5lv='warn', q7lv='high')
            self.assertEqual(sb.render(d, 10), sb.render(d, 400))


class Robustness(unittest.TestCase):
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
                                  '{"period":"daily","used_percentage":10,"used_usd":1.25e2,"limit_usd":1e3}}}'))
            self.assertIn('$100.00', out)
            self.assertIn('今日 $125.00/$1000.00', out)
            sb.write_tok('carry', rcost='99999999999999999.995')
            out = strip(sb.render(sb.stdin('carry'), env={'ANTHROPIC_BASE_URL': 'https://relay.example'}))
            self.assertIn('$100000000000000000.00', out)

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
            for n, want in ((2500, '3k'), (1_250_000, '1.3M'), (101_460_000, '101M'),
                            (999_499_999, '1B'), (1_250_000_000, '1.3B')):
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
                f.write('THEME=dracula/12/tint/v5\nP_NEU=08;09;10\nP_CTX=40;40;40;40\nT_NEU=250;250;250\nT_DIM=;\n')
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
        with Sandbox() as sb:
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
            sb.write_tok('spwin', rcost='3.2100', rtoday='12.0000', rlimit='50.0000', splv='warn', spout='1h')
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
        （\\xc2\\x9b）时，[[:cntrl:]] 与 strip_c1 两道都要生效。用无色模式避开渲染自身的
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

    def test_expired_spend_limit_does_not_mask_current_provider_limit(self):
        with Sandbox() as sb:
            sb.write_tok('t1', rcost='12', rtoday='8', rlimit='20')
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
        with Sandbox() as sb:
            for tok in ({'rtoday': '8'}, {'rtoday': '8', 'rlimit': '20'}):
                sb.write_tok('t1', rcost='12', **tok)
                o = strip(sb.render(sb.stdin(spend=dict(sp, period='daily')), 300, env=base))
                self.assertIn('今日 $23.40/$50.00', o)
                self.assertNotIn('$8.00', o, f'{tok}：按日限额下不该再有今日金额')
                for per, label in (('weekly', '本周'), ('monthly', '本月'), (None, '限额')):
                    o = strip(sb.render(sb.stdin(spend=dict(sp, period=per)), 300, env=base))
                    self.assertIn(f'{label} $23.40/$50.00', o, f'{tok} {per}')
                    self.assertIn('$8.00', o, f'{tok} {per}：今日金额被网关限额盖掉了')
                    self.assertNotIn('$8.00/$20.00', o, f'{tok} {per}：日限额项不该与网关限额并排')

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
        with Sandbox() as sb:
            d = sb.stdin(cache=3000)
            d['prompt_cache']['warm'] = False
            self.assertNotIn('cold', strip(sb.render(d)))
            self.assertIn('cache cold', strip(sb.render(sb.stdin(cache='cold'))))

    def test_message_count_item(self):
        with Sandbox() as sb:
            d = sb.stdin('mc', q5=20)
            sb.write_tok('mc', **{'in': '172M'}, out='1M', rate='$8.4/h', hit='98.4', msgs='517')
            o = strip(sb.render(d, 220))
            self.assertIn('m517', o)
            tail = o.split(o[0])[-1]        # 左端帽取自渲染结果本身（与脚本的 PL_LCAP 同源）
            self.assertIn('m517', tail, '消息数应在尾段胶囊里')

    def test_third_party_model_abbreviation(self):
        """无空格的模型名：紧凑级取首个 "-" 段并保留方括号（deepseek[1M]·XH）。"""
        with Sandbox() as sb:
            tok = dict(**{'in': '172M'}, out='1M', rate='$8.4/h', hit='98.4', msgs='517')
            d = sb.stdin('mm', model='deepseek-flash[1M]', effort='xhigh')
            sb.write_tok('mm', **tok)
            self.assertIn('deepseek-flash[1M] xhigh', strip(sb.render(d, 220)))
            self.assertIn('deepseek[1M]·XH', strip(sb.render(d, 55)))
            d = sb.stdin('mg', model='gpt-6.1-sol', effort='high')
            sb.write_tok('mg', **tok)
            self.assertIn('gpt·H', strip(sb.render(d, 50)))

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
        """risky 的 80 边界：恰好等于 BAD_AT 也算风险态，q7 的 drop 失效；79% 未到，窄屏下被 drop。"""
        with Sandbox() as sb:
            self.assertIn('7d', strip(sb.render(sb.stdin(q7=80), 60)),
                          '恰好 80% 应算风险态，7d 不能被 drop')
            self.assertNotIn('7d', strip(sb.render(sb.stdin(q7=79), 60)),
                             '79% 未到风险态，60 列时本应被 drop（对照失效）')

    def test_pl_boundary_at_crit_at(self):
        """pl 的 95 边界：恰好等于 CRIT_AT（默认 95）就是强红，94 仍是普通红。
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


class OldBash(unittest.TestCase):
    """bash < 4.2（macOS 自带 3.2）走开头的版本守卫：换用新版 bash 重跑，找不到才出最简行。"""

    def setUp(self):
        v = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True,
                           text=True, timeout=60).stdout.strip()
        if v != '3':
            self.skipTest(f'/bin/bash 不是 3.x（{v or "不存在"}）')

    def test_reexecs_into_newer_bash(self):
        with Sandbox() as sb:
            d = sb.stdin(q5=60)
            new = sb.render(d)
            r = subprocess.run(['/bin/bash', SCRIPT], input=json.dumps(d), capture_output=True, text=True,
                               env=dict(sb.env, COLUMNS='220'), timeout=60)
        if not any(os.access(b, os.X_OK) for b in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash')):
            self.skipTest('守卫的候选位置没有新版 bash')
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
    def test_reports_parsed_config(self):
        conf = ('theme = nord\npill_style = jewel\npill_chroma = 7\nstatus_page = off\n'
                'no_such_key = 1\nglyphs = fancy\nwarn_at = abc\npill_chroma = 99\n'
                'step = drop nothing\nstep = explode cost\nstep = drop api\n')
        with Sandbox() as sb:
            with open(os.path.join(sb.cfg, 'claude-statusline.conf'), 'w') as f:
                f.write(conf)
            f_, r = facts(sb)
            self.assertEqual(r.stderr, '')
            self.assertEqual(f_['cc-pills-facts'], '3')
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
        v = subprocess.run(['/bin/bash', '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True, text=True, timeout=60).stdout.strip()
        if v != '3':
            self.skipTest(f'/bin/bash 不是 3.x（{v or "不存在"}）')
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


if __name__ == '__main__':
    unittest.main()
