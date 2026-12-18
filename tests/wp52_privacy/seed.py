"""Rows for one data subject (and one bystander) across the tables the erasure rules cover."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from thallo.ads.records import AdConsent
from thallo.contracts.enums import Channel, ConsentBasis, ConsentScope, Language, MessageChannel, MessageKind, TouchKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import Consent, Lead, Message, Person, Touch
from thallo.engage.records import Category, EngageItem, ItemState, Source
from thallo.extensions.concierge.records import ConciergeHandover
from thallo.extensions.newsletter.records import NewsletterSubscriber
from thallo.extensions.proof.records import ProofGrant, ProofMaterial, ProofPiece, Use
from thallo.leads.records import ConsentRecipient, ContactCandidate, LeadMessageSend, SendState
from thallo.nurture.records import NurtureEnrolment

EMAIL = "Ada.Lovelace@Example.org"
PHONE = "+39 333 123 4567"
SHA = "a" * 64


@dataclass
class Subject:
    person: Person
    lead: Lead
    ids: dict[str, str] = field(default_factory=dict)


def seed(tx, clock, tenant_id, user_id, *, email=EMAIL, phone=PHONE, name="Ada Lovelace", full=True):  # noqa: ANN001, ANN201
    """One person with a row in every covered table. Returns the ids by table."""
    now = clock.now()
    first = name.split()[0]

    def nid():  # noqa: ANN202
        return new_id(clock)

    base = {"created_at": now, "tenant_id": tenant_id}
    person = tx.insert(Person(id=nid(), display_name=name, email=email, phone=phone, language=Language.EN, **base))
    touch = tx.insert(
        Touch(
            id=nid(),
            kind=TouchKind.FORM,
            person_id=person.id,
            self_report=f"{first} met us at the fair",
            occurred_at=now,
            **base,
        )
    )
    lead = tx.insert(
        Lead(id=nid(), person_id=person.id, first_touch_id=touch.id, answers={"note": f"call {first} at 7"}, **base)
    )
    msg = tx.insert(
        Message(
            id=nid(),
            person_id=person.id,
            lead_id=lead.id,
            kind=MessageKind.NURTURE,
            channel=MessageChannel.EMAIL,
            body=f"Hello {first}, your quote",
            **base,
        )
    )
    sent = tx.insert(
        Message(
            id=nid(),
            person_id=person.id,
            lead_id=lead.id,
            kind=MessageKind.REPLY_DRAFT,
            channel=MessageChannel.EMAIL,
            body=f"Thanks {first}",
            state="sent",
            sent_at=now,
            **base,
        )
    )
    consent = tx.insert(
        Consent(
            id=nid(),
            person_id=person.id,
            basis=ConsentBasis.OPT_IN,
            channel=MessageChannel.EMAIL,
            scope=ConsentScope.CONTACT,
            evidence=f"{first} ticked the box at the fair",
            subject_label=f"{first} L.",
            given_at=now,
            **base,
        )
    )
    rec = tx.insert(
        ConsentRecipient(
            id=nid(), consent_id=consent.id, channel=MessageChannel.EMAIL, recipient=email.casefold(), **base
        )
    )
    cand = tx.insert(ContactCandidate(id=nid(), lead_id=lead.id, channel=MessageChannel.SMS, value=phone, **base))
    send = tx.insert(
        LeadMessageSend(
            id=sent.id,
            channel=MessageChannel.EMAIL,
            recipient=email.casefold(),
            body_sha256=SHA,
            consent_id=consent.id,
            approved_by=user_id,
            approved_at=now,
            state=SendState.APPROVED,
            updated_at=now,
            **base,
        )
    )
    sub = tx.insert(
        NewsletterSubscriber(
            id=nid(),
            person_id=person.id,
            consent_id=consent.id,
            recipient=email.casefold(),
            token=hashlib.sha256(email.casefold().encode()).hexdigest(),
            **base,
        )
    )
    item = tx.insert(
        EngageItem(
            id=nid(),
            channel=Channel.INSTAGRAM,
            source=Source.MESSAGE,
            external_id=f"x-{first}",
            author=f"{first.lower()}_l",
            text=f"hi, it is {first}",
            permalink=f"https://example.org/p/{first}",
            received_at=now,
            category=Category.LEAD,
            state=ItemState.OPEN,
            suggested_reply=f"Hi {first}",
            lead_id=lead.id,
            updated_at=now,
            **base,
        )
    )
    contact = f"{email} or {phone}"
    handover = tx.insert(
        ConciergeHandover(
            id=nid(),
            reason="price",
            language=Language.EN,
            contact=contact,
            untrusted_message=f"please call {first}",
            consent_version="v1",
            consent_at=now,
            **base,
        )
    )
    adc = tx.insert(
        AdConsent(
            id=nid(), person_id=person.id, evidence=f"{first} agreed by mail", given_at=now, recorded_by=user_id, **base
        )
    )
    out = {
        "person": person,
        "touch": touch,
        "lead": lead,
        "message": msg,
        "sent": sent,
        "consent": consent,
        "recipient": rec,
        "candidate": cand,
        "send": send,
        "subscriber": sub,
        "item": item,
        "handover": handover,
        "ad_consent": adc,
    }
    if full:  # rows whose foreign keys point at records this seed does not build: memory backend only
        enrol = tx.insert(
            NurtureEnrolment(
                id=nid(), lead_id=lead.id, person_id=person.id, sequence_id=nid(), due_at=now, updated_at=now, **base
            )
        )
        grant = tx.insert(
            ProofGrant(
                id=nid(),
                consent_id=consent.id,
                person_id=person.id,
                deal_id=nid(),
                uses=[Use.NAME],
                name_shown=f"{first} L.",
                recorded_by=user_id,
                **base,
            )
        )
        mat = tx.insert(
            ProofMaterial(
                id=nid(),
                kind="quote",
                grant_id=grant.id,
                consent_id=consent.id,
                person_id=person.id,
                deal_id=grant.deal_id,
                source_id=nid(),
                span_start=0,
                span_end=5,
                text=f"great work {first}",
                text_sha256=SHA,
                **base,
            )
        )
        piece = tx.insert(
            ProofPiece(
                id=nid(),
                kind="quote_card",
                deal_id=grant.deal_id,
                person_id=person.id,
                consent_id=consent.id,
                material_ids=[mat.id],
                body=f"Great work, says {first}",
                card={"name": first},
                **base,
            )
        )
        out.update(enrolment=enrol, grant=grant, material=mat, piece=piece)
    return out
