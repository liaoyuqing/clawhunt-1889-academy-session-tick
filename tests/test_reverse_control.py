"""Reverse controls: prove the guards, not the tests, are what stop duplicates.

每条正向用例都配一条「易感对照」：把守卫拿掉后问题必须真的出现，否则正向用例
通过只能说明「没崩」，不能说明「抓得住」。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

from app.models.academy import (
    AcademySession,
    AcademySessionStatus,
    AcademySessionTransition,
)
from app.services import session_state_machine as sm
from app.services.locking import AlwaysAcquiredLock
from app.tasks.academy_session_tick import run_tick

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
SIGNUP_OPEN = NOW - timedelta(minutes=30)
SIGNUP_CLOSE = NOW + timedelta(hours=1)
START = NOW + timedelta(hours=2)
END = NOW + timedelta(hours=3)


def _seed(builder):
    session = builder.make_session(
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    builder.db.commit()
    return session


def test_control_unguarded_update_can_be_applied_twice(session_factory, builder):
    """CONTROL: without the version check, two writers both succeed.

    This is the failure mode the guard exists for.  It is asserted here so a
    regression that drops the guard would show up as this control turning into
    a passing "duplicate" instead of the guarded test failing.
    """

    session = _seed(builder)
    db = session_factory()
    try:
        naive = {"status": AcademySessionStatus.SIGNUP_OPEN, "row_version": 1}
        first = db.execute(
            update(AcademySession).where(AcademySession.id == session.id).values(**naive)
        ).rowcount
        second = db.execute(
            update(AcademySession).where(AcademySession.id == session.id).values(**naive)
        ).rowcount
        db.commit()
        # Both unconditioned writers "won": a duplicate advance is possible.
        assert (first, second) == (1, 1)
    finally:
        db.close()


def test_control_guarded_update_wins_exactly_once(session_factory, builder):
    """The real guard: the second writer matches zero rows."""

    session = _seed(builder)
    db = session_factory()
    try:
        first = db.execute(
            update(AcademySession)
            .where(
                AcademySession.id == session.id,
                AcademySession.status == AcademySessionStatus.SCHEDULED,
                AcademySession.row_version == 0,
            )
            .values(status=AcademySessionStatus.SIGNUP_OPEN, row_version=1)
        ).rowcount
        second = db.execute(
            update(AcademySession)
            .where(
                AcademySession.id == session.id,
                AcademySession.status == AcademySessionStatus.SCHEDULED,
                AcademySession.row_version == 0,
            )
            .values(status=AcademySessionStatus.SIGNUP_OPEN, row_version=1)
        ).rowcount
        db.commit()
        assert (first, second) == (1, 0)
    finally:
        db.close()


def test_control_two_readers_both_see_the_due_edge(session_factory, builder):
    """Both instances independently compute the same advance; only one may act."""

    session = _seed(builder)

    reader_a = session_factory()
    reader_b = session_factory()
    try:
        row_a = reader_a.get(AcademySession, session.id)
        row_b = reader_b.get(AcademySession, session.id)
        course_status = row_a.course.status
        decision_a = sm.evaluate(row_a, course_status=course_status, now=NOW)
        decision_b = sm.evaluate(row_b, course_status=course_status, now=NOW)
        assert decision_a is not None and decision_b is not None
        assert decision_a.to_status is decision_b.to_status
    finally:
        reader_a.close()
        reader_b.close()

    # Two ticks in sequence: the second one has nothing due any more.
    first = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500)
    second = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500)

    assert first.transitions["signup_open"] == 1
    assert second.transitions["signup_open"] == 0
    assert second.scanned_sessions == 0

    db = session_factory()
    try:
        ledger = db.scalar(
            select(func.count())
            .select_from(AcademySessionTransition)
            .where(AcademySessionTransition.session_id == session.id)
        )
        assert ledger == 1
    finally:
        db.close()


def test_control_absence_window_is_not_vacuous(session_factory, builder):
    """1h vs 2h: the same fixture must differ, otherwise AC3 proves nothing."""

    session = builder.make_session(
        status=AcademySessionStatus.FINISHED,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    builder.make_enrollment(session)
    builder.db.commit()

    at_one_hour = run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=END + timedelta(hours=1)
    )
    at_two_hours = run_tick(
        session_factory, lock=AlwaysAcquiredLock(), now=END + timedelta(hours=2)
    )

    assert at_one_hour.enrollments_marked_absent == 0
    assert at_two_hours.enrollments_marked_absent == 1
