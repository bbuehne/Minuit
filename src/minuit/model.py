"""Issues and the dependency graph between them.

Ready and blocked state shown to the user always comes from bd (the
`bd_ready` / `bd_blocked_by` fields). The graph's own derivation of blocked
state exists for three things only: explaining *why* something is blocked
(the chain through parent epics), predicting what closing an issue would
unblock, and a consistency check that warns when Minuit's reading of the
data disagrees with bd's.

Semantics, as bd 1.2.2 behaves (docs/design.md, Dependency semantics):
- Only `blocks` links are prerequisites. Every other link type is context.
- A blocker is satisfied only when it is closed; deferred blockers still block.
- An issue whose parent is blocked is blocked too, at every level. bd names the
  nearest parent as its blocker only when the issue has no open blocker of its
  own; otherwise it lists just the direct blockers.
- Only `open` issues can be ready. Blocked issues may be open, in progress or
  deferred.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

BLOCKS = "blocks"
PARENT_CHILD = "parent-child"
CLOSED = "closed"
# Statuses bd counts as done. bd 1.2.2 lets a project add its own (`bd config set
# status.custom "wontfix:done"`); those come from `bd statuses` with each snapshot.
DONE_DEFAULT: frozenset[str] = frozenset({CLOSED})


@dataclass(frozen=True)
class Dependency:
    issue_id: str
    depends_on_id: str
    type: str


@dataclass
class Issue:
    """One issue as bd reports it. Unknown fields are kept in `extra`; missing ones are None."""

    id: str
    title: str | None = None
    status: str | None = None
    priority: int | None = None
    issue_type: str | None = None
    description: str | None = None
    notes: str | None = None
    close_reason: str | None = None
    assignee: str | None = None
    owner: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    started_at: str | None = None
    closed_at: str | None = None
    parent: str | None = None
    labels: tuple[str, ...] = ()
    dependencies: tuple[Dependency, ...] = ()
    comment_count: int | None = None
    design: str | None = None
    acceptance_criteria: str | None = None
    due_at: str | None = None
    defer_until: str | None = None
    estimated_minutes: int | None = None
    external_ref: str | None = None
    spec_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    done_statuses: frozenset[str] = field(default=DONE_DEFAULT, repr=False, compare=False)

    _SCALARS = (
        "title", "status", "priority", "issue_type", "description", "notes", "close_reason",
        "assignee", "owner", "created_by", "created_at", "updated_at", "started_at",
        "closed_at", "parent", "comment_count", "design", "acceptance_criteria", "due_at", "defer_until",
        "estimated_minutes", "external_ref", "spec_id",
    )

    @classmethod
    def from_bd(cls, data: Mapping[str, Any], done_statuses: Iterable[str] = DONE_DEFAULT) -> Issue:
        known = {"id", "labels", "dependencies", *cls._SCALARS}
        deps = []
        for d in data.get("dependencies") or ():
            try:
                deps.append(Dependency(d["issue_id"], d["depends_on_id"], d.get("type") or BLOCKS))
            except (KeyError, TypeError):
                continue  # a malformed entry is skipped, not fatal
        return cls(
            id=data["id"],
            labels=tuple(data.get("labels") or ()),
            dependencies=tuple(deps),
            extra={k: v for k, v in data.items() if k not in known},
            done_statuses=frozenset(done_statuses),
            **{k: data.get(k) for k in cls._SCALARS},
        )

    @property
    def is_closed(self) -> bool:
        """Done in bd's terms: `closed`, or a custom status in the done category."""
        return self.status in self.done_statuses


@dataclass(frozen=True)
class Edge:
    """A step in a chain: `issue` waits on `on`. kind is "blocks" or "parent"."""

    issue: str
    on: str
    kind: str


@dataclass(frozen=True)
class Downstream:
    """An issue that waits, directly or through a parent, on the selected one.

    becomes_unblocked: closing the selected issue alone would unblock it.
    remaining: the other open root blockers it would still wait on.
    """

    id: str
    edge: Edge
    becomes_unblocked: bool
    remaining: tuple[str, ...]


class Graph:
    def __init__(
        self,
        issues: Iterable[Issue],
        bd_ready: Iterable[str] = (),
        bd_blocked_by: Mapping[str, Iterable[str]] | None = None,
        verified_label: str | None = None,
    ):
        self.issues: dict[str, Issue] = {i.id: i for i in issues}
        # The project's opt-in verified_label (registry): a closed issue carrying it is
        # shown as verified. Minuit never adds the label; off when None.
        self.verified_label = verified_label
        self.bd_ready: frozenset[str] = frozenset(bd_ready)
        self.bd_blocked_by: dict[str, tuple[str, ...]] = {
            k: tuple(v) for k, v in (bd_blocked_by or {}).items()
        }

        self.blockers: dict[str, list[str]] = {}  # issue -> issues it waits on (blocks)
        self.dependents: dict[str, list[str]] = {}  # issue -> issues waiting on it (blocks)
        self.parent: dict[str, str] = {}
        self.children: dict[str, list[str]] = {}
        self.links: list[Dependency] = []  # every non-blocking, non-parent link, for context

        for issue in self.issues.values():
            parent = issue.parent
            for dep in issue.dependencies:
                if dep.issue_id != issue.id:
                    continue
                if dep.type == BLOCKS:
                    self.blockers.setdefault(issue.id, []).append(dep.depends_on_id)
                    self.dependents.setdefault(dep.depends_on_id, []).append(issue.id)
                elif dep.type == PARENT_CHILD:
                    parent = parent or dep.depends_on_id
                else:
                    self.links.append(dep)
            if parent:
                self.parent[issue.id] = parent
                self.children.setdefault(parent, []).append(issue.id)

        self._cycle_members = frozenset(n for c in self.cycles() for n in c)

    @classmethod
    def from_bd(
        cls,
        issues: Iterable[Mapping[str, Any]],
        ready: Iterable[Mapping[str, Any]],
        blocked: Iterable[Mapping[str, Any]],
        done_statuses: Iterable[str] = DONE_DEFAULT,
        verified_label: str | None = None,
    ) -> Graph:
        done = frozenset(done_statuses)
        return cls(
            (Issue.from_bd(i, done) for i in issues),
            bd_ready=(i["id"] for i in ready),
            bd_blocked_by={b["id"]: b.get("blocked_by") or () for b in blocked},
            verified_label=verified_label,
        )

    # -- basic facts -------------------------------------------------------

    def is_verified(self, issue_id: str) -> bool:
        """Closed and carrying the project's verified label (never without one set)."""
        issue = self.issues.get(issue_id)
        return bool(self.verified_label and issue is not None and issue.is_closed
                    and self.verified_label in issue.labels)

    def is_open(self, issue_id: str, assume_closed: frozenset[str] = frozenset()) -> bool:
        """Not closed. An issue missing from the data counts as open: its state is unknown."""
        if issue_id in assume_closed:
            return False
        issue = self.issues.get(issue_id)
        return issue is None or not issue.is_closed

    def in_progress_but_blocked(self) -> list[str]:
        """In progress per beads while bd reports it blocked. Never hidden (design doc)."""
        return sorted(
            i for i, issue in self.issues.items()
            if issue.status == "in_progress" and i in self.bd_blocked_by
        )

    # -- derived blocking (explanations, predictions, consistency) ---------

    def derived_blocked_by(self, issue_id: str, assume_closed: frozenset[str] = frozenset()) -> list[str]:
        """What blocks this issue, in bd's terms: open direct blockers, plus the parent if it is blocked."""
        return self._blocked_by(issue_id, assume_closed, {})

    def _blocked_by(self, issue_id: str, assume_closed: frozenset[str], memo: dict) -> list[str]:
        if issue_id in memo:
            return memo[issue_id]
        if not self.is_open(issue_id, assume_closed):
            memo[issue_id] = []
            return []
        if issue_id in self._cycle_members:
            # A cycle can never be satisfied; report the cycle partners as blockers.
            memo[issue_id] = [b for b in self.blockers.get(issue_id, ()) if b in self._cycle_members]
            return memo[issue_id]
        memo[issue_id] = []  # guard; overwritten below
        result = [b for b in self.blockers.get(issue_id, ()) if self.is_open(b, assume_closed)]
        parent = self.parent.get(issue_id)
        # bd names the blocked parent only when the issue has no open blocker of its own.
        if not result and parent and self._blocked_by(parent, assume_closed, memo):
            result.append(parent)
        memo[issue_id] = result
        return result

    def root_blockers(self, issue_id: str, assume_closed: frozenset[str] = frozenset()) -> list[str]:
        """The open issues that must close before this one is unblocked.

        A direct blocker is a root. A blocked parent is not: its own roots are,
        which is what the design doc means by "the real cause is the epic's own
        blocker".
        """
        roots: list[str] = []
        seen: set[str] = set()

        def walk(node: str) -> None:
            if node in seen:
                return
            seen.add(node)
            for b in self.blockers.get(node, ()):
                if self.is_open(b, assume_closed) and b not in roots:
                    roots.append(b)
            parent = self.parent.get(node)
            if parent and self.derived_blocked_by(parent, assume_closed):
                walk(parent)

        if self.is_open(issue_id, assume_closed):
            walk(issue_id)
        return roots

    def derive_ready_blocked(self) -> tuple[set[str], dict[str, list[str]]]:
        """Minuit's own reading of ready/blocked, for comparison with bd's answer."""
        memo: dict = {}
        blocked: dict[str, list[str]] = {}
        ready: set[str] = set()
        for issue_id, issue in self.issues.items():
            by = self._blocked_by(issue_id, frozenset(), memo)
            if by:
                blocked[issue_id] = by
            elif issue.status == "open":
                ready.add(issue_id)
        return ready, blocked

    def disagreements(self) -> dict[str, list[str]]:
        """Issues where Minuit's derivation differs from bd. Empty means they agree."""
        ready, blocked = self.derive_ready_blocked()
        return {
            "ready_only_in_bd": sorted(self.bd_ready - ready),
            "ready_only_in_minuit": sorted(ready - self.bd_ready),
            "blocked_only_in_bd": sorted(set(self.bd_blocked_by) - set(blocked)),
            "blocked_only_in_minuit": sorted(set(blocked) - set(self.bd_blocked_by)),
        }

    # -- chains --------------------------------------------------------------

    def upstream(self, issue_id: str, include_closed: bool = False) -> list[Edge]:
        """Everything that must close first, back to the roots.

        Follows `blocks` links and the step from a child to its parent (when the
        parent has prerequisites of its own). Closed prerequisites are left out
        unless include_closed is set.
        """
        edges: list[Edge] = []
        seen: set[str] = set()
        stack = [issue_id]
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            for b in self.blockers.get(node, ()):
                if include_closed or self.is_open(b):
                    edges.append(Edge(node, b, BLOCKS))
                    stack.append(b)
            parent = self.parent.get(node)
            if parent and self.has_upstream(parent, include_closed):
                edges.append(Edge(node, parent, "parent"))
                stack.append(parent)
        return edges

    def has_upstream(self, node: str, include_closed: bool) -> bool:
        """Whether this issue, or an epic above it, has a prerequisite."""
        seen: set[str] = set()
        at: str | None = node
        while at and at not in seen:
            seen.add(at)
            if any(include_closed or self.is_open(b) for b in self.blockers.get(at, ())):
                return True
            at = self.parent.get(at)
        return False

    def downstream(self, issue_id: str) -> list[Downstream]:
        """Everything that waits on this issue, with what closing it would do.

        Follows dependents through `blocks` links, and from a blocked parent to
        its children. Each entry says whether closing this issue alone would
        unblock it ("becomes ready"), or which other root blockers remain
        ("1 of N remaining").
        """
        closed = frozenset({issue_id})
        result: list[Downstream] = []
        seen = {issue_id}
        frontier = [Edge(d, issue_id, BLOCKS) for d in self.dependents.get(issue_id, ())]
        while frontier:
            edge = frontier.pop(0)
            node = edge.issue
            if node in seen:
                continue
            seen.add(node)
            if not self.is_open(node):
                continue
            remaining = tuple(self.root_blockers(node, closed))
            result.append(Downstream(node, edge, becomes_unblocked=not remaining, remaining=remaining))
            frontier += [Edge(d, node, BLOCKS) for d in self.dependents.get(node, ())]
            frontier += [Edge(c, node, "parent") for c in self.children.get(node, ())]
        return result

    def critical_path(self, issue_id: str) -> list[str]:
        """The longest chain of open issues that must close, in order, before this one.

        Length counts open issues (beads has no time estimates). Ties go to the
        chain whose first step has the higher priority (lower number), then the
        lower id. Returns [root, ..., issue_id]; [issue_id] alone when nothing waits.
        """
        def prio(node: str) -> int:
            p = self.issues[node].priority if node in self.issues else None
            return p if isinstance(p, int) else 99

        def steps(node: str) -> list[str]:
            found = [b for b in self.blockers.get(node, ()) if self.is_open(b)]
            parent = self.parent.get(node)
            if parent and self.is_open(parent) and self.has_upstream(parent, False):
                found.append(parent)
            return found

        # Depth first with a stack of its own: a chain can be longer than Python's recursion
        # limit. A step back into the chain being followed (a cycle) is left out.
        length: dict[str, int] = {}
        before: dict[str, str | None] = {}
        waits_on = {issue_id: steps(issue_id)}
        stack = [(issue_id, iter(waits_on[issue_id]))]
        while stack:
            node, rest = stack[-1]
            step = next((s for s in rest if s not in waits_on), None)
            if step is not None:
                waits_on[step] = steps(step)
                stack.append((step, iter(waits_on[step])))
                continue
            stack.pop()
            best = min((s for s in waits_on[node] if s in length), default=None,
                       key=lambda s: (-length[s], prio(s), s))
            length[node] = 1 + (length[best] if best is not None else 0)
            before[node] = best
        path: list[str] = []
        at: str | None = issue_id
        while at is not None:
            path.append(at)
            at = before[at]
        return path[::-1]

    def cycles(self) -> list[list[str]]:
        """Strongly connected groups in the waits-on graph (blocks + child-to-parent)."""
        graph: dict[str, list[str]] = {}
        for node, bs in self.blockers.items():
            graph.setdefault(node, []).extend(bs)
        for child, parent in self.parent.items():
            graph.setdefault(child, []).append(parent)

        index: dict[str, int] = {}
        low: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        found: list[list[str]] = []
        counter = 0

        # Iterative Tarjan, so deep chains cannot overflow Python's recursion limit.
        for start in list(graph):
            if start in index:
                continue
            work = [(start, iter(graph.get(start, ())))]
            index[start] = low[start] = counter
            counter += 1
            stack.append(start)
            on_stack.add(start)
            while work:
                node, it = work[-1]
                advanced = False
                for nxt in it:
                    if nxt not in index:
                        index[nxt] = low[nxt] = counter
                        counter += 1
                        stack.append(nxt)
                        on_stack.add(nxt)
                        work.append((nxt, iter(graph.get(nxt, ()))))
                        advanced = True
                        break
                    if nxt in on_stack:
                        low[node] = min(low[node], index[nxt])
                if advanced:
                    continue
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        group.append(member)
                        if member == node:
                            break
                    if len(group) > 1 or node in graph.get(node, ()):
                        found.append(sorted(group))
        return found
