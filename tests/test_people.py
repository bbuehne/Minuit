"""The people view (minuit-5ou): who is on what, what has stalled, what they
closed this week, when they were last seen; subagents grouped by agent type."""

from datetime import timedelta

from minuit import views
from minuit.model import Graph

NOW = views.parse_time("2026-12-12T12:00:00Z")


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def issue(id, status="open", assignee=None, updated=5, closed=None, deps=()):
    data = {"id": id, "title": f"title {id}", "status": status, "priority": 2, "issue_type": "task",
            "updated_at": at(updated), "created_at": at(10_000)}
    if assignee:
        data["assignee"] = assignee
    if closed is not None:
        data["closed_at"] = at(closed)
    if deps:
        data["dependencies"] = [{"issue_id": id, "depends_on_id": d, "type": "blocks"} for d in deps]
    return data


def graph(issues, blocked=()):
    blocked_rows = [{**i, "blocked_by": list(by)} for i in issues for b, by in blocked if i["id"] == b]
    return Graph.from_bd(issues, [], blocked_rows)


def source(slug, issues, events=(), blocked=(), stale=30, truncated=False):
    return views.PeopleSource(slug=slug, name=slug.title(), graph=graph(issues, blocked), events=list(events),
                              stale_minutes=stale, truncated=truncated)


def test_in_progress_by_project_with_stalled_marked():
    app = source("app", [
        issue("a-1", "in_progress", "ann", updated=5),
        issue("a-2", "in_progress", "ann", updated=90),          # quiet past 30 min
        issue("a-3", "in_progress", "ann", updated=1, deps=["a-9"]),
        issue("a-9", "open"),
    ], blocked=[("a-3", ["a-9"])])
    web = source("web", [issue("w-1", "in_progress", "ann", updated=2)])
    data = views.people([web, app], now=NOW)

    (ann,) = data["rows"]
    assert (ann["name"], ann["group"], ann["in_progress"], ann["stalled"]) == ("ann", False, 4, 2)
    assert [g["slug"] for g in ann["projects"]] == ["app", "web"]  # by project name
    app_issues = ann["projects"][0]["issues"]
    # stalled first, each with why
    assert [(i["id"], i["stalled"]) for i in app_issues] == [
        ("a-2", "quiet 1 h"), ("a-3", "blocked"), ("a-1", None)]


def test_closed_in_the_last_7_days_credits_the_closer():
    app = source("app", [
        issue("a-1", "closed", "ann", closed=60),
        issue("a-2", "closed", "ann", closed=60 * 24 * 8),       # 8 days ago: outside
        issue("a-3", "closed", "ann", closed=30),
        issue("a-4", "closed", None, closed=10),                  # nobody known: not credited
    ], events=[{"issue_id": "a-3", "kind": "closed", "at": at(30), "actor": "bob"}])
    data = views.people([app], now=NOW)
    people = data["people"]
    assert [c["id"] for c in people["ann"]["closed"]] == ["a-1"]
    assert [c["id"] for c in people["bob"]["closed"]] == ["a-3"]  # bd's close actor wins over the assignee
    assert "a-4" not in {c["id"] for p in people.values() for c in p["closed"]}


def test_last_seen_is_the_latest_event_or_heartbeat_in_the_window():
    app = source("app", [issue("a-1", "in_progress", "ann")], events=[
        {"issue_id": "a-1", "kind": "comment", "at": at(50), "actor": "ann"},
        {"issue_id": "a-1", "kind": "heartbeat", "at": at(3), "actor": "ann"},
        {"issue_id": "a-1", "kind": "status", "at": at(60 * 24 * 9), "actor": "carl"},  # too old: not a person
        {"issue_id": "a-1", "kind": "comment", "at": at(1)},  # no actor
    ])
    data = views.people([app], now=NOW)
    assert data["people"]["ann"]["last_seen"] == NOW - timedelta(minutes=3)
    assert "carl" not in data["people"]


def test_subagents_grouped_by_agent_type():
    app = source("app", [
        issue("a-1", "in_progress", "general-purpose-aabbcc", updated=90),
        issue("a-2", "in_progress", "general-purpose-112233"),
        issue("a-3", "closed", "Explore-0a0b0c", closed=20),
        issue("a-4", "in_progress", "orchestrator"),
    ], events=[{"issue_id": "a-2", "kind": "heartbeat", "at": at(2), "actor": "general-purpose-112233"}])
    rows = views.people([app], now=NOW)["rows"]
    by_name = {r["name"]: r for r in rows}
    assert set(by_name) == {"general-purpose", "Explore", "orchestrator"}
    gp = by_name["general-purpose"]
    assert gp["group"] and [m["name"] for m in gp["members"]] == ["general-purpose-112233", "general-purpose-aabbcc"]
    assert (gp["in_progress"], gp["stalled"], gp["last_seen"]) == (2, 1, NOW - timedelta(minutes=2))
    assert by_name["Explore"]["closed_count"] == 1
    assert by_name["orchestrator"]["group"] is False
    # people with work in progress come first, most recently seen first
    assert [r["name"] for r in rows] == ["general-purpose", "orchestrator", "Explore"]


def test_a_row_shows_the_first_few_issues_stalled_first_and_counts_the_rest():
    app = source("app", [issue(f"a-{n}", "in_progress", "ann", updated=1) for n in range(6)])
    web = source("web", [issue("w-0", "in_progress", "ann", updated=1), issue("w-1", "in_progress", "ann", updated=90)])
    ann = views.people([app, web], now=NOW)["people"]["ann"]
    assert [(g["name"], [i["id"] for i in g["issues"]]) for g in ann["first"]] == [
        ("App", ["a-0", "a-1", "a-2", "a-3"]), ("Web", ["w-1"])]
    assert ann["more"] == 3 and sum(len(g["issues"]) for g in ann["projects"]) == 8  # the page has them all


def test_unclaimed_work_past_the_first_few_is_counted_per_project():
    app = source("app", [issue(f"a-{n:02}", "in_progress", updated=1) for n in range(15)])
    web = source("web", [issue(f"w-{n:02}", "in_progress", updated=90 if n == 9 else 1) for n in range(10)])
    data = views.people([app, web], now=NOW)
    assert len(data["unassigned"]) == 25 and len(data["unassigned_first"]) == views.UNASSIGNED_SHOWN
    assert data["unassigned_first"][0]["id"] == "w-09"  # stalled, so it is never among the ones left out
    assert data["unassigned_more"] == [{"slug": "web", "name": "Web", "count": 5}]


def test_agent_type_reads_only_companion_names():
    assert views.agent_type("general-purpose-afccf9") == "general-purpose"
    assert views.agent_type("Explore-0a1b2c") == "Explore"
    assert views.agent_type("Barry") is None
    assert views.agent_type("ann-smith") is None
    assert views.agent_type("x-AABBCC") is None  # the mod writes lower-case hex


def test_unclaimed_work_and_a_capped_scan_are_reported():
    app = source("app", [issue("a-1", "in_progress")], truncated=True)
    data = views.people([app], now=NOW)
    assert [i["id"] for i in data["unassigned"]] == ["a-1"] and data["rows"] == []
    assert data["truncated"] == ["App"]


def test_duration_labels():
    assert [views.duration(m) for m in (45, 90, 60 * 24, 47089)] == ["45 min", "1 h", "1 day", "32 days"]


def test_ago_labels():
    assert [views.ago(NOW - timedelta(seconds=s), NOW) for s in (10, 300, 7200, 86400, 3 * 86400)] == [
        "just now", "5 min ago", "2 h ago", "1 day ago", "3 days ago"]
    assert views.ago(None, NOW) is None


# -- the pages ---------------------------------------------------------------------------

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from test_pages import FIXTURE, ShowRunner

from minuit import create_app
from minuit.bd import RawSnapshot
from minuit.events import Event
from minuit.monitor import ProjectMonitor
from minuit.registry import Config, Project

ANN = "<b>ann</b>"  # agent-written: must come out escaped


def ago_iso(minutes: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


@pytest.fixture
def client(tmp_path):
    read = lambda f: json.loads((FIXTURE / f).read_text(encoding="utf-8"))
    extra = [
        {"id": "syn-p1", "title": "Ann's work", "status": "in_progress", "assignee": ANN,
         "issue_type": "task", "priority": 2, "updated_at": ago_iso(120)},
        {"id": "syn-p2", "title": "Subagent work", "status": "in_progress", "assignee": "general-purpose-aabbcc",
         "issue_type": "task", "priority": 2, "updated_at": ago_iso(1)},
        {"id": "syn-p3", "title": "Done this week", "status": "closed", "assignee": ANN,
         "issue_type": "task", "priority": 2, "closed_at": ago_iso(60)},
    ]
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        m = ProjectMonitor(Project(name="Syn", path=tmp_path, project_id="pid"), app.state.store, ShowRunner())
        m._adopt(RawSnapshot(issues=read("issues.json") + extra, ready=read("ready.json"),
                             blocked=read("blocked.json"), bd_version="1.2.2"))
        app.state.monitors = {"syn": m}
        app.state.store.add_events("syn", [
            Event(ago_iso(5), "heartbeat", "syn-p2", actor="general-purpose-aabbcc", reason="tests passing"),
            Event(ago_iso(90), "note", "syn-p1", "notes", new="ann's checkpoint", actor=ANN),
        ])
        yield c


def test_people_page_lists_people_groups_stalled_and_unclaimed(client):
    page = client.get("/people").text
    assert "&lt;b&gt;ann&lt;/b&gt;" in page and ANN not in page
    assert "1 stalled" in page and "stalled: quiet" in page  # syn-p1, quiet 90 min past 30
    assert "general-purpose" in page and "1 subagent" in page and "general-purpose-aabbcc" in page
    assert "In progress with no assignee" in page and "syn-shb.2" in page  # the fixture's unclaimed issue
    assert "1 closed this week" in page and "Done this week" not in page  # the list is on their own page
    assert '/people">People</a>' in client.get("/").text  # in the top menu
    partial = client.get("/people", params={"partial": "1"}).text
    assert "<html" not in partial and "general-purpose" in partial


def test_person_page_shows_their_work_and_changes(client):
    page = client.get(f"/people/{ANN}").text
    assert "Ann&#39;s work" in page and "Done this week" in page and "ann&#39;s checkpoint" in page
    group = client.get("/people/general-purpose").text
    assert "general-purpose-aabbcc" in group and "Subagent work" in group and "tests passing" in group
    assert client.get("/people/nobody").status_code == 404


def test_the_list_stays_short_and_links_to_the_rest(client):
    def new(id, assignee=None):
        return {"id": id, "title": id, "status": "in_progress", "issue_type": "task", "priority": 2,
                "updated_at": ago_iso(1), **({"assignee": assignee} if assignee else {})}

    m = client.app.state.monitors["syn"]
    extra = ([new(f"syn-m{n}", "max") for n in range(9)] + [new(f"syn-u{n}") for n in range(30)]
             + [new(f"syn-g{n}", f"general-purpose-aaaaa{n}") for n in range(8)])
    m._adopt(RawSnapshot(issues=m.snapshot.issues + extra, ready=m.snapshot.ready, blocked=m.snapshot.blocked,
                         bd_version="1.2.2"))
    page = client.get("/people").text
    assert '<a href="/people/max">4 more in progress</a>' in page and page.count("/issues/syn-m") == 5
    assert '<a href="/people/general-purpose">All 9 general-purpose subagents</a>' in page
    assert "More on the boards:" in page and "/p/syn/board" in page
    assert client.get("/people/max").text.count("/issues/syn-m") == 9
    group = client.get("/people/general-purpose").text
    assert all(f"general-purpose-aaaaa{n}" in group for n in range(8))


def test_any_name_links_to_its_page(client):
    assert views.person_href("a/b?c#d e") == "/people/a%2Fb%3Fc%23d%20e"
    assert client.get(views.person_href(ANN)).status_code == 200
    assert 'href="/people/%3Cb%3Eann%3C%2Fb%3E"' in client.get("/people").text
