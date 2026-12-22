"""Runs live_update.test.mjs: how static/live.js retries and orders its updates."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_live_updates_in_the_page():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    done = subprocess.run([node, "--test", str(Path(__file__).with_name("live_update.test.mjs"))],
                          capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
