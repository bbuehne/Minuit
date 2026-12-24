"""How feed events read: short sentences grouped by issue and day.

Pure functions over stored event dicts (store.events) and the projects' graphs.
Every page that lists changes (feed, overview, project, issue history) renders
the result with the `event_feed` macro in templates/_macros.html.

Agent-written text (titles, notes, reasons) passes through untouched here and is
escaped by the templates.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from .model import Graph

# Changes to one issue this close together read as one block.
GROUP_WINDOW = timedelta(minutes=15)
# A block shows its newest changes; older ones fold under "N earlier changes",
# so no block grows taller than this many sentences (plus 2-line details,
# clamped in the browser, see .ev-detail and live.js).
SHOWN_ACTIONS = 3
# The exact time, on hover.
FULL_TIME = "%a %d %b %Y, %H:%M:%S"

# The tone of an action picks its dot colour. The sentence always says the same
# thing in words, so colour is never the only signal.
DONE, NEW, ACTIVE, BAD, LINK, QUIET = "done", "new", "active", "bad", "link", "quiet"

STATUS_WORDS = {
    "in_progress": ("Started work", ACTIVE),
    "blocked": ("Marked blocked", BAD),
    "deferred": ("Deferred", QUIET),
    "open": ("Moved back to open", QUIET),
    "pinned": ("Pinned", QUIET),
    "hooked": ("Hooked", QUIET),
}


@dataclass
class Action:
    tone: str
    text: str
    ref: str | None = None  # an issue id the sentence ends with, linked
    detail: str | None = None
    event_id: int = 0
    at: datetime | None = None
    at_raw: str = ""


@dataclass
class Group:
    event_id: int
    project: str
    project_name: str
    issue_id: str
    title: str | None
    at: datetime | None
    at_raw: str
    time_label: str
    time_full: str
    actors: list[str] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)

    @property
    def key(self) -> str:
        """Stable across live updates: a newer change joining the block does not
        change it (its oldest event stays), so a locked-open block stays open."""
        return f"{self.project}:{self.issue_id}:{min((a.event_id for a in self.actions), default=0)}"

    @property
    def earlier(self) -> list[Action]:
        """Folded away: all but the newest SHOWN_ACTIONS (actions read oldest first)."""
        return self.actions[:-SHOWN_ACTIONS]

    @property
    def shown(self) -> list[Action]:
        return self.actions[-SHOWN_ACTIONS:]


@dataclass
class Day:
    label: str
    groups: list[Group]


def parse_time(value: str | None) -> datetime | None:
    """Event times come as ISO 8601 with Z or an offset, and up to 9 fractional
    digits (bd writes 7). Unreadable times give None; the raw text is shown."""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _priority(value: Any) -> int | None:
    try:
        return int(str(value).lstrip("Pp"))
    except (TypeError, ValueError):
        return None


def describe(e: Mapping[str, Any]) -> Action:
    """One event as a sentence."""
    kind, old, new = e.get("kind") or "", e.get("old"), e.get("new")
    dep_kind = e.get("field")
    detail = None
    if kind == "created":
        action = Action(NEW, "Created")
    elif kind == "closed":
        # A project's own done status, such as wontfix, says how it was closed.
        how = f" as {new.replace('_', ' ')}" if new and new != "closed" else ""
        action, detail = Action(DONE, f"Closed{how}"), e.get("reason")
    elif kind == "reopened":
        action = Action(BAD, "Reopened")
    elif kind == "status":
        text, tone = STATUS_WORDS.get(new or "", (f"Status changed to {(new or '?').replace('_', ' ')}", QUIET))
        action = Action(tone, text)
    elif kind == "priority":
        before, after = _priority(old), _priority(new)
        if before is None or after is None:
            action = Action(QUIET, f"Priority set to P{new}" if new is not None else "Priority cleared")
        else:  # a lower number is more urgent
            action = Action(ACTIVE if after < before else QUIET,
                            f"Priority {'raised' if after < before else 'lowered'} to P{after} (was P{before})")
    elif kind == "assignee":
        action = Action(QUIET, f"Assigned to {new}" if new else f"Unassigned (was {old})" if old else "Unassigned")
    elif kind == "title":
        action, detail = Action(QUIET, "Renamed"), f"Was: {old}" if old else None
    elif kind == "note":
        action, detail = Action(QUIET, "Note"), new
    elif kind == "notes_changed":
        action, detail = Action(QUIET, "Notes edited"), new
    elif kind == "comment":
        action = Action(QUIET, "New comment")
    elif kind == "label_added":
        action = Action(QUIET, f"Labelled {new}")
    elif kind == "label_removed":
        action = Action(QUIET, f"Label {old} removed")
    elif kind == "dependency_added":
        text = {"blocks": "Now waits on", "parent-child": "Put under"}.get(dep_kind or "", f"Linked ({dep_kind}) to")
        action = Action(LINK, text, ref=new)
    elif kind == "dependency_removed":
        text = {"blocks": "No longer waits on", "parent-child": "Taken out of"}.get(
            dep_kind or "", f"Unlinked ({dep_kind}) from")
        action = Action(LINK, text, ref=old)
    elif kind == "became_ready":
        action = Action(DONE, "Ready to start")
    elif kind == "became_blocked":
        action = Action(BAD, "Now blocked")
    elif kind == "removed":
        action, detail = Action(BAD, "Removed from the tracker"), old
    elif kind == "heartbeat":
        step = (new or "working").replace("_", " ")
        action, detail = Action(QUIET, f"Agent update: {step}"), e.get("reason")
    else:
        action = Action(QUIET, (kind.replace("_", " ") or "Changed").capitalize())
        detail = new if new is not None else old
    action.detail = detail.strip() if isinstance(detail, str) and detail.strip() else None
    action.at_raw = e.get("at") or ""
    action.at = parse_time(action.at_raw)
    return action


def _local(moment: datetime, tz: tzinfo | None) -> datetime:
    return moment.astimezone(tz) if tz else moment.astimezone()


def day_label(moment: datetime, now: datetime) -> str:
    days = (now.date() - moment.date()).days
    if days == 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if moment.year == now.year:
        return moment.strftime("%a %d %b")
    return moment.strftime("%a %d %b %Y")


def time_label(moment: datetime, now: datetime) -> str:
    """Relative today ('just now', '5 min ago', '3 h ago'), clock time otherwise."""
    if moment.date() != now.date():
        return moment.strftime("%H:%M")
    seconds = (now - moment).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    return f"{int(seconds // 3600)} h ago"


def ago(value: str) -> str:
    """How long ago a stored time was, for a <time data-rel> that live.js keeps true."""
    moment = parse_time(value)
    return time_label(_local(moment, None), _local(datetime.now(UTC), None)) if moment else ""


@dataclass
class When:
    """One stored time, ready to show outside the change lists (the `when` macro)."""
    text: str  # "5 min ago" today, "yesterday 14:05", "Thu 10 Dec 14:05"
    clock: str  # the same, but "14:05" today: for a sentence that must not change by itself
    full: str
    iso: str
    today: bool


def when(value: str | None, now: datetime | None = None, tz: tzinfo | None = None) -> When | None:
    """None when there is no readable time in `value`; show the raw text then."""
    moment = parse_time(value)
    if moment is None:
        return None
    local, now = _local(moment, tz), _local(now or datetime.now(UTC), tz)
    clock, day = local.strftime("%H:%M"), day_label(local, now)
    today = day == "Today"
    if not today:
        clock = f"{'yesterday' if day == 'Yesterday' else day} {clock}"
    return When(time_label(local, now) if today else clock, clock, local.strftime(FULL_TIME), local.isoformat(), today)


def planned(value: str | None) -> str:
    """A due or defer date. bd keeps one given without a time as midnight UTC (1.2.2): then it is
    that day, wherever the reader is. Text that isn't a time is shown as it is."""
    moment = parse_time(value)
    if moment is None:
        return str(value or "")
    if (moment.hour, moment.minute, moment.second, moment.utcoffset()) == (0, 0, 0, timedelta(0)):
        return moment.strftime("%a %d %b %Y")
    return _local(moment, None).strftime("%a %d %b %Y, %H:%M")


def feed_days(
    events: Iterable[Mapping[str, Any]],
    graphs: Mapping[str, Graph],
    names: Mapping[str, str] | None = None,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> list[Day]:
    """Newest-first events as day sections of issue blocks.

    Neighbouring events on the same issue within GROUP_WINDOW of the block's
    newest one join that block; inside a block the actions read oldest first.
    Days and clock times are in the PC's local time zone unless `tz` is given.
    """
    names = names or {}
    now = _local(now or datetime.now(UTC), tz)
    groups: list[Group] = []
    for e in events:
        action = describe(e)
        action.event_id = e.get("id", 0)
        project, issue_id = e.get("project") or "", e.get("issue_id") or ""
        last = groups[-1] if groups else None
        if (last is not None and last.project == project and last.issue_id == issue_id
                and _close(last.at, action.at)):
            last.actions.append(action)
        else:
            graph = graphs.get(project)
            issue = graph.issues.get(issue_id) if graph else None
            title = issue.title if issue else (e.get("new") if e.get("kind") == "created" else None)
            if not title and e.get("kind") == "removed":
                title = e.get("old")
            local = _local(action.at, tz) if action.at else None
            last = Group(
                event_id=e.get("id", 0), project=project, project_name=names.get(project, project),
                issue_id=issue_id, title=title, at=local, at_raw=action.at_raw,
                time_label=time_label(local, now) if local else action.at_raw,
                time_full=local.strftime(FULL_TIME) if local else action.at_raw,
            )
            groups.append(last)
            last.actions.append(action)
        actor = e.get("actor")
        if actor and actor not in last.actors:
            last.actors.append(actor)
    for g in groups:
        g.actions.reverse()
        # Agent heartbeats repeat the same test summary every few calls: say it once.
        seen: set[str] = set()
        for a in g.actions:
            if a.detail and a.detail in seen:
                a.detail = None
            elif a.detail:
                seen.add(a.detail)

    days: list[Day] = []
    for g in groups:
        label = day_label(g.at, now) if g.at else "Unknown time"
        if not days or days[-1].label != label:
            days.append(Day(label, []))
        days[-1].groups.append(g)
    return days


def _close(newest: datetime | None, other: datetime | None) -> bool:
    if newest is None or other is None:
        return newest is other
    return abs(newest - other) <= GROUP_WINDOW
