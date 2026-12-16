# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The monthly "stop doing" memo. Plain code writes it; no model, no new numbers.

A recommendation needs all of: two months of measured pieces, a decision proposal for this month
that a person has not declined, an intact content hash, and the minimum evidence rule of 2.6
checked again here (P at or under 0.20 under both views, at least 8 pieces a side). Anything less
is "nothing to stop". Review rejections are listed as observations, never as recommendations.

Written once a month and frozen. It applies nothing: stopping happens when a person signs the
decision proposal it points to.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from typing import Any

from thallo.contracts.clock import Clock
from thallo.contracts.ids import new_id
from thallo.contracts.models import Edit
from thallo.extensions.subtract.records import SubtractMemo
from thallo.measure.decide import LOOKBACK_DAYS, MIN_PIECES, MIN_PROBABILITY, content_hash, period_of, propose_month
from thallo.measure.ladder import VIEWS, pieces
from thallo.measure.records import DecisionKind, DecisionProposal, DecisionState

MIN_HISTORY_DAYS = 60
NOTHING = "Nothing to stop this month"


def _downward(p: DecisionProposal) -> bool:
    if p.kind is DecisionKind.STOP:
        return True
    if p.kind is not DecisionKind.CHANGE or p.dimension != "pillar":
        return False
    move = next((s for s in p.change.get("shares", {}).values() if s["pillar_id"] == p.subject), None)
    return move is not None and Decimal(move["to"]) < Decimal(move["from"])


def evidence_ok(p: DecisionProposal) -> bool:
    """The 2.6 rule, read from the stored evidence. Missing or odd evidence fails."""
    try:
        for view in VIEWS:
            e = p.evidence[view]
            prob = e["p_this_beats_rest"]
            if prob is None or not 0 <= prob <= 1 - MIN_PROBABILITY + 1e-9:
                return False
            if min(e["this"]["pieces"], e["rest"]["pieces"]) < MIN_PIECES:
                return False
    except (KeyError, TypeError):
        return False
    return True


def _hash(period: str, body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps([period, body], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def build_memo(tx: Any, clock: Clock) -> SubtractMemo:
    now = clock.now()
    period = period_of(now)
    if existing := tx.list_all(SubtractMemo, period=period):
        return existing[0]
    start = now - timedelta(days=LOOKBACK_DAYS)
    rows = [r for r in pieces(tx, now) if r.sent_at >= start]
    oldest = min((r.sent_at for r in rows), default=None)
    ready = oldest is not None and oldest <= now - timedelta(days=MIN_HISTORY_DAYS)
    stops: list[dict[str, Any]] = []
    if ready:
        for p in propose_month(tx, clock):
            if (_downward(p) and p.state is not DecisionState.DECLINED and content_hash(p) == p.content_sha256
                    and evidence_ok(p)):
                stops.append({"proposal_id": p.id, "proposal_sha256": p.content_sha256, "summary": p.summary,
                              "rung": p.evidence["rung"], "evidence": {v: p.evidence[v] for v in VIEWS},
                              "review": p.evidence.get("review"), "change": p.change})
    rejected = Counter(e.rejection_reason.value for e in tx.list_all(Edit)
                       if e.rejection_reason is not None and e.created_at >= start)
    body: dict[str, Any] = {
        "stops": stops,
        "verdict": f"{len(stops)} to stop or cut" if stops else NOTHING,
        "why_nothing": None if stops else (
            "no downward proposal meets the minimum evidence rule" if ready
            else f"under {MIN_HISTORY_DAYS} days of measured pieces"),
        "pieces_measured": len(rows),
        "rejections_seen": dict(sorted(rejected.items())),
        "minimum": {"probability": MIN_PROBABILITY, "pieces_per_side": MIN_PIECES,
                    "history_days": MIN_HISTORY_DAYS},
    }
    return tx.insert(SubtractMemo(id=new_id(clock), created_at=now, tenant_id=tx.tenant_id, period=period, body=body,
                                  content_sha256=_hash(period, body)))


def render(memo: SubtractMemo) -> str:
    if _hash(memo.period, memo.body) != memo.content_sha256:
        raise ValueError("the memo was changed after it was written")
    b = memo.body
    lines = [f"# Stop doing, {memo.period}", "", f"{b['verdict']}."]
    if b["why_nothing"]:
        lines.append(f"Reason: {b['why_nothing']}.")
    for s in b["stops"]:
        lines += ["", f"## {s['summary']}", f"Measured on: {s['rung']}."]
        for view, e in s["evidence"].items():
            lines.append(f"- {view.replace('_', ' ')}: chance this beats the rest {e['p_this_beats_rest']:.0%}, "
                         f"{e['this']['pieces']} pieces against {e['rest']['pieces']}.")
        if r := s.get("review"):
            for side, label in (("this", "this"), ("rest", "the rest")):
                x = r[side]
                lines.append(f"- approved first time, {label}: {x['first_pass_approved']} of {x['pieces']}.")
    if b["rejections_seen"]:
        seen = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in b["rejections_seen"].items())
        lines += ["", f"Review rejections, for information only: {seen}."]
    lines += ["", f"Based on {b['pieces_measured']} measured pieces. Nothing changes until a person signs."]
    return "\n".join(lines) + "\n"
