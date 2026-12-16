# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0047). Every row is append-only; amounts are integer cents."""
from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, Field, model_validator

from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow

MAX_CENTS = 100_000_000  # one rate or one total: 1,000,000 in the client's currency


class LineKind(StrEnum):
    APPROVAL = "approval"  # a person approved a piece
    PUBLICATION = "publication"  # a piece went live and was read back
    BOOKING = "booking"  # a booking that stood


class BillingRate(TenantRow):
    """What one kind of line costs, as the client's policy says. A newer row replaces it for later statements."""

    __table__ = "billing_rate"
    kind: LineKind
    amount_cents: int = Field(strict=True, ge=1, le=MAX_CENTS)
    set_by: Id
    set_at: AwareDatetime


class BillingStatement(TenantRow):
    """One issued statement. It exists only once a person issued it, and is never changed."""

    __table__ = "billing_statement"
    __unique__ = (("tenant_id", "period"),)
    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    total_cents: int = Field(strict=True, ge=1, le=MAX_CENTS)
    line_count: int = Field(strict=True, ge=1, le=5000)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    issued_by: Id
    issued_at: AwareDatetime


class BillingLine(TenantRow):
    """One charge, linked to the one record that earned it. A line with no link cannot be built."""

    __table__ = "billing_line"
    __unique__ = (("tenant_id", "approval_id"), ("tenant_id", "publication_id"), ("tenant_id", "booking_id"))
    statement_id: Id
    kind: LineKind
    approval_id: Id | None = None
    publication_id: Id | None = None
    booking_id: Id | None = None
    amount_cents: int = Field(strict=True, ge=1, le=MAX_CENTS)
    earned_at: AwareDatetime

    @model_validator(mode="after")
    def _one_matching_link(self) -> BillingLine:
        links = {"approval": self.approval_id, "publication": self.publication_id, "booking": self.booking_id}
        if [k for k, v in links.items() if v is not None] != [self.kind.value]:
            raise ValueError("a billing line links to exactly one record, and it must match the line kind")
        return self

    @property
    def record_id(self) -> str:
        return self.approval_id or self.publication_id or self.booking_id  # type: ignore[return-value]
