"""Pure, side-effect free state machine for an academy session.

Kept free of database access so it can be unit tested in isolation and reused
by an admin UI later.  Every rule here mirrors one sentence of the work order:

  scheduled      -> signup_open    when now >= signup_open_at and the course is published
  signup_open    -> signup_closed  when now >= signup_close_at, or seats and wait list are full
  signup_closed  -> in_progress    when now >= start_at
  in_progress    -> finished       when now >= end_at
  cancelled / finished are terminal and never move again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.models.base import ensure_utc

from app.models.academy import (
    TERMINAL_SESSION_STATUSES,
    AcademySessionStatus,
    CourseStatus,
)

# Reasons are part of the audit trail contract; the log line groups by them.
REASON_SIGNUP_OPEN_AT = "signup_open_at"
REASON_SIGNUP_CLOSE_AT = "signup_close_at"
REASON_CAPACITY_FULL = "capacity_and_waitlist_full"
REASON_START_AT = "start_at"
REASON_END_AT = "end_at"


class IllegalTransitionError(ValueError):
    """Raised when a caller asks for an edge that is not in the state machine."""


@dataclass(frozen=True)
class TransitionDecision:
    session_id: str
    from_status: AcademySessionStatus
    to_status: AcademySessionStatus
    reason: str
    due_at: datetime


FORWARD_EDGES: dict[AcademySessionStatus, AcademySessionStatus] = {
    AcademySessionStatus.SCHEDULED: AcademySessionStatus.SIGNUP_OPEN,
    AcademySessionStatus.SIGNUP_OPEN: AcademySessionStatus.SIGNUP_CLOSED,
    AcademySessionStatus.SIGNUP_CLOSED: AcademySessionStatus.IN_PROGRESS,
    AcademySessionStatus.IN_PROGRESS: AcademySessionStatus.FINISHED,
}


def is_terminal(status: AcademySessionStatus) -> bool:
    return status in TERMINAL_SESSION_STATUSES


def can_transition(
    from_status: AcademySessionStatus, to_status: AcademySessionStatus
) -> bool:
    """Only forward edges of the lifecycle are legal."""

    if is_terminal(from_status):
        return False
    return FORWARD_EDGES.get(from_status) is to_status


def assert_transition(
    from_status: AcademySessionStatus, to_status: AcademySessionStatus
) -> None:
    if not can_transition(from_status, to_status):
        raise IllegalTransitionError(
            "illegal session transition: %s -> %s"
            % (from_status.value, to_status.value)
        )


def signup_is_full(
    *,
    capacity: int,
    waitlist_capacity: int,
    enrolled_count: int,
    waitlist_count: int,
    close_when_waitlist_full: bool = True,
) -> bool:
    """Both the seats and the wait list must be exhausted to auto-close."""

    if enrolled_count < capacity:
        return False
    if not close_when_waitlist_full:
        return True
    return waitlist_count >= waitlist_capacity


def evaluate(
    session,
    *,
    course_status: CourseStatus,
    now: datetime,
    close_when_waitlist_full: bool = True,
) -> TransitionDecision | None:
    """Return the single transition due for this session at the instant now.

    At most one edge is taken per tick, so a five-minute tick can never skip a
    state even when a session is created already in the past.
    """

    status = session.status
    if is_terminal(status):
        return None

    if status is AcademySessionStatus.SCHEDULED:
        if course_status is not CourseStatus.PUBLISHED:
            return None
        if ensure_utc(now) >= ensure_utc(session.signup_open_at):
            return TransitionDecision(
                session.id,
                status,
                AcademySessionStatus.SIGNUP_OPEN,
                REASON_SIGNUP_OPEN_AT,
                session.signup_open_at,
            )
        return None

    if status is AcademySessionStatus.SIGNUP_OPEN:
        if ensure_utc(now) >= ensure_utc(session.signup_close_at):
            return TransitionDecision(
                session.id,
                status,
                AcademySessionStatus.SIGNUP_CLOSED,
                REASON_SIGNUP_CLOSE_AT,
                session.signup_close_at,
            )
        if signup_is_full(
            capacity=session.capacity,
            waitlist_capacity=session.waitlist_capacity,
            enrolled_count=session.enrolled_count,
            waitlist_count=session.waitlist_count,
            close_when_waitlist_full=close_when_waitlist_full,
        ):
            return TransitionDecision(
                session.id,
                status,
                AcademySessionStatus.SIGNUP_CLOSED,
                REASON_CAPACITY_FULL,
                now,
            )
        return None

    if status is AcademySessionStatus.SIGNUP_CLOSED:
        if ensure_utc(now) >= ensure_utc(session.start_at):
            return TransitionDecision(
                session.id,
                status,
                AcademySessionStatus.IN_PROGRESS,
                REASON_START_AT,
                session.start_at,
            )
        return None

    if status is AcademySessionStatus.IN_PROGRESS:
        if ensure_utc(now) >= ensure_utc(session.end_at):
            return TransitionDecision(
                session.id,
                status,
                AcademySessionStatus.FINISHED,
                REASON_END_AT,
                session.end_at,
            )
        return None

    return None
