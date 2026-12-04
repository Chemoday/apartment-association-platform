"""Heartbeats of the background loops (epic E17, task H3; docs/API.md section 16).

Each loop of the app process registers itself when it starts, with its own interval, and marks
every pass that ended without an exception. `/health/detail` reads them: a loop whose last
successful pass (or its start, before the first one) is older than three intervals and at least
five minutes is stale. One registry per process: an installation runs one app process.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

STALE_INTERVALS = 3
STALE_AT_LEAST_SECONDS = 300.0


@dataclass(frozen=True)
class LoopState:
    name: str
    interval_seconds: float
    last_success_age_seconds: float | None
    stale: bool


@dataclass
class _Loop:
    interval_seconds: float
    started_at: float
    last_success_at: float | None = None


class Heartbeats:
    """The loops of this process; `clock` is monotonic seconds (replaced in tests)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._loops: dict[str, _Loop] = {}

    def register(self, name: str, interval: timedelta | float) -> Beat:
        """Called once when a loop starts; a restarted loop starts afresh."""
        seconds = interval.total_seconds() if isinstance(interval, timedelta) else float(interval)
        self._loops[name] = _Loop(interval_seconds=seconds, started_at=self._clock())
        return Beat(self, name)

    def beat(self, name: str) -> None:
        loop = self._loops.get(name)
        if loop is not None:
            loop.last_success_at = self._clock()

    def snapshot(self) -> list[LoopState]:
        now = self._clock()
        states = []
        for name, loop in sorted(self._loops.items()):
            since = loop.last_success_at if loop.last_success_at is not None else loop.started_at
            limit = max(STALE_INTERVALS * loop.interval_seconds, STALE_AT_LEAST_SECONDS)
            age = None if loop.last_success_at is None else now - loop.last_success_at
            states.append(
                LoopState(
                    name=name,
                    interval_seconds=loop.interval_seconds,
                    last_success_age_seconds=age,
                    stale=now - since > limit,
                )
            )
        return states


@dataclass(frozen=True)
class Beat:
    """What a loop keeps after registering: `beat()` after every successful pass."""

    registry: Heartbeats
    name: str

    def __call__(self) -> None:
        self.registry.beat(self.name)


HEARTBEATS = Heartbeats()


def register_loop(name: str, interval: timedelta | float) -> Beat:
    """Register a loop of this process in the shared registry."""
    return HEARTBEATS.register(name, interval)


def snapshot() -> list[LoopState]:
    """The loops of this process, read through the shared registry (tests may replace it)."""
    return HEARTBEATS.snapshot()
