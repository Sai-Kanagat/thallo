# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The simulation label. It is a constant and a base type, so no demo output can omit it."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

SIMULATION_LABEL = ("SIMULATION. Fictional business, mock providers, invented numbers. "
                    "Not a real client and not a result.")
_LabelType = Literal[
    "SIMULATION. Fictional business, mock providers, invented numbers. Not a real client and not a result."]


class Simulated(BaseModel):
    """Base for every demo output. `simulation` can only be true and `label` can only be the constant."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    simulation: Literal[True] = True
    label: _LabelType = SIMULATION_LABEL
