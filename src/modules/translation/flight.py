"""Single flight of translations in the process (docs/ARCHITECTURE.md 18).

An installation is one process, so residents who press "Translate" on a new notice at the same
moment are served by one call: the first request leads, the others wait for it and then read
its row from the cache. No database lock or transaction is held while they wait. When the
provider failed the leader, its followers get the same answer without a call of their own.
"""

import asyncio
from collections.abc import Hashable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field


@dataclass
class Flight:
    done: asyncio.Event = field(default_factory=asyncio.Event)
    # The provider failed the leader (503): the followers answer the same, without a call.
    unavailable: bool = False


class Flights:
    def __init__(self) -> None:
        self._running: dict[Hashable, Flight] = {}

    def running(self, key: Hashable) -> bool:
        return key in self._running

    async def follow(self, key: Hashable) -> Flight | None:
        """Wait for the running translation of `key` and return it; None when there is none."""
        flight = self._running.get(key)
        if flight is None:
            return None
        await flight.done.wait()
        return flight

    @contextmanager
    def lead(self, key: Hashable) -> Iterator[Flight]:
        """Mark `key` as running until the block ends (stored and committed, or failed). Call it
        right after `follow` returned None, with no await in between."""
        if key in self._running:
            raise RuntimeError("a translation of this key is already running")
        flight = Flight()
        self._running[key] = flight
        try:
            yield flight
        finally:
            del self._running[key]
            flight.done.set()
