# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Lift with an interval. Deterministic: a percentile bootstrap over units, seeded, standard library only."""
from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

RESAMPLES = 2000
LEVEL = 0.95


@dataclass(frozen=True)
class Lift:
    """There is no way to build a lift without its interval."""

    absolute: float  # extra outcomes per exposed unit versus a held-out unit
    low: float
    high: float
    relative: float | None  # absolute / holdout mean; None when the holdout mean is zero
    relative_low: float | None
    relative_high: float | None
    exposed_units: int
    holdout_units: int
    level: float
    seed: int

    def __post_init__(self) -> None:
        if not self.low <= self.high:
            raise ValueError("an interval needs low <= high")
        rel = (self.relative, self.relative_low, self.relative_high)
        if any(v is None for v in rel) and any(v is not None for v in rel):
            raise ValueError("a relative lift carries its interval")


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def _quantile(sorted_xs: Sequence[float], q: float) -> float:
    pos = q * (len(sorted_xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_xs) - 1)
    return sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)


def bootstrap_lift(exposed: Sequence[float], holdout: Sequence[float], *, seed: int,
                   resamples: int = RESAMPLES, level: float = LEVEL) -> Lift:
    if len(exposed) < 2 or len(holdout) < 2:
        raise ValueError("a bootstrap needs at least two units in each arm")
    rng = random.Random(seed)  # noqa: S311 seeded on purpose
    ne, nh = len(exposed), len(holdout)
    diffs: list[float] = []
    rels: list[float] = []
    zero_base = False
    for _ in range(resamples):
        e = _mean([exposed[rng.randrange(ne)] for _ in range(ne)])
        h = _mean([holdout[rng.randrange(nh)] for _ in range(nh)])
        diffs.append(e - h)
        if h > 0:
            rels.append((e - h) / h)
        else:
            zero_base = True
    diffs.sort()
    tail = (1 - level) / 2
    point = _mean(exposed) - _mean(holdout)
    base = _mean(holdout)
    rel = rel_low = rel_high = None
    if base > 0 and not zero_base:  # a resample with no baseline makes a ratio meaningless: say nothing
        rels.sort()
        rel, rel_low, rel_high = point / base, _quantile(rels, tail), _quantile(rels, 1 - tail)
    return Lift(absolute=point, low=_quantile(diffs, tail), high=_quantile(diffs, 1 - tail), relative=rel,
                relative_low=rel_low, relative_high=rel_high, exposed_units=ne, holdout_units=nh, level=level,
                seed=seed)


def assign(units: Sequence[str], *, holdout_share: float, seed: int) -> dict[str, str]:
    """Seeded split, same inputs same answer. Never fewer than two units on either side."""
    keys = sorted(set(units))
    if len(keys) < 4:
        raise ValueError("a holdout needs at least four units")
    n_hold = min(max(round(len(keys) * holdout_share), 2), len(keys) - 2)
    shuffled = list(keys)
    random.Random(seed).shuffle(shuffled)  # noqa: S311 seeded on purpose
    held = set(shuffled[:n_hold])
    return {k: ("holdout" if k in held else "exposed") for k in keys}
