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
# 第三参数非空时左边界不认单引号：单引号里的 $HOME / ~ 不展开，命令跑的不是那一份
# （字面绝对路径在单引号里是合法的，调用方对它仍用两参数形式）。
has_path_tok() {
  local rest=$1 tok=$2 pre
  while case "$rest" in *"$tok"*) true ;; *) false ;; esac; do
    pre=${rest%%"$tok"*}
    if [ -n "${3:-}" ]; then
      case "$pre" in
        ''|*[[:space:]\"\=\;\|\&\(]) return 0 ;;
      esac
    else
      case "$pre" in
        ''|*[[:space:]\"\'\=\;\|\&\(]) return 0 ;;
      esac
    fi
    rest=${rest#*"$tok"}
  done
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

points_to() {  # points_to <command> <脚本名> <DEST> → 0 明确指向 / 2 只含名字 / 1 未指向
  local d w hd
  norm_path_cmd "$3"; d=$NORM                                        # 目标目录同样折叠：CLAUDE_CONFIG_DIR 里带 // 时两边才对得上
  while [ "${d%/}" != "$d" ] && [ "$d" != "/" ]; do d=${d%/}; done   # 剥净全部尾斜杠
  norm_path_cmd "$1"
  strip_dirty "$NORM" "$2"
  has_path_tok "$CLEAN" "$d/$2" && return 0                          # 指向已安装副本
  # HOME 带尾斜杠时 d 已归一化、去掉尾斜杠，而拼前缀 / 比较用的 $HOME/.claude 还是原样：
  # 不比照归一化，~/.claude/… 与 $HOME/.claude/… 都会退回 rc=2（11-30 之前的回归）。
  norm_path_cmd "$HOME/.claude"; hd=$NORM
  while [ "${hd%/}" != "$hd" ] && [ "$hd" != "/" ]; do hd=${hd%/}; done
  # 以下几类写法含 $ / ~：单引号里不会展开，左边界不能认单引号
  has_path_tok "$CLEAN" '$CLAUDE_CONFIG_DIR/'"$2" nosq && return 0   # 无花括号等价写法
  local prefix
  for prefix in '${CLAUDE_CONFIG_DIR}' '${CLAUDE_CONFIG_DIR:-$HOME/.claude}' \
                '${CLAUDE_CONFIG_DIR:-${HOME}/.claude}' \
                '${CLAUDE_CONFIG_DIR:-~/.claude}' '${CLAUDE_CONFIG_DIR:-'"$hd}"; do
    has_path_tok "$CLEAN" "$prefix/$2" nosq && return 0
  done
  if [ "$d" = "$hd" ]; then
    has_path_tok "$CLEAN" '$HOME/.claude/'"$2" nosq && return 0
    has_path_tok "$CLEAN" '${HOME}/.claude/'"$2" nosq && return 0
    # shellcheck disable=SC2088  # 有意匹配 settings.json 里的字面 ~/.claude/ 写法
    has_path_tok "$CLEAN" '~/.claude/'"$2" nosq && return 0
  fi
  # ~/.claude 是符号链接（dotfiles 管理）时，settings 写的是解析后的真实路径：前缀对不上，
  # 但命令执行的就是 $d/$2 这一份（同一个文件）。不比同一个 inode 就会报「路径不明」——
  # doctor 报 FAIL、install.sh --check rc=1。按空白与引号切词，只认 / 开头、以 /<脚本名>
  # 结尾的路径词，逐个与 $d/$2 比；纯内建（不 fork）。
  local -a words
  while IFS=$' \t\n\'"' read -r -a words; do
    for w in "${words[@]}"; do
      case $w in /*/"$2") [ "$w" -ef "$d/$2" ] && return 0 ;; esac
    done
  done <<< "$CLEAN"
  case "$CLEAN" in *"$2"*) return 2 ;; esac              # 只是文件名相同，路径不明
  return 1
}
