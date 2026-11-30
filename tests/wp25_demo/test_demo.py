from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from thallo.contracts.clock import FAKE_EPOCH
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.testing.contract_suite import assert_provider_contract
from thallo.demo import BUSINESS, SIMULATION_LABEL, DemoMonth, month_script, render_text
from thallo.demo.labels import Simulated
from thallo.demo.world import DAYS, HOSTILE

DEMO_DIR = Path(__file__).resolve().parents[2] / "thallo" / "demo"


def test_every_provider_is_a_mock_that_sends_nothing():
    m = DemoMonth()
    assert set(m.providers) == set(Capability)
    for p in m.providers.values():
        info = p.describe()
        assert info.mode is ConnectionMode.MOCK and not info.sends_externally
    assert_provider_contract(m.providers[Capability.TEXT], m.clock)


def test_month_replays_identically_on_the_fake_clock():
    a, b = DemoMonth().run_all(), DemoMonth().run_all()
    assert a == b
    assert a.day == DAYS and a.now == FAKE_EPOCH + timedelta(days=DAYS)


def test_month_content_and_zero_spend():
    s = DemoMonth().run_all()
    assert s.spent_eur == 0 and not any(r.sent_externally for r in s.records)
    assert s.enquiries == 10 and s.calls_offered == 4  # 9 scripted leads plus the hostile one
    assert s.simulated_pipeline_eur == BUSINESS.average_job_eur * 4
    assert all(r.mode is ConnectionMode.MOCK for r in s.records)
    assert {r.kind for r in s.records} == {e.kind for e in month_script()}


def test_step_by_step_matches_run_all_and_cannot_overrun():
    m = DemoMonth()
    for _ in range(DAYS):
        m.step()
    assert m.finished and m.screen() == DemoMonth().run_all()
    with pytest.raises(RuntimeError):
        m.step()


def test_hostile_text_is_data_only():
    m = DemoMonth()
    m.run_all()
    sent = [r for p in m.providers.values() for r in p.calls]
    hostile = [r for r in sent if HOSTILE in getattr(r, "untrusted_data", ())]
    assert len(hostile) == 1
    assert HOSTILE not in hostile[0].instructions
    for r in sent:
        assert all(t not in getattr(r, "instructions", "") for t in getattr(r, "untrusted_data", ()))


def test_every_output_is_labelled():
    s = DemoMonth().run_all()
    assert s.simulation is True and s.label == SIMULATION_LABEL and BUSINESS.simulation is True
    assert all(r.simulation and r.label == SIMULATION_LABEL for r in s.records)
    assert all(e.simulation for e in month_script())
    text = render_text(s).splitlines()
    assert text[0] == SIMULATION_LABEL and text[-1] == SIMULATION_LABEL
    # mid-month screens are labelled too
    m = DemoMonth()
    m.step()
    assert render_text(m.screen()).startswith(SIMULATION_LABEL)


def test_label_cannot_be_switched_off():
    with pytest.raises(ValidationError):
        Simulated(simulation=False)
    with pytest.raises(ValidationError):
        Simulated(label="real results")


def test_demo_code_has_no_network_or_system_clock():
    banned = {"httpx", "requests", "urllib", "socket", "aiohttp", "anthropic", "openai", "smtplib"}
    for path in DEMO_DIR.glob("*.py"):
        src = path.read_text()
        assert "datetime.now" not in src and "time.time" not in src
        for node in ast.walk(ast.parse(src)):
            names = [a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else \
                [(node.module or "").split(".")[0]] if isinstance(node, ast.ImportFrom) else []
            assert not banned & set(names), path.name


def test_demo_adds_no_table_or_route():
    root = DEMO_DIR.parents[1]
    assert not (root / "db" / "migrations" / "0044_wp25_demo.sql").exists()
    assert "demo" not in (root / "api" / "access.py").read_text().lower().replace("demonstr", "")
