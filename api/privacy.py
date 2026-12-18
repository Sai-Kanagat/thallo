"""Privacy operations (WP-52).

  POST /api/privacy/erasure/preview        {kind, value}: what an erasure would change, counts only; no write
  POST /api/privacy/erasure                {kind, value}: a person asks for an erasure; HUMAN
  GET  /api/privacy/erasure                requests, each pending or approved, with counts and hashes
  POST /api/privacy/erasure/{id}/approve   {kind, value, content_sha256 shown}: a person approves; HUMAN
  GET  /api/privacy/erasure/log            the erasure log: proof, with no personal data
  GET  /api/privacy/retention              the periods in force, and what is past them now (the list step)
  POST /api/privacy/retention              {data_kind, days}: a person sets a period; HUMAN
  GET  /api/privacy/processors             per configured connection, the outside parties it shares data with
  POST /api/privacy/export                 the whole client as a zip, as /api/reports/export; HUMAN

Reads are INTERACTIVE (a signed-in person; no token reaches them). Requests, approvals, periods and the
export are HUMAN: refused to every token here and again inside the call. The identifier goes in a POST
body only, never a URL, is never stored, and never appears in a response or an error. Nothing here runs
the retention job and nothing schedules it.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from api.context import PLAN_READERS, PLANNERS, member, services
from api.errors import ApiError
from api.reports import _exporting, _zip
from thallo.contracts.actors import HumanOnlyViolation
from thallo.contracts.ids import is_id
from thallo.contracts.models import Connection
from thallo.extensions.privacy import (
    DataKind,
    Erasure,
    ErasureLog,
    ErasureRequest,
    PrivacyError,
    Retention,
    SubjectKind,
    connection_processors,
    coverage,
)

router = APIRouter(prefix="/api/privacy")
_STATUS = {"not_found": 404, "not_allowed": 403}


class SubjectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: SubjectKind
    value: str = Field(min_length=5, max_length=254)


class ApproveBody(SubjectBody):
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PeriodBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_kind: DataKind
    days: int = Field(strict=True)


def _request(r: ErasureRequest, log: ErasureLog | None) -> dict:
    return {"id": r.id, "subject_kind": r.subject_kind.value, "subject_sha256": r.subject_sha256,
            "preview_sha256": r.preview_sha256, "counts": r.counts, "requested_by": r.requested_by,
            "requested_at": r.requested_at.isoformat(), "state": "pending" if log is None else "approved",
            "log_id": log.id if log else None}


def _log(x: ErasureLog) -> dict:
    return {"id": x.id, "origin": x.origin.value, "request_id": x.request_id,
            "subject_kind": x.subject_kind.value if x.subject_kind else None, "subject_sha256": x.subject_sha256,
            "data_kind": x.data_kind.value if x.data_kind else None, "counts": x.counts,
            "content_sha256": x.content_sha256, "approved_by": x.approved_by, "erased_at": x.erased_at.isoformat()}


def _call(request: Request, roles, call, *, unsafe: bool = True):  # noqa: ANN001, ANN202
    ctx = member(request, roles, unsafe=unsafe)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        try:
            return call(tx, ctx, svc)
        except HumanOnlyViolation:
            raise ApiError(403, "human_only", "only a person in a live session can do this") from None
        except PrivacyError as exc:
            raise ApiError(_STATUS.get(exc.code, 422), exc.code, str(exc)[:300]) from None


@router.post("/erasure/preview")
def preview(body: SubjectBody, request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        p = Erasure(tx, ctx.tenant_id, svc.clock).preview(body.kind, body.value)
        return {"subject_sha256": p.subject_sha256, "counts": p.counts, "people": p.people,
                "content_sha256": p.preview_sha256, "not_reached": p.gaps}
    return _call(request, PLANNERS, go)


@router.post("/erasure")
def make_request(body: SubjectBody, request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        return _request(Erasure(tx, ctx.tenant_id, svc.clock).request(
            body.kind, body.value, actor=ctx.human(), verifier=svc.verifier), None)
    return _call(request, PLANNERS, go)


@router.get("/erasure")
def requests(request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        return {"requests": [_request(r, x) for r, x in Erasure(tx, ctx.tenant_id, svc.clock).requests()]}
    return _call(request, PLAN_READERS, go, unsafe=False)


@router.post("/erasure/{request_id}/approve")
def approve(request_id: str, body: ApproveBody, request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        if not is_id(request_id):
            raise PrivacyError("not_found", "no such request")
        done = Erasure(tx, ctx.tenant_id, svc.clock).approve(
            request_id, body.kind, body.value, body.content_sha256, actor=ctx.human(), verifier=svc.verifier)
        return {**_log(done.log), "live_proof_pieces_to_take_down": done.live_proof_pieces}
    return _call(request, PLANNERS, go)


@router.get("/erasure/log")
def erasure_log(request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        return {"log": [_log(x) for x in Erasure(tx, ctx.tenant_id, svc.clock).log()]}
    return _call(request, PLAN_READERS, go, unsafe=False)


@router.get("/retention")
def retention(request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        r = Retention(tx, ctx.tenant_id, svc.clock)
        return {"periods": {k.value: {"days": p.days, "set_at": p.set_at.isoformat()}
                            for k, p in sorted(r.periods().items(), key=lambda kv: kv[0].value)},
                "expired": [{"data_kind": e.kind.value, "days": e.days, "cutoff": e.cutoff.isoformat(),
                             "counts": e.counts} for e in r.expired()]}
    return _call(request, PLAN_READERS, go, unsafe=False)


@router.post("/retention")
def set_period(body: PeriodBody, request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        row = Retention(tx, ctx.tenant_id, svc.clock).set_period(
            body.data_kind, body.days, actor=ctx.human(), verifier=svc.verifier)
        return {"id": row.id, "data_kind": row.data_kind.value, "days": row.days}
    return _call(request, PLANNERS, go)


@router.get("/processors")
def processors(request: Request) -> dict:
    def go(tx, ctx, svc):  # noqa: ANN001, ANN202
        return {"connections": connection_processors(tx.list_all(Connection)),
                "not_reached_by_erasure": coverage.GAPS}
    return _call(request, PLAN_READERS, go, unsafe=False)


@router.post("/export")
def export(request: Request) -> Response:
    ctx = member(request, PLANNERS, unsafe=True)
    if not ctx.interactive:
        raise ApiError(403, "human_only", "a full export is for a person in a live session")
    svc = services(request)
    if not _exporting.acquire(blocking=False):
        raise ApiError(409, "export_running", "an export is already running; try again in a minute")
    try:
        data = _zip(svc, ctx.tenant_id)
    finally:
        _exporting.release()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="client-export.zip"'})


__all__ = ["router"]
