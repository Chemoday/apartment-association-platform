"""The schema part of the backups: python -m src.app.backup (epic E13 R6, docs/DEPLOYMENT.md
"Backups")."""

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.app import backup
from src.core.config import settings

PHOTO = uuid.uuid4()
DOCUMENT = uuid.uuid4()


def _paths(*file_ids: uuid.UUID) -> list[str]:
    return [f"/data/files/blobs/{str(i)[:2]}/{i}/display.webp" for i in file_ids] + [
        "/data/files/INSTANCE",
        "/data/files/blobs",
    ]


async def _with_building_and_files(url: str) -> None:
    engine = create_async_engine(url)
    building = uuid.uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO property_buildings (id, name, address) "
                    "VALUES (:id, 'KÜ Test 1', 'Test tn 1, Tallinn')"
                ),
                {"id": building},
            )
            for file_id in (PHOTO, DOCUMENT):
                await connection.execute(
                    text(
                        "INSERT INTO core_files (id, building_id, purpose, owner_ref, "
                        "content_type, size_bytes, sha256, created_at) VALUES (:id, :building, "
                        "'document', :owner, 'application/pdf', 10, :sha, now())"
                    ),
                    {"id": file_id, "building": building, "owner": uuid.uuid4(), "sha": "0" * 64},
                )
    finally:
        await engine.dispose()


def test_the_dump_leaves_out_the_chat_messages_and_the_operating_mode(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert backup.main(["dump-options"]) == backup.EXIT_COMPLETE
    assert capsys.readouterr().out.split() == [
        "--exclude-table-data=chat_messages",
        "--exclude-table-data=core_operating_mode",
    ]


def test_the_ids_of_the_files_snapshot_come_from_the_blob_directories() -> None:
    other = uuid.uuid4()
    paths = [
        f"/data/files/blobs/{str(PHOTO)[:2]}/{PHOTO}/display.webp",
        f"/data/files/blobs/{str(PHOTO)[:2]}/{PHOTO}/thumb.webp",
        f"/data/files/blobs/{str(other)[:2]}/{other}",  # an empty directory: no blob
        "/data/files/tmp/upload-1",
        "/data/files/INSTANCE",
    ]
    assert backup.blob_ids(paths) == {str(PHOTO)}


async def test_a_complete_backup_has_a_blob_for_every_file_row(migrated_database) -> None:
    async with migrated_database() as url:
        await _with_building_and_files(url)

        report = await backup.check(url, _paths(PHOTO, DOCUMENT))

    assert report.complete
    assert report.tables["property_buildings"] == 1
    assert (report.file_rows, report.files_missing, report.missing_ids) == (2, 0, [])


async def test_a_file_row_without_its_blob_makes_the_backup_incomplete(migrated_database) -> None:
    async with migrated_database() as url:
        await _with_building_and_files(url)

        report = await backup.check(url, _paths(PHOTO))

    assert not report.complete
    assert (report.files_missing, report.missing_ids) == (1, [str(DOCUMENT)])


async def test_a_deleted_file_needs_no_blob(migrated_database) -> None:
    """The janitor erases the blob of a deleted file before its row."""
    async with migrated_database() as url:
        await _with_building_and_files(url)
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "UPDATE core_files SET deleted_at = now(), "
                        "purge_after = now() WHERE id = :id"
                    ),
                    {"id": DOCUMENT},
                )
        finally:
            await engine.dispose()

        report = await backup.check(url, _paths(PHOTO))

    assert report.complete
    assert report.file_rows == 1


async def test_a_backup_without_a_building_is_incomplete(migrated_database) -> None:
    async with migrated_database() as url:
        report = await backup.check(url, [])

    assert not report.complete
    assert report.tables["property_buildings"] == 0


async def test_the_command_prints_json_and_exits_3_when_incomplete(
    migrated_database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = tmp_path / "files.txt"
    listing.write_text("\n".join(_paths(PHOTO)))
    monkeypatch.setattr(backup, "configure_logging", lambda **_kwargs: None)
    async with migrated_database() as url:
        await _with_building_and_files(url)
        monkeypatch.setattr(settings, "DATABASE_URL", url)

        code = await asyncio.to_thread(backup.main, ["check", "--files-list", str(listing)])

    assert code == backup.EXIT_INCOMPLETE
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == "backup-check/1"
    assert report["complete"] is False
    assert report["missing_ids"] == [str(DOCUMENT)]
    assert "KÜ Test 1" not in json.dumps(report)  # counts and ids only


def test_an_unknown_command_is_a_usage_error() -> None:
    assert backup.main(["restore"]) == backup.EXIT_USAGE
