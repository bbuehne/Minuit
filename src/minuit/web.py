"""What every page and API route shares: who may see which project, how a page is rendered,
and the lookups more than one route needs. The routes themselves are in pages_project.py
(one project), pages_across.py (all projects) and api.py (JSON, the live stream and the
app's own files); app.py puts them together.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from minuit import feedview, roadmap, tour, views
from minuit.access import anonymous_access_warning
from minuit.eponine import EponineClient
from minuit.monitor import ProjectMonitor
from minuit.registry import Config, ProjectProblem

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"
RECENT_EVENTS = 15
ATTENTION_EVENTS = 2000  # recent events scanned for the attention strip
PEOPLE_SCAN = 5000  # per project, events in the people window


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


@pass_context
def issue_url(context, route: str, slug: str, issue_id: str) -> str:
    """URL of one of an issue's routes. An id is whatever the tracker's data says, and url_for
    fails on one with a slash in it, which would take down every page that lists the issue."""
    url = str(context["request"].url_for(route, slug=slug, issue_id="__ID__"))
    return url.replace("__ID__", quote(str(issue_id), safe="") or "-")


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


# To a reader elsewhere, of a project Minuit can't watch: the reason can name a folder.
SEE_IT_THERE = "whoever runs Minuit can see why on that computer"


def without_folder(text: str, *folders: str) -> str:
    """The text without a project's folders, however they are written."""
    forms = {form for f in folders if f for form in (f, f.replace("\\", "/"), f.replace("\\", "\\\\"))}
    if not forms:
        return text
    pattern = "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
    return re.sub(pattern, "the project's folder", text, flags=re.IGNORECASE)


class Web:
    """One app's shared request helpers.

    A request from elsewhere sees only the projects whose `readers` include it
    (registry.Project.readable_by); one on this computer sees them all. Every
    route that shows a project, its events or its name goes through these, and
    a project the reader may not see answers 404, as if it did not exist.

    They read the app's own state, not request.app: the connector at /mcp is an app of
    its own, mounted as a route, and its requests carry that app.
    """

    def __init__(self, app: FastAPI, watch_config: Path | None):
        self.app = app
        self.watch_config = watch_config
        self.templates = Jinja2Templates(directory=TEMPLATES_DIR)
        self.templates.env.globals["asset"] = asset
        self.templates.env.globals["issue_url"] = issue_url
        self.templates.env.globals["pwa"] = pwa
        self.templates.env.globals["ago"] = feedview.ago
        self.templates.env.globals["read_time"] = feedview.when
        self.templates.env.globals["planned"] = feedview.planned
        self.templates.env.globals["anonymous_access"] = anonymous_access

    def visible(self, request: Request) -> dict[str, ProjectMonitor]:
        monitors = getattr(self.app.state, "monitors", {})
        if not getattr(request.state, "remote", True):  # set by AccessGuard; fail closed without it
            return monitors
        user = getattr(request.state, "user", None)
        return {slug: m for slug, m in monitors.items() if m.project.readable_by(user)}

    def only(self, request: Request) -> set[str] | None:
        """The projects a reader may see, for the event store; None on this computer: all of them.

        A request from elsewhere always gets the list, even when it sees every project now
        watched: the store also holds the history of projects that are not (removed, or left
        out because they can't be read), and nothing then says who may read it."""
        return set(self.visible(request)) if getattr(request.state, "remote", True) else None

    def problems(self, request: Request) -> list[ProjectProblem]:
        """Projects in config.toml that Minuit can't watch, as far as this reader may know of them."""
        found = getattr(self.app.state, "config", Config()).problems
        if not getattr(request.state, "remote", True):
            return list(found)
        user = getattr(request.state, "user", None)
        return [replace(p, message=SEE_IT_THERE) for p in found if p.readable_by(user)]

    def eponine_for(self, request: Request) -> EponineClient | None:
        """The owner's Eponine queue, if it is on and this reader may see it. From elsewhere only
        those [eponine] readers names may: the items are one person's own questions, so seeing a
        project isn't enough."""
        client = getattr(self.app.state, "eponine", None)
        if client is None or client.settings is None:
            return None
        if not getattr(request.state, "remote", True):
            return client
        return client if client.settings.readable_by(getattr(request.state, "user", None)) else None

    def config_problem(self, request: Request) -> str | None:
        """The config error, or, for a request from elsewhere, only that there is one: the
        message can name a folder, or a project that reader may not see."""
        error = getattr(request.app.state, "config_error", None)
        if error and getattr(request.state, "remote", True):
            return "Minuit's config.toml has a problem. Whoever runs Minuit can see it on that computer."
        return error

    def config_for(self, request: Request) -> Config:
        """The running settings, with only the projects this reader may know of. Goes by each
        project's readers, not by which are being watched: one that failed to start is in the
        settings but not among the monitors."""
        cfg = self.app.state.config
        if not getattr(request.state, "remote", True):
            return cfg
        user = getattr(request.state, "user", None)
        return replace(cfg, projects=tuple(p for p in cfg.projects if p.readable_by(user)),
                       problems=tuple(p for p in cfg.problems if p.readable_by(user)))

    def summaries(self, request: Request) -> list[dict]:
        return [self.summary(request, m) for m in self.visible(request).values()]

    def summary(self, request: Request, m: ProjectMonitor) -> dict:
        """What this reader may know of a project's state."""
        return self.for_reader(request, m.summary())

    def for_reader(self, request: Request, summary: dict) -> dict:
        """A project's summary (ProjectMonitor.summary); from elsewhere, without its folders on this
        computer, which an error or a warning can name too."""
        if not getattr(request.state, "remote", True):
            return summary
        folders = (summary.get("path", ""), summary.get("root", ""))
        error = summary.get("error")
        return {**{k: v for k, v in summary.items() if k not in ("path", "root")},
                "error": without_folder(error, *folders) if error else error,
                "warnings": [without_folder(text, *folders) for text in summary.get("warnings", [])]}

    async def recent_events(self, request: Request) -> list[dict]:
        return await asyncio.to_thread(request.app.state.store.events, None, None, RECENT_EVENTS, None, self.only(request))

    def event_days(self, request: Request, events: list) -> list[feedview.Day]:
        """Stored events as the sentences and blocks every change list shows."""
        monitors = self.visible(request)
        graphs = {slug: m.graph for slug, m in monitors.items() if m.graph is not None}
        names = {slug: m.project.name for slug, m in monitors.items()}
        return feedview.feed_days(events, graphs, names)

    # Each page has a full template and a fragment ("_name.html"). With
    # ?partial=1 only the fragment is rendered; live.js re-fetches it whenever
    # the stream reports a change.

    def page(self, request: Request, name: str, context: dict) -> HTMLResponse:
        # HTMX (filter and search forms) also asks for just the fragment. The same
        # URL then answers two ways, so caches must key on the header too.
        partial = request.query_params.get("partial") == "1" or request.headers.get("hx-request") == "true"
        response = self.templates.TemplateResponse(request, f"_{name}.html" if partial else f"{name}.html", context)
        response.headers["Vary"] = "HX-Request"
        return response

    def monitor_for(self, request: Request, slug: str) -> ProjectMonitor:
        monitor = self.visible(request).get(slug)
        if monitor is None:
            raise HTTPException(404, f"no project {slug!r}")
        if monitor.graph is None:
            raise NoDataYet(monitor)
        return monitor

    async def project_events(self, request: Request, slug: str, limit: int = ATTENTION_EVENTS) -> list[dict]:
        return await asyncio.to_thread(request.app.state.store.events, slug, None, limit)

    async def project_item(self, request: Request, m: ProjectMonitor, full: bool) -> dict:
        item = self.summary(request, m)
        eponine = self.eponine_for(request)
        item["waiting"] = eponine.waiting(m.project.root) if eponine else None
        if m.graph is not None:
            events = await self.project_events(request, m.slug)
            item["attention"] = views.attention(m.graph, events, m.project.stale_minutes)
            item["dash"] = views.dashboard(m.graph)
            record = m.roadmap()
            if record is not None:
                item["roadmap"] = roadmap.view(record, m.graph, views.epics(m.graph, include_closed=True))
            if full:
                item["epics"] = views.epics(m.graph)
                item["gates"] = views.gates(m.graph, m.project.gate_label)
        return item

    async def people_data(self, request: Request) -> dict:
        """The people view over the projects this reader may see (views.people)."""
        cutoff = (datetime.now(UTC) - views.PEOPLE_WINDOW).isoformat(timespec="microseconds")
        sources = []
        for slug, m in list(self.visible(request).items()):
            if m.graph is None:
                continue
            events = await asyncio.to_thread(self.app.state.store.events, slug, None, PEOPLE_SCAN, None, None, cutoff)
            sources.append(views.PeopleSource(slug=slug, name=m.project.name, graph=m.graph, events=events,
                                              stale_minutes=m.project.stale_minutes,
                                              truncated=len(events) >= PEOPLE_SCAN))
        return views.people(sources)

    async def feature_tour(self, request: Request, project_id: str | None = None) -> tour.Tour:
        """Which optional features are in use and which others fit, from what Minuit already holds."""
        state = request.app.state
        shown = self.visible(request)
        store = state.store
        facts = []
        for slug, m in shown.items():
            if project_id is not None and m.project.project_id != project_id:
                continue
            counts = await asyncio.to_thread(store.actor_counts, slug)
            facts.append(tour.ProjectFacts(name=m.project.name, project=m.project, graph=m.graph,
                                           has_roadmap=m.roadmap() is not None, actor_counts=counts))
        result = tour.tour(self.config_for(request), facts, state.listen_host)
        # The owner's own queue: whether it is on is for those who may see it.
        if getattr(request.state, "remote", True) and self.eponine_for(request) is None:
            result = result.without("eponine")
        if getattr(request.state, "remote", True):  # shown on this computer only, as on the settings page
            result = result.without("issue_lists").without("folio")
        return result
