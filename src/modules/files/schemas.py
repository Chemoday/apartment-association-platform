"""Public shapes of the file storage (docs/ARCHITECTURE.md section 10, docs/API.md section 12)."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel


class FilePurpose(StrEnum):
    ISSUE_PHOTO = "issue_photo"
    DOCUMENT = "document"


class QuotaClass(StrEnum):
    PHOTOS = "photos"
    DOCUMENTS = "documents"


PURPOSE_CLASS = {
    FilePurpose.ISSUE_PHOTO: QuotaClass.PHOTOS,
    FilePurpose.DOCUMENT: QuotaClass.DOCUMENTS,
}


class FileVariant(StrEnum):
    DISPLAY = "display"
    THUMB = "thumb"
    ORIGINAL = "original"


class PhotoVariant(StrEnum):
    """The variants a photo has (a subset of FileVariant)."""

    DISPLAY = "display"
    THUMB = "thumb"


@dataclass(frozen=True)
class FileDTO:
    id: uuid.UUID
    purpose: FilePurpose
    owner_ref: uuid.UUID
    content_type: str
    width: int | None
    height: int | None
    size_bytes: int
    created_at: datetime
    uploaded_by_caller: bool  # whether the user the module asked for uploaded it
    deleted: bool = False  # only find_repeat returns deleted files


# Usage (task F4; docs/API.md section 12)


class CategoryUsage(BaseModel):
    category: str
    used_bytes: int
    limit_bytes: int


class FileUsage(BaseModel):
    quota_bytes: int
    used_bytes: int
    used_percent: int
    pending_deletion_bytes: int
    categories: list[CategoryUsage]


# The management pulse (backend task 010; docs/API.md section 19)


class StorageLevel(StrEnum):
    OK = "OK"
    HIGH = "HIGH"  # the files or the photos fill the lower alert threshold of their room
    CRITICAL = "CRITICAL"  # the higher one


class StoragePulse(BaseModel):
    used_percent: int
    level: StorageLevel
