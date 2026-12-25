"""What waits for the owner in Eponine (the docket server), read-only.

Eponine keeps the questions and tasks that Claude Code sessions queue for a person
(CC-Docket sends them). With an [eponine] section in config.toml, Minuit reads that
person's queue with a key that may only see it, and shows each project's waiting items
on its card and page. It asks nothing else, and never answers: every call here is a GET.
(Publishing issue lists, which does send, is apart from this: minuit.issuelists.)

- The key is in a file of its own (`eponine.key` in Minuit's folder), never in
  config.toml, and is never logged or shown.
- Items are matched to a project by this computer's name and the project's root folder
  (minuit.identity). Projects other people share through Eponine carry no folder or
  computer, so they are left out.
- An item waits when Eponine's own badge would count it: an open question or task, in a
  session still running, not set aside, with no answer on its way.
- One connection follows Eponine's event stream; any change there reads the queue again.
  While it can't be reached the last items stay, marked as such. If it refuses the key,
  they are dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2

from minuit.identity import normalize_root, same_root
from minuit.registry import Eponine

log = logging.getLogger("minuit.eponine")
# It logs every request with its address; Minuit's own log says when the connection changes.
logging.getLogger("httpx2").setLevel(logging.WARNING)

KEY_FILE = "eponine.key"
STREAM_S = 900  # then connect again, which also reads the queue afresh
READ_TIMEOUT_S = 60.0  # Eponine sends something at least every 25 s
SETTLE_S = 1.0  # changes that arrive together are read once
RETRY_S, RETRY_MAX_S = 5.0, 60.0
STEADY_S = 20.0  # a connection that worked this long and then broke is tried again at once
KINDS = ("question", "task")
PRIORITIES = ("high", "medium", "low")
CHANGES = frozenset({"target", "queue", "response"})  # events after which the queue is read again
KEY = re.compile(r"^[\x21-\x7e]+$")


class EponineError(Exception):
    """Why the queue can't be read, in words for the Settings page. Never holds the key."""


class Refused(EponineError):
    """Eponine doesn't accept the key: what was read with it must not stay on show."""


@dataclass(frozen=True)
class Item:
    """One question or task waiting for the owner. Its text is agent-written: untrusted."""

    id: str
    kind: str
    title: str
    session: str
    context: str = ""
    options: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()
    check: str = ""
    recommend: str = ""
    because: str = ""
    priority: str = "medium"
    blocks: str = ""
    blocked: bool = False  # the work named in blocks has stopped until this is answered
    asked_at: datetime | None = None


@dataclass(frozen=True)
class Session:
    machine: str
    root: str
    items: tuple[Item, ...]


@dataclass(frozen=True)
class Waiting:
    """A project's waiting items, most urgent first."""

    items: tuple[Item, ...]
    current: bool  # False: Eponine can't be reached now, so this may be out of date
    url: str  # Eponine's own page, where answers are given

    @property
    def top(self) -> Item | None:
        return self.items[0] if self.items else None


@dataclass(frozen=True)
class Status:
    connected: bool = False
    error: str | None = None
    note: str | None = None
    loaded: bool = False  # the queue has been read at least once


def machine_name() -> str:
    """This computer's name as CC-Docket gives it to Eponine."""
    name = os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME")
    if not name and sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True,
                                  encoding="utf-8", timeout=5).stdout.strip()
    return name or socket.gethostname()


def read_key(path: Path, kind: str = "see-only") -> str:
    try:
        key = path.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        raise EponineError(f"no key yet: put a {kind} Eponine key in {path}") from None
    except UnicodeDecodeError:
        raise EponineError(f"{path} is not UTF-8 text; save it as UTF-8") from None
    except OSError as exc:
        raise EponineError(f"cannot read {path}: {exc.strerror}") from None
    if not KEY.match(key):
        raise EponineError(f"{path} should hold one Eponine key and nothing else")
    return key


# -- reading Eponine's answer --------------------------------------------------------
# Tolerant: Eponine or CC-Docket may be newer than Minuit, so an unknown field is
# ignored and one of the wrong type counts as missing.


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _texts(value: Any) -> tuple[str, ...]:
    return tuple(x for x in value if isinstance(x, str)) if isinstance(value, list) else ()


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _moment(value: Any) -> datetime | None:
    """CC-Docket's askedAt: milliseconds since 1970."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _item(raw: Any, session: str) -> Item | None:
    raw = _dict(raw)
    content, meta = _dict(raw.get("content")), _dict(raw.get("meta"))
    if (raw.get("kind") not in KINDS or raw.get("status") != "open" or meta.get("isDeferred") is True
            or raw.get("response")):
        return None
    priority = meta.get("priority")
    return Item(
        id=_text(raw.get("id")), kind=raw["kind"], title=_text(raw.get("title")) or _text(raw.get("id")),
        session=session, context=_text(content.get("context")), options=_texts(content.get("options")),
        steps=_texts(content.get("steps")), check=_text(content.get("check")),
        recommend=_text(meta.get("recommend")), because=_text(meta.get("because")),
        priority=priority if priority in PRIORITIES else "medium", blocks=_text(meta.get("blocks")),
        blocked=meta.get("ifUnanswered") == "blocked", asked_at=_moment(meta.get("askedAt")),
    )


def sessions(answer: Any) -> tuple[Session, ...]:
    """The owner's running sessions in an answer to GET /v1/targets."""
    targets = _dict(answer).get("targets")
    if not isinstance(targets, list):
        raise EponineError("Eponine's answer was not in the form Minuit expects")
    found = []
    for t in map(_dict, targets):
        # A shared project says only its name, and its owner's in place of the computer.
        if t.get("endedAt") is not None or t.get("access", "owner") != "owner":
            continue
        root = _text(t.get("project")) or _text(t.get("repoRoot")) or _text(t.get("root"))
        items = t.get("items")
        made = [_item(i, _text(t.get("name"))) for i in items] if isinstance(items, list) else []
        if root:
            found.append(Session(_text(t.get("machine")), normalize_root(root), tuple(i for i in made if i)))
    return tuple(found)


def _urgency(item: Item) -> tuple:
    return (not item.blocked, PRIORITIES.index(item.priority),
            item.asked_at or datetime.max.replace(tzinfo=UTC), item.id)


# -- the connection --------------------------------------------------------------------


@dataclass
class EponineClient:
    """Follows one person's queue in Eponine. `changed` is called when what is shown may differ."""

    key_file: Path
    changed: Callable[[], None] = lambda: None
    transport: httpx2.AsyncBaseTransport | None = None  # tests
    retry_s: float = RETRY_S
    settle_s: float = SETTLE_S
    steady_s: float = STEADY_S
    settings: Eponine | None = None
    machine: str = ""
    status: Status = Status()
    found: tuple[Session, ...] = ()
    _reading_since: float | None = None  # when this connection first gave the queue (time.monotonic)
    _task: asyncio.Task | None = field(default=None, repr=False)

    async def apply(self, settings: Eponine | None) -> None:
        """Start, stop or restart to match config.toml."""
        if settings is not None and not settings.waiting:
            settings = None
        if settings == self.settings:
            return
        await self.stop()
        self.settings, self.status, self.found = settings, Status(), ()
        if settings is not None:
            self.machine = settings.machine or await asyncio.to_thread(machine_name)
            self._task = asyncio.create_task(self._run(settings), name="eponine")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def waiting(self, root: str) -> Waiting | None:
        """What waits in a project, by its root; None when Eponine is off or not read yet."""
        if self.settings is None or not self.status.loaded or not root:
            return None
        items = [i for s in self.found if self._here(s) and same_root(s.root, root) for i in s.items]
        return Waiting(tuple(sorted(items, key=_urgency)), self.status.connected, f"{self.settings.url}/docket")

    def _here(self, session: Session) -> bool:
        return session.machine.casefold() == self.machine.casefold()

    def _set(self, status: Status, found: tuple[Session, ...]) -> None:
        if (status, found) != (self.status, self.found):
            if status.error and status.error != self.status.error:
                log.warning("Eponine: %s", status.error)
            elif status.connected and not self.status.connected:
                log.info("following Eponine")
            self.status, self.found = status, found
            self.changed()

    async def _run(self, settings: Eponine) -> None:
        delay = self.retry_s
        while True:
            self._reading_since = None
            try:
                await self._follow(settings)
                delay = self.retry_s
                await asyncio.sleep(self.settle_s)
                continue
            except Refused as exc:
                self._set(Status(error=str(exc)), ())
            except EponineError as exc:
                self._lost(str(exc))
            except httpx2.HTTPError as exc:
                if self._reading_since is not None and time.monotonic() - self._reading_since >= self.steady_s:
                    # A server restart or a tunnel ends a connection that worked. Only when a new
                    # one can't be made is that worth telling.
                    log.info("the connection to Eponine broke (%s); connecting again", type(exc).__name__)
                    delay = self.retry_s
                    await asyncio.sleep(self.settle_s)
                    continue
                self._lost(f"can't reach {settings.url} ({type(exc).__name__})")
            except Exception as exc:  # an optional part never stops the rest, or itself, for good
                log.exception("following Eponine failed")
                self._lost(f"reading Eponine failed ({type(exc).__name__})")
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_S)

    def _lost(self, error: str) -> None:
        self._set(Status(error=error, note=self.status.note, loaded=self.status.loaded), self.found)

    async def _follow(self, settings: Eponine) -> None:
        """Read the queue, and again after each change, until the stream ends."""
        key = await asyncio.to_thread(read_key, self.key_file)  # each time, so a new key is picked up
        # Redirects are not followed: the key goes to the address in config.toml and nowhere else.
        async with httpx2.AsyncClient(base_url=settings.url, headers={"Authorization": f"Bearer {key}"},
                                      timeout=httpx2.Timeout(20.0, read=READ_TIMEOUT_S), follow_redirects=False,
                                      transport=self.transport) as http:
            scopes = _dict(await self._get(http, "/v1/me")).get("scopes")
            can_answer = isinstance(scopes, list) and "answer" in scopes
            # Follow first, then read: nothing that changes in between is missed.
            async with http.stream("GET", "/v1/events", params={"maxSeconds": STREAM_S}) as stream:
                _check(stream)
                again = asyncio.Event()
                again.set()
                tasks = [asyncio.create_task(self._listen(stream, again)),
                         asyncio.create_task(self._read(http, again, can_answer))]
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                for task in done:
                    task.result()

    async def _listen(self, stream: httpx2.Response, again: asyncio.Event) -> None:
        async for line in stream.aiter_lines():
            if line.startswith("event:") and line[6:].strip() in CHANGES:
                again.set()

    async def _read(self, http: httpx2.AsyncClient, again: asyncio.Event, can_answer: bool) -> None:
        while True:
            await again.wait()
            again.clear()
            found = sessions(await self._get(http, "/v1/targets"))
            self._set(Status(connected=True, loaded=True, note=self._note(found, can_answer)), found)
            if self._reading_since is None:
                self._reading_since = time.monotonic()
            await asyncio.sleep(self.settle_s)

    def _note(self, found: tuple[Session, ...], can_answer: bool) -> str | None:
        if can_answer:
            return "this key can also answer; Minuit never does, so a see-only key is safer"
        if found and not any(self._here(s) for s in found):
            return (f"no running session is on this computer ({self.machine}); if Eponine knows it by "
                    "another name, set machine")
        return None

    async def _get(self, http: httpx2.AsyncClient, path: str) -> Any:
        response = await http.get(path)
        _check(response)
        try:
            return response.json()
        except ValueError:
            raise EponineError("the address answered, but not as Eponine does; check url") from None


def _check(response: httpx2.Response) -> None:
    code = response.status_code
    if code == 401:
        raise Refused("Eponine doesn't accept the key: it is unknown, revoked or expired")
    if code == 403:
        raise Refused("Eponine refused the key: it needs a client key that can see")
    if 300 <= code < 400:
        raise EponineError("the address answered with a redirect, perhaps to a sign-in page; "
                           "Minuit needs Eponine's /v1 addresses without one")
    if code != 200:
        raise EponineError(f"Eponine answered {code}")
