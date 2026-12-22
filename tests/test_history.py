"""Names with bd 1.3 and newer (minuit-x6i): rows of beads' events table, asked for by
issue. The rows below have the shapes bd 1.4.2's source writes; tests/test_monitor.py and
tests/test_server_mode.py check them against the real bd in CI."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minuit.bd import TESTED_BD_VERSIONS, BdError, BdRunner, RawSnapshot, keeps_history
from minuit.events import from_event_row, in_order
from minuit.monitor import HISTORY_MAX_ISSUES, ProjectMonitor
from minuit.registry import Project
from minuit.store import Store

T0 = datetime(2026, 12, 21, 12, 0, 0, 500_000, tzinfo=UTC)
OPEN = json.dumps({"id": "t-1", "status": "open", "priority": 2})


def row(n: int, kind: str, after_s: int, old="", new="", actor="alice", issue="t-1") -> dict:
    """One events-table row; ids are content hashes (UUIDv5), so they carry no order."""
    at = (T0 + timedelta(seconds=after_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": f"0000000{n}-aaaa-5bbb-8ccc-dddddddddddd", "issue_id": issue, "event_type": kind, "actor": actor,
            "old_value": old, "new_value": new, "created_at": at}


@pytest.mark.parametrize(("version", "expected"), [
    ("1.2.2", False), ("1.3.0", True), ("1.4.2", True), ("v2.0", True), ("1.10.0", True), ("dev", False), ("", False),
])
def test_which_bd_keeps_history(version, expected):
    assert keeps_history(version) is expected


def test_ci_runs_the_versions_called_tested():
    workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "real-bd.yml").read_text(encoding="utf-8")
    assert f"|| '{json.dumps(TESTED_BD_VERSIONS)}'" in workflow
    assert f"&& '{json.dumps([*TESTED_BD_VERSIONS, 'newest'])}'" in workflow


async def test_the_version_warning(tmp_path):
    runner = HistoryRunner()
    m = make(tmp_path, runner, [])
    await m.refresh("start")
    assert not [w for w in m.status.warnings if "bd is version" in w]
    runner.version = "9.9.9"
    await later(m, runner, 1)
    (warning,) = [w for w in m.status.warnings if "bd is version" in w]
    assert warning.startswith("bd is version 9.9.9; Minuit was tested with 1.2.2 and 1.4.2.")


def test_each_kind_of_row():
    def one(*args, **kw):
        (e,) = from_event_row(row(1, *args, **kw))
        return e.kind, e.field, e.old, e.new, e.reason

    assert one("claimed", 1, OPEN, '{"assignee":"a","status":"in_progress"}') == (
        "status", "status", "open", "in_progress", None)
    assert one("closed", 1, "", "shipped") == ("closed", "status", None, "closed", "shipped")
    assert one("closed", 1) == ("closed", "status", None, "closed", None)
    assert one("reopened", 1, "", "not done") == ("reopened", "status", None, "open", "not done")
    # `bd update --status closed` writes the whole issue and the fields instead of a reason.
    assert one("closed", 1, OPEN, '{"status":"closed"}') == ("closed", "status", "open", "closed", None)
    assert one("status_changed", 1, "deferred", "open") == ("status", "status", "deferred", "open", None)
    assert one("lease_reclaimed", 1, "bob") == ("status", "status", "in_progress", "open", None)
    assert one("updated", 1, OPEN, '{"priority":0}') == ("priority", "priority", "2", "0", None)
    assert from_event_row(row(1, "updated", 1, OPEN, '{"notes":"x"}')) == []
    assert from_event_row(row(1, "updated", 1, OPEN, '{"priority":2}')) == []  # nothing changed
    assert from_event_row(row(1, "created", 1)) == []
    assert from_event_row({**row(1, "closed", 1), "created_at": None}) == []


def test_one_row_with_two_changes_gives_two_events_with_their_own_ids():
    both = from_event_row(row(1, "status_changed", 1, OPEN, '{"status":"in_progress","priority":1}'))
    assert [(e.field, e.new, e.actor) for e in both] == [("status", "in_progress", "alice"), ("priority", "1", "alice")]
    assert len({e.source_id for e in both}) == 2


@pytest.mark.parametrize("turn", [1, -1])
def test_rows_from_the_same_second_are_put_in_order(turn):
    rows = [row(1, "claimed", 1, OPEN, '{"status":"in_progress"}'), row(2, "closed", 1, "", "done"),
            row(3, "reopened", 1, "", "oops")][::turn]
    events = in_order([e for r in rows for e in from_event_row(r)], "open")
    assert [(e.old, e.new) for e in events] == [("open", "in_progress"), ("in_progress", "closed"), ("closed", "open")]


class HistoryRunner:
    """bd 1.4: no interactions.jsonl, and an events table asked for by issue."""

    def __init__(self, ids=("t-1",)):
        self.issues = [{"id": i, "status": "open", "priority": 2, "title": i, "updated_at": "0"} for i in ids]
        self.rows: list[dict] = []
        self.taken_at, self.version, self.fail = T0, "1.4.2", False
        self.asked: list[list[str]] = []

    def snapshot(self) -> RawSnapshot:
        return RawSnapshot(issues=[dict(i) for i in self.issues], ready=[], blocked=[], bd_version=self.version,
                           taken_at=self.taken_at)

    def issue_history(self, ids):
        self.asked.append(ids)
        if self.fail:
            raise BdError("no")
        return [r for r in self.rows if r["issue_id"] in ids]

    def server_issue_history(self, ids, since):
        return self.issue_history(ids)

    def database_hash(self):
        return "h"


def make(tmp_path: Path, runner, published: list, mode="embedded") -> ProjectMonitor:
    repo = tmp_path / "repo"
    noms = repo / ".beads" / "embeddeddolt" / "t" / ".dolt" / "noms"
    noms.mkdir(parents=True)
    (noms / "manifest").write_bytes(b"v1")
    project = Project(name="T", path=repo, project_id="pid", mode=mode)
    return ProjectMonitor(project, Store(tmp_path / "m.db"), runner,
                          lambda msg: published.extend(msg.get("events", [])))


async def later(m, runner, seconds: float, **changes) -> None:
    runner.taken_at = T0 + timedelta(seconds=seconds)
    runner.issues[0].update(updated_at=str(seconds), **changes)
    assert await m.refresh("test")


def seen(published, *fields):
    return [tuple(e[f] for f in fields) for e in published if e["field"] in ("status", "priority")]


@pytest.mark.parametrize(("mode", "source"), [("embedded", "history"), ("server", "server")])
async def test_names_come_from_the_events_table_once(tmp_path, mode, source):
    runner, published = HistoryRunner(), []
    runner.rows = [row(9, "closed", -3600, "", "long ago", "zed")]
    m = make(tmp_path, runner, published, mode)
    assert await m.refresh("start")
    assert runner.asked == [] and published == []  # nothing from before Minuit watched

    runner.rows += [row(1, "claimed", 10, OPEN, '{"status":"in_progress"}', "bob"),
                    row(2, "closed", 20, "", "done", "carol")]
    await later(m, runner, 30, status="closed", close_reason="done")
    # Both steps, though the snapshots only saw the start and the end.
    assert seen(published, "old", "new", "actor", "reason", "source") == [
        ("open", "in_progress", "bob", None, source), ("in_progress", "closed", "carol", "done", source)]

    published.clear()
    await later(m, runner, 31, title="renamed")
    assert seen(published, "new") == [] and [e["kind"] for e in published] == ["title"]


async def test_a_change_made_while_bd_was_asked_is_named_and_not_repeated(tmp_path):
    runner, published = HistoryRunner(), []
    m = make(tmp_path, runner, published)
    await m.refresh("start")
    # The row is already there, but the snapshot was taken just before the close.
    runner.rows = [row(1, "closed", 10, "", "done", "bob")]
    await later(m, runner, 10, title="new")
    await later(m, runner, 12, status="closed")
    assert seen(published, "new", "actor") == [("closed", "bob")]


async def test_without_a_matching_row_no_name_is_guessed(tmp_path):
    """After `bd dolt pull` a teammate's close arrives without its row: the old one isn't theirs."""
    runner, published = HistoryRunner(), []
    runner.rows = [row(1, "closed", -600, "", "first time", "alice")]
    m = make(tmp_path, runner, published)
    await m.refresh("start")
    await later(m, runner, 10, status="closed")
    assert seen(published, "new", "actor", "source") == [("closed", None, "diff")]


async def test_a_failed_read_still_shows_the_change(tmp_path):
    runner, published = HistoryRunner(), []
    runner.fail = True
    m = make(tmp_path, runner, published)
    await m.refresh("start")
    await later(m, runner, 10, status="closed")
    assert seen(published, "new", "actor") == [("closed", None)] and m.status.error is None


async def test_with_the_audit_log_on_each_change_shows_once(tmp_path):
    runner, published = HistoryRunner(), []
    m = make(tmp_path, runner, published)
    await m.refresh("start")
    runner.rows = [row(1, "claimed", 10, OPEN, '{"status":"in_progress"}', "bob")]
    at = (T0 + timedelta(seconds=10)).isoformat()
    (m.project.path / ".beads" / "interactions.jsonl").write_text(json.dumps({
        "id": "int-1", "kind": "field_change", "created_at": at, "actor": "bob", "issue_id": "t-1",
        "extra": {"field": "status", "old_value": "open", "new_value": "in_progress"}}) + "\n", encoding="utf-8")
    await later(m, runner, 11, status="in_progress")
    assert runner.asked == []  # the log already said who
    await later(m, runner, 12, title="new")  # asked now, and the same change is still inside the window
    assert runner.asked == [["t-1"]]
    assert seen(published, "new", "source") == [("in_progress", "interactions")]


async def test_old_bd_is_not_asked_and_a_big_change_is_capped(tmp_path):
    ids = tuple(f"t-{n}" for n in range(HISTORY_MAX_ISSUES + 10))
    runner, published = HistoryRunner(ids), []
    m = make(tmp_path, runner, published)
    await m.refresh("start")
    for n, issue in enumerate(runner.issues):  # the ones whose status moved are asked about first
        issue.update({"updated_at": "1"} if n < 10 else {"updated_at": "1", "status": "closed"})
    runner.taken_at = T0 + timedelta(seconds=5)
    assert await m.refresh("test")
    assert runner.asked == [list(ids[10:])]
    assert len(seen(published, "new")) == HISTORY_MAX_ISSUES

    runner.version = "1.2.2"
    await later(m, runner, 20, status="closed")
    assert len(runner.asked) == 1


def test_the_commands_sent_to_bd(tmp_path, monkeypatch):
    runner, sent = BdRunner(tmp_path, tmp_path / "bd.exe"), []

    def run_json(*args):
        sent.append(args)
        return None if "t-2" in args else [{"id": "x", "issue_id": "t-1"}]

    monkeypatch.setattr(runner, "run_json", run_json)
    # Issue ids come from the repo: one that isn't a plain id reaches neither the command line nor SQL.
    assert runner.issue_history(["t-1", "t-2", "--db=x", "x' or 1=1"]) == [{"id": "x", "issue_id": "t-1"}]
    assert sorted(sent) == [("history", "t-1", "--events"), ("history", "t-2", "--events")]
    sent.clear()
    runner.server_issue_history(["t-1", "x' or 1=1"], T0)
    ((command, query),) = sent
    assert command == "sql" and "in ('t-1')" in query and "created_at >= '2026-12-20 12:00:00'" in query
    sent.clear()
    assert runner.server_issue_history(["'"], T0) == [] and sent == []
