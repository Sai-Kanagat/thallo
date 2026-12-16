# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""What was killed, rejected or stopped, and why. One list over three records:

- ideas a named approver killed here, with their reason;
- pieces rejected in review (`edit.rejection_reason`);
- stop decisions a person signed (WP-18), only while their content hash still matches.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from thallo.contracts.actors import Actor, SessionVerifier
from thallo.contracts.clock import Clock
from thallo.contracts.enums import HumanOnlyAction
from thallo.contracts.ids import new_id
from thallo.contracts.models import Asset, Brief, Bundle, Edit, Idea, Variant
from thallo.contracts.states import IDEA, IdeaState
from thallo.extensions.subtract.mine import tokens
from thallo.extensions.subtract.questions import SubtractError, clean, person
from thallo.extensions.subtract.records import GraveyardEntry
from thallo.gate.approvals import approver_problem
from thallo.measure.decide import content_hash
from thallo.measure.records import DecisionKind, DecisionProposal, DecisionState


@dataclass(frozen=True)
class Burial:
    kind: str  # idea | piece | decision
    subject_id: str
    title: str
    reason: str
    at: datetime


def kill_idea(tx: Any, clock: Clock, idea_id: str, reason: str, *, actor: Actor,
              verifier: SessionVerifier) -> GraveyardEntry:
    human, user = person(tx, actor, verifier, HumanOnlyAction.APPROVE)
    if problem := approver_problem(user, human.id, tx.tenant_id):
        raise SubtractError(problem)
    why = clean(reason, "the reason")[:400]
    idea = tx.get(Idea, idea_id)
    if idea is None:
        raise SubtractError("no such idea")
    IDEA.check(idea.state, IdeaState.KILLED)
    repo = getattr(tx, "repo", tx)
    if hasattr(repo, "execute"):  # only while it is still in the state just checked
        moved = repo.execute("UPDATE idea SET state = 'killed' WHERE id = %s AND state = %s",
                             (idea.id, idea.state.value)).rowcount == 1
    else:
        moved = tx.update(Idea, idea.id, state=IdeaState.KILLED)
    if not moved:
        raise SubtractError("the idea changed state meanwhile")
    return tx.insert(GraveyardEntry(id=new_id(clock), created_at=clock.now(), tenant_id=tx.tenant_id,
                                    idea_id=idea.id, reason=why, killed_by=human.id))


def graveyard(tx: Any) -> list[Burial]:
    ideas = {i.id: i for i in tx.list_all(Idea)}
    out = [Burial("idea", g.idea_id, ideas[g.idea_id].title, g.reason, g.created_at)
           for g in tx.list_all(GraveyardEntry) if g.idea_id in ideas]
    variants = {v.id: v for v in tx.list_all(Variant)}
    bundles = {b.id: b.asset_id for b in tx.list_all(Bundle)}
    assets = {a.id: a.brief_id for a in tx.list_all(Asset)}
    briefs = {b.id: b.idea_id for b in tx.list_all(Brief)}
    for e in tx.list_all(Edit):
        if e.rejection_reason is None or e.variant_id not in variants:
            continue
        v = variants[e.variant_id]
        idea = ideas.get(briefs.get(assets.get(bundles.get(v.bundle_id, ""), ""), ""))
        out.append(Burial("piece", v.id, idea.title if idea else f"{v.channel.value} piece",
                          e.rejection_reason.value, e.created_at))
    for p in tx.list_all(DecisionProposal):
        if (p.kind is DecisionKind.STOP and p.state is DecisionState.SIGNED
                and content_hash(p) == p.content_sha256):
            out.append(Burial("decision", p.id, f"{p.dimension} {p.subject}", p.summary, p.signed_at or p.created_at))
    return sorted(out, key=lambda b: (b.at, b.subject_id), reverse=True)


def buried(tx: Any, title: str) -> Burial | None:
    """The newest killed idea with the same words as `title`, for a planner to check before proposing."""
    want = tokens(title)
    return next((b for b in graveyard(tx) if b.kind == "idea" and want and tokens(b.title) == want), None)
