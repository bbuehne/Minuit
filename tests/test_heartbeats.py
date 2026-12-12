"""Heartbeats from the companion mod (milestone 7, Minuit's side).

The mod appends JSON lines to <data_dir>/heartbeats/<project_id>.jsonl. Minuit
tails the file into the feed, rotates it when it grows, and drops heartbeats of
issues closed more than a day ago. Heartbeats never count as beads data.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from minuit import monitor as monitor_module
from minuit import views
from minuit.bd import RawSnapshot
from minuit.events import from_heartbeat
from minuit.monitor import ProjectMonitor
from minuit.registry import Project
from minuit.store import Store

NOW = datetime.now(UTC)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def snapshot():
    issues = [
        {"id": "p-1", "title": "Working", "status": "in_progress", "priority": 2, "issue_type": "task",
         "updated_at": iso(NOW - timedelta(hours=2))},
        {"id": "p-2", "title": "Closed long ago", "status": "closed", "priority": 2, "issue_type": "task",
         "closed_at": iso(NOW - timedelta(days=3))},
        {"id": "p-3", "title": "Closed just now", "status": "closed", "priority": 2, "issue_type": "task",
         "closed_at": iso(NOW - timedelta(hours=1))},
    ]
    return RawSnapshot(issues=issues, ready=[], blocked=[], bd_version="1.2.2")


class NoBd:
    def snapshot(self):
        raise AssertionError("bd must not be called")


@pytest.fixture
def mon(tmp_path):
    store = Store(":memory:")
    published = []
    m = ProjectMonitor(Project(name="P", path=tmp_path, project_id="pid-123"), store, NoBd(),
                       published.append, heartbeat_dir=tmp_path / "heartbeats")
    m._adopt(snapshot())
    m.heartbeat_file.parent.mkdir()
    m.published = published
    return m


def beat(issue_id="p-1", step="tests written", **extra):
    return json.dumps({"at": iso(NOW), "actor": "sonnet-subagent-a1", "issue_id": issue_id, "step": step, **extra})


def write(m, *lines, end="\n"):
    with m.heartbeat_file.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + end)


def feed(m):
    return [e for e in m.store.events(m.slug) if e["source"] == "heartbeat"]


def test_file_is_named_by_beads_project_id(mon):
    assert mon.heartbeat_file.name == "pid-123.jsonl"


async def test_lines_become_feed_events(mon):
    write(mon, beat(tests="12 passed"), "not json", json.dumps({"step": "no issue id"}), beat(step="approach chosen"))
    assert await mon.read_heartbeats() == 2
    events = feed(mon)
    assert [(e["kind"], e["new"], e["actor"]) for e in reversed(events)] == [
        ("heartbeat", "tests written", "sonnet-subagent-a1"), ("heartbeat", "approach chosen", "sonnet-subagent-a1"),
    ]
    assert events[-1]["reason"] == "tests: 12 passed"
    assert mon.published[0]["type"] == "events" and len(mon.published[0]["events"]) == 2


async def test_only_new_complete_lines_are_read(mon):
    write(mon, beat(step="one"))
    await mon.read_heartbeats()
    write(mon, beat(step="two"), json.dumps({"at": iso(NOW), "issue_id": "p-1"})[:-3], end="")  # unfinished line
    assert await mon.read_heartbeats() == 1
    assert {e["new"] for e in feed(mon)} == {"one", "two"}
    write(mon, "")  # nothing new
    assert await mon.read_heartbeats() == 0


async def test_rotation_keeps_every_line(mon, monkeypatch):
    monkeypatch.setattr(monitor_module, "HEARTBEAT_ROTATE_BYTES", 400)
    write(mon, *(beat(step=f"step {i}") for i in range(5)))
    assert await mon.read_heartbeats() == 5
    assert not mon.heartbeat_file.exists()  # rotated away
    assert not mon.heartbeat_file.with_name("pid-123.jsonl.rotating").exists()
    write(mon, beat(step="after rotation"))  # the mod starts a new file
    assert await mon.read_heartbeats() == 1
    assert len(feed(mon)) == 6


async def test_interrupted_rotation_is_recovered(mon):
    mon.heartbeat_file.with_name("pid-123.jsonl.rotating").write_text(beat(step="left over") + "\n", encoding="utf-8")
    assert await mon.read_heartbeats() == 1
    assert not mon.heartbeat_file.with_name("pid-123.jsonl.rotating").exists()


async def test_heartbeats_of_long_closed_issues_are_dropped(mon):
    write(mon, beat("p-1", "open one"), beat("p-2", "closed days ago"), beat("p-3", "closed an hour ago"))
    await mon.read_heartbeats()
    mon._trim_heartbeats()
    assert {e["issue_id"] for e in feed(mon)} == {"p-1", "p-3"}


async def test_heartbeat_counts_as_activity_for_the_quiet_check(mon):
    quiet = views.attention(mon.graph, [], stale_minutes=30)["quiet"]
    assert [q["id"] for q in quiet] == ["p-1"]  # updated two hours ago
    write(mon, beat("p-1", "still going"))
    await mon.read_heartbeats()
    assert views.attention(mon.graph, feed(mon), stale_minutes=30)["quiet"] == []


def test_untrusted_text_is_clipped_and_ids_are_stable():
    line = {"at": iso(NOW), "issue_id": " p-1 ", "step": "x" * 1000, "actor": "a"}
    e = from_heartbeat(line)
    assert e.issue_id == "p-1" and len(e.new) == 300
    assert from_heartbeat(line).source_id == e.source_id
    assert from_heartbeat({"at": iso(NOW), "issue_id": 5}) is None
    assert from_heartbeat({"issue_id": "p-1"}) is None


async def test_no_heartbeat_dir_means_nothing_to_read(tmp_path):
    m = ProjectMonitor(Project(name="P", path=tmp_path, project_id="x"), Store(":memory:"), NoBd())
    assert m.heartbeat_file is None and await m.read_heartbeats() == 0


async def test_watcher_picks_up_a_new_line_quickly(mon):
    import asyncio
    import time

    task = asyncio.create_task(mon._watch_heartbeats())
    try:
        await asyncio.sleep(0.5)  # let the watcher start
        started = time.monotonic()
        write(mon, beat(step="watched"))
        while not any(m["type"] == "events" for m in mon.published):
            assert time.monotonic() - started < 5, "heartbeat not seen within 5 s"
            await asyncio.sleep(0.05)
        print(f"heartbeat reached the feed in {time.monotonic() - started:.2f}s")
    finally:
        mon._stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_project_registered_twice_both_get_every_line_across_a_rotation(mon, tmp_path, monkeypatch):
    """Two registrations of one project (a checkout and a mirror) read one heartbeat file
    (minuit-82q). The one that rotates it must not take lines the other has not read."""
    monkeypatch.setattr(monitor_module, "HEARTBEAT_ROTATE_BYTES", 400)
    twin = ProjectMonitor(Project(name="P mirror", path=tmp_path, project_id="pid-123"), mon.store, NoBd(),
                          lambda _: None, heartbeat_dir=tmp_path / "heartbeats")
    twin._adopt(snapshot())
    assert any("also registered as P:" in w for w in twin.status.warnings)
    write(mon, beat(step="before"))
    assert await twin.read_heartbeats() == 1 and await mon.read_heartbeats() == 1
    write(mon, *(beat(step=f"step {i}") for i in range(5)))
    published = []
    twin.publish = published.append
    assert await mon.read_heartbeats() == 5  # and rotates, before the twin has read: it hands them over
    assert len(feed(twin)) == 6 and len(published[0]["events"]) == 5  # stored and sent live for the twin
    write(mon, beat(step="after rotation"))
    assert await twin.read_heartbeats() == 1
    assert {e["new"] for e in feed(twin)} == {"before", "after rotation", *(f"step {i}" for i in range(5))}
    assert len(feed(twin)) == 7 and len(feed(mon)) == 6
