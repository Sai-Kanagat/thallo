from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.wp13_leads.conftest import POLICY_RULES
from thallo.contracts.enums import ConsentBasis, Language, MessageChannel, MessageKind, TouchKind
from thallo.contracts.models import Message, RegionPolicy, Touch
from thallo.leads import Desk
from thallo.leads.records import LeadDeskSetting
from thallo.leads.touches import TouchEvent
from thallo.providers.telephony import normalize_callrail, normalize_twilio
from thallo.tracking.calls import (
    CallOutcome,
    TrackedNumber,
    attribute_call,
    dedupe_calls,
    draft_missed_call,
)

pytest_plugins = ["tests.wp13_leads.conftest"]
FIXTURES = json.loads((Path(__file__).parent / "fixtures.json").read_text())
BOOKING_URL = "https://book.example.test/visit"


def test_provider_fixtures_normalize_and_attribute_calls():
    twilio = normalize_twilio(FIXTURES["twilio_no_answer"])
    rail = normalize_callrail(FIXTURES["callrail_missed"])
    assert twilio.outcome is CallOutcome.MISSED and twilio.direction == "inbound"
    assert rail.outcome is CallOutcome.MISSED and rail.campaign == "Spring enquiries"
    mapping = [TrackedNumber(number="+39 051 000 1111", channel=MessageChannel.SMS,
                             source="spring-campaign", campaign_id="campaign-1")]
    attributed = attribute_call(rail, mapping)
    assert attributed is not None
    assert (attributed.source, attributed.campaign_id) == ("Google Ads", "campaign-1")
    assert attribute_call(rail, mapping + mapping) is None
    assert attribute_call(rail, []) is None


def test_callrail_voicemail_is_not_treated_as_a_missed_call():
    voicemail = normalize_callrail(FIXTURES["callrail_missed"] | {"voicemail": True, "call_type": "voicemail"})
    assert voicemail.outcome is CallOutcome.OTHER


def test_dedupe_is_deterministic_and_rejects_conflicting_call_ids():
    first = normalize_twilio(FIXTURES["twilio_no_answer"])
    second = normalize_callrail(FIXTURES["callrail_missed"])
    assert dedupe_calls([second, first, first]) == [first, second]
    conflict = first.__class__(**(first.__dict__ | {"source": "different"}))
    with pytest.raises(ValueError, match="conflicting records"):
        dedupe_calls([first, conflict])


def _setup_sms_template(world, tx, *, consent: bool = True, phone: str = "+393331234567"):
    now = world.clock.now()
    policy = tx.list_all(RegionPolicy)[0]
    rules = {**POLICY_RULES, "contact": {**POLICY_RULES["contact"],
                                          "sms": {"bases": ["enquiry", "opt_in"],
                                                  "footer": "Rispondi STOP per non ricevere altri messaggi"}}}
    tx.update(RegionPolicy, policy.id, rules=rules)
    desk = Desk(tx, world.tenant.id, world.clock)
    person = desk._person(TouchEvent(kind=TouchKind.CALL, occurred_at=now, phone=phone))
    if consent:
        desk.record_consent(person.id, channel=MessageChannel.SMS, recipient=phone,
                            basis=ConsentBasis.OPT_IN, evidence="SMS checkbox on callback form",
                            actor=world.human(world.seller), verifier=world.verifier)
    body = ("Assistente virtuale AI: non abbiamo risposto alla chiamata. "
            f"Prenota qui: {BOOKING_URL}")
    template = desk.new_template(name="missed-call", channel=MessageChannel.SMS, language=Language.IT,
                                 body=body,
                                 slot_sources={})
    desk.approve_template(template.id, actor=world.human(world.founder), verifier=world.verifier)
    setting = desk.setting()
    tx.update(LeadDeskSetting, setting.id, acknowledgement_template_id=template.id)
    return desk, person, template


def test_missed_call_draft_uses_exact_sms_consent_and_existing_template_gate(world):
    with world.backend.tenant(world.tenant.id) as tx:
        desk, _person, template = _setup_sms_template(world, tx)
        event = normalize_twilio(FIXTURES["twilio_no_answer"])
        attribution = attribute_call(event, [TrackedNumber(number=event.tracking_number, channel=MessageChannel.SMS,
                                                              source="website")])
        assert attribution is not None
        draft = draft_missed_call(desk, attribution, booking_url=BOOKING_URL)
        assert draft is not None
        assert draft.kind is MessageKind.ACKNOWLEDGEMENT and draft.channel is MessageChannel.SMS
        assert draft.template_id == template.id and draft.template_approval_id
        assert BOOKING_URL in draft.body and "STOP" in draft.body
        assert draft.state.value == "drafted"
        assert draft_missed_call(desk, attribution, booking_url=BOOKING_URL).id == draft.id
        assert len(tx.list_all(Message)) == 1
        assert len(tx.list_all(Touch)) == 1


def test_no_exact_consent_or_invalid_gate_means_no_draft(world):
    with world.backend.tenant(world.tenant.id) as tx:
        desk, _person, _template = _setup_sms_template(world, tx, consent=False)
        event = normalize_twilio(FIXTURES["twilio_no_answer"])
        attributed = attribute_call(event, [TrackedNumber(number=event.tracking_number, channel=MessageChannel.SMS,
                                                            source="website")])
        assert attributed is not None
        assert draft_missed_call(desk, attributed, booking_url=BOOKING_URL) is None
        assert draft_missed_call(desk, attributed, booking_url=BOOKING_URL) is None
        assert tx.list_all(Message) == []
        assert len(tx.list_all(Touch)) == 1


def test_consent_for_a_different_number_does_not_authorize_this_call(world):
    with world.backend.tenant(world.tenant.id) as tx:
        desk, _person, _template = _setup_sms_template(world, tx, phone="+393339999999")
        event = normalize_twilio(FIXTURES["twilio_no_answer"])
        attributed = attribute_call(event, [TrackedNumber(number=event.tracking_number, channel=MessageChannel.SMS,
                                                            source="website")])
        assert attributed is not None
        assert draft_missed_call(desk, attributed, booking_url=BOOKING_URL) is None
        assert tx.list_all(Message) == []


@pytest.mark.parametrize("fixture,booking_url", [
    ("twilio_completed", BOOKING_URL),
    ("twilio_no_answer", "http://book.example.test/visit"),
])
def test_other_calls_and_non_https_booking_links_never_create_drafts(world, fixture, booking_url):
    with world.backend.tenant(world.tenant.id) as tx:
        desk, _person, _template = _setup_sms_template(world, tx)
        event = normalize_twilio(FIXTURES[fixture])
        attributed = attribute_call(event, [TrackedNumber(number=event.tracking_number, channel=MessageChannel.SMS,
                                                            source="website")])
        assert attributed is not None
        assert draft_missed_call(desk, attributed, booking_url=booking_url) is None
        assert tx.list_all(Message) == []


def test_draft_window_is_one_minute_and_no_recording_is_retained(world):
    with world.backend.tenant(world.tenant.id) as tx:
        desk, _person, _template = _setup_sms_template(world, tx)
        event = normalize_twilio(FIXTURES["twilio_no_answer"])
        world.clock.advance(timedelta(seconds=61))
        attributed = attribute_call(event, [TrackedNumber(number=event.tracking_number, channel=MessageChannel.SMS,
                                                            source="website")])
        assert attributed is not None
        assert draft_missed_call(desk, attributed, booking_url=BOOKING_URL) is None
        assert tx.list_all(Message) == []
        payload = FIXTURES["callrail_missed"] | {"recording": "https://example.test/recording"}
        normalized = normalize_callrail(payload)
        assert not hasattr(normalized, "recording")
