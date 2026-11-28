"""Academy (xueyuan) tables: courses, sessions, enrollments, check-ins.

Only fictional data is used in tests and fixtures.  No personal information is
stored beyond a synthetic member identifier.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.base import TimestampMixin


class CourseStatus(str, enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class AcademySessionStatus(str, enum.Enum):
    """Session lifecycle.

    scheduled -> signup_open -> signup_closed -> in_progress -> finished.
    cancelled and finished are terminal states.
    """

    SCHEDULED = "scheduled"
    SIGNUP_OPEN = "signup_open"
    SIGNUP_CLOSED = "signup_closed"
    IN_PROGRESS = "in_progress"
    FINISHED = "finished"
    CANCELLED = "cancelled"


TERMINAL_SESSION_STATUSES = frozenset(
    {AcademySessionStatus.FINISHED, AcademySessionStatus.CANCELLED}
)

# The only legal forward edges of the state machine.  Anything else is an
# illegal transition and is rejected by SessionStateMachine.
SESSION_TRANSITIONS: dict[AcademySessionStatus, AcademySessionStatus] = {
    AcademySessionStatus.SCHEDULED: AcademySessionStatus.SIGNUP_OPEN,
    AcademySessionStatus.SIGNUP_OPEN: AcademySessionStatus.SIGNUP_CLOSED,
    AcademySessionStatus.SIGNUP_CLOSED: AcademySessionStatus.IN_PROGRESS,
    AcademySessionStatus.IN_PROGRESS: AcademySessionStatus.FINISHED,
}


class AcademyEnrollmentStatus(str, enum.Enum):
    ENROLLED = "enrolled"
    WAITLISTED = "waitlisted"
    ABSENT = "absent"
    CANCELLED = "cancelled"


def _enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        length=24,
        values_callable=lambda cls: [m.value for m in cls],
        validate_strings=True,
    )


class AcademyCourse(TimestampMixin, Base):
    __tablename__ = "academy_course"

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[CourseStatus] = mapped_column(
        _enum(CourseStatus, "academy_course_status"),
        nullable=False,
        default=CourseStatus.DRAFT,
        index=True,
    )

    sessions: Mapped[list["AcademySession"]] = relationship(back_populates="course")


class AcademySession(TimestampMixin, Base):
    __tablename__ = "academy_session"
    __table_args__ = (
        CheckConstraint("capacity >= 0", name="ck_session_capacity_non_negative"),
        CheckConstraint(
            "waitlist_capacity >= 0", name="ck_session_waitlist_capacity_non_negative"
        ),
        Index("ix_session_status_signup_open_at", "status", "signup_open_at"),
        Index("ix_session_status_end_at", "status", "end_at"),
    )

    course_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_course.id"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[AcademySessionStatus] = mapped_column(
        _enum(AcademySessionStatus, "academy_session_status"),
        nullable=False,
        default=AcademySessionStatus.SCHEDULED,
        index=True,
    )
    signup_open_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    signup_close_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    waitlist_capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    enrolled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    waitlist_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Optimistic concurrency token: every accepted transition bumps it, so two
    # workers that both believe they own the row cannot both commit.
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    course: Mapped[AcademyCourse] = relationship(back_populates="sessions")
    enrollments: Mapped[list["AcademyEnrollment"]] = relationship(
        back_populates="session"
    )
    modules: Mapped[list["AcademyCheckinModule"]] = relationship(
        back_populates="session"
    )


class AcademyEnrollment(TimestampMixin, Base):
    __tablename__ = "academy_enrollment"
    __table_args__ = (
        UniqueConstraint(
            "session_id", "member_ref", name="uq_enrollment_session_member"
        ),
        Index("ix_enrollment_session_status", "session_id", "status"),
    )

    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_session.id"), nullable=False, index=True
    )
    # Synthetic member reference (for example "member-0007"); no real identity.
    member_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[AcademyEnrollmentStatus] = mapped_column(
        _enum(AcademyEnrollmentStatus, "academy_enrollment_status"),
        nullable=False,
        default=AcademyEnrollmentStatus.ENROLLED,
        index=True,
    )
    absence_marked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    session: Mapped[AcademySession] = relationship(back_populates="enrollments")


class AcademyCheckinModule(TimestampMixin, Base):
    """An activity module (huodong mokuai) of one session.

    Only modules with is_active true count for attendance; a check-in recorded
    against a de-activated module does not keep an enrollment present.
    """

    __tablename__ = "academy_checkin_module"
    __table_args__ = (
        UniqueConstraint("session_id", "module_key", name="uq_module_session_key"),
    )

    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_session.id"), nullable=False, index=True
    )
    module_key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    session: Mapped[AcademySession] = relationship(back_populates="modules")


class AcademyCheckin(TimestampMixin, Base):
    __tablename__ = "academy_checkin"
    __table_args__ = (
        Index("ix_checkin_enrollment_module", "enrollment_id", "module_id"),
    )

    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_session.id"), nullable=False, index=True
    )
    enrollment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_enrollment.id"), nullable=False, index=True
    )
    module_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_checkin_module.id"), nullable=False
    )
    checked_in_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    method: Mapped[str] = mapped_column(String(32), nullable=False, default="qr")


class AcademySessionTransition(TimestampMixin, Base):
    """Append-only audit trail; also the idempotency ledger for the tick."""

    __tablename__ = "academy_session_transition"
    __table_args__ = (
        UniqueConstraint(
            "session_id",
            "from_status",
            "to_status",
            name="uq_transition_session_edge",
        ),
    )

    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("academy_session.id"), nullable=False, index=True
    )
    from_status: Mapped[str] = mapped_column(String(24), nullable=False)
    to_status: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    tick_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)


class NotificationOutbox(TimestampMixin, Base):
    """Outbox consumed by S3-MINI (member mini-program).

    The mini-program is delivered by another work order; until its endpoint is
    available this table is the integration point (see README).
    """

    __tablename__ = "academy_notification_outbox"

    session_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    event: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(String(2000), nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
