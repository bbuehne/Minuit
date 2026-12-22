# Getting started

This page takes you from nothing to a live view of one beads repo: install Minuit, start it, register a repo, and check that it updates. It takes about ten minutes.

Minuit only reads your beads. It never changes an issue, and it listens only on your own computer (`127.0.0.1`).

## What you need

- **bd** (beads), on your `PATH`. Minuit was tested with bd 1.2.2 and 1.4.2. Another version works, but Minuit shows a warning that it hasn't been tested with it.
- **uv**, the Python project tool. uv fetches a suitable Python (3.11 or newer) for you if you don't have one.
- **A beads repo**: a folder where `bd init` has been run, so it has a `.beads` folder.
- **Claude Code**, only if you want to register repos with `/minuit register`. It is optional; you can edit a file instead.

Windows is the tested platform. The automated tests also pass on macOS and Linux, but Minuit has not been used on them yet.

## 1. Install Minuit

### From GitHub

This puts a `minuit` command on your `PATH`, in its own environment, without a clone:

```sh
uv tool install git+https://github.com/bbuehne/Minuit
```

The repository is public, so no GitHub account is needed. Tested on Windows on 2026-12-12, and again from scratch on 2026-12-22: the installed Minuit served its pages, styles and scripts, and `uv tool upgrade minuit` moved it to the latest commit.

This installs the newest code. To stay on a release instead, add its tag from the [releases page](https://github.com/bbuehne/Minuit/releases), such as `git+https://github.com/bbuehne/Minuit@v0.1.0`. A tagged install stays on that version until you install another tag. What changed is in the [changelog](../CHANGELOG.md).

To update later:

```sh
uv tool upgrade minuit
```

To remove it: `uv tool uninstall minuit`. Your config and history in `~/.minuit` stay.

The run-at-login scripts run Minuit from a clone. With a tool install, start `minuit` some other way, or use a clone for run-at-login.

### From a clone

Clone the repository and install its dependencies:

```sh
git clone https://github.com/bbuehne/Minuit
cd Minuit
uv sync
```

From a clone, you start Minuit with `uv run minuit` instead of `minuit`. Everything else on this page is the same.

You don't need Node or npm. The web page's styles and scripts are already built and included.

## 2. Start Minuit

```sh
minuit
```

or, from a clone:

```sh
uv run minuit
```

Leave this window open: Minuit runs until you close it or press Ctrl+C.

Open <http://127.0.0.1:8765/> in your browser. With no projects yet, the overview says "No projects registered yet" and tells you where the config file is. That is expected.

To use another port, set `MINUIT_PORT` before starting, or set `port` in the config file. See the [configuration reference](configuration.md).

## 3. Register a repo

Pick **one** of these two ways. Minuit notices the change within a few seconds; you don't need to restart it.

### Option A: `/minuit register` in Claude Code (optional)

This needs the companion mod, a Claude Code plugin that ships in this repository. Install it once.

From a clone, in PowerShell:

```powershell
claude plugin marketplace add C:/path/to/Minuit
claude plugin install minuit-companion@minuit
```

or in a POSIX shell:

```sh
claude plugin marketplace add /path/to/Minuit
claude plugin install minuit-companion@minuit
```

From GitHub (tested on Windows on 2026-12-22):

```sh
claude plugin marketplace add bbuehne/Minuit
claude plugin install minuit-companion@minuit
```

Then open a Claude Code session in your beads repo and type:

```
/minuit register
```

What it does:

- It adds the repo to Minuit's `config.toml`, creating the file if needed. From a git worktree, it adds the main checkout instead.
- The project is named after the folder. If another project already has that name, give this one a name of its own: `/minuit register <name>`.
- It then asks the running Minuit whether it picked up the change, and tells you. If Minuit is watching the repo, it prints the address to open.
- It only edits the `[[project]]` entries. Other settings and comments in the file stay as they were.

Two related commands:

- `/minuit list` (or just `/minuit`) shows what Minuit watches, marks the current repo, and says whether Minuit is running.
- `/minuit unregister` takes the current repo out. Minuit keeps its history, which comes back if you register it again.

The mod does more than register repos (heartbeats, actor names). See its [README](../companion/minuit-companion/README.md).

### Option B: edit the config file

Create or open the config file:

- Windows: `%USERPROFILE%\.minuit\config.toml`
- macOS and Linux: `~/.minuit/config.toml`

Add one `[[project]]` entry per repo, with the path to the folder that contains `.beads`:

```toml
[[project]]
path = "C:/path/to/your-repo"
```

Use forward slashes in the path, even on Windows. Save the file.

That is the only required setting. Names, groups, board lanes and the rest are optional; they are all in the [configuration reference](configuration.md).

If one project has a problem (for example a path that isn't a beads repo), Minuit leaves out that project, says why at the top of the overview, and watches the others. If the file itself has a mistake, such as a missing quote, Minuit keeps what it already watched and shows the error there until you fix it.

## 4. Check that it works

Go back to <http://127.0.0.1:8765/>. You should see a card for your repo with its open work and progress. Click it for the project's own page; the menu at the top also has the feed and search.

Now make a change in the repo, for example:

```sh
bd create "Try Minuit"
```

Within a few seconds, without reloading, the new issue appears on the project's page and in the overview's recent changes.

If nothing appears, check:

- The terminal where Minuit runs. It logs what it is doing, including errors.
- The top of the overview, for a configuration problem.
- That `bd` runs in that terminal. If Minuit can't find bd, set its path in the config file (`bd`, see the [configuration reference](configuration.md)).

More causes and fixes are in [troubleshooting](troubleshooting.md).

## 5. Open it on your phone (optional)

Minuit listens only on your own computer, so a phone can't reach it directly. To use it from a phone, put it behind Cloudflare Tunnel and Cloudflare Access, then open it in the phone's browser, or install it as an app if you turn that on. Without this, Minuit works only on the computer it runs on.

The steps are in [remote access](remote-access.md).

## Next steps

- **Start Minuit when you log in**, so it is always running. On Windows, a script registers a Task Scheduler task; on macOS and Linux (untested), a script installs a launchd agent or systemd user unit. Both run Minuit from a clone. See [run at login](run-at-login.md).
- **Watch a team's projects**, on a shared Dolt server or synced through git. See [teams](teams.md).
- **Change what Minuit shows**: names, groups on the overview, board lanes, gates. See the [configuration reference](configuration.md).
- **See which optional features fit your projects** on the **Feature tour** page (linked from Settings), or with the companion mod's `/minuit tour`. It shows only when you open it.
- **See which agent is on which issue** with the companion mod's heartbeats. See its [README](../companion/minuit-companion/README.md).
