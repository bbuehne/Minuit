from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from minuit.app import create_app
from minuit.registry import Access, Auth, Config, Project
from minuit.settingsview import settings_page, shorten

CONFIG = Path("C:/home/.minuit/config.toml")
AUDIENCE = "0123456789abcdef0123456789abcdef0123456789abcdef"


def page(config=None, **kw):
    args = {"config_path": CONFIG, "file_exists": True, "loaded_at": datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
                "error": None, "problems": [], "listening_port": 8765, "bd_path": Path("C:/bin/bd.exe"), "bd_error": None,
                "bd_versions": {"1.2.2"}, "tested_bd_versions": ("1.2.2", "1.4.2"), "environ": {}}
    args.update(kw)
    return settings_page(config or Config(source=CONFIG), **args)


def by_name(section):
    return {s.name: s for s in section.settings}


def test_defaults_are_marked_and_found_bd_is_explained():
    p = page()
    general, access, features = p.sections
    rows = by_name(general)
    assert rows["port"].value == "8765" and rows["port"].is_default and rows["port"].note is None
    assert rows["bd"].value.endswith("bd.exe") and rows["bd"].note == "found through PATH; version 1.2.2"
    assert [s.name for s in access.settings] == ["provider", "required"] and "refused" in access.note
    assert by_name(features)["pwa"].value == "off" and by_name(features)["pwa"].is_default
    assert p.file == CONFIG and p.file_found and p.file_chosen_by == "the default place"
    assert rows["data folder"].is_default and "MINUIT_HOME" not in rows["data folder"].note
    moved = by_name(page(environ={"MINUIT_HOME": "D:/m"}).sections[0])["data folder"]
    assert not moved.is_default and moved.note.endswith("set by MINUIT_HOME")


def test_set_values_are_not_default_and_audience_is_shortened():
    cfg = Config(source=CONFIG, port=9000, pwa=True, bd=Path("C:/tools/bd.exe"),
                 auth=Auth("cloudflare-access", True, Access("team.cloudflareaccess.com", AUDIENCE)))
    p = page(cfg, listening_port=8765, bd_versions={"1.3.0"})
    rows = by_name(p.sections[0])
    assert not rows["port"].is_default and "restart it" in rows["port"].note
    assert rows["bd"].note == "found through the bd setting; version 1.3.0 (Minuit was tested with 1.2.2 and 1.4.2)"
    access = by_name(p.sections[1])
    assert access["audience"].value == shorten(AUDIENCE) and AUDIENCE not in access["audience"].value
    assert by_name(p.sections[2])["pwa"].value == "on"
    open_ = page(Config(source=CONFIG, auth=Auth("none", False))).sections[1]
    assert by_name(open_)["required"].value == "no" and open_.note.startswith("Open:")


def test_host_row():
    rows = by_name(page().sections[0])
    assert rows["host"].value == "127.0.0.1" and rows["host"].is_default and rows["host"].note == "this computer only"
    lan = Config(source=CONFIG, host="0.0.0.0", auth=Auth("none", False, allow_anonymous_on_network=True))
    p = page(lan, listening_host="0.0.0.0")
    assert "other computers on your network" in by_name(p.sections[0])["host"].note
    assert by_name(p.sections[1])["allow_anonymous_on_network"].value == "yes"
    assert "restart it" in by_name(page(lan, listening_host="127.0.0.1").sections[0])["host"].note


def test_environment_overrides_are_said():
    p = page(environ={"MINUIT_PORT": "9001", "MINUIT_CONFIG": "D:/c.toml"}, listening_port=9001)
    assert by_name(p.sections[0])["port"].note == "MINUIT_PORT overrides this; Minuit listens on 9001"
    assert p.file_chosen_by == "set by MINUIT_CONFIG"
    env = {s.name: s for s in p.environment}
    assert env["MINUIT_PORT"].value == "9001" and not env["MINUIT_PORT"].is_default
    assert env["MINUIT_HOME"].value == "not set" and env["MINUIT_HOME"].is_default


def test_missing_bd_and_missing_file():
    p = page(Config(source=None), bd_path=None, bd_error="bd was not found on PATH", file_exists=False)
    bd = by_name(p.sections[0])["bd"]
    assert bd.value == "not found" and bd.note == "bd was not found on PATH"
    assert not p.file_found and p.file == CONFIG


def test_project_rows():
    local = Project(name="Repo", path=Path("C:/r"), project_id="x", group="Team", lane_prefixes=("model:",))
    server = Project(name="Shared", path=Path("C:/s"), project_id="y", mode="server", server="h:3307/db",
                     poll_seconds=10)
    mirror = Project(name="Mirror", path=Path("C:/m"), project_id="", remote="git+https://example.com/r.git")
    p = page(Config(source=CONFIG, projects=(local, server, mirror)))
    rows = [{s.name: s for s in proj.settings} for proj in p.projects]
    assert rows[0]["group"].value == "Team" and not rows[0]["group"].is_default
    assert rows[0]["gate_label"].is_default and "poll_seconds" not in rows[0]
    assert rows[1]["poll_seconds"].value == "10 s" and rows[1]["poll_seconds"].note == "shared Dolt server h:3307/db"
    assert "path" not in rows[2] and rows[2]["pull_seconds"].is_default
    assert rows[2]["remote"].note == f"Minuit's copy is in {Path('C:/m')}"


def test_settings_route_is_read_only_and_escapes(tmp_path):
    cfg = Config(data_dir=tmp_path, auth=Auth("cloudflare-access", True, Access("team.cloudflareaccess.com", AUDIENCE)))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as client:
        html = client.get("/settings").text
        assert "Settings" in html and "team.cloudflareaccess.com" in html and AUDIENCE not in html
        assert 'href="http://127.0.0.1/settings"' in html  # in the menu
        assert "<form" not in html.split('id="live"')[1]  # nothing to submit
        fragment = client.get("/settings?partial=1").text
        assert "<html" not in fragment and "Environment variables" in fragment
        for method in (client.post, client.put, client.delete):
            assert method("/settings").status_code == 405
        client.app.state.config_error = "<script>alert(1)</script>"
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in client.get("/settings").text
