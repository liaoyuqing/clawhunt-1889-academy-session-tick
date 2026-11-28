"""AC3 hardening: terminal states, soft deletes, and the grace window.

These cases pin down two readings that reviewers have raised:

1. The absence sweep is not gated by the session transition ledger.  The
   ledger only records session status edges (UNIQUE(session_id,
   from_status, to_status)); the sweep selects enrollments that are still
   `enrolled` and flips them, so a run 90 minutes after end_at changes
   nothing and cannot block the run at 120 minutes.
2. A cancelled session is a terminal state: its enrollments are never
   flipped to absent, even once end_at is long past.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.models.academy import (
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySessionStatus,
    AcademySessionTransition,
)
from app.services.locking import AlwaysAcquiredLock
from app.tasks.academy_session_tick import run_tick

END = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
SIGNUP_OPEN = END - timedelta(hours=3)
SIGNUP_CLOSE = END - timedelta(hours=2)
START = END - timedelta(hours=1)


def _session(builder, *, status=AcademySessionStatus.FINISHED, end_at=END):
    session = builder.make_session(
        status=status,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=end_at,
    )
    builder.make_module(session, active=True)
    return session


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


def _ledger_rows(session_factory, session_id: str) -> int:
    db = session_factory()
    try:
        return len(
            db.scalars(
                select(AcademySessionTransition).where(
                    AcademySessionTransition.session_id == session_id
                )
            ).all()
        )
    finally:
        db.close()


def _tick(session_factory, now):
    return run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=now, batch_size=500
    )


def test_cancelled_session_is_never_swept(session_factory, builder):
    """A terminal session keeps its enrollments enrolled forever."""

    session = _session(builder, status=AcademySessionStatus.CANCELLED)
    member = builder.make_enrollment(session)
    builder.db.commit()

    result = _tick(session_factory, END + timedelta(hours=3))

    assert result.enrollments_marked_absent == 0
    assert _statuses(session_factory, session.id)[member.member_ref] == "enrolled"


def test_soft_deleted_session_is_skipped(session_factory, builder):
    session = _session(builder)
    member = builder.make_enrollment(session)
    session.deleted_at = END + timedelta(minutes=1)
    builder.db.commit()

    result = _tick(session_factory, END + timedelta(hours=3))

    assert result.enrollments_marked_absent == 0
    assert _statuses(session_factory, session.id)[member.member_ref] == "enrolled"


def test_soft_deleted_enrollment_is_skipped(session_factory, builder):
    session = _session(builder)
    gone = builder.make_enrollment(session)
    kept = builder.make_enrollment(session)
    gone.deleted_at = END + timedelta(minutes=1)
    builder.db.commit()

    result = _tick(session_factory, END + timedelta(hours=2))

    assert result.enrollments_marked_absent == 1
    statuses = _statuses(session_factory, session.id)
    assert statuses[gone.member_ref] == "enrolled"
    assert statuses[kept.member_ref] == "absent"


def test_runs_inside_the_grace_window_do_not_block_the_later_sweep(
    session_factory, builder
):
    """Twelve five-minute ticks from end_at+1h up to end_at+1h55m, then the sweep.

    Nothing happens before the boundary, no ledger row is written, and the
    tick that lands on end_at+2h flips exactly one enrollment.
    """

    session = _session(builder)
    member = builder.make_enrollment(session)
    builder.db.commit()

    start = END + timedelta(hours=1)
    # 1h, 1h05, ... 1h55 - every run is strictly before the 2h boundary.
    early_runs = [
        _tick(session_factory, start + timedelta(minutes=5 * i)) for i in range(12)
    ]
    assert sum(run.enrollments_marked_absent for run in early_runs) == 0
    assert _statuses(session_factory, session.id)[member.member_ref] == "enrolled"
    assert _ledger_rows(session_factory, session.id) == 0

    boundary = _tick(session_factory, END + timedelta(hours=2))
    assert boundary.enrollments_marked_absent == 1
    assert _statuses(session_factory, session.id)[member.member_ref] == "absent"
    assert _ledger_rows(session_factory, session.id) == 0

    after = _tick(session_factory, END + timedelta(hours=2, minutes=5))
    assert after.enrollments_marked_absent == 0


def test_absence_does_not_touch_session_status(session_factory, builder):
    """The sweep only moves enrollments; the session stays finished."""

    session = _session(builder)
    builder.make_enrollment(session)
    builder.db.commit()

    result = _tick(session_factory, END + timedelta(hours=2))
    assert result.enrollments_marked_absent == 1
    assert sum(result.transitions.values()) == 0
    assert result.skipped_conflicts == 0
    assert _ledger_rows(session_factory, session.id) == 0

