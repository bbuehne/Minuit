# Troubleshooting

This page lists problems you might see, what causes them, and how to fix them. Each section starts with what you see. The messages in quotes are the ones Minuit actually shows; parts in angle brackets, such as `<path>`, are filled in with your details.

Settings named here are described in full in the [configuration reference](configuration.md).

## First, where to look

Minuit tells you about problems in four places.

- **The overview page.** A config problem shows at the top as "Configuration problem: …". A project that can't refresh shows a "not updating" badge and a "Stale." message on its card. Warnings show on the card as "Warning: …".
- **The settings page.** **Settings** in Minuit's menu shows the config file Minuit reads, when it last loaded it, the settings it is running with, the bd it found and its version, and any config problem.
- **The health check.** `/healthz` reports whether Minuit is running, any config problem, and which projects are stale or still loading:

  ```powershell
  Invoke-RestMethod http://127.0.0.1:8765/healthz
  ```

  ```sh
  curl -s http://127.0.0.1:8765/healthz
  ```

- **Minuit's log.** Minuit writes its log to the console it runs in and to `minuit.log` in its own folder. To see the newest lines, in PowerShell:

  ```powershell
  Get-Content "$HOME\.minuit\minuit.log" -Tail 50 -Encoding utf8
  ```

  ```sh
  tail -n 50 ~/.minuit/minuit.log
  ```

  If you set `MINUIT_HOME`, look there instead. At 1 MB the file becomes `minuit.log.1` and a new one starts; the three newest old files are kept. Page requests appear only in the console.

  Press Ctrl+C to stop it, then start the task again with `Start-ScheduledTask -TaskName Minuit`.

If you use another port, put it in place of `8765` in these commands.

## Starting Minuit

### "Minuit can't start: another program already uses port `<port>`"

You see this in the console when you run `uv run minuit`, and in `minuit.log`. Minuit stops with exit code 1. The end of the line names the setting the port comes from: `port in config.toml`, `proxy_port in config.toml` or `MINUIT_PORT`.

**Cause.** Another program is already using that port. For `port` it is often another copy of Minuit, for example the startup task. Docker and other developer tools can hold a port too.

**Fix.** Put the port from the message in place of `8765` below.

1. Check whether Minuit is already running: open `http://127.0.0.1:8765/healthz`. If it answers, Minuit is running and you don't need a second copy.
2. If something else holds the port, find it:

   ```powershell
   Get-NetTCPConnection -LocalPort 8765 -State Listen | ForEach-Object { Get-Process -Id $_.OwningProcess }
   ```

   ```sh
   lsof -iTCP:8765 -sTCP:LISTEN
   ```

3. Stop that program, or give Minuit another port: change the setting the message names (see the [configuration reference](configuration.md#port)). If you change `proxy_port`, point your tunnel or proxy at the new port too.

If Minuit stops with "MINUIT_PORT must be a number from 1 to 65535, not `<value>`", correct or remove that environment variable.

If the startup task's copy of Minuit can't get the port, it tries again after 5 seconds, then waits longer after each quick failure, up to a minute. It keeps trying until the port is free.

### `uv run minuit` fails while Minuit is already running

**Cause.** `uv run` first brings the environment up to date. On Windows it can't replace `minuit.exe` while a copy of Minuit is using it. The exact message uv prints has not been recorded here.

**Fix.** Stop the running copy first (`Stop-ScheduledTask -TaskName Minuit` if the startup task runs it). Or skip the update step with `uv run --no-sync minuit`. With `--no-sync` you still need a free port.

### The startup task can't be replaced: "Access is denied" (0x80070005)

You see this when you run `scripts\install-startup.ps1` again.

**Cause.** The task was first created from an administrator PowerShell window. Windows then lets only an administrator window replace it.

**Fix.** Run the script again from an administrator PowerShell window:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-startup.ps1
```

The task still runs as you, without administrator rights. More about the startup task is in [Run at login](run-at-login.md).

## Configuration problems

### "Configuration problem: …" at the top of the overview

**Cause.** `config.toml` didn't load. The rest of the message says why; the list below gives each message and its fix.

"**Not watching `<name>`: …**" is different: the file loaded, and only that project is left out. The others are watched. The same list explains its message. Minuit looks again every minute, so once the repo is back or the entry is fixed, the project appears by itself.

For a "Configuration problem", what Minuit does next depends on when it started:

- **While Minuit is running:** it keeps watching the projects it already had and shows the message until you fix the file. You don't need to restart.
- **When Minuit starts:** it starts with no projects at all and serves on the default port (8765, or `MINUIT_PORT`), because it couldn't read the `port` setting either.

Messages about one project begin with "project #N", counting `[[project]]` tables from the top of the file.

| Message | Cause and fix |
|---|---|
| "cannot read `<file>`: …" | The file isn't valid TOML, or can't be opened. The rest of the message names the line. Fix the TOML. |
| "cannot read `<file>`: it is not UTF-8 text; save it as UTF-8" | The file was saved in another encoding, for example by `>` in Windows PowerShell 5. Save it again as UTF-8. |
| "cannot read `<repo>`/.beads/metadata.json: …" | That repo's beads settings file is damaged. Run `bd ready` there to see whether bd can still read it. |
| "`<file>`: bd must be the path of the bd program, in quotes" | Write it as text, such as `bd = "C:/path/to/bd.exe"`. |
| "could not start watching `<project>`: …" or "could not apply `<file>`: …" | Something Minuit didn't foresee went wrong; the other projects keep running. Save `config.toml` again or restart Minuit to try once more, and please report it with the details from the log. |
| "`<file>`: use [[project]] tables for projects" | Projects were written as `[project]` (one table) or `project = …`. Write each one as `[[project]]`. |
| "`<path>` was not found: it was moved or deleted, or its drive is offline" | The folder in `path` isn't there. Connect the drive, or correct `path`. A relative path is taken from the folder that holds `config.toml`. |
| "`<path>` is not a beads repo: `<path>`/.beads/metadata.json not found" | `path` doesn't point at the folder that contains `.beads`. Point it at the repo's top folder. A relative path is taken from the folder that holds `config.toml`. |
| "cannot read `<path>`/.beads/metadata.json: …" | The repo's metadata file is damaged or locked. Check it with `bd` in that repo. |
| "project #N: 'path' (a repo on this computer) or 'remote' (a team mirror) is required" | The project has neither. Add one. |
| "project #N: give either path (a repo on this computer) or remote (a team mirror), not both" | Remove one of them. |
| "project #N (`<path>`): dolt_mode is `<mode>`; Minuit reads embedded and server modes" | The repo uses a beads storage mode Minuit doesn't read. |
| "project #N (`<path>`): .beads/metadata.json has no project_id" | The repo's metadata has no `project_id`, which Minuit needs to tell projects apart. Minuit can't watch the repo until it has one. |
| "project #N (`<path>`): the project_id in .beads/metadata.json is not a plain id …" | The `project_id` holds something other than letters, digits, dots, dashes and underscores. bd doesn't make ids like that, so check where the repo came from before you use it. |
| "project #N: remote must be the team's Dolt remote URL, e.g. git+https://host/org/repo.git" | `remote` is empty or isn't text. |
| "project #N: remote must not contain a user name or token; let git's credential manager supply them" | The URL has a password (`name:secret@`) before the host, or, over https, any `name@` or `token@`. Remove it, and let git's credential manager supply them. Over SSH a user name alone (`git+ssh://git@host/...`) is accepted. See [A team mirror can't pull](#a-team-mirror-cant-pull). |
| "project #N (`<path>`): a mirror should be embedded mode, found `<mode>`" | Minuit's own copy of a team's beads, under `mirrors`, isn't what it expects. See [A team mirror can't pull](#a-team-mirror-cant-pull). |
| "project #N: lane_prefixes must be a list of strings" | Write it as `lane_prefixes = ["model:", "layer:"]`. |
| "project #N: stale_minutes must be a positive whole number" | Use a whole number above 0, without quotes. |
| "project #N: gate_label must be text" | Put the label in quotes. |
| "project #N: group must be non-empty text" | Give the group a name, or remove the line. |
| "project #N: poll_seconds must be a number from 1 to 3600" | Use a number in that range. |
| "project #N: pull_seconds must be a number from 10 to 86400" | Use a number in that range. |
| "project #N: project names must be unique, and an earlier project is already called `<name>`; …" | Two projects have the same name, ignoring case and punctuation. A project with no `name` is named after its folder, so two repos in folders with the same name clash. Give one a `name`. |
| "`<file>`: port must be a number from 1 to 65535" | Use a whole number in that range, without quotes. |
| "`<file>`: [access] must be a table" or "[auth] must be a table" | Write it as a section (`[auth]`), not `auth = …`. |
| "`<file>`: host is …, so other computers on your network can reach Minuit, and [auth] required = false would let them in …" | Set `required = true`, or add `allow_anonymous_on_network = true` under `[auth]` if you mean it. Until then Minuit listens on `127.0.0.1` only (at startup) or keeps its current settings (while running). |
| "`<file>`: host must be an IP address …" | Give an address such as `"0.0.0.0"` or `"192.168.1.5"`, or a host name, without `http://` or a port. |
| "`<file>`: [auth] provider must be one of none, cloudflare-access, jwt" | Use one of those values. |
| "`<file>`: [auth] jwks_url must be the https:// address …", "issuer must be …", "audience must be …", "header must be …" or "algorithms must be a list from …" | Fix that setting; see [Another sign-in service](configuration.md#another-sign-in-service-provider--jwt). |
| "`<file>`: [auth] header, … only apply with provider = \"jwt\"" | Set `provider = "jwt"`, or remove those settings. |
| "`<file>`: [auth] has no setting …" | Check the spelling; the settings are `algorithms`, `allow_anonymous_on_network`, `audience`, `header`, `issuer`, `jwks_url`, `provider`, `required` and `team_domain`. |
| "`<file>`: give team_domain and audience in [auth] or in [access], not both" | Keep them in one section. |
| "`<file>`: [auth] provider is "none", but Cloudflare Access settings are given; …" | Set `provider = "cloudflare-access"`, or remove `team_domain` and `audience`. |
| "`<file>`: [auth] team_domain …" or "[access] team_domain must be a host name such as yourteam.cloudflareaccess.com" | Give just the host name, without `https://` or a path. |
| "`<file>`: [auth] audience …" or "[access] audience must be the Access application's AUD tag" | Copy the AUD tag from the Cloudflare dashboard. |

### "Configuration problem: bd was not found on PATH; set MINUIT_BD to the bd executable"

**Cause.** Minuit can't find `bd`. While this message shows, Minuit watches **no** projects, not just one.

**Fix.** Give Minuit the full path to bd, either with `bd = "C:/path/to/bd.exe"` in `config.toml` or with `MINUIT_BD` (see the [configuration reference](configuration.md#bd)). Minuit started at login sees the `PATH` of your login, which may differ from a terminal where you just installed bd.

The same applies to these two messages:

- "configured bd path does not exist: `<path>`": the `bd` setting or `MINUIT_BD` names a file that isn't there.
- "bd on PATH is a wrapper (`<path>`) and its bd.exe was not found at `<path>`; set MINUIT_BD to the bd executable": `PATH` finds a `bd` that isn't `bd.exe`, and Minuit can't find the real `bd.exe` of the npm package next to it. Minuit never runs bd through the npm wrapper, because stopping the wrapper can leave bd running and holding the lock your agents need.

- "bd on PATH is a script (`<path>`) and the bd binary it starts was not found at `<path>`; set MINUIT_BD to the bd executable" (macOS and Linux): the `bd` on `PATH` leads to a script (one starting with `#!`), and there is no bd program beside it. Minuit finds the binary of the npm package and of Homebrew on its own; for other installs, set `bd` or `MINUIT_BD` to the bd program itself. (macOS and Linux are untested on a real computer; this is checked by tests that run on both.)

### The overview says "No projects registered yet"

**Cause.** `config.toml` has no `[[project]]` entries, or Minuit is reading a different file from the one you edited.

**Fix.** Add a project with the companion mod's `/minuit register`, or by hand (see the [configuration reference](configuration.md#project-one-per-repo)). The message names the file Minuit reads. If you set `MINUIT_HOME` or `MINUIT_CONFIG`, check that Minuit was started with the same value.

### A change to `port` did nothing

**Cause.** `port` is read only when Minuit starts. The log says "port changed to `<port>` in the config; restart Minuit to use it".

**Fix.** Restart Minuit.

## A project is not updating

### The card says "not updating" and "Stale. Showing the last good data from …"

The full message reads "Stale. Showing the last good data from `<time>`. Refresh failed at `<time>`: `<error>`. Retrying automatically."

**Cause.** Minuit's last attempt to read the project failed. It keeps showing the last data it read successfully and never shows half a reading. It tries again after 5 seconds, then 10, 20 and so on, up to every 5 minutes. When a try succeeds, the message goes away by itself.

**Fix.** Read the error at the end of the message:

| Error | Cause and fix |
|---|---|
| "bd `<command>` timed out after 30s" | bd took too long, for example while an agent held the database for a long write. Minuit stopped it, and anything it had started, such as git. If it keeps happening, run the same bd command in the repo and see how long it takes. |
| "bd `<command>` failed (exit `<code>`): `<bd's message>`" | bd itself reported an error. The end of the message is bd's own text. Run `bd ready` in the repo to see the same error. |
| "could not start bd: …" | Windows couldn't start the bd program. Check the `bd` setting. |
| "bd `<command>` printed output that is not UTF-8", "… did not print valid JSON: …", "… did not print a list of issues", "could not read the bd version from: …" | bd's output wasn't what Minuit expects. This usually means a bd version Minuit wasn't tested with. See [the bd version warning](#warning-bd-is-version--minuit-was-tested-with-122). |
| "no embedded Dolt manifest under `<path>`/.beads/embeddeddolt; only embedded-mode beads repos are supported" (sometimes after "cannot read the Dolt manifest:") | Minuit can't find the database file it watches for changes. The repo may not have a local beads database yet. Run any `bd` command there, such as `bd ready`, and check that it works. |
| "more than one Dolt database under `<path>`/.beads/embeddeddolt: …" | The repo has two databases, so Minuit can't tell which one bd uses. Minuit can't watch this repo until there is one. |
| "cannot reach the shared Dolt server: …" | See [Shared Dolt server projects](#a-shared-server-project-is-stale-dolt-server-unreachable). |
| "unexpected error (`<kind>`: `<message>`)" | Something Minuit didn't foresee went wrong. "database is locked" means another program has Minuit's own `minuit.db` open. "database or disk is full" means the disk that holds Minuit's folder has no room; free some. Minuit keeps retrying, and no change is lost meanwhile. If the message stays, please report it with the details from Minuit's log. |
| "cannot update the team mirror from `<remote>`: …" | See [A team mirror can't pull](#a-team-mirror-cant-pull). |

### "History problem: Minuit's stored history (minuit.db) was damaged"

**Cause.** Minuit couldn't read its own database when it started, for example after a disk error or a copy that was cut short. It started a new one. Issues are not affected, because they come from bd. Earlier changes in the feed, and what Insights and People work out from them, may be missing.

**Fix.** Nothing is needed to carry on. The old file is kept in Minuit's folder as `minuit.db.damaged-<date>`. If you have a backup of `minuit.db`, stop Minuit, put the backup in place and start it again. Delete the damaged file when you no longer want it. The message goes away the next time Minuit starts.

### "Not updating. Minuit's checks of this project have stopped"

**Cause.** Minuit checks every project at least once a minute (a shared-server project more often, a team mirror every `pull_seconds`), and each check ends in a result or an error. Here neither came for 10 minutes, or three times the interval if that is longer. Something Minuit didn't foresee stopped the checks. The data shown is the last it read.

**Fix.** Restart Minuit. Then please report it, with the lines about the project from `minuit.log`; one of them says "no check has finished for … minutes".

Each card and project page also says when the project was **last checked**. While Minuit works, that is a minute or so ago for most projects.

### The card says "checking for changes" or "loading"

**Cause.** Minuit has just started, or the project was just added. Minuit shows its pages at once, with the data it saved last time, and asks bd for the current state in the background. "loading" means it has never read this project, so it has nothing to show yet.

**Fix.** Wait. It normally takes a few seconds, longer for a large project or a team mirror's first copy. If bd fails or passes its time limit, the card changes to "not updating" and gives the reason.

### Changes take a while to appear, or don't appear, and there's no error

**Cause.** How Minuit notices a change depends on the kind of project:

- **A repo on this computer** (the usual kind): Minuit watches a file inside `.beads` that changes on every bd write. Reading with bd doesn't change it, so reads never trigger a refresh. A change normally appears within a few seconds. If a file notification is missed, Minuit checks the file again once a minute anyway.
- **A shared Dolt server project:** Minuit asks the server every `poll_seconds` (default 5).
- **A team mirror:** Minuit pulls the team's changes every `pull_seconds` (default 60). A teammate's change appears only after they push it and Minuit's next pull.

Some other things that look like "not updating":

- **Only changes to bd's database count.** Minuit doesn't watch `.beads/issues.jsonl`. A change to that file alone, by hand or from git, starts no refresh. Whether bd itself picks such a change up has not been checked.
- **The browser lost its live connection.** The page header says "Live: connected" when it is receiving changes. "reconnecting" means it is trying to connect again. "update failed; retrying" means the page couldn't get the latest data; it asks again by itself, after 2 seconds at first and then up to once a minute. Reload the page if either stays.
- **The task is quiet, not Minuit.** The project page's list "In progress, no update for more than N minutes" means the issue itself hasn't changed in bd, not that Minuit stopped updating. Change the time with `stale_minutes`.

**Fix.** Wait for the interval that applies. If nothing appears after that, check `/healthz` and the log (see [First, where to look](#first-where-to-look)).

## Warnings on a project card

### "Warning: bd is version …; Minuit was tested with 1.2.2 and 1.4.2"

The full message reads "bd is version `<version>`; Minuit was tested with 1.2.2 and 1.4.2. Check that counts still match bd."

**Cause.** Your bd is a different version from the one Minuit was tested with. Minuit keeps working, but a new bd may report things differently.

**Fix.** Compare the card with bd's own answers. In the repo, run `bd ready` and `bd blocked` and check that the counts match the card. If they match, you can carry on. If they don't, please report it, with both bd versions.

### Changes show without a name

The feed names who made a status change, claim, close or priority change. Other changes (notes, labels, new issues) never carry a name.

**Cause and fix.** It depends on where the project comes from:

- **A team mirror with bd 1.3 or newer.** The names don't reach the mirror. From 1.3 on, beads keeps the record of who did what only in the clone where it was done. Minuit can't get around this. To see names for a team on a newer bd, use a [shared Dolt server](teams.md).
- **A team mirror with bd 1.2.** Install [Dolt](https://github.com/dolthub/dolt), which Minuit uses to read the names.
- **Your own project, after a `bd dolt pull`.** Teammates' changes arrive without names if the team uses bd 1.3 or newer, for the same reason.
- **Many issues changed at once.** With bd 1.3 or newer, Minuit asks bd about each changed issue, and stops at 40 per update. The rest show without a name.
- **Anything else.** Look in the log for "cannot read who made the changes".

### "Warning: Minuit's reading of blocked/ready differs from bd's: …"

**Cause.** Minuit works out the dependency chains itself, for the dependency explorer. This warning means its own answer about which issues are ready or blocked differs from bd's. The list names the issues, grouped as `ready_only_in_bd`, `ready_only_in_minuit`, `blocked_only_in_bd` and `blocked_only_in_minuit`.

The counts, the board and the ready and blocked marks still come from bd, so they are right. What may be wrong is how the explorer draws the chains for the issues named.

**Fix.** Check for the bd version warning above; a new bd that changed its rules is the likely cause. If your bd is one of the tested versions, please report it with the issue ids from the warning.

### "Warning: Dependency cycles found: …"

**Cause.** Some issues wait on each other in a loop, so none of them can become ready. bd refuses to create a loop itself, so it usually comes from an import or a merge.

**Fix.** Remove one of the dependencies in the loop with bd. The warning lists the issues in each loop.

## What waits for you (Eponine)

Only with an [`[eponine]`](configuration.md#eponine-what-waits-for-you-optional) section.

### "What waits for you may be out of date or missing: …"

Minuit can't read your queue. The message says why, and Settings shows the same. Minuit keeps trying, at least once a minute, and reads the key file again each time.

- **"no key yet"**: save the key as `eponine.key` in the folder the message names.
- **"doesn't accept the key"** or **"needs a client key that can see"**: issue a new key with `--kind client --scopes see` and replace the file's contents.
- **"can't reach"**: check `url`, and that the server runs. The last known items stay on show.
- **"answered with a redirect"**: a sign-in page stands in front of Eponine. Let its `/v1` addresses through without it.

### Items wait in Eponine, but the card shows none

- Only sessions that are still running count. A closed session's questions stay in Eponine and come back when the session is resumed.
- The session must be on this computer. If Settings says that no running session is on this computer, set [`machine`](configuration.md#machine) to the name Eponine shows.
- The session's project folder must be the repo Minuit watches, or a worktree of it.
- From another device, you must be in [`[eponine]` `readers`](configuration.md#eponine-readers).

## Issue lists in Eponine

Only for projects with [`publish_issues`](configuration.md#publish_issues). **Settings**, opened on the computer Minuit runs on, shows each list and any problem. Minuit keeps trying.

- **"no key yet"**: save a key with the scope `lists:publish` as `eponine-lists.key` in the folder the message names. The see-only key in `eponine.key` doesn't work here.
- **"it needs the scope lists:publish"**: the file holds another kind of key. Issue one with `--kind client --scopes lists:publish`.
- **"the list is from the future"**: this computer's clock is more than 5 minutes ahead. Set it right.
- **"holds a newer list for this project"**: another computer with your key publishes the same project, or Eponine already keeps 100 lists. Turn `publish_issues` off on one of the computers.
- **"being deleted" stays**: Eponine can't be reached or refuses the key. Minuit needs a working `eponine-lists.key` to delete a list.
- **"kept for now"**: a project that asks for its list can't be read, such as one on an offline drive, so Minuit can't tell whose list this is and deletes nothing.
- **"eponine-lists.json is damaged"**: Minuit no longer knows what it sent, so it stops. Delete the file to start again. A list you had turned off then stays in Eponine until 30 days after it was last sent.
- **"not sent since Minuit started"** with no problem: the project itself isn't up to date yet. See its page.

## Open in Folio

Only with [`[folio]`](configuration.md#folio-open-a-file-in-folio-optional).

- **No button.** It is on an issue's page only, for project files the issue names, and only when you open Minuit on the computer it runs on. **Settings** there says whether `proxy_port` or the program is missing. Team mirrors have no files.
- **"Asked Folio", but nothing opens.** Look at Folio's window: it may be asking you, or say that it doesn't open this file that way. Folio never tells Minuit which. It doesn't open files that usually hold secrets, or projects on a network drive.
- **"Folio isn't running, or it runs as administrator"**: start Folio normally. Minuit doesn't start it.
- **"Folio doesn't take such requests now"**: in Folio, turn on **Settings > Connections > Programs may ask to open files**.
- **"Folio is busy with another request"**: a question is still open in Folio, or you said No less than half a minute ago.
- **"Folio gave no usable answer"**: Folio is older than 0.13, or didn't answer in time.
- **"This page is from before Minuit restarted…"**: reload the page.

## Team projects

Team setups are covered in the [teams guide](teams.md).

### A shared-server project is stale: "Dolt server unreachable"

The card shows "not updating". The error names a bd command, such as "bd sql select dolt_hashof_db() as h --json --readonly failed (exit 1): …", sometimes after "cannot reach the shared Dolt server:".

**Cause.** The shared Dolt server isn't running, or Minuit can't reach it. Minuit doesn't start the server; whoever runs it for the team does. Minuit's bd reads fail without starting a server of their own.

When the server is down, bd's message has been seen to read "Dolt server unreachable at `<host>:<port>`". Whether it always appears in the message Minuit shows has not been checked.

**Fix.** Start the server, or ask whoever runs it. Minuit tries again by itself, waiting up to 5 minutes between tries after many failures, so it may take that long to recover. You can check the server from the repo with `bd ready`.

### A shared Dolt server takes about 20 seconds to start

**This is a slow start, not an error, and dolt 2.8.4 fixes it.** On one Windows PC, `dolt sql-server` paused for about 22 seconds while starting whenever it hadn't run in the last minute or so. A restart soon after took about 1 second. The pause was the same with dolt 2.1.10, 2.8.2 and 2.8.3. It comes from inside dolt, not from Minuit or bd.

**Cause (found on that PC with dolt 2.8.2).** While starting, dolt's server reads the details of every drive on the computer. A mapped network drive whose server doesn't answer makes Windows wait about 20 seconds before giving up. Windows then remembers the failure for a short while, which is why a quick restart is fast. Telemetry settings don't change this.

**Fix.** Update dolt to 2.8.4 or newer: dolt fixed this in 2.8.4 (dolthub/dolt#12920), and its server no longer reads other drives while starting. On that PC, a cold start with the network drive offline then took under a second.

With an older dolt, check for a mapped drive that is offline: in File Explorer, under **This PC**, a network drive with a red cross, or a drive letter that doesn't open. Reconnect it, or disconnect it if you no longer use it (right-click it, then **Disconnect**). The pause then goes away.

To time it yourself, in PowerShell (replace `H` with the drive letter, and run it when the drive hasn't been used for a couple of minutes):

```powershell
Measure-Command { (New-Object IO.DriveInfo 'H').VolumeLabel }
```

During the pause, Minuit's reads fail and the project shows "not updating" for a while. Minuit recovers by itself at its next try once the server is listening.

### "Warning: this folder's bd is using its own Dolt server on port …"

The full message reads "this folder's bd is using its own Dolt server on port `<port>`, not the shared one on port `<port>`, so teammates' issues will not appear. Stop it with 'bd dolt stop' in that folder once the shared server is running."

**Cause.** If bd can't reach the shared server, for example when it was down during `bd init`, bd quietly starts a private server for that folder. That folder then sees none of the team's issues, and bd reports no error.

**Fix.** Do what the warning says: make sure the shared server is running, then run `bd dolt stop` in that folder. Minuit itself never runs that command, because it never changes your beads.

### A team mirror can't pull

The card shows "not updating" with "cannot update the team mirror from `<remote>`: …". Minuit keeps the last data it pulled.

**Cause.** Minuit keeps its own copy of the team's beads under `~/.minuit/mirrors` and pulls into it every `pull_seconds`. The pull or the first setup failed. Common reasons:

- **Credentials.** Minuit runs git so that it can never stop and ask for a password or open a sign-in window. If the remote needs a login and git has none stored, setup fails at once. For a GitHub repo over https the message ends "git cannot read `<remote>`: fatal: could not read Username for 'https://github.com': terminal prompts disabled" (recorded 2026-12-12). A repo that doesn't exist, or that your login can't see, gives "remote: Repository not found" or "fatal: repository '…' not found".
- **The remote has no beads data.** The address is a git repo, but nobody has pushed beads to it (no `refs/dolt/data`). The message says "`<remote>` has no beads data". Before the first setup Minuit checks this with `git ls-remote`, because bd itself waits without a word on such a remote.
- **The remote has no branch.** A Dolt remote on git needs the git repo to have at least one branch. Otherwise the message includes "git remote has no branches".
- **The path is too long (Windows).** Under very long folder paths the first setup fails with "'$GIT_DIR' too big". The default folder, `%USERPROFILE%\.minuit\mirrors\<name>-<code>`, is short enough; a long `MINUIT_HOME` or a long project `name` can make it too long.
- **The network or the remote is down.** Minuit tries again by itself.

**Fix.**

- For credentials: sign in once with git so it stores them, for example by cloning the repo yourself (for GitHub, `gh auth login` also works). Don't put a password or token in the `remote` URL; Minuit refuses one.
- For no beads data: check the address; if it's right, someone on the team runs `bd dolt push` with that remote.
- For no branch: someone with access to the remote pushes a branch to it.
- For path length: use a shorter `MINUIT_HOME` or a shorter project `name`.

A first setup that fails removes its half-made folder, so the next try starts clean. A new mirror shows no issues until its first setup finishes. The first fetch of a large team's history can take a few minutes; Minuit allows it 5 minutes.

## Companion mod

The companion mod is optional. Minuit works without it. See `companion/minuit-companion/README.md`.

### Heartbeats don't show

**Cause and fix.** Check these in order:

1. **The mod is installed and enabled** in the Claude Code session. See the mod's README.
2. **The agent has an issue.** The mod writes a heartbeat only for an agent that has claimed an issue (`bd update <id> --claim`, or `--status in_progress`), or commented on one. An agent with no issue writes nothing. Closing the issue ends its heartbeats.
3. **The repo is registered in Minuit.** Heartbeats are filed by the repo's beads `project_id`, and Minuit reads only the heartbeats of projects it watches.
4. **Both look in the same folder.** The mod writes to `heartbeats\<project_id>.jsonl` inside `MINUIT_HOME`, or inside `%USERPROFILE%\.minuit` when `MINUIT_HOME` isn't set. Minuit reads the same folder. If you set `MINUIT_HOME` for Minuit, set the same value where Claude Code runs too, or set the mod's `heartbeatDir` option to that folder.
5. **The issue isn't long closed.** Minuit drops heartbeats of issues closed more than a day ago.

To see whether the mod is writing anything, look at the newest lines:

```powershell
Get-ChildItem "$env:USERPROFILE\.minuit\heartbeats"
Get-Content "$env:USERPROFILE\.minuit\heartbeats\<project_id>.jsonl" -Tail 5
```

```sh
ls ~/.minuit/heartbeats
tail -n 5 ~/.minuit/heartbeats/<project_id>.jsonl
```

The repo's `project_id` is in its `.beads/metadata.json`.

### `/minuit register` messages

| Message | Cause and fix |
|---|---|
| "This folder is not in a beads repo (no .beads/metadata.json above it), so there is nothing to register." | Run it from inside the repo. |
| "`<folder>` uses beads in `<mode>` mode; Minuit reads embedded and server modes only." | Minuit can't read this repo. |
| "Minuit already watches this repo, as …" | Nothing to do. |
| "Minuit already has a project named … Give this one its own name: /minuit register &lt;name&gt;" | Two repos have the same folder name. Give this one a name. |
| "`<file>` changed while this ran; nothing was written. Run the command again." | Something else saved the file at the same moment. Run it again. |
| "Minuit is not answering on port `<port>`; it will pick this up when it next starts." | Minuit isn't running, or runs on another port. The mod looks on `MINUIT_PORT` from the Claude Code session, then `port` in `config.toml`, then 8765. If you start Minuit with a different `MINUIT_PORT`, set the same value for Claude Code. |
| "Minuit did not apply it: `<problem>`" | The file now has a config problem. See [Configuration problems](#configuration-problems). |
| "Minuit has not picked it up yet. A Minuit started before this version reads the file only at startup: restart it." | Restart Minuit. |

## Remote access and the installed app

Remote access is optional. Without it, Minuit works on this computer only. Setup is in [Remote access](remote-access.md).

### "Forbidden: remote access is not configured ([auth] in config.toml)"

**Cause.** The request came through Cloudflare Tunnel or another proxy, and `config.toml` sets no sign-in: no `[auth]` or `[access]` section, or `provider = "none"` with `required` left at `true`. Minuit then refuses every request that arrives from elsewhere. A request that carries a proxy's header, such as `X-Forwarded-For`, counts as from elsewhere even when the proxy runs on this computer.

**Fix.** Set up Cloudflare Access in `[auth]` (see [remote access](remote-access.md) and the [configuration reference](configuration.md#auth-sign-in-optional)). It applies at once; you don't need to restart.

Minuit decides a request is remote when it carries any header Cloudflare adds, or when its address isn't `127.0.0.1`, `localhost` or `[::1]`. So opening Minuit on this computer under another name, such as an alias in your hosts file, is also refused. Use `http://127.0.0.1:8765` or `http://localhost:8765` on this computer.

### A red banner: "This Minuit is open" or "Sign-in is not required"

**Cause.** `config.toml` sets `required = false` under `[auth]`. Anyone who can reach Minuit through your tunnel or proxy can read everything in it: without signing in at all ("open", with `provider = "none"`), or without having to ("not required", with Cloudflare Access). Minuit's log has the same warning.

**Fix.** If you didn't mean that, set `required = true` under `[auth]` (see the [configuration reference](configuration.md#auth-sign-in-optional)). Open pages reload and the banner goes. If you did mean it, the banner stays: it is there so nobody forgets.

### "Forbidden: no Cloudflare Access token" or "Forbidden: invalid Cloudflare Access token: …"

**Cause.** The request came through the tunnel without a valid Cloudflare Access sign-in for your Access application. "invalid" is followed by the reason, such as an expired token, or a token for a different audience or team domain.

**Fix.** Check that the tunnel's hostname is protected by your Cloudflare Access application, and that `team_domain` and `audience` (in `[auth]` or `[access]`) match that application. With `required = false`, a request with no token gets in, but an invalid one is still refused. Minuit's log records each refused request with the reason.

### "Forbidden: no sign-in token" or "Forbidden: invalid sign-in token: …"

**Cause.** With `provider = "jwt"`, the request had no token in the header Minuit reads, or the token failed the check. "invalid" is followed by the reason, such as an expired token, a wrong issuer or audience, or a signature that doesn't match the keys at `jwks_url`.

**Fix.** Check that your sign-in service adds the token to requests it passes on, in the header `header` names (with `Authorization`, as `Bearer <token>`), and that `issuer` and `audience` match the token's `iss` and `aud` exactly. Decoding one of its tokens (they are readable, only signed) shows those values. Minuit's log records each refused request with the reason.

### "Forbidden: this host name is not in [auth] hostnames"

**Cause.** `config.toml` lists `hostnames` under `[auth]`, and the request came from elsewhere under another name, or your proxy replaces the name.

**Fix.** Add the name or IP address you use, without the port, to [`hostnames`](configuration.md#hostnames). It applies within a few seconds.

### "Forbidden: another web site made this request"

**Cause.** A page on another site asked your Minuit for something in the background. Minuit refuses that; following a link works.

**Fix.** Nothing to fix in Minuit. Open Minuit directly.

### A project is missing when you open Minuit from another device

**Cause.** The project has [`readers`](configuration.md#readers), and the email you signed in with isn't on it. Someone not signed in (with `required = false`) sees only projects without `readers`, and so does a sign-in with no email.

**Fix.** Add your email, or `"*@yourdomain"`, to that project's `readers`. On the computer running Minuit every project shows, whatever `readers` says.

### The phone's browser doesn't offer "Install app" or "Add to Home screen"

**Cause.** The installable app is off, which is the default.

**Fix.** Set `pwa = true` under `[features]` in `config.toml` (see the [configuration reference](configuration.md#pwa)), then reload the page on the phone. It applies within a few seconds; you don't need to restart.

### The installed app says "PC offline since …"

**Cause.** The app couldn't get an answer from Minuit. It shows the last state it saw. This happens when the PC is asleep or off, when Minuit or the tunnel isn't running, and also when Minuit refuses the request (for example, with no `[access]`).

**Fix.** Check that the PC is awake and Minuit is running. Then open the same address in a browser on the phone: if Minuit refuses the request, the browser shows the "Forbidden: …" message and its reason.

## Still stuck

Collect the output of `/healthz`, the error or warning text from the overview, your bd version (`bd version`), and the newest lines of `minuit.log` (see [First, where to look](#first-where-to-look)). Remove any personal paths or names before you share them.
