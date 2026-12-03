from datetime import timedelta

import psycopg
import pytest

from tests.wp01_store.conftest import URL, clock, database, make_tenant, urls  # noqa: F401
from thallo.contracts.ids import new_id
from thallo.contracts.models import GrowthModel, Play
from thallo.extensions.webinar import WebinarSession, schedule_webinar

pytestmark = pytest.mark.skipif(not URL, reason="requires throwaway Postgres")


def test_monthly_reservation_and_tenant_isolation(database):  # noqa: F811
    tenant = make_tenant(database, "Webinar")
    other = make_tenant(database, "Other")
    test_clock = database.clock
    now = test_clock.now()
    details = dict(clock=test_clock, host="Ada", topic="Pump sizing",
                   starts_at=now + timedelta(days=3), ends_at=now + timedelta(days=3, hours=1))
    with database.tenant(tenant.id) as tx:
        play = tx.insert(Play(id=new_id(test_clock), created_at=now, tenant_id=tenant.id,
                              code="B", name="Expert services", booked_definition="Confirmed consultation"))
        tx.insert(GrowthModel(id=new_id(test_clock), created_at=now, tenant_id=tenant.id,
                              play_id=play.id, version=1, active=True))
        session = schedule_webinar(tx, **details)
    with pytest.raises(psycopg.errors.UniqueViolation), database.tenant(tenant.id) as tx:
        schedule_webinar(tx, **details)
    with database.tenant(tenant.id) as tx:
        assert tx.get(WebinarSession, session.id) == session
    with database.tenant(other.id) as tx:
        assert tx.get(WebinarSession, session.id) is None
