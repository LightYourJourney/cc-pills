# 外部依赖兼容性矩阵

[English](#english) · [返回中文说明](../README.zh.md)

主栏直接使用 Claude Code 提供的 JSON。中转站默认本地计算，只有显式设置 `cost_source = ccswitch` 才读取 CC Switch。token 缓存为 v7，断点为 v16；断点格式变化后自动从日志重建。

| 输入 | 覆盖版本 | 验证方式 |
|---|---|---|
| Claude Code 主栏与 Transcript | 2.1.90、2.1.251、2.1.346 三组格式 | 合成 JSON 和 JSONL，运行主栏与计数助手，检查剩余百分比回退、限额、缓存计数和消息去重 |
| AgentRow 插件 | 2.1.330、2.1.341、2.1.346 | 分别安装真实 CLI，以空配置运行插件测试，校验版本和通过数。2.1.346 额外用 v1.5.0 发布版插件验证隔离本地市场的安装、升级和回退 |
| CC Switch [3.10.0](https://github.com/farion1231/cc-switch/blob/v3.10.0/src-tauri/src/database/schema.rs) | schema 4 | 临时 SQLite 库，仅代理明细，无来源列、无日汇总表 |
| CC Switch [3.12.0](https://github.com/farion1231/cc-switch/blob/v3.12.0/src-tauri/src/database/schema.rs) | schema 6 | 临时 SQLite 库，无来源列，有当日汇总 |
| CC Switch [4.0.21](https://github.com/farion1231/cc-switch/blob/v4.0.21/src-tauri/src/database/schema.rs) | schema 23 | 临时 SQLite 库，区分代理和会话日志，验证当日总额与供应商限额分子 |

[主栏输入样本](../tests/contracts/claude-code.json)参考 [Claude Code 状态栏文档](https://code.claude.com/docs/en/statusline)。版本号标识代表性的字段组合。样本还刻意省略字段、引入未知字段和不一致的百分比，不能据此推断某版本必定发送某个字段。Transcript 与 AgentInfo 使用合成事件，无需真实对话或账号。

[数据库样本](../tests/contracts/cc-switch.json)保留各标签建表源码中与查询有关的列、类型和迁移增加的日限额列。测试在真实 SQLite 引擎上执行，不启动 CC Switch 桌面程序，不覆盖完整迁移、索引或上游写入。版本号用于描述样本，运行时按实际列判断。缺定价表时保留已入账金额，未定价的尾部标 `+`。缺少对账所需的关键列时沿用账本不可用的回退。费用说明见[计费口径](ACCOUNTING.zh.md)。

插件升级检查还核对 CLI 实际安装的 hook 内容，不只比较版本号。CI 根据本地 Git 的第一父链找到上一发布标签；AgentRow 运行文件有变化时，插件清单版本必须递增。

## 扩展适配层

- 主栏在同一次 jq 中调用 `claude_summary` 和 `claude_frame`。日志由 `transcript_event` 输出用量事件或压缩标记。插件的 `adaptAgentInfo` 与旧面板的 `agent_info` 各自处理宿主字段。
- `CCSwitchLedger` 在一次只读事务内完成结构检查、候选查询、费用读取、定价和限额归属。接入其他账本时，实现 `candidates`、`session_amounts`、`estimate`、`current_provider` 和 `today_totals`，把实例交给 `aggregate_ledger`，它返回一份账单（`Bill`）。参考 [AlternativeLedger](../tests/test_compat.py)。金额用 Decimal，时间用 Unix 秒。
- 新增格式时更新合成样本和独立预期，执行 `bash run_tests.sh compat`。新增 CLI 版本时同步修改 [CI 矩阵](../.github/workflows/tests.yml) 和 [发布检查](../tools/release.py)。每个版本的作业都必须通过。

## English

The 2.1.346 job also installs, upgrades and downgrades AgentRow through an isolated local marketplace. It installs the actual v1.5.0 plugin at user scope and verifies the cached hook after upgrading and rolling back. The gate also compares the runtime against the previous first-parent release and requires a manifest version bump if runtime files have changed. Other CLI versions and external marketplaces have no automatic rollback guarantee.

[Back to README](../README.md)

| Input | Versions | What runs |
|---|---|---|
| Claude Code status line and transcript | 2.1.90, 2.1.251, 2.1.346 | Synthetic frames and events through the renderer and token helper |
| AgentRow | 2.1.330, 2.1.341, 2.1.346 | Real CLI binaries, each running plugin tests with an empty configuration and synthetic events |
| CC Switch | 3.10.0, 3.12.0, 4.0.21 | SQLite queries against projected schemas 4, 6 and 23 with synthetic rows |

The [Claude fixtures](../tests/contracts/claude-code.json) exercise representative input shapes based on the [status line reference](https://code.claude.com/docs/en/statusline). They include missing, extra and conflicting fields. No live conversation is required. The [database fixtures](../tests/contracts/cc-switch.json) link to each upstream schema. Tests cover detail-only logs, daily rollups and mixed log sources. Desktop apps, full migrations and live writes are outside this matrix.

The default relay mode prices local transcripts. Only `cost_source = ccswitch` enables the ledger. The helper checks actual columns in a single read-only snapshot. Missing prices keep recorded charges and flag unpriced estimates with `+`. Missing essential reconciliation fields trigger the [ledger fallback](ACCOUNTING.md). To add another ledger, implement the five methods in [AlternativeLedger](../tests/test_compat.py) and pass the object to `aggregate_ledger`, which returns a `Bill`. Use Decimal amounts and Unix seconds.

Run `bash run_tests.sh compat` for the offline matrix. For a new CLI version, update both the [CI matrix](../.github/workflows/tests.yml) and [release checks](../tools/release.py). Each version must pass before tagging.
