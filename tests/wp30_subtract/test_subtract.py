from __future__ import annotations

import pytest

from tests.wp30_subtract.cases import lose, weak_channel
from thallo.contracts.actors import HumanOnlyViolation, SystemActor
from thallo.contracts.enums import ClaimKind, Language, LossReason, RejectionReason, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Claim, Edit, Idea, Lead, Person, Source
from thallo.contracts.states import ClaimState, IdeaState, IllegalTransition
from thallo.extensions.subtract import (
    GraveyardEntry,
    SalesEntry,
    SubtractError,
    SubtractMemo,
    build_memo,
    buried,
    graveyard,
    groups,
    kill_idea,
    log_loss,
    log_question,
    propose_ideas,
    render,
)
from thallo.extensions.subtract.memo import NOTHING, evidence_ok
from thallo.extensions.subtract.mine import tokens
from thallo.measure.decide import propose_month
from thallo.measure.records import DecisionKind, DecisionProposal, DecisionState

Q = "How long does the battery last in winter?"


@pytest.fixture
def w(mem, verifier):  # noqa: F811
    with mem.backend.tenant(mem.tenant.id) as tx:
        yield mem, tx, {"actor": mem.human(), "verifier": verifier}


def ask(w, text=Q, **kw):
    mem, tx, who = w
    return log_question(tx, mem.clock, text, language=kw.pop("language", Language.EN), **who, **kw)


def test_question_is_never_a_claim_or_a_source(w):
    ask(w, "Is it true you are 50% cheaper?")
    assert w[1].list_all(Claim) == [] and w[1].list_all(Source) == []


def test_answer_numbers_become_unverified_candidates_with_span(w):
    e = ask(w, answer="The battery lasts 6 hours in the cold.")
    [c] = w[1].list_all(Claim)
    assert c.state is ClaimState.CANDIDATE and c.value == "6" and c.source_id == e.source_id
    assert c.verified_by is None and w[1].get(Source, e.source_id).untrusted


def test_answer_without_numbers_becomes_one_capability_candidate(w):
    ask(w, answer="We swap the battery at your home.")
    [c] = w[1].list_all(Claim)
    assert c.kind is ClaimKind.CAPABILITY and c.state is ClaimState.CANDIDATE
    assert c.value == c.source_span["text"] == "We swap the battery at your home."


@pytest.mark.parametrize("bad", ["call me at +39 333 123 4567", "mail a.b@example.com please", "x", "y" * 501,
                                 "reach me\u200b@\u200bhome a@b.it"])
def test_contact_details_and_bad_lengths_refused_before_any_write(w, bad):
    with pytest.raises(SubtractError):
        ask(w, answer=bad)
    with pytest.raises(SubtractError):
        ask(w, bad)
    assert w[1].list_all(SalesEntry) == [] and w[1].list_all(Source) == []


def test_machine_and_dead_session_and_unknown_lead_refused(w, verifier):  # noqa: F811
    mem, tx, _ = w
    for actor in (SystemActor(id="x"), mem.human("dead")):
        with pytest.raises(HumanOnlyViolation):
            log_question(tx, mem.clock, Q, language=Language.EN, actor=actor, verifier=verifier)
    with pytest.raises(SubtractError, match="no such lead"):
        ask(w, lead_id=new_id(mem.clock))


def test_two_askers_make_one_idea_once(w):
    mem, tx, _ = w
    ask(w)
    assert propose_ideas(tx, mem.clock) == []
    e = ask(w, "how long does the battery last in the winter", answer="It lasts 6 hours.")
    [idea] = propose_ideas(tx, mem.clock)
    assert idea.state is IdeaState.PROPOSED and idea.source_ids == [e.source_id] and "2 different" in idea.rationale
    ask(w)
    assert propose_ideas(tx, mem.clock) == []


def test_one_lead_asking_twice_is_one_asker(w):
    mem, tx, _ = w
    p = tx.insert(Person(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id))
    lead = tx.insert(Lead(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id, person_id=p.id))
    ask(w, lead_id=lead.id)
    ask(w, lead_id=lead.id)
    assert propose_ideas(tx, mem.clock) == []


def test_unrelated_and_other_language_questions_stay_apart(w):
    ask(w)
    ask(w, "Do you deliver to Modena?")
    ask(w, language=Language.IT)
    assert len(groups(w[1])) == 3


def test_tamil_words_stay_whole():
    assert len(tokens("விலை என்ன?")) == 2


def test_loss_reasons_need_three_deals_and_skip_unanswerable_ones(w):
    mem, tx, who = w
    for _ in range(2):
        lose(tx, mem.clock, mem.founder.id)
    for _ in range(5):
        lose(tx, mem.clock, mem.founder.id, LossReason.NO_RESPONSE)
    assert propose_ideas(tx, mem.clock) == []
    o = lose(tx, mem.clock, mem.founder.id)
    e = log_loss(tx, mem.clock, o.id, "Said it costs too much", language=Language.EN,
                 answer="The service plan covers 2 years.", **who)
    [idea] = propose_ideas(tx, mem.clock)
    assert idea.title == "Show what the price includes" and idea.source_ids == [e.source_id]
    assert e.loss_reason is LossReason.PRICE and len(tx.list_all(Claim)) == 1
    with pytest.raises(SubtractError, match="already"):
        log_loss(tx, mem.clock, o.id, "again", language=Language.EN, **who)
    with pytest.raises(SubtractError, match="no lost outcome"):
        log_loss(tx, mem.clock, new_id(mem.clock), "nothing", language=Language.EN, **who)


def _idea(w, title="Old idea", state=IdeaState.PROPOSED):
    mem, tx, _ = w
    from thallo.contracts.enums import FunnelStage
    return tx.insert(Idea(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id, title=title,
                          rationale="r", stage=FunnelStage.AWARENESS, state=state))


def test_killing_needs_an_approver_and_a_legal_state(w, verifier):  # noqa: F811
    mem, tx, who = w
    idea = _idea(w)
    seller = tx.insert(AppUser(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                               identity_id=new_id(mem.clock), display_name="S", role=UserRole.SELLER))
    from thallo.contracts.actors import HumanActor
    with pytest.raises(SubtractError, match="may not approve"):
        kill_idea(tx, mem.clock, idea.id, "not for us", verifier=verifier,
                  actor=HumanActor(id=seller.id, tenant_id=mem.tenant.id, session_id="live"))
    kill_idea(tx, mem.clock, idea.id, "not for us", **who)
    assert tx.get(Idea, idea.id).state is IdeaState.KILLED
    assert buried(tx, "old IDEA!").reason == "not for us" and buried(tx, "new") is None
    with pytest.raises(IllegalTransition):
        kill_idea(tx, mem.clock, idea.id, "again", **who)
    with pytest.raises(IllegalTransition):
        kill_idea(tx, mem.clock, _idea(w, state=IdeaState.BRIEFED).id, "late", **who)
    assert len(tx.list_all(GraveyardEntry)) == 1


def test_killed_group_never_returns(w):
    mem, tx, who = w
    ask(w), ask(w)
    [idea] = propose_ideas(tx, mem.clock)
    kill_idea(tx, mem.clock, idea.id, "already covered", **who)
    ask(w)
    assert propose_ideas(tx, mem.clock) == []


def _stop(tx):
    [p] = [p for p in tx.list_all(DecisionProposal) if p.kind is DecisionKind.STOP]
    return p


def test_memo_recommends_stop_with_evidence_once_and_applies_nothing(w):
    mem, tx, _ = w
    weak_channel(tx, mem.clock, mem.founder.id)
    memo = build_memo(tx, mem.clock)
    [s] = memo.body["stops"]
    assert "facebook" in s["summary"] and _stop(tx).state is DecisionState.PROPOSED
    text = render(memo)
    assert "10 pieces against 10" in text and "until a person signs" in text
    weak_channel(tx, mem.clock, mem.founder.id)
    assert build_memo(tx, mem.clock).id == memo.id


@pytest.mark.parametrize(("n", "days", "why"), [(10, 20, "under 60 days"), (7, 70, "minimum evidence")])
def test_thin_data_says_nothing_to_stop(w, n, days, why):
    mem, tx, _ = w
    weak_channel(tx, mem.clock, mem.founder.id, n, days)
    memo = build_memo(tx, mem.clock)
    assert memo.body["verdict"] == NOTHING and why in memo.body["why_nothing"] and NOTHING in render(memo)


@pytest.mark.parametrize("change", [{"state": DecisionState.DECLINED}, {"summary": "Stop everything"}])
def test_declined_or_tampered_proposal_is_left_out(w, change):
    mem, tx, _ = w
    weak_channel(tx, mem.clock, mem.founder.id)
    propose_month(tx, mem.clock)
    tx.update(DecisionProposal, _stop(tx).id, **change)
    assert build_memo(tx, mem.clock).body["stops"] == []


def test_evidence_rule_is_checked_again(w):
    mem, tx, _ = w
    weak_channel(tx, mem.clock, mem.founder.id)
    propose_month(tx, mem.clock)
    p = _stop(tx)
    assert evidence_ok(p)
    ev = p.evidence
    weak = {**ev, "last_touch": {**ev["last_touch"], "p_this_beats_rest": 0.3}}
    few = {**ev, "first_touch": {**ev["first_touch"], "rest": {**ev["first_touch"]["rest"], "pieces": 7}}}
    for bad in (weak, few, {}):
        assert not evidence_ok(p.model_copy(update={"evidence": bad}))


def test_signed_stop_and_rejections_reach_graveyard_and_memo_as_information(w):
    mem, tx, _ = w
    weak_channel(tx, mem.clock, mem.founder.id)
    from thallo.contracts.models import Variant
    v = tx.list_all(Variant)[0]
    tx.insert(Edit(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id, variant_id=v.id,
                   editor_id=mem.founder.id, before_text="a", after_text="a",
                   rejection_reason=RejectionReason.GENERIC))
    memo = build_memo(tx, mem.clock)
    assert memo.body["rejections_seen"] == {"generic": 1} and "for information only: generic 1" in render(memo)
    p = _stop(tx)
    tx.update(DecisionProposal, p.id, state=DecisionState.SIGNED, signed_by=mem.founder.id,
              signed_at=mem.clock.now())
    assert {b.kind for b in graveyard(tx)} == {"piece", "decision"}


def test_changed_memo_will_not_render(w):
    mem, tx, _ = w
    memo = build_memo(tx, mem.clock)
    with pytest.raises(ValueError, match="changed"):
        render(memo.model_copy(update={"body": {**memo.body, "verdict": "Stop all"}}))


def test_next_month_gets_its_own_memo(w):
    mem, tx, _ = w
    a = build_memo(tx, mem.clock)
    mem.clock.advance(days=32)
    assert build_memo(tx, mem.clock).period != a.period and len(tx.list_all(SubtractMemo)) == 2
