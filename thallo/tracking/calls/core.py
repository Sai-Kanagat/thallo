# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Pure call rules and the guarded handoff to the lead desk."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from thallo.contracts.enums import MessageChannel, TouchKind
from thallo.contracts.models import Lead, Message, Person, Touch
from thallo.leads import Desk
from thallo.leads.desk import norm_phone
from thallo.leads.touches import TouchEvent


class CallProvider(StrEnum):
    TWILIO = "twilio"
    CALLRAIL = "callrail"


class CallOutcome(StrEnum):
    ANSWERED = "answered"
    MISSED = "missed"
    OTHER = "other"


@dataclass(frozen=True)
class CallEvent:
    provider: CallProvider
    provider_call_id: str
    occurred_at: datetime
    caller: str | None
    tracking_number: str
    direction: str
    outcome: CallOutcome
    source: str | None = None
    campaign: str | None = None

    @property
    def dedupe_key(self) -> str:
        value = f"{self.provider.value}:{self.provider_call_id}"
        return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TrackedNumber:
    number: str
    channel: MessageChannel
    source: str
    campaign_id: str | None = None
    ad_id: str | None = None
    variant_id: str | None = None
    tracked_link_id: str | None = None


@dataclass(frozen=True)
class CallAttribution:
    call: CallEvent
    channel: MessageChannel
    source: str
    campaign_id: str | None
    ad_id: str | None
    variant_id: str | None
    tracked_link_id: str | None


def attribute_call(call: CallEvent, numbers: Iterable[TrackedNumber]) -> CallAttribution | None:
    """Resolve by exact normalized tracking number. Unknown numbers remain unattributed."""
    number = norm_phone(call.tracking_number)
    if number is None:
        return None
    matches = [item for item in numbers if norm_phone(item.number) == number]
    if len(matches) != 1:
        return None
    match = matches[0]
    return CallAttribution(call, match.channel, call.source or match.source, match.campaign_id,
                           match.ad_id, match.variant_id, match.tracked_link_id)


def dedupe_calls(calls: Iterable[CallEvent]) -> list[CallEvent]:
    """Return one stable record per provider call id; conflicting final records fail closed."""
    unique: dict[str, CallEvent] = {}
    for call in calls:
        previous = unique.get(call.dedupe_key)
        if previous is not None and previous != call:
            raise ValueError(f"conflicting records for {call.provider.value} call {call.provider_call_id}")
        unique[call.dedupe_key] = call
    return sorted(unique.values(), key=lambda call: (call.occurred_at, call.dedupe_key))


def draft_missed_call(desk: Desk, attribution: CallAttribution, *, booking_url: str) -> Message | None:
    """Create a draft only through the lead desk's existing consent and template gate.

    The approved SMS template must already contain the booking URL and an explicit AI label.
    A draft is created only during the minute after the call. This function never sends.
    """
    call = attribution.call
    now = desk.clock.now()
    age = now - call.occurred_at
    if (call.outcome is not CallOutcome.MISSED or call.direction != "inbound" or call.caller is None
            or attribution.channel is not MessageChannel.SMS or age < timedelta(0) or age > timedelta(minutes=1)):
        return None
    if not booking_url.startswith("https://"):
        return None

    approved = desk.acknowledgement_template()
    if approved is None:
        return None
    template, _approval = approved
    label = re.search(r"\bAI\b|\bartificial intelligence\b|\bintelligenza artificiale\b|\bassistente virtuale\b",
                      template.body, flags=re.IGNORECASE)
    if template.channel is not MessageChannel.SMS or booking_url not in template.body or label is None:
        return None

    caller = norm_phone(call.caller)
    if caller is None:
        return None
    person = next((p for p in desk.tx.list_all(Person) if norm_phone(p.phone) == caller), None)
    if person is not None and not desk.consent(person, MessageChannel.SMS).allowed:
        # A caller's phone number alone is not consent. The lead touch can still be recorded.
        prior_touch = next((touch for touch in desk.tx.list_all(Touch, code=_touch_code(call))), None)
        if prior_touch is not None:
            return None
        desk.intake(_touch_event(attribution))
        return None

    prior_touch = next((touch for touch in desk.tx.list_all(Touch, code=_touch_code(call))), None)
    if prior_touch is not None:
        if prior_touch.person_id is None or prior_touch.person_id != (person.id if person else None):
            return None
        lead = next((row for row in desk.tx.list_all(Lead, person_id=person.id)
                     if row.first_touch_id == prior_touch.id or row.state.value not in {"won", "lost"}), None)
        if lead is None:
            return None
        draft = desk.draft_acknowledgement(lead.id)
        if draft is not None:
            return draft
        return next((message for message in desk.tx.list_all(Message, lead_id=lead.id)
                     if message.template_id == template.id and message.template_approval_id is not None), None)

    lead = desk.intake(_touch_event(attribution))
    # draft_acknowledgement is idempotent and rechecks the approved template, exact-recipient
    # consent, region policy and footer through Desk._new_draft.
    draft = desk.draft_acknowledgement(lead.id)
    if draft is not None:
        return draft
    return next((message for message in desk.tx.list_all(Message, lead_id=lead.id)
                 if message.template_id == template.id and message.template_approval_id is not None), None)


def _touch_event(attribution: CallAttribution) -> TouchEvent:
    call = attribution.call
    return TouchEvent(kind=TouchKind.CALL, occurred_at=call.occurred_at, phone=call.caller,
                      code=_touch_code(call), variant_id=attribution.variant_id,
                      ad_id=attribution.ad_id, tracked_link_id=attribution.tracked_link_id,
                      self_report=attribution.source)


def _touch_code(call: CallEvent) -> str:
    # Touch.code allows 40 characters. A fixed-length digest avoids truncating vendor call ids.
    return f"call:{call.dedupe_key[:32]}"


def _required(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"fixture is missing {key}")
    return value.strip()


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("call timestamp must include a timezone")
    return parsed


__all__ = ["CallAttribution", "CallEvent", "CallOutcome", "CallProvider", "TrackedNumber",
           "attribute_call", "dedupe_calls", "draft_missed_call"]
