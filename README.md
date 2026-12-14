# cc-pills

A single-line, pill-styled status line for [Claude Code](https://claude.com/claude-code) —
responsive, cached, and honest about what it cannot know.

[![tests](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml/badge.svg)](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml)

> Not affiliated with Anthropic. "Claude" is a trademark of Anthropic, PBC.

```
 ccchat  main [+?]  Opus 5.5 high  ctx 42% 419k ↻1  5h 60% ↺2h26m out 1h42m
 7d 82% ↺2d3h out 1d1h  $17.54 $4.9/h  cache 20m hit 97.4% ↑30.1M ↓290k api 52m
```

(rendered as rounded pills with per-group tints; the plain text above is what the widths are
measured against)

- **One line, degrades by priority.** The default sequence keeps ten items visible.
  When a shorter form frees up space, the renderer restores items that fit.
- **Cached render + background refresh.** The synchronous path does one `jq` call and reads
  caches. With a cold Git cache it reads the repository root and branch immediately. Working-tree
  status, transcripts, palettes and the status page are refreshed in a detached process.
  Typical render: ~20 ms on an idle Apple Silicon Mac (most of it is bash and jq startup).
- **Seven pill styles, contrast-validated.** `tint` (default), `cool`, `jewel`, `glass`,
  `mono`, `pastel`, `tokyo-glass`. Palettes are generated from your terminal's iTerm profile
  and checked against WCAG contrast on every text/pill pair.
- **Quota pacing, not just percentages.** Projects "will run out in…" from the window average
  and a recent-rate EWMA; colours the current state, only warns about the forecast.
- **Relay (CC Switch) accounting.** Subscription shows the estimated equivalent value; a
  relay shows ledger + not-yet-settled tail, with `+` when some messages are unpriced.
- **Never invents numbers.** A missing field hides its item. `warm=false` alone is not "cold".
  Used ≥ 100 % reads "用尽" (exhausted) rather than a negative remainder.
  Implausible values hide their item too: a reset countdown or API duration over a year, a token count
  that rounds to 1000B or more, an amount ≥ $1,000,000.

Chinese README: [README.zh.md](README.zh.md). Design rationale and past rulings:
[docs/DECISIONS.md](docs/DECISIONS.md).

## Requirements

- macOS or Linux. iTerm2 on macOS supports profile detection. Other terminals use the built-in themes.
- bash ≥ 4.2 — macOS ships 3.2, so `brew install bash` (the script re-execs into a ≥4.2
  build at `/opt/homebrew/bin/bash` and friends when it finds one; the installer does not, so
  run it with that bash if `bash` on your PATH is still 3.2: `/opt/homebrew/bin/bash install.sh`)
- `jq` ≥ 1.6 (what Debian 12 / Ubuntu 22.04 ship), `python3` ≥ 3.9 (`str.removesuffix`);
  `git` is optional (without it the branch and working-tree items are absent, everything else
  works; the installer only prints a note), `curl` is only used when `status_page = on`

| Environment | Supported | Notes |
|---|---|---|
| macOS + Homebrew bash 5.x | yes | primary target |
| macOS stock `/bin/bash` 3.2 | re-exec | jumps to a ≥4.2 build at `/opt/homebrew/bin/bash` etc.; only without one does it fall back to the minimal line |
| Linux (GNU coreutils) | yes | full suite passes on Debian 12 (bash 5.2 / Python 3.11); CI runs the full suite (except the concurrent panel-write case and the five system-bash-3.2 cases, which only run on macOS); built-in themes when there is no iTerm profile |
| bash 4.2–4.4 | yes | CI runs the full suite on a source-built bash 4.2.0 on every push to main and every PR (except the concurrent panel-write case and the five system-bash-3.2 cases, which only run on macOS); 4.3 / 4.4 are not run separately. Two 4.2-only differences were found and fixed earlier: empty-format `printf -v` and second-granularity `-nt` |
| BSD `stat` / `mktemp` | yes | 6-X `mktemp` templates, atomic `mv` |
| `TMPDIR` unset / trailing slash / spaces or CJK | yes | normalised to the same private root |
| python3 ≥ 3.9 | yes | CI runs the full suite on Python 3.9 (except the concurrent panel-write case and the five system-bash-3.2 cases, which only run on macOS); below 3.9 the installer refuses and the diagnostic reports FAIL |
| jq 1.6 | yes | What Debian 12 / Ubuntu 22.04 ship; CI runs the full suite on it in its own job (except the concurrent panel-write case and the five system-bash-3.2 cases, which only run on macOS). jq 1.7 relaxed object-literal syntax — 1.6 rejects `{k: $n + 1}` outright |

## Cache

The main line and the subagent panel share one per-user private directory,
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
Empty or `owner`-only refresh-lock directories left behind by ended sessions are removed
after 30 days too (removing stale `owner` and `rmdir`-ing in the same pass). The scan uses
`find -maxdepth 1` (and `-mindepth 2 -maxdepth 2` only for `claude-sl-lock-*/owner`): no
arbitrary recursion, no symlink following, and it never touches the palette, status page, or
panel state. The 30-day threshold is a constant — there is no config knob.

**Migration**: the legacy `/tmp` token / skip-marker / session-state files for a live session
move into the private root on the first refresh; the legacy panel state is *not* migrated
(only rate baselines — losing it costs one frame). **Rollback**: delete the whole cache
directory to cold-start; it is recreated on the next refresh. An explicit `CLAUDE_SL_TMP`
is not recreated for you (the diagnostic reports FAIL).

## Install

```bash
git clone https://github.com/LightYourJourney/cc-pills.git
cd cc-pills
bash install.sh --with-conf
```

`install.sh` copies the scripts into `${CLAUDE_CONFIG_DIR:-$HOME/.claude}` (the panel
script with `--with-subagent`, or when it is already installed) and checks the commands in `settings.json`.
Merge the `statusLine` entry below into your settings.

```json
{
  "statusLine": { "type": "command",
                  "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"" }
}
```

For the subagent panel, install the `cc-pills-agent-row` mod below. Only on Claude Code < 2.1.330,
or to keep the legacy bash panel, run `bash install.sh --with-subagent` and also add:

```json
{
  "subagentStatusLine": { "type": "command",
                          "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh\"" }
}
```

> **The subagent panel is deprecated upstream.** Claude Code 2.1.330–2.1.332 ships
> `subagentStatusLine is deprecated in favor of mods and will stop working in a future
> release`, warns once per session, and has dropped the section from the official docs. The
> script itself still works and stays until upstream actually stops calling it (bug fixes only);
> the replacement is the `cc-pills-agent-row` mod below (`AgentRow` render point). See
> `docs/DECISIONS.md` for details.

### The replacement: `cc-pills-agent-row` (a mod)

`mods/agent-row` is the same panel as a mod, drawn at the engine's `AgentRow` render point: one
row per subagent, same content (description · model · effort · tokens with a measured rate ·
context left · duration), fed straight from the engine's `AgentInfo` — no transcript parsing, no
shared state, no lock. Needs Claude Code ≥ 2.1.330 (earlier builds were not checked for `AgentRow`).

At the Claude Code prompt:

```
/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills
```

Then retire the bash panel: remove `subagentStatusLine` from `settings.json` and delete the
installed `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh` (`install.sh --check`
keys off that file, and reports "panel installed but not configured" while it is there). The bash
panel stays until upstream actually stops calling it — reinstall with `--with-subagent` to switch back.

Copy-install means the repo is the source of truth and the installed files are snapshots:
re-run `bash install.sh` after pulling. `--with-conf` preserves existing configs. If it needs
to create a config and cannot, installation stops before replacing any scripts.
If a replacement fails, the installer restores prior scripts in reverse order and removes only
an unchanged config created by that run. Keep the reported recovery directory if rollback fails.
Power loss and forced termination can interrupt recovery.
`bash install.sh --check` reports drift; `--uninstall` removes the
copies (and refuses if they differ from this checkout — edited locally, or not reinstalled after a
pull — add `--force` to remove them anyway).
Install and uninstall both reject the repository’s `src/` as a destination, even via a symlink or with `--force`.
The installer leaves `settings.json` unchanged.

## Configure

`${XDG_CONFIG_HOME:-~/.config}/claude-statusline.conf` — one `key = value` per line, never sourced. Start from
[config/claude-statusline.conf.example](config/claude-statusline.conf.example).

| Key | Meaning |
|---|---|
| `theme` | `auto` (read the iTerm profile) or `tokyonight` / `dracula` / `catppuccin` / `onedark` / `nord` |
| `pill_style`, `pill_chroma` | pill style and tint chroma (`pill_chroma` 0–40, ≤ 20 recommended) |
| `glyphs` | `nerd` or `ascii` |
| `warn_at`, `bad_at`, `ctx_warn`, `ctx_bad`, `crit_at` | thresholds (percent used) |
| `safe_margin` | columns reserved for Claude Code's own padding (default 4) |
| `truncate_length` | trailing path segments kept for the directory (default 3) |
| `status_page` | `on` checks status.claude.com during background refresh, about once a minute, ignoring `.curlrc`. `off` disables requests and the status indicator |
| `step = drop/shrink <item>` | The first valid step replaces the default sequence. Further steps run in order. |

Dropping a parent item also hides the values that depend on it. For example, `step = drop ctx`
hides the context percentage, token count and compaction count together. The renderer keeps
all items when the terminal width is unknown.

Claude Code only re-runs the status line when something happens, so while idle the `cache`
countdown and the `5h` / `7d` reset times freeze on the last frame. Its own `refreshInterval`
setting (seconds, minimum 1) re-runs on a fixed cadence:

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"",
    "refreshInterval": 30
  }
}
```

The status-page request and Python helpers run in the background refresh.

Preview styles side by side inside iTerm:

```bash
bash tools/preview.sh                 # default four styles
bash tools/preview.sh tint tokyo-glass
```

Preview runs against `src/` in an isolated cache directory; it never touches a live session's
caches. Palette warm-up runs with status-page requests disabled, and the alert scenarios use built-in data.

## Troubleshooting

By default the doctor compares each installed script with this checkout and runs matching code
from the checkout. A changed main script skips the render check. Use `bash tools/doctor.sh --runtime`
only if you trust the local scripts. Modified code may have side effects.

When an item disappears, the line loses its colours, or nothing renders at all, run the
diagnostic first. By default it leaves your config, cache and database content unchanged and
makes no network requests. Both tools hide commands from `settings.json` unless you specify
`--verbose`. This flag is independent of `--runtime`. Filtering covers token prefixes (`sk-…` / `ghp_…` / `AKIA…` / `AIza…` /
`hf_…` and similar), variables, flags and JSON / YAML / Python keys named like a key, token,
password / pass / pwd or secret (`PWD` / `OLDPWD` are kept: they hold paths), URL credentials and
query parameters, `curl -u user:pass` (also bundled as `-su` / `-fsSLu`), API-key, `Authorization`
and `Cookie` headers, `Bearer` / `Basic` values, `+=` assignments, single-dash `-token` / `-password` /
`-secret` / `-key` values, and array values under such keys (replaced by `[***]`). `KEY= bash x` (empty
value) leaves the next word alone; `{"Cookie": "…"}`, `curl --cookie` / `-b`, other single-dash flags such
as `-apikey` / `-pass` / `-auth`, and nested arrays are not covered. The full list is in
`docs/DECISIONS.md` (Chinese). The filter also handles quoted passwords and escaped spaces in
`sshpass -p` and `mysql -ppassword`. Check the output for sensitive information before sharing it.
Its only write is a throwaway temp dir;
a WAL-mode SQLite database may get `-wal`/`-shm` sidecars on read-only open, exactly as the
renderer's own read does. On macOS the system `python3` links Apple's SQLite, which cannot open a
WAL-mode ledger that has no `-wal` file next to it in read-only mode (this happens if the sidecars are
removed while CC Switch is closed; whether CC Switch does that is not verified), so relay costs silently
fall back to `$x*`; the diagnostic detects this and says so (open CC Switch, or put a non-system Python
first in PATH).

```bash
bash tools/doctor.sh                                      # alias: bash install.sh --doctor
bash tools/doctor.sh --transcript ~/.claude/projects/<project>/<session>.jsonl
bash tools/doctor.sh --dir <project dir>                  # git checks for that directory instead of $PWD
```

The first line is the version (the installed copy's; both when it differs from the repo) —
please include it in bug reports. Then one line per check — `[PASS] group/item  detail` — with PASS / WARN / FAIL / SKIP / UNKNOWN
(UNKNOWN = undecidable without runtime stdin, SKIP = not applicable), a summary line, and a
`修：` (fix) line whenever something needs doing. Exit code 0 = no FAIL, 1 = some FAIL or the
diagnostic modules cannot load, 2 = bad arguments.

| Symptom | Look at |
|---|---|
| Empty line | `环境/jq`, `环境/bash`, `数据/stdin` (runs the installed script on two fixtures in a temp dir; outputs must differ, must not echo stdin, and must include ctxin plus at least one of model / ctx% / cost / directory) |
| Text but no pill colours | `缓存/色板`, `缓存/退避`, `环境/终端` |
| No `$/h`, `hit`, `io`, `msgs`, `out` | `缓存/token` (older than `TOK_STALE` drops derived items) |
| No branch / directory | `环境/git`, `缓存/git` |
| Service status missing | `缓存/状态页` (older than `STATUS_STALE` hides it) |
| Relay shows `$x*` | `数据/CCSwitch库` (opened read-only; never modified) |
| Config change has no effect | `安装/配置文件` (unknown keys and bad values are ignored silently) |
| Panel has no custom lines | `安装/subagentStatusLine` |

The render path never calls the diagnostic, so refreshes do not get slower.

### Scenario → result

| Scenario | Expected | Check |
|---|---|---|
| Complete install, valid config | no FAIL | all |
| Scripts not installed | FAIL | `安装/副本-statusline-command.sh` |
| `statusLine` missing / dangling / pointing at `.bak` | FAIL | `安装/statusLine` |
| `settings.json` missing / unreadable / not a regular file / invalid JSON | FAIL | `安装/settings.json` |
| `jq` missing | FAIL | `环境/jq` |
| `python3` < 3.9 or missing | FAIL | `环境/python3` |
| `bash` < 4.2 with no ≥4.2 fallback | FAIL | `环境/bash` |
| `bash` < 4.2 but a ≥4.2 build exists (re-exec guard) | WARN | `环境/bash` |
| Installed copy drifts from the repo | WARN | `安装/副本-*` |
| Unknown key / bad value / misspelled `step` | WARN | `安装/配置文件` |
| Cache directory not 0700 | WARN | `缓存/权限` |
| Cache root is a symlink (renderer never follows it) | FAIL | `缓存/根` |
| Panel state not 0600 / not a regular file / not yours | WARN | `缓存/面板状态` |
| Palette cache missing / header mismatch / invalid `P_CTX` | WARN | `缓存/色板` |
| Palette failure marker present (the check reports whether backoff is active or the next refresh can retry) | WARN | `缓存/退避` |
| Status page cache older than 10 min / corrupt / missing or unknown indicator / not a regular file | WARN | `缓存/状态页` |
| Token cache older than 15 min (by `.ts` or file mtime) while the main, subagent, or workflow transcript is active, or activity is unknown | WARN | `缓存/token` |
| Token cache in another format version (left by an older install, or truncated) | WARN | `缓存/token` |
| Token cache is a symlink (ignored) | WARN | `缓存/token` |
| Refresh lock occupied by a plain file / symlink (cleared and retried on the next pass; self-heals) | WARN | `缓存/锁` |
| Refresh lock is a non-empty dir containing unexpected files beyond `owner` (never self-heals, refresh exits forever) | FAIL | `缓存/锁` |
| Panel lock path occupied by a plain file / symlink (the panel clears and retries each pass; self-heals) | WARN | `缓存/面板锁` |
| Panel's last write failed (reason code and age; past 1 day it is treated as possibly stopped) | WARN | `缓存/面板锁` |
| Panel's write-failure marker is not a regular file (directory or symlink, reason unreadable) | WARN | `缓存/面板锁` |
| Cache directory not writable | FAIL | `缓存/后台刷新` |
| Explicit `CLAUDE_SL_TMP` missing (renderer never creates it) | FAIL | `缓存/根` |
| Relay mode but no CC Switch database | WARN | `数据/CCSwitch库` |
| CC Switch provider not unique / invalid daily limit / current provider has no attributable ID | WARN | `数据/CCSwitch库` |
| Daily limit not set (single current provider) | SKIP | `数据/CCSwitch库` |
| Subscription mode (database not opened) | SKIP | `数据/CCSwitch库` |
| Installed copy cannot answer `--facts` (old version; not run, and `安装/副本-statusline-command.sh` warns) | SKIP | `数据/stdin` |
| Installed copy answers `--facts` but renders badly (no output, passes stdin through, or always the same) | FAIL | `数据/stdin` |
| Billing mode | UNKNOWN | `数据/计费模式` |

Exit code: 0 = no FAIL, 1 = some FAIL or diagnostic modules cannot load, 2 = bad arguments.

## Layout

```
src/statusline-command.sh     main renderer (bash)
src/statusline-tokens.py      transcript aggregation, rates, quota pacing, relay ledger
src/statusline-theme.py       palette generation and contrast validation
src/subagent-statusline.sh    the agent panel's per-subagent lines (deprecated upstream; kept until upstream stops calling it)
mods/agent-row/               AgentRow mod replacing subagentStatusLine
.claude-plugin/               marketplace manifest for /plugin install
config/                       example user configuration
docs/                         DECISIONS.md (current rules) and HISTORY.md (audit trail)
tools/preview.sh              side-by-side style preview
tools/doctor.sh               read-only diagnostics (entry point)
tools/doctor/*.sh             check groups: env / install / cache / data
tools/lib/points_to.sh        settings-command matching shared by install and doctor
tools/lib/scrub.sh            credential scrubbing shared by install and doctor
tools/lib/version.sh          `ver_ge` dependency version comparison shared by install and doctor
tests/                        unit + golden + property + contrast-matrix tests
.github/workflows/tests.yml   CI: full suite on macOS, Linux, bash 4.2, Python 3.9 and jq 1.6, plus shellcheck
install.sh  run_tests.sh
```

## Tests

```bash
bash run_tests.sh              # parallel shards; ~1 min on an 8-core machine, fully isolated (no live caches, no network)
bash run_tests.sh tokens       # one module: render / tokens / theme / cache / subagent / freshness / install / doctor / parallel / infra
claude plugin test mods/agent-row          # also run by run_tests.sh when the CLI supports plugin test
UPDATE_GOLDEN=1 bash run_tests.sh render   # after an intentional rendering change
```

CI runs the full suite on macOS and on `ubuntu-latest`, plus once more with a source-built
bash 4.2.0 first in PATH, once on Python 3.9, and once on jq 1.6. A separate plugin job runs the mod tests with a pinned Claude Code CLI and empty configuration. Linux, bash 4.2, Python 3.9 and jq 1.6 results are in the
compatibility matrix above; the concurrent panel-write case is skipped on the four ubuntu
jobs because that runner's cross-process `mkdir` visibility is not POSIX-consistent, and the
five system-bash-3.2 cases only run on macOS (evidence in [docs/DECISIONS.md](docs/DECISIONS.md)).

## Accuracy caveats

The `hit` percentage measures cache-read tokens as a share of total input tokens across the session and its subtasks. If the denominator is zero or a contributing message lacks a valid cache-read count, the status line labels the process fallback `进程` (process). It hides the metric when neither source is available. An explicitly reported zero counts as a valid reading.

On the first refresh after upgrading to checkpoint format v12, each session rebuilds its token totals from the transcript in the background. Large sessions can take several refreshes to catch up.

Token counts, costs, `$/h`, hit rates and quota pacing are **client-side estimates**, not
billing records. On a relay, the ledger comes from CC Switch's database (≈30-day retention) and is reconciled with its
usage page. The daily limit requires a unique current provider with an attributable ID.
Without one, the daily amount covers all providers and the limit and forecast are hidden.
The helper adds ledger entries and daily totals in decimal before rounding to cents for display.
A `+` marks a lower bound when pending usage has no price, including model names over 1024 characters.
If the ledger is unavailable,
the session cost falls back to the Claude Code estimate marked with `*`, and the hourly rate is hidden.

## License

MIT — see [LICENSE](LICENSE).
