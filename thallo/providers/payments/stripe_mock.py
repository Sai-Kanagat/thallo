# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Deterministic Stripe-shaped boundary for tests and local flows. Makes no network calls."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class MockDeposit:
    reference: str
    url: str
    amount: Decimal
    currency: str
    mode: str = "mock"


class StripeMock:
    """Returns a visibly fake deposit URL. It never accepts credentials or contacts Stripe."""

    def create_deposit(self, *, quote_id: str, amount: Decimal, currency: str) -> MockDeposit:
        if amount <= 0 or len(currency) != 3:
            raise ValueError("a positive amount and ISO currency are required")
        suffix = quote_id.replace("-", "")[:12]
        return MockDeposit(reference=f"mock_{suffix}", url=f"https://payments.invalid/mock/{suffix}",
                           amount=amount, currency=currency)


__all__ = ["MockDeposit", "StripeMock"]
