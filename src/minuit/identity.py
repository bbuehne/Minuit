"""Which project a folder belongs to, by the rule Minuit shares with CC-Docket, Eponine and Folio.

A project is its root folder: the main working tree of the git repository (a linked
worktree counts as its main repository; a submodule is its own project), written one
way everywhere so that tools can match it. Minuit's registered folders always hold a
beads tracker, so where git gives no root the folder itself is the root.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_UNC_LONG = re.compile(r"^[\\/]{2}[?.][\\/]UNC[\\/]", re.IGNORECASE)
_DRIVE_LONG = re.compile(r"^[\\/]{2}[?.][\\/](?=[A-Za-z]:)")
_DRIVE = re.compile(r"^[A-Za-z]:")
_NETWORK = re.compile(r"^[\\/]{2}[^\\/]")


def normalize_root(given: str) -> str:
    """A folder's path written the shared way. Text only: the disk is never read, so a path
    that came from elsewhere can't make Minuit reach for a network share."""
    path = _DRIVE_LONG.sub("", _UNC_LONG.sub(r"\\\\", given))
    network = bool(_NETWORK.match(path))
    windows = network or bool(_DRIVE.match(path))
    floor = 2 if network else 1 if windows else 0  # what ".." can't climb above
    if windows and not network and path[2:3] not in ("\\", "/"):
        path = f"{path[:2]}\\{path[2:]}"
    parts: list[str] = []
    for part in re.split(r"[\\/]+" if windows else r"/+", path):
        if part == "..":
            if len(parts) > floor:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    if network:
        return "\\\\" + "\\".join(parts)
    if windows:
        return f"{parts[0].upper()}\\" + "\\".join(parts[1:])
    return "/" + "/".join(parts)


def same_root(one: str, other: str) -> bool:
    """Whether two normalized roots are the same folder: letter case counts only on Linux."""
    if not one or not other:
        return False
    if one == other:
        return True
    windows = all(_DRIVE.match(p) or p.startswith("\\\\") for p in (one, other))
    return (windows or sys.platform == "darwin") and one.casefold() == other.casefold()


def project_root(folder: Path) -> str:
    """The root of the project a folder on this computer belongs to. Reads `.git` itself
    rather than run git. Links are not resolved: the path stays as it was given."""
    start = Path(os.path.abspath(folder))
    for here in (start, *start.parents):
        git = here / ".git"
        try:
            if (git / "HEAD").is_file():
                return normalize_root(str(here))
            if git.is_file():
                return normalize_root(str(_main_tree(here, git) or start))
        except (OSError, ValueError):
            break
    return normalize_root(str(start))


def _main_tree(tree: Path, git_file: Path) -> Path | None:
    """The main working tree of the one whose `.git` is a file: a linked worktree or a submodule."""
    text = git_file.read_text(encoding="utf-8").strip()
    if not text.startswith("gitdir:"):
        return None
    git_dir = Path(os.path.normpath(tree / text.removeprefix("gitdir:").strip()))
    if not (git_dir / "HEAD").is_file():
        return None
    common_file = git_dir / "commondir"
    common = git_dir
    if common_file.is_file():
        common = Path(os.path.normpath(git_dir / common_file.read_text(encoding="utf-8").strip()))
    # A submodule's git folder is inside the outer repository's .git: it is its own project.
    return common.parent if common.name == ".git" else tree
