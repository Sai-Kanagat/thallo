# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Quote routes. Approval is human-only; no route sends a quote or charges a payment method.

  POST /api/quotes                    draft from verified price claim ids and quantities
  GET  /api/quotes                    list tenant quotes
  GET  /api/quotes/{quote_id}         inspect the exact quote snapshot and hash
  POST /api/quotes/{quote_id}/approve {content_sha256}: approve the exact displayed version
  POST /api/quotes/{quote_id}/payment-reference {reference}: record a human-entered reference
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from api.context import PLAN_READERS, PLANNERS, member, services
from api.errors import ApiError, not_found
from thallo.contracts.actors import HumanOnlyViolation
from thallo.contracts.ids import is_id
from thallo.sales.quotes import Quote, QuoteBook, QuoteError

router = APIRouter(prefix="/api/quotes")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Line(_Body):
    claim_id: str = Field(min_length=1, max_length=64)
    quantity: str = Field(default="1", max_length=16)


class DraftBody(_Body):
    customer_label: str = Field(min_length=1, max_length=160)
    lines: list[Line] = Field(min_length=1, max_length=50)


class ApproveBody(_Body):
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReferenceBody(_Body):
    reference: str = Field(min_length=1, max_length=200)


def _view(q: Quote) -> dict[str, Any]:
    return {"id": q.id, "customer_label": q.customer_label, "currency": q.currency,
            "items": q.items, "total": str(q.total), "state": q.state.value,
            "content_sha256": q.content_sha256, "approved_by": q.approved_by,
            "approved_at": q.approved_at.isoformat() if q.approved_at else None,
            "payment_reference": q.payment_reference,
            "payment_reference_at": q.payment_reference_at.isoformat() if q.payment_reference_at else None}


def _run(request: Request, call):  # noqa: ANN001, ANN202
    ctx = member(request, PLANNERS, unsafe=True)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        try:
            return call(QuoteBook(tx, ctx.tenant_id, svc.clock), ctx, svc)
        except HumanOnlyViolation:
            raise ApiError(403, "human_only", "only a person in a live session can do this") from None
        except QuoteError as exc:
            raise ApiError(422, exc.code, str(exc)[:300]) from None


@router.post("")
def draft(body: DraftBody, request: Request) -> dict:
    q = _run(request, lambda book, _ctx, _svc: book.draft(body.customer_label,
               [line.model_dump() for line in body.lines]))
    return _view(q)


@router.get("")
def list_quotes(request: Request) -> dict:
    ctx = member(request, PLAN_READERS)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        rows = sorted(tx.list_all(Quote), key=lambda q: q.created_at, reverse=True)
    return {"quotes": [_view(q) for q in rows]}


@router.get("/{quote_id}")
def get_quote(quote_id: str, request: Request) -> dict:
    ctx = member(request, PLAN_READERS)
    if not is_id(quote_id):
        raise not_found()
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        quote = tx.get(Quote, quote_id)
    if quote is None:
        raise not_found() from None
    return _view(quote)


@router.post("/{quote_id}/approve")
def approve(quote_id: str, body: ApproveBody, request: Request) -> dict:
    if not is_id(quote_id):
        raise not_found()
    q = _run(request, lambda book, ctx, svc: book.approve(quote_id, body.content_sha256,
               actor=ctx.human(), verifier=svc.verifier))
    return _view(q)


@router.post("/{quote_id}/payment-reference")
def payment_reference(quote_id: str, body: ReferenceBody, request: Request) -> dict:
    if not is_id(quote_id):
        raise not_found()
    q = _run(request, lambda book, ctx, svc: book.record_payment_reference(quote_id, body.reference,
               actor=ctx.human(), verifier=svc.verifier))
    return _view(q)


__all__ = ["router"]
