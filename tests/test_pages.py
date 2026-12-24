"""Pages and issue JSON, rendered from the synthetic fixture without running bd."""

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from minuit import create_app
from minuit.bd import BdError, RawSnapshot
from minuit.events import Event
from minuit.monitor import ProjectMonitor
from minuit.registry import Config, Project

FIXTURE = Path(__file__).parent / "fixtures" / "synthetic-graph"
ROLES = json.loads((FIXTURE / "meta.json").read_text(encoding="utf-8"))["roles"]


class ShowRunner:
    def __init__(self):
        self.shown: list[str] = []

    def show(self, issue_id):
        self.shown.append(issue_id)
        return [{"id": issue_id, "raw": True}]

    commented: list[str]
    comments_fail = False

    def comments(self, issue_id):
        self.commented = getattr(self, "commented", []) + [issue_id]
        if self.comments_fail:
            raise BdError("bd comments failed (exit 1): boom")
        return [
            {"id": "c2", "issue_id": issue_id, "author": "general-purpose-ab12cd", "text": "tests passing",
             "created_at": "2026-12-11T02:00:00Z"},
            {"id": "c1", "issue_id": issue_id, "author": "general-purpose-ab12cd",
             "text": "approach chosen <img src=x onerror=alert(3)>", "created_at": "2026-12-11T01:00:00Z"},
        ]


def snapshot(extra_issue=None) -> RawSnapshot:
    read = lambda f: json.loads((FIXTURE / f).read_text(encoding="utf-8"))
    issues = read("issues.json") + ([extra_issue] if extra_issue else [])
    return RawSnapshot(issues=issues, ready=read("ready.json"), blocked=read("blocked.json"), bd_version="1.2.2")


@pytest.fixture
def client(tmp_path):
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        project = Project(name="Syn", path=tmp_path, project_id="pid", gate_label="gate", lane_prefixes=("ga",))
        runner = ShowRunner()
        m = ProjectMonitor(project, app.state.store, runner)
        m._adopt(snapshot({"id": "syn-xss", "status": "open", "title": "<script>alert(1)</script>",
                           "notes": "<img src=x onerror=alert(2)>", "comment_count": 2}))
        app.state.monitors = {"syn": m}
        app.state.store.add_events("syn", [
            Event("2026-12-11T01:00:00Z", "closed", ROLES["A2"], "status", "open", "closed",
                  actor="agent-1", reason="Finished A2", source="interactions", source_id="int-1"),
            Event("2026-12-11T01:05:00Z", "note", ROLES["Bsub1"], "notes", new="checkpoint"),
        ])
        c.runner = runner
        yield c


def test_project_page_shows_attention_gates_epics_and_its_changes(client):
    page = client.get("/p/syn").text
    assert "In progress but blocked" in page and ROLES["B2-in-progress"] in page
    assert "Gates" in page and "1 of 2 prerequisites closed" in page
    assert "Epics" in page and "1 of 2 closed" in page
    assert "Finished A2" in page and "agent-1" in page
    assert client.get("/p/nope").status_code == 404


def test_overview_lists_projects_as_rows(client):
    page = client.get("/").text
    assert '/p/syn"' in page and "need attention" in page
    assert "done" in page and "Open work" in page and "Closed in the last 14 days" in page
    assert "1 of 2 prerequisites closed" not in page  # details live on the project page
    assert "Finished A2" in page  # recent changes across projects


def test_partial_returns_only_the_fragment(client):
    full, part = client.get("/").text, client.get("/?partial=1").text
    assert "<html" in full and "<html" not in part and 'id="project-list"' in part
    assert client.get("/?q=zzz&partial=1").text.count("No project matches") == 1


def test_board_page(client):
    page = client.get("/p/syn/board").text
    for title in ("Ready", "In progress", "Blocked", "Deferred", "Closed (recent)"):
        assert title in page
    assert "Lanes: gate" in page


def test_issue_page_explains_blocking_and_history(client):
    page = client.get(f"/p/syn/issues/{ROLES['Bsub1']}").text
    assert "Must close first" in page and ROLES["epic-A"] in page
    assert "checkpoint" in page
    b2 = client.get(f"/p/syn/issues/{ROLES['B2-in-progress']}").text
    assert "In progress but blocked." in b2


def test_agent_text_is_escaped(client):
    page = client.get("/p/syn/issues/syn-xss").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page
    assert "<img src=x" not in page


def test_feed_filters_in_url(client):
    assert "Finished A2" in client.get("/feed?project=syn").text
    assert "Finished A2" not in client.get("/feed?actor=someone-else").text
    page = client.get(f"/feed?epic={ROLES['epic-B']}").text
    assert "checkpoint" in page and "Finished A2" not in page


def test_feed_filters_by_status_now(client):
    issues = client.app.state.monitors["syn"].graph.issues
    a2, bsub1 = issues[ROLES["A2"]].status, issues[ROLES["Bsub1"]].status
    assert a2 != bsub1  # the fixture gives the two events' issues different statuses
    page = client.get(f"/feed?status={a2}").text
    assert "Finished A2" in page and "checkpoint" not in page
    page = client.get(f"/feed?status={bsub1}").text
    assert "checkpoint" in page and "Finished A2" not in page
    form = client.get("/feed").text
    assert '<select name="status">' in form and f'value="{a2}"' in form


def test_issue_json_and_raw_on_demand(client):
    detail = client.get(f"/api/projects/syn/issues/{ROLES['target']}").json()
    assert len(detail["waits_on"]) == 4
    assert client.runner.shown == []  # nothing fetched until asked
    raw = client.get(f"/api/projects/syn/issues/{ROLES['target']}/raw").json()
    assert raw == [{"id": ROLES["target"], "raw": True}]


@pytest.mark.parametrize("bad", ["--help", "not-an-issue"])
def test_raw_refuses_ids_bd_did_not_report(client, bad):
    assert client.get(f"/api/projects/syn/issues/{bad}/raw").status_code == 404
    assert bad not in client.runner.shown


def test_unknown_project_and_issue_are_404(client):
    assert client.get("/p/nope/board").status_code == 404
    assert client.get("/p/syn/issues/nope").status_code == 404


def test_explorer_page_lists_chain_and_markers(client):
    page = client.get(f"/p/syn/explore/{ROLES['Bsub1']}").text
    for role in ("epic-B-sub", "epic-B", "epic-A"):
        assert ROLES[role] in page
    assert "via parent epic" in page and "Critical path (4 open issues)" in page
    x2 = client.get(f"/p/syn/explore/{ROLES['X2']}").text
    assert "becomes ready" in x2 and "1 of 3 remaining" in x2
    # The issue page links here.
    assert f"/p/syn/explore/{ROLES['target']}" in client.get(f"/p/syn/issues/{ROLES['target']}").text


def test_explorer_toggles_live_in_the_url(client):
    page = client.get(f"/p/syn/explore/{ROLES['target']}").text
    assert ROLES["X1"] not in page  # closed prerequisite hidden by default
    page = client.get(f"/p/syn/explore/{ROLES['target']}?closed=1").text
    assert ROLES["X1"] in page and "Hide closed prerequisites" in page
    assert f"/p/syn/explore/{ROLES['X2']}?closed=1" in page  # re-centring keeps the toggle
    epic_a = client.get(f"/p/syn/explore/{ROLES['epic-A']}").text
    assert "+5 more wait through it" in epic_a and ROLES["Bsub1"] not in epic_a
    assert ROLES["Bsub1"] in client.get(f"/p/syn/explore/{ROLES['epic-A']}?expand=1").text
    assert "<html" not in client.get(f"/p/syn/explore/{ROLES['target']}?partial=1").text


def test_graph_json(client):
    data = client.get(f"/api/projects/syn/graph/{ROLES['Bsub1']}").json()
    assert data["critical_path"] == [ROLES["epic-A"], ROLES["epic-B"], ROLES["epic-B-sub"], ROLES["Bsub1"]]
    assert {n["id"] for n in data["nodes"]} == {ROLES[r] for r in ("Bsub1", "epic-B-sub", "epic-B", "epic-A")}
    assert client.get("/api/projects/syn/graph/nope").status_code == 404
    assert client.get("/p/syn/explore/nope").status_code == 404


def test_search_page_from_url(client):
    url = "/search?q=onerror&project=syn"
    first, again = client.get(url).text, client.get(url).text
    assert "syn-xss" in first and "in notes" in first
    assert "<img src=x" not in first  # snippet escaped
    assert first == again  # the URL alone reproduces the view
    page = client.get(f"/search?state=blocked&epic={ROLES['epic-B']}").text
    assert ROLES["Bsub1"] in page and ROLES["target"] not in page
    assert "Type a word or choose a filter" in client.get("/search").text


def test_htmx_requests_get_the_fragment(client):
    response = client.get("/search?q=onerror", headers={"HX-Request": "true"})
    assert "<html" not in response.text and "syn-xss" in response.text
    assert response.headers["vary"] == "HX-Request"
    assert "<html" not in client.get("/feed", headers={"HX-Request": "true"}).text


def test_pages_link_the_built_assets(client):
    page = client.get("/").text
    for asset in ("/static/app.css", "/static/vendor/htmx.min.js", "/static/live.js"):
        assert asset in page
        assert client.get(asset).status_code == 200
    explore = client.get(f"/p/syn/explore/{ROLES['target']}").text
    assert "/static/graph.js" in explore and "vendor/cytoscape.min.js" in explore
    assert client.get("/static/vendor/cytoscape.min.js").status_code == 200


def test_no_layers_means_no_gate_or_lane_ui(tmp_path):
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        m = ProjectMonitor(Project(name="Plain", path=tmp_path, project_id="pid"), app.state.store, ShowRunner())
        m._adopt(snapshot())
        app.state.monitors = {"plain": m}
        assert "Gates" not in c.get("/").text
        assert "Lanes:" not in c.get("/p/plain/board").text


def test_pwa_files_when_turned_on(tmp_path):
    app = create_app(Config(data_dir=tmp_path, pwa=True))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sw = client.get("/sw.js")
        assert sw.status_code == 200 and sw.headers["content-type"].startswith("text/javascript")
        assert sw.headers["cache-control"] == "no-cache" and "x-minuit" in sw.text
        manifest = client.get("/manifest.webmanifest")
        assert manifest.headers["content-type"].startswith("application/manifest+json")
        data = manifest.json()
        assert data["start_url"] == "/" and data["display"] == "standalone"
        for icon in data["icons"]:
            assert client.get(icon["src"]).status_code == 200
        assert any(i.get("purpose") == "maskable" for i in data["icons"])
        page = client.get("/").text
        assert 'rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials"' in page
        assert 'data-pwa="1"' in page and "apple-touch-icon" in page
        assert 'id="offline" hidden' in page


def test_pwa_is_off_by_default_and_retires_old_installs(client):
    page = client.get("/").text
    assert 'data-pwa="0"' in page
    assert 'rel="manifest"' not in page and "apple-touch-icon" not in page
    assert client.get("/manifest.webmanifest").status_code == 404
    sw = client.get("/sw.js")  # a device that installed Minuit earlier still asks for this
    assert sw.status_code == 200 and sw.headers["cache-control"] == "no-cache"
    assert "unregister()" in sw.text and "caches.delete" in sw.text and "x-minuit" not in sw.text
    assert 'id="offline" hidden' in page  # the open page still says when the PC is unreachable


def test_turning_the_pwa_on_applies_without_a_restart(client):
    client.app.state.config = replace(client.app.state.config, pwa=True)  # as the config watcher does
    assert 'data-pwa="1"' in client.get("/").text
    assert client.get("/manifest.webmanifest").status_code == 200


def test_issue_page_shows_comments_fetched_once_per_count(client):
    page = client.get("/p/syn/issues/syn-xss").text
    assert "Comments" in page and "general-purpose-ab12cd" in page
    assert page.index("approach chosen") < page.index("tests passing")  # oldest first
    assert "<img src=x onerror=alert(3)>" not in page and "&lt;img src=x onerror=alert(3)&gt;" in page
    assert "2 comments" in page
    client.get("/p/syn/issues/syn-xss?partial=1")
    assert client.runner.commented == ["syn-xss"]  # cached while the count is unchanged
    client.get(f"/p/syn/issues/{ROLES['A2']}")
    assert client.runner.commented == ["syn-xss"]  # no comments, no bd call


def test_times_read_like_times_and_not_like_data(client):
    m = client.app.state.monitors["syn"]
    m.status.error, m.status.error_at = "bd timed out", datetime.now(UTC)
    m.snapshot.issues.append({"id": "syn-odd", "title": "Odd", "status": "open", "created_at": "<b>soon</b>",
                              "updated_at": datetime.now(UTC).isoformat()})
    m._adopt(m.snapshot)
    m.status.error = "bd timed out"
    for url in ("/", "/p/syn", "/p/syn/issues/syn-xss", "/p/syn/issues/syn-odd", f"/p/syn/issues/{ROLES['A2']}"):
        text = re.sub(r"<[^>]+>", "", client.get(url).text)  # what is read, not the datetime attributes
        assert not re.search(r"\d{4}-\d\d-\d\dT", text), url
    odd = client.get("/p/syn/issues/syn-odd").text
    assert "Created &lt;b&gt;soon&lt;/b&gt;" in odd  # an unreadable time is shown as it is, escaped
    assert re.search(r'Updated <time [^>]*title="[^"]+" data-rel>just now</time>', odd)
    # In a warning the time is a clock time: live.js announces a warning whose words changed.
    warning = re.search(r'<p class="alert[^>]*>.*?</p>', client.get("/p/syn").text, re.DOTALL)
    assert "<time" in warning[0] and "data-rel" not in warning[0]


def test_issue_page_says_when_bd_cannot_give_comments(client):
    client.runner.comments_fail = True
    page = client.get("/p/syn/issues/syn-xss").text
    assert "bd could not give this issue's 2 comments just now." in page


def test_static_urls_carry_a_version_and_only_versioned_ones_are_cached(client):
    import re
    page = client.get("/").text
    css = re.search(r'href="([^"]*/static/app\.css\?v=([0-9a-f]{12}))"', page)
    assert css, "the stylesheet link has no ?v=<hash>"
    assert re.search(r'src="[^"]*/static/live\.js\?v=[0-9a-f]{12}"', page)
    versioned = client.get(css.group(1))
    assert versioned.status_code == 200 and "immutable" in versioned.headers["cache-control"]
    plain = client.get("/static/app.css")
    assert plain.headers["cache-control"] == "no-cache"


def test_overview_sections_by_group_with_a_group_filter(tmp_path):
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        monitors = {}
        for name, group, mode in [("API", "Platform", "server"), ("Web", "Product", "embedded"), ("Notes", None, "embedded")]:
            project = Project(name=name, path=tmp_path / name, project_id=name, group=group, mode=mode,
                              server="db.example:3306/api" if mode == "server" else None,
                              remote="git+https://example.com/org/web.git" if name == "Web" else None)
            m = ProjectMonitor(project, app.state.store, ShowRunner())
            m._adopt(snapshot())
            monitors[project.slug] = m
        app.state.monitors = monitors
        page = c.get("/").text
        assert '<select name="group">' in page and '<option value="Platform">' in page
        assert page.index('data-group="Platform"') < page.index('data-group="Product"') < page.index('data-group="Other projects"')
        assert 'title="Shared Dolt server db.example:3306/api">shared server</span>' in page
        assert "title=\"Minuit's copy, pulled from git+https://example.com/org/web.git\">team mirror</span>" in page
        only = c.get("/?group=Product&partial=1").text
        assert 'data-group="Product"' in only and 'data-project="api"' not in only and 'data-project="web"' in only


def test_page_grids_let_their_columns_shrink_to_a_phone(client):
    # A bare `grid` sizes its implicit column to the longest unbreakable line, so one
    # long truncated title stretched every overview card past a phone's edge.
    # grid-cols-1 is minmax(0, 1fr): the column follows the screen instead.
    import re
    from pathlib import Path
    templates = Path(__file__).parent.parent / "src" / "minuit" / "templates"
    for page in templates.glob("*.html"):
        for classes in re.findall(r'class="([^"]*)"', page.read_text(encoding="utf-8")):
            names = classes.split()
            if "grid" in names:
                assert "grid-cols-1" in names, f"{page.name}: grid without grid-cols-1: {classes}"
    assert "min-width:0" in client.get("/static/app.css").text.replace(" ", "")


def test_feed_reads_as_sentences_with_titles_and_escapes_agent_text(client):
    from markupsafe import escape
    page = client.get("/feed").text
    assert "Closed" in page and "Finished A2" in page and "agent-1" in page
    title = client.app.state.monitors["syn"].graph.issues[ROLES["A2"]].title
    assert title and str(escape(title)) in page  # the block names the issue in words
    assert "Today" in page or "Yesterday" in page or " Dec" in page  # day headings
    # Agent-written notes are escaped in the new layout too.
    client.app.state.store.add_events("syn", [
        Event("2026-12-11T02:00:00Z", "note", "syn-xss", "notes", new="<img src=x onerror=alert(4)>"),
    ])
    page = client.get("/feed").text
    assert "<img src=x onerror=alert(4)>" not in page and "&lt;img src=x onerror=alert(4)&gt;" in page
    assert "<script>alert(1)</script>" not in page  # the issue title
    history = client.get("/p/syn/issues/syn-xss").text
    assert "&lt;img src=x onerror=alert(4)&gt;" in history and 'class="ev-title"' not in history


def test_busy_blocks_fold_earlier_changes_and_details_are_clamped(client):
    client.app.state.store.add_events("syn", [
        Event(f"2026-12-11T03:0{i}:00Z", "note", "syn-xss", "notes", new=f"step {i}") for i in range(5)
    ])
    page = client.get("/feed").text
    assert "2 earlier changes" in page and page.count('class="ev-detail"') >= 5
    assert 'class="ev-actions ev-earlier"' in page and 'data-key="syn:syn-xss:' in page
    css = client.get("/static/app.css").text
    assert ".ev-detail" in css and "-webkit-line-clamp:2" in css.replace(" ", "")


def test_api_status_gives_a_status_lines_numbers(client):
    (item,) = client.get("/api/status").json()
    m = client.app.state.monitors["syn"]
    counts = m.counts()
    assert item["slug"] == "syn" and item["project_id"] == "pid" and item["url"] == "/p/syn"
    assert (item["in_progress"], item["ready"], item["blocked"]) == (
        counts.get("in_progress", 0), counts["ready"], counts["blocked"])
    assert item["blocked_in_progress"] == len(m.graph.in_progress_but_blocked()) >= 1  # B2-in-progress
    assert isinstance(item["quiet"], int)
    milestone = item["milestone"]
    assert milestone["total"] >= 1 and 0 <= milestone["closed"] <= milestone["total"]
    assert m.graph.issues[milestone["id"]].issue_type == "epic" and not m.graph.issues[milestone["id"]].is_closed



# -- Insights page (minuit-2g1.2) ---------------------------------------------------------


def test_insights_page_renders_with_charts_and_escapes_titles(client):
    r = client.get("/p/syn/insights")
    assert r.status_code == 200
    body = r.text
    assert "insights" in body and "<svg" in body and "Table of days" in body  # a young project: days
    assert "<script>alert(1)</script>" not in body
    assert '/p/syn/insights">Insights</a>' in client.get("/p/syn").text  # url_for gives absolute urls


@pytest.mark.parametrize("rng", ["4w", "3m", "all", "bogus"])
def test_insights_ranges_and_fragment(client, rng):
    r = client.get(f"/p/syn/insights?range={rng}&partial=1")
    assert r.status_code == 200 and "<html" not in r.text and "<svg" in r.text
    expected = rng if rng in ("4w", "3m") else "all"
    label = {"4w": "4 weeks", "3m": "3 months", "all": "All"}[expected]
    assert f'<strong aria-current="true">{label}</strong>' in r.text


def test_insights_unknown_project_is_404(client):
    assert client.get("/p/nope/insights").status_code == 404


@pytest.mark.parametrize("label", [None, "verified"])
def test_verified_closes_show_only_with_a_verified_label(tmp_path, label):
    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        project = Project(name="Syn", path=tmp_path, project_id="pid", verified_label=label)
        m = ProjectMonitor(project, app.state.store, ShowRunner())
        m._adopt(snapshot({"id": "syn-ok", "status": "closed", "title": "Checked work",
                           "labels": ["verified"], "closed_at": "2026-12-11T01:00:00Z"}))
        app.state.monitors = {"syn": m}
        assert m.graph.is_verified("syn-ok") is (label is not None)
        issue = c.get("/p/syn/issues/syn-ok").text
        board = c.get("/p/syn/board").text
        overview = c.get("/").text
        if label:
            assert "<strong>verified</strong>" in issue and 'class="pill st-verified"' in board
            assert "issues closed, 1 verified" in overview
        else:
            assert "st-verified" not in issue + board and "verified</strong>" not in issue
            assert "verified" not in overview.split("issues closed")[1][:30]


def test_an_open_issue_with_the_label_is_not_verified(tmp_path):
    from minuit.model import Graph
    g = Graph.from_bd([{"id": "a", "status": "open", "labels": ["verified"]},
                       {"id": "b", "status": "closed", "labels": ["verified"]}], [], [], verified_label="verified")
    assert not g.is_verified("a") and g.is_verified("b") and not g.is_verified("missing")


def test_pages_while_a_project_loads(client):
    """Minuit answers before bd does (minuit-3qk): what shows says so, and nothing is raw JSON."""
    m = client.app.state.monitors["syn"]
    assert m.status.loading
    card, page, board = (client.get(u).text for u in ("/", "/p/syn", "/p/syn/board"))
    assert "checking for changes</span>" in card and "data-loading" not in card
    assert "Checking for changes." in page and "Checking for changes." in board
    assert client.get("/healthz").json()["projects"]["syn"] == {"stale": False, "loading": True}
    m.status.loading = False
    assert "hecking for changes" not in client.get("/").text + client.get("/p/syn").text

    new = ProjectMonitor(Project(name="New", path=m.project.path, project_id="new"), m.store, ShowRunner())
    client.app.state.monitors["new"] = new
    assert "loading</span>" in client.get("/").text and "Loading for the first time" in client.get("/p/new").text
    for path in ("/p/new/board", "/p/new/insights", "/p/new/issues/x", "/p/new/explore/x"):
        r = client.get(path)
        assert r.status_code == 503 and "data-waits" in r.text and "Loading for the first time" in r.text
        assert r.headers["x-minuit"] == "1"
    part = client.get("/p/new/board?partial=1")
    assert part.status_code == 503 and "<html" not in part.text
    assert client.get("/api/projects/new/issues/x").json() == {"detail": "no data yet for 'new'; bd has not answered"}
    new._fail("bd list failed: <b>boom</b>")
    text = client.get("/p/new/board").text
    assert "can't read this project yet" in text and "&lt;b&gt;boom" in text and "No data yet." in text


def test_the_feed_says_when_it_looked_only_so_far_back(client, monkeypatch):
    import minuit.pages_across as across

    store = client.app.state.store
    store.add_events("syn", [Event(f"2026-12-12T00:00:{n:02}Z", "note", "syn-xss", actor="busy") for n in range(10)])
    monkeypatch.setattr(across, "FEED_SCAN", 5)
    limited = client.get("/feed?label=none-such").text
    assert "data-scan-limit" in limited and "newest 5 changes" in limited
    assert "data-scan-limit" not in client.get("/feed").text
    old = client.get("/feed?actor=agent-1").text  # beyond the scan, found by name
    assert "Finished A2" in old and "data-scan-limit" not in old
    monkeypatch.setattr(across, "FEED_LIMIT", 3)
    assert "Showing the newest 3." in client.get("/feed").text


def test_api_events_after_reads_on_from_the_last_one(client):
    ids = [e["id"] for e in client.get("/api/projects/syn/events").json()]
    assert ids == sorted(ids, reverse=True)
    first = client.get("/api/projects/syn/events?after=0&limit=1").json()
    rest = client.get(f"/api/projects/syn/events?after={first[-1]['id']}").json()
    assert [e["id"] for e in first + rest] == sorted(ids)


def test_issue_page_shows_every_text_and_date_bd_has(client):
    m = client.app.state.monitors["syn"]
    m._adopt(snapshot({"id": "syn-full", "status": "deferred", "title": "All of it", "description": "d",
                       "design": "Draw <b>boxes</b>", "acceptance_criteria": "<i>It</i> works", "notes": "n",
                       "due_at": "2027-02-01T00:00:00Z", "defer_until": "2027-01-15T00:00:00Z", "estimated_minutes": 90,
                       "external_ref": "javascript:alert(5)", "spec_id": "docs/spec.md"}))
    page = client.get("/p/syn/issues/syn-full").text
    for shown in ("<h3>Design</h3>", "Draw &lt;b&gt;boxes&lt;/b&gt;", "<h3>Acceptance criteria</h3>", "&lt;i&gt;It&lt;/i&gt; works",
                  "Due Mon 01 Feb 2027", "Deferred until Fri 15 Jan 2027", "Estimate 90 min",
                  "External reference javascript:alert(5)", "Specification docs/spec.md"):
        assert shown in page, shown
    assert 'href="javascript' not in page  # agent-written: shown, never a link
