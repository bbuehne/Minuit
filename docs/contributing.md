# Contributing

This page is for people changing Minuit's code or docs: how to set up, run the tests, build the front end, and what a change needs before it is done. To use Minuit, start with [Getting started](getting-started.md) instead.

AI agents working in the repo follow the same rules; they are also in [CLAUDE.md](../CLAUDE.md) and [AGENTS.md](../AGENTS.md).

## Set up

You need:

- **uv** for everything Python. Don't use pip, venv or virtualenv directly; uv makes and manages the environment.
- **Python 3.11 or newer.** Development uses the version in `.python-version`; uv fetches it if needed.
- **bd** (beads) on your `PATH`, for the integration tests and for tracking work. Tested with bd 1.2.2 and 1.4.2.
- **dolt** and **git**, only for the team tests (shared Dolt server and git mirrors).
- **Node and npm**, only if you change templates or styles (see [Front end](#front-end)).

```sh
uv sync
uv run minuit          # serves http://127.0.0.1:8765
```

To try Minuit without touching your own settings, point it at a scratch folder: set `MINUIT_HOME` to an empty folder and `MINUIT_PORT` to another port. See the [configuration reference](configuration.md#environment-variables).

## Run the tests

```sh
uv run pytest                          # everything
uv run pytest -m "not integration"     # skip the tests that run the real bd
```

- **The page script's update rules** (`tests/live_update.test.mjs`) run under Node, with a stand-in page and clock. `tests/test_live_js.py` starts them and skips if Node isn't installed.
- **Integration tests** (marked `integration`) run the real bd against repos they build in a temporary folder. They skip themselves if bd isn't installed. The shared-server and mirror tests also need dolt, and skip without it; the mirror tests use git to make a local bare repository.
- **A shared Dolt server's first start is slow on Windows** (about 22 seconds, bead minuit-cpr). The server-mode test waits up to 90 seconds for it and stops at once if dolt exits.
- **CI** (`.github/workflows/tests.yml`) runs `pytest -m "not integration"` on Ubuntu, macOS and Windows with the Python in `.python-version`, and on Ubuntu with Python 3.11, the oldest `pyproject.toml` allows. It also checks the macOS and Linux run-at-login files with `plutil -lint` and `systemd-analyze verify`. It runs the lint and type checks, builds the front end and fails if the result differs from what is committed, and runs the companion mod's tests on Windows with a pinned Claude Code (they use Windows paths; the mod is not tested on macOS or Linux).
- **CI with the real bd** (`.github/workflows/real-bd.yml`) runs the integration tests on Ubuntu, with each bd version named by `TESTED_BD_VERSIONS` and dolt 2.8.4. Every Monday it also tries bd's newest release. If only that one fails, a new bd changed something Minuit relies on.
- **Actions are pinned to commits**, with the version in a comment. To update one, change both.
- **If your own Minuit is running**, use `uv run --no-sync pytest`. A sync tries to replace the running `minuit.exe` and fails.
- **The configuration reference is tested.** `tests/test_configuration_doc.py` fails if a setting or `MINUIT_` variable in the code is missing from [configuration.md](configuration.md), or if a documented default is wrong. Add new settings to the page in the same change.

- **Accessibility rules in the markup** are in `tests/test_accessibility.py` (skip link, named menus, heading order, nothing announced twice). Contrast, zoom and focus need a browser: after changing colours or layout, run an axe or Lighthouse accessibility check in light and dark, and at 320 px wide. The rules are in [design.md](design.md#accessibility-minuit-88o-checked-2026-12-22).

The companion mod has its own tests, run through Claude Code (no Node needed):

```sh
claude plugin validate companion/minuit-companion
claude plugin test companion/minuit-companion
```

## Lint and types

```sh
uv run ruff check .        # add --fix for the simple ones
uv run mypy
```

Both must pass in CI. Their settings, and why some rules are off, are in `pyproject.toml`. mypy checks `src/minuit` and looks at one platform at a time; add `--platform linux` or `--platform win32` after changing `process.py`.

## Front end

HTMX, Tailwind and Cytoscape.js are npm dev dependencies, pinned in `package.json`. The build writes `src/minuit/static/app.css` (from `frontend/app.css`) and copies the libraries into `src/minuit/static/vendor/`:

```sh
npm install
npm run build
```

The built files are committed, so running Minuit never needs Node. Run the build and commit its output whenever you change a template (Tailwind scans them for class names) or `frontend/app.css`.

Templates come in pairs: `name.html` is the full page, and `_name.html` is the fragment that `static/live.js` fetches again on every change. Change both when a page's content changes.

## Test data

- `tests/fixtures/synthetic-graph` is built with real bd, so its ready and blocked answers are bd's own. Rebuild it with:

  ```sh
  uv run python scripts/make_synthetic.py <scratch-folder> tests/fixtures
  ```

- To capture another beads repo as a fixture (bd is run read-only):

  ```sh
  uv run python scripts/capture_fixture.py <repo> tests/fixtures/<name>
  ```

- To check the performance target (10 projects of 2,000 issues; numbers in [design.md](design.md#performance-and-freshness)): build the projects, start a scratch Minuit over them on port 8799, then measure. The measuring script changes issues in those scratch projects, so never point it at your own beads.

  ```sh
  uv run python scripts/make_perf.py <scratch-folder>          # about 50 s per project
  MINUIT_HOME=<scratch-folder> uv run minuit                   # in another terminal
  uv run python scripts/measure_perf.py http://127.0.0.1:8799 <scratch-folder>
  ```

  Only capture a repo whose issue text may be published with the code.

## Rules a change must keep

- **Minuit never writes to anyone's beads.** Every bd call passes `--readonly`, and no route may run a bd command that changes data. The one exception is a team mirror Minuit made itself under `mirrors`; the two commands that write there refuse any other folder. Minuit never pushes. Details: [privacy and security](privacy-and-security.md#the-never-writes-rule-and-its-one-exception).
- **No route does anything on the computer, except Open in Folio.** It has rules of its own ([design.md](design.md#open-in-folio-minuit-zfv-owner-2026-12-23)); another such route needs the owner's decision first.
- **Ready and blocked come from bd.** Don't work them out again for display. `Graph.disagreements()` exists only to warn when Minuit's reading differs from bd's.
- **Text written by agents is untrusted.** Titles, descriptions, notes and close reasons are shown as text; Jinja's autoescape stays on.
- **Check bd's behaviour with the real bd before relying on it**, for example with `scripts/make_synthetic.py` or a scratch repo, and record what you found in [design.md](design.md) with the bd version and date.
- **Name `encoding="utf-8"` on every text read or write.** Before Python 3.15, Windows otherwise uses the local code page.
- **Never put personal names, paths or credentials in docs, tests or fixtures.** Use placeholders such as `C:/path/to/your-repo` and `your-org`.

## Docs are part of done

A change that a user or contributor can see updates the pages listed in [the documentation plan](documentation-plan.md) in the same commit, or the one before. The plan says which page covers what. The bead's close reason names the pages changed.

## Tracking work and committing

- Work is tracked in beads, in this repo's own bd database. Find work with `bd ready`, claim it with `bd update <id> --claim`, and close it with `bd close <id> --reason="..."`. File a bead for anything you find and don't fix.
- Commit messages start with a one-line summary of what changed for the reader, followed by the bead id in brackets, for example `Order the feed by when changes happened (minuit-6au)`. The body says why.
- Before committing, run the tests and, if you changed templates or styles, the front-end build.

## Making a release

1. Set the version in `pyproject.toml` and `companion/minuit-companion/.claude-plugin/plugin.json`, run `uv lock`, and give the changelog section its date.
2. Push, and wait for CI. Its package job builds Minuit, installs the result and checks that the source archive holds nothing but the files named in `pyproject.toml`. Left to itself the build would take in local files such as the beads database backups.
3. Publish a GitHub release with the tag `v<version>` on that commit. Its notes are a short version of the changelog section, starting with anything a user must do.
4. Install it with the tag, as in [getting started](getting-started.md#from-github), and check that `/healthz` shows the version.

Minuit is installed from GitHub; it is not on PyPI.

## Reporting a security problem

Don't open a public issue. See the [security policy](../SECURITY.md).
