#!/usr/bin/env python3
"""cc-pills token / 节奏 / 中转站账本助手（由 statusline-command.sh 的 --refresh 后台模式调用）。

用法：statusline-tokens.py <transcript_path> <session_id> [key=value ...]
      statusline-tokens.py --provider-state <cc-switch.db>   诊断探针，见 provider_probe
  cost=<美元>            stdin cost.total_cost_usd（订阅模式的等价价值；中转站无账本时的回落）
  pid=<提问 ID>          stdin prompt_id（只收 [A-Za-z0-9_-]{1,64}，否则按没有；本轮花费的切换依据，见 2）
  q5=<已用%>,<resets_at>  5 小时额度（rate_limits.five_hour）；本会话的 5h 窗口已过期时传 q5=expired（见 7）
  q7=<已用%>,<resets_at>  7 天额度（rate_limits.seven_day）
  sp=<已用%>,<resets_at>,<period>  网关花费限额（rate_limits.spend_limit；period = daily|weekly|monthly）
  local=<计价键>         中转站默认按 Transcript 计价，prices 为自定义价，budget 为本地日预算
  relay=<cc-switch.db>   显式回退：读 CC Switch 账本（见 4）
  th=<WARN_AT>,<BAD_AT>  告警阈值（与 bash 侧同源）
  fmt=<版本>             输出格式版本，原样写进首行（版本号只在 bash 侧 TOK_V 一处维护）
环境变量 CLAUDE_SL_TMP：会话状态文件的目录（默认 ${TMPDIR:-/tmp}/claude-sl-<uid>；
预览与测试用它隔离）

设计原因与沿革见 docs/DECISIONS.md。产出 stdin JSON 直接给不了的指标：

  1. session 累计 总输入/输出 tokens：主 transcript + <sid>/subagents/*.jsonl +
     <sid>/subagents/workflows/*/*.jsonl（与 CC Switch 的会话归属一致，subagent 计入）；
     总输入 = input + cache 读 + cache 写。
  2. 本轮花费 turn（12-16，取代 $/h）：从用户发出当前提问起累计的花费 = 当前会话金额 − 本轮起点金额。
     起点按 pid（stdin 的 prompt_id）切换：见到新的 prompt_id，起点取「上次见到的金额」（见 turn_update 的规则：
     金额回落、历史补记 / 调价平移起点，口径变了丢记录，本轮新增的未定价 / 不确定消息隐藏）。状态存在断点的可选键
     st['turn']，读不出按没有，不升 STATE_V。订阅用 stdin 费用（口径 stdin），中转站用账本 / 本地计价的会话金额。
     缓存里随 turn 写出 turnid：换提问后、下一次刷新前，渲染侧发现它与 stdin 的 prompt_id 不符就不显示。
  3. 主对话 compact 次数（主 transcript 的 system/compact_boundary 且非 sidechain）。
  4. 默认对本会话去重用量按模型逐笔估价，本地自然日合计跨项目按消息 ID 去重。
     内置价：Claude（2026-12-14 核对）与 DeepSeek 官方价（2026-12-16 核对，UTC 工作日高峰 / 平时分价，
     见 DEEPSEEK_PRICES）。本地今日只合计与当前会话同类别（Claude / 第三方）的消息，类别取主日志里最近
     一条有真实模型名的消息，取不到则全部合计；today.json 仍存全部消息（12-16 用户裁定，docs/DECISIONS.md）。
     仅在手动回退模式，中转站会话花费 =【CC Switch 账本】+【尚未入账的尾部】。
     只读取本会话 Claude 账单。先按 session:<message.id> 匹配，再将成功代理请求与
     四种 token 相同且时间相差不超过 10 分钟的消息按时间顺序一对一匹配。
     缺少会话归属的候选不抵扣，标 ?。每轮重放最近 30 天的候选，允许迟到账单和删除。
     未入账尾部用 Decimal 按价格表自算（1h 写入按 5m 价格 ×1.6）。与上游用量页可有差异。
     今日分三个口径（2026-10-29 与 CC Switch 4.0.21 check_provider_limits 对齐）：
       global = 本地零点以来全部 Claude 明细（含无头会话）+ 当日汇总 + 本会话尾部；Codex 不计。
                没有日限额或网关周/月限额覆盖供应商日限额时，today 项显示它。
       cur    = 当前供应商可归属 = provider_id=当前供应商 的 proxy 明细 + 当日 rollup。
                有日限额时，日限额项与「out」用它做分子（上游同口径）。
       unattr = global - cur = 其它供应商 + provider_id='_session' 的会话日志 + 尾部。
     '_session' 是 CC Switch 给会话日志的哨兵（session_usage.rs），无法可靠归属供应商；
     上游的日限额检查同样不把它算进任何供应商。没有 / 多个 is_current 或限额值无效时
     隐藏日限额项与预测——未知不能当 0。供应商切换时 day 追踪器按 provider_id 重置。
     本轮花费的记录按口径（账本 / stdin / 本地计价键）分 ep；中转站模式下没追平或读库失败时不再改喂
     stdin 费用——两种口径的金额不能相减，口径一变就丢记录、等下一次提问。
  5. 额度节奏（5h / 7d / 中转站日限额 / 网关花费限额）：速率取「窗口均速 = 已用 ÷ 窗口已过
     时长」与「近期速率 = 已用量的 EWMA 斜率」中的较大者（偏保守），得预计用完倒计时
     eta = 剩余额度 ÷ 速率；eta 超过距重置时长 left（重置前用不完）时视为没有 eta。
     分级「现状定色、预测只提醒」：
       bad  = eta < URGENT[窗口]（很快就要用完）：百分比与 out 都红
       high = 已用 ≥ th[1]：百分比红，out（若有）仍黄——out 按紧迫度单独定色
       warn = eta ≤ left（按节奏会在重置前用完，仅提醒）：只有 out 黄
     两种速率都不可得时只按已用 ≥ th[1] 判 high。已用 ≥ 100%（用尽）一律判 bad、
     用完倒计时写「用尽」。
     中转站日限额的窗口均速 = 当前供应商可归属今日 ÷ 自零点以来时长；网关日限额仍用
     网关上报的百分比。日限额的速率只看自己的追踪器（会话费用可能来自其它供应商 / '_session'）。
     例外：5h 另有一套更保守的规则（12-16，见 q5_pace）：已用 < 20% 不预测；近期速率可信（最近两个半衰期内正增量 ≥ 3 次、
     跨度 ≥ 60 秒、单次贡献 ≤ 90%、rate() 有值）才用，且只外推 45 分钟、之后按窗口均速（分母至少 1800 秒）；不可信只用窗口均速；
     预计用完不比重置早 30 分钟以上的不报（12-17）；不输出 risk（「偏快」）。5h 追踪器由各会话共享（见 7）。
     例外：7d 只用窗口均速，且窗口过满 1 天才外推——周窗口有昼夜节律，开窗头几小时按
     24h 连续外推一整周会系统性高估（实测：开窗 6.9h 用 30% 即被判「16 小时后用完」）。

  6. 会话级缓存命中率 = cache 读 ÷（input + cache 读 + cache 写），由 1 的累计量算出。
     缺少输入侧计数的消息不超过全部消息的 HIT_GAP（5%）时，只用上报完整的消息计算，
     并输出 hitpart=1（主栏加 ~）。缺得更多、或缺口消息没有 ID 而无法剔除时，比例未知：主栏
     回退到 stdin 的 prompt_cache.hit_ratio 并标「进程」；两者皆未知时隐藏。

  7. 额度账号级共享（12-16）：5h / 7d 额度是账号级的，但每个会话只在自己收到 API 响应时才拿到新读数。
     本会话的 raw 先与共享文件 claude-sl-quota-<7d 重置时刻>.cache 合并（quota_effective，持 flock；规则见其文档与
     docs/DECISIONS.md），追踪器与 forecast / window_pace 一律用合并后的有效值与有效重置时刻。没有合法的未过期
     7d 重置时刻、拿不到锁、读写失败时静默用 raw。输出另带本轮见到的 raw（q5raw / q7raw，原文「已用,重置时刻」），
     渲染侧据此判断 stdin 是否比缓存新。断点里的可选键 qraw 记着本会话上一次见到的 raw。
     共享文件的第二行（可选，JSON）存 5h 追踪器：quota_effective 持锁时读它、用有效值 track、写回并复制进 st['trk']['q5']，
     各会话的近期速率因此一致。第一行格式不变；第二行坏了（形状 / 数值 / 长度）按没有。

输出：首行 TOK=<fmt>，使用摘要文件名时第二行为 sid=<完整会话 ID>，其后每行一个 FIELDS 指标；拿不到的指标整行不写（不用占位符）。
bash 侧按键名取值、不认识的键忽略，所以新增指标只是多一行；首行与它的 TOK_V 不符（别的
版本写的缓存）则整份不读。各键：
  in / out 总输入、输出    turn 本轮花费（十进制，写法同 rcost）    turnat 它最近一次上涨的时刻    turnid 它属于哪一问（prompt_id）
  comp compact 次数    hit 命中率%（一位小数）    msgs 消息数
  hit0 命中率%（整数，紧凑写法用）    hitpart=1 命中率只含上报完整的消息
  q5lv q5out / q7lv q7out / dlv dout / splv spout   5h、7d、中转站日限额、网关花费限额的等级与用完倒计时
  rcost 中转站会话花费    runpriced 未计价消息数    rtoday 中转站今日    rlimit 日限额
  rsource 计价来源与配置指纹    rpartial 当日不完整（day）、会话完全缺价（unknown）或两者（both）
  rend 本地计价当日结束时刻（epoch）    ralert 本地预算告警（possible / reached）
  rest 会话费用口径（estimate / ledger / mixed）    rgest 今日合计口径（estimate / ledger）
  rstate 本地计价状态（pending 计算中 / incomplete 今日不全 / error 计价异常）
  q5reset / q7reset 重置时刻（有效值：用了共享的 5h 窗口时是共享的）    spwindow 网关重置时刻/周期    rdate 今日费用所属的本地日期
  q5raw / q7raw 本会话本轮 stdin 的原始读数「已用,重置时刻」
末行另有 tp=<主 transcript 路径>：只给诊断工具判断陈旧缓存的会话是否还活跃，不在 FIELDS 里，渲染侧不认。
（等级 ∈ ok / warn / high / bad，见 5）。transcript 未追平或任何异常时输出空——bash 侧
保留旧缓存（其约束 10），表现为数字停在上一次的值；超过 TOK_STALE 秒后由 bash 侧丢弃
派生项、只保留 stdin 的额度百分比。

⚠️ 估算值声明：这是客户端估算，不是账单权威值。

工程约束（修改时必须保留）：
  1. 本脚本跑在后台刷新进程里，不阻塞渲染，但仍可能被 abort 波及杀死——按 MAX_CHUNK 分片
     解析、每片之后原子落盘（mkstemp + os.replace，0600，断点在状态文件），被杀
     只丢一片进度、绝不污染状态；读取、解析及保存分片的 TIME_BUDGET 跨文件共用。
     缓存校验与归并不计入扫描预算，否则每次重验证都可能耗尽新文件的预算。游标没前进不落盘：给每个
     已追平的文件都写一遍会把预算耗光，subagent 一多就永远追不平、永远不出数。
  2. 追平全部文件尾之前不输出：宁缺勿假，不显示爬升中的半截数字。
  3. 绝不向 stdout 输出错误信息；任何异常静默吞掉。
  4. 同一 API 响应会以多行重复出现（每内容块一行），后写的行会修正 usage（首行可为全 0
     占位）。去重按 message.id（CC Switch session_usage.rs:831 同规则）：新行有 stop_reason
     而旧行没有 → 替换；两者同有或同无 → 取 output 更大者；同优先级、其余用量相同时
     允许补全缺失用量和计价信息。按差值修正总量，热队列之外的消息保留在 history 中，
     两层索引共享身份，支持跨文件、跨刷新和延迟修正。
  5. 状态版本只认文件自身的 v：EMPTY 自带 v，先 update 再判版本恒为真。
  6. 每个文件记录设备号、inode、分块及游标前 FP_BYTES 字节的 CRC32；文件被替换、变短或指纹改变时，
     整体重扫。已记账的文件消失（subagent 目录被清理）同样整体重扫，总量只算还在的文件。
  7. 只读打开 CC Switch 数据库（mode=ro），且只在中转站模式下访问。
  8. 预筛子串只用来跳过不相干的行：含 "compact_boundary" 的行先确认真是 compact 行才跳过，
     否则照常累计 usage（tool_use 的 input 里出现这个词很常见）。
  9. 状态文件按不可信磁盘数据对待：用 O_NOFOLLOW 打开并校验 st_uid 属于本人，不符就当
     没有旧状态从头算——对应 bash 侧 cache_ok 的 ! -L / -O 两项；只读取普通文件，非阻塞打开以免 FIFO 卡住刷新进程。
 10. 输出固定 UTF-8、全部行拼好后一次写出（emit），不随 locale / PYTHONIOENCODING 变：逐行 print 时
     「用尽」或非 ASCII 的 sid / 路径在 Latin-1 的 stdout 上中途抛 UnicodeEncodeError（被约束 3 吞掉），
     已缓冲的前几行照常刷出，bash 侧就拿半截输出覆盖了完整的旧缓存（12-10）。
"""
from collections import OrderedDict, defaultdict, deque, namedtuple
from functools import lru_cache
from itertools import chain
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP, localcontext
import glob
import hashlib
from pathlib import Path
import runpy
import json
import math
import os
import re
import stat
import sys
import time
import zlib

try:
    import fcntl
except ImportError:  # 没有 flock 的平台：不共享额度，其余照常
    fcntl = None
try:
    import sqlite3
except ImportError:  # 精简 Python 仍可按本地 Transcript 计价
    sqlite3 = None

MAX_CHUNK = 32 * 1024 * 1024  # 每片解析字节数（每片之后落盘一次）
TIME_BUDGET = 1.0             # 单次调用推进各日志分片的时间预算（秒）
PEND_KEEP = 4096              # 去重 pending 映射的 FIFO 上限（见约束 4；全部文件共用一个映射）
# token 数上界：单个值 < 2**53（真实用量远低于此，也在 sqlite 64 位整数与浮点精确整数范围内）；
# 累计量 < 2**100（单值上界 × 远超任何 transcript 的行数）。没有上界时一个 10^400 的合法 JSON 整数
# 会让 fmt 的除法抛 OverflowError，而游标与状态已落盘、valid_state 又认它：该会话永久不出数
TOK_MAX = 2 ** 53
SUM_MAX = 2 ** 100
MODEL_MAX = 1024              # 限制查价候选展开和 SQLite LIKE 模式的长度，超长模型记为未计价。
FP_BYTES = 64                 # 尾部指纹字节数（约束 6）
STATE_V = 15                  # 记录来源摘要，按首个有效事件归属日期
PROXY_DEDUP_WINDOW = 600      # 与 CC Switch SESSION_PROXY_DEDUP_WINDOW_SECONDS 一致
TAIL_AGE = 30 * 86400         # 仅约束自算尾部。已入账的明细照常计入。

# 各追踪器：(EWMA 半衰期秒, 预热秒)
TRACK = {'q5': (900, 300), 'day': (600, 120), 'sp': (900, 300)}
# 额度窗口：(窗口秒数, 窗口均速至少需已过的秒数, 是否并用近期速率)
WINDOW = {'q5': (18000, 1800, True), 'q7': (604800, 86400, False)}
# 网关花费限额按 period 取窗口（月按 UTC 自然月）；日限额并用近期速率，周 / 月同 7d 只用窗口均速
SP_WINDOW = {'daily': (86400, 1800, True), 'weekly': (604800, 86400, False),
             'monthly': (None, 86400, False)}
# 5h 预测（12-16）：已用低于此（%）不预测；近期速率可信需 Q5_STEPS 次正增量、跨度 ≥ Q5_SPAN 秒；
# 近期速率只外推 Q5_HORIZON 秒（45 分钟），之后按窗口均速（分母至少 Q5_AVG_MIN 秒）
Q5_MIN_USED = 20
Q5_STEPS = 3
Q5_SPAN = 60
Q5_HORIZON = 2700
Q5_AVG_MIN = 1800
# 预计用完的时刻至少早于重置这么多秒才报（12-17）：贴着重置的差距小于预测误差
Q5_MARGIN = 1800
# 预计用完倒计时短于此值即判 bad（「很快用完」）
URGENT = {'q5': 1800, 'q7': 21600, 'day': 3600, 'sp': 3600}
EXHAUSTED = '用尽'            # 已用 ≥ 100% 时的「用完倒计时」段
# 与 bash 侧同源：显式 CLAUDE_SL_TMP，否则每用户私有目录（不再默认写共享 /tmp）
TMP = os.environ.get('CLAUDE_SL_TMP') or os.path.join(
    os.environ.get('TMPDIR') or '/tmp', f'claude-sl-{os.getuid()}')
HIT_GAP = 20                  # 缺输入侧计数的消息不超过 1/20（5%）时，命中率照常给出并标为部分
RESET_DROP = 0.5              # 追踪值回落超过一半才视为重置；小幅回落（重启后费用重算）只更新基准

EMPTY = {'v': STATE_V, 'files': {}, 'in': 0, 'out': 0, 'cw': 0, 'cr': 0,
         'unknown_reads': 0, 'comp': 0, 'pend': [], 'trk': {}, 'unl': {}, 'matched': {}, 'anonymous': 0,
         'anonymous_ts': [], 'history': {}, 'missing': {}, 'zero_meta': {}, 'origins': {}}
KEYS = ('in', 'out', 'cw', 'cr', 'unknown_reads')
NO_READ, NO_INPUT, NO_WRITE, NO_OUTPUT, NO_HOUR = (1 << i for i in range(5))
COUNTER_BITS = (NO_INPUT, NO_OUTPUT, NO_WRITE, NO_READ)  # 与 KEYS 前四项同序
INPUT_BITS = NO_INPUT | NO_WRITE | NO_READ
USAGE_BITS = INPUT_BITS | NO_OUTPUT
ALL_BITS = USAGE_BITS | NO_HOUR
# st['unl'][message.id] 的列（状态文件里按位置存，改顺序要升 STATE_V）
U_MODEL, U_IN, U_OUT, U_CR, U_CW, U_CW1, U_TS, U_INCOMPLETE = range(8)
# 状态文件的临时名：落在 .claude-sl-* 下，被杀进程的遗留由主栏每日清理收走
TMP_PREFIX = '.claude-sl-state.'
# 输出的键（各自一行「键=值」）；bash 侧的 TOK_MAP 要认全这些键，由 tests/test_tokens.py 的契约测试守护
FIELDS = ('in', 'out', 'turn', 'comp', 'q5lv', 'q5out', 'q7lv', 'q7out', 'dlv', 'dout',
          'rcost', 'runpriced', 'rtoday', 'rlimit', 'hit', 'splv', 'spout', 'msgs', 'hit0',
          'q5reset', 'q7reset', 'spwindow', 'rdate', 'rglobal', 'runcertain', 'q5eta', 'q7eta', 'deta', 'speta',
          'rsource', 'rpartial', 'rend', 'ralert', 'rest', 'rgest', 'rstate', 'hitpart', 'q5raw', 'q7raw', 'turnat',
          'turnid')


def fmt(n):
    """整数 token 按显示精度四舍五入，沿用面板的单位进位边界。"""
    if n >= 999_950_000_000:  # 与主栏 hfmt 一致，舍入到 1000B 时省略该字段。
        return '-'
    if n >= 999_450_000:
        scale, unit = 100_000_000, 'B'
    elif n >= 99_950_000:
        return f'{(n + 500_000) // 1_000_000}M'
    elif n >= 999_500:
        scale, unit = 100_000, 'M'
    elif n >= 1000:
        return f'{(n + 500) // 1000}k'
    else:
        return str(n)
    whole, tenth = divmod((n + scale // 2) // scale, 10)
    return f'{whole}.{tenth}{unit}' if tenth else f'{whole}{unit}'


def ledger_amount(value):
    """缓存保留账本金额的有效小数，显示到分时才舍入。兼容旧缓存的四位小数写法。"""
    amount = Decimal(str(value))
    if amount.adjusted() < -60:
        return '0.0000'
    whole, _, fraction = format(amount, 'f').partition('.')
    return whole + '.' + fraction.rstrip('0').ljust(4, '0')


def argv_text(s):
    """会话 ID 与回显的 transcript 路径：按 argv 的解码方式逆回原字节，再当 UTF-8 读回，emit 写出的
    就是调用方传进来的那几个字节——bash 侧按字节比对 sid。Linux 的非 UTF-8 locale 下 argv 按 locale
    解码，直接按 UTF-8 写出会是另一串字节。"""
    return os.fsencode(s).decode('utf-8', 'surrogateescape')


def emit(lines):
    """约束 10：先拼好、编码完，再一次写到 stdout 的字节层——中途任何异常都不会留下半截。
    surrogateescape 把 argv 里不合法的 UTF-8 字节原样写回。"""
    text = ''.join(l + '\n' for l in lines)
    raw = getattr(sys.stdout, 'buffer', None)
    if raw is None:                            # stdout 被换成纯文本对象（没有字节层）
        sys.stdout.write(text)
    else:
        raw.write(text.encode('utf-8', 'surrogateescape'))


def session_key(sid):
    """与渲染器的 session_key 共用命名协议；账本查询继续使用原始 sid。"""
    if re.fullmatch(r'[a-z0-9-]{1,180}', sid):
        return sid
    data = sid.encode('utf-8')
    if len(data) <= 89:
        return '_x' + data.hex()
    digest = 0xcbf29ce484222325
    for byte in data:
        digest = ((digest ^ byte) * 0x100000001b3) & 0xffffffffffffffff
    return f'_h{digest:016x}-{len(data)}'


def transcript_files(path):
    """主 transcript + 同会话 subagent / workflow transcript（CC Switch 同口径）。"""
    raw = path[:-6] if path.endswith('.jsonl') else path
    # 入口主日志由调用方显式指定，可以是链接；按它自动枚举的会话目录不可以。
    if os.path.islink(raw):
        return [path]
    base = glob.escape(raw)                    # 路径里的 [ ] * ? 不能当通配符（如 CLAUDE_CONFIG_DIR=~/claude[1]）
    # glob 也列出断链、名为 *.jsonl 的目录、符号链接与无权读的文件：打开时一抛异常，整轮没有输出、
    # 游标也不落盘，之后每轮如此，该会话永久不出数（同约束 6 那条「每轮再死一次」）。
    # 与日统计同口径：只收本人拥有的普通文件，不跟随符号链接（包括 subagents / workflows 目录链接）。
    def usable(p):
        try:
            info = os.lstat(p)
        except OSError:
            return False
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and os.access(p, os.R_OK))
    subs = []
    sub_dir = os.path.join(raw, 'subagents')
    if os.path.isdir(sub_dir) and not os.path.islink(sub_dir):
        subs += glob.glob(os.path.join(base, 'subagents', '*.jsonl'))
        wf_dir = os.path.join(sub_dir, 'workflows')
        if os.path.isdir(wf_dir) and not os.path.islink(wf_dir):
            for candidate in glob.glob(os.path.join(base, 'subagents', 'workflows', '*', '*.jsonl')):
                if not os.path.islink(os.path.dirname(candidate)):
                    subs.append(candidate)
    subs = [p for p in subs if usable(p)]
    return [path] + sorted(subs)


VERIFY_BLOCK = 256 * 1024


def record_blocks(fs, data):
    """对已消费的前缀按固定大小累计 CRC，不保存日志正文。"""
    checks = fs.setdefault('blocks', [])
    offset = fs['off']
    view = memoryview(data)
    while view:
        within = offset % VERIFY_BLOCK
        if not within:
            checks.append(0)
        part = view[:VERIFY_BLOCK - within]
        checks[-1] = zlib.crc32(part, checks[-1])
        offset += len(part)
        view = view[len(part):]
    fs['off'] = offset


@contextmanager
def transcript_stream(path, external):
    """跨会话读取数据和校验指纹使用相同的普通文件及属主检查。"""
    if external:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        stream = os.fdopen(fd, 'rb')
    else:
        stream = open(path, 'rb')
    with stream as f:
        if external:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError('unexpected transcript')
        yield f


def prefix_ok_at(path, fs, size, external=False):
    """小日志追加时核对完整旧前缀，大日志每轮轮换核对一个区块。"""
    off = fs['off']
    blocks = fs.get('blocks', [])
    if not isinstance(blocks, list) or len(blocks) != (off + VERIFY_BLOCK - 1) // VERIFY_BLOCK:
        return False
    if not blocks or (len(blocks) == 1 and size == off):
        return True
    index = fs.get('verify', 0)
    if not nn_int(index) or index >= len(blocks):
        return False
    fs['verify'] = (index + 1) % len(blocks)
    with transcript_stream(path, external) as f:
        f.seek(index * VERIFY_BLOCK)
        return zlib.crc32(f.read(min(VERIFY_BLOCK, off - f.tell()))) == blocks[index]


def tail_fp(path, off, external=False):
    if off <= 0:
        return 0
    with transcript_stream(path, external) as f:
        f.seek(max(0, off - FP_BYTES))
        return zlib.crc32(f.read(min(FP_BYTES, off)))


def nonneg(v, default=0):
    """transcript 里的 token 数：非负整数且小于 TOK_MAX 原样，其余（字符串、浮点、负数、
    超界整数、缺失）返回 default。"""
    return v if type(v) is int and 0 <= v < TOK_MAX else default


def utf8_ok(s):
    """能编码成 UTF-8（JSON 的 "\\ud800" 孤立代理项不能）。sqlite 绑定遇到这种字符串会抛
    UnicodeEncodeError，整轮账本读取失败，且这条消息永远留在未入账集合里、每轮复发。"""
    try:
        s.encode('utf-8')
        return True
    except UnicodeEncodeError:
        return False


def parse_ts(s):
    """ISO 8601 时间戳归一到 UTC 秒。旧 transcript 缺时区时沿用 UTC。"""
    if not isinstance(s, str) or len(s) < 19:
        return None
    try:
        wall, zone = s[:19], s[19:]
        # 账本精确到秒。先略去小数，使 3.9 也能读取任意精度的 ISO 小数秒。
        if zone.startswith(('.', ',')):
            zone = zone[1:].lstrip('0123456789')
        if re.fullmatch(r'[+-][0-9]{2}', zone):
            zone += '00'                       # %z 不认纯小时偏移
        stamp = None
        if zone not in ('', 'Z', 'z'):
            try:
                stamp = datetime.strptime(wall + zone, '%Y-%m-%dT%H:%M:%S%z')
            except ValueError:
                # 认不出的后缀（如「 UTC」）按 UTC 读前 19 位。
                # 已知 UTC 墙钟仍可用于费用日期归属
                pass
        if stamp is None:
            stamp = datetime.fromisoformat(wall)
        from calendar import timegm            # 延迟导入：calendar 连带 locale，没有新行要解析的轮次不付这 3 ms
        return timegm(stamp.utctimetuple())
    except (ValueError, OverflowError):
        return None


# Claude Code Transcript 适配层。字段缺失与明确为 0 必须保留到完整性判断。
COMPACT = object()
TranscriptUsage = namedtuple('TranscriptUsage', 'mid stop inp out write read hour model stamp')


def transcript_event(line, track_unl):
    """单行 → 用量事件、主链压缩标记或 None。订阅模式不解析计费元数据。"""
    if b'"usage"' not in line and b'"compact_boundary"' not in line:
        return None
    obj = json.loads(line)
    if not isinstance(obj, dict):
        return None
    if obj.get('type') == 'system' and obj.get('subtype') == 'compact_boundary':
        return None if obj.get('isSidechain') else COMPACT
    msg = obj.get('message')
    if not isinstance(msg, dict) or not isinstance(msg.get('usage'), dict):
        return None
    usage = msg['usage']
    mid = msg.get('id')
    mid = mid if isinstance(mid, str) and utf8_ok(mid) else None
    inp = nonneg(usage.get('input_tokens'), None)
    out = nonneg(usage.get('output_tokens'), None)
    write = nonneg(usage.get('cache_creation_input_tokens'), None)
    read = nonneg(usage.get('cache_read_input_tokens'), None)
    hour, model, stamp = None, '', None
    if track_unl:
        cc = usage.get('cache_creation')
        if isinstance(cc, dict):
            hour = nonneg(cc.get('ephemeral_1h_input_tokens'), None)
        model = msg.get('model')
        if not isinstance(model, str) or len(model) > MODEL_MAX or not utf8_ok(model):
            model = ''
        stamp = parse_ts(obj.get('timestamp'))
    return TranscriptUsage(mid, msg.get('stop_reason') is not None, inp, out, write, read, hour, model, stamp)


def stored_event(mid, record, mask, row):
    """把断点里的零占位还原为缺失值，供历史修正和跨会话去重使用。"""
    values, stop = record
    counts = [None if mask & bit else n for n, bit in zip(values, COUNTER_BITS)]
    hour = row[U_CW1] if row and not mask & NO_HOUR else None
    stamp = row[U_TS] if row and row[U_TS] >= 0 else None
    return TranscriptUsage(mid, stop, *counts, hour, row[U_MODEL] if row else '', stamp)


def usage_counts(event):
    return event.inp, event.out, event.write, event.read


def conflicting_counts(a, b):
    return any(x is not None and y is not None and x != y
               for x, y in zip(usage_counts(a), usage_counts(b)))


def merge_usage(old, new, *, prefer_copy=False):
    """完成块优先，其次看输出量。只用已上报的字段修正，保留显式零。"""
    old_rank = old.stop, old.out or 0
    new_rank = new.stop, new.out if new.out is not None else (old.out or 0)
    if new_rank < old_rank:
        return old
    if new_rank == old_rank and not prefer_copy:
        # 同一日志中的平级块只能补缺，不能用冲突读数修改累计量。
        if conflicting_counts(old, new):
            return old
        primary, fallback = old, new
    else:
        primary, fallback = new, old
    inp, out, write, read = (a if a is not None else b
                             for a, b in zip(usage_counts(primary), usage_counts(fallback)))
    hour = primary.hour
    if hour is None and write == fallback.write:
        hour = fallback.hour
    return TranscriptUsage(primary.mid, primary.stop, inp, out, write, read, hour, primary.model or fallback.model,
                           old.stamp if old.stamp is not None else new.stamp)


def usage_fields(event, track_unl, *, include_zero=False):
    """累计量、缺失掩码和计价行均从同一个合并结果派生。"""
    counters = usage_counts(event)
    missing = sum(bit for value, bit in zip(counters, COUNTER_BITS) if value is None)
    if event.write and event.hour is None:
        missing |= NO_HOUR
    inp, out, cw, cr = (v or 0 for v in counters)
    # 没有输入也没有缓存写入的消息不影响命中率分母。
    required = missing & USAGE_BITS
    if not (inp or cw):
        required &= ~NO_READ
    vals = (inp, out, cw, cr, int(bool(required & INPUT_BITS)))
    row = None
    if track_unl and event.mid and (include_zero or any(vals[:4])):
        row = [event.model, inp, out, cr, cw, event.hour or 0,
               -1 if event.stamp is None else event.stamp, int(bool(required))]
    return vals, missing, row


def scan_chunk(path, fs, st, pend, main, track_unl, day=None):
    """从 fs['off'] 读一片并累加进 st；返回是否已追平该文件尾。"""
    with transcript_stream(path, day is not None) as f:
        # 旧断点也可能落在超长行中间。前一字节决定当前游标是否在行首。
        off = fs['off']
        f.seek(max(0, off - 1))
        skip_prefix = off > 0 and f.read(1) != b'\n'
        raw = f.read(MAX_CHUNK)
    caught_up = len(raw) < MAX_CHUNK           # 读不满一片 = 已到当时的文件尾
    if skip_prefix:
        first = raw.find(b'\n')
        if first < 0:
            record_blocks(fs, raw)
            return caught_up
        record_blocks(fs, raw[:first + 1])
        raw = raw[first + 1:]
    nl = raw.rfind(b'\n')                      # 末尾不完整行留给下次
    if nl < 0 and len(raw) == MAX_CHUNK:       # 单行占满一整片：跳过，否则游标永不前进
        record_blocks(fs, raw)
        return False
    raw = raw[:nl + 1] if nl >= 0 else b''
    record_blocks(fs, raw)

    origin = hashlib.sha256(os.fsencode(path)).hexdigest() if track_unl else None
    cost_after = turn_since(st) if track_unl and day is None else None
    for line in raw.split(b'\n'):
        # 只丢坏行。解析完成前不修改状态，否则异常会卡住持久化游标。
        try:
            event = transcript_event(line, track_unl)
        except Exception:
            continue
        if event is None:
            continue
        if event is COMPACT:
            if main:
                st['comp'] += 1
            continue
        mid, stamp = event.mid, event.stamp
        history = st['history']
        prior = (pend.get(mid) or history.get(mid)) if mid else None
        previous = None
        if prior:
            previous = st['unl'].get(mid) or st['matched'].get(mid)
            old_event = stored_event(mid, prior, st['missing'].get(mid, 0), previous)
            if mid in st['zero_meta']:
                model, ts = st['zero_meta'][mid]
                old_event = old_event._replace(model=model, stamp=ts)
            event = merge_usage(old_event, event)
            if event == old_event:
                continue
        vals, missing, row = usage_fields(event, track_unl)
        if (mid and cost_after is not None and stamp is not None and stamp >= cost_after
                and previous != row):
            # Keep the before/after of observed mutations, not whole message totals. A catch-up
            # scan can mix these with old mutations, even for the same message ID.
            st.setdefault('cost_changes', {}).setdefault(mid, []).append([stamp, previous, row])
        if prior:
            old = prior[0]
            for k, nv, ov in zip(KEYS, vals, old):
                st[k] += nv - ov
        else:
            for k, v in zip(KEYS, vals):
                st[k] += v
            if mid:
                fs['last_id'] = mid
                fs['msgs'] = fs.get('msgs', 0) + 1
            elif track_unl and any(vals[:4]):
                st['anonymous'] += 1
                st['anonymous_ts'].append(stamp)
        if mid:
            if missing:
                st['missing'][mid] = missing
            else:
                st['missing'].pop(mid, None)
            history.pop(mid, None)
            pend[mid] = (vals, event.stop)
            if len(pend) > PEND_KEEP:
                key, record = pend.popitem(last=False)
                history[key] = record
            if track_unl:
                st['origins'].setdefault(mid, origin)
                st['matched'].pop(mid, None)
                if row:
                    st['zero_meta'].pop(mid, None)
                    st['unl'][mid] = row
                else:
                    st['unl'].pop(mid, None)
                    # 零用量首块不入账，后续增量可能省略模型与时间。
                    if event.model or event.stamp is not None:
                        st['zero_meta'][mid] = [event.model, event.stamp]
    return caught_up


# 断点分两份落盘：大文件（游标、累计量、去重队列、unl 等，动一次才重写）与小文件 claude-sl-vol-<会话键>.json
# （每轮都在变的追踪器 trk、本轮花费 turn、额度原始读数 qraw、日校验轮次 day_verify、cost_changes、各日志的 verify 指针）。
# 两份都带内容摘要（statusline-history.py 的 seal：紧凑 JSON 末尾多一项 "sum"，仍是合法 JSON，旧版照常解析）。
# 摘要相符 = 本程序写出后没被动过，读入时免去 valid_state；小文件另带 "of" = 大文件的摘要，对不上（大文件被重建 / 删除 /
# 别的版本改写过）就整份不用小文件——追踪器重新预热、本轮花费等下一次提问，宁缺勿假。
# 大文件里仍有空的 trk，旧版（1.7.0）读到它照常通过校验，只是没有追踪器。
VOLATILE = ('trk', 'turn', 'qraw', 'day_verify', 'cost_changes')


class State(dict):
    """断点内容。trusted：大文件摘要相符，免校验；disk：{'big' / 'vol': (摘要, 文件身份)}，save 据此跳过没变的文件。"""
    trusted = False
    disk = None


def seal(data):
    text = json.dumps(data, separators=(',', ':'))[:-1]
    return f'{text},"sum":"{hashlib.blake2b(text.encode(), digest_size=16).hexdigest()}"}}'


def sealed(raw):
    return (len(raw) > 42 and raw[-42:-34] == b',"sum":"' and raw[-2:] == b'"}'
            and hashlib.blake2b(raw[:-42], digest_size=16).hexdigest().encode() == raw[-34:-2])


def vol_path(state_path):
    """会话断点 claude-statusline-<键>.json 的小文件；日断点没有。"""
    folder, name = os.path.split(state_path)
    if name.startswith('claude-statusline-'):
        return os.path.join(folder, 'claude-sl-vol-' + name[len('claude-statusline-'):])


def slurp(path):
    """整份读入 → (字节, 文件身份)；与 bash 侧 cache_ok 同一条：O_NOFOLLOW、本人的普通文件、非阻塞打开。"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
            raise OSError
        return f.read(), (info.st_ino, info.st_size, info.st_mtime_ns)


def read_checkpoint(path):
    raw, ident = slurp(path)
    data = json.loads(raw.decode('utf-8'))
    if not isinstance(data, dict):
        return data
    digest = data.pop('sum', None)
    st = State(data)
    if sealed(raw):
        st.trusted, st.disk = True, {'big': (digest, ident)}
        vol = vol_path(path)
        if vol:
            try:
                raw, ident = slurp(vol)
                small = json.loads(raw.decode('utf-8'))
                if sealed(raw) and small.pop('of', None) == digest:
                    for p, index in small.pop('verify', {}).items():
                        if p in st['files']:
                            st['files'][p]['verify'] = index
                    st.update({k: v for k, v in small.items() if k in VOLATILE})
                    st.disk['vol'] = (small.pop('sum'), ident)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                pass
    return st


def state_ok(d):
    """摘要相符的只核对版本与必备键（以后升 STATE_V，或加了键却忘升时，旧版本写的带摘要断点不能因此免检）；其余走 valid_state。"""
    if getattr(d, 'trusted', False):
        return d.get('v') == STATE_V and EMPTY.keys() <= d.keys()
    return valid_state(d)


def split_state(st):
    """→ (大文件内容, 小文件内容)。verify 指针从各日志的记录里拿出来，按路径放进小文件。"""
    big = {k: v for k, v in st.items() if k not in VOLATILE}
    big['trk'] = {}
    verify, big['files'] = {}, {}
    for p, fs in st['files'].items():
        if 'verify' in fs:
            verify[p] = fs['verify']
            fs = {k: v for k, v in fs.items() if k != 'verify'}
        big['files'][p] = fs
    small = {k: st[k] for k in VOLATILE if k in st}
    small['verify'] = verify
    return big, small


def mkstemp(folder, prefix):
    """同 tempfile.mkstemp（O_EXCL 的随机名、0600、不跟随预置的符号链接），但不为它导入 tempfile（约 5 ms）。"""
    while True:
        name = os.path.join(folder, prefix + os.urandom(6).hex())
        try:
            return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), name
        except FileExistsError:
            continue


def atomic_write(path, text):
    tmp = None
    try:
        fd, tmp = mkstemp(os.path.dirname(path) or '.', TMP_PREFIX)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def file_ident(path):
    info = os.lstat(path)
    return info.st_ino, info.st_size, info.st_mtime_ns


def save(state_path, st):
    """原子写；mkstemp 保证临时文件 0600 且不会跟随预置的符号链接。
    内容与盘上（读入或上次写出时的摘要与文件身份）相同的文件不重写：空闲会话每轮只重写小文件。"""
    try:
        os.makedirs(os.path.dirname(state_path) or '.', mode=0o700, exist_ok=True)
        vol = vol_path(state_path)
        big, small = split_state(st) if vol else (st, None)
        disk = st.disk if isinstance(st, State) and st.disk else {}
        for key, path, data in (('big', state_path, big), ('vol', vol, small)):
            if data is None:
                continue
            if key == 'vol':
                data = dict(of=disk['big'][0], **data)       # 摘要成对：大文件刚写完，这里一定有
            text = seal(data)
            digest = text[-34:-2]
            try:
                same = disk.get(key, (None,))[0] == digest and disk[key][1] == file_ident(path)
            except OSError:
                same = False
            if not same:
                atomic_write(path, text)
                disk[key] = (digest, file_ident(path))
        if isinstance(st, State):
            st.disk = disk
    except Exception:
        pass


# ── 本地计价。标准 API 美元/百万 token，2026-12-14 核对 ─────────────────
# https://platform.claude.com/docs/en/about-claude/pricing
# 每个模型显式指定缓存读取价。写入为输入价的 1.25 倍（5m）和 2 倍（1h）。
def standard_price(base, read):
    base = Decimal(base)
    return base, 5 * base, Decimal(read), Decimal('1.25') * base, 2 * base


LOCAL_PRICES = {
    'claude-' + model: standard_price(base, read)
    for models, base, read in (
        ('opus-4 opus-4-1', '15', '1.50'),
        ('opus-4-5 opus-4-6 opus-4-7 opus-4-8 opus-5', '5', '0.50'),
        ('opus-5-5', '4', '0.20'),
        ('sonnet-4 sonnet-4-5 sonnet-4-6', '3', '0.30'),
        ('sonnet-5', '2', '0.20'),
        ('sonnet-5-5', '2', '0.10'),
        ('haiku-4-5', '1', '0.10'),
        ('haiku-5-5', '0.10', '0.01'),
        ('fable-5 mythos-5', '10', '1'),
        ('fable-5-1 mythos-5-1', '10', '0.25'),
        ('fable-5-2 mythos-5-2', '8', '0.20'),
    ) for model in models.split()
}
HAIKU_LONG = standard_price('0.50', '0.05')
LOCAL_PRICES_DATE = '2026-12-14'   # 上表的核对日期，随表一起改

# DeepSeek 官方价，美元/百万 token，2026-12-16 核对：https://api-docs.deepseek.com/quick_start/pricing/
# 单独成表、单独记核对日：Claude 价格没有重新核对，不能跟着改日期。官方没有单独的缓存写入价，
# 写入（5 分钟 / 1 小时）按未命中价；高峰价存在同表的 ':peak' 键（每项仍是五个价，旧版读到不报错）。
def deepseek_price(miss, out, hit):
    miss = Decimal(miss)
    return miss, Decimal(out), Decimal(hit), miss, miss


DEEPSEEK_PRICES = {
    'deepseek-flash': deepseek_price('0.15', '0.60', '0.003'),
    'deepseek-flash:peak': deepseek_price('0.30', '1.20', '0.006'),
    'deepseek-v4-pro': deepseek_price('0.66', '1.98', '0.022'),
    'deepseek-v4-pro:peak': deepseek_price('1.32', '3.96', '0.044'),
}
DEEPSEEK_PRICES_DATE = '2026-12-16'
EXTRA_CATALOG = ((DEEPSEEK_PRICES_DATE, DEEPSEEK_PRICES),)
# 只认官方页列出的名字：Flash 的旧名（官方称由 V4.1 Flash 承接并按 Flash 价计费）与 Pro；
# 末尾 [1m] 与 DeepSeek 的 -MMDD 日期后缀（-1214、-0813）之外不猜，不猜代理前缀与相似名称。
DEEPSEEK_NAMES = {'deepseek-flash': 'deepseek-flash', 'deepseek-v4.1-flash': 'deepseek-flash',
                  'deepseek-v4-flash': 'deepseek-flash', 'deepseek-v4-flash-vision-exp': 'deepseek-flash',
                  'deepseek-v4-pro': 'deepseek-v4-pro'}


@lru_cache(maxsize=None)
def deepseek_table(model):
    """小写并去掉 [1m] 的模型名 → DEEPSEEK_PRICES 的平时价键；认不出返回 None。"""
    dated = re.fullmatch(r'(.*)-(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])', model)
    return DEEPSEEK_NAMES.get(dated.group(1) if dated and dated.group(1) in DEEPSEEK_NAMES else model)


def deepseek_peak(stamp):
    """高峰 = UTC 周一到周五 01:00–04:00 与 06:00–10:00（左闭右开）。时间未知按平时价；
    中国法定节假日不内置日历，节假日的高峰时段会按高峰价多算。"""
    if stamp < 0:
        return False
    day, second = divmod(stamp, 86400)
    return (day + 3) % 7 < 5 and second // 3600 in (1, 2, 3, 6, 7, 8, 9)   # 1970-01-01 是周四


def custom_prices(spec):
    prices = {}
    for record in spec.split(';'):
        if not record:
            continue
        model, *values = record.split(',')
        if model and len(values) == 5 and all(re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,9})?', x) for x in values):
            prices[model.lower()] = tuple(map(Decimal, values))
    return prices


def local_quote(row, prices):
    model = row[U_MODEL].lower().removesuffix('[1m]')
    # 只处理正式日期后缀，不推断代理前缀、相似名称或未知版本。
    base = re.sub(r'-20[0-9]{6}$', '', model)
    inp, out, read, write, hour = row[U_IN:U_CW1+1]
    long_context = base == 'claude-haiku-5-5' and inp + read + write > 100000
    table = deepseek_table(model)
    if table and model not in DEEPSEEK_NAMES:     # 带 -MMDD：配给无后缀名的自定义价同样适用（与 Claude 日期后缀一致）
        base = model[:-5]
    if table and deepseek_peak(row[U_TS]):
        table += ':peak'
    rates, uncertain = prices.rates(model, base, row[U_TS], long_context, table)
    if rates is None:
        return None, True
    pi, po, pr, pw, ph = rates
    hour = min(hour, write)
    return (inp*pi + out*po + read*pr + (write-hour)*pw + hour*ph) / 1_000_000, uncertain


def project_logs(root, midnight):
    """只枚举 Claude Code 的固定目录层级，不递归用户工作区、不跟随目录链接。"""
    # root 是配置目录下的 projects，而非显式选定的配置目录本身。
    if os.path.islink(root):
        return

    def children(path):
        try:
            with os.scandir(path) as entries:
                yield from entries
        except OSError:
            return

    def is_dir(entry):
        try:
            return entry.is_dir(follow_symlinks=False)
        except OSError:
            return False

    def logs(path):
        for entry in children(path):
            try:
                if not entry.name.endswith('.jsonl') or not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if info.st_uid == os.getuid() and info.st_mtime >= midnight:
                yield entry.path, info

    for project in children(root):
        if not is_dir(project):
            continue
        yield from logs(project.path)
        for session in children(project.path):
            if not is_dir(session):
                continue
            sub = os.path.join(session.path, 'subagents')
            if os.path.islink(sub):
                continue
            yield from logs(sub)
            workflows = os.path.join(sub, 'workflows')
            if not os.path.islink(workflows):
                for group in children(workflows):
                    if is_dir(group):
                        yield from logs(group.path)


def new_state():
    return State({k: v.copy() if isinstance(v, (dict, list)) else v for k, v in EMPTY.items()})


def checkpoint_matches(path, info, fs, rotation=None):
    """当前会话和日统计共用文件身份、尾部指纹及历史校验。"""
    external = rotation is not None
    if (fs.get('file_id') != [info.st_dev, info.st_ino] or info.st_size < fs['off']
            or (info.st_size == fs['off'] and fs.get('end_mtime_ns', info.st_mtime_ns) != info.st_mtime_ns)
            or tail_fp(path, fs['off'], external) != fs['fp']):
        return False
    if external and isinstance(fs.get('blocks'), list) and fs['blocks']:
        # 借当前会话的轮次推进校验，已追平的外部文件无需单独重写断点。
        fs['verify'] = rotation % len(fs['blocks'])
    return prefix_ok_at(path, fs, info.st_size, external)


class ScanBudget:
    """已追平断点的读取和校验不占新分片的推进预算。"""

    def __init__(self):
        self.remaining = TIME_BUDGET

    @contextmanager
    def charge(self):
        start = time.monotonic()
        try:
            yield
        finally:
            self.remaining -= time.monotonic() - start


def scan_file(path, info, state, pend, checkpoint, scan_budget, main, track_unl, day=None):
    """每片先保存游标和用量，再决定是否继续。同一次刷新共用扫描预算。"""
    fs = state['files'].setdefault(path, dict(off=0, fp=0, file_id=[info.st_dev, info.st_ino],
                                               msgs=0, last_id=None))
    while fs['off'] < info.st_size:
        if scan_budget.remaining <= 0:
            return False
        with scan_budget.charge():
            off = fs['off']
            done = scan_chunk(path, fs, state, pend, main, track_unl, day)
            if fs['off'] != off:
                fs['fp'] = tail_fp(path, fs['off'], day is not None)
                if fs['off'] == info.st_size:
                    fs['end_mtime_ns'] = info.st_mtime_ns
                else:
                    fs.pop('end_mtime_ns', None)
                state['pend'] = list(pend.items())
                save(checkpoint, state)
        if done:
            break
    return True


def daily_checkpoint(path):
    # 摘要只用于文件名，加载时比对完整路径。默认私有根已有 .claude-sl-* 超龄清理。
    key = hashlib.sha256(os.fsencode(path)).hexdigest()
    return os.path.join(TMP, '.claude-sl-day-' + key + '.json')


def daily_file(path, info, day, scan_budget, rotation):
    checkpoint = daily_checkpoint(path)
    try:
        state = read_checkpoint(checkpoint)
        if (not state_ok(state) or state.get('day') != list(day)
                or state['files'].keys() != {path}
                or not checkpoint_matches(path, info, state['files'][path], rotation)):
            state = None
        elif not state.trusted:
            save(checkpoint, state)                # 旧版写的断点：校验过一遍就补上摘要，以后免校验
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        state = None
    if state is None:
        state = new_state()
        state['day'] = list(day)
    pend = OrderedDict(state['pend'])
    done = scan_file(path, info, state, pend, checkpoint, scan_budget, False, True, day)
    return state if done else None


def daily_quality(stop, mask, row):
    """保留能决定副本优先级的字段，删除日志以后也能与剩余副本比较。"""
    return [int(stop), row[U_OUT], int(not row[U_INCOMPLETE]), int(bool(row[U_MODEL])),
            int(not (mask & NO_HOUR))]


def fork_usage(mid, copies):
    """按稳定顺序合并各分叉的同一消息，平级优先选计费细节完整的副本。"""
    def priority(copy):
        record, mask, row, source = copy
        return daily_quality(record[1], mask, row), row, mask, source

    copies.sort(key=priority)
    event = peer = level = None
    conflict = False
    for record, mask, row, _ in copies:
        candidate = stored_event(mid, record, mask, row)
        current = candidate.stop, row[U_OUT]
        if current != level:
            peer, level = candidate, current
        else:
            # Compare explicit fields within this stage only. A value inherited from a less
            # complete copy isn't evidence of a conflict between these two copies.
            if (conflicting_counts(peer, candidate)
                    or (peer.model and candidate.model and peer.model != candidate.model)
                    or (peer.hour is not None and candidate.hour is not None and peer.hour != candidate.hour)):
                conflict = True
            peer = merge_usage(peer, candidate, prefer_copy=True)
        event = candidate if event is None else merge_usage(event, candidate, prefer_copy=True)
    _, mask, row = usage_fields(event, True, include_zero=True)
    return row, conflict, daily_quality(event.stop, mask, row)


@lru_cache(maxsize=None)
def model_category(model):
    """今日按模型类别分开算：名字含 claude 的是 Claude，其余有名字的是第三方（'other'）。
    空名与 <synthetic>（Claude Code 自造的占位消息）没有类别。"""
    name = model.strip().lower()
    if not name or name == '<synthetic>':
        return None
    return 'claude' if 'claude' in name else 'other'


def session_category(st, origin):
    """当前会话的类别 = 它自己主日志里最近一条有真实模型名的消息（按首个有效事件时间，同时间取后写入的）；
    取不到返回 None，今日保持全部合计。origin 是主日志路径的摘要，子任务日志的模型不参与。"""
    best = None
    for mid, row in st['unl'].items():
        category = model_category(row[U_MODEL])
        if category and st['origins'].get(mid) == origin and (best is None or row[U_TS] >= best[0]):
            best = row[U_TS], category
    return best and best[1]


def local_today(st, day, prices, scan_budget, category=None):
    """按本地自然日汇总当前 Claude 配置目录中的会话，只计与当前会话同类别的消息（category 为 None 时全部）。
    今日文件仍保存全部消息，不同会话类别不同，过滤只在汇总时做。未追平时隐藏合计。"""
    undecided = set()                          # 各副本的模型类别互相矛盾的消息，可能属于任何一类，不排除

    def foreign(key, row):
        # 没有模型名的用量可能属于本类，不排除（沿用不完整口径）
        return (category is not None and key not in undecided
                and model_category(row[U_MODEL]) not in (None, category))

    root = os.path.join(os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude'), 'projects')
    rotation = st.get('day_verify', 0)
    st['day_verify'] = rotation + 1
    seen_files = set()
    rows, sources = {}, set()
    partial = prices.changed_zone

    def path_digest(path):
        return hashlib.sha256(os.fsencode(path)).hexdigest()

    def active_logs():
        for path in st['files']:
            # The current transcript may have been supplied through a symlink.
            path = os.path.realpath(path) if os.path.islink(path) else path
            try:
                info = os.stat(path)
            except OSError:
                continue
            yield path, info

    def collect(state, source):
        nonlocal partial
        partial |= any(t is None or day[0] <= t < day[1] for t in state['anonymous_ts'])
        sources.add(source)
        for mid, record in chain(state['history'].items(), state['pend']):
            mask = state['missing'].get(mid, 0)
            row = state['unl'].get(mid)
            if row is None:
                # A zero start may anchor another file's first usage time. A terminal zero can
                # replace another file's interim charge. Only skip zero charges AFTER merging.
                event = stored_event(mid, record, mask, None)
                if mid in state['zero_meta']:
                    model, stamp = state['zero_meta'][mid]
                    event = event._replace(model=model, stamp=stamp)
                row = usage_fields(event, True, include_zero=True)[2]
            rows.setdefault(mid, []).append((record, mask, row, source))

    # projects 本身是链接时不枚举（可能是别的配置目录的日志），今日合计因此可能偏低：标不完整，不静默少算
    partial |= os.path.islink(root)
    active = active_logs()
    if len(st['files']) == 1:
        # Reuse the main checkpoint only when it still represents exactly one source.
        path, fs = next(iter(st['files'].items()))
        effective = os.path.realpath(path) if os.path.islink(path) else path
        collect(st, path_digest(effective))
        seen_files.add(tuple(fs['file_id']))
        active = ()
    for path, info in chain(active, sorted(project_logs(root, day[0]))):
        identity = info.st_dev, info.st_ino
        source = path_digest(path)
        if identity in seen_files:
            sources.add(source)
            continue
        try:
            state = daily_file(path, info, day, scan_budget, rotation)
        except (OSError, ValueError):
            continue                               # 扫描期间消失 / 不可读 / 被替换成非常规文件的日志不拖垮整日合计
        if state is None:
            return None, True, None
        seen_files.add(identity)
        collect(state, source)
    retained, quality = {}, {}
    for mid, copies in rows.items():
        if len(copies) == 1:
            record, mask, row, _ = copies[0]
            conflict, rank = False, daily_quality(record[1], mask, row)
        else:
            row, conflict, rank = fork_usage(mid, copies)
        winner = copies[-1][3]                     # fork_usage 已按优先级排序，最后一个提供读数
        key = hashlib.sha256(mid.encode()).hexdigest()
        if len(copies) > 1 and len({model_category(copy[2][U_MODEL]) for copy in copies} - {None}) > 1:
            undecided.add(key)
        stamps = [copy[2][U_TS] for copy in copies if copy[2][U_TS] >= 0]
        if not stamps:
            partial |= not foreign(key, row) and (conflict or any(row[U_IN:U_CW+1]))
            continue
        first = min(stamps)
        if day[0] <= first < day[1]:
            row = list(row)
            row[U_TS] = first
            retained[key], quality[key] = [winner, row, conflict], rank
    total = reliable = Decimal(0)
    priced = False
    prices.retain(retained, sources, quality)
    for key, (_, row, conflict) in retained.items():     # retain 就地补回已删日志的留存，今日文件存全部消息
        if foreign(key, row):
            continue
        if not any(row[U_IN:U_CW+1]):
            partial |= conflict
            continue
        amount, estimated_price = local_quote(row, prices)
        unsure = estimated_price or conflict or bool(row[U_INCOMPLETE])
        partial |= unsure
        if amount is not None:
            total += amount
            priced = True
            if not unsure:
                reliable += amount
    return (None if partial and not priced else total), partial, reliable


def fresh_amount(st, mid, last, now, quote):
    """Only the value of mutations in the sample interval, excluding older backfills."""
    delta = Decimal(0)
    for stamp, before, after in st.get('cost_changes', {}).get(mid, ()):
        if last <= stamp <= now:
            old = Decimal(0) if before is None else quote(before)
            new = Decimal(0) if after is None else quote(after)
            if old is not None and new is not None:
                delta += new - old
    return max(Decimal(0), delta)


def local_ledger(st, now, day, prices, budget, scan_budget, category=None):
    last = turn_since(st, now)
    total = fresh = Decimal(0)
    unpriced, known = st['anonymous'], 0
    uncertain = 0

    def quote(row):
        return local_quote(row, prices)[0]

    for mid, row in st['unl'].items():
        amount, estimated_price = local_quote(row, prices)
        unsure = bool(row[U_INCOMPLETE]) or row[U_TS] < 0
        if amount is None:
            unpriced += 1
            uncertain += unsure
            continue
        uncertain += unsure or estimated_price
        known += 1
        total += amount
        fresh += fresh_amount(st, mid, last, now, quote)
    try:
        today, partial, reliable = local_today(st, day, prices, scan_budget, category)
        state = 'pending' if reliable is None else 'incomplete' if today is None else None
    except (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        today, partial, reliable, state = None, True, None, 'error'
    alert = None
    if partial:
        if budget and today is not None and today >= budget:
            alert = 'reached' if reliable >= budget else 'possible'
        budget = None
    return dict(cost=total, fresh=fresh, uncertain=bool(uncertain), uncertain_n=uncertain, unpriced=unpriced,
                today_global=today, today_cur=today if budget else None, limit=budget,
                provider_id='local', unknown=bool(unpriced and not known), partial=partial, alert=alert, state=state,
                category=category)


def history_module():
    return runpy.run_path(os.path.join(os.path.dirname(__file__), 'statusline-history.py'))


def local_accounting(st, now, kv, scan_budget, origin=None):
    module = history_module()
    root = Path(kv.get('data') or os.path.join(TMP, 'usage'))
    with module['exclusive'](root):
        prices = module['History'](root, now, kv.get('zone'), custom_prices(kv.get('prices', '')),
                                   kv.get('dated', ''), {**LOCAL_PRICES, 'claude-haiku-5-5:long': HAIKU_LONG},
                                   LOCAL_PRICES_DATE, EXTRA_CATALOG)
        result = local_ledger(st, now, prices.day, prices, _limit_usd(kv.get('budget')), scan_budget,
                              session_category(st, origin))
        if prices.sweep:
            module['purge_checkpoints'](Path(TMP), prices.day)
        return result, prices.day


# ── CC Switch 查价（移植自 usage_stats.rs find_model_pricing_row）──────────
NON_ANTHROPIC = ('abab', 'ark-code', 'arctic', 'astron', 'codex', 'command-r', 'deepseek',
                 'doubao', 'ernie', 'gemini', 'gemma', 'glm', 'gpt', 'grok', 'hermes', 'hy3',
                 'hunyuan', 'jamba', 'kimi', 'lfm', 'llama', 'longcat', 'mercury', 'mimo',
                 'minimax', 'mistral', 'mixtral', 'moonshot', 'nemotron', 'nova-', 'openai',
                 'qianfan', 'qwen', 'seed-', 'solar', 'stepfun')
PREFIX_FAMILIES = ('gpt-', 'gemini-', 'deepseek-', 'qwen-', 'glm-', 'kimi-', 'minimax-')


def pricing_candidates(model):
    if len(model) > MODEL_MAX:  # 旧断点里的未入账消息也要检查
        return []
    m = model.rsplit('/', 1)[-1].split(':', 1)[0].strip().replace('@', '-').lower()
    m = m.removesuffix('[1m]').strip()
    if m in ('', 'unknown', 'null', 'none'):
        return []
    out, seen, queue = [], set(), [m]
    while queue:
        c = queue.pop()
        if c in seen:
            continue
        seen.add(c)
        out.append(c)
        pos = c.rfind('claude-')
        if pos > 0:
            queue.append(c[pos:])
        for mk in ('openai.', 'anthropic.', 'google.', 'moonshot.', 'moonshotai.', 'bedrock.', 'global.'):
            if c.startswith(mk):
                queue.append(c[len(mk):])
        if c.startswith('claude-') and c[7:].startswith(NON_ANTHROPIC):
            queue.append(c[7:])
        base, _, suf = c.rpartition('-v')
        if base and suf.isdigit():
            queue.append(base)
        if len(c) > 11 and c[-11] == '-' and c[-10:-6].isdigit() and c[-6] == '-' \
                and c[-5:-3].isdigit() and c[-3] == '-' and c[-2:].isdigit():
            queue.append(c[:-11])
        base, _, suf = c.rpartition('-')
        # isascii 必须在 int() 之前判：² / ① 的 isdigit() 也为真，int('²²') 抛 ValueError，
        # 整轮 relay_ledger 被吞、账本字段全消失（且每轮复发）
        if base and suf.isascii() and suf.isdigit() \
                and (len(suf) == 8 or (len(suf) == 6 and 1 <= int(suf[2:4]) <= 12
                                       and 1 <= int(suf[4:6]) <= 31)):
            queue.append(base)
        for e in ('-minimal', '-low', '-medium', '-high', '-xhigh'):
            if c.endswith(e) and len(c) > len(e):
                queue.append(c[:-len(e)])
    return out


def prefix_ok(c):
    d = c.count('-')
    if c.startswith('claude-'):
        return d >= 3
    if c.startswith(('o1', 'o3', 'o4', 'o5')):
        return d >= 1
    return c.startswith(PREFIX_FAMILIES) and d >= 2


def msg_cost(p, e):
    """calculator.rs 的 Claude 语义：input 不含缓存；1h 缓存写入按 5m 单价 ×1.6；倍率 1。"""
    inp, out, cr, cw, cw1 = e[U_IN:U_CW1 + 1]
    cw1 = min(cw1, cw)
    pi, po, pr, pw = (x if isinstance(x, Decimal) else Decimal(str(x)) for x in p)
    return (inp*pi + out*po + cr*pr + (cw - cw1 + cw1*Decimal('1.6'))*pw) / 1_000_000


def _limit_usd(v):
    try:
        amount = Decimal(str(v))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount > 0 and 0 < float(amount) < math.inf else None


def limit_state(col, meta):
    """→ (状态, 日限额 USD)：'ok' 有效 / 'none' 未设置 / 'bad' 值非法或 meta 损坏。

    与 CC Switch 4.x 的 check_provider_limits 同源：限额写在 providers.meta 的
    limitDailyUsd（旧库只有 limit_daily_usd 列）。meta 里明确写了就以它为准，值坏了也不
    回落旧列；meta 解析失败 / 不是对象按未知处理（上游已经不读那一列）。
    """
    lim = col
    if meta:
        try:
            m = json.loads(meta, parse_float=Decimal)
        except Exception:
            return 'bad', None
        if not isinstance(m, dict):
            return 'bad', None
        if 'limitDailyUsd' in m:
            lim = m.get('limitDailyUsd')
    if lim is None:
        return 'none', None
    f = _limit_usd(lim)
    return ('ok', f) if f is not None else ('bad', None)


def provider_limit(row):
    pid, col, meta = row
    if not isinstance(pid, str) or not pid.strip() or pid == '_session':
        return None, 'unattributed', None
    state, limit = limit_state(col, meta)
    return pid, state, limit


def ro_uri(db):
    """只读 URI：路径里的 % # ? 要百分号编码，否则 # / ? 会截断 mode=ro，SQLite 改以读写方式
    打开截断后的路径。
    绝对路径写成 file:// + 路径：「file:」直接接 //x（HOME=/ 时）会被当成 URI 的主机名。"""
    enc = db.replace('%', '%25').replace('#', '%23').replace('?', '%3F')
    return ('file://' if enc.startswith('/') else 'file:') + enc + '?mode=ro'


def provider_probe(db):
    """诊断探针（--provider-state <db>）：打印「代理日志行数 \t 当前供应商个数 \t 限额状态」，
    后两段在 providers 表不完整 / 供应商不唯一时为 "-"。账本表读不到则无输出。只读打开。"""
    with CCSwitchLedger.open(db, timeout=2) as ledger:
        n = ledger.log_count()
        rows = ledger.current_rows()
        if rows is None:
            print(n, '-', '-', sep='\t')
        else:
            print(n, len(rows), provider_limit(rows[0])[1] if len(rows) == 1 else '-', sep='\t')


def _decimal_usd(value):
    """CC Switch 以 TEXT 存十进制费用。先转 REAL 再相加会把 0.03 + 0.005 算到半分以下。"""
    amount = Decimal(str(value or 0))
    if not amount.is_finite() or (amount.adjusted() >= 308 and not math.isfinite(amount)):
        raise ValueError('nonfinite ledger amount')
    return amount


def _ledger_sum(v):
    """金额一直保留十进制，拒绝速率计算无法表示的总额。"""
    f = float(v)
    if not math.isfinite(f):
        raise ValueError('nonfinite ledger sum')
    return v


class CCSwitchLedger:
    """一次刷新一个只读快照。能力判断只依赖实际列，SQL 标识符来自固定白名单。"""

    @classmethod
    @contextmanager
    def open(cls, db, timeout=1):
        if sqlite3 is None:
            raise RuntimeError('CC Switch requires sqlite3')
        conn = sqlite3.connect(ro_uri(db), uri=True, timeout=timeout)
        try:
            conn.execute('BEGIN')
            yield cls(conn)
        finally:
            conn.close()

    def __init__(self, conn):
        self.conn = conn
        self.prices = {}
        self.logs = {r[1] for r in conn.execute('PRAGMA table_info(proxy_request_logs)')}
        self.rollups = {r[1] for r in conn.execute('PRAGMA table_info(usage_daily_rollups)')}
        self.providers = {r[1] for r in conn.execute('PRAGMA table_info(providers)')}
        pricing = {r[1] for r in conn.execute('PRAGMA table_info(model_pricing)')}
        self.can_price = {'model_id', 'input_cost_per_million', 'output_cost_per_million',
                          'cache_read_cost_per_million', 'cache_creation_cost_per_million'} <= pricing

    def log_count(self):
        return self.conn.execute('SELECT COUNT(*) FROM proxy_request_logs').fetchone()[0]

    def current_rows(self):
        if not {'id', 'app_type', 'is_current'} <= self.providers or not (
                {'limit_daily_usd', 'meta'} & self.providers):
            return None
        col = 'limit_daily_usd' if 'limit_daily_usd' in self.providers else 'NULL'
        meta = 'meta' if 'meta' in self.providers else 'NULL'
        return self.conn.execute(
            f"SELECT id, {col}, {meta} FROM providers "
            "WHERE app_type = 'claude' AND is_current = 1").fetchall()

    def current_provider(self):
        rows = self.current_rows()
        if not rows or len(rows) != 1:
            return None, None
        pid, _, limit = provider_limit(rows[0])
        return pid, limit

    def find_pricing(self, model):
        cache = self.prices
        if not self.can_price:
            return None
        if model in cache:
            return cache[model]
        sel = ('SELECT input_cost_per_million, output_cost_per_million, cache_read_cost_per_million, '
               'cache_creation_cost_per_million FROM model_pricing ')
        cands, row = pricing_candidates(model), None
        for c in cands:
            row = self.conn.execute(sel + 'WHERE model_id = ?', (c,)).fetchone()
            if row:
                break
        if not row:
            for c in cands:
                if prefix_ok(c):
                    esc = c.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                    row = self.conn.execute(sel + "WHERE model_id LIKE ? ESCAPE '\\' ORDER BY LENGTH(model_id) LIMIT 1",
                                            (esc + '-%',)).fetchone()
                    if row:
                        break
        prices = None
        if row:
            try:
                vals = [Decimal(str(x)) for x in row]
                if all(math.isfinite(x) and x >= 0 for x in vals):
                    prices = vals
            except (TypeError, ValueError, InvalidOperation):
                prices = None
        cache[model] = prices
        return cache[model]

    def estimate(self, entry):
        prices = self.find_pricing(entry[U_MODEL])
        return msg_cost(prices, entry) if prices is not None else None

    def daily_amounts(self, query, params, pid, columns, initial=Decimal(0)):
        """同一次扫描累加全局和限额分子。旧库缺 provider_id 时仍可给出全局值。"""
        if pid is not None and 'provider_id' in columns:
            rows = self.conn.execute('SELECT total_cost_usd, provider_id = ? ' + query, (pid, *params))
            total, current = initial, Decimal(0)
            for value, matches in rows:
                amount = _decimal_usd(value)
                total += amount
                if matches:
                    current += amount
            return total, current
        rows = self.conn.execute('SELECT total_cost_usd ' + query, params)
        return sum((_decimal_usd(v) for v, in rows), initial), None

    def today_totals(self, pid, midnight, next_midnight, day, tail):
        if self.rollups and not {'total_cost_usd', 'app_type', 'date'} <= self.rollups:
            return None, None
        total, current = self.daily_amounts(
            "FROM proxy_request_logs WHERE created_at >= ? AND created_at < ? AND app_type = 'claude'",
            (int(midnight), int(next_midnight)), pid, self.logs, tail)
        if self.rollups:
            rollup, provider = self.daily_amounts(
                "FROM usage_daily_rollups WHERE app_type = 'claude' AND date = ?", (day,), pid, self.rollups)
            total += rollup
            current = current + provider if current is not None and provider is not None else None
        return _ledger_sum(total), _ledger_sum(current) if current is not None else None

    def session_amounts(self, sid):
        usage = ['input_tokens', 'output_tokens']
        usage += [k for k in ('cache_read_tokens', 'cache_creation_tokens') if k in self.logs]
        used_sql = ' OR '.join(k + ' > 0' for k in usage)
        for value, used, stamp in self.conn.execute(
                f"SELECT total_cost_usd, {used_sql}, created_at FROM proxy_request_logs "
                "WHERE session_id = ? AND app_type = 'claude'", (sid,)):
            yield _decimal_usd(value), used, stamp

    def candidates(self, sid):
        """返回 (归属明确, 消息 ID 或 None, 用量签名或 None, 时间)。3.x 仅存代理日志。"""
        source = "COALESCE(data_source,'proxy')" if 'data_source' in self.logs else "'proxy'"
        query = f"""SELECT session_id, request_id, created_at, input_tokens, output_tokens,
                           cache_read_tokens, cache_creation_tokens, {source}, status_code
                    FROM proxy_request_logs WHERE app_type='claude'
                    AND (session_id=? OR session_id IS NULL OR session_id='')"""
        for owner, rid, ts, inp, out, cr, cw, source, status in self.conn.execute(query, (sid,)):
            if isinstance(rid, str) and rid.startswith('session:'):
                yield owner == sid, rid[8:], None, ts
            elif source == 'proxy' and num(status) and 200 <= status < 300 and num(ts):
                yield owner == sid, None, (inp, out, cr, cw), ts


# ── 与具体账本无关的匹配和汇总 ─────────────────────────────────────────
def reconcile(ledger, sid, rows):
    """先按明确身份匹配，再按四种用量分组，时间有序的两端一对一消耗。
    每轮从同一快照重放，账单延迟写入、删除或换库都不依赖上轮判定。
    """
    if not rows:
        return {}, 0
    signatures = {tuple(e[U_IN:U_CW+1]) for e in rows.values()}
    proxies = defaultdict(list)
    exact = set()
    unidentified = set()
    unknown = defaultdict(list)
    # 不为每条消息单独查库。空 session 的候选只作风险提示。
    for owned, mid, signature, ts in ledger.candidates(sid):
        if mid is not None:
            if mid in rows:
                (exact if owned else unidentified).add(mid)
        elif signature in signatures:
            dest = proxies if owned else unknown
            dest[signature].append(ts)

    groups = defaultdict(list)
    tail = {}
    uncertain = 0                              # 不确定的消息数（本轮花费只看新增的）
    for mid, e in rows.items():
        if mid in exact:
            continue
        if e[U_TS] < 0 or e[U_INCOMPLETE]:
            uncertain += 1
            tail[mid] = e
        else:
            groups[tuple(e[U_IN:U_CW+1])].append((e[U_TS], mid))
    for key, messages in groups.items():
        # 所有候选的容差相同，先用最早可选账单，给后面的消息留足匹配空间。
        known = deque(sorted(proxies[key]))
        loose = deque(sorted(unknown[key]))
        previous = None
        for ts, mid in sorted(messages):
            low, high = ts - PROXY_DEDUP_WINDOW, ts + PROXY_DEDUP_WINDOW
            for queue in (known, loose):
                while queue and queue[0] < low:
                    queue.popleft()
            if known and known[0] <= high:
                previous = known.popleft()
            else:
                tail[mid] = rows[mid]
                if mid in unidentified or (loose and loose[0] <= high) or (previous is not None and previous >= low):
                    uncertain += 1
    return tail, uncertain


def relay_ledger(db, sid, st, now, midnight, next_midnight):
    """只读快照内计算会话和本地今日金额，全部成功后提交对账状态。"""
    with CCSwitchLedger.open(db) as ledger:
        return aggregate_ledger(ledger, sid, st, now, midnight, next_midnight)


def aggregate_ledger(ledger, sid, st, now, midnight, next_midnight):
    """账本提供候选、会话明细、估价、当前限额和当日合计。读完后才更新断点。"""
    rows = {**st.get('matched', {}), **st['unl']}
    rows = {mid: e for mid, e in rows.items() if e[U_TS] < 0 or e[U_TS] >= now - TAIL_AGE}
    unl, uncertain = reconcile(ledger, sid, rows)
    cost, unpriced = Decimal(0), st.get('anonymous', 0)
    last = turn_since(st, now)
    fresh = recent = Decimal(0)
    for amount, used, stamp in ledger.session_amounts(sid):
        cost += amount
        if type(stamp) in (int, float) and last <= stamp <= now:
            fresh += amount
            if stamp >= int(now) - TURN_LAG:
                recent += amount
        if not amount and used:
            unpriced += 1
    if valid_turn(st.get('turn')):             # 相邻两次采样的区间重叠 TURN_LAG 秒：上次已计入的不再算新发生
        fresh = max(Decimal(0), fresh - turn_amount(st['turn']['recent']))
    tail_today = Decimal(0)
    has_estimate = False
    for mid, e in unl.items():
        c = ledger.estimate(e)
        if c is None:
            unpriced += 1
            continue
        cost += c
        has_estimate = True
        fresh += fresh_amount(st, mid, last, now, ledger.estimate)
        if midnight <= e[U_TS] < next_midnight:
            tail_today += c
    day = time.strftime('%Y-%m-%d', time.localtime(now))
    pid, lim = ledger.current_provider()
    today_global, cur = ledger.today_totals(pid if lim is not None else None,
                                            midnight, next_midnight, day, tail_today)
    if lim is not None and cur is None:
        pid, lim = None, None
    total = _ledger_sum(cost)
    result = {
        'cost': total,
        'estimate': has_estimate,
        'estimated_today': bool(tail_today),
        'fresh': fresh,
        'recent': recent,
        'uncertain': bool(uncertain),
        'uncertain_n': uncertain,
        'unpriced': int(unpriced),
        'today_global': today_global,
        'today_cur': cur,
        'limit': lim,
        'provider_id': pid,
    }
    st['matched'] = {k: v for k, v in rows.items() if k not in unl}
    st['unl'] = unl
    return result


def track(st, key, value, now, epoch=None):
    """把 value 并入 key 追踪器的 EWMA 斜率。所属窗口（epoch）变化、时钟回拨、超过 900 秒没有采样或
    value 回落过半时重新起算；小幅回落只挪基准、不重置。"""
    if not (num(value) and value >= 0 and num(now)):
        return
    hl = TRACK[key][0]
    t = st['trk'].get(key)
    if (t is None or t.get('ep') != epoch or value < t['lv'] * RESET_DROP
            or now < t['t0'] or now < t['lt'] or now - t['lt'] > 900):
        st['trk'][key] = {'ew': 0.0, 'lt': now, 'lv': value, 't0': now, 'ep': epoch, 'changes': []}
        return
    if now > t['lt']:
        # 单次突增不足以代表趋势。仅保留最近两个半衰期内的八次正增量。
        changes = t.get('changes', [])
        if value > t['lv']:
            changes.append([now, value - t['lv']])
        t['changes'] = [v for v in changes[-8:] if now - v[0] <= 2 * hl]
    if value < t['lv']:                        # 小幅回落：这段时间按斜率 0 衰减，再挪基准
        if now > t['lt']:
            t['ew'] *= math.exp(-(now - t['lt']) * math.log(2) / hl)
        t['lt'], t['lv'] = now, value
        return
    if now > t['lt']:
        dt = now - t['lt']
        a = -math.expm1(-dt * math.log(2) / hl)
        # 先算单位时间权重：亚秒内的大额增量先除以 dt 会溢出，污染落盘的 EWMA。
        t['ew'] = (1 - a) * t['ew'] + (a / dt) * (value - t['lv'])
        t['lt'], t['lv'] = now, value


def rate(st, key, now):
    """key 追踪器经偏差校正的速率（单位/秒）；预热未满或时钟异常返回 None。"""
    t = st['trk'].get(key)
    hl, warm = TRACK[key]
    if t is None or now < t['t0'] or t['lt'] < t['t0'] or now - t['t0'] < warm:
        return None
    w = -math.expm1(-(t['lt'] - t['t0']) * math.log(2) / hl)
    if w <= 0:
        return None
    r = t['ew'] / w
    return r if math.isfinite(r) and r >= 0 else None


# ── 本轮花费（12-16 用户裁定，取代 $/h；docs/DECISIONS.md「费用胶囊：本轮花费」）──────────────
# 断点里的可选键 st['turn']（不升 STATE_V：读不出按没有）：从用户发出当前提问起累计的花费。
#   id 提问 ID（stdin 的 prompt_id，首次提问前没有）  base 本轮起点金额（None = 中途接手、无法归属）
#   last 上次见到的金额  t 上次采样时刻  ep 金额口径（stdin / ledger / 本地计价键，变了就丢掉记录）
#   recent 账本里时间戳落在采样前 TURN_LAG 秒内、已计入 last 的金额（下一轮的区间还会扫到，要从 fresh 里扣掉）
#   rise 本轮花费最近一次上涨的采样时刻（可选键：1.7.0 的记录没有；主栏据此让正在花钱的会话亮起来）
#   last_up / last_un 上次见到的未定价 / 不确定消息数  base_up / base_un 本轮起点时的计数
TURN_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
TURN_AMOUNT = re.compile(r'-?[0-9]{1,13}(\.[0-9]{1,40})?')
TURN_MAX = Decimal(10) ** 12                 # 金额上界：超过的不是可信的美元数
TURN_Q = Decimal('0.000000000001')           # 断点里的金额保留 12 位小数
TURN_LAG = 5                                 # 日志行从生成到能读到的最长延迟（秒），见 turn_since
TURN_KEYS = {'id', 'base', 'last', 'recent', 't', 'ep', 'last_up', 'last_un', 'base_up', 'base_un'}


def turn_amount(text):
    """断点里的金额文本 → Decimal；形状不对或超界返回 None。"""
    if not (isinstance(text, str) and TURN_AMOUNT.fullmatch(text)):
        return None
    value = Decimal(text)
    return value if abs(value) < TURN_MAX else None


def valid_turn(r):
    """st['turn'] 的结构校验：认不出就按没有（磁盘数据不可信，约束 9）。"""
    return (isinstance(r, dict) and r.keys() | {'rise'} == TURN_KEYS | {'rise'}
            and num(r.get('rise', 0)) and 0 <= r.get('rise', 0) < TOK_MAX
            and (r['id'] is None or (isinstance(r['id'], str) and TURN_ID.fullmatch(r['id'])))
            and (r['base'] is None or turn_amount(r['base']) is not None)
            and turn_amount(r['last']) is not None and turn_amount(r['recent']) is not None
            and num(r['t']) and 0 <= r['t'] < TOK_MAX
            and isinstance(r['ep'], str) and 0 < len(r['ep']) <= 128 and utf8_ok(r['ep'])
            and all(nn_int(r[k]) and r[k] < TOK_MAX for k in ('last_up', 'last_un', 'base_up', 'base_un')))


def turn_since(st, default=None):
    """本次采样区间的起点（整数秒）= 上次采样时刻再往前 TURN_LAG 秒；没有可用记录返回 default。
    日志行的时间戳早于它落盘的时刻：正好夹在上次读日志与上次采样之间的响应，不留余量会被当成历史补记、漏出本轮。"""
    r = st.get('turn')
    return max(0, int(r['t']) - TURN_LAG) if valid_turn(r) else default


def turn_update(st, pid, cur, epoch, now, fresh=None, unpriced=0, uncertain=0, recent=Decimal(0)):
    """更新 st['turn'] 并返回本轮花费（Decimal）；本轮没有可信的差额时返回 None（隐藏）。
    cur = 当前会话金额；fresh = 其中本次采样区间内新发生的部分（账本 / 本地计价才有，stdin 费用没有）；
    unpriced / uncertain = 当前未定价 / 不确定的消息数。规则：
      - 见到新的 prompt_id：起点 = 上次见到的金额（不是当前金额：没设 refreshInterval 时第一帧已含首个响应的花费）。
      - 没有旧记录：当前没有 prompt_id 就记下金额；有 prompt_id 时只有当前金额为 0 才能以 0 为起点，
        否则本轮不显示、等下一次提问（中途接手的会话无法归属）。
      - 金额回落（重启后重算）：起点随之平移，已算出的本轮花费不变。
      - 历史补记、调价（cur − fresh 高于上次金额的部分）：平移起点，不算进本轮。
      - 口径 ep 变了：丢掉记录。
      - 本轮新增的未定价 / 不确定消息：隐藏（差额偏低）；以前就有的不影响。
    没有 prompt_id 的记录不显示（不知道从哪一问算起）。"""
    if not (cur.is_finite() and 0 <= cur < TURN_MAX):
        return None
    cur = cur.quantize(TURN_Q)
    if fresh is not None:
        fresh = fresh.quantize(TURN_Q)
    rec = st.get('turn')
    rise = 0
    if not valid_turn(rec) or rec['ep'] != epoch:
        if pid is None:
            base, bu, bc = cur, unpriced, uncertain
        elif cur == 0:
            base, bu, bc = Decimal(0), 0, 0
        else:
            base, bu, bc = None, 0, 0
        ident = pid
    else:
        last = turn_amount(rec['last'])
        base = None if rec['base'] is None else turn_amount(rec['base'])
        if cur < last:                           # 重启后重算：起点跟着掉，已算出的本轮花费不变
            if base is not None:
                base -= last - cur
            last = cur
        if fresh is not None and (cur - fresh) > last:     # 历史补记 / 调价：不算进本轮
            bump = (cur - fresh) - last
            last += bump
            if base is not None:
                base += bump
        if pid is not None and pid != rec['id']:           # 新的提问：从上次见到的金额算起
            base, bu, bc = last, min(rec['last_up'], unpriced), min(rec['last_un'], uncertain)
        else:
            bu, bc = min(rec['base_up'], unpriced), min(rec['base_un'], uncertain)
        ident = pid if pid is not None else rec['id']
        rise = now if cur > last else rec.get('rise', 0)
    st['turn'] = {'id': ident, 'base': None if base is None else format(base, 'f'), 'last': format(cur, 'f'),
                  'recent': format(recent.quantize(TURN_Q), 'f'), 't': now, 'ep': epoch, 'last_up': unpriced, 'last_un': uncertain, 'base_up': bu, 'base_un': bc,
                  'rise': rise}
    if ident is None or base is None or unpriced > bu or uncertain > bc or cur < base:
        return None
    return cur - base


def hit_totals(st, pend, total):
    """会话命中率的 (缓存读, 总输入, 是否剔除过消息)；算不出时总输入为 0。"""
    read, tin = st['cr'], st['in'] + st['cw'] + st['cr']
    unknown = st['unknown_reads']
    if not unknown:
        return read, tin, False
    if unknown * HIT_GAP > total:
        return 0, 0, False
    # 缺口消息的已知计数也在累计量里，整条扣掉：只扣读取量会让比例偏低。
    for mid, mask in st['missing'].items():
        if not mask & INPUT_BITS:
            continue
        inp, _, cw, cr, flag = (pend.get(mid) or st['history'][mid])[0]
        if flag:
            unknown -= 1
            read -= cr
            tin -= inp + cw + cr
    return (read, tin, True) if unknown == 0 else (0, 0, False)


def dur(sec):
    sec = int(sec)
    if sec < 60:
        return f'{sec}s'
    if sec < 3600:
        return f'{sec // 60}m'
    if sec < 86400:
        return f'{sec // 3600}h{sec % 3600 // 60:02d}m'
    return f'{sec // 86400}d{sec % 86400 // 3600}h'


def pace(used, cap, left, rates, th, urgent, *, deadline=None):
    """额度节奏 → (等级, 用完倒计时)。used/cap 同单位；left = 距重置秒数；
    rates = 可得的速率列表（单位/秒），取最大者外推；分级见文档第 5 条。"""
    if cap <= 0:
        return 'ok', '-'
    if used >= cap:
        return 'bad', EXHAUSTED
    high = Decimal(str(used)) * 100 >= Decimal(str(cap)) * Decimal(str(th[1]))
    r = max(rates, default=0)
    # 直接比较两个时长，避免使用量接近上限时，加法舍入把重置后的用尽时间提前。
    eta_s = float(cap - used) / r if r > 0 else None
    if eta_s is not None and eta_s > left:
        eta_s = None
    if eta_s is not None and deadline is not None:
        output, key, sampled = deadline
        output[key] = str(math.ceil(sampled + eta_s))
    if eta_s is not None and eta_s < urgent:
        lvl = 'bad'
    elif high:
        lvl = 'high'
    elif eta_s is not None:
        lvl = 'warn'
    else:
        lvl = 'ok'
    return lvl, dur(eta_s) if eta_s is not None else '-'


def window_pace(st, key, used, cap, left, el, minel, recent, now, th, output=None):
    """额度窗口的节奏 → (等级, 用完倒计时)。速率取「窗口均速」（已用 ÷ 窗口已过 el 秒，el 不足
    minel 不算——刚开窗时一笔就能外推成很快用完）与 key 追踪器的近期速率（recent 时）两者，交给 pace。"""
    if recent:
        changes = st['trk'].get(key, {}).get('changes', [])
        deltas = [v for when, v in changes if 0 <= now - when <= 2 * TRACK[key][0]]
        recent = len(deltas) >= 2 and max(deltas) <= 0.9 * sum(deltas)
    average = float(used) / el if el >= minel and used > 0 else None
    latest = rate(st, key, now) if recent else None
    # Only recent pace predicts exhaustion. Wait for three increases spanning a minute.
    if (0 < used < cap and latest and average and average * left < float(cap - used) <= latest * left):
        samples = [t for t, v in changes if 0 <= now - t <= 2 * TRACK[key][0]]
        if len(samples) < 3 or samples[-1] - samples[0] < 60:
            return 'warn', 'risk'
    rates = [x for x in (average, latest) if x is not None]
    field = 'deta' if key == 'day' else key + 'eta'
    return pace(used, cap, left, rates, th, URGENT[key],
                deadline=(output, field, now) if output is not None else None)


def forecast(st, kind, pct, reset, now, th, output):
    """预测百分比窗口。在线状态栏和离线历史回放共用同一算法。"""
    key = kind if kind in WINDOW else 'sp'
    win, minel, recent = WINDOW[kind] if key != 'sp' else SP_WINDOW[kind]
    if win is None:
        try:
            from calendar import monthrange
            previous = time.gmtime(reset - 1)
            win = monthrange(previous.tm_year, previous.tm_mon)[1] * 86400
        except (ValueError, OverflowError, OSError):
            win = 0
    left = min(reset - now, win)
    if kind == 'q5':
        return q5_pace(st, pct, left, win - left, now, th, output)
    return window_pace(st, key, pct, 100, left, win - left, minel, recent, now, th, output)


def q5_recent_rate(st, now):
    """5h 近期速率（%/秒）；不可信返回 None。可信 = 最近两个半衰期内正增量 ≥ Q5_STEPS 次、首末跨度
    ≥ Q5_SPAN 秒、没有哪一次占总增量的 90% 以上，且 rate() 有值。"""
    t = st['trk'].get('q5') or {}
    seen = [(when, v) for when, v in t.get('changes', [])
            if when <= now + QUOTA_SKEW and now - when <= 2 * TRACK['q5'][0]]
    if len(seen) < Q5_STEPS or seen[-1][0] - seen[0][0] < Q5_SPAN:
        return None
    if max(v for _, v in seen) > 0.9 * sum(v for _, v in seen):
        return None
    return rate(st, 'q5', now)


def q5_pace(st, used, left, el, now, th, output=None):
    """5h 额度的节奏 → (等级, 用完倒计时)（12-16 用户裁定，docs/DECISIONS.md「5h 预测更保守」）。
    已用 < Q5_MIN_USED 不预测，等级只由百分比定。近期速率可信时只外推 Q5_HORIZON 秒，之后按窗口均速：
    base = 已用 ÷ max(已过秒数, Q5_AVG_MIN)，hi = max(近期速率, base)；hi × 外推时长够用完就按 hi，
    否则 Q5_HORIZON + 其余额度 ÷ base。不可信时只用窗口均速（窗口已过 ≥ Q5_AVG_MIN 秒才有）。
    折成一个等效速率交给 pace（分级、绝对时刻都在那里）；比重置早不到 Q5_MARGIN 秒的不报；5h 不输出 risk（「偏快」）。"""
    rates = []
    if Q5_MIN_USED <= used < 100:
        need = 100 - used
        latest = q5_recent_rate(st, now)
        if latest is not None:
            base = used / max(el, Q5_AVG_MIN)
            hi = max(latest, base)
            eta = need / hi if hi * Q5_HORIZON >= need else Q5_HORIZON + (need - hi * Q5_HORIZON) / base
            rates = [need / eta]
        elif el >= Q5_AVG_MIN:
            rates = [used / el]
    return pace(used, 100, left - Q5_MARGIN, rates, th, URGENT['q5'],
                deadline=(output, 'q5eta', now) if output is not None else None)


# ── 账号级额度共享（12-16）──────────────────────────────────────────────
# 5h / 7d 额度是账号级的，但每个会话只在自己收到 API 响应时才从 stdin 拿到新读数：同一时刻各会话
# 显示 24 / 25 / 29 / 30%，空闲会话一醒来一次跳十几个点，进了自己的 EWMA 追踪器。共享文件
# $TMP/claude-sl-quota-<7d 重置时刻>.cache 一行 tab 分隔：5h 重置 / 5h 百分比 / 7d 百分比（没有 5h 时
# 前两项写 -）。7d 的 resets_at 充当账号标识。读写都在锁（claude-sl-quota-<…>.lock，flock）里；
# 拿不到锁 / 读写失败 / 文件是符号链接或目录 → 静默用本会话的 raw，行为同没有这个功能。
# 第二行（可选）是 5h 追踪器（JSON，见 quota_tracker_parse）：各会话用同一份追踪器，预测才一致；
# 第一行的格式一个字不变（bash 侧与旧版助手只读第一行）。第二行按不可信数据处理，坏了按没有。
QUOTA_RESET = re.compile(r'[1-9][0-9]{0,11}')
QUOTA_PCT = re.compile(r'100(\.0{1,3})?|[0-9]{1,2}(\.[0-9]{1,3})?')
QUOTA_RAW = re.compile(r'[0-9.eE+,-]{1,64}')
QUOTA_LINE_MAX = 64            # 共享文件一行的长度上限；bash 侧只读这么多
QUOTA_LOCK_WAIT = 1.0          # 等锁的上限（秒）；等不到就用 raw，不能卡住后台刷新
QUOTA_FILE_MAX = 1024          # 整个共享文件（含第二行追踪器）的长度上限；超了只认第一行
QUOTA_R5_MAX = WINDOW['q5'][0] + 600   # 5h 重置时刻最多晚于现在这么多秒（留 10 分钟时钟误差）；更晚的不可信，不共享
QUOTA_SKEW = 10                # 共享追踪器的时刻比本进程的 now 晚不超过这么多秒，按「同一时刻」处理（见 quota_merge）
Q_MILLI = Decimal('0.001')


def quota_pair(text):
    """'<已用%>,<resets_at>' → (已用, 重置, 重置原文)；不是一对有限数返回 None。"""
    try:
        vals = [float(x) for x in text.split(',')]
    except (AttributeError, ValueError):
        return None
    if len(vals) != 2 or not all(math.isfinite(x) for x in vals):
        return None
    return vals[0], vals[1], text.split(',')[1].strip()


def quota_trunc(text):
    """百分比原文 → 截断到三位小数的 Decimal。截断（而不是四舍五入）：整数取整的分界 x.5 在三位小数上
    精确可表，截断不会越过它，共享值与 raw 取整出同一个整数（29.4999 不能变成 29.5）。"""
    return min(max(Decimal(text), Decimal(0)), Decimal(100)).quantize(Q_MILLI, rounding=ROUND_DOWN)


def quota_text(d):
    t = format(d, 'f')
    return t.rstrip('0').rstrip('.') if '.' in t else t


def quota_reset(text, now):
    """重置时刻原文 → 整数；不是合法的未过期整数时刻返回 None。"""
    return int(text) if QUOTA_RESET.fullmatch(text) and int(text) > now else None


def quota_tracker_parse(text):
    """共享文件第二行 → track() 用的追踪器 dict；形状不对、数值越界或超长返回 None（按没有）。
    形状：{"ew":%/秒,"lt":时刻,"lv":已用%,"t0":起算时刻,"ep":5h 重置时刻,"ch":[[时刻,增量],…最多 8 个]}。"""
    if len(text) > QUOTA_FILE_MAX:
        return None
    try:
        d = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(d, dict) or d.keys() != {'ew', 'lt', 'lv', 't0', 'ep', 'ch'}:
        return None
    ew, lt, lv, t0, ep, ch = (d[k] for k in ('ew', 'lt', 'lv', 't0', 'ep', 'ch'))
    if not all(num(x) for x in (ew, lt, lv, t0, ep)):
        return None
    if not (0 <= ew <= 100 and 0 < t0 <= lt < TOK_MAX and 0 <= lv <= 100 and 0 < ep < TOK_MAX):
        return None
    if not isinstance(ch, list) or len(ch) > 8:
        return None
    for pair in ch:
        if not (isinstance(pair, list) and len(pair) == 2 and all(num(x) for x in pair)
                and t0 <= pair[0] <= lt and 0 < pair[1] <= 100):
            return None
    return {'ew': float(ew), 'lt': float(lt), 'lv': float(lv), 't0': float(t0), 'ep': ep,
            'changes': [[float(a), float(b)] for a, b in ch]}


def quota_tracker_text(t):
    return json.dumps({'ew': t['ew'], 'lt': t['lt'], 'lv': t['lv'], 't0': t['t0'], 'ep': t['ep'],
                       'ch': t.get('changes', [])}, separators=(',', ':'), allow_nan=False)


def read_quota_file(path):
    """共享文件 → (5h 重置 | None, 5h 百分比 | None, 7d 百分比, 5h 追踪器 | None)；不存在或第一行不合法 → None。
    第二行不合法或文件超长只是没有追踪器，第一行照用。
    不是本人的普通文件（符号链接 / 目录 / FIFO / 别人的文件）抛 OSError：调用方放弃共享、不写。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise OSError('unsafe quota file')
        data = f.read(QUOTA_FILE_MAX + 1)
    lines = data.split(b'\n')
    first = lines[0]
    if len(first) > QUOTA_LINE_MAX:
        return None
    try:
        fields = first.decode('ascii').split('\t')
    except UnicodeDecodeError:
        return None
    if len(fields) != 3:
        return None
    r5, p5, p7 = fields
    if not QUOTA_PCT.fullmatch(p7) or (r5 == '-') != (p5 == '-'):
        return None
    if r5 != '-' and not (QUOTA_RESET.fullmatch(r5) and QUOTA_PCT.fullmatch(p5)):
        return None
    tracker = None
    if len(data) <= QUOTA_FILE_MAX and len(lines) == 3 and lines[2] == b'':   # 第一行 + 第二行，各以换行结尾
        try:
            tracker = quota_tracker_parse(lines[1].decode('ascii'))
        except UnicodeDecodeError:
            pass
    return (None if r5 == '-' else int(r5), None if p5 == '-' else Decimal(p5), Decimal(p7), tracker)


def quota_merge_pct(shared, raw, last):
    """同一窗口内合并百分比（Decimal，已截断）：返回 True = 用 raw，False = 用共享值。
    - 第一次见到（没有上次记录）：只有更大才胜出——刚启动的会话带着旧读数，不能把共享值拉低。
    - 没变：用共享值（空闲会话跟着别人走）。
    - 变了：比自己上次见到的还小 → raw 胜出（中途升级套餐 / 重置修正，允许变小）；不小于共享值 → raw 胜出；
      介于两者之间（比自己上次大、却低于共享值）说明共享值是更新的读数：自己的响应早于别人的、
      后台发布却晚了一步，此时让 raw 胜出会把别人刚发布的值退回去。"""
    if shared is None:
        return True
    if last is None:
        return raw > shared
    if raw == last:
        return False
    return raw < last or raw >= shared


def quota_locked(path):
    """持有共享文件的 flock（O_NOFOLLOW 打开本人的普通锁文件，最多等 QUOTA_LOCK_WAIT 秒）；
    返回已加锁的 fd，拿不到返回 None。关闭 fd 即释放。"""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise OSError('unsafe quota lock')
        deadline = time.monotonic() + QUOTA_LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    except BaseException:
        os.close(fd)
        raise


def quota_write(path, r5, p5, p7, tracker=None):
    fd, tmp = mkstemp(TMP, '.claude-sl-quota.')
    try:
        with os.fdopen(fd, 'w', encoding='ascii') as f:
            f.write(f"{'-' if r5 is None else r5}\t{'-' if p5 is None else quota_text(p5)}\t{quota_text(p7)}\n")
            if tracker:
                f.write(quota_tracker_text(tracker) + '\n')
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def quota_merge(st, kv, now):
    """本会话的 q5 / q7 与共享文件合并 → ({键: [已用, 重置, 重置原文]}, q5 追踪器是否已喂过)。
    前者是有效值，没有读数的键不在。
    不共享（没有合法的未过期 7d 重置时刻、没有 flock、拿不到锁、读写失败）时有效值就是 raw。
    规则（合并在锁里）：
      q5：重置时刻更晚的窗口胜出（本会话的 5h 窗口已过期、别的会话已进入新窗口时，本会话也跟到新窗口；
          此时 bash 侧传 q5=expired）；同一窗口内按 quota_merge_pct。
      q7：同一把钥匙（文件名里的重置时刻）下，同样按 quota_merge_pct。
    断点里的 st['qraw'] 记着本会话上一次见到的 raw（[重置原文, 百分比原文]），只在合并成功后更新。"""
    raw = {k: quota_pair(kv.get(k)) for k in ('q5', 'q7')}
    out = {k: list(v) for k, v in raw.items() if v}
    r7 = quota_reset(raw['q7'][2], now) if raw['q7'] else None
    if r7 is None or fcntl is None:
        return out, False
    try:
        lock_fd = quota_locked(os.path.join(TMP, f'claude-sl-quota-{r7}.lock'))
    except (OSError, ValueError):
        return out, False
    try:
        path = os.path.join(TMP, f'claude-sl-quota-{r7}.cache')
        shared = read_quota_file(path)                    # 不安全的占位抛 OSError：放弃共享
        sr5, sp5, sp7, strack = shared if shared else (None, None, None, None)
        if sr5 is not None and sr5 > now + QUOTA_R5_MAX:     # 「更晚的窗口胜出」会让假窗口一直粘着
            sr5 = sp5 = strack = None
        seen = st.get('qraw') if isinstance(st.get('qraw'), dict) else {}

        def last_of(k, reset_text):                        # 本会话上次见到的 raw（同一窗口才算）
            v = seen.get(k)
            if isinstance(v, list) and len(v) == 2 and v[0] == reset_text and isinstance(v[1], str):
                try:
                    return quota_trunc(v[1])
                except (InvalidOperation, ValueError):
                    return None
            return None

        # 7d
        _, reset7, text7 = raw['q7']
        u7 = quota_trunc(kv['q7'].split(',')[0].strip())
        if sp7 is not None and not quota_merge_pct(sp7, u7, last_of('q7', text7)):
            out['q7'] = [float(sp7), reset7, text7]
            n7 = sp7
        else:
            n7 = u7
        # 5h
        n5r, n5p = sr5, sp5
        q5 = raw['q5']
        r5 = quota_reset(q5[2], now) if q5 else None
        gone = kv.get('q5') == 'expired' or (q5 is not None and QUOTA_RESET.fullmatch(q5[2]) and r5 is None)
        if r5 is not None and r5 <= now + QUOTA_R5_MAX:
            u5 = quota_trunc(kv['q5'].split(',')[0].strip())
            if sr5 is None or r5 > sr5:
                n5r, n5p = r5, u5
            elif r5 < sr5:                                  # 本会话还在旧窗口：跟到共享的新窗口
                out['q5'] = [float(sp5), float(sr5), str(sr5)]
            elif quota_merge_pct(sp5, u5, last_of('q5', q5[2])):
                n5p = u5
            else:
                out['q5'] = [float(sp5), q5[1], q5[2]]
        elif gone and sr5 is not None and sr5 > now:
            out['q5'] = [float(sp5), float(sr5), str(sr5)]
        # 5h 追踪器：有效的 5h 重置就是共享文件里的窗口时才共享（追踪器的 ep 与它同值）
        eff5, track5 = out.get('q5'), None
        if eff5 and n5r is not None and eff5[2] == str(n5r):
            scratch = {'trk': {}}
            at = now
            if strack:
                scratch['trk']['q5'] = dict(strack, changes=[list(c) for c in strack['changes']])   # track 就地改，留着原件好比较
                if 0 < strack['lt'] - now <= QUOTA_SKEW:
                    at = strack['lt']
            track(scratch, 'q5', eff5[0], at, epoch=eff5[1])
            track5 = scratch['trk'].get('q5')
        keep = track5 or strack
        if shared is None or (n5r, n5p, n7) != (sr5, sp5, sp7) or keep != strack:
            quota_write(path, n5r, n5p, n7, keep)
        record = st['qraw'] if isinstance(st.get('qraw'), dict) else {}
        for k in ('q5', 'q7'):
            if raw[k]:
                record[k] = [raw[k][2], kv[k].split(',')[0].strip()]
        st['qraw'] = record
        if track5:
            st.setdefault('trk', {})['q5'] = track5
    except Exception:
        return {k: list(v) for k, v in raw.items() if v}, False
    finally:
        os.close(lock_fd)
    return out, track5 is not None


def quota_effective(st, kv, now):
    """quota_merge 的有效值，并把 5h 有效值喂进 st['trk']['q5']（共享追踪器喂过就不再喂第二遍）。"""
    out, fed = quota_merge(st, kv, now)
    if 'q5' in out and not fed:
        st.setdefault('trk', {})
        track(st, 'q5', out['q5'][0], now, epoch=out['q5'][1])
    return out


def day_bounds(now):
    """→ (本地今天零点, 本地明天零点)。夏令时切换那天不是 86400 秒，明天零点要单独算
    （mktime 会把 tm_mday + 1 的溢出规整到下个月）。"""
    lt = time.localtime(now)
    return (time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)),
            time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1)))


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def nn_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def valid_usage_row(row):
    return (isinstance(row, list) and len(row) == 8
            and isinstance(row[U_MODEL], str) and utf8_ok(row[U_MODEL])
            and all(nn_int(row[i]) and row[i] < TOK_MAX for i in range(U_IN, U_CW1 + 1))
            # SQLite's timestamp binding must stay representable.
            and type(row[U_TS]) is int and abs(row[U_TS]) < TOK_MAX
            and type(row[U_INCOMPLETE]) is int and row[U_INCOMPLETE] in (0, 1))


def valid_state(d):
    """状态文件的结构校验：认不出本程序写出的形状就整份丢弃、从头重扫。

    写回是原子替换，正常路径产不出坏形状；这里挡的是手工编辑、磁盘异常，以及将来
    改了结构却忘升 STATE_V——那时的坏形状会让下面每一轮都抛异常：同步路径只看到
    「助手没有输出」，于是该会话永久不出数，且没有任何提示。重扫最多多花几秒。
    摘要相符的断点不走这里（见 state_ok）：只改字段形状、不加键时没有兜底，必须升 STATE_V。"""
    if not isinstance(d, dict) or d.get('v') != STATE_V or not EMPTY.keys() <= d.keys():
        return False
    if not nn_int(d.get('day_verify', 0)):
        return False
    if d.get('ledger_db') is not None and not isinstance(d.get('ledger_db'), str):
        return False
    if not all(nn_int(d[k]) and d[k] < SUM_MAX for k in KEYS) or not nn_int(d['comp']):
        return False
    files = d['files']
    if not isinstance(files, dict):
        return False
    for p, fs in files.items():
        if not (isinstance(p, str) and isinstance(fs, dict)
                and nn_int(fs.get('off')) and nn_int(fs.get('fp'))
                and nn_int(fs.get('msgs')) and 'last_id' in fs
                and ((fs['msgs'] == 0 and fs['last_id'] is None)
                     or (fs['msgs'] > 0 and isinstance(fs['last_id'], str) and fs['last_id']))):
            return False
    pend = d['pend']
    if not isinstance(pend, list) or len(pend) > PEND_KEEP:
        return False
    pending_ids = set()
    pending_totals = [0] * len(KEYS)
    if not isinstance(d['history'], dict) or not isinstance(d['missing'], dict):
        return False
    if any(not nn_int(mask) or mask & ~ALL_BITS for mask in d['missing'].values()):
        return False
    for e in chain(pend, d['history'].items()):                             # [message.id, [四列用量和读取量缺失标记, stop_reason]]
        if not (isinstance(e, (list, tuple)) and len(e) == 2 and isinstance(e[0], str) and e[0]
                and isinstance(e[1], list) and len(e[1]) == 2
                and isinstance(e[1][1], bool)
                and isinstance(e[1][0], list) and len(e[1][0]) == len(KEYS)
                and all(nn_int(x) and x < TOK_MAX for x in e[1][0]) and e[1][0][4] <= 1):
            return False
        if e[0] in pending_ids:
            return False
        pending_ids.add(e[0])
        for i, value in enumerate(e[1][0]):
            pending_totals[i] += value
    # 去重替换会从累计量扣回旧块。仍在队列里的用量必须已经包含在累计量中。
    if files and sum(fs['msgs'] for fs in files.values()) != len(pending_ids):
        return False
    if not isinstance(d['origins'], dict) or not d['origins'].keys() <= pending_ids:
        return False
    if any(not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v) for v in d['origins'].values()):
        return False
    if not d['missing'].keys() <= pending_ids:
        return False
    if any(value > d[key] for key, value in zip(KEYS, pending_totals)):
        return False
    trk = d['trk']
    if not isinstance(trk, dict):
        return False
    for t in trk.values():                     # track() / rate() 直接取这四个键
        if not (isinstance(t, dict) and all(num(t.get(x)) for x in ('ew', 'lt', 'lv', 't0'))
                and t['lt'] >= t['t0'] and t['lv'] >= 0):
            return False
        changes = t.get('changes', [])
        if not isinstance(changes, list) or len(changes) > 8 or not all(
                isinstance(pair, list) and len(pair) == 2 and all(num(x) for x in pair)
                and pair[1] > 0 for pair in changes):
            return False
    timestamps = d['anonymous_ts']
    if (not isinstance(timestamps, list) or len(timestamps) != d['anonymous']
            or any(t is not None and (type(t) is not int or abs(t) >= TOK_MAX) for t in timestamps)):
        return False
    unl = d['unl']
    if (not isinstance(unl, dict) or not isinstance(d['matched'], dict) or not nn_int(d['anonymous'])
            or unl.keys() & d['matched'].keys() or not isinstance(d['zero_meta'], dict)):
        return False
    for mid, meta in d['zero_meta'].items():
        if (mid not in pending_ids or mid in unl or mid in d['matched']
                or not isinstance(meta, list) or len(meta) != 2
                or not isinstance(meta[0], str) or len(meta[0]) > MODEL_MAX or not utf8_ok(meta[0])
                or (meta[1] is not None and (type(meta[1]) is not int or abs(meta[1]) >= TOK_MAX))):
            return False
    for mid, row in chain(unl.items(), d['matched'].items()):               # 按位置存 8 列，见 U_*
        if not (mid in pending_ids and mid in d['origins'] and utf8_ok(mid) and valid_usage_row(row)):
            return False
    changes = d.get('cost_changes', {})
    if not isinstance(changes, dict) or not changes.keys() <= pending_ids:
        return False
    for entries in changes.values():
        if not isinstance(entries, list) or any(
                not (isinstance(entry, list) and len(entry) == 3
                     and nn_int(entry[0]) and entry[0] < TOK_MAX
                     and all(row is None or valid_usage_row(row) for row in entry[1:]))
                for entry in entries):
            return False
    return True


def main():
    if len(sys.argv) < 3:
        return
    if sys.argv[1] == '--provider-state':
        return provider_probe(sys.argv[2])
    # 文件路径保留系统编码。sid 来自 jq 的 UTF-8，在控制字符校验、断点命名和查账前统一解码。
    path, sid = sys.argv[1], argv_text(sys.argv[2])
    if not os.path.isabs(path):
        # doctor 与缓存清理可能从别的目录运行。保留路径内的符号链接及 .. 语义。
        path = os.path.join(os.getcwd(), path)
    kv = dict(a.split('=', 1) for a in sys.argv[3:] if '=' in a)

    def nums(k):
        try:
            vals = [float(x) for x in kv[k].split(',')]
        except (KeyError, ValueError):
            return None
        return vals if all(math.isfinite(x) for x in vals) else None

    cost_v = nums('cost')
    cost = cost_v[0] if cost_v and cost_v[0] >= 0 else None
    th_v = nums('th')
    th = th_v if th_v and len(th_v) >= 2 else [50, 80]
    local = kv.get('local')
    relay_path = None if local else kv.get('relay')
    db = relay_path if relay_path and os.path.isfile(relay_path) else None
    if not os.path.isfile(path) or not sid or re.search(r'[\x00-\x1f\x7f-\x9f]', sid):
        return
    skey = session_key(sid)
    hashed = skey.startswith('_h')
    state_path = os.path.join(TMP, f'claude-statusline-{skey}.json')
    st = new_state()
    try:
        # 与 bash 侧同一条：只读本人的普通文件，不跟随符号链接（O_NOFOLLOW）。
        loaded = read_checkpoint(state_path)
        if state_ok(loaded) and (not hashed or loaded.get('sid') == sid):
            st = loaded
    except Exception:
        pass
    file_stats = {p: os.stat(p) for p in transcript_files(path)}
    # 路径移走但旧文件仍在，或首次接入账本时，旧游标不再代表这次要统计的文件与尾部。
    ledger_key = local or db
    rebuild_ledger = ledger_key and (ledger_key != st.get('ledger_db') or st.get('ledger_v') != 2)
    if not st['files'].keys() <= file_stats.keys() or rebuild_ledger:
        st = new_state()
    for p, info in file_stats.items():         # 约束 6：替换、变短或游标处的内容变化 → 整体重扫
        fs = st['files'].get(p)
        if fs and not checkpoint_matches(p, info, fs):
            st = new_state()
            break
    st.pop('touched', None)                    # 旧断点残留的键（PR #1 后只写不读），读入后丢掉
    if hashed:
        st['sid'] = sid
    st['ledger_db'] = ledger_key
    if ledger_key:
        st['ledger_v'] = 2
    pend = OrderedDict(st['pend'])

    scan_budget = ScanBudget()
    caught_up = True
    for p, info in file_stats.items():
        if not scan_file(p, info, st, pend, state_path, scan_budget, p == path, bool(ledger_key)):
            caught_up = False
            break

    now = time.time()
    midnight, next_midnight = day_bounds(now)
    relay = None
    data_root = Path(kv.get('data') or os.path.join(TMP, 'usage'))
    if (not local or not caught_up) and (data_root / 'today.json').exists():
        try:
            module = history_module()
            with module['exclusive'](data_root):
                module['expire'](data_root, Path(TMP), now)
        except (OSError, ValueError, KeyError, TypeError, IndexError, ImportError, RecursionError):
            pass
    if local and caught_up:
        try:
            relay, (midnight, next_midnight) = local_accounting(
                st, now, kv, scan_budget, hashlib.sha256(os.fsencode(path)).hexdigest())
        except (ValueError, OSError, TypeError, KeyError, IndexError, ArithmeticError,
                ImportError, AttributeError, RecursionError):
            relay = None
    elif db and caught_up:
        try:
            relay = relay_ledger(db, sid, st, now, midnight, next_midnight)
        except Exception:
            relay = None
    pid = kv.get('pid')
    pid = pid if pid and TURN_ID.fullmatch(pid) else None
    turn = None                                # 本轮花费；没有可信的差额就不输出
    st['trk'].pop('cost', None)                # 旧断点里 $/h 的追踪器（已删），读入后丢掉
    if relay:
        # 历史账单补记、价格修正不属于本轮：fresh 只含本次采样区间内新发生的部分
        epoch = local or 'ledger'
        turn = turn_update(st, pid, Decimal(str(relay['cost'])), epoch, now, relay['fresh'],
                           relay['unpriced'], relay['uncertain_n'], relay.get('recent', Decimal(0)))
        if local and relay['partial']:
            st['trk'].pop('day', None)
        # 本轮已追平并计入追踪器：早于本轮的修正时刻不会再落进下一轮的区间
        if 'cost_changes' in st:
            changes = {k: [entry for entry in entries if entry[0] > now]
                       for k, entries in st['cost_changes'].items()}
            st['cost_changes'] = {k: entries for k, entries in changes.items() if entries}
        if relay['limit'] is not None and relay['today_cur'] is not None:
            # 供应商切换 = 新窗口：epoch 带上 provider_id，避免把两家的速率混在一起
            # 今日按类别汇总时，类别变了就是另一个总体：epoch 带上类别，不把两类的差额当增速
            track(st, 'day', float(relay['today_cur']), now,
                  epoch=f"{int(midnight)}:{local or relay['provider_id']}"
                        + (f":{relay['category']}" if relay.get('category') else ''))
    elif cost is not None and not (relay_path or local):          # 中转站模式下不改喂 stdin 费用（口径不同）
        turn = turn_update(st, pid, Decimal(str(cost)), 'stdin', now)
    spv = kv.get('sp', '').split(',')
    sp = None
    if len(spv) == 3 and spv[2] in SP_WINDOW:
        try:
            s0, s1 = float(spv[0]), float(spv[1])
            if math.isfinite(s0) and math.isfinite(s1) and s0 >= 0:
                sp = (s0, s1, spv[2])
        except ValueError:
            sp = None
    if sp and SP_WINDOW[sp[2]][2]:
        track(st, 'sp', sp[0], now, epoch=sp[1])
    # 额度先与别的会话合并（账号级共享，见 quota_effective），追踪器与预测都用有效值与有效重置时刻
    quota = quota_effective(st, kv, now)             # 5h 的追踪器也在里面喂（resets_at 变了 = 新窗口）
    save(state_path, st)

    if not caught_up:
        return                                 # 未追平不出数（约束 2）
    d = {'in': fmt(st['in'] + st['cw'] + st['cr']), 'out': fmt(st['out']),
         'turn': ledger_amount(turn) if turn is not None else '-',
         'turnat': str(int(st['turn']['rise'])) if turn else '-',
         'turnid': st['turn']['id'] if turn is not None else '-', 'comp': str(st['comp'])}
    for k in ('q5', 'q7'):
        if k not in quota or quota[k][1] <= now:
            d[k + 'lv'] = d[k + 'out'] = d[k + 'reset'] = '-'
            continue
        used, resets, d[k + 'reset'] = quota[k]       # 窗口标识：沿用渲染器传来的原文（用共享窗口时是共享的）
        d[k + 'lv'], d[k + 'out'] = forecast(st, k, used, resets, now, th, d)
    for k in ('q5', 'q7'):                       # 本会话本轮见到的 raw：渲染侧据此判断 stdin 是否比缓存新
        if quota_pair(kv.get(k)) and QUOTA_RAW.fullmatch(kv[k].strip()):
            d[k + 'raw'] = kv[k].strip()
    if relay and relay['limit'] is not None and relay['today_cur'] is not None:
        used, cap = relay['today_cur'], relay['limit']
        # 窗口均速 = 供应商今日已用 ÷ 自零点以来时长（文档 5）。近期速率只用 day 追踪器，不并会话费用：
        # 它可能来自其它供应商或 '_session'，与当前供应商限额不是同一总体
        d['dlv'], d['dout'] = window_pace(st, 'day', used, cap, next_midnight - now, now - midnight,
                                          1800, True, now, th, d)
    else:
        d['dlv'] = d['dout'] = '-'
    d['rdate'] = time.strftime('%Y%m%d', time.localtime(now)) if relay else '-'
    d['rglobal'] = ledger_amount(relay['today_global']) if relay and relay['today_global'] is not None else '-'
    d['runcertain'] = '1' if relay and relay['uncertain'] else '-'
    if relay:
        d['rsource'] = local or 'ccswitch'
        d['rest'] = 'estimate' if local else ('mixed' if relay['estimate'] else 'ledger')
        d['rgest'] = 'estimate' if local or relay['estimated_today'] else 'ledger'
        if local:
            if relay['state']:
                d['rstate'] = relay['state']
            d['rend'] = str(int(next_midnight))
            if relay.get('alert'):
                d['ralert'] = relay['alert']
        if relay.get('partial'):
            d['rpartial'] = 'day'
        if relay.get('unknown'):
            d['rpartial'] = 'both' if relay.get('partial') else 'unknown'
        d['rcost'], d['runpriced'] = ledger_amount(relay['cost']), str(relay['unpriced'])
        cur_ok = relay['limit'] is not None and relay['today_cur'] is not None
        shown = relay['today_cur'] if cur_ok else relay['today_global']
        d['rtoday'] = ledger_amount(shown) if shown is not None else '-'
        d['rlimit'] = ledger_amount(relay['limit']) if relay['limit'] is not None else '-'
    else:
        d['rcost'] = d['runpriced'] = d['rtoday'] = d['rlimit'] = '-'
        if local:
            d['rstate'] = 'error'
            d['rsource'] = local
    tin = st['in'] + st['cw'] + st['cr']
    read, known, partial = hit_totals(st, pend, len(pend) + len(st['history']))
    if known:
        # 完整与紧凑写法各自从 token 整数比计算，避免先到一位小数再到整数的二次进位。
        tenths = (read * 1000 + known // 2) // known
        d['hit'] = f'{tenths // 10}.{tenths % 10}'
        d['hit0'] = str((read * 100 + known // 2) // known)
    else:
        d['hit'] = d['hit0'] = '-'
    d['hitpart'] = '1' if known and partial else '-'
    if sp and sp[1] > now:                     # 网关花费限额（百分比口径，cap = 100）
        d['spwindow'] = f'{spv[1].strip()},{sp[2]}'
        d['splv'], d['spout'] = forecast(st, sp[2], sp[0], sp[1], now, th, d)
    else:
        d['splv'] = d['spout'] = d['spwindow'] = '-'
    d['msgs'] = str(len(pend) + len(st['history']))
    lines = [f"TOK={kv.get('fmt', '0')}"]
    if hashed:
        lines.append(f'sid={sid}')  # 摘要只用于定位，读数仍按完整 ID 核对归属。
    lines += [f'{f}={d[f]}' for f in FIELDS if d.get(f, '-') != '-']
    # 缓存每行一个字段。多行路径只从会话状态的 JSON 键读取。
    cache_path = '' if '\n' in path or '\r' in path else path
    lines.append(f'tp={argv_text(cache_path)}')
    emit(lines)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass                                   # 约束 3：状态栏绝不见错误
