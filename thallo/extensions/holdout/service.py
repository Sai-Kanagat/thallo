# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Holdout experiments: withhold ads from some regions or weeks to measure true lift.

Rules this module holds:
- An experiment does not start when the campaign's recent spend is below the floor, and it does not report
  when the exposed units spent less than the floor. A test too small to read is refused, not softened.
- Which unit holds out is fixed at creation by a seeded split and never changes (insert-only tables).
- A lift always comes with its interval. Too few units in either arm, or no baseline to compare with,
  raises `not_enough_data`; there is no point estimate on its own.
- A held-out unit that shows spend is contaminated: the observation is refused.
- Nothing here pauses or changes a campaign. A person does that on the ads desk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from thallo.contracts.clock import Clock
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Campaign, SpendSnapshot
from thallo.extensions.holdout.records import HoldoutExperiment, HoldoutObservation, Mode
from thallo.extensions.holdout.stats import Lift, assign, bootstrap_lift

DEFAULT_FLOOR = Decimal("1000.00")  # EUR of recent spend; a client can set it higher, never below zero
DEFAULT_MIN_UNITS = 4  # per arm
HARD_MIN_UNITS = 3
LOOKBACK = timedelta(days=28)
_UNIT = {Mode.REGION: re.compile(r"^[A-Za-z0-9_-]{1,40}$"),
         Mode.WEEK: re.compile(r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$")}
_ARMS = ("holdout", "exposed")


class HoldoutError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Holdouts:
    tx: Any
    tenant_id: str
    clock: Clock

    def _user(self, user_id: str) -> None:
        if self.tx.get(AppUser, user_id) is None:
            raise HoldoutError("not_allowed", "this person may not do that for this client")

    def _experiment(self, experiment_id: str) -> HoldoutExperiment:
        e = self.tx.get(HoldoutExperiment, experiment_id)
        if e is None:
            raise HoldoutError("not_found", "no such experiment")
        return e

    def recent_spend(self, campaign_id: str, before: date) -> Decimal:
        rows = self.tx.list_all(SpendSnapshot, campaign_id=campaign_id)
        return sum((r.spend for r in rows if before - LOOKBACK <= r.day < before), Decimal(0))

    def create(self, *, campaign_id: str, mode: Mode, units: list[str], start_day: date, end_day: date,
               seed: int, created_by: str, spend_floor: Decimal = DEFAULT_FLOOR,
               min_units: int = DEFAULT_MIN_UNITS, holdout_share: float = 0.3) -> HoldoutExperiment:
        self._user(created_by)
        if self.tx.get(Campaign, campaign_id) is None:
            raise HoldoutError("not_found", "no such campaign")
        if spend_floor < 0 or min_units < HARD_MIN_UNITS or end_day < start_day or seed < 0:
            raise HoldoutError("bad_setting", "floor, minimum units, dates or seed are not valid")
        if any(not _UNIT[mode].match(u) for u in units):
            raise HoldoutError("bad_unit", f"a unit key does not fit a {mode.value} holdout")
        if len(set(units)) < 2 * min_units:
            raise HoldoutError("not_enough_data", "too few units to fill both arms")
        spent = self.recent_spend(campaign_id, start_day)
        if spent < spend_floor:
            raise HoldoutError("below_spend_floor", "recent spend is below the floor; the test would be too small "
                               "to read")
        arms = assign(units, holdout_share=holdout_share, seed=seed)
        if min(sum(1 for a in arms.values() if a == arm) for arm in _ARMS) < min_units:
            raise HoldoutError("not_enough_data", "the split leaves an arm below the minimum units")
        return self.tx.insert(HoldoutExperiment(
            id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id, campaign_id=campaign_id,
            mode=mode, start_day=start_day, end_day=end_day, spend_floor=spend_floor, min_units=min_units,
            seed=seed, assignment=arms, created_by=created_by))

    def observe(self, experiment_id: str, *, unit_key: str, spend: Decimal, outcomes: Decimal,
                recorded_by: str) -> HoldoutObservation:
        self._user(recorded_by)
        e = self._experiment(experiment_id)
        arm = e.assignment.get(unit_key)
        if arm is None:
            raise HoldoutError("bad_unit", "this unit is not in the experiment")
        if arm == "holdout" and spend > 0:
            raise HoldoutError("contaminated", "a held-out unit shows spend; the holdout did not hold")
        if any(o.unit_key == unit_key for o in self.tx.list_all(HoldoutObservation, experiment_id=experiment_id)):
            raise HoldoutError("duplicate", "this unit already has numbers")
        return self.tx.insert(HoldoutObservation(
            id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id,
            experiment_id=experiment_id, unit_key=unit_key, spend=spend, outcomes=outcomes,
            recorded_by=recorded_by))

    def report(self, experiment_id: str) -> Lift:
        e = self._experiment(experiment_id)
        seen = self.tx.list_all(HoldoutObservation, experiment_id=experiment_id)
        exposed = [o for o in seen if e.assignment.get(o.unit_key) == "exposed"]
        held = [o for o in seen if e.assignment.get(o.unit_key) == "holdout"]
        if len(exposed) < e.min_units or len(held) < e.min_units:
            raise HoldoutError("not_enough_data", "not enough units with numbers in each arm")
        if sum((o.spend for o in exposed), Decimal(0)) < e.spend_floor:
            raise HoldoutError("below_spend_floor", "the exposed units spent less than the floor; "
                               "too small to read")
        return bootstrap_lift([float(o.outcomes) for o in exposed], [float(o.outcomes) for o in held],
                              seed=e.seed)
