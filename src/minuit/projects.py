"""The set of watched projects, kept in step with the registry file while Minuit runs.

Minuit reads config.toml at startup and then checks it every few seconds, so a
project added or removed there (by hand, or by the companion mod's
`/minuit register`) is picked up without a restart.

- Only the projects that changed are touched: an added project gets a monitor,
  a removed one has its monitor stopped, and a changed one (path, layers, or the
  bd executable) gets a fresh monitor. The rest keep running undisturbed.
- Neither waits for bd: a new monitor shows its stored data and loads in the background.
- A project whose entry can't be used (its repo is missing or offline, or the entry has
  a mistake) is left out, and tried again on a timer; the others are watched as usual.
- A file that fails to load, or goes missing, changes nothing: the projects already watched stay,
  and the error is shown on the overview until the file is fixed.
- [access] is applied as soon as it loads. The port is read only at startup;
  a change to it is logged and takes effect at the next restart.
- A removed project's history stays in the store, so registering it again
  continues where it left off, also under another name (Store.claim).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from minuit.bd import BdError, BdRunner, resolve_bd
from minuit.monitor import ProjectMonitor
from minuit.registry import Config, Project, RegistryError, load_config, mirrors_root
from minuit.store import Store

log = logging.getLogger("minuit.projects")

CONFIG_POLL_S = 2.0
# How often to look again at projects that could not be loaded. Not every poll: a path on
# an offline network drive can take many seconds to answer.
PROBLEM_RETRY_S = 60.0
TRIM_EVERY_S = 3600.0  # how often changes older than history_days are deleted
LISTEN_EVERY_S = 60.0  # how often to look for a project whose checks have gone quiet

Publish = Callable[[dict[str, Any]], None]
MonitorFactory = Callable[[Project, Path], ProjectMonitor]


class Projects:
    """Owns one ProjectMonitor per configured project."""

    def __init__(self, store: Store, publish: Publish, heartbeat_dir: Path,
                 make_monitor: MonitorFactory | None = None):
        self.store = store
        self.publish = publish
        self.heartbeat_dir = heartbeat_dir
        self.monitors: dict[str, ProjectMonitor] = {}  # by slug; routes read this dict
        self._bd: dict[str, Path] = {}  # the bd each monitor was started with
        self._make = make_monitor or self._default_monitor
        self._lock = asyncio.Lock()
        self._trim_at = 0.0  # when to look for old history next (time.monotonic)

    def _default_monitor(self, project: Project, bd: Path) -> ProjectMonitor:
        mirror_root = mirrors_root() if project.remote else None  # the only place bd may write
        return ProjectMonitor(project, self.store, BdRunner(project.path, bd, mirror_root=mirror_root), self.publish,
                              heartbeat_dir=self.heartbeat_dir,
                              roadmap_dir=self.heartbeat_dir.parent / "roadmaps")

    async def apply(self, config: Config) -> str | None:
        """Make the running monitors match `config`. Returns an error to show, or None."""
        async with self._lock:
            if self.store.history_days != config.history_days:
                self.store.history_days = config.history_days
                self._trim_at = 0.0
            self.store.registered = {**{p.slug: None for p in config.problems},
                                     **{p.slug: p.project_id or None for p in config.projects}}
            bd: Path | None = None
            error = None
            if config.projects:
                try:
                    bd = resolve_bd(config.bd)
                except BdError as exc:
                    error = str(exc)
            wanted = {p.slug: p for p in config.projects} if bd is not None else {}

            for slug in [s for s in self.monitors if s not in wanted or self._changed(s, wanted[s], bd)]:
                monitor = self.monitors.pop(slug)
                self._bd.pop(slug, None)
                await monitor.stop()
                log.info("stopped watching %s", slug)

            added = [p for slug, p in wanted.items() if slug not in self.monitors]
            started = [self._make(p, bd) for p in added]  # type: ignore[arg-type]
            results = await asyncio.gather(*(m.start() for m in started), return_exceptions=True)
            for m, result in zip(started, results, strict=True):
                if isinstance(result, BaseException):  # one project never stops the others, or Minuit
                    log.error("could not start watching %s", m.slug, exc_info=result)
                    error = f"could not start watching {m.project.name}: {type(result).__name__}: {result}"
                    await m.stop()
                    continue
                self.monitors[m.slug] = m
                self._bd[m.slug] = bd  # type: ignore[assignment]
                log.info("watching %s at %s", m.slug, m.project.path)
            # Keep the config's order on the overview.
            order = list(wanted)
            ordered = sorted(self.monitors.items(), key=lambda kv: order.index(kv[0]))
            self.monitors.clear()
            self.monitors.update(ordered)
            return error

    async def _trim_history(self) -> None:
        if time.monotonic() < self._trim_at:
            return
        self._trim_at = time.monotonic() + TRIM_EVERY_S
        try:
            removed = await asyncio.to_thread(self.store.trim_history)
        except Exception:  # housekeeping: tried again in an hour
            log.exception("cannot delete old history")
            return
        if removed:
            log.info("deleted %d changes older than %s days", removed, self.store.history_days)

    async def listen(self, stop: asyncio.Event) -> None:
        """Until `stop`: look for projects that have gone quiet (ProjectMonitor.listen), and
        delete history older than history_days."""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=LISTEN_EVERY_S)
                return
            except TimeoutError:
                pass
            await self._trim_history()
            for monitor in list(self.monitors.values()):
                try:
                    monitor.listen()
                except Exception:  # looking after the others goes on
                    log.exception("cannot tell whether %s is still being checked", monitor.slug)

    def _changed(self, slug: str, project: Project, bd: Path | None) -> bool:
        return self.monitors[slug].project != project or self._bd.get(slug) != bd

    async def stop(self) -> None:
        async with self._lock:
            await asyncio.gather(*(m.stop() for m in self.monitors.values()))
            self.monitors.clear()
            self._bd.clear()


def file_digest(path: Path) -> str | None:
    """A digest of the file's bytes, or None when it does not exist or cannot be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


async def watch_config(path: Path, on_change: Callable[[Config | None, str | None], Any],
                       stop: asyncio.Event, poll_s: float | None = None,
                       initial: str | None = None, current: Config | None = None) -> None:
    """Call on_change(config, None) or on_change(None, error) each time the file's content changes.

    Polling a small file every couple of seconds is simpler than file
    notifications here: editors and the mod replace the file in different ways
    (write in place, write a temp file and rename), and a poll sees them all.

    `current` is the config already loaded. While the last one loaded has projects that
    could not be read (Config.problems), it is loaded again every PROBLEM_RETRY_S, so a
    repo that comes back is watched without anyone touching the file.
    """
    retry_at = time.monotonic() + PROBLEM_RETRY_S
    seen = initial if initial is not None else await asyncio.to_thread(file_digest, path)
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_s if poll_s is not None else CONFIG_POLL_S)
            return
        except TimeoutError:
            pass
        digest = await asyncio.to_thread(file_digest, path)
        if digest == seen:
            if current is not None and current.problems and time.monotonic() >= retry_at:
                current = await _look_again(path, current, on_change)
                retry_at = time.monotonic() + PROBLEM_RETRY_S
            continue
        seen = digest
        if digest is None:
            # Gone, or locked mid-save by an editor that replaces the file:
            # keep watching what we have until it is back.
            log.warning("config file %s is missing or unreadable; keeping the current projects", path)
            continue
        try:
            config = await asyncio.to_thread(load_config, path)
        except RegistryError as exc:
            log.warning("config not applied: %s", exc)
            await on_change(None, str(exc))
            continue
        current, retry_at = config, time.monotonic() + PROBLEM_RETRY_S
        log.info("config changed: %d project(s)", len(config.projects))
        await _apply(path, config, on_change)


async def _apply(path: Path, config: Config, on_change: Callable[[Config | None, str | None], Any]) -> None:
    for problem in config.problems:
        log.warning("not watching %s: %s", problem.name, problem.message)
    try:
        await on_change(config, None)
    except Exception as exc:  # keep following the file: the next save may put it right
        log.exception("could not apply the config")
        await on_change(None, f"could not apply {path}: {type(exc).__name__}: {exc}")


async def _look_again(path: Path, current: Config,
                      on_change: Callable[[Config | None, str | None], Any]) -> Config:
    """Load an unchanged file again, for the projects that could not be read last time."""
    try:
        config = await asyncio.to_thread(load_config, path)
    except RegistryError:
        return current  # the file changed just now; the next poll reports it
    if config != current:
        log.info("projects that can be read changed: now %d", len(config.projects))
        await _apply(path, config, on_change)
    return config
