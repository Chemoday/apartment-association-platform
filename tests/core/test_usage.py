"""The monthly counters of stats/1 (docs/SCHEMA.md section 6, `core_usage_months`) and the
counting of every e-mail attempt by the plugin registry (docs/ARCHITECTURE.md section 19)."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.months import UtcMonth
from src.core.usage import EmailCounter, UsageCounter, add_usage, usage_of_month
from src.plugins import registry as registry_module
from src.plugins.registry import DeliveryResult, OutgoingMessage, PluginRegistry

DECEMBER = UtcMonth.of(datetime(2026, 12, 7, 10, tzinfo=UTC))


def _factory(session: AsyncSession):
    @asynccontextmanager
    async def factory():
        yield session

    return factory


def test_a_month_runs_from_its_first_instant_to_the_next_month() -> None:
    assert DECEMBER.label == "2026-12"
    assert (DECEMBER.start, DECEMBER.end) == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )
    january = UtcMonth.of(datetime(2027, 1, 1, tzinfo=UTC))
    assert january.previous() == DECEMBER
    # A local time just after midnight of the 1st is still the last day of the month in UTC.
    tallinn = datetime.fromisoformat("2026-12-01T01:30:00+02:00")
    assert UtcMonth.of(tallinn).label == "2026-11"


async def test_counters_add_up_per_month(db_session: AsyncSession) -> None:
    await add_usage(db_session, UsageCounter.EMAIL_SENT, now=datetime(2026, 11, 30, 23, tzinfo=UTC))
    for _ in range(2):
        await add_usage(db_session, UsageCounter.EMAIL_SENT, now=DECEMBER.start)
    await add_usage(db_session, UsageCounter.CHAT_MESSAGES, now=DECEMBER.start, amount=5)

    december = await usage_of_month(db_session, DECEMBER)
    assert december == {
        UsageCounter.EMAIL_SENT: 2,
        UsageCounter.EMAIL_FAILED: 0,
        UsageCounter.CHAT_MESSAGES: 5,
    }
    assert (await usage_of_month(db_session, DECEMBER.previous()))[UsageCounter.EMAIL_SENT] == 1


class _Channel:
    name = "email"

    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour

    async def send(self, message: OutgoingMessage) -> DeliveryResult:
        if self.behaviour == "raise":
            raise RuntimeError("a plugin bug")
        if self.behaviour == "hang":
            await asyncio.sleep(10)
        return DeliveryResult(ok=self.behaviour == "ok", error_code=None)

    def probe_name(self) -> str:
        return "the plugin's own"


MESSAGE = OutgoingMessage(
    address={"email": "a@example.com"}, locale="en", event_type="T", subject="s", body="b",
    deep_link="https://example.com",
)  # fmt: skip


async def _attempt(registry: PluginRegistry) -> None:
    channel = registry.channel("email")
    assert channel is not None
    try:
        async with asyncio.timeout(0.05):
            await channel.send(MESSAGE)
    except (RuntimeError, TimeoutError):
        pass


async def test_every_attempt_of_the_email_channel_is_counted(db_session: AsyncSession) -> None:
    counted: list[bool] = []

    async def count(ok: bool) -> None:
        counted.append(ok)

    for behaviour in ("ok", "refused", "raise", "hang"):
        registry = PluginRegistry()
        registry.register_channel(_Channel(behaviour))
        registry.count_email(count)
        await _attempt(registry)
        await registry.counted()
    assert counted == [True, False, False, False]

    registry = PluginRegistry()
    registry.register_channel(_Channel("ok"))
    registry.count_email(EmailCounter(lambda: _factory(db_session)))
    channel = registry.channel("email")
    assert channel is not None and channel.probe_name() == "the plugin's own"
    assert [c.name for c in registry.channels()] == ["email"]
    assert (await channel.send(MESSAGE)).ok
    await registry.counted()
    now = UtcMonth.of(datetime.now(UTC))
    assert (await usage_of_month(db_session, now))[UsageCounter.EMAIL_SENT] == 1


async def test_a_failure_to_count_never_fails_the_email(log_capture) -> None:
    @asynccontextmanager
    async def broken():
        raise ConnectionError("the database is down")
        yield

    registry = PluginRegistry()
    registry.register_channel(_Channel("ok"))
    registry.count_email(EmailCounter(lambda: broken))
    channel = registry.channel("email")
    assert channel is not None
    assert (await channel.send(MESSAGE)).ok
    await registry.counted()
    assert any(r.get("event") == "email_count_failed" for r in log_capture.records)


async def test_a_slow_count_never_turns_a_sent_email_into_a_timeout() -> None:
    """The count runs beside the send: a database that hangs cannot make the sender time out
    on an e-mail the server accepted (the dispatcher would send it again)."""
    release = asyncio.Event()
    counted: list[bool] = []

    async def hanging(ok: bool) -> None:
        await release.wait()
        counted.append(ok)

    registry = PluginRegistry()
    registry.register_channel(_Channel("ok"))
    registry.count_email(hanging)
    channel = registry.channel("email")
    assert channel is not None
    async with asyncio.timeout(0.05):
        assert (await channel.send(MESSAGE)).ok
    release.set()
    await registry.counted()
    assert counted == [True]


async def test_the_app_counts_its_emails(app, db_session: AsyncSession) -> None:
    """create_app wires the counter: an e-mail of the app adds to EMAIL_SENT."""
    app.state.plugin_registry.register_channel(_Channel("ok"))
    app.state.usage_session_factory = _factory(db_session)
    channel = app.state.plugin_registry.channel("email")
    assert channel is not None
    assert (await channel.send(MESSAGE)).ok
    await app.state.plugin_registry.counted()
    now = UtcMonth.of(datetime.now(UTC))
    assert (await usage_of_month(db_session, now))[UsageCounter.EMAIL_SENT] == 1


@pytest.mark.parametrize("name", ["telegram", "webpush"])
def test_other_channels_are_handed_out_unchanged(name: str) -> None:
    class Other:
        def __init__(self) -> None:
            self.name = name

        async def send(self, message: OutgoingMessage) -> DeliveryResult:
            return DeliveryResult(ok=True)

    registry = PluginRegistry()
    other = Other()
    registry.register_channel(other)

    async def count(ok: bool) -> None:
        raise AssertionError("only e-mails are counted")

    registry.count_email(count)
    assert registry.channel(name) is other


async def test_counts_never_pile_up_behind_a_stalled_database(
    monkeypatch: pytest.MonkeyPatch, log_capture
) -> None:
    release = asyncio.Event()
    counted: list[bool] = []

    async def hanging(ok: bool) -> None:
        await release.wait()
        counted.append(ok)

    monkeypatch.setattr(registry_module, "MAX_PENDING_COUNTS", 2)
    registry = PluginRegistry()
    registry.register_channel(_Channel("ok"))
    registry.count_email(hanging)
    channel = registry.channel("email")
    assert channel is not None
    for _ in range(3):
        assert (await channel.send(MESSAGE)).ok  # the third e-mail goes out, uncounted
    release.set()
    await registry.counted()
    assert counted == [True, True]
    assert any(r.get("event") == "email_count_dropped" for r in log_capture.records)


async def test_a_counter_of_a_newer_release_is_skipped(db_session: AsyncSession) -> None:
    """After a rollback the schema stays newer: a counter this release does not know must not
    fail the statistics."""
    await db_session.execute(
        text("ALTER TABLE core_usage_months DROP CONSTRAINT ck_core_usage_months_counter")
    )
    await db_session.execute(
        text("INSERT INTO core_usage_months VALUES ('SMS_SENT', :month, 4)"),
        {"month": DECEMBER.first_day},
    )
    await add_usage(db_session, UsageCounter.EMAIL_SENT, now=DECEMBER.start)

    counts = await usage_of_month(db_session, DECEMBER)
    assert counts[UsageCounter.EMAIL_SENT] == 1
    assert set(counts) == set(UsageCounter)
