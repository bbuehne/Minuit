"""The routes that are not pages: JSON, the live stream, health, and the installable app's files."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterable
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent

from minuit import views
from minuit.access import LEEWAY_SECONDS
from minuit.bd import BdError
from minuit.web import STATIC_DIR, Web, pwa_enabled, without_folder

# Missed events replayed to a reconnecting browser; beyond this it is told to reload.
REPLAY_LIMIT = 500
# How long a live stream to another device lasts at most. The page then reconnects by itself,
# and the sign-in in front of Minuit and Minuit's own check see it again.
REMOTE_STREAM_SECONDS = 30 * 60
MAX_EVENT_ID = 2**63 - 1  # the largest number SQLite takes


def _event_id(text: str | None) -> int | None:
    if not text or len(text) > 19 or not (text.isascii() and text.isdigit()):
        return None
    return min(int(text), MAX_EVENT_ID)


def add_routes(app: FastAPI, web: Web) -> None:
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
        monitors = web.visible(request)
        return {
            "status": "ok",
            "version": app.version,
            "config_error": web.config_problem(request),
            "projects": {slug: {"stale": m.status.stale, "loading": m.status.loading} for slug, m in monitors.items()},
            "not_watched": {p.slug: p.message for p in web.problems(request)},
        }

    @app.get("/api/projects")
    async def api_projects(request: Request) -> list[dict]:
        return web.summaries(request)

    @app.get("/api/status")
    async def api_status(request: Request) -> list[dict]:
        """A few numbers per project, for a status line such as the companion mod's:
        in progress, ready, blocked, quiet too long, and the current milestone."""
        out = []
        for slug, m in list(web.visible(request).items()):
            item: dict = {"slug": slug, "name": m.project.name, "project_id": m.project.project_id,
                          "url": f"/p/{slug}", "stale": m.status.stale, "loading": m.status.loading}
            if m.graph is not None:
                attention = views.attention(m.graph, await web.project_events(request, slug), m.project.stale_minutes)
                item.update(views.status_line(m.graph, m.counts(), attention))
            out.append(item)
        return out

    @app.get("/api/tour")
    async def api_tour(request: Request, project_id: str | None = None) -> dict:
        """The feature tour, for the companion mod's /minuit tour; project_id limits it to one beads project."""
        result = await web.feature_tour(request, project_id)
        return {"projects": sorted({p for x in result.in_use + result.suggested + result.available
                                    for p in x.projects}), **result.as_dict()}

    @app.get("/api/projects/{slug}/events")
    async def api_events(request: Request, slug: str, after: Annotated[int | None, Query(ge=0, le=MAX_EVENT_ID)] = None,
                         limit: int = 200) -> list[dict]:
        """The newest changes, newest first. With `after`, the ones stored after that id, oldest
        first: to read on, ask again with the last id received."""
        if slug not in web.visible(request):
            raise HTTPException(404, f"no project {slug!r}")
        limit = max(1, min(limit, 1000))
        return await asyncio.to_thread(request.app.state.store.events, slug, after, limit)

    @app.get("/api/stream", response_class=EventSourceResponse)
    async def stream(
        request: Request, last_event_id: Annotated[str | None, Header()] = None
    ) -> AsyncIterable[ServerSentEvent]:
        """Live updates. FastAPI adds a `: ping` comment after 15 s of silence,
        inside the 30 s the design requires for Cloudflare (which drops idle
        connections after about 100 s).

        A stream to another device ends when its sign-in runs out, when [auth] changes, or
        after REMOTE_STREAM_SECONDS: the sign-in is only checked when a request arrives, and
        a stream could otherwise outlive it by days."""
        state = request.app.state
        remote = getattr(request.state, "remote", True)
        auth = state.auth_gate.auth
        ends: float | None = None  # on time.monotonic's clock
        if remote:
            lasts: float = REMOTE_STREAM_SECONDS
            expires = getattr(request.state, "expires", None)
            if expires is not None:
                lasts = min(lasts, expires + LEEWAY_SECONDS - time.time())
            ends = time.monotonic() + lasts
        async with state.hub.subscribe() as queue:
            yield ServerSentEvent(comment="minuit live stream", retry=3000)
            last_id = _event_id(last_event_id)
            if last_id is not None:
                missed = await asyncio.to_thread(state.store.events, None, last_id, REPLAY_LIMIT + 1,
                                                 None, web.only(request))
                if len(missed) > REPLAY_LIMIT:
                    yield ServerSentEvent(data={"type": "resync"}, event="resync")
                elif missed:
                    yield ServerSentEvent(data={"type": "events", "events": missed}, event="events",
                                          id=str(missed[-1]["id"]))
            for summary in web.summaries(request):
                yield ServerSentEvent(data={"type": "status", "project": summary["slug"], "status": summary},
                                      event="status")
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), None if ends is None else ends - time.monotonic())
                except TimeoutError:
                    return
                if remote and state.auth_gate.auth != auth:
                    return
                if "project" in message and message["project"] not in web.visible(request):
                    continue  # another team's project (checked each time: readers can change)
                kind = message.get("type", "message")
                if kind == "status":
                    message = {**message, "status": web.for_reader(request, message["status"])}
                if kind == "waiting" and web.eponine_for(request) is None:
                    continue  # someone else's queue
                event_id = None
                if kind == "events" and message.get("events"):
                    event_id = str(max(e["id"] for e in message["events"]))
                yield ServerSentEvent(data=message, event=kind, id=event_id)

    # -- issue JSON ---------------------------------------------------------------

    @app.get("/api/projects/{slug}/issues/{issue_id}")
    async def api_issue(request: Request, slug: str, issue_id: str) -> dict:
        m = web.monitor_for(request, slug)
        detail = views.issue_detail(m.loaded_graph, issue_id)
        if detail is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        return detail

    @app.get("/api/projects/{slug}/graph/{issue_id}")
    async def api_graph(
        request: Request, slug: str, issue_id: str, closed: bool = False, expand: bool = False,
    ) -> dict:
        """The explorer as nodes and edges, for a graph view."""
        m = web.monitor_for(request, slug)
        data = views.explorer(m.loaded_graph, issue_id, m.project.gate_label, include_closed=closed, expand=expand)
        if data is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        return {"issue": data["issue"], "critical_path": [c["id"] for c in data["critical_path"]],
                **views.explorer_graph(data)}

    @app.get("/api/projects/{slug}/issues/{issue_id}/raw")
    async def api_issue_raw(request: Request, slug: str, issue_id: str):
        """bd show <id> --json, fetched only when the panel opens. Only ids bd already
        reported are passed to bd, so nothing from the URL can become a bd option."""
        m = web.monitor_for(request, slug)
        if issue_id not in m.loaded_graph.issues or issue_id.startswith("-"):
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        try:
            return await asyncio.to_thread(m.runner.show, issue_id)
        except BdError as exc:
            remote = getattr(request.state, "remote", True)
            raise HTTPException(502, without_folder(str(exc), str(m.project.path), m.project.root) if remote else str(exc)) from exc
