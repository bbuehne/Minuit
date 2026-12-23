"""The project files an issue's text names, for the Copy path (minuit-wf1)
and Open in Folio (minuit-zfv) buttons.

The text is written by agents, so a name in it is untrusted. Only a plain relative name
counts, and it is judged as text before the disk is touched: a network path in an issue must
not make this computer contact another one. A name that leads through a link is left out, so
nothing outside the project is ever listed. Files are looked up, never opened.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

MAX_LOOKED_UP = 200  # names checked on the disk for one issue
MAX_SHOWN = 20

# A run of characters file names in text are made of. Spaces end it: a name holding one is missed.
_WORD = re.compile(r"[\w.@+~%:/\\-]+")
_LINE = re.compile(r"(?::\d+){1,2}(?:-\d+)?$")  # docs/design.md:120, a.py:12:5, a.py:10-20
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,9}$")
_DEVICES = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³])(\..*)?", re.IGNORECASE)
_LINK_TAGS = (0xA000000C, 0xA0000003)  # Windows: a symbolic link, a junction. Not OneDrive's own files.


@dataclass(frozen=True)
class NamedFile:
    name: str  # as the issue says it, with "/"
    path: str  # in full, as this computer writes it
    folder: str = ""  # the one of the folders searched that holds it


def relative_name(word: str) -> str | None:
    """The word as a file's name inside a project, with "/", or None. Text only."""
    word = _LINE.sub("", word.rstrip(".:")).replace("\\", "/").removeprefix("./")
    if ":" in word or not _EXTENSION.search(word):
        return None  # a URL, a drive or a stream; or not written like a file
    parts = word.split("/")
    for part in parts:
        # An empty part is a leading "/" (or "//server"). Windows drops a dot at the end of a name.
        if not part or part.endswith(".") or part.startswith("~") or _DEVICES.fullmatch(part):
            return None
    return None if parts[0].lower() in (".git", ".beads") else word


def _is_file(folder: Path, name: str) -> bool:
    """Whether the folder holds this file, without following a link on the way to it."""
    here = folder
    parts = name.split("/")
    for i, part in enumerate(parts):
        here = here / part
        try:
            info = os.lstat(here)
        except (OSError, ValueError):
            return False
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in _LINK_TAGS:
            return False
        if not (stat.S_ISREG if i == len(parts) - 1 else stat.S_ISDIR)(info.st_mode):
            return False
    return True


def find_file(folders: Iterable[Path], name: str) -> NamedFile | None:
    """One file by a name `named_files` gave before, judged again: a request can hold any text."""
    if relative_name(name) != name:
        return None
    folder = next((f for f in folders if _is_file(f, name)), None)
    return NamedFile(name, str(folder / name), str(folder)) if folder is not None else None


def named_files(folders: Iterable[Path], texts: Iterable[str | None]) -> list[NamedFile]:
    """The files these texts name that one of the folders holds, in the order they are named."""
    names: dict[str, str] = {}
    for text in texts:
        for word in _WORD.findall(text or ""):
            name = relative_name(word)
            if name:
                names.setdefault(name.casefold() if os.name == "nt" else name, name)
    folders = list(dict.fromkeys(folders))
    found = []
    for name in list(names.values())[:MAX_LOOKED_UP]:
        folder = next((f for f in folders if _is_file(f, name)), None)
        if folder is not None:
            found.append(NamedFile(name, str(folder / name), str(folder)))
            if len(found) == MAX_SHOWN:
                break
    return found
