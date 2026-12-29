# ═══ 数据来源 ══════════════════════════════════════════════════════════
# 随 tools/doctor.sh 一起 source；必须保持 bash 3.2 兼容。
sec 数据来源
# 冒烟：用安全夹具真跑一次已安装脚本（隔离缓存目录、不派生后台刷新、不碰用户数据）。
# 跑两份夹具比对：结果不同才说明 stdin 真的进了渲染——一个只会 echo 的脚本也能「非空」。
scratch=$(mktemp -d "${TMPDIR:-/tmp}/ccpills-doctor.XXXXXX" 2>/dev/null)
trap '[ -n "${scratch:-}" ] && rm -rf "$scratch"' EXIT
smoke=$DEST/statusline-command.sh
# 一致时用相同内容的可信源码，避免重复打开安装路径。差异副本由 COPY_OLD 跳过。
if [ "$RUNTIME" = 0 ] || [ ! -f "$smoke" ]; then smoke=$REPO/src/statusline-command.sh; fi
mkfx() {   # mkfx <current_dir> <ctx 总输入> <已用%> <模型名> <费用> [5h%]
  # 单引号里不能换行续行（反斜杠是字面量），所以整条 JSON 写在一行。
  # 子进程的 cwd 固定为 $scratch，差异只来自 stdin 里的 workspace.current_dir —— 否则一个
  # 只 printf "$PWD" 的占位脚本也会因为两次 cd 不同而「通过」差分。
  rl=""
  [ -n "${6:-}" ] && rl=',"rate_limits":{"five_hour":{"used_percentage":'"$6"',"resets_at":'"$((NOW + 7200))"'}}'
  # 相对目录由 runfx 的 cwd 解析，TMPDIR 里的引号或反斜杠不会被拼进 JSON。
  printf '{"session_id":"doctor-fixture","transcript_path":"","cwd":".","workspace":{"current_dir":"%s"},"model":{"display_name":"%s"},"effort":{"level":"high"},"cost":{"total_cost_usd":%s,"total_api_duration_ms":123000},"context_window":{"total_input_tokens":%s,"context_window_size":200000,"used_percentage":%s},"prompt_cache":{"warm":true,"caching_observed":true,"ttl":"5m","expires_at":%s,"recache_tokens_if_cold":1234}%s}' \
    "$1" "$4" "$5" "$2" "$3" "$((NOW + 120))" "$rl"
}
runfx() {  # runfx <夹具> → 全局 RUNOUT（固定在同一目录执行）
  RUNOUT=$( cd "$scratch" 2>/dev/null && printf '%s' "$1" | \
            CLAUDE_SL_TMP="$scratch/slt" CLAUDE_SL_NO_REFRESH=1 COLUMNS=0 \
            TERM_PROGRAM='' LC_TERMINAL='' bash "$smoke" 2>/dev/null )
}
if [ "$COPY_OLD" = 1 ]; then
  # 与 load_facts 同一条守卫：答不出 --facts 的副本不执行。这个文件名不专属于 cc-pills，
  # 也不能指望它认 CLAUDE_SL_TMP / CLAUDE_SL_NO_REFRESH，跑它就破坏只读承诺。
  res SKIP 数据/stdin "已安装副本有差异或不支持 --facts，跳过冒烟。请重装，或确认可信后加 --runtime" "bash $REPO/install.sh"
elif [ ! -f "$smoke" ]; then
  res SKIP 数据/stdin "找不到可执行的 statusline-command.sh"
elif [ ! -r "$smoke" ] || { [ -f "$DEST/statusline-command.sh" ] && [ ! -r "$DEST/statusline-command.sh" ]; }; then
  res SKIP 数据/stdin "已安装副本不可读，执行不了（见 安装/副本-statusline-command.sh）"
elif [ -z "$scratch" ]; then
  res SKIP 数据/stdin "无法创建临时目录，跳过冒烟"
else
  mkdir -p "$scratch/a" "$scratch/b" 2>/dev/null
  # 差分同时落在 dir（workspace.current_dir）、ctxin（总输入）、ctx / 模型 / 费用与 5h 额度上：
  # COLUMNS=0 表示宽度未知，跳过降级，避免用户自定义步骤和预留边距影响字段校验。
  runfx "$(mkfx ./a 123456 37 'Opus 5.5' 1.23 20)"; outA=$RUNOUT
  runfx "$(mkfx ./b 654321 88 'Doctor Fixture B' 9.87)"; outB=$RUNOUT
  # 差分只能证明 stdin 进了进程；只提取固定几个字段的占位脚本也会因两份夹具不同而通过。
  # ctxin 必须出现，再要求模型 / ctx% / 费用 / 目录任一出现；目录可能被 truncate_length
  # 截短，不能绑定完整路径。
  dir_a="${scratch##*/}/a"; dir_b="${scratch##*/}/b"
  ca=0; cb=0; oa=0; ob=0
  case "$outA" in *'123k'*) ca=1;; esac
  case "$outB" in *'654k'*) cb=1;; esac
  for m in 'Opus 5.5' '37%' '$1.23' "$dir_a"; do
    case "$outA" in *"$m"*) oa=1; break;; esac
  done
  for m in 'Doctor Fixture B' '88%' '$9.87' "$dir_b"; do
    case "$outB" in *"$m"*) ob=1; break;; esac
  done
  # 非空 + 不是最简行 + 两份夹具结果不同 + ctxin 与至少一个可辨识字段真的被渲染出来
  case "$outA" in
    '')            res FAIL 数据/stdin "冒烟无输出（${smoke}）" \
                     "依次看 环境/jq、环境/bash、安装/副本-statusline-command.sh" ;;
    'Opus 5.5 · 37%') res FAIL 数据/stdin "只渲染出版本守卫的最简行（模型 · ctx%）：主渲染路径没跑起来" \
                     "看 环境/bash：PATH 里的 bash 需要 ≥${BASH_MIN}，或让脚本换到 ≥${BASH_MIN} 的 bash" ;;
    *'"session_id"'*|*'"context_window"'*|*'"prompt_cache"'*)
                     res FAIL 数据/stdin "输出包含 stdin 原文（${smoke}）：疑似透传/占位脚本，主渲染路径没有执行" \
                     "确认该文件是 cc-pills 的 statusline-command.sh，而不是包装脚本或占位脚本" ;;
    *) if [ "$outA" = "$outB" ]; then
         res FAIL 数据/stdin "两份不同夹具渲染出相同结果：stdin 没有真正进入渲染（${smoke}）" \
           "确认该文件是 cc-pills 的 statusline-command.sh，而不是包装脚本或占位脚本"
       elif [ "$ca" = 0 ] || [ "$cb" = 0 ] || [ "$oa" = 0 ] || [ "$ob" = 0 ]; then
         res FAIL 数据/stdin "缺少 ctxin 或其余字段的渲染形态（ctxin ${ca}/${cb}，其他 ${oa}/${ob}）：疑似占位脚本（${smoke}）" \
           "确认该文件是 cc-pills 的 statusline-command.sh"
       else
         res PASS 数据/stdin "冒烟通过：两份夹具结果不同（${#outA} 字符），主渲染路径与字段解析都正常"
       fi ;;
  esac
fi

if [ -z "$TRANSCRIPT" ]; then
  res SKIP 数据/transcript "未指定；加 --transcript <jsonl> 可检查某个会话"
elif [ ! -e "$TRANSCRIPT" ]; then
  res FAIL 数据/transcript "$TRANSCRIPT 不存在" "确认会话 id 与路径（~/.claude/projects/<项目>/<session>.jsonl）"
elif [ ! -f "$TRANSCRIPT" ] || [ ! -r "$TRANSCRIPT" ]; then
  res FAIL 数据/transcript "$TRANSCRIPT 不是可读的普通文件" "检查权限"
else
  res PASS 数据/transcript "可读（$(fsize "$TRANSCRIPT") 字节）"
fi

# 计费模式只看运行时 stdin 才能确定；这里只做「配置层面」的推断，供 CC Switch 检查用。
# CC Switch 的标准写法是把 ANTHROPIC_BASE_URL 写进 settings.json 的 env，Claude Code 启动后
# 才注入到状态栏进程；因此 settings 有值时以它为准（shell 里的同名变量可能只是旧的官方地址），
# 没有 settings 值时才回退到 shell。
base=""; base_src=""
if [ "$SJ_OK" = 1 ]; then
  # 值原样取（含尾部的换行 / 制表符）：算不算中转站交给渲染脚本判，这里不自己过滤（12-08 用户裁定）。
  # 末尾补一个 x 再去掉，$(…) 才不会吃掉尾部换行。不是字符串 / 空串按没有处理；NUL 进不了
  # 环境变量，含 NUL 的值也按没有处理。
  base=$(jq -j '.env | objects | .ANTHROPIC_BASE_URL | strings |
    select(length > 0 and index("\u0000") == null) | . + "x"' "$sj" 2>/dev/null)
  base=${base%x}
  [ -n "$base" ] && base_src="settings.json 的 env"
fi
if [ -z "$base" ]; then
  base=${ANTHROPIC_BASE_URL:-}; base_src="shell 环境变量"
fi
# 这个地址算不算中转站，由渲染脚本判（它的模式判定里就是这一句）
# （地址就是 shell 环境变量时，开头取事实那一次已经判过）
if [ "$base" = "${ANTHROPIC_BASE_URL:-}" ]; then
  relay=$F_relay_env
else
  D_relay_env=0; ANTHROPIC_BASE_URL=$base load_facts "$FACTS_SRC" D_ || true
  relay=$D_relay_env
fi
if [ "$relay" = 1 ]; then
  # 先去掉最后一个 @ 及之前的部分再截路径：密码里有未编码的 / 时，先截路径会把 user:pass 当成 host
  # 显示出来。路径里带 @ 的地址因此只显示 @ 之后的一段——宁可 host 不准，凭据不进屏幕
  host=${base#*://}; host=${host##*@}
  host=${host%%[/?#]*}                   # 路径 / query / fragment 也不进屏幕，只给 host
  host=${host//[[:cntrl:]]/}             # 只在显示时去掉控制字符：别把换行 / 转义序列打上屏
  note="ANTHROPIC_BASE_URL=${host}（${base_src}）"
elif [ "$SJ_OK" = 1 ]; then
  note="未设置自定义 ANTHROPIC_BASE_URL（shell 环境变量与 settings.json 的 env 都查过）"
else
  note="未设置自定义 ANTHROPIC_BASE_URL（shell 环境变量已查；settings.json 无法读取）"
fi
# 苹果 SQLite 的只读限制（12-10 用户裁定：不改读法，诊断给提示）：macOS 自带的 python3 链接苹果的
# SQLite，以 mode=ro 打不开「WAL 模式、旁边没有 -wal 文件」的库（标准 SQLite 会自己建旁文件）。
# CC Switch 没开着时账本多半就是这个状态，渲染拿不到账本，费用回落成 $x* 而没有任何提示。
# 两个条件都成立才算：① 账本文件头第 18–19 字节是 02 02（WAL）且旁边没有 -wal——只读文件头，
# 不用 SQLite 打开它，不在账本旁边留任何文件；② 用助手会用的那个 python3（py3，见 env.sh）在冒烟的
# 临时目录里建一个小 WAL 库、关闭并删掉旁文件，再以 mode=ro 打开——打不开说明这个 python 有此限制。
# -I：不把当前目录放进 sys.path（项目里的同名模块不能干扰探测）。
wal_ro_blocked() {  # wal_ro_blocked <库>：0 = 这个库此刻用 python3 只读打不开，原因就是上面这一条
  [ -n "${scratch:-}" ] && [ -d "$scratch" ] || return 1
  [ "$(py3 -I -c '
import os, sqlite3, sys
db, probe = sys.argv[1], sys.argv[2]
def is_wal(p):
    with open(p, "rb") as f:
        h = f.read(20)
    return h[:16] == b"SQLite format 3\x00" and h[18:20] == b"\x02\x02"
try:
    if not is_wal(db) or os.path.lexists(db + "-wal"):
        sys.exit(0)
    c = sqlite3.connect(probe)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE t (x)")
        c.commit()
    finally:
        c.close()
    for s in ("-wal", "-shm"):
        if os.path.lexists(probe + s):
            os.unlink(probe + s)
    if not is_wal(probe):
        sys.exit(0)
    enc = probe.replace("%", "%25").replace("#", "%23").replace("?", "%3F")
    try:
        r = sqlite3.connect(("file://" if enc.startswith("/") else "file:") + enc + "?mode=ro", uri=True)
        try:
            r.execute("SELECT COUNT(*) FROM t").fetchone()
        finally:
            r.close()
    except sqlite3.Error:
        print("blocked")
except Exception:
    pass
' "$1" "$scratch/walprobe.db" 2>/dev/null)" = blocked ]
}
if [ "$relay" = 0 ]; then
  # 订阅模式下渲染侧从不打开 CC Switch 库（statusline-tokens.py 约束 7），诊断也不打开
  res SKIP 数据/CCSwitch库 "未使用中转站（${note}），不会打开数据库"
elif [ "${F_cost_source:-ccswitch}" = local ]; then
  res SKIP 数据/CCSwitch库 "使用本地 Transcript 计价（${note}），不会打开数据库"
elif [ ! -e "$CCSWITCH_DB" ]; then
  res WARN 数据/CCSwitch库 "未找到 ${CCSWITCH_DB}（${note}）：中转站费用会回落为 \$x*（标价估算），日限额不显示" \
    "安装 CC Switch 并让它记录用量，或忽略（只是估算口径不同）"
elif [ ! -f "$CCSWITCH_DB" ]; then
  # 只判 -e / -r 不够：FIFO 能通过两者，随后 python 去打开它会一直阻塞到有写端出现，诊断就永远挂住
  res WARN 数据/CCSwitch库 "${CCSWITCH_DB} 不是普通文件（目录 / FIFO / 设备）：无法按 SQLite 库只读打开，中转站费用会回落为 \$x*" \
    "确认路径指向 CC Switch 的数据库文件；本工具不会打开它"
elif [ -z "$pver" ] || ! ver_ge "$pver" "$PY_MIN"; then
  res SKIP 数据/CCSwitch库 "python3 缺失、无法运行或低于 ${PY_MIN}，无法只读校验（见 环境/python3）"
elif [ ! -r "$CCSWITCH_DB" ]; then
  res WARN 数据/CCSwitch库 "${CCSWITCH_DB} 不可读：中转站费用会回落为 \$x*" "chmod u+r \"$CCSWITCH_DB\"（只读访问需要读权限）"
elif wal_ro_blocked "$CCSWITCH_DB"; then
  res WARN 数据/CCSwitch库 "${CCSWITCH_DB} 是 WAL 模式、旁边没有 -wal 文件（通常是 CC Switch 没在运行），而 ${py} 链接的 SQLite 以只读方式打不开这样的库（macOS 自带的 python3 链接苹果的 SQLite，有这个限制）：中转站费用会回落为 \$x*（标价估算），日限额不显示" \
    "打开 CC Switch（它运行时旁文件就在）；或让 python3 指向非系统自带的 python（如 brew install python，并让它排在 PATH 前面）"
else
  # 限额口径由 statusline-tokens.py 自己答（与渲染用的是同一段代码）。与自述同一条信任边界：
  # 默认只执行仓库源码；差异副本仅在 --runtime 时运行，绝不默认执行已安装的那份。
  tokpy=$REPO/src/statusline-tokens.py
  cand=${FACTS_SRC%/*}/statusline-tokens.py
  if [ "$RUNTIME" = 1 ] && [ -f "$cand" ] && [ -r "$cand" ]; then tokpy=$cand; fi
  if [ -f "$tokpy" ] && [ -r "$tokpy" ]; then
    probe=$(py3 -I "$tokpy" --provider-state "$CCSWITCH_DB" 2>/dev/null)
  else
    probe=__missing_helper__
  fi
  case "$probe" in
    __missing_helper__)
      res SKIP 数据/CCSwitch库 "找不到可用的 statusline-tokens.py 助手（默认只运行仓库源码），无法运行探针" \
        "检查 $REPO/src/statusline-tokens.py 是否可读；或确认副本可信后加 --runtime" ;;
    '') res WARN 数据/CCSwitch库 "无法只读打开 ${CCSWITCH_DB}：中转站费用会回落为 \$x*（标价估算）" \
          "确认没有被其他进程独占，且文件确实是 SQLite 库；本工具不会写它" ;;
    *)  p_n=""; p_cnt=""; p_state=""
        IFS=$'\t' read -r p_n p_cnt p_state <<EOF
$probe
EOF
        case "$p_cnt" in
          -) res WARN 数据/CCSwitch库 "只读打开成功（代理日志 ${p_n} 行），但 providers 表/列不完整：日限额无法确定、会隐藏" \
                "与渲染侧同口径：不确定就不显示，不拿未知当 0" ;;
          1) case "$p_state" in
               ok)   res PASS 数据/CCSwitch库 "只读打开成功；代理日志 ${p_n} 行；当前供应商唯一且日限额有效" ;;
               none) res SKIP 数据/CCSwitch库 "日限额未设置（当前供应商唯一）：日限额项本来就不显示，属正常配置" ;;
               unattributed) res WARN 数据/CCSwitch库 "当前供应商缺少可归属的 ID：日限额与预测会隐藏" \
                       "在 CC Switch 里检查当前供应商 ID" ;;
               *)    res WARN 数据/CCSwitch库 "只读打开成功（代理日志 ${p_n} 行），当前供应商唯一但日限额值非法：日限额项与预测会隐藏" \
                       "在 CC Switch 里改正当前供应商的日限额，或清空它" ;;
             esac ;;
          *) res WARN 数据/CCSwitch库 "只读打开成功（代理日志 ${p_n} 行），但当前供应商为 ${p_cnt:-0} 个：日限额与预测会隐藏（未知不当 0）" \
                "在 CC Switch 里选定唯一的当前供应商" ;;
        esac ;;
  esac
fi

if [ "$relay" = 1 ]; then guess=中转站; else guess=订阅; fi
res UNKNOWN 数据/计费模式 "按配置推断为「${guess}」，但权威答案取决于运行时 stdin（有 5h / 7d 额度即订阅）"

