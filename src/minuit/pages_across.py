"""The pages that look across projects: feed, people, search, settings and the feature tour."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from minuit import settingsview, views
from minuit.bd import TESTED_BD_VERSIONS, BdError, resolve_bd
from minuit.registry import default_config_path
from minuit.web import Web

FEED_SCAN = 2000
FEED_LIMIT = 300
SEARCH_LIMIT = 200  # results shown per project


def add_routes(app: FastAPI, web: Web) -> None:
    @app.get("/feed", response_class=HTMLResponse)
    async def feed_page(
        request: Request, project: str | None = None, epic: str | None = None,
        label: str | None = None, actor: str | None = None, status: str | None = None,
    ) -> HTMLResponse:
        state = request.app.state
        shown = web.visible(request)
        if project and project not in shown:
            raise HTTPException(404, f"no project {project!r}")
        graphs = {slug: m.graph for slug, m in shown.items() if m.graph is not None}
        raw = await asyncio.to_thread(state.store.events, project or None, None, FEED_SCAN, None, web.only(request))
        if actor:
            # Asked for by name, so their changes count from further back than the scan above.
            theirs = await asyncio.to_thread(state.store.events, project or None, None, FEED_SCAN, None,
                                             web.only(request), None, [actor])
        events = views.filter_events(theirs if actor else raw, graphs, project or None, epic or None, label or None,
                                     actor or None, status or None)
        looked_at = len(theirs if actor else raw)
        statuses = sorted({s for g in graphs.values() for s in views.facets(g)["status"]})
        actors = sorted({e["actor"] for e in raw if e.get("actor")})
        return web.page(request, "feed", {
            "event_days": web.event_days(request, events[:FEED_LIMIT]),
            "shown_limit": FEED_LIMIT if len(events) > FEED_LIMIT else None,
            # The epic, label and status filters look only this far back.
            "scan_limit": FEED_SCAN if looked_at >= FEED_SCAN and (epic or label or status) else None,
            "filters": {"project": project or "", "epic": epic or "", "label": label or "", "actor": actor or "",
                        "status": status or ""},
            "statuses": statuses,
            "projects": [m.summary() for m in shown.values()],
            "actors": actors,
        })

    @app.get("/people", response_class=HTMLResponse)
    async def people_page(request: Request) -> HTMLResponse:
        """Who is on what across projects, what has stalled, what each closed this week."""
        return web.page(request, "people", {"people": await web.people_data(request)})

    @app.get("/people/{name:path}", response_class=HTMLResponse)
    async def person_page(request: Request, name: str) -> HTMLResponse:
        """One person's work, or one agent type's subagents, and their recent changes."""
        data = await web.people_data(request)
        person = data["people"].get(name)
        group = None if person is not None else next(
            (r for r in data["rows"] if r["group"] and r["name"] == name), None)
        if person is None and group is None:
            raise HTTPException(404, f"no one called {name!r} in the last {data['window_days']} days")
        names = {name} if group is None else {m["name"] for m in group["members"]}
        mine = await asyncio.to_thread(request.app.state.store.events, None, None, FEED_LIMIT + 1, None,
                                       web.only(request), None, names)
        return web.page(request, "person", {"person": person, "group": group, "people": data,
                                       "event_days": web.event_days(request, mine[:FEED_LIMIT]),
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
        shown = web.visible(request)
        versions = {m.snapshot.bd_version for m in shown.values()
                    if m.snapshot is not None and m.snapshot.bd_version}
        if len(shown) != len(state.monitors):  # a reader limited to some projects sees only those
            cfg = replace(cfg, projects=tuple(p for p in cfg.projects if p.slug in shown))
        server = request.scope.get("server")
        config_path = web.watch_config or cfg.source or default_config_path()
        data = settingsview.settings_page(
            cfg, config_path=config_path, file_exists=config_path.is_file(),
            loaded_at=getattr(state, "config_loaded_at", None), error=web.config_problem(request),
            problems=web.problems(request), eponine=web.eponine_for(request),
            listening_port=server[1] if server else None,
            listening_host=state.listen_host, bd_path=bd_path, bd_error=bd_error,
            bd_versions=versions, tested_bd_versions=TESTED_BD_VERSIONS, environ=os.environ,
        )
        return web.page(request, "settings", {"settings": data})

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
        shown = web.visible(request)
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
        return web.page(request, "search", {
            "query": query,
            "filters": {"q": q, "project": project, "status": status, "type": issue_type, "priority": priority,
                        "label": label, "assignee": assignee, "actor": actor, "epic": epic, "state": query.state},
            "groups": groups,
            "projects": [m.summary() for m in shown.values()],
            "facets": {k: sorted(v) for k, v in merged.items()},
            "actors": sorted(actors),
        })

    @app.get("/tour", response_class=HTMLResponse)
    async def tour_page(request: Request) -> HTMLResponse:
        return web.page(request, "tour", {"tour": await web.feature_tour(request)})
