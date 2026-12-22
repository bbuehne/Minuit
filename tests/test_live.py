"""Milestone 2 acceptance: a bd change reaches a live client within 5 seconds,
and a bd failure shows as stale without crashing the server.

A real server runs on a free port and the stream is read over real HTTP.
"""

import http.client
import json
import queue
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from minuit import create_app
from minuit.bd import BdError, resolve_bd
from minuit.registry import Config, Project


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StreamReader:
    """Reads /api/stream in a thread and queues each SSE message as (event, data)."""

    def __init__(self, url: str, headers: dict | None = None):
        self.messages: queue.Queue = queue.Queue()
        self.raw: list[str] = []
        parts = urllib.parse.urlsplit(url)
        self._conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=60)
        self._conn.request("GET", parts.path, headers=headers or {})
        self._response = self._conn.getresponse()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        event, data = "message", []
        try:
            for raw in self._response:
                line = raw.decode("utf-8").rstrip("\r\n")
                self.raw.append(line)
                if line == "":
                    if data:
                        self.messages.put((event, json.loads("\n".join(data))))
                    event, data = "message", []
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
        except Exception:  # noqa: S110  # the stream ends however the server closes it
            pass

    def wait_for(self, predicate, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("expected message did not arrive in time")
            try:
                event, data = self.messages.get(timeout=remaining)
            except queue.Empty:
                continue
            if predicate(event, data):
                return event, data

    def close(self):
        # Shut the socket down so the reading thread returns at once; closing the
        # response object would wait for the next byte (up to the 15 s ping).
        try:
            self._conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._thread.join(timeout=5)
        self._conn.close()


@pytest.fixture
def beads_repo(tmp_path):
    try:
        bd = resolve_bd()
    except BdError:
        pytest.skip("bd is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run([str(bd), "init", "--non-interactive", "--prefix", "live"], cwd=repo, check=True,
                   capture_output=True)
    out = subprocess.run([str(bd), "create", "Live task", "-t", "task", "--json"], cwd=repo, check=True,
                         capture_output=True, encoding="utf-8")
    meta = json.loads((repo / ".beads" / "metadata.json").read_text(encoding="utf-8"))
    return repo, bd, json.loads(out.stdout)["id"], meta["project_id"]


@pytest.fixture
def server(tmp_path, beads_repo):
    repo, bd, issue_id, project_id = beads_repo
    config = Config(projects=(Project(name="Live", path=repo, project_id=project_id),), data_dir=tmp_path / "home")
    app = create_app(config)
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not srv.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.05)
    while app.state.monitors["live"].status.loading:  # Minuit answers before bd does
        assert time.monotonic() < deadline, "the project did not load"
        time.sleep(0.05)
    yield app, f"http://127.0.0.1:{port}", repo, bd, issue_id
    srv.should_exit = True
    thread.join(timeout=10)


@pytest.mark.integration
def test_bd_change_reaches_live_client_within_5_seconds(server):
    _, base, repo, bd, issue_id = server
    reader = StreamReader(f"{base}/api/stream")
    try:
        reader.wait_for(lambda e, d: e == "status" and d["project"] == "live", timeout=5)
        started = time.monotonic()
        subprocess.run([str(bd), "update", issue_id, "--status", "in_progress"], cwd=repo, check=True,
                       capture_output=True)
        written = time.monotonic() - started
        # The 5 s includes bd's own write: it is the user's wait from changing an issue to seeing it.
        try:
            reader.wait_for(
                lambda e, d: e == "events" and any(x["issue_id"] == issue_id and x["new"] == "in_progress"
                                                   for x in d["events"]),
                timeout=max(0.0, 5 - written),
            )
        except AssertionError:
            raise AssertionError(f"the change did not reach the live client within 5 s "
                                 f"(bd's write alone took {written:.2f}s)") from None
        elapsed = time.monotonic() - started
        print(f"bd write ({written:.2f}s) reached the live client in {elapsed:.2f}s")
        assert elapsed < 5
        # The overview fragment the browser re-renders shows the new state.
        page = urllib.request.urlopen(f"{base}/?partial=1").read().decode("utf-8")
        assert "1 in progress" in page
    finally:
        reader.close()


@pytest.mark.integration
def test_bd_failure_shows_stale_and_server_keeps_running(server):
    app, base, repo, bd, issue_id = server
    reader = StreamReader(f"{base}/api/stream")
    try:
        reader.wait_for(lambda e, d: e == "status", timeout=5)
        monitor = app.state.monitors["live"]
        monitor.runner.bd = Path(repo / "missing-bd.exe")  # every bd call now fails
        subprocess.run([str(bd), "note", issue_id, "trigger a refresh"], cwd=repo, check=True, capture_output=True)
        _, data = reader.wait_for(lambda e, d: e == "status" and d["status"]["stale"], timeout=5)
        assert "could not start bd" in data["status"]["error"]
        assert data["status"]["counts"]["total"] == 1  # last good data still shown
        health = json.loads(urllib.request.urlopen(f"{base}/healthz").read())
        assert health["projects"]["live"]["stale"] is True
        page = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        assert "Stale." in page and "could not start bd" in page
    finally:
        reader.close()


# -- stream details, in process ---------------------------------------------------------


def test_keepalive_is_sent_when_idle(tmp_path, monkeypatch):
    import fastapi.routing

    monkeypatch.setattr(fastapi.routing, "_PING_INTERVAL", 0.3)
    with TestClient(create_app(Config(data_dir=tmp_path)), base_url="http://127.0.0.1") as client:
        with client.stream("GET", "/api/stream") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = []
            for line in response.iter_lines():
                lines.append(line)
                if line.startswith(": ping"):
                    break
    assert any(line.startswith(": ping") for line in lines)


def test_reconnect_replays_missed_events(tmp_path):
    from minuit.events import Event

    with TestClient(create_app(Config(data_dir=tmp_path)), base_url="http://127.0.0.1") as client:
        store = client.app.state.store
        added = store.add_events("p", [Event("t1", "note", "a"), Event("t2", "closed", "b"), Event("t3", "created", "c")])
        first_id = added[0][0]
        with client.stream("GET", "/api/stream", headers={"Last-Event-ID": str(first_id)}) as response:
            data_lines = []
            for line in response.iter_lines():
                if line.startswith("data:"):
                    data_lines.append(json.loads(line[5:]))
                    break
    replay = data_lines[0]
    assert replay["type"] == "events"
    assert [e["kind"] for e in replay["events"]] == ["closed", "created"]  # oldest first, after the given id
