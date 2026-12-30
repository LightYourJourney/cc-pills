#!/usr/bin/env bash
#
# cc-pills 主状态栏（表面色胶囊单行 · 响应式 · 缓存渲染 + 后台刷新）
# =================================================================
#
# 渲染示例（去色；( ) 为胶囊圆角端帽）：
#   宽  (ccchat  main [+?]) (Opus 5.5 high) (ctx 42% 419k ↻1) (5h 60% ↺2h26m out 1h42m)
#       (7d 82% ↺2d3h out 1d1h) ($17.54 +$1.84) (cache 20m hit 97.4% ↑30.1M ↓290k api 52m)
#   窄  (ccchat  main) (O5.5·H) (ctx42% 419k) (5h60%) (99% ↑30.1M)
#   中转站：($3.21 +$0.62) ($23.40/$50.00 out 3h10m)；估算 $17.54*、下限 $0.42+
#   告警胶囊：(cache 8m +275k) (claude major)
#
# 设计原因与沿革见 docs/DECISIONS.md；这里只写改代码必须遵守的契约。
#
# 架构
# ----
# 同步路径（每次刷新执行，目标 <20 ms）：
#   stdin → 1 次 jq 提取全部字段 → 读缓存（配色 / git / token / 中转站 / claude 状态）
#   → 按降级序列缩短 / 丢弃、放得下后按逆序回填 → 组装输出 → 脱钩后台刷新进程 → 退出。
# 后台刷新（--refresh <dir> <transcript> <sid> <mode> [键=值 …]，本脚本自调用；同会话同一时刻只跑一个，见约束 9）：
#   （下列文件都在 $SLT：默认 ${TMPDIR:-/tmp}/claude-sl-<uid>（0700，只读本人）；
#     预览 / 测试用 CLAUDE_SL_TMP 指定隔离目录。旧版写在 /tmp 的本会话文件在首次刷新时迁入；
#     默认根内 30 天没动过的会话 / 路径缓存由后台每天清一次，显式根由调用方负责）
#     $SLT/claude-sl-theme-<终端键>.cache  （statusline-theme.py 产出的完整色板，首行
#                                           THEME=<主题>/<彩度>/<风格>/<gauge>/v<PALETTE_V>；THEME_TTL 节流）
#     $SLT/claude-sl-git-<路径键>.cache    （repo_root \t branch \t 状态旗标 \t 写入时刻；GIT_TTL 节流，
#                                           .git/HEAD 或 index 不比缓存旧则立即重算；路径键见 pathkey）
#     $SLT/claude-sl-tok-<会话键>.cache    （statusline-tokens.py 的输出：首行 TOK=<TOK_V>，其后每行「键=值」；
#                                           会话键见 session_key：常规 ID 用原名，特殊 ID 为 _x… / _h…，
#                                           摘要键（_h…）的缓存第二行另有 sid=<完整 ID>；
#                                           旁的 .cache.ts 是写入时刻，超过 TOK_STALE 秒
#                                           同步路径丢弃这些读数，只保留 stdin 的额度百分比；
#                                           窗口、日期、计价来源或提问换了的读数同样丢弃，归属见 TOK_MAP）
#     $SLT/claude-statusline-<会话键>.json （statusline-tokens.py 的续读断点）与 claude-sl-vol-<会话键>.json
#                                           （断点里每轮都变的部分，按摘要与前者配对）
#     $SLT/claude-sl-status.cache          （拉取时刻 epoch \t indicator，全会话共享）
#     $SLT/claude-sl-seen-<会话键>.cache   （同步路径写：ctx / 5h / 7d 三项的档位与跨档时刻，一行；
#                                           只在档位变化那一帧写，见「跨档提示」；MOTION=off 不读不写）
#     $SLT/claude-sl-quota-<7d 重置时刻>.cache  （账号级共享额度，一行 tab 分隔：5h 重置时刻 \t 5h 已用% \t 7d 已用%，
#                                           没有 5h 时前两项写 -；7d 的 resets_at 充当账号标识。只有后台 python
#                                           助手持锁（同名 .lock）合并写，同步路径只读第一行、不 fork；可选的第二行是助手共享的 5h 追踪器；见 docs/DECISIONS.md「额度账号级共享」）
#   并发刷新幂等（同输入同输出 + mv 原子替换）；被 abort 杀掉的刷新进程由下一周期重试补上。
#   token 缓存仍可读、输入（transcript 属性 / 交给助手的整张参数表，start= 除外 / 共享额度的整数取整）与同一问上次刷新时
#   相同且相距不足 TOK_MIN_GAP 秒时跳过 python。
#
# 外观契约
# --------
# 每组一个圆角胶囊（U+E0B6 / U+E0B4），组内各项以单个空格分隔，组间一个空格。胶囊底色按组
# 取（pcolor：P_GIT / P_MODEL / P_CTX / P_Q5 / P_Q7 / P_USD / P_TAIL，告警胶囊用 P_NEU），
# 具体颜色由 PILL_STYLE 决定。区分靠文字三层：
#   - 标签（ctx / 5h / 7d / hit / api）用组色：ctx 绿、额度紫、费用青、尾段弱化；
#     降饱和且避开黄红色相，彩度封顶在告警色的 75%，标签再多也不压过告警。
#   - 主值（百分比）前景色加粗；会话费用用费用组色（字重 W_ACC）；次值（ctx 量、↻、
#     重置倒计时、本轮花费）灰，本轮花费在涨时改用组色；三级统计（hit、io、api）更弱。
#   - 语义色只给需要注意的那一项：提醒（out 预测、cache 将过期、ctx ≥ CTX_WARN）黄；
#     危险（额度已用 ≥ BAD_AT、很快用完、cache 已冷、ctx ≥ CTX_BAD、Claude major）红且加粗；
#     out 按紧迫度单独定色：已用 ≥ BAD_AT 只让百分比变红，很快用完 out 才红。
# 胶囊风格：tint（默认）/ cool / jewel / glass / mono / pastel / tokyo-glass，见
# statusline-theme.py 的 STYLES。色板由 statusline-theme.py 运行时计算并做对比度验收；
# THEME=auto 时读 iTerm 当前 profile 的 ANSI 色识别终端主题。
# 液位（GAUGE=on，默认）：ctx / 5h / 7d / 日预算与网关限额胶囊的底色从左填到已用百分比（F_ 已填 / E_ 未填），
# 总宽不变，其余胶囊照旧；5h / 7d 另用下划线标出窗口时间过了多少（时间刻度，落在空格上顺延到下一列）；去掉 SGR 后的文字与 GAUGE=off 逐字相同。
# cache 将过期的黄色告警胶囊（剩余 < TTL/6）也画液位，但是往下退：已填 = 剩余秒数 ÷ (TTL/6)，刚出现时接近满、到期时空；
# 沿用告警胶囊自己的冷灰、只差明度（F_NEU / E_NEU），不呼吸、没有时间刻度；cold（红）与尾段弱化的 cache 仍是纯色。动效（MOTION=on，默认）：
# 百分比为强红（CRIT）时已填色按 (now/2)%2 在 F_ 与 B_ 间切换（呼吸，无状态）；百分比跨档（升降都算）
# 后 FLASH_SECS 秒内把该项的数字反显；本轮花费还在涨时用费用组色，停涨 TURN_LIVE 秒后回到灰。收尾都靠状态栏再刷新一次（refreshInterval），没设时停在最后一帧。
# 非 truecolor 终端自动降为 256 色（xterm 色块六档 + 24 级灰阶取最近）；无 Nerd Font 时设
# GLYPHS=ascii（端帽改为带胶囊底色的空格，宽度不变）。
#
# 费用口径
# --------
#   模式判定：stdin 有 5h / 7d 额度 → 订阅；否则设了非官方 ANTHROPIC_BASE_URL → 中转站；
#   都没有 → 按订阅处理（订阅会话首个 API 响应之前还没有 rate_limits）。
#   - 订阅：显示 $x——Claude Code 按标价估算的【等价价值】，订阅用户并不为它付费。
#   - 中转站默认按 Transcript 与本地价格计算；日预算对照所有项目里同类模型（Claude / 第三方）的
#     今日合计。缺价消息不猜价，今日合计不完整时隐藏预算与预测、今日金额带 ?。网关限额与本地预算独立。
#   - 手动回退到 ccswitch：CC Switch 账本 + 尚未入账的尾部（实时），由 statusline-tokens.py 计算。
#     账本与尾部按会话身份一对一核对，候选归属不明时标 ?。尾部按 CC Switch 的价格表
#     与计价规则自算。有未计价消息（模型不在价格表）时显示「$x+」下限。另显示今日
#     中转站花费（标注「全库」，紧跟在会话费用之后）；CC Switch 给当前供应商设了日限额
#     （providers.meta.limitDailyUsd，旧库回落 limit_daily_usd 列）时显示「$x/$限额」。
#     限额的分子只算当前供应商可归属的今日费用（provider_id=它 的 proxy 行 + 当日
#     rollup），不含 '_session' 的会话日志与未入账尾部；供应商无法唯一确定时整项隐藏。
#   - 拿不到 CC Switch 数据（未装 / 读库失败）：回落「$x*」（Claude Code 标价估算）。
#   - 网关花费限额（rate_limits.spend_limit）：显示「今日 / 本周 / 本月 $已用/$限额」
#     （无美元时显示百分比），按节奏告警；存在时优先于 CC Switch 的日限额：日限额的网关连今日金额一起
#     替掉，周 / 月 / 周期不明时今日仍按「全库」显示。本地日预算与网关限额各自显示。
#   本地估算使用 ~ 前缀；CC Switch 含有尾部估算的金额标「含估」。
#
# ⚠️ 估算值声明
# -------------
# ctx / 额度 / hit / io / 费用均为客户端估算值，不是账单权威值。任一字段缺失时对应项
# 【整项隐藏】，绝不显示推算值或占位数字。字段口径：
#   - ctx：context_window.used_percentage（已用，Claude Code 2.1.336 起是占自动压缩窗口的比例；缺失时回退 100-remaining）；绝对值
#     total_input_tokens 是「当前上下文」（= input + cache 读写，非累计）。不显示窗口大小。
#   - 5h / 7d：rate_limits.five_hour / seven_day 的已用 %（账号级）+ resets_at 倒计时。同一账号的多个会话
#     各自只在收到 API 响应时才拿到新读数，所以显示值来自「本会话刚收到的 stdin」或「各会话合并的共享值」
#     （逐项决定：stdin 与缓存里助手上次见到的 raw 不同 → stdin，否则共享值；见 quota_shared / 同步路径的合并块）；
#     节奏告警与「out 预计用完」由 statusline-tokens.py 计算（窗口均速与近期速率取大；5h 另有更保守的规则：已用 < 20% 不预测）。
#     低信息量时隐藏：5h 的重置倒计时、以及整个 7d，只在已用 ≥ WARN_AT 或节奏告警时出现。
#     已用 ≥ 100% 判最高级并显示「用尽」。
#   - 本轮花费（+$1.84）：从用户发出当前提问起累计的花费，由 statusline-tokens.py 按 stdin 的 prompt_id 切换起点
#     （规则见其 Turn 与 docs/DECISIONS.md「费用胶囊：本轮花费」）；会话费用隐藏、缓存过期、四舍五入后是 $0.00 时隐藏；
#     缓存里的提问（turnid）与 stdin 的 prompt_id 对不上时隐藏（换提问后、后台刷新前）；中转站没有账本金额时也不显示。
#   - cache：prompt_cache.expires_at 倒计时（TTL 取 prompt_cache.ttl）。剩余 ≥ TTL/2
#     时隐藏；TTL/6 ~ TTL/2 在尾段弱化显示；不足 TTL/6 升为黄色胶囊；expires_at 已过才判
#     cold（红），并附「+<recache_tokens_if_cold>」= 过期后下一轮要按 cache write 重写的
#     token 数。黄色胶囊在 GAUGE=on 时画往下退的液位（见「外观契约」）。
#     warm=false 而未到期不显示（它也包含「最近一次响应没报告缓存 token」）。
#     缓存在到期前意外失效（prompt_cache.last_miss_at，官方口径不含压缩与清理工具结果；只因 TTL 到期的不算）后
#     MISS_LIVE 秒内显示黄色「cache miss +326k」，多次时「x3 +900k」（次数与重写量都是本会话累计）。
#   - hit：会话级累计命中率，由 statusline-tokens.py 从 transcript 算出（含 subagent）；
#     stdin 的 prompt_cache.hit_ratio 是每个进程各自的统计，重启后从零开始，仅作回落。
#     少数（≤ 5%）消息没上报缓存用量时剔除它们再算，数值前加 ~。
#   - ↑/↓：transcript 聚合的 session 累计 总输入（含缓存读写）/ 输出，含同会话 subagent。
#   - 时长：只显示 api = cost.total_api_duration_ms；墙钟时长含离开的空闲时间，不显示。
#   - ↻：主对话 compact_boundary 次数，为 0 时隐藏。
#   - m：本会话消息数（assistant 响应的不同 message.id 个数，含 subagent），见
#     statusline-tokens.py 的计数口径。
#   - claude：status.claude.com 总体 indicator，none 时隐藏；不含中转站。minor /
#     maintenance 只在尾段弱化显示，major / critical 才是红色告警。status_page=off 时
#     不请求、不显示。
#
# 响应式
# ------
# 每项有从长到短的若干写法。超宽时按「降级序列」逐步执行（drop 丢弃 / shrink 换更短写法），
# 放得下即停；没有 drop 步骤的项永不丢弃，默认序列见「默认降级序列」，配置文件可整体替换。
# 额度进入风险态时其 drop 失效，免得只剩一个看不出属于谁的「out 1h42m」。
# 预算 = COLUMNS − SAFE_MARGIN（界面在状态栏外另有内置边距，见 docs/DECISIONS.md）。
# 宽度用 dw() 的显示宽度模型计算，不用 ${#s}。
#
# 工程约束（修改时必须保留）
# --------------------------
#   1. 所有 git 调用带 --no-optional-locks，避免高频刷新争抢 index 锁
#   2. jq 或任何依赖缺失时静默降级，绝不向状态栏输出错误信息
#   3. 末尾 `true` 保证退出码恒为 0（exit code ≠ 0 时输出会被整体丢弃）
#   4. 缓存写入必须 tmp + mv 原子替换（写一半被杀不能污染缓存）
#   5. 跨进程传字段用 tab 分隔 + 空字段占位符 "-"（IFS=tab 的 read 会吞连续 tab，
#      无占位符会导致字段错位）
#   6. 变量展开后紧跟多字节字符（· 等）必须写 ${var} 花括号——zh_CN.UTF-8 下
#      bash 5.3 会把多字节首字节吞进变量名
#   7. 私用区字形（powerline / nerd font）一律写成 $'\xee..' 字节转义——编辑工具
#      会静默吞掉裸字形
#   8. 渲染与宽度计算全在当前 shell 内用全局变量完成，不可 $(...) 取值：子 shell 改不到
#      父 shell 的数组，且每次 fork 都是开销
#   9. 后台刷新按会话加 mkdir 锁（原子），超过 LOCK_STALE 秒视为残锁清除；锁目录里记
#      属主，退出时只删自己那把——否则刷新超时被接管后，先退出的进程会把新锁删掉
#  10. token 助手输出为空（未追平 / 异常）或不以 tp= 行结尾（半截）时保留旧缓存不覆盖，否则该项闪烁消失
#  11. 色板缓存缺失、与 THEME 不符或缺渲染要用的键时整行无色输出，不在同步路径算颜色
#  12. 可移植：macOS 直接用 /usr/bin/stat -f；其余先试 GNU（-c）再试 BSD（-f）——GNU 的 -f 是
#      查文件系统，不报错但结果是错的，顺序不能反
#  13. 显示宽度：CJK / 全角字符占两列而 ${#s} 只算一个，dw() 按 UTF-8 字节数推算
#      （三字节字符除已知的窄符号外按宽字符计）；每种写法的宽度在 item() 里算一次存入 VW
#  14. 需要 bash ≥ 4.2（关联数组、${!var} 间接展开）；低于 4.2 时开头的守卫换用 ≥ 4.2 的
#      新版 bash 重跑，找不到则降级为最简行
#  15. 配置文件只按白名单逐行解析，绝不 source（避免把配置当代码执行）
#  16. 输出用 printf '%s'、转义序列用真实 ESC 字节拼接，外部文本（路径 / 分支 / 模型名）
#      先剔除控制字符——printf '%b' 会把目录名里的 \c 当「停止输出」、\033[41m 当真转义
#  17. 同步路径只允许 jq 一次外部进程，其余全用 bash 内建（cd -P / 参数展开 / read）；
#      例外一：某目录还没有 git 缓存时同步跑 git_data quick（2–3 个进程，只取仓库根与分支，
#      不跑 status——大仓库的 status 要几秒，期间每帧都会卡住）；状态旗标等后台刷新写出缓存
#      例外二：跨档提示的状态文件只在档位变化（或会话首次记录）那一帧写——临时文件用内建 printf
#      （noclobber 即 O_EXCL）建，再 mv 原子替换，这一帧多一个 mv 进程；档位没变的帧一个都不多
#  18. 外部输入一律容错：stdin 任一字段类型不符只影响该项（jq 里先 objects 过滤）；
#      配置数值按十进制规范化（10#，免得 08 被当成非法八进制）
#  19. 缓存读取拒绝符号链接（-L）；生命周期清理只在默认私有根清普通文件（含跨档提示的 seen 文件、共享额度的 quota 文件与它的 .lock）与超龄的空/仅含 owner 锁目录，
#      不递归任意子目录、不碰色板 / 状态页，显式 CLAUDE_SL_TMP 不清理。会话状态
#      （claude-statusline-*.json）另加 transcript 守卫，见 docs/DECISIONS.md
#  20. --facts（自述模式）分支及其之前的全部代码保持 bash 3.2 可跑、且没有副作用：仓库里的
#      诊断工具靠它取配置解析结果、路径与阈值，不另抄一份（判据只在本脚本一处）
#
# 开发：bash run_tests.sh（隔离沙箱，不碰线上缓存）；安装：bash install.sh
# 调试渲染：bash install.sh 之后，用 CLAUDE_SL_NO_REFRESH=1 手工喂 stdin（见 tests/_util.py）
#

# ── 非 UTF-8 locale 守卫 ────────────────────────────────────────────────
# GB2312、GBK、Big5、SJIS、eucJP 这类 locale 下 bash 按双字节切源码里的中文，切剩的半个字符会吃掉后面的引号，
# 整个脚本语法错误、一行都不出。不是 UTF-8 就一律按字节处理：画面与 C locale 相同。要放在第一句代码之前。
_u=$'\xe2\x80\xa6'; [ "${#_u}" = 1 ] || export LC_ALL=C   # 「…」的三个字节在 UTF-8 下才算一个字符

# ── bash 版本守卫（约束 14）─────────────────────────────────────────────
# 关联数组需要 bash ≥ 4.2；macOS 自带 /bin/bash 是 3.2。
# 先换用常见位置的 ≥4.2 bash 重跑，找不到就只输出「模型 · ctx%」的最简行。
# --facts（自述模式，见下）不走守卫：它只用到 3.2 也有的语法，最坏环境里也要能回答问题。
# 最简行与完整状态栏共用上下文百分比。+ 0 把 -0.0 归一为 0。
read_frame() {
  # 原始 NUL 不属于 JSON；jq 1.6 会忽略末尾的 NUL，须在交给 jq 前识别。
  if IFS= read -r -d '' input; then input=""; fi
}
JQ_CONTEXT='
  def display: gsub("[\u2028\u2029]"; " ");
  def frame: select(length == 1) | .[0] | objects;
  def obj: if type == "object" then . else {} end;
  def clamp: (if . < 0 then 0 elif . > 100 then 100 else . end) + 0;
  def ctx_percent:
    ((.used_percentage | numbers) // (.remaining_percentage | numbers | 100 - .) // null)
    | if . == null then null else clamp | round end;
  def claude_summary:
    {model: ((.model | obj | .display_name | strings | display) // ""),
     context: (.context_window | obj | ctx_percent)};
'
BASH_MIN=402             # 主版本 × 100 + 次版本
if [ "${1:-}" != --facts ] && [ $(( ${BASH_VERSINFO[0]:-0} * 100 + ${BASH_VERSINFO[1]:-0} )) -lt "$BASH_MIN" ]; then
  for b in /opt/homebrew/bin/bash /usr/local/bin/bash /usr/bin/bash; do
    [ -x "$b" ] && "$b" -c '[ $((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1])) -ge "$1" ]' _ "$BASH_MIN" 2>/dev/null \
      && exec "$b" "$0" "$@"
  done
  [ "${1:-}" = "--refresh" ] && exit 0
  read_frame
  jq -rs "$JQ_CONTEXT"'frame | claude_summary | [.model,
    (.context | numbers | tostring + "%")]
    | map(gsub("\\p{Cc}"; "") | select(length > 0)) | join(" · ")' 2>/dev/null <<< "$input"
  exit 0
fi

# 缓存 / 锁 / 状态文件按不可信磁盘数据对待：只给本人读写（0600 / 0700）。
# 后台临时文件另用 mktemp（O_EXCL），防止共享 /tmp 里的符号链接预置。
umask 077
unset CDPATH   # 相对工作目录按调用位置解析，忽略交互 shell 的目录搜索路径

VERSION=1.8.0           # 发布版本（与 git tag v<版本> 对应）；诊断工具经 --facts 报出，提 issue 时带上
# ── 可调参数 ────────────────────────────────────────────────────────────
THEME=auto               # auto | tokyonight | dracula | catppuccin | onedark | nord
GLYPHS=nerd              # nerd | ascii（终端字体没有 Nerd Font 时用 ascii）
SAFE_MARGIN=4            # 预留给界面内置边距的列数（截图反推，见「响应式」）
TRUNCATE_LENGTH=3        # 目录保留的末尾段数（starship truncation_length）
WARN_AT=50               # 额度已用 ≥ 此值才显示 5h 重置时间与 7d（低于且无风险时隐藏）
BAD_AT=80                # 额度已用 ≥ 此值 → 红
CTX_WARN=70              # ctx 已用 ≥ 此值 → 黄（与额度阈值分开）
CTX_BAD=90               # ctx 已用 ≥ 此值 → 红
CRIT_AT=95               # 额度已用 ≥ 此值 → 强红；ctx 还要同时 ≥ CTX_BAD（T_CRIT，文字只有 tokyo-glass 与红色有别；MOTION=on 时液面还会呼吸）
PILL_STYLE=tint          # 胶囊风格：tint cool jewel glass mono pastel tokyo-glass（见 statusline-theme.py STYLES）
PILL_CHROMA=12           # tint 风格的淡染彩度（0 = 所有胶囊同一底色）
GAUGE=on                 # on | off：ctx / 5h / 7d / 日预算与网关限额胶囊的底色按已用百分比从左填起（液位）
MOTION=on                # on | off：动效——告警液面呼吸、百分比跨档时反显几秒（依赖 refreshInterval，见 DECISIONS）
FLASH_SECS=6             # 跨档提示（百分比反显）持续的秒数
TURN_LIVE=10             # 本轮花费最近一次上涨后，保持亮色的秒数（MOTION=on）
MISS_LIVE=300            # 缓存意外失效后，cache miss 提示保留的秒数
STATUS_PAGE=off           # on | off：是否定时请求 status.claude.com（off 时零网络请求、不显示服务状态）
STATUS_TTL=60            # claude 状态页拉取间隔（秒）
STATUS_STALE=600         # 状态缓存超过此秒数未更新 → 整项隐藏（宁缺勿假）
STATUS_URL=https://status.claude.com/api/v2/status.json
THEME_TTL=300            # 色板重算间隔（秒）：跟随 iTerm profile / 系统深浅色切换
TOK_MIN_GAP=10           # 输入都未变时，token 助手最少间隔（秒）
TOK_STALE=900            # token 缓存超过此秒数判陈旧：里面的读数隐藏（宁缺勿假）
LOCK_STALE=30            # 后台刷新锁超过此秒数视为残锁
CACHE_MAX_AGE=30         # 默认根内 token / skip / git 缓存、残留临时文件与空/仅含 owner 刷新锁目录的保留天数
                         # （会话状态另外要求记录里的 transcript 已不存在；后台每天清一次）
PRUNE_GAP=86400          # 两次清理的最小间隔（秒）
PALETTE_V=8              # 色板缓存格式版本：theme.py 新增 / 改名键时 +1，首行不符即重算
                         # v5：新增 X_*（256 色复核后的备用色号）
                         # v6：新增 F_* / E_* / B_*（液位胶囊），首行加 gauge 段；v7：再加 F/E/B_USD（日预算 / 网关限额）；
                         # v8：再加 F_NEU / E_NEU（cache 将过期胶囊的液位）
JQ_MIN=1.6
PY_MIN=3.9               # 两个 python 助手要求的最低版本（str.removesuffix 是 3.9，math.dist 是 3.8）
TOK_V=7                  # token 缓存格式版本：键的含义变了就 +1，首行不符的缓存整份不读
# token 缓存「键:变量:归属」（键见 statusline-tokens.py 的 FIELDS，契约测试守护）。必须写在一行里。
# 变量为空 = 只用于核对、不落变量。归属 = 这个读数只在什么还对得上时有效，字母可组合，空 = 只随整份缓存过期：
#   5 / 7 / g  采样时的 5h / 7d / 网关窗口仍是本帧的窗口，且预测时刻没过
#   b          日预算的预测时刻没过
#   d          采样那天没过完
#   s          计价来源没变（订阅 ↔ 中转站、换计价配置）
#   p          还是同一问
# 以后加读数只要在这里写明它属于谁：哪些归属失效、怎么判，读缓存处统一处理，不用另列清空名单。
TOK_MAP=" in:t_in: out:t_out: turnid:: turn:p_turn:sp turnat:p_turnat:sp comp:comp: q5lv:q5lv:5 q5out:q5out:5 q7lv:q7lv:7 q7out:q7out:7 dlv:dlv:sdb dout:dout:sdb rcost:r_cost:s runpriced:r_unpriced:s rtoday:r_today:sd rlimit:r_limit:sd hit:t_hit: splv:splv:g spout:spout:g msgs:msgs: hit0:t_hit0: q5reset:: q7reset:: spwindow:: rdate:: rglobal:r_global:sd runcertain:r_uncertain:s q5eta:: q7eta:: deta:: speta:: rsource:r_source:s rpartial:r_partial:s rend:: ralert:r_alert:sd rest:r_est:s rgest:r_gest:s rstate:r_state:sd hitpart:t_hitpart: q5raw:: q7raw:: "
# 全部缓存 / 锁 / 状态文件的根。显式 CLAUDE_SL_TMP（预览 / 测试）由调用方负责隔离；
# 否则用每用户私有目录 $TMPDIR/claude-sl-<uid>（0700），不再落到共享 /tmp。
# 根必须是本人拥有的真实目录：符号链接（哪怕是本人建的）一律不跟随。
root_ok() { [ -d "$1" ] && [ ! -L "$1" ] && [ -O "$1" ]; }
SLT_OK=0
if [ -n "${CLAUDE_SL_TMP:-}" ]; then
  SLT=$CLAUDE_SL_TMP
  while [ "${SLT%/}" != "$SLT" ] && [ "$SLT" != "/" ]; do SLT=${SLT%/}; done
  # 相对路径要在入口处钉成绝对路径：同步路径与后台刷新都会 cd 到工作目录，之后 put / release_lock
  # 拿相对路径就落到别的目录（git 缓存写不进去、刷新锁目录留成残锁）。回写环境变量，派生出的
  # 刷新进程（cwd 已不同）才解析到同一处
  case $SLT in /*) ;; *) SLT=${PWD%/}/$SLT; CLAUDE_SL_TMP=$SLT ;; esac
else
  tmpdir=${TMPDIR:-/tmp}; tmpdir=${tmpdir%/}
  case $tmpdir in ''|/*) ;; *) tmpdir=${PWD%/}/$tmpdir; TMPDIR=$tmpdir ;; esac   # 同上：相对 TMPDIR（TMPDIR=/ 剥掉斜杠后为空，仍是根）
  SLT=$tmpdir/claude-sl-${UID:-0}
fi
root_ok "$SLT" && SLT_OK=1
GIT_TTL=5                # git 缓存刷新间隔（秒）；.git/HEAD 或 index 变了立即刷新
CCSWITCH_DB="$HOME/.cc-switch/cc-switch.db"
COST_SOURCE=local
DAILY_BUDGET=""
MODEL_PRICES=""
DATED_PRICES=""
BUDGET_ZONE=""
PRICE_RE='^[A-Za-z0-9_./:@+-]+(,[0-9]{1,6}(\.[0-9]{1,9})?){5}$'
BUDGET_RE='^[0-9]{1,6}(\.[0-9]{1,2})?$'
# 1M 后缀是窗口标记，不是另一张价格表。仅剥模型份里的末尾标记，余下按原规则验证；
# 缓存键、历史价与 --facts 都看同一个规范化结果。保留 bash 3.2 兼容。
normalize_price() {
  local model=${1%%,*}
  PRICE_ROW=${model%\[1[mM]\]}${1#"$model"}
  [[ $PRICE_ROW =~ $PRICE_RE ]]
}
# 价格生效时间必须是真实时刻（只查外形会放过 2026-02-30，计价助手遇到它整体报错）：
# 年 ≥ 1970、日不超过当月天数（含闰年）、时 ≤ 23、分秒 ≤ 59、UTC 偏移 ≤ 23:59。纯内建，bash 3.2 可跑。
valid_ts() {
  local re='^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(Z|[+-]([0-9]{2}):([0-9]{2}))$'
  local y mo d dim
  [[ $1 =~ $re ]] || return 1
  y=$((10#${BASH_REMATCH[1]})); mo=$((10#${BASH_REMATCH[2]})); d=$((10#${BASH_REMATCH[3]}))
  [ "$y" -ge 1970 ] && [ "$mo" -ge 1 ] && [ "$mo" -le 12 ] || return 1
  case $mo in
    2) dim=28; (( y % 4 == 0 && (y % 100 != 0 || y % 400 == 0) )) && dim=29 ;;
    4|6|9|11) dim=30 ;;
    *) dim=31 ;;
  esac
  [ "$d" -ge 1 ] && [ "$d" -le "$dim" ] || return 1
  [ $((10#${BASH_REMATCH[4]})) -le 23 ] && [ $((10#${BASH_REMATCH[5]})) -le 59 ] && [ $((10#${BASH_REMATCH[6]})) -le 59 ] || return 1
  [ -z "${BASH_REMATCH[8]}" ] || { [ $((10#${BASH_REMATCH[8]})) -le 23 ] && [ $((10#${BASH_REMATCH[9]})) -le 59 ]; }
}

# ── 默认降级序列（逐项裁定去留的产物，见 docs/DECISIONS.md）────────────────
# 宽度不够时从前往后逐步执行，放得下即停。每步一个动作：
#   drop <项>    丢弃该项            shrink <项>  换成下一种更短的写法（多级写法可出现多次）
# 没有 drop 步骤的项永不丢弃（现为 dir git gitst model ctx ctxin q5 cache hit io）；
# 额度（q7 / day / spend）进入风险态时，其 drop 步骤自动失效。
# 配置文件里写了任何 step 行，就整体替换这份默认序列。
STEPS=(                                               # 逐项裁定去留，见 docs/DECISIONS.md
  "drop api" "drop msgs" "drop today" "drop claudem" "drop q7r" "shrink io" "drop q5r" "drop cachet"
  "drop comp" "drop recache" "shrink git" "shrink dir" "shrink hit" "drop q7" "drop turn"
  "shrink q5out" "shrink q7out" "shrink dout" "shrink q5" "shrink q7" "shrink spend" "shrink spout" "drop day" "drop spend" "drop cost"
  "shrink claude" "drop claude" "drop dout" "drop spout" "drop q7out" "drop q5out"
  "shrink ctx" "shrink cache" "shrink model" "shrink model" "shrink model"
)
# 合法的项名（配置文件里写错的项名会被忽略）。必须写在一行里：判定按「空格 + 项名 + 空格」
# 匹配，折行会让行尾那一项后面跟的是换行——today 曾因此被当成非法项名。
ITEM_IDS=" dir git gitst model ctx ctxin q5 q5r q5out q7 q7r q7out cost turn day dout today spend spout cache recache claude claudem comp cachet hit io api msgs "

# ── 用户配置文件（覆盖上面的参数与优先级；不存在则全用默认）──────────────
# 格式：每行「键 = 值」，# 开头为注释。只认白名单里的键，值不合法则忽略——
# 用 read 逐行解析而非 source，配置文件里的任何内容都不会被当作代码执行。
# 后台进程从工作区启动，沿用前台实际读到的配置目录。
case ${XDG_CONFIG_HOME:-} in ''|/*) ;; *) XDG_CONFIG_HOME=${PWD%/}/$XDG_CONFIG_HOME ;; esac
SL_CONF="${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf"
# CONF_UNKNOWN / CONF_BAD 记下不认识的键与不合法的值：渲染照旧忽略它们，--facts 把它们报给诊断工具。
CONF_READ=0; CONF_UNKNOWN=""; CONF_BAD=""
if [ -f "$SL_CONF" ] && [ -r "$SL_CONF" ]; then
  CONF_READ=1; CONF_STEPS=()
  while IFS='=' read -r k v || [ -n "$k" ]; do      # || -n：末行没有换行符时 read 返回非零，但变量已赋值
    # Windows 编辑器存的配置：去掉开头的 BOM 与行尾的 CR（step 行按原文 rv 解析，[[:space:]] 管不到它）
    k=${k#$'\xef\xbb\xbf'}; k=${k//[[:space:]]/}; v=${v%%#*}; rv=${v//$'\r'/}; v=${v//[[:space:]]/}
    case "$k" in
      ''|\#*) ;;
      cost_source) case "$v" in local|ccswitch) COST_SOURCE=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      daily_budget_usd)
        if [[ $v =~ $BUDGET_RE && $v == *[1-9]* ]]; then DAILY_BUDGET=$v; else CONF_BAD="$CONF_BAD $k"; fi ;;
      budget_timezone)
        if [[ $v =~ ^[a-zA-Z0-9_+/.-]+$ && $v != /* && $v != *..* ]]; then BUDGET_ZONE=$v; else CONF_BAD="$CONF_BAD $k"; fi ;;
      model_price_at)
        ts=${v%%,*}
        if valid_ts "$ts" && normalize_price "${v#*,}"; then
          row="$ts,$PRICE_ROW"
          if [ "${#row}" -le 1140 ] && [ "${#DATED_PRICES}" -lt 32000 ]; then
            DATED_PRICES="$DATED_PRICES$row;"
            continue
          fi
        fi
        CONF_BAD="$CONF_BAD $k" ;;
      model_price)
        if normalize_price "$v" && [ "${#PRICE_ROW}" -le 1104 ] && [ "${#MODEL_PRICES}" -lt 32000 ]; then
          MODEL_PRICES="$MODEL_PRICES$PRICE_ROW;"
        else CONF_BAD="$CONF_BAD $k"; fi ;;
      theme)  case "$v" in auto|tokyonight|dracula|catppuccin|onedark|nord) THEME=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      glyphs) case "$v" in nerd|ascii) GLYPHS=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      gauge)  case "$v" in on|off) GAUGE=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      motion) case "$v" in on|off) MOTION=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      status_page) case "$v" in on|off) STATUS_PAGE=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      pill_style) case "$v" in tint|cool|jewel|glass|mono|pastel|tokyo-glass) PILL_STYLE=$v ;; *) CONF_BAD="$CONF_BAD $k" ;; esac ;;
      safe_margin|truncate_length|warn_at|bad_at|ctx_warn|ctx_bad|crit_at|pill_chroma)
        case "$v" in ''|*[!0-9]*|??????????*) CONF_BAD="$CONF_BAD $k" ;; *) v=$((10#$v)); case "$k" in   # 约束 18：08 不当八进制，限 ≤9 位防 64 位回绕
          safe_margin) SAFE_MARGIN=$v ;; truncate_length) TRUNCATE_LENGTH=$v ;;
          warn_at) WARN_AT=$v ;; bad_at) BAD_AT=$v ;;
          ctx_warn) CTX_WARN=$v ;; ctx_bad) CTX_BAD=$v ;; crit_at) CRIT_AT=$v ;;
          pill_chroma) if [ "$v" -le 40 ]; then PILL_CHROMA=$v; else CONF_BAD="$CONF_BAD $k"; fi ;; esac ;; esac ;;
      step)
        read -r act sid_ extra <<< "$rv"
        [ "$sid_" = rate ] && sid_=turn                   # 旧项名：$/h 改成本轮花费后，配置里的 step = drop rate 继续有效
        case "$act" in
          drop|shrink) if [ -z "$extra" ] && [[ "$ITEM_IDS" == *" $sid_ "* ]]; then CONF_STEPS+=("$act $sid_")
                       else CONF_BAD="$CONF_BAD step($act $sid_)"; fi ;;
          *) CONF_BAD="$CONF_BAD step($act)" ;;
        esac ;;
      *) CONF_UNKNOWN="$CONF_UNKNOWN $k" ;;
    esac
  done < "$SL_CONF"
  [ "${#CONF_STEPS[@]}" -gt 0 ] && STEPS=("${CONF_STEPS[@]}")
fi

# 助手脚本（statusline-tokens.py / statusline-theme.py）与本脚本放在同一目录，按本脚本的
# 绝对路径定位——不依赖 CLAUDE_CONFIG_DIR，也不怕被相对路径调用后 cd 走（后台刷新会 cd 到工作目录）
SELF=${BASH_SOURCE[0]}; [ "${SELF#/}" = "$SELF" ] && SELF="$PWD/$SELF"
HERE=${SELF%/*}
# py <脚本 | -c 代码> [参数…]：跑 python3，一律从脚本所在目录启动。python3 可能是 pyenv / asdf / mise 的垫片，按工作
# 目录里钉的版本选解释器：项目钉的版本没装或低于 PY_MIN 时，在项目目录里启动的助手一个都跑不起来。参数里的路径要是绝对路径。
py() { (cd "$HERE" && exec python3 -I "$@"); }

# PK 返回 UTF-8 字节的 FNV-1a 64 位摘要，热路径只用 bash 内建。
fnv64() {
  local LC_ALL=C k=$1 h=-3750763034362895579 i c
  for (( i = 0; i < ${#k}; i++ )); do
    printf -v c '%d' "'${k:i:1}"
    h=$(( (h ^ (c & 255)) * 1099511628211 ))
  done
  printf -v PK '%016x' "$h"
}

# 默认目录兼容已有路径。自定义 Claude 根在 cd 前钉住，刷新和渲染使用同一命名空间。
case ${CLAUDE_CONFIG_DIR:-} in ''|/*) ;; *) CLAUDE_CONFIG_DIR=${PWD%/}/$CLAUDE_CONFIG_DIR ;; esac
scope=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
while [ "${scope%/}" != "$scope" ] && [ "$scope" != "/" ]; do scope=${scope%/}; done
scoped=0
if [ "$scope" != "$HOME/.claude" ]; then
  fnv64 "$scope"
  scoped=1
  if [ -n "${CLAUDE_SL_TMP:-}" ]; then
    base_safe=$SLT_OK                    # 显式根自身先通过检查，不能靠嵌套 profile 子目录绕过
    SLT="$SLT/profile-$PK"
  else
    base_safe=0
    SLT="$SLT-profile-$PK"
  fi
  SLT_OK=0
  if [ -z "${CLAUDE_SL_TMP:-}" ] || [ "$base_safe" = 1 ]; then root_ok "$SLT" && SLT_OK=1; fi
fi

# 缺失的私有根（默认根 / profile 子目录）按需创建（0700）。显式 CLAUDE_SL_TMP 且 scoped 时，父根必须先过
# root_ok，免得借嵌套 profile 目录绕过检查；显式且不 scoped 时绝不创建（那是调用方自己的目录）。
ensure_slt_dir() {
  [ "$SLT_OK" = 1 ] && return 0
  if [ -n "${CLAUDE_SL_TMP:-}" ]; then
    [ "$scoped" = 1 ] && root_ok "${SLT%/*}" || return 0
  fi
  mkdir -m 700 "$SLT" 2>/dev/null
  root_ok "$SLT" && SLT_OK=1
}

DATA_ROOT="$scope/.cc-pills"
if [ -n "${CLAUDE_SL_TMP:-}" ]; then DATA_ROOT="$SLT/usage"; fi
if [ "${1:-}" = --history ]; then
  if [ -n "${CLAUDE_SL_TMP:-}" ]; then
    # profile 子目录由刷新按需创建；--history 首次调用（尚未刷新）同样创建，而不是静默退出
    ensure_slt_dir
    [ "$SLT_OK" = 1 ] || exit 1
  fi
  py "$HERE/statusline-history.py" "$DATA_ROOT" "$SLT" "${2:-prices}"
  exit
fi

# 常规 ID 保留原名。特殊 ID 只用小写 ASCII，避免路径分隔、大小写与 Unicode 归一化混用。
session_key() {
  local LC_ALL=C id=$1 i byte
  # 参数截尾始终区分大小写，即使调用方导出了 BASHOPTS=nocasematch。
  if [ "${#id}" -le 180 ] && [ "${id%%[!a-z0-9-]*}" = "$id" ]; then
    skey=$id
  elif [ "${#id}" -le 89 ]; then
    skey=_x
    for (( i = 0; i < ${#id}; i++ )); do
      printf -v byte '%d' "'${id:i:1}"
      printf -v byte '%02x' "$((byte & 255))"
      skey+=$byte
    done
  else
    fnv64 "$id"; skey="_h${PK}-${#id}"
  fi
}

# git 缓存与 $PWD 不经过 jq。固定 C locale，避免 Linux 的 UTF-8 [[:cntrl:]] 在替换为空格前
# 吞掉 U+2028 和 U+2029。先删 C0 和 DEL，再按字节循环删 UTF-8 C1（U+0080–U+009F）。
# \xc2 \x01 \x9b 删掉中间的 C0 会拼出 CSI，\xc2 \xc2 \x80 \x9b 删一次也会拼出 CSI。
clean_display() {
  local LC_ALL=C _s=${!1}
  _s=${_s//[[:cntrl:]]/}
  while [[ $_s == *$'\xc2'[$'\x80'-$'\x9f']* ]]; do _s=${_s//$'\xc2'[$'\x80'-$'\x9f']/}; done
  # 仅处理显示文本，保留原始路径与会话标识用于缓存查找。
  _s=${_s//$'\xe2\x80\xa8'/ }
  printf -v "$1" '%s' "${_s//$'\xe2\x80\xa9'/ }"
}
# 路径 → 缓存文件名用的键 → 全局 PK。可逆转义（_ → _u、空格 → _s、/ → _d、大写 X → _cX），不同路径
# 不撞名——缓存根在不区分大小写的文件系统上（macOS 默认的 APFS）也不撞：只差大小写的两个目录此前
# 落到同一个文件，互相显示对方的分支（11-25）；
# 超过 180 字节（APFS 文件名上限 255 字节）改为 FNV-1a 64 位哈希 + 末段可读部分（2026-10-28
# 终审：此前直接用全路径，超长目录的 git 缓存永远写不进去，每次渲染都同步跑 git）。
# 色板键也用它，所以定义在 --facts 之前，保持 bash 3.2 可跑
pathkey() {
  local k=$1 c
  k=${k//_/_u}; k=${k// /_s}; k=${k//\//_d}
  for c in A B C D E F G H I J K L M N O P Q R S T U V W X Y Z; do
    case $k in *$c*) k=${k//$c/_c$c} ;; esac
  done
  local LC_ALL=C
  if [ "${#k}" -gt 180 ]; then
    fnv64 "$k"
    c=${k: -60}; c=${c//[^A-Za-z0-9_]/}
    PK="h${PK}_${c}"
  else
    PK=$k
  fi
}

if [ "${TERM_PROGRAM:-}" = iTerm.app ] || [ "${LC_TERMINAL:-}" = iTerm2 ]; then   # tmux 里也有 LC_TERMINAL
  PKEY="iterm-${ITERM_PROFILE:-default}"
else
  PKEY="term-${TERM_PROGRAM:-other}"     # 非 iTerm 不读 profile，同一种终端共用一份
fi
# 色板按 profile 背景算，键必须一一对应：此前把非 [A-Za-z0-9_-] 一律换成 _，「深色」「浅色」、
# 「Dark Mode」「Dark_Mode」落到同一个文件，谁先刷新就用谁的颜色。改用 pathkey 的可逆转义，
# 只剔除控制字符（不能进文件名与 --facts 的行）
clean_display PKEY; pathkey "$PKEY"; PKEY=$PK
THEME_CACHE="${SLT}/claude-sl-theme-${PKEY}.cache"
# 色板缓存首行应有的样子；带格式版本 v$PALETTE_V，旧版脚本生成的缓存首行不符即重算
THEME_WANT="THEME=${THEME}/${PILL_CHROMA}/${PILL_STYLE}/${GAUGE}/v${PALETTE_V}"

if [ "$GLYPHS" = ascii ]; then
  GLYPH_BRANCH=""; PL_LCAP=" "; PL_RCAP=" "
else
  GLYPH_BRANCH=$'\xee\x82\xa0 '  # U+E0A0 分支 + 空格
  PL_LCAP=$'\xee\x82\xb6'        # U+E0B6 胶囊左半圆
  PL_RCAP=$'\xee\x82\xb4'        # U+E0B4 胶囊右半圆
fi

# 约束 12：mtime / size。macOS 直接调 /usr/bin/stat（BSD）；其余先 GNU 后 BSD
if [ "${OSTYPE#darwin}" != "$OSTYPE" ] && [ -x /usr/bin/stat ]; then
  # 函数体只有这一条外部命令：调用处的 $(mtime …) 只 fork 一次（先前函数里再套一层 $() 是两次）。BSD stat 成功时只打印一个整数，失败时无输出
  mtime() { /usr/bin/stat -f %m "$1" 2>/dev/null; }
  transcript_sig() { /usr/bin/stat -Lf %d:%i:%z:%m -- "$1" 2>/dev/null; }
else
  mtime() {
    local m; m=$(stat -c %Y "$1" 2>/dev/null) || m=$(stat -f %m "$1" 2>/dev/null)
    case $m in ''|*[!0-9]*) m="" ;; esac     # GNU 的 -f 是文件系统信息：多行文本按取不到处理
    printf '%s' "$m"
  }
  transcript_sig() { stat -Lc %d:%i:%s:%Y -- "$1" 2>/dev/null || stat -Lf %d:%i:%z:%m -- "$1" 2>/dev/null; }
fi
# 缓存读取前确认：是普通文件、可读、不是符号链接、且属于当前用户。跨用户预置的同名
# 文件一律不读（-f / -r / -L / -O 都是内建，不 fork）。
cache_ok() { [ -f "$1" ] && [ -r "$1" ] && [ ! -L "$1" ] && [ -O "$1" ]; }
# 缓存里的十进制时间戳在算术前限制到 18 位，防止整数回绕后被当成新鲜。
# not_future <时间戳> <变量名>：落在未来的时间戳（时钟回拨遗留）按 0 = 很旧算。所有
# 节流都以「now - 时间戳」判新旧，不夹的话回拨多久，缓存、清理、状态页与残锁就冻结多久。
not_future() { if [ "${1:-0}" -gt "$now" ]; then printf -v "$2" '%s' 0; else printf -v "$2" '%s' "${1:-0}"; fi; }
# put <目标> <临时名> <内容>：同目录临时文件 + mv 原子替换，失败不留残渣。临时名统一落在
# .claude-sl-* 下，被杀进程的遗留由每日清理按这个前缀收走。
put() {
  local t
  [ ! -d "$1" ] || return 1
  t=$(mktemp "${SLT}/.claude-sl-$2.XXXXXX" 2>/dev/null) || return 1
  printf '%s\n' "$3" > "$t" 2>/dev/null && mv -f "$t" "$1" 2>/dev/null && return 0
  rm -f "$t" 2>/dev/null; return 1
}

# 设了非官方 ANTHROPIC_BASE_URL → 真（模式判定的后半句，见头部「费用口径」）
relay_env() {
  local LC_ALL=C url=${ANTHROPIC_BASE_URL:-} authority restore=0 rc=0
  [ -n "$url" ] || return 1
  # HTTPS 的协议名与主机名不区分大小写。--facts 也在 bash 3.2 上运行。
  if ! shopt -q nocasematch; then shopt -s nocasematch; restore=1; fi
  case $url in https://*)
    authority=${url#*://}; authority=${authority%%[/?#]*}
    case $authority in api.anthropic.com|api.anthropic.com:443) rc=1 ;; esac
    ;;
  esac
  [ "$restore" = 0 ] || shopt -u nocasematch
  return "$rc"
}
# 渲染要用到的全部颜色键：load_palette 判缺键、同步路径改写成 SGR 片段共用这一份。必须写在一行里。
PAL_KEYS="P_NEU P_GIT P_MODEL P_CTX P_Q5 P_Q7 P_USD P_TAIL T_NEU T_SEC T_DIR T_GIT T_MODEL T_TER T_CRIT L_CTX L_QUOTA L_Q7 L_USD T_WARN T_BAD T_MUTED T_DIM"
# 液位胶囊（gauge=on）另要这十四个：已填 F / 未填 E / 呼吸的另一档 B；cache 将过期的告警胶囊只有 F / E（不会强红，不呼吸）
[ "$GAUGE" = on ] && PAL_KEYS="$PAL_KEYS F_CTX F_Q5 F_Q7 F_USD E_CTX E_Q5 E_Q7 E_USD B_CTX B_Q5 B_Q7 B_USD F_NEU E_NEU"
# 读色板缓存 → P_* / T_* / L_* / W_* / X_*；NC=0 表示本轮可以上色，PAL_OK 是不看终端色深时的结论，
# CDEPTH 是色深（2 真彩 / 5 256 色 / 0 无色）。同步路径与 --facts 共用这一份判定。
load_palette() {
  local k v n
  NC=1; cache_theme=""
  # shellcheck disable=SC2086  # 有意展开成变量名单
  unset W_ACC $PAL_KEYS
  # 后台一轮可能读取两次。可选色号和字重也不能沿用旧值或继承调用者环境。
  for k in $PAL_KEYS; do unset "X_$k"; done
  if [ "$SLT_OK" = 1 ] && cache_ok "$THEME_CACHE"; then
    while IFS='=' read -r k v || [ -n "$k" ]; do
      case "$k" in
        *[!A-Z0-9_]*) ;;                            # 键要当 printf -v 的目标名：下标里的 $(…) 会被求值
        THEME)   cache_theme=$v ;;                  # 不可直接赋给 THEME：会覆盖脚本设定
        W_ACC)   case "$v" in 1|22) W_ACC=$v ;; esac ;;    # 只认加粗与常规字重
        X_*)                                        # 256 色备用色号：纯十进制 16–255
          case "$v" in ''|*[!0-9]*) ;; *)           # 先去掉前导 0，位数超限就不进 $((10#…))
            n=${v#"${v%%[!0]*}"}; [ "${#n}" -le 3 ] &&
              { n=$((10#${n:-0})); [ "$n" -ge 16 ] && [ "$n" -le 255 ] &&
                printf -v "$k" '%s' "$n"; } ;;
          esac ;;
        P_*|T_*|L_*|F_*|E_*|B_*)                    # 严格三段 R;G;B，防止 256 色算术报错
          case "$v" in ''|*[!0-9\;]*|*\;\;*|\;*|*\;|*\;*\;*\;*) ;;
            *\;*\;*) printf -v "$k" '%s' "$v" ;; esac ;;
      esac
    done < "$THEME_CACHE"
    # 只改了 pill_chroma / pill_style 时先沿用旧色板（后台按首行不符重算），免得闪一次无色
    if [ "${cache_theme%%/*}" = "$THEME" ] && [ -n "${P_CTX:-}" ]; then
      # 旧版色板缓存缺少后加的键时回退到同层级的旧键：否则会拼出 "38;m" 这种非法 SGR，
      # iTerm 连带丢掉该格底色（2026-10-28 实测：模型、尾段胶囊只剩两端圆角帽）
      : "${P_GIT:=$P_NEU}" "${P_MODEL:=$P_NEU}" "${P_CTX:=$P_NEU}" "${P_Q5:=$P_NEU}" "${P_Q7:=$P_NEU}"
      : "${P_USD:=$P_NEU}" "${P_TAIL:=$P_NEU}" "${T_MODEL:=$T_NEU}" "${T_TER:=$T_SEC}" "${T_CRIT:=$T_BAD}"
      : "${L_Q7:=$L_QUOTA}"
      # 升级前的旧色板（首行不符、等后台重算）没有液位的三色：先按胶囊底色显示，免得闪一次无色
      if [ "$GAUGE" = on ] && [ "$cache_theme" != "${THEME_WANT#THEME=}" ]; then
        : "${F_CTX:=$P_CTX}" "${E_CTX:=$P_CTX}" "${B_CTX:=$P_CTX}" "${F_Q5:=$P_Q5}" "${E_Q5:=$P_Q5}" "${B_Q5:=$P_Q5}"
        : "${F_Q7:=$P_Q7}" "${E_Q7:=$P_Q7}" "${B_Q7:=$P_Q7}" "${F_USD:=$P_USD}" "${E_USD:=$P_USD}" "${B_USD:=$P_USD}"
        : "${F_NEU:=$P_NEU}" "${E_NEU:=$P_NEU}"
      fi
      # 回退之后渲染要用的键还有空的（写了一半 / 手工改过的色板，缺 T_SEC、T_DIM 这类没有旧键可退的）
      # → 整份不用、等后台重算：照用的话缺的那一个同样拼出非法 SGR（12-10）
      NC=0; for k in $PAL_KEYS; do [ -n "${!k}" ] || NC=1; done
    fi
  fi
  PAL_OK=$((1 - NC))
  case "${COLORTERM:-}" in
    truecolor|24bit) CDEPTH=2 ;;
    *) case "${TERM:-}" in *256color*) CDEPTH=5 ;; *) CDEPTH=0; NC=1 ;; esac ;;
  esac
}

# 后台复用渲染器的可用性判定：首行匹配但缺键 / 键损坏的缓存也需要重算。
palette_current() {
  local header
  cache_ok "$THEME_CACHE" && IFS= read -r header < "$THEME_CACHE" && [ "$header" = "$THEME_WANT" ] || return 1
  load_palette
  [ "$PAL_OK" = 1 ]
}

# ── 自述模式（--facts）──────────────────────────────────────────────────
# 把本脚本解析出的配置、路径与常量按「键=值」逐行打出来，给仓库里的诊断工具读。那些判据
# 此前在诊断侧各抄一份、靠比对源码文本的测试对齐，抄的那份错了也没人知道（配置末行无换行
# 符那次，两边错得一模一样）。只读：不读 stdin、不建目录、不派生后台刷新。到这里为止的
# 代码必须保持 bash 3.2 可跑（不用关联数组）——诊断要在只有系统 bash 的机器上也能工作。
# --facts 的值按行传：反斜杠、换行与回车转义成 \\、\n、\r（诊断工具反转义），路径含换行也能完整送达。
facts_enc() {
  local v=$1
  v=${v//\\/\\\\}
  v=${v//$'\n'/\\n}
  v=${v//$'\r'/\\r}
  printf '%s' "$v"
}
if [ "${1:-}" = --facts ]; then
  load_palette
  slt_explicit=0; [ -n "${CLAUDE_SL_TMP:-}" ] && slt_explicit=1
  relay=0; relay_env && relay=1
  tok_keys=""; for m in $TOK_MAP; do tok_keys="$tok_keys ${m%%:*}"; done
  facts_line() { printf '%s=%s\n' "$1" "$(facts_enc "$2")"; }
  printf '%s\n' "cc-pills-facts=6"
  facts_line version "$VERSION"
  facts_line bash_min "$((BASH_MIN / 100)).$((BASH_MIN % 100))"
  facts_line py_min "$PY_MIN"
  facts_line jq_min "$JQ_MIN"
  facts_line conf "$SL_CONF"
  facts_line conf_readable "$CONF_READ"
  # 时区名外形合法不等于存在：只在这里核实（渲染路径不增加进程）。没有 python3 或 zoneinfo 时不判
  if [ -n "$BUDGET_ZONE" ] && [[ " $CONF_BAD " != *" budget_timezone "* ]] && command -v python3 >/dev/null 2>&1; then
    py -c 'import sys
try:
    import zoneinfo
except ImportError:
    sys.exit(0)
try:
    zoneinfo.ZoneInfo(sys.argv[1])
except Exception:
    sys.exit(3)' "$BUDGET_ZONE" >/dev/null 2>&1
    [ $? -eq 3 ] && CONF_BAD="$CONF_BAD budget_timezone"
  fi
  facts_line conf_unknown "${CONF_UNKNOWN# }"
  facts_line conf_bad "${CONF_BAD# }"
  facts_line theme "$THEME"
  facts_line pill_style "$PILL_STYLE"
  facts_line pill_chroma "$PILL_CHROMA"
  facts_line gauge "$GAUGE"
  facts_line motion "$MOTION"
  facts_line status_page "$STATUS_PAGE"
  facts_line slt "$SLT"
  facts_line slt_explicit "$slt_explicit"
  facts_line slt_ok "$SLT_OK"
  facts_line scoped "$scoped"
  facts_line theme_cache "$THEME_CACHE"
  facts_line theme_want "$THEME_WANT"
  facts_line palette_usable "$PAL_OK"
  facts_line color_depth "$CDEPTH"
  facts_line theme_ttl "$THEME_TTL"
  facts_line tok_stale "$TOK_STALE"
  facts_line status_stale "$STATUS_STALE"
  facts_line lock_stale "$LOCK_STALE"
  facts_line cache_max_age "$CACHE_MAX_AGE"
  facts_line tok_v "$TOK_V"
  facts_line tok_keys "${tok_keys# }"
  facts_line relay_env "$relay"
  facts_line cost_source "$COST_SOURCE"
  facts_line ccswitch_db "$CCSWITCH_DB"
  exit 0
fi


# git 三件套 → "repo_root \t branch \t 状态旗标"（空字段用 "-" 占位，约束 5）；
# 写缓存时后台刷新再追加第 4 段「写入时刻」（GIT_TTL 判定用）。git_data quick 不跑 status
# （同步回退用：大仓库的 status 要几秒，旗标留给后台刷新补）
# core.fsmonitor 是仓库 .git/config 里可写的命令（拷来的仓库能借它在每轮刷新里执行任意命令），
# 一律关掉。仓库配置的 clean filter 仍可能在 status 刷新索引时执行——这是所有带 git 信息的提示符
# 共有的暴露面，此处不另做处理。
git_data() {
  local root branch status
  root=$(git --no-optional-locks -c core.fsmonitor=false rev-parse --show-toplevel 2>/dev/null)
  # root 里的 tab / 换行会把 tab 分隔的三段读歪（分支段显示成路径后半截）；它还要参与
  # dir 的前缀比较，改写成空格的路径冒充不了真路径 → 记成 "-"（显示侧按无仓库处理）。
  case "$root" in *$'\t'*|*$'\n'*) root="" ;; esac
  branch=$(git --no-optional-locks -c core.fsmonitor=false symbolic-ref --short HEAD 2>/dev/null)
  [ -z "$branch" ] && branch=$(git --no-optional-locks -c core.fsmonitor=false rev-parse --short HEAD 2>/dev/null)  # detached HEAD 回退短 SHA
  status=""
  if [ -n "$branch" ] && [ "${1:-}" != quick ]; then
    # --porcelain=v1 的分支头在任何 locale 下都输出英文 ahead/behind，
    # 不可换成 `status -sb`（后者会本地化成「领先/落后」导致匹配失效）。
    status=$(git --no-optional-locks -c core.fsmonitor=false status --porcelain=v1 -b 2>/dev/null | awk '
      NR == 1 {
        if (match($0, /ahead [0-9]+/))  a = substr($0, RSTART + 6, RLENGTH - 6)
        if (match($0, /behind [0-9]+/)) h = substr($0, RSTART + 7, RLENGTH - 7)
        next
      }
      /^\?\?/                      { u = "?"; next }   # 未跟踪
      /^(DD|AU|UD|UA|DU|AA|UU)/    { c = "="; next }   # 冲突
      {
        if (substr($0, 1, 1) != " ") g = "+"          # 已暂存
        if (substr($0, 2, 1) != " ") m = "!"          # 已修改
      }
      END {
        printf "%s%s%s%s%s%s", c, m, g, u,
               (a != "" ? "\342\207\241" a : ""),      # ⇡n 领先
               (h != "" ? "\342\207\243" h : "")       # ⇣n 落后
      }')
  fi
  printf '%s\t%s\t%s' "${root:--}" "${branch:--}" "${status:--}"
}

# cost_key 专用的按块摘要：单价配置多时 fnv64 逐字符每帧要上百毫秒。
# 配置字符只有 . / : + - , ; |（配置正则保证）；把它们与 @ 单射地转义成 @0..@8（@ 后恒跟一位数字），
# 剩下的全是 base-64 数字集 0-9a-zA-Z@_，每 10 个字符 = 60 位，用 64# 取一个整数混进状态
# （异或再乘 FNV 素数），最后混入长度，免得末块的前导零有歧义。结果写入 PK（16 位十六进制）。
cost_digest() {
  local LC_ALL=C s=$1 h=-3750763034362895579 i j n seg
  s=${s//"@"/@0}; s=${s//"."/@1}; s=${s//"/"/@2}; s=${s//":"/@3}; s=${s//"+"/@4}
  s=${s//"-"/@5}; s=${s//","/@6}; s=${s//";"/@7}; s=${s//"|"/@8}
  if [[ $s == *[!0-9a-zA-Z@_]* ]]; then fnv64 "$1"; return; fi   # 不该出现；出现了也不把它当算术表达式
  n=${#s}
  for (( j = 0; j < n; j += 500 )); do      # ${s:i:10} 对长串是 O(n)：先切 500 字符的段，段内再按块取
    seg=${s:j:500}
    for (( i = 0; i < ${#seg}; i += 10 )); do
      h=$(( (h ^ 64#${seg:i:10}) * 1099511628211 ))
    done
  done
  h=$(( (h ^ n) * 1099511628211 ))
  printf -v PK '%016x' "$h"
}

# 跨来源或调价时不沿用上次的金额与预测。默认配置不需要计算摘要。
cost_key() {
  COST_KEY=$COST_SOURCE
  if [ "$COST_SOURCE" = local ] && [ -n "$MODEL_PRICES$DAILY_BUDGET$DATED_PRICES$BUDGET_ZONE" ]; then
    cost_digest "$MODEL_PRICES|$DAILY_BUDGET|$DATED_PRICES|$BUDGET_ZONE"
    COST_KEY=local$PK
  fi
}

# ── 账号级额度共享（12-16，见 docs/DECISIONS.md）────────────────────────────
# 5h / 7d 额度是账号级的，但每个会话只在自己收到 API 响应时才从 stdin 拿到新读数。后台 python 助手把各会话
# 的读数合并进 $SLT/claude-sl-quota-<7d 重置时刻>.cache（一行 tab 分隔：5h 重置 \t 5h 百分比 \t 7d 百分比，
# 没有 5h 时前两项写 -；百分比截断到三位小数），这里只读：只用内建（约束 17），任何一段不合法整行不用。
# 依赖 q7arg（"已用,重置时刻"）；成功置 SQ_OK=1 与 sq5r / sq5p / sq7p。
QPCT_RE='^(100(\.0{1,3})?|[0-9]{1,2}(\.[0-9]{1,3})?)$'
SQ_OK=0; sq5r=""; sq5p=""; sq7p=""; QD=""
quota_shared() {
  local qr f line r5 p5 p7 extra
  SQ_OK=0; sq5r=""; sq5p=""; sq7p=""
  [ "$SLT_OK" = 1 ] && [[ $q7arg == *,* ]] || return 0
  qr=${q7arg#*,}
  [[ $qr =~ ^[1-9][0-9]{0,11}$ ]] || return 0
  f="${SLT}/claude-sl-quota-${qr}.cache"
  cache_ok "$f" || return 0
  IFS= read -r -n 65 line < "$f" || [ -n "$line" ] || return 0     # 限长：合法的一行不到 30 字符，超长的读 65 个就停，下面的校验必然不过
  IFS=$'\t' read -r r5 p5 p7 extra <<< "$line"
  [ -z "$extra" ] && [[ $p7 =~ $QPCT_RE ]] || return 0
  if [ "$r5" = - ] && [ "$p5" = - ]; then :
  else [[ $r5 =~ ^[1-9][0-9]{0,11}$ && $p5 =~ $QPCT_RE ]] || return 0; sq5r=$r5; sq5p=$p5
  fi
  sq7p=$p7; SQ_OK=1
}
# qdisp <十进制串> → QD：与 jq 的 pct 同口径（四舍五入；未满 100 的不进位到 100，99.6 显示 99）
qdisp() {
  local v=$1 i f=""
  i=$((10#${v%%.*}))
  [[ $v == *.* ]] && f=${v#*.}
  if [ "$i" -ge 100 ]; then QD=100; return; fi
  case $f in [5-9]*) i=$((i + 1)) ;; esac
  [ "$i" -gt 99 ] && i=99
  QD=$i
}
# countdown <绝对时刻> → CD：从现在起的倒计时，写法同 jq 的 dfmt；已过、超过一年、不是 1–12 位数字时为空
countdown() {
  local s
  CD=""
  [[ $1 =~ ^[0-9]{1,12}$ ]] || return 0
  s=$(( 10#$1 - now ))
  if (( s <= 0 || s > 31536000 )); then :
  elif (( s < 60 )); then CD=${s}s
  elif (( s < 3600 )); then CD=$((s / 60))m
  elif (( s < 86400 )); then printf -v CD '%dh%02dm' "$((s / 3600))" "$((s % 3600 / 60))"
  else CD="$((s / 86400))d$((s % 86400 / 3600))h"; fi
}

# ── 后台刷新模式（--refresh <dir> <tp> <sid> <mode> [键=值 …]）──────────
# mode 之后的参数是交给 token 助手的包（见同步路径 jq 里的 pack），原样转交，不认识的键也照转。
# 助手以后多要一个 stdin 字段，只改 jq 里的 pack 与助手读取的那一行（跳过签名随参数表自动带上）。
if [ "${1:-}" = "--refresh" ]; then
  dir=${2:-}; tp=${3:-}; sid=${4:-}; mode=${5:-sub}
  q7arg=""; asked=""                       # 共享额度按包里的 7d 读数定位（见 quota_shared）；跳过文件按提问分行
  for v in "${@:6}"; do case $v in q7=*) q7arg=${v#q7=} ;; pid=*) asked=${v#pid=} ;; esac; done
  printf -v now '%(%s)T' -1
  session_key "$sid"
  # 私有缓存目录：默认位置不存在则创建（0700）；已存在但不是我们的就整轮放弃写缓存。
  # 显式 CLAUDE_SL_TMP 也要求目录存在且属于本人（预览 / 测试会自己建好）。
  ensure_slt_dir
  [ "$SLT_OK" = 1 ] || exit 0
  [ -z "${CLAUDE_SL_TMP:-}" ] && chmod 700 "$SLT" 2>/dev/null
  # 约束 9：同会话刷新互斥；残锁（被杀进程遗留）超时后清除再抢
  lock="${SLT}/claude-sl-lock-${skey}"
  owner="$$.${RANDOM:-0}"                  # 本轮刷新的属主标记，退出时只删自己的锁
  if ! mkdir "$lock" 2>/dev/null; then
    # 普通文件 / 符号链接不是进行中的刷新锁：清掉重试，否则后台会永久退出。
    # 目录仍按 mtime 判残锁、清掉 owner 后 rmdir——不抢可能还活着的持有者。
    if [ -L "$lock" ] || { [ -e "$lock" ] && [ ! -d "$lock" ]; }; then
      rm -f "$lock" 2>/dev/null
    else
      lt=$(mtime "$lock")
      [ -n "$lt" ] || exit 0   # 锁可能刚被释放，留给下一轮
      # 争锁可能跨秒，不能拿本轮开头的 now 判断刚建的锁。近未来也当新锁，
      # 只有明显的时钟回拨才走原先的超时恢复。
      printf -v lock_now '%(%s)T' -1
      if [ "$lt" -gt "$lock_now" ]; then
        [ $((lt - lock_now)) -le 2 ] && exit 0
        lt=0
      fi
      [ $((lock_now - lt)) -lt "$LOCK_STALE" ] && exit 0
      rm -f "$lock/owner" 2>/dev/null; rmdir "$lock" 2>/dev/null
    fi
    mkdir "$lock" 2>/dev/null || exit 0
  fi
  printf '%s\n' "$owner" > "$lock/owner" 2>/dev/null
  # 刷新超过 LOCK_STALE 被别的进程接管后，无条件 rmdir 会把新锁删掉，之后同一会话能
  # 并发跑好几轮刷新（实测 3 轮）。所以只删属主仍是自己那一把。
  release_lock() {
    local o=""; read -r o 2>/dev/null < "$lock/owner"
    [ "$o" = "$owner" ] || return 0
    rm -f "$lock/owner" 2>/dev/null; rmdir "$lock" 2>/dev/null
  }
  trap release_lock EXIT

  # 旧版本把缓存写在共享 /tmp：在持锁后把本会话的 token / 跳过标记 / 状态迁到私有目录，
  # 避免跨文件系统并发拷贝与整段重扫。只搬自己的普通文件（非符号链接），目标已存在则不覆盖。
  tokf0="${SLT}/claude-sl-tok-${skey}.cache"
  if [ -n "$sid" ] && [ "$sid" != "-" ]; then
    if [ -z "${CLAUDE_SL_TMP:-}" ] && [ "$scoped" = 0 ] && [ "$SLT" != "/tmp" ] && [ -d /tmp ] && [ "$skey" = "$sid" ]; then
      for f in "claude-sl-tok-${skey}.cache" "claude-sl-tok-${skey}.cache.ts" \
               "claude-sl-skip-${skey}" "claude-statusline-${skey}.json"; do
        src="/tmp/$f"; dst="$SLT/$f"
        [ ! -e "$dst" ] && [ -f "$src" ] && [ ! -L "$src" ] && [ -O "$src" ] &&
          mv -f "$src" "$dst" 2>/dev/null && chmod 600 "$dst" 2>/dev/null
      done
    fi
    # 升级迁移来的旧 token 缓存没有 .ts：用缓存自身的 mtime 补一个（一次）。否则同步
    # 路径会一直按「无时间戳 = 新鲜」展示，长期失效时等于没修。
    if cache_ok "$tokf0" && [ ! -e "${tokf0}.ts" ]; then
      m=$(mtime "$tokf0"); not_future "${m:-$now}" m; put "${tokf0}.ts" "tokts-${skey}" "$m"
    fi
  fi

  # 色板：缺失 / THEME、PILL_CHROMA 或 PILL_STYLE 改过 / 超过 THEME_TTL 时重算
  tm=$(mtime "$THEME_CACHE"); not_future "$tm" tm; tage=$(( now - tm ))
  failf="${THEME_CACHE}.fail"; ft=0; fw=""
  cache_ok "$failf" && IFS=$'\t' read -r ft fw < "$failf"
  case "$ft" in ''|*[!0-9]*|???????????????????*) ft=0 ;; *) ft=$((10#$ft)) ;; esac
  not_future "$ft" ft
  # 退避期间用户改了主题/风格配置（THEME_WANT 变化）则跳过旧配置的退避，立即重算
  [ -n "$fw" ] && [ "$fw" != "$THEME_WANT" ] && ft=0
  # 先检查退避。助手退出后再确认实际写出的色板可以用于当前配置。
  if [ $((now - ft)) -ge "$THEME_TTL" ] && { [ "$tage" -ge "$THEME_TTL" ] || ! palette_current; }; then
    if py "${HERE}/statusline-theme.py" "$THEME" "$THEME_CACHE" "$PILL_CHROMA" "$PILL_STYLE" "$PALETTE_V" "$GAUGE" >/dev/null 2>&1 &&
       palette_current; then
      rm -f "$failf" 2>/dev/null
    else put "$failf" theme-fail "$now"$'\t'"$THEME_WANT"   # 失败退避：同配置 THEME_TTL 内不再每轮重跑
    fi
  fi

  # 切不到目标目录就跳过 git 缓存写入，免得把原目录的分支写进 $dir 的缓存键
  if [ -n "$dir" ] && cd -P -- "$dir" >/dev/null 2>&1; then
    pathkey "$PWD"; key=$PK    # 和同步渲染使用同一物理路径，包括经符号链接预热的目录
    # git：缓存不足 GIT_TTL 秒且 .git/HEAD、.git/index 都没在缓存之后改过 → 跳过（本仓库
    # git status 约 34 ms，每 2 秒一次是后台刷新里最贵的一项）。worktree 的 .git 是文件，只按 TTL。
    # 缓存第 4 段是写入时刻（免 stat fork 取 mtime）；HEAD / index 新旧用内建 ! -ot 比较（同一秒也算新）。
    gc="${SLT}/claude-sl-git-${key}.cache"; need=1
    if cache_ok "$gc"; then
      groot=""; gts=0; IFS=$'\t' read -r groot _ _ gts < "$gc"
      case "$gts" in ''|*[!0-9]*|???????????????????*) gts=0 ;; *) gts=$((10#$gts)) ;; esac
      not_future "$gts" gts
      if [ $((now - gts)) -lt "$GIT_TTL" ]; then
        need=0
        # -nt / -ot 在 bash 4.2 只比较到秒：同一秒内的切换会被当成「没变」而沿用旧缓存
        # （5.3 精确到纳秒，所以 macOS 上看不出来）。改成「不比缓存旧」即算变，代价是
        # HEAD / index 刚改过后的一秒内多算几次 git（仅后台）。
        [ -d "$groot/.git" ] && { [ ! "$groot/.git/HEAD" -ot "$gc" ] || [ ! "$groot/.git/index" -ot "$gc" ]; } && need=1
      fi
    fi
    [ "$need" = 1 ] && put "$gc" "git-${key}" "$(git_data)"$'\t'"$now"
  fi
  case $tp in ''|-|/*) ;; *) tp=$PWD/$tp ;; esac      # 相对的日志路径按工作目录补全：助手不在这里启动（见 py）

  if [ -z "$tp" ] || [ "$tp" = "-" ] || [ -z "$sid" ] || [ "$sid" = "-" ]; then
    # 不起 token 助手的刷新：过期的当日留存在这里清（助手自己会清）
    [ -f "$DATA_ROOT/today.json" ] && py "$HERE/statusline-history.py" "$DATA_ROOT" "$SLT" expire 2>/dev/null
  else
    # 交给助手的完整参数表只在这里拼；跳过签名用的也是它
    args=("$tp" "$sid" "th=${WARN_AT},${BAD_AT}" "fmt=${TOK_V}" "data=$DATA_ROOT" "${@:6}")
    if [ "$mode" = relay ]; then
      if [ "$COST_SOURCE" = ccswitch ]; then
        args+=("relay=$CCSWITCH_DB")
      else
        cost_key
        args+=("local=$COST_KEY" "prices=$MODEL_PRICES" "budget=$DAILY_BUDGET" "dated=$DATED_PRICES" "zone=$BUDGET_ZONE")
      fi
    fi
    # 输入都没变、且距上次不足 TOK_MIN_GAP 秒 → 跳过 python。start 不算：它是倒推的，各帧会差一秒
    sig="$(transcript_sig "$tp")|${args[*]/#start=*/}"
    # 共享额度的整数取整进签名：别的会话把读数推到新的整数时，空闲会话要重算预测；小数波动不算，
    # 所以每个会话最多随显示值变化多跑几十次（而不是每 2 秒一次）。不共享时签名不变。
    quota_shared
    if [ "$SQ_OK" = 1 ]; then
      qdisp "$sq7p"; sigq=$QD; sigr=${sq5r:--}
      [ -n "$sq5r" ] && { qdisp "$sq5p"; sigr="$sq5r:$QD"; }
      sig+="|q${sigr}:${sigq}"
    fi
    sig=${sig//$'\t'/ }; sig=${sig//$'\n'/ }        # 跳过文件每条一行、tab 分隔，而会话 ID 与路径里可能有这两种字符
    # 跳过文件每一问一行：签名、时刻、提问 ID。同一会话开在几个终端里时两边的输入不同、轮流出帧，只和最后一次比就
    # 每帧都要重算。别的提问只留还在间隔之内的，再久的反正要重算
    skipf="${SLT}/claude-sl-skip-${skey}"
    lsig=""; lts=0; others=""
    if cache_ok "$skipf"; then
      while IFS=$'\t' read -r s t who; do
        case "$t" in ''|*[!0-9]*|???????????????????*) t=0 ;; *) t=$((10#$t)) ;; esac
        not_future "$t" t
        if [ "$who" = "$asked" ]; then lsig=$s; lts=$t
        elif [ $((now - t)) -lt "$TOK_MIN_GAP" ]; then others+="$s"$'\t'"$t"$'\t'"$who"$'\n'; fi
      done < "$skipf"
    fi
    if [ "$sig" != "$lsig" ] || [ $((now - lts)) -ge "$TOK_MIN_GAP" ] || ! cache_ok "$tokf0"; then
      tok=$(CLAUDE_SL_TMP=$SLT py "${HERE}/statusline-tokens.py" "${args[@]}" 2>/dev/null)
      # 约束 10：输出为空不覆盖旧缓存。新鲜度时间戳：同步路径据此丢弃长期未更新的派生值
      # （约束 10 只防抖，不防永久陈旧）
      # 助手总是最后打印 tp=…：末行不是它就是半截输出（非 UTF-8 locale 下打印「用尽」抛异常那次，
      # 半截输出把完整的缓存换成了缺项的，12-10），同样不覆盖
      if [[ ${tok##*$'\n'} == tp=* ]] && put "$tokf0" "tok-${skey}" "$tok"; then
        put "${tokf0}.ts" "tokts-${skey}" "$now"
        put "$skipf" "skip-${skey}" "$others$sig"$'\t'"$now"$'\t'"$asked"
      fi
    fi
  fi

  # claude 状态页：先写尝试时刻再拉取（多会话并发时最多重复一次，幂等）
  try=${SLT}/claude-sl-status.try
  last=0; cache_ok "$try" && read -r last < "$try"
  case "$last" in ''|*[!0-9]*|???????????????????*) last=0 ;; *) last=$((10#$last)) ;; esac
  not_future "$last" last
  if [ "$STATUS_PAGE" = on ] && [ $((now - last)) -ge "$STATUS_TTL" ]; then
    put "$try" status-try "$now"
    if ind=$(set -o pipefail
      # -q 必须是第一个选项，避免用户的 .curlrc 改写请求或输出位置。
      curl -q -fsS -m 4 "$STATUS_URL" 2>/dev/null | jq -ers '
        select(length == 1) | .[0].status.indicator |
        select(IN("none", "minor", "major", "critical", "maintenance"))' 2>/dev/null); then
      put "${SLT}/claude-sl-status.cache" status "$now"$'\t'"$ind"
    fi
  fi

  # 缓存生命周期（约束 19）：只清默认私有根，每天最多一次。find -type f 不跟随符号
  # 链接，不递归任意子目录；锁目录只删超龄的空目录或仅含超龄 owner 的目录，色板、状态页与面板状态不在清理范围。缓存都可
  # 重建，误删最多丢一轮加速；会话状态另由 transcript 是否存在把关（见下）。只读根
  # 连时间戳都写不了，直接跳过，避免每轮重复扫描。
  # 阈值用 -mmin（精确到分钟）而不是 -mtime：后者按整天取整，+30 实际要超过 31 天才
  # 匹配，与下面会话状态的 now-30*86400 差一天。
  if [ -z "${CLAUDE_SL_TMP:-}" ] && [ -w "$SLT" ]; then
    pstamp="${SLT}/claude-sl-prune.stamp"
    pst=$(mtime "$pstamp"); pst=${pst:-0}; not_future "$pst" pst
    if [ $((now - pst)) -ge "$PRUNE_GAP" ]; then
      # 先写节流戳再清：清理本身可能要十几秒（上千个超龄状态文件），期间别的会话刷新
      # 看到旧戳会把整轮再跑一遍（实测 3 个会话并发时跑了 3 遍）。
      put "$pstamp" prune "$now"
      find "$SLT" -mindepth 1 -maxdepth 1 -type f \
        \( -name 'claude-sl-tok-*.cache' -o -name 'claude-sl-tok-*.cache.ts' \
           -o -name 'claude-sl-skip-*' -o -name 'claude-sl-git-*.cache' -o -name 'claude-sl-seen-*.cache' \
           -o -name 'claude-sl-quota-*.cache' -o -name 'claude-sl-quota-*.lock' \
           -o -name 'claude-sl-vol-*.json' -o -name '.claude-sl-*' \) \
        -mmin +$((CACHE_MAX_AGE * 24 * 60)) -exec rm -f {} + 2>/dev/null
      # 已结束会话被杀时留下的空刷新锁没人再抢：同一阈值后删掉（只删空目录）。find 判完年龄到删除
      # 之间若恰有那个会话恢复、刚接管残锁，新锁会被删、该会话可能并发跑两次刷新——窗口只有毫秒，
      # 且刷新幂等（见头部架构）
      # 崩溃在刷新中途的锁里留着 owner 文件，目录因此不再「空」：同阈值删掉 owner 后当场
      # rmdir（只删空目录；不顺手删的话，删文件会把目录 mtime 重置成现在，得再等 30 天）
      while IFS= read -r -d '' _of; do
        rm -f "$_of" 2>/dev/null && rmdir "${_of%/owner}" 2>/dev/null
      done < <(find "$SLT" -mindepth 2 -maxdepth 2 -type f -path '*/claude-sl-lock-*/owner' \
        -mmin +$((CACHE_MAX_AGE * 24 * 60)) -print0 2>/dev/null)
      find "$SLT" -mindepth 1 -maxdepth 1 -type d -empty -name 'claude-sl-lock-*' \
        -mmin +$((CACHE_MAX_AGE * 24 * 60)) -delete 2>/dev/null
      # 会话状态是躲开整段重扫的断点，比 token 缓存贵得多：只有记录里的 transcript
      # 都不在了才删。读不出（损坏 / 无 jq）就保留——宁可留一个死文件，也不误删断点。
      cutoff=$((now - CACHE_MAX_AGE * 86400))
      for f in "$SLT"/claude-statusline-*.json; do
        [ -f "$f" ] && [ ! -L "$f" ] && [ -O "$f" ] || continue
        m=$(mtime "$f"); [ -n "$m" ] && [ "$m" -lt "$cutoff" ] || continue
        # NUL 分隔可保留文件名里的换行；只有读到完整列表的结束标记才允许删除。
        while IFS= read -r -d '' p; do
          if [ -z "$p" ]; then rm -f "$f" "${SLT}/claude-sl-vol-${f##*/claude-statusline-}"; break; fi
          [ -e "$p" ] && break
        done < <(jq -sj 'select(length == 1) | .[0].files | objects | keys_unsorted |
          select(all(.[]; startswith("/") and index("\u0000") == null)) |
          (.[] + "\u0000"), "\u0000"' "$f" 2>/dev/null)
      done
    fi
  fi
  exit 0
fi

# ── 同步路径：1 次 jq 提取全部字段（约束 5：空字段占位 "-"）──────────────
read_frame
printf -v now '%(%s)T' -1             # 约束 17：内建取时间（EPOCHSECONDS 要 5.0，4.2–4.4 会 fork date）

fields=$(jq -rs --argjson now "$now" --argjson warn "$CTX_WARN" --argjson bad "$CTX_BAD" --argjson misslive "$MISS_LIVE" "$JQ_CONTEXT"'
  def hfmt:                                   # 四舍五入后 ≥ 1000B 的不是 token 数（1e300 会打出 1e+291B）：隐藏
    if . >= 999950000000 then "-"
    elif . >= 999450000 then "\(. / 100000000 | round / 10)B"
    elif . >= 99950000 then "\(. / 1000000 | round)M"
    elif . >= 999500 then "\(. / 100000 | round / 10)M"
    elif . >= 999.5 then "\(. / 1000 | round)k"
    else "\(round)" end;
  def dfmt:                                   # 秒 → 45s / 12m / 3h05m / 2d4h
    if . < 60 then "\(.)s"
    elif . < 3600 then "\(. / 60 | floor)m"
    elif . < 86400 then "\(. / 3600 | floor)h\(. % 3600 / 60 | floor | if . < 10 then "0\(.)" else tostring end)m"
    else "\(. / 86400 | floor)d\(. % 86400 / 3600 | floor)h" end;
  def num: if type == "number" then . else null end;
  def nn: if type == "number" and . >= 0 then . else null end;
  def usd: if nn == null or (isfinite | not) then "-" elif . == 0 then "0" else tostring end;
  # 0..1 的十进制比例：前四位小数足以分别舍入到 0.1% 与 1%。
  # 直接做浮点乘法会使 0.5005 * 1000 略低于半数，从而错误舍去。
  def hit_percentages:
    if nn == null or . > 1 then ["-", "-"]
    else (if . == 1 then 10000 elif . < 0.0001 then 0
          else ((tostring | split(".")[1]) + "0000")[:4] | tonumber end) as $bp
    | (($bp + 5) / 10 | floor) as $tenths
    | ["\($tenths / 10 | floor).\($tenths % 10)", (($bp + 50) / 100 | floor | tostring)] end;
  # 目录只接受非空、无控制字符的字符串。改写或字符串化后再 cd 可能选中别的仓库。
  def dirfield: strings | select(length > 0 and (test("\\p{Cc}") | not));
  # 额度取整：未满 100 的不进位到 100——「用尽」只在已用 ≥ 100% 时显示，99.6 不算
  def pct: if . < 100 then ([round, 99] | min) else round end;
  # 网关 spend_limit 的 period 只认三个周期。入参只能是字符串或 null（调用处先按类型把关）：
  # 数组 / 对象入参下 index 会做子数组或键匹配，["daily"]、{"a":1} 都能通过这份白名单。
  def okperiod: . as $p | if (["daily", "weekly", "monthly"] | index($p)) != null then $p else null end;
  # Claude Code stdin 适配层。缺字段保留 null，路径和会话键不可改写。
  def quota_input: obj | {percent: (.used_percentage | num), reset: (.resets_at | num)};
  def gateway_input:
    obj | select((.period | type) == "string" or .period == null)
    | quota_input + {period: (.period | okperiod), amount: (.used_usd | nn), cap: (.limit_usd | nn)};
  def claude_frame:
    frame | (.rate_limits | obj) as $limits | (.cost | obj) as $cost | (.prompt_cache | obj) as $cache
    | claude_summary + {
      dir: (((.workspace | obj).current_dir | dirfield) // (.cwd | dirfield) // "-"),
      effort: (((.effort | obj).level | select(type == "string" or type == "number") | tostring | display) // "-"),
      input: (.context_window | obj | .total_input_tokens | nn),
      short: ($limits.five_hour | quota_input), week: ($limits.seven_day | quota_input),
      gateway: (($limits.spend_limit | gateway_input) // {}),
      cost: ($cost.total_cost_usd | nn), api_ms: ($cost.total_api_duration_ms | nn), lasted: ($cost.total_duration_ms | nn),
      cache: {observed: ($cache.caching_observed == true), warm: ($cache.warm == true),
              expires: ($cache.expires_at | num), ttl: (if $cache.ttl == "1h" then 3600 else 300 end),
              recache: ($cache.recache_tokens_if_cold | nn), hit: ($cache.hit_ratio | nn),
              miss_at: ($cache.last_miss_at | num), misses: ($cache.misses | nn), rewritten: ($cache.miss_recache_tokens | nn),
              # 只因 TTL 到期的不算意外：到期前后另有倒计时与 cold 提醒
              expired: ([$cache.last_miss_cause | obj | .causes | arrays | .[] | strings]
                        | length > 0 and all(.[]; startswith("ttl_expired")))},
      transcript: ((.transcript_path | strings | select(index("\u0000") == null) | @uri) // "-"),
      sid: ((.session_id | strings | select(test("\\p{Cc}") | not)) // "-"),
      # 提问 ID：只收 [A-Za-z0-9_-]{1,64}（任何别的字符、含换行，整个按没有；首次提问前字段不存在）
      prompt: ((.prompt_id | strings | select(length >= 1 and length <= 64 and (test("[^A-Za-z0-9_-]") | not))) // "-"),
      # 模型名只用来定今日合计的类别（名字含不含 claude），别的字符换成 _ 无妨：pack 里不能有空白与通配符
      model_id: ((.model | obj | .id | strings | select(length > 0) | gsub("[^A-Za-z0-9._-]"; "_")) // "-")
    };
  def quota($q):                              # → [已用%, 重置倒计时, "已用,resets_at"]
    if $q.percent == null then ["-", "-", "-"]
    elif $q.reset != null and $q.reset <= $now then ["expired", "-", "-"]
    else [ ($q.percent | clamp | pct | tostring),
           # 重置倒计时超过一年不显示（与下面 cache 倒计时的一年上限同口径，12-10 用户裁定）：
           # resets_at 离谱（1e19 / 1e300）时会打出「↺115740740719943d15h」
           (if $q.reset == null or $q.reset - $now > 31536000 then "-"
            else ($q.reset - $now | floor | dfmt) end),
           (if $q.reset == null then "-"
            else "\($q.percent | clamp),\($q.reset + 0)" end) ] end;
  claude_frame as $in | $in.cache as $p |
  ($in.gateway | if .reset != null and .reset <= $now then {} else . end) as $sl |
  $in.context as $ctx |
  quota($in.short) as $q5 | quota($in.week) as $q7 | ($in.cost | usd) as $cost |
  (if $sl.percent == null or $sl.reset == null or $sl.period == null then "-"
   else "\($sl.percent),\($sl.reset + 0),\($sl.period)" end) as $sp |
  [ $in.dir, $in.model, $in.effort,
    (if $ctx == null then "-" else ($ctx | tostring) end),
    (if $ctx == null then "-" elif $ctx >= $bad then "bad" elif $ctx >= $warn then "warn" else "ok" end),
    (if $in.input == null then "-" else ($in.input | hfmt) end),
    ($q5 | .[]),
    ($q7 | .[]),
    $cost,
    # 超过一年不是 api 时长（1e300 毫秒会打出「api 1.157e+292d15h」），隐藏该项（12-10）
    (if $in.api_ms == null or ($in.api_ms / 1000 | floor) > 31536000 then "-"
     else ($in.api_ms / 1000 | floor | dfmt) end),
    # cache 项："<剩余秒数> <TTL 秒数>"；expires_at 已过记作 "cold"；warm=false 而未到期、
    # 未观察到缓存或缺 expires_at 为 "-"（只按过期时间判冷）
    (if $p.observed != true or $p.expires == null then "-"
     elif $p.expires <= $now then "cold"
     elif $p.warm != true then "-"
     # 剩余秒数封顶一年：expires_at 离谱（1e19）时 jq 会打出 19 位整数，bash 的
     # [ -ge ] 超出 64 位范围直接报错，整条 cache 项连同 stderr 一起坏掉
     else "\([($p.expires - $now | floor), 31536000] | min) \($p.ttl)" end),
    (if $p.recache == null then "-" else ($p.recache | hfmt) end),
    ($p.hit | hit_percentages | .[]),
    $in.transcript, $in.sid,
    # 网关花费限额 rate_limits.spend_limit（官方 schema：已用可超过 100；resets_at 已过则不出现）
    (if $sl.percent == null then "-" else ($sl.percent | if . < 0 then 0 elif . > 999 then 999 else . + 0 end | pct | tostring) end),
    $sp,
    ($sl.period // "-"),
    # 网关金额更新慢于百分比。跨越用尽边界或相差超过一个百分点时只显示当前百分比。
    (if $sl.amount != null and $sl.cap > 0 and $sl.percent != null
          and ((($sl.amount >= $sl.cap) != ($sl.percent >= 100))
               or (($sl.amount / $sl.cap * 100 - $sl.percent) | fabs) > 1)
     then "-" else ($sl.amount | usd) end),
    (if $sl.cap == null or $sl.cap <= 0 then "-" else ($sl.cap | usd) end),
    $in.prompt,
    # 缓存意外失效（MISS_LIVE 秒内）："<本会话失效次数> <这些请求共重写的 token>"；两个数都是会话累计，官方没给单次的
    (if $p.observed != true or $p.miss_at == null or $p.expired or $p.miss_at > $now + 60 or $now - $p.miss_at >= $misslive then "-"
     else "\([($p.misses // 1 | floor), 999] | min) \(if $p.rewritten == null then "-" else ($p.rewritten | hfmt) end)" end),
    # pack：交给 token 助手的 stdin 字段，空格分隔的「键=值」，没有的不写。派生后台时不加引号展开：值只有
    # 数字写法与逗号、expired、三个周期名和 [A-Za-z0-9._-]（提问 ID、模型名），不含空白与通配符。
    # start 是这个 Claude Code 进程的启动时刻，由总时长倒推：同一会话可以同时开在两个终端里，助手靠它分辨读数是谁的
    ([ "cost=\($cost)", "q5=\(if $q5[0] == "expired" then "expired" else $q5[2] end)",
       "q7=\($q7[2])", "sp=\($sp)", "pid=\($in.prompt)", "model=\($in.model_id)",
       "start=\(if $in.lasted == null then "-" else $now - ($in.lasted / 1000 | floor) | if . > 0 then . else "-" end end)" ]
     | map(select(endswith("=-") | not)) | join(" "))
  ] | map(tostring | gsub("[\t\n]"; " ") | gsub("\\p{Cc}"; "")   # 约束 16：按 Unicode 剔除控制字符（含 C1，
         | if . == "" then "-" else . end)                         # C locale 下 bash 的 [[:cntrl:]] 认不出）；空串也占位
    | join("\t")' 2>/dev/null <<< "$input")

# 变量名单只写一份，顺序与上面 jq 数组一致；read 与占位符清空共用
F_STDIN="dir model eff ctx ctxlv ctxin q5 q5r q5arg q7 q7r q7arg costraw apidur cache recache hit hit0 tp sid
  sp sparg spper spusd splim promptid miss pack"
# shellcheck disable=SC2229  # 有意展开成变量名单
IFS=$'\t' read -r $F_STDIN <<< "$fields"
# @uri 已将原文中的百分号和反斜杠编码；%b 只会解释由编码生成的 \xHH。
[[ $tp == *%* ]] && printf -v tp '%b' "${tp//%/\\x}"
for v in $F_STDIN; do
  [ "${!v}" = "-" ] && printf -v "$v" '%s' ''    # 4.2 的空格式 printf -v 不清空变量
done
# 模式（见头部「费用口径」）：有 5h / 7d → 订阅；否则非官方 ANTHROPIC_BASE_URL → 中转站；都没有 → 订阅
mode=sub
WCALC=0                  # 各组宽度算过没有（液位用）；先清空，不继承环境变量
[ -z "$q5" ] && [ -z "$q7" ] && relay_env && mode=relay
# 过期窗口仍能识别订阅模式，旧窗口的百分比与用尽提醒均已失效。
# 过期的 5h 在包里是 q5=expired：本会话的窗口已过、别的会话已进入新窗口时，预测也要跟到新窗口（见 quota_effective）
q5exp=0
[ "$q5" = expired ] && { q5=""; q5exp=1; }
[ "$q7" = expired ] && q7=""

# ── 色板缓存（约束 11）→ SGR 片段：truecolor "2;R;G;B"，否则 256 色 "5;N" ──
load_palette
# 256 色：xterm 色块的六档是 0/95/135/175/215/255（不是等距），另有 232–255 共 24 级灰
# （8 + 10k）；两者各取最近，再按平方距离择优。此前按等距六档换算且不看灰阶，
# #44475a 这类中性胶囊会落到偏色的色块上（2026-10-28 复核）。
c6() { if [ "$1" -lt 48 ]; then C6=0; elif [ "$1" -lt 115 ]; then C6=1; else C6=$(( ($1 - 35) / 40 )); fi
       [ "$C6" -gt 5 ] && C6=5; L6=$(( C6 ? 55 + 40 * C6 : 0 )); }
sgr() {   # sgr <变量名>：把 "R;G;B" 改写成当前色深的 SGR 片段
  local v=${!1} r g b ri gi bi cd gl gv gd channel x=X_$1
  [ -z "$v" ] && return
  # 256 色：色板生成时已复核过量化的对比度，有 X_<键> 时直接用它的色号
  if [ "$CDEPTH" = 5 ] && [ -n "${!x}" ]; then printf -v "$1" '5;%s' "${!x}"; return; fi
  r=${v%%;*}; v=${v#*;}; g=${v%%;*}; b=${v#*;}
  # 标准 RGB 每段至多三位。异常长的十进制串先剥前导零并饱和，再进定长整数运算。
  if (( ${#r} + ${#g} + ${#b} > 9 )); then
    for channel in r g b; do
      v=${!channel}; v=${v#"${v%%[!0]*}"}
      [ "${#v}" -le 3 ] || v=255
      printf -v "$channel" '%s' "${v:-0}"
    done
  fi
  r=$((10#${r:-0})); g=$((10#${g:-0})); b=$((10#${b:-0}))
  [ "$r" -gt 255 ] && r=255; [ "$g" -gt 255 ] && g=255; [ "$b" -gt 255 ] && b=255
  if [ "$CDEPTH" = 2 ]; then printf -v "$1" '2;%d;%d;%d' "$r" "$g" "$b"; return; fi
  c6 "$r"; ri=$C6; cd=$(( (r - L6) * (r - L6) ))
  c6 "$g"; gi=$C6; cd=$(( cd + (g - L6) * (g - L6) ))
  c6 "$b"; bi=$C6; cd=$(( cd + (b - L6) * (b - L6) ))
  gl=$(( ((r + g + b) / 3 - 3) / 10 )); [ "$gl" -lt 0 ] && gl=0; [ "$gl" -gt 23 ] && gl=23
  gv=$(( 8 + 10 * gl )); gd=$(( (r - gv) * (r - gv) + (g - gv) * (g - gv) + (b - gv) * (b - gv) ))
  if [ "$gd" -lt "$cd" ]; then printf -v "$1" '5;%d' $(( 232 + gl ))
  else printf -v "$1" '5;%d' $(( 16 + 36 * ri + 6 * gi + bi )); fi
}
if [ "$NC" = 0 ]; then
  for v in $PAL_KEYS; do sgr "$v"; done
fi
# 液位只在有色板时画（无色时端帽已换成空格，没有底色可填）
GAUGE_ON=0; [ "$GAUGE" = on ] && [ "$NC" = 0 ] && GAUGE_ON=1

# ── 目录归一化 ─────────────────────────────────────────────────────────
# shellcheck disable=SC2164  # 两个 cd 都失败也要继续渲染（约束 2：静默降级）
# -- 挡住 "--help" / "-e" 这类目录名（会被 cd 当选项，帮助文字直接进状态栏输出）；
# stdout 一并屏蔽：CDPATH 命中时 cd 会把新路径打印到 stdout，开头会多出一行。
{ [ -n "$dir" ] && cd -P -- "$dir" >/dev/null 2>&1; } || cd -P -- . >/dev/null 2>&1
dir=$PWD                                 # cd -P 后 PWD 即物理路径（约束 17：不 fork pwd）

# ── git 段：优先读缓存，缺失时同步回退（只取仓库根与分支，状态旗标等后台刷新写出缓存）──
pathkey "$dir"; key=$PK
gitcache="${SLT}/claude-sl-git-${key}.cache"
if [ "$SLT_OK" = 1 ] && cache_ok "$gitcache"; then
  IFS=$'\t' read -r repo_root branch gstatus _ < "$gitcache"     # 第 4 段为写入时刻
else
  IFS=$'\t' read -r repo_root branch gstatus <<< "$(git_data quick)"
fi
[ "$repo_root" = "-" ] && repo_root=""
model=${model//[[:cntrl:]]/}; eff=${eff//[[:cntrl:]]/}   # 约束 16
clean_display branch; clean_display gstatus
[ "$branch" = "-" ] && branch=""
[ "$gstatus" = "-" ] && gstatus=""

# ── token / 节奏 / 中转站缓存（键=值，见 statusline-tokens.py）───────────
session_key "$sid"
declare -A TK=()                                  # 缓存里读到的「键 → 值」，核对归属后按 TOK_MAP 落到变量
tokf="${SLT}/claude-sl-tok-${skey}.cache"
tok_ok=1
tok_loaded=0                                     # 读到本版格式的 token 缓存（区分「尚未刷新」与「刷新失败」）
other=0                                          # 正在读的那组 turnid / turn / turnat 是别的提问的
# 新鲜度：生产者写 <cache>.ts。超过 TOK_STALE 秒不读派生值（本轮花费、out、等级、hit、io、
# msgs、comp），只保留 stdin 的额度百分比；没有 .ts 的旧缓存 / 预览假缓存按新鲜处理。
if [ "$SLT_OK" = 1 ] && [ -n "$sid" ] && { [ -e "${tokf}.ts" ] || [ -L "${tokf}.ts" ]; }; then
  if [ -f "${tokf}.ts" ] && [ ! -L "${tokf}.ts" ] && cache_ok "${tokf}.ts"; then
    tok_ts=""; read -r tok_ts < "${tokf}.ts"
    case "$tok_ts" in
      ''|*[!0-9]*|???????????????????*) tok_ok=0 ;;                    # 坏的 .ts：按陈旧处理，等刷新重写
      *) tok_ts=$((10#$tok_ts)); not_future "$tok_ts" tok_ts
         [ $((now - tok_ts)) -gt "$TOK_STALE" ] && tok_ok=0 ;;
    esac
  else
    tok_ok=0                                      # 有 .ts 但不是本人的普通文件：不读缓存
  fi
fi
if [ "$tok_ok" = 1 ] && [ "$SLT_OK" = 1 ] && [ -n "$sid" ] && cache_ok "$tokf"; then
  # 首行是格式版本：不符（升级后磁盘上的旧文件、别的版本写的）整份不读，等下一轮刷新重写。
  # 其后每行「键=值」，按 TOK_MAP 落到变量；不认识的键忽略。缓存内容同样不可信（约束 16）：
  # 键只收小写字母与数字（它要当数组下标；目标变量名只取自 TOK_MAP）；值只收生产者会写的
  # 形状——字母数字加 . $ / 或「用尽」（窗口标识与提问 ID 各有自己的字符集），不符的那一项按没有处理
  # （宁缺勿假）。等级不在这里认：verdict 只认四个已知值，其余等同于没有。值另有长度上限 64（12-10 用户裁定）：生产者
  # 写得出的最长值约 31 个字符（窗口标识「1.7976931348623157e+308,monthly」），留一倍余量；
  # 字符集合法的超长值会原样上屏。
  {
    read -r k
    if [ "$k" = "TOK=$TOK_V" ] && [[ $skey == _h* ]]; then
      IFS= read -r owner_line && [ "$owner_line" = "sid=$sid" ] || k=""
    fi
    [ "$k" = "TOK=$TOK_V" ] && tok_loaded=1
    [ "$k" = "TOK=$TOK_V" ] && while IFS='=' read -r k v || [ -n "$k" ]; do
      case "$k" in
        ''|*[!a-z0-9]*) continue ;;
      esac
      [ "${#v}" -le 64 ] || continue
      case "$k" in
        q5reset|q7reset|spwindow|q5raw|q7raw) case "$v" in *[!A-Za-z0-9.,+-]*) continue ;; esac ;; # 指数写法可含正负号，仅作字符串比对
        turnid) case "$v" in *[!A-Za-z0-9_-]*) continue ;; esac ;;         # 字符集同 jq 里的提问 ID
        *) case "$v" in 用尽) ;; *[!A-Za-z0-9.\$/]*) continue ;; esac ;;
      esac
      # 同一会话开在几个终端里时缓存仍是一份，每个进程各有一组 turnid / turn / turnat 和 q5raw / q7raw（最后刷新的在后）：
      # 本轮花费只收本帧这一问的；额度的原始读数，有一份与本帧相同就留住它
      case "$k" in
        turnid) other=0; [ -z "$promptid" ] || [ "$v" = "$promptid" ] || { other=1; continue; } ;;
        turn|turnat) [ "$other" = 0 ] || continue ;;
        q5raw|q7raw) own=${k%raw}arg; [ -n "${!own}" ] && [ "${TK[$k]-}" = "${!own}" ] && continue ;;
      esac
      TK[$k]=$v
    done
  } < "$tokf"
fi
# 账号级额度共享（12-16）：逐项决定显示 stdin 还是共享值。stdin 的 raw（"已用,重置时刻"）与缓存里助手
# 上次见到的 q5raw / q7raw 不同（刚收到响应、后台还没发布），或缓存没有 raw → 用 stdin；否则用共享值。
# 5h 另有窗口之分：共享的重置时刻更晚（别的会话已进入新窗口，含本会话的窗口已过期）→ 共享的整窗口；
# 更早 → stdin。共享的 5h 窗口已过则不用。预测（q5lv / q5out）只属于 q5reset 那个窗口，下面照常核对。
q5win=${q5arg#*,}                                         # 5h 窗口标识：用共享值时换成共享的重置时刻
quota_shared
if [ "$SQ_OK" = 1 ]; then
  [ -n "$q7" ] && [ "$q7arg" = "${TK[q7raw]-}" ] && { qdisp "$sq7p"; q7=$QD; }
  if [ -n "$sq5r" ] && [ "$sq5r" -gt "$now" ] && [ "$sq5r" -le $((now + 18600)) ]; then   # 上限同助手的 QUOTA_R5_MAX
    use=0; own=$q5win
    if [ "$q5exp" = 1 ]; then use=1
    elif [ -n "$q5" ] && [[ $own =~ ^[1-9][0-9]{0,11}$ ]]; then
      if [ "$sq5r" -gt "$own" ]; then use=1
      elif [ "$sq5r" -eq "$own" ] && [ "$q5arg" = "${TK[q5raw]-}" ]; then use=1; fi
    fi
    if [ "$use" = 1 ]; then
      qdisp "$sq5p"; q5=$QD
      [ "$sq5r" = "$own" ] || { countdown "$sq5r"; q5r=$CD; }
      q5win=$sq5r
    fi
  fi
fi
# 缓存里的读数各有归属（见 TOK_MAP），归属对不上本帧的不落到变量。STALE 收集失效的字母，初值 -
# 让 [$STALE] 永远是合法的字符类。额度窗口要用上面合并后的百分比与窗口标识，所以核对排在合并之后。
STALE=-
# tok_window <归属> <键前缀> <当前已用%> <当前窗口标识> <缓存里的标识>：标识不符（采样时是别的窗口）或
# 预测时刻不可用 → 归属失效，否则把缓存里写好的倒计时换成从现在算起的。没有标识的旧缓存，用「当前未满
# 但缓存写着用尽」排除矛盾值。过期预测不代表已用尽，旧告警一起清掉，百分比仍由当前帧决定。
tok_window() {
  if { [ -n "$5" ] && [ "$4" != "$5" ]; } ||
     { [ -n "$3" ] && [ "$3" -lt 100 ] && [ "${TK[${2}out]-}" = 用尽 ]; }; then
    STALE+=$1
  elif [ -n "${TK[${2}eta]-}" ] && [ -n "${TK[${2}out]-}" ]; then
    countdown "${TK[${2}eta]}"
    if [ -n "$CD" ]; then TK[${2}out]=$CD; else STALE+=$1; fi
  fi
}
tok_window 5 q5 "$q5" "$q5win" "${TK[q5reset]-}"
tok_window 7 q7 "$q7" "${q7arg#*,}" "${TK[q7reset]-}"
tok_window g sp "$sp" "${sparg#*,}" "${TK[spwindow]-}"
tok_window b d "" "" ""                          # 日预算没有窗口标识，只看预测时刻
# 日合计只属于采样那天：两个中转站来源都写 rend（当日结束时刻）；只有 rdate 的是还没写 rend 的版本
# 留下的缓存。两个都没有按没过期
if [[ ${TK[rend]-} =~ ^[0-9]{1,12}$ ]]; then
  (( now < 10#${TK[rend]} )) || STALE+=d
elif [ -n "${TK[rdate]-}" ]; then
  printf -v today '%(%Y%m%d)T' "$now"
  [ "${TK[rdate]}" = "$today" ] || STALE+=d
fi
# 计价来源：订阅写的缓存没有 rcost / rsource；中转站的要与本帧的计价键一致（只有中转站才算摘要）
if [ "$mode" = sub ]; then
  [ -z "${TK[rsource]-}${TK[rcost]-}" ] || STALE+=s
else
  cost_key
  [ "${TK[rsource]-}" = "$COST_KEY" ] || STALE+=s
fi
# 本轮花费属于某一问：换了提问而后台还没刷新时，缓存里是上一问的。stdin 没有 prompt_id 时无从核对
[ -z "$promptid" ] || [ "${TK[turnid]-}" = "$promptid" ] || STALE+=p
for m in $TOK_MAP; do                            # 失效的与没读到的一律清空
  [[ $m == *:: ]] && continue                    # 只用于核对的键不落变量
  v=${m#*:}
  [[ $m == *:*:*[$STALE]* ]] && m=-              # 归属失效：改取 TK 里不会有的键，得到空
  printf -v "${v%:*}" '%s' "${TK[${m%%:*}]-}"
done
# comp 要进 [ -gt ]：非数字、超过 9 位（19 位会让 [ ] 报「需要整数」写 stderr）按没有处理，
# 其余按十进制规范化（007 → 7，约束 18）
case "$comp" in ''|*[!0-9]*|??????????*) comp="" ;; *) comp=$((10#$comp)) ;; esac
# 命中率要进算术展开取整，而 $((…)) 会把变量内容当表达式求值：只收「数字.数字」
[[ $t_hit =~ ^0*([0-9]{1,2}\.[0-9]+|100\.0+)$ ]] || t_hit=""

# ── claude 状态缓存（过期即隐藏）─────────────────────────────────────────
st_ind=""
if [ "$STATUS_PAGE" = on ] && [ "$SLT_OK" = 1 ] && cache_ok "${SLT}/claude-sl-status.cache"; then
  IFS=$'\t' read -r st_ts st_ind < "${SLT}/claude-sl-status.cache"
  case "$st_ts" in ''|*[!0-9]*|???????????????????*) st_ind="" ;;
    *) st_ts=$((10#$st_ts)); not_future "$st_ts" st_ts
       [ $((now - st_ts)) -gt "$STATUS_STALE" ] && st_ind="" ;; esac
fi

# ── 目录显示（starship truncate_to_repo 语义）──────────────────────────
# 比较前去掉 HOME 的尾斜杠（只改局部副本，不动环境变量）：HOME=/x/home/ 时
# "$HOME"/* 要求 dir 里有两个斜杠，永远匹配不上，家目录下也显示完整路径。
# HOME=/ 去斜杠后为空，与「HOME 为空」同一分支——否则所有绝对路径都会被缩成 ~/…。
h=${HOME:-}; while [ "${h%/}" != "$h" ]; do h=${h%/}; done
if [ -n "$repo_root" ]; then
  path="${repo_root##*/}${dir#"$repo_root"}"
elif [ -z "$h" ]; then
  path=$dir                                # HOME 未设 / 为空时 "$h"/* 会变成 /*，所有绝对路径都被当成在家目录下
elif [ "$dir" = "$h" ]; then
  path="~"
else
  case "$dir" in
    "$h"/*) path="~${dir#"$h"}" ;;
    *)      path="$dir" ;;
  esac
fi
clean_display path   # 约束 16
IFS=/ read -ra seg <<< "$path"           # 只留末 TRUNCATE_LENGTH 段（约束 17：不 fork awk）
if [ "${#seg[@]}" -gt "$TRUNCATE_LENGTH" ] && [ "$TRUNCATE_LENGTH" -gt 0 ]; then
  path=""; for (( i = ${#seg[@]} - TRUNCATE_LENGTH; i < ${#seg[@]}; i++ )); do path="${path:+$path/}${seg[i]}"; done
fi

# 美元保留两位小数。只对分做定长整数运算，美元整数部分可以超过 64 位。
money() {
  local v=$1 i f cents digits point exp padding nines digit
  if [[ $v == *[eE]* ]]; then
    # jq 可能保留 1E+2 等 JSON 数字的指数写法。按十进制移动小数点，保留有效数字。
    if [[ $v =~ ^([0-9]+)(\.([0-9]+))?[eE]([+-]?)([0-9]{1,3})$ ]]; then
      i=${BASH_REMATCH[1]}; digits=$i${BASH_REMATCH[3]}; exp=$((10#${BASH_REMATCH[5]}))
      [ "${BASH_REMATCH[4]}" = - ] && exp=$((-exp))
      point=$((${#i} + exp))
      if [ "$point" -le -3 ]; then v=0
      elif [ "$point" -le 0 ]; then
        printf -v padding '%*s' "$((-point))" ''
        v=0.${padding// /0}$digits
      elif [ "$point" -ge "${#digits}" ]; then
        printf -v padding '%*s' "$((point - ${#digits}))" ''
        v=$digits${padding// /0}
      else v=${digits:0:point}.${digits:point}; fi
    elif [[ $v =~ ^[0-9]+(\.[0-9]+)?[eE]-[0-9]{4,}$ ]]; then v=0  # jq 的极小数小于半分
    else MONEY=""; return; fi
  fi
  case "$v" in ''|.|*[!0-9.]*|*.*.*) MONEY=""; return ;; esac
  case "$v" in *.*) i=${v%%.*}; f=${v#*.}000 ;; *) i=$v; f=000 ;; esac
  i=${i#"${i%%[!0]*}"}; i=${i:-0}
  cents=$(( (10#${f:0:3} + 5) / 10 ))
  if [ "$cents" -eq 100 ]; then
    # 整数进一：只递增最后一位非 9 数字，其后的 9 全部变成 0。
    nines=${i##*[!9]}; i=${i%"$nines"}; digit=${i: -1}
    i=${i%?}$((${digit:-0} + 1))${nines//9/0}; cents=0
  fi
  # 一百万美元以上不是可信的金额（1e300 会打出 301 位数字，把别的项都挤掉）：按没有处理，调用方
  # 都已把空 MONEY 当作「隐藏该项」（12-10）。舍入进位之后再判，999999.999 → $1000000.00 也隐藏
  [ "${#i}" -le 6 ] || { MONEY=""; return; }
  printf -v MONEY '$%s.%02d' "$i" "$cents"
}

# ── 响应式胶囊渲染（优先级分层）────────────────────────────────────────
# item <id> <组> <角色> <写法0> [写法1 ...]：写法从长到短；空写法0 = 不加入。
# 角色 = 值的文字色：PRI 主值（前景色加粗）/ MODEL 模型名 / SEC 次值 / TER 三级统计值 /
# NEU 前景色 / ACC 组色（字重 W_ACC）/ LIVE 组色不加粗（本轮花费正在涨）/ DIR、GIT 点缀 / WARN 提醒 / BAD 危险 / CRIT 强危险 /
# MUTED 弱化；底色按组（pcolor）。
# LB[id] = 标签（写法以它开头时，这段用组标签色 L_*，其余按角色上色）。
# 取舍顺序见「默认降级序列」（可被配置文件替换）；风险态由 verdict 置 NODROP。
declare -A GRP ROLE NODROP NV LV V VW LB FLASH
# 带百分比的项的登记表（meter / verdict 写）：液位、时间刻度、跨档提示都只读这里
declare -A PCT RST SPAN METER     # 项 → 已用%（空 = 没有可信的百分比）、重置时刻、窗口秒数；组 → 这组里登记过的项
# 附属项 → 主项：附属项的文字自己不带标签（↺12m、out 3h、+$1.84、今日金额），主项不在时看不出它属于谁。
# 回填时主项仍被丢就不恢复它（见 fit）。后六项的主项（5h / ctx / cache / git）默认序列永不丢弃，
# 配置里写了 step = drop q5 这类才会被丢。claudem / cachet 与 claude / cache 互斥且自带标签，不列。
declare -A DEPS=()
declare -A MAIN=([q7r]=q7 [q7out]=q7 [turn]=cost [today]=cost [dout]=day [spout]=spend
                [q5r]=q5 [q5out]=q5 [ctxin]=ctx [comp]=ctx [recache]=cache [gitst]=git)
ITEMS=()
item() {
  local id=$1 g=$2 r=$3 k=0; shift 3
  [ -z "$1" ] && return
  local parent=${MAIN[$id]:-}
  [ -z "$parent" ] || DEPS[$parent]+=" $id"
  ITEMS+=("$id"); GRP[$id]=$g; ROLE[$id]=$r; LV[$id]=0
  for t in "$@"; do dw "$t"; V[$id#$k]=$t; VW[$id#$k]=$DW; k=$((k + 1)); done
  NV[$id]=$k
}
E=$'\033'                # ESC 字节本身（约束 16）
JOIN=" "                 # 组内分隔：单个空格（「 · 」每处多占 2 列）

# 约束 13：显示宽度 → 全局 DW。先剔除本脚本用到的三字节窄符号（箭头、省略号、分支字形），
# 余下每个三字节字符（CJK / 全角）多占一列；多字节差 = 字节数 − 字符数，三字节字符各贡献 2。
# 双字节字符（西里尔 / 希腊 / 带重音的拉丁字母）占 1 列，从多字节差里扣掉——否则每个算半列，
# 刚好放得下的一行会被白白降级。只扣「首字节 0xC2–0xDF + 后继 0x80–0xBF」的合法双字节序列：
# 孤立的 0xC2–0xDF（非法 UTF-8）在 UTF-8 locale 下被 ${#s} 算作 1 个字符、终端显示成 U+FFFD
# 也占 1 列，按首字节扣半列会把这类名字算窄（模型只许偏宽、不许偏窄）。
# 非 UTF-8 locale 下 ${#s} 本就是字节数，结果偏大（宁可多降级，不溢出截断）。
UTF8=0; u=…; [ "${#u}" = 1 ] && UTF8=1               # 三字节字符在当前 locale 下算一个字符 = UTF-8
dw() {
  local s=$1 n m b t w
  n=${#s}
  s=${s//[↑↓↺↻…⇡⇣·]/}; s=${s//$'\xee\x82\xa0'/}
  m=${#s}
  local LC_ALL=C
  b=${#s}
  if [ "$UTF8" = 0 ]; then
    t=${s//[$'\xc2'-$'\xdf'][$'\x80'-$'\xbf']/}
    DW=$(( n + (b - m - (b - ${#t}) / 2) / 2 ))
    return
  fi
  # 三字节 / 四字节字符各比单列多占 1 列（双字节仍 1 列）；分别数完整序列，不能合并后除以 2 取整
  t=${s//[$'\xe0'-$'\xef'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf']/}
  w=$(( (b - ${#t}) / 3 ))
  t=${s//[$'\xf0'-$'\xf7'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf']/}
  w=$(( w + (b - ${#t}) / 4 ))
  DW=$(( n + w ))
}

# 非 UTF-8 locale（LC_ALL=C 等）下 ${s:0:n} / ${s%?} 按字节算，截断会落在多字节字符中间，输出里
# 出现非法 UTF-8（12-10 用户裁定）。下面两个函数只在这种 locale 下调用（UTF8=0）——UTF-8 locale 的
# 截断本来就落在字符边界，输出逐字节不变；全用内建、按字节匹配（约束 17）。
# utf8_tail <变量名>：去掉末尾不完整的 UTF-8 序列（首字节后面的后继字节不够数）
utf8_tail() {
  local LC_ALL=C s=${!1}
  case $s in
    *[$'\xc0'-$'\xf7']) s=${s%?} ;;
    *[$'\xe0'-$'\xf7'][$'\x80'-$'\xbf']) s=${s%??} ;;
    *[$'\xf0'-$'\xf7'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf']) s=${s%???} ;;
  esac
  printf -v "$1" '%s' "$s"
}
# utf8_first <变量名> <串>：串的第一个完整字符（首字节 + 紧跟着的后继字节）
utf8_first() {
  local LC_ALL=C s=$2 r
  r=${s#?}; r=${r#"${r%%[!$'\x80'-$'\xbf']*}"}
  printf -v "$1" '%s' "${s%"$r"}"
}

# 整行宽度 → 全局 W：每个可见胶囊组 = 2 端帽 + 各项宽度 + 组内 (项数 − 1) 个 JOIN；组间 1 空格。
# 按组记「可见项数 GC」「宽度和 GS」，calc_width 全量建一次，之后 setlv 每改一项 O(1) 增量更新
# （此前每一步都全量重算，加上回填后 90 列时降级要多花约 5 ms，2026-10-28 实测）。
# 前提：同一组的项在 ITEMS 里连续出现（item 调用顺序保证），否则渲染会拆成两个胶囊。
declare -A GC GS
calc_width() {
  local id g
  GC=(); GS=(); SUMC=0; NG=0
  for id in "${ITEMS[@]}"; do
    g=${GRP[$id]}; : "${GC[$g]:=0}" "${GS[$g]:=0}"
    [ "${LV[$id]}" -lt 0 ] && continue
    GC[$g]=$(( GC[$g] + 1 )); GS[$g]=$(( GS[$g] + VW[$id#${LV[$id]}] ))
  done
  for g in "${!GC[@]}"; do
    [ "${GC[$g]}" -gt 0 ] && { SUMC=$(( SUMC + 2 + GS[$g] + (GC[$g] - 1) * ${#JOIN} )); NG=$((NG + 1)); }
  done
  W=$(( SUMC + (NG > 0 ? NG - 1 : 0) ))
}
# setlv <id> <新写法级别（-1 = 丢弃）>：改 LV 并增量更新 W
setlv() {
  local id=$1 nv=$2 g=${GRP[$1]} c0=0 c1=0
  [ "${GC[$g]}" -gt 0 ] && c0=$(( 2 + GS[$g] + (GC[$g] - 1) * ${#JOIN} ))
  [ "${LV[$id]}" -ge 0 ] && { GS[$g]=$(( GS[$g] - VW[$id#${LV[$id]}] )); GC[$g]=$(( GC[$g] - 1 )); }
  [ "$nv" -ge 0 ] && { GS[$g]=$(( GS[$g] + VW[$id#$nv] )); GC[$g]=$(( GC[$g] + 1 )); }
  [ "${GC[$g]}" -gt 0 ] && c1=$(( 2 + GS[$g] + (GC[$g] - 1) * ${#JOIN} ))
  [ "$c0" -gt 0 ] && [ "$c1" -eq 0 ] && NG=$((NG - 1))
  [ "$c0" -eq 0 ] && [ "$c1" -gt 0 ] && NG=$((NG + 1))
  SUMC=$(( SUMC - c0 + c1 )); LV[$id]=$nv
  W=$(( SUMC + (NG > 0 ? NG - 1 : 0) ))
}

# 按降级序列逐步执行，每步后复核宽度，放得下即停。不存在 / 已丢弃 / 已是最短写法 /
# 风险态不可丢的项，对应步骤直接跳过。
# 放得下之后回填：后面某一步可能一次省出很多列（如缩短长模型名），
# 前面那些牺牲就不必要了。逆序逐项撤销——越晚被牺牲的越重要、越先恢复——撤销后仍在预算内才保留。
# 最后一步也要试：它可能连附属项一起丢了，主项单独放得下。
fit() {
  local st act id old new i m dep ok=0 budget cols
  local -a applied=()
  # 先判纯数字再按十进制规范化：COLUMNS=80x 或 080 进 $(( )) 会报错，0100 会被当八进制 64
  case "${COLUMNS:-}" in ''|*[!0-9]*) return ;; esac
  cols=${COLUMNS#"${COLUMNS%%[!0]*}"}
  [ "${#cols}" -le 9 ] || return    # 防止超大环境值回绕到窄屏宽度
  cols=$((10#${cols:-0})); [ "$cols" -gt 10 ] || return
  budget=$(( cols - SAFE_MARGIN ))
  calc_width; WCALC=1; [ "$W" -le "$budget" ] && return
  for st in "${STEPS[@]}"; do
    act=${st%% *}; id=${st#* }
    # 长的 DeepSeek 名先于花费让位；写在这里而不是 STEPS 里，自定义了 step 的配置同样生效
    if [ "${MEARLY:-0}" = 1 ] && [ "${LV[model]}" = 0 ] && { [ "$st" = "drop turn" ] || [ "$st" = "drop cost" ]; }; then
      setlv model 1; applied+=("model 0 1")
      [ "$W" -le "$budget" ] && { ok=1; break; }
    fi
    case "$act" in
      drop)    [ -n "${LV[$id]+x}" ] && [ "${LV[$id]}" -ge 0 ] && [ -z "${NODROP[$id]:-}" ] || continue
               # 自定义步骤可能先丢主项。把仍可见的附属项一起丢掉，逆序回填时先试主项。
               for dep in ${DEPS[$id]:-}; do
                 [ "${LV[$dep]}" -ge 0 ] || continue
                 applied+=("$dep ${LV[$dep]} -1")
                 setlv "$dep" -1
               done
               old=${LV[$id]}; setlv "$id" -1 ;;
      shrink)  [ -n "${LV[$id]+x}" ] && [ "${LV[$id]}" -ge 0 ] && [ $(( LV[$id] + 1 )) -lt "${NV[$id]}" ] || continue
               old=${LV[$id]}; setlv "$id" $(( old + 1 )) ;;
      *) continue ;;
    esac
    applied+=("$id $old ${LV[$id]}")
    [ "$W" -le "$budget" ] && { ok=1; break; }
  done
  [ "$ok" = 1 ] || return
  for (( i = ${#applied[@]} - 1; i >= 0; i-- )); do
    set -- ${applied[i]}; id=$1; old=$2; new=$3
    [ "${LV[$id]}" = "$new" ] || continue
    # 主项太宽放不回来时，较窄的附属项也不能单独恢复，否则会只剩「↺12m」「+$1.84」。
    m=${MAIN[$id]:-}; [ "$new" -lt 0 ] && [ -n "$m" ] && [ "${LV[$m]:-0}" -lt 0 ] && continue
    setlv "$id" "$old"; [ "$W" -le "$budget" ] || setlv "$id" "$new"
  done
}

# 项的文字颜色 → 全局 IC（约束 8：不用 $(...)）
icolor() {
  case "${ROLE[$1]}" in
    PRI)   IC="${E}[1;38;${T_NEU}m" ;;
    MODEL) IC="${E}[22;38;${T_MODEL}m" ;;
    SEC)   IC="${E}[22;38;${T_SEC}m" ;;
    TER)   IC="${E}[22;38;${T_TER}m" ;;
    ACC)   lcolor "$1"; IC="${E}[${W_ACC:-1};38;${LCV}m" ;;
    LIVE)  lcolor "$1"; IC="${E}[22;38;${LCV}m" ;;
    CRIT)  IC="${E}[1;38;${T_CRIT}m" ;;
    BAD)   IC="${E}[1;38;${T_BAD}m" ;;
    WARN)  IC="${E}[22;38;${T_WARN}m" ;;
    DIR)   IC="${E}[22;38;${T_DIR}m" ;;
    GIT)   IC="${E}[22;38;${T_GIT}m" ;;
    MUTED) IC="${E}[22;38;${T_MUTED}m" ;;
    *)     IC="${E}[22;38;${T_NEU}m" ;;
  esac
}

# 组标签色 → 全局 LCV（ctx 绿 / 额度紫 / 费用青 / 尾段弱化，以 Dracula 为例）
lcolor() {
  case "${GRP[$1]}" in
    ctx) LCV=$L_CTX ;; 5h) LCV=$L_QUOTA ;; 7d) LCV=$L_Q7 ;; usd|day) LCV=$L_USD ;; *) LCV=$T_MUTED ;;
  esac
}
# 组 → 胶囊底色 → 全局 PCV（告警胶囊 cache / claude 用 P_NEU）
pcolor() {
  case "$1" in
    git) PCV=$P_GIT ;; model) PCV=$P_MODEL ;; ctx) PCV=$P_CTX ;; 5h) PCV=$P_Q5 ;; 7d) PCV=$P_Q7 ;;
    usd|day) PCV=$P_USD ;; tail) PCV=$P_TAIL ;; *) PCV=$P_NEU ;;
  esac
}
# 一项的着色文本 → 全局 PT：标签段用组色、其余用角色色（调用前须已 icolor）。
# 跨档提示（FLASH，见「动效」）：百分比数字与 % 反显，标签与空格不动；反显后底色回到胶囊底色。
paint() {
  local l=${LB[$1]:-} rest
  if [ -n "$l" ] && [ "${2#"$l"}" != "$2" ]; then
    lcolor "$1"
    if [ -n "${FLASH[$1]:-}" ]; then
      rest=${2#"$l"}; FSP=${rest%%[!\ ]*}; flash_colors "$1"
      PT="${E}[22;38;${LCV}m${l}${IC}${FSP}${E}[1;38;${FT};48;${FB}m${rest#"$FSP"}${E}[48;${PCV}m"
    else
      PT="${E}[22;38;${LCV}m${l}${IC}${2#"$l"}"
    fi
  else
    PT="${IC}$2"
  fi
}
# 跨档提示的反显配色 → FB / FT：底 = 该项语义色（角色色），字 = 该组最好读的胶囊底色
# （液位开着用未填色 E_，否则用胶囊底色 P_）；T_ 对 P_ / E_ 的对比度都 ≥ 4.5，反显同样达标
flash_colors() {
  local k
  case "${ROLE[$1]}" in CRIT) FB=$T_CRIT ;; BAD) FB=$T_BAD ;; WARN) FB=$T_WARN ;; *) FB=$T_NEU ;; esac
  if [ "$GA" = 1 ]; then k=E_$GK; FT=${!k}; else FT=$PCV; fi
}

# ── 液位胶囊（GAUGE=on）──────────────────────────────────────────────────
# ctx / 5h / 7d / day（日预算与网关限额）四组的底色从左填到已用百分比，总宽（含两端帽）不变：填充列数 = 总宽 × 已用% 四舍五入，
# 0 < p < 100 时夹在 1..总宽-1（有一点用量就看得见，没满就不填右帽），0 为 0，≥ 100 为全宽。
# 分界可以落在文字中间，所以文字按「段」输出（gput）：整段在分界一侧就一次输出，只有被分界切开的
# 那一段才逐字符找切点——宽字符（用尽占 2 列）不拆、也不切开 UTF-8 序列（LC_ALL=C 下按字节处理）。
# 第五组 cache（只在黄色告警时）方向相反：已填 = 剩余秒数 ÷ (TTL/6)（往下退），色用 F_NEU / E_NEU，
# 没有 B_NEU（它不会 CRIT）也没有时间刻度；cold 与未到 TTL/6 时不登记，不画。
# 状态全在全局变量里（约束 8）：GA 本组是否画液位、GW 总宽、GN 已填列数、GX 当前列、GBG 当前底色、GT 时间刻度所在列。
# 时间刻度（5h / 7d）：窗口已过的时间占比落在哪一列，就给那一列的字符加下划线（SGR 4）；那一列是空格就顺延到下一列
# （下划线落在空格上像多出来的横线）。液位越过刻度 = 用得比时间快。只落在两端帽之间；重置时刻未知、不在本窗口内、
# 已用尽、或（含顺延后）正落在反显的数字上时不画。文字与宽度不变。
# gw <串> → GWID：按 UTF-8 序列逐字符量显示宽度，与 locale 无关（dw 在非 UTF-8 locale 下只给字节数）
gw() {
  local LC_ALL=C s=$1 t n w
  t=${s//[$'\x80'-$'\xbf']/}; n=${#t}                     # 去掉续字节 = 字符数
  s=${s//↑/}; s=${s//↓/}; s=${s//↺/}; s=${s//↻/}; s=${s//…/}; s=${s//⇡/}; s=${s//⇣/}; s=${s//·/}
  s=${s//$'\xee\x82\xa0'/}                                # 与 dw 同一份窄符号名单
  t=${s//[$'\xe0'-$'\xef'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf']/}; w=$(( (${#s} - ${#t}) / 3 ))
  t=${s//[$'\xf0'-$'\xf7'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf'][$'\x80'-$'\xbf']/}; w=$(( w + (${#s} - ${#t}) / 4 ))
  GWID=$(( n + w ))
}
# gauge_begin <组>：算本组是否画液位；画则定总宽 GW、填充列数 GN、已填 / 未填底色 GFC / GEC
# 画哪一项、画多满都取自登记表：只看本组里在场的项，取已用% 最高的（相等取先登记的：日预算先于网关限额），呼吸看它的
# 角色，时间刻度用它登记的重置时刻与窗口秒数。有一项在场而没有可信的百分比（「可能超支」）整组不画，免得被另一项的低液面误导。
gauge_begin() {
  local id w=2 n=0 p="" k main=""
  GA=0
  [ "$GAUGE_ON" = 1 ] || return 0
  case "$1" in ctx) GK=CTX ;; 5h) GK=Q5 ;; 7d) GK=Q7 ;; day) GK=USD ;; cache) GK=NEU ;; *) return 0 ;; esac
  for id in ${METER[$1]:-}; do
    [ "${LV[$id]:--1}" -ge 0 ] || continue
    [ -n "${PCT[$id]}" ] || return 0
    if [ -z "$p" ] || [ "${PCT[$id]}" -gt "$p" ]; then p=${PCT[$id]}; main=$id; fi
  done
  [ -n "$p" ] || return 0
  if [ "$UTF8" = 1 ]; then
    w=$(( 2 + GS[$1] + (GC[$1] - 1) * ${#JOIN} ))       # fit / calc_width 已按当前写法记好的各组宽度
  else                                                  # 非 UTF-8 locale：dw 只给字节数，逐项重新量
    for id in "${ITEMS[@]}"; do
      [ "${GRP[$id]}" = "$1" ] && [ "${LV[$id]}" -ge 0 ] || continue
      gw "${V[$id#${LV[$id]}]}"; w=$(( w + n + GWID )); n=${#JOIN}
    done
  fi
  GW=$w
  if [ "$p" -le 0 ]; then GN=0
  elif [ "$p" -ge 100 ]; then GN=$w
  else GN=$(( (w * p * 2 + 100) / 200 )); [ "$GN" -lt 1 ] && GN=1; [ "$GN" -gt $((w - 1)) ] && GN=$((w - 1)); fi
  k=F_$GK; GFC=${!k}; k=E_$GK; GEC=${!k}
  # 呼吸：主项为强红（CRIT）时已填色在 F 与 B 间每 2 秒切换一次（无状态，只看 now）
  if [ "$MOTION" = on ] && [ "${ROLE[$main]:-}" = CRIT ] && [ $(( now / 2 % 2 )) = 1 ]; then k=B_$GK; GFC=${!k}; fi
  GT=-1
  [ -z "${SPAN[$main]}" ] || gauge_tick "$p" "${RST[$main]}" "${SPAN[$main]}"
  GA=1; GX=0; GBG=""
}
gauge_tick() {   # gauge_tick <已用%> <重置时刻> <窗口秒数>：定时间刻度所在列 GT
  local r=${2%%.*}
  [ "$1" -lt 100 ] && [[ $r =~ ^[1-9][0-9]{0,11}$ ]] || return 0
  r=$(( r - now )); [ "$r" -gt 0 ] && [ "$r" -le "$3" ] || return 0
  GT=$(( GW * ($3 - r) / $3 ))
  [ "$GT" -lt 1 ] && GT=1; [ "$GT" -gt $(( GW - 2 )) ] && GT=$(( GW - 2 ))
}
# gcut <文本> <列宽> <列偏移>：切成 刻度前 / 刻度那个字符 / 其余 → TA TC TR 与列宽 WA WC（宽字符不拆）
gcut() {
  TA=""; TR=$1; WA=0; WC=1
  if [ "$UTF8" = 1 ] && [ "${#TR}" = "$2" ]; then TA=${TR:0:$3}; TC=${TR:$3:1}; TR=${TR:$3 + 1}; WA=$3; return; fi
  local LC_ALL=C
  while [ -n "$TR" ]; do
    utf8_first TC "$TR"; TR=${TR#"$TC"}; gw "$TC"; WC=$GWID
    [ $(( WA + WC )) -gt "$3" ] && return
    TA="${TA}${TC}"; WA=$(( WA + WC ))
  done
}
gbg() {   # gbg F|E：底色换到已填 / 未填（已经是就不重复输出）
  [ "$GBG" = "$1" ] && return
  GBG=$1
  if [ "$1" = F ]; then out="${out}${E}[48;${GFC}m"; else out="${out}${E}[48;${GEC}m"; fi
}
# gsplit：文字 t（宽 w，前景 s）被分界切开：逐字符取够 GN − GX 列放已填侧，其余放未填侧
gsplit() {
  if [ "$UTF8" = 1 ] && [ "${#t}" = "$w" ]; then           # UTF-8 locale 且每个字符一列（箭头等窄符号也算）：按字符切
    out="${out}${s}"; gbg F; out="${out}${t:0:GN - GX}"; gbg E; out="${out}${t:GN - GX}"
    return 0
  fi
  local LC_ALL=C c left="" cx=$GX
  if [[ $t != *[!\ -~]* ]]; then left=${t:0:GN - GX}; t=${t:GN - GX}    # 纯 ASCII：一列一字节
  else
    while [ "$cx" -lt "$GN" ] && [ -n "$t" ]; do
      utf8_first c "$t"; t=${t#"$c"}; gw "$c"; left="${left}${c}"; cx=$(( cx + GWID ))
    done
  fi
  gbg F; out="${out}${s}${left}"; gbg E; out="${out}${t}"
}
# gput <前景 SGR> <文本> <列宽>：按当前列号与分界输出一段文字（整段在分界一侧的常见情形内联，少一次函数调用）
gput() {
  local s=$1 t=$2 w=$3
  [ -n "$t" ] || return 0
  while [ "$GT" -ge "$GX" ] && [ "$GT" -lt $(( GX + w )) ]; do    # 时间刻度落在这一段：切开，给那个字符加下划线
    gcut "$t" "$w" $(( GT - GX ))
    # 落在空格上就顺延到下一列：一条孤零零的下划线像多出来的横线（`7d 60%_out 2d3h`）。胶囊里各项之间、标签与数值之间
    # 都只有单个空格，下一列必有字；顺延出了这一段（分隔符的那一列）就由下一次 gput 接手，所以仍是每个胶囊最多一个刻度
    if [ "$TC" = " " ]; then GT=$(( GT + 1 )); continue; fi
    GT=-1
    local tc=$TC tr=$TR wc=$WC wr=$(( w - WA - WC ))
    gput "$s" "$TA" "$WA"; gput "${s}${E}[4m" "$tc" "$wc"; out="${out}${E}[24m"; gput "$s" "$tr" "$wr"
    return
  done
  if [ $(( GX + w )) -le "$GN" ]; then
    [ "$GBG" = F ] || { GBG=F; out="${out}${E}[48;${GFC}m"; }
    out="${out}${s}${t}"
  elif [ "$GX" -ge "$GN" ]; then
    [ "$GBG" = E ] || { GBG=E; out="${out}${E}[48;${GEC}m"; }
    out="${out}${s}${t}"
  else gsplit; fi
  GX=$(( GX + w ))
}
# 一项的着色文本（液位版 paint）：标签段用组色、其余用角色色；跨档提示的反显块自带底色，输出后底色待重设
gpaint() {
  local id=$1 t=$2 l=${LB[$1]:-} w rest
  icolor "$id"
  if [ "$UTF8" = 1 ]; then w=${VW[$id#${LV[$id]}]}; else gw "$t"; w=$GWID; fi
  if [ -n "$l" ] && [ "${t#"$l"}" != "$t" ]; then
    gw "$l"; lcolor "$id"; gput "${E}[22;38;${LCV}m" "$l" "$GWID"    # 网关限额的标签是中文，占 2 列
    t=${t#"$l"}; w=$(( w - GWID ))
    if [ -n "${FLASH[$id]:-}" ]; then
      FSP=${t%%[!\ ]*}; rest=${t#"$FSP"}
      gput "$IC" "$FSP" "${#FSP}"; flash_colors "$id"
      out="${out}${E}[1;38;${FT};48;${FB}m${rest}"; GX=$(( GX + ${#rest} )); GBG=""    # 刻度落在反显数字里时这几秒不画
      return 0
    fi
  fi
  gput "$IC" "$t" "$w"
}

# 渲染：胶囊底色按组（pcolor），每一项按自己的角色上色（NEU 中性 / DIR、GIT 点缀 /
# WARN、BAD 语义色，BAD 加粗；MUTED 弱化）。尾段也包进胶囊。ctx / 5h / 7d / day / cache（黄色）五组在 GAUGE_ON 时走液位分支
render() {
  local id pg="" t j
  out=""; GA=0
  [ "$GAUGE_ON" = 1 ] && [ "$WCALC" != 1 ] && calc_width     # 液位要各组宽度；fit 没算过（宽度未知）时补算
  for id in "${ITEMS[@]}"; do
    [ "${LV[$id]}" -lt 0 ] && continue
    t=${V[$id#${LV[$id]}]}
    if [ "${GRP[$id]}" = "$pg" ]; then                       # 同组续项
      j=$JOIN
      if [ "$NC" = 1 ]; then out="${out}${j}${t}"
      elif [ "$GA" = 1 ]; then gput "${E}[22;38;${T_DIM}m" "$j" "${#j}"; gpaint "$id" "$t"
      else icolor "$id"; paint "$id" "$t"; out="${out}${E}[22;38;${T_DIM}m${j}${PT}"; fi
      continue
    fi
    close_group
    [ -n "$pg" ] && out="${out} "
    pg=${GRP[$id]}
    if [ "$NC" = 1 ]; then
      out="${out}${PL_LCAP}${t}"
    else
      gauge_begin "$pg"
      if [ "$GA" = 1 ]; then                                  # 左端帽是第 0 列：随分界定色
        if [ "$GN" -ge 1 ]; then j=$GFC; else j=$GEC; fi
        out="${out}${E}[${CAPSGR};${j}m${PL_LCAP}"; GX=1
        [ "$CAPSGR" = 48 ] && { [ "$GN" -ge 1 ] && GBG=F || GBG=E; }   # ascii 端帽用底色填，之后同色不必重设
        gpaint "$id" "$t"
      else
        pcolor "$pg"; icolor "$id"; paint "$id" "$t"; out="${out}${E}[${CAPSGR};${PCV}m${PL_LCAP}${E}[48;${PCV}m${PT}"
      fi
    fi
  done
  close_group
}
close_group() {
  [ -z "$pg" ] && return
  if [ "$NC" = 1 ]; then out="${out}${PL_RCAP}"; return; fi
  if [ "$GA" = 1 ]; then                                      # 右端帽是最后一列：只有全满才是已填色
    if [ "$GN" -ge "$GW" ]; then PCV=$GFC; else PCV=$GEC; fi
    out="${out}${E}[0m${E}[${CAPSGR};${PCV}m${PL_RCAP}${E}[0m"; return
  fi
  pcolor "$pg"; out="${out}${E}[0m${E}[${CAPSGR};${PCV}m${PL_RCAP}${E}[0m"
}
# 无色模式下端帽一律换成空格（私用区字形在无色时没有意义）
[ "$NC" = 1 ] && { PL_LCAP=" "; PL_RCAP=" "; }
CAPSGR=38; [ "$GLYPHS" = ascii ] && CAPSGR=48           # ascii 端帽是空格：用底色填，免得两头露出终端背景

# meter <项> <组> <已用%> [重置时刻 窗口秒数]：只登记
meter() {
  PCT[$1]=$3; RST[$1]=${4:-}; SPAN[$1]=${5:-}; METER[$2]+=" $1"
}
# verdict <项> <组> <已用%> <等级> <用完倒计时> [重置时刻 窗口秒数]：登记，并对这个额度下结论
#   → PR 百分比的角色、OR out 的角色、OT out 的文字、RISK 0/1；有风险时该项不可丢（百分比随 out 一起留下）
# 等级（statusline-tokens.py pace）：ok / warn 将提前用完 / high 已用 ≥ BAD_AT / bad 很快用完或用尽。
# 有百分比时百分比按【当前值】定色（≥ CRIT_AT → CRIT，≥ BAD_AT → BAD），缓存等级只贡献「很快用完」（bad）——
# 只看后台缓存的话，新会话 / 刚 /clear 时 82% 不红、窗口刚重置时 3% 会被旧缓存标红。无百分比时沿用等级。
# 风险 = 等级 warn / high / bad，或已用 ≥ BAD_AT。
verdict() {
  local lv=$4 eta=$5
  meter "$1" "$2" "$3" "${6:-}" "${7:-}"
  if [ -n "$3" ] && [ "$3" -ge 100 ]; then lv=bad; eta=用尽; fi      # 用尽不等后台缓存
  OR=WARN; PR=PRI
  if [ "$lv" = bad ]; then PR=CRIT; OR=CRIT
  elif [ -n "$3" ]; then
    if [ "$3" -ge "$CRIT_AT" ]; then PR=CRIT; elif [ "$3" -ge "$BAD_AT" ]; then PR=BAD; fi
  elif [ "$lv" = high ]; then PR=BAD; fi
  RISK=0
  case $lv in warn|high|bad) RISK=1 ;; *) [ -n "$3" ] && [ "$3" -ge "$BAD_AT" ] && RISK=1 ;; esac
  [ "$RISK" = 1 ] && NODROP[$1]=1
  case $eta in '') OT="" ;; 用尽) OT="用尽" ;; risk) OT="偏快" ;; *) OT="out $eta" ;; esac
}
# day_pct <已用> <限额> → 全局 DPCT：当前已用百分比（向下取整）；日预算 / 日限额没有 stdin 百分比，
# 只能由助手写出的十进制金额自算。统一成 4 位小数的整数再乘除（整数部分 ≤ 12 位，×100 不溢出 64 位），
# 更多的小数位直接截掉（单价可写到九位小数，乘出来的金额更长）；格式不对或限额为 0 留空，颜色退回按缓存等级
day_pct() {
  local re='^([0-9]{1,12})(\.([0-9]+))?$' a b f
  DPCT=""
  [[ $1 =~ $re ]] || return 0
  f=${BASH_REMATCH[3]}0000; a=$((10#${BASH_REMATCH[1]} * 10000 + 10#${f:0:4}))
  [[ $2 =~ $re ]] || return 0
  f=${BASH_REMATCH[3]}0000; b=$((10#${BASH_REMATCH[1]} * 10000 + 10#${f:0:4}))
  [ "$b" -gt 0 ] && DPCT=$((a * 100 / b))
}

# 环境
g=""; gs=""                                            # 长分支名（显示宽 > 24）可缩到 20 列 + …
if [ -n "$branch" ]; then
  g="${GLYPH_BRANCH}${branch}"; dw "$branch"
  if [ "$DW" -gt 24 ]; then                            # 按显示宽度截（中文分支名每字两列）
    # 从前 20 个字符起截：dw ≥ 字符数，更长的前缀不可能放进 20 列，结果与从全名逐字去尾相同，
    # 但不再按全名长度逐字量宽（109 字符的分支名此前每次渲染多约 5 ms）
    b=${branch:0:20}; while dw "$b"; [ "$DW" -gt 20 ]; do b=${b%?}; done
    [ "$UTF8" = 1 ] || utf8_tail b
    gs="${GLYPH_BRANCH}${b}…"
  fi
fi
# 目录与分支同一胶囊；窄屏可缩成最后一段（仍永不丢弃）
dshort=""; [ "${path##*/}" != "$path" ] && dshort=${path##*/}
item dir   git DIR "$path" ${dshort:+"$dshort"}
item git   git GIT "$g" ${gs:+"$gs"}
item gitst git SEC "${gstatus:+[${gstatus}]}"
# 模型名缩写链：全名 → 去 "Claude " 前缀与 " (…)" 后缀 → 首词取首字母（Opus 5.5 → O5.5）→ effort 取首字母。
# 此前只按「两个词」处理，"Claude Opus 5.5 (1M context)" 会被缩成 "COpus 5.5 (1M context)"。
# 无空格的名字取首个 "-" 段并保留方括号里的上下文标记：kimi-k2-0905[256k] → kimi[256k]，gpt-6.1-sol → gpt
# （DeepSeek 例外，见下）。带空格的仍按「首词首字母」缩（Opus 5.5 → O5.5）。
mbase=${model#Claude }; mbase=${mbase% (*)}
m1=${mbase%% *}; mshort=$mbase
if [ "$m1" != "$mbase" ]; then
  mf=${m1:0:1}; [ "$UTF8" = 1 ] || utf8_first mf "$m1"
  mshort="${mf}${mbase#* }"
elif [ "$mbase" != "${mbase%%-*}" ]; then
  mrest=${mbase#*-}; mtail=""
  case "$mrest" in *'['*) mtail="[${mrest#*[}" ;; esac
  mshort="${mbase%%-*}${mtail}"
fi
# DeepSeek 的名字长（deepseek-v4.1-flash high 占 24 列）：缩成 ds-flash（去版本号与 -MMDD 日期，flash / pro 仍分得清），
# 而且提前缩——fit 在丢本轮花费、会话费用之前先缩它（MEARLY，12-17 用户裁定）
MEARLY=0
if [[ $mbase =~ ^[Dd]eep[Ss]eek-([vV][0-9.]+-)?([A-Za-z][A-Za-z0-9-]*)(\[[^]]*\])?$ ]]; then
  ds_variant=${BASH_REMATCH[2]}
  mshort="ds-${ds_variant%-[01][0-9][0-3][0-9]}${BASH_REMATCH[3]}"; MEARLY=1
fi
case "$eff" in low) e1=L ;; medium) e1=M ;; high) e1=H ;; xhigh) e1=XH ;; max) e1=MAX ;; *) e1=$eff ;; esac
mv=(); pv=""
for v in "${model}${eff:+ ${eff}}" "${mbase}${eff:+ ${eff}}" "${mshort}${eff:+ ${eff}}" "${mshort}${e1:+·${e1}}"; do
  [ -n "$v" ] && [ "$v" != "$pv" ] && mv+=("$v"); pv=$v   # 去掉空串与重复写法
done
[ -n "$model" ] && item model model MODEL "${mv[@]}"

# 预算：ctx / 5h / 7d（ctx 阈值 CTX_WARN / CTX_BAD，额度分级见 statusline-tokens.py）
if [ -n "$ctx" ]; then
  meter ctx ctx "$ctx"
  case "$ctxlv" in bad) [ "$ctx" -ge "$CRIT_AT" ] && R=CRIT || R=BAD ;; warn) R=WARN ;; *) R=PRI ;; esac
  item ctx   ctx "$R" "ctx ${ctx}%" "ctx${ctx}%"; LB[ctx]=ctx
  item ctxin ctx SEC "$ctxin"
  # compact 次数并入 ctx 胶囊、弱化（它解释 ctx 为何骤降，不是告警）
  [ -n "$comp" ] && [ "$comp" -gt 0 ] && item comp ctx SEC "↻${comp}"
fi
if [ -n "$q5" ]; then
  verdict q5 5h "$q5" "$q5lv" "$q5out" "$q5win" 18000
  item q5 5h "$PR" "5h ${q5}%" "5h${q5}%"; LB[q5]=5h
  [ "$q5" -ge "$WARN_AT" ] || [ "$RISK" = 1 ] && item q5r 5h SEC "${q5r:+↺${q5r}}"
  item q5out 5h "$OR" "$OT" "!"
fi
if [ -n "$q7" ]; then
  # 结论在决定显不显示之前下：这一帧不显示，跨档提示也要记它的档位
  verdict q7 7d "$q7" "$q7lv" "$q7out" "${q7arg#*,}" 604800
  if [ "$q7" -ge "$WARN_AT" ] || [ "$RISK" = 1 ]; then
    item q7 7d "$PR" "7d ${q7}%" "7d${q7}%"; LB[q7]=7d
    item q7r 7d SEC "${q7r:+↺${q7r}}"
    item q7out 7d "$OR" "$OT" "!"
  fi
fi

# 费用（见头部「费用口径」）
# 本轮花费：缓存里是十进制金额（写法同 rcost），整数部分 ≥7 位或写法不对按不可信隐藏；四舍五入后是 $0.00 也隐藏；
# 会话费用被隐藏时它跟着隐藏（12-11 用户裁定）。money 与会话费用同一套舍入，下面各分支都在它之后才重新调用。
if [ -n "$p_turn" ]; then
  if [[ $p_turn =~ ^[0-9]{1,6}(\.[0-9]+)?$ ]]; then money "$p_turn"; else MONEY=""; fi
  case $MONEY in ''|\$0.00) p_turn="" ;; *) p_turn="+$MONEY" ;; esac
fi
# 正在花钱：最近 TURN_LIVE 秒内还在涨就用费用组色（不加粗），停下后回到次值灰。只换颜色，无状态、不加进程
turnrole=SEC
if [ "$MOTION" = on ] && [[ $p_turnat =~ ^[1-9][0-9]{0,11}$ ]]; then
  not_future "$p_turnat" p_turnat
  [ $((now - p_turnat)) -lt "$TURN_LIVE" ] && turnrole=LIVE
fi
if [ "$mode" = relay ] && [ -n "$r_cost" ]; then
  # 两个中转站来源给的是同一种账单（statusline-tokens.py 的 Bill），展示上的差别只在这个 case 里：
  #   day_off 今日整项不显示    day_lim 对照它画日胶囊的限额（空 = 不对照）
  #   cap_pre 日胶囊金额的前缀  day_pre / day_q 今日单独显示时的前缀与问号
  day_off=0; day_lim=""; cap_pre=""; day_pre=""; day_q=""
  case $r_source in
    local*)   # 本地计价：估算带 ~；日预算与网关限额各管各的；今日不完整标 ?
      day_lim=$r_limit
      [ "$r_gest" = estimate ] && { cap_pre="~"; day_pre="~"; }
      case $r_partial in day|both) day_q="?" ;; esac ;;
    *)        # CC Switch：网关限额优先于供应商日限额，日网关连今日金额一起替掉；不对照限额时标「全库」
      if [ -z "$sp" ]; then day_lim=$r_limit; elif [ "$spper" = daily ]; then day_off=1; fi
      day_pre="全库 "; [ "$r_gest" = estimate ] && day_pre+="含估"
      [ "$r_uncertain" = 1 ] && day_q="?" ;;
  esac
  money "$r_cost"; c=$MONEY; [ -n "$c" ] && [ "${r_unpriced:-0}" -gt 0 ] 2>/dev/null && c="${c}+"
  [ -n "$c" ] && [ "$r_uncertain" = 1 ] && c="${c}?"
  if [ -n "$c" ]; then
    case $r_est in estimate) c="~$c" ;; mixed) c="含估$c" ;; esac
  fi
  if [ "$r_partial" = unknown ] || [ "$r_partial" = both ]; then c=未定价; fi
  item cost usd ACC "$c"
  item turn usd "$turnrole" "${c:+$p_turn}"
  if [ "$day_off" = 1 ]; then
    :
  elif [ -n "$r_today" ]; then
    if [ -n "$sp" ] && [ -n "$r_global" ]; then money "$r_global"; else money "$r_today"; fi
    t1=$MONEY; money "$day_lim"
    if [ -n "$t1" ] && [ -n "$MONEY" ]; then
      day_pct "$r_today" "$day_lim"
      verdict day day "$DPCT" "$dlv" "$dout"
      item day day "$PR" "${cap_pre}${t1}/${MONEY}"
      item dout day "$OR" "$OT" "!"
    else
      [ -n "$t1" ] && t1="$day_pre$t1$day_q"
      item today usd SEC "$t1"
      case $r_alert in
        possible) item day day WARN "可能超支"; meter day day ""; NODROP[day]=1 ;;
        reached) item day day CRIT "已达预算"; meter day day 100; NODROP[day]=1 ;;
      esac
    fi
  elif [ "$r_state" = pending ]; then
    item today usd SEC "计算中"
  elif [ "$r_state" = incomplete ]; then
    item today usd WARN "今日不全"
  elif [ "$r_state" = error ]; then
    item today usd WARN "计价异常"
  fi
elif [ -n "$costraw" ]; then
  money "$costraw"
  if [ "$mode" = sub ]; then
    item cost usd ACC "$MONEY"
    item turn usd "$turnrole" "${MONEY:+$p_turn}"
  else
    item cost usd ACC "${MONEY:+${MONEY}*}"      # 本轮花费与 rcost 同源：账本金额没有时不挂在标价估算后面
  fi
fi
if [ "$mode" = relay ] && [ -z "$r_cost" ]; then
  if [ "$tok_ok" = 0 ]; then item today usd SEC "已过期"
  elif [ "$r_state" = error ]; then item today usd WARN "计价异常"
  elif [ "$tok_loaded" != 1 ] && [ -n "$tp" ] && [ "$tp" != "-" ]; then item today usd SEC "计算中"
  fi
fi
# 网关花费限额 rate_limits.spend_limit：今日 / 本周 / 本月 $已用/$限额，
# 缺美元时显示百分比；着色与 5h / 7d 同规则，节奏由 statusline-tokens.py 按 period 窗口外推
if [ -n "$sp" ]; then
  case "$spper" in daily) pn="UTC 今日" ;; weekly) pn=本周 ;; monthly) pn=本月 ;; *) pn=限额 ;; esac
  t1=""
  if [ -n "$spusd" ] && [ -n "$splim" ]; then
    money "$spusd"; t1=$MONEY; money "$splim"
    # 任一金额不可信（被隐藏）时退回百分比，不拼出「今日 /$5.00」
    if [ -n "$t1" ] && [ -n "$MONEY" ]; then v0="${pn} ${t1}/${MONEY}"; v1="${t1}/${MONEY}"; else t1=""; fi
  fi
  if [ -z "$t1" ]; then
    v0="${pn} ${sp}%"; v1="${sp}%"
  fi
  verdict spend day "$sp" "$splv" "$spout"
  item spend day "$PR" "$v0" "$v1"; LB[spend]=$pn
  item spout day "$OR" "$OT" "!"
fi

# 告警：cache 将过期（黄）/ 已冷（红）、Claude 故障（major / critical，红）
ct=""
case "$cache" in
  '') ;;
  cold) item cache cache BAD "cache cold" "cold"; item recache cache BAD "${recache:++${recache}}" ;;
  *) read -r left ttl <<< "$cache"
     # 不合常理的 expires_at（1e300）经 jq 变成 1e+300，进算术会报错、丢掉整条命令：按「隐藏」处理
     case "$left" in ''|*[!0-9]*) left=0; ttl=0 ;; esac
     if [ "$left" -ge 60 ]; then cm="$((left / 60))m"; else cm="${left}s"; fi
     if [ $((left * 6)) -lt "$ttl" ]; then
       item cache cache WARN "cache ${cm}" "c${cm}"; item recache cache WARN "${recache:++${recache}}"
       # 液位：剩余秒数 ÷ (TTL/6) 的百分比（向下取整，必 < 100），还有一点剩余时至少 1，gauge_begin 再按总宽取列
       pc=$(( left * 600 / ttl )); [ "$pc" -lt 1 ] && [ "$left" -gt 0 ] && pc=1
       meter cache cache "$pc"
     elif [ $((left * 2)) -lt "$ttl" ]; then
       ct=$cm                                   # 过半：尾段弱化；未过半则隐藏
     fi ;;
esac
# 缓存意外失效：上面没有更要紧的 cache 提醒时才显示。只有一次时给重写量，多次时前面加次数（x3 +900k，都是会话累计）
if [ -n "$miss" ] && [ -z "${LV[cache]+x}" ]; then
  read -r mn mt <<< "$miss"; mr=""; [ "$mt" = - ] || mr="+$mt"; [ "$mn" -gt 1 ] && mr="x${mn}${mr:+ $mr}"
  item cache cache WARN "cache miss" "miss"; item recache cache WARN "$mr"
fi
case "$st_ind" in
  major|critical) item claude claude BAD "claude ${st_ind}" "$st_ind" ;;
esac

# 辅助尾段（同一胶囊；标签弱化色、值次值灰）。hit 用会话级累计（statusline-tokens.py），拿不到再回落 stdin
case "$st_ind" in minor|maintenance) item claudem tail MUTED "claude ${st_ind}" "$st_ind" ;; esac
hit_label=hit; hit_prefix=""; hit_approx=""
if [ -n "$t_hit" ]; then
  hit=$t_hit
  hit0=$((10#${hit%.*})); _hf=${hit#*.}
  if [[ $_hf == [5-9]* ]]; then
    # 宽屏恰为 N.5 时，原始比例的整数舍入才可能是 N 或 N+1。
    # 旧缓存缺少 hit0 或两字段矛盾时，按宽屏值取整。
    [[ $_hf =~ ^50*$ && $t_hit0 == "$hit0" ]] || hit0=$((hit0 + 1))
  fi
  [ "$t_hitpart" = 1 ] && hit_approx="~"         # 少数消息没上报缓存用量，比例只含其余消息
elif [ -n "$hit" ]; then
  hit_label="进程 hit"; hit_prefix=进程
fi
item cachet tail TER "${ct:+cache ${ct}}" "$ct"; LB[cachet]=cache
item hit    tail TER "${hit:+${hit_label} ${hit_approx}${hit}%}" "${hit_prefix}${hit_approx}${hit0}%"; LB[hit]=$hit_label
item io     tail TER "${t_in:+↑${t_in}${t_out:+ ↓${t_out}}}" "${t_in:+↑${t_in}}"
item api    tail TER "${apidur:+api ${apidur}}" "$apidur"; LB[api]=api
item msgs   tail TER "${msgs:+m${msgs}}"

# ── 跨档提示（MOTION=on，需要有色）──────────────────────────────────────────
# 档位 = 已用百分比落在三道阈值的哪一档（0..3；ctx 用 CTX_WARN / CTX_BAD / CRIT_AT，额度用 WARN_AT /
# BAD_AT / CRIT_AT）。只看当前百分比、不看预测等级，免得预测来回抖时一直闪。档位与上一帧记录的不同
# （升、降都算）→ 接下来 FLASH_SECS 秒把该项的百分比数字反显（FLASH[项]=1，由 paint / gpaint 画）。
# 状态文件 $SLT/claude-sl-seen-<会话键>.cache 一行 6 段、tab 分隔（约束 5）：
#   ctx 档 \t ctx 跨档时刻 \t 5h 档 \t 5h 时刻 \t 7d 档 \t 7d 时刻
# 档位 0–3、没有记录是 "-"；会话第一次记录某项时时刻记 0（只记录、不提示）。该项这一帧缺失（如额度还没
# 下发）就保留它的旧记录。文件内容不可信：cache_ok（本人普通文件、非符号链接）、read -n 限长、逐段校验，
# 形状不对整行按没有处理；未来时刻按 not_future 归零。只在档位变化（或首次）那一帧写：同目录临时文件
# （内建 printf + noclobber 即 O_EXCL）+ mv 原子替换，失败静默——这一次 mv 是约束 17 的第二个例外。
seen_tier() { TR=0; [ "$1" -ge "$2" ] && TR=1; [ "$1" -ge "$3" ] && TR=2; [ "$1" -ge "$4" ] && TR=3; }
seen_update() {
  local f="${SLT}/claude-sl-seen-${skey}.cache" i k tmp line changed=0 ok=1
  local r0="" r1="" r2="" r3="" r4="" r5="" rx=""
  local -a nm=(ctx q5 q7) val=("${PCT[ctx]:-}" "${PCT[q5]:-}" "${PCT[q7]:-}") ot=("" "" "") ots=(0 0 0) nt nts rec
  local -a th=("$CTX_WARN $CTX_BAD $CRIT_AT" "$WARN_AT $BAD_AT $CRIT_AT" "$WARN_AT $BAD_AT $CRIT_AT")
  if cache_ok "$f"; then
    IFS=$'\t' read -r -n 100 r0 r1 r2 r3 r4 r5 rx < "$f" 2>/dev/null || [ -n "$r0" ]
    rec=("$r0" "$r1" "$r2" "$r3" "$r4" "$r5")
    [ -z "$rx" ] || ok=0
    for i in 0 1 2; do
      case "${rec[2 * i]}" in
        -) [ "${rec[2 * i + 1]}" = - ] || ok=0 ;;
        [0-3]) case "${rec[2 * i + 1]}" in ''|*[!0-9]*|???????????????????*) ok=0 ;; esac ;;
        *) ok=0 ;;
      esac
    done
    if [ "$ok" = 1 ]; then                     # 形状不对的整行不用（按没有记录处理）
      for i in 0 1 2; do
        [ "${rec[2 * i]}" = - ] && continue
        ot[i]=${rec[2 * i]}; k=$((10#${rec[2 * i + 1]})); not_future "$k" "ots[$i]"
      done
    fi
  fi
  nt=("${ot[@]}"); nts=("${ots[@]}")
  for i in 0 1 2; do
    [ -n "${val[i]}" ] || continue            # 缺失：沿用旧记录
    # shellcheck disable=SC2086  # 有意拆成三个阈值参数
    seen_tier "${val[i]}" ${th[i]}
    if [ -z "${ot[i]}" ]; then nt[i]=$TR; nts[i]=0; changed=1
    elif [ "${ot[i]}" != "$TR" ]; then nt[i]=$TR; nts[i]=$now; changed=1; fi
    [ "${nts[i]}" -gt 0 ] && [ $(( now - nts[i] )) -lt "$FLASH_SECS" ] && FLASH[${nm[i]}]=1
  done
  [ "$changed" = 1 ] && [ ! -d "$f" ] || return 0
  for i in 0 1 2; do
    if [ -n "${nt[i]}" ]; then line="${line:+$line$'\t'}${nt[i]}"$'\t'"${nts[i]}"; else line="${line:+$line$'\t'}-"$'\t'-; fi
  done
  tmp="${SLT}/.claude-sl-seen-${skey}.$$.${RANDOM}"
  set -C
  { printf '%s\n' "$line" > "$tmp"; } 2>/dev/null && { mv -f "$tmp" "$f" 2>/dev/null || rm -f "$tmp" 2>/dev/null; }
  set +C
  return 0
}
if [ "$MOTION" = on ] && [ "$NC" = 0 ] && [ "$SLT_OK" = 1 ] && [ -n "$sid" ] && [ -n "${PCT[ctx]:-}${PCT[q5]:-}${PCT[q7]:-}" ]; then
  seen_update
fi

fit
render
printf '%s' "$out"                     # 约束 16：%s 而非 %b，外部文本里的反斜杠不被解释

# ── 脱钩后台刷新（慢段下一周期更新；abort 杀掉也无害，下轮重试）──────────
# shellcheck disable=SC2086  # $pack 有意按空格拆成逐个参数：值里没有空白与通配符，见 jq 里的 pack
[ -n "${CLAUDE_SL_NO_REFRESH:-}" ] || \
( "$BASH" "$SELF" --refresh "$dir" "${tp:--}" "${sid:--}" "$mode" $pack >/dev/null 2>&1 & ) 2>/dev/null   # 测试 / 预览设 CLAUDE_SL_NO_REFRESH=1：不派生后台刷新，结果确定、无残留进程

true
