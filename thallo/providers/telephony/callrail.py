# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Normalize a CallRail call resource fixture, without API access or recording retrieval."""
from __future__ import annotations

from typing import Any

from thallo.tracking.calls.core import CallEvent, CallOutcome, CallProvider, _required, _timestamp


def normalize_callrail(payload: dict[str, Any]) -> CallEvent:
    direction = _required(payload, "direction").casefold()
    answered = payload.get("answered")
    if not isinstance(answered, bool):
        raise ValueError("fixture field answered must be boolean")
    call_type = payload.get("call_type")
    voicemail = payload.get("voicemail") is True or call_type in {"voicemail", "voicemail_transcription"}
    outcome = (CallOutcome.OTHER if voicemail else
               CallOutcome.ANSWERED if answered else CallOutcome.MISSED)
    caller = payload.get("customer_phone_number")
    return CallEvent(provider=CallProvider.CALLRAIL, provider_call_id=_required(payload, "id"),
                     occurred_at=_timestamp(_required(payload, "start_time")),
                     caller=caller if isinstance(caller, str) else None,
                     tracking_number=_required(payload, "tracking_phone_number"), direction=direction,
                     outcome=outcome, source=payload.get("source") if isinstance(payload.get("source"), str) else None,
                     campaign=payload.get("campaign") if isinstance(payload.get("campaign"), str) else None)


__all__ = ["normalize_callrail"]
