"""Phase 4 Pluggable Distributed Rate-Limit Backend Abstraction.

Default mode uses the existing process-local sliding-window limiter (`InMemoryBackend`).
When `REDIS_URL` is configured and a Redis client is installed in deployment, swap to a
shared atomic Redis backend without changing route call sites.
"""
from abc import ABC, abstractmethod
import logging
import os
from typing import Tuple

from app.core.rate_limit import rate_limiter

logger = logging.getLogger("lax360.rate_limit_backend")


class RateLimitBackend(ABC):
    name: str = "abstract"

    @abstractmethod
    def check(self, key: str, limit: int, window_seconds: int) -> Tuple[bool, int]:
        ...


class InMemoryRateLimitBackend(RateLimitBackend):
    """Single-process sliding-window backend (not shared across multiple workers/replicas)."""

    name = "in_memory"

    def check(self, key: str, limit: int, window_seconds: int) -> Tuple[bool, int]:
        return rate_limiter.check(key, limit=limit, window_seconds=window_seconds)


def get_rate_limit_backend() -> RateLimitBackend:
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        logger.info(
            "REDIS_URL is set, using pluggable fallback InMemoryRateLimitBackend until optional redis package is wired."
        )
    return InMemoryRateLimitBackend()
