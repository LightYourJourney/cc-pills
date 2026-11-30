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


def palette(home, style, theme_name='auto', ver='4'):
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
    subprocess.run([sys.executable, PATH, 'auto', out, '12', 'tint', '4'],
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
                pills = {k: level(v) for k, v in kv.items() if k.startswith('P_')}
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
                self.assertEqual(lines[0], f'THEME={t}/12/{st}/v4')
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

    def test_surface_lift_upper_limit_reaches_min_de(self):
        """提亮上限写小了（例如 20）时，onedark / nord 在中灰背景上只提亮 21% 就停：
        #505050 上表面色与背景的 ΔE 只有 9.6，#585858 上只有 7.6——胶囊融进背景。
        这里锁住「提亮循环要跑到 ΔE 达标」这个可观察结果。"""
        cases = (('onedark', 0x50, [200, 200, 200]), ('onedark', 0x58, [255, 255, 255]),
                 ('onedark', 0x58, [200, 200, 200]), ('nord', 0x58, [200, 200, 200]))
        for name, g, fg in cases:
            bg = [g, g, g]
            kv = self.kv(name, 'tint', bg, fg)
            de = min(math.dist(theme.lab(kv['P_NEU']), theme.lab(b))
                     for b in (bg, rgb(theme.THEMES[name]['bg'])))
            self.assertGreaterEqual(de, MIN_PILL_DE,
                                    f'{name} gray {g} fg#{fg[0]:02x}: 基础胶囊 ΔE {de:.1f} < {MIN_PILL_DE}')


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
        self.assertEqual(lines[0], 'THEME=auto/12/tint/v4')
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
            subprocess.run([sys.executable, PATH, 'auto', out, '12', 'tint', '4'],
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
        subprocess.run([sys.executable, PATH, 'auto', out, 'notanint', 'tint', '4'],
                       env=dict(os.environ, HOME=home, TERM_PROGRAM='iTerm.app', ITERM_PROFILE='P3'),
                       capture_output=True, check=False, timeout=60)
        with open(out) as f:
            lines = f.read().splitlines()
        self.assertTrue(lines[0].startswith('THEME=auto/12/tint/v4'))
        for l in lines:
            k, _, v = l.partition('=')
            if k[:2] in ('P_', 'T_', 'L_'):
                self.assertRegex(v, r'^\d+;\d+;\d+$', f'{k}={v} 含越界或非法分量')
                for ch in map(int, v.split(';')):
                    self.assertTrue(0 <= ch <= 255, f'{k}={v} 分量越界')


if __name__ == '__main__':
    unittest.main()
