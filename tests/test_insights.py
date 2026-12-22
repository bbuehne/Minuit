"""The Insights numbers (docs/design.md, Project insights), on hand-built graphs."""

from datetime import UTC, datetime

import pytest

from minuit.events import Event
from minuit.insights import insights, outcome, percentile, span
from minuit.model import Graph
from minuit.store import Store

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # a Wednesday; its week starts Mon 14 Dec
DONE = ("closed", "wontfix")


def iso(day: int, hour: int = 12, month: int = 12) -> str:
    return datetime(2026, month, day, hour, tzinfo=UTC).isoformat().replace("+00:00", "Z")


def issue(id, created, status="open", closed=None, started=None, type="task", parent=None, labels=(),
          deps=(), updated=None):
    d = {"id": id, "title": id.upper(), "status": status, "issue_type": type, "created_at": created,
         "closed_at": closed, "started_at": started, "labels": list(labels), "updated_at": updated}
    links = [{"issue_id": id, "depends_on_id": on, "type": kind} for on, kind in deps]
    if parent:
        links.append({"issue_id": id, "depends_on_id": parent, "type": "parent-child"})
    d["dependencies"] = links
    return d


def graph(*issues, blocked=None):
    return Graph.from_bd(list(issues), [], [{"id": i, "blocked_by": b} for i, b in (blocked or {}).items()],
                         done_statuses=DONE)


def ev(kind, issue_id, day, hour=12, old=None, new=None, month=12):
    return {"at": iso(day, hour, month), "kind": kind, "issue_id": issue_id, "old": old, "new": new}


# -- dismissed comes from clear signals only ----------------------------------------------


def test_outcomes_from_clear_signals_only():
    g = graph(
        issue("done", iso(1), "closed", closed=iso(3)),
        issue("dup", iso(1), "closed", closed=iso(3)),  # close reason wording is never read
        issue("wont", iso(1), "wontfix", updated=iso(4)),
        issue("old", iso(1), "closed", closed=iso(5), deps=[("new", "supersedes")]),
        issue("new", iso(1)),
        issue("tagged", iso(1), "closed", closed=iso(6), labels=["wontfix-label"]),
    )
    g.issues["dup"].close_reason = "duplicate of done"
    out = {i: outcome(g.issues[i], {}, "wontfix-label") for i in g.issues}
    assert out["done"].kind == out["dup"].kind == "resolved"
    assert (out["wont"].kind, out["wont"].why) == ("dismissed", "status wontfix")
    assert out["wont"].at == datetime(2026, 12, 4, 12, tzinfo=UTC)  # no closed_at: updated_at
    assert (out["old"].kind, out["old"].why) == ("dismissed", "superseded")
    assert (out["tagged"].kind, out["tagged"].why) == ("dismissed", "label wontfix-label")
    assert out["new"] is None
    assert outcome(g.issues["tagged"], {}, None).kind == "resolved"  # the label only counts when set


def test_a_custom_done_status_takes_its_time_from_the_log():
    g = graph(issue("wont", iso(1), "wontfix", updated=iso(9)))
    data = insights(g, [ev("status", "wont", 2, old="open", new="wontfix")], NOW)
    assert data["totals"]["dismissed"] == 1
    assert data["range"]["unit"] == "day"  # the project is two weeks old
    day = next(p for p in data["flow"]["periods"] if p["start"] == "2026-12-02")
    assert day["dismissed"] == 1


# -- flow -------------------------------------------------------------------------------


def test_four_weeks_are_shown_by_day_with_running_totals_from_before_the_range():
    g = graph(
        issue("a", iso(10, month=11), "closed", closed=iso(12, month=11)),  # before the range
        issue("b", iso(1), "closed", closed=iso(8)),
        issue("c", iso(8)),
        issue("d", iso(15), "deferred"),
    )
    events = [ev("status", "d", 15, old="open", new="deferred")]
    data = insights(g, events, NOW, "4w")
    assert data["range"]["unit"] == "day" and data["range"]["from"] == "2026-11-19"
    days = {p["start"]: p for p in data["flow"]["periods"]}
    assert len(days) == 28 and data["flow"]["periods"][-1]["start"] == "2026-12-16"
    assert days["2026-12-01"]["opened"] == 1
    assert days["2026-12-08"]["opened"] == 1 and days["2026-12-08"]["resolved"] == 1
    assert days["2026-12-15"]["opened"] == 1 and days["2026-12-15"]["deferred"] == 1
    assert days["2026-12-15"]["tip"] == "Tue 15 Dec"
    last = data["flow"]["periods"][-1]
    assert (last["total_opened"], last["total_resolved"]) == (4, 2)  # a, opened and closed before, included
    assert data["totals"] == {"total": 4, "resolved": 2, "dismissed": 0, "deferred": 1, "open": 2}
    assert data["flow"]["throughput"]["last"] == 0 and data["flow"]["throughput"]["best"] == 1


def test_three_months_and_a_long_history_are_shown_by_week():
    g = graph(issue("a", iso(1, month=6)), issue("b", iso(9), "closed", closed=iso(10)))
    three = insights(g, [], NOW, "3m")
    assert three["range"]["unit"] == "week" and len(three["flow"]["periods"]) == 13
    assert three["flow"]["periods"][-1]["start"] == "2026-12-14"
    assert three["flow"]["periods"][-1]["tip"] == "Week of 14 Dec"
    whole = insights(g, [], NOW, "all")
    assert whole["range"]["unit"] == "week" and whole["flow"]["periods"][0]["start"] == "2026-06-01"  # a Monday
    week = next(p for p in whole["flow"]["periods"] if p["start"] == "2026-12-07")
    assert week["opened"] == 1 and week["resolved"] == 1


def test_an_unknown_range_falls_back_to_all():
    g = graph(issue("a", iso(1, month=10)))
    data = insights(g, [], NOW, "nonsense")
    assert data["range"]["key"] == "all" and data["flow"]["periods"][0]["start"] == "2026-09-28"


# -- cycle and lead time ------------------------------------------------------------------


def test_cycle_and_lead_time_of_resolved_issues():
    g = graph(
        issue("a", iso(1, 0), "closed", closed=iso(3, 0), started=iso(2, 0)),  # cycle 24 h, lead 48 h
        issue("b", iso(1, 0), "closed", closed=iso(5, 0), started=iso(4, 0)),  # cycle 24 h, lead 96 h
        issue("c", iso(1, 0), "closed", closed=iso(2, 0)),  # never started: lead only
        issue("w", iso(1, 0), "wontfix", updated=iso(9)),  # dismissed: not counted
    )
    data = insights(g, [], NOW)
    assert data["cycle"]["cycle"]["count"] == 2 and data["cycle"]["cycle"]["median"] == "24 h"
    assert data["cycle"]["lead"]["count"] == 3 and data["cycle"]["lead"]["median_h"] == 48
    assert data["cycle"]["lead"]["slow"] == "4 days"


def test_no_resolved_issues_gives_no_times():
    assert insights(graph(issue("a", iso(1))), [], NOW)["cycle"] == {"cycle": None, "lead": None}


# -- backlog age ----------------------------------------------------------------------------


def test_backlog_ages_in_bands_with_the_oldest_listed():
    g = graph(
        issue("new", iso(16, 6)),
        issue("week", iso(12)),
        issue("month", iso(25, month=11)),
        issue("ancient", iso(1, month=6)),
        issue("gone", iso(1, month=1), "closed", closed=iso(2)),
    )
    data = insights(g, [], NOW)["backlog"]
    assert [b["count"] for b in data["bands"]] == [1, 1, 1, 0, 1]
    assert [o["id"] for o in data["oldest"]] == ["ancient", "month", "week", "new"]
    assert data["open"] == 4


# -- type mix ---------------------------------------------------------------------------------


def test_types_get_columns_and_the_rest_fold_into_other():
    kinds = ["bug", "bug", "bug", "task", "task", "feature", "chore", "docs", "spike"]
    g = graph(*(issue(f"i{n}", iso(15), type=k) for n, k in enumerate(kinds)))
    data = insights(g, [], NOW, "4w")["types"]
    assert data["columns"] == ["bug", "task", "chore", "docs", "other"]
    day = next(p for p in data["periods"] if p["start"] == "2026-12-15")
    assert day["counts"] == {"bug": 3, "task": 2, "chore": 1, "docs": 1, "other": 2}
    assert next(s for s in data["shares"] if s["type"] == "bug")["share"] == pytest.approx(3 / 9)


# -- added after work began ---------------------------------------------------------------------


def test_added_after_work_began_is_split_by_clear_signals():
    g = graph(
        issue("e", iso(1), type="epic"),
        issue("p1", iso(1), "closed", closed=iso(4), started=iso(3), parent="e"),
        issue("p2", iso(2), parent="e"),
        issue("x", iso(5), parent="e", deps=[("p1", "discovered-from")]),
        issue("y", iso(6), parent="e", deps=[("p1", "caused-by")]),
        issue("z", iso(7), parent="e"),
        issue("quiet", iso(1), type="epic"),
        issue("q1", iso(2), parent="quiet"),
    )
    rows = {r["id"]: r for r in insights(g, [], NOW)["added"]}
    e = rows["e"]
    assert (e["planned"], e["added"], e["found"], e["other"]) == (2, 3, 2, 1)
    assert e["began"] == "2026-12-03" and e["share"] == pytest.approx(1.5)
    assert rows["quiet"]["began"] is None and rows["quiet"]["added"] == 0


# -- reopens and blocked spells (from the log) ------------------------------------------------


def test_reopen_rate_and_history_start():
    g = graph(issue("a", iso(1), "closed", closed=iso(10)), issue("b", iso(1), "closed", closed=iso(11)))
    events = [ev("closed", "a", 3, new="closed"), ev("reopened", "a", 4, old="closed", new="open"),
              ev("closed", "a", 10, new="closed")]
    data = insights(g, events, NOW)
    assert data["reopens"]["reopened"] == 1 and data["reopens"]["closes"] == 2
    assert data["reopens"]["rate"] == 0.5 and data["history_from"] == "2026-12-03"


def test_blocked_spells_end_at_ready_close_or_now():
    g = graph(issue("a", iso(1)), issue("b", iso(1)), issue("c", iso(1)), blocked={"c": ["a"]})
    events = [
        ev("became_blocked", "a", 2, 0), ev("became_ready", "a", 3, 0),  # 24 h
        ev("became_blocked", "b", 4, 0), ev("closed", "b", 4, 12, new="closed"),  # 12 h
        ev("became_blocked", "c", 15, 12),  # still blocked: 24 h up to NOW
    ]
    data = insights(g, events, NOW)["blocked"]
    assert data["spells"] == 3 and data["issues"] == 3 and data["now"] == 1
    assert data["total"] == "2.5 days" and data["median"] == "24 h"


# -- forecast ------------------------------------------------------------------------------------


def test_forecast_is_hidden_under_a_week_of_history():
    g = graph(issue("e", iso(12), type="epic"), issue("k", iso(12), parent="e"))
    (row,) = insights(g, [], NOW)["forecast"]
    assert row["estimate"] is None and "7 days" in row["why"]


def test_forecast_gives_a_range_from_good_average_and_slow_days():
    # 10 days of history (Dec 6..15); closes on 6 of them, so a slow day closes nothing
    kids = [issue(f"k{n}", iso(6), parent="e") for n in range(6)]  # open
    close_days = [7, 8, 8, 10, 12, 14, 15, 15]
    kids += [issue(f"c{n}", iso(6), "closed", closed=iso(d), parent="e") for n, d in enumerate(close_days)]
    g = graph(issue("e", iso(6), type="epic"), *kids)
    (row,) = insights(g, [], NOW)["forecast"]
    est = row["estimate"]
    assert row["remaining"] == 6 and est["days"] == 10
    assert est["per_week"] == 5.6  # 8 closes in 10 days
    assert est["earliest"] <= est["typical"]
    assert est["latest"] is None  # a quarter of the days closed nothing


def test_forecast_latest_exists_when_most_days_close_something():
    kids = [issue(f"k{n}", iso(1), parent="e") for n in range(10)]
    kids += [issue(f"c{n}", iso(1), "closed", closed=iso(d), parent="e") for n, d in enumerate(range(1, 16))]
    g = graph(issue("e", iso(1), type="epic"), *kids)
    est = insights(g, [], NOW)["forecast"][0]["estimate"]
    assert est["latest"] is not None and est["earliest"] <= est["typical"] <= est["latest"]


def test_forecast_without_recent_closes_says_so():
    g = graph(issue("e", iso(1, month=10), type="epic"), issue("k", iso(1, month=10), parent="e"))
    (row,) = insights(g, [], NOW)["forecast"]
    assert row["estimate"] is None and "nothing closed" in row["why"]


# -- helpers and the store -------------------------------------------------------------------------


@pytest.mark.parametrize(("h", "text"), [(0.25, "15 min"), (5, "5 h"), (72, "3 days"), (84, "3.5 days"),
                                         (24 * 70, "10 weeks")])
def test_span(h, text):
    assert span(h) == text


def test_percentile_nearest_rank():
    assert percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.9) == 9
    assert percentile([0, 0, 1, 3], 0.25) == 0


def test_store_returns_only_status_events_oldest_first(tmp_path):
    store = Store(tmp_path / "s.db")
    store.add_events("p", [
        Event(iso(5), "closed", "a", "status", "open", "closed"),
        Event(iso(2), "status", "a", "status", "open", "deferred"),
        Event(iso(3), "note", "a", "notes", None, "hi"),
        Event(iso(4), "became_blocked", "b"),
    ])
    store.add_events("q", [Event(iso(1), "closed", "z", "status", "open", "closed")])
    rows = store.status_events("p")
    assert [r["kind"] for r in rows] == ["status", "became_blocked", "closed"]


@pytest.mark.parametrize(("value", "top"), [(0, 4), (3, 4), (5, 8), (9, 12), (13, 16), (37, 40), (101, 120),
                                            (231, 240), (480, 500), (1999, 2000)])
def test_axis_tops_fill_the_chart_with_round_ticks(value, top):
    from minuit.charts import _ticks, nice_max
    assert nice_max(value) == top
    assert all(t == top * k / 4 for k, t in enumerate(_ticks(top)))  # four equal whole steps


def test_a_custom_done_status_ends_a_blocked_spell_even_in_older_history():
    g = graph(issue("a", iso(1), "wontfix"), issue("b", iso(1), "wontfix"))
    events = [
        ev("became_blocked", "a", 2, 0), ev("status", "a", 3, 0, old="blocked", new="wontfix"),  # as stored before
        ev("reopened", "b", 4, old="closed", new="wontfix"),  # one done status to another
    ]
    data = insights(g, events, NOW)
    assert data["blocked"]["spells"] == 1 and data["blocked"]["total"] == "24 h"
    assert data["reopens"]["reopened"] == 0
