# cc-pills

Claude Code 的单行胶囊状态栏——响应式、缓存渲染，并且对「算不出来的东西」保持诚实。

[![tests](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml/badge.svg)](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml)

> 非官方项目，与 Anthropic 无关。「Claude」是 Anthropic, PBC 的商标。

```
 ccchat  main [+?]  Opus 5.5 high  ctx 42% 419k ↻1  5h 60% ↺2h26m out 1h42m
 7d 82% ↺2d3h out 1d1h  $17.54 $4.9/h  cache 20m hit 97.4% ↑30.1M ↓290k api 52m
```

（实际渲染为圆角胶囊 + 按组淡染底色，上面是宽度计算所依据的纯文本）

- **单行，按优先级降级。** 每项有从长到短的写法，以及它在「丢弃 / 缩短」序列里的位置；
  默认保留十项。某一步一次省出很多列后，被牺牲的项会按逆序恢复。
- **缓存渲染 + 后台刷新。** 同步路径调一次 `jq` 并读缓存。Git 缓存缺失时会立即读取仓库根目录和分支，
  工作区状态、transcript、色板和状态页在后台刷新。空闲的 Apple Silicon Mac 上典型耗时约 20 ms（大头是 bash 与 jq 的启动）。
- **七种胶囊风格，对比度验收。** `tint`（默认）/ `cool` / `jewel` / `glass` / `mono` /
  `pastel` / `tokyo-glass`。色板从当前 iTerm profile 生成，每一组「文字 × 胶囊」都过
  WCAG 对比度检查。
- **额度不只看百分比。** 用窗口均速与近期速率的 EWMA 外推「还要多久用完」；颜色只反映
  现状，预测只用来提醒。
- **中转站（CC Switch）账本。** 订阅显示标价估算的等价价值；中转站显示账本 + 尚未入账的
  尾部，有未计价消息时以 `+` 表示下限。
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
| Linux（GNU coreutils） | 是 | Debian 12（bash 5.2 / Python 3.11）全量测试通过；CI 跑全量（并发写面板状态与 5 个 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；无 iTerm profile 时用内置主题 |
| bash 4.2–4.4 | 是 | CI 在每次推送 main 与每个 PR 时，用源码编译的 bash 4.2.0 跑全量（并发写面板状态与 5 个 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；4.3 / 4.4 未单独跑。历史上修过 4.2 的空格式 `printf -v` 与秒级 `-nt` 两个差异 |
| BSD `stat` / `mktemp` | 是 | `mktemp` 模板带 6 个 X，原子 `mv` |
| `TMPDIR` 未设置 / 带尾斜杠 / 含空格与中文 | 是 | 归一后落到同一个私有根 |
| python3 ≥ 3.9 | 是 | CI 在 Python 3.9 上跑全量（并发写面板用例与 5 个 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；低于 3.9 安装会拒绝，doctor 报 FAIL |
| jq 1.6 | 是 | Debian 12 / Ubuntu 22.04 自带的版本，CI 单独一个作业跑全量（并发写面板用例与 5 个 system-bash-3.2 用例除外，后者只在 macOS 上真跑）。1.7 才放宽对象字面量语法，1.6 对 `{k: $n + 1}` 直接报语法错误 |

## 缓存

主栏与 subagent 面板共用同一个每用户私有目录 `${TMPDIR:-/tmp}/claude-sl-<uid>`
（目录 0700、文件 0600）：色板、git、token、状态页、刷新锁，以及面板的速率状态。
读取前校验「属于本人、是普通文件、不是符号链接」——符号链接一律不跟随；写入一律
`mktemp`（O_EXCL）+ 原子 `mv`，Python 侧用 `mkstemp` + `os.replace`。

| 变量 | 作用 | 生命周期 |
|---|---|---|
| `CLAUDE_SL_TMP=<目录>` | 整体换根（预览 / 测试用），目录必须已存在且属于本人，渲染不代为创建 | 由调用方负责，**不做**自动清理 |
| `CLAUDE_SUBAGENT_SL_STATE=<文件>` | 只覆盖面板状态文件，优先级高于 `CLAUDE_SL_TMP` | 由调用方负责 |

**自动清理**：默认根里 30 天没动过的 token 缓存、跳过标记、git 缓存与残留临时文件，
由后台刷新每天清一次。会话状态（`claude-statusline-*.json`，躲开整段重扫的断点）另加一道
条件：只有它记录里的 transcript 全部不存在时才删；已结束会话留下的空刷新锁或仅含超龄
`owner` 的刷新锁目录同样 30 天后删（删掉 `owner` 后当轮 `rmdir`）。用 `find -maxdepth 1`
（仅对 `claude-sl-lock-*/owner` 查到深度 2），不递归任意子目录、不跟随符号链接，不碰色板、
状态页与面板状态。阈值写死 30 天，不提供配置项。

**迁移**：旧版写在 `/tmp` 的本会话 token / 跳过标记 / 会话状态在首次刷新时搬入；旧的面板
状态不迁移（只有速率基线，丢失代价是一帧）。**回滚**：删掉整个缓存目录即回到冷启动，
下一轮自动重建；显式 `CLAUDE_SL_TMP` 删掉后需自己重建（doctor 会报 FAIL）。

## 安装

```bash
git clone https://github.com/LightYourJourney/cc-pills.git
cd cc-pills
bash install.sh --with-conf
```

`install.sh` 把脚本复制到 `${CLAUDE_CONFIG_DIR:-$HOME/.claude}`（面板脚本在
`--with-subagent` 或之前装过时），并检查 `settings.json` 中的命令。安装器不会改写 `settings.json`。请将下面的 `statusLine` 合入现有配置。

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
subagent 一行，内容不变（描述 · 模型 · effort · tok 与实测增速 · ctx 剩余 · 时长），
数据直接来自引擎的 `AgentInfo`，不再解析 transcript、不再有共享状态与锁。需要
Claude Code ≥ 2.1.330（更早的版本没核实过有没有 `AgentRow`）。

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
`--uninstall` 删除线上副本（与仓库当前版本不同时拒绝删除，加 `--force` 可删除这些副本）。
安装和卸载都拒绝把仓库的 `src/` 当作安装目录，符号链接和 `--force` 也不例外。

## 配置

`${XDG_CONFIG_HOME:-~/.config}/claude-statusline.conf`，每行 `键 = 值`，从不 source。从
[config/claude-statusline.conf.example](config/claude-statusline.conf.example) 抄一份开始。

| 键 | 含义 |
|---|---|
| `theme` | `auto`（读 iTerm profile）或 `tokyonight` / `dracula` / `catppuccin` / `onedark` / `nord` |
| `pill_style`、`pill_chroma` | 胶囊风格与淡染彩度（`pill_chroma` 取 0–40，建议 ≤ 20） |
| `glyphs` | `nerd` 或 `ascii` |
| `warn_at`、`bad_at`、`ctx_warn`、`ctx_bad`、`crit_at` | 已用百分比阈值 |
| `safe_margin` | 预留给 Claude Code 自身边距的列数（默认 4） |
| `truncate_length` | 目录保留的末尾段数（默认 3） |
| `status_page` | `on` 在后台刷新时请求 status.claude.com，间隔约一分钟，忽略 `.curlrc`。`off` 关闭请求及显示 |
| `step = drop/shrink <项>` | 第一条有效的 `step` 会替换默认序列，后续步骤按配置顺序执行 |

窄屏下，隐藏主项会同时隐藏依赖它的数值。例如 `step = drop ctx` 会连同上下文 token 数和压缩次数一起隐藏。没有可用列宽时保留完整内容。

状态栏只在 Claude Code 有事件时重跑，空闲时 `cache` 倒计时和 `5h` / `7d` 的重置时间会停在
上一帧。Claude Code 自己的设置 `refreshInterval`（秒，最小 1）可以按固定间隔重跑：

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"",
    "refreshInterval": 30
  }
}
```

状态页请求和 Python 助手都在后台刷新。

在 iTerm 里并排预览：

```bash
bash tools/preview.sh                 # 默认四种
bash tools/preview.sh tint tokyo-glass
```

预览使用 `src/` 和独立缓存目录，不碰线上会话的缓存。预热时关闭状态页请求，告警场景使用内置数据。

## 故障排查

默认逐一核对主栏和面板脚本，内容一致时使用仓库内相同的代码运行检查。主栏有差异时跳过模拟渲染。
仅在确认信任本机脚本后使用 `bash tools/doctor.sh --runtime`。该选项允许执行修改过的脚本，无法保证它只读。

状态栏少了一项、整行无色、或者干脆不显示时，先跑诊断。它不改写你的配置 / 缓存 / 数据库
内容，不联网，不打印环境变量全集；`settings.json` 里的命令行会先抹掉凭据再显示（`install.sh`
同样）：令牌前缀（`sk-…` / `ghp_…` / `AKIA…` / `AIza…` / `hf_…` 等）、名字像 key / token /
password / pass / pwd / secret 的变量、参数与 JSON / YAML / Python 键（`PWD` / `OLDPWD` 是路径，保留）、
URL 凭据与 query 参数、`curl -u 用户:密码`（含 `-su` / `-fsSLu` 这类合并写法）、API key、`Authorization` 与
`Cookie` 请求头、`Bearer` / `Basic` 值、`+=` 赋值、单横线 `-token` / `-password` / `-secret` / `-key` 后的值、
这类键下的数组值（抹成 `[***]`）。`KEY= bash x`（空值）不抹后面的词；JSON 里的 `{"Cookie": "…"}`、
`curl --cookie` / `-b`、`-apikey` / `-pass` / `-auth` 等其他单横线参数、嵌套数组不在覆盖范围内。
`sshpass -p` 和 `mysql -p密码` 也会过滤带引号或转义空格的密码。完整名单见 `docs/DECISIONS.md`。分享诊断结果前，请再检查一次敏感信息。
唯一的写是冒烟用的临时目录（跑完即删）；WAL 模式的 SQLite 只读打开时
可能生成 `-wal`/`-shm` 旁文件，与渲染脚本自己的读取方式相同。
macOS 自带的 `python3` 链接苹果的 SQLite，以只读方式打不开「WAL 模式、旁边没有 `-wal` 文件」的账本
（例如 CC Switch 关闭后旁文件被清掉；是否真会出现未经验证），中转站费用会悄悄回落成 `$x*`；诊断会识别这种情况并说明原因（打开 CC Switch，
或让非系统自带的 python 排在 PATH 前面）。

```bash
bash tools/doctor.sh                                      # 或 bash install.sh --doctor
bash tools/doctor.sh --transcript ~/.claude/projects/<项目>/<会话>.jsonl   # 连某个会话一起查
bash tools/doctor.sh --dir <项目目录>                     # git 相关检查按该目录做，默认 $PWD
```

首行是版本（已安装副本的；与仓库不同时两个都给），提 issue 时请带上。之后
每行一个结论：`[PASS] 分组/项  说明`，状态为 PASS / WARN / FAIL / SKIP / UNKNOWN
（UNKNOWN = 取决于运行时 stdin，命令行里无法判定；SKIP = 不适用），末行汇总。
退出码：0 无 FAIL；1 有 FAIL 或诊断模块无法加载；2 参数错误。需要处理时下方会给出可直接照做的「修：」。

| 症状 | 先看哪一项 |
|---|---|
| 整行为空 | `环境/jq`、`环境/bash`、`数据/stdin`（会在临时目录里用两份夹具各跑一次，要求输出不同、不含 stdin 原文，且包含 ctxin 与模型 / ctx% / 费用 / 目录中的任一项） |
| 只有文字、没有胶囊底色 | `缓存/色板`、`缓存/退避`、`环境/终端` |
| 少了 `$/h`、`hit`、`io`、`msgs`、`out` | `缓存/token`（超过 `TOK_STALE` 会丢弃派生项） |
| 少了分支 / 目录 | `环境/git`、`缓存/git` |
| 少了服务状态 | `缓存/状态页`（超过 `STATUS_STALE` 会隐藏） |
| 中转站显示 `$x*` | `数据/CCSwitch库`（只读打开，不改库） |
| 改了配置没生效 | `安装/配置文件`（认不出的键与非法值会被静默忽略） |
| 面板没有自定义行 | `安装/subagentStatusLine` |

诊断不会在正常渲染路径上被调用：状态栏的每次刷新都不会因此变慢。

### 故障场景与诊断结果

| 场景 | 期望状态 | 检查项 |
|---|---|---|
| 安装完整、配置合法 | 无 FAIL | 全部 |
| 脚本没装 | FAIL | `安装/副本-statusline-command.sh` |
| `statusLine` 没配 / 指向不存在 / 指向 `.bak` | FAIL | `安装/statusLine` |
| `settings.json` 缺失 / 不可读 / 不是普通文件 / 语法错误 | FAIL | `安装/settings.json` |
| `jq` 缺失 | FAIL | `环境/jq` |
| `python3` < 3.9 或缺失 | FAIL | `环境/python3` |
| `bash` < 4.2 且没有 ≥4.2 的替代 | FAIL | `环境/bash` |
| `bash` < 4.2 但有 ≥4.2 的替代（靠脚本换壳） | WARN | `环境/bash` |
| 线上副本与仓库不一致 | WARN | `安装/副本-*` |
| 配置里有不认识的键 / 非法值 / 写错的 `step` | WARN | `安装/配置文件` |
| 缓存目录权限不是 0700 | WARN | `缓存/权限` |
| 缓存根是符号链接（渲染不跟随） | FAIL | `缓存/根` |
| 面板状态权限不是 0600 / 不是普通文件 / 不属于本人 | WARN | `缓存/面板状态` |
| 色板缓存缺失 / 首行与配置不符 / `P_CTX` 非法 | WARN | `缓存/色板` |
| 检测到色板生成失败标记，提示退避仍有效或下次刷新可重试 | WARN | `缓存/退避` |
| 状态页缓存超过 10 分钟 / 格式损坏 / indicator 缺失或未知 / 不是普通文件 | WARN | `缓存/状态页` |
| token 缓存超过 15 分钟（按 `.ts` 或文件 mtime 计），且主会话、子任务或工作流的 transcript 近 15 分钟内有写入，或无法判断活跃度 | WARN | `缓存/token` |
| token 缓存不是当前格式版本（旧版留下的 / 被截断） | WARN | `缓存/token` |
| token 缓存是符号链接（会被忽略） | WARN | `缓存/token` |
| 刷新锁被普通文件 / 符号链接占住（下一轮先清掉再抢锁，能自愈） | WARN | `缓存/锁` |
| 刷新锁是非空目录且含 `owner` 之外的异常文件（不会自愈，后台刷新永久退出） | FAIL | `缓存/锁` |
| 面板锁路径被普通文件 / 符号链接占住（面板每轮会先清掉再抢锁，能自愈） | WARN | `缓存/面板锁` |
| 面板上次写回失败（含原因码、年龄；超过 1 天视为面板可能已停跑） | WARN | `缓存/面板锁` |
| 面板的写回失败标记不是普通文件（目录或符号链接，读不出原因） | WARN | `缓存/面板锁` |
| 缓存目录不可写 | FAIL | `缓存/后台刷新` |
| 显式 `CLAUDE_SL_TMP` 指向的目录不存在（渲染不会创建） | FAIL | `缓存/根` |
| 中转站模式但找不到 CC Switch 库 | WARN | `数据/CCSwitch库` |
| CC Switch 供应商不唯一 / 日限额值非法 / 当前供应商缺少可归属的 ID | WARN | `数据/CCSwitch库` |
| 日限额未设置（当前供应商唯一） | SKIP | `数据/CCSwitch库` |
| 订阅模式（不打开数据库） | SKIP | `数据/CCSwitch库` |
| 已安装副本答不出 `--facts`（旧版本，不执行；另有一条 `安装/副本-statusline-command.sh` WARN） | SKIP | `数据/stdin` |
| 已安装副本能答 `--facts`，但渲染坏掉（无输出、透传 stdin 或输出恒定） | FAIL | `数据/stdin` |
| 计费模式 | UNKNOWN | `数据/计费模式` |

退出码：0 = 无 FAIL；1 = 有 FAIL 或诊断模块无法加载；2 = 参数错误。

## 目录

```
src/statusline-command.sh     主渲染器（bash）
src/statusline-tokens.py      transcript 聚合、速率、额度节奏、中转站账本
src/statusline-theme.py       色板生成与对比度验收
src/subagent-statusline.sh    agent 面板里每个 subagent 的状态行（上游已弃用；保留到上游停用为止）
mods/agent-row/               替代 subagentStatusLine 的 AgentRow mod
.claude-plugin/               /plugin install 用的 marketplace 清单
config/                       用户示例配置
docs/                         DECISIONS.md（现行规则）与 HISTORY.md（审查沿革）
tools/preview.sh              并排预览
tools/doctor.sh               只读诊断（入口）
tools/doctor/*.sh             检查分组：环境 / 安装 / 缓存 / 数据来源
tools/lib/points_to.sh        install 与 doctor 共用的 settings 命令判定
tools/lib/scrub.sh            install 与 doctor 共用的凭据过滤
tools/lib/version.sh          install 与 doctor 共用的依赖版本比较（`ver_ge`）
tests/                        单元 + 金样 + 性质 + 对比度矩阵测试
.github/workflows/tests.yml   CI：macOS、Linux、bash 4.2、Python 3.9、jq 1.6 五个作业各跑全量，另有 shellcheck
install.sh  run_tests.sh
```

## 测试

```bash
bash run_tests.sh              # 并行分片，8 核机器约 1 分钟；全隔离（不读线上缓存、不联网）
bash run_tests.sh tokens       # 单模块：render / tokens / theme / cache / subagent / freshness / install / doctor / parallel / infra
claude plugin test mods/agent-row          # 本机 CLI 支持 plugin test 时，run_tests.sh 也会运行
UPDATE_GOLDEN=1 bash run_tests.sh render   # 有意改变渲染结果后更新金样
```

CI 在 macOS 与 `ubuntu-latest` 上都跑全量，另有三个作业分别把 PATH 里的 bash 换成源码编译的 4.2.0、把 python3 换成 3.9、把 jq 换成 1.6 再跑一遍。独立的 plugin 作业在空配置下用固定版本的 Claude Code 运行插件测试。Linux、bash 4.2、Python 3.9 与 jq 1.6 的实测结论见上面的兼容性矩阵；其中
「多进程并发写面板状态」用例在四个 ubuntu 作业上跳过——该 runner 的跨进程 `mkdir`
可见性异常，锁语义无法在那里验证；另有 5 个要求 `/bin/bash` 是 3.x 的用例也只在 macOS
上真跑（证据见 [docs/DECISIONS.md](docs/DECISIONS.md)）。

## 精度声明

`hit` 是主会话及子任务的缓存读取 token 占全部输入 token 的比例。分母为零，或有输入的消息缺少有效读取计数时，改用带「进程」标记的进程级命中率；两者都不可用时隐藏。显式上报的零正常参与计算。

升级到 v12 断点格式后，每个会话首次刷新时会在后台从日志重建 token 统计。较大的会话可能需要几次刷新才能追平。

token 计数、费用、`$/h`、命中率、额度节奏都是**客户端估算**，不是账单记录。中转站的账本来自 CC Switch 数据库（约 30 天保留），与它用量页同口径。
日限额要求唯一的当前供应商有可归属的 ID。无法归属时显示全体供应商的今日花费，隐藏日限额与预测。
账本明细和当日汇总按十进制相加，显示时才舍入到分。查不到价格或模型名超过 1024 个字符的未入账消息会让会话费用带上 `+`，表示下限。账本不可用时，会话费用显示 Claude Code 的估算值并标记 `*`，每小时费率暂时隐藏。

## 许可

MIT，见 [LICENSE](LICENSE)。
