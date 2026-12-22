# Minuit

Minuit is a live, read-only window on [beads](https://github.com/gastownhall/beads) (`bd`) issue trackers. While agents and people work, it shows each claim, close and note as it happens, what is ready or blocked, who is on what across your projects, and the chain of work before and after any issue. It runs on your own computer as a local web app. With Cloudflare Tunnel and Access in front of it, you can also install it on your phone. Minuit never changes your issues: every bd command it runs is read-only.

![The overview: two projects in their groups, each with its share done, open work by state, milestones and recent closes, beside a list of recent changes](docs/images/overview.png)

## What you need

- **bd** (beads) on your `PATH`. Tested with bd 1.2.2 and 1.4.2.
- **uv**, the Python project tool. It fetches Python 3.11 or newer if you don't have it.
- **Dolt**, only if your team keeps its beads on a shared Dolt server. bd needs it for that; Minuit itself does not.
- **Claude Code**, optional, for the companion mod and `/minuit register`.

Windows is the tested platform. The automated tests also pass on macOS and Linux, but Minuit has not been used on them yet.

## Quick start

1. Install Minuit:

   ```sh
   uv tool install git+https://github.com/bbuehne/Minuit
   ```

   Or clone the repository and run `uv sync` in it, then use `uv run minuit` below. Run-at-login needs a clone.

2. Start Minuit and leave it running:

   ```sh
   minuit
   ```

3. Create `%USERPROFILE%\.minuit\config.toml` (on macOS and Linux, `~/.minuit/config.toml`) with the folder of a beads repo:

   ```toml
   [[project]]
   path = "C:/path/to/your-repo"
   ```

   With the companion mod installed, you can type `/minuit register` in a Claude Code session in that repo instead.

4. Open <http://127.0.0.1:8765/>. Your repo's card appears within a few seconds; no restart needed.

5. Run `bd create "Try Minuit"` in the repo and watch the issue arrive without reloading the page.

[Getting started](docs/getting-started.md) walks through the same steps in more detail and says what to do if a step doesn't work.

## Documentation

| Page | What it covers |
| --- | --- |
| [Getting started](docs/getting-started.md) | Install, start, register a repo and check it updates |
| [Configuration reference](docs/configuration.md) | Every setting in `config.toml` and every environment variable |
| [Ask Claude about your projects](docs/connector.md) | The read-only connector at `/mcp`: adding it to Claude Code, what it answers, who sees what |
| [Project insights](docs/insights.md) | The Insights page: how a project grows, how fast work gets done, and what each number means |
| [Teams](docs/teams.md) | Watching a team's beads on a shared Dolt server or synced through git |
| [Remote access](docs/remote-access.md) | Reaching Minuit from a phone through Cloudflare Tunnel and Access |
| [Run at login](docs/run-at-login.md) | Starting Minuit when you sign in (Windows; macOS and Linux untested), and restarting it if it stops |
| [Privacy and security](docs/privacy-and-security.md) | What Minuit reads, what it writes, and what leaves your computer |
| [Security policy](SECURITY.md) | How to report a security problem privately, and what Minuit promises |
| [Troubleshooting](docs/troubleshooting.md) | The messages Minuit shows and what to do about each |
| [Companion mod](companion/minuit-companion/README.md) | The Claude Code mod: `/minuit register`, heartbeats, actor names for subagents, `/minuit roadmap`, `/minuit tour` |
| [Changelog](CHANGELOG.md) | What has changed, release by release |
| [Contributing](docs/contributing.md) | Setting up, running the tests, building the front end, and the rules a change must keep |
| [Design](docs/design.md) | For contributors: decisions, architecture and verified bd behaviour |

## Development

```sh
uv sync
uv run pytest          # add -m "not integration" to skip the tests that run the real bd
```

The web page's styles and libraries are built with `npm install` and `npm run build`. The built files are committed, so running Minuit never needs Node. See [Contributing](docs/contributing.md) before making a change.

## License

MIT. See [LICENSE](LICENSE).
