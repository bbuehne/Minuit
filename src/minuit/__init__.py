"""Minuit: a live, read-only monitor for beads (bd) issue trackers."""

import errno
import logging
import os
import socket

import uvicorn

from minuit import logfile
from minuit.app import create_app
from minuit.registry import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    RegistryError,
    default_config_path,
    default_home,
    load_config,
)

__all__ = ["create_app", "main"]


def port_from(value: str | None, configured: int) -> int:
    """MINUIT_PORT if it is set, else the configured port. Stops with a plain message when it
    isn't a port: listening somewhere else would look as if Minuit had not started."""
    if value is None or not value.strip():
        return configured
    text = value.strip()
    if not (text.isascii() and text.isdigit() and 0 < int(text) < 65536):
        raise SystemExit(f"MINUIT_PORT must be a number from 1 to 65535, not {value!r}")
    return int(text)


def listen_on(host: str, port: int) -> list[socket.socket]:
    """Sockets listening on every address host stands for, as uvicorn opens them by itself."""
    sockets: list[socket.socket] = []
    missing: OSError | None = None
    try:
        for family, _, _, _, address in dict.fromkeys(
                socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)):
            try:
                sockets.append(socket.create_server(address[:2], family=family, backlog=2048))
            except OSError as exc:
                if exc.errno != errno.EADDRNOTAVAIL:
                    raise
                missing = exc  # localhost also stands for ::1, which a computer without IPv6 lacks
        if missing and not sockets:
            raise missing
    except OSError:
        for opened in sockets:
            opened.close()
        raise
    return sockets


def open_port(host: str, port: int, setting: str) -> list[socket.socket]:
    """listen_on, or stop with one line that names the setting to change."""
    try:
        return listen_on(host, port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            logging.getLogger("minuit").error(
                "Minuit can't start: another program already uses port %d on %s (%s). It may be another copy "
                "of Minuit. Stop that program, or give Minuit another port.", port, host, setting)
        else:
            logging.getLogger("minuit").error("Minuit can't start: listening on %s port %d (%s) failed: %s",
                                              host, port, setting, exc)
        raise SystemExit(1) from None


def main() -> None:
    """Run the Minuit server.

    It listens on 127.0.0.1 unless config.toml sets `host` (docs/configuration.md#host).
    A config Minuit cannot load means 127.0.0.1: the page then shows the problem,
    and nothing is open to the network by mistake. The port comes from MINUIT_PORT,
    then the config file, then the default. The log goes to the console and to
    minuit.log in Minuit's folder (minuit.logfile).
    """
    logging.basicConfig(level=logging.INFO, format=logfile.FORMAT)
    logfile.add(default_home())
    log = logging.getLogger("minuit")
    # watchfiles logs every notification at INFO; bd reads touch the manifest's
    # timestamp constantly, and the monitor already ignores those by content hash.
    logging.getLogger("watchfiles").setLevel(logging.WARNING)
    # The MCP SDK logs every connector request at INFO (session start and end, even stateless).
    logging.getLogger("mcp").setLevel(logging.WARNING)
    try:
        config = load_config()
        port, host, proxy_port = config.port, config.host, config.proxy_port
    except RegistryError as exc:
        config = None  # the app starts anyway and shows the error on its page
        port, host, proxy_port = DEFAULT_PORT, DEFAULT_HOST, None
        log.error("%s; listening on %s only until it is fixed and Minuit restarts", exc, DEFAULT_HOST)
    try:
        port = port_from(os.environ.get("MINUIT_PORT"), port)
        if port == proxy_port:  # a proxy's visitors would then count as this computer, or the other way round
            raise SystemExit(f"MINUIT_PORT is {port}, the same as proxy_port in config.toml; give one of them another port")
    except SystemExit as exc:
        log.error("%s", exc)  # also in the file: started at login, nobody sees the console
        raise
    # Before the app exists, so that a second copy ends without touching the first one's files.
    env = (os.environ.get("MINUIT_PORT") or "").strip()
    sockets = open_port(host, port, "MINUIT_PORT" if env else "port in config.toml")
    if proxy_port is not None:
        sockets += open_port(host, proxy_port, "proxy_port in config.toml")
        log.info("listening on %s port %d, and port %d for a proxy", host, port, proxy_port)
    try:
        # log_config=None: uvicorn's own lines go the same way as Minuit's.
        app = create_app(config, watch_config=default_config_path(), listen_host=host, proxy_port=proxy_port)
        settings = uvicorn.Config(app, host=host, port=port, log_config=None)
        uvicorn.Server(settings).run(sockets=sockets)
    except Exception:
        log.exception("Minuit stopped")
        raise
