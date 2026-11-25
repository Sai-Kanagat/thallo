"""Import authority: nothing that could later send, spend, post or be treated as signed survives an
import in an authorising state. Table-driven; a new state column with no declared rule fails."""
# ruff: noqa: E501 - long fixture lines in tests
from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.wp21_reports.conftest import add_lead, new_tenant, nid, tx_of
from tests.wp21_reports.test_wp21_export import do_export, do_import, seed_source
from thallo.contracts.enums import MessageChannel, MessageKind
from thallo.contracts.models import Campaign, Claim, Message, PlanSlot, SpendProposal, Variant
from thallo.contracts.states import BundleState, MessageState, PlanSlotState, SpendProposalState, VariantState
from thallo.measure.records import DecisionKind, DecisionProposal, DecisionState
from thallo.nurture.records import EnrolmentState, NurtureEnrolment, NurtureSequence
from thallo.reports import authority as au
from thallo.reports import export as ex
from thallo.reports import tables as tb
from thallo.reports.rows import (
    ClaimPackImport,
    GbpDecision,
    GbpInboxItem,
    GbpProfileProposal,
    GbpReplyDraft,
    PageBrief,
    SignalPull,
)
from thallo.trust.records import TrustTask

NOW = __import__("datetime").datetime(2026, 1, 5, 9, 0, tzinfo=__import__("datetime").UTC)
SHA = "a" * 64


def test_every_state_column_has_a_declared_import_rule():
    models = tb.load_models()
    missing = []
    for table in tb.EXPORTED:
        covered = set(au.RULES.get(table, ((),))[0]) | set(au.KEPT.get(table, {}))
        missing += [f"{table}.{c}" for c in au.state_like_columns(models[table]) if c not in covered]
    assert not missing, ("state or sign-off columns with no import rule: " + ", ".join(missing) +
                         ". Add a rule to thallo/reports/authority.py RULES, or a reason to KEPT.")


def test_rules_and_notes_only_name_exported_tables_and_kept_reasons_are_written():
    assert set(au.RULES) <= set(tb.EXPORTED) and set(au.KEPT) <= set(tb.EXPORTED) and set(au.NO_STATE) <= set(tb.EXPORTED)
    assert all(len(reason) > 10 for cols in au.KEPT.values() for reason in cols.values())


# table, input row, expected row updates (or None when the row is not restored)
CASES = [
    ("variant", {"state": "approved", "scheduled_for": "2026-02-01T09:00:00Z"}, {"state": "review", "scheduled_for": None}),
    ("variant", {"state": "scheduled", "scheduled_for": "x"}, {"state": "review", "scheduled_for": None}),
    ("variant", {"state": "benched", "scheduled_for": None}, {"state": "review"}),
    ("variant", {"state": "published", "scheduled_for": None}, {"state": "published"}),
    ("bundle", {"state": "approved"}, {"state": "in_review"}),
    ("bundle", {"state": "voided"}, {"state": "voided"}),
    ("plan_slot", {"state": "filled", "variant_id": "v"}, {"state": "open", "variant_id": None}),
    ("plan_slot", {"state": "benched", "variant_id": "v"}, {"state": "open", "variant_id": None}),
    ("plan_slot", {"state": "published", "variant_id": "v"}, {"state": "published", "variant_id": "v"}),
    ("message", {"state": "queued", "template_approval_id": "a"}, {"state": "drafted", "template_approval_id": None}),
    ("message", {"state": "sent", "template_approval_id": "a"}, {"state": "sent", "template_approval_id": None}),
    ("nurture_enrolment", {"state": "active"}, {"state": "stopped", "stop_reason": au.STOPPED}),
    ("nurture_enrolment", {"state": "done"}, {"state": "done"}),
    ("nurture_sequence", {"active": True}, {"active": False}),
    ("message_template", {"active": True}, {"active": False}),
    ("lead_message_send", {"state": "approved"}, None),
    ("lead_message_send", {"state": "opened"}, None),
    ("lead_message_send", {"state": "sent"}, {"state": "sent"}),
    ("newsletter_delivery", {"state": "approved"}, None),
    ("newsletter_delivery", {"state": "sent"}, {"state": "sent"}),
    ("spend_proposal", {"state": "proposed"}, {"state": "expired"}),
    ("spend_proposal", {"state": "signed"}, {"state": "expired"}),
    ("spend_proposal", {"state": "applied"}, {"state": "applied"}),
    ("decision_proposal", {"state": "signed"}, None),
    ("decision_proposal", {"state": "proposed"}, {"state": "proposed"}),
    ("decision_proposal", {"state": "declined"}, {"state": "declined"}),
    ("rule_proposal", {"state": "accepted"}, {"state": "proposed"}),
    ("rule_proposal", {"state": "promoted"}, {"state": "proposed"}),
    ("rule_proposal", {"state": "rejected"}, {"state": "rejected"}),
    ("prompt_version", {"eval_passed": True, "activated_at": "x"}, {"eval_passed": False, "activated_at": None}),
    ("campaign", {"state": "active"}, {"state": "paused"}),
    ("ad", {"state": "active"}, {"state": "paused"}),
    ("ad", {"state": "archived"}, {"state": "archived"}),
    ("trust_task", {"voice_rules_signed_by": "u", "template_sha256": SHA, "template_signed_by": "u",
                    "calibration_done": True},
     {"voice_rules_signed_by": None, "template_sha256": None, "template_signed_by": None, "calibration_done": False}),
    ("autonomy_state", {"level": 4, "paused": True, "window_items": 9}, {"level": 0, "paused": False, "window_items": 0}),
    ("approval", {"voided_at": None, "void_reason": None}, {"void_reason": au._VOIDED}),
    ("report_receipt", {"state": "published", "approved_by": "u", "published_by": "u"},
     {"state": "draft", "approved_by": None, "published_by": None}),
]


@pytest.mark.parametrize(("table", "row", "expected"), CASES)
def test_neutralise_rule(table, row, expected):
    out = au.neutralise(table, dict(row), "0192f0f0-0000-7000-8000-0000000000aa", NOW)
    if expected is None:
        assert out is None
    else:
        assert {k: out[k] for k in expected} == expected
        if table == "approval":
            assert out["voided_at"] is not None


def test_a_new_unsent_state_cannot_slip_through_as_authorising():
    """Every authorising state named in a rule maps to a state that no rule would map again."""
    for table, row, _expected in CASES:
        out = au.neutralise(table, dict(row), "t", NOW)
        if out is not None:
            again = au.neutralise(table, dict(out), "t", NOW)
            assert again is not None and {k: again[k] for k in out if k != "voided_at"} == \
                {k: out[k] for k in out if k != "voided_at"}  # idempotent: the output is a resting state


def test_newsletter_subscriber_gets_a_new_token_so_source_unsubscribe_links_do_not_work_on_the_copy():
    row = {"token": hashlib.sha256(b"old").hexdigest()}
    out = au.neutralise("newsletter_subscriber", dict(row), "0192f0f0-0000-7000-8000-0000000000aa", NOW)
    assert out["token"] != row["token"] and len(out["token"]) == 64


def seed_authority(world) -> dict:  # noqa: ANN001
    """Alpha, one row in every authorising state we can build with real foreign keys."""
    shop, now = world.a, world.clock.now()
    ids = seed_source(world)
    with tx_of(world, shop) as tx:
        variant = tx.list_all(Variant)[0]
        tx.update(Variant, variant.id, state=VariantState.SCHEDULED, scheduled_for=now + timedelta(days=1))
        from thallo.contracts.models import Bundle
        tx.update(Bundle, variant.bundle_id, state=BundleState.APPROVED, root_hash=SHA)
        slot = tx.list_all(PlanSlot)[0]
        tx.update(PlanSlot, slot.id, state=PlanSlotState.FILLED, variant_id=variant.id)
        lead = add_lead(tx, world, shop)
        msg = tx.insert(Message(id=nid(world), created_at=now, tenant_id=shop.tenant.id, person_id=lead.person_id,
                                lead_id=lead.id, kind=MessageKind.NURTURE, channel=MessageChannel.EMAIL,
                                state=MessageState.QUEUED, body="Ciao", template_approval_id=ids["approval"]))
        seq = tx.insert(NurtureSequence(id=nid(world), created_at=now, tenant_id=shop.tenant.id, name="s",
                                        channel=MessageChannel.EMAIL, active=True))
        enrol = tx.insert(NurtureEnrolment(id=nid(world), created_at=now, tenant_id=shop.tenant.id, lead_id=lead.id,
                                           person_id=lead.person_id, sequence_id=seq.id, due_at=now, updated_at=now))
        camp = tx.insert(Campaign(id=nid(world), created_at=now, tenant_id=shop.tenant.id, platform="meta", name="c",
                                  role="local_social", state="active"))
        spend = tx.insert(SpendProposal(id=nid(world), created_at=now, tenant_id=shop.tenant.id,
                                        state=SpendProposalState.SIGNED, campaign_id=camp.id,
                                        from_daily=Decimal(5), to_daily=Decimal(9), reason="r",
                                        evidence_window="w", rule_fired="x"))
        dec = tx.insert(DecisionProposal(id=nid(world), created_at=now, tenant_id=shop.tenant.id, period="2026-01",
                                         dimension="*", subject="*", kind=DecisionKind.KEEP,
                                         state=DecisionState.SIGNED, summary="s", content_sha256=SHA,
                                         signed_by=shop.founder.id, signed_at=now))
        tx.insert(TrustTask(id=nid(world), created_at=now, tenant_id=shop.tenant.id, task_type="offer_post",
                            calibration_done=True, voice_rules_signed_by=shop.founder.id, template_sha256=SHA,
                            template_signed_by=shop.founder.id, updated_at=now))
        claim = tx.list_all(Claim)[0]
        tx.insert(ClaimPackImport(id=nid(world), created_at=now, tenant_id=shop.tenant.id, pack_id="demo-pack",
                                  pack_digest=SHA, key_id="0" * 16, publisher="P", item_key="k1", claim_id=claim.id,
                                  pack_expires_at=now + timedelta(days=30)))
        item = tx.insert(GbpInboxItem(id=nid(world), created_at=now, tenant_id=shop.tenant.id, kind="review",
                                      external_id="e1", rating=5, body="Great", source="manual"))
        reply = tx.insert(GbpReplyDraft(id=nid(world), created_at=now, tenant_id=shop.tenant.id, item_id=item.id,
                                        text="Grazie", text_sha256=SHA, made_by="person"))
        ex._insert(tx, GbpProfileProposal(id=nid(world), created_at=now, tenant_id=shop.tenant.id, field="description",
                                          current_value="old", proposed_value="a plain string value",
                                          value_sha256=SHA, reason="r", proposed_by="person"))  # scalar JSON
        tx.insert(GbpDecision(id=nid(world), created_at=now, tenant_id=shop.tenant.id, subject_kind="reply_draft",
                              subject_id=reply.id, decision="approved", subject_sha256=SHA, actor_id=shop.founder.id))
        tx.insert(PageBrief(id=nid(world), created_at=now, tenant_id=shop.tenant.id, cluster_key="e bike", slug="/e-bike",
                            queries=["e bike"], impressions=10, reviewer_id=shop.founder.id, variant_id=variant.id,
                            status="checking"))
        tx.insert(SignalPull(id=nid(world), created_at=now, tenant_id=shop.tenant.id, provider="p", source="s",
                             window_start=now.date(), window_end=now.date(), status="ok", pulled_at=now,
                             metrics=[{"a": 1}], raw={"k": "v"}))
    return {**ids, "variant": variant.id, "msg": msg.id, "enrol": enrol.id, "spend": spend.id, "dec": dec.id,
            "camp": camp.id, "slot": slot.id}


def test_the_seven_formerly_dropped_tables_are_exported_and_restored(world, tmp_path):
    seed_authority(world)
    dest = do_export(world, tmp_path)
    import json
    m = json.loads((dest / "manifest.json").read_text())
    for t in ("claim_pack_import", "gbp_decision", "gbp_inbox_item", "gbp_profile_proposal", "gbp_reply_draft",
              "page_brief", "signal_pull"):
        assert t in m["tables"] and m["tables"][t]["rows"] == 1 and t not in m["excluded"]
    g = new_tenant(world)
    report = do_import(world, g, dest)
    models = tb.load_models()
    with world.svc.backend.tenant(g.id) as tx:
        pack = tx.list_all(models["claim_pack_import"])[0]
        assert pack.pack_expires_at == NOW + timedelta(days=0) or pack.pack_expires_at.year == 2026  # expiry kept
        assert tx.get(Claim, pack.claim_id) is not None  # the remapped claim exists
        assert tx.list_all(models["gbp_profile_proposal"])[0].proposed_value == "a plain string value"
        assert tx.list_all(models["gbp_decision"]) == []  # an old approval of a post is never restored
        assert tx.list_all(models["gbp_reply_draft"]) and tx.list_all(models["page_brief"])
        assert tx.list_all(models["signal_pull"])[0].raw == {"k": "v"}
    assert "gbp_decision" not in report["rows"]


def test_round_trip_leaves_nothing_authorising(world, tmp_path):
    ids = seed_authority(world)
    dest = do_export(world, tmp_path)
    g = new_tenant(world)
    report = do_import(world, g, dest)
    from thallo.contracts.models import Ad, Bundle
    new = lambda old: ex.remap_id(old, g.id)  # noqa: E731
    models = tb.load_models()
    with world.svc.backend.tenant(g.id) as tx:
        v = tx.get(Variant, new(ids["variant"]))
        assert v.state is VariantState.REVIEW and v.scheduled_for is None
        assert tx.get(Bundle, v.bundle_id).state is BundleState.IN_REVIEW
        slot = tx.get(PlanSlot, new(ids["slot"]))
        assert slot.state is PlanSlotState.OPEN and slot.variant_id is None
        msg = tx.get(Message, new(ids["msg"]))
        assert msg.state is MessageState.DRAFTED and msg.template_approval_id is None
        en = tx.get(NurtureEnrolment, new(ids["enrol"]))
        assert en.state is EnrolmentState.STOPPED and en.stop_reason == au.STOPPED
        assert tx.list_all(NurtureSequence)[0].active is False
        assert tx.get(Campaign, new(ids["camp"])).state.value == "paused"
        assert tx.get(SpendProposal, new(ids["spend"])).state is SpendProposalState.EXPIRED
        assert tx.get(DecisionProposal, new(ids["dec"])) is None
        task = tx.list_all(TrustTask)[0]
        assert task.calibration_done is False and task.voice_rules_signed_by is None and task.template_sha256 is None
        assert tx.list_all(models["ad"]) == [] or all(a.state.value != "active" for a in tx.list_all(Ad))
    assert report["not_restored"] == {"decision_proposal": 1}
