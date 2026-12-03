from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from api.access import Access, classify, token_may
from api.token_store import TokenScope
from thallo.contracts.actors import AgentActor, HumanActor, HumanOnlyViolation
from thallo.contracts.enums import ClaimKind, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Claim
from thallo.contracts.states import ClaimState
from thallo.providers.payments.stripe_mock import StripeMock
from thallo.sales import QuoteBook, QuoteError, QuoteState


@pytest.fixture
def book(mem):
    with mem.backend.tenant(mem.tenant.id) as tx:
        claim = tx.insert(Claim(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                                code="C-0042", kind=ClaimKind.PRICE, state=ClaimState.VERIFIED,
                                value="125.50", unit="EUR", verified_by=mem.founder.id,
                                verified_at=mem.clock.now(), expires_at=mem.clock.now() + timedelta(days=30),
                                languages={"en": "Service package"}))
        yield QuoteBook(tx, mem.tenant.id, mem.clock), claim


def who(mem, session="live"):
    return {"actor": HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id=session),
            "verifier": type("Verifier", (), {
                "is_live_human_session": lambda _self, actor: actor.session_id == "live"
            })()}


def test_quote_uses_verified_claim_snapshot_and_approves_exact_version(book, mem):
    service, claim = book
    quote = service.draft("  Acme   Ltd ", [{"claim_id": claim.id, "quantity": "2"}])
    assert quote.total == Decimal("251.00")
    assert quote.items[0]["claim_code"] == claim.code
    assert quote.items[0]["line_total"] == "251.00"
    approved = service.approve(quote.id, quote.content_sha256, **who(mem))
    assert approved.state is QuoteState.APPROVED and approved.approved_by == mem.founder.id


def test_stale_price_or_wrong_display_hash_cannot_be_approved(book, mem):
    service, claim = book
    quote = service.draft("Acme", [{"claim_id": claim.id}])
    with pytest.raises(QuoteError, match="exact version shown"):
        service.approve(quote.id, "0" * 64, **who(mem))
    service.tx.update(Claim, claim.id, value="130.00")
    with pytest.raises(QuoteError, match="price changed"):
        service.approve(quote.id, quote.content_sha256, **who(mem))


@pytest.mark.parametrize("over", [
    {"state": ClaimState.CANDIDATE}, {"verified_by": None}, {"expires_at": None, "state": ClaimState.VOIDED},
])
def test_unverified_or_voided_price_is_refused(book, mem, over):
    service, claim = book
    service.tx.update(Claim, claim.id, **over)
    with pytest.raises(QuoteError, match="current, human-verified"):
        service.draft("Acme", [{"claim_id": claim.id}])


def test_manual_payment_reference_requires_approved_quote_and_is_single_use(book, mem):
    service, claim = book
    quote = service.draft("Acme", [{"claim_id": claim.id}])
    with pytest.raises(QuoteError, match="only on an approved"):
        service.record_payment_reference(quote.id, "bank transfer 42", **who(mem))
    quote = service.approve(quote.id, quote.content_sha256, **who(mem))
    saved = service.record_payment_reference(quote.id, "  bank transfer 42  ", **who(mem))
    assert saved.payment_reference == "bank transfer 42"
    with pytest.raises(QuoteError, match="already recorded"):
        service.record_payment_reference(quote.id, "another", **who(mem))


def test_approval_is_live_human_only_and_role_checked(book, mem):
    service, claim = book
    quote = service.draft("Acme", [{"claim_id": claim.id}])
    verifier = who(mem)["verifier"]
    for actor in (AgentActor(id="agent"), HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="dead")):
        with pytest.raises(HumanOnlyViolation):
            service.approve(quote.id, quote.content_sha256, actor=actor, verifier=verifier)
    seller = service.tx.insert(AppUser(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                                       identity_id=new_id(mem.clock), display_name="Seller", role=UserRole.SELLER))
    with pytest.raises(QuoteError, match="may not approve"):
        service.approve(quote.id, quote.content_sha256,
                        actor=HumanActor(id=seller.id, tenant_id=mem.tenant.id, session_id="live"), verifier=verifier)


def test_payment_reference_requires_approver_role(book, mem):
    service, claim = book
    quote = service.draft("Acme", [{"claim_id": claim.id}])
    quote = service.approve(quote.id, quote.content_sha256, **who(mem))
    seller = service.tx.insert(AppUser(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                                       identity_id=new_id(mem.clock), display_name="Seller", role=UserRole.SELLER))
    with pytest.raises(QuoteError, match="may not approve quotes or record"):
        service.record_payment_reference(quote.id, "reference",
            actor=HumanActor(id=seller.id, tenant_id=mem.tenant.id, session_id="live"), verifier=who(mem)["verifier"])


def test_stripe_boundary_is_visibly_mock_and_never_uses_network():
    result = StripeMock().create_deposit(quote_id="12345678-1234-5678-abcd-000000000000",
                                         amount=Decimal("12.50"), currency="EUR")
    assert result.mode == "mock" and result.reference.startswith("mock_")
    assert result.url.startswith("https://payments.invalid/mock/")


def test_route_classifications_default_to_interactive_and_block_api_tokens():
    routes = [("POST", "/api/quotes"), ("GET", "/api/quotes"),
              ("GET", "/api/quotes/{quote_id}"), ("POST", "/api/quotes/{quote_id}/approve"),
              ("POST", "/api/quotes/{quote_id}/payment-reference")]
    assert all(classify(method, path) is Access.INTERACTIVE for method, path in routes)
    assert all(not token_may(frozenset({scope}), method, path)
               for scope in TokenScope for method, path in routes)
