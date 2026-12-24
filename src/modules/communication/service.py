"""The public service of the communication module: emergency alerts, official notices, the forum and
the board <-> apartment threads (epic E8).

Rules live in docs/API.md (section 4) and docs/ROADMAP_MVP.md (section D). Apartments and author
badges come from the property services; property models are never imported or joined.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import Depends
from sqlalchemy import (
    ColumnElement,
    String,
    and_,
    cast,
    exists,
    false,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import DbSession, get_event_outbox
from src.core.event_bus import EventOutbox
from src.core.exceptions import DomainError, not_found, rate_limited
from src.core.limits import window_wait
from src.core.months import UtcMonth
from src.core.translatable import TranslatableText
from src.core.usage import rows_in_month
from src.modules.communication.events import (
    ApartmentMessagePosted,
    CommentHidden,
    CommentUnhidden,
    EmergencyAlertPublished,
    EmergencyAlertResolved,
    OfficialNoticePublished,
    PostDeleted,
    PostHidden,
    PostUnhidden,
)
from src.modules.communication.models import Comment, EmergencyAck, Post
from src.modules.communication.policies import (
    ACTIVITY_SORTED_TYPES,
    COMMENT_HIDEABLE_ON,
    COMMENT_LIMITS,
    FEED_HIDDEN_TYPES,
    HIDEABLE_POST_TYPES,
    POST_LIMITS,
    can_publish,
    comment_editable_until,
    comment_is_editable,
    deletable_types,
    edit_window_closed,
    is_deletable,
    may_address,
    may_start_thread,
    post_editable_until,
    post_is_editable,
    sees_all_targets,
    sees_hidden_text,
    target_problem,
    thread_author_apartment,
    user_kinds,
)
from src.modules.communication.schemas import (
    AcknowledgeResponse,
    CommentCreateRequest,
    CommentEditRequest,
    CommentView,
    EmergencyRefDTO,
    EmergencyView,
    HideRequest,
    PostCategory,
    PostCreateRequest,
    PostDetail,
    PostEditRequest,
    PostOrigin,
    PostType,
    PostView,
    ResolveResponse,
    ThreadRefDTO,
)
from src.modules.property.schemas import (
    AuthorBadgeDTO,
    CurrentUserDTO,
    ObjectKind,
    TargetDTO,
    apartment_in_target,
    first_object_in,
)
from src.modules.property.service import (
    UNKNOWN_AUTHOR_BADGE,
    AudienceService,
    AuthorBadgeService,
    AuthorKey,
    PeopleService,
)


def _post_not_found() -> DomainError:
    # The same answer for "does not exist" and "not targeted at you", so ids cannot be probed.
    return not_found("POST_NOT_FOUND", "Post not found.")


def _invalid_target(message: str, **extra: object) -> DomainError:
    return DomainError(status_code=422, error_code="INVALID_TARGET", message=message, extra=extra)


def _invalid_author_apartment() -> DomainError:
    return DomainError(
        status_code=422,
        error_code="INVALID_AUTHOR_APARTMENT",
        message="You can only write on behalf of your own object inside the post's target.",
    )


def _target_of(post: Post) -> TargetDTO:
    return TargetDTO.of(
        post.target_scope, post.target_entrance, post.target_apartment_ids, post.target_kinds
    )


def _post_hidden() -> DomainError:
    return DomainError(
        status_code=409,
        error_code="POST_HIDDEN",
        message="The board has hidden this topic; it takes no comments.",
    )


def _comment_not_found() -> DomainError:
    return not_found("COMMENT_NOT_FOUND", "Comment not found.")


def _not_the_author() -> DomainError:
    return DomainError(
        status_code=403, error_code="FORBIDDEN", message="Only the author edits what they wrote."
    )


def _author_key(item: Post | Comment) -> AuthorKey:
    return (item.author_user_id, item.author_apartment_id)


def _thread_apartment(post: Post) -> uuid.UUID:
    (apartment_id,) = post.target_apartment_ids or ()  # exactly one, a database check
    return uuid.UUID(apartment_id)


class CommunicationService:
    def __init__(
        self,
        session: AsyncSession,
        outbox: EventOutbox | None = None,
    ):
        self.session = session
        self.audience = AudienceService(session)
        self.badges = AuthorBadgeService(session)
        self.people = PeopleService(session)
        # Events go out only after the request's transaction commits (docs/BACKEND_CONVENTIONS.md).
        # None only for system-level readers (e.g. notifications), which never write.
        self.outbox = outbox

    # --- System-level reads (no caller; used by the notifications module) -----------------------

    async def notice_target_problem(
        self, building_id: uuid.UUID, target: TargetDTO
    ) -> tuple[str, dict[str, object]] | None:
        """Why an official notice with this target cannot be published in the building, as the
        message and the extra fields of INVALID_TARGET, or None (the rules of POST /posts; used by
        the maintenance calendar, epic E10)."""
        if problem := target_problem(PostType.OFFICIAL_NOTICE, target):
            return problem, {}
        return await self.audience.target_problem_in_building(building_id, target)

    async def get_emergency_ref(
        self, post_id: uuid.UUID, *, lock_for_share: bool = False
    ) -> EmergencyRefDTO | None:
        """An emergency regardless of its status, or None if there is no such emergency.

        `lock_for_share` keeps the row locked until the caller's transaction ends, so a
        concurrent resolve waits: notifications use it to store "published" rows before the
        alert can be resolved (a resolved event then always finds them).
        """
        query = select(Post).where(Post.id == post_id, Post.post_type == PostType.EMERGENCY)
        if lock_for_share:
            # Refresh an object the session may already hold, so the locked state is the one read.
            query = query.with_for_update(read=True).execution_options(populate_existing=True)
        post = await self.session.scalar(query)
        if post is None:
            return None
        return EmergencyRefDTO(
            post_id=post.id,
            building_id=post.building_id,
            author_user_id=post.author_user_id,
            is_active=post.is_active,
            target_scope=post.target_scope,
            target_entrance=post.target_entrance,
            target_apartment_ids=tuple(uuid.UUID(a) for a in post.target_apartment_ids or ()),
            target_kinds=tuple(ObjectKind(kind) for kind in post.target_kinds or ()),
            title=post.title,
            body=post.body,
            category=post.category,
        )

    async def get_thread_ref(self, post_id: uuid.UUID) -> ThreadRefDTO | None:
        """A board <-> apartment thread, or None if there is no such thread."""
        post = await self.session.scalar(
            select(Post).where(Post.id == post_id, Post.post_type == PostType.APARTMENT_THREAD)
        )
        if post is None:
            return None
        return ThreadRefDTO(
            post_id=post.id, building_id=post.building_id, apartment_id=_thread_apartment(post)
        )

    async def can_read_post(self, user: CurrentUserDTO, post_id: uuid.UUID) -> bool:
        """Whether the user sees the post under the visibility rule of the feed and the API.

        Notifications ask it for the recipients of a thread message, and again before sending.
        """
        visible = await self.session.scalar(
            select(Post.id).where(Post.id == post_id, self._visible_to(user))
        )
        return visible is not None

    async def translatable_post(
        self, user: CurrentUserDTO, post_id: uuid.UUID
    ) -> TranslatableText | None:
        """The title and body of a post the caller sees (the rule of the feed and the API), for
        the translation (docs/ARCHITECTURE.md 18); None when it is not visible."""
        try:
            post = await self._visible_post(user, post_id)
        except DomainError:  # its only error is the not found of GET
            return None
        return TranslatableText(
            fields={"title": post.title, "body": post.body}, is_own=post.author_user_id == user.id
        )

    async def translatable_comment(
        self, user: CurrentUserDTO, comment_id: uuid.UUID
    ) -> TranslatableText | None:
        """The body of a comment under a post the caller sees, as the caller reads it: a hidden
        comment has no text except for its author and the board. None when it is not visible."""
        comment = await self.session.get(Comment, comment_id)
        # Two queries: the visibility rule correlates its own subquery over comments.
        if comment is None or not await self.can_read_post(user, comment.post_id):
            return None
        is_own = comment.author_user_id == user.id
        readable = comment.hidden_at is None or sees_hidden_text(user.building_role, is_own)
        return TranslatableText(fields={"body": comment.body} if readable else {}, is_own=is_own)

    # --- Emergencies ----------------------------------------------------------------------------

    async def list_active_emergencies(self, user: CurrentUserDTO) -> list[EmergencyView]:
        """Active emergencies targeted at the caller, newest first, with their own ack time."""
        posts = list(
            await self.session.scalars(
                select(Post)
                .where(
                    self._visible_to(user),
                    Post.post_type == PostType.EMERGENCY,
                    Post.is_active.is_(True),
                )
                .order_by(Post.created_at.desc(), Post.id.desc())
            )
        )
        acks: dict[uuid.UUID, datetime] = {}
        if posts:
            acks = dict(
                (
                    await self.session.execute(
                        select(EmergencyAck.post_id, EmergencyAck.acknowledged_at).where(
                            EmergencyAck.user_id == user.id,
                            EmergencyAck.post_id.in_([post.id for post in posts]),
                        )
                    )
                ).all()
            )
        views = await self._post_views(user, posts)
        return [
            EmergencyView(**view.model_dump(), acknowledged_at=acks.get(view.id)) for view in views
        ]

    async def acknowledge_emergency(
        self, user: CurrentUserDTO, post_id: uuid.UUID
    ) -> AcknowledgeResponse:
        """Idempotent: acknowledging again keeps (and returns) the first acknowledgement."""
        post = await self._visible_post(user, post_id)
        if post.post_type != PostType.EMERGENCY:
            raise _post_not_found()
        await self.session.execute(
            pg_insert(EmergencyAck)
            .values(
                id=uuid.uuid4(),
                post_id=post.id,
                user_id=user.id,
                acknowledged_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(constraint="uq_comm_emergency_acks_post_user")
        )
        acknowledged_at = await self.session.scalar(
            select(EmergencyAck.acknowledged_at).where(
                EmergencyAck.post_id == post.id, EmergencyAck.user_id == user.id
            )
        )
        return AcknowledgeResponse(post_id=post.id, acknowledged_at=acknowledged_at)

    async def resolve_emergency(self, user: CurrentUserDTO, post_id: uuid.UUID) -> ResolveResponse:
        """Idempotent: only the call that actually ends the emergency emits the event.

        A single conditional UPDATE, so two board members resolving at once emit one event.
        """
        is_emergency = and_(
            Post.id == post_id,
            Post.building_id == user.building_id,
            Post.post_type == PostType.EMERGENCY,
        )
        resolved = await self.session.scalar(
            update(Post)
            .where(is_emergency, Post.is_active.is_(True))
            .values(is_active=False)
            .returning(Post.id)
        )
        if resolved is None:
            if await self.session.scalar(select(Post.id).where(is_emergency)) is None:
                raise _post_not_found()
        else:
            assert self.outbox is not None, "writes need the request outbox"
            self.outbox.add(
                EmergencyAlertResolved(
                    post_id=post_id, building_id=user.building_id, resolved_by_user_id=user.id
                )
            )
        return ResolveResponse(post_id=post_id, is_active=False)

    # --- Feed and posts -------------------------------------------------------------------------

    async def list_posts(
        self,
        user: CurrentUserDTO,
        post_type: PostType | None,
        category: PostCategory | None,
        limit: int,
        offset: int,
        apartment_id: uuid.UUID | None = None,
    ) -> list[PostView]:
        """The feed, newest first; without post_type it leaves threads and board topics out.

        `post_type=APARTMENT_THREAD` (the inbox) and `BOARD_TOPIC` (the board's micro-forum) are
        sorted by the newest activity; only the inbox takes `apartment_id` (the router rejects
        it otherwise).
        """
        statement = select(Post).where(self._visible_to(user))
        if post_type is None:
            statement = statement.where(Post.post_type.not_in(sorted(FEED_HIDDEN_TYPES)))
        else:
            statement = statement.where(Post.post_type == post_type)
        if category is not None:
            statement = statement.where(Post.category == category)
        if apartment_id is not None:
            statement = statement.where(Post.target_apartment_ids.contains([str(apartment_id)]))
        by_activity = post_type in ACTIVITY_SORTED_TYPES
        newest = Post.last_activity_at if by_activity else Post.created_at
        posts = list(
            await self.session.scalars(
                statement.order_by(newest.desc(), Post.id.desc()).limit(limit).offset(offset)
            )
        )
        return await self._post_views(user, posts)

    async def get_post(
        self, user: CurrentUserDTO, post_id: uuid.UUID, comments_limit: int, comments_offset: int
    ) -> PostDetail:
        """The post with one page of its comments, oldest first; comments_count is the total."""
        post = await self._visible_post(user, post_id)
        comments = list(
            await self.session.scalars(
                select(Comment)
                .where(Comment.post_id == post.id)
                .order_by(Comment.created_at, Comment.id)
                .limit(comments_limit)
                .offset(comments_offset)
            )
        )
        total = (await self._comment_counts([post.id])).get(post.id, 0)
        badges = await self._badges(
            user.building_id,
            post.post_type == PostType.BOARD_TOPIC,
            [_author_key(post), *(_author_key(comment) for comment in comments)],
        )
        return PostDetail(
            **self._post_view(user, post, badges[_author_key(post)], total).model_dump(),
            comments=[
                self._comment_view(user, comment, badges[_author_key(comment)])
                for comment in comments
            ],
        )

    async def create_post(
        self,
        user: CurrentUserDTO,
        request: PostCreateRequest,
        *,
        origin: PostOrigin | None = None,
    ) -> PostView:
        """A post by the caller. `origin` is set only by other modules' services (never by a
        request): MAINTENANCE for what the maintenance calendar publishes as a board member."""
        target = await self._checked_target(user, request)
        if origin is None and request.post_type != PostType.EMERGENCY:
            # An emergency is never held back; what another module publishes is not a person's.
            await self._within_author_limits(
                user.id, Post, POST_LIMITS, "POST_LIMIT",
                Post.origin.is_(None), Post.post_type != PostType.EMERGENCY,
            )  # fmt: skip
        author_apartment_id = await self._new_post_author_apartment(user, request, target)
        post = Post(
            building_id=user.building_id,
            author_user_id=user.id,
            author_apartment_id=author_apartment_id,
            post_type=request.post_type,
            category=request.category,
            title=request.title,
            body=request.body,
            target_scope=request.target_scope,
            target_entrance=request.target_entrance,
            target_apartment_ids=(
                [str(apartment_id) for apartment_id in request.target_apartment_ids]
                if request.target_apartment_ids
                else None
            ),
            target_kinds=target.stored_kinds,
            comments_enabled=request.comments_enabled,
            origin=origin,
        )
        self.session.add(post)
        await self.session.flush()
        self._publish_new_post(post, request, user, author_apartment_id)
        key = (user.id, author_apartment_id)
        named = post.post_type == PostType.BOARD_TOPIC
        badges = await self._badges(user.building_id, named, [key])
        return self._post_view(user, post, badges[key], comments_count=0)

    async def _checked_target(self, user: CurrentUserDTO, request: PostCreateRequest) -> TargetDTO:
        """Whether the caller may publish this kind of post to this target, in this order: the
        role, then whom they may address, and only then the target itself."""
        if not can_publish(request.post_type, user.building_role):
            raise DomainError(
                status_code=403,
                error_code="FORBIDDEN",
                message="Only the board publishes emergencies, official notices and board topics.",
            )
        target = TargetDTO.of(
            request.target_scope,
            request.target_entrance,
            request.target_apartment_ids,
            request.target_kinds,
        )
        # Before any check of the target, so a resident learns nothing about other objects.
        if not may_address(request.post_type, target, user.building_role, user_kinds(user)):
            raise DomainError(
                status_code=403,
                error_code="FORBIDDEN",
                message="You can address only the objects of your own kinds.",
            )
        if problem := target_problem(request.post_type, target):
            raise _invalid_target(problem)
        if request.post_type == PostType.APARTMENT_THREAD:
            (apartment_id,) = target.apartment_ids
            is_member = user.membership_for(apartment_id) is not None
            if not may_start_thread(user.building_role, is_member):
                raise DomainError(
                    status_code=403,
                    error_code="FORBIDDEN",
                    message="You can write to the board only from an apartment you belong to.",
                )
        if missing := await self.audience.target_problem_in_building(user.building_id, target):
            message, extra = missing
            raise _invalid_target(message, **extra)
        return target

    async def _new_post_author_apartment(
        self, user: CurrentUserDTO, request: PostCreateRequest, target: TargetDTO
    ) -> uuid.UUID | None:
        """The apartment the new post is signed with (docs/API.md section 4)."""
        if request.post_type == PostType.APARTMENT_THREAD:
            return await self._check_new_thread(user, request)
        if request.post_type == PostType.BOARD_TOPIC:
            return self._as_themselves(request.author_apartment_id)
        return self._author_apartment(
            user,
            request.author_apartment_id,
            target,
            default_to_membership=request.post_type == PostType.FORUM_TOPIC,
        )

    def _publish_new_post(
        self,
        post: Post,
        request: PostCreateRequest,
        user: CurrentUserDTO,
        author_apartment_id: uuid.UUID | None,
    ) -> None:
        """The event of a new emergency, official notice or apartment thread."""
        if post.post_type == PostType.EMERGENCY:
            assert self.outbox is not None, "writes need the request outbox"
            self.outbox.add(
                EmergencyAlertPublished(
                    post_id=post.id,
                    building_id=post.building_id,
                    category=post.category,
                    target_scope=post.target_scope,
                    target_entrance=post.target_entrance,
                    target_apartment_ids=tuple(request.target_apartment_ids or ()),
                    target_kinds=tuple(request.target_kinds or ()),
                    published_by_user_id=user.id,
                )
            )
        elif post.post_type == PostType.OFFICIAL_NOTICE:
            assert self.outbox is not None, "writes need the request outbox"
            self.outbox.add(
                OfficialNoticePublished(
                    post_id=post.id,
                    building_id=post.building_id,
                    target_scope=post.target_scope,
                    target_entrance=post.target_entrance,
                    target_apartment_ids=tuple(request.target_apartment_ids or ()),
                    target_kinds=tuple(request.target_kinds or ()),
                    published_by_user_id=user.id,
                )
            )
        elif post.post_type == PostType.APARTMENT_THREAD:
            self._message_posted(post, None, user.id, author_apartment_id)

    async def _within_author_limits(
        self,
        user_id: uuid.UUID,
        model: type[Post] | type[Comment],
        limits: tuple[tuple[int, timedelta], ...],
        reason: str,
        *counted: ColumnElement[bool],
    ) -> None:
        """At most `limit` posts (or comments) of one author per window (task 018, DOS-05): each
        one notifies people. `counted` leaves out what is never held back. One author at a time,
        so counting and writing cannot interleave."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"comm:author:{user_id}"},
        )
        now = datetime.now(UTC)
        longest = max(window for _, window in limits)
        times = list(
            await self.session.scalars(
                select(model.created_at).where(
                    model.author_user_id == user_id, model.created_at > now - longest, *counted
                )
            )
        )
        waits = [w for limit, window in limits if (w := window_wait(times, limit, window, now))]
        if waits:
            raise rate_limited(max(waits), "Too many messages; try again later.", reason=reason)

    async def add_comment(
        self, user: CurrentUserDTO, post_id: uuid.UUID, request: CommentCreateRequest
    ) -> CommentView:
        post = await self._visible_post(user, post_id)
        if post.hidden_at is not None:
            raise _post_hidden()
        if not post.comments_enabled:
            raise DomainError(
                status_code=409,
                error_code="COMMENTS_DISABLED",
                message="Comments are disabled for this post.",
            )
        await self._within_author_limits(user.id, Comment, COMMENT_LIMITS, "COMMENT_LIMIT")
        if post.post_type == PostType.APARTMENT_THREAD:
            author_apartment_id = self._thread_author(
                user, _thread_apartment(post), request.author_apartment_id
            )
        elif post.post_type == PostType.BOARD_TOPIC:
            author_apartment_id = self._as_themselves(request.author_apartment_id)
        else:
            author_apartment_id = self._author_apartment(
                user, request.author_apartment_id, _target_of(post), default_to_membership=True
            )
        comment = Comment(
            post_id=post.id,
            building_id=post.building_id,
            author_user_id=user.id,
            author_apartment_id=author_apartment_id,
            body=request.body,
        )
        self.session.add(comment)
        await self.session.flush()
        # greatest(): a concurrent comment with a later time is never overwritten by this one.
        # The update waits for a concurrent hide or delete and re-reads the row, so a comment
        # never lands on a topic the board hid or deleted meanwhile (the request rolls back with
        # POST_HIDDEN, or POST_NOT_FOUND as for any deleted topic).
        touched = await self.session.scalar(
            update(Post)
            .where(Post.id == post.id, Post.hidden_at.is_(None), Post.deleted_at.is_(None))
            .values(last_activity_at=func.greatest(Post.last_activity_at, comment.created_at))
            .returning(Post.id)
        )
        if touched is None:
            deleted = await self.session.scalar(select(Post.deleted_at).where(Post.id == post.id))
            raise _post_not_found() if deleted is not None else _post_hidden()
        if post.post_type == PostType.APARTMENT_THREAD:
            self._message_posted(post, comment.id, user.id, author_apartment_id)
        key = (user.id, author_apartment_id)
        named = post.post_type == PostType.BOARD_TOPIC
        badges = await self._badges(user.building_id, named, [key])
        return self._comment_view(user, comment, badges[key])

    async def delete_post(self, user: CurrentUserDTO, post_id: uuid.UUID) -> None:
        """Moderation: soft-delete a forum topic or a board topic (the chairman or any board
        member) with its comments, for everyone, and record it as PostDeleted.

        One conditional UPDATE, so a concurrent second delete finds nothing and gets 404.
        """
        allowed = deletable_types(user.building_role)
        deleted = None
        if allowed:
            deleted = (
                await self.session.execute(
                    update(Post)
                    .where(
                        Post.id == post_id,
                        Post.building_id == user.building_id,
                        Post.deleted_at.is_(None),
                        Post.post_type.in_(sorted(allowed)),
                    )
                    .values(deleted_at=datetime.now(UTC), deleted_by_user_id=user.id)
                    .returning(Post.id, Post.post_type)
                )
            ).first()
        if deleted is not None:
            assert self.outbox is not None, "writes need the request outbox"
            self.outbox.add(
                PostDeleted(
                    post_id=deleted.id,
                    building_id=user.building_id,
                    post_type=deleted.post_type,
                    deleted_by_user_id=user.id,
                )
            )
            return
        post = await self._visible_post(user, post_id)  # 404 when unknown or already deleted
        if not is_deletable(post.post_type):
            raise DomainError(
                status_code=409,
                error_code="POST_NOT_DELETABLE",
                message="Only forum and board topics can be deleted; resolve an emergency instead.",
                extra={"post_type": PostType(post.post_type).value},
            )
        if post.post_type not in allowed:
            raise DomainError(
                status_code=403,
                error_code="FORBIDDEN",
                message="Only the chairman and the board delete topics.",
            )
        raise _post_not_found()  # unreachable unless the post changed meanwhile

    # --- Author edits and hiding by the board (issue #135) --------------------------------------

    async def edit_post(
        self, user: CurrentUserDTO, post_id: uuid.UUID, request: PostEditRequest
    ) -> PostView:
        """The author changes the title or body of their forum or board topic (edited_at)."""
        post = await self._visible_post(user, post_id, lock="update")
        if post.author_user_id != user.id:
            raise _not_the_author()
        if not post_is_editable(
            post.post_type, post.origin is not None, post.hidden_at is not None
        ):
            raise DomainError(
                status_code=409,
                error_code="POST_NOT_EDITABLE",
                message="Only your own forum and board topics can be edited, while not hidden.",
                extra={"post_type": PostType(post.post_type).value},
            )
        self._check_edit_window(post_editable_until(post.post_type, post.created_at))
        changed = False
        if request.title is not None and request.title != post.title:
            post.title, changed = request.title, True
        if request.body is not None and request.body != post.body:
            post.body, changed = request.body, True
        if changed:
            post.edited_at = datetime.now(UTC)
            await self.session.flush()
        return await self._one_post_view(user, post)

    async def edit_comment(
        self,
        user: CurrentUserDTO,
        post_id: uuid.UUID,
        comment_id: uuid.UUID,
        request: CommentEditRequest,
    ) -> CommentView:
        """The author changes their comment (edited_at); never in a thread with the board."""
        # A shared lock: a concurrent hide of the topic waits, and edits do not block each other.
        post = await self._visible_post(user, post_id, lock="share")
        comment = await self._comment_of(post, comment_id)
        if comment.author_user_id != user.id:
            raise _not_the_author()
        if not comment_is_editable(
            post.post_type,
            post.origin is not None,
            post.hidden_at is not None,
            comment.hidden_at is not None,
        ):
            raise DomainError(
                status_code=409,
                error_code="COMMENT_NOT_EDITABLE",
                message="This comment is a record or hidden by the board; it cannot be edited.",
            )
        self._check_edit_window(comment_editable_until(comment.created_at))
        if request.body != comment.body:
            comment.body = request.body
            comment.edited_at = datetime.now(UTC)
            await self.session.flush()
        return await self._one_comment_view(user, post, comment)

    async def set_post_hidden(
        self, user: CurrentUserDTO, post_id: uuid.UUID, request: HideRequest | None
    ) -> PostView:
        """Hide a forum topic with a reason (request) or show it again (None); the board only.

        Hiding what is hidden keeps the first time and reason; showing what is shown changes
        nothing. Only a real change is recorded as PostHidden / PostUnhidden.
        """
        post = await self._visible_post(user, post_id, lock="update")
        if post.post_type not in HIDEABLE_POST_TYPES:
            raise DomainError(
                status_code=409,
                error_code="POST_NOT_HIDEABLE",
                message="Only forum topics are hidden; delete a board topic, resolve an emergency.",
                extra={"post_type": PostType(post.post_type).value},
            )
        if self._moderate(post, user, request):
            assert self.outbox is not None, "writes need the request outbox"
            self.outbox.add(
                (PostHidden if request is not None else PostUnhidden)(
                    post_id=post.id, building_id=post.building_id, moderator_user_id=user.id
                )
            )
        return await self._one_post_view(user, post)

    async def set_comment_hidden(
        self,
        user: CurrentUserDTO,
        post_id: uuid.UUID,
        comment_id: uuid.UUID,
        request: HideRequest | None,
    ) -> CommentView:
        """Hide a comment with a reason (request) or show it again (None); the board only."""
        post = await self._visible_post(user, post_id)
        comment = await self._comment_of(post, comment_id)
        if post.post_type not in COMMENT_HIDEABLE_ON:
            raise DomainError(
                status_code=409,
                error_code="COMMENT_NOT_HIDEABLE",
                message="Comments in threads and in the board's topics are not hidden.",
                extra={"post_type": PostType(post.post_type).value},
            )
        if self._moderate(comment, user, request):
            assert self.outbox is not None, "writes need the request outbox"
            self.outbox.add(
                (CommentHidden if request is not None else CommentUnhidden)(
                    comment_id=comment.id,
                    post_id=post.id,
                    building_id=post.building_id,
                    moderator_user_id=user.id,
                )
            )
        return await self._one_comment_view(user, post, comment)

    @staticmethod
    def _check_edit_window(editable_until: datetime | None) -> None:
        if edit_window_closed(editable_until, datetime.now(UTC)):
            assert editable_until is not None
            raise DomainError(
                status_code=409,
                error_code="EDIT_WINDOW_CLOSED",
                message="Posts and comments can be edited only in the first 24 hours.",
                # The same form as every timestamp in the responses ("...Z").
                extra={"editable_until": editable_until.isoformat().replace("+00:00", "Z")},
            )

    @staticmethod
    def _moderate(item: Post | Comment, user: CurrentUserDTO, request: HideRequest | None) -> bool:
        """Set or clear the hidden columns; True when that changed something."""
        if request is not None and item.hidden_at is None:
            item.hidden_at = datetime.now(UTC)
            item.hidden_by_user_id = user.id
            item.hidden_reason = request.reason
            return True
        if request is None and item.hidden_at is not None:
            item.hidden_at = item.hidden_by_user_id = item.hidden_reason = None
            return True
        return False

    async def _comment_of(self, post: Post, comment_id: uuid.UUID) -> Comment:
        """The post's comment, locked for this transaction (an edit and a hide never cross)."""
        comment = await self.session.scalar(
            select(Comment)
            .where(Comment.id == comment_id, Comment.post_id == post.id)
            .with_for_update()
        )
        if comment is None:
            raise _comment_not_found()
        return comment

    async def _one_post_view(self, user: CurrentUserDTO, post: Post) -> PostView:
        await self.session.flush()
        count = (await self._comment_counts([post.id])).get(post.id, 0)
        named = post.post_type == PostType.BOARD_TOPIC
        badges = await self._badges(user.building_id, named, [_author_key(post)])
        return self._post_view(user, post, badges[_author_key(post)], count)

    async def _one_comment_view(
        self, user: CurrentUserDTO, post: Post, comment: Comment
    ) -> CommentView:
        await self.session.flush()
        named = post.post_type == PostType.BOARD_TOPIC
        badges = await self._badges(user.building_id, named, [_author_key(comment)])
        return self._comment_view(user, comment, badges[_author_key(comment)])

    # --- Internals ------------------------------------------------------------------------------

    @staticmethod
    def _visible_to(user: CurrentUserDTO) -> ColumnElement[bool]:
        """Posts of the caller's building that the caller may see; one rule per post type.

        The board sees every post. Otherwise emergencies, notices and forum topics follow their
        target, threads the "since they moved in" rule (_visible_threads), and board topics
        nobody. A deleted topic is hidden from everyone, the chairman included; a topic the
        board hid is seen only by the board and its author.
        """
        in_building = and_(Post.building_id == user.building_id, Post.deleted_at.is_(None))
        if sees_all_targets(user.building_role):
            return in_building
        in_building = and_(
            in_building, or_(Post.hidden_at.is_(None), Post.author_user_id == user.id)
        )
        targeted = and_(
            Post.post_type.not_in([PostType.APARTMENT_THREAD, PostType.BOARD_TOPIC]),
            # The staff also see by their role what reaches at least the apartments.
            AudienceService.targeting_clause(
                user,
                scope=Post.target_scope,
                entrance=Post.target_entrance,
                apartment_ids=Post.target_apartment_ids,
                kinds=Post.target_kinds,
                member_only=False,
            ),
        )
        threads = and_(
            Post.post_type == PostType.APARTMENT_THREAD,
            CommunicationService._visible_threads(user),
        )
        return and_(in_building, or_(targeted, threads))

    @staticmethod
    def _visible_threads(user: CurrentUserDTO) -> ColumnElement[bool]:
        """Threads of the caller's apartments started no earlier than their membership.

        A member who wrote in a thread from that apartment keeps it: reopening an ended
        membership moves `since` to now, and the resident must not lose the threads they took
        part in. Writing as the board does not count, so a former board member who moves in
        later does not read the previous residents' threads.
        """
        if not user.memberships:
            return false()
        return or_(
            *(
                and_(
                    Post.target_apartment_ids.contains([str(membership.apartment_id)]),
                    or_(
                        Post.created_at >= membership.since,
                        CommunicationService._wrote_from(user, membership.apartment_id),
                    ),
                )
                for membership in user.memberships
            )
        )

    @staticmethod
    def _wrote_from(user: CurrentUserDTO, apartment_id: uuid.UUID) -> ColumnElement[bool]:
        """The caller started the post or commented on it on behalf of this apartment."""
        return or_(
            and_(Post.author_user_id == user.id, Post.author_apartment_id == apartment_id),
            exists().where(
                Comment.post_id == Post.id,
                Comment.author_user_id == user.id,
                Comment.author_apartment_id == apartment_id,
            ),
        )

    async def _visible_post(
        self,
        user: CurrentUserDTO,
        post_id: uuid.UUID,
        *,
        lock: Literal["update", "share"] | None = None,
    ) -> Post:
        query = select(Post).where(Post.id == post_id, self._visible_to(user))
        if lock is not None:
            # The row as it is now, locked: an edit and a hide of the same post never cross.
            query = query.with_for_update(of=Post, read=lock == "share").execution_options(
                populate_existing=True
            )
        post = await self.session.scalar(query)
        if post is None:
            raise _post_not_found()
        return post

    @staticmethod
    def _author_apartment(
        user: CurrentUserDTO,
        requested: uuid.UUID | None,
        target: TargetDTO,
        *,
        default_to_membership: bool,
    ) -> uuid.UUID | None:
        """The object whose privacy mode decides the author's badge, always inside the post's
        target (epic E14, section 3.2): a comment signed "Apt. 14" under a notice for the garages
        would tell everyone that Apt. 14 holds a garage.

        An explicit choice must be one of the caller's own objects inside the target. Without
        one, forum topics and comments use the caller's first object inside it (none for a board
        member without one there), and board posts none (the board speaks as the board).
        """
        if requested is not None:
            membership = user.membership_for(requested)
            if membership is None or not apartment_in_target(
                target,
                apartment_id=membership.apartment_id,
                kind=membership.apartment_kind,
                entrance=membership.entrance,
            ):
                raise _invalid_author_apartment()
            return requested
        return first_object_in(user, target) if default_to_membership else None

    async def _check_new_thread(
        self, user: CurrentUserDTO, request: PostCreateRequest
    ) -> uuid.UUID | None:
        """A thread goes to one apartment of the building, from the caller's own unless they are
        the board (both checked with the target). Returns the author's apartment."""
        (apartment_id,) = request.target_apartment_ids or ()
        if not await self.people.has_active_members(apartment_id):
            raise DomainError(
                status_code=422,
                error_code="APARTMENT_HAS_NO_RESIDENTS",
                message="Nobody in this apartment could read the thread.",
            )
        return self._thread_author(user, apartment_id, request.author_apartment_id)

    def _message_posted(
        self,
        thread: Post,
        comment_id: uuid.UUID | None,
        author_user_id: uuid.UUID,
        author_apartment_id: uuid.UUID | None,
    ) -> None:
        assert self.outbox is not None, "writes need the request outbox"
        self.outbox.add(
            ApartmentMessagePosted(
                post_id=thread.id,
                comment_id=comment_id,
                building_id=thread.building_id,
                apartment_id=_thread_apartment(thread),
                author_user_id=author_user_id,
                from_board=author_apartment_id is None,
            )
        )

    @staticmethod
    def _thread_author(
        user: CurrentUserDTO, thread_apartment_id: uuid.UUID, requested: uuid.UUID | None
    ) -> uuid.UUID | None:
        """The server decides who writes as whom; an explicit apartment must agree with it."""
        author_apartment_id = thread_author_apartment(thread_apartment_id, user.apartment_ids)
        if requested is not None and requested != author_apartment_id:
            raise _invalid_author_apartment()
        return author_apartment_id

    async def _badges(
        self, building_id: uuid.UUID, by_name: bool, keys: list[AuthorKey]
    ) -> dict[AuthorKey, AuthorBadgeDTO]:
        """Author badges from property: masked everywhere, by full name in the board's
        micro-forum (the documented exception, AGENTS.md), only within the caller's building."""
        if not keys:
            return {}
        if not by_name:
            return await self.badges.get_masked_author_badges(keys)
        named = await self.badges.get_named_author_badges(
            building_id, (user_id for user_id, _ in keys)
        )
        # An author not found in the building (never expected) is unknown, not a 500 (L-8).
        return {key: named.get(key[0], UNKNOWN_AUTHOR_BADGE) for key in keys}

    @staticmethod
    def _as_themselves(requested: uuid.UUID | None) -> None:
        """In the board's micro-forum everyone writes as themselves, never for an apartment."""
        if requested is not None:
            raise _invalid_author_apartment()

    async def _post_views(self, user: CurrentUserDTO, posts: list[Post]) -> list[PostView]:
        if not posts:
            return []
        counts = await self._comment_counts(post.id for post in posts)
        is_named = {post.id: post.post_type == PostType.BOARD_TOPIC for post in posts}
        # Two separate lookups: the same author key (e.g. the chairman, no apartment) must never
        # carry a name from the board's micro-forum onto a notice that residents read.
        named = await self._badges(
            user.building_id, True, [_author_key(p) for p in posts if is_named[p.id]]
        )
        masked = await self._badges(
            user.building_id, False, [_author_key(p) for p in posts if not is_named[p.id]]
        )
        return [
            self._post_view(
                user,
                post,
                (named if is_named[post.id] else masked)[_author_key(post)],
                counts.get(post.id, 0),
            )
            for post in posts
        ]

    async def _comment_counts(self, post_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
        rows = await self.session.execute(
            select(Comment.post_id, func.count())
            .where(Comment.post_id.in_(list(post_ids)))
            .group_by(Comment.post_id)
        )
        return {post_id: count for post_id, count in rows}

    @staticmethod
    def _post_view(
        user: CurrentUserDTO, post: Post, badge: AuthorBadgeDTO, comments_count: int
    ) -> PostView:
        return PostView(
            id=post.id,
            post_type=post.post_type,
            category=post.category,
            title=post.title,
            body=post.body,
            author_badge=badge,
            is_mine=post.author_user_id == user.id,
            target_scope=post.target_scope,
            target_entrance=post.target_entrance,
            target_apartment_ids=(
                [uuid.UUID(value) for value in post.target_apartment_ids]
                if post.target_apartment_ids is not None
                else None
            ),
            target_kinds=[ObjectKind(kind) for kind in post.target_kinds]
            if post.target_kinds
            else None,
            is_active=post.is_active,
            comments_enabled=post.comments_enabled,
            comments_count=comments_count,
            created_at=post.created_at,
            last_activity_at=post.last_activity_at,
            origin=post.origin,
            edited_at=post.edited_at,
            # Only the author and the board ever see a hidden topic (_visible_to).
            hidden_at=post.hidden_at,
            hidden_reason=post.hidden_reason,
        )

    @staticmethod
    def _comment_view(user: CurrentUserDTO, comment: Comment, badge: AuthorBadgeDTO) -> CommentView:
        is_mine = comment.author_user_id == user.id
        # A hidden comment is a placeholder, except for its author and the board.
        readable = comment.hidden_at is None or sees_hidden_text(user.building_role, is_mine)
        return CommentView(
            id=comment.id,
            post_id=comment.post_id,
            body=comment.body if readable else None,
            author_badge=badge,
            is_mine=is_mine,
            created_at=comment.created_at,
            edited_at=comment.edited_at,
            hidden_at=comment.hidden_at,
            hidden_reason=comment.hidden_reason if readable else None,
        )


def get_communication_service(
    session: DbSession,
    outbox: EventOutbox = Depends(get_event_outbox),
) -> CommunicationService:
    return CommunicationService(session, outbox)


# The name of each kind of post in stats/1 (docs/API.md section 17).
USAGE_POST_KINDS = {
    PostType.OFFICIAL_NOTICE: "official_notices",
    PostType.EMERGENCY: "emergency_alerts",
    PostType.FORUM_TOPIC: "forum_topics",
    PostType.BOARD_TOPIC: "board_topics",
    PostType.APARTMENT_THREAD: "apartment_threads",
}


async def usage_counts(session: AsyncSession, month: UtcMonth) -> dict[str, int]:
    """Posts of each kind and comments written in the month, for stats/1 (never who)."""
    post_type = cast(Post.post_type, String)  # as text: a kind of a newer release must not fail
    rows = await session.execute(
        select(post_type, func.count(Post.id))
        .where(Post.created_at >= month.start, Post.created_at < month.end)
        .group_by(post_type)
    )
    by_kind = {value: int(count) for value, count in rows.all()}
    counts = {name: by_kind.get(kind.value, 0) for kind, name in USAGE_POST_KINDS.items()}
    counts["comments"] = await rows_in_month(session, Comment.created_at, month)
    return counts
