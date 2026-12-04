# settings.json 里的命令是否指向已安装的脚本。install.sh 与 tools/doctor.sh 共用这一份
# （此前两边各抄一份、靠测试比对结论）。只随仓库提供，不进安装副本；必须保持 bash 3.2 兼容。

settings_object() {
  [ -f "$1" ] && [ -r "$1" ] && jq -se 'length == 1 and (.[0] | type == "object")' "$1" >/dev/null 2>&1
}

# 剥掉「文件名后紧跟单词字符或 /」的出现（statusline-command.sh.bak / .tmp / 同名目录
# 指向的都是另一个路径），剩下的才是真的引用；全都被后缀黏住时结果不含文件名。→ 全局 CLEAN。
# 逐次剥离而不是一次 case：同一条命令里可能既有 .bak 又有真引用。
strip_dirty() {
  local rest=$1 out=""
  while case "$rest" in *"$2"*) true ;; *) false ;; esac; do
    out=$out${rest%%"$2"*}
    rest=${rest#*"$2"}
    case "$rest" in
      [A-Za-z0-9_./-]*) ;;     # 脏：不把文件名放进结果，后缀留给下一轮
      *) out=$out$2 ;;         # 干净
    esac
  done
  CLEAN=$out$rest
}

# 路径片段左边界校验：须在开头或紧跟空白 / 引号 / 赋值 / 命令分隔符，不能接在别的目录后
# （避免 /tmp/backup/Users/leo/.claude/statusline-command.sh 被误判为指向已安装副本）。
# 第三参数说明路径里的 $ / ~ 在引号中是否会展开，据此收紧左边界：
#   nosq：单引号里的 $ 不展开，左边界不认单引号（双引号里 $ 照常展开，仍认）；
#   noq ：双引号里的 ~ 同样不展开（bash "~/.claude/x" 实测报 No such file），单双引号都不认。
# 字面绝对路径在哪种引号里都合法，调用方对它仍用两参数形式。
has_path_tok() {
  local rest=$1 tok=$2 pre
  while case "$rest" in *"$tok"*) true ;; *) false ;; esac; do
    pre=${rest%%"$tok"*}
    case "${3:-}" in
      noq)  case "$pre" in ''|*[[:space:]\=\;\|\&\(]) return 0 ;; esac ;;
      nosq) case "$pre" in ''|*[[:space:]\"\=\;\|\&\(]) return 0 ;; esac ;;
      *)    case "$pre" in ''|*[[:space:]\"\'\=\;\|\&\(]) return 0 ;; esac ;;
    esac
    rest=${rest#*"$tok"}
  done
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
  local s=$1 target=$2 name=$3 word="" ch q pre rest="" buf inq="" esc=0 i=0 n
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
      if [ "$esc" = 1 ]; then                    # 上一窗末尾的反斜杠：转义的是这一窗的头一个字符
        esc=0
        [ -n "$rest" ] && { word=$word${rest:0:1}; rest=${rest:1}; }
        continue
      fi
      if [ -n "$inq" ]; then                     # 引号段跨窗：接着找闭合引号
        pre=${rest%%"$inq"*}
        word=$word$pre; rest=${rest#"$pre"}
        case $rest in "$inq"*) rest=${rest#?}; inq="" ;; esac
        continue
      fi
    fi
    pre=${rest%%[[:space:]\"\'\\]*}              # 一整段普通字符，一次吃掉
    if [ -n "$pre" ]; then
      word=$word$pre; rest=${rest#"$pre"}; continue
    fi
    ch=${rest:0:1}
    case $ch in
      \'|\")
        q=$ch; rest=${rest#?}
        pre=${rest%%"$q"*}
        word=$word$pre; rest=${rest#"$pre"}
        case $rest in "$q"*) rest=${rest#?} ;; *) inq=$q; rest="" ;; esac ;;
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
  local c=$1 prev=""
  c=${c//\"\//\/}; c=${c//\'\//\/}
  while [ "$c" != "$prev" ]; do
    prev=$c
    c=${c//\/\//\/}; c=${c//\/.\//\/}
  done
  NORM=$c
}

# sh|bash|zsh|dash 的 -c '…' 把单引号里的内容当成一条新命令执行：命令能跑，内层的 $HOME / ~
# 由这层 shell 展开。settings 写 bash -c '$HOME/.claude/…' 时，按单引号里不展开的规则会判成
# 「路径不明」（doctor 报 FAIL）；这里取出 -c 后紧跟的那一个单引号参数 → 全局 CCMD，交给
# points_to 当另一条命令再判。shell 按 basename 认（/bin/bash、/usr/local/bin/zsh），env 后面
# （可跟 VAR=值 赋值词）的 shell 也认；合并短选项只要含 c 就算（-ce / -ec / -lc / -xc），
# -o / +o / -O / +O 后面那个词是参数要跳过，-- 开头的长选项跳过不清零。只展开一层（递归时带
# 第 4 个参数，内层再遇到 -c 不展开）。和 ef_word_match 一样按片段跳读、512 字符小窗。
dash_c_inner() {  # dash_c_inner <命令> → 0 找到并写入 CCMD
  local s=$1 word="" sqinner="" single=0 ncm=0 in_unq=0 shell=0 dashc=0 ch q pre rest="" buf
  local inq="" esc=0 i=0 n envok=0 skip=0
  n=${#s}
  while :; do
    if [ -z "$rest" ]; then                      # 补下一窗；引号 / 反斜杠可跨窗
      [ "$i" -ge "$n" ] && break
      buf=${s:i:512}; i=$((i + 512)); rest=$buf
      if [ "$esc" = 1 ]; then                    # 上一窗末尾的反斜杠
        esc=0
        [ -n "$rest" ] && { word=$word${rest:0:1}; rest=${rest:1}; }
        continue
      fi
      if [ -n "$inq" ]; then                     # 引号段跨窗
        pre=${rest%%"$inq"*}
        word=$word$pre
        [ "$ncm" -eq 1 ] && sqinner=$sqinner$pre
        rest=${rest#"$pre"}
        case $rest in "$inq"*) rest=${rest#?}; inq="" ;; esac
        continue
      fi
    fi
    pre=${rest%%[[:space:]\"\'\\]*}              # 一整段普通字符，一次吃掉
    if [ -n "$pre" ]; then
      if [ "$in_unq" = 0 ]; then in_unq=1; ncm=$((ncm + 1)); single=0; fi
      word=$word$pre; rest=${rest#"$pre"}; continue
    fi
    ch=${rest:0:1}
    case $ch in
      \')                                             # 单引号段：整段算一个词，另外记下内容
        in_unq=0; ncm=$((ncm + 1))
        [ "$ncm" -gt 1 ] && single=0
        [ "$ncm" -eq 1 ] && single=1
        rest=${rest#?}
        pre=${rest%%"'"*}
        word=$word$pre
        [ "$ncm" -eq 1 ] && sqinner=$sqinner$pre
        rest=${rest#"$pre"}
        case $rest in \'*) rest=${rest#?} ;; *) inq=$ch; rest="" ;; esac ;;
      \")                                             # 双引号段：同样整段一个词，但不是单引号参数
        in_unq=0; ncm=$((ncm + 1)); single=0
        rest=${rest#?}
        pre=${rest%%\"*}
        word=$word$pre
        rest=${rest#"$pre"}
        case $rest in \"*) rest=${rest#?} ;; *) inq=$ch; rest="" ;; esac ;;
      \\)                                             # 反斜杠转义：下一个字符进同一个词
        in_unq=0; ncm=$((ncm + 1)); single=0
        rest=${rest#?}
        if [ -n "$rest" ]; then word=$word${rest:0:1}; rest=${rest#?}; else esc=1; rest=""; fi ;;
      [[:space:]])                                    # 词边界：结算上一个词
        if [ "$ncm" -gt 0 ]; then
          if [ "$skip" = 1 ]; then
            skip=0                                # -o / -O 后面的参数词：跳过
          elif [ "$single" = 1 ] && [ "$shell" = 1 ] && [ "$dashc" = 1 ]; then
            CCMD=$sqinner; return 0
          elif [ "$shell" = 1 ] && [ "$dashc" = 1 ]; then
            # -c 后面紧跟的那个词不是单引号参数：它就是命令串本身（如 bash -c --norc '…'
            # 里的 --norc），后面的引号不再是 -c 的参数
            shell=0; dashc=0; envok=0
          else
            case $word in
              env|*/env) shell=0; dashc=0; envok=1 ;;        # env 后面（可跟赋值词）是 shell
              -o|+o|-O|+O) skip=1 ;;                          # 选项参数词：下一个词跳过
              --*) ;;                                          # 长选项：跳过不清零
              -*c*|+*c*) if [ "$shell" = 1 ]; then dashc=1; else dashc=0; fi ;;
              -*) dashc=0 ;;                                   # 别的短选项：等下一个 -c
              +*) dashc=0 ;;
              *=*) [ "$envok" = 1 ] || { shell=0; dashc=0; } ;;
              sh|bash|zsh|dash|*/sh|*/bash|*/zsh|*/dash)
                shell=1; dashc=0; envok=0 ;;                   # 裸名或 /bin/bash 这类路径
              *) shell=0; dashc=0; envok=0 ;;                  # 非选项词：-c 不再是这个 shell 的参数
            esac
          fi
        fi
        word=""; sqinner=""; single=0; ncm=0; in_unq=0; rest=${rest#?} ;;
    esac
  done
  [ "$ncm" -gt 0 ] && [ "$single" = 1 ] && [ "$shell" = 1 ] && [ "$dashc" = 1 ] && \
    { CCMD=$sqinner; return 0; }
  return 1
}

points_to() {  # points_to <command> <脚本名> <DEST> [no-c] → 0 明确指向 / 2 只含名字 / 1 未指向
  local d hd clean
  norm_path_cmd "$3"; d=$NORM                                        # 目标目录同样折叠：CLAUDE_CONFIG_DIR 里带 // 时两边才对得上
  while [ "${d%/}" != "$d" ] && [ "$d" != "/" ]; do d=${d%/}; done   # 剥净全部尾斜杠
  norm_path_cmd "$1"
  strip_dirty "$NORM" "$2"
  clean=$CLEAN                                                       # 递归会改写全局 CLEAN，先留一份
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
  local prefix
  for prefix in '${CLAUDE_CONFIG_DIR:-$HOME/.claude}' \
                '${CLAUDE_CONFIG_DIR:-${HOME}/.claude}' \
                '${CLAUDE_CONFIG_DIR:-'"$hd}"; do
    has_path_tok "$CLEAN" "$prefix/$2" nosq && return 0
  done
  # 双引号里的 ~ 也不展开（bash "~/.claude/x" / bash "${X:-~/.claude}/x" 实测都是 No such file）：
  # 这两类写法单双引号都不认。
  has_path_tok "$CLEAN" '${CLAUDE_CONFIG_DIR:-~/.claude}/'"$2" noq && return 0
  if [ "$d" = "$hd" ]; then
    has_path_tok "$CLEAN" '$HOME/.claude/'"$2" nosq && return 0
    has_path_tok "$CLEAN" '${HOME}/.claude/'"$2" nosq && return 0
    # shellcheck disable=SC2088  # 有意匹配 settings.json 里的字面 ~/.claude/ 写法
    has_path_tok "$CLEAN" '~/.claude/'"$2" noq && return 0
  fi
  # 命令里连脚本名都没有（如 subagentStatusLine 配的是别的程序）：ef 与 -c 内层都不可能命中，
  # 直接走原来的 rc=1 / rc=2 判定，省掉两趟全命令扫描（长命令下这是几十秒的差别）。
  case "$1" in
    *"$2"*) ;;
    *) case "$clean" in *"$2"*) return 2 ;; esac; return 1 ;;
  esac
  # ~/.claude 是符号链接（dotfiles 管理）时，settings 写的是解析后的真实路径：前缀对不上，
  # 但命令执行的就是 $d/$2 这一份（同一个文件）。不比同一个 inode 就会报「路径不明」——
  # doctor 报 FAIL、install.sh --check rc=1。按 shell 的写法切词（见 ef_word_match），
  # 只认 / 开头、以 /<脚本名> 结尾的路径词，逐个与 $d/$2 比；纯内建（不 fork）。
  # 用原始命令而不是 CLEAN：norm_path_cmd 会去掉紧贴 / 的引号，引号段就拼不回整词了。
  ef_word_match "$1" "$d/$2" "$2" && return 0
  # -c '…' 包一层：内层是另一条完整的命令，单双引号 / 无引号规则照常判；明确指向就算指向。
  # 内层命令必须含脚本名。脚本名只在单引号之前出现时，可以省下一遍切词。
  if [ -z "${4:-}" ]; then
    case "$1" in
      *-*c*\'*)
        if [[ ${1#*\'} == *"$2"* ]] && dash_c_inner "$1"; then
          points_to "$CCMD" "$2" "$3" no-c && return 0
        fi ;;
    esac
  fi
  case "$clean" in *"$2"*) return 2 ;; esac              # 只是文件名相同，路径不明
  return 1
}
