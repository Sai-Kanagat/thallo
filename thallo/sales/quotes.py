# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Human-reviewed quotes built only from currently verified price claims.

This module records an approval and a manually entered payment reference. It never sends a quote,
creates a real payment link, marks a deal won, or moves money.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, Field

from thallo.contracts.actors import Actor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import ClaimKind, HumanOnlyAction, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Claim, Tenant, TenantRow
from thallo.contracts.states import ClaimState
from thallo.truth.units import minor_units


class QuoteState(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"


class Quote(TenantRow):
    __table__ = "sales_quote"
    customer_label: str = Field(min_length=1, max_length=160)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    items: list[dict[str, Any]] = Field(min_length=1, max_length=50)
    total: Decimal = Field(gt=0, max_digits=16, decimal_places=4)
    state: QuoteState = QuoteState.DRAFT
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_by: str | None = None
    approved_at: AwareDatetime | None = None
    payment_reference: str | None = Field(default=None, max_length=200)
    payment_reference_by: str | None = None
    payment_reference_at: AwareDatetime | None = None


class QuoteError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def quote_hash(customer_label: str, currency: str, items: list[dict[str, Any]], total: Decimal) -> str:
    body = {"customer_label": customer_label, "currency": currency, "items": items, "total": str(total)}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class QuoteBook:
    def __init__(self, tx: Any, tenant_id: str, clock: Clock) -> None:
        self.tx, self.tenant_id, self.clock = tx, tenant_id, clock

    def _live_price(self, claim_id: str) -> Claim:
        claim = self.tx.get(Claim, claim_id)
        now = self.clock.now()
        if (claim is None or claim.kind is not ClaimKind.PRICE or claim.state is not ClaimState.VERIFIED
                or claim.verified_by is None or claim.verified_at is None
                or claim.expires_at is None or claim.expires_at <= now):
            raise QuoteError("price_unverified", "every quote line needs a current, human-verified price claim")
        try:
            amount = Decimal(claim.value)
        except InvalidOperation:
            raise QuoteError("price_invalid", "the verified price claim is not numeric") from None
        if amount <= 0 or claim.unit is None:
            raise QuoteError("price_invalid", "the verified price must be positive and include a currency")
        return claim

    def _approver(self, actor: Actor, verifier: SessionVerifier):
        human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        if user is None or user.role not in {UserRole.FOUNDER, UserRole.OPERATOR, UserRole.APPROVER}:
            raise QuoteError("not_allowed", "this person may not approve quotes or record payment references")
        return human

    def draft(self, customer_label: str, lines: list[dict[str, Any]]) -> Quote:
        label = " ".join(customer_label.split())
        if not label or len(label) > 160 or not lines or len(lines) > 50:
            raise QuoteError("bad_quote", "provide a customer label and 1 to 50 price lines")
        tenant = self.tx.get(Tenant, self.tenant_id)
        if tenant is None:
            raise QuoteError("not_found", "client not found")
        items, total = [], Decimal("0")
        for line in lines:
            claim = self._live_price(line.get("claim_id", ""))
            if claim.unit != tenant.currency:
                raise QuoteError("currency_mismatch", "a price claim currency must match the client's currency")
            raw_qty = line.get("quantity", "1")
            if not isinstance(raw_qty, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,4})?", raw_qty):
                raise QuoteError("bad_quantity", "quantity must be a positive decimal string")
            qty = Decimal(raw_qty)
            if qty <= 0:
                raise QuoteError("bad_quantity", "quantity must be positive")
            amount = Decimal(claim.value) * qty
            if amount.as_tuple().exponent < -minor_units(tenant.currency):
                raise QuoteError("amount_precision", "a quote line cannot include fractional minor currency units")
            items.append({"claim_id": claim.id, "claim_code": claim.code, "claim_version": claim.version,
                          "description": claim.languages.get("en") or claim.code, "unit_price": claim.value,
                          "quantity": raw_qty, "line_total": str(amount)})
            total += amount
        if total > Decimal("999999999999.9999"):
            raise QuoteError("amount_too_large", "quote total exceeds the supported range")
        sha = quote_hash(label, tenant.currency, items, total)
        row = Quote(id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id,
                    customer_label=label, currency=tenant.currency, items=items, total=total,
                    content_sha256=sha)
        return self.tx.insert(row)

    def approve(self, quote_id: str, shown_sha256: str, *, actor: Actor, verifier: SessionVerifier) -> Quote:
        human = self._approver(actor, verifier)
        quote = self.tx.get(Quote, quote_id)
        if quote is None:
            raise QuoteError("not_found", "quote not found")
        if quote.state is not QuoteState.DRAFT:
            raise QuoteError("state", "only a draft quote can be approved")
        items = []
        total = Decimal("0")
        for saved in quote.items:
            claim = self._live_price(saved["claim_id"])
            if (claim.code != saved["claim_code"] or claim.version != saved["claim_version"]
                    or claim.value != saved["unit_price"] or claim.unit != quote.currency):
                raise QuoteError("price_changed", "a quoted price changed; draft a new quote")
            items.append(saved)
            total += Decimal(claim.value) * Decimal(saved["quantity"])
        current_hash = quote_hash(quote.customer_label, quote.currency, items, total)
        if total != quote.total or shown_sha256 != quote.content_sha256 or current_hash != quote.content_sha256:
            raise QuoteError("quote_changed", "the quote differs from the exact version shown for approval")
        self.tx.update(Quote, quote.id, state=QuoteState.APPROVED, approved_by=human.id,
                       approved_at=self.clock.now())
        return quote.model_copy(update={"state": QuoteState.APPROVED, "approved_by": human.id,
                                       "approved_at": self.clock.now()})

    def record_payment_reference(self, quote_id: str, reference: str, *, actor: Actor,
                                 verifier: SessionVerifier) -> Quote:
        human = self._approver(actor, verifier)
        quote = self.tx.get(Quote, quote_id)
        value = " ".join(reference.split())
        if quote is None:
            raise QuoteError("not_found", "quote not found")
        if quote.state is not QuoteState.APPROVED:
            raise QuoteError("state", "a payment reference can be recorded only on an approved quote")
        if not value or len(value) > 200:
            raise QuoteError("bad_reference", "provide a manual payment reference up to 200 characters")
        if quote.payment_reference is not None:
            raise QuoteError("reference_exists", "a payment reference is already recorded")
        self.tx.update(Quote, quote.id, payment_reference=value, payment_reference_by=human.id,
                       payment_reference_at=self.clock.now())
        return quote.model_copy(update={"payment_reference": value, "payment_reference_by": human.id,
                                        "payment_reference_at": self.clock.now()})


__all__ = ["Quote", "QuoteBook", "QuoteError", "QuoteState", "quote_hash"]
