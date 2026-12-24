"""Keep one project's view of beads current.

Flow (docs/design.md, How a change flows): the Dolt manifest changes -> wait for
writes to settle -> compare its hash with the last one seen -> ask bd for a
snapshot -> diff it and read new interactions -> store -> publish events.

- Only a changed manifest hash starts a refresh; bd reads (including ours)
  change its timestamp but never its content.
- One refresh at a time per project.
- If the manifest changes while bd is being asked, the snapshot is retaken, so
  ready, blocked and the issue list describe the same moment.
- On failure the last good snapshot stays, marked stale with the error, and the
  refresh is retried with backoff. Nothing half-parsed is ever shown.
- Starting never waits for bd: the snapshot stored last time shows at once, marked as
  not checked yet (Status.loading), and the first refresh runs in the background.
- A fallback re-hashes the manifest every minute without calling bd, in case a
  file notification is missed.
- A project on a shared Dolt server (beads' server mode) has no local file to
  watch. Its signal is the database hash, asked of bd every poll_seconds, and
  actors come from the server's events table instead of interactions.jsonl,
  which only the writer's own folder has (docs/design.md, Shared Dolt server mode).
- A team mirror (a project given by its Dolt remote) is a copy Minuit made
  itself under its mirrors folder. One loop sets it up the first time
  (`bd init --remote`), then pulls every pull_seconds and checks the manifest;
  if the remote cannot be reached, the last data stays, marked stale. Minuit
  never pushes (docs/design.md, Git-synced team mirrors).
- Heartbeats from the companion mod (a local file, never beads data) are
  tailed separately: %USERPROFILE%\\.minuit\\heartbeats\\<project_id>.jsonl.
  The file is rotated when it grows (rename, read the rest, delete), which is
  safe while the mod appends, and heartbeats of issues closed more than a day
  ago are dropped from the store.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from watchfiles import Change, awatch

from minuit import roadmap as roadmap_module
from minuit.bd import TESTED_BD_VERSIONS, BdError, BdRunner, RawSnapshot, keeps_history
from minuit.events import (
    HEARTBEAT,
    HISTORY,
    Event,
    diff,
    from_event_row,
    from_heartbeat,
    from_interaction,
    in_order,
    merge,
    normalise_time,
)
from minuit.events import SERVER as SERVER_TABLE
from minuit.model import Graph, Issue
from minuit.registry import SERVER, Project, usable_project_id
from minuit.signals import SignalError, manifest_hash, manifest_path
from minuit.store import Store, event_dict, read_new_interactions

log = logging.getLogger("minuit.monitor")

HEARTBEAT_ROTATE_BYTES = 256 * 1024
# Every running monitor, so one that rotates a heartbeat file can find the others that
# read the same file: one project registered twice, as a checkout and a mirror
# (minuit-82q). Weak, so a stopped and dropped monitor leaves on its own.
_LIVE: weakref.WeakSet[ProjectMonitor] = weakref.WeakSet()
HEARTBEAT_KEEP_AFTER_CLOSE = timedelta(days=1)
HEARTBEAT_TRIM_EVERY_S = 3600.0
CHECKED_EVERY_S = 30.0  # how often open pages are told of a check that found nothing new
QUIET_AFTER_S = 600.0  # longer than any one refresh, whose bd calls all have time limits
SERVER_EVENTS_BATCH = 500
SERVER_EVENTS_MAX_BATCHES = 20  # per refresh; the rest is read on the next one
HISTORY_MAX_ISSUES = 40  # asked for by name per refresh; past that, changes show without one
# How long before the last snapshot a change may be dated and still be new. On a shared
# server the time is the writer's clock, so there it also allows for clocks that differ.
HISTORY_SLACK = timedelta(seconds=5)
HISTORY_SERVER_SLACK = timedelta(minutes=2)
SAME_CHANGE = timedelta(seconds=5)  # one change's times in interactions.jsonl and in the events table
EVENTS_CURSOR = "events:"  # marks the stored read position as an events-table id

Position = tuple[int, str | None]
"""How far bd's log was read: an offset and first-line hash, or an events-table id (EVENTS_CURSOR)."""

Publish = Callable[[dict[str, Any]], None]
"""Receives {"type": "events", "project", "events"} and {"type": "status", "project", "status"}."""


def _named(name: str) -> Callable[[Change, str], bool]:
    """A watch filter for one file in a folder."""
    return lambda change, path: Path(path).name == name


def _close(a: str, b: str) -> bool:
    try:
        return abs(datetime.fromisoformat(normalise_time(a)) - datetime.fromisoformat(normalise_time(b))) <= SAME_CHANGE
    except ValueError:
        return False


@dataclass
class Status:
    loading: bool = True  # nothing asked of bd yet since Minuit started: what shows is from before
    refreshed_at: datetime | None = None
    error: str | None = None
    error_at: datetime | None = None
    failures: int = 0
    checked_at: datetime | None = None  # the last time the data shown was known to be bd's latest
    quiet: bool = False  # neither a check nor an error for too long: something has stopped (ProjectMonitor.listen)
    warnings: list[str] = field(default_factory=list)

    @property
    def stale(self) -> bool:
        return self.error is not None or self.quiet

    @property
    def current(self) -> bool:
        """The data was checked with bd, and the last check worked."""
        return not self.loading and not self.stale


class ProjectMonitor:
    def __init__(
        self,
        project: Project,
        store: Store,
        runner: BdRunner,
        publish: Publish | None = None,
        debounce_ms: int = 1500,
        fallback_s: float = 60.0,
        max_backoff_s: float = 300.0,
        settle_attempts: int = 3,
        heartbeat_dir: Path | None = None,
        roadmap_dir: Path | None = None,
    ):
        self.project = project
        self.store = store
        self.runner = runner
        self._comments: dict[str, tuple[int, list[dict[str, Any]]]] = {}
        self.publish = publish or (lambda message: None)
        self.debounce_ms = debounce_ms
        self.fallback_s = fallback_s
        self.max_backoff_s = max_backoff_s
        self.settle_attempts = settle_attempts

        self.status = Status()
        self.snapshot: RawSnapshot | None = None
        self.graph: Graph | None = None
        self._hash: str | None = None  # manifest hash of the snapshot we hold
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self.first_load: asyncio.Task | None = None  # done once bd was asked, whatever it answered
        self._retry_at: float | None = None
        self._heard_at = time.monotonic()  # the last check, whether it worked or failed
        self._told_at: float | None = None  # when open pages were last told of a check
        self._silences = 0  # looks in a row that found it quiet
        self.heartbeat_dir = heartbeat_dir
        self.roadmap_dir = roadmap_dir
        self._roadmap: tuple[tuple[int, int] | None, roadmap_module.Roadmap | None] = (None, None)
        self._hb_lock = asyncio.Lock()
        self._last_trim: float | None = None
        self.project_id = project.project_id  # a new mirror learns it once it is set up
        self._history_of: str | None = None  # whose stored history we hold (Store.claim)
        _LIVE.add(self)

    @property
    def slug(self) -> str:
        return self.project.slug

    @property
    def loaded_graph(self) -> Graph:
        """The graph, where the caller already knows bd has answered (it never goes back to None)."""
        if self.graph is None:
            raise RuntimeError(f"{self.slug} has not been read yet")
        return self.graph

    @property
    def on_server(self) -> bool:
        return self.project.mode == SERVER

    @property
    def is_mirror(self) -> bool:
        return self.project.remote is not None

    def _mirror_ready(self) -> bool:
        return (self.project.path / ".beads" / "metadata.json").is_file()

    def _learn_project_id(self) -> None:
        if self.project_id:
            return
        try:
            meta = json.loads((self.project.path / ".beads" / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):  # missing, not JSON, or not UTF-8
            return
        if isinstance(meta, dict):
            self.project_id = usable_project_id(meta.get("project_id"))

    def _claim_history(self) -> None:
        """Make sure the history stored under this name is this project's own, not that of
        another repo or team the name pointed at before. Call it before reading or adding any."""
        if self.is_mirror:
            self._learn_project_id()
            if self._mirror_ready() and not self.project_id:
                raise BdError(f"{self.project.path / '.beads' / 'metadata.json'} has no project_id Minuit can use")
            owner = self.project_id  # empty until the mirror is set up
        else:
            owner = self.project_id or str(self.project.path)
        if owner != self._history_of:
            self.store.claim(self.slug, owner)
            self._history_of = owner

    def _load_stored(self) -> None:
        """Take up the last snapshot stored, if there is one and it can be read."""
        try:
            stored = self.store.load_snapshot(self.slug)
            if stored is not None:
                self._adopt(stored.snapshot)
                self._hash = stored.manifest_hash
        except Exception:  # a new one is taken anyway
            log.exception("%s: cannot use the stored snapshot", self.slug)

    # -- lifecycle -------------------------------------------------------------

    async def start(self) -> None:
        """Take up the stored data, then ask bd in the background: returns without waiting for
        bd, so one slow project never keeps the others, or the pages, waiting (minuit-3qk)."""
        try:
            await asyncio.to_thread(self._claim_history)
            await asyncio.to_thread(self._load_stored)
        except Exception as exc:  # each refresh tries again, and stores nothing until it works
            self._fail(self._describe(exc))
        self.first_load = asyncio.create_task(self._load_and_watch(), name=f"start:{self.slug}")
        self._tasks.append(self.first_load)
        self._watch_roadmap_once()

    async def _load_and_watch(self) -> None:
        """The first refresh, then the loops that keep the project current."""
        try:
            if not self.is_mirror or self._mirror_ready():
                await self.refresh("start")
                await self.read_heartbeats()
        except Exception:  # neither should raise; the loops must start whatever happens
            log.exception("%s: the first refresh failed", self.slug)
        if self.is_mirror:
            self._tasks.append(asyncio.create_task(self._mirror_loop(), name=f"mirror:{self.slug}"))
            if self._mirror_ready():  # else the loop starts it, once the mirror is set up
                self._watch_heartbeats_once()
            return
        # A shared server has no file to watch: polling is its only signal.
        self._tasks.append(asyncio.create_task(self._fallback(), name=f"fallback:{self.slug}"))
        if not self.on_server:
            self._tasks.append(asyncio.create_task(self._watch(), name=f"watch:{self.slug}"))
        self._watch_heartbeats_once()

    def _watch_roadmap_once(self) -> None:
        if self.roadmap_dir is not None:
            self._tasks.append(asyncio.create_task(self._watch_roadmap(), name=f"roadmap:{self.slug}"))

    def _watch_heartbeats_once(self) -> None:
        if self.heartbeat_file is not None and not any(t.get_name() == f"heartbeats:{self.slug}" for t in self._tasks):
            self._tasks.append(asyncio.create_task(self._watch_heartbeats(), name=f"heartbeats:{self.slug}"))

    async def _mirror_loop(self) -> None:
        """Set the mirror up if it is not there yet, then pull and refresh on a timer."""
        remote = self.project.remote
        assert remote is not None  # only a mirror runs this
        wait = 0.0 if not self._mirror_ready() else self.project.pull_seconds
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait)
                return
            except TimeoutError:
                pass
            wait = self.project.pull_seconds
            try:
                # Under the refresh lock, so a pull never overlaps Minuit's own reads
                # of the mirror (bd's snapshot, dolt's events read).
                async with self._lock:
                    if self._mirror_ready():
                        await asyncio.to_thread(self.runner.mirror_pull)
                    else:
                        log.info("%s: setting up the team mirror from %s", self.slug, self.project.remote)
                        await asyncio.to_thread(self.runner.mirror_init, remote)
                        self._learn_project_id()
                        self._watch_heartbeats_once()
            except Exception as exc:  # bd's own errors, and a file in use in the mirror's folder
                self._fail(f"cannot update the team mirror from {self.project.remote}: {self._describe(exc)}")
                if self._retry_at is not None:
                    wait = max(1.0, min(wait, self._retry_at - time.monotonic()))
                continue
            if self.snapshot is None or self.status.error is not None:
                await self.refresh("pull")
            else:
                await self.check("pull")  # a pull with nothing new still rewrites the manifest
            await self.read_heartbeats()

    async def stop(self) -> None:
        _LIVE.discard(self)
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    # -- change detection ---------------------------------------------------------

    async def _current_hash(self) -> str:
        if self.on_server:
            return await asyncio.to_thread(self.runner.database_hash)
        return await asyncio.to_thread(manifest_hash, self.project.path)

    async def check(self, reason: str) -> bool:
        """Refresh if the data's hash differs from the snapshot we hold."""
        try:
            current = await self._current_hash()
        except BdError as exc:
            self._fail(f"cannot reach the shared Dolt server: {exc}")
            return False
        except (OSError, SignalError) as exc:
            self._fail(f"cannot read the Dolt manifest: {exc}")
            return False
        except Exception as exc:
            self._fail(self._describe(exc))
            return False
        if current != self._hash:
            return await self.refresh(reason)
        self._checked()
        return False

    def _checked(self) -> None:
        """A check found nothing new: what shows is bd's latest."""
        self._heard()
        if self.status.error is not None:  # a failed refresh is still to be tried again
            return
        self.status.checked_at = datetime.now(UTC)
        now = time.monotonic()
        if self._told_at is None or now - self._told_at >= CHECKED_EVERY_S:
            self._told_at = now
            self.publish({"type": "checked", "project": self.slug, "at": self.status.checked_at.isoformat()})

    def _heard(self) -> None:
        self._heard_at = time.monotonic()
        self._silences = 0
        if self.status.quiet:
            self.status.quiet = False
            log.info("%s: checks have started again", self.slug)
            self.publish({"type": "status", "project": self.slug, "status": self.summary()})

    @property
    def quiet_after_s(self) -> float:
        interval = (self.project.pull_seconds if self.is_mirror
                    else self.project.poll_seconds if self.on_server else self.fallback_s)
        return max(QUIET_AFTER_S, 3 * interval)

    def listen(self) -> None:
        """Called on a timer from outside the project's own tasks: say so when they have gone quiet.

        Every check ends, in a result or an error, so a long silence means they stopped or hang,
        whatever the cause. It takes two looks in a row: after the computer slept, the first can
        come before the checks have had a chance to run."""
        if self.status.quiet or time.monotonic() - self._heard_at < self.quiet_after_s:
            return
        self._silences += 1
        if self._silences < 2:
            return
        self.status.quiet = True
        tasks = ", ".join(sorted(f"{t.get_name()} {'ended' if t.done() else 'running'}" for t in self._tasks))
        log.error("%s: no check has finished for %.0f minutes; showing it as not updating (%s)", self.slug,
                  (time.monotonic() - self._heard_at) / 60, tasks or "no tasks")
        self.publish({"type": "status", "project": self.slug, "status": self.summary()})

    async def _watch(self) -> None:
        try:
            noms = manifest_path(self.project.path).parent
        except SignalError as exc:
            self._fail(str(exc))
            return
        while not self._stop.is_set():
            try:
                async for _ in awatch(
                    noms,
                    watch_filter=_named("manifest"),
                    debounce=self.debounce_ms,
                    stop_event=self._stop,
                    recursive=False,
                ):
                    await self.check("watch")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the watcher itself failed; the fallback still runs
                log.warning("%s: file watcher stopped (%s); restarting in 5 s", self.slug, exc)
                await asyncio.sleep(5)

    async def _fallback(self) -> None:
        while not self._stop.is_set():
            wait = self.project.poll_seconds if self.on_server else self.fallback_s
            if self._retry_at is not None:
                wait = max(0.0, min(wait, self._retry_at - time.monotonic()))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait)
                return
            except TimeoutError:
                pass
            if self._retry_at is not None and time.monotonic() >= self._retry_at:
                await self.refresh("retry")
            else:
                await self.check("fallback")
            await self.read_heartbeats()  # in case a heartbeat notification was missed

    # -- refresh -----------------------------------------------------------------

    async def refresh(self, reason: str) -> bool:
        """Take a snapshot from bd and record what changed. Returns True on success.

        Never raises: whatever goes wrong marks the project stale, says why, and is
        tried again. An error that escaped would end the loop that called this, and
        the page would show old data as current (minuit-9s0)."""
        async with self._lock:
            try:
                added = await self._take_and_record()
            except Exception as exc:
                self._fail(self._describe(exc))
                return False
            try:
                await asyncio.to_thread(self._trim_heartbeats)
            except Exception:  # housekeeping: the refresh itself is done; tried again in an hour
                log.exception("%s: cannot drop old heartbeats", self.slug)
            self.status.loading = False
            self.status.refreshed_at = self.status.checked_at = datetime.now(UTC)
            self.status.error = None
            self.status.error_at = None
            self.status.failures = 0
            self._retry_at = None
            self._heard()
            log.info("%s: refreshed (%s), %d new events", self.slug, reason, len(added))
            if added:
                self.publish({"type": "events", "project": self.slug,
                              "events": [event_dict(i, e) for i, e in added]})
            self.publish({"type": "status", "project": self.slug, "status": self.summary()})
            return True

    async def _take_and_record(self) -> list[tuple[int, Event]]:
        """A new snapshot and what changed, stored together. Nothing is kept unless all of it is."""
        await asyncio.to_thread(self._claim_history)
        if self.snapshot is None:
            await asyncio.to_thread(self._load_stored)
        snap, settled_hash = await self._settled_snapshot()
        previous = self.snapshot
        diff_events: list[Event] = []
        if previous is not None:
            prev_issues = {i["id"]: Issue.from_bd(i) for i in previous.issues}
            curr_issues = {i["id"]: Issue.from_bd(i) for i in snap.issues}
            diff_events = diff(prev_issues, curr_issues, snap.taken_at.isoformat(),
                               previous.ready_ids, snap.ready_ids,
                               previous.blocked_ids, snap.blocked_ids, snap.done_statuses)
        interaction_events, position = await asyncio.to_thread(self._new_interactions, snap)
        if previous is not None:
            interaction_events += await asyncio.to_thread(self._new_history, previous, snap, interaction_events)
        graph = self._read_graph(snap)  # before storing: a snapshot Minuit can't read is not kept
        added = await asyncio.to_thread(self.store.record_refresh, self.slug, merge(interaction_events, diff_events),
                                        snap, settled_hash, position)
        self._adopt(snap, graph)
        self._hash = settled_hash
        return added

    async def _settled_snapshot(self) -> tuple[RawSnapshot, str]:
        """A snapshot during which the manifest did not change."""
        for _ in range(self.settle_attempts):
            before = await self._current_hash()
            snap = await asyncio.to_thread(self.runner.snapshot)
            after = await self._current_hash()
            if before == after:
                return snap, after
        # Still changing: keep the last snapshot but remember the older hash, so
        # the next check sees a difference and refreshes again.
        log.info("%s: data kept changing during refresh; will refresh again", self.slug)
        return snap, before

    def _new_interactions(self, snap: RawSnapshot) -> tuple[list[Event], Position | None]:
        """Changes bd logged since the last read, and the new read position to store with them."""
        done = snap.done_statuses
        if self.on_server:
            if keeps_history(snap.bd_version):
                return [], None  # its ids don't sort by time: _new_history reads the table by issue
            return self._new_server_events(done)
        if self.is_mirror:
            # A pull doesn't bring interactions.jsonl; the names are in the pulled
            # database's events table (minuit-cvy). Without dolt the feed stays unnamed,
            # and no starting point is marked, so nothing old is replayed later.
            if not self.runner.can_read_events():
                return [], None
            try:
                return self._new_server_events(done)
            except BdError as exc:
                log.warning("%s: cannot read who made the mirror's changes: %s", self.slug, exc)
                return [], None
        offset, head = self.store.interactions_position(self.slug)
        path = self.project.path / ".beads" / "interactions.jsonl"
        entries, offset, head = read_new_interactions(path, offset, head)
        return [e for e in (from_interaction(x, done) for x in entries) if e is not None], (offset, head)

    def _new_history(self, previous: RawSnapshot, snap: RawSnapshot, logged: list[Event]) -> list[Event]:
        """With bd 1.3 and newer: who changed the issues that differ from the last snapshot,
        from beads' events table (minuit-x6i).

        Rows Minuit already has are returned again and skipped when stored, so a row read
        just before the snapshot that shows its change still puts a name on it. Not for a
        mirror: from 1.3 the table stays in the clone that made the change. If bd can't
        answer, the changes are still shown, without names.
        """
        if self.is_mirror or not keeps_history(snap.bd_version):
            return []
        before = {i["id"]: i for i in previous.issues}
        in_log = {e.issue_id for e in logged}  # interactions.jsonl is on and has these
        moved, touched = [], []
        for issue in snap.issues:
            issue_id = issue["id"]
            old = before.get(issue_id, {"status": "open"})
            if issue_id in in_log:
                continue
            if old.get("status") != issue.get("status") or ("priority" in old
                                                             and old["priority"] != issue.get("priority")):
                moved.append(issue_id)
            elif issue_id in before and old.get("updated_at") != issue.get("updated_at"):
                touched.append(issue_id)  # it may have changed and changed back
        wanted = (moved + touched)[:HISTORY_MAX_ISSUES]
        if len(moved) > len(wanted):
            log.info("%s: %d issues changed at once; asked who changed %d of them", self.slug, len(moved), len(wanted))
        if not wanted:
            return []
        since = previous.taken_at - (HISTORY_SERVER_SLACK if self.on_server else HISTORY_SLACK)
        try:
            rows = (self.runner.server_issue_history(wanted, since) if self.on_server
                    else self.runner.issue_history(wanted))
        except BdError as exc:
            log.warning("%s: cannot read who made the changes: %s", self.slug, exc)
            return []
        source = SERVER_TABLE if self.on_server else HISTORY
        found: dict[str, list[Event]] = {}
        start = normalise_time(since.isoformat())
        for row in rows:
            for event in from_event_row(row, snap.done_statuses, source):
                if normalise_time(event.at) >= start:
                    found.setdefault(event.issue_id, []).append(event)
        known = self.store.logged_changes(self.slug, (since - SAME_CHANGE).isoformat())
        return [e for issue_id, theirs in found.items()
                for e in in_order(theirs, before.get(issue_id, {}).get("status", "open"), snap.done_statuses)
                if not any(k.matches(e) and _close(k.at, e.at) for k in known)]

    def _new_server_events(self, done: tuple[str, ...]) -> tuple[list[Event], Position]:
        """Rows of the server's events table since the last read. The first read
        only marks where to start: the rows' own dates are not reliable, so
        history from before Minuit watched is not replayed."""
        _, head = self.store.interactions_position(self.slug)
        if head is None or not head.startswith(EVENTS_CURSOR):
            latest = self.runner.latest_event_id()
            return [], (0, EVENTS_CURSOR + (latest or ""))
        last = head[len(EVENTS_CURSOR):] or None
        events: list[Event] = []
        for _ in range(SERVER_EVENTS_MAX_BATCHES):
            rows = self.runner.events_after(last, SERVER_EVENTS_BATCH)
            if not rows:
                break
            last = str(rows[-1]["id"])
            events += [e for r in rows for e in from_event_row(r, done)]
            if len(rows) < SERVER_EVENTS_BATCH:
                break
        return events, (0, EVENTS_CURSOR + (last or ""))

    def server_warnings(self) -> list[str]:
        """A folder whose own bd started a private server reads none of the team's
        issues and reports no error (docs/design.md, Shared Dolt server mode)."""
        if not self.on_server or self.project.server_port is None:
            return []
        try:
            used = (self.project.path / ".beads" / "dolt-server.port").read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return []
        if used.isdigit() and int(used) != self.project.server_port:
            return [(f"this folder's bd is using its own Dolt server on port {used}, not the shared one on "
                     f"port {self.project.server_port}, so teammates' issues will not appear. "
                     "Stop it with 'bd dolt stop' in that folder once the shared server is running.")]
        return []

    # -- comments ---------------------------------------------------------------------

    async def comments(self, issue_id: str) -> list[dict[str, Any]] | None:
        """An issue's comments (checkpoints are comments). bd's list gives only a
        count, so they are fetched by id, again only when the count changes.
        None when bd could not give them."""
        issue = self.graph.issues.get(issue_id) if self.graph is not None else None
        if issue is None or not issue.comment_count:
            return []
        cached = self._comments.get(issue_id)
        if cached is not None and cached[0] == issue.comment_count:
            return cached[1]
        if issue_id.startswith("-"):
            return None  # bd would take it for an option
        try:
            found = await asyncio.to_thread(self.runner.comments, issue_id)
        except BdError as exc:
            log.warning("%s: could not read comments of %s: %s", self.slug, issue_id, exc)
            return None
        self._comments[issue_id] = (issue.comment_count, found)
        return found

    # -- the roadmap record (docs/design.md, Roadmap record) ---------------------------

    @property
    def roadmap_file(self) -> Path | None:
        if self.roadmap_dir is None:
            return None
        return roadmap_module.roadmap_path(self.roadmap_dir, self.project_id)

    def roadmap(self) -> roadmap_module.Roadmap | None:
        """The project's roadmap record, read again only when the file changed."""
        path = self.roadmap_file
        try:
            st = path.stat() if path is not None else None
            key = (st.st_mtime_ns, st.st_size) if st is not None else None
        except OSError:
            key = None
        if key != self._roadmap[0] or key is None:
            self._roadmap = (key, roadmap_module.load(path) if key is not None else None)
        return self._roadmap[1]

    async def _watch_roadmap(self) -> None:
        """Re-render the card when the record changes (the companion mod's agent writes it)."""
        assert self.roadmap_dir is not None
        while not self._stop.is_set():
            path = self.roadmap_file
            if path is None:  # a new mirror learns its project id after its first setup
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=5)
                except TimeoutError:
                    continue
                return
            try:
                path.parent.mkdir(parents=True, exist_ok=True)  # Minuit owns this folder
                async for _ in awatch(path.parent, watch_filter=_named(path.name),
                                      debounce=300, stop_event=self._stop, recursive=False):
                    self.publish({"type": "status", "project": self.slug, "status": self.summary()})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("%s: roadmap watcher stopped (%s); restarting in 5 s", self.slug, exc)
                await asyncio.sleep(5)

    # -- heartbeats (companion mod) ---------------------------------------------------

    @property
    def heartbeat_file(self) -> Path | None:
        if self.heartbeat_dir is None:
            return None
        if not usable_project_id(self.project_id):  # never a path from the repo's own files
            return None
        return self.heartbeat_dir / f"{self.project_id}.jsonl"

    async def _watch_heartbeats(self) -> None:
        path = self.heartbeat_file
        assert path is not None
        while not self._stop.is_set():
            try:
                path.parent.mkdir(parents=True, exist_ok=True)  # Minuit owns this folder
                async for _ in awatch(
                    path.parent,
                    watch_filter=_named(path.name),
                    debounce=300,
                    stop_event=self._stop,
                    recursive=False,
                ):
                    await self.read_heartbeats()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("%s: heartbeat watcher stopped (%s); restarting in 5 s", self.slug, exc)
                await asyncio.sleep(5)

    async def read_heartbeats(self) -> int:
        """Store and publish heartbeat lines added since the last read. Returns how many were new."""
        if self.heartbeat_file is None:
            return 0
        async with self._hb_lock:
            try:
                added, twins = await asyncio.to_thread(self._ingest_heartbeats)
            except Exception as exc:  # optional extras: they never stop the project's own updates
                log.warning("%s: cannot read heartbeats: %s", self.slug, self._describe(exc))
                return 0
        for m, theirs in [(self, added), *twins]:
            if theirs:
                m.publish({"type": "events", "project": m.slug, "events": [event_dict(i, e) for i, e in theirs]})
                m.publish({"type": "status", "project": m.slug, "status": m.summary()})
        return len(added)

    def _twins(self) -> list[ProjectMonitor]:
        """Other running monitors reading the same heartbeat file into the same store."""
        mine = self.heartbeat_file
        return [m for m in list(_LIVE) if m is not self and m.store is self.store
                and not m._stop.is_set() and m.heartbeat_file == mine]

    def _ingest_heartbeats(self) -> tuple[list[tuple[int, Event]], list[tuple[ProjectMonitor, list]]]:
        """This project's new heartbeats; and, when it rotates the file, what each twin
        (the same project registered again) had not read yet, stored for the twin."""
        path = self.heartbeat_file
        assert path is not None
        self._claim_history()
        rotating = path.with_name(path.name + ".rotating")
        added: list[tuple[int, Event]] = []
        if rotating.exists():  # left by an interrupted rotation; duplicates are dropped by source_id
            added += self._store_heartbeats(read_new_interactions(rotating, 0, None)[0])
            rotating.unlink(missing_ok=True)
        offset, head = self.store.file_position(self.slug, "heartbeats")
        entries, offset, head = read_new_interactions(path, offset, head)
        added += self._store_heartbeats(entries)
        self.store.set_file_position(self.slug, "heartbeats", offset, head)
        try:
            big = path.stat().st_size > HEARTBEAT_ROTATE_BYTES
        except FileNotFoundError:
            big = False
        twins: list[tuple[ProjectMonitor, list]] = []
        if big:
            try:
                os.replace(path, rotating)  # the mod's next append starts a new file
            except OSError:
                return added, twins  # open in the mod right now (Windows); rotate next time
            rest, _, _ = read_new_interactions(rotating, offset, None)
            added += self._store_heartbeats(rest)
            self.store.set_file_position(self.slug, "heartbeats", 0, None)
            for twin in self._twins():
                # A twin reading at this moment may store a line twice; source_id drops it.
                t_offset, t_head = self.store.file_position(twin.slug, "heartbeats")
                theirs, _, _ = read_new_interactions(rotating, t_offset, t_head)
                twins.append((twin, twin._store_heartbeats(theirs)))
                self.store.set_file_position(twin.slug, "heartbeats", 0, None)
            rotating.unlink(missing_ok=True)
        return added, twins

    def _store_heartbeats(self, entries: list[dict]) -> list[tuple[int, Event]]:
        events = [e for e in (from_heartbeat(x) for x in entries) if e is not None]
        return self.store.add_events(self.slug, events) if events else []

    def _trim_heartbeats(self) -> None:
        """Drop heartbeats of issues closed more than a day ago, at most once an hour."""
        now = time.monotonic()
        if self.graph is None or (self._last_trim is not None and now - self._last_trim < HEARTBEAT_TRIM_EVERY_S):
            return
        self._last_trim = now
        cutoff = datetime.now(UTC) - HEARTBEAT_KEEP_AFTER_CLOSE
        old = []
        for issue in self.graph.issues.values():
            if not issue.is_closed or not issue.closed_at:
                continue
            try:
                closed = datetime.fromisoformat(issue.closed_at)
            except ValueError:
                continue
            if (closed if closed.tzinfo else closed.replace(tzinfo=UTC)) < cutoff:
                old.append(issue.id)
        removed = self.store.delete_events(self.slug, HEARTBEAT, old)
        if removed:
            log.info("%s: dropped %d heartbeats of issues closed over a day ago", self.slug, removed)

    def _read_graph(self, snap: RawSnapshot) -> Graph:
        return Graph.from_bd(snap.issues, snap.ready, snap.blocked, snap.done_statuses, self.project.verified_label)

    def _adopt(self, snap: RawSnapshot, graph: Graph | None = None) -> None:
        graph = self._read_graph(snap) if graph is None else graph
        self.snapshot, self.graph = snap, graph
        warnings = []
        if snap.bd_version not in TESTED_BD_VERSIONS:
            warnings.append(
                f"bd is version {snap.bd_version}; Minuit was tested with {' and '.join(TESTED_BD_VERSIONS)}. "
                "Check that counts still match bd."
            )
        disagreements = {k: v for k, v in self.graph.disagreements().items() if v}
        if disagreements:
            warnings.append(f"Minuit's reading of blocked/ready differs from bd's: {disagreements}")
        cycles = self.graph.cycles()
        if cycles:
            warnings.append(f"Dependency cycles found: {cycles}")
        twins = self._twins() if self.project_id else []
        if twins:
            # Whoever reads this may not be allowed to see the other entry: name it only if
            # it has the same readers.
            named = sorted(m.project.name for m in twins if m.project.readers == self.project.readers)
            names = ", ".join(named + ["another project"] * (len(named) < len(twins)))
            warnings.append(f"This beads project is also registered as {names}: "
                            "its changes and agent updates show under each.")
        self.status.warnings = warnings + self.server_warnings()

    def _describe(self, exc: Exception) -> str:
        """An error for the page. One Minuit didn't foresee is named, with its details in the log."""
        if isinstance(exc, (BdError, OSError, SignalError)):
            return str(exc)
        log.error("%s: unexpected error", self.slug, exc_info=exc)
        return f"unexpected error ({type(exc).__name__}: {exc})"

    def _fail(self, message: str) -> None:
        self._heard()
        self.status.loading = False
        self.status.error = message
        self.status.error_at = datetime.now(UTC)
        self.status.failures += 1
        delay = min(self.max_backoff_s, 5.0 * 2 ** (self.status.failures - 1))
        self._retry_at = time.monotonic() + delay
        log.warning("%s: refresh failed (%s); retrying in %.0f s", self.slug, message, delay)
        self.publish({"type": "status", "project": self.slug, "status": self.summary()})

    # -- summary for views ----------------------------------------------------------

    def counts(self) -> dict[str, int]:
        if self.snapshot is None:
            return {}
        statuses: dict[str, int] = {}
        for issue in self.snapshot.issues:
            s = issue.get("status") or "unknown"
            statuses[s] = statuses.get(s, 0) + 1
        return {
            "total": len(self.snapshot.issues),
            "ready": len(self.snapshot.ready),
            "blocked": len(self.snapshot.blocked),
            **statuses,
        }

    def summary(self) -> dict[str, Any]:
        """What the views and the live stream show about this project."""
        s = self.status
        return {
            "slug": self.slug,
            "name": self.project.name,
            "project_id": self.project.project_id,
            "stale_minutes": self.project.stale_minutes,
            "path": str(self.project.path),
            "root": self.project.root,  # the main checkout, when path is a linked worktree
            "group": self.project.group,
            "mode": self.project.mode,
            "server": self.project.server,
            "remote": self.project.remote,
            "counts": self.counts(),
            "refreshed_at": s.refreshed_at.isoformat() if s.refreshed_at else None,
            "checked_at": s.checked_at.isoformat() if s.checked_at else None,
            "quiet": s.quiet,
            "snapshot_taken_at": self.snapshot.taken_at.isoformat() if self.snapshot else None,
            "bd_version": self.snapshot.bd_version if self.snapshot else None,
            "loading": s.loading,
            "stale": s.stale,
            "error": s.error,
            "error_at": s.error_at.isoformat() if s.error_at else None,
            "warnings": list(s.warnings),
            "in_progress_but_blocked": self.graph.in_progress_but_blocked() if self.graph else [],
        }
