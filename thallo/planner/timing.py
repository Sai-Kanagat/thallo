# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Measured posting windows, shrunk toward the channel's own average.

Only completed D14 publication snapshots with both clicks and impressions contribute. A window is
weekday plus local hour. Its posterior mean uses a channel-level Beta prior with a fixed exposure
weight, so a tiny bucket stays near the channel average. Results are suggestions, never claims of
causal lift.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from thallo.contracts.enums import Channel, MetricDay
from thallo.contracts.models import MetricSnapshot, Publication, Variant

PRIOR_IMPRESSIONS = 100.0
MIN_PUBLICATIONS = 3


@dataclass(frozen=True)
class WindowEstimate:
    weekday: int  # Monday=0
    hour: int  # tenant local time
    publications: int
    impressions: int
    clicks: int
    posterior_ctr: float
    lower_95: float
    upper_95: float
    prior_ctr: float


@dataclass(frozen=True)
class TimingRecommendation:
    estimate: WindowEstimate | None
    reason: str


def _interval(successes: float, trials: float) -> tuple[float, float, float]:
    if trials <= 0:
        return 0.0, 0.0, 1.0
    mean = successes / trials
    variance = successes * (trials - successes) / (trials * trials * (trials + 1))
    radius = 1.96 * math.sqrt(max(0.0, variance))
    return mean, max(0.0, mean - radius), min(1.0, mean + radius)


def observations(tx: Any, channel: Channel, timezone: str) -> list[tuple[int, int, int, int]]:
    """Return (weekday, hour, impressions, clicks) rows from valid, completed snapshots."""
    zone = ZoneInfo(timezone)
    variants = {v.id: v for v in tx.list_all(Variant) if v.channel is channel}
    pubs = {p.id: p for p in tx.list_all(Publication)
            if p.variant_id in variants and p.sent_at is not None}
    out: list[tuple[int, int, int, int]] = []
    for snap in tx.list_all(MetricSnapshot):
        pub = pubs.get(snap.publication_id)
        if pub is None or snap.day is not MetricDay.D14:
            continue
        metrics = snap.metrics
        impressions, clicks = metrics.get("impressions"), metrics.get("clicks")
        if (impressions is None or clicks is None or not math.isfinite(impressions) or not math.isfinite(clicks)
                or impressions <= 0 or clicks < 0 or clicks > impressions
                or not impressions.is_integer() or not clicks.is_integer()):
            continue
        local = pub.sent_at.astimezone(zone)
        out.append((local.weekday(), local.hour, int(impressions), int(clicks)))
    return out


def recommend(tx: Any, channel: Channel, timezone: str, *,
              min_publications: int = MIN_PUBLICATIONS,
              prior_impressions: float = PRIOR_IMPRESSIONS) -> TimingRecommendation:
    """Choose the observed weekday/hour with the highest shrunk CTR estimate.

    No estimate is returned until at least two observed windows have the requested publication
    count. Ties resolve to the earlier weekday and hour for stable output.
    """
    if min_publications < 1 or prior_impressions <= 0:
        raise ValueError("minimum publications and prior exposure must be positive")
    rows = observations(tx, channel, timezone)
    if not rows:
        return TimingRecommendation(None, "No completed D14 snapshots with clicks and impressions.")
    total_i, total_c = sum(r[2] for r in rows), sum(r[3] for r in rows)
    prior = (total_c + 0.5) / (total_i + 1.0) if total_i else 0.5
    buckets: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for weekday, hour, impressions, clicks in rows:
        buckets.setdefault((weekday, hour), []).append((impressions, clicks))
    estimates = []
    alpha, beta = prior * prior_impressions, (1 - prior) * prior_impressions
    for (weekday, hour), bucket in buckets.items():
        if len(bucket) < min_publications:
            continue
        impressions = sum(r[0] for r in bucket)
        clicks = sum(r[1] for r in bucket)
        post_alpha, post_beta = alpha + clicks, beta + impressions - clicks
        mean, low, high = _interval(post_alpha, post_alpha + post_beta)
        estimates.append(WindowEstimate(weekday, hour, len(bucket), impressions, clicks,
                                        round(mean, 6), round(low, 6), round(high, 6), round(prior, 6)))
    if len(estimates) < 2:
        return TimingRecommendation(None,
            f"Only {len(estimates)} eligible posting window(s); at least two are needed for a comparison.")
    best = min(estimates, key=lambda e: (-e.posterior_ctr, e.weekday, e.hour))
    return TimingRecommendation(best, "Observed D14 click-through rates, shrunk toward the channel average.")


__all__ = ["MIN_PUBLICATIONS", "PRIOR_IMPRESSIONS", "TimingRecommendation", "WindowEstimate", "observations",
           "recommend"]
