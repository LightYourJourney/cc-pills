# cc-pills

[介绍页（英文）](https://lightyourjourney.github.io/cc-pills/) · [安装](#安装) · [常用设置](#配置) · [故障排查](docs/TROUBLESHOOTING.zh.md) · [测试](#测试) · [English](README.md)

Claude Code 的单行胶囊状态栏——响应式、缓存渲染，并且对「算不出来的东西」保持诚实。

[![tests](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml/badge.svg)](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml)

> 非官方项目，与 Anthropic 无关。「Claude」是 Anthropic, PBC 的商标。

![状态栏的四种状态：平常、额度过半、跨过阈值时的反显、告急](docs/images/pills.png)

从上到下：平常；额度过半，开始显示重置时间与 7 天限额；跨过阈值时反显 6 秒，同时缓存快过期；告急，并给出预计多久用完。图中数字是示例。

## 安装

**1. 运行这三条命令**（macOS，需要先装 [Homebrew](https://brew.sh)）：

```bash
brew install bash jq python
git clone https://github.com/LightYourJourney/cc-pills.git
bash cc-pills/install.sh --configure
```

Linux 上把第一条换成系统的包管理器，例如 `sudo apt install jq python3 git`。

**2. 让终端画出胶囊两端的圆角。**

- **iTerm2**：打开 Settings → Profiles → Text，勾选 *Use built-in Powerline glyphs*
  （中文界面是「设置 → 配置文件 → 文本」里的「使用内置 Powerline 字形」）。
- **其他终端**要用 [Nerd Font](https://www.nerdfonts.com/) 字体。macOS 上运行 `brew install font-fira-code-nerd-font` 装一种，
  再到终端的字体设置里选 *FiraCode Nerd Font*。
- **不想换字体**，就运行 `mkdir -p ~/.config && echo 'glyphs = ascii' >> ~/.config/claude-statusline.conf`，胶囊两端会变成直角。

**3. 重启 Claude Code。** 状态栏先显示纯文字，约两秒后变成胶囊。

安装器把脚本复制到 `~/.claude`，并在 `~/.claude/settings.json` 里加上 `statusLine`，改之前先备份这个文件。
如果已经配了别的状态栏，它会停下来，什么都不改。想换过来，就删掉原来的 `statusLine`（以后可能还要用的话先另存一份），再运行一次最后那条命令。
`cc-pills` 文件夹不要删，更新时还要用。

显示不对时，运行 `bash cc-pills/tools/doctor.sh`。它不改动任何东西，会在每个问题下面写出修法（`修：`）；最后一行是「结论：全部通过」就没有问题。

### 更新、回滚与卸载

在 `cc-pills` 文件夹里运行：

| | |
|---|---|
| 更新 | `git pull && bash install.sh` |
| 退回上次更新之前的版本 | `bash install.sh --manage rollback main`（`main` 指主栏，不是 Git 分支） |
| 卸载 | `bash install.sh --uninstall`，再从 `~/.claude/settings.json` 删掉 `statusLine` |

开着的会话会自己换到新版本。安装器的全部选项、备份了什么、怎样手工加设置、支持哪些系统，见[安装说明](docs/INSTALL.zh.md)。

### subagent 面板（可选）

`cc-pills-agent-row` 插件为每个运行中的 subagent 显示一行：模型、token、增速、ctx 剩余和时长。需要 Claude Code 2.1.330 或更新的版本。
在 Claude Code 的提示符里运行：

```
/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills
```

显示的内容、怎样更新，以及旧的 bash 面板，见[安装说明](docs/INSTALL.zh.md#subagent-面板)。

## 功能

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
  同一账号的各个会话共用 5h / 7d 读数，闲置的会话不会停在旧的百分比上。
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

设计原因与历次裁定见 [docs/DECISIONS.md](docs/DECISIONS.md)。

## 配置

每项设置都有默认值，配置文件可以没有。想改的话，新建 `~/.config/claude-statusline.conf`
（设了 `XDG_CONFIG_HOME` 就放在那个目录里），每行写一项，例如 `pill_style = tokyo-glass`，不用重启就会生效。影响外观的几项：

| 设置 | 取值 |
|---|---|
| `pill_style` | `tint`（默认）、`cool`、`jewel`、`glass`、`mono`、`pastel`、`tokyo-glass` |
| `theme` | `auto`（默认：iTerm2 里取当前 profile 的配色，其他终端用 `tokyonight`）、`tokyonight`、`dracula`、`catppuccin`、`onedark`、`nord` |
| `glyphs` | `nerd`（默认）或 `ascii`：胶囊两端是直角，不需要特殊字体 |

`bash tools/preview.sh` 并排预览五种风格，想看别的就写上名字，例如 `bash tools/preview.sh mono pastel`。
全部设置、窄屏降级和定时刷新见[配置指南](docs/CONFIGURATION.zh.md)，[示例文件](config/claude-statusline.conf.example)里逐项写了说明。

默认不联网。设置 `status_page = on` 之后，才会约每分钟查询一次 Anthropic 的状态页。

## 缓存

可重建缓存放在私有临时目录。本地价格与当日用量另存于当前 Claude 配置目录的 `.cc-pills/`，见[查看和清除方法](docs/CONFIGURATION.zh.md#中转站计价)。详见[缓存路径、迁移和清理](docs/CONFIGURATION.zh.md#缓存)。

## 故障排查

`bash tools/doctor.sh` 检查依赖、安装、缓存和数据来源，在每个问题下面写出修法。
也可以[按症状查找](docs/TROUBLESHOOTING.zh.md)，或查[每种结果的含义](docs/TROUBLESHOOTING.zh.md#故障场景与诊断结果)。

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
docs/                         INSTALL.zh.md 等说明、DECISIONS.md（现行规则）、HISTORY.md（审查沿革）、index.html（介绍页）
GLOSSARY.md                   术语表：代码注释与 docs/DECISIONS.md 里的说法
tools/lib/install_files.py    安装暂存与回滚
tools/manage.py               `--manage` 统一入口：主栏与插件的更新和回滚
tools/release.py              发布前验证与标签推送
tools/preview.sh              并排预览
tools/doctor.sh               默认只读诊断（入口）
tools/doctor/*.sh             检查分组：环境 / 安装 / 缓存 / 数据来源
tools/lib/points_to.sh        install 与 doctor 共用的 settings 命令判定
tools/lib/scrub.sh            install 与 doctor 共用的凭据过滤
tools/lib/version.sh          install 与 doctor 共用的版本比较，以及查找新版 bash
tests/                        单元 + 金样 + 性质 + 对比度矩阵测试
.github/workflows/tests.yml   CI：macOS、Linux、bash 4.2、Python 3.9、jq 1.6 五个作业各跑全量，另有 ShellCheck 与独立插件测试
install.sh  run_tests.sh
```

## 测试

| 命令 | 运行什么 |
|---|---|
| `bash run_tests.sh` | 全部测试。并行分片，8 核机器约 1 分钟；全隔离（不读线上缓存、不联网） |
| `bash run_tests.sh tokens` | 单个模块：render / tokens / accounting / theme / cache / subagent / freshness / install / doctor / parallel / infra / compat / state_files |
| `claude plugin test mods/agent-row` | 插件的测试。本机 CLI 支持 `plugin test` 时，`run_tests.sh` 也会运行 |
| `UPDATE_GOLDEN=1 bash run_tests.sh render` | 有意改变渲染结果后更新金样 |

CI 在 macOS 与 `ubuntu-latest` 上都跑全量，另有三个作业分别把 PATH 里的 bash 换成源码编译的 4.2.0、把 python3 换成 3.9、把 jq 换成 1.6 再跑一遍。另有一项输入和账本测试，以及三项使用不同 Claude Code 版本和空配置的插件测试。Linux、bash 4.2、Python 3.9 与 jq 1.6 的实测结论见[支持的系统](docs/INSTALL.zh.md#支持的系统)；其中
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
