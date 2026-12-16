# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Counterfactual Quarter (WP-31): a labelled simulation of what we would have planned, from public pages dated
before a cut-off. It refuses on thin evidence and sends nothing."""
from thallo.extensions.counterfactual.records import (
    CounterfactualEvidence,
    CounterfactualLink,
    CounterfactualRun,
    make_label,
)
from thallo.extensions.counterfactual.research import (
    Ask,
    Findings,
    ManualResearcher,
    RegistryResearcher,
    ResearchError,
)
from thallo.extensions.counterfactual.service import (
    CounterfactualError,
    Counterfactuals,
    IssuedLink,
    Refused,
    check_claims,
)
from thallo.extensions.counterfactual.text import TextDrafter

__all__ = ["Ask", "CounterfactualError", "CounterfactualEvidence", "CounterfactualLink", "CounterfactualRun",
           "Counterfactuals", "Findings", "IssuedLink", "ManualResearcher", "RegistryResearcher", "Refused",
           "ResearchError", "TextDrafter", "check_claims", "make_label"]
