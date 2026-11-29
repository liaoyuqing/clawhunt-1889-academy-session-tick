"""Shared test/evidence database helper.

Every schema is built with the project's own Alembic migration chain (never
Base.metadata.create_all), so the constraints the production migration creates
-- including the idempotency ledger UNIQUE(session_id, from_status, to_status)
-- are the ones the tests exercise.

When ACADEMY_TEST_DATABASE_URL points at a PostgreSQL 16 server, each call
creates its own throwaway database on that server, runs "alembic upgrade head"
into it, and drops it afterwards (so every single test / evidence scenario runs
against a schema freshly built by the migration).  With the variable unset the
same code uses a temporary file-backed SQLite database so the suite still runs
offline, again building the schema with "alembic upgrade head" (Alembic's
offline SQLite DDL).
"""

from __future__ import annotations

import os
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]


def control_url():
    """The PostgreSQL control URL used to mint throwaway databases, or None."""

    raw = os.getenv("ACADEMY_TEST_DATABASE_URL")
    if not raw:
        return None
    if not raw.startswith("postgresql"):
        raise RuntimeError("ACADEMY_TEST_DATABASE_URL must be a PostgreSQL URL")
    return raw


def backend_name() -> str:
    return "PostgreSQL 16" if control_url() else "SQLite (offline fallback)"


def _alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def run_migrations(url: str) -> None:
    """Run the real migration chain head against the given database URL."""

    cfg = _alembic_config()
    previous = os.environ.get("ACADEMY_DATABASE_URL")
    os.environ["ACADEMY_DATABASE_URL"] = url
    try:
        command.upgrade(cfg, "head")
    finally:
        if previous is None:
            os.environ.pop("ACADEMY_DATABASE_URL", None)
        else:
            os.environ["ACADEMY_DATABASE_URL"] = previous


def downgrade_one(url: str) -> None:
    """Run a one-step downgrade against the given database URL."""

    cfg = _alembic_config()
    previous = os.environ.get("ACADEMY_DATABASE_URL")
    os.environ["ACADEMY_DATABASE_URL"] = url
    try:
        command.downgrade(cfg, "-1")
    finally:
        if previous is None:
            os.environ.pop("ACADEMY_DATABASE_URL", None)
        else:
            os.environ["ACADEMY_DATABASE_URL"] = previous


def _psycopg_dsn(url: str, database: str) -> dict:
    u = make_url(url)
    return dict(
        host=u.host,
        port=u.port,
        user=u.username,
        password=u.password,
        dbname=database,
        connect_timeout=15,
    )


def _create_pg_database(control: str) -> tuple[str, str]:
    import psycopg

    u = make_url(control)
    name = "academy_it_" + uuid.uuid4().hex[:10]
    with psycopg.connect(**_psycopg_dsn(control, u.database), autocommit=True) as conn:
        conn.execute('CREATE DATABASE "' + name + '"')
    # render_as_string(hide_password=False) keeps the password in the URL that
    # is handed to child processes such as the alembic CLI.
    return name, u.set(database=name).render_as_string(hide_password=False)


def _drop_pg_database(control: str, name: str) -> None:
    import psycopg

    u = make_url(control)
    with psycopg.connect(**_psycopg_dsn(control, u.database), autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        conn.execute('DROP DATABASE IF EXISTS "' + name + '"')


def reset_pg_shared() -> None:
    """No-op kept for the session-scoped teardown hook in conftest.

    Throwaway databases are dropped per fixture, so there is no shared schema
    to clean up at session end; the hook remains so a future optimisation can
    reuse a schema without touching conftest.
    """


def _sqlite_temp(tag: str):
    tmp = tempfile.mkdtemp(prefix="academy-" + tag + "-")
    url = "sqlite+pysqlite:///" + (Path(tmp) / (tag + ".db")).as_posix()
    engine = create_engine(
        url, future=True, connect_args={"check_same_thread": False, "timeout": 30}
    )

    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    run_migrations(url)
    return tmp, engine


@contextmanager
def temp_database(tag: str = "test", *, isolated: bool = False):
    """Yield (url, engine) with the schema built by the real migrations.

    Each call owns a throwaway database (PostgreSQL) or a temporary SQLite file
    and drops it on exit, so the migration runs fresh every time.  isolated is
    accepted for callers that need to downgrade (the DB is disposable either
    way) and is kept for readability of intent.
    """

    if control_url() is not None:
        name, url = _create_pg_database(control_url())
        engine = create_engine(url, future=True)
        try:
            run_migrations(url)
            yield url, engine
        finally:
            engine.dispose()
            _drop_pg_database(control_url(), name)
        return

    tmp, engine = _sqlite_temp(tag)
    try:
        yield "sqlite:///" + (Path(tmp) / (tag + ".db")).as_posix(), engine
    finally:
        engine.dispose()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
