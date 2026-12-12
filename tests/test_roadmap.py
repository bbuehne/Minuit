"""The roadmap record (docs/design.md, Roadmap record): read, merged with the epics,
shown on the card and the project page. Minuit only reads it; its text is untrusted."""

import os

from fastapi.testclient import TestClient

from minuit import create_app, roadmap, views
from minuit.bd import RawSnapshot
from minuit.model import Graph
from minuit.monitor import ProjectMonitor
from minuit.registry import Config, Project

RECORD = """
project = "App"
updated = 2026-12-10

[[milestone]]
title = "Insights dashboard"
status = "done"
known = "stated"
epic = "app-1"
source = "docs/plan.md"

[[milestone]]
title = "Team mirrors"
status = "active"
known = "stated"
epic = "app-2"
source = "told me on 2026-12-09"
note = "pull from GitHub"
target = 2027-01-15

[[milestone]]
title = "Mobile app"
status = "planned"
known = "stated"
source = "docs/plan.md"

[[milestone]]
title = "Search speed-ups"
status = "planned"
known = "inferred"
reason = "six issues about slow search in December"
"""

ISSUES = [
    {"id": "app-1", "title": "Insights", "issue_type": "epic", "status": "open"},
    {"id": "app-1.1", "title": "Charts", "status": "closed", "parent": "app-1"},
    {"id": "app-1.2", "title": "Forecast", "status": "open", "parent": "app-1"},
    {"id": "app-2", "title": "Mirrors", "issue_type": "epic", "status": "closed"},
    {"id": "app-3", "title": "Unrecorded epic", "issue_type": "epic", "status": "open"},
]


def graph() -> Graph:
    return Graph.from_bd(ISSUES, [], [])


def test_parse_reads_milestones_in_order():
    r = roadmap.parse(RECORD)
    assert r.error is None and r.updated == "2026-12-10" and not r.problems
    assert [m.title for m in r.milestones] == ["Insights dashboard", "Team mirrors", "Mobile app", "Search speed-ups"]
    second = r.milestones[1]
    assert (second.status, second.known, second.epic, second.target, second.note) == (
        "active", "stated", "app-2", "2027-01-15", "pull from GitHub")
    assert r.milestones[3].reason == "six issues about slow search in December"


def test_bad_entries_are_left_out_with_a_reason():
    r = roadmap.parse('[[milestone]]\ntitle = "A"\nstatus = "someday"\nknown = "stated"\n'
                      '[[milestone]]\nstatus = "done"\nknown = "stated"\n'
                      '[[milestone]]\ntitle = "C"\nstatus = "done"\nknown = "guessed"\n'
                      '[[milestone]]\ntitle = "D"\nstatus = "DONE"\nknown = "Stated"\n')
    assert [m.title for m in r.milestones] == ["D"]
    assert len(r.problems) == 3 and "planned, active or done" in r.problems[0]
    assert roadmap.parse("not = [toml").error.startswith("not valid TOML")
    assert roadmap.parse('milestone = "x"').error == "use [[milestone]] tables for milestones"


def test_long_text_is_clipped():
    r = roadmap.parse(f'[[milestone]]\ntitle = "{"t" * 900}"\nstatus = "planned"\nknown = "stated"\nnote = "{"n" * 900}"\n')
    m = r.milestones[0]
    assert len(m.title) == roadmap.TITLE_LIMIT and m.title.endswith("…") and len(m.note) == roadmap.TEXT_LIMIT


def test_the_record_is_named_by_project_id(tmp_path):
    assert roadmap.roadmap_path(tmp_path, "pid-1") == tmp_path / "pid-1.toml"
    assert roadmap.roadmap_path(tmp_path, "") is None
    assert roadmap.roadmap_path(tmp_path, "../x") is None
    assert roadmap.load(tmp_path / "none.toml") is None  # no record: the card shows epics only


def test_view_shows_real_progress_and_disagreements():
    g = graph()
    v = roadmap.view(roadmap.parse(RECORD), g, views.epics(g, include_closed=True))
    insights, mirrors, mobile, search = v["rows"]
    assert (insights["epic"]["children_closed"], insights["epic"]["children_total"]) == (1, 2)
    assert insights["warnings"] == ["The roadmap says done; in beads 1 of 2 still open."]  # beads is not overridden
    assert mirrors["warnings"] == ["The roadmap says active; in beads the epic is closed."]
    assert mobile["epic"] is None and mobile["warnings"] == []
    assert search["m"].known == "inferred"
    assert [e["id"] for e in v["others"]] == ["app-3"]  # open epics the record doesn't name follow


def test_a_linked_id_that_is_not_an_epic_is_flagged():
    g = graph()
    r = roadmap.parse('[[milestone]]\ntitle = "X"\nstatus = "active"\nknown = "stated"\nepic = "app-1.1"\n'
                      '[[milestone]]\ntitle = "Y"\nstatus = "active"\nknown = "stated"\nepic = "nope-9"\n'
                      '[[milestone]]\ntitle = "Z"\nstatus = "planned"\nknown = "inferred"\nreason = "r"\n'
                      'evidence_gone = "the issues were closed as duplicates"\n')
    rows = roadmap.view(r, g, views.epics(g, include_closed=True))["rows"]
    assert rows[0]["warnings"] == ["app-1.1 isn't an epic"]
    assert rows[1]["warnings"] == ["nope-9 isn't an epic in beads"]
    assert "evidence for this inferred milestone is gone" in rows[2]["warnings"][0]


def test_the_monitor_rereads_the_record_only_when_it_changes(tmp_path):
    folder = tmp_path / "roadmaps"
    folder.mkdir()
    m = ProjectMonitor(Project(name="App", path=tmp_path, project_id="pid"), None, None, roadmap_dir=folder)
    assert m.roadmap() is None
    path = folder / "pid.toml"
    path.write_text(RECORD, encoding="utf-8")
    first = m.roadmap()
    assert len(first.milestones) == 4 and m.roadmap() is first  # cached
    path.write_text(RECORD + '\n[[milestone]]\ntitle = "More"\nstatus = "planned"\nknown = "stated"\n', encoding="utf-8")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
    assert len(m.roadmap().milestones) == 5
    path.unlink()
    assert m.roadmap() is None


class NoBd:
    def snapshot(self):
        raise AssertionError("not called")


def test_card_and_project_page_show_the_roadmap_escaped(tmp_path):
    app = create_app(Config(data_dir=tmp_path))
    folder = tmp_path / "roadmaps"
    folder.mkdir()
    (folder / "pid.toml").write_text(RECORD.replace("Mobile app", "Mobile <script>alert(1)</script>"), encoding="utf-8")
    with TestClient(app, base_url="http://127.0.0.1") as c:
        m = ProjectMonitor(Project(name="App", path=tmp_path, project_id="pid"), app.state.store, NoBd(),
                           roadmap_dir=folder)
        m._adopt(RawSnapshot(issues=ISSUES, ready=[], blocked=[], bd_version="1.2.2"))
        app.state.monitors = {"app": m}
        overview = c.get("/").text
        page = c.get("/p/app").text
    for html in (overview, page):
        assert "Roadmap" in html and "Insights dashboard" in html
        assert "not in beads yet" in html and ">inferred<" in html
        assert "Inferred: six issues about slow search in December" in html
        assert "The roadmap says done; in beads 1 of 2 still open." in html
        assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html
    assert "Epics not in the roadmap" in overview and "Unrecorded epic" in overview
    assert "Source: docs/plan.md" in page and "pull from GitHub" in page and "Target 2027-01-15" in page


def test_without_a_record_the_card_shows_epics_as_before(tmp_path):
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        m = ProjectMonitor(Project(name="App", path=tmp_path, project_id="pid"), app.state.store, NoBd(),
                           roadmap_dir=tmp_path / "roadmaps")
        m._adopt(RawSnapshot(issues=ISSUES, ready=[], blocked=[], bd_version="1.2.2"))
        app.state.monitors = {"app": m}
        overview = c.get("/").text
    assert "Roadmap" not in overview and "Milestones · 1 of 3 done" in overview


def test_the_connector_reports_the_roadmap(tmp_path):
    from test_connector import call
    app = create_app(Config(data_dir=tmp_path))
    folder = tmp_path / "roadmaps"
    folder.mkdir()
    (folder / "pid.toml").write_text(RECORD, encoding="utf-8")
    with TestClient(app, base_url="http://127.0.0.1") as c:
        m = ProjectMonitor(Project(name="App", path=tmp_path, project_id="pid"), app.state.store, NoBd(),
                           roadmap_dir=folder)
        m._adopt(RawSnapshot(issues=ISSUES, ready=[], blocked=[], bd_version="1.2.2"))
        app.state.monitors = {"app": m}
        r = call(c, "project", project="app")["roadmap"]
    assert r["updated"] == "2026-12-10" and r["epics_not_in_roadmap"] == ["app-3"]
    first, _, mobile, search = r["milestones"]
    assert first["epic_progress"] == {"closed": 1, "total": 2, "epic_closed": False}
    assert first["warnings"] == ["The roadmap says done; in beads 1 of 2 still open."]
    assert "epic" not in mobile and search["known"] == "inferred" and search["reason"].startswith("six issues")
