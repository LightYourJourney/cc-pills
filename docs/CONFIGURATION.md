# Configuration and cache

[README](../README.md) · [Installation guide](INSTALL.md) · [Configuration and cache](CONFIGURATION.md) · [Troubleshooting](TROUBLESHOOTING.md)

`${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf` — one `key = value` per line, never sourced. Start from
[config/claude-statusline.conf.example](../config/claude-statusline.conf.example).

| Key | Meaning |
|---|---|
| `theme` | `auto` (read the iTerm profile) or `tokyonight` / `dracula` / `catppuccin` / `onedark` / `nord` |
| `pill_style`, `pill_chroma` | pill style and tint chroma (`pill_chroma` 0–40, ≤ 20 recommended) |
| `glyphs` | `nerd` or `ascii` |
| `gauge` | `on` (default) or `off`. The `ctx`, `5h`, `7d` and daily budget / gateway limit pills fill from the left up to the percentage used; width does not change, other pills are unchanged. When a daily budget and a gateway limit share one pill, the fill follows whichever is closer to its limit. In `5h` and `7d` one underlined character marks how much of the window has passed: fill beyond it means you are using the quota faster than time. The yellow `cache` pill (shown shortly before the prompt cache expires) drains the other way in plain grey: nearly full when it appears, empty at expiry; a cold (red) cache stays a solid colour |
| `motion` | `on` (default) or `off`. A critical percentage (`crit_at` and above, or a limit predicted to run out very soon) breathes slowly on the filled part; a percentage crossing a threshold (up or down) is shown inverted for 6 seconds. The cost of the current prompt (`+$1.84`) uses the cost pill's colour while it is growing and turns grey about 10 seconds after it stops. The threshold highlight also writes a small per-session state file. `off` is fully static and writes nothing. The highlight and breathing end on a later frame, so they depend on `refreshInterval` below; without it the last frame stays. An interval that is a multiple of 4 always lands on the same beat, so breathing looks static |
| `warn_at`, `bad_at`, `ctx_warn`, `ctx_bad`, `crit_at` | thresholds (percent used) |
| `safe_margin` | columns reserved for Claude Code's own padding (default 4) |
| `truncate_length` | trailing path segments kept for the directory (default 3) |
| `status_page` | Defaults to `off` on both upgrades and new installs since 1.5.0. `on` checks status.claude.com during background refresh, about once a minute, ignoring `.curlrc`. `off` disables requests and the status indicator |
| `cost_source` | Relay pricing defaults to `local`. Set `ccswitch` for the legacy read-only ledger |
| `daily_budget_usd` | Optional positive daily budget in USD, up to six integer and two fractional digits |
| `model_price` | Repeatable model ID and five nonnegative prices, each up to six integer and nine fractional digits |
| `step = drop/shrink <item>` | The first valid step replaces the default sequence. Further steps run in order. The turn-spend item is `turn`; the old name `rate` is still accepted. |

Dropping a parent item also hides the values that depend on it. For example, `step = drop ctx`
hides the context percentage, token count and compaction count together. The renderer keeps
all items when the terminal width is unknown.

Preview styles side by side inside iTerm:

```bash
bash tools/preview.sh
bash tools/preview.sh tint tokyo-glass
```

The first command shows five styles, the second only the ones you name. Motion is always off in the preview.

Preview runs against `src/` in an isolated cache directory; it never touches a live session's
caches. Palette warm-up runs with status-page requests disabled, and the alert scenarios use built-in data.

## Periodic refresh

Claude Code only re-runs the status line when something happens, so while idle the `cache`
countdown and the `5h` / `7d` reset times freeze on the last frame. Its own `refreshInterval`
setting (seconds, minimum 1) in `settings.json` re-runs it on a fixed cadence. `install.sh --configure` sets 2 when it
adds `statusLine`; if yours has no `refreshInterval`, add it by hand:

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"",
    "refreshInterval": 2
  }
}
```

Every open session then runs the script this often, even while idle. Use a larger number to save power;
countdowns and highlights then move in bigger steps. The status-page request and Python helpers run in the background refresh.

## Relay pricing

The defaults require no configuration. This example sets a $20 daily budget across local projects and prices one custom model. Claude and third-party models are totalled separately, each against the full amount.

```ini
cost_source = local
daily_budget_usd = 20
model_price = my-model,3,15,0.30,3.75,6
```

In either price field, use the transcript's `message.model` (with or without its trailing `[1m]` marker) followed by USD per million tokens for input, output, cache reads, five-minute writes and one-hour writes, in that order. The last entry for a model wins. Undated changes take effect when the background helper first observes them. See [accounting rules](ACCOUNTING.md).

Use a dated rate to record or correct the time of a change. Include `Z` or an explicit UTC offset. The last explicit entry wins for the same model and second. Lines with a nonexistent date are ignored and reported by `--doctor`. Dated rates work on their own: after you remove `model_price`, new usage follows the latest one in effect.

```ini
budget_timezone = Asia/Taipei
model_price_at = 2026-12-01T00:00:00+08:00,my-model,2,15,0.30,3.75,6
model_price_at = 2026-12-14T14:00:00+08:00,my-model,3,15,0.30,3.75,6
```

Local pricing remembers the initial system timezone, falling back to its UTC offset if no name is available. Override it with an IANA zone. The saved zone stays in use after you remove `budget_timezone` or run `clear-prices`; to return to the system timezone, set `budget_timezone` to its IANA name. Removing a config line preserves past rates. Exported events record an explicit timestamp (`explicit`) or detection time (`observed`).

```bash
sl="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh"
bash "$sl" --history prices
bash "$sl" --history prices > prices-backup.json
bash "$sl" --history clear-day
bash "$sl" --history clear-prices
```

The last two commands clear daily records or price history and invalidate related caches. Readable logs and configured prices repopulate on refresh. Charges for deleted logs and unexported historical prices may be lost permanently.

If an older version counted another profile's logs through a linked `projects` or session directory, amounts it already recorded can remain until the budget day ends. New scans skip those links. To rebuild immediately, run `--history clear-day` with the affected profile's `CLAUDE_CONFIG_DIR` and, if used, its `CLAUDE_SL_TMP`. This also discards charges retained for deleted logs. Wait for rollover instead if you need to keep those charges for the rest of the day.
Each Claude configuration stores its private records in `.cc-pills/` (0700 directory, 0600 files). An explicit `CLAUDE_SL_TMP` keeps them under `$CLAUDE_SL_TMP/usage/`, or `$CLAUDE_SL_TMP/profile-<digest>/usage/` for a custom `CLAUDE_CONFIG_DIR`. The XDG settings file remains shared.

To restore 1.3.0 relay accounting, change `cost_source` to `ccswitch`. Only this mode reads `~/.cc-switch/cc-switch.db` and uses its prices and provider limits. Change the value back to `local` or remove the key to return to local pricing. A source change hides the previous amounts at once and the next background refresh shows the new ones; the spend of the current turn starts over with your next prompt. Subscription mode is unaffected.

## Cache

Custom Claude configuration directories have separate cache roots keyed by a path digest: `${TMPDIR:-/tmp}/claude-sl-<uid>-profile-<digest>` (or `$CLAUDE_SL_TMP/profile-<digest>`). The main line and the subagent panel share one per-user private directory,
`${TMPDIR:-/tmp}/claude-sl-<uid>` (directory 0700, files 0600): palette, git, token, status
page, refresh lock, and the panel's rate state. Every read checks that the file belongs to
you, is a regular file, and is **not a symlink** — symlinks are never followed. Every write
is `mktemp` (O_EXCL) + atomic `mv`; the Python side uses `mkstemp` + `os.replace`.

| Variable | Effect | Lifecycle |
|---|---|---|
| `CLAUDE_SL_TMP=<dir>` | Moves the whole root (preview / tests). The directory must already exist and be yours; the renderer never creates it | Caller's; **never** auto-pruned |
| `CLAUDE_SUBAGENT_SL_STATE=<file>` | Overrides only the panel state file; wins over `CLAUDE_SL_TMP` | Caller's |

**Automatic pruning**: in the default root, token caches, skip markers, git caches, and
stray temp files untouched for 30 days are removed once a day by the background refresh.
Session state (`claude-statusline-*.json`, the resume checkpoint that avoids a full
re-scan) has one extra guard: it is deleted only when every transcript it records is gone.
Its small companion `claude-sl-vol-*.json` goes with it, or after 30 untouched days.
Empty or `owner`-only refresh-lock directories left behind by ended sessions are removed
after 30 days too (removing stale `owner` and `rmdir`-ing in the same pass). The scan uses
`find -maxdepth 1` (and `-mindepth 2 -maxdepth 2` only for `claude-sl-lock-*/owner`): no
arbitrary recursion, no symlink following, and it never touches the palette, status page, or
panel state. The 30-day threshold is a constant — there is no config knob.

**Migration**: the legacy `/tmp` token / skip-marker / session-state files for a live session
move into the private root on the first refresh; the legacy panel state is *not* migrated
(only rate baselines — losing it costs one frame). **Rollback**: delete the whole cache
directory to cold-start; it is recreated on the next refresh. An explicit `CLAUDE_SL_TMP`
root is not recreated for you (the diagnostic reports FAIL); with a custom `CLAUDE_CONFIG_DIR`,
its `profile-<digest>` subdirectory is created on the first refresh when the root exists and is safe.
