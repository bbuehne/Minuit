"""Change signals in a beads repository.

The content of the embedded Dolt manifest (.beads/embeddeddolt/<db>/.dolt/noms/
manifest) changes on every bd write and never on a read. Its timestamp does
change on reads, so only the bytes are compared (docs/design.md, Change signals).
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

# On Windows, opening the manifest while Dolt replaces it fails with "Permission denied"
# for a few milliseconds (seen at 10 projects x 2,000 issues, minuit-51c). Read again
# before calling it a failure, which would mark the project stale and wait 5 s.
BUSY_RETRIES = 10
BUSY_WAIT = 0.05  # seconds between tries: half a second in all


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
    """SHA-256 of the manifest's bytes. Raises OSError if it cannot be read, after
    retrying a moment while Dolt holds it (PermissionError on Windows)."""
    path = manifest_path(repo)
    for attempt in range(BUSY_RETRIES + 1):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except PermissionError:
            if attempt == BUSY_RETRIES:
                raise
            time.sleep(BUSY_WAIT)
    raise AssertionError("unreachable")
