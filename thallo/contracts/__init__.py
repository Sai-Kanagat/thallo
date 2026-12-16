# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Frozen contracts for Cortex Operator (WP-00).

Only the lead changes these files. See docs/contracts.md for the change rule.

The names re-exported below come from the original engine and keep the
existing imports working until each owning package ports them.
"""
from thallo.contracts.legacy import (
    BrandSettings,
    Cockpit,
    Decision,
    Item,
    MetricsSource,
    Passport,
    Publisher,
    Status,
    Writer,
    sha256,
    week_offsets,
)

CONTRACT_VERSION = "2.6.0"

__all__ = [
    "CONTRACT_VERSION",
    "BrandSettings",
    "Cockpit",
    "Decision",
    "Item",
    "MetricsSource",
    "Passport",
    "Publisher",
    "Status",
    "Writer",
    "sha256",
    "week_offsets",
]
