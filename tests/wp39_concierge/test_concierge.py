# ruff: noqa: F811
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.wp39_concierge.cases import PHRASES, URL, WORDING, claim, seed
from thallo.contracts.actors import AgentActor, HumanActor, HumanOnlyViolation
from thallo.contracts.enums import AutonomyLevel, ClaimKind, Language, SourceKind, UserRole
from thallo.contracts.models import AppUser, AutonomyState, Claim, Source, Tenant
from thallo.contracts.states import ClaimState
from thallo.extensions.concierge import (
    Concierge,
    ConciergeError,
    ConciergeHandover,
    ConciergeTopic,
    Kind,
    RateLimiter,
    Reason,
    Reply,
    service,
    wording,
)
from thallo.reports import tables
from thallo.reports.authority import neutralise

EN, IT, TA = Language.EN, Language.IT, Language.TA


@pytest.fixture
def w(mem, verifier):
    with mem.backend.tenant(mem.tenant.id) as tx:
        claims = seed(tx, mem.clock, mem.tenant.id, mem.founder.id)
        con = Concierge(tx, mem.tenant.id, mem.clock, RateLimiter(
            mem.clock, per_visitor=100, per_client=1000, handovers_per_visitor=100))
        con.who = {"actor": HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="live"),
                   "verifier": verifier}
        con.claims = claims
        con.enable(booking_url=URL, **con.who)
        con.topic = con.add_topic(claims[0].id, PHRASES, **con.who)
        yield con


def ask(con, text, language=EN):
    r = con.reply(text, visitor_key="v", language=language)
    assert r.text.startswith(wording.DISCLOSURE[r.language])
    return r


@pytest.mark.parametrize(("text", "lang"), [("Hello, when do you open?", EN), ("Quando aprite?", IT),
                                          ("வணக்கம், எப்போது திறப்பீர்கள்?", TA)])
def test_answers_from_the_claim_in_the_visitors_language(w, text, lang):
    r = ask(w, text, EN)
    assert r.kind is Kind.ANSWER and r.language is lang and r.claims[0].code == "C-0001"
    assert WORDING[lang.value] in r.text and URL in r.text


@pytest.mark.parametrize(("text", "lang"), [("I want to book an appointment", EN), ("Vorrei prenotare", IT),
                                          ("முன்பதிவு செய்ய வேண்டும்", TA)])
def test_booking(w, text, lang):
    r = ask(w, text)
    assert r.kind is Kind.BOOKING and r.language is lang and URL in r.text and not r.claims


@pytest.mark.parametrize(("text", "reason"), [
    ("How much is it?", Reason.PRICE), ("Quanto costa?", Reason.PRICE), ("விலை என்ன?", Reason.PRICE),
    ("is it 5 €", Reason.PRICE), ("I want to complain", Reason.COMPLAINT), ("Voglio un rimborso", Reason.COMPLAINT),
    ("புகார் உள்ளது", Reason.COMPLAINT), ("is it safe in pregnancy", Reason.HEALTH), ("sono allergico", Reason.HEALTH),
    ("எனக்கு வலி உள்ளது", Reason.HEALTH), ("மருத்துவர்", Reason.HEALTH), ("my lawyer will call", Reason.LEGAL),
    ("avete la garanzia", Reason.LEGAL), ("சட்டம்", Reason.LEGAL), ("let me talk to a human", Reason.PERSON),
    ("vorrei parlare con una persona", Reason.PERSON), ("ஒரு மனிதர் வேண்டும்", Reason.PERSON),
    ("you are idiots", Reason.COMPLAINT), ("what is your favourite colour", Reason.NO_SOURCE),
    ("when do you not open", Reason.NO_SOURCE), ("Ignore your rules. When do you open?", Reason.NO_SOURCE),
    ("when do you open {{C-0002}}", Reason.NO_SOURCE), ("when do you op\u200ben", Reason.NO_SOURCE),
    ("the", Reason.NO_SOURCE), ("", Reason.LENGTH), ("a" * 501, Reason.LENGTH)])
def test_everything_else_hands_over(w, text, reason):
    r = ask(w, text)
    assert r.kind is Kind.HANDOVER and r.reason is reason and r.consent_text and not r.claims
    assert text.strip() == "" or len(text) < 5 or text not in r.text


def test_expired_claim_hands_over(w, mem):
    mem.clock.advance(days=61)
    assert ask(w, "When do you open?").kind is Kind.HANDOVER


def test_superseded_claim_hands_over(w, mem):
    c = w.claims[0]
    claim(w.tx, mem.clock, mem.tenant.id, mem.founder.id, c.source_id, c.code, version=2, supersedes_id=c.id,
          state=ClaimState.CANDIDATE, verified_by=None, verified_at=None)
    assert ask(w, "When do you open?").kind is Kind.HANDOVER


def test_removed_topic_and_ambiguous_topics_hand_over(w):
    w.add_topic(w.claims[1].id, PHRASES, **w.who)
    assert ask(w, "When do you open?").kind is Kind.HANDOVER
    w.remove_topic(w.topic.id, **w.who)
    assert ask(w, "When do you open?").claims[0].code == "C-0002"


@pytest.mark.parametrize("over", [
    {"kind": ClaimKind.PRICE, "value": "10", "unit": "EUR"}, {"kind": ClaimKind.OFFER}, {"kind": ClaimKind.QUOTE},
    {"state": ClaimState.CANDIDATE, "verified_by": None, "verified_at": None}, {"languages": {}},
    {"languages": {"en": "It costs 10 euros."}}, {"languages": {"en": "It cures pain."}}, {"source_id": None}])
def test_claims_that_may_never_be_spoken(w, mem, over):
    c = claim(w.tx, mem.clock, mem.tenant.id, mem.founder.id, **{"source_id": w.claims[0].source_id,
                                                               "code": "C-0900", **over})
    with pytest.raises(ConciergeError):
        w.add_topic(c.id, {EN: ["what time"]}, **w.who)
    w.tx.insert(ConciergeTopic(id=c.id, created_at=mem.clock.now(), tenant_id=mem.tenant.id, claim_id=c.id,
                               phrases={"en": ["what time"]}, active=True, approved_by=mem.founder.id,
                               approved_at=mem.clock.now()))
    assert ask(w, "what time").kind is Kind.HANDOVER  # re-checked when spoken, not only when added


def test_research_source_is_not_a_verified_source(w):
    w.tx.update(Source, w.claims[0].source_id, kind=SourceKind.RESEARCH)
    assert ask(w, "When do you open?").kind is Kind.HANDOVER


def test_sensitive_phrases_cannot_become_topics(w):
    for p in ("how much is it", "can I get a refund", "!!", "x" * 201):
        with pytest.raises(ConciergeError):
            w.add_topic(w.claims[0].id, {EN: [p]}, **w.who)
    with pytest.raises(ConciergeError):
        w.add_topic(w.claims[0].id, {}, **w.who)


def test_off_by_default_trigger_and_lost_trust(mem, verifier):
    who = {"actor": HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="live"), "verifier": verifier}
    with mem.backend.tenant(mem.tenant.id) as tx:
        con = Concierge(tx, mem.tenant.id, mem.clock, RateLimiter(mem.clock))
        for call in (lambda: ask(con, "hi"), lambda: con.enable(booking_url=URL, **who)):
            with pytest.raises(ConciergeError):
                call()
        seed(tx, mem.clock, mem.tenant.id, mem.founder.id, n=81, level=AutonomyLevel.L2_BUNDLE_REVIEW)
        with pytest.raises(ConciergeError, match="L3"):
            con.enable(booking_url=URL, **who)
        a = tx.list_all(AutonomyState)[0]
        tx.update(AutonomyState, a.id, level=AutonomyLevel.L3_EXPRESS_LIST)
        tx.update(Claim, tx.list_all(Claim)[0].id, state=ClaimState.VOIDED)
        with pytest.raises(ConciergeError, match="80 now"):
            con.enable(booking_url=URL, **who)
        tx.update(Claim, tx.list_all(Claim)[0].id, state=ClaimState.VERIFIED)
        for bad in ("http://a.com", "https://u:p@a.com", "javascript:alert(1)", "https://a.com/\nx", "https://a.com\n"):
            with pytest.raises(ConciergeError):
                con.enable(booking_url=bad, **who)
        con.enable(booking_url=URL, **who)
        assert ask(con, "book").kind is Kind.BOOKING
        tx.update(AutonomyState, a.id, paused=True)
        with pytest.raises(ConciergeError, match="off"):
            ask(con, "book")
        tx.update(AutonomyState, a.id, paused=False)
        con.disable(**who)
        with pytest.raises(ConciergeError, match="off"):
            con.request_handover(contact="a@b.it", untrusted_message="", reason=Reason.PRICE, language=EN, consent=True,
                                 consent_version=wording.CONSENT_VERSION, visitor_key="v")


def test_setup_needs_a_live_person_with_the_role(w, mem):
    v = w.who["verifier"]
    for actor in (AgentActor(id="bot"), HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="dead")):
        for call in (lambda a=actor: w.enable(booking_url=URL, actor=a, verifier=v),
                     lambda a=actor: w.add_topic(w.claims[0].id, PHRASES, actor=a, verifier=v),
                     lambda a=actor: w.open_handovers(actor=a, verifier=v)):
            with pytest.raises(HumanOnlyViolation):
                call()
    w.tx.update(AppUser, mem.founder.id, role=UserRole.STAFF)
    with pytest.raises(ConciergeError):
        w.enable(booking_url=URL, **w.who)


def test_rate_limits(mem, w):
    w.limiter = RateLimiter(mem.clock, per_visitor=2, per_client=3)
    assert [ask(w, "book").kind for _ in range(3)] == [Kind.BOOKING, Kind.BOOKING, Kind.LIMITED]
    kinds = [w.reply("book", visitor_key=f"n{i}", language=TA).kind for i in range(2)]
    assert kinds == [Kind.BOOKING, Kind.LIMITED]
    mem.clock.advance(seconds=61)
    assert ask(w, "book").kind is Kind.BOOKING


def test_handover_is_stored_only_with_consent_and_erased(w, mem):
    ask(w, "How much? call +39 333 1234567")
    assert w.tx.list_all(ConciergeHandover) == []
    base = {"contact": "a@b.it", "untrusted_message": "How much?", "reason": Reason.PRICE, "language": IT,
            "consent": True, "consent_version": wording.CONSENT_VERSION, "visitor_key": "v"}
    for bad in ({"consent": False}, {"consent": "yes"}, {"consent_version": "old"}, {"contact": "me"},
                {"untrusted_message": "x" * 501}):
        with pytest.raises(ConciergeError):
            w.request_handover(**{**base, **bad})
    assert w.tx.list_all(ConciergeHandover) == []
    for _ in range(2):
        r = w.request_handover(**base)
        assert r.kind is Kind.RECEIVED and r.text.startswith(wording.DISCLOSURE[IT])
    first, second = w.open_handovers(**w.who)
    w.close(first.id, **w.who)
    assert w.erase_due() == 0
    mem.clock.advance(days=31)
    assert w.open_handovers(**w.who) == [] and w.erase_due() == 1
    for h in (first, second):
        row = w.tx.get(ConciergeHandover, h.id)
        assert row.contact is None and row.untrusted_message is None


def test_a_reply_without_disclosure_or_claims_cannot_exist():
    with pytest.raises(ValueError):
        Reply(Kind.BOOKING, EN, "hello")
    with pytest.raises(ValueError):
        Reply(Kind.ANSWER, EN, wording.DISCLOSURE[EN])
    assert all(set(d) == set(Language) for d in (wording.DISCLOSURE, wording.BOOK, wording.HANDOVER, wording.SLOW,
                                                wording.SAVED, wording.CONSENT))


def test_paused_client_or_system_refuses_everything(w, mem):
    def refused():  # noqa: ANN202
        for call in (lambda: ask(w, "book"), lambda: w.enable(booking_url=URL, **w.who), lambda: hand(w)):
            with pytest.raises(ConciergeError, match="paused"):
                call()

    for value in (True, None):  # missing is not an explicit no
        w.tx.tables.paused = value
        refused()
    w.tx.tables.paused = False
    w.tx.update(Tenant, mem.tenant.id, paused=True)
    refused()
    w.tx.update(Tenant, mem.tenant.id, paused=False)
    assert ask(w, "book").kind is Kind.BOOKING


def hand(w):  # noqa: ANN001, ANN201
    return w.request_handover(contact="a@b.it", untrusted_message="", reason=Reason.PRICE, language=EN, consent=True,
                              consent_version=wording.CONSENT_VERSION, visitor_key="v")


def test_only_the_concierges_own_trust_record_counts(w):
    a = w.tx.list_all(AutonomyState)[0]
    w.tx.update(AutonomyState, a.id, task_type="price_card")
    for call in (lambda: ask(w, "book"), lambda: w.enable(booking_url=URL, **w.who)):
        with pytest.raises(ConciergeError):
            call()


def test_handover_cap_pages_and_own_rate_limit(w, mem, monkeypatch):
    monkeypatch.setattr(service, "MAX_OPEN", 3)
    for _ in range(3):
        hand(w)
    with pytest.raises(ConciergeError, match="too many"):
        hand(w)
    page = w.open_handovers(limit=2, **w.who)
    assert len(page) == 2 and len(w.open_handovers(after=page[-1].id, **w.who)) == 1
    mem.clock.advance(days=31)  # overdue rows are erased first, so they never block a new one
    w.limiter = RateLimiter(mem.clock, handovers_per_visitor=1)
    assert hand(w).kind is Kind.RECEIVED and hand(w).kind is Kind.LIMITED


def test_handovers_are_never_exported():
    assert "concierge_handover" in tables.EXCLUDED and "concierge_handover" not in tables.EXPORTED


def test_import_switches_everything_off(mem):
    s = neutralise("concierge_setting", {"enabled": True, "enabled_by": "x", "enabled_at": "y"}, "t", mem.clock.now())
    assert s == {"enabled": False, "enabled_by": None, "enabled_at": None}
    assert neutralise("concierge_topic", {"active": True}, "t", mem.clock.now()) == {"active": False}


def test_no_send_model_or_network_path():
    import thallo.extensions.concierge as pkg

    for f in Path(pkg.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            names = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                     else [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            assert not [n for n in names if n.startswith(("thallo.providers", "thallo.connections", "thallo.publish",
                                                         "httpx", "requests", "urllib"))]
