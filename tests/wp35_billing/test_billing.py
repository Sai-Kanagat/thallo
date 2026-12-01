from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from api.access import Access, classify
from tests.wp35_billing import cases
from thallo.contracts.actors import AgentActor, HumanActor, HumanOnlyViolation
from thallo.contracts.enums import ApprovalSubject, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser
from thallo.contracts.states import BookingState
from thallo.extensions import billing
from thallo.extensions.billing import Billing, BillingError, BillingLine, BillingStatement, LineKind
from thallo.reports import authority, tables


@pytest.fixture
def w(mem, verifier):
    with mem.backend.tenant(mem.tenant.id) as tx:
        b = Billing(tx, mem.tenant.id, mem.clock)
        b.who = {"actor": HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="live"),
                 "verifier": verifier}
        b.period, b.at = cases.last_month(mem.clock)
        b.t, b.user, b.clock = mem.tenant.id, mem.founder.id, mem.clock
        yield b


def seed(w, rates=(100, 250, 4000)):
    for kind, cents in zip(LineKind, rates, strict=True):
        w.set_rate(kind, cents, **w.who)
    a = cases.approval(w.tx, w.clock, w.t, w.user, w.at)
    p = cases.publication(w.tx, w.clock, w.t, a.id, w.at + timedelta(days=1))
    b = cases.booking(w.tx, w.clock, w.t, w.at + timedelta(days=2))
    return a, p, b


def test_every_line_links_to_its_record_and_the_statement_audits_clean(w):
    a, p, b = seed(w)
    draft = w.preview(w.period)
    s = w.issue(w.period, draft.content_sha256, **w.who)
    lines = w.lines(s.id)
    assert s.total_cents == 4350 and s.line_count == 3 and s.currency == "EUR" and s.issued_by == w.user
    assert {(ln.kind, ln.record_id, ln.amount_cents) for ln in lines} == {
        (LineKind.APPROVAL, a.id, 100), (LineKind.PUBLICATION, p.id, 250), (LineKind.BOOKING, b.id, 4000)}
    assert all(isinstance(ln.amount_cents, int) for ln in lines)
    assert w.audit(s.id) == []


@pytest.mark.parametrize("links", [{}, {"approval_id": "x", "booking_id": "y"}, {"booking_id": "y"}])
def test_a_line_with_no_link_or_the_wrong_link_is_refused(w, links):
    ids = {k: new_id(w.clock) for k in links}
    with pytest.raises(ValidationError, match="exactly one record"):
        BillingLine(id=new_id(w.clock), created_at=w.clock.now(), tenant_id=w.t, statement_id=new_id(w.clock),
                    kind=LineKind.APPROVAL, amount_cents=100, earned_at=w.clock.now(), **ids)


@pytest.mark.parametrize("cents", [0, -5, 1.5, "100", True])
def test_amounts_are_whole_positive_cents(w, cents):
    with pytest.raises(BillingError, match="whole number of cents"):
        w.set_rate(LineKind.APPROVAL, cents, **w.who)
    with pytest.raises(ValidationError):
        BillingLine(id=new_id(w.clock), created_at=w.clock.now(), tenant_id=w.t, statement_id=new_id(w.clock),
                    kind=LineKind.APPROVAL, approval_id=new_id(w.clock), amount_cents=cents, earned_at=w.clock.now())


def test_no_rate_means_no_line(w):
    cases.approval(w.tx, w.clock, w.t, w.user, w.at)
    assert w.candidates(w.period) == []
    w.set_rate(LineKind.BOOKING, 500, **w.who)
    assert w.candidates(w.period) == []


def test_only_what_the_definitions_count_is_billed(w):
    seed(w)
    far = w.at + timedelta(days=40)
    cases.approval(w.tx, w.clock, w.t, w.user, w.at, voided_at=w.at, void_reason="changed")
    cases.approval(w.tx, w.clock, w.t, w.user, w.at, canary=True)
    cases.approval(w.tx, w.clock, w.t, w.user, w.at, subject_kind=ApprovalSubject.SPEND_PROPOSAL)
    cases.approval(w.tx, w.clock, w.t, w.user, far)
    ok = cases.approval(w.tx, w.clock, w.t, w.user, w.at)
    for over in ({"readback_ok": None}, {"readback_ok": False}, {"sent_at": None}, {"sent_at": far}):
        cases.publication(w.tx, w.clock, w.t, ok.id, w.at, **over)
    for state in (BookingState.CANCELLED, BookingState.NO_SHOW, BookingState.HELD):
        cases.booking(w.tx, w.clock, w.t, w.at, state=state)
    cases.booking(w.tx, w.clock, w.t, far)
    kinds = sorted(c.kind.value for c in w.candidates(w.period))
    assert kinds == ["approval", "approval", "booking", "publication"]


def test_a_record_is_billed_once_and_a_period_has_one_statement(w):
    seed(w)
    s = w.issue(w.period, w.preview(w.period).content_sha256, **w.who)
    assert w.candidates(w.period) == []
    with pytest.raises(BillingError, match="already has a statement"):
        w.issue(w.period, "0" * 64, **w.who)
    assert w.statements() == [s]


def test_the_person_signs_what_they_saw(w):
    seed(w)
    shown = w.preview(w.period).content_sha256
    cases.approval(w.tx, w.clock, w.t, w.user, w.at + timedelta(days=3))
    with pytest.raises(BillingError, match="changed since"):
        w.issue(w.period, shown, **w.who)
    assert w.statements() == []
    assert w.issue(w.period, w.preview(w.period).content_sha256, **w.who).line_count == 4


def test_empty_and_unfinished_periods_are_refused(w):
    w.set_rate(LineKind.APPROVAL, 100, **w.who)
    with pytest.raises(BillingError, match="nothing to bill"):
        w.issue(w.period, w.preview(w.period).content_sha256, **w.who)
    this = cases.period_of(w.clock.now())
    with pytest.raises(BillingError, match="finished month"):
        w.issue(this, "0" * 64, **w.who)
    with pytest.raises(BillingError, match="YYYY-MM"):
        w.candidates("2026-13")


def test_issuing_and_pricing_are_human_only(w, mem):
    seed(w)
    shown = w.preview(w.period).content_sha256
    for actor in (AgentActor(id="bot"), HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="dead")):
        with pytest.raises(HumanOnlyViolation):
            w.issue(w.period, shown, actor=actor, verifier=w.who["verifier"])
        with pytest.raises(HumanOnlyViolation):
            w.set_rate(LineKind.APPROVAL, 1, actor=actor, verifier=w.who["verifier"])
    seller = w.tx.insert(AppUser(id=new_id(w.clock), created_at=w.clock.now(), tenant_id=w.t,
                                 identity_id=new_id(w.clock), display_name="Seller", role=UserRole.SELLER))
    who = {"actor": HumanActor(id=seller.id, tenant_id=w.t, session_id="live"), "verifier": w.who["verifier"]}
    with pytest.raises(BillingError, match="may not"):
        w.issue(w.period, shown, **who)
    assert w.statements() == []


def test_a_new_rate_applies_to_later_statements_only(w):
    seed(w, rates=(100, 100, 100))
    s = w.issue(w.period, w.preview(w.period).content_sha256, **w.who)
    w.clock.advance(minutes=1)
    w.set_rate(LineKind.APPROVAL, 999, **w.who)
    assert w.rates()[LineKind.APPROVAL].amount_cents == 999
    assert {ln.amount_cents for ln in w.lines(s.id)} == {100} and w.audit(s.id) == []


def test_the_audit_catches_a_changed_line_or_a_missing_record(w):
    a, _, _ = seed(w)
    s = w.issue(w.period, w.preview(w.period).content_sha256, **w.who)
    line = next(ln for ln in w.lines(s.id) if ln.kind is LineKind.APPROVAL)
    w.tx.update(BillingLine, line.id, amount_cents=1)  # only possible here: the database refuses it for real
    assert any("total" in p or "hash" in p for p in w.audit(s.id))
    w.tx.update(BillingLine, line.id, amount_cents=100, approval_id=new_id(w.clock))
    assert any("linked record is missing" in p for p in w.audit(s.id))


def test_statement_rows_hold_cents_not_decimals(w):
    seed(w)
    s = w.issue(w.period, w.preview(w.period).content_sha256, **w.who)
    assert isinstance(s.total_cents, int) and isinstance(s, BillingStatement)
    with pytest.raises(ValidationError):
        BillingStatement(**{**s.model_dump(), "total_cents": 10.5})


def test_the_package_has_no_clock_or_network_of_its_own():
    text = "".join(p.read_text() for p in Path(billing.__file__).parent.glob("*.py"))
    for banned in ("datetime.now(", "utcnow", "import requests", "import httpx", "import socket", "urllib"):
        assert banned not in text
    assert chr(0x2014) not in text and chr(0x2013) not in text


def test_routes_are_classified_and_issuing_is_human_only():
    assert classify("POST", "/api/billing/statements") is Access.HUMAN
    assert classify("POST", "/api/billing/rates") is Access.HUMAN
    assert classify("GET", "/api/billing/statements") is Access.INTERACTIVE
    assert classify("GET", "/api/billing/preview") is Access.INTERACTIVE


def test_tables_are_declared_and_archive_only():
    mine = {"billing_rate", "billing_statement", "billing_line"}
    assert mine <= set(tables.EXPORTED) and mine <= set(tables.ARCHIVE_ONLY)
    assert mine <= set(authority.NO_STATE)
    assert not [t for t in mine if t in tables.undeclared()[0]]
    models = tables.load_models()
    assert mine <= set(models)
    assert all(authority.state_like_columns(models[t]) == [] for t in mine)
