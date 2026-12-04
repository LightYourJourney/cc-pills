#!/usr/bin/env bash
# 跑全部测试。每个渲染测试都在独立沙箱里跑（CLAUDE_SL_TMP + 假 iTerm profile），
# 不读也不写线上缓存、不联网。全量默认并行：用例按轮转切片、每片一个进程（tests/_parallel.py），
# 对时序敏感的 tokens / subagent 在之后串行跑。耗时随核数与负载变化。
#
#   bash run_tests.sh            全部（并行）
#   bash run_tests.sh tokens     只跑某几个模块（串行；render / tokens / theme / cache / subagent / freshness / install / doctor）
#   CCPILLS_SERIAL=1 bash run_tests.sh   全部串行（排查并行相关问题时用）
#   CCPILLS_JOBS=4 bash run_tests.sh     指定并行片数（默认 min(核数, 8)）
#   UPDATE_GOLDEN=1 bash run_tests.sh render   重新生成渲染金样（有意改动渲染结果时）
set -u
unset CDPATH
cd "$(dirname "${BASH_SOURCE[0]}")/tests" || exit 1
if [ $# -gt 0 ]; then
  mods=(); for m in "$@"; do mods+=("test_$m"); done
  exec python3 -m unittest "${mods[@]}"
fi
# 子进程一律带超时：claude CLI 卡住时不能让整套测试（和 CI）一直等下去。
# macOS 自带没有 GNU timeout，而跑这套测试本来就要 python3，就用它包一层；
# 超时按失败处理——打印说明并以 124 退出（与 GNU timeout 一致），由调用处决定怎么算失败。
#   run_timeout [-q] <秒> <命令...>    -q：丢掉子进程的 stderr（探针用，避免旧版 CLI 的报错刷屏）
run_timeout() {
  local quiet=0
  if [ "${1:-}" = '-q' ]; then quiet=1; shift; fi
  local secs=$1; shift
  python3 -c '
import os, signal, subprocess, sys
secs, quiet, cmd = float(sys.argv[1]), sys.argv[2] == "1", sys.argv[3:]
p = subprocess.Popen(cmd, start_new_session=True,
                     stderr=subprocess.DEVNULL if quiet else None)
try:
    sys.exit(p.wait(timeout=secs))
except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
    try:
        os.killpg(p.pid, signal.SIGKILL)   # 连同孙进程一起杀：否则它们占着输出管道，外层 $(...) 会一直等
    except OSError:
        p.kill()
    p.wait()
    if isinstance(exc, KeyboardInterrupt):
        sys.exit(130)
    print("超时（上限 %g s）：%s" % (secs, " ".join(cmd)), file=sys.stderr)
    sys.exit(124)
' "$secs" "$quiet" "$@"
}
# mod 的测试要支持 `plugin test` 的 claude CLI，CI runner 或旧版 CLI 上没有：有就跑，没有就跳过。
# 探针 30 s、实跑 600 s；探针超时按失败处理（不能当成「没有 CLI」静默跳过）。
run_plugin_tests() (
  # 临时 Claude 配置避免读取本机的用户设置与插件，关闭 CLI 的非必要联网。
  local cfg help rc
  cfg=$(mktemp -d "${TMPDIR:-/tmp}/ccpills-plugin-test.XXXXXX") || exit 1
  trap 'rm -rf -- "$cfg"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  export CLAUDE_CONFIG_DIR="$cfg" CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
  help=$(run_timeout -q 30 claude plugin --help); rc=$?
  if [ "$rc" -eq 124 ]; then
    echo "失败：claude plugin --help 超时（上限 30 s），mods/agent-row 的测试未跑" >&2
    exit 1
  fi
  if [ "$rc" -eq 0 ] && printf '%s\n' "$help" | grep -qw test; then
    run_timeout 600 claude plugin test ../mods/agent-row
  else
    echo "skip: 当前 claude CLI 未提供 plugin test，mods/agent-row 的测试未跑"
  fi
)
if command -v claude >/dev/null 2>&1; then
  run_plugin_tests || exit 1
else
  echo "skip: 未找到 claude CLI，mods/agent-row 的测试未跑"
fi
exec python3 _parallel.py
