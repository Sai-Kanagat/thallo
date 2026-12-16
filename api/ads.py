# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The ads desk and money screen (WP-22).

Signed-in people only (see api.access). Signing, applying, confirming, new campaigns and ads, consent
and outcome uploads each need a live person, checked again inside the call. External calls happen
between two transactions (`_drive`): the checklist is committed first, then the connection runs, then
the answer is recorded. With no live connection the checklist is the whole change.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from api.context import PLAN_READERS, PLANNERS, REVIEWERS, member, services
from api.errors import ApiError, conflict, not_found
from api.leads import connection_registry
from thallo.ads import csvio, outcomes, rules
from thallo.ads.desk import AdsDesk, AdsError, run_request
from thallo.ads.records import AdChange, AdSpendImport, ChangeStatus, Platform
from thallo.contracts import connection as c
from thallo.contracts.actors import HumanOnlyViolation
from thallo.contracts.enums import CampaignRole
from thallo.contracts.ids import is_id
from thallo.contracts.models import Ad, Campaign, SpendProposal, Variant
from thallo.contracts.states import VariantState
from thallo.trust.audit import AuditConflict

router = APIRouter(prefix="/api/ads")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CampaignBody(_Body):
    platform: Platform
    name: str = Field(min_length=1, max_length=120)
    role: CampaignRole
    external_id: str | None = Field(default=None, max_length=64)


class AdBody(_Body):
    variant_id: str


class ProposalBody(_Body):
    to_daily: Decimal = Field(ge=0, le=100000)
    reason: str = Field(min_length=1, max_length=300)
    ad_id: str | None = None


class ShownBody(_Body):
    shown_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PauseBody(_Body):
    reason: str = Field(min_length=1, max_length=120)


class ConfirmBody(_Body):
    external_id: str | None = Field(default=None, max_length=64)
    live_daily: Decimal | None = Field(default=None, ge=0, le=100000)


class ConsentBody(_Body):
    person_id: str
    evidence: str = Field(min_length=1, max_length=300)


_STATUS = {"not_found": 404, "forbidden": 403, "not_configured": 503, "changed": 409, "busy": 409, "wrong_state": 409,
           "stale": 409}


def _id(value: str) -> str:
    if not is_id(value):
        raise not_found()
    return value


def _in(request: Request, ctx: Any, fn: Any) -> Any:
    svc = services(request)
    try:
        with svc.backend.tenant(ctx.tenant_id) as tx:
            return fn(AdsDesk(tx, ctx.tenant_id, svc.clock, svc.signer), svc)
    except AdsError as exc:
        if exc.code == "not_found":
            raise not_found() from None
        raise ApiError(_STATUS.get(exc.code, 422), exc.code, str(exc)[:300]) from None
    except csvio.CsvRefused as exc:
        raise ApiError(422, "file_refused", str(exc)[:300]) from None
    except HumanOnlyViolation:
        raise ApiError(403, "human_only", "only a person in a live session can do this") from None
    except AuditConflict:
        raise conflict("someone else changed this at the same moment; try again") from None


def _act(request: Request, roles: Any, fn: Any, *, unsafe: bool = True) -> Any:
    ctx = member(request, roles, unsafe=unsafe)
    return _in(request, ctx, lambda d, svc: fn(d, svc, ctx))


def _drive(request: Request, ctx: Any, change: AdChange, req: c.AdsRequest | None) -> dict:
    """Run one committed change. A failure leaves the checklist open and says so."""
    if req is None:
        return _change(change)
    served, note = run_request(connection_registry(request), ctx.tenant_id, req)
    return _change(_in(request, ctx, lambda d, _s: d.finish(change.id, served, note)))


def _check(request: Request, ctx: Any) -> int:
    todo = _in(request, ctx, lambda d, _s: d.check())
    for change, req in todo:
        _drive(request, ctx, change, req)
    return len(todo)


def _change(x: AdChange) -> dict:
    return {"id": x.id, "campaign_id": x.campaign_id, "kind": x.kind.value, "status": x.status.value,
            "reason": x.reason, "steps": x.steps, "attempt": x.attempt, "provider": x.provider,
            "note": x.provider_note, "proposal_id": x.spend_proposal_id,
            "live_daily": None if x.live_daily is None else str(x.live_daily),
            "opened_at": x.created_at.isoformat()}


def _proposal(d: AdsDesk, p: SpendProposal) -> dict:
    return {"id": p.id, "campaign_id": p.campaign_id, "state": p.state.value, "from_daily": f"{p.from_daily:.2f}",
            "to_daily": f"{p.to_daily:.2f}", "reason": p.reason, "window": p.evidence_window, "rule": p.rule_fired,
            "ad_id": p.ad_id, "sha256": d.content_hash(p), "created_at": p.created_at.isoformat()}


def _campaign(d: AdsDesk, x: Campaign, allowable: Decimal | None) -> dict:
    rows = sorted(d.spend(x.id), key=lambda s: s.day)
    touches, booked = d.tracked(x.id)
    total = sum((s.spend for s in rows), Decimal(0))
    target = None if allowable is None else allowable * rules.TARGET_MULTIPLE[x.role]
    return {"id": x.id, "platform": x.platform, "name": x.name, "role": x.role.value, "state": x.state.value,
            "external_id": x.external_id, "daily_budget": None if x.daily_budget is None else f"{x.daily_budget:.2f}",
            "spend_total": f"{total:.2f}" if rows else None, "days": len(rows),
            "last_day": rows[-1].day.isoformat() if rows else None, "tracked_visits": touches, "booked": booked,
            "cost_per_booking": f"{total / booked:.2f}" if booked else None,
            "target_cost": None if target is None else f"{target:.2f}",
            "ads": [{"id": a.id, "state": a.state.value, "external_id": a.external_id, "variant_id": a.variant_id}
                    for a in d.tx.list_all(Ad, campaign_id=x.id)]}


@router.get("")
def overview(request: Request) -> dict:
    def go(d: AdsDesk, svc: Any, ctx: Any) -> dict:
        a = d.allowable()
        imports = sorted(d.tx.list_all(AdSpendImport), key=lambda r: r.created_at)
        proposals = sorted(d.tx.list_all(SpendProposal), key=lambda p: p.created_at, reverse=True)
        variants = [v for v in d.tx.list_all(Variant) if v.state in (
            VariantState.APPROVED, VariantState.SCHEDULED, VariantState.PUBLISHED, VariantState.READ_BACK_OK)]
        return {"currency": d.tenant().currency, "allowable": None if a is None else f"{a:.2f}",
                "campaigns": [_campaign(d, x, a) for x in d.tx.list_all(Campaign)],
                "proposals": [_proposal(d, p) for p in proposals[:50]],
                "changes": [_change(x) for x in d.tx.list_all(AdChange, status=ChangeStatus.OPEN)],
                "pieces": [{"id": v.id, "channel": v.channel.value, "text": (v.rendered_text or v.text)[:90]}
                           for v in variants[:50]],
                "last_import": imports[-1].created_at.isoformat() if imports else None,
                "can_sign": ctx.user.role in REVIEWERS and svc.signer is not None,
                "can_edit": ctx.user.role in PLANNERS}
    return _act(request, PLAN_READERS, go, unsafe=False)


@router.post("/campaigns")
def add_campaign(body: CampaignBody, request: Request) -> dict:
    ctx = member(request, REVIEWERS, unsafe=True)
    change, req = _in(request, ctx, lambda d, svc: d.begin_campaign(
        platform=body.platform, name=body.name, role=body.role, external_id=body.external_id, actor=ctx.human(),
        verifier=svc.verifier))
    return _drive(request, ctx, change, req)


@router.post("/campaigns/{campaign_id}/ads")
def add_ad(campaign_id: str, body: AdBody, request: Request) -> dict:
    return _act(request, REVIEWERS, lambda d, svc, ctx: _change(d.begin_ad(
        _id(campaign_id), _id(body.variant_id), actor=ctx.human(), verifier=svc.verifier)))


@router.post("/campaigns/{campaign_id}/proposals")
def propose(campaign_id: str, body: ProposalBody, request: Request) -> dict:
    return _act(request, PLANNERS, lambda d, svc, ctx: _proposal(d, d.propose(
        _id(campaign_id), body.to_daily, body.reason, actor=ctx.human(),
        ad_id=_id(body.ad_id) if body.ad_id else None)))


@router.post("/campaigns/{campaign_id}/pause")
def pause(campaign_id: str, body: PauseBody, request: Request) -> dict:
    ctx = member(request, REVIEWERS, unsafe=True)
    if "session" in body.reason.lower():
        raise ApiError(422, "bad_reason", "use a different word for the reason")
    change, req = _in(request, ctx, lambda d, svc: d.begin_pause(_id(campaign_id), body.reason, actor=ctx.human()))
    return _drive(request, ctx, change, req)


@router.post("/proposals/{proposal_id}/sign")
def sign(proposal_id: str, body: ShownBody, request: Request) -> dict:
    def go(d: AdsDesk, svc: Any, ctx: Any) -> dict:
        a = d.sign(_id(proposal_id), body.shown_sha256, actor=ctx.human(), verifier=svc.verifier)
        return {"status": "signed", "approval_id": a.id, "expires_at": a.expires_at.isoformat()}
    return _act(request, REVIEWERS, go)


@router.post("/proposals/{proposal_id}/decline")
def decline(proposal_id: str, request: Request) -> dict:
    def go(d: AdsDesk, svc: Any, ctx: Any) -> dict:
        d.decline(_id(proposal_id), actor=ctx.human(), verifier=svc.verifier)
        return {"status": "declined"}
    return _act(request, REVIEWERS, go)


@router.post("/proposals/{proposal_id}/apply")
def apply(proposal_id: str, request: Request) -> dict:
    ctx = member(request, REVIEWERS, unsafe=True)
    change, req = _in(request, ctx, lambda d, svc: d.begin_apply(_id(proposal_id), actor=ctx.human(),
                                                                verifier=svc.verifier))
    return _drive(request, ctx, change, req)


@router.post("/changes/{change_id}/confirm")
def confirm(change_id: str, body: ConfirmBody, request: Request) -> dict:
    return _act(request, REVIEWERS, lambda d, svc, ctx: _change(d.confirm(
        _id(change_id), actor=ctx.human(), verifier=svc.verifier, external_id=body.external_id,
        live_daily=body.live_daily)))


async def _csv_body(request: Request) -> bytes:
    size = request.headers.get("content-length")
    if size is not None and size.isdigit() and int(size) > csvio.MAX_BYTES:
        raise ApiError(413, "too_large", "the file is over 1 MB")
    out = bytearray()
    async for chunk in request.stream():
        out += chunk
        if len(out) > csvio.MAX_BYTES:
            raise ApiError(413, "too_large", "the file is over 1 MB")
    return bytes(out)


@router.post("/spend/{platform}")
async def import_csv(platform: Platform, request: Request) -> dict:
    ctx = await run_in_threadpool(member, request, PLANNERS, unsafe=True)
    data = await _csv_body(request)

    def work() -> dict:
        def go(d: AdsDesk, svc: Any) -> dict:
            rows = csvio.parse_spend(data, currency=d.tenant().currency, today=svc.clock.now().date())
            r = d.import_spend(platform, rows, csvio.digest(data), "csv", actor=ctx.human())
            return {"rows": r.row_count, "added": r.added, "corrected": r.corrected}
        done = _in(request, ctx, go)
        return {**done, "paused": _check(request, ctx)}
    return await run_in_threadpool(work)


@router.post("/campaigns/{campaign_id}/pull")
def pull(campaign_id: str, request: Request) -> dict:
    ctx = member(request, PLANNERS, unsafe=True)

    def start(d: AdsDesk, svc: Any) -> c.AdsRequest:
        x = d._get(Campaign, _id(campaign_id))
        return c.AdsRequest(tenant_id=ctx.tenant_id, action=c.AdsAction.PULL_SPEND, platform=x.platform,
                            idempotency_key=f"ad-pull:{x.id}:{svc.clock.now().isoformat()}",
                            campaign_external_id=x.external_id, currency=d.tenant().currency)
    req = _in(request, ctx, start)
    served, _note = run_request(connection_registry(request), ctx.tenant_id, req)
    if served is None or served.result.status != "done" or served.result.output.status != "pulled":
        raise ApiError(409, "use_csv", "no live connection answered; export the spend report and import the CSV")

    def store(d: AdsDesk, svc: Any) -> dict:
        raw = served.result.output.rows
        if len(raw) > csvio.MAX_ROWS:
            raise csvio.CsvRefused("too many rows")
        rows = [csvio.parse_cells(dict(r), currency=d.tenant().currency, today=svc.clock.now().date(),
                                  where=f"row {n}") for n, r in enumerate(raw, start=1)]
        if any(r.campaign_external_id != req.campaign_external_id for r in rows):
            raise csvio.CsvRefused("the platform answered about another campaign")
        r = d.import_spend(Platform(req.platform), rows, csvio.digest(repr(rows).encode()), "pull", actor=ctx.human())
        return {"rows": r.row_count, "added": r.added, "corrected": r.corrected}
    done = _in(request, ctx, store)
    return {**done, "paused": _check(request, ctx)}


@router.get("/spend.csv")
def spend_csv(request: Request) -> Response:
    text = _act(request, PLAN_READERS, lambda d, svc, ctx: d.export_csv(), unsafe=False)
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"content-disposition": 'attachment; filename="ad-spend.csv"'})


@router.post("/check")
def check(request: Request) -> dict:
    ctx = member(request, PLANNERS, unsafe=True)
    return {"paused": _check(request, ctx)}


@router.get("/outcomes/{platform}")
def outcomes_preview(platform: Platform, request: Request) -> dict:
    return _act(request, REVIEWERS, lambda d, svc, ctx: outcomes.preview(d, platform), unsafe=False)


@router.post("/outcomes/{platform}")
def outcomes_upload(platform: Platform, body: ShownBody, request: Request) -> dict:
    ctx = member(request, REVIEWERS, unsafe=True)
    ids, req, ev = _in(request, ctx, lambda d, svc: outcomes.begin(d, platform, body.shown_sha256, actor=ctx.human(),
                                                                  verifier=svc.verifier))
    served, _note = run_request(connection_registry(request), ctx.tenant_id, req)
    status = _in(request, ctx, lambda d, svc: outcomes.finish(d, ids, served))
    return {"status": status, "total": len(ids), "csv": outcomes.hashed_csv(ev) if status == "manual" else None}


@router.post("/consents")
def consent(body: ConsentBody, request: Request) -> dict:
    return _act(request, REVIEWERS, lambda d, svc, ctx: {"id": outcomes.record_consent(
        d, _id(body.person_id), body.evidence, actor=ctx.human(), verifier=svc.verifier).id})


@router.post("/consents/{consent_id}/withdraw")
def withdraw(consent_id: str, request: Request) -> dict:
    def go(d: AdsDesk, svc: Any, ctx: Any) -> dict:
        outcomes.withdraw_consent(d, _id(consent_id), actor=ctx.human(), verifier=svc.verifier)
        return {"status": "withdrawn"}
    return _act(request, REVIEWERS, go)


__all__ = ["router"]
