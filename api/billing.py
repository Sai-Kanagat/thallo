# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Outcome pricing ledger (WP-35).

  GET  /api/billing/statements            issued statements, newest first
  GET  /api/billing/preview?period=YYYY-MM  the lines a statement would carry, each with its linked record, and a hash
  POST /api/billing/rates                 {kind, amount_cents}: a person only
  POST /api/billing/statements            {period, content_sha256 shown}: a person only; issues the statement

Reads are for a signed-in person (api.access leaves them INTERACTIVE, so no token reaches them).
Setting a rate and issuing a statement are HUMAN: refused to every token here and again inside the
call. The tenant always comes from the session. Nothing here sends a bill anywhere.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from api.context import PLAN_READERS, PLANNERS, member, services
from api.errors import ApiError, bad_request
from thallo.contracts.actors import HumanOnlyViolation
from thallo.extensions.billing import Billing, BillingError, BillingStatement, LineKind
from thallo.reports.targets import parse_period, period_of

router = APIRouter(prefix="/api/billing")


class RateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: LineKind
    amount_cents: int = Field(ge=1, le=100_000_000, strict=True)


class IssueBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _row(s: BillingStatement) -> dict:
    return {"id": s.id, "period": s.period, "currency": s.currency, "total_cents": s.total_cents,
            "line_count": s.line_count, "content_sha256": s.content_sha256, "issued_at": s.issued_at.isoformat()}


@router.get("/statements")
def statements(request: Request) -> dict:
    ctx = member(request, PLAN_READERS)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        rows = Billing(tx, ctx.tenant_id, svc.clock).statements()
    return {"statements": [_row(s) for s in reversed(rows)]}


@router.get("/preview")
def preview(request: Request, period: str | None = None) -> dict:
    ctx = member(request, PLAN_READERS)
    svc = services(request)
    p = period or period_of(svc.clock.now())
    try:
        parse_period(p)
    except ValueError:
        raise bad_request("period must be YYYY-MM") from None
    with svc.backend.tenant(ctx.tenant_id) as tx:
        draft = Billing(tx, ctx.tenant_id, svc.clock).preview(p)
    return {"period": p, "currency": draft.currency, "total_cents": draft.total_cents,
            "content_sha256": draft.content_sha256,
            "lines": [{"kind": c.kind.value, "record_id": c.record_id, "amount_cents": c.amount_cents,
                       "earned_at": c.earned_at.isoformat()} for c in draft.lines]}


def _run(request: Request, call):  # noqa: ANN001, ANN202
    ctx = member(request, PLANNERS, unsafe=True)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        try:
            return call(Billing(tx, ctx.tenant_id, svc.clock), ctx.human(), svc.verifier)
        except HumanOnlyViolation:
            raise ApiError(403, "human_only", "only a person in a live session can do this") from None
        except BillingError as exc:
            raise ApiError(422, exc.code, str(exc)[:300]) from None


@router.post("/rates")
def set_rate(body: RateBody, request: Request) -> dict:
    row = _run(request, lambda b, who, v: b.set_rate(body.kind, body.amount_cents, actor=who, verifier=v))
    return {"id": row.id, "kind": row.kind.value, "amount_cents": row.amount_cents}


@router.post("/statements")
def issue(body: IssueBody, request: Request) -> dict:
    return _row(_run(request, lambda b, who, v: b.issue(body.period, body.content_sha256, actor=who, verifier=v)))


__all__ = ["router"]
