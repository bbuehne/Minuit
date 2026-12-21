import json
from pathlib import Path

import pytest

from minuit.registry import DEFAULT_STALE_MINUTES, RegistryError, load_config


def fake_repo(root: Path, name: str, mode: str = "embedded", project_id: str = "pid-1") -> Path:
    repo = root / name
    (repo / ".beads").mkdir(parents=True)
    (repo / ".beads" / "metadata.json").write_text(
        json.dumps({"backend": "dolt", "dolt_mode": mode, "project_id": project_id})
    )
    return repo


def write(tmp_path: Path, text: str) -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(text, encoding="utf-8")
    return cfg


def test_missing_config_means_no_projects(tmp_path):
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg.projects == () and cfg.source is None


def test_full_project_entry(tmp_path):
    repo = fake_repo(tmp_path, "Folio")
    cfg = load_config(write(tmp_path, f"""
port = 9000
[[project]]
path = '{repo}'
gate_label = "gate"
lane_prefixes = ["model:", "layer:"]
stale_minutes = 45
dismissed_label = "wontfix"
verified_label = " verified "
"""))
    (p,) = cfg.projects
    assert (p.name, p.path, p.project_id, p.gate_label) == ("Folio", repo, "pid-1", "gate")
    assert p.lane_prefixes == ("model:", "layer:") and p.stale_minutes == 45
    assert p.dismissed_label == "wontfix" and p.verified_label == "verified"
    assert cfg.port == 9000


def test_defaults_and_relative_paths(tmp_path):
    fake_repo(tmp_path, "Repo One")
    (p,) = load_config(write(tmp_path, '[[project]]\npath = "Repo One"\n')).projects
    assert p.name == "Repo One" and p.slug == "repo-one"
    assert p.gate_label is None and p.lane_prefixes == () and p.stale_minutes == DEFAULT_STALE_MINUTES
    assert p.dismissed_label is None and p.verified_label is None


def test_pwa_is_off_unless_turned_on(tmp_path):
    assert load_config(write(tmp_path, "")).pwa is False
    assert load_config(write(tmp_path, "[features]\n")).pwa is False
    assert load_config(write(tmp_path, "[features]\npwa = true\n")).pwa is True


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('[[project]]\nname = "x"\n', "'path' .* or 'remote' .* is required"),
        ("[[project]]\npath = 'missing'\n", "not a beads repo"),
        ("[[project]]\npath = 'sqlite'\n", "reads embedded and server modes"),
        ("[[project]]\npath = 'a'\nstale_minutes = 0\n", "stale_minutes"),
        ("[[project]]\npath = 'a'\nlane_prefixes = 'model:'\n", "lane_prefixes"),
        ("[[project]]\npath = 'a'\n[[project]]\npath = 'a'\n", "unique"),
        ("[[project]]\npath = 'a'\ngroup = ''\n", "group"),
        ("[[project]]\npath = 'a'\ndismissed_label = ' '\n", "dismissed_label"),
        ("[[project]]\npath = 'a'\ndismissed_label = 3\n", "dismissed_label"),
        ("[[project]]\npath = 'a'\nverified_label = ''\n", "verified_label"),
        ("[[project]]\npath = 'a'\nverified_label = ['v']\n", "verified_label"),
        ("[[project]]\npath = 'a'\npoll_seconds = 0\n", "poll_seconds"),
        ("port = 70000\n", "port"),
        ("[features]\npwa = 'yes'\n", "pwa must be true or false"),
        ("[features]\npwas = true\n", "no setting pwas"),
        ("features = true\n", r"\[features\] must be a table"),
        ("[[project]\n", "cannot read"),
    ],
)
def test_invalid_configs_are_rejected_with_a_reason(tmp_path, body, message):
    fake_repo(tmp_path, "a")
    fake_repo(tmp_path, "sqlite", mode="sqlite")
    with pytest.raises(RegistryError, match=message):
        load_config(write(tmp_path, body))


def test_server_mode_project_and_group(tmp_path):
    repo = tmp_path / "team"
    (repo / ".beads").mkdir(parents=True)
    (repo / ".beads" / "metadata.json").write_text(json.dumps({
        "backend": "dolt", "dolt_mode": "server", "dolt_server_port": 3399,
        "dolt_database": "team", "project_id": "pid-t"}), encoding="utf-8")
    fake_repo(tmp_path, "solo")
    cfg = load_config(write(tmp_path, '[[project]]\npath = "team"\ngroup = " Platform "\npoll_seconds = 2\n'
                                      '[[project]]\npath = "solo"\n'))
    team, solo = cfg.projects
    assert (team.mode, team.server, team.server_port, team.group, team.poll_seconds) == (
        "server", "127.0.0.1:3399/team", 3399, "Platform", 2.0)
    assert (solo.mode, solo.server, solo.group) == ("embedded", None, None)



@pytest.mark.parametrize("content, message", [
    ("port = 8765\n".encode("utf-16"), "not UTF-8"),
    (b"bd = 5\n", "bd must be"),
    (b"project = ['x']\n", r"use \[\[project\]\] tables"),
    (b"[[project]]\npath = 'listed'\n", "does not hold a JSON object"),
    (b"[[project]]\npath = 'utf16'\n", "cannot read"),
    (b"[[project]]\npath = 'a\\u0000b'\n", "cannot read|not a beads repo"),
])
def test_any_broken_file_is_a_registry_error(tmp_path, content, message):
    for name, meta in (("listed", b"[1]"), ("utf16", "{}".encode("utf-16"))):
        (tmp_path / name / ".beads").mkdir(parents=True)
        (tmp_path / name / ".beads" / "metadata.json").write_bytes(meta)
    cfg = tmp_path / "config.toml"
    cfg.write_bytes(content)
    with pytest.raises(RegistryError, match=message):
        load_config(cfg)
