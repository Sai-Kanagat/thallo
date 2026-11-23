"""Shared by the memory and Postgres tests. Invented data."""
from __future__ import annotations

from tests.wp18_measure.world import LeadSpec, Seeder
from thallo.contracts.enums import Channel, LossReason, OutcomeKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import Deal, Lead, Outcome, Person


def lose(tx, clock, user_id, reason=LossReason.PRICE):
    now, t = clock.now(), tx.tenant_id
    p = tx.insert(Person(id=new_id(clock), created_at=now, tenant_id=t))
    lead = tx.insert(Lead(id=new_id(clock), created_at=now, tenant_id=t, person_id=p.id))
    deal = tx.insert(Deal(id=new_id(clock), created_at=now, tenant_id=t, lead_id=lead.id))
    return tx.insert(Outcome(id=new_id(clock), created_at=now, tenant_id=t, deal_id=deal.id, kind=OutcomeKind.LOST,
                             loss_reason=reason, recorded_by=user_id, occurred_at=now))


def weak_channel(tx, clock, user_id, n=10, days=70):
    s = Seeder(tx, clock, user_id)
    for i in range(n):
        good = s.piece(pillar=None, channel=Channel.INSTAGRAM, days_ago=days + i)
        s.lead(good.id, LeadSpec(booked=True))
        s.lead(good.id, LeadSpec(booked=True))
        s.piece(pillar=None, channel=Channel.FACEBOOK, days_ago=days + i)
