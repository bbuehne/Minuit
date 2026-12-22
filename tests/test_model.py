import json
from pathlib import Path

import pytest

from minuit.model import BLOCKS, Edge, Graph, Issue

FIXTURES = Path(__file__).parent / "fixtures"
BD_FIXTURES = sorted(p.name for p in FIXTURES.iterdir() if (p / "issues.json").exists())


def load(name: str) -> Graph:
    d = FIXTURES / name
    read = lambda f: json.loads((d / f).read_text(encoding="utf-8"))  # noqa: E731
    return Graph.from_bd(read("issues.json"), read("ready.json"), read("blocked.json"))


@pytest.fixture(scope="module")
def syn():
    """The synthetic graph plus a role -> id lookup (roles are the issue titles)."""
    graph = load("synthetic-graph")
    roles = json.loads((FIXTURES / "synthetic-graph" / "meta.json").read_text(encoding="utf-8"))["roles"]
    return graph, roles


# -- agreement with bd ---------------------------------------------------------


@pytest.mark.parametrize("name", BD_FIXTURES)
def test_derived_ready_and_blocked_sets_equal_bd(name):
    assert load(name).disagreements() == {
        "ready_only_in_bd": [],
        "ready_only_in_minuit": [],
        "blocked_only_in_bd": [],
        "blocked_only_in_minuit": [],
    }


@pytest.mark.parametrize("name", BD_FIXTURES)
def test_derived_blocked_by_reasons_equal_bd(name):
    graph = load(name)
    _, blocked = graph.derive_ready_blocked()
    assert {k: sorted(v) for k, v in blocked.items()} == {
        k: sorted(v) for k, v in graph.bd_blocked_by.items()
    }


def test_fixtures_present():
    assert {"synthetic-graph"} <= set(BD_FIXTURES)
    assert any(n.startswith("folio-") for n in BD_FIXTURES)


# -- semantics -----------------------------------------------------------------


def test_blocking_passes_down_through_nested_epics(syn):
    g, r = syn
    assert g.bd_blocked_by[r["Bsub1"]] == (r["epic-B-sub"],)
    assert g.root_blockers(r["Bsub1"]) == [r["epic-A"]]
    assert g.upstream(r["Bsub1"]) == [
        Edge(r["Bsub1"], r["epic-B-sub"], "parent"),
        Edge(r["epic-B-sub"], r["epic-B"], "parent"),
        Edge(r["epic-B"], r["epic-A"], BLOCKS),
    ]


def test_in_progress_but_blocked_is_reported(syn):
    g, r = syn
    assert g.in_progress_but_blocked() == [r["B2-in-progress"]]


def test_deferred_issue_with_blocker_is_blocked_and_never_ready(syn):
    g, r = syn
    assert r["B3-deferred"] in g.bd_blocked_by
    assert r["D-deferred"] not in g.bd_ready


def test_deferred_blocker_still_blocks(syn):
    g, r = syn
    assert g.root_blockers(r["Z-waits-on-deferred"]) == [r["D-deferred"]]


def test_closed_blocker_is_satisfied(syn):
    g, r = syn
    assert r["W-closed-blocker"] in g.bd_ready
    assert g.upstream(r["W-closed-blocker"]) == []
    assert g.upstream(r["W-closed-blocker"], include_closed=True) == [
        Edge(r["W-closed-blocker"], r["A2"], BLOCKS)
    ]


def test_only_blocks_links_are_prerequisites(syn):
    g, r = syn
    vias = [role for role in r if role.startswith("via-")]
    assert len(vias) == 8
    assert all(r[v] in g.bd_ready for v in vias)
    assert sorted(d.type for d in g.links if d.depends_on_id == r["link-target"]) == sorted(
        v.removeprefix("via-") for v in vias
    )


def test_gate_waits_only_on_open_tasks(syn):
    g, r = syn
    assert g.root_blockers(r["G-gate"]) == [r["A1"]]


# -- downstream markers -------------------------------------------------------------


def test_multi_blocker_dependent_reports_what_remains(syn):
    g, r = syn
    assert sorted(g.root_blockers(r["target"])) == sorted([r["X2"], r["X3"], r["X4"]])
    down = {d.id: d for d in g.downstream(r["X2"])}
    assert down[r["target"]].becomes_unblocked is False
    assert sorted(down[r["target"]].remaining) == sorted([r["X3"], r["X4"]])
    assert down[r["Y-single"]].becomes_unblocked is True
    assert down[r["Y-single"]].remaining == ()


def test_downstream_of_an_epic_blocker_reaches_the_children(syn):
    g, r = syn
    down = {d.id: d for d in g.downstream(r["epic-A"])}
    for role in ("epic-B", "B1", "B2-in-progress", "B3-deferred", "epic-B-sub", "Bsub1"):
        assert down[r[role]].becomes_unblocked, role
    assert down[r["B1"]].edge == Edge(r["B1"], r["epic-B"], "parent")
    assert r["A2"] not in down  # closed issues are not listed


def test_downstream_markers_count_other_roots(syn):
    g, r = syn
    down = {d.id: d for d in g.downstream(r["P3"])}
    assert down[r["P4"]].remaining == (r["Q-side"],)


# -- critical path ------------------------------------------------------------------


def test_critical_path_is_the_longest_open_chain(syn):
    g, r = syn
    assert g.critical_path(r["P4"]) == [r["P1"], r["P2"], r["P3"], r["P4"]]


def test_critical_path_goes_through_parent_epics(syn):
    g, r = syn
    assert g.critical_path(r["Bsub1"]) == [r["epic-A"], r["epic-B"], r["epic-B-sub"], r["Bsub1"]]


def test_critical_path_of_a_free_issue_is_itself(syn):
    g, r = syn
    assert g.critical_path(r["A1"]) == [r["A1"]]


# -- cycles (bd refuses to create them, so this graph is built by hand) ----------


def cyclic_graph() -> Graph:
    def task(i, *blockers):
        return Issue.from_bd({
            "id": i, "status": "open",
            "dependencies": [{"issue_id": i, "depends_on_id": b, "type": "blocks"} for b in blockers],
        })
    return Graph([task("c1", "c3"), task("c2", "c1"), task("c3", "c2"), task("after", "c3"), task("free")])


def test_cycle_is_detected():
    assert cyclic_graph().cycles() == [["c1", "c2", "c3"]]


def test_cycle_does_not_hang_any_query():
    g = cyclic_graph()
    ready, blocked = g.derive_ready_blocked()
    assert ready == {"free"}
    assert set(blocked) == {"c1", "c2", "c3", "after"}
    assert {e.on for e in g.upstream("after")} == {"c1", "c2", "c3"}
    assert len(g.critical_path("after")) <= 4
    assert {d.id for d in g.downstream("c1")} == {"c2", "c3", "after"}


def test_self_loop_is_a_cycle():
    g = Graph([Issue.from_bd({"id": "s", "status": "open",
                              "dependencies": [{"issue_id": "s", "depends_on_id": "s", "type": "blocks"}]})])
    assert g.cycles() == [["s"]]


def test_deep_chain_does_not_hit_recursion_limit():
    n = 3000
    issues = [Issue.from_bd({"id": "n0", "status": "open"})] + [
        Issue.from_bd({"id": f"n{i}", "status": "open",
                       "dependencies": [{"issue_id": f"n{i}", "depends_on_id": f"n{i-1}", "type": "blocks"}]})
        for i in range(1, n)
    ]
    g = Graph(issues)
    assert g.cycles() == []
    assert len(g.upstream(f"n{n-1}")) == n - 1


# -- tolerant parsing -------------------------------------------------------------


def test_issue_parsing_tolerates_schema_drift():
    issue = Issue.from_bd({
        "id": "x-1", "status": "open", "brand_new_field": 7,
        "dependencies": [{"issue_id": "x-1"}, {"issue_id": "x-1", "depends_on_id": "x-2", "type": "blocks"}],
    })
    assert issue.title is None and issue.priority is None and issue.labels == ()
    assert issue.extra == {"brand_new_field": 7}
    assert [d.depends_on_id for d in issue.dependencies] == ["x-2"]


def test_missing_blocker_counts_as_open():
    g = Graph([Issue.from_bd({"id": "a", "status": "open",
                              "dependencies": [{"issue_id": "a", "depends_on_id": "gone", "type": "blocks"}]})])
    assert g.derived_blocked_by("a") == ["gone"]


# -- custom done statuses (minuit-gu1) ------------------------------------------------


def test_a_custom_done_status_counts_as_closed_and_stops_blocking():
    issues = [
        {"id": "a", "status": "wontfix"},
        {"id": "b", "status": "open", "dependencies": [{"issue_id": "b", "depends_on_id": "a", "type": "blocks"}]},
    ]
    plain = Graph.from_bd(issues, [], [])
    assert not plain.issues["a"].is_closed and plain.is_open("a")
    graph = Graph.from_bd(issues, [], [], done_statuses=("closed", "wontfix"))
    assert graph.issues["a"].is_closed and not graph.is_open("a")
    assert graph.root_blockers("b") == []


def test_a_chain_longer_than_pythons_recursion_limit():
    from minuit import views

    n = 3000
    issues = [{"id": f"x-{i}", "title": "t", "status": "open", "priority": 2,
               "dependencies": [{"issue_id": f"x-{i}", "depends_on_id": f"x-{i - 1}", "type": "blocks"}] if i else []}
              for i in range(n)]
    g = Graph.from_bd(issues, [], [])
    assert g.critical_path(f"x-{n - 1}") == [f"x-{i}" for i in range(n)]
    assert len(views.explorer(g, "x-1500", None)["critical_path"]) == 1501


def test_critical_path_ties_and_cycles():
    def issue(id_, *on, p=2):
        return {"id": id_, "title": id_, "status": "open", "priority": p,
                "dependencies": [{"issue_id": id_, "depends_on_id": d, "type": "blocks"} for d in on]}

    g = Graph.from_bd([issue("top", "a", "b", "c"), issue("a"), issue("b", p=1), issue("c", p=1)], [], [])
    assert g.critical_path("top") == ["b", "top"]
    shared = Graph.from_bd([issue("top", "s", "a"), issue("a", "b"), issue("b", "s"), issue("s")], [], [])
    assert shared.critical_path("top") == ["s", "b", "a", "top"]  # s is also reached directly
    loop = Graph.from_bd([issue("a", "b"), issue("b", "a", "c"), issue("c")], [], [])
    assert loop.critical_path("a") == ["c", "b", "a"]
