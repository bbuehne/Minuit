"""Feed events: from interactions.jsonl, and from diffs between snapshots.

interactions.jsonl records only status and priority changes, with the actor
and any close reason. Everything else (notes, comments, labels, dependencies,
new issues, title and assignee changes) is found by comparing the previous
snapshot with the new one; those events carry no actor. When both sources
describe the same change, the interactions entry is kept and the diff is
dropped (docs/design.md, Live feed).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from minuit.model import DONE_DEFAULT, Issue

INTERACTIONS = "interactions"
SERVER = "server"  # the events table of a shared Dolt server
DIFF = "diff"
HEARTBEAT = "heartbeat"  # the companion mod's local file; never beads data
HEARTBEAT_TEXT_LIMIT = 300


def normalise_time(value: str) -> str:
    """One fixed form for stored event times, so they sort as text in time order.

    Sources write Z or an offset and 0 to 9 fractional digits (bd writes 7). The
    result is UTC with microseconds: 2026-12-11T09:30:00.123000+00:00. A time
    that cannot be read is kept as it is; the feed then shows the raw text.
    """
    text = value.strip().replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Event:
    at: str
    kind: str
    issue_id: str
    field: str | None = None
    old: str | None = None
    new: str | None = None
    actor: str | None = None
    reason: str | None = None
    source: str = DIFF
    source_id: str | None = None

    def matches(self, other: Event) -> bool:
        """Same change on the same issue, whatever the source."""
        return (self.issue_id, self.field, self.new) == (other.issue_id, other.field, other.new)


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def status_kind(old: str | None, new: str | None, done: Collection[str] = DONE_DEFAULT) -> str:
    """closed, reopened or status. `done` are the statuses bd counts as done: closed plus a
    project's own, such as wontfix. From one of them to another is neither."""
    if (old in done) == (new in done):
        return "status"
    return "closed" if new in done else "reopened"


def from_heartbeat(entry: Mapping[str, Any]) -> Event | None:
    """One line of %USERPROFILE%\\.minuit\\heartbeats\\<project_id>.jsonl, written by the
    companion mod: {"at", "actor", "issue_id", "step", "tests"?}. The text is
    agent-written (untrusted), so it is clipped; templates escape it.
    Lines without an issue id or time are dropped, as the design requires.
    """
    issue_id, at = entry.get("issue_id"), entry.get("at")
    if not isinstance(issue_id, str) or not issue_id.strip() or not isinstance(at, str) or not at:
        return None

    def clip(value: Any) -> str | None:
        if value is None or value == "":
            return None
        text = str(value)
        return text if len(text) <= HEARTBEAT_TEXT_LIMIT else text[: HEARTBEAT_TEXT_LIMIT - 1] + "…"

    tests = clip(entry.get("tests"))
    canonical = json.dumps(dict(entry), sort_keys=True, ensure_ascii=False, default=str)
    return Event(
        at=at,
        kind="heartbeat",
        issue_id=issue_id.strip(),
        new=clip(entry.get("step")),
        actor=clip(entry.get("actor")),
        reason=f"tests: {tests}" if tests else None,
        source=HEARTBEAT,
        source_id="hb:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32],
    )


def from_interaction(entry: Mapping[str, Any], done: Collection[str] = DONE_DEFAULT) -> Event | None:
    """Turn one interactions.jsonl entry into an event. Unusable entries give None."""
    issue_id = entry.get("issue_id")
    at = entry.get("created_at")
    if not issue_id or not at:
        return None
    extra = entry.get("extra") or {}
    kind = entry.get("kind") or "unknown"
    field = extra.get("field")
    old, new = _text(extra.get("old_value")), _text(extra.get("new_value"))
    if kind == "field_change" and field == "status":
        kind = status_kind(old, new, done)
    elif kind == "field_change" and field:
        kind = field
    return Event(
        at=at, kind=kind, issue_id=issue_id, field=field, old=old, new=new,
        actor=entry.get("actor"), reason=extra.get("reason"),
        source=INTERACTIONS, source_id=entry.get("id"),
    )


def uuid7_time(value: str) -> str | None:
    """The UTC time inside a UUIDv7 (its first 48 bits are Unix milliseconds)."""
    digits = value.replace("-", "")
    if len(digits) != 32 or digits[12] != "7":
        return None
    try:
        return datetime.fromtimestamp(int(digits[:12], 16) / 1000, UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _json_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value) if isinstance(value, str) and value.strip() else None
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def from_server_event(row: Mapping[str, Any], done: Collection[str] = DONE_DEFAULT) -> Event | None:
    """One row of a shared Dolt server's `events` table, as an event with an actor.

    Like interactions.jsonl in embedded mode, only status and priority changes
    are taken; the snapshot diff covers the rest. The time comes from the
    UUIDv7 id: the row's created_at holds the writer's local time labelled as
    UTC (docs/design.md, Shared Dolt server mode).
    """
    row_id, issue_id = row.get("id"), row.get("issue_id")
    at = uuid7_time(row_id) if isinstance(row_id, str) else None
    if not issue_id or not at:
        return None
    kind, actor = row.get("event_type"), row.get("actor")
    old_issue, new_values = _json_dict(row.get("old_value")), _json_dict(row.get("new_value"))
    old_status = _text(old_issue.get("status"))
    if kind == "closed":
        return Event(at=at, kind="closed", issue_id=issue_id, field="status", old=old_status, new="closed",
                     actor=actor, reason=_text(row.get("new_value")) or None, source=SERVER, source_id=row_id)
    if "status" in new_values:
        new = _text(new_values["status"])
        return Event(at=at, kind=status_kind(old_status, new, done), issue_id=issue_id, field="status",
                     old=old_status, new=new, actor=actor, source=SERVER, source_id=row_id)
    if "priority" in new_values:
        return Event(at=at, kind="priority", issue_id=issue_id, field="priority",
                     old=_text(old_issue.get("priority")), new=_text(new_values["priority"]),
                     actor=actor, source=SERVER, source_id=row_id)
    return None


def diff(
    prev: Mapping[str, Issue],
    curr: Mapping[str, Issue],
    at: str,
    prev_ready: Iterable[str] = (),
    curr_ready: Iterable[str] = (),
    prev_blocked: Iterable[str] = (),
    curr_blocked: Iterable[str] = (),
    done: Collection[str] = DONE_DEFAULT,
) -> list[Event]:
    """Events that explain how `prev` became `curr`."""
    events: list[Event] = []
    add = events.append

    for issue_id in curr.keys() - prev.keys():
        add(Event(at, "created", issue_id, new=curr[issue_id].title))
    for issue_id in prev.keys() - curr.keys():
        add(Event(at, "removed", issue_id, old=prev[issue_id].title))

    for issue_id in sorted(curr.keys() & prev.keys()):
        a, b = prev[issue_id], curr[issue_id]
        if a.status != b.status:
            add(Event(at, status_kind(a.status, b.status, done), issue_id, "status", a.status, b.status,
                      reason=b.close_reason if b.status in done else None))
        for field in ("priority", "title", "assignee"):
            old, new = getattr(a, field), getattr(b, field)
            if old != new:
                add(Event(at, field, issue_id, field, _text(old), _text(new)))
        if (a.notes or "") != (b.notes or ""):
            old_notes, new_notes = a.notes or "", b.notes or ""
            appended = new_notes.startswith(old_notes)
            add(Event(at, "note" if appended else "notes_changed", issue_id, "notes",
                      None if appended else old_notes,
                      new_notes[len(old_notes):].strip() if appended else new_notes))
        if (b.comment_count or 0) > (a.comment_count or 0):
            add(Event(at, "comment", issue_id, "comment_count", _text(a.comment_count), _text(b.comment_count)))
        for label in sorted(set(b.labels) - set(a.labels)):
            add(Event(at, "label_added", issue_id, "labels", new=label))
        for label in sorted(set(a.labels) - set(b.labels)):
            add(Event(at, "label_removed", issue_id, "labels", old=label))
        deps_a = {(d.depends_on_id, d.type) for d in a.dependencies}
        deps_b = {(d.depends_on_id, d.type) for d in b.dependencies}
        for on, kind in sorted(deps_b - deps_a):
            add(Event(at, "dependency_added", issue_id, kind, new=on))
        for on, kind in sorted(deps_a - deps_b):
            add(Event(at, "dependency_removed", issue_id, kind, old=on))

    prev_ready, curr_ready = set(prev_ready), set(curr_ready)
    prev_blocked, curr_blocked = set(prev_blocked), set(curr_blocked)
    for issue_id in sorted(curr_ready - prev_ready):
        if issue_id in prev:  # a brand-new issue is reported as created, not as became_ready
            add(Event(at, "became_ready", issue_id))
    for issue_id in sorted(curr_blocked - prev_blocked):
        if issue_id in prev:
            add(Event(at, "became_blocked", issue_id))
    return events


def merge(interaction_events: list[Event], diff_events: list[Event]) -> list[Event]:
    """Combine both sources, dropping diff events an interaction already describes.

    An interaction carries the actor; a diff close carries bd's close reason.
    When they match, the interaction is kept and gains the reason if it had none.
    """
    kept_interactions = list(interaction_events)
    result: list[Event] = []
    for d in diff_events:
        match = next((i for i, e in enumerate(kept_interactions) if e.matches(d)), None)
        if match is None:
            result.append(d)
        elif kept_interactions[match].reason is None and d.reason:
            kept_interactions[match] = replace(kept_interactions[match], reason=d.reason)
    return kept_interactions + result
