"""AC3: two hours after end_at, un-checked-in enrollments become absent.

At one hour after end_at they must still be enrolled.  Checked-in members are
never flipped, and a check-in against a de-activated module does not count.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models.academy import (
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySessionStatus,
)
from app.services.locking import AlwaysAcquiredLock
from app.tasks.academy_session_tick import run_tick

END = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
SIGNUP_OPEN = END - timedelta(hours=3)
SIGNUP_CLOSE = END - timedelta(hours=2)
START = END - timedelta(hours=1)


def _finished_session(builder, *, end_at=END):
    session = builder.make_session(
        status=AcademySessionStatus.FINISHED,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=end_at,
    )
    module = builder.make_module(session, active=True)
    return session, module


def _statuses(session_factory, session_id: str):
    db = session_factory()
    try:
        rows = db.scalars(
            select(AcademyEnrollment)
            .where(AcademyEnrollment.session_id == session_id)
            .order_by(AcademyEnrollment.member_ref)
        ).all()
        return {row.member_ref: row.status.value for row in rows}
    finally:
        db.close()


def test_one_hour_after_end_everyone_stays_enrolled(session_factory, builder):
    session, module = _finished_session(builder)
    quiet = builder.make_enrollment(session)
    present = builder.make_enrollment(session)
    builder.check_in(session, present, module, at=END - timedelta(minutes=10))
    builder.db.commit()

    one_hour_later = END + timedelta(hours=1)
    result = run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=one_hour_later, batch_size=500
    )

    assert result.enrollments_marked_absent == 0
    assert _statuses(session_factory, session.id) == {
        quiet.member_ref: "enrolled",
        present.member_ref: "enrolled",
    }


def test_two_hours_after_end_the_no_show_becomes_absent(session_factory, builder):
    session, module = _finished_session(builder)
    quiet = builder.make_enrollment(session)
    present = builder.make_enrollment(session)
    builder.check_in(session, present, module, at=END - timedelta(minutes=10))
    builder.db.commit()

    two_hours_later = END + timedelta(hours=2)
    result = run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=two_hours_later, batch_size=500
    )

    assert result.enrollments_marked_absent == 1
    assert _statuses(session_factory, session.id) == {
        quiet.member_ref: "absent",
        present.member_ref: "enrolled",
    }

    db = session_factory()
    try:
        row = db.scalars(
            select(AcademyEnrollment).where(AcademyEnrollment.id == quiet.id)
        ).one()
        assert row.status is AcademyEnrollmentStatus.ABSENT
        assert row.absence_marked_at is not None
    finally:
        db.close()


def test_boundary_is_measured_from_end_at_not_from_now(session_factory, builder):
    """A second session ending later is untouched by the same run."""

    early, early_module = _finished_session(builder, end_at=END - timedelta(hours=5))
    late, late_module = _finished_session(builder, end_at=END + timedelta(hours=3))
    early_quiet = builder.make_enrollment(early)
    late_quiet = builder.make_enrollment(late)
    builder.db.commit()

    result = run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=END + timedelta(hours=2), batch_size=500
    )

    assert result.enrollments_marked_absent == 1
    assert _statuses(session_factory, early.id)[early_quiet.member_ref] == "absent"
    assert _statuses(session_factory, late.id)[late_quiet.member_ref] == "enrolled"


def test_checkin_on_deactivated_module_does_not_count(session_factory, builder):
    session = builder.make_session(
        status=AcademySessionStatus.FINISHED,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    stale_module = builder.make_module(session, active=False)
    member = builder.make_enrollment(session)
    builder.check_in(session, member, stale_module, at=END - timedelta(minutes=5))
    builder.db.commit()

    result = run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=END + timedelta(hours=2), batch_size=500
    )

    assert result.enrollments_marked_absent == 1
    assert _statuses(session_factory, session.id)[member.member_ref] == "absent"


def test_absence_is_idempotent(session_factory, builder):
    session, _module = _finished_session(builder)
    builder.make_enrollment(session)
    builder.db.commit()

    at = END + timedelta(hours=2)
    first = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=at, batch_size=500)
    second = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=at, batch_size=500)

    assert first.enrollments_marked_absent == 1
    assert second.enrollments_marked_absent == 0


def test_waitlisted_and_cancelled_enrollments_are_left_alone(session_factory, builder):
    session, _module = _finished_session(builder)
    waiting = builder.make_enrollment(session, status=AcademyEnrollmentStatus.WAITLISTED)
    cancelled = builder.make_enrollment(session, status=AcademyEnrollmentStatus.CANCELLED)
    builder.db.commit()

    run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=END + timedelta(hours=2), batch_size=500
    )

    statuses = _statuses(session_factory, session.id)
    assert statuses[waiting.member_ref] == "waitlisted"
    assert statuses[cancelled.member_ref] == "cancelled"
