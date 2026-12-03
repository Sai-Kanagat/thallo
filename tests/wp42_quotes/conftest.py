from __future__ import annotations

from dataclasses import dataclass

import pytest

from api.backend import MemoryBackend
from api.media_store import TenantMediaStore
from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import Language, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Tenant


@dataclass
class Mem:
    clock: FakeClock
    backend: MemoryBackend
    tenant: Tenant
    founder: AppUser


@pytest.fixture
def mem(tmp_path) -> Mem:
    clock = FakeClock(FAKE_EPOCH)
    backend = MemoryBackend(clock, TenantMediaStore(tmp_path))
    now = clock.now()
    tenant = Tenant(id=new_id(clock), created_at=now, operator_id=new_id(clock), name="Client", slug="client",
                    default_language=Language.EN, region_code="IT", currency="EUR")
    backend.add_tenant(tenant)
    with backend.tenant(tenant.id) as tx:
        founder = tx.insert(AppUser(id=new_id(clock), created_at=now, tenant_id=tenant.id,
                                    identity_id=new_id(clock), display_name="Founder", role=UserRole.FOUNDER))
    return Mem(clock, backend, tenant, founder)
