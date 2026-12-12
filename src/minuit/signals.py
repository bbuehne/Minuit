"""Change signals in a beads repository.

The content of the embedded Dolt manifest (.beads/embeddeddolt/<db>/.dolt/noms/
manifest) changes on every bd write and never on a read. Its timestamp does
change on reads, so only the bytes are compared (docs/design.md, Change signals).
"""

from __future__ import annotations

import hashlib
from pathlib import Path


class SignalError(Exception):
    """The repository has no embedded Dolt manifest to watch."""


def manifest_path(repo: Path) -> Path:
    matches = sorted((Path(repo) / ".beads" / "embeddeddolt").glob("*/.dolt/noms/manifest"))
    if not matches:
        raise SignalError(
            f"no embedded Dolt manifest under {repo}/.beads/embeddeddolt; "
            "only embedded-mode beads repos are supported"
        )
    if len(matches) > 1:
        raise SignalError(f"more than one Dolt database under {repo}/.beads/embeddeddolt: {matches}")
    return matches[0]


def manifest_hash(repo: Path) -> str:
    """SHA-256 of the manifest's bytes. Raises OSError if it cannot be read."""
    return hashlib.sha256(manifest_path(repo).read_bytes()).hexdigest()
