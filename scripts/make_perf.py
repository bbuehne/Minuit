"""Build large beads repos with real bd, for checking Minuit's performance target
(design.md, Performance and freshness: 10 projects x 2,000 issues; bead minuit-51c).

Usage: uv run python scripts/make_perf.py <work-dir> [projects=10] [issues=2000]

Each project is a fresh git repo under <work-dir>/perf-NN with its own bd prefix,
filled with `bd import` from generated JSONL: epics of about 50 children, blocking
chains between siblings and between epics, a mix of statuses (about 60% closed),
labels, and created and closed times spread over the last 120 days. It also writes
<work-dir>/config.toml registering every project, for a scratch MINUIT_HOME.
"""

import json
import os
import random
import shutil
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from minuit.bd import resolve_bd

BD = str(resolve_bd())
TYPES = ["task"] * 6 + ["bug"] * 2 + ["feature", "chore"]
LABELS = ["backend", "frontend", "docs", "infra", "tests", "ux"]
WORDS = ["parser", "cache", "index", "sync", "export", "layout", "render", "queue", "retry", "token", "schema",
         "search", "filter", "graph", "worker", "report", "config", "upgrade", "install", "release"]


def issues_for(prefix: str, count: int, rng: random.Random) -> list[dict]:
    now = datetime.now(UTC)
    out: list[dict] = []
    epics: list[str] = []
    per_epic = 50
    n = 0

    def stamp(days_ago: float) -> str:
        return (now - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")

    while n < count:
        e = len(epics) + 1
        epic_id = f"{prefix}-e{e}"
        epics.append(epic_id)
        age = 120 - e * 2.5
        epic_closed = e <= count // per_epic // 2
        epic = {"id": epic_id, "title": f"Milestone {e}: {rng.choice(WORDS)} {rng.choice(WORDS)}",
                "issue_type": "epic", "priority": 1, "status": "closed" if epic_closed else "open",
                "created_at": stamp(age), "updated_at": stamp(age - 10)}
        if epic_closed:
            epic["closed_at"] = stamp(age - 20)
        if len(epics) > 1 and rng.random() < 0.5:
            epic["dependencies"] = [{"issue_id": epic_id, "depends_on_id": epics[-2], "type": "blocks"}]
        out.append(epic)
        n += 1
        siblings: list[str] = []
        for c in range(1, per_epic):
            if n >= count:
                break
            cid = f"{epic_id}.{c}"
            created = age - rng.uniform(0, 15)
            roll = rng.random()
            status = ("closed" if epic_closed or roll < 0.45 else "in_progress" if roll < 0.52
                      else "deferred" if roll < 0.55 else "open")
            issue = {
                "id": cid, "title": f"{rng.choice(WORDS).capitalize()} {rng.choice(WORDS)} {rng.choice(WORDS)} {c}",
                "description": " ".join(rng.choice(WORDS) for _ in range(rng.randint(10, 60))),
                "issue_type": rng.choice(TYPES), "priority": rng.randint(0, 4), "status": status,
                "labels": rng.sample(LABELS, rng.randint(0, 2)),
                "assignee": rng.choice([None, "alice", "bob", f"general-purpose-{rng.randrange(16**6):06x}"]),
                "created_at": stamp(created), "updated_at": stamp(max(created - rng.uniform(0, 5), 0.01)),
                "dependencies": [{"issue_id": cid, "depends_on_id": epic_id, "type": "parent-child"}],
            }
            if status == "closed":
                issue["closed_at"] = stamp(max(created - rng.uniform(0.01, 10), 0.001))
                issue["close_reason"] = "done"
            if status == "in_progress":
                issue["started_at"] = stamp(max(created - rng.uniform(0, 3), 0.002))
            if siblings and rng.random() < 0.3:
                issue["dependencies"].append({"issue_id": cid, "depends_on_id": rng.choice(siblings[-5:]),
                                              "type": "blocks"})
            siblings.append(cid)
            out.append(issue)
            n += 1
    return out


def _writable_then_retry(func, path, _exc):
    """git marks its object files read-only, which Windows will not delete."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def build(work: Path, index: int, count: int) -> Path:
    prefix = f"perf{index:02d}"
    path = work / f"perf-{index:02d}"
    if path.exists():
        shutil.rmtree(path, onexc=_writable_then_retry)
    path.mkdir(parents=True)
    git = ["git", "-C", str(path)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "config", "user.email", "perf@example.invalid"], check=True)
    subprocess.run([*git, "config", "user.name", "Perf"], check=True)
    run = lambda *a, **kw: subprocess.run([BD, *a], cwd=path, capture_output=True, encoding="utf-8", **kw)
    p = run("init", "--non-interactive", "--prefix", prefix)
    if p.returncode:
        raise RuntimeError(f"bd init: {p.stderr.strip()}")
    lines = "\n".join(json.dumps(i) for i in issues_for(prefix, count, random.Random(index))) + "\n"
    p = run("import", "-", input=lines)
    if p.returncode:
        raise RuntimeError(f"bd import: {p.stderr.strip()}")
    return path


def main() -> None:
    work = Path(sys.argv[1]).resolve()
    projects = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 2000
    work.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(1, projects + 1):
        start = datetime.now()
        paths.append(build(work, i, count))
        print(f"perf-{i:02d}: {count} issues in {(datetime.now() - start).total_seconds():.1f} s", flush=True)
    config = "port = 8799\n\n" + "".join(f'[[project]]\npath = "{p.as_posix()}"\n\n' for p in paths)
    (work / "config.toml").write_text(config, encoding="utf-8")
    print(f"wrote {work / 'config.toml'}")


if __name__ == "__main__":
    main()
