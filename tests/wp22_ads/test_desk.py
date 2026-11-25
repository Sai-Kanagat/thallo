"""The whole desk through the real routes, in memory and on Postgres."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D

import pytest

from api.context import CSRF_HEADER
from thallo.ads import signing
from thallo.ads.desk import AdsDesk, AdsError
from thallo.ads.records import AdChange, AdOutcomeUpload
from thallo.contracts.actors import AgentActor, HumanActor, HumanOnlyViolation
from thallo.contracts.enums import TouchKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import (
    Ad,
    Approval,
    Booking,
    Campaign,
    GrowthModel,
    Lead,
    Person,
    RegionPolicy,
    SpendProposal,
    SpendSnapshot,
    Touch,
)
from thallo.contracts.states import AdState, SpendProposalState

HEAD = "date,campaign_id,currency,spend\n"


class App:
    def __init__(self, w):
        self.w = w
        self.c, csrf = w.login(w.a.founder_email, w.a.tenant.id)
        self.h = {CSRF_HEADER: csrf}

    def post(self, path, body=None, code=200):
        r = self.c.post(f"/api/ads{path}", json=body, headers=self.h)
        assert r.status_code == code, r.text
        return r.json()

    def csv(self, text, code=200, platform="meta"):
        r = self.c.post(f"/api/ads/spend/{platform}", content=text, headers=self.h)
        assert r.status_code == code, r.text
        return r.json()

    def get(self):
        return self.c.get("/api/ads").json()

    def tx(self):
        return self.w.svc.backend.tenant(self.w.a.tenant.id)

    def campaign(self, ext="111", name="Local"):
        x = self.post("/campaigns", {"platform": "meta", "name": name, "role": "local_social"})
        assert x["kind"] == "create_paused" and x["status"] == "open"
        self.post(f"/changes/{x['id']}/confirm", {"external_id": ext})
        return x["campaign_id"]

    def proposal(self, cid, to="20", code=200):
        return self.post(f"/campaigns/{cid}/proposals", {"to_daily": to, "reason": "Test"}, code)

    def sign(self, p, code=200):
        return self.post(f"/proposals/{p['id']}/sign", {"shown_sha256": p["sha256"]}, code)

    def live(self, cid, to="20"):
        p = self.proposal(cid, to)
        self.sign(p)
        x = self.post(f"/proposals/{p['id']}/apply")
        self.post(f"/changes/{x['id']}/confirm", {"live_daily": to})
        return p


@pytest.fixture
def app(world):  # noqa: F811
    return App(world)


def test_manual_flow_paused_signed_applied_verified(app):
    cid = app.campaign()
    with app.tx() as tx:
        x = tx.get(Campaign, cid)
        assert x.state is AdState.CREATED_PAUSED and x.daily_budget is None
    p = app.proposal(cid)
    app.post(f"/proposals/{p['id']}/apply", code=409)  # not signed
    app.post(f"/proposals/{p['id']}/sign", {"shown_sha256": "0" * 64}, 409)
    app.sign(p)
    app.sign(p, 409)
    change = app.post(f"/proposals/{p['id']}/apply")
    assert change["status"] == "open" and any("20.00" in s for s in change["steps"])
    with app.tx() as tx:
        assert tx.get(Campaign, cid).state is AdState.CREATED_PAUSED
    app.post(f"/changes/{change['id']}/confirm", {}, 422)
    app.post(f"/changes/{change['id']}/confirm", {"live_daily": "20"})
    with app.tx() as tx:
        x = tx.get(Campaign, cid)
        assert x.state is AdState.ACTIVE and x.daily_budget == 20
        assert tx.get(SpendProposal, p["id"]).state is SpendProposalState.VERIFIED
    app.post(f"/proposals/{p['id']}/apply", code=409)  # one proposal applies once
    app.proposal(cid, "24.01", 422)  # over 20% a week
    app.proposal(cid, "24")
    app.proposal(cid, "23", 409)


def test_a_live_budget_over_the_signed_one_opens_a_pause_and_kills_the_signature(app):
    cid = app.campaign()
    p = app.proposal(cid)
    app.sign(p)
    x = app.post(f"/proposals/{p['id']}/apply")
    assert app.post(f"/changes/{x['id']}/confirm", {"live_daily": "200"})["status"] == "failed"
    assert [c["kind"] for c in app.get()["changes"]] == ["pause"]
    with app.tx() as tx:
        assert tx.get(Campaign, cid).state is AdState.CREATED_PAUSED
        assert tx.get(SpendProposal, p["id"]).state is SpendProposalState.EXPIRED


def test_changed_forged_and_expired_signatures_move_nothing(app):
    w, cid = app.w, app.campaign()
    p = app.proposal(cid)
    app.sign(p)
    with app.tx() as tx:
        tx.update(SpendProposal, p["id"], to_daily=D("500"))
    assert app.post(f"/proposals/{p['id']}/apply", code=422)["error"] == "not_signed"
    with app.tx() as tx:
        tx.update(SpendProposal, p["id"], to_daily=D("20"))
    w.clock.advance(days=8)
    app2 = App(w)
    assert app2.post(f"/proposals/{p['id']}/apply", code=422)["error"] == "not_signed"
    app2.post("/check")
    with app2.tx() as tx:
        assert tx.get(SpendProposal, p["id"]).state is SpendProposalState.EXPIRED
    # A row written straight into the approval table, with no signed grant, is worth nothing.
    q = app2.proposal(cid)
    with app2.tx() as tx:
        now = w.clock.now()
        tx.update(SpendProposal, q["id"], state=SpendProposalState.SIGNED)
        tx.insert(Approval(id=new_id(w.clock), created_at=now, tenant_id=w.a.tenant.id, subject_kind="spend_proposal",
                           subject_id=q["id"], content_hash=q["sha256"], approver_id=w.a.founder.id,
                           method="per_bundle", approved_at=now, expires_at=now + timedelta(days=1)))
    assert app2.post(f"/proposals/{q['id']}/apply", code=422)["error"] == "not_signed"


def test_machines_and_dead_logins_cannot_sign_apply_or_confirm(app):
    w, cid = app.w, app.campaign()
    p = app.proposal(cid)
    agent = AgentActor(id="a")
    ghost = HumanActor(id=w.a.founder.id, tenant_id=w.a.tenant.id, session_id="made-up")
    for actor in (agent, ghost):
        for call in (lambda d, a: d.sign(p["id"], p["sha256"], actor=a, verifier=w.svc.verifier),
                     lambda d, a: d.begin_apply(p["id"], actor=a, verifier=w.svc.verifier),
                     lambda d, a: d.begin_campaign(platform="meta", name="x", role="boost", external_id=None, actor=a,
                                                   verifier=w.svc.verifier)):
            with pytest.raises(HumanOnlyViolation), app.tx() as tx:
                call(AdsDesk(tx, w.a.tenant.id, w.clock, w.svc.signer), actor)
    staff, csrf = w.login(w.a.staff_email, w.a.tenant.id)
    assert staff.get("/api/ads").status_code == 403
    other, csrf = w.login(w.b.founder_email, w.b.tenant.id)
    r = other.post(f"/api/ads/proposals/{p['id']}/sign", json={"shown_sha256": p["sha256"]},
                   headers={CSRF_HEADER: csrf})
    assert r.status_code == 404


def test_only_the_choke_points_can_activate_or_raise():
    """No other code in the package writes ACTIVE or builds APPLY_SIGNED, and no provider enables."""
    import re
    from pathlib import Path
    root = Path(signing.__file__).parents[1]
    src = "\n".join(f.read_text() for f in (root / "ads").glob("*.py"))
    src += (root.parent / "api" / "ads.py").read_text()
    body = src[src.index("def _settle_apply"):src.index("def _paused")]
    assert len(re.findall(r"update\(.*AdState\.ACTIVE", src)) == len(re.findall(r"update\(.*AdState\.ACTIVE", body)) == 2
    assert len(re.findall(r"update\(.*daily_budget=(?!Decimal\(0\))", src)) == 1
    assert src.count("c.AdsAction.APPLY_SIGNED") == 1
    prov = "\n".join(f.read_text() for f in (root / "providers" / "ads").glob("*.py"))
    assert set(re.findall(r'"status": "(\w+)"', prov)) == {"PAUSED"} and "ENABLED" not in prov


def test_import_is_all_or_nothing_and_never_touches_budgets(app):
    cid = app.campaign()
    today = app.w.clock.now().date()
    d1, d2 = (today - timedelta(days=9)).isoformat(), (today - timedelta(days=8)).isoformat()
    assert app.csv(HEAD + f"{d1},111,EUR,5\n{d2},999,EUR,5\n", 422)["error"] == "unknown_campaign"
    app.csv(HEAD + f"{d1},111,EUR,5\n{d2},111,EUR,oops\n", 422)
    with app.tx() as tx:
        assert tx.list_all(SpendSnapshot) == []
    assert app.csv(HEAD + f"{d1},111,EUR,5\n") == {"rows": 1, "added": 1, "corrected": 0, "paused": 0}
    assert app.csv(HEAD + f"{d1},111,EUR,5\n")["added"] == 0
    assert app.csv(HEAD + f"{d1},111,EUR,6\n")["corrected"] == 1
    app.csv("x" * (1024 * 1024 + 1), 413)
    with app.tx() as tx:
        assert tx.get(Campaign, cid).daily_budget is None
        tx.update(Campaign, cid, name="=HYPERLINK(1)")
    text = app.c.get("/api/ads/spend.csv").text
    assert "'=HYPERLINK(1)" in text


def test_pacing_pauses_unasked_and_resume_needs_a_new_signature(app):
    cid = app.campaign()
    app.live(cid)
    app.w.clock.advance(days=2)
    app = App(app.w)
    raise_ = app.proposal(cid, "22")
    app.sign(raise_)
    day = app.w.clock.now().date().isoformat()
    assert app.csv(HEAD + f"{day},111,EUR,30\n")["paused"] == 0  # exactly 150%
    assert app.csv(HEAD + f"{day},111,EUR,30.01\n")["paused"] == 1
    assert app.csv(HEAD + f"{day},111,EUR,31\n")["paused"] == 0  # already asked
    (x,) = app.get()["changes"]
    assert x["kind"] == "pause"
    with app.tx() as tx:
        assert tx.get(SpendProposal, raise_["id"]).state is SpendProposalState.EXPIRED
    app.post(f"/proposals/{raise_['id']}/apply", code=409)
    app.post(f"/changes/{x['id']}/confirm", {})
    with app.tx() as tx:
        row = tx.get(Campaign, cid)
        assert row.state is AdState.PAUSED and row.daily_budget == 0
    app.proposal(cid, "100", 422)  # a pause does not reset the weekly step
    app.live(cid, "20")
    with app.tx() as tx:
        assert tx.get(Campaign, cid).state is AdState.ACTIVE


def _book(app, cid, email="lead@example.test"):
    w = app.w
    t, now = w.a.tenant.id, w.clock.now()
    with app.tx() as tx:
        ad = tx.insert(Ad(id=new_id(w.clock), created_at=now, tenant_id=t, campaign_id=cid, platform="meta"))
        person = tx.insert(Person(id=new_id(w.clock), created_at=now, tenant_id=t, email=email,
                                  phone="+39 333 123 4567"))
        touch = tx.insert(Touch(id=new_id(w.clock), created_at=now, tenant_id=t, kind=TouchKind.FORM,
                                person_id=person.id, ad_id=ad.id, occurred_at=now))
        lead = tx.insert(Lead(id=new_id(w.clock), created_at=now, tenant_id=t, person_id=person.id,
                              first_touch_id=touch.id, last_touch_id=touch.id))
        tx.insert(Booking(id=new_id(w.clock), created_at=now, tenant_id=t, lead_id=lead.id, kind="visit",
                          starts_at=now))
    return person.id


def test_stopping_rule_proposes_and_never_pauses(app):
    cid = app.campaign()
    app.live(cid, "20")
    w = app.w
    old = [(w.clock.now().date() - timedelta(days=n)).isoformat() for n in range(5, 11)]
    app.csv(HEAD + "".join(f"{d},111,EUR,20\n" for d in old))
    assert [p for p in app.get()["proposals"] if p["rule"] == "stop_3A"] == []  # no allowable cost: no verdict
    with app.tx() as tx:
        for m in tx.list_all(GrowthModel):
            tx.update(GrowthModel, m.id, active=True, allowable_cost_eur=D("31.50"))
    app.post("/check")
    app.post("/check")
    (p,) = [p for p in app.get()["proposals"] if p["rule"] == "stop_3A"]
    assert p["to_daily"] == "0.00" and p["state"] == "proposed" and app.get()["changes"] == []
    with app.tx() as tx:
        assert tx.get(Campaign, cid).state is AdState.ACTIVE
    app.sign(p)
    x = app.post(f"/proposals/{p['id']}/apply")
    app.post(f"/changes/{x['id']}/confirm", {"live_daily": "0"})
    with app.tx() as tx:
        assert tx.get(Campaign, cid).state is AdState.PAUSED


def test_a_booking_holds_the_stopping_rule(app):
    cid = app.campaign()
    app.live(cid)
    _book(app, cid)
    with app.tx() as tx:
        for m in tx.list_all(GrowthModel):
            tx.update(GrowthModel, m.id, active=True, allowable_cost_eur=D("1"))
    d = (app.w.clock.now().date() - timedelta(days=5)).isoformat()
    app.csv(HEAD + f"{d},111,EUR,20\n")
    assert not [p for p in app.get()["proposals"] if p["rule"] == "stop_3A"]


def test_outcomes_need_policy_consent_and_a_person_and_hold_no_raw_contact(app):
    w, cid = app.w, app.campaign()
    person = _book(app, cid)

    def preview():
        return app.c.get("/api/ads/outcomes/meta").json()

    def policy(allowed, version):
        with app.tx() as tx:
            tx.insert(RegionPolicy(id=new_id(w.clock), created_at=w.clock.now(), tenant_id=w.a.tenant.id,
                                   region_code="IT", version=version, rules={"ad_outcomes": {"allowed": allowed}},
                                   effective_from=w.clock.now()))
    consent = app.post("/consents", {"person_id": person, "evidence": "Ticked the box on the form"})["id"]
    assert preview()["total"] == 0  # no policy
    policy("yes", 1)
    assert preview()["total"] == 0  # not literally true
    policy(True, 2)
    v = preview()
    assert v["counts"] == {"qualified": 0, "booked": 1, "won": 0}
    app.post(f"/consents/{consent}/withdraw")
    assert preview()["total"] == 0
    app.post("/outcomes/meta", {"shown_sha256": v["sha256"]}, 422)
    w.clock.advance(minutes=1)
    app.post("/consents", {"person_id": person, "evidence": "Asked again by phone"})
    v = preview()
    app.post("/outcomes/meta", {"shown_sha256": "0" * 64}, 409)
    out = app.post("/outcomes/meta", {"shown_sha256": v["sha256"]})
    assert out["total"] == 1 and out["status"] == "manual" and "booked" in out["csv"]
    for text in (out["csv"] or "", str(preview())):
        assert "lead@example.test" not in text and "393331234567" not in text
    assert preview()["total"] == 0  # never twice
    with app.tx() as tx:
        (row,) = tx.list_all(AdOutcomeUpload)
        assert "example" not in row.model_dump_json()


def test_unapproved_creative_is_refused(app):
    cid = app.campaign()
    r = app.post(f"/campaigns/{cid}/ads", {"variant_id": app.w.a.variant_id}, 422)
    assert r["error"] == "not_approved"
    with app.tx() as tx:
        assert tx.list_all(Ad) == []


def test_a_killed_business_signs_nothing_but_can_pause(app):
    cid = app.campaign()
    app.live(cid)
    p = app.proposal(cid, "22")
    with app.tx() as tx:
        desk = AdsDesk(tx, app.w.a.tenant.id, app.w.clock, app.w.svc.signer)
        t = desk.tenant()
        desk.tenant = lambda: t.model_copy(update={"paused": True})  # type: ignore[method-assign]
        with pytest.raises(AdsError) as e:
            desk._ready(tx.get(SpendProposal, p["id"]), tx.get(Campaign, cid))
        assert e.value.code == "paused"
    assert app.post(f"/campaigns/{cid}/pause", {"reason": "Landing page is down"})["kind"] == "pause"
    with app.tx() as tx:
        assert tx.get(SpendProposal, p["id"]).state is SpendProposalState.EXPIRED
        assert len(tx.list_all(AdChange)) == 3
