"""The numbers on a project's Insights page (docs/design.md, Project insights).

Everything here is a pure function of a `Graph` and the project's status events
from Minuit's change log, so it is tested on hand-built graphs.

Full history comes from bd's own dates (created, started, closed). Deferrals,
reopens and blocked spells come from the change log, so they start when that log
does; `history_from` says when.

Dismissed is decided from clear signals only (owner, 2026-12-12): a custom status
in bd's done category, a `supersedes` dependency (left by `bd supersede`), or the
project's opt-in `dismissed_label`. Close-reason wording is never read.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from minuit.events import status_kind
from minuit.model import CLOSED, DONE_DEFAULT, Graph, Issue

RANGES = {"4w": ("4 weeks", 4), "3m": ("3 months", 13), "all": ("All", None)}
DEFAULT_RANGE = "all"
# Days when the range covers at most this many weeks, else weeks. Agents can close
# dozens of issues a day, so a young project needs days to show any shape at all.
DAYS_UP_TO_WEEKS = 6
SUPERSEDES = "supersedes"
FOUND_WHILE_WORKING = frozenset({"discovered-from", "caused-by"})
TYPE_COLUMNS = 4  # the most common types get a column each; the rest are "other"
OLDEST_SHOWN = 5
FORECAST_MIN_DAYS = 7
FORECAST_WINDOW_DAYS = 28
AGE_BANDS = [  # (label, upper bound in days)
    ("Under a day", 1),
    ("1 to 7 days", 7),
    ("1 to 4 weeks", 28),
    ("1 to 3 months", 91),
    ("Over 3 months", None),
]


def parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def week_of(moment: datetime) -> date:
    """The Monday (UTC) starting the week the moment falls in."""
    day = moment.astimezone(UTC).date()
    return day - timedelta(days=day.weekday())


def day_of(moment: datetime) -> date:
    return moment.astimezone(UTC).date()


@dataclass(frozen=True)
class Periods:
    """The buckets a range is split into: days or weeks (UTC), oldest first."""

    unit: str  # "day" or "week"
    starts: tuple[date, ...]

    def of(self, moment: datetime) -> date:
        return day_of(moment) if self.unit == "day" else week_of(moment)

    @property
    def start(self) -> datetime:
        return datetime.combine(self.starts[0], datetime.min.time(), UTC)

    def label(self, start: date) -> str:
        return start.strftime("%d %b")  # short, for the axis; the tip names the weekday

    def tip(self, start: date) -> str:
        return start.strftime("%a %d %b") if self.unit == "day" else f"Week of {start.strftime('%d %b')}"


def periods_for(range_key: str, first: datetime | None, now: datetime) -> Periods:
    """Days for a range of at most DAYS_UP_TO_WEEKS weeks, else weeks. A range never
    starts before the project's first issue."""
    _, weeks_back = RANGES[range_key]
    first_day = day_of(first) if first else day_of(now)
    today = day_of(now)
    if weeks_back is None:
        unit = "day" if (today - first_day).days < DAYS_UP_TO_WEEKS * 7 else "week"
        begin = first_day
    else:
        unit = "day" if weeks_back <= DAYS_UP_TO_WEEKS else "week"
        back = (timedelta(days=7 * weeks_back - 1) if unit == "day"  # 4 weeks: 28 days, today last
                else timedelta(days=today.weekday() + 7 * (weeks_back - 1)))  # 13 whole weeks, this one last
        begin = max(first_day, today - back)
    if unit == "week":
        begin, today = begin - timedelta(days=begin.weekday()), today - timedelta(days=today.weekday())
    step = timedelta(days=1 if unit == "day" else 7)
    starts, at = [], begin
    while at <= today:
        starts.append(at)
        at += step
    return Periods(unit, tuple(starts))


def hours(a: datetime, b: datetime) -> float:
    return max(0.0, (b - a).total_seconds() / 3600)


def percentile(values: Sequence[float], share: float) -> float:
    """Nearest-rank percentile; values must not be empty."""
    ordered = sorted(values)
    rank = max(1, round(share * len(ordered) + 0.5 - 1e-9))
    return ordered[min(rank, len(ordered)) - 1]


def span(h: float) -> str:
    """A length of time for people: '40 min', '5 h', '3.5 days', '6 weeks'."""
    if h < 1:
        return f"{max(1, round(h * 60))} min"
    if h < 48:
        return f"{h:.0f} h"
    days = h / 24
    if days < 21:
        return f"{days:.1f} days".replace(".0 ", " ")
    return f"{days / 7:.0f} weeks"


@dataclass(frozen=True)
class Outcome:
    """How a closed issue ended, and when."""

    kind: str  # "resolved" or "dismissed"
    at: datetime | None
    why: str | None = None  # for dismissed: which signal said so


def outcome(issue: Issue, last_status_at: Mapping[str, datetime], dismissed_label: str | None) -> Outcome | None:
    """None while the issue is not closed in bd's terms."""
    if not issue.is_closed:
        return None
    at = parse(issue.closed_at) or last_status_at.get(issue.id) or parse(issue.updated_at)
    if issue.status != CLOSED:
        return Outcome("dismissed", at, f"status {issue.status}")
    if any(d.type == SUPERSEDES and d.issue_id == issue.id for d in issue.dependencies):
        return Outcome("dismissed", at, "superseded")
    if dismissed_label and dismissed_label in issue.labels:
        return Outcome("dismissed", at, f"label {dismissed_label}")
    return Outcome("resolved", at)


def insights(
    graph: Graph,
    status_events: Iterable[Mapping[str, Any]],
    now: datetime | None = None,
    range_key: str = DEFAULT_RANGE,
    dismissed_label: str | None = None,
) -> dict[str, Any]:
    """Everything the Insights page shows. `status_events` are the project's change-log
    rows whose kind is closed, reopened, status, became_blocked or became_ready, in any
    order."""
    now = now or datetime.now(UTC)
    range_key = range_key if range_key in RANGES else DEFAULT_RANGE
    events = sorted(
        ({**e, "_at": parse(e.get("at"))} for e in status_events),
        key=lambda e: (e["_at"] or now),
    )
    events = [e for e in events if e["_at"] is not None]
    # A change to a project's own done status (wontfix) is a close. Read again here, because
    # changes stored before 2026-12-21, or before the status was made, say only "status".
    done = next((i.done_statuses for i in graph.issues.values()), DONE_DEFAULT)
    for e in events:
        if e.get("kind") in ("closed", "status", "reopened") and e.get("old") and e.get("new"):
            e["kind"] = status_kind(e["old"], e["new"], done)
    history_from = events[0]["_at"] if events else None

    last_status_at: dict[str, datetime] = {}
    for e in events:
        if e.get("kind") in ("closed", "status") and e.get("new"):
            issue = graph.issues.get(e["issue_id"])
            if issue is not None and issue.status == e["new"]:
                last_status_at[issue.id] = e["_at"]

    issues = list(graph.issues.values())
    created = {i.id: parse(i.created_at) for i in issues}
    ends = {i.id: outcome(i, last_status_at, dismissed_label) for i in issues}

    known = [t for t in created.values() if t]
    periods = periods_for(range_key, min(known) if known else None, now)
    range_start = periods.start

    return {
        "range": {"key": range_key, "label": RANGES[range_key][0], "from": periods.starts[0].isoformat(),
                  "unit": periods.unit,
                  "choices": [{"key": k, "label": v[0]} for k, v in RANGES.items()]},
        "history_from": history_from.date().isoformat() if history_from else None,
        "dismissed_label": dismissed_label,
        "totals": _totals(issues, ends),
        "flow": _flow(issues, created, ends, events, periods),
        "cycle": _cycle(issues, created, ends, range_start),
        "backlog": _backlog(graph, issues, created, now),
        "types": _types(issues, created, periods),
        "added": _added(graph, created),
        "reopens": _reopens(events, ends, range_start, history_from),
        "blocked": _blocked(graph, events, range_start, now, history_from),
        "forecast": _forecast(graph, created, ends, now),
    }


def _totals(issues: list[Issue], ends: Mapping[str, Outcome | None]) -> dict[str, int]:
    resolved = sum(1 for i in issues if (o := ends[i.id]) and o.kind == "resolved")
    dismissed = sum(1 for i in issues if (o := ends[i.id]) and o.kind == "dismissed")
    deferred = sum(1 for i in issues if i.status == "deferred")
    return {"total": len(issues), "resolved": resolved, "dismissed": dismissed, "deferred": deferred,
            "open": len(issues) - resolved - dismissed}


def _flow(issues, created, ends, events, periods: Periods) -> dict[str, Any]:
    """Per period: opened, resolved, dismissed, and how many were deferred in it (from the
    log); with running totals that include everything before the range (a burn-up)."""
    range_start = periods.start
    rows = {p: {"opened": 0, "resolved": 0, "dismissed": 0, "deferred": 0} for p in periods.starts}
    before = {"opened": 0, "resolved": 0, "dismissed": 0}
    for i in issues:
        t = created[i.id]
        if t is not None:
            if t < range_start:
                before["opened"] += 1
            elif periods.of(t) in rows:
                rows[periods.of(t)]["opened"] += 1
        o = ends[i.id]
        if o is not None and o.at is not None:
            if o.at < range_start:
                before[o.kind] += 1
            elif periods.of(o.at) in rows:
                rows[periods.of(o.at)][o.kind] += 1
    for e in events:
        if e.get("new") == "deferred" and e["_at"] >= range_start and periods.of(e["_at"]) in rows:
            rows[periods.of(e["_at"])]["deferred"] += 1
    out: list[dict[str, Any]] = []
    running = dict(before)
    for p in periods.starts:
        r = rows[p]
        for k in running:
            running[k] += r[k]
        out.append({"start": p.isoformat(), "label": periods.label(p), "tip": periods.tip(p), **r,
                    "total_opened": running["opened"], "total_resolved": running["resolved"],
                    "total_dismissed": running["dismissed"]})
    resolved = [r["resolved"] for r in out]
    return {
        "periods": out,
        "throughput": {
            "median": statistics.median(resolved) if resolved else 0,
            "last": resolved[-1] if resolved else 0,
            "best": max(resolved, default=0),
        },
    }


def _summary(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    median, slow = statistics.median(values), percentile(values, 0.9)
    return {"count": len(values), "median": span(median), "slow": span(slow),
            "median_h": round(median, 2), "slow_h": round(slow, 2)}


def _cycle(issues, created, ends, range_start) -> dict[str, Any]:
    """Resolved issues closed in the range: started to closed (cycle) and created to closed (lead)."""
    cycle, lead = [], []
    for i in issues:
        o = ends[i.id]
        if o is None or o.kind != "resolved" or o.at is None or o.at < range_start:
            continue
        started = parse(i.started_at)
        if started is not None and started <= o.at:
            cycle.append(hours(started, o.at))
        if created[i.id] is not None and created[i.id] <= o.at:
            lead.append(hours(created[i.id], o.at))
    return {"cycle": _summary(cycle), "lead": _summary(lead)}


def _backlog(graph: Graph, issues, created, now) -> dict[str, Any]:
    open_ones = [(i, created[i.id]) for i in issues if not i.is_closed and created[i.id] is not None]
    bands: list[dict[str, Any]] = [{"label": label, "count": 0} for label, _ in AGE_BANDS]
    for _, t in open_ones:
        age_days = hours(t, now) / 24
        for n, (_, upper) in enumerate(AGE_BANDS):
            if upper is None or age_days < upper:
                bands[n]["count"] += 1
                break
    peak = max([b["count"] for b in bands] + [1])
    for b in bands:
        b["share"] = b["count"] / peak
    oldest = sorted(open_ones, key=lambda p: p[1])[:OLDEST_SHOWN]
    return {
        "open": len(open_ones),
        "bands": bands,
        "oldest": [{"id": i.id, "title": i.title, "status": i.status, "issue_type": i.issue_type,
                    "age": span(hours(t, now))} for i, t in oldest],
        "median_age": span(statistics.median([hours(t, now) for _, t in open_ones])) if open_ones else None,
    }


def _types(issues, created, periods: Periods) -> dict[str, Any]:
    """Issues opened per period by type; the most common types get their own column."""
    in_range = [i for i in issues if created[i.id] is not None and created[i.id] >= periods.start]
    counts: dict[str, int] = {}
    for i in in_range:
        counts[i.issue_type or "other"] = counts.get(i.issue_type or "other", 0) + 1
    named = [t for t, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if t != "other"][:TYPE_COLUMNS]
    columns = named + (["other"] if any(t not in named for t in counts) else [])
    rows = {p: dict.fromkeys(columns, 0) for p in periods.starts}
    for i in in_range:
        t = i.issue_type or "other"
        if periods.of(created[i.id]) in rows:  # a created time in the future (clock skew) is left out
            rows[periods.of(created[i.id])][t if t in named else "other"] += 1
    total = sum(counts.values())
    return {
        "columns": columns,
        "periods": [{"start": p.isoformat(), "label": periods.label(p), "tip": periods.tip(p),
                     "counts": rows[p], "total": sum(rows[p].values())} for p in periods.starts],
        "shares": [{"type": t, "count": sum(rows[p][t] for p in periods.starts),
                    "share": sum(rows[p][t] for p in periods.starts) / total if total else 0.0} for t in columns],
    }


def _added(graph: Graph, created) -> list[dict[str, Any]]:
    """Per epic: children planned before work began, and added after (owner, Q2). The
    baseline is the moment the epic's first child was started. No verdict on why."""
    out: list[dict[str, Any]] = []
    for epic in graph.issues.values():
        if epic.issue_type != "epic":
            continue
        kids = [graph.issues[c] for c in graph.children.get(epic.id, []) if c in graph.issues]
        if not kids:
            continue
        starts = [t for t in (parse(k.started_at) for k in kids) if t is not None]
        row: dict[str, Any] = {"id": epic.id, "title": epic.title, "closed": epic.is_closed,
                               "children": len(kids)}
        if not starts:
            out.append({**row, "began": None, "planned": len(kids), "added": 0, "found": 0, "other": 0,
                        "share": 0.0})
            continue
        began = min(starts)
        added = [k for k in kids if created[k.id] is not None and created[k.id] > began]
        found = [k for k in added
                 if any(d.type in FOUND_WHILE_WORKING and d.issue_id == k.id for d in k.dependencies)]
        planned = len(kids) - len(added)
        out.append({**row, "began": began.date().isoformat(), "planned": planned, "added": len(added),
                    "found": len(found), "other": len(added) - len(found),
                    "share": len(added) / planned if planned else None})
    out.sort(key=lambda r: (r["closed"], r["began"] is None, -(r["added"]), r["id"]))
    return out


def _reopens(events, ends, range_start, history_from) -> dict[str, Any]:
    closes = sum(1 for o in ends.values() if o is not None and o.at is not None and o.at >= range_start)
    reopened = sum(1 for e in events if e.get("kind") == "reopened" and e["_at"] >= range_start)
    return {"reopened": reopened, "closes": closes,
            "rate": reopened / closes if closes else None,
            "since": history_from.date().isoformat() if history_from else None}


def _blocked(graph: Graph, events, range_start, now, history_from) -> dict[str, Any]:
    """Blocked spells from the log: from became_blocked to the next became_ready or close.
    A spell still open ends now. Only the part inside the range counts."""
    open_since: dict[str, datetime] = {}
    spells: list[float] = []
    issues_blocked: set[str] = set()

    def end(issue_id: str, at: datetime) -> None:
        start = open_since.pop(issue_id, None)
        if start is None:
            return
        start = max(start, range_start)
        if at > start:
            spells.append(hours(start, at))
            issues_blocked.add(issue_id)

    for e in events:
        kind, issue_id = e.get("kind"), e["issue_id"]
        if kind == "became_blocked":
            open_since.setdefault(issue_id, e["_at"])
        elif kind in ("became_ready", "closed"):
            end(issue_id, e["_at"])
    for issue_id in list(open_since):
        if issue_id in graph.bd_blocked_by:
            end(issue_id, now)
    return {"spells": len(spells), "issues": len(issues_blocked),
            "total": span(sum(spells)) if spells else None,
            "median": span(statistics.median(spells)) if spells else None,
            "now": len(graph.bd_blocked_by),
            "since": history_from.date().isoformat() if history_from else None}


def _forecast(graph: Graph, created, ends, now) -> list[dict[str, Any]]:
    """Per open epic with open children: when the rest might be done at the epic's own
    daily pace over its recent days (up to FORECAST_WINDOW_DAYS, today left out as it is
    not over). An estimate, hidden under FORECAST_MIN_DAYS days of history."""
    out = []
    today = day_of(now)
    for epic in graph.issues.values():
        if epic.issue_type != "epic" or epic.is_closed:
            continue
        kids = [graph.issues[c] for c in graph.children.get(epic.id, []) if c in graph.issues]
        remaining = sum(1 for k in kids if not k.is_closed)
        if not remaining:
            continue
        first = min((created[k.id] for k in kids if created[k.id] is not None), default=None)
        row: dict[str, Any] = {"id": epic.id, "title": epic.title, "remaining": remaining}
        days_known = (today - day_of(first)).days if first else 0
        if days_known < FORECAST_MIN_DAYS:
            out.append({**row, "estimate": None, "why": f"under {FORECAST_MIN_DAYS} days of history"})
            continue
        window = min(days_known, FORECAST_WINDOW_DAYS)
        per_day = {today - timedelta(days=n): 0 for n in range(1, window + 1)}
        for k in kids:
            o = ends[k.id]
            if o is not None and o.at is not None and day_of(o.at) in per_day:
                per_day[day_of(o.at)] += 1
        rates = list(per_day.values())
        if not any(rates):
            out.append({**row, "estimate": None, "why": f"nothing closed in the last {window} days"})
            continue
        # Earliest: a good day's pace (upper quartile). Typical: the average day. Latest:
        # a slow day (lower quartile); when a quarter of the days closed nothing, none.
        fast, typical, slow = percentile(rates, 0.75), statistics.mean(rates), percentile(rates, 0.25)
        fast = max(fast, typical)

        def finish(rate: float, remaining: int = remaining) -> str | None:
            return (now + timedelta(days=remaining / rate)).date().isoformat() if rate else None

        out.append({**row, "estimate": {"earliest": finish(fast), "typical": finish(typical),
                                        "latest": finish(slow), "days": window,
                                        "per_week": round(typical * 7, 1)}})
    out.sort(key=lambda r: (r["estimate"] is None, r["id"]))
    return out
