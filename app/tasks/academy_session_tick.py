"""academy_session_tick: advance academy session state on a 5-minute cadence.

Contract (mirrors the work order sentence by sentence):

  * scheduled -> signup_open   when now >= signup_open_at and the course is published
  * signup_open -> signup_closed  at signup_close_at, or when seats AND wait list are full
  * signup_closed -> in_progress  at start_at
  * in_progress -> finished       at end_at
  * cancelled and finished are terminal, never advanced again
  * two hours after end_at, enrolled records with no active-module check-in go absent
  * Redis lock (4 minute TTL) serialises concurrent instances
  * at most 500 sessions per run, the rest wait for the next tick
  * every run logs a per-status transition count

Idempotent and re-entrant:

  1. The Redis lock stops two live instances from overlapping.
  2. Each transition writes one row into academy_session_transition, whose
     UNIQUE(session_id, from_status, to_status) turns a duplicated advance into
     an IntegrityError instead of a second transition.
  3. The session row carries row_version, updated with a compare-and-set
     WHERE status = <observed> AND row_version = <observed>, so a stale writer
     that lost the race affects zero rows and is counted as "skipped".
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.integrations.s3_mini import (
    EVENT_ENROLLMENT_ABSENT,
    EVENT_SESSION_STATUS_CHANGED,
    enqueue,
)
from app.models.academy import (
    AcademyCourse,
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySession,
    AcademySessionStatus,
    AcademySessionTransition,
    CourseStatus,
)
from app.models.base import ensure_utc, utcnow
from app.services import session_state_machine as sm
from app.services.absence import mark_absent_for_session, sessions_due_for_absence
from app.services.locking import LockHandle

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 500
MAX_BATCH_SIZE = 500
ABSENCE_GRACE_HOURS = 2
# Sessions are scanned a little past the present so a tick that starts a few
# seconds early still picks up a boundary that is about to pass.
LOOKAHEAD_MINUTES = 10


@dataclass
class TickResult:
    """Everything one run did; returned for tests and logged as one line."""

    tick_id: str
    started_at: datetime
    lock_acquired: bool
    scanned_sessions: int = 0
    batches: int = 0
    transitions: dict[str, int] = field(
        default_factory=lambda: {
            AcademySessionStatus.SIGNUP_OPEN.value: 0,
            AcademySessionStatus.SIGNUP_CLOSED.value: 0,
            AcademySessionStatus.IN_PROGRESS.value: 0,
            AcademySessionStatus.FINISHED.value: 0,
        }
    )
    transition_reasons: dict[str, int] = field(default_factory=dict)
    skipped_conflicts: int = 0
    sessions_finished_scanned: int = 0
    enrollments_marked_absent: int = 0
    batches_of: int = 0

    def summary(self) -> str:
        advanced = sum(self.transitions.values())
        reasons = ",".join(
            "%s=%d" % (key, self.transition_reasons[key])
            for key in sorted(self.transition_reasons)
        )
        return (
            "academy_session_tick tick_id=%s lock=%s scanned=%d batches=%d "
            "advanced=%d signup_open=%d signup_closed=%d in_progress=%d "
            "finished=%d skipped_conflict=%d absent=%d reasons[%s]"
            % (
                self.tick_id,
                "acquired" if self.lock_acquired else "busy",
                self.scanned_sessions,
                self.batches,
                advanced,
                self.transitions[AcademySessionStatus.SIGNUP_OPEN.value],
                self.transitions[AcademySessionStatus.SIGNUP_CLOSED.value],
                self.transitions[AcademySessionStatus.IN_PROGRESS.value],
                self.transitions[AcademySessionStatus.FINISHED.value],
                self.skipped_conflicts,
                self.enrollments_marked_absent,
                reasons,
            )
        )


def _count(result: TickResult, decision: sm.TransitionDecision) -> None:
    result.transitions[decision.to_status.value] += 1
    result.transition_reasons[decision.reason] = (
        result.transition_reasons.get(decision.reason, 0) + 1
    )


class _LostRace(Exception):
    """Internal: the compare-and-set matched zero rows."""


def _apply_transition(
    db: Session,
    session: AcademySession,
    decision: sm.TransitionDecision,
    *,
    now: datetime,
    tick_id: str,
) -> bool:
    """Compare-and-set one transition.  False means somebody else won the race."""

    sm.assert_transition(decision.from_status, decision.to_status)

    observed_version = session.row_version
    target = decision.to_status

    values = {
        "status": target,
        "status_changed_at": now,
        "row_version": observed_version + 1,
        "updated_at": now,
    }
    if target is AcademySessionStatus.FINISHED:
        values["finished_at"] = now

    try:
        # A savepoint keeps a lost race from discarding the transitions this
        # tick already committed to the surrounding transaction.
        with db.begin_nested():
            updated = (
                db.query(AcademySession)
                .filter(
                    AcademySession.id == session.id,
                    AcademySession.status == decision.from_status,
                    AcademySession.row_version == observed_version,
                )
                .update(values, synchronize_session=False)
            )
            if updated != 1:
                raise _LostRace()

            db.add(
                AcademySessionTransition(
                    org_id=session.org_id,
                    site_id=session.site_id,
                    session_id=session.id,
                    from_status=decision.from_status.value,
                    to_status=target.value,
                    reason=decision.reason,
                    occurred_at=now,
                    tick_id=tick_id,
                    created_by="academy_session_tick",
                )
            )
            db.add(
                enqueue(
                    org_id=session.org_id,
                    site_id=session.site_id,
                    session_id=session.id,
                    event=EVENT_SESSION_STATUS_CHANGED,
                    payload={
                        "session_id": session.id,
                        "from": decision.from_status.value,
                        "to": target.value,
                        "reason": decision.reason,
                        "at": now.isoformat(),
                    },
                    occurred_at=now,
                )
            )
            db.flush()
    except (_LostRace, IntegrityError):
        # The UNIQUE(session_id, from_status, to_status) ledger caught a
        # duplicate advance (for example a retry after a partial commit).
        db.expire(session)
        return False

    session.status = target
    session.row_version = observed_version + 1
    return True


def full_signup_clause(close_when_waitlist_full: bool):
    """SQL mirror of session_state_machine.signup_is_full."""

    seats_full = AcademySession.enrolled_count >= AcademySession.capacity
    if not close_when_waitlist_full:
        return seats_full
    return and_(
        seats_full,
        AcademySession.waitlist_count >= AcademySession.waitlist_capacity,
    )


def _candidate_sessions(
    db: Session, now: datetime, batch_size: int, close_when_waitlist_full: bool
):
    """Sessions with a boundary already due, oldest boundary first.

    The filter is expressed as "this session would actually advance now", not
    merely "belongs to an early cohort".  That matters for the 500 cap: a
    backlog of sessions already advanced by the previous tick must not fill the
    batch window and starve sessions that are still due.  The backlog test
    (620 sessions seeded at the same instant) is exactly this case.
    """

    horizon = now + timedelta(minutes=LOOKAHEAD_MINUTES)
    due = or_(
        and_(
            AcademySession.status == AcademySessionStatus.SCHEDULED,
            AcademyCourse.status == CourseStatus.PUBLISHED,
            AcademySession.signup_open_at <= horizon,
        ),
        and_(
            AcademySession.status == AcademySessionStatus.SIGNUP_OPEN,
            or_(
                AcademySession.signup_close_at <= now,
                full_signup_clause(close_when_waitlist_full),
            ),
        ),
        and_(
            AcademySession.status == AcademySessionStatus.SIGNUP_CLOSED,
            AcademySession.start_at <= now,
        ),
        and_(
            AcademySession.status == AcademySessionStatus.IN_PROGRESS,
            AcademySession.end_at <= now,
        ),
    )

    return db.execute(
        select(AcademySession, AcademyCourse.status)
        .join(AcademyCourse, AcademyCourse.id == AcademySession.course_id)
        .where(
            AcademySession.deleted_at.is_(None),
            AcademyCourse.deleted_at.is_(None),
            due,
        )
        .order_by(AcademySession.signup_open_at, AcademySession.id)
        .limit(batch_size)
    ).all()


def _mark_absent(db: Session, result: TickResult, now: datetime, batch_size: int) -> None:
    due = sessions_due_for_absence(db, now=now, grace_hours=ABSENCE_GRACE_HOURS)
    result.sessions_finished_scanned = len(due)
    budget = batch_size
    for row in due:
        if budget <= 0:
            break
        flipped = mark_absent_for_session(
            db, session_id=row.id, now=now, limit=budget
        )
        if not flipped:
            continue
        result.enrollments_marked_absent += len(flipped)
        budget -= len(flipped)
        for enrollment_id, member_ref in flipped:
            db.add(
                enqueue(
                    org_id=row.org_id,
                    site_id=row.site_id,
                    session_id=row.id,
                    event=EVENT_ENROLLMENT_ABSENT,
                    payload={
                        "session_id": row.id,
                        "enrollment_id": enrollment_id,
                        "member_ref": member_ref,
                        "at": now.isoformat(),
                    },
                    occurred_at=now,
                )
            )


def run_tick(
    session_factory: sessionmaker[Session],
    *,
    lock: LockHandle,
    now: datetime | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    close_when_waitlist_full: bool = True,
    clock: Callable[[], datetime] | None = None,
) -> TickResult:
    """One tick.  Safe to call again with the same clock: nothing is applied twice."""

    if batch_size > MAX_BATCH_SIZE:
        raise ValueError("batch_size may not exceed %d" % MAX_BATCH_SIZE)
    if batch_size < 1:
        raise ValueError("batch_size must be positive")

    current = ensure_utc((clock or (lambda: now or utcnow()))())

    result = TickResult(tick_id=uuid.uuid4().hex, started_at=current, lock_acquired=False)

    lock.acquire()
    if not lock.acquired:
        logger.info(result.summary() + " note=lock_busy")
        return result
    result.lock_acquired = True

    db = session_factory()
    try:
        _run_locked(db, result, current, batch_size, close_when_waitlist_full)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("academy_session_tick failed tick_id=%s", result.tick_id)
        raise
    finally:
        db.close()
        lock.release()

    logger.info(result.summary())
    return result


def _run_locked(
    db: Session,
    result: TickResult,
    now: datetime,
    batch_size: int,
    close_when_waitlist_full: bool,
) -> None:
    rows = _candidate_sessions(db, now, batch_size, close_when_waitlist_full)
    result.scanned_sessions = len(rows)
    result.batches = 1 if rows else 0
    result.batches_of = batch_size

    for session, course_status in rows:
        decision = sm.evaluate(
            session,
            course_status=CourseStatus(course_status),
            now=now,
            close_when_waitlist_full=close_when_waitlist_full,
        )
        if decision is None:
            continue
        applied = _apply_transition(
            db, session, decision, now=now, tick_id=result.tick_id
        )
        if applied:
            _count(result, decision)
        else:
            result.skipped_conflicts += 1

    db.flush()
    _mark_absent(db, result, now, batch_size)
    db.flush()


def build_scheduler(session_factory, *, lock_factory, cron: str = "*/5 * * * *"):
    """Register the tick on APScheduler when the shared scheduler exists.

    The platform task framework is delivered by another work order; this
    function is the placeholder the README documents.  It is import-guarded so
    the test suite never needs APScheduler installed.
    """

    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    scheduler = BackgroundScheduler(timezone="UTC")

    def job() -> None:
        run_tick(session_factory, lock=lock_factory())

    scheduler.add_job(
        job,
        CronTrigger.from_crontab(cron, timezone="UTC"),
        id="academy_session_tick",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=240,
    )
    return scheduler
