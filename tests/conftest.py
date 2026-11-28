"""Test harness: SQLite in memory, fakeredis lock, fictional fixtures only."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("ACADEMY_TIMEZONE", "UTC")

from app.db import Base  # noqa: E402
from app.models.academy import (  # noqa: E402
    AcademyCheckin,
    AcademyCheckinModule,
    AcademyCourse,
    AcademyEnrollment,
    AcademyEnrollmentStatus,
    AcademySession,
    AcademySessionStatus,
    CourseStatus,
)
from app.services.locking import InProcessLock  # noqa: E402

ORG_ID = "00000000-0000-4000-8000-000000000001"
SITE_ID = "00000000-0000-4000-8000-000000000002"


@pytest.fixture()
def engine(tmp_path):
    """One file-backed SQLite database per test.

    A file (rather than sqlite:///:memory:) is used because the concurrency
    test runs two real threads: an in-memory database gives each connection its
    own private schema, so the second thread would see no tables at all.  WAL
    plus a 30 second busy timeout reproduces the write serialisation that
    PostgreSQL gives us in production.
    """

    from sqlalchemy import event

    path = tmp_path / "academy_test.db"
    url = "sqlite+pysqlite:///" + path.as_posix()
    engine = create_engine(
        url,
        future=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture()
def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    yield session
    session.close()


@pytest.fixture()
def fakeredis_client():
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture()
def redis_lock(fakeredis_client):
    from app.services.locking import RedisLock

    return RedisLock(fakeredis_client, "academy:session_tick:lock", 240)


@pytest.fixture()
def memory_lock():
    """A lock whose acquire can be instrumented (used by the concurrency test)."""

    return InProcessLock("test:academy:session_tick:lock", 240)


class Builder:
    """Creates fictional academy rows with sensible defaults."""

    def __init__(self, db):
        self.db = db
        self._seq = 0
        self.course = self.make_course()

    def _id(self, prefix: str) -> str:
        self._seq += 1
        return "%s-%04d" % (prefix, self._seq)

    def make_course(self, *, status: CourseStatus = CourseStatus.PUBLISHED):
        self._seq += 1
        course = AcademyCourse(
            id="course-%04d" % self._seq,
            org_id=ORG_ID,
            site_id=SITE_ID,
            title="Fictional course %d" % self._seq,
            status=status,
            created_by="fixture",
        )
        self.db.add(course)
        self.db.flush()
        return course

    def make_session(
        self,
        *,
        status: AcademySessionStatus = AcademySessionStatus.SCHEDULED,
        signup_open_at: datetime,
        signup_close_at: datetime,
        start_at: datetime,
        end_at: datetime,
        capacity: int = 30,
        waitlist_capacity: int = 10,
        enrolled_count: int = 0,
        waitlist_count: int = 0,
        course: AcademyCourse | None = None,
    ) -> AcademySession:
        self._seq += 1
        session = AcademySession(
            id="session-%04d" % self._seq,
            org_id=ORG_ID,
            site_id=SITE_ID,
            course_id=(course or self.course).id,
            title="Fictional session %d" % self._seq,
            status=status,
            signup_open_at=signup_open_at,
            signup_close_at=signup_close_at,
            start_at=start_at,
            end_at=end_at,
            capacity=capacity,
            waitlist_capacity=waitlist_capacity,
            enrolled_count=enrolled_count,
            waitlist_count=waitlist_count,
            created_by="fixture",
        )
        self.db.add(session)
        self.db.flush()
        return session

    def make_module(self, session: AcademySession, *, active: bool = True):
        self._seq += 1
        module = AcademyCheckinModule(
            id="module-%04d" % self._seq,
            org_id=ORG_ID,
            site_id=SITE_ID,
            session_id=session.id,
            module_key="module-%d" % self._seq,
            title="Fictional module %d" % self._seq,
            is_active=active,
            created_by="fixture",
        )
        self.db.add(module)
        self.db.flush()
        return module

    def make_enrollment(
        self,
        session: AcademySession,
        *,
        status: AcademyEnrollmentStatus = AcademyEnrollmentStatus.ENROLLED,
    ):
        self._seq += 1
        enrollment = AcademyEnrollment(
            id="enrollment-%04d" % self._seq,
            org_id=ORG_ID,
            site_id=SITE_ID,
            session_id=session.id,
            member_ref="member-%04d" % self._seq,
            status=status,
            created_by="fixture",
        )
        self.db.add(enrollment)
        self.db.flush()
        return enrollment

    def check_in(self, session: AcademySession, enrollment, module, at: datetime):
        self._seq += 1
        row = AcademyCheckin(
            id="checkin-%04d" % self._seq,
            org_id=ORG_ID,
            site_id=SITE_ID,
            session_id=session.id,
            enrollment_id=enrollment.id,
            module_id=module.id,
            checked_in_at=at,
            method="qr",
            created_by="fixture",
        )
        self.db.add(row)
        self.db.flush()
        return row


@pytest.fixture()
def builder(db):
    return Builder(db)


class FixedClock:
    def __init__(self, moment: datetime):
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **kwargs) -> None:
        self.moment = self.moment + timedelta(**kwargs)


@pytest.fixture()
def clock():
    return FixedClock(datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc))
