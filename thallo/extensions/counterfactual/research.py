"""Where evidence comes from: a person (manual floor) or the research connection (mock, or a provider later).

Both return raw items. Neither is trusted: the service screens every item again against the cut-off.
A billed call returns its one cost ledger row.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from thallo.connections.registry import ConnectionRegistry
from thallo.contracts import connection as c
from thallo.contracts.clock import Clock
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.ids import new_id
from thallo.contracts.models import CostEntry

COST_CAP_EUR = Decimal("3")  # module 34: EUR 1 to 3 a run


class ResearchError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Ask:
    url: str
    host: str
    cut_off: date


@dataclass(frozen=True)
class Findings:
    items: tuple[Any, ...]
    mode: str = "manual"  # manual | mock | hosted | local
    cost: CostEntry | None = None


Researcher = Callable[[Ask], Findings]


class ManualResearcher:
    """A person pastes pages with their address and publication date. Nothing is billed."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = tuple(items)

    def __call__(self, ask: Ask) -> Findings:
        return Findings(self._items, "manual")


class RegistryResearcher:
    def __init__(self, registry: ConnectionRegistry, tenant_id: str, clock: Clock) -> None:
        self.registry, self.tenant_id, self.clock = registry, tenant_id, clock

    def __call__(self, ask: Ask) -> Findings:
        req = c.ResearchRequest(tenant_id=self.tenant_id, query=ask.url, published_before=ask.cut_off,
                                idempotency_key=f"counterfactual:{ask.host}:{ask.cut_off.isoformat()}",
                                cost_cap_eur=COST_CAP_EUR)
        served = self.registry.run(self.tenant_id, req)
        if served.result.status != "done":
            raise ResearchError("pending_person", "the research connection is manual: paste dated pages instead")
        out = served.result.output
        if not isinstance(out, c.ResearchResult):
            raise ResearchError("research_failed", "the research connection did not return pages")
        cost = None
        if served.mode is not ConnectionMode.MANUAL:
            now = self.clock.now()
            cost = CostEntry(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                             capability=Capability.RESEARCH, provider=served.provider,
                             model=served.result.provenance.model, units=Decimal(len(out.items)),
                             cost_eur=served.result.cost_eur,
                             run_ref=f"counterfactual:{ask.host}:{ask.cut_off.isoformat()}",
                             subject_kind="counterfactual", subject_id=None, occurred_at=now)
        return Findings(tuple(out.items), served.mode.value, cost)


__all__ = ["COST_CAP_EUR", "Ask", "Findings", "ManualResearcher", "RegistryResearcher", "ResearchError",
           "Researcher"]
