"""WP-39 on Postgres as the app role."""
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
from tests.wp39_concierge import cases
from thallo.contracts.actors import HumanActor
from thallo.contracts.enums import Language
from thallo.extensions.concierge import Concierge, ConciergeError, Kind, RateLimiter, Reason, wording

pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL unset: run scripts/ci.sh for database tests")


def test_round_trip_isolation_and_guards(database, urls, clock):
    import psycopg

    from thallo.store.rls import audit_rls

    a, user = _tenant(database, urls, "Alpha")
    b, _ = _tenant(database, urls, "Beta")
    who = {"actor": HumanActor(id=user.id, tenant_id=a.id, session_id="live"), "verifier": Verifier()}
    limiter = RateLimiter(clock)
    with database.tenant(a.id) as tx:
        claims = cases.seed(tx, clock, a.id, user.id)
        con = Concierge(tx, a.id, clock, limiter)
        con.enable(booking_url=cases.URL, **who)
        con.enable(booking_url=cases.URL, **who)
        con.add_topic(claims[0].id, cases.PHRASES, **who)
    with database.tenant(a.id) as tx:
        con = Concierge(tx, a.id, clock, limiter)
        r = con.reply("Quando aprite?", visitor_key="v", language=Language.EN)
        assert r.kind is Kind.ANSWER and cases.WORDING["it"] in r.text
        for _ in range(2):
            con.request_handover(contact="+39 333 1234567", untrusted_message="", reason=Reason.NO_SOURCE,
                                 language=Language.IT, consent=True, consent_version=wording.CONSENT_VERSION,
                                 visitor_key="v")
        con.close(con.open_handovers(**who)[0].id, **who)
        clock.advance(days=31)
        assert con.erase_due() == 1
        con.disable(**who)
    with database.tenant(b.id) as tx, pytest.raises(ConciergeError, match="off"):
        Concierge(tx, b.id, clock, limiter).reply("book", visitor_key="v", language=Language.EN)
    with pytest.raises(psycopg.errors.CheckViolation), database.tenant(a.id) as tx:
        tx.execute("UPDATE concierge_handover SET contact = 'x@y.it'")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), database.tenant(a.id) as tx:
        tx.execute("DELETE FROM concierge_handover")
    with database.tenant(a.id) as tx:  # more overdue rows than the store reads at once are still erased
        tx.execute("INSERT INTO concierge_handover (id, created_at, tenant_id, reason, language, contact, "
                   "consent_version, consent_at) SELECT "
                   "overlay(gen_random_uuid()::text placing '7' from 15)::uuid, "
                   "now(), %s, 'price', 'en', 'a@b.it', 'v', %s "
                   "FROM generate_series(1, 10050)", (a.id, clock.now()))
        con = Concierge(tx, a.id, clock, limiter)
        assert len(con.open_handovers(**who)) == 100
        page = con.open_handovers(limit=2, **who)
        assert con.open_handovers(limit=2, after=page[-1].id, **who)[0].id > page[-1].id
        clock.advance(days=30)
        assert con.erase_due() == 10050 and con.open_handovers(**who) == []
    try:
        with psycopg.connect(urls["admin"]) as conn:
            conn.execute("UPDATE system_setting SET system_paused = true")
        with database.tenant(a.id) as tx, pytest.raises(ConciergeError, match="paused"):
            Concierge(tx, a.id, clock, limiter).reply("book", visitor_key="v", language=Language.EN)
    finally:
        with psycopg.connect(urls["admin"]) as conn:
            conn.execute("UPDATE system_setting SET system_paused = false")
    with psycopg.connect(urls["admin"]) as conn:
        assert audit_rls(conn) == []
