"""In-memory rate limits, per process. Nothing is written to disk; keys are held only for the window."""
from __future__ import annotations

import hashlib
from collections import deque
from datetime import datetime, timedelta
from threading import Lock

from thallo.contracts.clock import Clock

WINDOW = timedelta(minutes=1)


class RateLimiter:
    """Shared by every request of one process. Both the visitor and the client are capped, so new
    visitor keys cannot get past the client cap (which also bounds the memory used)."""

    def __init__(self, clock: Clock, *, per_visitor: int = 10, per_client: int = 120) -> None:
        self.clock, self.per_visitor, self.per_client = clock, per_visitor, per_client
        self._hits: dict[str, deque[tuple[datetime, str]]] = {}
        self._lock = Lock()

    def allow(self, tenant_id: str, visitor_key: str) -> bool:
        now = self.clock.now()
        key = hashlib.sha256(visitor_key.encode("utf-8", "surrogatepass")).hexdigest()
        with self._lock:
            hits = self._hits.setdefault(tenant_id, deque())
            while hits and hits[0][0] <= now - WINDOW:
                hits.popleft()
            if len(hits) >= self.per_client or sum(k == key for _, k in hits) >= self.per_visitor:
                return False
            hits.append((now, key))
            return True
