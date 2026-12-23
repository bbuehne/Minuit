"""The FastAPI application: what starts and stops with it, and its parts put together.

The routes are in pages_project.py, pages_across.py and api.py; what they share is in web.py.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from fastapi import FastAPI

from minuit import api, connector, pages_across, pages_project
from minuit.access import AccessGuard, anonymous_access_warning, gate_for
from minuit.eponine import KEY_FILE, EponineClient
from minuit.hub import Hub
from minuit.issuelists import KEY_FILE as LISTS_KEY_FILE
from minuit.issuelists import RECORD_FILE, ListPublisher
from minuit.openfile import FileOpener
from minuit.projects import Projects, file_digest
from minuit.projects import watch_config as watch_config_file
from minuit.registry import (
    DEFAULT_HOST,
    Config,
    RegistryError,
    default_config_path,
    is_loopback,
    load_config,
    network_anonymity_problem,
)
from minuit.store import Store
from minuit.web import STATIC_DIR, Static, Web

log = logging.getLogger("minuit")


def warn_if_anonymous(config: Config, network: bool) -> None:
    warning = anonymous_access_warning(config.auth, network)
    if warning:
        log.warning("%s Set required = true under [auth] in config.toml to require a sign-in.", warning)


def create_app(config: Config | None = None, watch_config: Path | None = None,
               listen_host: str = DEFAULT_HOST, proxy_port: int | None = None) -> FastAPI:
    """Build the app. Nothing here calls a mutating bd command. One route does something on
    this computer, when it is turned on: asking Folio to open a file (minuit.openfile).

    With no config given, the registry file is read at startup. A broken
    config does not stop the server: the page shows the error instead.

    watch_config names the registry file to follow while running (see
    minuit.projects); with no config given it defaults to the registry file.
    A config passed in without watch_config (as tests do) is fixed.

    listen_host is the address the server listens on. When other computers can
    reach it, a request counts as local only from a loopback address, and [auth]
    settings that would let them in without signing in are refused unless
    allow_anonymous_on_network says so (registry.network_anonymity_problem).

    proxy_port is the second port the server listens on, if any: every request
    that arrives there counts as coming from elsewhere (minuit.access).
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
        app.state.auth_gate = gate_for(cfg.auth, network, proxy_port)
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
        lists = ListPublisher(cfg.data_dir / LISTS_KEY_FILE, cfg.data_dir / RECORD_FILE,
                              monitors=lambda: list(projects.monitors.values()))
        app.state.issue_lists = lists
        await lists.apply(cfg)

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
                if new.proxy_port != app.state.config.proxy_port:
                    log.warning("proxy_port changed to %s in the config; restart Minuit to use it", new.proxy_port)
                if new.auth != app.state.config.auth:
                    warn_if_anonymous(new, network)
                app.state.config = new
                app.state.config_loaded_at = datetime.now(UTC)
                app.state.auth_gate = gate_for(new.auth, network, proxy_port)
                app.state.config_error = await projects.apply(new)
                await eponine.apply(new.eponine)
                await lists.apply(new)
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
            await lists.stop()
            await eponine.stop()
            await projects.stop()
            store.close()

    app = FastAPI(title="Minuit", version=version("minuit"), lifespan=lifespan,
                  # FastAPI's own API pages load scripts from another site, and nothing uses them.
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub = hub
    app.state.network = network
    app.state.listen_host = listen_host
    app.state.proxy_port = proxy_port
    app.state.opener = FileOpener()
    # set at startup from [auth]; until then remote requests are refused
    app.state.auth_gate = gate_for(Config().auth, network, proxy_port)
    app.add_middleware(AccessGuard, gate=lambda: app.state.auth_gate)

    app.mount("/static", Static(directory=STATIC_DIR), name="static")
    web = Web(app, watch_config)
    api.add_routes(app, web)
    pages_project.add_routes(app, web)
    pages_across.add_routes(app, web)

    # -- the MCP connector ------------------------------------------------------------
    # Read-only tools over the same data and readers rule (minuit.connector). Its app is a
    # route, not a mount, so it answers at /mcp itself rather than redirecting to /mcp/.

    mcp_server, mcp_app = connector.build(connector.Reader(
        visible=web.visible, only=web.only, problems=web.problems, summary=web.summary, people=web.people_data,
        store=lambda: app.state.store))
    app.add_route(connector.PATH, mcp_app, include_in_schema=False)  # type: ignore[arg-type]  # an app, as Starlette allows

    return app
