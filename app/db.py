"""Engine/session plumbing shared by the worker, the API stub and tests."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """Declarative base for every table in this service."""


_engines: dict[str, Engine] = {}
_session_factories: dict[str, sessionmaker[Session]] = {}


def get_engine(url: str) -> Engine:
    """Return a cached engine so tests can reuse one in-memory SQLite database."""

    engine = _engines.get(url)
    if engine is None:
        connect_args = {}
        if url.startswith("sqlite"):
            # A single shared in-memory database per engine instance.
            connect_args = {"check_same_thread": False}
        engine = create_engine(url, future=True, connect_args=connect_args)
        _engines[url] = engine
        _session_factories[url] = sessionmaker(
            bind=engine, expire_on_commit=False, class_=Session
        )
    return engine


def get_session_factory(url: str) -> sessionmaker[Session]:
    get_engine(url)
    return _session_factories[url]


@contextmanager
def session_scope(url: str) -> Iterator[Session]:
    factory = get_session_factory(url)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def short_session(url: str) -> Iterator[Session]:
    """A read-mostly session: commits are explicit, close is guaranteed."""

    factory = get_session_factory(url)
    session = factory()
    try:
        yield session
    finally:
        session.close()
