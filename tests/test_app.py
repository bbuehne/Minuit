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
    cfg.write_text("[[project]]\npath = 'nowhere'\n")
    monkeypatch.setenv("MINUIT_CONFIG", str(cfg))
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path))
    with TestClient(create_app(), base_url="http://127.0.0.1") as c:
        page = c.get("/").text
        health = c.get("/healthz").json()
    assert "Configuration problem" in page and "not a beads repo" in page
    assert "not a beads repo" in health["config_error"]


def test_unknown_project_events_is_404(tmp_path):
    with client(tmp_path) as c:
        assert c.get("/api/projects/nope/events").status_code == 404


def test_templates_escape_untrusted_text():
    # Issue text is written by agents; autoescaping must stay on (design doc, Security).
    from fastapi.templating import Jinja2Templates

    from minuit.app import TEMPLATES_DIR

    env = Jinja2Templates(directory=TEMPLATES_DIR).env
    rendered = env.from_string("{{ t }}").render(t="<script>x</script>")
    assert "<script>" not in rendered
