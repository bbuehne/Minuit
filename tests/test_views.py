import json
from datetime import timedelta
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


# -- overview ------------------------------------------------------------------------


def test_epic_progress_and_blockers(syn):
    g, r = syn
    by_id = {e["id"]: e for e in views.epics(g)}
    a, b = by_id[r["epic-A"]], by_id[r["epic-B"]]
    assert (a["children_closed"], a["children_total"], a["blocked"]) == (1, 2, False)
    assert b["blocked"] and [x["id"] for x in b["root_blockers"]] == [r["epic-A"]]
    assert by_id[r["epic-B-sub"]]["root_blockers"][0]["id"] == r["epic-A"]  # the real cause, not the parent


def test_gates_report_share_of_closed_blockers(syn):
    g, r = syn
    (gate,) = views.gates(g, "gate")
    assert gate["id"] == r["G-gate"]
    assert (gate["blockers_closed"], gate["blockers_total"]) == (1, 2)
    assert [b["id"] for b in gate["open_blockers"]] == [r["A1"]]
    assert views.gates(g, None) == []


def test_attention_in_progress_but_blocked(syn):
    g, r = syn
    att = views.attention(g, [], stale_minutes=30)
    (item,) = att["in_progress_but_blocked"]
    assert item["id"] == r["B2-in-progress"]
    assert [x["id"] for x in item["root_blockers"]] == [r["epic-A"]]


def test_quiet_in_progress_uses_events_not_only_updated_at(syn):
    g, r = syn
    issue = g.issues[r["B2-in-progress"]]
    updated = views.parse_time(issue.updated_at)
    later = updated + timedelta(minutes=45)
    quiet = views.attention(g, [], stale_minutes=30, now=later)["quiet"]
    assert [q["id"] for q in quiet] == [issue.id] and quiet[0]["quiet_minutes"] == 45
    # A comment 10 minutes ago does not move updated_at, but it is a sign of life.
    comment = {"issue_id": issue.id, "kind": "comment", "at": (later - timedelta(minutes=10)).isoformat()}
    assert views.attention(g, [comment], stale_minutes=30, now=later)["quiet"] == []


def test_recently_reopened(syn):
    g, r = syn
    now = views.parse_time("2026-12-11T12:00:00Z")
    events = [
        {"issue_id": r["A1"], "kind": "reopened", "at": "2026-12-11T10:00:00Z", "actor": "agent"},
        {"issue_id": r["X3"], "kind": "reopened", "at": "2026-12-09T10:00:00Z"},  # too old
        {"issue_id": r["A2"], "kind": "reopened", "at": "2026-12-11T11:00:00Z"},  # closed again since
    ]
    reopened = views.attention(g, events, 30, now=now)["reopened"]
    assert [(x["id"], x["actor"]) for x in reopened] == [(r["A1"], "agent")]


# -- board ---------------------------------------------------------------------------


def test_board_columns_follow_bd(syn):
    g, r = syn
    cols = views.board(g).columns
    ids = {name: {c["id"] for c in col} for name, col in cols.items()}
    assert ids["ready"] == set(g.bd_ready)
    assert r["B2-in-progress"] in ids["in_progress"]
    assert r["B3-deferred"] in ids["deferred"] and r["D-deferred"] in ids["deferred"]
    assert ids["blocked"] == {i for i in g.bd_blocked_by if g.issues[i].status == "open"}
    assert {r["A2"], r["X1"]} <= ids["closed"]
    flagged = {c["id"] for c in cols["in_progress"] + cols["deferred"] if c["blocked"]}
    assert flagged == {r["B2-in-progress"], r["B3-deferred"]}
    every = [c["id"] for col in cols.values() for c in col]
    assert len(every) == len(set(every)) == len(g.issues)  # every issue exactly once


def test_board_lanes_by_label_prefix(syn):
    g, r = syn
    b = views.board(g, lane_prefixes=["ga"])
    assert b.lanes == ["gate"]
    assert next(c for c in b.columns["blocked"] if c["id"] == r["G-gate"])["lane"] == "gate"


# -- issue detail ------------------------------------------------------------------------


def test_issue_detail_lists_links_both_ways(syn):
    g, r = syn
    target = views.issue_detail(g, r["link-target"])
    assert sorted(x["kind"] for x in target["related_in"]) == sorted(
        k.removeprefix("via-") for k in r if k.startswith("via-"))
    assert target["waits_on"] == [] and target["waited_on_by"] == []
    x2 = views.issue_detail(g, r["X2"])
    assert {x["id"] for x in x2["waited_on_by"]} == {r["target"], r["Y-single"]}


def test_issue_detail_explains_blocking_through_epics(syn):
    g, r = syn
    d = views.issue_detail(g, r["Bsub1"])
    assert d["parent"]["id"] == r["epic-B-sub"]
    assert d["bd_blocked_by"] == [r["epic-B-sub"]]
    assert [x["id"] for x in d["root_blockers"]] == [r["epic-A"]]
    assert views.issue_detail(g, r["B2-in-progress"])["in_progress_but_blocked"] is True
    assert views.issue_detail(g, "nope") is None


# -- feed filters ---------------------------------------------------------------------


def test_feed_filters(syn):
    g, r = syn
    events = [
        {"project": "syn", "issue_id": r["Bsub1"], "actor": "a1", "kind": "note"},
        {"project": "syn", "issue_id": r["G-gate"], "actor": "a2", "kind": "note"},
        {"project": "other", "issue_id": "x", "actor": "a1", "kind": "note"},
    ]
    graphs = {"syn": g}
    assert len(views.filter_events(events, graphs, project="syn")) == 2
    assert [e["issue_id"] for e in views.filter_events(events, graphs, epic=r["epic-B"])] == [r["Bsub1"]]
    assert [e["issue_id"] for e in views.filter_events(events, graphs, label="gate")] == [r["G-gate"]]
    assert len(views.filter_events(events, graphs, actor="a1")) == 2


# -- Folio, live data shape ---------------------------------------------------------------


def test_folio_overview_counts_and_board_cover_every_issue():
    g = load("folio-2026-12-10")
    cols = views.board(g, ["model:", "layer:"]).columns
    on_board = sum(len(c) for name, c in cols.items() if name != "closed")
    open_issues = sum(1 for i in g.issues.values() if not i.is_closed)
    assert on_board == open_issues
    assert {c["id"] for c in cols["ready"]} == set(g.bd_ready)
    assert views.gates(g, "gate")  # Folio marks gates with the gate label


def test_project_list_filters_by_words_and_need_and_sorts_by_name():
    from minuit.views import project_list

    items = [
        {"slug": "zeta", "name": "Zeta", "path": "C:/dev/zeta", "counts": {"in_progress": 2}, "stale": False,
         "attention": {"quiet": [{"id": "z-1"}], "reopened": []}},
        {"slug": "alpha", "name": "alpha tools", "path": "C:/dev/rimworld-stream-toolkit", "counts": {}, "stale": True,
         "attention": {}},
        {"slug": "mid", "name": "Mid", "path": "C:/dev/mid", "counts": {"in_progress": 0}, "stale": False},
    ]
    every = project_list(items)
    assert [r["slug"] for r in every["rows"]] == ["alpha", "mid", "zeta"]
    assert every["tally"] == {"all": 3, "attention": 2, "active": 1, "stale": 1}
    assert [r["slug"] for r in project_list(items, show="attention")["rows"]] == ["alpha", "zeta"]
    assert [r["slug"] for r in project_list(items, show="active")["rows"]] == ["zeta"]
    assert [r["slug"] for r in project_list(items, q="RIMWORLD stream")["rows"]] == ["alpha"]  # folder words
    assert project_list(items, q="rim", show="active")["rows"] == []
    assert project_list(items, show="bogus")["show"] == "all"
    assert next(r for r in every["rows"] if r["slug"] == "zeta")["attention_count"] == 1


# -- dashboard cards -------------------------------------------------------------


def test_work_split_puts_every_open_issue_in_one_part(syn):
    graph, _ = syn
    parts = {p["key"]: p["count"] for p in views.work_split(graph)}
    open_issues = [i for i in graph.issues.values() if not i.is_closed]
    assert sum(parts.values()) == len(open_issues)
    assert parts["ready"] == len([i for i in open_issues if i.id in graph.bd_ready
                                  and i.status not in ("in_progress", "deferred")])
    assert parts["in_progress"] == len([i for i in open_issues if i.status == "in_progress"])


def test_milestones_count_epics_and_flag_ones_not_broken_down():
    issues = [
        {"id": "x-1", "title": "M1", "status": "closed", "issue_type": "epic"},
        {"id": "x-2", "title": "M2", "status": "open", "issue_type": "epic"},
        {"id": "x-3", "title": "M3 later", "status": "open", "issue_type": "epic"},
        {"id": "x-2.1", "title": "t", "status": "closed", "issue_type": "task",
         "dependencies": [{"issue_id": "x-2.1", "depends_on_id": "x-2", "type": "parent-child"}]},
        {"id": "x-2.2", "title": "t", "status": "open", "issue_type": "task",
         "dependencies": [{"issue_id": "x-2.2", "depends_on_id": "x-2", "type": "parent-child"}]},
    ]
    ms = views.milestones(Graph.from_bd(issues, [], []))
    assert (ms["done"], ms["total"]) == (1, 3)
    progress = {e["id"]: (e["children_closed"], e["children_total"]) for e in ms["open"]}
    assert progress == {"x-2": (1, 2), "x-3": (0, 0)}  # x-3: not broken down yet


def test_activity_counts_closes_per_utc_day_over_14_days():
    from datetime import UTC, datetime

    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    issues = [
        {"id": "a", "status": "closed", "closed_at": "2026-12-11T01:00:00Z"},
        {"id": "b", "status": "closed", "closed_at": "2026-12-10T23:30:00-05:00"},  # 11 Dec UTC
        {"id": "c", "status": "closed", "closed_at": "2026-11-28T00:00:00Z"},  # first day shown
        {"id": "d", "status": "closed", "closed_at": "2026-11-27T23:59:59Z"},  # too old
        {"id": "e", "status": "closed", "closed_at": "not a date"},
        {"id": "f", "status": "open"},
    ]
    a = views.activity(Graph.from_bd(issues, [], []), now)
    assert len(a["days"]) == 14 and a["days"][0]["date"] == "2026-11-28" and a["days"][-1]["date"] == "2026-12-11"
    assert (a["days"][-1]["count"], a["days"][0]["count"], a["total"], a["peak"]) == (2, 1, 3, 2)
    assert a["days"][-1]["height"] == 1.0 and a["days"][0]["height"] == 0.5
