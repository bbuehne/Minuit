"""What waits in Eponine: reading the queue, who may see it, and what the pages show."""

import asyncio
from dataclasses import replace

import httpx2
import pytest
from fastapi.testclient import TestClient
from test_pages import ShowRunner, snapshot
from test_readers import ALICE, BOB, EmailIsTheToken

from minuit import create_app
from minuit.access import Gate
from minuit.eponine import EponineClient, EponineError, Status, read_key, sessions
from minuit.identity import normalize_root
from minuit.monitor import ProjectMonitor
from minuit.registry import Auth, Config, Eponine, Project, RegistryError, Token, load_config

URL = "https://docket.example.com"
SETTINGS = Eponine(url=URL, machine="PC")
ROOT = "C:\\work\\app"
SECRET = "dks_the-secret-key"


def item(id="q1", title="Which one?", kind="question", status="open", response=None, content=None, **meta):
    return {"id": id, "kind": kind, "title": title, "status": status, "content": content or {}, "meta": meta,
            "revision": 1, "response": response}


def target(*items, project=ROOT, machine="PC", ended=None, **more):
    return {"id": "t", "tool": "cc-docket", "name": "app", "cwd": "x", "root": "x", "repoRoot": None,
            "machine": machine, "project": project, "connectedAt": 1, "lastSeen": 1, "endedAt": ended,
            "access": "owner", "items": list(items), **more}


def client_with(*targets, settings=SETTINGS, connected=True):
    c = EponineClient(key_file=None)
    c.settings, c.machine = settings, settings.machine
    c.found, c.status = sessions({"targets": list(targets)}), Status(connected=connected, loaded=True)
    return c


# -- what counts, and for which project ------------------------------------------------


def test_only_what_waits_for_the_owner_counts():
    c = client_with(
        target(item("q1"), item("t2", kind="task"), item("q3", status="assumed"), item("q4", isDeferred=True),
               item("q5", response={"state": "pending"}), item("x6", kind="notice")),
        target(item("q7"), ended=5))
    assert {i.id for i in c.waiting(ROOT).items} == {"q1", "t2"}


def test_matches_folder_and_computer_and_never_a_shared_project():
    c = client_with(
        target(item("mine"), project="c:/work/app/", machine="pc"),
        target(item("elsewhere"), machine="LAPTOP"),
        target(item("other"), project="C:\\work\\other"),
        target(item("shared"), access="see", owner="Sam"),
        target(item("older sender"), project=None, repoRoot=ROOT))
    assert {i.id for i in c.waiting(ROOT).items} == {"mine", "older sender"}
    assert c.waiting("C:\\work\\none").items == ()
    assert c.waiting("") is None  # a mirror has no folder of the owner's


def test_most_urgent_first():
    c = client_with(target(
        item("low", priority="low", askedAt=1000), item("new", askedAt=9000), item("old", askedAt=2000),
        item("high", priority="high", askedAt=9000), item("stopped", priority="low", ifUnanswered="blocked")))
    assert [i.id for i in c.waiting(ROOT).items] == ["stopped", "high", "old", "new", "low"]


def test_unknown_and_wrong_shapes_are_tolerated():
    odd = item("q1", content={"options": "no", "context": 5}, askedAt=1e30, priority=["x"], new="field")
    found = sessions({"targets": [target(odd, None, "x"), None, {**target(), "items": None}], "more": 1})
    assert [i.id for s in found for i in s.items] == ["q1"]
    for wrong in ({}, [], None, {"targets": 5}):
        with pytest.raises(EponineError):
            sessions(wrong)


# -- the connection ----------------------------------------------------------------------


class Server(httpx2.AsyncBaseTransport):
    """Stands in for Eponine."""

    def __init__(self):
        self.targets, self.scopes, self.code, self.seen = [target(item())], ["see"], 200, []
        self.events: asyncio.Queue = asyncio.Queue()

    async def handle_async_request(self, request):
        self.seen.append(request)
        if self.code == 0:
            raise httpx2.ConnectError("no route")
        if self.code != 200:
            return httpx2.Response(self.code, headers={"Location": "https://evil.example.com/"})
        path = request.url.path
        if path == "/v1/events":
            return httpx2.Response(200, stream=Lines(self.events))
        return httpx2.Response(200, json={"scopes": self.scopes} if path == "/v1/me" else {"targets": self.targets})


class Lines(httpx2.AsyncByteStream):
    def __init__(self, queue):
        self.queue = queue

    async def __aiter__(self):
        yield b"event: hello\ndata: {}\n\n"
        while (event := await self.queue.get()) is not None:
            if event == "break":
                raise httpx2.RemoteProtocolError("peer closed connection")
            yield f"event: {event}\ndata: {{}}\n\n".encode()


async def until(check):
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.01)


@pytest.fixture
async def following(tmp_path):
    (tmp_path / "eponine.key").write_text(SECRET + "\n", encoding="utf-8")
    server, changes = Server(), []
    c = EponineClient(tmp_path / "eponine.key", changed=lambda: changes.append(1), transport=server,
                      retry_s=0.02, settle_s=0.01)
    yield c, server, changes
    await c.stop()


async def test_follows_changes_and_only_reads(following):
    c, server, changes = following
    await c.apply(SETTINGS)
    await until(lambda: c.waiting(ROOT))
    assert [i.id for i in c.waiting(ROOT).items] == ["q1"] and c.waiting(ROOT).current
    server.targets = [target(item(), item("q2"))]
    server.events.put_nowait("queue")
    await until(lambda: len(c.waiting(ROOT).items) == 2)
    assert len(changes) == 2
    server.targets = []
    server.events.put_nowait(None)  # the stream ends: connect again, and read again
    await until(lambda: not c.waiting(ROOT).items)
    assert {r.method for r in server.seen} == {"GET"}
    assert all(r.headers["Authorization"] == f"Bearer {SECRET}" for r in server.seen)


async def test_unreachable_keeps_the_last_items_and_a_refused_key_drops_them(following):
    c, server, _ = following
    await c.apply(SETTINGS)
    await until(lambda: c.waiting(ROOT))
    server.code = 0
    server.events.put_nowait(None)
    await until(lambda: c.status.error)
    assert c.waiting(ROOT).items and not c.waiting(ROOT).current
    server.code = 401
    await until(lambda: "accept the key" in c.status.error)
    assert c.waiting(ROOT) is None and c.found == ()
    server.code = 200
    await until(lambda: c.waiting(ROOT))
    assert c.status.error is None


async def test_a_break_shows_only_if_connecting_again_fails(following):
    c, server, changes = following
    c.steady_s = 0
    await c.apply(SETTINGS)
    await until(lambda: c.waiting(ROOT))
    streams = lambda: sum(r.url.path == "/v1/events" for r in server.seen)
    server.targets = [target(item(), item("q2"))]
    server.events.put_nowait("break")
    await until(lambda: len(c.waiting(ROOT).items) == 2)  # connected again, and read again
    assert streams() == 2 and len(changes) == 2 and c.status.error is None  # nothing else was shown
    server.code = 0
    server.events.put_nowait("break")
    await until(lambda: c.status.error)
    assert "ConnectError" in c.status.error and not c.waiting(ROOT).current
    server.code = 200
    await until(lambda: c.status.connected)
    c.steady_s = 60  # one that breaks soon after connecting is told at once, and waits longer each time
    server.events.put_nowait("break")
    await until(lambda: c.status.error)
    assert "RemoteProtocolError" in c.status.error


async def test_a_redirect_is_not_followed(following):
    c, server, _ = following
    server.code = 302
    await c.apply(SETTINGS)
    await until(lambda: c.status.error)
    assert "redirect" in c.status.error
    assert {r.url.host for r in server.seen} == {"docket.example.com"}


async def test_notes_and_turning_it_off(following):
    c, server, _ = following
    server.targets = [target(item(), machine="LAPTOP")]
    await c.apply(SETTINGS)
    await until(lambda: c.status.connected)
    assert "(PC)" in c.status.note
    await c.apply(None)
    assert c.waiting(ROOT) is None and c._task is None
    server.scopes = ["see", "answer"]
    await c.apply(SETTINGS)
    await until(lambda: c.status.connected)
    assert "see-only" in c.status.note


def test_key_file_problems_never_show_what_is_in_it(tmp_path):
    f = tmp_path / "eponine.key"
    with pytest.raises(EponineError, match="no key yet"):
        read_key(f)
    f.write_text(SECRET, encoding="utf-8-sig")  # as Windows editors may save it
    assert read_key(f) == SECRET
    for bad in (f"{SECRET} extra".encode(), b"", SECRET.encode("utf-16")):
        f.write_bytes(bad)
        with pytest.raises(EponineError) as exc:
            read_key(f)
        assert "secret" not in str(exc.value)


# -- config.toml ---------------------------------------------------------------------------


def config(tmp_path, text):
    (tmp_path / "config.toml").write_text(text, encoding="utf-8")
    return load_config(tmp_path / "config.toml")


def test_config(tmp_path):
    assert config(tmp_path, "").eponine is None
    e = config(tmp_path, '[eponine]\nurl = "https://docket.example.com/"\nreaders = ["Me@Example.com"]').eponine
    assert e == Eponine(url=URL, readers=("me@example.com",))
    assert config(tmp_path, '[eponine]\nurl = "http://127.0.0.1:7390"').eponine
    for bad in ('url = "http://docket.example.com"', "", 'url = "https://me:pw@docket.example.com"',
                f'url = "{URL}"\nmachine = ""', f'url = "{URL}"\nreaders = ["me"]'):
        with pytest.raises(RegistryError):
            config(tmp_path, f"[eponine]\n{bad}")
    with pytest.raises(RegistryError) as exc:
        config(tmp_path, f'[eponine]\nurl = "{URL}"\nkey = "{SECRET}"')
    assert "eponine.key" in str(exc.value) and SECRET not in str(exc.value)


# -- the pages, and who sees them ------------------------------------------------------------


@pytest.fixture
def pages(tmp_path):
    auth = Auth("jwt", required=False, jwt=Token("https://sso.example.com/keys", "https://sso.example.com", "minuit"))
    app = create_app(Config(data_dir=tmp_path, auth=auth))
    root = normalize_root(str(tmp_path / "a"))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        app.state.auth_gate = Gate(auth, EmailIsTheToken())
        p = Project(name="Alpha", path=tmp_path / "a", project_id="a", root=root)
        m = ProjectMonitor(p, app.state.store, ShowRunner())
        m._adopt(snapshot())
        app.state.monitors = {p.slug: m}
        app.state.config = replace(app.state.config, projects=(p,))
        known = client_with(target(
            item("q1", "Pick <b>one</b>", priority="high", recommend="Red", because="it is <i>warm</i>",
                 content={"context": "Some <script>alert(1)</script>", "options": ["Red", "Blue"]}),
            item("t2", "Merge it", kind="task", content={"steps": ["Open the page"]}), project=root),
            settings=Eponine(url=URL, machine="PC", readers=("alice@team-a.com",)))
        live = app.state.eponine
        live.settings, live.machine, live.found, live.status = known.settings, "PC", known.found, known.status
        yield c


def test_card_and_project_page(pages):
    home = pages.get("/").text
    assert 'data-waiting="2"' in home and "Pick &lt;b&gt;one&lt;/b&gt;" in home
    assert "Merge it" not in home  # only the top item's title on the card
    page = pages.get("/p/alpha").text
    for text in ("Pick &lt;b&gt;one", "Merge it", "Open the page", "Blue", "it is &lt;i&gt;warm", f"{URL}/docket"):
        assert text in page
    assert "<script>alert(1)" not in page
    assert "[eponine]" not in page


def test_nothing_waiting_is_said_and_an_error_is_not_silence(pages):
    live = pages.app.state.eponine
    live.found = ()
    assert "data-waiting=" not in pages.get("/").text and "Nothing." in pages.get("/p/alpha").text
    live.status = Status(error="can't reach it", loaded=True)
    for url in ("/", "/p/alpha"):
        assert "data-eponine-problem" in pages.get(url).text


def test_elsewhere_only_named_readers_see_it(pages):
    # Everyone here may see the project; the owner's questions are another matter.
    assert "Pick &lt;b&gt;" in pages.get("/", headers=ALICE).text
    pages.app.state.eponine.status = Status(error="can't reach it", loaded=True)
    for who in (BOB, {"Host": "minuit.example.com"}):
        for url in ("/", "/p/alpha", "/settings", "/api/projects", "/api/status"):
            response = pages.get(url, headers=who)
            assert response.status_code == 200
            for private in ("Pick", "Merge it", "data-waiting", "data-eponine-problem", URL, "can't reach it"):
                assert private not in response.text, (url, private)
    live = pages.app.state.eponine
    live.settings = replace(live.settings, readers=())  # the default: this computer only
    assert "Pick" not in pages.get("/", headers=ALICE).text and "Pick" in pages.get("/").text


def test_settings_show_the_connection_and_not_the_key(pages):
    html = pages.get("/settings").text
    assert URL in html and "connected" in html and "eponine.key" in html and SECRET not in html


def test_live_stream_tells_only_those_who_may_see_it(pages):
    hub = pages.app.state.hub

    def kinds(headers):
        """The events a stream carries up to a marker sent after the queue changed."""
        with pages.stream("GET", "/api/stream", headers=headers) as response:
            seen = []
            for line in response.iter_lines():
                if line.startswith("event:"):
                    seen.append(line[6:].strip())
                    if seen == ["status"]:  # the opening messages are done: now something changes
                        pages.portal.call(hub.publish, {"type": "waiting"})
                        pages.portal.call(hub.publish, {"type": "marker"})
                    if seen[-1] == "marker":
                        return seen

    assert kinds({}) == ["status", "waiting", "marker"]
    assert kinds(ALICE) == ["status", "waiting", "marker"]
    assert kinds(BOB) == ["status", "marker"]
