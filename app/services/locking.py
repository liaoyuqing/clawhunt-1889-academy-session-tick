"""Distributed lock used to serialise the academy session tick.

Production uses Redis (SET NX PX plus compare-and-delete on release).  Tests
run either against fakeredis or against the in-process lock below, so the whole
test suite works with no Redis server and no network.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Protocol

logger = logging.getLogger(__name__)


class LockHandle(Protocol):
    @property
    def acquired(self) -> bool: ...

    def release(self) -> None: ...


class RedisLock:
    """SET key token NX EX ttl; release only if the token is still ours."""

    def __init__(self, client, key: str, timeout_seconds: int = 240) -> None:
        self._client = client
        self._key = key
        self._timeout = timeout_seconds
        self._token = uuid.uuid4().hex
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        try:
            ok = self._client.set(
                self._key, self._token, nx=True, ex=self._timeout
            )
        except Exception as exc:  # an unavailable cache must not wedge the worker
            logger.warning("redis lock unavailable, tick skipped: %s", exc)
            return False
        self._acquired = bool(ok)
        return self._acquired

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            # Compare-and-delete so a tick that overran its TTL cannot delete
            # the lock now owned by the next tick.  WATCH/MULTI is used instead
            # of a Lua script so the same code path works on fakeredis (which
            # has no scripting engine) and on a managed cache that disables EVAL.
            from redis.exceptions import WatchError

            with self._client.pipeline(transaction=True) as pipe:
                try:
                    pipe.watch(self._key)
                    if pipe.get(self._key) == self._token:
                        pipe.multi()
                        pipe.delete(self._key)
                        pipe.execute()
                    else:
                        pipe.unwatch()
                except WatchError:
                    logger.warning("redis unlock raced another owner; ttl will expire")
        except Exception as exc:
            logger.warning("redis unlock failed (ttl will expire): %s", exc)
        finally:
            self._acquired = False


class InProcessLock:
    """Single-process fallback with the same one-holder-at-a-time semantics.

    Only safe for one worker process; the README states this explicitly.
    """

    _registry: dict[str, "InProcessLock"] = {}
    _guard = threading.Lock()

    def __init__(self, key: str, timeout_seconds: int = 240) -> None:
        self._key = key
        self._timeout = timeout_seconds
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        with InProcessLock._guard:
            if self._key in InProcessLock._registry:
                return False
            InProcessLock._registry[self._key] = self
            self._acquired = True
            return True

    def release(self) -> None:
        with InProcessLock._guard:
            if InProcessLock._registry.get(self._key) is self:
                del InProcessLock._registry[self._key]
            self._acquired = False


class AlwaysAcquiredLock:
    """No-op lock: lets the DB-level guard be tested on its own (AC2 probe)."""

    @property
    def acquired(self) -> bool:
        return True

    def acquire(self) -> bool:
        return True

    def release(self) -> None:
        return None


def build_redis_lock(redis_url: str, key: str, timeout_seconds: int = 240) -> RedisLock:
    import redis  # imported lazily so the dependency stays optional for tests

    client = redis.Redis.from_url(redis_url, decode_responses=True)
    return RedisLock(client, key, timeout_seconds)
