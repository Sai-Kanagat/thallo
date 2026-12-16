# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Fixture-only adapters for telephony event shapes. No SDK, transport or live registration."""

from thallo.providers.telephony.callrail import normalize_callrail
from thallo.providers.telephony.twilio import normalize_twilio

__all__ = ["normalize_callrail", "normalize_twilio"]
