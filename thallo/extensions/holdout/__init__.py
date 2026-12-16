# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Holdout experiments (WP-34): true lift from withholding ads, reported with an interval or not at all."""
from thallo.extensions.holdout.records import HoldoutExperiment, HoldoutObservation, Mode
from thallo.extensions.holdout.service import HoldoutError, Holdouts
from thallo.extensions.holdout.stats import Lift, assign, bootstrap_lift

__all__ = ["HoldoutError", "HoldoutExperiment", "HoldoutObservation", "Holdouts", "Lift", "Mode", "assign",
           "bootstrap_lift"]
