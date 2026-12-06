"""Simple in-memory sliding-window rate limiter (per-process)."""

from __future__ import annotations

import hmac
import time
from collections import deque

from fastapi import HTTPException, Request, status

from app.core.config import get_settings

# Bound memory under floods of unique keys; stale keys are swept first.
MAX_KEYS = 50_000
SWEEP_INTERVAL_SECONDS = 60.0
MAX_WINDOW_SECONDS = 3600.0


class RateLimiter:
    def __init__(self, max_keys: int = MAX_KEYS) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._max_keys = max_keys
        self._last_sweep = time.monotonic()

    def _sweep(self, now: float) -> None:
        cutoff = now - MAX_WINDOW_SECONDS
        stale = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
        for key in stale:
            del self._hits[key]
        self._last_sweep = now

    def hit(self, key: str, limit: int, window_seconds: float = 60.0) -> None:
        now = time.monotonic()
        if now - self._last_sweep > SWEEP_INTERVAL_SECONDS:
            self._sweep(now)

        q = self._hits.get(key)
        if q is None:
            if len(self._hits) >= self._max_keys:
                self._sweep(now)
                if len(self._hits) >= self._max_keys:
                    # Still full: drop the oldest-inserted key (dicts keep order).
                    self._hits.pop(next(iter(self._hits)))
            q = self._hits[key] = deque()

        cutoff = now - window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Try again later.",
            )
        q.append(now)

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)


rate_limiter = RateLimiter()


def _trusted_internal_client(request: Request) -> str | None:
    """End-user IP forwarded by our own Next.js server (shared-secret header)."""
    secret = get_settings().internal_api_token
    if not secret:
        return None
    supplied = request.headers.get("x-internal-token")
    if not supplied or not hmac.compare_digest(supplied, secret):
        return None
    forwarded_ip = (request.headers.get("x-client-ip") or "").strip()
    return forwarded_ip or "internal"


def client_ip(request: Request) -> str:
    """Client IP for rate limiting.

    The left side of X-Forwarded-For is client-controlled, so only the entry
    appended by our own proxy chain is trusted. Cloudflare appends the real
    client IP and Traefik then appends the Cloudflare edge IP, so with
    TRUSTED_PROXY_HOPS=2 the client is the second value from the right.
    """
    internal = _trusted_internal_client(request)
    if internal:
        return internal

    hops = get_settings().trusted_proxy_hops
    forwarded = request.headers.get("x-forwarded-for")
    if hops > 0 and forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-hops] if len(parts) >= hops else parts[0]
    if request.client:
        return request.client.host
    return "unknown"
