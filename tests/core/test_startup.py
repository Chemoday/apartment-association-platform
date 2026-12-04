"""The start-up step `python -m src.core.startup migrate` (epic E17 H5, H6; docs/DEPLOYMENT.md
"The installation marker"): the marker before the migrations, the lock timeout, the exit codes."""

import asyncio
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

import src.core.database as database_module
from src.core import startup
from src.core.config import Settings
from src.core.exit_codes import (
    EXIT_DATABASE_UNREACHABLE,
    EXIT_MARKER_REFUSED,
    EXIT_MIGRATION_FAILED,
    EXIT_OK,
)
from src.core.instance import __main__ as instance_command
from src.core.migrations import alembic_config, image_head
from tests.db_utils import scratch_database

ID = "startup-test-a"
OTHER = "startup-test-b"
BEFORE_HEAD = "042"
UNREACHABLE = "postgresql+asyncpg://app:wrong@127.0.0.1:1/app"


@pytest.fixture(autouse=True)
def short_connect_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A database that accepts no connection is given up after a moment, not 30 seconds."""
    monkeypatch.setattr(database_module, "CONNECT_WAIT_SECONDS", 0.3)


def _settings(url: str, files: Path, instance_id: str = ID, **extra: object) -> Settings:
    return Settings(DATABASE_URL=url, INSTANCE_ID=instance_id, FILES_DIR=str(files), **extra)


def _logged(log_capture, capfd: pytest.CaptureFixture[str]) -> str:
    """Alembic's env.py configures logging again, to stdout: read both."""
    return log_capture.raw + capfd.readouterr().out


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


async def _run(config: Settings) -> int:
    # startup.migrate calls asyncio.run (as in its container), so it runs outside this loop.
    return await asyncio.to_thread(startup.migrate, config)


async def test_a_new_database_is_migrated_and_left_for_the_claim(
    postgres_url: str, tmp_path: Path
) -> None:
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url, tmp_path)) == EXIT_OK

        assert await _scalar(url, "SELECT version_num FROM alembic_version") == image_head()
        # The marker is written later, by the full check with the files directory.
        assert await _scalar(url, "SELECT count(*) FROM core_instance") == 0
        # The table without a row passes again (a start that stopped before the claim).
        assert await _run(_settings(url, tmp_path)) == EXIT_OK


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
    tmp_path: Path,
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

        assert await _run(_settings(url, tmp_path, **extra)) == EXIT_MARKER_REFUSED

        # Not one migration ran on the database of the other installation.
        assert await _scalar(url, "SELECT version_num FROM alembic_version") == BEFORE_HEAD
        assert reason in _logged(log_capture, capfd)


async def test_the_files_rules_also_run_before_the_migrations(
    postgres_url: str, tmp_path: Path, log_capture, capfd: pytest.CaptureFixture[str]
) -> None:
    async with scratch_database(postgres_url) as url:
        await _migrate(url, BEFORE_HEAD)
        await _execute(
            url, f"INSERT INTO core_instance (id, instance_id, demo) VALUES (1, '{ID}', true)"
        )
        (tmp_path / "INSTANCE").write_text(OTHER)

        assert await _run(_settings(url, tmp_path)) == EXIT_MARKER_REFUSED

        assert await _scalar(url, "SELECT version_num FROM alembic_version") == BEFORE_HEAD
        assert "FILES_OF_ANOTHER_INSTANCE" in _logged(log_capture, capfd)


async def test_a_new_production_database_with_the_demo_seed_is_refused_before_migrating(
    postgres_url: str, tmp_path: Path
) -> None:
    async with scratch_database(postgres_url) as url:
        config = _settings(
            url, tmp_path, DEMO_MODE_ENABLED=False, SEED_DEMO_DATA=True, ENVIRONMENT="prod"
        )
        assert await _run(config) == EXIT_MARKER_REFUSED
        assert await _scalar(url, "SELECT to_regclass('alembic_version') IS NULL")


async def test_an_invalid_instance_id_is_refused_before_the_database_is_touched(
    postgres_url: str, tmp_path: Path
) -> None:
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url, tmp_path, instance_id="")) == EXIT_MARKER_REFUSED
        assert await _scalar(url, "SELECT to_regclass('alembic_version') IS NULL")


async def test_an_unreachable_database_exits_12_after_waiting(tmp_path: Path, log_capture) -> None:
    started = asyncio.get_running_loop().time()

    assert await _run(_settings(UNREACHABLE, tmp_path)) == EXIT_DATABASE_UNREACHABLE

    assert asyncio.get_running_loop().time() - started >= 0.3  # it tried again meanwhile
    assert "database_unreachable" in log_capture.raw
    assert "wrong" not in log_capture.raw


async def test_an_unexpected_error_after_connecting_exits_11(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_capture
) -> None:
    async def broken(*_args) -> None:
        raise PermissionError("cannot read /data/files/INSTANCE")

    monkeypatch.setattr(startup, "check_before_migrations", broken)
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url, tmp_path)) == EXIT_MIGRATION_FAILED

    assert '"step": "marker"' in log_capture.raw
    assert "/data/files" not in log_capture.raw


async def test_a_failing_migration_exits_11_without_its_text(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_capture
) -> None:
    def broken(_url: str, _lock_timeout: int) -> None:
        raise RuntimeError("duplicate key value (email)=(someone@example.com)")

    monkeypatch.setattr(startup, "run_startup_migrations", broken)
    async with scratch_database(postgres_url) as url:
        assert await _run(_settings(url, tmp_path)) == EXIT_MIGRATION_FAILED

    assert '"reason": "ERROR"' in log_capture.raw
    assert "someone@example.com" not in log_capture.raw


async def test_a_migration_waits_for_a_lock_only_so_long_and_changes_nothing(
    postgres_url: str, tmp_path: Path, log_capture, capfd: pytest.CaptureFixture[str]
) -> None:
    """The running app holds a lock the migration needs: it fails after the lock timeout of the
    settings it was given, and the run, one transaction, leaves the database as it was."""
    async with scratch_database(postgres_url) as url:
        await _migrate(url, BEFORE_HEAD)
        holder = create_async_engine(url)
        try:
            async with holder.connect() as connection:
                # Reads pass (the revision is read first), writes wait: the migration's update
                # of alembic_version needs this lock.
                await connection.execute(text("LOCK TABLE alembic_version IN EXCLUSIVE MODE"))
                started = asyncio.get_running_loop().time()
                code = await _run(_settings(url, tmp_path, MIGRATION_LOCK_TIMEOUT_SECONDS=1))
                waited = asyncio.get_running_loop().time() - started
                await connection.rollback()
        finally:
            await holder.dispose()

        assert code == EXIT_MIGRATION_FAILED
        assert waited < 30
        assert '"reason": "LOCK_TIMEOUT"' in _logged(log_capture, capfd)
        assert await _scalar(url, "SELECT version_num FROM alembic_version") == BEFORE_HEAD
        assert await _scalar(url, "SELECT to_regclass('core_health_probe') IS NULL")


def test_the_command_takes_only_migrate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(startup, "configure_logging", lambda **_kwargs: None)
    assert startup.main([]) == 2
    assert startup.main(["upgrade"]) == 2


def test_the_full_check_exits_12_only_without_a_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instance_command, "configure_logging", lambda **_kwargs: None)
    monkeypatch.setattr(instance_command, "settings", _settings(UNREACHABLE, tmp_path))
    assert instance_command.main([]) == EXIT_DATABASE_UNREACHABLE

    async def unwritable(_settings: Settings) -> None:
        raise PermissionError("FILES_DIR is not writable")

    monkeypatch.setattr(instance_command, "run_check", unwritable)
    with pytest.raises(PermissionError):  # exit 1 with its traceback, not "no database"
        instance_command.main([])
