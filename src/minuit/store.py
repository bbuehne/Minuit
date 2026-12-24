"""SQLite storage: the last good snapshot per project, and the event history.

Only the latest snapshot is kept (Folio's is about 250 KB); the history that
must survive restarts is the event feed. Every method is synchronous and
thread-safe, so async code calls it through asyncio.to_thread.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Collection, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minuit.bd import RawSnapshot
from minuit.events import INTERACTIONS, Event, normalise_time

log = logging.getLogger("minuit.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS project_state (
    project TEXT PRIMARY KEY,
    snapshot TEXT,
    manifest_hash TEXT,
    bd_version TEXT,
    taken_at TEXT,
    interactions_offset INTEGER NOT NULL DEFAULT 0,
    interactions_head TEXT,
    project_id TEXT  -- whose data this is (claim)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    field TEXT, old TEXT, new TEXT, actor TEXT, reason TEXT,
    source TEXT NOT NULL,
    source_id TEXT,
    UNIQUE (project, source_id)
);
CREATE INDEX IF NOT EXISTS events_by_project ON events (project, id);
CREATE INDEX IF NOT EXISTS events_by_time ON events (at, id);
CREATE INDEX IF NOT EXISTS events_by_project_time ON events (project, at, id);
-- Read positions in other append-only files Minuit tails (the heartbeat file).
CREATE TABLE IF NOT EXISTS file_positions (
    project TEXT NOT NULL,
    name TEXT NOT NULL,
    offset INTEGER NOT NULL DEFAULT 0,
    head TEXT,
    PRIMARY KEY (project, name)
);
"""


@dataclass(frozen=True)
class StoredSnapshot:
    snapshot: RawSnapshot
    manifest_hash: str | None


class Store:
    def __init__(self, path: Path | str):
        self.path = path
        self.history_days: int | None = None  # config's history_days, set by Projects; None: keep all
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # The names config.toml uses now and whose they are (a project_id; None: not known), set by Projects.
        # Until it is set, no history moves to another name: the old name may still be in use.
        self.registered: dict[str, str | None] | None = None
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        try:
            with self._lock, self._db:
                self._db.executescript(SCHEMA)
                if "project_id" not in {r["name"] for r in self._db.execute("PRAGMA table_info(project_state)")}:
                    self._db.execute("ALTER TABLE project_state ADD COLUMN project_id TEXT")  # before 2026-12-21
                self._normalise_stored_times()
        except BaseException:
            self._db.close()  # or Windows keeps the file in use
            raise

    @classmethod
    def open(cls, path: Path) -> tuple[Store, str | None]:
        """The store at `path`, and what to tell people when it had to start again.

        A damaged file (a disk error, a copy cut short) is set aside, never deleted, and a
        new one is started: the issues come from bd anyway, and only history is lost. Any
        other error, such as a locked file or no permission, is raised: the history is fine."""
        try:
            return cls(path), None
        except sqlite3.DatabaseError as exc:
            # The low byte is the main code; the rest says more about it.
            if getattr(exc, "sqlite_errorcode", 0) & 0xFF not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            aside = path.with_name(f"{path.name}.damaged-{datetime.now():%Y%m%d-%H%M%S}")
            log.error("%s is damaged (%s); starting a new history and keeping the old file as %s", path, exc, aside)
            path.rename(aside)
            for suffix in ("-journal", "-wal", "-shm"):  # they belong to the old file
                extra = path.with_name(path.name + suffix)
                if extra.exists():
                    extra.rename(aside.with_name(aside.name + suffix))
            return cls(path), (f"Minuit's stored history ({path.name}) was damaged, so a new one was started. "
                               f"Issues are not affected, but earlier changes may be missing. "
                               f"The old file is kept beside it as {aside.name}.")

    def _normalise_stored_times(self) -> None:
        """Rewrite times stored before they were normalised (minuit-6au). Rows already
        in the fixed form are skipped, so after the first run this reads only the
        few unreadable times, which stay as they are."""
        rows = self._db.execute(
            "SELECT id, at FROM events WHERE at NOT GLOB "
            "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'"
        ).fetchall()
        changed = [(fixed, row["id"]) for row in rows if (fixed := normalise_time(row["at"])) != row["at"]]
        self._db.executemany("UPDATE events SET at = ? WHERE id = ?", changed)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- whose history ------------------------------------------------------------

    TABLES = ("project_state", "events", "file_positions")

    def claim(self, project: str, owner: str) -> None:
        """Make the history stored under this project name the owner's (its beads project_id).

        History is stored by name, and a name can be pointed at another repo or remote. The
        old owner's rows are then set aside, never deleted, under "<name>@<owner>" (a name's
        slug has no "@"), and the new owner's are brought back if it had this name before.
        A name new to this owner takes over the history of a name it had before and that
        config.toml no longer gives it, so a renamed project keeps its history.
        An empty owner sets aside whatever is there: a new mirror, before it knows whose
        beads it holds. Rows from before owners were recorded count as the first owner's.
        """
        with self._lock, self._db:
            row = self._db.execute("SELECT project_id FROM project_state WHERE project = ?", (project,)).fetchone()
            previous = row["project_id"] if row else None
            if owner and previous == owner:
                return
            if previous or not owner:
                self._move(project, f"{project}@{previous or ''}")
            if owner:
                if previous or row is None:
                    self._move(self._earlier_name(project, owner) or f"{project}@{owner}", project)
                self._db.execute(
                    """INSERT INTO project_state (project, project_id) VALUES (?, ?)
                       ON CONFLICT (project) DO UPDATE SET project_id = excluded.project_id""", (project, owner))

    def _earlier_name(self, project: str, owner: str) -> str | None:
        """Where the owner's history is, when it isn't under this name: the latest of the names
        that aren't in use for the same owner (a checkout and a mirror each keep their own)."""
        registered = self.registered
        if registered is None:
            return None
        names = [r["project"] for r in self._db.execute(
            "SELECT project FROM project_state WHERE project_id = ? ORDER BY taken_at DESC", (owner,))]
        if f"{project}@{owner}" in names:
            return None
        return next((n for n in names if n not in registered or registered[n] not in (None, owner)), None)

    def _move(self, project: str, to: str) -> None:
        for table in self.TABLES:
            self._db.execute(f"UPDATE OR REPLACE {table} SET project = ? WHERE project = ?", (to, project))

    # -- snapshots -------------------------------------------------------------

    def save_snapshot(self, project: str, snap: RawSnapshot, manifest_hash: str | None) -> None:
        with self._lock, self._db:
            self._write_snapshot(project, snap, manifest_hash)

    def record_refresh(self, project: str, events: Iterable[Event], snap: RawSnapshot, manifest_hash: str | None,
                       position: tuple[int, str | None] | None) -> list[tuple[int, Event]]:
        """Everything one refresh learned, in one transaction: its events, the snapshot they
        lead to, and how far bd's log was read (None: unchanged). All or nothing, so a
        refresh that fails here can be tried again without losing or repeating a change."""
        with self._lock, self._db:
            added = self._insert_events(project, events)
            self._write_snapshot(project, snap, manifest_hash)
            if position is not None:
                self._write_position(project, *position)
        return added

    # The _write and _insert methods run inside their caller's lock and transaction.

    def _write_snapshot(self, project: str, snap: RawSnapshot, manifest_hash: str | None) -> None:
        payload = json.dumps({"issues": snap.issues, "ready": snap.ready, "blocked": snap.blocked,
                              "done_statuses": list(snap.done_statuses)}, ensure_ascii=False)
        self._db.execute(
            """INSERT INTO project_state (project, snapshot, manifest_hash, bd_version, taken_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (project) DO UPDATE SET snapshot = excluded.snapshot,
                 manifest_hash = excluded.manifest_hash, bd_version = excluded.bd_version,
                 taken_at = excluded.taken_at""",
            (project, payload, manifest_hash, snap.bd_version, snap.taken_at.isoformat()),
        )

    def load_snapshot(self, project: str) -> StoredSnapshot | None:
        with self._lock:
            row = self._db.execute(
                "SELECT snapshot, manifest_hash, bd_version, taken_at FROM project_state WHERE project = ?",
                (project,),
            ).fetchone()
        if row is None or row["snapshot"] is None:
            return None
        data = json.loads(row["snapshot"])
        snap = RawSnapshot(issues=data["issues"], ready=data["ready"], blocked=data["blocked"],
                           bd_version=row["bd_version"], taken_at=datetime.fromisoformat(row["taken_at"]),
                           done_statuses=tuple(data.get("done_statuses") or ("closed",)))
        return StoredSnapshot(snap, row["manifest_hash"])

    # -- events -----------------------------------------------------------------

    STATUS_KINDS = ("closed", "reopened", "status", "became_blocked", "became_ready")

    def status_events(self, project: str, limit: int = 100_000) -> list[dict[str, Any]]:
        """A project's status changes and blocked/ready moves, oldest first (the Insights page)."""
        sql = (f"SELECT at, kind, issue_id, old, new FROM events WHERE project = ? "
               f"AND kind IN ({', '.join('?' * len(self.STATUS_KINDS))}) ORDER BY at, id LIMIT ?")
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, (project, *self.STATUS_KINDS, limit)).fetchall()]

    def actor_counts(self, project: str) -> dict[tuple[str, str], int]:
        """How many stored events each (source, actor) has, for the feature tour (tour.py)."""
        sql = "SELECT source, actor, COUNT(*) AS n FROM events WHERE project = ? GROUP BY source, actor"
        with self._lock:
            return {(r["source"], r["actor"] or ""): r["n"] for r in self._db.execute(sql, (project,)).fetchall()}

    def logged_changes(self, project: str, since: str) -> list[Event]:
        """Status and priority changes already taken from interactions.jsonl since a time."""
        sql = ("SELECT at, kind, issue_id, field, new FROM events WHERE project = ? AND at >= ? "
               "AND source = ? AND field IS NOT NULL")
        with self._lock:
            rows = self._db.execute(sql, (project, normalise_time(since), INTERACTIONS)).fetchall()
        return [Event(r["at"], r["kind"], r["issue_id"], r["field"], new=r["new"], source=INTERACTIONS) for r in rows]

    def add_events(self, project: str, events: Iterable[Event]) -> list[tuple[int, Event]]:
        """Insert events; ones whose source_id was already stored are skipped. Returns (id, event) added."""
        with self._lock, self._db:
            return self._insert_events(project, events)

    def _insert_events(self, project: str, events: Iterable[Event]) -> list[tuple[int, Event]]:
        added = []
        cutoff = self._cutoff()
        for e in events:
            e = replace(e, at=normalise_time(e.at))
            if cutoff is not None and e.at < cutoff:  # bd's log read again from its start
                if e.kind not in self.STATUS_KINDS:
                    continue
                e = replace(e, actor=None, reason=None)
            cur = self._db.execute(
                """INSERT OR IGNORE INTO events
                   (project, at, kind, issue_id, field, old, new, actor, reason, source, source_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (project, e.at, e.kind, e.issue_id, e.field, e.old, e.new, e.actor, e.reason,
                 e.source, e.source_id),
            )
            if cur.rowcount and cur.lastrowid is not None:
                added.append((cur.lastrowid, e))
        return added

    def events(self, project: str | None = None, after_id: int | None = None, limit: int = 200,
               issue_id: str | None = None, only: Collection[str] | None = None,
               since: str | None = None, actors: Collection[str] | None = None) -> list[dict[str, Any]]:
        """Newest first, by event time (ties by arrival).

        With `after_id`, the first events stored after that id, oldest arrival first: the
        live stream and the API page by id, so a change found late is still sent and a
        reader that continues from the last id it got misses none.
        Without a project or `only`, everything but history set aside by `claim`.
        `only` limits the events to those projects (the ones a reader may see).
        `since` keeps events at or after that time (stored times are UTC ISO text,
        one form, so they compare as text). `actors` keeps only changes made by those names.
        """
        if (only is not None and not only) or (actors is not None and not actors):
            return []
        sql = "SELECT * FROM events WHERE id > ?"
        args: list[Any] = [after_id or 0]
        if project:
            sql += " AND project = ?"
            args.append(project)
        if project is None and only is None:
            sql += " AND instr(project, '@') = 0"
        if only is not None:
            sql += f" AND project IN ({', '.join('?' * len(only))})"
            args.extend(sorted(only))
        if issue_id:
            sql += " AND issue_id = ?"
            args.append(issue_id)
        if since:
            sql += " AND at >= ?"
            args.append(since)
        if actors is not None:
            sql += f" AND actor IN ({', '.join('?' * len(actors))})"
            args.extend(sorted(actors))
        sql += " ORDER BY id LIMIT ?" if after_id is not None else " ORDER BY at DESC, id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _cutoff(self) -> str | None:
        """The oldest time history is kept from, as stored times are written."""
        if self.history_days is None:
            return None
        return (datetime.now(UTC) - timedelta(days=self.history_days)).isoformat(timespec="microseconds")

    def trim_history(self) -> int:
        """Delete changes older than history_days, in every project's history, also that of
        projects no longer watched. Returns how many were deleted.

        Status changes stay, without who made them and why: Insights works out cycle times
        and blocked spells from them, and they hold no text."""
        cutoff = self._cutoff()
        if cutoff is None:
            return 0
        marks = ", ".join("?" * len(self.STATUS_KINDS))
        with self._lock:
            with self._db:
                removed = self._db.execute(f"DELETE FROM events WHERE at < ? AND kind NOT IN ({marks})",
                                           (cutoff, *self.STATUS_KINDS)).rowcount
                self._db.execute("UPDATE events SET actor = NULL, reason = NULL WHERE at < ? "
                                 "AND (actor IS NOT NULL OR reason IS NOT NULL)", (cutoff,))
            free, pages = (self._db.execute(f"PRAGMA {p}").fetchone()[0] for p in ("freelist_count", "page_count"))
            if free * 4 > pages:  # give the space back to the disk
                self._db.execute("VACUUM")
        return removed

    def touched(self, project: str, actor: str) -> set[str]:
        """Every issue this actor is recorded as having changed."""
        with self._lock:
            return {r["issue_id"] for r in self._db.execute(
                "SELECT DISTINCT issue_id FROM events WHERE project = ? AND actor = ?", (project, actor))}

    # -- interactions.jsonl position --------------------------------------------

    def interactions_position(self, project: str) -> tuple[int, str | None]:
        with self._lock:
            row = self._db.execute(
                "SELECT interactions_offset, interactions_head FROM project_state WHERE project = ?",
                (project,),
            ).fetchone()
        return (row[0], row[1]) if row else (0, None)

    def set_interactions_position(self, project: str, offset: int, head: str | None) -> None:
        with self._lock, self._db:
            self._write_position(project, offset, head)

    def _write_position(self, project: str, offset: int, head: str | None) -> None:
        self._db.execute(
            """INSERT INTO project_state (project, interactions_offset, interactions_head) VALUES (?, ?, ?)
               ON CONFLICT (project) DO UPDATE SET interactions_offset = excluded.interactions_offset,
                 interactions_head = excluded.interactions_head""",
            (project, offset, head),
        )

    # -- other tailed files (heartbeats) ---------------------------------------------

    def file_position(self, project: str, name: str) -> tuple[int, str | None]:
        with self._lock:
            row = self._db.execute(
                "SELECT offset, head FROM file_positions WHERE project = ? AND name = ?", (project, name),
            ).fetchone()
        return (row[0], row[1]) if row else (0, None)

    def set_file_position(self, project: str, name: str, offset: int, head: str | None) -> None:
        with self._lock, self._db:
            self._db.execute(
                """INSERT INTO file_positions (project, name, offset, head) VALUES (?, ?, ?, ?)
                   ON CONFLICT (project, name) DO UPDATE SET offset = excluded.offset, head = excluded.head""",
                (project, name, offset, head),
            )

    def delete_events(self, project: str, source: str, issue_ids: Iterable[str]) -> int:
        """Remove one source's events for the given issues. Returns how many went."""
        ids = list(issue_ids)
        if not ids:
            return 0
        removed = 0
        with self._lock, self._db:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ",".join("?" * len(chunk))
                cur = self._db.execute(
                    f"DELETE FROM events WHERE project = ? AND source = ? AND issue_id IN ({marks})",
                    (project, source, *chunk),
                )
                removed += cur.rowcount
        return removed


def read_new_interactions(path: Path, offset: int, head: str | None) -> tuple[list[dict], int, str | None]:
    """Read complete lines added to interactions.jsonl since `offset`.

    `head` is a hash of the file's first line when `offset` was recorded. If
    the file is now shorter than the offset or its first line changed (a git
    checkout, a rewrite), it is read again from the start; the store's unique
    source_id then drops entries it already has. A final line without a
    newline is still being written and is left for next time.
    Returns (entries, new_offset, new_head). Lines that are not JSON are skipped.
    """
    if not path.exists():
        return [], 0, None
    data = path.read_bytes()
    first_line = data.split(b"\n", 1)[0] if data else b""
    current_head = hashlib.sha256(first_line).hexdigest() if b"\n" in data else None
    if len(data) < offset or (head is not None and current_head != head):
        offset = 0
    chunk = data[offset:]
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], offset, current_head if offset else head
    entries = []
    for line in chunk[: end + 1].splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):  # not UTF-8, not JSON, or a number or nesting Python won't read
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries, offset + end + 1, current_head


def event_dict(event_id: int, event: Event) -> dict[str, Any]:
    return {"id": event_id, **asdict(event)}
