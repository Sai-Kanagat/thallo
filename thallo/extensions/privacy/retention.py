"""Retention: a period per kind of personal data, and a job that lists and then pseudonymises what expired.

Rules this module holds:
- A kind with no period is never expired. Nothing is assumed. A period is 30 to 3650 days.
- Setting a period is human-only (`require_human`). The newest row for a kind is in force; rows are never
  changed (insert-only table). Running the job needs no person: it only does what a person's setting
  already says, with the same pseudonymising rules as an erasure (`coverage.RULES`), on the injected clock.
- No route runs the job and nothing schedules it. `Retention.expired()` is the list step (the API shows it);
  `Retention.run()` is the run step, for a worker to call when the lead wires one up.
- Each run writes one `erasure_log` row per kind that had anything to erase: counts and a hash of the rows,
  no subject, no approver.

What "expired" means, per kind (a choice on record, easy to change here):
  message                 a message created more than `days` ago: body cleared, a draft discarded, the
                          send ledger's recipient replaced
  engage_item             an inbox item received more than `days` ago: author, text and link cleared
  newsletter_subscriber   a subscription ended more than `days` ago (unsubscribed_at): the address replaced
  lead                    a person whose every lead is parked or lost, with the latest activity (a lead,
                          touch or message) more than `days` ago, no live subscription and no active
                          sequence: the whole person is pseudonymised as in an erasure. A won customer is
                          never expired here: how long to keep customer records is the client's
                          accounting and legal question, not a default.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from thallo.contracts.actors import Actor, HumanActor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import HumanOnlyAction, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Lead, Message, Person, Touch
from thallo.contracts.states import LeadState
from thallo.engage.records import EngageItem
from thallo.extensions.newsletter.records import NewsletterSubscriber
from thallo.extensions.privacy import coverage
from thallo.extensions.privacy.erasure import Plan, PrivacyError, apply, plan_for
from thallo.extensions.privacy.records import MAX_DAYS, MIN_DAYS, DataKind, ErasureLog, Origin, RetentionPolicy
from thallo.nurture.records import EnrolmentState, NurtureEnrolment

ROLES = {UserRole.OPERATOR, UserRole.FOUNDER}
_DONE_LEADS = {LeadState.PARKED, LeadState.LOST}


@dataclass(frozen=True)
class Expired:
    kind: DataKind
    days: int
    cutoff: datetime
    counts: dict[str, int]


@dataclass
class Retention:
    tx: Any
    tenant_id: str
    clock: Clock

    def _human(self, actor: Actor, verifier: SessionVerifier) -> HumanActor:
        human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        if user is None or user.role not in ROLES:
            raise PrivacyError("not_allowed", "this person may not do that for this client")
        return human

    # ------------------------------------------------------------------ periods
    def periods(self) -> dict[DataKind, RetentionPolicy]:
        out: dict[DataKind, RetentionPolicy] = {}
        for r in sorted(self.tx.list_all(RetentionPolicy), key=lambda r: (r.set_at, r.id)):
            out[r.data_kind] = r
        return out

    def set_period(self, kind: DataKind, days: int, *, actor: Actor, verifier: SessionVerifier) -> RetentionPolicy:
        human = self._human(actor, verifier)
        if isinstance(days, bool) or not isinstance(days, int) or not MIN_DAYS <= days <= MAX_DAYS:
            raise PrivacyError("bad_days", f"a retention period is {MIN_DAYS} to {MAX_DAYS} whole days")
        now = self.clock.now()
        return self.tx.insert(RetentionPolicy(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                                              data_kind=DataKind(kind), days=days, set_by=human.id, set_at=now))

    # ------------------------------------------------------------------ what expired
    def _plan(self, kind: DataKind, cutoff: datetime) -> Plan:
        now = self.clock.now()
        tx = self.tx
        if kind is DataKind.MESSAGE:
            scope = coverage.Scope(tx=tx, now=now, message_ids={m.id for m in tx.list_all(Message)
                                                                 if m.created_at < cutoff})
            return plan_for(scope, ("message", "lead_message_send"))
        if kind is DataKind.ENGAGE_ITEM:
            scope = coverage.Scope(tx=tx, now=now, engage_ids={e.id for e in tx.list_all(EngageItem)
                                                                 if e.received_at < cutoff})
            return plan_for(scope, ("engage_item",))
        if kind is DataKind.NEWSLETTER_SUBSCRIBER:
            scope = coverage.Scope(tx=tx, now=now, subscriber_ids={
                s.id for s in tx.list_all(NewsletterSubscriber)
                if s.unsubscribed_at is not None and s.unsubscribed_at < cutoff})
            return plan_for(scope, ("newsletter_subscriber", "newsletter_delivery"))
        return plan_for(coverage.Scope.for_persons(tx, now, self._idle_people(cutoff)))

    def _idle_people(self, cutoff: datetime) -> set[str]:
        tx = self.tx
        leads: dict[str, list[Lead]] = {}
        for lead in tx.list_all(Lead):
            leads.setdefault(lead.person_id, []).append(lead)
        last: dict[str, datetime] = {}

        def seen(pid: str | None, at: datetime | None) -> None:
            if pid is not None and at is not None:
                last[pid] = max(last.get(pid, at), at)

        for p in tx.list_all(Person):
            seen(p.id, p.created_at)
        for pid, rows in leads.items():
            for lead in rows:
                for at in (lead.created_at, lead.heat_updated_at, lead.first_response_at):
                    seen(pid, at)
        for t in tx.list_all(Touch):
            seen(t.person_id, t.occurred_at)
        for m in tx.list_all(Message):
            seen(m.person_id, m.created_at)
            seen(m.person_id, m.sent_at)
        live_sub = {s.person_id for s in tx.list_all(NewsletterSubscriber) if s.unsubscribed_at is None}
        active = {e.person_id for e in tx.list_all(NurtureEnrolment) if e.state is EnrolmentState.ACTIVE}
        return {pid for pid, rows in leads.items()
                if all(x.state in _DONE_LEADS for x in rows) and last.get(pid, cutoff) < cutoff
                and pid not in live_sub and pid not in active}

    def expired(self) -> list[Expired]:
        """The list step: per kind with a period, the rows that still hold data and are past it."""
        now, out = self.clock.now(), []
        for kind, policy in sorted(self.periods().items(), key=lambda kv: kv[0].value):
            cutoff = now - timedelta(days=policy.days)
            plan = self._plan(kind, cutoff)
            if not plan.empty:
                out.append(Expired(kind, policy.days, cutoff, plan.counts))
        return out

    # ------------------------------------------------------------------ the job
    def run(self) -> list[ErasureLog]:
        """The run step: list, then pseudonymise, then log. Safe to run twice: the second finds nothing."""
        now, logs = self.clock.now(), []
        for item in self.expired():
            plan = self._plan(item.kind, item.cutoff)
            apply(self.tx, self.clock, self.tenant_id, plan)
            logs.append(self.tx.insert(ErasureLog(
                id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, origin=Origin.RETENTION,
                data_kind=item.kind, counts=plan.counts, content_sha256=plan.digest(f"retention:{item.kind.value}"),
                erased_at=now)))
        return logs


def run_retention(tx: Any, tenant_id: str, clock: Clock) -> list[ErasureLog]:
    """The job function for a worker: one tenant, one pass. Nothing calls it yet."""
    return Retention(tx, tenant_id, clock).run()


__all__ = ["Expired", "Retention", "run_retention"]
