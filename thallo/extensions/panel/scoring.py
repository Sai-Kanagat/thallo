# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Plain arithmetic for scoring a ranking and for the panel's vote. No model, no clock.

Error. The normalised Spearman footrule between a ranking (best first) and what happened: the
sum over options of |position - actual rank|, divided by its largest possible value, floor(n^2 / 2).
Actual rank 1 is the highest count; tied counts share their average rank. 0 is perfect, lower is
better. The panel beats the baseline in a round when its error is strictly lower: a tie is not a win.

Vote. The panel has a vote while it has fewer than MIN_ROUNDS scored rounds (on probation, labelled
so) and afterwards only while it beat the baseline in more than half of its last WINDOW scored
rounds. A round with nothing to rank (beat_baseline None) is not counted either way.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from thallo.measure.decide import MIN_PIECES

MIN_ROUNDS = MIN_PIECES  # the same minimum the forecast credit rule uses
WINDOW = 20
PROBATION = "probation"
KEPT = "kept"
REMOVED = "removed"


def actual_ranks(actuals: Mapping[str, float]) -> dict[str, float]:
    order = sorted(actuals, key=lambda k: (-actuals[k], k))
    ranks: dict[str, float] = {}
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and actuals[order[j + 1]] == actuals[order[i]]:
            j += 1
        for k in order[i:j + 1]:
            ranks[k] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def footrule(ranking: Sequence[str], actuals: Mapping[str, float]) -> float:
    """Normalised footrule of `ranking` against `actuals`; both name the same options."""
    if set(ranking) != set(actuals) or len(ranking) != len(actuals):
        raise ValueError("ranking and actuals must name the same options")
    n = len(ranking)
    if n < 2:
        raise ValueError("two options are needed to rank")
    ranks = actual_ranks(actuals)
    total = sum(abs((pos + 1) - ranks[k]) for pos, k in enumerate(ranking))
    return round(total / (n * n // 2), 6)


def restrict(order: Sequence[str], keep: set[str]) -> list[str]:
    return [k for k in order if k in keep]


@dataclass(frozen=True)
class Standing:
    scored: int
    beat: int
    status: str
    vote: bool
    reason: str


def standing(beats: Sequence[bool]) -> Standing:
    """`beats`: beat_baseline of each scored round, oldest first, with no None in it."""
    recent = list(beats)[-WINDOW:]
    n, k = len(recent), sum(recent)
    if n < MIN_ROUNDS:
        return Standing(n, k, PROBATION, True,
                        f"{n} of {MIN_ROUNDS} scored rounds so far: the vote is provisional.")
    if k * 2 > n:
        return Standing(n, k, KEPT, True, f"Beat the baseline in {k} of the last {n} scored rounds.")
    return Standing(n, k, REMOVED, False,
                    f"Beat the baseline in only {k} of the last {n} scored rounds: the vote is removed.")


__all__ = ["KEPT", "MIN_ROUNDS", "PROBATION", "REMOVED", "WINDOW", "Standing", "actual_ranks", "footrule",
           "restrict", "standing"]
