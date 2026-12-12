"""Read-only and the maintenance notice (backend task 003; docs/CONTRACT.md section 8, docs/API.md
section 18): the commands, writes refused and reads served, both surviving a restart, the loops
that pause, and a backup that never carries them."""

import asyncio
import io
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.backup import DUMP_OPTIONS
from src.core import operating
from src.core.operating import Maintenance, Mode, ModeCache
from src.core.operating import __main__ as command
from src.core.operating.web import ALLOWED_IN_READ_ONLY, refused_in_read_only
from src.main import create_app
from src.modules.auth import cleanup
from src.modules.files import service as files
from src.modules.notifications import scheduler as scheduler_module
from src.modules.notifications.scheduler import run_scheduler_loop
from tests.factories import create_apartment, create_building, create_membership, create_user

NOW = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
SRC = Path(__file__).resolve().parents[2] / "src"


@pytest.fixture
def factory(db_session: AsyncSession) -> Callable[[], AsyncIterator[AsyncSession]]:
    @asynccontextmanager
    async def sessions() -> AsyncIterator[AsyncSession]:
        yield db_session

    return sessions


@pytest.fixture
def confirmations(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The command's questions to the running backend, which applies everything at once."""
    asked: list[bool] = []

    async def confirm(read_only: bool) -> str:
        asked.append(read_only)
        return "applied"

    monkeypatch.setattr(command, "_confirm", confirm)
    monkeypatch.setattr(operating, "utcnow", lambda: NOW)
    return asked


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> ModeCache:
    """The cache of this process, fresh for the test (the app reads it on every request)."""
    fresh = ModeCache()
    monkeypatch.setattr(operating, "CACHE", fresh)
    return fresh


async def _answer(value):
    return value


async def _run(factory, name: str, starts: str = "", ends: str = "") -> dict:
    out = io.StringIO()
    code = await command.operate(
        name, factory, starts_at=starts, ends_at=ends, out=out, json_output=True
    )
    line = json.loads(out.getvalue())
    assert line["exit_code"] == code and line["command"] == name
    return line


async def _set_notice(factory, starts: str = "2027-01-05T00:00:00Z", ends: str = "") -> dict:
    return await _run(factory, "maintenance-set", starts, ends or "2027-01-05T03:00:00Z")


# --- The commands ---------------------------------------------------------------------------------


async def test_a_new_installation_is_writable_without_a_notice(factory, confirmations) -> None:
    line = await _run(factory, "status")

    assert line["result"] == {"read_only": False, "read_only_since": None, "maintenance": None}


async def test_read_only_on_and_off_return_once_the_backend_applies_them(
    factory, confirmations
) -> None:
    on = await _run(factory, "read-only-on")
    again = await _run(factory, "read-only-on")
    off = await _run(factory, "read-only-off")

    assert on["result"]["read_only"] is True
    assert on["result"]["read_only_since"] == "2027-01-04T12:00:00Z"
    assert again["result"] == on["result"]  # no change, the time it began stays
    assert off["result"] == {"read_only": False, "read_only_since": None, "maintenance": None}
    assert confirmations == [True, True, False]  # every switch asks, a repeated one too


async def test_without_a_backend_in_the_container_the_command_warns(
    factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing_answers() -> None:
        return None

    async def no_wait(seconds: float) -> None:
        return None

    clock = iter(range(100))
    monkeypatch.setattr(command, "_backend_read_only", nothing_answers)
    monkeypatch.setattr(command, "_sleep", no_wait)
    monkeypatch.setattr(command, "_monotonic", lambda: float(next(clock)))

    line = await _run(factory, "read-only-on")

    assert line["exit_code"] == 0 and line["result"]["read_only"] is True
    assert line["warnings"] == [
        "no backend answers in this container; it applies the mode when it starts"
    ]


async def test_a_backend_that_does_not_apply_it_is_unavailable(
    factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def still_writable() -> bool:
        return False

    clock = [0.0]

    async def wait(seconds: float) -> None:
        clock[0] += 3.0  # each question and its wait take 3 s

    monkeypatch.setattr(command, "_backend_read_only", still_writable)
    monkeypatch.setattr(command, "_sleep", wait)
    monkeypatch.setattr(command, "_monotonic", lambda: clock[0])

    line = await _run(factory, "read-only-on")

    assert (line["exit_code"], line["error"]["code"]) == (3, "UNAVAILABLE")
    assert clock[0] == 12.0  # asked until the 10 s had passed, not 10 s of naps
    assert (await _run(factory, "status"))["result"]["read_only"] is True  # stored all the same

    monkeypatch.setattr(command, "_backend_read_only", lambda: _answer(True))
    # Nothing changes in the database, and still it asks the backend.
    retry = await _run(factory, "read-only-on")
    assert retry["exit_code"] == 0


async def test_a_backend_that_answers_with_an_error_is_not_no_backend(
    factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]

    async def wait(seconds: float) -> None:
        clock[0] += 1.0

    monkeypatch.setattr(command, "_backend_read_only", lambda: _answer("error"))
    monkeypatch.setattr(command, "_sleep", wait)
    monkeypatch.setattr(command, "_monotonic", lambda: clock[0])

    line = await _run(factory, "read-only-on")

    assert (line["exit_code"], line["error"]["code"]) == (3, "UNAVAILABLE")


async def test_the_confirmation_reads_the_backend_until_it_applies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter([None, False, True])

    async def backend() -> bool | None:
        return next(answers)

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(command, "_backend_read_only", backend)
    monkeypatch.setattr(command, "_sleep", no_wait)

    assert await command._confirm(True) == "applied"


async def test_a_maintenance_notice_is_set_replaced_and_cleared(factory, confirmations) -> None:
    first = await _set_notice(factory)
    second = await _set_notice(factory, "2027-01-07T02:00:00+02:00", "2027-01-07T05:00:00+02:00")
    cleared = await _run(factory, "maintenance-clear")

    assert first["result"]["maintenance"] == {
        "starts_at": "2027-01-05T00:00:00Z",
        "ends_at": "2027-01-05T03:00:00Z",
    }
    assert second["result"]["maintenance"] == {
        "starts_at": "2027-01-07T00:00:00Z",
        "ends_at": "2027-01-07T03:00:00Z",
    }
    assert cleared["result"]["maintenance"] is None
    assert confirmations == []  # the notice needs no confirmation


@pytest.mark.parametrize(
    ("starts", "ends"),
    [
        ("2027-01-05T03:00:00Z", "2027-01-05T00:00:00Z"),  # the end before the start
        ("2027-01-04T08:00:00Z", "2027-01-04T11:00:00Z"),  # the end has passed
        ("2027-01-05T00:00:00", "2027-01-05T03:00:00"),  # no zone
        ("2027-01-05T00:00:00Z", "2027-01-13T00:00:00Z"),  # longer than 7 days
        ("2027-01-20T00:00:00Z", "2027-01-20T03:00:00Z"),  # more than 14 days ahead
        ("tomorrow", "2027-01-05T03:00:00Z"),  # not ISO 8601
    ],
)
async def test_a_notice_against_the_rules_is_invalid_input(
    factory, confirmations, starts: str, ends: str
) -> None:
    line = await _run(factory, "maintenance-set", starts, ends)

    assert (line["exit_code"], line["error"]["code"]) == (2, "INVALID_INPUT")
    assert (await _run(factory, "status"))["result"]["maintenance"] is None


async def test_a_notice_that_has_ended_is_no_longer_shown(
    factory, confirmations, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _set_notice(factory)
    monkeypatch.setattr(operating, "utcnow", lambda: NOW + timedelta(days=1))

    assert (await _run(factory, "status"))["result"]["maintenance"] is None


def test_an_ended_notice_is_not_shown() -> None:
    mode = Mode(maintenance=Maintenance(NOW - timedelta(hours=3), NOW))

    assert mode.notice(NOW) is None
    assert mode.notice(NOW - timedelta(seconds=1)) == mode.maintenance


# --- The app --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "refused"),
    [
        ("GET", "/api/v1/communication/posts", False),
        ("HEAD", "/api/v1/communication/posts", False),
        ("OPTIONS", "/api/v1/communication/posts", False),
        ("POST", "/api/v1/communication/posts", True),
        ("PATCH", "/api/v1/property/me/locale", True),
        ("PUT", "/api/v1/settings", True),
        ("DELETE", "/api/v1/documents/1", True),
        ("POST", "/api/v1/auth/registration", True),
        ("POST", "/api/v1/notifications/unsubscribe", True),
        ("POST", "/api/v1/notifications/telegram/webhook", True),
        ("POST", "/api/v1/auth/password/login", False),
        ("POST", "/api/v1/auth/magic-link", False),
        ("POST", "/api/v1/auth/magic-link/redeem", False),
        ("POST", "/api/v1/auth/refresh", False),
        ("POST", "/api/v1/auth/logout", False),
        ("DELETE", "/api/v1/auth/sessions", False),
        ("DELETE", "/api/v1/auth/sessions/5f0c", False),
        ("DELETE", "/api/v1/auth/sessions/5f0c/x", True),
        ("POST", "/api/v1/translations", False),
    ],
)
def test_only_signing_in_and_out_and_translating_may_write_in_read_only(
    method: str, path: str, refused: bool
) -> None:
    assert refused_in_read_only(method, path) is refused


def test_every_route_allowed_in_read_only_exists() -> None:
    """A renamed sign-in route would otherwise be refused in read-only without a sign."""
    paths = create_app().openapi()["paths"]
    for method, pattern in ALLOWED_IN_READ_ONLY:
        # A path parameter of the route stands for one segment, as in the pattern.
        assert any(
            method.lower() in operations and pattern.fullmatch(re.sub(r"\{[^}]+\}", "x", path))
            for path, operations in paths.items()
        ), (method, pattern.pattern)


async def _resident(db_session: AsyncSession) -> dict[str, str]:
    building = await create_building(db_session)
    apartment = await create_apartment(db_session, building, "1")
    user = await create_user(db_session, building, "Mari Maasikas")
    await create_membership(db_session, user, apartment)
    return {"X-Demo-User-Id": str(user.id)}


POST = {"post_type": "FORUM_TOPIC", "title": "Hi", "body": "Hello"}


async def test_read_only_refuses_a_write_and_serves_a_read_after_a_restart(
    db_app: FastAPI,
    api_client: AsyncClient,
    db_session: AsyncSession,
    factory,
    confirmations,
    cache: ModeCache,
) -> None:
    headers = await _resident(db_session)
    await _run(factory, "read-only-on")
    # A restarted process starts with an empty cache and reads the row before it serves.
    assert cache.mode.read_only is False
    await operating.load_at_start(factory)

    write = await api_client.post("/api/v1/communication/posts", json=POST, headers=headers)
    read = await api_client.get("/api/v1/communication/posts", headers=headers)
    mode = await api_client.get("/api/v1/operating-mode")

    assert write.status_code == 503
    assert write.json()["error_code"] == "READ_ONLY"
    assert read.status_code == 200
    assert mode.json() == {"read_only": True, "maintenance": None}

    await _run(factory, "read-only-off")
    await operating.refresh_mode(factory)

    again = await api_client.post("/api/v1/communication/posts", json=POST, headers=headers)
    assert again.status_code == 201, again.text


async def test_the_notice_survives_a_restart_and_reaches_the_client_without_sign_in(
    db_app: FastAPI, api_client: AsyncClient, factory, confirmations, cache: ModeCache
) -> None:
    await _set_notice(factory)
    await operating.load_at_start(factory)

    response = await api_client.get("/api/v1/operating-mode")

    assert response.status_code == 200
    assert response.json() == {
        "read_only": False,
        "maintenance": {"starts_at": "2027-01-05T00:00:00Z", "ends_at": "2027-01-05T03:00:00Z"},
    }


async def test_an_app_that_cannot_read_the_mode_does_not_start(
    cache: ModeCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def broken() -> AsyncIterator[AsyncSession]:
        raise OSError("the database is down")
        yield  # pragma: no cover

    slept: list[float] = []

    async def wait(seconds: float) -> None:
        slept.append(seconds)

    clock = iter(range(1000))
    monkeypatch.setattr(operating, "_sleep", wait)
    monkeypatch.setattr(operating, "START_READ_SECONDS", 3.0)
    monkeypatch.setattr(operating, "_monotonic", lambda: float(next(clock)))

    with pytest.raises(OSError, match="down"):
        await operating.load_at_start(broken)
    assert slept  # it retried before it gave up


async def test_the_loop_reads_the_mode_and_keeps_the_last_one_on_a_failure(
    factory, db_session: AsyncSession, cache: ModeCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operating.set_read_only(db_session, True, NOW)
    passes = iter([factory, None])  # the second pass fails: no factory

    def provider():
        return next(passes)

    sleeps: list[float] = []

    async def wait(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(operating, "_sleep", wait)

    with pytest.raises(asyncio.CancelledError):
        await operating.run_refresh_loop(provider)

    assert cache.mode.read_only is True  # read, then kept through the failed pass


# --- Loops and backups ----------------------------------------------------------------------------


def test_every_loop_says_what_it_does_in_read_only() -> None:
    """docs/ARCHITECTURE.md section 20: a new loop joins PAUSED_IN_READ_ONLY or
    RUNNING_IN_READ_ONLY, and a paused one checks writes_paused()."""
    registered: dict[str, Path] = {}
    for path in SRC.rglob("*.py"):
        for name in re.findall(r'register_loop\(\s*"([a-z-]+)"', path.read_text()):
            registered[name] = path
    paused, running = operating.PAUSED_IN_READ_ONLY, operating.RUNNING_IN_READ_ONLY

    assert not paused & running
    assert set(registered) == paused | running
    for name in paused:
        assert "writes_paused()" in registered[name].read_text(), name


async def test_a_loop_that_writes_skips_its_pass_in_read_only_and_stays_fresh(
    cache: ModeCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.mode = Mode(read_only=True, read_only_since=NOW)
    ticks: list[str] = []
    beats: list[str] = []

    class Scheduler:
        async def tick(self) -> None:
            ticks.append("tick")

    async def stop(seconds: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler_module, "_sleep", stop)
    monkeypatch.setattr(
        scheduler_module, "register_loop", lambda name, interval: lambda: beats.append(name)
    )

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler_loop(Scheduler())  # type: ignore[arg-type]

    assert ticks == []
    assert beats == ["notifications-scheduler"]  # paused, not stale


def test_a_backup_never_carries_the_operating_mode() -> None:
    """A restored installation (install.sh --restore, a hosting's export) starts writable; the
    dump options themselves: tests/app/test_backup.py."""
    assert "--exclude-table-data=core_operating_mode" in DUMP_OPTIONS


@pytest.mark.parametrize("read_only", [True, False])
@pytest.mark.parametrize("loop", ["auth-cleanup", "files-janitor"])
async def test_erasures_and_file_deletions_wait_while_read_only(
    cache: ModeCache, monkeypatch: pytest.MonkeyPatch, loop: str, read_only: bool
) -> None:
    """Task 013 (audit H-6): an erased account or a blob removed from the disk cannot come back,
    and a backup or a move may be copying them; both loops skip their pass, never their beat."""
    cache.mode = Mode(read_only=read_only, read_only_since=NOW if read_only else None)
    done: list[str] = []
    beats: list[str] = []

    async def record(*args: object, **kwargs: object) -> int:
        done.append("pass")
        return 0

    async def stop(seconds: float) -> None:
        raise asyncio.CancelledError

    module = cleanup if loop == "auth-cleanup" else files
    monkeypatch.setattr(module, "_sleep", stop)
    monkeypatch.setattr(module, "register_loop", lambda name, interval: lambda: beats.append(name))
    if loop == "auth-cleanup":
        monkeypatch.setattr(cleanup, "cleanup_tick", record)
        monkeypatch.setattr(cleanup, "erase_due_accounts", record)
        run = cleanup.run_cleanup_loop(lambda: None, lambda: None, lambda: None)  # type: ignore[arg-type,return-value]
    else:
        monkeypatch.setattr(files, "janitor_tick", record)
        run = files.run_janitor_loop(lambda: None, lambda: None)  # type: ignore[arg-type,return-value]

    with pytest.raises(asyncio.CancelledError):
        await run

    assert done == ([] if read_only else ["pass"] * (2 if loop == "auth-cleanup" else 1))
    assert beats == [loop]
    assert (loop in operating.PAUSED_IN_READ_ONLY) and loop not in operating.RUNNING_IN_READ_ONLY


class _NoDatabase:
    """A session factory for code that reaches the database only through patched services."""

    def __call__(self) -> "_NoDatabase":
        return self

    async def __aenter__(self) -> "_NoDatabase":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, *args: object, **kwargs: object) -> "_NoDatabase":
        return self

    def all(self) -> list:
        return []


async def test_a_pass_running_when_read_only_begins_erases_no_further_account(
    cache: ModeCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task 013 review F3: the loop checks the mode per pass; the erasures check it per account."""
    import uuid

    cache.mode = Mode(read_only=True, read_only_since=NOW)
    erased: list[uuid.UUID] = []

    class People:
        def __init__(self, session: object) -> None:
            pass

        async def accounts_due_for_erasure(self, now: datetime) -> list:
            return [(uuid.uuid4(), uuid.uuid4()), (uuid.uuid4(), uuid.uuid4())]

    monkeypatch.setattr(cleanup, "PeopleService", People)
    monkeypatch.setattr(cleanup, "AccountService", lambda *a: erased.append)  # never reached

    count = await cleanup.erase_due_accounts(_NoDatabase(), None, None)  # type: ignore[arg-type]

    assert (count, erased) == (0, [])


async def test_a_comparison_running_when_read_only_begins_removes_no_further_blob(
    cache: ModeCache,
) -> None:
    import uuid

    cache.mode = Mode(read_only=True, read_only_since=NOW)
    removed: list[uuid.UUID] = []

    class Disk:
        def blob_ages(self):  # type: ignore[no-untyped-def]
            return iter([(uuid.uuid4(), 10 * 86400.0), (uuid.uuid4(), 10 * 86400.0)])

        def remove(self, file_id: uuid.UUID) -> None:
            removed.append(file_id)

        def mark_reconciled(self) -> None:
            pass

    report = files.JanitorReport()
    await files._reconcile(_NoDatabase(), Disk(), report)  # type: ignore[arg-type]

    assert (removed, report.orphans_removed) == ([], 0)
