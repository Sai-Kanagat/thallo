from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from api.app import create_app
from api.context import CSRF_HEADER
from api.morning import router
from tests.wp09_api.conftest import pg_urls, world  # noqa: F401
from thallo.contracts.enums import (
    ApprovalMethod,
    ApprovalSubject,
    CampaignRole,
    Language,
    MetricDay,
    OutcomeKind,
    TouchKind,
)
from thallo.contracts.ids import new_id
from thallo.contracts.models import (
    Ad,
    Approval,
    Campaign,
    Deal,
    Lead,
    MetricSnapshot,
    Outcome,
    Person,
    Publication,
    SpendSnapshot,
    Touch,
)
from thallo.contracts.states import LeadState
from thallo.reports.morning import build


def _id(w):  # noqa: ANN001, ANN201
    w.clock.advance(seconds=1)
    return new_id(w.clock)


def _seed_paid_rows(w, shop):  # noqa: ANN001, ANN201
    now = w.clock.now()
    t = shop.tenant.id
    with w.svc.backend.tenant(t) as tx:
        paid = tx.insert(Campaign(id=_id(w), created_at=now, tenant_id=t, platform="meta", name="Spring",
                                  role=CampaignRole.LOCAL_SOCIAL))
        ad = tx.insert(Ad(id=_id(w), created_at=now, tenant_id=t, campaign_id=paid.id, platform="meta"))
        tx.insert(SpendSnapshot(id=_id(w), created_at=now, tenant_id=t, campaign_id=paid.id, ad_id=ad.id,
                                day=now.date(), spend=Decimal("120.00"), pulled_at=now))
        person = tx.insert(Person(id=_id(w), created_at=now, tenant_id=t, display_name="A customer",
                                  language=Language.IT))
        touch = tx.insert(Touch(id=_id(w), created_at=now, tenant_id=t, kind=TouchKind.FORM,
                                person_id=person.id, ad_id=ad.id, occurred_at=now))
        won = tx.insert(Lead(id=_id(w), created_at=now, tenant_id=t, person_id=person.id,
                             first_touch_id=touch.id, owner_id=shop.founder.id, state=LeadState.WON))
        deal = tx.insert(Deal(id=_id(w), created_at=now, tenant_id=t, lead_id=won.id))
        tx.insert(Outcome(id=_id(w), created_at=now, tenant_id=t, deal_id=deal.id, kind=OutcomeKind.WON,
                          recorded_by=shop.founder.id, occurred_at=now))

        leaking = tx.insert(Campaign(id=_id(w), created_at=now, tenant_id=t, platform="meta", name="No enquiries",
                                     role=CampaignRole.LOCAL_SOCIAL))
        tx.insert(SpendSnapshot(id=_id(w), created_at=now, tenant_id=t, campaign_id=leaking.id, day=now.date(),
                                spend=Decimal("25.00"), pulled_at=now))

        unanswered_person = tx.insert(Person(id=_id(w), created_at=now, tenant_id=t, display_name="Another person"))
        tx.insert(Lead(id=_id(w), created_at=now, tenant_id=t, person_id=unanswered_person.id,
                       owner_id=None, first_response_at=None))


def _client(w):  # noqa: ANN001, ANN201
    app = create_app(w.svc)
    app.include_router(router)
    return TestClient(app, base_url="https://testserver")


def _login(client, w, email, tenant_id):  # noqa: ANN001, ANN201
    csrf = client.get("/api/session").json()["csrf_token"]
    response = client.post("/api/auth/request-code", json={"email": email}, headers={CSRF_HEADER: csrf})
    assert response.status_code == 202
    response = client.post("/api/auth/verify", json={"email": email, "code": w.sender.codes[email]},
                           headers={CSRF_HEADER: csrf})
    assert response.status_code == 200
    csrf = response.json()["csrf_token"]
    response = client.post("/api/auth/tenant", json={"tenant_id": tenant_id}, headers={CSRF_HEADER: csrf})
    assert response.status_code == 200
    return response.json()["csrf_token"]


def test_report_uses_tenant_rows_for_spend_customers_and_waiting(world):  # noqa: F811
    w = world
    _seed_paid_rows(w, w.a)
    with w.svc.backend.tenant(w.a.tenant.id) as tx:
        data = build(tx, w.clock.now(), w.a.tenant.id)
    assert data["business"] == w.a.tenant.name
    assert data["cost_per_customer"] == [{
        "channel": "meta", "spend": "145.00", "won_customers": 1, "cost_per_customer": "145.00",
        "currency": "EUR", "window_days": 30,
        "attribution": "first touch through an ad to its campaign platform",
    }]
    assert [row["campaign"] for row in data["leaks"]] == ["No enquiries"]
    assert data["unanswered_leads"] == 1
    assert next(row for row in data["waiting"] if row["kind"] == "unanswered_lead")["owner"] == "Unassigned"
    assert data["quote_tracking"] == {"available": False, "expired_quotes": None}
    assert data["outbound"] == []


def test_morning_api_is_authenticated_role_checked_and_tenant_scoped(world):  # noqa: F811
    w = world
    _seed_paid_rows(w, w.a)
    _seed_paid_rows(w, w.b)
    client = _client(w)
    assert client.get("/api/morning").status_code == 401
    staff = _client(w)
    _login(staff, w, w.a.staff_email, w.a.tenant.id)
    assert staff.get("/api/morning").status_code == 403

    client = _client(w)
    _login(client, w, w.a.founder_email, w.a.tenant.id)
    response = client.get("/api/morning")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["business"] == w.a.tenant.name
    assert len(body["cost_per_customer"]) == 1
    assert body["unanswered_leads"] == 1
    assert body["quote_tracking"]["available"] is False


def test_report_excludes_spend_outside_30_day_window(world):  # noqa: F811
    w = world
    _seed_paid_rows(w, w.a)
    with w.svc.backend.tenant(w.a.tenant.id) as tx:
        old_campaign = tx.insert(Campaign(id=_id(w), created_at=w.clock.now(), tenant_id=w.a.tenant.id,
                                          platform="search", name="Old", role=CampaignRole.HIGH_INTENT_SEARCH))
        tx.insert(SpendSnapshot(id=_id(w), created_at=w.clock.now(), tenant_id=w.a.tenant.id,
                                campaign_id=old_campaign.id, day=(w.clock.now() - timedelta(days=31)).date(),
                                spend=Decimal("999.00"), pulled_at=w.clock.now()))
        data = build(tx, w.clock.now(), w.a.tenant.id)
    assert {row["channel"] for row in data["cost_per_customer"]} == {"meta"}
    assert {row["campaign"] for row in data["leaks"]} == {"No enquiries"}


def test_report_shows_yesterday_publication_with_returned_metrics(world):  # noqa: F811
    w = world
    w.clock.advance(days=1)
    now = w.clock.now()
    sent = now - timedelta(hours=12)
    t = w.a.tenant.id
    with w.svc.backend.tenant(t) as tx:
        approval = tx.insert(Approval(id=_id(w), created_at=now, tenant_id=t,
                                      subject_kind=ApprovalSubject.BUNDLE, subject_id=w.a.bundle_id,
                                      content_hash=hashlib.sha256(b"approved").hexdigest(),
                                      approver_id=w.a.founder.id, method=ApprovalMethod.PER_BUNDLE,
                                      approved_at=now - timedelta(days=1), expires_at=now + timedelta(days=1)))
        publication = tx.insert(Publication(id=_id(w), created_at=now, tenant_id=t, variant_id=w.a.variant_id,
                                            approval_id=approval.id, idempotency_key="wp47-pub",
                                            content_sha256=hashlib.sha256(b"published").hexdigest(), sent_at=sent))
        tx.insert(MetricSnapshot(id=_id(w), created_at=now, tenant_id=t, publication_id=publication.id,
                                 day=MetricDay.D2, metrics={"impressions": 47}, missing=["clicks"],
                                 pulled_at=now))
        data = build(tx, now, t)
    assert data["report_day"] == sent.date().isoformat()
    assert len(data["outbound"]) == 1
    assert data["outbound"][0]["metrics"] == {"impressions": 47}
    assert data["outbound"][0]["missing_metrics"] == ["clicks"]
