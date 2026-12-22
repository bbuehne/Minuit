"""Projects on a shared Dolt server (beads' server mode): signal, events feed,
the private-server warning, and groups on the overview. docs/design.md,
Shared Dolt server mode."""

import asyncio
import json
from pathlib import Path

from minuit.bd import BdError, RawSnapshot
from minuit.events import from_event_row, uuid7_time
from minuit.monitor import ProjectMonitor
from minuit.registry import Project
from minuit.store import Store
from minuit.views import NO_GROUP, project_list

# Real ids from a scratch server on 2026-12-11 (UUIDv7: time in the first 48 bits).
CREATED = "01a26632-788c-7494-bf6e-35fac5aa2d5a"   # 17:41:53.420 UTC
STARTED = "01a26632-fce9-7cce-a4d1-3c7571a12870"
CLOSED = "01a26633-33b3-7c8c-8821-11b1652d1dfe"    # 17:42:41.331 UTC


def test_uuid7_time_reads_the_writer_clock_in_utc():
    assert uuid7_time(CLOSED) == "2026-12-11T17:42:41.331000+00:00"
    assert uuid7_time("01a26633-33b3-4c8c-8821-11b1652d1dfe") is None  # not version 7
    assert uuid7_time("nonsense") is None


def test_server_event_rows_become_status_events_with_actor():
    old = json.dumps({"id": "team-1", "status": "open", "priority": 2})
    (started,) = from_event_row({"id": STARTED, "issue_id": "team-1", "event_type": "status_changed",
                                 "actor": "alice", "old_value": old, "new_value": '{"status":"in_progress"}'})
    assert (started.kind, started.field, started.old, started.new, started.actor, started.source) == (
        "status", "status", "open", "in_progress", "alice", "server")
    (closed,) = from_event_row({"id": CLOSED, "issue_id": "team-1", "event_type": "closed",
                                "actor": "alice", "old_value": "", "new_value": "done"})
    assert (closed.kind, closed.new, closed.reason, closed.at) == ("closed", "closed", "done",
                                                                  "2026-12-11T17:42:41.331000+00:00")
    (prio,) = from_event_row({"id": STARTED, "issue_id": "team-1", "event_type": "updated", "actor": "bob",
                              "old_value": old, "new_value": '{"priority":1}'})
    assert (prio.kind, prio.old, prio.new) == ("priority", "2", "1")
    # Notes, creation and the rest come from the snapshot diff.
    assert from_event_row({"id": CREATED, "issue_id": "team-1", "event_type": "created", "actor": "alice"}) == []
    assert from_event_row({"id": STARTED, "issue_id": "team-1", "event_type": "updated",
                              "new_value": '{"notes":"x"}'}) == []
    assert from_event_row({"id": "bad", "issue_id": "team-1", "event_type": "closed"}) == []


class FakeServerRunner:
    def __init__(self):
        self.issues = [{"id": "team-1", "status": "open", "title": "One"}]
        self.rows: list[dict] = [{"id": CREATED, "issue_id": "team-1", "event_type": "created", "actor": "alice"}]
        self.hash = "h1"
        self.down = False
        self.snapshots = 0

    def _check(self):
        if self.down:
            raise BdError("Dolt server unreachable at 127.0.0.1:3399")

    def database_hash(self) -> str:
        self._check()
        return self.hash

    def latest_event_id(self):
        self._check()
        return max((r["id"] for r in self.rows), default=None)

    def events_after(self, last_id, limit=500):
        self._check()
        return sorted((r for r in self.rows if last_id is None or r["id"] > last_id), key=lambda r: r["id"])[:limit]

    def snapshot(self) -> RawSnapshot:
        self._check()
        self.snapshots += 1
        ready = [i for i in self.issues if i["status"] == "open"]
        return RawSnapshot(issues=[dict(i) for i in self.issues], ready=ready, blocked=[], bd_version="1.2.2")


def server_monitor(tmp_path: Path, runner, published: list, port_file: str | None = None) -> ProjectMonitor:
    repo = tmp_path / "team"
    (repo / ".beads").mkdir(parents=True)
    if port_file is not None:
        (repo / ".beads" / "dolt-server.port").write_text(port_file, encoding="utf-8")
    project = Project(name="Team", path=repo, project_id="pid-t", mode="server",
                      server="127.0.0.1:3399/team", server_port=3399, poll_seconds=1)
    return ProjectMonitor(project, Store(tmp_path / "m.db"), runner,
                          lambda msg: published.extend(msg.get("events", [])))


async def test_server_project_polls_the_hash_and_reads_the_events_table(tmp_path):
    runner, published = FakeServerRunner(), []
    m = server_monitor(tmp_path, runner, published)
    assert await m.refresh("start") and runner.snapshots == 1
    assert published == []  # history before Minuit watched is not replayed
    assert await m.check("poll") is False and runner.snapshots == 1  # same hash: no snapshot

    runner.issues[0].update(status="closed", close_reason="done")
    runner.rows.append({"id": CLOSED, "issue_id": "team-1", "event_type": "closed", "actor": "alice",
                        "old_value": "", "new_value": "done"})
    runner.hash = "h2"
    assert await m.check("poll") is True
    closes = [e for e in published if e["kind"] == "closed"]
    assert len(closes) == 1 and closes[0]["actor"] == "alice" and closes[0]["source"] == "server"

    runner.hash = "h3"  # a later refresh does not read the same rows again
    published.clear()
    assert await m.check("poll") is True
    assert not any(e["kind"] == "closed" for e in published)


async def test_unreachable_server_marks_the_project_stale_and_keeps_data(tmp_path):
    runner, published = FakeServerRunner(), []
    m = server_monitor(tmp_path, runner, published)
    await m.refresh("start")
    runner.down = True
    assert await m.check("poll") is False
    summary = m.summary()
    assert summary["stale"] and "shared Dolt server" in summary["error"]
    assert summary["counts"]["total"] == 1 and summary["mode"] == "server"


async def test_a_failed_events_read_is_shown_and_retried(tmp_path):
    runner, published = FakeServerRunner(), []
    m = server_monitor(tmp_path, runner, published)
    object.__setattr__(m.project, "poll_seconds", 0.05)  # fast loop for the test
    await m.start()
    await m.first_load
    poll = next(t for t in m._tasks if t.get_name().startswith("fallback:"))
    try:
        real = runner.events_after

        def broken(*args):
            raise BdError("bd sql failed")

        runner.events_after = broken
        runner.issues[0]["status"] = "closed"
        runner.rows.append({"id": CLOSED, "issue_id": "team-1", "event_type": "closed", "actor": "alice",
                            "old_value": "", "new_value": "done"})
        runner.hash = "h2"
        async with asyncio.timeout(5):
            while m.status.error is None:
                await asyncio.sleep(0.02)
        assert "bd sql failed" in m.summary()["error"] and not poll.done()
        runner.events_after = real
        m._retry_at = time.monotonic()
        async with asyncio.timeout(5):
            while m.status.error is not None:
                await asyncio.sleep(0.02)
        assert [e["actor"] for e in published if e["kind"] == "closed"] == ["alice"]
    finally:
        await m.stop()


async def test_folder_on_a_private_server_is_warned_about(tmp_path):
    runner = FakeServerRunner()
    m = server_monitor(tmp_path, runner, [], port_file="63064")
    await m.refresh("start")
    assert any("own Dolt server on port 63064" in w for w in m.summary()["warnings"])
    ok = server_monitor(tmp_path / "ok", FakeServerRunner(), [], port_file="3399")
    await ok.refresh("start")
    assert ok.summary()["warnings"] == []


def test_overview_sections_projects_by_group():
    items = [
        {"name": "api", "path": "C:/a", "group": "Platform", "counts": {"in_progress": 2}},
        {"name": "web", "path": "C:/w", "group": "Product", "counts": {}, "stale": True},
        {"name": "infra", "path": "C:/i", "group": "Platform", "counts": {}},
        {"name": "notes", "path": "C:/n", "counts": {}},
    ]
    out = project_list(items)
    assert out["groups"] == ["Platform", "Product"]
    assert [(s["name"], [r["name"] for r in s["rows"]]) for s in out["sections"]] == [
        ("Platform", ["api", "infra"]), ("Product", ["web"]), (NO_GROUP, ["notes"])]
    platform = out["sections"][0]
    assert (platform["in_progress"], platform["attention"]) == (2, 0)
    assert out["sections"][1]["attention"] == 1

    only = project_list(items, group="Platform")
    assert [r["name"] for r in only["rows"]] == ["api", "infra"] and only["group"] == "Platform"
    assert [r["name"] for r in project_list(items, group=NO_GROUP)["rows"]] == ["notes"]
    assert project_list(items, group="nope")["group"] == ""  # unknown group: no filter
    assert [r["name"] for r in project_list(items, q="product")["rows"]] == ["web"]  # search sees the group


def test_no_groups_means_no_sections():
    out = project_list([{"name": "a", "path": "C:/a", "counts": {}}])
    assert out["sections"] == [] and out["groups"] == []


# -- the real thing: real bd against a real Dolt sql-server -------------------------

import shutil
import socket
import subprocess
import time

import pytest

from minuit.bd import BdRunner, resolve_bd
from minuit.registry import load_config


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# dolt 2.1.10's sql-server pauses a steady ~22 s during startup on Windows when it has
# not started in the last minute or so (measured 2026-12-11: telemetry, version check,
# stats, auto-GC, event scheduler, network and Windows user lookups ruled out; see
# bead minuit-cpr). The old 30 s limit left too little room under a full test run.
DOLT_START_SECONDS = 90.0


def wait_listening(port: int, server: subprocess.Popen, log_path: Path, seconds: float = DOLT_START_SECONDS) -> None:
    """Wait for the server's port; fail at once if it exits, and say what its log says."""
    def log_tail() -> str:
        text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        return text[-2000:] or "(empty)"

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if server.poll() is not None:
            raise RuntimeError(f"dolt sql-server exited with {server.returncode}; its log:\n{log_tail()}")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise TimeoutError(f"dolt sql-server did not listen on {port} within {seconds:.0f} s; its log:\n{log_tail()}")


@pytest.fixture
def shared_server(tmp_path, monkeypatch):
    try:
        bd = resolve_bd()
    except BdError:
        pytest.skip("bd is not installed")
    dolt = shutil.which("dolt")
    if dolt is None:
        pytest.skip("dolt is not installed")
    # Dolt's global config goes to the test's folder, not the user's home.
    monkeypatch.setenv("DOLT_ROOT_PATH", str(tmp_path / "dolthome"))
    (tmp_path / "dolthome").mkdir()
    # No telemetry or version check from test runs: nothing is sent to DoltHub.
    for key, value in (("user.name", "minuit-test"), ("user.email", "test@example.invalid"),
                       ("metrics.disabled", "true"), ("versioncheck.disabled", "true")):
        subprocess.run([dolt, "config", "--global", "--add", key, value], check=True, capture_output=True)
    data = tmp_path / "server"
    data.mkdir()
    port = free_port()
    log_path = tmp_path / "server.log"
    log = open(log_path, "wb")  # noqa: SIM115  # open as long as the server runs
    server = subprocess.Popen([dolt, "sql-server", "--host", "127.0.0.1", "--port", str(port), "--data-dir", str(data)],
                              cwd=data, stdout=log, stderr=subprocess.STDOUT)
    try:
        wait_listening(port, server, log_path)  # bd init starts a private server if this one is not up yet
        folders = []
        for who in ("alice", "bob"):
            folder = tmp_path / who
            folder.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=folder, check=True)
            subprocess.run([str(bd), "init", "--server", "--external", "--server-port", str(port), "--prefix", "team",
                            "--database", "team", "--non-interactive", "--skip-agents", "--skip-hooks"],
                           cwd=folder, check=True, capture_output=True)
            folders.append(folder)
        yield bd, port, folders
    finally:
        server.terminate()
        server.wait(timeout=30)
        log.close()


@pytest.mark.integration
async def test_real_shared_server_project(tmp_path, shared_server):
    bd, port, (alice, bob) = shared_server
    ids = {json.loads((f / ".beads" / "metadata.json").read_text(encoding="utf-8"))["project_id"] for f in (alice, bob)}
    assert len(ids) == 1  # joining an existing database adopts its project identity

    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[[project]]\npath = "{bob.as_posix()}"\ngroup = "Team"\n', encoding="utf-8")
    (project,) = load_config(cfg).projects
    assert (project.mode, project.server_port, project.group) == ("server", port, "Team")

    published: list = []
    m = ProjectMonitor(project, Store(tmp_path / "m.db"), BdRunner(bob, bd),
                       lambda msg: published.extend(msg.get("events", [])))
    assert await m.refresh("start")
    assert await m.check("poll") is False  # nothing written: same database hash

    out = subprocess.run([str(bd), "create", "From alice", "-t", "task", "--json", "--actor", "alice"],
                         cwd=alice, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    issue_id = json.loads(out)["id"]
    subprocess.run([str(bd), "close", issue_id, "--reason", "shipped", "--actor", "alice"],
                   cwd=alice, check=True, capture_output=True)
    assert await m.check("poll") is True  # bob's Minuit sees alice's writes with no pull
    assert m.graph is not None and issue_id in m.graph.issues
    closes = [e for e in published if e["kind"] == "closed" and e["issue_id"] == issue_id]
    assert closes and closes[0]["actor"] == "alice" and closes[0]["source"] == "server"
    assert closes[0]["reason"] == "shipped"

    # A claim and a close within one check: both steps, each with a name, once.
    second = json.loads(subprocess.run([str(bd), "create", "Second", "-t", "task", "--json", "--actor", "alice"],
                                       cwd=alice, check=True, capture_output=True, text=True, encoding="utf-8").stdout)
    assert await m.check("poll") is True
    published.clear()
    subprocess.run([str(bd), "update", second["id"], "--claim", "--actor", "bob"], cwd=bob, check=True, capture_output=True)
    subprocess.run([str(bd), "close", second["id"], "--actor", "bob"], cwd=bob, check=True, capture_output=True)
    assert await m.check("poll") is True
    await m.refresh("again")
    assert [(e["new"], e["actor"]) for e in published if e["field"] == "status"] == [
        ("in_progress", "bob"), ("closed", "bob")]
    assert not any("own Dolt server" in w for w in m.summary()["warnings"])
