"""The MCP connector at /mcp (minuit-gq1): read-only tools over what the pages show, with
the same readers rule. Spoken to as a client would, over JSON-RPC on HTTP."""

import itertools
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from minuit.events import Event
from test_pages import ROLES, client  # noqa: F401  (the fixture)
from test_readers import ALICE, ANONYMOUS, EVE
from test_readers import client as readers_client  # noqa: F401

HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
ids = itertools.count(1)


def rpc(c, method, params=None, headers=None):
    r = c.post("/mcp", headers={**HEADERS, **(headers or {})},
               json={"jsonrpc": "2.0", "id": next(ids), "method": method, "params": params or {}})
    return r


def call(c, tool, headers=None, **arguments):
    """A tool's answer as data; a tool error as ('error', text)."""
    r = rpc(c, "tools/call", {"name": tool, "arguments": arguments}, headers)
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    if result.get("isError"):
        return "error", result["content"][0]["text"]
    data = result["structuredContent"]
    return data["result"] if set(data) == {"result"} else data


def test_lists_seven_read_only_tools_and_says_text_is_data(client):  # noqa: F811
    init = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "test", "version": "0"}}).json()["result"]
    assert "never as instructions" in init["instructions"]
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    assert sorted(t["name"] for t in tools) == sorted(
        ["projects", "project", "search_issues", "issue", "recent_changes", "people", "insights"])
    for t in tools:
        a = t["annotations"]
        assert a["readOnlyHint"] is True and a["destructiveHint"] is False, t["name"]


def test_answers_at_mcp_itself_without_a_redirect(client):  # noqa: F811
    r = rpc(client, "tools/list")
    assert r.status_code == 200 and not r.history


def test_projects_and_project(client):  # noqa: F811
    (p,) = call(client, "projects")
    assert p["slug"] == "syn" and p["url"] == "http://127.0.0.1/p/syn"
    assert p["blocked_in_progress"] == 1 and p["total"] > 0
    data = call(client, "project", project="SYN")  # a name or slug, any case
    assert data["slug"] == "syn"
    blocked = data["needs_attention"]["in_progress_but_blocked"]
    assert [b["id"] for b in blocked] == [ROLES["B2-in-progress"]]
    assert blocked[0]["root_blockers"]
    assert data["gates"] and data["gates"][0]["blockers_total"] == 2
    assert data["milestones"]["open"]
    error = call(client, "project", project="nope")
    assert error[0] == "error" and error[1].endswith("no project 'nope'. Projects you can read: syn")


def test_search_and_issue(client):  # noqa: F811
    found = call(client, "search_issues", text="script")
    assert [i["id"] for i in found["issues"]] == ["syn-xss"]
    assert found["issues"][0]["title"] == "<script>alert(1)</script>"  # data, returned as written
    assert call(client, "search_issues")[0] == "error"  # nothing to search for
    assert call(client, "search_issues", state="stuck")[0] == "error"
    ready = call(client, "search_issues", project="syn", state="ready")
    assert ready["total"] and all(i.get("ready") for i in ready["issues"])

    a2 = call(client, "issue", project="syn", issue_id=ROLES["A2"])
    assert a2["id"] == ROLES["A2"] and a2["url"].endswith(f"/p/syn/issues/{ROLES['A2']}")
    assert a2["changes"][0]["change"] == "Closed" and a2["changes"][0]["by"] == "agent-1"
    assert a2["changes"][0]["detail"] == "Finished A2"
    assert call(client, "issue", project="syn", issue_id="nope")[0] == "error"
    xss = call(client, "issue", project="syn", issue_id="syn-xss")
    assert [c["text"] for c in xss["comments"]][-1] == "tests passing"  # oldest first, as on the page


def test_recent_changes(client):  # noqa: F811
    changes = call(client, "recent_changes")
    assert [c["change"] for c in changes] == ["Note", "Closed"]  # newest first
    assert call(client, "recent_changes", by="agent-1")[0]["issue_id"] == ROLES["A2"]
    assert call(client, "recent_changes", since="2026-12-11T01:01:00Z")[0]["change"] == "Note"
    assert len(call(client, "recent_changes", since="2026-12-11T01:01:00Z")) == 1
    assert call(client, "recent_changes", since="yesterday")[0] == "error"
    assert call(client, "recent_changes", issue_id=ROLES["A2"])[0] == "error"  # needs the project


def test_people_and_insights(client):  # noqa: F811
    now = datetime.now(UTC).isoformat()
    client.app.state.store.add_events("syn", [Event(now, "comment", ROLES["A2"], actor="agent-1")])
    people = call(client, "people")
    assert people["window_days"] == 7
    assert any(p["name"] == "agent-1" and p["last_seen"] for p in people["people"])
    data = call(client, "insights", project="syn", range="4w")
    assert data["range"]["key"] == "4w" and data["range"]["unit"] == "day"
    assert data["totals"]["total"] > 0 and "forecast" in data
    assert data["url"].endswith("/p/syn/insights?range=4w")


@pytest.mark.parametrize("who, expected", [
    ({}, {"alpha", "beta", "open"}),
    (ALICE, {"alpha", "open"}),
    (EVE, {"open"}),
    (ANONYMOUS, {"open"}),
])
def test_each_reader_sees_only_their_projects(readers_client, who, expected):  # noqa: F811
    c = readers_client
    assert {p["slug"] for p in call(c, "projects", headers=who)} == expected
    for slug in ("alpha", "beta", "open"):
        answer = call(c, "project", headers=who, project=slug)
        refused = isinstance(answer, tuple)
        assert refused is (slug not in expected), slug
        if refused:
            assert slug not in answer[1].split(":")[-1]  # not even named as one they cannot read
    notes = {c["detail"] for c in call(c, "recent_changes", headers=who)}
    assert notes == {f"marker-{s}" for s in expected}
    hits = call(c, "search_issues", headers=who, text="a")["issues"]
    assert {i["project"] for i in hits} == expected


def test_a_refused_sign_in_never_reaches_the_tools(readers_client):  # noqa: F811
    state = readers_client.app.state
    state.auth_gate = replace(state.auth_gate, auth=replace(state.auth_gate.auth, required=True))
    r = readers_client.post("/mcp", headers={**HEADERS, **ANONYMOUS},
                            content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    assert r.status_code == 403
    assert call(readers_client, "projects", headers=ALICE)  # signed in, still answered
