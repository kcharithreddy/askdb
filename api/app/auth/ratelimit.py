"""Fixed-window rate limit per user (Redis when configured, in-process otherwise)."""

from __future__ import annotations

import threading
import time

from fastapi import Depends, HTTPException, status

from app.auth.security import current_user
from app.config import get_settings
from app.db.models import User


class RateLimiter:
    def __init__(self, redis_url: str = "", per_minute: int = 20):
        self.per_minute = per_minute
        self._redis = None
        if redis_url:
            import redis

            self._redis = redis.Redis.from_url(redis_url, socket_timeout=1)
        self._mem: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> tuple[bool, int]:
        """Count a request; return (allowed, seconds until the window resets)."""
        window = int(time.time() // 60)
        reset = 60 - int(time.time() % 60)
        if self._redis is not None:
            try:
                k = f"askdb:rl:{key}:{window}"
                n = self._redis.incr(k)
                if n == 1:
                    self._redis.expire(k, 61)
                return n <= self.per_minute, reset
            except Exception:  # noqa: BLE001 - fail open on a Redis outage, fall back to memory
                pass
        with self._lock:
            w, n = self._mem.get(key, (window, 0))
            n = n + 1 if w == window else 1
            self._mem[key] = (window, n)
        return n <= self.per_minute, reset


_limiter: RateLimiter | None = None


def get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        s = get_settings()
        _limiter = RateLimiter(s.redis_url, s.rate_limit_per_minute)
    return _limiter


def rate_limited_user(user: User = Depends(current_user)) -> User:
    ok, reset = get_limiter().hit(f"user:{user.id}")
    if not ok:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "rate limit exceeded",
                            headers={"Retry-After": str(reset)})
    return user
