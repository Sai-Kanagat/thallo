# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0042). All four are insert-only for the app role."""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from thallo.contracts.enums import Language, LossReason
from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow


class EntryKind(StrEnum):
    QUESTION = "question"  # what a customer asked, typed by the seller
    LOSS = "loss"  # why a deal was lost, in the seller's words, on a recorded lost outcome


class SalesEntry(TenantRow):
    __table__ = "sales_entry"
    __unique__ = (("tenant_id", "outcome_id"),)
    kind: EntryKind
    text: str = Field(min_length=3, max_length=500)
    language: Language
    lead_id: Id | None = None
    outcome_id: Id | None = None
    loss_reason: LossReason | None = None
    source_id: Id | None = None  # the seller's own answer, when they gave one
    logged_by: Id


class SubtractIdea(TenantRow):
    """Which group of questions or losses an idea came from. One idea per group, ever."""

    __table__ = "subtract_idea"
    __unique__ = (("tenant_id", "group_key"),)
    group_key: str = Field(min_length=1, max_length=80)
    idea_id: Id
    evidence_ids: list[Id]


class GraveyardEntry(TenantRow):
    __table__ = "graveyard_entry"
    __unique__ = (("tenant_id", "idea_id"),)
    idea_id: Id
    reason: str = Field(min_length=3, max_length=400)
    killed_by: Id


class SubtractMemo(TenantRow):
    __table__ = "subtract_memo"
    __unique__ = (("tenant_id", "period"),)
    period: str = Field(pattern=r"^\d{4}-\d{2}$")
    body: dict[str, Any]
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
