# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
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

    def __init__(self, clock: Clock, *, per_visitor: int = 10, per_client: int = 120,
                 handovers_per_visitor: int = 2, handovers_per_client: int = 20) -> None:
        self.clock, self.per_visitor, self.per_client = clock, per_visitor, per_client
        self.handovers_per_visitor, self.handovers_per_client = handovers_per_visitor, handovers_per_client
        self._hits: dict[tuple[str, str], deque[tuple[datetime, str]]] = {}
        self._lock = Lock()

    def allow(self, tenant_id: str, visitor_key: str) -> bool:
        return self._allow("reply", tenant_id, visitor_key, self.per_visitor, self.per_client)

    def allow_handover(self, tenant_id: str, visitor_key: str) -> bool:
        """Its own, lower budget, because a handover writes a row."""
        return self._allow("handover", tenant_id, visitor_key, self.handovers_per_visitor, self.handovers_per_client)

    def _allow(self, what: str, tenant_id: str, visitor_key: str, per_visitor: int, per_client: int) -> bool:
        now = self.clock.now()
        key = hashlib.sha256(visitor_key.encode("utf-8", "surrogatepass")).hexdigest()
        with self._lock:
            hits = self._hits.setdefault((what, tenant_id), deque())
            while hits and hits[0][0] <= now - WINDOW:
                hits.popleft()
            if len(hits) >= per_client or sum(k == key for _, k in hits) >= per_visitor:
                return False
            hits.append((now, key))
            return True
