"""Publishing issue lists to Eponine, for programs that show what an issue id means.

For each project with `publish_issues = true`, Minuit sends Eponine the id, title and state
of its issues, and nothing else (docs/design.md, "Issue list for Folio"). This is the only
thing Minuit sends anywhere, so it is apart from the reader in minuit.eponine, and has a key
of its own (`eponine-lists.key`) that can publish and delete lists and do nothing else.

- Each list replaces the last. One goes out when something in it changed, at most every
  GAP_S, and every REFRESH_S otherwise, so a reader can tell an old list from a quiet project.
- Only data bd has just confirmed is sent; `asOf` says when that was.
- Turning a project off deletes its list. What was sent is remembered in a file, written
  before the first send, so a deletion is still made after a restart, and is tried again
  until Eponine confirms it.
- A project counts as turned off only when a config that loaded says so. A config that
  fails to load, or a repo that is offline, deletes nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2

from minuit.eponine import RETRY_MAX_S, RETRY_S, EponineError, Refused, read_key
from minuit.model import Graph, Issue
from minuit.monitor import ProjectMonitor
from minuit.registry import Config, Project

log = logging.getLogger("minuit.issuelists")

KEY_FILE = "eponine-lists.key"
RECORD_FILE = "eponine-lists.json"

# Eponine's limits (its schema/v1). It refuses a whole list for one bad entry.
MAX_ISSUES = 5000
MAX_BYTES = 1024 * 1024  # the request, encoded
MAX_TITLE, MAX_NAME = 300, 200  # characters
ISSUE_ID = re.compile(r"[A-Za-z0-9._:-]{1,100}")
STATE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
UNPRINTABLE = re.compile("[\x00-\x1f\x7f\ud800-\udfff]+")  # a lone surrogate can't be sent as UTF-8
DIRECTION = re.compile("[\u202a-\u202e\u2066-\u2069]")

COMPACT = (",", ":")
TICK_S = 5.0  # how often to look for something to send
GAP_S = 30.0  # the least time between two sends of one list
REFRESH_S = 3600.0
LIST_RETRY_S, LIST_RETRY_MAX_S = 60.0, 3600.0  # after Eponine refused one list
# Eponine deletes a list not refreshed for 30 days, so older than this there is nothing to delete.
FORGET_AFTER = timedelta(days=32)
DAY = timedelta(days=1)


class ListRefused(EponineError):
    """Eponine is there and takes the key, but not this list."""


# -- making a list ---------------------------------------------------------------------


@dataclass(frozen=True)
class IssueList:
    name: str
    issues: tuple[bytes, ...]  # each one encoded
    partial: bool  # some issues were left out

    def body(self, as_of: datetime) -> bytes:
        moment = as_of.astimezone(UTC).isoformat().replace("+00:00", "Z")
        head = json.dumps({"format": 1, "name": self.name, "asOf": moment, "partial": self.partial},
                          ensure_ascii=False, separators=COMPACT).encode()
        return head[:-1] + b',"issues":[' + b",".join(self.issues) + b"]}"

    @property
    def digest(self) -> str:
        """The same for two lists that differ only in when they were confirmed."""
        return hashlib.sha256(self.body(datetime(2000, 1, 1, tzinfo=UTC))).hexdigest()


def one_line(text: str | None, limit: int) -> str:
    """Text as Eponine takes it: no control characters, newlines or direction overrides."""
    return " ".join(UNPRINTABLE.sub(" ", DIRECTION.sub("", text or "")).split())[:limit]


def state_of(issue: Issue, graph: Graph) -> str:
    """Closed for every done status; blocked is bd's answer, and says more than open only."""
    if issue.is_closed:
        return "closed"
    status = issue.status or "open"
    if status == "open" and graph.bd_blocked_by.get(issue.id):
        return "blocked"
    return status if STATE.fullmatch(status) else "open"


def make_list(name: str, graph: Graph, max_issues: int = MAX_ISSUES, max_bytes: int = MAX_BYTES) -> IssueList:
    """The list for a project. Over a limit, the closed issues changed longest ago are left out
    first, then the other issues changed longest ago."""
    kept = {i.id: json.dumps({"id": i.id, "title": one_line(i.title, MAX_TITLE), "state": state_of(i, graph)},
                             ensure_ascii=False, separators=COMPACT).encode()
            for i in graph.issues.values() if ISSUE_ID.fullmatch(i.id)}
    empty = IssueList(name, (), True).body(datetime(2000, 1, 1, 0, 0, 0, 1, tzinfo=UTC))
    size = len(empty) + sum(len(x) + 1 for x in kept.values())
    if len(kept) > max_issues or size > max_bytes:
        for issue_id in sorted(kept, key=lambda i: _drop_first(graph.issues[i])):
            if len(kept) <= max_issues and size <= max_bytes:
                break
            size -= len(kept.pop(issue_id)) + 1
    return IssueList(name, tuple(kept[i] for i in sorted(kept)), len(kept) < len(graph.issues))


def _drop_first(issue: Issue) -> tuple:
    changed = issue.updated_at or issue.closed_at or issue.created_at or ""
    try:
        at = datetime.fromisoformat(changed)
        moment = (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()
    except (ValueError, OverflowError, OSError):
        moment = 0.0
    return (not issue.is_closed, moment, issue.id)


# -- what has been sent, kept across restarts ------------------------------------------


@dataclass
class Sent:
    """A list Eponine may hold."""

    url: str
    project: str  # the beads project_id
    name: str
    at: str  # when it was last sent, to the day
    left: bool = False  # config.toml has named another address since: never contacted again

    @property
    def age(self) -> timedelta:
        return datetime.now(UTC) - datetime.fromisoformat(self.at)


def read_record(path: Path) -> list[Sent]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise EponineError(f"cannot read {path} ({type(exc).__name__}), so nothing is sent or deleted") from exc
    try:
        record = [Sent(**x) for x in json.loads(text)["lists"]]
        for sent in record:
            _ = sent.age  # a time that can't be read
        return record
    except (ValueError, TypeError, KeyError) as exc:
        raise EponineError(f"{path} is damaged, so nothing is sent or deleted. Delete it to start again; "
                           "Eponine deletes a list by itself 30 days after it was last sent") from exc


def write_record(path: Path, record: list[Sent]) -> None:
    new = path.with_name(path.name + ".new")
    new.write_text(json.dumps({"format": 1, "lists": [asdict(s) for s in record]}, indent=1, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(new, path)


# -- sending ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """What the last config that loaded asks for."""

    url: str | None = None  # None: no [eponine] section, so every list goes
    wanted: dict[str, Project] = field(default_factory=dict)  # by project_id
    off: frozenset[str] = frozenset()  # projects known to be turned off
    # A project that should be published can't be read now, so its id is unknown: a list that
    # belongs to no known project may be its, and is kept.
    unsure: bool = False


@dataclass
class Progress:
    """One list since Minuit started."""

    graph: Graph | None = None  # the last one looked at
    digest: str | None = None  # of the last list sent
    sent_at: datetime | None = None
    sent_tick: float = 0.0
    not_before: float = 0.0
    failures: int = 0
    error: str | None = None
    issues: int = 0
    partial: bool = False


@dataclass(frozen=True)
class Line:
    """One list, for the Settings page."""

    name: str
    value: str
    note: str | None = None


@dataclass
class ListPublisher:
    key_file: Path
    record_file: Path
    monitors: Callable[[], Iterable[ProjectMonitor]]
    transport: httpx2.AsyncBaseTransport | None = None  # tests
    tick_s: float = TICK_S
    gap_s: float = GAP_S
    refresh_s: float = REFRESH_S
    retry_s: float = RETRY_S
    plan: Plan = Plan()
    error: str | None = None  # what stops every list
    record: list[Sent] | None = None  # None: not read yet
    progress: dict[str, Progress] = field(default_factory=dict)  # by project_id
    _not_before: float = 0.0
    _failures: int = 0
    _wake: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _task: asyncio.Task | None = field(default=None, repr=False)

    async def apply(self, config: Config) -> None:
        """Follow a config that loaded. One with no file behind it says nothing about what to delete."""
        if config.source is None:
            return
        wanted: dict[str, Project] = {}
        for p in config.projects:
            if p.publish_issues and not p.remote and p.project_id:  # the registry refuses a mirror too
                wanted.setdefault(p.project_id, p)
        url = config.eponine.url if config.eponine else None
        if url != self.plan.url:
            self.progress.clear()
        self.plan = Plan(url=url, wanted=wanted,
                         off=frozenset(p.project_id for p in config.projects) - wanted.keys(),
                         unsure=any(p.publish_issues for p in config.problems))
        self.progress = {pid: x for pid, x in self.progress.items() if pid in wanted}
        for progress in self.progress.values():  # look again at once, as the name may have changed
            progress.graph, progress.not_before = None, min(progress.not_before, progress.sent_tick + self.gap_s)
        self._not_before, self._failures = 0.0, 0
        # The loop is not cancelled: a list on its way must land before the call that deletes it.
        self._wake.set()
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="issue lists")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._round()
            except Exception as exc:  # an optional part never stops the rest, or itself, for good
                log.exception("publishing issue lists failed")
                self._wait(f"publishing issue lists failed ({type(exc).__name__})")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self.tick_s)

    def _wait(self, error: str) -> None:
        """Something stops every list: say so, and try again later."""
        if error != self.error:
            log.warning("issue lists: %s", error)
        self.error = error
        self._not_before = time.monotonic() + min(self.retry_s * 2 ** min(self._failures, 10), RETRY_MAX_S)
        self._failures += 1

    async def _round(self) -> None:
        plan = self.plan
        if time.monotonic() < self._not_before:
            return
        try:
            if self.record is None:
                self.record = await asyncio.to_thread(read_record, self.record_file)
            await self._tidy(plan)
            remove = self._to_remove(plan)
            send = [x for pid in plan.wanted if (x := await self._to_send(plan, pid)) is not None]
            if not remove and not send:
                if not plan.wanted or plan.url is None:
                    self.error = None
                return
            key = await asyncio.to_thread(read_key, self.key_file, "publish-only")
            # Redirects are not followed: the key and the list go to the address in config.toml and nowhere else.
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=20.0,
                                          follow_redirects=False, transport=self.transport) as http:
                for sent in remove:
                    if self.plan is not plan:
                        return
                    await self._remove(http, sent)
                for pid, listed, graph, as_of in send:
                    await self._send(http, plan, pid, listed, graph, as_of)
        except EponineError as exc:
            self._wait(str(exc))
        except OSError as exc:
            self._wait(f"cannot write {self.record_file} ({type(exc).__name__}), so nothing is sent or deleted")
        except httpx2.HTTPError as exc:
            self._wait(f"can't reach Eponine ({type(exc).__name__})")
        else:
            self.error, self._failures = None, 0

    async def _save(self, record: list[Sent]) -> None:
        await asyncio.to_thread(write_record, self.record_file, record)
        self.record = record

    async def _tidy(self, plan: Plan) -> None:
        """Mark lists left at another address, and forget those Eponine has deleted by itself."""
        record = self.record or []
        kept = []
        for s in record:
            left = s.left if plan.url is None else s.url != plan.url
            if s.age > FORGET_AFTER and (left or plan.url is None or s.project not in plan.wanted):
                log.info("no longer trying to delete the issue list of %s: Eponine did by itself", s.project)
                continue
            kept.append(Sent(s.url, s.project, s.name, s.at, left))
        if kept != record:
            await self._save(kept)

    def _to_remove(self, plan: Plan) -> list[Sent]:
        def may_try(pid: str) -> bool:  # the gap between sends doesn't hold up a deletion
            progress = self.progress.get(pid)
            return progress is None or not progress.failures or time.monotonic() >= progress.not_before

        return [s for s in self.record or [] if not s.left and self._unwanted(plan, s) and may_try(s.project)]

    def _unwanted(self, plan: Plan, sent: Sent) -> bool:
        if plan.url is None:
            return True
        return sent.project not in plan.wanted and (sent.project in plan.off or not plan.unsure)

    async def _to_send(self, plan: Plan, pid: str) -> tuple[str, IssueList, Graph, datetime] | None:
        project, progress = plan.wanted[pid], self.progress.setdefault(pid, Progress())
        monitor = next((m for m in self.monitors() if m.project == project), None)
        if plan.url is None or monitor is None or not monitor.status.current:
            return None
        graph, as_of, now = monitor.graph, monitor.status.checked_at, time.monotonic()
        old = progress.digest is None or now - progress.sent_tick >= self.refresh_s
        if graph is None or as_of is None or now < progress.not_before or (graph is progress.graph and not old):
            return None
        name = one_line(project.name, MAX_NAME) or pid
        listed = await asyncio.to_thread(make_list, name, graph)
        if listed.digest == progress.digest and not old:
            progress.graph = graph  # what changed isn't in the list
            return None
        return pid, listed, graph, as_of

    async def _send(self, http: httpx2.AsyncClient, plan: Plan, pid: str, listed: IssueList, graph: Graph,
                    as_of: datetime) -> None:
        assert plan.url is not None and self.record is not None
        before = next((s for s in self.record if (s.url, s.project) == (plan.url, pid)), None)
        if before is None or before.name != listed.name or before.age > DAY:
            now = datetime.now(UTC).replace(microsecond=0).isoformat()
            await self._save([s for s in self.record if s is not before] + [Sent(plan.url, pid, listed.name, now)])
        if self.plan is not plan:  # turned off, perhaps, while that was written
            return
        progress = self.progress.setdefault(pid, Progress())
        try:
            answer = _answer(await http.put(f"{plan.url}/v1/issue-lists/{pid}", content=listed.body(as_of),
                                            headers={"Content-Type": "application/json"}))
            if answer.get("project") != pid:
                raise EponineError("the address answered, but not as Eponine does; check url")
        except ListRefused as exc:
            self._refused(pid, progress, str(exc))
            return
        now_tick = time.monotonic()
        self.progress[pid] = Progress(graph=graph, digest=listed.digest, sent_at=datetime.now(UTC), sent_tick=now_tick,
                                      not_before=now_tick + self.gap_s, issues=len(listed.issues),
                                      partial=listed.partial)

    async def _remove(self, http: httpx2.AsyncClient, sent: Sent) -> None:
        try:
            answer = _answer(await http.delete(f"{sent.url}/v1/issue-lists/{sent.project}"))
            if answer.get("deleted") is not True:
                raise EponineError("the address answered, but not as Eponine does; check url")
        except ListRefused as exc:
            self._refused(sent.project, self.progress.setdefault(sent.project, Progress()), str(exc))
            return
        self.progress.pop(sent.project, None)
        await self._save([s for s in self.record or [] if (s.url, s.project) != (sent.url, sent.project)])
        log.info("deleted the issue list of %s from Eponine", sent.project)

    def _refused(self, pid: str, progress: Progress, error: str) -> None:
        if error != progress.error:
            log.warning("issue list of %s: %s", pid, error)
        progress.error = error
        progress.not_before = time.monotonic() + min(LIST_RETRY_S * 2 ** min(progress.failures, 10), LIST_RETRY_MAX_S)
        progress.failures += 1

    # -- for the Settings page ----------------------------------------------------------

    @property
    def in_use(self) -> bool:
        return bool(self.plan.wanted or self.record)

    def lines(self) -> list[Line]:
        lines = []
        for pid, project in self.plan.wanted.items():
            if self.plan.url is None:
                lines.append(Line(project.name, "not sent", "needs an [eponine] section with Eponine's url"))
                continue
            p = self.progress.get(pid, Progress())
            if p.sent_at is None:
                value = "not sent since Minuit started"
            else:
                value = f"{p.issues} issues, last sent {p.sent_at.astimezone().strftime('%H:%M:%S on %a %d %b')}"
            notes = [p.error, "some issues are left out: too many, or an id Eponine doesn't take" if p.partial else None]
            lines.append(Line(project.name, value, "; ".join(n for n in notes if n) or None))
        for s in self.record or []:
            if s.left:
                lines.append(Line(s.name, f"left at {s.url}", "Minuit doesn't contact an address config.toml no longer "
                                  "names. Eponine deletes the list 30 days after it was last sent"))
            elif self._unwanted(self.plan, s):
                error = self.progress.get(s.project, Progress()).error
                lines.append(Line(s.name, "being deleted", error or "tried again until Eponine confirms it"))
            elif self.plan.url is not None and s.project not in self.plan.wanted:
                lines.append(Line(s.name, "kept for now", "a project can't be read, and this may be its list"))
        return lines


def _answer(response: httpx2.Response) -> dict[str, Any]:
    code = response.status_code
    if code == 401:
        raise Refused("Eponine doesn't accept the key for issue lists: it is unknown, revoked or expired")
    if code == 403:
        raise Refused("Eponine refused the key for issue lists: it needs the scope lists:publish")
    if 300 <= code < 400:
        raise EponineError("the address answered with a redirect, perhaps to a sign-in page; "
                           "Minuit needs Eponine's /v1 addresses without one")
    if code in (404, 405):
        raise EponineError(f"Eponine answered {code}: it may be too old to keep issue lists")
    if code == 400:
        raise ListRefused("Eponine says the list is from the future: check this computer's clock")
    if code == 409:
        raise ListRefused("Eponine holds a newer list for this project, perhaps from another computer, "
                          "or already holds as many lists as it keeps")
    if code in (413, 422):
        raise ListRefused(f"Eponine doesn't take this list (it answered {code})")
    if code != 200:
        raise EponineError(f"Eponine answered {code}")
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise EponineError("the address answered, but not as Eponine does; check url")
    return answer
