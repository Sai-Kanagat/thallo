"""Scoreboard, monthly memo, receipts and the full client export (WP-21).

  GET  /api/reports/scoreboard?period=YYYY-MM   the eight targets, misses first, each with method and sample size
  GET  /api/reports/memo?period=YYYY-MM         the monthly memo (text and sections)
  GET  /api/reports/receipts?period=YYYY-MM     receipt rows (private drafts included), for the people who run it
  POST /api/reports/receipts/draft              {period}: write or refresh the month's private rows
  POST /api/reports/receipts/{id}/approve       {content_sha256 shown}: founder, operator, a person only
  POST /api/reports/receipts/{id}/publish       {content_sha256 shown}: a person only; needs an approved row
  POST /api/reports/receipts/{id}/withdraw      founder, operator: a person only
  GET  /api/reports/receipts/page               the public page as HTML text inside JSON, for preview
  POST /api/reports/export                      the whole client as a zip (open files, hashes, media)

Every route is for a signed-in person (api.access leaves them INTERACTIVE, so no token reaches them).
The tenant always comes from the session. Nothing here publishes anywhere: "published" is a flag a
person sets on a row; serving the page to the public is the web app's job and reads only
`render_page`. Import of an export is an operator step on a server folder (`thallo.reports.export`).
"""
from __future__ import annotations

import tempfile
import threading
import zipfile
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from api.context import PLAN_READERS, PLANNERS, Services, member, services
from api.errors import ApiError, bad_request, not_found
from thallo.contracts.actors import HumanOnlyViolation
from thallo.contracts.ids import is_id
from thallo.reports import export as ex
from thallo.reports import memo as memo_mod
from thallo.reports import receipts as rc
from thallo.reports import targets as tg
from thallo.reports.records import ReportReceipt

router = APIRouter(prefix="/api/reports")
MAX_EXPORT = 200 * 1024 * 1024  # uncompressed
_exporting: set[str] = set()  # tenants with an export running in this process
_exporting_lock = threading.Lock()


class ShownBody(BaseModel):
    """The hash of the text the person was shown. A different current hash refuses the action."""

    model_config = ConfigDict(extra="forbid")
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


def _period(request: Request, value: str | None) -> str:
    svc = services(request)
    period = value or tg.period_of(svc.clock.now())
    try:
        tg.parse_period(period)
    except ValueError:
        raise bad_request("period must be YYYY-MM") from None
    return period


def _row(r: ReportReceipt) -> dict:
    return {"id": r.id, "period": r.period, "target": r.target, "label": r.label, "value": r.value_text,
            "content_sha256": r.content_sha256,
            "sample_size": r.sample_size, "method": r.method, "verdict": r.verdict.value, "note": r.note,
            "state": r.state.value, "approved_at": r.approved_at.isoformat() if r.approved_at else None,
            "published_at": r.published_at.isoformat() if r.published_at else None}


@router.get("/scoreboard")
def scoreboard(request: Request, period: str | None = None) -> dict:
    ctx = member(request, PLAN_READERS)
    svc = services(request)
    p = _period(request, period)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        items = tg.compute(tx, svc.clock.now(), p)
    return {"period": p, "targets": [t.as_dict() for t in items]}


@router.get("/memo")
def memo(request: Request, period: str | None = None) -> dict:
    ctx = member(request, PLAN_READERS)
    svc = services(request)
    p = _period(request, period)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        out = memo_mod.build(tx, svc.clock.now(), p)
    return {"period": p, "text": out["text"], "sections": out["sections"]}


@router.get("/receipts")
def receipts(request: Request, period: str | None = None) -> dict:
    ctx = member(request, PLANNERS)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        rows = tx.list_all(ReportReceipt, **({"period": _period(request, period)} if period else {}))
    return {"receipts": [_row(r) for r in rows]}


@router.post("/receipts/draft")
def draft(body: DraftBody, request: Request) -> dict:
    ctx = member(request, PLANNERS, unsafe=True)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        rows = rc.draft(tx, svc.clock, body.period)
    return {"receipts": [_row(r) for r in rows]}


def _step(request: Request, receipt_id: str, fn, sha: str | None = None) -> dict:  # noqa: ANN001
    ctx = member(request, PLANNERS, unsafe=True)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        if not is_id(receipt_id) or tx.get(ReportReceipt, receipt_id) is None:
            raise not_found()
        try:
            extra = {} if sha is None else {"content_sha256": sha}
            row = fn(tx, svc.clock, receipt_id, actor=ctx.human(), verifier=svc.verifier, **extra)
        except HumanOnlyViolation:
            raise ApiError(403, "human_only", "only a person in a live session can do this") from None
        except rc.ReceiptError as exc:
            raise ApiError(422, "refused", str(exc)[:300]) from None
    return _row(row)


@router.post("/receipts/{receipt_id}/approve")
def approve(receipt_id: str, body: ShownBody, request: Request) -> dict:
    return _step(request, receipt_id, rc.approve, body.content_sha256)


@router.post("/receipts/{receipt_id}/publish")
def publish(receipt_id: str, body: ShownBody, request: Request) -> dict:
    return _step(request, receipt_id, rc.publish, body.content_sha256)


@router.post("/receipts/{receipt_id}/withdraw")
def withdraw(receipt_id: str, request: Request) -> dict:
    return _step(request, receipt_id, rc.withdraw)


@router.get("/receipts/page")
def page(request: Request) -> dict:
    ctx = member(request, PLANNERS)
    svc = services(request)
    with svc.backend.tenant(ctx.tenant_id) as tx:
        rows = tx.list_all(ReportReceipt)
    live = rc.publishable(rows)
    return {"published": len(live), "html": rc.render_page(rows)}


@router.post("/export")
def export(request: Request) -> Response:
    ctx = member(request, PLANNERS, unsafe=True)
    if not ctx.interactive:
        raise ApiError(403, "human_only", "a full export is for a person in a live session")
    svc = services(request)
    with _exporting_lock:
        if ctx.tenant_id in _exporting:
            raise ApiError(409, "export_running", "an export is already running for this client")
        _exporting.add(ctx.tenant_id)
    try:
        data = _zip(svc, ctx.tenant_id)
    finally:
        with _exporting_lock:
            _exporting.discard(ctx.tenant_id)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="client-export.zip"'})


def _zip(svc: Services, tenant_id: str) -> bytes:
    """Built on disk under the size cap, so an oversized client is refused before it fills memory."""
    with tempfile.TemporaryDirectory() as tmp, svc.backend.tenant(tenant_id) as tx:
        folder, packed = Path(tmp) / "export", Path(tmp) / "export.zip"
        try:
            ex.export_client(tx, svc.backend.blobs, folder, svc.clock.now(), max_bytes=MAX_EXPORT)
        except ex.ExportTooLarge as exc:
            raise ApiError(413, "too_large", str(exc)) from None
        except ex.ExportError as exc:
            raise ApiError(500, "export_incomplete", str(exc)[:300]) from None
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(folder).as_posix())
        return packed.read_bytes()


__all__ = ["router"]
