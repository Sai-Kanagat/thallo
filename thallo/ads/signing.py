# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Signing a spend proposal, and proving the signature again at the moment money would move.

The signature is an Approval (SPEND_PROPOSAL) bound to a hash of every number, the campaign's
identity on the platform, the currency and the creative. Its grant is MACed with the gate key in the
audit chain, so a row written by anything else is refused."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from thallo.contracts.actors import Actor, ActorRef, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import ApprovalMethod, ApprovalSubject, HumanOnlyAction
from thallo.contracts.ids import new_id
from thallo.contracts.models import Ad, Approval, AppUser, Campaign, SpendProposal, Variant
from thallo.gate.approvals import (
    ACTION_GRANTED,
    ACTION_VOIDED,
    AUDIT_SUBJECT,
    MAX_APPROVAL_TTL,
    approver_problem,
)
from thallo.gate.decision import ApprovalEvidence, _grant_problem
from thallo.gate.signing import GateSigner, grant_fields

TTL = timedelta(days=7)


def proposal_hash(p: SpendProposal, campaign: Campaign, currency: str, ad: Ad | None, variant: Variant | None) -> str:
    body = {
        "id": p.id, "tenant_id": p.tenant_id, "campaign_id": campaign.id, "platform": campaign.platform,
        "external_id": campaign.external_id, "name": campaign.name, "role": campaign.role.value,
        "currency": currency, "from_daily": f"{p.from_daily:.4f}", "to_daily": f"{p.to_daily:.4f}",
        "reason": p.reason, "evidence_window": p.evidence_window, "rule_fired": p.rule_fired,
        "ad_id": p.ad_id, "ad_external_id": ad.external_id if ad else None,
        "variant_id": variant.id if variant else None, "variant_sha256": variant.content_sha256 if variant else None,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def grant(tx: Any, clock: Clock, p: SpendProposal, content_hash: str, *, actor: Actor, verifier: SessionVerifier,
          signer: GateSigner) -> Approval:
    human = require_human(actor, HumanOnlyAction.SIGN_SPEND, verifier=verifier, tenant_id=p.tenant_id)
    if problem := approver_problem(tx.get(AppUser, human.id), human.id, p.tenant_id):
        raise PermissionError(problem)
    now = clock.now()
    a = Approval(id=new_id(clock), created_at=now, tenant_id=p.tenant_id, subject_kind=ApprovalSubject.SPEND_PROPOSAL,
                 subject_id=p.id, content_hash=content_hash, approver_id=human.id, method=ApprovalMethod.PER_BUNDLE,
                 approved_at=now, expires_at=now + TTL)
    tx.insert(a)
    tx.audit.append(p.tenant_id, ActorRef.of(human), ACTION_GRANTED, subject_kind=AUDIT_SUBJECT, subject_id=a.id,
                    payload={**{k: v for k, v in grant_fields(a).items() if k not in ("approval_id", "tenant_id")},
                             "mac": signer.sign(grant_fields(a))})
    return a


def void_all(tx: Any, p: SpendProposal, *, actor: Actor | ActorRef, reason: str, now: datetime) -> None:
    for a in tx.list_all(Approval, subject_id=p.id):
        if a.subject_kind is ApprovalSubject.SPEND_PROPOSAL and a.voided_at is None:
            tx.update(Approval, a.id, voided_at=now, void_reason=reason)
            tx.audit.append(p.tenant_id, ActorRef.of(actor), ACTION_VOIDED, subject_kind=AUDIT_SUBJECT,
                            subject_id=a.id, payload={"reason": reason})


def approval_problem(a: Approval, *, p: SpendProposal, content_hash: str, tx: Any, now: datetime,
                     signer: GateSigner | None) -> str | None:
    if signer is None:
        return "no gate signing key is configured"
    if a.tenant_id != p.tenant_id or a.subject_kind is not ApprovalSubject.SPEND_PROPOSAL or a.subject_id != p.id:
        return "the signature is for something else"
    if a.voided_at is not None:
        return "the signature was withdrawn"
    if a.approved_at > now or now >= a.expires_at or a.expires_at - a.approved_at > MAX_APPROVAL_TTL:
        return "the signature has expired; propose again with current numbers"
    if a.content_hash != content_hash:
        return "the proposal or its campaign changed after it was signed"
    if problem := approver_problem(tx.gate.get_user(p.tenant_id, a.approver_id), a.approver_id, p.tenant_id):
        return problem
    entries = tuple(tx.gate.get_audit_entries(p.tenant_id, AUDIT_SUBJECT, a.id))
    if not entries:
        return "no audited grant matches this signature"
    anchor = tx.gate.audit_anchor(p.tenant_id)
    start = min([e.seq for e in entries] + ([anchor[0]] if anchor else []))
    chain = tuple(tx.gate.get_audit_chain(p.tenant_id, max(1, start - 1)))
    return _grant_problem(ApprovalEvidence(approval=a, approver=tx.gate.get_user(p.tenant_id, a.approver_id),
                                           audit_entries=entries, chain=chain, anchor=anchor), signer)


def live_approval(tx: Any, p: SpendProposal, content_hash: str, *, now: datetime,
                  signer: GateSigner | None) -> tuple[Approval | None, str | None]:
    rows = [a for a in tx.list_all(Approval, subject_id=p.id)]
    if not rows:
        return None, "this proposal is not signed"
    a = max(rows, key=lambda r: (r.approved_at, r.id))
    problem = approval_problem(a, p=p, content_hash=content_hash, tx=tx, now=now, signer=signer)
    return (None, problem) if problem else (a, None)


__all__ = ["TTL", "approval_problem", "grant", "live_approval", "proposal_hash", "void_all"]
