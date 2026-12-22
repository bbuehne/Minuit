"""Minuit's log file: what the console shows, kept in Minuit's own folder.

Started at login, Minuit has no window, so a warning printed there was lost
(minuit-cdk). The file is small and renews itself: at 1 MB it becomes
minuit.log.1, and the three newest old ones are kept.

Requests for pages are left out. They are many, and an address can hold what
someone searched for.
"""

from __future__ import annotations

import contextlib
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

NAME = "minuit.log"
MAX_BYTES = 1_000_000
OLD_FILES = 3
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class LogFile(RotatingFileHandler):
    """Rotates when it can. On Windows a file another program has open can't be renamed;
    then the log goes on growing, and no line is lost, until it can."""

    def __init__(self, path: Path):
        super().__init__(path, maxBytes=MAX_BYTES, backupCount=OLD_FILES, encoding="utf-8")
        self.setFormatter(logging.Formatter(FORMAT))
        self.addFilter(lambda record: record.name != "uvicorn.access")

    def doRollover(self) -> None:
        with contextlib.suppress(OSError):
            super().doRollover()
        if self.stream is None:
            self.stream = self._open()


def add(home: Path) -> Path | None:
    """Start writing the log to `home`. A log that can't be written never stops Minuit."""
    path = home / NAME
    try:
        home.mkdir(parents=True, exist_ok=True)
        handler = LogFile(path)
    except OSError as exc:
        logging.getLogger("minuit").warning("no log file: cannot write %s: %s", path, exc)
        return None
    logging.getLogger().addHandler(handler)
    return path
