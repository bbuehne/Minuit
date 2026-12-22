"""A time limit covers everything a program starts (minuit-til)."""

import subprocess
import sys
import time

import pytest

from minuit import process
from minuit.bd import BdError, BdRunner

# Starts a helper that shares its output and keeps writing to a file, as bd starts git.
HELPER = ("import sys, time\n"
          "while True:\n"
          "    open(sys.argv[1], 'a').write('x')\n"
          "    time.sleep(0.05)\n")
PARENT = ("import subprocess, sys, time\n"
          "subprocess.Popen([sys.executable, '-c', sys.argv[2], sys.argv[1]])\n"
          "print('started', flush=True)\n"
          "time.sleep(float(sys.argv[3]))\n")


def command(beat, parent_s: float) -> list[str]:
    return [sys.executable, "-c", PARENT, str(beat), HELPER, str(parent_s)]


def assert_ended(beat) -> None:
    assert beat.exists(), "the helper never ran, so this test shows nothing"
    time.sleep(0.3)
    size = beat.stat().st_size
    time.sleep(0.5)
    assert beat.stat().st_size == size, "the helper is still running"


@pytest.mark.parametrize("parent_s", [60, 0], ids=["both hang", "only the helper hangs"])
def test_the_limit_ends_helpers_too(tmp_path, parent_s):
    beat = tmp_path / "beat"
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        process.run(command(beat, parent_s), timeout_s=3)
    assert time.monotonic() - began < 3 + process.AFTER_KILL_S
    assert_ended(beat)


def test_a_finished_program_keeps_its_output_and_exit_code(tmp_path):
    out = process.run([sys.executable, "-c", ("import os, sys; print(os.getcwd()); print('no', file=sys.stderr); "
                                             "sys.exit(3 if sys.stdin.read() == '' else 4)")],
                      cwd=tmp_path, timeout_s=30)
    assert out.returncode == 3 and out.stderr.strip() == b"no"
    assert out.stdout.decode().strip().lower().endswith(tmp_path.name.lower())


def test_more_output_than_a_pipe_holds(tmp_path):
    out = process.run([sys.executable, "-c", "print('y' * 3_000_000)"], timeout_s=30)
    assert len(out.stdout.strip()) == 3_000_000


def test_a_program_that_is_not_there(tmp_path):
    with pytest.raises(OSError):
        process.run([str(tmp_path / "nothing.exe")], timeout_s=5)


def test_a_helper_left_on_purpose_survives_a_normal_run(tmp_path):
    """bd may start a server that others go on using. Its output is its own, so nothing waits for it."""
    beat = tmp_path / "beat"
    brief = HELPER.replace("while True", "for _ in range(40)")
    parent = PARENT.replace("sys.argv[1]])", "sys.argv[1]], stdin=subprocess.DEVNULL, "
                            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)")
    out = process.run([sys.executable, "-c", parent, str(beat), brief, "0"], timeout_s=30)
    assert out.returncode == 0
    deadline = time.monotonic() + 10
    while not (beat.exists() and beat.stat().st_size == 40):
        assert time.monotonic() < deadline, "the helper was stopped"
        time.sleep(0.05)


def test_bd_stops_at_its_limit_with_a_hanging_helper(tmp_path, monkeypatch):
    beat = tmp_path / "beat"
    real = process.run
    monkeypatch.setattr(process, "run", lambda cmd, **kw: real(command(beat, 60), **kw))
    began = time.monotonic()
    with pytest.raises(BdError, match="timed out after 3s"):
        BdRunner(tmp_path, tmp_path / "bd.exe", timeout_s=3).run("list")
    assert time.monotonic() - began < 8
    assert_ended(beat)
