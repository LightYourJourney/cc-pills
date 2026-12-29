# ═══ 运行环境 ══════════════════════════════════════════════════════════
# 随 tools/doctor.sh 一起 source；必须保持 bash 3.2 兼容。
sec 运行环境
os=$(uname -s 2>/dev/null); arch=$(uname -m 2>/dev/null)
osver=""
[ "$os" = Darwin ] && osver=" $(sw_vers -productVersion 2>/dev/null)"
res PASS 环境/系统 "$os$osver $arch"

# Claude Code 用 PATH 里的 bash 执行 statusLine 命令；渲染脚本自带 ≥4.2 的换壳守卫
bbash=$(command -v bash 2>/dev/null)
bver=""
[ -n "$bbash" ] && bver=$("$bbash" -c 'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"' 2>/dev/null)
if [ -z "$bbash" ]; then
  res FAIL 环境/bash "PATH 里没有 bash" "安装 bash 或修正 PATH"
elif ver_ge "$bver" "$BASH_MIN"; then
  res PASS 环境/bash "${bver}（${bbash}）"
else
  alt=""
  for b in /opt/homebrew/bin/bash /usr/local/bin/bash /usr/bin/bash; do
    [ -x "$b" ] || continue
    v=$("$b" -c 'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"' 2>/dev/null)
    if ver_ge "$v" "$BASH_MIN"; then alt="$b $v"; break; fi
  done
  if [ -n "$alt" ]; then
    res WARN 环境/bash "PATH 里的 bash 是 ${bver}，低于 ${BASH_MIN}；渲染脚本会换用 $alt" \
      "把新版 bash 放到 PATH 前面：brew install bash"
  else
    res FAIL 环境/bash "PATH 里的 bash 是 ${bver}，低于 ${BASH_MIN}，且找不到 ≥${BASH_MIN} 的替代" \
      "brew install bash（脚本会退化成「模型 · ctx%」最简行）"
  fi
fi

# python3 可能是 pyenv / asdf / mise 的垫片，按所在目录选解释器：助手从安装目录启动（渲染脚本的 py），这里也在那里问
py3() { (cd "$DEST" 2>/dev/null || :; exec python3 "$@"); }
py=$(command -v python3 2>/dev/null)
pver=""                                   # 空 = 没有 python3，或跑不起来
[ -n "$py" ] && pver=$(py3 -V 2>/dev/null | sed 's/[^0-9.]//g' | head -1)
if [ -z "$py" ]; then
  res FAIL 环境/python3 "未找到 python3" "后台的 token / 色板助手无法运行：brew install python"
elif [ -z "$pver" ]; then
  # 如垫片指到没装的版本、macOS 升级后的「xcrun: error」
  perr=$(py3 -V 2>&1); perr=${perr%%$'\n'*}; perr=${perr//[[:cntrl:]]/}
  res FAIL 环境/python3 "python3 无法运行：${perr:-没有任何输出}（${py}）" \
    "后台的 token / 色板助手无法运行：给 pyenv / asdf 设一个已安装的全局版本，或 brew install python 并修正 PATH"
elif ver_ge "$pver" "$PY_MIN"; then
  res PASS 环境/python3 "${pver}（${py}）"
else
  res FAIL 环境/python3 "$pver 低于最低 ${PY_MIN}（math.dist / str.removesuffix）" \
    "升级 python3 到 $PY_MIN 或更高（brew install python）"
fi

jq=$(command -v jq 2>/dev/null)
if [ -z "$jq" ]; then
  res FAIL 环境/jq "未找到 jq" "brew install jq；缺失时同步路径的字段提取整体失败，状态栏会空"
else
  jver=$(jq --version 2>/dev/null)
  if [ -n "$JQ_MIN" ] && ! ver_ge "${jver#jq-}" "$JQ_MIN"; then
    res FAIL 环境/jq "${jver:-版本未知}，需要 jq ≥ ${JQ_MIN}" "升级 jq 至 $JQ_MIN 或更高"
  else
    res PASS 环境/jq "${jver}（${jq}）"
  fi
fi

git=$(command -v git 2>/dev/null)
git_ok=0                                  # 缓存/git 用：在 PATH 里的 git 不一定跑得起来
if [ -z "$git" ]; then
  res WARN 环境/git "未找到 git" "分支 / 目录状态项会消失，其余照常：xcode-select --install"
elif gver=$(git --version 2>/dev/null) && [ -n "$gver" ]; then
  git_ok=1
  res PASS 环境/git "${gver#git version }（${git}）"
else
  # 如 macOS 升级后的「xcrun: error」
  gerr=$(git --version 2>&1); gerr=${gerr%%$'\n'*}; gerr=${gerr//[[:cntrl:]]/}
  res WARN 环境/git "git 无法运行：${gerr:-没有任何输出}" "xcode-select --install，或修正 PATH"
fi

curl=$(command -v curl 2>/dev/null)
if [ "$C_PAGE" = off ]; then
  res SKIP 环境/curl "配置 status_page = off，不使用状态页"
elif [ -z "$curl" ]; then
  res WARN 环境/curl "未找到 curl，但 status_page = on" "brew install curl，或设 status_page = off"
else
  res PASS 环境/curl "可用；status_page = on（每分钟请求 status.claude.com）"
fi

case "$F_color_depth" in                # 渲染脚本按 COLORTERM / TERM 判出的色深
  2) cdepth="真彩（24 位）" ;;
  5) cdepth="256 色" ;;
  *) cdepth="无色（状态栏退化为纯文本）" ;;
esac
case "$cdepth" in
  无色*) res WARN 环境/终端 "TERM=${TERM:-<未设>} COLORTERM=${COLORTERM:-<未设>} → $cdepth" \
           "在支持颜色的终端里运行，或设 COLORTERM=truecolor" ;;
  *) res PASS 环境/终端 "TERM=${TERM:-<未设>} TERM_PROGRAM=${TERM_PROGRAM:-<未设>} → $cdepth" ;;
esac

