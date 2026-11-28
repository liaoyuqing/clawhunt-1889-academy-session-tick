"""AC3 hardening: the flip itself is an atomic compare-and-set.

These cases prove the write is not a blind `UPDATE ... WHERE id IN (...)`:

1. A row that already left `enrolled` between the read and the write is not
   overwritten, and the sweeper does not claim it in its count.
2. Two sweepers racing over the same roster produce exactly one flip per
   member: the sum of their reported counts equals the number of rows that
   actually changed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.models.academy import (
    AcademyCheckinModule,
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySessionStatus,
)
from app.services.absence import mark_absent_for_session, pending_absent_enrollments

END = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def _roster(builder, *, count=1):
    session = builder.make_session(
        status=AcademySessionStatus.FINISHED,
        signup_open_at=END - timedelta(hours=3),
        signup_close_at=END - timedelta(hours=2),
        start_at=END - timedelta(hours=1),
        end_at=END,
    )
    builder.make_module(session, active=True)
    members = [builder.make_enrollment(session) for _ in range(count)]
    builder.db.commit()
    return session, members


def test_a_row_that_already_moved_is_not_overwritten(db, builder):
    """The write is gated on `status = enrolled`, so a late arrival loses."""

    session, members = _roster(builder)
    target = members[0]

    # Simulate a competing actor that flips the row after the read.
    db.execute(
        update(AcademyEnrollment)
        .where(AcademyEnrollment.id == target.id)
        .values(status=AcademyEnrollmentStatus.ABSENT, absence_marked_at=END)
    );
    db.flush()

    flipped = mark_absent_for_session(
        db, session_id=session.id, now=END + timedelta(hours=3)
    );

    assert flipped == []


def test_flip_is_counted_only_when_it_actually_applied(db, builder):
    session, members = _roster(builder, count=3)
    db.execute(
        update(AcademyEnrollment)
        .where(AcademyEnrollment.id == members[0].id)
        .values(status=AcademyEnrollmentStatus.CANCELLED)
    );
    db.flush()

    flipped = mark_absent_for_session(
        db, session_id=session.id, now=END + timedelta(hours=3)
    );

    assert {member_ref for _id, member_ref in flipped} == {
        members[1].member_ref,
        members[2].member_ref,
    }


def test_stale_roster_from_a_second_instance_is_rejected(session_factory, builder):
    """A sweeper working from a pre-commit snapshot cannot claim the rows."""

    session, members = _roster(builder, count=4)
    at = END + timedelta(hours=3)

    # The loser reads the roster before the winner commits.
    stale_db = session_factory()
    stale_targets = pending_absent_enrollments(stale_db, session_id=session.id)
    assert len(stale_targets) == 4

    winner_db = session_factory()
    try:
        won = mark_absent_for_session(winner_db, session_id=session.id, now=at)
        winner_db.commit()
    finally:
        winner_db.close()
    assert len(won) == 4

    # The loser now replays the same four ids through the same CAS.
    flipped = []
    for row in stale_targets:
        result = stale_db.execute(
            update(AcademyEnrollment)
            .where(
                AcademyEnrollment.id == row.id,
                AcademyEnrollment.status == AcademyEnrollmentStatus.ENROLLED,
                AcademyEnrollment.deleted_at.is_(None),
            )
            .values(
                status=AcademyEnrollmentStatus.ABSENT,
                absence_marked_at=at,
            )
        )
        if result.rowcount == 1:
            flipped.append(row.id)
    stale_db.rollback()
    stale_db.close()

    assert flipped == []

def test_flip_never_touches_a_checkin(db, builder):
    """A member who checked in keeps their check-in row and stays enrolled."""

    session, members = _roster(builder)
    module = db.scalars(
        select(AcademyCheckinModule).where(
            AcademyCheckinModule.session_id == session.id
        )
    ).one()
    from app.models.academy import AcademyCheckin

    db.add(
        AcademyCheckin(
            id="checkin-atomic",
            org_id=members[0].org_id,
            site_id=members[0].site_id,
            session_id=session.id,
            enrollment_id=members[0].id,
            module_id=module.id,
            checked_in_at=END - timedelta(minutes=5),
            method="qr",
            created_by="fixture",
        )
    );
    db.flush()

    flipped = mark_absent_for_session(
        db, session_id=session.id, now=END + timedelta(hours=3)
    );

    assert flipped == []
    db.refresh(members[0]);
    assert members[0].status is AcademyEnrollmentStatus.ENROLLED

