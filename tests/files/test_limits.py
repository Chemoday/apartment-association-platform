"""Limits of uploads (task 018, security review DOS-07): failed uploads count, deleted photos
never block documents, and deleted files can be erased at once. The account's slot around the
re-encoding: tests/issues/test_photo_limits.py."""

import io
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import operating
from src.core.cli import EXIT_REFUSED
from src.core.config import Settings, get_settings
from src.core.exceptions import DomainError
from src.core.images import EncodedPhoto
from src.modules.files import __main__ as files_commands
from src.modules.files import service as files_service
from src.modules.files.models import FileUploadFailure, StoredFile
from src.modules.files.schemas import FilePurpose
from src.modules.files.service import MB, LocalDisk, WritesPausedError, busy, erase_deleted
from tests.files.test_files import PURPOSE, factory_of, make_store, store


def _settings_for(disk: LocalDisk) -> Settings:
    return get_settings().model_copy(update={"FILES_DIR": str(disk.root)})


async def _fail(files, user_id: uuid.UUID, error: DomainError) -> None:
    with pytest.raises(DomainError):
        async with files.counting_failures(user_id):
            raise error


async def test_failed_uploads_count_and_then_uploads_wait(
    db_session: AsyncSession, disk: LocalDisk, owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    building, user = owner
    files = make_store(db_session, disk)
    monkeypatch.setattr(files_service, "FAILED_UPLOADS_PER_DAY", 2)
    await _fail(files, user.id, busy())  # the server's overload is never the client's failure
    await _fail(files, user.id, DomainError(408, "UPLOAD_TIMEOUT", "slow"))
    await files.admit(building.id, user.id, PURPOSE, MB)  # one failure: still admitted
    await _fail(files, user.id, DomainError(422, "INVALID_IMAGE", "not an image"))

    with pytest.raises(DomainError) as caught:
        await files.admit(building.id, user.id, PURPOSE, MB)

    error = caught.value
    assert (error.status_code, error.error_code, error.extra["reason"]) == (
        429,
        "RATE_LIMITED",
        "FAILED_ATTEMPTS",
    )
    assert 0 < error.extra["retry_after_seconds"] <= 86400
    reasons = await db_session.scalars(
        select(FileUploadFailure.reason).where(FileUploadFailure.user_id == user.id)
    )
    assert sorted(reasons) == ["INVALID_IMAGE", "UPLOAD_TIMEOUT"]


async def test_deleted_photos_never_block_documents(
    db_session: AsyncSession, disk: LocalDisk, owner
) -> None:
    building, user = owner
    files = make_store(db_session, disk, FILES_QUOTA_MB=10, FILES_USER_MB_PER_DAY=100)
    for size in (7, 6):  # photos may fill 8 MB; deleted, they still use the disk
        stored, _ = await store(
            files, building, user, photo=EncodedPhoto(b"D" * (size * MB), b"", 1, 1)
        )
        await files.delete(stored.id, PURPOSE, stored.owner_ref)

    with pytest.raises(DomainError) as caught:
        await files.admit(building.id, user.id, PURPOSE, MB)
    assert caught.value.extra["reason"] == "DELETIONS_PENDING"

    await files.admit(building.id, user.id, FilePurpose.DOCUMENT, MB)  # its own budget


async def test_the_operator_erases_deleted_files_at_once(
    db_session: AsyncSession, disk: LocalDisk, owner
) -> None:
    building, user = owner
    files = make_store(db_session, disk)
    kept, _ = await store(files, building, user, owner_ref=uuid.UUID(int=1))
    gone, _ = await store(files, building, user, owner_ref=uuid.UUID(int=2))
    await files.delete(gone.id, PURPOSE, gone.owner_ref)
    await db_session.commit()
    out = io.StringIO()

    code = await files_commands.erase_deleted_files(
        factory_of(db_session), _settings_for(disk), out=out, json_output=True
    )

    assert code == 0
    assert json.loads(out.getvalue())["result"] == {"erased": 1}
    assert not disk.exists(gone.id) and disk.exists(kept.id)
    assert await db_session.get(StoredFile, gone.id, populate_existing=True) is None
    assert await db_session.get(StoredFile, kept.id, populate_existing=True) is not None
    assert await erase_deleted(factory_of(db_session), disk) == (0, True)


async def test_erasing_is_refused_while_read_only(
    db_session: AsyncSession, disk: LocalDisk, owner
) -> None:
    building, user = owner
    files = make_store(db_session, disk)
    gone, _ = await store(files, building, user)
    await files.delete(gone.id, PURPOSE, gone.owner_ref)
    await operating.set_read_only(db_session, True, datetime.now(UTC))
    await db_session.commit()

    with pytest.raises(WritesPausedError):
        await erase_deleted(factory_of(db_session), disk)
    out = io.StringIO()
    code = await files_commands.erase_deleted_files(
        factory_of(db_session), _settings_for(disk), out=out, json_output=True
    )

    assert code == EXIT_REFUSED
    assert json.loads(out.getvalue())["error"]["code"] == "REFUSED"
    assert disk.exists(gone.id)


async def test_read_only_in_the_middle_tells_how_many_files_are_gone(
    db_session: AsyncSession, disk: LocalDisk, owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    building, user = owner
    files = make_store(db_session, disk)
    for number in (1, 2):
        gone, _ = await store(files, building, user, owner_ref=uuid.UUID(int=number))
        await files.delete(gone.id, PURPOSE, gone.owner_ref)
    await db_session.commit()
    monkeypatch.setattr(files_service, "PURGE_BATCH", 1)
    purge = files_service._purge

    async def purge_then_read_only(session, *args) -> int:
        erased = await purge(session, *args)
        await operating.set_read_only(session, True, datetime.now(UTC))
        return erased

    monkeypatch.setattr(files_service, "_purge", purge_then_read_only)

    with pytest.raises(WritesPausedError) as paused:
        await erase_deleted(factory_of(db_session), disk)

    assert paused.value.erased == 1


async def test_the_counted_failures_are_dropped_after_a_day(
    db_session: AsyncSession, disk: LocalDisk, owner
) -> None:
    _, user = owner
    old = datetime.now(UTC) - timedelta(days=1, minutes=1)
    db_session.add(FileUploadFailure(user_id=user.id, reason="UPLOAD_TIMEOUT", created_at=old))
    await db_session.commit()

    await files_service.janitor_tick(factory_of(db_session), disk)

    assert await db_session.scalar(select(func.count()).select_from(FileUploadFailure)) == 0
