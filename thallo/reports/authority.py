"""What an imported row may still authorise. Rule: anything that could later send, spend, post, or be
treated as signed arrives in a NON-authorising state, or is not restored at all. Historical facts
(sent, published, won, declined, withdrawn) stay as they were.

Decision table (table: columns -> decision):
  approval            voided_at, void_reason -> voided on import (the gate re-checks approvals)
  report_receipt      state, approved_*, published_*, withdrawn_* -> back to draft, private
  autonomy_state      level, paused, counters -> L0 shadow, zeroed (raising is human-only)
  trust_task          voice_rules_signed_by, template_* , calibration_done -> cleared (sign-offs are authority)
  prompt_version      eval_passed, activated_at -> False, None (must pass evals and be activated again)
  message_template    active -> False
  nurture_sequence    active -> False
  nurture_enrolment   state active -> stopped (a person restarts it); stopped and done stay
  message             state queued -> drafted; template_approval_id cleared; sent, delivered, failed, discarded stay
  lead_message_send   state approved or opened (not yet sent) -> row not restored; sent and failed stay
  newsletter_delivery state approved or opened (not yet sent) -> row not restored; sent and failed stay
  newsletter_subscriber token -> new token (unsubscribe links of the source must not work on the copy)
  newsletter_issue    no state column; it only points at a variant, which is demoted below
  founder_post        no state column; it only points at a variant, which is demoted below
  variant             approved, benched, scheduled -> review, scheduled_for cleared; published and read-back stay
  bundle              approved -> in_review; voided, expired, rejected stay
  plan_slot           filled, benched (a variant is queued) -> open, variant cleared; published, missed, killed stay
  campaign, ad        active -> paused; created_paused, paused, archived stay
  spend_proposal      proposed, signed -> expired (a signed proposal could be applied); the rest are history
  ad_consent          withdrawn on import (a person asks again before any upload for the new client)
  ad_change           status open -> cancelled (an open checklist never carries over); the rest are history
  decision_proposal   state signed -> row not restored (a signed change could be applied); proposed, declined stay
  rule_proposal       accepted, promoted (live rules) -> proposed (a person accepts again); rejected, expired stay
  gbp_decision        whole table archive only (an old approval of a post)
  billing_rate, billing_statement, billing_line   whole tables archive only (a price, a bill, its lines)
  erasure_request, erasure_log, retention_policy   whole tables archive only (a retention period is authority to
                      pseudonymise data; an erasure proof is about the old client's rows)
  crm_sync_record     history of what was synced; stays (a sync needs a new run)
  tracked_link        new slug (slugs are public and global), no WhatsApp code
  concierge_setting   enabled -> off, sign-off cleared (a person switches it on again)
  concierge_topic     active -> False (a person approves each topic again)
  claim               verified stays: evidence, not authority. A publish still needs a new approval and a gate pass
  consent             stays: a record of what was agreed. Every send still needs its own approval
  other state columns see KEPT: reviewed, none of them sends, spends, posts or signs
`state_like_columns` finds every such column on every exported model; the test fails if one has neither a
rule nor a KEPT reason, so a new state column cannot slip through.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Callable
from datetime import datetime
from typing import Any

from thallo.contracts.enums import AutonomyLevel

Row = dict[str, Any]
Rule = Callable[[Row, str, datetime], Row | None]
_VOIDED = "imported: an approval never carries over"
STOPPED = "imported: a person restarts this"
_STATE_LIKE = re.compile(
    r"^(state|status|active|enabled|paused|level|live|eval_passed|activated_at|scheduled_for|token|decision|erased"
    r"|transcript_state|\w+_signed_by|signed_by|signed_at|approved_by|approved_at|verified_by|verified_at"
    r"|template_approval_id|voided_at|calibration_done)$")


def state_like_columns(model: type) -> list[str]:
    return [n for n in model.model_fields if _STATE_LIKE.match(n)]


def _approval(r: Row, target: str, now: datetime) -> Row:
    r["voided_at"] = r.get("voided_at") or now.isoformat()
    r["void_reason"] = r.get("void_reason") or _VOIDED
    return r


def _receipt(r: Row, target: str, now: datetime) -> Row:
    r.update(state="draft", approved_by=None, approved_at=None, published_by=None, published_at=None,
             withdrawn_by=None, withdrawn_at=None)
    return r


def _autonomy(r: Row, target: str, now: datetime) -> Row:
    r.update(level=int(AutonomyLevel.L0_SHADOW), window_items=0, defects=0, escaped=0, canaries_shown=0,
             canaries_caught=0, paused=False)
    return r


def _trust_task(r: Row, target: str, now: datetime) -> Row:
    r.update(voice_rules_signed_by=None, template_sha256=None, template_signed_by=None, calibration_done=False)
    return r


def _prompt(r: Row, target: str, now: datetime) -> Row:
    r.update(eval_passed=False, activated_at=None)
    return r


def _inactive(r: Row, target: str, now: datetime) -> Row:
    r["active"] = False
    return r


def _enrolment(r: Row, target: str, now: datetime) -> Row:
    if r["state"] == "active":
        r.update(state="stopped", stop_reason=STOPPED)
    return r


def _message(r: Row, target: str, now: datetime) -> Row:
    if r["state"] == "queued":
        r["state"] = "drafted"
    r["template_approval_id"] = None
    return r


def _unsent(r: Row, target: str, now: datetime) -> Row | None:
    return None if r["state"] in ("approved", "opened") else r


def _token(r: Row, target: str, now: datetime) -> Row:
    r["token"] = secrets.token_hex(32)  # never derived from the file: whoever holds it could compute it
    return r


def _variant(r: Row, target: str, now: datetime) -> Row:
    if r["state"] in ("approved", "benched", "scheduled"):
        r["state"] = "review"
    r["scheduled_for"] = None
    return r


def _bundle(r: Row, target: str, now: datetime) -> Row:
    if r["state"] == "approved":
        r["state"] = "in_review"
    return r


def _slot(r: Row, target: str, now: datetime) -> Row:
    if r["state"] in ("filled", "benched"):
        r.update(state="open", variant_id=None)
    return r


def _paused(r: Row, target: str, now: datetime) -> Row:
    if r["state"] == "active":
        r["state"] = "paused"
    return r


def _spend(r: Row, target: str, now: datetime) -> Row:
    if r["state"] in ("proposed", "signed"):
        r["state"] = "expired"
    return r


def _ad_consent(r: Row, target: str, now: datetime) -> Row:
    r["withdrawn_at"] = r.get("withdrawn_at") or now.isoformat()
    return r


def _ad_change(r: Row, target: str, now: datetime) -> Row:
    if r["status"] == "open":
        r["status"] = "cancelled"
    return r


def _decision(r: Row, target: str, now: datetime) -> Row | None:
    return None if r["state"] == "signed" else r


def _rule_proposal(r: Row, target: str, now: datetime) -> Row:
    if r["state"] in ("accepted", "promoted"):
        r["state"] = "proposed"
    return r


def _link(r: Row, target: str, now: datetime) -> Row:
    digest = hashlib.sha256(f"{target}:{r['slug']}".encode()).digest()
    r["slug"] = "".join("abcdefghijklmnopqrstuvwxyz234567"[b % 32] for b in digest[:10])
    r["whatsapp_code"] = None
    return r


def _concierge(r: Row, target: str, now: datetime) -> Row:
    r.update(enabled=False, enabled_by=None, enabled_at=None)
    return r


RULES: dict[str, tuple[tuple[str, ...], Rule]] = {
    "approval": (("voided_at", "approved_at", "approver_id"), _approval),
    "report_receipt": (("state", "approved_by", "approved_at"), _receipt),
    "autonomy_state": (("level", "paused"), _autonomy),
    "trust_task": (("voice_rules_signed_by", "template_signed_by", "calibration_done"), _trust_task),
    "prompt_version": (("eval_passed", "activated_at"), _prompt),
    "message_template": (("active",), _inactive),
    "nurture_sequence": (("active",), _inactive),
    "nurture_enrolment": (("state",), _enrolment),
    "message": (("state", "template_approval_id"), _message),
    "lead_message_send": (("state",), _unsent),
    "newsletter_delivery": (("state",), _unsent),
    "newsletter_subscriber": (("token",), _token),
    "variant": (("state", "scheduled_for"), _variant),
    "bundle": (("state",), _bundle),
    "plan_slot": (("state",), _slot),
    "campaign": (("state",), _paused),
    "ad": (("state",), _paused),
    "spend_proposal": (("state",), _spend),
    "ad_consent": (("withdrawn_at",), _ad_consent),
    "ad_change": (("status",), _ad_change),
    "decision_proposal": (("state", "signed_by", "signed_at"), _decision),
    "rule_proposal": (("state",), _rule_proposal),
    "tracked_link": (("slug",), _link),
    "concierge_setting": (("enabled",), _concierge),
    "concierge_topic": (("active",), _inactive),
}

# Columns that look like a state or a sign-off and were reviewed to stay as they are, with the reason.
_HIST = "history of what already happened; nothing queued, so it cannot send, spend, post or sign"
KEPT: dict[str, dict[str, str]] = {
    "growth_model": {"active": "planning input only; every piece it leads to still needs a new approval"},
    "idea": {"state": "a planning state; no send or spend hangs off it"},
    "lead": {"state": "CRM position; every message still needs its own approval"},
    "booking": {"state": _HIST},
    "claim": {"state": "evidence, not authority; a publish needs a fresh approval and a gate pass",
              "verified_by": "evidence record", "verified_at": "evidence record"},
    "consent": {"scope": "what was agreed; every send still needs its own approval"},
    "buyer_note": {"state": "withdrawal can only narrow use"},
    "proof_piece": {"state": "withdrawal can only narrow use"},
    "proof_material": {"state": "withdrawal can only narrow use"},
    "proof_flag": {"live": _HIST, "resolved_by": _HIST, "resolved_at": _HIST},
    "capture_answer": {"transcript_state": _HIST},
    "engage_item": {"state": "triage only; a reply is a draft until a person sends it"},
    "lead_message_send": {"approved_by": "sent rows only (unsent rows are not restored): " + _HIST,
                          "approved_at": "sent rows only: " + _HIST},
    "newsletter_delivery": {"approved_by": "sent rows only (unsent rows are not restored): " + _HIST,
                            "approved_at": "sent rows only: " + _HIST},
    "message": {"sent_at": _HIST},
    "publication": {"sent_at": _HIST},
    "planner_mirror": {"status": _HIST},
    "shot_request": {"state": "a request for a photo; nothing is sent"},
    "trust_canary": {"state": _HIST},
    "tracking_code": {"active": "a code to read incoming touches; nothing is sent"},
    "decision_proposal": {"declined_by": _HIST, "declined_at": _HIST},
    "gbp_decision": {"decision": "archive only, not restored"},
    "page_brief": {"status": "checking or needs_human: a brief awaiting a person, nothing is published"},
    "signal_pull": {"status": _HIST},
    "report_receipt": {"published_by": "cleared by its rule", "withdrawn_by": "cleared by its rule"},
    "crm_sync_record": {"erased": _HIST},
    "erasure_log": {"approved_by": "whole table archive only (tables.ARCHIVE_ONLY): proof of a past erasure, "
                                   "never restored"},
    "concierge_topic": {"approved_by": "record of an old approval; the topic itself is switched off",
                        "approved_at": "record of an old approval; the topic itself is switched off"},
}
# Tables reviewed that have no authorising column of their own, with why.
NO_STATE = {
    "ad_spend_import": "history of accepted spend files; nothing is spent from it",
    "newsletter_issue": "points at a variant, which is demoted; no state column",
    "founder_post": "points at a variant, which is demoted; no state column",
    "nurture_step_draft": "points at a message, which is demoted; no state column",
    "crm_sync_record": "history of a sync; a new sync needs a new run",
    "voice_rule": "shapes drafting only; nothing is sent from it",
    "holdout_experiment": "history of which units withheld ads; it pauses nothing and a person acts on the ads desk",
    "holdout_observation": "numbers recorded for a past experiment; nothing is sent or spent from them",
    "billing_rate": "whole table archive only (tables.ARCHIVE_ONLY): a price the old client agreed is not restored",
    "billing_statement": "whole table archive only: an issued bill is history and is never restored",
    "billing_line": "whole table archive only: its linked records are voided or not restored on import",
    "erasure_request": "whole table archive only: a past request about the old client's rows, never restored",
    "erasure_log": "whole table archive only: proof of a past erasure, never restored",
    "retention_policy": "whole table archive only: a period is authority to pseudonymise, so the restored client sets "
                        "its own",
    "panel_round": "a sealed ranking and its baseline; history, never an approval or a send",
    "panel_head": "the chain head, written by a database trigger; nothing is sent from it",
    "panel_score": "history of how a ranking did; the panel's vote is worked out from it, never stored",
    "counterfactual_run": "a labelled simulation about a public company; history, nothing is sent or approved from it",
    "counterfactual_evidence": "public pages a simulation was built from; outside text, never an instruction",
    "claim_pack_import": "keeps pack_expires_at, so the pack expiry guard still applies to the copied claims",
}


def neutralise(table: str, row: Row, target: str, now: datetime) -> Row | None:
    """The row as the restored client may hold it, or None when it is not restored."""
    rule = RULES.get(table)
    return rule[1](row, target, now) if rule else row


__all__ = ["KEPT", "NO_STATE", "RULES", "neutralise", "state_like_columns"]
