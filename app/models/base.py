"""Column conventions required by the platform-wide technical agreement.

Every business table carries id(UUID), org_id, site_id, created_at, created_by,
updated_at and deleted_at (soft delete).  Identifiers are stored as 36-char
strings so the same schema runs on PostgreSQL in production and on SQLite in
the frozen-clock unit tests.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column


def new_uuid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    """Timezone-aware UTC now.

    Kept as a module-level callable so freezegun freezes it together with
    datetime.now and so tests can swap in a deterministic clock.
    """

    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """Treat a naive datetime as UTC.

    PostgreSQL with timezone=True returns aware values, SQLite returns naive
    ones; normalising here keeps every comparison backend independent.
    """

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class TimestampMixin:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    org_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
