"""Issue lists sent to Eponine: what is in one, when it goes, and that turning it off deletes it."""

import asyncio
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx2
import pytest
from fastapi.testclient import TestClient

from minuit import create_app, settingsview
from minuit import issuelists as il
from minuit.access import Gate
from minuit.issuelists import ListPublisher, make_list, one_line, read_record
from minuit.model import Graph
from minuit.monitor import Status
from minuit.registry import Auth, Config, Eponine, Project, ProjectProblem, load_config

URL = "https://docket.example.com"
SECRET = "dks_the-secret-key"
NOW = datetime(2026, 12, 23, 16, 43, 15, tzinfo=UTC)


def issue(id="a-1", title="One", status="open", **more):
    return {"id": id, "title": title, "status": status, **more}


def graph(*issues, blocked=(), done=("closed",)):
    return Graph.from_bd(issues, [], [{"id": b, "blocked_by": ["x"]} for b in blocked], done_statuses=done)


def body(listed, as_of=NOW):
    return json.loads(listed.body(as_of))


# -- what is in a list ---------------------------------------------------------------------


def test_a_list_holds_id_title_and_state_and_nothing_else():
    g = graph(issue(description="private words", notes="more", assignee="Sam", owner="Pat"))
    listed = make_list("App", g)
    assert body(listed) == {"format": 1, "name": "App", "asOf": "2026-12-23T16:43:15Z", "partial": False,
                            "issues": [{"id": "a-1", "title": "One", "state": "open"}]}


def test_states():
    g = graph(issue("a"), issue("b"), issue("c", status="in_progress"), issue("d", status="wontfix"),
              issue("e", status="in review!"), issue("f", status="on_hold"), issue("g", status=None),
              issue("h", status="deferred"), issue("i", status="closed"),
              blocked=("b", "c", "h", "i"), done=("closed", "wontfix"))
    assert {i["id"]: i["state"] for i in body(make_list("App", g))["issues"]} == {
        "a": "open", "b": "blocked", "c": "in_progress", "d": "closed", "e": "open", "f": "on_hold", "g": "open",
        "h": "deferred", "i": "closed"}


def test_text_is_made_fit_to_send():
    assert one_line("two\r\nlines\x00 and \x7f\u202eturned\u2066 \ud800end", 300) == "two lines and turned end"
    assert one_line(None, 300) == "" and one_line("é" * 400, 300) == "é" * 300
    listed = make_list("App", graph(issue(title="Café \ud83d"), issue("bad id"), issue("x" * 101)))
    assert body(listed)["issues"] == [{"id": "a-1", "title": "Café", "state": "open"}]
    assert "é".encode() in listed.body(NOW) and body(listed)["partial"] is True


def test_over_a_limit_the_oldest_closed_issues_go_first():
    g = graph(issue("open-old", updated_at="2020-01-01T00:00:00Z"),
              issue("open-new", updated_at="2026-01-01T00:00:00Z"),
              issue("closed-old", status="closed", updated_at="2025-01-01T00:00:00Z"),
              issue("closed-new", status="closed", updated_at="2025-06-01T02:00:00+02:00"))

    def ids(**limits):
        return {i["id"] for i in body(make_list("App", g, **limits))["issues"]}

    assert ids(max_issues=3) == {"open-old", "open-new", "closed-new"}
    assert ids(max_issues=1) == {"open-new"}
    whole = len(make_list("App", g).body(NOW.replace(microsecond=123456)))
    assert len(ids(max_bytes=whole + 8)) == 4 and ids(max_bytes=whole - 8) == {"open-old", "open-new", "closed-new"}


def test_a_large_project_fits_the_request():
    g = graph(*(issue(f"a-{n}", "é" * 300, "closed") for n in range(4000)))
    listed = make_list("App", g)
    size = len(listed.body(NOW.replace(microsecond=123456)))
    assert listed.partial and il.MAX_BYTES - 1000 < size <= il.MAX_BYTES


# -- sending ---------------------------------------------------------------------------------


class Server(httpx2.AsyncBaseTransport):
    """Stands in for Eponine: refuses what its schema/v1 and api/issue_lists.py say it refuses."""

    def __init__(self):
        self.lists, self.calls, self.code, self.keys, self.hold = {}, [], None, set(), None

    async def handle_async_request(self, request):
        sent = await request.aread()
        assert request.url.host == "docket.example.com"
        project = request.url.path.removeprefix("/v1/issue-lists/")
        self.calls.append((request.method, project))
        self.keys.add(request.headers["Authorization"])
        if self.hold is not None:
            await self.hold.wait()
        if self.code == 0:
            raise httpx2.ConnectError("no route")
        if self.code:
            return httpx2.Response(self.code, headers={"Location": "https://evil.example.com/"}, json={})
        if request.method == "DELETE":
            self.lists.pop(project, None)
            return httpx2.Response(200, json={"deleted": True})
        said = json.loads(sent)
        if not acceptable(said) or len(sent) > 1024 * 1024:
            return httpx2.Response(422, json={"detail": "no"})
        before = self.lists.get(project)
        if before and said["asOf"] < before["asOf"]:
            return httpx2.Response(409, json={"detail": "a newer list is already here"})
        self.lists[project] = said
        return httpx2.Response(200, json={"project": project, "changed": True})

    def count(self, method):
        return sum(1 for m, _ in self.calls if m == method)


LINE = re.compile(r"[^\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]*")


def acceptable(said):
    ids = [i["id"] for i in said["issues"]]
    return (set(said) <= {"format", "name", "asOf", "partial", "issues"} and said["format"] == 1
            and 1 <= len(said["name"]) <= 200 and LINE.fullmatch(said["name"])
            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z", said["asOf"])
            and len(ids) == len(set(ids)) <= 5000
            and all(set(i) == {"id", "title", "state"} and re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", i["id"])
                    and len(i["title"]) <= 300 and LINE.fullmatch(i["title"])
                    and re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", i["state"]) for i in said["issues"]))


def project(name="App", pid="id-1", on=True, **more):
    return Project(name=name, path=None, project_id=pid, publish_issues=on, **more)


def monitor(p, *issues):
    return SimpleNamespace(project=p, graph=graph(*(issues or [issue()])),
                           status=Status(loading=False, checked_at=datetime.now(UTC)))


class Setup:
    """A publisher in a folder of its own; `again` is a restart."""

    def __init__(self, folder):
        self.folder, self.server, self.monitors, self.running = folder, Server(), [], []
        (folder / il.KEY_FILE).write_text(SECRET + "\n", encoding="utf-8")

    async def start(self, *projects, **config):
        self.pub = ListPublisher(self.folder / il.KEY_FILE, self.folder / il.RECORD_FILE, lambda: self.monitors,
                                 transport=self.server, tick_s=0.01, gap_s=0.02, retry_s=0.01)
        self.running.append(self.pub)
        await self.use(*projects, **config)
        return self.pub

    async def use(self, *projects, url=URL, problems=(), source="config.toml"):
        self.monitors[:] = [next((m for m in self.monitors if m.project == p), None) or monitor(p) for p in projects]
        await self.pub.apply(Config(projects=tuple(projects), problems=tuple(problems), source=source,
                                    eponine=Eponine(url=url) if url else None))

    async def again(self, *projects, **config):
        await self.pub.stop()
        return await self.start(*projects, **config)

    def kept(self):
        return [(s.project, s.left) for s in read_record(self.folder / il.RECORD_FILE)]


@pytest.fixture
async def setup(tmp_path):
    s = Setup(tmp_path)
    yield s
    for p in s.running:
        await p.stop()


async def until(check):
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.005)


async def a_while():
    await asyncio.sleep(0.15)


async def test_only_projects_turned_on_are_sent(setup):
    await setup.start(project(), project("Private", "id-2", on=False))
    await until(lambda: setup.server.lists)
    await a_while()
    assert set(setup.server.lists) == {"id-1"} and setup.server.keys == {f"Bearer {SECRET}"}
    assert setup.server.calls == [("PUT", "id-1")]  # nothing changed, so nothing more
    assert setup.server.lists["id-1"]["name"] == "App"


async def test_nothing_on_contacts_nobody_and_writes_nothing(setup):
    await setup.start(project(on=False))
    await a_while()
    assert setup.server.calls == [] and not (setup.folder / il.RECORD_FILE).exists() and not setup.pub.in_use


async def test_a_change_goes_out_and_one_not_in_the_list_does_not(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    m = setup.monitors[0]
    m.graph = graph(issue(notes="only a note"))
    await a_while()
    assert setup.server.count("PUT") == 1
    m.graph, m.status.checked_at = graph(issue(status="closed")), datetime.now(UTC)
    await until(lambda: setup.server.lists["id-1"]["issues"][0]["state"] == "closed")
    assert setup.server.count("PUT") == 2


async def test_changes_close_together_are_sent_once_in_a_while(setup):
    await setup.start(project())
    setup.pub.gap_s = 0.4
    await until(lambda: setup.server.lists)
    for n in range(10):
        setup.monitors[0].graph = graph(issue(title=f"T{n}"))
        await asyncio.sleep(0.02)
    assert setup.server.count("PUT") == 1
    await until(lambda: setup.server.lists["id-1"]["issues"][0]["title"] == "T9")
    assert setup.server.count("PUT") == 2


async def test_an_unchanged_list_is_refreshed(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    first = setup.server.lists["id-1"]["asOf"]
    setup.monitors[0].status.checked_at += timedelta(hours=1)
    setup.pub.refresh_s = 0.05
    await until(lambda: setup.server.lists["id-1"]["asOf"] > first)


async def test_data_bd_has_not_confirmed_is_not_sent(setup):
    p = project()
    m = monitor(p)
    m.status.loading = True
    setup.monitors.append(m)
    await setup.start(p)
    await a_while()
    m.status.loading, m.status.error = False, "bd failed"
    await a_while()
    assert setup.server.calls == []
    m.status.error = None
    await until(lambda: setup.server.lists)


# -- turning it off -------------------------------------------------------------------------


@pytest.mark.parametrize("off", [lambda: [project(on=False)], list], ids=["set to false", "project removed"])
async def test_turning_off_deletes_the_list(setup, off):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    setup.pub.gap_s = 60  # the gap between sends doesn't hold a deletion up
    await setup.use(*off())
    await until(lambda: setup.kept() == [])
    assert setup.server.lists == {} and not setup.pub.in_use


async def test_deletion_survives_a_restart_and_is_tried_until_confirmed(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    setup.server.code = 0
    await setup.use(project(on=False))
    await until(lambda: setup.server.count("DELETE") >= 2)
    assert "can't reach" in setup.pub.error and setup.pub.lines()[0].value == "being deleted"
    await setup.again(project(on=False))
    setup.server.code = 503
    await until(lambda: "503" in (setup.pub.error or ""))
    assert setup.kept() == [("id-1", False)]
    setup.server.code = None
    await until(lambda: setup.kept() == [])
    assert setup.server.lists == {}


async def test_turned_off_while_minuit_was_stopped(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    await setup.again(project(on=False))
    await until(lambda: not setup.server.lists)


async def test_what_is_sent_is_remembered_before_it_goes(setup):
    setup.server.hold = asyncio.Event()
    await setup.start(project())
    await until(lambda: setup.server.calls)
    assert setup.kept() == [("id-1", False)]
    await setup.use(project(on=False))  # turned off with the list on its way
    setup.server.hold.set()
    await until(lambda: setup.kept() == [])
    assert setup.server.lists == {} and setup.server.calls == [("PUT", "id-1"), ("DELETE", "id-1")]


async def test_removing_the_section_deletes_every_list(setup):
    await setup.start(project(), project("Two", "id-2"))
    await until(lambda: len(setup.server.lists) == 2)
    await setup.again(project(), project("Two", "id-2"), url=None)
    await until(lambda: setup.kept() == [])
    assert setup.server.lists == {} and "needs an [eponine] section" in setup.pub.lines()[0].note


async def test_a_config_that_could_not_be_read_deletes_nothing(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    await setup.again(source=None)  # what app.py runs with after a broken or missing config.toml
    await a_while()
    assert setup.server.lists and setup.kept() == [("id-1", False)]


async def test_a_project_that_is_offline_keeps_its_list(setup):
    await setup.start(project(), project("Two", "id-2"))
    await until(lambda: len(setup.server.lists) == 2)
    # App's repo can't be read, so its id is unknown; Two is known to be off.
    lost = ProjectProblem("App", "not found", publish_issues=True)
    await setup.again(project("Two", "id-2", on=False), problems=[lost])
    await until(lambda: setup.kept() == [("id-1", False)])
    await a_while()
    assert set(setup.server.lists) == {"id-1"} and setup.pub.lines()[0].value == "kept for now"
    await setup.use(problems=[replace(lost, publish_issues=False)])
    await until(lambda: setup.kept() == [])


async def test_another_address_never_gets_the_key_or_a_call_to_the_old_one(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    calls = len(setup.server.calls)
    seen = []

    async def other(request):
        await request.aread()
        seen.append((request.method, request.url.host))
        return httpx2.Response(200, json={"project": "id-1", "changed": True, "deleted": True})

    setup.pub.transport = httpx2.MockTransport(other)
    await setup.use(project(), url="https://new.example.com")
    await until(lambda: seen)
    assert sorted(setup.kept()) == [("id-1", False), ("id-1", True)]
    assert any(line.value == f"left at {URL}" for line in setup.pub.lines())
    await setup.use(project(on=False), url=None)
    await until(lambda: setup.kept() == [("id-1", True)])
    assert {host for _, host in seen} == {"new.example.com"} and len(setup.server.calls) == calls


async def test_a_list_eponine_has_deleted_by_itself_is_forgotten(setup):
    old = (datetime.now(UTC) - timedelta(days=33)).isoformat()
    il.write_record(setup.folder / il.RECORD_FILE, [il.Sent(URL, "id-1", "App", old)])
    await setup.start(project(on=False))
    await until(lambda: setup.kept() == [])
    assert setup.server.calls == []


# -- when it fails ---------------------------------------------------------------------------


@pytest.mark.parametrize(("code", "words"), [
    (401, "doesn't accept the key"), (403, "lists:publish"), (302, "redirect"), (404, "too old"), (500, "answered 500"),
])
async def test_what_stops_every_list_is_said_and_passes(setup, code, words):
    setup.server.code = code
    await setup.start(project())
    await until(lambda: setup.pub.error)
    assert words in setup.pub.error and SECRET not in setup.pub.error
    setup.server.code = None
    await until(lambda: setup.server.lists and setup.pub.error is None)


@pytest.mark.parametrize(("code", "words"), [(400, "clock"), (409, "newer list"), (413, "413"), (422, "422")])
async def test_one_refused_list_does_not_stop_the_others(setup, code, words):
    await setup.start()
    answer = setup.server.handle_async_request

    async def one_refused(request):
        return httpx2.Response(code) if request.url.path.endswith("id-1") else await answer(request)

    setup.pub.transport = httpx2.MockTransport(one_refused)
    await setup.use(project(), project("Two", "id-2"))
    await until(lambda: "id-2" in setup.server.lists)
    assert words in setup.pub.lines()[0].note and setup.pub.lines()[1].note is None and setup.pub.error is None


async def test_an_address_that_is_not_eponine_confirms_nothing(setup):
    await setup.start(project())
    await until(lambda: setup.server.lists)
    setup.pub.transport = httpx2.MockTransport(lambda r: httpx2.Response(200, text="<html>Welcome</html>"))
    await setup.use(project(on=False))
    await until(lambda: setup.pub.error)
    assert "not as Eponine does" in setup.pub.error and setup.kept() == [("id-1", False)]


async def test_a_missing_key_is_said_and_a_new_one_is_picked_up(setup):
    key = setup.folder / il.KEY_FILE
    key.unlink()
    await setup.start(project())
    await until(lambda: setup.pub.error)
    assert "publish-only" in setup.pub.error and setup.server.calls == []
    key.write_text(SECRET, encoding="utf-8")
    await until(lambda: setup.server.lists)


async def test_a_damaged_record_stops_everything_rather_than_forget(setup):
    (setup.folder / il.RECORD_FILE).write_text('{"lists": [{"url": 1}]}', encoding="utf-8")
    await setup.start(project())
    await until(lambda: setup.pub.error)
    await a_while()
    assert "damaged" in setup.pub.error and setup.server.calls == []


async def test_nothing_is_sent_that_could_not_be_remembered(setup):
    (setup.folder / (il.RECORD_FILE + ".new")).mkdir()  # so the record can't be written
    await setup.start(project())
    await until(lambda: setup.pub.error)
    assert "cannot write" in setup.pub.error and setup.server.calls == []


def settings_rows(p, elsewhere):
    return {s.name: s.value for s in settingsview._project(p, elsewhere).settings}


# -- the settings, and the page that shows them ------------------------------------------------


def write(tmp_path, text, remote=False):
    repo = tmp_path / "repo"
    (repo / ".beads").mkdir(parents=True, exist_ok=True)
    (repo / ".beads" / "metadata.json").write_text('{"project_id": "id-1", "dolt_mode": "embedded"}', encoding="utf-8")
    where = 'remote = "git+https://github.com/o/r.git"' if remote else f"path = '{repo}'"
    (tmp_path / "config.toml").write_text(f"[eponine]\nurl = '{URL}'\n[[project]]\n{where}\n{text}", encoding="utf-8")
    return load_config(tmp_path / "config.toml")


def test_config(tmp_path, monkeypatch):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    assert write(tmp_path, "").projects[0].publish_issues is False
    assert write(tmp_path, "publish_issues = true").projects[0].publish_issues is True
    wrong = write(tmp_path, 'publish_issues = "yes"').problems[0]
    assert "true or false" in wrong.message and wrong.publish_issues  # may be wanted: delete nothing
    mirror = write(tmp_path, "publish_issues = true", remote=True)
    assert not mirror.projects and "not Minuit's to send" in mirror.problems[0].message
    assert not mirror.problems[0].publish_issues


async def test_a_mirror_is_never_sent_whatever_the_config_says(setup):
    await setup.start(project(remote="git+https://github.com/o/r.git"))
    await a_while()
    assert setup.server.calls == []


def test_settings_page(tmp_path):
    (tmp_path / il.KEY_FILE).write_text(SECRET, encoding="utf-8")
    config = Config(data_dir=tmp_path, source=tmp_path / "config.toml", eponine=Eponine(url=URL, waiting=False))
    with TestClient(create_app(config), base_url="http://127.0.0.1", client=("127.0.0.1", 5000)) as client:
        assert "Issue lists in Eponine" not in client.get("/settings").text
        app = client.app
        assert app.state.eponine.settings is None  # waiting = false: the see-only key isn't asked for
        lists = app.state.issue_lists
        client.portal.call(lists.stop)
        lists.plan = replace(lists.plan, url=URL, wanted={"id-1": project()})
        lists.error = "Eponine answered 500"
        html = client.get("/settings").text
        assert "Issue lists in Eponine" in html and "Eponine answered 500" in html and il.KEY_FILE in html
        assert SECRET not in html
        app.state.auth_gate = Gate(Auth(required=False))
        elsewhere = client.get("/settings", headers={"X-Forwarded-For": "203.0.113.9"})
        assert elsewhere.status_code == 200 and "Issue lists in Eponine" not in elsewhere.text


def test_only_this_computer_is_told_that_a_project_publishes(tmp_path):
    config = write(tmp_path, "publish_issues = true")
    here, there = (settings_rows(config.projects[0], elsewhere) for elsewhere in (False, True))
    assert here["publish_issues"] == "on" and "publish_issues" not in there
