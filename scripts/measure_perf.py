"""Measure a running Minuit against the performance target (design.md, Performance
and freshness; bead minuit-51c). Run it against a scratch Minuit over the projects
scripts/make_perf.py built, never against your own beads: it changes issues.

Usage: uv run python scripts/measure_perf.py <base-url> <work-dir> [rounds=5]

Prints, per page, the median and slowest of `rounds` loads; the time one bd refresh
(snapshot) takes per project; and change-to-browser latency: the time from a
`bd update` in a project to its event arriving on the live stream, first one project
at a time, then with every project changing at once.
"""

import http.client
import json
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from minuit.bd import BdRunner, resolve_bd

BD = str(resolve_bd())
BURSTS = 3
NEW_STATUS = "blocked"  # make_perf.py never sets it; flip() turns it back to open on the next run


def get(url: str) -> tuple[float, int, int]:
    start = time.perf_counter()
    with urllib.request.urlopen(url, timeout=120) as r:
        body = r.read()
        status = r.status
    return time.perf_counter() - start, status, len(body)


def wait_until_loaded(base: str, expected: int, timeout: float = 600) -> float:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        try:
            with urllib.request.urlopen(f"{base}/api/projects", timeout=30) as r:
                projects = json.load(r)
            if len(projects) >= expected and all(p["counts"].get("total") and not p["loading"] for p in projects):
                return time.perf_counter() - start
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit("Minuit did not load every project in time")


class Stream:
    """Reads /api/stream in a thread and notes when each (project, issue) event arrives."""

    def __init__(self, base: str):
        parts = urlsplit(base)
        self.conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=600)
        self.conn.request("GET", "/api/stream", headers={"Accept": "text/event-stream"})
        self.response = self.conn.getresponse()
        self.seen: dict[tuple[str, str], float] = {}
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for raw in self.response:
            line = raw.decode("utf-8").rstrip("\r\n")
            if not line.startswith("data:"):
                continue
            try:
                data = json.loads(line[5:])
            except ValueError:
                continue
            if data.get("type") == "events":
                now = time.perf_counter()
                with self.lock:
                    for e in data["events"]:
                        self.seen.setdefault((data["project"], e["issue_id"]), now)

    def wait(self, key: tuple[str, str], timeout: float = 60) -> float | None:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            with self.lock:
                if key in self.seen:
                    return self.seen.pop(key)
            time.sleep(0.01)
        return None


def flip(repo: Path, issue_id: str) -> str:
    """The status to set so the write is a real change, whatever an earlier run left."""
    out = subprocess.run([BD, "show", issue_id, "--json", "--readonly"], cwd=repo, check=True,
                         capture_output=True, encoding="utf-8").stdout
    data = json.loads(out)
    current = (data[0] if isinstance(data, list) else data).get("status")
    return "open" if current == NEW_STATUS else NEW_STATUS


def change(repo: Path, issue_id: str, status: str | None = None) -> tuple[float, float]:
    """Run a real bd write in a scratch project; returns when bd started and when it finished
    (the change is in the database from then on)."""
    status = status or flip(repo, issue_id)
    start = time.perf_counter()
    subprocess.run([BD, "update", issue_id, "--status", status], cwd=repo, check=True, capture_output=True)
    return start, time.perf_counter()


def report(label: str, start: float, done: float, arrived: float | None) -> float | None:
    if arrived is None:
        print(f"  {label}: not seen in 60 s")
        return None
    print(f"  {label}: {arrived - done:.2f} s after bd finished (bd took {done - start:.2f} s)")
    return arrived - done


def main() -> None:
    base, work = sys.argv[1].rstrip("/"), Path(sys.argv[2])
    rounds = int(sys.argv[3]) if len(sys.argv) > 3 else 5
    repos = sorted(p for p in work.glob("perf-*") if p.is_dir())
    slugs = [f"perf-{i + 1:02d}" for i in range(len(repos))]
    print(f"waiting for {len(repos)} projects to load...", flush=True)
    print(f"loaded after {wait_until_loaded(base, len(repos)):.1f} s")

    s0 = slugs[0]
    pages = {
        "overview": "/", "project": f"/p/{s0}", "board": f"/p/{s0}/board",
        "insights": f"/p/{s0}/insights", "issue": f"/p/{s0}/issues/perf01-e30.5",
        "explorer (epic)": f"/p/{s0}/explore/perf01-e30", "search": "/search?q=parser+cache",
        "people": "/people", "feed": "/feed", "settings": "/settings", "api/status": "/api/status",
    }
    print("\npage                 median    slowest   size")
    for name, path in pages.items():
        times = []
        for _ in range(rounds):
            t, status, size = get(base + path)
            if status != 200:
                raise SystemExit(f"{path}: {status}")
            times.append(t)
        print(f"{name:20} {statistics.median(times) * 1000:7.0f} ms {max(times) * 1000:7.0f} ms {size // 1024:5d} KB")

    print("\nbd refresh (snapshot) per project, one at a time:")
    snaps = []
    for repo in repos[:3]:
        runner = BdRunner(repo)
        start = time.perf_counter()
        snap = runner.snapshot()
        snaps.append(time.perf_counter() - start)
        print(f"  {repo.name}: {snaps[-1]:.2f} s for {len(snap.issues)} issues")

    stream = Stream(base)
    time.sleep(1)
    print("\nchange to browser, one project at a time:")
    lat = []
    for n in range(rounds):
        i = n % len(repos)
        with stream.lock:
            stream.seen.clear()
        issue = f"perf{i + 1:02d}-e35.{n + 2}"
        start, done = change(repos[i], issue)
        lat.append(report(f"{slugs[i]} {issue}", start, done, stream.wait((slugs[i], issue))))

    together = []
    for burst in range(BURSTS):
        print(f"\nchange to browser, every project at once (burst {burst + 1}):")
        with stream.lock:
            stream.seen.clear()  # a change can also report its linked issues; start clean
        times: dict[tuple[str, str], tuple[float, float]] = {}
        threads = []
        for i, repo in enumerate(repos):
            issue = f"perf{i + 1:02d}-e37.{burst + 2}"

            status = flip(repo, issue)

            def go(repo=repo, issue=issue, key=(slugs[i], issue), status=status, times=times):
                times[key] = change(repo, issue, status)

            threads.append(threading.Thread(target=go))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for key, (start, done) in sorted(times.items()):
            together.append(report(f"{key[0]} {key[1]}", start, done, stream.wait(key)))
        time.sleep(5)
    ok = [x for x in lat + together if x is not None]
    print(f"\nlatency: median {statistics.median(ok):.2f} s, slowest {max(ok):.2f} s, "
          f"missed {len(lat + together) - len(ok)}")


if __name__ == "__main__":
    main()
