"""The start-up step `python -m src.core.startup migrate` (epic E17 H5, H6; docs/DEPLOYMENT.md
"The installation marker"): the marker before the migrations, the lock timeout, the exit codes."""

import asyncio

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.core import startup
from src.core.config import Settings
from src.core.migrations import alembic_config, image_head
from tests.db_utils import scratch_database

ID = "startup-test-a"
OTHER = "startup-test-b"
BEFORE_HEAD = "042"


def _settings(url: str, instance_id: str = ID, **extra: object) -> Settings:
    return Settings(DATABASE_URL=url, INSTANCE_ID=instance_id, **extra)


async def _scalar(url: str, query: str) -> object:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return await connection.scalar(text(query))
    finally:
        await engine.dispose()


async def _execute(url: str, *queries: str) -> None:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            for query in queries:
                await connection.execute(text(query))
    finally:
        await engine.dispose()


async def _migrate(url: str, revision: str) -> None:
    await asyncio.to_thread(command.upgrade, alembic_config(url), revision)


def _logged(log_capture, capfd: pytest.CaptureFixture[str]) -> str:
    """Alembic's env.py configures logging again, to stdout: read both."""
    return log_capture.raw + capfd.readouterr().out


async def _run(config: Settings) -> int:
    # startup.migrate calls asyncio.run (as in its container), so it runs outside this loop.
    return await asyncio.to_thread(startup.migrate, config)


async def test_a_new_database_is_migrated_and_left_for_the_claim(postgres_url: str) -> None:
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url)) == startup.EXIT_OK

        assert await _scalar(url, "SELECT version_num FROM alembic_version") == image_head()
        # The marker is written later, by the full check with the files directory.
        assert await _scalar(url, "SELECT count(*) FROM core_instance") == 0


@pytest.mark.parametrize(
    ("marker", "extra", "reason"),
    [
        ((OTHER, True), {}, "DATABASE_OF_ANOTHER_INSTANCE"),
        ((ID, False), {"DEMO_MODE_ENABLED": True}, "DEMO_ON_REAL_DATA"),
        ((ID, True), {"DEMO_MODE_ENABLED": False, "ENVIRONMENT": "prod"}, "REAL_ON_DEMO_DATA"),
    ],
)
async def test_a_refused_marker_stops_before_any_migration(
    postgres_url: str,
    marker: tuple[str, bool],
    extra: dict,
    reason: str,
    log_capture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    async with scratch_database(postgres_url) as url:
        await _migrate(url, BEFORE_HEAD)
        instance_id, demo = marker
        await _execute(
            url,
            "INSERT INTO core_instance (id, instance_id, demo) "
            f"VALUES (1, '{instance_id}', {str(demo).lower()})",
        )

        assert await _run(_settings(url, **extra)) == startup.EXIT_MARKER_REFUSED

        # Not one migration ran on the database of the other installation.
        assert await _scalar(url, "SELECT version_num FROM alembic_version") == BEFORE_HEAD
        assert reason in _logged(log_capture, capfd)


async def test_an_invalid_instance_id_is_refused_before_the_database_is_touched(
    postgres_url: str,
) -> None:
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url, instance_id="")) == startup.EXIT_MARKER_REFUSED
        assert await _scalar(url, "SELECT to_regclass('alembic_version') IS NULL")


async def test_an_unreachable_database_exits_12(log_capture) -> None:
    url = "postgresql+asyncpg://app:wrong@127.0.0.1:1/app"

    assert await _run(_settings(url)) == startup.EXIT_DATABASE_UNREACHABLE
    assert "database_unreachable" in log_capture.raw
    assert "wrong" not in log_capture.raw


async def test_a_failing_migration_exits_11_without_its_text(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, log_capture
) -> None:
    def broken(_url: str) -> None:
        raise RuntimeError("duplicate key value (email)=(someone@example.com)")

    monkeypatch.setattr(startup, "run_startup_migrations", broken)
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url)) == startup.EXIT_MIGRATION_FAILED

    assert '"reason": "ERROR"' in log_capture.raw
    assert "someone@example.com" not in log_capture.raw


def test_the_command_takes_only_migrate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(startup, "configure_logging", lambda **_kwargs: None)
    assert startup.main([]) == 2
    assert startup.main(["upgrade"]) == 2
