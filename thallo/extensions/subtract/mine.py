# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Repeated questions and repeated loss reasons become idea candidates.

Plain code. Questions in one language are grouped when their words overlap enough (Jaccard,
`SAME`), compared with the first question of the group, so the result does not drift. A group
counts distinct leads; questions with no lead count one each. Losses are grouped by the recorded
reason and count distinct deals. Below the minimum, nothing is proposed. One idea per group, ever,
so a killed idea does not come back. Thresholds are starting values, not benchmarks.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any

from thallo.contracts.clock import Clock
from thallo.contracts.enums import FunnelStage, LossReason, OutcomeKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import Idea, Outcome
from thallo.extensions.subtract.questions import digest
from thallo.extensions.subtract.records import EntryKind, SalesEntry, SubtractIdea

SAME = 0.5
MIN_ASKERS = 2
MIN_LOSSES = 3
PROMPT_VERSION = "subtract-rules-v1"

LOSS_IDEAS: dict[LossReason, str] = {  # no reply, not a fit and other say nothing a post can answer
    LossReason.PRICE: "Show what the price includes",
    LossReason.FINANCE_REFUSED: "Explain how financing works before people apply",
    LossReason.CHOSE_COMPETITOR: "Show what we do differently, with checked facts",
    LossReason.NO_BUDGET: "Help people plan the budget before they are ready",
    LossReason.TIMING: "Show when it makes sense to start",
}


@dataclass
class Group:
    key: str
    kind: EntryKind
    title: str
    count: int
    minimum: int
    evidence_ids: list[str]
    source_ids: list[str] = field(default_factory=list)

    @property
    def enough(self) -> bool:
        return self.count >= self.minimum


def tokens(text: str) -> frozenset[str]:
    """Words, keeping combining marks so Tamil words stay whole."""
    text = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in text)
    return frozenset(kept.split())


def _overlap(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def groups(tx: Any) -> list[Group]:
    entries = sorted(tx.list_all(SalesEntry), key=lambda e: (e.created_at, e.id))
    out: list[Group] = []
    clusters: list[tuple[SalesEntry, frozenset[str], list[SalesEntry]]] = []
    for e in (e for e in entries if e.kind is EntryKind.QUESTION):
        t = tokens(e.text)
        scored = [(_overlap(t, head), i) for i, (first, head, _) in enumerate(clusters)
                  if first.language is e.language]
        best, at = max(scored, key=lambda s: (s[0], -s[1]), default=(0.0, -1))
        if best >= SAME:
            clusters[at][2].append(e)
        else:
            clusters.append((e, t, [e]))
    for first, _, members in clusters:
        out.append(Group(digest("question", first.id), EntryKind.QUESTION, f"Answer: {first.text}"[:200],
                         len({m.lead_id or m.id for m in members}), MIN_ASKERS, [m.id for m in members],
                         [m.source_id for m in members if m.source_id]))
    notes = {e.outcome_id: e for e in entries if e.kind is EntryKind.LOSS}
    lost = [o for o in tx.list_all(Outcome) if o.kind is OutcomeKind.LOST]
    for reason, title in LOSS_IDEAS.items():
        mine = sorted((o for o in lost if o.loss_reason is reason), key=lambda o: o.id)
        if mine:
            out.append(Group(f"loss:{reason.value}", EntryKind.LOSS, title, len({o.deal_id for o in mine}),
                             MIN_LOSSES, [o.id for o in mine],
                             [s for o in mine if (n := notes.get(o.id)) and (s := n.source_id)]))
    return out


def propose_ideas(tx: Any, clock: Clock) -> list[Idea]:
    earlier = tx.list_all(SubtractIdea)
    done = {s.group_key for s in earlier}
    used = {i for s in earlier for i in s.evidence_ids}  # a question counted once never starts a second idea
    made: list[Idea] = []
    for g in groups(tx):
        if g.key in done or not g.enough or (g.kind is EntryKind.QUESTION and used & set(g.evidence_ids)):
            continue
        what = "different people asked this" if g.kind is EntryKind.QUESTION else "deals were lost for this reason"
        idea = tx.insert(Idea(
            id=new_id(clock), created_at=clock.now(), tenant_id=tx.tenant_id, title=g.title,
            stage=FunnelStage.CONSIDERATION if g.kind is EntryKind.QUESTION else FunnelStage.CONVERSION,
            rationale=f"{g.count} {what} (minimum {g.minimum}).", source_ids=list(dict.fromkeys(g.source_ids)),
            prompt_version=PROMPT_VERSION))
        tx.insert(SubtractIdea(id=new_id(clock), created_at=clock.now(), tenant_id=tx.tenant_id, group_key=g.key,
                               idea_id=idea.id, evidence_ids=g.evidence_ids))
        made.append(idea)
    return made
