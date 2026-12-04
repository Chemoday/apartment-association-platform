"""Heartbeats of the background loops (epic E17 H3, docs/API.md section 16)."""

import ast
import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from src.core import heartbeat as heartbeat_module
from src.core.heartbeat import Heartbeats
from src.modules.chat import purge as purge_module

SRC = Path(__file__).resolve().parents[2] / "src"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_loop_is_ok_while_its_passes_keep_coming() -> None:
    clock = Clock()
    beats = Heartbeats(clock)
    beat = beats.register("chat-purge", timedelta(minutes=1))
    clock.now += 50
    beat()
    clock.now += 290  # 290 s since the pass: within 5 minutes

    [state] = beats.snapshot()

    assert state.name == "chat-purge"
    assert state.interval_seconds == 60
    assert state.last_success_age_seconds == 290
    assert not state.stale


def test_a_loop_is_stale_after_three_intervals_and_at_least_five_minutes() -> None:
    clock = Clock()
    beats = Heartbeats(clock)
    beats.register("auth-cleanup", timedelta(hours=1))()  # one pass at once
    beats.register("chat-purge", 60)()

    clock.now += 301  # past 5 minutes: the minute loop is stale, the hourly one is not
    by_name = {state.name: state for state in beats.snapshot()}
    assert by_name["chat-purge"].stale
    assert not by_name["auth-cleanup"].stale

    clock.now += 3 * 3600  # past three hours
    assert all(state.stale for state in beats.snapshot())


def test_a_loop_without_a_successful_pass_counts_from_its_start() -> None:
    clock = Clock()
    beats = Heartbeats(clock)
    beats.register("registry-watch", timedelta(hours=6))

    [state] = beats.snapshot()
    assert state.last_success_age_seconds is None and not state.stale

    clock.now += 18 * 3600 + 1
    [state] = beats.snapshot()
    assert state.last_success_age_seconds is None and state.stale


def test_a_restarted_loop_starts_afresh_and_unknown_names_are_ignored() -> None:
    clock = Clock()
    beats = Heartbeats(clock)
    beats.register("chat-purge", 60)
    clock.now += 1000
    beats.register("chat-purge", 60)  # the task was started again
    beats.beat("no-such-loop")

    [state] = beats.snapshot()
    assert not state.stale


def _task_names_in_main() -> set[str]:
    tree = ast.parse((SRC / "main.py").read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "create_task":
            for keyword in node.keywords:
                if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                    names.add(keyword.value.value)
    return names


def _registered_loop_names() -> set[str]:
    names = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "register_loop"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                names.add(node.args[0].value)
    return names


def test_every_background_loop_of_the_app_registers_under_its_task_name() -> None:
    """A loop started in main.py without a heartbeat would be invisible to /health/detail."""
    tasks = _task_names_in_main()
    assert len(tasks) >= 12
    assert tasks <= _registered_loop_names()


async def test_a_real_loop_beats_after_a_successful_pass_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beats = Heartbeats()
    monkeypatch.setattr(heartbeat_module, "HEARTBEATS", beats)
    passes = iter([RuntimeError("database gone"), None])

    async def tick(_session_factory) -> None:
        outcome = next(passes)
        if outcome is not None:
            raise outcome

    sleeps = 0

    async def sleep(_seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        [state] = beats.snapshot()
        if sleeps == 1:  # after the failed pass
            assert state.last_success_age_seconds is None
        else:  # after the successful one
            assert state.last_success_age_seconds is not None
            raise asyncio.CancelledError

    monkeypatch.setattr(purge_module, "purge_tick", tick)
    monkeypatch.setattr(purge_module, "_sleep", sleep)

    with pytest.raises(asyncio.CancelledError):
        await purge_module.run_purge_loop(lambda: None)

    assert sleeps == 2
