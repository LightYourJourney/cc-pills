# cc-pills

[Introduction](https://lightyourjourney.github.io/cc-pills/) · [Install](#install) · [Settings](#configure) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Tests](#tests)

A single-line, pill-styled status line for [Claude Code](https://claude.com/claude-code) —
responsive, cached, and honest about what it cannot know.

[![tests](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml/badge.svg)](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml)

> Not affiliated with Anthropic. "Claude" is a trademark of Anthropic, PBC.

![Four states of the status line: normal use, quota past half, the highlight when a threshold is crossed, and critical](docs/images/pills.png)

From top to bottom: normal use; past half of the quota, with reset times and the 7-day limit shown; the six-second
highlight when a threshold is crossed, with the prompt cache about to expire; critical, with the predicted time left. The numbers are sample data.

- **One line, degrades by priority.** The default sequence keeps ten items visible.
  When a shorter form frees up space, the renderer restores items that fit.
- **Cached render + background refresh.** The synchronous path does one `jq` call and reads
  caches. With a cold Git cache it reads the repository root and branch immediately. Working-tree
  status, transcripts, palettes and the status page are refreshed in a detached process.
  Typical render: ~20 ms on an idle Apple Silicon Mac (most of it is bash and jq startup).
- **Seven pill styles, contrast-validated.** `tint` (default), `cool`, `jewel`, `glass`,
  `mono`, `pastel`, `tokyo-glass`. Palettes are generated from your terminal's iTerm profile
  and checked against WCAG contrast on every text/pill pair.

  ![The same line in all seven pill styles](docs/images/styles.png)

- **Level gauge and a little motion.** The `ctx`, `5h`, `7d` and daily budget / gateway limit pills fill
  from the left up to the percentage used, at the same width (`gauge = off` to turn off). In `5h` and `7d`
  one underlined character marks how much of the window has passed: fill beyond it means you are
  using the quota faster than time. The yellow `cache` pill that appears shortly before the prompt cache
  expires drains the other way, in plain grey: nearly full when it appears, empty when the cache expires. A critical percentage breathes
  slowly, and a percentage that crosses a threshold is highlighted for 6 seconds. The cost of
  the current prompt lights up while it is still growing and turns grey about 10 seconds after it stops, so
  you can spot the busy session among many (`motion = off`).
  Both rely on `refreshInterval` to finish; without it the last frame stays on screen.
- **Quota pacing, not just percentages.** Projects "will run out in…" from the window average
  and, for the 5h window and daily limits (local budget, CC Switch provider limit, gateway), a recent-rate EWMA;
  7d and weekly/monthly gateway limits use the window average only. The 5h forecast stays silent below 20% used or when it
  lands within 30 minutes of the reset, and extrapolates the recent rate for 45 minutes at most. Colours the current state, only warns about the forecast.
  Sessions of one account share their 5h / 7d readings, so an idle session no longer shows a stale percentage.
- **Spend of the current turn.** The cost capsule ends with `+$1.84`: what you have spent since you sent
  the current prompt (Claude Code's `prompt_id`), for subscription, local pricing and CC Switch alike. Hidden
  when it rounds to `$0.00`, when the session cost is hidden, or when a message without a price was added
  during this turn. The old `step = drop rate` still works (the item is now called `turn`).
- **Cache misses.** When the prompt cache breaks before it expires, `cache miss +326k` shows for five minutes with the
  tokens that had to be written again (`x3 +900k` after several: both are session totals from Claude Code).
- **Local relay estimates.** The default uses transcripts to calculate session and daily costs.
  Built-in Claude and DeepSeek (peak and standard) rates; override model prices or set a daily budget. Today's total counts only the session's own model category (Claude or third-party). Only `cost_source = ccswitch` enables the optional ledger.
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
| Linux (GNU coreutils) | yes | full suite passes on Debian 12 (bash 5.2 / Python 3.11); CI runs the full suite (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS); built-in themes when there is no iTerm profile |
| bash 4.2–4.4 | yes | CI runs the full suite on a source-built bash 4.2.0 on every push to main and every PR (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS); 4.3 / 4.4 are not run separately. Three 4.2-only differences were found and fixed earlier: empty-format `printf -v`, second-granularity `-nt` and unbound expansion of empty arrays under `set -u` |
| BSD `stat` / `mktemp` | yes | 6-X `mktemp` templates, atomic `mv` |
| `TMPDIR` unset / trailing slash / spaces or CJK | yes | normalised to the same private root |
| python3 ≥ 3.9 | yes | CI runs the full suite on Python 3.9 (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS); below 3.9 the installer refuses and the diagnostic reports FAIL |
| jq 1.6 | yes | What Debian 12 / Ubuntu 22.04 ship; CI runs the full suite on it in its own job (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS). jq 1.7 relaxed object-literal syntax — 1.6 rejects `{k: $n + 1}` outright |

See the [external compatibility matrix](docs/COMPATIBILITY.md#english) for Claude Code and CC Switch versions, sources and test coverage. The main status line works without CC Switch or the AgentRow plugin.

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
row per subagent, same content (description · model and effort · tokens with a measured rate ·
context left · duration), fed straight from the engine's `AgentInfo` — no transcript parsing, no
shared state, no lock. The row is coloured in layers with the terminal's own 16 colours and dim
(so it works on dark and light themes): the description stays plain and brightest, the rest is
dimmer, the rate is cyan, `ctx` is green, context left turns yellow below 30% and red below 10%
(the `⚠` below 20% stays), and a `[failed]` / `[error]` tag is red, `[waiting]` / `[pending]` yellow.
The bash panel stays uncoloured. Needs Claude Code ≥ 2.1.330 (earlier builds were not checked for `AgentRow`).

Both panels shorten the description on narrow terminals, then drop less important metrics if the remaining text still does not fit. Context warnings and task status stay visible whenever there is room.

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
copies. A copy that differs from this checkout (edited locally, or not reinstalled after a pull) stays, the others
are still removed and the command exits 1; add `--force` to remove everything.
The script and new configuration directories must support hard links.
Install and uninstall both reject the repository’s `src/` as a destination, even via a symlink or with `--force`.
The default installer leaves `settings.json` unchanged. To back it up and add a missing `statusLine`, run `bash install.sh --configure`. A different command or a symlinked `settings.json` stops the operation. File permissions are kept.

### Updates and rollback

After pulling the repository, manage the main line independently.

```bash
bash install.sh --manage update main
bash install.sh --manage rollback main
```

Rollback restores the last complete set of regular files from before a replacement and keeps your configuration. Local edits block restoration. A bash panel you have since deleted stays removed. A first install, a reinstall after uninstalling, or a repair of an incomplete installation has no usable rollback point. Individual backups are kept.

For a new plugin installation on Claude Code 2.1.346, you can choose `bash install.sh --manage install plugin` to register a managed local marketplace at user scope. Choose this or the GitHub marketplace above. Use `--manage update plugin` or `--manage rollback plugin`, then restart Claude Code. The tool leaves externally managed marketplaces alone. Use Claude Code directly on other CLI versions.

Replace the target with `both` to process the components independently. Any failure produces a nonzero exit code and preserves the other component's success. Plain install and `--check` only manage scripts.

Since 1.5.0, both upgrades and new installations default to offline status checks. Set `status_page = on` for service alerts. Local prices and today's usage live under `.cc-pills/` in the Claude configuration directory. See [viewing and clearing data](docs/CONFIGURATION.md#relay-pricing).

## Configure

Set one option per line in `${XDG_CONFIG_HOME:-$HOME/.config}/claude-statusline.conf`.
This example selects a built-in theme, uses ASCII glyphs and disables background status-page requests.

```ini
theme = nord
glyphs = ascii
status_page = off
```

Run `bash tools/preview.sh` to compare styles. See the [configuration guide](docs/CONFIGURATION.md) for all options, narrow layouts and periodic refresh.

## Cache

The renderer uses a private temporary directory for each user. See [paths, migration and cleanup](docs/CONFIGURATION.md#cache).

## Troubleshooting

Run `bash install.sh --check`, then `bash tools/doctor.sh`. Commands are hidden by default. Modified copies are still compared and reported, but are not executed (their `--facts` and smoke test are skipped) unless you pass `--runtime`; `--runtime` also allows running the installed `statusline-tokens.py` provider probe. Check `--verbose` output for sensitive data before sharing.

### Scenario → result

[Find a symptom and fix](docs/TROUBLESHOOTING.md) · [Diagnostic results](docs/TROUBLESHOOTING.md#scenario--result)

## Layout

```
src/statusline-command.sh     main renderer (bash)
src/statusline-tokens.py      transcript aggregation, rates, quota pacing, relay ledger
src/statusline-history.py     price history, budget timezone and daily records
src/statusline-theme.py       palette generation and contrast validation
src/subagent-statusline.sh    the agent panel's per-subagent lines (deprecated upstream; kept until upstream stops calling it)
mods/agent-row/               AgentRow mod replacing subagentStatusLine
.claude-plugin/               marketplace manifest for /plugin install
config/                       example user configuration
docs/                         DECISIONS.md (current rules), HISTORY.md (audit trail), index.html (introduction page)
GLOSSARY.md                   the terms the code comments and docs/DECISIONS.md use (Chinese)
tools/lib/install_files.py    installation staging and rollback
tools/manage.py               `--manage` entry point: independent main / plugin update and rollback
tools/release.py              CI checks and tag publication
tools/preview.sh              side-by-side style preview
tools/doctor.sh               diagnostics (read-only by default)
tools/doctor/*.sh             check groups: env / install / cache / data
tools/lib/points_to.sh        settings-command matching shared by install and doctor
tools/lib/scrub.sh            credential scrubbing shared by install and doctor
tools/lib/version.sh          `ver_ge` dependency version comparison shared by install and doctor
tests/                        unit + golden + property + contrast-matrix tests
.github/workflows/tests.yml   CI: full suite on macOS, Linux, bash 4.2, Python 3.9 and jq 1.6, plus ShellCheck and input and plugin tests
install.sh  run_tests.sh
```

## Tests

```bash
bash run_tests.sh              # parallel shards; ~1 min on an 8-core machine, fully isolated (no live caches, no network)
bash run_tests.sh tokens       # one module: render / tokens / accounting / theme / cache / subagent / freshness / install / doctor / parallel / infra / compat / state_files
claude plugin test mods/agent-row          # also run by run_tests.sh when the CLI supports plugin test
UPDATE_GOLDEN=1 bash run_tests.sh render   # after an intentional rendering change
```

CI runs the full suite on macOS and on `ubuntu-latest`, plus once more with a source-built
bash 4.2.0 first in PATH, once on Python 3.9, and once on jq 1.6. One job checks input and ledger formats. Three jobs run the mod tests with pinned Claude Code CLIs and empty configurations. Linux, bash 4.2, Python 3.9 and jq 1.6 results are in the
compatibility matrix above; the concurrent panel-write case is skipped on the four ubuntu
jobs because that runner's cross-process `mkdir` visibility is not POSIX-consistent, and the
system-bash-3.2 cases only run on macOS (evidence in [docs/DECISIONS.md](docs/DECISIONS.md)).

## Benchmarks and releases

Run `python3 -I tools/benchmark.py > benchmark.json` for 25 samples per case. Use
`--samples 5 --rows 20000` for a short check. The weekly and manual benchmark workflow saves
the raw samples, median, P95, commit and environment for 90 days. Compare runs on similar hardware.
Incorrect output fails the benchmark. Timing changes do not block releases.

After pushing main, run `python3 -I tools/release.py` with an authenticated GitHub CLI.
Use `--publish` to create and push the annotated version tag after all nine required jobs pass.

## Accuracy caveats

The `hit` percentage measures cache-read tokens as a share of total input tokens across the session and its subtasks. If at most 5% of messages lack an input-side count, they are left out and the value gets a `~` prefix. If the gap is larger or cannot be isolated, or the denominator is zero, the status line labels the process fallback `进程` (process). It hides the metric when neither source is available. An explicitly reported zero counts as a valid reading.

When an upgrade changes the checkpoint format (currently v16), each session rebuilds its token totals from the transcript in the background on its first refresh. Large sessions can take several refreshes to catch up, and the current turn's spend and the forecasts start over.

Token counts, costs, the current turn's spend, hit rates and quota pacing are **client-side estimates**. Subscription mode shows Claude Code's equivalent cost. Local relay costs can differ from a provider's bill. Daily estimates combine readable sessions of the same model category (Claude or third-party) in the active Claude configuration directory. Incomplete daily data disables local budget forecasts.

A trailing `+` means some messages have no price, `?` flags incomplete data, and `*` identifies Claude Code's fallback estimate. Fully unpriced usage shows `未定价`. See [accounting rules](docs/ACCOUNTING.md) and [price and fallback configuration](docs/CONFIGURATION.md).

## License

MIT — see [LICENSE](LICENSE).
