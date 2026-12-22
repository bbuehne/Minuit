"""Build synthetic beads repos with real bd, then capture them as fixtures.

Usage: uv run python scripts/make_synthetic.py <work-dir> <fixtures-dir>

Each scenario is built in a fresh git repo under <work-dir> with bd's own
write commands, so the captured ready/blocked answers are bd's, not ours.
Issue titles name their role, and meta.json maps roles to the generated ids.
bd refuses to create a dependency cycle (even with --no-cycle-check), so cycle
tests use a hand-built graph instead of a bd fixture.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from capture_fixture import capture

from minuit.bd import resolve_bd

BD = str(resolve_bd())


class Repo:
    def __init__(self, path: Path):
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True)
        self.path = path
        self.ids: dict[str, str] = {}
        git = ["git", "-C", str(path)]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        subprocess.run([*git, "config", "user.email", "fixture@example.invalid"], check=True)
        subprocess.run([*git, "config", "user.name", "Fixture"], check=True)
        self.bd("init", "--non-interactive", "--prefix", "syn", json_out=False)

    def bd(self, *args: str, json_out: bool = True):
        cmd = [BD, *args, *(["--json"] if json_out else [])]
        p = subprocess.run(cmd, cwd=self.path, capture_output=True, encoding="utf-8")
        if p.returncode:
            raise RuntimeError(f"bd {' '.join(args)}: {p.stderr.strip()}")
        return json.loads(p.stdout) if json_out and p.stdout.strip() else None

    def new(self, role: str, kind: str = "task", parent: str | None = None, labels: str = "") -> str:
        args = ["create", role, "-t", kind, "-p", "2"]
        if parent:
            args += ["--parent", self.ids[parent]]
        if labels:
            args += ["-l", labels]
        self.ids[role] = self.bd(*args)["id"]
        return self.ids[role]

    def dep(self, issue: str, on: str, kind: str = "blocks", *extra: str) -> None:
        self.bd("dep", "add", self.ids[issue], self.ids[on], "--type", kind, *extra, json_out=False)

    def status(self, role: str, status: str) -> None:
        self.bd("update", self.ids[role], "--status", status, json_out=False)

    def close(self, role: str, reason: str = "done") -> None:
        self.bd("close", self.ids[role], "--reason", reason, json_out=False)


def graph_scenario(work: Path) -> Repo:
    r = Repo(work / "graph")
    # Epic-level blocking: milestone B waits on milestone A.
    r.new("epic-A", "epic")
    r.new("A1", parent="epic-A")
    r.new("A2", parent="epic-A")
    r.close("A2")
    r.new("epic-B", "epic")
    r.dep("epic-B", "epic-A")
    r.new("B1", parent="epic-B")
    r.new("B2-in-progress", parent="epic-B")
    r.status("B2-in-progress", "in_progress")
    r.new("B3-deferred", parent="epic-B")
    r.status("B3-deferred", "deferred")
    r.new("epic-B-sub", "epic", parent="epic-B")
    r.new("Bsub1", parent="epic-B-sub")
    # Multi-blocker dependent: target waits on four, one already closed.
    for x in ("X1", "X2", "X3", "X4"):
        r.new(x)
        r.dep("target", x) if "target" in r.ids else (r.new("target"), r.dep("target", x))
    r.close("X1")
    r.new("Y-single")
    r.dep("Y-single", "X2")
    # A chain for the critical path, plus a short side branch.
    for i in range(1, 5):
        r.new(f"P{i}")
        if i > 1:
            r.dep(f"P{i}", f"P{i-1}")
    r.new("Q-side")
    r.dep("P4", "Q-side")
    # Closed and deferred blockers.
    r.new("W-closed-blocker")
    r.dep("W-closed-blocker", "A2")
    r.new("D-deferred")
    r.status("D-deferred", "deferred")
    r.new("Z-waits-on-deferred")
    r.dep("Z-waits-on-deferred", "D-deferred")
    # Gate: a gate-labelled task waiting on milestone A's tasks.
    r.new("G-gate", labels="gate")
    r.dep("G-gate", "A1")
    r.dep("G-gate", "A2")
    # Every other link type, each from an otherwise-free issue to an open one,
    # to see which of them bd treats as blocking.
    r.new("link-target")
    for kind in ("discovered-from", "supersedes", "related", "tracks", "until", "caused-by", "validates", "relates-to"):
        r.new(f"via-{kind}")
        r.dep(f"via-{kind}", "link-target", kind)
    return r


def main(work: Path, fixtures: Path) -> None:
    for build, name in ((graph_scenario, "synthetic-graph"),):
        try:
            repo = build(work)
        except RuntimeError as exc:
            print(f"{name}: could not build: {exc}")
            continue
        capture(repo.path, fixtures / name)
        meta_path = fixtures / name / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["roles"] = repo.ids
        meta_path.write_text(json.dumps(meta, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
