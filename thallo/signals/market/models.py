# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Typed, untrusted market observations and calendar suggestions."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, field_validator

from thallo.contracts.enums import Channel


class MarketSignalKind(StrEnum):
    TREND = "trend"
    COMPETITOR_AD = "competitor_ad"


class MarketSignal(BaseModel):
    """A dated observation with provenance. Evidence is untrusted data, never a claim."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    signal_id: str = Field(min_length=1, max_length=120)
    kind: MarketSignalKind
    topic: str = Field(min_length=1, max_length=240)
    source: HttpUrl
    observed_at: AwareDatetime
    captured_at: AwareDatetime
    evidence: dict[str, Any] = Field(default_factory=dict)
    untrusted: Literal[True] = True
    fixture: bool = False

    @field_validator("captured_at")
    @classmethod
    def capture_not_before_observation(cls, value: datetime, info):
        observed_at = info.data.get("observed_at")
        if observed_at is not None and value < observed_at:
            raise ValueError("captured_at cannot precede observed_at")
        return value


class PlanSlotProposal(BaseModel):
    """A human-reviewable suggestion. Deliberately has no claim or approval fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    signal_id: str
    channel: Channel
    suggested_for: AwareDatetime
    rationale: str
    source: HttpUrl
    observed_at: AwareDatetime
    captured_at: AwareDatetime
    evidence: dict[str, Any]
    untrusted: Literal[True] = True
    proposal_only: bool = True
