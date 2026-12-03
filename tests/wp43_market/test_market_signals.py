from datetime import UTC, datetime

import pytest

from thallo.connections.registry import ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import Capability, Channel, ConnectionMode
from thallo.contracts.testing.contract_suite import assert_provider_contract
from thallo.providers.research.market_fixtures import FIXTURE_SIGNALS
from thallo.providers.research.market_fixtures_provider import FixtureMarketResearch
from thallo.providers.research.market_manual import ManualMarketResearch
from thallo.signals.market import MarketSignal, MarketSignalKind, propose_slots


@pytest.fixture
def clock():
    return FakeClock(FAKE_EPOCH)


def test_fixture_and_manual_providers_pass_the_research_contract(clock):
    assert_provider_contract(FixtureMarketResearch(Capability.RESEARCH, clock, name="market_fixtures"), clock)
    assert_provider_contract(ManualMarketResearch(clock), clock)


def test_fixture_records_are_fixed_dated_and_explicitly_fictional(clock):
    provider = FixtureMarketResearch(Capability.RESEARCH, clock, name="market_fixtures")
    request = c.ResearchRequest(tenant_id="tenant", query="winter maintenance")
    first = provider.run(request).output
    second = provider.run(request).output
    assert first == second
    assert len(first.items) == len(FIXTURE_SIGNALS)
    assert all(item["fixture"] is True for item in first.items)
    assert all(item["observed_at"] and item["captured_at"] and item["url"] for item in first.items)


def test_market_mapper_only_emits_source_bound_plan_proposals(clock):
    proposals = propose_slots(FIXTURE_SIGNALS, clock)
    assert len(proposals) == len(FIXTURE_SIGNALS)
    assert [proposal.channel for proposal in proposals] == [Channel.WEBSITE, Channel.SOCIAL_ADS]
    for signal, proposal in zip(FIXTURE_SIGNALS, proposals, strict=True):
        assert proposal.proposal_only is True
        assert proposal.untrusted is True
        assert proposal.signal_id == signal.signal_id
        assert proposal.source == signal.source
        assert proposal.observed_at == signal.observed_at
        assert proposal.captured_at == signal.captured_at
        assert "claim" not in proposal.model_dump()
        assert "approval" not in proposal.model_dump()


def test_signal_requires_aware_ordered_timestamps():
    with pytest.raises(ValueError, match="captured_at cannot precede"):
        MarketSignal(
            signal_id="manual-1", kind=MarketSignalKind.TREND, topic="queries",
            source="https://source.example/trends", observed_at=datetime(2026, 11, 22, tzinfo=UTC),
            captured_at=datetime(2026, 11, 21, tzinfo=UTC),
        )


def test_provider_registration_keeps_fixture_and_manual_modes_separate():
    registry = ProviderRegistry()
    # Each package-specific registration is independently discoverable by the registry.
    from thallo.providers.research.market_fixtures_provider import register as register_fixture
    from thallo.providers.research.market_manual import register as register_manual

    register_fixture(registry)
    register_manual(registry)
    assert registry.get(Capability.RESEARCH, "market_fixtures").mode is ConnectionMode.MOCK
    assert registry.get(Capability.RESEARCH, "market_manual").mode is ConnectionMode.MANUAL


def test_provider_discovery_picks_up_wp43_modules():
    registry = ProviderRegistry.with_discovered()
    assert {"market_fixtures", "market_manual"}.issubset(registry.names(Capability.RESEARCH))
