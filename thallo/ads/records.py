# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0043)."""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, Field

from thallo.contracts.ids import Id
from thallo.contracts.models import Money, TenantRow


class Platform(StrEnum):
    META = "meta"
    GOOGLE_ADS = "google_ads"
    LINKEDIN = "linkedin"


class ChangeKind(StrEnum):
    CREATE_PAUSED = "create_paused"
    CREATE_AD = "create_ad"
    PAUSE = "pause"
    APPLY_SIGNED = "apply_signed"


class ChangeStatus(StrEnum):
    OPEN = "open"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OutcomeEvent(StrEnum):
    QUALIFIED = "qualified"
    BOOKED = "booked"
    WON = "won"


class UploadStatus(StrEnum):
    CLAIMED = "claimed"  # written before the call; a crash leaves it here for a person to check
    MANUAL = "manual"
    SENT = "sent"
    FAILED = "failed"


class AdConsent(TenantRow):
    __table__ = "ad_consent"
    person_id: Id
    evidence: str = Field(min_length=1, max_length=300)
    given_at: AwareDatetime
    recorded_by: Id
    withdrawn_at: AwareDatetime | None = None


class AdSpendImport(TenantRow):
    __table__ = "ad_spend_import"
    platform: Platform
    source: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    row_count: int
    added: int
    corrected: int
    imported_by: Id


class AdChange(TenantRow):
    __table__ = "ad_change"
    campaign_id: Id
    ad_id: Id | None = None
    spend_proposal_id: Id | None = None
    kind: ChangeKind
    status: ChangeStatus = ChangeStatus.OPEN
    steps: list[Any] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=300)
    attempt: int = Field(default=1, ge=1, le=3)
    provider: str | None = None
    provider_note: str | None = None
    closed_by: Id | None = None
    closed_at: AwareDatetime | None = None
    live_daily: Money | None = None


class AdOutcomeUpload(TenantRow):
    __table__ = "ad_outcome_upload"
    __unique__ = (("tenant_id", "platform", "kind", "subject_id"),)
    platform: Platform
    kind: OutcomeEvent
    subject_id: Id
    ad_consent_id: Id
    status: UploadStatus
    uploaded_by: Id
    provider: str | None = None


__all__ = ["AdChange", "AdConsent", "AdOutcomeUpload", "AdSpendImport", "ChangeKind", "ChangeStatus", "OutcomeEvent",
           "Platform", "UploadStatus"]
