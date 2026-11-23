"""WP-30 on Postgres as the app role: round trip, isolation, insert-only tables."""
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
from tests.wp30_subtract.cases import lose, weak_channel
from thallo.contracts.actors import HumanActor
from thallo.contracts.enums import Language
from thallo.contracts.models import Claim, Idea
from thallo.contracts.states import ClaimState, IdeaState
from thallo.extensions.subtract import (
    GraveyardEntry,
    SalesEntry,
    SubtractIdea,
    SubtractMemo,
    build_memo,
    graveyard,
    kill_idea,
    log_loss,
    log_question,
    propose_ideas,
    render,
)

pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL unset: run scripts/ci.sh for database tests")
TABLES = ("sales_entry", "subtract_idea", "graveyard_entry", "subtract_memo")


def test_round_trip_isolation_and_insert_only(database, urls, clock):
    import psycopg

    from thallo.store.rls import audit_rls

    a, user = _tenant(database, urls, "Alpha")
    b, other = _tenant(database, urls, "Beta")
    clock.advance(days=120)
    who = {"actor": HumanActor(id=user.id, tenant_id=a.id, session_id="live"), "verifier": Verifier()}
    with database.tenant(a.id) as tx:
        for _ in range(2):
            log_question(tx, clock, "How long does it last?", language=Language.EN, answer="About 6 hours.", **who)
        o = [lose(tx, clock, user.id) for _ in range(3)][0]
        log_loss(tx, clock, o.id, "Too expensive", language=Language.EN, **who)
        ideas = propose_ideas(tx, clock)
        assert len(ideas) == 2
        kill_idea(tx, clock, ideas[0].id, "covered already", **who)
        weak_channel(tx, clock, user.id)
        memo = build_memo(tx, clock)
    with database.tenant(a.id) as tx:
        stored = build_memo(tx, clock)
        assert stored.id == memo.id and len(stored.body["stops"]) == 1 and "facebook" in render(stored)
        assert tx.get(Idea, ideas[0].id).state is IdeaState.KILLED and graveyard(tx)[0].reason == "covered already"
        assert {c.state for c in tx.list_all(Claim)} == {ClaimState.CANDIDATE}
        assert propose_ideas(tx, clock) == []
    with database.tenant(b.id) as tx:
        for m in (SalesEntry, SubtractIdea, GraveyardEntry, SubtractMemo):
            assert tx.list_all(m) == []
    for t in TABLES:
        for stmt in (f"DELETE FROM {t}", f"UPDATE {t} SET created_at = now()"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), database.tenant(a.id) as tx:
                tx.execute(stmt)
    with pytest.raises(psycopg.errors.ForeignKeyViolation), database.tenant(b.id) as tx:
        tx.execute("INSERT INTO graveyard_entry (id, created_at, tenant_id, idea_id, reason, killed_by) VALUES "
                   "(gen_random_uuid(), now(), %s, %s, 'steal', %s)", (b.id, ideas[1].id, other.id))
    with psycopg.connect(urls["admin"]) as conn:
        assert audit_rls(conn) == []
