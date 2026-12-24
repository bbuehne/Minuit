"""How changes read in the feed: sentences, blocks per issue, days and times."""

from datetime import UTC, datetime, timedelta

from minuit.feedview import SHOWN_ACTIONS, describe, feed_days, parse_time, planned, time_label, when

NOW = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)


def ev(id, at, kind, issue="p-1", project="p", **kw):
    return {"id": id, "project": project, "issue_id": issue, "at": at, "kind": kind, **kw}


def test_bd_and_heartbeat_times_parse_including_seven_fraction_digits():
    assert parse_time("2026-12-12T01:08:35.1113145Z") == datetime(2026, 12, 12, 1, 8, 35, 111314, tzinfo=UTC)
    assert parse_time("2026-12-12T01:10:16.255Z").microsecond == 255000
    assert parse_time("2026-12-12T01:10:17.222968+00:00") is not None
    assert parse_time("2026-12-12T01:10:17") .tzinfo == UTC  # no zone: taken as UTC
    assert parse_time("yesterday-ish") is None and parse_time(None) is None


def test_each_kind_reads_as_a_sentence():
    def text(kind, **kw):
        a = describe(ev(1, "2026-12-11T17:00:00Z", kind, **kw))
        return a.text + (f" {a.ref}" if a.ref else "")

    assert text("closed", reason="done") == "Closed"
    assert text("status", old="open", new="in_progress") == "Started work"
    assert text("status", old="open", new="weird_state") == "Status changed to weird state"
    assert text("closed", old="open", new="closed") == "Closed"
    assert text("closed", old="open", new="wont_fix") == "Closed as wont fix"
    assert text("priority", old="2", new="1") == "Priority raised to P1 (was P2)"
    assert text("priority", old="1", new="3") == "Priority lowered to P3 (was P1)"
    assert text("assignee", new="alice") == "Assigned to alice"
    assert text("assignee", old="alice") == "Unassigned (was alice)"
    assert text("dependency_added", field="blocks", new="p-2") == "Now waits on p-2"
    assert text("dependency_added", field="parent-child", new="p-epic") == "Put under p-epic"
    assert text("dependency_removed", field="blocks", old="p-2") == "No longer waits on p-2"
    assert text("became_ready") == "Ready to start"
    assert text("heartbeat", new="ran_tests") == "Agent update: ran tests"
    assert text("something_new", new="x") == "Something new"  # unknown kinds still read
    assert describe(ev(1, "x", "closed", reason="  Finished A2 ")).detail == "Finished A2"
    assert describe(ev(1, "x", "closed", reason="   ")).detail is None


def test_a_busy_block_shows_its_newest_changes_and_folds_the_rest():
    events = [ev(i, f"2026-12-11T17:{50 + i:02d}:00Z", "note", new=f"note {i}") for i in range(6, 0, -1)]
    block = feed_days(events, {}, now=NOW, tz=UTC)[0].groups[0]
    assert len(block.actions) == 6 and SHOWN_ACTIONS == 3
    assert [a.detail for a in block.shown] == ["note 4", "note 5", "note 6"]
    assert [a.detail for a in block.earlier] == ["note 1", "note 2", "note 3"]
    small = feed_days(events[:2], {}, now=NOW, tz=UTC)[0].groups[0]
    assert len(small.shown) == 2 and small.earlier == []


def test_relative_times_today_clock_time_before():
    assert time_label(NOW - timedelta(seconds=20), NOW) == "just now"
    assert time_label(NOW - timedelta(minutes=5), NOW) == "5 min ago"
    assert time_label(NOW - timedelta(hours=3), NOW) == "3 h ago"
    assert time_label(NOW - timedelta(days=1, hours=1), NOW) == "17:00"


def test_one_time_reads_with_its_day_unless_it_is_today():
    def read(value):
        w = when(value, NOW, UTC)
        return w.text, w.clock, w.today

    assert read("2026-12-11T17:54:30.1113145Z") == ("5 min ago", "17:54", True)
    assert read("2026-12-10T09:00:00+00:00") == ("yesterday 09:00", "yesterday 09:00", False)
    assert read("2026-12-03 09:00:00") == ("Thu 03 Dec 09:00",) * 2 + (False,)
    assert read("2025-12-03T09:00:00Z")[0] == "Wed 03 Dec 2025 09:00"
    assert when("2026-12-11T17:55:00Z", NOW, UTC).full == "Fri 11 Dec 2026, 17:55:00"
    assert when(None) is None and when("soon") is None


def test_events_group_by_issue_and_day_oldest_first_inside_a_block():
    events = [  # newest first, as the store returns them
        ev(5, "2026-12-11T17:58:00Z", "assignee", new="alice", actor="alice"),
        ev(4, "2026-12-11T17:58:00Z", "status", old="open", new="in_progress", actor="alice"),
        ev(3, "2026-12-11T17:50:00Z", "created", issue="p-2", new="Second"),
        ev(2, "2026-12-11T17:20:00Z", "note", new="older note"),  # same issue, too long ago
        ev(1, "2026-12-10T09:00:00Z", "created", new="First"),
    ]
    days = feed_days(events, {}, {"p": "Project P"}, now=NOW, tz=UTC)
    assert [d.label for d in days] == ["Today", "Yesterday"]
    today = days[0].groups
    assert [(g.issue_id, [a.text for a in g.actions]) for g in today] == [
        ("p-1", ["Started work", "Assigned to alice"]),
        ("p-2", ["Created"]),
        ("p-1", ["Note"]),
    ]
    assert today[0].event_id == 5 and today[0].actors == ["alice"] and today[0].time_label == "2 min ago"
    assert today[0].project_name == "Project P"
    assert today[1].title == "Second"  # no graph: a created event's text is the title
    assert days[1].groups[0].time_label == "09:00"


def test_a_repeated_detail_in_one_block_is_shown_once():
    events = [
        ev(3, "2026-12-11T17:59:00Z", "heartbeat", new="ran_tests", reason="tests: 9 passed"),
        ev(2, "2026-12-11T17:58:00Z", "heartbeat", new="claimed", reason="tests: 9 passed"),
    ]
    block = feed_days(events, {}, now=NOW, tz=UTC)[0].groups[0]
    assert [a.detail for a in block.actions] == ["tests: 9 passed", None]


def test_unreadable_times_still_show():
    days = feed_days([ev(1, "sometime", "note", new="hi")], {}, now=NOW, tz=UTC)
    assert days[0].label == "Unknown time" and days[0].groups[0].time_label == "sometime"


def test_a_block_key_survives_a_newer_change_joining_it():
    older = [ev(2, "2026-12-11T17:50:00Z", "note", new="b"), ev(1, "2026-12-11T17:40:00Z", "created", new="T")]
    before = feed_days(older, {}, now=NOW, tz=UTC)[0].groups[0]
    after = feed_days([ev(3, "2026-12-11T17:55:00Z", "note", new="c")] + older, {}, now=NOW, tz=UTC)[0].groups[0]
    assert before.key == after.key == "p:p-1:1"


def test_planned_dates():
    """bd 1.2.2 keeps `--due 2027-02-01` as midnight UTC: it stays that day in every time zone."""
    assert planned("2027-02-01T00:00:00Z") == "Mon 01 Feb 2027"
    assert planned("2027-02-01T09:30:00Z").endswith(datetime(2027, 2, 1, 9, 30, tzinfo=UTC).astimezone().strftime("%H:%M"))
    assert planned("soon") == "soon" and planned(None) == ""
