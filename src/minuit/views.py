"""What each page shows, computed from a project's Graph and its events.

Pure functions: no I/O, no bd calls, so they are easy to test against
fixtures. Ready and blocked always come from bd (graph.bd_ready /
graph.bd_blocked_by); the graph supplies only explanations.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from minuit.model import BLOCKS, Graph, Issue

RECENTLY_REOPENED = timedelta(hours=24)
RECENT_CLOSED_LIMIT = 20


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def card(graph: Graph, issue_id: str) -> dict[str, Any]:
    """The short form of an issue used in lists, columns and chains."""
    issue = graph.issues.get(issue_id)
    if issue is None:
        return {"id": issue_id, "title": None, "missing": True}
    return {
        "id": issue.id,
        "title": issue.title,
        "status": issue.status,
        "priority": issue.priority,
        "issue_type": issue.issue_type,
        "labels": list(issue.labels),
        "assignee": issue.assignee,
        "ready": issue.id in graph.bd_ready,
        "blocked": issue.id in graph.bd_blocked_by,
        "verified": graph.is_verified(issue.id),
    }


# -- overview --------------------------------------------------------------------


def last_activity(issue: Issue, events_by_issue: Mapping[str, list[Mapping[str, Any]]]) -> datetime | None:
    """The latest sign of life for an issue.

    bd's updated_at does not change for comments, labels or dependency changes
    (bd 1.2.2), so the newest feed event for the issue counts too.
    """
    times = [parse_time(issue.updated_at), parse_time(issue.started_at)]
    times += [parse_time(e.get("at")) for e in events_by_issue.get(issue.id, ())]
    known = [t for t in times if t is not None]
    return max(known) if known else None


def epics(graph: Graph, include_closed: bool = False) -> list[dict[str, Any]]:
    """Open epics (closed ones too, if asked) with progress over their direct children,
    and what blocks them."""
    result = []
    for issue in graph.issues.values():
        if issue.issue_type != "epic" or (issue.is_closed and not include_closed):
            continue
        children = graph.children.get(issue.id, [])
        closed = sum(1 for c in children if c in graph.issues and graph.issues[c].is_closed)
        result.append({
            **card(graph, issue.id),
            "children_total": len(children),
            "children_closed": closed,
            "closed": issue.is_closed,
            "blocked_by": list(graph.bd_blocked_by.get(issue.id, ())),
            "root_blockers": [card(graph, r) for r in graph.root_blockers(issue.id)]
            if issue.id in graph.bd_blocked_by else [],
        })
    result.sort(key=lambda e: (e["blocked"], e["priority"] if isinstance(e["priority"], int) else 99, e["id"]))
    return result


def gates(graph: Graph, gate_label: str | None) -> list[dict[str, Any]]:
    """Gate tasks (marked with the project's gate label) and the share of their blockers closed."""
    if not gate_label:
        return []
    result = []
    for issue in graph.issues.values():
        if gate_label not in issue.labels:
            continue
        blockers = graph.blockers.get(issue.id, [])
        closed = [b for b in blockers if not graph.is_open(b)]
        result.append({
            **card(graph, issue.id),
            "blockers_total": len(blockers),
            "blockers_closed": len(closed),
            "open_blockers": [card(graph, b) for b in blockers if graph.is_open(b)],
        })
    result.sort(key=lambda g: (g["status"] == "closed", g["id"]))
    return result


def attention(
    graph: Graph,
    events: Iterable[Mapping[str, Any]],
    stale_minutes: int,
    now: datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """The attention strip: in progress but blocked, in progress and quiet too long, recently reopened."""
    now = now or datetime.now(UTC)
    events = list(events)
    by_issue: dict[str, list[Mapping[str, Any]]] = {}
    for e in events:
        by_issue.setdefault(e["issue_id"], []).append(e)

    blocked_in_progress = [
        {**card(graph, i), "root_blockers": [card(graph, r) for r in graph.root_blockers(i)],
         "blocked_by": list(graph.bd_blocked_by.get(i, ()))}
        for i in graph.in_progress_but_blocked()
    ]

    quiet = []
    limit = timedelta(minutes=stale_minutes)
    for issue in graph.issues.values():
        if issue.status != "in_progress":
            continue
        seen = last_activity(issue, by_issue)
        if seen is not None and now - seen > limit:
            quiet.append({**card(graph, issue.id), "last_activity": seen.isoformat(),
                          "quiet_minutes": int((now - seen).total_seconds() // 60)})
    quiet.sort(key=lambda q: -q["quiet_minutes"])

    reopened = []
    seen_ids: set[str] = set()
    for e in sorted(events, key=lambda e: e.get("at") or "", reverse=True):
        at = parse_time(e.get("at"))
        if e.get("kind") != "reopened" or at is None or now - at > RECENTLY_REOPENED:
            continue
        if e["issue_id"] in seen_ids or not graph.is_open(e["issue_id"]):
            continue  # closed again since, or already listed
        seen_ids.add(e["issue_id"])
        reopened.append({**card(graph, e["issue_id"]), "reopened_at": at.isoformat(), "actor": e.get("actor")})

    return {"in_progress_but_blocked": blocked_in_progress, "quiet": quiet, "reopened": reopened}


# -- board ------------------------------------------------------------------------


@dataclass
class Board:
    columns: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    lanes: list[str] = field(default_factory=list)


def board(graph: Graph, lane_prefixes: Iterable[str] = ()) -> Board:
    """Columns: Ready, In progress, Blocked, Deferred, Closed (most recent).

    Ready and Blocked come from bd. An in-progress or deferred issue that bd
    reports blocked stays in its own column, flagged as blocked, so work ahead
    of beads' blocked state is never hidden.
    """
    cols: dict[str, list[dict[str, Any]]] = {k: [] for k in ("ready", "in_progress", "blocked", "deferred", "closed")}
    closed: list[Issue] = []
    for issue in graph.issues.values():
        c = card(graph, issue.id)
        if issue.status == "in_progress":
            cols["in_progress"].append(c)
        elif issue.status == "deferred":
            cols["deferred"].append(c)
        elif issue.is_closed:
            closed.append(issue)
        elif issue.id in graph.bd_ready:
            cols["ready"].append(c)
        elif issue.id in graph.bd_blocked_by:
            cols["blocked"].append(c)
        else:
            # Open, but bd calls it neither ready nor blocked (for example a
            # future defer date). Show it rather than drop it.
            cols["blocked" if c["blocked"] else "ready"].append({**c, "unclassified": True})
    closed.sort(key=lambda i: i.closed_at or "", reverse=True)
    cols["closed"] = [card(graph, i.id) for i in closed[:RECENT_CLOSED_LIMIT]]
    for name in ("ready", "in_progress", "blocked", "deferred"):
        cols[name].sort(key=lambda c: (c["priority"] if isinstance(c["priority"], int) else 99, c["id"]))

    prefixes = tuple(lane_prefixes)
    lanes: set[str] = set()
    for column in cols.values():
        for c in column:
            c["lane"] = next((label for label in c["labels"] if label.startswith(prefixes)), None) if prefixes else None
            if c["lane"]:
                lanes.add(c["lane"])
    return Board(columns=cols, lanes=sorted(lanes))


# -- issue detail -------------------------------------------------------------------


def comments(raw: list[dict[str, Any]] | None) -> list[dict[str, str]] | None:
    """bd's comments as the issue page shows them, oldest first. Agent-written:
    kept as plain strings for the template to escape."""
    if raw is None:
        return None
    rows = [
        {"author": str(c.get("author") or ""), "created_at": str(c.get("created_at") or ""), "text": str(c.get("text") or "")}
        for c in raw
        if isinstance(c, dict)
    ]
    return sorted(rows, key=lambda c: c["created_at"])


def issue_detail(graph: Graph, issue_id: str) -> dict[str, Any] | None:
    issue = graph.issues.get(issue_id)
    if issue is None:
        return None

    def link(other: str, kind: str, **extra: Any) -> dict[str, Any]:
        return {**card(graph, other), "kind": kind, **extra}

    waits_on = [link(b, BLOCKS) for b in graph.blockers.get(issue_id, [])]
    waited_on_by = [link(d, BLOCKS) for d in graph.dependents.get(issue_id, [])]
    related_out = [link(d.depends_on_id, d.type) for d in graph.links if d.issue_id == issue_id]
    related_in = [link(d.issue_id, d.type) for d in graph.links if d.depends_on_id == issue_id]
    parent = graph.parent.get(issue_id)
    return {
        **card(graph, issue_id),
        "description": issue.description,
        "design": issue.design,
        "acceptance_criteria": issue.acceptance_criteria,
        "notes": issue.notes,
        "close_reason": issue.close_reason,
        "owner": issue.owner,
        "created_by": issue.created_by,
        "created_at": issue.created_at,
        "updated_at": issue.updated_at,
        "started_at": issue.started_at,
        "closed_at": issue.closed_at,
        "due_at": issue.due_at,
        "defer_until": issue.defer_until,
        "estimated_minutes": issue.estimated_minutes,
        "external_ref": issue.external_ref,
        "spec_id": issue.spec_id,
        "comment_count": issue.comment_count,
        "extra": issue.extra,
        "parent": card(graph, parent) if parent else None,
        "children": [card(graph, c) for c in graph.children.get(issue_id, [])],
        "waits_on": waits_on,
        "waited_on_by": waited_on_by,
        "related_out": related_out,
        "related_in": related_in,
        "bd_blocked_by": list(graph.bd_blocked_by.get(issue_id, ())),
        "root_blockers": [card(graph, r) for r in graph.root_blockers(issue_id)],
        "in_progress_but_blocked": issue.status == "in_progress" and issue_id in graph.bd_blocked_by,
    }


# -- dependency explorer --------------------------------------------------------------
#
# The explorer is a pair of trees rooted at the selected issue, flattened into
# rows with a depth so one template can draw them as indented lists (the phone
# view in the design doc) and the JSON API can hand the same rows to a graph.
#
# The graph is a DAG, so a node can be reached twice. It is expanded the first
# time and shown as a "repeat" row after that. Gates (the project's gate label)
# and epics fan out to whole milestones, so by default:
#   - a gate other than the selected issue is not expanded in either direction;
#   - in the downstream tree, an epic's children (which wait on it through the
#     parent step) are not expanded.
# Each collapsed row carries the number of issues hidden behind it. expand=True
# turns collapsing off.


def _prio(card_: Mapping[str, Any]) -> int:
    p = card_.get("priority")
    return p if isinstance(p, int) else 99


def _upstream_steps(graph: Graph, node: str, include_closed: bool) -> list[tuple[str, str]]:
    steps = [(b, BLOCKS) for b in graph.blockers.get(node, ()) if include_closed or graph.is_open(b)]
    parent = graph.parent.get(node)
    if parent and graph.has_upstream(parent, include_closed):
        steps.append((parent, "parent"))
    return steps


def _downstream_steps(graph: Graph, node: str, is_root: bool) -> list[tuple[str, str]]:
    steps = [(d, BLOCKS) for d in graph.dependents.get(node, ()) if graph.is_open(d)]
    if not is_root:
        # A child waits on its parent only while the parent is blocked, which a
        # downstream node is by definition. The selected issue's own children are
        # its parts, not its dependents.
        steps += [(c, "parent") for c in graph.children.get(node, ()) if graph.is_open(c)]
    return steps


def _depth_first(root: str, visit: Callable[[str, int, set[str]], Iterator[str]]) -> None:
    """Walk a tree from the root, on its own stack: a chain can be longer than Python lets calls nest.

    visit(node, depth, path) goes through a node's steps in order and yields each
    one to go into, which is walked fully before the next step. path holds the
    nodes from the root down to this one.
    """
    path = {root}
    stack = [(root, visit(root, 0, path))]
    while stack:
        node, steps = stack[-1]
        below = next(steps, None)
        if below is None:
            stack.pop()
            path.discard(node)
        else:
            path.add(below)
            stack.append((below, visit(below, len(stack), path)))


def _upstream_rows(graph: Graph, root: str, include_closed: bool, collapse: frozenset[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    expanded: set[str] = {root}

    def visit(node: str, depth: int, path: set[str]) -> Iterator[str]:
        steps = _upstream_steps(graph, node, include_closed)
        steps.sort(key=lambda s: (s[1] != BLOCKS, not graph.is_open(s[0]), _prio(card(graph, s[0])), s[0]))
        for other, kind in steps:
            row = {**card(graph, other), "depth": depth, "via": kind, "open": graph.is_open(other)}
            rows.append(row)
            if other in path:
                row["cycle"] = True
            elif other in expanded:
                row["repeat"] = True
            elif other in collapse and _upstream_steps(graph, other, include_closed):
                row["collapsed"] = len({e.on for e in graph.upstream(other, include_closed)})
            else:
                expanded.add(other)
                yield other

    _depth_first(root, visit)
    return rows


def _downstream_rows(graph: Graph, root: str, collapse: frozenset[str], expand: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    expanded: set[str] = {root}
    closed = frozenset({root})

    def hidden_below(node: str) -> int:
        seen: set[str] = set()
        stack = [node]
        while stack:
            for other, _ in _downstream_steps(graph, stack.pop(), is_root=False):
                if other not in seen and other != root:
                    seen.add(other)
                    stack.append(other)
        return len(seen)

    def visit(node: str, depth: int, path: set[str]) -> Iterator[str]:
        steps = _downstream_steps(graph, node, is_root=node == root)
        steps.sort(key=lambda s: (s[1] != BLOCKS, _prio(card(graph, s[0])), s[0]))
        for other, kind in steps:
            remaining = graph.root_blockers(other, closed)
            row = {
                **card(graph, other),
                "depth": depth,
                "via": kind,
                "becomes_ready": not remaining,
                # The selected issue is one of the open root blockers ("1 of N"),
                # or the dependent waits on it only through something else.
                "direct": root in graph.root_blockers(other),
                "remaining": [card(graph, r) for r in remaining],
            }
            rows.append(row)
            if other in path:
                row["cycle"] = True
                continue
            if other in expanded:
                row["repeat"] = True
                continue
            is_epic = graph.issues.get(other) is not None and graph.issues[other].issue_type == "epic"
            if other in collapse or (is_epic and not expand):
                hidden = hidden_below(other)
                if hidden:
                    row["collapsed"] = hidden
                    continue
            expanded.add(other)
            yield other

    _depth_first(root, visit)
    return rows


def _discovered_rows(graph: Graph, root: str) -> list[dict[str, Any]]:
    """Issues found while working on this one, and what was found from those: where scope grew."""
    found: dict[str, list[str]] = {}
    for link in graph.links:
        if link.type == "discovered-from":
            found.setdefault(link.depends_on_id, []).append(link.issue_id)
    rows: list[dict[str, Any]] = []
    seen = {root}

    def visit(node: str, depth: int, path: set[str]) -> Iterator[str]:
        for other in sorted(found.get(node, ())):
            if other in seen:
                continue
            seen.add(other)
            rows.append({**card(graph, other), "depth": depth})
            yield other

    _depth_first(root, visit)
    return rows


def explorer(
    graph: Graph,
    issue_id: str,
    gate_label: str | None = None,
    include_closed: bool = False,
    expand: bool = False,
) -> dict[str, Any] | None:
    """Upstream, downstream, critical path and context links for one issue."""
    if issue_id not in graph.issues:
        return None
    gates_ = frozenset(
        i for i, issue in graph.issues.items() if gate_label and gate_label in issue.labels and i != issue_id
    )
    collapse = frozenset() if expand else gates_
    detail = issue_detail(graph, issue_id)
    assert detail is not None
    upstream = _upstream_rows(graph, issue_id, include_closed, collapse)
    downstream = _downstream_rows(graph, issue_id, collapse, expand)
    path = graph.critical_path(issue_id)
    return {
        "issue": card(graph, issue_id),
        "include_closed": include_closed,
        "expand": expand,
        "upstream": upstream,
        "open_upstream": len({r["id"] for r in upstream if r.get("open")}),
        "root_blockers": detail["root_blockers"],
        "bd_blocked_by": detail["bd_blocked_by"],
        "downstream": downstream,
        "becomes_ready": [r for r in downstream if r["becomes_ready"] and not r.get("repeat")],
        "critical_path": [card(graph, p) for p in path],
        "parent": detail["parent"],
        "children": detail["children"],
        "related_out": detail["related_out"],
        "related_in": detail["related_in"],
        "discovered": _discovered_rows(graph, issue_id),
    }


def explorer_graph(data: Mapping[str, Any]) -> dict[str, Any]:
    """The explorer as nodes and edges, for a graph view (M4) or any other client.

    Edges point from the waiting issue to what it waits on (`on`), with kind
    "blocks" or "parent"; context links keep their bd type. Each node has a
    level: 0 for the selected issue and context links, -n for n steps upstream,
    +n for n steps downstream (where it is first reached), so a client can lay
    the graph out left to right without a layout engine.
    """
    root = data["issue"]["id"]
    nodes: dict[str, dict[str, Any]] = {root: {**data["issue"], "role": "selected", "level": 0}}
    edges: list[dict[str, Any]] = []
    path = [c["id"] for c in data["critical_path"]]
    critical = set(zip(path[1:], path))  # (waiting issue, what it waits on), one step at a time

    def chain(rows: list[dict[str, Any]], direction: str) -> None:
        stack: list[str] = [root]
        for row in rows:
            del stack[row["depth"] + 1:]
            above = stack[-1]
            nodes.setdefault(row["id"], {k: v for k, v in row.items() if k not in ("depth", "via", "remaining")})
            nodes[row["id"]].setdefault("role", direction)
            nodes[row["id"]].setdefault("level", (row["depth"] + 1) * (-1 if direction == "upstream" else 1))
            if row.get("collapsed"):
                nodes[row["id"]]["collapsed"] = row["collapsed"]
            issue, on = (above, row["id"]) if direction == "upstream" else (row["id"], above)
            edge = {"issue": issue, "on": on, "kind": row["via"], "critical": (issue, on) in critical}
            if edge not in edges:
                edges.append(edge)
            stack.append(row["id"])

    chain(data["upstream"], "upstream")
    chain(data["downstream"], "downstream")
    for link in data["related_out"]:
        nodes.setdefault(link["id"], {**link, "role": "context", "level": 0})
        edges.append({"issue": root, "on": link["id"], "kind": link["kind"], "critical": False})
    for link in data["related_in"]:
        nodes.setdefault(link["id"], {**link, "role": "context", "level": 0})
        edges.append({"issue": link["id"], "on": root, "kind": link["kind"], "critical": False})
    return {"nodes": list(nodes.values()), "edges": edges}


# -- search ---------------------------------------------------------------------------

SEARCH_FIELDS = ("title", "description", "design", "acceptance_criteria", "notes")
SEARCH_STATES = ("ready", "blocked")
SNIPPET = 60


@dataclass(frozen=True)
class SearchQuery:
    """Free text plus filters. Every field is optional; empty means "any".

    text matches when every word appears (any case) in one of SEARCH_FIELDS. state is "ready" or "blocked", as bd reports it. actor matches an
    issue someone touched in the feed (interactions.jsonl carries the actor).
    """

    text: str = ""
    status: str = ""
    issue_type: str = ""
    priority: str = ""
    label: str = ""
    assignee: str = ""
    actor: str = ""
    epic: str = ""
    state: str = ""

    @property
    def empty(self) -> bool:
        return not any(getattr(self, f) for f in self.__dataclass_fields__)


def _snippet(text: str, word: str) -> str:
    at = text.lower().find(word)
    start = max(0, at - SNIPPET)
    end = min(len(text), at + len(word) + SNIPPET)
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


MAX_SEARCH_TEXT = 200  # characters; every word is looked for in every issue


def search(graph: Graph, q: SearchQuery, touched_by_actor: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Issues matching the query, with which fields matched and a snippet from the first one."""
    words = list(dict.fromkeys(q.text[:MAX_SEARCH_TEXT].lower().split()))
    touched = frozenset(touched_by_actor)
    results = []
    for issue in graph.issues.values():
        if q.status and issue.status != q.status:
            continue
        if q.issue_type and issue.issue_type != q.issue_type:
            continue
        if q.priority and str(issue.priority) != q.priority.removeprefix("P").removeprefix("p"):
            continue
        if q.label and q.label not in issue.labels:
            continue
        if q.assignee and q.assignee not in (issue.assignee, issue.owner):
            continue
        if q.actor and issue.id not in touched:
            continue
        if q.epic and q.epic not in epic_ancestors(graph, issue.id):
            continue
        if q.state == "ready" and issue.id not in graph.bd_ready:
            continue
        if q.state == "blocked" and issue.id not in graph.bd_blocked_by:
            continue
        matched: list[str] = []
        snippet = None
        if words:
            texts = {f: (getattr(issue, f) or "") for f in SEARCH_FIELDS}
            lowered = {f: t.lower() for f, t in texts.items()}
            if not all(any(w in lowered[f] for f in SEARCH_FIELDS) for w in words):
                continue
            matched = [f for f in SEARCH_FIELDS if any(w in lowered[f] for w in words)]
            first = matched[0]
            if first != "title":
                word = next(w for w in words if w in lowered[first])
                snippet = _snippet(texts[first], word)
        results.append({**card(graph, issue.id), "matched": matched, "snippet": snippet})
    # Title hits first, then open before closed, then priority and id.
    results.sort(key=lambda r: ("title" not in r["matched"], r["status"] == "closed", _prio(r), r["id"]))
    return results


def facets(graph: Graph) -> dict[str, list[str]]:
    """The values present in the data, for filter drop-downs."""
    issues = graph.issues.values()
    return {
        "status": sorted({i.status for i in issues if i.status}),
        "issue_type": sorted({i.issue_type for i in issues if i.issue_type}),
        "label": sorted({label for i in issues for label in i.labels}),
        "assignee": sorted({p for i in issues for p in (i.assignee, i.owner) if p}),
        "epic": sorted(i.id for i in issues if i.issue_type == "epic"),
    }


# -- feed filters ---------------------------------------------------------------------


def epic_ancestors(graph: Graph, issue_id: str) -> list[str]:
    """Every epic above the issue, nearest first (the issue itself if it is an epic)."""
    found: list[str] = []
    seen: set[str] = set()
    node: str | None = issue_id
    while node and node not in seen:
        seen.add(node)
        issue = graph.issues.get(node)
        if issue is not None and issue.issue_type == "epic":
            found.append(node)
        node = graph.parent.get(node)
    return found


def filter_events(
    events: Iterable[Mapping[str, Any]],
    graphs: Mapping[str, Graph],
    project: str | None = None,
    epic: str | None = None,
    label: str | None = None,
    actor: str | None = None,
    status: str | None = None,
) -> list[Mapping[str, Any]]:
    """Feed filters. Epic matches any epic above the issue; label and status match the
    issue as it is now (status: bd's own status, e.g. in_progress or closed)."""
    result = []
    for e in events:
        if project and e.get("project") != project:
            continue
        if actor and e.get("actor") != actor:
            continue
        graph = graphs.get(e.get("project", ""))
        if epic and (graph is None or epic not in epic_ancestors(graph, e["issue_id"])):
            continue
        if label or status:
            issue = graph.issues.get(e["issue_id"]) if graph else None
            if issue is None or (label and label not in issue.labels) or (status and issue.status != status):
                continue
        result.append(e)
    return result


# -- the project list (overview) ----------------------------------------------

PROJECT_SHOWS = {
    "all": "All",
    "attention": "Needs attention",
    "active": "In progress",
    "stale": "Not updating",
}


def attention_count(attention: Mapping[str, list] | None) -> int:
    return sum(len(v) for v in (attention or {}).values())


NO_GROUP = "Other projects"


def project_list(items: Iterable[Mapping[str, Any]], q: str = "", show: str = "all", group: str = "") -> dict[str, Any]:
    """The overview's rows: projects filtered by name or path, by what they need and
    by group, sorted by name.

    Sorted by name, not by urgency, so a row does not move while it is being
    tapped; the "Needs attention" filter is the triage view. `tally` counts
    every project in each filter, so the choices can say how many they hold.
    When any project has a group, `sections` splits the rows by group (named
    groups by name, then the ungrouped ones) with a short summary for each.
    """
    rows = []
    for p in items:
        counts = p.get("counts") or {}
        rows.append({**p,
                     "attention_count": attention_count(p.get("attention")),
                     "in_progress": counts.get("in_progress", 0)})
    keep = {
        "all": lambda r: True,
        "attention": lambda r: r["attention_count"] > 0 or r.get("stale") or bool(r.get("warnings")),
        "active": lambda r: r["in_progress"] > 0,
        "stale": lambda r: bool(r.get("stale")),
    }
    show = show if show in keep else "all"
    groups = sorted({r["group"] for r in rows if r.get("group")}, key=str.casefold)
    group = group if group in groups or (group == NO_GROUP and groups) else ""
    words = q.casefold().split()
    matching = [r for r in rows
                if all(w in f"{r.get('name', '')} {r.get('path', '')} {r.get('group') or ''}".casefold() for w in words)
                and (not group or (r.get("group") or NO_GROUP) == group)]
    shown = sorted((r for r in matching if keep[show](r)), key=lambda r: str(r.get("name", "")).casefold())
    sections = []
    if groups:
        for name in [*groups, NO_GROUP]:
            members = [r for r in shown if (r.get("group") or NO_GROUP) == name]
            if members:
                sections.append({
                    "name": name,
                    "rows": members,
                    "in_progress": sum(r["in_progress"] for r in members),
                    "attention": sum(1 for r in members if keep["attention"](r)),
                })
    return {
        "rows": shown,
        "sections": sections,
        "groups": groups,
        "group": group,
        "total": len(rows),
        "tally": {k: sum(1 for r in matching if f(r)) for k, f in keep.items()},
        "q": q,
        "show": show,
    }


# -- dashboard cards ------------------------------------------------------------

# The parts of the not-closed work, in bar order. Colors are fixed per part
# (app.css, .viz) and were checked with the dataviz validator in both modes.
WORK_PARTS = [
    ("in_progress", "In progress"),
    ("ready", "Ready"),
    ("blocked", "Blocked"),
    ("deferred", "Deferred"),
    ("waiting", "Open, not ready"),
]
ACTIVITY_DAYS = 14
CARD_MILESTONES = 4


def work_split(graph: Graph) -> list[dict[str, Any]]:
    """Every issue that is not closed, in exactly one part (bd decides ready and blocked)."""
    counts = {k: 0 for k, _ in WORK_PARTS}
    for issue in graph.issues.values():
        if issue.is_closed:
            continue
        if issue.status == "deferred":
            counts["deferred"] += 1
        elif issue.status == "in_progress":
            counts["in_progress"] += 1
        elif issue.id in graph.bd_ready:
            counts["ready"] += 1
        elif issue.id in graph.bd_blocked_by:
            counts["blocked"] += 1
        else:
            counts["waiting"] += 1
    total = sum(counts.values())
    return [{"key": k, "label": label, "count": counts[k],
             "share": counts[k] / total if total else 0.0} for k, label in WORK_PARTS]


def milestones(graph: Graph) -> dict[str, Any]:
    """Epics as milestones: open ones with progress (an epic with no children yet says so), and how many are done."""
    all_epics = [i for i in graph.issues.values() if i.issue_type == "epic"]
    open_ones = epics(graph)
    return {
        "open": open_ones,
        "done": sum(1 for i in all_epics if i.is_closed),
        "total": len(all_epics),
    }


def activity(graph: Graph, now: datetime | None = None, days: int = ACTIVITY_DAYS) -> dict[str, Any]:
    """Issues closed per day (UTC) over the last `days` days, from bd's closed_at."""
    today = (now or datetime.now(UTC)).date()
    first = today - timedelta(days=days - 1)
    per_day = {first + timedelta(days=n): 0 for n in range(days)}
    for issue in graph.issues.values():
        if not issue.is_closed or not issue.closed_at:
            continue
        try:
            day = datetime.fromisoformat(issue.closed_at).astimezone(UTC).date()
        except ValueError:
            continue
        if day in per_day:
            per_day[day] += 1
    peak = max(per_day.values(), default=0)
    return {
        "days": [{"date": d.isoformat(), "label": d.strftime("%a %d %b"), "count": c,
                  "height": c / peak if peak else 0.0} for d, c in per_day.items()],
        "total": sum(per_day.values()),
        "peak": peak,
    }


def current_milestone(graph: Graph) -> dict[str, Any] | None:
    """The open epic the work is on: the first in the project page's order (not blocked, then
    priority, then id) that has children. None when there is none."""
    for epic in epics(graph):
        if epic["children_total"]:
            return {"id": epic["id"], "title": epic["title"],
                    "closed": epic["children_closed"], "total": epic["children_total"]}
    return None


def status_line(graph: Graph, counts: Mapping[str, int], attention: Mapping[str, list]) -> dict[str, Any]:
    """The few numbers a status line has room for (the companion mod's, design.md)."""
    return {
        "in_progress": counts.get("in_progress", 0),
        "ready": counts.get("ready", 0),
        "blocked": counts.get("blocked", 0),
        "quiet": len(attention.get("quiet", ())),
        "blocked_in_progress": len(attention.get("in_progress_but_blocked", ())),
        "milestone": current_milestone(graph),
    }


def dashboard(graph: Graph, now: datetime | None = None) -> dict[str, Any]:
    total = len(graph.issues)
    closed = sum(1 for i in graph.issues.values() if i.is_closed)
    return {
        "total": total,
        "closed": closed,
        # None when the project has no verified_label: the page then says nothing about it
        "verified": sum(1 for i in graph.issues if graph.is_verified(i)) if graph.verified_label else None,
        "done_share": closed / total if total else 0.0,
        "work": work_split(graph),
        "milestones": milestones(graph),
        "activity": activity(graph, now),
    }


# -- people ---------------------------------------------------------------------------
# Who has claimed what and what has stalled, across the projects a reader may see
# (minuit-5ou; owner's choices q21-q23). A person is a name bd records: an issue's
# assignee, or the actor of a change or heartbeat. The companion mod names each
# subagent `<agent type>-<6 hex>`; those are grouped by agent type.

PEOPLE_WINDOW = timedelta(days=7)
# What a row in a list of people shows; the rest is on the person's own page. On ten projects
# of 2,000 issues the page was over 300 KB with everything on it, and nobody reads that far.
ROW_ISSUES = 5
ROW_MEMBERS = 5
UNASSIGNED_SHOWN = 20
SUBAGENT_ACTOR = re.compile(r"^(?P<kind>[A-Za-z][\w.-]*?)-[0-9a-f]{6}$")


def person_href(name: str) -> str:
    """The person page's path. Names are agent-written and may hold '/', '?' or '#', so
    all of it is encoded (the route takes the rest of the path)."""
    return "/people/" + quote(name, safe="")


def agent_type(name: str) -> str | None:
    """The agent type in a companion subagent name such as general-purpose-afccf9."""
    m = SUBAGENT_ACTOR.match(name)
    return m["kind"] if m else None


@dataclass
class PeopleSource:
    """One project's part of the people view: its graph and its recent events."""
    slug: str
    name: str
    graph: Graph
    events: list[Mapping[str, Any]]
    stale_minutes: int
    truncated: bool = False  # the event scan hit its cap, so older changes in the window are missing


def ago(moment: datetime | None, now: datetime) -> str | None:
    """'just now', '5 min ago', '3 h ago', '2 days ago' (live.js keeps the first three current)."""
    if moment is None:
        return None
    seconds = max(0.0, (now - moment).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    return f"{days} day{'s' if days > 1 else ''} ago"


def duration(minutes: int) -> str:
    """A span for people: '45 min', '5 h', '33 days'."""
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 24 * 60:
        return f"{minutes // 60} h"
    days = minutes // (24 * 60)
    return f"{days} day{'s' if days > 1 else ''}"


def _closers(events: list[Mapping[str, Any]]) -> dict[str, str]:
    """Who closed each issue: the actor bd recorded for its latest close (events newest first)."""
    closers: dict[str, str] = {}
    for e in events:
        if e.get("kind") == "closed" and e.get("actor") and e.get("issue_id"):
            closers.setdefault(e["issue_id"], e["actor"])
    return closers


def _first_issues(groups: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The first issues of a per-project list, stalled ones first, still grouped by project."""
    ranked = sorted((i["stalled"] is None, at) for at, i in enumerate(i for g in groups for i in g["issues"]))
    kept = {at for _, at in ranked[:limit]}
    out, at = [], 0
    for g in groups:
        issues = [i for n, i in enumerate(g["issues"], at) if n in kept]
        at += len(g["issues"])
        if issues:
            out.append({**g, "issues": issues})
    return out


def people(sources: Iterable[PeopleSource], now: datetime | None = None) -> dict[str, Any]:
    """Each person's in-progress issues by project (stalled ones marked), what they
    closed in the last 7 days, and when they were last seen; subagents grouped by type."""
    now = now or datetime.now(UTC)
    since = now - PEOPLE_WINDOW
    found: dict[str, dict[str, Any]] = {}
    unassigned: list[dict[str, Any]] = []
    truncated: list[str] = []

    def person(name: str) -> dict[str, Any]:
        if name not in found:
            found[name] = {"name": name, "agent_type": agent_type(name), "projects": {}, "closed": [],
                           "last_seen": None, "stalled": 0, "in_progress": 0}
        return found[name]

    for src in sources:
        if src.truncated:
            truncated.append(src.name)
        events = sorted(src.events, key=lambda e: e.get("at") or "", reverse=True)
        attn = attention(src.graph, events, src.stale_minutes, now)
        closers = _closers(events)
        stalled = {i["id"]: "blocked" for i in attn["in_progress_but_blocked"]}
        for q in attn["quiet"]:
            stalled.setdefault(q["id"], f"quiet {duration(q['quiet_minutes'])}")

        for issue in src.graph.issues.values():
            if issue.status == "in_progress":
                item = {**card(src.graph, issue.id), "stalled": stalled.get(issue.id),
                        "project": src.slug, "project_name": src.name}
                if not issue.assignee:
                    unassigned.append(item)
                    continue
                p = person(issue.assignee)
                p["projects"].setdefault(src.slug, {"slug": src.slug, "name": src.name, "issues": []})
                p["projects"][src.slug]["issues"].append(item)
                p["in_progress"] += 1
                p["stalled"] += item["stalled"] is not None
            elif issue.is_closed:
                closed_at = parse_time(issue.closed_at)
                if closed_at is None or closed_at < since:
                    continue
                who = closers.get(issue.id) or issue.assignee
                if who:
                    person(who)["closed"].append({**card(src.graph, issue.id), "closed_at": closed_at,
                                                  "project": src.slug, "project_name": src.name})

        for e in events:
            at, actor = parse_time(e.get("at")), e.get("actor")
            if not actor or at is None or at < since:
                continue
            p = person(actor)
            if p["last_seen"] is None or at > p["last_seen"]:
                p["last_seen"] = at

    for p in found.values():
        p["projects"] = sorted(p["projects"].values(), key=lambda g: g["name"].lower())
        for g in p["projects"]:
            g["issues"].sort(key=lambda i: (i["stalled"] is None, i["id"]))
        p["closed"].sort(key=lambda c: c["closed_at"], reverse=True)
        p["first"] = _first_issues(p["projects"], ROW_ISSUES)
        p["more"] = max(0, p["in_progress"] - ROW_ISSUES)

    def order(p: Mapping[str, Any]) -> tuple:
        seen = p["last_seen"].timestamp() if p["last_seen"] else 0.0
        return (p["in_progress"] == 0, -seen, p["name"].lower())

    rows: list[dict[str, Any]] = []
    groups: dict[str, dict[str, Any]] = {}
    for p in sorted(found.values(), key=order):
        kind = p["agent_type"]
        if kind is None:
            p["group"] = False
            rows.append(p)
            continue
        if kind not in groups:
            groups[kind] = {"group": True, "name": kind, "members": [], "in_progress": 0, "stalled": 0,
                            "closed_count": 0, "last_seen": None}
            rows.append(groups[kind])
        g = groups[kind]
        g["members"].append(p)
        g["in_progress"] += p["in_progress"]
        g["stalled"] += p["stalled"]
        g["closed_count"] += len(p["closed"])
        if p["last_seen"] and (g["last_seen"] is None or p["last_seen"] > g["last_seen"]):
            g["last_seen"] = p["last_seen"]
    rows.sort(key=order)
    for item in [*found.values(), *groups.values()]:
        item["href"] = person_href(item["name"])
        item["seen"] = ago(item["last_seen"], now)
        item["recent"] = item["last_seen"] is not None and now - item["last_seen"] < timedelta(days=1)
    for p in found.values():
        for c in p["closed"]:
            c["closed_ago"] = ago(c["closed_at"], now)
    unassigned.sort(key=lambda i: (i["project_name"].lower(), i["id"]))
    first = sorted(unassigned, key=lambda i: i["stalled"] is None)[:UNASSIGNED_SHOWN]
    shown = {(i["project"], i["id"]) for i in first}
    left = Counter((i["project"], i["project_name"]) for i in unassigned if (i["project"], i["id"]) not in shown)
    return {"rows": rows, "people": found, "unassigned": unassigned, "since": since, "row_members": ROW_MEMBERS,
            "unassigned_first": first,
            "unassigned_more": [{"slug": slug, "name": name, "count": n} for (slug, name), n in left.items()],
            "truncated": truncated, "window_days": PEOPLE_WINDOW.days}
