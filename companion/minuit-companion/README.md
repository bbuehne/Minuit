# minuit-companion

A Claude Code mod that improves what [Minuit](../../README.md) can show about work in progress. It is optional: Minuit works without it, but then the feed has no heartbeats and you register repos by editing `config.toml`. It has five jobs:

1. **Heartbeats.** An agent (the main conversation or a subagent) that has claimed a bd issue writes one JSON line to `%USERPROFILE%\.minuit\heartbeats\<beads project_id>.jsonl` at each of these points:
   - when it claims the issue
   - when a subagent starts, if its brief names exactly one issue
   - when it runs tests, with the runner's summary line
   - every N tool calls (10 by default)
   - when it closes the issue
   - when the subagent stops

   Minuit reads that folder and shows the lines in the feed and on the issue page. An agent with no known issue writes nothing.
2. **One actor name per subagent, if you turn it on.** With the `setActor` option, every bd command a subagent runs gets `--actor <agent type>-<short id>` added, for example `--actor general-purpose-afccf9`. beads then records that name as the assignee on a claim, as the author of a comment, and as the actor in `interactions.jsonl`. With the `orchestratorActor` option set, the main conversation's bd commands get that name. Both are off by default (see [Options](#options)).

3. **`/minuit`: Minuit's project list, from the repo you are in.**
   - `/minuit register [name]` adds the beads repo of the current folder to Minuit's `config.toml`. From a git worktree it adds the main checkout. The name is optional; it defaults to the folder name, and you need one only when another project already uses that name.
   - `/minuit unregister` removes it. Minuit keeps its history, which comes back if you register it again.
   - `/minuit list` (or just `/minuit`) shows what Minuit watches, marks this repo, and says whether Minuit is running.

   It edits only the `[[project]]` tables and leaves the rest of the file, comments included, as it was. After writing, it asks the running Minuit (on `127.0.0.1`) whether it picked the change up, and says so. Minuit reloads the file by itself within a few seconds. The file is the one Minuit reads: `MINUIT_CONFIG`, else `MINUIT_HOME\config.toml`, else `%USERPROFILE%\.minuit\config.toml`. Beads repos in embedded mode (a local database) and server mode (a shared Dolt server) can be registered; for a team on a shared server, register any folder that uses it (see [Teams](../../docs/teams.md)). Team mirrors, given by a Dolt remote instead of a folder, can't be registered this way: add them to `config.toml` yourself.

4. **`/minuit roadmap`: a roadmap record, only when you ask.** Milestones and features often exist before their beads do. `/minuit roadmap` asks Claude (your agent, in this session) to collect the project's **stated** milestones into a record Minuit shows on the project's card, next to the epics:
   - Stated means written down as a plan somewhere (a roadmap or plan document, milestone lists, beads epics) or said by you. Each milestone keeps where it came from.
   - Claude infers milestones only if your words ask for it, for example `/minuit roadmap and infer from the issues`. It then shows you each inferred one with its reason and keeps it only if you say yes. The card marks it **inferred**.
   - `/minuit roadmap update [words]` re-checks the stated sources, adds no new inferred milestones unless asked, and flags an inferred one whose evidence has gone (it stays until you say to drop it). An inferred milestone that later gets written into a plan or gets its epic becomes stated.
   - Claude creates nothing in beads or in your repo, and nobody suggests a roadmap to you unasked.

   The record is a TOML file in Minuit's folder, never the repo: `MINUIT_HOME\roadmaps\<beads project_id>.toml`, else `%USERPROFILE%\.minuit\roadmaps\<beads project_id>.toml`. The mod itself writes nothing: after showing its reply, it hands Claude the agreed rules as a prompt, and Claude writes the file. Minuit picks the file up by itself.

5. **`/minuit tour`: which features fit.** It lists the optional features this repo already uses, the ones that might help, with what Minuit saw that suggests them, and the rest that are available, each with a link to its documentation. Minuit works it out from what it already holds: its settings, the project's issues and labels, and the changes and heartbeats it has recorded. Nothing new is tracked to make it, and it shows only when you ask. The mod adds what only it knows, its own options. Label settings are suggested only for labels the project already uses, and the roadmap record is listed, never suggested. The same tour, for every project, is the **Feature tour** page in Minuit (linked from Settings). If Minuit isn't running, `/minuit tour` covers only the mod.

The mod never runs bd and never writes into beads. Heartbeats go only to the local file, which Minuit owns and trims. `/minuit` writes only Minuit's `config.toml`; for `/minuit roadmap` it is Claude that writes the record.

## Install

You can install from a clone of the Minuit repository, so edits are picked up by `/reload-plugins`:

```powershell
claude plugin marketplace add C:\path\to\Minuit
```

```powershell
claude plugin install minuit-companion@minuit
```

Or, from GitHub, once the repository is public (untested until then):

```
/plugin install minuit-companion --marketplace bbuehne/Minuit
```

To try the mod for one session only, without installing it, start that session with `claude --plugin-dir C:\path\to\Minuit\companion\minuit-companion`.

[Getting started](../../docs/getting-started.md#option-a-minuit-register-in-claude-code-optional) walks through installing it and registering a first repo.

## Options

You can set these in `/config` once the mod is installed.

| Option | Default | What it does |
|---|---|---|
| `everyN` | 10 | Tool calls between heartbeats. |
| `orchestratorActor` | empty | Actor for the main conversation's bd commands, e.g. `orchestrator`. Empty leaves those commands alone; heartbeats then say `main`. |
| `setActor` | false | Add `--actor` to subagents' bd commands, so beads records which agent did what. Off by default because it changes the commands your agents run. |
| `statusLine` | false | Show which issues the conversation and its subagents are on, and, while Minuit watches this project, its numbers: the current milestone's progress, issues in progress, quiet and blocked, for example `minuit: Minuit M4 3/7, 2 in progress, 1 quiet · on minuit-abc`. The mod asks the local Minuit (`127.0.0.1`, port from `MINUIT_PORT` or `config.toml`) at most every 30 seconds; when Minuit isn't running or isn't watching this project, that part is left out. |
| `heartbeatDir` | (empty) | Heartbeat folder. Empty means the folder Minuit reads: `heartbeats` inside `MINUIT_HOME` if that is set in Claude Code's environment, else `%USERPROFILE%\.minuit\heartbeats`. |

## How it works, and its limits

- **Finding the issue.**
  - An agent's issue is the one it claims: `bd update <id> --claim`, or `--status in_progress`.
  - Failing that, it is the first issue the agent comments on.
  - A subagent's brief can also set it: when the main conversation's Agent call names exactly one issue id with this project's prefix, and only one subagent of that type is starting, that subagent gets the issue at start.
  - Closing the issue ends that agent's heartbeats.
- **Finding the project.** The mod uses the nearest `.beads/metadata.json` above the agent's folder, or above the folder given to bd with `-C`. A git worktree has no `.beads/metadata.json`, because that file is not committed. For a worktree, the mod follows the worktree's `.git` file to the main checkout, which has the same `project_id`.
- **Adding `--actor`.**
  - It goes after the command's own words, so a permission rule such as `Bash(bd update:*)` still matches.
  - It goes before any `--` and any redirection, for example `bd update x --claim --actor general-purpose-afccf9 2>&1`.
  - A command that already names an actor is left alone.
  - bd is found after shell words and programs that run another command (`if`, `then`, `do`, `!`, `time`, `sudo`, `env`, `command`, `exec`, `nohup`), on lines continued with `\` (or a backtick in PowerShell), and next to `#` comments.
  - Lines the mod's small reader does not follow are left exactly as written. Those are lines with `$(...)`, backticks, subshells, heredocs, PowerShell script blocks, block comments (`<# #>`), or here-strings. bd behind another program, such as `xargs bd` or `timeout 10 bd`, is not found either.
  - Brief agents to run bd plainly. If one does run bd inside such a line, that call keeps the default actor.
- **Spotting test runs.**
  - The mod recognises common runners: pytest, `npm test`, `cargo test`, `go test`, vitest, jest, and others.
  - It uses the runner's last summary line, such as `1 failed, 179 passed in 40.12s`.
  - If there is none, it uses the exit status: `passed` or `failed`.
- **What a heartbeat contains.** The time, actor, issue id and step, plus the last test result if known. A periodic heartbeat names the last tool, and only the file name for file tools. Commands and full paths are never written, because Minuit can be viewed remotely.
- **Appending to the file.** The mod reads the file and writes it back one line longer, but only if nobody else wrote it meanwhile. The mod's file API has no append, so it cannot simply add a line.
  - Minuit rotates the file by renaming it, so the next append starts a new file.
  - A line written twice in a race is dropped by Minuit, which keys heartbeats by their content.
  - If Minuit is not running and the file passes 1 MB, the mod keeps the newest 512 KB.
- **Errors.** If something in the mod fails, it is logged and the tool call or subagent goes on as normal.

What the mod writes, and what Minuit then shows to anyone who can open it, is set out in [Privacy and security](../../docs/privacy-and-security.md#the-companion-mod).

## Checkpoint rule for subagent briefs

The heartbeats are a safety net. The record that lasts is bd comments. It is optional: the mod works without it. To use it, add this to the instructions your orchestrator follows when it writes subagent briefs, in the repo whose agents you want to watch:

> **Checkpoints.** Claim your issue with `bd update <id> --claim` before you start. Add a short `bd comments add <id> "<text>"` at each of these points, and only these:
> - approach chosen
> - tests written
> - tests passing
> - blocked on X (say what)
>
> Keep each comment to one line. Never comment on an issue you did not claim. Leave the issue's notes for the end-of-task summary. Run bd commands plainly, not inside `$(...)` or a subshell, so they are recorded under your actor name.

## Development

```powershell
claude plugin validate companion\minuit-companion
```

```powershell
claude plugin test companion\minuit-companion
```

The tests cover the command reader (adding `--actor`, reading bd commands, spotting test runs) and the hooks. The hook tests run through Claude Code's test kit, with an in-memory file system answering the mod's `$.fs` calls.
