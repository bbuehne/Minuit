# Changelog

All notable changes to Minuit are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## 0.2.0 — 2026-12-26

There is nothing you must do when you update. The new optional parts stay off until you turn them on.

### New

- **Copy path.** An issue's page lists the project's files its text names, each with a button that copies the file's full path, to paste into a program such as an editor. Only on the computer Minuit runs on; not for team mirrors, which have no files.
- The issue page shows bd fields it left out: design, acceptance criteria, due date, deferred until, estimate, external reference and specification. Search looks in design and acceptance criteria too, and the connector returns them all.
- **Open in Folio** (optional, off by default). With `ask_to_open = true` under `[folio]`, an issue's page can ask the Folio running on your computer to open a project file the issue names. Folio asks you first. It needs Folio 0.13 or newer and `proxy_port`, works only on pages opened on the computer Minuit runs on, and is meant for a computer with one user.
- **Issue lists in Eponine** (optional, off by default). With `publish_issues = true` on a project, Minuit sends its issues' ids, titles and states to your Eponine server, so a program such as Folio can show what an issue id in a document means. Nothing else about an issue is sent, and team mirrors never are. Turning it off deletes the list there. It uses a key of its own, and `waiting = false` under `[eponine]` leaves the queue unread if you want only this.

### Changed

- A project's folder no longer reaches a reader on another device: it is left out of the Settings page, the JSON API, the live updates and error messages, and the overview's name filter doesn't match it there. For a project Minuit can't watch, that reader sees that there is a problem, not what it is. For a project registered from a linked git worktree, the main checkout's folder is left out too.
- Times on the issue page (side panel and comments), on reopened issues and in the "Stale" and "Checking for changes" banners read like those in the feed: "5 min ago", "yesterday 14:05" or "Thu 10 Dec 14:05", in the PC's time zone, with the exact time on hover. They were raw timestamps.
- When a port is taken, Minuit says which port and which setting (`port`, `proxy_port` or `MINUIT_PORT`) in one line, on the console and in `minuit.log`, instead of a Python error. It now checks before opening its own files, and stops with exit code 1 (it was 3 without `proxy_port`).

### Fixed

- A renamed project keeps its history. Before, giving a project another `name` started an empty one, with the old changes still stored but out of sight.
- A short break in the connection to Eponine, such as a restart of its server, no longer shows as "can't reach": Minuit connects again at once and says so only if that fails. The wait between tries also no longer grows from one break to the next.

## 0.1.0 — 2026-12-23

The first version. Minuit is a read-only, near-real-time web app and PWA that watches one or more beads (`bd`) issue trackers on your computer and shows what agents and people are doing in them.

### Overview

- See every watched project on one page, as a card each: the share of issues closed, open work split into in progress, ready, blocked, deferred and not yet ready, milestone progress, and closes per day over the last 14 days (with a table view of the chart).
- Find a project by name or folder, and narrow the list to projects that need attention, have work in progress, or are not updating. Filters are kept in the URL.
- Put projects into optional groups; the overview then shows a section per group with its own counts, and a Group filter.
- Read recent changes across all projects beside the list.
- Cards fit a phone screen.

- See what waits for you (optional): with an `[eponine]` section, each card shows how many of your sessions' questions and tasks wait for you in Eponine and the most urgent one's title, and the project page shows them in full. Minuit only reads them. From another device only the people you name see them.

### Project page and board

- Open a project's own page for its counts (open, ready, blocked, in progress, deferred, closed, all as bd reports them), its epics with progress and what blocks them, and its recent changes.
- Spot trouble in the attention strip: work in progress that is blocked, work in progress with no update for a while (30 minutes by default), and issues reopened in the last day.
- Track gates (optional): give a label, and each gate shows how many of its blockers are closed.
- Use the board's columns (Ready, In progress, Blocked, Deferred, recently Closed), with optional lanes by label prefix such as `model:`.
- See how a project grows and how work gets done on its **Insights** page: opened vs resolved and dismissed over time, throughput, cycle and lead time, backlog age, mix by type, how much each epic grew after work began, reopens, time spent blocked, and a forecast range per open epic. By day for young projects or short ranges, by week otherwise. Dismissed counts only what bd records (a custom done status, `bd supersede`) or an opt-in `dismissed_label`.
- A project's own done statuses (for example `wontfix`, added with `bd config set status.custom "wontfix:done"`) count as closed everywhere, as bd counts them: they don't show as open work or block other issues.

### Issue page

- Read an issue: description, notes, close reason, and its dependencies in both directions with their status.
- Read the issue's bd comments, where agents record checkpoints.
- Follow the issue's own history: its slice of the feed, including heartbeats from the companion mod.
- Open bd's raw JSON for the issue on demand.

### Explorer and graph

- Pick an issue and see everything upstream that must close first (including blocking through parent epics) and everything downstream it feeds.
- See which dependents become ready when this issue closes, and which still wait on others ("1 of N remaining").
- See the critical path: the longest open chain behind the issue, highlighted.
- On a PC the explorer is an interactive graph; on a phone it shows the same chains as indented lists.
- Chains of thousands of issues open.
- Epics and gates collapse to one node by default to keep the graph readable.

### Feed

- Follow claims, status changes, closes with their reasons, new notes, new issues and new dependencies as they happen, newest first by when they happened, so a change Minuit finds late (after a restart, say) still sits in its place.
- Changes read as short sentences, grouped by issue and by day, with relative times today and clock times before that. Each block is kept short; click or tap it to open the rest.
- Filter by project, epic, label, actor and status.
- Filtering by actor reaches the whole history. The feed says when it shows only the newest changes, or when a filter looked only at those.
- Moving an issue from one done status to another reads as "Closed as wont fix" and doesn't count as a second close on Insights.
- `/api/projects/<slug>/events?after=<id>` returns the oldest changes first, so a client can read on without missing any.
- See who made each status change, where bd records it. Works with bd 1.2 and with bd 1.3 and newer, which records it in a different place; only a team mirror on bd 1.3 or newer gets no names, because beads no longer sends them.

### Search

- Search titles, descriptions and notes, and filter by status, type, priority, label, assignee or actor, epic, and ready or blocked.
- Bookmark a search: its filters live in the URL.
- A search across several projects shows the first 25 matches in each, with a link to see up to 200 in one project. This keeps the page small on a phone.

### Live updates

- Pages update by themselves: a bd change shows up in an open browser within a few seconds (about 2 seconds for a local project).
- When bd fails or times out, Minuit keeps showing the last good state, marks it stale with the error, and retries. The same goes for any other error, such as a locked history database or a file in use: it shows on the page and is retried, one project's trouble doesn't stop the others or Minuit's start, and no change is lost or shown twice.
- One line Minuit can't use in bd's log, or in the companion mod's heartbeat file, is left out.
- If Minuit's own history database is damaged, Minuit sets it aside, starts a new one and says so on the overview.
- Minuit warns when the installed bd version differs from the one it was tested against.
- Each card and project page says when the project was last checked. If a project's checks stop for any reason, it is marked "not updating" within about ten minutes.

### Accessibility

- Use Minuit with a keyboard: skip to the content, open any change with its "Show all" button, and keep your place (focus, opened sections, sideways scroll) when the page updates itself.
- With a screen reader, hear new warnings, the PC going offline and coming back, and how many results a search or filter found, each once. Checked with automated rules, not yet with a real screen reader.
- Text and its background meet WCAG 2.2 AA contrast in light and dark, and pages fit a 320 px wide screen.

### PWA and remote access

- Install Minuit as an app from the browser, and keep it on a phone's home screen (optional: `pwa = true` under `[features]`; off by default).
- When the computer running Minuit is asleep or off, the installed app shows the last state it saw with a "PC offline since" banner, and reconnects by itself.
- Reach Minuit from a phone through Cloudflare Tunnel and Cloudflare Access (optional). Minuit checks the Access token on every remote request; with no sign-in configured it refuses all remote requests.
- Choose what a remote request needs in `[auth]`: a sign-in `provider` (`none` or `cloudflare-access`) and whether it is `required`. Turning `required` off lets requests without a sign-in in; Minuit has no login of its own. The older `[access]` section still works.
- Show each project only to the people listed in its `readers` (emails or `*@domain`), when Minuit is reached from another device.
- Use a sign-in service other than Cloudflare Access with `provider = "jwt"`: any service that adds a signed token to each request, checked against its published public keys.
- Listen on another address with `host`, to reach Minuit from your own network. Requests from other computers then need a sign-in unless you set both `required = false` and `allow_anonymous_on_network = true`.
- A request that carries a proxy's header (`X-Forwarded-For`, `Forwarded`, `Via` and similar) counts as from elsewhere, even when the proxy names this computer as the `Host`.
- `proxy_port` opens a second port where every request counts as from elsewhere. Use it with any proxy or port forward other than Cloudflare Tunnel: one that adds no forwarding header would otherwise let in a visitor who claims to be this computer. See [what a proxy must do](docs/configuration.md#what-a-proxy-must-do).
- `[auth]` `hostnames` limits the host names Minuit answers to from elsewhere. Set it if you use `required = false`: otherwise a web page could reach Minuit under a name of its own.
- Someone limited by `readers` doesn't see another project's folder or readers in Settings, or an error naming them, even when that project failed to start.
- Live updates to another device stop when the sign-in runs out, and a signing key your service withdraws stops working within an hour.
- With `provider = "jwt"`, only the token's `email` says who someone is; its `sub` doesn't count.
- Only the first 200 characters of a search are used, so a very long one can't hold Minuit up.
- A repo whose `project_id` isn't a plain id is refused, so it can't make Minuit read or remove a file elsewhere.
- When a sign-in is not required, every page shows a red banner saying so and the log warns at startup and when `[auth]` changes.
- Start Minuit at login on Windows with `scripts/install-startup.ps1`. It runs without a window and restarts Minuit if it stops; stopping the task stops Minuit.
- Start Minuit at login on macOS (a launchd agent) or Linux (a systemd user unit) with `scripts/install-startup.sh` (untested on a real computer).
- Find bd on macOS and Linux, including through the npm package's link and Homebrew's.
- After an update, browsers pick up new styles and scripts without a manual cache clear.
- Every response tells the browser to run only Minuit's own scripts and never to show Minuit inside another site's page.
- With `provider = "jwt"`, a token that says its email is not verified is refused.

### Teams: shared Dolt server and git mirrors

- Watch a project whose issues live on a shared Dolt server (`bd init --server`). Minuit reads the server through bd and shows teammates' changes within a few seconds.
- See who made each status change on a shared server, taken from the server's own event log.
- Get a warning on the project card when a folder's bd has quietly started a private server instead of using the team's.
- See who is on what across all projects on the People page: each person's work in progress by project, stalled issues marked, what they closed in the last 7 days and when they were last seen, with a page per person. The list shows each person's first few issues and counts the rest, so it stays short on large projects. Subagents named by the companion mod are grouped by agent type.
- Watch a team that syncs beads through git by giving Minuit the team's Dolt remote. Minuit keeps its own copy and pulls it on a timer (every 60 seconds by default).
- Point a project's name at another remote or repo and it starts fresh, with its own copy and history; the old history is set aside and comes back if you point it back.

### Connector for Claude

- Ask any Claude Code session about your projects ("how is M4 going, anything stuck?") through Minuit's read-only connector at `/mcp`: projects, one project's state, search, one issue, recent changes, people and insights. Same data and readers rules as the pages; no tool can change anything.

### Companion Claude Code mod

- Manage Minuit's project list from inside a repo in Claude Code: `/minuit register`, `/minuit unregister` and `/minuit list`. Both local and shared-server repos can be registered, and a git worktree registers its main checkout.
- See agents' heartbeats in the feed and on the issue page: when an agent claims an issue, starts, runs tests (with the result), every few tool calls, closes the issue, and stops.
- The mod writes heartbeats where Minuit reads them, following `MINUIT_HOME` when it is set.
- Give each subagent its own bd actor name, so the feed shows which agent did what (optional, off by default).
- The mod finds bd in more command lines: continued lines, lines with comments, and after words such as `if`, `do`, `time` and `sudo`.
- Show which issues the conversation and its subagents are on in Claude Code's status line (optional, off by default). When Minuit watches the project, the line also shows the current milestone's progress and how many issues are in progress, quiet or blocked, read from Minuit's new `/api/status`.
- A suggested checkpoint rule for subagent briefs, so agents leave short bd comments at key points.

### Configuration

- Configure Minuit in one file, `config.toml`. Every setting and environment variable is listed in [docs/configuration.md](docs/configuration.md).
- Add, change or remove projects while Minuit runs: it rereads the file within a few seconds. Only `port`, `host` and `proxy_port` need a restart.
- Minuit keeps a log file, `minuit.log`, in its own folder, so what went wrong can be read when it runs without a window. It trims itself.
- Limit how long change history is kept with `history_days` (optional). By default Minuit keeps all of it.
- A port, `MINUIT_PORT` or `stale_minutes` that isn't a number is refused with a message naming the setting.
- Minuit's own `dolt` commands (for team mirrors) don't record Dolt usage metrics.
- **Feature tour**, only when you ask: the companion mod's `/minuit tour`, and a Feature tour page linked from Settings, list the optional features a project uses, the ones that might help with what Minuit saw that suggests them, and the rest. Worked out from what Minuit already holds; nothing new is tracked.
- **Roadmap record**, only if you ask for one: the companion mod's `/minuit roadmap` has Claude collect a project's stated milestones (and inferred ones only if you ask, each marked) into a record in Minuit's folder. The project card shows them next to the epics, with each linked epic's real progress and a warning where the record and beads disagree. See the [companion mod](companion/minuit-companion/README.md).
- A team mirror's feed names who changed a status or priority, as a shared server's does, when `dolt` is installed.
- A team mirror pointed at a repo with no beads data, or one git can't sign in to, says so at once. Minuit never opens a git sign-in window.
- A project registered twice (a checkout and a mirror) says so on its page (naming the other entry only if both have the same `readers`), and both registrations keep every agent update when the heartbeat file rotates.
- Tell "closed" from "closed and checked" with an optional [`verified_label`](docs/configuration.md#verified_label): closed issues carrying it get a **verified** tag, and project cards count them. Off by default; Minuit never adds the label.
- If one project can't be watched (its repo is missing or offline, or its entry has a mistake), Minuit leaves out only that project, says why on the overview and Settings pages, and looks again every minute. `/healthz` lists these under `not_watched`, and the companion mod's `/minuit register` and `/minuit list` show them.
- Minuit's pages open at once when it starts. Each project shows the data saved last time, marked "checking for changes", until bd has answered.
- If a page can't get an update, it tries again by itself, and a slow answer never replaces a newer one.
- When bd takes too long, Minuit also stops the programs bd started, such as a git sign-in that hangs.
- If the file itself has a mistake of any kind (even one saved in the wrong encoding), Minuit keeps watching the projects it already has and shows the error on the overview.
- See the settings Minuit is running with on its **Settings** page: the file it reads and when it loaded it, every setting with defaults marked, the bd it found, and the environment variables. The page is read-only; settings change in the file.

### Privacy and safety

- Minuit never writes to your beads: every bd call it makes is read-only. The one exception is the git mirror copies Minuit makes in its own folder, which it updates by pulling; it never pushes.
- Minuit listens on 127.0.0.1 only, unless you set `host`. Nothing from outside gets in without a tunnel, proxy or address you set up.
- Text written by agents (titles, descriptions, notes, close reasons) is escaped, so it cannot run scripts in the page.
- Heartbeats never contain commands or full paths, only file names.
- A mirror remote with a password or token in its URL is refused (over https, any user name too); credentials belong in git's credential manager. An SSH user name alone, as in `git+ssh://git@host/...`, is accepted.

### Defaults worth knowing

- Python 3.11 or newer.
- The companion mod's per-subagent actor names are off until you turn them on.
- The installable app (PWA) is off until you set `pwa = true` under `[features]`. Turning it off later removes the app's offline copies from each device the next time it opens Minuit.
- bd's usage metrics are turned off for the bd commands Minuit runs (set `MINUIT_BD_METRICS=1` to leave them on). Your own bd use is not affected.

### Known limitations

- Minuit has been used on Windows only. Its automated tests also run on macOS and Linux, but running it there, and run-at-login there, have not been tried on a real computer.
- Mirrors of private git remotes that need credentials are untested, as are Dolt servers on another machine.
- The issue page's side panel and comments show raw timestamps rather than friendly times, in mixed formats.
- On Windows, `dolt sql-server` (dolt 2.1.10) pauses about 22 seconds on a cold start, so a shared-server project can take that long to appear after the server starts.
- The feed can name an actor only where bd records one. Changes found by comparing snapshots (notes, new dependencies and similar) carry no actor.

### If you installed Minuit before 0.1.0

- **If you reach Minuit through a proxy or port forward other than Cloudflare Tunnel, check it.** Versions before 2026-12-22 could let its visitors in without signing in, and the documentation wrongly said that passing on the host name was enough. Update, then set [`proxy_port`](docs/configuration.md#what-a-proxy-must-do).
- Team mirrors made by an earlier version are fetched again once and start a new history. You can delete their old folders under `mirrors`.
