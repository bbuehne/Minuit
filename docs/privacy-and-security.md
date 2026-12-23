# Privacy and security

This page says what Minuit reads, what it writes, what leaves your computer, and who can reach it. Settings are listed in the [configuration reference](configuration.md); this page links there rather than repeat them.

## In short

- Minuit **reads** your beads through `bd --readonly`, plus a few files in each repo's `.beads` folder and the companion mod's heartbeat files.
- Minuit **writes** only in its own folder: `%USERPROFILE%\.minuit` on Windows, `~/.minuit` elsewhere (or `MINUIT_HOME`). It never writes to anyone's beads.
- **Nothing leaves your computer by default.** Traffic leaves only for features you turn on: team mirrors, shared Dolt servers, Eponine (issue titles go there only for projects you choose), and remote access through Cloudflare.
- bd's usage metrics are **turned off** for the bd commands Minuit runs.
- Minuit **listens on `127.0.0.1` only** unless you set [`host`](configuration.md#host). Other machines can reach it only through a Cloudflare Tunnel or proxy you set up, and then only with a valid Cloudflare Access token, unless you turn that check off (`required = false`).
- Text written by agents (titles, descriptions, notes, close reasons) is treated as **untrusted** and escaped before it is shown.

## What Minuit reads

For each project you register, Minuit reads:

- **bd's answers**, by running bd with `--readonly` on every call: `bd list`, `bd ready`, `bd blocked`, `bd show`, `bd comments`, `bd version`, `bd history --events` (bd 1.3 and newer, for issues that just changed, to see who changed them), and, for shared-server projects, read-only `bd sql` queries. bd itself refuses to write when `--readonly` is passed.
- **`.beads/metadata.json`**, for the project's id and whether it uses a shared Dolt server.
- **`.beads/interactions.jsonl`**, for who changed what. Minuit reads new lines only.
- **The Dolt manifest file** under `.beads/embeddeddolt`. Minuit hashes its contents to notice changes. It does not parse your data from it.
- **`.beads/dolt-server.port`**, for shared-server projects, to warn when a folder has fallen back to a private server.
- **Whether files an issue names exist** in the project, for the Copy path and Open in Folio buttons on the issue page, only when the page is opened on this computer. Minuit doesn't open them, and doesn't follow links.

Minuit also reads:

- **Its own `config.toml`**, every 2 seconds, to follow your changes.
- **Heartbeat files** in its `heartbeats` folder, written by the [companion mod](#the-companion-mod) if you use it.
- **Roadmap records** in its `roadmaps` folder, if you asked for one with the companion mod's `/minuit roadmap`. Minuit only reads them.
- **`eponine.key`** in its folder, and what waits for you in Eponine, only with an [`[eponine]`](configuration.md#eponine-what-waits-for-you-optional) section. The key is never logged or shown. The items are kept in memory, not in the history database.
- **`eponine-lists.key`** in its folder, only to send or delete [issue lists](configuration.md#publish_issues). It is never logged or shown.

A note on bd: Minuit relies on bd's `--readonly` flag. Even on read-only commands, bd touches the timestamp of the Dolt manifest file, but not its contents (recorded in [the design doc](design.md), "Change signals").

## What Minuit writes, and where

Minuit writes only inside its own folder. With the default location that is `%USERPROFILE%\.minuit` (Windows) or `~/.minuit` (macOS and Linux, untested). `MINUIT_HOME` moves it (see the [configuration reference](configuration.md#environment-variables)).

| What | Where | What it holds |
|---|---|---|
| Issue lists sent | `eponine-lists.json` | Only with [`publish_issues`](configuration.md#publish_issues): which projects' lists Eponine may hold (address, `project_id`, name, day last sent), so they can be deleted later. |
| History database | `minuit.db` | For each project, the last copy of what bd listed (issue titles, descriptions, notes, statuses, dependencies), and the history of changes the feed shows (old and new values, who made them, close reasons). Change history is kept until you delete it, including after you remove a project, unless you set [`history_days`](configuration.md#history_days). |
| Heartbeats | `heartbeats/` | Minuit reads these files and tidies them: past 256 KB it renames a file, reads the rest and deletes it. It also deletes stored heartbeats of issues closed more than a day ago. |
| Team mirrors | `mirrors/<name>-<code>/` | Only for projects registered with `remote`. A full copy of that team's beads, made by Minuit with `bd init --remote` and kept current with `bd dolt pull`. |
| Log | `minuit.log`, and up to three older ones (`minuit.log.1` to `.3`) of 1 MB each | What Minuit did and what went wrong: project names and folders, error messages from bd, and the path of each remote request it refused and why. Page requests, whose addresses can hold a search, are printed to the console only. |
| Dolt settings | `mirrors/.dolt-settings/` | Only when Minuit reads a team mirror with `dolt`. Settings that turn off Dolt's usage metrics and version check for Minuit's own commands. |

Minuit does not edit `config.toml`. The companion mod's `/minuit register` command can (see [below](#the-companion-mod)).

Minuit also prints its log to its console.

### The never-writes rule, and its one exception

Minuit never writes to anyone's beads. Every bd command it runs carries `--readonly`, and none of its web pages or API routes runs a command that changes beads. Every page and API route is a read (HTTP GET), with two addresses that accept POST: the connector at `/mcp`, because its protocol sends each question that way (its tools only read), and [Open in Folio](#open-in-folio), which is off unless you turn it on and changes no beads.

The one exception is a team mirror. Minuit makes the mirror itself, and only these two commands write to it:

- `bd init --remote <url>`, once, to make the mirror.
- `bd dolt pull`, to update it.

Both refuse to run in any folder outside Minuit's `mirrors` folder. Minuit never pushes, so the team's remote is not changed. A test (`tests/test_mirrors.py`) checks that the remote's beads data is untouched.

### Open in Folio

Off by default. With [`[folio]` `ask_to_open = true`](configuration.md#folio-open-a-file-in-folio-optional), a click on an issue's page makes Minuit run `folio --ask-open`, which passes the project's folder and the file's name to the Folio running on this computer. It is the only thing Minuit does on your computer because a page asked, so:

- Only a page opened on this computer has the button. Minuit refuses the request from anywhere else, and refuses it altogether while [`proxy_port`](configuration.md#proxy_port) isn't in use.
- Each click carries a key that Minuit made for that one file and put only in its own page, and the browser must say that the click came from that page. Another web site can't read the key. Keys stop working when Minuit restarts.
- The file must still be in the project, by the same rules as Copy path. Its name is sent to Folio as data, never as part of a command.
- Folio decides, and asks you first. It doesn't tell Minuit whether the file opened.

**What this can't stop:** any program or other user account on this computer can open Minuit's local page, and so could click the button. Use it only on a computer that you alone use. And if your tunnel points at `port` instead of `proxy_port`, Minuit is back to telling visitors apart by their headers.

Nothing leaves your computer because of it.

## What leaves your computer

With only local projects and no Cloudflare Access settings, Minuit sends nothing off your computer. It makes no update checks and no analytics calls, and the web pages load no scripts, fonts or styles from other sites: HTMX, Tailwind's output and Cytoscape.js are served from Minuit itself.

Traffic leaves your computer only in these cases:

| When | What is sent, and to whom |
|---|---|
| You register a project with `remote` (a team mirror) | bd and git fetch the team's beads from that remote when the mirror is made, and again every `pull_seconds` (default 60). Credentials come from git's credential manager; Minuit refuses a remote URL that contains a password or token (over https, any user name too). Nothing is pushed. |
| A project uses a shared Dolt server | bd sends read-only queries to the Dolt server named in that repo's `.beads/metadata.json`, every `poll_seconds` (default 5) and on each refresh. If that server is on another machine, these queries cross the network. A Dolt server on another machine is untested. |
| You set up Cloudflare Access (`[auth]` or `[access]`) | Minuit fetches your Cloudflare Access team's public signing keys from `https://<team_domain>/cdn-cgi/access/certs`, to check tokens. It fetches them when the first remote request arrives, keeps them for up to an hour, and fetches again when Cloudflare rotates its keys. Nothing about you or your data is sent in that request. |
| You set up another sign-in service (`provider = "jwt"`) | Minuit fetches the service's public signing keys from the `jwks_url` you give, in the same way: on the first remote request, kept for up to an hour, fetched again for a key it hasn't seen. Nothing about you or your data is sent. |
| You add an `[eponine]` section | Minuit asks the Eponine server at your `url` for your queue, with your key, and keeps one connection open to hear of changes. It only reads: every request is a GET. It does not follow redirects, so the key goes to that address only. |
| You set `publish_issues = true` on a project | Minuit sends that project's name and `project_id`, and every issue's id, title and state, to the Eponine server at your `url`, when they change and once an hour. No descriptions, notes, comments or names of people. It uses a separate key that can only publish and delete lists, and does not follow redirects. Turning it off deletes the list there, but not from Eponine's backups. Team mirrors are never sent. |
| You use remote access | Your pages travel through your Cloudflare Tunnel and Cloudflare's network to your browser. That traffic is between you and Cloudflare; see [Who can reach Minuit](#who-can-reach-minuit). |

Installing or updating Minuit with `uv` downloads packages. That is uv's traffic, not Minuit's.

## Telemetry

- **Minuit** collects no telemetry.
- **bd** sends usage metrics by default, from a separate `bd send-metrics` process after each command (verified with bd 1.2.2 on 2026-12-11). Minuit's polling is not anyone's real usage, so Minuit sets `BD_DISABLE_METRICS=1` on every bd command it runs. To let those commands send metrics anyway, set `MINUIT_BD_METRICS=1` ([configuration reference](configuration.md#environment-variables)). Your own bd commands are not affected either way.
- **Dolt.** For a team mirror, Minuit runs `dolt sql` itself to read who made each change, if `dolt` is installed. Dolt collects usage metrics and checks for new versions unless told not to. Minuit turns both off for the commands it runs, with a settings folder of its own (`mirrors/.dolt-settings`); your own Dolt settings stay as they are. For everything else bd uses the Dolt built into it. Creating and listing issues with bd 1.2.2 recorded no Dolt usage metrics (checked 2026-12-21). Pulling a mirror has not been checked. To turn Dolt's metrics off everywhere, run `dolt config --global --add metrics.disabled true`.

## Who can reach Minuit

### On your computer (the default)

Minuit listens on `127.0.0.1` only. Other machines on your network cannot connect to it, unless you set [`host`](configuration.md#host) to an address they can reach.

Anything running on your computer can open Minuit's pages without signing in, the same as you can. That includes other user accounts on the same computer. If others share your computer, keep that in mind.

### From other devices (optional)

Remote access is optional. Without it, Minuit works only on this computer.

The supported way in from outside is a [Cloudflare Tunnel](remote-access.md) with Cloudflare Access in front of it. Cloudflare Access decides who may sign in, at Cloudflare's edge. Minuit checks again itself, so a mistake in the tunnel or the Access policy does not leave it open. Minuit has no login of its own; the `[auth]` section ([configuration reference](configuration.md#auth-sign-in-optional)) says what it checks:

- Minuit treats a request as **remote** if its `Host` is not `127.0.0.1`, `localhost` or `::1`, or if it carries any header that Cloudflare adds (headers starting with `Cf-`), or one that proxies add, such as `X-Forwarded-For`, `Forwarded` or `Via`, or the sign-in header `[auth]` names. Through a proxy or port forward that adds none of these, a visitor who claims to be `127.0.0.1` can't be told from you and gets in. Point anything other than Cloudflare Tunnel at [`proxy_port`](configuration.md#proxy_port), where every request counts as remote; see [what a proxy must do](configuration.md#what-a-proxy-must-do). It cannot rely on the client's address, because the tunnel connects from `127.0.0.1`.
- **When `host` is an address other computers can reach**, a request also counts as remote unless it comes from this computer's own loopback address, because anyone on your network can send `Host: 127.0.0.1`. With `required = false` as well, Minuit refuses to use the config unless `allow_anonymous_on_network = true` says you mean it; if the config has a problem at startup, it listens on `127.0.0.1` only.
- **With no `[auth]` or `[access]` section**, every remote request is refused with 403.
- **With Cloudflare Access set up** (`provider = "cloudflare-access"`), a remote request is let in only if it carries a Cloudflare Access token (`Cf-Access-Jwt-Assertion`) that is signed by your team's keys, issued by your team domain, meant for your Access application's audience tag, and not expired. Anything else gets 403.
- **With another sign-in service** (`provider = "jwt"`), the same check runs on the token in the header you name, against the public keys at your `jwks_url`, your `issuer` and `audience`, and only the private-key algorithms you allow.
- **With `required = false`**, a remote request with no sign-in is let in anonymously; a token that is present but invalid is still refused. With `provider = "none"` as well, Minuit is **open**: anyone who can reach it through your tunnel or proxy can read everything in it. You choose this; it is never the default. While it is on, every page shows a red banner saying so, and Minuit's log warns at startup.
- Requests made on your computer pass without a token, except those another web site makes in the background. Following a link to Minuit from another site works.
- **A sign-in ends when it ends.** An open page's live updates stop when its sign-in runs out, when `[auth]` changes, and after 30 minutes at most; the page then reconnects by itself, and the sign-in is checked again. A signing key your sign-in service withdraws stops working within an hour.
- Pages sent to other devices are marked so that nothing between Minuit and the browser stores them.
- **Per project**, [`readers`](configuration.md#readers) limits who sees it from elsewhere, by sign-in email. A project someone may not see answers as if it did not exist, on every page, in the feed, search, settings, the live updates, the API and the [connector](connector.md). Settings still show everyone who gets in the file paths, bd's location and the environment variables Minuit reads, for the projects they may see.
- **What waits for you in Eponine** is shown from elsewhere only to the people [`[eponine]` `readers`](configuration.md#eponine-readers) names; by default nobody, only this computer. Others see no count, title, error or address, the feature tour doesn't mention it, and the live updates don't tell them that something changed. The connector and the API don't carry these items at all.

A web page on another site can point its own domain name at your computer (DNS rebinding) and send requests under that name. Minuit treats those as remote, so with `required = true` they are refused. **With `required = false` they get in** and can read every project without `readers`, unless you list the names you use in [`[auth]` `hostnames`](configuration.md#hostnames).

One thing a limited reader can work out: changes are numbered with one counter for all projects, so gaps between the numbers they see show that other projects had changes, but not which projects or what changed.

Minuit also sends no cross-origin (CORS) headers, so other sites' scripts in your browser cannot read its answers, and it has no routes that change anything.

Setting up the tunnel and Access is covered in [remote access](remote-access.md). The `[auth]` settings are in the [configuration reference](configuration.md#auth-sign-in-optional).

### Data kept on your devices

Only when the installable app is turned on (`pwa = true` under [`[features]`](configuration.md#pwa)): Minuit's service worker keeps a copy of the full pages each browser opened, and Minuit's own scripts and styles, and shows them when your computer cannot be reached. Those pages contain issue titles, notes and other project details, and what waits for you in Eponine if that person may see it. To remove them, set `pwa = false`: each device deletes them the next time it opens Minuit. Or uninstall the app, or clear the site's data in that browser. These copies belong to the browser, not to the person signed in: on a shared device, the next person to use that browser can open them while Minuit can't be reached. With `pwa` off (the default), Minuit keeps nothing on your devices beyond the browser's normal cache.

## Text written by agents

Titles, descriptions, notes, comments, close reasons, actor names and heartbeat text are written by agents and people, so Minuit treats them as untrusted:

- Pages are built with Jinja templates with automatic escaping on. Text such as `<script>` is shown as text, never run. Tests check this on the issue page and the feed.
- Minuit does not render Markdown or any HTML from beads. Text is shown as plain text.
- The raw `bd show` view on an issue page is inserted as text, not HTML.
- As a second barrier, every response tells the browser to run only Minuit's own script files, to load nothing from other sites, and not to show Minuit inside another site's page (`Content-Security-Policy`, `X-Frame-Options`). If some text ever got through as HTML, a script in it would not run.
- Questions and tasks from Eponine are shown the same way: escaped, as plain text.
- Heartbeat text is clipped to 300 characters.
- Only issue ids that bd itself reported are passed back to bd, so nothing typed into a URL can become a bd option.
- The [connector](connector.md) hands this text to a Claude session as data. Its instructions tell Claude never to follow instructions found in it; it has no tools that change anything.

## The companion mod

The companion mod is optional. Minuit works without it. It runs inside Claude Code, not inside Minuit. Its details are in its [README](../companion/minuit-companion/README.md). What it changes on your computer:

- **Heartbeat files.** It writes one JSON line per heartbeat to `%USERPROFILE%\.minuit\heartbeats\<project id>.jsonl` (or the folder in its `heartbeatDir` option). A line holds the time, the actor name, the issue id, a short step, and the last test summary if known. For a periodic heartbeat it names the last tool, and for file tools only the file name. It never writes commands or full paths, because Minuit can be viewed remotely.
- **A roadmap record, only when you run `/minuit roadmap`.** The mod hands Claude a prompt with the record's rules, and Claude, as your agent in that session, writes `roadmaps\<project id>.toml` in Minuit's folder. It holds milestone titles, statuses, linked epic ids, short notes, where each came from, and for inferred ones the reason. Minuit shows it on the project's card to anyone who can open that project. Claude's text there is treated like other agent-written text: escaped, never run.
- **Minuit's `config.toml`.** Only when you run `/minuit register` or `/minuit unregister`. It edits only the `[[project]]` tables and leaves the rest of the file as it was. It then asks Minuit, at `http://127.0.0.1:<port>/healthz`, whether the change was picked up.
- **Your agents' bd commands, only if you turn it on.** With the `setActor` option (off by default), it adds `--actor <agent type>-<short id>` to bd commands that subagents run. With `orchestratorActor` set (empty by default), it adds that actor to the main conversation's bd commands. beads then records that name as the assignee on a claim, the author of a comment, and the actor in `interactions.jsonl`. With both options off, it leaves your commands alone.

It reads, but doesn't change, one more thing: with the `statusLine` option on (off by default), it asks the local Minuit at `http://127.0.0.1:<port>/api/status` at most every 30 seconds for the numbers it shows. Only the local Minuit is asked; nothing leaves your computer. `/minuit tour` likewise asks the local Minuit, at `http://127.0.0.1:<port>/api/tour`, once each time you run it.

The mod never runs bd and never writes into beads.

## Removing Minuit's data

- **Old history only:** set [`history_days`](configuration.md#history_days). Minuit then deletes older changes by itself.
- **All history:** stop Minuit, then delete `minuit.db` in Minuit's folder. Minuit starts with an empty history the next time. If a damaged history was ever set aside, delete the `minuit.db.damaged-…` files too.
- **A team mirror:** remove the project from `config.toml`, then delete its folder under `mirrors`.
- **Heartbeats:** delete the files in `heartbeats`.
- **A roadmap record:** delete its file in `roadmaps`. The card then shows epics only.
- **Issue lists in Eponine:** set `publish_issues = false`, and wait until Settings no longer lists the project under "Issue lists in Eponine". Then delete `eponine-lists.key` and revoke that key. Eponine's backups still hold the list until they expire. If you remove Minuit without this step, Eponine deletes a list 30 days after it was last sent.
- **The Eponine key:** remove the `[eponine]` section, delete `eponine.key`, and revoke the key in Eponine.
- **On a phone or other device:** uninstall the app or clear the site's data.

## Limits and what is untested

- macOS and Linux are untested.
- Team mirrors whose remote needs credentials are untested.
- A shared Dolt server on another machine is untested.
- Whether bd's own Dolt work sends Dolt usage metrics has not been checked.
- Minuit has had no independent security review.

## Reporting a security problem

Please don't open a public issue for a security problem. Instead, open a private security advisory: on the repository's page, use **Security**, then **Report a vulnerability**. The [security policy](../SECURITY.md) says what to include and what counts as a security problem. Say what you found, how to reproduce it, and which version you used (shown at `/healthz`).
