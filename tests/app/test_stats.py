"""The statistics of an installation, stats/1 (docs/API.md section 17, docs/CONTRACT.md
section 5): the numbers, their months, and that they are counts and nothing else."""

import io
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from src.app import stats as stats_module
from src.app.stats import __main__ as command
from src.app.stats import collect_stats
from src.core.config import Settings
from src.core.domain_events import DomainEventRecord
from src.core.usage import UsageCounter, add_usage
from src.modules.ai.models import AiUsageMonth
from src.modules.auth.models import AuthInvitation, AuthSession
from src.modules.auth.schemas import AuthMethod, DeviceKind, InvitationKind, StaffRole
from src.modules.communication.models import Post
from src.modules.communication.schemas import PostCategory, PostType
from src.modules.communication.service import USAGE_POST_KINDS
from src.modules.files.service import LocalDisk
from src.modules.governance.models import Poll
from src.modules.governance.schemas import Eligibility, PollKind, PollStatus, PollUnit
from src.modules.issues.models import Issue
from src.modules.issues.schemas import IssueCategory, IssueStatus
from src.modules.meters.models import MeterReadingLog
from src.modules.meters.schemas import ReadingSource
from src.modules.property.models import Building, User
from src.modules.property.schemas import BuildingRole, ObjectKind, TargetScope
from tests.factories import (
    create_apartment,
    create_building,
    create_membership,
    create_meter,
    create_object,
    create_period,
    create_reading,
    create_user,
)

NOW = datetime(2026, 12, 7, 10, 15, tzinfo=UTC)
USAGE_KEYS = {
    "readings_submitted", "issues_reported", "comments", "official_notices", "emergency_alerts",
    "forum_topics", "board_topics", "apartment_threads", "chat_messages", "polls_opened",
    "ballots_cast", "documents_added", "files_added", "maintenance_log_entries",
}  # fmt: skip
# The only text values of stats/1: everything else is a number (or null for no limit).
TEXT_FIELDS = {"schema", "computed_at", "month"}


def _factory(session: AsyncSession):
    @asynccontextmanager
    async def factory():
        yield session

    return factory


async def _collect(session: AsyncSession, tmp_path: Path, **settings) -> dict:
    return await collect_stats(
        _factory(session), Settings(**settings), LocalDisk(tmp_path), now=NOW
    )


def _leaves(value, key=""):
    if isinstance(value, dict):
        for inner_key, inner in value.items():
            yield from _leaves(inner, inner_key)
    elif isinstance(value, list):
        for inner in value:
            yield from _leaves(inner, key)
    else:
        yield key, value


async def _issue(session: AsyncSession, building: Building, reporter: User, at: datetime) -> None:
    session.add(
        Issue(
            building_id=building.id, reporter_user_id=reporter.id,
            category=IssueCategory.LIFT, place="Lift", title="Stuck",
            status=IssueStatus.REPORTED, created_at=at, updated_at=at,
        )
    )  # fmt: skip
    await session.flush()


def _session_row(user: User, last_used: datetime) -> AuthSession:
    return AuthSession(
        user_id=user.id, auth_method=AuthMethod.PASSWORD, device_kind=DeviceKind.UNKNOWN,
        authenticated_at=last_used, last_used_at=last_used,
        expires_at=last_used + timedelta(days=7), max_expires_at=last_used + timedelta(days=90),
    )  # fmt: skip


def _invitation(
    building: Building, email: str, expires: datetime, accepted: bool
) -> AuthInvitation:
    return AuthInvitation(
        building_id=building.id, kind=InvitationKind.STAFF, building_role=StaffRole.BOARD,
        email=email, created_at=NOW - timedelta(days=1), last_sent_at=NOW - timedelta(days=1),
        expires_at=expires, accepted_at=NOW if accepted else None,
    )  # fmt: skip


async def test_an_empty_installation_has_every_field_at_zero(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    stats = await _collect(db_session, tmp_path)

    assert stats["schema"] == "stats/1"
    assert stats["computed_at"] == "2026-12-07T10:15:00Z"
    assert stats["database"]["bytes"] > 0
    assert stats["files"] == {"bytes": 0, "count": 0}
    assert stats["limits"] == {"translation_characters_per_month": None}
    assert stats["last_24_hours"] == {"outbox_published": 0, "outbox_failed": 0}
    assert set(stats["accounts"]) == {
        "users", "chairmen", "board", "accountants", "active_last_7_days", "apartments",
        "apartments_with_members", "open_invitations",
    }  # fmt: skip
    assert [month["month"] for month in stats["months"]] == ["2026-12", "2026-11"]
    for month in stats["months"]:
        assert month["email"] == {"sent": 0, "failed": 0}
        assert month["translation"] == {"characters": 0, "calls": 0}
        assert month["usage"] == dict.fromkeys(sorted(USAGE_KEYS), 0)


async def test_accounts_are_counted_and_never_named(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    building = await create_building(db_session)
    apt_1 = await create_apartment(db_session, building, "1")
    apt_2 = await create_apartment(db_session, building, "2")
    garage = await create_object(db_session, building, ObjectKind.GARAGE, "G1")
    chairman = await create_user(
        db_session, building, "Mari Maasikas", BuildingRole.CHAIRMAN, "chair@example.com"
    )
    await create_user(db_session, building, "Board Member", BuildingRole.BOARD)
    resident = await create_user(db_session, building, "Ivan Petrov", email="ivan@example.com")
    closed = await create_user(db_session, building, "Gone Away", is_active=False)
    await create_membership(db_session, resident, apt_1)
    await create_membership(db_session, closed, apt_2)  # an inactive account: apt 2 is empty
    await create_membership(db_session, resident, garage)  # not an apartment
    db_session.add_all([
        _session_row(resident, NOW - timedelta(days=2)),
        _session_row(resident, NOW - timedelta(hours=1)),  # one account, two devices
        _session_row(chairman, NOW - timedelta(days=8)),  # outside the 7 days
        _invitation(building, "open@example.com", NOW + timedelta(days=3), accepted=False),
        _invitation(building, "late@example.com", NOW - timedelta(days=1), accepted=False),
        _invitation(building, "done@example.com", NOW + timedelta(days=3), accepted=True),
    ])  # fmt: skip
    await db_session.flush()

    stats = await _collect(db_session, tmp_path)

    assert stats["accounts"] == {
        "users": 3, "chairmen": 1, "board": 1, "accountants": 0, "active_last_7_days": 1,
        "apartments": 2, "apartments_with_members": 1, "open_invitations": 1,
    }  # fmt: skip
    text = json.dumps(stats)
    for personal in ("Mari", "Ivan", "example.com", str(resident.id), str(building.id)):
        assert personal not in text
    for key, value in _leaves(stats):
        assert key in TEXT_FIELDS or value is None or isinstance(value, int), key


async def test_each_count_stays_in_its_utc_month(db_session: AsyncSession, tmp_path: Path) -> None:
    building = await create_building(db_session)
    reporter = await create_user(db_session, building, "Reporter")
    december = datetime(2026, 12, 1, tzinfo=UTC)
    await _issue(db_session, building, reporter, december)
    await _issue(db_session, building, reporter, december - timedelta(microseconds=1))
    await _issue(db_session, building, reporter, datetime(2026, 10, 31, 23, tzinfo=UTC))
    await add_usage(db_session, UsageCounter.EMAIL_SENT, now=december, amount=7)
    await add_usage(db_session, UsageCounter.EMAIL_FAILED, now=december - timedelta(hours=1))
    await add_usage(db_session, UsageCounter.CHAT_MESSAGES, now=december, amount=3)
    db_session.add(
        AiUsageMonth(capability="TRANSLATION", month=december.date(), units=84210, calls=31)
    )
    await db_session.flush()

    stats = await _collect(db_session, tmp_path, AI_TRANSLATION_CHARS_PER_MONTH=300000)

    current, previous = stats["months"]
    assert (current["usage"]["issues_reported"], previous["usage"]["issues_reported"]) == (1, 1)
    assert (current["email"], previous["email"]) == (
        {"sent": 7, "failed": 0},
        {"sent": 0, "failed": 1},
    )
    assert current["usage"]["chat_messages"] == 3
    assert current["translation"] == {"characters": 84210, "calls": 31}
    assert stats["limits"] == {"translation_characters_per_month": 300000}


async def test_the_files_directory_is_measured_on_disk(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    (tmp_path / "blobs" / "ab").mkdir(parents=True)
    (tmp_path / "blobs" / "ab" / "original").write_bytes(b"x" * 1000)
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "upload").write_bytes(b"y" * 24)

    assert (await _collect(db_session, tmp_path))["files"]["bytes"] == 1024


async def test_the_command_prints_one_json_line(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(stats_module, "_now", lambda: NOW)
    out = io.StringIO()
    code = await command.show_stats(
        _factory(db_session), Settings(FILES_DIR=str(tmp_path)), out=out, json_output=True
    )

    [line] = out.getvalue().splitlines()
    parsed = json.loads(line)
    assert code == 0
    assert (parsed["schema"], parsed["command"], parsed["ok"]) == (
        "operator-command/1",
        "stats",
        True,
    )
    assert parsed["result"]["schema"] == "stats/1"
    assert parsed["result"]["months"][0]["month"] == "2026-12"


async def test_the_text_shows_every_number(db_session: AsyncSession, tmp_path: Path) -> None:
    out = io.StringIO()
    code = await command.show_stats(
        _factory(db_session), Settings(FILES_DIR=str(tmp_path)), out=out
    )

    text = out.getvalue()
    assert code == 0
    assert "files.bytes: 0" in text
    assert "limits.translation_characters_per_month: none" in text
    assert ".usage.readings_submitted: 0" in text


async def test_the_counts_of_the_modules_keep_to_their_rules(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """Readings of residents only, posts by kind, polls once opened, the outbox of 24 hours."""
    building = await create_building(db_session)
    apartment = await create_apartment(db_session, building, "1")
    author = await create_user(db_session, building, "Author", BuildingRole.CHAIRMAN)
    meter = await create_meter(db_session, building, apartment)
    reading = await create_reading(
        db_session, meter, await create_period(db_session, building, "2026-12"),
        Decimal("12.000"), Decimal("10.000"),
    )  # fmt: skip
    in_december = NOW - timedelta(days=1)
    for source, at in (
        (ReadingSource.RESIDENT, in_december),
        (ReadingSource.RESIDENT, in_december),  # a correction counts too
        (ReadingSource.ADMIN_OVERRIDE, in_december),
        (ReadingSource.AUTO_ESTIMATED, in_december),
        (ReadingSource.RESIDENT, datetime(2026, 11, 30, tzinfo=UTC)),
    ):
        db_session.add(
            MeterReadingLog(
                reading_id=reading.id, new_value=Decimal("12.000"), source=source, changed_at=at
            )
        )
    for post_type, at in (
        (PostType.OFFICIAL_NOTICE, in_december),
        (PostType.OFFICIAL_NOTICE, in_december),
        (PostType.FORUM_TOPIC, in_december),
        (PostType.BOARD_TOPIC, in_december),
        (PostType.OFFICIAL_NOTICE, datetime(2026, 11, 2, tzinfo=UTC)),
    ):
        db_session.add(
            Post(
                building_id=building.id, author_user_id=author.id, post_type=post_type,
                category=PostCategory.GENERAL, title="Title", body="Body",
                target_scope=TargetScope.ALL_BUILDING, created_at=at, last_activity_at=at,
            )
        )  # fmt: skip
    for status, opened in ((PollStatus.DRAFT, None), (PollStatus.OPEN, in_december)):
        db_session.add(
            Poll(
                building_id=building.id, created_by_user_id=author.id, kind=PollKind.INFORMATIVE,
                title="Bikes", target_scope=TargetScope.ALL_BUILDING,
                eligibility=Eligibility.RESIDENTS, unit=PollUnit.APARTMENT, status=status,
                closes_at=NOW + timedelta(days=7), opened_at=opened,
                created_at=in_december, updated_at=in_december,
            )
        )  # fmt: skip
    for published, failed in (
        (NOW - timedelta(hours=1), None),
        (NOW - timedelta(hours=30), None),  # outside the 24 hours
        (None, NOW - timedelta(hours=2)),
        (None, None),  # still waiting: neither
    ):
        db_session.add(
            DomainEventRecord(
                id=uuid.uuid4(), event_type="IssueReported", payload={},
                occurred_at=NOW - timedelta(days=2), next_attempt_at=NOW,
                published_at=published, failed_at=failed,
            )
        )  # fmt: skip
    await db_session.flush()

    stats = await _collect(db_session, tmp_path)

    december, november = (month["usage"] for month in stats["months"])
    assert (december["readings_submitted"], november["readings_submitted"]) == (2, 1)
    assert (december["official_notices"], november["official_notices"]) == (2, 1)
    assert (december["forum_topics"], december["board_topics"]) == (1, 1)
    assert (december["emergency_alerts"], december["apartment_threads"]) == (0, 0)
    assert december["polls_opened"] == 1
    assert stats["last_24_hours"] == {"outbox_published": 1, "outbox_failed": 1}


def test_every_kind_of_post_has_its_count() -> None:
    """A new kind of post must get its own field in stats/1 (and docs/API.md section 17)."""
    assert set(USAGE_POST_KINDS) == set(PostType)
    assert set(USAGE_POST_KINDS.values()) <= USAGE_KEYS
