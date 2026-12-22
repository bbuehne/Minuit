"""The refresh loop, with a fake bd (fast, deterministic) and with the real bd."""

import asyncio
import json
import sqlite3
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from minuit.bd import BdError, BdRunner, RawSnapshot, keeps_history, resolve_bd
from minuit.monitor import ProjectMonitor
from minuit.registry import Project
from minuit.store import Store


def make_repo(root: Path) -> Path:
    """Just enough of a beads repo for the monitor: a manifest and interactions.jsonl."""
    noms = root / ".beads" / "embeddeddolt" / "db" / ".dolt" / "noms"
    noms.mkdir(parents=True)
    (noms / "manifest").write_bytes(b"v1")
    (root / ".beads" / "interactions.jsonl").write_text("")
    return root


class FakeRunner:
    def __init__(self):
        self.issues = [{"id": "a", "status": "open", "title": "A"}]
        self.fail: str | None = None
        self.calls = 0

    def snapshot(self) -> RawSnapshot:
        self.calls += 1
        if self.fail:
            raise BdError(self.fail)
        ready = [i for i in self.issues if i["status"] == "open"]
        return RawSnapshot(issues=[dict(i) for i in self.issues], ready=ready, blocked=[], bd_version="1.2.2")


def monitor(tmp_path, runner, published=None, **kw) -> ProjectMonitor:
    repo = make_repo(tmp_path / "repo")
    project = Project(name="Test", path=repo, project_id="pid")
    publish = (lambda msg: published.extend(msg.get("events", []))) if published is not None else None
    return ProjectMonitor(project, Store(tmp_path / "m.db"), runner, publish, **kw)


def write_manifest(m: ProjectMonitor, content: bytes) -> None:
    next((m.project.path / ".beads" / "embeddeddolt").glob("*/.dolt/noms/manifest")).write_bytes(content)


async def test_refreshes_only_when_manifest_content_changes(tmp_path):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    assert await m.refresh("start")
    assert await m.check("poll") is False  # same content: no bd call
    assert runner.calls == 1
    path = next((m.project.path / ".beads").rglob("manifest"))
    path.touch()  # timestamp only, like a bd read
    assert await m.check("poll") is False and runner.calls == 1
    write_manifest(m, b"v2")
    assert await m.check("poll") is True and runner.calls == 2


async def test_changes_become_events_and_are_published(tmp_path):
    runner, published = FakeRunner(), []
    m = monitor(tmp_path, runner, published)
    await m.refresh("start")
    runner.issues[0].update(status="closed", close_reason="done")
    runner.issues.append({"id": "b", "status": "open", "title": "B"})
    (m.project.path / ".beads" / "interactions.jsonl").write_text(json.dumps({
        "id": "int-1", "kind": "field_change", "created_at": "2026-12-10T00:00:00Z", "actor": "agent-1",
        "issue_id": "a", "extra": {"field": "status", "old_value": "open", "new_value": "closed"},
    }) + "\n")
    write_manifest(m, b"v2")
    await m.check("poll")
    kinds = {(e["kind"], e["issue_id"], e["source"]) for e in published}
    assert ("closed", "a", "interactions") in kinds  # kept, with actor
    assert ("created", "b", "diff") in kinds
    assert not any(k == ("closed", "a", "diff") for k in kinds)  # duplicate dropped
    closed = next(e for e in published if e["kind"] == "closed")
    assert closed["actor"] == "agent-1" and closed["reason"] == "done"


async def test_failure_keeps_last_good_snapshot_and_marks_stale(tmp_path):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    good = m.snapshot
    runner.fail = "bd blocked failed (exit 1): boom"
    write_manifest(m, b"v2")
    assert await m.check("poll") is False
    assert m.snapshot is good and m.status.stale and "boom" in m.status.error
    assert m._retry_at is not None
    runner.fail = None
    assert await m.refresh("retry") and not m.status.stale and m.status.failures == 0


async def test_backoff_grows_and_is_capped(tmp_path):
    runner = FakeRunner()
    runner.fail = "down"
    m = monitor(tmp_path, runner, max_backoff_s=20)
    delays = []
    for _ in range(5):
        await m.refresh("x")
        delays.append(round(m._retry_at - time.monotonic()))
    assert delays == [5, 10, 20, 20, 20]


async def test_snapshot_retaken_when_data_changes_mid_refresh(tmp_path):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    versions = iter([b"v2", b"v3"])
    original = runner.snapshot

    def changing_snapshot():
        snap = original()
        content = next(versions, None)
        if content:
            write_manifest(m, content)
        return snap

    runner.snapshot = changing_snapshot
    await m.refresh("start")
    assert runner.calls == 3  # two unsettled attempts, then a settled one


async def test_restart_resumes_from_stored_snapshot(tmp_path):
    runner, published = FakeRunner(), []
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    m.store.close()
    m2 = ProjectMonitor(m.project, Store(tmp_path / "m.db"), runner, lambda msg: published.extend(msg.get("events", [])))
    await m2.start()
    try:
        await m2.first_load
        assert published == []  # nothing changed while stopped: no replayed events
        assert m2.snapshot is not None
    finally:
        await m2.stop()


# -- the real thing ----------------------------------------------------------------


@pytest.fixture
def beads_repo(tmp_path):
    try:
        bd = resolve_bd()
    except BdError:
        pytest.skip("bd is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run([str(bd), "init", "--non-interactive", "--prefix", "t"], cwd=repo, check=True, capture_output=True)
    subprocess.run([str(bd), "create", "First", "-t", "task"], cwd=repo, check=True, capture_output=True)
    return repo, bd


@pytest.mark.integration
async def test_real_bd_write_is_seen_within_five_seconds(tmp_path, beads_repo):
    repo, bd = beads_repo
    published: list[dict] = []
    project = Project(name="Real", path=repo, project_id="pid")
    m = ProjectMonitor(project, Store(tmp_path / "m.db"), BdRunner(repo, bd),
                       lambda msg: published.extend(msg.get("events", [])))
    await m.start()
    try:
        await m.first_load
        issue_id = m.snapshot.issues[0]["id"]
        started = time.monotonic()
        await asyncio.to_thread(subprocess.run,
                                [str(bd), "update", issue_id, "--status", "in_progress", "--actor", "alice"],
                                cwd=repo, check=True, capture_output=True)
        while not any(e["kind"] == "status" for e in published):
            assert time.monotonic() - started < 5, f"no event within 5 s; got {published}"
            await asyncio.sleep(0.1)
        elapsed = time.monotonic() - started
        event = next(e for e in published if e["kind"] == "status")
        # bd 1.2 logs who did it in interactions.jsonl; from 1.3 it is asked for by issue.
        source = "history" if keeps_history(m.snapshot.bd_version) else "interactions"
        assert (event["issue_id"], event["new"], event["source"], event["actor"]) == (
            issue_id, "in_progress", source, "alice")
        print(f"bd write reached Minuit in {elapsed:.2f}s")

        # A note leaves no interactions entry; the diff must still catch it.
        await asyncio.to_thread(subprocess.run, [str(bd), "note", issue_id, "checkpoint"],
                                cwd=repo, check=True, capture_output=True)
        started = time.monotonic()
        while not any(e["kind"] == "note" for e in published):
            assert time.monotonic() - started < 5, "note not seen within 5 s"
            await asyncio.sleep(0.1)

        # Quick changes by different people: each is named, and none is shown twice.
        # (bd 1.2.2's own `bd reopen` leaves no log line, so there a status update stands in.)
        reopen = ["reopen", issue_id] if source == "history" else ["update", issue_id, "--status", "open"]
        for who, *command in (("bob", "update", issue_id, "--priority", "0"),
                              ("carol", "close", issue_id, "--reason", "done"),
                              ("dave", *reopen)):
            await asyncio.to_thread(subprocess.run, [str(bd), *command, "--actor", who],
                                    cwd=repo, check=True, capture_output=True)
        started = time.monotonic()
        while not any(e["kind"] == "reopened" for e in published):
            assert time.monotonic() - started < 10, f"reopen not seen within 10 s; got {published}"
            await asyncio.sleep(0.1)
        await m.refresh("again")
        named = [(e["kind"], e["actor"]) for e in published if e["field"] in ("status", "priority")]
        assert named == [("status", "alice"), ("priority", "bob"), ("closed", "carol"), ("reopened", "dave")]
    finally:
        await m.stop()


# --- an unexpected error marks the project stale and is retried (minuit-9s0) ---

def log_change(m: ProjectMonitor, issue_id: str, actor: str) -> None:
    line = {"id": f"int-{issue_id}", "kind": "field_change", "created_at": "2026-12-21T00:00:00Z", "actor": actor,
            "issue_id": issue_id, "extra": {"field": "status", "old_value": "open", "new_value": "closed"}}
    path = m.project.path / ".beads" / "interactions.jsonl"
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")


async def test_a_failed_save_keeps_the_loop_running_and_loses_nothing(tmp_path, monkeypatch):
    runner = FakeRunner()
    m = monitor(tmp_path, runner, fallback_s=0.05)
    await m.start()
    await m.first_load
    fallback = next(t for t in m._tasks if t.get_name() == "fallback:test")
    try:
        # Fails after the events are written, before the snapshot is: the worst moment.
        real = Store._write_snapshot

        def locked(*args):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(Store, "_write_snapshot", locked)
        runner.issues[0]["status"] = "closed"
        log_change(m, "a", "alice")
        write_manifest(m, b"v2")
        async with asyncio.timeout(5):
            while m.status.error is None:
                await asyncio.sleep(0.02)
        assert "database is locked" in m.summary()["error"] and not fallback.done()

        monkeypatch.setattr(Store, "_write_snapshot", real)
        m._retry_at = time.monotonic()  # don't wait out the backoff
        async with asyncio.timeout(5):
            while m.status.error is not None:
                await asyncio.sleep(0.02)
        closes = [e for e in m.store.events("test") if e["kind"] == "closed"]
        assert [e["actor"] for e in closes] == ["alice"]  # once, with who did it
    finally:
        await m.stop()


async def test_unreadable_bd_data_marks_the_project_stale(tmp_path):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    runner.issues = [{"id": "a", "status": "open", "dependencies": 7}]
    assert await m.refresh("x") is False
    assert "unexpected error" in m.status.error and m.graph.issues["a"].title == "A"  # the last good data
    runner.issues = [{"id": "a", "status": "open", "title": "A2"}]
    assert await m.refresh("retry") and m.status.error is None


async def test_start_survives_a_stored_snapshot_it_cannot_read(tmp_path):
    m = monitor(tmp_path, FakeRunner())
    await m.refresh("start")
    with m.store._db:
        m.store._db.execute("UPDATE project_state SET snapshot = '{}'")
    again = ProjectMonitor(m.project, m.store, FakeRunner())
    await again.start()
    try:
        await again.first_load
        assert again.graph is not None and again.status.error is None
    finally:
        await again.stop()


# --- starting never waits for bd (minuit-3qk) ---

class SlowRunner(FakeRunner):
    """bd that answers only when told to."""

    def __init__(self):
        super().__init__()
        self.go = threading.Event()

    def snapshot(self) -> RawSnapshot:
        assert self.go.wait(10)
        return super().snapshot()


async def test_start_shows_the_stored_data_and_says_it_is_not_checked_yet(tmp_path):
    first = monitor(tmp_path, FakeRunner())
    await first.refresh("start")
    runner, messages = SlowRunner(), []
    runner.issues[0]["status"] = "closed"  # changed while Minuit was off
    m = ProjectMonitor(first.project, first.store, runner, messages.append)
    await asyncio.wait_for(m.start(), timeout=2)
    try:
        s = m.summary()
        assert s["loading"] and not s["stale"] and not m.status.current and s["counts"]["open"] == 1
        runner.go.set()
        await m.first_load
        s = m.summary()
        assert not s["loading"] and m.status.current and s["counts"]["closed"] == 1
        assert [e["kind"] for x in messages if x["type"] == "events" for e in x["events"]] == ["closed"]
        assert messages[-1]["type"] == "status" and not messages[-1]["status"]["loading"]
        assert {t.get_name().split(":")[0] for t in m._tasks} == {"start", "fallback", "watch"}
    finally:
        await m.stop()


async def test_a_first_refresh_that_fails_is_no_longer_loading_and_is_retried(tmp_path):
    runner = FakeRunner()
    runner.fail = "bd list failed (exit 1): boom"
    m = monitor(tmp_path, runner)
    await m.start()
    try:
        await m.first_load
        assert m.summary()["stale"] and not m.summary()["loading"] and m.graph is None
        runner.fail = None
        m._retry_at = time.monotonic()
        async with asyncio.timeout(10):  # the loop that retries is running
            while m.graph is None:
                await asyncio.sleep(0.02)
    finally:
        await m.stop()


async def test_stopping_during_the_first_refresh_leaves_nothing_running(tmp_path):
    runner = SlowRunner()
    m = monitor(tmp_path, runner)
    await m.start()
    await asyncio.sleep(0.05)
    await asyncio.wait_for(m.stop(), timeout=2)
    runner.go.set()
    await asyncio.sleep(0.1)
    assert m.first_load.cancelled() and m._tasks == [] and m.graph is None
    assert m.store.load_snapshot("test") is None  # its answer came too late to be kept


# -- going quiet (minuit-zhl) ----------------------------------------------------------


async def test_a_check_that_finds_nothing_new_moves_the_last_checked_time(tmp_path):
    published = []
    m = monitor(tmp_path, FakeRunner())
    m.publish = published.append
    await m.refresh("start")
    first = m.status.checked_at
    published.clear()
    assert await m.check("fallback") is False and await m.check("fallback") is False
    assert m.status.checked_at > first
    assert [p["type"] for p in published] == ["checked"]  # open pages are not told every time
    assert published[0]["at"] <= m.summary()["checked_at"]


async def test_a_project_whose_checks_stop_says_so_and_recovers(tmp_path, caplog):
    published = []
    m = monitor(tmp_path, FakeRunner())
    m.publish = published.append
    await m.refresh("start")
    m.listen()
    m._heard_at -= m.quiet_after_s + 1
    m.listen()
    assert not m.status.stale  # one look is not enough: the computer may just have woken
    m.listen()
    assert m.status.quiet and m.status.stale and not m.status.current and m.status.error is None
    assert m.summary()["quiet"] and "no check has finished" in caplog.text
    told = len(published)
    m.listen()
    assert len(published) == told  # said once
    await m.check("fallback")
    assert not m.status.stale
    assert any(p["type"] == "status" and not p["status"]["quiet"] for p in published[told:])


async def test_failing_checks_are_not_silence(tmp_path):
    m = monitor(tmp_path, FakeRunner())
    m._heard_at -= m.quiet_after_s + 1
    m._fail("bd is broken")
    m.listen()
    m.listen()
    assert m.status.stale and not m.status.quiet


async def test_a_slow_mirror_is_given_longer(tmp_path):
    m = monitor(tmp_path, FakeRunner())
    assert m.quiet_after_s == 600
    m.project = replace(m.project, remote="https://example.com/x.git", pull_seconds=3600)
    assert m.quiet_after_s == 3 * 3600
