# 配置与缓存

[README](../README.zh.md) · [安装说明](INSTALL.zh.md) · [配置与缓存](CONFIGURATION.zh.md) · [故障排查](TROUBLESHOOTING.zh.md)

`${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf`，每行 `键 = 值`，从不 source。从
[config/claude-statusline.conf.example](../config/claude-statusline.conf.example) 抄一份开始。

| 键 | 含义 |
|---|---|
| `theme` | `auto`（读 iTerm profile）或 `tokyonight` / `dracula` / `catppuccin` / `onedark` / `nord` |
| `pill_style`、`pill_chroma` | 胶囊风格与淡染彩度（`pill_chroma` 取 0–40，建议 ≤ 20） |
| `glyphs` | `nerd` 或 `ascii` |
| `gauge` | `on`（默认）或 `off`。`ctx`、`5h`、`7d` 和日预算 / 网关限额胶囊的底色从左填到已用百分比，总宽不变，其余胶囊不变。日预算与网关限额同在一个胶囊时，按已用比例更高的那个填。`5h`、`7d` 里另有一个带下划线的字符，标出窗口时间过了多少：液位越过它，说明用得比时间快。缓存快过期时出现的黄色 `cache` 胶囊也画液位，方向相反、只用灰色深浅：刚出现时接近满，到期时退到空；已过期（红色）的 cache 仍是纯色 |
| `motion` | `on`（默认）或 `off`。百分比进入强红（≥ `crit_at`，或额度预计很快用完）时已填部分缓慢呼吸；百分比跨过阈值（升降都算）时该数字反显 6 秒；本轮花费（`+$1.84`）还在涨时用费用胶囊的颜色，停涨约 10 秒后变灰。跨档提示会为每个会话多写一个很小的状态文件。`off` 完全静止、不写文件。反显和呼吸要靠之后再刷新一帧才会收尾，所以依赖下面的 `refreshInterval`，没设时停在最后一帧；间隔恰为 4 的倍数时呼吸每次落在同一拍，看上去不动 |
| `warn_at`、`bad_at`、`ctx_warn`、`ctx_bad`、`crit_at` | 已用百分比阈值 |
| `safe_margin` | 预留给 Claude Code 自身边距的列数（默认 4） |
| `truncate_length` | 目录保留的末尾段数（默认 3） |
| `status_page` | 从 1.5.0 起，升级和新装均默认 `off`。`on` 在后台刷新时请求 status.claude.com，间隔约一分钟，忽略 `.curlrc`。`off` 关闭请求及显示 |
| `cost_source` | 中转站默认 `local`，设为 `ccswitch` 手动切回旧版只读账本 |
| `daily_budget_usd` | 本地每日预算，正数，最多六位整数和两位小数。默认不设置 |
| `model_price` | 模型 ID 及五个非负单价，每项最多六位整数和九位小数。可重复配置 |
| `step = drop/shrink <项>` | 第一条有效的 `step` 会替换默认序列，后续步骤按配置顺序执行。本轮花费的项名是 `turn`，旧名 `rate` 仍可用 |

窄屏下，隐藏主项会同时隐藏依赖它的数值。例如 `step = drop ctx` 会连同上下文 token 数和压缩次数一起隐藏。没有可用列宽时保留完整内容。

在 iTerm 里并排预览：

```bash
bash tools/preview.sh
bash tools/preview.sh tint tokyo-glass
```

第一条显示五种风格，第二条只显示列出的几种。预览里固定关闭动效。

预览使用 `src/` 和独立缓存目录，不碰线上会话的缓存。预热时关闭状态页请求，告警场景使用内置数据。

## 定时刷新

状态栏只在 Claude Code 有事件时重跑，空闲时 `cache` 倒计时和 `5h` / `7d` 的重置时间会停在
上一帧。Claude Code 在 `settings.json` 里有一项 `refreshInterval`（秒，最小 1），可以按固定间隔重跑。
`install.sh --configure` 加 `statusLine` 时写的是 2；你的 `statusLine` 里没有这一项的话，手工加上：

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"",
    "refreshInterval": 2
  }
}
```

每个开着的会话都按这个间隔运行脚本，空闲时也一样。想省电就调大，倒计时和高亮的变化会随之变慢。状态页请求和 Python 助手都在后台刷新。

## 中转站计价

默认值无需写进配置。以下示例给本机所有项目设置 20 美元日预算（Claude 与第三方模型分开合计，各自对照这个数），并为一个自定义模型设价。

```ini
cost_source = local
daily_budget_usd = 20
model_price = my-model,3,15,0.30,3.75,6
```

模型 ID 后五列依次是输入、输出、缓存读取、5 分钟写入、1 小时写入，单位为美元/百万 token。两个价格设置的模型 ID 都可以直接用 Transcript 的 `message.model`。末尾 `[1m]` 标记不另立价格，可以保留也可以省略。同名最后一行有效。未注明生效时间的改价从后台首次检测到变化时算起。用量不足以定价时见[费用口径](ACCOUNTING.zh.md)。

已知生效时间时可补录多条 `model_price_at`，时间须带 `Z` 或 UTC 偏移。例如以下配置把模型输入单价从 2 调到 3。相同模型、同一生效秒以最后一条明确记录为准。日期不存在的行会被忽略，`--doctor` 会指出。可以只保留 `model_price_at`：删掉 `model_price` 后，新用量按已生效的最新一条计价。

```ini
budget_timezone = Asia/Taipei
model_price_at = 2026-12-01T00:00:00+08:00,my-model,2,15,0.30,3.75,6
model_price_at = 2026-12-14T14:00:00+08:00,my-model,3,15,0.30,3.75,6
```

首次本地计费会保存系统时区，可用 IANA 名称覆盖。系统无法提供时区名时保存当时的 UTC 偏移。删掉 `budget_timezone` 后仍用已保存的时区，`clear-prices` 也不清除它；要换回系统时区，把它的 IANA 名称写进 `budget_timezone`。已检测到的价格历史会保留，移除配置行不会擦除旧版记录。内置价和自定义价均可导出，`explicit` 表示手动指定时间，`observed` 表示检测时间。

```bash
sl="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"
bash "$sl" --history prices
bash "$sl" --history prices > prices-backup.json
bash "$sl" --history clear-day
bash "$sl" --history clear-prices
```

最后两条分别清除当日留存或历史单价，并使相关缓存失效。仍可读的日志与当前配置会在下一次刷新时重新导入。清除后无法恢复已删除日志的费用或未备份的旧价格。

旧版本若通过 `projects` 或会话目录的符号链接计入了其他配置的日志，已记下的金额可能留到预算日结束；新扫描不会再次跟随这些链接。若要立刻重算，请在受影响配置的 `CLAUDE_CONFIG_DIR`（如有也带上 `CLAUDE_SL_TMP`）下运行 `--history clear-day`。它也会清除已删除日志所保留的费用；若当天还要保留这些费用，请等预算日结束。
记录位于 `${CLAUDE_CONFIG_DIR:-~/.claude}/.cc-pills/`，目录 0700，文件 0600。显式 `CLAUDE_SL_TMP` 将数据隔离到 `$CLAUDE_SL_TMP/usage/`，自定义 `CLAUDE_CONFIG_DIR` 时是 `$CLAUDE_SL_TMP/profile-<digest>/usage/`。配置文件本身依然由 XDG 用户目录共享。

要恢复 1.3.0 的中转站计费，在同一配置文件将 `cost_source` 改为 `ccswitch`。仅此模式会读取 `~/.cc-switch/cc-switch.db`，并改用该库价格和供应商限额。改回 `local` 或删除该键即可恢复本地模式。切换后旧来源的金额立即隐藏，后台刷新后显示新来源的；本轮花费从下一次提问重新开始。订阅模式不受影响。

## 缓存

自定义 Claude 配置目录会给缓存根加独立的路径摘要：`${TMPDIR:-/tmp}/claude-sl-<uid>-profile-<digest>`（显式 `CLAUDE_SL_TMP` 时为 `$CLAUDE_SL_TMP/profile-<digest>`）。主栏与 subagent 面板共用同一个每用户私有目录 `${TMPDIR:-/tmp}/claude-sl-<uid>`
（目录 0700、文件 0600）：色板、git、token、状态页、刷新锁，以及面板的速率状态。
读取前校验「属于本人、是普通文件、不是符号链接」——符号链接一律不跟随；写入一律
`mktemp`（O_EXCL）+ 原子 `mv`，Python 侧用 `mkstemp` + `os.replace`。

| 变量 | 作用 | 生命周期 |
|---|---|---|
| `CLAUDE_SL_TMP=<目录>` | 整体换根（预览 / 测试用），目录必须已存在且属于本人，渲染不代为创建 | 由调用方负责，**不做**自动清理 |
| `CLAUDE_SUBAGENT_SL_STATE=<文件>` | 只覆盖面板状态文件，优先级高于 `CLAUDE_SL_TMP` | 由调用方负责 |

**自动清理**：默认根里 30 天没动过的 token 缓存、跳过标记、git 缓存与残留临时文件，
由后台刷新每天清一次。会话状态（`claude-statusline-*.json`，躲开整段重扫的断点）另加一道
条件：只有它记录里的 transcript 全部不存在时才删（配套的小文件 `claude-sl-vol-*.json` 一并删，30 天没动过也删）；已结束会话留下的空刷新锁或仅含超龄
`owner` 的刷新锁目录同样 30 天后删（删掉 `owner` 后当轮 `rmdir`）。用 `find -maxdepth 1`
（仅对 `claude-sl-lock-*/owner` 查到深度 2），不递归任意子目录、不跟随符号链接，不碰色板、
状态页与面板状态。阈值写死 30 天，不提供配置项。

**迁移**：旧版写在 `/tmp` 的本会话 token / 跳过标记 / 会话状态在首次刷新时搬入；旧的面板
状态不迁移（只有速率基线，丢失代价是一帧）。**回滚**：删掉整个缓存目录即回到冷启动，
下一轮自动重建；显式 `CLAUDE_SL_TMP` 根删掉后需自己重建（doctor 会报 FAIL）；自定义 `CLAUDE_CONFIG_DIR` 时，根存在且安全的 `profile-<digest>` 子目录会在首次刷新创建。
