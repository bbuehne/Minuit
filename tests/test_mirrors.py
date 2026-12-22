"""Git-synced team mirrors: Minuit's own copy of a team's beads, pulled on a timer.
docs/design.md, Git-synced team mirrors."""

import asyncio
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from minuit.bd import BdError, BdRunner, RawSnapshot, keeps_history, resolve_bd
from minuit.monitor import ProjectMonitor
from minuit.registry import load_config
from minuit.store import Store


def write(tmp_path: Path, text: str) -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(text, encoding="utf-8")
    return cfg


def test_a_remote_project_lives_in_minuits_mirrors_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    (p,) = load_config(write(tmp_path, '[[project]]\nremote = "git+https://example.com/org/team-repo.git"\n'
                                       'group = "Team"\npull_seconds = 30\n')).projects
    assert p.name == "team-repo" and p.remote == "git+https://example.com/org/team-repo.git"
    assert p.path.parent == tmp_path / "home" / "mirrors" and p.path.name.startswith("team-repo-")
    assert (p.project_id, p.mode, p.pull_seconds) == ("", "embedded", 30.0)  # learned after the first clone


@pytest.mark.parametrize(("body", "message"), [
    ('[[project]]\nremote = "git+https://me:ghp_secret@example.com/r.git"\n', "must not contain a user name or token"),
    ('[[project]]\nremote = "git+https://ghp_secret@example.com/r.git"\n', "must not contain a user name or token"),
    ('[[project]]\nremote = "git+ssh://git:secret@example.com/r.git"\n', "must not contain a user name or token"),
    ('[[project]]\nremote = "git+https://example.com/r.git"\npath = "x"\n', "either path .* or remote"),
    ('[[project]]\nremote = ""\n', "Dolt remote URL"),
    ('[[project]]\nremote = "git+https://example.com/r.git"\npull_seconds = 1\n', "pull_seconds"),
])
def test_bad_remote_entries_are_refused(tmp_path, monkeypatch, body, message):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    (problem,) = load_config(write(tmp_path, body)).problems
    assert re.search(message, problem.message) and "secret" not in problem.name + problem.message


@pytest.mark.parametrize("remote", [
    "git+ssh://git@example.com/org/team-repo.git",  # the SSH user holds no secret
    "ssh://git@example.com/org/team-repo.git",
    "git+https://example.com/org/team-repo.git",
])
def test_remotes_without_a_secret_are_accepted(tmp_path, monkeypatch, remote):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    (p,) = load_config(write(tmp_path, f'[[project]]\nremote = "{remote}"\n')).projects
    assert p.remote == remote and p.name == "team-repo"


def test_bd_writes_only_inside_the_mirrors_folder(tmp_path):
    root = tmp_path / "mirrors"
    fake_bd = tmp_path / "bd.exe"
    with pytest.raises(BdError, match="only in a mirror"):
        BdRunner(tmp_path / "someones-repo", fake_bd).mirror_pull()
    with pytest.raises(BdError, match="not inside Minuit's mirrors folder"):
        BdRunner(tmp_path / "someones-repo", fake_bd, mirror_root=root).mirror_pull()
    with pytest.raises(BdError, match="not inside Minuit's mirrors folder"):
        BdRunner(root, fake_bd, mirror_root=root).mirror_pull()  # the folder itself, not a mirror in it
    with pytest.raises(BdError, match="not inside"):
        BdRunner(root / ".." / "escape", fake_bd, mirror_root=root).mirror_pull()
    existing = root / "team"
    (existing / ".beads").mkdir(parents=True)
    (existing / ".beads" / "metadata.json").write_text("{}", encoding="utf-8")
    with pytest.raises(BdError, match="already has beads"):
        BdRunner(existing, fake_bd, mirror_root=root).mirror_init("git+https://example.com/r.git")


class FakeMirrorRunner:
    """Stands in for bd: mirror_init writes the metadata a real init would."""

    def __init__(self, path: Path, team: str = "t"):
        self.path = path
        self.project_id = "team-pid" if team == "t" else f"pid-{team}"
        self.issues = [{"id": f"{team}-1", "status": "open", "title": "One"}]
        self.fail: str | None = None
        self.inits = self.pulls = 0

    def _manifest(self, content: bytes) -> None:
        noms = self.path / ".beads" / "embeddeddolt" / "db" / ".dolt" / "noms"
        noms.mkdir(parents=True, exist_ok=True)
        (noms / "manifest").write_bytes(content)

    def mirror_init(self, remote):
        if self.fail:
            raise BdError(self.fail)
        self.inits += 1
        (self.path / ".beads").mkdir(parents=True, exist_ok=True)
        (self.path / ".beads" / "metadata.json").write_text(json.dumps(
            {"dolt_mode": "embedded", "project_id": self.project_id}), encoding="utf-8")
        (self.path / ".beads" / "interactions.jsonl").write_text("", encoding="utf-8")
        self._manifest(b"v1")

    def mirror_pull(self):
        if self.fail:
            raise BdError(self.fail)
        self.pulls += 1
        self._manifest(f"v{self.pulls + 1}".encode())

    def can_read_events(self):
        return False  # as on a computer without dolt: the feed stays unnamed

    def snapshot(self) -> RawSnapshot:
        ready = [i for i in self.issues if i["status"] == "open"]
        return RawSnapshot(issues=[dict(i) for i in self.issues], ready=ready, blocked=[], bd_version="1.2.2")


async def test_mirror_is_set_up_then_pulled_and_a_failure_keeps_the_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    (project,) = load_config(write(tmp_path, '[[project]]\nremote = "git+https://example.com/team.git"\n'
                                             'pull_seconds = 10\n')).projects
    object.__setattr__(project, "pull_seconds", 0.05)  # fast loop for the test
    runner = FakeMirrorRunner(project.path)
    published = []
    m = ProjectMonitor(project, Store(tmp_path / "m.db"), runner, lambda msg: published.extend(msg.get("events", [])),
                       heartbeat_dir=tmp_path / "hb")
    await m.start()
    try:
        for _ in range(100):
            if m.graph is not None:
                break
            await asyncio.sleep(0.02)
        assert runner.inits == 1 and m.graph is not None and "t-1" in m.graph.issues
        assert m.project_id == "team-pid" and m.heartbeat_file == tmp_path / "hb" / "team-pid.jsonl"

        runner.issues[0]["status"] = "closed"
        for _ in range(100):
            if any(e["kind"] == "closed" for e in published):
                break
            await asyncio.sleep(0.02)
        assert any(e["kind"] == "closed" and e["issue_id"] == "t-1" for e in published)
        assert runner.pulls >= 1

        runner.fail = "fatal: could not read from remote repository"
        for _ in range(100):
            if m.status.error:
                break
            await asyncio.sleep(0.02)
        s = m.summary()
        assert s["stale"] and "team mirror" in s["error"] and s["counts"]["total"] == 1
        assert s["remote"] == "git+https://example.com/team.git"
    finally:
        await m.stop()


# -- the real thing: real bd, a local bare git repo as the team's remote -------------------


async def test_a_file_in_use_does_not_end_the_mirrors_updates(tmp_path, monkeypatch):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    (project,) = load_config(write(tmp_path, '[[project]]\nremote = "git+https://example.com/team.git"\n')).projects
    runner = FakeMirrorRunner(project.path)
    real, tries = runner.mirror_init, []

    def in_use(remote):
        tries.append(remote)
        raise PermissionError(13, "in use by another process")

    runner.mirror_init = in_use
    m = ProjectMonitor(project, Store(tmp_path / "m.db"), runner)
    await m.start()
    try:
        async with asyncio.timeout(5):
            while m.status.error is None:
                await asyncio.sleep(0.02)
        assert "in use by another process" in m.summary()["error"]
        runner.mirror_init = real
        async with asyncio.timeout(15):  # the first retry comes after 5 s
            while m.graph is None or m.status.error is not None:
                await asyncio.sleep(0.05)
        assert len(tries) == 1 and "t-1" in m.graph.issues
    finally:
        await m.stop()


async def test_a_name_pointed_at_another_team_never_shows_the_first_teams_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    store = Store(tmp_path / "m.db")

    async def watch(team: str, *, up: bool = True, status: str = "open") -> ProjectMonitor:
        remote = f"git+https://example.com/{team}.git"
        (project,) = load_config(write(tmp_path, f'[[project]]\nremote = "{remote}"\nname = "Team"\n')).projects
        runner = FakeMirrorRunner(project.path, team)
        runner.issues[0]["status"] = status
        runner.fail = None if up else "offline"
        m = ProjectMonitor(project, store, runner)
        await m.start()
        async with asyncio.timeout(5):
            while m.status.error is None and m.status.refreshed_at is None:
                await asyncio.sleep(0.02)
        return m

    def ids() -> set[str]:
        return {e["issue_id"] for e in store.events()} | {e["issue_id"] for e in store.events("team")}

    one = await watch("one")
    one.runner.issues[0]["status"] = "closed"
    assert await one.refresh("test") and ids() == {"one-1"}
    await one.stop()

    offline = await watch("two", up=False)  # not set up yet: nothing of the first team's shows
    assert offline.project.path != one.project.path and offline.graph is None and ids() == set()
    await offline.stop()

    two = await watch("two")
    assert set(two.graph.issues) == {"two-1"} and ids() == set()  # and no made-up "one-1 is gone"
    await two.stop()

    back = await watch("one", status="closed")  # the first team's history was kept
    assert set(back.graph.issues) == {"one-1"} and ids() == {"one-1"}
    await back.stop()


def test_a_half_made_mirror_is_cleared_and_a_failed_init_leaves_nothing(tmp_path):
    root = tmp_path / "mirrors"
    half = root / "team" / ".beads" / "embeddeddolt"
    half.mkdir(parents=True)
    locked = half / "pack"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(0o444)  # like git's read-only object files
    failing_bd = tmp_path / "no-such-bd.exe"
    with pytest.raises(BdError, match="could not start bd"):
        # not a git remote, so the remote check (which would reach the network) is skipped
        BdRunner(root / "team", failing_bd, mirror_root=root).mirror_init("https://doltremoteapi.example/org/r")
    assert not (root / "team").exists()


def bare_repo_with_a_branch(folder: Path) -> str:
    """A git remote with a branch and no beads data."""
    subprocess.run(["git", "init", "-q", "--bare", str(folder / "remote.git")], check=True)
    work = folder / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    (work / "a.txt").write_text("x\n", encoding="utf-8")
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                                    cwd=work, check=True, capture_output=True)
    git("add", "a.txt")
    git("commit", "-q", "-m", "x")
    git("push", "-q", str(folder / "remote.git"), "main")
    return "git+file:///" + (folder / "remote.git").as_posix().lstrip("/")


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_remote_without_beads_data_is_refused_before_bd_runs(tmp_path):
    """bd 1.2.2 hangs on such a remote until the timeout (minuit-ddx); git answers at once."""
    url = bare_repo_with_a_branch(tmp_path)
    root = tmp_path / "mirrors"
    never_run = tmp_path / "no-such-bd.exe"
    with pytest.raises(BdError, match="has no beads data"):
        BdRunner(root / "team", never_run, mirror_root=root).mirror_init(url)
    with pytest.raises(BdError, match="git cannot read"):
        BdRunner(root / "team", never_run, mirror_root=root).mirror_init(
            "git+file:///" + (tmp_path / "missing.git").as_posix().lstrip("/"))
    assert not (root / "team").exists()


def test_git_never_asks_for_a_password():
    from minuit.bd import bd_environment
    env = bd_environment()
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "never"


def remove_tree(folder: Path, seconds: float = 30.0) -> None:
    """Delete a test folder. git's objects are read-only on Windows, and a bd that
    was already pulling when the monitor stopped may hold the folder a moment
    longer. The test's own bd calls (not Minuit's) still start bd's detached
    `send-metrics`, which runs in the folder for a few seconds."""
    import os
    import stat
    import sys
    import time

    def writable_then_retry(func, path, *_):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    end = time.monotonic() + seconds
    while True:
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(folder, onexc=writable_then_retry)
            else:
                shutil.rmtree(folder, onerror=writable_then_retry)
            return
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.5)


@pytest.fixture
def short_tmp():
    """Dolt's git clone fails with "'$GIT_DIR' too big" under pytest's long temp
    paths on Windows (docs/design.md, Git-synced team mirrors), so the real test
    works in a short folder."""
    import tempfile
    base = None  # the usual temporary folder
    if sys.platform == "win32":
        base = Path(Path(tempfile.gettempdir()).anchor) / "mt"
        base.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=base))
    yield folder
    remove_tree(folder)


@pytest.fixture
def team_remote(short_tmp, monkeypatch):
    tmp_path = short_tmp
    try:
        bd = resolve_bd()
    except BdError:
        pytest.skip("bd is not installed")
    if shutil.which("dolt") is None:
        pytest.skip("dolt is not installed")
    monkeypatch.setenv("DOLT_ROOT_PATH", str(tmp_path / "dolthome"))
    (tmp_path / "dolthome").mkdir()
    for key, value in (("user.name", "minuit-test"), ("user.email", "test@example.invalid")):
        subprocess.run(["dolt", "config", "--global", "--add", key, value], check=True, capture_output=True)
    remote_dir = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote_dir)], check=True)
    url = "git+file:///" + remote_dir.as_posix().lstrip("/")
    src = tmp_path / "alice"
    src.mkdir()
    run = lambda *a: subprocess.run([str(bd), *a], cwd=src, check=True, capture_output=True,
                                    text=True, encoding="utf-8").stdout
    git = lambda *a: subprocess.run(["git", "-c", "user.name=alice", "-c", "user.email=a@example.invalid", *a],
                                    cwd=src, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    # A Dolt remote on git needs the git repo to have a branch first.
    (src / "README.md").write_text("team repo\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-q", "-m", "first")
    git("remote", "add", "origin", str(remote_dir))
    git("push", "-q", "origin", "main")
    run("init", "--non-interactive", "--prefix", "tm", "--skip-agents", "--skip-hooks")
    run("create", "First", "-t", "task", "--actor", "alice")
    run("dolt", "remote", "add", "origin", url)
    run("dolt", "push")
    return bd, url, src, run, remote_dir


def dolt_ref(remote_dir: Path) -> str:
    return subprocess.run(["git", "--git-dir", str(remote_dir), "rev-parse", "refs/dolt/data"],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.integration
async def test_real_mirror_pulls_a_teammates_push(short_tmp, monkeypatch, team_remote):
    tmp_path = short_tmp
    bd, url, src, run, remote_dir = team_remote
    monkeypatch.setenv("MINUIT_HOME", str(tmp_path / "home"))
    (project,) = load_config(write(tmp_path, f'[[project]]\nremote = "{url}"\nname = "Team"\npull_seconds = 10\n')).projects
    object.__setattr__(project, "pull_seconds", 0.5)
    from minuit.registry import mirrors_root
    published = []
    store = Store(tmp_path / "m.db")
    m = ProjectMonitor(project, store, BdRunner(project.path, bd, mirror_root=mirrors_root()),
                       lambda msg: published.extend(msg.get("events", [])))
    await m.start()
    try:
        for _ in range(240):
            if m.graph is not None:
                break
            await asyncio.sleep(0.25)
        assert m.graph is not None and len(m.graph.issues) == 1, m.status.error
        src_id = json.loads((src / ".beads" / "metadata.json").read_text(encoding="utf-8"))["project_id"]
        assert m.project_id == src_id  # heartbeats line up with the teammates' repos

        new_id = json.loads(run("create", "Second", "-t", "task", "--json", "--actor", "alice"))["id"]
        run("dolt", "push")
        pushed = dolt_ref(remote_dir)
        for _ in range(240):
            if new_id in m.graph.issues:
                break
            await asyncio.sleep(0.25)
        assert new_id in m.graph.issues, m.status.error
        assert any(e["kind"] == "created" and e["issue_id"] == new_id for e in published)

        # Who made a change comes from the mirror's events table (read with dolt, minuit-tbg).
        run("update", new_id, "--status", "in_progress", "--actor", "carol-agent")
        run("dolt", "push")
        for _ in range(240):
            if any(e["issue_id"] == new_id and e.get("new") == "in_progress" for e in published):
                break
            await asyncio.sleep(0.25)
        started = [e for e in published if e["issue_id"] == new_id and e.get("new") == "in_progress"]
        assert started, m.status.error
        if keeps_history(m.snapshot.bd_version):
            assert [e["actor"] for e in started] == [None]  # bd 1.3 and newer don't send names (docs/teams.md)
        elif shutil.which("dolt"):
            assert [e["actor"] for e in started] == ["carol-agent"]
        pushed = dolt_ref(remote_dir)
        # Minuit never pushes: after several more pulls the remote is exactly as alice left it.
        pulls = m.status.refreshed_at
        await asyncio.sleep(2.0)
        assert m.status.refreshed_at != pulls or m.status.error is None
        assert dolt_ref(remote_dir) == pushed
    finally:
        await m.stop()
        store.close()
