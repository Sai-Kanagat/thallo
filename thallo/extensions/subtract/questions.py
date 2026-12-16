# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Sellers log what customers ask and why deals are lost.

The customer's question is kept as data only. It never becomes a claim and never becomes a source
a post can draw on. The seller's own answer, when given, becomes a source, and its facts become
claim CANDIDATES: every number the capture extractor can read, or, when there is none, the answer
itself as one capability candidate. A person verifies each before any copy can use it.

Text with an email address or a phone number is refused, so customer contact details stay in the
lead desk.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

from thallo.capture.candidates import ACTOR, extract_candidates
from thallo.contracts.actors import Actor, HumanActor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import ClaimKind, HumanOnlyAction, Language, OutcomeKind, SourceKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Claim, Deal, Lead, Outcome, Source
from thallo.extensions.subtract.records import EntryKind, SalesEntry
from thallo.truth.claims import new_candidate, next_code

MAX_TEXT = 500
_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)\+?\d(?:[ \t().-]*\d){8,}(?!\w)")


class SubtractError(ValueError):
    pass


def clean(text: str, what: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch for ch in text
                   if unicodedata.category(ch) != "Cf" or ch in "‌‍")
    text = " ".join(text.split())
    if not 3 <= len(text) <= MAX_TEXT:
        raise SubtractError(f"{what} must be 3 to {MAX_TEXT} characters")
    if _EMAIL.search(text) or _PHONE.search(text):
        raise SubtractError(f"{what} holds contact details; leave them in the lead desk")
    return text


def person(tx: Any, actor: Actor, verifier: SessionVerifier, action: HumanOnlyAction) -> tuple[HumanActor, AppUser]:
    human = require_human(actor, action, verifier=verifier, tenant_id=tx.tenant_id)
    user = tx.get(AppUser, human.id)
    if user is None:
        raise SubtractError("not a user of this client")
    return human, user


def _answer(tx: Any, clock: Clock, title: str, answer: str, language: Language) -> Source:
    now = clock.now()
    src = tx.insert(Source(id=new_id(clock), created_at=now, tenant_id=tx.tenant_id, kind=SourceKind.SELLER_NOTE,
                           language=language, title=title, transcript=answer, untrusted=True, captured_at=now))
    made, _ = extract_candidates(tx, src, clock=clock)
    if not made:
        claim, _ = new_candidate(
            tenant_id=tx.tenant_id, code=next_code(c.code for c in tx.list_all(Claim)), kind=ClaimKind.CAPABILITY,
            value=answer, clock=clock, actor=ACTOR, source_id=src.id,
            source_span={"start": 0, "end": len(answer), "text": answer}, evidence=answer)
        tx.insert(claim)
    return src


def log_question(tx: Any, clock: Clock, question: str, *, language: Language, actor: Actor,
                 verifier: SessionVerifier, answer: str | None = None, lead_id: str | None = None) -> SalesEntry:
    human, _ = person(tx, actor, verifier, HumanOnlyAction.FIRST_REPLY)
    text = clean(question, "the question")
    said = clean(answer, "the answer") if answer else None
    if lead_id is not None and tx.get(Lead, lead_id) is None:
        raise SubtractError("no such lead")
    src = _answer(tx, clock, "Seller's answer to a customer question", said, language) if said else None
    return tx.insert(SalesEntry(id=new_id(clock), created_at=clock.now(), tenant_id=tx.tenant_id,
                                kind=EntryKind.QUESTION, text=text, language=language, lead_id=lead_id,
                                source_id=src.id if src else None, logged_by=human.id))


def log_loss(tx: Any, clock: Clock, outcome_id: str, note: str, *, language: Language, actor: Actor,
             verifier: SessionVerifier, answer: str | None = None) -> SalesEntry:
    """A note on a lost outcome. The reason comes from the recorded outcome, never from the note."""
    human, _ = person(tx, actor, verifier, HumanOnlyAction.FIRST_REPLY)
    text = clean(note, "the note")
    said = clean(answer, "the answer") if answer else None
    outcome = tx.get(Outcome, outcome_id)
    if outcome is None or outcome.kind is not OutcomeKind.LOST or outcome.loss_reason is None:
        raise SubtractError("no lost outcome with a reason")
    if tx.list_all(SalesEntry, outcome_id=outcome_id):
        raise SubtractError("this loss already has a note")
    deal = tx.get(Deal, outcome.deal_id)
    src = _answer(tx, clock, "Seller's answer to a loss", said, language) if said else None
    return tx.insert(SalesEntry(id=new_id(clock), created_at=clock.now(), tenant_id=tx.tenant_id,
                                kind=EntryKind.LOSS, text=text, language=language,
                                lead_id=deal.lead_id if deal else None, outcome_id=outcome_id,
                                loss_reason=outcome.loss_reason, source_id=src.id if src else None,
                                logged_by=human.id))


def digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
