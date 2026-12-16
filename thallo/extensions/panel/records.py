# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0049).

- `panel_round`: one sealed round. The panel's ranking and the naive baseline (the options in the
  order they were given) are hashed together before any option goes live, chained per tenant by `seq`.
  What the panel wrote about each option is outside text and lives only in `untrusted_data`.
- `panel_score`: one per round, written once, from what the touch log counted later.
- `panel_head`: the chain head, written only by a database trigger.

There is no stored vote. Whether the panel still has one is worked out from the score rows.
"""
from __future__ import annotations

from pydantic import AwareDatetime, Field

from thallo.contracts.ids import Id
from thallo.contracts.models import TenantRow


class PanelRound(TenantRow):
    __table__ = "panel_round"
    __unique__ = (("tenant_id", "seq"), ("tenant_id", "brief_id", "metric"))
    brief_id: Id
    seq: int = Field(ge=1)
    metric: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    day: int
    option_ids: list[str] = Field(min_length=2, max_length=12)  # variant ids, in the order given: the baseline
    panel_ranking: list[str] = Field(min_length=2, max_length=12)  # best first
    mode: str = Field(pattern=r"^(manual|text)$")
    untrusted_data: dict[str, str] = Field(default_factory=dict)  # variant id -> what the panel said (outside text)
    sealed_at: AwareDatetime
    prev_hash: str | None = None
    seal_hash: str


class PanelScore(TenantRow):
    __table__ = "panel_score"
    round_id: Id
    actuals: dict[str, float | None]  # variant id -> count; None = it never went live, never zero
    ranked: int = Field(ge=0)  # options that went live and were ranked
    panel_error: float | None = None
    baseline_error: float | None = None
    beat_baseline: bool | None = None  # None = nothing to rank; a tie is False
    scored_at: AwareDatetime


class PanelHead(TenantRow):
    """Written only by a database trigger; the app role reads it. None in the memory backend."""

    __table__ = "panel_head"
    seq: int
    seal_hash: str
    updated_at: AwareDatetime


__all__ = ["PanelHead", "PanelRound", "PanelScore"]
