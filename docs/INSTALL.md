# Installation guide

[README](../README.md) · [Installation guide](INSTALL.md) · [Configuration and cache](CONFIGURATION.md) · [Troubleshooting](TROUBLESHOOTING.md) · [简体中文](INSTALL.zh.md)

The [three steps in the README](../README.md#install) are enough for most setups. This page covers the rest. Run the commands in the `cc-pills` folder.

## Requirements

macOS or Linux, plus:

| | Version | Notes |
|---|---|---|
| bash | ≥ 4.2 | macOS ships 3.2, so `brew install bash`. The status line and the installer find the newer one in `/opt/homebrew/bin`, `/usr/local/bin` or `/usr/bin` by themselves |
| jq | ≥ 1.6 | The version in Debian 12 and Ubuntu 22.04 |
| python3 | ≥ 3.9 | |
| git | optional | Without it the branch and working-tree items are absent |
| curl | optional | Only used when `status_page = on` |
| Glyphs for the pill ends | | iTerm2: tick *Use built-in Powerline glyphs* under Settings → Profiles → Text. Elsewhere: a Nerd Font. Without either, set `glyphs = ascii` for square ends |

iTerm2 on macOS supports profile detection. Other terminals use the built-in themes. The main status line works without CC Switch or the AgentRow plugin; see the [external compatibility matrix](COMPATIBILITY.md#english) for the Claude Code and CC Switch versions that are tested.

## Installer options

| Command | What it does |
|---|---|
| `bash install.sh --configure` | First installation: copies the scripts and adds `statusLine` to `settings.json` |
| `bash install.sh` | Copies the scripts only. Use it to update after `git pull` |
| `bash install.sh --with-conf` | Copies the scripts and creates `claude-statusline.conf` with every setting commented out. An existing file is kept |
| `bash install.sh --check` | Compares the installed copies with this folder and checks that `settings.json` runs them. Changes nothing |
| `bash install.sh --uninstall` | Removes the copies. One that differs from this folder (edited, or not reinstalled after a pull) stays and the command exits 1; add `--force` to remove it too |
| `bash install.sh --manage …` | Updates or rolls back the main line and the plugin, see [below](#updates-and-rollback) |
| `bash install.sh --with-subagent` | Also installs the [older bash panel](#the-older-bash-panel) |
| `bash install.sh --verbose` | Also shows the commands found in `settings.json`, with credentials filtered. Check the output before sharing it |
| `bash install.sh --doctor` | Same as `bash tools/doctor.sh` |

## What the installer changes

- **Scripts** go to `~/.claude`, or to `$CLAUDE_CONFIG_DIR` if you set it. They are copies: `git pull` alone changes nothing until you run the installer again.
- **Backups:** an installed script that you edited is saved next to the new one as `<name>.bak.<time>.<random>` before it is replaced. Versions found in this repository's Git history are not saved; without Git, every changed script is. Nothing reads these files, delete them whenever you like. Rollback uses its own copy of the last version, `.cc-pills-previous.json`.
- **`settings.json`** is only written by `--configure`, and only when `statusLine` is missing. The old file is saved as `settings.json.bak.<random>` and permissions are kept. A `statusLine` that already runs the installed script is left as it is. With a different command, a symlinked file or invalid JSON the installer stops before copying anything.
- **All or nothing:** if replacing one script fails, the ones already replaced are restored. If that fails too, keep the recovery folder named in the message. A power cut or a forced kill can interrupt recovery.
- **`--with-conf`** creates the file before any script is replaced, and stops if it cannot. After a failed installation only a config file that this run created and nobody changed is removed.
- The folder for the scripts, and the folder of a new config file, must support hard links. The installer refuses the repository's own `src/` as the target, even through a symlink or with `--force`.

## Adding the setting by hand

Needed when `settings.json` is a symlink, for example into a dotfiles repository. Run `bash install.sh` and add this to the file:

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/statusline-command.sh\"",
    "refreshInterval": 2
  }
}
```

[`refreshInterval`](CONFIGURATION.md#periodic-refresh) keeps countdowns and highlights moving while Claude Code is idle.

## Updates and rollback

```bash
git pull && bash install.sh
bash install.sh --manage rollback main
```

`main` is the status line, as opposed to the plugin, not a Git branch. `bash install.sh --manage update main` does the same as `bash install.sh`. Rollback restores the last complete set of regular files from before a replacement and keeps your configuration. It stops if you edited an installed script. A bash panel you have since deleted stays removed. A first install, a reinstall after uninstalling, or a repair of an incomplete installation has no usable rollback point. After a rollback, `bash install.sh` brings the newer version back.

`--manage` takes `main`, `plugin` or `both`. With `both`, one part failing does not undo the other, and the command exits nonzero. Plain install and `--check` only manage scripts.

## Subagent rows

### The AgentRow plugin

```
/plugin install cc-pills-agent-row --marketplace LightYourJourney/cc-pills
```

One row per subagent: description · model and effort · tokens with a measured rate · context left · duration. The
description stays plain and brightest, the rest is dimmer, the rate is cyan, `ctx` is green, context left turns
yellow below 30% and red below 10% (with a `⚠` below 20%), and a `[failed]` / `[error]` tag is red, `[waiting]` /
`[pending]` yellow. These are the terminal's own 16 colours and dim, so the row works on dark and light themes. The plugin draws at Claude Code's
`AgentRow` render point and gets its data from Claude Code directly: no transcript parsing, no shared state, no lock. It
needs Claude Code ≥ 2.1.330 (earlier builds were not checked for `AgentRow`).

To update it, run these in a terminal, then restart Claude Code:

```bash
claude plugin marketplace update cc-pills
claude plugin update cc-pills-agent-row@cc-pills
```

For a new plugin installation on Claude Code 2.1.346, you can choose `bash install.sh --manage install plugin` instead. It
registers a managed local marketplace at user scope, which adds `--manage update plugin` and `--manage rollback plugin`.
Restart Claude Code afterwards. The tool leaves marketplaces it did not create alone. On other CLI versions, manage the plugin with Claude Code.

### The older bash panel

> **Deprecated upstream.** Claude Code 2.1.330–2.1.332 says
> `subagentStatusLine is deprecated in favor of mods and will stop working in a future
> release`, warns once per session, and has dropped the section from the official docs. The
> script still works and stays until upstream actually stops calling it (bug fixes only).

Use it only on Claude Code < 2.1.330, or if you prefer it. Run `bash install.sh --with-subagent` and add:

```json
{
  "subagentStatusLine": { "type": "command",
                          "command": "bash \"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/subagent-statusline.sh\"" }
}
```

It shows the same content without colours. Once installed, `bash install.sh` keeps it up to date.

Use one panel or the other. To switch to the plugin, remove `subagentStatusLine` from `settings.json` and delete
`~/.claude/subagent-statusline.sh`: `--check` keys off that file and reports "panel installed but not configured" while it is there.

Both panels shorten the description on narrow terminals, then drop less important metrics if the remaining text still does not fit. Context warnings and task status stay visible whenever there is room.

## Supported systems

| Environment | Supported | Notes |
|---|---|---|
| macOS + Homebrew bash 5.x | yes | primary target |
| macOS stock `/bin/bash` 3.2 | re-exec | jumps to a ≥4.2 build at `/opt/homebrew/bin/bash` etc. Without one the status line falls back to the minimal line and the installer refuses |
| Linux (GNU coreutils) | yes | full suite passes on Debian 12 (bash 5.2 / Python 3.11); CI runs the full suite (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS); built-in themes when there is no iTerm profile |
| bash 4.2–4.4 | yes | CI runs the full suite on a source-built bash 4.2.0 on every push to main and every PR (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS); 4.3 / 4.4 are not run separately. Three 4.2-only differences were found and fixed earlier: empty-format `printf -v`, second-granularity `-nt` and unbound expansion of empty arrays under `set -u` |
| BSD `stat` / `mktemp` | yes | 6-X `mktemp` templates, atomic `mv` |
| `TMPDIR` unset / trailing slash / spaces or CJK | yes | normalised to the same private root |
| python3 ≥ 3.9 | yes | CI runs the full suite on Python 3.9 (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS); below 3.9 the installer refuses and the diagnostic reports FAIL |
| jq 1.6 | yes | What Debian 12 / Ubuntu 22.04 ship; CI runs the full suite on it in its own job (except the concurrent panel-write case and the system-bash-3.2 cases, which only run on macOS). jq 1.7 relaxed object-literal syntax — 1.6 rejects `{k: $n + 1}` outright |
