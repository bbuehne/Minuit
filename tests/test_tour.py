"""The feature tour (tour.py): what is in use and what fits, from what Minuit already holds.
Shown only when asked; label settings are suggested only for labels a project already
uses, and the roadmap record is never suggested."""

from fastapi.testclient import TestClient

from minuit import create_app, tour
from minuit.bd import RawSnapshot
from minuit.events import HEARTBEAT, INTERACTIONS, Event
from minuit.model import Graph
from minuit.monitor import ProjectMonitor
from minuit.registry import Auth, Config, Project

ISSUES = [
    {"id": "app-1", "title": "Epic", "issue_type": "epic", "status": "open"},
    {"id": "app-2", "title": "Done and checked", "status": "closed", "labels": ["reviewed", "model:opus"]},
    {"id": "app-3", "title": "Dropped", "status": "closed", "labels": ["duplicate", "model:sonnet"]},
    {"id": "app-4", "title": "Open", "status": "open", "labels": ["reviewed"]},
]


def facts(project: Project | None = None, issues=ISSUES, counts=None, roadmap=False) -> tour.ProjectFacts:
    p = project or Project(name="App", path=".", project_id="pid")
    return tour.ProjectFacts(name=p.name, project=p, graph=Graph.from_bd(issues, [], []),
                             has_roadmap=roadmap, actor_counts=counts or {})


def keys(lines: list[tour.Line]) -> list[str]:
    return [x.key for x in lines]


def test_labels_a_project_already_uses_suggest_their_settings():
    t = tour.tour(Config(), [facts()])
    assert {"verified", "dismissed", "lanes"} <= set(keys(t.suggested))
    verified = next(x for x in t.suggested if x.key == "verified")
    assert "'reviewed'" in verified.text and verified.projects == ["App"]
    assert "#verified_label" in verified.doc
    lanes = next(x for x in t.suggested if x.key == "lanes")
    assert "'model:'" in lanes.text


def test_without_such_labels_nothing_is_asked_for():
    plain = [{"id": "a-1", "title": "x", "status": "closed"}]
    t = tour.tour(Config(), [facts(issues=plain)])
    assert not {"verified", "dismissed", "gates", "lanes"} & set(keys(t.suggested))
    assert not {"verified", "dismissed", "gates", "lanes"} & set(keys(t.available))


def test_settings_that_are_set_show_as_in_use():
    p = Project(name="App", path=".", project_id="pid", verified_label="reviewed", dismissed_label="duplicate",
                lane_prefixes=("model:",), group="Work")
    t = tour.tour(Config(), [facts(p, roadmap=True)])
    assert {"verified", "dismissed", "lanes", "groups", "roadmap"} <= set(keys(t.in_use))
    assert not {"verified", "dismissed", "lanes"} & set(keys(t.suggested))


def test_the_roadmap_record_is_listed_as_available_never_suggested():
    t = tour.tour(Config(), [facts()])
    assert "roadmap" in keys(t.available) and "roadmap" not in keys(t.suggested)


def test_heartbeats_and_subagent_names_come_from_stored_changes():
    none_yet = tour.tour(Config(), [facts(counts={(INTERACTIONS, "barry"): 12})])
    assert "heartbeats" in keys(none_yet.suggested)

    names_missing = tour.tour(Config(), [facts(counts={(INTERACTIONS, "barry"): 12,
                                                       (HEARTBEAT, "general-purpose-afccf9"): 30})])
    assert "heartbeats" in keys(names_missing.in_use)
    line = next(x for x in names_missing.suggested if x.key == "actor_names")
    assert "general-purpose-afccf9" in line.text and "setActor" in line.text

    named = tour.tour(Config(), [facts(counts={(INTERACTIONS, "general-purpose-afccf9"): 3,
                                               (HEARTBEAT, "general-purpose-afccf9"): 30})])
    assert "actor_names" in keys(named.in_use) and "actor_names" not in keys(named.suggested)


def test_remote_access_brings_readers_and_the_app_into_view():
    local = tour.tour(Config(), [facts(), facts(Project(name="B", path=".", project_id="b"))])
    assert "remote" in keys(local.available)
    assert "readers" not in keys(local.available) and "pwa" not in keys(local.suggested)

    signed_in = Config(auth=Auth(provider="cloudflare-access", required=True))
    remote = tour.tour(signed_in, [facts(), facts(Project(name="B", path=".", project_id="b"))])
    assert "remote" in keys(remote.in_use)
    assert "pwa" in keys(remote.suggested)
    readers = next(x for x in remote.available if x.key == "readers")  # only matters if others sign in
    assert readers.projects == ["App", "B"]  # one line naming every project it fits


def test_many_projects_suggest_groups():
    many = [facts(Project(name=f"P{i}", path=".", project_id=f"p{i}")) for i in range(5)]
    assert "groups" in keys(tour.tour(Config(), many).suggested)
    assert "groups" not in keys(tour.tour(Config(), many[:4]).suggested)


class NoBd:
    def snapshot(self):
        raise AssertionError("not called")


def test_the_page_and_the_api(tmp_path):
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        issues = ISSUES
        m = ProjectMonitor(Project(name="App <i>", path=tmp_path, project_id="pid"), app.state.store, NoBd(),
                           roadmap_dir=tmp_path / "roadmaps")
        m._adopt(RawSnapshot(issues=issues, ready=[], blocked=[], bd_version="1.2.2"))
        app.state.monitors = {"app": m}
        app.state.store.add_events("app", [Event(at="2026-12-12T10:00:00Z", kind="heartbeat", issue_id="app-4",
                                                 actor="general-purpose-afccf9", source=HEARTBEAT, source_id="h1")])
        page = c.get("/tour").text
        api = c.get("/api/tour", params={"project_id": "pid"}).json()
        other = c.get("/api/tour", params={"project_id": "someone-else"}).json()
        settings = c.get("/settings").text
    assert "Feature tour" in page and "Might help" in page and "Verified closes" in page
    assert "App &lt;i&gt;" in page and "App <i>" not in page
    assert api["projects"] == ["App <i>"]
    assert "verified" in keys_of(api["suggested"]) and "heartbeats" in keys_of(api["in_use"])
    assert other["projects"] == [] and "remote" in keys_of(other["available"])
    assert 'href="http://127.0.0.1/tour"' in settings or 'href="/tour"' in settings


def keys_of(lines: list[dict]) -> list[str]:
    return [x["key"] for x in lines]
