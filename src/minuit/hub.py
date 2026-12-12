"""Fan events out to every open live-update connection."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

log = logging.getLogger("minuit.hub")


class Hub:
    def __init__(self, queue_size: int = 1000):
        self.queue_size = queue_size
        self._subscribers: set[asyncio.Queue] = set()

    def publish(self, message: dict[str, Any]) -> None:
        """Deliver to every subscriber. A subscriber that has fallen behind gets a resync marker."""
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                # The client stopped reading. Drop its backlog and tell it to reload,
                # rather than silently losing events or growing without limit.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"type": "resync"})
                log.warning("a live-update client fell behind; told it to resync")

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)
