# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Manual market research intake. A person supplies dated sources; no data is inferred."""
from __future__ import annotations

from thallo.connections.manual_base import ManualProvider, Outcome
from thallo.connections.registry import NoSettings, ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode


class ManualMarketResearch(ManualProvider):
    capability = Capability.RESEARCH
    name = "market_manual"

    def fulfil(self, request: c.Request) -> Outcome:
        assert isinstance(request, c.ResearchRequest)
        return Outcome(
            c.ResearchResult(items=()),
            title="Add dated market sources",
            steps=(
                "For each trend or public competitor ad, provide its source URL, observation date, "
                "capture date, and notes.",
            ),
            details={"query": request.query, "accepted_kinds": ["trend", "competitor_ad"]},
        )


def create(ctx: ProviderContext) -> ManualMarketResearch:
    return ManualMarketResearch(ctx.clock)


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.RESEARCH, "market_manual", ConnectionMode.MANUAL, create,
                      settings_schema=NoSettings)
