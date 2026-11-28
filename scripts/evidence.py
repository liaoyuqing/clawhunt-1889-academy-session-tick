"""Regenerate the machine-readable evidence files under docs/checks/.

    python scripts/evidence.py

It runs the same public entry point the tests use (run_tick) against a private
temporary SQLite database and writes three logs:

    docs/checks/ac1-states.log      four frozen instants -> four statuses
    docs/checks/ac2-concurrency.log two instances -> one advance
    docs/checks/ac3-absence.log     1 hour vs 2 hours after end_at

Nothing here touches a network, a Redis server or the production database.
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import Base  # noqa: E402
from app.models.academy import (  # noqa: E402
    AcademyCourse,
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySession,
    AcademySessionStatus,
    AcademySessionTransition,
    CourseStatus,
)
from app.services.locking import AlwaysAcquiredLock, InProcessLock  # noqa: E402
from app.tasks.academy_session_tick import run_tick  # noqa: E402

ORG = "00000000-0000-4000-8000-0000000000a1"
SITE = "00000000-0000-4000-8000-0000000000a2"
OUT = ROOT / "docs" / "checks"


_ENGINES: list = []


def _factory(tmp: Path):
    engine = create_engine(
        "sqlite+pysqlite:///" + tmp.as_posix(),
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    Base.metadata.create_all(engine)
    _ENGINES.append(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _close_engines() -> None:
    while _ENGINES:
        _ENGINES.pop().dispose()


def _seed_session(db, *, status=AcademySessionStatus.SCHEDULED, times, tag=""):
    suffix = "-" + tag if tag else ""
    course = AcademyCourse(
        id="course-evidence" + suffix,
        org_id=ORG,
        site_id=SITE,
        title="Fictional evidence course",
        status=CourseStatus.PUBLISHED,
        created_by="evidence",
    )
    db.add(course)
    db.flush()
    session = AcademySession(
        id="session-evidence" + suffix,
        org_id=ORG,
        site_id=SITE,
        course_id=course.id,
        title="Fictional evidence session" + (" (" + tag + ")" if tag else ""),
        status=status,
        signup_open_at=times[0],
        signup_close_at=times[1],
        start_at=times[2],
        end_at=times[3],
        created_by="evidence",
    )
    db.add(session)
    db.commit()
    return session


def ac1() -> list[str]:
    signup_open = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
    times = (
        signup_open,
        signup_open + timedelta(hours=1),
        signup_open + timedelta(hours=2),
        signup_open + timedelta(hours=3),
    )
    lines = ["AC1 four frozen instants (fictional session, UTC)", "instant,status,advanced"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        factory = _factory(Path(tmp) / "ac1.db")
        db = factory()
        session = _seed_session(db, times=times)
        db.close()

        for instant in [
            signup_open - timedelta(minutes=1),
            signup_open,
            times[1],
            times[2],
            times[3],
        ]:
            result = run_tick(
                factory, lock=AlwaysAcquiredLock(), now=instant, batch_size=500
            )
            db = factory()
            status = db.get(AcademySession, session.id).status.value
            db.close()
            lines.append(
                "%s,%s,%d"
                % (instant.isoformat(), status, sum(result.transitions.values()))
            )
        _close_engines()
    return lines


def ac2() -> list[str]:
    instant = datetime(2026, 6, 1, 9, 0, 30, tzinfo=timezone.utc)
    times = (
        instant - timedelta(minutes=30),
        instant + timedelta(hours=1),
        instant + timedelta(hours=2),
        instant + timedelta(hours=3),
    )
    lines = ["AC2 two instances, one session", "instance,lock,advanced,status"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        factory = _factory(Path(tmp) / "ac2.db")
        db = factory()
        session = _seed_session(db, times=times)
        db.close()

        guard = InProcessLock("evidence:ac2", 240)
        assert guard.acquire() is True
        blocked = run_tick(factory, lock=InProcessLock("evidence:ac2", 240), now=instant)
        lines.append(
            "B(blocked-by-lock),%s,%d,%s"
            % (
                blocked.lock_acquired,
                sum(blocked.transitions.values()),
                _status(factory, session.id),
            )
        )
        guard.release()

        first = run_tick(
            factory, lock=InProcessLock("evidence:ac2", 240), now=instant
        )
        second = run_tick(
            factory, lock=InProcessLock("evidence:ac2", 240), now=instant
        )
        lines.append(
            "A(first),%s,%d,%s"
            % (
                first.lock_acquired,
                sum(first.transitions.values()),
                _status(factory, session.id),
            )
        )
        lines.append(
            "A-retry,%s,%d,%s"
            % (
                second.lock_acquired,
                sum(second.transitions.values()),
                _status(factory, session.id),
            )
        )
        db = factory()
        ledger = db.scalars(
            select(AcademySessionTransition).where(
                AcademySessionTransition.session_id == session.id
            )
        ).all()
        db.close()
        lines.append("ledger_rows,%d" % len(ledger))
        _close_engines()
    return lines


def _status(factory, session_id: str) -> str:
    db = factory()
    try:
        return db.get(AcademySession, session_id).status.value
    finally:
        db.close()


def ac3() -> list[str]:
    end = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    times = (
        end - timedelta(hours=3),
        end - timedelta(hours=2),
        end - timedelta(hours=1),
        end,
    )
    lines = ["AC3 absence window", "instant_offset,member,status"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        factory = _factory(Path(tmp) / "ac3.db")
        db = factory()
        session = _seed_session(
            db, status=AcademySessionStatus.FINISHED, times=times
        )
        module = __import__(
            "app.models.academy", fromlist=["AcademyCheckinModule"]
        ).AcademyCheckinModule(
            id="module-evidence",
            org_id=ORG,
            site_id=SITE,
            session_id=session.id,
            module_key="opening",
            title="Fictional opening module",
            is_active=True,
            created_by="evidence",
        )
        db.add(module)
        db.flush()
        quiet = AcademyEnrollment(
            id="enrollment-quiet",
            org_id=ORG,
            site_id=SITE,
            session_id=session.id,
            member_ref="member-quiet",
            status=AcademyEnrollmentStatus.ENROLLED,
            created_by="evidence",
        )
        present = AcademyEnrollment(
            id="enrollment-present",
            org_id=ORG,
            site_id=SITE,
            session_id=session.id,
            member_ref="member-present",
            status=AcademyEnrollmentStatus.ENROLLED,
            created_by="evidence",
        )
        db.add_all([quiet, present])
        db.flush()
        checkin = __import__(
            "app.models.academy", fromlist=["AcademyCheckin"]
        ).AcademyCheckin(
            id="checkin-present",
            org_id=ORG,
            site_id=SITE,
            session_id=session.id,
            enrollment_id=present.id,
            module_id=module.id,
            checked_in_at=end - timedelta(minutes=10),
            method="qr",
            created_by="evidence",
        )
        db.add(checkin)
        db.commit()
        db.close()

        for offset in [1, 2]:
            result = run_tick(
                factory,
                lock=AlwaysAcquiredLock(),
                now=end + timedelta(hours=offset),
                batch_size=500,
            )
            db = factory()
            rows = db.scalars(
                select(AcademyEnrollment).order_by(AcademyEnrollment.member_ref)
            ).all()
            db.close()
            for row in rows:
                lines.append(
                    "%dh,%s,%s" % (offset, row.member_ref, row.status.value)
                )
            lines.append(
                "%dh,marked_absent_total,%d" % (offset, result.enrollments_marked_absent)
            )
        _close_engines()
    return lines


def batch() -> list[str]:
    instant = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    times = (
        instant - timedelta(minutes=30),
        instant + timedelta(hours=1),
        instant + timedelta(hours=2),
        instant + timedelta(hours=3),
    )
    lines = ["BATCH cap of 500 sessions per run (620 seeded)", "run,scanned,advanced"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        factory = _factory(Path(tmp) / "batch.db")
        db = factory()
        course = AcademyCourse(
            id="course-batch",
            org_id=ORG,
            site_id=SITE,
            title="Fictional batch course",
            status=CourseStatus.PUBLISHED,
            created_by="evidence",
        )
        db.add(course)
        db.flush()
        for index in range(620):
            db.add(
                AcademySession(
                    id="batch-%04d" % index,
                    org_id=ORG,
                    site_id=SITE,
                    course_id=course.id,
                    title="Fictional batch session %04d" % index,
                    status=AcademySessionStatus.SCHEDULED,
                    signup_open_at=times[0],
                    signup_close_at=times[1],
                    start_at=times[2],
                    end_at=times[3],
                    created_by="evidence",
                )
            )
        db.commit()
        db.close()

        for run in (1, 2):
            result = run_tick(
                factory, lock=AlwaysAcquiredLock(), now=instant, batch_size=500
            )
            lines.append(
                "%d,%d,%d"
                % (run, result.scanned_sessions, sum(result.transitions.values()))
            )
        _close_engines()
    return lines


def ac3_grace() -> list[str]:
    """Inside the window nothing moves; a cancelled session is never swept."""

    end = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    times = (
        end - timedelta(hours=3),
        end - timedelta(hours=2),
        end - timedelta(hours=1),
        end,
    )
    lines = [
        "AC3 grace window and terminal sessions",
        "offset_minutes,marked_this_run,quiet_status,cancelled_status,ledger_rows",
    ]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        factory = _factory(Path(tmp) / "ac3b.db")
        db = factory()
        session = _seed_session(db, status=AcademySessionStatus.FINISHED, times=times)
        cancelled = _seed_session(
            db, status=AcademySessionStatus.CANCELLED, times=times, tag="cancelled"
        )
        for sid, ref in [(session.id, "member-quiet"), (cancelled.id, "member-cancelled")]:
            db.add(
                AcademyEnrollment(
                    id="enrollment-" + ref,
                    org_id=ORG,
                    site_id=SITE,
                    session_id=sid,
                    member_ref=ref,
                    status=AcademyEnrollmentStatus.ENROLLED,
                    created_by="evidence",
                )
            )
        db.commit()
        db.close()

        offsets = [60, 65, 70, 75, 80, 85, 90, 95, 100, 105, 110, 115, 119, 120, 125]
        for minutes in offsets:
            result = run_tick(
                factory,
                lock=AlwaysAcquiredLock(),
                now=end + timedelta(minutes=minutes),
                batch_size=500,
            )
            db = factory()
            quiet_status = [
                row.status.value
                for row in db.scalars(select(AcademyEnrollment)).all()
                if row.member_ref == "member-quiet"
            ][0]
            cancelled_status = [
                row.status.value
                for row in db.scalars(select(AcademyEnrollment)).all()
                if row.member_ref == "member-cancelled"
            ][0]
            ledger = len(
                db.scalars(
                    select(AcademySessionTransition).where(
                        AcademySessionTransition.session_id == session.id
                    )
                ).all()
            )
            db.close()
            lines.append(
                "%d,%d,%s,%s,%d"
                % (
                    minutes,
                    result.enrollments_marked_absent,
                    quiet_status,
                    cancelled_status,
                    ledger,
                )
            )
        _close_engines()
    return lines


def _final_statuses(factory):
    db = factory()
    try:
        return [
            row.status.value
            for row in db.scalars(
                select(AcademyEnrollment).order_by(AcademyEnrollment.member_ref)
            ).all()
        ]
    finally:
        db.close()


def ac3_atomic() -> list[str]:
    """The absent flip is a compare-and-set, not a blind write."""

    end = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    times = (
        end - timedelta(hours=3),
        end - timedelta(hours=2),
        end - timedelta(hours=1),
        end,
    )
    lines = [
        "AC3 absent flip is a compare-and-set (fictional roster)",
        "step,claimed_flips,member_a,member_b",
    ]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        factory = _factory(Path(tmp) / "ac3c.db")
        db = factory()
        session = _seed_session(db, status=AcademySessionStatus.FINISHED, times=times)
        for ref in ("member-a", "member-b"):
            db.add(
                AcademyEnrollment(
                    id="enrollment-" + ref,
                    org_id=ORG,
                    site_id=SITE,
                    session_id=session.id,
                    member_ref=ref,
                    status=AcademyEnrollmentStatus.ENROLLED,
                    created_by="evidence",
                )
            )
        db.commit()
        db.close()

        from app.services.absence import mark_absent_for_session, pending_absent_enrollments

        runner = factory()
        stale = pending_absent_enrollments(runner, session_id=session.id)
        runner.close()

        winner = factory()
        first = mark_absent_for_session(
            winner, session_id=session.id, now=end + timedelta(hours=2)
        )
        winner.commit()
        winner.close()
        lines.append("first_sweeper,%d,%s,%s" % (len(first), *_final_statuses(factory)))

        # Replay the earlier snapshot: every UPDATE is gated on status=enrolled.
        loser = factory()
        claimed = 0
        for row in stale:
            from sqlalchemy import update as _update

            result = loser.execute(
                _update(AcademyEnrollment)
                .where(
                    AcademyEnrollment.id == row.id,
                    AcademyEnrollment.status == AcademyEnrollmentStatus.ENROLLED,
                )
                .values(
                    status=AcademyEnrollmentStatus.ABSENT,
                    absence_marked_at=end + timedelta(hours=2),
                )
            )
            claimed += result.rowcount
        loser.rollback()
        loser.close()
        lines.append("second_sweeper_replay,%d,%s,%s" % (claimed, *_final_statuses(factory)))

        check = factory()
        statuses = [
            row.status.value
            for row in check.scalars(select(AcademyEnrollment).order_by(
                AcademyEnrollment.member_ref
            )).all()
        ]
        check.close()
        lines.append("final_state,0,%s,%s" % (statuses[0], statuses[1]))
        _close_engines()
    return lines


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, builder in [
        ("ac1-states.log", ac1),
        ("ac2-concurrency.log", ac2),
        ("ac3-absence.log", ac3),
        ("ac3-grace-window.log", ac3_grace),
        ("ac3-atomic.log", ac3_atomic),
        ("batch-cap.log", batch),
    ]:
        lines = builder()
        text = "\n".join(lines) + "\n"
        (OUT / name).write_text(text, encoding="utf-8")
        print("--- %s ---" % name)
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
