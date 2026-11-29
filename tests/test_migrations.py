"""Migration-level checks: the schema is built (and torn down) by Alembic.

These cases prove the constraints production relies on actually come from the
project's migration chain rather than from a test-only create_all:

* the seven business tables plus alembic_version exist after "upgrade head";
* the idempotency ledger enforces UNIQUE(session_id, from_status, to_status)
  at the database level, so a duplicated advance is rejected by the engine;
* a one-step "downgrade -1" drops every business table again.

They run unchanged on PostgreSQL 16 and on the offline SQLite fallback.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from testdb import downgrade_one, temp_database

BUSINESS_TABLES = {
    "academy_course",
    "academy_session",
    "academy_enrollment",
    "academy_checkin_module",
    "academy_checkin",
    "academy_session_transition",
    "academy_notification_outbox",
}


def test_upgrade_head_creates_every_business_table():
    with temp_database("mig-up") as (_url, engine):
        names = set(inspect(engine).get_table_names())
        assert BUSINESS_TABLES <= names
        assert "alembic_version" in names

        with engine.connect() as conn:
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert version == "0001_academy"


def test_ledger_unique_constraint_is_enforced_by_the_database():
    """Two identical (session, from, to) rows must be rejected by the schema."""

    with temp_database("mig-unique") as (_url, engine):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO academy_course "
                    "(id, org_id, site_id, title, status, created_at, updated_at) "
                    "VALUES ('c1','o1','s1','Fictional course','published',"
                    "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO academy_session "
                    "(id, org_id, site_id, course_id, title, status, signup_open_at, "
                    "signup_close_at, start_at, end_at, capacity, waitlist_capacity, "
                    "enrolled_count, waitlist_count, row_version, created_at, updated_at) "
                    "VALUES ('s1','o1','s1','c1','Fictional session','scheduled',"
                    "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,"
                    "10,5,0,0,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            values = (
                "INSERT INTO academy_session_transition "
                "(id, org_id, site_id, session_id, from_status, to_status, reason, "
                "occurred_at, tick_id, created_at, updated_at) "
                "VALUES (:id,'o1','s1','s1','scheduled','signup_open','signup_open_at',"
                "CURRENT_TIMESTAMP,'t1',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
            )
            conn.execute(text(values), {"id": "tr1"})
            with pytest.raises(IntegrityError):
                conn.execute(text(values), {"id": "tr2"})


def test_downgrade_one_drops_the_business_tables():
    with temp_database("mig-down", isolated=True) as (url, engine):
        assert BUSINESS_TABLES <= set(inspect(engine).get_table_names())
        engine.dispose()
        downgrade_one(url)
        from sqlalchemy import create_engine

        fresh = create_engine(url, future=True)
        try:
            names = set(inspect(fresh).get_table_names())
        finally:
            fresh.dispose()
        assert not (BUSINESS_TABLES & names)
