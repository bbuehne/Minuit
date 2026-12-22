"""Run bd (the beads CLI) read-only and parse its JSON output.

Every call passes --readonly, so bd itself refuses writes. The one exception is
a team mirror (docs/design.md, Git-synced team mirrors): a copy of a team's
beads that Minuit made itself under its own mirrors folder, which it sets up
with `bd init --remote` and keeps current with `bd dolt pull`. Those two
commands refuse to run anywhere else, so no one's own repo is ever written. bd is started as
bd.exe directly, never through the npm wrapper (bd.cmd -> node -> bd.exe; bd -> bd.js -> bd elsewhere),
because killing the wrapper on a timeout can leave bd.exe running and holding
the embedded Dolt lock that agents need (docs/design.md, Gotchas). Whatever bd
starts itself (git, dolt) ends with it at the time limit (process.py).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minuit import process

# The bd versions the integration tests run with on every change (.github/workflows/real-bd.yml).
TESTED_BD_VERSIONS = ("1.2.2", "1.4.2")

DEFAULT_TIMEOUT_S = 30.0
MIRROR_TIMEOUT_S = 300.0  # a first fetch of a team's history can take a while
REMOTE_CHECK_TIMEOUT_S = 60.0
# `bd statuses` is asked again after this long at the latest; sooner when an issue shows
# a status its last answer didn't list (minuit-fc1).
STATUSES_MAX_AGE_S = 600.0
DOLT_SETTINGS = ".dolt-settings"  # in the mirrors folder; a mirror's own folder never starts with a dot


def check_git_remote(remote: str) -> None:
    """Before a mirror's first `bd init --remote`: can git read the remote, and does it
    hold beads data (refs/dolt/data)? bd 1.2.2 hangs, saying nothing, on a remote
    without Dolt data until Minuit's timeout (minuit-ddx), so a wrong address would
    cost five minutes a try and end in "timed out". Read-only: `git ls-remote`.
    Only for git remotes ("git+..."); other Dolt remotes are left to bd.
    """
    if not remote.startswith("git+"):
        return
    url = remote[len("git+"):]
    git = shutil.which("git")
    if git is None:
        return  # bd says so itself
    try:
        proc = process.run([git, "ls-remote", url, "refs/dolt/data"], timeout_s=REMOTE_CHECK_TIMEOUT_S,
                           env=bd_environment())
    except subprocess.TimeoutExpired as exc:
        raise BdError(f"git could not reach {remote} within {REMOTE_CHECK_TIMEOUT_S:g}s") from exc
    except OSError:
        return
    if proc.returncode != 0:
        lines = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise BdError(f"git cannot read {remote}: {lines[-1] if lines else f'exit {proc.returncode}'}")
    if not proc.stdout.strip():
        raise BdError(f"{remote} has no beads data (its git repository has no refs/dolt/data). "
                      "Check the address, or ask the team to run bd dolt push there first.")

# On Windows the npm package keeps the real binary here, relative to the wrapper's folder.
# On macOS and Linux npm links bd to the package's bin/bd.js, and the binary is bin/bd beside it.
_NPM_BINARY = Path("node_modules") / "@beads" / "bd" / "bin" / "bd.exe"


class BdError(Exception):
    """bd could not be run, failed, timed out, or printed something unparseable."""


def resolve_bd(configured: str | os.PathLike[str] | None = None, *, windows: bool = os.name == "nt") -> Path:
    """Find the bd executable to run.

    Order: the configured path, then $MINUIT_BD, then bd on PATH. When PATH
    finds the npm wrapper, the real binary it would start is used instead
    (bd.exe on Windows, bin/bd beside bin/bd.js elsewhere).
    """
    explicit = configured or os.environ.get("MINUIT_BD")
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise BdError(f"configured bd path does not exist: {path}")
        return path

    found = shutil.which("bd")
    if found is None:
        raise BdError("bd was not found on PATH; set MINUIT_BD to the bd executable")
    path = Path(found)
    if windows:
        if path.suffix.lower() == ".exe":
            return path
        real = path.parent / _NPM_BINARY
        if real.is_file():
            return real
        raise BdError(
            f"bd on PATH is a wrapper ({path}) and its bd.exe was not found at {real}; "
            "set MINUIT_BD to the bd executable"
        )
    real = path.resolve()  # Homebrew and npm put a link on PATH
    if not _is_script(real):
        return real
    beside = real.parent / "bd"
    if beside != real and beside.is_file() and not _is_script(beside):
        return beside
    raise BdError(
        f"bd on PATH is a script ({real}) and the bd binary it starts was not found at {beside}; "
        "set MINUIT_BD to the bd executable"
    )


def _is_script(path: Path) -> bool:
    """A file that starts with #! (a node or shell wrapper), not a compiled program."""
    try:
        with path.open("rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False


def bd_environment() -> dict[str, str]:
    """The environment for the bd that Minuit starts.

    - GIT_TERMINAL_PROMPT=0: git must fail rather than wait for a password.
    - GCM_INTERACTIVE=never: nor may Git Credential Manager open a sign-in window
      from a Minuit running in the background; a saved sign-in is still used.
    - BD_DISABLE_METRICS=1: bd sends usage metrics by default, from a detached
      `bd send-metrics` after each command (verified 2026-12-11, bd 1.2.2).
      Minuit's polling is not anyone's usage, so its own calls send none,
      unless MINUIT_BD_METRICS=1. The user's own bd use is unaffected.
    """
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    if os.environ.get("MINUIT_BD_METRICS") != "1":
        env["BD_DISABLE_METRICS"] = "1"
    return env


def dolt_environment(settings: Path) -> dict[str, str]:
    """The environment for the dolt that Minuit runs itself: no usage metrics and no check for a
    newer version. Dolt has no switch for that on one command (DOLT_DISABLE_EVENT_FLUSH only puts
    the sending off until the person's own next command; verified 2026-12-21, dolt 2.8.4), so
    Minuit points it at a settings folder of its own. The person's own dolt is unaffected."""
    file = settings / ".dolt" / "config_global.json"
    if not file.is_file():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"metrics.disabled": "true", "versioncheck.disabled": "true"}), encoding="utf-8")
    return {**bd_environment(), "DOLT_ROOT_PATH": str(settings)}


# bd 1.3 stopped writing interactions.jsonl by default, gave its events table ids that no
# longer sort by time, and added `bd history <id> --events` (docs/design.md, Names with bd 1.3).
HISTORY_SINCE = (1, 3)
HISTORY_WORKERS = 5
HISTORY_SQL_IDS = 200  # issue ids per query, well inside Windows' command line limit
ISSUE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def keeps_history(version: str) -> bool:
    """Whether this bd has `bd history --events`. A version that can't be read counts as old."""
    m = re.match(r"v?(\d+)\.(\d+)", version)
    return m is not None and (int(m[1]), int(m[2])) >= HISTORY_SINCE


EVENT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class RawSnapshot:
    """bd's own answers for one project at one moment, exactly as parsed."""

    issues: list[dict[str, Any]]
    ready: list[dict[str, Any]]
    blocked: list[dict[str, Any]]
    bd_version: str
    taken_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Statuses bd counts as done: `closed` plus any custom done-category ones.
    done_statuses: tuple[str, ...] = ("closed",)

    @property
    def ready_ids(self) -> set[str]:
        return {i["id"] for i in self.ready}

    @property
    def blocked_ids(self) -> set[str]:
        return {i["id"] for i in self.blocked}


_VERSIONS: dict[tuple[str, int, int], str] = {}  # bd.exe (path, mtime, size) -> its version


def _exe_key(bd: Path) -> tuple[str, int, int] | None:
    try:
        st = Path(bd).stat()
    except OSError:
        return None
    return str(Path(bd).resolve()), st.st_mtime_ns, st.st_size


class BdRunner:
    """Runs read-only bd commands in one repository."""

    def __init__(self, repo: Path, bd: Path | None = None, timeout_s: float = DEFAULT_TIMEOUT_S,
                 mirror_root: Path | None = None):
        self.repo = Path(repo)
        self.bd = bd if bd is not None else resolve_bd()
        self.timeout_s = timeout_s
        self.mirror_root = mirror_root  # set only for a team mirror Minuit owns
        # The last `bd statuses` answer: (done statuses, every status it listed or None
        # when it couldn't be read, when it was asked). See snapshot().
        self._statuses: tuple[tuple[str, ...], frozenset[str] | None, float] | None = None

    def run(self, *args: str) -> str:
        """Run `bd <args> --readonly` in the repo and return stdout as text."""
        return self._exec([*args, "--readonly"], self.timeout_s)

    # -- a team mirror Minuit owns: the only writing commands -------------------------

    def _mirror_guard(self) -> Path:
        """Minuit's mirrors folder, once sure this repo is inside it."""
        if self.mirror_root is None:
            raise BdError("bd may write only in a mirror Minuit made itself")
        root, repo = Path(self.mirror_root).resolve(), self.repo.resolve()
        if repo == root or root not in repo.parents:
            raise BdError(f"{repo} is not inside Minuit's mirrors folder {root}; refusing to write there")
        return root

    def mirror_init(self, remote: str) -> None:
        """Make the mirror: an empty folder gets the team's beads from its Dolt remote."""
        self._mirror_guard()
        if (self.repo / ".beads" / "metadata.json").exists():
            raise BdError(f"{self.repo} already has beads; refusing to initialise over it")
        check_git_remote(remote)
        # Anything else here is a half-made mirror from a failed try: Minuit's own folder.
        self._remove_mirror_folder()
        self.repo.mkdir(parents=True)
        try:
            self._exec(["init", "--non-interactive", "--remote", remote, "--skip-agents", "--skip-hooks"],
                       MIRROR_TIMEOUT_S)
        except BdError:
            self._remove_mirror_folder()  # so the next try starts clean
            raise

    def _remove_mirror_folder(self) -> None:
        self._mirror_guard()
        if not self.repo.exists():
            return

        def writable_then_retry(func, path, *_):  # git's object files are read-only on Windows
            os.chmod(path, stat.S_IWRITE)
            func(path)

        if sys.version_info >= (3, 12):
            shutil.rmtree(self.repo, onexc=writable_then_retry)
        else:  # pragma: no cover - 3.11
            shutil.rmtree(self.repo, onerror=writable_then_retry)

    def mirror_pull(self) -> None:
        """Bring the mirror up to date with the team's Dolt remote. Never pushes."""
        self._mirror_guard()
        self._exec(["dolt", "pull"], MIRROR_TIMEOUT_S)

    def _exec(self, args: list[str], timeout_s: float) -> str:
        cmd = [str(self.bd), *args]
        try:
            # No input (git must fail rather than wait for a password), no window, and at the
            # time limit everything bd started ends with it.
            proc = process.run(cmd, cwd=self.repo, timeout_s=timeout_s, env=bd_environment())
        except subprocess.TimeoutExpired as exc:
            raise BdError(f"bd {' '.join(args)} timed out after {timeout_s:g}s") from exc
        except OSError as exc:
            raise BdError(f"could not start bd: {exc}") from exc

        try:
            stdout = proc.stdout.decode("utf-8")
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        except UnicodeDecodeError as exc:
            raise BdError(f"bd {' '.join(args)} printed output that is not UTF-8") from exc
        if proc.returncode != 0:
            raise BdError(f"bd {' '.join(args)} failed (exit {proc.returncode}): {stderr}")
        return stdout

    def run_json(self, *args: str) -> Any:
        out = self.run(*args, "--json")
        try:
            return json.loads(out)
        except json.JSONDecodeError as exc:
            raise BdError(f"bd {' '.join(args)} --json did not print valid JSON: {exc}") from exc

    def run_json_list(self, *args: str) -> list[dict[str, Any]]:
        data = self.run_json(*args)
        if data is None:  # bd prints null for an empty result in some versions
            return []
        if not isinstance(data, list) or not all(isinstance(x, dict) and "id" in x for x in data):
            raise BdError(f"bd {' '.join(args)} --json did not print a list of issues")
        return data

    def version(self) -> str:
        """bd's version. Asked once per bd.exe (path, size and modified time), not on every
        refresh: at 10 projects changing at once that is 10 fewer bd processes competing
        for the CPU (minuit-51c). An updated bd.exe is a new key, so it is asked again."""
        key = _exe_key(self.bd)
        if key is not None and key in _VERSIONS:
            return _VERSIONS[key]
        out = self.run("version")
        match = re.search(r"bd version (\S+)", out)
        if not match:
            raise BdError(f"could not read the bd version from: {out.strip()[:100]}")
        if key is not None:
            _VERSIONS[key] = match.group(1)
        return match.group(1)

    def snapshot(self) -> RawSnapshot:
        """Ask bd for everything a refresh needs. Raises BdError; never returns half a snapshot.

        The reads run at the same time: about twice as fast as one after
        another, which keeps a change's trip to the browser short when the
        computer is busy (minuit-1oh). Concurrent --readonly reads of one
        embedded database were verified with bd 1.2.2 (docs/design.md). A write
        landing between the reads is caught by the monitor's settle check, the
        same as when they ran in order.

        `bd statuses` is not asked every time (minuit-fc1). Custom statuses live in bd's
        database, so no file says when they change, but they matter only for issues that
        use them: it is asked on the first snapshot, when an issue shows a status the last
        answer didn't list, and at least every STATUSES_MAX_AGE_S. A status already in use
        that changes category is seen that much later. With ten large projects changing
        at once this brought the last one in about 20% sooner.
        """
        cached = self._statuses
        stale = cached is None or time.monotonic() - cached[2] > STATUSES_MAX_AGE_S
        with ThreadPoolExecutor(max_workers=5, thread_name_prefix="bd-snapshot") as pool:
            version = pool.submit(self.version)
            issues = pool.submit(self.run_json_list, "list", "--all", "--limit", "0", "--flat")
            ready = pool.submit(self.run_json_list, "ready", "--limit", "0")
            blocked = pool.submit(self.run_json_list, "blocked")
            statuses = pool.submit(self.done_statuses) if stale else None
            listed = issues.result()
            if statuses is not None:
                done = statuses.result()
            else:
                assert cached is not None
                done, known, _ = cached
                seen = {str(i.get("status")) for i in listed}
                if known is not None and not seen <= known:
                    done = self.done_statuses(also_known=seen)
            return RawSnapshot(issues=listed, ready=ready.result(), blocked=blocked.result(),
                               bd_version=version.result(), done_statuses=done)

    def done_statuses(self, also_known: set[str] | frozenset[str] = frozenset()) -> tuple[str, ...]:
        """The statuses bd counts as done, from `bd statuses --json` (bd 1.2.2: built-in and
        custom ones, each with a category). A bd without the command, or output Minuit can't
        read, gives just `closed`, as before custom statuses existed. Remembers the answer
        for snapshot(); `also_known` are statuses seen in use that bd didn't list, so they
        don't make every snapshot ask again."""
        try:
            data = self.run_json("statuses")
        except BdError:
            self._statuses = (("closed",), None, time.monotonic())
            return ("closed",)
        names, known = {"closed"}, set(also_known)
        if isinstance(data, dict):
            for key in ("built_in_statuses", "custom_statuses"):
                for s in data.get(key) or ():
                    if isinstance(s, dict) and isinstance(s.get("name"), str):
                        known.add(s["name"])
                        if s.get("category") == "done":
                            names.add(s["name"])
        done = tuple(sorted(names))
        self._statuses = (done, frozenset(known) if known else None, time.monotonic())
        return done

    # -- shared Dolt server mode (docs/design.md, Shared Dolt server mode) ---------

    def sql_rows(self, query: str) -> list[dict[str, Any]]:
        """Rows of a read-only `bd sql` query. bd refuses writes here under --readonly."""
        data = self.run_json("sql", query)
        if data is None:
            return []
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise BdError("bd sql --json did not print a list of rows")
        return data

    def database_hash(self) -> str:
        """Dolt's hash of the whole database: the same until something is written."""
        rows = self.sql_rows("select dolt_hashof_db() as h")
        value = rows[0].get("h") if rows else None
        if not isinstance(value, str) or not value:
            raise BdError("bd sql did not return the database hash")
        return value

    # -- beads' events table: who made each change ---------------------------------
    # On a shared server it is read with `bd sql`. In a team mirror, bd 1.2.2 refuses
    # `bd sql` in embedded mode, so Minuit reads its own mirror's database with
    # `dolt sql` (minuit-cvy, minuit-tbg; docs/design.md, Git-synced team mirrors).

    def can_read_events(self) -> bool:
        """False only for a mirror on a computer without dolt: its feed is then unnamed."""
        return self.mirror_root is None or shutil.which("dolt") is not None

    def _event_rows(self, query: str) -> list[dict[str, Any]]:
        return self.sql_rows(query) if self.mirror_root is None else self.mirror_sql_rows(query)

    def mirror_sql_rows(self, query: str) -> list[dict[str, Any]]:
        """Rows of a SELECT on the mirror's embedded database, with dolt. dolt has no
        read-only mode and keeps lock, journal and statistics files in the database
        folder, so this runs only in a mirror Minuit made itself, never in anyone's
        repo. A read leaves the manifest's bytes, Minuit's change signal, as they were."""
        mirrors = self._mirror_guard()
        if not query.lstrip().lower().startswith("select "):
            raise BdError("only SELECT queries are read from a mirror")
        dolt = shutil.which("dolt")
        if dolt is None:
            raise BdError("dolt is not installed")
        try:
            meta = json.loads((self.repo / ".beads" / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BdError(f"cannot read the mirror's .beads/metadata.json: {exc}") from exc
        name = str(meta.get("dolt_database") or "")
        folder = self.repo / ".beads" / "embeddeddolt" / name
        if not name or "/" in name or "\\" in name or name.startswith(".") or not folder.is_dir():
            raise BdError(f"the mirror has no embedded database folder for {name!r}")
        try:
            proc = process.run([dolt, "sql", "-r", "json", "-q", query], cwd=folder, timeout_s=self.timeout_s,
                               env=dolt_environment(mirrors / DOLT_SETTINGS))
        except subprocess.TimeoutExpired as exc:
            raise BdError(f"dolt sql timed out after {self.timeout_s:g}s") from exc
        except OSError as exc:
            raise BdError(f"could not start dolt: {exc}") from exc
        if proc.returncode != 0:
            raise BdError(f"dolt sql failed (exit {proc.returncode}): "
                          f"{proc.stderr.decode('utf-8', errors='replace').strip()[:500]}")
        out = proc.stdout.decode("utf-8", errors="replace").strip()
        if not out:
            return []
        try:
            rows = json.loads(out).get("rows", [])
        except (json.JSONDecodeError, AttributeError) as exc:
            raise BdError("dolt sql -r json did not print rows") from exc
        if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
            raise BdError("dolt sql -r json did not print a list of rows")
        return rows

    def latest_event_id(self) -> str | None:
        rows = self._event_rows("select max(id) as id from events")
        value = rows[0].get("id") if rows else None
        return value if isinstance(value, str) and EVENT_ID.match(value) else None

    def events_after(self, last_id: str | None, limit: int = 500) -> list[dict[str, Any]]:
        """The events table after `last_id`, oldest first. Ids are UUIDv7, so their
        order is the order of writing (also in a mirror, verified 2026-12-12)."""
        if last_id is not None and not EVENT_ID.match(last_id):
            raise BdError(f"not an event id: {last_id[:40]!r}")
        where = f"where id > '{last_id}' " if last_id else ""
        return self._event_rows("select id, issue_id, event_type, actor, old_value, new_value from events "
                             f"{where}order by id limit {int(limit)}")

    def issue_history(self, issue_ids: list[str]) -> list[dict[str, Any]]:
        """The events table's rows for these issues, from `bd history <id> --events` (bd 1.3
        and newer). One bd process per issue, a few at a time."""
        ids = [i for i in issue_ids if ISSUE_ID.match(i)]
        if not ids:
            return []
        with ThreadPoolExecutor(max_workers=HISTORY_WORKERS, thread_name_prefix="bd-history") as pool:
            answers = list(pool.map(lambda i: self.run_json("history", i, "--events"), ids))
        rows: list[dict[str, Any]] = []
        for answer in answers:
            if answer is None:  # no events
                continue
            if not isinstance(answer, list) or not all(isinstance(x, dict) for x in answer):
                raise BdError("bd history --events --json did not print a list of events")
            rows += answer
        return rows

    def server_issue_history(self, issue_ids: list[str], since: datetime) -> list[dict[str, Any]]:
        """The same rows from a shared server, in one query for many issues. `since` only
        limits how much is read: it is taken a day early, because rows from before bd 1.3
        hold the writer's local time; the caller checks each row's own time."""
        ids = [i for i in issue_ids if ISSUE_ID.match(i)]
        start = (since.astimezone(UTC) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        rows: list[dict[str, Any]] = []
        for at in range(0, len(ids), HISTORY_SQL_IDS):
            wanted = ", ".join(f"'{i}'" for i in ids[at:at + HISTORY_SQL_IDS])
            rows += self.sql_rows(
                "select id, issue_id, event_type, actor, old_value, new_value, "
                "date_format(created_at, '%Y-%m-%dT%H:%i:%sZ') as created_at "
                f"from events where issue_id in ({wanted}) and created_at >= '{start}'")
        return rows

    def show(self, issue_id: str) -> Any:
        """Raw `bd show <id> --json`, fetched only when the issue panel opens."""
        return self.run_json("show", issue_id)

    def comments(self, issue_id: str) -> list[dict[str, Any]]:
        """`bd comments <id> --json`. bd's list and export carry only a count, and
        checkpoints are comments, so the issue page fetches them by id."""
        data = self.run_json("comments", issue_id)
        if data is None:
            return []
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise BdError(f"bd comments {issue_id} --json did not print a list of comments")
        return data
