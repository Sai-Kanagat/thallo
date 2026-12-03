"""WP-48 posting window estimates: sparse buckets shrink to channel evidence."""
from datetime import timedelta

import pytest

from api.backend import MemoryBackend
from api.media_store import TenantMediaStore
from tests.wp17_planner.seed import CHANNEL, published_piece
from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import FunnelStage, Language, MetricDay
from thallo.contracts.ids import new_id
from thallo.contracts.models import Asset, Bundle, MetricSnapshot, Publication, Tenant, Variant
from thallo.planner.timing import recommend


@pytest.fixture
def env(tmp_path):
    clock = FakeClock(FAKE_EPOCH)
    backend = MemoryBackend(clock, TenantMediaStore(tmp_path))
    tenant = Tenant(id=new_id(clock), created_at=clock.now(), operator_id=new_id(clock), name="Shop", slug="shop",
                    default_language=Language.IT, region_code="IT", currency="EUR", timezone="Europe/Rome")
    backend.add_tenant(tenant)
    return clock, backend, tenant


def _record(tx, clock, tenant_id, clicks, *, next_day=False):
    brief = published_piece(tx, clock, CHANNEL, FunnelStage.CONSIDERATION, links=clicks)
    asset = next(a for a in tx.list_all(Asset) if a.brief_id == brief.id)
    bundle = next(b for b in tx.list_all(Bundle) if b.asset_id == asset.id)
    variant = next(v for v in tx.list_all(Variant) if v.bundle_id == bundle.id)
    pub = next(p for p in tx.list_all(Publication) if p.variant_id == variant.id)
    if next_day:
        tx.update(Publication, pub.id, sent_at=pub.sent_at + timedelta(days=1, hours=3))
        pub = tx.get(Publication, pub.id)
    tx.insert(MetricSnapshot(id=new_id(clock), created_at=clock.now(), tenant_id=tenant_id,
        publication_id=pub.id, day=MetricDay.D14, metrics={"impressions": 1000, "clicks": clicks},
        pulled_at=clock.now()))


def test_recommendation_requires_two_populated_windows_and_shrinks_small_samples(env):
    clock, backend, tenant = env
    with backend.tenant(tenant.id) as tx:
        for clicks in (20, 22, 18):
            _record(tx, clock, tenant.id, clicks)
        for clicks in (4, 5, 3):
            _record(tx, clock, tenant.id, clicks, next_day=True)
        result = recommend(tx, CHANNEL, "Europe/Rome", min_publications=3)
        assert result.estimate is not None
        assert result.estimate.publications == 3
        assert result.estimate.posterior_ctr < 0.02
        assert result.estimate.posterior_ctr > result.estimate.lower_95


def test_no_recommendation_without_two_eligible_windows(env):
    clock, backend, tenant = env
    with backend.tenant(tenant.id) as tx:
        assert recommend(tx, CHANNEL, tenant.timezone).estimate is None
