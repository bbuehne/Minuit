"""The FastAPI application."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from minuit import charts, connector, feedview, insights, roadmap, settingsview, tour, views
from minuit.access import AccessGuard, anonymous_access_warning, gate_for
from minuit.bd import TESTED_BD_VERSIONS, BdError, resolve_bd
from minuit.eponine import KEY_FILE, EponineClient
from minuit.hub import Hub
from minuit.monitor import ProjectMonitor
from minuit.projects import Projects, file_digest
from minuit.projects import watch_config as watch_config_file
from minuit.registry import (
    DEFAULT_HOST,
    Config,
    ProjectProblem,
    RegistryError,
    default_config_path,
    is_loopback,
    load_config,
    network_anonymity_problem,
)
from minuit.store import Store

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"
# Missed events replayed to a reconnecting browser; beyond this it is told to reload.
REPLAY_LIMIT = 500
RECENT_EVENTS = 15
ATTENTION_EVENTS = 2000  # recent events scanned for the attention strip
FEED_SCAN = 2000
FEED_LIMIT = 300
PEOPLE_SCAN = 5000  # per project, events in the people window
SEARCH_LIMIT = 200  # results shown per project
BOARD_COLUMNS = [("ready", "Ready"), ("in_progress", "In progress"), ("blocked", "Blocked"),
                 ("deferred", "Deferred"), ("closed", "Closed (recent)")]
log = logging.getLogger("minuit")


_versions: dict[tuple[Path, int], str] = {}


def asset_version(path: Path) -> str:
    """A short hash of a static file's bytes, for its URL: a rebuilt file gets a new URL."""
    key = (path, path.stat().st_mtime_ns)
    if key not in _versions:
        _versions[key] = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return _versions[key]


@pass_context
def asset(context, path: str) -> str:
    """URL of a static file with its version, e.g. /static/app.css?v=1a2b3c4d5e6f."""
    url = context["request"].url_for("static", path=path)
    return f"{url}?v={asset_version(STATIC_DIR / path)}"


def pwa_enabled(request: Request) -> bool:
    """[features] pwa in the config Minuit is running with (it follows config.toml)."""
    config = getattr(request.app.state, "config", None)
    return bool(config and config.pwa)


@pass_context
def pwa(context) -> bool:
    return pwa_enabled(context["request"])


@pass_context
def anonymous_access(context) -> str | None:
    """The banner's text while [auth] lets requests in without a sign-in."""
    state = context["request"].app.state
    config = getattr(state, "config", None)
    return anonymous_access_warning(config.auth, state.network) if config else None


def warn_if_anonymous(config: Config, network: bool) -> None:
    warning = anonymous_access_warning(config.auth, network)
    if warning:
        log.warning("%s Set required = true under [auth] in config.toml to require a sign-in.", warning)


class NoDataYet(Exception):
    """A watched project that has never been read: new, or bd has failed since it was added."""

    def __init__(self, monitor: ProjectMonitor):
        self.monitor = monitor
        self.detail = f"no data yet for {monitor.slug!r}; bd has not answered"
        super().__init__(self.detail)


class Static(StaticFiles):
    """Static files. A URL with ?v= names one exact version, so it may be kept for a
    year. Any other request must check back each time, or a browser or Cloudflare's
    edge goes on showing an old stylesheet after an update."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        versioned = b"v=" in scope.get("query_string", b"")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return response


def create_app(config: Config | None = None, watch_config: Path | None = None,
               listen_host: str = DEFAULT_HOST) -> FastAPI:
    """Build the app. Routes are read-only: nothing here calls a mutating bd command.

    With no config given, the registry file is read at startup. A broken
    config does not stop the server: the page shows the error instead.

    watch_config names the registry file to follow while running (see
    minuit.projects); with no config given it defaults to the registry file.
    A config passed in without watch_config (as tests do) is fixed.

    listen_host is the address the server listens on. When other computers can
    reach it, a request counts as local only from a loopback address, and [auth]
    settings that would let them in without signing in are refused unless
    allow_anonymous_on_network says so (registry.network_anonymity_problem).
    """
    hub = Hub()
    network = not is_loopback(listen_host)
    if watch_config is None and config is None:
        watch_config = default_config_path()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.config_error = None
        initial = file_digest(watch_config) if watch_config is not None else None
        try:
            cfg = config if config is not None else load_config(watch_config)
        except RegistryError as exc:
            app.state.config_error = str(exc)
            cfg = Config()
        problem = network_anonymity_problem(cfg.auth, listen_host)
        if problem:  # a config passed in, or a host changed since: keep the network shut
            app.state.config_error = problem
            cfg = Config()
        app.state.config = cfg
        for p in cfg.problems:
            log.warning("not watching %s: %s", p.name, p.message)
        app.state.config_loaded_at = datetime.now(UTC) if app.state.config_error is None else None
        app.state.auth_gate = gate_for(cfg.auth, network)
        if network:
            log.warning("listening on %s: other computers on your network can reach Minuit; "
                        "[auth] decides what they need", listen_host)
        warn_if_anonymous(cfg, network)

        store, app.state.history_problem = Store.open(cfg.data_dir / "minuit.db")
        app.state.store = store
        projects = Projects(store, hub.publish, cfg.data_dir / "heartbeats")
        app.state.monitors = projects.monitors  # the same dict, kept current by projects
        app.state.config_error = app.state.config_error or await projects.apply(cfg)
        eponine = EponineClient(cfg.data_dir / KEY_FILE, changed=lambda: hub.publish({"type": "waiting"}))
        app.state.eponine = eponine
        await eponine.apply(cfg.eponine)

        async def config_changed(new: Config | None, error: str | None) -> None:
            problem = network_anonymity_problem(new.auth, listen_host) if new is not None else None
            # Either way keep watching what we have; Minuit already listens on listen_host,
            # whatever host the file now says.
            if new is None:
                app.state.config_error = error
            elif problem:
                app.state.config_error = f"{new.source}: {problem}"
            else:
                if new.port != app.state.config.port:
                    log.warning("port changed to %d in the config; restart Minuit to use it", new.port)
                if new.host != app.state.config.host:
                    log.warning("host changed to %s in the config; restart Minuit to use it", new.host)
                if new.auth != app.state.config.auth:
                    warn_if_anonymous(new, network)
                app.state.config = new
                app.state.config_loaded_at = datetime.now(UTC)
                app.state.auth_gate = gate_for(new.auth, network)
                app.state.config_error = await projects.apply(new)
                await eponine.apply(new.eponine)
            hub.publish({"type": "resync"})  # open pages reload and show the new project list

        stop = asyncio.Event()
        watcher = (asyncio.create_task(watch_config_file(watch_config, config_changed, stop, initial=initial, current=cfg),
                                       name="watch:config")
                   if watch_config is not None else None)
        listener = asyncio.create_task(projects.listen(stop), name="listen")
        try:
            async with mcp_server.session_manager.run():  # the connector's, built below
                yield
        finally:
            stop.set()
            await asyncio.gather(listener, return_exceptions=True)
            if watcher is not None:
                await asyncio.gather(watcher, return_exceptions=True)
            await eponine.stop()
            await projects.stop()
            store.close()

    app = FastAPI(title="Minuit", version=version("minuit"), lifespan=lifespan,
                  # FastAPI's own API pages load scripts from another site, and nothing uses them.
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub = hub
    app.state.network = network
    app.state.listen_host = listen_host
    # set at startup from [auth]; until then remote requests are refused
    app.state.auth_gate = gate_for(Config().auth, network)
    app.add_middleware(AccessGuard, gate=lambda: app.state.auth_gate)
    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    templates.env.globals["asset"] = asset
    templates.env.globals["pwa"] = pwa
    templates.env.globals["ago"] = feedview.ago
    templates.env.globals["anonymous_access"] = anonymous_access

    app.mount("/static", Static(directory=STATIC_DIR), name="static")

    # -- who sees which project ---------------------------------------------------
    # A request from elsewhere sees only the projects whose `readers` include it
    # (registry.Project.readable_by); one on this computer sees them all. Every
    # route that shows a project, its events or its name goes through these, and
    # a project the reader may not see answers 404, as if it did not exist.

    # These read the app's own state, not request.app: the connector at /mcp is an app of
    # its own, mounted as a route, and its requests carry that app.

    def visible(request: Request) -> dict[str, ProjectMonitor]:
        monitors = getattr(app.state, "monitors", {})
        if not getattr(request.state, "remote", True):  # set by AccessGuard; fail closed without it
            return monitors
        user = getattr(request.state, "user", None)
        return {slug: m for slug, m in monitors.items() if m.project.readable_by(user)}

    def only(request: Request) -> set[str] | None:
        """The projects a reader may see, for the event store; None on this computer: all of them.

        A request from elsewhere always gets the list, even when it sees every project now
        watched: the store also holds the history of projects that are not (removed, or left
        out because they can't be read), and nothing then says who may read it."""
        return set(visible(request)) if getattr(request.state, "remote", True) else None

    def problems(request: Request) -> list[ProjectProblem]:
        """Projects in config.toml that Minuit can't watch, as far as this reader may know of them."""
        found = getattr(app.state, "config", Config()).problems
        if not getattr(request.state, "remote", True):
            return list(found)
        user = getattr(request.state, "user", None)
        return [p for p in found if p.readable_by(user)]

    def eponine_for(request: Request) -> EponineClient | None:
        """The owner's Eponine queue, if it is on and this reader may see it. From elsewhere only
        those [eponine] readers names may: the items are one person's own questions, so seeing a
        project isn't enough."""
        client = getattr(app.state, "eponine", None)
        if client is None or client.settings is None:
            return None
        if not getattr(request.state, "remote", True):
            return client
        return client if client.settings.readable_by(getattr(request.state, "user", None)) else None

    def config_problem(request: Request) -> str | None:
        """The config error, or, for a reader limited to some projects, only that there is one:
        the message can name another team's project or folder."""
        error = getattr(request.app.state, "config_error", None)
        limited = (len(visible(request)) < len(getattr(app.state, "monitors", {}))
                   or len(problems(request)) < len(getattr(app.state, "config", Config()).problems))
        if error and limited:
            return "Minuit's config.toml has a problem. Whoever runs Minuit can see it on that computer."
        return error

    def summaries(request: Request) -> list[dict]:
        return [m.summary() for m in visible(request).values()]

    async def recent_events(request: Request) -> list[dict]:
        return await asyncio.to_thread(request.app.state.store.events, None, None, RECENT_EVENTS, None, only(request))

    def event_days(request: Request, events: list) -> list[feedview.Day]:
        """Stored events as the sentences and blocks every change list shows."""
        monitors = visible(request)
        graphs = {slug: m.graph for slug, m in monitors.items() if m.graph is not None}
        names = {slug: m.project.name for slug, m in monitors.items()}
        return feedview.feed_days(events, graphs, names)

    # The service worker must be served from the root to control every page,
    # and the manifest sits beside it. Neither may be cached for long, so a
    # new version reaches installed apps. Both exist only with [features] pwa;
    # with it off, /sw.js is a worker that removes itself and its cached pages
    # from devices that installed Minuit earlier (a 404 would leave it running).

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker(request: Request) -> FileResponse:
        name = "sw.js" if pwa_enabled(request) else "sw-retire.js"
        return FileResponse(STATIC_DIR / name, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest(request: Request) -> FileResponse:
        if not pwa_enabled(request):
            raise HTTPException(404, "the installable app is off; set pwa = true under [features] in config.toml")
        return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/healthz")
    async def healthz(request: Request) -> dict:
        monitors = visible(request)
        return {
            "status": "ok",
            "version": app.version,
            "config_error": config_problem(request),
            "projects": {slug: {"stale": m.status.stale, "loading": m.status.loading} for slug, m in monitors.items()},
            "not_watched": {p.slug: p.message for p in problems(request)},
        }

    @app.get("/api/projects")
    async def api_projects(request: Request) -> list[dict]:
        return summaries(request)

    @app.get("/api/status")
    async def api_status(request: Request) -> list[dict]:
        """A few numbers per project, for a status line such as the companion mod's:
        in progress, ready, blocked, quiet too long, and the current milestone."""
        out = []
        for slug, m in list(visible(request).items()):
            item: dict = {"slug": slug, "name": m.project.name, "project_id": m.project.project_id,
                          "url": f"/p/{slug}", "stale": m.status.stale, "loading": m.status.loading}
            if m.graph is not None:
                attention = views.attention(m.graph, await project_events(request, slug), m.project.stale_minutes)
                item.update(views.status_line(m.graph, m.counts(), attention))
            out.append(item)
        return out

    async def feature_tour(request: Request, project_id: str | None = None) -> tour.Tour:
        """Which optional features are in use and which others fit, from what Minuit already holds."""
        state = request.app.state
        shown = visible(request)
        store = state.store
        facts = []
        for slug, m in shown.items():
            if project_id is not None and m.project.project_id != project_id:
                continue
            counts = await asyncio.to_thread(store.actor_counts, slug)
            facts.append(tour.ProjectFacts(name=m.project.name, project=m.project, graph=m.graph,
                                           has_roadmap=m.roadmap() is not None, actor_counts=counts))
        cfg = state.config
        if project_id is None and len(shown) != len(state.monitors):  # a reader limited to some projects
            cfg = replace(cfg, projects=tuple(p for p in cfg.projects if p.slug in shown))
        return tour.tour(cfg, facts, state.listen_host)

    @app.get("/api/tour")
    async def api_tour(request: Request, project_id: str | None = None) -> dict:
        """The feature tour, for the companion mod's /minuit tour; project_id limits it to one beads project."""
        result = await feature_tour(request, project_id)
        return {"projects": sorted({p for x in result.in_use + result.suggested + result.available
                                    for p in x.projects}), **result.as_dict()}

    @app.get("/tour", response_class=HTMLResponse)
    async def tour_page(request: Request) -> HTMLResponse:
        return page(request, "tour", {"tour": await feature_tour(request)})

    @app.get("/api/projects/{slug}/events")
    async def api_events(request: Request, slug: str, after: int | None = None, limit: int = 200) -> list[dict]:
        """The newest changes, newest first. With `after`, the ones stored after that id, oldest
        first: to read on, ask again with the last id received."""
        if slug not in visible(request):
            raise HTTPException(404, f"no project {slug!r}")
        limit = max(1, min(limit, 1000))
        return await asyncio.to_thread(request.app.state.store.events, slug, after, limit)

    @app.get("/api/stream", response_class=EventSourceResponse)
    async def stream(
        request: Request, last_event_id: Annotated[str | None, Header()] = None
    ) -> AsyncIterable[ServerSentEvent]:
        """Live updates. FastAPI adds a `: ping` comment after 15 s of silence,
        inside the 30 s the design requires for Cloudflare (which drops idle
        connections after about 100 s)."""
        state = request.app.state
        async with hub.subscribe() as queue:
            yield ServerSentEvent(comment="minuit live stream", retry=3000)
            if last_event_id and last_event_id.isdigit():
                missed = await asyncio.to_thread(state.store.events, None, int(last_event_id), REPLAY_LIMIT + 1,
                                                 None, only(request))
                if len(missed) > REPLAY_LIMIT:
                    yield ServerSentEvent(data={"type": "resync"}, event="resync")
                elif missed:
                    yield ServerSentEvent(data={"type": "events", "events": missed}, event="events",
                                          id=str(missed[-1]["id"]))
            for summary in summaries(request):
                yield ServerSentEvent(data={"type": "status", "project": summary["slug"], "status": summary},
                                      event="status")
            while True:
                message = await queue.get()
                if "project" in message and message["project"] not in visible(request):
                    continue  # another team's project (checked each time: readers can change)
                kind = message.get("type", "message")
                if kind == "waiting" and eponine_for(request) is None:
                    continue  # someone else's queue
                event_id = None
                if kind == "events" and message.get("events"):
                    event_id = str(max(e["id"] for e in message["events"]))
                yield ServerSentEvent(data=message, event=kind, id=event_id)

    # -- pages ---------------------------------------------------------------
    # Each page has a full template and a fragment ("_name.html"). With
    # ?partial=1 only the fragment is rendered; live.js re-fetches it whenever
    # the stream reports a change.

    def page(request: Request, name: str, context: dict) -> HTMLResponse:
        # HTMX (filter and search forms) also asks for just the fragment. The same
        # URL then answers two ways, so caches must key on the header too.
        partial = request.query_params.get("partial") == "1" or request.headers.get("hx-request") == "true"
        response = templates.TemplateResponse(request, f"_{name}.html" if partial else f"{name}.html", context)
        response.headers["Vary"] = "HX-Request"
        return response

    def monitor_for(request: Request, slug: str) -> ProjectMonitor:
        monitor = visible(request).get(slug)
        if monitor is None:
            raise HTTPException(404, f"no project {slug!r}")
        if monitor.graph is None:
            raise NoDataYet(monitor)
        return monitor

    @app.exception_handler(NoDataYet)
    async def no_data_yet(request: Request, exc: NoDataYet) -> Response:
        """A project Minuit has never read: JSON for the API; elsewhere a page that opens the
        one asked for as soon as there is data (live.js, data-waits)."""
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, 503)
        response = page(request, "loading", {"project": exc.monitor.summary()})
        response.status_code = 503
        return response

    async def project_events(request: Request, slug: str, limit: int = ATTENTION_EVENTS) -> list[dict]:
        return await asyncio.to_thread(request.app.state.store.events, slug, None, limit)

    async def project_item(request: Request, m: ProjectMonitor, full: bool) -> dict:
        item = m.summary()
        eponine = eponine_for(request)
        item["waiting"] = eponine.waiting(m.project.root) if eponine else None
        if m.graph is not None:
            events = await project_events(request, m.slug)
            item["attention"] = views.attention(m.graph, events, m.project.stale_minutes)
            item["dash"] = views.dashboard(m.graph)
            record = m.roadmap()
            if record is not None:
                item["roadmap"] = roadmap.view(record, m.graph, views.epics(m.graph, include_closed=True))
            if full:
                item["epics"] = views.epics(m.graph)
                item["gates"] = views.gates(m.graph, m.project.gate_label)
        return item

    @app.get("/", response_class=HTMLResponse)
    async def overview(request: Request, q: str = "", show: str = "all", group: str = "") -> HTMLResponse:
        """Every project as one row, filtered by name and by what it needs; details on /p/{slug}."""
        state = request.app.state
        items = [await project_item(request, m, full=False) for m in list(visible(request).values())]
        return page(request, "overview", {
            "projects": views.project_list(items, q.strip(), show, group),
            "no_group": views.NO_GROUP,
            "shows": views.PROJECT_SHOWS,
            "event_days": event_days(request, await recent_events(request)),
            "config_error": config_problem(request),
            "history_problem": getattr(state, "history_problem", None),
            "problems": problems(request),
            "eponine": eponine_for(request),
            "config_source": state.config.source,
        })

    @app.get("/p/{slug}", response_class=HTMLResponse)
    async def project_page(request: Request, slug: str) -> HTMLResponse:
        m = visible(request).get(slug)
        if m is None:
            raise HTTPException(404, f"no project {slug!r}")
        return page(request, "project", {
            "p": await project_item(request, m, full=True),
            "eponine": eponine_for(request),
            "project": m.summary(),
            "event_days": event_days(request, await asyncio.to_thread(
                request.app.state.store.events, slug, None, RECENT_EVENTS)),
        })

    @app.get("/p/{slug}/board", response_class=HTMLResponse)
    async def board_page(request: Request, slug: str) -> HTMLResponse:
        m = monitor_for(request, slug)
        b = views.board(m.loaded_graph, m.project.lane_prefixes)
        return page(request, "board", {"project": m.summary(), "board": b, "columns": BOARD_COLUMNS})

    @app.get("/p/{slug}/insights", response_class=HTMLResponse)
    async def insights_page(request: Request, slug: str, range: str = insights.DEFAULT_RANGE) -> HTMLResponse:
        """How the project grows and how work gets done (docs/design.md, Project insights)."""
        m = monitor_for(request, slug)
        status_events = await asyncio.to_thread(request.app.state.store.status_events, slug)
        data = insights.insights(m.loaded_graph, status_events, range_key=range, dismissed_label=m.project.dismissed_label)
        return page(request, "insights", {"project": m.summary(), "data": data, "charts": charts.for_insights(data)})

    @app.get("/p/{slug}/issues/{issue_id}", response_class=HTMLResponse)
    async def issue_page(request: Request, slug: str, issue_id: str) -> HTMLResponse:
        m = monitor_for(request, slug)
        detail = views.issue_detail(m.loaded_graph, issue_id)
        if detail is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        events = await asyncio.to_thread(request.app.state.store.events, slug, None, 200, issue_id)
        comments = views.comments(await m.comments(issue_id))
        return page(request, "issue", {"project": m.summary(), "issue": detail,
                                      "event_days": event_days(request, events), "comments": comments})

    @app.get("/p/{slug}/explore/{issue_id}", response_class=HTMLResponse)
    async def explore_page(
        request: Request, slug: str, issue_id: str, closed: bool = False, expand: bool = False,
    ) -> HTMLResponse:
        m = monitor_for(request, slug)
        data = views.explorer(m.loaded_graph, issue_id, m.project.gate_label, include_closed=closed, expand=expand)
        if data is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        # Re-centring on another issue keeps the toggles.
        flags = [f for f, on in (("closed=1", closed), ("expand=1", expand)) if on]
        ex_query = "?" + "&".join(flags) if flags else ""
        return page(request, "explore", {"project": m.summary(), "ex": data, "ex_query": ex_query})

    @app.get("/feed", response_class=HTMLResponse)
    async def feed_page(
        request: Request, project: str | None = None, epic: str | None = None,
        label: str | None = None, actor: str | None = None, status: str | None = None,
    ) -> HTMLResponse:
        state = request.app.state
        shown = visible(request)
        if project and project not in shown:
            raise HTTPException(404, f"no project {project!r}")
        graphs = {slug: m.graph for slug, m in shown.items() if m.graph is not None}
        raw = await asyncio.to_thread(state.store.events, project or None, None, FEED_SCAN, None, only(request))
        if actor:
            # Asked for by name, so their changes count from further back than the scan above.
            theirs = await asyncio.to_thread(state.store.events, project or None, None, FEED_SCAN, None,
                                             only(request), None, [actor])
        events = views.filter_events(theirs if actor else raw, graphs, project or None, epic or None, label or None,
                                     actor or None, status or None)
        looked_at = len(theirs if actor else raw)
        statuses = sorted({s for g in graphs.values() for s in views.facets(g)["status"]})
        actors = sorted({e["actor"] for e in raw if e.get("actor")})
        return page(request, "feed", {
            "event_days": event_days(request, events[:FEED_LIMIT]),
            "shown_limit": FEED_LIMIT if len(events) > FEED_LIMIT else None,
            # The epic, label and status filters look only this far back.
            "scan_limit": FEED_SCAN if looked_at >= FEED_SCAN and (epic or label or status) else None,
            "filters": {"project": project or "", "epic": epic or "", "label": label or "", "actor": actor or "",
                        "status": status or ""},
            "statuses": statuses,
            "projects": [m.summary() for m in shown.values()],
            "actors": actors,
        })

    async def people_data(request: Request) -> dict:
        """The people view over the projects this reader may see (views.people)."""
        cutoff = (datetime.now(UTC) - views.PEOPLE_WINDOW).isoformat(timespec="microseconds")
        sources = []
        for slug, m in list(visible(request).items()):
            if m.graph is None:
                continue
            events = await asyncio.to_thread(app.state.store.events, slug, None, PEOPLE_SCAN, None, None, cutoff)
            sources.append(views.PeopleSource(slug=slug, name=m.project.name, graph=m.graph, events=events,
                                              stale_minutes=m.project.stale_minutes,
                                              truncated=len(events) >= PEOPLE_SCAN))
        return views.people(sources)

    @app.get("/people", response_class=HTMLResponse)
    async def people_page(request: Request) -> HTMLResponse:
        """Who is on what across projects, what has stalled, what each closed this week."""
        return page(request, "people", {"people": await people_data(request)})

    @app.get("/people/{name:path}", response_class=HTMLResponse)
    async def person_page(request: Request, name: str) -> HTMLResponse:
        """One person's work, or one agent type's subagents, and their recent changes."""
        data = await people_data(request)
        person = data["people"].get(name)
        group = None if person is not None else next(
            (r for r in data["rows"] if r["group"] and r["name"] == name), None)
        if person is None and group is None:
            raise HTTPException(404, f"no one called {name!r} in the last {data['window_days']} days")
        names = {name} if group is None else {m["name"] for m in group["members"]}
        mine = await asyncio.to_thread(request.app.state.store.events, None, None, FEED_LIMIT + 1, None,
                                       only(request), None, names)
        return page(request, "person", {"person": person, "group": group, "people": data,
                                       "event_days": event_days(request, mine[:FEED_LIMIT]),
                                       "shown_limit": FEED_LIMIT if len(mine) > FEED_LIMIT else None})

    @app.get("/settings", response_class=HTMLResponse)
    async def settings(request: Request) -> HTMLResponse:
        """The settings Minuit is running with. Read-only: settings change only in config.toml."""
        state = request.app.state
        cfg = state.config
        try:
            bd_path, bd_error = await asyncio.to_thread(resolve_bd, cfg.bd), None
        except BdError as exc:
            bd_path, bd_error = None, str(exc)
        shown = visible(request)
        versions = {m.snapshot.bd_version for m in shown.values()
                    if m.snapshot is not None and m.snapshot.bd_version}
        if len(shown) != len(state.monitors):  # a reader limited to some projects sees only those
            cfg = replace(cfg, projects=tuple(p for p in cfg.projects if p.slug in shown))
        server = request.scope.get("server")
        config_path = watch_config or cfg.source or default_config_path()
        data = settingsview.settings_page(
            cfg, config_path=config_path, file_exists=config_path.is_file(),
            loaded_at=getattr(state, "config_loaded_at", None), error=config_problem(request),
            problems=problems(request), eponine=eponine_for(request),
            listening_port=server[1] if server else None,
            listening_host=state.listen_host, bd_path=bd_path, bd_error=bd_error,
            bd_versions=versions, tested_bd_versions=TESTED_BD_VERSIONS, environ=os.environ,
        )
        return page(request, "settings", {"settings": data})

    @app.get("/search", response_class=HTMLResponse)
    async def search_page(
        request: Request, q: str = "", project: str = "", status: str = "",
        issue_type: Annotated[str, Query(alias="type")] = "", priority: str = "", label: str = "",
        assignee: str = "", actor: str = "", epic: str = "", state: str = "",
    ) -> HTMLResponse:
        """Free text and filters, all in the URL so a view can be bookmarked."""
        query = views.SearchQuery(
            text=q.strip(), status=status, issue_type=issue_type, priority=priority, label=label,
            assignee=assignee, actor=actor, epic=epic, state=state if state in views.SEARCH_STATES else "",
        )
        app_state = request.app.state
        groups, actors = [], set()
        merged: dict[str, set[str]] = {}
        shown = visible(request)
        for slug, m in shown.items():
            if (project and slug != project) or m.graph is None:
                continue
            events = await asyncio.to_thread(app_state.store.events, slug, None, FEED_SCAN)
            actors |= {e["actor"] for e in events if e.get("actor")}
            for key, values in views.facets(m.graph).items():
                merged.setdefault(key, set()).update(values)
            if query.empty:
                continue
            touched = await asyncio.to_thread(app_state.store.touched, slug, actor) if actor else set()
            results = views.search(m.graph, query, touched)
            groups.append({"project": m.summary(), "results": results[:SEARCH_LIMIT], "total": len(results)})
        return page(request, "search", {
            "query": query,
            "filters": {"q": q, "project": project, "status": status, "type": issue_type, "priority": priority,
                        "label": label, "assignee": assignee, "actor": actor, "epic": epic, "state": query.state},
            "groups": groups,
            "projects": [m.summary() for m in shown.values()],
            "facets": {k: sorted(v) for k, v in merged.items()},
            "actors": sorted(actors),
        })

    # -- issue JSON ---------------------------------------------------------------

    @app.get("/api/projects/{slug}/issues/{issue_id}")
    async def api_issue(request: Request, slug: str, issue_id: str) -> dict:
        m = monitor_for(request, slug)
        detail = views.issue_detail(m.loaded_graph, issue_id)
        if detail is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        return detail

    @app.get("/api/projects/{slug}/graph/{issue_id}")
    async def api_graph(
        request: Request, slug: str, issue_id: str, closed: bool = False, expand: bool = False,
    ) -> dict:
        """The explorer as nodes and edges, for a graph view."""
        m = monitor_for(request, slug)
        data = views.explorer(m.loaded_graph, issue_id, m.project.gate_label, include_closed=closed, expand=expand)
        if data is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        return {"issue": data["issue"], "critical_path": [c["id"] for c in data["critical_path"]],
                **views.explorer_graph(data)}

    @app.get("/api/projects/{slug}/issues/{issue_id}/raw")
    async def api_issue_raw(request: Request, slug: str, issue_id: str):
        """bd show <id> --json, fetched only when the panel opens. Only ids bd already
        reported are passed to bd, so nothing from the URL can become a bd option."""
        m = monitor_for(request, slug)
        if issue_id not in m.loaded_graph.issues or issue_id.startswith("-"):
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        try:
            return await asyncio.to_thread(m.runner.show, issue_id)
        except BdError as exc:
            raise HTTPException(502, str(exc)) from exc

    # -- the MCP connector ------------------------------------------------------------
    # Read-only tools over the same data and readers rule (minuit.connector). Its app is a
    # route, not a mount, so it answers at /mcp itself rather than redirecting to /mcp/.

    mcp_server, mcp_app = connector.build(connector.Reader(
        visible=visible, only=only, problems=problems, people=people_data, store=lambda: app.state.store))
    app.add_route(connector.PATH, mcp_app, include_in_schema=False)  # type: ignore[arg-type]  # an app, as Starlette allows

    return app
