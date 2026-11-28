"""State-machine unit tests: illegal edges, terminal states, capacity rule."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models.academy import AcademySessionStatus, CourseStatus
from app.services import session_state_machine as sm


class Row:
    """Minimal stand-in for AcademySession (the machine is DB free)."""

    def __init__(self, **kwargs):
        self.id = "session-x"
        self.capacity = kwargs.pop("capacity", 10)
        self.waitlist_capacity = kwargs.pop("waitlist_capacity", 5)
        self.enrolled_count = kwargs.pop("enrolled_count", 0)
        self.waitlist_count = kwargs.pop("waitlist_count", 0)
        for key, value in kwargs.items():
            setattr(self, key, value)


NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
T = lambda offset_hours: NOW.replace(hour=12) + __import__("datetime").timedelta(hours=offset_hours)


@pytest.mark.parametrize(
    "from_status,to_status",
    [
        (AcademySessionStatus.SCHEDULED, AcademySessionStatus.SIGNUP_CLOSED),
        (AcademySessionStatus.SCHEDULED, AcademySessionStatus.IN_PROGRESS),
        (AcademySessionStatus.SIGNUP_OPEN, AcademySessionStatus.IN_PROGRESS),
        (AcademySessionStatus.SIGNUP_CLOSED, AcademySessionStatus.SIGNUP_OPEN),
        (AcademySessionStatus.SIGNUP_CLOSED, AcademySessionStatus.FINISHED),
        (AcademySessionStatus.IN_PROGRESS, AcademySessionStatus.SIGNUP_CLOSED),
    ],
)
def test_illegal_edges_are_rejected(from_status, to_status):
    assert sm.can_transition(from_status, to_status) is False
    with pytest.raises(sm.IllegalTransitionError):
        sm.assert_transition(from_status, to_status)


@pytest.mark.parametrize(
    "from_status,to_status",
    [
        (AcademySessionStatus.SCHEDULED, AcademySessionStatus.SIGNUP_OPEN),
        (AcademySessionStatus.SIGNUP_OPEN, AcademySessionStatus.SIGNUP_CLOSED),
        (AcademySessionStatus.SIGNUP_CLOSED, AcademySessionStatus.IN_PROGRESS),
        (AcademySessionStatus.IN_PROGRESS, AcademySessionStatus.FINISHED),
    ],
)
def test_legal_forward_edges_are_accepted(from_status, to_status):
    assert sm.can_transition(from_status, to_status) is True
    sm.assert_transition(from_status, to_status)


@pytest.mark.parametrize(
    "terminal", [AcademySessionStatus.FINISHED, AcademySessionStatus.CANCELLED]
)
def test_terminal_states_never_move(terminal):
    assert sm.is_terminal(terminal) is True
    for target in AcademySessionStatus:
        assert sm.can_transition(terminal, target) is False

    row = Row(
        status=terminal,
        signup_open_at=NOW,
        signup_close_at=NOW,
        start_at=NOW,
        end_at=NOW,
    )
    assert sm.evaluate(row, course_status=CourseStatus.PUBLISHED, now=NOW) is None


def test_backwards_and_skipping_edges_never_emitted():
    """Even when the clock jumps far ahead, evaluate returns one forward edge only."""

    row = Row(
        status=AcademySessionStatus.SCHEDULED,
        signup_open_at=NOW,
        signup_close_at=NOW,
        start_at=NOW,
        end_at=NOW,
    )
    decision = sm.evaluate(row, course_status=CourseStatus.PUBLISHED, now=NOW)
    assert decision.to_status is AcademySessionStatus.SIGNUP_OPEN

    row.status = AcademySessionStatus.SIGNUP_OPEN
    decision = sm.evaluate(row, course_status=CourseStatus.PUBLISHED, now=NOW)
    assert decision.to_status is AcademySessionStatus.SIGNUP_CLOSED


def test_evaluate_returns_none_before_the_boundary():
    row = Row(
        status=AcademySessionStatus.SCHEDULED,
        signup_open_at=datetime(2026, 6, 1, 13, 0, tzinfo=timezone.utc),
        signup_close_at=datetime(2026, 6, 1, 14, 0, tzinfo=timezone.utc),
        start_at=datetime(2026, 6, 1, 15, 0, tzinfo=timezone.utc),
        end_at=datetime(2026, 6, 1, 16, 0, tzinfo=timezone.utc),
    )
    assert sm.evaluate(row, course_status=CourseStatus.PUBLISHED, now=NOW) is None


def test_signup_is_full_needs_both_seats_and_waitlist():
    full = dict(capacity=2, waitlist_capacity=1, enrolled_count=2, waitlist_count=1)
    assert sm.signup_is_full(**full) is True
    assert sm.signup_is_full(**{**full, "waitlist_count": 0}) is False
    assert sm.signup_is_full(**{**full, "enrolled_count": 1}) is False


def test_close_when_waitlist_full_can_be_disabled():
    args = dict(capacity=2, waitlist_capacity=1, enrolled_count=2, waitlist_count=0)
    assert sm.signup_is_full(**args) is False
    assert sm.signup_is_full(**args, close_when_waitlist_full=False) is True
