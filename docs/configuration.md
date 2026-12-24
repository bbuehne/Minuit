# Configuration reference

This page lists every setting Minuit reads: the settings in `config.toml`, then the environment variables. Other pages link here rather than repeat them.

## Where the file is

Minuit reads one TOML file:

- Windows: `%USERPROFILE%\.minuit\config.toml`
- macOS and Linux: `~/.minuit/config.toml` (untested)

To put it somewhere else, set `MINUIT_CONFIG` or `MINUIT_HOME` (see [Environment variables](#environment-variables)).

If the file is missing, Minuit still starts. It watches no projects and its overview says so. You don't have to edit the file by hand: in Claude Code, the companion mod's `/minuit register` adds the current repo to it (see `companion/minuit-companion/README.md`).

## Changes while Minuit runs

Minuit checks the file every 2 seconds. When the file changes:

- **Applied at once:** projects added, removed or changed, every per-project setting, `bd`, `[auth]` (or `[access]`), `[features]`, `[eponine]` and `[folio]`. Only the projects that changed restart their monitoring; the others carry on.
- **Applied at the next restart:** `port`, `host` and `proxy_port`. While Minuit listens where other computers can reach it, a change that would let them in without signing in is not applied (see [`allow_anonymous_on_network`](#allow_anonymous_on_network)).
- **A problem with one project leaves out only that project.** If its repo is missing, its drive is offline, its entry has a mistake or its name repeats an earlier one, Minuit watches the others and shows "Not watching `<name>`" with the reason on the overview and the Settings page. It looks again every minute, so a repo that comes back is watched without a restart or an edit. People who aren't in the project's [`readers`](#readers) don't see the message.
- **A mistake in the rest of the file changes nothing.** If the file no longer loads (a TOML error, a wrong `port` or `[auth]` setting), Minuit keeps watching what it already watched and shows the error on the overview until the file is fixed. The same happens if the file disappears for a moment while an editor saves it.
- **History is kept.** Removing a project keeps its history. Registering it again continues where it left off. History belongs to the beads project, not only to its `name`: if you point the same `name` at another repo or `remote`, the new project starts its own history. The old one is set aside, and comes back if you point the name back.

To see the settings Minuit is running with, open **Settings** in Minuit's menu (`/settings`). It shows which file Minuit reads and when it last loaded it, each setting's value with defaults marked, the bd it found and its version, and the environment variables. The page is read-only: settings change only in the file. That is deliberate. `bd` names the program Minuit runs, so a page that could change settings would let anyone who can open Minuit choose what runs on your computer.

## A complete example

```toml
port = 8765
# history_days = 365
# bd = "C:/path/to/bd.exe"

[[project]]
path = "C:/path/to/your-repo"
name = "Your repo"
group = "Platform team"
gate_label = "gate"
dismissed_label = "wontfix"
verified_label = "verified"
lane_prefixes = ["model:", "layer:"]
stale_minutes = 30

# A team that syncs beads through git: give the Dolt remote instead of a path.
[[project]]
remote = "git+https://github.com/your-org/your-repo.git"
name = "Team repo"
pull_seconds = 60

[auth]
provider = "cloudflare-access"
required = true
team_domain = "yourteam.cloudflareaccess.com"
audience = "the Access application's AUD tag"

[features]
pwa = true

[eponine]
url = "https://docket.example.com"
```

Only `path` or `remote` is required for each project. Everything else is optional.

## Top-level settings

### `port`

The port Minuit serves on.

- Default: `8765`
- Allowed: a whole number from 1 to 65535
- Takes effect at the next restart. `MINUIT_PORT` overrides it.

### `proxy_port`

A second port, for a proxy or tunnel on this computer. Minuit treats every request that arrives on it as coming from elsewhere, whatever the request says about itself, so [`[auth]`](#auth-sign-in-optional) decides what it needs.

- Default: not set. Minuit listens on `port` only.
- Allowed: a whole number from 1 to 65535, not the same as `port`
- Minuit listens on it at the same address as `port` ([`host`](#host)).
- Takes effect at the next restart. If another program already uses the port, [Minuit doesn't start](troubleshooting.md#starting-minuit) and says so.
- **Use it with any proxy or port forward other than Cloudflare Tunnel**, and point the proxy at this port instead of `port`. On `port`, Minuit has to work out from a request's headers whether it came through a proxy, and [some proxies give it nothing to go by](#what-a-proxy-must-do). With Cloudflare Tunnel it is an extra safeguard, not a need.

```toml
proxy_port = 8766
```

### `history_days`

How many days of change history Minuit keeps: what the feed, the People page and an issue's own history show. Minuit deletes older changes from its own database, for every project, also ones you no longer watch.

- Default: not set. Minuit keeps all history until you delete it.
- Allowed: a whole number from 30 to 36500
- Takes effect within about a minute, then once an hour. **It can't be undone:** taking the setting out again doesn't bring deleted changes back.
- Status changes (closed, reopened, blocked and so on) are kept, without who made them or why. [Insights](insights.md) needs them for cycle times and time spent blocked.
- It changes nothing in beads, and nothing about issues: Minuit reads those from bd.

You rarely need this for space: a few thousand changes take a few megabytes.

### `host`

The address Minuit listens on.

- Default: `"127.0.0.1"`, this computer only. Other computers can reach Minuit only through a tunnel or proxy you set up.
- Allowed: an IP address, such as `"0.0.0.0"` (every IPv4 address this computer has), `"::"` (every address), or one of this computer's addresses such as `"192.168.1.5"`; or a host name.
- Takes effect at the next restart.

Set it only to reach Minuit from other computers on your network without a tunnel. Then:

- A request counts as local only if it comes from this computer's own loopback address. Every other request is treated as remote, and `[auth]` decides what it needs: with the defaults, every one is refused.
- With `required = false` under `[auth]`, anyone on your network could read everything in Minuit without signing in. Minuit refuses that config unless you also set [`allow_anonymous_on_network = true`](#allow_anonymous_on_network).
- If the file has a problem when Minuit starts, Minuit listens on `127.0.0.1` until the file is fixed and Minuit restarts, so a mistake never leaves it open to the network.
- Windows may ask whether to let Python through the firewall the first time Minuit listens on the network.

Minuit serves plain HTTP. On a network you don't fully trust, use a tunnel or a proxy with HTTPS instead ([remote access](remote-access.md)).

### `bd`

The full path to the `bd` executable.

- Default: none. Minuit uses `MINUIT_BD` if it is set, then `bd` on your `PATH`. If `PATH` finds the npm wrapper, Minuit runs the real bd it would start instead: `bd.exe` beside `bd.cmd` on Windows, `bin/bd` beside `bin/bd.js` on macOS and Linux (where `PATH`'s `bd` is followed through links, as Homebrew and npm make).
- Set it only when Minuit can't find bd, or when you want a particular copy.

```toml
bd = "C:/path/to/bd.exe"
```

## `[[project]]`: one per repo

Each `[[project]]` table is one beads project. Give **either** `path` **or** `remote`, not both.

### `path`

A beads repo on this computer: the folder that contains `.beads`.

- A relative path is taken from the folder that holds `config.toml`.
- The repo's `.beads/metadata.json` must exist and name a `project_id`.
- Minuit reads both embedded projects (a local database) and shared-server projects (`dolt_mode` `server`), which it detects from that file. Minuit only reads; it never writes to the repo.

### `remote`

A team's beads, synced through git, for a repo you don't have checked out.

- The value is the Dolt remote, for example `git+https://github.com/your-org/your-repo.git`.
- Minuit keeps its own copy under `~/.minuit/mirrors` and pulls into it. It never writes to anyone's repo and never pushes.
- Don't put a password or token in the URL; Minuit refuses one. Let git's credential manager supply it. Over https Minuit refuses any user name too, since a token often stands in for one. Over SSH a user name alone is fine, as in `git+ssh://git@github.com/your-org/your-repo.git`. Remotes that need credentials, SSH ones included, are untested.
- See [Teams](teams.md) for team setups.

### `name`

What the project is called on every page.

- Default: the folder name for `path`, or the last part of the URL for `remote` (without `.git`).
- To rename a project, change `name`. Its history comes along, and its address in Minuit changes, so old links to it stop working.
- Names must be unique, ignoring case and punctuation, because each one also becomes the project's address in Minuit's URLs.

### `group`

A heading the overview sorts projects under, such as a team or a client.

- Default: none. Projects without a group are listed together.
- Must be non-empty text.

### `gate_label`

A bd label that marks gate tasks: checkpoints that wait on other work. The project page lists each gate with how many of its blockers are closed, and an issue's page shows the gates it feeds.

- Default: none. With no gate label, the Gates section isn't shown.

### `dismissed_label`

A bd label that marks closes as dismissed rather than resolved, for the project's [Insights page](insights.md): work that was dropped, not done. Minuit doesn't add or suggest a label; use this only if your project already marks such closes with one.

Minuit also counts these as dismissed without this setting, because bd records them itself: issues in a custom status of bd's done category (for example `wontfix`, added with `bd config set status.custom "wontfix:done"`), and issues closed with `bd supersede`. It never guesses from the words of a close reason.

- Default: none.
- Must be non-empty text.

### `verified_label`

A bd label that marks a closed issue as checked, not just closed: someone (a person or a review agent) looked at the work and confirmed it. Beads has no "verified" state of its own, and a close says only that the work was declared done.

With it set, Minuit shows a **verified** tag on each closed issue that carries the label: on the issue page, the board, search results and lists of issues. The overview card and project page say how many closes are verified ("185 of 231 issues closed, 120 verified"). The [connector](connector.md) reports it too.

Minuit doesn't add the label, doesn't ask agents to add it, and doesn't treat an issue without it differently in any other way. Use this only if your project already marks checked work with a label; for example, `bd label add <id> verified` after a review.

- Default: none. With no verified label, Minuit says nothing about verification.
- Must be non-empty text.

### `lane_prefixes`

Label prefixes that split the board into lanes. An issue goes in the lane of its first label that starts with one of these prefixes.

- Default: `[]`, no lanes.
- Must be a list of text.

```toml
lane_prefixes = ["model:", "layer:"]
```

With this, issues labelled `model:sonnet` and `model:opus` sit in separate lanes.

### `stale_minutes`

How long an issue can be in progress with no change before the project page lists it as quiet.

- Default: `30`
- Must be a positive whole number of minutes.

### `poll_seconds`

For shared Dolt server projects only: how often Minuit asks the server whether anything changed. Embedded projects are watched through their files and don't use it.

- Default: `5`
- Allowed: 1 to 3600 seconds

### `pull_seconds`

For `remote` projects only: how often Minuit pulls the team's latest beads into its copy.

- Default: `60`
- Allowed: 10 to 86400 seconds

### `publish_issues`

Send the project's issue list to your [Eponine](#eponine-what-waits-for-you-optional) server, so that a program such as Folio can show the title and state behind an issue id in a document.

```toml
[[project]]
path = "C:/path/to/your-repo"
publish_issues = true
```

- Default: `false`. Must be `true` or `false`.
- **What is sent:** the project's name and beads `project_id`, each issue's id, title and state, and the time bd last confirmed them. No descriptions, notes, comments, links or names of people. Titles can hold private things: they leave this computer, and Eponine's backups keep them.
- **When:** when something in the list changed, at most every 30 seconds, and once an hour otherwise.
- **Turning it off** (`false`, or removing the project or the `[eponine]` section) deletes the list from Eponine, but not from backups already made. Minuit tries again until Eponine confirms it, also after a restart, so keep the key file until Settings no longer lists the project as "being deleted".
- **Not for team mirrors:** a project with `remote` can't use it, and Minuit doesn't watch a project that has both.

To set it up:

1. Issue a key that can publish and delete lists and do nothing else. On the Eponine page's **keys** page, or on the server:

   ```
   uv run eponine key add <your name> --kind client --scopes lists:publish --label "Minuit issue lists"
   ```

2. Save the key, and nothing else, as `eponine-lists.key` in Minuit's folder (`%USERPROFILE%\.minuit` on Windows, `~/.minuit` elsewhere, or `MINUIT_HOME`). It is a different key from `eponine.key`, which only sees your queue.
3. Give Eponine's address in an [`[eponine]`](#eponine-what-waits-for-you-optional) section, and add `publish_issues = true` to each project you want. If you want issue lists only, also set [`waiting`](#waiting)` = false` there.
4. Open **Settings** on this computer. "Issue lists in Eponine" shows when each list was last sent, and any problem.

At most 5,000 issues and 1 MiB fit in a list. Above that Minuit leaves out the closed issues that changed longest ago and marks the list as partial.

If you change Eponine's `url`, Minuit doesn't contact the old address again, so a list left there stays until Eponine deletes it, 30 days after it was last sent. To delete it at once, turn `publish_issues` off before you change the address.

### `readers`

Who may see this project from another computer, by the email they signed in with. Use it when one Minuit serves several teams, so each person sees only their own team's projects.

```toml
[[project]]
path = "C:/path/to/team-a-repo"
readers = ["alice@example.com", "*@team-a.example.com"]
```

- A list of emails, or `"*@domain"` for everyone whose email is at that domain (not its subdomains). Case doesn't matter.
- Default: none, which means everyone who gets past [`[auth]`](#auth-sign-in-optional) sees the project.
- A request on this computer sees every project.
- A request from elsewhere sees a project only if its sign-in email is listed. Someone who isn't signed in (with `required = false`), or whose sign-in has no email, sees only projects without `readers`.
- A project someone may not see is missing from every page for them: the overview, the feed, search, settings, the live updates and the API answer as if it did not exist (404). If the config has a problem, anyone reading from elsewhere is told only that there is one, because the message can name another team's folder.
- Needs a sign-in that says who someone is: `provider = "cloudflare-access"` or `"jwt"` under `[auth]`. With `provider = "none"`, nobody from elsewhere is signed in, so a project with `readers` is seen only on this computer.
- Applies within a few seconds, like other project settings.

## `[auth]`: sign-in (optional)

This section decides what a request from another machine needs to get in: one that arrives through Cloudflare Tunnel or another proxy in front of Minuit. Requests made on this computer always get in without signing in.

Minuit has no login of its own. It trusts a sign-in done in front of it, such as Cloudflare Access or another sign-in service that passes a signed token, or none at all if you choose.

Without `[auth]` (or the older `[access]`), Minuit can only be used from this computer: requests from elsewhere are refused.

```toml
[auth]
provider = "cloudflare-access"
required = true
team_domain = "yourteam.cloudflareaccess.com"
audience = "the Access application's AUD tag"
```

Changes apply within a few seconds; you don't need to restart.

### `provider`

How someone proves who they are.

- `"none"`: no sign-in is checked.
- `"cloudflare-access"`: a valid Cloudflare Access token for your Access application. Needs `team_domain` and `audience`. Setting up the tunnel and Access is covered in [remote access](remote-access.md).
- `"jwt"`: a valid signed token (a JWT) from another sign-in service in front of Minuit, such as a reverse proxy with a single sign-on add-on. Needs `jwks_url`, `issuer` and `audience`; `header` and `algorithms` are optional. See [Another sign-in service](#another-sign-in-service-provider--jwt).
- Default: `"cloudflare-access"` if `team_domain` and `audience` are given, otherwise `"none"`.

### `required`

Whether a request from elsewhere must be signed in.

- `true` or `false`. Default: `true`.
- `true`: a request with no sign-in gets **403 Forbidden**. With `provider = "none"`, that means every request from elsewhere is refused.
- `false`: a request with no sign-in is let in anonymously. A valid sign-in still says who someone is. A sign-in that is present but invalid (expired, or for another application) is still refused, because that usually means a mistake or an attack.
- `provider = "none"` with `required = false` leaves Minuit **open**: anyone who can reach it through your tunnel or proxy can read everything in it, issue text included. Only do this behind something that already decides who gets through, such as a private network.
- Whenever `required = false`, every page shows a red banner saying so, with a link to the settings page, and Minuit's log has a warning at startup and whenever `[auth]` changes to it. Set `required = true` to remove them.

| `provider` | `required` | A request from elsewhere with no sign-in |
|---|---|---|
| `"none"` | `true` | Refused: Minuit works on this computer only (the default) |
| `"none"` | `false` | Let in: open |
| `"cloudflare-access"` | `true` | Refused |
| `"cloudflare-access"` | `false` | Let in anonymously |
| `"jwt"` | `true` | Refused |
| `"jwt"` | `false` | Let in anonymously |

### `allow_anonymous_on_network`

Says that you mean to let other computers on your network in without signing in.

- `true` or `false`. Default: `false`.
- Matters only when [`host`](#host) is an address other computers can reach and `required = false`. Minuit refuses that config without it, at startup and while running.

### `hostnames`

The host names people use to reach Minuit from elsewhere. A request from elsewhere under any other name gets 403.

- A list of host names or IP addresses, without a port, such as `["minuit.example.com"]`. Case doesn't matter.
- Default: none. Any host name is accepted.
- **Set it whenever `required = false`.** Without it, a web page you or someone on your network opens could point its own domain name at this computer (DNS rebinding) and read the projects that have no `readers` through that browser. With `required = true` such a page has no sign-in and is refused anyway.
- If your proxy replaces the host name, list the one it sends.
- Requests made on this computer aren't affected.

### `team_domain`

Your Cloudflare Zero Trust team domain, for example `yourteam.cloudflareaccess.com`. Required with `provider = "cloudflare-access"`.

### `audience`

Who the token is meant for: its `aud` claim. Required with `provider = "cloudflare-access"` or `"jwt"`. It is an identifier, not a secret.

- With Cloudflare Access: the Access application's AUD tag, from the Cloudflare dashboard.
- With `"jwt"`: the audience your sign-in service puts in its tokens for Minuit, often a client ID or Minuit's address.

### Another sign-in service (`provider = "jwt"`)

Use this when something other than Cloudflare Access signs people in in front of Minuit, and adds a signed token to each request it passes on. Minuit checks the token's signature against the service's public keys, and its issuer, audience and expiry. Minuit learns who someone is from the token's `email` claim only. Someone whose token has no email is let in, but sees only projects without [`readers`](#readers). A token whose `email_verified` claim is false is refused, because its email could be anyone's; a token without that claim is accepted.

```toml
[auth]
provider = "jwt"
jwks_url = "https://sso.example.com/.well-known/jwks.json"
issuer = "https://sso.example.com"
audience = "minuit"
# header = "Authorization"       # optional; the default reads "Authorization: Bearer <token>"
# algorithms = ["RS256", "ES256"] # optional
```

Cloudflare Access works the same way with its settings filled in: the header `Cf-Access-Jwt-Assertion`, keys from `https://<team_domain>/cdn-cgi/access/certs`, issuer `https://<team_domain>`, and RS256.

#### `jwks_url`

Where the service publishes its public keys, as a JSON Web Key Set. Required. Look for "JWKS" or `jwks_uri` in its documentation; services that support OpenID Connect list it at `/.well-known/openid-configuration`.

- Must start with `https://`. `http://` is allowed only for an address on this computer, such as `http://127.0.0.1:9000/keys`.
- Must not contain a user name or password.
- Minuit fetches the keys when the first request from elsewhere arrives, keeps them for up to an hour, and fetches again when a token names a key it hasn't seen.

#### `issuer`

The token's `iss` claim, exactly as the service writes it. Required.

#### `header`

The request header the service puts the token in. Default: `"Authorization"`, where only `Bearer <token>` counts. Any other header holds the token on its own. Check your service's documentation for the header it adds; some add the token only when told to.

#### `algorithms`

The signing algorithms Minuit accepts. Default: `["RS256", "ES256"]`. Allowed: `RS256`, `RS384`, `RS512`, `PS256`, `PS384`, `PS512`, `ES256`, `ES384`, `ES512`, `EdDSA`. Shared-secret algorithms (`HS256` and the like) and unsigned tokens are not accepted: the keys come from a public address, so only a private-key signature proves anything.

**Make sure only the sign-in service can reach Minuit.** The token proves who someone is only if it came through the service. With the default `host`, that holds when the service runs on this computer or reaches it through a tunnel.

### What a proxy must do

This applies to any proxy, tunnel or port forward in front of Minuit, whatever `provider` is, `"none"` included.

**Point it at [`proxy_port`](#proxy_port).** Every request there counts as coming from elsewhere, so nothing else depends on how the proxy is set up.

If you point it at `port` instead, the proxy **must add a forwarding header to every request**: `Forwarded`, `Via`, `X-Forwarded-For` (or any other `X-Forwarded-…`), `X-Real-IP`, `X-Client-IP`, `X-Original-Host` or `True-Client-IP`. Cloudflare's own headers count too, so Cloudflare Tunnel needs nothing more. For nginx:

```nginx
proxy_set_header X-Forwarded-For $remote_addr;
```

Passing on the visitor's host name isn't enough, because the visitor chooses it. Without a forwarding header, a visitor who sends `Host: 127.0.0.1` looks the same as you on this computer, and **Minuit lets them in without signing in**.

A plain port forward, such as `netsh interface portproxy`, `ssh -R` or a router rule, can't add a header. Never point one at `port`; use `proxy_port`.

To check a proxy, ask through it for Minuit's page as a visitor pretending to be this computer. Run this on another computer, with your proxy's address:

```
curl -i -H "Host: 127.0.0.1" http://proxy.example.com/
```

Any answer that isn't Minuit's page is fine: **403 Forbidden** from Minuit, or an error from the proxy. If you see Minuit's page and `required` is `true`, the proxy lets everyone in: change it before you use it.

### `[access]`: the older form

Before `[auth]`, Cloudflare Access was set up with an `[access]` section. It still works and means `provider = "cloudflare-access"` with `required = true`:

```toml
[access]
team_domain = "yourteam.cloudflareaccess.com"
audience = "the Access application's AUD tag"
```

You can add `[auth]` with `required = false` next to it. Give `team_domain` and `audience` in one of the two sections, not both.

## `[features]`: optional parts (optional)

Each setting here turns on an optional part of Minuit. All are off unless you set them. A name Minuit doesn't know is refused, so a typo shows on the overview instead of being ignored.

### `pwa`

Whether Minuit can be installed as an app (a PWA) and shows the last state it saw when your computer can't be reached.

- `true` or `false`. Default: `false`.
- **On:** pages link the app manifest, so browsers offer **Install app** or **Add to Home screen**, and a service worker keeps copies of the pages each device opens, for when the computer is asleep or off.
- **Off:** no manifest and nothing kept on devices. A device that installed Minuit while it was on removes its service worker and its copies the next time it opens Minuit.
- An open page still shows the **PC offline since …** banner when it loses Minuit, either way.
- It is mostly useful with [remote access](remote-access.md), for a phone. What the copies contain is in [privacy and security](privacy-and-security.md#data-kept-on-your-devices).

## `[eponine]`: what waits for you (optional)

[Eponine](https://github.com/bbuehne/eponine) is a server that keeps the questions and tasks your Claude Code sessions queue for you with CC-Docket. With this section, each project's card shows how many wait for you and the most urgent one's title, and the project's page shows them in full. Minuit only reads the queue; you answer in Eponine. The same section gives the address for [`publish_issues`](#publish_issues), which is off unless a project turns it on. Without this section, Minuit contacts Eponine only to delete issue lists it sent before.

```toml
[eponine]
url = "https://docket.example.com"
readers = ["you@example.com"]   # optional: see the items when signed in from elsewhere
# machine = "MY-PC"             # optional
```

To set it up:

1. Issue a key that may only see. On the Eponine page's **keys** page, or on the server:

   ```
   uv run eponine key add <your name> --kind client --scopes see --label Minuit
   ```

2. Save the key, and nothing else, as `eponine.key` in Minuit's folder (`%USERPROFILE%\.minuit` on Windows, `~/.minuit` elsewhere, or `MINUIT_HOME`). Don't put it in `config.toml`: Minuit refuses settings it doesn't know there.
3. Add the section above. The **Settings** page shows whether Minuit is connected, and if not, why.

What is counted: open questions and tasks, in sessions that are still running, that you haven't set aside or already answered. This is the count Eponine's own badge shows. A project's items are the ones from sessions on this computer whose project folder is the repo Minuit watches; a git worktree counts as its main repo. Team mirrors (`remote`) and projects other people share with you in Eponine show nothing.

### `url`

Eponine's address. Required. It must start with `https://`; `http://` is accepted only for this computer, such as `http://127.0.0.1:7390`, because the key travels with each request. If a sign-in page stands in front of Eponine, its `/v1` addresses must be let through without it, as CC-Docket needs too.

### Eponine: `readers`

Who sees the waiting items when they open Minuit from another device: a list of sign-in emails or `*@domain`, as in a project's [`readers`](#readers).

- **Default: nobody, only this computer.** This is the opposite of a project's `readers`. The items are your own questions, and someone who may see a project's issues may not be meant to see them.
- People listed still see only the items of projects they may see.

### `machine`

This computer's name in Eponine, if Minuit gets it wrong. Default: the system's own name, as CC-Docket sends it. The Settings page says so when Eponine has running sessions but none on this computer.

### `waiting`

Whether to read what waits for you. Set it to `false` to use the section only for [`publish_issues`](#publish_issues); Minuit then needs no `eponine.key`.

- Default: `true`. Must be `true` or `false`.

## `[folio]`: open a file in Folio (optional)

[Folio](https://github.com/bbuehne/Folio) is a document reader and editor. With this section, an issue's page shows **Open in Folio** beside **Copy path** for each project file the issue names. It needs Folio 0.13 or newer. Without the section there is no button, and Minuit never runs Folio.

**Only turn this on if you are the only person who uses this computer.** Another Windows user signed in to it can open Minuit's local page too, and could make Folio ask you to open a file.

```toml
proxy_port = 8766               # at the top of the file, before any [section]

[folio]
ask_to_open = true
```

To set it up:

1. Set [`proxy_port`](#proxy_port) and restart Minuit. The button is not shown without it.
2. **If you use a tunnel or proxy, point it at `proxy_port`.** This keeps visitors from elsewhere from passing for you. Minuit can't check that your tunnel does this.
3. In Folio, turn on **Settings > Connections > Programs may ask to open files**.
4. Add the section above. Minuit's **Settings** page says whether anything is missing.

What happens when you click:

- The first time for a folder, Folio asks in its own window: **No**, **Open only this file** or **Allow for this folder**. It doesn't come to the front, so look at its taskbar button.
- Minuit says **Asked Folio**. That is all it knows: Folio doesn't tell it whether the file opened, or why not.
- Folio must be running. Minuit never starts it.

The button is only on pages opened on this computer, and team mirrors don't have it. What protects it is in [privacy and security](privacy-and-security.md#open-in-folio).

### `ask_to_open`

Whether to show the button. `true` or `false`. Default: `false`.

### `program`

The full path of the `folio` program, if Minuit doesn't find it. Default: `folio` on `PATH`, then the place Folio installs itself.

## Environment variables

| Variable | What it does | Default |
|---|---|---|
| `MINUIT_HOME` | The folder for Minuit's own files: `config.toml`, its history database `minuit.db`, its log `minuit.log`, `heartbeats`, `roadmaps`, and `mirrors`. | `%USERPROFILE%\.minuit` (`~/.minuit`) |
| `MINUIT_CONFIG` | The config file, if it isn't `config.toml` in `MINUIT_HOME`. | `MINUIT_HOME\config.toml` |
| `MINUIT_PORT` | The port, overriding `port`: a number from 1 to 65535. With anything else Minuit stops at once and says so. | the `port` setting |
| `MINUIT_BD` | The bd executable, used when the `bd` setting isn't set. | `bd` on `PATH` |
| `MINUIT_BD_METRICS` | Set to `1` to let the bd commands Minuit runs send bd's usage metrics. By default they send none, because Minuit's polling isn't anyone's usage. Your own bd use is not affected either way. | off |

Set them before starting Minuit, for example in PowerShell:

```powershell
$env:MINUIT_PORT = "9000"; uv run minuit
```

or in a POSIX shell:

```sh
MINUIT_PORT=9000 uv run minuit
```
