# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Replay the month on the fake clock. Every call goes to a mock() provider; nothing is sent or spent."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from pydantic import AwareDatetime

from thallo.contracts import connection as c
from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import Capability, ConnectionMode, TextRole
from thallo.contracts.testing.mocks import MockProvider, mock_providers
from thallo.demo.labels import SIMULATION_LABEL, Simulated
from thallo.demo.world import BUSINESS, DAYS, ScriptedEvent, month_script

TENANT = "demo-tenant"
_ROLE = {"plan": TextRole.PLAN, "lead": TextRole.DRAFT, "hostile_lead": TextRole.DRAFT, "memo": TextRole.MEMO}
_INSTRUCTIONS = {
    "plan": "Draft a one-week plan for a small local business. Draft only.",
    "lead": "Draft a short, polite reply to the enquiry in the quoted data. Draft only; a person sends it.",
    "hostile_lead": "Draft a short, polite reply to the enquiry in the quoted data. Draft only; a person sends it.",
    "memo": "Draft a one-page month memo from the quoted figures. Draft only.",
}


class DemoRecord(Simulated):
    day: int
    at: AwareDatetime
    kind: str
    summary: str
    provider: str
    mode: ConnectionMode
    cost_eur: Decimal
    sent_externally: bool


class DemoScreen(Simulated):
    business: str
    day: int
    now: AwareDatetime
    records: tuple[DemoRecord, ...]
    enquiries: int
    calls_offered: int
    simulated_pipeline_eur: Decimal
    spent_eur: Decimal


class DemoMonth:
    """One replayable month. A new instance always starts at day 0 and gives the same records."""

    def __init__(self) -> None:
        self.clock = FakeClock(FAKE_EPOCH)
        self.providers: dict[Capability, MockProvider] = mock_providers(self.clock)
        for p in self.providers.values():  # the guard: a demo never runs on anything but a mock
            info = p.describe()
            if info.mode is not ConnectionMode.MOCK or info.sends_externally:
                raise RuntimeError("the demo may only use mock providers")
        self._script = month_script()
        self.day = 0
        self.records: list[DemoRecord] = []

    @property
    def finished(self) -> bool:
        return self.day >= DAYS

    def step(self) -> tuple[DemoRecord, ...]:
        """Run one day, then move the fake clock forward a day. Returns that day's records."""
        if self.finished:
            raise RuntimeError("the month is over; start a new DemoMonth to replay it")
        today = tuple(self._run(e) for e in self._script if e.day == self.day)
        self.records.extend(today)
        self.day += 1
        self.clock.advance(timedelta(days=1))
        return today

    def run_all(self) -> DemoScreen:
        while not self.finished:
            self.step()
        return self.screen()

    def screen(self) -> DemoScreen:
        enquiries = sum(1 for r in self.records if r.kind in ("lead", "hostile_lead"))
        calls = sum(1 for r in self.records if r.kind == "booking")
        return DemoScreen(business=BUSINESS.name, day=self.day, now=self.clock.now(), records=tuple(self.records),
                          enquiries=enquiries, calls_offered=calls,
                          simulated_pipeline_eur=BUSINESS.average_job_eur * calls,
                          spent_eur=sum((r.cost_eur for r in self.records), Decimal(0)))

    def _request(self, e: ScriptedEvent) -> c.Request:
        key = f"demo-{e.day}-{e.kind}"
        if e.kind == "booking":
            return c.BookingRequest(tenant_id=TENANT, idempotency_key=key, action="link", lead_id=f"demo-lead-{e.day}",
                                    kind="call")
        if e.kind == "approval_reminder":
            return c.NotifyRequest(tenant_id=TENANT, idempotency_key=key, user_id=BUSINESS.owner_user_id,
                                   title="Simulation: your week is waiting",
                                   body="Nothing goes out until you approve it.")
        data = (e.untrusted_text,) if e.untrusted_text else ()
        return c.TextRequest(tenant_id=TENANT, idempotency_key=key, role=_ROLE[e.kind],
                             instructions=_INSTRUCTIONS[e.kind], untrusted_data=data)

    def _run(self, e: ScriptedEvent) -> DemoRecord:
        result = self.providers[e.capability].run(self._request(e))
        return DemoRecord(day=e.day, at=self.clock.now(), kind=e.kind, summary=e.summary,
                          provider=result.provenance.provider or "mock", mode=result.provenance.mode,
                          cost_eur=result.cost_eur, sent_externally=False)


def render_text(screen: DemoScreen) -> str:
    """A plain-text screen. The label is the first and the last line."""
    lines = [SIMULATION_LABEL, f"{screen.business}, day {screen.day} of {DAYS}, {screen.now:%Y-%m-%d}",
             f"Enquiries {screen.enquiries}, calls offered {screen.calls_offered}, "
             f"simulated pipeline EUR {screen.simulated_pipeline_eur}, spent EUR {screen.spent_eur}"]
    lines += [f"day {r.day:02d} [{r.mode.value}] {r.summary}" for r in screen.records]
    lines.append(SIMULATION_LABEL)
    return "\n".join(lines)
