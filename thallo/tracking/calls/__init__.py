# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Fixture-first call normalization, attribution and missed-call drafts (WP-44).

This package never talks to a telephony provider. Provider payloads enter through the fixture
normalizers in ``thallo.providers.telephony``; draft creation stays behind the lead desk's existing
consent and approved-template checks.
"""

from thallo.tracking.calls.core import (
    CallAttribution,
    CallEvent,
    CallOutcome,
    CallProvider,
    TrackedNumber,
    attribute_call,
    dedupe_calls,
    draft_missed_call,
)

__all__ = ["CallAttribution", "CallEvent", "CallOutcome", "CallProvider", "TrackedNumber",
           "attribute_call", "dedupe_calls", "draft_missed_call"]
