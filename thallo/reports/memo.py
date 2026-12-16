# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The monthly memo: what went out, what it did, what it cost, what to look at next. Plain text,
deterministic, no model call. Misses come first. Every figure carries its sample size and method.
It reports what the rows say; "levers" are the plan's own list of what moves each target
(BUILD_PLAN 2.2), named as options for a person, never as a decision."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from thallo.contracts.models import Publication
from thallo.reports import targets as tg
from thallo.reports.records import Verdict

LEVERS = {
    "T1": "fewer pieces, bundle approval, voice capture in place of the interview",
    "T2": "real photos requested, the slop catalogue, rejection reasons routed to the fix",
    "T3": "voice rules with provenance, briefs from real source; read it beside outcome per piece",
    "T4": "claims as variables, the weekly 20-sentence hand audit",
    "T5": "content ready three days early, the evergreen bench, reviewer nudges",
    "T6": "set the allowable cost per booking, feed won deals back, stop rules",
    "T7": "faster first response, no outreach to low-fit leads",
    "T8": "model tiering and caching, per-run caps",
}


def _line(t: tg.Target) -> str:
    head = f"{t.key} {t.name}: {t.value_text} ({t.n} {t.n_unit}, goal: {t.goal.lower()})."
    extra = f" 95% bound {t.bound}." if t.bound else ""
    note = f" {t.note}" if t.note else ""
    return f"{head}{extra} Method: {t.method}{note}"


def build(tx: Any, now: datetime, period: str, targets: list[tg.Target] | None = None) -> dict:
    items = targets if targets is not None else tg.compute(tx, now, period)
    start, end = tg.parse_period(period)
    sent = [p for p in tx.list_all(Publication) if p.sent_at is not None and start <= p.sent_at < end]
    missed = [t for t in items if t.verdict is Verdict.MISSED]
    unknown = [t for t in items if t.status == tg.NOT_ENOUGH]
    inconclusive = [t for t in items if t.status == tg.MEASURED and t.verdict is Verdict.NOT_ENOUGH_DATA]
    met = [t for t in items if t.verdict is Verdict.MET]
    t8 = next(t for t in items if t.key == "T8")
    sections = [
        {"title": "Misses first", "lines": [_line(t) for t in missed] or ["No measured target missed its goal."]},
        {"title": "Cannot be judged yet", "lines": [_line(t) for t in unknown + inconclusive]
         or ["Every target had enough data."]},
        {"title": "Goals met", "lines": [_line(t) for t in met] or ["No target has shown its goal yet."]},
        {"title": "What went out", "lines": [f"{len(sent)} publication(s) sent in {period}."]},
        {"title": "What it cost", "lines": [f"{t8.key} {t8.value_text} from {t8.n} ledger entries."]},
        {"title": "What to look at next", "lines": [f"{t.key}: options in the plan are {LEVERS[t.key]}."
                                                    for t in missed + unknown] or ["Nothing flagged."]},
    ]
    text = f"Monthly memo, {period}\n\n" + "\n\n".join(
        s["title"] + "\n" + "\n".join(s["lines"]) for s in sections)
    return {"period": period, "sections": sections, "text": text, "targets": [t.as_dict() for t in items]}


__all__ = ["LEVERS", "build"]
