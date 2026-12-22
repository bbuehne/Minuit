import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from minuit import bd as bdmod
from minuit.bd import BdError, BdRunner, dolt_environment, resolve_bd

PY = Path(sys.executable)


def py_runner(tmp_path: Path, code: str, timeout: float = 10) -> BdRunner:
    """A runner whose 'bd' is Python running `code` (the runner appends --readonly)."""
    script = tmp_path / "fake_bd.py"
    script.write_text(code, encoding="utf-8")

    class ScriptRunner(BdRunner):
        def run(self, *args):  # prepend the script path, keep the real run logic
            return super().run(str(script), *args)

    return ScriptRunner(tmp_path, bd=PY, timeout_s=timeout)


# -- finding bd -------------------------------------------------------------------


def test_configured_path_wins(tmp_path, monkeypatch):
    exe = tmp_path / "bd.exe"
    exe.write_bytes(b"")
    monkeypatch.setenv("MINUIT_BD", str(tmp_path / "other.exe"))
    assert resolve_bd(exe) == exe


def test_env_path_used_when_not_configured(tmp_path, monkeypatch):
    exe = tmp_path / "bd.exe"
    exe.write_bytes(b"")
    monkeypatch.setenv("MINUIT_BD", str(exe))
    assert resolve_bd() == exe


def test_missing_configured_path_is_an_error(tmp_path):
    with pytest.raises(BdError, match="does not exist"):
        resolve_bd(tmp_path / "nope.exe")


def test_npm_wrapper_resolves_to_real_binary(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    wrapper = tmp_path / "bd.CMD"
    wrapper.write_text("@echo off")
    real = tmp_path / "node_modules" / "@beads" / "bd" / "bin" / "bd.exe"
    real.parent.mkdir(parents=True)
    real.write_bytes(b"")
    monkeypatch.setattr(shutil, "which", lambda name: str(wrapper))
    assert resolve_bd(windows=True) == real


def test_wrapper_without_binary_is_an_error(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / "bd.cmd"))
    with pytest.raises(BdError, match="wrapper"):
        resolve_bd(windows=True)


def test_windows_exe_on_path_is_used(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    exe = tmp_path / "bd.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(shutil, "which", lambda name: str(exe))
    assert resolve_bd(windows=True) == exe


# macOS and Linux: a native bd (Homebrew, the install script, go install) is a compiled
# program; npm's bd is a link to bin/bd.js, a node script, with the binary bin/bd beside it.

def test_native_bd_on_path_is_used_elsewhere(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    native = tmp_path / "bd"
    native.write_bytes(b"\x7fELF")
    monkeypatch.setattr(shutil, "which", lambda name: str(native))
    assert resolve_bd(windows=False) == native.resolve()


def test_npm_script_resolves_to_the_binary_beside_it_elsewhere(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    bin_dir = tmp_path / "lib" / "node_modules" / "@beads" / "bd" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "bd.js").write_text("#!/usr/bin/env node\n", encoding="utf-8")
    (bin_dir / "bd").write_bytes(b"\xcf\xfa\xed\xfe")  # Mach-O
    monkeypatch.setattr(shutil, "which", lambda name: str(bin_dir / "bd.js"))
    assert resolve_bd(windows=False) == (bin_dir / "bd").resolve()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_npm_link_on_path_is_followed(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    bin_dir = tmp_path / "lib" / "node_modules" / "@beads" / "bd" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "bd.js").write_text("#!/usr/bin/env node\n", encoding="utf-8")
    (bin_dir / "bd").write_bytes(b"\x7fELF")
    link = tmp_path / "bin" / "bd"
    link.parent.mkdir()
    link.symlink_to(bin_dir / "bd.js")
    monkeypatch.setattr(shutil, "which", lambda name: str(link))
    assert resolve_bd(windows=False) == (bin_dir / "bd").resolve()


def test_script_without_binary_is_an_error_elsewhere(tmp_path, monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    script = tmp_path / "bd"
    script.write_text("#!/bin/sh\nexec something\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: str(script))
    with pytest.raises(BdError, match="is a script"):
        resolve_bd(windows=False)


def test_bd_not_on_path_is_an_error(monkeypatch):
    monkeypatch.delenv("MINUIT_BD", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(BdError, match="not found on PATH"):
        resolve_bd()


# -- running bd -------------------------------------------------------------------


def test_readonly_is_always_passed(tmp_path):
    r = py_runner(tmp_path, "import sys; print(sys.argv[1:])")
    assert r.run("list", "--all").strip() == "['list', '--all', '--readonly']"


def test_timeout_kills_and_raises(tmp_path):
    r = py_runner(tmp_path, "import time; time.sleep(30)", timeout=0.5)
    with pytest.raises(BdError, match="timed out"):
        r.run("ready")


def test_failure_reports_exit_code_and_stderr(tmp_path):
    r = py_runner(tmp_path, "import sys; sys.stderr.write('Error: no beads database found'); sys.exit(1)")
    with pytest.raises(BdError, match=r"exit 1\): Error: no beads database found"):
        r.run("ready")


def test_non_utf8_output_is_an_error(tmp_path):
    r = py_runner(tmp_path, "import sys; sys.stdout.buffer.write(b'\\xff\\xfe[ ]')")
    with pytest.raises(BdError, match="not UTF-8"):
        r.run("ready")


def test_utf8_output_is_decoded(tmp_path):
    r = py_runner(tmp_path, "import sys; sys.stdout.buffer.write('[{\"id\": \"a\", \"title\": \"caf\\u00e9 \\u2014 \\u2713\"}]'.encode())")
    assert r.run_json_list("list")[0]["title"] == "café — ✓"


@pytest.mark.parametrize(("printed", "expected"), [("null", []), ("[]", [])])
def test_empty_results(tmp_path, printed, expected):
    assert py_runner(tmp_path, f"print('{printed}')").run_json_list("ready") == expected


@pytest.mark.parametrize("printed", ["not json", '{"id": "a"}', '[{"title": "no id"}]'])
def test_unexpected_json_is_an_error(tmp_path, printed):
    with pytest.raises(BdError):
        py_runner(tmp_path, f"print({printed!r})").run_json_list("ready")


# -- against the real bd ------------------------------------------------------------


def real_bd() -> Path | None:
    try:
        return resolve_bd()
    except BdError:
        return None


@pytest.fixture(scope="module")
def beads_repo(tmp_path_factory):
    bd = real_bd()
    if bd is None:
        pytest.skip("bd is not installed")
    repo = tmp_path_factory.mktemp("beads")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run([str(bd), "init", "--non-interactive", "--prefix", "t"], cwd=repo, check=True,
                   capture_output=True)
    subprocess.run([str(bd), "create", "First task", "-t", "task"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.integration
def test_snapshot_from_real_bd(beads_repo):
    snap = BdRunner(beads_repo).snapshot()
    # Whichever bd is installed: CI also tries newer ones (real-bd.yml).
    said = subprocess.run([str(resolve_bd()), "version"], capture_output=True, encoding="utf-8", check=True).stdout
    assert snap.bd_version and snap.bd_version in said
    assert [i["title"] for i in snap.issues] == ["First task"]
    assert snap.ready_ids == {snap.issues[0]["id"]} and snap.blocked == []


@pytest.mark.integration
def test_readonly_flag_blocks_writes_in_real_bd(beads_repo):
    runner = BdRunner(beads_repo)
    with pytest.raises(BdError):
        runner.run("create", "Should not exist")
    assert len(runner.snapshot().issues) == 1


def test_minuits_bd_sends_no_metrics_unless_asked(monkeypatch):
    from minuit.bd import bd_environment
    monkeypatch.delenv("MINUIT_BD_METRICS", raising=False)
    monkeypatch.delenv("BD_DISABLE_METRICS", raising=False)
    env = bd_environment()
    assert env["BD_DISABLE_METRICS"] == "1" and env["GIT_TERMINAL_PROMPT"] == "0"
    monkeypatch.setenv("MINUIT_BD_METRICS", "1")
    assert "BD_DISABLE_METRICS" not in bd_environment()


# -- statuses bd counts as done (minuit-gu1) -------------------------------------------


def test_done_statuses_include_custom_done_ones(tmp_path):
    out = ('{"built_in_statuses": [{"name": "open", "category": "active"}, {"name": "closed", "category": "done"}],'
           ' "custom_statuses": [{"name": "wontfix", "category": "done"}, {"name": "review", "category": "wip"}]}')
    runner = py_runner(tmp_path, f"print({out!r})")
    assert runner.done_statuses() == ("closed", "wontfix")


@pytest.mark.parametrize("code", ["import sys; sys.exit(1)", "print('not json')", "print('[]')"])
def test_done_statuses_fall_back_to_closed(tmp_path, code):
    assert py_runner(tmp_path, code).done_statuses() == ("closed",)


@pytest.mark.integration
def test_custom_done_status_from_real_bd(tmp_path):
    bd = real_bd()
    if bd is None:
        pytest.skip("bd is not installed")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    run = lambda *a: subprocess.run([str(bd), *a], cwd=tmp_path, check=True, capture_output=True)
    run("init", "--non-interactive", "--prefix", "t")
    run("config", "set", "status.custom", "wontfix:done")
    snap = BdRunner(tmp_path).snapshot()
    assert snap.done_statuses == ("closed", "wontfix")


def test_the_version_is_asked_once_per_bd_exe(tmp_path, monkeypatch):
    monkeypatch.setattr(bdmod, "_VERSIONS", {})
    count = tmp_path / "count"
    runner = py_runner(tmp_path, f"""
import pathlib
p = pathlib.Path({str(count)!r})
p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))
print("bd version 9.9.9 (test)")
""")
    assert runner.version() == "9.9.9" and runner.version() == "9.9.9"
    assert count.read_text() == "1"
    bdmod._VERSIONS.clear()  # as when bd.exe changes: its size or modified time is a new key
    assert runner.version() == "9.9.9" and count.read_text() == "2"


def test_statuses_are_asked_again_only_when_needed(tmp_path, monkeypatch):
    """minuit-fc1: first snapshot, a status the last answer didn't list, or after
    STATUSES_MAX_AGE_S; otherwise the last answer is reused."""
    runner = BdRunner(tmp_path, tmp_path / "bd.exe")
    issues = [{"id": "a", "status": "open"}, {"id": "b", "status": "closed"}]
    custom = []
    asked = []

    def run_json(*args):
        assert args == ("statuses",)
        asked.append(1)
        return {"built_in_statuses": [{"name": n, "category": c} for n, c in
                                      (("open", "active"), ("closed", "done"))],
                **({"custom_statuses": custom} if custom else {})}

    monkeypatch.setattr(runner, "run_json", run_json)
    monkeypatch.setattr(runner, "run_json_list", lambda *a: issues if a[0] == "list" else [])
    monkeypatch.setattr(runner, "version", lambda: "1.2.2")
    clock = [1000.0]
    monkeypatch.setattr(bdmod.time, "monotonic", lambda: clock[0])

    assert runner.snapshot().done_statuses == ("closed",) and len(asked) == 1
    assert runner.snapshot().done_statuses == ("closed",) and len(asked) == 1  # reused

    custom.append({"name": "wontfix", "category": "done"})
    issues.append({"id": "c", "status": "wontfix"})  # a status the last answer didn't list
    assert runner.snapshot().done_statuses == ("closed", "wontfix") and len(asked) == 2
    runner.snapshot()
    assert len(asked) == 2

    issues.append({"id": "d", "status": "odd"})  # in use but never listed by bd: asked once, then known
    runner.snapshot()
    runner.snapshot()
    assert len(asked) == 3

    custom[0]["category"] = "frozen"  # a category change is seen at the latest after the max age
    clock[0] += bdmod.STATUSES_MAX_AGE_S + 1
    assert runner.snapshot().done_statuses == ("closed",) and len(asked) == 4


def test_minuits_own_dolt_sends_no_usage_metrics(tmp_path):
    env = dolt_environment(tmp_path / ".dolt-settings")
    assert env["DOLT_ROOT_PATH"] == str(tmp_path / ".dolt-settings") and env["GIT_TERMINAL_PROMPT"] == "0"
    settings = json.loads((tmp_path / ".dolt-settings/.dolt/config_global.json").read_text(encoding="utf-8"))
    assert settings == {"metrics.disabled": "true", "versioncheck.disabled": "true"}


@pytest.mark.integration
def test_real_dolt_records_no_usage_events_under_minuits_settings(tmp_path):
    dolt = shutil.which("dolt")
    if dolt is None:
        pytest.skip("dolt is not installed")
    (tmp_path / "db").mkdir()
    out = subprocess.run([dolt, "sql", "-r", "json", "-q", "select 1 as a"], cwd=tmp_path / "db",
                         env=dolt_environment(tmp_path / "s"), capture_output=True, check=True, timeout=60)
    assert json.loads(out.stdout)["rows"] == [{"a": 1}]
    assert not list(tmp_path.rglob("*.devts"))
