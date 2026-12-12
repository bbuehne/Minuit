"""Dependency explorer (milestone 4), checked against the synthetic fixture built with real bd.

The acceptance shapes from docs/design.md map onto fixture roles: `target`
waits on several blockers (folio-y2u.5), `Bsub1` is blocked through two levels
of epics (folio-u6y.1), and downstream markers are checked on X2, epic-A and A1.
"""

import json
from pathlib import Path

import pytest

from minuit import views
from minuit.model import Graph

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    d = FIXTURES / name
    read = lambda f: json.loads((d / f).read_text(encoding="utf-8"))  # noqa: E731
    return Graph.from_bd(read("issues.json"), read("ready.json"), read("blocked.json"))


@pytest.fixture(scope="module")
def syn():
    roles = json.loads((FIXTURES / "synthetic-graph" / "meta.json").read_text(encoding="utf-8"))["roles"]
    return load("synthetic-graph"), roles


def ids(rows):
    return [r["id"] for r in rows]


def test_target_shows_its_open_blockers(syn):
    g, r = syn
    ex = views.explorer(g, r["target"])
    assert set(ids(ex["upstream"])) == {r["X2"], r["X3"], r["X4"]}
    assert ex["open_upstream"] == 3
    assert all(row["depth"] == 0 and row["via"] == "blocks" for row in ex["upstream"])
    # bd agrees on what blocks it.
    assert set(ex["bd_blocked_by"]) == {r["X2"], r["X3"], r["X4"]}


def test_closed_blockers_appear_only_when_asked(syn):
    g, r = syn
    ex = views.explorer(g, r["target"], include_closed=True)
    rows = {row["id"]: row for row in ex["upstream"]}
    assert set(rows) == {r["X1"], r["X2"], r["X3"], r["X4"]}
    assert rows[r["X1"]]["open"] is False
    assert ex["open_upstream"] == 3
    assert ex["upstream"][-1]["id"] == r["X1"]  # closed ones sort after open ones


def test_bsub1_shows_path_through_two_epic_levels(syn):
    g, r = syn
    ex = views.explorer(g, r["Bsub1"])
    chain = [(row["depth"], row["id"], row["via"]) for row in ex["upstream"]]
    assert chain == [
        (0, r["epic-B-sub"], "parent"),
        (1, r["epic-B"], "parent"),
        (2, r["epic-A"], "blocks"),
    ]
    assert ids(ex["root_blockers"]) == [r["epic-A"]]
    assert ids(ex["critical_path"]) == [r["epic-A"], r["epic-B"], r["epic-B-sub"], r["Bsub1"]]


def test_downstream_markers(syn):
    g, r = syn
    rows = {row["id"]: row for row in views.explorer(g, r["X2"])["downstream"]}
    assert set(rows) == {r["target"], r["Y-single"]}
    assert rows[r["Y-single"]]["becomes_ready"] and rows[r["Y-single"]]["direct"]
    t = rows[r["target"]]
    assert not t["becomes_ready"] and t["direct"]
    assert set(ids(t["remaining"])) == {r["X3"], r["X4"]}  # "1 of 3"


def test_chain_dependents_are_not_direct(syn):
    g, r = syn
    rows = views.explorer(g, r["P1"])["downstream"]
    assert [(row["depth"], row["id"]) for row in rows] == [(0, r["P2"]), (1, r["P3"]), (2, r["P4"])]
    p2, p3, p4 = rows
    assert p2["becomes_ready"] and p2["direct"]
    assert not p3["becomes_ready"] and not p3["direct"]  # still waits on P2
    assert ids(p3["remaining"]) == [r["P2"]]
    assert set(ids(p4["remaining"])) == {r["P3"], r["Q-side"]}


def test_epic_children_collapse_downstream_by_default(syn):
    g, r = syn
    ex = views.explorer(g, r["epic-A"])
    rows = {row["id"]: row for row in ex["downstream"]}
    assert set(rows) == {r["epic-B"]}
    b = rows[r["epic-B"]]
    assert b["becomes_ready"] and b["direct"]
    # B1, B2, B3 (deferred, still open), epic-B-sub and Bsub1 wait through epic-B.
    assert b["collapsed"] == 5

    full = views.explorer(g, r["epic-A"], expand=True)
    got = {(row["depth"], row["id"], row["via"]) for row in full["downstream"]}
    assert (1, r["B1"], "parent") in got and (2, r["Bsub1"], "parent") in got
    assert len(full["downstream"]) == 6
    assert all(row["becomes_ready"] for row in full["downstream"])


def test_selected_epic_children_are_not_downstream(syn):
    g, r = syn
    # epic-B's children are its parts; closing the epic is not what they wait on.
    assert views.explorer(g, r["epic-B"])["downstream"] == []


def test_gate_collapses_unless_selected(syn):
    g, r = syn
    # A1 feeds the gate; the gate itself has nothing downstream, so nothing to hide.
    rows = {row["id"]: row for row in views.explorer(g, r["A1"], gate_label="gate")["downstream"]}
    assert rows[r["G-gate"]]["becomes_ready"]  # A2 is already closed
    assert "collapsed" not in rows[r["G-gate"]]
    # Selected, the gate shows its own blockers in full.
    ex = views.explorer(g, r["G-gate"], gate_label="gate", include_closed=True)
    assert set(ids(ex["upstream"])) == {r["A1"], r["A2"]}


def test_gate_upstream_collapses_when_not_selected():
    # Hand-built: T waits on a gate that waits on three tasks.
    from minuit.model import Issue, Dependency

    def task(i, labels=(), on=()):
        return Issue(i, title=i, status="open", priority=2, issue_type="task", labels=tuple(labels),
                     dependencies=tuple(Dependency(i, o, "blocks") for o in on))

    g = Graph([task("a"), task("b"), task("c"), task("gate", ["gate"], ["a", "b", "c"]), task("t", on=["gate"])])
    rows = views.explorer(g, "t", gate_label="gate")["upstream"]
    assert [(row["id"], row.get("collapsed")) for row in rows] == [("gate", 3)]
    rows = views.explorer(g, "t", gate_label="gate", expand=True)["upstream"]
    assert ids(rows) == ["gate", "a", "b", "c"]


def test_repeat_nodes_expand_once():
    from minuit.model import Issue, Dependency

    def task(i, on=()):
        return Issue(i, title=i, status="open", priority=2, issue_type="task",
                     dependencies=tuple(Dependency(i, o, "blocks") for o in on))

    # Diamond: t waits on l and r, both wait on base.
    g = Graph([task("base"), task("l", ["base"]), task("r", ["base"]), task("t", ["l", "r"])])
    rows = views.explorer(g, "t")["upstream"]
    assert [(row["depth"], row["id"], bool(row.get("repeat"))) for row in rows] == [
        (0, "l", False), (1, "base", False), (0, "r", False), (1, "base", True),
    ]


def test_context_links_and_discovered_tree(syn):
    g, r = syn
    ex = views.explorer(g, r["link-target"])
    kinds = {row["kind"] for row in ex["related_in"]}
    assert {"discovered-from", "supersedes", "related", "tracks"} <= kinds
    assert ids(ex["discovered"]) == [r["via-discovered-from"]]
    # None of them are chain edges.
    assert ex["upstream"] == [] and ex["downstream"] == []


def test_explorer_graph_nodes_and_edges(syn):
    g, r = syn
    data = views.explorer_graph(views.explorer(g, r["Bsub1"]))
    roles = {n["id"]: n["role"] for n in data["nodes"]}
    assert roles[r["Bsub1"]] == "selected" and roles[r["epic-A"]] == "upstream"
    chain = {(e["issue"], e["on"], e["kind"], e["critical"]) for e in data["edges"]}
    assert chain == {
        (r["Bsub1"], r["epic-B-sub"], "parent", True),
        (r["epic-B-sub"], r["epic-B"], "parent", True),
        (r["epic-B"], r["epic-A"], "blocks", True),
    }


def test_unknown_issue(syn):
    g, _ = syn
    assert views.explorer(g, "nope-1") is None
