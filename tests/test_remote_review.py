"""What an independent review of remote access found (minuit-v96): each test is one way in,
or one leak, that must stay closed."""

import asyncio
import http.client
import json
import socket
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from test_access import ISSUER, JWT_AUD
from test_live import free_port
from test_pages import ShowRunner, snapshot
from test_readers import ALICE, ANONYMOUS, EmailIsTheToken, as_user, client  # noqa: F401  (a fixture)
from test_registry import fake_repo, write

import minuit
from minuit import api, create_app, listen_on, views
from minuit.access import AccessDenied, Gate, TokenVerifier, gate_for, is_remote
from minuit.monitor import ProjectMonitor
from minuit.registry import Auth, Config, Eponine, Project, RegistryError, Token, load_config, may_read

OPEN = Auth(required=False)
SSO = Token("https://sso.example.com/keys", ISSUER, JWT_AUD)


def app_client(tmp_path, auth=OPEN, **kwargs):
    return TestClient(create_app(Config(data_dir=tmp_path, auth=auth), **kwargs), base_url="http://127.0.0.1")


# -- who counts as this computer ----------------------------------------------------


def test_every_request_on_the_proxy_port_is_remote(tmp_path):
    """Over real sockets: the port a request arrived on is the one thing a visitor can't choose."""
    port, proxy_port = free_port(), free_port()
    app = create_app(Config(data_dir=tmp_path), proxy_port=proxy_port)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    sockets = listen_on("127.0.0.1", port) + listen_on("127.0.0.1", proxy_port)
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        statuses = []
        for p in (port, proxy_port):
            connection = http.client.HTTPConnection("127.0.0.1", p, timeout=10)
            connection.request("GET", "/healthz", headers={"Host": "127.0.0.1"})
            statuses.append(connection.getresponse().status)
            connection.close()
        assert statuses == [200, 403]
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_main_listens_on_the_proxy_port(tmp_path, monkeypatch):
    cfg = write(tmp_path, "port = 9100\nproxy_port = 9101\n")
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path))
    monkeypatch.setenv("MINUIT_CONFIG", str(cfg))
    monkeypatch.delenv("MINUIT_PORT", raising=False)
    ran = {}
    monkeypatch.setattr(minuit, "listen_on", lambda host, port: [(host, port)])
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: ran.update(sockets=sockets))
    minuit.main()
    assert ran["sockets"] == [("127.0.0.1", 9100), ("127.0.0.1", 9101)]
    monkeypatch.setenv("MINUIT_PORT", "9101")  # both roles on one port would mix up who is who
    with pytest.raises(SystemExit, match="proxy_port"):
        minuit.main()


@pytest.mark.parametrize("busy, setting", [("port", "port in config.toml"), ("proxy_port", "proxy_port in config.toml"),
                                           ("env", "MINUIT_PORT")])
def test_a_port_in_use_is_named_with_its_setting(tmp_path, monkeypatch, caplog, busy, setting):
    """One line, not a traceback; and nothing is opened for a copy that can't start."""
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path))
    monkeypatch.delenv("MINUIT_PORT", raising=False)
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: pytest.fail("it must not start"))
    with socket.create_server(("127.0.0.1", 0)) as other:
        taken, free = other.getsockname()[1], free_port()
        port, proxy_port = (free, taken) if busy == "proxy_port" else (taken, free)
        if busy == "env":
            port, _ = free_port(), monkeypatch.setenv("MINUIT_PORT", str(taken))
        monkeypatch.setenv("MINUIT_CONFIG", str(write(tmp_path, f"port = {port}\nproxy_port = {proxy_port}\n")))
        with pytest.raises(SystemExit) as stopped:
            minuit.main()
    assert stopped.value.code == 1
    (line,) = [r for r in caplog.records if r.levelname == "ERROR"]
    assert f"already uses port {taken} on 127.0.0.1 ({setting})" in line.getMessage() and not line.exc_info
    assert not (tmp_path / "minuit.db").exists()


@pytest.mark.parametrize("host", [b"127.0.0.1:80@evil.example", b"[::1]evil.example", b"127.0.0.1.evil.example",
                                  b"127.0.0.1:", b"", b"localhost:8765/x"])
def test_only_exactly_this_computers_names_are_local(host):
    assert is_remote({b"host": host})


@pytest.mark.parametrize("host", [b"127.0.0.1", b"LOCALHOST:8765", b"[::1]:8765", b"::1"])
def test_this_computers_names(host):
    assert not is_remote({b"host": host})


def test_a_request_with_a_sign_in_or_two_hosts_is_remote(tmp_path):
    assert is_remote({b"host": b"127.0.0.1", b"authorization": b"Bearer x"}, token_header="Authorization")
    assert not is_remote({b"host": b"127.0.0.1", b"authorization": b"Basic x"}, token_header="Authorization")
    with app_client(tmp_path, Auth()) as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/healthz", headers=[("Host", "evil.example"), ("Host", "127.0.0.1")]).status_code == 403


def test_hostnames_limit_what_a_request_from_elsewhere_may_use(tmp_path):
    with app_client(tmp_path, replace(OPEN, hostnames=("minuit.example.com",))) as c:
        def status(host):
            return c.get("/healthz", headers={"Host": host}).status_code
        assert [status(h) for h in ("minuit.example.com", "Minuit.Example.com:443", "127.0.0.1")] == [200] * 3
        assert status("rebound.evil.example") == 403


def test_background_requests_from_other_sites_are_refused(tmp_path):
    with app_client(tmp_path) as c:
        def status(site, mode, dest):
            return c.get("/healthz", headers={"Sec-Fetch-Site": site, "Sec-Fetch-Mode": mode,
                                              "Sec-Fetch-Dest": dest}).status_code
        assert status("cross-site", "no-cors", "image") == 403
        assert status("cross-site", "navigate", "iframe") == 403
        assert status("cross-site", "navigate", "document") == 200  # a link followed
        assert status("same-origin", "cors", "empty") == 200


@pytest.mark.parametrize("line", ["proxy_port = 0", "proxy_port = true", "proxy_port = 8765", 'proxy_port = "1"',
                                  "[auth]\nhostnames = []", '[auth]\nhostnames = "a"', '[auth]\nhostnames = ["a:1"]'])
def test_bad_settings_are_refused(tmp_path, line):
    with pytest.raises(RegistryError, match="proxy_port|hostnames"):
        load_config(write(tmp_path, line))


def test_good_settings_load(tmp_path):
    cfg = load_config(write(tmp_path, 'proxy_port = 8766\n[auth]\nhostnames = ["Minuit.example.com", "[::1]"]'))
    assert cfg.proxy_port == 8766 and cfg.auth.hostnames == ("minuit.example.com", "::1")


# -- the token -----------------------------------------------------------------------


def test_a_key_of_another_kind_is_a_refusal():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    verifier = TokenVerifier(SSO, keys=SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key)))
    now = int(time.time())
    token = jwt.encode({"iss": ISSUER, "aud": JWT_AUD, "iat": now, "exp": now + 60},
                       ec.generate_private_key(ec.SECP256R1()), algorithm="ES256")
    with pytest.raises(AccessDenied):
        verifier.verify(token)


def test_a_withdrawn_key_is_not_kept_past_the_key_sets_hour():
    keys = gate_for(Auth("jwt", jwt=SSO)).verifier.keys
    assert not hasattr(keys.get_signing_key, "cache_info")  # the per-key cache has no time limit
    assert keys.jwk_set_cache is not None and keys.cooldown_duration >= 30  # unknown key ids can't cause a fetch each


def test_only_a_to_z_ignore_case():
    assert may_read(("kim@example.com",), "KIM@Example.com")
    assert not may_read(("kim@example.com",), "\u212aim@example.com")  # the Kelvin sign lower-cases to "k"


def test_refusals_are_logged_on_one_line(tmp_path, caplog):
    with app_client(tmp_path, Auth()) as c:
        c.get("/x%0AWARNING%20forged" + "y" * 500, headers=ANONYMOUS)
    line = next(r.getMessage() for r in caplog.records if "refused" in r.getMessage())
    assert "\n" not in line and "\\nWARNING forged" in line and len(line) < 600


def test_remote_answers_are_not_stored_on_the_way(client):  # noqa: F811
    assert client.get("/", headers=ALICE).headers["cache-control"] == "private, no-store"
    assert "cache-control" not in client.get("/").headers


# -- what a limited reader sees ---------------------------------------------------------


def test_a_hidden_project_that_failed_to_start_stays_hidden(client):  # noqa: F811
    """It is in the settings but not among the monitors, which is what 'limited' once went by."""
    state = client.app.state
    state.monitors.pop("beta")
    state.config_error = "cannot start C:/secret/beta-repo"
    for who in (ALICE, ANONYMOUS):
        for path in ("/settings", "/", "/healthz", "/tour", "/api/tour"):
            text = client.get(path, headers=who).text
            assert not [s for s in ("Beta", "team-b.com", "beta-repo") if s in text], path
    assert "Beta" in client.get("/settings").text and "beta-repo" in client.get("/").text


def test_the_tour_does_not_tell_others_about_eponine(client):  # noqa: F811
    client.app.state.config = replace(client.app.state.config, eponine=Eponine("https://docket.example.com"))
    assert "eponine" not in client.get("/api/tour", headers=ALICE).text.lower()
    assert "eponine" in client.get("/api/tour").text.lower()
    for m in client.app.state.monitors.values():
        m.project = replace(m.project, publish_issues=True)
    assert "eponine" not in client.get("/api/tour", headers=ALICE).text.lower()
    assert "publish_issues" in client.get("/api/tour").text


def test_a_long_search_is_cut_short(client):  # noqa: F811
    graph = client.app.state.monitors["open"].graph
    word = next(iter(graph.issues.values())).title.split()[0]
    many = " ".join([word] * 20_000)
    assert views.search(graph, views.SearchQuery(text=many)) == views.search(graph, views.SearchQuery(text=word))
    page = client.get("/search", params={"q": "z" * 5000}).text
    assert "z" * views.MAX_SEARCH_TEXT in page and "z" * (views.MAX_SEARCH_TEXT + 1) not in page


@pytest.mark.parametrize("after", ["99999999999999999999999", "-1"])
def test_event_ids_out_of_range(client, after):  # noqa: F811
    assert client.get("/api/projects/open/events", params={"after": after}).status_code == 422


def test_last_event_id_is_a_plain_number():
    assert [api._event_id(x) for x in (None, "", "12", "\u00b2", "9" * 19, "9" * 30)] == [
        None, None, 12, None, api.MAX_EVENT_ID, None]


# -- the live stream ----------------------------------------------------------------------


class ExpiringToken(EmailIsTheToken):
    def __init__(self, exp):
        self.exp = exp

    def verify(self, token):
        return {"email": token, "exp": self.exp}


def stream_seconds(c, headers, limit=20):
    started = time.monotonic()
    with c.stream("GET", "/api/stream", headers=headers) as response:
        assert response.status_code == 200
        for _ in response.iter_lines():
            assert time.monotonic() - started < limit
    return time.monotonic() - started


def test_a_stream_ends_with_its_sign_in(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "LEEWAY_SECONDS", 0)
    auth = client.app.state.auth_gate.auth
    client.app.state.auth_gate = Gate(auth, ExpiringToken(time.time() + 1))
    assert stream_seconds(client, as_user("alice@team-a.com")) < 10


def test_a_stream_to_another_device_has_a_longest_time(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "REMOTE_STREAM_SECONDS", 1)
    assert stream_seconds(client, ANONYMOUS) < 10


def test_a_stream_ends_when_the_sign_in_settings_change(client):  # noqa: F811
    app = client.app

    def change():
        time.sleep(0.5)
        app.state.auth_gate = Gate(Auth())
        client.portal.call(app.state.hub.publish, {"type": "resync"})

    threading.Thread(target=change, daemon=True).start()
    assert stream_seconds(client, ANONYMOUS) < 10


# -- text from the repo ---------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["a/b", "../..", "a?b#c", "a b"])
def test_an_odd_issue_id_does_not_break_the_pages_that_list_it(client, bad):  # noqa: F811
    m = client.app.state.monitors["open"]
    graph_id = next(i for i, x in m.graph.issues.items() if x.status == "open")
    raw = json.loads(json.dumps(m.snapshot.issues).replace(f'"{graph_id}"', json.dumps(bad)))
    m._adopt(replace(m.snapshot, issues=raw))
    assert bad in m.graph.issues
    for path in ("/", "/feed", "/p/open", "/p/open/board", "/p/open/insights", "/search?project=open&status=open"):
        assert client.get(path).status_code == 200, path


@pytest.mark.parametrize("bad", ["../../evil", "\\\\server\\share\\x", "C:evil", "a/b", ".hidden", "x\n"])
def test_a_project_id_cannot_be_a_path(tmp_path, bad):
    repo = fake_repo(tmp_path, "odd", project_id=bad)
    cfg = load_config(write(tmp_path, f'[[project]]\npath = "{repo.as_posix()}"\n'))
    assert not cfg.projects and "not a plain id" in cfg.problems[0].message
    m = ProjectMonitor(Project(name="odd", path=repo, project_id=bad), None, ShowRunner(), heartbeat_dir=tmp_path)
    assert m.heartbeat_file is None
    m.project_id = ""
    m._learn_project_id()  # as a mirror does once it is set up
    assert m.project_id == ""


def test_comments_of_an_id_that_looks_like_an_option_are_not_asked_for(tmp_path):
    m = ProjectMonitor(Project(name="odd", path=tmp_path, project_id="p"), None, ShowRunner())
    m._adopt(snapshot())
    first = next(iter(m.graph.issues.values()))
    m.graph.issues["--help"] = replace(first, id="--help", comment_count=1)
    assert asyncio.run(m.comments("--help")) is None
