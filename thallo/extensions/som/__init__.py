# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Scheduled, manual-input share-of-model checks."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from thallo.contracts.clock import Clock, _require_aware
from thallo.store.db import TenantRepo


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


@dataclass(frozen=True)
class Tracker:
    """Changing the questions, names, source or schedule starts a new series."""

    source: str
    questions: tuple[str, ...]
    brand: str
    competitors: tuple[str, ...]
    starts_at: datetime
    interval: timedelta = timedelta(days=7)

    def __post_init__(self) -> None:
        object.__setattr__(self, "starts_at", _require_aware(self.starts_at))
        object.__setattr__(self, "questions", tuple(self.questions))
        object.__setattr__(self, "competitors", tuple(self.competitors))
        if self.interval <= timedelta(0) or not self.source.strip():
            raise ValueError("a positive interval and answer source are required")
        for values in (self.questions, self.names):
            normalized = tuple(map(_normalize, values))
            if not normalized or not all(normalized) or len(set(normalized)) != len(normalized):
                raise ValueError("questions and tracked names must be nonempty and distinct")
        if not self.competitors:
            raise ValueError("at least one competitor is required")

    @property
    def names(self) -> tuple[str, ...]:
        return (self.brand, *self.competitors)

    @property
    def key(self) -> str:
        data = (self.source, self.questions, self.names, self.starts_at.isoformat(),
                self.interval.days, self.interval.seconds, self.interval.microseconds)
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()

    def current_slot(self, clock: Clock) -> datetime | None:
        elapsed = _require_aware(clock.now()) - self.starts_at
        if elapsed < timedelta(0):
            return None
        return self.starts_at + (elapsed // self.interval) * self.interval


def score(tracker: Tracker, answers: Mapping[str, str]) -> list[dict[str, object]]:
    """One presence flag per tracked name per answer, using whole-name matching."""
    if answers.keys() != set(tracker.questions) or any(not answer.strip() for answer in answers.values()):
        raise ValueError("one nonblank answer is required for every fixed question")
    patterns = {name: re.compile(r"(?<!\w)" + re.escape(_normalize(name)) + r"(?!\w)") for name in tracker.names}
    results = []
    for question in tracker.questions:
        answer = _normalize(answers[question])
        results.append({
            "question": question,
            "brand_mentioned": bool(patterns[tracker.brand].search(answer)),
            "competitors": {name: bool(patterns[name].search(answer)) for name in tracker.competitors},
        })
    return results


def record_check(
    tx: TenantRepo, tracker: Tracker, scheduled_at: datetime, answers: Mapping[str, str]
) -> bool:
    """Save a complete current-slot check once. Returns False for early, stale or duplicate work."""
    scheduled_at = _require_aware(scheduled_at)
    if tracker.current_slot(tx.clock) != scheduled_at:
        return False
    results = score(tracker, answers)
    return tx.execute(
        "INSERT INTO som_check (tenant_id, tracker_key, scheduled_at, checked_at, source, brand, mentions)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (tenant_id, tracker_key, scheduled_at) DO NOTHING",
        (tx.tenant_id, tracker.key, scheduled_at, tx.now(), tracker.source, tracker.brand, Jsonb(results)),
    ).rowcount == 1
