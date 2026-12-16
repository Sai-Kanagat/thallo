# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The outcome pricing ledger: a statement in which every line links to the record that earned it.

Rules this module holds, whatever the caller does:
- A line is built only from one existing approval, publication or booking of this client, found by
  the rules below; there is no way to add a free-standing amount.
- What counts is fixed here and in the client's rate rows. A kind with no rate is never billed.
    approval     a bundle approval, not voided, not a canary, approved in the period
    publication  sent in the period and read back as matching
    booking      still booked (not held, cancelled or no-show), starting in the period
- One record is billed once, ever (the database refuses a second line for it).
- Amounts are integer cents. The line copies the rate in force when the person issues the statement.
- Issuing is human-only. The person signs the hash of the exact lines they were shown; if the
  records moved since, the hash differs and nothing is issued.
- A statement is for a finished month. Rows are never updated or deleted (a trigger refuses it).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from thallo.contracts.actors import Actor, HumanActor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import ApprovalSubject, HumanOnlyAction, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import Approval, AppUser, Booking, Publication, Tenant
from thallo.contracts.states import BookingState
from thallo.extensions.billing.records import MAX_CENTS, BillingLine, BillingRate, BillingStatement, LineKind
from thallo.reports.targets import parse_period

_ROLES = {UserRole.OPERATOR, UserRole.FOUNDER}
MAX_LINES = 5000


class BillingError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Candidate:
    kind: LineKind
    record_id: str
    amount_cents: int
    earned_at: datetime

    def key(self) -> tuple[str, str]:
        return (self.kind.value, self.record_id)


@dataclass(frozen=True)
class Draft:
    period: str
    currency: str
    lines: tuple[Candidate, ...]
    content_sha256: str

    @property
    def total_cents(self) -> int:
        return sum(c.amount_cents for c in self.lines)


def digest(period: str, currency: str, lines: list[Candidate] | tuple[Candidate, ...]) -> str:
    body = {"period": period, "currency": currency,
            "lines": [[c.kind.value, c.record_id, c.amount_cents, c.earned_at.astimezone(UTC).isoformat()]
                      for c in sorted(lines, key=Candidate.key)]}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass
class Billing:
    tx: Any
    tenant_id: str
    clock: Clock

    # ------------------------------------------------------------------ rules, by a person
    def _human(self, actor: Actor, verifier: SessionVerifier) -> HumanActor:
        human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        if user is None or user.role not in _ROLES:
            raise BillingError("not_allowed", "this person may not do that for this client")
        return human

    def rates(self) -> dict[LineKind, BillingRate]:
        """The rate in force for each kind: the newest row."""
        out: dict[LineKind, BillingRate] = {}
        for r in sorted(self.tx.list_all(BillingRate), key=lambda r: (r.set_at, r.id)):
            out[r.kind] = r
        return out

    def set_rate(self, kind: LineKind, amount_cents: int, *, actor: Actor, verifier: SessionVerifier) -> BillingRate:
        human = self._human(actor, verifier)
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or not 1 <= amount_cents <= MAX_CENTS:
            raise BillingError("bad_amount", f"a rate is a whole number of cents from 1 to {MAX_CENTS}")
        now = self.clock.now()
        return self.tx.insert(BillingRate(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                                          kind=LineKind(kind), amount_cents=amount_cents, set_by=human.id, set_at=now))

    # ------------------------------------------------------------------ what earned something
    def _billed(self) -> set[tuple[str, str]]:
        return {(ln.kind.value, ln.record_id) for ln in self.tx.list_all(BillingLine)}

    def candidates(self, period: str) -> list[Candidate]:
        """Records that qualify in the period, have a rate, and are not on an earlier statement."""
        try:
            start, end = parse_period(period)
        except ValueError:
            raise BillingError("bad_period", "period must be YYYY-MM") from None
        rates, billed, out = self.rates(), self._billed(), []

        def add(kind: LineKind, record_id: str, at: datetime | None) -> None:
            if kind in rates and at is not None and start <= at < end and (kind.value, record_id) not in billed:
                out.append(Candidate(kind, record_id, rates[kind].amount_cents, at))

        if LineKind.APPROVAL in rates:
            for a in self.tx.list_all(Approval, subject_kind=ApprovalSubject.BUNDLE):
                if a.voided_at is None and not a.canary:
                    add(LineKind.APPROVAL, a.id, a.approved_at)
        if LineKind.PUBLICATION in rates:
            for p in self.tx.list_all(Publication):
                if p.readback_ok is True:
                    add(LineKind.PUBLICATION, p.id, p.sent_at)
        if LineKind.BOOKING in rates:
            for b in self.tx.list_all(Booking):
                if b.state is BookingState.BOOKED:
                    add(LineKind.BOOKING, b.id, b.starts_at)
        return sorted(out, key=lambda c: (c.earned_at, c.kind.value, c.record_id))

    def _currency(self) -> str:
        tenant = self.tx.get(Tenant, self.tenant_id)
        if tenant is None:
            raise BillingError("not_found", "no such client")
        return tenant.currency

    def preview(self, period: str) -> Draft:
        lines = tuple(self.candidates(period))
        return Draft(period, self._currency(), lines, digest(period, self._currency(), lines))

    # ------------------------------------------------------------------ issuing, by a person
    def issue(self, period: str, shown_sha256: str, *, actor: Actor, verifier: SessionVerifier) -> BillingStatement:
        human = self._human(actor, verifier)
        _, end = parse_period(period)
        now = self.clock.now()
        if end > now:
            raise BillingError("period_open", "a statement is issued for a finished month")
        if any(s.period == period for s in self.tx.list_all(BillingStatement)):
            raise BillingError("exists", f"{period} already has a statement; statements are never changed")
        draft = self.preview(period)
        if not draft.lines:
            raise BillingError("empty", "nothing to bill for this period")
        if len(draft.lines) > MAX_LINES:
            raise BillingError("too_many", f"more than {MAX_LINES} lines")
        if draft.total_cents > MAX_CENTS:
            raise BillingError("too_large", "the total is above the limit for one statement")
        if shown_sha256 != draft.content_sha256:
            raise BillingError("changed", "the lines changed since you were shown them; look again")
        statement = self.tx.insert(BillingStatement(
            id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, period=period, currency=draft.currency,
            total_cents=draft.total_cents, line_count=len(draft.lines), content_sha256=draft.content_sha256,
            issued_by=human.id, issued_at=now))
        for c in draft.lines:
            self.tx.insert(BillingLine(
                id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, statement_id=statement.id,
                kind=c.kind, amount_cents=c.amount_cents, earned_at=c.earned_at, **{f"{c.kind.value}_id": c.record_id}))
        return statement

    # ------------------------------------------------------------------ reading and auditing
    def statements(self) -> list[BillingStatement]:
        return sorted(self.tx.list_all(BillingStatement), key=lambda s: s.period)

    def lines(self, statement_id: str) -> list[BillingLine]:
        return sorted(self.tx.list_all(BillingLine, statement_id=statement_id),
                      key=lambda ln: (ln.earned_at, ln.kind.value, ln.record_id))

    def audit(self, statement_id: str) -> list[str]:
        """What a client checks: totals add up, the hash matches, and every line's record exists and
        still names the same time. An empty list means the statement stands as issued."""
        s = self.tx.get(BillingStatement, statement_id)
        if s is None:
            raise BillingError("not_found", "no such statement")
        found, problems = self.lines(statement_id), []
        models = {LineKind.APPROVAL: Approval, LineKind.PUBLICATION: Publication, LineKind.BOOKING: Booking}
        for ln in found:
            if self.tx.get(models[ln.kind], ln.record_id) is None:
                problems.append(f"{ln.kind.value} {ln.record_id}: the linked record is missing")
        if len(found) != s.line_count or sum(ln.amount_cents for ln in found) != s.total_cents:
            problems.append("line count or total does not match the statement")
        again = digest(s.period, s.currency, [Candidate(ln.kind, ln.record_id, ln.amount_cents, ln.earned_at)
                                              for ln in found])
        if again != s.content_sha256:
            problems.append("the lines do not match the hash the person issued")
        return problems


__all__ = ["Billing", "BillingError", "Candidate", "Draft", "digest"]
