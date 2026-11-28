"""Manual entry point: run one academy_session_tick and print the log line.

    python scripts/run_tick.py
    python scripts/run_tick.py --once --batch-size 500 --now 2026-06-01T09:00:00Z

Without --once the process stays up and ticks every five minutes, which is what
the placeholder APScheduler wrapper does when the shared task framework is not
yet available.  All connection values come from environment variables:

    ACADEMY_DATABASE_URL   postgresql+psycopg://<user>:<password>@<host>:5432/academy
    ACADEMY_REDIS_URL      redis://<host>:6379/0
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone

from app.config import Settings
from app.db import get_session_factory
from app.services.locking import InProcessLock, build_redis_lock
from app.tasks.academy_session_tick import run_tick


def _parse_now(raw: str | None):
    if not raw:
        return None
    value = raw.replace("Z", "+00:00")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="academy session tick")
    parser.add_argument("--once", action="store_true", help="run a single tick")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--now", type=str, default=None, help="ISO-8601 UTC instant")
    parser.add_argument(
        "--lock",
        choices=["redis", "memory"],
        default="redis",
        help="memory is only safe for a single process",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = Settings.from_env()
    batch_size = args.batch_size or settings.batch_size
    session_factory = get_session_factory(settings.database_url)
    now = _parse_now(args.now)

    def lock_factory():
        if args.lock == "memory":
            return InProcessLock(settings.lock_key, settings.lock_timeout_seconds)
        return build_redis_lock(
            settings.redis_url, settings.lock_key, settings.lock_timeout_seconds
        )

    if args.once:
        result = run_tick(
            session_factory, lock=lock_factory(), now=now, batch_size=batch_size
        )
        print(result.summary())
        return 0

    print("academy_session_tick loop started; Ctrl+C to stop")
    while True:
        result = run_tick(session_factory, lock=lock_factory(), batch_size=batch_size)
        print(result.summary())
        sys.stdout.flush()
        time.sleep(300)


if __name__ == "__main__":
    raise SystemExit(main())
