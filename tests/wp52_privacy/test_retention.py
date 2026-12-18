"""Retention: periods per kind, a list step, a run step, the log. On the injected clock only."""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.wp52_privacy.seed import seed
from thallo.contracts.actors import HumanOnlyViolation, SystemActor
from thallo.contracts.models import Lead, Message, Person
from thallo.contracts.states import LeadState, MessageState
from thallo.engage.records import EngageItem
from thallo.extensions.newsletter.records import NewsletterSubscriber
from thallo.extensions.privacy import DataKind, ErasureLog, Origin, PrivacyError, Retention, run_retention
from thallo.extensions.privacy.coverage import ERASED
from thallo.extensions.privacy.records import RetentionPolicy
from thallo.nurture.records import EnrolmentState, NurtureEnrolment


def ret(tx, mem):  # noqa: ANN001, ANN201
    return Retention(tx, mem.tenant.id, mem.clock)


def who(mem, verifier):  # noqa: ANN001, ANN201
    return {"actor": mem.human(), "verifier": verifier}


def setup(mem, **over):  # noqa: ANN001, ANN201
    with mem.backend.tenant(mem.tenant.id) as tx:
        return seed(tx, mem.clock, mem.tenant.id, mem.founder.id, **over)


def periods(mem, verifier, **days):  # noqa: ANN001, ANN201
    with mem.backend.tenant(mem.tenant.id) as tx:
        for kind, n in days.items():
            ret(tx, mem).set_period(DataKind(kind), n, **who(mem, verifier))


def test_a_kind_with_no_period_never_expires(mem):
    setup(mem)
    mem.clock.advance(days=3000)
    with mem.backend.tenant(mem.tenant.id) as tx:
        assert ret(tx, mem).expired() == [] and ret(tx, mem).run() == []


def test_periods_are_human_only_bounded_and_the_newest_wins(mem, verifier):
    with mem.backend.tenant(mem.tenant.id) as tx:
        r = ret(tx, mem)
        with pytest.raises(HumanOnlyViolation):
            r.set_period(DataKind.MESSAGE, 90, actor=SystemActor(id="job"), verifier=verifier)
        for bad in (29, 3651, True, "90"):
            with pytest.raises(PrivacyError) as exc:
                r.set_period(DataKind.MESSAGE, bad, **who(mem, verifier))
            assert exc.value.code == "bad_days"
        r.set_period(DataKind.MESSAGE, 90, **who(mem, verifier))
        mem.clock.advance(seconds=5)
        r.set_period(DataKind.MESSAGE, 400, **who(mem, verifier))
        assert r.periods()[DataKind.MESSAGE].days == 400 and len(tx.list_all(RetentionPolicy)) == 2


def test_messages_past_their_period_are_listed_then_pseudonymised(mem, verifier):
    a = setup(mem)
    periods(mem, verifier, message=100)
    mem.clock.advance(days=99)
    with mem.backend.tenant(mem.tenant.id) as tx:
        assert ret(tx, mem).expired() == []  # not yet
    mem.clock.advance(days=2)
    with mem.backend.tenant(mem.tenant.id) as tx:
        listed = ret(tx, mem).expired()
        assert [(e.kind, e.counts["message"]) for e in listed] == [(DataKind.MESSAGE, 2)]
        assert tx.get(Message, a["message"].id).body != ERASED  # listing changes nothing
        logs = run_retention(tx, mem.tenant.id, mem.clock)
        assert [x.origin for x in logs] == [Origin.RETENTION] and logs[0].approved_by is None
        assert logs[0].subject_sha256 is None and logs[0].data_kind is DataKind.MESSAGE
        assert tx.get(Message, a["message"].id).body == ERASED
        assert tx.get(Message, a["message"].id).state is MessageState.DISCARDED
        assert tx.get(Person, a["person"].id).email is not None  # only messages were due
        assert run_retention(tx, mem.tenant.id, mem.clock) == []  # a second pass finds nothing
        assert len(tx.list_all(ErasureLog)) == 1


def test_engage_items_and_ended_subscriptions(mem, verifier):
    a = setup(mem)
    periods(mem, verifier, engage_item=60, newsletter_subscriber=60)
    mem.clock.advance(days=61)
    with mem.backend.tenant(mem.tenant.id) as tx:
        # the subscription is still live, so only the inbox item is due
        assert [e.kind for e in ret(tx, mem).expired()] == [DataKind.ENGAGE_ITEM]
        tx.update(NewsletterSubscriber, a["subscriber"].id, unsubscribed_at=mem.clock.now() - timedelta(days=61))
        assert [e.kind for e in ret(tx, mem).expired()] == [DataKind.ENGAGE_ITEM, DataKind.NEWSLETTER_SUBSCRIBER]
        ret(tx, mem).run()
        assert tx.get(EngageItem, a["item"].id).text == ERASED
        assert tx.get(NewsletterSubscriber, a["subscriber"].id).recipient.endswith("@erased.invalid")


def test_an_idle_lost_lead_is_erased_whole_a_won_one_never(mem, verifier):
    gone = setup(mem)
    kept = setup(mem, email="won@example.net", phone="+44 20 7946 0001", name="Grace Hopper")
    with mem.backend.tenant(mem.tenant.id) as tx:
        tx.update(Lead, gone["lead"].id, state=LeadState.LOST)
        tx.update(Lead, kept["lead"].id, state=LeadState.WON)
        tx.update(NurtureEnrolment, gone["enrolment"].id, state=EnrolmentState.DONE)
        tx.update(NewsletterSubscriber, gone["subscriber"].id, unsubscribed_at=mem.clock.now())
    periods(mem, verifier, lead=365)
    mem.clock.advance(days=366)
    with mem.backend.tenant(mem.tenant.id) as tx:
        listed = ret(tx, mem).expired()
        assert [e.kind for e in listed] == [DataKind.LEAD] and listed[0].counts["person"] == 1
        ret(tx, mem).run()
        assert tx.get(Person, gone["person"].id).email is None
        assert tx.get(Person, kept["person"].id).email == "won@example.net"


def test_a_live_subscription_or_active_sequence_keeps_an_idle_lead(mem, verifier):
    a = setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        tx.update(Lead, a["lead"].id, state=LeadState.PARKED)
    periods(mem, verifier, lead=365)
    mem.clock.advance(days=400)
    with mem.backend.tenant(mem.tenant.id) as tx:
        assert ret(tx, mem).expired() == []  # still subscribed and in an active sequence
