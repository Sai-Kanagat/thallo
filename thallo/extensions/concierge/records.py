# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0046). No table holds a conversation."""
from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, Field

from thallo.contracts.enums import Language
from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow


class HandoverState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"  # a person dealt with it; contact and message erased
    ERASED = "erased"  # retention time passed; contact and message erased


class ConciergeSetting(TenantRow):
    __table__ = "concierge_setting"
    __unique__ = (("tenant_id",),)
    enabled: bool = False
    booking_url: str | None = Field(default=None, max_length=300)
    enabled_by: Id | None = None
    enabled_at: AwareDatetime | None = None


class ConciergeTopic(TenantRow):
    """Questions a person says one exact claim version answers. A changed claim needs a new topic."""

    __table__ = "concierge_topic"
    claim_id: Id
    phrases: dict[str, list[str]]  # language code -> question phrasings
    active: bool = False
    approved_by: Id
    approved_at: AwareDatetime


class ConciergeHandover(TenantRow):
    __table__ = "concierge_handover"
    reason: str = Field(pattern=r"^[a-z_]{1,40}$")
    language: Language
    state: HandoverState = HandoverState.OPEN
    contact: str | None = Field(default=None, max_length=120)
    untrusted_message: str | None = Field(default=None, max_length=500)
    consent_version: str = Field(min_length=1, max_length=40)
    consent_at: AwareDatetime
    closed_by: Id | None = None
    closed_at: AwareDatetime | None = None
