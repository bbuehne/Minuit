"""The pages of one project: the overview that lists them all, a project, its board,
insights, issues and explorer.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from minuit import charts, insights, views
from minuit.files import NamedFile, find_file, named_files
from minuit.openfile import FileOpener
from minuit.registry import Project
from minuit.web import RECENT_EVENTS, NoDataYet, Web

BOARD_COLUMNS = [("ready", "Ready"), ("in_progress", "In progress"), ("blocked", "Blocked"),
                 ("deferred", "Deferred"), ("closed", "Closed (recent)")]


def file_folders(project: Project) -> list[Path]:
    """Where a project's files are looked for: the registered folder, then the repository's root."""
    return [project.path, *([Path(project.root)] if project.root else [])]


def add_routes(app: FastAPI, web: Web) -> None:
    @app.exception_handler(NoDataYet)
    async def no_data_yet(request: Request, exc: NoDataYet) -> Response:
        """A project Minuit has never read: JSON for the API; elsewhere a page that opens the
        one asked for as soon as there is data (live.js, data-waits)."""
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, 503)
        response = web.page(request, "loading", {"project": web.summary(request, exc.monitor)})
        response.status_code = 503
        return response

    @app.get("/", response_class=HTMLResponse)
    async def overview(request: Request, q: str = "", show: str = "all", group: str = "") -> HTMLResponse:
        """Every project as one row, filtered by name and by what it needs; details on /p/{slug}."""
        state = request.app.state
        items = [await web.project_item(request, m, full=False) for m in list(web.visible(request).values())]
        return web.page(request, "overview", {
            "projects": views.project_list(items, q.strip(), show, group),
            "no_group": views.NO_GROUP,
            "shows": views.PROJECT_SHOWS,
            "event_days": web.event_days(request, await web.recent_events(request)),
            "config_error": web.config_problem(request),
            "history_problem": getattr(state, "history_problem", None),
            "problems": web.problems(request),
            "eponine": web.eponine_for(request),
            "config_source": state.config.source,
        })

    @app.get("/p/{slug}", response_class=HTMLResponse)
    async def project_page(request: Request, slug: str) -> HTMLResponse:
        m = web.visible(request).get(slug)
        if m is None:
            raise HTTPException(404, f"no project {slug!r}")
        return web.page(request, "project", {
            "p": await web.project_item(request, m, full=True),
            "eponine": web.eponine_for(request),
            "project": web.summary(request, m),
            "event_days": web.event_days(request, await asyncio.to_thread(
                request.app.state.store.events, slug, None, RECENT_EVENTS)),
        })

    @app.get("/p/{slug}/board", response_class=HTMLResponse)
    async def board_page(request: Request, slug: str) -> HTMLResponse:
        m = web.monitor_for(request, slug)
        b = views.board(m.loaded_graph, m.project.lane_prefixes)
        return web.page(request, "board", {"project": web.summary(request, m), "board": b, "columns": BOARD_COLUMNS})

    @app.get("/p/{slug}/insights", response_class=HTMLResponse)
    async def insights_page(request: Request, slug: str, range: str = insights.DEFAULT_RANGE) -> HTMLResponse:
        """How the project grows and how work gets done (docs/design.md, Project insights)."""
        m = web.monitor_for(request, slug)
        status_events = await asyncio.to_thread(request.app.state.store.status_events, slug)
        data = insights.insights(m.loaded_graph, status_events, range_key=range, dismissed_label=m.project.dismissed_label)
        return web.page(request, "insights", {"project": web.summary(request, m), "data": data, "charts": charts.for_insights(data)})

    @app.get("/p/{slug}/issues/{issue_id}", response_class=HTMLResponse)
    async def issue_page(request: Request, slug: str, issue_id: str) -> HTMLResponse:
        m = web.monitor_for(request, slug)
        detail = views.issue_detail(m.loaded_graph, issue_id)
        if detail is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        events = await asyncio.to_thread(request.app.state.store.events, slug, None, 200, issue_id)
        comments = views.comments(await m.comments(issue_id))
        files: list[NamedFile] = []
        if not getattr(request.state, "remote", True) and not m.project.remote:
            # Only on this computer, where the files are. A mirror has none.
            texts = [*(detail[k] for k in ("title", "description", "design", "acceptance_criteria", "notes",
                                           "close_reason", "spec_id")),
                     *(c["text"] for c in comments or [])]
            files = await asyncio.to_thread(named_files, file_folders(m.project), texts)
        opener: FileOpener = request.app.state.opener
        # The proof a click on Open in Folio must carry, per file; none when the button isn't offered.
        keys = {f.name: opener.key(slug, f.name) for f in files} if opener.offered(request, m.project) else {}
        return web.page(request, "issue", {"project": web.summary(request, m), "issue": detail, "files": files, "open_keys": keys,
                                      "event_days": web.event_days(request, events), "comments": comments})

    @app.post("/p/{slug}/open-in-folio")
    async def open_in_folio(request: Request, slug: str, name: str = "") -> JSONResponse:
        """Ask the Folio on this computer to open a file whose button Minuit showed (minuit.openfile).
        The only route that does anything; it changes no beads."""
        opener: FileOpener = request.app.state.opener
        m = web.visible(request).get(slug)
        if m is None or not opener.offered(request, m.project):
            raise HTTPException(404, "not found")
        if not opener.from_own_page(request, slug, name):
            raise HTTPException(403, "This page is from before Minuit restarted, or isn't Minuit's. Reload it and try again.")
        file = await asyncio.to_thread(find_file, file_folders(m.project), name)
        if file is None:
            return JSONResponse({"asked": False, "message": "The file is no longer there."})
        asked, message = await opener.ask(request.app.state.config.folio, file, m.project.root)
        return JSONResponse({"asked": asked, "message": message})

    @app.get("/p/{slug}/explore/{issue_id}", response_class=HTMLResponse)
    async def explore_page(
        request: Request, slug: str, issue_id: str, closed: bool = False, expand: bool = False,
    ) -> HTMLResponse:
        m = web.monitor_for(request, slug)
        data = views.explorer(m.loaded_graph, issue_id, m.project.gate_label, include_closed=closed, expand=expand)
        if data is None:
            raise HTTPException(404, f"no issue {issue_id!r} in {slug!r}")
        # Re-centring on another issue keeps the toggles.
        flags = [f for f, on in (("closed=1", closed), ("expand=1", expand)) if on]
        ex_query = "?" + "&".join(flags) if flags else ""
        return web.page(request, "explore", {"project": web.summary(request, m), "ex": data, "ex_query": ex_query})
