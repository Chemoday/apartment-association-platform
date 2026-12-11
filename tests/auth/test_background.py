"""Detached work of module auth (src/modules/auth/background.py): the queue and the early filter
of sign-in-link requests per address (audit RT-09)."""

import asyncio

import pytest

from src.modules.auth import background as background_module
from src.modules.auth.background import BackgroundWork, RecentPerAddress


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_an_address_is_admitted_up_to_its_limit_within_the_window() -> None:
    clock = Clock()
    recent = RecentPerAddress(3, 3600, clock)

    assert [recent.admit("198.51.100.1") for _ in range(4)] == [True, True, True, False]
    assert recent.admit("203.0.113.9"), "another address is counted apart"

    clock.now = 3600
    assert recent.admit("198.51.100.1"), "the window moved on"


def test_the_remembered_addresses_stay_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(background_module, "MAX_REMEMBERED_ADDRESSES", 2)
    recent = RecentPerAddress(1, 3600, Clock())

    for index in range(5):
        assert recent.admit(f"198.51.100.{index}")

    assert len(recent) == 2
    assert not recent.admit("198.51.100.4"), "the newest are kept"


async def test_a_full_queue_drops_ordinary_work_but_never_a_security_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(background_module, "MAX_PENDING", 0)
    work = BackgroundWork()
    done: list[str] = []

    async def note(name: str) -> None:
        done.append(name)

    work.spawn(note("magic-link"), name="magic-link")
    work.spawn(note("auth-mail"), name="auth-mail", droppable=False)
    await work.drain(within_seconds=5)
    await asyncio.sleep(0)

    assert done == ["auth-mail"]
