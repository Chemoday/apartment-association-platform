"""Operator commands of the operating mode (docs/CONTRACT.md section 8; --json and the exit
codes: section 5).

    python -m src.core.operating status [--json]
    python -m src.core.operating read-only-on [--json]
    python -m src.core.operating read-only-off [--json]
    python -m src.core.operating maintenance-set --starts-at <time> --ends-at <time> [--json]
    python -m src.core.operating maintenance-clear [--json]

Each prints the mode after it ran. A change of read-only returns once the backend running in
the same container answers it on `GET /api/v1/operating-mode` (CONFIRM_SECONDS at most); without
a backend there (a one-off container, a stopped one) it warns, since the backend applies the mode
when it starts. A module of its own, so that `python -m` never runs the model module as __main__.
"""

import argparse
import asyncio
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime
from typing import Literal, TextIO

import httpx

from src.core import operating
from src.core.cli import (
    EXIT_INVALID,
    EXIT_UNAVAILABLE,
    Report,
    configure_cli_logging,
    database_of,
    run,
    settings_failed,
)
from src.core.config import get_settings
from src.core.domain_events import SessionFactory
from src.core.operating import (
    InvalidMaintenance,
    Mode,
    check_maintenance,
    clear_maintenance,
    read_mode,
    set_maintenance,
    set_read_only,
)

# The backend of this container, on the port of entrypoint.sh (docs/CONTRACT.md section 2: 8000).
BACKEND_URL = f"http://127.0.0.1:{os.environ.get('PORT', '8000')}/api/v1/operating-mode"
CONFIRM_SECONDS = 10.0
CONFIRM_INTERVAL_SECONDS = 0.5
_UTC = "%Y-%m-%dT%H:%M:%SZ"

_sleep = asyncio.sleep  # tests replace it
_monotonic = time.monotonic  # tests replace it


async def _backend_read_only() -> bool | Literal["error"] | None:
    """What the backend of this container applies: `error` when it answers without it, None
    when nothing answers there."""
    try:
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            response = await client.get(BACKEND_URL)
    except httpx.HTTPError:
        return None
    try:
        response.raise_for_status()
        return bool(response.json()["read_only"])
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return "error"


async def _confirm(read_only: bool) -> Literal["applied", "no_backend", "not_applied"]:
    """Ask the running backend until it applies `read_only`, CONFIRM_SECONDS at most."""
    deadline = _monotonic() + CONFIRM_SECONDS
    answered = False
    while True:
        applied = await _backend_read_only()
        answered = answered or applied is not None
        if applied is read_only:
            return "applied"
        if _monotonic() >= deadline:
            return "not_applied" if answered else "no_backend"
        await _sleep(CONFIRM_INTERVAL_SECONDS)


def _say(report: Report, mode: Mode, now: datetime) -> int:
    state = mode.state(now)
    since, notice = state.read_only_since, state.maintenance
    report.say(f"read-only: on since {since:{_UTC}}" if since else "read-only: off")
    report.say(
        "maintenance notice: none"
        if notice is None
        else f"maintenance notice: {notice.starts_at:{_UTC}} to {notice.ends_at:{_UTC}}"
    )
    return report.done(state.model_dump(mode="json"))


async def _change(
    command: str, session_factory: SessionFactory, report: Report, now: datetime, **times: str
) -> Mode | int:
    """The mode after the command, or the exit code of a refused notice."""
    async with session_factory() as session:
        if command == "status":
            return await read_mode(session)
        if command in ("read-only-on", "read-only-off"):
            return await set_read_only(session, command == "read-only-on", now)
        if command == "maintenance-clear":
            return await clear_maintenance(session, now)
        if command != "maintenance-set":
            raise ValueError(f"unknown command {command}")
        try:
            notice = check_maintenance(
                datetime.fromisoformat(times["starts_at"]),
                datetime.fromisoformat(times["ends_at"]),
                now,
            )
        except InvalidMaintenance as error:
            return report.fail(EXIT_INVALID, str(error))
        except ValueError:
            return report.fail(EXIT_INVALID, "a time is not ISO 8601, e.g. 2027-01-05T00:00:00Z")
        return await set_maintenance(session, notice, now)


async def operate(
    command: str,
    session_factory: SessionFactory,
    *,
    starts_at: str = "",
    ends_at: str = "",
    out: TextIO,
    json_output: bool = False,
) -> int:
    """Returns the exit code."""
    report = Report(command, json_output=json_output, out=out)
    now = operating.utcnow()
    mode = await _change(
        command, session_factory, report, now, starts_at=starts_at, ends_at=ends_at
    )
    if isinstance(mode, int):
        return mode
    # Asked on every switch, a repeated one too: a retry after exit code 3 must not pass unseen.
    # The session is closed while it waits.
    if command in ("read-only-on", "read-only-off"):
        confirmed = await _confirm(mode.read_only)
        if confirmed == "no_backend":
            report.warn("no backend answers in this container; it applies the mode when it starts")
        elif confirmed == "not_applied":
            return report.fail(
                EXIT_UNAVAILABLE,
                "the mode is stored, but the running backend did not apply it "
                f"within {CONFIRM_SECONDS:.0f} s",
            )
    return _say(report, mode, now)


def main(
    argv: list[str] | None = None,
    session_factory: Callable[[], SessionFactory] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.core.operating")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("status", "read-only and the maintenance notice"),
        ("read-only-on", "refuse every change until read-only-off"),
        ("read-only-off", "accept changes again"),
        ("maintenance-clear", "remove the maintenance notice"),
    ):
        commands.add_parser(name, help=text).add_argument("--json", action="store_true")
    notice = commands.add_parser("maintenance-set", help="show a notice of planned work")
    notice.add_argument("--starts-at", required=True, help="ISO 8601 with a zone, e.g. ...Z")
    notice.add_argument("--ends-at", required=True, help="ISO 8601 with a zone")
    notice.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = get_settings()
        configure_cli_logging(settings)
    except Exception:
        return settings_failed(args.command, json_output=args.json)
    factory, database = database_of(session_factory)
    return run(
        args.command,
        lambda: operate(
            args.command,
            factory,
            starts_at=getattr(args, "starts_at", ""),
            ends_at=getattr(args, "ends_at", ""),
            out=sys.stdout,
            json_output=args.json,
        ),
        json_output=args.json,
        database=database,
    )


if __name__ == "__main__":
    sys.exit(main())
