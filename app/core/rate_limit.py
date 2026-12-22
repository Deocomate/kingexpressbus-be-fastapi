"""Simple in-memory sliding-window rate limiter (per-process)."""

from __future__ import annotations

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

    def check(self, key: str, limit: int, window_seconds: float = 60.0) -> None:
        """Raise 429 if ``key`` already used up its limit, without counting a hit."""
        cutoff = time.monotonic() - window_seconds
        if sum(t >= cutoff for t in self._hits.get(key, ())) >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Try again later.",
            )

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)


rate_limiter = RateLimiter()


def client_ip(request: Request) -> str:
    """Client IP for rate limiting.

    CLIENT_IP_HEADER (e.g. cf-connecting-ip) wins when configured: the edge
    overwrites it, so clients cannot spoof it through that edge. Otherwise
    only the X-Forwarded-For entries appended by our own proxy chain are
    trusted; the left side is client-controlled.
    """
    settings = get_settings()
    if settings.client_ip_header:
        edge_ip = request.headers.get(settings.client_ip_header, "").strip()
        if edge_ip:
            return edge_ip
    hops = settings.trusted_proxy_hops
    forwarded = request.headers.get("x-forwarded-for")
    if hops > 0 and forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-hops] if len(parts) >= hops else parts[0]
    if request.client:
        return request.client.host
    return "unknown"
