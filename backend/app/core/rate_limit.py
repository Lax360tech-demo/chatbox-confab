"""Process-local sliding-window rate limiter for API hardening (Batch 2D).

LIMITATION: This limiter keeps state in process memory and does not coordinate across
multiple worker processes or container replicas. If Confab is scaled beyond a single
worker/instance, replace the backing store with Redis (or another shared atomic store).
"""
from collections import deque
import logging
import re
import threading
import time
from typing import Callable, Deque, Dict, Optional, Tuple

from fastapi import HTTPException, Request, status

from app.core.config import settings

logger = logging.getLogger("lax360.rate_limit")

_MAX_KEYS_DEFAULT = 10_000


def normalize_rate_limit_identifier(raw_identifier: Optional[str]) -> str:
    """Normalize a phone number, username, or account identifier for rate-limit bucketing."""
    if raw_identifier is None or not isinstance(raw_identifier, str):
        return "id:unknown"
    cleaned = raw_identifier.strip().lower()
    if not cleaned:
        return "id:unknown"
    # Treat values containing no letters and >=7 digits as phone numbers regardless of formatting.
    if not re.search(r"[a-z]", cleaned):
        digits = re.sub(r"[^\d]", "", cleaned)
        if len(digits) >= 7:
            return f"phone:+{digits}"
    return f"id:{cleaned[:128]}"


def get_client_ip(request: Optional[Request]) -> str:
    """Extract client IP without trusting spoofable proxy headers by default.

    Only reads X-Forwarded-For when settings.TRUSTED_PROXY_HEADERS is explicitly True.
    """
    if request is None:
        return "unknown"
    try:
        if getattr(settings, "TRUSTED_PROXY_HEADERS", False):
            xff = request.headers.get("x-forwarded-for", "")
            if xff:
                first_ip = xff.split(",")[0].strip()
                if first_ip:
                    return first_ip[:64]
        client = getattr(request, "client", None)
        host = getattr(client, "host", None)
        if host:
            return str(host).strip()[:64]
    except Exception as exc:
        logger.warning("Failed to extract client IP for rate limiting: %s", exc)
    return "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe, bounded in-memory sliding-window rate limiter."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = _MAX_KEYS_DEFAULT,
        fail_closed: bool = False,
    ) -> None:
        self._clock = clock
        self._max_keys = max(1, int(max_keys))
        self._fail_closed = bool(fail_closed)
        self._lock = threading.Lock()
        self._buckets: Dict[str, Tuple[Deque[float], int]] = {}

    def _evict_if_needed(self, now: float) -> None:
        """Prune expired timestamps using each bucket's own window when at max_keys."""
        if len(self._buckets) < self._max_keys:
            return
        expired_keys = []
        for k, (dq, bucket_window) in self._buckets.items():
            cutoff = now - bucket_window
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                expired_keys.append(k)
        for k in expired_keys:
            self._buckets.pop(k, None)
        # If still at capacity (e.g., active IP spray), drop oldest bucket key.
        while len(self._buckets) >= self._max_keys:
            oldest_key = next(iter(self._buckets))
            self._buckets.pop(oldest_key, None)

    def check(self, key: str, limit: int, window_seconds: int) -> Tuple[bool, int]:
        """Record an attempt for `key` and return (allowed, retry_after_seconds)."""
        if limit <= 0 or window_seconds <= 0:
            return True, 0
        try:
            now = float(self._clock())
            cutoff = now - window_seconds
            with self._lock:
                entry = self._buckets.get(key)
                if entry is None:
                    self._evict_if_needed(now)
                    dq: Deque[float] = deque()
                    self._buckets[key] = (dq, window_seconds)
                else:
                    dq, prev_window = entry
                    if prev_window != window_seconds:
                        self._buckets[key] = (dq, window_seconds)
                    while dq and dq[0] <= cutoff:
                        dq.popleft()

                if len(dq) >= limit:
                    retry_after = max(1, int((dq[0] + window_seconds) - now) + 1)
                    return False, retry_after

                dq.append(now)
                return True, 0
        except Exception as exc:
            logger.error("Rate limiter error for key scope=%s: %s", key.split(":", 1)[0], exc)
            if self._fail_closed:
                return False, max(1, window_seconds)
            return True, 0

    def reset(self) -> None:
        """Clear all in-memory buckets (primarily for deterministic testing)."""
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()


def enforce_rate_limit(scope: str, key: str, limit: int, window_seconds: int) -> None:
    """Enforce a rate-limit rule and raise HTTP 429 with Retry-After when exceeded."""
    bucket_key = f"{scope}:{key}"
    allowed, retry_after = rate_limiter.check(bucket_key, limit=limit, window_seconds=window_seconds)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def enforce_ip_and_identifier_limit(
    *,
    scope: str,
    request: Optional[Request],
    identifier: Optional[str],
    ip_limit: int,
    identifier_limit: int,
    window_seconds: int,
) -> None:
    """Apply both IP-scoped and normalized-identifier-scoped rate limits."""
    ip = get_client_ip(request)
    if ip != "unknown":
        enforce_rate_limit(f"{scope}:ip", ip, limit=ip_limit, window_seconds=window_seconds)
    if identifier is not None:
        norm_id = normalize_rate_limit_identifier(identifier)
        enforce_rate_limit(f"{scope}:id", norm_id, limit=identifier_limit, window_seconds=window_seconds)
