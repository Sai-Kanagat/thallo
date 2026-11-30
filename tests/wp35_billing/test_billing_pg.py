"""WP-35 on Postgres as the app role."""
# ruff: noqa: F811
from __future__ import annotations

import pytest

from tests.wp18_measure.test_postgres import (  # noqa: F401
    URL,
    Verifier,
    _tenant,
    clock,
    database,
    no_network,
    urls,
)
from tests.wp35_billing import cases
from thallo.contracts.actors import HumanActor
from thallo.contracts.ids import new_id
from thallo.extensions.billing import Billing, BillingLine, LineKind

pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL unset: run scripts/ci.sh for database tests")


def test_round_trip_append_only_links_and_isolation(database, urls, clock):
    import psycopg

    from thallo.store.rls import audit_rls

    a, user = _tenant(database, urls, "Alpha")
    b, _ = _tenant(database, urls, "Beta")
    clock.advance(days=45)
    who = {"actor": HumanActor(id=user.id, tenant_id=a.id, session_id="live"), "verifier": Verifier()}
    period, at = cases.last_month(clock)
    with database.tenant(a.id) as tx:
        bill = Billing(tx, a.id, clock)
        for kind, cents in zip(LineKind, (100, 250, 4000), strict=True):
            bill.set_rate(kind, cents, **who)
        app = cases.approval(tx, clock, a.id, user.id, at)
    with database.tenant(a.id) as tx:  # publications need a real variant; the booking and approval are enough here
        bill = Billing(tx, a.id, clock)
        s = bill.issue(period, bill.preview(period).content_sha256, **who)
        assert bill.audit(s.id) == [] and [ln.approval_id for ln in bill.lines(s.id)] == [app.id]
    with database.tenant(b.id) as tx:
        assert Billing(tx, b.id, clock).statements() == []
    for sql in ("UPDATE billing_line SET amount_cents = 1", "DELETE FROM billing_statement",
                "UPDATE billing_rate SET amount_cents = 1", "TRUNCATE billing_line"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), database.tenant(a.id) as tx:
            tx.execute(sql)
    with pytest.raises(psycopg.errors.CheckViolation), database.tenant(a.id) as tx:  # a line with no link
        tx.execute("INSERT INTO billing_line (id, created_at, tenant_id, statement_id, kind, amount_cents, earned_at) "
                   "SELECT gen_random_uuid(), now(), tenant_id, id, 'approval', 5, now() FROM billing_statement")
    with pytest.raises(psycopg.errors.UniqueViolation), database.tenant(a.id) as tx:  # one record, one line
        tx.insert(BillingLine(id=new_id(clock), created_at=clock.now(), tenant_id=a.id, statement_id=s.id,
                              kind=LineKind.APPROVAL, approval_id=app.id, amount_cents=5, earned_at=clock.now()))
    with psycopg.connect(urls["admin"]) as conn:
        assert audit_rls(conn) == []
