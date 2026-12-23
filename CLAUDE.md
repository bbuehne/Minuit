# Project Instructions for AI Agents

This file provides instructions and context for AI coding agents working on this project.

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:6cd5cc61 -->
## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/SYNC_CONCEPTS.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->


## Build & Test

Python 3.11 or newer (development uses 3.15, see `.python-version`), managed with uv only (never pip or venv). Name `encoding="utf-8"` on every text read or write: before 3.15 Windows defaults to the local code page. While your own Minuit is running, use `uv run --no-sync pytest`: a sync would try to replace the running `minuit.exe`.

```bash
uv sync                      # install
uv run pytest                # all tests; -m "not integration" skips the ones that run the real bd
uv run ruff check . ; uv run mypy    # lint and types; CI fails on either
uv run minuit                # serve http://127.0.0.1:8765 using %USERPROFILE%\.minuit\config.toml
uv run python scripts/capture_fixture.py <repo> tests/fixtures/<name>     # capture a repo as a fixture
uv run python scripts/make_synthetic.py <scratch-dir> tests/fixtures       # rebuild the synthetic fixture with real bd
uv run python scripts/make_perf.py <scratch-dir>                           # 10 x 2,000-issue projects; then measure_perf.py (docs/contributing.md)
claude plugin validate companion/minuit-companion                         # the companion mod (TypeScript, no Node needed)
claude plugin test companion/minuit-companion
```

Front end (docket q4): HTMX, Tailwind and Cytoscape.js are npm dev dependencies pinned in `package.json`.
`npm install` then `npm run build` writes `src/minuit/static/app.css` (from `frontend/app.css`) and copies
the libraries into `src/minuit/static/vendor/`. The outputs are committed, so running Minuit never needs Node.
Run the build and commit its output after changing templates (Tailwind scans them for classes) or `frontend/app.css`.

## Architecture Overview

The design, decisions and verified bd behaviour are in `docs/design.md`; read it before changing semantics.

- `bd.py`: runs bd.exe (never the npm wrapper) with `--readonly`, UTF-8, timeout, and bd's usage metrics off (`bd_environment`); `RawSnapshot`; the guarded mirror commands (and `mirror_sql_rows`, `dolt sql` SELECTs on a mirror's own database for who made each change); `check_git_remote` before a mirror's first setup.
- `process.py`: runs a program with a time limit that ends everything it started (Windows job object, process group elsewhere). Every bd, git and dolt call goes through it.
- `logfile.py`: `minuit.log` in Minuit's folder (rotating; page requests left out).
- `signals.py`: the change signal, a hash of the embedded Dolt `noms/manifest` bytes. Shared-server projects (`dolt_mode: server`) use bd's database hash instead, polled by `monitor.py`, and read actors from the server's `events` table (`events.from_event_row`).
- `model.py`: `Issue` parsing (tolerant) and `Graph` (blocking through parent epics, upstream/downstream, critical path, cycles). Ready/blocked shown to users always comes from bd.
- `events.py` / `store.py`: feed events from `interactions.jsonl` (bd 1.3+: the events table, asked for by changed issue in `monitor._new_history`) plus snapshot diffs; SQLite history, owned by a beads project_id (`Store.claim`).
- `monitor.py`: per-project watch, refresh, retry with backoff; `start()` shows the stored snapshot and does the first refresh in the background (`first_load`, `Status.loading`); `listen()`, called by `Projects.listen` once a minute, marks a project whose checks stopped as `quiet`, which counts as stale; `hub.py` fans events out.
- `registry.py`: the project list (TOML); an entry that can't be used goes to `Config.problems` and the rest still load. `projects.py`: follows config.toml while running and starts/stops monitors to match. `app.py`: puts the FastAPI app together and holds what starts and stops with it.
- Routes: `pages_project.py` (overview, project, board, insights, issue, explorer), `pages_across.py` (feed, people, search, settings, tour), `api.py` (JSON, live stream, health, PWA files). `web.py` (`Web`) holds what they share: who may see which project (`visible`, `only`), rendering (`page`) and common lookups. A new route goes in one of the three and reaches projects only through `Web`.
- `views.py`: what each page shows (overview, board, issue detail, explorer, search, people), as pure functions of a `Graph`.
- `settingsview.py`: what the read-only settings page shows, from the running `Config` and what the app found (bd, port, environment).
- `connector.py`: the read-only MCP connector at `/mcp` (tools over the same views, readers rule through `Web.visible`); its app is added as a route and its session manager runs in the app's lifespan.
- `roadmap.py`: the optional roadmap record (`<home>/roadmaps/<project_id>.toml`, written by the person's agent via the companion's `/minuit roadmap`): parse and check it, merge it with the epics for the card (`view`). Minuit only reads it; its text is untrusted.
- `tour.py`: the feature tour (`/tour`, `/api/tour`, the companion's `/minuit tour`): which optional features are in use and which fit, by written rules over what Minuit already holds. Shown only when asked; records nothing.
- `eponine.py`: optional (`[eponine]`): what waits for the owner in Eponine, read with a see-only key kept in `<home>/eponine.key`; `EponineClient.waiting(root)` per project. Reaches a page only through `Web.eponine_for`, since the items are one person's own. `identity.py`: the project-root rule shared with CC-Docket, Eponine and Folio.
- `issuelists.py`: optional (`publish_issues` per project): sends ids, titles and states to Eponine with a publish-only key (`<home>/eponine-lists.key`), and deletes a list when it is turned off. The only code that sends anything out. What was sent is recorded in `<home>/eponine-lists.json` before it goes; a config that didn't load, or an unreadable project, never counts as turned off.
- `openfile.py`: optional (`[folio] ask_to_open`): Open in Folio, the only route that does something on the computer (`POST /p/{slug}/open-in-folio`; local pages only, needs `proxy_port`, a key per file and an exact Origin). Runs `folio --ask-open` (Folio's ADR 0881); says "Asked", never "Opened".
- `files.py`: the project files an issue's text names (Copy path and Open in Folio, on local pages only); names are untrusted and judged as text before the disk is touched.
- `insights.py`: the numbers on a project's Insights page (flow, cycle and lead time, backlog age, type mix, added after work began, reopens, blocked spells, forecast), from a `Graph` and `Store.status_events`.
- `feedview.py`: how changes read (sentences, blocks per issue, day headings, relative times) on the feed, recent changes and issue history.
- `templates/`: `name.html` is the full page, `_name.html` the fragment `static/live.js` re-renders on each change (and HTMX forms request).
- `companion/minuit-companion/`: the Claude Code mod (M7) that writes heartbeats and adds `--actor` to subagents' bd commands; `hooks/shell.ts` reads command lines, `hooks/registry.ts` edits Minuit's config.toml, `hooks/command.ts` is `/minuit` (and `/minuit roadmap`, which hands the agent the record's rules as a prompt; `/minuit tour`, written by `hooks/tour.ts`), `hooks/register.ts` holds the hooks. The repo root's `.claude-plugin/marketplace.json` lists it.

## Conventions & Patterns

- Minuit never writes to anyone's beads. Every bd call passes `--readonly`; no route may run a mutating bd command. The one exception (owner's decision, 2026-12-11): a team mirror Minuit made itself under `~/.minuit/mirrors`, which `BdRunner.mirror_init` sets up with `bd init --remote` and `mirror_pull` updates with `bd dolt pull`. Both refuse any folder outside the mirrors folder, as does `mirror_sql_rows`, which reads the mirror's events table with `dolt sql` (SELECT only; dolt keeps lock and stats files there). Minuit never pushes.
- No route does anything on the computer except Open in Folio (owner, 2026-12-23); another one needs the owner's decision.
- Do not recompute ready/blocked for display; `Graph.disagreements()` exists only to warn when Minuit's reading differs from bd.
- Agent-written text (titles, descriptions, notes, close reasons) is untrusted: Jinja autoescape stays on. That includes ids: templates link to an issue with `issue_url(...)`, never `url_for`, and a `project_id` goes into a file name only through `registry.usable_project_id`.
- What a request from elsewhere may see goes by `readable_by` on the config (`Web.visible`, `Web.config_for`), never by comparing which monitors run. A project's summary reaches a page through `Web.summary`, which leaves its folder out for a remote reader.
- Docs are part of done: a change a user or contributor can see updates the pages listed in `docs/documentation-plan.md` in the same commit or the one before, and the bead's close reason names them.
- Verify bd behaviour with real bd (see `scripts/make_synthetic.py`) before relying on it, and record it in `docs/design.md`.
