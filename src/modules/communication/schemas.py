"""Public enums and DTOs of the communication module (docs/API.md, section 4).

Authors leave this module only as an AuthorBadgeDTO resolved by AuthorBadgeService: no payload
carries a user id, a name, an email or a phone.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

from src.core.validation import safe_text
from src.modules.property.schemas import (
    AuthorBadgeDTO,
    ObjectKind,
    TargetKinds,
    TargetScope,
)


class PostType(StrEnum):
    EMERGENCY = "EMERGENCY"
    OFFICIAL_NOTICE = "OFFICIAL_NOTICE"
    FORUM_TOPIC = "FORUM_TOPIC"
    # A private conversation between the board and one apartment (epic E8, task P2).
    APARTMENT_THREAD = "APARTMENT_THREAD"
    # The micro-forum of the chairman and the board (epic E8, task P4).
    BOARD_TOPIC = "BOARD_TOPIC"


class PostOrigin(StrEnum):
    """Who published a post when it was not a person writing it (epic E10)."""

    MAINTENANCE = "MAINTENANCE"


class PostCategory(StrEnum):
    GENERAL = "GENERAL"
    WATER_SHUTOFF = "WATER_SHUTOFF"
    MAINTENANCE = "MAINTENANCE"
    MARKETPLACE = "MARKETPLACE"


TITLE_MAX_LENGTH = 255  # VARCHAR(255)
POST_BODY_MAX_LENGTH = 10_000
COMMENT_BODY_MAX_LENGTH = 4_000
MAX_TARGET_APARTMENTS = 500
FEED_PAGE_MAX = 100
COMMENTS_PAGE_MAX = 500
COMMENTS_PAGE_DEFAULT = 200
HIDE_REASON_MAX_LENGTH = 500  # VARCHAR(500)

TitleText = safe_text(TITLE_MAX_LENGTH)
PostBodyText = safe_text(POST_BODY_MAX_LENGTH)
CommentBodyText = safe_text(COMMENT_BODY_MAX_LENGTH)
HideReasonText = safe_text(HIDE_REASON_MAX_LENGTH)


def _unique_apartment_ids(ids: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
    """Drop duplicates (keeping order), then apply the limit; an empty list means "not given"."""
    if not ids:
        return None
    unique = list(dict.fromkeys(ids))
    if len(unique) > MAX_TARGET_APARTMENTS:
        raise ValueError(f"at most {MAX_TARGET_APARTMENTS} different apartments can be targeted")
    return unique


# The raw list is capped before its items are validated, so a huge one costs one error, not one
# per item (audit DOS-10); duplicates still count towards the cap.
TargetApartmentIds = Annotated[
    Annotated[list[uuid.UUID], Field(max_length=2 * MAX_TARGET_APARTMENTS)] | None,
    AfterValidator(_unique_apartment_ids),
]


# --- Requests ------------------------------------------------------------------------------------


class PostCreateRequest(BaseModel):
    """Body of POST /api/v1/communication/posts."""

    model_config = ConfigDict(extra="forbid")

    post_type: PostType
    category: PostCategory = PostCategory.GENERAL
    title: TitleText
    body: PostBodyText
    target_scope: TargetScope = TargetScope.ALL_BUILDING
    target_entrance: StrictInt | None = Field(default=None, ge=1, le=1000)
    target_apartment_ids: TargetApartmentIds = None
    target_kinds: TargetKinds = None
    comments_enabled: StrictBool = True
    # The apartment the author writes from; it decides the badge (docs/API.md, section 4).
    author_apartment_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _threads_take_replies(self) -> "PostCreateRequest":
        if self.post_type == PostType.APARTMENT_THREAD and not self.comments_enabled:
            raise ValueError("a thread with the board always takes replies (comments_enabled)")
        return self


class CommentCreateRequest(BaseModel):
    """Body of POST /api/v1/communication/posts/{post_id}/comments."""

    model_config = ConfigDict(extra="forbid")

    body: CommentBodyText
    author_apartment_id: uuid.UUID | None = None


class PostEditRequest(BaseModel):
    """Body of PATCH /api/v1/communication/posts/{post_id}: the new title, body or both."""

    model_config = ConfigDict(extra="forbid")

    title: TitleText | None = None
    body: PostBodyText | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> "PostEditRequest":
        if self.title is None and self.body is None:
            raise ValueError("give a new title, a new body or both")
        return self


class CommentEditRequest(BaseModel):
    """Body of PATCH /api/v1/communication/posts/{post_id}/comments/{comment_id}."""

    model_config = ConfigDict(extra="forbid")

    body: CommentBodyText


class HideRequest(BaseModel):
    """Body of POST .../hide: why the board hides it (shown to the author and the board)."""

    model_config = ConfigDict(extra="forbid")

    reason: HideReasonText


# --- Responses -----------------------------------------------------------------------------------


class PostView(BaseModel):
    id: uuid.UUID
    post_type: PostType
    category: PostCategory
    title: str
    body: str
    author_badge: AuthorBadgeDTO
    is_mine: bool
    target_scope: TargetScope
    target_entrance: int | None
    target_apartment_ids: list[uuid.UUID] | None
    target_kinds: list[ObjectKind] | None
    is_active: bool
    comments_enabled: bool
    comments_count: int
    created_at: datetime
    # The newest comment's time, or created_at without comments; the thread inbox sorts by it.
    last_activity_at: datetime
    # MAINTENANCE for a reminder or notice the maintenance calendar published (epic E10).
    origin: PostOrigin | None = None
    # Moderation (docs/API.md section 4): the author's last edit; the board hiding a forum topic.
    edited_at: datetime | None = None
    hidden_at: datetime | None = None
    hidden_reason: str | None = None


class EmergencyView(PostView):
    """An active emergency for the banner; acknowledged_at is the caller's own acknowledgement."""

    acknowledged_at: datetime | None


class CommentView(BaseModel):
    id: uuid.UUID
    post_id: uuid.UUID
    # None for a hidden comment, except for its author and the board (a placeholder).
    body: str | None
    author_badge: AuthorBadgeDTO
    is_mine: bool
    created_at: datetime
    edited_at: datetime | None = None
    hidden_at: datetime | None = None
    hidden_reason: str | None = None


class PostDetail(PostView):
    comments: list[CommentView]


class AcknowledgeResponse(BaseModel):
    post_id: uuid.UUID
    acknowledged_at: datetime


class ResolveResponse(BaseModel):
    post_id: uuid.UUID
    is_active: bool


class EmergencyRefDTO(BaseModel):
    """An emergency as the notifications module sees it (system-level; no author name).

    `author_user_id` is only compared, never shown: notifications skip the author. `title` and
    `body` are the board's own text, sent as the emergency message (owner decision, E1 section 5);
    never log them.
    """

    model_config = ConfigDict(frozen=True)

    post_id: uuid.UUID
    building_id: uuid.UUID
    author_user_id: uuid.UUID
    is_active: bool
    target_scope: TargetScope
    target_entrance: int | None
    target_apartment_ids: tuple[uuid.UUID, ...]
    target_kinds: tuple[ObjectKind, ...] = ()
    title: str
    body: str
    category: PostCategory


class ThreadRefDTO(BaseModel):
    """A board <-> apartment thread as the notifications module sees it (no title, no body)."""

    model_config = ConfigDict(frozen=True)

    post_id: uuid.UUID
    building_id: uuid.UUID
    apartment_id: uuid.UUID
