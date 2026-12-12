"""Capture a beads repo's bd output as a test fixture.

Usage: uv run python scripts/capture_fixture.py <repo> <fixture-dir>

Writes issues.json, ready.json, blocked.json and meta.json from bd (read-only),
and copies .beads/interactions.jsonl. Retries if the Dolt manifest changes
while capturing, so the three bd answers describe the same moment.
"""

import json
import shutil
import sys
from pathlib import Path

from minuit.bd import BdRunner
from minuit.signals import manifest_hash


def capture(repo: Path, out: Path, attempts: int = 5) -> None:
    runner = BdRunner(repo)
    for _ in range(attempts):
        before = manifest_hash(repo)
        snap = runner.snapshot()
        if manifest_hash(repo) == before:
            break
    else:
        raise SystemExit(f"{repo} kept changing during {attempts} capture attempts; try again later")

    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("issues", snap.issues), ("ready", snap.ready), ("blocked", snap.blocked)):
        (out / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    interactions = repo / ".beads" / "interactions.jsonl"
    if interactions.exists():
        shutil.copyfile(interactions, out / "interactions.jsonl")
    meta = {"bd_version": snap.bd_version, "taken_at": snap.taken_at.isoformat(), "source": repo.name}
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    print(f"{out}: {len(snap.issues)} issues, {len(snap.ready)} ready, {len(snap.blocked)} blocked")


if __name__ == "__main__":
    capture(Path(sys.argv[1]), Path(sys.argv[2]))
