"""Cloudflare Access token check behind the tunnel (milestone 6, defence in depth).

Tokens are signed with keys generated here; the real PyJWKClient fetches
them from a local HTTP server, so the key-fetching path runs as it would
against https://<team>/cdn-cgi/access/certs.
"""

import base64
import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from minuit import create_app
from fastapi import Request

from minuit.access import AccessDenied, Gate, TokenVerifier, is_remote, read_token
from minuit.registry import Access, Auth, Config, RegistryError, Token, cloudflare_token, load_config

TEAM = "example-team.cloudflareaccess.com"
AUD = "aud-tag-123"
REMOTE = {"Host": "minuit.example.com"}


def keypair(kid):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    return key, {**public, "kid": kid, "alg": "RS256", "use": "sig"}


@pytest.fixture(scope="module")
def keys():
    good, good_jwk = keypair("k1")
    other, _ = keypair("k2")
    return good, other, {"keys": [good_jwk]}


@pytest.fixture(scope="module")
def jwks_url(keys):
    body = json.dumps(keys[2]).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/cdn-cgi/access/certs"
    server.shutdown()


def token(key, kid="k1", **claims):
    now = int(time.time())
    payload = {"iss": f"https://{TEAM}", "aud": [AUD], "iat": now, "exp": now + 600, "email": "owner@example.com"}
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid})


@pytest.fixture
def verifier(jwks_url):
    return TokenVerifier(cloudflare_token(Access(TEAM, AUD)), keys=jwt.PyJWKClient(jwks_url))


def guarded(tmp_path, auth, verifier=None):
    """An app whose [auth] is `auth`, with a /whoami route that reports the request's identity."""
    app = create_app(Config(data_dir=tmp_path, auth=auth))

    @app.get("/whoami")
    async def whoami(request: Request) -> dict:
        return {"remote": request.state.remote, "user": request.state.user}

    client = TestClient(app, base_url="http://127.0.0.1")
    client.__enter__()
    app.state.auth_gate = Gate(auth, verifier)  # the test's key server instead of Cloudflare's
    return client


@pytest.fixture
def client(tmp_path, verifier):
    c = guarded(tmp_path, Auth("cloudflare-access", True, Access(TEAM, AUD)), verifier)
    yield c
    c.__exit__(None, None, None)


@pytest.fixture
def optional_client(tmp_path, verifier):
    c = guarded(tmp_path, Auth("cloudflare-access", False, Access(TEAM, AUD)), verifier)
    yield c
    c.__exit__(None, None, None)


# -- the verifier ---------------------------------------------------------------------


def test_valid_token(verifier, keys):
    assert verifier.verify(token(keys[0]))["email"] == "owner@example.com"


@pytest.mark.parametrize("make", [
    lambda k: token(k[0], aud=["someone-else"]),
    lambda k: token(k[0], iss="https://other-team.cloudflareaccess.com"),
    lambda k: token(k[0], exp=int(time.time()) - 120),
    lambda k: token(k[0], exp=None),
    lambda k: token(k[1]),  # signed with a key the team does not publish, claiming kid k1
    lambda k: token(k[1], kid="k2"),  # unknown key id
    lambda k: jwt.encode({"iss": f"https://{TEAM}", "aud": AUD}, None, algorithm="none", headers={"kid": "k1"}),
    lambda k: "not-a-token",
])
def test_bad_tokens_are_denied(verifier, keys, make):
    with pytest.raises(AccessDenied):
        verifier.verify(make(keys))


def test_unreachable_key_server_denies():
    v = TokenVerifier(cloudflare_token(Access(TEAM, AUD)), keys=jwt.PyJWKClient("http://127.0.0.1:9/certs", timeout=2))
    with pytest.raises(AccessDenied):
        v.verify(token(rsa.generate_private_key(public_exponent=65537, key_size=2048)))


@pytest.mark.parametrize("headers, remote", [
    ({b"host": b"127.0.0.1:8765"}, False),
    ({b"host": b"localhost"}, False),
    ({b"host": b"[::1]:8765"}, False),
    ({b"host": b"minuit.example.com"}, True),
    ({b"host": b"127.0.0.1:8765", b"cf-ray": b"8f00"}, True),  # loopback Host rewritten, still from the edge
    ({b"host": b"127.0.0.1:8765", b"cf-connecting-ip": b"203.0.113.9"}, True),
    ({}, True),
    # nginx's default: the Host becomes the address it forwards to (minuit-c5z)
    ({b"host": b"127.0.0.1:8765", b"x-forwarded-for": b"203.0.113.9"}, True),
    ({b"host": b"127.0.0.1:8765", b"x-forwarded-host": b"minuit.example.com"}, True),
    ({b"host": b"127.0.0.1:8765", b"x-real-ip": b"203.0.113.9"}, True),
    ({b"host": b"127.0.0.1:8765", b"forwarded": b"for=203.0.113.9"}, True),
    ({b"host": b"127.0.0.1:8765", b"via": b"1.1 proxy"}, True),
])
def test_remote_detection(headers, remote):
    assert is_remote(headers) is remote


# -- the middleware -------------------------------------------------------------------


def test_local_requests_pass_and_are_marked(client):
    response = client.get("/healthz")
    assert response.status_code == 200 and response.headers["x-minuit"] == "1"
    assert client.get("/static/app.css").headers["x-minuit"] == "1"


def test_remote_without_token_is_refused(client):
    response = client.get("/healthz", headers=REMOTE)
    assert response.status_code == 403 and "no Cloudflare Access token" in response.text
    assert response.headers["x-minuit"] == "1"


def test_remote_with_valid_token(client, keys):
    response = client.get("/healthz", headers={**REMOTE, "Cf-Access-Jwt-Assertion": token(keys[0])})
    assert response.status_code == 200


def test_remote_with_bad_token_is_refused(client, keys):
    bad = token(keys[0], aud=["other-app"])
    response = client.get("/", headers={**REMOTE, "Cf-Access-Jwt-Assertion": bad})
    assert response.status_code == 403 and "invalid Cloudflare Access token" in response.text


def test_a_forwarded_request_on_a_loopback_host_still_needs_a_token(client, keys):
    forwarded = {"X-Forwarded-For": "203.0.113.9"}
    assert client.get("/", headers=forwarded).status_code == 403
    signed_in = {**forwarded, "Cf-Access-Jwt-Assertion": token(keys[0])}
    assert client.get("/", headers=signed_in).status_code == 200


def test_edge_headers_on_loopback_host_still_need_a_token(client):
    assert client.get("/healthz", headers={"Cf-Ray": "8f00-DFW"}).status_code == 403


def test_signed_in_user_is_on_the_request(client, keys):
    who = client.get("/whoami", headers={**REMOTE, "Cf-Access-Jwt-Assertion": token(keys[0])}).json()
    assert who == {"remote": True, "user": "owner@example.com"}
    assert client.get("/whoami").json() == {"remote": False, "user": None}


def test_not_required_lets_anonymous_in_but_still_checks_tokens(optional_client, keys):
    assert optional_client.get("/whoami", headers=REMOTE).json() == {"remote": True, "user": None}
    signed = optional_client.get("/whoami", headers={**REMOTE, "Cf-Access-Jwt-Assertion": token(keys[0])})
    assert signed.json()["user"] == "owner@example.com"
    bad = optional_client.get("/whoami", headers={**REMOTE, "Cf-Access-Jwt-Assertion": token(keys[0], aud=["x"])})
    assert bad.status_code == 403 and "invalid Cloudflare Access token" in bad.text


def test_no_provider_and_not_required_is_open(tmp_path):
    c = guarded(tmp_path, Auth("none", False))
    try:
        assert c.get("/whoami", headers=REMOTE).json() == {"remote": True, "user": None}
        assert c.get("/healthz", headers={"Cf-Ray": "8f00"}).status_code == 200
    finally:
        c.__exit__(None, None, None)


def test_remote_refused_when_access_not_configured(tmp_path):
    with TestClient(create_app(Config(data_dir=tmp_path)), base_url="http://127.0.0.1") as c:
        assert c.get("/healthz").status_code == 200
        response = c.get("/healthz", headers=REMOTE)
        assert response.status_code == 403 and "not configured ([auth] in config.toml)" in response.text


# -- config -----------------------------------------------------------------------------


def config(tmp_path, body):
    cfg = tmp_path / "config.toml"
    cfg.write_text(body, encoding="utf-8")
    return load_config(cfg)


def test_access_config(tmp_path):
    loaded = config(tmp_path, f'[access]\nteam_domain = "{TEAM.upper()}"\naudience = " {AUD} "\n')
    assert loaded.access == Access(TEAM, AUD)
    assert loaded.auth == Auth("cloudflare-access", True, Access(TEAM, AUD))  # [access] is the shorthand


@pytest.mark.parametrize("body, auth", [
    ("", Auth("none", True)),
    ("[auth]\nrequired = false\n", Auth("none", False)),
    ('[auth]\nprovider = "none"\n', Auth("none", True)),
    (f'[auth]\nprovider = "cloudflare-access"\nteam_domain = "{TEAM}"\naudience = "{AUD}"\n',
     Auth("cloudflare-access", True, Access(TEAM, AUD))),
    (f'[auth]\nteam_domain = "{TEAM}"\naudience = "{AUD}"\nrequired = false\n',
     Auth("cloudflare-access", False, Access(TEAM, AUD))),
    (f'[auth]\nrequired = false\n[access]\nteam_domain = "{TEAM}"\naudience = "{AUD}"\n',
     Auth("cloudflare-access", False, Access(TEAM, AUD))),
])
def test_auth_config(tmp_path, body, auth):
    assert config(tmp_path, body).auth == auth


@pytest.mark.parametrize("body", [
    '[access]\nteam_domain = "https://x.cloudflareaccess.com"\naudience = "a"\n',
    '[access]\nteam_domain = "x.cloudflareaccess.com"\n',
    'access = "yes"\n',
    'auth = "yes"\n',
    '[auth]\nprovider = "password"\n',
    '[auth]\nrequired = "no"\n',
    '[auth]\nlogin = true\n',
    f'[auth]\nprovider = "cloudflare-access"\n',
    f'[auth]\nprovider = "none"\n[access]\nteam_domain = "{TEAM}"\naudience = "{AUD}"\n',
    f'[auth]\naudience = "{AUD}"\n[access]\nteam_domain = "{TEAM}"\naudience = "{AUD}"\n',
])
def test_bad_access_config(tmp_path, body):
    with pytest.raises(RegistryError):
        config(tmp_path, body)


# -- the banner and warning while sign-in is not required ----------------------------------


@pytest.mark.parametrize("auth, banner", [
    (Auth("none", True), None),
    (Auth("cloudflare-access", True, Access(TEAM, AUD)), None),
    (Auth("none", False), "This Minuit is open"),
    (Auth("cloudflare-access", False, Access(TEAM, AUD)), "Sign-in is not required"),
])
def test_banner_and_startup_warning_when_sign_in_is_not_required(tmp_path, caplog, auth, banner):
    with caplog.at_level("WARNING", logger="minuit"):
        with TestClient(create_app(Config(data_dir=tmp_path, auth=auth)), base_url="http://127.0.0.1") as c:
            for path in ("/", "/feed", "/settings"):
                page = c.get(path).text
                assert ('id="anonymous-access"' in page) is (banner is not None)
                if banner:
                    assert banner in page and "required = true" in page
    warned = [r.getMessage() for r in caplog.records if "required = true under [auth]" in r.getMessage()]
    assert bool(warned) is (banner is not None)
    if banner:
        assert banner in warned[0]


def test_turning_sign_in_off_while_running_warns_and_shows_the_banner(tmp_path, monkeypatch, caplog):
    import minuit.projects

    monkeypatch.setattr(minuit.projects, "CONFIG_POLL_S", 0.05)
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("port = 8765\n", encoding="utf-8")
    with caplog.at_level("WARNING", logger="minuit"):
        with TestClient(create_app(watch_config=cfg_file), base_url="http://127.0.0.1") as c:
            assert 'id="anonymous-access"' not in c.get("/").text
            cfg_file.write_text("[auth]\nrequired = false\n", encoding="utf-8")
            deadline = time.monotonic() + 5
            while 'id="anonymous-access"' not in c.get("/").text:
                assert time.monotonic() < deadline, "the banner did not appear"
                time.sleep(0.05)
            assert c.get("/healthz", headers=REMOTE).status_code == 200  # open now
    assert any("This Minuit is open" in r.getMessage() for r in caplog.records)


# --- host: listening where other computers can reach Minuit (minuit-fil) ---

LAN = ("192.168.1.20", 50000)
HERE = ("127.0.0.1", 50000)


@pytest.mark.parametrize("headers, client, network, remote", [
    ({"Host": "127.0.0.1:8765"}, "127.0.0.1", True, False),
    ({"Host": "localhost:8765"}, "::1", True, False),
    ({"Host": "127.0.0.1:8765"}, "::ffff:127.0.0.1", True, False),  # dual-stack listener
    ({"Host": "127.0.0.1:8765"}, "192.168.1.20", True, True),  # a LAN machine naming loopback
    ({"Host": "127.0.0.1:8765"}, None, True, True),  # no address: fail closed
    ({"Host": "192.168.1.5:8765"}, "127.0.0.1", True, True),
    ({"Host": "127.0.0.1:8765"}, "192.168.1.20", False, False),  # loopback listener: Host decides
])
def test_remote_detection_on_a_network_host(headers, client, network, remote):
    raw = {k.lower().encode(): v.encode() for k, v in headers.items()}
    assert is_remote(raw, client, network) is remote


def network_app(tmp_path, auth, client):
    app = create_app(Config(data_dir=tmp_path, auth=auth, host="0.0.0.0"), listen_host="0.0.0.0")
    return TestClient(app, base_url="http://127.0.0.1", client=client)


def test_network_host_refuses_other_computers_without_sign_in(tmp_path):
    with network_app(tmp_path, Auth("none", True), LAN) as c:
        r = c.get("/healthz")
        assert r.status_code == 403 and "remote access is not configured" in r.text
    with network_app(tmp_path, Auth("none", True), HERE) as c:
        assert c.get("/healthz").status_code == 200


def test_network_host_with_anonymous_access_allowed_on_purpose(tmp_path, caplog):
    auth = Auth("none", False, allow_anonymous_on_network=True)
    with caplog.at_level("WARNING", logger="minuit"):
        with network_app(tmp_path, auth, LAN) as c:
            assert c.get("/healthz").status_code == 200
            page = c.get("/").text
            assert "through your network, a tunnel or a proxy" in page
    messages = [r.getMessage() for r in caplog.records]
    assert any("listening on 0.0.0.0" in m for m in messages)


def test_network_host_without_the_allow_setting_keeps_the_network_shut(tmp_path):
    """A config passed in that would be anonymous on the network: Minuit refuses it
    and starts with the defaults (remote requests refused), showing the problem."""
    with network_app(tmp_path, Auth("none", False), LAN) as c:
        assert c.get("/healthz").status_code == 403
    with network_app(tmp_path, Auth("none", False), HERE) as c:
        assert "allow_anonymous_on_network" in c.get("/").text


@pytest.mark.parametrize("body, host, auth", [
    ("", "127.0.0.1", Auth()),
    ('host = "0.0.0.0"\n', "0.0.0.0", Auth()),
    ('host = "::"\n', "::", Auth()),
    ('host = "my-pc"\n', "my-pc", Auth()),
    ('host = "192.168.1.5"\n[auth]\nrequired = false\nallow_anonymous_on_network = true\n', "192.168.1.5",
     Auth("none", False, allow_anonymous_on_network=True)),
    ('host = "localhost"\n[auth]\nrequired = false\n', "localhost", Auth("none", False)),
])
def test_host_config(tmp_path, body, host, auth):
    p = tmp_path / "config.toml"
    p.write_text(body, encoding="utf-8")
    cfg = load_config(p)
    assert (cfg.host, cfg.auth) == (host, auth)


@pytest.mark.parametrize("body, message", [
    ('host = "0.0.0.0"\n[auth]\nrequired = false\n', "allow_anonymous_on_network = true"),
    ('host = "192.168.1.5"\n[auth]\nprovider = "cloudflare-access"\nrequired = false\n'
     f'team_domain = "{TEAM}"\naudience = "{AUD}"\n', "allow_anonymous_on_network = true"),
    ('host = 5\n', "host must be"),
    ('host = "http://0.0.0.0"\n', "host must be"),
    ('[auth]\nallow_anonymous_on_network = "yes"\n', "must be true or false"),
])
def test_bad_host_config(tmp_path, body, message):
    p = tmp_path / "config.toml"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(RegistryError, match=message):
        load_config(p)


def test_turning_sign_in_off_on_a_network_host_while_running_is_refused(tmp_path, monkeypatch):
    """Minuit already listens on the network, so a config that drops the sign-in is
    not applied, even if it also sets host back to 127.0.0.1 (that needs a restart)."""
    import minuit.projects

    monkeypatch.setattr(minuit.projects, "CONFIG_POLL_S", 0.05)
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('host = "0.0.0.0"\n', encoding="utf-8")
    app = create_app(load_config(cfg_file), watch_config=cfg_file, listen_host="0.0.0.0")
    with TestClient(app, base_url="http://127.0.0.1", client=LAN) as c:
        assert c.get("/healthz").status_code == 403
        cfg_file.write_text('host = "127.0.0.1"\n[auth]\nrequired = false\n', encoding="utf-8")
        deadline = time.monotonic() + 5
        while not app.state.config_error:
            assert time.monotonic() < deadline, "the change was not seen"
            time.sleep(0.05)
        assert "allow_anonymous_on_network" in app.state.config_error
        assert c.get("/healthz").status_code == 403  # still shut


# --- provider = "jwt": any sign-in service that adds a signed token (minuit-tvg) ---

ISSUER = "https://sso.example.com"
JWT_AUD = "minuit"


@pytest.fixture(scope="module")
def jwt_keys():
    """An RSA and an EC key, both published by a local key server, as a sign-in service would."""
    rsa_key, rsa_jwk = keypair("r1")
    ec_key = ec.generate_private_key(ec.SECP256R1())
    ec_jwk = {**json.loads(ECAlgorithm.to_jwk(ec_key.public_key())), "kid": "e1", "alg": "ES256", "use": "sig"}
    body = json.dumps({"keys": [rsa_jwk, ec_jwk]}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield rsa_key, ec_key, f"http://127.0.0.1:{server.server_port}/keys"
    server.shutdown()


def sso_token(key, kid, alg="RS256", **claims):
    now = int(time.time())
    payload = {"iss": ISSUER, "aud": JWT_AUD, "iat": now, "exp": now + 600, "sub": "u-42", "email": "dev@example.com"}
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, key, algorithm=alg, headers={"kid": kid})


def jwt_client(tmp_path, jwks, required=True, header="Authorization", algorithms=("RS256", "ES256")):
    token = Token(jwks_url=jwks, issuer=ISSUER, audience=JWT_AUD, header=header, algorithms=algorithms)
    app = create_app(Config(data_dir=tmp_path, auth=Auth("jwt", required, jwt=token)))

    @app.get("/whoami")
    async def whoami(request: Request) -> dict:
        return {"remote": request.state.remote, "user": request.state.user}

    return TestClient(app, base_url="http://127.0.0.1")


def test_jwt_bearer_tokens_rsa_and_ec(tmp_path, jwt_keys):
    rsa_key, ec_key, jwks = jwt_keys
    with jwt_client(tmp_path, jwks) as c:
        for tok in (sso_token(rsa_key, "r1"), sso_token(ec_key, "e1", "ES256")):
            r = c.get("/whoami", headers={**REMOTE, "Authorization": f"Bearer {tok}"})
            assert r.status_code == 200 and r.json() == {"remote": True, "user": "dev@example.com"}
        r = c.get("/whoami", headers={**REMOTE, "Authorization": f"Bearer {sso_token(rsa_key, 'r1', email=None)}"})
        assert r.json()["user"] == "u-42"  # no email: the subject
        for verified, status in ((True, 200), (False, 403), ("false", 403)):
            r = c.get("/whoami", headers={**REMOTE, "Authorization": "Bearer " + sso_token(
                rsa_key, "r1", email_verified=verified)})
            assert r.status_code == status, verified
        assert "not verified" in r.text
        assert c.get("/whoami").json() == {"remote": False, "user": None}  # this computer


@pytest.mark.parametrize("make, reason", [
    (lambda k: None, "no sign-in token"),
    (lambda k: f"Basic {sso_token(k, 'r1')}", "no sign-in token"),  # only Bearer counts
    (lambda k: f"Bearer {sso_token(k, 'r1', iss='https://other.example.com')}", "invalid sign-in token"),
    (lambda k: f"Bearer {sso_token(k, 'r1', aud='someone-else')}", "invalid sign-in token"),
    (lambda k: f"Bearer {sso_token(k, 'r1', exp=int(time.time()) - 3600)}", "invalid sign-in token"),
    (lambda k: f"Bearer {sso_token(keypair('r1')[0], 'r1')}", "invalid sign-in token"),  # not the service's key
    (lambda k: "Bearer not-a-token", "invalid sign-in token"),
])
def test_jwt_bad_or_missing_tokens_are_refused(tmp_path, jwt_keys, make, reason):
    with jwt_client(tmp_path, jwt_keys[2]) as c:
        value = make(jwt_keys[0])
        r = c.get("/healthz", headers={**REMOTE, **({"Authorization": value} if value else {})})
        assert r.status_code == 403 and reason in r.text


def test_jwt_algorithm_outside_the_list_is_refused(tmp_path, jwt_keys):
    _, ec_key, jwks = jwt_keys
    with jwt_client(tmp_path, jwks, algorithms=("RS256",)) as c:
        r = c.get("/healthz", headers={**REMOTE, "Authorization": f"Bearer {sso_token(ec_key, 'e1', 'ES256')}"})
        assert r.status_code == 403


def test_jwt_hs256_signed_with_the_public_key_is_refused(tmp_path, jwt_keys):
    """The classic confusion attack: a token 'signed' with HMAC using the public key."""
    rsa_key, _, jwks = jwt_keys
    public_pem = rsa_key.public_key().public_bytes(serialization.Encoding.PEM,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo)
    now = int(time.time())
    payload = {"iss": ISSUER, "aud": JWT_AUD, "iat": now, "exp": now + 600}
    # pyjwt refuses to sign HS256 with a PEM key, so the token is put together by hand.
    def b64(b):
        return base64.urlsafe_b64encode(b).rstrip(b"=")
    head = b64(json.dumps({"alg": "HS256", "kid": "r1", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    sig = b64(hmac.new(public_pem, head + b"." + body, hashlib.sha256).digest())
    forged = (head + b"." + body + b"." + sig).decode()
    with jwt_client(tmp_path, jwks) as c:
        assert c.get("/healthz", headers={**REMOTE, "Authorization": f"Bearer {forged}"}).status_code == 403


def test_jwt_custom_header_and_not_required(tmp_path, jwt_keys):
    rsa_key, _, jwks = jwt_keys
    with jwt_client(tmp_path, jwks, required=False, header="X-Auth-Token") as c:
        assert c.get("/whoami", headers=REMOTE).json() == {"remote": True, "user": None}  # anonymous
        ok = c.get("/whoami", headers={**REMOTE, "X-Auth-Token": sso_token(rsa_key, "r1")})
        assert ok.json()["user"] == "dev@example.com"
        bad = c.get("/whoami", headers={**REMOTE, "X-Auth-Token": "garbage"})
        assert bad.status_code == 403  # present but invalid: still refused


def test_read_token():
    assert read_token({b"authorization": b"Bearer abc"}, "Authorization") == "abc"
    assert read_token({b"authorization": b"bearer  abc "}, "authorization") == "abc"
    assert read_token({b"authorization": b"abc"}, "Authorization") == ""
    assert read_token({b"x-token": b" abc "}, "X-Token") == "abc"


def test_cloudflare_is_the_jwt_check_with_its_settings():
    t = cloudflare_token(Access(TEAM, AUD))
    assert t == Token(f"https://{TEAM}/cdn-cgi/access/certs", f"https://{TEAM}", AUD, "Cf-Access-Jwt-Assertion",
                      ("RS256",))
    assert Auth("cloudflare-access", True, Access(TEAM, AUD)).token == t


JWT_BODY = f'[auth]\nprovider = "jwt"\njwks_url = "https://sso.example.com/keys"\nissuer = "{ISSUER}"\naudience = "minuit"\n'


@pytest.mark.parametrize("extra, token", [
    ("", Token("https://sso.example.com/keys", ISSUER, "minuit")),
    ('header = "X-Auth-Token"\nalgorithms = ["ES256"]\nrequired = false\n',
     Token("https://sso.example.com/keys", ISSUER, "minuit", "X-Auth-Token", ("ES256",))),
])
def test_jwt_config(tmp_path, extra, token):
    p = tmp_path / "config.toml"
    p.write_text(JWT_BODY + extra, encoding="utf-8")
    auth = load_config(p).auth
    assert auth.provider == "jwt" and auth.jwt == token and auth.token == token
    assert auth.required is ("required = false" not in extra)


@pytest.mark.parametrize("body, message", [
    (JWT_BODY.replace("https://sso.example.com/keys", "http://sso.example.com/keys"), "jwks_url must be"),
    (JWT_BODY.replace("https://sso.example.com/keys", "https://user:pw@sso.example.com/keys"), "jwks_url must be"),
    (JWT_BODY.replace('jwks_url = "https://sso.example.com/keys"\n', ""), "jwks_url must be"),
    (JWT_BODY.replace(f'issuer = "{ISSUER}"\n', ""), "issuer must be"),
    (JWT_BODY.replace('audience = "minuit"\n', ""), "audience must be"),
    (JWT_BODY + 'algorithms = ["HS256"]\n', "algorithms must be"),
    (JWT_BODY + 'algorithms = ["none"]\n', "algorithms must be"),
    (JWT_BODY + "algorithms = []\n", "algorithms must be"),
    (JWT_BODY + 'header = "X Auth"\n', "header must be"),
    (JWT_BODY + f'team_domain = "{TEAM}"\n', "Cloudflare Access settings are given"),
    (f'[auth]\nprovider = "cloudflare-access"\nteam_domain = "{TEAM}"\naudience = "{AUD}"\nissuer = "x"\n',
     'only apply with provider = "jwt"'),
    ('[auth]\njwks_url = "https://sso.example.com/keys"\n', 'only apply with provider = "jwt"'),
])
def test_bad_jwt_config(tmp_path, body, message):
    p = tmp_path / "config.toml"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(RegistryError, match=message):
        load_config(p)


def test_jwt_config_allows_http_keys_on_this_computer(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(JWT_BODY.replace("https://sso.example.com/keys", "http://127.0.0.1:9000/keys"), encoding="utf-8")
    assert load_config(p).auth.jwt.jwks_url == "http://127.0.0.1:9000/keys"
