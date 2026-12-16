# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Normalize a Twilio Voice status callback fixture, without validating webhooks or networking."""
from __future__ import annotations

from typing import Any

from thallo.tracking.calls.core import CallEvent, CallOutcome, CallProvider, _required, _timestamp

FINAL_MISSED = frozenset({"busy", "no-answer"})


def normalize_twilio(payload: dict[str, Any]) -> CallEvent:
    direction = _required(payload, "Direction").casefold()
    status = _required(payload, "CallStatus").casefold()
    if status in FINAL_MISSED:
        outcome = CallOutcome.MISSED
    elif status == "completed":
        outcome = CallOutcome.ANSWERED
    else:
        outcome = CallOutcome.OTHER
    return CallEvent(provider=CallProvider.TWILIO, provider_call_id=_required(payload, "CallSid"),
                     occurred_at=_timestamp(_required(payload, "Timestamp")),
                     caller=payload.get("From") if isinstance(payload.get("From"), str) else None,
                     tracking_number=_required(payload, "To"), direction=direction, outcome=outcome)


__all__ = ["normalize_twilio"]
