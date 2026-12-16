# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Offline provider serving fixed fictional market signal fixtures."""
from __future__ import annotations

from typing import Any

from thallo.connections.registry import NoSettings, ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.testing.mocks import MockProvider
from thallo.providers.research.market_fixtures import FIXTURE_SIGNALS


class FixtureMarketResearch(MockProvider):
    def run(self, request: c.Request) -> c.RunResult:
        result = super().run(request)
        assert isinstance(request, c.ResearchRequest)
        cutoff = request.published_before
        items: tuple[dict[str, Any], ...] = tuple(
            {
                "id": signal.signal_id,
                "kind": signal.kind.value,
                "topic": signal.topic,
                "url": str(signal.source),
                "published_on": signal.observed_at.date().isoformat(),
                "observed_at": signal.observed_at.isoformat(),
                "captured_at": signal.captured_at.isoformat(),
                "text": signal.model_dump_json(),
                "fixture": True,
                "untrusted": True,
            }
            for signal in FIXTURE_SIGNALS
            if cutoff is None or signal.observed_at.date() <= cutoff
        )
        return result.model_copy(update={"output": c.ResearchResult(items=items)})


def create(ctx: ProviderContext) -> FixtureMarketResearch:
    return FixtureMarketResearch(Capability.RESEARCH, ctx.clock, name="market_fixtures")


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.RESEARCH, "market_fixtures", ConnectionMode.MOCK, create,
                      settings_schema=NoSettings)
