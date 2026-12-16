# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The eight targets (BUILD_PLAN 1, module 22), computed from the tenant's own rows.

Deterministic code, no model calls. Every target returns its value, its sample size, its method,
and an honest status: `measured`, or `not_enough_data` when the sample is under the minimum (the
value is then None, never zero). Where a goal is a bound ("under 1%"), it is judged on the 95%
upper bound from `thallo.trust.ladder`, so a small sample cannot claim a win: it reports the point
value and says the bound is still above the goal. Misses are listed first.

Approval rate is built only through `thallo.learning.summary.ApprovalWithOutcomes`, so it can never
appear without the outcome per piece beside it (QUALITY_BAR 4 and 9).

T6 and T7 attribute a lead to ads only when its first touch names an ad. Leads with no known
source are counted and shown, never guessed.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from thallo.contracts.enums import ApprovalSubject, OutcomeKind, RejectionReason
from thallo.contracts.models import (
    Approval,
    Booking,
    CostEntry,
    Deal,
    Edit,
    Lead,
    MetricSnapshot,
    Outcome,
    PlanSlot,
    Publication,
    SpendSnapshot,
    Tenant,
    Touch,
    Variant,
)
from thallo.contracts.states import BookingState, PlanSlotState
from thallo.learning.summary import ApprovalWithOutcomes, PieceOutcome
from thallo.measure.estimate import SMALL_SAMPLE
from thallo.reports.records import Verdict
from thallo.trust import ladder
from thallo.trust.records import AuditSentence, AuditVerdict

MEASURED = "measured"
NOT_ENOUGH = "not_enough_data"
ON_TIME_GRACE = timedelta(minutes=15)
MIN_N = {"T1": 5, "T2": 20, "T3": SMALL_SAMPLE, "T4": 20, "T5": 10, "T6": 5, "T7": 10, "T8": 1}


@dataclass
class Target:
    key: str
    name: str
    goal: str
    value: float | None
    value_text: str
    n: int
    n_unit: str
    min_n: int
    method: str
    status: str
    verdict: Verdict
    bound: str | None = None
    previous: float | None = None
    note: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"key": self.key, "name": self.name, "goal": self.goal, "value": self.value,
                "value_text": self.value_text, "sample_size": self.n, "sample_unit": self.n_unit,
                "min_sample": self.min_n, "method": self.method, "status": self.status,
                "verdict": self.verdict.value, "bound_95": self.bound, "previous": self.previous,
                "note": self.note, "detail": self.detail}


# ------------------------------------------------------------------ periods

def parse_period(period: str) -> tuple[datetime, datetime]:
    year, month = int(period[:4]), int(period[5:7])
    if not (len(period) == 7 and period[4] == "-" and 1 <= month <= 12):
        raise ValueError("period must be YYYY-MM")
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC)
    return start, end


def period_of(moment: datetime) -> str:
    return f"{moment.year:04d}-{moment.month:02d}"


def previous_period(period: str) -> str:
    start, _ = parse_period(period)
    return period_of(start - timedelta(days=1))


def _in(moment: datetime | None, start: datetime, end: datetime) -> bool:
    return moment is not None and start <= moment < end


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _not_enough(key: str, name: str, goal: str, n: int, unit: str, method: str, why: str) -> Target:
    return Target(key, name, goal, None, "Not enough data", n, unit, MIN_N[key], method, NOT_ENOUGH,
                  Verdict.NOT_ENOUGH_DATA, note=f"{why} Needs at least {MIN_N[key]} {unit}; has {n}.")


def _bounded(defects: int, n: int) -> float:
    return ladder.defect_upper_bound(defects, n)


# ------------------------------------------------------------------ approved pieces (T1, T2, T3)

def _approved_variants(tx: Any, start: datetime, end: datetime) -> list[tuple[Approval, Variant]]:
    out = []
    for a in tx.list_all(Approval, subject_kind=ApprovalSubject.BUNDLE):
        if a.canary or not _in(a.approved_at, start, end):
            continue
        for v in tx.list_all(Variant, bundle_id=a.subject_id):
            out.append((a, v))
    return out


def _t1(tx: Any, start: datetime, end: datetime, now: datetime) -> Target:
    name, goal = "Reviewer time", "Under 30 minutes a week"
    method = ("Sum of seconds on screen over real (non-canary) approvals in the month, divided by the weeks in the "
              "month. Selling time is excluded. Approvals with no recorded seconds are not counted.")
    real = [a for a in tx.list_all(Approval, subject_kind=ApprovalSubject.BUNDLE)
            if not a.canary and _in(a.approved_at, start, end)]
    rows = [a for a in real if a.seconds_on_screen is not None]
    untimed = len(real) - len(rows)
    said = f"{untimed} of {len(real)} approvals had no timing and are not in this figure."
    if len(rows) < MIN_N["T1"]:
        t = _not_enough("T1", name, goal, len(rows), "timed approvals", method, "Too few timed approvals.")
        t.note, t.detail = f"{t.note} {said}", {"approvals_without_timing": untimed, "approvals": len(real)}
        return t
    weeks = (min(end, max(now, start + timedelta(days=1))) - start).total_seconds() / (7 * 86400)
    minutes = sum(a.seconds_on_screen for a in rows) / 60 / max(weeks, 1 / 7)
    verdict = Verdict.MET if minutes <= 30 else Verdict.MISSED
    return Target("T1", name, goal, round(minutes, 1), f"{minutes:.1f} min a week", len(rows), "timed approvals",
                  MIN_N["T1"], method, MEASURED, verdict, note=said if untimed else None,
                  detail={"approvals_without_timing": untimed, "approvals": len(real)})


def _t2(tx: Any, start: datetime, end: datetime, now: datetime) -> Target:
    name, goal = "Design or generic rejection", "Under 10% of pieces decided"
    method = ("Pieces rejected with reason weak_visual or generic, over pieces decided (approved plus rejected) in "
              "the month. Judged on the 95% upper bound, not the point value.")
    bad = {RejectionReason.WEAK_VISUAL, RejectionReason.GENERIC}
    edits = [e for e in tx.list_all(Edit) if _in(e.created_at, start, end)]
    rejected = {e.variant_id for e in edits if e.rejection_reason is not None}
    design = {e.variant_id for e in edits if e.rejection_reason in bad}
    approved = {v.id for _, v in _approved_variants(tx, start, end)}
    n = len(rejected | approved)
    if n < MIN_N["T2"]:
        return _not_enough("T2", name, goal, n, "pieces decided", method, "Too few decided pieces.")
    k = len(design)
    rate, upper = k / n, _bounded(k, n)
    if upper <= 0.10:
        verdict, note = Verdict.MET, None
    elif rate > 0.10:
        verdict, note = Verdict.MISSED, None
    else:
        verdict, note = Verdict.NOT_ENOUGH_DATA, (f"The point value is under 10% but the 95% bound is {_pct(upper)}, "
                                                  "so the goal cannot be shown yet.")
    return Target("T2", name, goal, round(rate, 4), _pct(rate), n, "pieces decided", MIN_N["T2"], method, MEASURED,
                  verdict, bound=_pct(upper), note=note, detail={"design_or_generic": k})


def _outcome_text(tx: Any, variant_id: str) -> str | None:
    pubs = tx.list_all(Publication, variant_id=variant_id)
    snaps = [s for p in pubs for s in tx.list_all(MetricSnapshot, publication_id=p.id)]
    if not snaps:
        return None
    last = max(snaps, key=lambda s: (int(s.day), s.pulled_at))
    if not last.metrics:
        return None
    return f"day {int(last.day)}: " + ", ".join(f"{k} {v:g}" for k, v in sorted(last.metrics.items())[:4])


def _t3(tx: Any, start: datetime, end: datetime, now: datetime) -> Target:
    name, goal = "Approved without edits", "Rising month on month, always beside outcome per piece"
    method = ("Share of pieces approved with no edit row before approval, over pieces approved in the month. "
              "Shown only with the outcome per piece next to it, so bland copy cannot win.")
    edits: dict[str, datetime] = {}
    for e in tx.list_all(Edit):
        if e.rejection_reason is None:
            edits[e.variant_id] = min(edits.get(e.variant_id, e.created_at), e.created_at)
    pairs = _approved_variants(tx, start, end)
    if len(pairs) < MIN_N["T3"]:
        return _not_enough("T3", name, goal, len(pairs), "approved pieces", method, "Too few approved pieces.")
    pieces = [PieceOutcome(v.id, not (v.id in edits and edits[v.id] <= a.approved_at), _outcome_text(tx, v.id))
              for a, v in pairs]
    view = ApprovalWithOutcomes(pieces)
    with_outcome = sum(p.outcome is not None for p in pieces)
    return Target("T3", name, goal, round(view.approval_rate, 4), _pct(view.approval_rate), len(pieces),
                  "approved pieces", MIN_N["T3"], method, MEASURED, Verdict.NO_GOAL,
                  note=f"{with_outcome} of {len(pieces)} pieces have a measured outcome; "
                       "the rest show outcome missing.",
                  detail={"pieces": [{"variant_id": p.variant_id, "first_pass": p.approved_first_pass,
                                      "outcome": p.outcome if p.outcome is not None else "outcome missing"}
                                     for p in pieces[:50]]})


# ------------------------------------------------------------------ T4, T5

def _t4(tx: Any, start: datetime, end: datetime, now: datetime) -> Target:
    name, goal = "Factual errors at approval", "Under 1% of checkable sentences"
    method = ("Weekly hand audit: sentences a person marked correct or wrong in the month. Judged on the 95% upper "
              "bound (Clopper-Pearson). Pending sentences are not counted.")
    rows = [s for s in tx.list_all(AuditSentence)
            if s.verdict is not AuditVerdict.PENDING and _in(s.checked_at, start, end)]
    if len(rows) < MIN_N["T4"]:
        return _not_enough("T4", name, goal, len(rows), "sentences checked", method, "Too few sentences checked.")
    wrong = sum(s.verdict is AuditVerdict.WRONG for s in rows)
    rate, upper = wrong / len(rows), _bounded(wrong, len(rows))
    if upper <= 0.01:
        verdict, note = Verdict.MET, None
    elif rate >= 0.01:
        verdict, note = Verdict.MISSED, None
    else:
        verdict, note = Verdict.NOT_ENOUGH_DATA, (f"{wrong} wrong in {len(rows)}, but the 95% bound is {_pct(upper)}; "
                                                  "about 300 clean sentences are needed to show under 1%.")
    return Target("T4", name, goal, round(rate, 4), _pct(rate), len(rows), "sentences checked", MIN_N["T4"], method,
                  MEASURED, verdict, bound=_pct(upper), note=note, detail={"wrong": wrong})


def _t5(tx: Any, start: datetime, end: datetime, now: datetime) -> Target:
    name, goal = "On time", "Over 95% of slots"
    method = ("Plan slots due in the month (not killed), on time when the post went out within 15 minutes of the slot "
              "time. Open, missed and late slots count as late. Judged on the 95% bound.")
    slots = [s for s in tx.list_all(PlanSlot)
             if _in(s.starts_at, start, min(end, now)) and s.state != PlanSlotState.KILLED]
    if len(slots) < MIN_N["T5"]:
        return _not_enough("T5", name, goal, len(slots), "slots due", method, "Too few slots due.")
    ok = 0
    for s in slots:
        if s.variant_id and s.state in (PlanSlotState.PUBLISHED, PlanSlotState.BENCHED):
            pubs = [p for p in tx.list_all(Publication, variant_id=s.variant_id) if p.sent_at]
            ok += any(p.sent_at <= s.starts_at + ON_TIME_GRACE for p in pubs)
    late = len(slots) - ok
    rate, lower = ok / len(slots), 1 - _bounded(late, len(slots))
    if lower >= 0.95:
        verdict, note = Verdict.MET, None
    elif rate < 0.95:
        verdict, note = Verdict.MISSED, None
    else:
        verdict, note = Verdict.NOT_ENOUGH_DATA, (f"The point value is over 95% but the 95% lower bound is "
                                                  f"{_pct(lower)}, so the goal cannot be shown yet.")
    return Target("T5", name, goal, round(rate, 4), _pct(rate), len(slots), "slots due", MIN_N["T5"], method, MEASURED,
                  verdict, bound=f"lower {_pct(lower)}", note=note, detail={"late_or_missed": late})


# ------------------------------------------------------------------ money (T6, T7, T8)

def _spend(tx: Any, start: datetime, end: datetime) -> Decimal:
    """Ad spend in the month. Where a campaign has ad-level rows for a day they win over its
    campaign-level row, so one day is never counted twice."""
    days = [s for s in tx.list_all(SpendSnapshot) if start.date() <= s.day < end.date()]
    groups: dict[tuple[str, date], list[SpendSnapshot]] = defaultdict(list)
    for s in days:
        groups[(s.campaign_id, s.day)].append(s)
    total = Decimal(0)
    for rows in groups.values():
        ad_rows = [r for r in rows if r.ad_id is not None]
        total += sum((r.spend for r in (ad_rows or rows)), Decimal(0))
    return total


def _ad_leads(tx: Any, start: datetime, end: datetime) -> tuple[list[Lead], int]:
    touches = {t.id: t for t in tx.list_all(Touch)}
    leads = [le for le in tx.list_all(Lead) if _in(le.created_at, start, end)]
    paid = [le for le in leads if le.first_touch_id in touches and touches[le.first_touch_id].ad_id]
    return paid, len(leads) - sum(1 for le in leads if le.first_touch_id in touches)


def _t6(tx: Any, start: datetime, end: datetime, now: datetime, cur: str = "EUR") -> Target:
    name, goal = "Ad return", "Return compared with the allowable cost per booking (no figure set yet)"
    method = ("Won outcomes in the month whose lead's first touch names an ad, summed by the outcome's recorded "
              "amount only (never the deal value), divided by ad spend in the month. A won outcome with no amount "
              f"is counted as missing, not as zero. Amounts are in {cur}.")
    spend = _spend(tx, start, end)
    touches = {t.id: t for t in tx.list_all(Touch)}
    leads = {le.id: le for le in tx.list_all(Lead)}
    deals = {d.id: d for d in tx.list_all(Deal)}
    won, missing, revenue = 0, 0, Decimal(0)
    for o in tx.list_all(Outcome, kind=OutcomeKind.WON):
        deal = deals.get(o.deal_id)
        lead = leads.get(deal.lead_id) if deal else None
        touch = touches.get(lead.first_touch_id) if lead and lead.first_touch_id else None
        if _in(o.occurred_at, start, end) and touch is not None and touch.ad_id:
            if o.amount is None:
                missing += 1
            else:
                won += 1
                revenue += o.amount
    gap = f"{missing} won deal(s) from ads have no recorded amount and are not in the revenue." if missing else ""
    if spend <= 0 or won < MIN_N["T6"]:
        t = _not_enough("T6", name, goal, won, "won deals with an amount", method,
                        "No ad spend recorded." if spend <= 0 else "Too few won deals from ads with an amount.")
        t.note, t.detail = f"{t.note} {gap}".strip(), {"won_amount_missing": missing, "currency": cur}
        return t
    ratio = float(revenue / spend)
    return Target("T6", name, goal, round(ratio, 2), f"{cur} {ratio:.2f} back per {cur} 1 of ad spend", won,
                  "won deals with an amount", MIN_N["T6"], method, MEASURED, Verdict.NO_GOAL,
                  note=" ".join(x for x in ("Small money samples are noisy; read the trend over a quarter.", gap) if x),
                  detail={"currency": cur, "spend": str(spend), "revenue": str(revenue),
                          "won_amount_missing": missing})


def _t7(tx: Any, start: datetime, end: datetime, now: datetime, cur: str = "EUR") -> Target:
    name, goal = "Cost per lead and booking", "Falling month on month"
    method = ("Ad spend in the month divided by leads whose first touch names an ad. Cost per booking divides by "
              "booked or held bookings of those leads. Leads with no known source are counted separately. "
              f"Amounts are in {cur}.")
    spend = _spend(tx, start, end)
    paid, unknown = _ad_leads(tx, start, end)
    if spend <= 0 or len(paid) < MIN_N["T7"]:
        t = _not_enough("T7", name, goal, len(paid), "ad leads", method,
                        "No ad spend recorded." if spend <= 0 else "Too few leads from ads.")
        t.detail = {"leads_without_known_source": unknown, "currency": cur}
        return t
    ids = {le.id for le in paid}
    live = (BookingState.BOOKED, BookingState.HELD)
    bookings = [b for b in tx.list_all(Booking) if b.lead_id in ids and b.state in live]
    per_lead = float(spend / len(paid))
    detail: dict[str, Any] = {"currency": cur, "spend": str(spend), "bookings": len(bookings),
                              "leads_without_known_source": unknown}
    text = f"{cur} {per_lead:.2f} per lead"
    if len(bookings) >= 5:
        detail["cost_per_booking"] = round(float(spend / len(bookings)), 2)
        text += f", {cur} {detail['cost_per_booking']:.2f} per booking"
    else:
        detail["cost_per_booking"] = f"not enough data ({len(bookings)} bookings, needs 5)"
    return Target("T7", name, goal, round(per_lead, 2), text, len(paid), "ad leads", MIN_N["T7"], method, MEASURED,
                  Verdict.NO_GOAL, detail=detail)


def _t8(tx: Any, start: datetime, end: datetime, now: datetime) -> Target:
    name, goal = "Running cost", "Under EUR 100 a month"
    method = ("Sum of cost ledger entries (models, providers) occurred in the month, in EUR "
              "(the ledger is always EUR). Hosting and the founder's time are not in the ledger and are not counted.")
    rows = [c for c in tx.list_all(CostEntry) if _in(c.occurred_at, start, end)]
    if len(rows) < MIN_N["T8"]:
        return _not_enough("T8", name, goal, len(rows), "ledger entries", method, "No cost entries recorded.")
    total = sum((c.cost_eur for c in rows), Decimal(0))
    return Target("T8", name, goal, float(total), f"EUR {total:.2f}", len(rows), "ledger entries", MIN_N["T8"], method,
                  MEASURED, Verdict.MET if total < 100 else Verdict.MISSED)


_BUILDERS = (_t1, _t2, _t3, _t4, _t5, _t6, _t7, _t8)
_ORDER = {Verdict.MISSED: 0, Verdict.NOT_ENOUGH_DATA: 1, Verdict.NO_GOAL: 2, Verdict.MET: 3}


def _sign(delta: float, *, higher_is_better: bool) -> Verdict:
    if delta == 0:
        return Verdict.NO_GOAL
    return Verdict.MET if (delta > 0) == higher_is_better else Verdict.MISSED


def _trend(cur: Target, prev: Target) -> None:
    if cur.value is None or prev.value is None:
        if cur.key in ("T3", "T7") and cur.value is not None:
            cur.note = ((cur.note + " ") if cur.note else "") + "No measured previous month, so no trend yet."
        return
    cur.previous = prev.value
    if cur.key == "T3":
        cur.verdict = _sign(cur.value - prev.value, higher_is_better=True)
    elif cur.key == "T7":
        cur.verdict = _sign(cur.value - prev.value, higher_is_better=False)


# Totals and bound goals cannot be called met while the month is still running: more rows can still arrive.
HOLD_WHILE_RUNNING = frozenset({"T2", "T4", "T5", "T8"})


def compute(tx: Any, now: datetime, period: str) -> list[Target]:
    """The eight targets for one UTC month, misses first. A month still running is said so."""
    start, end = parse_period(period)
    pstart, pend = parse_period(previous_period(period))
    tenant = tx.get(Tenant, tx.tenant_id)
    currency = tenant.currency if tenant is not None else "EUR"
    out = []
    for build in _BUILDERS:
        run = partial(build, cur=currency) if build in (_t6, _t7) else build
        cur = run(tx, start, end, now)
        _trend(cur, run(tx, pstart, pend, now))
        if end > now:
            cur.note = ((cur.note + " ") if cur.note else "") + "This month is still running."
            if cur.key in HOLD_WHILE_RUNNING and cur.verdict is Verdict.MET:
                cur.verdict = Verdict.NOT_ENOUGH_DATA
                cur.note += " The figure is within the goal so far; it cannot be called met until the month ends."
        out.append(cur)
    return sorted(out, key=lambda t: (_ORDER[t.verdict], t.key))


__all__ = ["MEASURED", "MIN_N", "NOT_ENOUGH", "Target", "compute", "parse_period", "period_of", "previous_period"]
