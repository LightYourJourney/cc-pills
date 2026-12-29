# settings.json 里的命令是否指向已安装的脚本（以及 disableAllHooks）。install.sh 与 tools/doctor.sh 共用这一份
# （此前两边各抄一份、靠测试比对结论）。只随仓库提供，不进安装副本；必须保持 bash 3.2 兼容。

settings_object() {
  [ -f "$1" ] && [ -r "$1" ] && jq -se 'length == 1 and (.[0] | type == "object")' "$1" >/dev/null 2>&1
}

# disableAllHooks 为 true 时 Claude Code 不运行自定义状态栏（官方设置表与程序内提示都写明），指得对也没用。
hooks_disabled() {  # hooks_disabled <settings.json> [jq 路径] → 0 顶层这个键是布尔 true
  [ -f "$1" ] && [ -r "$1" ] && "${2:-jq}" -e '.disableAllHooks == true' "$1" >/dev/null 2>&1
}

# 只校验本工具关心的已知字段，不用 settings 里的命令或 shell 解释 JSON。
# Keep these string literals lexically ASCII: macOS Bash 3.2 sources this file before
# points_to can switch LC_ALL to C. In EUC-JP/GB2312 a raw UTF-8 message can consume
# its closing quote. Octal literals preserve the emitted UTF-8 diagnostics.
# Claude Code: https://code.claude.com/docs/en/settings-reference#statusline
read_settings_command() {  # <settings.json> <键> [jq 路径] → SL_CMD / SL_ERR
  local result
  SL_CMD=""; SL_ERR=""
  [ -f "$1" ] && [ -r "$1" ] || return 1
  result=$("${3:-jq}" -r --arg k "$2" '
    if (has($k) | not) then "missing"
    else .[$k] |
      if type != "object" then "object"
      elif .type != "command" then "type"
      elif (.command | type) != "string" then "command"
      elif (.command | test("^[[:space:]]*$")) or (.command | index("\u0000") != null) then "empty"
      elif $k == "statusLine" and has("padding") and (.padding | type) != "number" then "padding"
      elif $k == "statusLine" and has("refreshInterval") and
           (.refreshInterval | type != "number" or . < 1) then "refresh"
      elif $k == "statusLine" and has("hideVimModeIndicator") and
           (.hideVimModeIndicator | type) != "boolean" then "vim"
      else "ok\n" + .command end
    end' "$1" 2>/dev/null) || { SL_ERR=$'\346\227\240\346\263\225\350\257\273\345\217\226\351\205\215\347\275\256\351\224\256'; return 2; }
  case $result in
    missing) return 1 ;;
    ok$'\n'*) SL_CMD=${result#*$'\n'}; return 0 ;;
    object) SL_ERR=$'\351\234\200\350\246\201 JSON \345\257\271\350\261\241' ;;
    type) SL_ERR=$'type \345\277\205\351\241\273\344\270\272 "command"' ;;
    command) SL_ERR=$'command \344\270\215\346\230\257\345\255\227\347\254\246\344\270\262' ;;
    empty) SL_ERR=$'command \344\270\215\350\203\275\344\270\272\347\251\272\346\210\226\345\214\205\345\220\253 NUL' ;;
    padding) SL_ERR=$'padding \345\277\205\351\241\273\346\230\257\346\225\260\345\255\227' ;;
    refresh) SL_ERR=$'refreshInterval \345\277\205\351\241\273\346\230\257\344\270\215\345\260\217\344\272\216 1 \347\232\204\346\225\260\345\255\227' ;;
    vim) SL_ERR=$'hideVimModeIndicator \345\277\205\351\241\273\346\230\257\345\270\203\345\260\224\345\200\274' ;;
    *) SL_ERR=$'\346\227\240\346\263\225\350\257\273\345\217\226\351\205\215\347\275\256\351\224\256' ;;
  esac
  return 2
}

# 调用方式由 points_to 静态识别。bash <脚本> 需要读权限，不需要执行位；
# 直接运行（也包括一层 -c 里的直接运行）则还需要执行位。不是普通文件由调用方报告。
script_access() {  # <安装副本> → SCRIPT_ACCESS / SCRIPT_MODE
  SCRIPT_ACCESS=""; SCRIPT_MODE=""
  [ -f "$1" ] || return 0
  if [ ! -r "$1" ]; then
    SCRIPT_ACCESS=$'\350\204\232\346\234\254\345\255\230\345\234\250\344\275\206\344\270\215\345\217\257\350\257\273\357\274\210\346\235\203\351\231\220\357\274\211'; SCRIPT_MODE=u+r
  elif [ "${PT_DIRECT:-0}" = 1 ] && [ ! -x "$1" ]; then
    SCRIPT_ACCESS=$'\347\233\264\346\216\245\350\260\203\347\224\250\344\275\206\350\204\232\346\234\254\344\270\215\345\217\257\346\211\247\350\241\214\357\274\210\346\235\203\351\231\220\357\274\211'; SCRIPT_MODE=u+x
  fi
}

# 剥掉「文件名后紧跟单词字符或 /」的出现（statusline-command.sh.bak / .tmp / 同名目录
# 指向的都是另一个路径），剩下的才是真的引用；全都被后缀黏住时结果不含文件名。→ 全局 CLEAN。
# 逐次剥离而不是一次 case：同一条命令里可能既有 .bak 又有真引用。
# 每次只在 512 字符的小窗里找（12-10）：/bin/bash 3.2 的 ${rest%%"$2"*} 每试一个位置都要量一遍
# 剩余串，文件名在 20k 字符命令的尾部时是 O(n²)（CPU 1.4 s，在头部只要 0.09 s）。窗尾留下
# 文件名那么长的一段接到下一窗，跨窗的文件名照样找得到。
strip_dirty() {
  local s=$1 out="" buf="" rest i=0 n=${#1} k=${#2}
  while :; do
    if [ "$i" -lt "$n" ]; then buf=$buf${s:i:512}; i=$((i + 512)); fi
    while case "$buf" in *"$2"*) true ;; *) false ;; esac; do
      rest=${buf#*"$2"}
      # 文件名贴着窗尾：它后面那个字符还没读进来，先补下一窗再判
      if [ -z "$rest" ] && [ "$i" -lt "$n" ]; then break; fi
      out=$out${buf:0:${#buf}-${#rest}-k}
      case "$rest" in
        [A-Za-z0-9_./-]*) ;;     # 脏：不把文件名放进结果，后缀留给下一轮
        *) out=$out$2 ;;         # 干净
      esac
      buf=$rest
    done
    [ "$i" -ge "$n" ] && break
    if [ "${#buf}" -gt "$k" ]; then
      out=$out${buf:0:${#buf}-k}; buf=${buf:${#buf}-k}
    fi
  done
  CLEAN=$out$buf
}

# 路径片段左边界校验：须在开头或紧跟空白 / 引号 / 赋值 / 命令分隔符，不能接在别的目录后
# （避免 /tmp/backup/Users/leo/.claude/statusline-command.sh 被误判为指向已安装副本）。
# 第三参数说明路径里的 $ / ~ 在引号中是否会展开，据此收紧左边界：
#   nosq：单引号里的 $ 不展开，左边界不认单引号（双引号里 $ 照常展开，仍认）；
#   noq ：双引号里的 ~ 同样不展开（bash "~/.claude/x" 实测报 No such file），单双引号都不认。
# 字面绝对路径在哪种引号里都合法，调用方对它仍用两参数形式。
# 一次 case 判完，不逐处截取（12-10，原因同 strip_dirty）：片段在开头、紧跟在边界字符后面、
# 或紧接着上一处片段，三种情况与原先逐处扫描的结论相同。
has_path_tok() {
  case "$1" in *"$2"*) ;; *) return 1 ;; esac
  case "${3:-}" in
    noq)  case "$1" in "$2"*|*[[:space:]\=\;\|\&\(]"$2"*|*"$2$2"*) return 0 ;; esac ;;
    nosq) case "$1" in "$2"*|*[[:space:]\"\=\;\|\&\(]"$2"*|*"$2$2"*) return 0 ;; esac ;;
    *)    case "$1" in "$2"*|*[[:space:]\"\'\=\;\|\&\(]"$2"*|*"$2$2"*) return 0 ;; esac ;;
  esac
  return 1
}

# 命令里以 /<脚本名> 结尾的路径词逐个与目标文件比同一个 inode（~/.claude 是符号链接时前缀对不上）。
# 按 shell 的写法切词：引号段整段算一个词（路径里可以有空格 / 单引号），引号外按空白切，反斜杠
# 转义的空格去掉反斜杠——bash "…/real dot/…"、bash '…'、bash …/real\ dot/… 是同一个路径，
# 按空白与引号硬切会漏（11-30 断言锁住的就是这种漏报）。纯内建（不 fork）。
# 按片段跳读：普通字符用 ${rest%%[[:space:]\"\'\\]*} 一次截走整段，只在空白 / 引号 / 反斜杠处
# 逐个处理；不逐字符拼接。每次只取 512 字符的小窗，避免每收缩一次就复制整个剩余串——20k 字符
# 的命令上那是 O(n²)，/bin/bash 3.2 + UTF-8 下单次要十几秒（doctor 会被拖到一分钟）。
ef_word_match() {  # ef_word_match <命令> <目标文件> <脚本名> → 0 是同一个文件
  local s=$1 target=$2 name=$3 word="" ch q pre nx rest="" buf inq="" qesc=0 esc=0 i=0 n
  n=${#s}
  local last_slash=$n
  # 匹配到最后一个 /。bash 3.2 的 ${s%/*} 在很长的尾部上会逐字节试匹配。
  if [ "$n" -gt 512 ] && [[ $s =~ ^(.*)/ ]]; then
    last_slash=${#BASH_REMATCH[1]}
  fi
  while :; do
    if [ -z "$rest" ]; then                      # 补下一窗；引号 / 反斜杠可跨窗
      [ "$i" -ge "$n" ] && break
      # 剩余字符里没有 /，只有已经开始的绝对路径还可能命中。
      if [ "$i" -gt "$last_slash" ] && [[ $word != /* ]]; then return 1; fi
      buf=${s:i:512}; i=$((i + 512)); rest=$buf
      if [ "$qesc" = 1 ]; then                   # 双引号内上一窗末尾的反斜杠
        qesc=0
        nx=${rest:0:1}
        case $nx in [\"\\\$\`]) ;; *) word=$word\\ ;; esac
        word=$word$nx; rest=${rest:1}
        continue
      fi
      if [ "$esc" = 1 ]; then                    # 上一窗末尾的反斜杠：转义的是这一窗的头一个字符
        esc=0
        [ -n "$rest" ] && { word=$word${rest:0:1}; rest=${rest:1}; }
        continue
      fi
    fi
    if [ -n "$inq" ]; then                       # 引号段内部（可跨窗）；双引号里 \" 不结束引号（12-11）
      if [ "$inq" = "'" ]; then pre=${rest%%"'"*}; else pre=${rest%%[\"\\]*}; fi
      word=$word$pre; rest=${rest#"$pre"}
      [ -z "$rest" ] && continue
      ch=${rest:0:1}; rest=${rest#?}
      if [ "$ch" = "$inq" ]; then
        inq=""
      elif [ -n "$rest" ]; then                  # 双引号里的反斜杠只转义 " \ $ `，别的原样留着
        nx=${rest:0:1}
        case $nx in [\"\\\$\`]) ;; *) word=$word\\ ;; esac
        word=$word$nx; rest=${rest#?}
      else
        qesc=1
      fi
      continue
    fi
    pre=${rest%%[[:space:]\"\'\\]*}              # 一整段普通字符，一次吃掉
    if [ -n "$pre" ]; then
      word=$word$pre; rest=${rest#"$pre"}; continue
    fi
    ch=${rest:0:1}
    case $ch in
      \'|\") inq=$ch; rest=${rest#?} ;;
      \\)
        rest=${rest#?}
        if [ -n "$rest" ]; then word=$word${rest:0:1}; rest=${rest#?}; else esc=1; rest=""; fi ;;
      [[:space:]])
        case $word in /*/"$name") [ "$word" -ef "$target" ] && return 0 ;; esac
        word=""; rest=${rest#?} ;;
      *) word=$word$ch; rest=${rest#?} ;;        # 普通字符上面已整段吃掉，这里到不了
    esac
  done
  case $word in /*/"$name") [ "$word" -ef "$target" ] && return 0 ;; esac
  return 1
}

# 匹配用的归一化副本：shell 里 "$HOME"/.claude/x 与 "$HOME/.claude/x" 是同一个路径，`//` 与 `/./`
# 也是；不折叠的话这些完全正常的写法会被判成「路径不明」。只去掉紧贴在 `/` 前面的引号（路径段
# 中间的引号对），引号后面隔着空格的是另一个词，不动它，也就不会被拼成路径。
norm_path_cmd() {  # norm_path_cmd <command> → 全局 NORM
  local c=$1 prev="" out w carry i n
  # 按 512 字符的小窗做替换（12-10）：/bin/bash 3.2 的 ${c//模式/替换} 在串里有大量引号、又有一处命中时
  # 是平方级（4000 个 'a b' 词后接 -c '…'：单这一步就要十几秒，没有命中时反而很快）。窗尾连续的
  # 引号 / 点斜杠最多留 2 个字符给下一窗（carry 不设上限时，窗尾的长串会逐窗累积成平方级），
  # 跨窗的 "/ 、// 、/./ 照样折得掉。
  n=${#c}; out=""; carry=""; i=0
  while [ "$i" -lt "$n" ]; do
    w=$carry${c:i:512}; i=$((i + 512)); carry=""
    if [ "$i" -lt "$n" ]; then
      carry=${w##*[!\"\']}                       # 窗尾连续的引号：只有最后两个会参与匹配（"/ 与 '/ 各一遍）
      [ "${#carry}" -gt 2 ] && carry=${carry:${#carry}-2}
      w=${w:0:${#w}-${#carry}}
    fi
    w=${w//\"\//\/}; w=${w//\'\//\/}
    out=$out$w
  done
  c=$out
  while [ "$c" != "$prev" ]; do
    prev=$c
    n=${#c}; out=""; carry=""; i=0
    while [ "$i" -lt "$n" ]; do
      w=$carry${c:i:512}; i=$((i + 512)); carry=""
      w=${w//\/\//\/}; w=${w//\/.\//\/}
      if [ "$i" -lt "$n" ]; then
        carry=${w##*[!/.]}                         # 替换完再留：跨窗的匹配（// 与 /./）最多差窗尾两个字符，
        [ "${#carry}" -gt 2 ] && carry=${carry:${#carry}-2}   # 留下的部分与下一窗一起重新替换（外层循环迭代到不动点）
        w=${w:0:${#w}-${#carry}}
      fi
      out=$out$w
    done
    c=$out
  done
  NORM=$c
}

# sh|bash|zsh|dash 的 -c '…' 把单引号里的内容当成一条新命令执行：命令能跑，内层的 $HOME / ~
# 由这层 shell 展开。settings 写 bash -c '$HOME/.claude/…' 时，按单引号里不展开的规则会判成
# 「路径不明」（doctor 报 FAIL）；这里取出 -c 后紧跟的那一个引号参数 → 全局 CCMD，交给
# points_to 当另一条命令再判。shell 按 basename 认（/bin/bash、/usr/local/bin/zsh），env 后面
# （可跟 VAR=值 赋值词）的 shell 也认；合并短选项含 c 且每个字母都在该 shell 的放行集里才算（见下面
# 12-11 一节），-o / +o / -O / +O 后面那个词是参数要跳过。只展开一层（递归时带
# 第 4 个参数，内层再遇到 -c 不展开）。和 ef_word_match 一样按片段跳读、512 字符小窗。
# 12-10 用户裁定（改写 12-01「-c 只认单引号」），每种都用 /bin/sh -c 实跑确认过：
#   - 双引号参数也认（见 dash_c_arg）；
#   - 以 o / O 结尾的合并短选项（-eo pipefail、-euo pipefail、-co pipefail）同样吃掉下一个词；
#   - -c -- '…'：-- 只是结束选项，命令串是它后面那个词；没有 -c 就遇到 --（bash -- -c '…'）
#     则后面是脚本路径，-c 不再是选项；
#   - bash --rcfile 文件 / --init-file 文件：下一个词是它的参数。只有 bash 认，且长选项必须排在
#     短选项之前（bash -e --rcfile F -c '…' 实测报 invalid option），别的情况按不成立处理；
#     --rcfile=文件 这种写法 bash 不认。
# 12-11 终审返工，同样逐种用真实 bash 3.2 / 5、zsh、sh、dash 实测：
#   - 合并短选项逐字符判，按 shell 种类各有放行集（`$sh -X -c 脚本` 逐个字母实跑能执行到脚本的）：
#     bash a b e f h i k l m p s t u v x B C E H P T；zsh a d e f g h i k l m p s t u v w x y、
#     B–Z 中除 A 外的大写、0–9（zsh 的 -b 结束选项，后面的 -c 成了脚本名）；dash a b e f i l m s u v x
#     C E I V（没有 -t）；sh 先看本机 sh 实际是谁（见 pt_sh_flavor）：是 bash 或 dash 就按那个 shell 判，
#     认不出才取两者共有的 a b e f i l m s u v x C E（12-11 用户裁定「按实测精确化」）。
#     含 n（不执行）、r（受限）等的簇、单横线的长选项（-norc / -restricted）都不算；
#     o 只能在簇末尾并吃掉下一个词，O 同理但只有 bash 认（zsh 的 -O 是普通选项，dash 没有 -O）；
#   - -o / +o 的选项名按 shell 实测判（见 pt_optname_ok）：bash 与 dash 各认自己的名字表，-o noexec 不执行；
#     zsh 名字不分大小写、忽略下划线、可带 no 前缀取反，只有「exec 关掉」与「restricted 打开」不执行；
#     -O / +O 的 shopt 名要是 bash 3.2 与 5 都有的（写错名字 bash 报错退出、不执行）；
#   - 单独的 - 与 -- 一样结束选项；
#   - 长选项（--norc --noprofile --posix --login --noediting --verbose --rcfile --init-file，bash 也认单横线写法
#     -norc -c）只在所有短选项之前才算，只有 bash 认（zsh 只认 --login），sh / dash 一律不认；
#   - 双引号里的 \" 不结束引号；-c 的参数词判不了时这个 shell 的 -c 就此结束；
#   - 一律按字节处理（points_to 里 local LC_ALL=C），非 UTF-8 的多字节 locale 下不丢 -c 内层，
#     case $ch 有兜底分支，SJIS 里以 0x5c 结尾的字符不再让循环原地打转；
#   - 引号段的内容先攒进 qb（最多一窗），引号结束或换窗时才并进 word / sqinner，大量 \" 转义
#     不再让耗时随段长平方增长；
#   - 没闭合的引号（单引号也一样）不算可判的 -c 参数：命令本身是语法错误，跑不起来（12-11 用户裁定，
#     此前单引号没闭合也算指向）。
dash_c_inner() {  # dash_c_inner <命令> → 0 找到并写入 CCMD
  local s=$1 word="" sqinner="" single=0 ncm=0 in_unq=0 shell=0 dashc=0 ch pre rest=""
  local inq="" qfirst=0 qesc=0 esc=0 i=0 n envok=0 skip=0 skipo=0 optend=0 longok=0 kind="" body hasc ok
  local qb="" allow flav osign=- dbin="" offset=0 start=0 end=0 prefix=1 read_stdin=0 path_bad=0 envchg=0
  # 给出脚本名时同时识别直接调用。追加空格让最后一个词也经过相同的判断。
  if [ -n "${2:-}" ]; then s="$s "; PT_PATH=""; fi
  n=${#s}
  while :; do
    if [ -z "$rest" ]; then                      # 补下一窗；引号 / 反斜杠可跨窗
      if [ -n "$qb" ]; then                      # 引号段这一窗攒下的内容并进词
        word=$word$qb; [ "$qfirst" = 1 ] && sqinner=$sqinner$qb; qb=""
      fi
      [ "$i" -ge "$n" ] && break
      rest=${s:i:512}; offset=$((i + ${#rest})); i=$((i + 512))
      if [ "$qesc" = 1 ]; then                   # 双引号内上一窗末尾的反斜杠：连着的字符原样记下
        qesc=0
        word=$word${rest:0:1}
        [ "$qfirst" = 1 ] && sqinner=$sqinner${rest:0:1}
        rest=${rest:1}
        continue
      fi
      if [ "$esc" = 1 ]; then                    # 上一窗末尾的反斜杠
        esc=0
        [ -n "$rest" ] && { word=$word${rest:0:1}; rest=${rest:1}; }
        continue
      fi
    fi
    if [ -n "$inq" ]; then                       # 引号段内部（可跨窗）
      if [ "$inq" = "'" ]; then pre=${rest%%"'"*}; else pre=${rest%%[\"\\]*}; fi
      qb=$qb$pre                                 # 攒在 qb（不超过一窗），见上面 12-11 一节
      rest=${rest#"$pre"}
      [ -z "$rest" ] && continue
      ch=${rest:0:1}; rest=${rest#?}
      if [ "$ch" = "$inq" ]; then
        inq=""
        word=$word$qb; [ "$qfirst" = 1 ] && sqinner=$sqinner$qb; qb=""
      else                                       # 双引号里的反斜杠：它与后一个字符一起原样记下，
        qb=$qb$ch                                # 后一个字符（\"）不结束引号（12-11）
        if [ -n "$rest" ]; then
          qb=$qb${rest:0:1}
          rest=${rest#?}
        else
          qesc=1
        fi
      fi
      continue
    fi
    pre=${rest%%[[:space:]\"\'\\]*}              # 一整段普通字符，一次吃掉
    if [ -n "$pre" ]; then
      if [ "$in_unq" = 0 ]; then in_unq=1; ncm=$((ncm + 1)); single=0; fi
      word=$word$pre; rest=${rest#"$pre"}; continue
    fi
    ch=${rest:0:1}
    case $ch in
      \'|\")                                          # 引号段：整段算一个词，第一段另记下内容（single=1 单 / 2 双）
        in_unq=0; ncm=$((ncm + 1)); qfirst=0
        [ "$ncm" -gt 1 ] && single=0
        if [ "$ncm" -eq 1 ]; then
          qfirst=1; single=2
          [ "$ch" = "'" ] && single=1
        fi
        inq=$ch; rest=${rest#?} ;;
      \\)                                             # 反斜杠转义：下一个字符进同一个词
        in_unq=0; ncm=$((ncm + 1)); single=0
        rest=${rest#?}
        if [ -n "$rest" ]; then word=$word${rest:0:1}; rest=${rest#?}; else esc=1; rest=""; fi ;;
      [[:space:]])                                    # 词边界：结算上一个词
        if [ "$prefix" = 1 ] && [ "$shell" = 0 ] && [ "$ncm" -gt 0 ]; then
          case $word in CLAUDE_CONFIG_DIR=*|CLAUDE_CONFIG_DIR+=*|HOME=*|HOME+=*) envchg=1 ;; esac
        fi
        if [ -n "${2:-}" ]; then
          end=$((offset - ${#rest}))
          if [ "$ncm" -gt 0 ] && [ "$skip" = 0 ] && [ "$dashc" = 0 ]; then
            # 只看命令或解释器的脚本参数。其它程序的参数、注释及赋值内容都不能证明调用。
            if [ "$prefix" = 0 ] && [ "$shell" = 0 ]; then return 1; fi
            case $word in
              /*/"$2"|'$'*/"$2"|'~'/"$2"|'~'/*/"$2")
                [ "$read_stdin" = 0 ] || return 1  # bash -s 从 stdin 读命令，路径只是参数
                [ "$path_bad" = 0 ] || return 1    # bash -t / -k 等：-c 照常、跑脚本路径时会坏
                # 解释器直接跑脚本路径：脚本是 bash 写的，只有 bash / zsh 跑得了（dash 语法错误；认不出的 sh 不猜）
                [ "$prefix" = 1 ] || [ "$flav" = bash ] || [ "$flav" = zsh ] || return 1
                PT_PATH=${s:start:end-start}; PT_DIRECT=$prefix
                return 0 ;;
              env|*/env|exec|command) [ "$prefix" = 1 ] || return 1 ;;
              sh|bash|zsh|dash|*/sh|*/bash|*/zsh|*/dash) [ "$prefix" = 1 ] || return 1; prefix=0 ;;
              --|-) [ "$shell" = 1 ] && [ "$optend" = 0 ] || return 1 ;;
              [-+]*) [ "$shell" = 1 ] && [ "$optend" = 0 ] || return 1 ;;
              *) [ "$prefix" = 1 ] && [[ $word =~ ^[a-zA-Z_][a-zA-Z_0-9]*= ]] || return 1
                 # X=$(echo bash 路径 )：命令替换被空白切开，X=$(echo 不是完整赋值
                 pt_unbalanced "$word" && return 1
                 # env X=$(date) bash 路径：这里是普通参数词，没加引号的命令替换会按空白切开。引号此时已剥掉，一并判不明
                 if [ "$envok" = 1 ]; then case $word in *'$('*|*'`'*) return 1 ;; esac; fi ;;
            esac
          fi
          start=$((end + 1))
        fi
        if [ "$ncm" -gt 0 ]; then
          if [ "$skip" = 1 ]; then
            skip=0                                # -o / -O / --rcfile 后面的参数词：跳过
            if [ "$skipo" = 1 ]; then             # -o / +o 的选项名按实测放行（见上面 12-11 一节）
              if pt_optname_ok "$flav" "$osign" "$word" "$dbin"; then
                pt_optname_breaks_path "$flav" "$osign" "$word" && path_bad=1
              else shell=0; dashc=0; fi
            elif [ "$skipo" = 2 ]; then           # bash 的 -O / +O：shopt 名
              case $word in
                cdable_vars|cdspell|checkhash|checkwinsize|cmdhist|compat31|dotglob|execfail|expand_aliases|\
                extdebug|extglob|extquote|failglob|force_fignore|gnu_errfmt|histappend|histreedit|histverify|\
                hostcomplete|huponexit|interactive_comments|lithist|login_shell|mailwarn|no_empty_cmd_completion|\
                nocaseglob|nocasematch|nullglob|progcomp|promptvars|restricted_shell|shift_verbose|sourcepath|xpg_echo) ;;
                *) shell=0; dashc=0 ;;
              esac
            fi
            skipo=0
          elif [ "$shell" = 1 ] && [ "$dashc" = 1 ] && dash_c_arg "$single" "$sqinner"; then
            pt_env_changed "$envchg" "$sqinner" && return 1
            CCMD=$sqinner; return 0
          elif [ "$shell" = 1 ] && [ "$dashc" = 1 ] && [ "$optend" = 0 ] && [ "$single" = 0 ] && [ "$word" = -- ]; then
            optend=1                              # -c -- '…'：命令串是下一个词
          elif [ "$shell" = 1 ] && [ "$dashc" = 1 ]; then
            # -c 后面紧跟的那个词不是可判的引号参数（如 bash -c --norc '…' 里的 --norc，或含反斜杠
            # 的双引号段）：这个 shell 的 -c 到此为止，后面的词不再算它的参数
            shell=0; dashc=0; envok=0; optend=0
          else
            case $word in
              env|*/env) shell=0; dashc=0; envok=1 ;;        # env 后面（可跟赋值词）是 shell
              --|-|+) optend=1; dashc=0 ;;                    # 后面只认脚本路径
              --rcfile|--init-file)                            # bash 的长选项带一个参数词
                if [ "$shell" = 1 ] && [ "$kind" = bash ] && [ "$longok" = 1 ]; then skip=1; else shell=0; dashc=0; fi ;;
              --norc|--noprofile|--posix|--login|--noediting|--verbose|-norc|-noprofile|-posix|-login|-noediting|-verbose)
                # bash 的长选项（单横线写法 -norc -c 同样认）只能排在所有短选项之前（bash -e --norc -c
                # 报 invalid option）；zsh 只认 --login（短选项后面也行）；别的 shell 不认（实测）
                if [ "$shell" = 1 ] && { { [ "$kind" = bash ] && [ "$longok" = 1 ]; } || { [ "$kind" = zsh ] && [ "$word" = --login ]; }; }; then
                  :
                else shell=0; dashc=0; fi ;;
              --*) shell=0; dashc=0 ;;                         # 别的长选项（--rcfile=F、--version、--restricted…）不猜
              [-+]*)
                longok=0                                       # 出现过短选项：不再认长选项
                if [ "$shell" = 1 ]; then
                  # 合并短选项逐字符按实测判：只有会真的执行命令的字母放行（n 不执行、r 受限、
                  # 单横线长选项 -norc / -restricted 里必有这类字母），放行集按 shell 种类分（见上面
                  # 12-11 一节）；o / O 只能在末尾并带走下一个词，O 只有 bash 带参数
                  body=${word#?}; ok=1; skip=0; skipo=0; osign=${word%"$body"}
                  case $word in -*s*) read_stdin=1 ;; esac
                  if [ "$osign" = - ]; then            # 跑脚本路径时会坏、-c 照常的短选项（+ 号形式都正常）
                    case $flav in
                      bash) case $word in *[tk]*) path_bad=1 ;; esac ;;
                      zsh) case $word in *t*) path_bad=1 ;; esac ;;
                    esac
                  fi
                  case $flav in
                    bash) allow=abefhiklmpstuvxBCEHPTc ;;
                    zsh) allow=adefghiklmpstuvwxyBCDEFGHIJKLMNOPQRSTUVWXYZ0123456789c ;;
                    dash) allow=abefilmsuvxCEIVc
                          case $word in *p*) pt_dash_probe "$dbin" p && allow=${allow}p ;; esac ;;
                    *) allow=abefilmsuvxCEc ;;
                  esac
                  case $body in
                    *o) body=${body%o}; skip=1; skipo=1 ;;
                    *O) if [ "$flav" = bash ]; then body=${body%O}; skip=1; skipo=2; fi ;;
                  esac
                  case $body in *[!$allow]*) ok=0 ;; esac
                  if [ "$ok" = 1 ]; then
                    hasc=0; case $body in *c*) hasc=1 ;; esac
                    dashc=$hasc
                  else shell=0; dashc=0; skip=0; skipo=0; fi
                fi ;;
              *=*) [ "$envok" = 1 ] || { shell=0; dashc=0; } ;;
              sh|bash|zsh|dash|*/sh|*/bash|*/zsh|*/dash)
                shell=1; dashc=0; envok=0; longok=0; optend=0; path_bad=0   # 裸名或 /bin/bash 这类路径
                case $word in
                  bash|*/bash) kind=bash; longok=1 ;;
                  zsh|*/zsh) kind=zsh; longok=1 ;;
                  dash|*/dash) kind=dash ;;
                  *) kind='sh' ;;
                esac
                flav=$kind                                       # 短选项与选项名按哪个 shell 判
                dbin=$word
                if [ "$kind" = sh ]; then pt_sh_flavor "$word"; flav=$SHF; dbin=$SHB; fi ;;
              *) shell=0; dashc=0; envok=0 ;;                  # 非选项词：-c 不再是这个 shell 的参数
            esac
          fi
        fi
        word=""; sqinner=""; single=0; ncm=0; in_unq=0; rest=${rest#?} ;;
      *)                                                  # 多字节字符等：当普通字符吃掉，保证每轮都前进
        if [ "$in_unq" = 0 ]; then in_unq=1; ncm=$((ncm + 1)); single=0; fi
        word=$word$ch; rest=${rest#?} ;;
    esac
  done
  # 引号参数要求引号已闭合：没闭合的命令本身是语法错误（12-11 用户裁定，单引号也一样）
  [ "$ncm" -gt 0 ] && [ "$skip" = 0 ] && [ "$shell" = 1 ] && [ "$dashc" = 1 ] && \
    dash_c_arg "$single" "$sqinner" && [ -z "$inq" ] && ! pt_env_changed "$envchg" "$sqinner" && \
    { CCMD=$sqinner; return 0; }
  return 1
}

# sh 实际是哪个 shell（12-11 用户裁定「按实测精确化」）：macOS 的 /bin/sh 按 /private/var/select/sh
# 转给 bash / dash / zsh；Linux 上 /bin/sh 通常是指向 dash 或 bash 的符号链接。只看链接，不起进程。
# 认出 bash 或 dash 就写 SHF，否则 SHF 为空（调用方取 bash 与 dash 的交集）。
pt_sh_flavor() {  # pt_sh_flavor <sh 词> → 全局 SHF=bash|dash|空，SHB=顺着链接找到的那个文件
  local t=$1 l i=0
  SHF=""; SHB=""
  case $t in */*) ;; *) t=$(command -v sh 2>/dev/null) || return 0 ;; esac
  [ "$t" = /bin/sh ] && [ -L /private/var/select/sh ] && t=$(readlink /private/var/select/sh)
  while [ -L "$t" ] && [ "$i" -lt 16 ]; do
    l=$(readlink "$t") || return 0
    case $l in /*) t=$l ;; *) t=${t%/*}/$l ;; esac
    i=$((i + 1))
  done
  case ${t##*/} in bash) SHF=bash ;; dash) SHF=dash ;; esac
  SHB=$t
  return 0
}

# dash 各版本认的选项不一样，查不了一张表（12-11 CI 实测）：Ubuntu 26.04 的 dash 0.5.12-12 认
# -o pipefail（Debian 从 0.5.12-7 起打了上游补丁），24.04 的 0.5.12-6 不认；-p / -o privileged
# Linux 上的 dash 认、macOS 自带的不认。这几项就拿本机那个 dash 实跑 `dash 选项 -c :` 定
# （: 什么都不做），按「文件 + 选项」缓存，一次诊断每项最多起一个进程。
PT_DP_KEYS=""
pt_dash_probe() {  # pt_dash_probe <dash 路径或名字> <p|pipefail|privileged> → 0 这个 dash 认
  local candidate=$1 b r
  case $candidate in */*) ;; dash) candidate=$(type -P dash) || return 1 ;; *) return 1 ;; esac
  # settings 里的路径仅用于比对。只通过固定位置运行本机 dash，未知实现不猜版本。
  for b in /bin/dash /usr/bin/dash /opt/homebrew/bin/dash /usr/local/bin/dash; do
    if [ -x "$b" ] && [ "$candidate" -ef "$b" ]; then break; fi
    b=""
  done
  [ -n "$b" ] || return 1
  case $PT_DP_KEYS in
    *"|1 $2 $b|"*) return 0 ;;
    *"|0 $2 $b|"*) return 1 ;;
  esac
  case $2 in
    p) "$b" -p -c : </dev/null >/dev/null 2>&1 ;;
    pipefail|privileged) "$b" -o "$2" -c : </dev/null >/dev/null 2>&1 ;;
    *) false ;;
  esac
  r=$?
  if [ "$r" = 0 ]; then PT_DP_KEYS="$PT_DP_KEYS|1 $2 $b|"; else PT_DP_KEYS="$PT_DP_KEYS|0 $2 $b|"; fi
  return "$r"
}

# zsh 5.9 的全部选项名（print -l ${(k)options}，小写、无下划线）
PT_ZSH_OPTS=" aliases aliasfuncdef allexport alwayslastprompt alwaystoend appendcreate appendhistory autocd
 autocontinue autolist automenu autonamedirs autoparamkeys autoparamslash autopushd autoremoveslash autoresume
 badpattern banghist bareglobqual bashautolist bashrematch beep bgnice braceccl braceexpand bsdecho caseglob
 casematch casepaths cbases cdablevars cdsilent chasedots chaselinks checkjobs checkrunningjobs clobber
 clobberempty combiningchars completealiases completeinword continueonerror correct correctall cprecedences
 cshjunkiehistory cshjunkieloops cshjunkiequotes cshnullcmd cshnullglob debugbeforecmd dotglob dvorak emacs
 equals errexit errreturn evallineno exec extendedglob extendedhistory flowcontrol forcefloat functionargzero
 glob globalexport globalrcs globassign globcomplete globdots globstarshort globsubst hashall hashcmds hashdirs
 hashexecutablesonly hashlistall histallowclobber histappend histbeep histexpand histexpiredupsfirst
 histfcntllock histfindnodups histignorealldups histignoredups histignorespace histlexwords histnofunctions
 histnostore histreduceblanks histsavebycopy histsavenodups histsubstpattern histverify hup ignorebraces
 ignoreclosebraces ignoreeof incappendhistory incappendhistorytime interactive interactivecomments ksharrays
 kshautoload kshglob kshoptionprint kshtypeset kshzerosubscript listambiguous listbeep listpacked listrowsfirst
 listtypes localloops localoptions localpatterns localtraps log login longlistjobs magicequalsubst mailwarn
 mailwarning markdirs menucomplete monitor multibyte multifuncdef multios nomatch notify nullglob
 numericglobsort octalzeroes onecmd overstrike pathdirs pathscript physical pipefail posixaliases posixargzero
 posixbuiltins posixcd posixidentifiers posixjobs posixstrings posixtraps printeightbit printexitvalue
 privileged promptbang promptcr promptpercent promptsp promptsubst promptvars pushdignoredups pushdminus
 pushdsilent pushdtohome rcexpandparam rcquotes rcs recexact rematchpcre restricted rmstarsilent rmstarwait
 sharehistory shfileexpansion shglob shinstdin shnullcmd shoptionletters shortloops shortrepeat shwordsplit
 singlecommand singlelinezle sourcetrace stdin sunkeyboardhack trackall transientrprompt trapsasync
 typesetsilent typesettounset unset verbose vi warncreateglobal warnnestedvar xtrace zle "

# -o / +o 的选项名：这个 shell 认得、且设上之后命令照常执行才返回 0（逐个用真实 shell 实跑确认，12-11）。
# 认不得的名字 shell 报错退出；-o noexec（zsh 里是 exec 关掉）不执行；zsh 的 restricted 打开后不能执行带 / 的命令。
pt_optname_ok() {  # pt_optname_ok <bash|zsh|dash|空> <-|+> <名字> [dash 路径]
  local n on=1
  case $1 in
    bash) case $3 in
            allexport|braceexpand|emacs|errexit|errtrace|functrace|hashall|histexpand|history|ignoreeof|\
            interactive-comments|keyword|monitor|noclobber|noglob|nolog|notify|nounset|onecmd|physical|\
            pipefail|posix|privileged|verbose|vi|xtrace) return 0 ;;
          esac ;;
    dash) case $3 in
            allexport|debug|emacs|errexit|ignoreeof|interactive|monitor|noclobber|noglob|nolog|notify|nounset|\
            stdin|verbose|vi|xtrace) return 0 ;;
            pipefail|privileged) pt_dash_probe "$4" "$3"; return ;;   # 看版本，见 pt_dash_probe
          esac ;;
    zsh)  # 不分大小写、忽略下划线；不在表里而以 no 开头的是取反（nonomatch = 关掉 nomatch）
          n=$(printf '%s' "$3" | tr 'A-Z' 'a-z'); n=${n//_/}
          [ "$2" = + ] && on=0
          case $PT_ZSH_OPTS in
            *[[:space:]]"$n"[[:space:]]*) ;;
            *) case $n in no?*) n=${n#no}; on=$((1 - on)) ;; *) return 1 ;; esac
               case $PT_ZSH_OPTS in *[[:space:]]"$n"[[:space:]]*) ;; *) return 1 ;; esac ;;
          esac
          [ "$n" = exec ] && [ "$on" = 0 ] && return 1
          [ "$n" = restricted ] && [ "$on" = 1 ] && return 1
          return 0 ;;
    *)    case $3 in    # sh 认不出是谁：只认 bash 与 dash 都有的
            allexport|emacs|errexit|ignoreeof|monitor|noclobber|noglob|nolog|notify|nounset|verbose|vi|xtrace) return 0 ;;
          esac ;;
  esac
  [ "$3" = noexec ] && [ "$2" = + ] && [ "$1" != "" ]       # +o noexec 只是保持执行
}

# 命令前缀赋值（含 env 后的）改了 CLAUDE_CONFIG_DIR / HOME 时，-c 内层命令里的 $ / ~ 由内层 shell
# 用新值展开，不能按当前环境判（绝对路径不受影响）。双引号的 -c "…" 其实由外层先展开，这里也一并保守判不明。
pt_env_changed() {  # pt_env_changed <envchg> <内层命令> → 0 判不明
  [ "$1" = 1 ] || return 1
  case $2 in *'$'*|*'~'*) return 0 ;; esac
  return 1
}

# 赋值词里圆括号不配对或反引号为奇数个：是被空白切开的命令替换，不是完整赋值。
# 按 512 字符的小窗数，避免 bash 3.2 在长词上的平方级替换。
pt_unbalanced() {  # pt_unbalanced <词> → 0 不配对
  case $1 in *'('*|*')'*|*'`'*) ;; *) return 1 ;; esac
  local w=$1 i=0 n=${#1} o=0 c=0 b=0 s t
  while [ "$i" -lt "$n" ]; do
    s=${w:i:512}; i=$((i + 512))
    t=${s//[!(]/}; o=$((o + ${#t}))
    t=${s//[!)]/}; c=$((c + ${#t}))
    t=${s//[!\`]/}; b=$((b + ${#t}))
  done
  [ "$o" -ne "$c" ] || [ $((b % 2)) -eq 1 ]
}

# -o / +o 的选项名里，跑脚本路径时会坏而 -c 照常的（实跑确认）：bash 的 -o onecmd / keyword，
# zsh 的 cshjunkiequotes / shinstdin / stdin / onecmd / singlecommand / forcefloat（取反后等于打开的也算）。
pt_optname_breaks_path() {  # pt_optname_breaks_path <bash|zsh|…> <-|+> <名字> → 0 会坏
  local n on=1
  case $1 in
    bash) [ "$2" = - ] && case $3 in onecmd|keyword) return 0 ;; esac ;;
    zsh)  n=$(printf '%s' "$3" | tr 'A-Z' 'a-z'); n=${n//_/}
          [ "$2" = + ] && on=0
          case $PT_ZSH_OPTS in *[[:space:]]"$n"[[:space:]]*) ;; *) n=${n#no}; on=$((1 - on)) ;; esac
          [ "$on" = 1 ] && case $n in
            cshjunkiequotes|shinstdin|stdin|onecmd|singlecommand|forcefloat) return 0 ;;
          esac ;;
  esac
  return 1
}

# -c 的参数词能不能当内层命令再判。单引号段（single=1）原样就是。双引号段（single=2）先过
# 外层 sh：其中的 $HOME / ${…} 由外层展开，~ 不展开、原样传给内层后在词首照常展开，结果与
# 单引号写法相同。含反斜杠（\" \$）、反引号、$( 的判不了，不猜（返回 1，调用方按路径不明）。
dash_c_arg() {  # dash_c_arg <single> <引号段内容> → 0 可以
  case $1 in
    1) return 0 ;;
    2) case $2 in *[\\\`]*|*'$('*) return 1 ;; esac
       return 0 ;;
  esac
  return 1
}

points_to() {  # points_to <command> <脚本名> <DEST> [no-c] → 0 明确指向 / 2 只含名字 / 1 未指向
  # 一律按字节处理（12-11）：非 UTF-8 的多字节 locale（Big5 / eucJP / SJIS）下，[[ =~ ]] 遇到非法
  # 字节序列会整个匹配失败，SJIS 里 `文\` 这类以 0x5c 结尾的字符还会让逐字符扫描不前进；shell 自己
  # 也是按字节认引号 / 空白 / 反斜杠的。[[:space:]] 在 C locale 下只认 ASCII 空白，正合 shell 的词边界。
  local LC_ALL=C
  local d hd PT_PATH="" CCMD=""
  PT_DIRECT=0
  strip_dirty "$1" "$2"
  case "$CLEAN" in *"$2"*) ;; *) return 1 ;; esac
  dash_c_inner "$1" "$2" || return 2
  if [ -z "$PT_PATH" ]; then
    [ -z "${4:-}" ] && points_to "$CCMD" "$2" "$3" no-c && return 0
    return 2
  fi
  set -- "$PT_PATH" "$2" "$3"
  norm_path_cmd "$3"; d=$NORM                                        # 目标目录同样折叠：CLAUDE_CONFIG_DIR 里带 // 时两边才对得上
  while [ "${d%/}" != "$d" ] && [ "$d" != "/" ]; do d=${d%/}; done   # 剥净全部尾斜杠
  norm_path_cmd "$1"
  CLEAN=$NORM
  has_path_tok "$CLEAN" "$d/$2" && return 0                          # 指向已安装副本
  # HOME 带尾斜杠时 d 已归一化、去掉尾斜杠，而拼前缀 / 比较用的 $HOME/.claude 还是原样：
  # 不比照归一化，~/.claude/… 与 $HOME/.claude/… 都会退回 rc=2（11-30 之前的回归）。
  norm_path_cmd "$HOME/.claude"; hd=$NORM
  while [ "${hd%/}" != "$hd" ] && [ "$hd" != "/" ]; do hd=${hd%/}; done
  # 以下几类写法含 $ / ~：单引号里不会展开，左边界不能认单引号（nosq）
  if [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then
    # 未设或为空时，裸变量会展开成根目录下的 /<脚本名>。
    has_path_tok "$CLEAN" '$CLAUDE_CONFIG_DIR/'"$2" nosq && return 0
    has_path_tok "$CLEAN" '${CLAUDE_CONFIG_DIR}/'"$2" nosq && return 0
  fi
  local prefix sep
  for sep in ':-' '-'; do
    # 没有冒号的 ${CLAUDE_CONFIG_DIR-…}（12-10）：变量已设但为空时展开成空串，跑的是 /<脚本名>，
    # 不算指向（与上面的裸变量同理）
    if [ "$sep" = - ] && [ -z "${CLAUDE_CONFIG_DIR-unset}" ]; then continue; fi
    for prefix in '$HOME/.claude' '${HOME}/.claude' "$hd"; do
      has_path_tok "$CLEAN" '${CLAUDE_CONFIG_DIR'"$sep$prefix}/$2" nosq && return 0
      # 默认值带双引号（12-10）：${CLAUDE_CONFIG_DIR:-"$HOME/.claude"}。片段同样归一化一遍——
      # 字面家目录那种写法，命令一侧「紧贴 / 的引号」已经被 norm_path_cmd 去掉了
      norm_path_cmd '${CLAUDE_CONFIG_DIR'"$sep\"$prefix\"}/$2"
      has_path_tok "$CLEAN" "$NORM" nosq && return 0
    done
    # 双引号里的 ~ 也不展开（bash "~/.claude/x" / bash "${X:-~/.claude}/x" 实测都是 No such file）：
    # 这两类写法单双引号都不认。
    has_path_tok "$CLEAN" '${CLAUDE_CONFIG_DIR'"$sep"'~/.claude}/'"$2" noq && return 0
  done
  if [ "$d" = "$hd" ]; then
    has_path_tok "$CLEAN" '$HOME/.claude/'"$2" nosq && return 0
    has_path_tok "$CLEAN" '${HOME}/.claude/'"$2" nosq && return 0
    # shellcheck disable=SC2088  # 有意匹配 settings.json 里的字面 ~/.claude/ 写法
    has_path_tok "$CLEAN" '~/.claude/'"$2" noq && return 0
  fi
  # ~/.claude 是符号链接（dotfiles 管理）时，settings 写的是解析后的真实路径：前缀对不上，
  # 但命令执行的就是 $d/$2 这一份（同一个文件）。不比同一个 inode 就会报「路径不明」——
  # doctor 报 FAIL、install.sh --check rc=1。按 shell 的写法切词（见 ef_word_match），
  # 只认 / 开头、以 /<脚本名> 结尾的路径词，逐个与 $d/$2 比；纯内建（不 fork）。
  # 用原始命令而不是 CLEAN：norm_path_cmd 会去掉紧贴 / 的引号，引号段就拼不回整词了。
  ef_word_match "$1" "$d/$2" "$2" && return 0
  return 2
}
