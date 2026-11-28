"""AC1: freeze four instants with freezegun; the session walks the four states.

时间轴（全部为 UTC，全部为虚构数据）：
  09:00 signup_open_at   10:00 signup_close_at   11:00 start_at   12:00 end_at
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from freezegun import freeze_time

from app.models.academy import AcademySessionStatus, CourseStatus
from app.services.locking import AlwaysAcquiredLock
from app.tasks.academy_session_tick import run_tick

SIGNUP_OPEN = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
SIGNUP_CLOSE = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
START = datetime(2026, 6, 1, 11, 0, tzinfo=timezone.utc)
END = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def _seed(builder):
    session = builder.make_session(
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    builder.db.commit()
    return session


def _tick(session_factory):
    """Called inside a freeze_time block; the task reads datetime.now()."""

    return run_tick(
        session_factory,
        lock=AlwaysAcquiredLock(),
        batch_size=500,
    )


def _status(session_factory, session_id: str) -> str:
    from app.models.academy import AcademySession

    db = session_factory()
    try:
        return db.get(AcademySession, session_id).status.value
    finally:
        db.close()


def test_freezegun_four_instants_walk_the_four_states(session_factory, builder):
    session = _seed(builder)
    observed = []

    with freeze_time("2026-06-01 08:59:00"):
        before = _tick(session_factory)
        assert before.transitions["signup_open"] == 0
        observed.append((datetime.now(timezone.utc).isoformat(), _status(session_factory, session.id)))

    with freeze_time("2026-06-01 09:00:00"):
        first = _tick(session_factory)
        observed.append((datetime.now(timezone.utc).isoformat(), _status(session_factory, session.id)))
        assert first.transitions["signup_open"] == 1
        assert first.transition_reasons["signup_open_at"] == 1

    with freeze_time("2026-06-01 10:00:00"):
        second = _tick(session_factory)
        observed.append((datetime.now(timezone.utc).isoformat(), _status(session_factory, session.id)))
        assert second.transitions["signup_closed"] == 1
        assert second.transition_reasons["signup_close_at"] == 1

    with freeze_time("2026-06-01 11:00:00"):
        third = _tick(session_factory)
        observed.append((datetime.now(timezone.utc).isoformat(), _status(session_factory, session.id)))
        assert third.transitions["in_progress"] == 1

    with freeze_time("2026-06-01 12:00:00"):
        fourth = _tick(session_factory)
        observed.append((datetime.now(timezone.utc).isoformat(), _status(session_factory, session.id)))
        assert fourth.transitions["finished"] == 1
        assert fourth.transition_reasons["end_at"] == 1

    assert [status for _, status in observed] == [
        "scheduled",
        "signup_open",
        "signup_closed",
        "in_progress",
        "finished",
    ]
    # Every edge is recorded exactly once in the audit ledger.
    from sqlalchemy import select

    from app.models.academy import AcademySessionTransition

    db = session_factory()
    try:
        edges = db.scalars(
            select(AcademySessionTransition).where(
                AcademySessionTransition.session_id == session.id
            )
        ).all()
        assert [(e.from_status, e.to_status) for e in edges] == [
            ("scheduled", "signup_open"),
            ("signup_open", "signup_closed"),
            ("signup_closed", "in_progress"),
            ("in_progress", "finished"),
        ]
    finally:
        db.close()


def test_scheduled_session_does_not_open_while_course_is_draft(session_factory, builder):
    draft = builder.make_course(status=CourseStatus.DRAFT)
    session = builder.make_session(
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
        course=draft,
    )
    builder.db.commit()

    with freeze_time("2026-06-01 09:30:00"):
        result = _tick(session_factory)

    assert result.transitions["signup_open"] == 0
    assert _status(session_factory, session.id) == "scheduled"


def test_signup_closes_when_seats_and_waitlist_are_both_full(session_factory, builder):
    session = builder.make_session(
        status=AcademySessionStatus.SIGNUP_OPEN,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
        capacity=2,
        waitlist_capacity=1,
        enrolled_count=2,
        waitlist_count=1,
    )
    builder.db.commit()

    with freeze_time("2026-06-01 09:30:00"):
        result = _tick(session_factory)

    assert result.transitions["signup_closed"] == 1
    assert result.transition_reasons["capacity_and_waitlist_full"] == 1
    assert _status(session_factory, session.id) == "signup_closed"


def test_seats_full_but_waitlist_open_keeps_signup_open(session_factory, builder):
    session = builder.make_session(
        status=AcademySessionStatus.SIGNUP_OPEN,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
        capacity=2,
        waitlist_capacity=5,
        enrolled_count=2,
        waitlist_count=1,
    )
    builder.db.commit()

    with freeze_time("2026-06-01 09:30:00"):
        result = _tick(session_factory)

    assert result.transitions["signup_closed"] == 0
    assert _status(session_factory, session.id) == "signup_open"


def test_only_one_edge_per_tick_even_when_much_time_has_passed(session_factory, builder):
    session = builder.make_session(
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    builder.db.commit()

    with freeze_time("2026-06-01 11:30:00"):
        result = _tick(session_factory)

    # One edge per run: no state is ever skipped.
    assert result.transitions["signup_open"] == 1
    assert _status(session_factory, session.id) == "signup_open"


def test_repeated_tick_at_same_instant_is_idempotent(session_factory, builder):
    session = _seed(builder)

    with freeze_time("2026-06-01 09:00:00"):
        first = _tick(session_factory)
        second = _tick(session_factory)

    assert first.transitions["signup_open"] == 1
    assert second.transitions["signup_open"] == 0
    assert _status(session_factory, session.id) == "signup_open"
