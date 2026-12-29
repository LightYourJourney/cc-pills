# cc-pills

[介绍页（英文）](https://lightyourjourney.github.io/cc-pills/) · [安装](#安装) · [常用设置](#配置) · [故障排查](docs/TROUBLESHOOTING.zh.md) · [测试](#测试)

Claude Code 的单行胶囊状态栏——响应式、缓存渲染，并且对「算不出来的东西」保持诚实。

[![tests](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml/badge.svg)](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml)

> 非官方项目，与 Anthropic 无关。「Claude」是 Anthropic, PBC 的商标。

![状态栏的四种状态：平常、额度过半、跨过阈值时的反显、告急](docs/images/pills.png)

从上到下：平常；额度过半，开始显示重置时间与 7 天限额；跨过阈值时反显 6 秒，同时缓存快过期；告急，并给出预计多久用完。图中数字是示例。

- **单行，按优先级降级。** 每项有从长到短的写法，以及它在「丢弃 / 缩短」序列里的位置；
  默认保留十项。某一步一次省出很多列后，被牺牲的项会按逆序恢复。
- **缓存渲染 + 后台刷新。** 同步路径调一次 `jq` 并读缓存。Git 缓存缺失时会立即读取仓库根目录和分支，
  工作区状态、transcript、色板和状态页在后台刷新。空闲的 Apple Silicon Mac 上典型耗时约 20 ms（大头是 bash 与 jq 的启动）。
- **七种胶囊风格，对比度验收。** `tint`（默认）/ `cool` / `jewel` / `glass` / `mono` /
  `pastel` / `tokyo-glass`。色板从当前 iTerm profile 生成，每一组「文字 × 胶囊」都过
  WCAG 对比度检查。

  ![同一行状态在七种风格下的样子](docs/images/styles.png)

- **液位与一点动效。** `ctx`、`5h`、`7d` 和日预算 / 网关限额胶囊的底色从左填到已用百分比，宽度不变（`gauge = off` 关闭）。
  `5h`、`7d` 里带下划线的字符是时间刻度：液位越过它，说明额度用得比时间快。
  缓存快过期时出现的黄色 `cache` 胶囊也画液位，方向相反、只用灰色深浅：刚出现时接近满，到期时退到空。
  百分比进入强红时液面缓慢呼吸，跨过阈值时该数字反显 6 秒；
  本轮花费还在涨时亮起，停下约 10 秒后变灰，多开时一眼看出哪个会话在跑（`motion = off` 关闭）。
  两者的收尾依赖 `refreshInterval`，没设时会停在最后一帧。
- **额度不只看百分比。** 用窗口均速与近期速率的 EWMA 外推「还要多久用完」（近期速率只用于
  5h 窗口与按日的限额，即本地日预算、CC Switch 供应商日限额和网关日限额；7d 及网关周 / 月限额只用窗口均速；5h 已用不足 20%、或预计只比重置早不到 30 分钟时不报，近期速率最多外推 45 分钟）；颜色只反映现状，预测只用来提醒。
- **本轮花费。** 费用胶囊末尾的 `+$1.84`：从你发出当前提问（Claude Code 的 `prompt_id`）起累计的花费，
  订阅、本地计价和 CC Switch 都适用。四舍五入后是 `$0.00`、会话费用被隐藏、或本轮新增了没有价格的消息时隐藏。
  配置里原有的 `step = drop rate` 继续有效（项名现在叫 `turn`）。
- **缓存意外失效。** 缓存没到期就失效时，`cache miss +326k` 显示五分钟，数字是被迫重新写入的 token
  （发生多次时写成 `x3 +900k`，次数与数量都是 Claude Code 给的本会话累计）。
- **本地计价。** 中转站默认根据 Transcript 计算会话金额和本机今日费用，可自定义模型价格与日预算。
  内置 Claude 与 DeepSeek（分高峰 / 平时）官方价，其余未知模型不猜价。今日只合计与当前会话同类别（Claude 或第三方）的消息。只有设置 `cost_source = ccswitch` 才启用 CC Switch 账本。
- **绝不编数字。** 字段缺失就隐藏该项；`warm=false` 不等于「冷」；已用 ≥ 100% 显示
  「用尽」而不是负数剩余。
  数值离谱同样隐藏该项：重置倒计时或 api 时长超过一年、token 数舍入后 ≥ 1000B、金额 ≥ 100 万美元。

英文说明见 [README.md](README.md)；设计原因与历次裁定见 [docs/DECISIONS.md](docs/DECISIONS.md)。

## 依赖

- macOS 或 Linux。macOS 上的 iTerm2 支持读取终端配色，其他终端使用内置主题。
- bash ≥ 4.2（macOS 自带 3.2，需 `brew install bash`；脚本会先尝试
  `/opt/homebrew/bin/bash` 等位置的 ≥4.2 版本重跑。安装器不换壳：PATH 里的 `bash` 仍是 3.2 时，
  用新版 bash 运行它，如 `/opt/homebrew/bin/bash install.sh`）
- `jq` ≥ 1.6（Debian 12 / Ubuntu 22.04 自带的就是它）、`python3` ≥ 3.9（`str.removesuffix`）；
  `git` 可选（缺了只是没有分支与目录状态两项，其余照常，安装器只提示一句），
  `curl` 仅在 `status_page = on` 时使用

| 环境 | 支持 | 说明 |
|---|---|---|
| macOS + Homebrew bash 5.x | 是 | 主目标 |
| macOS 自带 `/bin/bash` 3.2 | 换壳 | 找 `/opt/homebrew/bin/bash` 等位置的 ≥4.2 重跑，找不到才退化成最简行 |
| Linux（GNU coreutils） | 是 | Debian 12（bash 5.2 / Python 3.11）全量测试通过；CI 跑全量（并发写面板状态与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；无 iTerm profile 时用内置主题 |
| bash 4.2–4.4 | 是 | CI 在每次推送 main 与每个 PR 时，用源码编译的 bash 4.2.0 跑全量（并发写面板状态与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；4.3 / 4.4 未单独跑。历史上修过 4.2 的三个差异：空格式 `printf -v`、秒级 `-nt`、`set -u` 下展开空数组 |
| BSD `stat` / `mktemp` | 是 | `mktemp` 模板带 6 个 X，原子 `mv` |
| `TMPDIR` 未设置 / 带尾斜杠 / 含空格与中文 | 是 | 归一后落到同一个私有根 |
| python3 ≥ 3.9 | 是 | CI 在 Python 3.9 上跑全量（并发写面板用例与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；低于 3.9 安装会拒绝，doctor 报 FAIL |
| jq 1.6 | 是 | Debian 12 / Ubuntu 22.04 自带的版本，CI 单独一个作业跑全量（并发写面板用例与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）。1.7 才放宽对象字面量语法，1.6 对 `{k: $n + 1}` 直接报语法错误 |

Claude Code 和 CC Switch 的版本、样本来源及验证范围见[外部依赖兼容性矩阵](docs/COMPATIBILITY.md)。主栏无需安装 CC Switch 或 AgentRow 插件。

## 安装

```bash
git clone https://github.com/LightYourJourney/cc-pills.git
cd cc-pills
bash install.sh --with-conf
```

`install.sh` 把脚本复制到 `${CLAUDE_CONFIG_DIR:-$HOME/.claude}`（面板脚本在
`--with-subagent` 或之前装过时），并检查 `settings.json` 中的命令。默认保留 `settings.json`。请手动合入下面的 `statusLine`，或用 `bash install.sh --configure` 备份后补上缺失的键。遇到已有的其他命令，或 `settings.json` 是符号链接时会停止。原文件权限保持不变。

```json
{
  "statusLine": { "type": "command",
                  "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"" }
}
```

subagent 面板请装下面的 `cc-pills-agent-row` mod。只有 Claude Code < 2.1.330 或想继续用旧版 bash 面板时，
才跑 `bash install.sh --with-subagent`，并另外加入：

```json
{
  "subagentStatusLine": { "type": "command",
                          "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh\"" }
}
```

> **面板已被上游弃用。** Claude Code 2.1.330–2.1.332 的提示原文是
> `subagentStatusLine is deprecated in favor of mods and will stop working in a future
> release`，每个会话警告一次，官方文档也已删掉这一节。脚本本身照常工作，保留到上游真正停用为止（只修 bug、不加功能）；
> 替代品是下面的 `cc-pills-agent-row` mod（`AgentRow` 渲染点），说明见 `docs/DECISIONS.md`。

### 面板的替代品：`cc-pills-agent-row`（mod）

仓库里的 `mods/agent-row` 是同一套面板的 mod 版本，用引擎的 `AgentRow` 渲染点：每个
subagent 一行，内容不变（描述 · 模型与 effort · tok 与实测增速 · ctx 剩余 · 时长），
数据直接来自引擎的 `AgentInfo`，不再解析 transcript、不再有共享状态与锁。这一行分层上色，只用
终端自己的 16 色与 dim（深色浅色主题都能用）：描述不加色、最醒目，其余次一级或弱化，增速青色、
`ctx` 标签绿色，剩余低于 30% 黄、低于 10% 红加粗（低于 20% 的 `⚠` 照旧），`[failed]` / `[error]` 标签红、
`[waiting]` / `[pending]` 黄。bash 面板不加色。需要
Claude Code ≥ 2.1.330（更早的版本没核实过有没有 `AgentRow`）。

两个面板都会按列宽缩减描述。尾段自身超宽时也会逐步隐藏较次要的指标，优先保留上下文警告和任务状态。

在 Claude Code 的提示符里：

```
/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills
```

装好后要停用 bash 面板：从 `settings.json` 删掉 `subagentStatusLine`，并删掉已安装的
`${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh`（`install.sh --check` 以这个
文件为准，留着会报「面板脚本已安装但未配置」）。bash 面板保留到上游真正停用为止，带 `--with-subagent` 重装即可换回。

复制安装意味着仓库是源、线上文件是快照：`git pull` 之后要重新跑一次 `bash install.sh`。
`--with-conf` 会保留已有配置。需要新建配置但写入失败时，安装会在替换脚本前停止。
替换失败时按逆序恢复全部已替换脚本，仅删除本次新建且未改动的示例配置。若回滚失败，请保留提示的恢复目录。
断电或强制终止可能打断恢复。
`bash install.sh --check` 检查两边是否一致；
`--uninstall` 删除线上副本。与仓库当前版本不同的那些（手改过，或 `git pull` 后没重装）保留，其余照删，退出码 1；全部删除加 `--force`。
脚本目录和新建配置所在的文件系统需支持硬链接。安装和卸载都拒绝把仓库的 `src/` 当作安装目录，符号链接和 `--force` 也不例外。

### 更新与回滚

拉取仓库后，在仓库根目录使用统一入口。主栏和插件可以单独管理。

```bash
bash install.sh --manage update main
bash install.sh --manage rollback main
```

主栏回滚恢复上一次更换前的完整普通文件副本，保留配置。如发现本地改动会停止。已删除的旧面板不会装回来。首次安装、卸载后重装或修复不完整的上一版，都不会留下可用回滚点；旧的逐文件备份仍保留。
对于 Claude Code 2.1.346 的新插件安装，可选用 `bash install.sh --manage install plugin` 注册由本工具管理的用户级本地市场。此方式与上面的 GitHub 市场安装二选一。更新和回滚分别使用 `--manage update plugin` 和 `--manage rollback plugin`，完成后重启 Claude Code。外部管理的同名市场不会被接管。其他 CLI 版本继续由 Claude Code 管理插件。

用 `both` 代替 `main` 或 `plugin` 可依次处理两者。一个失败时保留另一个成功的结果，命令返回非零。主栏默认安装和 `--check` 不操作插件。

## 配置

在 `${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf` 中每行写一个设置。
从 1.5.0 起，新装和升级默认关闭状态页请求。需要服务告警时设置 `status_page = on`。下面的示例使用内置主题和 ASCII 图标。

```ini
theme = nord
glyphs = ascii
status_page = off
```

用 `bash tools/preview.sh` 比较风格。所有选项、窄屏降级和定时刷新见[配置指南](docs/CONFIGURATION.zh.md)。

## 缓存

可重建缓存放在私有临时目录。本地价格与当日用量另存于当前 Claude 配置目录的 `.cc-pills/`，见[查看和清除方法](docs/CONFIGURATION.zh.md#中转站计价)。详见[缓存路径、迁移和清理](docs/CONFIGURATION.zh.md#缓存)。

## 故障排查

先运行 `bash install.sh --check`，再运行 `bash tools/doctor.sh`。默认隐藏配置命令；有差异的副本仍会比较并报告，但不会执行（跳过其自述与冒烟）。仅在信任副本时使用 `--runtime`，它还会允许运行已安装的 `statusline-tokens.py` 探针。分享 `--verbose` 输出前请检查敏感信息。

### 故障场景与诊断结果

[按症状查找故障及修复建议](docs/TROUBLESHOOTING.zh.md) · [诊断结果表](docs/TROUBLESHOOTING.zh.md#故障场景与诊断结果)

## 目录

```
src/statusline-command.sh     主渲染器（bash）
src/statusline-tokens.py      transcript 聚合、速率、额度节奏、中转站账本
src/statusline-history.py     调价记录、预算时区和当日留存
src/statusline-theme.py       色板生成与对比度验收
src/subagent-statusline.sh    agent 面板里每个 subagent 的状态行（上游已弃用；保留到上游停用为止）
mods/agent-row/               替代 subagentStatusLine 的 AgentRow mod
.claude-plugin/               /plugin install 用的 marketplace 清单
config/                       用户示例配置
docs/                         DECISIONS.md（现行规则）、HISTORY.md（审查沿革）、index.html（介绍页）
GLOSSARY.md                   术语表：代码注释与 docs/DECISIONS.md 里的说法
tools/lib/install_files.py    安装暂存与回滚
tools/manage.py               `--manage` 统一入口：主栏与插件的更新和回滚
tools/release.py              发布前验证与标签推送
tools/preview.sh              并排预览
tools/doctor.sh               默认只读诊断（入口）
tools/doctor/*.sh             检查分组：环境 / 安装 / 缓存 / 数据来源
tools/lib/points_to.sh        install 与 doctor 共用的 settings 命令判定
tools/lib/scrub.sh            install 与 doctor 共用的凭据过滤
tools/lib/version.sh          install 与 doctor 共用的依赖版本比较（`ver_ge`）
tests/                        单元 + 金样 + 性质 + 对比度矩阵测试
.github/workflows/tests.yml   CI：macOS、Linux、bash 4.2、Python 3.9、jq 1.6 五个作业各跑全量，另有 ShellCheck 与独立插件测试
install.sh  run_tests.sh
```

## 测试

```bash
bash run_tests.sh              # 并行分片，8 核机器约 1 分钟；全隔离（不读线上缓存、不联网）
bash run_tests.sh tokens       # 单模块：render / tokens / accounting / theme / cache / subagent / freshness / install / doctor / parallel / infra / compat / state_files
claude plugin test mods/agent-row          # 本机 CLI 支持 plugin test 时，run_tests.sh 也会运行
UPDATE_GOLDEN=1 bash run_tests.sh render   # 有意改变渲染结果后更新金样
```

CI 在 macOS 与 `ubuntu-latest` 上都跑全量，另有三个作业分别把 PATH 里的 bash 换成源码编译的 4.2.0、把 python3 换成 3.9、把 jq 换成 1.6 再跑一遍。另有一项输入和账本测试，以及三项使用不同 Claude Code 版本和空配置的插件测试。Linux、bash 4.2、Python 3.9 与 jq 1.6 的实测结论见上面的兼容性矩阵；其中
「多进程并发写面板状态」用例在四个 ubuntu 作业上跳过——该 runner 的跨进程 `mkdir`
可见性异常，锁语义无法在那里验证；另有几个要求 `/bin/bash` 是 3.x 的用例也只在 macOS
上真跑（证据见 [docs/DECISIONS.md](docs/DECISIONS.md)）。

## 性能基准与发布

运行 `python3 -I tools/benchmark.py > benchmark.json`，每个场景采样 25 次。快速检查可加
`--samples 5 --rows 20000`。每周及手动触发的 benchmark 作业保存环境、提交、原始样本、中位数与 P95，
报告保留 90 天。请在相近硬件和负载下比较。结果错误会令基准作业失败，耗时变化不阻断发布。

推送 main 后，用已登录的 GitHub CLI 运行 `python3 -I tools/release.py` 预检。
九项必要作业通过后，加 `--publish` 创建并推送版本注解标签。

## 精度声明

`hit` 是主会话及子任务的缓存读取 token 占全部输入 token 的比例。缺少输入侧计数的消息不超过 5% 时，剔除它们再计算并加 `~` 前缀。缺口更大、无法剔除或分母为零时，改用带「进程」标记的进程级命中率；两者都不可用时隐藏。显式上报的零正常参与计算。

升级换了断点格式时（现为 v16），每个会话首次刷新会在后台从日志重建 token 统计。较大的会话可能需要几次刷新才能追平，本轮花费与预测随之重新开始。

token 计数、费用、本轮花费、命中率和额度节奏都是**客户端估算**。订阅模式显示 Claude Code 提供的等价费用。中转站使用本地标价，实际账单可能受代理折扣或倍率影响。今日金额覆盖当前 Claude 配置目录下可读的当日同类别（Claude 或第三方）会话，缺价或信息不完整时隐藏本地预算预测。

`+` 表示部分消息未定价，`?` 表示信息不完整，`*` 表示临时使用 Claude Code 的估算。全部缺价时显示「未定价」。详见[费用口径](docs/ACCOUNTING.zh.md)和[价格与回退配置](docs/CONFIGURATION.zh.md)。

## 许可

MIT，见 [LICENSE](LICENSE)。
