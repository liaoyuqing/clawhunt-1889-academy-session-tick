"""Batch cap (500 per run) and the per-status counter log line."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.models.academy import AcademySession, AcademySessionStatus
from app.services.locking import AlwaysAcquiredLock
from app.tasks.academy_session_tick import run_tick

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
SIGNUP_OPEN = NOW - timedelta(minutes=30)
SIGNUP_CLOSE = NOW + timedelta(hours=1)
START = NOW + timedelta(hours=2)
END = NOW + timedelta(hours=3)


def _seed(builder, count: int):
    for _ in range(count):
        builder.make_session(
            signup_open_at=SIGNUP_OPEN,
            signup_close_at=SIGNUP_CLOSE,
            start_at=START,
            end_at=END,
        )
    builder.db.commit()


def test_one_run_never_processes_more_than_500_sessions(session_factory, builder):
    _seed(builder, 620)

    first = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500)
    assert first.scanned_sessions == 500
    assert first.transitions["signup_open"] == 500

    db = session_factory()
    try:
        advanced = db.scalar(
            select(func.count())
            .select_from(AcademySession)
            .where(AcademySession.status == AcademySessionStatus.SIGNUP_OPEN)
        )
        assert advanced == 500
    finally:
        db.close()

    # The remaining 120 wait for the next tick.
    second = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500)
    assert second.transitions["signup_open"] == 120

    db = session_factory()
    try:
        total = db.scalar(select(func.count()).select_from(AcademySession))
        assert total == 620
    finally:
        db.close()


def test_batch_size_cannot_exceed_500(session_factory):
    with __import__("pytest").raises(ValueError):
        run_tick(
            session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=501
        )


def test_each_run_logs_per_status_counts(session_factory, builder, caplog):
    _seed(builder, 3)
    with caplog.at_level(logging.INFO, logger="app.tasks.academy_session_tick"):
        result = run_tick(
            session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500
        )

    line = result.summary()
    assert "academy_session_tick tick_id=" in line
    assert "lock=acquired" in line
    assert "signup_open=3" in line
    assert "signup_closed=0" in line
    assert "in_progress=0" in line
    assert "finished=0" in line
    assert "skipped_conflict=0" in line
    assert any("academy_session_tick tick_id=" in record.message for record in caplog.records)


def test_busy_lock_logs_and_does_nothing(session_factory, builder, caplog):
    _seed(builder, 2)

    class BusyLock:
        acquired = False

        def acquire(self):
            return False

        def release(self):
            return None

    with caplog.at_level(logging.INFO, logger="app.tasks.academy_session_tick"):
        result = run_tick(session_factory, lock=BusyLock(), now=NOW, batch_size=500)

    assert result.lock_acquired is False
    assert result.transitions["signup_open"] == 0
    assert any("lock=busy" in record.message for record in caplog.records)

    db = session_factory()
    try:
        advanced = db.scalar(
            select(func.count())
            .select_from(AcademySession)
            .where(AcademySession.status == AcademySessionStatus.SIGNUP_OPEN)
        )
        assert advanced == 0
    finally:
        db.close()
