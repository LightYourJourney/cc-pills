# ═══ 安装一致性 ════════════════════════════════════════════════════════
# 随 tools/doctor.sh 一起 source；必须保持 bash 3.2 兼容。
sec 安装一致性
if [ -d "$DEST" ]; then
  res PASS 安装/目录 "$DEST${CLAUDE_CONFIG_DIR:+（来自 CLAUDE_CONFIG_DIR）}"
elif [ -e "$DEST" ] || [ -L "$DEST" ]; then
  res FAIL 安装/目录 "$DEST 不是目录（是文件或悬空符号链接）" "移走该路径后重新运行 bash install.sh"
else
  res FAIL 安装/目录 "$DEST 不存在" "bash install.sh"
fi

sj=$DEST/settings.json
SJ_OK=0; SJ_STATE=FAIL      # settings.json 不可用时的连带状态：文件缺失 / 损坏 = FAIL，jq 缺失 = SKIP
if [ -n "$jq" ] && settings_object "$sj"; then
  SJ_OK=1
  res PASS 安装/settings.json "可解析"
elif [ -z "$jq" ]; then
  SJ_STATE=SKIP
  res SKIP 安装/settings.json "jq 缺失，无法校验（见 环境/jq）"
elif [ ! -e "$sj" ] && [ ! -L "$sj" ]; then
  res FAIL 安装/settings.json "$sj 不存在" \
    '写入 "statusLine": {"type": "command", "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\""}'
elif [ ! -f "$sj" ]; then
  res FAIL 安装/settings.json "$sj 不是普通文件（目录或悬空符号链接），读不到 statusLine 配置" \
    "先备份原内容，再将该路径恢复为可读的 JSON 对象文件并配置 statusLine。安装器不会写入 settings.json"
elif [ ! -r "$sj" ]; then
  res FAIL 安装/settings.json "$sj 不可读（权限）：Claude Code 读不到 statusLine 配置" \
    "chmod u+r \"$sj\""
else
  res FAIL 安装/settings.json "$sj 无法解析为单个 JSON 对象" "修好该文件的 JSON，状态栏配置才不会整体失效"
fi

# points_to 的判据在 tools/lib/points_to.sh（与 install.sh 共用）：0 明确指向已安装副本 / 2 只含文件名 / 1 未指向
keycheck() {  # keycheck <settings 键> <脚本名> <缺失时的状态> [文件缺失时的修复建议] [未配置时的修复建议]
  local key=$1 f=$2 miss=$3 fix=${4:-bash install.sh} keyfix=${5:-} cmd st
  if [ "$SJ_OK" != 1 ]; then res "$SJ_STATE" "安装/$key" "settings.json 不可用，无法校验"; return; fi
  # command 是数组 / 对象时，jq -r 会把多行 JSON 整个吐出来；Claude Code 也只执行字符串命令
  case $(jq -r --arg k "$key" '.[$k].command | type' "$sj" 2>/dev/null) in
    array|object) res FAIL "安装/$key" "command 不是字符串（是 JSON 数组或对象），Claude Code 不会执行它" \
                    "改成字符串：\"command\": \"bash $DEST/$f\""
                  return ;;
  esac
  cmd=$(jq -r --arg k "$key" '.[$k].command // empty' "$sj" 2>/dev/null)
  if [ -z "$cmd" ]; then
    [ -n "$keyfix" ] || keyfix="写入 \"$key\": {\"type\": \"command\", \"command\": \"bash \\\"\${CLAUDE_CONFIG_DIR:-\$HOME/.claude}/$f\\\"\"}"
    res "$miss" "安装/$key" "未配置" "$keyfix"
    return
  fi
  points_to "$cmd" "$f" "$DEST"; st=$?
  case $st in
    0) if [ -f "$DEST/$f" ] && [ ! -r "$DEST/$f" ]; then
         # 只判 -f 不够：chmod 000 的副本 bash 读不进来，状态栏是空的
         res FAIL "安装/$key" "命令指向 $DEST/${f}，该文件存在但不可读（权限）" "chmod u+r \"$DEST/$f\""
       elif [ -f "$DEST/$f" ]; then
         res PASS "安装/$key" "指向 $DEST/$f$(command_detail "$cmd")"
       else
         # 与下面「安装/副本-…」同口径：占着路径的目录 / FIFO 说「不是普通文件」，不说「不存在」
         if [ -e "$DEST/$f" ] || [ -L "$DEST/$f" ]; then
           res FAIL "安装/$key" "命令指向 $DEST/${f}，但它不是普通文件" "检查安装路径后重装"
         else
           res FAIL "安装/$key" "命令指向 $DEST/${f}，但该文件不存在" "$fix"
         fi
       fi ;;
    2) # 只有文件名、路径不明：文件在时改成绝对路径就能用；文件不在时照做仍 FAIL（面板脚本尤其如此），
       #    改用调用方给的 fix（重装 / 改用 mod）
       if [ -e "$DEST/$f" ] || [ -L "$DEST/$f" ]; then
         res FAIL "安装/$key" "无法确认执行关系或路径不明$(command_detail "$cmd")" "改成指向 $DEST/$f 的绝对路径"
       else
         res FAIL "安装/$key" "无法确认执行关系或路径不明$(command_detail "$cmd")" "$fix"
       fi ;;
    *) res FAIL "安装/$key" "命令未指向已安装副本$(command_detail "$cmd")" "改成指向 $DEST/$f 的绝对路径" ;;
  esac
}
keycheck statusLine statusline-command.sh FAIL

sub_installed=0
[ -f "$DEST/subagent-statusline.sh" ] && sub_installed=1
sub_cfg=0; sub_cmd=""
if [ "$SJ_OK" = 1 ]; then
  sub_cmd=$(jq -r '.subagentStatusLine.command // empty' "$sj" 2>/dev/null)
  [ -n "$sub_cmd" ] && sub_cfg=1
fi
if [ "$sub_installed" = 0 ] && [ "$SJ_OK" != 1 ]; then
  res "$SJ_STATE" 安装/subagentStatusLine "settings.json 不可用，无法校验"
elif [ "$sub_installed" = 0 ] && [ "$sub_cfg" = 0 ]; then
  res SKIP 安装/subagentStatusLine "面板脚本未安装、也未配置"
elif [ "$sub_installed" = 0 ] && { points_to "$sub_cmd" subagent-statusline.sh "$DEST"; [ $? = 1 ]; }; then
  # 配的是别的面板程序（命令里根本没有本项目的脚本名）：与本项目无关，不是故障
  res SKIP 安装/subagentStatusLine "面板脚本未安装；subagentStatusLine 配置的是别的程序"
else
  # 面板脚本没装：建议可照做的修复。普通 bash install.sh 不装面板（install.sh:43 只看
  # --with-subagent），照旧提示会陷入「装完 FAIL 依旧」的死循环；改用 mod 则不需要这份脚本。
  # 面板脚本已装但 settings 没配：两条路都通——已改用 mod 的删掉脚本，继续用 bash 面板的才写键；
  # 只让人写键的话，已装 mod 的人照做会画两行（README / DECISIONS 要求装 mod 后删脚本）。
  keycheck subagentStatusLine subagent-statusline.sh \
    "$([ "$sub_installed" = 1 ] && echo WARN || echo FAIL)" \
    "删掉 settings.json 的 subagentStatusLine，改用 mod（/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills）；或 bash install.sh --with-subagent" \
    "已改用 mod（cc-pills-agent-row）就删掉 $DEST/subagent-statusline.sh；继续用 bash 面板才写入 \"subagentStatusLine\": {\"type\": \"command\", \"command\": \"bash \\\"\${CLAUDE_CONFIG_DIR:-\$HOME/.claude}/subagent-statusline.sh\\\"\"}"
fi

for f in statusline-command.sh statusline-tokens.py statusline-theme.py statusline-history.py subagent-statusline.sh; do
  dst=$DEST/$f; src=$REPO/src/$f
  if [ ! -e "$dst" ] && [ ! -L "$dst" ]; then
    if [ "$f" = subagent-statusline.sh ]; then
      res SKIP "安装/副本-$f" "未安装 bash 面板脚本（此项不检查 cc-pills-agent-row 插件）"
    else
      res FAIL "安装/副本-$f" "未安装" "bash install.sh"
    fi
  elif [ ! -f "$dst" ]; then
    res FAIL "安装/副本-$f" "$dst 不是普通文件" "检查安装路径后重装"
  elif [ ! -r "$dst" ]; then
    # 放在 cmp 之前：cmp -s 读不了也只是「不一致」，会被说成「手工改过」并建议重装
    res FAIL "安装/副本-$f" "$dst 存在但不可读（权限）：bash / python3 读不进来，等于没装" "chmod u+r \"$dst\""
  elif [ ! -f "$src" ]; then
    res SKIP "安装/副本-$f" "仓库里没有对应源文件（从已安装副本运行？）"
  elif cmp -s "$src" "$dst"; then
    res PASS "安装/副本-$f" "与仓库一致"
  else
    res WARN "安装/副本-$f" "与仓库不一致（手工改过，或仓库更新后没重装）。仅在信任差异副本时使用 --runtime" "bash install.sh"
  fi
done

if [ ! -e "$CONF" ] && [ ! -L "$CONF" ]; then
  res SKIP 安装/配置文件 "$CONF 不存在（全部使用内置默认）"
elif [ ! -f "$CONF" ]; then
  res WARN 安装/配置文件 "$CONF 不是普通文件（目录或悬空符号链接）；渲染会静默改用内置默认" \
    "修好该路径：删除它，或让 $CONF 指向一个普通文件"
elif [ "$CFG_READABLE" = 0 ]; then
  res WARN 安装/配置文件 "$CONF 存在但不可读；渲染会静默改用内置默认，状态栏照常工作" "chmod 600 \"$CONF\""
elif [ -n "$CFG_UNKNOWN" ] && [ -n "$CFG_BAD" ]; then
  res WARN 安装/配置文件 "存在未知键（${CFG_UNKNOWN# }）与非法值（${CFG_BAD# }），均会被静默忽略" "核对 config/claude-statusline.conf.example"
elif [ -n "$CFG_UNKNOWN" ]; then
  res WARN 安装/配置文件 "这些键不认识、会被静默忽略：$CFG_UNKNOWN" "删掉它们，或核对 config/claude-statusline.conf.example"
elif [ -n "$CFG_BAD" ]; then
  res WARN 安装/配置文件 "这些键的值不合法、会被静默忽略：$CFG_BAD" "核对 config/claude-statusline.conf.example 里的可选值"
else
  res PASS 安装/配置文件 "可解析：theme=$C_THEME pill_style=$C_STYLE status_page=$C_PAGE"
fi

