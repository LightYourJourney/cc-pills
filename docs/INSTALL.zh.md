# 安装说明

[README](../README.zh.md) · [安装说明](INSTALL.zh.md) · [配置与缓存](CONFIGURATION.zh.md) · [故障排查](TROUBLESHOOTING.zh.md) · [English](INSTALL.md)

一般照 [README 的三步](../README.zh.md#安装)做就够了，这里写其余的细节。命令都在 `cc-pills` 文件夹里运行。

## 依赖

macOS 或 Linux，另外需要：

| | 版本 | 说明 |
|---|---|---|
| bash | ≥ 4.2 | macOS 自带 3.2，要 `brew install bash`。状态栏和安装器会自己到 `/opt/homebrew/bin`、`/usr/local/bin`、`/usr/bin` 找新版来用 |
| jq | ≥ 1.6 | Debian 12 / Ubuntu 22.04 自带的就是它 |
| python3 | ≥ 3.9 | |
| git | 可选 | 没有时不显示分支与目录状态两项 |
| curl | 可选 | 只在 `status_page = on` 时使用 |
| 胶囊两端的字形 | | iTerm2：在 Settings → Profiles → Text 勾选 *Use built-in Powerline glyphs*。其他终端：用 Nerd Font 字体。都没有就设 `glyphs = ascii`，两端是直角 |

macOS 上的 iTerm2 支持读取终端配色，其他终端使用内置主题。主栏不需要 CC Switch 或 AgentRow 插件；测过的 Claude Code 与 CC Switch 版本见[外部依赖兼容性矩阵](COMPATIBILITY.md)。

## 安装器的选项

| 命令 | 作用 |
|---|---|
| `bash install.sh --configure` | 首次安装：复制脚本，并在 `settings.json` 里加上 `statusLine` |
| `bash install.sh` | 只复制脚本。`git pull` 之后用它更新 |
| `bash install.sh --with-conf` | 复制脚本，并生成 `claude-statusline.conf`，全部设置都先注释掉。已有的文件不动 |
| `bash install.sh --check` | 比较安装的副本与这个文件夹是否一致，并检查 `settings.json` 会不会运行它们。不改任何文件 |
| `bash install.sh --uninstall` | 删除副本。与这个文件夹不同的（手改过，或 `git pull` 后没重装）保留，其余照删，退出码 1；全部删除加 `--force` |
| `bash install.sh --manage …` | 更新或回滚主栏与插件，见[下文](#更新与回滚) |
| `bash install.sh --with-subagent` | 同时安装[旧的 bash 面板](#旧的-bash-面板) |
| `bash install.sh --verbose` | 附带显示 `settings.json` 里的命令，凭据已过滤。分享输出前仍要自己看一遍 |
| `bash install.sh --doctor` | 与 `bash tools/doctor.sh` 相同 |

## 安装器改动哪些文件

- **脚本**放在 `~/.claude`，设了 `CLAUDE_CONFIG_DIR` 就放在那个目录。它们是副本：只 `git pull` 不会生效，要重新运行安装器。
- **备份**：手改过的脚本在换掉之前先另存在旁边，文件名是 `<原名>.bak.<时间>.<随机后缀>`。这个仓库的 Git 历史里有的版本不另存；没有 Git 时，凡是有变化的都存。没有程序会读这些文件，随时可以删。回滚用的是另一份 `.cc-pills-previous.json`，只存上一版。
- **`settings.json`** 只有 `--configure` 会写，而且只在没有 `statusLine` 时写。旧文件存为 `settings.json.bak.<随机后缀>`，权限不变。已经指向安装副本的 `statusLine` 原样保留。配的是别的命令、文件是符号链接或不是合法 JSON 时，安装器什么都不复制就停下。
- **要么全部换好，要么不换**：替换某个脚本失败时，已经换掉的都会恢复。如果连恢复也失败，请留着提示里的恢复目录。断电或强制终止可能打断恢复。
- **`--with-conf`** 在替换脚本之前先建好配置文件，建不了就停下。安装失败时，只删除本次新建而且没人改过的配置文件。
- 脚本目录和新建配置所在的文件系统需支持硬链接。安装器不会把仓库自己的 `src/` 当作安装目录，经过符号链接或加 `--force` 也不行。

## 手工加设置

`settings.json` 是符号链接时（例如指向 dotfiles 仓库）要手工加。先运行 `bash install.sh`，再把下面这段加进那个文件：

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"",
    "refreshInterval": 2
  }
}
```

有了 [`refreshInterval`](CONFIGURATION.zh.md#定时刷新)，Claude Code 空闲时倒计时和高亮也会继续走。

## 更新与回滚

```bash
git pull && bash install.sh
bash install.sh --manage rollback main
```

`main` 指主栏，与插件相对，不是 Git 分支。`bash install.sh --manage update main` 与 `bash install.sh` 作用相同。回滚恢复上一次更换前的完整普通文件副本，配置不变。安装的脚本被手改过时会停止。已删除的旧面板不会装回来。首次安装、卸载后重装或修复不完整的上一版，都不会留下可用的回滚点。回滚之后，运行 `bash install.sh` 又会换回新版。

`--manage` 后面可以写 `main`、`plugin` 或 `both`。用 `both` 时一个失败不影响另一个，命令返回非零。不带 `--manage` 的安装和 `--check` 只管脚本。

## subagent 面板

### AgentRow 插件

```
/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills
```

每个 subagent 一行：描述 · 模型与 effort · tok 与实测增速 · ctx 剩余 · 时长。描述不加色、最醒目，其余次一级或弱化，增速青色、`ctx` 标签绿色；
剩余低于 30% 黄、低于 10% 红加粗，低于 20% 带 `⚠`；`[failed]` / `[error]` 标签红，`[waiting]` / `[pending]` 黄。只用终端自己的 16 色与 dim，深色浅色主题都能用。
插件画在 Claude Code 的 `AgentRow` 渲染点，数据直接来自 Claude Code，不解析 transcript，没有共享状态与锁。需要 Claude Code ≥ 2.1.330（更早的版本没核实过有没有 `AgentRow`）。

更新时在终端里运行下面两条，再重启 Claude Code：

```bash
claude plugin marketplace update cc-pills
claude plugin update cc-pills-agent-row@cc-pills
```

Claude Code 2.1.346 上新装插件，也可以改用 `bash install.sh --manage install plugin`：它注册一个由本工具管理的用户级本地市场，
之后能用 `--manage update plugin` 和 `--manage rollback plugin`，完成后重启 Claude Code。两种装法选一种。不是它建的同名市场不会动。其他版本由 Claude Code 自己管理插件。

### 旧的 bash 面板

> **已被上游弃用。** Claude Code 2.1.330–2.1.332 的提示原文是
> `subagentStatusLine is deprecated in favor of mods and will stop working in a future
> release`，每个会话警告一次，官方文档也已删掉这一节。脚本本身照常工作，保留到上游真正停用为止（只修 bug、不加功能）。

只有 Claude Code < 2.1.330，或想继续用它时才装。运行 `bash install.sh --with-subagent`，并加入：

```json
{
  "subagentStatusLine": { "type": "command",
                          "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh\"" }
}
```

内容与插件相同，不加色。装过之后，`bash install.sh` 会一起更新它。

两个面板二选一。换用插件时，从 `settings.json` 删掉 `subagentStatusLine`，并删掉 `~/.claude/subagent-statusline.sh`；
`--check` 以这个文件为准，留着会报「面板脚本已安装但未配置」。

两个面板都会按列宽缩减描述。尾段自身超宽时也会逐步隐藏较次要的指标，优先保留上下文警告和任务状态。

## 支持的系统

| 环境 | 支持 | 说明 |
|---|---|---|
| macOS + Homebrew bash 5.x | 是 | 主目标 |
| macOS 自带 `/bin/bash` 3.2 | 换壳 | 找 `/opt/homebrew/bin/bash` 等位置的 ≥4.2 重跑。找不到时状态栏退化成最简行，安装器拒绝安装 |
| Linux（GNU coreutils） | 是 | Debian 12（bash 5.2 / Python 3.11）全量测试通过；CI 跑全量（并发写面板状态与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；无 iTerm profile 时用内置主题 |
| bash 4.2–4.4 | 是 | CI 在每次推送 main 与每个 PR 时，用源码编译的 bash 4.2.0 跑全量（并发写面板状态与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；4.3 / 4.4 未单独跑。历史上修过 4.2 的三个差异：空格式 `printf -v`、秒级 `-nt`、`set -u` 下展开空数组 |
| BSD `stat` / `mktemp` | 是 | `mktemp` 模板带 6 个 X，原子 `mv` |
| `TMPDIR` 未设置 / 带尾斜杠 / 含空格与中文 | 是 | 归一后落到同一个私有根 |
| python3 ≥ 3.9 | 是 | CI 在 Python 3.9 上跑全量（并发写面板用例与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）；低于 3.9 安装会拒绝，doctor 报 FAIL |
| jq 1.6 | 是 | Debian 12 / Ubuntu 22.04 自带的版本，CI 单独一个作业跑全量（并发写面板用例与 system-bash-3.2 用例除外，后者只在 macOS 上真跑）。1.7 才放宽对象字面量语法，1.6 对 `{k: $n + 1}` 直接报语法错误 |
