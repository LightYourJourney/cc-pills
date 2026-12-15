#!/usr/bin/env bash
#
# Claude Code subagent 状态行脚本
# ================================
#
# 渲染 agent 面板中每个 subagent 行，替代默认的「name · description · tokens」：
#   graphify 提取 chunk 1/9  — opus-5 · tok 145k ↑480/s · ctx 剩85% · 4m04s
#   └─任务标签（按宽截断）      └─模型  └─已用token+自测速率 └─其上下文剩余 └─运行时长
#
# ⚠️ 纯文本输出：官方文档称面板支持 ANSI 颜色，但实测（2026-08-07）转义码被
# 当作字面文本显示（`[1;36m` 直接上屏）。故全部段落零 ANSI；ctx <20% 用 ⚠
# 标记替代红色。若未来版本真渲染 ANSI 再考虑加回。
#
# 契约（来源：code.claude.com/docs/en/statusline · Subagent status lines）
# ----------------------------------------------------------------------
# ⚠️ 上游已弃用这个设置键：Claude Code 2.1.330–2.1.332 的二进制里有
#   「subagentStatusLine is deprecated in favor of mods and will stop working in a
#   future release」，每个会话都会提示一次，官方文档也已删掉这一节。替代品是本仓库的 mod
#   `mods/agent-row`（AgentRow 渲染点）；本脚本保留到上游真正停用为止，只修 bug。
#   - stdin：每个刷新 tick 一个 JSON 对象：columns（行可用宽度）+ tasks[]，
#     每个 task 含 id/name/type/status/description/label/startTime/model/
#     effort/contextWindowSize/tokenCount/tokenSamples/cwd
#   - stdout：每行一个 {"id": "<task id>", "content": "<行内容>"}，
#     content 原样渲染（支持 ANSI）；不输出某 id = 该行保留默认渲染
#
# 字段格式（从 Claude Code 二进制核实，版本随升级可能变化）
# ----------------------------------------------------------------------
#   - startTime：epoch 毫秒（任务创建处 `startTime:Date.now()`）
#   - tokenSamples：纯数字数组（最后 16 次 tokenCount，文档称「约五秒一次」）。
#     元素无时间戳，换算速率要假设 tick 间隔——违背「不显示推算值」原则，故
#     【不使用】；速率改为脚本自记状态实测：tokenCount 上次变化的 (时刻, 读数)
#     存进状态文件，两个变化点之间求差。
#
# ⚠️ 估算值声明（与主状态栏脚本同一原则：字段缺失/不可靠即整段隐藏）
# ----------------------------------------------------------------------
#   - ctx 段需 contextWindowSize/tokenCount（v2.1.205+，模型未解析时缺失）
#   - effort 段需 v2.1.214+，继承会话档位时缺失
#   - 时长段仅在 startTime 为可信 epoch 毫秒（>1e12）且任务处于活跃态（running /
#     pending / waiting / 空状态）时显示；速率段仅在有上个变化点、间隔 ≥1s、读数增加
#     且 ≥1 tok/s 时显示，读数不变时沿用上一段、10 秒后隐藏
#
# 状态文件：显式 CLAUDE_SUBAGENT_SL_STATE 优先；否则跟随主栏缓存根——
#   $CLAUDE_SL_TMP/claude-subagent-sl-<uid>.json（调用方建好目录），或
#   ${TMPDIR:-/tmp}/claude-sl-<uid>/claude-subagent-sl-<uid>.json（需要时 0700 创建）。
#   多会话共享：读-改-写全程在同一把 mkdir 锁内，锁内重新读取后再合并（不会用旧快照
#   覆盖别家条目）；抢锁超过 1s 就放弃本次写回。条目超 600s 剪枝（本轮输入里还在的条目
#   不参与：剪掉后会被当成新条目重建，读数没变也把速率基线挪到现在），mkstemp/mktemp + mv
#   原子替换，状态文件 0600；条目 = tokenCount 上次变化的 (t, k) 与那一段的速率 r，
#   读数不变就不动（事件驱动的密集重跑不冲刷速率基线）；读数回落（压缩）距上次采样满 1 秒
#   才重置基线，不满 1 秒的回落当成并发进程晚到的旧读数、不动条目。
#   锁路径被普通文件 / 符号链接占住时先清掉再重试；mtime 取不到（锁刚被释放）就重试、不当 0；
#   残锁超过 5s 后回收，但有 owner 且持有者 PID 仍存活时只放弃本轮、不动别人的锁；mtime 在
#   未来时，2 秒以内的按新锁继续等（取完时刻后对方才跨进下一秒建的新锁，可能还没写 owner），
#   更远的未来（时钟回拨）才按超过 5s 并看 PID；只有真实算出的锁龄超过 60s 才不看
#   PID 直接回收（PID 复用）。
#   锁里记 owner（PID.token），释放只删自己的锁。
#   写回失败落 STATE.fail（单行 "epoch 原因码"），成功写回时删除；原因码供诊断工具解码。
#   显式 CLAUDE_SUBAGENT_SL_STATE 时标记同样落在状态文件旁，生命周期归调用方。
#   缓存根不是本人拥有的真实目录时只渲染、不读写状态。旧版写在共享 /tmp 的状态不迁移
#   （只有速率基线，丢失代价是一帧）。
#
# 工程约束（修改时必须保留）
# --------------------------
#   1. jq 缺失、输入/状态解析失败：静默不输出或按空状态处理，绝不输出错误
#   2. 末尾 true 保证退出码恒 0
#   3. 截断按显示宽度算（1/2 字节 UTF-8 字符 1 列，3/4 字节 2 列，与主栏 dw() 同模型）；
#      emoji 组合序列仍可能被切开（不产生乱码，只是显示残缺）
#
# 配套设置键：subagentStatusLine（用户级 settings.json + CC Switch 共享层）
#

# --facts（自述模式，见下）不需要 jq，也不读 stdin
[ "${1:-}" = --facts ] || command -v jq >/dev/null 2>&1 || { while IFS= read -r _; do :; done; exit 0; }  # 纯 builtin 排空 stdin，不依赖 PATH

umask 077                                    # 状态文件只给本人读写
# 显式 CLAUDE_SUBAGENT_SL_STATE 最高优先；否则与主栏共用私有根，让
# CLAUDE_SL_TMP（预览 / 测试）只设一处就能同时隔离两套缓存。
fnv64() {
  local LC_ALL=C k=$1 h=-3750763034362895579 i c
  for (( i = 0; i < ${#k}; i++ )); do
    printf -v c '%d' "'${k:i:1}"
    h=$(( (h ^ (c & 255)) * 1099511628211 ))
  done
  printf -v PK '%016x' "$h"
}

state_ok=0; make_root=0; base_safe=1
if [ -n "${CLAUDE_SUBAGENT_SL_STATE:-}" ]; then
  STATE=$CLAUDE_SUBAGENT_SL_STATE; state_ok=1   # 显式文件：父目录由调用方负责
else
  if [ -n "${CLAUDE_SL_TMP:-}" ]; then
    sroot=$CLAUDE_SL_TMP
    while [ "${sroot%/}" != "$sroot" ] && [ "$sroot" != "/" ]; do sroot=${sroot%/}; done
  else
    t=${TMPDIR:-/tmp}; t=${t%/}
    sroot="$t/claude-sl-${UID:-0}"; make_root=1
  fi
  scope=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
  case $scope in /*) ;; *) scope=${PWD%/}/$scope ;; esac
  while [ "${scope%/}" != "$scope" ] && [ "$scope" != "/" ]; do scope=${scope%/}; done
  if [ "$scope" != "$HOME/.claude" ]; then
    fnv64 "$scope"
    if [ "$make_root" = 1 ]; then
      sroot="$sroot-profile-$PK"                  # 默认根与主栏同用兄弟目录
    else
      if [ -d "$sroot" ] && [ ! -L "$sroot" ] && [ -O "$sroot" ]; then base_safe=1; else base_safe=0; fi
      sroot="$sroot/profile-$PK"; make_root=1    # 显式根：与主栏同嵌套子目录，根无效时仍自述预期路径
    fi
  fi
  STATE="$sroot/claude-subagent-sl-${UID:-0}.json"
  [ "$base_safe" = 1 ] && [ "$make_root" = 1 ] && [ "${1:-}" != --facts ] && [ ! -d "$sroot" ] && mkdir -m 700 "$sroot" 2>/dev/null
  [ "$base_safe" = 1 ] && [ -d "$sroot" ] && [ ! -L "$sroot" ] && [ -O "$sroot" ] && state_ok=1
fi
# 自述模式：把状态文件路径报给仓库里的诊断工具（它不必再抄一份路径规则）。只读，不建目录。
facts_enc() {
  local v=$1
  v=${v//\\/\\\\}
  v=${v//$'\n'/\\n}
  v=${v//$'\r'/\\r}
  printf '%s' "$v"
}
if [ "${1:-}" = --facts ]; then
  printf '%s\n' "cc-pills-facts=6" "state=$(facts_enc "$STATE")" \
    "state_explicit=$([ -n "${CLAUDE_SUBAGENT_SL_STATE:-}" ] && echo 1 || echo 0)"
  exit 0
fi

# 残锁判定：lock 目录的 mtime（BSD / GNU stat 顺序同主脚本，不能反）
if [ "${OSTYPE#darwin}" != "$OSTYPE" ] && [ -x /usr/bin/stat ]; then
  mtime() { /usr/bin/stat -f %m "$1" 2>/dev/null; }
else
  mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null; }
fi

# 合法 JSON 不含原始 NUL。read 遇到分隔符即成功，读到 EOF 则已收齐整个批次。
if IFS= read -r -d '' input; then exit 0; fi

prev='{}'
# $(<file) 是内建读，不 fork；状态文件必须是本人的普通文件（不跟随符号链接）。
# 外面套一层 { …; } 2>/dev/null（同样不 fork）：文件里有 NUL 字节时 bash ≥ 4.4 会往 stderr 打
# 「命令替换：忽略输入中的 null 字节」，写在赋值后面的重定向拦不住它（12-10）。下面三处同理。
[ "$state_ok" = 1 ] && [ -f "$STATE" ] && [ ! -L "$STATE" ] && [ -O "$STATE" ] &&
  { prev=$(< "$STATE"); } 2>/dev/null
# 每个状态快照必须恰好含一个对象；损坏或多值的文件从空状态重建。
is_obj() { printf '%s' "$1" | jq -se 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1; }
is_obj "$prev" || prev='{}'
initprev=$prev                              # 锁内重读后与它比较：未变就省一次 jq

# ── 渲染各行 ────────────────────────────────────────────────────────────
# 渲染 jq 的第一行先输出它取的时刻，写回用同一个时刻：两边各取一次 now 时，中间抢锁的
# 等待会让状态里记下的速率与刚显示的对不上（实测显示 ↑2.1k/s、状态记 1788）。
# 渲染和锁内合并共用口径，异常 token 读数不参与速率采样。
JQ_FIELDS='
  def clean: gsub("[\r\n\t\u2028\u2029]+"; " ") | gsub("\\p{Cc}"; "") | sub("^ +"; "") | sub(" +$"; "");
  def tokens: if type == "number" and . >= 0 and . < 999950000000 then . else null end;
  def textfield: if type == "string" then clean else "" end;
  def agent_sample:
    objects | select(.id | type == "string") | (.status | textfield) as $st
    | {id, state: $st, live: (["running", "", "pending", "waiting"] | index($st) != null),
       count: (.tokenCount | tokens)};
  def agent_info:
    agent_sample + {size: (.contextWindowSize | tokens),
       started: ((.startTime | numbers) // null), model: (.model | textfield),
       effort: (.effort | if type == "number" then tostring else textfield end),
       name: (.name | textfield), label: (.label | textfield), description: (.description | textfield)};
'
rendered=$(printf '%s\n' "$prev" "$input" | jq -sc "$JQ_FIELDS"'
  # 显示宽度：与主栏 dw() 同一模型——1/2 字节 UTF-8 字符各占 1 列，3/4 字节占 2 列。
  # jq 的 length 数的是码点，中文与 emoji 只算 1，按它分预算会让中文描述超宽，
  # 面板于是把行尾（tok、ctx 剩余、时长）裁掉。
  # 已知按 1 列显示的 3 字节符号（与主栏 dw() 里被剔除的那一组同源）
  def narrow: . == 8230 or . == 8593 or . == 8595 or . == 8634 or . == 8635
              or . == 8673 or . == 8675;
  def cw: if narrow then 1 elif . > 2047 then 2 else 1 end;
  def dw: [explode[] | cw] | add // 0;
  def kfmt:
    if . >= 999450000 then "\(. / 100000000 | round / 10)B"
    elif . >= 99950000 then "\(. / 1000000 | round)M"
    elif . >= 999500 then "\(. / 100000 | round / 10)M"
    elif . >= 999.5 then "\(. / 1000 | round)k"
    else "\(round)" end;
  def cut($n):                                # 截到显示宽度 ≤ $n（含截断符 …）
    if dw <= $n then .
    elif $n < 2 then ""
    else (reduce explode[] as $c ({s: "", w: 0};
            if .w > $n then .
            else ([$c] | implode) as $ch | ($c | cw) as $w
              | if .w + $w > $n - 1 then {s: .s, w: ($n + 1)}
                else {s: (.s + $ch), w: (.w + $w)} end
            end)
          | .s) as $pre
         | if $pre == "" then "" else ($pre + "…") end
    end;
  def just_parts: map(select(. != "")) | join(" · ");
  def fit_tail($budget; $tok):
    (just_parts) as $full
    | if ($full | dw) <= $budget then $full
      # 与 AgentRow 同序：先去速率、effort、模型、时长、token，最后才弃 ctx 警告。
      else first(foreach [[2, $tok], [1, ""], [0, ""], [4, ""], [2, ""], [3, ""]][] as $step
                 (.; .[$step[0]] = $step[1]; just_parts | select(dw <= $budget))) // "" end;
  # 共享状态通过 stdin 传入，避免多会话的大文件超过单个命令行参数上限。
  # 先验完整批次，再输出时刻与各行；无效输入不会启动写回或更新诊断标记。
  select(length == 2 and (.[1] | type == "object" and (.tasks | type == "array")))
  | .[0] as $prev | .[1] as $in
  | now as $now
  | $now,
  ($in
  | (.columns | if type == "number" and . > 0 then . else 120 end) as $cols
  | (.tasks // [])[]
  # 逐行兜底：task 本身不是对象时只让那一行回到默认渲染；不兜的话整个 jq 中止，坏行之后的行
  # 全部丢失。字段类型不对（status 是数字、tokenCount 是字符串、effort 是对象……）不丢行，按
  # 「没有这个字段」只隐藏它那一段——与 mod 同口径（12-10 用户裁定；此前 status / effort / name
  # 被 tostring 原样打出来，其余几种让整行回到默认渲染）
  | try (
    agent_info | .state as $st | .live as $live | .count as $tc

  # ── ctx 剩余百分比（纯文本；token 为 0 视为尚无首次用量，隐藏；<20% 追加 ⚠）──
  | (if ($tc != null) and ($tc > 0) and (.size > 0)
     then ((100 - ($tc * 100 / .size)) | floor
           | if . < 0 then 0 elif . > 100 then 100 else . end)
     else null end) as $pct
  | (if $pct == null then null
     elif $pct < 20 then "ctx 剩\($pct)%⚠"
     else "ctx 剩\($pct)%" end) as $ctxS

  # ── 运行时长（startTime 为 epoch 毫秒；非活跃态不显示；≥24h 用 XdYh）────
  | (if $live and (.started > 1e12)
     then (($now - .started / 1000) | floor | if . < 0 then 0 else . end)
     else null end) as $dur
  | (if $dur == null then null
     elif $dur < 60    then "\($dur)s"
     elif $dur < 3600  then "\(($dur / 60) | floor)m\(("0" + (($dur % 60) | tostring))[-2:])s"
     elif $dur < 86400 then "\(($dur / 3600) | floor)h\(("0" + ((($dur % 3600) / 60 | floor) | tostring))[-2:])m"
     else "\(($dur / 86400) | floor)d\((($dur % 86400) / 3600) | floor)h"
     end) as $durS

  # ── token 增速：tokenCount 两个「变化点」之间求差（活跃态、间隔 ≥1s 且 <600s、读数增加、
  #    ≥1 tok/s 才显示）。状态里记的是上次变化的 (t, k) 与那一段的速率 r：读数没变就沿用 r，
  #    10 秒没有新读数则隐藏。基线不能按「上次运行的时刻」推进——面板约 5 秒才读一次
  #    tokenCount，事件驱动的重跑读数没变却挪了基线，下次读数到来时 5 秒的增量会被算进
  #    1–3 秒里（实测偏高 2–5 倍）──
  | ($prev[.id] // null) as $p
  | (if $live and ($tc != null) and ($tc > 0) and ($p | type == "object")
        and (($p.t | type) == "number") and ($p.k | tokens | . > 0)
     then ($now - $p.t) as $dt
       | if $dt < 0 or $tc < $p.k then null
         elif $tc > $p.k and $dt >= 1 then
           (if $dt < 600 then (($tc - $p.k) / $dt) else null end)
         elif (($p.r | type) == "number") and $dt < 10 then $p.r
         else null end
     else null end) as $r
  # 999.5 起就走 k 格式（round 到 0.1k）：否则 999.7 会被 round 成四位的 ↑1000/s
  | (if $r == null or $r < 1 then null
     elif $r >= 999.5 then ((($r / 100) | round) as $t | "↑\($t / 10 | floor).\($t % 10)k/s")
     else "↑\($r | round)/s" end) as $rateS

  # ── 其余各段（纯文本，无 ANSI——面板会把转义码当字面文本显示）─────────
  | (if $tc == null or $tc <= 0 then "" else ($tc | kfmt) end) as $tok
  | (.model | sub("^claude-"; "") | sub("\\[1m\\]$"; "")) as $model
  | .effort as $eff | .name as $rawname
  | (if .label != "" then .label else .description end) as $desc
  # name 通常是无信息量的 "agent"，只有携带真实名字时才显示
  | (if $rawname != "" and $rawname != "agent" and ($desc | contains($rawname) | not)
     then $rawname else "" end) as $name
  | (if $tok == "" then "" else "tok \($tok)" end) as $tokBase
  | ($tokBase + (if $tokBase != "" and $rateS != null then " \($rateS)" else "" end)) as $tokS

  | (if $st == "" or $st == "running" then ""
     elif ("[\($st)]" | dw) <= $cols then " [\($st)]"
     elif $cols >= 4 then " [\($st | cut($cols - 2) | if . == "" then "…" else . end)]"
     elif $cols >= 1 then " \($st | cut($cols) | if . == "" then "…" else . end)"
     else "" end) as $stTag
  | ([$model, $eff, $tokS, ($ctxS // ""), ($durS // "")]
     | fit_tail($cols - ($stTag | dw); $tokBase)) as $tail
  | (if $tail != "" then "  — " + $tail else "" end) as $sepTail
  # 名字也按显示宽度截断：名字优先级低于尾段，超宽时先裁名字，否则长名字会顶着整行超出 columns。
  # 与描述同一个 4 列门槛：预留分隔空格后剩不到 4 列时只能挤出「r…」这样的 1 字符残片，宁可不放。
  | ($cols - ($sepTail | dw) - ($stTag | dw)) as $headBudget
  | (if $name == "" then ""
     # 名字后的空格只会在接描述时才带：没有描述时 nb 不预留这 1 列，否则本可完整放下的名字会被裁
     else ($headBudget - (if $desc != "" then 1 else 0 end)) as $nb
       | if $nb < 4 then "" else ($name | cut($nb)) end
     end) as $nm
  | ($nm + (if $nm != "" then " " else "" end)) as $head

  # ── 描述按剩余显示宽度截断（截断符 …）────────────────────────────────
  # 预算用各段实际拼出的字符串算，不再用魔法数（— 在 dw 里就算 2 列）；$tail 里有
  # 「ctx 剩85%」这样的中文，按码点算预算会偏窄
  | ($cols - ($head | dw) - ($sepTail | dw) - ($stTag | dw)) as $budget
  | (if $desc == "" or $budget < 4 then "" else ($desc | cut($budget)) end) as $desc2
  | (if $desc2 != "" then ($head + $desc2 + $sepTail)
     # 没有描述时，名字可以占满预算，连同原先预留的分隔空格。
     elif $name != "" and $headBudget >= 4 then (($name | cut($headBudget)) + $sepTail)
     else $tail end) as $line

  # 什么都没有可显示：不输出，这一行回到默认渲染；只有状态标签时去掉标签前的分隔空格
  | (if $line != "" then $line + $stTag
     elif $stTag != "" then ($stTag | ltrimstr(" "))
     else "" end) as $body
  | select($body != "")
  | { id: .id, content: $body }
  ) catch empty)
' 2>/dev/null) || exit 0
[ -n "$rendered" ] || exit 0
# 第一行是渲染时刻，只喂给写回、不能出现在 stdout；渲染失败或没有行时什么都不打印。
n=""
case $rendered in
  *$'\n'*) n=${rendered%%$'\n'*}; rendered=${rendered#*$'\n'} ;;
  '') ;;
  *) n=$rendered; rendered="" ;;
esac
[ -n "$rendered" ] && printf '%s\n' "$rendered"

# ── 状态写回（共享合并、600s 剪枝、读数变化才推进基线、原子替换）────────
# 读-改-写全程持锁，锁内重新读取状态：否则两个实例都用开始时的快照，后写者会覆盖
# 先写者的条目。抢不到锁（1s）就放弃本次写回——宁少一帧速率，也不丢别人的更新。
# 锁里记 owner（PID.token）：释放只删自己的锁；残锁超 5s 后回收，有 owner 且持有者
# PID 仍存活时不抢（owner 缺失说明创建者没走到那步，直接回收）；未来 mtime 2 秒以内的按新锁
# 继续等（可能还没写 owner），更远的未来才按超过 5s 并看 PID，只有真实锁龄超过 60s 的一律
# 回收（PID 复用）。
sdir=${STATE%/*}; [ "$sdir" = "$STATE" ] && sdir=.
# 写回失败落 STATE.fail（单行 "epoch 原因码"），供诊断工具读取，不再推演锁目录。
# 标记是符号链接时先删链接本身：mv -f 对「指向目录的链接」会把文件搬进目标目录。
# 真目录不是我们的标记，不往里写（诊断会报）。
mark_fail() {
  local mark="${STATE}.fail" t
  [ -L "$mark" ] && rm -f "$mark" 2>/dev/null
  [ -d "$mark" ] && return 0
  t=$(mktemp "$sdir/.claude-sl-panel-fail.XXXXXX" 2>/dev/null) || return 0
  { printf '%s %s\n' "${EPOCHSECONDS:-$(date +%s)}" "$1" > "$t" &&
    mv -f "$t" "$mark"; } 2>/dev/null || rm -f "$t" 2>/dev/null
  return 0
}
# 空 stdin（手工运行）没有可记的 task；目录不可写时 mkdir 必然失败——两种情况都不抢锁，
# 免得白等 1 秒，也不把它们记成写回失败（后者由诊断的 缓存/后台刷新 报）。
lock="$STATE.lock"; got=0; tried=0
if [ -n "$input" ] && [ "$state_ok" = 1 ] && [ ! -d "$STATE" ] && [ -d "$sdir" ] && [ -w "$sdir" ]; then
  tried=1
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if mkdir "$lock" 2>/dev/null; then got=1; break; fi
    # 每次失败都重取：等待期间锁可能换主人，新锁的 mtime 会落在缓存的时刻之后
    nowsec=${EPOCHSECONDS:-$(date +%s)}
    # 锁路径被普通文件 / 符号链接占住时 mkdir 永远失败：不是我们的锁，直接清掉重试。
    if [ -L "$lock" ] || { [ -e "$lock" ] && [ ! -d "$lock" ]; }; then
      rm -f "$lock" 2>/dev/null; continue
    fi
    lt=$(mtime "$lock")
    # 不是纯数字也按没取到（12-10）：GNU stat 的 -f 是「文件系统信息」，-c 那次落空、回落到 -f
    # 时锁又被别人建起来，拿到的就是多行文本——下面的 [ -gt ] 与算术会报错并中止整个循环，单个
    # 词的文本则在算术里按 0 算。
    case $lt in *[!0-9]*) lt="" ;; esac
    # 锁恰好在 mkdir 与 stat 之间被释放：取不到 mtime 不代表锁很老，重试。按 0 算会把锁龄
    # 算成整个 epoch，跳过 PID 检查去 rm 一把刚被别人建起来的新锁。
    [ -n "$lt" ] || { sleep 0.05; continue; }
    if [ "$lt" -gt "$nowsec" ]; then
      # 2 秒以内的未来：取完时刻后对方才跨进下一秒 mkdir 的新锁，可能还没写 owner——按新锁
      # 等。owner 为空时下面不会进 PID 检查，折算成「超过 5 秒」会把这把活锁直接 rm 掉。
      if [ $((lt - nowsec)) -le 2 ]; then sleep 0.05; continue; fi
      # 更远的未来（时钟回拨）：按「超过 5 秒」处理，但仍要看 PID——
      # 「超过 60 秒不看 PID」只适用于真实算出来的锁龄。
      lt=$((nowsec - 5))
    fi
    if [ $((nowsec - lt)) -ge 5 ]; then
      # 超 5 秒的残锁：持有者 PID 还活着就继续等，否则回收（无 owner 说明创建者没走到写 owner
      # 那步）。超过 60 秒的不再看 PID：合法持有者只持锁几十毫秒，那个 PID 多半已被无关的长寿
      # 进程复用——照旧等下去，所有会话的写回都会失败、每轮白等 1 秒，直到它退出。
      owner=""; [ ! -L "$lock/owner" ] && [ -f "$lock/owner" ] && { owner=$(< "$lock/owner"); } 2>/dev/null
      pid=${owner%%.*}
      if [ $((nowsec - lt)) -lt 60 ]; then
        case "$pid" in ''|*[!0-9]*|0) ;; *) if kill -0 "$pid" 2>/dev/null; then sleep 0.05; continue; fi ;; esac
      fi
      rm -rf "$lock" 2>/dev/null; continue          # 残锁 / 非空异常目录（被杀的进程遗留）
    fi
    sleep 0.05
  done
fi
release_lock() {                                  # 只删自己的锁（token 不符时不动）
  owner=""; [ ! -L "$lock/owner" ] && [ -f "$lock/owner" ] && { owner=$(< "$lock/owner"); } 2>/dev/null
  [ "$owner" = "$tok" ] && rm -rf "$lock" 2>/dev/null
}
if [ "$got" = 1 ]; then
  tok="$$.${RANDOM:-0}"
  printf '%s' "$tok" > "$lock/owner" 2>/dev/null
  trap release_lock EXIT
  prev='{}'
  [ -f "$STATE" ] && [ ! -L "$STATE" ] && [ -O "$STATE" ] && { prev=$(< "$STATE"); } 2>/dev/null
  [ "$prev" = "$initprev" ] || is_obj "$prev" || prev='{}'
  new=$(printf '%s\n' "$prev" "$input" | jq -sc --argjson n "$n" "$JQ_FIELDS"'
    .[0] as $prev | .[1] | [.tasks[] | agent_sample] as $agents | now as $wall
    # 本轮 input 里出现的 id 不参与 600 秒剪枝：剪掉后会被当成新条目按 $n 重建，读数没变
    # 也把基线挪到了现在，下一次读数增加时会算出一个跨越整个剪枝窗口的假速率。
    # 剪枝按写回时刻 $wall 而不是渲染时刻 $n：别家进程可能在本轮渲染之后写入条目，
    # 按 $n 会把那些 t > $n 的新鲜条目当「未来时间戳」丢掉（并发写回实测丢条目）。
    | ($agents | map(.id)) as $ids
    | ($prev | with_entries(.key as $id | select(
        (.value | type == "object")
        and (.value.t | type == "number")
        and (.value.t <= $wall)
        and ((.value.t > ($wall - 600)) or (($ids | index($id)) != null))))) as $base
    | reduce $agents[] as $t
        ($base;
         $t.id as $i | $t.count as $c
         | if .[$i].t > $n then .  # 锁内重读到了更新的基线，旧采样的状态和读数都已过时
           elif ($t.live | not) then del(.[$i])
           elif $c == null then .[$i] //= {t: $n, k: null}
           elif (.[$i].k | tokens) == null or (.[$i].k == 0 and $c > 0)
             then .[$i] = {t: $n, k: $c, r: null}
           # 读数回落：距上次采样满 1 秒才当成压缩、重置基线并清空速率。不满 1 秒的多半是带旧
           # 读数的并发进程晚到（新帧已写回之后才渲染 / 拿锁，上面的 t > $n 拦不住），不动该
           # 条目——否则基线被拉回旧值、r 清空，随后的速率偏高约 3 倍。渲染侧不看间隔，回落的
           # 这一帧照旧不显示速率。
           elif $c < .[$i].k then
             if ($n - .[$i].t) >= 1 then .[$i] = {t: $n, k: $c, r: null} else . end
           elif $c > .[$i].k and ($n - .[$i].t) >= 1 then
             (.[$i].k) as $k | ($n - .[$i].t) as $dt
             | .[$i] = {t: $n, k: $c, r: (if $dt < 600 then (($c - $k) / $dt) else null end)}
           else . end)
  ' 2>/dev/null)
  if [ -n "$new" ]; then
    tmp=$(mktemp "$sdir/.claude-sl-panel.XXXXXX" 2>/dev/null)   # .claude-sl-*：残留由主栏每日清理收走
    if [ -z "$tmp" ]; then mark_fail tmp
    elif ! printf '%s' "$new" > "$tmp" 2>/dev/null; then rm -f "$tmp"; mark_fail write
    elif ! mv -f "$tmp" "$STATE" 2>/dev/null; then rm -f "$tmp"; mark_fail mv
    else { [ -e "${STATE}.fail" ] || [ -L "${STATE}.fail" ]; } && rm -f "${STATE}.fail" 2>/dev/null
    fi
  else
    mark_fail merge
  fi
  release_lock
elif [ "$tried" = 1 ]; then
  # 真正尝试过抢锁才记 busy；没尝试是路径 / 权限问题，由 缓存/根 与 缓存/面板状态 报
  mark_fail busy
fi

true
