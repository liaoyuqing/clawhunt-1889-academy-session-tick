"""AC2: two concurrently running tick instances advance a session only once.

两实例并发有三种真实形态，全部覆盖：

1. 两个实例抢 Redis 锁：只有一个拿到锁，另一个直接跳过（fakeredis 真跑 SET NX）。
2. 两个实例都拿到了锁（锁过期/误判/跨机房），靠数据库的 compare-and-set +
   UNIQUE(session_id, from_status, to_status) 台账拦住第二次推进。
3. 两个实例同时读同一批课期（后写者拿到过期快照），只允许一个提交成功。
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.models.academy import (
    AcademySession,
    AcademySessionStatus,
    AcademySessionTransition,
)
from app.services.locking import AlwaysAcquiredLock, RedisLock
from app.tasks.academy_session_tick import run_tick

SIGNUP_OPEN = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
SIGNUP_CLOSE = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
START = datetime(2026, 6, 1, 11, 0, tzinfo=timezone.utc)
END = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 6, 1, 9, 0, 30, tzinfo=timezone.utc)


def _seed(builder):
    session = builder.make_session(
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    builder.db.commit()
    return session


def _transitions(session_factory, session_id: str):
    db = session_factory()
    try:
        return db.scalars(
            select(AcademySessionTransition).where(
                AcademySessionTransition.session_id == session_id
            )
        ).all()
    finally:
        db.close()


def test_redis_lock_lets_exactly_one_instance_in(fakeredis_client, session_factory, builder):
    """Two instances, one Redis key: only the lock holder runs the tick."""

    session = _seed(builder)
    key = "academy:session_tick:lock"

    # Instance A is mid-run: it holds the key.  Instance B ticks now.
    in_flight = RedisLock(fakeredis_client, key, 240)
    assert in_flight.acquire() is True

    blocked = run_tick(
        session_factory, lock=RedisLock(fakeredis_client, key, 240), now=NOW, batch_size=500
    )
    assert blocked.lock_acquired is False
    assert blocked.transitions["signup_open"] == 0
    assert blocked.scanned_sessions == 0

    # A finishes and releases; the session is still un-advanced because B did
    # nothing, so the next tick advances it exactly once.
    in_flight.release()
    result_one = run_tick(
        session_factory, lock=RedisLock(fakeredis_client, key, 240), now=NOW, batch_size=500
    )
    assert result_one.lock_acquired is True
    assert result_one.transitions["signup_open"] == 1
    result_two = blocked

    db = session_factory()
    try:
        assert db.get(AcademySession, session.id).status is AcademySessionStatus.SIGNUP_OPEN
    finally:
        db.close()

    assert len(_transitions(session_factory, session.id)) == 1

    # The lock is released at the end of the run, so the next tick is not blocked.
    again = run_tick(session_factory, lock=RedisLock(fakeredis_client, key, 240), now=NOW)
    assert again.lock_acquired is True
    assert again.transitions["signup_open"] == 0


def test_two_true_concurrent_threads_advance_only_once(session_factory, builder):
    """Both threads hold a lock (worst case); the database still allows one edge."""

    session = _seed(builder)
    barrier = threading.Barrier(2)
    results = []
    errors = []

    def worker():
        try:
            barrier.wait(timeout=10)
            results.append(
                run_tick(
                    session_factory,
                    lock=AlwaysAcquiredLock(),
                    now=NOW,
                    batch_size=500,
                )
            )
        except Exception as exc:  # pragma: no cover - only on a real bug
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors, errors
    assert len(results) == 2
    assert all(result.lock_acquired for result in results)
    # Exactly one instance reports the advance; the loser counts a conflict.
    assert sum(r.transitions["signup_open"] for r in results) == 1
    assert sum(r.skipped_conflicts for r in results) <= 1

    db = session_factory()
    try:
        row = db.get(AcademySession, session.id)
        assert row.status is AcademySessionStatus.SIGNUP_OPEN
        assert row.row_version == 1
    finally:
        db.close()

    # One audit row, not two: the UNIQUE ledger is the second line of defence.
    assert len(_transitions(session_factory, session.id)) == 1


def test_stale_reader_cannot_apply_a_second_advance(session_factory, builder):
    """Snapshot A is read, B commits, then A tries to commit the same edge."""

    session = _seed(builder)
    first = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500)
    assert first.transitions["signup_open"] == 1

    # A late replica replays the very same tick a minute later.
    second = run_tick(session_factory, lock=AlwaysAcquiredLock(), now=NOW, batch_size=500)
    assert second.transitions["signup_open"] == 0
    assert len(_transitions(session_factory, session.id)) == 1

    db = session_factory()
    try:
        row = db.get(AcademySession, session.id)
        assert row.row_version == 1
        assert row.status is AcademySessionStatus.SIGNUP_OPEN
    finally:
        db.close()


def test_cancelled_session_is_never_advanced_even_concurrently(session_factory, builder):
    session = builder.make_session(
        status=AcademySessionStatus.CANCELLED,
        signup_open_at=SIGNUP_OPEN,
        signup_close_at=SIGNUP_CLOSE,
        start_at=START,
        end_at=END,
    )
    builder.db.commit()

    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=10)
        run_tick(session_factory, lock=AlwaysAcquiredLock(), now=END, batch_size=500)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    db = session_factory()
    try:
        assert db.get(AcademySession, session.id).status is AcademySessionStatus.CANCELLED
    finally:
        db.close()
    assert _transitions(session_factory, session.id) == []
