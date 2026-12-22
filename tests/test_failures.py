"""What happens when something Minuit depends on goes wrong: a full disk, a file another
program holds, a damaged or malformed file.

The rule each time: the last good data stays up and is marked as not updating, nothing is
half stored, one bad line or file never holds up the rest, and Minuit recovers by itself.
"""

import json
import os
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient
from test_monitor import FakeRunner, log_change, monitor, write_manifest

from minuit import create_app
from minuit.events import from_event_row, from_heartbeat, from_interaction
from minuit.registry import Config
from minuit.roadmap import parse
from minuit.store import Store, read_new_interactions

HALF_EMOJI = "\\ud83d"  # as a program writes it that cut a text in the middle of an emoji


def interaction(issue_id: str = "a", **changes) -> dict:
    return {"id": f"int-{issue_id}", "kind": "field_change", "created_at": "2026-12-21T00:00:00Z", "actor": "alice",
            "issue_id": issue_id, "extra": {"field": "status", "old_value": "open", "new_value": "closed"}, **changes}


# --- Minuit's own database ---------------------------------------------------------

async def test_a_full_disk_marks_the_project_stale_and_loses_nothing(tmp_path):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    db = m.store._db
    db.execute(f"PRAGMA max_page_count = {db.execute('PRAGMA page_count').fetchone()[0]}")  # SQLite's own "full"
    runner.issues = [{"id": "a", "status": "closed", "title": "A" * 20_000}]
    log_change(m, "a", "alice")
    write_manifest(m, b"v2")
    assert await m.check("poll") is False
    assert "full" in m.status.error and m.status.stale
    assert m.graph.issues["a"].status == "open"  # still the last good data
    assert m.store.events("test") == [] and m.store.interactions_position("test")[0] == 0

    db.execute("PRAGMA max_page_count = 1000000")
    assert await m.refresh("retry") and not m.status.stale
    assert [e["actor"] for e in m.store.events("test") if e["kind"] == "closed"] == ["alice"]


async def test_a_database_another_program_holds_is_retried(tmp_path):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    m.store._db.execute("PRAGMA busy_timeout = 20")
    other = sqlite3.connect(tmp_path / "m.db", isolation_level=None)
    try:
        other.execute("BEGIN EXCLUSIVE")
        runner.issues[0]["status"] = "closed"
        write_manifest(m, b"v2")
        assert await m.check("poll") is False
        assert "database is locked" in m.status.error
        other.execute("ROLLBACK")
        assert await m.refresh("retry") and m.status.error is None
        assert [e["kind"] for e in m.store.events("test")] == ["closed"]
    finally:
        other.close()


def damage(path, how: str) -> bytes:
    store = Store(path)
    store.add_events("p", [e for i in range(200) if (e := from_interaction(interaction(f"i-{i}")))])
    store.close()
    good = path.read_bytes()
    bad = b"this was a database once\n" * 200 if how == "not a database" else good[:4096] + b"\xff" * (len(good) - 4096)
    path.write_bytes(bad)
    return bad


@pytest.mark.parametrize("how", ["not a database", "damaged pages"])
def test_minuit_starts_with_a_damaged_database_and_keeps_the_old_file(tmp_path, how):
    bad = damage(tmp_path / "minuit.db", how)
    (tmp_path / "minuit.db-shm").write_bytes(b"old")
    with TestClient(create_app(Config(data_dir=tmp_path)), base_url="http://127.0.0.1") as client:
        page = client.get("/").text
        assert client.get("/feed").status_code == 200
    aside = next(p for p in tmp_path.glob("minuit.db.damaged-*") if not p.name.endswith("-shm"))
    assert aside.read_bytes() == bad and aside.name in page and "History problem" in page
    assert aside.with_name(aside.name + "-shm").exists()
    with TestClient(create_app(Config(data_dir=tmp_path)), base_url="http://127.0.0.1") as client:
        assert "History problem" not in client.get("/").text  # said once; the new file is fine


def test_a_locked_database_is_never_set_aside(tmp_path, monkeypatch):
    path = tmp_path / "minuit.db"
    Store(path).close()
    connect = sqlite3.connect
    other = connect(path, isolation_level=None)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, timeout=0.02))
    try:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            Store.open(path)
    finally:
        other.close()
    assert [p.name for p in tmp_path.iterdir()] == ["minuit.db"]


# --- bd's interactions.jsonl ----------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="only Windows locks a file against reading")
async def test_a_log_another_program_holds_is_read_once_it_is_free(tmp_path):
    import msvcrt

    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    log_change(m, "a", "alice")
    runner.issues[0]["status"] = "closed"
    write_manifest(m, b"v2")
    with open(m.project.path / ".beads" / "interactions.jsonl", "r+b") as held:  # noqa: ASYNC230  # the lock needs a real file
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        assert await m.check("poll") is False
        assert m.status.stale and m.graph.issues["a"].status == "open"
        held.seek(0)
        msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
    assert await m.refresh("retry")
    assert [(e["kind"], e["actor"]) for e in m.store.events("test")] == [("closed", "alice")]


BAD_LINES = [
    b"not json", b"[1, 2]", b"\xff\xfe\x00", b"\0" * 40, b"[" * 200_000, b'{"a": ' + b"9" * 5000 + b"}",
    *(json.dumps({**interaction("x"), **c}).encode() for c in (
        {"id": ["x"]}, {"created_at": 7}, {"created_at": {}}, {"issue_id": ["x"]}, {"issue_id": 7},
        {"actor": {"name": "x"}}, {"kind": ["x"]}, {"extra": "x"}, {"extra": [1]}, {"extra": {"field": ["x"]}},
        {"extra": {"field": "status", "reason": {"a": 1}}})),
    json.dumps(interaction("x", actor="HALF")).replace("HALF", HALF_EMOJI).encode(),
]


@pytest.mark.parametrize("bad", BAD_LINES, ids=lambda b: b[:60].decode("ascii", "replace"))
async def test_one_bad_line_in_the_log_never_holds_up_the_project(tmp_path, bad):
    runner = FakeRunner()
    m = monitor(tmp_path, runner)
    await m.refresh("start")
    (m.project.path / ".beads" / "interactions.jsonl").write_bytes(
        bad + b"\n" + json.dumps(interaction()).encode() + b"\n")
    runner.issues[0]["status"] = "closed"
    write_manifest(m, b"v2")
    assert await m.check("poll"), m.status.error
    assert ("closed", "alice") in {(e["kind"], e["actor"]) for e in m.store.events("test") if e["issue_id"] == "a"}


# --- heartbeats, the events table, the roadmap record -------------------------------------

async def test_one_bad_heartbeat_never_holds_up_the_others(tmp_path):
    m = monitor(tmp_path, FakeRunner(), heartbeat_dir=tmp_path / "hb")
    m.heartbeat_file.parent.mkdir()
    good = {"at": "2026-12-21T00:00:00Z", "actor": "bob", "issue_id": "a", "step": "testing"}
    cut = json.dumps({**good, "step": "HALF…"}).replace("HALF", HALF_EMOJI)
    lines = [cut, "{", json.dumps({**good, "issue_id": 7}), json.dumps({**good, "step": {"x": [1]}}), json.dumps(good)]
    m.heartbeat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert await m.read_heartbeats() == 3
    steps = [e["new"] for e in m.store.events("test")]
    assert "?…" in steps and "testing" in steps
    assert await m.read_heartbeats() == 0  # the bad ones are not read again


async def test_a_heartbeat_file_that_cannot_be_read_leaves_the_project_current(tmp_path):
    m = monitor(tmp_path, FakeRunner(), heartbeat_dir=tmp_path / "hb")
    m.heartbeat_file.mkdir(parents=True)  # a folder where the file should be: reading it fails everywhere
    assert await m.refresh("start")
    assert await m.read_heartbeats() == 0
    assert not m.status.stale


def test_a_heartbeat_keeps_the_id_it_was_stored_under():
    # The id is what stops a heartbeat being stored twice, so it must not change between versions.
    e = from_heartbeat({"at": "2026-12-21T00:00:00Z", "actor": "bob", "issue_id": "a", "step": "tést 🙂"})
    assert e.source_id == "hb:acd5bb30397454b8558aec4f49f6615a"


def test_unusable_table_rows_are_left_out_and_odd_values_become_text(tmp_path):
    row = {"id": "h1", "issue_id": "a", "event_type": "status_changed", "actor": "bob",
           "old_value": '{"status":"open"}', "new_value": '{"status":"closed"}', "created_at": "2026-12-21 00:00:00"}
    for bad in ({"id": 7}, {"issue_id": ["a"]}, {"created_at": None}, {"created_at": 7}, {"new_value": "[" * 200_000}):
        assert from_event_row({**row, **bad}) == []
    odd = from_event_row({**row, "actor": {"name": "bob"}})
    assert len(Store(tmp_path / "s.db").add_events("p", odd)) == 1


@pytest.mark.parametrize("text", ["a = " + "[" * 50_000, "milestones = 7", "milestones = [1]", "\0", "updated = 2026-13-01"])
def test_a_malformed_roadmap_never_raises(text):
    parse(text)


# --- files that go away -----------------------------------------------------------------

async def test_a_repo_that_disappears_is_stale_and_comes_back(tmp_path):
    m = monitor(tmp_path, FakeRunner())
    await m.refresh("start")
    beads = m.project.path / ".beads"
    os.rename(beads, beads.with_name("gone"))
    assert await m.check("poll") is False
    assert m.status.stale and m.graph.issues["a"].title == "A"
    os.rename(beads.with_name("gone"), beads)
    await m.refresh("retry")
    assert not m.status.stale


def test_a_log_that_is_cut_off_mid_line_waits_for_the_rest(tmp_path):
    path = tmp_path / "interactions.jsonl"
    whole = json.dumps(interaction()).encode() + b"\n"
    path.write_bytes(whole + whole[:30])
    entries, offset, head = read_new_interactions(path, 0, None)
    assert len(entries) == 1 and offset == len(whole)
    path.write_bytes(whole + whole)
    assert len(read_new_interactions(path, offset, head)[0]) == 1
