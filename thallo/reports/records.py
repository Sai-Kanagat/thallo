# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The one table this package adds (migration 0045): `report_receipt`.

A receipt is one figure a person may show the public. It carries five plain fields and nothing
else, so the public page cannot reach a lead, a contact or a message. A row starts as a draft
(private). A person approves it, then a person publishes it; either step can be undone by
withdrawing it. The approval binds to `content_sha256`, so a changed figure goes back to draft.
"""
from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum

from pydantic import AwareDatetime, Field, field_validator

from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow


class ReceiptState(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"


class Verdict(StrEnum):
    MISSED = "missed"
    MET = "met"
    NO_GOAL = "no_goal"
    NOT_ENOUGH_DATA = "not_enough_data"


# Text that looks like contact data never enters a public field.
_PRIVATE = re.compile(r"@|https?://|www\.|\+?\d[\d\s().-]{6,}\d", re.I)


def private_looking(text: str) -> bool:
    return bool(_PRIVATE.search(text))


def receipt_hash(period: str, target: str, label: str, value_text: str, sample_size: int, method: str,
                 verdict: str, note: str | None) -> str:
    body = {"period": period, "target": target, "label": label, "value_text": value_text,
            "sample_size": sample_size, "method": method, "verdict": verdict, "note": note}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class ReportReceipt(TenantRow):
    __table__ = "report_receipt"
    __unique__ = (("tenant_id", "period", "target"),)
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    target: str = Field(pattern=r"^T[1-8]$")
    label: str = Field(min_length=1, max_length=120)
    value_text: str = Field(min_length=1, max_length=120)
    sample_size: int = Field(ge=0)
    method: str = Field(min_length=1, max_length=400)
    verdict: Verdict
    note: str | None = Field(default=None, max_length=300)
    state: ReceiptState = ReceiptState.DRAFT
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_by: Id | None = None
    approved_at: AwareDatetime | None = None
    published_by: Id | None = None
    published_at: AwareDatetime | None = None
    withdrawn_by: Id | None = None
    withdrawn_at: AwareDatetime | None = None

    @field_validator("label", "value_text", "method", "note")
    @classmethod
    def _no_contact_data(cls, v: str | None) -> str | None:
        if v is not None and private_looking(v):
            raise ValueError("a public receipt field cannot hold an address, a link or a phone number")
        return v

    def expected_hash(self) -> str:
        return receipt_hash(self.period, self.target, self.label, self.value_text, self.sample_size, self.method,
                            self.verdict.value, self.note)


__all__ = ["ReceiptState", "ReportReceipt", "Verdict", "private_looking", "receipt_hash"]
