"""Which tenant tables hold personal data, and what pseudonymising a data subject does to each.

Every tenant table is in exactly one of three lists (a test fails when a new table is in none):
  RULES        tables that hold a data subject's personal data and are erased by a rule below
  GAPS         tables that can hold personal data this package cannot tie to one subject by email or
               phone. They are named, not skipped silently, and the API reports them with every preview.
  NOT_PERSONAL every other tenant table, with the reason.

Pseudonymise, never delete. The audit log, approvals, billing lines, publications, bookings and the send
ledgers reference a person's rows by id, and several are append-only or hash-chained. A delete would be
refused or would break a chain. A rule therefore blanks the personal columns of the row and keeps its id,
dates and state: the structure that other records and the chains point at stays whole, and the personal
data in it is gone. A rule never changes a row's authority: nothing becomes approved, sent or signed.

A rule also stops contact: drafts are discarded, sequences stopped, subscriptions unsubscribed, consents
and ad consents withdrawn, unsent sends failed. Rules only write columns the app role may update.

What stays: the erasure log keeps a salted hash of the identifier, counts per table and a hash of the
rows shown to the approver. Copies held by outside processors (see `processors.py`) are not reached from
here: the CRM copy is removed by the next person-approved CRM sync (the person now has no contact data, so
the projection becomes an erase record), and everything else is a manual step.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from thallo.ads.records import AdConsent
from thallo.contracts.models import Booking, Consent, Lead, Message, Person, Touch
from thallo.contracts.states import MessageState
from thallo.engage.records import EngageItem
from thallo.extensions.concierge.records import ConciergeHandover, HandoverState
from thallo.extensions.newsletter.records import NewsletterDelivery, NewsletterSubscriber
from thallo.extensions.privacy.records import SubjectKind
from thallo.extensions.proof.records import BuyerNote, ProofGrant, ProofMaterial, ProofPiece
from thallo.leads.records import ConsentRecipient, ContactCandidate, LeadMessageSend, SendState
from thallo.nurture.records import EnrolmentState, NurtureEnrolment

ERASED = "[erased]"
_UNSENT = (SendState.APPROVED, SendState.OPENED)


def gone(row_id: str) -> str:
    """A unique stand-in for a contact string (consent_recipient has a unique key over it)."""
    return f"erased:{row_id}"


def gone_email(row_id: str) -> str:
    """Passes the subscriber table's own checks (lower case, one @) and its unique key."""
    return f"erased-{row_id.replace('-', '')[:16]}@erased.invalid"


@dataclass
class Scope:
    """The ids a rule looks at. Built from persons (a request, a lead's expiry) or seeded directly
    (the retention job for messages, engage items and subscriptions)."""

    tx: Any
    now: datetime
    kind: SubjectKind | None = None
    value: str | None = None  # the normalised identifier; used only to read free text, never stored
    person_ids: set[str] = field(default_factory=set)
    lead_ids: set[str] = field(default_factory=set)
    message_ids: set[str] = field(default_factory=set)
    consent_ids: set[str] = field(default_factory=set)
    subscriber_ids: set[str] = field(default_factory=set)
    engage_ids: set[str] = field(default_factory=set)

    @classmethod
    def for_persons(cls, tx: Any, now: datetime, person_ids: Iterable[str], *, kind: SubjectKind | None = None,
                    value: str | None = None) -> Scope:
        ids = set(person_ids)
        s = cls(tx=tx, now=now, kind=kind, value=value, person_ids=ids)
        if not ids:
            return s
        s.lead_ids = {r.id for r in tx.list_all(Lead) if r.person_id in ids}
        s.message_ids = {r.id for r in tx.list_all(Message) if r.person_id in ids}
        s.consent_ids = {r.id for r in tx.list_all(Consent) if r.person_id in ids}
        s.subscriber_ids = {r.id for r in tx.list_all(NewsletterSubscriber) if r.person_id in ids}
        s.engage_ids = {r.id for r in tx.list_all(EngageItem) if r.lead_id in s.lead_ids}
        return s

    def of(self, model: type, attr: str, ids: set[str]) -> list[Any]:
        return [r for r in self.tx.list_all(model) if getattr(r, attr) in ids] if ids else []


# Characters that make a match part of a longer local part: the ones real addresses use (letters, digits,
# `._%+-`). Rarer RFC 5322 characters such as `!`, `/`, `'` or a backtick count as delimiters, so a quoted,
# slashed or code-wrapped address is still found. The choice errs towards finding a mention: on an erasure
# request, leaving personal data behind is the worse mistake, and the approver sees the counts first.
_LOCAL_BEFORE = r"A-Za-z0-9._%+-"
NATIONAL_MIN = 9  # a number written without its country code still names one line from this many digits
_SEP = r"[\s().\-/]{0,3}"  # how people separate digits: spaces, dots, dashes, slashes, brackets
_SEP_CHARS = " \t\n\r\f\v().-/"


def _digits(digits: str) -> str:
    """The digits in order, with up to three separator characters between any two."""
    return _SEP.join(re.escape(d) for d in digits)


def mentions(text: str | None, kind: SubjectKind | None, value: str | None) -> bool:
    """Does free text hold the identifier, bounded so it is not part of a longer one?

    Email: the text is casefolded like the stored value, then the address must not continue into address
    characters on either side, so erasing bo@x.it never touches jumbo@x.it or bo@x.it.evil.com, while
    `<bo@x.it>`, `mailto:bo@x.it` and `?to=bo@x.it` still match.
    Phone: the full number with or without `+`/`00`, any common separators; or the national number (its last
    NATIONAL_MIN or more digits) when what stands before it, separators skipped, is not a digit or `+`, so a
    different country code never matches. No tokenising first: a greedy token can swallow a neighbour and
    miss a real occurrence, which would leave personal data behind."""
    if not text or kind is None or not value:
        return False
    if kind is SubjectKind.EMAIL:
        pattern = rf"(?<![{_LOCAL_BEFORE}]){re.escape(value.casefold())}(?![a-z0-9-]|\.[a-z0-9])"
        return re.search(pattern, text.casefold()) is not None
    want = value.lstrip("+")
    if re.search(rf"(?<![\d+])(?:\+|00)?{_SEP}{_digits(want)}(?!\d)", text):
        return True
    for k in range(NATIONAL_MIN, len(want)):
        for m in re.finditer(rf"(?<!\d){_digits(want[-k:])}(?!\d)", text):
            before = text[:m.start()].rstrip(_SEP_CHARS)
            if not before or not (before[-1].isdigit() or before[-1] == "+"):
                return True
    return False


# ---------------------------------------------------------------------------------------------- rules
Rows = Callable[[Scope], list[Any]]
Blank = Callable[[Any, Scope], dict[str, Any]]


@dataclass(frozen=True)
class Rule:
    model: type
    rows: Rows
    blank: Blank
    what: str  # for the reader: the columns blanked and what is stopped


def _person(r: Person, s: Scope) -> dict:
    return {"display_name": ERASED, "email": None, "phone": None}


def _message(r: Message, s: Scope) -> dict:
    out: dict[str, Any] = {"body": ERASED}
    if r.state in (MessageState.DRAFTED, MessageState.QUEUED):
        out["state"] = MessageState.DISCARDED
    return out


def _send(r: Any, s: Scope) -> dict:
    out: dict[str, Any] = {"recipient": gone(r.id)}
    if r.state in _UNSENT:
        out.update(state=SendState.FAILED, detail="erased", updated_at=s.now)
    return out


def _delivery(r: NewsletterDelivery, s: Scope) -> dict:
    out: dict[str, Any] = {"recipient": gone_email(r.subscriber_id)}
    if r.state in _UNSENT:
        out.update(state=SendState.FAILED, detail="erased", updated_at=s.now)
    return out


def _subscriber(r: NewsletterSubscriber, s: Scope) -> dict:
    return {"recipient": gone_email(r.id), "unsubscribed_at": r.unsubscribed_at or s.now}


def _enrolment(r: NurtureEnrolment, s: Scope) -> dict:
    if r.state is EnrolmentState.ACTIVE:
        return {"state": EnrolmentState.STOPPED, "stop_reason": "erased", "updated_at": s.now}
    return {}


def _handovers(s: Scope) -> list[ConciergeHandover]:
    if s.value is None:
        return []
    return [h for h in s.tx.list_all(ConciergeHandover)
            if mentions(h.contact, s.kind, s.value) or mentions(h.untrusted_message, s.kind, s.value)]


def _handover(r: ConciergeHandover, s: Scope) -> dict:
    # The table's own rule: an erased handover holds neither contact nor message.
    return {"state": HandoverState.ERASED if r.state is HandoverState.OPEN else r.state, "contact": None,
            "untrusted_message": None}


RULES: dict[str, Rule] = {
    "person": Rule(Person, lambda s: s.of(Person, "id", s.person_ids), _person,
                   "name, email and phone blanked; the row and its id stay"),
    "lead": Rule(Lead, lambda s: s.of(Lead, "person_id", s.person_ids), lambda r, s: {"answers": {}},
                 "free-text qualifying answers cleared; state, fit and dates stay"),
    "touch": Rule(Touch, lambda s: s.of(Touch, "person_id", s.person_ids), lambda r, s: {"self_report": None},
                  "the visitor's own words cleared"),
    "booking": Rule(Booking, lambda s: s.of(Booking, "lead_id", s.lead_ids), lambda r, s: {"provider_ref": None},
                    "the scheduler's reference (it can carry an address) cleared; the slot and state stay"),
    "message": Rule(Message, lambda s: s.of(Message, "id", s.message_ids), _message,
                    "body cleared; a draft or queued message is discarded"),
    "lead_message_send": Rule(LeadMessageSend, lambda s: s.of(LeadMessageSend, "id", s.message_ids), _send,
                              "recipient replaced; a send not yet confirmed is marked failed"),
    "consent": Rule(Consent, lambda s: s.of(Consent, "id", s.consent_ids),
                    lambda r, s: {"subject_label": None, "evidence": ERASED,
                                  "withdrawn_at": r.withdrawn_at or s.now},
                    "label and evidence cleared; the consent is withdrawn"),
    "consent_recipient": Rule(ConsentRecipient, lambda s: s.of(ConsentRecipient, "consent_id", s.consent_ids),
                              lambda r, s: {"recipient": gone(r.id)}, "the covered address or number replaced"),
    "lead_contact_candidate": Rule(ContactCandidate, lambda s: s.of(ContactCandidate, "lead_id", s.lead_ids),
                                   lambda r, s: {"value": gone(r.id)}, "the unverified address or number replaced"),
    "newsletter_subscriber": Rule(NewsletterSubscriber,
                                  lambda s: s.of(NewsletterSubscriber, "id", s.subscriber_ids), _subscriber,
                                  "address replaced; the subscription is ended"),
    "newsletter_delivery": Rule(NewsletterDelivery,
                                lambda s: s.of(NewsletterDelivery, "subscriber_id", s.subscriber_ids), _delivery,
                                "address replaced; a delivery not yet confirmed is marked failed"),
    "nurture_enrolment": Rule(NurtureEnrolment, lambda s: s.of(NurtureEnrolment, "person_id", s.person_ids),
                              _enrolment, "an active sequence is stopped"),
    "engage_item": Rule(EngageItem, lambda s: s.of(EngageItem, "id", s.engage_ids),
                        lambda r, s: {"author": None, "text": ERASED, "suggested_reply": None, "permalink": None},
                        "author, text, suggested reply and link cleared"),
    "concierge_handover": Rule(ConciergeHandover, _handovers, _handover,
                               "contact and message erased (found by the identifier inside the free text)"),
    "proof_grant": Rule(ProofGrant, lambda s: s.of(ProofGrant, "person_id", s.person_ids),
                        lambda r, s: {"name_shown": None}, "the name shown under a quote cleared"),
    "proof_material": Rule(ProofMaterial, lambda s: s.of(ProofMaterial, "person_id", s.person_ids),
                           lambda r, s: {"text": ERASED} if r.text is not None else {},
                           "the quoted words cleared; withdrawn by the consent sweep"),
    "proof_piece": Rule(ProofPiece, lambda s: s.of(ProofPiece, "person_id", s.person_ids),
                        lambda r, s: {"body": ERASED, "card": {}},
                        "body and card cleared; withdrawn and flagged by the consent sweep"),
    "buyer_note": Rule(BuyerNote, lambda s: s.of(BuyerNote, "consent_id", s.consent_ids),
                       lambda r, s: {"phrase": ERASED}, "the phrase cleared; withdrawn by the consent sweep"),
    "ad_consent": Rule(AdConsent, lambda s: s.of(AdConsent, "person_id", s.person_ids),
                       lambda r, s: {"evidence": ERASED, "withdrawn_at": r.withdrawn_at or s.now},
                       "evidence cleared; the ad consent is withdrawn"),
}

# ---------------------------------------------------------------------------------------------- gaps
GAPS: dict[str, str] = {
    "account": "a company record (name, domain); one person can be a company, but nothing keys it to an email or phone",
    "sales_quote": "customer_label is free text a person typed; no key ties it to a person row",
    "gbp_inbox_item": "a reviewer's name and review text from a Business Profile export; no key to a person row",
    "source": "recordings and transcripts can contain a customer's words; not keyed to a person",
    "media": "photos and clips can show a person; consent withdrawal stops use, the file is a person's decision",
    "media_file": "the stored bytes of media; see media",
    "sales_entry": "sales questions typed by staff; may name a customer; not keyed to a person",
    "capture_answer": "the owner's own interview answers; not a customer's, but they can mention one",
    "app_user": "staff sign-ins; removing a person's access is a separate step (identity lives outside the client)",
}


def _group(reason: str, *tables: str) -> dict[str, str]:
    return dict.fromkeys(tables, reason)


NOT_PERSONAL: dict[str, str] = {
    **_group("brand, planning or content the business wrote; no data subject",
             "ad", "asset", "brief", "bundle", "campaign", "claim", "claim_pack_import", "growth_model", "idea",
             "idea_signal", "pillar", "play", "plan_slot", "planner_mirror", "planner_slot", "planner_week",
             "page_brief", "prompt_version", "voice_rule", "variant", "variant_claim", "variant_media",
             "message_template", "nurture_sequence", "newsletter_issue", "founder_post", "forecast",
             "forecast_head", "forecast_score", "regression_case", "rule_proposal", "decision_proposal",
             "eval_run", "blind_item", "blind_score", "subtract_idea", "subtract_memo", "graveyard_entry",
             "report_receipt", "shot_request", "capture_question", "tracking_code", "tracked_link",
             "region_policy", "lead_desk_setting", "concierge_setting", "concierge_topic", "earned_reply_opt_in",
             "gbp_profile_proposal", "gbp_reply_draft", "webinar_session", "som_check", "signal", "signal_pull",
             "edit", "check_result", "counterfactual_run", "counterfactual_evidence", "counterfactual_link",
             "holdout_experiment", "holdout_observation", "panel_round", "panel_head", "panel_score",
             "lead_action"),
    **_group("ids, hashes, states and money only; no contact data (it points at rows the rules pseudonymise)",
             "ad_change", "ad_outcome_upload", "ad_spend_import", "spend_snapshot", "spend_proposal", "cost_cap",
             "cost_day_total", "cost_ledger", "billing_line", "billing_rate", "billing_statement", "deal",
             "outcome", "publication", "publication_send", "metric_snapshot", "approval", "crm_sync_record",
             "nurture_step_draft", "gbp_decision", "proof_ask", "proof_flag", "autonomy_state", "breaker_trip",
             "incident",
             "trust_audit_sentence", "trust_canary", "trust_item", "trust_task", "erasure_request", "erasure_log",
             "retention_policy"),
    **_group("append-only ledger of ids and hashes (UPDATE refused); payloads carry no contact data "
             "(read in the code, not proven)", "audit_log", "event_log", "event_delivery"),
    **_group("credentials, connections and operations; never a data subject", "api_token", "vault_secret",
             "connection", "connection_health", "health_run", "job", "token_warning", "channel_account"),
    **_group("legacy single-brand engine snapshot, superseded", "engine_claim", "engine_draft", "engine_entry",
             "engine_metric", "engine_passport", "engine_progress", "engine_score", "engine_sealed",
             "engine_taste"),
}


def classified() -> set[str]:
    return set(RULES) | set(GAPS) | set(NOT_PERSONAL)


__all__ = ["ERASED", "GAPS", "NOT_PERSONAL", "RULES", "Rule", "Scope", "classified", "gone", "gone_email",
           "mentions"]
