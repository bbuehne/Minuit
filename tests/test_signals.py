"""The change signal: the embedded Dolt manifest's bytes."""

from pathlib import Path

import pytest

from minuit import signals


def repo_with_manifest(tmp_path: Path, content: bytes = b"m1") -> Path:
    manifest = tmp_path / ".beads" / "embeddeddolt" / "db" / ".dolt" / "noms" / "manifest"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(content)
    return tmp_path


def test_a_manifest_busy_for_a_moment_is_read_again(tmp_path, monkeypatch):
    repo = repo_with_manifest(tmp_path)
    expected = signals.manifest_hash(repo)
    real, calls = Path.read_bytes, []

    def busy_twice(self):
        calls.append(self)
        if len(calls) <= 2:
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", busy_twice)
    monkeypatch.setattr(signals, "BUSY_WAIT", 0)
    assert signals.manifest_hash(repo) == expected and len(calls) == 3


def test_a_manifest_that_stays_busy_is_an_error(tmp_path, monkeypatch):
    repo = repo_with_manifest(tmp_path)

    def busy(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_bytes", busy)
    monkeypatch.setattr(signals, "BUSY_WAIT", 0)
    with pytest.raises(PermissionError):
        signals.manifest_hash(repo)


def test_other_read_errors_are_not_retried(tmp_path):
    with pytest.raises(signals.SignalError):
        signals.manifest_hash(tmp_path)  # no manifest at all
