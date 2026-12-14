#!/usr/bin/env python3
"""cc-pills token / 节奏 / 中转站账本助手（由 statusline-command.sh 的 --refresh 后台模式调用）。

用法：statusline-tokens.py <transcript_path> <session_id> [key=value ...]
      statusline-tokens.py --provider-state <cc-switch.db>   诊断探针，见 provider_probe
  cost=<美元>            stdin cost.total_cost_usd（订阅模式的等价价值；中转站无账本时的回落）
  q5=<已用%>,<resets_at>  5 小时额度（rate_limits.five_hour）
  q7=<已用%>,<resets_at>  7 天额度（rate_limits.seven_day）
  sp=<已用%>,<resets_at>,<period>  网关花费限额（rate_limits.spend_limit；period = daily|weekly|monthly）
  relay=<cc-switch.db>   中转站模式：读 CC Switch 账本（见 4）
  th=<WARN_AT>,<BAD_AT>  告警阈值（与 bash 侧同源）
  fmt=<版本>             输出格式版本，原样写进首行（版本号只在 bash 侧 TOK_V 一处维护）
环境变量 CLAUDE_SL_TMP：会话状态文件的目录（默认 ${TMPDIR:-/tmp}/claude-sl-<uid>；
预览与测试用它隔离）

设计原因与沿革见 docs/DECISIONS.md。产出 stdin JSON 直接给不了的指标：

  1. session 累计 总输入/输出 tokens：主 transcript + <sid>/subagents/*.jsonl +
     <sid>/subagents/workflows/*/*.jsonl（与 CC Switch 的会话归属一致，subagent 计入）；
     总输入 = input + cache 读 + cache 写。
  2. 花费速率 $/h：对费用逐次采样做时间加权 EWMA（半衰期 1200s，偏差校正同 Adam——
     不校正时恒定 $12/h 跑满 20 分钟只显示 $8.8/h）。半衰期从 600s 提到 1200s：实测单笔
     大请求会让 600s 读数一分钟内跳 $14，1200s 把最大跳变压到 $7、超 $8 的跳变归零
     （滑动窗口反而更跳：单笔花费进出窗口即阶跃）。
  3. 主对话 compact 次数（主 transcript 的 system/compact_boundary 且非 sidechain）。
  4. 中转站会话花费 =【CC Switch 账本】+【尚未入账的尾部】。
     账本 = proxy_request_logs 中本会话的全部行。代理行（data_source='proxy'，上游模型价
     × 供应商倍率，实时）与会话日志行（'session_log'，CC Switch 每 10 分钟回扫 transcript
     补记直连请求，倍率恒为 1）两源互补——CC Switch 写会话日志前按「四种 token 全等、2xx、
     ±10 分钟」与代理行去重（usage_stats.rs has_matching_proxy_usage_log）。
     尾部 = transcript 中 request_id「session:<message.id>」不在账本、且匹配不到代理行的
     消息，用 CC Switch 的价格表与计价规则自算（calculator.rs：1h 缓存写入按 5m 单价 ×1.6；
     会话日志路径倍率 1），故显示值实时，且在 CC Switch 下一轮同步后与其用量页一致。
     CC Switch 只保留约 30 天：早于库内最早记录的消息不计入尾部、直接移出未入账集合，
     与用量页同口径（否则老会话一旦重建状态，会把已被清掉的消息当未入账重新自算）。
     今日分三个口径（2026-10-29 与 CC Switch 4.0.21 check_provider_limits 对齐）：
       global = 本地零点以来全部 Claude 明细（含无头会话）+ 当日汇总 + 本会话尾部；Codex 不计。
                没有日限额时，today 项显示它。
       cur    = 当前供应商可归属 = provider_id=当前供应商 的 proxy 明细 + 当日 rollup。
                有日限额时，日限额项与「out」用它做分子（上游同口径）。
       unattr = global - cur = 其它供应商 + provider_id='_session' 的会话日志 + 尾部。
     '_session' 是 CC Switch 给会话日志的哨兵（session_usage.rs），无法可靠归属供应商；
     上游的日限额检查同样不把它算进任何供应商。没有 / 多个 is_current 或限额值无效时
     隐藏日限额项与预测——未知不能当 0。供应商切换时 day 追踪器按 provider_id 重置。
     $/h 的追踪器按来源（账本 / stdin）分 epoch；中转站模式下没追平或读库失败时不再改喂
     stdin 费用——两种口径共用一个追踪器，切换一次即虚报几百美元每小时。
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
     网关上报的百分比。日限额的速率不并本会话 $/h（可能来自其它供应商 / '_session'）。
     例外：7d 只用窗口均速，且窗口过满 1 天才外推——周窗口有昼夜节律，开窗头几小时按
     24h 连续外推一整周会系统性高估（实测：开窗 6.9h 用 30% 即被判「16 小时后用完」）。

  6. 会话级缓存命中率 = cache 读 ÷（input + cache 读 + cache 写），由 1 的累计量算出。
     有输入或缓存写入的消息缺少有效缓存读取量时，整场会话的累计比例未知。主栏回退到
     stdin 的 prompt_cache.hit_ratio 并标「进程」；两者皆未知时隐藏。

输出：首行 TOK=<fmt>，使用摘要文件名时第二行为 sid=<完整会话 ID>，其后每行一个 FIELDS 指标；拿不到的指标整行不写（不用占位符）。
bash 侧按键名取值、不认识的键忽略，所以新增指标只是多一行；首行与它的 TOK_V 不符（别的
版本写的缓存）则整份不读。各键：
  in / out 总输入、输出    rate $/h    comp compact 次数    hit 命中率%（一位小数）    msgs 消息数
  hit0 命中率%（整数，紧凑写法用）
  q5lv q5out / q7lv q7out / dlv dout / splv spout   5h、7d、中转站日限额、网关花费限额的等级与用完倒计时
  rcost 中转站会话花费    runpriced 未计价消息数    rtoday 中转站今日    rlimit 日限额
  q5reset / q7reset 重置时刻    spwindow 网关重置时刻/周期    rdate 今日费用所属的本地日期
末行另有 tp=<主 transcript 路径>：只给诊断工具判断陈旧缓存的会话是否还活跃，不在 FIELDS 里，渲染侧不认。
（等级 ∈ ok / warn / high / bad，见 5）。transcript 未追平或任何异常时输出空——bash 侧
保留旧缓存（其约束 10），表现为数字停在上一次的值；超过 TOK_STALE 秒后由 bash 侧丢弃
派生项、只保留 stdin 的额度百分比。

⚠️ 估算值声明：这是客户端估算，不是账单权威值。

工程约束（修改时必须保留）：
  1. 本脚本跑在后台刷新进程里，不阻塞渲染，但仍可能被 abort 波及杀死——按 MAX_CHUNK 分片
     解析、每片之后原子落盘（mkstemp + os.replace，0600，断点在状态文件），被杀
     只丢一片进度、绝不污染状态；单次调用在 TIME_BUDGET 内连读多片，预算跨文件共用
     （进入下一个文件前也检查）。游标没前进的文件不落盘：落盘是整份状态重写，给每个
     已追平的文件都写一遍会把预算耗光，subagent 一多就永远追不平、永远不出数。
  2. 追平全部文件尾之前不输出：宁缺勿假，不显示爬升中的半截数字。
  3. 绝不向 stdout 输出错误信息；任何异常静默吞掉。
  4. 同一 API 响应会以多行重复出现（每内容块一行），后写的行会修正 usage（首行可为全 0
     占位）。去重按 message.id（CC Switch session_usage.rs:831 同规则）：新行有 stop_reason
     而旧行没有 → 替换；两者同有或同无 → 取 output 更大者；同优先级、其余用量相同时
     允许补全缺失的缓存读取量。按差值修正总量；pending 映射 FIFO 上限 PEND_KEEP，
     挤出的贡献冻结。
  5. 状态版本只认文件自身的 v：EMPTY 自带 v，先 update 再判版本恒为真。
  6. 每个文件记录设备号、inode 和游标前 FP_BYTES 字节的 crc32；文件被替换、变短或指纹改变时，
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
import calendar
from collections import OrderedDict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
import glob
import json
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
import zlib

MAX_CHUNK = 32 * 1024 * 1024  # 每片解析字节数（每片之后落盘一次）
TIME_BUDGET = 1.0             # 单次调用连读分片的时间预算（秒）
PEND_KEEP = 4096              # 去重 pending 映射的 FIFO 上限（见约束 4；全部文件共用一个映射）
# token 数上界：单个值 < 2**53（真实用量远低于此，也在 sqlite 64 位整数与浮点精确整数范围内）；
# 累计量 < 2**100（单值上界 × 远超任何 transcript 的行数）。没有上界时一个 10^400 的合法 JSON 整数
# 会让 fmt 的除法抛 OverflowError，而游标与状态已落盘、valid_state 又认它：该会话永久不出数
TOK_MAX = 2 ** 53
SUM_MAX = 2 ** 100
MODEL_MAX = 1024              # 限制查价候选展开和 SQLite LIKE 模式的长度，超长模型记为未计价。
FP_BYTES = 64                 # 尾部指纹字节数（约束 6）
STATE_V = 12                  # v12 按完整会话身份隔离断点，旧断点可能归属不明
PROXY_DEDUP_WINDOW = 600      # 与 CC Switch SESSION_PROXY_DEDUP_WINDOW_SECONDS 一致
PROXY_SETTLE = 900            # 消息发出超过此秒数仍匹配不到代理行，不再反复查

# 各追踪器：(EWMA 半衰期秒, 预热秒)
TRACK = {'cost': (1200, 120), 'q5': (900, 300), 'day': (600, 120), 'sp': (900, 300)}
# 额度窗口：(窗口秒数, 窗口均速至少需已过的秒数, 是否并用近期速率)
WINDOW = {'q5': (18000, 1800, True), 'q7': (604800, 86400, False)}
# 网关花费限额按 period 取窗口（月按 30 天）；日限额并用近期速率，周 / 月同 7d 只用窗口均速
SP_WINDOW = {'daily': (86400, 1800, True), 'weekly': (604800, 86400, False),
             'monthly': (2592000, 86400, False)}
# 预计用完倒计时短于此值即判 bad（「很快用完」）
URGENT = {'q5': 1800, 'q7': 21600, 'day': 3600, 'sp': 3600}
EXHAUSTED = '用尽'            # 已用 ≥ 100% 时的「用完倒计时」段
# 与 bash 侧同源：显式 CLAUDE_SL_TMP，否则每用户私有目录（不再默认写共享 /tmp）
TMP = os.environ.get('CLAUDE_SL_TMP') or os.path.join(
    os.environ.get('TMPDIR') or '/tmp', f'claude-sl-{os.getuid()}')
RESET_DROP = 0.5              # 追踪值回落超过一半才视为重置；小幅回落（重启后费用重算）只更新基准

EMPTY = {'v': STATE_V, 'files': {}, 'in': 0, 'out': 0, 'cw': 0, 'cr': 0,
         'unknown_reads': 0, 'comp': 0, 'pend': [], 'trk': {}, 'unl': {}}
KEYS = ('in', 'out', 'cw', 'cr', 'unknown_reads')
# st['unl'][message.id] 的列（状态文件里按位置存，改顺序要升 STATE_V）
U_MODEL, U_IN, U_OUT, U_CR, U_CW, U_CW1, U_TS, U_DIRECT = range(8)
# 状态文件的临时名：落在 .claude-sl-* 下，被杀进程的遗留由主栏每日清理收走
TMP_PREFIX = '.claude-sl-state.'
# 输出的键（各自一行「键=值」）；bash 侧的 TOK_MAP 要认全这些键，由 tests/test_tokens.py 的契约测试守护
FIELDS = ('in', 'out', 'rate', 'comp', 'q5lv', 'q5out', 'q7lv', 'q7out', 'dlv', 'dout',
          'rcost', 'runpriced', 'rtoday', 'rlimit', 'hit', 'splv', 'spout', 'msgs', 'hit0',
          'q5reset', 'q7reset', 'spwindow', 'rdate')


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


def fmt_usd(r):
    # 与屏幕上的美元金额同样按十进制四舍五入，先定档，再按最终精度舍入一次。
    value = Decimal(str(r))
    places = 2 if value < Decimal('0.995') else 1 if value < Decimal('9.95') else 0
    with localcontext() as ctx:
        ctx.rounding = ROUND_HALF_UP
        return f'${value:.{places}f}/h'


def ledger_amount(value):
    """缓存保留账本金额的有效小数，显示到分时才舍入。兼容旧缓存的四位小数写法。"""
    whole, _, fraction = format(Decimal(str(value)), 'f').partition('.')
    return whole + '.' + fraction.ljust(4, '0')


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
    base = path[:-6] if path.endswith('.jsonl') else path
    base = glob.escape(base)                   # 路径里的 [ ] * ? 不能当通配符（如 CLAUDE_CONFIG_DIR=~/claude[1]）
    subs = glob.glob(os.path.join(base, 'subagents', '*.jsonl'))
    subs += glob.glob(os.path.join(base, 'subagents', 'workflows', '*', '*.jsonl'))
    # glob 也列出断链、名为 *.jsonl 的目录与无权读的文件：打开时一抛异常，整轮没有输出、
    # 游标也不落盘，之后每轮如此，该会话永久不出数（同约束 6 那条「每轮再死一次」）
    subs = [p for p in subs if os.path.isfile(p) and os.access(p, os.R_OK)]
    return [path] + sorted(subs)


def tail_fp(path, off):
    if off <= 0:
        return 0
    with open(path, 'rb') as f:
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
                # 认不出的后缀（如「 UTC」）按 UTC 读前 19 位：返回 None 时调用方改用扫描时刻，
                # 旧消息会被当成刚发生，躲过「早于库内最早记录不自算」并计进今日
                pass
        if stamp is None:
            stamp = datetime.fromisoformat(wall)
        return calendar.timegm(stamp.utctimetuple())
    except (ValueError, OverflowError):
        return None


def scan_chunk(path, fs, st, pend, main, track_unl):
    """从 fs['off'] 读一片并累加进 st；返回是否已追平该文件尾。"""
    with open(path, 'rb') as f:
        # 旧断点也可能落在超长行中间。前一字节决定当前游标是否在行首。
        off = fs['off']
        f.seek(max(0, off - 1))
        skip_prefix = off > 0 and f.read(1) != b'\n'
        raw = f.read(MAX_CHUNK)
    caught_up = len(raw) < MAX_CHUNK           # 读不满一片 = 已到当时的文件尾
    if skip_prefix:
        first = raw.find(b'\n')
        if first < 0:
            fs['off'] += len(raw)
            return caught_up
        fs['off'] += first + 1
        raw = raw[first + 1:]
    nl = raw.rfind(b'\n')                      # 末尾不完整行留给下次
    if nl < 0 and len(raw) == MAX_CHUNK:       # 单行占满一整片：跳过，否则游标永不前进
        fs['off'] += len(raw)
        return False
    raw = raw[:nl + 1] if nl >= 0 else b''
    fs['off'] += len(raw)

    for line in raw.split(b'\n'):
        obj = None
        if b'"compact_boundary"' in line:      # 约束 8：先确认真是 compact 行才跳过
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get('type') == 'system' and obj.get('subtype') == 'compact_boundary':
                if main and not obj.get('isSidechain'):   # 每行只扫一次（游标推进），无需去重
                    st['comp'] += 1
                continue
        if b'"usage"' not in line:
            continue
        if obj is None:
            try:
                obj = json.loads(line)
            except Exception:
                continue
        if not isinstance(obj, dict):
            continue
        msg = obj.get('message')
        if not isinstance(msg, dict) or not isinstance(msg.get('usage'), dict):
            continue
        # 形状不对的值按 0、非字符串 id 按没有：异常一旦在游标落盘前抛出，每轮都从同一片
        # 重读、再死一次，该会话永久不出数。取值全部放在改状态之前，外面再兜一层：
        # 守卫之外的意外（将来加字段漏了守卫）只丢这一行，不会留下改了一半的状态
        try:
            u = msg['usage']
            inp = nonneg(u.get('input_tokens'))
            cw = nonneg(u.get('cache_creation_input_tokens'))
            cr = nonneg(u.get('cache_read_input_tokens'), None)
            unknown_read = cr is None and (inp > 0 or cw > 0)
            vals = (inp, nonneg(u.get('output_tokens')), cw, cr or 0, int(unknown_read))
            stop = msg.get('stop_reason') is not None
            mid = msg.get('id')
            mid = mid if isinstance(mid, str) and utf8_ok(mid) else None
            row = None
            if track_unl and mid and any(vals):    # 中转站：未入账集合的一行（零用量的合成消息不记）
                cc = u.get('cache_creation')
                cw1 = nonneg(cc.get('ephemeral_1h_input_tokens')) if isinstance(cc, dict) else 0
                model = msg.get('model')
                stamp = parse_ts(obj.get('timestamp'))
                if not isinstance(model, str) or len(model) > MODEL_MAX or not utf8_ok(model):
                    model = ''
                row = [model, vals[0], vals[1], vals[3], vals[2],
                       cw1, time.time() if stamp is None else stamp, 0]
        except Exception:
            continue
        # 消息数：同一个 message.id 的行在 transcript 里连续出现（本机实测非连续复现 0 次），
        # 按 id 变化计数即精确值——不必存 id 表，状态只多两个标量
        if mid and mid != fs.get('last_id'):
            fs['last_id'] = mid
            fs['msgs'] = fs.get('msgs', 0) + 1
        if mid and mid in pend:                # 约束 4：stop_reason 优先，其次 output 最大
            old, ostop = pend[mid]
            # 同一优先级、其它用量相同时，允许后续块补全此前缺失的读取量（含显式零）。
            fills_read = old[4] and cr is not None and vals[:3] == tuple(old[:3])
            if not ((stop and not ostop) or (stop == ostop and (vals[1] > old[1] or fills_read))):
                continue
            for k, nv, ov in zip(KEYS, vals, old):
                st[k] += nv - ov
        else:
            for k, v in zip(KEYS, vals):
                st[k] += v
        if mid:
            pend[mid] = (vals, stop)
            if len(pend) > PEND_KEEP:
                pend.popitem(last=False)
            if row:
                st['unl'][mid] = row
            elif track_unl:
                st['unl'].pop(mid, None)
    return caught_up


def save(state_path, st):
    """原子写；mkstemp 保证临时文件 0600 且不会跟随预置的符号链接。"""
    tmp = None
    try:
        d = os.path.dirname(state_path) or '.'
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=TMP_PREFIX, text=True)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(json.dumps(st))           # dumps 走 C 编码器；流式 dump 是纯 Python，慢一个量级
        os.replace(tmp, state_path)
        tmp = None
    except Exception:
        pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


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


def find_pricing(conn, model, cache):
    if model in cache:
        return cache[model]
    sel = ('SELECT input_cost_per_million, output_cost_per_million, cache_read_cost_per_million, '
           'cache_creation_cost_per_million FROM model_pricing ')
    cands, row = pricing_candidates(model), None
    for c in cands:
        row = conn.execute(sel + 'WHERE model_id = ?', (c,)).fetchone()
        if row:
            break
    if not row:
        for c in cands:
            if prefix_ok(c):
                esc = c.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                row = conn.execute(sel + "WHERE model_id LIKE ? ESCAPE '\\' ORDER BY LENGTH(model_id) LIMIT 1",
                                   (esc + '-%',)).fetchone()
                if row:
                    break
    prices = None
    if row:
        try:
            vals = [float(x) for x in row]
            if all(math.isfinite(x) and x >= 0 for x in vals):
                prices = vals
        except (TypeError, ValueError):
            prices = None
    cache[model] = prices
    return cache[model]


def msg_cost(p, e):
    """calculator.rs 的 Claude 语义：input 不含缓存；1h 缓存写入按 5m 单价 ×1.6；倍率 1。"""
    inp, out, cr, cw, cw1 = e[U_IN:U_CW1 + 1]
    cw1 = min(cw1, cw)
    # 单价以百万 token 为单位，先换算用量，避免最终金额有限但中间乘积溢出。
    return (inp / 1e6 * p[0] + out / 1e6 * p[1] + cr / 1e6 * p[2]
            + ((cw - cw1) + cw1 * 1.6) / 1e6 * p[3])


def _limit_usd(v):
    """限额字符串 → 正数；空 / 布尔 / 非数字 / 0 与负数视为未设置（不猜）。"""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):   # 401 位整数：float() 抛 OverflowError
        return None
    return f if math.isfinite(f) and f > 0 else None


def current_rows(conn):
    """当前供应商的 (id, limit_daily_usd, meta) 行；providers 表 / 列不完整时返回 None。"""
    try:
        return conn.execute(
            "SELECT id, limit_daily_usd, meta FROM providers "
            "WHERE app_type = 'claude' AND is_current = 1").fetchall()
    except sqlite3.OperationalError:            # 旧库没有 meta 列
        try:
            return conn.execute(
                "SELECT id, limit_daily_usd, NULL FROM providers "
                "WHERE app_type = 'claude' AND is_current = 1").fetchall()
        except sqlite3.OperationalError:
            return None


def limit_state(col, meta):
    """→ (状态, 日限额 USD)：'ok' 有效 / 'none' 未设置 / 'bad' 值非法或 meta 损坏。

    与 CC Switch 4.x 的 check_provider_limits 同源：限额写在 providers.meta 的
    limitDailyUsd（旧库只有 limit_daily_usd 列）。meta 里明确写了就以它为准，值坏了也不
    回落旧列；meta 解析失败 / 不是对象按未知处理（上游已经不读那一列）。
    """
    lim = col
    if meta:
        try:
            m = json.loads(meta)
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


def current_provider(conn):
    """→ (provider_id, 日限额 USD 或 None)。没有或不止一个 is_current 时返回 (None, None)——
    供应商归属不可靠，额度项必须隐藏，不能拿未知当 0。"""
    rows = current_rows(conn)
    if rows is None or len(rows) != 1:
        return None, None
    pid, _, limit = provider_limit(rows[0])
    return pid, limit


def ro_uri(db):
    """只读 URI：路径里的 % # ? 要百分号编码，否则 # / ? 会截断 mode=ro，SQLite 改以读写方式
    打开截断后的路径。不用 pathlib.as_uri：每轮刷新都起这个进程，少一次 import。
    绝对路径写成 file:// + 路径：「file:」直接接 //x（HOME=/ 时）会被当成 URI 的主机名。"""
    enc = db.replace('%', '%25').replace('#', '%23').replace('?', '%3F')
    return ('file://' if enc.startswith('/') else 'file:') + enc + '?mode=ro'


def provider_probe(db):
    """诊断探针（--provider-state <db>）：打印「代理日志行数 \t 当前供应商个数 \t 限额状态」，
    后两段在 providers 表不完整 / 供应商不唯一时为 "-"。账本表读不到则无输出。只读打开。"""
    conn = sqlite3.connect(ro_uri(db), uri=True, timeout=2)   # 约束 7
    try:
        n = conn.execute('SELECT COUNT(*) FROM proxy_request_logs').fetchone()[0]
        rows = current_rows(conn)
        if rows is None:
            print(n, '-', '-', sep='\t')
        else:
            print(n, len(rows), provider_limit(rows[0])[1] if len(rows) == 1 else '-', sep='\t')
    finally:
        conn.close()


def _decimal_usd(value):
    """CC Switch 以 TEXT 存十进制费用。先转 REAL 再相加会把 0.03 + 0.005 算到半分以下。"""
    amount = Decimal(str(value or 0))
    if not amount.is_finite() or (amount.adjusted() >= 308 and not math.isfinite(amount)):
        raise ValueError('nonfinite ledger amount')
    return amount


def _ledger_sum(v):
    """合并明细、汇总与尾部后才转为速率计算使用的浮点数。非有限总额按读库失败处理。"""
    f = float(v)
    if not math.isfinite(f):
        raise ValueError('nonfinite ledger sum')
    return f


def daily_amounts(conn, query, params, pid, initial=Decimal(0)):
    """同一次扫描累加全局和限额分子。旧库缺 provider_id 时仍可给出全局值。"""
    if pid is not None:
        try:
            rows = conn.execute('SELECT total_cost_usd, provider_id = ? ' + query, (pid, *params))
        except sqlite3.OperationalError as error:
            if 'no such column: provider_id' not in str(error):
                raise
        else:
            total, current = initial, Decimal(0)
            for value, matches in rows:
                amount = _decimal_usd(value)
                total += amount
                if matches:
                    current += amount
            return total, current
    rows = conn.execute('SELECT total_cost_usd ' + query, params)
    return sum((_decimal_usd(v) for v, in rows), initial), None


def today_totals(conn, pid, midnight, next_midnight, day, tail):
    total, current = daily_amounts(
        conn, "FROM proxy_request_logs WHERE created_at >= ? AND created_at < ? AND app_type = 'claude'",
        (int(midnight), int(next_midnight)), pid, tail)
    try:
        rollup, provider = daily_amounts(
            conn, "FROM usage_daily_rollups WHERE app_type = 'claude' AND date = ?", (day,), pid)
    except sqlite3.OperationalError as error:
        if 'no such table: usage_daily_rollups' not in str(error):
            return None, None
    else:
        total += rollup
        current = current + provider if current is not None and provider is not None else None
    return _ledger_sum(total), _ledger_sum(current) if current is not None else None


def relay_ledger(db, sid, st, now, midnight, next_midnight):
    """→ dict（会话花费 / 未计价数 / 全局今日 / 当前供应商今日 / 日限额 / 供应商 id），
    同时把已入账消息移出 st['unl']。"""
    conn = sqlite3.connect(ro_uri(db), uri=True, timeout=1)   # 约束 7
    try:
        # 下面几条 SELECT 放进同一个读事务：autocommit 下每条各看各的已提交状态，CC Switch 在
        # 「是否已入账」与「求和」之间提交一批会话日志时，同一批消息会被账本与自算尾部各算一次
        conn.execute('BEGIN')
        # 读事务保证查询口径一致。内存里也先保留旧尾部，整轮对账成功再提交改动。
        unl = st['unl'].copy()
        ids = list(unl)
        for i in range(0, len(ids), 500):      # 会话日志已入账：request_id = 'session:<message.id>'
            chunk = ids[i:i + 500]
            q = ("SELECT request_id FROM proxy_request_logs WHERE app_type = 'claude' "
                 "AND request_id IN (%s)" % ','.join('?' * len(chunk)))
            for (rid,) in conn.execute(q, ['session:' + x for x in chunk]):
                unl.pop(rid[8:], None)
        # CC Switch 只保留约 30 天：早于库内最早记录的消息与用量页同口径，不再自算（见文档 4）
        oldest = conn.execute('SELECT MIN(created_at) FROM proxy_request_logs').fetchone()[0]
        if oldest is not None:
            for mid in [m for m, e in unl.items() if e[U_TS] < oldest]:
                unl.pop(mid)
        for mid, e in list(unl.items()):       # 代理已记账：按 CC Switch 去重键匹配
            if e[U_DIRECT]:
                continue
            # app_type + COALESCE(data_source) 与索引 idx_request_logs_dedup_lookup_expr 一致：
            # 每条 19 ms → 0.01 ms（30 万行实测）；且只与 Claude 的代理行匹配
            hit = conn.execute(
                "SELECT 1 FROM proxy_request_logs WHERE app_type = 'claude' "
                "AND COALESCE(data_source, 'proxy') = 'proxy' AND status_code BETWEEN 200 AND 299 "
                'AND created_at BETWEEN ? AND ? AND input_tokens = ? AND output_tokens = ? '
                'AND cache_read_tokens = ? AND cache_creation_tokens = ? LIMIT 1',
                (e[U_TS] - PROXY_DEDUP_WINDOW, e[U_TS] + PROXY_DEDUP_WINDOW,
                 e[U_IN], e[U_OUT], e[U_CR], e[U_CW])).fetchone()
            if hit:
                unl.pop(mid)
            elif now - e[U_TS] > PROXY_SETTLE:
                direct = list(e)                      # 久未匹配：暂按直连，只等会话日志入账
                direct[U_DIRECT] = 1
                unl[mid] = direct
        cost, unpriced = Decimal(0), 0
        for value, used in conn.execute(
                "SELECT total_cost_usd, input_tokens + output_tokens > 0 FROM proxy_request_logs "
                "WHERE session_id = ? AND app_type = 'claude'", (sid,)):
            amount = _decimal_usd(value)
            cost += amount
            if not amount and used:
                unpriced += 1
        tail_today = Decimal(0)
        cache = {}
        for e in unl.values():
            p = find_pricing(conn, e[U_MODEL], cache)
            if p is None:
                unpriced += 1 if e[U_IN] + e[U_OUT] > 0 else 0
                continue
            c = _decimal_usd(msg_cost(p, e))
            cost += c
            if midnight <= e[U_TS] < next_midnight:
                tail_today += c
        # 今日费用分三个口径（见文档 4）：
        #   global = 全部 Claude 明细 + 当日汇总 + 本会话尾部（无日限额时显示）
        #   cur    = 当前供应商可归属（proxy 明细 + 当日 rollup；日限额的分子）
        #   unattr = global - cur（其它供应商、'_session' 会话日志、尚未入账的尾部；
        #            由调用方按差值得到，不单独回传）
        day = time.strftime('%Y-%m-%d', time.localtime(now))   # 本地日期，与 rollup.date 同口径
        try:
            pid, lim = current_provider(conn)
        except (sqlite3.OperationalError, ValueError):
            pid, lim = None, None
        today_global, cur = today_totals(conn, pid if lim is not None else None,
                                         midnight, next_midnight, day, tail_today)
        if lim is not None and cur is None:
            pid, lim = None, None
        total = _ledger_sum(cost)
        result = {
            'cost': total,
            'unpriced': int(unpriced),
            'today_global': today_global,
            'today_cur': cur,
            'limit': lim,
            'provider_id': pid,
        }
        st['unl'] = unl
        return result
    finally:
        conn.close()


def track(st, key, value, now, epoch=None):
    """把 value 并入 key 追踪器的 EWMA 斜率。所属窗口（epoch）变化、时钟回拨或 value 回落过半时
    重新起算；小幅回落（/restart 后 Claude Code 重算费用，实测会略降）只挪基准、不重置——
    此前任何回落都重置，重启后 $/h 要重新预热。"""
    if not (num(value) and value >= 0 and num(now)):
        return
    hl = TRACK[key][0]
    t = st['trk'].get(key)
    if (t is None or t.get('ep') != epoch or value < t['lv'] * RESET_DROP
            or now < t['t0'] or now < t['lt']):
        st['trk'][key] = {'ew': 0.0, 'lt': now, 'lv': value, 't0': now, 'ep': epoch}
        return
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


def dur(sec):
    sec = int(sec)
    if sec < 60:
        return f'{sec}s'
    if sec < 3600:
        return f'{sec // 60}m'
    if sec < 86400:
        return f'{sec // 3600}h{sec % 3600 // 60:02d}m'
    return f'{sec // 86400}d{sec % 86400 // 3600}h'


def pace(used, cap, left, rates, th, urgent):
    """额度节奏 → (等级, 用完倒计时)。used/cap 同单位；left = 距重置秒数；
    rates = 可得的速率列表（单位/秒），取最大者外推；分级见文档第 5 条。"""
    if cap <= 0:
        return 'ok', '-'
    if used >= cap:
        return 'bad', EXHAUSTED
    pct = used / cap * 100
    r = max(rates, default=0)
    # 直接比较两个时长，避免使用量接近上限时，加法舍入把重置后的用尽时间提前。
    eta_s = (cap - used) / r if r > 0 else None
    if eta_s is not None and eta_s > left:
        eta_s = None
    if eta_s is not None and eta_s < urgent:
        lvl = 'bad'
    elif pct >= th[1]:
        lvl = 'high'
    elif eta_s is not None:
        lvl = 'warn'
    else:
        lvl = 'ok'
    return lvl, dur(eta_s) if eta_s is not None else '-'


def window_pace(st, key, used, cap, left, el, minel, recent, now, th):
    """额度窗口的节奏 → (等级, 用完倒计时)。速率取「窗口均速」（已用 ÷ 窗口已过 el 秒，el 不足
    minel 不算——刚开窗时一笔就能外推成很快用完）与 key 追踪器的近期速率（recent 时）两者，交给 pace。"""
    rates = [x for x in (used / el if el >= minel and used > 0 else None,
                         rate(st, key, now) if recent else None) if x is not None]
    return pace(used, cap, left, rates, th, URGENT[key])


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


def valid_state(d):
    """状态文件的结构校验：认不出本程序写出的形状就整份丢弃、从头重扫。

    写回是原子替换，正常路径产不出坏形状；这里挡的是手工编辑、磁盘异常，以及将来
    改了结构却忘升 STATE_V——那时的坏形状会让下面每一轮都抛异常：同步路径只看到
    「助手没有输出」，于是该会话永久不出数，且没有任何提示。重扫最多多花几秒。"""
    if not isinstance(d, dict) or not EMPTY.keys() <= d.keys():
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
    for e in pend:                             # [message.id, [四列用量和读取量缺失标记, stop_reason]]
        if not (isinstance(e, list) and len(e) == 2 and isinstance(e[0], str) and e[0]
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
    if any(value > d[key] for key, value in zip(KEYS, pending_totals)):
        return False
    trk = d['trk']
    if not isinstance(trk, dict):
        return False
    for t in trk.values():                     # track() / rate() 直接取这四个键
        if not (isinstance(t, dict) and all(num(t.get(x)) for x in ('ew', 'lt', 'lv', 't0'))
                and t['lt'] >= t['t0'] and t['lv'] >= 0):
            return False
    unl = d['unl']
    if not isinstance(unl, dict):
        return False
    for mid, row in unl.items():               # 按位置存 8 列，见 U_*
        if not (utf8_ok(mid) and isinstance(row, list) and len(row) == 8
                and isinstance(row[U_MODEL], str) and utf8_ok(row[U_MODEL])
                and all(nn_int(row[i]) and row[i] < TOK_MAX for i in range(U_IN, U_CW1 + 1))
                # 时间戳也要上界：10^20 过得了 num()，绑定 sqlite 的 created_at 时抛
                # OverflowError，账本每轮死在同一处
                and num(row[U_TS]) and abs(row[U_TS]) < TOK_MAX
                and isinstance(row[U_DIRECT], (int, bool))):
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
    relay_path = kv.get('relay')
    db = relay_path if relay_path and os.path.isfile(relay_path) else None
    if not os.path.isfile(path) or not sid or re.search(r'[\x00-\x1f\x7f-\x9f]', sid):
        return
    skey = session_key(sid)
    hashed = skey.startswith('_h')
    state_path = os.path.join(TMP, f'claude-statusline-{skey}.json')
    st = dict(EMPTY)
    try:
        # 与 bash 侧同一条：只读本人的普通文件，不跟随符号链接（O_NOFOLLOW）。
        fd = os.open(state_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding='utf-8') as f:
            info = os.fstat(f.fileno())
            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise OSError
            loaded = json.load(f)
        if (loaded.get('v') == STATE_V and valid_state(loaded)
                and (not hashed or loaded.get('sid') == sid)):
            st.update(loaded)
    except Exception:
        pass
    file_stats = {p: os.stat(p) for p in transcript_files(path)}
    # 路径移走但旧文件仍在，或首次接入账本时，旧游标不再代表这次要统计的文件与尾部。
    rebuild_ledger = db and (db != st.get('ledger_db') or st.get('ledger_v') != 1)
    if not st['files'].keys() <= file_stats.keys() or rebuild_ledger:
        st = dict(EMPTY)
    for p, info in file_stats.items():         # 约束 6：替换、变短或游标处的内容变化 → 整体重扫
        fs = st['files'].get(p)
        if fs and (fs.get('file_id') != [info.st_dev, info.st_ino] or info.st_size < fs['off']
                   or (info.st_size == fs['off'] and fs.get('end_mtime_ns', info.st_mtime_ns) != info.st_mtime_ns)
                   or tail_fp(p, fs['off']) != fs['fp']):
            st = dict(EMPTY)
            break
    if hashed:
        st['sid'] = sid
    st['ledger_db'] = db
    if db:
        st['ledger_v'] = 1  # 旧断点可能按错误时区移除消息，首次升级重建账本尾部
    st['files'] = {k: dict(v) for k, v in st['files'].items()}
    st['trk'] = dict(st['trk'])
    st['unl'] = dict(st['unl'])
    pend = OrderedDict(st['pend'])

    def persist(scanned=None):
        if scanned:                            # 只有游标动过的文件要重算指纹，其余沿用状态里的
            fs = st['files'][scanned]
            fs['fp'] = tail_fp(scanned, fs['off'])
            info = file_stats[scanned]
            if fs['off'] == info.st_size:
                fs['end_mtime_ns'] = info.st_mtime_ns
            else:
                fs.pop('end_mtime_ns', None)  # 分片中途或扫描期间又有追加，尚无对应文件尾的时间
        st['pend'] = list(pend.items())
        save(state_path, st)

    t0 = time.monotonic()
    caught_up = True
    for p, info in file_stats.items():
        fs = st['files'].setdefault(p, {'off': 0, 'fp': 0, 'file_id': [info.st_dev, info.st_ino],
                                        'msgs': 0, 'last_id': None})
        if fs['off'] == info.st_size:
            continue
        if time.monotonic() - t0 >= TIME_BUDGET:   # 约束 1：预算跨文件共用
            caught_up = False
            break
        while True:
            off = fs['off']
            done = scan_chunk(p, fs, st, pend, p == path, db is not None)
            if fs['off'] != off:               # 每片落盘：被杀只丢当前一片（约束 1）。没读到新内容
                persist(p)                     # 就不落：否则每个已追平的文件都写一遍整份状态
            if done or time.monotonic() - t0 >= TIME_BUDGET:
                break
        caught_up = caught_up and done

    now = time.time()
    midnight, next_midnight = day_bounds(now)
    relay = None
    if db and caught_up:
        try:
            relay = relay_ledger(db, sid, st, now, midnight, next_midnight)
        except Exception:
            relay = None
    if relay:
        track(st, 'cost', relay['cost'], now, epoch='ledger')   # 中转站：$/h 跟账本走（见文档 4）
        if relay['limit'] is not None and relay['today_cur'] is not None:
            # 供应商切换 = 新窗口：epoch 带上 provider_id，避免把两家的速率混在一起
            track(st, 'day', relay['today_cur'], now,
                  epoch=f"{int(midnight)}:{relay['provider_id']}")
    elif cost is not None and not relay_path:          # 中转站模式下不改喂 stdin 费用（口径不同）
        track(st, 'cost', cost, now, epoch='stdin')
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
    quota = {}
    for k in ('q5', 'q7'):
        v = nums(k)
        if v and len(v) == 2:
            if WINDOW[k][2]:
                track(st, k, v[0], now, epoch=v[1])      # resets_at 变了 = 新窗口
            quota[k] = v
    persist()

    if not caught_up:
        return                                 # 未追平不出数（约束 2）
    # 中转站读库失败时追踪器停在上一次账本读数，不能当现值输出（与上面喂追踪器同一条件）
    r = rate(st, 'cost', now) if (relay or (cost is not None and not relay_path)) else None
    # r 有限也可能在折算 $/h 时溢出（cost 接近 DBL_MAX）：按「没有速率」处理，
    # 否则 fmt_usd 会把 inf 格式化成「$inf/h」
    rate_s = fmt_usd(r * 3600) if r is not None and math.isfinite(r * 3600) else '-'
    d = {'in': fmt(st['in'] + st['cw'] + st['cr']), 'out': fmt(st['out']),
         'rate': rate_s, 'comp': str(st['comp'])}
    for k in ('q5', 'q7'):
        if k not in quota or quota[k][1] <= now:
            d[k + 'lv'] = d[k + 'out'] = d[k + 'reset'] = '-'
            continue
        used, resets = quota[k]
        d[k + 'reset'] = kv[k].split(',')[1].strip()  # 保留渲染器传来的窗口标识
        win, minel, recent = WINDOW[k]
        left = min(resets - now, win)
        d[k + 'lv'], d[k + 'out'] = window_pace(st, k, used, 100, left, win - left, minel, recent, now, th)
    if relay and relay['limit'] is not None and relay['today_cur'] is not None:
        used, cap = relay['today_cur'], relay['limit']
        # 窗口均速 = 供应商今日已用 ÷ 自零点以来时长（文档 5）。近期速率用 day 追踪器，不并本会话
        # $/h：它可能来自其它供应商或 '_session'，与当前供应商限额不是同一总体
        d['dlv'], d['dout'] = window_pace(st, 'day', used, cap, next_midnight - now, now - midnight,
                                          1800, True, now, th)
    else:
        d['dlv'] = d['dout'] = '-'
    d['rdate'] = time.strftime('%Y%m%d', time.localtime(now)) if relay else '-'
    if relay:
        d['rcost'], d['runpriced'] = ledger_amount(relay['cost']), str(relay['unpriced'])
        cur_ok = relay['limit'] is not None and relay['today_cur'] is not None
        shown = relay['today_cur'] if cur_ok else relay['today_global']
        d['rtoday'] = ledger_amount(shown) if shown is not None else '-'
        d['rlimit'] = ledger_amount(relay['limit']) if relay['limit'] is not None else '-'
    else:
        d['rcost'] = d['runpriced'] = d['rtoday'] = d['rlimit'] = '-'
    tin = st['in'] + st['cw'] + st['cr']
    if tin and not st['unknown_reads']:
        # 完整与紧凑写法各自从 token 整数比计算，避免先到一位小数再到整数的二次进位。
        tenths = (st['cr'] * 1000 + tin // 2) // tin
        d['hit'] = f'{tenths // 10}.{tenths % 10}'
        d['hit0'] = str((st['cr'] * 100 + tin // 2) // tin)
    else:
        d['hit'] = d['hit0'] = '-'
    if sp and sp[1] > now:                     # 网关花费限额（百分比口径，cap = 100）
        d['spwindow'] = f'{spv[1].strip()},{sp[2]}'
        win, minel, recent = SP_WINDOW[sp[2]]
        left = min(sp[1] - now, win)
        d['splv'], d['spout'] = window_pace(st, 'sp', sp[0], 100, left, win - left, minel, recent, now, th)
    else:
        d['splv'] = d['spout'] = d['spwindow'] = '-'
    d['msgs'] = str(sum(fs.get('msgs', 0) for fs in st['files'].values()))   # 消息数（见 1 的计数）
    lines = [f"TOK={kv.get('fmt', '0')}"]
    if hashed:
        lines.append(f'sid={sid}')  # 摘要只用于定位，读数仍按完整 ID 核对归属。
    lines += [f'{f}={d[f]}' for f in FIELDS if d[f] != '-']
    # 缓存每行一个字段。多行路径只从会话状态的 JSON 键读取。
    cache_path = '' if '\n' in path or '\r' in path else path
    lines.append(f'tp={argv_text(cache_path)}')
    emit(lines)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass                                   # 约束 3：状态栏绝不见错误
