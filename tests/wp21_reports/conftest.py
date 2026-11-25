"""WP-21 fixtures. Reuses WP-09's two-tenant wd: every test that takes `wd` runs in memory
and on Postgres as the per-run app role (the Postgres half needs DATABASE_URL, as in scripts/ci.sh).
No keys, no network."""
from __future__ import annotations

import hashlib
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from tests.wp09_api.conftest import pg_urls, world  # noqa: F401
from thallo.contracts.actors import HumanActor
from thallo.contracts.enums import (
    ApprovalMethod,
    ApprovalSubject,
    CampaignRole,
    Capability,
    Language,
    OutcomeKind,
    TouchKind,
    UserRole,
)
from thallo.contracts.ids import new_id
from thallo.contracts.models import (
    Ad,
    Approval,
    AppUser,
    Campaign,
    CostEntry,
    Deal,
    Lead,
    Outcome,
    Person,
    SpendSnapshot,
    Tenant,
    Touch,
)
from thallo.trust.records import AuditSentence, AuditVerdict

LIVE = "live-wp21"


class Verifier:
    def __init__(self, live: set[str] | None = None) -> None:
        self.live = {LIVE} if live is None else live

    def is_live_human_session(self, actor: HumanActor) -> bool:
        return actor.session_id in self.live


def human(shop, session: str = LIVE) -> HumanActor:  # noqa: ANN001
    return HumanActor(id=shop.founder.id, tenant_id=shop.tenant.id, session_id=session)


def tx_of(wd, shop):  # noqa: ANN001, ANN201
    return wd.svc.backend.tenant(shop.tenant.id)


def nid(wd) -> str:  # noqa: ANN001
    wd.clock.advance(seconds=1)
    return new_id(wd.clock)


def add_cost(tx, wd, shop, eur: str, when=None) -> None:  # noqa: ANN001
    tx.insert(CostEntry(id=nid(wd), created_at=wd.clock.now(), tenant_id=shop.tenant.id,
                        capability=Capability.TEXT, provider="mock", cost_eur=Decimal(eur), run_ref=f"r-{nid(wd)}",
                        occurred_at=when or wd.clock.now()))


def add_sentences(tx, wd, shop, total: int, wrong: int = 0) -> None:  # noqa: ANN001
    for i in range(total):
        week = date(2026, 1, 5) + timedelta(days=7 * (i // 20))
        tx.insert(AuditSentence(id=nid(wd), created_at=wd.clock.now(), tenant_id=shop.tenant.id,
                                week_start=week, position=i % 20 + 1, variant_id=shop.variant_id,
                                sentence=f"Sentence {i}.",
                                verdict=AuditVerdict.WRONG if i < wrong else AuditVerdict.CORRECT,
                                checked_by=shop.founder.id, checked_at=wd.clock.now()))


def add_approvals(tx, wd, shop, n: int, seconds: float | None) -> None:  # noqa: ANN001
    for _ in range(n):
        now = wd.clock.now()
        tx.insert(Approval(id=nid(wd), created_at=now, tenant_id=shop.tenant.id,
                           subject_kind=ApprovalSubject.BUNDLE, subject_id=shop.bundle_id,
                           content_hash=hashlib.sha256(b"x").hexdigest(), approver_id=shop.founder.id,
                           method=ApprovalMethod.PER_BUNDLE, seconds_on_screen=seconds, approved_at=now,
                           expires_at=now + timedelta(days=1)))


def add_lead(tx, wd, shop, *, ad_id: str | None = None, email: str | None = None) -> Lead:  # noqa: ANN001
    now = wd.clock.now()
    person = tx.insert(Person(id=nid(wd), created_at=now, tenant_id=shop.tenant.id,
                              display_name="Private Person", email=email, language=Language.IT))
    touch = tx.insert(Touch(id=nid(wd), created_at=now, tenant_id=shop.tenant.id, kind=TouchKind.FORM,
                            person_id=person.id, ad_id=ad_id, occurred_at=now))
    return tx.insert(Lead(id=nid(wd), created_at=now, tenant_id=shop.tenant.id, person_id=person.id,
                          first_touch_id=touch.id))


def new_tenant(wd, name: str = "Gamma", currency: str = "EUR") -> Tenant:  # noqa: ANN001
    """An empty client in the same database, same operator as Alpha."""
    t = Tenant(id=nid(wd), created_at=wd.clock.now(), operator_id=wd.a.tenant.operator_id, name=name,
               currency=currency, slug=f"{name.lower()}-{nid(wd)[-6:]}", default_language=Language.IT, region_code="IT")
    if wd.kind == "memory":
        wd.svc.backend.add_tenant(t)
    else:
        from thallo.store import Database

        Database(wd.urls["app"], wd.clock, admin_url=wd.urls["admin"]).create_tenant(t)
    return t


def add_user(tx, wd, tenant, identity_id: str) -> AppUser:  # noqa: ANN001
    return tx.insert(AppUser(id=nid(wd), created_at=wd.clock.now(), tenant_id=tenant.id, identity_id=identity_id,
                             display_name="Founder", role=UserRole.FOUNDER))


def seed_ads(tx, wd, tenant, user, amounts: list, spend: str = "100") -> None:  # noqa: ANN001
    """One campaign and ad with `spend`, and one won deal from that ad per entry of `amounts` (None: no amount)."""
    now = wd.clock.now()
    camp = tx.insert(Campaign(id=nid(wd), created_at=now, tenant_id=tenant.id, platform="meta", name="c",
                              role=CampaignRole.LOCAL_SOCIAL))
    ad = tx.insert(Ad(id=nid(wd), created_at=now, campaign_id=camp.id, tenant_id=tenant.id, platform="meta"))
    tx.insert(SpendSnapshot(id=nid(wd), created_at=now, tenant_id=tenant.id, campaign_id=camp.id, ad_id=ad.id,
                            day=now.date(), spend=Decimal(spend), pulled_at=now))
    for amount in amounts:
        lead = add_lead(tx, wd, SimpleNamespace(tenant=tenant), ad_id=ad.id)
        deal = tx.insert(Deal(id=nid(wd), created_at=now, tenant_id=tenant.id, lead_id=lead.id,
                              value=Decimal("9999")))  # a deal value that must never be used as revenue
        tx.insert(Outcome(id=nid(wd), created_at=now, tenant_id=tenant.id, deal_id=deal.id, kind=OutcomeKind.WON,
                          amount=None if amount is None else Decimal(amount), recorded_by=user.id, occurred_at=now))
