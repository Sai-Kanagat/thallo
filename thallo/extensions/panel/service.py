# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Buyer panel (WP-32): rank pieces of one brief before they go live, seal the ranking, score it later.

Rules this module holds, whatever the caller does:
- A round is sealed before any option goes live: once any variant of the brief has a publication,
  nothing is sealed. One round per brief and metric, so a ranking cannot be redrawn.
- The panel's ranking and the baseline (the options in the order given) are hashed together, chained
  per tenant by `seq`, like the planner's forecasts. A ranking that is not an exact permutation of
  the options seals nothing.
- The text of every option comes from the database, never from the caller. What the panel says about
  an option is outside text: it is capped, stripped of control characters and kept only in
  `untrusted_data`.
- Scoring reads the touch log (the planner's counts, day 14). It runs once per round and a missing
  count is None, never zero. The vote is worked out from the score rows (see `scoring`).
- Nothing here sends, posts or spends. The panel's ranking is one input to the planner; it never
  approves anything.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from thallo.contracts import sha256
from thallo.contracts.clock import Clock
from thallo.contracts.ids import new_id
from thallo.contracts.models import Asset, Bundle, CostEntry, Publication, Touch, Variant
from thallo.extensions.panel import scoring
from thallo.extensions.panel.records import PanelRound, PanelScore
from thallo.planner import forecast as fc

MIN_OPTIONS = 2
MAX_OPTIONS = 12
MAX_REASON = 300
MAX_TEXT = 600
GUESS_LABEL = "A simulated buyer's guess until it is scored against what happened."
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class PanelError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RankRequest:
    brief_id: str
    options: tuple[tuple[str, str], ...]  # (variant id, its text), from the database
    notes: tuple[str, ...] = ()  # buyer notes (module 29): outside text


@dataclass(frozen=True)
class Ranking:
    order: list[str]
    reasons: dict[str, str] = field(default_factory=dict)
    mode: str = "manual"
    cost: CostEntry | None = None  # a billed call's one cost ledger row


Ranker = Callable[[RankRequest], Ranking]


class ManualRanker:
    """Manual mode: a person (or a test) supplies the ranking. Nothing is billed."""

    def __init__(self, order: Sequence[str], reasons: dict[str, str] | None = None) -> None:
        self._ranking = Ranking(list(order), dict(reasons or {}), "manual")

    def __call__(self, req: RankRequest) -> Ranking:
        return self._ranking


def clean(text: Any, limit: int = MAX_REASON) -> str:
    return _CONTROL.sub(" ", str(text)).strip()[:limit]


def seal_digest(r: PanelRound) -> str:
    return sha256({"seq": r.seq, "tenant_id": r.tenant_id, "brief_id": r.brief_id, "metric": r.metric,
                   "day": r.day, "options": r.option_ids, "panel": r.panel_ranking, "baseline": r.option_ids,
                   "mode": r.mode, "outside_text": sha256(r.untrusted_data),
                   "sealed_at": fc._utc(r.sealed_at), "prev_hash": r.prev_hash})


class Panel:
    def __init__(self, tx: Any, clock: Clock) -> None:
        self.tx, self.clock = tx, clock

    # ------------------------------------------------------------ what the tenant's rows say

    def _variants_of(self, brief_id: str) -> dict[str, Variant]:
        assets = {a.id for a in self.tx.list_all(Asset, brief_id=brief_id)}
        bundles = {b.id for b in self.tx.list_all(Bundle) if b.asset_id in assets}
        return {v.id: v for v in self.tx.list_all(Variant) if v.bundle_id in bundles}

    def _sent(self) -> dict[str, Any]:
        """variant id -> first send time, for variants that went live."""
        out: dict[str, Any] = {}
        for p in self.tx.list_all(Publication):
            if p.sent_at is not None:
                out[p.variant_id] = min(out.get(p.variant_id, p.sent_at), p.sent_at)
        return out

    # ------------------------------------------------------------ seal

    def seal(self, *, brief_id: str, option_ids: Sequence[str], ranker: Ranker, metric: str = "link_clicks",
             notes: Sequence[str] = ()) -> PanelRound:
        ids = list(option_ids)
        if metric not in fc.METRIC_KINDS:
            raise PanelError("bad_metric", f"unknown metric {metric}")
        if not MIN_OPTIONS <= len(ids) <= MAX_OPTIONS or len(set(ids)) != len(ids):
            raise PanelError("bad_options", f"give {MIN_OPTIONS} to {MAX_OPTIONS} different options")
        variants = self._variants_of(brief_id)
        if any(i not in variants for i in ids):
            raise PanelError("bad_options", "every option must be a piece of this brief")
        if any(p.variant_id in variants for p in self.tx.list_all(Publication)):
            raise PanelError("already_live", "a piece of this brief has gone live: a ranking now would be hindsight")
        if self.tx.list_all(PanelRound, brief_id=brief_id, metric=metric):
            raise PanelError("already_sealed", "this brief already has a sealed round for this metric")
        texts = tuple((i, clean(variants[i].rendered_text or variants[i].text, MAX_TEXT)) for i in ids)
        try:
            ranking = ranker(RankRequest(brief_id, texts, tuple(clean(n, MAX_REASON) for n in notes)))
        except PanelError:
            raise
        except Exception as exc:  # noqa: BLE001 - a ranker that fails seals nothing
            raise PanelError("ranker_failed", f"the panel did not answer: {type(exc).__name__}") from None
        if ranking.cost is not None:
            self.tx.insert(ranking.cost)  # billed: its one row, even if the ranking below is refused
        if sorted(ranking.order) != sorted(ids):
            raise PanelError("bad_ranking", "the ranking must list each option exactly once")
        now = self.clock.now()
        prior = max(self.tx.list_all(PanelRound), key=lambda r: r.seq, default=None)
        draft = PanelRound(
            id=new_id(self.clock), created_at=now, tenant_id=self.tx.tenant_id, brief_id=brief_id,
            seq=(prior.seq + 1) if prior else 1, metric=metric, day=int(fc.DAY), option_ids=ids,
            panel_ranking=list(ranking.order), mode=ranking.mode,
            untrusted_data={k: clean(v) for k, v in ranking.reasons.items() if k in ids}, sealed_at=now,
            prev_hash=prior.seal_hash if prior else None, seal_hash="0" * 64)
        return self.tx.insert(draft.model_copy(update={"seal_hash": seal_digest(draft)}))

    def verify_chain(self, anchor: tuple[int, str] | None = None) -> tuple[bool, int | None]:
        """(True, None) when every round matches its seal and links to the one before, and the newest
        is the anchor (seq, seal_hash) when one is given; else (False, the first seq that fails)."""
        from thallo.extensions.panel.records import PanelHead  # noqa: PLC0415

        if anchor is None:
            heads = self.tx.list_all(PanelHead)
            anchor = (heads[0].seq, heads[0].seal_hash) if heads else None
        chain = sorted(self.tx.list_all(PanelRound), key=lambda r: r.seq)
        prev: str | None = None
        for n, r in enumerate(chain, start=1):
            if r.seq != n or r.prev_hash != prev or seal_digest(r) != r.seal_hash:
                return False, r.seq
            prev = r.seal_hash
        if anchor is not None:
            last = chain[-1] if chain else None
            if last is None or last.seq != anchor[0]:
                return False, (last.seq + 1) if last else 1
            if last.seal_hash != anchor[1]:
                return False, last.seq
        return True, None

    # ------------------------------------------------------------ score

    def score_due(self) -> list[PanelScore]:
        """Score every unscored round whose live pieces are all `day` days old. A round with fewer than
        two live pieces is left alone: there is nothing to rank yet, and it counts for nothing."""
        now = self.clock.now()
        done = {s.round_id for s in self.tx.list_all(PanelScore)}
        sent = self._sent()
        touches: list[Touch] | None = None
        out = []
        for r in sorted(self.tx.list_all(PanelRound), key=lambda r: r.seq):
            live = [i for i in r.option_ids if i in sent]
            if r.id in done or len(live) < MIN_OPTIONS:
                continue
            if max(sent[i] for i in live) + timedelta(days=r.day) > now:
                continue
            touches = touches if touches is not None else self.tx.list_all(Touch)
            counts = {i: fc.count(touches, [i], sent[i], r.metric, r.day) for i in live}
            actuals: dict[str, float | None] = {i: counts.get(i) for i in r.option_ids}
            keep = set(live)
            p_err = b_err = beat = None
            if len(set(counts.values())) > 1:  # all equal means nothing separates the options
                p_err = scoring.footrule(scoring.restrict(r.panel_ranking, keep), counts)
                b_err = scoring.footrule(scoring.restrict(r.option_ids, keep), counts)
                beat = p_err < b_err
            out.append(self.tx.insert(PanelScore(
                id=new_id(self.clock), created_at=now, tenant_id=self.tx.tenant_id, round_id=r.id,
                actuals=actuals, ranked=len(live), panel_error=p_err, baseline_error=b_err, beat_baseline=beat,
                scored_at=now)))
        return out

    # ------------------------------------------------------------ the vote

    def standing(self) -> scoring.Standing:
        order = {r.id: r.seq for r in self.tx.list_all(PanelRound)}
        scores = sorted((s for s in self.tx.list_all(PanelScore) if s.beat_baseline is not None),
                        key=lambda s: order.get(s.round_id, 0))
        return scoring.standing([bool(s.beat_baseline) for s in scores])

    def has_vote(self) -> bool:
        return self.standing().vote

    def input_for(self, brief_id: str) -> dict[str, Any] | None:
        """The panel's ranking as one input to a forecast, or None when it has no vote or no round."""
        st = self.standing()
        rounds = self.tx.list_all(PanelRound, brief_id=brief_id)
        if not st.vote or not rounds:
            return None
        r = rounds[0]
        return {"ranking": list(r.panel_ranking), "seal_hash": r.seal_hash, "status": st.status,
                "label": GUESS_LABEL if st.status == scoring.PROBATION else st.reason}


__all__ = ["GUESS_LABEL", "ManualRanker", "Panel", "PanelError", "RankRequest", "Ranker", "Ranking", "clean",
           "seal_digest"]
