"""Per-project access (minuit-080): a reader from elsewhere sees only the projects whose
`readers` list them, on every page, API, the feed, search, settings and the live stream."""

import html
import json
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_pages import ROLES, ShowRunner, snapshot
from test_registry import fake_repo

from minuit import create_app
from minuit import pages_across as across
from minuit.access import Gate
from minuit.events import Event
from minuit.monitor import ProjectMonitor
from minuit.registry import Auth, Config, Project, ProjectProblem, Token, load_config

REMOTE = {"Host": "minuit.example.com"}
ISSUE = ROLES["A2"]


class EmailIsTheToken:
    """Stands in for the signature check: the token is the signed-in email."""

    def verify(self, token):
        return {"email": token}


def as_user(email):
    return {**REMOTE, "Authorization": f"Bearer {email}"}


ALICE, BOB, EVE = as_user("alice@team-a.com"), as_user("bob@team-b.com"), as_user("eve@elsewhere.org")
ANONYMOUS = REMOTE


@pytest.fixture
def client(tmp_path):
    auth = Auth("jwt", required=False, jwt=Token("https://sso.example.com/keys", "https://sso.example.com", "minuit"))
    projects = [
        Project(name="Alpha", path=tmp_path / "a", project_id="a", readers=("alice@team-a.com",)),
        Project(name="Beta", path=tmp_path / "b", project_id="b", readers=("*@team-b.com",)),
        Project(name="Open", path=tmp_path / "o", project_id="o"),
    ]
    app = create_app(Config(data_dir=tmp_path, auth=auth))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        app.state.auth_gate = Gate(auth, EmailIsTheToken())
        # The settings page lists the config's projects; the monitors are made here, without bd.
        app.state.config = replace(app.state.config, projects=tuple(projects))
        monitors = {}
        for p in projects:
            m = ProjectMonitor(p, app.state.store, ShowRunner())
            m._adopt(snapshot())
            monitors[p.slug] = m
            app.state.store.add_events(p.slug, [
                Event("2026-12-11T01:00:00Z", "note", ISSUE, "notes", new=f"marker-{p.slug}")])
        app.state.monitors = monitors
        yield c


def seen(page: str) -> set[str]:
    return {slug for slug in ("alpha", "beta", "open") if f"marker-{slug}" in page or f"/p/{slug}" in page}


@pytest.mark.parametrize("who, expected", [
    ({}, {"alpha", "beta", "open"}),  # this computer
    (ALICE, {"alpha", "open"}),
    (BOB, {"beta", "open"}),
    (EVE, {"open"}),
    (ANONYMOUS, {"open"}),
])
def test_each_reader_sees_only_their_projects(client, who, expected):
    assert seen(client.get("/", headers=who).text) == expected
    assert seen(client.get("/feed", headers=who).text) == expected
    assert {p["slug"] for p in client.get("/api/projects", headers=who).json()} == expected
    assert set(client.get("/healthz", headers=who).json()["projects"]) == expected
    assert {p["slug"] for p in client.get("/api/status", headers=who).json()} == expected
    assert {n.lower() for n in client.get("/api/tour", headers=who).json()["projects"]} == expected
    tour_page = client.get("/tour", headers=who).text
    assert {n for n in ("Alpha", "Beta") if n in tour_page} == {n for n in ("Alpha", "Beta") if n.lower() in expected}
    search = client.get("/search", params={"q": "a"}, headers=who).text
    assert {s for s in ("alpha", "beta", "open") if f'value="{s}"' in search} == expected  # the project filter
    for slug in ("alpha", "beta", "open"):
        allowed = slug in expected
        for path in (f"/p/{slug}", f"/p/{slug}/board", f"/p/{slug}/insights", f"/p/{slug}/issues/{ISSUE}",
                     f"/p/{slug}/explore/{ISSUE}",
                     f"/api/projects/{slug}/issues/{ISSUE}", f"/api/projects/{slug}/graph/{ISSUE}",
                     f"/api/projects/{slug}/issues/{ISSUE}/raw", f"/api/projects/{slug}/events",
                     f"/feed?project={slug}"):
            status = client.get(path, headers=who).status_code
            assert (status == 200) is allowed, (path, status)
            if not allowed:
                assert status == 404  # as if it did not exist


def test_settings_lists_only_the_readers_projects(client):
    page = client.get("/settings", headers=ALICE).text
    assert "Alpha" in page and "Open" in page and "Beta" not in page
    assert "alice@team-a.com" in page and "everyone who gets in" in page  # Alpha's and Open's readers
    assert "Beta" in client.get("/settings").text


def test_config_problem_is_not_spelled_out_to_a_limited_reader(client):
    client.app.state.config_error = "project #2 'C:/secret/team-b-repo' is not a beads repo"
    assert "team-b-repo" not in client.get("/", headers=ALICE).text
    assert "has a problem" in client.get("/", headers=ALICE).text
    assert "team-b-repo" not in json.dumps(client.get("/healthz", headers=ALICE).json())
    assert "team-b-repo" in client.get("/").text  # this computer sees it all


def data_lines(lines, count):
    out = []
    for line in lines:
        if line.startswith("data:"):
            out.append(json.loads(line[5:]))
            if len(out) == count:
                return out
    return out


def test_live_stream_sends_only_the_readers_projects(client):
    hub = client.app.state.hub
    with client.stream("GET", "/api/stream", headers={**ALICE, "Last-Event-ID": "0"}) as response:
        lines = response.iter_lines()
        replay, *statuses = data_lines(lines, 3)  # missed events, then one status per visible project
        assert {e["project"] for e in replay["events"]} == {"alpha", "open"}
        assert {s["project"] for s in statuses} == {"alpha", "open"}
        client.portal.call(hub.publish, {"type": "events", "project": "beta", "events": [{"id": 999}]})
        client.portal.call(hub.publish, {"type": "status", "project": "beta", "status": {}})
        client.portal.call(hub.publish, {"type": "events", "project": "alpha", "events": [{"id": 1000}]})
        (message,) = data_lines(lines, 1)
    assert message["project"] == "alpha"


def test_readers_config(tmp_path):
    repo = fake_repo(tmp_path, "repo")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[[project]]\npath = "{repo.as_posix()}"\nreaders = ["Alice@Team-A.com", "*@team-b.com"]\n',
                   encoding="utf-8")
    assert load_config(cfg).projects[0].readers == ("alice@team-a.com", "*@team-b.com")
    for bad in ('"alice@team-a.com"', '["alice"]', '["*"]', '["a@b@c.com"]', '["*@*.com"]', "[1]"):
        cfg.write_text(f'[[project]]\npath = "{repo.as_posix()}"\nreaders = {bad}\n', encoding="utf-8")
        loaded = load_config(cfg)
        assert loaded.projects == () and "readers" in loaded.problems[0].message
        assert not loaded.problems[0].readable_by("alice@team-a.com")  # unknown readers: nobody elsewhere


@pytest.mark.parametrize("user, ok", [
    ("alice@team-a.com", True), ("ALICE@team-a.com", True), ("al@team-b.com", True),
    ("al@sub.team-b.com", False), ("@team-b.com", False), ("u-42", False), (None, False), ("", False),
])
def test_readable_by(tmp_path, user, ok):
    p = Project(name="x", path=tmp_path, project_id="x", readers=("alice@team-a.com", "*@team-b.com"))
    assert p.readable_by(user) is ok
    assert Project(name="y", path=tmp_path, project_id="y").readable_by(user)  # no list: everyone who gets in


@pytest.mark.parametrize("who, expected", [
    ({}, {"alpha", "beta", "open"}),
    (ALICE, {"alpha", "open"}),
    (EVE, {"open"}),
])
def test_people_come_only_from_the_readers_projects(client, who, expected):
    from datetime import UTC, datetime
    now = datetime.now(UTC).isoformat()
    for slug in ("alpha", "beta", "open"):
        client.app.state.store.add_events(slug, [Event(now, "comment", ISSUE, actor=f"worker-of-{slug}")])
    page = client.get("/people", headers=who).text
    assert {s for s in ("alpha", "beta", "open") if f"worker-of-{s}" in page} == expected
    for slug in ("alpha", "beta", "open"):
        status = client.get(f"/people/worker-of-{slug}", headers=who).status_code
        assert (status == 200) is (slug in expected), (slug, status)


def test_a_project_left_out_is_hidden_from_those_who_may_not_read_it(client):
    """Its repo is offline, say: neither its name nor its stored history may leak (minuit-ng3)."""
    app = client.app
    app.state.monitors.pop("alpha")
    app.state.config = replace(app.state.config, problems=(
        ProjectProblem("Alpha", "C:/alpha was not found", ("alice@team-a.com",)),))
    app.state.config_error = "alpha: something"
    for who, sees in (({}, True), (ALICE, True), (EVE, False), (ANONYMOUS, False)):
        health = client.get("/healthz", headers=who).json()
        assert ("alpha" in health["not_watched"]) is sees
        page = client.get("/", headers=who).text
        assert ("Alpha" in page) is sees and ("alpha: something" in page) is (who == {})
        for path in ("/", "/feed"):
            assert ("marker-alpha" in client.get(path, headers=who).text) is (who == {})


def test_a_search_of_several_projects_shows_a_few_from_each(client, monkeypatch):
    monkeypatch.setattr(across, "SEARCH_EACH_LIMIT", 2)
    params = {"q": "a", "status": "open"}
    page = client.get("/search", params=params).text
    links = {slug: page.count(f"/p/{slug}/issues/") for slug in ("alpha", "beta", "open")}
    assert links == {"alpha": 2, "beta": 2, "open": 2} and "(first 2 shown)" in page
    more = html.unescape(re.search(r'href="([^"]+)">More matches in Alpha<', page)[1])
    assert "project=alpha" in more and "status=open" in more and "q=a" in more
    one = client.get(more).text
    assert one.count("/p/alpha/issues/") > 2 and "/p/beta/issues/" not in one and "More matches" not in one


def test_a_reader_of_one_project_gets_its_full_list(client, monkeypatch):
    monkeypatch.setattr(across, "SEARCH_EACH_LIMIT", 2)
    page = client.get("/search", params={"q": "a"}, headers=EVE).text  # sees only Open
    assert page.count("/p/open/issues/") > 2 and "More matches" not in page
