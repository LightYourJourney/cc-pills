#!/usr/bin/env python3
"""Claude Code 状态栏配色助手（由 statusline-command.sh 的 --refresh 后台模式调用）。

用法：statusline-theme.py <THEME> <缓存路径> [pill_chroma] [pill_style] [格式版本] [gauge]
  THEME = auto | tokyonight | dracula | catppuccin | onedark | nord
  pill_style = tint | cool | jewel | glass | mono | pastel | tokyo-glass（见 STYLES）
  格式版本由 bash 侧 PALETTE_V 传入，原样写进首行——版本号只在 bash 一处维护
  gauge = on | off（缺省 on）：液位胶囊的色板键要不要输出，见下面 F_ / E_ / B_

写入缓存：首行 THEME=<请求值>/<pill_chroma>/<pill_style>/<gauge>/v<格式版本>，次行 NAME=<实际主题>，
其余每行 KEY=R;G;B（W_ACC 例外，是字重 SGR）。bash 同步路径只读缓存、不做颜色计算：
  P_GIT / P_MODEL / P_CTX / P_Q5 / P_Q7 / P_USD / P_TAIL
                   各组胶囊底色，由胶囊风格 STYLES 生成（pill_style 可选）；模型、尾段胶囊各有
                   自己的键，具体颜色由风格决定
  P_NEU            告警胶囊（cache / claude）底色 = 基础表面色（pastel 为模型胶囊色）
  T_NEU            主值文字（终端前景色；bash 侧加粗）
  T_MODEL          模型名（tokyo-glass 为冷蓝；其余风格 = T_NEU）
  T_SEC            次值文字（中性灰，同组里的附属数字：ctx 量、重置倒计时、$/h 等）
  T_TER            第三级统计值：hit / io / api（tokyo-glass 低于次值；其余风格 = T_SEC）
  L_CTX / L_QUOTA / L_Q7 / L_USD
                   各组标签色（ctx / 5h / 7d / 费用）：主题强调色混入前景色降饱和，刻意
                   避开黄、红色相——那两种只留给告警；风格带 label='pill' 时改取各自
                   胶囊的色相，底与标签成对
  T_DIR / T_GIT    目录、分支的淡主题色点缀
  T_WARN / T_BAD   语义色：提醒（黄）/ 危险（红），只用在需要注意的那一项文字上
  T_CRIT           强危险：已用 ≥ crit_at 或很快用完（tokyo-glass 为明显红；其余风格 = T_BAD）
  T_MUTED / T_DIM  尾段标签弱化字 / 分隔符
  X_<KEY>          256 色终端的备用色号（16–255，见下）：仅当真彩色在 xterm 256 色量化后
                   对某块胶囊不达标时才出现（液位的 F_ 与 E_ 量化后同号时也成对给 X_F_* / X_E_*）；
                   bash 侧 CDEPTH=5 时优先用 5;<色号>，
                   CDEPTH=2（真彩）完全忽略。P_/T_/L_/W_ 行本身保持真彩色不变
  F_CTX / F_Q5 / F_Q7 / F_USD   液位胶囊（gauge=on 才有）：ctx / 5h / 7d / 日预算与网关限额（底色同费用）「已填」的那一段
  E_CTX / E_Q5 / E_Q7 / E_USD   「未填」的那一段：往文字更好读的方向偏（浅字更暗、深字更亮）、色调靠向中性胶囊；
                   也是该组最好读的底色，跨档提示的反显字用它。tokyo-glass 的胶囊本来就贴着背景，
                   E 约等于 P、F 往远离背景的方向提
  B_CTX / B_Q5 / B_Q7 / B_USD   呼吸的另一档：F 与 E 的中点
                   F 明度尽量与该组 P_ 相同、彩度更高（同明度 = 同相对亮度，文字色基本不必变）；
                   E 与终端背景 ΔE ≥ GAUGE_BG_DE，F 与 E 的 ΔE ≥ GAUGE_FE_DE；全部 T_ / L_ 对
                   P_ / F_ / E_ / B_ 都要达标（放法搜索与 256 色复核把它们一并算进去）
  F_NEU / E_NEU    cache 将过期的黄色告警胶囊（P_NEU）的液位，往下退（已填 = 剩余 ÷ (TTL/6)）：沿用 P_NEU 的色调，
                   只差明度（F_ 的「彩度 +8」不套用；纯灰衬着黄字发棕，也不用）。F 尽量与 P_NEU 同明度，E 夹在终端背景
                   与 F 之间、两者 ΔE 追到 GAUGE_FE_AIM（退到 GAUGE_FE_DE 为止），E 与终端背景 ΔE ≥ GAUGE_BG_DE。
                   画在上面的文字只有 T_WARN，所以只对它验收对比度，其余 T_ / L_ 不看这两个键；它永远不会强红，
                   所以没有 B_NEU。256 色下 F 与 E 同号或文字不达标时同样给 X_F_NEU / X_E_NEU
                   （在 T_ 的备用色号定完之后复核，不影响任何已有的键）
  W_ACC            会话费用的字重 SGR：1 加粗 / 22 常规（tokyo-glass 降为二级、不加粗）

  1. 终端识别（THEME=auto）：在 iTerm 里（TERM_PROGRAM=iTerm.app 或 LC_TERMINAL=iTerm2，
     后者在 tmux 里也在）读当前 profile（ITERM_PROFILE 名，缺省取默认 profile）的 ANSI
     1–6 号色，与各主题标准终端色逐色 CIE76 ΔE 求和，取最小者；profile 分深浅色时按
     macOS 当前外观取对应一套。非 iTerm、或读 plist 出任何异常（缺键、损坏），回落
     tokyonight——异常不能让整个色板生成失败，否则状态栏一直无色。
  2. 基础表面色 = 主题官方表面色（SURFACE；Dracula 为 current-line #44475a，与 iTerm
     Dracula 预设的 Selection Color 相同），默认放法逐步向中性字色提亮（每档 3%，上限
     42%：先判 lift < 40 再加 3），直到与实际终端背景的 CIE76 ΔE ≥ MIN_PILL_DE。主题
     标准背景是第二个约束（iTerm 的透明度 / 模糊只提亮默认背景、胶囊底不透明，实测背景
     从 profile 的 #1e1f29 变成 #272a36），但 ΔE 只对实际终端背景保证：浅色 profile 上
     主题标准背景不代表实际背景，白底 + onedark / nord 时与它的 ΔE 只有 3.8 / 2.6。这道门槛
     只约束基础表面色；各风格的组胶囊明度、彩度由风格定义，不逐组套这道门槛（逐组提亮
     会抹平风格的明暗节奏，见 docs/DECISIONS.md）。
     默认放法让 T_/L_ 文字达不到 MIN_CONTRAST 时（中灰背景上胶囊落进 L*≈50 的死区，
     白字与墨字都无解），依次换其它提亮档位、再换到背景另一侧，取第一个全部达标的放法。
     默认放法排最前，原本达标的背景输出逐字节不变。
  3. 字色从目标色出发逐步混白或混墨（取与底色对比度更高的一端），直到与「最难达标的
     那块胶囊」的 WCAG 对比度达标：浅字对最亮的胶囊、深字对最暗的胶囊；尾段也在胶囊里，
     同样对胶囊校正。字色极性由风格 / 终端前景决定，换放法时改按胶囊实际明暗重定（中灰
     底上胶囊可能比底色更暗，浅字压在亮胶囊上只有 3.76）。中灰底色上 7:1 数学上无解，
     此时退到 MIN_CONTRAST。

任何未预料的异常静默退出（不写缓存），bash 侧沿用旧色板或回落无色，并按 THEME_TTL 退避重试。
"""
import math
import os
import plistlib
import subprocess
import sys
import tempfile

MIN_PILL_DE = 12     # 胶囊底与 profile 背景、主题标准背景的最小 CIE76 ΔE
# 各主题官方表面色（胶囊底）
SURFACE = {'tokyonight': '#3b4261', 'dracula': '#44475a', 'catppuccin': '#45475a',
           'onedark': '#3e4452', 'nord': '#434c5e'}
ACCENT_MIX = 45      # 目录 / 分支点缀色中强调色的占比（%），其余为中性字色
PILL_CHROMA = 12     # tint 风格的淡染彩度（argv[3] 可覆盖；0 = 统一底色）
PILL_STYLE = 'tint'  # 胶囊风格（argv[4] 可覆盖），见 STYLES

# 固定色相（取自 Dracula 强调色，冷色 / 宝石 / 粉彩风格用；与终端主题无关）
HUES = {'indigo': '#6272a4', 'teal': '#50e3c2', 'purple': '#bd93f9', 'blue': '#6c8cff',
        'cyan': '#8be9fd', 'pink': '#ff79c6', 'green': '#50fa7b',
        'orchid': '#f5c2e7'}      # 粉紫（Catppuccin 的粉）：色相与 5h 的紫差约 25–30°，tint 的 7d 用
GROUPS = ('git', 'model', 'ctx', 'q5', 'q7', 'usd', 'tail')
# 胶囊风格（先做了 A–F 六种，看完 iTerm 实渲染预览后全部保留为配置项）。
# 每组 (色相, 明度, 彩度)：色相 = 'key' 取主题色板（THEMES 键）、HUES 名取固定色相、
# None 取表面色自身的色相；明度 dark 风格为相对表面色明度的偏移（适配各主题），
# light 风格为绝对值。label='pill' 时标签色取自己胶囊的色相，否则取主题组色。
#   tint   A 同明度淡染：只换色相、彩度 = pill_chroma（第十版；暖色组偏棕，用户嫌土气，
#          12-16 起 git 固定蓝、7d 固定粉紫，五套主题一致，不再取主题的橙 / 各自的 q7 色）
#   cool   B 冷色系：蓝 / 靛 / 紫 / 青 / 蓝绿，Tokyo Night / lualine 气质
#   jewel  C 宝石色：更深更纯、避开棕 / 橄榄色相，GitHub / Linear 标签气质
#   glass  D 极简玻璃：纯中性灰两档明暗交替，颜色只在标签与告警上
#   mono   E 单色深浅：只用主题紫，靠明暗区分
#   pastel F 粉彩亮块：浅色马卡龙底 + 墨色字，Catppuccin / starship 气质
#   tokyo-glass  B / C / D 融合：Tokyo Night 冷色 Token + 近背景
#          的「玻璃」胶囊 + 三级信息层级，见 glass_tokens()
STYLES = {
    'tint':   dict(label='theme', groups={'git': ('blue', 0, None), 'model': (None, 0, 0),
                   'ctx': ('ctx', 0, None), 'q5': ('q5', 0, None), 'q7': ('orchid', 0, None),
                   'usd': ('usd', 0, None), 'tail': (None, 0, 0)}),
    'cool':   dict(label='pill', groups={'git': ('indigo', -0.6, 18), 'model': (None, 0, 0),
                   'ctx': ('teal', -0.6, 18), 'q5': ('purple', -0.6, 18), 'q7': ('blue', -0.6, 18),
                   'usd': ('cyan', -0.6, 18), 'tail': (None, 0, 0)}),
    'jewel':  dict(label='pill', groups={'git': ('blue', -4.6, 26), 'model': (None, -4.6, 4),
                   'ctx': ('teal', -4.6, 24), 'q5': ('purple', -4.6, 28), 'q7': ('pink', -4.6, 26),
                   'usd': ('cyan', -4.6, 22), 'tail': (None, -4.6, 4)}),
    'glass':  dict(label='theme', groups={'git': (None, 2.4, 1.5), 'model': (None, -3.6, 1.5),
                   'ctx': (None, 2.4, 1.5), 'q5': (None, -3.6, 1.5), 'q7': (None, 2.4, 1.5),
                   'usd': (None, -3.6, 1.5), 'tail': (None, 2.4, 1.5)}),
    'mono':   dict(label='theme', groups={'git': ('q5', 3.4, 14), 'model': ('q5', -4.6, 14),
                   'ctx': ('q5', 3.4, 14), 'q5': ('q5', -4.6, 14), 'q7': ('q5', 3.4, 14),
                   'usd': ('q5', -4.6, 14), 'tail': ('q5', -0.6, 14)}),
    'tokyo-glass': dict(tokens=True),
    'pastel': dict(label='pill', light=True, groups={'git': ('pink', 82, 26), 'model': (None, 86, 4),
                   'ctx': ('green', 84, 30), 'q5': ('purple', 80, 28), 'q7': ('blue', 82, 26),
                   'usd': ('cyan', 84, 24), 'tail': (None, 78, 4)}),
}
LABEL_MIX = 60       # 组标签色中强调色的占比（%）
LABEL_CHROMA = 0.75  # 标签彩度上限 = 告警色（黄 / 红中较低者）彩度 × 此值：标签再鲜艳也不压过告警
PRI_CONTRAST = 7.0   # 主值字与胶囊底的最低对比度：明显亮于次值（≥ 4.5），主次才分得开
SEC_MIX = 55         # 次值灰中前景色的占比（%），其余为胶囊底；不足 MIN_CONTRAST 时自动提亮
MIN_CONTRAST = 4.5   # WCAG AA
DIM_CONTRAST = 2.0   # 分隔符只需可辨

# 液位胶囊（gauge）：ctx / 5h / 7d / 日预算与网关限额（usd 的底色）四组从左填到已用百分比。每组三个色：
# F_ 已填、E_ 未填、B_ 呼吸的另一档（F 与 E 的中点）
GAUGE_GROUPS = ('ctx', 'q5', 'q7', 'usd')
GAUGE_FE_DE = 10     # 已填与未填的最小 ΔE（肉眼可辨）；取色时先追 GAUGE_FE_AIM，追不到才退到这条下限
GAUGE_FE_AIM = 14
GAUGE_BG_DE = 6      # 未填与实际终端背景的最小 ΔE（再靠近就和背景分不开）
GAUGE_E_SHIFT = 4    # 未填比 P 往「文字更好读」方向偏的明度上限（L*）
GAUGE_E_BACK = 6     # P 本身贴着背景时，未填往「更难读」方向让出的明度上限（L*），文字仍须达标
GAUGE_E_TINT = 40    # 未填里 P 自身色调的占比（%），其余取中性胶囊的色调：单降彩度时紫 / 粉会发棕
GAUGE_F_DC = 8       # 已填比 P 多出的彩度起点（L* 相同，逐步加到 40）
GAUGE_F_BACKOFF = (0, 0.5, 1, 2)   # P 无余量时，已填往好读方向退的明度（L*）
GAUGE_TG_UP = 3      # tokyo-glass：已填往远离背景方向多提的明度上限（L*）
# cache 将过期的告警胶囊（P_NEU）也画液位：F_NEU 已填 / E_NEU 未填，沿用 P_NEU 的色调、只差明度
# （用户不喜欢发棕发黄的底色，F_ 的「彩度 +8」不套用）。它永远不会 CRIT，所以没有 B_NEU。
# 会画在上面的文字只有 T_WARN（项间分隔是空格，T_DIM 画不出东西），所以只对它验收对比度
NEU_KEYS = ('F_NEU', 'E_NEU')
NEU_TEXTS = (('T_WARN', MIN_CONTRAST),)

# 各主题：标准背景、标准终端 ANSI 1–6（红绿黄蓝品青，用于识别），以及角色强调色
THEMES = {
    'tokyonight': dict(q7='#7aa2f7', bg='#1a1b26', ansi=['#f7768e', '#9ece6a', '#e0af68', '#7aa2f7', '#bb9af7', '#7dcfff'],
                       dir='#7aa2f7', git='#ff9e64', model='#a9b1d6', ctx='#9ece6a', q5='#bb9af7',
                       usd='#7dcfff', warn='#e0af68', bad='#f7768e', muted='#787c99', dim='#4a5072'),
    'dracula':    dict(q7='#ff79c6', bg='#282a36', ansi=['#ff5555', '#50fa7b', '#f1fa8c', '#bd93f9', '#ff79c6', '#8be9fd'],
                       dir='#ff79c6', git='#ffb86c', model='#c6c8d6', ctx='#50fa7b', q5='#bd93f9',
                       usd='#8be9fd', warn='#f1fa8c', bad='#ff5555', muted='#8a92bf', dim='#55597a'),
    'catppuccin': dict(q7='#f5c2e7', bg='#1e1e2e', ansi=['#f38ba8', '#a6e3a1', '#f9e2af', '#89b4fa', '#f5c2e7', '#94e2d5'],
                       dir='#89b4fa', git='#fab387', model='#a6adc8', ctx='#a6e3a1', q5='#cba6f7',
                       usd='#89dceb', warn='#f9e2af', bad='#f38ba8', muted='#7f849c', dim='#45475a'),
    'onedark':    dict(q7='#61afef', bg='#282c34', ansi=['#e06c75', '#98c379', '#e5c07b', '#61afef', '#c678dd', '#56b6c2'],
                       dir='#61afef', git='#d19a66', model='#abb2bf', ctx='#98c379', q5='#c678dd',
                       usd='#56b6c2', warn='#e5c07b', bad='#e06c75', muted='#848b98', dim='#4b5263'),
    'nord':       dict(q7='#81a1c1', bg='#2e3440', ansi=['#bf616a', '#a3be8c', '#ebcb8b', '#81a1c1', '#b48ead', '#88c0d0'],
                       dir='#81a1c1', git='#d08770', model='#d8dee9', ctx='#a3be8c', q5='#b48ead',
                       usd='#88c0d0', warn='#ebcb8b', bad='#bf616a', muted='#8c96ab', dim='#4c566a'),
}


def rgb(h):
    h = h.lstrip('#')
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def lin(c):
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def lum(c):
    r, g, b = map(lin, c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted([lum(a), lum(b)], reverse=True)
    return (la + 0.05) / (lb + 0.05)


def lab(c):
    r, g, b = map(lin, c)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def mix(a, b, p):
    return [round(x * p / 100 + y * (100 - p) / 100) for x, y in zip(a, b)]


# ── xterm 256 色量化（与 statusline-command.sh 的 c6 / sgr 逐字节一致）──
# 色块六档 0/95/135/175/215/255（不等距）+ 灰阶 232–255（8 + 10k）：两者各取最近，
# 再按平方距离择优，平局取色块。bash 侧是唯一在渲染时做量化的地方，这里只为「量化后
# 复核对比度」复制一份；两边一致性由 tests/test_theme.py 的 q256_vs_bash_sgr 锁定。
CUBE6 = (0, 95, 135, 175, 215, 255)


def q256(c):
    """(R,G,B) → xterm 256 色号（16–255），算法与 bash sgr() 相同。"""
    r, g, b = c

    def c6(v):
        if v < 48:
            i = 0
        elif v < 115:
            i = 1
        else:
            i = min((v - 35) // 40, 5)
        return i, (55 + 40 * i if i else 0)
    ri, rl = c6(r)
    gi, gl6 = c6(g)
    bi, bl = c6(b)
    cd = (r - rl) ** 2 + (g - gl6) ** 2 + (b - bl) ** 2
    # bash 的整数除法向零截断；avg-3 只在 0..2 时为负，截断后与「//」相差 1，再被钳成 0
    k = min(max(int(((r + g + b) // 3 - 3) / 10), 0), 23)
    gv = 8 + 10 * k
    gd = (r - gv) ** 2 + (g - gv) ** 2 + (b - gv) ** 2
    return 232 + k if gd < cd else 16 + 36 * ri + 6 * gi + bi


def xterm_rgb(i):
    """xterm 256 色号 16–255 → 该色块 / 灰阶的 RGB（终端实际显示的颜色）。"""
    if i >= 232:
        g = 8 + 10 * (i - 232)
        return [g, g, g]
    n = i - 16
    return [CUBE6[n // 36], CUBE6[(n % 36) // 6], CUBE6[n % 6]]


# 16–255 的 RGB / Lab / 相对亮度 / 彩度 / 色相角都是常量：每个不达标键都要扫 240 个色号，
# 预计算一次后逐键复用（输出逐字节不变）；彩度与色相角供语义色的同色相筛选直接用。
XTERM = tuple((i, xterm_rgb(i), lab(xterm_rgb(i))) for i in range(16, 256))
XTERM_LUM = tuple(lum(c) for _, c, _ in XTERM)
XTERM_CHROMA = tuple(math.hypot(v[1], v[2]) for _, _, v in XTERM)
XTERM_HUE = tuple(math.degrees(math.atan2(v[2], v[1])) for _, _, v in XTERM)


def contrast_lum(la, lb):
    """两个相对亮度之间的 WCAG 对比度（与 contrast() 同式，省掉重复的 lum()）。"""
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


# 语义色在 256 色里先保色相：浅底 tokyonight + tokyo-glass 上 T_BAD (126,73,92) 量化后
# 不达标，旧规则「对全部胶囊达标且 Lab 最近」挑中灰 240 (88,88,88)——Lab 距离是最近，但
# 红色语义没了；达标的暗红 52 (95,0,0) 只是 Lab 远一点。语义色改在「彩度 ≥ SEM_CHROMA_MIN
# 且色相角与真彩值相差 ≤ SEM_HUE_MAX」的达标色号里取 Lab 最近（平局取小色号）；没有这样的
# 候选（如 pastel 的粉彩语义色）再退到全体达标候选，仍没有才退「最差对比度最高」。
SEM_CHROMA_MIN = 20     # CIELAB 彩度下限：20 以下肉眼看基本是灰
SEM_HUE_MAX = 45        # 色相角容差（度）：±45° 内仍认作同一色相族
SEMANTIC = ('T_WARN', 'T_BAD', 'T_CRIT')


def hue_diff(a, b):
    """两个 Lab 色相角（度）的最小夹角（0–180）。"""
    d = abs(a - b) % 360
    return min(d, 360 - d)


GAUGE_FE_DE_256 = 8     # 256 色里 F 与 E 备用色号之间的最小 ΔE（色块本身只有 240 档，比真彩的 10 放宽一点）
GAUGE_X_NEAR = 8        # 备用色号只在与真彩值最近的这几个里挑


def _gauge_near(c):
    """与真彩值 c Lab 最近的几个 xterm 色（XTERM 下标）。"""
    want = lab(c)
    return sorted(range(len(XTERM)), key=lambda j: (math.dist(XTERM[j][2], want), j))[:GAUGE_X_NEAR]


def _gauge_x256_one(c, texts):
    """c 量化后文字（真彩值）对它不达标时，换一个邻近的、文字达标的色号；没有就返回 None（不动）。"""
    q = q256(c)
    if all(contrast_lum(lum(t), lum(xterm_rgb(q))) >= floor for t, floor in texts):
        return None
    for j in _gauge_near(c):
        if all(contrast_lum(lum(t), XTERM_LUM[j]) >= floor for t, floor in texts):
            return XTERM[j][0]
    return None


def _gauge_x256(f, e, texts):
    """F_ / E_ 量化后落到同一色号时给两个不同的备用色号：各取与真彩值 Lab 最近的几个，
    要求文字（真彩值）对两者都达标、两者 ΔE ≥ GAUGE_FE_DE_256，总距离最小；没有这样的组合
    就放宽到「只要不同色号」。返回 (F 色号, E 色号)。"""
    def readable(j):
        return all(contrast_lum(lum(t), XTERM_LUM[j]) >= floor for t, floor in texts)
    cf, ce = _gauge_near(f), _gauge_near(e)
    lf, le = lab(f), lab(e)
    best = None
    for strict in (True, False):
        for i in cf:
            for j in ce:
                if i == j:
                    continue
                if strict and not (readable(i) and readable(j)
                                   and math.dist(XTERM[i][2], XTERM[j][2]) >= GAUGE_FE_DE_256):
                    continue
                d = math.dist(XTERM[i][2], lf) + math.dist(XTERM[j][2], le)
                if best is None or d < best[0]:
                    best = (d, XTERM[i][0], XTERM[j][0])
        if best:
            break
    return best[1], best[2]


def x256_overrides(out):
    """256 色复核：给定真彩色板 out=[(KEY, RGB)]，返回需要额外输出的 X_ 行。

    先把所有 P_（和液位的 F_ / E_ / B_）量化成终端实际显示的色块；F 与 E 量化后落到同一色号
    时先各给一个备用色号（X_F_* / X_E_*，见 _gauge_x256）。某个 T_/L_ 键量化后对任一胶囊低于阈值
    （T_DIM 用 DIM_CONTRAST，其余 MIN_CONTRAST）时，在 16–255 里找一个对全部量化胶囊
    都达标、且与该键真彩值 Lab 距离最近的色号（平局取较小色号）；语义色先按色相过滤
    （见 SEM_CHROMA_MIN / SEM_HUE_MAX）。找不到达标色号就取「对全部胶囊最差对比度最高」的。
    没有问题的键不输出，真彩色行完全不受影响。"""
    kv = dict(out)
    texts = [(c, DIM_CONTRAST if k == 'T_DIM' else MIN_CONTRAST) for k, c in out if k[:2] in ('T_', 'L_')]
    extra, gx = [], {}
    for g in GAUGE_GROUPS:
        f, e = kv.get('F_' + g.upper()), kv.get('E_' + g.upper())
        if f is None or e is None:
            continue
        fix = {k: _gauge_x256_one(kv[k + g.upper()], texts) for k in ('F_', 'E_', 'B_')}
        # 量化后文字对它不达标的，先换邻近达标的色号；换完 F 与 E 仍同号（或本来就同号）再成对挑
        qf = q256(f) if fix['F_'] is None else fix['F_']
        qe = q256(e) if fix['E_'] is None else fix['E_']
        if qf == qe:
            fix['F_'], fix['E_'] = _gauge_x256(f, e, texts)
        for k, x in fix.items():
            if x is not None:
                gx[k + g.upper()] = x
    extra += [('X_' + k, v) for k, v in gx.items()]
    pills = [xterm_rgb(gx.get(k, q256(c))) for k, c in out
             if k[:2] in ('P_', 'F_', 'E_', 'B_') and k not in NEU_KEYS]
    pill_lums = [lum(p) for p in pills]
    for k, c in out:
        if k[:2] not in ('T_', 'L_') or not pills:
            continue
        floor = DIM_CONTRAST if k == 'T_DIM' else MIN_CONTRAST
        q_lum = lum(xterm_rgb(q256(c)))
        if min(contrast_lum(q_lum, p) for p in pill_lums) >= floor:
            continue
        want = lab(c)
        want_hue = math.degrees(math.atan2(want[2], want[1]))
        best = None                     # (Lab 距离, 色号)：严格小于才换，平局保留较小色号
        hue_best = None                 # 语义色：同色相族里的 Lab 最近
        fallback = None                 # (最差对比度, 色号)：严格大于才换，平局保留较小色号
        for j, (i, rgb_i, lab_i) in enumerate(XTERM):
            worst = min(contrast_lum(XTERM_LUM[j], p) for p in pill_lums)
            if fallback is None or worst > fallback[0]:
                fallback = (worst, i)
            if worst < floor:
                continue
            d = math.dist(lab_i, want)
            if best is None or d < best[0]:
                best = (d, i)
            if k in SEMANTIC and XTERM_CHROMA[j] >= SEM_CHROMA_MIN \
                    and hue_diff(XTERM_HUE[j], want_hue) <= SEM_HUE_MAX \
                    and (hue_best is None or d < hue_best[0]):
                hue_best = (d, i)
        pick = hue_best or best or fallback
        extra.append(('X_' + k, pick[1]))
    if all(k in kv for k in NEU_KEYS):
        # cache 胶囊的液位：T_ 的备用色号都定完之后再复核（只加行、不影响上面任何键），文字取 256 色下
        # 实际显示的那个色（有 X_ 的用 X_）。撞色或文字不达标时换邻近色号，与 F_ / E_ 同一套办法
        ex = {k[2:]: v for k, v in extra if k.startswith('X_')}
        ntexts = [(xterm_rgb(ex.get(k, q256(kv[k]))), floor) for k, floor in NEU_TEXTS]
        f, e = kv['F_NEU'], kv['E_NEU']
        fix = {'F_NEU': _gauge_x256_one(f, ntexts), 'E_NEU': _gauge_x256_one(e, ntexts)}
        qf = q256(f) if fix['F_NEU'] is None else fix['F_NEU']
        qe = q256(e) if fix['E_NEU'] is None else fix['E_NEU']
        if qf == qe:
            fix['F_NEU'], fix['E_NEU'] = _gauge_x256(f, e, ntexts)
        extra += [('X_' + k, x) for k, x in fix.items() if x is not None]
    return extra


INK = [20, 20, 28]                  # 浅色胶囊（pastel）上的墨色


WHITE = [255, 255, 255]


def is_light(c):
    """浅底 = 墨色字比白字对比度更高（与 legible 的方向判据同源；此前用固定亮度阈值 0.18，
    与两端对比度相等的交点约 0.196 不一致，灰 118 上会选墨色只得 4.03 而白字可达 4.54）。"""
    return contrast(INK, c) > contrast(WHITE, c)


def legible(fg, bg, target):
    """fg 逐步混向对比度更高的一端（白或墨）直到与 bg 对比度达标（色相保持，只改明暗）。
    达不到 target 时退到 MIN_CONTRAST（中灰底上 7:1 无解，见文档 3）；仍达不到则取端点。
    首选端由「底色偏浅还是偏深」决定；若它连 MIN_CONTRAST 都达不到，换另一端再试一次
    ——中灰底上胶囊被抬到偏亮、首选端却仍是白，墨色那端才达标（对比度矩阵测试发现）。"""
    ends = [INK, WHITE] if is_light(bg) else [WHITE, INK]
    for end in ends:
        for goal in (target, MIN_CONTRAST):
            for p in range(0, 101, 4):
                c = mix(end, fg, p)
                if contrast(c, bg) >= goal:
                    return c
        if contrast(end, bg) < MIN_CONTRAST:
            continue                              # 这一端连下限都够不到，换另一端
        return end
    return max(ends, key=lambda e: contrast(e, bg))


def lab2rgb(L, a, b):
    """CIELAB（D65）→ sRGB，越界截断。"""
    fy = (L + 16) / 116
    g = lambda t: t ** 3 if t ** 3 > 0.008856 else (t - 16 / 116) / 7.787
    x, y, z = g(fy + a / 500) * 0.95047, g(fy), g(fy - b / 200) * 1.08883
    enc = lambda c: 255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)
    return [max(0, min(255, round(enc(v)))) for v in (3.2406 * x - 1.5372 * y - 0.4986 * z,
                                                      -0.9689 * x + 1.8758 * y + 0.0415 * z,
                                                      0.0557 * x - 0.2040 * y + 1.0570 * z)]


def lch(L, c, accent):
    """明度 L + accent 的色相 + 彩度 c。"""
    _, a, b = lab(accent)
    h = math.atan2(b, a)
    return lab2rgb(L, c * math.cos(h), c * math.sin(h))


def chroma(c):
    """CIELAB 彩度（鲜艳程度）。"""
    _, a, b = lab(c)
    return math.hypot(a, b)


def gauge_colors(out, pills, hues, bgs, e_shift=GAUGE_E_SHIFT, f_up=0, away=1):
    """液位胶囊的 F_ / E_ / B_ 色（返回 [(键, RGB)]）。out 是已生成的 T_/L_（文字色不再变）。

    pills / hues：{组: 胶囊色 / 色相来源色}；bgs：必须与之拉开距离的终端背景。
    E：L* 往文字更好读的方向偏 e_shift 以内（浅字 → 更暗、深字 → 更亮）、色调向中性胶囊（尾段）靠到只剩 GAUGE_E_TINT%，
       取与每个背景 ΔE ≥ GAUGE_BG_DE 且全部文字达标的最大偏移；P 本身贴着背景、往好读一侧找不到时，
       再往难读一侧让（最多 GAUGE_E_BACK）；都不行就用 P 本身。
    F：L* 与 P 相同（相对亮度相同，文字对比度不变）、彩度比 P 多 GAUGE_F_DC 起，加到与 E 的 ΔE 达
       GAUGE_FE_AIM；f_up > 0（tokyo-glass）时先试往 away 方向多提几档。
    B：F 与 E 的中点。"""
    texts = [(c, DIM_CONTRAST if k == 'T_DIM' else MIN_CONTRAST) for k, c in out if k[:2] in ('T_', 'L_')]
    fg = dict(out)['T_NEU']

    def readable(c):
        return all(contrast(t, c) >= floor for t, floor in texts)

    res = {'F_': [], 'E_': [], 'B_': []}
    _, an, bn = lab(pills['tail'])
    for g in GAUGE_GROUPS:
        p, hue = pills[g], hues[g]
        Lp, ap, bp = lab(p)
        cp = math.hypot(ap, bp)
        sgn = -1 if lab(fg)[0] > Lp else 1       # 浅字 → E 往暗处偏，深字 → 往亮处偏
        e = None
        # 先往「更好读」的一侧找（偏移从大到小）；P 本身就贴着背景（glass 的低档胶囊）时，再往远离
        # 文字的一侧让几档，只要文字仍达标
        for dl in list(range(e_shift, -1, -1)) + list(range(-1, -GAUGE_E_BACK - 1, -1)):
            c = lab2rgb(Lp + sgn * dl, an + (ap - an) * GAUGE_E_TINT / 100, bn + (bp - bn) * GAUGE_E_TINT / 100)
            if readable(c) and all(math.dist(lab(c), lab(b)) >= GAUGE_BG_DE for b in bgs):
                e = c
                break
        if e is None:
            e = list(p)
        f, best = None, None
        # F 的 L* 先取与 P 相同（相对亮度相同）；P 正是最难达标的那块时一点余量都没有，再往好读的一侧
        # 退半档、一档……（B 是 F 与 E 的中点，也要达标）
        for up in range(f_up, -1, -1):
            for dd in GAUGE_F_BACKOFF:
                for dc in range(GAUGE_F_DC, 41, 2):
                    c = lch(Lp + away * up + sgn * dd, cp + dc, hue)
                    if not (readable(c) and readable(mix(c, e, 50))):
                        continue
                    d = math.dist(lab(c), lab(e))
                    if d >= GAUGE_FE_AIM:
                        f = c
                        break
                    if best is None or d > best[0]:
                        best = (d, c)
                if f:
                    break
            if f:
                break
        if f is None:
            f = best[1] if best else list(p)
        res['F_'].append(('F_' + g.upper(), f))
        res['E_'].append(('E_' + g.upper(), e))
        res['B_'].append(('B_' + g.upper(), mix(f, e, 50)))
    return res['F_'] + res['E_'] + res['B_'] + neu_gauge_colors(out, bgs)


def neu_gauge_colors(out, bgs):
    """cache 将过期胶囊的 F_NEU / E_NEU（返回 [(键, RGB)]）：都沿用 P_NEU 自己的色调（多为偏冷的灰），只差明度。
    不取 R = G = B 的纯灰：旁边的胶囊都偏冷，纯灰衬着黄字会显得发棕。

    F：明度与 P_NEU 相同（相对亮度相同，T_DIM 的余量不变）；文字不达标时往好读的一侧退，再往另一侧试。
    E：比 F 往文字更好读的一侧再偏 GAUGE_FE_AIM（追不到再退到 GAUGE_FE_DE）个 L*，与每个终端背景 ΔE ≥ GAUGE_BG_DE，
       文字达标；那一侧不行再试另一侧。先要求 E 夹在终端背景与 F 之间（E 比背景还暗像个洞，F 比 E 更近背景则
       看不出哪边是满的），无解再放开。
    以上都无解（终端背景贴着 P_NEU；近白 / 近黑底上 tokyo-glass 的文字余量很小）时放开范围：
    在全部明度里取离 P_NEU 最近的可用 E，再取与它 ΔE 刚过线的 F。"""
    kv = dict(out)
    texts = [(kv[k], floor) for k, floor in NEU_TEXTS]
    Lp, a, b = lab(kv['P_NEU'])
    sgn = -1 if lab(kv['T_NEU'])[0] > Lp else 1
    bgL = [lab(c)[0] for c in bgs]

    def shade(L):                                             # P_NEU 的色调，明度 L*
        return lab2rgb(L, a, b)

    def readable(c):
        return all(contrast(t, c) >= floor for t, floor in texts)

    def usable(c):
        return readable(c) and all(math.dist(lab(c), lab(x)) >= GAUGE_BG_DE for x in bgs)

    def stacked(f, e):                                        # 终端背景 → E → F 依次远离
        return all((lab(e)[0] - x) * (Lp - x) > 0 and abs(lab(f)[0] - x) > abs(lab(e)[0] - x) for x in bgL)

    def near():
        for ordered in (True, False):
            for target in (GAUGE_FE_AIM, GAUGE_FE_DE):
                for k in (0, 0.5, 1, 2, 3, 4, 6, 8, -0.5, -1, -2, -3, -4, -6, -8, -10, -12):   # 负数 = 往另一侧
                    f = shade(Lp + sgn * k)
                    if not readable(f):
                        continue
                    for s in (sgn, -sgn):                     # E 先试更好读的一侧
                        for d in range(target, target + 3):   # 取整后 ΔE 可能略小于 d，放宽两档
                            e = shade(lab(f)[0] + s * d)
                            if usable(e) and math.dist(lab(f), lab(e)) >= target and (not ordered or stacked(f, e)):
                                return f, e

    def anywhere():
        shades = [shade(L) for L in range(0, 101)]
        pool_e = sorted((c for c in shades if usable(c)), key=lambda c: abs(lab(c)[0] - Lp))
        pool_f = [c for c in shades if readable(c)]
        for target in (GAUGE_FE_AIM, GAUGE_FE_DE):
            for e in pool_e:
                cs = [c for c in pool_f if math.dist(lab(c), lab(e)) >= target]
                if cs:
                    return min(cs, key=lambda c: math.dist(lab(c), lab(e))), e

    f, e = near() or anywhere() or (kv['P_NEU'], kv['P_NEU'])   # 真的无解：由放法搜索判不达标
    return [('F_NEU', f), ('E_NEU', e)]


def _gauge_worst(out, bgs):
    """液位胶囊的 ΔE 余量（<0 即不达标）：F 与 E、E 与每个终端背景；没有 F_ 键（gauge=off）时为 0。"""
    kv = dict(out)
    worst = None
    for g in GAUGE_GROUPS + ('neu',):
        f, e = kv.get('F_' + g.upper()), kv.get('E_' + g.upper())
        if f is None or e is None:
            continue
        m = min([math.dist(lab(f), lab(e)) - GAUGE_FE_DE] + [math.dist(lab(e), lab(b)) - GAUGE_BG_DE for b in bgs])
        if g == 'neu':           # cache 胶囊：文字只有 T_WARN（_style_worst 不看这两个键）
            m = min([m] + [contrast(kv[k], c) - floor for k, floor in NEU_TEXTS for c in (f, e)])
        worst = m if worst is None else min(worst, m)
    return 0 if worst is None else worst


def iterm_profile():
    """返回当前 iTerm profile 的 (背景色, ANSI 1–6, 前景色)；不可得时返回 None。"""
    path = os.path.expanduser('~/Library/Preferences/com.googlecode.iterm2.plist')
    in_iterm = os.environ.get('TERM_PROGRAM') == 'iTerm.app' or os.environ.get('LC_TERMINAL') == 'iTerm2'
    if not in_iterm or not os.path.isfile(path):
        return None
    with open(path, 'rb') as f:
        d = plistlib.load(f)
    books = d.get('New Bookmarks') or []
    name = os.environ.get('ITERM_PROFILE')
    prof = next((b for b in books if name and b.get('Name') == name), None)
    prof = prof or next((b for b in books if b.get('Guid') == d.get('Default Bookmark Guid')), None)
    if not prof:
        return None
    suffix = ''
    if prof.get('Use Separate Colors for Light and Dark Mode'):
        dark = subprocess.run(['defaults', 'read', '-g', 'AppleInterfaceStyle'],
                              capture_output=True, text=True, timeout=2).stdout.strip() == 'Dark'
        suffix = ' (Dark)' if dark else ' (Light)'

    def col(key):
        v = prof.get(key + suffix) or prof.get(key)
        return [max(0, min(255, round(v[k] * 255)))
                for k in ('Red Component', 'Green Component', 'Blue Component')]

    return col('Background Color'), [col(f'Ansi {i} Color') for i in range(1, 7)], col('Foreground Color')


# ── tokyo-glass Token（Tokyo Night 调色板为色相与色温来源，明暗相对终端背景计算）──
TG = dict(fg='#c0caf5', fg_muted='#8992b3', fg_faint='#737aa2', slate='#565f89',
          blue='#7aa2f7', cyan='#7dcfff', purple='#bb9af7', amber='#e0af68', red='#f7768e')
# 胶囊：(相对背景的明度增量, 彩度, 色相)。一级（模型 / ctx / 额度）略亮且带一点冷色相，
# 二级（项目 / 费用）、三级（统计）更贴近背景、几乎无色——「玻璃」靠贴近背景的轻微色差，
# 不靠大面积填色；告警胶囊（cache / claude）同二级，语义只由文字表达。
TG_PILLS = {'model': (10, 9, 'blue'), 'ctx': (10, 8, 'cyan'), 'q5': (10, 9, 'purple'),
            'q7': (8, 8, 'purple'), 'git': (6, 5, 'slate'), 'usd': (6, 5, 'slate'),
            'tail': (5, 4, 'slate'), 'neu': (6, 5, 'slate')}
TG_MIN_DE = 6        # 胶囊与终端背景（profile 背景与主题标准背景两者）的最小 ΔE：贴近但可辨
# 文字对比度分级：一级 / 二级 / 三级
TG_C1, TG_C2, TG_C3 = 7.0, 5.5, 4.5
TG_CM = 5.5          # 模型名：一级信息，但用色相而非亮度突出


def style_palette(bg, neu, t, name, style, pc, pill, dark=None, gauge=True):
    """按基础表面色 pill 生成非 tokyo-glass 风格的色板（P_/T_/L_ 键）。

    dark=None 沿用原判据：pastel 用墨色字对最暗胶囊，其余用终端前景色（浅字）对最亮胶囊。
    True / False 只在候选放法里用，按胶囊实际明暗定文字极性：中灰死区里默认的「浅字」
    判据会把文字送到端点仍不达标——此时该对最暗的那块胶囊校正（同 _glass 的 light_text）。
    """
    light = style.get('light', False)
    surf_L = lab(pill)[0]

    def hue_src(h):
        return pill if h is None else rgb(HUES[h]) if h in HUES else rgb(t[h])

    pills = {}
    for g in GROUPS:
        h, dl, c = style['groups'][g]
        c = pc if c is None else c
        L = dl if light else surf_L + dl
        pills[g] = pill if (c == 0 and not light and dl == 0) else lch(L, c, hue_src(h))
    out = [('P_NEU', pills['model'] if light else pill)]
    out += [('P_' + g.upper(), pills[g]) for g in GROUPS]

    # 文字对「最难达标」的那块胶囊校正：暗底浅字对最亮的、浅底墨字对最暗的，保证每块都达标
    if dark == 'auto':
        dark = min(contrast(WHITE, p) for p in pills.values()) < \
            min(contrast(INK, p) for p in pills.values())
    ref = (min if light or dark else max)(
        list(pills.values()) + [pill if not light else pills['model']], key=lum)
    ink = INK if light else neu
    accent = 65 if light else ACCENT_MIX
    out.append(('T_NEU', legible(ink, ref, PRI_CONTRAST)))
    out.append(('T_DIR', legible(mix(rgb(t['dir']), ink, accent), ref, MIN_CONTRAST)))
    out.append(('T_GIT', legible(mix(rgb(t['git']), ink, accent), ref, MIN_CONTRAST)))
    out.append(('T_SEC', legible(mix(ink, ref, SEC_MIX), ref, MIN_CONTRAST)))
    if light:
        warn, bad = legible(rgb('#8a6d00'), ref, MIN_CONTRAST), legible(rgb('#c0262d'), ref, MIN_CONTRAST)
    else:
        warn, bad = legible(rgb(t['warn']), ref, MIN_CONTRAST), legible(rgb(t['bad']), ref, MIN_CONTRAST)
    cap = LABEL_CHROMA * min(chroma(warn), chroma(bad))
    for key, g in (('L_CTX', 'ctx'), ('L_QUOTA', 'q5'), ('L_Q7', 'q7'), ('L_USD', 'usd')):
        src = hue_src(style['groups'][g][0]) if style['label'] == 'pill' else rgb(t['q5' if g == 'q7' else g])
        share = 65 if light else LABEL_MIX
        lab_c = legible(mix(src, ink, share), ref, MIN_CONTRAST)
        while chroma(lab_c) > cap and share > 10:
            share -= 5
            lab_c = legible(mix(src, ink, share), ref, MIN_CONTRAST)
        out.append((key, lab_c))
    out.append(('T_WARN', warn))
    out.append(('T_BAD', bad))
    out.append(('T_MUTED', legible(rgb(t['muted']) if not light else mix(rgb(t['muted']), INK, 40),
                                   ref, MIN_CONTRAST)))
    out.append(('T_DIM', legible(rgb(t['dim']), ref, DIM_CONTRAST)))
    if gauge:     # 文字色已定：液位的 F_ / E_ / B_ 照着它取，不反过来动文字
        out += gauge_colors(out, pills, {g: hue_src(style['groups'][g][0]) for g in GAUGE_GROUPS},
                            [bg, rgb(t['bg'])])
    return out


def _style_worst(out):
    """T_/L_ 相对全部胶囊（P_ 与液位的 F_ / E_ / B_）的最差余量（<0 即不达标）；T_DIM 只需可辨。"""
    pills = [c for k, c in out if k[:2] in ('P_', 'F_', 'E_', 'B_') and k not in NEU_KEYS]
    return min(contrast(c, p) - (DIM_CONTRAST if k == 'T_DIM' else MIN_CONTRAST)
               for k, c in out if k[:2] in ('T_', 'L_') for p in pills)


def style_tokens(bg, neu, t, name, style, pc, gauge=True):
    """非 tokyo-glass 风格的完整色板（含 T_MODEL / T_TER / T_CRIT 与 W_ACC）。

    默认放法：基础表面色向常态字色提亮（每档 3%，最多到 42%），直到与两种背景的 ΔE 都
    达标。默认放法排第一，原本达标的组合逐字节不变。中灰背景（L*≈36–40）上胶囊会被提进
    L*≈50 的死区——白字与墨字都够不到 4.5，legible 退到端点仍差一点：此时依次换其它提亮
    档位、再换到背景另一侧，取第一个全部 T_/L_ 达标的放法。删掉这段搜索，最坏的组合上
    14 个 T_/L_ 键同时低于 4.5（实测 onedark / nord 的 mono、glass、tint、cool、jewel）。
    """
    base, theme_bg = rgb(SURFACE[name]), rgb(t['bg'])
    pill, lift = base, 0
    backgrounds = (lab(bg), lab(theme_bg))

    def visible(p):
        surface = lab(p)
        return all(math.dist(surface, background) >= MIN_PILL_DE for background in backgrounds)

    while not visible(pill) and lift < 40:
        lift += 3
        pill = mix(neu, base, lift)
    gbgs = (bg, theme_bg)
    out = style_palette(bg, neu, t, name, style, pc, pill, gauge=gauge)
    if _style_worst(out) < 0 or _gauge_worst(out, gbgs) < 0 or (not style.get('light') and not visible(pill)):
        other = INK if lum(neu) > lum(base) else WHITE   # 与默认提亮相反的一侧
        cands = [mix(neu, base, lf) for lf in range(0, 100, 3) if lf != lift]
        cands += [mix(other, base, d) for d in range(3, 100, 3)]
        # 终端前景色接近背景时，沿前景色的方向可能始终拉不开距离。最后再试另一端。
        endpoint = WHITE if other == INK else INK
        cands += [mix(endpoint, base, d) for d in range(3, 100, 3)]
        for p in cands:
            if not visible(p):
                continue          # 换放法也要保住表面色与背景的可辨距离
            cand = style_palette(bg, neu, t, name, style, pc, p, dark='auto', gauge=gauge)
            if _style_worst(cand) >= 0 and _gauge_worst(cand, gbgs) >= 0:
                out = cand
                break
    kv = dict(out)
    out += [('T_MODEL', kv['T_NEU']), ('T_TER', kv['T_SEC']), ('T_CRIT', kv['T_BAD'])]
    out.append(('W_ACC', '1'))
    return out + x256_overrides(out)


def _glass(bgs, put, flip=1, extra=0, gauge=True):
    """bgs = 可能的终端背景（profile 背景、主题标准背景；iTerm 透明度会把前者提亮成后者）。
    flip = -1 把胶囊放到背景的另一侧、extra 让胶囊再远离背景几档明度：只由 glass_tokens 在
    默认放法过不了对比度下限时才用，默认参数的输出与引入它们之前逐字节相同。"""
    # 浅色终端背景：胶囊改往暗处偏、文字对最暗的胶囊校正（此前一律往亮处偏，白底上
    # 胶囊全被截成 #ffffff、与背景 ΔE 为 0——对比度矩阵测试发现）
    # 深浅只看 profile 背景（bgs[0]）：内置五套主题的标准背景全是深色，浅色终端下它不代表
    # 实际背景，不参与验收（否则浅底被误判成深底）
    lt = is_light(bgs[0])
    if lt:
        bgs = bgs[:1]
    emitted, emit = [], put

    def put(k, c):
        emitted.append((k, c))
        emit(k, c)
    ref_bg = (min if lt else max)(bgs, key=lum)    # 暗底以更亮的为基准，胶囊不至于融进实际背景
    Lb = lab(ref_bg)[0]
    sign = (-1 if lt else 1) * flip
    pills = {}
    for g, (dl, c, h) in TG_PILLS.items():
        dl += extra
        p = lch(Lb + sign * dl, c, rgb(TG[h]))
        while min(math.dist(lab(p), lab(b)) for b in bgs) < TG_MIN_DE and dl < 20:
            dl += 1
            p = lch(Lb + sign * dl, c, rgb(TG[h]))
        pills[g] = p
    put('P_NEU', pills['neu'])
    for g in GROUPS:
        put('P_' + g.upper(), pills[g])
    # 文字极性按胶囊实际明暗定，而非按终端底色：中灰底（#808080 一类）上胶囊可能被推向
    # 比底色更暗的一侧，此时浅字对最亮胶囊只有 3.76，必须改浅字为深字
    light_text = min(contrast(WHITE, p) for p in pills.values()) >= \
        min(contrast(INK, p) for p in pills.values())
    ref = (max if light_text else min)(pills.values(), key=lum)   # 浅字对最亮的胶囊、深字对最暗的最难达标
    fg, muted = (rgb(TG['fg']), rgb(TG['fg_muted'])) if light_text else (INK, rgb('#4c5374'))
    warn = legible(rgb(TG['amber']), ref, MIN_CONTRAST)
    soft_red = legible(mix(rgb(TG['red']), muted, 70), ref, MIN_CONTRAST)
    crit = legible(rgb(TG['red']), ref, MIN_CONTRAST)              # 保住饱和度，靠纯度 + 加粗区分于柔和红
    cap = LABEL_CHROMA * min(chroma(warn), chroma(soft_red))

    def label(h, target):
        share, c = LABEL_MIX, None
        while share > 10:
            c = legible(mix(rgb(TG[h]), muted, share), ref, target)
            if chroma(c) <= cap:
                break
            share -= 5
        return c

    put('T_NEU', legible(fg, ref, TG_C1))                         # 一级主值
    put('T_MODEL', legible(mix(rgb(TG['blue']), fg, 80), ref, TG_CM))   # 冷蓝：一级信息靠色相突出，对比度取二级下限
    put('T_SEC', legible(muted, ref, TG_C2))                      # 二级
    put('T_TER', legible(rgb(TG['fg_faint']), ref, TG_C3))       # 三级
    put('T_DIR', legible(mix(rgb(TG['blue']), muted, 30), ref, TG_C2))
    put('T_GIT', legible(mix(rgb(TG['purple']), muted, 30), ref, TG_C2))
    put('L_CTX', label('cyan', TG_C2))
    put('L_QUOTA', label('purple', TG_C2))
    put('L_Q7', label('purple', TG_C2))
    put('L_USD', legible(mix(rgb(TG['fg']), muted, 50), ref, TG_C2))   # 费用：二级，不着色
    put('T_WARN', warn)
    put('T_BAD', soft_red)
    put('T_CRIT', crit)
    put('T_MUTED', legible(rgb(TG['slate']), ref, TG_C3))
    put('T_DIM', legible(rgb(TG['slate']), ref, DIM_CONTRAST))
    if gauge:     # 胶囊本来就贴着背景：E 不再往背景偏（≈ P），F 往远离背景的方向提
        for k, c in gauge_colors(emitted, pills, {g: rgb(TG[TG_PILLS[g][2]]) for g in GAUGE_GROUPS}, bgs,
                                 e_shift=0, f_up=GAUGE_TG_UP, away=sign):
            put(k, c)
    return ['W_ACC=22']


def glass_tokens(bgs, put, gauge=True):
    """生成 tokyo-glass 色板；先按默认放法，过不了文字对比度下限才换放法。
    胶囊明度 = 背景 L* ± 5–10：背景 L* 约 40–62 时这段会跨进 L* 50–52 的死区——白字与墨字
    都够不到 4.5，任何单一文字色都无解（旧实现只能退到端点，最差 3.56）。此时把胶囊换到
    背景的另一侧（远离 50 的一边），仍不行再逐档拉远；每一档只试两侧，共 12 档，必然终止。
    已达标的背景第一个候选就通过，输出与此前逐字节相同。"""
    best = None
    gbgs = bgs[:1] if is_light(bgs[0]) else bgs          # 与 _glass 里实际验收的背景一致
    for extra, flip in ((e, f) for e in range(12) for f in (1, -1)):
        out = []
        tail = _glass(bgs, lambda k, c: out.append((k, c)), flip, extra, gauge)
        worst = min(_style_worst(out), _gauge_worst(out, gbgs))
        if best is None or worst > best[0]:
            best = (worst, out, tail)
        if worst >= 0:
            break
    for k, c in best[1]:
        put(k, c)
    for k, v in x256_overrides(best[1]):
        put(k, v)
    return best[2]


def main():
    want, out = sys.argv[1], sys.argv[2]
    try:
        pc = max(0, min(40, int(sys.argv[3]))) if len(sys.argv) > 3 else PILL_CHROMA
    except ValueError:
        pc = PILL_CHROMA
    ps = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] in STYLES else PILL_STYLE
    ver = sys.argv[5] if len(sys.argv) > 5 else '0'
    gauge = not (len(sys.argv) > 6 and sys.argv[6] == 'off')
    try:
        term = iterm_profile() if want == 'auto' else None
    except Exception:                             # plist 缺键 / 损坏 → 回落 tokyonight（文档 1）
        term = None
    if want in THEMES:
        name = want
    elif term:
        name = min(THEMES, key=lambda t: sum(math.dist(lab(rgb(a)), lab(b))
                                             for a, b in zip(THEMES[t]['ansi'], term[1])))
    else:
        name = 'tokyonight'
    t = THEMES[name]
    bg = term[0] if term else rgb(t['bg'])

    style = STYLES[ps]
    lines = [f'THEME={want}/{pc}/{ps}/{"on" if gauge else "off"}/v{ver}', f'NAME={name}']

    def put(k, c):
        vals = c if isinstance(c, (list, tuple)) else [c]
        lines.append(f'{k}=' + ';'.join(map(str, vals)))
    if style.get('tokens'):
        lines += glass_tokens([bg, rgb(t['bg'])], put, gauge)
        return write(out, lines)
    neu = term[2] if term else rgb(t['model'])        # 常态字 = 终端前景色
    for k, c in style_tokens(bg, neu, t, name, style, pc, gauge):
        put(k, c)
    write(out, lines)


def write(out, lines):
    """原子写；mkstemp 保证临时文件 0600 且不会跟随预置的符号链接。"""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(out) or '.',
                                   prefix='.' + os.path.basename(out) + '.', text=True)
        # 按字节写，不随 locale 变（12-10）：内容除首行回显的 argv[1] 外都是 ASCII；os.fsencode 是
        # argv 解码的逆运算，首行就是调用方传进来、之后拿去比对的那几个字节
        with os.fdopen(fd, 'wb') as f:
            f.write(os.fsencode('\n'.join(lines) + '\n'))
        os.replace(tmp, out)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit(1)
