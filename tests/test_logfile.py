"""The log file in Minuit's folder (minuit.logfile)."""

import logging

import pytest

import minuit
from minuit import logfile


@pytest.fixture
def root():
    """The root logger, put back as it was."""
    log = logging.getLogger()
    handlers, level = list(log.handlers), log.level
    log.setLevel(logging.INFO)
    yield log
    for h in [h for h in log.handlers if h not in handlers]:
        log.removeHandler(h)
        h.close()
    log.setLevel(level)


def test_the_log_holds_warnings_but_not_page_requests(tmp_path, root):
    path = logfile.add(tmp_path / "home")
    logging.getLogger("minuit.monitor").warning("refresh failed: caf\u00e9")
    logging.getLogger("uvicorn.error").error("address in use")
    logging.getLogger("uvicorn.access").info("GET /search?q=private")
    text = path.read_text(encoding="utf-8")
    assert "refresh failed: caf\u00e9" in text and "address in use" in text and "private" not in text


def test_the_log_stays_small(tmp_path, root, monkeypatch):
    monkeypatch.setattr(logfile, "MAX_BYTES", 500)
    path = logfile.add(tmp_path)
    for n in range(100):
        logging.getLogger("minuit").info("line %d", n)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["minuit.log", *(f"minuit.log.{i}" for i in (1, 2, 3))]
    assert "line 99" in path.read_text(encoding="utf-8")


def test_a_file_that_cannot_be_rotated_loses_no_lines(tmp_path, root, monkeypatch):
    monkeypatch.setattr(logfile, "MAX_BYTES", 300)

    def in_use(self, source, dest):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(logfile.LogFile, "rotate", in_use)
    path = logfile.add(tmp_path)
    for n in range(50):
        logging.getLogger("minuit").info("line %d", n)
    text = path.read_text(encoding="utf-8")
    assert all(f"line {n}\n" in text for n in range(50))


def test_a_log_that_cannot_be_written_does_not_stop_minuit(tmp_path, root, caplog):
    (tmp_path / "home").write_text("a file, not a folder", encoding="utf-8")
    assert logfile.add(tmp_path / "home") is None
    assert "no log file" in caplog.text


def test_why_minuit_did_not_start_is_in_the_log(tmp_path, root, monkeypatch):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path))
    monkeypatch.delenv("MINUIT_CONFIG", raising=False)
    monkeypatch.setenv("MINUIT_PORT", "abc")
    with pytest.raises(SystemExit):
        minuit.main()
    assert "MINUIT_PORT must be a number" in (tmp_path / "minuit.log").read_text(encoding="utf-8")
