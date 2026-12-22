"""docs/configuration.md lists every setting Minuit reads (docs/documentation-plan.md).

The keys are taken from the source, not from a list kept here, so adding a
setting to registry.py, or a MINUIT_ variable anywhere, fails this test until
the page documents it.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "minuit"
DOC = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")


def config_keys() -> set[str]:
    source = (SRC / "registry.py").read_text(encoding="utf-8")
    keys = set(re.findall(r"""\b(?:entry|data|raw)\.get\(\s*["'](\w+)["']""", source))
    keys |= set(re.findall(r"""_seconds\(\s*entry,\s*["'](\w+)["']""", source))
    keys |= set(re.findall(r"""["'](\w+)["']\s+in\s+entry""", source))
    return keys


def env_vars() -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        found |= set(re.findall(r"""environ(?:\.get\(|\[)\s*["'](MINUIT_\w+)["']""", path.read_text(encoding="utf-8")))
    return found


def test_the_scan_finds_the_settings_it_should():
    # Guards the regexes: if the registry's style changes and they find nothing, say so.
    assert {"port", "bd", "project", "access", "path", "remote", "name", "group", "gate_label",
            "lane_prefixes", "stale_minutes", "poll_seconds", "pull_seconds",
            "team_domain", "audience"} <= config_keys()
    assert {"MINUIT_HOME", "MINUIT_CONFIG", "MINUIT_PORT", "MINUIT_BD", "MINUIT_BD_METRICS"} <= env_vars()


def test_every_config_key_is_documented():
    missing = sorted(k for k in config_keys() if f"`{k}`" not in DOC and f"[{k}]" not in DOC and f"[[{k}]]" not in DOC)
    assert not missing, f"docs/configuration.md does not document: {missing}"


def test_every_environment_variable_is_documented():
    missing = sorted(v for v in env_vars() if f"`{v}`" not in DOC)
    assert not missing, f"docs/configuration.md does not document: {missing}"


def test_documented_defaults_match_the_code():
    from minuit import registry

    assert f"Default: `{registry.DEFAULT_PORT}`" in DOC
    assert f"Default: `{registry.DEFAULT_STALE_MINUTES}`" in DOC
    assert f"Default: `{registry.DEFAULT_POLL_SECONDS:g}`" in DOC
    assert f"Default: `{registry.DEFAULT_PULL_SECONDS:g}`" in DOC


def test_the_example_loads():
    """The page's complete example is valid TOML with the shape the registry expects."""
    import tomllib

    example = re.search(r"## A complete example\s+```toml\n(.*?)```", DOC, re.DOTALL).group(1)
    data = tomllib.loads(example)
    assert data["port"] == 8765 and len(data["project"]) == 2 and set(data["auth"]) == {"provider", "required", "team_domain", "audience"}
    assert set(data).union(*map(set, data["project"]), data["auth"], data["features"]) <= config_keys()
