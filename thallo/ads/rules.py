# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Money rules (BUILD_PLAN 2.6). Plain arithmetic on Decimals, no database, no clock."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from thallo.contracts.enums import CampaignRole

STOP_MULTIPLE = Decimal(3)  # 3 x A with zero bookings
PACING_LIMIT = Decimal("1.5")
WEEKLY_STEP = Decimal("0.20")
RETARGETING_SHARE = Decimal("0.20")
MAX_APPLY_ATTEMPTS = 3
WEEK = timedelta(days=7)
# The plan's starting defaults, not benchmarks; retuned after 90 days of the client's own data.
TARGET_MULTIPLE = {
    CampaignRole.BRAND_SEARCH: Decimal("0.6"), CampaignRole.HIGH_INTENT_SEARCH: Decimal("0.6"),
    CampaignRole.LOCAL_SOCIAL: Decimal("1.0"), CampaignRole.BOOST: Decimal("1.0"),
    CampaignRole.RETARGETING: Decimal("0.8"), CampaignRole.ACCOUNT_LIST: Decimal("1.5"),
}


def should_stop(spend: Decimal, booked: int, allowable: Decimal | None) -> bool:
    return allowable is not None and allowable > 0 and booked == 0 and spend >= STOP_MULTIPLE * allowable


def over_pace(day_spend: Decimal, daily: Decimal | None) -> bool:
    return day_spend > PACING_LIMIT * (daily or Decimal(0))


def week_base(history: Sequence[tuple[datetime, Decimal]], now: datetime) -> Decimal | None:
    """The budget the 20% weekly step is measured from: the one in force a week ago, else the first
    one ever set. A pause (zero) does not reset it. None when no budget was ever set."""
    real = sorted((t, v) for t, v in history if v > 0)
    if not real:
        return None
    old = [v for t, v in real if t <= now - WEEK]
    return old[-1] if old else real[0][1]


def step_problem(to_daily: Decimal, history: Sequence[tuple[datetime, Decimal]], now: datetime) -> str | None:
    base = week_base(history, now)
    if base is None or to_daily <= base:
        return None
    if to_daily > base * (1 + WEEKLY_STEP):
        most = base * (1 + WEEKLY_STEP)
        return f"a campaign's budget moves by at most 20% a week; the most allowed now is {most:.2f}"
    return None


def retargeting_problem(role: CampaignRole, to_daily: Decimal, others: Decimal) -> str | None:
    if role is CampaignRole.RETARGETING and to_daily > RETARGETING_SHARE * (others + to_daily):
        return "retargeting may take at most 20% of the total daily budget"
    return None


__all__ = ["MAX_APPLY_ATTEMPTS", "PACING_LIMIT", "STOP_MULTIPLE", "TARGET_MULTIPLE", "over_pace",
           "retargeting_problem", "should_stop", "step_problem", "week_base"]
