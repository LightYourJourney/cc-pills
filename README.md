# cc-pills

[Introduction](https://lightyourjourney.github.io/cc-pills/) · [Install](#install) · [Settings](#configure) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Tests](#tests) · [简体中文](README.zh.md)

A single-line, pill-styled status line for [Claude Code](https://claude.com/claude-code) —
responsive, cached, and honest about what it cannot know.

[![tests](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml/badge.svg)](https://github.com/LightYourJourney/cc-pills/actions/workflows/tests.yml)

> Not affiliated with Anthropic. "Claude" is a trademark of Anthropic, PBC.

![Four states of the status line: normal use, quota past half, the highlight when a threshold is crossed, and critical](docs/images/pills.png)

From top to bottom: normal use; past half of the quota, with reset times and the 7-day limit shown; the six-second
highlight when a threshold is crossed, with the prompt cache about to expire; critical, with the predicted time left. The numbers are sample data.

## Install

**1. Run these commands** (macOS with [Homebrew](https://brew.sh)):

```bash
brew install bash jq python
git clone https://github.com/LightYourJourney/cc-pills.git
bash cc-pills/install.sh --configure
```

On Linux, use your package manager instead of the first command, for example `sudo apt install jq python3 git`.

**2. Let your terminal draw the round pill ends.**

- **iTerm2:** open Settings → Profiles → Text and tick *Use built-in Powerline glyphs*.
- **Other terminals** need a [Nerd Font](https://www.nerdfonts.com/). On macOS, `brew install font-fira-code-nerd-font` installs one.
  Then select *FiraCode Nerd Font* in the terminal's font settings.
- **To keep your font,** run `mkdir -p ~/.config && echo 'glyphs = ascii' >> ~/.config/claude-statusline.conf`. The pills get square ends.

**3. Restart Claude Code.** The status line starts as plain text and turns into pills about two seconds later.

The installer copies the scripts to `~/.claude` and adds `statusLine` to `~/.claude/settings.json`, after backing that
file up. If another status line is configured, it stops and changes nothing. To switch, remove the old `statusLine`
entry (save a copy if you may want it back) and run the last command again. Keep the `cc-pills` folder, you need it for updates.

Something looks wrong? Run `bash cc-pills/tools/doctor.sh`. It changes nothing and prints a fix (`修：`) under each
problem. The installer and this check print in Chinese; the last line `结论：全部通过` means everything passed.

### Update, roll back, uninstall

Run these in the `cc-pills` folder:

| | |
|---|---|
| Update | `git pull && bash install.sh` |
| Return to the version before the last update | `bash install.sh --manage rollback main` (`main` is the status line, not a Git branch) |
| Uninstall | `bash install.sh --uninstall`, then delete `statusLine` from `~/.claude/settings.json` |

Open sessions switch to the new version on their own. The [installation guide](docs/INSTALL.md) covers all installer
options, what is backed up, adding the setting by hand and supported systems.

### Subagent rows (optional)

The `cc-pills-agent-row` plugin shows the model, tokens, rate, context left and duration of each running subagent. It
needs Claude Code 2.1.330 or later. At the Claude Code prompt:

```
/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills
```

See [what it shows, how to update it and the older bash panel](docs/INSTALL.md#subagent-rows).

## Features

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
  expires drains the other way, in plain grey: nearly full when it appears, empty when the cache expires. At a critical percentage the
  filled part breathes slowly, and a percentage that crosses a threshold is highlighted for 6 seconds. The cost of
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
- **Local relay estimates.** On a relay, session and daily costs are calculated from transcripts by default.
  Built-in Claude and DeepSeek (peak and standard) rates, no guesses for other models; override model prices or set a daily budget. Today's total counts only the session's own model category (Claude or third-party). Only `cost_source = ccswitch` enables the optional ledger.
- **Never invents numbers.** A missing field hides its item. `warm=false` alone is not "cold".
  Used ≥ 100 % reads "用尽" (exhausted) rather than a negative remainder.
  Implausible values hide their item too: a reset countdown or API duration over a year, a token count
  that rounds to 1000B or more, an amount ≥ $1,000,000.

Design rationale and past rulings (in Chinese): [docs/DECISIONS.md](docs/DECISIONS.md).

## Configure

Every setting has a default, so this file is optional. To change something, create `~/.config/claude-statusline.conf`
(`$XDG_CONFIG_HOME/claude-statusline.conf` if that variable is set) with one setting per line, for example `pill_style = tokyo-glass`.
The status line picks it up without a restart. The settings that change its look:

| Setting | Values |
|---|---|
| `pill_style` | `tint` (default), `cool`, `jewel`, `glass`, `mono`, `pastel`, `tokyo-glass` |
| `theme` | `auto` (default: the colours of your iTerm2 profile, `tokyonight` in other terminals), `tokyonight`, `dracula`, `catppuccin`, `onedark`, `nord` |
| `glyphs` | `nerd` (default) or `ascii`: square pill ends, no special font needed |

`bash tools/preview.sh` shows five styles side by side; name others to see them, as in `bash tools/preview.sh mono pastel`.
The [configuration guide](docs/CONFIGURATION.md) covers all settings, narrow terminals and periodic refresh. The
[example file](config/claude-statusline.conf.example) lists every setting with comments in Chinese.

cc-pills makes no network requests until you set `status_page = on`, which checks Anthropic's status page about once a minute.

## Cache

The renderer uses a private temporary directory for each user. See [paths, migration and cleanup](docs/CONFIGURATION.md#cache). Local prices and today's usage live under `.cc-pills/` in the Claude configuration directory. See [viewing and clearing data](docs/CONFIGURATION.md#relay-pricing).

## Troubleshooting

`bash tools/doctor.sh` checks the dependencies, the installation, the caches and the data sources, and prints a fix under each problem.
[Find a symptom and its fix](docs/TROUBLESHOOTING.md), or look up [what each result means](docs/TROUBLESHOOTING.md#scenario--result).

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
docs/                         INSTALL.md and other guides, DECISIONS.md (current rules), HISTORY.md (audit trail), index.html (introduction page)
GLOSSARY.md                   the terms the code comments and docs/DECISIONS.md use (Chinese)
tools/lib/install_files.py    installation staging and rollback
tools/manage.py               `--manage` entry point: independent main / plugin update and rollback
tools/release.py              CI checks and tag publication
tools/preview.sh              side-by-side style preview
tools/doctor.sh               diagnostics (read-only by default)
tools/doctor/*.sh             check groups: env / install / cache / data
tools/lib/points_to.sh        settings-command matching shared by install and doctor
tools/lib/scrub.sh            credential scrubbing shared by install and doctor
tools/lib/version.sh          version comparison and the search for a newer bash, shared by install and doctor
tests/                        unit + golden + property + contrast-matrix tests
.github/workflows/tests.yml   CI: full suite on macOS, Linux, bash 4.2, Python 3.9 and jq 1.6, plus ShellCheck and input and plugin tests
install.sh  run_tests.sh
```

## Tests

| Command | What it runs |
|---|---|
| `bash run_tests.sh` | Everything, in parallel shards: about a minute on an 8-core machine. Fully isolated (no live caches, no network) |
| `bash run_tests.sh tokens` | One module: render / tokens / accounting / theme / cache / subagent / freshness / install / doctor / parallel / infra / compat / state_files |
| `claude plugin test mods/agent-row` | The plugin's tests. `run_tests.sh` includes them when the CLI supports `plugin test` |
| `UPDATE_GOLDEN=1 bash run_tests.sh render` | Updates the golden files after an intentional rendering change |

CI runs the full suite on macOS and on `ubuntu-latest`, plus once more with a source-built
bash 4.2.0 first in PATH, once on Python 3.9, and once on jq 1.6. One job checks input and ledger formats. Three jobs run the mod tests with pinned Claude Code CLIs and empty configurations. Linux, bash 4.2, Python 3.9 and jq 1.6 results are under
[supported systems](docs/INSTALL.md#supported-systems); the concurrent panel-write case is skipped on the four ubuntu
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
