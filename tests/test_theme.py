"""statusline-theme.py 配色测试：对比度矩阵、胶囊与背景可辨、主题识别与确定性。

矩阵用「配套的前景与底色」（深底配浅字、浅底配深字）的合成 iTerm profile，覆盖
白 / 浅灰 / 中灰 / 深灰 / 近黑五种底 × 七种胶囊风格；色相用 Tokyo Night ANSI，
主题自动识别应选中 tokyonight。
"""
import atexit
import math
import os
import plistlib
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from _util import SRC, STYLES, THEME as theme

_TMPDIRS = []


def _cleanup_tmpdirs():
    for d in _TMPDIRS:
        shutil.rmtree(d, ignore_errors=True)
    _TMPDIRS.clear()


atexit.register(_cleanup_tmpdirs)

PATH = os.path.join(SRC, 'statusline-theme.py')
THEMES = tuple(theme.THEMES)
ANSI = ('#f7768e', '#9ece6a', '#e0af68', '#7aa2f7', '#bb9af7', '#7dcfff')
# (背景, 前景)：真实终端里浅底配深字、深底配浅字
PROFILES = (('#ffffff', '#1e1e1e'), ('#f5f5f5', '#2b2b2b'), ('#c8c8c8', '#202020'),
            ('#808080', '#111111'), ('#3a3a3a', '#d0d0d0'), ('#0b0b12', '#e6e6e6'),
            ('#1e1f29', '#e6e6e6'))
TRIPLE = re.compile(r'^\d+;\d+;\d+$')
MIN_TEXT = 4.5      # 二级 / 三级文字（除 T_DIM）的最低对比度
MIN_DIM = 2.0       # T_DIM（分隔符）只求可辨
MIN_PILL_DE = 12    # 基础表面色与终端背景的最小可辨距离（docs/DECISIONS.md 的硬下限）


NEU_KEYS = ('F_NEU', 'E_NEU')   # cache 将过期胶囊的液位：只有 T_WARN / T_DIM 会画在上面，单独验收


def is_pill(k):
    """全部 T_/L_ 都要对它达标的胶囊底色键（F_NEU / E_NEU 另行验收，见 GaugePalette.test_neutral_*）。"""
    return k[:2] in ('P_', 'F_', 'E_', 'B_') and k not in NEU_KEYS


def style_surface(st):
    """该风格的 P_NEU 是否由风格自己定义：'light'（pastel）/ 'tokens'（tokyo-glass）/ None。"""
    s = theme.STYLES[st]
    return 'light' if s.get('light') else 'tokens' if s.get('tokens') else None


def rgb(s):
    return theme.rgb(s)


def level(s):
    return [int(x) for x in s.split(';')]


def make_home(bg, fg):
    home = tempfile.mkdtemp(prefix='ccpills-theme-')
    _TMPDIRS.append(home)
    os.makedirs(os.path.join(home, 'Library', 'Preferences'))

    def comp(h):
        v = rgb(h)
        return {'Red Component': v[0] / 255, 'Green Component': v[1] / 255, 'Blue Component': v[2] / 255}
    prof = {'Background Color': comp(bg), 'Foreground Color': comp(fg)}
    for i, a in enumerate(ANSI, 1):
        prof[f'Ansi {i} Color'] = comp(a)
    with open(os.path.join(home, 'Library', 'Preferences', 'com.googlecode.iterm2.plist'), 'wb') as f:
        plistlib.dump({'New Bookmarks': [dict(Name='P', Guid='G0', **prof)],
                       'Default Bookmark Guid': 'G0'}, f)
    return home


def palette(home, style, theme_name='auto', ver='7'):
    out = os.path.join(home, f'{theme_name}-{style}.cache')
    env = dict(os.environ, HOME=home, TERM_PROGRAM='iTerm.app', ITERM_PROFILE='P')
    subprocess.run([sys.executable, PATH, theme_name, out, '12', style, ver],
                   env=env, capture_output=True, check=False, timeout=60)
    with open(out) as f:
        lines = f.read().split('\n')
    kv = {}
    for l in lines:
        k, _, v = l.partition('=')
        if TRIPLE.match(v.strip()):
            kv[k] = v.strip()
    return kv, lines


def quantized_pills(out):
    """256 色终端上实际显示的全部胶囊底色：P_ 与液位的 F_ / E_ / B_（有 X_ 备用色号的取备用的）。"""
    xs = {k[2:]: v for k, v in out if k.startswith('X_')}
    return [theme.xterm_rgb(xs.get(k, theme.q256(c))) for k, c in out if is_pill(k)]


def comp(h):
    v = rgb(h)
    return {'Red Component': v[0] / 255, 'Green Component': v[1] / 255, 'Blue Component': v[2] / 255}


def iterm_home(*profiles, guid='G0'):
    """只放给定 iTerm profile 的 HOME（make_home 固定用东京夜 ANSI，识别不出别的主题）。"""
    home = tempfile.mkdtemp(prefix='ccpills-theme-')
    _TMPDIRS.append(home)
    os.makedirs(os.path.join(home, 'Library', 'Preferences'))
    with open(os.path.join(home, 'Library', 'Preferences', 'com.googlecode.iterm2.plist'), 'wb') as f:
        plistlib.dump({'New Bookmarks': list(profiles), 'Default Bookmark Guid': guid}, f)
    return home


def run_theme(home, profile='P'):
    """在 home 里跑一次 THEME=auto 的色板生成；没写出缓存时返回 None（异常被吞掉）。"""
    out = os.path.join(home, 'auto-tint.cache')
    env = dict(os.environ, HOME=home, TERM_PROGRAM='iTerm.app')
    if profile is not None:
        env['ITERM_PROFILE'] = profile
    subprocess.run([sys.executable, PATH, 'auto', out, '12', 'tint', '7'],
                   env=env, capture_output=True, check=False, timeout=60)
    if not os.path.exists(out):
        return None
    with open(out) as f:
        return f.read().split('\n')


class ContrastMatrix(unittest.TestCase):
    def test_every_text_readable_on_every_pill(self):
        bad = []
        for bg, fg in PROFILES:
            home = make_home(bg, fg)
            for st in STYLES:
                kv, _ = palette(home, st)
                pills = {k: level(v) for k, v in kv.items() if is_pill(k)}
                self.assertIn('T_DIM', kv, f'{bg}/{st}: 色板缺少 T_DIM，多半是生成中途异常被静默吞掉')
                for k, v in kv.items():
                    if k[:2] not in ('T_', 'L_'):
                        continue
                    text = level(v)
                    worst = min(theme.contrast(text, p) for p in pills.values())
                    floor = MIN_DIM if k == 'T_DIM' else MIN_TEXT
                    if worst < floor:
                        bad.append(f'{bg} {st} {k} on {min(pills, key=lambda p: theme.contrast(text, pills[p]))} = {worst:.2f} < {floor}')
        self.assertFalse(bad, f'{len(bad)} 处文字对比不足：\n' + '\n'.join(bad[:10]))

    def test_base_pill_distinguishable(self):
        """DECISIONS：MIN_PILL_DE = 12 只约束基础表面色；pastel 的 P_NEU 是模型组胶囊，由风格定义。

        tokyo-glass 的胶囊由 TG_MIN_DE 约束（贴近背景的玻璃质感），同样要覆盖。
        """
        self.assertEqual(theme.MIN_PILL_DE, MIN_PILL_DE, 'DECISIONS 规定 12，常量被改低时这条要一起改')
        bad = []
        for bg, fg in PROFILES:
            home = make_home(bg, fg)
            for st in STYLES:
                own = style_surface(st)
                if own == 'light':
                    continue          # P_NEU 是模型组胶囊，由风格定义
                kv, lines = palette(home, st)
                name = next(l.split('=', 1)[1] for l in lines if l.startswith('NAME='))
                bgs = [rgb(bg)]
                if own != 'tokens' or not theme.is_light(rgb(bg)):
                    bgs.append(rgb(theme.THEMES[name]['bg']))   # 主题标准背景也要可辨
                base = level(kv['P_NEU'])
                de = min(math.dist(theme.lab(base), theme.lab(b)) for b in bgs)
                floor = theme.TG_MIN_DE if own == 'tokens' else MIN_PILL_DE
                if de < floor:
                    bad.append(f'{bg} {st}: 基础胶囊 ΔE {de:.1f} < {floor}')
        self.assertFalse(bad, '\n'.join(bad))

    def test_every_theme_lifts_its_surface_off_the_background(self):
        """onedark / nord 的 SURFACE 与本主题标准背景的 ΔE 只有 11.5 / 11.1，低于 12：pill 的
        「提亮」循环就是为它们存在的。矩阵只跑 auto（= tokyonight）时这两套没被覆盖。"""
        home = make_home('#1e1f29', '#e6e6e6')
        for t in THEMES:
            kv, _ = palette(home, 'tint', theme_name=t)
            base = level(kv['P_NEU'])
            de = math.dist(theme.lab(base), theme.lab(rgb(theme.THEMES[t]['bg'])))
            self.assertGreaterEqual(de, MIN_PILL_DE, f'{t}: 基础胶囊与本主题背景 ΔE {de:.1f}')

    def test_light_terminal_glass_pills_follow_the_actual_background(self):
        """浅色终端上 tokyo-glass 的胶囊往暗处偏，基准是终端背景，不是内置主题的深色底。
        把主题背景也算进验收集会让胶囊围着那个深底往更暗处走：白底上 L 从 90 掉到 4，
        几乎纯黑。"""
        home = make_home('#ffffff', '#1e1e1e')
        kv, _ = palette(home, 'tokyo-glass')
        theme_bg = theme.lab(rgb(theme.THEMES['tokyonight']['bg']))[0]
        for k in ('P_NEU', 'P_MODEL', 'P_CTX'):
            L = theme.lab(level(kv[k]))[0]
            self.assertGreater(L, theme_bg + 30,
                               f'{k}: 浅底胶囊 L={L:.0f}，贴着内置深色背景（L={theme_bg:.0f}）')

    def test_light_terminal_pills_do_not_collapse(self):
        """浅底曾把胶囊全截成 #ffffff（ΔE 与背景为 0）——每块胶囊至少三种不同颜色。"""
        home = make_home('#ffffff', '#1e1e1e')
        for st in STYLES:
            kv, _ = palette(home, st)
            colors = {kv[k] for k in kv if k.startswith('P_')}
            self.assertGreaterEqual(len(colors), 3, f'{st}: 白底上胶囊只剩 {len(colors)} 种颜色')

    def test_explicit_themes(self):
        home = make_home('#1e1f29', '#e6e6e6')
        for t in THEMES:
            for st in ('tint', 'tokyo-glass'):
                kv, lines = palette(home, st, theme_name=t)
                self.assertEqual(lines[0], f'THEME={t}/12/{st}/on/v7')
                self.assertIn(f'NAME={t}', lines)
                self.assertGreaterEqual(min(theme.contrast(level(v), level(kv['P_NEU']))
                                            for k, v in kv.items() if k.startswith('T_')), MIN_DIM)

    def test_auto_picks_theme_by_ansi(self):
        home = make_home('#1e1f29', '#e6e6e6')
        _, lines = palette(home, 'tint')
        self.assertIn('NAME=tokyonight', lines)

    def test_deterministic(self):
        home = make_home('#3a3a3a', '#d0d0d0')
        a, _ = palette(home, 'tokyo-glass')
        b, _ = palette(home, 'tokyo-glass')
        self.assertEqual(a, b)


class BackgroundScan(unittest.TestCase):
    """tokyo-glass 的胶囊明度 = 背景 L* ± 5–10。背景 L* 约 40–62 时这段会跨进「白字与墨字
    都达不到 4.5」的死区，旧实现最后只能退回端点（#878787 上 L_CTX on P_MODEL 只有 3.56）。
    这里逐档扫灰度与固定种子的彩色，断言不达标时会换到远离死区的一侧，而不是静默退化。"""

    theme_bg = rgb(theme.THEMES['tokyonight']['bg'])

    def bad_for(self, bg):
        """按 test_every_text_readable_on_every_pill 的判据返回不达标项（直接调模块，不起进程）。"""
        out = []
        theme.glass_tokens([bg, self.theme_bg], lambda k, c: out.append((k, c)))
        pills = {k: c for k, c in out if k.startswith('P_')}
        bad = []
        for k, c in out:
            if k[:2] not in ('T_', 'L_'):
                continue
            floor = MIN_DIM if k == 'T_DIM' else MIN_TEXT
            pk = min(pills, key=lambda p: theme.contrast(c, pills[p]))
            worst = theme.contrast(c, pills[pk])
            if worst < floor:
                bad.append(f'{k} on {pk} = {worst:.2f} < {floor}')
        # 浅色终端上胶囊只对实际背景验收（主题标准背景是深色，不参与），与现有用例同口径
        bgs = [bg] if theme.is_light(bg) else [bg, self.theme_bg]
        de = min(math.dist(theme.lab(p), theme.lab(b)) for p in pills.values() for b in bgs)
        if de < theme.TG_MIN_DE:
            bad.append(f'胶囊 ΔE {de:.2f} < {theme.TG_MIN_DE}')
        return bad

    def test_every_gray_background(self):
        bad = []
        for g in range(256):
            # 终端前景按「深底浅字 / 浅底深字」配对；tokyo-glass 的文字极性由胶囊明暗定，不读它
            bad += [f'gray {g}: {x}' for x in self.bad_for([g, g, g])]
        self.assertFalse(bad, f'{len(bad)} 处不达标：\n' + '\n'.join(bad[:10]))

    def test_random_colored_backgrounds(self):
        rnd = random.Random(20261130)          # 固定种子：失败可复现
        bad = []
        for _ in range(80):
            bg = [rnd.randrange(256) for _ in range(3)]
            bad += [f'{bg}: {x}' for x in self.bad_for(bg)]
        self.assertFalse(bad, f'{len(bad)} 处不达标：\n' + '\n'.join(bad[:10]))

    def test_pill_de_kept_against_theme_background(self):
        """胶囊与背景的 ΔE 要逐档提到 TG_MIN_DE：近黑终端上、主题标准背景是 onedark 的
        #282c34 时，P_TAIL 的初始明度增量只有 5，ΔE 5.4 不达标；提距循环加一档才到 6.47。
        去掉循环后这个组合仍过得了文字对比度，只有这条 ΔE 断言能发现。"""
        for g in (0, 4, 8):
            bg = [g, g, g]
            tb = rgb(theme.THEMES['onedark']['bg'])
            out = []
            theme.glass_tokens([bg, tb], lambda k, c: out.append((k, c)))
            pills = [c for k, c in out if k.startswith('P_')]
            de = min(math.dist(theme.lab(p), theme.lab(b)) for p in pills for b in (bg, tb))
            self.assertGreaterEqual(de, theme.TG_MIN_DE,
                                    f'gray {g}: 胶囊与背景 ΔE {de:.2f} < {theme.TG_MIN_DE}')


class TintHues(unittest.TestCase):
    """tint 去棕色（12-16）：git 固定蓝、7d 固定粉紫，五套主题一致；其余组仍跟主题。"""

    @staticmethod
    def hue(c):
        _, a, b = theme.lab(c)
        return math.degrees(math.atan2(b, a))

    def kv(self, name, **kw):
        return dict(theme.style_tokens(rgb(theme.THEMES[name]['bg']), rgb(theme.THEMES[name]['model']),
                                       theme.THEMES[name], name, theme.STYLES['tint'], 12, **kw))

    def test_git_blue_and_q7_orchid_on_every_theme(self):
        want = {'P_GIT': self.hue(rgb(theme.HUES['blue'])), 'P_Q7': self.hue(rgb(theme.HUES['orchid']))}
        seen = {k: [] for k in want}
        for name in THEMES:
            kv = self.kv(name)
            for k, h in want.items():
                d = theme.hue_diff(self.hue(kv[k]), h)
                self.assertLessEqual(d, 12, f'{name} {k} 色相 {self.hue(kv[k]):.0f}° 偏离固定色相 {h:.0f}°')
                seen[k].append(self.hue(kv[k]))
        for k, hs in seen.items():
            self.assertLessEqual(max(hs) - min(hs), 20, f'{k} 在五套主题间色相不一致：{hs}')

    def test_q7_hue_apart_from_5h_purple(self):
        """粉紫与 5h 的紫要分得开（nord 的 5h 本就偏粉、低彩度，除外）。"""
        for name in THEMES:
            if name == 'nord':
                continue
            kv = self.kv(name)
            self.assertGreaterEqual(theme.hue_diff(self.hue(kv['P_Q7']), self.hue(kv['P_Q5'])), 12, name)

    def test_unfilled_is_not_brownish(self):
        """未填段靠向中性胶囊的色调：单降彩度时紫 / 粉会发棕（12-16 复核截图）。棕 / 暖灰的 Lab b 不为负。"""
        for name in THEMES:
            kv = self.kv(name)
            for k in ('E_Q5', 'E_Q7'):
                self.assertLess(theme.lab(kv[k])[2], -5, f'{name} {k}={kv[k]}')

    def test_other_groups_keep_theme_colours(self):
        """ctx / 5h 仍取主题色（HUES 里没有对应项），usd 同理；只有 git / 7d 换了来源。"""
        for name in ('dracula', 'catppuccin'):
            kv = self.kv(name)
            for k, key in (('P_CTX', 'ctx'), ('P_Q5', 'q5'), ('P_USD', 'usd')):
                self.assertLessEqual(theme.hue_diff(self.hue(kv[k]), self.hue(rgb(theme.THEMES[name][key]))), 12,
                                     (name, k))


class GaugePalette(unittest.TestCase):
    """液位胶囊的色板：F_（已填）/ E_（未填）/ B_（呼吸的另一档）。硬指标：E 与终端背景 ΔE ≥ 6、
    F 与 E 的 ΔE ≥ GAUGE_FE_DE、全部 T_/L_ 对 P_/F_/E_/B_ 对比度达标、256 色量化后 F 与 E 不同号。"""

    GRAYS = (0x0b, 0x1e, 0x3a, 0x58, 0x80, 0xc8, 0xf5, 0xff)

    def palette(self, name, st, bg, neu, gauge=True):
        th = theme.THEMES[name]
        if theme.STYLES[st].get('tokens'):
            out = []
            theme.glass_tokens([bg, rgb(th['bg'])], lambda k, c: out.append((k, c)), gauge)
            return out
        return theme.style_tokens(bg, neu, th, name, theme.STYLES[st], 12, gauge)

    def cases(self):
        for name in THEMES:
            theme_bg = rgb(theme.THEMES[name]['bg'])
            for st in STYLES:
                for bg in [theme_bg] + [[g, g, g] for g in self.GRAYS]:
                    yield name, st, bg, ([230] * 3 if theme.lum(bg) < 0.3 else [30] * 3)

    def test_constants(self):
        self.assertEqual((theme.GAUGE_BG_DE, theme.GAUGE_FE_DE), (6, 10))

    def test_hard_targets_everywhere(self):
        bad, n = [], 0
        for name, st, bg, neu in self.cases():
            out = self.palette(name, st, bg, neu)
            kv = dict(out)
            n += 1
            # 实际终端背景；浅色终端上 tokyo-glass 只对实际背景验收（与胶囊同口径）
            bgs = [bg] if theme.STYLES[st].get('tokens') and theme.is_light(bg) else [bg, rgb(theme.THEMES[name]['bg'])]
            pills = {k: v for k, v in out if is_pill(k)}
            for g in ('CTX', 'Q5', 'Q7', 'USD'):
                f, e = kv['F_' + g], kv['E_' + g]
                if math.dist(theme.lab(f), theme.lab(e)) < theme.GAUGE_FE_DE:
                    bad.append(f'{name}/{st} #{bg[0]:02x} {g}: F/E ΔE {math.dist(theme.lab(f), theme.lab(e)):.1f}')
                for b in bgs:
                    if math.dist(theme.lab(e), theme.lab(b)) < theme.GAUGE_BG_DE:
                        bad.append(f'{name}/{st} #{bg[0]:02x} {g}: E 与背景 ΔE {math.dist(theme.lab(e), theme.lab(b)):.1f}')
            for k, v in out:
                if k[:2] not in ('T_', 'L_'):
                    continue
                floor = MIN_DIM if k == 'T_DIM' else MIN_TEXT
                pk = min(pills, key=lambda p: theme.contrast(v, pills[p]))
                if theme.contrast(v, pills[pk]) < floor:
                    bad.append(f'{name}/{st} #{bg[0]:02x} {k} on {pk} = {theme.contrast(v, pills[pk]):.2f}')
            xs = {k[2:]: v for k, v in out if k.startswith('X_')}
            for g in ('CTX', 'Q5', 'Q7', 'USD'):
                if xs.get('F_' + g, theme.q256(kv['F_' + g])) == xs.get('E_' + g, theme.q256(kv['E_' + g])):
                    bad.append(f'{name}/{st} #{bg[0]:02x} {g}: 256 色下 F 与 E 同号')
        self.assertGreater(n, 250)
        self.assertFalse(bad, f'{len(bad)} 处不达标：\n' + '\n'.join(bad[:12]))

    def test_neutral_pair_hard_targets_everywhere(self):
        """cache 将过期胶囊的 F_NEU / E_NEU：纯灰（不加彩度）、F 与 E ΔE ≥ 10、E 与终端背景 ΔE ≥ 6、
        T_WARN / T_DIM 对两者达标，256 色量化后不同号且文字仍达标；没有 B_NEU。"""
        bad, n = [], 0
        for name, st, bg, neu in self.cases():
            out = self.palette(name, st, bg, neu)
            kv = dict(out)
            n += 1
            tag = f'{name}/{st} #{bg[0]:02x}'
            bgs = [bg] if theme.STYLES[st].get('tokens') and theme.is_light(bg) else [bg, rgb(theme.THEMES[name]['bg'])]
            f, e = kv['F_NEU'], kv['E_NEU']
            if 'B_NEU' in kv:
                bad.append(f'{tag}: 不该有 B_NEU（它不会强红、不呼吸）')
            if not (f[0] == f[1] == f[2] and e[0] == e[1] == e[2]):
                bad.append(f'{tag}: 不是纯灰 F {f} E {e}')
            if math.dist(theme.lab(f), theme.lab(e)) < theme.GAUGE_FE_DE:
                bad.append(f'{tag}: F/E ΔE {math.dist(theme.lab(f), theme.lab(e)):.1f}')
            for b in bgs:
                if math.dist(theme.lab(e), theme.lab(b)) < theme.GAUGE_BG_DE:
                    bad.append(f'{tag}: E 与背景 ΔE {math.dist(theme.lab(e), theme.lab(b)):.1f}')
            xs = {k[2:]: v for k, v in out if k.startswith('X_')}
            qf, qe = xs.get('F_NEU', theme.q256(f)), xs.get('E_NEU', theme.q256(e))
            if qf == qe:
                bad.append(f'{tag}: 256 色下 F_NEU 与 E_NEU 同号')
            for k, floor in (('T_WARN', MIN_TEXT), ('T_DIM', MIN_DIM)):
                for c in (f, e):
                    if theme.contrast(kv[k], c) < floor:
                        bad.append(f'{tag}: {k} on {c} = {theme.contrast(kv[k], c):.2f}')
                tx = theme.xterm_rgb(xs.get(k, theme.q256(kv[k])))
                for q in (qf, qe):
                    if theme.contrast(tx, theme.xterm_rgb(q)) < floor:
                        bad.append(f'{tag}: 256 色 {k} on {q} = {theme.contrast(tx, theme.xterm_rgb(q)):.2f}')
        self.assertGreater(n, 250)
        self.assertFalse(bad, f'{len(bad)} 处不达标：\n' + '\n'.join(bad[:12]))

    def test_neutral_pair_does_not_change_any_other_key(self):
        """加 F_NEU / E_NEU 不能挪动别的键：拿掉它们的生成后，其余输出（含放法搜索的结果、X_ 备用色号）逐字节相同。"""
        for name, st, bg, neu in self.cases():
            on = self.palette(name, st, bg, neu)
            with mock.patch.object(theme, 'neu_gauge_colors', lambda *a: []):
                pre = self.palette(name, st, bg, neu)
            self.assertEqual([x for x in on if x[0] not in ('F_NEU', 'E_NEU', 'X_F_NEU', 'X_E_NEU')], pre, (name, st, bg))

    def test_neutral_pair_is_a_pure_grey_next_to_the_surface(self):
        """默认背景下：已填与 P_NEU 同明度（文字余量不变），未填更暗 / 更亮到恰好拉开 ΔE（不套用 F_ 的「彩度 +8」）。"""
        for name in THEMES:
            for st in ('tint', 'cool', 'jewel', 'glass', 'mono'):
                kv = dict(self.palette(name, st, rgb(theme.THEMES[name]['bg']), rgb(theme.THEMES[name]['model'])))
                f, e = kv['F_NEU'], kv['E_NEU']
                self.assertAlmostEqual(theme.chroma(f), 0, delta=0.6, msg=(name, st))
                self.assertAlmostEqual(theme.chroma(e), 0, delta=0.6, msg=(name, st))
                self.assertLessEqual(abs(theme.lab(f)[0] - theme.lab(kv['P_NEU'])[0]), 1, (name, st))
                self.assertLess(theme.lab(e)[0], theme.lab(f)[0], (name, st))

    def test_placement_search_and_256_check_count_the_neutral_pair(self):
        """放法搜索（_gauge_worst）要把 F_NEU / E_NEU 的 ΔE 与 T_WARN / T_DIM 对比度算进去；256 色复核要在两者撞色时
        给出不同的备用色号（真实调色板里几乎碰不到，所以直接喂构造的输入）。"""
        th = theme.THEMES['dracula']
        bg = rgb(th['bg'])
        out = self.palette('dracula', 'tint', bg, rgb(th['model']))
        bgs = (bg, bg)
        self.assertGreaterEqual(theme._gauge_worst(out, bgs), 0)

        def with_neu(f=None, e=None):
            return [(k, {'F_NEU': f, 'E_NEU': e}.get(k) or c) for k, c in out]
        kv = dict(out)
        self.assertLess(theme._gauge_worst(with_neu(f=kv['E_NEU']), bgs), 0, 'F 与 E 同色该判不达标')
        self.assertLess(theme._gauge_worst(with_neu(e=bg), bgs), 0, 'E 与背景同色该判不达标')
        self.assertLess(theme._gauge_worst(with_neu(f=[230, 230, 230]), bgs), 0, 'T_WARN 读不出来该判不达标')
        self.assertLess(theme._gauge_worst(with_neu(f=kv['T_DIM']), bgs), 0, 'T_DIM 读不出来该判不达标')
        close = with_neu(f=[72, 72, 72], e=[71, 71, 71])
        self.assertEqual(theme.q256([72, 72, 72]), theme.q256([71, 71, 71]), '构造的两个灰要量化成同一号')
        xs = {k: v for k, v in theme.x256_overrides(close) if k in ('X_F_NEU', 'X_E_NEU')}
        self.assertEqual(set(xs), {'X_F_NEU', 'X_E_NEU'})
        self.assertNotEqual(xs['X_F_NEU'], xs['X_E_NEU'])

    def test_b_lies_between_f_and_e(self):
        for name, st, bg, neu in list(self.cases())[::7]:
            kv = dict(self.palette(name, st, bg, neu))
            for g in ('CTX', 'Q5', 'Q7', 'USD'):
                for i in range(3):
                    lo, hi = sorted((kv['F_' + g][i], kv['E_' + g][i]))
                    self.assertTrue(lo <= kv['B_' + g][i] <= hi, (name, st, g, i))

    def test_f_more_colourful_and_same_lightness_as_p(self):
        """F 明度尽量与 P 相同、彩度更高：这样文字色基本不必变（T_BAD 不能因此更粉）。"""
        for name in THEMES:
            for st in ('tint', 'cool', 'jewel'):
                kv = dict(self.palette(name, st, rgb(theme.THEMES[name]['bg']), rgb(theme.THEMES[name]['model'])))
                for g in ('CTX', 'Q5', 'Q7', 'USD'):
                    p, f, e = kv['P_' + g], kv['F_' + g], kv['E_' + g]
                    self.assertGreater(theme.chroma(f), theme.chroma(p), (name, st, g))
                    self.assertLess(theme.chroma(e), theme.chroma(f), (name, st, g))
                    self.assertLessEqual(abs(theme.lab(f)[0] - theme.lab(p)[0]), 3, (name, st, g))

    def test_text_colours_do_not_change_with_gauge(self):
        """文字色先定、F / E / B 照着它取：同一放法下开关液位，T_ / L_ 逐字节相同。"""
        n = 0
        for name, st, bg, neu in list(self.cases())[::3]:
            on, off = dict(self.palette(name, st, bg, neu)), dict(self.palette(name, st, bg, neu, gauge=False))
            if any(on[k] != off[k] for k in off if k.startswith('P_')):
                continue                         # 液位的 ΔE 要求换了放法：不在此列
            n += 1
            self.assertEqual({k: v for k, v in on.items() if k[:2] in ('T_', 'L_')},
                             {k: v for k, v in off.items() if k[:2] in ('T_', 'L_')}, (name, st, bg))
        self.assertGreater(n, 100)

    def test_tokyo_glass_e_stays_near_p_and_f_leaves_the_background(self):
        for name in THEMES:
            bg = rgb(theme.THEMES[name]['bg'])
            kv = dict(self.palette(name, 'tokyo-glass', bg, bg))
            for g in ('CTX', 'Q5', 'Q7', 'USD'):
                p, f, e = kv['P_' + g], kv['F_' + g], kv['E_' + g]
                self.assertLessEqual(math.dist(theme.lab(e), theme.lab(p)), 6, (name, g))
                self.assertGreater(math.dist(theme.lab(f), theme.lab(bg)), math.dist(theme.lab(e), theme.lab(bg)), (name, g))

    def test_gauge_off_outputs_no_gauge_keys_and_equals_pre_gauge(self):
        """gauge=off：不出 F_/E_/B_（也不出它们的 X_），其余键与「没有液位这段代码」逐字节相同。"""
        for name, st, bg, neu in list(self.cases())[::5]:
            off = self.palette(name, st, bg, neu, gauge=False)
            self.assertFalse([k for k, _ in off if k[:2] in ('F_', 'E_', 'B_') or k[:4] in ('X_F_', 'X_E_', 'X_B_')])
            with mock.patch.object(theme, 'gauge_colors', lambda *a, **k: []):
                pre = self.palette(name, st, bg, neu, gauge=True)
            self.assertEqual(off, pre, (name, st, bg))

    def test_cache_file_gauge_argument_and_header(self):
        home = make_home('#1e1f29', '#e6e6e6')
        for arg, want in (('on', 'on'), ('off', 'off'), (None, 'on'), ('bogus', 'on')):
            out = os.path.join(home, f'g-{arg}.cache')
            argv = [sys.executable, PATH, 'dracula', out, '12', 'tint', '7'] + ([arg] if arg else [])
            subprocess.run(argv, env=dict(os.environ, HOME=home), capture_output=True, check=True, timeout=60)
            with open(out) as f:
                lines = f.read().splitlines()
            self.assertEqual(lines[0], f'THEME=dracula/12/tint/{want}/v7', arg)
            keys = {l.split('=', 1)[0] for l in lines if '=' in l}
            self.assertEqual({'F_CTX', 'E_Q5', 'B_Q7'} <= keys, want == 'on', arg)


class OtherStylesGrayScan(unittest.TestCase):
    """其余风格在中灰背景上同样有死区：胶囊被提亮到 L*≈50 附近时白字与墨字都够不到 4.5
    （实测 onedark 的 mono / glass 与 tint / cool / jewel、nord 的 mono / glass 在
    #535353–#5d5d5d 一带 14 个 T_/L_ 键同时失守）。逐档扫五套主题 × 两种浅色前景，
    断言默认放法不达标时会换放法、全部 T_/L_ ≥ 4.5。直接调 style_tokens（不写缓存、
    不起子进程），主题由用例指定——ANSI 识别本身由 AutoDetect 覆盖。
    灰度步长保持 8，另外逐档补进 #545454–#5a5a5a 这段死区中心。"""

    GRAYS = sorted(set(range(0, 256, 8)) | set(range(0x54, 0x5b)))

    def kv(self, name, st, bg, fg):
        """某主题 / 风格在给定终端背景与前景下的色板（键 → 颜色列表）。"""
        return dict(theme.style_tokens(bg, fg, theme.THEMES[name], name, theme.STYLES[st], 12))

    def test_gray_backgrounds_step_8_with_mid_gray_bracket(self):
        bad = []
        for name in THEMES:
            theme_bg = rgb(theme.THEMES[name]['bg'])
            for fg in ([255, 255, 255], [200, 200, 200]):
                for g in self.GRAYS:
                    bg = [g, g, g]
                    for st in STYLES:
                        if st == 'tokyo-glass':
                            continue               # BackgroundScan 已逐档扫过
                        kv = self.kv(name, st, bg, fg)
                        pills = [c for k, c in kv.items() if k.startswith('P_')]
                        for k, v in kv.items():
                            if k[:2] not in ('T_', 'L_'):
                                continue
                            floor = MIN_DIM if k == 'T_DIM' else MIN_TEXT
                            worst = min(theme.contrast(v, p) for p in pills)
                            if worst < floor:
                                bad.append(f'{name} fg#{fg[0]:02x} gray {g} {st} {k} = {worst:.2f} < {floor}')
                        if style_surface(st) != 'light':      # pastel 的 P_NEU 是模型组胶囊
                            de = min(math.dist(theme.lab(kv['P_NEU']), theme.lab(b))
                                     for b in (bg, theme_bg))
                            if de < MIN_PILL_DE:
                                bad.append(f'{name} fg#{fg[0]:02x} gray {g} {st}: '
                                           f'基础胶囊 ΔE {de:.1f} < {MIN_PILL_DE}')
        self.assertFalse(bad, f'{len(bad)} 处不达标：\n' + '\n'.join(bad[:10]))

    def test_pastel_labels_are_less_colourful_than_warnings(self):
        for name in THEMES:
            kv = self.kv(name, 'pastel', rgb(theme.THEMES[name]['bg']), [255] * 3)
            cap = theme.LABEL_CHROMA * min(theme.chroma(kv[k]) for k in ('T_WARN', 'T_BAD'))
            for key in ('L_CTX', 'L_QUOTA', 'L_Q7', 'L_USD'):
                self.assertLessEqual(theme.chroma(kv[key]), cap, (name, key))
            self.assertGreaterEqual(theme._style_worst(list(kv.items())), 0)

    def test_surface_lift_upper_limit_reaches_min_de(self):
        """提亮上限写小了（例如 20）时，onedark / nord 在中灰背景上只提亮 21% 就停：
        #505050 上表面色与背景的 ΔE 只有 9.6，#585858 上只有 7.6——胶囊融进背景。
        这里锁住「提亮循环要跑到 ΔE 达标」这个可观察结果。"""
        cases = (('onedark', 0x40, [92] * 3),
                 ('onedark', 0x50, [200, 200, 200]), ('onedark', 0x58, [255, 255, 255]),
                 ('onedark', 0x58, [200, 200, 200]), ('nord', 0x58, [200, 200, 200]))
        for name, g, fg in cases:
            bg = [g, g, g]
            kv = self.kv(name, 'tint', bg, fg)
            de = min(math.dist(theme.lab(kv['P_NEU']), theme.lab(b))
                     for b in (bg, rgb(theme.THEMES[name]['bg'])))
            self.assertGreaterEqual(de, MIN_PILL_DE,
                                    f'{name} gray {g} fg#{fg[0]:02x}: 基础胶囊 ΔE {de:.1f} < {MIN_PILL_DE}')

    def test_muted_profile_foreground_keeps_the_pill_visible(self):
        bg, fg = rgb('#515963'), rgb('#afafaf')
        kv = self.kv('onedark', 'tint', bg, fg)
        self.assertGreaterEqual(math.dist(theme.lab(kv['P_NEU']), theme.lab(bg)), MIN_PILL_DE)
        self.assertGreaterEqual(theme._style_worst(list(kv.items())), 0)


class Quantization256(unittest.TestCase):
    """python 侧的 q256 必须与 bash sgr() 逐字节一致：真彩色在 256 色终端量化，
    python 侧只在生成色板时复核对比度，两边一旦分叉，复核结论对渲染就无效。"""

    @staticmethod
    def bash_functions():
        """按函数名从 statusline-command.sh 抽出 c6 / sgr 的定义（整脚本 source 不了）。"""
        with open(os.path.join(SRC, 'statusline-command.sh')) as f:
            src = f.read()
        c6 = re.search(r'^c6\(\) \{.*?(?=^sgr\(\))', src, re.M | re.S)
        sgr = re.search(r'^sgr\(\) \{.*?^\}\n', src, re.M | re.S)
        return c6.group(0) + sgr.group(0)

    def test_q256_matches_bash_sgr(self):
        rnd = random.Random(20261201)
        cols = [(v, v, v) for v in range(256)]                 # 全部灰阶
        cols += [(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(400)]
        # 六档与灰阶的分界附近：c6 的阈值在 48 / 115，灰阶按 (r+g+b)/3 取整
        for v in (0, 46, 47, 48, 49, 94, 95, 114, 115, 116, 134, 135,
                  174, 175, 214, 215, 254, 255):
            cols += [(v, v, v), (v, 0, 0), (0, v, 0), (0, 0, v)]
        # 变量名不能叫 v：sgr 内部有 local v，会遮住调用方的变量
        loop = ('CDEPTH=5\n'
                'while read -r r g b; do C="$r;$g;$b"; sgr C; printf "%s\\n" "${C#5;}"; done\n')
        r = subprocess.run(['bash', '--noprofile', '--norc', '-c', self.bash_functions() + loop],
                           input=''.join(f'{r} {g} {b}\n' for r, g, b in cols),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        got = [int(x) for x in r.stdout.split()]
        self.assertEqual(len(got), len(cols))
        bad = [(c, b, theme.q256(c)) for c, b in zip(cols, got) if theme.q256(c) != b]
        self.assertFalse(bad, f'{len(bad)} 个颜色与 bash sgr 量化不一致：{bad[:5]}')

    def test_xterm_rgb_roundtrip(self):
        """色号 → RGB → 色号 是恒等映射：复核时用的颜色就是终端实际显示的颜色。"""
        bad = [i for i in range(16, 256) if theme.q256(theme.xterm_rgb(i)) != i]
        self.assertFalse(bad, f'16–255 中这些色号往返不一致：{bad[:10]}')


class Quantization256Coverage(unittest.TestCase):
    """256 色终端（Terminal.app、未透传 COLORTERM 的 tmux）上，胶囊与文字都先量化再显示：
    真彩下达标不代表量化后也达标（默认 tokyonight + tint 的 L_CTX on P_MODEL 5.00→3.69）。
    色板生成时对每个 T_/L_ 复核，只在需要时额外给出 X_<键> 备用色号；真彩行不变。"""

    GRAYS = (0x20, 0x40, 0x80, 0xc0, 0xf0)

    def palette(self, name, st, bg, neu):
        th = theme.THEMES[name]
        if theme.STYLES[st].get('tokens'):
            out = []
            theme.glass_tokens([bg, rgb(th['bg'])], lambda k, c: out.append((k, c)))
            return out
        return theme.style_tokens(bg, neu, th, name, theme.STYLES[st], 12)

    def cases(self):
        """5 主题 × 全部风格 ×（各主题默认背景 + 几档灰 + 一个浅色背景）。"""
        for name in THEMES:
            theme_bg = rgb(theme.THEMES[name]['bg'])
            for st in STYLES:
                for bg in [theme_bg] + [[g, g, g] for g in self.GRAYS]:
                    neu = [230, 230, 230] if theme.lum(bg) < 0.3 else [30, 30, 30]
                    yield name, st, bg, neu

    def test_every_text_readable_on_every_pill_after_quantization(self):
        bad, total = [], 0
        for name, st, bg, neu in self.cases():
            out = self.palette(name, st, bg, neu)
            self.assertEqual(sum(k.startswith('P_') for k, _ in out), 8, f'{name}/{st}: 胶囊数不对')
            xs = {k[2:]: v for k, v in out if k.startswith('X_')}
            pills = quantized_pills(out)
            for k, v in out:
                if k.startswith('X_'):
                    self.assertIn(k[2:4], ('T_', 'L_', 'F_', 'E_', 'B_'))      # X_ 给文字键，以及液位三色（量化后撞色 / 文字不达标）
                    self.assertIsInstance(v, int)
                    self.assertTrue(16 <= v <= 255, f'{k}={v} 不是合法色号')
                    continue
                if k[:2] not in ('T_', 'L_'):
                    continue
                floor = MIN_DIM if k == 'T_DIM' else MIN_TEXT
                q = theme.q256(v)
                idx = xs.get(k, q)
                worst = min(theme.contrast(theme.xterm_rgb(idx), p) for p in pills)
                total += 1
                if worst < floor:
                    bad.append(f'{name}/{st} bg#{bg[0]:02x} {k}: 量化后 {worst:.2f} < {floor}')
                if k in xs:
                    # 只为「量化后确实不达标」的键输出 X_：真彩下已达标却仍加行 = 白占缓存
                    before = min(theme.contrast(theme.xterm_rgb(q), p) for p in pills)
                    if before >= floor:
                        bad.append(f'{name}/{st} bg#{bg[0]:02x} {k}: 量化后已达标 {before:.2f} 仍输出 X_')
        self.assertGreater(total, 800, '覆盖的组合太少')
        self.assertFalse(bad, f'{len(bad)} 处量化后不达标：\n' + '\n'.join(bad[:10]))

    def test_x_entries_do_not_change_truecolor_lines(self):
        """X_ 只是附加行：P_/T_/L_/W_ 必须与不做 256 复核时逐字节相同。"""
        for name, st, bg, neu in self.cases():
            full = self.palette(name, st, bg, neu)
            with mock.patch.object(theme, 'x256_overrides', lambda out: []):
                base = self.palette(name, st, bg, neu)
            self.assertEqual([(k, v) for k, v in full if not k.startswith('X_')], base,
                             f'{name}/{st}: 256 复核改动了真彩行')

    def test_non_semantic_x_uses_lab_nearest(self):
        """非语义键（T_DIR / T_GIT / T_SEC …）仍按 Lab 距离最近选色号，而不是「最小达标色号」：
        把选色的 `d = math.dist(...)` 改成 `d = i` 时，tokyonight + tint 浅底上的这三个键
        会一起变成 44（亮青灰），量化后虽达标却离真彩值很远。"""
        out = self.palette('tokyonight', 'tint', [0xf0, 0xf0, 0xf0], [30, 30, 30])
        kv = dict(out)
        xs = {k[2:]: v for k, v in out if k.startswith('X_')}
        pills = quantized_pills(out)
        for key in ('T_DIR', 'T_GIT', 'T_SEC'):
            self.assertIn(key, xs, f'{key} 应因量化后不达标而带 X_')
            want = theme.lab(kv[key])
            best = min(math.dist(theme.lab(theme.xterm_rgb(i)), want)
                       for i in range(16, 256)
                       if min(theme.contrast(theme.xterm_rgb(i), p) for p in pills) >= MIN_TEXT)
            got = math.dist(theme.lab(theme.xterm_rgb(xs[key])), want)
            self.assertLessEqual(got, best + 1e-9,
                                 f'{key} 没取 Lab 最近的达标色号：{xs[key]} 距离 {got:.2f} > 最小 {best:.2f}')

    def test_semantic_x_keeps_hue_on_light_glass(self):
        """浅底 tokyonight + tokyo-glass 上 T_BAD / T_CRIT 量化后不达标：旧的「Lab 最近」会
        选灰 240 (88,88,88)。语义色必须先保色相——X_ 色号的彩度 ≥ SEM_CHROMA_MIN、
        与真彩值的 Lab 色相角差 ≤ SEM_HUE_MAX。"""
        out = self.palette('tokyonight', 'tokyo-glass', [0xf0, 0xf0, 0xf0], [30, 30, 30])
        kv = dict(out)
        xs = {k[2:]: v for k, v in out if k.startswith('X_')}
        for key in ('T_BAD', 'T_CRIT'):
            self.assertIn(key, xs, f'{key} 应因量化后不达标而带 X_')
            want_hue = math.degrees(math.atan2(theme.lab(kv[key])[2], theme.lab(kv[key])[1]))
            L, a, b = theme.lab(theme.xterm_rgb(xs[key]))
            self.assertGreaterEqual(math.hypot(a, b), theme.SEM_CHROMA_MIN,
                                    f'{key} 的 X_={xs[key]} 彩度不足，语义色变成了灰')
            self.assertLessEqual(theme.hue_diff(math.degrees(math.atan2(b, a)), want_hue),
                                 theme.SEM_HUE_MAX, f'{key} 的 X_={xs[key]} 色相偏离真彩值')

    def test_semantic_x_falls_back_when_no_hue_candidate(self):
        """pastel 在深色主题背景上，胶囊（浅色块）要求文字很暗、对比度达标，达标色号里没有
        彩度 / 色相合适的候选：此时回退到全体达标候选的 Lab 最近，结果仍须达标（可以是灰）。"""
        out = self.palette('tokyonight', 'pastel', rgb(theme.THEMES['tokyonight']['bg']),
                           [230, 230, 230])
        kv = dict(out)
        xs = {k[2:]: v for k, v in out if k.startswith('X_')}
        self.assertIn('T_WARN', xs, '该组合的 T_WARN 量化后应不达标（前提）')
        pills = quantized_pills(out)
        want_hue = math.degrees(math.atan2(theme.lab(kv['T_WARN'])[2], theme.lab(kv['T_WARN'])[1]))
        cands = []
        for i in range(16, 256):
            c = theme.xterm_rgb(i)
            if min(theme.contrast(c, p) for p in pills) < MIN_TEXT:
                continue
            L, a, b = theme.lab(c)
            if math.hypot(a, b) >= theme.SEM_CHROMA_MIN and \
                    theme.hue_diff(math.degrees(math.atan2(b, a)), want_hue) <= theme.SEM_HUE_MAX:
                cands.append(i)
        self.assertFalse(cands, '前提不成立：该组合存在同色相的达标候选')
        worst = min(theme.contrast(theme.xterm_rgb(xs['T_WARN']), p) for p in pills)
        self.assertGreaterEqual(worst, MIN_TEXT, '没有同色相候选时回退结果不达标')

    def test_unsatisfiable_cluster_falls_back_to_best_possible(self):
        """量化后胶囊明度簇若横跨死区（onedark + tint 在 #545454 上量化成 0.124–0.215），
        任何单一文字色都到不了 4.5（白 3.96 / 黑 3.48）：此时退而取「对全部 P_ 最差对比度
        最高」的色号。P_ 不调整是用户裁定，这个下限只能这样收尾。"""
        bg = [0x54, 0x54, 0x54]
        out = theme.style_tokens(bg, [230, 230, 230], theme.THEMES['onedark'], 'onedark',
                                 theme.STYLES['tint'], 12)
        xs = {k[2:]: v for k, v in out if k.startswith('X_')}
        pills = quantized_pills(out)
        best = None
        for i in range(16, 256):
            worst = min(theme.contrast(theme.xterm_rgb(i), p) for p in pills)
            if best is None or worst > best[0]:      # 与 x256_overrides 同规则：平局保留较小色号
                best = (worst, i)
        self.assertLess(best[0], MIN_TEXT, '该组合本应量化后无解，说明量化实现或色板变了')
        self.assertEqual(xs['T_NEU'], best[1], '无解时没有取最差对比度最高的色号')


class DefaultPlacementUnchanged(unittest.TestCase):
    """「默认放法排最前、原本达标的组合输出逐字节不变」：把 style_tokens 里的
    `if _style_worst(out) < 0:` 改成 `if True:` 时此前全过（抽样 960 组里 849 组输出变了）。
    这里对一批默认放法已达标的组合，断言返回的就是 style_palette 用默认 pill 的结果。"""

    GRAYS = (0x20, 0x38, 0x60, 0x80, 0xc0)
    STYLES = ('tint', 'cool', 'glass', 'mono', 'jewel', 'pastel')

    def default_palette(self, name, st, bg, neu):
        """照搬 style_tokens 内「默认放法」的算法：向常态字色提亮 3% 一档直到 ΔE 达标。"""
        th, style = theme.THEMES[name], theme.STYLES[st]
        base, theme_bg = rgb(theme.SURFACE[name]), rgb(th['bg'])
        pill, lift = base, 0
        while min(math.dist(theme.lab(pill), theme.lab(bg)),
                  math.dist(theme.lab(pill), theme.lab(theme_bg))) < MIN_PILL_DE and lift < 40:
            lift += 3
            pill = theme.mix(neu, base, lift)
        return theme.style_palette(bg, neu, th, name, style, 12, pill)

    def test_compliant_defaults_are_returned_verbatim(self):
        checked, bad = 0, []
        for name in THEMES:
            theme_bg = rgb(theme.THEMES[name]['bg'])
            for st in self.STYLES:
                for bg in [theme_bg] + [[g, g, g] for g in self.GRAYS]:
                    neu = [230, 230, 230] if theme.lum(bg) < 0.3 else [30, 30, 30]
                    want = self.default_palette(name, st, bg, neu)
                    kv = dict(theme.style_tokens(bg, neu, theme.THEMES[name], name,
                                                 theme.STYLES[st], 12))
                    if style_surface(st) != 'light':
                        for background in (bg, theme_bg):
                            self.assertGreaterEqual(math.dist(theme.lab(kv['P_NEU']), theme.lab(background)),
                                                    MIN_PILL_DE, (name, st, bg))
                        if any(math.dist(theme.lab(dict(want)['P_NEU']), theme.lab(b)) < MIN_PILL_DE
                               for b in (bg, theme_bg)):
                            continue  # 旧表面色不可辨，应保住可辨距离
                    if theme._style_worst(want) < 0 or theme._gauge_worst(want, (bg, theme_bg)) < 0:
                        continue                     # 默认放法不达标（含液位的 ΔE）：本来就该换放法
                    checked += 1
                    for k, c in want:
                        if kv.get(k) != c:
                            bad.append(f'{name}/{st} bg#{bg[0]:02x} {k}: {kv.get(k)} != {c}')
                    for alias, src in (('T_MODEL', 'T_NEU'), ('T_TER', 'T_SEC'), ('T_CRIT', 'T_BAD')):
                        if kv.get(alias) != kv.get(src):
                            bad.append(f'{name}/{st} bg#{bg[0]:02x} {alias} != {src}')
        self.assertGreaterEqual(checked, 100, '符合条件的样本太少，用例失去意义')
        self.assertFalse(bad, f'{len(bad)} 处默认放法被改写：\n' + '\n'.join(bad[:10]))


class AutoDetect(unittest.TestCase):
    """THEME=auto 的终端识别：ITERM_PROFILE 选 profile、深浅色各取一套、plist 损坏回落 tokyonight。"""

    def ansi_profile(self, theme_name, name='P', **extra):
        """ANSI 1–6 用某主题的标准色，识别结果应当是该主题。"""
        prof = {'Name': name, 'Guid': 'G-' + name,
                'Background Color': comp('#101010'), 'Foreground Color': comp('#e0e0e0')}
        for i, a in enumerate(theme.THEMES[theme_name]['ansi'], 1):
            prof[f'Ansi {i} Color'] = comp(a)
        prof.update(extra)
        return prof

    def test_failed_cache_write_returns_failure_to_refresh(self):
        with tempfile.TemporaryDirectory() as dest:
            r = subprocess.run([sys.executable, PATH, 'dracula', dest],
                               capture_output=True, timeout=60)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual((r.stdout, r.stderr), (b'', b''))

    def test_plist_failure_falls_back_to_tokyonight(self):
        """文档 1：读 plist 出任何异常（缺键、损坏）都回落 tokyonight——异常不能让整个色板
        生成失败，否则状态栏一直无色。这里放一个缺 ANSI 键的 profile：取值时抛 KeyError。"""
        home = iterm_home({'Name': 'P', 'Guid': 'G0',
                           'Background Color': comp('#101010'), 'Foreground Color': comp('#e0e0e0')})
        lines = run_theme(home)
        self.assertIsNotNone(lines, 'plist 损坏时没写出色板（异常逃出了回落分支）')
        self.assertEqual(lines[0], 'THEME=auto/12/tint/on/v7')
        self.assertIn('NAME=tokyonight', lines)
        self.assertIn('P_NEU', dict(l.split('=', 1) for l in lines if '=' in l))

    def test_profile_matched_by_name_not_just_default(self):
        """ITERM_PROFILE 指定的 profile 要按名字选中：删掉按名查找那行就只剩默认 profile，
        dracula 的终端被当成默认的东京夜（主题识别退回默认而不是用户实际的 profile）。"""
        home = iterm_home(self.ansi_profile('dracula', 'Dracula'), self.ansi_profile('nord', 'Default'),
                          guid='G-Default')
        self.assertIn('NAME=dracula', run_theme(home, profile='Dracula'),
                      'ITERM_PROFILE=Dracula 没被选中，用了默认 profile')
        # ITERM_PROFILE 对不上任何 profile 时取默认 profile（这里是 nord，与回落主题 tokyonight 不同，
        # 才能区分「读了默认 profile」与「回落」）。不用「不设」：外层终端的 ITERM_PROFILE 会漏进来
        self.assertIn('NAME=nord', run_theme(home, profile='NoSuchProfile'), '名字对不上时应当取默认 profile')

    def test_lc_terminal_marks_iterm_inside_tmux(self):
        """tmux 里 TERM_PROGRAM 是 tmux，iTerm 只留下 LC_TERMINAL=iTerm2：仍要读 iTerm 的 profile。
        profile 用 dracula 色（回落主题是 tokyonight），才能区分「识别出 iTerm」与「回落」。"""
        home = iterm_home(self.ansi_profile('dracula'), guid='G-P')
        out = os.path.join(home, 'auto-tint.cache')
        for lc_terminal, want_theme in (('iTerm2', 'dracula'), (None, 'tokyonight')):
            env = dict(os.environ, HOME=home, TERM_PROGRAM='tmux', ITERM_PROFILE='P')
            env.pop('LC_TERMINAL', None)              # 外层终端的 LC_TERMINAL 会漏进来
            if lc_terminal:
                env['LC_TERMINAL'] = lc_terminal
            subprocess.run([sys.executable, PATH, 'auto', out, '12', 'tint', '7'],
                           env=env, capture_output=True, check=False, timeout=60)
            with open(out) as f:
                lines = f.read().split('\n')
            self.assertIn(f'NAME={want_theme}', lines, f'LC_TERMINAL={lc_terminal}')

    def test_separate_light_and_dark_colors(self):
        """profile 分深浅色时按 macOS 当前外观取带 suffix 的那套：suffix 写成空串就永远读
        共用的那套，浅色模式上会拿到深色（或反之）的 ANSI，识别出错误的主题。"""
        light = self.ansi_profile('nord', 'Split', **{'Use Separate Colors for Light and Dark Mode': True})
        for i in range(1, 7):                         # 共用的一套是 dracula 色
            light[f'Ansi {i} Color'] = comp(theme.THEMES['dracula']['ansi'][i - 1])
            light[f'Ansi {i} Color (Light)'] = comp(theme.THEMES['nord']['ansi'][i - 1])
            light[f'Ansi {i} Color (Dark)'] = comp(theme.THEMES['catppuccin']['ansi'][i - 1])
        home = iterm_home(light)
        # 测试机上没有 AppleInterfaceStyle 时按浅色（defaults 读出空串 ≠ 'Dark'）
        for want_dark, want_theme in ((False, 'nord'), (True, 'catppuccin')):
            fake = os.path.join(home, 'fakebin')
            os.makedirs(fake, exist_ok=True)
            with open(os.path.join(fake, 'defaults'), 'w') as f:
                f.write('#!/bin/sh\necho ' + ('Dark' if want_dark else 'Light') + '\n')
            os.chmod(os.path.join(fake, 'defaults'), 0o755)
            out = os.path.join(home, 'auto-tint.cache')
            subprocess.run([sys.executable, PATH, 'auto', out, '12', 'tint', '7'],
                           env=dict(os.environ, HOME=home, TERM_PROGRAM='iTerm.app', ITERM_PROFILE='Split',
                                    PATH=fake + os.pathsep + os.environ['PATH']),
                           capture_output=True, check=False, timeout=60)
            with open(out) as f:
                lines = f.read().split('\n')
            self.assertIn(f'NAME={want_theme}', lines, ('深色' if want_dark else '浅色') + '模式取错了那一套 ANSI')

    def test_extended_srgb_components_clamped_and_bad_chroma_falls_back(self):
        """Display P3 扩展 sRGB 越界分量（<0 或 >1）必须钳制到 0..255，且非法 pill_chroma 回落默认。"""
        prof = self.ansi_profile('tokyonight', 'P3')
        prof['Foreground Color'] = {'Red Component': -0.05, 'Green Component': 1.08, 'Blue Component': 0.8}
        home = iterm_home(prof, guid='G-P3')
        out = os.path.join(home, 'p3.cache')
        subprocess.run([sys.executable, PATH, 'auto', out, 'notanint', 'tint', '7'],
                       env=dict(os.environ, HOME=home, TERM_PROGRAM='iTerm.app', ITERM_PROFILE='P3'),
                       capture_output=True, check=False, timeout=60)
        with open(out) as f:
            lines = f.read().splitlines()
        self.assertTrue(lines[0].startswith('THEME=auto/12/tint/on/v7'))
        for l in lines:
            k, _, v = l.partition('=')
            if k[:2] in ('P_', 'T_', 'L_'):
                self.assertRegex(v, r'^\d+;\d+;\d+$', f'{k}={v} 含越界或非法分量')
                for ch in map(int, v.split(';')):
                    self.assertTrue(0 <= ch <= 255, f'{k}={v} 分量越界')


class Encoding(unittest.TestCase):
    def test_palette_bytes_do_not_depend_on_locale(self):
        """色板文件按字节写出（12-10）：内容除首行回显的 argv[1] 外都是 ASCII，首行要与调用方传进来
        的字节一致。原先按 locale 的编码写：ASCII / Latin-1 的 locale 下遇到非 ASCII 的主题名（渲染
        脚本只放行已知主题名，手工运行才有）直接写失败、退出码 1，UTF-8 下却能写出。
        LC_ALL=C 并关掉 UTF-8 模式与 locale 强制转换：不依赖机器上装了哪些 locale。"""
        home = tempfile.mkdtemp(prefix='ccpills-theme-')
        _TMPDIRS.append(home)
        out = os.path.join(home, 'enc.cache')
        env = dict(os.environ, HOME=home, LC_ALL='C', PYTHONCOERCECLOCALE='0', PYTHONUTF8='0')
        for k in ('TERM_PROGRAM', 'LC_TERMINAL', 'PYTHONIOENCODING'):
            env.pop(k, None)
        r = subprocess.run([sys.executable, PATH, '主题', out, '12', 'tint', '7'],
                           env=env, capture_output=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b'', b''))
        with open(out, 'rb') as f:
            lines = f.read().split(b'\n')
        self.assertEqual(lines[:2], [b'THEME=' + os.fsencode('主题') + b'/12/tint/on/v7', b'NAME=tokyonight'])
        self.assertTrue(all(l.isascii() for l in lines[1:]), '首行之外出现了非 ASCII 内容')


if __name__ == '__main__':
    unittest.main()
