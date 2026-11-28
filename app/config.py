"""Configuration is read from environment variables only.

No credential, host or password is ever hard-coded here; every value has a
development-only default that is safe to run in an offline test environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return int(raw)


def _str(name: str, default: str) -> str:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the academy session tick worker."""

    # SQLAlchemy URL. Tests replace this with an in-memory SQLite engine.
    database_url: str
    # Cache/queue URL used for the distributed lock.
    redis_url: str
    # Lock key namespace, one lock per tick so overlapping ticks are serialised.
    lock_key: str
    # The requirement fixes the lock lifetime at 4 minutes while the tick is
    # scheduled every 5 minutes.
    lock_timeout_seconds: int
    # The requirement caps one run at 500 sessions; the remainder waits for the
    # next tick.
    batch_size: int
    # Grace window after end_at before un-signed learning records go absent.
    absence_grace_hours: int
    # Signup is considered full when both seats and the wait list are exhausted.
    enable_waitlist_overflow_close: bool

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=_str(
                "ACADEMY_DATABASE_URL",
                "postgresql+psycopg://<user>:<password>@<host>:5432/academy",
            ),
            redis_url=_str("ACADEMY_REDIS_URL", "redis://<host>:6379/0"),
            lock_key=_str("ACADEMY_TICK_LOCK_KEY", "academy:session_tick:lock"),
            lock_timeout_seconds=_int("ACADEMY_TICK_LOCK_TIMEOUT_SECONDS", 240),
            batch_size=_int("ACADEMY_TICK_BATCH_SIZE", 500),
            absence_grace_hours=_int("ACADEMY_TICK_ABSENCE_GRACE_HOURS", 2),
            enable_waitlist_overflow_close=_str(
                "ACADEMY_TICK_CLOSE_ON_WAITLIST_FULL", "true"
            ).lower()
            in {"1", "true", "yes"},
        )


settings = Settings.from_env()
