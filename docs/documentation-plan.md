# Documentation plan

Written 2026-12-11. Minuit is moving from a tool for one person to a tool others install. This plan says who the documentation is for, which documents exist and should exist, what each must cover, the order to write them in, and how they are kept current. The work is tracked in beads (epic "Documentation", see the end of this file).

## Readers

| Reader | Wants to | Reads |
|---|---|---|
| **Evaluator** | Decide in two minutes whether Minuit fits their work | README |
| **Solo user** | Install, register a repo, see it update, keep it running | Getting started, Configuration reference, Run at login, Troubleshooting |
| **Team lead** | Watch a team's projects, on a shared Dolt server or synced through git | Teams guide, Remote access, Privacy and security |
| **Companion mod user** | Use `/minuit` from Claude Code, heartbeats, actor names, the roadmap record, the feature tour | Companion mod README |
| **Contributor** | Build, test, change Minuit without breaking its rules | Contributing, Design doc, CLAUDE.md |
| **AI agent working in the repo** | Follow the repo's rules and architecture | CLAUDE.md, AGENTS.md, Design doc |

## Principles

- **Each fact lives in one place.** The configuration reference is the only full list of settings; other pages link to it rather than repeat it.
- **Say what is verified and what is not.** Behaviour of bd and Dolt goes in the design doc with the date and versions it was tested on. User docs mark anything untested (macOS and Linux startup, remotes that need credentials, Dolt servers on another machine) as untested.
- **Optional stays optional.** Every page about an optional part (groups, teams, remote access, PWA, companion mod, actor names) opens by saying it is optional and what Minuit does without it.
- **No personal details.** Examples use placeholders (`C:/path/to/your-repo`, `your-org/your-repo`, `yourteam.cloudflareaccess.com`).
- **Plain language.** Short sentences, the reader's task first, commands in their own blocks, Windows and POSIX shells both shown where they differ.

## Documents

Status: **exists** (fine as is), **revise** (exists, needs work), **new**.

| Document | Status | Covers |
|---|---|---|
| `README.md` | exists (2026-12-12) | What Minuit is (one paragraph), a screenshot of the overview, what it needs (bd, uv; dolt only for shared-server teams), a five-step quick start, and links to every page below. Status moves to the changelog. No personal paths. |
| `docs/getting-started.md` | exists (2026-12-12) | Install from GitHub (`uv tool install git+https://…`), first run, registering a repo (`/minuit register` or config), what you should see, opening it on a phone (link to remote access), next steps. |
| `docs/configuration.md` | exists (2026-12-12) | Every `config.toml` setting with default and example: `port`, `bd`, `[[project]]` (`path` or `remote`, `name`, `group`, `gate_label`, `lane_prefixes`, `stale_minutes`, `poll_seconds`, `pull_seconds`), `[access]`. Every environment variable: `MINUIT_HOME`, `MINUIT_CONFIG`, `MINUIT_PORT`, `MINUIT_BD`, `MINUIT_BD_METRICS`. Live reload and what needs a restart. |
| `docs/connector.md` | new (2026-12-12; bead minuit-gq1) | Optional reading. The read-only connector at `/mcp`: adding it to Claude Code, its tools, readers rules over MCP, untrusted text, limits (phone and web apps need a sign-in not yet built). |
| `docs/insights.md` | new (2026-12-12; epic minuit-2g1) | Optional reading. The Insights page: time ranges and day or week buckets, each chart and number, how dismissed is decided (clear signals only), which numbers start with Minuit's change log, the forecast as an estimate, limits. |
| `docs/teams.md` | exists (2026-12-12) | Choosing a setup (shared Dolt server or git sync); registering each; groups on the overview; what the feed credits to whom; the private-server warning and how to fix it; mirror credentials (git credential manager, no tokens in URLs); limits and what is untested. |
| `docs/remote-access.md` | exists (2026-12-12; bead minuit-7kz.4) | Optional. Cloudflare Tunnel and Access step by step, the `[access]` section, installing the PWA, offline behaviour, keeping `cloudflared` updated. What happens with no `[access]` (local only). |
| `docs/run-at-login.md` | exists (2026-12-12); macOS and Linux sections from minuit-7kz.2, untested on a real computer | Windows Task Scheduler (`scripts/install-startup.ps1`, the admin-window caveat, stop and remove); macOS launchd; Linux systemd user unit. macOS and Linux marked untested until they are. |
| `docs/privacy-and-security.md` | exists (2026-12-12) | What Minuit reads (beads through `bd --readonly`, heartbeat files), what it stores (SQLite history and its location, mirrors), what it sends (nothing, except pulls for mirrors and Cloudflare Access key fetches; bd's metrics turned off for its calls), the never-writes rule and its one exception, binding to 127.0.0.1, untrusted agent text escaped. |
| `SECURITY.md` | exists (2026-12-12; bead minuit-7kz.8) | How to report privately (GitHub private advisory), what to include, supported versions, the promises that make something a security problem, what is out of scope. Links to privacy and security. |
| `docs/troubleshooting.md` | exists (2026-12-12) | "Not updating" and its common causes; bd version warning; private-server warning; mirror cannot pull (credentials, path length on Windows, remote with no branch); port in use; startup task will not replace (admin window); config errors on the overview. Each: symptom, cause, fix. |
| `docs/contributing.md` | exists (2026-12-12) | Setup with uv; running tests (`-m "not integration"`, what integration tests need: bd, dolt, git); `uv run --no-sync` while Minuit runs; front-end build and committing its output; fixtures scripts; verify bd behaviour before relying on it; commit and beads conventions. |
| `CHANGELOG.md` | exists (2026-12-12) | Versions and dates from 0.1.0 on: features, changed defaults (actor names now opt-in, Python 3.11 floor, bd metrics off for Minuit's calls), fixes. Replaces the README's Status paragraph. |
| `docs/design.md` | revised (2026-12-12; bead minuit-9zc.9) | Keep as the design and decision record. Update "Milestones" to include groups, shared server and mirrors; turn "Open questions" into a decision log (answered ones with date and answer, open ones kept); add the proposed roadmap record (on hold, below). |
| `companion/minuit-companion/README.md` | revised (2026-12-12) | Placeholder paths and repo; options table already updated; add server-mode registering; link to getting started and privacy. |
| `CLAUDE.md` / `AGENTS.md` | AGENTS.md fixed (2026-12-12) | AGENTS.md repeats the beads block twice; keep one. Both point to the docs above, and CLAUDE.md carries the upkeep rule below. |
| `docs/documentation-plan.md` | exists | This file. |

## Order

1. **Before the repo goes public** (blocks epic minuit-7kz): README, getting started, configuration reference, privacy and security, remote access, run at login, troubleshooting, changelog, removing personal details everywhere.
2. **With the team features:** teams guide (shared server, mirrors, per-person access minuit-080 and the People page minuit-5ou are all in it).
3. **For contributors:** contributing guide, design doc refresh, AGENTS.md fix.
4. **Later, when built:** roadmap record (off hold 2026-12-12), PWA toggle (minuit-7kz.3), status line (minuit-oik.4, done 2026-12-12: companion README, privacy and security, design doc, changelog).

## Keeping it current

- **Docs are part of done.** A bead that changes behaviour a user or contributor can see is closed only when the affected pages above are updated in the same commit or the one before. The close reason names the pages.
- **The configuration reference changes with the code.** `tests/test_configuration_doc.py` reads the settings from `registry.py` and the `MINUIT_` variables from the source, and fails if `docs/configuration.md` misses one or its defaults drift from the code.
- **Verified behaviour carries its date and versions.** When bd or Dolt is upgraded, the design doc's "tested" sections are rechecked; the bd version warning in Minuit is the reminder.
- **Each release updates the changelog.**

## Tracking

In beads, epic **minuit-9zc** (Documentation):

| Bead | Document | Order |
|---|---|---|
| minuit-9zc.1 | README rewrite | 1 |
| minuit-9zc.2 | Getting started | 1 |
| minuit-9zc.3 | Configuration reference, and a test that keeps it complete | 1 |
| minuit-9zc.4 | Privacy and security | 1 |
| minuit-9zc.5 | Troubleshooting | 1 |
| minuit-9zc.6 | Changelog | 1 |
| minuit-7kz.4 | Remote access (publishing epic) | 1 |
| minuit-7kz.2 | Run at login, with the cross-platform startup work (publishing epic) | 1 |
| minuit-9zc.7 | Teams guide | 2 |
| minuit-9zc.8 | Contributing | 3 |
| minuit-9zc.9 | Design doc refresh | 3 |
| minuit-9zc.10 | AGENTS.md fix | 3 |
| minuit-9zc.11 | Companion mod README | 2 |
| minuit-4vf | Roadmap record (feature, approved 2026-12-12) | 4 |

**minuit-7kz.6**, "Make the repository public", waits on every order-1 page and the other publishing tasks, so the repo cannot be marked ready to go public before its docs are.
