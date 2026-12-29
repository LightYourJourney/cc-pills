# Troubleshooting

[README](../README.md) · [Installation guide](INSTALL.md) · [Configuration and cache](CONFIGURATION.md) · [Troubleshooting](TROUBLESHOOTING.md)

Run these commands from the project root. If the installation check exits nonzero, check both the path and the invocation.
A script name in a comment, printed string or argument to another program cannot confirm execution.
If a wrapper is inconclusive, try the [standard command](INSTALL.md#adding-the-setting-by-hand).

```bash
bash install.sh --check
bash tools/doctor.sh
```


Status requests default to off. Set `status_page = on` to see service alerts. If the bar shows `计算中` (catching up), `已过期` (expired) or `今日不全` (incomplete day), check readable transcripts and missing rates. For `计价异常` (pricing error), check the timezone, effective dates, and ownership and 0700 permissions on `.cc-pills/`. [Export prices before clearing data](CONFIGURATION.md#relay-pricing).

## Diagnostic options and privacy

| Command | When to use it |
|---|---|
| `bash install.sh --check` | Compare installed files and check whether the command invokes the expected script |
| `bash tools/doctor.sh` | Check dependencies, installation, cache and data sources. The doctor compares each script separately and runs identical code from the checkout |
| `bash tools/doctor.sh --dir <project dir>` | Run the git checks for that directory instead of the current one |
| `bash tools/doctor.sh --transcript <file>` | Also check one session's transcript, `~/.claude/projects/<project>/<session>.jsonl` |
| `bash tools/doctor.sh --runtime` | Allow locally modified copies to run, including the installed `statusline-tokens.py` provider probe (which does not support `--facts`). Only use this if you trust them; modified copies can have side effects |
| `bash tools/doctor.sh --verbose` | Include filtered commands. The installer also supports this flag. It grants no execution permission |

Full commands are hidden by default. Verbose output filters common tokens, passwords, authorization headers and URL parameters.
Review it before sharing. Cookie flags, nested arrays and paths may still contain sensitive data. See the [filter rules](DECISIONS.md#运行诊断doctor) in Chinese.

Default diagnostics work offline and leave config, cache and database content unchanged. Render checks use temporary storage.
Only relay mode with `cost_source = ccswitch` checks the CC Switch database. SQLite may create `-wal` and `-shm` sidecars during a read-only open. If Apple's system Python cannot open a WAL ledger without its sidecars, start CC Switch or put another Python 3.9+ first in PATH, then run the diagnostic again.

The first line identifies the version and source used for diagnosis.
Include it in bug reports. Then one line per check — `[PASS] group/item  detail` — with PASS / WARN / FAIL / SKIP / UNKNOWN
(UNKNOWN = undecidable without runtime stdin, SKIP = not applicable), a summary line, and a
`修：` (fix) line whenever something needs doing. Exit code 0 = no FAIL, 1 = some FAIL or the
diagnostic modules cannot load, 2 = bad arguments.

| Symptom | Look at |
|---|---|
| Empty line | `安装/statusLine` (Claude Code runs no status line while `disableAllHooks` is `true`), `环境/jq`, `环境/bash`, `数据/stdin` (renders two fixtures in a temp dir; outputs must differ, must not echo stdin, and must include ctxin plus at least one of model / ctx% / cost / directory) |
| Text but no pill colours | Normal for the first frame of a new installation. If it stays: `缓存/色板`, `缓存/退避`, `环境/终端` |
| Boxes or question marks at the pill ends | The terminal lacks these glyphs. iTerm2: tick *Use built-in Powerline glyphs* under Settings → Profiles → Text. Elsewhere: switch to a Nerd Font, or set `glyphs = ascii` |
| Countdowns stop while Claude Code is idle | `statusLine` has no `refreshInterval`, see [periodic refresh](CONFIGURATION.md#periodic-refresh) |
| No `+$` (turn spend), `hit`, `io`, `msgs`, `out` | `缓存/token` (older than `TOK_STALE` drops derived items) |
| No branch / directory | `环境/git`, `缓存/git` |
| Service status missing | `缓存/状态页` (older than `STATUS_STALE` hides it) |
| Local mode shows `未定价` or `+` | Check the transcript model ID and set [custom prices](CONFIGURATION.md#relay-pricing) |
| Local daily cost missing or marked `?` | Wait for the scan, then check timestamps, counts and unknown models. Incomplete data disables budget predictions |
| Manual fallback shows `$x*` | `数据/CCSwitch库` (opened read-only; never modified) |
| Config change has no effect | `安装/配置文件` (unknown keys and bad values are ignored silently) |
| Panel has no custom lines | `安装/subagentStatusLine` |

The render path never calls the diagnostic, so refreshes do not get slower.

### Scenario → result

| Scenario | Expected | Check |
|---|---|---|
| Complete install, valid config | no FAIL | all |
| Scripts not installed | FAIL | `安装/副本-statusline-command.sh` |
| `statusLine` missing / dangling / pointing at `.bak`, or `disableAllHooks` is `true` | FAIL | `安装/statusLine` |
| `settings.json` missing / unreadable / not a regular file / invalid JSON | FAIL | `安装/settings.json` |
| `jq` missing | FAIL | `环境/jq` |
| `python3` missing, unable to run, or < 3.9 (as seen from the install folder; a version pinned by your project does not matter) | FAIL | `环境/python3` |
| `bash` < 4.2 with no ≥4.2 fallback | FAIL | `环境/bash` |
| `bash` < 4.2 but a ≥4.2 build exists (re-exec guard) | WARN | `环境/bash` |
| Installed copy drifts from the repo | WARN | `安装/副本-*` |
| Unknown key / bad value / misspelled `step` | WARN | `安装/配置文件` |
| Cache directory not 0700 | WARN | `缓存/权限` |
| Cache root is a symlink (renderer never follows it) | FAIL | `缓存/根` |
| Panel state not 0600 / not a regular file / not yours | WARN | `缓存/面板状态` |
| Palette cache missing / header mismatch / missing or invalid palette keys | WARN | `缓存/色板` |
| Palette failure marker present (the check reports whether backoff is active or the next refresh can retry) | WARN | `缓存/退避` |
| Status page cache older than 10 min although the background tried recently, or corrupt / missing or unknown indicator / not a regular file | WARN | `缓存/状态页` |
| Token cache older than 15 min (by `.ts` or file mtime) while the main, subagent, or workflow transcript is active, or activity is unknown | WARN | `缓存/token` |
| Token cache in another format version (left by an older install, or truncated) | WARN | `缓存/token` |
| Token cache is a symlink (ignored) | WARN | `缓存/token` |
| Refresh lock occupied by a plain file / symlink (cleared and retried on the next pass; self-heals) | WARN | `缓存/锁` |
| Refresh lock is a non-empty dir containing unexpected files beyond `owner` (never self-heals, refresh exits forever) | FAIL | `缓存/锁` |
| Panel lock path occupied by a plain file / symlink (the panel clears and retries each pass; self-heals) | WARN | `缓存/面板锁` |
| Panel's last write failed (reason code and age; past 1 day it is treated as possibly stopped) | WARN | `缓存/面板锁` |
| Panel's write-failure marker is not a regular file (directory or symlink, reason unreadable) | WARN | `缓存/面板锁` |
| Cache directory not writable | FAIL | `缓存/后台刷新` |
| Explicit `CLAUDE_SL_TMP` missing or unusable (renderer never creates the explicit root; for a custom `CLAUDE_CONFIG_DIR`, a missing `profile-<digest>` subdirectory under a valid root is created on first refresh and reported SKIP) | FAIL / SKIP | `缓存/根` |
| `git` cannot run, or refuses the repository (e.g. dubious ownership) | WARN | `环境/git` / `缓存/git` |
| Manual fallback without a CC Switch database | WARN | `数据/CCSwitch库` |
| CC Switch provider not unique / invalid daily limit / current provider has no attributable ID | WARN | `数据/CCSwitch库` |
| Daily limit not set (single current provider) | SKIP | `数据/CCSwitch库` |
| Subscription or local mode (database not opened) | SKIP | `数据/CCSwitch库` |
| Main script differs without `--runtime`, or lacks valid `--facts` | SKIP | `数据/stdin` |
| An authorized copy answers `--facts` but renders badly (no output, passes stdin through, or always the same) | FAIL | `数据/stdin` |
| Billing mode | UNKNOWN | `数据/计费模式` |

Exit code: 0 = no FAIL, 1 = some FAIL or diagnostic modules cannot load, 2 = bad arguments.
