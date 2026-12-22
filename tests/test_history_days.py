"""history_days (minuit-hde): older changes are deleted, only when asked, and stay deleted."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

import minuit.projects
from minuit.events import Event
from minuit.hub import Hub
from minuit.projects import Projects
from minuit.registry import Config, RegistryError, load_config
from minuit.store import Store


def days_ago(n: float) -> str:
    return (datetime.now(UTC) - timedelta(days=n)).isoformat()


OLD_NOTE = Event(days_ago(100), "note", "a", "notes", new="secret plan", actor="ann", source_id="n1")
OLD_CLOSE = Event(days_ago(100), "closed", "a", "status", "open", "closed", "ann", "done", source_id="c1")
NEW_NOTE = Event(days_ago(10), "note", "a", "notes", new="recent", actor="ann", source_id="n2")


def stored(store, project="p"):
    return [(e["kind"], e["new"], e["actor"], e["reason"]) for e in store.events(project)]


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "m.db")
    s.add_events("p", [OLD_NOTE, OLD_CLOSE, NEW_NOTE])
    yield s
    s.close()


def test_without_the_setting_everything_is_kept(store):
    assert store.trim_history() == 0 and len(stored(store)) == 3


def test_old_changes_go_and_old_status_changes_lose_who_and_why(store):
    store.add_events("gone@pid", [OLD_NOTE])  # history set aside, of a project no longer watched
    before = store.status_events("p")
    store.history_days = 30
    assert store.trim_history() == 2
    kept = [("note", "recent", "ann", None), ("closed", "closed", None, None)]
    assert stored(store) == kept and stored(store, "gone@pid") == []
    assert store.status_events("p") == before  # what Insights reads
    assert store.trim_history() == 0


def test_deleted_changes_do_not_come_back_when_the_log_is_read_again(store):
    store.history_days = 30
    store.trim_history()
    assert store.add_events("p", [OLD_NOTE, OLD_CLOSE, NEW_NOTE]) == []
    # A project watched for the first time: its old log lines follow the same rule.
    store.add_events("q", [OLD_NOTE, OLD_CLOSE, NEW_NOTE])
    assert stored(store, "q") == stored(store)


def test_the_file_gets_smaller(tmp_path):
    path = tmp_path / "big.db"
    s = Store(path)
    s.add_events("p", [Event(days_ago(100), "note", f"i-{n}", new="x" * 500, source_id=f"s{n}") for n in range(2000)])
    size = path.stat().st_size
    s.history_days = 30
    assert s.trim_history() == 2000
    assert path.stat().st_size < size / 4 and s.add_events("p", [NEW_NOTE])
    s.close()


async def test_it_follows_config_while_running(store, tmp_path, monkeypatch):
    monkeypatch.setattr(minuit.projects, "LISTEN_EVERY_S", 0.01)
    ps, stop = Projects(store, Hub().publish, tmp_path / "hb"), asyncio.Event()
    await ps.apply(Config())
    task = asyncio.create_task(ps.listen(stop))
    try:
        await asyncio.sleep(0.1)
        assert len(stored(store)) == 3
        await ps.apply(Config(history_days=30))  # as the config watcher does; not an hour later
        async with asyncio.timeout(5):
            while len(stored(store)) == 3:
                await asyncio.sleep(0.01)
        assert len(stored(store)) == 2
    finally:
        stop.set()
        await task


async def test_a_failed_trim_does_not_stop_the_loop(store, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(minuit.projects, "LISTEN_EVERY_S", 0.01)
    monkeypatch.setattr(store, "trim_history", lambda: 1 / 0)
    stop = asyncio.Event()
    task = asyncio.create_task(Projects(store, Hub().publish, tmp_path / "hb").listen(stop))
    await asyncio.sleep(0.1)
    assert not task.done() and "cannot delete old history" in caplog.text
    stop.set()
    await task


@pytest.mark.parametrize("value", ["0", "7", "29", "-1", "true", "'90'", "90.5", "99999"])
def test_a_slip_in_the_setting_is_refused(tmp_path, value):
    path = tmp_path / "config.toml"
    path.write_text(f"history_days = {value}\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="history_days must be a whole number from 30"):
        load_config(path)


def test_the_setting_is_read(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("history_days = 365\n", encoding="utf-8")
    assert load_config(path).history_days == 365
    path.write_text("", encoding="utf-8")
    assert load_config(path).history_days is None
