#!/usr/bin/env bash
# cc-pills 安装 / 检查 / 卸载
#
#   bash install.sh --configure     首次安装：复制脚本到 ${CLAUDE_CONFIG_DIR:-~/.claude}，并在 settings.json 里
#                                    加上 statusLine（先备份；已经配了别的程序则停止）
#   bash install.sh                 只复制脚本，不改 settings.json。git pull 之后用它更新
#   bash install.sh --manage install|update|rollback main|plugin|both [--configure]
#                                    独立安装、升级或恢复主栏与可选 AgentRow
#   bash install.sh --with-subagent  同时安装 subagent 状态行
#   bash install.sh --with-conf      用户配置不存在时写入示例配置（${XDG_CONFIG_HOME:-~/.config}/claude-statusline.conf）
#   bash install.sh --verbose       附加经脱敏的配置命令，分享前仍需检查
#   bash install.sh --check          核对线上副本、settings 两个键与 disableAllHooks（不改任何文件）
#   bash install.sh --doctor [参数]  运行诊断（别名：tools/doctor.sh，默认只读，见其文件头）；
#                                    --doctor 必须是第一个参数，其余参数原样交给诊断脚本
#   bash install.sh --uninstall      删除已安装的副本（与仓库不同的那些保留，需 --force），
#                                    并提示仍指向已删除脚本的 settings 键
#
# 复制安装：线上文件是独立副本，改仓库后必须重新运行本脚本才生效。
# 覆盖前，手改过的旧副本（内容在本仓库的 git 里找不到）存为 <文件名>.bak.<时间戳>.<随机后缀>。
set -u
# GB2312、GBK、Big5、SJIS、eucJP 这类 locale 下 bash 会切坏源码里的中文（吃掉引号，语法错误）：不是 UTF-8 就按字节处理
_u=$'\xe2\x80\xa6'; [ "${#_u}" = 1 ] || export LC_ALL=C   # 「…」的三个字节在 UTF-8 下才算一个字符
unset CDPATH

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DEST=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
CONF=${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf
case $DEST in /*) ;; *) DEST=$PWD/$DEST; export CLAUDE_CONFIG_DIR=$DEST ;; esac
case $CONF in /*) ;; *) CONF=$PWD/$CONF ;; esac
# python3 可能是 pyenv / asdf / mise 的垫片，按所在目录选解释器。助手从安装目录启动，这里也从那里启动（还没建就在家目录），
# 与运行安装器时所在的目录无关。路径因此都要是绝对的（见上两行）。它替换当前进程，还要继续的在子 shell 里调用。
py3() { cd "$DEST" 2>/dev/null || cd 2>/dev/null || :; exec python3 "$@"; }
FILES=(statusline-command.sh statusline-tokens.py statusline-theme.py statusline-history.py)
if [ "${1:-}" = --manage ]; then
  shift
  py3 -I "$REPO/tools/manage.py" "$BASH" "$@"
fi
CONFIGURE=()
WITH_SUB=0; WITH_CONF=0; MODE=install; FORCE=0; VERBOSE=0
# --doctor 只是别名：诊断实现在 tools/doctor.sh（只读，与安装无关），这里不重复逻辑
if [ "${1:-}" = --doctor ]; then
  shift
  [ -f "$REPO/tools/doctor.sh" ] || {
    echo "找不到 tools/doctor.sh：诊断脚本在仓库里，不随安装副本分发" >&2; exit 1; }
  exec "$BASH" "$REPO/tools/doctor.sh" "$@"
fi
for a in "$@"; do
  case $a in
    --with-subagent) WITH_SUB=1 ;;
    --configure) CONFIGURE=(--configure) ;;
    --with-conf) WITH_CONF=1 ;;
    --check|--uninstall)
      # 模式由最后一个参数决定的话，「--check --uninstall」会照卸不误（--check 承诺不改任何文件）
      [ "$MODE" = install ] || [ "$MODE" = "${a#--}" ] || {
        echo "--check 与 --uninstall 互斥，不能同时给出（--help 看用法）" >&2; exit 2; }
      MODE=${a#--} ;;
    --force) FORCE=1 ;;
    --verbose) VERBOSE=1 ;;
    --doctor) echo "--doctor 必须是第一个参数（它之后的参数原样交给诊断脚本，不能与安装选项混用；--help 看用法）" >&2; exit 2 ;;
    -h|--help) sed -n '2,/^set -u$/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数：${a}（--help 看用法）" >&2; exit 2 ;;
  esac
done
if [ "$MODE" != install ] && [ "${#CONFIGURE[@]}" -gt 0 ]; then
  echo "--configure 只能用于安装" >&2; exit 2
fi
# 面板脚本：--with-subagent 指定、或已经装过（含断链；重装时一起更新，否则它悄悄停在旧版）
if [ "$WITH_SUB" = 1 ] || [ -e "$DEST/subagent-statusline.sh" ] || [ -L "$DEST/subagent-statusline.sh" ]; then
  FILES+=(subagent-statusline.sh)
fi

check_deps() {  # <安装器收到的参数…>
  local miss=0
  # 版本下限问渲染脚本（--facts，bash 3.2 也能跑），不在这里另抄一份
  local facts py_min bash_min jq_min jver newer cur=${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}
  facts=$("$BASH" "$REPO/src/statusline-command.sh" --facts </dev/null 2>/dev/null)
  py_min=$(sed -n 's/^py_min=//p' <<< "$facts"); bash_min=$(sed -n 's/^bash_min=//p' <<< "$facts")
  jq_min=$(sed -n 's/^jq_min=//p' <<< "$facts")
  [ -n "$py_min" ] && [ -n "$bash_min" ] && [ -n "$jq_min" ] || { echo "读不到版本下限：src/statusline-command.sh --facts 没有输出" >&2; return 1; }
  # 运行安装器的 bash 太旧（macOS 自带 3.2）：和渲染脚本一样，换到已装好的新版重跑。放在最前面，提示不会出现两遍
  if ! ver_ge "$cur" "$bash_min"; then
    newer=$(newer_bash "$bash_min") && exec "${newer% *}" "$REPO/install.sh" "$@"
    echo "需要 bash ≥ ${bash_min}（当前 ${cur}，/opt/homebrew/bin 等位置也没有更新的）。装在别处时，用它运行本脚本" >&2
    miss=1
  fi
  # bash / jq / python3 缺了状态栏跑不起来；git 只影响分支 / 目录状态项，与 doctor 的 WARN 同口径：
  # 提示一句照常安装，不当成硬依赖（11-30 用户裁定）
  for c in bash jq python3; do
    command -v "$c" >/dev/null 2>&1 || { echo "缺少依赖：$c" >&2; miss=1; }
  done
  command -v git >/dev/null 2>&1 || \
    echo "提示：未找到 git；分支 / 目录状态项不会显示，其余照常" >&2
  if [ "$HAS_JQ" = 1 ]; then
    jver=$(jq --version 2>/dev/null)
    if ! ver_ge "${jver#jq-}" "$jq_min"; then
      echo "需要 jq ≥ ${jq_min}（当前 ${jver:-未知}）" >&2
      miss=1
    fi
  fi
  if command -v python3 >/dev/null 2>&1 &&
     ! (py3 -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= tuple(map(int, sys.argv[1].split("."))) else 1)' "$py_min" 2>/dev/null); then
    echo "需要 python3 ≥ ${py_min}（当前 $(py3 -V 2>&1)）：后台 token / 色板助手无法运行" >&2
    miss=1
  fi
  # curl 只在 status_page = on 时用到，缺了只提示，不拦安装
  command -v curl >/dev/null 2>&1 || \
    echo "提示：未找到 curl；status_page = on 时状态页不可用，可设 status_page = off" >&2
  if [ "$miss" = 1 ]; then
    case ${OSTYPE:-} in darwin*) echo "用 Homebrew 一次装齐：brew install bash jq python" >&2 ;; esac
  fi
  return "$miss"
}

HAS_JQ=0; command -v jq >/dev/null 2>&1 && HAS_JQ=1
settings_cmd() {  # 用于卸载提示；只取有效的配置命令
  [ "$HAS_JQ" = 1 ] && read_settings_command "$@" || return 1
  printf '%s\n' "$SL_CMD"
}
# settings.json 存在却解析失败：两个键都无从判断，要说它坏了，而不是报「尚未配置」
SJ="$DEST/settings.json"; SJ_BAD=0
SJ_BAD_MSG="settings.json 不是合法 JSON 配置（需要一个可读的 JSON 对象）：先修好它，statusLine / subagentStatusLine 无法检查：$SJ"
# 手工写入时照抄的一行，与 --configure 写的相同（install_files.py 的 STATUS_LINE）
SL_JSON='  "statusLine": {"type": "command", "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"", "refreshInterval": 2}'
has_file() {  # 当前 FILES 里是否有某个脚本
  local f; for f in "${FILES[@]}"; do [ "$f" = "$1" ] && return 0; done; return 1
}
# settings 命令是否指向已安装副本：与诊断工具共用 tools/lib/points_to.sh
. "$REPO/tools/lib/version.sh" || exit 1
. "$REPO/tools/lib/points_to.sh" || { echo "找不到 tools/lib/points_to.sh（需要在完整的仓库里运行）" >&2; exit 1; }
# 打印 settings 里的命令行前先抹掉凭据（命令里可能写着 ANTHROPIC_API_KEY=…），与 doctor 同口径
. "$REPO/tools/lib/scrub.sh" || { echo "找不到 tools/lib/scrub.sh（需要在完整的仓库里运行）" >&2; exit 1; }

if [ "$HAS_JQ" = 1 ] && { [ -e "$SJ" ] || [ -L "$SJ" ]; } && ! settings_object "$SJ"; then SJ_BAD=1; fi

protect_sources() {
  # 比较目录本身，覆盖符号链接和 ../ 别名。--force 也只能删除安装副本。
  if [ "$DEST" -ef "$REPO/src" ]; then
    echo "安装目录与仓库 src 是同一目录，拒绝安装或卸载。请检查 CLAUDE_CONFIG_DIR。" >&2
    exit 1
  fi
}

check_key() {  # <键> <脚本名> [本项目未装该面板]
  local key=$1 f=$2 st
  read_settings_command "$SJ" "$key"
  if [ -n "$SL_ERR" ]; then
    echo "  settings.json 的 $key 无效：$SL_ERR"
    return 1
  fi
  points_to "$SL_CMD" "$f" "$DEST"; st=$?
  if [ "${3:-}" = absent ]; then
    if [ "$st" != 1 ]; then
      echo "  settings.json 指向面板脚本，但文件未安装"
      return 1
    elif [ -n "$SL_CMD" ]; then
      echo "  settings.json 的 $key 配置的是别的程序（面板脚本未安装）"
    fi
    return 0
  fi
  case $st in
    0) script_access "$DEST/$f"
       if [ -n "$SCRIPT_ACCESS" ]; then
         echo "  settings.json 的 $key 指向 $DEST/${f}：$SCRIPT_ACCESS"
         return 1
       fi
       echo "  settings.json 的 $key 指向：$DEST/$f$(command_detail "$SL_CMD")" ;;
    2) echo "  settings.json 的 $key 无法确认执行关系，或路径不是已安装副本：$DEST/$f$(command_detail "$SL_CMD")"
       return 1 ;;
    *) if [ "$key" = subagentStatusLine ] && [ -z "$SL_CMD" ]; then
         echo "  settings.json 未配置 subagentStatusLine（面板脚本已安装）"
       else
         echo "  settings.json 的 $key 未指向 $f"
       fi
       return 1 ;;
  esac
}

case $MODE in
install)
  # 先确认源文件齐全：缺一个就在循环里半路失败（cmp -s 对缺失的源返回 2，被当成「不同」，
  # 先把线上副本备份、再 cp 失败），留下半装状态和一个多余备份
  # 目标路径同理：某个是目录 / 非普通文件时逐个处理会先覆盖前面的、到它才失败，主脚本与
  # 助手版本错开（12-01 用户裁定整体拒绝）。断链与指向普通文件的链接照常处理，不算不可用。
  example=$REPO/config/claude-statusline.conf.example
  if [ "$WITH_CONF" = 1 ] && [ ! -e "$CONF" ] && [ ! -L "$CONF" ] &&
     { [ ! -f "$example" ] || [ ! -r "$example" ]; }; then
    echo "示例配置缺失或不可读：${example}，未安装任何副本" >&2; exit 1
  fi
  for f in "${FILES[@]}"; do
    [ -f "$REPO/src/$f" ] && [ -r "$REPO/src/$f" ] || { echo "缺少源文件或不可读：$REPO/src/${f}（需要在完整的仓库里运行），未安装任何副本" >&2; exit 1; }
    dst=$DEST/$f
    if [ -d "$dst" ]; then
      echo "安装失败：${dst} 是目录（不覆盖），未安装任何副本" >&2; exit 1
    elif [ -e "$dst" ] && [ ! -f "$dst" ]; then
      echo "安装失败：${dst} 不是普通文件，未安装任何副本" >&2; exit 1
    fi
  done
  check_deps "$@" || exit 1
  mkdir -p "$DEST" || exit 1
  protect_sources
  # statusLine 已经指向安装副本（写法不必与 --configure 写的一样）：没有要写的，照常安装
  if [ "${#CONFIGURE[@]}" -gt 0 ] && [ "$SJ_BAD" != 1 ] && read_settings_command "$SJ" statusLine &&
     points_to "$SL_CMD" statusline-command.sh "$DEST"; then CONFIGURE=(); fi
  config_target=
  if [ "$WITH_CONF" = 1 ]; then
    config_target=$CONF
    mkdir -p "$(dirname "$CONF")" || exit 1
  fi
  # -I 隔离当前目录和 PYTHONPATH。先暂存全组，失败时逆序恢复已替换的文件。
  (py3 -I "$REPO/tools/lib/install_files.py" "$REPO" "$DEST" "$config_target" "${FILES[@]}" ${CONFIGURE[@]+"${CONFIGURE[@]}"}) || exit 1
  rc=0
  echo
  [ "$SJ_BAD" = 1 ] && { echo "⚠ $SJ_BAD_MSG"; exit "$rc"; }
  read_settings_command "$SJ" statusLine
  if [ -n "$SL_ERR" ]; then
    echo "⚠ settings.json 的 statusLine 无效：$SL_ERR"
  else
    points_to "$SL_CMD" statusline-command.sh "$DEST"; st=$?
    case $st in
      0) echo "settings.json 的 statusLine 已指向它：$DEST/statusline-command.sh$(command_detail "$SL_CMD")"
         hooks_disabled "$SJ" && echo "⚠ settings.json 里 disableAllHooks 为 true：Claude Code 不运行 statusLine。删掉它或设为 false"
         if [ "${#CONFIGURE[@]}" -gt 0 ]; then
           echo; echo "接下来重启 Claude Code。第一次显示的是纯文字，两秒后变成胶囊。"
           echo "胶囊两端是方块时：iTerm2 在 Settings → Profiles → Text 勾选 Use built-in Powerline glyphs，"
           echo "其他终端换用 Nerd Font 字体，或把 glyphs = ascii 写进 $CONF"
         fi ;;
      2) echo "⚠ statusLine 含脚本名，但无法确认执行关系，或路径不是已安装副本：$DEST/statusline-command.sh$(command_detail "$SL_CMD")"
         echo "$SL_JSON" ;;
      *) # 不建议 /statusline：它让模型另写一份状态栏脚本，可能覆盖刚装好的副本
         if [ -z "$SL_CMD" ] && [ -L "$SJ" ]; then
           echo "⚠ settings.json 尚未配置 statusLine。它是符号链接，--configure 不改写，请手工写入："
         elif [ -z "$SL_CMD" ]; then
           echo "⚠ settings.json 尚未配置 statusLine。运行 bash install.sh --configure 自动写入（先备份），或手工写入："
         else
           echo "⚠ settings.json 的 statusLine 配置的是别的程序（未改动）$(command_detail "$SL_CMD")。要换成 cc-pills，请手工改成："
         fi
         echo "$SL_JSON" ;;
    esac
  fi
  if has_file subagent-statusline.sh; then
    read_settings_command "$SJ" subagentStatusLine
    if [ -n "$SL_ERR" ]; then
      echo "⚠ settings.json 的 subagentStatusLine 无效：$SL_ERR"
    else
      points_to "$SL_CMD" subagent-statusline.sh "$DEST"; st=$?
      case $st in
        0) echo "settings.json 的 subagentStatusLine 已指向它：$DEST/subagent-statusline.sh$(command_detail "$SL_CMD")" ;;
        2) echo "⚠ subagentStatusLine 含脚本名，但无法确认执行关系，或路径不是已安装副本：$DEST/subagent-statusline.sh$(command_detail "$SL_CMD")"
           echo '  "subagentStatusLine": {"type": "command", "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh\""}' ;;
        *) echo "⚠ settings.json 尚未配置 subagentStatusLine（agent 面板会用默认渲染）。手工写入："
           echo '  "subagentStatusLine": {"type": "command", "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh\""}' ;;
      esac
    fi
    echo "  注意：subagentStatusLine 已被上游弃用（2.1.330–2.1.332 起每会话警告一次，未来版本会"
    echo "  停止调用）。替代品是本仓库的 mod，在提示符里装："
    echo "    /plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills"
    echo "  两者二选一：装好后删掉 settings.json 的 subagentStatusLine。"
  fi
  exit "$rc"
  ;;
check)
  rc=0
  for f in "${FILES[@]}"; do
    dst=$DEST/$f
    if [ ! -e "$dst" ]; then echo "  未安装：$f"; rc=1
    elif [ ! -f "$dst" ]; then echo "  安装路径不是普通文件：$dst"; rc=1
    elif cmp -s "$REPO/src/$f" "$dst"; then echo "  一致：$f"
    else echo "  不一致：${f}（仓库改过但没重新安装）"; rc=1; fi
  done
  if [ "$HAS_JQ" != 1 ]; then
    echo "  缺少依赖 jq，无法检查 settings.json：$SJ"; exit 1
  fi
  [ "$SJ_BAD" = 1 ] && { echo "  $SJ_BAD_MSG"; exit 1; }
  check_key statusLine statusline-command.sh || rc=1
  if hooks_disabled "$SJ"; then
    echo "  settings.json 里 disableAllHooks 为 true：Claude Code 不运行 statusLine（删掉它或设为 false）"
    rc=1
  fi
  if has_file subagent-statusline.sh; then
    check_key subagentStatusLine subagent-statusline.sh || rc=1
  else
    check_key subagentStatusLine subagent-statusline.sh absent || rc=1
  fi
  exit "$rc"
  ;;
uninstall)
  protect_sources
  rc=0; removed=()
  # 卸载后的提示要用删除前的判定：~/.claude 是符号链接、settings 写的是解析后的真实路径时，
  # 删完副本 -ef 就比不上，同一条命令会被改报成「路径不是安装副本」（安装时却报「已指向它」）。
  pre_key=(); pre_name=(); pre_st=()
  if [ "$SJ_BAD" != 1 ] && [ "$HAS_JQ" = 1 ]; then
    for key in statusLine subagentStatusLine; do
      c=$(settings_cmd "$SJ" "$key")
      [ -n "$c" ] || continue
      for f in "${FILES[@]}"; do
        points_to "$c" "$f" "$DEST"; st=$?
        pre_key+=("$key"); pre_name+=("$f"); pre_st+=("$st")
      done
    done
  fi
  for f in "${FILES[@]}"; do
    dst=$DEST/$f
    [ -e "$dst" ] || [ -L "$dst" ] || continue
    if [ "$FORCE" != 1 ] && { [ ! -f "$dst" ] || ! cmp -s "$REPO/src/$f" "$dst"; }; then
      echo "  线上 $f 与本仓库不同（可能被手工改过或非普通文件），未删除；确认要删加 --force" >&2; rc=1; continue
    fi
    if rm -f "$dst" 2>/dev/null; then
      echo "  已删除 $dst"; removed+=("$dst")
    else
      echo "  删除失败：${dst}" >&2; rc=1
    fi
  done
  # 不自动改用户 settings：只指出仍指向已删除脚本的键，避免每次渲染都执行失败。
  if [ ${#removed[@]} -gt 0 ]; then
    if [ "$SJ_BAD" = 1 ]; then
      echo "⚠ $SJ_BAD_MSG" >&2
    elif [ "$HAS_JQ" = 1 ]; then
      for key in statusLine subagentStatusLine; do
        c=$(settings_cmd "$SJ" "$key")
        [ -n "$c" ] || continue
        for dst in "${removed[@]}"; do
          # 用删除前算好的结果（见循环前）：删完再比 inode 会把「指向它」误报成「路径不明」
          st=1; i=0
          while [ "$i" -lt "${#pre_st[@]}" ]; do
            if [ "${pre_key[i]}" = "$key" ] && [ "${pre_name[i]}" = "${dst##*/}" ]; then
              st=${pre_st[i]}; break
            fi
            i=$((i + 1))
          done
          if [ "$st" = 0 ]; then
            echo "⚠ settings.json 的 $key 仍指向已删除的 ${dst}；请改回或删除该键" >&2
          elif [ "$st" = 2 ]; then
            echo "⚠ settings.json 的 $key 仍指向已删除的 ${dst}（路径不是安装副本）$(command_detail "$c")；请改回或删除该键" >&2
          fi
        done
      done
    fi
  fi
  echo "  配置保留：${CONF}（要删请手工处理）"
  exit "$rc"
  ;;
esac
