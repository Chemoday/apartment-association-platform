"""Notifications of the issue tracker: a new report, a status change, a merged duplicate."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.issues.events import IssueMerged, IssueReported, IssueStatusChanged
from src.modules.issues.service import IssuesService
from src.modules.notifications.policies import (
    ISSUE_REPORT_EVENTS,
    issue_reported_key,
    issue_status_key,
)
from src.modules.notifications.routing import Fanout, Fresh, SendContext, check, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BOARD_ROLES
from src.modules.property.service import PropertyService

_ISSUE_BOARD_ROLES = BOARD_ROLES


@route(IssueReported)
async def issue_reported(
    session: AsyncSession, properties: PropertyService, event: IssueReported
) -> list[Fanout]:
    """A new report: the chairman and the board, never the reporter. An urgent one is mandatory
    (ISSUE_URGENT instead of ISSUE_REPORTED). A report that ended before the event is processed
    (withdrawn) notifies nobody."""
    issue = await IssuesService(session, properties).get_issue_ref(event.issue_id)
    if issue is None or not issue.is_open:
        return []
    board = await properties.users_with_roles(issue.building_id, _ISSUE_BOARD_ROLES)
    return [
        Fanout(
            event_type=(
                NotificationEventType.ISSUE_URGENT
                if event.urgent
                else NotificationEventType.ISSUE_REPORTED
            ),
            recipients=[r for r in board if r.user_id != event.reporter_user_id],
            dedup_key=issue_reported_key(event.issue_id),
            subject=(SubjectType.ISSUE, event.issue_id),
            params={"category": issue.category.value, "entrance": issue.entrance},
        )
    ]


@route(IssueStatusChanged)
async def issue_status_changed(
    session: AsyncSession, properties: PropertyService, event: IssueStatusChanged
) -> list[Fanout]:
    """The board moved an issue on: its followers who still see it, never the actor."""
    issues = IssuesService(session, properties)
    issue = await issues.get_issue_ref(event.issue_id)
    if issue is None:
        return []
    return [
        await _to_followers(
            properties,
            issues,
            followers_of=event.issue_id,
            subject_id=event.issue_id,
            actor=event.changed_by_user_id,
            dedup_key=issue_status_key(event.change_id),
            params={
                "category": issue.category.value,
                "entrance": issue.entrance,
                "status": event.status,
                "merged": False,
            },
        )
    ]


@route(IssueMerged)
async def issue_merged(
    session: AsyncSession, properties: PropertyService, event: IssueMerged
) -> list[Fanout]:
    """A duplicate was merged: its followers (who now follow the original) are told once, about
    the issue they followed, with a link to the original."""
    issues = IssuesService(session, properties)
    duplicate = await issues.get_issue_ref(event.issue_id)
    if duplicate is None:
        return []
    return [
        await _to_followers(
            properties,
            issues,
            followers_of=event.issue_id,
            subject_id=event.original_id,
            actor=event.changed_by_user_id,
            dedup_key=issue_status_key(event.change_id),
            params={
                "category": duplicate.category.value,
                "entrance": duplicate.entrance,
                "status": "DUPLICATE",
                "merged": True,
            },
        )
    ]


async def _to_followers(
    properties: PropertyService,
    issues: IssuesService,
    *,
    followers_of: uuid.UUID,
    subject_id: uuid.UUID,
    actor: uuid.UUID,
    dedup_key: str,
    params: dict[str, Any],
) -> Fanout:
    readers = []
    for user_id in await issues.follower_ids(followers_of):
        if user_id == actor:
            continue
        user = await properties.get_current_user(user_id)
        if user is not None and await issues.can_see(user, subject_id):
            readers.append(user_id)
    return Fanout(
        event_type=NotificationEventType.ISSUE_STATUS_CHANGED,
        recipients=await properties.get_recipients(readers),
        dedup_key=dedup_key,
        subject=(SubjectType.ISSUE, subject_id),
        params=params,
    )


@check(
    NotificationEventType.ISSUE_REPORTED,
    NotificationEventType.ISSUE_URGENT,
    NotificationEventType.ISSUE_STATUS_CHANGED,
)
async def issue_still_relevant(ctx: SendContext) -> str | Fresh:
    """Who no longer sees the issue is skipped; so is a report that ended meanwhile and a status
    notice that a later change made outdated (that change sends its own)."""
    issues = IssuesService(ctx.session, ctx.properties)
    issue = await issues.get_issue_ref(ctx.subject_id)
    user = await ctx.user()
    if issue is None or user is None or not await issues.can_see(user, ctx.subject_id):
        return "SUBJECT_NOT_FOUND"
    if ctx.event_type in ISSUE_REPORT_EVENTS and not issue.is_open:
        return "ISSUE_ENDED"
    if ctx.event_type == NotificationEventType.ISSUE_URGENT and not issue.urgent:
        return "URGENT_CLEARED"  # a false alarm: the mandatory alert is withdrawn
    if (
        ctx.event_type == NotificationEventType.ISSUE_STATUS_CHANGED
        and not ctx.params.get("merged")
        and issue.status.value != ctx.params.get("status")
    ):
        return "STATUS_OUTDATED"
    return Fresh()
