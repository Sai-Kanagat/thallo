# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Fixed, explicitly fictional market research fixtures for offline demos and tests."""
from __future__ import annotations

from datetime import UTC, datetime

from thallo.signals.market.models import MarketSignal, MarketSignalKind

FIXTURE_SIGNALS = (
    MarketSignal(
        signal_id="fixture-trend-001", kind=MarketSignalKind.TREND, topic="seasonal service queries",
        source="https://trends.mock.invalid/fixture/001",
        observed_at=datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
        captured_at=datetime(2026, 11, 21, 9, 0, tzinfo=UTC),
        evidence={"series": [12, 14, 19, 28], "status": "fictional fixture"}, fixture=True,
    ),
    MarketSignal(
        signal_id="fixture-ad-001", kind=MarketSignalKind.COMPETITOR_AD, topic="winter maintenance offer",
        source="https://ads.mock.invalid/fixture/001",
        observed_at=datetime(2026, 11, 22, 10, 0, tzinfo=UTC),
        captured_at=datetime(2026, 11, 22, 10, 5, tzinfo=UTC),
        evidence={"creative_summary": "fictional public ad library example", "status": "fictional fixture"},
        fixture=True,
    ),
)
