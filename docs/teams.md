# Teams

This page is for watching a team's beads: issues that several people, or several people's agents, work on together. It covers the two ways a team can share beads, how to register each in Minuit, and what Minuit shows.

**Team support is optional.** Without it, Minuit watches beads repos on your own computer, each registered by its `path`, and that is all most people need. Nothing on this page changes how those projects work.

Every setting named here is described in full in the [configuration reference](configuration.md). This page links there rather than repeat the definitions.

## Choosing a setup

Beads gives a team two ways to share issues. Minuit follows whichever one your team already uses. It doesn't set either up.

| Your team | What to register in Minuit | How fresh it is |
|---|---|---|
| Keeps its issues on one **shared Dolt server** (folders made with `bd init --server`) | Any folder on your computer that uses that server, by its [`path`](configuration.md#path) | Within a few seconds: Minuit asks the server every [`poll_seconds`](configuration.md#poll_seconds) (default 5) |
| **Syncs through git** (`bd dolt push` and `bd dolt pull`) | The team's Dolt remote, by its [`remote`](configuration.md#remote) URL. Minuit keeps its own copy and pulls into it | As fresh as the last push: Minuit pulls every [`pull_seconds`](configuration.md#pull_seconds) (default 60) |

To tell which one a folder uses, open its `.beads/metadata.json`. If it says `"dolt_mode": "server"`, the folder uses a shared Dolt server. If it says `"embedded"`, the beads live in the folder itself, and the team, if there is one, syncs through git.

A team that syncs through git can also just register your own checkout by `path`. That works, but it only shows what you have pulled. A `remote` mirror pulls by itself, so it shows teammates' pushes without you doing anything.

## A team on a shared Dolt server

### Register it

Register a folder that uses the shared server, the same way as any other repo:

```toml
[[project]]
path = "C:/path/to/your-repo"
name = "Team repo"
group = "Platform team"   # optional, see "Groups on the overview"
poll_seconds = 5          # optional
```

The companion mod's `/minuit register` also works from such a folder (see the [getting started guide](getting-started.md#3-register-a-repo)).

Minuit reads `.beads/metadata.json` and sees that the folder uses a server. You don't set anything to say so. The project's card on the overview shows a **shared server** label; hover over it to see the server's address and database.

### What Minuit does

- **It reads the server through bd, read-only.** Every bd command carries `--readonly`. Teammates' changes appear without any pull step, because everyone reads the same database.
- **It asks the server whether anything changed** every `poll_seconds`. A shared-server folder has no local file that changes when the data does, so asking is the only way to notice. Each check is one small read-only query to the server.
- **It credits changes to people.** The feed names who made each status change, claim, close and priority change, from the server's own record of changes. See [Who the feed credits](#who-the-feed-credits).
- **It doesn't start, stop or manage the server.** Whoever runs the server for the team does that. If the server is down, the card shows "not updating", keeps the last data it read, and Minuit tries again by itself, waiting up to 5 minutes between tries after many failures.

### The private-server warning

The card may show:

> Warning: this folder's bd is using its own Dolt server on port `<port>`, not the shared one on port `<port>`, so teammates' issues will not appear. Stop it with 'bd dolt stop' in that folder once the shared server is running.

**Why it happens.** If bd can't reach the shared server, for example because the server was down when someone ran `bd init` in that folder, bd quietly starts a private server for that folder instead. bd reports no error. The folder then sees none of the team's issues, and anything written in it never reaches the team.

**How Minuit notices.** The folder's `.beads/metadata.json` names the shared server's port. bd writes the port it is really using to `.beads/dolt-server.port`. When the two differ, Minuit shows the warning.

**How to fix it.**

1. Make sure the shared server is running.
2. In that folder, stop the private server:

   ```sh
   bd dolt stop
   ```

   The command is the same in PowerShell and POSIX shells.

Minuit never runs this command itself, because it never changes anyone's beads. The fix is also listed in [troubleshooting](troubleshooting.md#team-projects).

Minuit only compares ports. It doesn't yet warn when a folder's database is simply empty, so a folder pointed at the wrong database by some other route can go unnoticed.

## A team that syncs through git

### Register it

Give Minuit the team's Dolt remote instead of a path:

```toml
[[project]]
remote = "git+https://github.com/your-org/your-repo.git"
name = "Team repo"
group = "Platform team"   # optional
pull_seconds = 60         # optional
```

Give `path` or `remote` for a project, never both. If you leave out `name`, Minuit uses the last part of the URL without `.git` (here, `your-repo`).

To find the remote's URL, run this in a teammate's checkout, or in your own:

```sh
bd dolt remote list
```

`bd dolt remote list` lists the folder's Dolt remotes, one per line: the remote's name, then its URL, such as `origin   git+https://github.com/your-org/your-repo.git` (bd 1.2.2). Use the URL as `remote`.

If the team hasn't pushed its beads to that remote yet, someone runs `bd dolt push` there first. GitHub refuses the push if the commit would carry a private email address ("GH007: Your push would publish a private email address"): the pusher can set `GIT_AUTHOR_EMAIL` and `GIT_COMMITTER_EMAIL` to their GitHub noreply address for that command. A push also adds a branch named `__dolt_remote_info__` to the repo.

The companion mod's `/minuit register` doesn't add `remote` projects; edit `config.toml` for these.

### What Minuit does

- **It makes its own copy of the team's beads**, called a mirror, in a folder of its own:
  - Windows: `%USERPROFILE%\.minuit\mirrors\<name>-<code>`
  - macOS and Linux: `~/.minuit/mirrors/<name>-<code>` (untested)

  `<name>` is the project's name in lower case, with any character other than a letter, digit, `-` or `_` turned into `-`. `<code>` is 8 characters worked out from `remote`, so a project pointed at another remote gets a folder of its own and never shows the first team's issues. Minuit doesn't delete the old folder; you can, once no project uses that remote. `MINUIT_HOME` moves the whole folder (see the [configuration reference](configuration.md#environment-variables)).
- **Before the first setup, it checks the remote** with `git ls-remote`, which only reads: whether git can reach it and sign in, and whether it holds beads data. If not, the card says why straight away.
- **The first time, it fetches the whole team database** with `bd init --remote`. You don't need a git checkout of the repo; bd fetches only the beads. Until this first setup finishes, the card shows no issues. A large team's history can take a few minutes; Minuit allows 5.
- **Then it pulls every `pull_seconds`** with `bd dolt pull`, and shows what changed. A pull with nothing new still costs one refresh.
- **It names who made each status and priority change** if the `dolt` command is installed. See [Who the feed credits](#who-the-feed-credits).
- **The mirror carries the team's project id**, so it is the same project as the teammates' own checkouts, as far as beads is concerned.
- **If the remote can't be reached**, the card shows "not updating" with "cannot update the team mirror from `<remote>`: …", keeps the last data it pulled, and Minuit tries again by itself.
- **A first setup that fails cleans up after itself**: Minuit removes the half-made folder so the next try starts clean.

The card shows a **team mirror** label; hover over it to see the remote it pulls from.

### Credentials

A private remote needs a login. Minuit never asks for one and never stores one.

- **Let git's credential manager supply it.** Sign in once with git on this computer so the credential manager stores your login, for example by cloning the repo yourself. bd and git then use the stored login when Minuit pulls.
- **Don't put a password or token in the URL.** Minuit refuses a `remote` with a password (`name:secret@`) in it, and, over https, with anything before an `@`, since a token is often put there in place of a user name. It shows a configuration problem on the overview: "remote must not contain a user name or token; let git's credential manager supply them". An SSH URL with a user name alone, such as `git+ssh://git@github.com/your-org/your-repo.git`, is accepted: that name holds no secret, and the key stays with your SSH agent.
- **Minuit never waits for a password.** It runs bd and git with no input and with git's terminal prompt turned off. If a login is needed and none is stored, the pull fails at once with an error on the card, instead of hanging.

Tested 2026-12-12 with a private GitHub repo over https, the login stored by git (here through the GitHub CLI's credential helper): the first setup took about 6 seconds for 96 issues, timed pulls ran, and the feed could name who made each change. A missing login and a repo without beads data each give a clear message at once (see [A team mirror can't pull](troubleshooting.md#a-team-mirror-cant-pull)). Pulling a teammate's new change was tested against a local bare git repository, not again on GitHub.

### Renaming or removing a mirror

The mirror's folder is named after the project's `name`. If you change the name, Minuit makes a new mirror under the new name and fetches the team's history again. The old folder stays until you delete it.

To remove a mirror, take the project out of `config.toml`, then delete its folder under `mirrors`. Minuit keeps the project's change history either way (see [privacy and security](privacy-and-security.md#removing-minuits-data)).

## Groups on the overview

Groups are optional. They sort the overview's project cards under headings, such as one heading per team or per client. Without any groups, the overview lists all projects together.

Give a project a [`group`](configuration.md#group):

```toml
[[project]]
path = "C:/path/to/your-repo"
group = "Platform team"
```

When at least one project has a group:

- The overview shows a heading for each group, in name order, then **Other projects** for those without one.
- Each heading says how many projects it holds, how many issues are in progress, and how many projects need attention.
- The filter bar gets a **Group** choice, and the filter box also matches group names.

Groups work for any project, team or not. A shared-server folder and a mirror can sit in the same group.

## Who sees which project

When people reach your Minuit from their own devices (see [remote access](remote-access.md)), each project can list who may see it, by the email they signed in with:

```toml
[[project]]
remote = "git+https://github.com/your-org/team-a-repo.git"
group = "Team A"
readers = ["*@team-a.example.com", "alice@example.com"]
```

Someone from Team B then doesn't see Team A's project anywhere: not on the overview, in the feed, on the People page, in search, in settings or in the live updates. Projects without `readers` stay visible to everyone who can sign in. On the computer running Minuit, you see everything. Details are in the [configuration reference](configuration.md#readers).

## Who the feed credits

The feed shows what changed, and, where Minuit can tell, who changed it. Some changes carry a name and some don't.

| Change | Shared Dolt server | Team mirror |
|---|---|---|
| Status changes, claims, closes (with their reason), priority changes | Credited to the person or agent who made them, from the server's own record of changes | With bd 1.2: credited the same way, from the record of changes that comes with each pull, if [Dolt](https://github.com/dolthub/dolt) is installed. With bd 1.3 or newer: shown without a name (see below) |
| New issues, notes, comments, labels, dependencies, title and assignee changes | Shown without a name | Shown without a name |

How this works:

- **On a shared server**, beads keeps a table of changes on the server itself, with the actor for each. Minuit reads it after each change. When Minuit first starts watching a project, it only marks its place in that table; changes made before then aren't replayed into the feed.
- **Everything else** comes from comparing what bd listed before a change with what it lists after. That comparison can see what changed but not who changed it, so those entries carry no name. This is the same for projects on your own computer.
- **In a mirror with bd 1.3 or newer, there are no names.** From 1.3 on, beads keeps the record of who changed what only in the clone where the change was made, so a pull doesn't bring it. If your team wants names in the feed and uses a newer bd, choose the shared server.
- **In a mirror with bd 1.2**, the same record of changes comes with each pull, and Minuit reads it from its own copy with the `dolt` command. bd can't read it there, and `.beads/interactions.jsonl` is written only in the folder of the person who made the change. Without `dolt` on the PATH, a mirror's changes are shown without a name. As on a server, changes from before Minuit made the mirror aren't replayed. Reading the record makes `dolt` keep a few files of its own in the mirror's database folder, which is Minuit's own copy; Minuit never runs `dolt` in anyone's repo.
- **The name is whatever the writer's bd recorded**: their `--actor` or `BEADS_ACTOR`, otherwise their git user name or system user name. The [companion mod](../companion/minuit-companion/README.md) can give each Claude Code subagent its own name.
- **Heartbeats** from the companion mod are files on the computer where the agent runs. Minuit shows heartbeats only from agents on your own computer, not teammates'.

## Who is on what: the People page

**People** in the top menu lists everyone who worked on the projects you can see in the last 7 days, across all of them. It works for projects on your own computer too, not only team ones. For each person it shows:

- **In progress now**, grouped by project: the first five, stalled ones first, and how many more there are.
- **Stalled** issues, marked in red with the reason: blocked by an open prerequisite, or quiet (no update for longer than the project's `stale_minutes`, 30 minutes by default). These are the same rules as the project page's "Needs attention".
- **Closed in the last 7 days**: a count. The list is on the person's own page.
- **Last seen**: the time of their latest change or heartbeat.

People with work in progress come first, then whoever was seen most recently. Each name opens that person's own page, with all of their work in progress, what they closed and their recent changes. An agent type shows its first five subagents, and its page shows them all. Work in progress that nobody has claimed is listed at the end: the first 20 issues, then a count per project that links to its board.

Where the names come from:

- **In progress** issues belong to their **assignee** (the person who claimed them).
- **A close** is credited to whoever bd recorded closing it, when Minuit knows (see [Who the feed credits](#who-the-feed-credits)); otherwise to the issue's assignee. A closed issue with neither isn't counted.
- **Last seen** counts only changes that carry a name, and heartbeats.
- Names are compared exactly, so `orchestrator` and `Orchestrator` are two people.
- **Subagents** that the companion mod names `<agent type>-<6 characters>`, such as `general-purpose-afccf9`, are grouped under their agent type. Open the group to see each one. A person whose own name happens to end in a dash and six hex characters (`team-a-123456`) is grouped the same way.
- Work in progress with no assignee is listed at the bottom, under "In progress with no assignee".

## What Minuit never does

- **It never writes to a team's beads.** Every bd command it runs against your folders and the shared server carries `--readonly`, and bd refuses writes under that flag.
- **It never pushes.** The team's remote is never changed by Minuit. A test checks that the remote's beads data is exactly as the teammate left it.
- **The only bd commands that write** are `bd init --remote` and `bd dolt pull`, and only into Minuit's own mirror folder. Both refuse to run in any folder outside `mirrors`.

More detail is in [privacy and security](privacy-and-security.md#the-never-writes-rule-and-its-one-exception).

## What leaves your computer

Team features are the main reason Minuit uses the network at all:

- **A shared server** gets bd's read-only queries every `poll_seconds` and on each refresh. If the server is on another machine, those queries cross the network.
- **A mirror** fetches from its remote when it is made and on every pull. Nothing is pushed.

The full list, including remote access, is in [privacy and security](privacy-and-security.md#what-leaves-your-computer).

## When something goes wrong

The [troubleshooting page's team section](troubleshooting.md#team-projects) has the symptoms, causes and fixes:

- [A shared-server project is stale: "Dolt server unreachable"](troubleshooting.md#a-shared-server-project-is-stale-dolt-server-unreachable)
- A shared Dolt server takes about 20 seconds to start
- The private-server warning
- [A team mirror can't pull](troubleshooting.md#a-team-mirror-cant-pull): credentials, a remote with no branch, paths too long on Windows, the network

## Limits and what is untested

- **Tested setups.** CI runs both setups on Linux with bd 1.2.2 and 1.4.2 and dolt 2.8.4, everything on one computer. By hand, shared-server mode was tested with bd 1.2.2 and dolt 2.1.10, with the server on the same computer as Minuit. Mirrors were tested with bd 1.2.2 against a local bare git repository. Both by hand on Windows, on 2026-12-11; bd 1.4.2 was not tried on Windows. The tested bd behaviour is recorded in the [design doc](design.md), sections "Shared Dolt server mode" and "Git-synced team mirrors".
- **Untested:** a Dolt server on another machine; mirrors over SSH or from a git host other than GitHub; macOS and Linux. On GitHub (https, private repo), setup and timed pulls were tested; a teammate's new change arriving was tested only with a local remote.
- **A mirror's feed names who made a change only with bd 1.2, and only if `dolt` is installed** on the computer running Minuit (tested 2026-12-12 with bd 1.2.2 and dolt 2.8.3). bd 1.2.2 can't read the record of changes in a mirror.
- **The private-server warning** compares ports only. An empty or wrong database is not flagged.
- **Registering the same team project twice** (for example your own checkout and a mirror of it) works, but shows everything twice: each registration is a project of its own, so the overview's recent changes and the feed list each change and each agent update under both. Both project pages say "This beads project is also registered as …". Both read the same companion-mod heartbeat file, and neither loses an update when the file is rotated. Tested with two folders of one embedded project on 2026-12-12; two folders on one shared Dolt server read heartbeats the same way but were not tried. To see a project once, register it once.
- **The People page looks back 7 days**, and reads at most the latest 5,000 changes per project for it; a project with more says so on the page. Who sees which project is set per project with [`readers`](configuration.md#readers); a project without it is seen by everyone who can open your Minuit.
- **`readers` matches emails only.** Groups from a sign-in service are not read.
