"""The watched project set follows config.toml while Minuit runs (minuit.projects)."""

import asyncio
from pathlib import Path

from test_registry import fake_repo

import minuit.projects
from minuit.events import Event
from minuit.projects import Projects, watch_config
from minuit.registry import Config, load_config
from minuit.store import Store


class FakeMonitor:
    def __init__(self, project, bd):
        self.project, self.bd = project, bd
        self.started = self.stopped = False

    @property
    def slug(self):
        return self.project.slug

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True


def fake_bd(tmp_path: Path) -> Path:
    bd = tmp_path / "bd.exe"
    bd.write_bytes(b"")
    return bd


def config_text(bd: Path, *entries: str) -> str:
    return f"bd = '{bd}'\n" + "".join(f"[[project]]\n{e}\n" for e in entries)


def projects(made: list) -> Projects:
    def make(project, bd):
        m = FakeMonitor(project, bd)
        made.append(m)
        return m
    return Projects(store=Store(":memory:"), publish=lambda m: None, heartbeat_dir=Path("hb"), make_monitor=make)


async def test_apply_adds_removes_and_restarts_only_what_changed(tmp_path):
    bd = fake_bd(tmp_path)
    a, b, c = (fake_repo(tmp_path, n, project_id=f"pid-{n}") for n in "abc")
    cfg_file = tmp_path / "config.toml"
    made: list[FakeMonitor] = []
    ps = projects(made)

    cfg_file.write_text(config_text(bd, f"path = '{a}'", f"path = '{b}'"))
    assert await ps.apply(load_config(cfg_file)) is None
    assert list(ps.monitors) == ["a", "b"] and all(m.started for m in made)
    first_a, first_b = ps.monitors["a"], ps.monitors["b"]

    # b removed, c added, a's layers changed: a restarts, b stops, c starts.
    cfg_file.write_text(config_text(bd, f"path = '{c}'", f"path = '{a}'\nstale_minutes = 5"))
    assert await ps.apply(load_config(cfg_file)) is None
    assert list(ps.monitors) == ["c", "a"]  # the file's order
    assert first_a.stopped and first_b.stopped
    assert ps.monitors["a"] is not first_a and ps.monitors["a"].project.stale_minutes == 5

    # Nothing changed: nothing restarts.
    kept = dict(ps.monitors)
    await ps.apply(load_config(cfg_file))
    assert all(ps.monitors[s] is kept[s] for s in kept) and not any(m.stopped for m in kept.values())


class ClaimingMonitor(FakeMonitor):
    """Claims its history at the start, as ProjectMonitor does."""

    store: Store

    async def start(self):
        await super().start()
        self.store.claim(self.slug, self.project.project_id)


async def test_history_follows_a_project_to_its_new_name(tmp_path):
    bd = fake_bd(tmp_path)
    a, b = (fake_repo(tmp_path, n, project_id=f"pid-{n}") for n in "ab")
    twin = fake_repo(tmp_path, "twin", project_id="pid-a")  # the same project, registered twice
    store = ClaimingMonitor.store = Store(":memory:")
    ps = Projects(store=store, publish=lambda m: None, heartbeat_dir=Path("hb"), make_monitor=ClaimingMonitor)

    async def names(*entries):
        assert await ps.apply(load_config(_write(tmp_path, config_text(bd, *entries)))) is None
        return {slug: [e["issue_id"] for e in store.events(slug)] for slug in ps.monitors}

    await names(f"path = '{a}'", f"path = '{b}'")
    for slug in "ab":
        store.add_events(slug, [Event("2026-12-11T10:00:00Z", "note", f"{slug}-1")])
        store.set_interactions_position(slug, 7, slug)
    assert await names(f"path = '{a}'\nname = 'New'", f"path = '{b}'") == {"new": ["a-1"], "b": ["b-1"]}
    assert store.interactions_position("new") == (7, "a")  # bd's log is not read again from the start
    # Names swapped in one edit, and back to the folder's names.
    assert await names(f"path = '{a}'\nname = 'b'", f"path = '{b}'\nname = 'New'") == {"b": ["a-1"], "new": ["b-1"]}
    assert await names(f"path = '{a}'", f"path = '{b}'") == {"a": ["a-1"], "b": ["b-1"]}
    # A second entry for the project starts its own, and so it does while the first can't be read.
    assert await names(f"path = '{a}'", f"path = '{twin}'") == {"a": ["a-1"], "twin": []}
    assert await names(f"path = '{a}-gone'\nname = 'a'", f"path = '{twin}'\nname = 'again'") == {"again": []}
    assert await names(f"path = '{a}'") == {"a": ["a-1"]}


async def test_apply_reports_a_missing_bd_and_watches_nothing(tmp_path):
    a = fake_repo(tmp_path, "a")
    made: list[FakeMonitor] = []
    ps = projects(made)
    error = await ps.apply(Config(projects=load_config(_write(tmp_path, f"[[project]]\npath = '{a}'\n")).projects,
                                  bd=tmp_path / "missing-bd.exe"))
    assert "bd path does not exist" in error and ps.monitors == {}


def _write(tmp_path: Path, text: str) -> Path:
    f = tmp_path / "c.toml"
    f.write_text(text)
    return f


async def test_watch_config_reports_changes_and_errors_and_ignores_a_missing_file(tmp_path):
    bd = fake_bd(tmp_path)
    a = fake_repo(tmp_path, "a")
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(config_text(bd))
    seen: list[tuple] = []
    got = asyncio.Event()

    async def on_change(config, error):
        seen.append((config, error))
        got.set()

    async def next_change():
        got.clear()
        await asyncio.wait_for(got.wait(), timeout=5)
        return seen[-1]

    stop = asyncio.Event()
    task = asyncio.create_task(watch_config(cfg_file, on_change, stop, poll_s=0.05))
    try:
        await asyncio.sleep(0.2)
        assert seen == []  # unchanged file: no call

        cfg_file.write_text(config_text(bd, f"path = '{a}'"))
        config, error = await next_change()
        assert error is None and [p.slug for p in config.projects] == ["a"]

        cfg_file.write_text("[[project]]\npath = 'C:/no/such/repo'\n")
        config, error = await next_change()
        assert error is None and config.projects == () and "was not found" in config.problems[0].message

        cfg_file.write_text("port = 'x'\n")
        config, error = await next_change()
        assert config is None and "port" in error

        calls = len(seen)
        cfg_file.unlink()
        await asyncio.sleep(0.3)
        assert len(seen) == calls  # a vanished file changes nothing

        cfg_file.write_text(config_text(bd))
        config, error = await next_change()
        assert error is None and config.projects == ()
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)


def test_running_app_shows_and_clears_a_config_error(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from minuit.app import create_app

    monkeypatch.setattr(minuit.projects, "CONFIG_POLL_S", 0.05)
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("port = 8765\n")

    def wait_for(client, check):
        deadline = time.monotonic() + 5
        while True:
            health = client.get("/healthz").json()
            if check(health):
                return health
            assert time.monotonic() < deadline, health
            time.sleep(0.05)

    with TestClient(create_app(watch_config=cfg_file), base_url="http://127.0.0.1") as client:
        assert client.get("/healthz").json()["config_error"] is None
        cfg_file.write_text("port = 'x'\n")
        wait_for(client, lambda h: h["config_error"] and "port must be" in h["config_error"])
        cfg_file.write_text("[[project]]\npath = 'C:/no/such/repo'\n")
        wait_for(client, lambda h: h["config_error"] is None and "was not found" in h["not_watched"].get("repo", ""))
        for page in ("/", "/settings"):
            assert "Not watching repo:" in client.get(page).text
        assert "No projects registered yet" not in client.get("/").text
        cfg_file.write_text("port = 8765\n")
        wait_for(client, lambda h: h["config_error"] is None)


async def test_one_project_that_cannot_start_does_not_stop_the_others(tmp_path):
    bd, a, b = fake_bd(tmp_path), fake_repo(tmp_path, "a"), fake_repo(tmp_path, "b", project_id="pid-b")
    made: list[FakeMonitor] = []
    ps = projects(made)
    make = ps._make

    def make_one_bad(project, bd):
        m = make(project, bd)
        if project.slug == "a":
            async def broken():
                raise RuntimeError("no luck")
            m.start = broken
        return m

    ps._make = make_one_bad
    config = load_config(_write(tmp_path, config_text(bd, f"path = '{a}'", f"path = '{b}'")))
    error = await ps.apply(config)
    assert "could not start watching a" in error and "no luck" in error
    assert list(ps.monitors) == ["b"] and made[0].stopped


async def test_watch_config_carries_on_after_a_file_it_cannot_read_or_apply(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text("port = 1000\n", encoding="utf-8")
    seen: list[tuple[int | None, str | None]] = []

    async def on_change(config, error):
        seen.append((config.port if config else None, error))
        if config and config.port == 1001:
            raise RuntimeError("cannot apply")

    stop = asyncio.Event()
    task = asyncio.create_task(watch_config(cfg, on_change, stop, poll_s=0.01))

    async def until(n):
        async with asyncio.timeout(5):
            while len(seen) < n:
                await asyncio.sleep(0.01)

    try:
        await asyncio.sleep(0.05)
        cfg.write_bytes("port = 1000\n".encode("utf-16"))
        await until(1)
        cfg.write_text("port = 1001\n", encoding="utf-8")
        await until(3)
        cfg.write_text("port = 1002\n", encoding="utf-8")
        await until(4)
    finally:
        stop.set()
        await task
    assert "not UTF-8" in seen[0][1] and "cannot apply" in seen[2][1] and seen[3] == (1002, None)


async def test_a_missing_repo_is_watched_once_it_is_back(tmp_path, monkeypatch):
    monkeypatch.setattr(minuit.projects, "PROBLEM_RETRY_S", 0.05)
    a = fake_repo(tmp_path, "a")
    cfg = _write(tmp_path, f"[[project]]\npath = '{a}'\n[[project]]\npath = '{tmp_path / 'b'}'\n")
    current = load_config(cfg)
    assert [p.name for p in current.projects] == ["a"] and [p.name for p in current.problems] == ["b"]
    seen: list[Config] = []

    async def on_change(config, error):
        assert error is None
        seen.append(config)

    stop = asyncio.Event()
    task = asyncio.create_task(watch_config(cfg, on_change, stop, poll_s=0.01, current=current))
    try:
        await asyncio.sleep(0.3)
        assert seen == []  # looked again, nothing new
        fake_repo(tmp_path, "b", project_id="pid-b")
        async with asyncio.timeout(5):
            while not seen:
                await asyncio.sleep(0.01)
        assert [p.name for p in seen[0].projects] == ["a", "b"] and seen[0].problems == ()
    finally:
        stop.set()
        await task


def test_minuit_answers_before_the_slowest_project_has_loaded(tmp_path, monkeypatch):
    import threading
    import time

    from fastapi.testclient import TestClient

    from minuit.app import create_app
    from minuit.bd import BdError, BdRunner

    go = threading.Event()

    def slow(self):
        go.wait(10)
        raise BdError("no real bd here")

    monkeypatch.setattr(BdRunner, "snapshot", slow)
    repo = fake_repo(tmp_path, "a")
    noms = repo / ".beads" / "embeddeddolt" / "db" / ".dolt" / "noms"
    noms.mkdir(parents=True)
    (noms / "manifest").write_bytes(b"v1")
    cfg = _write(tmp_path, config_text(fake_bd(tmp_path), f"path = '{repo}'"))
    config = load_config(cfg)
    began = time.monotonic()
    try:
        with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
            assert client.get("/healthz").json()["projects"] == {"a": {"stale": False, "loading": True}}
            assert "loading</span>" in client.get("/").text
            assert time.monotonic() - began < 5
            go.set()
            while client.get("/healthz").json()["projects"]["a"]["loading"]:
                assert time.monotonic() - began < 10
                time.sleep(0.02)
    finally:
        go.set()


async def test_every_project_is_listened_to_even_when_one_cannot_be(tmp_path, monkeypatch):
    monkeypatch.setattr(minuit.projects, "LISTEN_EVERY_S", 0.01)
    heard = []

    class Listening(FakeMonitor):
        def listen(self):
            heard.append(self.slug)
            if self.slug == "a":
                raise RuntimeError("boom")

    ps = projects([])
    ps.monitors = {n: Listening(Config, None) for n in "ab"}
    for n, m in ps.monitors.items():
        m.project = type("P", (), {"slug": n})
    stop = asyncio.Event()
    task = asyncio.create_task(ps.listen(stop))
    await asyncio.sleep(0.1)
    stop.set()
    await task
    assert heard[:4] == ["a", "b", "a", "b"]
