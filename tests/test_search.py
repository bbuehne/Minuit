"""Search and filters (milestone 5)."""

import json
from pathlib import Path

import pytest

from minuit import views
from minuit.model import Dependency, Graph, Issue
from minuit.views import SearchQuery

FIXTURES = Path(__file__).parent / "fixtures"


def issue(i, **kw):
    kw.setdefault("status", "open")
    kw.setdefault("priority", 2)
    kw.setdefault("issue_type", "task")
    return Issue(i, **kw)


@pytest.fixture
def g():
    return Graph(
        [
            issue("e", title="Printing epic", issue_type="epic"),
            issue("a", title="Export to PDF", description="Uses the print pipeline.", parent="e",
                  labels=("layer:web",), assignee="agent-1"),
            issue("b", title="Settings window", notes="Checkpoint: the spooler TIMEOUT is 30s", parent="e",
                  status="in_progress", priority=1),
            issue("c", title="Old printer bug", status="closed", priority=0),
            issue("d", title="Waits on a", dependencies=(Dependency("d", "a", "blocks"),)),
        ],
        bd_ready=["a", "e"],
        bd_blocked_by={"d": ["a"]},
    )


def ids(results):
    return [r["id"] for r in results]


def test_word_only_in_notes_is_found_with_snippet(g):
    (hit,) = views.search(g, SearchQuery(text="spooler"))
    assert hit["id"] == "b" and hit["matched"] == ["notes"]
    assert "spooler TIMEOUT" in hit["snippet"]


def test_design_and_acceptance_criteria_are_searched():
    g = Graph([issue("x", title="T", design="Use a ring buffer", acceptance_criteria="Survives a restart")])
    assert views.search(g, SearchQuery(text="ring"))[0]["matched"] == ["design"]
    assert views.search(g, SearchQuery(text="ring restart"))[0]["matched"] == ["design", "acceptance_criteria"]


def test_every_word_must_match_any_case(g):
    assert ids(views.search(g, SearchQuery(text="SPOOLER timeout"))) == ["b"]
    assert views.search(g, SearchQuery(text="spooler pdf")) == []


def test_title_hits_rank_first_then_open_then_priority(g):
    # "print" is in a's description, the epic's and c's titles.
    assert ids(views.search(g, SearchQuery(text="print"))) == ["e", "c", "a"]


@pytest.mark.parametrize("query, expected", [
    (SearchQuery(status="in_progress"), ["b"]),
    (SearchQuery(issue_type="epic"), ["e"]),
    (SearchQuery(priority="P0"), ["c"]),
    (SearchQuery(priority="1"), ["b"]),
    (SearchQuery(label="layer:web"), ["a"]),
    (SearchQuery(assignee="agent-1"), ["a"]),
    (SearchQuery(epic="e"), ["b", "a", "e"]),  # no words: priority, then id
    (SearchQuery(state="ready"), ["a", "e"]),
    (SearchQuery(state="blocked"), ["d"]),
    (SearchQuery(text="print", state="ready"), ["e", "a"]),
])
def test_filters(g, query, expected):
    assert ids(views.search(g, query)) == expected


def test_actor_filter_uses_issues_the_actor_touched(g):
    assert ids(views.search(g, SearchQuery(actor="agent-2"), touched_by_actor={"c"})) == ["c"]
    assert views.search(g, SearchQuery(actor="agent-2")) == []


def test_empty_query():
    assert SearchQuery().empty and not SearchQuery(state="ready").empty


def test_facets(g):
    f = views.facets(g)
    assert f["status"] == ["closed", "in_progress", "open"]
    assert f["epic"] == ["e"] and f["label"] == ["layer:web"] and f["assignee"] == ["agent-1"]


def test_search_on_synthetic_fixture_matches_bd_ready():
    d = FIXTURES / "synthetic-graph"
    read = lambda f: json.loads((d / f).read_text(encoding="utf-8"))
    graph = Graph.from_bd(read("issues.json"), read("ready.json"), read("blocked.json"))
    assert set(ids(views.search(graph, SearchQuery(state="ready")))) == {i["id"] for i in read("ready.json")}
    assert set(ids(views.search(graph, SearchQuery(state="blocked")))) == {i["id"] for i in read("blocked.json")}
