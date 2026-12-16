# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Read-only row models for tenant tables that other packages write with raw SQL (migrations 0028,
0036, 0037, 0041). They exist so the client export can carry those tables as typed rows; nothing
here writes to them in normal operation. Columns follow the migrations exactly; the database's own
CHECK constraints stay the validators, so these models only fix names and types.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import AwareDatetime

from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow


class ClaimPackImport(TenantRow):  # 0041: which claim came from which signed pack, and when the pack expires
    __table__ = "claim_pack_import"
    pack_id: str
    pack_digest: str
    key_id: str
    publisher: str
    item_key: str
    claim_id: Id
    pack_expires_at: AwareDatetime


class GbpInboxItem(TenantRow):  # 0037: reviews and questions as the export gave them (untrusted text)
    __table__ = "gbp_inbox_item"
    kind: str
    external_id: str
    rating: int | None = None
    author: str | None = None
    body: str
    written_at: AwareDatetime | None = None
    source: str


class GbpReplyDraft(TenantRow):
    __table__ = "gbp_reply_draft"
    item_id: Id
    text: str
    text_sha256: str
    claim_ids: list[Any] = []
    made_by: str
    provider: str | None = None
    model_id: str | None = None


class GbpProfileProposal(TenantRow):
    __table__ = "gbp_profile_proposal"
    field: str
    current_value: Any = None
    proposed_value: Any
    value_sha256: str
    reason: str
    proposed_by: str


class GbpDecision(TenantRow):  # a person's approve or reject of a reply or a profile change
    __table__ = "gbp_decision"
    subject_kind: str
    subject_id: Id
    decision: str
    subject_sha256: str
    actor_id: Id
    read_confirmed: bool = False
    note: str | None = None


class PageBrief(TenantRow):  # 0036
    __table__ = "page_brief"
    cluster_key: str
    slug: str
    queries: list[Any] = []
    impressions: int
    reviewer_id: Id
    variant_id: Id
    status: str


class SignalPull(TenantRow):  # 0028
    __table__ = "signal_pull"
    provider: str
    source: str
    window_start: date
    window_end: date
    metrics: list[Any] = []
    missing: list[Any] = []
    status: str
    detail: str | None = None
    row_count: int = 0
    raw: Any = None
    raw_sha256: str | None = None
    pulled_at: AwareDatetime


__all__ = ["ClaimPackImport", "GbpDecision", "GbpInboxItem", "GbpProfileProposal", "GbpReplyDraft", "PageBrief",
           "SignalPull"]
