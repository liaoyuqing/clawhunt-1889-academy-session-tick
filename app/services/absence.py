"""Mark no-show enrollments absent after the grace window.

Rule from the work order: two hours after end_at (the make-up check-in window),
every enrollment of that session still in status enrolled and with no check-in
on any active activity module becomes absent.  One hour after end_at nothing
changes yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.academy import (
    AcademyCheckin,
    AcademyCheckinModule,
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySession,
    AcademySessionStatus,
)


def absence_cutoff(end_at: datetime, grace_hours: int = 2) -> datetime:
    return end_at + timedelta(hours=grace_hours)


def sessions_due_for_absence(
    db: Session, *, now: datetime, grace_hours: int = 2, limit: int | None = None
):
    """Finished, non-deleted sessions whose grace window has fully elapsed.

    Only `status = finished` qualifies: cancelled, scheduled, signup_open,
    signup_closed and in_progress are all left alone, so a terminal session
    that was cancelled before it ever ran never has its roster rewritten.
    The comparison is `end_at <= now - grace`, i.e. the sweep cannot fire at
    end_at + 1h59m, and the grace window is derived from the session's own
    end_at rather than from the wall clock of the run.
    """

    cutoff = now - timedelta(hours=grace_hours)
    stmt = (
        select(AcademySession.id, AcademySession.org_id, AcademySession.site_id)
        .where(
            AcademySession.deleted_at.is_(None),
            AcademySession.status == AcademySessionStatus.FINISHED,
            AcademySession.end_at <= cutoff,
        )
        .order_by(AcademySession.end_at, AcademySession.id)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return db.execute(stmt).all()


def _missing_checkin_clause(session_id: str):
    """NOT EXISTS a check-in against an active module of this session."""

    checkin_exists = (
        select(AcademyCheckin.id)
        .join(
            AcademyCheckinModule,
            AcademyCheckinModule.id == AcademyCheckin.module_id,
        )
        .where(
            AcademyCheckin.enrollment_id == AcademyEnrollment.id,
            AcademyCheckin.session_id == session_id,
            AcademyCheckin.deleted_at.is_(None),
            AcademyCheckinModule.is_active.is_(True),
            AcademyCheckinModule.deleted_at.is_(None),
        )
        # Correlate explicitly: the enclosing statement always selects from
        # AcademyEnrollment, so the subquery must not repeat it in its FROM.
        .correlate(AcademyEnrollment)
        .exists()
    )
    return ~checkin_exists


def pending_absent_enrollments(
    db: Session, *, session_id: str, limit: int | None = None
):
    """Enrolled, non-deleted rows with no active-module check-in, oldest first.

    The predicate is `status = enrolled`; waitlisted, cancelled and already
    absent rows are out of scope by construction.  Nothing here consults
    academy_session_transition: that ledger only records session status edges
    (UNIQUE(session_id, from_status, to_status)), so a tick that runs inside
    the grace window writes nothing and therefore cannot block the tick that
    arrives at end_at + 2h.
    """

    stmt = (
        select(AcademyEnrollment.id, AcademyEnrollment.member_ref)
        .where(
            AcademyEnrollment.session_id == session_id,
            AcademyEnrollment.status == AcademyEnrollmentStatus.ENROLLED,
            AcademyEnrollment.deleted_at.is_(None),
            _missing_checkin_clause(session_id),
        )
        .order_by(AcademyEnrollment.created_at, AcademyEnrollment.id)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return db.execute(stmt).all()


def mark_absent_for_session(
    db: Session, *, session_id: str, now: datetime, limit: int | None = None
) -> list[tuple[str, str]]:
    """Flip enrolled -> absent for one session.

    Returns the (enrollment id, member_ref) pairs that were flipped, so the
    caller can emit one outbox event per affected member without re-querying.
    """

    targets = pending_absent_enrollments(db, session_id=session_id, limit=limit)
    if not targets:
        return []

    flipped: list[tuple[str, str]] = []
    for row in targets:
        # Compare-and-set rather than a blind write: the WHERE clause repeats
        # the `status = enrolled` predicate, so a concurrent sweeper (or any
        # other actor that already flipped this row) makes this statement touch
        # zero rows.  `rowcount == 1` therefore means "this call is the one
        # that performed the transition"; anything else is a lost race and the
        # row is left exactly as the winner wrote it.
        result = db.execute(
            update(AcademyEnrollment)
            .where(
                AcademyEnrollment.id == row.id,
                AcademyEnrollment.status == AcademyEnrollmentStatus.ENROLLED,
                AcademyEnrollment.deleted_at.is_(None),
            )
            .values(
                status=AcademyEnrollmentStatus.ABSENT,
                absence_marked_at=now,
                updated_at=now,
            )
            .execution_options(synchronize_session="fetch")
        )
        if result.rowcount == 1:
            flipped.append((row.id, row.member_ref))
    return flipped
