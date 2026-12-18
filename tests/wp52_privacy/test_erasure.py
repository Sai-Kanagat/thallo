"""Erasure on request: scope, human approval, pseudonymisation in place, the log without personal data."""
from __future__ import annotations

import json

import pytest

from tests.wp52_privacy.seed import EMAIL, seed
from thallo.contracts.actors import AgentActor, HumanActor, HumanOnlyViolation, SystemActor
from thallo.contracts.enums import UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, Consent, Lead, Message, Person
from thallo.contracts.states import MessageState
from thallo.engage.records import EngageItem
from thallo.extensions.concierge.records import ConciergeHandover, HandoverState
from thallo.extensions.newsletter.records import NewsletterSubscriber
from thallo.extensions.privacy import Erasure, ErasureLog, ErasureRequest, PrivacyError, SubjectKind
from thallo.extensions.privacy.coverage import ERASED
from thallo.extensions.proof.records import BuyerNote, ProofMaterial, ProofPiece
from thallo.leads.records import ConsentRecipient, LeadMessageSend, SendState
from thallo.nurture.records import EnrolmentState, NurtureEnrolment

BYSTANDER = "grace@example.net"


def world(mem):  # noqa: ANN001, ANN201
    with mem.backend.tenant(mem.tenant.id) as tx:
        a = seed(tx, mem.clock, mem.tenant.id, mem.founder.id)
        b = seed(tx, mem.clock, mem.tenant.id, mem.founder.id, email=BYSTANDER, phone="+44 20 7946 0958",
                 name="Grace Hopper")
    return a, b


def er(tx, mem):  # noqa: ANN001, ANN201
    return Erasure(tx, mem.tenant.id, mem.clock)


def who(mem, verifier):  # noqa: ANN001, ANN201
    return {"actor": mem.human(), "verifier": verifier}


def dump(mem) -> str:  # noqa: ANN001
    """Every row of every table, as text."""
    return json.dumps({t: [r.model_dump(mode="json") for r in rows.values()]
                       for t, rows in mem.backend.tables.rows.items()}, default=str)


def run(mem, verifier, kind=SubjectKind.EMAIL, value=EMAIL):  # noqa: ANN001, ANN201
    with mem.backend.tenant(mem.tenant.id) as tx:
        e = er(tx, mem)
        req = e.request(kind, value, **who(mem, verifier))
    with mem.backend.tenant(mem.tenant.id) as tx:
        return req, er(tx, mem).approve(req.id, kind, value, req.preview_sha256, **who(mem, verifier))


def test_preview_counts_rows_and_holds_no_identifier(mem):
    a, b = world(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        p = er(tx, mem).preview(SubjectKind.EMAIL, EMAIL)
    assert p.people == 1 and p.counts["person"] == 1 and p.counts["message"] == 2
    assert {"lead", "touch", "consent", "newsletter_subscriber", "engage_item", "concierge_handover",
            "proof_piece", "lead_message_send", "nurture_enrolment"} <= set(p.counts)
    text = json.dumps([p.subject_sha256, p.counts, p.preview_sha256, p.gaps])
    assert "lovelace" not in text.casefold() and "333" not in text
    assert "sales_quote" in p.gaps  # what erasure does not reach is said, not silent


def test_erasure_pseudonymises_in_place_and_leaves_the_bystander(mem, verifier):
    a, b = world(mem)
    before_b = dump_of(mem, b)
    _, done = run(mem, verifier)
    assert sum(done.log.counts.values()) > 15 and done.log.approved_by == mem.founder.id
    with mem.backend.tenant(mem.tenant.id) as tx:
        p = tx.get(Person, a["person"].id)
        assert (p.display_name, p.email, p.phone) == (ERASED, None, None)  # kept, not deleted
        assert tx.get(Lead, a["lead"].id).answers == {} and tx.get(Lead, a["lead"].id).person_id == p.id
        assert tx.get(Message, a["message"].id).body == ERASED
        assert tx.get(Message, a["sent"].id).state is MessageState.SENT  # history keeps its state
        assert tx.get(ConciergeHandover, a["handover"].id).state is HandoverState.ERASED
        assert tx.get(EngageItem, a["item"].id).text == ERASED
    text = dump(mem).casefold()
    assert "ada.lovelace" not in text and "123 4567" not in text and "lovelace" not in text
    assert "ada l." not in text and "call ada" not in text and "great work ada" not in text
    assert "grace l." in text  # the bystander keeps everything
    assert dump_of(mem, b) == before_b  # nobody else was touched


def dump_of(mem, subject) -> str:  # noqa: ANN001
    return json.dumps({k: mem.backend.tables.rows[v.__table__][v.id].model_dump(mode="json")
                       for k, v in subject.items()}, default=str)


def test_erasure_stops_contact(mem, verifier):
    a, _ = world(mem)
    run(mem, verifier)
    with mem.backend.tenant(mem.tenant.id) as tx:
        assert tx.get(Message, a["message"].id).state is MessageState.DISCARDED  # a draft is never sent
        assert tx.get(LeadMessageSend, a["send"].id).state is SendState.FAILED
        assert tx.get(NurtureEnrolment, a["enrolment"].id).state is EnrolmentState.STOPPED
        assert tx.get(Consent, a["consent"].id).withdrawn_at is not None
        assert tx.get(NewsletterSubscriber, a["subscriber"].id).unsubscribed_at is not None
        assert tx.get(ProofMaterial, a["material"].id).state == "withdrawn"  # the proof sweep ran
        assert tx.get(ProofPiece, a["piece"].id).state == "withdrawn"
        assert tx.get(ConsentRecipient, a["recipient"].id).recipient.startswith("erased:")


def test_the_log_proves_it_without_the_personal_data(mem, verifier):
    world(mem)
    req, done = run(mem, verifier)
    with mem.backend.tenant(mem.tenant.id) as tx:
        rows = [tx.get(ErasureRequest, req.id).model_dump_json(), tx.get(ErasureLog, done.log.id).model_dump_json()]
    text = " ".join(rows).casefold()
    assert req.subject_sha256 in text and done.log.content_sha256 in text
    assert "lovelace" not in text and "example.org" not in text and "333" not in text
    with mem.backend.tenant(mem.tenant.id) as tx:
        pending = er(tx, mem).requests()
    assert [(r.id, x.id) for r, x in pending] == [(req.id, done.log.id)]  # state is read from the log row


def test_second_pass_finds_nothing_and_a_repeat_request_is_refused(mem, verifier):
    world(mem)
    run(mem, verifier)
    with mem.backend.tenant(mem.tenant.id) as tx:
        with pytest.raises(PrivacyError) as exc:
            er(tx, mem).request(SubjectKind.EMAIL, EMAIL, **who(mem, verifier))
    assert exc.value.code == "nothing_found"


def test_a_phone_number_finds_the_same_person(mem, verifier):
    a, _ = world(mem)
    _, done = run(mem, verifier, SubjectKind.PHONE, "0039 333 123 4567")
    assert done.log.subject_kind is SubjectKind.PHONE and done.log.counts["person"] == 1
    with mem.backend.tenant(mem.tenant.id) as tx:
        assert tx.get(Person, a["person"].id).phone is None


def test_a_recipient_string_alone_reaches_the_person(mem, verifier):
    a, _ = world(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:  # the person row no longer holds the address
        tx.update(Person, a["person"].id, email=None)
        p = er(tx, mem).preview(SubjectKind.EMAIL, EMAIL)
    assert p.people == 1 and p.counts["newsletter_subscriber"] == 1


def test_approval_is_human_only_and_needs_a_live_session(mem, verifier):
    world(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        e = er(tx, mem)
        for actor in (SystemActor(id="job"), AgentActor(id="bot"),
                      HumanActor(id=mem.founder.id, tenant_id=mem.tenant.id, session_id="api-token")):
            with pytest.raises(HumanOnlyViolation):
                e.request(SubjectKind.EMAIL, EMAIL, actor=actor, verifier=verifier)
        req = e.request(SubjectKind.EMAIL, EMAIL, **who(mem, verifier))
    with mem.backend.tenant(mem.tenant.id) as tx:
        with pytest.raises(HumanOnlyViolation):
            er(tx, mem).approve(req.id, SubjectKind.EMAIL, EMAIL, req.preview_sha256, actor=SystemActor(id="job"),
                                verifier=verifier)
    assert "lovelace" in dump(mem).casefold()  # nothing was erased


def test_a_staff_member_may_not(mem, verifier):
    world(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        staff = tx.insert(AppUser(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                                  identity_id=new_id(mem.clock), display_name="Staff", role=UserRole.STAFF))
        with pytest.raises(PrivacyError) as exc:
            er(tx, mem).request(SubjectKind.EMAIL, EMAIL, actor=HumanActor(
                id=staff.id, tenant_id=mem.tenant.id, session_id="live"), verifier=verifier)
    assert exc.value.code == "not_allowed"


def test_the_approver_must_name_the_same_subject_and_see_the_same_rows(mem, verifier):
    world(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        req = er(tx, mem).request(SubjectKind.EMAIL, EMAIL, **who(mem, verifier))
    with mem.backend.tenant(mem.tenant.id) as tx:
        e = er(tx, mem)
        with pytest.raises(PrivacyError) as wrong:
            e.approve(req.id, SubjectKind.EMAIL, BYSTANDER, req.preview_sha256, **who(mem, verifier))
        with pytest.raises(PrivacyError) as stale:
            e.approve(req.id, SubjectKind.EMAIL, EMAIL, "0" * 64, **who(mem, verifier))
        with pytest.raises(PrivacyError) as none:
            e.approve(new_id(mem.clock), SubjectKind.EMAIL, EMAIL, req.preview_sha256, **who(mem, verifier))
    assert (wrong.value.code, stale.value.code, none.value.code) == ("wrong_subject", "changed", "not_found")
    assert EMAIL.casefold() not in str(wrong.value).casefold()
    with mem.backend.tenant(mem.tenant.id) as tx:  # new data arrived after the request: approve refuses
        person = next(p for p in tx.list_all(Person) if p.email == EMAIL)
        tx.insert(Message(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                          person_id=person.id, kind="nurture", channel="email", body="later"))
        with pytest.raises(PrivacyError) as late:
            er(tx, mem).approve(req.id, SubjectKind.EMAIL, EMAIL, req.preview_sha256, **who(mem, verifier))
    assert late.value.code == "changed"


def test_one_approval_per_request(mem, verifier):
    world(mem)
    req, _ = run(mem, verifier)
    with mem.backend.tenant(mem.tenant.id) as tx:
        with pytest.raises(PrivacyError) as exc:
            er(tx, mem).approve(req.id, SubjectKind.EMAIL, EMAIL, req.preview_sha256, **who(mem, verifier))
    assert exc.value.code == "done"


def test_an_unusable_identifier_is_refused_without_echoing_it(mem, verifier):
    with mem.backend.tenant(mem.tenant.id) as tx:
        with pytest.raises(PrivacyError) as exc:
            er(tx, mem).preview(SubjectKind.EMAIL, "not an address <script>")
    assert exc.value.code == "bad_subject" and "script" not in str(exc.value)


def test_buyer_notes_on_the_subjects_consent_are_blanked(mem, verifier):
    a, _ = world(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        tx.insert(BuyerNote(id=new_id(mem.clock), created_at=mem.clock.now(), tenant_id=mem.tenant.id,
                            grant_id=a["grant"].id, consent_id=a["consent"].id, source_id=new_id(mem.clock),
                            span_start=0, span_end=4, phrase="very kind"))
    run(mem, verifier)
    assert "very kind" not in dump(mem)
