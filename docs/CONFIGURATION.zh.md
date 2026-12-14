# 配置与缓存

[返回安装说明](../README.zh.md#安装) · [配置与缓存](CONFIGURATION.zh.md) · [故障排查](TROUBLESHOOTING.zh.md)

`${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf`，每行 `键 = 值`，从不 source。从
[config/claude-statusline.conf.example](../config/claude-statusline.conf.example) 抄一份开始。

| 键 | 含义 |
|---|---|
| `theme` | `auto`（读 iTerm profile）或 `tokyonight` / `dracula` / `catppuccin` / `onedark` / `nord` |
| `pill_style`、`pill_chroma` | 胶囊风格与淡染彩度（`pill_chroma` 取 0–40，建议 ≤ 20） |
| `glyphs` | `nerd` 或 `ascii` |
| `warn_at`、`bad_at`、`ctx_warn`、`ctx_bad`、`crit_at` | 已用百分比阈值 |
| `safe_margin` | 预留给 Claude Code 自身边距的列数（默认 4） |
| `truncate_length` | 目录保留的末尾段数（默认 3） |
| `status_page` | 从 1.5.0 起，升级和新装均默认 `off`。`on` 在后台刷新时请求 status.claude.com，间隔约一分钟，忽略 `.curlrc`。`off` 关闭请求及显示 |
| `cost_source` | 中转站默认 `local`，设为 `ccswitch` 手动切回旧版只读账本 |
| `daily_budget_usd` | 本地每日预算，正数，最多六位整数和两位小数。默认不设置 |
| `model_price` | 模型 ID 及五个非负单价，每项最多六位整数和九位小数。可重复配置 |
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

## 中转站计价

默认值无需写进配置。以下示例给本机所有项目合计设置 20 美元日预算，并为一个自定义模型设价。

```ini
cost_source = local
daily_budget_usd = 20
model_price = my-model,3,15,0.30,3.75,6
```

模型 ID 后五列依次是输入、输出、缓存读取、5 分钟写入、1 小时写入，单位为美元/百万 token。模型 ID 取自 Transcript 的 `message.model`。同名最后一行有效。修改价格会按新价格重算历史用量。用量不足以定价时见[费用口径](ACCOUNTING.zh.md)。

要恢复 1.3.0 的中转站计费，在同一配置文件将 `cost_source` 改为 `ccswitch`。仅此模式会读取 `~/.cc-switch/cc-switch.db`，并改用该库价格和供应商限额。改回 `local` 或删除该键即可恢复本地模式。切换后等待后台刷新，旧来源的金额和速率会隐藏。订阅模式不受影响。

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
