"""WP-52 on Postgres as the app role: migration 0056, insert-only tables, RLS, a real erasure that leaves the
append-only billing ledger intact. Skipped without DATABASE_URL (scripts/ci.sh starts one)."""
# ruff: noqa: F811
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.wp18_measure.test_postgres import (  # noqa: F401
    URL,
    Verifier,
    _tenant,
    clock,
    database,
    urls,
)
from tests.wp35_billing import cases
from tests.wp52_privacy.seed import EMAIL, seed
from thallo.contracts.actors import HumanActor
from thallo.contracts.ids import new_id
from thallo.contracts.models import Booking, Message, Person
from thallo.contracts.states import MessageState
from thallo.extensions.billing import Billing, LineKind
from thallo.extensions.privacy import (
    DataKind,
    Erasure,
    ErasureLog,
    ErasureRequest,
    Origin,
    Retention,
    RetentionPolicy,
    SubjectKind,
)
from thallo.extensions.privacy.coverage import ERASED

pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL unset: run scripts/ci.sh for database tests")


@pytest.fixture(autouse=True)
def no_network():  # talks to the local Postgres on purpose
    yield


def test_erasure_leaves_the_append_only_ledger_whole_and_the_tables_are_insert_only(database, urls, clock):
    import psycopg

    from thallo.store.rls import audit_rls

    a, user = _tenant(database, urls, "Alpha")
    b, _ = _tenant(database, urls, "Beta")
    clock.advance(days=45)
    who = {"actor": HumanActor(id=user.id, tenant_id=a.id, session_id="live"), "verifier": Verifier()}
    period, at = cases.last_month(clock)
    with database.tenant(a.id) as tx:
        s = seed(tx, clock, a.id, user.id, full=False)
        tx.insert(Booking(id=new_id(clock), created_at=clock.now(), tenant_id=a.id, lead_id=s["lead"].id,
                          kind="visit", starts_at=at, provider_ref="cal:ada.lovelace@example.org"))
        Billing(tx, a.id, clock).set_rate(LineKind.BOOKING, 500, **who)
    with database.tenant(a.id) as tx:
        bill = Billing(tx, a.id, clock)
        statement = bill.issue(period, bill.preview(period).content_sha256, **who)
        assert bill.audit(statement.id) == [] and len(bill.lines(statement.id)) == 1

    with database.tenant(a.id) as tx:
        req = Erasure(tx, a.id, clock).request(SubjectKind.EMAIL, EMAIL, **who)
    with database.tenant(a.id) as tx:
        done = Erasure(tx, a.id, clock).approve(req.id, SubjectKind.EMAIL, EMAIL, req.preview_sha256, **who)
    assert done.log.counts["person"] == 1 and done.log.counts["booking"] == 1

    with database.tenant(a.id) as tx:
        p = tx.get(Person, s["person"].id)
        assert (p.display_name, p.email, p.phone) == (ERASED, None, None)
        assert tx.get(Message, s["message"].id).state is MessageState.DISCARDED
        assert tx.get(Booking, tx.list_all(Booking)[0].id).provider_ref is None
        bill = Billing(tx, a.id, clock)  # the append-only line still points at the booking, and the hash holds
        assert bill.audit(statement.id) == [] and len(bill.lines(statement.id)) == 1
        assert Erasure(tx, a.id, clock).requests()[0][1].id == done.log.id
    with database.tenant(b.id) as tx:
        assert Erasure(tx, b.id, clock).requests() == [] and tx.list_all(ErasureLog) == []

    for sql in ("UPDATE erasure_log SET counts = '{}'", "DELETE FROM erasure_request",
                "UPDATE retention_policy SET days = 30", "TRUNCATE erasure_log", "DELETE FROM retention_policy"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), database.tenant(a.id) as tx:
            tx.execute(sql)
    with pytest.raises(psycopg.errors.UniqueViolation), database.tenant(a.id) as tx:  # one approval per request
        tx.insert(ErasureLog(id=new_id(clock), created_at=clock.now(), tenant_id=a.id, origin=Origin.REQUEST,
                             request_id=req.id, subject_kind=SubjectKind.EMAIL, subject_sha256=req.subject_sha256,
                             counts={}, content_sha256="a" * 64, approved_by=user.id, erased_at=clock.now()))
    with pytest.raises(psycopg.errors.CheckViolation), database.tenant(a.id) as tx:  # a request log with no approver
        tx.execute("INSERT INTO erasure_log (id, created_at, tenant_id, origin, request_id, subject_kind, "
                   "subject_sha256, counts, content_sha256, erased_at) SELECT gen_random_uuid(), now(), tenant_id, "
                   "'request', gen_random_uuid(), 'email', %s, '{}', %s, now() FROM erasure_request LIMIT 1",
                   ("a" * 64, "a" * 64))
    with pytest.raises(psycopg.errors.CheckViolation), database.tenant(a.id) as tx:
        tx.execute("INSERT INTO retention_policy (id, created_at, tenant_id, data_kind, days, set_by, set_at) "
                   "VALUES (gen_random_uuid(), now(), %s, 'message', 29, %s, now())", (a.id, user.id))
    with psycopg.connect(urls["admin"]) as conn:
        assert audit_rls(conn) == []
        for t in ("erasure_request", "erasure_log", "retention_policy"):
            assert conn.execute("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
                                (t,)).fetchone()[0]


def test_retention_job_on_postgres(database, urls, clock):
    a, user = _tenant(database, urls, "Gamma")
    clock.advance(days=45)
    who = {"actor": HumanActor(id=user.id, tenant_id=a.id, session_id="live"), "verifier": Verifier()}
    with database.tenant(a.id) as tx:
        s = seed(tx, clock, a.id, user.id, full=False)
        Retention(tx, a.id, clock).set_period(DataKind.MESSAGE, 60, **who)
        assert Retention(tx, a.id, clock).expired() == []
    clock.advance(days=61)
    with database.tenant(a.id) as tx:
        r = Retention(tx, a.id, clock)
        assert r.expired()[0].counts["message"] == 2
        logs = r.run()
        assert logs[0].origin is Origin.RETENTION and tx.get(Message, s["message"].id).body == ERASED
        assert r.run() == [] and len(tx.list_all(RetentionPolicy)) == 1
        assert tx.list_all(ErasureRequest) == []
    assert timedelta(days=1)
