from datetime import UTC, datetime

import pytest

from tests.wp13_leads.conftest import world  # noqa: F401 - shared in-memory tenant fixture
from thallo.contracts.actors import HumanOnlyViolation
from thallo.contracts.enums import AutonomyLevel, Channel
from thallo.contracts.models import Claim
from thallo.contracts.states import ClaimState
from thallo.engage.auto import (
    AutoReplyOptIn,
    ReplyKind,
    configure_opt_in,
    opt_in_for,
    recommend,
    recommend_in_tenant,
    task_type,
)
from thallo.engage.records import Category
from thallo.trust.ladder import Evidence

NOW = datetime(2026, 12, 3, tzinfo=UTC)
TENANT = "018bcfe5-0000-7000-8000-000000000001"
CHANNEL = Channel.INSTAGRAM


def trust(**updates):
    base = dict(level=AutonomyLevel.L4_TEMPLATE_INSTANCES, items=200, defects=0, escaped=0,
                hard_rule_hits=0, canaries_shown=5, canaries_caught=5, template_signed=True)
    return Evidence(**(base | updates))


def optin(tenant_id=TENANT, channel=CHANNEL, enabled=True):
    return AutoReplyOptIn(id="018bcfe5-0000-7000-8000-000000000005", created_at=NOW,
                          tenant_id=tenant_id, channel=channel, enabled=enabled,
                          configured_by="018bcfe5-0000-7000-8000-000000000003", configured_at=NOW)


def claim(**updates):
    base = dict(id="018bcfe5-0000-7000-8000-000000000002", tenant_id=TENANT,
                created_at=NOW, code="C-0001", kind="number", state=ClaimState.VERIFIED,
                value="We open at nine.", verified_by="018bcfe5-0000-7000-8000-000000000003",
                verified_at=NOW, expires_at=None, evidence_sha256="a" * 64, languages={})
    return Claim(**(base | updates))


def test_task_type_is_channel_specific():
    assert task_type(Channel.INSTAGRAM) == "earned_reply:instagram"
    assert task_type(Channel.WHATSAPP) != task_type(Channel.INSTAGRAM)


def test_opt_in_is_persisted_per_channel_and_requires_live_human(world):  # noqa: F811
    with world.backend.tenant(world.tenant.id) as tx:
        with pytest.raises(HumanOnlyViolation):
            configure_opt_in(tx, world.clock, CHANNEL, True,
                             actor=world.human(world.seller, session="stale"), verifier=world.verifier)
        setting = configure_opt_in(tx, world.clock, CHANNEL, True,
                                   actor=world.human(world.founder), verifier=world.verifier)
        assert setting.enabled and setting.configured_by == world.founder.id
        assert opt_in_for(tx, CHANNEL).id == setting.id
        assert opt_in_for(tx, Channel.FACEBOOK) is None
        disabled = configure_opt_in(tx, world.clock, CHANNEL, False,
                                     actor=world.human(world.founder), verifier=world.verifier)
        assert not disabled.enabled and disabled.id == setting.id


def test_tenant_entrypoint_reads_its_own_opt_in_and_channel_trust(world):  # noqa: F811
    with world.backend.tenant(world.tenant.id) as tx:
        off = recommend_in_tenant(tx, world.clock, channel=CHANNEL, category=Category.PRAISE,
                                  incoming_text="Thank you")
        assert off.draft is None
        configure_opt_in(tx, world.clock, CHANNEL, True,
                         actor=world.human(world.founder), verifier=world.verifier)
        unearned = recommend_in_tenant(tx, world.clock, channel=CHANNEL, category=Category.PRAISE,
                                       incoming_text="Thank you")
        assert unearned.draft is None and "L4" in unearned.human_reasons[0]


@pytest.mark.parametrize("opt_in", [None, optin("018bcfe5-0000-7000-8000-000000000004"),
                                     optin(channel=Channel.FACEBOOK), optin(enabled=False)])
def test_requires_matching_explicit_tenant_channel_opt_in(opt_in):
    result = recommend(tenant_id=TENANT, channel=CHANNEL, opted_in=opt_in, evidence=trust(),
                       category=Category.PRAISE, incoming_text="Thank you", now=NOW)
    assert result.draft is None and result.human_reasons


@pytest.mark.parametrize("evidence", [trust(level=AutonomyLevel.L3_EXPRESS_LIST), trust(paused=True),
                                      trust(template_signed=False), trust(canaries_shown=4),
                                      trust(canaries_caught=3)])
def test_requires_earned_unpaused_trust_and_kept_canary_sample(evidence):
    result = recommend(tenant_id=TENANT, channel=CHANNEL,
                       opted_in=optin(), evidence=evidence,
                       category=Category.PRAISE, incoming_text="Thank you", now=NOW)
    assert result.draft is None


@pytest.mark.parametrize("category,text", [(Category.COMPLAINT, "Please help"),
                                           (Category.CRISIS, "I need help"),
                                           (Category.ABUSE, "Thanks"),
                                           (Category.LEAD, "I want to buy")])
def test_sensitive_categories_always_go_to_a_person(category, text):
    result = recommend(tenant_id=TENANT, channel=CHANNEL,
                       opted_in=optin(), evidence=trust(),
                       category=category, incoming_text=text, now=NOW,
                       relevant_claims=[claim()], booking_link="https://example.test/book")
    assert result.draft is None


@pytest.mark.parametrize("text", ["What is the price?", "Is this safe?", "I have a health symptom",
                                   "Can I speak to a lawyer?", "Quanto costa?"])
def test_sensitive_text_routes_to_human_even_if_misclassified(text):
    result = recommend(tenant_id=TENANT, channel=CHANNEL,
                           opted_in=optin(), evidence=trust(),
                       category=Category.QUESTION, incoming_text=text, now=NOW, relevant_claims=[claim()])
    assert result.draft is None


def test_faq_uses_only_current_verified_same_tenant_evidence_and_requires_approval():
    result = recommend(tenant_id=TENANT, channel=CHANNEL,
                       opted_in=optin(), evidence=trust(),
                       category=Category.QUESTION, incoming_text="When do you open?", now=NOW,
                       relevant_claims=[claim(languages={"en": "We open at 9:00."})])
    assert result.kind is ReplyKind.FAQ
    assert result.claim_ids == ("018bcfe5-0000-7000-8000-000000000002",)
    assert result.draft.startswith("AI-generated draft")
    assert result.requires_approval

    for stale in (claim(expires_at=NOW), claim(verified_by=None), claim(evidence_sha256=None),
                  claim(tenant_id="018bcfe5-0000-7000-8000-000000000004")):
        blocked = recommend(tenant_id=TENANT, channel=CHANNEL,
                            opted_in=optin(), evidence=trust(),
                            category=Category.QUESTION, incoming_text="When do you open?", now=NOW,
                            relevant_claims=[stale])
        assert blocked.draft is None


def test_booking_link_and_thanks_are_disclosed_drafts():
    args = dict(tenant_id=TENANT, channel=CHANNEL,
                opted_in=optin(), evidence=trust(), now=NOW)
    booking = recommend(**args, category=Category.QUESTION, incoming_text="Can I book an appointment?",
                        booking_link="https://example.test/book")
    thanks = recommend(**args, category=Category.PRAISE, incoming_text="Thanks")
    assert booking.kind is ReplyKind.BOOKING_LINK and booking.requires_approval
    assert booking.draft.endswith("https://example.test/book")
    assert thanks.kind is ReplyKind.THANKS and thanks.requires_approval
    assert all(x.draft.startswith("AI-generated draft") for x in (booking, thanks))


def test_non_https_booking_link_routes_to_human():
    result = recommend(tenant_id=TENANT, channel=CHANNEL,
                       opted_in=optin(), evidence=trust(),
                       category=Category.QUESTION, incoming_text="Can I book?", now=NOW,
                       booking_link="http://example.test/book")
    assert result.draft is None
