# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Map untrusted market observations to proposal-only plan slot suggestions."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from thallo.contracts.clock import Clock
from thallo.contracts.enums import Channel
from thallo.signals.market.models import MarketSignal, MarketSignalKind, PlanSlotProposal


def propose_slots(signals: Iterable[MarketSignal], clock: Clock) -> tuple[PlanSlotProposal, ...]:
    """Suggest one slot per observation; never writes a plan slot or a claim."""
    proposals = []
    for signal in signals:
        channel = Channel.WEBSITE if signal.kind is MarketSignalKind.TREND else Channel.SOCIAL_ADS
        proposals.append(PlanSlotProposal(
            signal_id=signal.signal_id,
            channel=channel,
            suggested_for=clock.now() + timedelta(days=1),
            rationale=f"Review this {signal.kind.value.replace('_', ' ')} signal about {signal.topic}.",
            source=signal.source,
            observed_at=signal.observed_at,
            captured_at=signal.captured_at,
            evidence=dict(signal.evidence),
        ))
    return tuple(proposals)
