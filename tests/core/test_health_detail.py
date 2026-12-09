"""GET /health/detail and the probes that really run (epic E17 H4, docs/API.md section 16)."""

import asyncio
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.core import health, operating
from src.core import heartbeat as heartbeat_module
from src.core import probes as probes_module
from src.core.config import Settings
from src.core.domain_events import DomainEventRecord
from src.core.health import DetailCache, image_head
from src.core.heartbeat import Heartbeats
from src.core.instance import InstanceRecord
from src.core.probes import (
    Probe,
    ProbeFailed,
    ProbeRunner,
    database_write_probe,
)
from src.modules.files.service import LocalDisk
from src.modules.files.service import write_probe as files_write_probe
from src.plugins.common.email_smtp import SmtpEmailChannel

TOKEN = "health-token-of-the-test-at-least-32-bytes"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
INSTANCE = "test-instance"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def detail_app(db_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    db_app.state.settings = db_app.state.settings.model_copy(
        update={"HEALTH_TOKEN": Settings(HEALTH_TOKEN=TOKEN).HEALTH_TOKEN, "INSTANCE_ID": INSTANCE}
    )
    db_app.state.health_detail = DetailCache()
    monkeypatch.setattr(heartbeat_module, "HEARTBEATS", Heartbeats())
    return db_app


async def _with_marker(db_session: AsyncSession, instance_id: str = INSTANCE) -> None:
    db_session.add(InstanceRecord(id=1, instance_id=instance_id, demo=True))
    await db_session.flush()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token-of-the-test-at-least-32-b"},
        {"Authorization": TOKEN},
    ],
)
async def test_without_the_key_every_caller_gets_the_same_404(
    detail_app: FastAPI, api_client: AsyncClient, headers: dict
) -> None:
    response = await api_client.get("/health/detail", headers=headers)

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOT_FOUND"


async def test_without_the_setting_even_a_bearer_gets_404(
    db_app: FastAPI, api_client: AsyncClient
) -> None:
    assert not db_app.state.settings.HEALTH_TOKEN.get_secret_value()

    response = await api_client.get("/health/detail", headers=AUTH)

    assert response.status_code == 404


def test_a_short_key_is_refused_at_start_up() -> None:
    with pytest.raises(ValidationError, match="HEALTH_TOKEN"):
        Settings(HEALTH_TOKEN="too-short")


async def test_a_healthy_installation_answers_200_with_each_part(
    detail_app: FastAPI, api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _with_marker(db_session)
    heartbeat_module.HEARTBEATS.register("chat-purge", 60)()  # the fixture's own registry

    response = await api_client.get("/health/detail", headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"]["status"] == "ok"
    assert body["migrations"] == {"status": "ok", "database": image_head(), "image": image_head()}
    assert body["marker"] == {"status": "ok"}
    assert body["loops"] == [
        {
            "name": "chat-purge",
            "status": "ok",
            "interval_seconds": 60,
            "last_success_age_seconds": 0,
        }
    ]
    names = [probe["name"] for probe in body["probes"]]
    assert names[:2] == ["database_write", "files_write"]
    assert all(probe["status"] == "pending" for probe in body["probes"])
    assert body["outbox"]["status"] == "ok"
    assert body["operating"] == {"read_only": False, "read_only_since": None, "maintenance": None}
    assert body["checked_at"].endswith("Z")


async def test_read_only_shows_and_never_fails(
    detail_app: FastAPI,
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _with_marker(db_session)
    since = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)
    cache = operating.ModeCache()
    cache.mode = operating.Mode(read_only=True, read_only_since=since)
    monkeypatch.setattr(operating, "CACHE", cache)

    response = await api_client.get("/health/detail", headers=AUTH)

    assert response.status_code == 200, response.text
    assert response.json()["operating"] == {
        "read_only": True,
        "read_only_since": "2027-01-04T12:00:00Z",
        "maintenance": None,
    }


async def test_a_stale_loop_a_foreign_marker_and_a_late_outbox_answer_503(
    detail_app: FastAPI,
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    registry = Heartbeats(clock)
    monkeypatch.setattr(heartbeat_module, "HEARTBEATS", registry)
    registry.register("files-janitor", timedelta(hours=1))
    clock.now += 3 * 3600 + 1
    await _with_marker(db_session, "another-instance")
    db_session.add(
        DomainEventRecord(
            id=uuid.uuid4(),
            event_type="Whatever",
            payload={},
            occurred_at=datetime.now(UTC) - timedelta(minutes=11),
            next_attempt_at=datetime.now(UTC),
        )
    )
    await db_session.flush()

    response = await api_client.get("/health/detail", headers=AUTH)

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "failing"
    assert body["loops"][0]["status"] == "stale"
    assert body["loops"][0]["last_success_age_seconds"] is None
    assert body["marker"] == {"status": "mismatch"}
    assert body["outbox"]["status"] == "late"
    assert body["outbox"]["pending"] >= 1
    assert "another-instance" not in response.text


async def test_a_failing_probe_answers_503_with_its_code_only(
    detail_app: FastAPI, api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _with_marker(db_session)

    async def refused() -> None:
        raise ProbeFailed("SMTP_AUTH_FAILED")

    runner = ProbeRunner([Probe("email", timedelta(hours=1), 1.0, refused, "SMTP_UNAVAILABLE")])
    await runner.run_due()
    detail_app.state.probe_runner = runner

    response = await api_client.get("/health/detail", headers=AUTH)

    assert response.status_code == 503
    [probe] = response.json()["probes"]
    assert probe["status"] == "failing"
    assert probe["error_code"] == "SMTP_AUTH_FAILED"
    assert probe["interval_seconds"] == 3600


async def test_the_answer_is_computed_at_most_every_30_seconds() -> None:
    clock = Clock()
    cache = DetailCache(clock)
    calls = 0

    async def compute():
        nonlocal calls
        calls += 1
        return 200, {"n": calls}

    assert await cache.get(compute) == (200, {"n": 1})
    clock.now += 29
    assert await cache.get(compute) == (200, {"n": 1})
    clock.now += 2
    assert await cache.get(compute) == (200, {"n": 2})
    assert calls == 2


async def test_probes_run_when_due_and_map_failures_to_codes() -> None:
    clock = Clock()
    runs: list[str] = []

    async def ok() -> None:
        runs.append("ok")

    async def slow() -> None:
        await asyncio.sleep(1)

    async def broken() -> None:
        raise RuntimeError("smtp.example.com refused user@example.com")

    runner = ProbeRunner(
        [
            Probe("fine", timedelta(minutes=1), 1.0, ok, "X"),
            Probe("slow", timedelta(minutes=1), 0.01, slow, "X"),
            Probe("broken", timedelta(hours=1), 1.0, broken, "SMTP_UNAVAILABLE"),
        ],
        clock,
    )
    await runner.run_due()
    states = {state.name: state for state in runner.snapshot()}
    assert states["fine"].status == "ok" and states["fine"].error_code is None
    assert states["slow"].error_code == "TIMEOUT"
    assert states["broken"].error_code == "SMTP_UNAVAILABLE"

    clock.now += 61  # the minute probes are due again, the hourly one is not
    await runner.run_due()
    assert runs == ["ok", "ok"]
    assert {state.name: state.age_seconds for state in runner.snapshot()}["broken"] == 61


def test_probe_names_never_repeat() -> None:
    async def run() -> None: ...

    probe = Probe("email", timedelta(hours=1), 1.0, run, "X")
    with pytest.raises(ValueError, match="repeat"):
        ProbeRunner([probe, probe])


async def test_the_database_probe_writes_and_fails_on_a_read_only_database(
    db_engine: AsyncEngine, database_url: str
) -> None:
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    runner = ProbeRunner([database_write_probe(lambda: factory)])
    await runner.run_due()
    [state] = runner.snapshot()
    assert state.status == "ok", state.error_code

    async with factory() as session, session.begin():  # a lost row is put back
        await session.execute(text("DELETE FROM core_health_probe"))
    await ProbeRunner([database_write_probe(lambda: factory)]).run_due()
    async with factory() as session:
        assert await session.scalar(text("SELECT count(*) FROM core_health_probe")) == 1

    read_only_engine = create_async_engine(
        database_url,
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    try:
        read_only = async_sessionmaker(read_only_engine, expire_on_commit=False)
        failing = ProbeRunner([database_write_probe(lambda: read_only)])
        await failing.run_due()
        [state] = failing.snapshot()
    finally:
        await read_only_engine.dispose()
    assert state.status == "failing"
    assert state.error_code == "DATABASE_READ_ONLY"


async def test_the_files_probe_leaves_nothing_behind_and_fails_without_a_writable_tmp(
    tmp_path: Path,
) -> None:
    disk = LocalDisk(tmp_path)
    disk.ensure_layout()
    runner = ProbeRunner([files_write_probe(lambda: disk)])
    await runner.run_due()
    [state] = runner.snapshot()
    assert state.status == "ok"
    assert list(disk.tmp.iterdir()) == []

    broken = LocalDisk(tmp_path / "missing")  # no layout: tmp/ does not exist
    failing = ProbeRunner([files_write_probe(lambda: broken)])
    await failing.run_due()
    [state] = failing.snapshot()
    assert state.error_code == "FILES_NOT_WRITABLE"


async def test_the_email_probe_maps_a_refused_login_and_a_dead_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiosmtplib

    class FakeSmtp:
        outcome: Exception | None = None

        def __init__(self, **_kwargs) -> None: ...

        async def __aenter__(self):
            if isinstance(FakeSmtp.outcome, OSError):
                raise FakeSmtp.outcome
            return self

        async def __aexit__(self, *_exc) -> None: ...

        async def login(self, _username: str, _password: str) -> None:
            if FakeSmtp.outcome is not None:
                raise FakeSmtp.outcome

    monkeypatch.setattr(aiosmtplib, "SMTP", FakeSmtp)
    channel = SmtpEmailChannel(
        host="smtp.example.com",
        port=587,
        sender="KÜ <a@example.com>",
        tls="starttls",
        username="user",
        password="secret",
    )

    await channel.probe()  # logs in and quits, no message

    FakeSmtp.outcome = aiosmtplib.SMTPAuthenticationError(535, "bad credentials")
    with pytest.raises(ProbeFailed) as failure:
        await channel.probe()
    assert failure.value.error_code == "SMTP_AUTH_FAILED"

    FakeSmtp.outcome = ConnectionRefusedError()
    with pytest.raises(ProbeFailed) as failure:
        await channel.probe()
    assert failure.value.error_code == "SMTP_UNAVAILABLE"


async def test_the_probe_loop_beats_after_running_the_due_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beats = Heartbeats()
    monkeypatch.setattr(heartbeat_module, "HEARTBEATS", beats)
    ran = []

    async def run() -> None:
        ran.append(1)

    async def stop(_seconds: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(probes_module, "_sleep", stop)
    runner = ProbeRunner([Probe("p", timedelta(minutes=1), 1.0, run, "X")])

    with pytest.raises(asyncio.CancelledError):
        await probes_module.run_probe_loop(runner)

    assert ran == [1]
    [state] = beats.snapshot()
    assert state.name == "health-probe" and state.last_success_age_seconds is not None


def test_the_migration_status_compares_the_database_with_the_image() -> None:
    head = health.image_head()
    older = sorted(health.image_revisions())[0]

    assert health.migration_status(head) == "ok"
    assert health.migration_status(older) == "behind"  # the migration did not run
    assert health.migration_status("999") == "ahead"  # a rollback: the database is newer
    assert health.migration_status(None) == "unknown"


async def test_a_database_that_fails_or_hangs_counts_as_failing_within_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(INSTANCE_ID=INSTANCE)

    class Refusing:
        async def __aenter__(self):
            raise ConnectionRefusedError

        async def __aexit__(self, *_exc) -> None: ...

    parts = await health.database_parts(lambda: Refusing(), settings)
    assert parts.database.status == "failing"
    assert (parts.migrations.status, parts.marker.status, parts.outbox.status) == (
        "unknown",
        "unknown",
        "unknown",
    )

    released = asyncio.Event()

    class Hanging:
        async def __aenter__(self):
            await released.wait()

        async def __aexit__(self, *_exc) -> None: ...

    monkeypatch.setattr(health, "DATABASE_TIMEOUT_SECONDS", 0.05)
    started = asyncio.get_running_loop().time()
    parts = await health.database_parts(lambda: Hanging(), settings)
    assert asyncio.get_running_loop().time() - started < 1
    assert parts.database.status == "failing"
    released.set()


async def test_several_callers_at_once_share_one_computation() -> None:
    calls = 0

    async def compute():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return calls

    cache = DetailCache()
    results = await asyncio.gather(*(cache.get(compute) for _ in range(5)))

    assert results == [1] * 5
    assert calls == 1


async def test_a_probe_in_a_thread_still_running_past_its_timeout_is_not_started_again() -> None:
    """A thread on a hung disk cannot be stopped: one stuck thread, never one per minute."""
    clock = Clock()
    gate = threading.Event()
    ended = asyncio.Event()
    starts = 0

    async def stuck() -> None:
        nonlocal starts
        starts += 1
        await asyncio.to_thread(gate.wait, 5)
        ended.set()

    runner = ProbeRunner([Probe("files_write", timedelta(minutes=1), 0.01, stuck, "X")], clock)
    try:
        await runner.run_due()
        [state] = runner.snapshot()
        assert state.error_code == "TIMEOUT"

        await asyncio.sleep(0.05)  # the loop runs between passes, as the 60 s sleep does
        clock.now += 61
        await runner.run_due()  # the thread still hangs: no second one
        assert starts == 1
        assert runner.snapshot()[0].error_code == "TIMEOUT"
    finally:
        gate.set()
    await asyncio.wait_for(ended.wait(), 5)  # the thread ends, and with it the run
    await asyncio.sleep(0)
    clock.now += 61
    await runner.run_due()
    assert starts == 2


async def test_the_email_probe_logs_in_only_with_a_username_and_uses_the_tls_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiosmtplib

    seen: list[dict] = []
    logins: list[str] = []

    class FakeSmtp:
        def __init__(self, **kwargs) -> None:
            seen.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc) -> None: ...

        async def login(self, username: str, _password: str) -> None:
            logins.append(username)

    monkeypatch.setattr(aiosmtplib, "SMTP", FakeSmtp)
    for tls in ("starttls", "tls", "none"):
        channel = SmtpEmailChannel(
            host="smtp.example.com", port=25, sender="a@example.com", tls=tls, password="x"
        )
        await channel.probe()

    assert [(kw["use_tls"], kw["start_tls"]) for kw in seen] == [
        (False, True),
        (True, False),
        (False, False),
    ]
    assert logins == []  # no username: a send does not log in either


def test_the_e_mail_plugin_brings_its_probe() -> None:
    from src.plugins.registry import PluginRegistry

    registry = PluginRegistry(
        Settings(SMTP_HOST="smtp.example.com", SMTP_FROM="KÜ <a@example.com>")
    )
    registry.load(["common.email_smtp"])

    [probe] = registry.probes()
    assert probe.name == "email"
    assert probe.interval == timedelta(hours=1)
