# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Demo client (WP-25): a fictional business and a month you can replay on the fake clock.

Everything here is a simulation. Every provider is a mock(), nothing leaves the process, and every
screen and output carries the simulation label.
"""
from thallo.demo.labels import SIMULATION_LABEL, Simulated
from thallo.demo.replay import DemoMonth, DemoRecord, DemoScreen, render_text
from thallo.demo.world import BUSINESS, DemoBusiness, ScriptedEvent, month_script

__all__ = ["BUSINESS", "DemoBusiness", "DemoMonth", "DemoRecord", "DemoScreen", "SIMULATION_LABEL", "ScriptedEvent",
           "Simulated", "month_script", "render_text"]
