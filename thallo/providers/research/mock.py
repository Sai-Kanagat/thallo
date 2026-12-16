# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Deterministic mock for the research capability: no outside calls, no cost.

It answers like a well-behaved provider: every item carries `published_on` and every date is before the
request's `published_before`. A service must still re-check, and its tests use a stub that does not behave.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from thallo.connections.registry import NoSettings, ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.testing.mocks import MockProvider

CAPABILITY = Capability.RESEARCH
_HOST = re.compile(r"^https://([a-z0-9.-]+)")
_PAGES = (
    ("", "About", "The company makes small-batch goods for local shops and sells them by the box. "
                  "It was started by two friends who wanted shorter supply chains."),
    ("press.", "Press", "The team opened a second workshop to keep up with orders from nearby towns. "
                        "Visitors can book a short tour of the workshop on weekday mornings."),
    ("blog.", "Blog", "Customers asked for a refill option, so the shop now takes empty jars back for reuse. "
                      "The refill scheme started with three products and is open to every shop."),
    ("", "Prices", "A starter box costs less than a restaurant lunch and ships within three working days. "
                   "Orders placed before noon leave the workshop the same day."),
    ("news.", "News", "The owners joined a regional food fair to meet new shops and share their recipes. "
                      "They plan to publish the recipes on the website for anyone to use."),
)


class MockResearch(MockProvider):
    def run(self, request: c.Request) -> c.RunResult:
        result = super().run(request)
        assert isinstance(request, c.ResearchRequest)
        m = _HOST.match(request.query.lower())
        host = m.group(1) if m else "mock.invalid"
        end = request.published_before or self.clock.now().date()
        items: list[dict[str, Any]] = []
        for i, (prefix, title, text) in enumerate(_PAGES):
            day: date = end - timedelta(days=30 * (i + 1))
            items.append({"url": f"https://{prefix}{host}/{title.lower()}", "published_on": day.isoformat(),
                          "fetched_at": self.clock.now().isoformat(), "text": text})
        return result.model_copy(update={"output": c.ResearchResult(items=tuple(items))})


def create(ctx: ProviderContext) -> MockResearch:
    return MockResearch(CAPABILITY, ctx.clock, name="mock")


def register(registry: ProviderRegistry) -> None:
    registry.register(CAPABILITY, "mock", ConnectionMode.MOCK, create, settings_schema=NoSettings)
