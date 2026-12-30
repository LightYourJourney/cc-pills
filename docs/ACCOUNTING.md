# Accounting and forecast checks

[简体中文](ACCOUNTING.zh.md) · [README](../README.md)

## Read the amounts

Subscription mode keeps Claude Code's equivalent cost. Relay mode defaults to local pricing. See [relay configuration](CONFIGURATION.md#relay-pricing).

### Local pricing

Session cost covers the full readable transcript and subtasks. For each unique message ID, multiply input, output, cache reads, five-minute writes and one-hour writes by their corresponding rates and divide by one million. Total cache writes include one-hour writes; the five-minute portion is total writes minus one-hour writes. Unspecified write durations use the five-minute rate. Decimal amounts are rounded to cents for display.

Built-in rates are stored offline. Claude follows [Anthropic standard API pricing](https://platform.claude.com/docs/en/about-claude/pricing), checked on 2026-12-14 (Opus 5.6 and Sonnet 5.6 on 2026-12-29); Haiku 5.5 uses its higher rate for the entire request above 100,000 input tokens including cache reads and writes. DeepSeek follows the [official pricing page](https://api-docs.deepseek.com/quick_start/pricing/), checked on 2026-12-16: Flash (`deepseek-flash`, `deepseek-v4.1-flash`, and the older names the page still lists, `deepseek-v4-flash` and `deepseek-v4-flash-vision-exp`) and `deepseek-v4-pro`. DeepSeek has no separate cache-write price, so writes (five-minute and one-hour) cost the cache-miss rate. Custom rates take priority and are flat rates with no peak pricing; a rate set for the name without a date suffix also covers the suffixed name. Matching ignores case and a trailing `[1m]`; Claude also accepts standard date suffixes and DeepSeek a `-MMDD` suffix such as `-1214` or `-0813`. Proxy prefixes and similar names are never guessed, so any other name stays unpriced. Estimates exclude tools, batch discounts, fast mode, regional and proxy multipliers.

DeepSeek charges more at peak: Monday to Friday UTC, 01:00-04:00 and 06:00-10:00 (start inclusive, end exclusive). Everything else uses the standard rate. The message's pricing time (its first valid event) decides, and an unknown time uses the standard rate and is marked `?`. No holiday calendar is built in; DeepSeek bills Chinese statutory holidays at the standard rate all day, so peak hours on those days are overestimated at the peak rate. Amounts already carry `~`.

The daily total covers the current session and readable transcripts modified since midnight in the saved budget timezone under the active Claude configuration's `projects` folder, including subtasks, and counts only messages of the session's own category. There are two: a model name containing `claude` (case-insensitive) is Claude, any other named model is third-party. The session's category comes from the latest message with a real model name in its main transcript (`<synthetic>` and empty names do not count; subtask transcripts do not vote). Until there is one, Claude Code's current model decides; if that is unknown too, the total stays unfiltered. The daily amount, its incomplete marker, unpriced usage, the budget alert and the exhaustion forecast see only that category, so a missing price or conflicting reading in the other category no longer marks this one `?`. Usage with no model name, or copies whose models disagree on category, may belong here and stay incomplete. Session cost is unchanged and covers the whole session. Today's record still stores every message and filters only when summing; the exhaustion forecast restarts when the category changes. The first valid usage event sets the date and price for the entire message, even across midnight. Copied message IDs count once. Files deleted before observation, unflushed events, imports with old modification times and other configuration roots are outside this scope. If `projects` itself is a symbolic link, it is not enumerated (it may belong to another configuration root); the daily amount then covers only sessions whose own status line refreshed today and is marked `?`. A project folder linked in from elsewhere is not read either; the amount is marked `?` if another session's transcript in it changed today. A message without an ID makes the daily total incomplete only if its timestamp falls today or is unknown. The daily total stays hidden while a scan catches up.

When a final update omits a counter, the previous reading survives. An explicit zero replaces it. A zero-usage start can supply the model and timestamp for later updates, and a completed all-zero copy can replace a partial charge. Daily accounting combines file-level readings before it selects between copies, so switching active sessions does not change the result for the same set of files. Completed updates take priority, then higher output counts, then more complete billing details. Conflicting explicit readings at the same stage and output count make the daily total incomplete and suspend exhaustion forecasts.

`~` marks a local estimate. If no earlier rate is known, the earliest available price for the same model is marked `?`. An unknown model remains unpriced. Each built-in price table starts at midnight in Taipei on the date it was checked (Claude 2026-12-14, Opus 5.6 and Sonnet 5.6 2026-12-29, DeepSeek 2026-12-16). Every date has its own table in the price file; DeepSeek keeps the standard and peak (`:peak` key) rates as separate entries. An older price file gains the missing tables on upgrade, and a file written by the new version still reads in 1.6.0.

Removing a price override changes the rate from the first refresh that observes the removal. It preserves prices that were already effective, and cancels a removed rate scheduled for the future. The turn spend counts added usage in the sample interval, not the earlier cost of the same message or old usage found in the same refresh.

If the selected source of a counted message disappears, today's record keeps message and source digests, model, timestamp, counters and completeness flags. It does not replace that source's stronger reading with a weaker copy. Restored copies count once. Corrections at an existing path replace the previous contents. The first background refresh after rollover clears expired daily data. No timer runs while idle. Regular checkpoints for readable sessions can span days. See [clear commands](CONFIGURATION.md#relay-pricing).

Local budgets and UTC gateway caps are independent. Incomplete daily data disables local budget forecasts. Partial amounts carry `+` or `?`. Fully unpriced sessions show `未定价`. While the background scan catches up, `$x*` can show Claude Code's estimate; a session that never writes a transcript (`CLAUDE_CODE_SKIP_PROMPT_HISTORY=1`) keeps showing it once it has spent anything. The helper never switches sources automatically.

With complete data, a budget that reaches its cap reads `用尽` (exhausted). With incomplete daily data the bar shows no percentage: `已达预算` (reached) when reliable charges alone reach the cap, `可能超支` (possible overrun) when only the uncertain portion pushes the total over it. Changing the timezone marks the transition day incomplete.

### Spend of the current turn

The `+$1.84` after the session cost is what the session cost grew by since you sent the current prompt,
keyed on the `prompt_id` in Claude Code's status line input. A new prompt starts from the amount seen at the
previous refresh (without `refreshInterval` the first frame of a turn already contains the first response),
and shows nothing until the next background refresh has priced it.
If old usage is back-filled or re-priced, or a subscription's cost falls because a restart recomputed it, the
starting point moves with it, so neither counts as spend. If a relay estimate turns out too high (a ledger
entry replaces it, or the final block is cheaper than the first), the figure falls with it. Changing the cost
basis (subscription / relay, price settings) drops the record and waits for the next prompt, as does a session
picked up mid-turn. A message without a price, or an uncertain one, added during the current turn hides the
figure (it would be too low); older ones do not. It is hidden when it rounds to `$0.00`, when the session cost
is hidden, and when the cache is stale. If one session is open in two terminals (`claude -c` while the first is
still running), each keeps its own record and shows the figure of its own prompt, or none until it has asked
one. With a relay the session cost covers both terminals, so whatever the other one spends during your prompt is
included.

### Manual CC Switch fallback

The relay cost combines this Claude session's ledger entries with a priced estimate of
its outstanding transcript usage. A trailing `+` means some usage could not be priced.
A trailing `?` flags uncertainty about attribution, time or usage. If both markers
appear, the amount may include a duplicate as well as missing charges. A trailing
`*` identifies Claude Code's fallback estimate when the ledger is unavailable.

The helper reads a single SQLite snapshot. It matches `session:<message.id>` in
the current session first. Remaining successful proxy entries pair with messages
in chronological order, at most once each, with identical input, output, cache
read and cache write counts. An entry may be up to ten minutes older than the
message's first block, or up to an hour newer: it is written when the response
ends. Another session cannot settle this session's usage. A plausible entry
without a session ID leaves the estimate in place and adds `?`. Matching by time
and token counts remains a heuristic.
Totals can differ from CC Switch. Each refresh rechecks matches so a delayed or
removed entry can change the amount. The 30-day cutoff applies to estimated
usage with a known date. A missing timestamp cannot establish a local date.
Model prices and the 1.6 multiplier for one-hour cache writes use decimal arithmetic.

`含估` marks a total containing outstanding estimates. `全库` covers the shared database, possibly across profiles. It stays separate from local budgets and includes all Claude providers, daily rollups and this
session's dated outstanding usage. Other sessions' outstanding usage is unavailable.
The provider daily limit uses only attributable ledger and rollup amounts.
A weekly or monthly gateway cap leaves the all-provider daily total visible when
space permits. The UTC daily cap replaces it. Gateway dollars may lag the percentage.
The current percentage wins if they disagree on exhaustion or differ by over one
percentage point. See the [gateway rules](https://code.claude.com/docs/en/claude-apps-gateway-spend-limits)
and [status line fields](https://code.claude.com/docs/en/statusline).

## Check a forecast

The helper uses UTC calendar months. Only the 5h window and daily limits (the local budget, a CC Switch provider
limit, the gateway's daily limit) use the recent rate; 7d and weekly / monthly gateway limits use the window average only. The recent
rate needs warmup and at least two positive changes over the last two half-lives. It keeps the
latest eight changes and ignores the recent rate if one exceeds 90% of their sum.
A gap over 15 minutes restarts sampling. The window average can still supply a forecast on its own.
If the window average is safe and only recent pace predicts exhaustion, `偏快` appears first;
an ETA then requires at least three increases spanning a minute. (Daily limits only: see the 5h rules below.)
The display counts down to an absolute time and hides an expired prediction until
fresh data arrives. Only reported exhaustion shows `用尽`.

The 5h window is more conservative. Below 20% used there is no forecast at all (no `out`; the level follows the percentage), and an estimate less than 30 minutes ahead of the reset is not shown.
The recent rate is trusted only with at least three positive increases over the last two half-lives, spanning at
least a minute, no single one above 90% of the total, and a warmed-up tracker; otherwise only the window
average counts (once 30 minutes of the window have passed), and `偏快` is never shown. When trusted,
`base = used / max(elapsed, 30 min)` and `hi = max(recent rate, base)`: the recent rate is extrapolated for
45 minutes only, and the rest of the quota is spent at `base`. All sessions of one account share the 5h tracker
(a second line in the shared quota file), so they report the same `out`.

Replay anonymous, completed windows locally with Python 3.9 or later.
No history file is collected automatically. Use one JSON object per line, Unix
seconds for timestamps, and observations in increasing order as time and percent pairs.

```bash
python3 -I tools/forecast.py <<'JSON'
{"kind":"q5","reset":19000,"observations":[[4600,50]],"exhausted_at":8200}
{"kind":"q5","reset":19000,"observations":[[4600,10]],"exhausted_at":null}
JSON
```

Use `q5`, `q7`, `daily`, `weekly` or `monthly`. Supply the actual exhaustion time,
or explicit `null` if the window ended with unused capacity. Omit the field when
the outcome is unknown. Unknown windows are skipped. Each observation before
exhaustion is one sample. Mean absolute error and early/late fractions cover matched
forecasts. False alarms use observations in windows with unused capacity.
Misses use observations in exhausted windows. Empty denominators return `null`.

## Checkpoints

The checkpoint (format v16) keeps one record per message ID across the main and child logs.
Disk and memory use grow with distinct messages. A checkpoint that was written by another
version, or whose digest does not match, is discarded and rebuilt from the logs. A rotating 256 KiB checksum complements the cursor fingerprint.
An earlier in-place edit in a large log may take several refreshes to detect.
Each other transcript has a private `.claude-sl-day-<SHA256>.json` checkpoint keyed by its path. It stores daily counters, message metadata and the cursor without conversation text. All logs share a one-second budget for reading, parsing and saving new chunks, checked between chunks. A chunk can take longer. Reading and validating existing checkpoints and combining costs are outside that budget, so the refresh can take more than a second. Each completed chunk saves progress atomically so the next refresh can resume.

Run `bash run_tests.sh accounting tokens` to exercise reconciliation and replay.
