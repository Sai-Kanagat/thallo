"""Erasure on a data subject's request: find, show, a person approves, pseudonymise, keep the proof.

Rules this module holds, whatever the caller does:
- A subject is an email address or a phone number. It is normalised the way the lead desk does, and it is
  never stored: the request and the log keep only a salted SHA-256 of it (see `subject_hash`), the
  count of rows per table, and a hash of the exact rows. It is never put in an error, an audit payload
  or a log line. The approver types it again, which proves they approve the request they were shown.
- Requesting and approving are human-only and need a live session (`require_human`). The same person may
  do both: a small client has one founder, so the check is the live session and the exact rows, not
  a second head. The API classifies both routes HUMAN.
- The approver signs the hash of the rows they were shown, as `Billing.issue` does. If the rows moved
  since the request (new messages arrived), nothing is erased and the request is made again.
- Erasure pseudonymises in place and never deletes, for the reason given in `coverage.py`. What each rule
  does to each table is data there, and a test fails when a tenant table is in none of its three lists.
- A request is pending until an `erasure_log` row names it. Neither table has a mutable state column and
  the app role cannot update or delete either.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from thallo.contracts.actors import Actor, HumanActor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import HumanOnlyAction, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Consent, Lead, Person
from thallo.extensions.newsletter.records import NewsletterSubscriber
from thallo.extensions.privacy import coverage
from thallo.extensions.privacy.records import ErasureLog, ErasureRequest, Origin, SubjectKind
from thallo.extensions.proof.service import Proof
from thallo.leads.desk import norm_email, norm_phone
from thallo.leads.records import ConsentRecipient, ContactCandidate, LeadMessageSend

ROLES = {UserRole.OPERATOR, UserRole.FOUNDER}
SALT = "thallo-erasure-v1"


class PrivacyError(Exception):
    """`code` is fixed; the message never holds the identifier."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Subject:
    kind: SubjectKind
    value: str  # normalised; never stored
    sha256: str


def normalise(kind: SubjectKind, value: str) -> str:
    out = norm_email(value) if kind is SubjectKind.EMAIL else norm_phone(value)
    if out is None:
        raise PrivacyError("bad_subject", f"that is not a usable {SubjectKind(kind).value}")
    return out


def subject_hash(tenant_id: str, kind: SubjectKind, value: str) -> str:
    """Salted with the tenant, so one client's log cannot be matched against another's. Not keyed: anyone who
    can guess the identifier can confirm it against the hash. See the migration header."""
    return hashlib.sha256(f"{SALT}\0{tenant_id}\0{SubjectKind(kind).value}\0{value}".encode()).hexdigest()


@dataclass
class Plan:
    """The rows that still hold the subject's data, and what would change in each."""

    scope: coverage.Scope
    changes: list[tuple[str, Any, dict[str, Any]]]  # (table, row, fields)

    @property
    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for table, _, _ in self.changes:
            out[table] = out.get(table, 0) + 1
        return dict(sorted(out.items()))

    def digest(self, salt: str) -> str:
        pairs = sorted((t, r.id, sorted(f)) for t, r, f in self.changes)
        return hashlib.sha256(json.dumps([salt, pairs], separators=(",", ":")).encode()).hexdigest()

    @property
    def empty(self) -> bool:
        return not self.changes


def plan_for(scope: coverage.Scope, tables: tuple[str, ...] | None = None) -> Plan:
    """Rows in `tables` (all rules by default) that still differ from their erased form. Idempotent: a second
    plan after an erasure is empty."""
    changes: list[tuple[str, Any, dict[str, Any]]] = []
    for name, rule in coverage.RULES.items():
        if tables is not None and name not in tables:
            continue
        for row in rule.rows(scope):
            diff = {k: v for k, v in rule.blank(row, scope).items() if getattr(row, k) != v}
            if diff:
                changes.append((name, row, diff))
    return Plan(scope, changes)


def apply(tx: Any, clock: Clock, tenant_id: str, plan: Plan) -> int:
    """Write the plan, then let the proof sweep withdraw and flag anything resting on a withdrawn consent.
    Returns the number of public proof pieces a person must still take down."""
    for _, row, fields in plan.changes:
        tx.update(type(row), row.id, **fields)
    return Proof(tx, tenant_id, clock).sweep()["live_flags"]


@dataclass
class Preview:
    subject_sha256: str
    counts: dict[str, int]
    preview_sha256: str
    people: int
    gaps: dict[str, str]


@dataclass
class Erased:
    log: ErasureLog
    live_proof_pieces: int


@dataclass
class Erasure:
    tx: Any
    tenant_id: str
    clock: Clock

    def _human(self, actor: Actor, verifier: SessionVerifier) -> HumanActor:
        human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        if user is None or user.role not in ROLES:
            raise PrivacyError("not_allowed", "this person may not do that for this client")
        return human

    # ------------------------------------------------------------------ finding the subject
    def subject(self, kind: SubjectKind, value: str) -> Subject:
        kind = SubjectKind(kind)
        v = normalise(kind, value)
        return Subject(kind, v, subject_hash(self.tenant_id, kind, v))

    def _person_ids(self, s: Subject) -> set[str]:
        """People whose own field matches, plus people reached through a recipient string that matches
        (a consent, a subscription, a contact candidate, a send)."""
        norm = norm_email if s.kind is SubjectKind.EMAIL else norm_phone
        field = "email" if s.kind is SubjectKind.EMAIL else "phone"
        ids = {p.id for p in self.tx.list_all(Person) if norm(getattr(p, field)) == s.value}
        for r in self.tx.list_all(NewsletterSubscriber):
            if s.kind is SubjectKind.EMAIL and norm(r.recipient) == s.value:
                ids.add(r.person_id)
        consent_person = {c.id: c.person_id for c in self.tx.list_all(Consent) if c.person_id}
        for c in self.tx.list_all(ConsentRecipient):
            if norm(c.recipient) == s.value and c.consent_id in consent_person:
                ids.add(consent_person[c.consent_id])
        lead_person = {x.id: x.person_id for x in self.tx.list_all(Lead)}
        for cand in self.tx.list_all(ContactCandidate):
            if norm(cand.value) == s.value and cand.lead_id in lead_person:
                ids.add(lead_person[cand.lead_id])
        sends = {r.id for r in self.tx.list_all(LeadMessageSend) if norm(r.recipient) == s.value}
        if sends:
            from thallo.contracts.models import Message
            ids |= {m.person_id for m in self.tx.list_all(Message) if m.id in sends}
        return ids

    def plan(self, s: Subject) -> Plan:
        scope = coverage.Scope.for_persons(self.tx, self.clock.now(), self._person_ids(s), kind=s.kind, value=s.value)
        return plan_for(scope)

    def preview(self, kind: SubjectKind, value: str) -> Preview:
        s = self.subject(kind, value)
        p = self.plan(s)
        return Preview(s.sha256, p.counts, p.digest(s.sha256), len(p.scope.person_ids), dict(coverage.GAPS))

    # ------------------------------------------------------------------ request, then approval
    def request(self, kind: SubjectKind, value: str, *, actor: Actor, verifier: SessionVerifier) -> ErasureRequest:
        human = self._human(actor, verifier)
        s = self.subject(kind, value)
        p = self.plan(s)
        if p.empty:
            raise PrivacyError("nothing_found", "no records hold that identifier")
        now = self.clock.now()
        return self.tx.insert(ErasureRequest(
            id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, subject_kind=s.kind,
            subject_sha256=s.sha256, preview_sha256=p.digest(s.sha256), counts=p.counts, requested_by=human.id,
            requested_at=now))

    def requests(self) -> list[tuple[ErasureRequest, ErasureLog | None]]:
        done = {x.request_id: x for x in self.tx.list_all(ErasureLog) if x.request_id}
        rows = sorted(self.tx.list_all(ErasureRequest), key=lambda r: (r.requested_at, r.id), reverse=True)
        return [(r, done.get(r.id)) for r in rows]

    def log(self) -> list[ErasureLog]:
        return sorted(self.tx.list_all(ErasureLog), key=lambda x: (x.erased_at, x.id), reverse=True)

    def approve(self, request_id: str, kind: SubjectKind, value: str, shown_sha256: str, *, actor: Actor,
                verifier: SessionVerifier) -> Erased:
        human = self._human(actor, verifier)
        req = self.tx.get(ErasureRequest, request_id)
        if req is None:
            raise PrivacyError("not_found", "no such request")
        if any(x.request_id == req.id for x in self.tx.list_all(ErasureLog)):
            raise PrivacyError("done", "this request was already approved")
        s = self.subject(kind, value)
        if s.sha256 != req.subject_sha256:
            raise PrivacyError("wrong_subject", "that identifier is not the one this request was made for")
        p = self.plan(s)
        digest = p.digest(s.sha256)
        if shown_sha256 != digest or req.preview_sha256 != digest:
            raise PrivacyError("changed", "the records changed since this was shown; make the request again")
        live = apply(self.tx, self.clock, self.tenant_id, p)
        now = self.clock.now()
        log = self.tx.insert(ErasureLog(
            id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, origin=Origin.REQUEST,
            request_id=req.id, subject_kind=s.kind, subject_sha256=s.sha256, counts=p.counts,
            content_sha256=digest, approved_by=human.id, erased_at=now))
        return Erased(log, live)


__all__ = ["Erased", "Erasure", "Plan", "PrivacyError", "Preview", "Subject", "apply", "normalise", "plan_for",
           "subject_hash"]
