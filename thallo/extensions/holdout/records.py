# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The tables this package adds (migration 0048). Both are insert-only."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from thallo.contracts.ids import Id
from thallo.contracts.models import Money, TenantRow, fk


class Mode(StrEnum):
    REGION = "region"
    WEEK = "week"


class HoldoutExperiment(TenantRow):
    """Which units withhold ads. `assignment` maps unit key to "holdout" or "exposed" and never changes."""

    __table__ = "holdout_experiment"
    campaign_id: Id = fk("campaign")
    mode: Mode
    start_day: date
    end_day: date
    spend_floor: Money = Field(ge=Decimal(0))
    min_units: int = Field(ge=3)
    seed: int = Field(ge=0)
    assignment: dict[str, str]
    created_by: Id = fk("app_user")


class HoldoutObservation(TenantRow):
    __table__ = "holdout_observation"
    __unique__ = (("tenant_id", "experiment_id", "unit_key"),)
    experiment_id: Id = fk("holdout_experiment")
    unit_key: str = Field(min_length=1, max_length=40)
    spend: Money = Field(ge=Decimal(0))
    outcomes: Decimal = Field(ge=Decimal(0))
    recorded_by: Id = fk("app_user")
