"""Open in Folio (minuit-zfv): ask the Folio running on this computer to open a project file.

Off unless config.toml has `[folio] ask_to_open = true`. The one thing Minuit does on this
computer at a page's request, so the rules are strict (docs/design.md, Open in Folio):

- Only a page opened on this computer, and only while `proxy_port` is in use, so that what
  comes through a tunnel or proxy is known to come from elsewhere (minuit.access).
- Every click proves it comes from Minuit's own page: a key made for that file, which only
  that page holds, and an Origin equal to the address asked.
- The file is found again here, by the rules of files.py. Its name goes to Folio as data on
  standard input, never on a command line.
- Folio decides, and asks the person. It never says whether a file opened, nor does Minuit.

The protocol is Folio's ADR 0881: `folio --ask-open`, one JSON line in, one out. A Folio too
old for it ends with an error and no answer line, so only the answer line counts.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
from pathlib import Path

from fastapi import Request

from minuit import process
from minuit.files import NamedFile
from minuit.identity import normalize_root, same_root
from minuit.registry import Config, Folio, Project

log = logging.getLogger("minuit.openfile")

TIMEOUT_S = 8.0  # Folio ends within about 5 (2 for the line, 2 for its answer, and starting)
KEY_HEADER = "X-Minuit-Key"

ASKED = "Asked Folio. It may ask you first, in its own window."
NO_ANSWER = "Folio gave no usable answer. Opening files this way needs Folio 0.13 or newer."
NOT_FOUND = "Minuit can't find Folio on this computer. Set program under [folio] in config.toml."
REFUSALS = {
    "notRunning": "Folio isn't running, or it runs as administrator. Start it normally and try again.",
    "off": "Folio doesn't take such requests now. In Folio, turn on Settings > Connections > Programs may ask to open files.",
    "busy": "Folio is busy with another request. Try again in half a minute.",
    "invalid": "Folio does not accept this file's name or folder.",
}


def find_program(settings: Folio) -> Path | None:
    """The folio program: the one config.toml names, else on PATH, else where Folio installs
    itself. Not shutil.which: on Windows that also looks in the current folder."""
    if settings.program is not None:
        return settings.program if settings.program.is_file() else None
    name = "folio.exe" if os.name == "nt" else "folio"
    folders = [Path(p.strip('"')) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):  # PATH may be older than the install
        folders.append(Path(os.environ["LOCALAPPDATA"]) / "FolioApp" / "current" / "bin")
    for folder in folders:
        if folder.is_absolute():
            try:
                if (folder / name).is_file():
                    return folder / name
            except OSError:
                continue
    return None


def request_line(file: NamedFile, root: str) -> bytes:
    """The request: the project's root and the file's path in it. A file outside the root (the
    registered folder is a linked worktree) is asked for in the folder it was found in."""
    folder, path = file.folder, file.name
    here = normalize_root(folder)
    inside = here[len(root):]
    if root and same_root(here[:len(root)], root) and (not inside or inside[0] in "\\/"):
        folder, path = root, "/".join([*filter(None, re.split(r"[\\/]", inside)), file.name])
    # ASCII only: JSON's own escapes carry the rest, whatever the name holds.
    return json.dumps({"type": "file.askOpen", "protocol": 1, "client": "Minuit",
                       "project": folder, "path": path}).encode("ascii") + b"\n"


def read_answer(output: bytes) -> tuple[bool, str]:
    """(whether Folio took the request, what to tell the person)."""
    try:
        answer = json.loads(output.decode("utf-8"))
    except ValueError:
        return False, NO_ANSWER
    if not isinstance(answer, dict) or answer.get("protocol") != 1:
        return False, NO_ANSWER
    if answer.get("type") == "file.asked":
        return True, ASKED
    code = answer.get("code")
    if answer.get("type") == "file.refused" and isinstance(code, str):
        return False, REFUSALS.get(code, "Folio did not take the request.")
    return False, NO_ANSWER


class FileOpener:
    """Whether a page may offer the button, the keys its clicks carry, and asking Folio."""

    def __init__(self) -> None:
        self._secret = secrets.token_bytes(32)  # new each start: an old page must be reloaded
        self._asking = asyncio.Lock()

    @staticmethod
    def offered(request: Request, project: Project) -> bool:
        state = request.app.state
        config: Config = state.config
        return (not getattr(request.state, "remote", True) and config.folio.ask_to_open
                and state.proxy_port is not None and not project.remote)

    def key(self, slug: str, name: str) -> str:
        """Proves that Minuit showed this file's button on a page of its own."""
        return hmac.new(self._secret, json.dumps([slug, name]).encode("ascii"), hashlib.sha256).hexdigest()

    def from_own_page(self, request: Request, slug: str, name: str) -> bool:
        """Whether the request was sent by a page of this Minuit that showed this button."""
        host, server = request.headers.get("host", "").lower(), request.scope.get("server")
        # The guard let only a loopback Host through; here its port must be the one asked too.
        port = host.rsplit(":", 1)[1] if host.rfind(":") > host.rfind("]") else "80"
        if not server or port != str(server[1]):
            return False
        if request.headers.getlist("origin") != [f"{request.url.scheme}://{host}"]:
            return False
        if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
            return False
        return hmac.compare_digest(request.headers.get(KEY_HEADER, "").encode("utf-8"), self.key(slug, name).encode())

    async def ask(self, settings: Folio, file: NamedFile, root: str) -> tuple[bool, str]:
        if self._asking.locked():
            return False, REFUSALS["busy"]
        async with self._asking:
            return await asyncio.to_thread(self._ask, settings, file, root)

    @staticmethod
    def _ask(settings: Folio, file: NamedFile, root: str) -> tuple[bool, str]:
        program = find_program(settings)
        if program is None:
            return False, NOT_FOUND
        try:
            done = process.run([str(program), "--ask-open"], input=request_line(file, root), timeout_s=TIMEOUT_S)
        except (subprocess.TimeoutExpired, OSError) as exc:
            log.warning("asking Folio failed: %s", type(exc).__name__)
            return False, NO_ANSWER
        asked, message = read_answer(done.stdout)
        if not asked:
            log.info("Folio did not take a request to open a file (exit code %d)", done.returncode)
        return asked, message
