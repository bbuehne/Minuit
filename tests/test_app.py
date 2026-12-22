from fastapi.testclient import TestClient

from minuit import create_app
from minuit.registry import Config


def client(tmp_path) -> TestClient:
    return TestClient(create_app(Config(data_dir=tmp_path)), base_url="http://127.0.0.1")


def test_healthz_reports_ok_and_version(tmp_path):
    with client(tmp_path) as c:
        body = c.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert body["projects"] == {} and body["config_error"] is None


def test_overview_renders_without_projects(tmp_path):
    with client(tmp_path) as c:
        response = c.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "No projects registered yet" in response.text


def test_broken_config_is_shown_not_fatal(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text("port = 'x'\n")
    monkeypatch.setenv("MINUIT_CONFIG", str(cfg))
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path))
    with TestClient(create_app(), base_url="http://127.0.0.1") as c:
        page = c.get("/").text
        health = c.get("/healthz").json()
    assert "Configuration problem" in page and "port must be" in page
    assert "port must be" in health["config_error"]


def test_a_missing_repo_at_startup_is_shown_and_the_rest_of_the_config_applies(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text("[[project]]\npath = 'nowhere'\n[auth]\nrequired = false\n")
    monkeypatch.setenv("MINUIT_CONFIG", str(cfg))
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path))
    with TestClient(create_app(), base_url="http://127.0.0.1") as c:
        health = c.get("/healthz").json()
        assert "Not watching nowhere:" in c.get("/").text
        assert c.get("/", headers={"Host": "minuit.example.com"}).status_code == 200  # [auth] still loaded
    assert health["config_error"] is None and "was not found" in health["not_watched"]["nowhere"]


def test_unknown_project_events_is_404(tmp_path):
    with client(tmp_path) as c:
        assert c.get("/api/projects/nope/events").status_code == 404


def test_templates_escape_untrusted_text():
    # Issue text is written by agents; autoescaping must stay on (design doc, Security).
    from fastapi.templating import Jinja2Templates

    from minuit.web import TEMPLATES_DIR

    env = Jinja2Templates(directory=TEMPLATES_DIR).env
    rendered = env.from_string("{{ t }}").render(t="<script>x</script>")
    assert "<script>" not in rendered


def test_every_answer_tells_the_browser_to_load_only_minuits_own_files(tmp_path):
    with client(tmp_path) as c:
        for path in ("/", "/healthz", "/static/app.css", "/nope", "/api/projects"):
            h = c.get(path).headers
            assert "default-src 'self'" in h["content-security-policy"], path
            assert "frame-ancestors 'none'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"
            assert h["x-content-type-options"] == "nosniff"
        refused = c.get("/", headers={"Host": "minuit.example.com"})
        assert refused.status_code == 403 and "content-security-policy" in refused.headers
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path).status_code == 404


def test_templates_have_no_inline_scripts():
    """The Content-Security-Policy would stop them."""
    import re

    from minuit.web import TEMPLATES_DIR

    for file in TEMPLATES_DIR.glob("*.html"):
        text = file.read_text(encoding="utf-8")
        assert all("src=" in tag for tag in re.findall(r"<script[^>]*>", text)), file.name
        assert not re.search(r"\son[a-z]+=|hx-on|javascript:", text), file.name
