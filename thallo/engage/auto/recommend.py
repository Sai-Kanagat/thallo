# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Create disclosed reply drafts only when tenant/channel trust has been earned.

This is a recommendation policy, not a sender. Every result remains subject to the existing
content checks and exact-content human approval gate. Sensitive or unsupported topics go to a
person before a draft is produced.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime

from thallo.contracts.actors import Actor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import AutonomyLevel, Channel, HumanOnlyAction
from thallo.contracts.ids import Id, new_id
from thallo.contracts.models import Claim, TenantRow
from thallo.contracts.states import ClaimState
from thallo.engage.records import Category
from thallo.trust.ladder import Evidence
from thallo.trust.service import evidence as trust_evidence

AI_LABEL = "AI-generated draft, please review before replying:"
MIN_CANARIES = 5
MIN_CANARY_CATCH_PCT = 80


class ReplyKind(StrEnum):
    FAQ = "faq"
    BOOKING_LINK = "booking_link"
    THANKS = "thanks"


class AutoReplyOptIn(TenantRow):
    """Persistent tenant consent for the beta, scoped to one channel."""

    __table__ = "earned_reply_opt_in"
    __unique__ = (("tenant_id", "channel"),)
    channel: Channel
    enabled: bool
    configured_by: Id | None = None
    configured_at: AwareDatetime | None = None


def configure_opt_in(tx: Any, clock: Clock, channel: Channel, enabled: bool, *, actor: Actor,
                     verifier: SessionVerifier) -> AutoReplyOptIn:
    """A named human turns this beta on or off for one channel."""
    human = require_human(actor, HumanOnlyAction.SIGN_TEMPLATE, verifier=verifier, tenant_id=tx.tenant_id)
    now = clock.now()
    rows = tx.list_all(AutoReplyOptIn, channel=channel)
    values = {"enabled": enabled, "configured_by": human.id, "configured_at": now}
    if rows:
        tx.update(AutoReplyOptIn, rows[0].id, **values)
        setting = tx.get(AutoReplyOptIn, rows[0].id)
    else:
        setting = AutoReplyOptIn(id=new_id(clock), created_at=now, tenant_id=tx.tenant_id,
                                 channel=channel, **values)
        tx.insert(setting)
    tx.audit.append(tx.tenant_id, human, "engage.earned_reply_opt_in", subject_kind="earned_reply_opt_in",
                    subject_id=setting.id, payload={"channel": channel.value, "enabled": enabled})
    return setting


def opt_in_for(tx: Any, channel: Channel) -> AutoReplyOptIn | None:
    """Read only the current tenant's channel setting (the transaction is tenant scoped)."""
    rows = tx.list_all(AutoReplyOptIn, channel=channel)
    return rows[0] if rows else None


@dataclass(frozen=True)
class Recommendation:
    draft: str | None
    kind: ReplyKind | None
    requires_approval: bool
    human_reasons: tuple[str, ...] = ()
    claim_ids: tuple[str, ...] = ()


def task_type(channel: Channel) -> str:
    """Trust is earned independently for each tenant and channel."""
    return f"earned_reply:{channel.value}"


def _fold(text: str) -> str:
    value = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in value if not unicodedata.combining(c))


_SENSITIVE = re.compile(
    r"\b(price|prices|pricing|cost|quote|discount|refund|complaint|complain|broken|"
    r"health|medical|medicine|symptom|injur|hurt|sick|allerg|safe|legal|lawyer|lawsuit|"
    r"attorney|sue|police|safety|danger|prezzo|prezzi|costa|preventivo|sconto|"
    r"rimborso|reclamo|lamentela|salute|medic|sintom|ferit|allerg|avvocat|"
    r"denuncia|sicurezza|pericolo)\b"
)


def _human(*reasons: str) -> Recommendation:
    return Recommendation(None, None, False, tuple(reasons))


def _safe_booking_link(link: str) -> bool:
    return bool(re.fullmatch(
        r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~%!$&'()*+,;=:@/?#-]*)?", link
    ))


def _usable_claims(claims: Sequence[Claim], tenant_id: str, now: datetime) -> tuple[Claim, ...]:
    return tuple(
        claim for claim in claims
        if claim.tenant_id == tenant_id
        and claim.state is ClaimState.VERIFIED
        and claim.verified_by is not None
        and claim.verified_at is not None
        and (claim.expires_at is None or now < claim.expires_at)
        and bool(claim.evidence_sha256)
    )


def recommend(*, tenant_id: str, channel: Channel, opted_in: AutoReplyOptIn | None,
              evidence: Evidence, category: Category, incoming_text: str, now: datetime,
              relevant_claims: Sequence[Claim] = (), booking_link: str | None = None) -> Recommendation:
    """Return a disclosed, approval-required draft or a clear human handoff.

    `evidence` must come from WP-20 for `task_type(channel)`. `relevant_claims` must already have
    been matched to this question by the caller's truth retrieval. No path here can publish,
    message, or grant trust. A booking link is supplied by the caller from its trusted source.
    """
    if opted_in is None or not opted_in.enabled or opted_in.tenant_id != tenant_id or opted_in.channel is not channel:
        return _human("Earned replies are not enabled for this tenant and channel.")
    if evidence.level is not AutonomyLevel.L4_TEMPLATE_INSTANCES:
        return _human("This channel has not earned the L4 reply trust level.")
    if evidence.paused:
        return _human("The reply task is paused.")
    if not evidence.template_signed:
        return _human("The reply template is not signed.")
    if evidence.canaries_shown < MIN_CANARIES:
        return _human(f"Keep a canary sample of at least {MIN_CANARIES} replies before enabling recommendations.")
    if evidence.canaries_caught * 100 < MIN_CANARY_CATCH_PCT * evidence.canaries_shown:
        return _human("The canary catch rate is below 80%.")

    text = _fold(incoming_text)
    if category in (Category.COMPLAINT, Category.CRISIS, Category.ABUSE, Category.LEAD):
        return _human(f"{category.value.title()} topics require a person.")
    if _SENSITIVE.search(text):
        return _human("Prices, complaints, health, legal, safety, and other sensitive topics require a person.")

    if category is Category.PRAISE:
        return Recommendation(f"{AI_LABEL}\nThank you, that means a lot to us!", ReplyKind.THANKS, True)
    if booking_link and category is Category.QUESTION and any(
        w in text for w in ("book", "booking", "appointment", "prenot", "appuntament")
    ):
        if not _safe_booking_link(booking_link):
            return _human("The booking link is not a trusted HTTPS link.")
        return Recommendation(f"{AI_LABEL}\nYou can book here: {booking_link}", ReplyKind.BOOKING_LINK, True)

    usable = _usable_claims(relevant_claims, tenant_id, now)
    if category is Category.QUESTION and usable:
        # A question receives only verified source wording, never a model paraphrase.
        claim = usable[0]
        wording = claim.languages.get("en") or claim.value
        return Recommendation(f"{AI_LABEL}\n{wording} [{claim.code}]", ReplyKind.FAQ, True,
                              claim_ids=(claim.id,))
    return _human("No eligible verified source supports a safe reply.")


def recommend_in_tenant(tx: Any, clock: Clock, *, channel: Channel, category: Category, incoming_text: str,
                        relevant_claims: Sequence[Claim] = (),
                        booking_link: str | None = None) -> Recommendation:
    """Tenant-scoped entry point: reads this tenant's opt-in and WP-20 evidence itself."""
    return recommend(tenant_id=tx.tenant_id, channel=channel, opted_in=opt_in_for(tx, channel),
                     evidence=trust_evidence(tx, clock, task_type(channel)), category=category,
                     incoming_text=incoming_text, now=clock.now(), relevant_claims=relevant_claims,
                     booking_link=booking_link)


__all__ = ["AI_LABEL", "AutoReplyOptIn", "Recommendation", "ReplyKind", "configure_opt_in", "opt_in_for",
           "recommend", "recommend_in_tenant", "task_type"]
