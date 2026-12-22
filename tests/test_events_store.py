import json
from pathlib import Path

from minuit.bd import RawSnapshot
from minuit.events import DIFF, INTERACTIONS, Event, diff, from_interaction, merge
from minuit.model import Issue
from minuit.store import Store, read_new_interactions

FOLIO = Path(__file__).parent / "fixtures" / "folio-2026-12-10"
AT = "2026-12-10T12:00:00+00:00"


def issue(i, **kw):
    return Issue.from_bd({"id": i, "status": "open", **kw})


# -- interactions --------------------------------------------------------------------


def test_close_interaction_keeps_actor_and_reason():
    e = from_interaction({
        "id": "int-1", "kind": "field_change", "created_at": "2026-12-11T01:14:38Z", "actor": "Owner",
        "issue_id": "f-1", "extra": {"field": "status", "old_value": "in_progress", "new_value": "closed",
                                     "reason": "Gate passed"},
    })
    assert (e.kind, e.old, e.new, e.actor, e.reason, e.source, e.source_id) == (
        "closed", "in_progress", "closed", "Owner", "Gate passed", INTERACTIONS, "int-1")


def test_reopen_and_priority_interactions():
    base = {"kind": "field_change", "created_at": "t", "issue_id": "f-1"}
    reopened = from_interaction({**base, "extra": {"field": "status", "old_value": "closed", "new_value": "open"}})
    prio = from_interaction({**base, "extra": {"field": "priority", "old_value": 2, "new_value": 0}})
    assert reopened.kind == "reopened"
    assert (prio.kind, prio.old, prio.new) == ("priority", "2", "0")


def test_unusable_interaction_is_skipped():
    assert from_interaction({"kind": "field_change"}) is None


def test_every_folio_interaction_parses():
    lines = (FOLIO / "interactions.jsonl").read_text(encoding="utf-8").splitlines()
    events = [from_interaction(json.loads(line)) for line in lines if line.strip()]
    assert events and all(e is not None for e in events)
    assert any(e.kind == "closed" and e.reason for e in events)


# -- diffs ------------------------------------------------------------------------


def test_first_snapshot_has_no_baseline_so_diff_is_only_called_with_one():
    assert diff({}, {}, AT) == []


def test_diff_finds_what_interactions_never_record():
    prev = {"a": issue("a", notes="Started.", labels=["m1"], comment_count=0)}
    curr = {
        "a": issue("a", notes="Started.\nTests passing.", labels=["m1", "gate"], comment_count=1,
                   title="Renamed", dependencies=[{"issue_id": "a", "depends_on_id": "b", "type": "blocks"}]),
        "b": issue("b", title="New one"),
    }
    kinds = {(e.kind, e.issue_id, e.new) for e in diff(prev, curr, AT)}
    assert {("created", "b", "New one"), ("note", "a", "Tests passing."), ("label_added", "a", "gate"),
            ("comment", "a", "1"), ("title", "a", "Renamed"), ("dependency_added", "a", "b")} <= kinds


def test_diff_reports_close_with_reason_and_rewritten_notes():
    prev = {"a": issue("a", notes="old text")}
    curr = {"a": issue("a", status="closed", close_reason="done", notes="different")}
    events = {e.kind: e for e in diff(prev, curr, AT)}
    assert events["closed"].reason == "done"
    assert (events["notes_changed"].old, events["notes_changed"].new) == ("old text", "different")


def test_ready_and_blocked_transitions_come_from_bd_sets():
    prev = {"a": issue("a"), "b": issue("b")}
    curr = {"a": issue("a"), "b": issue("b"), "c": issue("c")}
    events = diff(prev, curr, AT, prev_ready={"b"}, curr_ready={"a", "c"}, prev_blocked={"a"}, curr_blocked={"b"})
    got = {(e.kind, e.issue_id) for e in events}
    assert ("became_ready", "a") in got and ("became_blocked", "b") in got
    assert ("became_ready", "c") not in got  # new issues are reported as created


def test_merge_prefers_interaction_and_takes_diff_reason():
    inter = Event("t1", "closed", "a", "status", "in_progress", "closed", actor="agent-7",
                  source=INTERACTIONS, source_id="int-9")
    d_close = Event("t2", "closed", "a", "status", "open", "closed", reason="merged")
    d_note = Event("t2", "note", "a", "notes", None, "done")
    merged = merge([inter], [d_close, d_note])
    assert [(e.kind, e.source) for e in merged] == [("closed", INTERACTIONS), ("note", DIFF)]
    assert merged[0].actor == "agent-7" and merged[0].reason == "merged"


# -- store -------------------------------------------------------------------------


def test_snapshot_round_trip(tmp_path):
    store = Store(tmp_path / "m.db")
    snap = RawSnapshot(issues=[{"id": "a", "title": "café"}], ready=[{"id": "a"}], blocked=[], bd_version="1.2.2")
    store.save_snapshot("folio", snap, "hash1")
    store.close()
    loaded = Store(tmp_path / "m.db").load_snapshot("folio")
    assert loaded.manifest_hash == "hash1"
    assert loaded.snapshot.issues == snap.issues and loaded.snapshot.taken_at == snap.taken_at


def test_events_survive_restart_and_interactions_are_not_duplicated(tmp_path):
    store = Store(tmp_path / "m.db")
    e = Event("t", "closed", "a", "status", "open", "closed", source=INTERACTIONS, source_id="int-1")
    assert len(store.add_events("folio", [e, Event("t", "note", "a")])) == 2
    store.close()
    store = Store(tmp_path / "m.db")
    assert store.add_events("folio", [e]) == []  # same source_id: skipped
    assert [r["kind"] for r in store.events("folio")] == ["note", "closed"]  # newest first
    assert store.events("other") == []


def test_lists_order_by_event_time_not_arrival(tmp_path):
    """minuit-6au: a change found late (a diff after a restart) sits where its time puts it."""
    store = Store(tmp_path / "m.db")
    store.add_events("p", [Event("2026-12-11T10:00:00Z", "heartbeat", "a", source_id="h1")])
    store.add_events("p", [Event("2026-12-11T11:00:00.1234567Z", "heartbeat", "a", source_id="h2")])
    store.add_events("p", [Event("2026-12-11T09:30:00.123+00:00", "created", "a")])  # found late
    store.add_events("p", [Event("2026-12-11T12:30:00+02:00", "note", "a")])  # 10:30 UTC
    assert [r["kind"] + ":" + (r["source_id"] or "") for r in store.events("p")] == [
        "heartbeat:h2", "note:", "heartbeat:h1", "created:"]
    assert [r["at"] for r in store.events("p", issue_id="a")][-1] == "2026-12-11T09:30:00.123000+00:00"


def test_paging_after_an_id_still_follows_arrival(tmp_path):
    """The live stream and /api/.../events?after= resume from the last id seen."""
    store = Store(tmp_path / "m.db")
    (first, _), = store.add_events("p", [Event("2026-12-11T10:00:00Z", "note", "a")])
    store.add_events("p", [Event("2026-12-11T09:00:00Z", "created", "a")])
    assert [r["kind"] for r in store.events("p", after_id=first)] == ["created"]


def test_times_stored_before_normalising_are_rewritten_on_open(tmp_path):
    store = Store(tmp_path / "m.db")
    with store._db:
        store._db.execute("INSERT INTO events (project, at, kind, issue_id, source) VALUES "
                          "('p', '2026-12-11T10:00:00Z', 'note', 'a', 'diff'), "
                          "('p', '2026-12-11T09:00:00.5+00:00', 'created', 'a', 'diff'), "
                          "('p', 'not a time', 'note', 'b', 'diff')")
    store.close()
    rows = Store(tmp_path / "m.db").events("p")
    assert [r["at"] for r in rows] == [
        "not a time", "2026-12-11T10:00:00.000000+00:00", "2026-12-11T09:00:00.500000+00:00"]


def test_interactions_position_is_kept_per_project(tmp_path):
    store = Store(tmp_path / "m.db")
    store.set_interactions_position("folio", 120, "abc")
    assert store.interactions_position("folio") == (120, "abc")
    assert store.interactions_position("new") == (0, None)


# -- reading interactions.jsonl incrementally ------------------------------------------


def line(n):
    return json.dumps({"id": f"int-{n}", "issue_id": "a"}) + "\n"


def test_reads_only_new_complete_lines(tmp_path):
    f = tmp_path / "interactions.jsonl"
    f.write_text(line(1) + line(2))
    entries, offset, head = read_new_interactions(f, 0, None)
    assert [e["id"] for e in entries] == ["int-1", "int-2"]
    with f.open("a", encoding="utf-8") as fh:
        fh.write(line(3) + '{"id": "int-4", "iss')  # a half-written last line
    entries, offset2, head2 = read_new_interactions(f, offset, head)
    assert [e["id"] for e in entries] == ["int-3"] and head2 == head
    with f.open("a", encoding="utf-8") as fh:
        fh.write('ue_id": "a"}\n')
    entries, _, _ = read_new_interactions(f, offset2, head2)
    assert [e["id"] for e in entries] == ["int-4"]


def test_rewritten_or_truncated_file_is_reread(tmp_path):
    f = tmp_path / "interactions.jsonl"
    f.write_text(line(1) + line(2) + line(3))
    _, offset, head = read_new_interactions(f, 0, None)
    f.write_text(line(1))  # shorter than the offset
    entries, _, _ = read_new_interactions(f, offset, head)
    assert [e["id"] for e in entries] == ["int-1"]
    f.write_text(line(9) + line(2) + line(3) + line(4))  # longer, but the first line changed
    entries, _, _ = read_new_interactions(f, offset, head)
    assert [e["id"] for e in entries] == ["int-9", "int-2", "int-3", "int-4"]


def test_missing_file_and_bad_lines(tmp_path):
    assert read_new_interactions(tmp_path / "none.jsonl", 0, None) == ([], 0, None)
    f = tmp_path / "interactions.jsonl"
    f.write_text("not json\n" + line(1) + "[1, 2]\n")
    entries, _, _ = read_new_interactions(f, 0, None)
    assert [e["id"] for e in entries] == ["int-1"]


def test_snapshot_keeps_done_statuses(tmp_path):
    store = Store(tmp_path / "s.db")
    snap = RawSnapshot(issues=[], ready=[], blocked=[], bd_version="1.2.2", done_statuses=("closed", "wontfix"))
    store.save_snapshot("p", snap, None)
    assert store.load_snapshot("p").snapshot.done_statuses == ("closed", "wontfix")


def test_a_database_from_before_owners_keeps_its_history(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    store.add_events("p", [Event("2026-12-11T10:00:00Z", "note", "a")])
    store.set_interactions_position("p", 7, "h")
    with store._db:
        store._db.execute("ALTER TABLE project_state DROP COLUMN project_id")
    store.close()
    store = Store(path)
    store.claim("p", "pid-1")  # the first owner takes what is there
    assert len(store.events("p")) == 1 and store.interactions_position("p") == (7, "h")
    store.claim("p", "pid-2")
    assert store.events("p") == [] == store.events() and store.interactions_position("p") == (0, None)
    store.add_events("p", [Event("2026-12-12T10:00:00Z", "note", "b")])
    store.claim("p", "pid-1")
    assert [e["issue_id"] for e in store.events()] == ["a"] and store.interactions_position("p") == (7, "h")
    store.claim("p", "pid-1")
    assert len(store.events("p")) == 1


def test_a_projects_own_done_status_is_a_close(tmp_path):
    done = ("closed", "wontfix")
    line = {"id": "i1", "kind": "field_change", "created_at": "2026-12-21T00:00:00Z", "issue_id": "a", "actor": "alice",
            "extra": {"field": "status", "old_value": "open", "new_value": "wontfix"}}
    assert from_interaction(line).kind == "status" and from_interaction(line, done).kind == "closed"
    a = {"a": Issue.from_bd({"id": "a", "status": "open"})}
    b = {"a": Issue.from_bd({"id": "a", "status": "wontfix"}, done)}
    c = {"a": Issue.from_bd({"id": "a", "status": "closed"}, done)}
    kinds = lambda x, y: [e.kind for e in diff(x, y, "t", done=done)]  # noqa: E731
    assert (kinds(a, b), kinds(b, a), kinds(b, c), kinds(c, b)) == (["closed"], ["reopened"], ["status"], ["status"])
    both = merge([from_interaction(line, done)], diff(a, b, "t", done=done))
    assert [(e.kind, e.actor) for e in both] == [("closed", "alice")]


def test_paging_with_after_skips_nothing_and_actors_are_found_far_back(tmp_path):
    store = Store(tmp_path / "m.db")
    store.add_events("p", [Event("2026-12-11T10:00:00Z", "note", f"i-{n}", actor="old" if n < 2 else "new")
                           for n in range(10)])
    seen, last = [], 0
    while page := store.events("p", after_id=last, limit=3):
        seen += [e["id"] for e in page]
        last = page[-1]["id"]
    assert seen == list(range(1, 11))
    assert store.events("p", limit=3)[0]["id"] == 10  # without it, the newest
    assert [e["issue_id"] for e in store.events("p", limit=3, actors=["old"])] == ["i-1", "i-0"]
    assert store.events("p", actors=[]) == [] and store.touched("p", "old") == {"i-0", "i-1"}
