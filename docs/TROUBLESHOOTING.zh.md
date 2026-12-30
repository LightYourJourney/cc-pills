# 故障排查

[README](../README.zh.md) · [安装说明](INSTALL.zh.md) · [配置与缓存](CONFIGURATION.zh.md) · [故障排查](TROUBLESHOOTING.zh.md)

先在仓库根目录运行以下命令。安装检查返回非零时，先确认脚本路径和调用方式。
脚本名只出现在注释、输出或其它程序的参数中时，检查无法确认它会运行。复杂命令可先换回[标准写法](INSTALL.zh.md#手工加设置)。

```bash
bash install.sh --check
bash tools/doctor.sh
```

## 诊断选项与隐私

| 命令 | 适用情况 |
|---|---|
| `bash install.sh --check` | 比较安装副本，检查配置能否明确调用目标脚本 |
| `bash tools/doctor.sh` | 检查依赖、安装、缓存和数据来源。主栏和面板分别比对，默认通过仓库源码运行内容相同的代码 |
| `bash tools/doctor.sh --dir <项目目录>` | git 相关检查按该目录做，默认是当前目录 |
| `bash tools/doctor.sh --transcript <文件>` | 连某个会话的日志一起查，文件是 `~/.claude/projects/<项目>/<会话>.jsonl` |
| `bash tools/doctor.sh --runtime` | 信任本机修改后，允许执行有差异的副本，包括已安装的 `statusline-tokens.py` 探针（该助手不支持 `--facts`）。其行为可能超出只读范围 |
| `bash tools/doctor.sh --verbose` | 显示经过过滤的配置命令。安装器也支持此选项。它不授权执行差异副本 |

默认隐藏完整命令。详细模式会过滤常见令牌、口令、认证头与 URL 参数，仍可能留下 Cookie 参数、嵌套数组、路径等敏感信息。分享前请检查输出，尤其是 [过滤规则](DECISIONS.md#运行诊断doctor) 未覆盖的写法。

默认诊断不联网，不修改配置、缓存或数据库内容。模拟渲染使用临时目录。只有手动设置 `cost_source = ccswitch` 并使用中转站时才检查 CC Switch。SQLite 只读打开 WAL 数据库时可能生成 `-wal` 和 `-shm` 旁文件。
若 macOS 系统 Python 无法只读打开缺少旁文件的账本，请启动 CC Switch，或将其他 Python 3.9+ 放到 PATH 前面，再运行诊断。

首行给出判定依据的版本和来源，提 issue 时请带上。之后
每行一个结论：`[PASS] 分组/项  说明`，状态为 PASS / WARN / FAIL / SKIP / UNKNOWN
（UNKNOWN = 取决于运行时 stdin，命令行里无法判定；SKIP = 不适用），末行汇总。
退出码：0 无 FAIL；1 有 FAIL 或诊断模块无法加载；2 参数错误。需要处理时下方会给出可直接照做的「修：」。

| 症状 | 先看哪一项 |
|---|---|
| 整行为空 | `安装/statusLine`（`disableAllHooks` 为 `true` 时 Claude Code 不运行状态栏）、`环境/jq`、`环境/bash`、`数据/stdin`（会在临时目录里用两份夹具各跑一次，要求输出不同、不含 stdin 原文，且包含 ctxin 与模型 / ctx% / 费用 / 目录中的任一项） |
| 只有文字、没有胶囊底色 | 刚装好的第一帧就是这样。一直如此再看 `缓存/色板`、`缓存/退避`、`环境/终端` |
| 胶囊两端是方块或问号 | 终端画不出这几个字形。iTerm2：在 Settings → Profiles → Text 勾选 *Use built-in Powerline glyphs*。其他终端：换用 Nerd Font 字体，或设 `glyphs = ascii` |
| Claude Code 空闲时倒计时不走 | `statusLine` 里没有 `refreshInterval`，见[定时刷新](CONFIGURATION.zh.md#定时刷新) |
| 少了 `+$`（本轮花费）、`hit`、`io`、`msgs`、`out` | `缓存/token`（超过 `TOK_STALE` 会丢弃这些读数） |
| 少了分支 / 目录 | `环境/git`、`缓存/git` |
| 计算中 / 已过期 / 今日不全 | 等下一次后台刷新，检查日志是否可读、是否缺模型价格。旧缓存过期时不展示过期金额 |
| 计价异常 | 先看 `安装/配置文件` 是否指出 `budget_timezone`，再检查 `.cc-pills/` 的所有者及 0700 权限，清理前先导出价格 |
| 少了服务状态 | 默认关闭，确认显式设置 `status_page = on`。 `缓存/状态页`（超过 `STATUS_STALE` 会隐藏） |
| 本地显示「未定价」或 `+` | 检查日志中的模型 ID，按[配置示例](CONFIGURATION.zh.md#中转站计价)填写 `model_price` |
| 本地今日金额缺失或带 `?` | 等待后台追平，检查时间戳、计数和未知模型。当天用量不完整时暂停预算预测 |
| 手动回退显示 `$x*` | `数据/CCSwitch库`（只读打开，不改库） |
| 改了配置没生效 | `安装/配置文件`（认不出的键与非法值不会生效，渲染时不提示） |
| 面板没有自定义行 | `安装/subagentStatusLine` |

诊断不会在正常渲染路径上被调用：状态栏的每次刷新都不会因此变慢。

### 故障场景与诊断结果

| 场景 | 期望状态 | 检查项 |
|---|---|---|
| 安装完整、配置合法 | 无 FAIL | 全部 |
| 脚本没装 | FAIL | `安装/副本-statusline-command.sh` |
| `statusLine` 没配 / 指向不存在 / 指向 `.bak` / `disableAllHooks` 为 `true` | FAIL | `安装/statusLine` |
| `settings.json` 缺失 / 不可读 / 不是普通文件 / 语法错误 | FAIL | `安装/settings.json` |
| `jq` 缺失 | FAIL | `环境/jq` |
| `python3` 缺失、无法运行或 < 3.9（按安装目录里的版本，不受项目钉的版本影响） | FAIL | `环境/python3` |
| `bash` < 4.2 且没有 ≥4.2 的替代 | FAIL | `环境/bash` |
| `bash` < 4.2 但有 ≥4.2 的替代（靠脚本换壳） | WARN | `环境/bash` |
| 线上副本与仓库不一致 | WARN | `安装/副本-*` |
| 配置里有不认识的键 / 非法值 / 写错的 `step` | WARN | `安装/配置文件` |
| 缓存目录权限不是 0700 | WARN | `缓存/权限` |
| 缓存根是符号链接（渲染不跟随） | FAIL | `缓存/根` |
| 面板状态权限不是 0600 / 不是普通文件 / 不属于本人 | WARN | `缓存/面板状态` |
| 色板缓存缺失 / 首行与配置不符 / 缺少或非法颜色键 | WARN | `缓存/色板` |
| 检测到色板生成失败标记，提示退避仍有效或下次刷新可重试 | WARN | `缓存/退避` |
| 后台近期试过拉取，状态页缓存仍超过 10 分钟；或缓存格式损坏 / indicator 缺失或未知 / 不是普通文件 | WARN | `缓存/状态页` |
| token 缓存超过 15 分钟（按 `.ts` 或文件 mtime 计），且主会话、子任务或工作流的 transcript 近 15 分钟内有写入，或无法判断活跃度 | WARN | `缓存/token` |
| token 缓存不是当前格式版本（旧版留下的 / 被截断） | WARN | `缓存/token` |
| token 缓存是符号链接（会被忽略） | WARN | `缓存/token` |
| 刷新锁被普通文件 / 符号链接占住（下一轮先清掉再抢锁，能自愈） | WARN | `缓存/锁` |
| 刷新锁是非空目录且含 `owner` 之外的异常文件（不会自愈，后台刷新永久退出） | FAIL | `缓存/锁` |
| 面板锁路径被普通文件 / 符号链接占住（面板每轮会先清掉再抢锁，能自愈） | WARN | `缓存/面板锁` |
| 面板上次写回失败（含原因码、年龄；超过 1 天视为面板可能已停跑） | WARN | `缓存/面板锁` |
| 面板的写回失败标记不是普通文件（目录或符号链接，读不出原因） | WARN | `缓存/面板锁` |
| 缓存目录不可写 | FAIL | `缓存/后台刷新` |
| 显式 `CLAUDE_SL_TMP` 不存在或不可用（渲染不会创建显式根；自定义 `CLAUDE_CONFIG_DIR` 时，有效根下缺失的 `profile-<digest>` 子目录会在首次刷新创建，报 SKIP） | FAIL / SKIP | `缓存/根` |
| `git` 无法运行 / git 拒绝读取仓库（如所有者不符） | WARN | `环境/git` / `缓存/git` |
| 手动回退但找不到 CC Switch 库 | WARN | `数据/CCSwitch库` |
| CC Switch 供应商不唯一 / 日限额值非法 / 当前供应商缺少可归属的 ID | WARN | `数据/CCSwitch库` |
| 日限额未设置（当前供应商唯一） | SKIP | `数据/CCSwitch库` |
| 订阅或本地模式（不打开数据库） | SKIP | `数据/CCSwitch库` |
| 主栏与仓库不同且未使用 `--runtime`，或缺少有效的 `--facts` | SKIP | `数据/stdin` |
| 获准运行的副本能答 `--facts`，但渲染坏掉（无输出、透传 stdin 或输出恒定） | FAIL | `数据/stdin` |
| 计费模式 | UNKNOWN | `数据/计费模式` |

退出码：0 = 无 FAIL；1 = 有 FAIL 或诊断模块无法加载；2 = 参数错误。
