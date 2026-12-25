# Minuit: design doc

Started Dec 10, 2026.

## Purpose

Build Minuit (named for Peter Minuit): a read-only, near-real-time view of a project's beads (`bd` issue tracker) so the owner can see status, progress and dependency chains without interrupting the orchestrating agent.

- **Problem today:** the owner asks the orchestrator "where are we?" several times a session. Each check-in costs the orchestrator context and attention, and the answer is mostly already written to beads.
- **Goal:** anything beads knows (claimed, closed, blocked, ready, notes, close reasons, what a task unblocks) is visible within seconds on the PC, and on the phone as an installable PWA.
- **Secondary goal:** close the gap beads does not cover today, which is what is happening inside an in-progress task. A companion Claude Code mod writes checkpoints and per-agent identity into beads, and frequent heartbeats into a local file Minuit reads.
- **Scope:** any repository that uses beads, several at once. Folio, a large beads repo the owner works in, is the reference project and test data (captured in `tests/fixtures/folio-2026-12-10`), not the host and not a hardcoded assumption.
- **Querying is in scope:** filters and search over issues, labels, status and dependencies. Whether to add a natural-language status agent, and whether the UI ever edits beads, are owner decisions, open in the [decision log](#decision-log). Build read-only until the owner decides.

## Decisions already made

The owner settled these on 2026-12-10. Treat them as requirements; raise a conflict instead of working around one.

| Decision | Detail |
| --- | --- |
| Standalone app, not a Claude Code mod | The viewer must work while the orchestrator session is busy, compacting or closed, and must show changes made by any writer (subagents, cloud sessions, Codex, the owner at the terminal). |
| Local web app, installable as a PWA | Main use is on the PC in a browser or PWA window; the phone is a secondary, nice-to-have view of the same app. |
| One process on the computer that holds the repos | One process watches the repos, runs `bd`, serves the UI; no separate collector. Built and used on Windows; since 2026-12-12 the tests also run on macOS and Linux in CI (minuit-7kz.2), but Minuit has not been used there. |
| Remote access through a sign-in in front of Minuit | First decided (2026-12-10) as Cloudflare Tunnel plus Cloudflare Access. Widened 2026-12-12 (epic minuit-j5u): no login of its own; `[auth]` trusts Cloudflare Access, any service that passes a signed token (`jwt`), or none, with `required` as the owner's switch; a `host` setting may open it to the network, with a guard against doing so anonymously. |
| Read-only by default | Never writes to anyone's beads. Readiness and blocked state come from `bd` itself, never recomputed. The only writes are into team mirrors Minuit made itself (`bd init --remote`, `bd dolt pull`), never pushed; owner's decision 2026-12-11. |
| Generic across projects | Works on any beads repo; project conventions (gates, label prefixes) are optional, configured layers. |
| Companion Claude Code mod | Separate deliverable that improves what goes into beads (checkpoints as comments, per-subagent actor names) and writes frequent heartbeats to a local file. |
| Where progress signals go | Decided 2026-12-10: checkpoints are `bd` comments; frequent heartbeats go to a local file outside beads. Issue notes stay the end-of-task summary, and heartbeat noise stays out of git. |
| Stack | Python 3.11 or newer (3.11 for `tomllib` and `datetime.UTC`; FastAPI 0.167 needs it too). Every file read and `bd` output is decoded as UTF-8 explicitly, so the default text encoding on Windows does not matter; the suite passes on 3.11 through 3.15 (checked 2026-12-11). Built with FastAPI, Jinja templates, HTMX and TailwindCSS (owner decided FastAPI over Flask on 2026-12-10: async fits the live stream, file watcher and `bd` subprocesses in one process). SQLite for history. The dependency graph uses Cytoscape.js. Front-end libraries are npm dev dependencies with pinned versions; a build script (`npm run build`) writes the Tailwind CSS and copies HTMX and Cytoscape into `src/minuit/static`, and those outputs are committed, so running Minuit needs no Node (owner decided 2026-12-11). |

## Beads facts verified against Folio

All of these were checked on 2026-12-10 against Folio's live data with bd 1.2.2. Re-verify anything version-sensitive before relying on it, and prefer `bd` output over reading internal files.

### Storage and change signals

- `.beads/metadata.json`: `backend: dolt`, `dolt_mode: embedded`. Embedded Dolt is single-process; do not open the database directly, and keep `bd` calls short and infrequent so agents are not starved of the lock. **Tested 2026-12-10:** an agent's `bd` write waits for the lock rather than failing. With a reader looping `ready`, `blocked` and `list` back to back (far more than Minuit does), 40 writes had 0 failures; median write time went from 0.41 s to 0.49 s, worst 0.80 s.
- `.beads/config.yaml` has `export.auto: true`, so bd rewrites `.beads/issues.jsonl` after writes, but **at most once every 60 seconds** (bd 1.2.2 `bd init --help`; confirmed by test). It is a passive export: not the source of truth and not a timely change signal.
- `.beads/interactions.jsonl` is an append-only audit log. Every entry seen so far is `kind: field_change` with `extra.field`, `old_value`, `new_value`, and for closes a `reason`. This is the live activity feed.
- `.beads/last-touched` holds the id of the last changed issue. `.beads/export-state.json` holds the last Dolt commit and an issue count.
- Agent worktrees under `.claude/worktrees/*/.beads/` contain stale git copies of `issues.jsonl`. Watch only the main repo's `.beads`.
- Worktree `.beads` folders have no `embeddeddolt` database of their own. **Verified 2026-12-10:** `bd create` run inside a git worktree writes to the main repo's database and is visible from both places. Watching only the main repo is enough.
- `issues.jsonl` and `bd` can disagree: on 2026-12-10 the file had 176 lines while `bd list --all` returned 178 issues. Never read issue data from the file; it is a change trigger only.
- `.beads/backup/` is bd's own periodic backup: at most one incremental archive every 15 minutes (bd's default interval), made by whichever `bd` command runs after the interval passes. Folio's grew about 21 MB over 28 hours of heavy agent use. Minuit cannot raise that rate, and because it calls `bd` only after a real write (see change signals below), it adds no backups of its own when nothing changes.

### Change signals (tested 2026-12-10)

| Write | `last-touched` | `interactions.jsonl` | `issues.jsonl` | Dolt `noms/manifest` content |
| --- | --- | --- | --- | --- |
| status change, priority change | yes | yes | within 60 s | changes |
| close | no | yes (with reason) | within 60 s | changes |
| note, comment, label, dependency | no | no | within 60 s | changes |
| create | yes | no | within 60 s | changes |
| any read (`ready`, `blocked`, `list`, `show`) | no | no | no | unchanged |

- The only signal that changes on every write and never on a read is the **content** of `.beads/embeddeddolt/<db>/.dolt/noms/manifest`. Its modification time does change on reads, so compare a hash of its bytes, never the timestamp.
- `interactions.jsonl` records only `field_change` entries for status and priority (closes carry `reason`). Notes, comments, labels, dependencies and new issues never appear there; the feed gets those from snapshot diffs.
- bd refuses to add a dependency that would create a cycle, so cycles should not occur through `bd`; Minuit still detects them because data can arrive other ways (imports, merges).

### Shared Dolt server mode (tested 2026-12-11, bd 1.2.2, dolt 2.1.10)

For teams (epic minuit-nk7). Two scratch folders ("alice", "bob") with `bd init --server --external --server-port 3399 --database team`, against one standalone `dolt sql-server`.

- `metadata.json` says `"dolt_mode": "server"`, `dolt_server_port`, `dolt_database`. `.beads/dolt/` holds no data, so the embedded change signal (hashing `noms/manifest`) does not exist in this mode.
- A folder joining an existing database prints "Adopted project identity from existing database" and gets the same `project_id` as the others, so heartbeats keyed by `project_id` line up across a team.
- **Gotcha:** if the shared server is not reachable during `bd init`, bd quietly starts a private server for that folder (it wrote port 63064 to `.beads/dolt-server.port`), even with `--external`. That folder then sees none of the team's issues and reports no error. Minuit should warn when a server-mode project's port differs from its teammates' or when its database is empty.
- `--readonly` reads see another folder's writes at once (no pull step). `bd sql "<select>" --readonly` works; a write through `bd sql` is refused with "operation 'sql' is not allowed in read-only mode".
- **Change signal:** `bd sql "select dolt_hashof_db() as h" --json --readonly` returns a hash that stays the same when nothing changes and is new after every write (a note, a status change, a close). About 360 ms per check, the same as a `bd list`.
- **Activity:** `interactions.jsonl` is written only in the folder of the person who made the change (bob's stayed empty while alice worked), so a team feed cannot come from it. The server's `events` table has one row per change with `issue_id`, `event_type` (created, status_changed, updated, closed), `actor`, old and new values. Seen once: its `created_at` read 11:42 +0000 for writes that `dolt_log` dates 17:42 UTC, i.e. local time (UTC−6) labelled as UTC. Confirm before relying on its timestamps. `dolt_log` names the committer as `beads`, not the actor.
- Server down: a `--readonly` read fails in about 0.3 s with "Dolt server unreachable at 127.0.0.1:3399" (exit 1), and does not start a private server. Minuit's existing stale and retry handling covers it.
- The schema also has a `federation_peers` table; not looked into yet (relevant to a hub of Minuits).
- **Slow cold start on Windows (minuit-cpr, found 2026-12-12 with dolt 2.8.2):** `dolt sql-server` waited about 22 s after "Creating root@localhost superuser" whenever it had not started in the last minute or so. A goroutine dump from dolt's hidden `--pprof-server` flag (pprof on port 6060) showed the start waiting on `sqlserver.newMetricsListener` (`metrics_listener.go:78`), which calls gopsutil's `disk.Partitions()`; it was stuck querying a mapped network drive whose SMB server did not answer. A cold query of that drive alone took 21.1 s, then 0.0 s while Windows remembered the failure. Not telemetry: `metrics.disabled` does not skip it. Still there in dolt 2.8.3 (gopsutil v4.26.4): a cold start took 45 s, stuck in the same call. Workaround: reconnect or disconnect the offline drive (docs/troubleshooting.md). Reported upstream: dolthub/dolt#12920. Fixed in dolt 2.8.4 (dolthub/dolt PR 12924, released 2026-12-15): the server now asks only about its own storage folder. Checked 2026-12-18 with the official 2.8.4 and the drive offline: a cold `dolt sql-server` start was listening after 0.6 s.

**Implemented (minuit-wmk, 2026-12-11).** A project whose `metadata.json` says `server` is accepted. Its monitor polls `database_hash()` every `poll_seconds` (default 5) instead of watching a file; a refresh still takes the snapshot twice-hashed so it describes one moment. The feed's actors come from the `events` table: status, close and priority rows become events like `interactions.jsonl` entries, timed by their UUIDv7 ids, and the stored read position is the last id read (`events:<id>`). The first read only marks the position, so history from before Minuit watched is not replayed. A `.beads/dolt-server.port` that differs from the metadata's port gives a warning on the card. `tests/test_server_mode.py` runs real bd against a real `dolt sql-server` (integration).

### Git-synced team mirrors (tested 2026-12-11, bd 1.2.2, dolt 2.1.10)

For teams whose members sync beads through git (`bd dolt push` / `pull`, stored as `refs/dolt/data` on the git remote). Each person's copy is only current after they pull, so a team view needs a copy that pulls by itself.

- `bd init --non-interactive --remote <dolt remote URL>` in an empty folder fetches the team's whole beads database; no git checkout is needed (bd makes its own `.git`). The mirror adopts the team's `project_id`, so heartbeats line up. Its issue prefix is named after the folder, which does not matter as Minuit never creates issues.
- `bd dolt pull` brings it up to date: about 1.3 s with a change, 0.9 s without. A pull with nothing new still rewrites the embedded manifest, so each pull costs one refresh even when idle.
- A Dolt remote on git needs the git repo to have a branch: pushing to a bare repo with none fails with "git remote has no branches".
- Under very long paths on Windows the clone fails with "'$GIT_DIR' too big" (pytest's temp folders hit it). `~/.minuit/mirrors/<name>-<8 characters>` is short.
- **bd sends usage metrics by default** (`metrics.disabled = false`, endpoint `gastownhall-eventsapi.com`) from a detached `bd send-metrics` process after each command, which runs in the command's folder for a few seconds. `BD_DISABLE_METRICS=1` stops it (verified). Minuit sets it on its own bd calls unless `MINUIT_BD_METRICS=1`; nobody else's bd use changes.

- **Who made a change, in a mirror** (minuit-cvy, 2026-12-12, bd 1.2.2, real bd, bare git remote): the mirror's `interactions.jsonl` stays empty after a pull (bd writes it only where the change was made). The pulled database does carry the actor: its `events` table (actor per created/status_changed row, `created_at` in local time without a zone), comment authors, and Dolt commit messages ("bd: update (auto-commit) by carol-agent"); Dolt's own author is "root". Not readable through bd: `bd sql` fails with "'bd sql' is not yet supported in embedded mode", and `bd history` prints Author: root. **Built (minuit-tbg):** for a mirror, `BdRunner.mirror_sql_rows` runs `dolt sql -r json -q <SELECT>` in `.beads/embeddeddolt/<dolt_database>` of Minuit's own mirror (guarded like the mirror commands; SELECT only), and the monitor credits status and priority changes from the events table exactly as on a shared server (`from_server_event`, first read only marks the place). Verified with real bd: ids there are UUIDv7 too; a read takes about 0.2 s; it leaves the manifest's bytes unchanged (so no change signal) but writes lock, journal-index and `stats` files, after which bd still lists and pulls normally. dolt has no read-only mode, which is why this is limited to Minuit's own folder. Pulls and setup now run under the monitor's refresh lock, so they never overlap the snapshot or this read. Without dolt on the PATH the mirror's feed stays unnamed and no starting point is marked.
- **Dolt's own usage metrics** (minuit-h6p, 2026-12-21, dolt 2.8.4 on Windows): `dolt sql` records a usage event in `.dolt/eventsData/*.devts` by default. `DOLT_DISABLE_EVENT_FLUSH=true` only puts off sending; the event is still recorded. `metrics.disabled` stops the recording. So Minuit's own `dolt sql` runs with `DOLT_ROOT_PATH` set to `mirrors/.dolt-settings`, which holds `metrics.disabled` and `versioncheck.disabled`; the person's own Dolt settings are not touched. bd 1.2.2's built-in Dolt recorded no events on init, create and list. `bd dolt pull` was not checked.
- **Names with bd 1.3 and newer** (minuit-x6i, 2026-12-22; from bd 1.4.2's source, then checked in CI with the real 1.4.2 on Linux):
  - `interactions.jsonl` is written only with `audit.enabled=true` (off by default).
  - The `events` table is `dolt_ignore`d: rows stay in the clone that made them. **A mirror gets no names, and nothing else carries them:** updates and closes are committed as "bd: update <id>" and "bd: close issue" by "beads", without the actor that 1.2.2 put in the message.
  - Event ids are hashes of the content (UUIDv5), so they no longer sort by time, and Minuit's "after this id" reading found nothing. `created_at` is now UTC, in whole seconds.
  - `bd sql` is still refused in embedded mode. `bd history <id> --events --json --readonly` works there: one issue's rows, unordered within a second.
  - A close or reopen row has an empty old value and the reason as the new one; `bd update --status closed` writes JSON like other updates; a claim is its own type, `claimed`; an update with a status and a priority is one row.
  - The opt-in events journal (`bd config set events-journal true`, `bd events tail`) would be a better feed, but it writes to the owner's repo and every writer must turn it on. Minuit doesn't rely on it.
  - bd 1.4.2 refuses to let one actor close an issue another has claimed.
- **Built:** with bd 1.3+, `ProjectMonitor._new_history` asks for the rows of issues whose status, priority or `updated_at` differ from the last snapshot: `bd history --events` per issue in a local project (5 at a time, at most 40, those whose status or priority moved first), one `bd sql` query on a shared server. Rows dated since the last snapshot count as new (less 5 s; 2 minutes on a server, whose writers' clocks can differ). Rows already stored are returned again and skipped by their id, so a row read just before its change showed in a snapshot still names it. Rows that tie on the second are put in order by the status each starts from (`events.in_order`). With the audit log on, its entries win. An old row is never used for a later change: no name is better than a wrong one. If the read fails the change still shows, without a name.

- **A remote without Dolt data** (minuit-ddx, 2026-12-12, bd 1.2.2): `bd init --non-interactive --remote git+<repo with a branch but no refs/dolt/data>` hangs without output (reproduced with GitHub and with a local bare repo; killed after 60-120 s), while `dolt clone` of the same URL fails in a second with "remote at that url contains no Dolt data". So before a mirror's first `bd init`, Minuit runs `git ls-remote <url> refs/dolt/data` (read-only, 60 s limit): an error or an empty answer stops it with a clear message. With no credentials, git over https to a private GitHub repo says "fatal: could not read Username for 'https://github.com': terminal prompts disabled" at once. Minuit also sets `GCM_INTERACTIVE=never`, so Git Credential Manager can't open a sign-in window from a background Minuit; a stored login still works. Then tested against GitHub (owner's OK, docket q27): `bd dolt push` to a private repo was first refused with "GH007: Your push would publish a private email address" (bd still printed "Done" and exited 1); with `GIT_AUTHOR_EMAIL`/`GIT_COMMITTER_EMAIL` set to the GitHub noreply address it went through, adding `refs/dolt/data` and a branch `__dolt_remote_info__`. A Minuit monitor then set the mirror up through the git credential helper in 6.1 s (96 issues, same project_id as the checkout), ran a timed pull without error, and read the events table.

**Implemented (minuit-bki).** `[[project]] remote = "<url>"` (instead of `path`) makes a mirror at `~/.minuit/mirrors/<name>-<hash of the remote>` (`registry.mirror_path`; the name alone until 2026-12-21, minuit-4yf, when a repointed name went on pulling the old team's data). One loop per mirror sets it up the first time and then pulls every `pull_seconds` (default 60), followed by the usual manifest check; if the remote cannot be reached the last data stays, marked stale, with backoff. A failed first setup removes its half-made folder (git's read-only object files included) so the next try starts clean. bd and git get no input and `GIT_TERMINAL_PROMPT=0`, so a private remote without stored credentials fails instead of waiting for a password; a remote URL containing a user name or token is refused, as credentials belong in git's credential manager. `tests/test_mirrors.py` runs real bd against a local bare git remote and checks that the remote's `refs/dolt/data` is untouched by Minuit.

### Issue shape (from `issues.jsonl` and `bd ... --json`)

- Fields: `id`, `title`, `description`, `notes`, `status` (open, in\_progress, closed, deferred; bd 1.2.2 also documents a stored `blocked` status, unused in Folio today), `priority` (0 to 4), `issue_type` (task, bug, epic, feature, chore), `assignee`, `owner`, `created_by`, `created_at`, `updated_at`, `started_at`, `closed_at`, `close_reason`, `labels`, `dependencies`, `dependency_count`, `dependent_count`, `comment_count`. Also, when set: `design`, `acceptance_criteria`, `due_at`, `defer_until`, `estimated_minutes`, `external_ref`, `spec_id` (checked 2026-12-24, bd 1.2.2, `bd list --all --flat --json`; a due or defer date given without a time is kept as midnight UTC, so Minuit shows it as that day in every time zone).
- `dependencies[]` entries: `issue_id` depends on `depends_on_id`, with `type` one of `blocks`, `parent-child`, `discovered-from`, `supersedes` (Folio has 169, 110, 49 and 1). Child ids nest under the epic (`folio-72m.16`).
- `bd blocked --json` adds `blocked_by` and `blocked_by_count`.
- `actor`, `assignee` and `created_by` are always the human owner today, so agent identity is not recorded. See the companion mod.
- Notes are appended by `bd note`, usually once at the end of a task as a summary. In-progress tasks can sit 30+ minutes with no new signal.

### Dependency semantics

1. Only `blocks` means "must be done first". `parent-child` is membership, `discovered-from` is provenance, `supersedes` is replacement. Draw them differently and never treat them as prerequisites.
2. **Blocking passes down through epics.** If an epic has an open `blocks` dependency, every child is blocked, and `bd blocked` reports the epic itself as the blocker (`folio-u6y.1` shows `blocked_by: [folio-u6y]`). The real cause is the epic's own blocker. Folio has 13 open tasks blocked only this way. Verified with bd 1.2.2 on 2026-12-10: this applies at every level of nesting; bd names the nearest blocked parent only when the issue has no open blocker of its own, and otherwise lists just the direct blockers. Only `blocks` blocks: bd 1.2.2 also has `tracks`, `related`, `until`, `caused-by`, `validates` and `relates-to` links, and none of them made an issue blocked. Deferred blockers still block; `in_progress` and `deferred` issues appear in `bd blocked`, but only `open` issues are ever ready.
3. A closed blocker satisfies the dependency, whatever its close reason. Beads has no "verified" state. `bd close` refuses to close an issue that still has open blockers unless given `--force` (bd 1.2.2, seen 2026-12-10), so a closed issue with open blockers means someone forced it.
4. A dependent becomes ready only when all of its open blockers close. Example: `folio-y2u.5` waits on four tasks, so closing any one of them does not make it ready.
5. Readiness must come from `bd ready --json` and `bd blocked --json`. Counting direct blockers alone gave 36 ready and 14 blocked; bd's answer was 26 ready and 31 blocked.
6. The graph has no cycles today, but the app must detect and display one rather than loop.

### Conflict already present in the data

`folio-y2u.4` is `in_progress` while bd reports it blocked through its epic (M5 waits on M4). Agents can and do work ahead of beads' blocked state. The app must show this case plainly as "in progress but blocked" and never hide it.

### Gotchas

- PowerShell redirection writes UTF-16. Capture `bd` output from a subprocess pipe in UTF-8, not via shell redirection.
- `bd` must run with the repo as its working directory.
- On this PC `bd` is an npm wrapper (`bd.cmd` runs `node bd.js`, which runs `node_modules\@beads\bd\bin\bd.exe`). A Python subprocess cannot start `bd` by name, and killing the wrapper on timeout may leave `bd.exe` running and holding the lock. Minuit resolves and runs `bd.exe` directly (configurable path). On macOS and Linux (2026-12-12, minuit-7kz.2, from the npm package's `bin/bd.js`, not run on those systems): npm links `bin/bd` on PATH to `bin/bd.js`, which starts `bin/bd` beside it; Minuit follows links and, when it lands on a `#!` script, uses the `bd` beside it. Run at login there: `scripts/install-startup.sh` writes a launchd agent or systemd user unit (`--print` for CI's `plutil -lint` / `systemd-analyze verify`).
- **A time limit must end the whole process tree** (minuit-til, 2026-12-21, Windows 11). bd starts git, and git its own helpers. Python's `subprocess.run(timeout=...)` ends only bd and, on Windows, then waits without limit for the helpers that hold its output: a 2 s limit took 9 s with a helper that ran 8 s, and would never have ended with one that hangs. `process.run` creates the program suspended, puts it in a job object and only then lets it run, so nothing it starts can be outside the job; at the limit it ends the job. The job is not kill-on-close: a program that finishes in time may leave a helper on purpose, such as a Dolt server bd started. Elsewhere the program gets its own session and its process group is killed.
- `bd` has a global `--readonly` flag that blocks writes. Minuit passes it on every call, so read-only is enforced by bd, not only by Minuit's code.
- `bd ready` stops at 100 results unless given `--limit 0`. `bd ready` output has no blocker fields; only `bd blocked` has `blocked_by`.
- Dependency `created_at` values appear to be local time labelled as UTC (`Z`): an issue created at `01:46:55Z` has its dependencies at `19:46:55Z`, six hours earlier, which matches the PC's UTC-6 offset. Do not use dependency timestamps for ordering.
- **Custom statuses** (verified 2026-12-12, bd 1.2.2, minuit-gu1): `bd config set status.custom "wontfix:done"` adds a status in the `done` category. An issue set to it has `status: "wontfix"` and **no** `closed_at`; bd treats it as done (not ready, not blocking). `bd statuses --json --readonly` lists `built_in_statuses` and `custom_statuses`, each with a `category`. Minuit reads it with every snapshot and counts every done-category status as closed. `interactions.jsonl` records the change as a `field_change` of `status`.
- **`bd supersede old --with new`** (verified 2026-12-12, bd 1.2.2): closes `old` (`status: "closed"`, `closed_at` set, no `close_reason`) and adds a dependency from `old` to `new` of type `supersedes`. It writes no line to `interactions.jsonl`. bd has no "duplicate" or "won't fix" command; `bd close --reason duplicate` is an ordinary close.
- **One beads project registered twice** (minuit-82q, 2026-12-12, real bd, two folders with one `project_id`): both monitors read the same heartbeat file into their own feeds. Before the fix, the one that rotated the file (over 256 KB) deleted lines the other had not read yet; now it reads them for its twins (running monitors with the same heartbeat file and store) before deleting the rotated file. Checked live: 1,201 heartbeats across a rotation, all 1,201 in both projects. Each project page warns that the project is registered again.
- **The MCP connector** (verified 2026-12-12, `mcp` 2.3.0, minuit-gq1): in the 2.x SDK, FastMCP is `mcp.server.mcpserver.MCPServer`. Its app is added with `app.add_route("/mcp", ...)`, not mounted: a mount answers only `/mcp/` and redirects `/mcp`. A mounted or routed app's own lifespan never runs, so Minuit's lifespan enters `session_manager.run()`. The app is a Starlette of its own, so code serving it reads Minuit's `app.state`, not `request.app.state`; AccessGuard's `remote` and `user` reach it through the ASGI scope. The SDK's DNS-rebinding Host check is off: it would refuse the tunnel's hostname, and AccessGuard already makes any non-local Host sign in. Stateless with JSON answers. Tested with Claude Code (`claude -p --mcp-config`).

## Architecture

_(The architecture diagram did not survive this export. "How a change flows" below describes the same path.)_

One process on the PC watches every registered repo, asks `bd` for the truth, and pushes changes to the browser; Cloudflare is the only route in from outside.

### How a change flows

1. An agent runs `bd` (claim, note, close). bd updates its Dolt database, rewrites `issues.jsonl` and appends to `interactions.jsonl`.
2. The watcher sees the Dolt `noms/manifest` file change in the main repo (worktree copies ignored), debounces it, and compares a hash of the file's bytes with the last one seen. Only a changed hash starts a refresh: reads by `bd` (including Minuit's own) touch the file's timestamp but never its content (see Change signals). As a fallback, Minuit re-hashes the manifest once a minute without calling `bd`.
3. The bd runner runs, in the repo's directory and with `--readonly`, `bd ready --json --limit 0`, `bd blocked --json` and `bd list --all --limit 0 --flat --json` (without `--all` and `--limit 0`, bd 1.2.2 hides closed issues and stops at 50). On Folio each call takes about 0.5 to 0.8 seconds. The calls (with `bd version`) run at the same time, not one after another (minuit-1oh, 2026-12-12): with bd 1.2.2, concurrent `--readonly` reads of one embedded database all succeeded and matched sequential output in repeated runs, and a snapshot took about 0.45 s instead of 1.0 s on a 30-issue repo; the live test's change-to-browser time fell from about 1.4 s (once 4.7 s) to about 0.8 s, and stayed near 1 s with the full test suite running alongside. A write between the calls is caught by the settle check (the manifest hash before and after the snapshot must match), as before. It reads new `interactions.jsonl` lines from its last offset. If the file is smaller than the offset or its first line has changed (a git checkout, a rewrite), it rereads the file from the start and removes duplicates.
4. The store saves the snapshot, diffs it against the previous one into events, and rebuilds the graph model. Keep history in SQLite so the feed survives restarts.
5. The web server pushes the events to open browsers over a live stream (server-sent events or a websocket), with a keepalive at least every 30 seconds.

### Components

- **Project registry:** a config file listing repo paths plus each project's optional layers (gate label, lane prefixes, stale threshold). Adding a repo needs no code change. Minuit polls the file every 2 s (a poll sees every way an editor saves a file) and starts, stops or restarts only the monitors whose project changed; a file that fails to load, or is missing mid-save, changes nothing and the error shows on the overview. `[access]` applies at once; `port` only at the next start. The companion mod's `/minuit register | unregister | list` edits the file from inside a repo, touching only `[[project]]` tables, then checks `/healthz` to report whether Minuit picked it up.
- **bd runner:** one refresh in flight per project, a timeout, UTF-8 subprocess capture, and the last good snapshot kept on failure. The timeout covers everything bd starts (`process.py`, see Gotchas). `bd show <id> --json` only on demand.
- **Graph model:** nodes from issues; edges typed by dependency type; an explicit "blocked through parent epic" step; ready and blocked flags copied from bd.
- **Loading:** Minuit serves pages without waiting for bd (minuit-3qk, 2026-12-21). Each project shows the snapshot stored last time, marked "checking for changes" (`Status.loading`; `loading` in `/healthz`, `/api/status` and `/api/projects`; `up_to_date` is false in the connector), while its first refresh runs in the background, so a slow or hanging project delays only itself. A project that has never been read has no snapshot: its overview card and project page say "loading", and its other pages answer 503 with a page that opens the one asked for once there is data.
- **Page updates** (`static/live.js`, minuit-5u7, 2026-12-21): a failed or hanging update (30 s) is asked for again after 2 s, then 4, 8 and so on up to a minute, until one works. Requests are numbered, and an answer older than what the page shows is dropped. An answer that is only older than another request still on its way is shown, so a project that changes all the time still updates.
- **Startup:** runs as a Task Scheduler task at login under the owner's account, so `bd` sees the owner's PATH, configuration and repos; `cloudflared` runs as its own Windows service. A true Windows service runs under a system account and would need that setup copied, so use one only if login startup proves insufficient.

## Views and interactions

Every view updates live, shows a "last change" time, and links each issue id to the issue detail.

### Overview (home) and project pages

- The overview is a dashboard: one card per project, sorted by name, two across on wide screens and one on a phone. Each card has the share of issues closed; a segmented bar of the open work split into in progress, ready, blocked, deferred and open-not-ready (every open issue in exactly one part; ready and blocked as bd reports them), with a legend naming each part and its count; milestones (the project's epics: how many are done, and the open ones with a progress meter of closed children, "not broken down yet" for an epic with no children, and what blocks it); and a column chart of issues closed per day over the last 14 days (from bd's `closed_at`), with a table view. Colors are fixed per part, chosen separately for light and dark and checked with the dataviz palette validator; identity never rests on color alone. A "Find a project" box (words in the name or folder) and a Show filter (All, Needs attention, In progress, Not updating) narrow it; both live in the URL, sit outside the live-updated part so typing is not interrupted, and appear once there is more than one project. Rows are sorted by name rather than urgency so a row does not move while it is being tapped; the Needs attention filter is the triage view. Recent changes across all projects sit beside the list.
- **Groups (optional):** a project may have `group = "…"` in the config. When any project has one, the overview shows a section per group (named groups by name, then "Other projects"), each headed by how many projects it has, how many issues are in progress and how many projects need attention, and a Group filter joins Find and Show (also in the URL). A shared-server project carries a "shared server" badge naming its server.
- Each project's page (`/p/<slug>`) has the full detail below and its own recent changes.
- Per project: counts of open, ready, blocked, in progress, deferred and closed, all from `bd`.
- Per epic: progress bar of closed vs total children, and whether the epic itself is blocked and by what.
- **Gates (optional layer):** when a project marks gate tasks with a configured label (Folio uses `gate`), show each gate's share of closed blockers.
- **Attention strip:** in progress but blocked; in progress with no update for longer than a configurable threshold (default 30 minutes); recently reopened, meaning a change from `closed` to any other status within the last 24 hours (configurable), taken from `interactions.jsonl`.

### Live feed

- Newest first, from `interactions.jsonl` (bd 1.3 and newer: beads' events table, see "Names with bd 1.3 and newer") plus diffs between snapshots: claims, status changes, closes with their reasons, new notes, new issues, new dependencies. `interactions.jsonl` covers only status and priority changes (with actor and close reason); everything else comes from snapshot diffs, which carry no actor. Lists are ordered by event time, not by when Minuit stored the event: times are stored in one form (UTC, microseconds, `+00:00`) so they sort as text, and older rows are rewritten when the store opens. The live stream and `/api/projects/{slug}/events?after=` still page by the stored id, so a change found late is still sent (minuit-6au).
  - A change between two done statuses (closed to `wontfix`) is a status change, not a close or a reopen (minuit-mpe). Insights reads stored events again with the project's done statuses, so older history counts the same way.
  - `/api/projects/<slug>/events?after=<id>` returns the oldest changes after that id first, so a client that asks again from the last id it got misses none, however many there are (minuit-wnx). Without `after` it returns the newest first.
  - Actor filters are applied in the database, so they reach the whole history. The epic, label and status filters look at the newest changes only, and the page says how many (minuit-sek).
- One change can show up in both sources. When an `interactions.jsonl` entry and a snapshot diff describe the same issue, field and new value within the same refresh, show the `interactions.jsonl` entry (it carries the actor and close reason) and drop the diff.
- Filter by project, epic, label, actor and status. Label and status match the issue as it is now (status is bd's own: open, in progress, blocked, deferred, closed), not as it was when the change happened.
- **How it reads (minuit-7kz.7, 2026-12-11):** `feedview.py` turns events into short sentences ("Closed", "Started work", "Priority raised to P1 (was P2)", "Now waits on p-2") under day headings (Today, Yesterday, Thu 10 Dec). Neighbouring changes to one issue within 15 minutes form one block headed by the issue's title, with its id and project, the time and who made them; inside a block they read oldest first. Today's times are relative ("5 min ago", kept current by `live.js`), earlier ones are clock times, the exact time is on hover; days and times use the PC's time zone. A time outside these lists (issue page, banners, project page) goes through the `when` macro and reads the same way, with its day ("yesterday 14:05"); in a warning it is a clock time, since `live.js` announces a warning whose words change. Every block has a bounded height (owner, 2026-12-11): titles and each note or reason are clamped to two lines (cut text ends in "…"), and a block shows its newest three changes with "+ N earlier changes" for the rest. `live.js` marks a block that hides something at the current width as expandable: hover only highlights it (zoom-in cursor); a click or tap anywhere on it except its links opens the whole block in place, and again closes it; for the keyboard and screen readers the block has a "Show all" button, seen only when focused (minuit-88o). Only one block is open at a time, and it stays open when the page re-renders on a change (found again by its key: project, issue and oldest event; else by its issue). Expanding on hover was tried in discussion and dropped: growing in place makes the list jump under the pointer, and a floating card covers the blocks below. On a phone blocks measured 96–292 px tall. A detail repeated within a block (an agent's test summary in each heartbeat) shows once. A dot's colour repeats what the sentence says, never alone. The same layout serves the feed, the overview's and project page's recent changes, and an issue's history (without the issue heading).

### Board

- Columns: Ready, In progress, Blocked, Deferred, Closed (recent). Ready and Blocked come from `bd`.
- **Lanes by label prefix (optional layer):** group rows by any configured prefix, for example `model:` (Opus vs Sonnet), `layer:`, or milestone `mN`.

### Dependency explorer

Clicking any issue centres it in a graph.

- **Upstream:** everything that must close first, following `blocks` links and the parent-epic step from semantics rule 2, back to the roots. Closed prerequisites are dimmed or hidden by a toggle.
- **Downstream:** what it feeds. Each dependent is marked "becomes ready" when this is its last open blocker, or "1 of N remaining" otherwise.
- **Critical path:** highlight the longest open chain behind the selected issue, measured in number of open issues (no time estimates exist in beads). Ties are broken by higher priority, then by issue id.
- **Other link types:** `parent-child`, `discovered-from` and `supersedes` shown as context with a distinct style, never as chain edges. A `discovered-from` tree shows where scope grew.
- **Clutter control:** gates and epics collapse to a single node by default, because every task in a milestone converges on its gate.

### Issue detail

- All fields, full description and notes, close reason, every dependency in both directions with status, and the issue's slice of the live feed.
- Raw `bd show <id> --json` on demand, fetched only when the panel opens.

### Settings

- `/settings` shows the settings Minuit is running with, from `settingsview.py`: the config file and how it was chosen (`MINUIT_CONFIG`, `MINUIT_HOME` or the default), when it was last loaded, any config error (with "still running with the settings loaded at …"), each setting's value with defaults marked, the bd found and its version, the listening port when it differs from `port`, every project's settings and the `MINUIT_` environment variables.
- Read-only by decision (owner, 2026-12-12; minuit-hlu): `bd` names the program Minuit runs, so a route that wrote settings would let anyone who can reach Minuit, locally or through Access, choose what runs. Settings change only in `config.toml`, by hand or with `/minuit register`.
- The Access audience tag is shown shortened. Docs are named, not linked, until the repository has a public URL.

### What waits for the owner (Eponine; owner, 2026-12-21, docket q28)

Optional (`[eponine]`; bead minuit-83b). The card shows a count and the most urgent item's title; the project page shows the items in full (context, options, steps, Claude's pick) and links to Eponine to answer. Minuit never answers.

- **Source:** Eponine (the docket server), with a client key that may only `see`: `GET /v1/me`, `/v1/targets` and the `/v1/events` stream. This replaced the earlier idea of reading CC-Docket's plugin store, which held counts only. The stream only says that something changed; the queue is then read whole, at most once a second. Minuit reconnects every 15 minutes, which also catches changes Eponine sends no event for. Redirects are not followed.
- **What counts** is Eponine's badge rule: open questions and tasks, sessions not ended, not set aside, no unsettled answer. Order: work stopped, then priority, then oldest.
- **Matching** (`identity.py`; Folio's ADR 0847, shared by CC-Docket, Eponine and Folio): same computer, and the target's `project` equal to the registered folder's root, which is the main working tree of its git repository. Targets from senders that give no `project` fall back to `repoRoot`, then `root`, as text only: Minuit never opens a path another machine sent. Projects shared by others are left out, since Eponine gives only a name for them.
- **Who sees it:** the items are one person's own, so from elsewhere only `[eponine] readers` see them, and the default is nobody. This is chosen by Minuit's orchestrator, not asked.
- **Failure is said, not hidden:** while Eponine can't be reached the last items stay, with a line saying so; a refused key drops them. When a connection that worked for 20 s breaks, Minuit first connects again at once, and says so only if that fails (minuit-37i, 2026-12-24).

### Issue list for Folio (minuit-bbn)

Folio will show an issue's title and state when an id such as `folio-d64.6` is hovered in a document. The owner chose two sources, switchable in Folio's Settings (2026-12-23, Folio's q75): the repo's own `.beads/issues.jsonl`, which needs nothing from Minuit, and a list Minuit publishes to Eponine, for devices without a checkout or when fresher data is wanted. Eponine's and Folio's sessions agreed to the format below (2026-12-23), and Eponine's session reports its part approved by the owner, built and live, tested only by Eponine's own tests. The owner approved Minuit's part the same day; it is `issuelists.py`, checked against a scratch copy of the real Eponine server.

```json
{"format": 1, "name": "Folio", "asOf": "2026-12-23T16:43:15Z", "partial": false,
 "issues": [{"id": "folio-d64.6", "title": "Review comments the agent can read", "state": "in_progress"}]}
```

- **Whole list, newest only.** Each publish replaces the last. An issue that is gone from beads is gone from the list. No descriptions, notes, people or links: a reader builds links itself.
- **The beads `project_id` is in the address only,** not in the body, so the two can't disagree.
- **New fields:** readers ignore a field they don't know, but Eponine refuses it. So a new field goes into Eponine first, then Minuit.
- **`state`** is one of `open`, `in_progress`, `blocked`, `deferred`, `closed`. `blocked` is bd's answer, as everywhere in Minuit, and wins over `open` only. A project's own done statuses count as `closed`; another custom status is sent as it is when it is a short lowercase word, and as `open` when it isn't. Eponine accepts any short lowercase word, and a reader shows a state it doesn't know as plain text, so a new state needs no release of either.
- **`asOf`** is when bd last confirmed the data, not when it was sent. Minuit publishes at most once in 30 seconds when something changed, and once an hour otherwise. Eponine sends no "list changed" event when only `asOf` moved, so a reader fetches again when its own copy is over an hour old, and calls the list old only if the fresh copy is too (over two hours). It then says "Not updated since ...", not that the PC is off: Minuit may be stopped, offline or holding a revoked key.
- **Order:** Eponine refuses a list whose `asOf` is older than the one it holds, so a late retry can't undo a newer list, and one more than a few minutes in the future, so a wrong clock can't block the lists after it.
- **Clean before sending:** Eponine refuses the whole list for a control character, newline or text-direction override in a title, or for an id listed twice. Minuit removes these first.
- **Limits:** 5,000 issues, titles cut at 300 characters (code points), 1 MiB in all, measured on the encoded request (UTF-8, not `\u` escapes). Over a limit, the closed issues changed longest ago go first and `partial` is true. It is also true when an issue is left out because Eponine wouldn't take its id. A reader says an id is "not in the list", never that there is no such issue.
- **Off by default, per project.** Titles leave the PC and reach Eponine's backups, so the owner turns it on project by project. Mirrors of a team's beads are never published.
- **Turning it off** deletes the list from Eponine, not from backups already made. Minuit retries the delete until Eponine confirms it, also after a restart. Eponine deletes a list not refreshed for 30 days by itself, in case Minuit is removed without turning it off.
- **Its own key,** which can publish and delete lists and nothing else, apart from the see-only key. Folio's key can only read lists: Eponine's event stream must send it list events and nothing of the Docket. The `project_id` names a project and proves nothing: lists belong to a person.
- **What was sent is written down before it goes** (`eponine-lists.json`), so a crash or a stop at any point still leaves a deletion that can be made. If that file can't be read or written, nothing is sent. The loop is never cancelled by a config change, so a list on its way lands before the call that deletes it.
- **Only a config that loaded turns a project off.** A broken or missing `config.toml` deletes nothing. A project that can't be read (an offline drive) has no known `project_id`, so while one asks for its list, a list that belongs to no known project is kept.
- **A changed `url`** is never followed by a call to the old address: that would send the new server's key to the old one. A list left there is shown in Settings and goes after Eponine's 30 days. With the whole `[eponine]` section removed, lists are deleted at the last address it named.
- **`waiting = false`** under `[eponine]` turns off reading the queue, so publishing doesn't need the see-only key.
- **Which project a document belongs to.** On a PC with the repository Folio reads the `project_id` from `.beads/metadata.json`. Elsewhere the person picks a list by `name`: `GET /v1/issue-lists` gives a reader each list's `project`, `name` and `asOf`.
- **The calls,** as Eponine's session described them (its `schema/v1/docket.d.ts` is the reference; check it before building). `PUT /v1/issue-lists/{project_id}` answers `{"project", "changed"}`, with `changed` false when only `asOf` moved. `DELETE` on the same address gives the same answer when there is no list. 409: `asOf` is older than the list held, or the person already has 100 lists. 400: `asOf` is more than 5 minutes ahead. 422: a bad or unknown field, or an id twice. An id has up to 100 characters from `A-Za-z0-9._:-`, a state up to 40, and `asOf` is UTC ending in `Z`. The key's scope is `lists:publish`.

### Copy path (minuit-wf1, owner 2026-12-23)

The issue page lists the project's files that its text names (title, description, design, acceptance criteria, notes, close reason, specification, comments), each with a button that copies the full path. It is the first of two ways to a document in Folio; the second is [Open in Folio](#open-in-folio-minuit-zfv-owner-2026-12-23).

- **Names are untrusted** (`files.py`). Only a relative name with an extension counts, and it is judged as text before the disk is touched, so an issue can't make this computer contact another one: no drive, network, device or stream names, no `..`, nothing under `.git` or `.beads`. A name with a space in it is missed.
- **Links are not followed.** A name that leads through a symbolic link or a junction is left out, so nothing outside the project is listed. Files are looked up, never opened.
- **Where:** the registered folder first, then the repository's root. At most 200 names are looked up and 20 shown.
- **A browser that won't let a page copy** (the Claude desktop app's built-in one, seen 2026-12-23) gets the full path shown and selected instead, for Ctrl+C.
- **This computer only.** A remote page has neither the button nor the path, and a mirror has no files.
- **No project's folder in any remote answer:** `Web.for_reader` drops it from a project's summary and takes it out of error texts; a project Minuit can't watch gives a reader elsewhere no reason. Minuit's own files (config, data folder, bd) are still named on the remote Settings page.

### Open in Folio (minuit-zfv, owner 2026-12-23)

A button beside Copy path that asks the running Folio to open the file (`openfile.py`; off unless `[folio] ask_to_open = true`). It is the first thing Minuit does on the computer at a page's request, so the rules are stricter than for a page that only shows something.

- **The protocol is Folio's ADR 0881:** `folio --ask-open`, one JSON line on standard input, one answer line. Only the answer line counts, not the exit code; an older Folio gives none. `file.asked` means that Folio took the request, not that a file opened, so Minuit says "Asked Folio". Checked 2026-12-23 with Folio 0.13.0: it answers in 0.3 to 0.4 s.
- **Local and told apart for certain:** offered, and accepted, only for a request that isn't remote while the second listener (`proxy_port`) is in use. Without that, "local" rests on headers, which is enough for reading by the owner's decision but not for doing. Minuit can't check that the tunnel uses the port; the docs say so.
- **From Minuit's own page:** POST; exactly one `Origin`, equal to the address asked; the `Host` port must be the one the request arrived on; `Sec-Fetch-Site`, if sent, must be `same-origin`; and a header with an HMAC over the project and file, made with a secret of this run. A page on another port of this computer is another origin and can't read it.
- **The file is looked up again** by the rules of Copy path (`files.find_file`), so the key alone doesn't decide what is asked. The request names the project's root and the path in it, or, for a linked worktree outside the root, the folder the file was found in.
- **The program** comes from `config.toml`, else an absolute folder on `PATH`, else Folio's own install folder; never the current folder, which `shutil.which` also searches on Windows.
- **Left open:** another account on the same computer can load the local page, key included. Hence off by default and only for a computer with one user, as Folio's ADR asks.

### Feature tour (owner, 2026-12-12)

- **On demand only.** The owner asked for a way for people to learn about features: look at which features are in use and, when asked, recommend others that could be useful. It never appears unasked and never watches usage: the Tour page (`/tour`, linked from Settings) and the companion mod's `/minuit tour` (the owner's main interest) show it when opened.
- **Nothing new is recorded.** "In use" comes from what Minuit already holds: the running config, each project's issues and labels, the stored changes and heartbeats (`Store.actor_counts`), and whether a roadmap record exists. Which pages are opened, and whether the connector is used, are said to be unknown rather than tracked.
- **Rules, not guesses** (`tour.py`): a feature is suggested only on a clear sign in that data. Label settings (`verified_label`, `dismissed_label`, `gate_label`, `lane_prefixes`) only when issues already carry such labels, because Minuit asks no one to add a label. Heartbeats when changes are recorded but no agent update ever arrived. Per-subagent actor names when heartbeats carry subagent names (`<type>-<6 chars>`) that no bd change carries. `readers` is listed as available (not suggested) when Minuit is reachable from elsewhere and watches several projects: it matters only if other people sign in, which Minuit can't see. The installable app when remote access is set up. Groups from five projects. The roadmap record is listed as available, never suggested (nobody is nudged to keep one). Team setups and remote access are listed as available when not used.
- **One set of rules for both.** `GET /api/tour` (with `project_id` for one beads project) returns them, under the same readers rules as every page. The mod writes them as text, adds its own options (it drops the actor-names suggestion once `setActor` is on, as Minuit's evidence predates it, and lists `statusLine` when off), and passes the text to Claude as context so it can answer questions about it. With Minuit not running it covers only the mod.

### Search and filters

- Free text over title, description, design, acceptance criteria and notes; filters on status, type, priority, label, assignee or actor, epic and ready/blocked.
- Filter state lives in the URL so a view can be bookmarked.
- Several projects at once: the first 25 matches of each; one project: the first 200.

### Project insights (approved and built 2026-12-12, epic minuit-2g1)

A page per project, `/p/{slug}/insights` ("Insights", beside Board), for how the project grows and how work gets done. Read-only like every page; agent text stays escaped.

**Where the numbers come from**

- Full history for every project: each issue's `created_at`, `started_at`, `closed_at`, type and parent. Opened vs closed, throughput, cycle and lead time, backlog age, type mix and "added after work began" all work back to the project's first issue.
- Partial history: deferrals, reopens and time spent blocked come from Minuit's own change log, so they start when Minuit began watching the project. The page says from which date.
- **Dismissed** comes from clear signals only, never guessed from close-reason wording (owner, Q1): bd's own records (an issue superseded with `bd supersede`; a custom status in the `done` category, such as `wontfix`) and an opt-in per-project label (`dismissed_label`), like `verified_label`. What each bd signal leaves in the data is to be verified with real bd before relying on it. Every other close counts as resolved.

**What it shows**

- **Opened vs resolved, dismissed and deferred** over time (cumulative, by day or week).
- **Added after work began**, per epic (owner, Q2): "planned N, added M after work began", the baseline being the moment the epic's first child was started. The added part is split by clear bd signals: `discovered-from` or `caused-by` count as found while working, the rest as other. No "scope creep" label or verdict: added work is often the task turning out bigger than it looked, and dates cannot tell the two apart. Model-side classification is not built; it may return if the neutral number proves useful.
- **Throughput:** issues resolved per day or week.
- **Cycle time** (started to closed) and **lead time** (created to closed): median and slow end (90th percentile).
- **Backlog age:** how old the open issues are, with the oldest listed.
- **Mix by type** over time (bug, feature, task, others).
- **Reopen rate** and **time spent blocked** (partial history, see above).
- **Forecast** per open epic: open children divided by the epic's recent daily resolution rate (up to 28 days), shown as a range from good and slow days and marked as an estimate. Hidden under 7 days of history. (First designed weekly with 3 weeks of data; changed on real data: Folio's 231 issues all fell in one week.)

**How (defaults, owner not asked)**

- Time range: 4 weeks, 3 months, or all; all by default. Buckets are days when the range covers at most 6 weeks, else weeks (UTC, Monday first): agents close dozens of issues a day, so weekly buckets showed a young project as a single point.
- Charts are SVG drawn on the server: no new front-end library, works in the installed app offline. They follow the dataviz method: a validated palette in light and dark, a legend and direct labels, hover tooltips, and a table view of the same numbers.
- The numbers are pure functions of a `Graph` and the change log (`insights.py`, fed by `Store.status_events`), tested on hand-built graphs; the page re-renders live like the others.
- Forecast pace: earliest from a good day (upper quartile of daily closes), typical from the average day, latest from a slow day (lower quartile). When a quarter of those days closed nothing, there is no latest date.
- A dismissed issue without `closed_at` (a custom done status) takes its date from the change log's last move to that status, else from `updated_at`.

### Accessibility (minuit-88o, checked 2026-12-22)

The aim is WCAG 2.2 AA. Checked with axe-core on 20 pages in light and dark at 1280 and 320 px, by keyboard on a live page, and in forced-colours mode. No real screen reader was used, so how it sounds is untested.

- **An update must not move the reader.** `live.js` replaces all of `#live` on each change, so it first notes the focused control, which `<details>` are open and how far wide boards and tables are scrolled, and puts them back. A control is found again by its block (`data-key`), project, and address or words. If it is gone, focus goes to `#live`, not to the top of the page.
- **Only news is announced.** Nothing inside `#live` is an alert or status region: it would be read out again at every update. `live.js` writes to one hidden status line (`#announce`) instead: a warning that wasn't there before, the PC going offline and coming back, and the result of a filter or search (a fragment can say it with `data-summary`). Ordinary changes are not announced; on a busy project that would never stop.
- **Colour never stands alone.** Shares of the open work bar are written on it in near-black or white, whichever reads at 4.5:1 (`--on-*` beside `--work-*` in `frontend/app.css`). Links inside muted text are underlined. The bars keep their colours in Windows contrast themes.
- **The graph is a picture** to a screen reader, named as such; the lists beside it hold the same chains.
- **Long words wrap** everywhere, since one unbroken title from an agent would otherwise make a phone page scroll sideways.

### Mobile

- Overview, attention strip, live feed and issue detail are designed phone-first.
- The graph stays a PC view; on the phone the selected issue's upstream and downstream show as indented lists with the same "becomes ready / 1 of N" markers.
- The PWA is optional (`[features] pwa`, off by default; minuit-7kz.3). Off, pages carry no manifest link and `/manifest.webmanifest` is 404, but `/sw.js` still answers, with `sw-retire.js`: a device that installed Minuit earlier checks `/sw.js` on its next visit, gets a worker that deletes the `minuit-` caches, unregisters itself and reloads open pages. A 404 would leave the old worker and its cached pages in place. When a page says PWA is off, `live.js` asks the browser to update any worker rather than unregistering it: unregistering from the page leaves the old worker controlling it, and in a test (Chromium, 2026-12-12) it saved the reloaded page into a fresh cache after the page had cleared them. `live.js` deletes `minuit-` caches itself only when no worker controls the page. Verified end to end in Chromium: with the setting turned off, the next visit fetched `/sw.js`, and the registration and caches were gone.
- When the PC is unreachable, the PWA shows the last state it cached with a "PC offline since" banner. While the PC sleeps Cloudflare still answers, with its own error page (a 5xx status such as 530), so the service worker must treat any response that is not from Minuit (wrong status or missing an app marker header) as offline, not only network failures.

## Companion Claude Code mod

The mod supplies the in-progress signal the viewer cannot invent. It is a separate deliverable; the viewer must work without it.

- **Checkpoints (in beads):** meaningful steps are added as `bd` comments on the claimed issue (`bd comments add`; confirm the exact syntax for the installed bd version): approach chosen, tests written, tests passing, blocked on X. Comments keep the issue's notes field as the clean end-of-task summary.
- **Heartbeats (local file, not beads):** hooks on subagent start, subagent stop and every N tool calls (N configurable, default 10) append one JSON line to `heartbeats\<beads project_id>.jsonl` in Minuit's folder (`MINUIT_HOME`, else `%USERPROFILE%\.minuit`; the mod follows `MINUIT_HOME` since 2026-12-12, minuit-dgq): time, actor, issue id, step, last test result if known. The `project_id` comes from `.beads/metadata.json`, which is the same in worktrees, so agents in worktrees report to the right project. If the task id cannot be determined, write nothing.
- **Why not AppData:** files that the Claude desktop app writes under `%APPDATA%` or `%LOCALAPPDATA%` can be private to that app, so a normal Minuit process might not see them. The home folder avoids that.
- **Minuit's side:** the watcher also watches the heartbeat folder; heartbeats show in the feed, the issue detail and the stale check, but never count as beads data. Minuit trims heartbeat lines for issues closed more than a day ago (Minuit owns this file; it is not beads).
  - Built (2026-12-11): line format `{"at": ISO time (the mod writes milliseconds), "actor", "issue_id", "step", "tests"?}`, one JSON object per line; lines without `issue_id` or `at` are ignored, text is clipped to 300 characters and escaped. Each line becomes a feed event of kind `heartbeat` (source `heartbeat`). Because the mod appends while Minuit reads, the file is not rewritten in place: past 256 KB Minuit renames it, reads the rest and deletes it (the mod's next append starts a new file; on Windows a rename that fails because the file is open is retried later). Heartbeats of issues closed more than a day ago are deleted from Minuit's store, checked at most hourly.
- **Per-agent identity:** set `BEADS_ACTOR` per subagent (beads honours `BEADS_ACTOR` and `--actor`), for example `orchestrator`, `sonnet-subagent-<short id>`. The viewer then shows who is on what. Whether a hook can set an environment variable for one subagent's commands only is **not yet verified**. If it cannot, the brief template tells each subagent to pass `--actor <name>` on every `bd` call, and the hooks check for it.
  - Built (2026-12-11), in `companion/minuit-companion`: the mod does not set an environment variable. With the `setActor` option on, its `tool.call` hook adds `--actor <agent type>-<last 6 of the agent id>` to each bd command a subagent runs through Bash or PowerShell, and the main conversation's bd commands get the `orchestratorActor` option's name if one is set. Both are off by default (`setActor` false, `orchestratorActor` empty), because they rewrite the commands the user's agents run. The flag goes after the command's own words, so permission rules like `Bash(bd update:*)` still match. Lines the mod's small reader does not follow (`$(...)`, subshells, heredocs) are left unchanged.
  - Verified with bd 1.2.2 (2026-12-11): `--actor` sets the assignee on `--claim`, the comment `author`, and the `actor` in `interactions.jsonl`. `BEADS_ACTOR=x` does the same for a comment. A real headless session with the mod loaded showed all three under `general-purpose-<id>`, and the issue's notes were unchanged.
  - Comments: `bd list --json` and the `issues.jsonl` export carry only `comment_count`. Minuit's issue page reads the text with `bd --readonly comments <id> --json` (which works under `--readonly`), and fetches again only when the count changes.
- **Optional status line:** a compact line such as `M4 3/7 · 1 stale · 2 in progress` with a link that opens the viewer.
  - Built so far (2026-12-11): an opt-in line (`statusLine`, off by default) naming the issues the conversation and its subagents are on (`minuit: on X · 2 subagents on Y, Z`). Built (2026-12-12, minuit-oik.4): the line also carries Minuit's numbers for the session's project, read from `GET /api/status` on `127.0.0.1` at most every 30 s (1.5 s timeout) and matched by `project_id`: the current milestone (the first epic with children, shortened to its `M<n>` title or id) with closed/total, in progress, quiet (in progress with no update past the stale threshold), blocked, and `not updating` when the project is stale, for example `minuit: Minuit M4 3/7, 2 in progress, 1 quiet · on X`. `/api/status` answers only for projects the caller may see (`readers`). When Minuit doesn't answer or doesn't watch the project, the line keeps only the issues.
- **Checkpoint rule for briefs:** add to the orchestrator's subagent brief template: add a `bd` comment at approach chosen, tests written, tests passing, and blocked on X. The heartbeat hooks are the safety net when agents forget.
- **Limits:** follow the repo's existing rules (Folio's CLAUDE.md, the Beads integration block). Comments must be short; never spam, never write outside the claimed issue. The mod never writes heartbeats into beads.
- The mod must be built and tested in Claude Code (terminal or the Desktop app's Code tab), which is where mods load.

## Roadmap record (approved and built)

The owner asked to hold off building it (2026-12-11), then took it off hold (2026-12-12, bead minuit-4vf). Principles and rules below were agreed with the owner on 2026-12-11. Built 2026-12-12: `roadmap.py` (read, check, merge with the epics), the card and project page, the connector's `project` tool, and the companion mod's `/minuit roadmap [update]`.

**Principle:** Minuit gives people insight into their project; it does not change their workflow to Minuit's. Nothing about a roadmap is required, offered unasked, or inferred without being asked.

- **Why:** milestones and features often exist before their beads do. The overview should show them next to the epics that do exist.
- **No required file:** people keep plans in different ways, so Minuit does not look for a ROADMAP.md. The record is optional and kept by the person's own agent.
- **Where:** Minuit's folder, `~/.minuit/roadmaps/<beads project_id>.toml` (or under `MINUIT_HOME`), never the repo. Named by project id like the heartbeat files, so a checkout and a mirror of one project share it and a rename doesn't lose it. A repo copy for teams waits until a team asks for one.
- **What:** a list of milestones in the record's order, each with a title, status (planned, active, done), an optional linked beads epic, a short note, an optional target date (off by default), and how it is known:
  - **stated:** written down as a plan somewhere, or said by the person; the record keeps the source (a document, an epic, "told me on <date>").
  - **inferred:** pieced together by the agent from things that were not a plan (a cluster of issues, a run of commits); always labelled inferred, with a short reason.
- **Only on request:** the companion mod never offers, suggests or nudges a roadmap. `/minuit roadmap` collects stated items only and creates no features, milestones or epics. The agent infers only when the person asks for it in that request; each inferred item is shown and kept only on the person's yes. `/minuit roadmap update` re-checks the stated sources, adds no new inferred items unless asked, and flags an inferred item whose evidence has gone. Minuit itself never infers anything.
- **No approval mechanism:** there is no command to promote an inferred item. It becomes stated the ordinary way (someone writes it into a plan or creates the epic) and the next update records it so. Seeing it marked inferred is meant to prompt the person to take it to their orchestrator or architect.
- **On the card:** a milestone linked to an epic shows the epic's real progress; a stated one without shows "planned, not in beads yet"; an inferred one is visibly marked inferred with its reason. Epics not in the record follow the recorded milestones. When the record and beads disagree (the record says done, the epic has open work) both are shown with a warning; beads is never overridden. An old record says when it was last updated; there are no automatic nudges. No record means the card shows epics only, as now. Minuit only reads the record.
- **Inferred items show by default** (owner, 2026-12-11), always marked inferred with their reason; there is no "show inferred" toggle. The person asked for them and approved each one, and seeing them is the point.
- **How it was built** (2026-12-12):
  - The record is TOML: `project`, `updated` (a date), and `[[milestone]]` tables with `title`, `status` (planned, active, done), `known` (stated, inferred), and optional `epic`, `note`, `target`, `source`, `reason`, `evidence_gone`. A milestone with a missing title, status or kind is left out and named on the project page; text is clipped (titles 200 characters, other fields 500), at most 100 milestones, files up to 256 KB. The monitor rereads the file only when its size or time changes and re-renders the card when it changes.
  - Disagreements shown: the record says done while the epic has open children or is open; the record says planned or active while the epic is closed; a linked id that isn't an epic, or isn't in beads; an inferred milestone whose evidence is gone. The card shows the first five milestones, then the open epics the record doesn't name; the project page shows all, with sources and notes.
  - `/minuit roadmap` can't start Claude's turn from inside the command (the engine refuses a prompt submitted from a `command.run` hook, as it would wait on that hook's own turn, and a command's `context` notes start no turn: checked with `claude -p`, 0 turns). So the mod shows its reply, then submits the rules as a prompt from a task that waits 50 ms, after the command has returned. Checked in a live session (stream-json input kept open): the prompt started a turn, and the agent read the stated sources and went to write the record at the right path. With a stated-only request it inferred nothing.

## Requirements, security and testing

### Performance and freshness

- A beads change appears in an open browser within 5 seconds.
- Debounce file events (about 1 to 2 seconds) and run at most one `bd` refresh per project at a time; never poll `bd` on a timer faster than once a minute as a fallback.
- **A project whose checks stop is shown as not updating** (minuit-zhl). Each monitor notes when a check last ended, in a result or an error. A task outside the monitors looks once a minute; after 10 minutes of silence (or three intervals, if longer) on two looks in a row the project is `quiet`, which counts as stale everywhere. Two looks, because the first after the computer wakes can come before the checks have run. Minuit only says so and does not restart the tasks: an unknown fault should be seen, not hidden.
- **"Last checked"** moves on its own: a check that finds nothing new sends a small `checked` event, at most every 30 seconds per project, and the page changes only that time.
- **Log file** (minuit-cdk): `minuit.log` in Minuit's folder, 1 MB, three old ones. Page requests stay out of it, since a search is in its address. On Windows a file another program has open can't be renamed; the log then grows until it can, rather than losing lines.
- Handles at least 10 projects and 2,000 issues per project without the UI lagging.

Measured 2026-12-12 (bead minuit-51c) on a 24-core Windows 11 PC with bd 1.2.2: 10 projects of 2,000 issues each, built with real bd by `scripts/make_perf.py` and measured by `scripts/measure_perf.py` against a scratch Minuit (five loads per page):

| Page | Median | Slowest | Size |
| --- | --- | --- | --- |
| Overview (10 projects) | 48-59 ms | 86 ms | 70-83 KB |
| Project | 22-33 ms | 43 ms | 40-45 KB |
| Board | 27-46 ms | 51 ms | 114 KB |
| Insights | 24-29 ms | 60 ms | 59 KB |
| Issue | 15-16 ms | 41 ms | 4 KB |
| Explorer (an epic) | 16-17 ms | 39 ms | 15 KB |
| Search (two words, every project) | 188-214 ms | 325 ms | 714 KB (smaller since 2026-12-22, see below) |
| People | 56-63 ms | 71 ms | 329 KB (15 KB since 2026-12-21, see below) |
| Feed, settings, /api/status | 16-31 ms | 43 ms | 2-55 KB |

- **People, trimmed (minuit-aoe, 2026-12-21)**: a row shows the first five issues in progress (stalled first), an agent type its first five subagents, and the unclaimed list its first 20; the rest is counted and linked to the person's page or the board. The closed list is only on the person's page. On the same kind of data, made in memory: 303 KB before, 15 KB after. The connector's `people` tool still gets everything.
- **Search, trimmed (minuit-6kh, 2026-12-22)**: a search of several projects shows 25 matches from each and links to that project's own list of up to 200. On data of the same shape made in memory (shorter text, so not comparable with the table): 432 KB before, 60 KB after.
- One bd refresh of a 2,000-issue project takes 1.1-1.7 s; Minuit's own work on it (parsing, diff, graph, saving the snapshot) about 35 ms. Memory: about 255 MB with all 20,000 issues loaded.
- **A change in one project** reaches an open browser 1.3-1.8 s after bd finishes writing (bd's own `update` took 0.5 s). Within target.
- **All ten projects changing in the same second**: 3.4-6.5 s (median 4.0 and 5.4 s in two runs). Ten snapshots at once take 2.4-4.3 s each against 1.2 s alone: the bd processes compete for the CPU. Over target in this extreme case. What was tried (minuit-fc1, same PC, ten snapshots started together):
  - **Capping how many refresh at once makes it worse**: the last project arrived after 3.6 s uncapped, 4.5 s with at most 5 at once, 6.5 s with 3, 8.1 s with 2. The bd work is the same; a cap only adds waiting.
  - **Each bd command is mostly start-up**: alone, `bd version` takes 0.18 s, `ready` 0.36 s, `list --all` 0.50 s, `blocked` 0.54 s; ten at once about twice that. One project's reads together take 1.2 s, more than the slowest alone, so they partly wait on each other.
  - **`bd statuses` is no longer asked every time** (it was a fifth of each snapshot's bd processes). Custom statuses live in bd's database (`bd config set status.custom` changes no file), so there is no signal of their own; but they matter only for issues that use them. The snapshot asks on the first refresh, when an issue shows a status the last answer didn't list, and at least every 10 minutes; a status in use that changes category is seen up to 10 minutes late. Without it, the ten-at-once test brought the last project in at 2.9 s instead of 3.6 s.
  - **Kept and accepted**: with that change, two runs of `measure_perf.py` gave a median of 4.5 and 4.8 s and a slowest of 5.5 and 5.7 s when all ten change at once (slowest was 6.5 s). A single change is still 1.2-1.6 s. The rest is bd's own work for 30 processes at once. A lighter list doesn't help: `bd list --all --updated-after <date>` returning almost nothing took 622 ms against 663 ms for all 2,000 issues (and would miss deletions), so the cost is bd starting and opening the database, not the size of the answer.
- Found and fixed while measuring: on Windows, reading the manifest while Dolt replaces it can fail with "Permission denied" for a moment, which counted as a failed refresh (project marked stale, retried after 5 s). The read now retries for up to half a second first (`signals.BUSY_RETRIES`). And `bd version` is asked once per bd.exe rather than on every refresh.

### Reliability

- Runs at login or as a Windows service and restarts on crash. As built: a Task Scheduler task (scripts/install-startup.ps1) runs `conhost.exe --headless` → PowerShell → scripts/run-minuit.ps1, under the user's own account. Verified behaviour, 2026-12-11, Windows 11:
  - Without the headless conhost, Windows 11 opens the task's console in Windows Terminal, which ignores `-WindowStyle Hidden`; closing that window ended Minuit (exit 0xC000013A).
  - Task Scheduler's restart-on-failure does not restart a program that exits, only a task that fails to start, so run-minuit.ps1 restarts Minuit itself (5 s, doubling to 60 s after quick failures).
  - Stopping the task ends only its root process (the conhost), so run-minuit.ps1 watches the process that started it and exits when it is gone; a kill-on-close job object it joins first then ends uv, minuit.exe and both python processes.
- If `bd` fails or times out, keep the last good snapshot, mark it stale with the error, and retry with backoff. Never show a half-parsed state.
  - The same goes for any other error in a refresh, such as a locked history database or a file in use (minuit-9s0, 2026-12-21). `ProjectMonitor.refresh`, `check` and `read_heartbeats` never raise, because an escaping error ends the project's loop and the page then shows old data as current. A refresh stores its events, its snapshot and its read position in one transaction (`Store.record_refresh`), so a retry neither loses nor repeats a change. One project's failed start doesn't stop the others, and `load_config` raises only `RegistryError`.
  - One `[[project]]` entry that can't be used doesn't reject the file (minuit-ng3, 2026-12-21): it goes to `Config.problems`, is shown with its reason, and `watch_config` loads the file again every 60 s while there are any. Its message follows the project's `readers`; if those can't be read either, only this computer sees it. A later entry with the same name is left out too, so it can't stand in for the first. The event store holds history of projects not now watched, so a request from elsewhere always reads it through the list of projects it may see.
  - Bad input never holds a project up (minuit-3xo, 2026-12-21; `tests/test_failures.py`). A line in `interactions.jsonl` or a heartbeat file that isn't usable is skipped, and odd values become text (`events._text`, `_named`): before, one such line failed every refresh, since the read position only moves on success. A damaged `minuit.db` is renamed to `minuit.db.damaged-<time>`, never deleted, and a new one started (`Store.open`); a locked or unreadable one is not, because its history is fine.
  - `history_days` (minuit-hde, 2026-12-21) is opt-in, since deleting history can't be undone. `Projects.listen` calls `Store.trim_history` once an hour and after the setting changes. Status changes stay, without actor and reason, for Insights; `_insert_events` applies the same rule, so reading bd's log again from its start brings nothing back.
  - Stored history belongs to a beads `project_id`, not only a name (minuit-4yf, 2026-12-21). `Store.claim` runs before a monitor reads or adds any: another owner's rows are set aside under `<name>@<project_id>`, never deleted, and brought back if the name returns to them. A project under a new name takes over its history from the name it had, unless that name is still registered for it or its entry can't be read (minuit-89m, 2026-12-24). A mirror not yet set up claims an empty history.
- Tolerates beads schema drift: unknown fields ignored, missing fields shown as absent, and a visible warning when the `bd` version differs from the one last tested.

### Security

- The server binds to `127.0.0.1` unless `host` says otherwise (owner's decision, 2026-12-12, minuit-fil); by default `cloudflared` or another proxy is the only way in from outside. With a non-loopback `host`, local means a loopback client address too, and `required = false` is refused (at load, and while running against the address actually listened on) unless `allow_anonymous_on_network = true`. A config that fails to load at startup means listening on `127.0.0.1`: a mistake never opens the network. Chosen over refusing to start, because the run-at-login watchdog would restart a refusing Minuit forever.
- Cloudflare Access policy limits access to the owner's identity. Notes and descriptions can contain sensitive project details.
- Live updates through Cloudflare: send a keepalive at least every 30 seconds, because Cloudflare closes idle proxied connections after about 100 seconds. (Met by FastAPI's SSE response, which sends a `: ping` comment after 15 seconds of silence.)
- PWA install behind Access: browsers fetch the manifest without cookies, so add `crossorigin="use-credentials"` to the manifest link, or an Access bypass rule for only the manifest and icons.
- Read-only: no endpoint invokes a mutating `bd` command. The mirror loop's two writing commands run only inside `~/.minuit/mirrors` (checked in `BdRunner`, tested).
- Defence in depth behind the tunnel: validate the `Cf-Access-Jwt-Assertion` header (signature against the team's Access certificates, and the audience tag) on every request, so a misconfigured tunnel or Access policy does not leave the app open.
  - Built (2026-12-11, `src/minuit/access.py`): cloudflared connects from 127.0.0.1, so the client address cannot tell local from remote. A request counts as remote when its Host is not a loopback name or it carries any header Cloudflare's edge adds (`Cf-Ray`, `Cf-Connecting-Ip`, ...). Since 2026-12-21 (minuit-c5z) it also counts as remote with a header other proxies add (`access.PROXY_HEADERS`, `X-Forwarded-*`), because some, nginx by default, replace the Host with 127.0.0.1. One that adds no such header can't be detected on `port`: the Host is the visitor's to choose. `proxy_port` (below) is the answer. Remote requests need a valid RS256 token from `https://<team_domain>/cdn-cgi/access/certs`, issued by the team domain, for the configured audience, unexpired (30 s leeway); with no `[access]` settings they are refused outright. Local requests pass.
  - `[auth]` (owner's decisions, 2026-12-12; epic minuit-j5u, minuit-3pf): no built-in login; Minuit trusts a sign-in done in front of it. `provider` (`none`, `cloudflare-access` or `jwt`; jwt built 2026-12-12, minuit-tvg: header, jwks_url, issuer, audience, algorithms from a fixed asymmetric list, never HS* or none; Cloudflare Access is that check with its settings filled in, `registry.cloudflare_token`) and `required` (default true, the owner's switch). Not required: a remote request with no sign-in is let in anonymously, one with a present but invalid token is still refused. `provider = "none"` with `required = false` is open. `[access]` stays as shorthand for cloudflare-access + required. Whenever `required` is false, every page shows a banner (`base.html`, outside `#live`) and the log warns at startup and when `[auth]` changes (`access.anonymous_access_warning`, minuit-by4). The guard puts `remote` and `user` (the token's email; a subject is not a name) on `request.state`. Per-project access (built 2026-12-12, minuit-080): `[[project]] readers` lists emails or `*@domain`; `Web.visible(request)` is the one filter every route, the event store (`only`), the stream (per message) and settings go through; a project not visible answers 404; a remote request sees projects with no `readers`, local requests see all (owner's decision pending in docket q18, default chosen: no list means visible). Config errors are never spelled out to a remote request. Groups claims are not read. Every response carries `X-Minuit: 1`, the app marker the service worker checks.
  - Every response carries a Content-Security-Policy (only Minuit's own scripts, styles and connections; inline styles allowed, since the templates and Cytoscape set them), `X-Frame-Options: DENY`, `nosniff` and a same-origin referrer policy (minuit-nnu). FastAPI's `/docs`, `/redoc` and `/openapi.json` are off. The policy makes a redirect to an outside sign-in page look like a failed request, so `live.js` then checks whether the sign-in has ended and reloads.
  - After an independent review (minuit-v96, 2026-12-22): `proxy_port` is a second listener where every request is remote, told apart by the port in the ASGI `server` address, so it needs no trust in the proxy. The Host must be exactly a loopback name, several Host headers count as remote, and so does the configured token header. `[auth] hostnames` limits the names a remote request may use, against DNS rebinding with `required = false`. The guard refuses background requests from other sites (`Sec-Fetch-Site: cross-site`), since they can cost time without being read. Settings and the tour go by `readable_by` on the config, not by which monitors run: a hidden project that fails to start has no monitor. Remote live streams end at the token's expiry, when `[auth]` changes, or after 30 minutes. PyJWKClient's per-key cache is off, because it has no time limit. A `project_id` must be a plain id (`registry.usable_project_id`), since files are named after it, and issue links quote the id (`web.issue_url`).
  - A token whose `email_verified` is false is refused (minuit-wkm); most services leave the claim out, and then the email is accepted.
- Issue titles, descriptions, notes and close reasons are untrusted text written by agents. Escape or sanitize them before display (Markdown rendered through a sanitizer, no raw HTML), so they cannot inject scripts.
- When the Access session expires, the live stream's reconnect is redirected to the Cloudflare login page. The client must detect a failed or redirected reconnect and reload the page so the owner can sign in again, instead of silently showing a frozen view.

### Testing

- Fixtures: capture Folio's `issues.jsonl`, `interactions.jsonl` and `bd ready/blocked/list --json` output as test data, plus small synthetic graphs for cycles, epic-level blocking and multi-blocker dependents.
- Unit tests for the graph logic: upstream and downstream closure, parent-epic blocking, "becomes ready / 1 of N", critical path, cycle detection.
- A check that the app's ready/blocked sets equal bd's output exactly for every fixture.
- End-to-end test: change a fixture repo with `bd` and assert the browser updates within the freshness target.
- Mobile layout checked at phone width, and PWA install verified behind Cloudflare Access.

## Milestones and acceptance criteria

The build order, with where each milestone stands. Every milestone is part of the deliverable; the order only sequences the work. The work itself is tracked in beads; each milestone is an epic.

1. **Data core.** Project registry, `.beads` watcher, `bd` runner, snapshot store, graph model with the semantics above.
   - Done when: for every fixture, ready/blocked sets equal bd's output, and the graph tests pass; a test shows agents' `bd` writes still succeed while Minuit refreshes continuously; the worktree assumption is verified; and backup growth per refresh is measured.
   - Status: done (epic minuit-9ca, 2026-12-10).
2. **Server and live updates.** HTTP API plus a live event stream to the browser.
   - Done when: a `bd` change in a test repo reaches the browser within 5 seconds, and a `bd` failure shows as stale without crashing.
   - Status: done (epic minuit-32e).
3. **Overview, live feed, board and issue detail.**
   - Done when: Folio's counts match `bd`, the feed shows close reasons and notes, and `folio-y2u.4`-style "in progress but blocked" items appear in the attention strip.
   - Note (2026-12-10): Folio has moved on since these examples were written; `folio-y2u.4`, `folio-y2u.5` and `folio-u6y.1` are now closed. The same shapes are kept in the synthetic fixture (`tests/fixtures/synthetic-graph`, built with real bd): `B2-in-progress` is in progress but blocked through its epic, `target` waits on several blockers, and `Bsub1` is blocked through two levels of epics. Milestones 3 and 4 are checked against those, and against Folio wherever a live equivalent exists.
   - Status: done (epic minuit-rdo).
4. **Dependency explorer.**
   - Done when: clicking `folio-y2u.5` shows its four open blockers, clicking `folio-u6y.1` shows the path through epic `folio-u6y` to its blocker, and downstream markers read correctly.
   - Status: done (epic minuit-1mi), checked against the synthetic fixture's equivalents.
5. **Search, filters and optional layers** (gates, label lanes) configured per project.
   - Done when: a free-text search finds a Folio issue by a word that appears only in its notes; a filtered view reloaded from its URL shows the same results; Folio's gate view lists its 9 `gate`-labelled tasks with closed-blocker shares matching `bd`; and a second test repo with no layers configured shows no gate or lane UI.
   - Status: done (epic minuit-a08).
6. **PWA and remote access.** Manifest, service worker with last-state cache, `cloudflared` service, Access policy.
   - Done when: installed on the owner's phone behind Access, live updates survive 10 idle minutes, and the offline banner shows when the PC sleeps.
   - Status: done (epic minuit-eji, accepted by the owner on the phone, 2026-12-11). Since 2026-12-12 the installable app is optional and off by default (`[features] pwa`, minuit-7kz.3).
7. **Companion Claude Code mod.** Heartbeat hooks, per-subagent `BEADS_ACTOR`, optional status line, brief-template rule.
   - Done when: a Folio subagent run produces checkpoint comments under its own actor name and heartbeat lines in the local file, all visible in the viewer, and the issue's notes field is unchanged by the mod.
   - Status: accepted (minuit-oik.3); the status line with Minuit's counts built 2026-12-12 (minuit-oik.4).

Added after the first plan:

8. **Teams.** Groups on the overview, projects on a shared Dolt server, and git-synced team mirrors; who sees which project from elsewhere (`readers`).
   - Status: built and tested with real bd and dolt on one Windows computer (epic minuit-nk7), with the People page across projects (minuit-5ou, 2026-12-12): `/people` and `/people/{name}` from `views.people`, over the projects the reader may see.
9. **Sign-in and settings.** A read-only settings page (minuit-hlu); `[auth]` with pluggable providers and a required switch, the anonymous-access banner, the `host` guard (epic minuit-j5u).
   - Status: done 2026-12-12.
10. **Publishing for others.** Remove personal data, contributor and security docs, install from GitHub, macOS and Linux support, CI, then a fresh squashed public repository (epic minuit-7kz).
   - Status: done 2026-12-12. Public at github.com/bbuehne/Minuit from one squashed commit; the earlier history stays in a private repository, and beads' Dolt sync points there.

## Decision log

Questions the orchestrator should not decide alone. Ask the owner and record the answer here, with its date. The decisions taken when Minuit was started are in [Decisions already made](#decisions-already-made); later ones live beside the design they shaped, and are listed here so they can be found.

### Decided

| Date | Question | Answer | Recorded in |
|---|---|---|---|
| 2026-12-10 | Name | Minuit. | Purpose |
| 2026-12-10 | Stack | FastAPI over Flask; SQLite for history. | Decisions already made |
| 2026-12-10 | Where progress signals go | Checkpoints as bd comments; heartbeats in a local file. | Companion Claude Code mod |
| 2026-12-11 | How front-end libraries come in | npm dev dependencies, built output committed; running Minuit needs no Node. | Decisions already made |
| 2026-12-11 | May Minuit ever write with bd? | Only into team mirrors it made itself (`bd init --remote`, `bd dolt pull`); never pushes. | Decisions already made; Security |
| 2026-12-12 | Installable app | Optional, off by default (`[features] pwa`). | Security; configuration reference |
| 2026-12-12 | Settings in the UI, or edit the file? | A read-only settings page; settings change only in `config.toml`. | Settings |
| 2026-12-12 | Sign-in | No login of Minuit's own: trust a sign-in in front (Cloudflare Access, a signed token, or none), with `required` as an on/off switch; banner and log warning whenever sign-in isn't required; a network `host` with `required = false` needs `allow_anonymous_on_network`. | Security |
| 2026-12-12 | Publishing | Keep Folio's issue text, anonymised, and publish a fresh squashed repository; copyright under the owner's full name. | epic minuit-7kz |
| 2026-12-12 | Where the public repository lives (docket q19, q20) | Rename the private repo to Minuit-private and create a new public bbuehne/Minuit; Minuit's own `.beads` files are published too, after a scan. | epic minuit-7kz |
| 2026-12-12 | People view (docket q21-q23) | A People page in the top menu plus a page per person; subagents grouped by agent type; each row shows work in progress by project, stalled issues, closes in the last 7 days and last seen. | Milestones 8; teams guide |
| 2026-12-12 | Ask Minuit questions in plain words? | Yes: a read-only MCP connector over the data Minuit already shows, so any Claude session can answer "how is M4 going, anything stuck?" without the orchestrator. Minuit gets no AI of its own. It lives inside Minuit at `/mcp`, beside the pages, with the same data and readers rules; this also makes the phone app easiest later, through the existing tunnel (its sign-in step is not yet worked out). | bead minuit-gq1 |
| 2026-12-12 | Writes from the UI (claim, close, note)? | No: Minuit stays read-only. Writes would need per-person identity, actor names and forgery protection on a site reachable from the phone, and would put Minuit inside the agents' workflow. Changes go through an agent or `bd`. | Security; Conventions |
| 2026-12-12 | Tell "closed" from "closed and checked"? | Yes, opt-in: a project setting names the label Minuit shows as verified (for example `verified_label = "verified"`). Off by default; Minuit defines no label of its own and asks no one to add one. Built 2026-12-12: a verified tag on closed issues carrying the label (issue page, board, search, lists, connector) and "N verified" on the project card. | bead minuit-912 |
| 2026-12-12 | How do people learn about features? | A feature tour, only when asked: `/minuit tour` and a Tour page list what is in use, what might help (from clear signs in data Minuit already holds) and what else is available. Nothing new is tracked. | [Feature tour](#feature-tour-owner-2026-12-12) |
| 2026-12-12 | Notifications? | Not yet: wait until the owner knows which moments are worth an alert. When built, start light (a desktop notification on the PC, or a hook to a service the person chooses, such as ntfy) before phone push, which needs the installable app and a browser push service. | Decision log |
| 2026-12-12 | Milestones not in beads (docket q7) | Build the roadmap record as designed; off hold. | [Roadmap record](#roadmap-record-approved-and-built); bead minuit-4vf |
| 2026-12-12 | Project insights page | Yes. Dismissed only from clear signals; neutral "added after work began" instead of a scope-creep verdict; core measures plus reopen rate, blocked time and a marked forecast. | [Project insights](#project-insights-approved-and-built-2026-12-12-epic-minuit-2g1); epic minuit-2g1 |
| 2026-12-23 | May a page make Minuit do something on the computer? | One thing: ask Folio to open a project file. Off by default, local pages only, with `proxy_port`; Folio asks the person. Beads stay read-only. | [Open in Folio](#open-in-folio-minuit-zfv-owner-2026-12-23); bead minuit-zfv |

### Built with a default, owner not asked

| Question | What Minuit does | Where to change it |
|---|---|---|
| Stale threshold for in-progress work | 30 minutes, per project. | `stale_minutes` |
| Who sees what waits in Eponine from another device | Nobody, until `[eponine] readers` names them. | `[eponine] readers` |
| Who sees a project with no `readers` list (docket q18) | Everyone who gets past `[auth]`, as before `readers` existed. | `Web.visible` |

### Open

None (all settled 2026-12-12).

Moved out of Minuit: **epic-level blocking in Folio** (keep M5 blocked on all of M4, or link at task level) is a change to Folio's beads data, not to the viewer. It belongs to Folio's own tracker.
